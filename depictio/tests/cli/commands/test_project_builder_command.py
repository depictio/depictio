"""``depictio project-builder``: refuses cleanly without its server extra or a folder."""

from __future__ import annotations

import sys
import types

import pytest
from typer.testing import CliRunner

from depictio.cli.cli.commands import project_builder as command
from depictio.cli.depictio_cli import app

runner = CliRunner()


def test_help_answers_without_importing_fastapi():
    result = runner.invoke(app, ["project-builder", "--help"])
    assert result.exit_code == 0
    assert "--out" in result.output
    assert "project.yaml" in result.output


def test_a_missing_server_extra_names_the_install(monkeypatch, tmp_path):
    monkeypatch.setattr(command, "_missing_server_modules", lambda: ["fastapi", "uvicorn"])
    result = runner.invoke(app, ["project-builder", str(tmp_path), "--no-open"])
    assert result.exit_code == 1
    assert "depictio[builder]" in result.output


def test_a_missing_folder_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(command, "_missing_server_modules", lambda: [])
    result = runner.invoke(app, ["project-builder", str(tmp_path / "nope"), "--no-open"])
    assert result.exit_code == 1
    assert "Not a folder" in result.output


def test_it_serves_the_folder_with_the_viewer_bundle(monkeypatch, tmp_path):
    served = {}
    monkeypatch.setattr(command, "_missing_server_modules", lambda: [])
    monkeypatch.setattr(command, "_viewer_dist", lambda: tmp_path / "dist")

    # A stand-in for the FastAPI module: this suite also runs where FastAPI is not installed.
    standalone = types.ModuleType("depictio.project_builder.standalone")
    standalone.serve = lambda root, **kwargs: served.update(root=root, **kwargs)
    monkeypatch.setitem(sys.modules, "depictio.project_builder.standalone", standalone)
    result = runner.invoke(
        app, ["project-builder", str(tmp_path), "--no-open", "--port", "9000", "--out", "b"]
    )
    assert result.exit_code == 0, result.output
    assert served["root"] == tmp_path.resolve()
    assert served["port"] == 9000
    assert served["open_browser"] is False
    assert served["out_dir"].name == "b"
    assert "/projects/build" in result.output


def _invoke_serving(monkeypatch, tmp_path, *args, env=None):
    served = {}
    monkeypatch.setattr(command, "_missing_server_modules", lambda: [])
    monkeypatch.setattr(command, "_viewer_dist", lambda: tmp_path / "dist")
    for name in (
        "JUPYTERHUB_SERVICE_PREFIX",
        "VSCODE_PROXY_URI",
        "BROWSER",
        "CODESPACE_NAME",
        "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN",
    ):
        monkeypatch.delenv(name, raising=False)
    standalone = types.ModuleType("depictio.project_builder.standalone")
    standalone.serve = lambda root, **kwargs: served.update(root=root, **kwargs)
    monkeypatch.setitem(sys.modules, "depictio.project_builder.standalone", standalone)
    result = runner.invoke(app, ["project-builder", str(tmp_path), *args], env=env)
    assert result.exit_code == 0, result.output
    return served, result


def test_no_base_url_outside_jupyterhub(monkeypatch, tmp_path):
    served, result = _invoke_serving(monkeypatch, tmp_path)
    assert served["base_url"] == ""
    assert served["open_browser"] is True
    assert "Open http://127.0.0.1:8129/projects/build" in result.output


def test_base_url_defaults_to_the_jupyterhub_proxy(monkeypatch, tmp_path):
    env = {"JUPYTERHUB_SERVICE_PREFIX": "/user/x/"}
    served, result = _invoke_serving(monkeypatch, tmp_path, "--port", "9000", env=env)
    assert served["base_url"] == "/user/x/proxy/9000"
    assert served["open_browser"] is False
    assert "Open /user/x/proxy/9000/projects/build in the browser of this JupyterHub" in (
        result.output
    )


def test_an_explicit_base_url_is_forwarded(monkeypatch, tmp_path):
    env = {"JUPYTERHUB_SERVICE_PREFIX": "/user/x/"}
    served, _ = _invoke_serving(monkeypatch, tmp_path, "--base-url", "/p/q", env=env)
    assert served["base_url"] == "/p/q"
    assert served["open_browser"] is False


def test_an_empty_base_url_disables_the_jupyterhub_default(monkeypatch, tmp_path):
    env = {"JUPYTERHUB_SERVICE_PREFIX": "/user/x/"}
    served, result = _invoke_serving(monkeypatch, tmp_path, "--base-url", "", env=env)
    assert served["base_url"] == ""
    assert served["open_browser"] is True
    assert "Open http://127.0.0.1:8129/projects/build" in result.output


