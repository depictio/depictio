"""Who can see the project `depictio ingest` creates.

Bundled templates declare `is_public: true`, which is meant for the reference
datasets the server seeds. A run ingested from a template is someone's own data,
so it is Private unless `--public` says otherwise, as for a project created from
the web interface.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import typer
from typer.testing import CliRunner

from depictio.cli.cli.commands import run as run_module
from depictio.cli.cli.commands.run import register_run_command

TEMPLATE = "nf-core/ampliseq/2.16.0"


@pytest.fixture
def app():
    application = typer.Typer()
    register_run_command(application)
    return application


@pytest.fixture
def harness(tmp_path, make_harness):
    data_root = tmp_path / "run_b"
    data_root.mkdir()
    built = make_harness(data_root, remote_locations=[])
    built.data_root = data_root
    # What a bundled template says.
    built.project.is_public = True
    return built


def _ingest(app, harness, *flags):
    args = [
        "ingest",
        "--template",
        TEMPLATE,
        str(harness.data_root),
        "--skip",
        "server-check,s3-check",
        *flags,
    ]
    patches = harness.patches()
    for p in patches:
        p.start()
    try:
        return CliRunner().invoke(app, args, terminal_width=200)
    finally:
        for p in reversed(patches):
            p.stop()


def _synced_visibility(harness) -> bool:
    return harness.sync.call_args.kwargs["ProjectConfig"]["is_public"]


def test_a_template_run_is_private_by_default(app, harness):
    result = _ingest(app, harness)

    assert result.exit_code == 0, result.output
    assert _synced_visibility(harness) is False


def test_public_flag_makes_a_template_run_public(app, harness):
    harness.project.is_public = False

    result = _ingest(app, harness, "--public")

    assert result.exit_code == 0, result.output
    assert _synced_visibility(harness) is True


def test_public_flag_is_refused_for_a_provisioned_user(app, harness):
    result = _ingest(
        app, harness, "--public", "--user", "someone@example.org", "--provisioning-key", "k"
    )

    assert result.exit_code == 2, result.output
    assert "give --public or --user, not both" in " ".join(result.output.replace("│", " ").split())
    harness.sync.assert_not_called()


def test_a_project_file_keeps_the_visibility_it_declares(app, harness, tmp_path):
    project_file = tmp_path / "project.yaml"
    project_file.write_text("name: Mine\nis_public: true\nworkflows: []\n")
    validate = MagicMock(
        return_value=(MagicMock(), {"success": True, "project_config": harness.project})
    )
    patches = [
        *harness.patches(),
        patch.object(run_module, "validate_project_config_and_check_S3_storage", validate),
    ]
    for p in patches:
        p.start()
    try:
        result = CliRunner().invoke(
            app,
            [
                "ingest",
                "--project-config-path",
                str(project_file),
                "--skip",
                "server-check,s3-check",
            ],
        )
    finally:
        for p in reversed(patches):
            p.stop()

    assert result.exit_code == 0, result.output
    assert _synced_visibility(harness) is True
