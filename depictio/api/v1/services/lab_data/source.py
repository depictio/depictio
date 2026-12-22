"""What Depictio asks of a lab data platform, whichever it is."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Literal, Protocol

ScopeKind = Literal["study", "project", "collection"]


class LabDataError(Exception):
    """A platform refused or failed. ``detail`` is safe to show to the user."""

    def __init__(self, detail: str, code: str, status: int = 502):
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.status = status


class LabFileUnavailable(LabDataError):
    """The platform will not serve this one file; the others can still be copied."""

    def __init__(self, detail: str):
        super().__init__(detail, "lab_file_unavailable", 422)


@dataclass(frozen=True)
class LabScope:
    """Something files can be imported from: a study, a project or a collection."""

    kind: ScopeKind
    id: str
    name: str
    description: str = ""
    parent: str | None = None
    dataset_count: int | None = None


@dataclass(frozen=True)
class LabScopePage:
    items: list[LabScope]
    total: int
    page: int
    pages: int


@dataclass(frozen=True)
class LabFile:
    """One file of the platform. ``location`` is where the platform keeps it: it
    only serves to rebuild folders and is never sent to the browser."""

    id: str
    name: str
    location: str
    size: int | None = None
    checksum: str = ""
    modified: str = ""
    datasets: list[str] = field(default_factory=list)
    dataset_ids: list[str] = field(default_factory=list)


class LabDataSource(Protocol):
    """A connection to one platform on behalf of one user. Read-only."""

    def __enter__(self) -> LabDataSource: ...

    def __exit__(self, *exc: object) -> None: ...

    def list_scopes(self, kind: ScopeKind, search: str, page: int) -> LabScopePage: ...

    def get_scope(self, kind: ScopeKind, scope_id: str) -> LabScope: ...

    def list_files(self, scope: LabScope, limit: int) -> list[LabFile]:
        """Every readable file of ``scope``; refuses past ``limit`` rather than cutting."""
        ...

    def open_file(self, file_id: str) -> AbstractContextManager[Iterator[bytes]]: ...

    def web_url(self, scope: LabScope) -> str | None: ...


__all__ = [
    "LabDataError",
    "LabDataSource",
    "LabFile",
    "LabFileUnavailable",
    "LabScope",
    "LabScopePage",
    "ScopeKind",
]
