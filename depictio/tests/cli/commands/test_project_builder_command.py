"""``depictio project-builder``: refuses cleanly without its server extra or a folder."""

from __future__ import annotations

import sys
import types

from typer.testing import CliRunner

from depictio.cli.cli.commands import project_builder as command
from depictio.cli.depictio_cli import app

runner = CliRunner()


def test_help_answers_without_importing_fastapi():
    result = runner.invoke(app, ["project-builder", "--help"])
    assert result.exit_code == 0
    assert "--out" in result.output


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
    monkeypatch.delenv("JUPYTERHUB_SERVICE_PREFIX", raising=False)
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
