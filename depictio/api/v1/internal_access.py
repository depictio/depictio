"""Anonymous read-only access from internal networks (#1526).

An instance behind single sign-on can let colleagues on the internal network
open selected projects without signing in. Three things must all hold for a
request to get in, and each one fails closed:

1. **The instance opted in**: ``DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ENABLED``, a
   non-empty ``..._ALLOWED_NETWORKS`` and a non-empty ``..._ALLOWED_HOSTS``. Ignored in public and single-user mode,
   which answer token-less requests their own way.
2. **The request comes from an allowed network**: the client address is the
   TCP peer, unless that peer is a trusted proxy (``..._TRUSTED_PROXIES``), whose
   ``X-Forwarded-For`` (walked from the right, skipping trusted hops) or
   ``X-Real-IP`` names the client. Any other peer is judged by its own
   address, and refused when it carries a forwarding header (it is a proxy
   nobody vouches for: the bundled nginx when the trusted proxies were left
   out). A malformed header refuses the request, and so does an address that
   is itself a trusted proxy. A request the browser marks as made by a page on
   another site (``Sec-Fetch-Site``) is refused whatever CORS allows. The
   request must also name the instance by one of ``..._ALLOWED_HOSTS`` (DNS
   rebinding): the list is required, and an empty one keeps the feature off.
3. **The route is a read listed here** (``READ_ROUTES``, plus ``EXPORT_ROUTES``
   when ``..._EXPORTS_ENABLED``). Every other route keeps answering a
   token-less request with 401, so a route added later never lets the reader
   in by accident. A request that carries a token, even an invalid one, never
   becomes the reader either.

What the reader may then see is decided by ``depictio.api.v1.permissions``: the
projects whose owner set ``Project.internal_anonymous_read`` and nothing else
(not ``is_public``, not the ``"*"`` wildcard), at viewer level.

**The public scope.** On an instance that also sets
``DEPICTIO_AUTH_ANONYMOUS_PUBLIC_PROJECTS_ENABLED``, a token-less request that
is not an internal one (any address, any host name) becomes the same principal
with the *public* scope: it reads only the projects whose owner chose the
"Public" visibility (``Project.anonymous_read`` with ``is_public``), through
the same ``READ_ROUTES`` and never through ``EXPORT_ROUTES``. A request a page on
another site made (``Sec-Fetch-Site``) is refused here too. An internal reader
reads both its own projects and the public ones. The scope is a byte of the id
(``permissions.reader_scope``), so a shim carrying only the id keeps it.

The reader is never stored. Its id is an ObjectId with a fixed prefix
(``permissions.INTERNAL_READER_ID_PREFIX``) followed by a keyed hash of the
client address and the browser's random session id
(``X-Depictio-Internal-Session``): two visitors get two ids, so the per-user
job ownership of exports keeps one visitor out of another's jobs, and no token
can ever resolve to it (``get_current_user`` refuses such an id outright).
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re
from functools import lru_cache
from typing import Any, ClassVar
from urllib.parse import urlsplit

from bson import ObjectId
from fastapi import Request
from pydantic import Field

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.permissions import (
    ANONYMOUS_READ_FLAG,
    INTERNAL_READ_FLAG,
    INTERNAL_READER_ID_PREFIX,
    READER_SCOPE_INTERNAL,
    READER_SCOPE_PUBLIC,
    anonymous_public_projects_active,
    is_internal_reader,
    is_internal_reader_id,
    reader_project_query,
    reader_scope,
    scope_byte,
)
from depictio.models.models.users import User

__all__ = [
    "ANONYMOUS_READ_FLAG",
    "EXPORT_ROUTES",
    "INTERNAL_READ_FLAG",
    "READER_EMAIL",
    "PUBLIC_READER_EMAIL",
    "READ_ROUTES",
    "SESSION_HEADER",
    "InternalReader",
    "client_ip_if_internal",
    "exports_enabled",
    "foreign_browser_request",
    "internal_access_active",
    "is_internal_reader",
    "is_internal_reader_id",
    "public_reader_active",
    "reader_for_request",
    "reader_id",
    "reader_rate_scope",
    "readonly_offer",
    "relayed_by_untrusted_proxy",
    "resolve_client_ip",
    "trusted_proxy_networks",
]

#: Header carrying the browser tab's random session id. It only separates two
#: visitors behind one address (their export jobs); it grants nothing.
SESSION_HEADER = "x-depictio-internal-session"
_SESSION_RE = re.compile(r"[A-Za-z0-9_-]{16,128}")

#: Shown wherever a user's email is: never a real mailbox, never stored.
READER_EMAIL = "internal-reader@depictio.internal"
PUBLIC_READER_EMAIL = "public-reader@depictio.internal"

#: ``User.password`` must look like a bcrypt hash; this one matches no password
#: (it is not a valid hash), and the reader never reaches a password check.
_NO_PASSWORD = "$2b$internal-reader-has-no-password"

_IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
_IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


class InternalReader(User):
    """The read-only principal of a token-less internal visitor. Never stored."""

    is_internal_reader: ClassVar[bool] = True
    #: The client address the request was admitted from (for per-IP limits).
    client_ip: str = Field(default="", exclude=True)
    #: Whether the request carried a well-formed session id.
    has_session: bool = Field(default=False, exclude=True)
    #: ``"internal"`` (from an allowed network) or ``"public"`` (from anywhere).
    reader_scope: str = Field(default=READER_SCOPE_INTERNAL, exclude=True)


# ---------------------------------------------------------------------------
# Routes the reader may reach. Keyed by the endpoint function (module,
# qualified name), which FastAPI puts in the request scope once routed. Every
# entry is a read gated at viewer level on the project; the tests check each
# one exists and refuses an unflagged project.
# ---------------------------------------------------------------------------

_E = "depictio.api.v1.endpoints."
_DASH = _E + "dashboards_endpoints.routes"
_PROJ = _E + "projects_endpoints.routes"
_DC = _E + "datacollections_endpoints.routes"
_DT = _E + "deltatables_endpoints.routes"
_AV = _E + "advanced_viz_endpoints.routes"
_FILES = _E + "files_endpoints.routes"
_LINKS = _E + "links_endpoints.routes"
_SERVERLESS = _E + "serverless_endpoints.routes"
_NOTEBOOK = _E + "dashboards_endpoints.notebook_export"

#: Reads of a dashboard, its project and its data (viewer level).
READ_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        # dashboards: listing, the document (and its ?version= preview), renders
        (_DASH, "list_dashboards"),
        (_DASH, "get_dashboard"),
        (_DASH, "get_tabs"),
        (_DASH, "get_cross_tab_components"),
        (_DASH, "get_floating_components"),
        (_DASH, "render_figure_endpoint"),
        (_DASH, "render_table_endpoint"),
        (_DASH, "render_map_endpoint"),
        (_DASH, "render_image_paths_endpoint"),
        (_DASH, "render_jbrowse_endpoint"),
        (_DASH, "render_multiqc_endpoint"),
        (_DASH, "render_multiqc_general_stats_endpoint"),
        (_DASH, "bulk_compute_cards"),
        (_DASH, "bulk_get_component_data_endpoint"),
        (_DASH, "get_component_data_endpoint"),
        (_DASH, "filter_options_endpoint"),
        (_DASH, "funnel_values_endpoint"),
        (_DASH, "text_filter_matches_endpoint"),
        (_DASH, "resolve_groups_endpoint"),
        (_DASH, "data_version_status_endpoint"),
        (_DASH, "map_data_endpoint"),
        (_DASH, "jbrowse_calls_endpoint"),
        (_DASH, "jbrowse_call_density_endpoint"),
        # projects: the listing and one project
        (_PROJ, "get_all_projects"),
        (_PROJ, "get_project_from_id"),
        (_PROJ, "get_project_from_dashboard_id"),
        # data collections: what a filter or a table needs to know of its columns
        (_DC, "specs"),
        (_DC, "polars_schema"),
        (_DC, "get_tag_from_id"),
        (_DT, "specs"),
        (_DT, "get_shape"),
        (_DT, "get_unique_values"),
        (_DT, "get_card_metric"),
        (_DT, "get_breakdown"),
        (_DT, "get_breakdown_filtered"),
        (_DT, "get_ranked_values"),
        (_DT, "get_row_values"),
        # advanced visualisations: data, computes and their polls
        (_AV, "list_kinds"),
        (_AV, "fetch_advanced_viz_data"),
        # the same read as an Arrow IPC stream (GenomeSpy tiles): same gate, same data
        (_AV, "fetch_advanced_viz_data_arrow"),
        (_AV, "get_geojson"),
        (_AV, "get_phylogeny_newick"),
        (_AV, "dispatch_compute_complex_heatmap"),
        (_AV, "dispatch_compute_contact_map"),
        (_AV, "dispatch_compute_coverage_track"),
        (_AV, "dispatch_compute_embedding"),
        (_AV, "dispatch_compute_group_compare"),
        (_AV, "dispatch_compute_sankey"),
        (_AV, "dispatch_compute_upset"),
        (_AV, "poll_compute_complex_heatmap"),
        (_AV, "poll_compute_contact_map"),
        (_AV, "poll_compute_coverage_track"),
        (_AV, "poll_compute_embedding"),
        (_AV, "poll_compute_group_compare"),
        (_AV, "poll_compute_sankey"),
        (_AV, "poll_compute_upset"),
        # media: signed image URLs, a genome browser's indexed files
        (_FILES, "sign_serve_images"),
        (_FILES, "list_indexed_files"),
        (_FILES, "get_indexed_file_url"),
        # cross-collection filtering
        (_LINKS, "resolve_link"),
        # whether the export button shows (answers false unless exports are on)
        (_SERVERLESS, "can_export_static"),
    }
)

#: Offline copies, behind ``internal_anonymous_exports_enabled`` (and the
#: export features' own switches), limited per client address.
EXPORT_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        (_SERVERLESS, "preflight_export_static"),
        (_SERVERLESS, "dispatch_export_static"),
        (_SERVERLESS, "poll_export_static"),
        (_SERVERLESS, "download_export_static"),
        (_NOTEBOOK, "notebook_export_render"),
        (_NOTEBOOK, "notebook_export_render_status"),
        (_NOTEBOOK, "notebook_export_render_download"),
    }
)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@lru_cache(maxsize=32)
def _parse_networks(entries: tuple[str, ...]) -> tuple[_IPNetwork, ...]:
    networks = tuple(ipaddress.ip_network(entry, strict=False) for entry in entries)
    if any(n.prefixlen == 0 for n in networks):
        raise ValueError("a /0 range covers every address")
    return networks


def _configured_networks(field: str) -> tuple[_IPNetwork, ...] | None:
    """The CIDRs of an auth setting, or ``None`` when one does not parse.

    The settings validator already refuses a bad entry at startup; this guards
    a value changed at runtime (tests patch them), and its caller fails closed.
    """
    raw = getattr(settings.auth, field, None) or []
    if isinstance(raw, str):
        raw = raw.split(",")
    entries = tuple(str(e).strip() for e in raw if str(e).strip())
    try:
        return _parse_networks(entries)
    except ValueError as exc:
        logger.error(f"Internal read-only access: {field} is invalid ({exc}); refusing.")
        return None


def trusted_proxy_networks() -> tuple[_IPNetwork, ...]:
    """Every proxy whose forwarded headers are believed.

    ``DEPICTIO_AUTH_TRUSTED_PROXIES`` (every per-address limit) plus
    ``..._INTERNAL_ANONYMOUS_TRUSTED_PROXIES`` (the read-only access that named
    them first). Empty: no forwarded header is believed.
    """
    return (_configured_networks("trusted_proxies") or ()) + (
        _configured_networks("internal_anonymous_trusted_proxies") or ()
    )


def _configured_hosts() -> frozenset[str]:
    """The host names internal visitors may address, lowercased."""
    raw = getattr(settings.auth, "internal_anonymous_allowed_hosts", None) or []
    if isinstance(raw, str):
        raw = raw.split(",")
    return frozenset(h for h in (str(e).strip().lower().rstrip(".") for e in raw) if h)


#: Whether the missing host list was already reported (once per process: the
#: check runs on every token-less request).
_missing_hosts_reported = False


def internal_access_active() -> bool:
    """Whether the instance offers internal read-only access at all."""
    global _missing_hosts_reported
    auth = settings.auth
    if not bool(getattr(auth, "internal_anonymous_enabled", False)):
        return False
    if auth.is_public_mode or auth.is_single_user_mode:
        return False
    if not _configured_networks("internal_anonymous_allowed_networks"):
        return False
    if not _configured_hosts():
        if not _missing_hosts_reported:
            _missing_hosts_reported = True
            logger.error(
                "Internal read-only access: internal_anonymous_allowed_hosts is empty "
                "(DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_HOSTS is required); refusing."
            )
        return False
    return True


def public_reader_active() -> bool:
    """Whether a token-less visitor from anywhere may read the "Public" projects."""
    return anonymous_public_projects_active()


def exports_enabled() -> bool:
    """Whether internal readers may also take offline copies."""
    return internal_access_active() and bool(
        getattr(settings.auth, "internal_anonymous_exports_enabled", False)
    )


# ---------------------------------------------------------------------------
# Client address
# ---------------------------------------------------------------------------


def _parse_ip(value: str | None) -> _IPAddress | None:
    if value is None:
        return None
    text = value.strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    if not text:
        return None
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _in_networks(address: _IPAddress, networks: tuple[_IPNetwork, ...]) -> bool:
    return any(address.version == n.version and address in n for n in networks)


def _header_values(request: Request, name: str) -> list[str]:
    """Every value of a header (a proxy may repeat it), tolerating a plain dict."""
    headers = request.headers
    getlist = getattr(headers, "getlist", None)
    if getlist is not None:
        return list(getlist(name))
    value = headers.get(name)
    return [] if value is None else [value]


def resolve_client_ip(request: Request) -> str | None:
    """The visitor's address as far as this server can trust it, or ``None``.

    The TCP peer, unless it is a trusted proxy. Then the rightmost
    ``X-Forwarded-For`` hop that is not itself a trusted proxy (each proxy
    appends the address it saw, so everything left of the first untrusted hop
    could have been written by the client), else ``X-Real-IP``, else the peer.
    A forwarded value that is not an address answers ``None``: the caller
    refuses rather than guessing.
    """
    client = getattr(request, "client", None)
    peer = _parse_ip(getattr(client, "host", None))
    if peer is None:
        return None
    trusted = trusted_proxy_networks()
    if not trusted or not _in_networks(peer, trusted):
        return str(peer)

    forwarded = _header_values(request, "x-forwarded-for")
    if forwarded:
        hops = [_parse_ip(hop) for value in forwarded for hop in value.split(",")]
        if not hops or any(hop is None for hop in hops):
            return None
        for hop in reversed(hops):
            assert hop is not None
            if not _in_networks(hop, trusted):
                return str(hop)
        first = hops[0]
        assert first is not None
        return str(first)

    real_ip = request.headers.get("x-real-ip")
    if real_ip is not None:
        address = _parse_ip(real_ip)
        return str(address) if address is not None else None
    return str(peer)


def _request_host(request: Request) -> str | None:
    """The Host header's name, lowercased, without port or trailing dot."""
    raw = request.headers.get("host")
    if not raw:
        return None
    try:
        host = urlsplit(f"//{raw.strip()}").hostname
    except ValueError:
        return None
    return host.rstrip(".") if host else None


