"""The imports: one document each, their copied files, and who may read them.

An import belongs to the user who made it and to the projects created from it.
Its files sit under ``lab-imports/<id>/files/`` in the instance's bucket.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId

from depictio.api.v1 import db
from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.permissions import get_user_group_ids, has_permission
from depictio.api.v1.s3 import instance_backend
from depictio.models.s3_access import LAB_IMPORT_PREFIX, lab_import_id
from depictio.models.timestamps import utc_now_naive

#: What a listing never needs: one entry per file.
WITHOUT_FILES = {"files": 0, "left_out": 0}


def available() -> bool:
    """Whether this instance offers the import: on, with a platform, its data on S3.

    The copies are read back through ``s3_read_target``, which speaks S3 only.
    """
    return bool(
        settings.lab_data.enabled
        and settings.lab_data.platforms
        and instance_backend.scheme == "s3"
    )


def ensure_lab_import_indexes() -> None:
    db.safe_create_index(
        db.lab_imports_collection, [("owner_id", 1), ("created_at", -1)], name="owner_created"
    )
    db.safe_create_index(db.lab_imports_collection, [("project_ids", 1)], name="projects")
    # What makes "one copy at a time" hold for concurrent requests too.
    db.safe_create_index(
        db.lab_imports_collection,
        [("owner_id", 1)],
        name="one_copy_per_owner",
        unique=True,
        partialFilterExpression={"status": "running"},
    )
    db.safe_create_index(db.lab_imports_collection, [("scope.id", 1)], name="scope")


def files_key(import_id: str, path: str = "") -> str:
    return f"{LAB_IMPORT_PREFIX}/{import_id}/files/{path}"


def location(import_id: str) -> str:
    """The folder the Project Builder opens."""
    return instance_backend.url(files_key(import_id)).rstrip("/")


def import_id_of(data_root: str) -> str | None:
    return lab_import_id(data_root, settings.s3)


def _object_id(value: Any) -> ObjectId | None:
    try:
        return ObjectId(str(value))
    except (InvalidId, TypeError):
        return None


def may_read_import(import_id: str, *, user_id: Any = None, project_id: Any = None) -> bool:
    """Whether a user, or the refresh of a project, may read an import's files.

    A user may when they made it, when they are an administrator, or when they
    can edit a project made from it: what lets another editor refresh it.
    """
    doc = db.lab_imports_collection.find_one(
        {"_id": import_id, "status": {"$ne": "deleting"}}, WITHOUT_FILES
    )
    if doc is None:
        return False
    projects = doc.get("project_ids") or []
    if project_id is not None and _object_id(project_id) in projects:
        return True
    uid = _object_id(user_id)
    if uid is None:
        return False
    return _is_owner_or_admin(doc, uid) or any(_editor_of(projects, uid))


def _is_owner_or_admin(doc: dict[str, Any], uid: ObjectId) -> bool:
    if doc.get("owner_id") == uid:
        return True
    account = db.users_collection.find_one({"_id": uid}, {"is_admin": 1})
    return bool(account and account.get("is_admin"))


def _editor_of(projects: list[ObjectId], uid: ObjectId) -> list[bool]:
    """For each of these projects that exists, whether the user can edit it."""
    if not projects or db.users_collection.find_one({"_id": uid}, {"_id": 1}) is None:
        return []
    user = SimpleNamespace(id=uid, is_admin=False, is_anonymous=False)
    groups = get_user_group_ids(uid)
    found = db.projects_collection.find({"_id": {"$in": projects}}, {"workflows": 0})
    return [has_permission(project, user, "editor", groups) for project in found]


def may_change_import(doc: dict[str, Any], user_id: Any) -> bool:
    """Whether a user may pull into an import: every project made from it reads the result."""
    uid = _object_id(user_id)
    if uid is None:
        return False
    if _is_owner_or_admin(doc, uid):
        return True
    allowed = _editor_of(doc.get("project_ids") or [], uid)
    return bool(allowed) and all(allowed)


def may_make_project(data_root: str, user_id: Any) -> bool:
    """Whether a user may make a project from ``data_root``. True when it is no import.

    Editors of a project made from an import can read it, but only its owner
    (or an administrator) decides which other projects do.
    """
    import_id = import_id_of(data_root)
    if import_id is None:
        return True
    doc = db.lab_imports_collection.find_one({"_id": import_id}, WITHOUT_FILES)
    uid = _object_id(user_id)
    return doc is not None and uid is not None and _is_owner_or_admin(doc, uid)


def lab_group(doc: dict[str, Any]) -> dict[str, Any] | None:
    """The Depictio group named like the lab an import comes from.

    Only when the person who made the import is in it: they cannot open a
    project to a group they are not part of.
    """
    lab = (doc.get("scope") or {}).get("lab")
    if not lab:
        return None
    return db.groups_collection.find_one(
        {"name": lab, "users_ids": doc["owner_id"]}, {"_id": 1, "name": 1}
    )


def projects_from(
    platform_id: str, scope_ids: list[str], user: Any
) -> dict[str, list[dict[str, str]]]:
    """For each scope, the projects already made from it that ``user`` can open."""
    scopes: dict[Any, set[str]] = {}
    query = {
        "platform_id": platform_id,
        "scope.id": {"$in": scope_ids},
        "project_ids": {"$ne": []},
    }
    for doc in db.lab_imports_collection.find(query, {"scope.id": 1, "project_ids": 1}):
        for project_id in doc["project_ids"]:
            scopes.setdefault(project_id, set()).add(doc["scope"]["id"])
    found: dict[str, list[dict[str, str]]] = {}
    if not scopes:
        return found
    groups = get_user_group_ids(user.id)
    for project in db.projects_collection.find({"_id": {"$in": list(scopes)}}, {"workflows": 0}):
        if has_permission(project, user, "viewer", groups):
            entry = {"id": str(project["_id"]), "name": str(project.get("name") or "")}
            for scope_id in scopes[project["_id"]]:
                found.setdefault(scope_id, []).append(entry)
    return found


def attach_project(data_root: str, project_id: ObjectId) -> bool:
    """Record that a project was made from ``data_root``, when that is an import.

    False when the import is being deleted: the project would have no files.
    """
    import_id = import_id_of(data_root)
    if import_id is None:
        return True
    doc = db.lab_imports_collection.find_one_and_update(
        {"_id": import_id, "status": {"$ne": "deleting"}},
        {"$addToSet": {"project_ids": project_id}},
        projection=WITHOUT_FILES,
    )
    if doc is None:
        return False
    if doc.get("web_url"):
        db.projects_collection.update_one(
            {"_id": project_id, "data_management_platform_project_url": {"$in": [None, ""]}},
            {"$set": {"data_management_platform_project_url": doc["web_url"]}},
        )
    group = lab_group(doc) if doc.get("share_with_lab") else None
    if group:
        db.projects_collection.update_one(
            {"_id": project_id}, {"$addToSet": {"permissions.group_viewers": group}}
        )
    return True


def is_copying(project_id: Any) -> bool:
    """Whether files a project reads are being replaced right now."""
    docs = db.lab_imports_collection.find(
        {"project_ids": _object_id(project_id), "status": "running"}, WITHOUT_FILES
    )
    return any(fail_if_interrupted(doc)["status"] == "running" for doc in docs)


def delete_unused(import_id: str, **condition: Any) -> bool:
    """Delete an import no project uses. False when one does, or ``condition`` fails.

    The import is first marked ``deleting``, in one step with the check: from
    then on no project can be made from it, no pull can start, and a copy still
    running stops.
    """
    claimed = db.lab_imports_collection.find_one_and_update(
        {"_id": import_id, "project_ids": [], **condition},
        {"$set": {"status": "deleting", "updated_at": utc_now_naive()}},
        projection=WITHOUT_FILES,
    )
    if claimed is None:
        return False
    erase(import_id)
    return True


def erase(import_id: str) -> None:
    """The copied files, then the document: a failed delete can be tried again."""
    instance_backend.delete_prefix(f"{LAB_IMPORT_PREFIX}/{import_id}/")
    db.lab_imports_collection.delete_one({"_id": import_id, "status": "deleting"})


def detach_project(project_id: Any) -> None:
    """Forget a deleted project, and the imports no other project was made from."""
    oid = _object_id(project_id)
    try:
        for doc in list(db.lab_imports_collection.find({"project_ids": oid}, {"_id": 1})):
            db.lab_imports_collection.update_one(
                {"_id": doc["_id"]}, {"$pull": {"project_ids": oid}}
            )
            delete_unused(doc["_id"])
    except Exception as exc:
        logger.warning(f"Lab data of project {project_id} not removed ({type(exc).__name__}).")


def drop_abandoned() -> None:
    """Delete imports no project was made from within ``abandoned_after_days``.

    A copy that still runs keeps ``updated_at`` fresh, so only a dead one is
    old. A delete that failed half-way is finished after an hour.
    """
    now = utc_now_naive()
    old = {"$lt": now - timedelta(days=settings.lab_data.abandoned_after_days)}
    stuck = {"status": "deleting", "updated_at": {"$lt": now - timedelta(hours=1)}}
    query = {"project_ids": [], "$or": [{"updated_at": old}, stuck]}
    for doc in list(db.lab_imports_collection.find(query, {"_id": 1})):
        try:
            delete_unused(doc["_id"], **{"$or": query["$or"]})
        except Exception as exc:
            logger.warning(f"Lab import {doc['_id']} not removed ({type(exc).__name__}).")


def fail_if_interrupted(doc: dict[str, Any]) -> dict[str, Any]:
    """``doc``, marked incomplete when the process copying it has gone.

    Decided when it is read rather than at startup: it needs no lock, and an
    import cut short reads the same whether or not the API restarted since.
    """
    limit = utc_now_naive() - timedelta(minutes=settings.lab_data.interrupted_after_minutes)
    if doc.get("status") != "running" or doc["updated_at"] >= limit:
        return doc
    error = "The copy was interrupted. Continue it to fetch the remaining files."
    changed = db.lab_imports_collection.update_one(
        {"_id": doc["_id"], "status": "running", "updated_at": doc["updated_at"]},
        {"$set": {"status": "incomplete", "error": error}},
    )
    return {**doc, "status": "incomplete", "error": error} if changed.modified_count else doc
