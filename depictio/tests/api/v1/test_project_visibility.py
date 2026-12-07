"""Project visibility in three positions: Private, Instance, Public.

* **Private**: members only (``is_public`` off).
* **Instance**: every signed-in account (``is_public`` on).
* **Public**: anyone, without an account (``is_public`` and ``anonymous_read``).
  Behind sign-in it needs ``DEPICTIO_AUTH_ANONYMOUS_PUBLIC_PROJECTS_ENABLED``;
  its reader is the internal read-only principal of #1526 with the *public*
  scope: same routes, no network or host requirement, no exports.

Reuses the offline harness of ``test_internal_readonly_access`` (mongomock
swapped into every module, Redis a dict).
"""

from __future__ import annotations

from types import SimpleNamespace

import mongomock
import pytest
from bson import ObjectId

from depictio.api.v1 import internal_access
from depictio.api.v1.configs.config import settings
from depictio.api.v1.permissions import (
    ANONYMOUS_READ_FLAG,
    INTERNAL_READ_FLAG,
    INTERNAL_READER_ID_PREFIX,
    READER_SCOPE_INTERNAL,
    READER_SCOPE_PUBLIC,
    build_access_query,
    has_permission,
    is_internal_reader,
    reader_scope,
    resolve_effective_role,
)
from depictio.tests.api.v1.test_internal_readonly_access import (  # noqa: F401 - fixtures
    API,
    D_FLAG,
    D_PRIVATE,
    D_PUBLIC,
    D_STAR,
    INSIDE,
    OUTSIDE,
    OWNER_OID,
    P_FLAG,
    P_PRIVATE,
    P_PUBLIC,
    P_STAR,
    SESSION,
    STRANGER_OID,
    _client,
    _project,
    _request,
    app_db,
    as_user,
    feature,
)

P_ANON = ObjectId("646b0f3c1e4a2d7f8e5b8c05")
P_ANON_PRIVATE = ObjectId("646b0f3c1e4a2d7f8e5b8c06")
D_ANON = ObjectId("6824cb3b89d2b72169309706")
D_ANON_PRIVATE = ObjectId("6824cb3b89d2b72169309707")


def _public_reader():
    return SimpleNamespace(
        id=internal_access.reader_id(OUTSIDE, SESSION, READER_SCOPE_PUBLIC),
        is_admin=False,
        is_anonymous=True,
    )


def _internal_reader():
    return SimpleNamespace(
        id=internal_access.reader_id(INSIDE, SESSION, READER_SCOPE_INTERNAL),
        is_admin=False,
        is_anonymous=True,
    )


@pytest.fixture
def public_on(monkeypatch: pytest.MonkeyPatch, feature):  # noqa: F811
    monkeypatch.setattr(feature, "anonymous_public_projects_enabled", True)
    return feature


# ---------------------------------------------------------------------------
# 1. Identity and permissions
# ---------------------------------------------------------------------------


class TestScopes:
    def test_the_scope_is_a_byte_of_the_id(self):
        public = _public_reader().id
        internal = _internal_reader().id
        assert public.binary.startswith(INTERNAL_READER_ID_PREFIX)
        assert internal.binary.startswith(INTERNAL_READER_ID_PREFIX)
        assert reader_scope(public) == READER_SCOPE_PUBLIC
        assert reader_scope(str(internal)) == READER_SCOPE_INTERNAL
        assert reader_scope(OWNER_OID) is None
        # Both are "the reader": every guard keeping it out of writes holds.
        assert is_internal_reader(SimpleNamespace(id=public))
        # Same address and session, another scope: another id.
        assert internal_access.reader_id(INSIDE, SESSION, READER_SCOPE_PUBLIC) != internal