def host_allowed(request: Request) -> bool:
    """Whether the request names the instance by one of its internal host names.

    A request for any other name, or for none, is refused, and so is every
    request when no list is configured: a page that re-pointed its own name at
    the instance (DNS rebinding) reads it as that name, not as the instance's.
    """
    allowed = _configured_hosts()
    host = _request_host(request)
    return bool(allowed) and host is not None and host in allowed


#: Headers a proxy adds to say whom it relays. A browser never sends them.
_FORWARDING_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded")

#: What a browser's ``Sec-Fetch-Site`` says of a request a page on another
#: origin made. The reader needs no credential, so CORS is all that would keep
#: such a page from reading its answer, and an operator may relax CORS.
_FOREIGN_FETCH_SITES = frozenset({"cross-site", "same-site"})


def relayed_by_untrusted_proxy(request: Request) -> bool:
    """Whether a peer outside ``..._TRUSTED_PROXIES`` relayed someone else.

    Its forwarding headers say it is a proxy, and nobody vouches for whom it
    relays: judging the request by the proxy's own address would admit every
    visitor behind it. That is the bundled nginx (whose container or pod
    address may well fall inside an internal range) when the trusted proxies
    were left out, and it is refused rather than guessed at.
    """
    client = getattr(request, "client", None)
    peer = _parse_ip(getattr(client, "host", None))
    trusted = trusted_proxy_networks()
    if peer is not None and trusted and _in_networks(peer, trusted):
        return False
    return any(request.headers.get(name) is not None for name in _FORWARDING_HEADERS)


