"""Tests for the blind score functions of depictio/dev_scripts/compose_parity.py."""

from __future__ import annotations

from typing import Any

import pytest

from depictio.dev_scripts import compose_parity as cp


def _dc(tag: str, **config: Any) -> dict[str, Any]:
    return {"data_collection_tag": tag, "config": config}


def _template(*dcs: dict[str, Any]) -> dict[str, Any]:
    return {"workflows": [{"data_collections": list(dcs)}]}


def _chart(dc: str, x: str = "sample", y: str = "depth", title: str = "", **extra: Any) -> dict:
    return {
        "component_type": "figure",
        "visu_type": "bar",
        "data_collection_tag": dc,
        "dict_kwargs": {"x": x, "y": y},
        "title": title or f"{dc} {x} {y}",
        **extra,
    }


def _doc(*tabs: tuple[str, list[dict[str, Any]]]) -> dict[str, Any]:
    return {
        "main_dashboard": {"main_tab_name": "Overview", "components": []},
        "tabs": [{"title": t, "components": comps} for t, comps in tabs],
    }


def _by_tab(groups: dict[str, list[str]]) -> dict[str, Any]:
    return _doc(*((name, [_chart(dc) for dc in dcs]) for name, dcs in groups.items()))


GROUPS = {"A": ["a1", "a2", "a3"], "B": ["b1", "b2", "b3"]}


def _pairs(tags: list[str]) -> list[dict[str, Any]]:
    return [{"hand": t, "composed": t, "how": "tag"} for t in tags]


def test_adjusted_rand_index() -> None:
    assert cp.adjusted_rand_index([0, 0, 1, 1], [5, 5, 7, 7]) == pytest.approx(1.0)
    assert cp.adjusted_rand_index([0, 0, 1, 1], [0, 1, 0, 1]) < 0.1
    assert cp.adjusted_rand_index([0, 0, 0], [1, 1, 1]) == 1.0


def test_identical_grouping_scores_one() -> None:
    tabs = cp.collection_tabs(_by_tab(GROUPS))
    out = cp.grouping_agreement(tabs, tabs, _pairs(sum(GROUPS.values(), [])))
    assert out["f1"] == 1.0
    assert out["ari"] == 1.0


def test_split_and_merge_lower_the_scores() -> None:
    hand = cp.collection_tabs(_by_tab(GROUPS))
    pairs = _pairs(sum(GROUPS.values(), []))
    split = cp.collection_tabs(_by_tab({"A1": ["a1", "a2"], "A2": ["a3"], "B": ["b1", "b2", "b3"]}))
    out = cp.grouping_agreement(hand, split, pairs)
    assert out["precision"] == 1.0
    assert out["recall"] < 1.0
    assert 0 < out["f1"] < 1.0
    assert out["ari"] < 1.0
    merged = cp.collection_tabs(_by_tab({"AB": sum(GROUPS.values(), [])}))
    out = cp.grouping_agreement(hand, merged, pairs)
    assert out["recall"] == 1.0
    assert out["precision"] < 1.0


def test_collection_tabs_takes_the_tab_with_most_components_and_skips_filters() -> None:
    doc = _doc(
        ("One", [_chart("a"), {"component_type": "interactive", "data_collection_tag": "b"}]),
        ("Two", [_chart("a"), _chart("a", y="other"), _chart("b")]),
    )
    assert cp.collection_tabs(doc) == {"a": 2, "b": 2}


def test_tab_flows_name_where_hand_collections_landed() -> None:
    hand = _by_tab(GROUPS)
    comp = _by_tab({"X": ["a1", "a2"], "Y": ["a3", "b1", "b2", "b3"]})
    flows = cp.tab_flows(
        hand,
        comp,
        cp.collection_tabs(hand),
        cp.collection_tabs(comp),
        _pairs(sum(GROUPS.values(), [])),
    )
    assert flows[0] == {"hand_tab": "A", "collections": 3, "composed_tabs": {"X": 2, "Y": 1}}
    assert flows[1]["composed_tabs"] == {"Y": 3}


