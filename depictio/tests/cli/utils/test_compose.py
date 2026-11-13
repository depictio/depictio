"""The composer: a results directory in, an ordinary template out.

Runs on the bundled runs (the catalog conformance run, nf-core/viralrecon and
nf-core/ampliseq) and on small synthetic directories; nothing is ingested.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from depictio.cli.cli.utils.compose import (
    ComposedTemplate,
    Composition,
    _resolve_recipe_sources,
    compose_run,
    compose_template,
    distinct_labels,
    glob_regex,
    include_regex,
    looks_headerless,
    match_files,
    propose_unrecognised,
    walk,
)
from depictio.cli.cli.utils.compose_layout import card_row_widths
from depictio.cli.cli.utils.multiqc_parquet import parquet_plots
from depictio.models.components.advanced_viz.catalog import match_run_dir

REPO = Path(__file__).resolve().parents[4]
PROJECTS = REPO / "depictio" / "projects"
CONFORMANCE = PROJECTS / "init" / "catalog_conformance" / "run_1"
VIRALRECON = PROJECTS / "nf-core" / "viralrecon" / "3.0.0" / "run_1"
AMPLISEQ_214 = PROJECTS / "nf-core" / "ampliseq" / "2.14.0"
AMPLISEQ_216 = PROJECTS / "nf-core" / "ampliseq" / "2.16.0"


def _load(template: ComposedTemplate) -> tuple[dict, dict]:
    project = yaml.safe_load((template.template_dir / "template.yaml").read_text())
    dashboard = yaml.safe_load((template.template_dir / "dashboards/composed.yaml").read_text())
    return project, dashboard


@pytest.fixture(scope="module")
def conformance(tmp_path_factory) -> ComposedTemplate:
    result = compose_template(CONFORMANCE, out_dir=tmp_path_factory.mktemp("conformance"))
    assert isinstance(result, ComposedTemplate)
    return result


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pattern",
    [
        "**/multiqc/multiqc_data/multiqc.parquet",
        "**/*.tsv",
        "variants/*/variants_long_table.csv",
        "a/[bc]?.txt",
        "**/x/**/y.csv",
    ],
)
def test_glob_regex_matches_like_pathlib(tmp_path, pattern):
    for rel in [
        "multiqc/multiqc_data/multiqc.parquet",
        "deep/multiqc/multiqc_data/multiqc.parquet",
        "a.tsv",
        "d/e/f.tsv",
        "variants/ivar/variants_long_table.csv",
        "variants/ivar/deeper/variants_long_table.csv",
        "a/b1.txt",
        "a/d1.txt",
        "x/y.csv",
        "q/x/r/s/y.csv",
    ]:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x")
    import re

    regex = re.compile(glob_regex(pattern))
    expected = {p.relative_to(tmp_path).as_posix() for p in tmp_path.glob(pattern) if p.is_file()}
    assert {f for f in walk(tmp_path) if regex.match(f)} == expected


@pytest.mark.parametrize("run", [CONFORMANCE, VIRALRECON, AMPLISEQ_214, AMPLISEQ_216])
def test_one_walk_finds_what_match_run_dir_finds(run):
    def key(matches):
        return {(m.tool_id, m.output_id, m.path) for m in matches}

    assert key(match_files(walk(run))) == key(match_run_dir(run))


# ---------------------------------------------------------------------------
# The composed template
# ---------------------------------------------------------------------------


def test_tabs_follow_the_pipeline_stages(conformance):
    assert conformance.tabs == [
        "Overview",
        # Data & QC first: the MultiQC report, then the quality-control stage.
        "MultiQC",
        "Quality control",
        "Alignment & coverage",
        # No Quantification: the merged gene counts have no figure in the catalog,
        # and a tab of one count over a table answers nothing.
        "Taxonomy & diversity",
        # TEAL and CHORD (stage "other") come last.
        "Other results",
    ]
    assert any(
        s.what == "Quantification" and "without a figure" in s.why
        for s in conformance.composition.skipped
    )
    project, _ = _load(conformance)
    tags = {c["data_collection_tag"] for c in project["workflows"][0]["data_collections"]}
    assert "salmon_merged_gene_counts" in tags  # still ingested, its table one query away


def test_a_recipe_that_fails_on_the_run_is_left_out_of_the_composition(tmp_path, monkeypatch):
    """A MultiQC report without miRTrace's plot: the miRTrace recipes raise on it,
    and ingestion would skip them. Composed anyway, their tab was written, then
    dropped at import with the Overview still pointing at it."""
    import depictio.recipes as recipes

    real = recipes.execute_recipe
    failing: list[str] = []

    def execute(recipe, *args, **kwargs):
        if not failing:
            failing.append(recipe)
        if recipe == failing[0]:
            raise ValueError("no such plot in the report")
        return real(recipe, *args, **kwargs)

    monkeypatch.setattr(recipes, "execute_recipe", execute)
    result = compose_template(CONFORMANCE, out_dir=tmp_path)
    assert isinstance(result, ComposedTemplate)
    gone = [s for s in result.composition.skipped if s.why.startswith("no rows in this run")]
    assert gone and "no such plot in the report" in gone[0].why
    assert gone[0].what not in {c.tag for c in result.composition.collections}
    project, _ = _load(result)
    tags = {c["data_collection_tag"] for c in project["workflows"][0]["data_collections"]}
    assert gone[0].what not in tags
    dashboards = (tmp_path / "dashboards" / "composed.yaml").read_text()
    assert f"data_collection_tag: {gone[0].what}\n" not in dashboards


def test_every_collection_is_optional_and_scans_what_was_found(conformance):
    project, _ = _load(conformance)
    collections = {c["data_collection_tag"]: c for c in project["workflows"][0]["data_collections"]}
    assert set(collections) >= {
        "multiqc_data",
        "salmon_merged_gene_counts",
        "mosdepth_amplicon_coverage",
        "general_stats",
    }
    assert all(c["optional"] for c in collections.values())
    salmon = collections["salmon_merged_gene_counts"]["config"]["scan"]
    assert salmon == {
        "mode": "single",
        "scan_parameters": {"filename": "{DATA_ROOT}/salmon/salmon.merged.gene_counts.tsv"},
    }


def test_the_composed_dashboard_imports(conformance):
    """What the importer checks, offline: every document, section and tile model."""
    from depictio.models.components.advanced_viz.component import AdvancedVizLiteComponent
    from depictio.models.components.lite import TextLiteComponent
    from depictio.models.models.dashboards import DashboardDataLite

    _, dashboard = _load(conformance)
    documents = [dashboard["main_dashboard"], *dashboard["tabs"]]
    for document in documents:
        DashboardDataLite.model_validate(document)
        grid = {s["name"] for s in document.get("grid_sections", [])}
        filters = {s["name"] for s in document.get("filter_sections", [])}
        linked = {
            c["config"].get("linked_component")
            for c in document["components"]
            if c.get("viz_kind") == "record_card"
        }
        for component in document["components"]:
            kind = component["component_type"]
            if kind == "text" and "section" not in component:
                continue  # the hero of the Overview, the intro of a tab
            # A filter bar of the Overview sits in its grid section.
            assert component["section"] in (filters | grid if kind == "interactive" else grid)
            if kind == "advanced_viz":
                AdvancedVizLiteComponent.model_validate(component)
            if kind == "text":
                TextLiteComponent.model_validate(component)
            if kind == "table":
                # Full width, or w5 beside the record card of its picked row.
                assert component["layout"]["w"] == (5 if component["tag"] in linked else 8)
            assert set(component["layout"]) == {"x", "y", "w", "h"}


def test_card_rows_are_always_full(conformance):
    _, dashboard = _load(conformance)
    for document in [dashboard["main_dashboard"], *dashboard["tabs"]]:
        rows: dict[tuple, int] = {}
        for c in document["components"]:
            if c["component_type"] == "card":
                key = (c["section"], c["layout"]["y"])
                rows[key] = rows.get(key, 0) + c["layout"]["w"]
        assert all(width == 8 for width in rows.values()), rows


@pytest.mark.parametrize("n", range(1, 10))
def test_card_row_widths_fill_every_row(n):
    widths = card_row_widths(n)
    assert len(widths) == n
    assert sum(widths) % 8 == 0


def test_the_multiqc_tab_holds_every_plot_of_the_report(conformance):
    _, dashboard = _load(conformance)
    tab = next(t for t in dashboard["tabs"] if t["title"] == "MultiQC")
    panels = [c for c in tab["components"] if c["component_type"] == "multiqc"]
    pairs = {(c["selected_module"], c["selected_plot"]) for c in panels}
    report = CONFORMANCE / "multiqc" / "multiqc_data" / "multiqc.parquet"
    assert pairs == {(p.module, p.plot) for p in parquet_plots(report)}


def test_the_overview_carries_general_statistics(conformance):
    _, dashboard = _load(conformance)
    overview = dashboard["main_dashboard"]
    kinds = {(c["component_type"], c.get("selected_module")) for c in overview["components"]}
    assert ("multiqc", "general_stats") in kinds
    assert conformance.general_stats
    assert (conformance.template_dir / "general_stats.tsv").read_text().startswith("sample\t")
    # Every tab can be filtered by sample: a persistent filter on the report's samples.
    persistent = [s for s in overview["filter_sections"] if s.get("persistent")]
    assert persistent and persistent[0]["name"] == "Sample filters"


def test_composing_twice_writes_the_same_dashboard(tmp_path):
    first = compose_template(CONFORMANCE, out_dir=tmp_path / "a")
    second = compose_template(CONFORMANCE, out_dir=tmp_path / "b")
    assert isinstance(first, ComposedTemplate) and isinstance(second, ComposedTemplate)
    assert (first.template_dir / "dashboards/composed.yaml").read_text() == (
        second.template_dir / "dashboards/composed.yaml"
    ).read_text()


def test_a_recipe_reading_its_own_output_name_gets_a_raw_provider(tmp_path):
    """mosdepth's recipes read a collection named like their own output."""
    composition = compose_run(VIRALRECON)
    by_tag = {c.tag: c for c in composition.collections}
    assert by_tag["mosdepth_genome_coverage"].kind == "provider"
    view = by_tag["mosdepth_genome_coverage_view"]
    assert view.kind == "recipe" and view.needs == ["mosdepth_genome_coverage"]
    tags = [c.tag for c in composition.collections]
    assert tags.index("mosdepth_genome_coverage") < tags.index("mosdepth_genome_coverage_view")


