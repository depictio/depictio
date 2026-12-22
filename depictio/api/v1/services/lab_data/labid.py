"""LabID as a :class:`~.source.LabDataSource`. GET requests only.

LabID wraps every field of its answers as ``{"name", "category", "value"}``,
which its published schema does not say: :func:`_value` reads both spellings.
A file is downloaded through a signed link that is valid for an hour and asked
for right before the download, so none is ever stored.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import httpx

from depictio.api.v1.configs.settings_models import LabDataPlatform

from .source import (
    LabDataError,
    LabFile,
    LabFileUnavailable,
    LabScope,
    LabScopePage,
    ScopeKind,
)

_SCOPE_PATHS: dict[ScopeKind, str] = {
    "study": "core/studies/",
    "project": "core/projects/",
    "collection": "data_management/datasetcollections/",
}
_SCOPE_FILTERS: dict[ScopeKind, str] = {
    "study": "study_id",
    "project": "project_id",
    "collection": "datasetcollection_id",
}
_FILES = "data_management/datafilecopies/"
SCOPES_PER_PAGE = 50
FILES_PER_PAGE = 500
_CHUNK = 1024 * 1024


class _HideQueries(logging.Filter):
    """Cut the query out of the URLs httpx logs: a signed link is an access by itself."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                f"{str(arg).split('?', 1)[0]}?..."
                if isinstance(arg, httpx.URL) and arg.query
                else arg
                for arg in record.args
            )
        return True


logging.getLogger("httpx").addFilter(_HideQueries())


def clean_token(token: str) -> str:
    """The bare token out of what a user pasted; refused when it cannot be one."""
    token = re.sub(r"^(authorization:\s*)?(bearer|token)\s+", "", token.strip(), flags=re.I)
    if not re.fullmatch(r"[\x21-\x7e]{8,8192}", token):
        raise LabDataError("This does not look like an access token.", "lab_token_invalid", 422)
    return token


def _authorization(token: str) -> str:
    # A JWT has three dot-separated parts; an API token has none.
    return f"{'Bearer' if token.count('.') == 2 else 'Token'} {token}"


def _value(record: dict[str, Any], key: str, default: Any = None) -> Any:
    raw = record.get(key)
    if isinstance(raw, dict) and "category" in raw:
        raw = raw.get("value")
    return default if raw is None else raw


def _name(record: dict[str, Any]) -> str:
    raw = _value(record, "name", "")
    return str(raw.get("name", "") if isinstance(raw, dict) else raw)


def _uuid(value: str) -> str:
    try:
        return str(UUID(str(value)))
    except ValueError as exc:
        raise LabDataError("Not a valid LabID identifier.", "lab_id_invalid", 422) from exc


