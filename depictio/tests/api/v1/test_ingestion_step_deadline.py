"""A hung ingestion step must not hold its worker, nor show as running forever (#1402)."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from unittest.mock import patch

import mongomock
import pytest

from depictio.api.v1 import ingestion_tasks
from depictio.api.v1.monitoring import store

NOW = datetime(2026, 9, 14, 12, 0, 0)


class TestStepDeadline:
    def test_a_step_that_overruns_is_marked_failed_and_the_task_moves_on(self):
        release = threading.Event()
        steps: list[tuple] = []

        def hung():
            release.wait(30)

        with patch.object(ingestion_tasks, "_step", lambda *a, **k: steps.append(a)):
            started = time.monotonic()
            with pytest.raises(ingestion_tasks.StepDeadlineExceeded):
                ingestion_tasks._run_step("run1", "process", hung, deadline_s=0.2, detail="mq")
            elapsed = time.monotonic() - started
        release.set()

        assert elapsed < 5, "the task waited for the hung step"
        assert steps[-1][:3] == ("run1", "process", "failed")
        assert "deadline" in steps[-1][3]

    def test_a_step_within_its_deadline_returns_its_result(self):
        assert ingestion_tasks._run_step("r", "scan", lambda: 42, deadline_s=5) == 42

    def test_a_step_error_is_raised_as_is(self):
        def boom():
            raise ValueError("bad file")

        with pytest.raises(ValueError, match="bad file"):
            ingestion_tasks._run_step("r", "scan", boom, deadline_s=5)

    def test_a_zero_deadline_disables_the_watchdog(self):
        assert ingestion_tasks._run_step("r", "scan", lambda: "ok", deadline_s=0) == "ok"


@pytest.fixture
def runs():
    collection = mongomock.MongoClient().db.ingestion_runs
    with (
        patch.object(store, "ingestion_runs_collection", collection),
        patch.object(store, "settings") as settings,
    ):
        settings.monitoring.ingestion_stale_after_hours = 24
        settings.monitoring.ingestion_step_stale_after_minutes = 60
        yield collection


def _insert(collection, run_id, *, silent_minutes, steps):
    collection.insert_one(
        {
            "run_id": run_id,
            "status": "running",
            "current_step": "process",
            "started_at": NOW - timedelta(hours=3),
            "updated_at": NOW - timedelta(minutes=silent_minutes),
            "steps": steps,
        }
    )


class TestStaleStepSweep:
    def test_a_running_step_silent_past_the_threshold_is_failed(self, runs):
        _insert(
            runs,
            "stale",
            silent_minutes=90,
            steps=[{"name": "scan", "status": "success"}, {"name": "process", "status": "running"}],
        )

        assert store.mark_stale_ingestion_runs(now=NOW) == 1

        doc = runs.find_one({"run_id": "stale"})
        assert [(s["name"], s["status"]) for s in doc["steps"]] == [
            ("scan", "success"),
            ("process", "failed"),
        ]
        assert "60 min" in doc["steps"][1]["detail"]
        assert doc["status"] == "failed"
        assert doc["current_step"] is None

    def test_a_step_that_reported_recently_stays_running(self, runs):
        _insert(runs, "live", silent_minutes=5, steps=[{"name": "process", "status": "running"}])

        assert store.mark_stale_ingestion_runs(now=NOW) == 0
        assert runs.find_one({"run_id": "live"})["steps"][0]["status"] == "running"

    def test_a_zero_threshold_disables_the_step_sweep(self, runs):
        store.settings.monitoring.ingestion_step_stale_after_minutes = 0
        _insert(runs, "stale", silent_minutes=500, steps=[{"name": "p", "status": "running"}])

        assert store.mark_stale_ingestion_runs(now=NOW) == 0
