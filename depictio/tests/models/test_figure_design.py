"""A tab's figures are picked, annotated and described from its question (RULES 14, 17, 21)."""

from __future__ import annotations

import polars as pl
import pytest

from depictio.models.components.advanced_viz.schemas import CANONICAL_SCHEMAS
from depictio.models.dashboard_rules.figure_design import (
    _VIZ_FORMS,
    DESIGNED_KEY,
    MAX_FOLDED,
    MAX_OPEN_SECTIONS,
    CollectionProfile,
    ColumnProfile,
    design_sections,
    design_tab,
    form_of,
)

PROFILE = CollectionProfile(
    "busco",
    n_rows=12,
    columns={
        "assembly_id": ColumnProfile("String", 12),
        "complete_pct": ColumnProfile("Float64", 11),
        "lineage": ColumnProfile("String", 2),
        "empty": ColumnProfile("Float64", 0, n_null=12),
    },
)


def _bar(tag: str, y: str = "complete_pct", **extra) -> dict:
    return {
        "component_type": "figure",
        "tag": tag,
        "title": f"Bar {tag}",
        "data_collection_tag": "busco",
        "visu_type": "bar",
        "dict_kwargs": {"x": "assembly_id", "y": y},
        **extra,
    }


def _viz(tag: str, kind: str, dc: str = "busco", **config) -> dict:
    return {
        "component_type": "advanced_viz",
        "tag": tag,
        "title": f"{kind} {tag}",
        "data_collection_tag": dc,
        "viz_kind": kind,
        "config": config,
    }


def _design(components, stage="qc"):
    return design_tab(
        components,
        stage=stage,
        question="How good is each assembly?",
        profiles={"busco": PROFILE},
        tools=["BUSCO"],
    )


def test_a_bar_per_entity_is_a_qc_verdict():
    assert form_of(_bar("b"), PROFILE) == "qc_pass"
    assert form_of({**_bar("b"), "dict_kwargs": {"x": "lineage", "y": "n"}}, PROFILE) == "ranking"


def test_the_lead_bar_turns_sorted_with_the_cohort_median_dashed():
    comps = [_bar("b")]
    design = _design(comps)
    (bar,) = comps
    assert bar["mode"] == "code" and "visu_type" not in bar
    code = bar["code_content"]
    assert code.startswith("# One bar per assembly")
    assert "add_hline" in code and "median()" in code and ".sort('complete_pct')" in code
    assert bar["selection_enabled"] and bar["selection_column"] == "assembly_id"
    desc = bar["description"]
    assert desc.startswith("Does every assembly reach")
    assert "How to read:" in desc and "Lines and annotations: The line is the cohort median" in desc
    assert "not a published cut-off" in desc
    (choice,) = design.choices
    assert choice.status == "lead" and choice.annotations[0].source == "data"


def test_nothing_drawn_is_said():
    comps = [{**_bar("h"), "visu_type": "histogram", "dict_kwargs": {"x": "complete_pct"}}]
    _design(comps)
    assert "No line or cut-off is drawn" in comps[0]["description"]


def test_a_duplicate_render_and_an_empty_column_are_dropped_with_their_reason():
    comps = [_bar("a"), _bar("a2"), _bar("e", y="empty")]
    comps[1]["title"] = comps[0]["title"]
    design = _design(comps)
    reasons = {c.tag: c.reason for c in design.dropped}
    assert "same chart" in reasons["a2"] and "empty" in reasons["e"]
    assert [c["tag"] for c in comps] == ["a"]


def test_a_collection_drawn_open_gets_no_folded_second_figure():
    comps = [
        _bar("q1"),
        {**_bar("q2"), "visu_type": "histogram", "dict_kwargs": {"x": "complete_pct"}},
    ]
    design = _design([*comps, *[_bar(f"again{i}") for i in range(3)]])
    assert not [c for c in design.choices if c.status == "folded"]
    dropped = {c.tag: c.reason for c in design.choices if c.status == "dropped"}
    assert "an open section already draws this collection" in dropped.values()


