"""The skeleton of a composed dashboard: Overview and child-tab chrome from plain inputs."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from depictio.models.dashboard_rules import lint_dashboard
from depictio.models.dashboard_rules.skeleton import (
    DATA_QC,
    MAX_SUBTITLE_WORDS,
    STAGE_CHECKS,
    STAGE_QUESTIONS,
    CollectionInfo,
    HeadlineCard,
    RunInfo,
    SampleInfo,
    TabInfo,
    ToolInfo,
    apply_child_chrome,
    assign_groups,
    assign_hues,
    build_overview,
    card_caption,
    default_intro,
    default_subtitle,
    is_thin_scatter,
    pick_cards,
    short_text,
    strip_size,
)
from depictio.models.dashboard_rules.slots import SlotSet, apply_slot, read_slot
from depictio.models.models.dashboards import DashboardDataLite

STAGE_HUES = {"qc": "teal", "alignment": "blue", "taxonomy": "green", "differential": "orange"}


class Tagger:
    def __init__(self) -> None:
        self.seen: set[str] = set()

    def __call__(self, base: str) -> str:
        tag, n = base.replace("_", "-"), 2
        root = tag
        while tag in self.seen:
            tag, n = f"{root}-{n}", n + 1
        self.seen.add(tag)
        return tag


def _comp(tagger: Tagger, base: str, ctype: str, **fields: Any) -> dict[str, Any]:
    tag = tagger(base)
    return {
        "component_type": ctype,
        "tag": tag,
        "index": hashlib.sha1(tag.encode()).hexdigest()[:16],
        **fields,
    }


def _card(tagger: Tagger, dc: str, column: str, section: str, **extra: Any) -> dict[str, Any]:
    return _comp(
        tagger,
        f"{dc}-{column}",
        "card",
        workflow_tag="demo",
        data_collection_tag=dc,
        section=section,
        title=f"Median {column}",
        column_name=column,
        column_type="float64",
        aggregation="median",
        **extra,
    )


def _tab(tagger: Tagger, title: str, stage: str, n_cards: int, kind: str = "stage"):
    """A composer-shaped child tab dict and its TabInfo."""
    dc = f"{title.lower().replace(' ', '_')}_table"
    cards = [
        _card(tagger, dc, f"metric_{i}", "Tool", secondary_layout="box_plot")
        for i in range(n_cards)
    ]
    figure = _comp(
        tagger,
        f"{dc}-figure",
        "figure",
        workflow_tag="demo",
        data_collection_tag=dc,
        section="Tool",
        title=f"{title} per sample",
        visu_type="bar",
        dict_kwargs={"x": "sample", "y": "metric_0"},
    )
    table = _comp(
        tagger,
        f"{dc}-table",
        "table",
        workflow_tag="demo",
        data_collection_tag=dc,
        section="Tables",
        title=f"{title} rows",
    )
    flt = _comp(
        tagger,
        f"{dc}-filter",
        "interactive",
        workflow_tag="demo",
        data_collection_tag=dc,
        section=f"{title} filters",
        interactive_component_type="MultiSelect",
        column_name="batch",
        column_type="object",
    )
    doc = {
        "title": title,
        "tab_icon": "mdi:check-decagram",
        "tab_icon_color": "gray",
        "grid_sections": [
            {"name": "Tool", "icon": "mdi:chart-bar", "color": "x", "description": "One tool"},
            {"name": "Tables", "icon": "mdi:table", "color": "x", "collapsed": True},
        ],
        "filter_sections": [{"name": f"{title} filters", "icon": "mdi:filter-variant"}],
        "components": [*cards, figure, table, flt],
    }
    info = TabInfo(
        title=title,
        stage=stage,
        kind=kind,
        tools=[ToolInfo("Tool", "A demo tool", "https://example.org/tool")],
        collections=[
            CollectionInfo(
                dc, {"sample": "object", "batch": "object", "metric_0": "float64"}, "d", 40
            )
        ],
        icon="mdi:check-decagram",
    )
    return doc, info, {c["tag"] for c in cards[:2]}


def _family(group: bool = True, specs=None, second_section: bool = False):
    tagger = Tagger()
    specs = specs or [
        ("Quality control", "qc", 5),
        ("Alignment", "alignment", 4),
        ("Taxa", "taxonomy", 2),
    ]
    docs, infos, headline = [], [], {}
    for title, stage, n in specs:
        doc, info, tags = _tab(tagger, title, stage, n)
        if second_section:
            dc = f"{title.lower().replace(' ', '_')}_table"
            doc["grid_sections"].insert(1, {"name": "Spread", "icon": "x", "color": "x"})
            doc["components"].append(
                _comp(
                    tagger,
                    f"{dc}-box",
                    "figure",
                    workflow_tag="demo",
                    data_collection_tag=dc,
                    section="Spread",
                    title=f"{title} spread",
                    visu_type="box",
                    dict_kwargs={"y": "metric_1"},
                )
            )
        docs.append(doc)
        infos.append(info)
        headline[title] = tags
    assign_hues(infos, STAGE_HUES)
    ordered = assign_groups(infos)
    by_title = {d["title"]: d for d in docs}
    docs = [by_title[i.title] for i in ordered]
    slots = []
    for doc, info in zip(docs, ordered, strict=True):
        slots += apply_child_chrome(doc, info, tagger, headline[info.title])
        doc["tab_icon_color"] = info.hue
    cards = [
        HeadlineCard(c, info.title, "Tool", "Output", c["tag"] in headline[info.title])
        for doc, info in zip(docs, ordered, strict=True)
        for c in doc["components"]
        if c["component_type"] == "card"
    ]
    sample = SampleInfo(
        "samples",
        "sample",
        group_column="condition" if group else None,
        columns={"sample": "object"},
    )
    run = RunInfo("Demo run", "nf-core/demo", "1.0", "nextflow", "demo_dir")
    overview = build_overview(
        run, ordered, docs, workflow="demo", tagger=tagger, sample=sample, headlines=cards
    )
    return overview, docs, ordered, slots + overview.slots


def _no_errors(doc: dict[str, Any]) -> None:
    errors = [str(v) for v in lint_dashboard(doc) if v.severity == "error"]
    assert errors == []


def test_the_skeleton_follows_the_rules() -> None:
    from depictio.cli.cli.utils.compose_layout import layout_dashboard
    from depictio.cli.cli.utils.compose_style import style_document

    overview, docs, infos, _ = _family()
    for doc, info in zip(docs, infos, strict=True):
        style_document(doc, info.hue, keep_icons=[f"{info.title} at a glance"])
        layout_dashboard(doc)
    layout_dashboard(overview.main)
    document = {"main_dashboard": overview.main, "tabs": docs}
    _no_errors(document)
    for member in (overview.main, *docs):
        DashboardDataLite.model_validate(member)
    # Not a warning on the composed skeleton, but the figure descriptions it fills in.
    assert [str(v) for v in lint_dashboard(document) if v.rule_id.startswith("overview.")] == []


def test_the_overview_has_every_block_of_the_rules() -> None:
    overview, docs, infos, _ = _family()
    main = overview.main
    assert main["main_tab_name"] == "Overview" and main["tab_icon"] == "mdi:compass-outline"
    assert main["tab_icon_color"] == "brandPrimary"
    assert (
        main["filter_panel_default"] == "collapsed" and main["content_width_default"] == "compact"
    )
    assert main["show_tab_header"] is False
    assert main["category_colors"] == {"condition": "auto"}
    sections = {s["name"]: s for s in main["grid_sections"]}
    assert list(sections) == [
        "Key figures",
        "Findings",
        "How to read this dashboard",
        "Sample sheet",
    ]
    assert {
        k: sections["Key figures"].get(k) for k in ("appearance", "card_variant", "filter_bar")
    } == {
        "appearance": "plain",
        "card_variant": "headline",
        "filter_bar": True,
    }
    assert sections["Key figures"]["visible_filters"] == 2
    assert sections["Findings"]["figure_style"] == "minimal" and sections["Findings"]["filter_bar"]
    sheet = sections["Sample sheet"]
    assert sheet["persistent"] and sheet["collapsed"] and sheet["pin"] == "bottom"
    (persistent,) = main["filter_sections"]
    assert persistent["name"] == "Sample filters" and persistent["pin"] == "top"
    assert persistent["persistent"]

    by_tag = {c["tag"]: c for c in main["components"]}
    hero = by_tag["overview-hero"]
    assert "section" not in hero and hero["layout"]["w"] == 8 and hero["layout"]["h"] == 1
    assert hero["body"].rstrip().endswith("[Run parameters](params:)")
    assert hero["logo"].endswith("nf-core-demo_logo_light.png")
    study, run = by_tag["overview-study"], by_tag["overview-run"]
    assert (study["layout"]["w"], run["layout"]["w"]) == (5, 3)
    assert study["layout"]["h"] == run["layout"]["h"]
    assert study["surface"] == run["surface"] == "card"
    assert "samples" in study["values"] and "{{samples}}" in study["body"]
    steps = by_tag["overview-steps"]
    assert steps["surface"] == "card" and steps["accent"] and "::: steps" in steps["body"]
    for info in infos:
        assert f"(tab:{info.title})" in steps["body"]
    assert by_tag["overview-about"]["layout"]["w"] == 8
    how = by_tag["overview-how-to-read"]
    assert f"### {DATA_QC}" in how["body"] and "- [Taxa](tab:Taxa)\n" in how["body"] + "\n"
    assert "): " not in how["body"]  # bare links, no question (RULES 3)


def test_key_figures_are_four_cards_each_opening_a_tab() -> None:
    overview, _, infos, _ = _family()
    cards = [c for c in overview.main["components"] if c["component_type"] == "card"]
    assert len(cards) == 4 and [c["layout"]["w"] for c in cards] == [2, 2, 2, 2]
    tabs = {i.title for i in infos}
    for c in cards:
        assert c["display"]["caption"] and c["description"]
        assert c["display"]["link"].removeprefix("tab:") in tabs
    # The samples first, then one per tab before a second from any.
    assert cards[0]["title"] == "Samples"
    assert [c["display"]["link"] for c in cards[1:]] == [f"tab:{i.title}" for i in infos]
    colors = [c["display"]["icon_color"] for c in cards]
    assert len(set(colors)) == 4
    assert all(4 <= int(c.split(".")[1]) <= 9 for c in colors)
    filters = [c for c in overview.main["components"] if c.get("section") == "Key figures"]
    group_filter = next(c for c in filters if c["component_type"] == "interactive")
    assert group_filter["column_name"] == "condition"  # the group first


def test_findings_hold_live_rows_and_highlights_that_fill_the_width() -> None:
    overview, docs, infos, _ = _family()
    findings = next(c for c in overview.main["components"] if c["tag"] == "overview-findings")
    assert findings["surface"] == "card" and findings["layout"]["w"] == 8
    assert 1 <= len(findings["values"]) <= 4
    for name in findings["values"]:
        assert len(name) <= 12 and f"{{{{{name}}}}}" in findings["body"]
    highlights = [c for c in overview.main["components"] if c["component_type"] == "highlight"]
    assert len(highlights) in (2, 4)
    rows: dict[int, list[int]] = {}
    for h in highlights:
        rows.setdefault(h["layout"]["y"], []).append(h["layout"]["w"])
    assert all(w == [4, 4] for w in rows.values())
    leads = {d["title"]: d for d in docs}
    for h in highlights:
        figure = next(
            c for c in leads[h["source_tab"]]["components"] if c["index"] == h["source_component"]
        )
        assert figure["component_type"] == "figure"
        assert h["caption"]


def test_a_child_tab_has_a_question_an_intro_and_a_strip_of_four() -> None:
    _, docs, infos, _ = _family()
    qc = docs[0]
    assert qc["tab_group"] == DATA_QC and qc["tab_order"] == 1
    assert qc["subtitle"] == STAGE_QUESTIONS["qc"]
    intros = [c for c in qc["components"] if c["component_type"] == "text"]
    (intro,) = intros
    assert "section" not in intro and intro["order"] == 1
    assert "[Tool](https://example.org/tool)" in intro["body"]
    strip = qc["grid_sections"][0]
    assert strip["name"] == "Quality control at a glance"
    in_strip = [c for c in qc["components"] if c.get("section") == strip["name"]]
    assert len(in_strip) == 4  # five cards, a strip of four
    leftover = [
        c
        for c in qc["components"]
        if c["component_type"] == "card" and c["section"] != strip["name"]
    ]
    assert leftover == []  # a lone card is dropped, never a row of one
    # Two cards: a strip of two.
    taxa = docs[2]
    assert len([c for c in taxa["components"] if c.get("section") == "Taxa at a glance"]) == 2


def test_hues_are_unique_and_multiqc_is_orange() -> None:
    infos = [
        TabInfo("MultiQC", stage="qc", kind="multiqc"),
        TabInfo("QC", stage="qc"),
        TabInfo("Differential", stage="differential"),
        TabInfo("Other", stage="differential"),
        TabInfo("Other data", stage="other", kind="other"),
    ]
    assign_hues(infos, STAGE_HUES)
    hues = [i.hue for i in infos]
    assert hues[0] == "orange" and hues[1] == "teal"
    assert len(set(hues)) == len(hues)
    assert "orange" not in hues[1:] and "gray" not in hues and "brandPrimary" not in hues


def test_groups_start_with_data_and_qc_and_hold_five_tabs_at_most() -> None:
    infos = [TabInfo(f"T{i}", stage="alignment") for i in range(7)]
    infos += [TabInfo("MultiQC", stage="qc", kind="multiqc"), TabInfo("QC", stage="qc")]
    ordered = assign_groups(infos)
    assert [t.title for t in ordered][:2] == ["MultiQC", "QC"]
    assert {t.group for t in ordered[:2]} == {DATA_QC}
    groups: dict[str, list[int]] = {}
    for t in ordered:
        groups.setdefault(t.group, []).append(t.order)
    assert list(groups)[0] == DATA_QC and len(groups) == 3
    assert all(orders == list(range(1, len(orders) + 1)) for orders in groups.values())
    assert max(len(v) for k, v in groups.items() if k != DATA_QC) <= 5


def test_every_stage_has_a_question_of_at_most_twelve_words() -> None:
    for stage in STAGE_QUESTIONS:
        info = TabInfo("T", stage=stage)
        assert len(default_subtitle(info).split()) <= MAX_SUBTITLE_WORDS
    assert default_subtitle(TabInfo("MultiQC", kind="multiqc")).endswith("?")


def test_slots_are_listed_and_resolve_in_the_document() -> None:
    overview, docs, _, slots = _family()
    document = {"main_dashboard": overview.main, "tabs": docs}
    slot_set = SlotSet(slots=slots)
    assert SlotSet.from_yaml(slot_set.to_yaml()) == slot_set
    ids = {s.id for s in slots}
    assert len(ids) == len(slots)
    assert {"overview.hero", "overview.study", "overview.run", "overview.steps"} <= ids
    assert {"overview.about", "overview.findings", "overview.how_to_read"} <= ids
    assert {f"overview.key_figure.{i}" for i in range(1, 5)} <= ids
    assert "tab.quality_control.subtitle" in ids and "tab.quality_control.intro" in ids
    kinds = {s.id: s.kind for s in slots}
    assert kinds["overview.key_figure.1"] == "card"
    assert kinds["tab.quality_control.subtitle"] == "short_text"
    assert kinds["tab.quality_control.intro"] == "text"
    subtitle = slot_set.get("tab.quality_control.subtitle")
    assert subtitle is not None and subtitle.tag is None and subtitle.field == "subtitle"
    for slot in slots:
        assert read_slot(document, slot) is not None, slot.id
        assert slot.context, slot.id
        if slot.kind != "card":  # a default written back changes nothing
            assert apply_slot(document, slot, slot.default) == document, slot.id
    figures = [s for s in slots if s.kind == "card"]
    assert all(s.candidates for s in figures)


def test_an_unfilled_slot_value_can_be_replaced_without_moving_anything() -> None:
    overview, docs, _, slots = _family()
    document = {"main_dashboard": overview.main, "tabs": docs}
    slot = next(s for s in slots if s.id == "tab.quality_control.intro")
    filled = apply_slot(document, slot, "A better intro.")
    assert read_slot(filled, slot) == "A better intro."
    intro_before = next(c for c in document["tabs"][0]["components"] if c["tag"] == slot.tag)
    intro_after = next(c for c in filled["tabs"][0]["components"] if c["tag"] == slot.tag)
    assert {k: v for k, v in intro_after.items() if k != "body"} == {
        k: v for k, v in intro_before.items() if k != "body"
    }


def test_no_sample_means_no_study_and_the_run_card_fills_the_width() -> None:
    tagger = Tagger()
    doc, info, tags = _tab(tagger, "Quality control", "qc", 4)
    assign_hues([info], STAGE_HUES)
    assign_groups([info])
    apply_child_chrome(doc, info, tagger, tags)
    run = RunInfo("Demo", source="dir")
    main = build_overview(run, [info], [doc], workflow="demo", tagger=tagger).main
    by_tag = {c["tag"]: c for c in main["components"]}
    assert "overview-study" not in by_tag
    assert by_tag["overview-run"]["layout"]["w"] == 8
    assert "Source" in by_tag["overview-run"]["body"]
    assert "filter_sections" not in main and "category_colors" not in main
    assert "Sample sheet" not in {s["name"] for s in main["grid_sections"]}


@pytest.mark.parametrize(
    ("available", "strip"), [(0, 0), (1, 1), (2, 2), (3, 2), (4, 4), (7, 4), (8, 8), (12, 8)]
)
def test_a_strip_is_full_rows_of_four_or_two_never_three(available: int, strip: int) -> None:
    assert strip_size(available) == strip


def test_a_strip_reads_each_measure_once_and_the_samples_once() -> None:
    tagger = Tagger()
    cards = [
        _card(tagger, "genes", "tpm", "S"),
        _card(tagger, "overview", "median_tpm", "S"),
        _card(tagger, "long", "log2_tpm", "S"),
        {**_card(tagger, "sheet", "sample", "S"), "aggregation": "nunique"},
        {**_card(tagger, "overview", "sample_id", "S"), "aggregation": "nunique"},
        _card(tagger, "genes", "genes_detected", "S"),
    ]
    picked = pick_cards(cards, n=4)
    assert [c["column_name"] for c in picked] == ["tpm", "sample", "genes_detected"]


def test_cards_are_picked_one_collection_at_a_time_headline_first() -> None:
    tagger = Tagger()
    cards = [
        _card(tagger, "a", "x", "S"),
        _card(tagger, "a", "y", "S"),
        _card(tagger, "b", "z", "S"),
        _card(tagger, "c", "w", "S"),
    ]
    picked = pick_cards(cards, headline_tags={cards[3]["tag"]}, n=3)
    assert [c["data_collection_tag"] for c in picked] == ["c", "a", "b"]


def test_a_scatter_of_few_points_is_not_a_lead_figure() -> None:
    few, many = CollectionInfo("t", n_rows=4), CollectionInfo("t", n_rows=200)
    scatter = {"component_type": "figure", "visu_type": "scatter"}
    volcano = {"component_type": "advanced_viz", "viz_kind": "volcano"}
    bar = {"component_type": "figure", "visu_type": "bar"}
    assert is_thin_scatter(scatter, few) and is_thin_scatter(volcano, few)
    assert not is_thin_scatter(scatter, many) and not is_thin_scatter(bar, few)
    assert not is_thin_scatter(scatter, None) and not is_thin_scatter(scatter, CollectionInfo("t"))


def test_card_captions_say_what_the_secondary_shows() -> None:
    card = {"aggregation": "median", "column_name": "n50", "secondary_layout": "box_plot"}
    assert card_caption(card) == "median, with its spread"
    donut = {"aggregation": "count", "secondary_layout": "donut", "breakdown_col": "caller"}
    assert card_caption(donut) == "rows, split by caller"
    assert card_caption({"aggregation": "max", "column_name": "total_length"}) == (
        "highest of total length"
    )


def test_short_text_cuts_at_a_word() -> None:
    text = "one two three four five six seven eight nine ten " * 4
    cut = short_text(text, 40)
    assert len(cut) <= 40 and cut.endswith("…") and " " not in cut[-3:]
    assert short_text("short", 40) == "short"


# ---------------------------------------------------------------------------
# Intro texts
# ---------------------------------------------------------------------------


def _sentences(body: str) -> int:
    from depictio.models.dashboard_rules.prose import count_sentences

    return count_sentences(body)


def test_a_child_intro_is_a_real_introduction_in_two_short_paragraphs() -> None:
    from depictio.models.dashboard_rules.prose import (
        MAX_INTRO_SENTENCES,
        max_sentences_per_paragraph,
    )

    _, docs, infos, slots = _family()
    qc, info = docs[0], infos[0]
    (intro,) = [c for c in qc["components"] if c["component_type"] == "text"]
    body = intro["body"]
    assert 4 <= _sentences(body.replace("\n\n", " ")) <= 6
    assert max_sentences_per_paragraph(body) <= MAX_INTRO_SENTENCES
    assert len(body.split("\n\n")) == 2
    # The question, the tool with its link, the open section by name, how to read, what to check.
    assert STAGE_QUESTIONS["qc"].lower() in body.lower()
    assert "[Tool](https://example.org/tool)" in body
    assert "The open section is Tool (one tool)." in body
    assert "Quality control at a glance" not in body  # the strip is not an open section
    assert "cards at the top" in body and "tables at the bottom" in body
    assert "Tables" not in body  # the collapsed section is named by its role, not listed
    assert "sample filters in the left panel" in body
    assert "Check first" in body
    assert "—" not in body and "–" not in body
    assert not any(ch.isdigit() for ch in body)
    slot = next(s for s in slots if s.id == f"tab.{info.slug}.intro")
    assert slot.max_chars == 900 and len(body) <= slot.max_chars
    assert "4 to 6" in slot.purpose and "name" in slot.purpose.lower()
    assert slot.context["has_kpi_strip"] is True
    assert [s["name"] for s in slot.context["sections"] if s["open"]] == ["Tool"]


def test_the_intro_names_every_open_section_and_never_the_strip_or_the_tables() -> None:
    sections = [
        {"name": "Q at a glance", "icon": "mdi:counter"},
        {"name": "Coverage", "icon": "mdi:chart-bar", "description": "Depth per sample."},
        {"name": "Mapping", "icon": "mdi:chart-bar"},
        {"name": "Q tables", "icon": "mdi:table", "collapsed": True},
    ]
    info = TabInfo("Q", stage="alignment", tools=[ToolInfo("A"), ToolInfo("B")])
    body = default_intro(info, sections, strip=True, filtered=False)
    assert "Coverage (depth per sample) and Mapping." in body
    assert "tables" in body and "Q tables" not in body
    assert "left panel" not in body  # no filter on the tab, so none is promised
    assert "A and B wrote the results shown here." in body
    assert STAGE_CHECKS["alignment"] in body


def test_the_intro_stays_in_its_limit_with_many_tools_and_sections() -> None:
    from depictio.models.dashboard_rules.skeleton import MAX_INTRO_CHARS

    tools = [ToolInfo(f"Tool{i}", homepage=f"https://example.org/tool{i}") for i in range(30)]
    sections = [
        {"name": f"Section number {i}", "description": "A long description " * 4} for i in range(8)
    ]
    body = default_intro(TabInfo("Big", stage="qc", tools=tools), sections, strip=True)
    assert len(body) <= MAX_INTRO_CHARS
    assert body.count("[Tool") >= 1 and "other tools" in body


@pytest.mark.parametrize("stage", list(STAGE_QUESTIONS))
def test_every_stage_intro_has_a_qualitative_check_and_respects_the_paragraph_rule(
    stage: str,
) -> None:
    from depictio.models.dashboard_rules.prose import max_sentences_per_paragraph

    for tools in ([ToolInfo("T", homepage="https://example.org")], []):
        body = default_intro(TabInfo("T", stage=stage, tools=tools), [{"name": "S"}])
        assert STAGE_CHECKS[stage] in body
        assert max_sentences_per_paragraph(body) <= 3
        assert "—" not in body and "–" not in body


def test_the_multiqc_and_unknown_tool_intros_are_introductions_too() -> None:
    from depictio.models.dashboard_rules.skeleton import MULTIQC_CHECK, MULTIQC_QUESTION

    mqc = default_intro(
        TabInfo("MultiQC", stage="qc", kind="multiqc"), [{"name": "Reads"}], filtered=True
    )
    assert MULTIQC_QUESTION.lower() in mqc.lower() and MULTIQC_CHECK in mqc
    assert "grouped under Reads" in mqc and "left panel" in mqc
    other = default_intro(TabInfo("More", stage="other", kind="other"), [{"name": "Files"}])
    assert "not written by a tool the catalog knows" in other
    assert default_subtitle(TabInfo("More", kind="other")).lower() in other.lower()


# ---------------------------------------------------------------------------
# The strip that every tab opens on
# ---------------------------------------------------------------------------


def _bare_tab(
    columns: dict[str, dict[str, str]],
    n_rows: dict[str, int | None] | None = None,
    title: str = "Quality control",
):
    """A tab no tool wrote a card for: one figure and one table per collection."""
    tagger = Tagger()
    comps: list[dict[str, Any]] = []
    for dc in columns:
        comps.append(
            _comp(
                tagger,
                f"{dc}-figure",
                "figure",
                workflow_tag="demo",
                data_collection_tag=dc,
                section="Tool",
                title=f"{dc} per sample",
                visu_type="bar",
                dict_kwargs={"x": "sample", "y": "reads"},
            )
        )
        comps.append(
            _comp(
                tagger,
                f"{dc}-table",
                "table",
                workflow_tag="demo",
                data_collection_tag=dc,
                section="Tables",
                title=f"{dc} rows",
            )
        )
    doc = {
        "title": title,
        "tab_icon": "mdi:check-decagram",
        "tab_icon_color": "gray",
        "grid_sections": [
            {"name": "Tool", "icon": "mdi:chart-bar", "color": "x", "description": "One tool"},
            {"name": "Tables", "icon": "mdi:table", "color": "x", "collapsed": True},
        ],
        "components": comps,
    }
    info = TabInfo(
        title=title,
        stage="qc",
        tools=[ToolInfo("Tool", "A demo tool", "https://example.org/tool")],
        collections=[
            CollectionInfo(dc, cols, "d", (n_rows or {}).get(dc, 30))
            for dc, cols in columns.items()
        ],
    )
    return doc, info, tagger


def _strip_of(doc: dict[str, Any], info: TabInfo) -> list[dict[str, Any]]:
    return [c for c in doc["components"] if c.get("section") == f"{info.title} at a glance"]


def test_a_tab_without_a_card_candidate_gets_a_strip_from_its_own_tables() -> None:
    doc, info, tagger = _bare_tab(
        {
            "reads": {"sample": "object", "n_reads": "int64", "gc": "float64", "start": "int64"},
            "bases": {"sample": "object", "quality": "Float64"},
        }
    )
    assert not [c for c in doc["components"] if c["component_type"] == "card"]
    assign_hues([info], STAGE_HUES)
    slots = apply_child_chrome(doc, info, tagger)
    strip = _strip_of(doc, info)
    assert len(strip) == 4 and doc["grid_sections"][0]["name"] == "Quality control at a glance"
    readings = [(c["data_collection_tag"], c["column_name"], c["aggregation"]) for c in strip]
    assert readings == [
        ("reads", "sample", "nunique"),  # the samples, once
        ("reads", "gc", "median"),  # the main measure: a float, no coordinate
        ("bases", "sample", "count"),  # rows of the other collection
        ("bases", "quality", "median"),
    ]
    assert len(set(readings)) == 4
    for c in strip:
        assert c["workflow_tag"] == "demo" and c["description"]
        assert c["column_type"] in ("object", "float64", "int64")
    assert strip[0]["title"] == "Samples" and strip[1]["secondary_layout"] == "box_plot"
    assert strip[3]["column_type"] == "float64"
    # The cards lead the tab right after the intro, and the intro says there is a strip.
    kinds = [c["component_type"] for c in doc["components"]]
    assert kinds[0] == "text" and kinds[1:5] == ["card"] * 4
    intro = next(s for s in slots if s.id.endswith(".intro"))
    assert "cards at the top" in str(intro.default) and intro.context["has_kpi_strip"]


def test_the_fallback_strip_is_two_cards_never_three_and_follows_the_layout_rules() -> None:
    from depictio.cli.cli.utils.compose_layout import layout_dashboard
    from depictio.cli.cli.utils.compose_style import style_document

    doc, info, tagger = _bare_tab({"reads": {"sample": "object", "gc": "float64"}})
    # samples + one measure; one collection, so no rows card: two cards.
    assign_hues([info], STAGE_HUES)
    assign_groups([info])
    apply_child_chrome(doc, info, tagger)
    assert [c["aggregation"] for c in _strip_of(doc, info)] == ["nunique", "median"]
    style_document(doc, info.hue, keep_icons=[f"{info.title} at a glance"])
    layout_dashboard(doc)
    assert {c["layout"]["w"] for c in _strip_of(doc, info)} == {4}
    colours = [c["display"]["icon_color"] for c in _strip_of(doc, info)]
    assert len(set(colours)) == 2 and colours[0] == info.hue
    DashboardDataLite.model_validate(doc)


def test_no_data_to_count_or_measure_means_no_card_and_no_strip() -> None:
    # No sample column, no numeric measure, and a collection known to be empty.
    doc, info, tagger = _bare_tab(
        {"names": {"label": "object"}, "empty": {"sample": "object", "gc": "float64"}},
        n_rows={"empty": 0},
    )
    info.collections[0].columns = {}  # a schema-less collection has nothing to count
    apply_child_chrome(doc, info, tagger)
    assert [c for c in doc["components"] if c["component_type"] == "card"] == []
    assert all(s["name"] != "Quality control at a glance" for s in doc["grid_sections"])
    (intro,) = [c for c in doc["components"] if c["component_type"] == "text"]
    assert "cards at the top" not in intro["body"]


def test_the_fallback_reads_only_collections_the_tab_uses_and_never_an_identifier() -> None:
    doc, info, tagger = _bare_tab({"reads": {"gene_id": "object", "row": "int64", "pos": "int64"}})
    info.collections.append(
        CollectionInfo("elsewhere", {"sample": "object", "gc": "float64"}, "other tab", 10)
    )
    apply_child_chrome(doc, info, tagger)
    strip = _strip_of(doc, info)
    assert [(c["data_collection_tag"], c["aggregation"]) for c in strip] == [("reads", "count")]
    assert all(c.get("data_collection_tag") != "elsewhere" for c in doc["components"])


def test_a_tab_with_tool_cards_keeps_them_and_adds_no_fallback() -> None:
    _, docs, _, _ = _family()
    cards = [c for c in docs[0]["components"] if c["component_type"] == "card"]
    assert all(c["column_name"].startswith("metric_") for c in cards)
    assert not any(c["aggregation"] in ("nunique", "count") for c in cards)


def test_the_fallback_works_on_polars_dtype_names() -> None:
    doc, info, tagger = _bare_tab(
        {"t": {"Sample": "String", "total_reads": "Int64", "mean_q": "Float64"}}
    )
    apply_child_chrome(doc, info, tagger)
    strip = _strip_of(doc, info)
    assert [(c["column_name"], c["column_type"]) for c in strip] == [
        ("Sample", "object"),
        ("mean_q", "float64"),
    ]


def test_the_fallback_skips_percentage_columns_and_the_composed_tab_lints_clean() -> None:
    from depictio.cli.cli.utils.compose_layout import layout_dashboard
    from depictio.cli.cli.utils.compose_style import style_document

    overview, docs, infos, _ = _family()
    bare, info, tagger = _bare_tab(
        {
            "reads": {"sample": "object", "gc_pct": "float64", "n_reads": "int64"},
            "bases": {"sample": "object", "mean_q": "float64"},
        },
        title="Bare",
    )
    infos.append(info)
    assign_hues(infos, STAGE_HUES)
    assign_groups(infos)
    apply_child_chrome(bare, info, tagger)
    docs.append(bare)
    columns = [c["column_name"] for c in _strip_of(bare, info) if c["aggregation"] == "median"]
    assert "gc_pct" not in columns and columns == ["n_reads", "mean_q"]
    for doc, i in zip(docs, infos, strict=True):
        doc["tab_icon_color"] = i.hue
        style_document(doc, i.hue, keep_icons=[f"{i.title} at a glance"])
        layout_dashboard(doc)
    layout_dashboard(overview.main)
    document = {"main_dashboard": overview.main, "tabs": docs}
    _no_errors(document)
    assert [v for v in lint_dashboard(document) if v.rule_id.startswith("cards.")] == []


def test_one_tab_of_findings_still_highlights_two_figures() -> None:
    """With one analysis tab, its next section's lead makes the pair (in reading order)."""
    overview, docs, _, _ = _family(specs=[("Taxa", "taxonomy", 2)], second_section=True)
    highlights = [c for c in overview.main["components"] if c["component_type"] == "highlight"]
    figures = {c["index"]: c.get("title") for c in docs[0]["components"]}
    assert [figures[h["source_component"]] for h in highlights] == [
        "Taxa per sample",
        "Taxa spread",
    ]
    assert len({h["tag"] for h in highlights}) == 2