def test_nothing_recognised_writes_nothing(tmp_path):
    (tmp_path / "notes.md").write_text("hello")
    result = compose_template(tmp_path, out_dir=tmp_path / "out")
    assert isinstance(result, Composition)
    assert not (tmp_path / "out").exists()


# ---------------------------------------------------------------------------
# Recipes pointed at the files present
# ---------------------------------------------------------------------------

ALPHA = "qiime2/alpha_diversity_multi_canonical.py"
ALPHA_FILES = [
    f"qiime2/diversity/alpha_diversity/{m}_vector/metadata.tsv"
    for m in ("shannon", "observed_features", "faith_pd", "evenness")
]


def test_a_recipe_whose_files_sit_where_it_expects_needs_no_override():
    overrides, used, needs, _ = _resolve_recipe_sources(
        ALPHA, [], ALPHA_FILES[:1], set(ALPHA_FILES)
    )
    assert overrides == {} and used == set(ALPHA_FILES) and needs == []


def test_sibling_sources_are_rerooted_under_the_matched_file():
    moved = {f"results/{f}" for f in ALPHA_FILES}
    overrides, used, _, _ = _resolve_recipe_sources(ALPHA, [], sorted(moved)[:1], moved)
    assert {o["path"] for o in overrides.values()} == moved
    assert used == moved


def test_a_missing_required_source_is_reported():
    present = set(ALPHA_FILES[:3])
    with pytest.raises(ValueError, match="evenness"):
        _resolve_recipe_sources(ALPHA, [], sorted(present)[:1], present)


def test_a_single_source_follows_its_file_wherever_it_is():
    found = {"star_salmon/salmon.merged.gene_tpm.tsv"}
    overrides, _, _, _ = _resolve_recipe_sources("salmon/sample_pca.py", [], sorted(found), found)
    assert overrides == {"matrix": {"path": "star_salmon/salmon.merged.gene_tpm.tsv"}}


# ---------------------------------------------------------------------------
# Files nothing recognises
# ---------------------------------------------------------------------------


@pytest.fixture
def run_with_unknown(tmp_path) -> Path:
    run = tmp_path / "run"
    shutil.copytree(CONFORMANCE, run)
    (run / "stats").mkdir()
    (run / "stats" / "per_sample.tsv").write_text(
        "sample\treads\tgc\tcondition\n"
        + "".join(f"S{i}\t{1000 + i * 37}\t{40 + i % 7}\t{'ab'[i % 2]}\n" for i in range(12))
    )
    return run


def test_an_unrecognised_table_is_proposed_not_added(run_with_unknown, tmp_path):
    result = compose_template(run_with_unknown, out_dir=tmp_path / "out")
    assert isinstance(result, ComposedTemplate)
    proposal = next(
        p for p in result.composition.unrecognised if p["path"] == "stats/per_sample.tsv"
    )
    assert proposal["sample_column"] == "sample"
    assert proposal["proposal"] == [
        "card: mean of reads",
        "card: mean of gc",
        "filter: condition",  # the sample has the dashboard's own filter
        "figure: scatter of gc against reads",
        "table",
    ]
    project, dashboard = _load(result)
    assert "Other data" not in [t["title"] for t in dashboard["tabs"]]
    listed = project["template"]["unrecognised_files"]
    assert [f["path"] for f in listed] == ["stats/per_sample.tsv"]


def test_include_unknown_adds_an_other_data_tab(run_with_unknown, tmp_path):
    result = compose_template(run_with_unknown, out_dir=tmp_path / "out", include=["stats/*.tsv"])
    assert isinstance(result, ComposedTemplate)
    project, dashboard = _load(result)
    tab = next(t for t in dashboard["tabs"] if t["title"] == "Other data")
    kinds = sorted(c["component_type"] for c in tab["components"])
    # Three cards make a strip of two: never 3 cards on a 4-slot row.
    assert kinds == ["card", "card", "figure", "interactive", "table", "text"]
    layouts = [c["secondary_layout"] for c in tab["components"] if c["component_type"] == "card"]
    assert layouts == ["box_plot", "histogram"]  # each card its own summary
    # A section per tool directory, the file's kind on its tiles, not its path.
    # After the KPI strip.
    assert [s["name"] for s in tab["grid_sections"]] == ["Other data at a glance", "Stats"]
    assert tab["grid_sections"][1]["description"] == "1 file, in stats/"
    assert [s["name"] for s in tab["filter_sections"]] == ["Stats"]
    table = next(c for c in tab["components"] if c["component_type"] == "table")
    assert table["title"] == "Per sample"
    figure = next(c for c in tab["components"] if c["component_type"] == "figure")
    assert figure["dict_kwargs"] == {"x": "reads", "y": "gc", "color": "condition"}
    assert project["template"]["unrecognised_files"] == []
    tags = [c["data_collection_tag"] for c in project["workflows"][0]["data_collections"]]
    assert "stats_per_sample" in tags

    # One Samples filter, on the run's samples, linked to every collection naming them.
    main = dashboard["main_dashboard"]
    sample_filter = next(c for c in main["components"] if c.get("section") == "Sample filters")
    assert sample_filter["data_collection_tag"] == "samples"
    links = {link["target_dc_tag"]: link for link in project["links"]}
    assert links["stats_per_sample"]["link_config"] == {
        "resolver": "direct",
        "target_field": "sample",
    }
    assert links["multiqc_data"]["target_type"] == "multiqc"
    assert all(link["source_dc_tag"] == "samples" for link in project["links"])
    hub = (result.template_dir / "samples.tsv").read_text().split()
    assert hub[0] == "sample" and {"S0", "S11"} <= set(hub)


def test_template_compose_command_writes_and_reports(run_with_unknown, tmp_path):
    from depictio.cli.cli.commands.template import app

    out = tmp_path / "ejected"
    result = CliRunner().invoke(app, ["compose", str(run_with_unknown), "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert (out / "template.yaml").is_file()
    text = " ".join(result.output.split())
    assert "Not recognised" in text and "stats/per_sample.tsv" in text
    assert f"--template {out}" in text and "depictio ingest " in text


def test_template_compose_command_on_nothing(tmp_path):
    from depictio.cli.cli.commands.template import app

    result = CliRunner().invoke(app, ["compose", str(tmp_path)])
    assert result.exit_code == 1


def test_multiqc_tabs_are_named_by_what_tells_their_reports_apart():
    """nf-core/sarek writes one report per test profile: the tab says which."""
    paths = [
        "test_aws/multiqc/multiqc_data/multiqc.parquet",
        "test_full_aws/multiqc/multiqc_data/multiqc.parquet",
    ]
    assert distinct_labels(paths) == ["test_aws", "test_full_aws"]
    assert distinct_labels(
        [
            "multiqc/star_salmon/multiqc_report_data/multiqc.parquet",
            "multiqc/star_rsem/multiqc_report_data/multiqc.parquet",
        ]
    ) == ["star_salmon", "star_rsem"]
    nested = distinct_labels(["a/multiqc.parquet", "a/b/multiqc.parquet"])
    assert len(set(nested)) == 2 and all(nested)


def test_a_headerless_report_is_read_without_a_header(tmp_path):
    """A Kraken-style report has no header row: its first line is data, not names."""
    (tmp_path / "sample.kraken2.report.txt").write_text(
        "100.00\t438151\t0\tR\t1\troot\n"
        "99.50\t435960\t12\tD\t2\tBacteria\n"
        "40.10\t175699\t3\tS\t562\tEscherichia coli\n"
    )
    assert looks_headerless(["100.00", "438151", "0", "R", "1", "root"])
    assert not looks_headerless(["sample", "reads", "percent"])

    proposal = propose_unrecognised(tmp_path, "sample.kraken2.report.txt")
    assert proposal is not None
    assert proposal["_headerless"] is True
    assert proposal["proposal"][0] == "no header row: columns numbered"
    assert all(c.startswith("column_") for c in proposal["columns"])
    assert not any("100.00" in item for item in proposal["proposal"])


def test_identifier_columns_are_not_averaged(tmp_path):
    (tmp_path / "abundance.tsv").write_text(
        "name\ttaxonomy_id\ttaxID\treads\tfraction\n"
        "E. coli\t562\t562\t1200\t0.4\n"
        "B. subtilis\t1423\t1423\t900\t0.3\n"
        "S. aureus\t1280\t1280\t600\t0.2\n"
    )
    proposal = propose_unrecognised(tmp_path, "abundance.tsv")
    assert proposal is not None
    assert proposal["_numeric"] == ["reads", "fraction"]


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("amp/**", "amp/macrel/s1.macrel/s1.prediction.tsv", True),
        ("amp*/**", "amp/macrel/s1.tsv", True),
        ("amp/**", "arg/rgi/s1.tsv", False),
        ("*.prediction.tsv", "amp/macrel/s1.prediction.tsv", True),
        ("*penguins*", "extra_penguins.csv", True),
        ("amp/*.tsv", "amp/macrel/s1.tsv", False),
    ],
)
def test_include_globs_read_as_a_person_means_them(pattern, path, matches):
    import re

    assert bool(re.match(include_regex(pattern), path)) is matches


def test_a_named_file_is_included_past_the_listing_cap(tmp_path, monkeypatch):
    import depictio.cli.cli.utils.compose as compose

    monkeypatch.setattr(compose, "MAX_UNRECOGNISED", 2)
    for i in range(4):  # four shapes: four lines, not one group
        (tmp_path / f"t{i}.tsv").write_text(f"sample\treads_{i}\nA\t1\nB\t2\n")
    composition = compose_run(tmp_path, include=["t3.tsv"])
    included = [p["path"] for p in composition.unrecognised if p.get("_include")]
    assert included == ["t3.tsv"]


# ---------------------------------------------------------------------------
# Files of one shape, one per sample
# ---------------------------------------------------------------------------


def _write(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text)


