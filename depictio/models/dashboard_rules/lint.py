"""Lint a dashboard against the authoring rules of ``depictio/projects/nf-core/RULES.md``.

Pure functions over the lite dict shape of a dashboard tab; no I/O, no database.
Every finding is a :class:`Violation` with a stable ``rule_id`` from
:data:`RULE_IDS`. ``error`` findings are rules the shipped templates all keep;
``warn`` findings are conventions a generator should follow but that a hand-made
dashboard may bend.

``lint_dashboard(doc, tabs=...)`` lints one tab; ``tabs`` are the other tabs of the
family, for the rules that look across tabs (a pinned table shown again, a tab hue
used twice). A whole ``{main_dashboard, tabs}`` YAML document is accepted as ``doc``
too and every tab of it is linted.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from depictio.models.dashboard_rules._common import (
    LEGACY_CARD_KEYS_FOR_REPAIR,
    Component,
    Tab,
    card_field,
    card_rows,
    components,
    config_of,
    display_of,
    grid_sections,
    height_floor,
    int_of,
    is_compact_card,
    is_main_tab,
    is_snake_case,
    label,
    layout_of,
    section_components,
    section_named,
    tab_title,
    text_fields,
    viz_kind,
)
from depictio.models.dashboard_rules.prose import (
    EM_DASH,
    MAX_INTRO_SENTENCES,
    max_sentences_per_paragraph,
)

Severity = Literal["error", "warn"]

# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

#: Every rule the lint can report: ``rule_id -> one-line statement of the rule``.
RULE_IDS: dict[str, str] = {
    "prose.no_em_dash": "No em dashes in reader-facing text (RULES 14).",
    "prose.sentences_per_paragraph": "At most 3 sentences per paragraph of a text tile (RULES 14).",
    "prose.forbidden_terms": "No forbidden term (megatest sample, gene, locus) in any text (RULES 14).",
    "section.description_length": "A section description is at most 90 characters (RULES 4).",
    "section.no_intro_text": "A child-tab section with a description has no intro text tile (RULES 4).",
    "tab.open_sections": "A child tab has at most 3 open detail sections after its KPI strip (RULES 4).",
    "tab.height_budget": "A child tab opens at most 20 grid rows of sections (RULES 11).",
    "tab.subtitle": "A child tab has a subtitle of at most 12 words (RULES 2).",
    "tab.intro_text": "A child tab opens on one unsectioned w8 intro text (RULES 4).",
    "tab.tab_group": "A child tab carries a tab_group (RULES 2).",
    "tab.local_filter": "A child tab has an open filter section on its own data (RULES 6).",
    "colours.tab_hue": "Every child tab has a tab_icon_color no other tab of the family uses (RULES 7).",
    "colours.section_hue": "A child tab's sections take its tab hue; only tables are gray (RULES 7).",
    "colours.category_colors_main_tab": "category_colors is declared on the main tab only (RULES 7).",
    "kpi.row_layout": "A row of cards is 4 x w2 or 2 x w4, never 3 cards (RULES 4, 5).",
    "kpi.strip_size": "A KPI strip is 4 cards, or 2 when fewer exist (RULES 4).",
    "overview.hero": "The Overview opens on an unsectioned hero text linking the run parameters (RULES 3).",
    "overview.how_to_read": "The Overview has a 'How to read' section of tab links (RULES 3).",
    "overview.how_to_read_bare": "How to read lists bare [Tab](tab:Tab) links, no question after them (RULES 3).",
    "tab.strip_name": "A child tab's first section is its '<Topic> at a glance' strip, icon mdi:counter (RULES 4).",
    "tables.collapsed": "A section holding a table starts collapsed (RULES 4).",
    "cards.description": "Every card has a description (RULES 5).",
    "cards.threshold_caption_value": "A threshold card's caption names its cut-off value (RULES 5, 17).",
    "figures.code_comment": "A code figure opens on a comment that says its encoding (RULES 14).",
    "overview.key_figures": "The Overview opens a Key figures section of headline cards (RULES 3).",
    "overview.findings": "The Overview Findings section has live values and figure rows of 2 x w4 (RULES 3).",
    "layout.height_floor": "Stored heights meet the floor of their component type (RULES 10).",
    "layout.fit_fixed": "Never write layout fit: fixed (RULES 10).",
    "layout.table_width": "Tables are full width, except beside their record card (RULES 10).",
    "layout.viz_width": "Advanced viz tiles are never w2 or narrower (RULES 8).",
    "viz.controls_placement": "No controls_placement header or rail on advanced viz (RULES 8).",
    "cards.distinct_icon_colors": "No two cards of a row share an icon colour (RULES 5).",
    "cards.icon_shade": "A card icon colour shade is 4 to 9 (RULES 5).",
    "cards.caption_with_secondary": "A card with a secondary layout has a caption (RULES 5).",
    "cards.legacy_styling": "No title_color, title_font_size, value_font_size or badge icons (RULES 5).",
    "cards.top_n_aggregation": "top_n only under an aggregation with a per-group meaning (RULES 5).",
    "cards.threshold_warn_side": "threshold_warn lies on the failing side of threshold_value (RULES 5).",
    "cards.no_mean_of_percentages": "No mean or median of a percentage column without a filter_expr (RULES 5).",
    "figures.description": "A figure, advanced viz or table has a description (RULES 14).",
    "figures.how_to_read": "A chart description has a 'How to read:' paragraph (RULES 14).",
    "figures.highlight_caption": "An Overview highlight has a caption (RULES 3).",
    "values.name": "A live value name is lowercase snake case, at most 12 characters (RULES 9).",
    "filters.group_col_in_filter_expr": "No filter_expr names {GROUP_COL} (RULES 13).",
    "tables.pinned_not_repeated": "A pinned table is not shown again in a tab (RULES 6).",
}


class Violation(BaseModel):
    """One finding: which rule, how bad, where, and what to change."""

    model_config = ConfigDict(frozen=True)

    rule_id: str
    severity: Severity
    where: str
    message: str

    @field_validator("rule_id")
    @classmethod
    def _known_rule(cls, value: str) -> str:
        if value not in RULE_IDS:
            raise ValueError(f"unknown rule id {value!r}; add it to RULE_IDS")
        return value

    def __str__(self) -> str:
        return f"[{self.severity}] {self.rule_id} {self.where}: {self.message}"


def _v(rule_id: str, severity: Severity, where: str, message: str) -> Violation:
    return Violation(rule_id=rule_id, severity=severity, where=where, message=message)


# ---------------------------------------------------------------------------
# Prose
# ---------------------------------------------------------------------------


def _check_no_em_dash(tab: Tab) -> list[Violation]:
    return [
        _v(
            "prose.no_em_dash",
            "error",
            where,
            f"em dash in '{text[:40]}...'; separate claim and context with ' – ' or a comma",
        )
        for where, text in text_fields(tab)
        if EM_DASH in text and ".values." not in where
    ]


def _check_sentences(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for c in components(tab, "text"):
        n = max_sentences_per_paragraph(str(c.get("body") or ""))
        if n > MAX_INTRO_SENTENCES:
            out.append(
                _v(
                    "prose.sentences_per_paragraph",
                    "error",
                    label(c),
                    f"{n} sentences in one paragraph (at most {MAX_INTRO_SENTENCES})",
                )
            )
    return out


def _check_forbidden_terms(tab: Tab, terms: Sequence[str]) -> list[Violation]:
    patterns = [
        (t, re.compile(rf"(?<!\w){re.escape(t)}(?!\w)", re.IGNORECASE)) for t in terms if t.strip()
    ]
    return [
        _v("prose.forbidden_terms", "error", where, f"'{term}'")
        for where, text in text_fields(tab)
        for term, pattern in patterns
        if pattern.search(text)
    ]


# ---------------------------------------------------------------------------
# Sections and tabs
# ---------------------------------------------------------------------------

MAX_SECTION_DESCRIPTION = 90
MAX_OPEN_DETAIL_SECTIONS = 3
MAX_OPEN_ROWS = 20
MAX_SUBTITLE_WORDS = 12


def _check_section_description(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for section in [*grid_sections(tab), *(tab.get("filter_sections") or [])]:
        if not isinstance(section, dict):
            continue
        description = str(section.get("description") or "")
        if len(description) > MAX_SECTION_DESCRIPTION:
            out.append(
                _v(
                    "section.description_length",
                    "error",
                    f"section '{section.get('name')}'",
                    f"description is {len(description)} characters (at most "
                    f"{MAX_SECTION_DESCRIPTION}); one sentence",
                )
            )
    return out


def _check_section_intro_text(tab: Tab) -> list[Violation]:
    if is_main_tab(tab):
        return []
    out: list[Violation] = []
    for c in components(tab, "text"):
        section = section_named(tab, c.get("section"))
        if section and str(section.get("description") or "").strip():
            out.append(
                _v(
                    "section.no_intro_text",
                    "warn",
                    label(c),
                    f"text tile inside section '{section.get('name')}', which has a description; "
                    "the description is the section's intro",
                )
            )
    return out


def _is_open(section: dict[str, Any]) -> bool:
    return not section.get("collapsed")


def _is_kpi_strip(tab: Tab, section: dict[str, Any]) -> bool:
    tiles = [c for c in section_components(tab, section.get("name")) if c.get("component_type")]
    return bool(tiles) and all(c.get("component_type") == "card" for c in tiles)


def _check_open_sections(tab: Tab) -> list[Violation]:
    if is_main_tab(tab) or tab_title(tab) == "MultiQC":
        return []
    detail = [
        s
        for s in grid_sections(tab)
        if _is_open(s) and section_components(tab, s.get("name")) and not _is_kpi_strip(tab, s)
    ]
    if len(detail) <= MAX_OPEN_DETAIL_SECTIONS:
        return []
    return [
        _v(
            "tab.open_sections",
            "error",
            tab_title(tab),
            f"{len(detail)} open detail sections ({', '.join(str(s.get('name')) for s in detail)}); "
            f"keep at most {MAX_OPEN_DETAIL_SECTIONS} open and collapse the rest",
        )
    ]


def _section_rows(tab: Tab, name: Any) -> int:
    return max(
        (
            (int_of(layout_of(c).get("y")) or 0) + (int_of(layout_of(c).get("h")) or 0)
            for c in section_components(tab, name)
        ),
        default=0,
    )


def _check_height_budget(tab: Tab) -> list[Violation]:
    if is_main_tab(tab):
        return []
    rows = sum(_section_rows(tab, s.get("name")) for s in grid_sections(tab) if _is_open(s))
    if rows <= MAX_OPEN_ROWS:
        return []
    return [
        _v(
            "tab.height_budget",
            "warn",
            tab_title(tab),
            f"{rows} grid rows open by default (at most {MAX_OPEN_ROWS}); collapse details and tables",
        )
    ]


def _check_subtitle(tab: Tab) -> list[Violation]:
    if is_main_tab(tab):
        return []
    subtitle = str(tab.get("subtitle") or "").strip()
    if not subtitle:
        return [
            _v(
                "tab.subtitle",
                "warn",
                tab_title(tab),
                "child tab without a subtitle (the question it answers)",
            )
        ]
    words = len(subtitle.split())
    if words > MAX_SUBTITLE_WORDS:
        return [
            _v(
                "tab.subtitle",
                "error",
                tab_title(tab),
                f"subtitle is {words} words (at most {MAX_SUBTITLE_WORDS})",
            )
        ]
    return []


def _check_intro_text(tab: Tab) -> list[Violation]:
    if is_main_tab(tab):
        return []
    intros = [
        c
        for c in components(tab, "text")
        if not c.get("section") and int_of(layout_of(c).get("w")) in (None, 8)
    ]
    if intros:
        return []
    return [
        _v(
            "tab.intro_text",
            "warn",
            tab_title(tab),
            "no unsectioned w8 text tile: open the tab on one intro (method, how to read)",
        )
    ]


# ---------------------------------------------------------------------------
# Colours
# ---------------------------------------------------------------------------


def _check_category_colors(tab: Tab) -> list[Violation]:
    if is_main_tab(tab) or not tab.get("category_colors"):
        return []
    return [
        _v(
            "colours.category_colors_main_tab",
            "error",
            tab_title(tab),
            "child tab declares category_colors; declare it once on the main tab",
        )
    ]


def _check_tab_hue(tab: Tab, others: Sequence[Tab]) -> list[Violation]:
    if is_main_tab(tab):
        return []
    hue = tab.get("tab_icon_color")
    if not hue:
        return [_v("colours.tab_hue", "warn", tab_title(tab), "child tab without a tab_icon_color")]
    clash = [tab_title(o) for o in others if o is not tab and o.get("tab_icon_color") == hue]
    if clash:
        return [
            _v(
                "colours.tab_hue",
                "error",
                tab_title(tab),
                f"tab_icon_color '{hue}' is also used by {', '.join(clash)}",
            )
        ]
    return []


def _check_tab_group(tab: Tab) -> list[Violation]:
    if is_main_tab(tab) or tab.get("tab_group"):
        return []
    return [_v("tab.tab_group", "warn", tab_title(tab), "child tab without a tab_group")]


def _check_local_filter(tab: Tab) -> list[Violation]:
    if is_main_tab(tab) or tab_title(tab) == "MultiQC":
        return []
    local = {
        str(s.get("name"))
        for s in tab.get("filter_sections") or []
        if isinstance(s, dict) and not s.get("persistent") and not s.get("collapsed")
    }
    filters = [c for c in components(tab, "interactive") if c.get("section") in local]
    if filters or not components(tab):
        return []
    if all(c.get("component_type") == "multiqc" for c in components(tab)):
        return []
    return [
        _v(
            "tab.local_filter",
            "warn",
            tab_title(tab),
            "no open tab-local filter section: filter on a column of the tab's own data",
        )
    ]


def _check_section_hue(tab: Tab) -> list[Violation]:
    hue = tab.get("tab_icon_color")
    if is_main_tab(tab) or not hue:
        return []
    out: list[Violation] = []
    for section in grid_sections(tab):
        members = section_components(tab, section.get("name"))
        if not members:
            continue
        color = section.get("color")
        if all(c.get("component_type") == "table" for c in members):
            continue  # tables stay gray
        if color != hue:
            out.append(
                _v(
                    "colours.section_hue",
                    "warn",
                    f"section '{section.get('name')}'",
                    f"colour {color or 'unset'}, tab hue is {hue}",
                )
            )
    return out


def _check_strip_size(tab: Tab) -> list[Violation]:
    if is_main_tab(tab) or tab_title(tab) == "MultiQC":
        return []
    grid = grid_sections(tab)
    if not grid:
        return []
    first = grid[0]
    members = [c for c in section_components(tab, first.get("name")) if c.get("component_type")]
    if not members or not all(c.get("component_type") == "card" for c in members):
        return []
    slots = sum(len(r.slots) for r in card_rows(tab) if r.section == first.get("name"))
    if slots in (0, 2, 4):
        return []
    return [
        _v(
            "kpi.strip_size",
            "warn",
            f"section '{first.get('name')}'",
            f"KPI strip of {slots} card(s); use 4 cards w2 (or 2 cards w4)",
        )
    ]


# ---------------------------------------------------------------------------
# Cards
# ---------------------------------------------------------------------------

#: Aggregations whose top_n breakdown means something (card_breakdown.py).
TOP_N_AGGREGATIONS = frozenset(
    {
        "sum",
        "count",
        "nunique",
        "max",
        "min",
        "average",
        "mean",
        "median",
        "range",
        "variance",
        "std_dev",
    }
)
PERCENT_COLUMN_RE = re.compile(r"(_pct|percent|_frac)$", re.IGNORECASE)
MEAN_AGGREGATIONS = frozenset({"average", "mean", "median"})
LEGACY_CARD_KEYS = LEGACY_CARD_KEYS_FOR_REPAIR
MIN_ICON_SHADE = 4
MAX_ICON_SHADE = 9


def _check_kpi_rows(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for row in card_rows(tab):
        if all(is_compact_card(tab, c) for c in row.cards):
            continue
        n = len(row.slots)
        widths = [s.w for s in row.slots]
        where = f"section '{row.section}'" if row.section else f"row y={row.y}"
        if n == 3:
            problem = "3 cards on a 4-slot row; use 4 cards w2 or 2 cards w4"
        elif n == 4 and any(w != 2 for w in widths):
            problem = f"4 cards with widths {widths}; each is w2"
        elif n == 2 and any(w != 4 for w in widths):
            problem = f"2 cards with widths {widths}; each is w4"
        elif n > 4:
            problem = f"{n} cards in one row; at most 4 (w2 each)"
        else:
            continue
        out.append(_v("kpi.row_layout", "error", where, problem))
    return out


def _effective_icon_color(tab: Tab, c: Component) -> str | None:
    explicit = card_field(c, "icon_color")
    if explicit:
        return str(explicit)
    section = section_named(tab, c.get("section"))
    colour = (section or {}).get("color")
    return f"section:{colour}" if colour else None


def _check_distinct_icon_colors(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for row in card_rows(tab):
        if len(row.slots) < 2:
            continue
        seen: dict[str, str] = {}
        for slot in row.slots:
            colour = _effective_icon_color(tab, slot.cards[0])
            if colour is None:
                continue
            tag = label(slot.cards[0])
            if colour in seen:
                shown = colour.removeprefix("section:") + (
                    " (the section colour)" if colour.startswith("section:") else ""
                )
                out.append(
                    _v(
                        "cards.distinct_icon_colors",
                        "error",
                        tag,
                        f"icon colour {shown} is also on {seen[colour]}; give each card of a "
                        "strip its own colour, the first the tab hue",
                    )
                )
            else:
                seen[colour] = tag
    return out


_SHADE_RE = re.compile(r"^[a-zA-Z]+\.(\d+)$")


def _check_icon_shade(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for c in components(tab, "card"):
        match = _SHADE_RE.match(str(card_field(c, "icon_color") or ""))
        if match and not MIN_ICON_SHADE <= int(match.group(1)) <= MAX_ICON_SHADE:
            out.append(
                _v(
                    "cards.icon_shade",
                    "warn",
                    label(c),
                    f"icon colour {card_field(c, 'icon_color')}: shades {MIN_ICON_SHADE} to "
                    f"{MAX_ICON_SHADE} only (lighter ones vanish on the light theme)",
                )
            )
    return out


def _check_caption_with_secondary(tab: Tab) -> list[Violation]:
    return [
        _v(
            "cards.caption_with_secondary",
            "warn",
            label(c),
            f"secondary_layout {c.get('secondary_layout')} without a caption saying what it shows",
        )
        for c in components(tab, "card")
        if c.get("secondary_layout") not in (None, "", "none") and not card_field(c, "caption")
    ]


def _check_legacy_styling(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for c in components(tab, "card"):
        keys = [k for k in LEGACY_CARD_KEYS if card_field(c, k) is not None]
        if card_field(c, "icon_style") == "badge":
            keys.append("icon_style: badge")
        if keys:
            out.append(_v("cards.legacy_styling", "error", label(c), f"remove {', '.join(keys)}"))
    return out


def _check_top_n(tab: Tab) -> list[Violation]:
    return [
        _v("cards.top_n_aggregation", "error", label(c), f"top_n under {c.get('aggregation')}")
        for c in components(tab, "card")
        if c.get("secondary_layout") == "top_n" and c.get("aggregation") not in TOP_N_AGGREGATIONS
    ]


def _check_threshold_side(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for c in components(tab, "card"):
        warn, value = c.get("threshold_warn"), c.get("threshold_value")
        if warn is None or value is None:
            continue
        direction = c.get("threshold_direction") or "min"
        # min: at-least passes, so the warn band sits below the cut-off.
        ok = warn < value if direction == "min" else warn > value
        if not ok:
            out.append(
                _v(
                    "cards.threshold_warn_side",
                    "error",
                    label(c),
                    f"threshold_warn {warn} on the passing side of {direction} {value}",
                )
            )
    return out


def _check_mean_of_percentages(tab: Tab) -> list[Violation]:
    return [
        _v(
            "cards.no_mean_of_percentages",
            "warn",
            label(c),
            f"{c.get('aggregation')} of {c.get('column_name')}",
        )
        for c in components(tab, "card")
        if c.get("aggregation") in MEAN_AGGREGATIONS
        and PERCENT_COLUMN_RE.search(str(c.get("column_name") or ""))
        and not c.get("filter_expr")
    ]


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------


def _check_key_figures(tab: Tab) -> list[Violation]:
    if not is_main_tab(tab):
        return []
    section = next(
        (s for s in grid_sections(tab) if str(s.get("name")).strip().lower() == "key figures"), None
    )
    if section is None:
        return [_v("overview.key_figures", "warn", tab_title(tab), "no 'Key figures' section")]
    name = section.get("name")
    cards = [c for c in section_components(tab, name) if c.get("component_type") == "card"]
    out: list[Violation] = []
    if not cards:
        return [_v("overview.key_figures", "error", f"section '{name}'", "no cards in Key figures")]
    if section.get("card_variant") != "headline" and not all(
        c.get("variant") == "headline" for c in cards
    ):
        out.append(
            _v(
                "overview.key_figures",
                "warn",
                f"section '{name}'",
                "cards are not card_variant: headline",
            )
        )
    for c in cards:
        missing = [
            k for k in ("caption", "link", "description") if not (c.get(k) or display_of(c).get(k))
        ]
        if missing:
            out.append(
                _v(
                    "overview.key_figures",
                    "warn",
                    label(c),
                    f"headline card without {', '.join(missing)}",
                )
            )
    return out


_PARAMS_LINK_RE = re.compile(r"\]\(params:")
_TAB_LINK_RE = re.compile(r"\]\(tab:")


def _check_hero(tab: Tab) -> list[Violation]:
    if not is_main_tab(tab):
        return []
    heroes = [
        c
        for c in components(tab, "text")
        if not c.get("section") and _PARAMS_LINK_RE.search(str(c.get("body") or ""))
    ]
    if heroes:
        return []
    return [
        _v(
            "overview.hero",
            "warn",
            tab_title(tab),
            "no unsectioned hero text with a [Run parameters](params:) link",
        )
    ]


def _check_how_to_read(tab: Tab) -> list[Violation]:
    if not is_main_tab(tab):
        return []
    sections = [s for s in grid_sections(tab) if "how to read" in str(s.get("name")).lower()]
    for section in sections:
        for c in section_components(tab, section.get("name")):
            if c.get("component_type") == "text" and _TAB_LINK_RE.search(str(c.get("body") or "")):
                return []
    return [
        _v(
            "overview.how_to_read",
            "warn",
            tab_title(tab),
            "no 'How to read this dashboard' section with a text of [Tab](tab:Tab) links",
        )
    ]


def _check_how_to_read_bare(tab: Tab) -> list[Violation]:
    if not is_main_tab(tab):
        return []
    out: list[Violation] = []
    for section in grid_sections(tab):
        if "how to read" not in str(section.get("name")).lower():
            continue
        for c in section_components(tab, section.get("name")):
            for line in str(c.get("body") or "").splitlines():
                if _TAB_LINK_RE.search(line) and re.search(r"\)\s*:\s*\S", line):
                    out.append(
                        _v(
                            "overview.how_to_read_bare",
                            "warn",
                            label(c),
                            f"'{line.strip()[:60]}': list the tab as a bare link; its header "
                            "already asks the question",
                        )
                    )
    return out


STRIP_SUFFIX = "at a glance"
MULTIQC_TAB = "MultiQC"


def _check_strip_name(tab: Tab) -> list[Violation]:
    if is_main_tab(tab) or tab_title(tab) == MULTIQC_TAB or not components(tab, "card"):
        return []
    sections = grid_sections(tab)
    if not sections:
        return []
    first = sections[0]
    name = str(first.get("name") or "")
    if name.lower().endswith(STRIP_SUFFIX) and first.get("icon") in (None, "mdi:counter"):
        return []
    return [
        _v(
            "tab.strip_name",
            "warn",
            tab_title(tab),
            f"first section '{name}': open on '<Topic> at a glance' (icon mdi:counter), "
            "as every shipped template does",
        )
    ]


def _check_tables_collapsed(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for section in grid_sections(tab):
        if section.get("collapsed") or section.get("persistent"):
            continue
        tables = [
            c
            for c in section_components(tab, section.get("name"))
            if c.get("component_type") == "table"
        ]
        if tables:
            out.append(
                _v(
                    "tables.collapsed",
                    "warn",
                    str(section.get("name")),
                    "a section holding a table starts collapsed ('<Topic> tables', gray)",
                )
            )
    return out


def _check_card_description(tab: Tab) -> list[Violation]:
    return [
        _v("cards.description", "warn", label(c), "no description: one sentence on the number")
        for c in components(tab, "card")
        if not str(c.get("description") or "").strip()
    ]


#: A cut-off, in digits or in words ("called by two libraries or more").
_DIGIT_RE = re.compile(
    r"\d|\b(one|two|three|four|five|six|seven|eight|nine|ten|twice|half)\b", re.IGNORECASE
)


def _check_threshold_caption(tab: Tab) -> list[Violation]:
    return [
        _v(
            "cards.threshold_caption_value",
            "warn",
            label(c),
            "threshold caption names no value: say the cut-off and where it comes from",
        )
        for c in components(tab, "card")
        if card_field(c, "secondary_layout") == "threshold"
        and not _DIGIT_RE.search(str(card_field(c, "caption") or ""))
    ]


def _check_code_comment(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for c in components(tab, "figure"):
        if c.get("mode") != "code":
            continue
        code = str(c.get("code_content") or "").lstrip()
        if code and not code.startswith("#"):
            out.append(
                _v(
                    "figures.code_comment",
                    "warn",
                    label(c),
                    "code figure opens on code: start with a '# ...' line saying the encoding",
                )
            )
    return out


FIGURE_TYPES = ("highlight", "figure", "advanced_viz")


def _check_findings(tab: Tab) -> list[Violation]:
    if not is_main_tab(tab):
        return []
    section = next(
        (s for s in grid_sections(tab) if str(s.get("name")).strip().lower() == "findings"), None
    )
    if section is None:
        return [_v("overview.findings", "warn", tab_title(tab), "no 'Findings' section")]
    name = section.get("name")
    tiles = section_components(tab, name)
    out: list[Violation] = []
    if not any(c.get("component_type") == "text" and c.get("values") for c in tiles):
        out.append(
            _v(
                "overview.findings",
                "warn",
                f"section '{name}'",
                "no findings text with live values:",
            )
        )
    figures = [c for c in tiles if c.get("component_type") in FIGURE_TYPES]
    rows: dict[int, list[Component]] = {}
    for c in figures:
        rows.setdefault(int_of(layout_of(c).get("y")) or 0, []).append(c)
    for y, row in sorted(rows.items()):
        widths = [int_of(layout_of(c).get("w")) for c in row]
        if widths != [4, 4]:
            out.append(
                _v(
                    "overview.findings",
                    "warn",
                    f"section '{name}' row y={y}",
                    f"figure row has widths {widths}; fill the width with two w4 tiles",
                )
            )
    return out


def _check_highlight_caption(tab: Tab) -> list[Violation]:
    return [
        _v("figures.highlight_caption", "warn", label(c), "highlight without a caption")
        for c in components(tab, "highlight")
        if not str(c.get("caption") or "").strip()
    ]


# ---------------------------------------------------------------------------
# Layout and figures
# ---------------------------------------------------------------------------


def _check_height_floor(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for c in components(tab):
        h = int_of(layout_of(c).get("h"))
        floor = height_floor(tab, c)
        if h is None or floor is None or h >= floor:
            continue
        out.append(
            _v(
                "layout.height_floor",
                "error",
                label(c),
                f"{c.get('component_type')} h={h}, floor is {floor}",
            )
        )
    return out


def _check_fit_fixed(tab: Tab) -> list[Violation]:
    return [
        _v("layout.fit_fixed", "error", label(c), "layout fit: fixed; the viewer autofits, drop it")
        for c in components(tab)
        if layout_of(c).get("fit") == "fixed"
    ]


def _check_table_width(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for c in components(tab, "table"):
        w = int_of(layout_of(c).get("w"))
        if w is None or w >= 8:
            continue
        beside_card = any(
            o is not c and viz_kind(o) == "record_card"
            for o in section_components(tab, c.get("section") or None)
        )
        if beside_card and w >= 5:
            continue
        out.append(
            _v("layout.table_width", "warn", label(c), f"table w{w}; tables are full width (w8)")
        )
    return out


def _check_viz_width(tab: Tab) -> list[Violation]:
    return [
        _v(
            "layout.viz_width",
            "error",
            label(c),
            f"advanced viz w{layout_of(c).get('w')}; use w3 to w8",
        )
        for c in components(tab, "advanced_viz")
        if (int_of(layout_of(c).get("w")) or 3) <= 2
    ]


def _check_controls_placement(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    bad = ("header", "rail")
    if tab.get("advanced_viz_controls") in bad:
        out.append(
            _v(
                "viz.controls_placement",
                "error",
                tab_title(tab),
                f"advanced_viz_controls: {tab['advanced_viz_controls']}",
            )
        )
    for c in components(tab, "advanced_viz"):
        config = config_of(c)
        for value in (c.get("controls_placement"), config.get("controls_placement")):
            if value in bad:
                out.append(
                    _v(
                        "viz.controls_placement",
                        "error",
                        label(c),
                        f"controls_placement {value}; leave it unset, the dock follows the width",
                    )
                )
                break
    return out


CHART_TYPES = ("figure", "advanced_viz", "table")


def _check_figure_description(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for c in components(tab):
        if c.get("component_type") not in CHART_TYPES:
            continue
        description = str(c.get("description") or "")
        if not description.strip():
            out.append(
                _v(
                    "figures.description",
                    "warn",
                    label(c),
                    "no description: lead, 'How to read:', annotations, 'Source:'",
                )
            )
        elif c.get("component_type") != "table" and "how to read" not in description.lower():
            out.append(
                _v(
                    "figures.how_to_read",
                    "warn",
                    label(c),
                    "description has no 'How to read:' paragraph",
                )
            )
    return out


# ---------------------------------------------------------------------------
# Values and filters
# ---------------------------------------------------------------------------

MAX_VALUE_NAME = 12


def _check_value_names(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for c in components(tab):
        for name in c.get("values") or {}:
            name = str(name)
            if not is_snake_case(name) or len(name) > MAX_VALUE_NAME:
                out.append(
                    _v(
                        "values.name",
                        "error",
                        label(c),
                        f"value '{name}': lowercase snake case, at most {MAX_VALUE_NAME} characters",
                    )
                )
    return out


def _check_group_col_in_filter_expr(tab: Tab) -> list[Violation]:
    out: list[Violation] = []
    for c in components(tab):
        exprs = [("filter_expr", c.get("filter_expr"))] + [
            (f"values.{name}", spec.get("filter_expr"))
            for name, spec in (c.get("values") or {}).items()
            if isinstance(spec, dict)
        ]
        out += [
            _v("filters.group_col_in_filter_expr", "error", f"{label(c)}.{where}", str(expr))
            for where, expr in exprs
            if expr and "{GROUP_COL}" in str(expr)
        ]
    return out


# ---------------------------------------------------------------------------
# Across tabs
# ---------------------------------------------------------------------------


def _pinned_section_names(tab: Tab) -> set[str]:
    return {str(s["name"]) for s in grid_sections(tab) if s.get("pin") and s.get("name")}


def _table_key(c: Component) -> tuple[str, str]:
    return str(c.get("data_collection_tag")), str(c.get("use") or "")


def _check_pinned_table_repeats(tab: Tab, family: Sequence[Tab]) -> list[Violation]:
    pinned: dict[tuple[str, str], str] = {}
    for member in [tab, *family]:
        names = _pinned_section_names(member)
        for c in components(member, "table"):
            if c.get("section") in names:
                pinned.setdefault(_table_key(c), label(c))
    names = _pinned_section_names(tab)
    return [
        _v(
            "tables.pinned_not_repeated",
            "error",
            label(c),
            f"repeats pinned table {pinned[_table_key(c)]}",
        )
        for c in components(tab, "table")
        if c.get("section") not in names and _table_key(c) in pinned
    ]


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


_Check = Callable[[Tab, Sequence[Tab], Sequence[str]], list[Violation]]


def _plain(fn: Callable[[Tab], list[Violation]]) -> _Check:
    return lambda tab, _family, _terms: fn(tab)


#: ``(rule ids the check can report, the check)``; ``rules=`` skips the others.
_CHECKS: list[tuple[frozenset[str], _Check]] = [
    (frozenset({"prose.no_em_dash"}), _plain(_check_no_em_dash)),
    (frozenset({"prose.sentences_per_paragraph"}), _plain(_check_sentences)),
    (frozenset({"prose.forbidden_terms"}), lambda t, _f, terms: _check_forbidden_terms(t, terms)),
    (frozenset({"section.description_length"}), _plain(_check_section_description)),
    (frozenset({"section.no_intro_text"}), _plain(_check_section_intro_text)),
    (frozenset({"tab.open_sections"}), _plain(_check_open_sections)),
    (frozenset({"tab.height_budget"}), _plain(_check_height_budget)),
    (frozenset({"tab.subtitle"}), _plain(_check_subtitle)),
    (frozenset({"tab.intro_text"}), _plain(_check_intro_text)),
    (frozenset({"colours.category_colors_main_tab"}), _plain(_check_category_colors)),
    (frozenset({"colours.tab_hue"}), lambda t, family, _terms: _check_tab_hue(t, family)),
    (frozenset({"kpi.row_layout"}), _plain(_check_kpi_rows)),
    (frozenset({"cards.distinct_icon_colors"}), _plain(_check_distinct_icon_colors)),
    (frozenset({"cards.icon_shade"}), _plain(_check_icon_shade)),
    (frozenset({"cards.caption_with_secondary"}), _plain(_check_caption_with_secondary)),
    (frozenset({"cards.legacy_styling"}), _plain(_check_legacy_styling)),
    (frozenset({"cards.top_n_aggregation"}), _plain(_check_top_n)),
    (frozenset({"cards.threshold_warn_side"}), _plain(_check_threshold_side)),
    (frozenset({"cards.no_mean_of_percentages"}), _plain(_check_mean_of_percentages)),
    (frozenset({"tab.tab_group"}), _plain(_check_tab_group)),
    (frozenset({"tab.local_filter"}), _plain(_check_local_filter)),
    (frozenset({"colours.section_hue"}), _plain(_check_section_hue)),
    (frozenset({"kpi.strip_size"}), _plain(_check_strip_size)),
    (frozenset({"overview.hero"}), _plain(_check_hero)),
    (frozenset({"overview.how_to_read"}), _plain(_check_how_to_read)),
    (frozenset({"overview.how_to_read_bare"}), _plain(_check_how_to_read_bare)),
    (frozenset({"tab.strip_name"}), _plain(_check_strip_name)),
    (frozenset({"tables.collapsed"}), _plain(_check_tables_collapsed)),
    (frozenset({"cards.description"}), _plain(_check_card_description)),
    (frozenset({"cards.threshold_caption_value"}), _plain(_check_threshold_caption)),
    (frozenset({"figures.code_comment"}), _plain(_check_code_comment)),
    (frozenset({"overview.key_figures"}), _plain(_check_key_figures)),
    (frozenset({"overview.findings"}), _plain(_check_findings)),
    (frozenset({"figures.highlight_caption"}), _plain(_check_highlight_caption)),
    (frozenset({"layout.height_floor"}), _plain(_check_height_floor)),
    (frozenset({"layout.fit_fixed"}), _plain(_check_fit_fixed)),
    (frozenset({"layout.table_width"}), _plain(_check_table_width)),
    (frozenset({"layout.viz_width"}), _plain(_check_viz_width)),
    (frozenset({"viz.controls_placement"}), _plain(_check_controls_placement)),
    (frozenset({"figures.description", "figures.how_to_read"}), _plain(_check_figure_description)),
    (frozenset({"values.name"}), _plain(_check_value_names)),
    (
        frozenset({"filters.group_col_in_filter_expr"}),
        _plain(_check_group_col_in_filter_expr),
    ),
    (
        frozenset({"tables.pinned_not_repeated"}),
        lambda t, family, _terms: _check_pinned_table_repeats(t, family),
    ),
]


def _lint_tab(
    tab: Tab,
    family: Sequence[Tab],
    forbidden_terms: Sequence[str],
    rules: Collection[str] | None,
) -> list[Violation]:
    out: list[Violation] = []
    for ids, check in _CHECKS:
        if rules is None or not ids.isdisjoint(rules):
            out += check(tab, family, forbidden_terms)
    return [v for v in out if rules is None or v.rule_id in rules]


def lint_dashboard(
    doc: dict[str, Any],
    *,
    tabs: list[dict[str, Any]] | None = None,
    forbidden_terms: Sequence[str] = (),
    rules: Collection[str] | None = None,
) -> list[Violation]:
    """Lint one dashboard tab (or a whole ``{main_dashboard, tabs}`` document).

    ``tabs``: the other tabs of the family, for the rules that look across tabs.
    ``forbidden_terms``: words that must not appear in any text (a megatest's sample
    names, genes, loci). ``rules``: restrict the result to these rule ids.
    """
    if "main_dashboard" in doc:
        main = doc.get("main_dashboard") or {}
        members = [main, *(t for t in doc.get("tabs") or [] if isinstance(t, dict))]
        found: list[Violation] = []
        for tab in members:
            found += _lint_tab(tab, [m for m in members if m is not tab], forbidden_terms, rules)
    else:
        family = [t for t in (tabs or []) if isinstance(t, dict) and t is not doc]
        return _lint_tab(doc, family, forbidden_terms, rules)
    return found
