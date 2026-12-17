"""A hung ingestion step must not hold its worker, keep writing, nor show as running (#1402).

Where Celery can interrupt a task (prefork) the step runs in the task's own thread, so
the soft time limit and a cancel hit the work itself. Where it cannot (the threads pool
of ``depictio local up``) a watchdog thread waits on the step; what the abandoned step
may still do is limited by ``cli.utils.abort``.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import mongomock
import pytest
from celery.exceptions import SoftTimeLimitExceeded

from depictio.api.v1 import ingestion_tasks
from depictio.api.v1.monitoring import store
from depictio.cli.cli.utils import abort
from depictio.tests.api.test_browser_trigger import _run_pipeline

NOW = datetime(2026, 9, 14, 12, 0, 0)


@pytest.fixture
def steps():
    recorded: list[tuple] = []
    with patch.object(ingestion_tasks, "_step", lambda *a, **k: recorded.append(a)):
        yield recorded


class TestWatchdog:
    """The threads pool: nothing else can stop the step."""

    def test_a_step_that_overruns_is_marked_failed_and_the_task_moves_on(self, steps):
        release = threading.Event()

        started = time.monotonic()
        with pytest.raises(ingestion_tasks.StepDeadlineExceeded):
            ingestion_tasks._run_step(
                "run1",
                "process",
                lambda: release.wait(30),
                deadline_s=0.2,
                detail="mq",
                inline=False,
                poll_s=0.05,
            )
        elapsed = time.monotonic() - started
        release.set()

        assert elapsed < 5, "the task waited for the hung step"
        assert steps[-1][:3] == ("run1", "process", "failed")
        assert "deadline" in steps[-1][3]

    def test_an_abandoned_step_cannot_commit_afterwards(self, steps):
        """The thread outlives the task's wait, so its next commit point must refuse."""
        release = threading.Event()
        outcome: dict = {}

        def slow_then_write():
            release.wait(30)
            try:
                abort.raise_if_aborted("Delta write")
                outcome["wrote"] = True
            except abort.IngestionAborted:
                outcome["wrote"] = False
            finally:
                outcome["done"] = True

        with pytest.raises(ingestion_tasks.StepDeadlineExceeded):
            ingestion_tasks._run_step(
                "r", "process", slow_then_write, deadline_s=0.1, inline=False, poll_s=0.02
            )
        release.set()
        deadline = time.monotonic() + 5
        while "done" not in outcome and time.monotonic() < deadline:
            time.sleep(0.01)

        assert outcome["wrote"] is False

    def test_a_cancelled_job_stops_the_wait_like_a_prefork_cancel_would(self, steps):
        release = threading.Event()
        aborted = threading.Event()

        def step():
            release.wait(30)
            try:
                abort.raise_if_aborted()
            except abort.IngestionAborted:
                aborted.set()

        with pytest.raises(SoftTimeLimitExceeded):
            ingestion_tasks._run_step(
                "r",
                "process",
                step,
                deadline_s=60,
                inline=False,
                poll_s=0.02,
                is_cancelled=lambda: True,
            )
        release.set()

        assert aborted.wait(5), "the abandoned step was never told to stop"
        assert steps[-1][2] == "failed"

    def test_the_run_is_heartbeated_while_the_step_runs(self, steps):
        beats = MagicMock()
        with patch.object(store, "touch_ingestion_run", beats):
            ingestion_tasks._run_step(
                "run1",
                "scan",
                lambda: time.sleep(0.3),
                deadline_s=30,
                inline=False,
                poll_s=0.02,
                heartbeat_s=0.05,
            )

        assert beats.call_count >= 2
        beats.assert_called_with("run1")

    def test_a_step_within_its_deadline_returns_its_result(self):
        assert ingestion_tasks._run_step("r", "scan", lambda: 42, deadline_s=5, inline=False) == 42

    def test_a_step_error_is_raised_as_is(self):
        def boom():
            raise ValueError("bad file")

        with pytest.raises(ValueError, match="bad file"):
            ingestion_tasks._run_step("r", "scan", boom, deadline_s=5, inline=False)

    def test_a_zero_deadline_disables_the_watchdog(self):
        caller = threading.current_thread()
        seen = []

        def step():
            seen.append(threading.current_thread())

        ingestion_tasks._run_step("r", "scan", step, deadline_s=0, inline=False)

        assert seen == [caller]


