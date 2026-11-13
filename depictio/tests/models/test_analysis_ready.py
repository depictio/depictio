"""The analysis-ready pass: selection switched on where a pick names a sample or an entity."""

from __future__ import annotations

from typing import Any

from depictio.models.components.advanced_viz.component import AdvancedVizLiteComponent
from depictio.models.components.lite import FigureLiteComponent, TableLiteComponent
from depictio.models.dashboard_rules.analysis_ready import (
    describe,
    make_analysis_ready,
    ready_count,
    supports_selection_grouping,
)
from depictio.models.dashboard_rules.figure_design import CollectionProfile, ColumnProfile


def profile(tag: str, n_rows: int, **columns: tuple[str, int]) -> CollectionProfile:
    return CollectionProfile(
        tag, n_rows=n_rows, columns={k: ColumnProfile(d, n) for k, (d, n) in columns.items()}
    )


#: 12 rows, one per sample, a 3-level group, a measure.
PER_SAMPLE = profile(
    "per_sample",
    12,
    sample=("String", 12),
    group=("String", 3),
    depth=("Float64", 12),
    notes=("String", 12),
)
#: 600 rows: 12 samples, a gene name repeated, a variant key unique per row.
VARIANTS = profile(
    "variants",
    600,
    sample=("String", 12),
    gene=("String", 80),
    variant_key=("String", 600),
    description=("String", 600),
    chrom=("String", 24),
)


def figure(tag: str, collection: str, **extra: Any) -> dict[str, Any]:
    return {
        "component_type": "figure",
        "tag": tag,
        "workflow_tag": "w",
        "data_collection_tag": collection,
        "visu_type": "scatter",
        "dict_kwargs": {"x": "depth", "y": "depth"},
        **extra,
    }


def table(tag: str, collection: str, **extra: Any) -> dict[str, Any]:
    return {
        "component_type": "table",
        "tag": tag,
        "workflow_tag": "w",
        "data_collection_tag": collection,
        **extra,
    }


def viz(tag: str, collection: str, kind: str, **config: Any) -> dict[str, Any]:
    return {
        "component_type": "advanced_viz",
        "tag": tag,
        "workflow_tag": "w",
        "data_collection_tag": collection,
        "viz_kind": kind,
        "config": {"viz_kind": kind, **config},
    }


def run(components, *profiles):
    return make_analysis_ready(components, {p.tag: p for p in profiles})


def test_a_scatter_of_one_point_per_sample_selects_on_the_sample():
    scatter = figure("s", "per_sample")
    (done,) = run([scatter], PER_SAMPLE)
    assert scatter["selection_enabled"] is True and scatter["selection_column"] == "sample"
    assert (done.tag, done.column) == ("s", "sample")
    FigureLiteComponent.model_validate(scatter)  # the model wants a column with the flag


def test_a_scatter_of_variants_selects_on_the_variant_not_the_sample():
    scatter = figure("s", "variants")
    run([scatter], VARIANTS)
    assert scatter["selection_column"] == "variant_key"


def test_a_scatter_with_several_rows_per_sample_and_no_entity_falls_back_to_the_sample():
    rows = profile("rows", 100, sample=("String", 4), depth=("Float64", 100))
    scatter = figure("s", "rows")
    run([scatter], rows)
    assert scatter["selection_column"] == "sample"


def test_a_free_text_column_unique_per_row_is_no_selection_column():
    only_text = profile("t", 50, description=("String", 50), depth=("Float64", 50))
    scatter, grid = figure("s", "t"), table("tb", "t")
    assert run([scatter, grid], only_text) == []
    assert "selection_enabled" not in scatter and "row_selection_enabled" not in grid


def test_a_column_with_one_value_is_no_selection_column():
    single = profile("one", 40, sample=("String", 1), depth=("Float64", 40))
    scatter = figure("s", "one")
    assert run([scatter], single) == []
    assert "selection_enabled" not in scatter


def test_a_path_column_is_no_selection_column():
    paths = ColumnProfile("String", 12, examples=("results/a/x.bam",))
    files = CollectionProfile("f", n_rows=12, columns={"sample": paths})
    assert run([figure("s", "f")], files) == []


def test_numeric_columns_are_not_selection_columns():
    numbers = profile("n", 12, sample_id=("Int64", 12), depth=("Float64", 12))
    assert run([figure("s", "n")], numbers) == []


def test_figures_other_than_scatter_and_code_figures_are_left_alone():
    bar = figure("b", "per_sample", visu_type="bar")
    coded = figure("c", "per_sample", mode="code", code_content="fig = px.scatter(df)")
    assert run([bar, coded], PER_SAMPLE) == []


def test_a_figure_already_selectable_keeps_its_column():
    scatter = figure("s", "per_sample", selection_enabled=True, selection_column="group")
    assert run([scatter], PER_SAMPLE) == []
    assert scatter["selection_column"] == "group"


