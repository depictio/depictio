"""A duplicate records its source (#1584): server-owned, set on creation only."""

import asyncio
from unittest.mock import patch

import mongomock
import pytest
from bson import ObjectId

from depictio.api.v1.endpoints.dashboards_endpoints import routes as dash_routes
from depictio.models.models.dashboards import DashboardCopyOrigin, DashboardData
from depictio.models.models.users import Permission, UserBase


@pytest.fixture(autouse=True)
def _no_version_capture():
    from depictio.api.v1.endpoints.dashboards_endpoints import versioning

    with (
        patch.object(versioning, "capture_quietly", return_value=None),
        patch.object(versioning, "ensure_baseline_quietly", return_value=None),
    ):
        yield


@pytest.fixture
def db():
    database = mongomock.MongoClient()["depictio_test"]
    with (
        patch.object(dash_routes, "dashboards_collection", database["dashboards"]),
        patch.object(dash_routes, "_should_enqueue_screenshot", return_value=False),
        patch.object(dash_routes, "check_project_permission", return_value=True),
        patch.object(dash_routes, "check_dashboard_mutation_permission", return_value=True),
        patch.object(dash_routes, "assert_dashboard_unlocked", return_value=None),
        patch.object(dash_routes, "get_project_visibility", return_value=True),
    ):
        yield database


def _user(email):
    u = UserBase(id=ObjectId(), email=email)
    u.is_anonymous = False
    return u


def _save(dashboard_id, data, user):
    return asyncio.run(
        dash_routes.save_dashboard(dashboard_id=dashboard_id, data=data, current_user=user)
    )


def _dash(project_id, dashboard_id, owner, title="Source", **extra):
    return DashboardData(
        dashboard_id=dashboard_id,
        title=title,
        project_id=project_id,
        permissions=Permission(owners=[owner]),
        **extra,
    )


def _stored(db, dashboard_id):
    return db["dashboards"].find_one({"dashboard_id": dashboard_id})


def test_a_duplicate_records_its_source_with_the_title_read_by_the_server(db):
    owner, visitor = _user("o@example.org"), _user("v@example.org")
    project_id, source_id, copy_id = ObjectId(), ObjectId(), ObjectId()
    _save(source_id, _dash(project_id, source_id, owner, title="Iris overview"), owner)

    copy = _dash(
        project_id,
        copy_id,
        visitor,
        title="Iris overview (copy)",
        copied_from=DashboardCopyOrigin(dashboard_id=str(source_id), title="forged"),
    )
    _save(copy_id, copy, visitor)

    assert _stored(db, copy_id)["copied_from"] == {
        "dashboard_id": str(source_id),
        "title": "Iris overview",
    }


def test_a_source_from_another_project_or_unknown_is_dropped(db):
    owner = _user("o@example.org")
    project_id, other_project, source_id = ObjectId(), ObjectId(), ObjectId()
    _save(source_id, _dash(other_project, source_id, owner), owner)

    for claimed in (str(source_id), str(ObjectId()), "not-an-id"):
        copy_id = ObjectId()
        copy = _dash(
            project_id, copy_id, owner, copied_from=DashboardCopyOrigin(dashboard_id=claimed)
        )
        _save(copy_id, copy, owner)
        assert "copied_from" not in _stored(db, copy_id)


def test_a_later_save_can_neither_set_nor_change_it(db):
    owner = _user("o@example.org")
    project_id, source_id, copy_id, other_id = ObjectId(), ObjectId(), ObjectId(), ObjectId()
    _save(source_id, _dash(project_id, source_id, owner, title="A"), owner)
    _save(other_id, _dash(project_id, other_id, owner, title="B"), owner)
    _save(
        copy_id,
        _dash(
            project_id, copy_id, owner, copied_from=DashboardCopyOrigin(dashboard_id=str(source_id))
        ),
        owner,
    )

    _save(
        copy_id,
        _dash(
            project_id, copy_id, owner, copied_from=DashboardCopyOrigin(dashboard_id=str(other_id))
        ),
        owner,
    )
    assert _stored(db, copy_id)["copied_from"]["dashboard_id"] == str(source_id)

    # A dashboard that was never a copy cannot become one.
    _save(
        other_id,
        _dash(
            project_id,
            other_id,
            owner,
            copied_from=DashboardCopyOrigin(dashboard_id=str(source_id)),
        ),
        owner,
    )
    assert "copied_from" not in _stored(db, other_id)


def test_a_child_tab_never_records_a_source(db):
    owner = _user("o@example.org")
    project_id, source_id, tab_id = ObjectId(), ObjectId(), ObjectId()
    _save(source_id, _dash(project_id, source_id, owner), owner)
    tab = _dash(
        project_id,
        tab_id,
        owner,
        is_main_tab=False,
        parent_dashboard_id=source_id,
        copied_from=DashboardCopyOrigin(dashboard_id=str(source_id)),
    )
    _save(tab_id, tab, owner)
    assert "copied_from" not in _stored(db, tab_id)


def test_the_listing_projection_carries_it():
    import inspect

    from depictio.api.v1.endpoints.dashboards_endpoints import core_functions

    assert '"copied_from": 1' in inspect.getsource(core_functions.load_dashboards_from_db)
