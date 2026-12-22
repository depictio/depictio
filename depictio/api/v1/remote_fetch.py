"""SSRF-hardened gateway for reads of user-supplied URLs.

Every remote fetch triggered by user input (``create_from_url``, manifest
ingestion, Celery tasks, and the scan/read helpers the API runs in-process)
must go through this module in server context. Never call httpx on a
user-supplied URL directly there. See docs/design/rfc-remote-data-manifests.md
section 5.2.

What it enforces:
- scheme allowlist (https, s3; http only behind ``DEPICTIO_REMOTE_ALLOW_HTTP``);
- DNS resolution + rejection of private / loopback / link-local / reserved
  ranges (including the cloud metadata endpoint 169.254.169.254);
- re-validation on every redirect hop, with a hop cap;
- bounded, streamed downloads (size cap + timeout);
- optional admin allow/deny lists via ``DEPICTIO_REMOTE_URL_ALLOWLIST`` /
  ``DEPICTIO_REMOTE_URL_DENYLIST`` (comma-separated host names; an allowlisted
  host bypasses the private-range rejection, which is how airgapped/internal
  deployments and tests against 127.0.0.1 opt in).

Policy knobs live in ``RemoteConfig`` (``depictio.api.v1.configs.settings_models``)
and are read from the environment on every call through :func:`remote_policy`.
CLI context (``DEPICTIO_CONTEXT=CLI``) reads directly, since loopback and
intranet hosts are the user's own, but reuses the same redirect and size caps
through the ``direct_*`` counterparts at the bottom of this module.

DNS rebinding between the check and the fetch is closed for direct
connections: the client dials through ``services.pinned_http``, which resolves
the host again at connect time, applies the same address rule and connects to
the address it validated. Two cases keep a plain client, and only the
pre-check: an allowlist is set (every host reached is then listed, and listed
hosts skip the address rule anyway), or an environment proxy carries the
request (the proxy resolves the name).
"""

import ipaddress
import os
import socket
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import httpx

# Import-light on purpose: the settings section is a plain pydantic-settings
# model, and the models logger avoids the API logging stack. Pulling
# ``depictio.api.v1.configs.config`` here would run full Settings validation
# (and mint JWT keys) in the CLI process and in unit tests.
from depictio.api.v1.configs.settings_models import RemoteConfig, S3DepictioCLIConfig
from depictio.api.v1.services.pinned_http import AddressRejected, pinned_transport, proxy_applies
from depictio.models import s3_access
from depictio.models.logging import logger

# Re-exported: the S3 errors and the target type are what callers of the
# wrappers below catch and receive.
from depictio.models.s3_access import AWS_DEFAULT_REGION as AWS_DEFAULT_REGION
from depictio.models.s3_access import (
    ProjectS3Config,
    S3Target,
    ensure_region,
    instance_target,
    lab_import_id,
    resolve_s3_target,
    split_s3_url,
)
from depictio.models.s3_access import S3AccessError as S3AccessError
from depictio.models.s3_access import S3AccessFailed as S3AccessFailed
from depictio.models.s3_access import S3AccessRefused as S3AccessRefused
from depictio.models.utils import get_depictio_context

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

_CHUNK_BYTES = 1024 * 1024


class RemoteURLRejected(ValueError):
    """Raised when a URL fails the gateway's safety checks.

    The message is safe to surface to API clients (no internal details).
    """


class RemoteFetchFailed(RemoteURLRejected):
    """Raised when a URL passed validation but could not be fetched.

    Covers transport errors and HTTP error statuses, with the original cause
    logged and a sanitized message. Subclass of :class:`RemoteURLRejected` so
    existing ``except RemoteURLRejected`` handlers keep catching it; callers
    that want to degrade on reachability but abort on policy catch this one.
    """


def remote_policy() -> RemoteConfig:
    """Current gateway policy, read from ``DEPICTIO_REMOTE_*`` on every call.

    Instantiated here rather than taken from the ``settings`` singleton so the
    CLI and the Celery worker apply the same policy without importing the full
    API config, and so tests can monkeypatch env vars between calls. A
    malformed value raises pydantic's ``ValidationError``, which names the
    offending variable; there is deliberately no silent fallback.
    """
    return RemoteConfig()


def is_server_context() -> bool:
    """Whether remote reads must go through the gateway.

    Uses the process-wide ``DEPICTIO_CONTEXT`` switch (``depictio_cli.py`` sets
    it to ``CLI``; the API and worker run as ``server``). Only an explicit
    ``cli`` value opts out of the gateway, so an unset or unexpected value
    fails closed. Same rule as ``templates._is_cli_context``.
    """
    return get_depictio_context().strip().lower() != "cli"