CODE_SERVER = "https://hub.example.org/user/x/codeserver/proxy/{{port}}/"
CODE_SERVER_BASE = "/user/x/codeserver/proxy/8129"
CODE_SERVER_URL = "https://hub.example.org/user/x/codeserver/proxy/8129/projects/build"


CODESPACE = {
    "CODESPACE_NAME": "cs-abc",
    "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN": "app.github.dev",
}
CODESPACE_URL = "https://cs-abc-8129.app.github.dev/projects/build"


@pytest.mark.parametrize(
    ("opt", "environ", "expected"),
    [
        (None, {}, ("", None)),
        (None, {"JUPYTERHUB_SERVICE_PREFIX": "/user/x/"}, ("/user/x/proxy/8129", None)),
        (None, {"VSCODE_PROXY_URI": CODE_SERVER}, (CODE_SERVER_BASE, CODE_SERVER_URL)),
        (
            None,
            {"VSCODE_PROXY_URI": CODE_SERVER, "JUPYTERHUB_SERVICE_PREFIX": "/user/y/"},
            (CODE_SERVER_BASE, CODE_SERVER_URL),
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
            ("", "https://8129-x.example.com/projects/build"),
        ),
        (None, CODESPACE, ("", CODESPACE_URL)),
        (None, {"CODESPACE_NAME": "cs"}, ("", None)),
        (
            None,
            {**CODESPACE, "VSCODE_PROXY_URI": CODE_SERVER, "JUPYTERHUB_SERVICE_PREFIX": "/u/"},
            (CODE_SERVER_BASE, CODE_SERVER_URL),
        ),
        (None, {**CODESPACE, "JUPYTERHUB_SERVICE_PREFIX": "/u/"}, ("", CODESPACE_URL)),
        ("", CODESPACE, ("", None)),
    ],
)
def test_resolve_proxy(opt, environ, expected):
    assert command.resolve_proxy(opt, 8129, environ) == expected


def test_behind_code_server_the_full_url_is_shown_and_opened_with_browser(monkeypatch, tmp_path):
    env = {"VSCODE_PROXY_URI": CODE_SERVER, "BROWSER": "/usr/lib/code-server/browser.sh"}
    served, result = _invoke_serving(monkeypatch, tmp_path, env=env)
    assert served["base_url"] == CODE_SERVER_BASE
    assert served["open_url"] == CODE_SERVER_URL
    assert served["open_browser"] is False
    assert f"Open {CODE_SERVER_URL}  (Ctrl-C to stop)" in result.output


def test_behind_code_server_nothing_is_opened_without_browser_or_with_no_open(
    monkeypatch, tmp_path
):
    served, result = _invoke_serving(monkeypatch, tmp_path, env={"VSCODE_PROXY_URI": CODE_SERVER})
    assert served["open_url"] is None
    assert CODE_SERVER_URL in result.output
    env = {"VSCODE_PROXY_URI": CODE_SERVER, "BROWSER": "/x/browser.sh"}
    served, _ = _invoke_serving(monkeypatch, tmp_path, "--no-open", env=env)
    assert served["open_url"] is None


def test_without_a_proxy_no_open_url(monkeypatch, tmp_path):
    served, _ = _invoke_serving(monkeypatch, tmp_path, env={"BROWSER": "/x/browser.sh"})
    assert served["open_url"] is None
    assert served["open_browser"] is True


def test_in_a_codespace_the_public_url_is_shown_opened_and_the_host_check_is_off(
    monkeypatch, tmp_path
):
    env = {**CODESPACE, "BROWSER": "/x/browser.sh"}
    served, result = _invoke_serving(monkeypatch, tmp_path, env=env)
    assert served["base_url"] == ""
    assert served["behind_proxy"] is True
    assert served["open_url"] == CODESPACE_URL
    assert served["open_browser"] is False
    assert f"Open {CODESPACE_URL}  (Ctrl-C to stop)" in result.output


def test_the_host_check_stays_on_without_a_proxy(monkeypatch, tmp_path):
    served, _ = _invoke_serving(monkeypatch, tmp_path)
    assert served["behind_proxy"] is False
    served, _ = _invoke_serving(monkeypatch, tmp_path, env={"JUPYTERHUB_SERVICE_PREFIX": "/u/"})
    assert served["behind_proxy"] is True
