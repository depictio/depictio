"""`depictio catalog preview`, `gallery` and `export-site`: the bundle they need, and MultiQC's logs."""

from __future__ import annotations

import json
import logging
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from depictio.cli.cli.commands import catalog
from depictio.cli.cli.commands.catalog import app
from depictio.models.components.advanced_viz.catalog import display_kind

runner = CliRunner()


@pytest.mark.parametrize(
    ("args", "build"),
    [
        (["gallery", "--out", "g.html", "--no-open"], "render_gallery_html"),
        (["preview", "qiime2_alpha_diversity", "--out", "p.html", "--no-open"], "render_html"),
    ],
    ids=["gallery --out", "preview --out"],
)
def test_exporting_without_the_bundle_stops_before_building(tmp_path, args, build):
    """Building the gallery takes some 20 seconds, for a page with nowhere to go."""
    with (
        patch("depictio.catalog.payload.TEMPLATE_PATH", tmp_path / "missing.html"),
        patch(f"depictio.catalog.payload.{build}") as render,
    ):
        result = runner.invoke(app, args)

    assert result.exit_code == 1
    render.assert_not_called()
    message = " ".join(result.output.split())
    assert "catalog-preview bundle is not built" in message
    assert "pnpm run build:catalog-preview" in message
    assert "https://depictio.github.io/depictio-catalog/" in message


@pytest.fixture
def no_bundle(tmp_path, monkeypatch):
    monkeypatch.delenv(catalog.CATALOG_SITE_ENV, raising=False)
    with (
        patch("depictio.catalog.payload.TEMPLATE_PATH", tmp_path / "missing.html"),
        patch("depictio.version.get_version", return_value="1.24.6"),
        patch("webbrowser.open") as browser,
    ):
        yield browser


def test_gallery_without_the_bundle_opens_the_published_catalog(no_bundle):
    with patch("depictio.catalog.payload.render_gallery_html") as render:
        result = runner.invoke(app, ["gallery"])

    url = "https://depictio.github.io/depictio-catalog/v1.24.6/"
    assert result.exit_code == 0, result.output
    render.assert_not_called()
    assert (
        f"The gallery bundle is not in this install: opening the published catalog, {url}"
        in " ".join(result.output.split())
    )
    no_bundle.assert_called_once_with(url)


def test_gallery_without_the_bundle_and_no_open_only_prints_the_url(no_bundle):
    result = runner.invoke(app, ["gallery", "--no-open"])

    assert result.exit_code == 0, result.output
    assert "https://depictio.github.io/depictio-catalog/v1.24.6/" in result.output
    no_bundle.assert_not_called()


def test_preview_without_the_bundle_opens_the_output_deep_link(no_bundle):
    with patch("depictio.catalog.payload.render_html") as render:
        result = runner.invoke(app, ["preview", "qiime2_alpha_diversity"])

    url = "https://depictio.github.io/depictio-catalog/v1.24.6/#output=qiime2_alpha_diversity"
    assert result.exit_code == 0, result.output
    render.assert_not_called()
    assert url in " ".join(result.output.split())
    no_bundle.assert_called_once_with(url)


def test_preview_of_an_unknown_output_still_fails_without_the_bundle(no_bundle):
    result = runner.invoke(app, ["preview", "no_such_output"])

    assert result.exit_code == 1
    assert "No tool or output 'no_such_output'" in result.output
    no_bundle.assert_not_called()


@pytest.mark.parametrize(
    ("version", "env", "kwargs", "expected"),
    [
        ("1.24.6", None, {}, "https://depictio.github.io/depictio-catalog/v1.24.6/"),
        ("1.24.7.dev0", None, {}, "https://depictio.github.io/depictio-catalog/"),
        (
            "1.24.6",
            None,
            {"tool_id": "pangolin"},
            "https://depictio.github.io/depictio-catalog/v1.24.6/#tool=pangolin",
        ),
        (
            "1.24.6",
            "http://localhost:8000/site",
            {"output_id": "a b"},
            "http://localhost:8000/site/#output=a%20b",
        ),
    ],
    ids=["release", "dev build", "tool", "env override"],
)
def test_catalog_site_url(monkeypatch, version, env, kwargs, expected):
    if env:
        monkeypatch.setenv(catalog.CATALOG_SITE_ENV, env)
    else:
        monkeypatch.delenv(catalog.CATALOG_SITE_ENV, raising=False)
    with patch("depictio.version.get_version", return_value=version):
        assert catalog.catalog_site_url(**kwargs) == expected


