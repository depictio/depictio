"""Guard-rail tests for `depictio ingest` option combinations and its dry run.

The full run pipeline needs a live stack; these only prove the CLI rejects
inconsistent flag combinations before doing any work, accepts a remote
`--data-root`, and reports what that root would yield under `--dry-run`.
"""

from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from depictio.cli.cli.commands import run as run_module
from depictio.cli.cli.utils import rich_utils
from depictio.cli.cli.utils.template_preview import RunPreview
from depictio.cli.depictio_cli import app

# One fixture tree, one definition of what a megatest prefix looks like: the
# same stub the DataRoot and template tests run against.
from ..s3_stubs import (
    MEGATEST_TREE,
    S3_ROOT,
    install_megatest_listing,
    s3_cli_config,
    write_tree,
)

runner = CliRunner()


def test_manifest_requires_template():
    result = runner.invoke(app, ["ingest", "--manifest", "https://example.org/m.json"])
    assert result.exit_code == 1
    assert "--manifest needs --template" in result.output


def test_manifest_and_data_root_are_exclusive(tmp_path):
    result = runner.invoke(
        app,
        [
            "ingest",
            "--template",
            "generic/manifest-tables/1",
            "--manifest",
            "https://example.org/m.json",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 1
    assert "Give DATA_DIR or --manifest, not both" in result.output


def test_template_requires_data_root_or_manifest():
    result = runner.invoke(app, ["ingest", "--template", "generic/manifest-tables/1"])
    assert result.exit_code == 1
    assert "(or --manifest, or --bind)" in result.output


def test_template_accepts_bind_instead_of_data_root():
    """--bind names each DC's location itself, so it satisfies the same
    requirement as DATA_DIR / --manifest and must clear this guard."""
    result = runner.invoke(
        app,
        [
            "ingest",
            "--template",
            "generic/manifest-tables/1",
            "--bind",
            "samples=s3://bucket/run42/*.samples.csv",
        ],
    )
    assert "is required when using --template" not in result.output


def test_ingestion_summary_covers_url_and_manifest_scan_modes():
    """The monitoring summary must surface the source URL for url/manifest DCs,
    not fall through to a None pattern like unknown modes do."""
    from depictio.cli.cli.commands.run import _ingestion_data_collections
    from depictio.models.models.data_collections import (
        DataCollection,
        DataCollectionConfig,
        Scan,
        ScanManifest,
        ScanURL,
    )
    from depictio.models.models.data_collections_types.table import DCTableConfig
    from depictio.models.models.projects import Project
    from depictio.models.models.users import Permission, UserBase
    from depictio.models.models.workflows import (
        Workflow,
        WorkflowConfig,
        WorkflowDataLocation,
        WorkflowEngine,
    )

    def _dc(tag: str, scan: Scan) -> DataCollection:
        return DataCollection(
            data_collection_tag=tag,
            config=DataCollectionConfig(
                type="table",
                metatype="metadata",
                scan=scan,
                dc_specific_properties=DCTableConfig(format="csv"),
            ),
        )

    project = Project(
        name="summary-test",
        permissions=Permission(owners=[UserBase(email="owner@example.com")]),
        workflows=[
            Workflow(
                name="wf",
                engine=WorkflowEngine(name="python"),
                config=WorkflowConfig(),
                data_location=WorkflowDataLocation(
                    structure="flat", locations=["https://data.example.org"]
                ),
                data_collections=[
                    _dc(
                        "by_url",
                        Scan(
                            mode="url",
                            scan_parameters=ScanURL(url="https://data.example.org/t.parquet"),
                        ),
                    ),
                    _dc(
                        "by_manifest",
                        Scan(
                            mode="manifest",
                            scan_parameters=ScanManifest(
                                manifest_url="https://data.example.org/manifest.json",
                                manifest_type="samples",
                            ),
                        ),
                    ),
                ],
            )
        ],
    )

    summary = {row["tag"]: row for row in _ingestion_data_collections(project)}
    assert summary["by_url"]["scan_mode"] == "url"
    assert summary["by_url"]["scan_pattern"] == "https://data.example.org/t.parquet"
    assert summary["by_manifest"]["scan_mode"] == "manifest"
    assert summary["by_manifest"]["scan_pattern"] == "https://data.example.org/manifest.json"


def test_local_manifest_must_exist():
    result = runner.invoke(
        app,
        [
            "ingest",
            "--template",
            "generic/manifest-tables/1",
            "--manifest",
            "/nonexistent/manifest.json",
            "--skip-server-check",
        ],
    )
    assert result.exit_code == 1
    assert "does not exist" in result.output


def test_s3_manifest_refused_before_any_step():
    """It used to pass every check and fail at the scan, after the project sync."""
    result = runner.invoke(
        app,
        ["ingest", "--template", "generic/manifest-tables/1", "--manifest", "s3://b/m.json"],
    )
    assert result.exit_code == 1
    assert "serve the manifest over https" in result.output
    assert "Step 0" not in result.output


def test_http_manifest_names_the_setting_it_needs(monkeypatch):
    """Not "file does not exist": an http:// URL is not a local path."""
    monkeypatch.delenv("DEPICTIO_REMOTE_ALLOW_HTTP", raising=False)
    result = runner.invoke(
        app,
        ["ingest", "--template", "generic/manifest-tables/1", "--manifest", "http://h/m.json"],
    )
    assert result.exit_code == 1
    assert "administrator" in result.output
    assert "does not exist" not in result.output


def test_an_optional_dc_the_manifest_lists_nothing_for_is_left_out(tmp_path, monkeypatch):
    """generic/manifest-tables/1 declares `measurements` optional: a manifest
    without it must not fail its scan once the project is synced."""
    monkeypatch.setenv("DEPICTIO_CLI_CONFIG_PATH", str(tmp_path / "no-cli-config.yaml"))
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("id,type,url\nS1,samples,https://data.example.org/s1.csv\n")
    result = runner.invoke(
        app,
        [
            "ingest",
            "--template",
            "generic/manifest-tables/1",
            "--manifest",
            str(manifest),
            "--dry-run",
        ],
    )
    assert "Left out 1 optional data collection(s)" in result.output
    assert "measurements" in result.output


# ---------------------------------------------------------------------------
# Remote data roots and the dry-run preview
# ---------------------------------------------------------------------------
#
# A `--data-root` may be an `s3://` prefix, and `--dry-run` has to say what that
# root would actually yield instead of reporting success for steps it skipped.
# The S3 listing is the shared stub from the templates tests: no network, and
# the key list is the whole fixture.

TEMPLATE = "nf-core/ampliseq/2.16.0"


def _flat(text: str) -> str:
    """Text with all whitespace removed.

    Rich lays the preview out for the terminal it thinks it has, so an
    assertion on a cell's content must not depend on where it wrapped.
    """
    return "".join(text.split())


@pytest.fixture
def wide_console(monkeypatch):
    """Render the preview wide enough that no cell folds mid-path."""
    monkeypatch.setattr(rich_utils.console, "_width", 200)


@pytest.fixture
def stub_cli_config(monkeypatch):
    """The config `run` loads before step 0, without touching ~/.depictio."""
    config = s3_cli_config()
    monkeypatch.setattr(run_module, "load_depictio_config", lambda **_kwargs: config)
    return config


def _fake_resolve_template(**kwargs):
    """A minimal stand-in for the resolver: no template files, no data root."""
    return (
        {"name": "stub-project", "workflows": []},
        SimpleNamespace(template_id="stub/template/1", variables=[], get_variable_defaults=dict),
        SimpleNamespace(template_id="stub/template/1", template_version="1", data_root="x"),
        [],
        {},
    )


def test_remote_data_root_clears_the_preflight_guard(monkeypatch, stub_cli_config, wide_console):
    """An `s3://` root has nothing to stat: the directory check must not run."""
    install_megatest_listing(monkeypatch)
    result = runner.invoke(
        app, ["run", "--template", TEMPLATE, "--data-root", S3_ROOT, "--dry-run"]
    )
    assert "does not exist or is not a directory" not in result.output
    assert result.exit_code == 0, result.output
    assert S3_ROOT in _flat(result.output)


def test_remote_dry_run_prints_one_preview_and_no_local_path_warning(
    monkeypatch, stub_cli_config, wide_console
):
    """The remote preview is the answer; the step 5 summary would repeat it and
    call the s3:// location a missing directory."""
    install_megatest_listing(monkeypatch)
    result = runner.invoke(
        app, ["run", "--template", TEMPLATE, "--data-root", S3_ROOT, "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    flat = _flat(result.output)
    assert flat.count(_flat("Dry run: what this data root would ingest")) == 1
    assert "does not exist" not in flat


def test_indexed_file_collection_needs_a_local_data_dir(monkeypatch, stub_cli_config):
    install_megatest_listing(monkeypatch)
    from depictio.cli.cli.utils import templates as templates_module

    def resolve(**kwargs):
        config, *rest = _fake_resolve_template(**kwargs)
        config["workflows"] = [
            {
                "data_collections": [
                    {"data_collection_tag": "tables", "config": {"type": "Table"}},
                    {"data_collection_tag": "vcfs", "config": {"type": "indexed_file"}},
                ]
            }
        ]
        return (config, *rest)

    monkeypatch.setattr(templates_module, "resolve_template", resolve)
    result = runner.invoke(
        app, ["run", "--template", "stub/template/1", "--data-root", S3_ROOT, "--dry-run"]
    )
    assert result.exit_code == 1
    assert _flat(
        "Indexed-file data collections (vcfs) need a local DATA_DIR; "
        "they cannot be read from s3:// yet."
    ) in _flat(result.output)


def _indexed_config(*dcs: dict, locations: list[str] | None = None) -> dict:
    return {
        "workflows": [
            {
                "data_location": {"locations": locations or []},
                "data_collections": [
                    {"data_collection_tag": "tables", "config": {"type": "Table"}},
                    *dcs,
                ],
            }
        ],
        "links": [{"source_dc_tag": "tables", "target_dc_tag": "vcfs"}],
    }


def test_an_optional_remote_indexed_file_collection_is_skipped():
    """sarek's optional VCFs must not block an s3:// ingest of everything else."""
    from depictio.cli.cli.commands.run import _drop_remote_indexed_file_dcs

    config = _indexed_config(
        {"data_collection_tag": "vcfs", "optional": True, "config": {"type": "indexed_file"}},
        locations=["s3://bucket/run42/"],
    )
    _drop_remote_indexed_file_dcs(config)
    tags = [dc["data_collection_tag"] for dc in config["workflows"][0]["data_collections"]]
    assert tags == ["tables"]
    assert config["links"] == []


def test_an_indexed_file_collection_bound_to_a_local_folder_is_kept(tmp_path):
    from depictio.cli.cli.commands.run import _drop_remote_indexed_file_dcs

    vcfs = {
        "data_collection_tag": "vcfs",
        "config": {"type": "indexed_file", "scan": {"mode": "recursive"}},
    }
    config = _indexed_config(vcfs, locations=[str(tmp_path)])
    _drop_remote_indexed_file_dcs(config)
    assert len(config["workflows"][0]["data_collections"]) == 2


def test_a_required_remote_indexed_file_collection_is_refused():
    from depictio.cli.cli.commands.run import _drop_remote_indexed_file_dcs

    vcfs = {
        "data_collection_tag": "vcfs",
        "config": {"type": "indexed_file", "scan": {"mode": "recursive"}},
    }
    with pytest.raises(ValueError, match=r"Indexed-file data collections \(vcfs\)"):
        _drop_remote_indexed_file_dcs(_indexed_config(vcfs, locations=["s3://bucket/run42/"]))


def test_local_data_root_that_does_not_exist_still_fails(stub_cli_config):
    """The typo'd local path keeps failing, with main's DATA_DIR wording."""
    result = runner.invoke(
        app, ["run", "--template", TEMPLATE, "--data-root", "/nonexistent/data", "--dry-run"]
    )
    assert result.exit_code == 1
    assert _flat("DATA_DIR does not exist or is not a directory: /nonexistent/data") in _flat(
        result.output
    )


def test_cli_config_reaches_the_resolver_and_the_preview(monkeypatch, tmp_path, stub_cli_config):
    """Without it a remote root can only read an allowlisted public bucket, so
    the config has to be loaded before step 0, not after it."""
    from depictio.cli.cli.utils import template_preview as preview_module
    from depictio.cli.cli.utils import templates as templates_module

    seen: dict[str, object] = {}

    def fake_resolve(**kwargs):
        seen["resolve"] = kwargs.get("CLI_config")
        return _fake_resolve_template(**kwargs)

    def fake_preview(**kwargs):
        seen["preview"] = kwargs.get("CLI_config")
        return RunPreview(
            template_id="stub/template/1",
            data_root=str(tmp_path),
            project_name="stub-project",
            resolved_variables={},
            detected_runs=[],
            data_collections=[],
        )

    monkeypatch.setattr(templates_module, "resolve_template", fake_resolve)
    monkeypatch.setattr(preview_module, "preview_data_root", fake_preview)

    result = runner.invoke(
        app, ["run", "--template", "stub/template/1", "--data-root", str(tmp_path), "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert seen["resolve"] is stub_cli_config
    assert seen["preview"] is stub_cli_config


def test_dry_run_names_the_sources_a_collection_could_not_find(
    monkeypatch, stub_cli_config, wide_console
):
    """A count of zero does not tell you your prefix is one level too high; the
    paths it looked for do."""
    install_megatest_listing(monkeypatch)
    result = runner.invoke(
        app, ["run", "--template", TEMPLATE, "--data-root", S3_ROOT, "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    flat = _flat(result.output)
    # Header: what would run, and the params-derived flag that gates the DCs.
    assert _flat(f"Template: {TEMPLATE}") in flat
    assert "SKIP_ANCOM" in flat
    assert "GROUP_COL" in flat
    # A row per data collection, and the sources the missing one wanted.
    assert "multiqc_data" in flat
    assert _flat("Sources not found under this data root") in flat
    assert _flat("alpha_rarefaction: qiime2/alpha-rarefaction/faith_pd.csv") in flat
    assert "missingsources" in flat  # the closing summary line


def test_preview_failure_surfaces_as_a_template_resolution_failure(
    monkeypatch, tmp_path, stub_cli_config
):
    """A missing required variable must not be swallowed by the preview."""
    from depictio.cli.cli.utils import template_preview as preview_module
    from depictio.cli.cli.utils import templates as templates_module

    def boom(**_kwargs):
        raise ValueError("Missing required template variable: METADATA_FILE")

    monkeypatch.setattr(templates_module, "resolve_template", _fake_resolve_template)
    monkeypatch.setattr(preview_module, "preview_data_root", boom)

    result = runner.invoke(
        app, ["run", "--template", "stub/template/1", "--data-root", str(tmp_path), "--dry-run"]
    )
    assert result.exit_code == 1
    assert _flat(
        "Template resolution failed: Missing required template variable: METADATA_FILE"
    ) in _flat(result.output)


def test_a_local_dry_run_previews_the_same_way(tmp_path, stub_cli_config, wide_console):
    """Same code path, and just as useful when the data is on disk."""
    base = write_tree(tmp_path / "results", MEGATEST_TREE)
    result = runner.invoke(
        app, ["run", "--template", TEMPLATE, "--data-root", str(base), "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    flat = _flat(result.output)
    assert _flat(f"Data root: {base}") in flat
    assert "multiqc_data" in flat
    assert _flat("alpha_rarefaction: qiime2/alpha-rarefaction/faith_pd.csv") in flat


def test_a_dry_run_previews_the_configuration_after_bind(tmp_path, monkeypatch, stub_cli_config):
    """The preview is what the run would ingest: a bound collection shows where
    --bind sent it, not where the template pointed it before the bind."""
    base = write_tree(tmp_path / "results", MEGATEST_TREE)
    shown: list[RunPreview] = []
    monkeypatch.setattr(run_module, "_render_run_preview", shown.append)
    url = "https://data.example.org/sheet.csv"

    result = runner.invoke(
        app,
        [
            "run",
            "--template",
            TEMPLATE,
            "--data-root",
            str(base),
            "--bind",
            f"samplesheet={url}",
            "--dry-run",
        ],
    )

    assert result.exit_code == 0, result.output
    (preview,) = shown
    row = next(dc for dc in preview.data_collections if dc.tag == "samplesheet")
    assert (row.mode, row.location, row.status) == ("url", url, "ok")


def test_a_dry_run_counts_a_recursive_bind_in_the_folder_it_names(
    tmp_path, monkeypatch, stub_cli_config
):
    """A local recursive --bind moves its workflow's walk, so the preview counts
    the files of the bound folder, not those of DATA_DIR."""
    from depictio.cli.cli.utils import templates as templates_module

    monkeypatch.setenv("DEPICTIO_CONTEXT", "CLI")
    data_dir = tmp_path / "results"
    data_dir.mkdir()
    (data_dir / "unrelated.txt").write_text("x\n")
    bound = tmp_path / "tables"
    bound.mkdir()
    (bound / "a.csv").write_text("id\n1\n")
    (bound / "b.csv").write_text("id\n2\n")

    def resolve(**kwargs):
        config = {
            "name": "stub-project",
            "workflows": [
                {
                    "name": "wf",
                    "data_location": {"structure": "flat", "locations": [str(data_dir)]},
                    "data_collections": [
                        {
                            "data_collection_tag": "tables",
                            "config": {
                                "type": "Table",
                                "scan": {
                                    "mode": "recursive",
                                    "scan_parameters": {"regex_config": {"pattern": r".*\.csv"}},
                                },
                            },
                        }
                    ],
                }
            ],
        }
        return (
            config,
            SimpleNamespace(
                template_id="stub/template/1", variables=[], get_variable_defaults=dict
            ),
            SimpleNamespace(
                template_id="stub/template/1",
                template_version="1",
                data_root=str(data_dir),
                expected_data_collections=[],
            ),
            [],
            {},
        )

    shown: list[RunPreview] = []
    monkeypatch.setattr(templates_module, "resolve_template", resolve)
    monkeypatch.setattr(run_module, "_render_run_preview", shown.append)

    runner.invoke(
        app,
        [
            "run",
            "--template",
            "stub/template/1",
            "--data-root",
            str(data_dir),
            "--bind",
            f"tables={bound}",
            "--dry-run",
        ],
    )

    (preview,) = shown
    (row,) = preview.data_collections
    assert (row.tag, row.mode, row.matched, row.status) == ("tables", "recursive", 2, "ok")


def test_dry_run_counts_optional_absent_collections_apart(wide_console):
    """An optional collection whose inputs are absent is what the ingest skips,
    not a source it could not find: the dry run says so the same way (#1478)."""
    from depictio.cli.cli.utils.template_preview import DataCollectionPreview

    preview = RunPreview(
        template_id=TEMPLATE,
        data_root="/data/run",
        project_name="megatest",
        resolved_variables={},
        detected_runs=[],
        data_collections=[
            DataCollectionPreview(
                tag="multiqc_data",
                kind="scan",
                mode="single",
                location="/data/run/multiqc",
                matched=1,
            ),
            DataCollectionPreview(
                tag="sidle_reconstructed",
                kind="scan",
                mode="single",
                location="/data/run/sidle/reconstructed/reconstructed_merged.tsv",
                matched=0,
                optional=True,
                status="missing",
            ),
            DataCollectionPreview(
                tag="ancombc_results",
                kind="recipe",
                mode=None,
                location="recipe",
                matched=0,
                missing_sources=["qiime2/ancombc/differentials/lfc_slice*.csv"],
                status="missing",
            ),
        ],
    )
    with rich_utils.console.capture() as captured:
        run_module._render_run_preview(preview)
    flat = _flat(captured.get())
    assert (
        _flat("1 data collection(s) will ingest, 0 empty, 1 missing sources, 1 optional absent")
        in flat
    )
    # Only the required collection is listed under the sources not found.
    not_found = flat.split(_flat("Sources not found under this data root"), 1)[1]
    assert _flat("ancombc_results: qiime2/ancombc/differentials/lfc_slice*.csv") in not_found
    assert "sidle_reconstructed:sidle" not in not_found
    assert _flat("Optional, inputs absent from this run: sidle_reconstructed") in flat


def test_dry_run_with_only_optional_absent_collections_reads_clean(wide_console):
    from depictio.cli.cli.utils.template_preview import DataCollectionPreview

    preview = RunPreview(
        template_id=TEMPLATE,
        data_root="/data/run",
        project_name="megatest",
        resolved_variables={},
        detected_runs=[],
        data_collections=[
            DataCollectionPreview(
                tag="multiqc_data",
                kind="scan",
                mode="single",
                location="/data/run/multiqc",
                matched=1,
            ),
            DataCollectionPreview(
                tag="sidle_reconstruction_qc",
                kind="scan",
                mode="single",
                location="/data/run/sidle/x.tsv",
                matched=0,
                optional=True,
                status="missing",
            ),
        ],
    )
    with rich_utils.console.capture() as captured:
        run_module._render_run_preview(preview)
    flat = _flat(captured.get())
    assert _flat("Sources not found under this data root") not in flat
    assert _flat("0 missing sources, 1 optional absent") in flat


def test_dry_run_counts_an_optional_scan_matching_nothing_as_absent(wide_console):
    """An optional scan that matches no file is "empty" to the preview, and the
    ingest skips it like any optional collection: not an empty to warn about."""
    from depictio.cli.cli.utils.template_preview import DataCollectionPreview

    preview = RunPreview(
        template_id=TEMPLATE,
        data_root="/data/run",
        project_name="megatest",
        resolved_variables={},
        detected_runs=[],
        data_collections=[
            DataCollectionPreview(
                tag="multiqc_data",
                kind="scan",
                mode="single",
                location="/data/run/multiqc",
                matched=1,
            ),
            DataCollectionPreview(
                tag="picrust_pathways",
                kind="scan",
                mode="recursive",
                location="/data/run/picrust",
                matched=0,
                optional=True,
                status="empty",
            ),
            DataCollectionPreview(
                tag="dada2_tables",
                kind="scan",
                mode="recursive",
                location="/data/run/dada2",
                matched=0,
                status="empty",
            ),
        ],
    )
    with rich_utils.console.capture() as captured:
        run_module._render_run_preview(preview)
    flat = _flat(captured.get())
    # The required empty scan still counts and warns; the optional one is apart.
    assert (
        _flat("1 data collection(s) will ingest, 1 empty, 0 missing sources, 1 optional absent")
        in flat
    )
    assert _flat("Optional, inputs absent from this run: picrust_pathways") in flat
