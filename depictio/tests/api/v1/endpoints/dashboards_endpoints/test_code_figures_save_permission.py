"""Saving a dashboard cannot bring in figure code its author may not run.

A project viewer can own a dashboard (a duplicate of one in the project) and save
it. The figure code then runs on a server worker at render time, so a viewer must
not be able to put new code into it: only editors of the project (and admins) may.
What is already in the project keeps saving, so a viewer can still move or resize
the tiles of a copy that holds code figures.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import mongomock
import pytest
from bson import ObjectId
from fastapi import HTTPException

from depictio.api.v1 import db as api_db
from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.dashboards_endpoints import code_figures
from depictio.api.v1.endpoints.dashboards_endpoints import routes as dash_routes
from depictio.models.models.dashboards import DashboardData
from depictio.models.models.users import Permission, UserBase

STORED = "fig = px.scatter(df.to_pandas(), x='a', y='b')"
NEW = "import os\nfig = os.listdir('/')"


def _user(email: str, admin: bool = False) -> UserBase:
    u = UserBase(id=ObjectId(), email=email)
    u.is_anonymous = False
    u.is_admin = admin
    return u


def _figure(code: str, index: str = "f1") -> dict:
    return {
        "index": index,
        "component_type": "figure",
        "mode": "code",
        "code_content": code,
        "visu_type": "scatter",
    }


@pytest.fixture(autouse=True)
def _no_version_capture():
    from depictio.api.v1.endpoints.dashboards_endpoints import versioning

    with (
        patch.object(versioning, "capture_quietly", return_value=None),
        patch.object(versioning, "ensure_baseline_quietly", return_value=None),
    ):
        yield


@pytest.fixture
def world():
    database = mongomock.MongoClient()["depictio_test"]
    viewer, editor = _user("viewer@example.org"), _user("editor@example.org")
    project_id = ObjectId()
    database["projects"].insert_one(
        {
            "_id": project_id,
            "is_public": False,
            "permissions": {
                "owners": [],
                "editors": [{"_id": editor.id}],
                "viewers": [{"_id": viewer.id}],
            },
        }
    )
    with (
        patch.object(api_db, "projects_collection", database["projects"]),
        patch.object(dash_routes, "projects_collection", database["projects"]),
        patch.object(dash_routes, "dashboards_collection", database["dashboards"]),
        patch.object(code_figures, "dashboards_collection", database["dashboards"]),
        patch.object(dash_routes, "_should_enqueue_screenshot", return_value=False),
        patch.object(settings.auth, "single_user_mode", False),
        patch.object(settings.viewer, "code_figures_locked", False),
    ):
        yield SimpleNamespace(db=database, project_id=project_id, viewer=viewer, editor=editor)


def _save(world, user, dashboard_id, figures, *, owners=None):
    data = DashboardData(
        dashboard_id=dashboard_id,
        title="Copy",
        project_id=world.project_id,
        permissions=Permission(owners=owners or [user]),
        stored_metadata=figures,
    )
    return asyncio.run(
        dash_routes.save_dashboard(dashboard_id=dashboard_id, data=data, current_user=user)
    )


def _status(world, user, dashboard_id, figures) -> int:
    with pytest.raises(HTTPException) as exc:
        _save(world, user, dashboard_id, figures)
    return exc.value.status_code


def _project_dashboard(world, figures, owners=None) -> ObjectId:
    dashboard_id = ObjectId()
    world.db["dashboards"].insert_one(
        {
            "_id": dashboard_id,
            "dashboard_id": dashboard_id,
            "project_id": world.project_id,
            "title": "Source",
            "stored_metadata": figures,
            "permissions": {"owners": owners or [{"_id": world.editor.id}]},
        }
    )
    return dashboard_id


def _viewer_copy(world, figures) -> ObjectId:
    """The "duplicate dashboard" state: the viewer owns a copy in the project."""
    copy_id = ObjectId()
    world.db["dashboards"].insert_one(
        {
            "_id": copy_id,
            "dashboard_id": copy_id,
            "project_id": world.project_id,
            "title": "Copy",
            "stored_metadata": figures,
            "permissions": {"owners": [{"_id": world.viewer.id, "email": world.viewer.email}]},
        }
    )
    return copy_id


def test_a_viewer_who_owns_a_copy_cannot_save_new_code(world):
    _project_dashboard(world, [_figure(STORED)])
    copy_id = _viewer_copy(world, [_figure(STORED)])
    assert _status(world, world.viewer, copy_id, [_figure(NEW)]) == 403
    stored = world.db["dashboards"].find_one({"dashboard_id": copy_id})
    assert stored["stored_metadata"][0]["code_content"] == STORED


def test_a_viewer_cannot_turn_a_ui_figure_into_code(world):
    copy_id = _viewer_copy(world, [{**_figure(""), "mode": "ui"}])
    assert _status(world, world.viewer, copy_id, [_figure(NEW)]) == 403


def test_a_viewer_can_save_a_copy_with_the_code_it_already_has(world):
    """Moving a tile of a duplicated dashboard re-saves its code figures as they were."""
    _project_dashboard(world, [_figure(STORED)])
    copy_id = _viewer_copy(world, [_figure(STORED)])
    _save(world, world.viewer, copy_id, [_figure(STORED), {**_figure(STORED, "f2")}])
    stored = world.db["dashboards"].find_one({"dashboard_id": copy_id})
    assert len(stored["stored_metadata"]) == 2


def test_a_viewer_can_create_a_duplicate_of_a_dashboard_with_code(world):
    _project_dashboard(world, [_figure(STORED)])
    new_id = ObjectId()
    _save(world, world.viewer, new_id, [_figure(STORED)])
    assert world.db["dashboards"].find_one({"dashboard_id": new_id}) is not None


def test_a_viewer_cannot_create_a_dashboard_with_new_code(world):
    _project_dashboard(world, [_figure(STORED)])
    new_id = ObjectId()
    assert _status(world, world.viewer, new_id, [_figure(NEW)]) == 403
    assert world.db["dashboards"].find_one({"dashboard_id": new_id}) is None


def test_an_editor_can_save_new_code(world):
    dashboard_id = _project_dashboard(world, [_figure(STORED)])
    _save(world, world.editor, dashboard_id, [_figure(NEW)])
    stored = world.db["dashboards"].find_one({"dashboard_id": dashboard_id})
    assert stored["stored_metadata"][0]["code_content"] == NEW


def test_an_admin_can_save_new_code(world):
    admin = _user("admin@example.org", admin=True)
    _save(world, admin, ObjectId(), [_figure(NEW)])


def test_the_code_of_another_project_does_not_count(world):
    other = ObjectId()
    world.db["dashboards"].insert_one(
        {"dashboard_id": ObjectId(), "project_id": other, "stored_metadata": [_figure(NEW)]}
    )
    copy_id = _viewer_copy(world, [_figure(STORED)])
    assert _status(world, world.viewer, copy_id, [_figure(NEW)]) == 403


def test_the_lock_still_refuses_new_code_to_an_editor(world):
    dashboard_id = _project_dashboard(world, [_figure(STORED)])
    with patch.object(settings.viewer, "code_figures_locked", True):
        assert _status(world, world.editor, dashboard_id, [_figure(NEW)]) == 403


# --- instance flag: the owner of a dashboard may run code in it -------------


@pytest.fixture
def owners_allowed(world):
    with patch.object(settings.viewer, "code_figures_for_dashboard_owners", True):
        yield world


def test_with_the_flag_the_owner_of_a_copy_can_save_new_code(owners_allowed):
    world = owners_allowed
    copy_id = _viewer_copy(world, [_figure(STORED)])
    _save(world, world.viewer, copy_id, [_figure(NEW)])
    stored = world.db["dashboards"].find_one({"dashboard_id": copy_id})
    assert stored["stored_metadata"][0]["code_content"] == NEW


def test_with_the_flag_a_viewer_can_create_a_dashboard_with_new_code(owners_allowed):
    world = owners_allowed
    new_id = ObjectId()
    _save(world, world.viewer, new_id, [_figure(NEW)])
    assert world.db["dashboards"].find_one({"dashboard_id": new_id}) is not None


def test_with_the_flag_a_dashboard_of_someone_else_is_still_closed(owners_allowed):
    world = owners_allowed
    source = _project_dashboard(world, [_figure(STORED)])
    # The viewer has no say on it: not an owner, not an editor of the project.
    assert _status(world, world.viewer, source, [_figure(NEW)]) == 403


def test_with_the_flag_the_lock_still_refuses_the_owner(owners_allowed):
    world = owners_allowed
    copy_id = _viewer_copy(world, [_figure(STORED)])
    with patch.object(settings.viewer, "code_figures_locked", True):
        assert _status(world, world.viewer, copy_id, [_figure(NEW)]) == 403


def test_the_flag_does_not_reach_a_dashboard_of_another_project(owners_allowed):
    world = owners_allowed
    copy_id = ObjectId()
    world.db["dashboards"].insert_one(
        {
            "dashboard_id": copy_id,
            "project_id": ObjectId(),
            "permissions": {"owners": [{"_id": world.viewer.id}]},
        }
    )
    assert not code_figures.can_run_figure_code(
        world.viewer,
        world.project_id,
        world.db["dashboards"].find_one({"dashboard_id": copy_id}),
    )


def test_the_dashboard_fetch_says_whether_the_caller_may_run_code(world):
    copy_id = _viewer_copy(world, [_figure(STORED)])

    def fetched(user):
        with patch.object(dash_routes, "_overlay_version", create=True):
            out = asyncio.run(dash_routes.get_dashboard(dashboard_id=copy_id, current_user=user))
        return out["can_run_code"]

    assert fetched(world.viewer) is False
    assert fetched(world.editor) is True
    with patch.object(settings.viewer, "code_figures_for_dashboard_owners", True):
        assert fetched(world.viewer) is True
        with patch.object(settings.viewer, "code_figures_locked", True):
            assert fetched(world.viewer) is False
