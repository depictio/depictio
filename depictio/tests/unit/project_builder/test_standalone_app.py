"""``depictio project-builder <dir>``: the standalone server on one folder.

It serves the main viewer bundle with the builder's mode tag, the builder
routes at the main API's paths, and its own context/plan/write routes, for
the folder it was started on and no other, to loopback callers only. It must
never import the server stack (``depictio.api.main``, MongoDB, Celery).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from depictio.project_builder import bundle  # noqa: E402
from depictio.project_builder.routes import BUILDER_PREFIX  # noqa: E402
from depictio.project_builder.standalone import MODE_META, create_app  # noqa: E402

P = BUILDER_PREFIX


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    base = tmp_path / "results"
    (base / "star" / "S1").mkdir(parents=True)
    (base / "star" / "S2").mkdir(parents=True)
    (base / "star" / "S1" / "quant.tsv").write_text("gene\tcount\nA\t1\n")
    (base / "star" / "S2" / "quant.tsv").write_text("gene\tcount\nB\t2\n")
    (base / "samplesheet.csv").write_text("sample,condition\nS1,ctrl\nS2,treat\n")
    (base / ".hidden").mkdir()
    return base


@pytest.fixture
def viewer_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "index-abc.js").write_text("console.log(1)")
    (dist / "index.html").write_text(
        "<!doctype html><html><head><title>Depictio</title></head></html>"
    )
    return dist


@pytest.fixture
def client(folder: Path, viewer_dist: Path, tmp_path: Path) -> TestClient:
    app = create_app(folder, viewer_dist=viewer_dist, out_dir=tmp_path / "bundle")
    return TestClient(app, base_url="http://127.0.0.1:8129")


def _spec(folder: Path) -> dict:
    return {"data_root": str(folder)}


SHEET = {
    "tag": "sheet",
    "type": "table",
    "mode": "single",
    "path": "samplesheet.csv",
    "props": {"kind": "table", "format": "csv", "separator": ","},
}
QUANT = {
    "tag": "quant",
    "type": "table",
    "mode": "recursive",
    "regex": r"^star/[^/]+/quant\.tsv$",
    "props": {"kind": "table", "format": "tsv", "separator": "\t"},
}


def _template(client: TestClient, *dcs: dict) -> dict:
    draft = {"name": "Lab QC", "workflows": [{"name": "main", "data_collections": list(dcs)}]}
    response = client.post(f"{P}/template", json={"draft": draft})
    assert response.status_code == 200, response.text
    return response.json()["template"]


def test_the_spa_is_served_with_the_mode_tag(client: TestClient):
    page = client.get("/projects/build")
    assert page.status_code == 200
    assert MODE_META in page.text
    assert page.headers["cache-control"].startswith("no-cache")
    assert client.get("/anything/else").text == page.text
    assert client.get("/", follow_redirects=False).headers["location"] == "/projects/build"
    assert client.get("/dashboard/assets/index-abc.js").status_code == 200


def test_unknown_api_paths_are_404_not_the_spa(client: TestClient):
    assert client.get("/depictio/api/v1/projects/nope").status_code == 404


def test_context_names_the_folder_and_the_project_file(client: TestClient, folder: Path, tmp_path):
    context = client.get(f"{P}/context").json()
    project_file = tmp_path / "bundle" / "project.yaml"
    assert context == {
        "mode": "standalone",
        "data_root": str(folder.resolve()),
        "out_dir": str(tmp_path / "bundle"),
        "project_file": str(project_file),
        "launch_dir": str(Path.cwd().resolve()),
        "home": str(Path.home()),
        "writable": True,
        "ingest_command": f"depictio ingest --project-config-path {project_file}",
        "watch_command": f"depictio watch --project-config-path {project_file}",
    }


def test_the_commands_are_relative_to_where_the_builder_was_started(
    folder: Path, viewer_dist: Path
):
    """Started from the folder's parent, the commands say ``results/project.yaml``; the
    path of the written file stays absolute."""
    app = create_app(folder, viewer_dist=viewer_dist, launch_dir=folder.parent)
    client = TestClient(app, base_url="http://127.0.0.1:8129")
    context = client.get(f"{P}/context").json()
    assert context["launch_dir"] == str(folder.parent.resolve())
    assert context["project_file"] == str(folder.resolve() / "project.yaml")
    assert context["ingest_command"] == "depictio ingest --project-config-path results/project.yaml"
    assert context["watch_command"] == "depictio watch --project-config-path results/project.yaml"
    template = _template(client, SHEET)
    written = client.post(f"{P}/write", json={"template": template}).json()
    assert written["path"] == str(folder.resolve() / "project.yaml")
    assert written["ingest_command"] == context["ingest_command"]
    # Started somewhere else, the same file is named absolutely.
    elsewhere = TestClient(
        create_app(folder, viewer_dist=viewer_dist, launch_dir=folder.parent / "other"),
        base_url="http://127.0.0.1:8129",
    )
    command = elsewhere.get(f"{P}/context").json()["ingest_command"]
    assert command == f"depictio ingest --project-config-path {folder.resolve() / 'project.yaml'}"


def test_the_project_file_goes_in_the_folder_itself_by_default(folder: Path, viewer_dist: Path):
    app = create_app(folder, viewer_dist=viewer_dist)
    client = TestClient(app, base_url="http://127.0.0.1:8129")
    context = client.get(f"{P}/context").json()
    assert context["out_dir"] == str(folder.resolve())
    assert context["writable"] is True
    project_file = folder.resolve() / "project.yaml"
    assert context["ingest_command"] == f"depictio ingest --project-config-path {project_file}"
    assert context["watch_command"] == f"depictio watch --project-config-path {project_file}"

    template = _template(client, SHEET, QUANT)
    written = client.post(f"{P}/write", json={"template": template})
    assert written.status_code == 200, written.text
    assert written.json()["path"] == str(project_file)
    text = project_file.read_text()
    assert written.json()["yaml"] == text
    assert "{DATA_ROOT}" not in text
    assert f"{folder.resolve()}/samplesheet.csv" in text
    assert "template" not in yaml.safe_load(text)
    assert not (folder / ".depictio").exists()


def test_a_read_only_folder_writes_under_the_home(
    folder: Path, viewer_dist: Path, tmp_path: Path, monkeypatch
):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    real = os.access
    monkeypatch.setattr(
        bundle.os,
        "access",
        lambda path, mode, *a, **k: (
            False
            if str(path) == str(folder.resolve()) and mode & os.W_OK
            else real(path, mode, *a, **k)
        ),
    )
    app = create_app(folder, viewer_dist=viewer_dist)
    client = TestClient(app, base_url="http://127.0.0.1:8129")
    context = client.get(f"{P}/context").json()
    assert Path(context["out_dir"]).parent == home / ".depictio" / "builder"
    written = client.post(f"{P}/write", json={"template": _template(client, SHEET)})
    assert written.status_code == 200, written.text
    assert Path(written.json()["path"]) == Path(context["out_dir"]) / "project.yaml"
    assert not (folder / "project.yaml").exists()


def test_a_manifest_goes_next_to_the_project_file_in_the_folder(folder: Path, viewer_dist: Path):
    (folder / "tracks").mkdir()
    (folder / "tracks" / "S1.bw").write_bytes(b"x")
    client = TestClient(
        create_app(folder, viewer_dist=viewer_dist), base_url="http://127.0.0.1:8129"
    )
    made = client.post(
        f"{P}/tracks_manifest", json={"root": _spec(folder), "files": ["tracks/S1.bw"]}
    ).json()
    written = client.post(f"{P}/write_manifest", json={"name": "tracks", "tsv": made["tsv"]})
    assert written.json() == {"path": "tracks.tsv"}
    assert (folder / "tracks.tsv").read_text() == made["tsv"]


def test_capabilities_cannot_know_the_server_s_realtime(client: TestClient):
    body = client.get(f"{P}/capabilities").json()
    assert body["mode"] == "standalone"
    assert body["realtime"]["events_enabled"] is None
    assert "real-time events on" in body["realtime"]["reason"]


def test_a_track_manifest_is_written_inside_the_folder(folder: Path, viewer_dist: Path):
    (folder / "tracks").mkdir()
    (folder / "tracks" / "S1.bw").write_bytes(b"x")
    app = create_app(folder, viewer_dist=viewer_dist, out_dir=folder / ".depictio" / "template")
    client = TestClient(app, base_url="http://127.0.0.1:8129")
    made = client.post(
        f"{P}/tracks_manifest", json={"root": _spec(folder), "files": ["tracks/S1.bw"]}
    ).json()
    written = client.post(f"{P}/write_manifest", json={"name": "tracks", "tsv": made["tsv"]})
    assert written.status_code == 200
    assert written.json() == {"path": ".depictio/template/tracks.tsv"}
    assert (folder / ".depictio" / "template" / "tracks.tsv").read_text() == made["tsv"]
    again = client.post(f"{P}/write_manifest", json={"name": "tracks", "tsv": made["tsv"]})
    assert (again.status_code, again.json()["code"]) == (409, "manifest_exists")


def test_an_output_folder_outside_the_served_one_holds_no_manifest(client: TestClient):
    response = client.post(f"{P}/write_manifest", json={"name": "tracks", "tsv": "a\n"})
    assert (response.status_code, response.json()["code"]) == (409, "manifest_outside_root")


def test_tree_lists_one_level_without_hidden_entries(client: TestClient, folder: Path):
    listing = client.post(f"{P}/tree", json={"root": _spec(folder), "path": ""}).json()
    names = [entry["name"] for entry in listing["entries"]]
    assert names == ["star", "samplesheet.csv"]
    assert listing["is_remote"] is False


def test_another_folder_is_refused(client: TestClient, tmp_path: Path):
    response = client.post(f"{P}/tree", json={"root": {"data_root": str(tmp_path)}, "path": ""})
    assert response.status_code == 400
    assert response.json()["code"] == "builder_root_other"


@pytest.mark.parametrize("path", ["../", "/etc", "star/../../x"])
def test_paths_leaving_the_folder_are_refused(client: TestClient, folder: Path, path: str):
    response = client.post(f"{P}/tree", json={"root": _spec(folder), "path": path})
    assert response.status_code == 400
    assert response.json()["code"] == "builder_path_refused"


def test_match_lists_what_the_scan_would_ingest(client: TestClient, folder: Path):
    result = client.post(f"{P}/match", json={"root": _spec(folder), "collection": QUANT}).json()
    assert result["files"] == ["star/S1/quant.tsv", "star/S2/quant.tsv"]
    assert result["consistent"] is True
    assert result["schema"] == {"gene": "String", "count": "Int64"}


def test_links_check_suggests_and_checks_the_links_of_the_draft(client: TestClient, folder: Path):
    (folder / "star" / "S1" / "quant.tsv").write_text("sample\tcount\nS1\t1\nS2\t3\n")
    (folder / "star" / "S2" / "quant.tsv").write_text("sample\tcount\nS3\t2\n")
    quant = {**QUANT, "regex": r"^star/[^/]+/quant\.tsv$"}
    body = {
        "root": _spec(folder),
        "collections": [
            {"collection": SHEET, "files": ["samplesheet.csv"]},
            {"collection": quant, "files": ["star/S1/quant.tsv", "star/S2/quant.tsv"]},
        ],
        "links": [
            {"source_tag": "sheet", "source_column": "sample", "target_tag": "quant"},
            {
                "source_tag": "sheet",
                "source_column": "condition",
                "target_tag": "quant",
                "target_field": "sample",
            },
        ],
    }
    answer = client.post(f"{P}/links_check", json=body)
    assert answer.status_code == 200
    result = answer.json()
    assert set(result) == {"suggestions", "checks", "columns", "pairs", "collections"}
    first, second = result["checks"]
    # The sheet lists S1 and S2; the quant files hold S1, S2 and S3.
    assert (first["status"], first["matched"], first["total"]) == ("full", 2, 2)
    assert second["status"] == "none"
    assert second["source_examples"] == ["ctrl", "treat"]
    # Already linked: nothing left to suggest.
    assert result["suggestions"] == []

    fresh = client.post(f"{P}/links_check", json={**body, "links": []}).json()
    assert [
        (s["source_tag"], s["source_column"], s["target_tag"], s["target_field"])
        for s in fresh["suggestions"]
    ] == [("sheet", "sample", "quant", "sample")]


def test_links_check_refuses_a_path_outside_the_folder(client: TestClient, folder: Path):
    body = {
        "root": _spec(folder),
        "collections": [{"collection": SHEET, "files": ["../secret.csv"]}],
    }
    response = client.post(f"{P}/links_check", json=body)
    assert response.status_code == 400
    assert response.json()["code"] == "builder_path_refused"


def test_links_check_serves_the_served_folder_only(client: TestClient, tmp_path: Path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    response = client.post(
        f"{P}/links_check",
        json={"root": _spec(other), "collections": []},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "builder_root_other"


def test_plan_then_write_then_overwrite(client: TestClient, folder: Path, tmp_path: Path):
    template = _template(client, SHEET, QUANT)
    plan = client.post(f"{P}/plan", json={"template": template}).json()
    assert plan["template_id"] == "custom/lab-qc"
    assert plan["dry_run"] is True
    assert {row["data_collection_tag"]: row["matched"] for row in plan["data_collections"]} == {
        "sheet": 1,
        "quant": 2,
    }

    written = client.post(f"{P}/write", json={"template": template})
    assert written.status_code == 200
    project_file = tmp_path / "bundle" / "project.yaml"
    assert written.json()["path"] == str(project_file)
    assert f"{folder.resolve()}/samplesheet.csv" in project_file.read_text()
    assert "{DATA_ROOT}" not in project_file.read_text()
    assert written.json()["ingest_command"] == (
        f"depictio ingest --project-config-path {project_file}"
    )
    assert written.json()["watch_command"] == (
        f"depictio watch --project-config-path {project_file}"
    )

    again = client.post(f"{P}/write", json={"template": template})
    assert again.status_code == 409 and again.json()["code"] == "bundle_exists"
    replaced = client.post(f"{P}/write", json={"template": template, "overwrite": True})
    assert replaced.status_code == 200
    assert (tmp_path / "bundle" / "project.yaml.bak").is_file()


def test_the_template_can_still_be_written_on_request(
    client: TestClient, folder: Path, tmp_path: Path
):
    template = _template(client, SHEET)
    written = client.post(f"{P}/write", json={"template": template, "kind": "template"})
    assert written.status_code == 200, written.text
    bundle = tmp_path / "bundle" / "template.yaml"
    assert written.json()["path"] == str(bundle)
    assert "{DATA_ROOT}/samplesheet.csv" in bundle.read_text()
    assert written.json()["ingest_command"] == (
        f"depictio ingest {folder.resolve()} --template {bundle}"
    )
    assert not (tmp_path / "bundle" / "project.yaml").exists()


def test_write_refuses_an_invalid_template(client: TestClient):
    response = client.post(f"{P}/write", json={"template": {"name": "x"}})
    assert response.status_code == 422
    assert response.json()["code"] == "inline_template_invalid"


def test_file_preview_shim(client: TestClient, folder: Path):
    body = {
        "data_root": str(folder),
        "location": str(folder / "samplesheet.csv"),
        "infer_types": True,
    }
    preview = client.post("/depictio/api/v1/projects/run_file_preview", json=body).json()
    assert preview["columns"] == ["sample", "condition"]
    assert preview["dtypes"] == {"sample": "String", "condition": "String"}
    outside = {**body, "location": "/etc/hostname"}
    refused = client.post("/depictio/api/v1/projects/run_file_preview", json=outside)
    assert refused.status_code == 422 and refused.json()["code"] == "location_outside_run"


def test_file_preview_follows_the_separator_the_reader_picks(client: TestClient, folder: Path):
    """A ';' file is read with its own separator, sniffed or chosen; a bad one is refused."""
    (folder / "semi.csv").write_bytes(b"sample;reads\nS1;1\n")
    url = "/depictio/api/v1/projects/run_file_preview"
    body = {"data_root": str(folder), "location": str(folder / "semi.csv")}
    assert client.post(url, json=body).json()["columns"] == ["sample", "reads"]
    forced = client.post(url, json={**body, "separator": ","}).json()
    assert forced["columns"] == ["sample;reads"]
    chosen = client.post(url, json={**body, "separator": ";"}).json()
    assert chosen["columns"] == ["sample", "reads"]
    assert client.post(url, json={**body, "separator": ";;"}).status_code == 422


def test_a_non_loopback_host_is_refused(folder: Path, viewer_dist: Path):
    app = create_app(folder, viewer_dist=viewer_dist)
    rebinding = TestClient(app, base_url="http://attacker.example:8129")
    response = rebinding.get(f"{P}/context")
    assert response.status_code == 403
    assert response.json()["code"] == "non_loopback_host"
    assert TestClient(app, base_url="http://localhost:8129").get(f"{P}/context").status_code == 200


def test_the_host_check_is_off_when_serving_another_address(folder: Path, viewer_dist: Path):
    app = create_app(folder, viewer_dist=viewer_dist, allowed_hosts=None)
    remote = TestClient(app, base_url="http://builder.lab.example:8129")
    assert remote.get(f"{P}/context").status_code == 200


def test_the_standalone_app_never_imports_the_server_stack():
    # Beanie itself is a base dependency (depictio.models imports it); what must
    # stay out is the API app, its MongoDB connection and the worker.
    code = (
        "import sys; from pathlib import Path\n"
        "import depictio.project_builder.standalone as s\n"
        "bad = [m for m in ('depictio.api.main', 'depictio.api.v1.db', 'celery')"
        " if m in sys.modules]\n"
        "print(','.join(bad))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == ""
