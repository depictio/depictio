"""``/lab_data/*``: browse a lab data platform and copy files out of it.

The token comes in the body of each request that needs one and is dropped with
it, unless the user keeps it in their profile (``connections``). A project is then made from the copy like from any run folder, through the
Project Builder.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Literal

from bson import ObjectId
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field, SecretStr

from depictio.api.v1 import db
from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.projects_endpoints.publish_lock import assert_project_unlocked
from depictio.api.v1.endpoints.user_endpoints.routes import get_user_or_anonymous
from depictio.api.v1.services.lab_data import connections, importer, store
from depictio.api.v1.services.lab_data.labid import clean_token
from depictio.api.v1.services.lab_data.source import LabDataError, ScopeKind, Whose


async def lab_data_user(current_user=Depends(get_user_or_anonymous)):
    """The caller, where the import is offered and they may create projects."""
    if not store.available():
        raise HTTPException(status_code=404, detail="Importing lab data is not enabled.")
    is_admin = bool(getattr(current_user, "is_admin", False))
    if not current_user or (getattr(current_user, "is_anonymous", False) and not is_admin):
        raise HTTPException(status_code=401, detail="Sign in to import lab data.")
    if settings.auth.is_public_mode and not is_admin:
        raise HTTPException(
            status_code=403,
            detail="Importing lab data is disabled in public/demo mode for non-admin users",
        )
    return current_user


lab_data_router = APIRouter()


class ConnectionOut(BaseModel):
    """A token kept in the profile: whose it is, never the token."""

    username: str
    connected_at: datetime
    expires_at: datetime | None


class PlatformOut(BaseModel):
    id: str
    label: str
    url: str
    can_remember: bool
    connection: ConnectionOut | None


class TokenIn(BaseModel):
    #: Empty: the one kept in the profile.
    token: SecretStr = SecretStr("")


class ConnectIn(BaseModel):
    platform: str
    token: SecretStr


class BrowseIn(TokenIn):
    platform: str
    kind: ScopeKind = "study"
    search: str = Field(default="", max_length=200)
    page: int = Field(default=1, ge=1)
    whose: Whose = "all"
    # Only the studies of this project.
    project_id: str | None = None


class ProjectRef(BaseModel):
    id: str
    name: str


class DetailOut(BaseModel):
    name: str
    value: str


class ScopeOut(BaseModel):
    kind: ScopeKind
    id: str
    name: str
    description: str
    parent: str | None
    parent_id: str | None
    owner: str | None
    lab: str | None
    created: str
    modified: str
    dataset_count: int | None
    study_count: int | None
    details: list[DetailOut]
    web_url: str | None
    # The Depictio projects already made from it that the caller can open.
    projects: list[ProjectRef]


class BrowseOut(BaseModel):
    items: list[ScopeOut]
    total: int
    page: int
    pages: int


class ScopeIn(TokenIn):
    platform: str
    kind: ScopeKind
    scope_id: str


class FileOut(BaseModel):
    id: str
    path: str
    size: int | None
    modified: str
    format: str
    datasets: list[str]
    dataset_ids: list[str]


class DatasetOut(BaseModel):
    id: str
    name: str
    details: list[DetailOut]


class FilesOut(BaseModel):
    files: list[FileOut]
    max_file_bytes: int
    max_import_bytes: int


class ImportIn(ScopeIn):
    file_ids: list[str] = Field(min_length=1, max_length=20_000)


class ProblemOut(BaseModel):
    path: str
    reason: str


class ImportOut(BaseModel):
    id: str
    platform: str
    scope_kind: ScopeKind
    scope_name: str
    scope_description: str
    scope_id: str
    scope_lab: str | None
    scope_parent: str | None
    created_at: datetime
    web_url: str | None
    status: Literal["running", "ready", "incomplete"]
    error: str | None
    location: str
    file_count: int
    copied_count: int
    failed_count: int
    unavailable_count: int
    total_bytes: int
    # The group of the scope's lab here, when the owner of the import is in it.
    lab_group: str | None = None
    share_with_lab: bool
    # The first files that were not copied, and why.
    problems: list[ProblemOut] = Field(default_factory=list)


class ChangesOut(BaseModel):
    new: int
    changed: int
    missing: int
    remaining: int
    # New files next to the folders of the import, not in them.
    outside: int


_PROBLEMS_SHOWN = 20


async def _run(fn, *args: Any, **kwargs: Any) -> Any:
    """``fn`` off the event loop; a platform's refusal becomes ``{detail: {detail, code}}``."""
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except LabDataError as exc:
        raise HTTPException(
            status_code=exc.status, detail={"detail": exc.detail, "code": exc.code}
        ) from None


