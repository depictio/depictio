"""The services env every `depictio local` home shares (#1502): where it lives,
and that concurrent installs neither collide nor leave a half install behind."""

import json
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from depictio.cli.cli import local_stack
from depictio.cli.cli.local_stack import LocalStackError, Paths


def test_cache_root_precedence(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPICTIO_CACHE_DIR", str(tmp_path / "mine"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert local_stack.cache_root() == tmp_path / "mine"
    monkeypatch.delenv("DEPICTIO_CACHE_DIR")
    assert local_stack.cache_root() == tmp_path / "xdg" / "depictio"
    monkeypatch.setenv("XDG_CACHE_HOME", "relative/cache")  # ignored, as XDG asks
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert local_stack.cache_root() == tmp_path / "home" / ".cache" / "depictio"


def test_every_home_shares_one_env_keyed_by_specs_and_platform(tmp_path, monkeypatch):
    env = Paths(tmp_path / "a").env
    assert env == Paths(tmp_path / "b").env
    assert env.parent == tmp_path / "depictio-cache" / "env"
    monkeypatch.setattr(local_stack, "CONDA_SPECS", ["mongodb 9.0.*"])
    bumped = Paths(tmp_path / "a").env
    monkeypatch.setattr(local_stack, "conda_platform", lambda: "osx-arm64")
    assert len({env, bumped, Paths(tmp_path / "a").env}) == 3


def test_a_services_prefix_wins_and_touches_no_cache(tmp_path, monkeypatch):
    monkeypatch.setenv(local_stack.SERVICES_PREFIX_ENV, str(tmp_path / "prefix"))
    assert Paths(tmp_path / "a").env == tmp_path / "prefix"
    assert not (tmp_path / "depictio-cache").exists()


def _fake_rattler(monkeypatch, calls, *, fail=False, delay=0.0):
    async def solve(**_kwargs):
        if fail:
            raise RuntimeError("connection refused")
        return []

    async def install(records, target_prefix, show_progress):
        calls.append(target_prefix)
        time.sleep(delay)
        (Path(target_prefix) / "bin").mkdir(parents=True)
        (Path(target_prefix) / "bin" / "mongod").write_text("#!/bin/sh\n")

    monkeypatch.setitem(
        sys.modules,
        "rattler",
        types.SimpleNamespace(
            Platform=types.SimpleNamespace(current=lambda: "linux-64"),
            VirtualPackage=types.SimpleNamespace(detect=lambda: []),
            solve=solve,
            install=install,
        ),
    )


def test_install_writes_the_marker_last_and_runs_once(tmp_path, monkeypatch):
    calls = []
    _fake_rattler(monkeypatch, calls)
    paths = Paths(tmp_path / "a")
    local_stack.ensure_binaries(paths, log=lambda _: None)
    local_stack.ensure_binaries(Paths(tmp_path / "b"), log=lambda _: None)
    assert calls == [str(paths.env)]
    marker = json.loads((paths.env / local_stack.SPECS_MARKER).read_text())
    assert marker == local_stack.services_spec()
    assert paths.bin("mongod").is_file()


def test_a_leftover_without_marker_is_reinstalled(tmp_path, monkeypatch):
    calls = []
    _fake_rattler(monkeypatch, calls)
    paths = Paths(tmp_path / "a")
    (paths.env / "bin").mkdir(parents=True)
    (paths.env / "half-done").write_text("")
    local_stack.ensure_binaries(paths, log=lambda _: None)
    assert calls == [str(paths.env)]
    assert not (paths.env / "half-done").exists()


def test_a_failed_install_leaves_nothing_and_the_next_run_retries(tmp_path, monkeypatch):
    calls = []
    _fake_rattler(monkeypatch, calls, fail=True)
    paths = Paths(tmp_path / "a")
    with pytest.raises(LocalStackError, match="connection refused"):
        local_stack.ensure_binaries(paths, log=lambda _: None)
    assert not paths.env.exists()
    _fake_rattler(monkeypatch, calls)
    local_stack.ensure_binaries(paths, log=lambda _: None)
    assert calls == [str(paths.env)]


def test_two_ups_at_once_install_once(tmp_path, monkeypatch):
    calls, logged, errors = [], [], []
    _fake_rattler(monkeypatch, calls, delay=0.5)

    def up(name):
        try:
            local_stack.ensure_binaries(Paths(tmp_path / name), log=logged.append)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=up, args=(n,)) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(calls) == 1
    assert any("Waiting for another depictio local" in line for line in logged)


def test_a_legacy_home_env_is_pointed_out(tmp_path, monkeypatch):
    _fake_rattler(monkeypatch, [])
    paths = Paths(tmp_path / "a")
    (paths.home / "env").mkdir(parents=True)
    (paths.home / "env" / local_stack.SPECS_MARKER).write_text("{}")
    logged = []
    local_stack.ensure_binaries(paths, log=logged.append)
    assert any("prune --legacy-env" in line for line in logged)