def _groups(root: Path):
    from depictio.cli.cli.utils.compose import file_shape, group_files

    files = walk(root)
    shapes = {p: shape for p in files if (shape := file_shape(root, p)) is not None}
    return group_files(shapes, files)


def test_a_directory_per_sample_is_one_group(tmp_path):
    for sample in ("ERZ01", "ERZ02", "ERZ03"):
        _write(
            tmp_path,
            f"arg/abricate/{sample}/{sample}.txt",
            "GENE\tCOVERAGE\nblaA\t99.1\nmecA\t87\n",
        )
        _write(tmp_path, f"qc/{sample}_fastqc.html", "<html/>")  # the sample, elsewhere
    (group,) = _groups(tmp_path)
    assert group.wildcard == "sample"
    assert group.values == ["ERZ01", "ERZ02", "ERZ03"]
    assert group.glob == "arg/abricate/*/*.txt"
    assert group.label == "abricate"


def test_two_kinds_of_file_in_one_directory_are_two_groups(tmp_path):
    for sample in ("MOCK_001", "MOCK_002"):
        _write(
            tmp_path,
            f"bracken/db/{sample}_run_db.bracken.tsv",
            "name\treads\nE. coli\t10\nB. sub\t5\n",
        )
        _write(tmp_path, f"bracken/db/{sample}_run_db.report.txt", "100.00\t15\t0\tR\t1\troot\n")
    groups = _groups(tmp_path)
    assert [(g.label, g.values) for g in groups] == [
        ("db · bracken", ["MOCK_001", "MOCK_002"]),
        ("db · report", ["MOCK_001", "MOCK_002"]),
    ]


def test_files_differing_in_two_ways_are_grouped_by_directory(tmp_path):
    for tool in ("toolA", "toolB"):
        for sample in ("s1", "s2"):
            _write(tmp_path, f"{tool}/{sample}.tsv", "x\ty\n1\t2\n")
    groups = _groups(tmp_path)
    assert [(g.label, g.glob, g.values) for g in groups] == [
        ("toolA", "toolA/*.tsv", ["s1", "s2"]),
        ("toolB", "toolB/*.tsv", ["s1", "s2"]),
    ]


def test_a_file_that_names_its_samples_gets_a_file_column_instead(tmp_path):
    for run in ("run1", "run2"):
        _write(tmp_path, f"{run}.counts.tsv", "sample\treads\nA\t1\nB\t2\n")
        _write(tmp_path, f"logs/{run}.log.tsv", "x\ty\n1\t2\n")
    group = next(g for g in _groups(tmp_path) if g.glob.endswith("counts.tsv"))
    assert group.wildcard == "file"


def test_variants_of_one_output_are_files_not_samples(tmp_path):
    """Matrices that differ by what they hold (counts, TPM) are not samples."""
    for kind in ("gene_counts", "gene_tpm", "gene_lengths"):
        _write(tmp_path, f"salmon/salmon.merged.{kind}.tsv", "gene_id\tA\tB\ng1\t1\t2\n")
        _write(tmp_path, f"star_salmon/salmon.merged.{kind}.tsv", "gene_id\tA\tB\ng1\t1\t2\n")
    groups = _groups(tmp_path)
    assert {g.wildcard for g in groups} == {"file"}
    assert [g.glob for g in groups] == [
        "salmon/salmon.merged.gene_*.tsv",
        "star_salmon/salmon.merged.gene_*.tsv",
    ]


def test_files_with_different_columns_are_not_grouped(tmp_path):
    _write(tmp_path, "out/a.tsv", "x\ty\n1\t2\n")
    _write(tmp_path, "out/b.tsv", "x\tz\n1\t2\n")
    assert [len(g.files) for g in _groups(tmp_path)] == [1, 1]


def test_a_group_is_one_collection_with_the_sample_read_off_its_paths(tmp_path):
    import re

    from depictio.cli.cli.utils.scan_utils import construct_full_regex, regex_match, wildcard_values
    from depictio.models.models.data_collections import Regex

    for sample in ("ERZ01", "ERZ02"):
        _write(
            tmp_path,
            f"arg/abricate/{sample}/{sample}.txt",
            "GENE\tCOVERAGE\nblaA\t99.1\nmecA\t87\n",
        )
        _write(tmp_path, f"qc/{sample}_fastqc.html", "<html/>")  # the sample, elsewhere
    _write(tmp_path, "arg/abricate/ERZ01/notes.txt", "GENE\tCOVERAGE\nx\t1\n")  # not of the group
    composition = compose_run(tmp_path, include=["arg/abricate/**"])
    unknown = [c for c in composition.collections if c.kind == "unknown"]
    group = next(c for c in unknown if len(c.files) == 2)
    regex = group.config["scan"]["scan_parameters"]["regex_config"]
    assert group.config["metatype"] == "Aggregate"
    assert regex["wildcards"][0]["name"] == "sample"
    full = construct_full_regex(Regex.model_validate(regex))
    for path in group.files:
        assert regex_match(path, full)[0]
    assert not regex_match("arg/abricate/ERZ01/notes.txt", full)[0]
    assert wildcard_values(
        regex["pattern"], regex["wildcards"], f"{tmp_path}/{group.files[1]}"
    ) == {"sample": "ERZ02"}
    assert group.columns["sample"]
    assert re.search("sample", " ".join(composition.unrecognised[0]["proposal"]))


def test_aggregation_stamps_each_file_with_its_wildcard_values(tmp_path):
    import polars as pl

    from depictio.cli.cli.utils.deltatables import add_wildcard_columns

    class FileInfo:
        def __init__(self, location: str):
            self.file_location = location

    files = [FileInfo(f"{tmp_path}/abricate/{s}/{s}.txt") for s in ("ERZ01", "ERZ02")]
    frames = [pl.LazyFrame({"GENE": ["blaA"]}), pl.LazyFrame({"GENE": ["mecA"]})]
    scan = {
        "mode": "recursive",
        "scan_parameters": {
            "regex_config": {
                "pattern": r"^abricate/{sample}/{sample}\.txt$",
                "wildcards": [{"name": "sample", "wildcard_regex": "ERZ01|ERZ02"}],
            }
        },
    }
    tagged = pl.concat(add_wildcard_columns(frames, files, scan)).collect()
    assert tagged["sample"].to_list() == ["ERZ01", "ERZ02"]
    plain = add_wildcard_columns(frames, files, {"mode": "recursive", "scan_parameters": {}})
    assert plain is frames


def test_a_grid_section_and_a_filter_section_may_share_a_name():
    from depictio.cli.cli.utils.compose_layout import layout_dashboard

    dashboard = {
        "filter_sections": [{"name": "abricate"}],
        "grid_sections": [{"name": "abricate"}],
        "components": [
            {"component_type": "interactive", "section": "abricate"},
            {"component_type": "card", "section": "abricate"},
            {"component_type": "table", "section": "abricate"},
        ],
    }
    layout_dashboard(dashboard)
    widths = {c["component_type"]: c["layout"]["w"] for c in dashboard["components"]}
    assert widths["interactive"] == 1
    assert widths["table"] == 8


def test_a_sample_extending_another_is_the_same_sample():
    from depictio.cli.cli.utils.compose import canonical_samples

    canon = canonical_samples(
        [
            "MOCK_001",
            "MOCK_001_Illumina_Hiseq_3000_1",
            "MOCK_001_Illumina_Hiseq_3000_bracken-db.bracken",
            "S1",
            "S10",
        ]
    )
    assert canon["MOCK_001_Illumina_Hiseq_3000_1"] == "MOCK_001"
    assert canon["MOCK_001_Illumina_Hiseq_3000_bracken-db.bracken"] == "MOCK_001"
    assert canon["S10"] == "S10"


def test_a_group_goes_to_its_tools_section_and_stage(tmp_path):
    """A directory the catalog names gives the section its tool's name and its stage's tab."""
    from depictio.cli.cli.utils.compose import name_kinds, place_groups

    for sample in ("MOCK_001", "MOCK_002"):
        _write(
            tmp_path,
            f"bracken/bracken-db/{sample}_run_bracken-db.bracken.tsv",
            "name\treads\nE\t1\nB\t2\n",
        )
        _write(
            tmp_path,
            f"bracken/bracken-db/{sample}_run_bracken-db.bracken.kraken2.report_bracken.txt",
            "100.00\t15\t0\tR\t1\troot\n",
        )
        _write(tmp_path, f"mystery/{sample}.mystery.tsv", "x\ty\n1\t2\n")
    groups = _groups(tmp_path)
    place_groups(groups, {"bracken": ("Bracken", "taxonomy")})
    name_kinds(groups)
    assert [(g.home.name, g.home.stage, g.kind) for g in groups] == [
        ("Bracken", "taxonomy", "Kraken2 report"),
        ("Bracken", "taxonomy", ""),
        ("Mystery", "other", ""),
    ]
    assert [g.label for g in groups] == ["Bracken · Kraken2 report", "Bracken", "Mystery"]


def test_a_top_directory_holding_tool_directories_is_looked_through(tmp_path):
    from depictio.cli.cli.utils.compose import name_kinds, place_groups

    for sample in ("ERZ01", "ERZ02"):
        _write(tmp_path, f"arg/abricate/{sample}/{sample}.txt", "GENE\tCOV\nblaA\t9\n")
        _write(tmp_path, f"arg/argnorm/abricate/{sample}.normalized.tsv", "GENE\tCLASS\nblaA\tx\n")
        _write(tmp_path, f"amp/macrel/{sample}.prediction.tsv", "seq\tprob\na\t0.1\n")
    groups = _groups(tmp_path)
    place_groups(groups, {})
    name_kinds(groups)
    assert sorted((g.home.name, g.kind) for g in groups) == [
        ("Abricate", ""),
        ("Argnorm", "Abricate · normalized"),
        ("Macrel", "Prediction"),  # amp/ holds macrel/ only: looked through too
    ]