def _split_hosts(raw: str) -> set[str]:
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


# ── S3 locations ────────────────────────────────────────────────────────────
# The decision itself lives in ``depictio.models.s3_access`` (importable from a
# CLI-only install, no ``depictio.api`` imports). These wrappers supply what
# that module takes as parameters: the gateway policy, the process context and
# the instance S3 settings, so every caller decides the same way.


def is_public_s3_location(url: str, policy: RemoteConfig | None = None) -> bool:
    """Whether ``url`` names an s3 location the administrator marked public.

    See :func:`depictio.models.s3_access.is_public_s3_location`.
    """
    return s3_access.is_public_s3_location(url, policy if policy is not None else remote_policy())


def public_s3_region(bucket: str) -> str:
    """Region of an allowlisted public ``bucket``, ``us-east-1`` when unknown.

    See :func:`depictio.models.s3_access.public_s3_region`.
    """
    return s3_access.public_s3_region(bucket, timeout_s=remote_policy().timeout_s)


def public_s3_storage_options(url: str, policy: RemoteConfig | None = None) -> dict | None:
    """Polars options for reading ``url`` unsigned, or ``None`` when it is not public."""
    return s3_access.public_s3_storage_options(
        url, policy if policy is not None else remote_policy()
    )


def _lab_import_target(url: str, instance_s3, CLI_config) -> S3Target | None:
    """The target of a file copied from a lab data platform, None when ``url`` is
    not one or this reader may not use the import: the usual refusal follows."""
    import_id = lab_import_id(url, instance_s3)
    if import_id is None:
        return None
    from depictio.api.v1.services.lab_data.store import may_read_import

    user = getattr(CLI_config, "user", None)
    if not may_read_import(
        import_id,
        user_id=getattr(user, "id", None),
        project_id=getattr(CLI_config, "project_id", None),
    ):
        return None
    bucket, key = split_s3_url(url)
    return instance_target(instance_s3, bucket, key, timeout_s=remote_policy().timeout_s)


def s3_read_target(url: str, CLI_config=None) -> S3Target:
    """How ``url`` is read for ``CLI_config``. Configuration only, no request.

    The inputs of :func:`depictio.models.s3_access.resolve_s3_target`, derived
    the same way wherever a read starts (preview, API ingest, worker, CLI):

    * the context from ``DEPICTIO_CONTEXT`` (unset or unknown means server);
    * the project's storage settings from ``CLI_config.remote_storage_options``,
      the only source when ``CLI_config.storage_only`` is set (settings typed
      in with a request, before their project exists);
    * the instance S3 settings from ``CLI_config.s3_storage``, or from the
      environment (``S3DepictioCLIConfig()``) when there is no configuration,
      so a read without one still knows which bucket is the instance's;
    * the policy from ``DEPICTIO_REMOTE_*``.

    One location of the instance's own bucket can be read on a server: the
    files of a lab data import, by those who may use that import. Deciding it
    reads the database, for such a location only.

    Raises :class:`~depictio.models.s3_access.S3AccessRefused`.
    """
    instance_s3 = getattr(CLI_config, "s3_storage", None) or S3DepictioCLIConfig()
    if is_server_context():
        lab_target = _lab_import_target(url, instance_s3, CLI_config)
        if lab_target is not None:
            return lab_target
    project_storage = getattr(CLI_config, "remote_storage_options", None)
    if isinstance(project_storage, dict):
        project_storage = ProjectS3Config.model_validate(project_storage)
    return resolve_s3_target(
        url,
        context="server" if is_server_context() else "cli",
        project_storage=project_storage,
        instance_s3=instance_s3,
        policy=remote_policy(),
        # ``is True``: a stand-in configuration (a mock) answers any attribute.
        storage_only=getattr(CLI_config, "storage_only", False) is True,
    )


def s3_read_target_in_region(url: str, CLI_config=None) -> S3Target:
    """:func:`s3_read_target`, moved to its bucket's region (one lookup per bucket)."""
    return ensure_region(s3_read_target(url, CLI_config))


def s3_read_client(url: str, CLI_config=None) -> "S3Client":
    """boto3 client for reading ``url``: resolved target, in its bucket's region."""
    return s3_read_target_in_region(url, CLI_config).client()


def s3_read_storage_options(url: str, CLI_config=None) -> dict[str, str]:
    """polars ``storage_options`` for reading ``url``, same decision as :func:`s3_read_client`."""
    return s3_read_target_in_region(url, CLI_config).polars_options()


