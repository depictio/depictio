"""The dashboard rules library: a good and a bad tiny dashboard per rule, and the repairs."""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from depictio.models.dashboard_rules import (
    RULE_IDS,
    Violation,
    lint_dashboard,
    prompt_spec,
    repair_dashboard,
)
from depictio.models.dashboard_rules import lint as lint_module
from depictio.models.dashboard_rules.guidelines import MAX_SPEC_CHARS
from depictio.models.dashboard_rules.prose import count_sentences, prose_of

Tab = dict[str, Any]


def _card(tag: str, x: int, colour: str, *, y: int = 0, w: int = 2, **extra: Any) -> Tab:
    return {
        "component_type": "card",
        "tag": tag,
        "section": "At a glance",
        "aggregation": "median",
        "column_name": "shannon",
        "display": {"icon_color": colour, "caption": "median, with its spread"},
        "description": "Median Shannon index of the samples in view.",
        "layout": {"x": x, "y": y, "w": w, "h": 2},
        **extra,
    }


def _good_child() -> Tab:
    """A child tab that breaks no rule."""
    return {
        "title": "Alpha",
        "subtitle": "How diverse is each sample?",
        "tab_group": "Diversity",
        "tab_icon_color": "grape",
        "grid_sections": [
            {"name": "At a glance", "color": "grape", "description": "The median of each index"},
            {
                "name": "Groups",
                "color": "grape",
                "description": "Shannon diversity, one box per group",
            },
            {
                "name": "Samples",
                "color": "gray",
                "description": "Every index per sample",
                "collapsed": True,
            },
        ],
        "components": [
            {
                "component_type": "text",
                "tag": "intro",
                "order": 1,
                "body": "Diversity within each sample. Pick a group first.",
                "layout": {"x": 0, "y": 0, "w": 8, "h": 2},
            },
            _card("c1", 0, "grape"),
            _card("c2", 2, "teal"),
            _card("c3", 4, "orange"),
            _card("c4", 6, "indigo"),
            {
                "component_type": "figure",
                "tag": "box",
                "section": "Groups",
                "description": "Does diversity differ?\n\nHow to read: boxes that sit apart differ.",
                "layout": {"x": 0, "y": 0, "w": 8, "h": 4},
            },
            {
                "component_type": "table",
                "tag": "tbl",
                "section": "Samples",
                "description": "One row per sample.",
                "layout": {"x": 0, "y": 0, "w": 8, "h": 6},
            },
            {
                "component_type": "interactive",
                "tag": "alpha-filter",
                "section": "Alpha filters",
                "column_name": "shannon",
            },
        ],
        "filter_sections": [{"name": "Alpha filters", "color": "grape"}],
    }


