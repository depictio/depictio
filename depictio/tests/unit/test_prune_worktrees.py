"""Unit tests for the pure parts of scripts/prune_worktrees.py (#1502)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "prune_worktrees.py"

PORCELAIN = """\
worktree /repo
HEAD 1111111111111111111111111111111111111111
branch refs/heads/main

worktree /repo/.claude/worktrees/feat-a
HEAD 2222222222222222222222222222222222222222
branch refs/heads/feat/a

worktree /repo/.claude/worktrees/det
HEAD 3333333333333333333333333333333333333333
detached

worktree /repo/.claude/worktrees/locked
HEAD 4444444444444444444444444444444444444444
branch refs/heads/wip
locked agent is running

worktree /gone/path
HEAD 5555555555555555555555555555555555555555
branch refs/heads/old
prunable gitdir file points to non-existent location
"""


@pytest.fixture(scope="module")
def pw() -> ModuleType:
    spec = importlib.util.spec_from_file_location("prune_worktrees_under_test", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_parse_porcelain(pw):
    wts = pw.parse_porcelain(PORCELAIN)
    assert [w.path for w in wts] == [
        "/repo",
        "/repo/.claude/worktrees/feat-a",
        "/repo/.claude/worktrees/det",
        "/repo/.claude/worktrees/locked",
        "/gone/path",
    ]
    assert wts[0].branch == "main"
    assert wts[1].branch == "feat/a" and wts[1].head.startswith("2222")
    assert wts[2].branch is None and wts[2].detached
    assert wts[3].locked and wts[3].branch == "wip"
    assert wts[4].prunable
    assert pw.parse_porcelain("worktree /bare\nbare\n")[0].bare


@pytest.mark.parametrize(
    ("branch", "ancestor", "own", "gone", "expected"),
    [
        (None, False, False, False, "detached"),
        ("b", True, True, False, "merged"),
        ("b", True, False, False, "empty"),
        ("b", False, True, False, "unmerged"),
        ("b", False, True, True, "gone"),  # squash-merged: remote branch deleted
    ],
)
def test_classify(pw, branch, ancestor, own, gone, expected):
    assert (
        pw.classify(branch, is_ancestor=ancestor, has_own_commits=own, upstream_gone=gone)
        == expected
    )


def test_linked_homes_match_by_path_containment(pw):
    homes = [
        pw.Home("/h/local-a", "/wt/a", False),
        pw.Home("/h/local-ab", "/wt/ab", False),
        pw.Home("/h/local-sub", "/wt/a/sub", False),
        pw.Home("/h/local-none", "", False),
    ]
    assert [h.path for h in pw.linked_homes("/wt/a", homes)] == ["/h/local-a", "/h/local-sub"]
    assert [h.path for h in pw.linked_homes("/wt/a/", homes)] == ["/h/local-a", "/h/local-sub"]


def _row(pw, path="/repo/wt/x", status="merged", dirty=False, homes=(), **wt):
    return pw.Row(pw.Worktree(path=path, branch="x", **wt), status, dirty, homes=list(homes))


def _decide(pw, row, **kw):
    return pw.decide(row, main_path="/repo", current_path="/repo", **kw)


def test_decide_removes_clean_merged_and_gone_with_their_branch(pw):
    for status in ("merged", "gone"):
        d = _decide(pw, _row(pw, status=status))
        assert d.remove and d.delete_branch


def test_decide_never_touches_main_current_locked_or_bare(pw):
    assert _decide(pw, _row(pw, path="/repo")).reason == "main worktree"
    d = pw.decide(_row(pw), main_path="/repo", current_path="/repo/wt/x/sub")
    assert not d.remove and d.reason == "current worktree"
    assert _decide(pw, _row(pw, locked=True), force=True).reason == "locked"
    assert not _decide(pw, _row(pw, bare=True)).remove


def test_decide_keeps_dirty_without_force(pw):
    assert not _decide(pw, _row(pw, dirty=True)).remove
    assert _decide(pw, _row(pw, dirty=True), force=True).remove


def test_decide_unmerged_needs_opt_in_and_keeps_its_branch(pw):
    for status in ("unmerged", "empty", "detached"):
        assert not _decide(pw, _row(pw, status=status)).remove
        d = _decide(pw, _row(pw, status=status), include_unmerged=True)
        assert d.remove and not d.delete_branch


def test_decide_a_running_or_unreadable_home_keeps_the_worktree(pw):
    for running in (True, None):
        row = _row(pw, homes=[pw.Home("/h/local-x", "/repo/wt/x", running)])
        d = _decide(pw, row, force=True, include_unmerged=True)
        assert not d.remove and "home" in d.reason
    stopped = _row(pw, homes=[pw.Home("/h/local-x", "/repo/wt/x", False)])
    assert _decide(pw, stopped).remove


def test_find_homes_reads_code_path(pw, tmp_path):
    from depictio.cli.cli.local_stack import HOME_MARKER

    home = tmp_path / "local-a"
    (home / "logs").mkdir(parents=True)
    (home / HOME_MARKER).write_text("")
    (home / "state.json").write_text('{"ports": {}, "pids": {}, "code_path": "/wt/a"}')
    [found] = pw.find_homes(tmp_path)
    assert found.code_path == "/wt/a" and found.running is False