def test_a_table_selects_rows_on_its_entity_column():
    grid = table("t", "variants")
    run([grid], VARIANTS)
    assert grid["row_selection_enabled"] is True
    assert grid["row_selection_column"] == "variant_key"
    TableLiteComponent.model_validate(grid)


def test_a_table_that_hides_its_selection_column_is_left_alone():
    grid = table("t", "per_sample", columns=["depth", "group"])
    assert run([grid], PER_SAMPLE) == []


def test_an_embedding_and_a_stacked_bar_select_on_their_sample_column():
    wide = profile("w", 12, sample_id=("String", 12), taxon=("String", 6))
    embedding = viz("e", "w", "embedding", sample_id_col="sample_id", dim_1_col="a", dim_2_col="b")
    stack = viz("sb", "w", "stacked_bar", sample_id_col="sample_id", taxon_col="taxon")
    done = run([embedding, stack], wide)
    assert [d.column for d in done] == ["sample_id", "sample_id"]
    for component in (embedding, stack):
        assert component["config"]["selection_enabled"] is True
        assert "selection_column" not in component["config"]  # the viewer falls back to it
        assert supports_selection_grouping(component)
    AdvancedVizLiteComponent.model_validate(embedding)


def test_a_scatter_xy_selects_on_its_label_column_else_the_row_key():
    labelled = viz("a", "variants", "scatter_xy", x_col="d", y_col="e", label_col="variant_key")
    unlabelled = viz("b", "variants", "scatter_xy", x_col="d", y_col="e")
    run([labelled, unlabelled], VARIANTS)
    assert "selection_column" not in labelled["config"]  # label_col is the fallback
    assert supports_selection_grouping(labelled)
    assert unlabelled["config"]["selection_column"] == "variant_key"


def test_a_profile_selects_curves_only_when_the_series_is_a_sample_or_an_id():
    curves = profile("c", 300, sample=("String", 12), series=("String", 4), x=("Float64", 25))
    by_sample = viz("p1", "c", "profile", series_col="sample", x_col="x", y_col="x")
    by_series = viz("p2", "c", "profile", series_col="series", x_col="x", y_col="x")
    done = run([by_sample, by_series], curves)
    assert [d.tag for d in done] == ["p1"]
    assert supports_selection_grouping(by_sample) and not supports_selection_grouping(by_series)


def test_a_manhattan_and_a_genome_view_name_the_entity_their_mark_stands_for():
    named = viz("m", "variants", "manhattan", chr_col="chrom", pos_col="p", score_col="s")
    named["config"]["feature_col"] = "gene"
    anonymous = viz("g", "variants", "genome_view", chr_col="chrom", pos_col="p", score_col="s")
    done = run([named, anonymous], VARIANTS)
    assert named["config"]["selection_column"] == "gene"
    assert anonymous["config"]["selection_column"] == "variant_key"
    assert all(supports_selection_grouping(c) for c in (named, anonymous))
    assert len(done) == 2


def test_a_manhattan_with_no_entity_column_is_skipped():
    plain = profile("p", 30, chrom=("String", 3), pos=("Int64", 30))
    manhattan = viz("m", "p", "manhattan", chr_col="chrom", pos_col="pos", score_col="pos")
    assert run([manhattan], plain) == []
    assert not supports_selection_grouping(manhattan)


def test_the_viewer_twin_agrees_with_selection_ts_on_defaults():
    protein = viz("m", "variants", "molecule_3d")
    assert supports_selection_grouping(protein)  # protein kinds select by default
    off = viz("m2", "variants", "molecule_3d", selection_enabled=False)
    assert not supports_selection_grouping(off)
    assert not supports_selection_grouping(viz("v", "variants", "volcano"))
    assert not supports_selection_grouping({"component_type": "card"})
    assert supports_selection_grouping({"component_type": "image", "image_column": "f"})


def test_a_component_of_an_unknown_collection_is_left_alone():
    assert run([figure("s", "elsewhere")], PER_SAMPLE) == []


def test_a_veto_keeps_the_component_as_it_was():
    scatter = figure("s", "per_sample")
    done = make_analysis_ready([scatter], {"per_sample": PER_SAMPLE}, check=lambda _: "no")
    assert done == [] and "selection_enabled" not in scatter


def test_ready_count_and_the_decision_text():
    scatter = figure("s", "per_sample")
    done = run([scatter, table("t", "per_sample")], PER_SAMPLE)
    assert ready_count([scatter]) == 1
    answer, reason = describe(done, already=2)
    assert answer.startswith("2 enabled") and "sample" in answer
    assert "2 more already" in reason
    answer, reason = describe([], already=0)
    assert answer == "nothing enabled" and "sample or an entity" in reason
