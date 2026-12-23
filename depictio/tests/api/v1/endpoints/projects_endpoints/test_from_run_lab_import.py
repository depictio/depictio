"""Creating a project from files copied from a lab data platform."""

from types import SimpleNamespace

import pytest
from bson import ObjectId
from fastapi import HTTPException

from depictio.api.v1 import db, remote_fetch
from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.projects_endpoints import from_run
from depictio.api.v1.services.lab_data import store
from depictio.models.s3_access import S3AccessRefused
from depictio.models.timestamps import utc_now_naive
from depictio.tests.api.v1.endpoints.projects_endpoints.test_from_run_inline_template import (
    _megatest_template,
    _user,
    dispatch,  # noqa: F401
    mock_db,  # noqa: F401
    server_context,  # noqa: F401
)
from depictio.tests.cli.s3_stubs import MEGATEST_TREE, install_s3_listing

IMPORT_ID = "a" * 32
LOCATION = f"s3://{settings.s3.bucket}/lab-imports/{IMPORT_ID}/files/"


@pytest.fixture
def copied(monkeypatch, mock_db, dispatch):  # noqa: F811
    owner = _user()
    monkeypatch.setattr(db, "lab_imports_collection", mock_db["lab_imports"])
    monkeypatch.setattr(db, "projects_collection", mock_db["projects"])
    monkeypatch.setattr(db, "users_collection", mock_db["users"])
    monkeypatch.setattr(store, "get_user_group_ids", lambda _uid: [])
    monkeypatch.setattr(remote_fetch, "is_server_context", lambda: True)
    install_s3_listing(monkeypatch, MEGATEST_TREE, key_prefix=f"lab-imports/{IMPORT_ID}/files/")
    now = utc_now_naive()
    mock_db["lab_imports"].insert_one(
        {
            "_id": IMPORT_ID,
            "owner_id": ObjectId(str(owner.id)),
            "project_ids": [],
            "status": "ready",
            "files": [],
            "created_at": now,
            "updated_at": now,
        }
    )
    return SimpleNamespace(owner=owner, db=mock_db)


def _create(user, **kwargs):
    return from_run._create_project_from_run(
        data_root=LOCATION,
        template_id=None,
        template=_megatest_template(),
        current_user=user,
        project_name="From the lab",
        **kwargs,
    )


def test_the_project_is_attached_to_its_import(copied):
    _create(copied.owner)
    project = copied.db["projects"].find_one({"name": "From the lab"})
    record = copied.db["lab_imports"].find_one({"_id": IMPORT_ID})
    assert record["project_ids"] == [project["_id"]]
    assert not project.get("is_public")


def test_a_project_of_lab_data_cannot_start_public(copied):
    with pytest.raises(HTTPException) as refused:
        _create(copied.owner, is_public=True)
    assert refused.value.status_code == 422
    assert copied.db["projects"].count_documents({}) == 0


def test_another_user_cannot_build_on_the_copy(copied):
    with pytest.raises(S3AccessRefused):
        _create(_user())
    assert copied.db["projects"].count_documents({}) == 0
    assert copied.db["lab_imports"].find_one({"_id": IMPORT_ID})["project_ids"] == []