class TestPermissions:
    def _db(self):
        db = mongomock.MongoClient().db
        db.p.insert_many(
            [
                _project(_id=P_FLAG, **{INTERNAL_READ_FLAG: True}),
                _project(_id=P_PRIVATE),
                _project(_id=P_PUBLIC, is_public=True),
                _project(_id=P_ANON, is_public=True, **{ANONYMOUS_READ_FLAG: True}),
                # a stale flag on a private project opens nothing
                _project(_id=P_ANON_PRIVATE, **{ANONYMOUS_READ_FLAG: True}),
                _project(_id=P_STAR, permissions={"owners": [], "viewers": ["*"]}),
            ]
        )
        return db

    def _found(self, user):
        return {d["_id"] for d in self._db().p.find(build_access_query(user, "viewer"))}

    def test_public_reader_sees_nothing_while_the_switch_is_off(self, feature):  # noqa: F811
        assert self._found(_public_reader()) == set()

    def test_public_reader_sees_only_public_projects(self, public_on):
        assert self._found(_public_reader()) == {P_ANON}

    def test_internal_reader_sees_its_projects_and_the_public_ones(self, public_on):
        assert self._found(_internal_reader()) == {P_FLAG, P_ANON}

    def test_internal_reader_without_the_switch_is_unchanged(self, feature):  # noqa: F811
        assert self._found(_internal_reader()) == {P_FLAG}

    @pytest.mark.parametrize(
        "doc, public_role, internal_role",
        [
            (_project(is_public=True, **{ANONYMOUS_READ_FLAG: True}), "viewer", "viewer"),
            (_project(**{ANONYMOUS_READ_FLAG: True}), None, None),
            (_project(is_public=True), None, None),
            (_project(**{INTERNAL_READ_FLAG: True}), None, "viewer"),
            (_project(is_public=True, **{ANONYMOUS_READ_FLAG: "true"}), None, None),
        ],
    )
    def test_role(self, public_on, doc, public_role, internal_role):
        assert resolve_effective_role(doc, _public_reader()) == public_role
        assert resolve_effective_role(doc, _internal_reader()) == internal_role
        assert has_permission(doc, _public_reader(), "editor") is False

    @pytest.mark.parametrize("level", ["editor", "owner"])
    def test_nothing_above_viewer(self, public_on, level):
        found = list(self._db().p.find(build_access_query(_public_reader(), level)))
        assert found == []

    @pytest.mark.parametrize("mode", ["public_mode", "single_user_mode"])
    def test_the_switch_means_nothing_in_public_or_single_user_mode(
        self, public_on, monkeypatch, mode
    ):
        monkeypatch.setattr(public_on, mode, True)
        assert self._found(_public_reader()) == set()


class TestRequestScope:
    def test_an_outside_request_becomes_the_public_reader(self, public_on, monkeypatch):
        request = _request(OUTSIDE)
        monkeypatch.setattr(internal_access, "route_admits_reader", lambda r, s="": True)
        reader = internal_access.reader_for_request(request)
        assert reader is not None and reader.reader_scope == READER_SCOPE_PUBLIC
        assert reader_scope(reader) == READER_SCOPE_PUBLIC
        # whatever host name it used: the public projects are the internet's
        any_host = _request(OUTSIDE, {"Host": "depictio.example.org"})
        assert internal_access.reader_for_request(any_host) is not None

    def test_an_inside_request_stays_internal(self, public_on, monkeypatch):
        monkeypatch.setattr(internal_access, "route_admits_reader", lambda r, s="": True)
        reader = internal_access.reader_for_request(_request(INSIDE))
        assert reader is not None and reader.reader_scope == READER_SCOPE_INTERNAL

    def test_switch_off_refuses_outside(self, feature, monkeypatch):  # noqa: F811
        monkeypatch.setattr(internal_access, "route_admits_reader", lambda r, s="": True)
        assert internal_access.reader_for_request(_request(OUTSIDE)) is None

    @pytest.mark.parametrize("site", ["cross-site", "same-site"])
    def test_a_page_on_another_site_is_refused(self, public_on, monkeypatch, site):
        monkeypatch.setattr(internal_access, "route_admits_reader", lambda r, s="": True)
        request = _request(OUTSIDE, {"Sec-Fetch-Site": site})
        assert internal_access.reader_for_request(request) is None

    def test_the_internal_path_is_not_weakened(self, public_on, monkeypatch):
        # Internal access off: an inside request is only ever the public reader.
        monkeypatch.setattr(public_on, "internal_anonymous_enabled", False)
        monkeypatch.setattr(internal_access, "route_admits_reader", lambda r, s="": True)
        reader = internal_access.reader_for_request(_request(INSIDE))
        assert reader is not None and reader.reader_scope == READER_SCOPE_PUBLIC

    def test_rate_scope_is_its_own_bucket(self, public_on, monkeypatch):
        monkeypatch.setattr(internal_access, "route_admits_reader", lambda r, s="": True)
        reader = internal_access.reader_for_request(_request(OUTSIDE))
        assert internal_access.reader_rate_scope(reader) == f"public-ip:{OUTSIDE}"


# ---------------------------------------------------------------------------
# 2. The API, end to end
# ---------------------------------------------------------------------------


