"""Serving the app under a proxy's path prefix (``depictio.base_path``)."""

from __future__ import annotations

import asyncio

import pytest

from depictio.base_path import StripBase, normalize_base_url, rebase_index, resolve_proxy

BASE = "/user/x/proxy/8058"
CODE_SERVER = "https://hub.example.org/user/x/codeserver/proxy/{{port}}/"
CODE_SERVER_BASE = "/user/x/codeserver/proxy/8129"
CODE_SERVER_ROOT = "https://hub.example.org/user/x/codeserver/proxy/8129"
CODESPACE = {
    "CODESPACE_NAME": "cs-abc",
    "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN": "app.github.dev",
}
CODESPACE_ROOT = "https://cs-abc-8129.app.github.dev"
INDEX = (
    "<!doctype html><html><head><title>Depictio</title>"
    '<link rel="icon" href="/dashboard/favicon.svg">'
    '<script type="module" src="/dashboard/assets/index.js"></script></head></html>'
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("", ""), ("/", ""), ("a/b/", "/a/b"), (BASE, BASE), (f"{BASE}/", BASE)],
)
def test_normalize_base_url(raw, expected):
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    ("opt", "environ", "expected"),
    [
        (None, {}, ("", None)),
        (None, {"JUPYTERHUB_SERVICE_PREFIX": "/user/x/"}, ("/user/x/proxy/8129", None)),
        (None, {"VSCODE_PROXY_URI": CODE_SERVER}, (CODE_SERVER_BASE, CODE_SERVER_ROOT)),
        (
            None,
            {"VSCODE_PROXY_URI": CODE_SERVER, "JUPYTERHUB_SERVICE_PREFIX": "/user/y/"},
            (CODE_SERVER_BASE, CODE_SERVER_ROOT),
        ),
        (
            "/p/q/",
            {"VSCODE_PROXY_URI": CODE_SERVER, "JUPYTERHUB_SERVICE_PREFIX": "/user/y/"},
            ("/p/q", None),
        ),
        ("", {"VSCODE_PROXY_URI": CODE_SERVER, "JUPYTERHUB_SERVICE_PREFIX": "/u/"}, ("", None)),
        (
            None,
            {"VSCODE_PROXY_URI": "https://h/user/x/", "JUPYTERHUB_SERVICE_PREFIX": "/user/y/"},
            ("/user/y/proxy/8129", None),
        ),
        (None, {"VSCODE_PROXY_URI": "https://h/user/x/"}, ("", None)),
        (
            None,
            {"VSCODE_PROXY_URI": "https://{{port}}-x.example.com/"},
            ("", "https://8129-x.example.com"),
        ),
        (None, CODESPACE, ("", CODESPACE_ROOT)),
        (None, {"CODESPACE_NAME": "cs"}, ("", None)),
        (
            None,
            {**CODESPACE, "VSCODE_PROXY_URI": CODE_SERVER, "JUPYTERHUB_SERVICE_PREFIX": "/u/"},
            (CODE_SERVER_BASE, CODE_SERVER_ROOT),
        ),
        (None, {**CODESPACE, "JUPYTERHUB_SERVICE_PREFIX": "/u/"}, ("", CODESPACE_ROOT)),
        ("", CODESPACE, ("", None)),
        # code-server's default template is relative to its own page: it says nothing
        # about the path, so the hub's prefix does.
        (
            None,
            {"VSCODE_PROXY_URI": "./proxy/{{port}}", "JUPYTERHUB_SERVICE_PREFIX": "/u/"},
            ("/u/proxy/8129", None),
        ),
        (None, {"VSCODE_PROXY_URI": "./proxy/{{port}}"}, ("", None)),
    ],
)
def test_resolve_proxy(opt, environ, expected):
    assert resolve_proxy(opt, 8129, environ) == expected


def test_rebase_index_prefixes_the_bundle_and_tells_the_app():
    html = rebase_index(INDEX, BASE)
    assert f'src="{BASE}/dashboard/assets/index.js"' in html
    assert f'href="{BASE}/dashboard/favicon.svg"' in html
    assert f'<meta name="depictio-base" content="{BASE}">' in html


def test_rebase_index_without_a_base_is_the_file():
    assert rebase_index(INDEX, "") == INDEX


def test_rebase_index_escapes_the_base():
    assert '"><script>' not in rebase_index(INDEX, '/a"><script>')


@pytest.mark.parametrize(
    ("path", "seen"),
    [
        (f"{BASE}/dashboards", "/dashboards"),
        (BASE, "/"),
        ("/dashboards", "/dashboards"),
        (f"{BASE}1/dashboards", f"{BASE}1/dashboards"),
    ],
)
@pytest.mark.parametrize("kind", ["http", "websocket"])
def test_strip_base(kind, path, seen):
    paths = []

    async def app(scope, receive, send):
        paths.append((scope["path"], scope["raw_path"]))

    async def nothing(*_args):
        return None

    scope = {"type": kind, "path": path, "raw_path": path.encode()}
    asyncio.run(StripBase(app, base=BASE)(scope, nothing, nothing))
    assert paths == [(seen, seen.encode())]