def test_a_table_written_twice_is_kept_once(tmp_path):
    from depictio.cli.cli.utils.compose import drop_format_twins

    _write(tmp_path, "nonpareil/all_samples.csv", "sample,kappa\nA,0.5\nB,0.6\n")
    _write(tmp_path, "nonpareil/all_samples.tsv", "sample\tkappa\nA\t0.5\nB\t0.6\n")
    groups = _groups(tmp_path)
    dropped = drop_format_twins(groups)
    assert [g.glob for g in groups] == ["nonpareil/all_samples.tsv"]
    assert [(d.glob, k.glob) for d, k in dropped] == [
        ("nonpareil/all_samples.csv", "nonpareil/all_samples.tsv")
    ]


def test_files_whose_first_row_is_data_are_one_headerless_group(tmp_path):
    for sample, first in (("S1", "r1\tg7"), ("S2", "r9\tg2")):
        _write(tmp_path, f"maps/{sample}.bowtie2out.txt", f"{first}\nr2\tg3\nr3\tg4\n")
    # A header naming the sample: a header all the same, so these stay apart.
    _write(tmp_path, "counts/S1.counts.tsv", "gene_id\tS1\ng1\t5\n")
    _write(tmp_path, "counts/S2.counts.tsv", "gene_id\tS2\ng1\t7\n")
    groups = _groups(tmp_path)
    maps = next(g for g in groups if g.glob.startswith("maps/"))
    assert maps.headerless and maps.values == ["S1", "S2"]
    assert [len(g.files) for g in groups if g.glob.startswith("counts/")] == [1, 1]


# ---------------------------------------------------------------------------
# Icons and colours
# ---------------------------------------------------------------------------


def test_a_cards_icon_comes_from_its_columns_words():
    from depictio.cli.cli.utils.compose_style import icon_for

    assert icon_for("reads_mapped") == "mdi:counter"
    assert icon_for("mean_read_length") == "mdi:ruler"
    assert icon_for("GC content (%)") == "mdi:dna"
    assert icon_for("percent_duplicates") == "mdi:percent"
    assert icon_for("shannon_entropy") == "mdi:chart-bell-curve"
    assert icon_for("taxonomy_id") == "mdi:bacteria"
    assert icon_for("sample_id") == "mdi:flask"
    assert icon_for("x7", "median", layout="box_plot") == "mdi:chart-box-outline"
    assert icon_for("readsMapped") == "mdi:counter"
    assert icon_for("kappa", "nunique") == "mdi:shape-outline"


def test_every_icon_the_composer_uses_is_in_the_viewers_icon_subset():
    """The production bundle only carries icons named in viewer sources and shipped
    dashboards: one that is not would render as an empty box."""
    import re

    from depictio.cli.cli.utils import compose_style
    from depictio.cli.cli.utils.compose import STAGE_STYLE
    from depictio.models.dashboard_rules import skeleton

    used = set(re.findall(r"mdi:[a-z0-9-]+", (Path(compose_style.__file__)).read_text()))
    used |= set(re.findall(r"mdi:[a-z0-9-]+", (Path(skeleton.__file__)).read_text()))
    used |= {icon for icon, _ in STAGE_STYLE.values()}
    used |= {"mdi:filter-variant", "mdi:table", "mdi:information-outline", "mdi:counter"}
    known: set[str] = set()
    for root, suffixes in (
        (REPO / "depictio" / "viewer" / "src", (".ts", ".tsx")),
        (REPO / "packages", (".ts", ".tsx")),
        (PROJECTS, (".yaml", ".yml", ".json")),
    ):
        for path in root.rglob("*"):
            if path.suffix in suffixes and "node_modules" not in path.parts:
                known |= set(re.findall(r"mdi:[a-z0-9-]+", path.read_text(errors="ignore")))
    assert used <= known, sorted(used - known)


def test_sections_take_the_tabs_hue_and_tables_stay_gray():
    from depictio.cli.cli.utils.compose_style import style_document

    tab = {
        "title": "Taxonomy",
        "grid_sections": [
            {"name": "Bracken", "icon": "mdi:chart-bar", "color": "x"},
            {"name": "Kraken 2", "icon": "mdi:chart-bar", "color": "x"},
            {"name": "Tables", "icon": "mdi:table", "color": "x"},
        ],
        "components": [],
    }
    style_document(tab, "green")
    assert [s["color"] for s in tab["grid_sections"]] == ["green", "green", "gray"]


def test_a_strip_of_cards_takes_distinct_colours_led_by_the_tab_hue():
    from depictio.cli.cli.utils.compose_style import style_cards

    def cards(n: int) -> list[dict]:
        return [
            {"component_type": "card", "column_name": f"c{i}", "aggregation": "median"}
            for i in range(n)
        ]

    four, two = cards(4), cards(2)
    style_cards(four, "orange")
    style_cards(two, "teal")
    assert [c["display"]["icon_color"] for c in four] == ["orange", "teal", "grape", "indigo"]
    assert [c["display"]["icon_color"] for c in two] == ["teal", "grape"]
    assert all(c["display"]["caption"] for c in four)


def test_a_composed_dashboard_is_styled(run_with_unknown, tmp_path):
    """After RULES: sections wear the tab hue, a strip's cards distinct colours, the sample
    filter is teal, and no colour is hex."""
    from depictio.cli.cli.utils.compose_style import SAMPLE_COLOR

    result = compose_template(run_with_unknown, out_dir=tmp_path / "out", include=["stats/*.tsv"])
    assert isinstance(result, ComposedTemplate)
    _, dashboard = _load(result)
    main = dashboard["main_dashboard"]
    cards = [c for c in main["components"] if c["component_type"] == "card"]
    assert (
        cards[0]["title"] == "Samples" and cards[0]["display"]["icon_name"] == "mdi:flask-outline"
    )
    hues = [t["tab_icon_color"] for t in dashboard["tabs"]]
    assert len(hues) == len(set(hues)) and "gray" not in hues
    for tab in dashboard["tabs"]:
        for section in tab["grid_sections"]:
            if section["icon"] != "mdi:table":
                assert section["color"] == tab["tab_icon_color"], (tab["title"], section["name"])
    for document in (main, *dashboard["tabs"]):
        by_section: dict[str, list[str]] = {}
        for card in (c for c in document["components"] if c["component_type"] == "card"):
            display = card["display"]
            assert display["icon_name"] and not display["icon_color"].startswith("#")
            assert "title_color" not in card
            by_section.setdefault(card["section"], []).append(display["icon_color"])
        for section, colors in by_section.items():
            assert len(colors) == len(set(colors)), (document["title"], section, colors)
    tab = next(t for t in dashboard["tabs"] if t["title"] == "Other data")
    table = next(c for c in tab["components"] if c["component_type"] == "table")
    assert "depictio_run_id" not in table["columns"] and "reads" in table["columns"]
    sample_filters = [
        c
        for c in main["components"]
        if c["component_type"] == "interactive" and c["section"] == "Sample filters"
    ]
    assert sample_filters[0]["display"] == {
        "icon_name": "mdi:flask-outline",
        "custom_color": SAMPLE_COLOR,
    }
    # Sections take an icon from what they hold, not one icon for all.
    icons = {s["icon"] for t in dashboard["tabs"] for s in t.get("grid_sections", [])}
    assert len(icons) > 2


def test_titles_quiet_shouted_column_names_but_keep_acronyms():
    from depictio.cli.cli.utils.compose import card_title, pretty

    assert pretty("COVERAGE_MAP") == "Coverage map"
    assert pretty("STRAND") == "Strand"
    assert pretty("GC") == "GC" and pretty("adjusted_ani") == "Adjusted ani"
    assert pretty("GC_CONTENT") == "GC content" and pretty("%IDENTITY") == "%identity"
    assert card_title("LR", "average") == "Mean LR"


def test_a_section_shows_one_row_of_cards_the_samples_once():
    from depictio.cli.cli.utils.compose import _glance_row

    def cards(group: str, n: int) -> list[dict]:
        samples = {"component_type": "card", "column_name": "sample", "secondary_layout": "top_n"}
        rest = [{"component_type": "card", "column_name": f"{group}{i}"} for i in range(n)]
        return [samples, *rest, {"component_type": "table"}]

    row = _glance_row([cards("a", 3), cards("b", 3)])
    assert len(row) == 4
    assert [c["column_name"] for c in row] == ["sample", "b0", "a0", "b1"]


def test_a_broad_recipe_glob_only_takes_the_files_with_its_input_columns(tmp_path):
    """A recipe whose find reaches any top-level table (`*.tsv`) leaves another
    tool's table alone: it lacks the columns the recipe declares it reads."""
    (tmp_path / "stats.tsv").write_text("sample\treads\nA\t10\nB\t20\n")
    composition = compose_run(tmp_path)
    assert not composition.collections
    assert [p["path"] for p in composition.unrecognised] == ["stats.tsv"]


RSEQC_REPORT = """Total Reads                   16914
Total Tags                    17450
Total Assigned Tags           14574
=====================================================================
Group               Total_bases         Tag_count           Tags/Kb
CDS_Exons           146030              14565               99.74
5'UTR_Exons         0                   0                   0.00
3'UTR_Exons         0                   0                   0.00
Introns             530                 9                   16.95
TSS_up_1kb          43552               0                   0.00
TSS_up_5kb          76907               0                   0.00
TSS_up_10kb         89031               0                   0.00
TES_down_1kb        40737               0                   0.00
TES_down_5kb        81271               0                   0.00
TES_down_10kb       97060               0                   0.00
=====================================================================
"""


def test_a_recipe_parsing_text_reports_gets_them_one_line_per_row(tmp_path):
    """RSeQC's read_distribution recipe reads its reports as `line`s with the
    file in `source_path` (Picard's as `raw`): the raw collection composed for it
    reads them so, and the recipe runs on what that reading gives."""
    import polars as pl

    from depictio.recipes import load_recipe, validate_sources

    reports = tmp_path / "rseqc" / "read_distribution"
    reports.mkdir(parents=True)
    for sample in ("S1", "S2"):
        (reports / f"{sample}.read_distribution.txt").write_text(RSEQC_REPORT)

    composition = compose_run(tmp_path)
    by_tag = {c.tag: c for c in composition.collections}
    raw = by_tag["rseqc_read_distribution_raw"]
    kwargs = raw.config["dc_specific_properties"]["polars_kwargs"]
    assert kwargs["new_columns"] == ["line"] and kwargs["include_file_paths"] == "source_path"
    assert "rseqc_read_distribution" in by_tag

    # Ingestion scans lazily, as here: `include_file_paths` is a scan option.
    frame = pl.concat(pl.scan_csv(tmp_path / f, **kwargs).collect() for f in raw.files)
    module = load_recipe("rseqc/read_distribution.py")
    validate_sources(module, {"report": frame}, "rseqc/read_distribution.py")
    result = module.transform({"report": frame})
    assert set(result["sample_id"].to_list()) == {"S1", "S2"}