@pytest.fixture
def vis_db(app_db, public_on):  # noqa: F811
    perms = {
        "owners": [{"_id": OWNER_OID, "email": "owner@example.com", "is_admin": False}],
        "editors": [],
        "viewers": [],
    }
    app_db.projects.insert_many(
        [
            {
                "_id": P_ANON,
                "name": "Anyone",
                "is_public": True,
                ANONYMOUS_READ_FLAG: True,
                "permissions": perms,
                "workflows": [],
                "data_collections": [],
            },
            {
                "_id": P_ANON_PRIVATE,
                "name": "Stale flag",
                "is_public": False,
                ANONYMOUS_READ_FLAG: True,
                "permissions": perms,
                "workflows": [],
                "data_collections": [],
            },
        ]
    )

    def dash(oid, project, title, **extra):
        return {
            "_id": oid,
            "dashboard_id": oid,
            "project_id": project,
            "title": title,
            "is_main_tab": True,
            "permissions": perms,
            "stored_metadata": [],
            "left_panel_layout_data": [],
            "right_panel_layout_data": [],
            "version": 1,
            "last_saved_ts": "2026-01-01 00:00:00",
            **extra,
        }

    app_db.dashboards.insert_many(
        [
            dash(D_ANON, P_ANON, "Anyone dashboard", is_public=True),
            dash(D_ANON_PRIVATE, P_ANON_PRIVATE, "Stale dashboard"),
        ]
    )
    return app_db


def _project_ids(resp) -> set[str]:
    assert resp.status_code == 200, resp.text
    return {p.get("_id") or p.get("id") for p in resp.json()}


class TestInternetReader:
    def test_lists_only_public_projects(self, vis_db):
        client = _client(OUTSIDE)
        assert _project_ids(client.get(f"{API}/projects/get/all")) == {str(P_ANON)}
        resp = client.get(f"{API}/dashboards/list", params={"include_child_tabs": True})
        assert resp.status_code == 200, resp.text
        assert {d["dashboard_id"] for d in resp.json()} == {str(D_ANON)}

    def test_opens_a_public_dashboard(self, vis_db):
        resp = _client(OUTSIDE).get(f"{API}/dashboards/get/{D_ANON}")
        assert resp.status_code == 200, resp.text

    @pytest.mark.parametrize("dashboard", [D_PUBLIC, D_FLAG, D_PRIVATE, D_STAR, D_ANON_PRIVATE])
    def test_instance_internal_and_private_dashboards_are_refused(self, vis_db, dashboard):
        resp = _client(OUTSIDE).get(f"{API}/dashboards/get/{dashboard}")
        assert resp.status_code == 403

    def test_switch_off_means_401(self, vis_db, monkeypatch):
        monkeypatch.setattr(settings.auth, "anonymous_public_projects_enabled", False)
        assert _client(OUTSIDE).get(f"{API}/projects/get/all").status_code == 401

    def test_a_cross_site_page_gets_401(self, vis_db):
        client = _client(OUTSIDE, Sec_Fetch_Site="cross-site")
        assert client.get(f"{API}/projects/get/all").status_code == 401

    @pytest.mark.parametrize(
        "method, path, body",
        [
            ("post", f"/dashboards/save/{D_ANON}", {}),
            ("post", f"/dashboards/edit/{D_ANON}", {"title": "x"}),
            ("delete", f"/dashboards/delete/{D_ANON}", None),
            ("put", f"/dashboards/annotations/{D_ANON}", {}),
            ("post", "/projects/create", {}),
            ("put", f"/projects/{P_ANON}/visibility", {"visibility": "private"}),
            ("post", f"/projects/toggle_public_private/{P_ANON}?is_public=false", None),
            ("post", "/comments/threads", {}),
            ("post", "/auth/me/tokens", {"name": "x"}),
            ("get", "/auth/me", None),
            ("get", "/auth/list", None),
            ("get", f"/dashboards/{D_ANON}/json", None),
            # exports: never for the internet reader, whatever the switches
            ("get", f"/serverless/export-static/{D_ANON}/preflight", None),
            ("post", f"/serverless/export-static/{D_ANON}", None),
            ("post", f"/dashboards/notebook_export/{D_ANON}", {}),
        ],
    )
    def test_writes_and_exports_stay_401(self, vis_db, monkeypatch, method, path, body):
        monkeypatch.setattr(settings.auth, "internal_anonymous_exports_enabled", True)
        client = _client(OUTSIDE, X_Depictio_Internal_Session=SESSION)
        kwargs = {"json": body} if body is not None else {}
        resp = client.request(method.upper(), API + path, **kwargs)
        assert resp.status_code == 401, (path, resp.status_code, resp.text[:200])
        assert vis_db.projects.find_one({"_id": P_ANON})["is_public"] is True