def test_a_genome_view_of_a_drawn_collection_folds_rather_than_drops():
    # Three sections open on busco, then its genome view: the table cannot say
    # where the rows fall, so the view is no repeat of what the sections show.
    comps = [
        _bar("q1"),
        {**_bar("d1"), "visu_type": "histogram", "dict_kwargs": {"x": "complete_pct"}},
        _viz("c1", "stacked_bar", x_col="assembly_id"),
        _viz("g1", "genome_view", chr_col="lineage", pos_col="complete_pct"),
    ]
    design = _design(comps)
    status = {c.tag: c.status for c in design.choices}
    assert status["g1"] == "folded"
    assert "g1" in [c["tag"] for c in comps]


def test_sections_by_form_at_most_three_open_then_folded_then_dropped():
    comps = [
        _bar("q1"),
        {**_bar("d1"), "visu_type": "histogram", "dict_kwargs": {"x": "complete_pct"}},
        _viz("c1", "stacked_bar", x_col="assembly_id"),
        _viz("r1", "scatter_xy", x_col="complete_pct", y_col="complete_pct"),
        _viz("p1", "profile", x_col="complete_pct"),
        # Other collections: a collection an open section draws gets no second figure.
        *[_bar(f"extra{i}", data_collection_tag=f"other{i}") for i in range(8)],
    ]
    for i, c in enumerate(comps[5:]):
        c["title"] = f"Extra {i}"
    table = {"component_type": "table", "tag": "t", "data_collection_tag": "busco"}
    comps.append(table)
    design = _design(comps)
    opened = [s for s in design_sections(design, "teal") if not s.get("collapsed")]
    assert len(opened) == MAX_OPEN_SECTIONS
    assert opened[0]["name"] == "Per-sample QC"  # the qc stage's first form
    folded = [c for c in design.choices if c.status == "folded"]
    assert len(folded) == MAX_FOLDED
    assert design.dropped and table in comps
    assert all(len(s["description"]) <= 90 and not s["description"].endswith(".") for s in opened)


def test_a_volcano_draws_only_the_cut_off_with_a_source():
    comps = [_viz("v", "volcano", dc="de", effect_col="lfc", p_value_col="padj")]
    design = _design(comps, stage="differential")
    config = comps[0]["config"]
    assert config["significance_threshold"] == 0.05 and config["effect_threshold"] == 0.0
    assert "Benjamini" in design.kept[0].annotations[0].source
    assert "Source: a 5% false discovery rate" in comps[0]["description"]


def test_two_readings_of_one_measure_get_their_diagonal():
    comps = [_viz("s", "scatter_xy", dc="calls", x_col="vaf_caller_a", y_col="vaf_caller_b")]
    _design(comps, stage="benchmarking")
    assert comps[0]["config"]["reference_line"] == "diagonal"


def test_the_generated_code_runs_in_the_figure_sandbox():
    executor_mod = pytest.importorskip("depictio.api.v1.services.figure.code_executor")
    groups = pytest.importorskip("depictio.api.v1.services.figure.groups")
    comps = [_bar("b")]
    _design(comps)
    frame = pl.DataFrame(
        {"assembly_id": ["a", "b", "c"], "complete_pct": [91.0, 99.0, 95.5], "lineage": ["x"] * 3}
    )
    ok, fig, message = executor_mod.SimpleCodeExecutor().execute_code(
        comps[0]["code_content"], frame, groups.code_group_globals()
    )
    assert ok, message
    assert [t.type for t in fig.data] == ["bar"]
    assert list(fig.data[0].x) == ["a", "c", "b"]  # sorted by the measure
    assert fig.layout.shapes  # the median line


def test_every_viz_kind_of_the_schemas_has_a_form():
    missing = [k for k in CANONICAL_SCHEMAS if k not in _VIZ_FORMS]
    assert missing == []


def test_preferred_tags_sort_before_the_rules_score():
    comps = [_bar("q1"), _viz("r1", "scatter_xy", x_col="complete_pct", y_col="complete_pct")]
    design = _design(comps)
    assert design.kept[0].tag == "q1"  # the qc stage asks for a verdict per sample first
    comps = [_bar("q1"), _viz("r1", "scatter_xy", x_col="complete_pct", y_col="complete_pct")]
    design = design_tab(
        comps,
        stage="qc",
        question="How good is each assembly?",
        profiles={"busco": PROFILE},
        preferred=["r1", "q1"],
    )
    lead = design.choices[0]
    assert lead.tag == "r1" and lead.status == "lead" and lead.form == "relation"


