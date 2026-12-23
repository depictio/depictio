"""Copying the chosen files of a lab data platform next to the instance's data.

The user's token lives in the arguments of these functions and nowhere else:
never in Mongo, a log or the Celery queue. That is why the copy runs in the API
process: a restart cuts it short, and the user continues it with a token.
"""

from __future__ import annotations

import asyncio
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
from pymongo.errors import DuplicateKeyError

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
_LEFT = ("pending", "failed")
# Apart from the threads that answer requests: a copy can take an hour.
_COPIES = ThreadPoolExecutor(settings.lab_data.max_copies, "lab-copy")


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


def _shared(first: list[str], second: list[str]) -> int:
    """How many leading segments two paths share."""
    count = 0
    for one, other in zip(first, second, strict=False):
        if one != other:
            break
        count += 1
    return count


def base_folders(files: list[LabFile]) -> list[list[str]]:
    """For each storage the files are on, the deepest folder holding them all.

    This is what is cut from their paths. Files are on the same storage when
    their paths start alike.
    """
    bases: dict[str, list[str]] = {}
    for file in files:
        folder = _segments(file.location)[:-1]
        if folder:
            base = bases.setdefault(folder[0], folder)
            bases[folder[0]] = base[: _shared(base, folder)]
    return list(bases.values())


def relative_path(file: LabFile, bases: list[list[str]]) -> str:
    """Where ``file`` goes in the import: its path below its storage's folder.

    A file added to the study later can be next to that folder: it keeps its
    path from the first folder they share. The platform's absolute path never
    shows.
    """
    parts = _segments(file.location)
    kept = ["other", file.id, *_segments(file.name)[-1:]]
    for i, base in enumerate(bases):
        if parts and parts[0] == base[0]:
            kept = parts[_shared(parts[:-1], base) :]
            if i:
                kept = [f"storage-{i + 1}", *kept]
            break
    return re.sub(r"[\x00-\x1f\x7f\\]", "_", "/".join(kept))


def _is_outside(file: LabFile, bases: list[list[str]]) -> bool:
    parts = _segments(file.location)[:-1]
    return not any(parts[: len(base)] == base for base in bases)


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


def _entries(files: list[LabFile], bases: list[list[str]], taken: set[str]) -> list[dict[str, Any]]:
    entries = []
    for file in files:
        path = relative_path(file, bases)
        if path in taken:  # the same path on two storage volumes
            path = f"other/{file.id}/{path.rsplit('/', 1)[-1]}"
        taken.add(path)
        entries.append(_entry(file, path))
    return entries


def _check_sizes(
    entries: list[dict[str, Any]], owner_id: ObjectId, import_id: str | None = None
) -> None:
    limits = settings.lab_data
    big = next((e for e in entries if (e["size"] or 0) > limits.max_file_bytes), None)
    if big:
        raise LabDataError(
            f"'{big['path']}' is larger than the {_gb(limits.max_file_bytes)} allowed per file.",
            "lab_file_too_large",
            422,
        )
    total = sum(e["size"] or 0 for e in entries)
    if total > limits.max_import_bytes:
        raise LabDataError(
            f"These files are larger than the {_gb(limits.max_import_bytes)} allowed per import.",
            "lab_import_too_large",
            422,
        )
    others = db.lab_imports_collection.find(
        {"owner_id": owner_id, "_id": {"$ne": import_id}}, {"total_bytes": 1}
    )
    if total + sum(doc.get("total_bytes") or 0 for doc in others) > limits.max_user_bytes:
        raise LabDataError(
            f"Your imports would exceed the {_gb(limits.max_user_bytes)} allowed per user. "
            "Delete a project made from one first.",
            "lab_quota",
            422,
        )


def _gb(size: int) -> str:
    return f"{size / 1024**3:g} GB"


# ── Starting ─────────────────────────────────────────────────────────────────


def _already_copying() -> LabDataError:
    return LabDataError(
        "Another import is still copying. Wait for it to finish.", "lab_import_running", 409
    )


def _assert_can_copy(owner_id: ObjectId) -> None:
    """Refuse early what the ``one_copy_per_owner`` index would, and an instance at its limit.

    Reading the running imports also settles those a restart cut short.
    """
    running = [
        doc
        for doc in db.lab_imports_collection.find({"status": "running"}, store.WITHOUT_FILES)
        if store.fail_if_interrupted(doc)["status"] == "running"
    ]
    if any(doc["owner_id"] == owner_id for doc in running):
        raise _already_copying()
    if len(running) >= settings.lab_data.max_copies:
        raise LabDataError(
            "Several imports are already copying here. Try again in a few minutes.",
            "lab_busy",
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
    _assert_can_copy(owner_id)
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
    bases = base_folders(listed)
    entries = _entries(chosen, bases, set())
    _check_sizes(entries, owner_id)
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
            "lab": scope.lab,
            "parent": scope.parent,
        },
        # Whether the projects made from it are shown to the scope's lab.
        "share_with_lab": False,
        "web_url": web_url,
        "bases": bases,
        "files": entries,
        # Seen and not chosen: a later pull does not call them new.
        "left_out": [file.id for file in listed if file.id not in wanted],
        "status": "running",
        # Which copy may write here: a new one, or a delete, stops the previous.
        "copy_id": uuid.uuid4().hex,
        "error": None,
        **_counts(entries),
        "created_at": now,
        "updated_at": now,
    }
    store.drop_abandoned()
    try:
        db.lab_imports_collection.insert_one(doc)
    except DuplicateKeyError:
        raise _already_copying() from None
    return doc


