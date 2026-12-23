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
    LabAccount,
    LabDataError,
    LabDataset,
    LabFile,
    LabFileUnavailable,
    LabScope,
    LabScopePage,
    ScopeKind,
    Whose,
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
_DATASETS = "data_management/datasets/"
#: Fields shown under a name of ours; annotations keep the name LabID gives them.
_DETAILS = {"design": "Design", "pubmed_id": "PubMed", "contributors": "Contributors"}
_DATASET_DETAILS = {
    "parent_samples": "Sample",
    "assay": "Assay",
    "dataset_type": "Dataset type",
    "qc": "QC",
    "workflow": "Workflow",
    "workflowrun": "Workflow run",
    "owner": "Owner",
    "owned_by": "Lab",
    "created": "Created",
    "description": "Description",
}
_ANNOTATIONS = ("annotationtype", "custompropertytype")
_ANY_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
SCOPES_PER_PAGE = 50
FILES_PER_PAGE = 500
DATASETS_PER_PAGE = 200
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


def _text(value: Any) -> str:
    """A LabID value as one line: a person, a term, a number with its unit, a list."""
    if isinstance(value, list):
        return ", ".join(text for text in map(_text, value) if text)
    if isinstance(value, dict):
        if value.get("number") is not None:
            return f"{_text(value['number'])} {_text(value.get('unit'))}".strip()
        for key in ("full_name", "label", "name", "value", "username"):
            if value.get(key):
                return _text(value[key])
        parts = (value.get(key) for key in ("first_name", "middle_name", "last_name"))
        return " ".join(str(part) for part in parts if part)
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return "" if value is None else str(value).strip()


def _details(record: dict[str, Any], fields: dict[str, str]) -> list[tuple[str, str]]:
    """The named ``fields`` and the annotations that hold something."""
    found = [(label, _text(_value(record, key))) for key, label in fields.items()]
    for raw in record.values():
        if isinstance(raw, dict) and raw.get("category") in _ANNOTATIONS:
            found.append((str(raw.get("name") or ""), _text(raw.get("value"))))
    return [(name, text) for name, text in found if name and text]


def _linked_ids(record: dict[str, Any]) -> list[tuple[str, str]]:
    """The ids of the sample and the assay a dataset names."""
    found = []
    for key, label in (("parent_samples", "Sample ID"), ("assay", "Assay ID")):
        linked = _value(record, key) or []
        items = linked if isinstance(linked, list) else [linked]
        ids = [str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")]
        if ids:
            found.append((label, ", ".join(ids)))
    return found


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
        parent = parent if isinstance(parent, dict) else {}
        count = _value(record, "number_of_datasets")
        studies = _value(record, "studies")
        return LabScope(
            kind=kind,
            id=str(_value(record, "id", "")),
            name=_name(record),
            description=str(_value(record, "description", "")),
            parent=str(parent.get("name") or "") or None,
            parent_id=str(parent.get("id") or "") or None,
            owner=_text(_value(record, "owner")) or None,
            lab=_text(_value(record, "owned_by")) or None,
            created=str(_value(record, "created", "")),
            modified=str(_value(record, "modified", "")),
            dataset_count=count if isinstance(count, int) else None,
            study_count=(
                sum(not (isinstance(s, dict) and s.get("deleted")) for s in studies)
                if isinstance(studies, list)
                else None
            ),
            details=_details(record, _DETAILS),
        )

    def account(self) -> LabAccount:
        body = self._get("users/me/")
        record = body.get("results")
        record = record if isinstance(record, dict) else body
        username = _text(_value(record, "username"))
        if not username:
            raise LabDataError(
                f"{self._platform.label} did not say whose token this is.", "lab_failed"
            )
        groups = [_text(group) for group in _value(record, "groups", [])]
        return LabAccount(
            username=username,
            name=_text(_value(record, "full_name")) or username,
            lab=_text(_value(record, "primary_group")) or None,
            groups=[group for group in groups if group],
        )

    def _find(self, kind: ScopeKind, scope_id: str) -> LabScopePage:
        """The one record with this id, whichever kind it is; an empty page without one."""
        items: list[LabScope] = []
        for candidate in sorted(_SCOPE_PATHS, key=lambda other: other != kind):
            try:
                items = [self.get_scope(candidate, scope_id)]
                break
            except LabDataError as exc:
                if exc.code not in ("lab_not_found", "lab_forbidden"):
                    raise
        return LabScopePage(items=items, total=len(items), page=1, pages=1)

    def list_scopes(
        self,
        kind: ScopeKind,
        search: str,
        page: int,
        whose: Whose = "all",
        project_id: str | None = None,
    ) -> LabScopePage:
        named = _ANY_UUID.search(search)
        if named:
            return self._find(kind, named.group())
        params: dict[str, Any] = {
            "page": page,
            "page_size": SCOPES_PER_PAGE,
            "deleted": "false",
            "ordering": "-modified",
        }
        if search.strip():
            # LabID ignores "search" and "name__icontains" without an error.
            params["query"] = search.strip()
        if project_id and kind == "study":
            # LabID filters studies by the project's name, which two labs can share.
            params["project"] = self.get_scope("project", project_id).name
        if whose != "all":
            account = self.account()
            if whose == "mine":
                params["owner"] = account.username
            else:
                params["owned_by"] = account.lab or ",".join(account.groups)
                if not params["owned_by"]:
                    return LabScopePage(items=[], total=0, page=1, pages=1)
        body = self._get(_SCOPE_PATHS[kind], params)
        items = [self._scope(kind, record) for record in body.get("results") or []]
        if "project" in params:
            items = [item for item in items if item.parent_id == _uuid(project_id or "")]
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

    def list_datasets(self, scope: LabScope, limit: int) -> list[LabDataset]:
        datasets: dict[str, LabDataset] = {}
        page = 1
        while True:
            body = self._get(
                _DATASETS,
                {
                    _SCOPE_FILTERS[scope.kind]: _uuid(scope.id),
                    "deleted": "false",
                    "ordering": "id",
                    "page": page,
                    "page_size": DATASETS_PER_PAGE,
                },
            )
            for record in body.get("results") or []:
                dataset_id = str(_value(record, "id", ""))
                datasets[dataset_id] = LabDataset(
                    dataset_id,
                    _name(record),
                    _details(record, _DATASET_DETAILS) + _linked_ids(record),
                )
            if page >= int(body.get("total_pages") or 1) or len(datasets) >= limit:
                return list(datasets.values())[:limit]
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
            format=_text(_value(record, "readtype")) or _text(_value(record, "contenttype")),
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