@contextmanager
def _token(body: TokenIn, platform_id: str, user) -> Iterator[str]:
    """The token of the request, else the one of the profile, forgotten once refused."""
    given = body.token.get_secret_value().strip()
    if given:
        yield given
        return
    platform = importer.platform(platform_id)
    kept = connections.token_of(user.id, platform)
    if kept is None:
        raise LabDataError(f"Give your {platform.label} token.", "lab_token_missing", 422)
    try:
        yield kept
    except LabDataError as exc:
        if exc.code == "lab_token_refused":
            connections.forget(user.id, platform_id)
        raise


def _import_out(doc: dict[str, Any]) -> ImportOut:
    problems = [e for e in doc.get("files") or [] if e["state"] in ("failed", "unavailable")]
    scope = doc["scope"]
    # Only asked before a project is made from it.
    group = None if doc["project_ids"] else store.lab_group(doc)
    return ImportOut(
        id=doc["_id"],
        platform=doc["platform_id"],
        scope_kind=scope["kind"],
        scope_name=scope["name"],
        scope_description=scope["description"],
        scope_id=scope["id"],
        scope_lab=scope.get("lab"),
        scope_parent=scope.get("parent"),
        created_at=doc["created_at"],
        web_url=doc.get("web_url"),
        lab_group=group["name"] if group else None,
        share_with_lab=bool(doc.get("share_with_lab")),
        location=store.location(doc["_id"]),
        problems=[
            ProblemOut(path=e["path"], reason=e["reason"] or "Not copied.")
            for e in problems[:_PROBLEMS_SHOWN]
        ],
        **{
            key: doc[key]
            for key in (
                "status",
                "error",
                "file_count",
                "copied_count",
                "failed_count",
                "unavailable_count",
                "total_bytes",
            )
        },
    )


def _readable_import(import_id: str, user) -> dict[str, Any]:
    """The import, for those who may use it. 404 alike when it is not theirs."""
    doc = None
    if store.may_read_import(import_id, user_id=user.id):
        doc = db.lab_imports_collection.find_one({"_id": import_id})
    if doc is None:
        raise HTTPException(status_code=404, detail="Import not found.")
    return store.fail_if_interrupted(doc)


@lab_data_router.get("/platforms", response_model=list[PlatformOut])
async def get_platforms(user=Depends(lab_data_user)):
    """The platforms the administrator set up, and the caller's kept connections."""

    def run() -> list[PlatformOut]:
        listed = []
        for platform in settings.lab_data.platforms:
            kept = connections.find(user.id, platform)
            listed.append(
                PlatformOut(
                    id=platform.id,
                    label=platform.label,
                    url=platform.url,
                    can_remember=connections.available(),
                    connection=ConnectionOut(**kept) if kept else None,
                )
            )
        return listed

    return await _run(run)


@lab_data_router.post("/connections", status_code=204)
async def post_connection(body: ConnectIn, user=Depends(lab_data_user)):
    """Keep a token in the profile, encrypted, once the platform accepted it."""

    def run() -> None:
        if not connections.available():
            raise LabDataError("Tokens are not kept here.", "lab_connections_off", 404)
        platform = importer.platform(body.platform)
        token = clean_token(body.token.get_secret_value())
        with importer.connect(platform.id, token) as source:
            connections.save(user.id, platform, token, source.account())

    await _run(run)