def foreign_browser_request(request: Request) -> bool:
    """Whether the browser says a page on another origin made this request."""
    site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    return site in _FOREIGN_FETCH_SITES


def client_ip_if_internal(request: Request | None) -> str | None:
    """The client address when the feature is on and it is allowed, else ``None``."""
    if request is None or not internal_access_active():
        return None
    if not host_allowed(request):
        return None
    if foreign_browser_request(request):
        # A page elsewhere, opened by a browser on the internal network, must
        # not read through it whatever CORS allows (``"*"`` needs no credential).
        return None
    if relayed_by_untrusted_proxy(request):
        logger.debug(
            "Internal read-only access: a peer outside the trusted proxies relayed this "
            "request; refusing."
        )
        return None
    ip = resolve_client_ip(request)
    address = _parse_ip(ip)
    allowed = _configured_networks("internal_anonymous_allowed_networks")
    if address is None or not allowed or not _in_networks(address, allowed):
        return None
    # A proxy is never the visitor: when every hop was a trusted proxy (or one
    # called without forwarding anyone), nobody vouches for who is behind it.
    # This is also what keeps an allowed range that overlaps the cluster's own
    # proxies from admitting whatever they relay.
    trusted = trusted_proxy_networks()
    if trusted and _in_networks(address, trusted):
        return None
    return str(address)


