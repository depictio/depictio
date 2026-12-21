"""Anonymous read-only access from internal networks (#1526).

On an instance behind single sign-on, a token-less visitor whose address is in
``DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_NETWORKS`` reads the projects whose
owner opted in (``Project.internal_anonymous_read``), and nothing else.

Three layers are checked here, each failing closed:

* the client address (trusted proxies, spoofed headers, malformed headers);
* the principal's permissions (flagged projects only: never ``is_public``,
  never ``"*"``, never a write, never another project);
* the route allowlist (every other route still answers a token-less request
  with 401), and the exports (per-address limits, jobs bound to the visitor).

Everything runs offline: Mongo is mongomock swapped into every module that
holds a collection, Redis a dict, Celery a recorder.
"""

from __future__ import annotations

import importlib
import os
import sys
from types import SimpleNamespace
from typing import Any

import mongomock
import pymongo
import pytest
from bson import ObjectId
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.requests import Request

from depictio.api.v1 import internal_access
from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.settings_models import AuthConfig
from depictio.api.v1.permissions import (
    INTERNAL_READ_FLAG,
    INTERNAL_READER_ID_PREFIX,
    build_access_query,
    has_permission,
    is_internal_reader,
    is_internal_reader_id,
    resolve_effective_role,
)

INTERNAL_NET = "10.0.0.0/8"
PROXY_NET = "172.16.5.0/24"
INSIDE = "10.1.2.3"
INSIDE_2 = "10.9.9.9"
#: The Host TestClient sends; the fixture's required ..._ALLOWED_HOSTS entry.
TEST_HOST = "testserver"
OUTSIDE = "203.0.113.5"
PROXY = "172.16.5.7"
SESSION = "a" * 32
SESSION_2 = "b" * 32

OWNER_OID = ObjectId("507f1f77bcf86cd799439011")
STRANGER_OID = ObjectId("507f1f77bcf86cd799439022")

P_FLAG = ObjectId("646b0f3c1e4a2d7f8e5b8c01")
P_PRIVATE = ObjectId("646b0f3c1e4a2d7f8e5b8c02")
P_PUBLIC = ObjectId("646b0f3c1e4a2d7f8e5b8c03")
P_STAR = ObjectId("646b0f3c1e4a2d7f8e5b8c04")
D_FLAG = ObjectId("6824cb3b89d2b72169309701")
D_FLAG_CHILD = ObjectId("6824cb3b89d2b72169309702")
D_PRIVATE = ObjectId("6824cb3b89d2b72169309703")
D_PUBLIC = ObjectId("6824cb3b89d2b72169309704")
D_STAR = ObjectId("6824cb3b89d2b72169309705")
WF_FLAG = ObjectId("6824cb3b89d2b72169309801")
WF_PRIVATE = ObjectId("6824cb3b89d2b72169309802")
DC_FLAG = ObjectId("6824cb3b89d2b72169309901")
DC_PRIVATE = ObjectId("6824cb3b89d2b72169309902")

UNFLAGGED_DASHBOARDS = [D_PRIVATE, D_PUBLIC, D_STAR]
COMPONENT = "0b5a3f4e-6d1c-4f7a-9e2b-3c4d5e6f7a8b"


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@pytest.fixture
def feature(monkeypatch: pytest.MonkeyPatch):
    """Internal read-only access on, multi-user mode, no exports."""
    auth = settings.auth
    monkeypatch.setattr(auth, "internal_anonymous_enabled", True)
    monkeypatch.setattr(auth, "internal_anonymous_allowed_networks", [INTERNAL_NET])
    monkeypatch.setattr(auth, "internal_anonymous_trusted_proxies", [PROXY_NET])
    monkeypatch.setattr(auth, "internal_anonymous_exports_enabled", False)
    # Required: TestClient addresses the app as "testserver", and so does
    # _request below unless a test names another host.
    monkeypatch.setattr(auth, "internal_anonymous_allowed_hosts", [TEST_HOST])
    monkeypatch.setattr(auth, "public_mode", False)
    monkeypatch.setattr(auth, "unauthenticated_mode", False)
    monkeypatch.setattr(auth, "single_user_mode", False)
    return auth


def _request(peer: str | None, headers: dict[str, str] | list | None = None) -> Request:
    if isinstance(headers, list):
        raw = [(k.lower().encode(), v.encode()) for k, v in headers]
    else:
        raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    if not any(name == b"host" for name, _ in raw):
        raw.append((b"host", TEST_HOST.encode()))
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": raw,
        "client": (peer, 1234) if peer is not None else None,
        "query_string": b"",
    }
    return Request(scope)


# ---------------------------------------------------------------------------
# 1. Settings validation
# ---------------------------------------------------------------------------


