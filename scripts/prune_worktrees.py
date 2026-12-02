#!/usr/bin/env python3
"""List and prune the git worktrees of this repository, with the local homes they run.

A developer tool, not part of the shipped CLI (#1502). Run it from any checkout of the
repository:

    python scripts/prune_worktrees.py                 # dry run: a table, nothing changes
    python scripts/prune_worktrees.py --yes           # remove merged / gone worktrees
    python scripts/prune_worktrees.py --yes --include-unmerged   # also clean unmerged ones

For every worktree but the main one it shows the branch, whether that branch is merged
into origin/main (or its upstream is gone after ``git fetch --prune``, which catches
squash merges), whether the tree is dirty, its size, and the ``depictio local`` homes
whose state.json ``code_path`` lies inside it.

``--yes`` removes a selected worktree (``git worktree remove``; ``--force`` only with
``--force``), then its stopped homes, then deletes the branch only when it is merged or
gone. Never touched: the main worktree, the one this runs from, locked worktrees, and any
worktree a running home still uses. Unmerged and empty branches (nothing of their own
beyond origin/main, e.g. a fresh agent worktree) are kept unless ``--include-unmerged``,
and their branches are never deleted.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

BASE = "origin/main"

# Branch statuses. Only these two let the branch itself be deleted.
MERGED, GONE, EMPTY, UNMERGED, DETACHED = "merged", "gone", "empty", "unmerged", "detached"
DELETABLE_BRANCH = {MERGED, GONE}


@dataclass
class Worktree:
    path: str
    head: str = ""
    branch: str | None = None
    bare: bool = False
    detached: bool = False
    locked: bool = False
    prunable: bool = False


@dataclass
class Home:
    path: str
    code_path: str
    running: bool | None


@dataclass
class Row:
    worktree: Worktree
    status: str
    dirty: bool
    size_bytes: int = 0
    homes: list[Home] = field(default_factory=list)


@dataclass
class Decision:
    row: Row
    remove: bool
    reason: str
    delete_branch: bool = False


# ---------------------------------------------------------------- pure parts


def parse_porcelain(text: str) -> list[Worktree]:
    """``git worktree list --porcelain``: blank-line separated records, main first."""
    worktrees: list[Worktree] = []
    current: Worktree | None = None
    for line in text.splitlines():
        if not line.strip():
            current = None
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            current = Worktree(path=value)
            worktrees.append(current)
        elif current is None:
            continue
        elif key == "HEAD":
            current.head = value
        elif key == "branch":
            current.branch = value.removeprefix("refs/heads/")
        elif key == "bare":
            current.bare = True
        elif key == "detached":
            current.detached = True
        elif key == "locked":
            current.locked = True
        elif key == "prunable":
            current.prunable = True
    return worktrees


def classify(
    branch: str | None, *, is_ancestor: bool, has_own_commits: bool, upstream_gone: bool
) -> str:
    """The status of a worktree's branch relative to origin/main."""
    if branch is None:
        return DETACHED
    if upstream_gone:
        return GONE
    if is_ancestor:
        return MERGED if has_own_commits else EMPTY
    return UNMERGED


def _inside(path: str, folder: str) -> bool:
    p, f = os.path.normpath(path), os.path.normpath(folder)
    return p == f or p.startswith(f.rstrip(os.sep) + os.sep)


def linked_homes(worktree_path: str, homes: list[Home]) -> list[Home]:
    """The homes whose recorded code lies inside ``worktree_path``."""
    return [h for h in homes if h.code_path and _inside(h.code_path, worktree_path)]


def decide(
    row: Row,
    *,
    main_path: str,
    current_path: str,
    force: bool = False,
    include_unmerged: bool = False,
) -> Decision:
    """Whether ``--yes`` removes this worktree, and why not when it does not."""
    wt = row.worktree
    path = os.path.normpath(wt.path)
    if path == os.path.normpath(main_path):
        return Decision(row, False, "main worktree")
    if _inside(current_path, path):
        return Decision(row, False, "current worktree")
    if wt.bare:
        return Decision(row, False, "bare")
    if wt.locked:
        return Decision(row, False, "locked")
    if any(h.running is not False for h in row.homes):
        return Decision(row, False, "a linked home is running (or unreadable)")
    if row.status not in DELETABLE_BRANCH and not include_unmerged:
        return Decision(row, False, f"{row.status} (use --include-unmerged)")
    if row.dirty and not force:
        return Decision(row, False, "dirty (use --force)")
    return Decision(row, True, "", delete_branch=row.status in DELETABLE_BRANCH)


# ---------------------------------------------------------------- git and disk


def _git(repo: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=check)


def _gone_branches(repo: str) -> set[str]:
    out = _git(
        repo, "for-each-ref", "--format=%(refname:short)\t%(upstream:track)", "refs/heads"
    ).stdout
    return {
        name
        for name, _, track in (line.partition("\t") for line in out.splitlines())
        if track.strip() == "[gone]"
    }


def _status(repo: str, wt: Worktree, gone: set[str], mainline: set[str]) -> str:
    if wt.branch is None:
        return DETACHED
    ref = f"refs/heads/{wt.branch}"
    tip = _git(repo, "rev-parse", ref, check=False).stdout.strip()
    is_ancestor = _git(repo, "merge-base", "--is-ancestor", ref, BASE, check=False).returncode == 0
    # A tip on main's first-parent line is where the branch started: nothing of its own
    # (or a fast-forward merge, which is kept as "empty" to stay on the safe side). A tip
    # main reaches only through a merge commit was merged.
    return classify(
        wt.branch,
        is_ancestor=is_ancestor,
        has_own_commits=tip not in mainline,
        upstream_gone=wt.branch in gone,
    )