@lab_data_router.delete("/connections/{platform_id}", status_code=204)
async def delete_connection(platform_id: str, user=Depends(lab_data_user)):
    """Forget the token kept for a platform."""
    await _run(connections.forget, user.id, platform_id)


@lab_data_router.post("/browse", response_model=BrowseOut)
async def post_browse(body: BrowseIn, user=Depends(lab_data_user)):
    """The studies, projects or collections the token's account can see."""

    def run() -> BrowseOut:
        with (
            _token(body, body.platform, user) as token,
            importer.connect(body.platform, token) as source,
        ):
            found = source.list_scopes(
                body.kind, body.search, body.page, body.whose, body.project_id
            )
            links = {item.id: source.web_url(item) for item in found.items}
        made = store.projects_from(body.platform, list(links), user)
        return BrowseOut(
            items=[
                ScopeOut(
                    **{
                        **vars(item),
                        "details": [DetailOut(name=n, value=v) for n, v in item.details],
                        "web_url": links[item.id],
                        "projects": made.get(item.id, []),
                    }
                )
                for item in found.items
            ],
            total=found.total,
            page=found.page,
            pages=found.pages,
        )

    return await _run(run)


@lab_data_router.post("/files", response_model=FilesOut)
async def post_files(body: ScopeIn, user=Depends(lab_data_user)):
    """The files of one study, project or collection, with their relative paths."""

    def run() -> FilesOut:
        with (
            _token(body, body.platform, user) as token,
            importer.connect(body.platform, token) as source,
        ):
            scope = source.get_scope(body.kind, body.scope_id)
            files = source.list_files(scope, settings.lab_data.max_files)
        bases = importer.base_folders(files)
        listed = [
            FileOut(
                id=file.id,
                path=importer.relative_path(file, bases),
                size=file.size,
                modified=file.modified,
                format=file.format,
                datasets=file.datasets,
                dataset_ids=file.dataset_ids,
            )
            for file in files
        ]
        return FilesOut(
            files=sorted(listed, key=lambda file: file.path),
            max_file_bytes=settings.lab_data.max_file_bytes,
            max_import_bytes=settings.lab_data.max_import_bytes,
        )

    return await _run(run)


@lab_data_router.post("/datasets", response_model=list[DatasetOut])
async def post_datasets(body: ScopeIn, user=Depends(lab_data_user)):
    """What the platform says of the datasets the files belong to.

    Apart from ``/files``, which does not wait for it.
    """

    def run() -> list[DatasetOut]:
        with (
            _token(body, body.platform, user) as token,
            importer.connect(body.platform, token) as source,
        ):
            scope = source.get_scope(body.kind, body.scope_id)
            datasets = source.list_datasets(scope, settings.lab_data.max_files)
        return [
            DatasetOut(
                id=dataset.id,
                name=dataset.name,
                details=[DetailOut(name=n, value=v) for n, v in dataset.details],
            )
            for dataset in datasets
        ]

    return await _run(run)


@lab_data_router.post("/imports", response_model=ImportOut, status_code=202)
async def post_import(body: ImportIn, tasks: BackgroundTasks, user=Depends(lab_data_user)):
    """Start copying the chosen files. Follow it with ``GET /lab_data/imports/{id}``."""

    def run() -> tuple[dict[str, Any], str]:
        with _token(body, body.platform, user) as token:
            doc = importer.create_import(
                owner_id=ObjectId(str(user.id)),
                platform_id=body.platform,
                token=token,
                kind=body.kind,
                scope_id=body.scope_id,
                file_ids=body.file_ids,
            )
        return doc, token

    doc, token = await _run(run)
    tasks.add_task(importer.copy_in_background, doc["_id"], doc["copy_id"], token)
    return _import_out(doc)