class TestSettings:
    def test_off_by_default(self):
        auth = AuthConfig()
        assert auth.internal_anonymous_enabled is False
        assert auth.internal_anonymous_exports_enabled is False
        assert auth.internal_anonymous_allowed_networks == []
        assert auth.internal_anonymous_trusted_proxies == []

    def test_comma_separated_networks_are_parsed(self):
        auth = AuthConfig(internal_anonymous_allowed_networks="10.0.0.0/8, 192.168.1.7")
        assert auth.internal_anonymous_allowed_networks == ["10.0.0.0/8", "192.168.1.7/32"]

    @pytest.mark.parametrize("value", ["0.0.0.0/0", "::/0", "10.0.0.0/8,0.0.0.0/0"])
    def test_a_range_covering_everything_is_refused(self, value):
        with pytest.raises(ValueError, match="covers every address"):
            AuthConfig(internal_anonymous_allowed_networks=value)
        with pytest.raises(ValueError, match="covers every address"):
            AuthConfig(internal_anonymous_trusted_proxies=value)

    def test_a_malformed_network_stops_the_server(self):
        with pytest.raises(ValueError, match="Not a network"):
            AuthConfig(internal_anonymous_allowed_networks="10.0.0.0/8,intranet")

    def test_env_vars(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ENABLED", "true")
        monkeypatch.setenv("DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_NETWORKS", "10.0.0.0/8")
        monkeypatch.setenv("DEPICTIO_AUTH_INTERNAL_ANONYMOUS_TRUSTED_PROXIES", '["172.16.5.0/24"]')
        monkeypatch.setenv("DEPICTIO_AUTH_INTERNAL_ANONYMOUS_EXPORTS_ENABLED", "true")
        auth = AuthConfig()
        assert auth.internal_anonymous_enabled is True
        assert auth.internal_anonymous_allowed_networks == ["10.0.0.0/8"]
        assert auth.internal_anonymous_trusted_proxies == ["172.16.5.0/24"]
        assert auth.internal_anonymous_exports_enabled is True


# ---------------------------------------------------------------------------
# 2. Client address
# ---------------------------------------------------------------------------


class TestClientAddress:
    def test_untrusted_peer_is_its_own_address(self, feature):
        assert internal_access.resolve_client_ip(_request(INSIDE)) == INSIDE

    @pytest.mark.parametrize(
        "headers",
        [
            {"X-Forwarded-For": INSIDE},
            {"X-Real-IP": INSIDE},
            {"X-Forwarded-For": f"{INSIDE}, {INSIDE_2}", "X-Real-IP": INSIDE},
        ],
    )
    def test_spoofed_headers_from_an_untrusted_peer_are_ignored(self, feature, headers):
        request = _request(OUTSIDE, headers)
        assert internal_access.resolve_client_ip(request) == OUTSIDE
        assert internal_access.client_ip_if_internal(request) is None

    def test_spoofed_headers_from_an_internal_untrusted_peer_cannot_borrow_an_address(
        self, feature
    ):
        # An internal client forging another address still is itself, and a
        # forwarding header from a peer nobody trusts admits nobody.
        request = _request(INSIDE, {"X-Forwarded-For": OUTSIDE, "X-Real-IP": OUTSIDE})
        assert internal_access.resolve_client_ip(request) == INSIDE
        assert internal_access.client_ip_if_internal(request) is None

    @pytest.mark.parametrize(
        "headers",
        [
            {"X-Forwarded-For": OUTSIDE},
            {"X-Real-IP": OUTSIDE},
            {"Forwarded": f"for={OUTSIDE}"},
            {"X-Forwarded-For": OUTSIDE, "X-Real-IP": OUTSIDE},
        ],
    )
    def test_an_untrusted_relay_inside_the_allowed_range_admits_nobody(
        self, feature, monkeypatch, headers
    ):
        # The bundled nginx (a pod address inside 10.0.0.0/8) in front of the
        # API, with the trusted proxies left out: every visitor from the
        # internet reaches the API from that pod. Judged by the pod's address
        # they would all be internal readers.
        monkeypatch.setattr(feature, "internal_anonymous_trusted_proxies", [])
        nginx_pod = "10.244.1.5"
        request = _request(nginx_pod, headers)
        assert internal_access.resolve_client_ip(request) == nginx_pod
        assert internal_access.client_ip_if_internal(request) is None
        # Without a forwarding header, the peer is the visitor, as before.
        assert internal_access.client_ip_if_internal(_request(nginx_pod)) == nginx_pod
        # Listed as a trusted proxy, it names the visitor, who is judged.
        monkeypatch.setattr(feature, "internal_anonymous_trusted_proxies", ["10.244.0.0/16"])
        assert internal_access.client_ip_if_internal(request) is None  # OUTSIDE
        relayed = _request(nginx_pod, {"X-Forwarded-For": INSIDE})
        assert internal_access.client_ip_if_internal(relayed) == INSIDE

    @pytest.mark.parametrize(
        "site, admitted",
        [("same-origin", True), ("none", True), (None, True), ("cross-site", False)]
        + [("same-site", False), ("CROSS-SITE", False)],
    )
    def test_a_page_on_another_site_never_reads_through_the_browser(self, feature, site, admitted):
        # The reader needs no credential: under a relaxed CORS policy
        # (``*``, credentials off) any page an internal browser opens could
        # read it. The browser says who made the request.
        request = _request(INSIDE, {"Sec-Fetch-Site": site} if site else {})
        assert (internal_access.client_ip_if_internal(request) == INSIDE) is admitted

    def test_trusted_proxy_forwards_the_client(self, feature):
        request = _request(PROXY, {"X-Forwarded-For": INSIDE})
        assert internal_access.resolve_client_ip(request) == INSIDE
        assert internal_access.client_ip_if_internal(request) == INSIDE

    def test_trusted_proxy_forwarding_an_outside_client_is_refused(self, feature):
        request = _request(PROXY, {"X-Forwarded-For": OUTSIDE})
        assert internal_access.resolve_client_ip(request) == OUTSIDE
        assert internal_access.client_ip_if_internal(request) is None

    def test_left_of_the_first_untrusted_hop_is_the_clients_own_word(self, feature):
        # The client wrote "10.1.2.3" itself; the proxy appended what it saw.
        request = _request(PROXY, {"X-Forwarded-For": f"{INSIDE}, {OUTSIDE}"})
        assert internal_access.resolve_client_ip(request) == OUTSIDE
        assert internal_access.client_ip_if_internal(request) is None

    def test_chained_trusted_proxies_are_skipped(self, feature):
        request = _request(PROXY, {"X-Forwarded-For": f"{OUTSIDE}, {INSIDE}, 172.16.5.9"})
        assert internal_access.resolve_client_ip(request) == INSIDE

    def test_several_forwarded_headers_are_one_list(self, feature):
        request = _request(PROXY, [("X-Forwarded-For", OUTSIDE), ("X-Forwarded-For", INSIDE)])
        assert internal_access.resolve_client_ip(request) == INSIDE

    def test_x_real_ip_from_a_trusted_proxy(self, feature):
        assert internal_access.resolve_client_ip(_request(PROXY, {"X-Real-IP": INSIDE})) == INSIDE

    @pytest.mark.parametrize(
        "headers",
        [
            {"X-Forwarded-For": "not-an-ip"},
            {"X-Forwarded-For": f"{INSIDE}, "},
            {"X-Forwarded-For": f"{INSIDE}:8080"},
            {"X-Real-IP": "intranet"},
        ],
    )
    def test_malformed_forwarded_headers_refuse(self, feature, headers):
        request = _request(PROXY, headers)
        assert internal_access.resolve_client_ip(request) is None
        assert internal_access.client_ip_if_internal(request) is None

    def test_proxy_without_headers_is_itself(self, feature):
        assert internal_access.resolve_client_ip(_request(PROXY)) == PROXY

    def test_a_proxy_is_never_the_visitor_even_inside_the_allowed_range(self, feature, monkeypatch):
        # Cluster proxies living inside the allowed range must not admit
        # whatever they relay without saying for whom.
        monkeypatch.setattr(feature, "internal_anonymous_trusted_proxies", ["10.1.2.0/24"])
        assert internal_access.client_ip_if_internal(_request(INSIDE)) is None
        all_trusted = _request(INSIDE, {"X-Forwarded-For": "10.1.2.9, 10.1.2.8"})
        assert internal_access.client_ip_if_internal(all_trusted) is None
        relayed = _request(INSIDE, {"X-Forwarded-For": INSIDE_2})
        assert internal_access.client_ip_if_internal(relayed) == INSIDE_2

    def test_no_trusted_proxies_means_no_header_is_trusted(self, feature, monkeypatch):
        monkeypatch.setattr(feature, "internal_anonymous_trusted_proxies", [])
        request = _request(PROXY, {"X-Forwarded-For": INSIDE})
        assert internal_access.resolve_client_ip(request) == PROXY
        assert internal_access.client_ip_if_internal(request) is None

    def test_ipv4_mapped_ipv6_peer(self, feature):
        assert internal_access.client_ip_if_internal(_request(f"::ffff:{INSIDE}")) == INSIDE

    def test_no_peer_or_a_name_refuses(self, feature):
        assert internal_access.resolve_client_ip(_request(None)) is None
        assert internal_access.resolve_client_ip(_request("testclient")) is None

    @pytest.mark.parametrize(
        "change",
        [
            {"internal_anonymous_enabled": False},
            {"internal_anonymous_allowed_networks": []},
            {"internal_anonymous_allowed_hosts": []},
            {"public_mode": True},
            {"single_user_mode": True},
            # changed at runtime to something the validator would refuse
            {"internal_anonymous_allowed_networks": ["0.0.0.0/0"]},
            {"internal_anonymous_allowed_networks": ["garbage"]},
        ],
    )
    def test_inactive_whenever_a_switch_is_off(self, feature, monkeypatch, change):
        for key, value in change.items():
            monkeypatch.setattr(feature, key, value)
        assert internal_access.internal_access_active() is False
        assert internal_access.client_ip_if_internal(_request(INSIDE)) is None

    def test_garbage_trusted_proxies_trust_nobody(self, feature, monkeypatch):
        monkeypatch.setattr(feature, "internal_anonymous_trusted_proxies", ["garbage"])
        assert internal_access.resolve_client_ip(_request(PROXY, {"X-Real-IP": INSIDE})) == PROXY


# ---------------------------------------------------------------------------
# 3. Identity and permissions
# ---------------------------------------------------------------------------


def _reader_id(ip: str = INSIDE, session: str = SESSION) -> ObjectId:
    return internal_access.reader_id(ip, session)


def _project(**extra) -> dict:
    doc = {
        "_id": ObjectId(),
        "is_public": False,
        "permissions": {"owners": [{"_id": OWNER_OID}], "editors": [], "viewers": []},
    }
    doc.update(extra)
    return doc


class TestIdentity:
    def test_reader_ids_carry_the_prefix_and_differ_per_address_and_session(self):
        a = _reader_id(INSIDE, SESSION)
        assert a.binary.startswith(INTERNAL_READER_ID_PREFIX)
        assert is_internal_reader_id(a) and is_internal_reader_id(str(a))
        assert a == _reader_id(INSIDE, SESSION)
        assert a != _reader_id(INSIDE, SESSION_2)
        assert a != _reader_id(INSIDE_2, SESSION)

    @pytest.mark.parametrize("value", [None, "", "nope", OWNER_OID, str(OWNER_OID), 42])
    def test_ordinary_ids_are_not_readers(self, value):
        assert is_internal_reader_id(value) is False

    def test_a_mock_user_is_not_a_reader(self):
        from unittest.mock import MagicMock

        assert is_internal_reader(MagicMock()) is False


class TestPermissions:
    def setup_method(self):
        self.reader = SimpleNamespace(id=_reader_id(), is_admin=False, is_anonymous=True)

    def test_only_flagged_projects_at_viewer_level(self):
        assert build_access_query(self.reader, "viewer") == {INTERNAL_READ_FLAG: True}

    @pytest.mark.parametrize("level", ["editor", "owner"])
    def test_nothing_above_viewer(self, level):
        query = build_access_query(self.reader, level)
        db = mongomock.MongoClient().db
        db.p.insert_one(_project(**{INTERNAL_READ_FLAG: True}))
        assert db.p.find_one(query) is None

    @pytest.mark.parametrize(
        "doc, role",
        [
            (_project(**{INTERNAL_READ_FLAG: True}), "viewer"),
            (_project(), None),
            (_project(is_public=True), None),
            (_project(permissions={"owners": [], "editors": [], "viewers": ["*"]}), None),
            (_project(**{INTERNAL_READ_FLAG: "true"}), None),
            (_project(**{INTERNAL_READ_FLAG: 1}), None),
        ],
    )
    def test_role(self, doc, role):
        assert resolve_effective_role(doc, self.reader) == role
        assert has_permission(doc, self.reader, "viewer") is (role == "viewer")
        assert has_permission(doc, self.reader, "editor") is False

    def test_a_shim_with_admin_rights_and_a_reader_id_is_still_a_reader(self):
        shim = SimpleNamespace(id=_reader_id(), is_admin=True, is_anonymous=False)
        assert build_access_query(shim, "viewer") == {INTERNAL_READ_FLAG: True}
        assert resolve_effective_role(_project(is_public=True), shim) is None

    def test_listed_by_id_grants_nothing_more(self):
        doc = _project(
            permissions={"owners": [{"_id": self.reader.id}], "editors": [], "viewers": []}
        )
        assert resolve_effective_role(doc, self.reader) is None

    def test_mongo_predicate_selects_only_flagged(self):
        db = mongomock.MongoClient().db
        db.p.insert_many(
            [
                _project(_id=P_FLAG, **{INTERNAL_READ_FLAG: True}),
                _project(_id=P_PRIVATE),
                _project(_id=P_PUBLIC, is_public=True),
                _project(_id=P_STAR, permissions={"owners": [], "viewers": ["*"]}),
            ]
        )
        found = [d["_id"] for d in db.p.find(build_access_query(self.reader, "viewer"))]
        assert found == [P_FLAG]

    def test_jbrowse_project_check_honours_the_flag(self, monkeypatch):
        from depictio.api.v1 import db as db_mod
        from depictio.api.v1.services.jbrowse.tracks import user_can_read_project

        database = mongomock.MongoClient().db
        database.projects.insert_many(
            [
                _project(_id=P_FLAG, **{INTERNAL_READ_FLAG: True}),
                _project(_id=P_PUBLIC, is_public=True),
                _project(_id=P_STAR, permissions={"owners": [], "viewers": ["*"]}),
            ]
        )
        monkeypatch.setattr(db_mod, "projects_collection", database.projects)
        monkeypatch.setattr(db_mod, "users_collection", database.users)
        uid = str(self.reader.id)
        assert user_can_read_project(str(P_FLAG), uid) is True
        assert user_can_read_project(str(P_PUBLIC), uid) is False
        assert user_can_read_project(str(P_STAR), uid) is False
        # an ordinary visitor id still gets the public floor
        assert user_can_read_project(str(P_PUBLIC), str(STRANGER_OID)) is True


# ---------------------------------------------------------------------------
# 4. The API, end to end
# ---------------------------------------------------------------------------


def _swap_collections(monkeypatch: pytest.MonkeyPatch, database) -> None:
    """Point every module-level collection (and database) of depictio at ``database``."""
    from depictio.api.v1 import db as db_mod

    real_db = db_mod.db
    for name, module in list(sys.modules.items()):
        if not name.startswith("depictio") or module is None:
            continue
        for attr, value in list(vars(module).items()):
            if isinstance(value, pymongo.collection.Collection) and value.database.name == (
                real_db.name
            ):
                monkeypatch.setattr(module, attr, database[value.name])
            elif isinstance(value, pymongo.database.Database) and value.name == real_db.name:
                monkeypatch.setattr(module, attr, database)


class _FakeRedis:
    def __init__(self, broken: bool = False):
        self.counts: dict[str, int] = {}
        self.broken = broken

    def incr(self, key: str) -> int:
        if self.broken:
            raise ConnectionError("redis down")
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def expire(self, key: str, seconds: int) -> None:
        return None

    def get(self, key: str):
        return self.counts.get(key)


@pytest.fixture
def app_db(monkeypatch: pytest.MonkeyPatch, feature):
    from depictio.api.main import app  # noqa: F401  (loads every router module)
    from depictio.api.v1.endpoints.user_endpoints import rate_limit

    database = mongomock.MongoClient().db
    _swap_collections(monkeypatch, database)
    redis = _FakeRedis()
    monkeypatch.setattr(rate_limit, "_get_redis_client", lambda: redis)

    def perms(*, viewers=None):
        return {
            "owners": [{"_id": OWNER_OID, "email": "owner@example.com", "is_admin": False}],
            "editors": [],
            "viewers": viewers or [],
        }

    def dc(oid, tag):
        return {
            "_id": oid,
            "data_collection_tag": tag,
            "config": {
                "type": "table",
                "metatype": "metadata",
                "scan": {"mode": "single", "scan_parameters": {"filename": f"/data/{tag}.tsv"}},
                "dc_specific_properties": {"format": "tsv"},
            },
        }

    projects = database[settings.mongodb.collections.projects_collection]
    projects.insert_many(
        [
            {
                "_id": P_FLAG,
                "name": "Flagged",
                "is_public": False,
                INTERNAL_READ_FLAG: True,
                "permissions": perms(),
                "workflows": [
                    {"_id": WF_FLAG, "name": "wf", "data_collections": [dc(DC_FLAG, "flag")]}
                ],
                "data_collections": [],
            },
            {
                "_id": P_PRIVATE,
                "name": "Private",
                "is_public": False,
                "permissions": perms(),
                "workflows": [
                    {
                        "_id": WF_PRIVATE,
                        "name": "wf",
                        "data_collections": [dc(DC_PRIVATE, "private")],
                    }
                ],
                "data_collections": [],
            },
            {
                "_id": P_PUBLIC,
                "name": "Public",
                "is_public": True,
                "permissions": perms(),
                "workflows": [],
                "data_collections": [],
            },
            {
                "_id": P_STAR,
                "name": "Star",
                "is_public": False,
                "permissions": perms(viewers=["*"]),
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
            "permissions": perms(),
            "stored_metadata": [],
            "left_panel_layout_data": [],
            "right_panel_layout_data": [],
            "version": 1,
            "last_saved_ts": "2026-01-01 00:00:00",
            **extra,
        }

    dashboards = database[settings.mongodb.collections.dashboards_collection]
    dashboards.insert_many(
        [
            dash(D_FLAG, P_FLAG, "Flagged dashboard"),
            dash(
                D_FLAG_CHILD,
                P_FLAG,
                "Flagged child",
                is_main_tab=False,
                parent_dashboard_id=D_FLAG,
                tab_order=1,
            ),
            dash(D_PRIVATE, P_PRIVATE, "Private dashboard"),
            dash(D_PUBLIC, P_PUBLIC, "Public dashboard", is_public=True),
            dash(D_STAR, P_STAR, "Star dashboard"),
        ]
    )
    return SimpleNamespace(db=database, redis=redis, projects=projects, dashboards=dashboards)


#: Debug aid: set DEPICTIO_TEST_RAISE=1 to see a 500's traceback.
_RAISE = bool(os.environ.get("DEPICTIO_TEST_RAISE"))


def _client(ip: str = INSIDE, **headers: str) -> TestClient:
    from depictio.api.main import app

    client = TestClient(app, client=(ip, 50000), raise_server_exceptions=_RAISE)
    client.headers.update({k.replace("_", "-"): v for k, v in headers.items()})
    return client


API = "/depictio/api/v1"


class TestReads:
    def test_projects_list_shows_only_the_flagged_project(self, app_db):
        resp = _client().get(f"{API}/projects/get/all")
        assert resp.status_code == 200, resp.text
        assert [p["_id"] if "_id" in p else p["id"] for p in resp.json()] == [str(P_FLAG)]

    def test_dashboards_list_shows_only_the_flagged_project(self, app_db):
        resp = _client().get(f"{API}/dashboards/list", params={"include_child_tabs": True})
        assert resp.status_code == 200, resp.text
        ids = {d["dashboard_id"] for d in resp.json()}
        assert ids == {str(D_FLAG), str(D_FLAG_CHILD)}

    def test_the_flagged_dashboard_opens(self, app_db):
        resp = _client().get(f"{API}/dashboards/get/{D_FLAG}")
        assert resp.status_code == 200, resp.text
        assert resp.json()["title"] == "Flagged dashboard"

    @pytest.mark.parametrize("dashboard", UNFLAGGED_DASHBOARDS)
    def test_unflagged_dashboards_are_refused(self, app_db, dashboard):
        # Private, public-only and "*"-shared alike.
        resp = _client().get(f"{API}/dashboards/get/{dashboard}")
        assert resp.status_code == 403

    def test_version_preview_of_an_unflagged_dashboard_is_refused(self, app_db):
        resp = _client().get(
            f"{API}/dashboards/get/{D_PUBLIC}", params={"version_id": str(ObjectId())}
        )
        assert resp.status_code == 403

    def test_project_by_id(self, app_db):
        client = _client()
        ok = client.get(
            f"{API}/projects/get/from_id",
            params={"project_id": str(P_FLAG), "skip_enrichment": True},
        )
        assert ok.status_code == 200, ok.text
        for project in (P_PRIVATE, P_PUBLIC, P_STAR):
            resp = client.get(
                f"{API}/projects/get/from_id",
                params={"project_id": str(project), "skip_enrichment": True},
            )
            assert resp.status_code == 404, project

    @pytest.mark.parametrize(
        "path",
        [
            "/datacollections/specs/{dc}",
            "/datacollections/polars_schema/{dc}",
            "/deltatables/specs/{dc}",
            "/deltatables/shape/{dc}",
        ],
    )
    def test_data_collection_reads_of_another_project_are_refused(self, app_db, path):
        resp = _client().get(API + path.format(dc=DC_PRIVATE))
        assert resp.status_code in (403, 404), resp.text

    @pytest.mark.parametrize(
        "method, path",
        [
            ("get", "/dashboards/cross_tab_components/{d}"),
            ("get", "/dashboards/floating_components/{d}"),
            ("get", "/dashboards/tabs/{d}"),
            ("post", "/dashboards/filter_options/{d}"),
            ("post", "/dashboards/bulk_compute_cards/{d}"),
            ("post", "/dashboards/data_version_status/{d}"),
            ("post", "/dashboards/render_figure/{d}/{c}"),
            ("post", "/dashboards/render_table/{d}/{c}"),
            ("post", "/dashboards/render_map/{d}/{c}"),
            ("post", "/dashboards/funnel_values/{d}"),
            ("post", "/dashboards/text_filter_matches/{d}"),
            ("post", "/dashboards/resolve_groups/{d}"),
            ("get", "/dashboards/get_component_data/{d}/{c}"),
        ],
    )
    @pytest.mark.parametrize("dashboard", UNFLAGGED_DASHBOARDS)
    def test_dashboard_reads_of_unflagged_projects_are_refused(
        self, app_db, method, path, dashboard
    ):
        client = _client()
        url = API + path.format(d=dashboard, c=COMPONENT)
        body = {"dc_id": str(DC_PRIVATE), "column": "x", "kind": "unique"}
        resp = client.get(url) if method == "get" else client.post(url, json=body)
        assert resp.status_code in (403, 404), (url, resp.status_code, resp.text[:200])

    @pytest.mark.parametrize(
        "method, path",
        [
            ("get", "/dashboards/cross_tab_components/{d}"),
            ("get", "/dashboards/tabs/{d}"),
            ("post", "/dashboards/data_version_status/{d}"),
        ],
    )
    def test_dashboard_reads_of_the_flagged_project_pass_the_gate(self, app_db, method, path):
        client = _client()
        url = API + path.format(d=D_FLAG)
        resp = client.get(url) if method == "get" else client.post(url, json={})
        assert resp.status_code == 200, (url, resp.status_code, resp.text[:300])

    def test_a_flagged_dashboard_cannot_read_another_projects_collection(self, app_db):
        resp = _client().post(
            f"{API}/dashboards/filter_options/{D_FLAG}",
            json={"dc_id": str(DC_PRIVATE), "column": "x", "kind": "unique"},
        )
        assert resp.status_code == 404
        assert "not part of this dashboard's project" in resp.json()["detail"]

    def test_images_of_the_flagged_project_are_signed_and_no_others(self, app_db):
        # An image collection names a base folder; the signer finds the project
        # by prefix and asks the permission helper about it. It once fetched
        # the projects without the flag, so a reader got no image at all.
        bucket = settings.s3.bucket
        for project, folder in ((P_FLAG, "flag"), (P_PUBLIC, "public"), (P_STAR, "star")):
            app_db.projects.update_one(
                {"_id": project},
                {
                    "$push": {
                        "workflows": {
                            "_id": ObjectId(),
                            "name": f"images-{folder}",
                            "data_collections": [
                                {
                                    "_id": ObjectId(),
                                    "data_collection_tag": f"images-{folder}",
                                    "config": {
                                        "type": "image",
                                        "dc_specific_properties": {
                                            "s3_base_folder": f"s3://{bucket}/{folder}/"
                                        },
                                    },
                                }
                            ],
                        }
                    }
                },
            )
        paths = {name: f"s3://{bucket}/{name}/cell.png" for name in ("flag", "public", "star")}
        resp = _client().post(
            f"{API}/files/serve/image/sign", json={"s3_paths": list(paths.values())}
        )
        assert resp.status_code == 200, resp.text
        assert set(resp.json()["urls"]) == {paths["flag"]}


class TestNetworkGate:
    @pytest.mark.parametrize(
        "path", ["/projects/get/all", "/dashboards/list", f"/dashboards/get/{D_FLAG}"]
    )
    def test_outside_clients_get_401(self, app_db, path):
        assert _client(OUTSIDE).get(API + path).status_code == 401

    def test_spoofed_forwarded_header_from_outside_gets_401(self, app_db):
        client = _client(OUTSIDE, X_Forwarded_For=INSIDE, X_Real_IP=INSIDE)
        assert client.get(f"{API}/projects/get/all").status_code == 401

    def test_through_the_trusted_proxy(self, app_db):
        assert (
            _client(PROXY, X_Forwarded_For=INSIDE).get(f"{API}/projects/get/all").status_code == 200
        )
        assert (
            _client(PROXY, X_Forwarded_For=OUTSIDE).get(f"{API}/projects/get/all").status_code
            == 401
        )
        assert (
            _client(PROXY, X_Forwarded_For=f"{INSIDE}, {OUTSIDE}")
            .get(f"{API}/projects/get/all")
            .status_code
            == 401
        )

    def test_an_untrusted_relay_gets_401(self, app_db, monkeypatch):
        monkeypatch.setattr(settings.auth, "internal_anonymous_trusted_proxies", [])
        relay = _client("10.244.1.5", X_Forwarded_For=OUTSIDE, X_Real_IP=OUTSIDE)
        assert relay.get(f"{API}/projects/get/all").status_code == 401
        offer = relay.get(f"{API}/auth/me/optional").json()["internal_readonly"]
        assert offer == {"available": False, "exports": False, "scope": None}

    def test_a_cross_site_page_gets_401(self, app_db):
        foreign = _client(Sec_Fetch_Site="cross-site", Origin="https://elsewhere.example")
        assert foreign.get(f"{API}/projects/get/all").status_code == 401
        same = _client(Sec_Fetch_Site="same-origin")
        assert same.get(f"{API}/projects/get/all").status_code == 200

    def test_feature_off_gets_401(self, app_db, monkeypatch):
        monkeypatch.setattr(settings.auth, "internal_anonymous_enabled", False)
        assert _client().get(f"{API}/projects/get/all").status_code == 401

    def test_an_invalid_token_is_not_downgraded_to_the_reader(self, app_db):
        client = _client(Authorization="Bearer not-a-real-token")
        assert client.get(f"{API}/projects/get/all").status_code == 401


class TestRefusals:
    """Writes, tokens and admin routes: the route allowlist keeps the reader out."""

    @pytest.mark.parametrize(
        "method, path, body",
        [
            ("post", f"/dashboards/save/{D_FLAG}", {}),
            ("post", f"/dashboards/edit/{D_FLAG}", {"title": "x"}),
            ("delete", f"/dashboards/delete/{D_FLAG}", None),
            ("patch", f"/dashboards/tab/{D_FLAG_CHILD}", {"title": "x"}),
            ("delete", f"/dashboards/tab/{D_FLAG_CHILD}", None),
            ("patch", f"/dashboards/appearance/{D_FLAG}", {}),
            ("put", f"/dashboards/filter_state/{D_FLAG}", {}),
            ("put", f"/dashboards/annotations/{D_FLAG}", {}),
            ("post", f"/dashboards/{D_FLAG}/versions", {}),
            ("post", "/projects/create", {}),
            ("put", "/projects/update", {}),
            ("put", f"/projects/{P_FLAG}/internal_anonymous_read", {"enabled": False}),
            ("post", f"/projects/toggle_public_private/{P_FLAG}?is_public=true", None),
            ("post", "/comments/threads", {}),
            ("post", "/auth/me/tokens", {"name": "x"}),
            ("post", "/auth/generate_agent_config", {}),
            ("get", "/auth/me", None),
            ("get", "/auth/list", None),
            ("get", "/dashboards/list_all", None),
            ("get", "/projects/admin/examples", None),
            ("get", "/groups/mine", None),
            ("get", f"/dashboards/{D_FLAG}/json", None),
            ("get", f"/dashboards/{D_FLAG}/versions", None),
            ("get", f"/serverless/export-static/{D_FLAG}/preflight", None),
            ("post", f"/serverless/export-static/{D_FLAG}", None),
            ("post", f"/dashboards/notebook_export/{D_FLAG}", {}),
            ("get", f"/deltatables/data/{DC_FLAG}", None),
            ("get", "/workflows/get_all_workflows", None),
        ],
    )
    def test_refused_with_401(self, app_db, method, path, body):
        client = _client(X_Depictio_Internal_Session=SESSION)
        kwargs = {"json": body} if body is not None else {}
        resp = client.request(method.upper(), API + path, **kwargs)
        assert resp.status_code == 401, (path, resp.status_code, resp.text[:200])

    def test_nothing_was_written(self, app_db):
        project = app_db.projects.find_one({"_id": P_FLAG})
        assert project[INTERNAL_READ_FLAG] is True
        assert app_db.projects.count_documents({}) == 4

    def test_a_stored_account_with_a_reader_id_cannot_authenticate(self, app_db, monkeypatch):
        import asyncio

        from fastapi import HTTPException

        from depictio.api.v1.endpoints.user_endpoints import routes as user_routes

        async def fake_fetch(token):
            return SimpleNamespace(id=_reader_id(), email="x@example.com", is_admin=True)

        monkeypatch.setattr(user_routes, "_async_fetch_user_from_token", fake_fetch)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(user_routes.get_current_user("token", None))
        assert exc.value.status_code == 401


class TestAuthStatus:
    def test_offered_to_an_internal_client(self, app_db):
        body = _client().get(f"{API}/auth/me/optional").json()
        assert body["user"] is None
        assert body["internal_readonly"] == {
            "available": True,
            "exports": False,
            "scope": "internal",
        }

    def test_not_offered_outside(self, app_db):
        body = _client(OUTSIDE).get(f"{API}/auth/me/optional").json()
        assert body["internal_readonly"] == {"available": False, "exports": False, "scope": None}

    def test_not_offered_without_a_flagged_project(self, app_db):
        app_db.projects.update_many({}, {"$set": {INTERNAL_READ_FLAG: False}})
        body = _client().get(f"{API}/auth/me/optional").json()
        assert body["internal_readonly"]["available"] is False

    def test_exports_advertised_when_on(self, app_db, monkeypatch):
        monkeypatch.setattr(settings.auth, "internal_anonymous_exports_enabled", True)
        body = _client().get(f"{API}/auth/me/optional").json()
        assert body["internal_readonly"] == {
            "available": True,
            "exports": True,
            "scope": "internal",
        }

    def test_server_info_tells_owners_whether_they_may_open_a_project(self, app_db, monkeypatch):
        features = _client(OUTSIDE).get(f"{API}/utils/server-info").json()["features"]
        assert features["internal_readonly"] is True
        monkeypatch.setattr(settings.auth, "internal_anonymous_enabled", False)
        features = _client(OUTSIDE).get(f"{API}/utils/server-info").json()["features"]
        assert features["internal_readonly"] is False


# ---------------------------------------------------------------------------
# 5. The owner's switch
# ---------------------------------------------------------------------------


@pytest.fixture
def as_user(app_db):
    from depictio.api.main import app
    from depictio.api.v1.endpoints.user_endpoints.routes import get_current_user

    def _as(user_id: ObjectId, *, admin: bool = False):
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id=user_id, email="u@example.com", is_admin=admin, is_anonymous=False
        )

    yield _as
    app.dependency_overrides.pop(get_current_user, None)


class TestOwnerSwitch:
    URL = API + "/projects/{p}/internal_anonymous_read"

    def test_owner_enables_with_acknowledgement(self, app_db, as_user):
        as_user(OWNER_OID)
        client = _client(OUTSIDE)
        url = self.URL.format(p=P_PRIVATE)
        assert client.put(url, json={"enabled": True}).status_code == 422
        resp = client.put(url, json={"enabled": True, "acknowledged": True})
        assert resp.status_code == 200, resp.text
        assert app_db.projects.find_one({"_id": P_PRIVATE})[INTERNAL_READ_FLAG] is True
        resp = client.put(url, json={"enabled": False})
        assert resp.status_code == 200
        assert app_db.projects.find_one({"_id": P_PRIVATE})[INTERNAL_READ_FLAG] is False

    def test_a_viewer_of_a_shared_project_may_not(self, app_db, as_user):
        as_user(STRANGER_OID)
        resp = _client(OUTSIDE).put(
            self.URL.format(p=P_STAR), json={"enabled": True, "acknowledged": True}
        )
        assert resp.status_code == 403
        assert INTERNAL_READ_FLAG not in app_db.projects.find_one({"_id": P_STAR})

    def test_enabling_needs_the_instance_feature(self, app_db, as_user, monkeypatch):
        monkeypatch.setattr(settings.auth, "internal_anonymous_enabled", False)
        as_user(OWNER_OID)
        client = _client(OUTSIDE)
        resp = client.put(
            self.URL.format(p=P_PRIVATE), json={"enabled": True, "acknowledged": True}
        )
        assert resp.status_code == 404
        # closing always works
        assert client.put(self.URL.format(p=P_FLAG), json={"enabled": False}).status_code == 200

    def test_create_and_update_payloads_cannot_set_it(self):
        from depictio.api.v1.endpoints.projects_endpoints.provenance import (
            stamp_new_project,
            strip_server_owned_fields,
        )

        assert INTERNAL_READ_FLAG not in strip_server_owned_fields({INTERNAL_READ_FLAG: True})
        assert INTERNAL_READ_FLAG not in stamp_new_project({INTERNAL_READ_FLAG: True})

    def test_the_project_model_defaults_off(self):
        from depictio.models.models.projects import Project

        project = Project(name="x", permissions={"owners": [], "editors": [], "viewers": []})
        assert project.internal_anonymous_read is False


# ---------------------------------------------------------------------------
# 6. Exports
# ---------------------------------------------------------------------------


class _Task:
    def __init__(self):
        self.calls: list = []

    def apply_async(self, args=None, kwargs=None, task_id=None):
        self.calls.append(args if args is not None else kwargs)
        return SimpleNamespace(id=f"task-{len(self.calls)}")


@pytest.fixture
def exports(app_db, monkeypatch):
    from depictio.api.v1.endpoints.serverless_endpoints import routes as serverless_routes

    monkeypatch.setattr(settings.auth, "internal_anonymous_exports_enabled", True)
    monkeypatch.setattr(settings.static_export, "enabled", True)
    monkeypatch.setattr(settings.static_export, "public_export_per_ip_max", 2)
    monkeypatch.setattr(settings.static_export, "build_per_user_max", 50)
    task = _Task()
    monkeypatch.setattr(serverless_routes, "export_static_bundle_task", task)
    monkeypatch.setattr(
        serverless_routes, "AsyncResult", lambda *a, **k: SimpleNamespace(ready=lambda: False)
    )
    return task


class TestExports:
    def test_can_export_answers_false_while_exports_are_off(self, app_db, monkeypatch):
        monkeypatch.setattr(settings.static_export, "enabled", True)
        resp = _client().get(f"{API}/serverless/export-static/{D_FLAG}/can-export")
        assert resp.status_code == 200
        assert resp.json() == {"can_export": False}

    def test_can_export_is_the_public_build(self, exports):
        resp = _client().get(f"{API}/serverless/export-static/{D_FLAG}/can-export")
        assert resp.json() == {"can_export": True, "public": True}
        for dashboard in UNFLAGGED_DASHBOARDS:
            resp = _client().get(f"{API}/serverless/export-static/{dashboard}/can-export")
            assert resp.json() == {"can_export": False}

    def test_dispatch_needs_a_session(self, exports):
        resp = _client().post(f"{API}/serverless/export-static/{D_FLAG}")
        assert resp.status_code == 400
        assert exports.calls == []

    @pytest.mark.parametrize("dashboard", UNFLAGGED_DASHBOARDS)
    def test_dispatch_of_an_unflagged_dashboard_is_404(self, exports, dashboard):
        resp = _client(X_Depictio_Internal_Session=SESSION).post(
            f"{API}/serverless/export-static/{dashboard}"
        )
        assert resp.status_code == 404
        assert exports.calls == []

    def test_dispatch_builds_the_public_build_bound_to_the_visitor(self, exports, app_db):
        client = _client(X_Depictio_Internal_Session=SESSION)
        resp = client.post(
            f"{API}/serverless/export-static/{D_FLAG}", params={"python_runtime": "on"}
        )
        assert resp.status_code == 200, resp.text
        job_id = resp.json()["job_id"]
        payload = exports.calls[0][0]
        # the owner's rights, no email, public semantics, no figure source
        assert payload["user"] == {
            "id": str(OWNER_OID),
            "email": "",
            "is_admin": False,
            "is_anonymous": False,
        }
        assert payload["public"] is True
        assert payload["python_runtime"] == "off"
        from depictio.api.v1.endpoints.serverless_endpoints import routes as serverless_routes

        doc = serverless_routes.static_exports_collection.find_one({"_id": job_id})
        assert doc["user_id"] == str(_reader_id(INSIDE, SESSION))

        # The same visitor polls it; another session or address does not see it.
        assert client.get(f"{API}/serverless/export-static/status/{job_id}").status_code == 200
        other_session = _client(X_Depictio_Internal_Session=SESSION_2)
        assert (
            other_session.get(f"{API}/serverless/export-static/status/{job_id}").status_code == 404
        )
        other_address = _client(INSIDE_2, X_Depictio_Internal_Session=SESSION)
        assert (
            other_address.get(f"{API}/serverless/export-static/status/{job_id}").status_code == 404
        )
        no_session = _client()
        assert no_session.get(f"{API}/serverless/export-static/status/{job_id}").status_code == 404
        assert (
            _client(OUTSIDE).get(f"{API}/serverless/export-static/status/{job_id}").status_code
            == 401
        )

    def test_per_address_limit_whatever_the_session(self, exports):
        url = f"{API}/serverless/export-static/{D_FLAG}"
        statuses = [
            _client(X_Depictio_Internal_Session=s * 32).post(url).status_code
            for s in ("c", "d", "e")
        ]
        assert statuses == [200, 200, 429]
        # another address has its own bucket
        assert _client(INSIDE_2, X_Depictio_Internal_Session=SESSION).post(url).status_code == 200

    def test_limiter_down_fails_closed(self, exports, monkeypatch):
        from depictio.api.v1.endpoints.user_endpoints import rate_limit

        monkeypatch.setattr(rate_limit, "_get_redis_client", lambda: _FakeRedis(broken=True))
        resp = _client(X_Depictio_Internal_Session=SESSION).post(
            f"{API}/serverless/export-static/{D_FLAG}"
        )
        assert resp.status_code == 503
        assert exports.calls == []

    def test_a_forged_x_real_ip_does_not_open_a_new_bucket(self, exports):
        # rate_limit._client_ip keys on X-Real-IP only from a trusted peer; the
        # reader is counted by the address it was admitted from instead (here the
        # trusted proxy's X-Forwarded-For, which outranks X-Real-IP).
        url = f"{API}/serverless/export-static/{D_FLAG}"
        statuses = [
            _client(
                PROXY,
                X_Depictio_Internal_Session=SESSION,
                X_Forwarded_For=INSIDE,
                X_Real_IP=f"10.0.0.{i}",
            )
            .post(url)
            .status_code
            for i in range(3)
        ]
        assert statuses == [200, 200, 429]
        # Straight from the client, the forged header is a relay nobody trusts.
        forged = _client(X_Depictio_Internal_Session=SESSION_2, X_Real_IP="10.0.0.9")
        assert forged.post(url).status_code == 401

    def test_notebook_render_needs_the_exports_switch(self, app_db, monkeypatch):
        monkeypatch.setattr(settings.notebook_export, "enabled", True)
        monkeypatch.setattr(settings.notebook_export, "render_enabled", True)
        resp = _client(X_Depictio_Internal_Session=SESSION).post(
            f"{API}/dashboards/notebook_export/{D_FLAG}/render", json={}
        )
        assert resp.status_code == 401

    @pytest.mark.parametrize("dashboard", UNFLAGGED_DASHBOARDS)
    def test_notebook_render_of_an_unflagged_dashboard_is_refused(
        self, exports, monkeypatch, dashboard
    ):
        monkeypatch.setattr(settings.notebook_export, "enabled", True)
        monkeypatch.setattr(settings.notebook_export, "render_enabled", True)
        resp = _client(X_Depictio_Internal_Session=SESSION).post(
            f"{API}/dashboards/notebook_export/{dashboard}/render", json={}
        )
        assert resp.status_code == 404

    def test_notebook_render_needs_a_session(self, exports, monkeypatch):
        monkeypatch.setattr(settings.notebook_export, "enabled", True)
        monkeypatch.setattr(settings.notebook_export, "render_enabled", True)
        resp = _client().post(f"{API}/dashboards/notebook_export/{D_FLAG}/render", json={})
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# 7. The allowlist itself
# ---------------------------------------------------------------------------


def _all_routes() -> list[APIRoute]:
    from depictio.api.main import app

    def walk(routes):
        for route in routes:
            if isinstance(route, APIRoute):
                yield route
                continue
            inner = getattr(route, "original_router", None) or route
            sub = getattr(inner, "routes", None)
            if sub is not None and sub is not routes:
                yield from walk(sub)

    return list(walk(app.routes))


class TestAllowlist:
    def test_every_entry_is_a_real_route_behind_get_user_or_anonymous(self):
        from depictio.api.v1.endpoints.user_endpoints.routes import get_user_or_anonymous

        def deps(dependant):
            for dep in dependant.dependencies:
                if dep.call is not None:
                    yield dep.call
                yield from deps(dep)

        by_key = {(r.endpoint.__module__, r.endpoint.__qualname__): r for r in _all_routes()}
        for key in internal_access.READ_ROUTES | internal_access.EXPORT_ROUTES:
            assert key in by_key, f"allowlisted route does not exist: {key}"
            assert get_user_or_anonymous in set(deps(by_key[key].dependant)), key

    def test_no_allowlisted_route_changes_project_content(self):
        lock = importlib.import_module("depictio.tests.api.v1.test_publish_lock_routes")
        prefix = "depictio.api.v1.endpoints."
        guarded = {(prefix + m, n) for m, n in lock.GUARDED}
        allowed = internal_access.READ_ROUTES | internal_access.EXPORT_ROUTES
        assert not (allowed & guarded)

    def test_reads_are_reads(self):
        """A mutating method in the read list is one of the known read-only POSTs
        (render requests carry their filters in a body)."""
        by_key = {(r.endpoint.__module__, r.endpoint.__qualname__): r for r in _all_routes()}
        for key in internal_access.READ_ROUTES:
            methods = by_key[key].methods
            assert methods <= {"GET", "HEAD", "POST"}, key
            if "POST" in methods:
                name = key[1]
                assert name.startswith(
                    ("render_", "dispatch_compute_", "bulk_", "sign_")
                ) or name.endswith(
                    ("_endpoint", "_filtered", "_metric", "_data", "_link", "_data_arrow")
                ), key


# ---------------------------------------------------------------------------
# 8. Host names (DNS rebinding)
# ---------------------------------------------------------------------------


class TestAllowedHosts:
    HOST = "depictio.intranet.example.org"

    def test_settings(self):
        auth = AuthConfig(internal_anonymous_allowed_hosts="Depictio.Intranet.Example.org., b")
        assert auth.internal_anonymous_allowed_hosts == [self.HOST, "b"]
        assert AuthConfig().internal_anonymous_allowed_hosts == []
        for bad in ("http://x.org/", "*.example.org"):
            with pytest.raises(ValueError, match="Not a host name"):
                AuthConfig(internal_anonymous_allowed_hosts=bad)

    @pytest.mark.parametrize(
        "host, admitted",
        [
            (HOST, True),
            (f"{HOST}:8443", True),
            ("DEPICTIO.intranet.example.org", True),
            ("attacker.example.com", False),
            (f"{HOST}.attacker.example.com", False),
            ("10.1.2.3", False),
            (None, False),
        ],
    )
    def test_only_the_listed_names(self, feature, monkeypatch, host, admitted):
        monkeypatch.setattr(feature, "internal_anonymous_allowed_hosts", [self.HOST])
        request = _request(INSIDE, {"Host": host or ""})
        assert (internal_access.client_ip_if_internal(request) == INSIDE) is admitted

    def test_no_list_refuses_every_host(self, feature, monkeypatch):
        monkeypatch.setattr(feature, "internal_anonymous_allowed_hosts", [])
        for host in (TEST_HOST, "whatever.example"):
            request = _request(INSIDE, {"Host": host})
            assert internal_access.host_allowed(request) is False
            assert internal_access.client_ip_if_internal(request) is None

    def test_end_to_end(self, app_db, monkeypatch):
        from depictio.api.main import app

        monkeypatch.setattr(settings.auth, "internal_anonymous_allowed_hosts", [self.HOST])
        # TestClient's default Host is "testserver": a rebound name.
        assert _client().get(f"{API}/projects/get/all").status_code == 401
        offer = _client().get(f"{API}/auth/me/optional").json()["internal_readonly"]
        assert offer["available"] is False
        client = TestClient(app, base_url=f"http://{self.HOST}", client=(INSIDE, 50000))
        assert client.get(f"{API}/projects/get/all").status_code == 200
