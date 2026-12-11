"""Enqueue dedup of build_multiqc_prerender and S3/lock-aware MultiQC prewarm."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from depictio.api import celery_app

BUILD_LOCK = "multiqc:prerender_build_lock:dc=dc1"
MARKER = "multiqc:prerender_enqueued:dc=dc1"


class FakeCache:
    """Minimal in-memory stand-in for ``depictio.api.cache`` (get/set/set_nx/delete)."""

    def __init__(self):
        self.store: dict = {}
        self.ttls: dict = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, data, ttl=None):
        self.store[key] = data
        self.ttls[key] = ttl
        return True

    def set_nx(self, key, data, ttl=None):
        if key in self.store:
            return False
        self.store[key] = data
        self.ttls[key] = ttl
        return True

    def delete(self, key):
        self.ttls.pop(key, None)
        return self.store.pop(key, None) is not None

    def expire(self, key):  # test helper: simulate TTL expiry
        self.store.pop(key, None)


@pytest.fixture
def cache(monkeypatch):
    fake = FakeCache()
    monkeypatch.setattr("depictio.api.cache.get_cache", lambda: fake)
    return fake


@pytest.fixture
def delay(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr(celery_app.build_multiqc_prerender, "delay", mock)
    return mock


# --- enqueue dedup ------------------------------------------------------------


def test_many_202_polls_enqueue_once(cache, delay):
    results = [celery_app.enqueue_multiqc_prerender_once("dc1", cache=cache) for _ in range(50)]
    assert results.count(True) == 1
    delay.assert_called_once_with("dc1")
    assert cache.ttls[MARKER] == celery_app.MULTIQC_PRERENDER_ENQUEUED_TTL_SECONDS == 300


def test_different_dcs_do_not_block_each_other(cache, delay):
    assert celery_app.enqueue_multiqc_prerender_once("dc1", cache=cache)
    assert celery_app.enqueue_multiqc_prerender_once("dc2", cache=cache)
    assert delay.call_count == 2


def test_no_enqueue_while_build_lock_held(cache, delay):
    cache.store[BUILD_LOCK] = "task-1"
    assert celery_app.enqueue_multiqc_prerender_once("dc1", cache=cache) is False
    delay.assert_not_called()
    assert MARKER not in cache.store


def test_marker_expiry_allows_a_new_enqueue(cache, delay):
    assert celery_app.enqueue_multiqc_prerender_once("dc1", cache=cache)
    cache.expire(MARKER)  # worker died / message lost: TTL elapsed
    assert celery_app.enqueue_multiqc_prerender_once("dc1", cache=cache)
    assert delay.call_count == 2


def test_failed_delay_releases_marker(cache, delay):
    delay.side_effect = [RuntimeError("broker down"), None]
    with pytest.raises(RuntimeError):
        celery_app.enqueue_multiqc_prerender_once("dc1", cache=cache)
    assert MARKER not in cache.store
    assert celery_app.enqueue_multiqc_prerender_once("dc1", cache=cache)


def test_before_enqueue_runs_only_for_the_winner(cache, delay):
    hook = MagicMock()
    for _ in range(5):
        celery_app.enqueue_multiqc_prerender_once("dc1", cache=cache, before_enqueue=hook)
    hook.assert_called_once()
    delay.assert_called_once()


def test_failing_before_enqueue_releases_marker(cache, delay):
    hook = MagicMock(side_effect=RuntimeError("mongo down"))
    with pytest.raises(RuntimeError):
        celery_app.enqueue_multiqc_prerender_once("dc1", cache=cache, before_enqueue=hook)
    delay.assert_not_called()
    assert MARKER not in cache.store


# --- marker lifecycle inside the build task -----------------------------------


def _build_task_env(monkeypatch, cache, *, fail: bool):
    prerender = MagicMock()
    prerender.find_one.return_value = None
    monkeypatch.setattr("depictio.api.v1.db.multiqc_prerender_collection", prerender)
    monkeypatch.setattr(celery_app, "_compute_s3_locations_hash", lambda dc: "h")
    if fail:
        monkeypatch.setattr(
            celery_app, "_collect_dc_components", MagicMock(side_effect=RuntimeError("boom"))
        )
    else:
        monkeypatch.setattr(celery_app, "_collect_dc_components", lambda dc: ([], None, 0, 0))
    return prerender


def test_build_clears_marker_when_it_takes_the_lock(cache, monkeypatch):
    _build_task_env(monkeypatch, cache, fail=False)
    cache.store[MARKER] = "enqueued"
    result = celery_app.build_multiqc_prerender.run("dc1")
    assert result["status"] == "no_components"
    assert MARKER not in cache.store
    assert BUILD_LOCK not in cache.store


def test_build_failure_leaves_short_cooldown_not_the_long_ttl(cache, monkeypatch):
    _build_task_env(monkeypatch, cache, fail=True)
    cache.store[MARKER] = "enqueued"
    result = celery_app.build_multiqc_prerender.run("dc1")
    assert result["status"] == "failed"
    assert BUILD_LOCK not in cache.store  # lock released
    assert cache.ttls[MARKER] == celery_app.MULTIQC_PRERENDER_FAILURE_COOLDOWN_SECONDS == 60


def test_duplicate_build_skipped_on_lock_keeps_running_build_state(cache, monkeypatch):
    _build_task_env(monkeypatch, cache, fail=False)
    cache.store[BUILD_LOCK] = "other-task"
    result = celery_app.build_multiqc_prerender.run("dc1")
    assert result["status"] == "skipped_locked"
    assert cache.store[BUILD_LOCK] == "other-task"


# --- prewarm: S3 prerender + build lock ---------------------------------------


def _component(dc="dc1"):
    return {
        "dc_id": dc,
        "project_id": "p1",
        "index": "c1",
        "selected_module": "fastqc",
        "selected_plot": "gc",
        "selected_dataset": None,
        "s3_locations": ["s3://b/r1"],
    }


@pytest.fixture
def warm_env(cache, monkeypatch):
    create = MagicMock()
    monkeypatch.setattr("depictio.api.v1.services.multiqc.figures.create_multiqc_plot", create)
    monkeypatch.setattr(
        "depictio.api.v1.services.multiqc.dc_lookup.fetch_s3_locations_from_dc",
        lambda dc, project: ["s3://b/r1"],
    )
    read_figure = MagicMock(return_value={"data": [], "layout": {}})
    monkeypatch.setattr("depictio.api.v1.services.multiqc_s3_prerender.read_figure", read_figure)
    return SimpleNamespace(create=create, read_figure=read_figure)


def test_prewarm_skips_parse_when_s3_prerender_present(cache, warm_env):
    counts = celery_app._warm_multiqc_components([_component()], "p1")
    assert counts == {"warmed": 0, "skipped": 1, "failed": 0}
    warm_env.create.assert_not_called()
    assert warm_env.read_figure.call_count == 2  # light + dark
    assert len(cache.store) == 2  # both themes copied into Redis


def test_prewarm_parses_when_s3_prerender_missing(cache, warm_env):
    warm_env.read_figure.return_value = None
    fig = MagicMock()
    fig.to_dict.return_value = {"data": [], "layout": {}}
    warm_env.create.return_value = fig
    counts = celery_app._warm_multiqc_components([_component()], "p1")
    warm_env.create.assert_called_once()
    assert counts["warmed"] == 2 and counts["skipped"] == 0


def test_prewarm_parses_when_only_one_theme_on_s3(cache, warm_env):
    warm_env.read_figure.side_effect = [{"layout": {}}, None]
    fig = MagicMock()
    fig.to_dict.return_value = {"data": [], "layout": {}}
    warm_env.create.return_value = fig
    celery_app._warm_multiqc_components([_component()], "p1")
    warm_env.create.assert_called_once()


def test_prewarm_skips_dc_while_build_holds_lock(cache, warm_env):
    warm_env.read_figure.return_value = None
    cache.store[BUILD_LOCK] = "build-task"
    counts = celery_app._warm_multiqc_components([_component()], "p1", skip_if_build_locked=True)
    assert counts == {"warmed": 0, "skipped": 1, "failed": 0}
    warm_env.create.assert_not_called()
    warm_env.read_figure.assert_not_called()


def test_build_task_itself_ignores_its_own_lock(cache, warm_env):
    # build_multiqc_prerender holds the lock while calling _warm_multiqc_components
    # without skip_if_build_locked: it must still process the DC.
    warm_env.read_figure.return_value = None
    fig = MagicMock()
    fig.to_dict.return_value = {"data": [], "layout": {}}
    warm_env.create.return_value = fig
    cache.store[BUILD_LOCK] = "build-task"
    celery_app._warm_multiqc_components([_component()], "p1", dedupe=True, disk_persist=False)
    warm_env.create.assert_called_once()


def test_prewarm_dashboard_task_passes_skip_flag(cache, monkeypatch):
    dash = {
        "project_id": "p1",
        "stored_metadata": [{"component_type": "multiqc", **_component()}],
    }
    coll = MagicMock()
    coll.find_one.return_value = dash
    monkeypatch.setattr("depictio.api.v1.db.dashboards_collection", coll)
    warm = MagicMock(return_value={"warmed": 0, "skipped": 1, "failed": 0})
    monkeypatch.setattr(celery_app, "_warm_multiqc_components", warm)
    celery_app.prewarm_multiqc_dashboard.run("507f1f77bcf86cd799439011")
    assert warm.call_args.kwargs["skip_if_build_locked"] is True
