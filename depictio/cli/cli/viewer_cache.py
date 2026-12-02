"""Viewer bundles shared by every checkout on this machine, keyed by their sources.

A `vite build` of the viewer takes minutes and gigabytes of memory. Two checkouts
(worktrees, say) whose viewer sources are byte for byte the same build the same bundle,
so the first build is kept in ``<cache>/viewer/<hash>/`` and the others hardlink it into
their own ``depictio/viewer/dist`` instead of building.

``dist/.depictio-build-hash`` records the sources hash a bundle was built from. Its
mtime is when hashing started: ``viewer_outdated`` reads it as the build time, since
hardlinked files keep the mtimes of the checkout that built them.

Stdlib only, plus local_stack: this runs on the CLI-only install.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from depictio.cli.cli import local_stack

logger = logging.getLogger(__name__)

BUILD_HASH_FILE = ".depictio-build-hash"


def cache_root() -> Path:
    """Depictio's cache folder: $DEPICTIO_CACHE_DIR, else $XDG_CACHE_HOME/depictio,
    else ~/.cache/depictio."""
    explicit = os.environ.get("DEPICTIO_CACHE_DIR")
    if explicit:
        return Path(explicit).expanduser()
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return Path(xdg).expanduser() / "depictio"
    return Path.home() / ".cache" / "depictio"


def viewer_cache_dir() -> Path:
    return cache_root() / "viewer"


def _dist(workspace: Path) -> Path:
    return workspace / "depictio" / "viewer" / "dist"


def viewer_sources_hash(workspace: Path) -> str:
    """sha256 of the files the viewer build reads: workspace-relative path and content,
    in path order, so the same sources hash alike wherever the checkout is."""
    files: list[tuple[str, str]] = []
    for source in local_stack._viewer_sources(workspace):
        if os.path.isfile(source):
            rel = os.path.relpath(source, workspace).replace(os.sep, "/")
            files.append((rel, source))
    files.sort()
    digest = hashlib.sha256()
    for rel, source in files:
        try:
            with open(source, "rb") as f:
                data = f.read()
        except OSError:
            continue
        name = rel.encode()
        digest.update(b"%d:%s\0%d\0" % (len(name), name, len(data)))
        digest.update(data)
    return digest.hexdigest()


def read_build_hash(dist: Path) -> str | None:
    try:
        return (dist / BUILD_HASH_FILE).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _stamp(dist: Path, sources_hash: str, started: float) -> None:
    marker = dist / BUILD_HASH_FILE
    marker.write_text(sources_hash + "\n", encoding="utf-8")
    os.utime(marker, (started, started))


def _link_or_copy(src: str, dst: str) -> None:
    try:
        os.link(src, dst)
    except OSError:
        # Another filesystem (EXDEV), or one without hardlinks.
        shutil.copy2(src, dst)


def _clone_tree(src: Path, dst: Path, link: bool) -> None:
    """``src`` into the new folder ``dst``, without the build hash marker."""
    for folder, _dirs, files in os.walk(src):
        rel = os.path.relpath(folder, src)
        target = os.path.join(dst, rel) if rel != "." else str(dst)
        os.makedirs(target, exist_ok=True)
        for f in files:
            if rel == "." and f == BUILD_HASH_FILE:
                continue
            s, d = os.path.join(folder, f), os.path.join(target, f)
            if link:
                _link_or_copy(s, d)
            else:
                shutil.copy2(s, d)


def _materialise(entry: Path, dist: Path) -> None:
    """Replace ``dist`` by hardlinks to the cached ``entry``, swapped in by rename so the
    server never sees half a bundle."""
    tmp = dist.parent / f".dist-tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        _clone_tree(entry, tmp, link=True)
        old = None
        if dist.exists():
            old = dist.parent / f".dist-old-{os.getpid()}-{uuid.uuid4().hex[:8]}"
            os.rename(dist, old)
        os.rename(tmp, dist)
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


def _store(dist: Path, sources_hash: str) -> None:
    """Keep the bundle in ``dist`` as the cache entry for ``sources_hash``. Copied, not
    linked: an edit in the checkout must not reach the cache. Safe against a concurrent
    store of the same hash (the first rename wins). Never fails the build."""
    cache = viewer_cache_dir()
    entry = cache / sources_hash
    if (entry / "index.html").is_file():
        return
    tmp = cache / f".tmp-{sources_hash[:12]}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        cache.mkdir(parents=True, exist_ok=True)
        _clone_tree(dist, tmp, link=False)
        os.rename(tmp, entry)
        logger.debug("Viewer bundle cached in %s", entry)
    except OSError as exc:
        logger.debug("Viewer bundle not cached in %s: %s", entry, exc)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


def ensure_viewer(workspace: Path, log_path: Path) -> str:
    """Bring ``workspace``'s viewer bundle up to date: from the cache when a bundle of the
    same sources was built before ("cache"), else by building it ("built"), which is then
    cached for the other checkouts.

    Raises what local_stack.build_viewer raises.
    """
    dist = _dist(workspace)
    started = time.time()
    sources_hash = viewer_sources_hash(workspace)
    entry = viewer_cache_dir() / sources_hash
    if (entry / "index.html").is_file():
        try:
            _materialise(entry, dist)
        except OSError as exc:
            logger.debug("Cached viewer bundle %s not usable: %s", entry, exc)
        else:
            _stamp(dist, sources_hash, started)
            with_access = time.time()
            os.utime(entry, (with_access, os.stat(entry).st_mtime))
            logger.debug("Viewer bundle reused from %s", entry)
            return "cache"
    local_stack.build_viewer(workspace, log_path)
    # A source edited during the build: the bundle matches neither hash, so neither
    # cache it nor claim it (its mtime has the next `up` rebuild).
    if viewer_sources_hash(workspace) == sources_hash:
        _store(dist, sources_hash)
        _stamp(dist, sources_hash, started)
    return "built"


@dataclass(frozen=True)
class CacheEntry:
    path: Path
    sources_hash: str
    size_bytes: int
    last_used: float  # the folder's atime, which a cache hit refreshes


def list_viewer_cache() -> list[CacheEntry]:
    """The cached viewer bundles, least recently used first (for eviction)."""
    cache = viewer_cache_dir()
    if not cache.is_dir():
        return []
    entries = []
    for entry in cache.iterdir():
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        size = 0
        for folder, _dirs, files in os.walk(entry):
            for f in files:
                try:
                    size += os.stat(os.path.join(folder, f)).st_size
                except OSError:
                    pass
        entries.append(CacheEntry(entry, entry.name, size, entry.stat().st_atime))
    return sorted(entries, key=lambda e: e.last_used)