@dataclass
class Changes:
    """What a pull would do. ``missing`` files are reported, never removed."""

    new: list[LabFile]
    changed: list[tuple[int, LabFile]]
    missing: list[str]
    remaining: int
    # New files outside the folders of the import: a collection may not match them.
    outside: int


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
        remaining=sum(
            e["state"] in _LEFT or (e["state"] == "unavailable" and e["id"] in online)
            for e in doc["files"]
        ),
        outside=sum(_is_outside(file, doc["bases"]) for file in new),
    )


def look_for_changes(doc: dict[str, Any], token: str) -> Changes:
    scope = LabScope(**doc["scope"])
    with connect(doc["platform_id"], token) as source:
        return compare(doc, source.list_files(scope, settings.lab_data.max_files))


def start_pull(import_id: str, changes: Changes) -> dict[str, Any]:
    """Queue what ``changes`` found, and take the import for one copy."""
    before = db.lab_imports_collection.find_one({"_id": import_id}, store.WITHOUT_FILES)
    if before is None:
        raise LabDataError("This import is gone.", "lab_import_gone", 404)
    _assert_can_copy(before["owner_id"])
    copy_id = uuid.uuid4().hex
    try:
        doc = db.lab_imports_collection.find_one_and_update(
            {"_id": import_id, "status": before["status"], "copy_id": before["copy_id"]},
            {"$set": {"status": "running", "copy_id": copy_id, "updated_at": utc_now_naive()}},
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        raise _already_copying() from None
    if doc is None:
        raise _already_copying()
    mine = {"_id": import_id, "copy_id": copy_id, "status": "running"}
    try:
        files = doc["files"]
        for i, file in changes.changed:
            files[i] = _entry(file, files[i]["path"])
        for entry in files:
            if entry["state"] in ("failed", "unavailable"):
                entry.update(state="pending", reason=None)
        known = {entry["id"] for entry in files}
        files += _entries(
            [file for file in changes.new if file.id not in known],
            doc["bases"],
            {entry["path"] for entry in files},
        )
        _check_sizes(files, doc["owner_id"], import_id)
        update = {"files": files, "error": None, **_counts(files)}
        db.lab_imports_collection.update_one(mine, {"$set": update})
    except Exception:
        db.lab_imports_collection.update_one(mine, {"$set": {"status": before["status"]}})
        raise
    return {**doc, **update}


def _open(doc: dict[str, Any]) -> bool:
    return any(entry["state"] in _LEFT for entry in doc["files"])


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


class _Superseded(Exception):
    """The import was deleted, or taken by a later copy, while this one ran."""


async def copy_in_background(import_id: str, copy_id: str, token: str) -> None:
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_COPIES, copy_files, import_id, copy_id, token)


def copy_files(import_id: str, copy_id: str, token: str) -> None:
    """Copy every pending file of an import and settle its status. Never raises."""
    try:
        _copy_files(import_id, copy_id, token)
    except _Superseded:
        try:
            left = db.lab_imports_collection.find_one({"_id": import_id}, {"status": 1})
            if left is None or left["status"] == "deleting":
                # Files this copy uploaded after the delete went through.
                store.erase(import_id)
        except Exception as exc:
            logger.warning(f"Lab import {import_id} not cleaned up ({type(exc).__name__}).")
    except Exception as exc:
        detail = exc.detail if isinstance(exc, LabDataError) else "The copy failed unexpectedly."
        logger.error(f"Lab import {import_id} stopped ({type(exc).__name__}).")
        db.lab_imports_collection.update_one(
            {"_id": import_id, "copy_id": copy_id, "status": "running"},
            {"$set": {"status": "incomplete", "error": detail, "updated_at": utc_now_naive()}},
        )


def _copy_files(import_id: str, copy_id: str, token: str) -> None:
    mine = {"_id": import_id, "copy_id": copy_id, "status": "running"}
    doc = db.lab_imports_collection.find_one(mine)
    if doc is None:
        raise _Superseded
    files = doc["files"]
    todo = [i for i, entry in enumerate(files) if entry["state"] == "pending"]
    stop = threading.Event()
    changed: dict[str, Any] = {}
    saved_at = 0.0

    def save(**extra: Any) -> None:
        nonlocal saved_at
        # Also the sign of life ``fail_if_interrupted`` looks for.
        found = db.lab_imports_collection.update_one(
            mine, {"$set": {**changed, **_counts(files), "updated_at": utc_now_naive(), **extra}}
        )
        if not found.matched_count:
            raise _Superseded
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
        except BaseException as exc:
            stop.set()
            for future in waiting:
                future.cancel()
            if not isinstance(exc, _Superseded):
                save()
            raise
    copied = sum(entry["state"] == "copied" for entry in files)
    if _open({"files": files}):
        save(status="incomplete", error="Some files could not be copied. Try them again.")
    elif not copied:
        save(status="incomplete", error="None of the files could be downloaded.")
    else:
        save(status="ready", error=None)
