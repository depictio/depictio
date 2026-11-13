"""A tab's figures are picked, annotated and described from its question (RULES 14, 17, 21)."""

from __future__ import annotations

import polars as pl
import pytest

from depictio.models.components.advanced_viz.catalog import CatalogMark, MarkSource
from depictio.models.components.advanced_viz.schemas import CANONICAL_SCHEMAS
from depictio.models.dashboard_rules.figure_design import (
    _VIZ_FORMS,
    CATALOG_MARKS_KEY,
    DESIGNED_KEY,
    MAX_FOLDED,
    MAX_OPEN_SECTIONS,
    READING_KEY,
    CollectionProfile,
    ColumnProfile,
    apply_catalog_marks,
    design_sections,
    design_tab,
    form_of,
    substance_problem,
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
    assert "How to read:" in desc and "Lines and annotations:\n- the cohort median of" in desc
    assert "not a published cut-off" in desc
    (choice,) = design.choices
    assert choice.status == "lead" and choice.annotations[0].source == "data"


def test_nothing_drawn_is_said():
    # A pie draws no reference; a histogram now carries its median (see below).
    comps = [
        {
            **_bar("h"),
            "visu_type": "pie",
            "dict_kwargs": {"names": "lineage", "values": "complete_pct"},
        }
    ]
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
        *[_bar(f"extra{i}", y=f"measure{i}", data_collection_tag=f"other{i}") for i in range(8)],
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
    # No group: one bar trace per side of the median, the bars sorted by the measure.
    assert [t.type for t in fig.data] == ["bar", "bar"]
    by_side = {t.name: list(t.x) for t in fig.data}
    assert by_side == {
        "at or below the cohort median": ["a", "c"],
        "above the cohort median": ["b"],
    }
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
    assert "Source: doi:10.1/x" in tile["description"]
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


# ---------------------------------------------------------------------------
# Marks the catalog declares, and the rules' labelled ones
# ---------------------------------------------------------------------------

_DOC = "https://example.org/tool/docs#cutoff"


def _mark(**kw) -> CatalogMark:
    return CatalogMark(
        **{
            "kind": "line",
            "value": "the tool's floor of 90",
            "source": MarkSource(type="tool_default", cite="Tool manual", url=_DOC),
            "axis": "y",
            "at": 90.0,
            **kw,
        }
    )


def test_a_catalog_figure_mark_becomes_code_with_its_line_and_its_source():
    comp = _bar("m")
    comp["visu_type"], comp["dict_kwargs"] = "box", {"y": "complete_pct"}
    apply_catalog_marks(comp, [_mark()])
    assert comp["mode"] == "code" and "px.box(df.to_pandas(), **kw)" in comp["code_content"]
    assert (
        "fig.add_hline(y=90.0" in comp["code_content"]
        and "depictio_group_kwargs" in comp["code_content"]
    )
    assert comp[CATALOG_MARKS_KEY][0]["source"] == f"Tool manual ({_DOC})"
    comp[READING_KEY] = {"text": "Points under the floor fail.", "url": "https://example.org/tool"}
    _design([comp])
    desc = comp["description"]
    assert "How to read: Points under the floor fail." in desc
    assert (
        f"- **90** on complete pct (line): the tool's floor of 90. Source: [Tool manual]({_DOC})"
        in desc
    )
    assert "not a published cut-off" not in desc
    assert desc.rstrip().endswith(f"Tool manual ({_DOC}), https://example.org/tool")
    assert "add_hline" in comp["code_content"] and "median" not in comp["code_content"]


def test_a_code_figure_gets_the_catalog_band_appended_and_a_pie_none():
    comp = {**_bar("c"), "mode": "code", "code_content": "fig = px.bar(df.to_pandas())"}
    comp.pop("visu_type"), comp.pop("dict_kwargs")
    apply_catalog_marks(comp, [_mark(kind="band", at=80.0, to=90.0, axis="x")])
    assert (
        comp["code_content"].startswith("fig = px.bar")
        and "add_vrect(x0=80.0, x1=90.0" in comp["code_content"]
    )
    pie = {
        **_bar("p"),
        "visu_type": "pie",
        "dict_kwargs": {"names": "lineage", "values": "complete_pct"},
    }
    apply_catalog_marks(pie, [_mark()])
    assert pie.get("mode") != "code" and CATALOG_MARKS_KEY not in pie  # not drawn, so not described


def test_an_advanced_viz_catalog_mark_lands_in_its_config_and_is_described():
    comp = _viz("m", "manhattan", dc="busco", score_col="complete_pct", score_threshold=7.3)
    apply_catalog_marks(comp, [_mark(set={"score_threshold": 7.3}, axis=None, at=None)])
    assert comp["config"]["score_threshold"] == 7.3
    _design([comp], stage="other")
    assert "95th percentile" not in comp["description"]
    assert "- **7.3** on complete pct (line): the tool's floor of 90." in comp["description"]


def test_a_mark_appended_raw_before_the_design_is_drawn_and_described():
    comp = _viz("m", "scatter_xy", x_col="complete_pct", y_col="complete_pct")
    comp[CATALOG_MARKS_KEY] = [
        _mark(
            set={"reference_line": "horizontal", "reference_value": 5.0}, axis=None, at=None
        ).model_dump()
    ]
    _design([comp], stage="benchmarking")
    assert comp["config"]["reference_value"] == 5.0
    assert comp[CATALOG_MARKS_KEY][0]["source"] == f"Tool manual ({_DOC})"
    assert f"Source: [Tool manual]({_DOC})" in comp["description"]
    # The line is named by the column it crosses, never by its config keys.
    assert "- **5** on complete pct (line)" in comp["description"]
    assert "reference value" not in comp["description"]


def test_the_manhattan_p95_is_declared_as_a_data_threshold():
    comp = _viz("m", "manhattan", dc="busco", score_col="complete_pct", score_threshold=7.3)
    design = _design([comp], stage="other")
    (mark,) = design.kept[0].annotations
    assert (mark.kind, mark.source) == ("threshold", "data")
    assert mark.value == "95th percentile of complete pct in this run"
    assert "No line or cut-off is drawn" not in comp["description"]
    assert "the run defines it, not a published cut-off" in comp["description"]


def test_a_histogram_and_a_box_get_their_median_labelled_data():
    hist = {**_bar("h"), "visu_type": "histogram", "dict_kwargs": {"x": "complete_pct"}}
    box = {**_bar("b"), "title": "Box", "visu_type": "box", "dict_kwargs": {"y": "complete_pct"}}
    _design([hist, box])
    assert hist["mode"] == "code" and "fig.add_vline(x=med_0" in hist["code_content"]
    assert "fig.add_hline(y=med_0" in box["code_content"]
    assert (
        "- the median of complete pct (line): the run defines it, not a published cut-off."
        in hist["description"]
    )


def test_a_scatter_of_two_measures_gets_median_crosshairs_from_ten_rows():
    scatter = {
        **_bar("s"),
        "visu_type": "scatter",
        "dict_kwargs": {"x": "complete_pct", "y": "n_contigs"},
    }
    profile = CollectionProfile(
        "busco",
        n_rows=12,
        columns={
            "complete_pct": ColumnProfile("Float64", 11),
            "n_contigs": ColumnProfile("Float64", 11),
        },
    )
    design = design_tab(
        [scatter], stage="benchmarking", question="q", profiles={"busco": profile}, tools=["BUSCO"]
    )
    assert scatter["code_content"].count("fig.add_") == 2
    assert [a.source for a in design.kept[0].annotations] == ["data", "data"]


def test_the_fdr_cut_off_cites_benjamini_hochberg_and_cnv_defaults_are_not_called_published():
    de = _viz("e", "enrichment", dc="de")
    cnv = _viz("c", "cnv_profile", dc="cn")
    design = _design([de], stage="differential")
    assert "Benjamini" in design.kept[0].annotations[0].source
    design = _design([cnv], stage="other")
    (mark,) = design.kept[0].annotations
    assert mark.source == "the viewer's default display cut-off, not a published one"
    assert "Source: BUSCO." in cnv["description"]


def test_the_source_line_ends_with_the_documentation_url():
    comp = _bar("u")
    comp[READING_KEY] = {"text": None, "url": "https://example.org/busco"}
    _design([comp])
    assert comp["description"].rstrip().endswith("Source: BUSCO, https://example.org/busco")
    assert "bars well below the dashed median" in comp["description"]  # the form's sentence


def test_a_doc_url_a_mark_already_cites_is_not_repeated():
    comp = _bar("u")
    apply_catalog_marks(comp, [_mark()])
    comp[READING_KEY] = {"text": None, "url": _DOC}
    _design([comp])
    source = comp["description"].rstrip().rsplit("Source: ", 1)[1]
    assert source == f"Tool manual ({_DOC})"


def test_a_cite_that_is_its_own_url_is_said_once():
    comp = _bar("u")
    apply_catalog_marks(comp, [_mark(source=MarkSource(type="literature", cite=_DOC, url=_DOC))])
    _design([comp])
    assert f"{_DOC} ({_DOC})" not in comp["description"]


def test_the_generated_mark_code_runs_in_the_figure_sandbox():
    executor_mod = pytest.importorskip("depictio.api.v1.services.figure.code_executor")
    groups = pytest.importorskip("depictio.api.v1.services.figure.groups")
    frame = pl.DataFrame(
        {"complete_pct": [91.0, 99.0, 95.5, 90.0], "n_contigs": [3.0, 1.0, 2.0, 5.0]}
    )
    hist = {**_bar("h"), "visu_type": "histogram", "dict_kwargs": {"x": "complete_pct"}}
    scatter = {
        **_bar("s"),
        "visu_type": "scatter",
        "dict_kwargs": {"x": "complete_pct", "y": "n_contigs"},
    }
    banded = {**_bar("b"), "visu_type": "box", "dict_kwargs": {"y": "complete_pct"}}
    diag = {
        **_bar("d"),
        "visu_type": "scatter",
        "dict_kwargs": {"x": "complete_pct", "y": "n_contigs"},
    }
    apply_catalog_marks(
        banded, [_mark(), _mark(kind="band", at=80.0, to=90.0, value="the tool's warn band")]
    )
    apply_catalog_marks(diag, [_mark(kind="diagonal", axis=None, at=None, value="the identity")])
    profile = CollectionProfile(
        "busco",
        n_rows=12,
        columns={
            "complete_pct": ColumnProfile("Float64", 11),
            "n_contigs": ColumnProfile("Float64", 11),
        },
    )
    design_tab([hist], stage="qc", question="q", profiles={"busco": profile})
    design_tab([scatter], stage="benchmarking", question="q", profiles={"busco": profile})
    for comp, n_shapes in ((hist, 1), (scatter, 2), (banded, 2), (diag, 1)):
        ok, fig, message = executor_mod.SimpleCodeExecutor().execute_code(
            comp["code_content"], frame, groups.code_group_globals()
        )
        assert ok, f"{comp['tag']}: {message}"
        assert len(fig.layout.shapes) == n_shapes, comp["tag"]


# ---------------------------------------------------------------------------
# The marks, one list item each
# ---------------------------------------------------------------------------


def _lines(description: str) -> list[str]:
    block = description.split("Lines and annotations:", 1)[1].split("\n\n", 1)[0]
    return [line for line in block.split("\n") if line.strip()]


def test_the_marks_are_a_list_with_one_line_per_mark():
    comp = _bar("m")
    comp["visu_type"], comp["dict_kwargs"] = "box", {"y": "complete_pct"}
    apply_catalog_marks(
        comp, [_mark(), _mark(kind="band", at=80.0, to=90.0, value="the tool's warn band")]
    )
    _design([comp])
    lines = _lines(comp["description"])
    assert len(lines) == 2 and all(line.startswith("- ") for line in lines)
    assert "(line)" in lines[0] and "(band)" in lines[1]


def test_the_bold_value_is_the_marks_own_number_and_its_axis_is_named():
    comp = _bar("m")
    comp["visu_type"], comp["dict_kwargs"] = "box", {"y": "complete_pct"}
    apply_catalog_marks(comp, [_mark(at=0.85, value="the tool's floor")])
    _design([comp])
    (line,) = _lines(comp["description"])
    assert line.startswith("- **0.85** on complete pct (line): the tool's floor.")


def test_a_band_is_bold_from_its_low_to_its_high_end():
    comp = _bar("m")
    comp["visu_type"], comp["dict_kwargs"] = "box", {"y": "complete_pct"}
    apply_catalog_marks(comp, [_mark(kind="band", at=2.0, to=2.1, value="the warn band")])
    _design([comp])
    (line,) = _lines(comp["description"])
    assert line.startswith("- **2-2.1** on complete pct (band)")


def test_the_numbers_of_a_mark_without_one_are_bolded_in_its_text():
    comp = _viz("m", "volcano", dc="busco")
    comp[DESIGNED_KEY] = {
        "form": "differential",
        "annotations": [
            {
                "kind": "threshold",
                "value": "adjusted p 0.05 and a 20% change, 2.0-2.1 fold, in log2 space",
                "source": "data",
            }
        ],
    }
    _design([comp], stage="other")
    (line,) = _lines(comp["description"])
    assert line.startswith(
        "- adjusted p **0.05** and a **20%** change, **2.0-2.1** fold, in log2 space (threshold)"
    )


def test_a_cited_source_is_a_markdown_link_and_a_url_cite_is_said_once():
    comp = _bar("m")
    comp["visu_type"], comp["dict_kwargs"] = "box", {"y": "complete_pct"}
    apply_catalog_marks(comp, [_mark()])
    _design([comp])
    assert _lines(comp["description"])[0].endswith(f"Source: [Tool manual]({_DOC})")

    bare = _bar("u")
    bare["visu_type"], bare["dict_kwargs"] = "box", {"y": "complete_pct"}
    apply_catalog_marks(bare, [_mark(source=MarkSource(type="literature", cite=_DOC, url=_DOC))])
    _design([bare])
    assert _lines(bare["description"])[0].endswith(f"Source: [{_DOC}]({_DOC})")
    assert f"{_DOC} ({_DOC})" not in bare["description"]


def test_a_rule_mark_names_the_run_as_its_source():
    comp = _bar("h")
    comp["visu_type"], comp["dict_kwargs"] = "histogram", {"x": "complete_pct"}
    _design([comp])
    (line,) = _lines(comp["description"])
    assert line.endswith("Source: this run's data")


# ---------------------------------------------------------------------------
# What the design sets aside
# ---------------------------------------------------------------------------


def test_the_charts_the_placement_leaves_out_are_kept_as_set_aside_definitions():
    comps = [
        _bar("q1"),
        *[_bar(f"extra{i}", y=f"measure{i}", data_collection_tag=f"other{i}") for i in range(8)],
        {"component_type": "text", "tag": "intro", "title": "Intro"},
    ]
    for i, c in enumerate(comps[1:-1]):
        c["title"], c["section"] = f"Extra {i}", "Somewhere"
    design = _design(comps)
    dropped = [c.tag for c in design.dropped]
    assert dropped and [c["tag"] for c in design.set_aside] == dropped
    assert all("section" not in c for c in design.set_aside)
    assert not {c["tag"] for c in comps} & set(dropped) and "intro" in {c["tag"] for c in comps}


def test_a_chart_the_data_cannot_draw_is_not_set_aside():
    comps = [_bar("keep"), _bar("empty", y="empty")]
    design = _design(comps)
    assert [c.tag for c in design.dropped] == ["empty"]
    assert design.set_aside == []


# --- Verdict colour of the sorted bar, and kinds that need several samples -------------------


def _run_bar_code(code: str, frame: pl.DataFrame, group_by: list[str] | None = None):
    import plotly.express as px

    scope = {
        "df": frame,
        "pl": pl,
        "px": px,
        "depictio_group_by": group_by or [],
        "depictio_group_kwargs": {},
        "depictio_category_colors": {},
    }
    exec(code, scope)  # noqa: S102 - the code under test, run as the runtime does
    return scope["fig"]


def _sorted_bar_figure_code(group: str | None = None) -> str:
    comps = [_bar("b")]
    profile = CollectionProfile(
        "busco",
        n_rows=12,
        columns=PROFILE.columns,
        group_column=group,
    )
    design_tab(comps, stage="qc", question="q", profiles={"busco": profile}, tools=["BUSCO"])
    return comps[0]["code_content"]


def test_a_sorted_bar_without_a_group_is_coloured_by_its_side_of_the_median():
    code = _sorted_bar_figure_code()
    frame = pl.DataFrame(
        {"assembly_id": ["a", "b", "c", "d", "e"], "complete_pct": [10.0, 20.0, 30.0, 40.0, 50.0]}
    )
    fig = _run_bar_code(code, frame)
    names = {t.name for t in fig.data}
    assert names == {"above the cohort median", "at or below the cohort median"}
    assert fig.layout.legend.title.text == "vs cohort median"
    by_name = {t.name: list(t.x) for t in fig.data}
    assert by_name["above the cohort median"] == ["d", "e"]
    assert by_name["at or below the cohort median"] == ["a", "b", "c"]
    assert fig.layout.shapes and fig.layout.shapes[0].y0 == 30.0
    assert "#" not in "\n".join(  # no hard-coded hex colour in the code lines
        line for line in code.splitlines() if not line.startswith("#")
    )


def test_a_sorted_bar_with_a_group_keeps_the_group_colour():
    code = _sorted_bar_figure_code(group="lineage")
    frame = pl.DataFrame(
        {
            "assembly_id": ["a", "b", "c", "d"],
            "complete_pct": [10.0, 20.0, 30.0, 40.0],
            "lineage": ["x", "x", "y", "y"],
        }
    )
    fig = _run_bar_code(code, frame)
    assert {t.name for t in fig.data} == {"x", "y"}
    # A group at render time (the dashboard's) wins over the side-of-median colour as well.
    plain = _sorted_bar_figure_code()
    grouped = frame.rename({"lineage": "__depictio_group__"})
    fig = _run_bar_code(plain, grouped, group_by=["__depictio_group__"])
    assert {t.name for t in fig.data} == {"x", "y"}


def test_the_description_says_how_an_ungrouped_bar_is_coloured():
    comps = [_bar("b")]
    _design(comps)
    desc = comps[0]["description"]
    assert "coloured by its side of the cohort median" in desc
    assert "—" not in desc


ONE_SAMPLE = CollectionProfile(
    "variants",
    n_rows=40,
    columns={
        "sample_id": ColumnProfile("String", 1),
        "gene": ColumnProfile("String", 30),
        "mutation_type": ColumnProfile("String", 4),
    },
    sample_column="sample_id",
)
TWO_SAMPLES = CollectionProfile(
    "variants",
    n_rows=40,
    columns={**ONE_SAMPLE.columns, "sample_id": ColumnProfile("String", 2)},
    sample_column="sample_id",
)


def _oncoplot() -> dict:
    return _viz(
        "onco",
        "oncoplot",
        dc="variants",
        sample_id_col="sample_id",
        gene_col="gene",
        mutation_type_col="mutation_type",
    )


def test_an_oncoplot_of_one_sample_is_dropped_and_not_set_aside():
    comps = [_oncoplot()]
    design = design_tab(
        comps, stage="qc", question="q", profiles={"variants": ONE_SAMPLE}, tools=[]
    )
    (choice,) = design.choices
    assert choice.status == "dropped"
    assert choice.reason == "one sample: an oncoplot reads across samples"
    assert design.set_aside == [] and comps == []


def test_an_oncoplot_of_two_samples_is_kept():
    comps = [_oncoplot()]
    design = design_tab(
        comps, stage="qc", question="q", profiles={"variants": TWO_SAMPLES}, tools=[]
    )
    assert [c.status for c in design.choices] == ["lead"]
    assert len(comps) == 1


def test_a_heatmap_reads_across_samples_only_when_its_rows_are_the_samples():
    heat = _viz("h", "complex_heatmap", dc="variants", index_column="sample_id")
    genes = _viz("g", "complex_heatmap", dc="variants", index_column="gene")
    assert (
        substance_problem(heat, ONE_SAMPLE) == "one sample: a complex heatmap reads across samples"
    )
    assert substance_problem(heat, TWO_SAMPLES) is None
    assert substance_problem(genes, ONE_SAMPLE) is None


def test_description_names_the_colour_the_tile_draws() -> None:
    """A tile recoloured by a revision is described with its colour, never the collection's group."""
    from depictio.models.dashboard_rules.figure_design import describe

    profile = CollectionProfile(
        "variants",
        n_rows=40,
        columns={
            "purple_af": ColumnProfile("Float64", 40),
            "variant_type": ColumnProfile("String", 3),
            "tier": ColumnProfile("String", 4),
        },
        group_column="variant_type",
    )
    hist = {
        "component_type": "figure",
        "title": "Allele fraction",
        "visu_type": "histogram",
        "dict_kwargs": {"x": "purple_af", "color": "tier"},
    }
    text = describe(hist, "distribution", [], ["PURPLE"], profile)
    assert "coloured by tier" in text
    assert "variant type" not in text

    plain = {**hist, "dict_kwargs": {"x": "purple_af"}}
    assert "coloured by" not in describe(plain, "distribution", [], ["PURPLE"], profile)


# ---------------------------------------------------------------------------
# One reading once: the same chart of the same measures from two collections
# ---------------------------------------------------------------------------


def _calls_profiles(rows_a: int, rows_b: int, cols_b: int = 3):
    def profile(tag: str, n: int, extra: int):
        columns = {
            "sample_id": ColumnProfile("String", n),
            "n_variants": ColumnProfile("Int64", n),
            "caller": ColumnProfile("String", 2),
        }
        columns.update({f"c{i}": ColumnProfile("Float64", n) for i in range(extra)})
        return CollectionProfile(tag, n_rows=n, columns=columns)

    return {
        "calls_a": profile("calls_a", rows_a, 0),
        "calls_b": profile("calls_b", rows_b, cols_b - 3),
    }


def _variants_bar(tag: str, dc: str, x: str = "sample_id", y: str = "n_variants", title=None):
    return {
        "component_type": "figure",
        "tag": tag,
        "title": title or f"Variants per sample ({dc})",
        "data_collection_tag": dc,
        "visu_type": "bar",
        "dict_kwargs": {"x": x, "y": y},
    }


def _design_calls(comps, profiles):
    return design_tab(comps, stage="variants", question="What was called?", profiles=profiles)


def test_the_same_reading_from_two_collections_keeps_the_one_with_more_rows():
    comps = [_variants_bar("a", "calls_a"), _variants_bar("b", "calls_b")]
    design = _design_calls(comps, _calls_profiles(rows_a=10, rows_b=40))
    assert [c["tag"] for c in comps] == ["b"]
    reasons = {c.tag: c.reason for c in design.dropped}
    assert "same reading" in reasons["a"] and "calls_b" in reasons["a"]


def test_equal_rows_fall_back_to_more_columns_then_to_the_first():
    comps = [_variants_bar("a", "calls_a"), _variants_bar("b", "calls_b")]
    _design_calls(comps, _calls_profiles(rows_a=10, rows_b=10, cols_b=5))
    assert [c["tag"] for c in comps] == ["b"]
    comps = [_variants_bar("a", "calls_a"), _variants_bar("b", "calls_b")]
    design = _design_calls(comps, _calls_profiles(rows_a=10, rows_b=10))
    assert [c["tag"] for c in comps] == ["a"]
    assert "listed first" in {c.tag: c.reason for c in design.dropped}["b"]


def test_sample_spellings_and_underscores_are_one_column():
    comps = [
        _variants_bar("a", "calls_a", x="sample_id", y="n_variants", title="Variants per sample"),
        _variants_bar("b", "calls_b", x="sampleId", y="nVariants", title="Variants by sample"),
    ]
    _design_calls(comps, {})
    assert [c["tag"] for c in comps] == ["a"]


def test_the_same_axes_under_different_subjects_are_two_readings():
    """Gene and transcript counts per sample bind the same columns and read two things."""
    comps = [
        _variants_bar("a", "calls_a", x="sample", y="count", title="Gene counts per sample"),
        _variants_bar("b", "calls_b", x="sample", y="count", title="Transcript counts per sample"),
    ]
    _design_calls(comps, {})
    assert [c["tag"] for c in comps] == ["a", "b"]


def test_the_same_title_is_the_same_reading_whatever_the_columns():
    comps = [
        _variants_bar("a", "calls_a", y="n_variants", title="Variants per sample"),
        _variants_bar("b", "calls_b", y="n_snvs", title="variants  per Sample!"),
    ]
    _design_calls(comps, {})
    assert [c["tag"] for c in comps] == ["a"]


def test_other_columns_or_another_chart_type_are_another_reading():
    other_measure = _variants_bar("b", "calls_b", y="n_indels", title="Indels per sample")
    other_chart = {**_variants_bar("c", "calls_b", title="Variants as spread"), "visu_type": "box"}
    comps = [_variants_bar("a", "calls_a"), other_measure, other_chart]
    _design_calls(comps, {})
    assert {c["tag"] for c in comps} == {"a", "b", "c"}


def test_a_dropped_twin_stays_available_as_a_set_aside_definition():
    comps = [_variants_bar("a", "calls_a"), _variants_bar("b", "calls_b")]
    design = _design_calls(comps, _calls_profiles(rows_a=10, rows_b=40))
    assert [c["tag"] for c in design.set_aside] == ["a"]