def test_duplicate_readings_by_columns_and_by_title() -> None:
    doc = _doc(
        (
            "T",
            [
                _chart("d", title="Depth per sample"),
                _chart("d", title="Coverage by sample"),  # same columns
                _chart("d", x="chrom", title="Per contig"),
                _chart("d", x="gene", y="n", title="depth  per Sample!"),  # same title
                _chart("d", x="other", y="thing", title="Unrelated"),
            ],
        ),
        ("U", [_chart("d", title="Depth per sample")]),  # other tab: not a duplicate
    )
    out = cp.duplicate_readings(doc)
    assert out["count"] == 2
    assert len(out["examples"]) == 1
    assert out["examples"][0]["tab"] == "T"


def test_different_color_is_not_a_duplicate() -> None:
    a, b = _chart("d", title="One"), _chart("d", title="Two")
    b["dict_kwargs"]["color"] = "caller"
    assert cp.duplicate_readings(_doc(("T", [a, b])))["count"] == 0


@pytest.mark.parametrize(
    ("title", "column", "expected"),
    [
        ("Sample count", "sample", True),
        ("Mean depth", "depth", True),
        ("Mean depth", "mean_depth", True),
        ("Depth sum", "depth", True),
        ("Average of Depth", "depth", True),
        ("Mean Depth", "meanDepth", True),
        ("Total mapped reads", "total_mapped_reads", True),
        ("Reads that map twice", "multi_mapped", False),
        ("Patients, by design", "patient", False),
        ("Samples", "sample", False),
        ("", "sample", False),
    ],
)
def test_is_mechanical_title(title: str, column: str, expected: bool) -> None:
    assert cp.is_mechanical_title(title, column) is expected


def test_mechanical_titles_fraction() -> None:
    cards = [
        {"component_type": "card", "title": "Mean depth", "column_name": "depth"},
        {"component_type": "card", "title": "Reads in the run", "column_name": "n_reads"},
    ]
    out = cp.mechanical_titles(_doc(("T", cards)))
    assert (out["cards"], out["mechanical"], out["fraction"]) == (2, 1, 0.5)


def test_thin_tabs_counts_charts_only() -> None:
    card = {"component_type": "card", "data_collection_tag": "d"}
    doc = _doc(
        ("Thin", [_chart("d"), card, card]),
        ("Fine", [_chart("d"), _chart("d", x="a")]),
        ("Empty", []),
    )
    assert cp.thin_tabs(doc) == ["Thin", "Empty"]


def test_match_by_tag_then_recipe_then_files_then_columns() -> None:
    recipe = {"source": "transformed", "transform": {"recipe": "salmon/pca.py"}}
    hand = _template(
        _dc("same"),
        _dc("hand_pca", **recipe),
        _dc(
            "hand_raw",
            scan={"scan_parameters": {"regex_config": {"pattern": r".*\.metrics\.txt$"}}},
        ),
        _dc("hand_single", scan={"scan_parameters": {"filename": "{DATA_ROOT}/x/counts.tsv"}}),
        _dc(
            "hand_cols",
            dc_specific_properties={"columns_description": {"a": "", "b": "", "c": "", "d": ""}},
        ),
        _dc("only_hand"),
    )
    comp = _template(
        _dc("same"),
        _dc("comp_pca", **recipe),
        _dc(
            "comp_raw",
            scan={
                "scan_parameters": {
                    "regex_config": {"pattern": r"^(?:qc/a\.metrics\.txt|qc/b\.metrics\.txt)$"}
                }
            },
        ),
        _dc("comp_single", scan={"scan_parameters": {"filename": "{DATA_ROOT}/x/counts.tsv"}}),
        _dc(
            "comp_cols",
            dc_specific_properties={"columns_description": {"a": "", "b": "", "c": "", "e": ""}},
        ),
        _dc("only_comp"),
    )
    out = cp.match_collections(hand, comp)
    found = {(p["hand"], p["composed"]): p["how"] for p in out["pairs"]}
    assert found == {
        ("same", "same"): "tag",
        ("hand_pca", "comp_pca"): "recipe",
        ("hand_raw", "comp_raw"): "files",
        ("hand_single", "comp_single"): "files",
        ("hand_cols", "comp_cols"): "columns",
    }
    assert out["unmatched_hand"] == ["only_hand"]
    assert out["unmatched_composed"] == ["only_comp"]
    assert (out["n_hand"], out["n_composed"]) == (6, 6)


