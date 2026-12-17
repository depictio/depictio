"""Offline unit tests for scripts/nfcore_monitor.py (no network)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import urllib.error
from pathlib import Path
from types import ModuleType

import pytest
from packaging.version import Version

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "nfcore_monitor.py"


@pytest.fixture(scope="module")
def nfm() -> ModuleType:
    spec = importlib.util.spec_from_file_location("nfcore_monitor", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_discover_pipelines_finds_templated_pipelines(nfm: ModuleType) -> None:
    pipelines = nfm.discover_pipelines()
    # The repo ships at least these two; non-version dirs (recipes/) are ignored.
    assert "ampliseq" in pipelines
    assert "viralrecon" in pipelines
    assert Version("2.16.0") in pipelines["ampliseq"]


def test_local_latest_version_picks_highest(nfm: ModuleType) -> None:
    versions = [Version("2.14.0"), Version("2.16.0"), Version("2.9.0")]
    assert nfm.local_latest_version(versions) == Version("2.16.0")


def test_substitute_vars_resolves_group_col_and_drops_data_root(nfm: ModuleType) -> None:
    raw = "qiime2/ancombc/differentials/Category-{GROUP_COL}-level-2/lfc_slice.csv"
    assert (
        nfm.substitute_vars(raw, {"GROUP_COL": "habitat"})
        == "qiime2/ancombc/differentials/Category-habitat-level-2/lfc_slice.csv"
    )
    assert nfm.substitute_vars("{DATA_ROOT}/input/samplesheet.csv", {}) == "input/samplesheet.csv"


def test_substitute_vars_leaves_unknown_tokens_intact(nfm: ModuleType) -> None:
    # An unresolved token should remain so it surfaces as missing in the report.
    assert nfm.substitute_vars("a/{UNKNOWN}/b.csv", {}) == "a/{UNKNOWN}/b.csv"


def test_path_resolves_exact_glob_and_dir(nfm: ModuleType) -> None:
    keys = ["qiime2/barplot/level-2.csv", "multiqc/multiqc_data/multiqc.parquet"]
    key_set = set(keys)
    assert nfm._path_resolves("qiime2/barplot/level-2.csv", keys, key_set)  # exact
    assert nfm._path_resolves("qiime2/barplot/*.csv", keys, key_set)  # glob
    assert nfm._path_resolves("multiqc/multiqc_data", keys, key_set)  # dir prefix
    assert not nfm._path_resolves("qiime2/barplot/level-9.csv", keys, key_set)  # missing


def test_nearest_prefix_finds_longest_existing_dir(nfm: ModuleType) -> None:
    keys = ["qiime2/ancombc/Category-habitat/differentials/lfc_slice.csv"]
    missing = "qiime2/ancombc/differentials/Category-habitat-level-2/lfc_slice.csv"
    assert nfm._nearest_prefix(missing, keys) == "qiime2/ancombc/"
    assert nfm._nearest_prefix("nope/x.csv", keys) is None


def test_build_drift_report_counts_missing_and_resolved(nfm: ModuleType) -> None:
    keys = ["qiime2/barplot/level-2.csv"]
    source_paths = [
        ("taxonomy", "barplot", "qiime2/barplot/level-2.csv", False),  # resolves
        ("ancombc", "lfc", "qiime2/ancombc/gone.csv", False),  # missing
        ("opt", "x", "qiime2/whatever/optional.csv", True),  # optional -> not missing
    ]
    report, n_problems = nfm.build_drift_report(
        "ampliseq", "2.16.0", "2.17.0", "ampliseq/results-abc/", source_paths, keys
    )
    assert n_problems == 1
    assert "qiime2/ancombc/gone.csv" in report
    assert "1 resolved, 1 missing, 1 optional-absent" in report
    # optional-absent stays visible (coverage) but is never counted as drift
    assert "qiime2/whatever/optional.csv — optional route, not exercised by megatest" in report
    assert "2.16.0 → 2.17.0" in report
    assert "action needed" in report  # overall status reflects the missing path


def test_build_drift_report_includes_recipe_and_catalog_layers(nfm: ModuleType) -> None:
    keys = ["qiime2/barplot/level-2.csv"]
    source_paths = [("taxonomy", "barplot", "qiime2/barplot/level-2.csv", False)]
    recipe_results = [
        nfm.RecipeCheck("taxonomy", "qiime2/x.py", "PASS", "10 rows × 3 cols"),
        nfm.RecipeCheck("ancombc", "qiime2/y.py", "FAIL", "missing output column 'lfc'"),
        nfm.RecipeCheck("sunburst", "qiime2/z.py", "SKIPPED", "consumes upstream DCs (dc_ref)"),
    ]
    report, n_problems = nfm.build_drift_report(
        "ampliseq",
        "2.16.0",
        "2.17.0",
        "ampliseq/results-abc/",
        source_paths,
        keys,
        recipe_results,
        ("PASS", "OK: 12 catalog tool(s) valid"),
    )
    # one recipe FAIL drives the problem count even though all paths resolve
    assert n_problems == 1
    assert "Recipe execution — 1 pass, 1 fail, 1 skipped" in report
    assert "missing output column 'lfc'" in report
    assert "Catalog validate — ✅ PASS" in report


def test_check_updates_flags_newer_release(
    nfm: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without the nf-co.re index (offline) the GitHub releases API is the source.
    monkeypatch.setattr(nfm, "load_index_or_none", lambda: None)

    def fake_latest(pipeline: str, token: str | None = None) -> str | None:
        return {"ampliseq": "9.9.9", "viralrecon": None}.get(pipeline, "0.0.1")

    monkeypatch.setattr(nfm, "fetch_latest_release", fake_latest)
    by_pipeline = {r["pipeline"]: r for r in nfm.check_updates()}
    assert by_pipeline["ampliseq"]["update_available"] is True
    # A failed (None) lookup must never report an update.
    assert by_pipeline["viralrecon"]["update_available"] is False


def test_check_updates_prefers_index_over_github(
    nfm: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = {
        "remote_workflows": [
            {
                "name": "ampliseq",
                "releases": [
                    {
                        "tag_name": "9.9.9",
                        "tag_sha": "a" * 40,
                        "published_at": "2030-01-01T00:00:00Z",
                    },
                    {
                        "tag_name": "2.18.0",
                        "tag_sha": "b" * 40,
                        "published_at": "2026-06-17T00:00:00Z",
                    },
                    {
                        "tag_name": "dev",
                        "tag_sha": "c" * 40,
                        "published_at": "2030-02-01T00:00:00Z",
                    },
                ],
            }
        ]
    }
    asked_github: list[str] = []

    def fake_latest(pipeline: str, token: str | None = None) -> str | None:
        asked_github.append(pipeline)
        return "0.0.1"

    monkeypatch.setattr(nfm, "fetch_latest_release", fake_latest)
    by_pipeline = {r["pipeline"]: r for r in nfm.check_updates(index=index)}
    # The index answers for ampliseq (9.9.9, never the dev pseudo-release) ...
    assert by_pipeline["ampliseq"]["remote"] == "9.9.9"
    assert by_pipeline["ampliseq"]["update_available"] is True
    assert "ampliseq" not in asked_github
    # ... and GitHub is only asked for pipelines the index does not know.
    assert "viralrecon" in asked_github
    assert by_pipeline["viralrecon"]["remote"] == "0.0.1"
    assert nfm.latest_release_tag("ampliseq", index) == "9.9.9"


def test_resolve_results_prefix_delegates_to_resolve_run(
    nfm: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    calls: list[dict] = []

    def fake_resolve_run(pipeline, version=None, run_root="", index=None, region=None, **kw):
        calls.append(
            {"pipeline": pipeline, "version": version, "run_root": run_root, "index": index}
        )
        return SimpleNamespace(root_prefix=f"{pipeline}/results-{'a' * 40}/{run_root}")

    monkeypatch.setattr(nfm, "resolve_run", fake_resolve_run)
    index = {"remote_workflows": []}
    prefix = nfm.resolve_results_prefix(
        "rnaseq", version="3.26.0", index=index, run_root="aligner_star_salmon"
    )
    assert prefix == f"rnaseq/results-{'a' * 40}/aligner_star_salmon/"
    assert calls == [
        {
            "pipeline": "rnaseq",
            "version": "3.26.0",
            "run_root": "aligner_star_salmon/",
            "index": index,
        }
    ]
    # An explicit hash short-circuits the lookup (no resolve_run call) and keeps the run_root.
    assert (
        nfm.resolve_results_prefix("rnaseq", "deadbeef", run_root="aligner_star_salmon/")
        == "rnaseq/results-deadbeef/aligner_star_salmon/"
    )
    assert len(calls) == 1


def test_build_drift_report_shows_run_root_and_fallback_note(nfm: ModuleType) -> None:
    keys = ["multiqc/star_salmon/multiqc_report_data/multiqc.parquet"]
    source_paths = [("multiqc", "parquet", keys[0], False)]
    report, n_problems = nfm.build_drift_report(
        "rnaseq",
        "3.26.0",
        "3.27.0",
        "rnaseq/results-abc/",
        source_paths,
        keys,
        run_root="aligner_star_salmon/",
        note="nf-core/rnaseq 3.27.0: megatest run is empty. Falling back to `rnaseq/results-abc/`.",
    )
    assert n_problems == 0
    header = report.splitlines()[2]
    assert "Megatest: `s3://nf-core-awsmegatests/rnaseq/results-abc/`" in header
    assert "run_root: `aligner_star_salmon/`" in header
    assert "> ⚠️ nf-core/rnaseq 3.27.0: megatest run is empty" in report
    # Without a run_root or note the header stays as before.
    plain, _ = nfm.build_drift_report(
        "rnaseq", "3.26.0", "3.27.0", "rnaseq/results-abc/", source_paths, keys
    )
    assert "run_root" not in plain and "⚠️" not in plain


def test_validate_one_recipe_skips_dc_ref_recipes(nfm: ModuleType, tmp_path: Path) -> None:
    # A recipe consuming an upstream DC (dc_ref) reads no megatest file, so it is
    # skipped before any download/execution — no network needed.
    pytest.importorskip("depictio.recipes")  # needs the editable install (present in CI)
    from types import SimpleNamespace

    module = SimpleNamespace(SOURCES=[SimpleNamespace(dc_ref="variants_long", path=None)])
    result = nfm._validate_one_recipe(
        "upset",
        "nf-core/viralrecon/upset.py",
        module,
        {},
        {},
        "viralrecon/results-x/",
        {},
        tmp_path,
        "3.0.0",
        50.0,
    )
    assert result.status == "SKIPPED"
    assert "dc_ref" in result.detail


def test_validate_one_recipe_skips_optional_dc_with_absent_source(
    nfm: ModuleType, tmp_path: Path
) -> None:
    # An `optional: true` DC (route-gated, e.g. ampliseq multiregion/SIDLE) whose
    # source file the default-profile megatest never produces must be SKIPPED,
    # not FAILed — absence is pruning, not drift.
    pytest.importorskip("depictio.recipes")
    from types import SimpleNamespace

    module = SimpleNamespace(
        SOURCES=[
            SimpleNamespace(
                dc_ref=None,
                glob_pattern=None,
                ref="reconstructed",
                path="sidle/reconstructed/reconstructed_merged.tsv",
                optional=False,
            )
        ]
    )
    result = nfm._validate_one_recipe(
        "sidle_reconstructed",
        "sidle/reconstructed.py",
        module,
        {},
        {},
        "ampliseq/results-x/",
        {},  # megatest has no sidle/ files at all
        tmp_path,
        "2.16.0",
        50.0,
        dc_optional=True,
    )
    assert result.status == "SKIPPED"
    assert "optional route not exercised" in result.detail
    # Without the DC-level flag the same absence is a genuine failure.
    result = nfm._validate_one_recipe(
        "sidle_reconstructed",
        "sidle/reconstructed.py",
        module,
        {},
        {},
        "ampliseq/results-x/",
        {},
        tmp_path,
        "2.16.0",
        50.0,
        dc_optional=False,
    )
    assert result.status == "FAIL"
    assert "source file absent" in result.detail


def test_resolve_results_prefix_with_explicit_hash(nfm: ModuleType) -> None:
    # No network: an explicit hash short-circuits S3 discovery.
    assert nfm.resolve_results_prefix("ampliseq", "deadbeef") == "ampliseq/results-deadbeef/"
    assert (
        nfm.resolve_results_prefix("ampliseq", "results-deadbeef") == "ampliseq/results-deadbeef/"
    )


def test_substitute_vars_resolves_data_root_inside_a_var_value(nfm: ModuleType) -> None:
    # rnaseq's SAMPLESHEET_FILE value itself starts with {DATA_ROOT}/.
    out = nfm.substitute_vars(
        "{SAMPLESHEET_FILE}", {"SAMPLESHEET_FILE": "{DATA_ROOT}/input/samplesheet.csv"}
    )
    assert out == "input/samplesheet.csv"
    assert nfm.is_user_input(out)
    assert not nfm.is_user_input("star_salmon/salmon.merged.gene_tpm.tsv")


def test_diff_structure_reports_moved_removed_added_and_lost_paths(nfm: ModuleType) -> None:
    old = [
        "fastqc/s1.zip",
        "star_salmon/salmon.merged.gene_tpm.tsv",
        "multiqc/multiqc_data/multiqc.parquet",
        "trimgalore/s1.txt",
    ]
    new = [
        "fastqc/s2.zip",  # sample names differ: not a change
        "salmon/salmon.merged.gene_tpm.tsv",  # star_salmon -> salmon: close name
        "multiqc/multiqc_data/multiqc.parquet",
        "stringtie/s1.gtf",  # new directory
    ]
    source_paths = [
        ("matrix", "m", "star_salmon/salmon.merged.gene_tpm.tsv", False),  # read, now gone
        ("mqc", "p", "multiqc/multiqc_data/multiqc.parquet", False),  # still there
        ("opt", "o", "star_salmon/optional.tsv", True),  # optional: never "lost"
    ]
    diff = nfm.diff_structure(old, new, source_paths)
    assert diff.lost_paths == [("matrix", "m", "star_salmon/salmon.merged.gene_tpm.tsv")]
    assert ("star_salmon/", "salmon/") in diff.moved
    assert diff.removed == ["trimgalore/"]
    assert diff.added == ["stringtie/"]


def test_diff_structure_identical_runs_is_empty(nfm: ModuleType) -> None:
    keys = ["a/x.csv", "b/c/y.csv"]
    diff = nfm.diff_structure(keys, list(keys), [("t", "r", "a/x.csv", False)])
    assert (diff.removed, diff.added, diff.moved, diff.lost_paths) == ([], [], [], [])


@pytest.mark.parametrize(
    ("kwargs", "key"),
    [
        # a major bump needs a person, whatever the data says
        ({"local": "2.18.0", "new": "3.0.0", "new_data": True}, "review"),
        ({"local": "2.18.0", "new": "3.0.0", "new_data": False}, "review"),
        # no run of its own: nothing is judged from another release's data
        ({"local": "5.1.1", "new": "5.1.2", "new_data": False, "n_problems": 4}, "unverified"),
        ({"local": "1.0.0", "new": "1.1.0", "new_data": True, "n_problems": 2}, "review"),
        ({"local": "1.0.0", "new": "1.0.1", "new_data": True, "lost": True}, "review"),
        ({"local": "1.0.0", "new": "1.0.1", "new_data": True, "passes": 3, "skips": 1}, "verified"),
        ({"local": "1.0.0", "new": "1.0.1", "new_data": True, "structure": True}, "probable"),
        # a run folder that compares clean on nothing proves nothing
        (
            {"local": "1.0.0", "new": "1.0.1", "new_data": True, "structure": True, "checked": 0},
            "unverified",
        ),
        ({"local": "1.0.0", "new": "1.0.1", "new_data": True}, "unverified"),
    ],
)
def test_compute_verdict(nfm: ModuleType, kwargs: dict, key: str) -> None:
    results = [nfm.RecipeCheck("t", "r", "PASS", "ok")] * kwargs.get("passes", 0)
    results += [nfm.RecipeCheck("t", "r", "SKIPPED", "glob source not executed")] * kwargs.get(
        "skips", 0
    )
    # dc_ref recipes cannot break from a layout move and do not dilute coverage
    results += [nfm.RecipeCheck("t", "r", "SKIPPED", "consumes upstream DCs (dc_ref)")] * 10
    structure = None
    if kwargs.get("structure") or kwargs.get("lost"):
        lost = [("t", "r", "p")] if kwargs.get("lost") else []
        structure = nfm.StructureDiff([], [], [], lost, n_checked=kwargs.get("checked", 3))
    verdict = nfm.compute_verdict(
        kwargs["local"],
        kwargs["new"],
        new_data=kwargs["new_data"],
        n_problems=kwargs.get("n_problems", 0),
        recipe_results=results,
        structure=structure,
    )
    assert verdict.key == key


def test_build_drift_report_headline_carries_verdict_and_structure(nfm: ModuleType) -> None:
    keys = ["a/x.csv"]
    diff = nfm.diff_structure(["a/x.csv", "gone/y.csv"], keys, [])
    report, _ = nfm.build_drift_report(
        "hic",
        "2.0.0",
        "2.1.0",
        "hic/results-abc/",
        [("t", "r", "a/x.csv", False)],
        keys,
        verdict=nfm.Verdict("probable", "run folder unchanged"),
        structure_lines=nfm.render_structure(diff, "2.0.0", 2, 1),
    )
    assert report.splitlines()[2].startswith("**🟡 probable — run folder unchanged**")
    assert "## Run structure vs 2.0.0 — 2 → 1 keys" in report
    assert "➖ `gone/` only in 2.0.0" in report
    assert "github.com/nf-core/hic/blob/master/CHANGELOG.md" in report


def test_report_pipeline_without_a_release_run_judges_nothing(
    nfm: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_run(*args: object, **kwargs: object) -> str:
        raise nfm.MegatestError("nf-core/hic 2.1.0: megatest run is empty", "| table |")

    monkeypatch.setattr(nfm, "resolve_results_prefix", no_run)
    monkeypatch.setattr(nfm, "run_catalog_validate", lambda: ("PASS", "OK"))
    monkeypatch.setattr(nfm, "params_drift", lambda *a: (["## Params — same"], 0))
    report = nfm.report_pipeline("hic", "2.1.0", index={})
    assert report.verdict.key == "unverified"
    assert "## Params — same" in report.markdown
    assert "> ⚠️ nf-core/hic 2.1.0: megatest run is empty" in report.markdown
    assert "| table |" not in report.markdown  # the fallback table stays out of the report
    assert "Nothing was compared" in report.markdown


def test_wave_summary_orders_by_verdict_and_titles_counts(nfm: ModuleType) -> None:
    def rep(name: str, key: str) -> object:
        return nfm.PipelineReport(name, "1.0.0", "1.1.0", nfm.Verdict(key, "why"), "# r", 0)

    reports = [rep("b", "unverified"), rep("a", "review"), rep("c", "verified")]
    assert nfm.wave_title(reports) == "nf-core wave: 3 release(s) — ❌1 ✅1 ⚪1"
    summary = nfm.build_wave_summary(reports)
    body = summary.splitlines()
    rows = [line for line in body if line.startswith("| `")]
    assert [r.split("`")[1] for r in rows] == ["a", "c", "b"]  # review, verified, unverified
    assert ".nfcore-monitor/a-1.1.0.md" in summary


def test_diff_structure_counts_only_paths_the_old_run_had(nfm: ModuleType) -> None:
    old = ["multiqc/multiqc_data/multiqc.parquet", "multiqc/ms2rescore/a.tsv"]
    new = ["multiqc/multiqc_data/multiqc.parquet"]
    read = [
        ("manifest", "keys", "multiqc/multiqc_data/*.parquet", False),  # in both
        ("manifest", "keys", "multiqc/ms2rescore/*.tsv", False),  # read, then gone
        ("manifest", "keys", "never/existed/*.csv", False),  # not in the old run: not checked
    ]
    diff = nfm.diff_structure(old, new, read)
    assert diff.n_checked == 2
    assert [p for _, _, p in diff.lost_paths] == ["multiqc/ms2rescore/*.tsv"]
    assert diff.removed == ["multiqc/ms2rescore/"]


def test_verified_reason_names_the_paths_that_were_compared(nfm: ModuleType) -> None:
    passed = [nfm.RecipeCheck("t", "r", "PASS", "ok")]
    structure = nfm.StructureDiff([], [], [], [], n_checked=29)
    verdict = nfm.compute_verdict(
        "3.10.0", "3.11.0", new_data=True, n_problems=0, recipe_results=passed, structure=structure
    )
    assert verdict.key == "verified"
    assert verdict.reason == (
        "1 of 1 file-based recipes ran on its data; 29 path(s) the template reads are unchanged"
    )


def test_a_broken_rule_needs_review_even_without_a_run(
    nfm: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two schemas are enough to know a rule broke: no megatest needed."""

    def no_run(*args: object, **kwargs: object) -> str:
        raise nfm.MegatestError("nf-core/hic 2.1.0: megatest run is empty", "")

    monkeypatch.setattr(nfm, "resolve_results_prefix", no_run)
    monkeypatch.setattr(nfm, "run_catalog_validate", lambda: ("PASS", "OK"))
    monkeypatch.setattr(nfm, "params_drift", lambda *a: (["- ❌ `X` reads `p`, gone"], 1))
    report = nfm.report_pipeline("hic", "2.1.0", index={})
    assert report.verdict.key == "review"
    assert "from_params rule(s) broken" in report.verdict.reason


