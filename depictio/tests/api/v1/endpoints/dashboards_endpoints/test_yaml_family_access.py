"""Access control of the deprecated ``GET /dashboards/{id}/yaml/family`` route.

It must apply the same rule as ``GET /dashboards/{id}/yaml``: a signed-in user
who is neither a viewer of the project nor looking at a public project gets 403.
"""

import asyncio
import io
import zipfile
from unittest.mock import patch

import mongomock
import pytest
from bson import ObjectId
from fastapi import HTTPException

from depictio.api.v1.endpoints.dashboards_endpoints import routes as dash_routes
from depictio.models.models.base import PyObjectId
from depictio.models.models.users import UserBase


def _user(email: str) -> UserBase:
    u = UserBase(id=ObjectId(), email=email)
    u.is_admin = False
    u.is_anonymous = False
    return u


@pytest.fixture
def setup():
    database = mongomock.MongoClient()["depictio_test"]
    viewer = _user("viewer@example.com")
    outsider = _user("outsider@example.com")
    project_id = ObjectId()
    main_id = ObjectId()
    database["dashboards"].insert_one(
        {
            "dashboard_id": main_id,
            "title": "Main",
            "project_id": project_id,
            "is_main_tab": True,
            "components_metadata": [],
            "permissions": {"owners": [], "editors": [], "viewers": []},
        }
    )

    def allow(_project_id, user, _level):
        return user.email == viewer.email

    with (
        patch.object(dash_routes, "dashboards_collection", database["dashboards"]),
        patch.object(dash_routes, "projects_collection", database["projects"]),
        patch.object(dash_routes, "check_project_permission", allow),
    ):
        yield database, project_id, main_id, viewer, outsider


def _export(main_id, user):
    return asyncio.run(
        dash_routes.export_dashboard_family_as_yaml(PyObjectId(str(main_id)), current_user=user)
    )


def _set_project(database, project_id, is_public):
    database["projects"].insert_one({"_id": project_id, "name": "proj", "is_public": is_public})


def test_non_member_on_private_project_is_forbidden(setup):
    database, project_id, main_id, _viewer, outsider = setup
    _set_project(database, project_id, False)
    with pytest.raises(HTTPException) as exc:
        _export(main_id, outsider)
    assert exc.value.status_code == 403


def test_viewer_on_private_project_can_export(setup):
    database, project_id, main_id, viewer, _outsider = setup
    _set_project(database, project_id, False)
    resp = _export(main_id, viewer)
    assert resp.media_type == "application/zip"
    assert zipfile.ZipFile(io.BytesIO(resp.body)).namelist() == ["Main.yaml"]


def test_public_project_is_open_to_any_signed_in_user(setup):
    database, project_id, main_id, _viewer, outsider = setup
    _set_project(database, project_id, True)
    assert _export(main_id, outsider).media_type == "application/zip"


def test_projectless_private_dashboard_is_forbidden(setup):
    database, _project_id, main_id, _viewer, outsider = setup
    database["dashboards"].update_one({"dashboard_id": main_id}, {"$unset": {"project_id": ""}})
    with pytest.raises(HTTPException) as exc:
        _export(main_id, outsider)
    assert exc.value.status_code == 403