def test_match_uses_each_collection_once() -> None:
    recipe = {"transform": {"recipe": "x.py"}}
    hand = _template(_dc("h1", **recipe), _dc("h2", **recipe))
    comp = _template(_dc("c1", **recipe))
    assert len(cp.match_collections(hand, comp)["pairs"]) == 1


def test_blind_score_is_higher_for_the_same_dashboard() -> None:
    tags = sum(GROUPS.values(), [])
    template = _template(*(_dc(t) for t in tags))
    doc = _by_tab(GROUPS)
    same = cp.blind_score(template, doc, template, doc)
    other = cp.blind_score(template, doc, template, _by_tab({"AB": tags[:2], "C": tags[2:3]}))
    assert same["grouping"]["f1"] == 1.0
    assert same["score"] > other["score"]
    assert sum(cp.BLIND_WEIGHTS.values()) == 100


# ---------------------------------------------------------------------------
# Analysis ready and coloured charts
# ---------------------------------------------------------------------------


def _viz(kind: str | None = None, config: dict[str, Any] | None = None, **extra: Any) -> dict:
    comp: dict[str, Any] = {"component_type": "advanced_viz", "data_collection_tag": "d"}
    if kind:
        comp["viz_kind"] = kind
    if config is not None:
        comp["config"] = config
    return comp | extra


def test_selection_column_follows_selection_ts() -> None:
    off = _viz("scatter_xy", {"label_col": "variant"})
    assert cp.advanced_viz_selection_column(off) is None
    on = _viz("scatter_xy", {"selection_enabled": True, "label_col": "variant"})
    assert cp.advanced_viz_selection_column(on) == "variant"
    named = _viz("scatter_xy", {"selection_enabled": True, "selection_column": "id"})
    assert cp.advanced_viz_selection_column(named) == "id"
    # no defensible fallback: the dashboard has to name the column
    manhattan = _viz("manhattan", {"selection_enabled": True})
    assert cp.advanced_viz_selection_column(manhattan) is None
    assert (
        cp.advanced_viz_selection_column(
            _viz("manhattan", {"selection_enabled": True, "selection_column": "gene"})
        )
        == "gene"
    )
    # profile falls back to its series, upset needs the name
    assert (
        cp.advanced_viz_selection_column(
            _viz("profile", {"selection_enabled": True, "series_col": "sample"})
        )
        == "sample"
    )
    assert cp.advanced_viz_selection_column(_viz("upset_plot", {"selection_enabled": True})) is None


def test_protein_kinds_select_by_default_and_ignore_a_named_column() -> None:
    assert cp.advanced_viz_selection_column(_viz("molecule_3d", {})) == "position"
    assert cp.advanced_viz_selection_column(_viz("msa", {"seq_id_col": "s"})) == "s"
    assert cp.advanced_viz_selection_column(_viz("msa", {"selection_enabled": False})) is None
    assert (
        cp.advanced_viz_selection_column(_viz("molecule_3d", {"selection_column": "x"}))
        == "position"
    )
    # a kind that never selects, even when asked to
    assert cp.advanced_viz_selection_column(_viz("ideogram", {"selection_enabled": True})) is None


def test_top_level_selection_fields_of_a_viz_join_its_config() -> None:
    comp = _viz("profile", {"series_col": "s"}, selection_enabled=True, selection_column="k")
    assert cp.advanced_viz_selection_column(comp) == "k"


def test_use_handle_supplies_the_kind_and_roles() -> None:
    assert cp._use_render("nope/nothing") is None
    renders = cp._USE_RENDERS or {}
    handle = next(h for h, (kind, _) in renders.items() if kind == "scatter_xy")
    comp = {"component_type": "advanced_viz", "use": handle, "config": {"selection_enabled": True}}
    norm = cp.normalise_component(comp)
    assert norm["viz_kind"] == "scatter_xy"
    assert norm["config"]["selection_enabled"] is True
    assert norm["config"].get("x_col")


def test_supports_selection_grouping_per_component_type() -> None:
    fig = {"component_type": "figure", "visu_type": "scatter"}
    assert not cp.supports_selection_grouping(fig)
    assert cp.supports_selection_grouping(fig | {"selection_enabled": True})
    assert not cp.supports_selection_grouping(
        {"component_type": "figure", "visu_type": "bar", "selection_enabled": True}
    )
    assert cp.supports_selection_grouping(
        {"component_type": "table", "row_selection_enabled": True}
    )
    assert not cp.supports_selection_grouping({"component_type": "table"})
    assert cp.supports_selection_grouping({"component_type": "map", "selection_enabled": True})
    assert not cp.supports_selection_grouping(
        {"component_type": "map", "selection_enabled": True, "map_type": "choropleth_map"}
    )
    assert cp.supports_selection_grouping({"component_type": "image", "image_column": "path"})
    assert cp.supports_selection_grouping({"component_type": "jbrowse", "selection_enabled": True})
    assert not cp.supports_selection_grouping({"component_type": "card"})