def test_export_site_without_the_bundle_stops_before_building(tmp_path):
    with (
        patch("depictio.catalog.payload.SITE_BUNDLE_DIR", tmp_path / "missing"),
        patch("depictio.catalog.payload.export_site_data") as export,
    ):
        result = runner.invoke(app, ["export-site", "--out-dir", str(tmp_path / "site")])

    assert result.exit_code == 1
    export.assert_not_called()
    message = " ".join(result.output.split())
    assert "catalog site bundle is not built" in message
    assert "pnpm run build:catalog-site" in message


def test_export_site_copies_the_bundle_and_replaces_stale_data(tmp_path):
    bundle = tmp_path / "bundle"
    (bundle / "assets").mkdir(parents=True)
    (bundle / "index.html").write_text("<html></html>")
    (bundle / "assets" / "app.js").write_text('"/dashboard/logos/multiqc_icon_dark.svg"')
    site = tmp_path / "site"
    (site / "data" / "outputs").mkdir(parents=True)
    (site / "data" / "outputs" / "gone.json").write_text("{}")

    def fake_export(entries, out_dir, version):
        out_dir.mkdir(parents=True)
        (out_dir / "index.json").write_text(version)
        return {"tools": 1, "outputs": 2, "failed": 0, "index_bytes": 1, "outputs_bytes": 2}

    with (
        patch("depictio.catalog.payload.SITE_BUNDLE_DIR", bundle),
        patch("depictio.catalog.payload.export_site_data", side_effect=fake_export),
    ):
        result = runner.invoke(app, ["export-site", "--out-dir", str(site), "--version", "1.2.3"])

    assert result.exit_code == 0, result.output
    assert (site / "index.html").exists()
    assert "data:image/svg+xml" in (site / "assets" / "app.js").read_text()
    assert (site / "data" / "index.json").read_text() == "1.2.3"
    assert not (site / "data" / "outputs" / "gone.json").exists()
    assert "1 tools, 2 outputs" in result.output


def test_export_site_strict_fails_on_an_output_without_preview(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "index.html").write_text("<html></html>")

    def fake_export(entries, out_dir, version):
        out_dir.mkdir(parents=True)
        return {"tools": 1, "outputs": 2, "failed": 1, "index_bytes": 1, "outputs_bytes": 2}

    with (
        patch("depictio.catalog.payload.SITE_BUNDLE_DIR", bundle),
        patch("depictio.catalog.payload.export_site_data", side_effect=fake_export),
    ):
        lenient = runner.invoke(app, ["export-site", "--out-dir", str(tmp_path / "a")])
        strict = runner.invoke(app, ["export-site", "--out-dir", str(tmp_path / "b"), "--strict"])

    assert lenient.exit_code == 0
    assert strict.exit_code == 1
    assert "could not be previewed" in strict.output


def test_export_site_strict_fails_on_a_render_in_error(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "index.html").write_text("<html></html>")

    def fake_export(entries, out_dir, version):
        out_dir.mkdir(parents=True)
        return {
            "tools": 1,
            "outputs": 2,
            "failed": 0,
            "render_errors": 25,
            "render_error_ids": [f"out_{i}:r{i}" for i in range(20)],
            "index_bytes": 1,
            "outputs_bytes": 2,
        }

    with (
        patch("depictio.catalog.payload.SITE_BUNDLE_DIR", bundle),
        patch("depictio.catalog.payload.export_site_data", side_effect=fake_export),
    ):
        lenient = runner.invoke(app, ["export-site", "--out-dir", str(tmp_path / "a")])
        strict = runner.invoke(app, ["export-site", "--out-dir", str(tmp_path / "b"), "--strict"])

    assert lenient.exit_code == 0
    assert "25 render(s) in error" in lenient.output
    assert strict.exit_code == 1
    assert "25 render(s) failed" in strict.output
    assert "first 20" in strict.output
    assert "out_0:r0" in strict.output
    assert "out_19:r19" in strict.output


