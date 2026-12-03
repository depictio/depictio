"""``--base-url``: the standalone builder behind a sub-path reverse proxy."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from depictio.project_builder.routes import BUILDER_PREFIX  # noqa: E402
from depictio.project_builder.standalone import create_app, normalize_base_url  # noqa: E402

BASE = "/user/x/proxy/8129"
INDEX = (
    "<!doctype html><html><head><title>Depictio</title>"
    '<link rel="icon" href="/dashboard/favicon.svg">'
    '<script type="module" src="/dashboard/assets/index.js"></script>'
    '<link rel="stylesheet" href="/dashboard/assets/a.css"></head></html>'
)
JS = 'fetch("/depictio/api/v1/x");const p=e=>"/dashboard/"+e;const l=`/dashboard/logos/${n}`;'
CSS = "a{background:url('/dashboard/assets/img.png')}"
PNG = b"\x89PNG/dashboard/"


@pytest.fixture
def viewer_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX)
    (dist / "assets" / "index.js").write_text(JS)
    (dist / "assets" / "a.css").write_text(CSS)
    (dist / "assets" / "img.png").write_bytes(PNG)
    (tmp_path / "secret.js").write_text("secret")
    return dist


def _client(tmp_path: Path, viewer_dist: Path, base: str) -> TestClient:
    folder = tmp_path / "data"
    folder.mkdir(exist_ok=True)
    app = create_app(folder, viewer_dist=viewer_dist, out_dir=tmp_path / "bundle", base_url=base)
    return TestClient(app, base_url="http://127.0.0.1:8129", follow_redirects=False)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("", ""), ("/", ""), ("a/b/", "/a/b"), (BASE, BASE), (f"{BASE}/", BASE)],
)
def test_normalize_base_url(raw, expected):
    assert normalize_base_url(raw) == expected


def test_with_a_base_the_index_and_the_js_and_css_are_prefixed(tmp_path, viewer_dist):
    client = _client(tmp_path, viewer_dist, BASE)
    html = client.get("/projects/build").text
    assert f'src="{BASE}/dashboard/assets/index.js"' in html
    assert f'href="{BASE}/dashboard/favicon.svg"' in html
    assert 'name="depictio-mode"' in html

    js = client.get("/dashboard/assets/index.js")
    assert js.headers["content-type"].startswith("text/javascript")
    assert js.text == (
        f'fetch("{BASE}/depictio/api/v1/x");const p=e=>"{BASE}/dashboard/"+e;'
        f"const l=`{BASE}/dashboard/logos/${{n}}`;"
    )
    css = client.get("/dashboard/assets/a.css")
    assert css.headers["content-type"].startswith("text/css")
    assert css.text == f"a{{background:url('{BASE}/dashboard/assets/img.png')}}"


def test_other_assets_are_served_unchanged(tmp_path, viewer_dist):
    client = _client(tmp_path, viewer_dist, BASE)
    assert client.get("/dashboard/assets/img.png").content == PNG
    assert client.get("/dashboard/assets/missing.js").status_code == 404


def test_the_root_redirects_under_the_base(tmp_path, viewer_dist):
    response = _client(tmp_path, viewer_dist, BASE).get("/")
    assert response.status_code in (302, 307)
    assert response.headers["location"] == f"{BASE}/projects/build"


def test_a_proxy_that_does_not_strip_the_base_works_too(tmp_path, viewer_dist):
    client = _client(tmp_path, viewer_dist, BASE)
    path = f"{BUILDER_PREFIX}/context"
    stripped = client.get(path)
    assert stripped.status_code == 200
    unstripped = client.get(f"{BASE}{path}")
    assert unstripped.status_code == 200
    assert unstripped.json() == stripped.json()
    assert client.get(f"{BASE}/dashboard/assets/index.js").text == (
        client.get("/dashboard/assets/index.js").text
    )


def test_traversal_out_of_the_assets_is_refused(tmp_path, viewer_dist):
    client = _client(tmp_path, viewer_dist, BASE)
    for path in (
        "/dashboard/assets/../../secret.js",
        "/dashboard/assets/%2e%2e/%2e%2e/secret.js",
        "/dashboard/assets/..%2f..%2fsecret.js",
    ):
        response = client.get(path)
        assert "secret" not in response.text, path
        assert response.status_code in (200, 400, 404), path
        if response.status_code == 200:  # the SPA fallback, never the file
            assert "depictio-mode" in response.text


def test_without_a_base_nothing_is_rewritten(tmp_path, viewer_dist):
    client = _client(tmp_path, viewer_dist, "")
    assert client.get("/dashboard/assets/index.js").text == JS
    assert client.get("/dashboard/assets/a.css").text == CSS
    assert 'src="/dashboard/assets/index.js"' in client.get("/projects/build").text
    assert client.get("/").headers["location"] == "/projects/build"


HUB_HOST = {"host": "jupyterhub.test.embl.de"}


def test_behind_a_proxy_the_loopback_host_check_is_off(tmp_path, viewer_dist):
    client = _client(tmp_path, viewer_dist, BASE)
    path = f"{BUILDER_PREFIX}/context"
    assert client.get(f"{BASE}{path}", headers=HUB_HOST).status_code == 200
    assert client.get(path, headers=HUB_HOST).status_code == 200


def test_without_a_base_a_non_loopback_host_is_refused(tmp_path, viewer_dist):
    client = _client(tmp_path, viewer_dist, "")
    response = client.get(f"{BUILDER_PREFIX}/context", headers=HUB_HOST)
    assert response.status_code == 403
    assert response.json()["code"] == "non_loopback_host"
    assert client.get(f"{BUILDER_PREFIX}/context").status_code == 200


def test_a_subdomain_proxy_with_an_empty_base_needs_behind_proxy(tmp_path, viewer_dist):
    host = {"host": "name-8129.app.github.dev"}
    path = f"{BUILDER_PREFIX}/context"
    folder = tmp_path / "data"
    folder.mkdir()

    def client(**kwargs):
        app = create_app(folder, viewer_dist=viewer_dist, out_dir=tmp_path / "bundle", **kwargs)
        return TestClient(app, base_url="http://127.0.0.1:8129")

    assert client(behind_proxy=True).get(path, headers=host).status_code == 200
    assert client().get(path, headers=host).status_code == 403
