"""`depictio local up --code <checkout>` and `--reload` (#1502), every process faked."""

import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from depictio.cli.cli import local_homes, local_reload, local_stack
from depictio.cli.cli.commands import local as local_cmd
from depictio.cli.cli.local_stack import PROCESS_ORDER, RELOAD, Paths, State
from depictio.tests.cli.commands.test_local_commands import _invoke, stack  # noqa: F401

SECRETS = {"s3_password": "x", "admin_password": "y"}


def _checkout(root: Path, version: str = "") -> Path:
    (root / "depictio" / "api").mkdir(parents=True)
    (root / "depictio" / "__init__.py").write_text("")
    if version:
        (root / "pyproject.toml").write_text(
            f'[project]\nname = "depictio"\nversion = "{version}"\n'
        )
    return root


@pytest.fixture
def checkout(tmp_path):
    return _checkout(tmp_path / "worktree")


# --- --code -------------------------------------------------------------------


def test_code_puts_the_checkout_first_on_the_services_pythonpath(stack, checkout, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PYTHONPATH", "/elsewhere")

    result, out = _invoke("up", "--code", str(checkout), "--no-open")

    assert result.exit_code == 0, out
    env = stack.start_services.call_args.args[3]
    assert env["PYTHONPATH"] == os.pathsep.join([str(checkout.resolve()), "/elsewhere"])
    state = State.load(stack.paths)
    assert state.code_path == str(checkout.resolve())
    assert state.reload is False
    # The viewer is resolved from that checkout, not from the running package.
    stack.viewer_workspace.assert_called_with(checkout.resolve())


def test_without_code_the_pythonpath_is_left_alone(stack, monkeypatch):  # noqa: F811
    monkeypatch.delenv("PYTHONPATH", raising=False)

    result, out = _invoke("up", "--no-open")

    assert result.exit_code == 0, out
    assert "PYTHONPATH" not in stack.start_services.call_args.args[3]
    assert State.load(stack.paths).code_path == local_stack.code_root()


@pytest.mark.parametrize("layout", ["missing", "no-package", "no-api"])
def test_code_that_is_no_depictio_checkout_is_refused(stack, tmp_path, layout):  # noqa: F811
    target = tmp_path / "not-a-checkout"
    if layout != "missing":
        (target / "depictio").mkdir(parents=True)
    if layout == "no-api":
        (target / "depictio" / "__init__.py").write_text("")

    result, out = _invoke("up", "--code", str(target), "--no-open")

    assert result.exit_code == 2, out
    assert "--code" in out
    stack.start_services.assert_not_called()


def test_code_of_another_release_is_only_a_warning(stack, tmp_path, monkeypatch):  # noqa: F811
    code = _checkout(tmp_path / "old", version="0.0.1")
    monkeypatch.setattr("importlib.metadata.version", lambda name: "9.9.9")

    result, out = _invoke("up", "--code", str(code), "--no-open")

    assert result.exit_code == 0, out
    assert "is depictio 0.0.1, but the dependencies come from the installed depictio 9.9.9" in out


def test_code_is_refused_when_the_running_server_runs_other_code(stack, checkout):  # noqa: F811
    stack.running_status.return_value = dict.fromkeys(PROCESS_ORDER, True)
    stack.paths.ensure_dirs()
    State(ports={"api": 18058}, home="x", code_path="/srv/other").save(stack.paths)

    result, out = _invoke("up", "--code", str(checkout), "--no-open")

    assert result.exit_code == 1, out
    assert "already runs /srv/other" in out
    assert "depictio local down first" in out


def test_code_matching_the_running_server_reuses_it(stack, checkout):  # noqa: F811
    stack.running_status.return_value = dict.fromkeys(PROCESS_ORDER, True)
    stack.paths.ensure_dirs()
    State(ports={"api": 18058}, home="x", code_path=str(checkout.resolve())).save(stack.paths)

    result, out = _invoke("up", "--code", str(checkout), "--no-open")

    assert result.exit_code == 0, out
    assert "already running" in out
    stack.start_services.assert_not_called()


def test_server_env_with_code_keeps_an_inherited_pythonpath_after_it(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", f"/a{os.pathsep}/code")
    paths = Paths(tmp_path)
    env = local_stack.server_env(
        paths,
        dict.fromkeys(("api", "mongo", "redis", "s3"), 1),
        SECRETS,
        "none",
        False,
        code="/code",
    )

    assert env["PYTHONPATH"] == os.pathsep.join(["/code", "/a"])


# --- --reload -----------------------------------------------------------------


def test_reload_without_watchfiles_is_refused(stack, checkout, monkeypatch):  # noqa: F811
    monkeypatch.setattr(local_reload, "watchfiles_available", lambda: False)

    result, out = _invoke("up", "--code", str(checkout), "--reload", "--no-open")

    assert result.exit_code == 1, out
    assert "--reload needs watchfiles" in out
    assert "depictio[local]" in out
    stack.start_services.assert_not_called()


def test_reload_without_a_checkout_to_watch_is_refused(stack, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(local_reload, "watchfiles_available", lambda: True)
    # A wheel: depictio sits in site-packages, with no pyproject.toml next to it.
    monkeypatch.setattr(local_cmd, "code_root", lambda: str(tmp_path / "site-packages"))

    result, out = _invoke("up", "--reload", "--no-open")

    assert result.exit_code == 1, out
    assert "pass the checkout with --code" in out
    stack.start_services.assert_not_called()


def test_reload_spawns_a_tracked_watcher_after_the_api_answers(stack, checkout, monkeypatch):  # noqa: F811
    monkeypatch.setattr(local_reload, "watchfiles_available", lambda: True)
    spawned = []

    def spawn(paths, name, cmd, env=None):
        spawned.append((name, cmd, env))
        return MagicMock(pid=4242)

    monkeypatch.setattr(local_stack, "spawn", spawn)

    result, out = _invoke("up", "--code", str(checkout), "--reload", "--no-open")

    assert result.exit_code == 0, out
    assert [name for name, *_ in spawned] == [RELOAD]
    name, cmd, env = spawned[0]
    assert cmd[1:] == ["-m", local_stack.RELOAD_MODULE, str(stack.paths.home)]
    # The watcher runs the installed CLI; only the services import the checkout.
    assert str(checkout.resolve()) not in env.get("PYTHONPATH", "")
    state = State.load(stack.paths)
    assert state.reload is True
    assert state.pids[RELOAD] == 4242
    stack.wait_for_api.assert_called_once()


def test_stop_all_stops_the_watcher_first(tmp_path, monkeypatch):
    paths = Paths(tmp_path)
    paths.ensure_dirs()
    pids = {name: 100 + i for i, name in enumerate([*PROCESS_ORDER, RELOAD])}
    State(pids=pids, reload=True).save(paths)
    monkeypatch.setattr(local_stack, "live_pids", lambda state: dict(state.pids))
    stopped = []
    monkeypatch.setattr(local_stack, "terminate_group", lambda pid, *a, **k: stopped.append(pid))

    names = local_stack.stop_all(paths, log=lambda _: None)

    assert names == [RELOAD, *reversed(PROCESS_ORDER)]
    assert stopped[0] == pids[RELOAD]


def test_running_status_lists_the_watcher_only_with_reload(tmp_path, monkeypatch):
    paths = Paths(tmp_path)
    monkeypatch.setattr(local_stack, "live_pids", lambda state: {})

    assert RELOAD not in local_stack.running_status(paths, State())
    assert local_stack.running_status(paths, State(reload=True))[RELOAD] is False


def test_the_watcher_process_is_recognised_without_state():
    cmd = ["/venv/bin/python", "-m", local_stack.RELOAD_MODULE, "/home/me/.depictio/local"]
    assert local_stack._service_name(cmd) == RELOAD


def test_restart_respawns_only_the_api_and_the_worker_with_the_code(tmp_path, monkeypatch):
    paths = Paths(tmp_path)
    paths.ensure_dirs()
    local_stack.load_secrets(paths)
    ports = {"api": 1, "mongo": 2, "redis": 3, "s3": 4}
    pids = {name: 100 + i for i, name in enumerate([*PROCESS_ORDER, RELOAD])}
    State(ports=ports, pids=dict(pids), code_path="/wt", reload=True, examples="none").save(paths)
    monkeypatch.setattr(local_stack, "live_pids", lambda state: dict(state.pids))
    monkeypatch.setattr(local_stack, "process_start_time", lambda pid: 1.0)
    stopped, spawned = [], []
    monkeypatch.setattr(local_stack, "terminate_group", lambda pid, *a, **k: stopped.append(pid))

    def spawn(paths, name, cmd, env=None):
        spawned.append((name, env))
        return MagicMock(pid=900 + len(spawned))

    monkeypatch.setattr(local_stack, "spawn", spawn)

    state = local_stack.restart_app_processes(paths, log=lambda _: None)

    assert sorted(stopped) == [pids["api"], pids["worker"]]
    assert [name for name, _ in spawned] == ["api", "worker"]
    assert all(env["PYTHONPATH"].split(os.pathsep)[0] == "/wt" for _, env in spawned)
    saved = State.load(paths).pids
    assert saved["api"] == 901 and saved["worker"] == 902
    assert saved["mongo"] == pids["mongo"] and saved[RELOAD] == pids[RELOAD]
    assert state is not None


def test_restart_with_nothing_recorded_does_nothing(tmp_path):
    assert local_stack.restart_app_processes(Paths(tmp_path), log=lambda _: None) is None


# --- the watcher's filter -------------------------------------------------------


@pytest.mark.parametrize(
    ("rel", "relevant"),
    [
        ("depictio/api/main.py", True),
        ("depictio/__init__.py", True),
        ("depictio/cli/cli/commands/local.py", True),
        ("depictio/api/main.pyc", False),
        ("depictio/api/notes.md", False),
        ("depictio/tests/cli/test_x.py", False),
        ("depictio/viewer/scripts/x.py", False),
        ("depictio/viewer/node_modules/pkg/x.py", False),
        ("depictio/cli/.venv/lib/site.py", False),
        ("depictio/api/__pycache__/main.cpython-312.py", False),
        ("depictio/projects/iris/rebuild_demo.py", False),
        ("depictio/docs/conf.py", False),
        ("depictio/x.egg-info/y.py", False),
        ("scripts/bump.py", False),
    ],
)
def test_the_watcher_restarts_only_for_server_code(tmp_path, rel, relevant):
    assert local_reload.reload_relevant(str(tmp_path / rel), tmp_path) is relevant


def test_the_watcher_lists_no_ignored_folder(tmp_path):
    for rel in (
        "depictio/api/v1",
        "depictio/tests/cli",
        "depictio/viewer/node_modules/x",
        "depictio/cli/.venv/lib",
        "depictio/api/__pycache__",
        "depictio/projects/iris",
    ):
        (tmp_path / rel).mkdir(parents=True)

    roots = {p.relative_to(tmp_path).as_posix() for p in local_reload.watch_roots(tmp_path)}

    assert roots == {"depictio", "depictio/api", "depictio/api/v1", "depictio/cli"}


def test_the_watcher_without_a_recorded_server_exits(tmp_path, monkeypatch):
    monkeypatch.setattr(local_reload, "watchfiles_available", lambda: True)
    assert local_reload.main([str(tmp_path)]) == 1


def test_importing_the_cli_does_not_import_watchfiles():
    import subprocess
    import sys

    code = (
        "import sys, depictio.cli.cli.local_reload, depictio.cli.cli.commands.local; "
        "assert 'watchfiles' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


# --- state files ----------------------------------------------------------------


def test_a_state_file_without_reload_still_loads(tmp_path):
    paths = Paths(tmp_path)
    paths.state.write_text(json.dumps({"ports": {"api": 8058}, "pids": {}, "code_path": "/c"}))

    state = State.load(paths)

    assert state.reload is False
    assert state.code_path == "/c"


def test_a_state_file_with_a_bad_reload_is_unreadable(tmp_path):
    paths = Paths(tmp_path)
    paths.state.write_text(json.dumps({"reload": "yes"}))

    with pytest.raises(local_stack.StateUnreadable):
        State.load(paths)


def test_local_list_shows_a_home_running_with_reload(tmp_path):
    home = tmp_path / "local"
    paths = Paths(home)
    paths.ensure_dirs()
    local_stack.claim_home(paths)
    State(code_path="/wt", reload=True).save(paths)

    (info,) = local_homes.list_homes(tmp_path)

    assert info.reload is True
    assert json.loads(local_homes.as_json([info]))[0]["reload"] is True