def test_the_composer_reads_text_reports_as_ingestion_does(tmp_path):
    """The raw scan of text reports reads here too: read as tables, they gave no
    rows, so their recipes (bcftools, snpEff, VCF, Picard) looked empty to the
    figure designer and to every local check."""
    from depictio.cli.cli.utils.compose import _collection_frame

    reports = tmp_path / "rseqc" / "read_distribution"
    reports.mkdir(parents=True)
    for sample in ("S1", "S2"):
        (reports / f"{sample}.read_distribution.txt").write_text(RSEQC_REPORT)
    by_tag = {c.tag: c for c in compose_run(tmp_path).collections}

    raw = _collection_frame(by_tag["rseqc_read_distribution_raw"], tmp_path)
    assert raw is not None and raw.height == 2 * len(RSEQC_REPORT.splitlines())
    assert set(raw.columns) == {"line", "source_path"}

    def frame_of_tag(tag):
        found = next(c for c in by_tag.values() if c.tag == tag or tag in c.aliases)
        return _collection_frame(found, tmp_path, frame_of_tag)

    recipe = _collection_frame(by_tag["rseqc_read_distribution"], tmp_path, frame_of_tag)
    assert recipe is not None and set(recipe["sample_id"].to_list()) == {"S1", "S2"}


# ---------------------------------------------------------------------------
# The skeleton: a dashboard that follows RULES.md, its slots and its decisions
# ---------------------------------------------------------------------------


def _violations(dashboard: dict, severity: str = "error") -> list[str]:
    from depictio.models.dashboard_rules import lint_dashboard

    return [str(v) for v in lint_dashboard(dashboard) if v.severity == severity]


def _small_run(tmp_path: Path, rows: int = 12, groups: bool = True) -> Path:
    run = tmp_path / "small_run"
    (run / "stats").mkdir(parents=True)
    head = "sample\treads\tgc" + ("\tcondition" if groups else "") + "\n"
    (run / "stats" / "per_sample.tsv").write_text(
        head
        + "".join(
            f"S{i}\t{1000 + i * 37}\t{40 + i % 7}" + (f"\t{'ab'[i % 2]}" if groups else "") + "\n"
            for i in range(rows)
        )
    )
    return run


def test_a_composed_dashboard_follows_the_authoring_rules(conformance):
    _, dashboard = _load(conformance)
    assert _violations(dashboard) == []
    main, tabs = dashboard["main_dashboard"], dashboard["tabs"]
    assert main["main_tab_name"] == "Overview" and main["tab_icon_color"] == "brandPrimary"
    assert {s["name"] for s in main["grid_sections"]} >= {
        "Key figures",
        "Findings",
        "How to read this dashboard",
        "Sample sheet",
    }
    hues = [t["tab_icon_color"] for t in tabs]
    assert len(hues) == len(set(hues)) and "orange" in hues
    assert next(t for t in tabs if t["title"] == "MultiQC")["tab_icon_color"] == "orange"
    for tab in tabs:
        assert tab["tab_group"] and tab["tab_order"] >= 1
        assert len(tab["subtitle"].split()) <= 12 and tab["subtitle"].endswith("?")
        (intro,) = [c for c in tab["components"] if c["component_type"] == "text"]
        assert intro["order"] == 1 and "section" not in intro
        for section in tab["grid_sections"]:
            if section["icon"] != "mdi:table":
                assert section["color"] == tab["tab_icon_color"], (tab["title"], section["name"])
        if tab["title"] == "MultiQC":
            continue
        strip = [c for c in tab["components"] if c.get("section") == f"{tab['title']} at a glance"]
        assert len(strip) in (0, 1, 2, 4)
        assert len({c["display"]["icon_color"] for c in strip}) == len(strip)
    groups = [t["tab_group"] for t in tabs]
    assert groups[0] == "Data & QC" and groups == sorted(groups, key=groups.index)


def test_a_composed_template_writes_its_slots_and_decisions(conformance):
    from depictio.models.dashboard_rules.slots import SlotSet, apply_slot, read_slot
    from depictio.models.models.decisions import DecisionLog

    _, dashboard = _load(conformance)
    slots = SlotSet.from_yaml((conformance.template_dir / "slots.yaml").read_text())
    decisions = DecisionLog.from_yaml((conformance.template_dir / "decisions.yaml").read_text())
    assert slots == conformance.slots and decisions == conformance.decisions
    ids = {s.id for s in slots.slots}
    assert {"overview.hero", "overview.run", "overview.steps", "overview.about"} <= ids
    assert {"overview.findings", "overview.how_to_read", "overview.key_figure.1"} <= ids
    for tab in dashboard["tabs"]:
        slug = tab["title"].lower().replace(" & ", "_").replace(" ", "_")
        assert f"tab.{slug}.subtitle" in ids and f"tab.{slug}.intro" in ids
    for slot in slots.slots:
        assert read_slot(dashboard, slot) is not None, slot.id
        if slot.kind != "card":
            assert apply_slot(dashboard, slot, slot.default) == dashboard, slot.id
    cards = [s for s in slots.slots if s.kind == "card"]
    assert cards and all(s.default and s.candidates is not None for s in cards)
    # One slot decision each, by default; one recognise per recognised collection.
    slot_decisions = decisions.by_step("slot")
    assert {d.subject for d in slot_decisions} == ids and {d.by for d in slot_decisions} == {
        "default"
    }
    recognised = {c.tag for c in conformance.composition.recognised}
    assert {d.subject for d in decisions.by_step("recognise")} == recognised
    assert all(d.by == "rule" for d in decisions.decisions if d.step != "slot")
    tabs, *merged = decisions.by_step("tabs")
    assert tabs.answer.split(", ")[0] == "MultiQC"
    assert merged == []  # the stage layout keeps its thin tabs


def test_every_document_records_what_analysis_mode_can_start_on(conformance):
    from depictio.models.dashboard_rules.analysis_ready import supports_selection_grouping

    project, dashboard = _load(conformance)
    documents = [dashboard["main_dashboard"], *dashboard["tabs"]]
    decided = {d.subject: d for d in conformance.decisions.by_step("analysis")}
    assert set(decided) == {d["title"] for d in documents}
    assert all(d.by == "rule" and d.reason for d in decided.values())
    enabled = {
        c["tag"] for d in documents for c in d["components"] if supports_selection_grouping(c)
    }
    assert enabled, "a composed run leaves some component ready for a selection group"
    for document in documents:
        answer = decided[document["title"]].answer
        for component in document["components"]:
            if supports_selection_grouping(component) and component["component_type"] == "table":
                # The column the pick is on is one the table can show.
                shown = component.get("columns") or [component["row_selection_column"]]
                assert component["row_selection_column"] in shown
        assert answer == "nothing enabled" or answer.split(" enabled")[0].isdigit()


def test_a_small_run_composes_a_clean_skeleton(tmp_path):
    from depictio.models.components.lite import TextLiteComponent

    run = _small_run(tmp_path)
    result = compose_template(run, out_dir=tmp_path / "out", include=["stats/*.tsv"])
    assert isinstance(result, ComposedTemplate)
    _, dashboard = _load(result)
    assert _violations(dashboard) == []
    assert result.tabs == ["Overview", "Other data"]
    main = dashboard["main_dashboard"]
    for component in main["components"]:
        if component["component_type"] == "text":
            TextLiteComponent.model_validate(component)
    (tab,) = dashboard["tabs"]
    assert tab["tab_group"] == "Results" and tab["subtitle"].endswith("?")
    assert (result.template_dir / "slots.yaml").is_file()
    assert (result.template_dir / "decisions.yaml").is_file()
    unknown = result.decisions.by_step("unknown_file")
    assert [(d.subject, d.answer) for d in unknown] == [("stats/per_sample.tsv", "included")]


def test_a_scatter_of_few_points_coloured_by_a_group_is_kept(tmp_path):
    run = _small_run(tmp_path, rows=5)
    result = compose_template(run, out_dir=tmp_path / "out", include=["stats/*.tsv"])
    assert isinstance(result, ComposedTemplate)
    _, dashboard = _load(result)
    figures = [c for c in dashboard["tabs"][0]["components"] if c["component_type"] == "figure"]
    assert figures and figures[0]["dict_kwargs"]["color"] == "condition"
    assert not any("fewer than 10" in d.reason for d in result.decisions.by_step("left_out"))


def test_a_scatter_of_few_points_is_left_out_and_said_so(tmp_path):
    run = _small_run(tmp_path, rows=5, groups=False)
    result = compose_template(run, out_dir=tmp_path / "out", include=["stats/*.tsv"])
    assert isinstance(result, ComposedTemplate)
    _, dashboard = _load(result)
    kinds = [c["component_type"] for c in dashboard["tabs"][0]["components"]]
    assert "figure" not in kinds and "table" in kinds
    left_out = result.decisions.by_step("left_out")
    assert any("fewer than 10" in d.reason for d in left_out)
    assert _violations(dashboard) == []


def test_a_tab_without_a_filter_of_its_own_gets_one(conformance):
    _, dashboard = _load(conformance)
    for tab in dashboard["tabs"]:
        if tab["title"] == "MultiQC":
            continue
        local = {s["name"] for s in tab.get("filter_sections", []) if not s.get("persistent")}
        filters = [c for c in tab["components"] if c["component_type"] == "interactive"]
        assert not filters or {c["section"] for c in filters} <= local


