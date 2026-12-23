"""Importing files from a lab data platform (``/lab_data/*``), and who may read them.

The platform is ``fake_labid`` behind an in-process transport, Mongo is
mongomock and the instance's bucket a dict: nothing leaves the process.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import mongomock
import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient

from depictio.api.v1 import db, remote_fetch
from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.settings_models import LabDataConfig, LabDataPlatform
from depictio.api.v1.endpoints.files_endpoints import routes as files_routes
from depictio.api.v1.endpoints.lab_data_endpoints.routes import lab_data_router
from depictio.api.v1.endpoints.projects_endpoints import from_run
from depictio.api.v1.endpoints.user_endpoints.routes import get_user_or_anonymous
from depictio.api.v1.services import project_bundle
from depictio.api.v1.services.lab_data import connections, importer, store
from depictio.api.v1.services.lab_data.labid import LabIDSource, clean_token
from depictio.api.v1.services.lab_data.source import LabDataError, LabFile
from depictio.models.s3_access import S3AccessRefused, lab_import_id
from depictio.models.timestamps import utc_now_naive
from depictio.tests.api.v1.lab_data.fake_labid import (
    EMPTY_STUDY,
    OTHER_PROJECT,
    OTHER_STUDY,
    PROJECT,
    ROOT,
    STUDY,
    TOKEN,
    build_app,
    counts_unit,
    demo_lab,
)

OWNER, OTHER, EDITOR, ADMIN = (ObjectId() for _ in range(4))
PLATFORM = LabDataPlatform(id="labid", label="LabID", url="https://labid.example.org")


class FakeBucket:
    scheme = "s3"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def url(self, key: str = "") -> str:
        return f"s3://{settings.s3.bucket}/{key}"

    def upload_file(self, key: str, path: str) -> None:
        self.objects[key] = Path(path).read_bytes()

    def delete_prefix(self, prefix: str) -> int:
        gone = [key for key in self.objects if key.startswith(prefix)]
        for key in gone:
            del self.objects[key]
        return len(gone)


@pytest.fixture
def world(monkeypatch):
    lab = demo_lab()
    mongo = mongomock.MongoClient()["lab"]
    for name in ("lab_imports", "lab_connections", "projects", "users", "groups"):
        monkeypatch.setattr(db, f"{name}_collection", mongo[name])
    monkeypatch.setattr(store, "get_user_group_ids", lambda _uid: [])
    mongo.users.insert_many(
        [{"_id": uid, "is_admin": uid == ADMIN} for uid in (OWNER, OTHER, EDITOR, ADMIN)]
    )
    store.ensure_lab_import_indexes()
    bucket = FakeBucket()
    monkeypatch.setattr(store, "instance_backend", bucket)
    monkeypatch.setattr(importer, "instance_backend", bucket)
    monkeypatch.setattr(
        settings, "lab_data", LabDataConfig(enabled=True, platforms=[PLATFORM], concurrency=2)
    )
    monkeypatch.setattr(settings.auth, "public_mode", False, raising=False)
    monkeypatch.setattr(remote_fetch, "is_server_context", lambda: True)
    transport = TestClient(build_app(lab))._transport
    monkeypatch.setitem(
        importer._CONNECTORS,
        "labid",
        lambda entry, token, **kw: LabIDSource(entry, token, transport=transport, **kw),
    )
    app = FastAPI()
    app.include_router(lab_data_router, prefix="/lab_data")
    state = SimpleNamespace(
        lab=lab, mongo=mongo, bucket=bucket, user=OWNER, client=TestClient(app), admin=False
    )
    app.dependency_overrides[get_user_or_anonymous] = lambda: SimpleNamespace(
        id=state.user, is_admin=state.user == ADMIN, is_anonymous=False
    )
    return state


def post(world, path: str, **body):
    body = {"token": TOKEN, **body}
    return world.client.post(f"/lab_data/{path}", json=body)


def listed(world, **scope) -> list[dict]:
    scope = {"platform": "labid", "kind": "study", "scope_id": STUDY, **scope}
    return post(world, "files", **scope).json()["files"]


def do_import(world, pick=lambda file: True) -> dict:
    ids = [file["id"] for file in listed(world) if pick(file)]
    answer = post(world, "imports", platform="labid", kind="study", scope_id=STUDY, file_ids=ids)
    assert answer.status_code == 202, answer.text
    return world.client.get(f"/lab_data/imports/{answer.json()['id']}").json()


# ── The platform ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "pasted", [TOKEN, f"  {TOKEN}\n", f"Token {TOKEN}", f"Authorization: Bearer {TOKEN}"]
)
def test_a_pasted_token_is_cleaned(pasted):
    assert clean_token(pasted) == TOKEN


@pytest.mark.parametrize("pasted", ["", "short", f"{TOKEN}\r\nX-Evil: 1", "é" * 40])
def test_what_cannot_be_a_token_is_refused(pasted):
    with pytest.raises(LabDataError):
        clean_token(pasted)


def test_studies_projects_and_collections_are_listed(world):
    studies = post(world, "browse", platform="labid").json()
    assert studies["total"] == 3
    first = studies["items"][0]
    assert (first["kind"], first["id"], first["name"]) == ("study", STUDY, "Strand-seq counts")
    assert (first["description"], first["dataset_count"]) == ("About Strand-seq counts", 4)
    projects = post(world, "browse", platform="labid", kind="project").json()
    assert [item["id"] for item in projects["items"]] == [PROJECT, OTHER_PROJECT]
    assert post(world, "browse", platform="labid", kind="collection").json()["total"] == 1
    found = post(world, "browse", platform="labid", search="empty").json()
    assert [item["id"] for item in found["items"]] == [EMPTY_STUDY]


def test_files_keep_their_folders_without_the_platform_path(world):
    world.lab.max_page = 3  # more than one page
    answer = post(world, "files", platform="labid", kind="study", scope_id=STUDY)
    assert [file["path"] for file in answer.json()["files"]] == [
        "UNIT001/counts/UNIT001.info_raw",
        "UNIT001/counts/UNIT001.txt.raw.gz",
        "UNIT002/counts/UNIT002.info_raw",
        "UNIT002/counts/UNIT002.txt.raw.gz",
    ]
    assert ROOT not in answer.text


def test_files_not_on_line_are_left_out(world):
    world.lab.files[0].status = "ARCHIVED"
    assert len(listed(world)) == 3


def test_a_wrong_token_is_not_a_401_of_ours(world):
    answer = post(world, "browse", platform="labid", token="x" * 40)
    assert answer.status_code == 422
    assert answer.json()["detail"]["code"] == "lab_token_refused"


def test_downloads_off_and_too_many_files_are_said_up_front(world, monkeypatch):
    world.lab.downloads_on = False
    answer = post(world, "files", platform="labid", kind="study", scope_id=STUDY)
    assert answer.json()["detail"]["code"] == "lab_downloads_off"
    monkeypatch.setattr(settings.lab_data, "max_files", 3)
    answer = post(world, "files", platform="labid", kind="study", scope_id=STUDY)
    assert answer.json()["detail"]["code"] == "lab_too_many_files"


@pytest.mark.parametrize("url", ["http://labid.example.org", "ftp://x", "https://u:p@x"])
def test_a_platform_is_reached_over_https_only(url):
    with pytest.raises(ValueError):
        LabDataPlatform(id="labid", label="LabID", url=url)


# ── Copying ──────────────────────────────────────────────────────────────────


def test_an_import_copies_the_chosen_files(world, caplog):
    caplog.set_level(logging.DEBUG)
    done = do_import(world)
    assert (done["status"], done["copied_count"], done["error"]) == ("ready", 4, None)
    assert done["web_url"] == f"https://labid.example.org/{STUDY}"
    prefix = f"lab-imports/{done['id']}/files"
    assert done["location"] == f"s3://{settings.s3.bucket}/{prefix}"
    assert world.bucket.objects == {f"{prefix}/{f.path}": f.content for f in world.lab.files}
    # Read-only towards the platform, and the token stays in the request.
    assert world.lab.methods == {"GET"}
    stored = world.mongo.lab_imports.find_one({"_id": done["id"]})
    assert TOKEN not in repr(stored) and "token=" not in repr(stored)
    assert TOKEN not in caplog.text
    # A signed link opens the file by itself: httpx logs URLs.
    assert "HTTP Request" in caplog.text and "token=" not in caplog.text
    assert stored["files"][0]["dataset_ids"]


def test_a_refused_file_does_not_stop_the_others(world):
    world.lab.files[0].refused = True
    done = do_import(world)
    assert (done["status"], done["copied_count"], done["unavailable_count"]) == ("ready", 3, 1)
    assert done["problems"][0]["path"].endswith("UNIT001.txt.raw.gz")


def test_a_corrupted_download_is_not_kept(world):
    world.lab.files[0].checksum = "0" * 32
    done = do_import(world)
    assert (done["status"], done["failed_count"]) == ("incomplete", 1)
    assert "checksum" in done["problems"][0]["reason"]
    assert len(world.bucket.objects) == 3


def test_a_signed_link_to_an_unlisted_host_is_not_followed(world):
    world.lab.link_base = "https://169.254.169.254"
    done = do_import(world)
    assert done["status"] == "incomplete"
    assert world.lab.downloads == []


def test_files_over_the_limits_are_refused_before_copying(world, monkeypatch):
    monkeypatch.setattr(settings.lab_data, "max_file_bytes", 10)
    ids = [file["id"] for file in listed(world)]
    answer = post(world, "imports", platform="labid", kind="study", scope_id=STUDY, file_ids=ids)
    assert answer.json()["detail"]["code"] == "lab_file_too_large"
    assert world.mongo.lab_imports.count_documents({}) == 0


def test_a_file_outside_the_study_folder_cannot_escape_the_import():
    folder = [["g", "lab"]]
    evil = LabFile(id="abc", name="../../x", location="/g/lab/../../etc/x")
    outside = LabFile(id="abc", name="x.csv", location="/elsewhere/x.csv")
    assert ".." not in importer.relative_path(evil, folder)
    assert importer.relative_path(outside, folder) == "other/abc/x.csv"


# ── Pulling again ────────────────────────────────────────────────────────────


def test_a_pull_brings_new_and_changed_files_only(world):
    done = do_import(world, pick=lambda file: file["path"].endswith(".info_raw"))
    path = f"imports/{done['id']}"
    assert post(world, f"{path}/changes").json() == {
        "new": 0,  # the files left out by choice are not news
        "changed": 0,
        "missing": 0,
        "remaining": 0,
        "outside": 0,
    }
    world.lab.files += counts_unit("UNIT003")
    info = next(f for f in world.lab.files if f.path.endswith("UNIT001.info_raw"))
    info.content += b"UNIT001\tUNIT001_99\t1\t1\t1\n"
    gone = next(f for f in world.lab.files if f.path.endswith("UNIT002.info_raw"))
    world.lab.files.remove(gone)
    world.lab.downloads.clear()
    assert post(world, f"{path}/changes").json() == {
        "new": 2,
        "changed": 1,
        "missing": 1,
        "remaining": 0,
        "outside": 0,
    }
    assert post(world, f"{path}/pull").status_code == 202
    after = world.client.get(f"/lab_data/{path}").json()
    assert (after["status"], after["file_count"]) == ("ready", 4)
    assert len(world.lab.downloads) == 3
    key = f"lab-imports/{done['id']}/files/"
    assert world.bucket.objects[key + info.path] == info.content
    assert key + gone.path in world.bucket.objects  # reported, never removed


def test_an_interrupted_copy_can_be_continued(world):
    done = do_import(world)
    world.mongo.lab_imports.update_one(
        {"_id": done["id"]},
        {
            "$set": {
                "status": "running",
                "files.0.state": "pending",
                "updated_at": utc_now_naive() - timedelta(hours=1),
            }
        },
    )
    path = f"imports/{done['id']}"
    cut = world.client.get(f"/lab_data/{path}").json()
    assert cut["status"] == "incomplete" and "interrupted" in cut["error"]
    world.lab.downloads.clear()
    assert post(world, f"{path}/pull").status_code == 202
    assert world.client.get(f"/lab_data/{path}").json()["status"] == "ready"
    assert len(world.lab.downloads) == 1


def test_a_file_gone_before_it_was_copied_does_not_block_the_import(world):
    done = do_import(world)
    world.mongo.lab_imports.update_one(
        {"_id": done["id"]},
        {"$set": {"status": "incomplete", "files.0.state": "failed", "files.0.id": STUDY}},
    )
    post(world, f"imports/{done['id']}/pull")
    after = world.client.get(f"/lab_data/imports/{done['id']}").json()
    assert (after["status"], after["unavailable_count"]) == ("ready", 1)


def test_one_copy_at_a_time(world):
    done = do_import(world)
    world.mongo.lab_imports.update_one(
        {"_id": done["id"]}, {"$set": {"status": "running", "updated_at": utc_now_naive()}}
    )
    assert post(world, f"imports/{done['id']}/pull").status_code == 409
    ids = [file["id"] for file in listed(world)]
    answer = post(world, "imports", platform="labid", kind="study", scope_id=STUDY, file_ids=ids)
    assert answer.json()["detail"]["code"] == "lab_import_running"


# ── Who may read the copy ────────────────────────────────────────────────────


def reads(user_id=None, project_id=None):
    user = SimpleNamespace(id=user_id) if user_id else None
    return from_run._RunFolderReads(s3_storage=settings.s3, user=user, project_id=project_id)


def can_read(url: str, **who) -> bool:
    try:
        return remote_fetch.s3_read_target(url, reads(**who)).kind == "instance"
    except S3AccessRefused:
        return False


def test_the_copy_is_read_by_its_owner_its_editors_and_nobody_else(world):
    done = do_import(world)
    project = ObjectId()
    world.mongo.projects.insert_one(
        {
            "_id": project,
            "is_public": True,
            "permissions": {"owners": [{"_id": OWNER}], "editors": [{"_id": EDITOR}]},
        }
    )
    url = done["location"]
    assert can_read(url, user_id=OWNER) and can_read(url, user_id=ADMIN)
    assert not can_read(url, user_id=EDITOR) and not can_read(url, project_id=project)
    store.attach_project(url, project)
    assert can_read(url, user_id=EDITOR) and can_read(url, project_id=project)
    assert can_read(f"{url}/UNIT001/counts/UNIT001.info_raw", user_id=EDITOR)
    # A public project's reader is no editor of it.
    assert not can_read(url, user_id=OTHER) and not can_read(url)
    assert not can_read(url, project_id=ObjectId())
    stored = world.mongo.projects.find_one({"_id": project})
    assert stored["data_management_platform_project_url"] == done["web_url"]


@pytest.mark.parametrize(
    "tail",
    ["", "lab-imports", "lab-imports/", "{id}", "lab-imports/{id}/../../64/x", "lab-imports/{id}x"],
)
def test_the_rest_of_the_instance_bucket_stays_refused(world, tail):
    done = do_import(world)
    url = f"s3://{settings.s3.bucket}/{tail.format(id=done['id'])}"
    assert not can_read(url, user_id=ADMIN)


def test_an_import_in_another_bucket_is_not_one():
    assert lab_import_id(f"s3://elsewhere/lab-imports/{'a' * 32}/files", settings.s3) is None


def test_another_user_does_not_see_the_import(world):
    done = do_import(world)
    world.user = OTHER
    path = f"/lab_data/imports/{done['id']}"
    assert world.client.get(path).status_code == 404
    assert post(world, f"imports/{done['id']}/pull").status_code == 404
    assert world.client.delete(path).status_code == 404


# ── Life of an import ────────────────────────────────────────────────────────


def test_the_copy_goes_with_its_last_project(world):
    done = do_import(world)
    first, second = ObjectId(), ObjectId()
    for project in (first, second):
        store.attach_project(done["location"], project)
    assert world.client.delete(f"/lab_data/imports/{done['id']}").status_code == 409
    store.detach_project(first)
    assert world.bucket.objects
    store.detach_project(str(second))
    assert not world.bucket.objects and world.mongo.lab_imports.count_documents({}) == 0


def test_only_an_abandoned_import_is_dropped(world):
    kept, dropped = do_import(world), do_import(world)
    store.attach_project(kept["location"], ObjectId())
    world.mongo.lab_imports.update_many(
        {}, {"$set": {"updated_at": utc_now_naive() - timedelta(days=30)}}
    )
    store.drop_abandoned()
    assert [doc["_id"] for doc in world.mongo.lab_imports.find()] == [kept["id"]]
    assert not any(dropped["id"] in key for key in world.bucket.objects)


def test_off_by_default_and_404_when_off(world, monkeypatch):
    assert LabDataConfig().enabled is False
    monkeypatch.setattr(settings.lab_data, "enabled", False)
    assert world.client.get("/lab_data/platforms").status_code == 404


def test_public_mode_visitors_cannot_import(world, monkeypatch):
    monkeypatch.setattr(type(settings.auth), "is_public_mode", property(lambda _self: True))
    assert world.client.get("/lab_data/platforms").status_code == 403
    world.user = ADMIN
    assert world.client.get("/lab_data/platforms").status_code == 200


# ── What the security review found ───────────────────────────────────────────


def file_at(location: str) -> LabFile:
    return LabFile(id="abc", name=location.rsplit("/", 1)[-1], location=location)


def test_a_unit_added_after_a_single_one_keeps_its_folders():
    bases = importer.base_folders([file_at("/g/lab/UNIT001/counts/a.txt")])
    assert importer.relative_path(file_at("/g/lab/UNIT001/counts/a.txt"), bases) == "a.txt"
    later = file_at("/g/lab/UNIT002/counts/b.txt")
    assert importer.relative_path(later, bases) == "UNIT002/counts/b.txt"
    assert importer._is_outside(later, bases)


def test_files_on_two_storages_do_not_show_the_platform_paths():
    files = [file_at(p) for p in ("/g/lab/a/1.txt", "/g/lab/b/2.txt", "/scratch/me/c/3.txt")]
    bases = importer.base_folders(files)
    paths = [importer.relative_path(file, bases) for file in files]
    assert paths == ["a/1.txt", "b/2.txt", "storage-2/3.txt"]


def test_two_requests_at_once_start_one_copy(world, monkeypatch):
    done = do_import(world)
    # Both requests passed the first check before either was recorded.
    monkeypatch.setattr(importer, "_assert_can_copy", lambda _owner: None)
    world.mongo.lab_imports.update_one({"_id": done["id"]}, {"$set": {"status": "running"}})
    ids = [file["id"] for file in listed(world)]
    answer = post(world, "imports", platform="labid", kind="study", scope_id=STUDY, file_ids=ids)
    assert answer.json()["detail"]["code"] == "lab_import_running"
    assert world.mongo.lab_imports.count_documents({}) == 1


def test_copies_and_stored_bytes_are_bounded(world, monkeypatch):
    done = do_import(world)
    ids = [file["id"] for file in listed(world)]
    scope = {"platform": "labid", "kind": "study", "scope_id": STUDY, "file_ids": ids}
    monkeypatch.setattr(settings.lab_data, "max_user_bytes", done["total_bytes"] + 1)
    assert post(world, "imports", **scope).json()["detail"]["code"] == "lab_quota"
    monkeypatch.setattr(settings.lab_data, "max_copies", 1)
    world.mongo.lab_imports.update_one({}, {"$set": {"status": "running", "owner_id": OTHER}})
    assert post(world, "imports", **scope).json()["detail"]["code"] == "lab_busy"


def test_deleting_the_project_during_a_copy_leaves_nothing_behind(world, monkeypatch):
    done = do_import(world)
    project = ObjectId()
    store.attach_project(done["location"], project)
    world.lab.files += counts_unit("UNIT003")
    copy_one = importer._copy_one

    def delete_meanwhile(source, import_id, entry):
        store.detach_project(project)
        return copy_one(source, import_id, entry)

    monkeypatch.setattr(importer, "_copy_one", delete_meanwhile)
    post(world, f"imports/{done['id']}/pull")
    assert world.bucket.objects == {}
    assert world.mongo.lab_imports.count_documents({}) == 0


def test_an_import_being_deleted_takes_no_project(world):
    done = do_import(world)
    world.mongo.lab_imports.update_one({}, {"$set": {"status": "deleting"}})
    assert store.attach_project(done["location"], ObjectId()) is False
    assert not can_read(done["location"], user_id=OWNER)
    assert world.client.get(f"/lab_data/imports/{done['id']}").status_code == 404


def test_a_refused_pull_leaves_the_import_as_it_was(world, monkeypatch):
    done = do_import(world)
    world.lab.files += counts_unit("UNIT003")
    monkeypatch.setattr(settings.lab_data, "max_import_bytes", done["total_bytes"])
    answer = post(world, f"imports/{done['id']}/pull")
    assert answer.json()["detail"]["code"] == "lab_import_too_large"
    after = world.client.get(f"/lab_data/imports/{done['id']}").json()
    assert (after["status"], after["file_count"]) == ("ready", 4)


def test_a_file_refused_once_is_asked_for_again(world):
    world.lab.files[0].refused = True
    done = do_import(world)
    world.lab.files[0].refused = False
    assert post(world, f"imports/{done['id']}/changes").json()["remaining"] == 1
    post(world, f"imports/{done['id']}/pull")
    after = world.client.get(f"/lab_data/imports/{done['id']}").json()
    assert (after["copied_count"], after["unavailable_count"]) == (4, 0)


def test_an_editor_of_one_project_cannot_change_what_another_reads(world):
    done = do_import(world)
    mine, other = ObjectId(), ObjectId()
    editors = {"owners": [], "editors": [{"_id": EDITOR}]}
    world.mongo.projects.insert_one({"_id": mine, "permissions": editors})
    store.attach_project(done["location"], mine)
    world.user = EDITOR
    assert post(world, f"imports/{done['id']}/pull").status_code == 202
    assert not store.may_make_project(done["location"], EDITOR)
    world.mongo.projects.insert_one({"_id": other, "permissions": {"owners": [{"_id": OWNER}]}})
    store.attach_project(done["location"], other)
    answer = post(world, f"imports/{done['id']}/pull")
    assert answer.json()["detail"]["code"] == "lab_import_shared"


def test_an_unattached_import_can_be_found_again_by_its_owner_only(world):
    done = do_import(world)
    assert [i["id"] for i in world.client.get("/lab_data/imports").json()] == [done["id"]]
    world.user = ADMIN
    assert world.client.get("/lab_data/imports").json() == []


@pytest.mark.parametrize(
    "folder", ["lab-imports", "lab-imports/", f"/lab-imports/{'a' * 32}/files"]
)
def test_an_image_collection_cannot_claim_the_copies(world, folder):
    """Its folder is deleted, exported and served with its project."""
    url = f"s3://{settings.s3.bucket}/{folder}"
    assert project_bundle.image_base_prefix(url, settings.s3.bucket) is None
    props = {"s3_base_folder": url}
    collection = {"config": {"type": "image", "dc_specific_properties": props}}
    world.mongo.projects.insert_one({"workflows": [{"data_collections": [collection]}]})
    assert files_routes._image_dc_project_candidates() == []


def test_projects_know_when_their_files_are_being_replaced(world):
    done, project = do_import(world), ObjectId()
    store.attach_project(done["location"], project)
    assert not store.is_copying(str(project))
    world.mongo.lab_imports.update_one({}, {"$set": {"status": "running"}})
    assert store.is_copying(str(project))


# ── Finding a study among many ───────────────────────────────────────────────


def browse(world, **query) -> list[dict]:
    answer = post(world, "browse", platform="labid", **query)
    assert answer.status_code == 200, answer.text
    return answer.json()["items"]


def test_a_study_says_whose_it_is_and_what_it_holds(world):
    study = next(item for item in browse(world) if item["id"] == STUDY)
    assert (study["owner"], study["lab"]) == ("Ada Example", "Example lab")
    assert (study["parent"], study["parent_id"]) == ("Example project", PROJECT)
    assert study["created"] and study["modified"]
    assert study["web_url"] == f"https://labid.example.org/{STUDY}"
    # An empty field or annotation is not shown.
    assert {d["name"]: d["value"] for d in study["details"]} == {
        "Design": "cell type comparison design",
        "Contributors": "Grace Sample",
        "Organism": "Homo sapiens",
        "Bin size": "200 kb",
    }
    project = next(p for p in browse(world, kind="project") if p["id"] == PROJECT)
    assert project["study_count"] == 2


@pytest.mark.parametrize(
    ("whose", "found"),
    [
        ("mine", {STUDY}),
        ("lab", {STUDY, EMPTY_STUDY}),
        ("all", {STUDY, EMPTY_STUDY, OTHER_STUDY}),
    ],
)
def test_studies_are_narrowed_to_mine_or_my_lab(world, whose, found):
    assert {item["id"] for item in browse(world, whose=whose)} == found


def test_the_studies_of_a_project_leave_out_its_namesake(world):
    assert {i["id"] for i in browse(world, project_id=PROJECT)} == {STUDY, EMPTY_STUDY}
    assert {i["id"] for i in browse(world, project_id=OTHER_PROJECT)} == {OTHER_STUDY}


def test_datasets_describe_their_files(world):
    scope = {"platform": "labid", "kind": "study", "scope_id": STUDY}
    datasets = post(world, "datasets", **scope).json()
    by_id = {d["id"]: {x["name"]: x["value"] for x in d["details"]} for d in datasets}
    first = next(file for file in listed(world) if file["path"].startswith("UNIT001"))
    assert first["format"] in ("TSV", "TXT")
    said = by_id[first["dataset_ids"][0]]
    assert said["Sample"] == "Sample A"
    assert len(said["Sample ID"]) == len(said["Assay ID"]) == 36
    assert said["Cell line"] == "LINE-1"
    assert "Workflow" not in said and "QC" not in said  # nothing said of them
    assert post(world, "datasets", **{**scope, "scope_id": EMPTY_STUDY}).json() == []


def test_an_address_or_an_id_finds_its_record_whatever_the_tab(world):
    pasted = f"https://labid.example.org/core/study/{OTHER_STUDY}"
    # Neither the tab nor the "mine" filter hides what was asked for by name.
    found = browse(world, kind="collection", whose="mine", search=pasted)
    assert [(item["kind"], item["id"]) for item in found] == [("study", OTHER_STUDY)]
    assert browse(world, search="00000000-0000-4000-8000-000000000000") == []


def make_project(world, imported: dict, owner=OWNER) -> ObjectId:
    project_id = ObjectId()
    world.mongo.projects.insert_one(
        {"_id": project_id, "name": "Counts", "permissions": {"owners": [{"_id": owner}]}}
    )
    assert store.attach_project(imported["location"], project_id)
    return project_id


def test_a_study_already_imported_links_to_the_projects_the_reader_can_open(world):
    project_id = make_project(world, do_import(world))
    made = {item["id"]: item["projects"] for item in browse(world)}
    assert made[STUDY] == [{"id": str(project_id), "name": "Counts"}]
    assert made[EMPTY_STUDY] == []
    world.user = OTHER
    assert all(item["projects"] == [] for item in browse(world))


# ── Sharing with the lab ─────────────────────────────────────────────────────


def share(world, imported: dict, on: bool = True):
    return world.client.put(f"/lab_data/imports/{imported['id']}/share", json={"share": on})


def viewers(world, project_id: ObjectId) -> list[dict]:
    project = world.mongo.projects.find_one({"_id": project_id})
    return project["permissions"].get("group_viewers", [])


def test_a_project_is_opened_to_the_lab_only_when_asked(world):
    group_id = world.mongo.groups.insert_one(
        {"name": "Example lab", "users_ids": [OWNER, OTHER]}
    ).inserted_id
    imported = do_import(world)
    assert (imported["lab_group"], imported["share_with_lab"]) == ("Example lab", False)
    assert viewers(world, make_project(world, imported)) == []
    assert share(world, imported).json()["share_with_lab"] is True
    project_id = make_project(world, imported)
    assert viewers(world, project_id) == [{"_id": group_id, "name": "Example lab"}]
    project = world.mongo.projects.find_one({"_id": project_id})
    reader = SimpleNamespace(id=OTHER, is_admin=False, is_anonymous=False)
    assert store.has_permission(project, reader, "viewer", [group_id])
    assert not store.has_permission(project, reader, "editor", [group_id])


def test_a_lab_the_owner_is_not_in_here_cannot_be_given_access(world):
    world.mongo.groups.insert_one({"name": "Example lab", "users_ids": [OTHER]})
    imported = do_import(world)
    assert imported["lab_group"] is None
    assert share(world, imported).status_code == 422


def test_leaving_the_lab_before_the_project_is_made_shares_nothing(world):
    world.mongo.groups.insert_one({"name": "Example lab", "users_ids": [OWNER]})
    imported = do_import(world)
    share(world, imported)
    world.mongo.groups.update_one({}, {"$set": {"users_ids": []}})
    assert viewers(world, make_project(world, imported)) == []


def test_only_the_owner_of_an_import_decides_to_share_it(world):
    world.mongo.groups.insert_one({"name": "Example lab", "users_ids": [OWNER, ADMIN]})
    imported = do_import(world)
    world.user = ADMIN
    assert share(world, imported).status_code == 403


# ── A token kept in the profile ──────────────────────────────────────────────


@pytest.fixture
def remembering(world, monkeypatch, tmp_path):
    monkeypatch.setattr(settings.lab_data, "remember_tokens", True)
    monkeypatch.setattr(settings.auth, "keys_dir", tmp_path)
    return world


def keep(world, token: str = TOKEN):
    return post(world, "connections", platform="labid", token=token)


def platform_out(world) -> dict:
    return world.client.get("/lab_data/platforms").json()[0]


def test_tokens_are_not_kept_unless_the_instance_says_so(world):
    assert keep(world).status_code == 404
    assert platform_out(world)["can_remember"] is False
    assert post(world, "browse", platform="labid", token="").status_code == 422


def test_a_kept_token_is_used_and_never_shown(remembering):
    world = remembering
    assert keep(world).status_code == 204
    shown = platform_out(world)["connection"]
    assert shown["username"] == "ada"
    assert TOKEN not in str(shown)
    assert TOKEN not in str(world.mongo.lab_connections.find_one())
    assert len(browse(world, token="")) == 3
    files = post(world, "files", platform="labid", kind="study", scope_id=STUDY, token="").json()
    ids = [file["id"] for file in files["files"]]
    started = post(
        world, "imports", platform="labid", kind="study", scope_id=STUDY, file_ids=ids, token=""
    )
    path = f"imports/{started.json()['id']}"
    assert world.client.get(f"/lab_data/{path}").json()["status"] == "ready"
    assert post(world, f"{path}/changes", token="").status_code == 200
    assert post(world, f"{path}/pull", token="").status_code == 202
    assert world.lab.methods == {"GET"}


def test_a_kept_token_serves_its_owner_only(remembering):
    world = remembering
    keep(world)
    world.user = OTHER
    assert platform_out(world)["connection"] is None
    refused = post(world, "browse", platform="labid", token="")
    assert refused.json()["detail"]["code"] == "lab_token_missing"


def test_a_token_the_platform_refuses_is_not_kept(remembering):
    world = remembering
    assert keep(world, "f" * 40).status_code == 422
    assert world.mongo.lab_connections.count_documents({}) == 0
    keep(world)
    world.lab.token = "e" * 40  # revoked on the platform
    refused = post(world, "browse", platform="labid", token="")
    assert refused.json()["detail"]["code"] == "lab_token_refused"
    assert world.mongo.lab_connections.count_documents({}) == 0


def test_a_wrong_token_typed_leaves_the_kept_one(remembering):
    world = remembering
    keep(world)
    assert post(world, "browse", platform="labid", token="f" * 40).status_code == 422
    assert platform_out(world)["connection"]


def test_a_kept_token_does_not_follow_the_platform_to_another_address(remembering, monkeypatch):
    world = remembering
    keep(world)
    moved = PLATFORM.model_copy(update={"url": "https://elsewhere.example.org"})
    monkeypatch.setattr(settings.lab_data, "platforms", [moved])
    sent = len(world.lab.authorizations)
    assert post(world, "browse", platform="labid", token="").status_code == 422
    assert len(world.lab.authorizations) == sent


def test_a_connection_ends_with_its_token_its_user_or_the_setting(remembering, monkeypatch):
    world = remembering
    assert connections._expiry("e30.eyJleHAiOjE3MDAwMDAwMDB9.x").year == 2023
    assert connections._expiry(TOKEN) is None
    keep(world)
    world.mongo.lab_connections.update_one(
        {}, {"$set": {"expires_at": utc_now_naive() - timedelta(seconds=1)}}
    )
    assert platform_out(world)["connection"] is None
    keep(world)
    assert world.client.delete("/lab_data/connections/labid").status_code == 204
    assert platform_out(world)["connection"] is None
    keep(world)
    connections.forget_user(OWNER)
    assert world.mongo.lab_connections.count_documents({}) == 0
    keep(world)
    connections.clean_up()
    assert platform_out(world)["connection"]
    world.mongo.users.delete_one({"_id": OWNER})
    connections.clean_up()
    assert world.mongo.lab_connections.count_documents({}) == 0
    keep(world)
    monkeypatch.setattr(settings.lab_data, "remember_tokens", False)
    connections.clean_up()
    assert world.mongo.lab_connections.count_documents({}) == 0
