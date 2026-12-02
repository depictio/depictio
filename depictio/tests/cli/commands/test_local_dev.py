"""`depictio local dev [WORKTREE]` (#1502): home per branch, reference clone, then `up`."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from depictio.cli.cli.commands import local as local_cmd
from depictio.cli.cli.commands import local_dev
from depictio.cli.cli.local_stack import HOME_MARKER, PROCESS_ORDER, State
from depictio.tests.cli.commands.test_local_commands import _invoke, stack  # noqa: F401


def _checkout(root: Path, branch: str | None = None) -> Path:
    (root / "depictio" / "api").mkdir(parents=True)
    (root / "depictio" / "__init__.py").write_text("")
    if branch is not None:
        git = ["git", "-C", str(root)]
        subprocess.run([*git, "init", "-q", "-b", branch], check=True)
        subprocess.run(
            [*git, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q"]
            + ["--allow-empty", "-m", "x"],
            check=True,
        )
    return root


def _ref_home(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / HOME_MARKER).write_text("")
    return path


class _Calls:
    """The fakes of `up` and clone_home, and what they were called with."""

    def __init__(self):
        self.up: list[dict] = []
        self.clone: list[tuple[Path, Path]] = []


@pytest.fixture
def fakes(tmp_path, monkeypatch):
    calls = _Calls()

    def fake_up(**kwargs):
        calls.up.append({**kwargs, "home": os.environ.get("DEPICTIO_LOCAL_HOME")})

    def fake_clone(source, target, log=print):
        calls.clone.append((Path(source), Path(target)))
        Path(target).mkdir(parents=True, exist_ok=True)
        (Path(target) / HOME_MARKER).write_text("")
        return type("R", (), {"copy_on_write": False, "source": source, "target": target})()

    monkeypatch.setattr(local_cmd, "up", fake_up)
    monkeypatch.setattr(local_dev.local_clone, "clone_home", fake_clone)
    monkeypatch.setattr(local_dev, "_running_services", lambda home: [])
    monkeypatch.setattr(local_dev, "_reload_available", lambda: True)
    monkeypatch.delenv(local_dev.REFERENCE_ENV, raising=False)
    monkeypatch.delenv("DEPICTIO_LOCAL_HOME", raising=False)
    return calls


@pytest.fixture
def root(tmp_path):
    return tmp_path / "homes"


def _dev(root, *args):
    return _invoke("dev", *args, "--root", str(root), "--no-open")


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("feat/1502-Local_Dev", "feat-1502-local-dev"),
        ("--weird//Branch--", "weird-branch"),
        ("x" * 60, "x" * 40),
        ("a" * 39 + "/b", "a" * 39),
        ("ÉTÉ", "t"),
    ],
)
def test_slugify(name, slug):
    assert local_dev.slugify(name) == slug


def test_home_is_named_after_the_branch(fakes, root, tmp_path):
    code = _checkout(tmp_path / "wt", branch="feat/1502-Local-Dev")

    result, out = _dev(root, str(code))

    assert result.exit_code == 0, out
    home = root / "local-feat-1502-local-dev"
    assert fakes.up[0]["home"] == str(home)
    assert fakes.up[0]["code"] == code.resolve()
    assert fakes.up[0]["reload"] is True
    assert fakes.up[0]["open_browser"] is False
    assert f"DEPICTIO_LOCAL_HOME={home} depictio local down" in out
    # The variable is not left behind for the rest of the process.
    assert "DEPICTIO_LOCAL_HOME" not in os.environ


def test_without_git_the_folder_name_is_used(fakes, root, tmp_path, monkeypatch):
    monkeypatch.setattr(local_dev, "_git", lambda wt, *a: "")
    code = _checkout(tmp_path / "My Worktree")

    result, out = _dev(root, str(code))

    assert result.exit_code == 0, out
    assert fakes.up[0]["home"] == str(root / "local-my-worktree")


def test_home_option_overrides_the_name(fakes, root, tmp_path):
    code = _checkout(tmp_path / "wt")
    home = tmp_path / "elsewhere"

    result, out = _dev(root, str(code), "--home", str(home), "--port", "18100")

    assert result.exit_code == 0, out
    assert fakes.up[0]["home"] == str(home)
    assert fakes.up[0]["port"] == 18100


def test_not_a_checkout_is_a_usage_error(fakes, root, tmp_path):
    (tmp_path / "nope").mkdir()

    result, out = _dev(root, str(tmp_path / "nope"))

    assert result.exit_code == 2, out
    assert not fakes.up


def test_clones_from_the_from_option(fakes, root, tmp_path, monkeypatch):
    code = _checkout(tmp_path / "wt")
    ref = _ref_home(tmp_path / "my-ref")
    _ref_home(root / "local-ref")  # --from wins over it
    monkeypatch.setenv(local_dev.REFERENCE_ENV, str(_ref_home(tmp_path / "env-ref")))

    result, out = _dev(root, str(code), "--from", str(ref))

    assert result.exit_code == 0, out
    assert fakes.clone == [(ref.resolve(), root / "local-wt")]
    assert fakes.up


def test_clones_from_the_environment(fakes, root, tmp_path, monkeypatch):
    code = _checkout(tmp_path / "wt")
    ref = _ref_home(tmp_path / "env-ref")
    _ref_home(root / "local-ref")
    monkeypatch.setenv(local_dev.REFERENCE_ENV, str(ref))

    result, out = _dev(root, str(code))

    assert result.exit_code == 0, out
    assert fakes.clone == [(ref.resolve(), root / "local-wt")]


def test_clones_from_local_ref(fakes, root, tmp_path):
    code = _checkout(tmp_path / "wt")
    ref = _ref_home(root / "local-ref")

    result, out = _dev(root, str(code))

    assert result.exit_code == 0, out
    assert fakes.clone == [(ref, root / "local-wt")]


def test_a_named_reference_that_is_no_home_is_refused(fakes, root, tmp_path):
    code = _checkout(tmp_path / "wt")
    (tmp_path / "plain").mkdir()

    result, out = _dev(root, str(code), "--from", str(tmp_path / "plain"))

    assert result.exit_code == 1, out
    assert "is not a Depictio local home" in out
    assert not fakes.up


def test_starts_fresh_without_a_reference(fakes, root, tmp_path):
    code = _checkout(tmp_path / "wt")

    result, out = _dev(root, str(code))

    assert result.exit_code == 0, out
    assert fakes.clone == []
    assert "No reference home" in out
    assert "depictio local clone" in out
    assert fakes.up


def test_an_existing_home_is_not_cloned_again(fakes, root, tmp_path):
    code = _checkout(tmp_path / "wt")
    _ref_home(root / "local-ref")
    _ref_home(root / "local-wt")

    result, out = _dev(root, str(code))

    assert result.exit_code == 0, out
    assert fakes.clone == []
    assert "No reference home" not in out


def test_a_running_reference_is_refused(fakes, root, tmp_path, monkeypatch):
    code = _checkout(tmp_path / "wt")
    ref = _ref_home(root / "local-ref")
    monkeypatch.setattr(local_dev, "_running_services", lambda home: ["api", "mongo"])

    result, out = _dev(root, str(code))

    assert result.exit_code == 1, out
    assert "is running (api, mongo)" in out
    assert f"DEPICTIO_LOCAL_HOME={ref} depictio local down" in out
    assert "--fresh" in out
    assert not fakes.clone and not fakes.up


def test_fresh_skips_a_running_reference(fakes, root, tmp_path, monkeypatch):
    code = _checkout(tmp_path / "wt")
    _ref_home(root / "local-ref")
    monkeypatch.setattr(local_dev, "_running_services", lambda home: ["api"])

    result, out = _dev(root, str(code), "--fresh")

    assert result.exit_code == 0, out
    assert fakes.clone == []
    assert fakes.up


def test_without_watchfiles_it_starts_without_reload(fakes, root, tmp_path, monkeypatch):
    monkeypatch.setattr(local_dev, "_reload_available", lambda: False)
    code = _checkout(tmp_path / "wt")

    result, out = _dev(root, str(code))

    assert result.exit_code == 0, out
    assert "watchfiles is missing" in out
    assert fakes.up[0]["reload"] is False


def test_no_reload(fakes, root, tmp_path, monkeypatch):
    monkeypatch.setattr(local_dev, "_reload_available", lambda: False)
    code = _checkout(tmp_path / "wt")

    result, out = _dev(root, str(code), "--no-reload")

    assert result.exit_code == 0, out
    assert "watchfiles" not in out
    assert fakes.up[0]["reload"] is False


# --- through the real `up`, services faked ---------------------------------------


def test_already_running_with_the_same_code_prints_its_url(stack, tmp_path):  # noqa: F811
    code = _checkout(tmp_path / "wt")
    stack.running_status.return_value = dict.fromkeys(PROCESS_ORDER, True)
    stack.paths.ensure_dirs()
    (stack.paths.home / HOME_MARKER).write_text("")
    State(ports={"api": 18058}, home="x", code_path=str(code.resolve())).save(stack.paths)

    result, out = _invoke(
        "dev",
        str(code),
        "--home",
        str(stack.paths.home),
        "--no-reload",
        "--no-open",
        "--root",
        str(tmp_path / "homes"),
    )

    assert result.exit_code == 0, out
    assert "already running" in out
    assert "http://127.0.0.1:18058/dashboards" in out
    stack.start_services.assert_not_called()


def test_already_running_other_code_is_refused(stack, tmp_path):  # noqa: F811
    code = _checkout(tmp_path / "wt")
    stack.running_status.return_value = dict.fromkeys(PROCESS_ORDER, True)
    stack.paths.ensure_dirs()
    (stack.paths.home / HOME_MARKER).write_text("")
    State(ports={"api": 18058}, home="x", code_path="/srv/other").save(stack.paths)

    result, out = _invoke(
        "dev",
        str(code),
        "--home",
        str(stack.paths.home),
        "--no-reload",
        "--no-open",
        "--root",
        str(tmp_path / "homes"),
    )

    assert result.exit_code == 1, out
    assert "already runs /srv/other" in out
    assert "depictio local down" in out
    stack.start_services.assert_not_called()


def test_state_file_layout_is_what_list_reads(stack, tmp_path):  # noqa: F811
    """A fresh start through `dev` records the worktree as the home's code."""
    code = _checkout(tmp_path / "wt")

    result, out = _invoke(
        "dev",
        str(code),
        "--home",
        str(stack.paths.home),
        "--no-reload",
        "--no-open",
        "--root",
        str(tmp_path / "homes"),
    )

    assert result.exit_code == 0, out
    state = json.loads(stack.paths.state.read_text())
    assert state["code_path"] == str(code.resolve())