def _resolve_addresses(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise RemoteURLRejected(f"Could not resolve host '{host}'.")
    addresses = []
    for info in infos:
        try:
            addresses.append(ipaddress.ip_address(info[4][0]))
        except ValueError:
            continue
    if not addresses:
        raise RemoteURLRejected(f"Could not resolve host '{host}'.")
    return addresses


def _non_public_reason(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
    """The gateway's address rule, shared by the pre-check and the pinned connect."""
    if (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    ):
        return "non-public address"
    return None


def _rejected_address_message(host: str, reason: str) -> str:
    return f"Host '{host}' resolves to a {reason} and was rejected."


def validate_remote_url(url: str, policy: RemoteConfig | None = None) -> None:
    """Validate a user-supplied URL before any fetch. Raises ``RemoteURLRejected``.

    ``s3://`` URLs skip the DNS/IP checks: they are read through the object
    store client, with the credentials :func:`s3_read_target` resolves for
    them, not fetched over arbitrary HTTP. ``policy`` lets the redirect loop
    reuse one policy read across hops; callers normally leave it unset.
    """
    policy = policy if policy is not None else remote_policy()
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "s3") and not (scheme == "http" and policy.allow_http):
        raise RemoteURLRejected(
            "URL scheme not allowed. Use s3:// or https:// "
            "(http:// only when DEPICTIO_REMOTE_ALLOW_HTTP is set)."
        )

    if scheme == "s3":
        if not parsed.netloc:
            raise RemoteURLRejected("s3:// URL must include a bucket.")
        return

    host = (parsed.hostname or "").lower()
    if not host:
        raise RemoteURLRejected("URL has no host.")

    if host in _split_hosts(policy.url_denylist):
        raise RemoteURLRejected(f"Host '{host}' is denied by the administrator.")

    allowlist = _split_hosts(policy.url_allowlist)
    if allowlist:
        if host in allowlist:
            return  # explicit trust: bypass the private-range rejection
        raise RemoteURLRejected(f"Host '{host}' is not in the administrator allowlist.")

    for address in _resolve_addresses(host):
        reason = _non_public_reason(address)
        if reason:
            raise RemoteURLRejected(_rejected_address_message(host, reason))


def _gateway_client(url: str, timeout_s: float, policy: RemoteConfig) -> httpx.Client:
    """Client for one hop to ``url`` (already validated).

    Pinned to the addresses it validates at connect time, unless an allowlist
    is set (listed hosts skip the address rule) or an environment proxy carries
    the request: passing ``transport=`` would switch httpx's env proxies off,
    and the proxy resolves the name, so the plain client is kept there.
    """
    if _split_hosts(policy.url_allowlist) or proxy_applies(url):
        return httpx.Client(timeout=timeout_s, follow_redirects=False)
    transport = pinned_transport(_non_public_reason)
    return httpx.Client(timeout=timeout_s, follow_redirects=False, transport=transport)


def _follow_redirects(
    open_client: Callable[[str], httpx.Client], url: str, method: str, policy: RemoteConfig
) -> httpx.Response:
    """Follow up to ``policy.max_redirects`` hops manually, re-validating each.

    ``open_client(url)`` gives the client for each hop: a redirect may cross
    from a proxied host to a direct one, and the pinning choice is per host.
    """
    current = url
    for _ in range(policy.max_redirects + 1):
        client = open_client(current)
        request = client.build_request(method, current)
        response = client.send(request, stream=True)
        if response.is_redirect:
            response.close()
            location = response.headers.get("location")
            if not location:
                raise RemoteURLRejected("Redirect without a Location header.")
            current = str(httpx.URL(current).join(location))
            validate_remote_url(current, policy=policy)
            continue
        return response
    raise RemoteURLRejected(f"Too many redirects (> {policy.max_redirects}).")


@contextmanager
def open_validated_stream(
    url: str, *, timeout: float | None = None, method: str = "GET"
) -> Iterator[httpx.Response]:
    """Validate ``url`` through the gateway and open a streamed response for it.

    Runs :func:`validate_remote_url`, then follows redirects manually with
    every ``Location`` re-validated, capped at ``policy.max_redirects``. Yields
    the final (non-redirect) ``httpx.Response`` with its body unread; read it
    with ``iter_bytes`` and it is closed on exit. ``timeout`` defaults to
    ``policy.timeout_s``.

    Raises ``RemoteURLRejected`` on any policy failure. Transport errors and
    the response status are left to the caller (see :func:`bounded_download`
    for the sanitizing pattern). ``s3://`` URLs are rejected here: they are
    read through the object store client, never streamed over HTTP.
    """
    policy = remote_policy()
    validate_remote_url(url, policy=policy)
    if urlparse(url).scheme.lower() == "s3":
        raise RemoteURLRejected("s3:// URLs are read through the object store, not over HTTP.")
    timeout_s = policy.timeout_s if timeout is None else timeout
    with ExitStack() as clients:

        def open_client(hop_url: str) -> httpx.Client:
            return clients.enter_context(_gateway_client(hop_url, timeout_s, policy))

        try:
            response = _follow_redirects(open_client, url, method, policy)
        except AddressRejected as exc:  # rebinding caught at connect: same error as the check
            raise RemoteURLRejected(_rejected_address_message(exc.host, exc.reason)) from exc
        try:
            yield response
        finally:
            response.close()


def stream_to_file(response: httpx.Response, dest_path: str, max_bytes: int) -> int:
    """Write a streamed response body to ``dest_path``, aborting past ``max_bytes``.

    Shared by the gateway and the CLI's direct read path so both enforce the
    same cap. Returns the bytes written; raises ``RemoteURLRejected`` when the
    cap is exceeded (the caller removes the partial file).
    """
    written = 0
    with open(dest_path, "wb") as fh:
        for chunk in response.iter_bytes(chunk_size=_CHUNK_BYTES):
            written += len(chunk)
            if written > max_bytes:
                raise RemoteURLRejected(
                    f"Remote file exceeds the download cap ({max_bytes} bytes)."
                )
            fh.write(chunk)
    return written


def stream_to_text(response: httpx.Response, max_bytes: int) -> str:
    """Read a streamed response body as text, aborting past ``max_bytes``.

    Decodes with the response's declared charset (utf-8 when absent); undecodable
    bytes are replaced rather than raised, matching ``httpx.Response.text``.
    """
    buffer = bytearray()
    for chunk in response.iter_bytes(chunk_size=_CHUNK_BYTES):
        buffer.extend(chunk)
        if len(buffer) > max_bytes:
            raise RemoteURLRejected(
                f"Remote document exceeds the download cap ({max_bytes} bytes)."
            )
    return bytes(buffer).decode(response.encoding or "utf-8", errors="replace")


def stream_to_bytes(response: httpx.Response, max_bytes: int) -> bytes:
    """Read a streamed response body as bytes, aborting past ``max_bytes``."""
    buffer = bytearray()
    for chunk in response.iter_bytes(chunk_size=_CHUNK_BYTES):
        buffer.extend(chunk)
        if len(buffer) > max_bytes:
            raise RemoteURLRejected(f"Remote file exceeds the download cap ({max_bytes} bytes).")
    return bytes(buffer)


def _content_length(response: httpx.Response) -> int:
    size_header = response.headers.get("content-length")
    return int(size_header) if size_header and size_header.isdigit() else -1


def _probe_metadata(response: httpx.Response) -> dict:
    """``{"size", "etag"}`` out of a HEAD answer, which has to be a 2xx.

    A 404, or the 403 / 405 a presigned GET URL answers a HEAD with, describes
    an error body, not the file: it raises :class:`RemoteFetchFailed`, so the
    caller falls back to its URL + size identity hash and says so.
    """
    if not response.is_success:
        raise RemoteFetchFailed(f"The provided URL answered HEAD with HTTP {response.status_code}.")
    return {"size": _content_length(response), "etag": response.headers.get("etag", "")}


def probe_remote_url(url: str, timeout_s: float | None = None) -> dict:
    """HEAD the URL through the gateway. Returns ``{"size": int, "etag": str}``
    with ``size = -1`` when unknown. s3:// URLs return unknowns (probed later
    by the object-store client).

    Policy failures raise ``RemoteURLRejected``; reachability failures and a
    non-2xx answer raise the narrower :class:`RemoteFetchFailed` with a
    sanitized message.
    """
    if urlparse(url).scheme.lower() == "s3":
        validate_remote_url(url)
        return {"size": -1, "etag": ""}
    try:
        with open_validated_stream(url, timeout=timeout_s, method="HEAD") as response:
            return _probe_metadata(response)
    except RemoteURLRejected:
        raise
    except Exception as exc:
        # Sanitize: never echo internal fetch errors to clients.
        logger.warning(f"Remote probe failed for {url}: {exc}")
        raise RemoteFetchFailed("Could not reach the provided URL.")


def bounded_download(
    url: str,
    dest_path: str,
    max_bytes: int | None = None,
    timeout_s: float | None = None,
) -> int:
    """Stream the URL to ``dest_path`` through the gateway, enforcing a size cap.

    ``max_bytes`` and ``timeout_s`` default to the policy values. Returns the
    number of bytes written. Raises ``RemoteURLRejected`` on any safety failure
    and :class:`RemoteFetchFailed` on transport/HTTP failures (sanitized
    message); a partial file never survives either.
    """
    cap = remote_policy().max_download_bytes if max_bytes is None else max_bytes
    try:
        with open_validated_stream(url, timeout=timeout_s) as response:
            response.raise_for_status()
            return stream_to_file(response, dest_path, cap)
    except RemoteURLRejected:
        _cleanup_partial(dest_path)
        raise
    except Exception as exc:
        logger.warning(f"Remote download failed for {url}: {exc}")
        _cleanup_partial(dest_path)
        raise RemoteFetchFailed("Could not download the provided URL.")


def fetch_validated_text(
    url: str, *, max_bytes: int | None = None, timeout: float | None = None
) -> str:
    """GET a small text document (a manifest) through the gateway.

    Same validation, redirect and size rules as :func:`bounded_download`, held
    in memory instead of a temp file. ``max_bytes`` defaults to the policy cap.
    """
    cap = remote_policy().max_download_bytes if max_bytes is None else max_bytes
    try:
        with open_validated_stream(url, timeout=timeout) as response:
            response.raise_for_status()
            return stream_to_text(response, cap)
    except RemoteURLRejected:
        raise
    except Exception as exc:
        logger.warning(f"Remote fetch failed for {url}: {exc}")
        raise RemoteFetchFailed("Could not fetch the provided URL.")


def fetch_validated_bytes(
    url: str, *, max_bytes: int | None = None, timeout: float | None = None
) -> bytes:
    """GET a small binary document (an image) through the gateway, in memory.

    Same validation, redirect and size rules as :func:`fetch_validated_text`.
    """
    cap = remote_policy().max_download_bytes if max_bytes is None else max_bytes
    try:
        with open_validated_stream(url, timeout=timeout) as response:
            response.raise_for_status()
            return stream_to_bytes(response, cap)
    except RemoteURLRejected:
        raise
    except Exception as exc:
        logger.warning(f"Remote fetch failed for {url}: {exc}")
        raise RemoteFetchFailed("Could not fetch the provided URL.")


def _cleanup_partial(dest_path: str) -> None:
    """Never leave a partial download behind on failure."""
    try:
        os.unlink(dest_path)
    except OSError:
        pass


# ── CLI-context counterparts ────────────────────────────────────────────────
# The CLI reads without host gating (loopback and intranet hosts are the user's
# own), but with the very same policy timeout, redirect cap and size cap. They
# live here so no call site has to know the shape of ``RemoteConfig``, and so
# the CLI and gateway paths cannot drift apart. Unlike the gateway functions
# these do not sanitize failures: httpx's own error is what the user needs.


def _direct_client(policy: RemoteConfig, timeout: float | None = None) -> httpx.Client:
    return httpx.Client(
        timeout=policy.timeout_s if timeout is None else timeout,
        follow_redirects=True,
        max_redirects=policy.max_redirects,
    )


def direct_probe(url: str, timeout_s: float | None = None) -> dict:
    """CLI counterpart of :func:`probe_remote_url`, same ``{"size", "etag"}`` shape.

    A non-2xx answer raises :class:`RemoteFetchFailed`, as it does there.
    """
    with _direct_client(remote_policy(), timeout=timeout_s) as client:
        return _probe_metadata(client.head(url))


def direct_download(url: str, dest_path: str) -> int:
    """CLI counterpart of :func:`bounded_download`. Returns the bytes written.

    Removing a partial file on failure is the caller's job here, since the CLI
    owns the temp file it asked for.
    """
    policy = remote_policy()
    with _direct_client(policy) as client, client.stream("GET", url) as response:
        response.raise_for_status()
        return stream_to_file(response, dest_path, policy.max_download_bytes)


def direct_fetch_text(url: str) -> str:
    """CLI counterpart of :func:`fetch_validated_text`."""
    policy = remote_policy()
    with _direct_client(policy) as client, client.stream("GET", url) as response:
        response.raise_for_status()
        return stream_to_text(response, policy.max_download_bytes)


def direct_fetch_bytes(url: str, *, max_bytes: int | None = None) -> bytes:
    """CLI counterpart of :func:`fetch_validated_bytes`."""
    policy = remote_policy()
    cap = policy.max_download_bytes if max_bytes is None else max_bytes
    with _direct_client(policy) as client, client.stream("GET", url) as response:
        response.raise_for_status()
        return stream_to_bytes(response, cap)
