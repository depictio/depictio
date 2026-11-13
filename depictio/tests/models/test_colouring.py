"""The colour rule: a chart comparing samples or entities is split by a category."""

from __future__ import annotations

from typing import Any

from depictio.models.components.lite import FigureLiteComponent
from depictio.models.dashboard_rules.colouring import (
    candidates,
    colour_flat_charts,
    flat_role,
)
from depictio.models.dashboard_rules.figure_design import (
    CollectionProfile,
    ColumnProfile,
    colour_column,
    figure_code,
)


def profile(tag: str, n_rows: int, **columns: tuple[str, int]) -> CollectionProfile:
    return CollectionProfile(
        tag, n_rows=n_rows, columns={k: ColumnProfile(d, n) for k, (d, n) in columns.items()}
    )


#: 16 samples, a 2-level condition, a 3-level caller, a measure.
RUNS = profile(
    "runs",
    48,
    sample=("String", 16),
    condition=("String", 2),
    caller=("String", 3),
    depth=("Float64", 48),
    vaf=("Float64", 48),
)


def figure(visu: str = "scatter", **kwargs: Any) -> dict[str, Any]:
    return {
        "component_type": "figure",
        "tag": "f",
        "title": "A figure",
        "workflow_tag": "w",
        "data_collection_tag": "runs",
        "visu_type": visu,
        "dict_kwargs": {"x": "depth", "y": "vaf", **kwargs},
    }


def viz(kind: str, **config: Any) -> dict[str, Any]:
    return {
        "component_type": "advanced_viz",
        "tag": "v",
        "title": "A viz",
        "workflow_tag": "w",
        "data_collection_tag": "runs",
        "viz_kind": kind,
        "config": {"viz_kind": kind, **config},
    }


def colour(components, *profiles, groups=(), check=None):
    return colour_flat_charts(components, {p.tag: p for p in profiles}, groups, check)


def test_the_run_group_column_comes_first_then_a_categorical_role():
    found = candidates(RUNS)
    assert found == [("condition", "group"), ("caller", "role")]
    assert candidates(RUNS, group_columns=["caller"])[0] == ("caller", "group")


def test_a_flat_scatter_takes_the_group_column():
    scatter = figure()
    (done,) = colour([scatter], RUNS)
    assert scatter["dict_kwargs"]["color"] == "condition"
    assert (done.tag, done.column, done.source, done.n_values) == ("f", "condition", "group", 2)
    assert "group column" in done.reason()
    assert colour_column(scatter) == "condition"
    FigureLiteComponent.model_validate(scatter)


def test_a_role_colours_when_no_group_column_exists():
    roles = profile("runs", 48, sample=("String", 16), caller=("String", 3), depth=("Float64", 48))
    scatter = figure(y="depth")
    (done,) = colour([scatter], roles)
    assert (done.column, done.source) == ("caller", "role")
    assert "categorical role" in done.reason()


def test_nothing_colours_when_no_column_fits():
    bare = profile("runs", 48, sample=("String", 16), depth=("Float64", 48), vaf=("Float64", 48))
    scatter = figure()
    assert colour([scatter], bare) == [] and "color" not in scatter["dict_kwargs"]


def test_the_limits_of_a_group_and_of_a_role():
    wide = profile(
        "runs",
        100,
        sample=("String", 40),
        condition=("String", 11),  # past 10: not a group, and not a role either
        caller=("String", 12),  # 12 is a role's limit
        class_=("String", 13),
    )
    assert candidates(wide) == [("caller", "role")]
    one = profile("runs", 100, condition=("String", 1))
    assert candidates(one) == []


def test_a_column_unique_per_row_or_numeric_or_underscored_colours_nothing():
    odd = profile(
        "runs",
        20,
        condition=("String", 20),
        group_id=("Int64", 4),
        _caller=("String", 3),
    )
    assert candidates(odd) == []


def test_never_the_chart_own_axes():
    box = figure("box", x="condition", y="vaf")
    assert colour([box], RUNS)[0].column == "caller"  # not the x column, the next one fits
    both = figure("box", x="condition", y="caller")
    assert colour([both], RUNS) == []


def test_charts_that_already_encode_a_category_or_a_colour_are_left_alone():
    pie = figure("pie")
    heat = figure("imshow")
    bar = figure("bar", x="sample", y="depth")  # a sorted bar per sample is the design's
    coloured = figure(color="caller")
    assert colour([pie, heat, bar, coloured], RUNS) == []
    assert coloured["dict_kwargs"]["color"] == "caller"


def test_an_embedding_and_a_scatter_xy_take_their_colour_role():
    embedding = viz("embedding", sample_id_col="sample", dim_1_col="a", dim_2_col="b")
    xy = viz("scatter_xy", x_col="depth", y_col="vaf", label_col="sample")
    rarefaction = viz("rarefaction", sample_id_col="sample", depth_col="depth", metric_col="vaf")
    done = colour([embedding, xy, rarefaction], RUNS)
    assert embedding["config"]["color_col"] == "condition"
    assert xy["config"]["color_col"] == "condition"
    assert rarefaction["config"]["group_col"] == "condition"
    assert [d.kind for d in done] == ["embedding", "scatter_xy", "rarefaction"]


def test_a_viz_already_coloured_or_without_a_colour_role_is_left_alone():
    coloured = viz("embedding", sample_id_col="sample", color_col="caller")
    stacked = viz("stacked_bar", sample_id_col="sample", group_col=None)
    heatmap = viz("complex_heatmap", index_column="sample")
    assert flat_role(coloured) is None and flat_role(stacked) is None
    assert colour([coloured, stacked, heatmap], RUNS) == []


def test_a_bound_column_of_the_viz_is_never_its_colour():
    viz_ = viz("embedding", sample_id_col="sample", dim_1_col="condition", dim_2_col="depth")
    (done,) = colour([viz_], RUNS)
    assert done.column == "caller"


def test_a_figure_written_as_code_follows_its_kwargs():
    kwargs = {"x": "depth", "y": "vaf"}
    coded = figure()
    coded["mode"] = "code"
    coded["code_content"] = figure_code("scatter", kwargs, [], "A scatter")
    (done,) = colour([coded], RUNS)
    assert done.column == "condition"
    assert "'color': 'condition'" in coded["code_content"]
    assert coded["code_content"].count("kw = ") == 1


def test_a_figure_written_as_free_code_is_left_alone():
    free = figure()
    free["mode"] = "code"
    free["code_content"] = "fig = px.scatter(df.to_pandas(), x='depth', y='vaf')"
    assert colour([free], RUNS) == [] and "color" not in free["dict_kwargs"]


def test_a_veto_moves_to_the_next_column_and_leaves_the_chart_if_all_fail():
    scatter = figure()
    only_caller = lambda t: None if t["dict_kwargs"]["color"] == "caller" else "no"  # noqa: E731
    assert colour([scatter], RUNS, check=only_caller)[0].column == "caller"
    flat = figure()
    assert colour([flat], RUNS, check=lambda _: "never") == []
    assert "color" not in flat["dict_kwargs"]


def test_the_run_group_column_is_used_even_when_its_name_matches_no_word():
    habitat = profile(
        "runs", 48, sample=("String", 16), habitat=("String", 4), depth=("Float64", 48)
    )
    assert candidates(habitat) == []
    assert candidates(habitat, group_columns=["habitat"]) == [("habitat", "group")]