def test_a_key_figure_swapped_for_another_card_keeps_nothing_of_the_old_one() -> None:
    """Live on cutandrun: a median card (box plot) swapped for a count of peak ids kept
    ``aggregations: [box_plot_stats]``, and the import refused a box plot of text."""
    overview, docs, _, slots = _family()
    document = {"main_dashboard": overview.main, "tabs": docs}
    slot = next(s for s in slots if s.id == "overview.key_figure.1")
    target = next(c for c in overview.main["components"] if c["tag"] == slot.tag)
    target |= {"aggregations": ["box_plot_stats"], "secondary_layout": "box_plot"}
    value = {
        "workflow_tag": "demo",
        "data_collection_tag": "peaks",
        "title": "Peaks",
        "column_name": "peak_id",
        "column_type": "object",
        "aggregation": "count",
    }
    filled = apply_slot(document, slot, value)
    card = next(c for c in filled["main_dashboard"]["components"] if c["tag"] == slot.tag)
    assert "aggregations" not in card and "secondary_layout" not in card
    assert card["column_name"] == "peak_id" and card["layout"] == target["layout"]


def test_a_few_points_coloured_by_a_sample_group_are_not_thin() -> None:
    grouped = CollectionInfo("t", n_rows=8, n_unique={"condition": 2, "sample": 8, "batch": 1})
    pca = {
        "component_type": "advanced_viz",
        "viz_kind": "embedding",
        "config": {"color_col": "condition"},
    }
    figure = {
        "component_type": "figure",
        "visu_type": "scatter",
        "dict_kwargs": {"color": "condition"},
    }
    assert not is_thin_scatter(pca, grouped) and not is_thin_scatter(figure, grouped)
    plain = {"component_type": "advanced_viz", "viz_kind": "embedding", "config": {}}
    per_row = {**pca, "config": {"color_col": "sample"}}
    constant = {**pca, "config": {"color_col": "batch"}}
    unknown = {**pca, "config": {"color_col": "missing"}}
    for thin in (plain, per_row, constant, unknown):
        assert is_thin_scatter(thin, grouped)
    assert is_thin_scatter(pca, CollectionInfo("t", n_rows=8))


def test_a_large_plan_keeps_its_groups_in_the_composer() -> None:
    """Three groups of six (the large-run limits of ``check_plan``) are not re-grouped."""
    infos = [TabInfo("Quality", kind="multiqc")]
    infos += [
        TabInfo(f"Tab {g}{i}", planned_group=f"Group {g}") for g in "ABC" for i in range(1, 7)
    ]
    ordered = assign_groups(infos)
    assert [t.group for t in ordered] == [
        DATA_QC,
        *[f"Group {g}" for g in "ABC" for _ in range(6)],
    ]
    assert [t.order for t in ordered[1:7]] == [1, 2, 3, 4, 5, 6]
