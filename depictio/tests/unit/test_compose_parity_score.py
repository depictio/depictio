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