class TestWhereCeleryCanInterruptTheTask:
    """Prefork: the step stays in the task's thread, so SIGUSR1 reaches the work."""

    def test_the_step_runs_in_the_task_thread(self):
        seen = []
        ingestion_tasks._run_step(
            "r", "scan", lambda: seen.append(threading.current_thread()), deadline_s=5, inline=True
        )

        assert seen == [threading.current_thread()]

    def test_a_soft_time_limit_raised_in_the_step_reaches_the_task(self):
        def interrupted():
            raise SoftTimeLimitExceeded()

        with pytest.raises(SoftTimeLimitExceeded):
            ingestion_tasks._run_step("r", "scan", interrupted, deadline_s=5, inline=True)

    def test_a_prefork_child_is_recognised_by_its_signal_handler(self):
        import signal

        from billiard.pool import soft_timeout_sighandler

        previous = signal.signal(signal.SIGUSR1, soft_timeout_sighandler)
        try:
            assert ingestion_tasks._celery_enforces_time_limit() is True
        finally:
            signal.signal(signal.SIGUSR1, previous)

    def test_a_threads_pool_worker_is_not(self):
        # pytest runs on the main thread with SIGUSR1 at its default.
        assert ingestion_tasks._celery_enforces_time_limit() is False
        result: list[bool] = []
        thread = threading.Thread(
            target=lambda: result.append(ingestion_tasks._celery_enforces_time_limit())
        )
        thread.start()
        thread.join()
        assert result == [False]


class TestAbortChecks:
    def test_nothing_is_aborted_outside_a_server_run_ingestion(self):
        abort.raise_if_aborted()  # `depictio ingest` has no event: never raises

    def test_a_mutating_request_is_refused_once_aborted(self):
        from depictio.cli.cli.utils.http_retry import request_with_retry

        client = MagicMock()
        event = threading.Event()
        event.set()
        with abort.abort_scope(event):
            with pytest.raises(abort.IngestionAborted):
                request_with_retry("POST", "http://x/files/upsert_batch", timeout=1, client=client)
            # A read changes nothing, so it may finish.
            request_with_retry("GET", "http://x/files", timeout=1, client=client)

        assert [c.args[0] for c in client.request.call_args_list] == ["GET"]

    def test_the_event_follows_a_pool_thread_started_with_in_current_context(self):
        from concurrent.futures import ThreadPoolExecutor

        event = threading.Event()
        event.set()

        def check():
            try:
                abort.raise_if_aborted()
            except abort.IngestionAborted:
                return "aborted"
            return "free"

        with abort.abort_scope(event), ThreadPoolExecutor(2) as pool:
            bound = pool.submit(abort.in_current_context(check)).result()
            bare = pool.submit(check).result()

        assert (bound, bare) == ("aborted", "free")


class TestThroughTheTask:
    """``run_project_ingestion`` with a step that hangs (threads pool, no Celery limit)."""

    @pytest.fixture(autouse=True)
    def watchdog(self, monkeypatch):
        from depictio.api.v1.configs.config import settings

        monkeypatch.setattr(settings.ingestion, "step_deadline_seconds", 0.3)
        monkeypatch.setattr(ingestion_tasks, "_WATCHDOG_POLL_S", 0.05)

    def test_a_hung_collection_fails_the_run_and_the_task_returns(self, monkeypatch, tmp_path):
        release = threading.Event()
        finished = threading.Event()
        late_write: list[str] = []
        processed: list[str] = []

        def hang_on_table(tag):
            processed.append(tag)
            release.wait(30)
            try:
                abort.raise_if_aborted("Delta write")
                late_write.append("wrote")
            except abort.IngestionAborted:
                late_write.append("refused")
            finally:
                finished.set()

        started = time.monotonic()
        calls, outcome, _image_dc = _run_pipeline(monkeypatch, tmp_path, process_hook=hang_on_table)
        elapsed = time.monotonic() - started
        release.set()

        assert isinstance(outcome, ingestion_tasks.StepDeadlineExceeded)
        assert elapsed < 10, "the task waited for the hung step"
        # The run stops at the hung collection instead of moving on to the next.
        assert processed == ["table"]
        assert calls.finish_run.call_args.kwargs["status"] == "failed"
        assert "deadline" in calls.finish_run.call_args.kwargs["error"]
        assert calls.finish_job.call_args.kwargs["status"] == "failed"
        assert finished.wait(5)
        assert late_write == ["refused"]

    def test_a_cancel_stops_the_run_as_interrupted(self, monkeypatch, tmp_path):
        release = threading.Event()
        finished = threading.Event()
        late_write: list[str] = []

        def hang(_tag):
            release.wait(30)
            try:
                abort.raise_if_aborted("Delta write")
                late_write.append("wrote")
            except abort.IngestionAborted:
                late_write.append("refused")
            finally:
                finished.set()

        calls, outcome, _image_dc = _run_pipeline(
            monkeypatch, tmp_path, process_hook=hang, job_status="cancelled"
        )
        release.set()

        assert isinstance(outcome, SoftTimeLimitExceeded)
        assert calls.finish_run.call_args.kwargs["status"] == "interrupted"
        assert calls.finish_run.call_args.kwargs["error"] == "Cancelled"
        assert finished.wait(5)
        assert late_write == ["refused"]

    def test_a_step_inside_its_deadline_completes_the_run(self, monkeypatch, tmp_path):
        calls, outcome, _image_dc = _run_pipeline(monkeypatch, tmp_path, all_succeed=True)

        assert outcome["data_collections_processed"] == 2
        assert calls.finish_run.call_args.kwargs["status"] == "success"