def test_a_composed_template_writes_its_run_trace_and_a_fiche_per_tile(conformance):
    from depictio.models.models.run_trace import RunTrace

    _, dashboard = _load(conformance)
    trace = RunTrace.from_yaml((conformance.template_dir / "run_trace.yaml").read_text())
    assert trace == conformance.trace
    steps = [s.step for s in trace.steps]
    assert steps[-5:] == ["template", "capture", "skeleton", "figures", "render_check"]
    render = trace.get("render_check")
    assert render is not None and render.outputs["failed"] == 0
    assert trace.decision_log().by_step("figure") == conformance.decisions.by_step("figure")
    tiles = [c for d in (dashboard["main_dashboard"], *dashboard["tabs"]) for c in d["components"]]
    fiched = {f.tag for f in trace.fiches}
    assert {c["tag"] for c in tiles} <= fiched
    for tile in tiles:
        fiche = tile["ai_source"]["fiche"]
        assert fiche["tag"] == tile["tag"] and "decisions" not in fiche
    lead = [f for f in trace.fiches if f.status == "lead"]
    assert lead and all(f.question and f.form and f.collection for f in lead)
    assert all(s.about is not None for s in trace.steps)


def test_another_pipelines_sheet_is_not_a_catalog_output_that_declares_its_columns(tmp_path):
    """``**/samplesheet*.csv`` reaches every pipeline's sheet; funcscan's declares
    ``sample, fasta``, so an RNA-seq sheet is not taken for it (it made a
    Functional annotation tab on rnaseq, proteinfold, nascent...)."""
    sheet = tmp_path / "input" / "samplesheet.csv"
    sheet.parent.mkdir()
    sheet.write_text("sample,fastq_1,fastq_2,strandedness\nA,a_1.fq.gz,a_2.fq.gz,auto\n")
    composition = compose_run(tmp_path)
    assert "funcscan_samplesheet" not in {c.tag for c in composition.collections}
    assert any(
        s.what == "funcscan_samplesheet" and "no fasta column" in s.why for s in composition.skipped
    )


def test_general_statistics_keeps_one_column_per_card_title(tmp_path):
    """Two headline cards of one tool titled alike made a duplicate column, and
    the whole compose crashed (epitopeprediction)."""
    import polars as pl

    from depictio.cli.cli.utils.compose import Collection, Tile, general_statistics
    from depictio.models.components.advanced_viz.catalog import load_catalog_entries

    tool = next(e for e in load_catalog_entries() if e.id == "deseq2")
    frame = pl.DataFrame({"sample": ["a", "a", "b"], "peptide_key": ["x", "y", "z"]})
    collection = Collection(
        tag="peptides",
        kind="raw",
        config={},
        description="",
        tool=tool,
        columns={"sample": "String", "peptide_key": "String"},
    )
    card = {
        "component_type": "card",
        "aggregation": "count",
        "column_name": "peptide_key",
        "title": "Peptide key count",
    }
    tiles = {"peptides": [Tile(dict(card), headline=True), Tile(dict(card), headline=True)]}
    stats = general_statistics([collection], tiles, tmp_path, lambda c: frame)
    assert stats is not None
    assert stats.columns == ["sample", "DESeq2: Peptide key count"]


def test_a_tab_gets_a_detail_section_a_table_and_the_record_of_its_picked_row(conformance):
    """The reference templates' master/detail: the table of a collection that names
    each row once, and beside it a record card that follows the row picked."""
    doc = yaml.safe_load((conformance.template_dir / "dashboards" / "composed.yaml").read_text())
    found = 0
    for tab in doc["tabs"]:
        comps = {c["tag"]: c for c in tab["components"]}
        for card in [c for c in tab["components"] if c.get("viz_kind") == "record_card"]:
            if "linked_component" not in card["config"]:
                continue  # a catalog render of its own
            found += 1
            table = comps[card["config"]["linked_component"]]
            assert table["component_type"] == "table" and table["section"] == card["section"]
            assert table["row_selection_enabled"] is True
            assert table["row_selection_column"] == card["config"]["id_col"]
            assert (table["layout"]["w"], card["layout"]["w"]) == (5, 3)
            section = next(s for s in tab["grid_sections"] if s["name"] == card["section"])
            assert section["collapsed"] is True
            fields = [f for group in card["config"]["sections"].values() for f in group]
            assert card["config"]["id_col"] in fields and not any(f.startswith("_") for f in fields)
            assert "How to read:" in card["description"]
        assert sum(1 for c in tab["components"] if c.get("config", {}).get("linked_component")) <= 1
    assert found


def test_rows_on_the_genome_get_a_genome_view_when_the_catalog_draws_none():
    """Peaks, splicing events or variants with a chromosome and a position: the
    reference templates place them along the genome, so the composer does too."""
    from depictio.cli.cli.utils.compose import Collection, _collection_tiles, _lite_models, _Tagger
    from depictio.models.components.advanced_viz.catalog import load_catalog_entries

    tool = next(e for e in load_catalog_entries() if e.id == "deseq2")
    columns = {
        "sample": "String",
        "chrom": "String",
        "start": "Int64",
        "end": "Int64",
        "event_id": "String",
        "psi_treatment": "Float64",
    }
    events = Collection(
        tag="events", kind="raw", config={}, description="", tool=tool, columns=columns
    )
    tiles = _collection_tiles(events, "wf", _Tagger(), _lite_models(), [])
    genome = [t.component for t in tiles if t.component.get("viz_kind") == "genome_view"]
    assert len(genome) == 1
    config = genome[0]["config"]
    assert (config["chr_col"], config["pos_col"], config["end_col"]) == ("chrom", "start", "end")
    assert config["score_col"] == "psi_treatment" and config["mark"] == "rect"
    assert config["sample_col"] == "sample"

    flat = Collection(
        tag="flat",
        kind="raw",
        config={},
        description="",
        tool=tool,
        columns={"sample": "String", "reads": "Int64"},
    )
    assert not any(
        t.component.get("viz_kind") == "genome_view"
        for t in _collection_tiles(flat, "wf", _Tagger(), _lite_models(), [])
    )


def test_a_crowded_stage_tab_splits_by_subject_and_keeps_the_rest():
    """Like the reference templates (Caller agreement, Sample space, Locus tabs): the
    collections most of whose figures compare tools or place calls on the genome get
    a tab of that subject when the stage tab is crowded; the stage keeps the rest."""
    from depictio.cli.cli.utils.compose import Collection, Tile, _subject_split

    def coll(tag):
        return Collection(tag=tag, kind="raw", config={}, description="")

    def viz(kind, n=1):
        return [Tile({"component_type": "advanced_viz", "viz_kind": kind}) for _ in range(n)]

    def bars(n):
        return [Tile({"component_type": "figure", "visu_type": "box"}) for _ in range(n)]

    calls, overlap, density, summary = (coll(t) for t in ("calls", "overlap", "density", "summary"))
    tiles = {
        "calls": viz("manhattan", 2) + bars(1),
        "overlap": viz("upset_plot", 2),
        "density": bars(2) + viz("ideogram"),  # most of its figures are not on the genome
        "summary": bars(2),
    }
    split = dict(_subject_split([calls, overlap, density, summary], tiles))
    assert [c.tag for c in split[None]] == ["density", "summary"]
    assert [c.tag for c in split["genome"]] == ["calls"]
    assert [c.tag for c in split["concordance"]] == ["overlap"]

    # Not crowded: one tab.
    assert _subject_split([calls, summary], tiles) == [(None, [calls, summary])]
    # The stage would keep fewer than three figures: only the larger subject leaves.
    small = {"calls": viz("manhattan", 3), "overlap": viz("upset_plot", 2), "summary": bars(2)}
    split = dict(_subject_split([calls, overlap, summary], small))
    assert set(split) == {None, "genome"}


def test_collections_naming_the_same_things_are_linked_through_one_search_filter():
    """The reference templates link fusion, gene or target tables on their shared key: a
    filter on one narrows the others. Only values the collections share make a key."""
    import polars as pl

    from depictio.cli.cli.utils.compose import (
        Collection,
        _entity_filters,
        _lite_models,
        _Tagger,
        entity_keys,
    )

    frames = {
        "calls": pl.DataFrame({"fusion": ["A--B", "C--D", "E--F"], "reads": [3, 4, 5]}),
        "evidence": pl.DataFrame({"fusion": ["A--B", "C--D"], "caller": ["arriba", "star"]}),
        "other": pl.DataFrame({"fusion": ["X--Y", "Z--W"], "reads": [1, 2]}),
        "sheet": pl.DataFrame({"sample": ["s1", "s2"], "gene": ["g1", "g2"]}),
    }
    collections = [
        Collection(
            tag=tag,
            kind="raw",
            config={},
            description="",
            columns={k: str(v) for k, v in frame.schema.items()},
        )
        for tag, frame in frames.items()
    ]
    keys = entity_keys(collections, lambda c: frames[c.tag])
    assert [(k.column, sorted(k.holders)) for k in keys] == [("fusion", ["calls", "evidence"])]

    found, links = _entity_filters(
        collections[1:2], keys, [], "wf", _Tagger(), "Fusions filters", _lite_models()
    )
    assert [(f["data_collection_tag"], f["column_name"]) for f in found] == [("evidence", "fusion")]
    assert [(link["source_dc_tag"], link["target_dc_tag"]) for link in links] == [
        ("evidence", "calls")
    ]
    # A tab already filtering on the key carries that filter instead of adding one.
    existing = [{"column_name": "fusion", "data_collection_tag": "calls"}]
    found, links = _entity_filters(
        collections[:1], keys, existing, "wf", _Tagger(), "s", _lite_models()
    )
    assert found == [] and [link["target_dc_tag"] for link in links] == ["evidence"]


def test_canonical_samples_folds_extended_names_on_a_large_screen():
    from depictio.cli.cli.utils.compose import canonical_samples

    names = [f"SRR{i}" for i in range(8000)] + ["SRR1_trimmed", "SRR10"]
    canon = canonical_samples(names)
    assert canon["SRR1_trimmed"] == "SRR1" and canon["SRR10"] == "SRR10"
    assert len(set(canon.values())) == 8000


