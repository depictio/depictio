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
    doc = db.lab_imports_collection.find_one({"_id": import_id}, WITHOUT_FILES)
    if doc is None:
        return False
    projects = doc.get("project_ids") or []
    if project_id is not None and _object_id(project_id) in projects:
        return True
    uid = _object_id(user_id)
    if uid is None:
        return False
    if doc.get("owner_id") == uid:
        return True
    account = db.users_collection.find_one({"_id": uid}, {"is_admin": 1})
    if account is None:
        return False
    if account.get("is_admin"):
        return True
    if not projects:
        return False
    user = SimpleNamespace(id=uid, is_admin=False, is_anonymous=False)
    groups = get_user_group_ids(uid)
    found = db.projects_collection.find({"_id": {"$in": projects}}, {"workflows": 0})
    return any(has_permission(project, user, "editor", groups) for project in found)


def attach_project(data_root: str, project_id: ObjectId) -> None:
    """Record that a project was made from ``data_root``, when that is an import."""
    import_id = import_id_of(data_root)
    if import_id is None:
        return
    doc = db.lab_imports_collection.find_one_and_update(
        {"_id": import_id}, {"$addToSet": {"project_ids": project_id}}, projection=WITHOUT_FILES
    )
    if doc and doc.get("web_url"):
        db.projects_collection.update_one(
            {"_id": project_id, "data_management_platform_project_url": {"$in": [None, ""]}},
            {"$set": {"data_management_platform_project_url": doc["web_url"]}},
        )


def delete_import(import_id: str) -> None:
    """The copied files, then the document: a failed delete can be tried again."""
    instance_backend.delete_prefix(f"{LAB_IMPORT_PREFIX}/{import_id}/")
    db.lab_imports_collection.delete_one({"_id": import_id})


def detach_project(project_id: Any) -> None:
    """Forget a deleted project, and the imports no other project was made from."""
    oid = _object_id(project_id)
    try:
        docs = list(db.lab_imports_collection.find({"project_ids": oid}, {"project_ids": 1}))
        for doc in docs:
            db.lab_imports_collection.update_one(
                {"_id": doc["_id"]}, {"$pull": {"project_ids": oid}}
            )
            if len(doc["project_ids"]) == 1:
                delete_import(doc["_id"])
    except Exception as exc:
        logger.warning(f"Lab data of project {project_id} not removed ({type(exc).__name__}).")


def drop_abandoned() -> None:
    """Delete imports no project was made from within ``abandoned_after_days``."""
    limit = utc_now_naive() - timedelta(days=settings.lab_data.abandoned_after_days)
    query = {"project_ids": [], "status": {"$ne": "running"}, "updated_at": {"$lt": limit}}
    for doc in list(db.lab_imports_collection.find(query, {"_id": 1})):
        try:
            delete_import(doc["_id"])
        except Exception as exc:
            logger.warning(f"Abandoned lab import {doc['_id']} not removed: {exc}")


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