@pytest.fixture
def runs():
    collection = mongomock.MongoClient().db.ingestion_runs
    with (
        patch.object(store, "ingestion_runs_collection", collection),
        patch.object(store, "settings") as settings,
    ):
        settings.monitoring.ingestion_stale_after_hours = 24
        settings.monitoring.ingestion_step_stale_after_minutes = 240
        settings.ingestion.step_deadline_seconds = 7200
        yield collection


def _insert(collection, run_id, *, silent_minutes, steps, trigger="ui"):
    collection.insert_one(
        {
            "run_id": run_id,
            "status": "running",
            "trigger": trigger,
            "current_step": "process",
            "started_at": NOW - timedelta(hours=8),
            "updated_at": NOW - timedelta(minutes=silent_minutes),
            "steps": steps,
        }
    )


RUNNING = [{"name": "scan", "status": "success"}, {"name": "process", "status": "running"}]


class TestStaleStepSweep:
    def test_the_default_threshold_is_above_the_step_deadline(self):
        from depictio.api.v1.configs.settings_models import IngestionConfig, MonitoringConfig

        deadline_min = IngestionConfig().step_deadline_seconds / 60
        assert MonitoringConfig().ingestion_step_stale_after_minutes > deadline_min + 30

    def test_a_running_step_silent_past_the_threshold_is_failed(self, runs):
        _insert(runs, "stale", silent_minutes=300, steps=RUNNING)

        assert store.mark_stale_ingestion_runs(now=NOW) == 1

        doc = runs.find_one({"run_id": "stale"})
        assert [(s["name"], s["status"]) for s in doc["steps"]] == [
            ("scan", "success"),
            ("process", "failed"),
        ]
        assert "240 min" in doc["steps"][1]["detail"]
        assert doc["status"] == "failed"
        assert doc["current_step"] is None

    def test_a_step_slower_than_the_deadline_is_not_swept_while_the_task_may_wait(self, runs):
        # Silent for 2 h 10 min: past the 2 h step deadline, which the task fails itself.
        _insert(runs, "slow", silent_minutes=130, steps=RUNNING)

        assert store.mark_stale_ingestion_runs(now=NOW) == 0
        assert runs.find_one({"run_id": "slow"})["steps"][1]["status"] == "running"

    def test_a_low_setting_is_raised_above_the_deadline(self, runs):
        store.settings.monitoring.ingestion_step_stale_after_minutes = 60
        _insert(runs, "slow", silent_minutes=130, steps=RUNNING)

        assert store.step_stale_minutes() == 150  # 7200 s + 30 min
        assert store.mark_stale_ingestion_runs(now=NOW) == 0

    def test_a_step_that_reported_recently_stays_running(self, runs):
        _insert(runs, "live", silent_minutes=5, steps=RUNNING)

        assert store.mark_stale_ingestion_runs(now=NOW) == 0
        assert runs.find_one({"run_id": "live"})["steps"][1]["status"] == "running"

    def test_a_heartbeat_keeps_a_waiting_run_alive(self, runs):
        _insert(runs, "waiting", silent_minutes=300, steps=RUNNING)
        with patch("depictio.api.v1.monitoring.store.datetime") as clock:
            clock.now.return_value = NOW
            store.touch_ingestion_run("waiting")

        assert store.mark_stale_ingestion_runs(now=NOW) == 0

    def test_a_heartbeat_does_not_revive_a_finished_run(self, runs):
        _insert(runs, "done", silent_minutes=300, steps=RUNNING)
        runs.update_one({"run_id": "done"}, {"$set": {"status": "failed"}})
        before = runs.find_one({"run_id": "done"})["updated_at"]

        store.touch_ingestion_run("done")

        assert runs.find_one({"run_id": "done"})["updated_at"] == before

    def test_a_cli_run_is_left_to_the_run_level_sweep(self, runs):
        # No deadline and no heartbeat on the CLI side: one long step is silent.
        _insert(runs, "cli", silent_minutes=600, steps=RUNNING, trigger="manual")

        assert store.mark_stale_ingestion_runs(now=NOW) == 0
        assert runs.find_one({"run_id": "cli"})["status"] == "running"

    def test_a_zero_threshold_disables_the_step_sweep(self, runs):
        store.settings.monitoring.ingestion_step_stale_after_minutes = 0
        _insert(runs, "stale", silent_minutes=500, steps=RUNNING)

        assert store.mark_stale_ingestion_runs(now=NOW) == 0
