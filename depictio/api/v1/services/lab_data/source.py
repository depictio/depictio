"""What Depictio asks of a lab data platform, whichever it is."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Literal, Protocol

ScopeKind = Literal["study", "project", "collection"]
#: Whose records to list: the account's own, its lab's, or all it can read.
Whose = Literal["mine", "lab", "all"]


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
    parent_id: str | None = None
    owner: str | None = None
    lab: str | None = None
    created: str = ""
    modified: str = ""
    dataset_count: int | None = None
    study_count: int | None = None
    #: What else the platform says of it, as (name, value) to show.
    details: list[tuple[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class LabAccount:
    """Who a token belongs to on the platform."""

    username: str
    name: str
    #: The group a study made by this person belongs to unless they say otherwise.
    lab: str | None
    groups: list[str] = field(default_factory=list)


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
    format: str = ""
    datasets: list[str] = field(default_factory=list)
    dataset_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class LabDataset:
    """What the platform says of a dataset, as (name, value) to show in columns."""

    id: str
    name: str
    details: list[tuple[str, str]] = field(default_factory=list)


class LabDataSource(Protocol):
    """A connection to one platform on behalf of one user. Read-only."""

    def __enter__(self) -> LabDataSource: ...

    def __exit__(self, *exc: object) -> None: ...

    def account(self) -> LabAccount: ...

    def list_scopes(
        self,
        kind: ScopeKind,
        search: str,
        page: int,
        whose: Whose = "all",
        project_id: str | None = None,
    ) -> LabScopePage:
        """``search`` may also be the id or the address of one record."""
        ...

    def get_scope(self, kind: ScopeKind, scope_id: str) -> LabScope: ...

    def list_files(self, scope: LabScope, limit: int) -> list[LabFile]:
        """Every readable file of ``scope``; refuses past ``limit`` rather than cutting."""
        ...

    def list_datasets(self, scope: LabScope, limit: int) -> list[LabDataset]:
        """The datasets of ``scope``, ``limit`` at most: they only describe its files."""
        ...

    def open_file(self, file_id: str) -> AbstractContextManager[Iterator[bytes]]: ...

    def web_url(self, scope: LabScope) -> str | None: ...


__all__ = [
    "LabAccount",
    "LabDataError",
    "LabDataSource",
    "LabDataset",
    "LabFile",
    "LabFileUnavailable",
    "LabScope",
    "LabScopePage",
    "ScopeKind",
    "Whose",
]
