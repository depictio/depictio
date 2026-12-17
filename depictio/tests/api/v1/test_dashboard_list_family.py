"""`/dashboards/list?family_of=<tab>`: one tab family, under the same access rules.

The viewer's tab list asks for the family only; the full listing grows with the
instance. These run `load_dashboards_from_db` against mongomock collections.
"""

from unittest.mock import MagicMock, patch

import mongomock
import pytest
from bson import ObjectId

from depictio.api.v1.endpoints.dashboards_endpoints import core_functions

PUBLIC_PROJECT = ObjectId()
PRIVATE_PROJECT = ObjectId()
MAIN = ObjectId()
CHILD_A = ObjectId()
CHILD_B = ObjectId()
OTHER_MAIN = ObjectId()
OTHER_CHILD = ObjectId()
PRIVATE_MAIN = ObjectId()


def _dash(dashboard_id, project_id, title, parent=None):
    doc = {
        "_id": dashboard_id,
        "dashboard_id": dashboard_id,
        "title": title,
        "project_id": project_id,
        "is_main_tab": parent is None,
    }
    if parent is not None:
        doc["parent_dashboard_id"] = parent
    return doc


@pytest.fixture
def listing():
    client = mongomock.MongoClient()
    db = client["t"]
    db.projects.insert_many(
        [{"_id": PUBLIC_PROJECT, "is_public": True}, {"_id": PRIVATE_PROJECT, "is_public": False}]
    )
    db.dashboards.insert_many(
        [
            _dash(MAIN, PUBLIC_PROJECT, "Main"),
            _dash(CHILD_A, PUBLIC_PROJECT, "Child A", parent=MAIN),
            _dash(CHILD_B, PUBLIC_PROJECT, "Child B", parent=MAIN),
            _dash(OTHER_MAIN, PUBLIC_PROJECT, "Other"),
            _dash(OTHER_CHILD, PUBLIC_PROJECT, "Other child", parent=OTHER_MAIN),
            _dash(PRIVATE_MAIN, PRIVATE_PROJECT, "Private"),
        ]
    )
    settings = MagicMock()
    settings.auth.is_single_user_mode = False
    anonymous = MagicMock(is_anonymous=True, is_admin=False)

    def run(**kwargs):
        with (
            patch.object(core_functions, "projects_collection", db.projects),
            patch.object(core_functions, "dashboards_collection", db.dashboards),
            patch.object(core_functions, "is_internal_reader", return_value=False),
            patch.object(core_functions, "is_internal_reader_id", return_value=False),
            patch("depictio.api.v1.configs.config.settings", settings),
        ):
            result = core_functions.load_dashboards_from_db(
                owner=str(ObjectId()), user=anonymous, include_child_tabs=True, **kwargs
            )
        return sorted(d["title"] for d in result["dashboards"])

    return run


def test_without_family_lists_everything_reachable(listing):
    assert listing() == ["Child A", "Child B", "Main", "Other", "Other child"]


@pytest.mark.parametrize("tab", [MAIN, CHILD_A, CHILD_B])
def test_family_of_any_tab_lists_its_family_only(listing, tab):
    assert listing(family_of=tab) == ["Child A", "Child B", "Main"]


def test_family_of_unknown_tab_is_empty(listing):
    assert listing(family_of=ObjectId()) == []


def test_family_of_keeps_project_access(listing):
    # The family exists, but its project is out of the caller's reach.
    assert listing(family_of=PRIVATE_MAIN) == []