class TestInternalReaderWithPublicProjects:
    def test_sees_both_sets(self, vis_db):
        ids = _project_ids(_client(INSIDE).get(f"{API}/projects/get/all"))
        assert ids == {str(P_FLAG), str(P_ANON)}

    def test_without_the_switch_only_its_own(self, vis_db, monkeypatch):
        monkeypatch.setattr(settings.auth, "anonymous_public_projects_enabled", False)
        ids = _project_ids(_client(INSIDE).get(f"{API}/projects/get/all"))
        assert ids == {str(P_FLAG)}


class TestOffer:
    def test_auth_status_offers_public_browsing(self, vis_db):
        body = _client(OUTSIDE).get(f"{API}/auth/me/optional").json()
        assert body["internal_readonly"] == {"available": True, "exports": False, "scope": "public"}

    def test_not_offered_without_a_public_project(self, vis_db):
        vis_db.projects.update_many({}, {"$set": {ANONYMOUS_READ_FLAG: False}})
        body = _client(OUTSIDE).get(f"{API}/auth/me/optional").json()
        assert body["internal_readonly"]["available"] is False

    def test_internal_offer_counts_public_projects(self, vis_db):
        vis_db.projects.update_many({}, {"$set": {INTERNAL_READ_FLAG: False}})
        body = _client(INSIDE).get(f"{API}/auth/me/optional").json()
        assert body["internal_readonly"]["available"] is True
        assert body["internal_readonly"]["scope"] == "internal"

    def test_server_info_feature(self, vis_db, monkeypatch):
        features = _client(OUTSIDE).get(f"{API}/utils/server-info").json()["features"]
        assert features["anonymous_public_projects"] is True
        monkeypatch.setattr(settings.auth, "anonymous_public_projects_enabled", False)
        features = _client(OUTSIDE).get(f"{API}/utils/server-info").json()["features"]
        assert features["anonymous_public_projects"] is False


# ---------------------------------------------------------------------------
# 3. The owner's control: PUT /projects/{id}/visibility
# ---------------------------------------------------------------------------