def _good_main() -> Tab:
    """A main tab that breaks no rule."""
    cards = [
        {
            **_card(f"k{i}", 2 * i, "teal", y=0),
            "section": "Key figures",
            "variant": "headline",
            "link": "tab:Alpha",
            "description": "What the card counts.",
            "display": {"icon_color": f"teal.{4 + i}", "caption": "per sample"},
        }
        for i in range(4)
    ]
    highlights = [
        {
            "component_type": "highlight",
            "tag": f"h{i}",
            "section": "Findings",
            "source_tab": "Alpha",
            "source_component": "box",
            "caption": "One point per sample.",
            "layout": {"x": 4 * (i % 2), "y": 2 + 4 * (i // 2), "w": 4, "h": 4},
        }
        for i in range(4)
    ]
    return {
        "title": "nf-core/demo",
        "main_tab_name": "Overview",
        "is_main_tab": True,
        "category_colors": {"{GROUP_COL}": "auto"},
        "grid_sections": [
            {
                "name": "Key figures",
                "card_variant": "headline",
                "description": "The run in four numbers",
            },
            {"name": "Findings", "description": "What the data says"},
            {"name": "How to read this dashboard", "description": "The tabs and their questions"},
        ],
        "components": [
            {
                "component_type": "text",
                "tag": "hero",
                "title": "nf-core/demo",
                "order": 1,
                "body": "Results of the demo run. [Run parameters](params:)",
                "layout": {"x": 0, "y": 0, "w": 8, "h": 1},
            },
            {
                "component_type": "text",
                "tag": "how-to-read",
                "section": "How to read this dashboard",
                "body": "### Diversity\n- [Alpha](tab:Alpha)",
                "layout": {"x": 0, "y": 0, "w": 8, "h": 2},
            },
            *cards,
            {
                "component_type": "text",
                "tag": "findings",
                "section": "Findings",
                "values": {"top": {"dc": "tax", "column": "Phylum", "aggregation": "top"}},
                "body": "- **{{top}}** dominates [Alpha](tab:Alpha)",
                "layout": {"x": 0, "y": 0, "w": 8, "h": 2},
            },
            *highlights,
        ],
    }


def _component(tab: Tab, tag: str) -> Tab:
    return next(c for c in tab["components"] if c.get("tag") == tag)


def _bad_child(mutate: Callable[[Tab], None]) -> Tab:
    tab = _good_child()
    mutate(tab)
    return tab


def _bad_main(mutate: Callable[[Tab], None]) -> Tab:
    tab = _good_main()
    mutate(tab)
    return tab


def _open_sections(tab: Tab) -> None:
    for i in range(4):
        tab["grid_sections"].append({"name": f"Extra {i}", "color": "grape", "description": "More"})
        tab["components"].append(
            {
                "component_type": "figure",
                "tag": f"extra{i}",
                "section": f"Extra {i}",
                "description": "Lead.\n\nHow to read: look.",
                "layout": {"x": 0, "y": 0, "w": 8, "h": 4},
            }
        )


def _long_figure(tab: Tab) -> None:
    _component(tab, "box")["layout"]["h"] = 24


def _three_cards(tab: Tab) -> None:
    tab["components"] = [c for c in tab["components"] if c.get("tag") != "c4"]


def _drop_key_figure_link(tab: Tab) -> None:
    del _component(tab, "k0")["link"]


def _ragged_findings(tab: Tab) -> None:
    _component(tab, "h3")["layout"].update({"w": 8, "x": 0})
    tab["components"] = [c for c in tab["components"] if c.get("tag") != "h2"]


# (rule_id, tab builder, lint keywords). Each builder yields a tab that breaks that rule.
BAD_CASES: list[tuple[str, Callable[[], Tab], dict[str, Any]]] = [
    (
        "tab.tab_group",
        lambda: _bad_child(lambda t: t.pop("tab_group")),
        {},
    ),
    (
        "tab.local_filter",
        lambda: _bad_child(
            lambda t: (
                t.pop("filter_sections"),
                t.__setitem__(
                    "components", [c for c in t["components"] if c["tag"] != "alpha-filter"]
                ),
            )
        ),
        {},
    ),
    (
        "colours.section_hue",
        lambda: _bad_child(lambda t: t["grid_sections"][1].update(color="red")),
        {},
    ),
    (
        "kpi.strip_size",
        lambda: _bad_child(
            lambda t: t.__setitem__(
                "components", [c for c in t["components"] if c.get("tag") not in ("c2", "c3", "c4")]
            )
        ),
        {},
    ),
    (
        "overview.hero",
        lambda: _bad_main(
            lambda t: t.__setitem__(
                "components", [c for c in t["components"] if c.get("tag") != "hero"]
            )
        ),
        {},
    ),
    (
        "overview.how_to_read",
        lambda: _bad_main(
            lambda t: t.__setitem__(
                "components", [c for c in t["components"] if c.get("tag") != "how-to-read"]
            )
        ),
        {},
    ),
    (
        "prose.no_em_dash",
        lambda: _bad_child(lambda t: _component(t, "intro").update(body="A claim — and context.")),
        {},
    ),
    (
        "prose.sentences_per_paragraph",
        lambda: _bad_child(lambda t: _component(t, "intro").update(body="One. Two. Three. Four.")),
        {},
    ),
    (
        "prose.forbidden_terms",
        lambda: _bad_child(lambda t: _component(t, "intro").update(body="Sample NA12878 is odd.")),
        {"forbidden_terms": ["NA12878"]},
    ),
    (
        "section.description_length",
        lambda: _bad_child(lambda t: t["grid_sections"][0].update(description="x" * 91)),
        {},
    ),
    (
        "section.no_intro_text",
        lambda: _bad_child(
            lambda t: t["components"].append(
                {
                    "component_type": "text",
                    "tag": "extra-intro",
                    "section": "Groups",
                    "body": "Hello.",
                    "layout": {"x": 0, "y": 4, "w": 8, "h": 1},
                }
            )
        ),
        {},
    ),
    ("tab.open_sections", lambda: _bad_child(_open_sections), {}),
    ("tab.height_budget", lambda: _bad_child(_long_figure), {}),
    (
        "tab.subtitle",
        lambda: _bad_child(
            lambda t: t.update(
                subtitle="one two three four five six seven eight nine ten eleven twelve thirteen"
            )
        ),
        {},
    ),
    ("tab.subtitle", lambda: _bad_child(lambda t: t.pop("subtitle")), {}),
    (
        "tab.intro_text",
        lambda: _bad_child(
            lambda t: t.update(components=[c for c in t["components"] if c.get("tag") != "intro"])
        ),
        {},
    ),
    (
        "colours.category_colors_main_tab",
        lambda: _bad_child(lambda t: t.update(category_colors={"{GROUP_COL}": "auto"})),
        {},
    ),
    ("colours.tab_hue", _good_child, {"tabs": [{"title": "Other", "tab_icon_color": "grape"}]}),
    ("kpi.row_layout", lambda: _bad_child(_three_cards), {}),
    (
        "cards.distinct_icon_colors",
        lambda: _bad_child(lambda t: _component(t, "c2")["display"].update(icon_color="grape")),
        {},
    ),
    (
        "cards.icon_shade",
        lambda: _bad_child(lambda t: _component(t, "c1")["display"].update(icon_color="grape.2")),
        {},
    ),
    (
        "cards.caption_with_secondary",
        lambda: _bad_child(
            lambda t: _component(t, "c1").update(
                secondary_layout="box_plot", display={"icon_color": "grape.4"}
            )
        ),
        {},
    ),
    (
        "cards.legacy_styling",
        lambda: _bad_child(lambda t: _component(t, "c1").update(title_color="red")),
        {},
    ),
    (
        "cards.top_n_aggregation",
        lambda: _bad_child(
            lambda t: _component(t, "c1").update(aggregation="percentile", secondary_layout="top_n")
        ),
        {},
    ),
    (
        "cards.threshold_warn_side",
        lambda: _bad_child(
            lambda t: _component(t, "c1").update(
                threshold_value=80, threshold_warn=90, threshold_direction="min"
            )
        ),
        {},
    ),
    (
        "cards.no_mean_of_percentages",
        lambda: _bad_child(lambda t: _component(t, "c1").update(column_name="mapped_pct")),
        {},
    ),
    (
        "overview.key_figures",
        lambda: _bad_main(_drop_key_figure_link),
        {},
    ),
    ("overview.findings", lambda: _bad_main(_ragged_findings), {}),
    (
        "figures.highlight_caption",
        lambda: _bad_main(lambda t: _component(t, "h0").pop("caption")),
        {},
    ),
    (
        "layout.height_floor",
        lambda: _bad_child(lambda t: _component(t, "tbl")["layout"].update(h=3)),
        {},
    ),
    (
        "layout.fit_fixed",
        lambda: _bad_child(lambda t: _component(t, "box")["layout"].update(fit="fixed")),
        {},
    ),
    (
        "layout.table_width",
        lambda: _bad_child(lambda t: _component(t, "tbl")["layout"].update(w=5)),
        {},
    ),
    (
        "layout.viz_width",
        lambda: _bad_child(
            lambda t: t["components"].append(
                {
                    "component_type": "advanced_viz",
                    "tag": "narrow",
                    "section": "Groups",
                    "description": "Lead.\n\nHow to read: look.",
                    "layout": {"x": 0, "y": 4, "w": 2, "h": 5},
                }
            )
        ),
        {},
    ),
    (
        "viz.controls_placement",
        lambda: _bad_child(lambda t: t.update(advanced_viz_controls="rail")),
        {},
    ),
    (
        "figures.description",
        lambda: _bad_child(lambda t: _component(t, "box").pop("description")),
        {},
    ),
    (
        "figures.how_to_read",
        lambda: _bad_child(lambda t: _component(t, "box").update(description="Only a lead.")),
        {},
    ),
    (
        "values.name",
        lambda: _bad_child(
            lambda t: _component(t, "intro").update(values={"Top_Share_Of_Reads": {"dc": "x"}})
        ),
        {},
    ),
    (
        "filters.group_col_in_filter_expr",
        lambda: _bad_child(
            lambda t: _component(t, "c1").update(filter_expr="col('g') == '{GROUP_COL}'")
        ),
        {},
    ),
    (
        "tables.pinned_not_repeated",
        _good_child,
        {
            "tabs": [
                {
                    "title": "Overview",
                    "main_tab_name": "Overview",
                    "grid_sections": [{"name": "Sheet", "pin": "bottom"}],
                    "components": [
                        {
                            "component_type": "table",
                            "tag": "sheet",
                            "section": "Sheet",
                            "data_collection_tag": "samples",
                        }
                    ],
                }
            ]
        },
    ),
    (
        "overview.how_to_read_bare",
        lambda: _bad_main(
            lambda t: _component(t, "how-to-read").update(
                body="### Diversity\n- [Alpha](tab:Alpha): How diverse is each sample?"
            )
        ),
        {},
    ),
    (
        "tab.strip_name",
        lambda: _bad_child(lambda t: t["grid_sections"][0].update(name="Numbers")),
        {},
    ),
    (
        "tables.collapsed",
        lambda: _bad_child(lambda t: t["grid_sections"][2].pop("collapsed")),
        {},
    ),
    ("cards.description", lambda: _bad_child(lambda t: _component(t, "c1").pop("description")), {}),
    (
        "cards.threshold_caption_value",
        lambda: _bad_child(
            lambda t: _component(t, "c1").update(
                secondary_layout="threshold",
                display={"icon_color": "grape", "caption": "the floor"},
            )
        ),
        {},
    ),
    (
        "figures.code_comment",
        lambda: _bad_child(
            lambda t: _component(t, "box").update(mode="code", code_content="fig = px.box(df)")
        ),
        {},
    ),
]


def _with_repeated_table(tab: Tab, kwargs: dict[str, Any]) -> Tab:
    if kwargs.get("tabs"):
        _component(tab, "tbl")["data_collection_tag"] = "samples"
    return tab


def _lint(tab: Tab, kwargs: dict[str, Any]) -> list[Violation]:
    return lint_dashboard(_with_repeated_table(tab, kwargs), **kwargs)


def test_good_child_and_main_are_clean() -> None:
    assert lint_dashboard(_good_child()) == []
    assert lint_dashboard(_good_main()) == []


@pytest.mark.parametrize(
    ("rule_id", "build", "kwargs"),
    BAD_CASES,
    ids=[f"{r}-{i}" for i, (r, _, _) in enumerate(BAD_CASES)],
)
def test_bad_dashboard_reports_its_rule(
    rule_id: str, build: Callable[[], Tab], kwargs: dict[str, Any]
) -> None:
    found = _lint(build(), kwargs)
    assert rule_id in {v.rule_id for v in found}, [str(v) for v in found]
    assert all(v.message and v.where for v in found)


@pytest.mark.parametrize(
    ("rule_id", "build", "kwargs"),
    BAD_CASES,
    ids=[f"{r}-{i}" for i, (r, _, _) in enumerate(BAD_CASES)],
)
def test_a_bad_case_breaks_only_its_own_rule(
    rule_id: str, build: Callable[[], Tab], kwargs: dict[str, Any]
) -> None:
    others = {v.rule_id for v in _lint(build(), kwargs)} - {rule_id}
    # A few mutations legitimately trip a neighbour (a narrow viz also lacks nothing else).
    # A 3-card row is also a strip of the wrong size.
    assert others <= {"tab.height_budget", "tab.open_sections", "kpi.strip_size"}, others


def test_every_rule_has_a_bad_case() -> None:
    assert {rule_id for rule_id, _, _ in BAD_CASES} == set(RULE_IDS)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def test_rule_ids_in_the_lint_source_are_registered_and_all_emitted() -> None:
    source = Path(lint_module.__file__).read_text()
    emitted = set(re.findall(r'_v\(\s*"([a-z_]+\.[a-z_]+)"', source))
    assert emitted == set(RULE_IDS)
    registered_by_checks = {rid for ids, _ in lint_module._CHECKS for rid in ids}
    assert registered_by_checks == set(RULE_IDS)


def test_unknown_rule_id_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown rule id"):
        Violation(rule_id="nope.nope", severity="error", where="x", message="y")


def test_severities_follow_the_rule() -> None:
    em_dash = lint_dashboard(
        _bad_child(lambda t: _component(t, "intro").update(body="A — B.")),
        rules={"prose.no_em_dash"},
    )
    assert [v.severity for v in em_dash] == ["error"]
    no_desc = lint_dashboard(
        _bad_child(lambda t: _component(t, "box").pop("description")), rules={"figures.description"}
    )
    assert [v.severity for v in no_desc] == ["warn"]


def test_rules_argument_restricts_the_result() -> None:
    tab = _bad_child(lambda t: (t.update(category_colors={"a": "auto"}), _three_cards(t)))
    assert {v.rule_id for v in lint_dashboard(tab)} >= {
        "kpi.row_layout",
        "colours.category_colors_main_tab",
    }
    only = lint_dashboard(tab, rules={"kpi.row_layout"})
    assert {v.rule_id for v in only} == {"kpi.row_layout"}


def test_a_whole_yaml_document_lints_every_tab() -> None:
    other = _good_child()
    other["title"] = "Beta"  # same hue as Alpha
    doc = {"main_dashboard": _good_main(), "tabs": [_good_child(), other]}
    clashes = [v for v in lint_dashboard(doc) if v.rule_id == "colours.tab_hue"]
    assert {v.where for v in clashes} == {"Alpha", "Beta"}


# ---------------------------------------------------------------------------
# Rule details
# ---------------------------------------------------------------------------


def test_kpi_row_accepts_two_w4_and_route_alternates() -> None:
    tab = _good_child()
    tab["components"] = [c for c in tab["components"] if c.get("component_type") != "card"] + [
        _card("a", 0, "grape.4", w=4),
        _card("b", 4, "grape.6", w=4),
    ]
    assert lint_dashboard(tab, rules={"kpi.row_layout"}) == []
    # Two classifiers' cards share one slot: still four slots.
    tab = _good_child()
    tab["components"].append(_card("c4-alt", 6, "grape.9"))
    assert lint_dashboard(tab, rules={"kpi.row_layout", "cards.distinct_icon_colors"}) == []


def test_kpi_row_rejects_wrong_widths_and_compact_rows_are_exempt() -> None:
    tab = _good_child()
    for c in tab["components"]:
        if c.get("component_type") == "card":
            c["layout"]["w"] = 3
    assert [v.rule_id for v in lint_dashboard(tab, rules={"kpi.row_layout"})] == ["kpi.row_layout"]
    for c in tab["components"]:
        if c.get("component_type") == "card":
            c["variant"] = "compact"
            c["layout"]["h"] = 1
    assert lint_dashboard(tab, rules={"kpi.row_layout", "layout.height_floor"}) == []


def test_cards_without_icon_colour_share_the_section_colour() -> None:
    tab = _good_child()
    for c in tab["components"]:
        if c.get("component_type") == "card":
            c["display"].pop("icon_color")
    [v, *_] = lint_dashboard(tab, rules={"cards.distinct_icon_colors"})
    assert "section colour" in v.message


def test_open_sections_exempts_the_kpi_strip_the_main_tab_and_multiqc() -> None:
    tab = _good_child()
    assert lint_dashboard(tab, rules={"tab.open_sections"}) == []
    broken = _bad_child(_open_sections)
    broken["title"] = "MultiQC"
    assert lint_dashboard(broken, rules={"tab.open_sections"}) == []
    broken["title"] = "Alpha"
    broken["is_main_tab"] = True
    assert lint_dashboard(broken, rules={"tab.open_sections"}) == []


def test_height_floors_by_type() -> None:
    expected = {
        "card": 2,
        "table": 6,
        "figure": 4,
        "advanced_viz": 5,
        "multiqc": 4,
        "highlight": 4,
        "jbrowse": 9,
    }
    for kind, floor in expected.items():
        low = {
            "components": [
                {
                    "component_type": kind,
                    "tag": "t",
                    "layout": {"x": 0, "y": 0, "w": 8, "h": floor - 1},
                }
            ]
        }
        ok = {
            "components": [
                {"component_type": kind, "tag": "t", "layout": {"x": 0, "y": 0, "w": 8, "h": floor}}
            ]
        }
        assert [v.rule_id for v in lint_dashboard(low, rules={"layout.height_floor"})] == [
            "layout.height_floor"
        ], kind
        assert lint_dashboard(ok, rules={"layout.height_floor"}) == [], kind


def test_text_height_follows_the_body_estimate() -> None:
    body = "\n".join(f"- item {i}" for i in range(12))

    def tile(h: int, **layout: Any) -> Tab:
        return {
            "components": [
                {
                    "component_type": "text",
                    "tag": "t",
                    "body": body,
                    "layout": {"w": 8, "h": h, **layout},
                }
            ]
        }

    assert lint_dashboard(tile(1), rules={"layout.height_floor"})
    assert (
        lint_dashboard(tile(2), rules={"layout.height_floor"}) == []
    )  # autofit: half the estimate
    assert lint_dashboard(tile(2, fit="fixed"), rules={"layout.height_floor"})


def test_prose_helpers() -> None:
    assert count_sentences("One. Two. Three.") == 3
    assert prose_of("- a list item. Another one. Third.\nPlain.") == "Plain."


# ---------------------------------------------------------------------------
# Repair
# ---------------------------------------------------------------------------


def test_repair_leaves_a_clean_dashboard_alone() -> None:
    tab = _good_child()
    repaired, fixes = repair_dashboard(tab)
    assert repaired == tab
    assert fixes == []


def test_repair_does_not_touch_its_input() -> None:
    tab = _bad_child(_three_cards)
    before = copy.deepcopy(tab)
    repair_dashboard(tab)
    assert tab == before


def test_repair_raises_heights_and_pushes_the_rows_below() -> None:
    tab = {
        "grid_sections": [{"name": "S"}],
        "components": [
            {
                "component_type": "table",
                "tag": "t",
                "section": "S",
                "layout": {"x": 0, "y": 0, "w": 8, "h": 3},
            },
            {
                "component_type": "figure",
                "tag": "f",
                "section": "S",
                "layout": {"x": 0, "y": 3, "w": 8, "h": 4},
            },
        ],
    }
    repaired, fixes = repair_dashboard(tab)
    table, figure = repaired["components"]
    assert table["layout"]["h"] == 6
    assert figure["layout"]["y"] == 6  # pushed down by the 3 rows the table grew
    assert len(fixes) == 1 and "t: raised h from 3 to 6" in fixes[0]
    assert lint_dashboard(repaired, rules={"layout.height_floor"}) == []


def test_repair_replaces_em_dashes_but_not_names() -> None:
    tab = _good_child()
    _component(tab, "intro")["body"] = "Pick a group — then read the boxes.\nAlso a—b."
    tab["grid_sections"][0]["description"] = "Medians — per sample"
    tab["grid_sections"][1]["name"] = "Groups — boxes"
    repaired, fixes = repair_dashboard(tab)
    assert (
        _component(repaired, "intro")["body"] == "Pick a group – then read the boxes.\nAlso a, b."
    )
    assert repaired["grid_sections"][0]["description"] == "Medians – per sample"
    assert repaired["grid_sections"][1]["name"] == "Groups — boxes"  # a link target: left alone
    assert len(fixes) == 2
    [left] = lint_dashboard(repaired, rules={"prose.no_em_dash"})
    assert left.where == "section.name"


def test_repair_lays_three_cards_out_as_two_w4_and_moves_the_extra() -> None:
    tab = _bad_child(_three_cards)
    tab["components"].append(
        {
            "component_type": "figure",
            "tag": "below",
            "section": "At a glance",
            "description": "Lead.\n\nHow to read: look.",
            "layout": {"x": 0, "y": 2, "w": 8, "h": 4},
        }
    )
    repaired, fixes = repair_dashboard(tab)
    layouts = {t: _component(repaired, t)["layout"] for t in ("c1", "c2", "c3", "below")}
    assert (layouts["c1"]["x"], layouts["c1"]["w"]) == (0, 4)
    assert (layouts["c2"]["x"], layouts["c2"]["w"]) == (4, 4)
    assert (layouts["c3"]["x"], layouts["c3"]["y"], layouts["c3"]["w"]) == (0, 2, 4)
    assert layouts["below"]["y"] == 4  # pushed under the moved card
    assert any("3 cards on a 4-slot row" in f for f in fixes)
    assert lint_dashboard(repaired, rules={"kpi.row_layout"}) == []


def test_repair_widens_four_cards_to_w2_and_two_to_w4() -> None:
    four = _good_child()
    for c in four["components"]:
        if c.get("component_type") == "card":
            c["layout"]["w"] = 3
    repaired, fixes = repair_dashboard(four)
    cards = [c["layout"] for c in repaired["components"] if c.get("component_type") == "card"]
    assert [(c["x"], c["w"]) for c in cards] == [(0, 2), (2, 2), (4, 2), (6, 2)]
    assert fixes == ["section 'At a glance': laid the 4 cards out as 4 x w2"]

    two = _good_child()
    two["components"] = [c for c in two["components"] if c.get("tag") not in ("c3", "c4")]
    repaired, _ = repair_dashboard(two)
    assert lint_dashboard(repaired, rules={"kpi.row_layout"}) == []
    assert [
        c["layout"]["w"] for c in repaired["components"] if c.get("component_type") == "card"
    ] == [4, 4]


def test_repair_drops_forbidden_styling_keys() -> None:
    tab = _bad_child(
        lambda t: (
            _component(t, "c1").update(title_color="red", icon_style="badge"),
            _component(t, "box")["layout"].update(fit="fixed"),
        )
    )
    repaired, fixes = repair_dashboard(tab)
    assert "title_color" not in _component(repaired, "c1")
    assert "icon_style" not in _component(repaired, "c1")
    assert "fit" not in _component(repaired, "box")["layout"]
    assert len(fixes) == 2
    assert lint_dashboard(repaired, rules={"cards.legacy_styling", "layout.fit_fixed"}) == []


def test_repair_is_idempotent_and_handles_a_whole_document() -> None:
    doc = {
        "main_dashboard": _good_main(),
        "tabs": [
            _bad_child(_three_cards),
            _bad_child(lambda t: _component(t, "tbl")["layout"].update(h=2)),
        ],
    }
    once, fixes = repair_dashboard(doc)
    twice, again = repair_dashboard(once)
    assert fixes and again == []
    assert twice == once
    repaired_rules = {"kpi.row_layout", "layout.height_floor", "prose.no_em_dash"}
    assert lint_dashboard(once, rules=repaired_rules) == []


# ---------------------------------------------------------------------------
# prompt_spec
# ---------------------------------------------------------------------------


def test_prompt_spec_is_compact_and_follows_its_own_rules() -> None:
    spec = prompt_spec()
    assert 800 < len(spec) <= MAX_SPEC_CHARS
    assert "—" not in spec
    for needle in (
        "hero",
        "Key figures",
        "Findings",
        "How to read",
        "category_colors",
        "90 characters",
        "never 3",
        "3 sentences",
        "em dash",
        "tab_icon_color",
    ):
        assert needle.lower() in spec.lower(), needle