# ---------------------------------------------------------------------------
# The principal
# ---------------------------------------------------------------------------


def _session_id(request: Request) -> str:
    raw = request.headers.get(SESSION_HEADER) or ""
    return raw if _SESSION_RE.fullmatch(raw) else ""


def reader_id(client_ip: str, session: str, scope: str = READER_SCOPE_INTERNAL) -> ObjectId:
    """The reader's id for this address and session: fixed prefix, scope byte, keyed hash."""
    key = str(settings.auth.internal_api_key).encode()
    digest = hmac.new(
        key, f"{scope}-reader|{client_ip}|{session}".encode(), hashlib.sha256
    ).digest()
    return ObjectId(INTERNAL_READER_ID_PREFIX + scope_byte(scope) + digest[:6])


def _route_key(request: Request) -> tuple[str, str] | None:
    endpoint = request.scope.get("endpoint")
    if endpoint is None:
        return None
    module = getattr(endpoint, "__module__", None)
    name = getattr(endpoint, "__qualname__", None) or getattr(endpoint, "__name__", None)
    if not module or not name:
        return None
    return module, name


def route_admits_reader(request: Request, scope: str = READER_SCOPE_INTERNAL) -> bool:
    """Whether the routed endpoint is one the reader may reach.

    A public reader never reaches the export routes: an offline copy of a
    public project is the pre-built public download (#1480), when offered.
    """
    key = _route_key(request)
    if key is None:
        return False
    if key in READ_ROUTES:
        return True
    return scope == READER_SCOPE_INTERNAL and key in EXPORT_ROUTES and exports_enabled()


