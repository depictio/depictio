"""Fork an already-ingested local home (`depictio local clone`, #1502).

The copy keeps what ingestion produced (MongoDB, the SeaweedFS store, keys, secrets,
the CLI configuration, prerendered MultiQC figures, thumbnails, backups) and drops
what `up` makes again: state.json and ports.json (so the clone picks its own free
ports), logs, the read caches, the downloaded binaries (env/) and lock files.

Nothing kept embeds the source home in a way that survives `up`: the server's paths
and ports come from server_env() on every start, `up` rewrites the CLI
configuration's URL and S3 ports (sync_cli_config), ingested run folders can never be
inside a home, and Delta / MultiQC locations are s3:// keys without a host. Only
``weed mini``'s saved flags (s3/mini.options) may name the source home; they are
rewritten, although `up` passes those flags explicitly anyway.

Files are cloned copy-on-write where the filesystem can (APFS clonefile, btrfs/XFS
reflinks), else copied.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from depictio.cli.cli.local_stack import (
    HOME_MARKER,
    UP_LOCK,
    LocalStackError,
    Paths,
    State,
    find_server_processes,
    is_local_home,
    live_pids,
)

logger = logging.getLogger(__name__)

# Top-level entries never copied: `up` writes them again for the new home.
EXCLUDED = frozenset({"state.json", "ports.json", "logs", "env", "cache"})
# Recreated empty in the clone.
EMPTY_DIRS = ("logs", "cache")
# Owner-only, as Paths.ensure_dirs makes them.
PRIVATE_DIRS = ("keys", "cli")
# Names a mongod that ran on the data; empty after a clean shutdown, recreated at start.
MONGOD_LOCK = Path("mongo") / "mongod.lock"
MINI_OPTIONS = Path("s3") / "mini.options"


@dataclass
class CloneResult:
    source: Path
    target: Path
    copy_on_write: bool
    copied: list[str] = field(default_factory=list)


def _excluded(name: str) -> bool:
    return name in EXCLUDED or name.endswith(".lock") or name == ".DS_Store"


def _cow_command(src: Path, dst: Path) -> list[str]:
    """A `cp` that clones ``src`` to ``dst`` copy-on-write, or fails: never a silent copy."""
    if sys.platform == "darwin":
        return ["cp", "-c", "-R", "-p", str(src), str(dst)]
    return ["cp", "--reflink=always", "-a", str(src), str(dst)]


def _cow_copy(src: Path, dst: Path) -> bool:
    """Clone ``src`` to ``dst`` copy-on-write; False (nothing left at ``dst``) if it cannot."""
    try:
        result = subprocess.run(_cow_command(src, dst), capture_output=True, text=True)
    except OSError as exc:
        logger.debug("No copy-on-write cp (%s)", exc)
        return False
    if result.returncode == 0:
        return True
    logger.debug("Copy-on-write clone of %s failed: %s", src, result.stderr.strip())
    _remove(dst)
    return False


def _plain_copy(src: Path, dst: Path) -> None:
    if src.is_dir() and not src.is_symlink():
        shutil.copytree(src, dst, symlinks=True, copy_function=shutil.copy2)
    else:
        shutil.copy2(src, dst, follow_symlinks=False)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            path.unlink()


def _running_services(home: Path) -> list[str]:
    """The services running from ``home``; LocalStackError if state.json is unreadable."""
    paths = Paths(home)
    running = set(live_pids(State.load(paths)))
    with contextlib.suppress(LocalStackError):  # psutil missing: state.json only
        running |= set(find_server_processes(paths))
    return sorted(running)


@contextlib.contextmanager
def _source_locked(home: Path) -> Iterator[None]:
    """Hold the home's startup lock, so no `up` starts it while it is copied.

    No holder name is written: the lock file names only the commands local_stack knows.
    """
    try:
        import fcntl
    except ImportError as exc:
        raise LocalStackError("depictio local clone needs POSIX file locks") from exc
    try:
        handle = open(home / UP_LOCK, "a")
    except OSError as exc:
        raise LocalStackError(f"Cannot lock {home} ({exc.strerror or exc})") from exc
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LocalStackError(
                f"A `depictio local up`, `wipe` or `export` is using {home}: wait for it "
                "to finish, stop the server, then try again"
            ) from exc
        yield


def _check_target(target: Path) -> bool:
    """Refuse a target that is a file or a non-empty folder; whether it exists."""
    if not target.exists():
        return False
    if not target.is_dir():
        raise LocalStackError(f"{target} is a file: name a new or empty folder")
    try:
        content = [p.name for p in target.iterdir() if p.name != ".DS_Store"]
    except OSError as exc:
        raise LocalStackError(f"Cannot read {target} ({exc.strerror or exc})") from exc
    if content:
        raise LocalStackError(f"{target} is not empty: name a new or empty folder")
    return True


def _rewrite_home_paths(options: Path, source: Path, target: Path) -> None:
    """Point ``weed mini``'s saved flags that name the source home at the clone."""
    if not options.is_file():
        return
    old, new = str(source), str(target)
    lines = []
    for line in options.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and value.strip().startswith(old):
            line = f"{key}={value.strip().replace(old, new, 1)}"
        lines.append(line)
    options.write_text("\n".join(lines) + "\n")