class LabIDSource:
    def __init__(
        self,
        platform: LabDataPlatform,
        token: str,
        *,
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self._platform = platform
        self._base = platform.url.rstrip("/")
        self._api = httpx.Client(
            base_url=f"{self._base}/api/v2/",
            headers={"Authorization": _authorization(clean_token(token))},
            timeout=timeout_s,
            follow_redirects=False,
            transport=transport,
        )
        # Apart from the API client: the token never goes with a signed link.
        # The bytes as they are stored: a ``.gz`` must not arrive unpacked.
        self._files = httpx.Client(
            headers={"Accept-Encoding": "identity"},
            timeout=timeout_s,
            follow_redirects=False,
            transport=transport,
        )

    def __enter__(self) -> LabIDSource:
        return self

    def __exit__(self, *exc: object) -> None:
        self._api.close()
        self._files.close()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        label = self._platform.label
        try:
            response = self._api.get(path, params=params)
        except httpx.HTTPError as exc:
            # The type only: an httpx message can quote the URL.
            raise LabDataError(
                f"{label} did not answer ({type(exc).__name__}). Try again in a moment.",
                "lab_unreachable",
            ) from None
        # Never a 401 of ours: the viewer would sign the user out of Depictio.
        if response.status_code == 401:
            raise LabDataError(
                f"{label} refused the token: it is wrong or has expired.",
                "lab_token_refused",
                422,
            )
        if response.status_code == 403:
            raise LabDataError(f"Your {label} account cannot read this.", "lab_forbidden", 422)
        if response.status_code == 404:
            raise LabDataError(f"{label} does not have this, or hides it.", "lab_not_found", 404)
        if response.status_code == 406:
            raise LabFileUnavailable(f"{label} does not offer this file for download.")
        if not response.is_success:
            raise LabDataError(
                f"{label} answered with an error (HTTP {response.status_code}).", "lab_failed"
            )
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise LabDataError(f"{label} sent an answer Depictio cannot read.", "lab_failed")
        return body

    def _scope(self, kind: ScopeKind, record: dict[str, Any]) -> LabScope:
        parent = _value(record, "project")
        count = _value(record, "number_of_datasets")
        return LabScope(
            kind=kind,
            id=str(_value(record, "id", "")),
            name=_name(record),
            description=str(_value(record, "description", "")),
            parent=str(parent.get("name") or "") or None if isinstance(parent, dict) else None,
            dataset_count=count if isinstance(count, int) else None,
        )

    def list_scopes(self, kind: ScopeKind, search: str, page: int) -> LabScopePage:
        params: dict[str, Any] = {
            "page": page,
            "page_size": SCOPES_PER_PAGE,
            "deleted": "false",
            "ordering": "-modified",
        }
        if search.strip():
            params["search"] = search.strip()
        body = self._get(_SCOPE_PATHS[kind], params)
        items = [self._scope(kind, record) for record in body.get("results") or []]
        return LabScopePage(
            items=items,
            total=int(body.get("total") or len(items)),
            page=page,
            pages=int(body.get("total_pages") or 1),
        )

    def get_scope(self, kind: ScopeKind, scope_id: str) -> LabScope:
        body = self._get(f"{_SCOPE_PATHS[kind]}{_uuid(scope_id)}/")
        record = body.get("results")
        return self._scope(kind, record if isinstance(record, dict) else body)

    def list_files(self, scope: LabScope, limit: int) -> list[LabFile]:
        files: dict[str, LabFile] = {}
        page = 1
        while True:
            body = self._get(
                _FILES,
                {
                    _SCOPE_FILTERS[scope.kind]: _uuid(scope.id),
                    "is_primary_copy": "true",
                    "deleted": "false",
                    # A stable order, or a file could fall between two pages.
                    "ordering": "id",
                    "page": page,
                    "page_size": FILES_PER_PAGE,
                },
            )
            total = int(body.get("total") or 0)
            if total > limit:
                raise LabDataError(
                    f"This holds {total:,} files; at most {limit:,} can be listed. "
                    "Choose a smaller study or a collection.",
                    "lab_too_many_files",
                    422,
                )
            for record in body.get("results") or []:
                if _value(record, "download_url") == "disabled":
                    raise LabDataError(
                        f"File downloads are turned off on {self._platform.label}.",
                        "lab_downloads_off",
                        422,
                    )
                file = self._file(record)
                if file is not None:
                    files[file.id] = file
            if page >= int(body.get("total_pages") or 1):
                return list(files.values())
            page += 1

    @staticmethod
    def _file(record: dict[str, Any]) -> LabFile | None:
        """The file of a record, or None for one that is not on line now."""
        status = _value(record, "status")
        status = status.get("value") if isinstance(status, dict) else status
        if status != "ONLINE" or _value(record, "removed_date"):
            return None
        size = _value(record, "filesize")
        datasets = [d for d in _value(record, "datasets", []) if isinstance(d, dict)]
        location = str(_value(record, "uri", ""))
        return LabFile(
            id=str(_value(record, "id", "")),
            name=str(_value(record, "shortname", "")) or location.rsplit("/", 1)[-1],
            location=location,
            size=size if isinstance(size, int) else None,
            checksum=str(_value(record, "checksum", "")),
            modified=str(_value(record, "modified", "")),
            datasets=[str(d.get("name") or "") for d in datasets],
            dataset_ids=[str(d.get("id") or "") for d in datasets],
        )

    def _download_url(self, url: str) -> str:
        """``url`` once its host is one the administrator named.

        A LabID behind a proxy can write its own links as ``http://``: on the
        platform's own host, the configured scheme wins.
        """
        link, platform = urlsplit(url), urlsplit(self._base)
        if link.hostname and link.hostname == platform.hostname:
            return urlunsplit((platform.scheme, platform.netloc, link.path, link.query, ""))
        if link.scheme == "https" and link.hostname in self._platform.download_hosts:
            return url
        raise LabDataError(
            f"{self._platform.label} keeps this file on a server Depictio is not allowed to "
            "read. An administrator can add it to the platform's download_hosts.",
            "lab_download_host",
            422,
        )

    @contextmanager
    def open_file(self, file_id: str) -> Iterator[Iterator[bytes]]:
        signed = self._get(f"{_FILES}{_uuid(file_id)}/signed-download-url/")
        url = self._download_url(str(signed.get("url") or ""))
        label = self._platform.label
        try:
            with self._files.stream("GET", url) as response:
                if response.status_code in (404, 406):
                    raise LabFileUnavailable(f"{label} could not find this file on its storage.")
                if response.status_code != 200:
                    raise LabDataError(
                        f"The download was refused (HTTP {response.status_code}).", "lab_failed"
                    )
                yield response.iter_raw(_CHUNK)
        except httpx.HTTPError as exc:
            raise LabDataError(
                f"The download was cut short ({type(exc).__name__}).", "lab_unreachable"
            ) from None

    def web_url(self, scope: LabScope) -> str | None:
        # LabID's own pages redirect ``/<id>`` to the object's page, whatever it is.
        return f"{self._base}/{scope.id}"