def _public_client_ip(request: Request) -> str | None:
    """The address a public reader is counted by, or ``None`` to refuse it.

    No network or host requirement (the public projects are the internet's),
    but a page on another site still never reads through a visitor's browser.
    """
    if not public_reader_active() or foreign_browser_request(request):
        return None
    return resolve_client_ip(request) or "unknown"


def reader_for_request(request: Request | None) -> InternalReader | None:
    """The anonymous reader for a token-less request, or ``None`` to refuse it.

    Internal first (it reads more); otherwise, where the instance opens
    "Public" projects to everyone, the public reader.
    """
    if request is None:
        return None
    scope = READER_SCOPE_INTERNAL
    client_ip = client_ip_if_internal(request)
    if client_ip is None:
        scope = READER_SCOPE_PUBLIC
        client_ip = _public_client_ip(request)
    if client_ip is None:
        return None
    if not route_admits_reader(request, scope):
        logger.debug(
            f"Anonymous read-only access ({scope}): {request.method} {request.url.path} "
            "is not a route the reader may use."
        )
        return None
    session = _session_id(request)
    return InternalReader(
        id=reader_id(client_ip, session, scope),  # ty: ignore[invalid-argument-type]
        email=READER_EMAIL if scope == READER_SCOPE_INTERNAL else PUBLIC_READER_EMAIL,
        password=_NO_PASSWORD,
        is_admin=False,
        is_anonymous=True,
        is_active=True,
        is_verified=False,
        client_ip=client_ip,
        has_session=bool(session),
        reader_scope=scope,
    )