def test_a_file_every_pipeline_writes_is_a_tool_s_only_beside_its_own_outputs():
    """nf-core's software_versions.yml is in every run: funcscan's versions output needs
    one of funcscan's screen reports beside it (``find.requires``)."""
    from depictio.cli.cli.utils.compose import match_files

    versions = "pipeline_info/software_versions.yml"
    alone = {m.output_id for m in match_files([versions, "star/sample.Log.final.out"])}
    assert "funcscan_software_versions" not in alone
    beside = match_files(
        [versions, "reports/hamronization_summarize/hamronization_combined_report.tsv"]
    )
    assert "funcscan_software_versions" in {m.output_id for m in beside}


def test_the_samples_get_their_groups_from_the_run_sheet_or_their_names(tmp_path):
    """The reference templates read the sheet a run started from (condition, status,
    replicate). Its columns holding one value per sample and a few in all are groups;
    a sheet id extending a sample at a separator (a technical repeat) is that sample."""
    from depictio.cli.cli.utils.compose import sample_groups

    run = tmp_path / "run"
    (run / "pipeline_info").mkdir(parents=True)
    (run / "pipeline_info" / "samplesheet.valid.csv").write_text(
        "sample,fastq_1,strandedness,condition,description\n"
        "S1_T1,a/S1.fastq.gz,reverse,ctrl,first\n"
        "S1_T2,a/S1b.fastq.gz,reverse,ctrl,first again\n"
        "S2_T1,a/S2.fastq.gz,reverse,ctrl,second\n"
        "S3_T1,a/S3.fastq.gz,reverse,treated,third\n"
        "S4_T1,a/S4.fastq.gz,reverse,treated,fourth\n"
    )
    groups = sample_groups(run, ["S1", "S2", "S3", "S4"])
    assert groups == {"condition": {"S1": "ctrl", "S2": "ctrl", "S3": "treated", "S4": "treated"}}

    # A tumour and its normal: one sample each, still a group (its name says so).
    (run / "pipeline_info" / "samplesheet.valid.csv").write_text(
        "sample_id,sample_type\nP1.normal,normal\nP1.tumor,tumor\n"
    )
    assert sample_groups(run, ["P1.normal", "P1.tumor"]) == {
        "sample_type": {"P1.normal": "normal", "P1.tumor": "tumor"}
    }

    # No sheet: the names, when most read <condition>_REP<n>; a stray total stays out.
    bare = tmp_path / "bare"
    bare.mkdir()
    names = ["WT_REP1", "WT_REP2", "KO_REP1", "KO_REP2", "NanoStats"]
    groups = sample_groups(bare, names)
    assert groups["condition"] == {
        "WT_REP1": "WT",
        "WT_REP2": "WT",
        "KO_REP1": "KO",
        "KO_REP2": "KO",
    }
    assert groups["replicate"]["KO_REP2"] == "2"
    assert sample_groups(bare, ["a", "b", "c", "d"]) == {}


def test_a_catalog_render_with_marks_becomes_a_drawn_tile_that_carries_its_sources():
    from depictio.cli.cli.utils.compose import Collection, _render_tile, _Tagger
    from depictio.models.components.advanced_viz.catalog import (
        CatalogMark,
        MarkSource,
        OutputReading,
        Render,
        load_catalog_entries,
    )
    from depictio.models.dashboard_rules.figure_design import CATALOG_MARKS_KEY, READING_KEY

    entry = next(e for e in load_catalog_entries() if e.outputs)
    output = entry.outputs[0].model_copy(
        update={
            "reading": OutputReading(text="Read it against the floor.", url="https://x.org/doc")
        }
    )
    source = MarkSource(type="literature", cite="A paper", url="https://doi.org/10.1/abc")
    figure = Render(
        component="figure",
        visu_type="box",
        dict_kwargs={"y": "score"},
        marks=[CatalogMark(kind="line", value="the floor of 5", source=source, axis="y", at=5.0)],
    )
    collection = Collection("dc", "raw", {}, "d", columns={"score": "Float64"})
    tile = _render_tile(figure, output, entry, collection, "wf", _Tagger())
    assert isinstance(tile, dict) and tile["mode"] == "code"
    assert "fig.add_hline(y=5.0" in tile["code_content"]
    assert tile[CATALOG_MARKS_KEY][0]["source"] == "A paper (https://doi.org/10.1/abc)"
    assert tile[READING_KEY] == {"text": "Read it against the floor.", "url": "https://x.org/doc"}


# ---------------------------------------------------------------------------
# A tab with fewer than two charts joins its neighbour
def _stage_plan(request: dict) -> dict:
    """A tab plan that keeps the stage layout's tabs, as a planner answering by stage would."""
    from depictio.models.dashboard_rules.tab_plan import TabPlanRequest

    brief = TabPlanRequest.model_validate(request)
    return {
        "plan": {
            "tabs": [
                {
                    "title": tab.title,
                    "question": tab.question or f"What does {tab.title.lower()} show?",
                    "icon": "mdi:chart-bar",
                    "group": "Data & QC" if tab.title == "Quality control" else "Results",
                    "collections": tab.collections,
                }
                for tab in brief.stage_layout
            ]
        },
        "decided_by": "llm",
    }


@pytest.fixture(scope="module")
def planned(tmp_path_factory) -> ComposedTemplate:
    result = compose_template(
        CONFORMANCE, out_dir=tmp_path_factory.mktemp("planned"), planner=_stage_plan
    )
    assert isinstance(result, ComposedTemplate)
    return result


# ---------------------------------------------------------------------------


def _charts(tab: dict) -> int:
    return sum(
        1
        for c in tab["components"]
        if c["component_type"] in ("figure", "advanced_viz") and c.get("viz_kind") != "record_card"
    )


def test_no_planned_tab_is_left_with_fewer_than_two_charts(planned):
    _, dashboard = _load(planned)
    stage = [t for t in dashboard["tabs"] if t["title"] != "MultiQC"]
    assert stage and all(_charts(t) >= 2 for t in stage)
    from depictio.models.models.decisions import DecisionLog

    log = DecisionLog.from_yaml((planned.template_dir / "decisions.yaml").read_text())
    merged = log.by_step("tabs")[1:]
    assert [d.subject for d in merged] == ["Alignment & coverage", "Other results"]
    assert all(d.by == "rule" and "at least 2" in d.reason for d in merged)


def test_the_stage_layout_keeps_its_thin_tabs(conformance):
    _, dashboard = _load(conformance)
    titles = [t["title"] for t in dashboard["tabs"]]
    assert "Alignment & coverage" in titles and "Other results" in titles


def test_a_merged_tab_keeps_one_group_one_hue_and_one_explorer(planned):
    _, dashboard = _load(planned)
    merged = next(t for t in dashboard["tabs"] if t["title"] == "Taxonomy & diversity")
    assert merged["tab_group"] == "Results"
    hues = [t["tab_icon_color"] for t in dashboard["tabs"]]
    assert len(set(hues)) == len(hues)
    assert (
        sum(1 for c in merged["components"] if (c.get("config") or {}).get("linked_component")) <= 1
    )
    declared = {s["name"] for s in merged["grid_sections"] + merged.get("filter_sections", [])}
    assert {c["section"] for c in merged["components"] if c.get("section")} <= declared
    assert _violations(dashboard) == []


def test_a_merged_tab_keeps_every_chart_of_the_tabs_it_absorbed(planned, tmp_path, monkeypatch):
    from depictio.cli.cli.utils import compose

    monkeypatch.setattr(compose, "_merge_thin_tabs", lambda *a, **k: [])
    plain = compose_template(CONFORMANCE, out_dir=tmp_path, planner=_stage_plan)
    assert isinstance(plain, ComposedTemplate)
    _, before = _load(plain)
    _, after = _load(planned)
    absorbed = [
        t for t in before["tabs"] if t["title"] in ("Alignment & coverage", "Other results")
    ]
    charts = {
        c["tag"]
        for t in absorbed
        for c in t["components"]
        if c["component_type"] in ("figure", "advanced_viz") and c.get("viz_kind") != "record_card"
    }
    merged = next(t for t in after["tabs"] if t["title"] == "Taxonomy & diversity")
    assert absorbed and charts <= {c["tag"] for c in merged["components"]}
    tags = [c["tag"] for c in merged["components"]]
    assert len(tags) == len(set(tags))


def test_a_tab_with_a_view_of_its_own_or_no_neighbour_stays():
    from depictio.cli.cli.utils.compose import _is_thin
    from depictio.models.dashboard_rules.skeleton import TabInfo

    thin = {"components": [{"component_type": "figure", "tag": "f"}]}
    assert _is_thin(thin, TabInfo("Genome"))
    assert not _is_thin(thin, TabInfo("MultiQC", kind="multiqc"))
    genome = {"components": [*thin["components"], {"component_type": "jbrowse", "tag": "j"}]}
    assert not _is_thin(genome, TabInfo("Genome"))
    two = {"components": [{"component_type": "figure"}, {"component_type": "advanced_viz"}]}
    assert not _is_thin(two, TabInfo("Genome"))
    record = {
        "components": [
            {"component_type": "figure"},
            {"component_type": "advanced_viz", "viz_kind": "record_card"},
        ]
    }
    assert _is_thin(record, TabInfo("Genome"))  # a record card charts nothing


def test_merging_follows_the_group_and_prefers_the_previous_tab():
    from depictio.cli.cli.utils.compose import _merge_thin_tabs
    from depictio.models.dashboard_rules.figure_design import TabDesign
    from depictio.models.dashboard_rules.skeleton import TabInfo

    def tab(title: str, n: int) -> dict:
        return {
            "title": title,
            "components": [
                {"component_type": "figure", "tag": f"{title}-{i}", "section": "S"}
                for i in range(n)
            ],
            "grid_sections": [{"name": "S"}],
        }

    def info(title: str, group: str, stage: str = "variants") -> TabInfo:
        return TabInfo(title, stage=stage, planned_group=group)

    tabs = [tab("A", 3), tab("B", 1), tab("C", 3), tab("D", 1)]
    infos = {
        "A": info("A", "Results"),
        "B": info("B", "Results"),
        "C": info("C", "Downstream"),
        "D": info("D", "Downstream"),
    }
    layout = {t: {"open": [{"name": "S"}]} for t in infos}
    designs = {t: TabDesign(question="q?") for t in infos}
    merges = _merge_thin_tabs(tabs, infos, designs, layout, {})
    assert [(m.tab, m.into, m.group) for m in merges] == [
        ("B", "A", "Results"),
        ("D", "C", "Downstream"),
    ]
    assert [t["title"] for t in tabs] == ["A", "C"]
    assert _charts(tabs[0]) == 4 and list(infos) == ["A", "C"]
    # A lone tab of a group has no neighbour in it: it stays, even when thin.
    alone = [tab("A", 3), tab("B", 1)]
    infos = {"A": info("A", "Results"), "B": info("B", "Downstream")}
    assert (
        _merge_thin_tabs(
            alone, infos, {t: TabDesign(question="q?") for t in infos}, {t: {} for t in infos}, {}
        )
        == []
    )


