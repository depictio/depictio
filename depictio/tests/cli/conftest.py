"""Shared fixtures for the CLI tests."""

import os
import time

import pytest
import typer.rich_utils

from depictio.cli.cli.utils import common


@pytest.fixture(autouse=True)
def _announce_servers_afresh():
    """Each test is a fresh command: load_depictio_config announces its server again."""
    common._announced.clear()
    yield
    common._announced.clear()


@pytest.fixture(autouse=True)
def _no_real_local_home(tmp_path, monkeypatch):
    """A local home of the test's own: commands look for a running local server to
    mention it, and the developer's ~/.depictio/local must not answer for it."""
    monkeypatch.setenv("DEPICTIO_LOCAL_HOME", str(tmp_path / "local-home"))


@pytest.fixture(autouse=True)
def _no_services_prefix(monkeypatch):
    """`depictio local` downloads its services unless DEPICTIO_SERVICES_PREFIX (set
    in the all-in-one image) names preinstalled ones: tests opt in themselves."""
    monkeypatch.delenv("DEPICTIO_SERVICES_PREFIX", raising=False)


@pytest.fixture(autouse=True)
def _no_real_cache_dir(tmp_path, monkeypatch):
    """A cache of the test's own: `depictio local` keeps the services env shared by
    every home there, and tests must not write into the developer's ~/.cache."""
    monkeypatch.setenv("DEPICTIO_CACHE_DIR", str(tmp_path / "depictio-cache"))


@pytest.fixture(autouse=True)
def _no_real_state_dir(tmp_path, monkeypatch):
    """A scan cache and lock directory of the test's own: `ingest` takes the
    project lock, and the developer's ~/.depictio/state must not hold it."""
    monkeypatch.setenv("DEPICTIO_CLI_STATE_DIR", str(tmp_path / "cli-state"))


@pytest.fixture(autouse=True)
def _help_in_plain_text(monkeypatch):
    """Typer colours help and usage errors when GITHUB_ACTIONS, FORCE_COLOR or PY_COLORS
    is set, which splits an option name into styled pieces; the tests read plain text."""
    monkeypatch.setattr(typer.rich_utils, "FORCE_TERMINAL", None)


@pytest.fixture
def host_off_utc():
    """A local timezone hours away from UTC, so a local timestamp sent as UTC shows."""
    previous = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    yield
    if previous is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = previous
    time.tzset()