def reader_rate_scope(user: Any) -> str | None:
    """The per-address rate-limit key of a reader, or ``None`` for anyone else.

    Keyed by the address this module admitted the request from, not by
    ``rate_limit._client_ip``: that one trusts ``X-Real-IP`` from any private
    peer, which on an internal network is everyone.
    """
    if not is_internal_reader(user):
        return None
    ip = getattr(user, "client_ip", "") or ""
    prefix = "public-ip" if reader_scope(user) == READER_SCOPE_PUBLIC else "internal-ip"
    return f"{prefix}:{ip or 'unknown'}"


def flagged_project_exists(scope: str = READER_SCOPE_INTERNAL) -> bool:
    """Whether any project lets a reader of ``scope`` in (for the SPA's offer)."""
    from depictio.api.v1.db import projects_collection

    probe = ObjectId(INTERNAL_READER_ID_PREFIX + scope_byte(scope) + bytes(6))
    try:
        return projects_collection.find_one(reader_project_query(probe), {"_id": 1}) is not None
    except Exception as exc:  # noqa: BLE001 - an offer is not worth a failed page
        logger.warning(f"Anonymous read-only access: project lookup failed ({exc}).")
        return False


def readonly_offer(request: Request | None) -> dict:
    """What the sign-in page may offer this client without an account.

    ``{"available", "exports", "scope"}``: ``scope`` is ``"internal"`` when the
    request comes from an allowed internal network, ``"public"`` when the
    instance opens "Public" projects to everyone, ``None`` otherwise.
    ``available`` once a project is readable in that scope.
    """
    if request is not None and client_ip_if_internal(request) is not None:
        available = flagged_project_exists(READER_SCOPE_INTERNAL)
        return {
            "available": available,
            "exports": bool(available and exports_enabled()),
            "scope": READER_SCOPE_INTERNAL,
        }
    if request is not None and _public_client_ip(request) is not None:
        return {
            "available": flagged_project_exists(READER_SCOPE_PUBLIC),
            "exports": False,
            "scope": READER_SCOPE_PUBLIC,
        }
    return {"available": False, "exports": False, "scope": None}