@lab_data_router.get("/imports", response_model=list[ImportOut])
async def get_imports(project_id: str | None = Query(None), user=Depends(lab_data_user)):
    """The imports a project was made from, for those who can edit it.

    Without ``project_id``, the caller's own that no project was made from yet.
    """

    def run() -> list[ImportOut]:
        if project_id is None:
            query: dict[str, Any] = {"owner_id": ObjectId(str(user.id)), "project_ids": []}
        elif ObjectId.is_valid(project_id):
            query = {"project_ids": ObjectId(project_id)}
        else:
            return []
        docs = db.lab_imports_collection.find(query, store.WITHOUT_FILES).sort("created_at", -1)
        return [
            _import_out(store.fail_if_interrupted(doc))
            for doc in docs
            if store.may_read_import(doc["_id"], user_id=user.id)
        ]

    return await _run(run)


@lab_data_router.get("/imports/{import_id}", response_model=ImportOut)
async def get_import(import_id: str, user=Depends(lab_data_user)):
    """How far a copy is."""
    return _import_out(await _run(_readable_import, import_id, user))


@lab_data_router.post("/imports/{import_id}/changes", response_model=ChangesOut)
async def post_import_changes(import_id: str, body: TokenIn, user=Depends(lab_data_user)):
    """What changed on the platform since the import. Copies nothing."""

    def run() -> ChangesOut:
        doc = _readable_import(import_id, user)
        with _token(body, doc["platform_id"], user) as token:
            found = importer.look_for_changes(doc, token)
        return ChangesOut(
            new=len(found.new),
            changed=len(found.changed),
            missing=len(found.missing),
            remaining=found.remaining,
            outside=found.outside,
        )

    return await _run(run)


@lab_data_router.post("/imports/{import_id}/pull", response_model=ImportOut, status_code=202)
async def post_import_pull(
    import_id: str, body: TokenIn, tasks: BackgroundTasks, user=Depends(lab_data_user)
):
    """Copy the new and changed files, and those a previous copy left.

    Files gone from the platform are kept. The projects made from the import
    read the result at their next data refresh.
    """

    def run() -> tuple[dict[str, Any], str]:
        doc = _readable_import(import_id, user)
        if not store.may_change_import(doc, user.id):
            raise LabDataError(
                "Other projects use these files too. Ask the person who imported them to "
                "pull the new ones.",
                "lab_import_shared",
                403,
            )
        for project_id in doc["project_ids"]:
            assert_project_unlocked(project_id)
        with _token(body, doc["platform_id"], user) as token:
            changes = importer.look_for_changes(doc, token)
        return importer.start_pull(import_id, changes), token

    doc, token = await _run(run)
    tasks.add_task(importer.copy_in_background, import_id, doc["copy_id"], token)
    return _import_out(doc)


class ShareIn(BaseModel):
    share: bool


@lab_data_router.put("/imports/{import_id}/share", response_model=ImportOut)
async def put_import_share(import_id: str, body: ShareIn, user=Depends(lab_data_user)):
    """Whether the project made from an import is opened, to read, to the scope's lab."""

    def run() -> ImportOut:
        doc = _readable_import(import_id, user)
        if str(doc["owner_id"]) != str(user.id):
            raise LabDataError(
                "Only the person who imported the files decides this.", "lab_import_not_yours", 403
            )
        if body.share and store.lab_group(doc) is None:
            raise LabDataError("You are not in a group of this lab here.", "lab_no_group", 422)
        changed = {"share_with_lab": body.share}
        db.lab_imports_collection.update_one({"_id": import_id}, {"$set": changed})
        return _import_out({**doc, **changed})

    return await _run(run)


@lab_data_router.delete("/imports/{import_id}", status_code=204)
async def delete_import(import_id: str, user=Depends(lab_data_user)):
    """Drop an import no project was made from, with its copied files."""

    def run() -> None:
        doc = _readable_import(import_id, user)
        if doc["project_ids"]:
            raise LabDataError("A project uses these files.", "lab_import_used", 409)
        if doc["status"] == "running":
            raise LabDataError("Wait for the copy to finish.", "lab_import_running", 409)
        if not store.delete_unused(import_id, status={"$ne": "running"}):
            raise LabDataError("These files are in use.", "lab_import_used", 409)

    await _run(run)