def test_a_designed_tile_keeps_its_form_its_marks_and_who_decided():
    tile = _viz("d1", "scatter_xy", x_col="complete_pct", y_col="complete_pct")
    tile[DESIGNED_KEY] = {
        "form": "distribution",
        "interest": "Shows the spread.",
        "annotations": [{"kind": "line", "value": "a published cut-off", "source": "doi:10.1/x"}],
        "decided_by": "jev",
        "confidence": 0.9,
    }
    design = _design([tile])
    (choice,) = design.choices
    assert choice.form == "distribution" and choice.section == "Distributions"
    assert choice.reason == "Shows the spread." and (choice.decided_by, choice.confidence) == (
        "jev",
        0.9,
    )
    assert [(a.kind, a.source) for a in choice.annotations] == [("line", "doi:10.1/x")]
    assert "from doi:10.1/x" in tile["description"]
    # The agent named its marks: the rules add none of their own (no diagonal here).
    assert "reference_line" not in tile["config"]


def test_a_stacked_bar_with_several_rows_per_entity_keeps_its_parts():
    # idxstats: one row per sample and contig, coloured by contig class. Turning
    # it into one sorted bar per sample stacked every contig and lost the class.
    profile = CollectionProfile(
        "busco",
        n_rows=24,
        columns={
            "assembly_id": ColumnProfile("String", 12),
            "complete_pct": ColumnProfile("Float64", 20),
            "lineage": ColumnProfile("String", 2),
        },
    )
    bar = {
        **_bar("b"),
        "dict_kwargs": {"x": "assembly_id", "y": "complete_pct", "color": "lineage"},
    }
    comps = [bar]
    design_tab(
        comps,
        stage="qc",
        question="How good is each assembly?",
        profiles={"busco": profile},
        tools=["BUSCO"],
    )
    assert comps[0].get("visu_type") == "bar" and "code_content" not in comps[0]
    assert comps[0]["dict_kwargs"]["color"] == "lineage"


def test_a_bar_coloured_by_another_column_is_not_rewritten():
    bar = {
        **_bar("b"),
        "dict_kwargs": {"x": "assembly_id", "y": "complete_pct", "color": "lineage"},
    }
    comps = [bar]
    _design(comps)
    assert "code_content" not in comps[0]


def test_a_subject_tab_leads_with_its_form_and_shows_each_collection_once_first():
    from depictio.models.dashboard_rules.figure_design import FORM_SECTIONS, design_tab

    tiles = [
        {
            "tag": "scatter",
            "component_type": "figure",
            "visu_type": "scatter",
            "data_collection_tag": "calls",
            "dict_kwargs": {"x": "qual", "y": "depth"},
        },
        {
            "tag": "manhattan",
            "component_type": "advanced_viz",
            "viz_kind": "manhattan",
            "data_collection_tag": "calls",
            "config": {},
        },
        {
            "tag": "genome-view",
            "component_type": "advanced_viz",
            "viz_kind": "genome_view",
            "data_collection_tag": "calls",
            "config": {},
        },
        {
            "tag": "oncoplot",
            "component_type": "advanced_viz",
            "viz_kind": "oncoplot",
            "data_collection_tag": "drivers",
            "config": {},
        },
    ]
    design = design_tab(tiles, stage="variants", question="Where?", profiles={}, subject="genome")
    genome = [c["tag"] for c in tiles if c.get("section") == FORM_SECTIONS["genome"]]
    assert genome == ["manhattan", "oncoplot"]
    assert [c.tag for c in design.choices if c.status == "lead"] == ["manhattan"]


def test_a_subject_tab_leads_with_its_form_even_when_a_designer_ranks_a_bar_first():
    from depictio.models.dashboard_rules.figure_design import design_tab

    tiles = [
        {
            "tag": "bars",
            "component_type": "figure",
            "visu_type": "bar",
            "data_collection_tag": "calls",
            "dict_kwargs": {"x": "fusion", "y": "reads"},
        },
        {
            "tag": "dots",
            "component_type": "advanced_viz",
            "viz_kind": "dot_plot",
            "data_collection_tag": "calls",
            "config": {},
        },
    ]
    design = design_tab(
        tiles,
        stage="fusions",
        question="Agree?",
        profiles={},
        preferred=["bars"],
        subject="concordance",
    )
    assert [c.tag for c in design.choices if c.status == "lead"] == ["dots"]