def test_params_drift_reads_both_schemas(nfm: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    from depictio.cli.cli.utils import template_check

    schemas = {
        "1.0.0": {"properties": {"skip_x": {"type": "boolean"}}},
        "2.0.0": {"properties": {"skip_xx": {"type": "boolean"}, "skip_new": {"type": "boolean"}}},
    }
    monkeypatch.setattr(template_check, "fetch_schema", lambda p, r, cache=None: schemas[r])
    template = {
        "template": {
            "template_id": "nf-core/demo/1.0.0",
            "description": "d",
            "version": "1.0.0",
            "variables": [{"name": "X", "description": "x", "from_params": {"param": "skip_x"}}],
        }
    }
    lines, problems = nfm.params_drift(template, "demo", "1.0.0", "2.0.0")
    assert problems == 1
    assert "`X` reads `skip_x`, gone from the release; renamed to `skip_xx`" in "\n".join(lines)


def test_an_error_running_the_template_on_both_runs_needs_review(nfm: ModuleType) -> None:
    """Recipes passing on the new run prove nothing when the differential run
    found a source the recipe silently fell back from (ampliseq 3.x)."""
    passing = [nfm.RecipeCheck("t", "r", "PASS", "ok")] * 3
    structure = nfm.StructureDiff([], [], [], [], n_checked=3)
    verdict = nfm.compute_verdict(
        "1.0.0", "1.0.1", new_data=True, n_problems=0,
        recipe_results=passing, structure=structure, diff_errors=2,
    )  # fmt: skip
    assert verdict.key == "review"
    assert "both runs" in verdict.reason


def test_diff_variables_leave_out_the_vendored_paths(nfm: ModuleType) -> None:
    template = {
        "template": {
            "reference": {
                "vars": {"GROUP_COL": "habitat", "METADATA_FILE": "{DATA_ROOT}/input/m.tsv"}
            }
        }
    }
    assert nfm._diff_variables(template) == {"GROUP_COL": "habitat"}


# -- bump: a version a pull request adds, against the one it was copied from ---

_SHA_A, _SHA_B = "a" * 40, "b" * 40


def _bump_tree(root: Path, versions: dict[str, str | None]) -> Path:
    """``versions``: version → the results_sha its megatest.yaml pins (None: no file)."""
    for version, sha in versions.items():
        d = root / "demo" / version
        d.mkdir(parents=True)
        (d / "template.yaml").write_text("template: {}\n")
        if sha is not None:
            (d / "megatest.yaml").write_text(
                f'pipeline: "demo"\nversion: "{version}"\nresults_sha: {sha}\nkeys: []\n'
            )
    return root


def test_a_bump_is_compared_with_the_version_below_it(
    nfm: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _bump_tree(tmp_path, {"1.0.0": _SHA_A, "1.2.0": _SHA_A, "2.0.0": _SHA_A})
    monkeypatch.setattr(nfm, "NFCORE_PROJECTS_DIR", root)
    assert nfm.previous_version("demo", "2.0.0", root) == "1.2.0"

    calls: list[dict] = []

    def fake_ingestion(template, pipeline, local, new_version, old_prefix, new_prefix, **kw):
        calls.append({"local": local, "new": new_version, "old": old_prefix,
                      "new_prefix": new_prefix, **kw})  # fmt: skip
        return ["## Differential ingestion — x: 1 error(s), 0 warning(s)"], 1

    monkeypatch.setattr(nfm, "differential_ingestion", fake_ingestion)
    # The copied megatest.yaml still names the old run: the release's own is looked up.
    monkeypatch.setattr(
        nfm, "resolve_run", lambda *a, **k: type("Run", (), {"results_sha": _SHA_B})()
    )
    text, errors = nfm.bump_report("demo", "2.0.0", index={})

    assert errors == 1
    (call,) = calls
    assert (call["local"], call["new"], call["new_template_version"]) == ("1.2.0", "2.0.0", "2.0.0")
    assert call["old"] == f"demo/results-{_SHA_A}/"
    assert call["new_prefix"] == f"demo/results-{_SHA_B}/"
    assert call["strict"] is True
    assert "### Differential ingestion" in text  # demoted under the bump's own title


def test_a_bump_with_nothing_to_compare_says_so_and_fails_nothing(
    nfm: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _bump_tree(tmp_path, {"1.0.0": None, "2.0.0": _SHA_B, "0.9.0-only": None})
    monkeypatch.setattr(nfm, "NFCORE_PROJECTS_DIR", root)

    text, errors = nfm.bump_report("demo", "1.0.0", index={})
    assert errors == 0 and "no earlier version" in text

    text, errors = nfm.bump_report("demo", "2.0.0", index={})
    assert errors == 0 and "no pinned run" in text

    with pytest.raises(nfm.ReportError):
        nfm.bump_report("demo", "3.0.0", index={})


# ---------------------------------------------------------------------------
# #1200: a verdict is never vacuous, and a reviewed release is not reported again
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "reason",
    [
        "nf-core/hic 2.1.0: megatest run s3://b/hic/results-abc/ is empty, failed or truncated",
        "nf-core/hic 2.1.0: no megatest run for this release",
        "nf-core/hic 2.1.0: megatest listing is truncated",
    ],
)
def test_an_empty_truncated_or_missing_megatest_is_never_valid(
    nfm: ModuleType, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    def no_run(*args: object, **kwargs: object) -> str:
        raise nfm.MegatestError(reason)

    monkeypatch.setattr(nfm, "resolve_results_prefix", no_run)
    monkeypatch.setattr(nfm, "run_catalog_validate", lambda: ("PASS", "OK"))
    monkeypatch.setattr(nfm, "params_drift", lambda *a: ([], 0))
    report = nfm.report_pipeline("hic", "2.1.0", index={})
    assert report.verdict.key == "unverified"
    assert report.verdict.key not in {"verified", "probable"}
    assert not re.search(r"\bvalid\b", report.markdown.lower())
    assert "✅" not in report.markdown
    assert reason in report.markdown


def test_a_valid_megatest_is_judged_on_its_own_data(nfm: ModuleType) -> None:
    ran = [nfm.RecipeCheck("t", "r", "PASS", "ok")] * 3
    verdict = nfm.compute_verdict(
        "1.0.0", "1.0.1", new_data=True, n_problems=0, recipe_results=ran, structure=None
    )
    assert verdict.key == "verified"
    assert "3 of 3" in verdict.reason


def test_skipped_recipes_are_counted_not_hidden(nfm: ModuleType) -> None:
    skipped = [nfm.RecipeCheck("t", "r", "SKIPPED", "glob source not executed")] * 4
    structure = nfm.StructureDiff([], [], [], [], n_checked=5)
    verdict = nfm.compute_verdict(
        "1.0.0", "1.0.1", new_data=True, n_problems=0, recipe_results=skipped, structure=structure
    )
    assert verdict.key == "probable"
    assert "0 of 4 recipes ran" in verdict.reason


_CLOSED_WAVE_BODY = """# nf-core wave: 4 release(s) — ❌1 ✅1 🟡1 ⚪1

| Pipeline | Template → release | Verdict | Why | Report |
|---|---|---|---|---|
| `hic` | 2.1.0 → 3.0.0 | ❌ review needed | major version bump | `.nfcore-monitor/hic-3.0.0.md` |
| `rnaseq` | 3.19.0 → 3.20.0 | ✅ verified | 3 of 3 recipes ran | `.nfcore-monitor/rnaseq-3.20.0.md` |
| `sarek` | 3.4.0 → 3.5.0 | 🟡 probable | run folder unchanged | `.nfcore-monitor/sarek-3.5.0.md` |
| `nanoseq` | 3.0.0 → 3.1.0 | ⚪ unverified | no usable megatest run | `.nfcore-monitor/nanoseq-3.1.0.md` |
"""


def test_only_verified_or_probable_rows_of_a_closed_wave_are_reviewed(nfm: ModuleType) -> None:
    # ⚪ waits for a real run and ❌ may have been closed without a bump: both come back.
    assert nfm.reviewed_releases([_CLOSED_WAVE_BODY, "", "no table"]) == {
        ("rnaseq", "3.20.0"),
        ("sarek", "3.5.0"),
    }


def test_an_unverified_row_of_a_closed_wave_is_reported_again(nfm: ModuleType) -> None:
    reviewed = nfm.reviewed_releases([_CLOSED_WAVE_BODY])
    targets = [("nanoseq", "3.1.0"), ("hic", "3.0.0"), ("rnaseq", "3.20.0")]
    assert nfm.drop_reviewed(targets, reviewed) == [("nanoseq", "3.1.0"), ("hic", "3.0.0")]


def test_the_acknowledged_list_counts_as_reviewed(nfm: ModuleType) -> None:
    assert nfm.reviewed_releases([], ["rnafusion@4.2.1", " ", "bad"]) == {("rnafusion", "4.2.1")}


def test_a_reviewed_release_is_not_reported_again_but_a_newer_one_is(nfm: ModuleType) -> None:
    reviewed = nfm.reviewed_releases([_CLOSED_WAVE_BODY])
    targets = [("rnaseq", "3.20.0"), ("rnaseq", "3.20.1")]
    assert nfm.drop_reviewed(targets, reviewed) == [("rnaseq", "3.20.1")]


def test_a_forced_pipeline_is_reported_even_if_reviewed(nfm: ModuleType) -> None:
    reviewed = {("hic", "3.0.0")}
    assert nfm.drop_reviewed([("hic", "3.0.0")], reviewed, force="hic") == [("hic", "3.0.0")]


def _wave_args(tmp_path: Path, force: str = "") -> argparse.Namespace:
    return argparse.Namespace(
        no_exec=True, max_file_mb=1.0, out_dir=str(tmp_path / "out"), force_pipeline=force
    )


def _wire_wave(
    nfm: ModuleType, monkeypatch: pytest.MonkeyPatch, bodies: list[str]
) -> list[tuple[str, str | None]]:
    """Stub the network and the reports of ``cmd_wave``; return what it reported."""
    reported: list[tuple[str, str | None]] = []

    def fake_report(pipeline: str, version: str | None, **kwargs: object) -> object:
        reported.append((pipeline, version))
        verdict = nfm.Verdict("verified", "ok")
        return nfm.PipelineReport(pipeline, "1.0.0", version or "?", verdict, "# r\n", 0)

    updates = [
        {"pipeline": "rnaseq", "remote": "3.20.0", "update_available": True},
        {"pipeline": "nanoseq", "remote": "3.1.0", "update_available": True},
        {"pipeline": "hic", "remote": "3.0.0", "update_available": True},
    ]
    monkeypatch.setattr(nfm, "load_index_or_none", lambda: None)
    monkeypatch.setattr(nfm, "check_updates", lambda **kw: updates)
    monkeypatch.setattr(nfm, "fetch_closed_wave_bodies", lambda token, repo: bodies)
    monkeypatch.setattr(nfm, "read_acknowledged", lambda: [])
    monkeypatch.setattr(nfm, "report_pipeline", fake_report)
    return reported


def test_cmd_wave_drops_a_reviewed_release_and_keeps_the_unverified_one(
    nfm: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reported = _wire_wave(nfm, monkeypatch, [_CLOSED_WAVE_BODY])
    assert nfm.cmd_wave(_wave_args(tmp_path)) == 0
    # rnaseq 3.20.0 is ✅ in the closed PR: dropped. ⚪ nanoseq and ❌ hic are reported again.
    assert reported == [("nanoseq", "3.1.0"), ("hic", "3.0.0")]


def test_cmd_wave_force_pipeline_bypasses_the_reviewed_filter(
    nfm: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reported = _wire_wave(nfm, monkeypatch, [_CLOSED_WAVE_BODY])
    assert nfm.cmd_wave(_wave_args(tmp_path, force="rnaseq")) == 0
    assert ("rnaseq", "3.20.0") in reported


def _fake_http_get(answers: list[bytes]):  # noqa: ANN202
    calls: list[str] = []

    def fake(url: str, headers: dict[str, str] | None = None, **kw: object) -> bytes:
        calls.append(url)
        return answers[len(calls) - 1]

    fake.calls = calls  # type: ignore[attr-defined]
    return fake


@pytest.mark.parametrize("answer", [b'{"message": "Bad credentials"}', b"null", b"not json"])
def test_a_malformed_closed_pr_answer_fails_open(
    nfm: ModuleType, monkeypatch: pytest.MonkeyPatch, answer: bytes
) -> None:
    monkeypatch.setattr(nfm, "http_get", _fake_http_get([answer]))
    assert nfm.fetch_closed_wave_bodies("tok", "o/r") == []


def test_an_unreachable_github_fails_open(nfm: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*args: object, **kwargs: object) -> bytes:
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(nfm, "http_get", down)
    assert nfm.fetch_closed_wave_bodies("tok", "o/r") == []


def test_closed_wave_prs_are_read_page_by_page(
    nfm: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    page1 = json.dumps([{"body": f"b{i}"} for i in range(100)]).encode()
    page2 = json.dumps([{"body": "last"}, {"body": None}]).encode()
    fake = _fake_http_get([page1, page2])
    monkeypatch.setattr(nfm, "http_get", fake)
    bodies = nfm.fetch_closed_wave_bodies(None, "o/r")
    assert len(bodies) == 102
    assert bodies[100:] == ["last", ""]
    assert fake.calls[0].endswith("&page=1") and fake.calls[1].endswith("&page=2")


def test_the_closed_pr_fetch_is_bounded(nfm: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    full = json.dumps([{"body": "x"}] * 100).encode()
    fake = _fake_http_get([full] * 50)
    monkeypatch.setattr(nfm, "http_get", fake)
    nfm.fetch_closed_wave_bodies(None, "o/r")
    assert len(fake.calls) == nfm.WAVE_PR_MAX_PAGES
