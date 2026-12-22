"""Copying the chosen files of a lab data platform next to the instance's data.

The user's token lives in the arguments of these functions and nowhere else:
never in Mongo, a log or the Celery queue. That is why the copy runs in the API
process: a restart cuts it short, and the user continues it with a token.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any

from bson import ObjectId
from pymongo import ReturnDocument

from depictio.api.v1 import db
from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.configs.settings_models import LabDataPlatform
from depictio.api.v1.s3 import instance_backend
from depictio.models.timestamps import utc_now_naive

from . import store
from .labid import LabIDSource
from .source import LabDataError, LabDataSource, LabFile, LabFileUnavailable, LabScope, ScopeKind

_CONNECTORS: dict[str, Callable[..., LabDataSource]] = {"labid": LabIDSource}
_SAVE_EVERY_S = 1.0
_ATTEMPTS = 2


def platform(platform_id: str) -> LabDataPlatform:
    for entry in settings.lab_data.platforms:
        if entry.id == platform_id:
            return entry
    raise LabDataError("This platform is not set up here.", "lab_platform_unknown", 404)


def connect(platform_id: str, token: str) -> LabDataSource:
    entry = platform(platform_id)
    return _CONNECTORS[entry.kind](entry, token, timeout_s=settings.lab_data.timeout_s)


# ── Folders ──────────────────────────────────────────────────────────────────


def _segments(location: str) -> list[str]:
    return [part for part in location.split("/") if part not in ("", ".", "..")]


def common_folder(files: list[LabFile]) -> list[str]:
    """The deepest folder holding every file: what is cut from their paths."""
    folders = [_segments(file.location)[:-1] for file in files]
    if not folders:
        return []
    shared: list[str] = []
    for parts in zip(*folders, strict=False):
        if len(set(parts)) > 1:
            break
        shared.append(parts[0])
    return shared


def relative_path(file: LabFile, folder: list[str]) -> str:
    """Where ``file`` goes in the import: its path below ``folder``.

    A file outside it (added to the study later) goes under ``other/``. The
    platform's own absolute path never shows.
    """
    parts = _segments(file.location)
    if len(parts) > len(folder) and parts[: len(folder)] == folder:
        parts = parts[len(folder) :]
    else:
        parts = ["other", file.id, *_segments(file.name)[-1:]]
    return re.sub(r"[\x00-\x1f\x7f\\]", "_", "/".join(parts))


def _entry(file: LabFile, path: str) -> dict[str, Any]:
    return {
        "id": file.id,
        "path": path,
        "size": file.size,
        "checksum": file.checksum,
        "modified": file.modified,
        "datasets": file.datasets,
        "dataset_ids": file.dataset_ids,
        "state": "pending",
        "reason": None,
    }


def _entries(files: list[LabFile], folder: list[str], taken: set[str]) -> list[dict[str, Any]]:
    entries = []
    for file in files:
        path = relative_path(file, folder)
        if path in taken:  # the same path on two storage volumes
            path = f"other/{file.id}/{path.rsplit('/', 1)[-1]}"
        taken.add(path)
        entries.append(_entry(file, path))
    return entries


def _check_sizes(entries: list[dict[str, Any]]) -> None:
    limits = settings.lab_data
    big = next((e for e in entries if (e["size"] or 0) > limits.max_file_bytes), None)
    if big:
        raise LabDataError(
            f"'{big['path']}' is larger than the {_gb(limits.max_file_bytes)} allowed per file.",
            "lab_file_too_large",
            422,
        )
    if sum(e["size"] or 0 for e in entries) > limits.max_import_bytes:
        raise LabDataError(
            f"These files are larger than the {_gb(limits.max_import_bytes)} allowed per import.",
            "lab_import_too_large",
            422,
        )


def _gb(size: int) -> str:
    return f"{size / 1024**3:g} GB"


# ── Starting ─────────────────────────────────────────────────────────────────


def _refuse_second_copy(owner_id: ObjectId) -> None:
    for doc in db.lab_imports_collection.find(
        {"owner_id": owner_id, "status": "running"}, store.WITHOUT_FILES
    ):
        if store.fail_if_interrupted(doc)["status"] == "running":
            raise LabDataError(
                "Another import of yours is still copying. Wait for it to finish.",
                "lab_import_running",
                409,
            )


def create_import(
    *,
    owner_id: ObjectId,
    platform_id: str,
    token: str,
    kind: ScopeKind,
    scope_id: str,
    file_ids: list[str],
) -> dict[str, Any]:
    """Record an import of ``file_ids``, ready for :func:`copy_files`."""
    _refuse_second_copy(owner_id)
    with connect(platform_id, token) as source:
        scope = source.get_scope(kind, scope_id)
        listed = source.list_files(scope, settings.lab_data.max_files)
        web_url = source.web_url(scope)
    wanted = set(file_ids)
    chosen = [file for file in listed if file.id in wanted]
    if not chosen or len(chosen) != len(wanted):
        raise LabDataError(
            "Some of the chosen files are no longer there. Load the list again.",
            "lab_selection_stale",
            409,
        )
    # Of everything listed, not of the choice: a later pull files alike.
    folder = common_folder(listed)
    entries = _entries(chosen, folder, set())
    _check_sizes(entries)
    now = utc_now_naive()
    doc = {
        "_id": uuid.uuid4().hex,
        "owner_id": owner_id,
        "project_ids": [],
        "platform_id": platform_id,
        "scope": {
            "kind": scope.kind,
            "id": scope.id,
            "name": scope.name,
            "description": scope.description,
        },
        "web_url": web_url,
        "folder": folder,
        "files": entries,
        # Seen and not chosen: a later pull does not call them new.
        "left_out": [file.id for file in listed if file.id not in wanted],
        "status": "running",
        "error": None,
        **_counts(entries),
        "created_at": now,
        "updated_at": now,
    }
    store.drop_abandoned()
    db.lab_imports_collection.insert_one(doc)
    return doc


@dataclass
class Changes:
    """What a pull would do. ``missing`` files are reported, never removed."""

    new: list[LabFile]
    changed: list[tuple[int, LabFile]]
    missing: list[str]
    remaining: int

    @property
    def to_copy(self) -> int:
        return len(self.new) + len(self.changed) + self.remaining


def _differs(entry: dict[str, Any], file: LabFile) -> bool:
    if entry["checksum"] and file.checksum:
        return entry["checksum"] != file.checksum
    return entry["size"] != file.size


def compare(doc: dict[str, Any], listed: list[LabFile]) -> Changes:
    known = {entry["id"]: (i, entry) for i, entry in enumerate(doc["files"])}
    left_out = set(doc.get("left_out") or [])
    online = {file.id for file in listed}
    new = [f for f in listed if f.id not in known and f.id not in left_out]
    changed = []
    for file in listed:
        if file.id in known:
            i, entry = known[file.id]
            if entry["state"] == "copied" and _differs(entry, file):
                changed.append((i, file))
    return Changes(
        new=new,
        changed=changed,
        missing=[e["path"] for e in doc["files"] if e["id"] not in online],
        remaining=sum(e["state"] in ("pending", "failed") for e in doc["files"]),
    )


def look_for_changes(doc: dict[str, Any], token: str) -> Changes:
    scope = LabScope(**doc["scope"])
    with connect(doc["platform_id"], token) as source:
        return compare(doc, source.list_files(scope, settings.lab_data.max_files))


def start_pull(import_id: str, changes: Changes) -> dict[str, Any]:
    """Queue what ``changes`` found, and take the import for one copy."""
    doc = db.lab_imports_collection.find_one_and_update(
        {"_id": import_id, "status": {"$ne": "running"}},
        {"$set": {"status": "running", "error": None, "updated_at": utc_now_naive()}},
        return_document=ReturnDocument.AFTER,
    )
    if doc is None:
        raise LabDataError("This import is already copying.", "lab_import_running", 409)
    try:
        files = doc["files"]
        for i, file in changes.changed:
            files[i] = _entry(file, files[i]["path"])
        for entry in files:
            if entry["state"] == "failed":
                entry.update(state="pending", reason=None)
        known = {entry["id"] for entry in files}
        files += _entries(
            [file for file in changes.new if file.id not in known],
            doc["folder"],
            {entry["path"] for entry in files},
        )
        _check_sizes(files)
    except Exception:
        db.lab_imports_collection.update_one(
            {"_id": import_id}, {"$set": {"status": "incomplete" if _open(doc) else "ready"}}
        )
        raise
    update = {"files": files, **_counts(files)}
    db.lab_imports_collection.update_one({"_id": import_id}, {"$set": update})
    return {**doc, **update}


def _open(doc: dict[str, Any]) -> bool:
    return any(entry["state"] in ("pending", "failed") for entry in doc["files"])


def _counts(files: list[dict[str, Any]]) -> dict[str, Any]:
    states = [entry["state"] for entry in files]
    return {
        "file_count": len(files),
        "copied_count": states.count("copied"),
        "failed_count": states.count("failed"),
        "unavailable_count": states.count("unavailable"),
        "total_bytes": sum(entry["size"] or 0 for entry in files),
    }


# ── Copying ──────────────────────────────────────────────────────────────────


def _copy_one(source: LabDataSource, import_id: str, entry: dict[str, Any]) -> int:
    """Download one file to a temporary one, check it, upload it. Its size."""
    limit = settings.lab_data.max_file_bytes
    digest = hashlib.md5(usedforsecurity=False)
    size = 0
    with tempfile.NamedTemporaryFile(prefix="depictio-lab-") as spool:
        with source.open_file(entry["id"]) as chunks:
            for chunk in chunks:
                size += len(chunk)
                if size > limit:
                    raise LabFileUnavailable(f"Larger than the {_gb(limit)} allowed per file.")
                digest.update(chunk)
                spool.write(chunk)
        spool.flush()
        if entry["size"] is not None and size != entry["size"]:
            raise LabDataError("The download came short of the file's size.", "lab_failed")
        checksum = entry["checksum"].lower()
        if re.fullmatch(r"[0-9a-f]{32}", checksum) and checksum != digest.hexdigest():
            raise LabDataError("The download does not match the file's checksum.", "lab_failed")
        instance_backend.upload_file(store.files_key(import_id, entry["path"]), spool.name)
    return size


def _copy_with_retry(
    source: LabDataSource, import_id: str, entry: dict[str, Any], stop: threading.Event
) -> dict[str, Any]:
    """What to record for one file. Raises only when no other file can succeed."""
    error = "Not copied."
    for attempt in range(_ATTEMPTS):
        if stop.is_set():
            return {}
        try:
            return {"state": "copied", "reason": None, "size": _copy_one(source, import_id, entry)}
        except LabFileUnavailable as exc:
            return {"state": "unavailable", "reason": exc.detail}
        except LabDataError as exc:
            if exc.code == "lab_token_refused":
                raise
            if exc.code in ("lab_not_found", "lab_forbidden"):
                return {"state": "unavailable", "reason": exc.detail}
            error = exc.detail
        except Exception as exc:
            logger.warning(f"Lab import {import_id}: a file was not stored ({type(exc).__name__}).")
            error = "The file could not be stored."
        if attempt + 1 < _ATTEMPTS:
            stop.wait(1.0)
    return {"state": "failed", "reason": error}


def copy_files(import_id: str, token: str) -> None:
    """Copy every pending file of an import and settle its status. Never raises."""
    try:
        _copy_files(import_id, token)
    except Exception as exc:
        detail = exc.detail if isinstance(exc, LabDataError) else "The copy failed unexpectedly."
        logger.error(f"Lab import {import_id} stopped ({type(exc).__name__}).")
        db.lab_imports_collection.update_one(
            {"_id": import_id},
            {"$set": {"status": "incomplete", "error": detail, "updated_at": utc_now_naive()}},
        )


def _copy_files(import_id: str, token: str) -> None:
    doc = db.lab_imports_collection.find_one({"_id": import_id})
    if doc is None:
        return
    files = doc["files"]
    todo = [i for i, entry in enumerate(files) if entry["state"] == "pending"]
    stop = threading.Event()
    changed: dict[str, Any] = {}
    saved_at = 0.0

    def save(**extra: Any) -> None:
        nonlocal saved_at
        # Also the sign of life ``fail_if_interrupted`` looks for.
        db.lab_imports_collection.update_one(
            {"_id": import_id},
            {"$set": {**changed, **_counts(files), "updated_at": utc_now_naive(), **extra}},
        )
        changed.clear()
        saved_at = time.monotonic()

    with (
        connect(doc["platform_id"], token) as source,
        ThreadPoolExecutor(settings.lab_data.concurrency, "lab-import") as pool,
    ):
        futures: dict[Future, int] = {
            pool.submit(_copy_with_retry, source, import_id, files[i], stop): i for i in todo
        }
        waiting = set(futures)
        try:
            while waiting:
                done, waiting = wait(waiting, timeout=5, return_when=FIRST_COMPLETED)
                for future in done:
                    i = futures[future]
                    files[i].update(future.result())
                    changed[f"files.{i}"] = files[i]
                if sum(e["size"] or 0 for e in files) > settings.lab_data.max_import_bytes:
                    raise LabDataError(
                        f"The files exceed the {_gb(settings.lab_data.max_import_bytes)} "
                        "allowed per import.",
                        "lab_import_too_large",
                    )
                if time.monotonic() - saved_at >= _SAVE_EVERY_S:
                    save()
        except BaseException:
            stop.set()
            for future in waiting:
                future.cancel()
            save()
            raise
    copied = sum(entry["state"] == "copied" for entry in files)
    if _open({"files": files}):
        save(status="incomplete", error="Some files could not be copied. Try them again.")
    elif not copied:
        save(status="incomplete", error="None of the files could be downloaded.")
    else:
        save(status="ready", error=None)
