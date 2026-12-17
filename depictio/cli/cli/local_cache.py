"""List and prune depictio's shared cache (`depictio local cache list` / `prune`).

The cache root (local_stack.cache_root) holds:

- ``env/<hash>/``: the services envs (MongoDB, Redis, SeaweedFS) every local home
  shares, one per specs and platform. ``local_stack.shared_env_dir()`` is the current
  one; a spec bump installs next to it, so the old ones pile up. A home started before
  the bump may still run binaries from an old one: such an env is "in use" when one of
  its executables is the executable of a live process (psutil; without it, unknown).
  ``<hash>.lock`` is held while it installs; a folder without the marker
  (``SPECS_MARKER``, written last) is an unfinished install.
- ``viewer/<hash>/``: viewer bundles (viewer_cache). A checkout's ``dist/`` holds
  hardlinks to their files, so deleting an entry never breaks a served bundle.
- ``*.tmp*`` folders an interrupted copy or install left behind.

Every function takes the cache root explicitly, so tests run on a temporary folder.
Nothing outside the root is looked at or deleted, and no symlink is followed.
Stdlib only (psutil when importable): this runs on the CLI-only install.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

from depictio.cli.cli.local_stack import SPECS_MARKER, LocalStackError

ENV = "env"
VIEWER = "viewer"
LEFTOVER = "leftover"

# A temporary folder younger than this may belong to a copy or install in progress.
TMP_GRACE_SECONDS = 3600


@dataclass
class CacheItem:
    kind: str  # env | viewer | leftover
    name: str
    path: str
    size_bytes: int
    last_used: float
    # env only: the env this depictio uses.
    current: bool = False
    # env only: a live process runs one of its executables; None when unknown (no psutil).
    in_use: bool | None = False
    # env only: its install lock is held (an install in progress).
    locked: bool = False
    # env only: its marker is there (a finished install).
    complete: bool = True


@dataclass
class PruneCandidate:
    item: CacheItem
    reason: str


def _size(path: Path) -> int:
    total = 0
    for folder, _dirs, files in os.walk(path):  # followlinks=False by default
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


def _mtime(path: Path) -> float:
    try:
        return path.lstat().st_mtime
    except OSError:
        return 0.0


def live_executables() -> list[str] | None:
    """The executables of the live processes this user can see, or None without psutil
    (a server dependency, absent from the CLI-only install)."""
    try:
        import psutil
    except ImportError:
        return None
    exes = []
    for proc in psutil.process_iter(["exe"]):
        exe = (proc.info or {}).get("exe")
        if exe:
            exes.append(exe)
    return exes


def _lock_path(env: Path) -> Path:
    return env.with_name(env.name + ".lock")


@contextlib.contextmanager
def _env_lock(env: Path, create: bool) -> Iterator[bool]:
    """Try ``env``'s install lock without waiting: yields whether it was taken (and holds
    it until the block ends). No lock file and ``create`` false: taken, as nobody holds it.
    Without fcntl nothing can be checked, so never taken."""
    try:
        import fcntl
    except ImportError:
        yield False
        return
    lock = _lock_path(env)
    if lock.is_symlink() or (not create and not lock.exists()):
        yield not lock.is_symlink()
        return
    with open(lock, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _is_locked(env: Path) -> bool:
    with _env_lock(env, create=False) as taken:
        return not taken


def _in_use(env: Path, exes: list[str] | None) -> bool | None:
    if exes is None:
        return None
    prefix = os.path.realpath(env) + os.sep
    return any(os.path.realpath(exe).startswith(prefix) for exe in exes)


def _leftover(path: Path) -> CacheItem:
    return CacheItem(LEFTOVER, path.name, str(path), _size(path), _mtime(path))


def _subdirs(folder: Path) -> list[Path]:
    """The real folders directly in ``folder``; nothing when it is a symlink."""
    if folder.is_symlink() or not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.is_dir() and not p.is_symlink())


def list_cache(
    root: Path,
    current_env: Path | None = None,
    executables: Callable[[], list[str] | None] | None = None,
) -> list[CacheItem]:
    """Every entry of the cache under ``root``: envs, viewer bundles and leftovers."""
    if root.is_symlink() or not root.is_dir():
        return []
    items: list[CacheItem] = []
    envs = _subdirs(root / ENV)
    exes = (executables or live_executables)() if envs else None
    current = os.path.realpath(current_env) if current_env is not None else None
    for env in envs:
        if ".tmp" in env.name:
            items.append(_leftover(env))
            continue
        marker = env / SPECS_MARKER
        items.append(
            CacheItem(
                ENV,
                env.name,
                str(env),
                _size(env),
                max(_mtime(env), _mtime(marker)),
                current=os.path.realpath(env) == current,
                in_use=_in_use(env, exes),
                locked=_is_locked(env),
                complete=marker.is_file() and not marker.is_symlink(),
            )
        )
    for entry in _subdirs(root / VIEWER):
        if ".tmp" in entry.name:
            items.append(_leftover(entry))
        elif not entry.name.startswith("."):
            # The folder's atime: a cache hit sets it (viewer_cache.ensure_viewer). Reading
            # the folder to size it may move it too (relatime), so it is put back.
            st = entry.lstat()
            size = _size(entry)
            with contextlib.suppress(OSError):
                os.utime(entry, ns=(st.st_atime_ns, st.st_mtime_ns), follow_symlinks=False)
            items.append(CacheItem(VIEWER, entry.name, str(entry), size, st.st_atime))
    return items


def prune_candidates(
    items: list[CacheItem],
    older_than: float,
    keep: int = 3,
    force: bool = False,
    now: float | None = None,
) -> list[PruneCandidate]:
    """What ``prune`` deletes: viewer bundles unused for more than ``older_than`` seconds
    beyond the ``keep`` most recently used; envs neither current, in use nor locked
    (``force`` also takes those whose use is unknown); unfinished installs nobody is
    running; leftovers older than an hour."""
    now = time.time() if now is None else now
    found: list[PruneCandidate] = []
    viewers = sorted((i for i in items if i.kind == VIEWER), key=lambda i: -i.last_used)
    for item in viewers[max(keep, 0) :]:
        if item.last_used < now - older_than:
            found.append(PruneCandidate(item, "unused"))
    for item in items:
        if item.kind == LEFTOVER and item.last_used < now - TMP_GRACE_SECONDS:
            found.append(PruneCandidate(item, "leftover"))
        elif item.kind == ENV and not item.current and not item.locked:
            if item.in_use is True:
                continue
            if not item.complete:
                found.append(PruneCandidate(item, "unfinished install"))
            elif item.in_use is False or force:
                found.append(PruneCandidate(item, "not current"))
    return found


def skipped_unknown_envs(items: list[CacheItem]) -> list[CacheItem]:
    """Old finished envs kept because nothing tells whether a home runs them (no psutil)."""
    return [
        i
        for i in items
        if i.kind == ENV and not i.current and not i.locked and i.complete and i.in_use is None
    ]


def remove(
    root: Path,
    candidate: PruneCandidate,
    current_env: Path | None = None,
    executables: Callable[[], list[str] | None] | None = None,
    force: bool = False,
) -> None:
    """Delete one candidate, re-checking it is directly in ``root``'s env/ or viewer/
    and, for an env, under its install lock that it is still not current nor in use."""
    path = Path(candidate.item.path)
    parents = {(root / ENV).resolve(), (root / VIEWER).resolve()}
    if (
        root.is_symlink()
        or path.is_symlink()
        or path.parent.is_symlink()
        or path.parent.resolve() not in parents
    ):
        raise LocalStackError(f"{path} is not directly in {root}/env or /viewer: not deleted")
    if not path.is_dir():
        return
    if candidate.item.kind != ENV:
        shutil.rmtree(path)
        return
    with _env_lock(path, create=True) as taken:
        if not taken:
            raise LocalStackError(f"{path} is being installed: not deleted")
        if current_env is not None and os.path.realpath(path) == os.path.realpath(current_env):
            raise LocalStackError(f"{path} is the current services env: not deleted")
        in_use = _in_use(path, (executables or live_executables)())
        if in_use or (in_use is None and candidate.item.complete and not force):
            raise LocalStackError(f"{path} may be running a local home: not deleted")
        shutil.rmtree(path)


def as_json(items: list[CacheItem]) -> str:
    return json.dumps([asdict(i) for i in items], indent=2)