def _mainline(repo: str) -> set[str]:
    out = _git(repo, "rev-list", "--first-parent", BASE, check=False).stdout
    return set(out.split())


def _dirty(path: str) -> bool:
    if not Path(path).is_dir():
        return False
    return bool(_git(path, "status", "--porcelain", check=False).stdout.strip())


def _size(path: str) -> int:
    if not Path(path).is_dir():
        return 0
    try:
        out = subprocess.run(["du", "-sk", path], capture_output=True, text=True, check=True)
        return int(out.stdout.split()[0]) * 1024
    except (OSError, ValueError, IndexError, subprocess.CalledProcessError):
        return 0


def _pid_alive(pid: object) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def find_homes(root: Path) -> list[Home]:
    """The local homes under ``root``: through depictio's own helpers when importable,
    else by reading each ``local*/state.json``."""
    try:
        from depictio.cli.cli import local_homes
    except Exception:  # noqa: BLE001 - any import failure means: read the files ourselves
        local_homes = None
    if local_homes is not None:
        return [
            Home(i.path, i.code_path, i.running)
            for i in (local_homes.describe_home(p) for p in local_homes.discover_homes(root))
        ]
    homes = []
    for home in sorted(root.glob("local*")):
        state = home / "state.json"
        if not home.is_dir() or not state.is_file():
            continue
        try:
            data = json.loads(state.read_text())
            pids = data.get("pids") or {}
            running = any(_pid_alive(p) for p in pids.values())
            code = data.get("code_path") if isinstance(data.get("code_path"), str) else ""
        except (OSError, ValueError, AttributeError):
            homes.append(Home(str(home), "", None))
            continue
        homes.append(Home(str(home), code, running))
    return homes


def _human(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _print_table(decisions: list[Decision], yes: bool) -> None:
    head = ("worktree", "branch", "status", "dirty", "size", "homes", "action")
    rows = []
    for d in decisions:
        r = d.row
        homes = ", ".join(
            f"{Path(h.path).name}{'' if h.running is False else ' (running)'}" for h in r.homes
        )
        action = ("remove" if yes else "would remove") if d.remove else f"keep: {d.reason}"
        if d.remove and d.delete_branch:
            action += " + branch"
        rows.append(
            (
                r.worktree.path,
                r.worktree.branch or "(detached)",
                r.status,
                "yes" if r.dirty else "no",
                _human(r.size_bytes),
                homes or "-",
                action,
            )
        )
    widths = [max(len(str(x)) for x in col) for col in zip(head, *rows)]
    for line in (head, *rows):
        print("  ".join(str(v).ljust(w) for v, w in zip(line, widths)).rstrip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--yes", action="store_true", help="remove (default: dry run)")
    parser.add_argument("--force", action="store_true", help="also remove dirty worktrees")
    parser.add_argument(
        "--include-unmerged",
        action="store_true",
        help="also remove clean unmerged / empty worktrees (their branches are kept)",
    )
    parser.add_argument("--no-fetch", action="store_true", help="skip git fetch --prune")
    parser.add_argument(
        "--homes-root",
        type=Path,
        default=Path("~/.depictio").expanduser(),
        help="folder holding the local* homes (default: ~/.depictio)",
    )
    args = parser.parse_args(argv)

    cwd = os.getcwd()
    try:
        current = _git(cwd, "rev-parse", "--show-toplevel").stdout.strip()
    except subprocess.CalledProcessError:
        print("Not inside a git repository", file=sys.stderr)
        return 1
    if not args.no_fetch:
        fetched = _git(current, "fetch", "--prune", "origin", check=False)
        if fetched.returncode != 0:
            print(f"git fetch --prune failed, statuses may be stale: {fetched.stderr.strip()}")

    worktrees = parse_porcelain(_git(current, "worktree", "list", "--porcelain").stdout)
    if not worktrees:
        return 0
    main_path = worktrees[0].path
    gone = _gone_branches(current)
    mainline = _mainline(current)
    homes = find_homes(args.homes_root.expanduser())

    decisions = []
    for wt in worktrees[1:]:
        row = Row(
            worktree=wt,
            status=_status(current, wt, gone, mainline),
            dirty=_dirty(wt.path),
            size_bytes=_size(wt.path),
            homes=linked_homes(wt.path, homes),
        )
        decisions.append(
            decide(
                row,
                main_path=main_path,
                current_path=current,
                force=args.force,
                include_unmerged=args.include_unmerged,
            )
        )
    if not decisions:
        print("No worktree besides the main one")
        return 0
    _print_table(decisions, args.yes)
    chosen = [d for d in decisions if d.remove]
    if not args.yes:
        if chosen:
            total = _human(sum(d.row.size_bytes for d in chosen))
            print(f"\n{len(chosen)} worktrees, {total}. Run again with --yes to remove them")
        return 0

    failed = 0
    for d in chosen:
        wt = d.row.worktree
        cmd = ["worktree", "remove", *(["--force"] if args.force else []), wt.path]
        removed = _git(main_path, *cmd, check=False)
        if removed.returncode != 0:
            print(f"! {wt.path}: {removed.stderr.strip()}")
            failed += 1
            continue
        for home in d.row.homes:
            # Re-checked now: a home may have started since the table was drawn.
            fresh = {h.path: h for h in find_homes(Path(home.path).parent)}.get(home.path)
            if fresh is None or fresh.running is not False:
                print(f"! kept {home.path}: running or unreadable")
                continue
            shutil.rmtree(home.path)
            print(f"removed home {home.path}")
        if d.delete_branch and wt.branch:
            deleted = _git(main_path, "branch", "-D", wt.branch, check=False)
            if deleted.returncode != 0:
                print(f"! branch {wt.branch}: {deleted.stderr.strip()}")
        print(f"removed {wt.path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
