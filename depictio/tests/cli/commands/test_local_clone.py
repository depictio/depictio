"""`depictio local clone` (#1502): fork an ingested home, without its runtime files."""

import fcntl
import json

import pytest
from typer.testing import CliRunner

from depictio.cli.cli import local_clone
from depictio.cli.cli.commands import local as local_cmd
from depictio.cli.cli.local_stack import HOME_MARKER, UP_LOCK, LocalStackError


@pytest.fixture(autouse=True)
def nothing_running(monkeypatch):
    # psutil would scan the machine's real processes.
    monkeypatch.setattr(local_clone, "find_server_processes", lambda _paths: {})


def _home(tmp_path):
    home = tmp_path / "local-src"
    files = {
        HOME_MARKER: "",
        "mongo/WiredTiger": "wt",
        "mongo/mongod.lock": "4242",
        "s3/vol/1.dat": "volume",
        "keys/private_key.pem": "key",
        "cli/admin_config.yaml": "api_base_url: http://127.0.0.1:8058\n",
        "secrets.json": json.dumps({"admin_password": "x", "s3_password": "y"}),
        "ports.json": json.dumps({"api": 8058}),
        "state.json": json.dumps({"ports": {"api": 8058}, "pids": {}}),
        "logs/api.log": "log",
        "env/bin/mongod": "binary",
        "cache/s3_files/f": "cached",
        "screenshots/a.png": "png",
        "multiqc_prerender/dc/x.json.gz": "fig",
        UP_LOCK: "",
    }
    for rel, text in files.items():
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text(text)
    (home / "s3" / "mini.options").write_text(f"dir={home}/s3\nip=127.0.0.1\ns3.port=9000\n")
    return home


def test_clone_keeps_data_and_drops_runtime_files(tmp_path):
    src = _home(tmp_path)
    dst = tmp_path / "local-copy"
    result = local_clone.clone_home(src, dst, log=lambda _m: None)

    assert result.target == dst.resolve()
    for rel, text in {
        "mongo/WiredTiger": "wt",
        "s3/vol/1.dat": "volume",
        "keys/private_key.pem": "key",
        "screenshots/a.png": "png",
        "multiqc_prerender/dc/x.json.gz": "fig",
    }.items():
        assert (dst / rel).read_text() == text
    assert (dst / "cli" / "admin_config.yaml").is_file()
    assert (dst / "secrets.json").is_file()
    assert (dst / HOME_MARKER).is_file()
    for gone in ("state.json", "ports.json", "env", UP_LOCK, "mongo/mongod.lock"):
        assert not (dst / gone).exists(), gone
    assert (dst / "logs").is_dir() and not any((dst / "logs").iterdir())
    assert (dst / "cache").is_dir() and not any((dst / "cache").iterdir())
    for private in ("keys", "cli"):
        assert (dst / private).stat().st_mode & 0o777 == 0o700
    # The source is untouched.
    assert (src / "state.json").is_file() and (src / "mongo" / "mongod.lock").is_file()


def test_clone_points_saved_seaweedfs_flags_at_the_copy(tmp_path):
    src = _home(tmp_path)
    dst = tmp_path / "local-copy"
    local_clone.clone_home(src, dst, log=lambda _m: None)
    options = (dst / "s3" / "mini.options").read_text().splitlines()
    assert f"dir={dst.resolve()}/s3" in options
    assert "s3.port=9000" in options


def test_clone_falls_back_to_a_plain_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(local_clone, "_cow_copy", lambda _s, _d: False)
    logged = []
    src = _home(tmp_path)
    dst = tmp_path / "local-copy"
    result = local_clone.clone_home(src, dst, log=logged.append)
    assert result.copy_on_write is False
    assert (dst / "mongo" / "WiredTiger").read_text() == "wt"
    assert any("copy-on-write" in m for m in logged)


def test_clone_reports_copy_on_write_when_cp_clones(tmp_path, monkeypatch):
    def fake_cow(src, dst):
        local_clone._plain_copy(src, dst)
        return True

    monkeypatch.setattr(local_clone, "_cow_copy", fake_cow)
    result = local_clone.clone_home(_home(tmp_path), tmp_path / "c", log=lambda _m: None)
    assert result.copy_on_write is True


def test_clone_refuses_a_running_source(tmp_path, monkeypatch):
    monkeypatch.setattr(local_clone, "live_pids", lambda _state: {"mongo": 1})
    dst = tmp_path / "local-copy"
    with pytest.raises(LocalStackError, match="running"):
        local_clone.clone_home(_home(tmp_path), dst, log=lambda _m: None)
    assert not dst.exists()


def test_clone_refuses_an_unreadable_state(tmp_path):
    src = _home(tmp_path)
    (src / "state.json").write_text("not json")
    dst = tmp_path / "local-copy"
    with pytest.raises(LocalStackError, match="unreadable"):
        local_clone.clone_home(src, dst, log=lambda _m: None)
    assert not dst.exists()


def test_clone_refuses_a_locked_source(tmp_path):
    src = _home(tmp_path)
    dst = tmp_path / "local-copy"
    with open(src / UP_LOCK, "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(LocalStackError, match="is using"):
            local_clone.clone_home(src, dst, log=lambda _m: None)
    assert not dst.exists()


def test_clone_refuses_a_non_empty_target(tmp_path):
    dst = tmp_path / "local-copy"
    dst.mkdir()
    (dst / "keep.txt").write_text("mine")
    with pytest.raises(LocalStackError, match="not empty"):
        local_clone.clone_home(_home(tmp_path), dst, log=lambda _m: None)
    assert [p.name for p in dst.iterdir()] == ["keep.txt"]


def test_clone_into_an_existing_empty_folder(tmp_path):
    dst = tmp_path / "local-copy"
    dst.mkdir()
    local_clone.clone_home(_home(tmp_path), dst, log=lambda _m: None)
    assert (dst / "mongo" / "WiredTiger").is_file()


def test_clone_refuses_a_folder_that_is_not_a_home(tmp_path):
    src = tmp_path / "random"
    (src / "stuff").mkdir(parents=True)
    with pytest.raises(LocalStackError, match="not a Depictio local home"):
        local_clone.clone_home(src, tmp_path / "c", log=lambda _m: None)


def test_clone_refuses_a_target_inside_the_source(tmp_path):
    src = _home(tmp_path)
    with pytest.raises(LocalStackError, match="overlaps"):
        local_clone.clone_home(src, src / "inner", log=lambda _m: None)


def test_clone_command_prints_the_next_step(tmp_path):
    src = _home(tmp_path)
    dst = tmp_path / "local-copy"
    result = CliRunner().invoke(local_cmd.app, ["clone", str(src), str(dst)])
    assert result.exit_code == 0, result.output
    assert "DEPICTIO_LOCAL_HOME=" in result.output
    assert "depictio local up" in result.output
    assert (dst / "mongo" / "WiredTiger").is_file()


def test_clone_command_fails_on_a_running_source(tmp_path, monkeypatch):
    monkeypatch.setattr(local_clone, "live_pids", lambda _state: {"api": 1})
    result = CliRunner().invoke(local_cmd.app, ["clone", str(_home(tmp_path)), str(tmp_path / "c")])
    assert result.exit_code == 1
    assert "running" in result.output