class TestVisibilityRoute:
    URL = API + "/projects/{p}/visibility"

    def _put(self, project, visibility, **extra):
        return _client(OUTSIDE).put(
            self.URL.format(p=project), json={"visibility": visibility, **extra}
        )

    def _state(self, db, project):
        doc = db.projects.find_one({"_id": project})
        return doc.get("is_public"), doc.get(ANONYMOUS_READ_FLAG)

    def test_owner_moves_through_the_three_positions(self, vis_db, as_user):  # noqa: F811
        as_user(OWNER_OID)
        resp = self._put(P_PRIVATE, "instance")
        assert resp.status_code == 200, resp.text
        assert resp.json()["visibility"] == "instance"
        assert self._state(vis_db, P_PRIVATE) == (True, False)
        # Up to Public: the acknowledgement is required.
        assert self._put(P_PRIVATE, "public").status_code == 422
        assert self._state(vis_db, P_PRIVATE) == (True, False)
        assert self._put(P_PRIVATE, "public", acknowledged=True).status_code == 200
        assert self._state(vis_db, P_PRIVATE) == (True, True)
        # Now readable by the internet reader.
        ids = _project_ids(_client(OUTSIDE).get(f"{API}/projects/get/all"))
        assert str(P_PRIVATE) in ids
        # Down is immediate, no acknowledgement.
        assert self._put(P_PRIVATE, "instance").status_code == 200
        assert self._state(vis_db, P_PRIVATE) == (True, False)
        assert self._put(P_PRIVATE, "private").status_code == 200
        assert self._state(vis_db, P_PRIVATE) == (False, False)

    def test_dashboards_follow(self, vis_db, as_user):  # noqa: F811
        as_user(OWNER_OID)
        assert self._put(P_PRIVATE, "instance").status_code == 200
        assert vis_db.dashboards.find_one({"_id": D_PRIVATE})["is_public"] is True
        assert self._put(P_PRIVATE, "private").status_code == 200
        assert vis_db.dashboards.find_one({"_id": D_PRIVATE})["is_public"] is False

    def test_public_needs_the_instance_switch(self, vis_db, as_user, monkeypatch):  # noqa: F811
        monkeypatch.setattr(settings.auth, "anonymous_public_projects_enabled", False)
        as_user(OWNER_OID)
        assert self._put(P_PRIVATE, "public", acknowledged=True).status_code == 404
        assert self._state(vis_db, P_PRIVATE) == (False, None)
        # Going down always works, so an owner can close a project once opened.
        assert self._put(P_ANON, "instance").status_code == 200
        assert self._state(vis_db, P_ANON) == (True, False)

    def test_others_are_refused(self, vis_db, as_user):  # noqa: F811
        as_user(STRANGER_OID)
        # A viewer of a "*"-shared project sees it but may not change it.
        resp = self._put(P_STAR, "public", acknowledged=True)
        assert resp.status_code == 403
        assert self._state(vis_db, P_STAR) == (False, None)

    @pytest.mark.parametrize("value", ["everyone", "PUBLIC", "", None, 1])
    def test_an_invalid_value_is_422(self, vis_db, as_user, value):  # noqa: F811
        as_user(OWNER_OID)
        assert self._put(P_PRIVATE, value).status_code == 422
        assert self._state(vis_db, P_PRIVATE) == (False, None)

    def test_a_locked_project_refuses_its_owner_not_an_admin(
        self,
        vis_db,
        as_user,  # noqa: F811
        monkeypatch,
    ):
        from depictio.api.v1.endpoints.projects_endpoints import publish_lock

        # The lock helper reads its own handle on the database.
        ns = SimpleNamespace(projects_collection=vis_db.projects)
        monkeypatch.setattr(publish_lock, "_db", lambda: ns)
        vis_db.projects.update_one(
            {"_id": P_PRIVATE},
            {"$set": {"published_lock": {"reason": "release", "dashboard_ids": []}}},
        )
        as_user(OWNER_OID)
        assert self._put(P_PRIVATE, "instance").status_code == 409
        assert self._state(vis_db, P_PRIVATE) == (False, None)
        as_user(STRANGER_OID, admin=True)
        assert self._put(P_PRIVATE, "public", acknowledged=True).status_code == 200
        assert self._state(vis_db, P_PRIVATE) == (True, True)

    def test_anonymous_gets_401(self, vis_db):
        resp = _client(INSIDE).put(self.URL.format(p=P_FLAG), json={"visibility": "public"})
        assert resp.status_code == 401

    def test_the_old_toggle_closes_public_when_going_private(self, vis_db, as_user):  # noqa: F811
        as_user(OWNER_OID)
        url = f"{API}/projects/toggle_public_private/{P_ANON}"
        assert _client(OUTSIDE).post(url, params={"is_public": "false"}).status_code == 200
        assert self._state(vis_db, P_ANON) == (False, False)
        assert _client(OUTSIDE).post(url, params={"is_public": "true"}).status_code == 200
        assert self._state(vis_db, P_ANON) == (True, False)

    def test_create_and_update_payloads_cannot_set_it(self):
        from depictio.api.v1.endpoints.projects_endpoints.provenance import (
            stamp_new_project,
            strip_server_owned_fields,
        )

        assert ANONYMOUS_READ_FLAG not in strip_server_owned_fields({ANONYMOUS_READ_FLAG: True})
        assert ANONYMOUS_READ_FLAG not in stamp_new_project({ANONYMOUS_READ_FLAG: True})

    def test_the_project_model_defaults_to_none(self):
        from depictio.models.models.projects import Project

        project = Project(name="x", permissions={"owners": [], "editors": [], "viewers": []})
        assert project.anonymous_read is None


class TestPublicMode:
    """A public-mode instance: Public is plain ``is_public``, Instance is refused."""

    @pytest.fixture
    def public_mode(self, vis_db, monkeypatch):
        monkeypatch.setattr(settings.auth, "public_mode", True)
        monkeypatch.setattr(settings.auth, "anonymous_public_projects_enabled", False)
        return vis_db

    def test_instance_is_refused(self, public_mode, as_user):  # noqa: F811
        as_user(OWNER_OID)
        resp = _client(OUTSIDE).put(
            f"{API}/projects/{P_PRIVATE}/visibility", json={"visibility": "instance"}
        )
        assert resp.status_code == 409
        assert public_mode.projects.find_one({"_id": P_PRIVATE})["is_public"] is False

    def test_public_needs_no_switch(self, public_mode, as_user):  # noqa: F811
        as_user(OWNER_OID)
        url = f"{API}/projects/{P_PRIVATE}/visibility"
        assert _client(OUTSIDE).put(url, json={"visibility": "public"}).status_code == 422
        resp = _client(OUTSIDE).put(url, json={"visibility": "public", "acknowledged": True})
        assert resp.status_code == 200, resp.text
        doc = public_mode.projects.find_one({"_id": P_PRIVATE})
        assert doc["is_public"] is True and doc[ANONYMOUS_READ_FLAG] is True

    def test_an_existing_public_project_already_reads_as_public(self, public_mode):
        from depictio.api.v1.endpoints.projects_endpoints.routes import project_visibility

        assert project_visibility({"is_public": True}) == "public"
        assert project_visibility({"is_public": False, ANONYMOUS_READ_FLAG: True}) == "private"