def test_a_filter_group_stays_in_one_section_and_a_repeated_filter_is_dropped_when_tabs_merge():
    from depictio.cli.cli.utils.compose import _merge_thin_tabs
    from depictio.models.dashboard_rules.figure_design import TabDesign
    from depictio.models.dashboard_rules.skeleton import TabInfo

    def filt(tag: str, column: str, section: str, group: str | None = None) -> dict:
        return {
            "component_type": "interactive",
            "interactive_component_type": "MultiSelect",
            "tag": tag,
            "column_name": column,
            "section": section,
            **({"group": group} if group else {}),
        }

    def fig(tag: str) -> dict:
        return {"component_type": "figure", "tag": tag, "section": "S"}

    big = {
        "title": "Big",
        "components": [fig("f1"), fig("f2"), filt("a1", "caller", "Big filters", "QIIME 2")],
        "grid_sections": [{"name": "S"}],
        "filter_sections": [{"name": "Big filters"}],
    }
    thin = {
        "title": "Thin",
        "components": [
            fig("f3"),
            filt("b1", "rank", "Thin filters", "QIIME 2"),
            filt("b2", "caller", "Thin filters"),
            filt("b3", "other", "Thin filters"),
        ],
        "grid_sections": [{"name": "S"}],
        "filter_sections": [{"name": "Thin filters"}],
    }
    tabs = [big, thin]
    infos = {t: TabInfo(t, stage="variants", planned_group="Results") for t in ("Big", "Thin")}
    layout = {t: {"open": [{"name": "S"}]} for t in infos}
    designs = {t: TabDesign(question="q?") for t in infos}
    assert [m.tab for m in _merge_thin_tabs(tabs, infos, designs, layout, {})] == ["Thin"]
    sections = {
        c["tag"]: c["section"] for c in big["components"] if "group" in c or c["tag"] == "b3"
    }
    assert sections == {"a1": "Big filters", "b1": "Big filters", "b3": "Thin filters"}
    assert "b2" not in {c["tag"] for c in big["components"]}  # `caller` is filtered already
    assert [s["name"] for s in big["filter_sections"]] == ["Big filters", "Thin filters"]


def test_a_loose_record_card_goes_when_the_explorer_reads_the_same_rows():
    from depictio.cli.cli.utils.compose import _drop_loose_record_cards

    card = {"viz_kind": "record_card", "data_collection_tag": "genes", "section": "PURPLE"}
    linked = {
        "viz_kind": "record_card",
        "data_collection_tag": "genes",
        "section": "Genes detail",
        "config": {"linked_component": "genes-table"},
    }
    other = {**card, "data_collection_tag": "segments", "section": "Segments"}
    tab = {"components": [card, linked, other]}
    assert _drop_loose_record_cards(tab) == {"PURPLE"}
    assert tab["components"] == [linked, other]


def test_a_metadata_table_beside_a_sheet_of_reads_gives_the_samples_their_attributes(tmp_path):
    """ampliseq keeps habitat in ``input/Metadata.tsv``; the sheet beside it holds only reads."""
    from depictio.cli.cli.utils.compose import sample_groups

    run = tmp_path / "run"
    (run / "input").mkdir(parents=True)
    samples = [f"S{i}" for i in range(12)]
    (run / "input" / "Samplesheet.tsv").write_text(
        "sampleID\tforwardReads\n" + "".join(f"{s}\t{s}.fq.gz\n" for s in samples)
    )
    habitats = ["river", "ground", "sediment", "soil"]
    (run / "input" / "Metadata.tsv").write_text(
        "ID\tname\thabitat\n"
        + "".join(f"{s}\t{s}-x\t{habitats[i % 4]}\n" for i, s in enumerate(samples))
    )
    groups = sample_groups(run, samples)
    assert list(groups) == ["habitat"] and groups["habitat"]["S5"] == "ground"


def _carrier_fixture(tmp_path, rows: int = 8):
    """A hub of 4 samples (S1..S4, 2 conditions, S4 unset), a per-sample collection and one of reads."""
    import polars as pl

    from depictio.cli.cli.utils.compose import AttributeCarriers, Collection, SampleHub
    from depictio.models.dashboard_rules.sample_attributes import AttributeChoice

    values = {"S1": "ctrl", "S2": "ctrl", "S3": "treated"}
    attribute = AttributeChoice("condition", values, 3, 0.75, named_group=True)
    stats = Collection(
        tag="stats", kind="raw", config={"type": "Table"}, description="d", stage="qc"
    )
    reads = Collection(tag="reads", kind="raw", config={"type": "Table"}, description="d")
    hub = SampleHub(
        collection=Collection(tag="samples", kind="samples", config={}, description="d"),
        links=[
            {"source_dc_tag": "samples", "target_dc_tag": t, "target_type": "table"}
            for t in ("stats", "reads")
        ],
        samples=["S1", "S2", "S3", "S4"],
        group_column="condition",
        attribute=attribute,
        sample_columns={"stats": "sample", "reads": "sample"},
        canon={"S1": "S1", "S2": "S2", "S3": "S3", "S4": "S4", "S1_T1": "S1"},
    )
    frames = {
        "stats": pl.DataFrame({"sample": ["S1", "S2", "S3", "S4"], "n": [1, 2, 3, 4]}),
        "reads": pl.DataFrame({"sample": ["S1_T1"] * rows, "n": list(range(rows))}),
    }
    collections = [stats, reads]
    by_tag = {c.tag: c for c in collections}
    carriers = AttributeCarriers(
        hub, tmp_path, collections, by_tag, frames, lambda c: frames.get(c.tag)
    )
    return carriers, hub, frames, collections


def test_a_collection_is_copied_with_the_attribute_and_linked_like_the_original(tmp_path):
    import polars as pl

    carriers, hub, frames, collections = _carrier_fixture(tmp_path)
    carrier = carriers.carrier_of("stats")
    assert carrier is not None and carrier.tag == "stats_by_condition"
    assert carrier.column == "condition" and carrier.sample_column == "sample"
    assert carrier.profile.group_column == "condition" and carrier.profile.n_rows == 4
    # A sample the sheet does not describe reads "(not set)"; the file is what ingestion reads.
    written = pl.read_csv(tmp_path / "annotated" / "stats_by_condition.tsv", separator="\t")
    assert written["condition"].to_list() == ["ctrl", "ctrl", "treated", "(not set)"]
    assert frames["stats_by_condition"].equals(written)
    copy = next(c for c in collections if c.tag == "stats_by_condition")
    assert copy.kind == "annotated" and copy.config["scan"]["scan_parameters"]["filename"].endswith(
        "annotated/stats_by_condition.tsv"
    )
    assert {lk["target_dc_tag"] for lk in hub.links} == {"stats", "reads", "stats_by_condition"}
    # A sample named by a variant (S1_T1) finds the sheet's row through the canonical name.
    other = carriers.carrier_of("reads")
    assert other is not None
    assert frames["reads_by_condition"]["condition"].unique().to_list() == ["ctrl"]


def test_a_collection_is_not_copied_when_it_cannot_or_need_not_be(tmp_path):
    import polars as pl

    carriers, hub, frames, _ = _carrier_fixture(tmp_path)
    assert carriers.carrier_of("nowhere") is None
    frames["stats"] = frames["stats"].with_columns(pl.lit("x").alias("condition"))
    assert carriers.carrier_of("stats") is None  # it holds the column already
    frames["reads"] = frames["reads"].with_columns(pl.lit("zzz").alias("sample"))
    assert carriers.carrier_of("reads") is None  # no sample the sheet knows
    assert not (tmp_path / "annotated").exists()


def test_a_copy_no_chart_read_is_removed_with_its_file_and_link(tmp_path):
    carriers, hub, frames, collections = _carrier_fixture(tmp_path)
    carriers.carrier_of("stats")
    carriers.carrier_of("reads")
    kept = carriers.drop_unused({"stats_by_condition"})
    assert kept == ["stats_by_condition"]
    assert [c.tag for c in collections] == ["stats", "reads", "stats_by_condition"]
    assert {lk["target_dc_tag"] for lk in hub.links} == {"stats", "reads", "stats_by_condition"}
    assert (tmp_path / "annotated" / "stats_by_condition.tsv").exists()
    assert not (tmp_path / "annotated" / "reads_by_condition.tsv").exists()
    assert "reads_by_condition" not in frames
    carriers.drop_unused(set())
    assert not (tmp_path / "annotated").exists() and [c.tag for c in collections] == [
        "stats",
        "reads",
    ]


def test_a_copied_collection_moves_with_its_chart():
    """Filters and cards of a collection follow its chart onto the copy that carries the
    sample attribute, or a filter would narrow nothing the chart draws."""
    from depictio.cli.cli.utils.compose import _repoint_to_copies

    tab = {
        "components": [
            {"component_type": "figure", "data_collection_tag": "dups_by_group"},
            {"component_type": "interactive", "data_collection_tag": "dups"},
            {"component_type": "card", "data_collection_tag": "dups"},
            {"component_type": "card", "data_collection_tag": "other"},
        ]
    }
    unused = {"components": [{"component_type": "card", "data_collection_tag": "peaks"}]}
    copies = {"dups_by_group": "dups", "peaks_by_group": "peaks"}
    _repoint_to_copies([tab, unused], copies, {"dups_by_group", "other", "peaks"})
    assert [c["data_collection_tag"] for c in tab["components"]] == [
        "dups_by_group",
        "dups_by_group",
        "dups_by_group",
        "other",
    ]
    assert unused["components"][0]["data_collection_tag"] == "peaks"
