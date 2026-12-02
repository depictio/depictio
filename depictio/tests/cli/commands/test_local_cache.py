"""`depictio local cache list / prune` (#1502, #1486): what prune keeps and deletes."""

import fcntl
import json
import os
import time

import pytest
from typer.testing import CliRunner

from depictio.cli.cli import local_cache
from depictio.cli.cli.commands import local as local_cmd
from depictio.cli.cli.local_stack import SPECS_MARKER, cache_root, shared_env_dir

DAY = 86400


def _age(path, days):
    stamp = time.time() - days * DAY
    os.utime(path, (stamp, stamp))


def _viewer(root, name, days):
    entry = root / "viewer" / name
    entry.mkdir(parents=True)
    (entry / "index.html").write_text("x" * 10)
    _age(entry, days)
    return entry


def _env(root, name, marker=True):
    env = root / "env" / name
    (env / "bin").mkdir(parents=True)
    (env / "bin" / "mongod").write_text("x" * 50)
    if marker:
        (env / SPECS_MARKER).write_text("{}")
    return env


def _no_processes():
    return []


def _plan(root, current=None, older=14 * DAY, keep=3, force=False, exes=_no_processes):
    items = local_cache.list_cache(root, current, executables=exes)
    return {c.item.name: c for c in local_cache.prune_candidates(items, older, keep, force)}


def test_viewer_keeps_the_n_most_recent_and_respects_the_age(tmp_path):
    for name, days in (("a", 1), ("b", 30), ("c", 40), ("d", 50), ("e", 60)):
        _viewer(tmp_path, name, days)
    # a, b and c are the three most recent; d and e are older than 14 days.
    assert set(_plan(tmp_path)) == {"d", "e"}
    assert set(_plan(tmp_path, keep=1)) == {"b", "c", "d", "e"}
    assert set(_plan(tmp_path, keep=0, older=45 * DAY)) == {"d", "e"}
    assert set(_plan(tmp_path, keep=0, older=100 * DAY)) == set()


def test_current_env_is_kept_and_old_one_pruned(tmp_path):
    current = _env(tmp_path, "aaaaaaaaaaaa")
    _env(tmp_path, "bbbbbbbbbbbb")
    plan = _plan(tmp_path, current=current)
    assert set(plan) == {"bbbbbbbbbbbb"}
    items = {i.name: i for i in local_cache.list_cache(tmp_path, current, _no_processes)}
    assert items["aaaaaaaaaaaa"].current and not items["bbbbbbbbbbbb"].current


def test_env_in_use_is_kept(tmp_path):
    current = _env(tmp_path, "aaaaaaaaaaaa")
    old = _env(tmp_path, "bbbbbbbbbbbb")
    exes = lambda: [str(old / "bin" / "mongod")]  # noqa: E731
    assert _plan(tmp_path, current=current, exes=exes) == {}


def test_env_of_unknown_use_needs_force(tmp_path):
    current = _env(tmp_path, "aaaaaaaaaaaa")
    _env(tmp_path, "bbbbbbbbbbbb")
    assert _plan(tmp_path, current=current, exes=lambda: None) == {}
    assert set(_plan(tmp_path, current=current, exes=lambda: None, force=True)) == {"bbbbbbbbbbbb"}


def test_locked_env_is_kept(tmp_path):
    current = _env(tmp_path, "aaaaaaaaaaaa")
    old = _env(tmp_path, "bbbbbbbbbbbb", marker=False)
    with open(old.with_name(old.name + ".lock"), "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        # flock is per open file description: a second open in this process conflicts.
        assert _plan(tmp_path, current=current) == {}
        candidate = local_cache.PruneCandidate(
            local_cache.list_cache(tmp_path, current, _no_processes)[1], "x"
        )
        with pytest.raises(local_cache.LocalStackError, match="being installed"):
            local_cache.remove(tmp_path, candidate, current, executables=_no_processes)
        assert old.is_dir()
    # Released: an env without marker is an unfinished install, a leftover.
    plan = _plan(tmp_path, current=current)
    assert plan["bbbbbbbbbbbb"].reason == "unfinished install"


def test_tmp_leftovers_removed_after_a_grace(tmp_path):
    old_tmp = tmp_path / "viewer" / ".tmp-abc-1-2"
    old_tmp.mkdir(parents=True)
    _age(old_tmp, 1)
    fresh_tmp = tmp_path / "env" / "abc.tmp-x"
    fresh_tmp.mkdir(parents=True)
    plan = _plan(tmp_path)
    assert set(plan) == {".tmp-abc-1-2"}
    local_cache.remove(tmp_path, plan[".tmp-abc-1-2"], executables=_no_processes)
    assert not old_tmp.exists() and fresh_tmp.exists()


def test_symlinks_are_not_followed(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    root = tmp_path / "cache"
    (root / "viewer").mkdir(parents=True)
    os.symlink(outside, root / "viewer" / "link")
    _age(outside, 100)
    assert local_cache.list_cache(root, None, _no_processes) == []
    fake = local_cache.PruneCandidate(
        local_cache.CacheItem("viewer", "x", str(outside), 0, 0.0), "unused"
    )
    with pytest.raises(local_cache.LocalStackError, match="not directly"):
        local_cache.remove(root, fake)
    assert (outside / "keep").exists()


def _seed_cli_cache():
    root = cache_root()
    _env(root, "0123456789ab")
    current = shared_env_dir()
    (current / "bin").mkdir(parents=True)
    (current / SPECS_MARKER).write_text("{}")
    for i in range(5):
        _viewer(root, f"v{i}", 30 + i)
    return root, current


def test_cli_dry_run_deletes_nothing_then_yes_prunes(monkeypatch):
    root, current = _seed_cli_cache()
    monkeypatch.setattr(local_cache, "live_executables", lambda: [])
    runner = CliRunner()
    result = runner.invoke(local_cmd.app, ["cache", "prune"])
    assert result.exit_code == 0, result.output
    assert (root / "env" / "0123456789ab").is_dir()
    assert len(list((root / "viewer").iterdir())) == 5

    listed = runner.invoke(local_cmd.app, ["cache", "list", "--json"])
    assert listed.exit_code == 0, listed.output
    rows = json.loads(listed.output)
    assert {r["kind"] for r in rows} == {"env", "viewer"}
    assert [r["current"] for r in rows if r["name"] == current.name] == [True]

    result = runner.invoke(local_cmd.app, ["cache", "prune", "--yes"])
    assert result.exit_code == 0, result.output
    assert not (root / "env" / "0123456789ab").exists()
    assert current.is_dir()
    assert sorted(p.name for p in (root / "viewer").iterdir()) == ["v0", "v1", "v2"]