@pytest.fixture
def levels():
    """The CLI and MultiQC loggers' levels, put back after the test."""
    loggers = [logging.getLogger(name) for name in ("depictio-cli", "multiqc")]
    saved = [lg.level for lg in loggers]
    yield
    for lg, level in zip(loggers, saved):
        lg.setLevel(level)


@pytest.mark.parametrize(
    ("cli_level", "quiet"), [(logging.ERROR, True), (logging.INFO, False)], ids=["", "-v"]
)
def test_multiqc_warnings_show_only_with_v(levels, cli_level, quiet):
    logging.getLogger("depictio-cli").setLevel(cli_level)
    multiqc = logging.getLogger("multiqc.utils.mqc_colour")

    with catalog._quiet_multiqc():
        assert multiqc.isEnabledFor(logging.WARNING) is not quiet

    assert multiqc.isEnabledFor(logging.WARNING)


def test_the_gallery_help_says_both_modes_need_the_bundle():
    result = runner.invoke(app, ["gallery", "--help"], terminal_width=200)

    help_text = " ".join(result.output.split())
    assert "Served or exported, the page needs the prebuilt bundle" in help_text


# ── recipe links ────────────────────────────────────────────────────────────


def test_a_recipe_links_to_its_source_at_the_installed_release():
    url = catalog.recipe_source_url("pangolin/pangolin_lineages.py", version="1.24.3")
    assert url == (
        "https://github.com/depictio/depictio/blob/v1.24.3/"
        "depictio/catalog/pangolin/pangolin_lineages.py"
    )


def test_a_development_build_links_to_main():
    url = catalog.recipe_source_url("pangolin/pangolin_lineages.py", version="1.24.4.dev0")
    assert url is not None and "/blob/main/" in url


def test_an_unknown_recipe_has_no_link():
    assert catalog.recipe_source_url("nope/missing.py", version="1.24.3") is None


def test_catalog_info_prints_the_recipe_link():
    result = CliRunner().invoke(app, ["info", "pangolin"])
    assert result.exit_code == 0, result.output
    assert "depictio/catalog/pangolin/pangolin_lineages.py" in result.output


def test_catalog_info_links_to_the_published_catalog():
    result = CliRunner().invoke(app, ["info", "pangolin"])
    assert result.exit_code == 0, result.output
    text = "".join(result.output.split())
    assert "catalog:" in result.output
    assert "depictio-catalog/" in text and "#tool=pangolin" in text
    assert "#output=pangolin_report" in text


def test_catalog_info_describes_each_render(monkeypatch):
    from depictio.cli.cli.utils.rich_utils import console

    monkeypatch.setattr(console, "_width", 100)  # a terminal's width, not the 80 of a pipe
    result = CliRunner().invoke(app, ["info", "pangolin"])
    assert result.exit_code == 0, result.output
    out = result.output
    # Title, kind and column bindings, not just the component type.
    assert '"Lineage calls by QC status"' in out
    # A histogram on a categorical column is a bar chart of counts, and says so.
    assert "bar (count)" in out and "count by lineage, color=qc_status" in out
    assert "histogram" not in out
    assert "Mode" not in out
    assert "nunique(lineage)" in out
    assert "Renders (4)" in out
    # Plain words and no Python dict repr anywhere.
    assert "files named *.pangolin.csv" in out
    assert "{'" not in out and "path_glob_alt" not in out
    assert "keyword:" not in out
    assert "depictio catalog preview pangolin_report" in out
    assert "sample:String" in out  # the recipe's columns


