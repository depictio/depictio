"""`depictio local up --reload`: restart the API and the worker when the code changes.

Run as ``python -m depictio.cli.cli.local_reload <home>``: `up` returns once the
server answers, so the watcher is a process of its own, recorded in state.json under
``reload`` like the services, stopped first by `down` and listed by `status`.

It watches the ``depictio`` package of the home's ``code_path`` through native file
system events (inotify, FSEvents, ReadDirectoryChangesW, via watchfiles), never by
polling, so an idle watcher costs no CPU. Folders that hold no server code (tests,
the viewer, virtual environments, caches, projects, docs) are not watched at all:
each kept folder is watched on its own, non-recursively, so a large node_modules or
.venv inside the tree adds no watch either. A folder created later is picked up.

Only the API and the worker restart; MongoDB, Redis and SeaweedFS keep running.
watchfiles is imported only here, at run time: the CLI-only install has no need of it.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

# Folder names never watched, wherever they are under depictio/.
IGNORED_DIRS = frozenset(
    {
        "tests",
        "viewer",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "projects",
        "docs",
        "dist",
        "build",
        "keys",
    }
)
# Group the events of one save, a checkout or a formatter run into one restart.
DEBOUNCE_MS = 500
# How often the watch loop wakes while waiting; it only sleeps meanwhile, the events
# come from the OS.
STEP_MS = 200

INSTALL_HINT = (
    "--reload needs watchfiles, which this environment lacks. Install it with: "
    'uv tool install --force "depictio[local]" (or uv pip install watchfiles in the '
    "environment running depictio)"
)


def watchfiles_available() -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec("watchfiles") is not None
    except (ImportError, ValueError):
        return False


def ignored_dir(name: str) -> bool:
    """Whether a folder named ``name`` holds no server code to watch."""
    return name in IGNORED_DIRS or name.startswith(".") or name.endswith(".egg-info")


def watch_roots(code: Path) -> list[Path]:
    """The folders under ``code``/depictio to watch, each one non-recursively."""
    roots: list[Path] = []
    for folder, dirs, _files in os.walk(code / "depictio"):
        dirs[:] = sorted(d for d in dirs if not ignored_dir(d))
        roots.append(Path(folder))
    return roots


def reload_relevant(path: str, code: Path) -> bool:
    """Whether a change to ``path`` restarts the server: a .py file of the depictio
    package of ``code``, outside the ignored folders."""
    if not path.endswith(".py"):
        return False
    try:
        rel = Path(path).relative_to(code / "depictio")
    except ValueError:
        return False
    return not any(ignored_dir(part) for part in rel.parts[:-1])


def _new_folder(path: str, code: Path) -> bool:
    """Whether ``path`` is a folder created under the watched tree, which then needs a
    watch of its own."""
    try:
        rel = Path(path).relative_to(code / "depictio")
    except ValueError:
        return False
    return not any(ignored_dir(part) for part in rel.parts) and os.path.isdir(path)


def _log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


def _batches(code: Path) -> Iterator[tuple[list[str], bool]]:
    """Each batch of relevant changes: the .py files changed, and whether a folder was
    added (so the watched folders are listed again)."""
    import watchfiles

    def accept(change: watchfiles.Change, path: str) -> bool:
        if reload_relevant(path, code):
            return True
        return change == watchfiles.Change.added and _new_folder(path, code)

    while True:
        roots = watch_roots(code)
        _log(f"Watching {len(roots)} folders under {code / 'depictio'}")
        for changes in watchfiles.watch(
            *roots,
            watch_filter=accept,
            debounce=DEBOUNCE_MS,
            step=STEP_MS,
            recursive=False,
            # Never poll, whatever WATCHFILES_FORCE_POLLING says.
            force_polling=False,
            raise_interrupt=False,
        ):
            files = sorted(p for _c, p in changes if p.endswith(".py"))
            added = any(
                _c == watchfiles.Change.added and not p.endswith(".py") for _c, p in changes
            )
            yield files, added
            if added:
                break
        else:
            return  # interrupted


def main(argv: list[str] | None = None) -> int:
    from depictio.cli.cli.local_stack import LocalStackError, Paths, State, restart_app_processes

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m depictio.cli.cli.local_reload <local home>", file=sys.stderr)
        return 2
    paths = Paths(Path(args[0]))
    if not watchfiles_available():
        print(INSTALL_HINT, file=sys.stderr)
        return 1
    try:
        state = State.load(paths)
    except LocalStackError as exc:
        print(exc, file=sys.stderr)
        return 1
    if state is None or not state.code_path:
        print(f"No server recorded in {paths.state}, or no code path: nothing to watch")
        return 1
    code = Path(state.code_path)
    for files, _added in _batches(code):
        if not files:
            continue
        shown = ", ".join(os.path.relpath(f, code) for f in files[:5])
        more = f" and {len(files) - 5} more" if len(files) > 5 else ""
        _log(f"Changed: {shown}{more}: restarting the API and the worker")
        try:
            if restart_app_processes(paths, log=_log) is None:
                _log("The server is no longer recorded: stopping")
                return 0
        except (LocalStackError, OSError) as exc:
            _log(f"Restart failed: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