def clone_home(source: Path, target: Path, log=print) -> CloneResult:
    """Copy the stopped local home ``source`` into the new or empty folder ``target``."""
    source = source.expanduser().resolve()
    target = target.expanduser().resolve()
    if not source.is_dir() or not is_local_home(source):
        raise LocalStackError(f"{source} is not a Depictio local home (it has no {HOME_MARKER})")
    if target == source or target.is_relative_to(source) or source.is_relative_to(target):
        raise LocalStackError(f"{target} overlaps {source}: name a folder outside it")
    existed = _check_target(target)

    def refuse_if_running() -> None:
        running = _running_services(source)
        if running:
            raise LocalStackError(
                f"{source} is running ({', '.join(running)}): stop it first with "
                f"DEPICTIO_LOCAL_HOME={source} depictio local down"
            )

    refuse_if_running()
    with _source_locked(source):
        refuse_if_running()
        try:
            result = _copy(source, target, log)
        except BaseException:
            if existed:
                for child in target.iterdir():
                    _remove(child)
            else:
                _remove(target)
            raise
    return result


def _copy(source: Path, target: Path, log) -> CloneResult:
    target.mkdir(parents=True, exist_ok=True)
    target.chmod(0o700)
    entries = sorted(p for p in source.iterdir() if not _excluded(p.name))
    use_cow: bool | None = None
    copied: list[str] = []
    for src in entries:
        dst = target / src.name
        if use_cow is not False:
            ok = _cow_copy(src, dst)
            if use_cow is None:
                use_cow = ok
                if not ok:
                    log("This filesystem cannot clone files copy-on-write: copying them")
            elif not ok:
                # Cloned so far, then refused: copy the rest.
                use_cow = False
            if ok:
                copied.append(src.name)
                continue
        _plain_copy(src, dst)
        copied.append(src.name)

    with contextlib.suppress(FileNotFoundError):
        (target / MONGOD_LOCK).unlink()
    _rewrite_home_paths(target / MINI_OPTIONS, source, target)
    for name in EMPTY_DIRS:
        (target / name).mkdir(exist_ok=True)
    for name in PRIVATE_DIRS:
        if (target / name).is_dir():
            (target / name).chmod(0o700)
    marker = target / HOME_MARKER
    if not marker.exists():
        marker.write_text(
            "A Depictio local home, made by `depictio local up`. "
            "`depictio local wipe` deletes its data.\n"
        )
    logger.info("Cloned %s to %s (copy-on-write: %s): %s", source, target, use_cow, copied)
    return CloneResult(source, target, bool(use_cow), copied)
