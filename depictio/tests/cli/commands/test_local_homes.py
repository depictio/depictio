"""`depictio local list / prune` (#1502): discovery, ages, and what prune keeps."""

import json
import os
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from depictio.cli.cli import local_homes
from depictio.cli.cli.commands import local as local_cmd
from depictio.cli.cli.local_stack import (
    HOME_MARKER,
    SPECS_MARKER,
    Paths,
    State,
    StateUnreadable,
    code_root,
)

DAY = 86400


def _home(root, name, *, api=8058, age_days=0.0, pids=None):
    home = root / name
    (home / "logs").mkdir(parents=True)
    (home / HOME_MARKER).write_text("")
    (home / "ports.json").write_text(json.dumps({"api": api}))
    (home / "logs" / "api.log").write_text("x" * 100)
    if pids is not None:
        (home / "state.json").write_text(json.dumps({"ports": {"api": api}, "pids": pids}))
    stamp = time.time() - age_days * DAY
    for p in (home, home / "logs", home / "ports.json", home / "state.json"):
        if p.exists():
            os.utime(p, (stamp, stamp))
    return home


def test_parse_age():
    assert local_homes.parse_age("14d") == 14 * DAY
    assert local_homes.parse_age("12H") == 12 * 3600
    for bad in ("", "14", "d", "2w", "-1d"):
        with pytest.raises(ValueError):
            local_homes.parse_age(bad)


def test_discovery_only_takes_local_homes(tmp_path):
    _home(tmp_path, "local")
    _home(tmp_path, "local-a", api=8060)
    (tmp_path / "local-empty").mkdir()
    (tmp_path / "other").mkdir()
    (tmp_path / "local-file").write_text("")
    homes = local_homes.list_homes(tmp_path)
    assert [h.path for h in homes] == [str(tmp_path / "local"), str(tmp_path / "local-a")]
    assert homes[1].api_port == 8060
    assert homes[1].running is False
    assert homes[1].size_bytes >= 100


def test_prune_skips_running_new_and_unreadable(tmp_path):
    old = _home(tmp_path, "local-old", age_days=30)
    _home(tmp_path, "local-new", age_days=1)
    _home(tmp_path, "local-running", age_days=30, pids={"api": os.getpid()})
    broken = _home(tmp_path, "local-broken", age_days=30)
    (broken / "state.json").write_text("not json")
    os.utime(broken / "state.json", (time.time() - 30 * DAY,) * 2)
    candidates = local_homes.prune_candidates(tmp_path, 14 * DAY)
    assert [h.path for h in candidates] == [str(old)]


def test_remove_refuses_outside_root(tmp_path):
    outside = _home(tmp_path / "elsewhere", "local-x", age_days=30)
    info = local_homes.describe_home(outside)
    with pytest.raises(local_homes.LocalStackError):
        local_homes.remove_home(tmp_path / "root", info)
    assert outside.exists()


def test_prune_command_dry_run_then_yes(tmp_path):
    runner = CliRunner()
    old = _home(tmp_path, "local-old", age_days=30)
    new = _home(tmp_path, "local-new", age_days=1)
    args = ["prune", "--older-than", "14d", "--root", str(tmp_path)]
    result = runner.invoke(local_cmd.app, args)
    assert result.exit_code == 0, result.output
    assert "Would delete" in result.output
    assert old.exists() and new.exists()
    result = runner.invoke(local_cmd.app, [*args, "--yes"])
    assert result.exit_code == 0, result.output
    assert not old.exists() and new.exists()


def test_list_command_json(tmp_path):
    _home(tmp_path, "local-a", api=8061)
    result = CliRunner().invoke(local_cmd.app, ["list", "--root", str(tmp_path), "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.output)
    assert rows[0]["api_port"] == 8061 and rows[0]["running"] is False


def test_prune_rejects_bad_age(tmp_path):
    args = ["prune", "--older-than", "2w", "--root", str(tmp_path)]
    result = CliRunner().invoke(local_cmd.app, args)
    assert result.exit_code == 1


def _legacy_env(home):
    env = home / "env"
    (env / "bin").mkdir(parents=True)
    (env / "bin" / "mongod").write_text("x" * 1000)
    (env / SPECS_MARKER).write_text("{}")
    return env


def test_prune_legacy_env_removes_only_stopped_homes_envs(tmp_path):
    stopped = _home(tmp_path, "local-stopped", age_days=1)
    running = _home(tmp_path, "local-running", pids={"api": os.getpid()})
    plain = _home(tmp_path, "local-plain")
    (plain / "env").mkdir()  # no marker: not a services env, left alone
    envs = [_legacy_env(stopped), _legacy_env(running)]
    args = ["prune", "--legacy-env", "--root", str(tmp_path)]

    result = CliRunner().invoke(local_cmd.app, args)
    assert result.exit_code == 0, result.output
    assert "Would delete" in result.output and all(e.exists() for e in envs)

    result = CliRunner().invoke(local_cmd.app, [*args, "--yes"])
    assert result.exit_code == 0, result.output
    assert not envs[0].exists() and envs[1].exists() and (plain / "env").exists()
    assert stopped.exists() and (stopped / "logs").exists()


def test_remove_legacy_env_refuses_outside_root(tmp_path):
    env = _legacy_env(_home(tmp_path / "elsewhere", "local-x"))
    with pytest.raises(local_homes.LocalStackError):
        local_homes.remove_legacy_env(tmp_path / "root", env)
    assert env.exists()


def _state(home, **extra):
    (home / "state.json").write_text(json.dumps({"ports": {"api": 8058}, "pids": {}, **extra}))


def test_home_records_its_code(tmp_path):
    home = _home(tmp_path, "local-a")
    _state(home, code_path="/src/worktree-x")
    assert local_homes.describe_home(home).code_path == "/src/worktree-x"
    result = CliRunner().invoke(local_cmd.app, ["list", "--root", str(tmp_path), "--json"])
    assert json.loads(result.output)[0]["code_path"] == "/src/worktree-x"
    result = CliRunner().invoke(local_cmd.app, ["list", "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "Code" in result.output


def test_old_state_without_code_path_loads(tmp_path):
    home = _home(tmp_path, "local-old")
    _state(home)
    state = State.load(Paths(home))
    assert state is not None and state.code_path == ""
    assert local_homes.describe_home(home).code_path == ""


def test_code_path_must_be_text(tmp_path):
    home = _home(tmp_path, "local-bad")
    _state(home, code_path=5)
    with pytest.raises(StateUnreadable):
        State.load(Paths(home))
    assert local_homes.describe_home(home).code_path == ""


def test_code_root_is_the_package_parent():
    root = code_root()
    assert root and (Path(root) / "depictio").is_dir()