def test_catalog_info_json_parses():
    result = CliRunner().invoke(app, ["info", "pangolin", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["id"] == "pangolin"
    assert data["catalog_url"].endswith("#tool=pangolin")
    first = data["outputs"][0]
    assert first["id"] == "pangolin_report"
    assert first["renders_as"][0]["title"] == "Lineage calls by QC status"
    assert first["renders_as"][0]["visu_type"] == "histogram"
    assert first["renders_as"][0]["display_kind"] == "bar (count)"
    assert first["mode"] == "run"
    assert first["recipe_source_url"].endswith("pangolin/pangolin_lineages.py")


def test_catalog_info_output_filters_to_one_output():
    entry = next(e for e in catalog_entries() if len(e.outputs) > 1)
    wanted = entry.outputs[1]
    result = CliRunner().invoke(app, ["info", entry.id, "--output", wanted.id])
    assert result.exit_code == 0, result.output
    assert f"depictio catalog preview {wanted.id}" in result.output
    assert f"depictio catalog preview {entry.outputs[0].id}" not in result.output
    as_json = CliRunner().invoke(app, ["info", entry.id, "--output", wanted.id, "--json"])
    assert [o["id"] for o in json.loads(as_json.output)["outputs"]] == [wanted.id]
    # The short id, without the tool prefix, works too.
    short = wanted.id.removeprefix(f"{entry.id}_")
    assert CliRunner().invoke(app, ["info", entry.id, "--output", short]).exit_code == 0


def test_catalog_info_unknown_output_lists_the_valid_ones():
    result = CliRunner().invoke(app, ["info", "pangolin", "--output", "nope"])
    assert result.exit_code == 1
    assert "pangolin_report" in result.output


def test_catalog_info_brief_is_one_line_per_output():
    result = CliRunner().invoke(app, ["info", "multiqc", "--brief"])
    assert result.exit_code == 0, result.output
    lines = [line for line in result.output.splitlines() if line.strip().startswith("multiqc_")]
    assert len(lines) == len([e for e in catalog_entries() if e.id == "multiqc"][0].outputs)
    assert "Renders" in result.output and "running mode" not in result.output


def test_catalog_list_is_one_row_per_tool():
    result = CliRunner().invoke(app, ["list"])
    assert result.exit_code == 0, result.output
    assert "Outputs" in result.output and "Renders" in result.output
    rows = [line for line in result.output.splitlines() if line.strip().startswith("pangolin")]
    assert len(rows) == 1


@pytest.mark.parametrize(
    ("render", "binding"),
    [
        ({"component": "table", "columns": ["a", "b"]}, "2 columns: a+b"),
        (
            {"component": "interactive", "interactive_type": "Select", "column_name": "c"},
            "Select on c",
        ),
        ({"component": "multiqc", "section": "fastqc"}, "section=fastqc"),
    ],
)
def test_describe_render_bindings(render, binding):
    from depictio.models.components.advanced_viz.catalog import Render

    assert catalog.describe_render(Render(**render))[3] == binding


def catalog_entries():
    from depictio.models.components.advanced_viz.catalog import load_catalog_entries

    return load_catalog_entries()


def _figure(visu_type, **kwargs):
    from depictio.models.components.advanced_viz.catalog import Render

    return Render(component="figure", visu_type=visu_type, dict_kwargs=kwargs)


def test_a_histogram_is_named_for_what_its_axis_makes_it():
    cols = {"lineage": "String", "length": "Int64", "vaf": "Float64", "n": "Int64"}
    assert display_kind(_figure("histogram", x="lineage"), cols) == "bar (count)"
    assert display_kind(_figure("histogram", x="vaf"), cols) == "histogram"
    assert display_kind(_figure("histogram", x="length"), cols) == "histogram"
    # Unknown column or no columns at all: left as the catalog says.
    assert display_kind(_figure("histogram", x="mystery"), cols) == "histogram"
    assert display_kind(_figure("histogram", x="lineage"), None) == "histogram"
    # A categorical x with a y sums it, and says so.
    assert display_kind(_figure("histogram", x="lineage", y="n"), cols) == "bar (sum)"
    # A bar with no y counts rows too; with a y it is a plain bar.
    assert display_kind(_figure("bar", x="lineage"), cols) == "bar (count)"
    assert display_kind(_figure("bar", x="lineage", y="n"), cols) == "bar"


def test_describe_render_bindings_of_counted_and_numeric_histograms():
    cols = {"lineage": "String", "qc": "String", "vaf": "Float64"}
    counted = catalog.describe_render(_figure("histogram", x="lineage", color="qc"), cols)
    assert counted[1:] == ("bar (count)", "", "count by lineage, color=qc")
    numeric = catalog.describe_render(_figure("histogram", x="vaf", color="qc"), cols)
    assert numeric[1] == "histogram" and numeric[3] == "x=vaf color=qc"


def test_catalog_info_labels_a_numeric_histogram_as_one():
    # ampcombi_clusters bins a numeric column (members).
    result = CliRunner().invoke(app, ["info", "ampcombi", "--output", "ampcombi_clusters"])
    assert result.exit_code == 0, result.output
    assert "histogram" in result.output and "x=members" in result.output


# --- one name for a tool or an output ---------------------------------------


def test_info_takes_an_output_id_and_shows_only_that_output():
    result = runner.invoke(app, ["info", "qiime2_alpha_diversity"])
    assert result.exit_code == 0, result.output
    assert "QIIME 2 (qiime2)" in result.output  # the tool header
    assert "depictio catalog preview qiime2_alpha_diversity" in result.output
    assert "depictio catalog preview qiime2_ancombc" not in result.output


def test_info_takes_a_tool_id_and_shows_every_output():
    result = runner.invoke(app, ["info", "qiime2", "--brief"])
    assert result.exit_code == 0, result.output
    assert "qiime2_alpha_diversity" in result.output and "qiime2_ancombc" in result.output


def test_info_resolves_the_short_form_of_an_output():
    for ref in ("qiime2/alpha_diversity", "alpha_diversity"):
        result = runner.invoke(app, ["info", ref])
        assert result.exit_code == 0, (ref, result.output)
        assert "depictio catalog preview qiime2_alpha_diversity" in result.output


def test_a_short_form_shared_by_several_tools_is_ambiguous():
    result = runner.invoke(app, ["info", "report"])
    assert result.exit_code == 1
    assert "ambiguous" in result.output
    assert "output pangolin_report" in result.output and "output nextclade_report" in result.output


def test_an_unknown_name_lists_close_tools_and_outputs():
    result = runner.invoke(app, ["info", "pangolin_rep"])
    assert result.exit_code == 1
    assert "No tool or output 'pangolin_rep'" in result.output
    assert "output pangolin_report" in result.output and "tool pangolin" in result.output


def test_info_output_option_must_agree_with_an_output_argument():
    result = runner.invoke(app, ["info", "qiime2_alpha_diversity", "--output", "ancombc"])
    assert result.exit_code == 1


def test_the_argument_is_called_tool_or_output():
    for command in ("info", "preview"):
        result = runner.invoke(app, [command, "--help"], terminal_width=120)
        assert "TOOL_OR_OUTPUT" in result.output, command


def test_preview_of_a_tool_serves_the_gallery_filtered_to_it(tmp_path):
    out = tmp_path / "p.html"
    with (
        patch("depictio.cli.cli.commands.catalog._bundle_missing", return_value=False),
        patch("depictio.catalog.payload.render_gallery_html", return_value="<html>g</html>") as gal,
        patch("depictio.catalog.payload.render_html") as single,
    ):
        result = runner.invoke(app, ["preview", "qiime2", "--out", str(out), "--no-open"])
    assert result.exit_code == 0, result.output
    single.assert_not_called()
    assert [e.id for e in gal.call_args[0][0]] == ["qiime2"]
    assert out.read_text() == "<html>g</html>"


def test_preview_of_a_tool_with_one_output_previews_that_output(tmp_path):
    out = tmp_path / "p.html"
    with (
        patch("depictio.cli.cli.commands.catalog._bundle_missing", return_value=False),
        patch("depictio.catalog.payload.render_gallery_html") as gal,
        patch("depictio.catalog.payload.render_html", return_value="<html>o</html>") as single,
    ):
        result = runner.invoke(app, ["preview", "pangolin", "--out", str(out), "--no-open"])
    assert result.exit_code == 0, result.output
    gal.assert_not_called()
    assert single.call_args[0][0].id == "pangolin_report"


def test_preview_of_a_tool_without_the_bundle_opens_the_tool_deep_link(no_bundle):
    result = runner.invoke(app, ["preview", "qiime2"])
    url = "https://depictio.github.io/depictio-catalog/v1.24.6/#tool=qiime2"
    assert result.exit_code == 0, result.output
    no_bundle.assert_called_once_with(url)


def test_preview_accepts_the_short_form_of_an_output(no_bundle):
    result = runner.invoke(app, ["preview", "qiime2/alpha_diversity"])
    assert result.exit_code == 0, result.output
    no_bundle.assert_called_once_with(
        "https://depictio.github.io/depictio-catalog/v1.24.6/#output=qiime2_alpha_diversity"
    )