def test_analysis_ready_counts_data_views_only() -> None:
    doc = _doc(
        (
            "T",
            [
                _chart("a", selection_enabled=True, visu_type="scatter"),
                _chart("b"),
                {"component_type": "table", "row_selection_enabled": True},
                {"component_type": "multiqc"},
                {"component_type": "card"},
                _viz("record_card", {}),
            ],
        )
    )
    out = cp.analysis_ready(doc)
    assert (out["ready"], out["total"], out["fraction"]) == (2, 3, 0.667)


def test_colour_in_figures_by_kwargs_and_code() -> None:
    plain = _chart("a")
    assert not cp.is_coloured_chart(plain)
    assert cp.is_coloured_chart({**plain, "dict_kwargs": {"x": "s", "color": "group"}})
    assert cp.is_coloured_chart({**plain, "dict_kwargs": {"facet_col": "chrom"}})
    code = {
        **plain,
        "mode": "code",
        "code_content": "fig = px.bar(d, x='a', y='b', color='caller')",
    }
    assert cp.is_coloured_chart(code)
    literal = {**plain, "mode": "code", "code_content": "fig = px.bar(d, x='a', color='#888')"}
    assert not cp.is_coloured_chart(literal)
    marker = {**plain, "mode": "code", "code_content": "go.Bar(marker_color='red')"}
    assert not cp.is_coloured_chart(marker)
    cats = {**plain, "mode": "code", "code_content": "c = depictio_category_colors.get('t')"}
    assert cp.is_coloured_chart(cats)


def test_colour_in_advanced_viz_by_kind_and_role() -> None:
    assert cp.is_coloured_chart(_viz("upset_plot", {}))
    assert cp.is_coloured_chart(_viz("stacked_bar", {}))
    assert not cp.is_coloured_chart(_viz("scatter_xy", {"x_col": "a", "y_col": "b"}))
    assert cp.is_coloured_chart(_viz("scatter_xy", {"color_col": "caller"}))
    assert cp.is_coloured_chart(_viz("genome_view", {"category_col": "svtype"}))
    assert cp.is_coloured_chart(_viz("parallel_coordinates", {"group_col": "caller"}))
    assert not cp.is_coloured_chart(_viz("scatter_xy", {"color_col": ""}))


def test_coloured_charts_excludes_record_cards() -> None:
    doc = _doc(
        ("T", [_chart("a", dict_kwargs={"color": "g"}), _chart("b"), _viz("record_card", {})])
    )
    out = cp.coloured_charts(doc)
    assert (out["coloured"], out["total"], out["fraction"]) == (1, 2, 0.5)


def test_relative_share_is_capped_and_has_no_penalty_without_a_hand_reference() -> None:
    assert cp.relative_share(0.9, 0.3) == 1.0
    assert cp.relative_share(0.15, 0.3) == pytest.approx(0.5)
    assert cp.relative_share(0.0, 0.0) == 1.0


def test_blind_score_does_not_punish_doing_better_than_the_hand_template() -> None:
    tags = sum(GROUPS.values(), [])
    template = _template(*(_dc(t) for t in tags))
    hand = _by_tab(GROUPS)
    better = _doc(
        *(
            (
                name,
                [
                    _chart(
                        dc,
                        visu_type="scatter",
                        dict_kwargs={"x": "s", "color": "g"},
                        selection_enabled=True,
                    )
                    for dc in dcs
                ],
            )
            for name, dcs in GROUPS.items()
        )
    )
    out = cp.blind_score(template, hand, template, better)
    assert out["parts"]["analysis_ready"] == 1.0 and out["parts"]["coloured_charts"] == 1.0
    worse = cp.blind_score(template, better, template, hand)
    assert worse["parts"]["analysis_ready"] == 0.0 and worse["parts"]["coloured_charts"] == 0.0
