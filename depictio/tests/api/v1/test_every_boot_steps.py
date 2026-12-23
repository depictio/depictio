"""Index and recovery steps run on every boot, not only the first (#1482)."""

from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import mongomock
import pytest
from pymongo.errors import OperationFailure

from depictio.api.v1 import db as api_db
from depictio.api.v1.services import lifespan
from depictio.api.v1.services.migration_push import INTERRUPTED, recover_interrupted_pushes

_STEPS = (
    ("start_core_indexes", "depictio.api.v1.core_indexes.ensure_core_indexes"),
    ("start_core_indexes", "depictio.api.v1.services.usage_stats.ensure_usage_indexes"),
    ("start_core_indexes", "depictio.api.v1.db.ensure_migration_indexes"),
    ("start_core_indexes", "depictio.api.v1.db.ensure_project_storage_indexes"),
    (
        "start_dashboard_version_storage",
        "depictio.api.v1.endpoints.dashboards_endpoints.version_store.ensure_dashboard_version_storage",
    ),
    (
        "start_reader_marks_storage",
        "depictio.api.v1.services.changes.store.ensure_reader_marks_storage",
    ),
    (
        "start_comment_indexes",
        "depictio.api.v1.endpoints.comments_endpoints.indexes.ensure_comment_indexes",
    ),
    ("start_lab_data_storage", "depictio.api.v1.services.lab_data.connections.clean_up"),
    ("start_lab_data_storage", "depictio.api.v1.services.lab_data.connections.ensure_indexes"),
    (
        "start_lab_data_storage",
        "depictio.api.v1.services.lab_data.store.ensure_lab_import_indexes",
    ),
    ("start_lab_data_storage", "depictio.api.v1.services.lab_data.store.drop_abandoned"),
    (
        "start_migration_recovery",
        "depictio.api.v1.services.migration_push.recover_interrupted_pushes",
    ),
    (
        "start_migration_recovery",
        "depictio.api.v1.services.migration_import.recover_interrupted_requests",
    ),
)


@pytest.mark.parametrize("step", sorted({s for s, _ in _STEPS}))
def test_step_runs_on_an_already_initialized_boot(step):
    targets = [t for s, t in _STEPS if s == step]
    with (
        ExitStack() as stack,
        patch.object(lifespan.settings.dashboard_versions, "enabled", True),
        patch.object(lifespan.settings.dashboard_versions, "changes_since_enabled", True),
    ):
        mocks = [stack.enter_context(patch(t)) for t in targets]
        getattr(lifespan, step)()
    for target, mock in zip(targets, mocks):
        assert mock.call_count == 1, target


def test_a_failed_lab_data_step_does_not_stop_the_others():
    targets = [t for s, t in _STEPS if s == "start_lab_data_storage"]
    with ExitStack() as stack:
        mocks = [stack.enter_context(patch(t, side_effect=RuntimeError)) for t in targets]
        lifespan.start_lab_data_storage()
    assert [mock.call_count for mock in mocks] == [1] * len(targets)


def test_stuck_push_is_failed_on_an_initialized_boot():
    pushes = mongomock.MongoClient().db.pushes
    pushes.insert_one(
        {"status": "building", "in_flight": True, "updated_at": "2000-01-01 00:00:00"}
    )
    with (
        patch("depictio.api.v1.db.migration_pushes_collection", pushes),
        patch("depictio.api.v1.services.migration_import.recover_interrupted_requests"),
    ):
        lifespan.start_migration_recovery()
    doc = pushes.find_one()
    assert doc["status"] == "failed" and doc["error"] == INTERRUPTED


def test_fresh_push_of_a_live_worker_is_left_alone():
    from depictio.api.v1.services.migration_push import utc_now_str

    pushes = mongomock.MongoClient().db.pushes
    pushes.insert_one({"status": "uploading", "in_flight": True, "updated_at": utc_now_str()})
    with patch("depictio.api.v1.db.migration_pushes_collection", pushes):
        assert recover_interrupted_pushes() == 0
    assert pushes.find_one()["status"] == "uploading"


def test_index_options_conflict_warns_and_carries_on():
    coll = MagicMock()
    coll.create_index.side_effect = [OperationFailure("conflict", code=85), None]
    api_db.safe_create_index(coll, "a", name="a")
    api_db.safe_create_index(coll, "b", name="b")
    assert coll.create_index.call_count == 2
