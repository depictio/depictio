"""The skeleton of a composed dashboard: the Overview and the child-tab chrome of RULES.md.

``compose`` finds what the catalog recognises and renders its tiles (cards, figures,
tables). This module lays them out the way ``nf-core/RULES.md`` asks, from plain inputs
and with no I/O: the Overview (hero, study and run, pipeline steps, about, key figures,
findings, how to read, sample sheet), and for each child tab its subtitle (a question),
group, intro text and KPI strip.

Everything written is a deterministic default, so the template is valid and follows the
rules as it stands. Every part whose content depends on the data (a key figure, an intro,
the findings, a caption) is also returned as a :class:`~.slots.Slot`: an AI filler may
replace that value and nothing else (colours, layout and sections never come from it).

Nothing here imports ``depictio.cli`` or ``depictio.api``.
"""

from __future__ import annotations

import copy
import hashlib
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from depictio.models.components.text_layout import estimate_text_rows
from depictio.models.dashboard_rules._common import MAX_STRIP_ROWS
from depictio.models.dashboard_rules.slots import Slot

Tagger = Callable[[str], str]

DATA_QC = "Data & QC"
MAX_SECTION_DESCRIPTION = 90
MAX_SUBTITLE_WORDS = 12
MAX_TABS_PER_GROUP = 5
#: The same cap for a large run (see ``tab_plan.is_large_run``): a plan may then hold
#: three analysis groups of up to six tabs.
LARGE_MAX_TABS_PER_GROUP = 6
MAX_STEPS = 6
MAX_INTRO_CHARS = 900  # a tab intro: 4 to 6 short sentences, two paragraphs of at most 3
MIN_FIGURE_POINTS = 10  # RULES 14: fewer points than this make a useless scatter

#: Mantine hues a tab may take when its stage's own is taken. Not orange (the MultiQC
#: tab's), gray (the data-free colour) or brandPrimary (the Overview's).
FALLBACK_HUES = (
    "teal",
    "blue",
    "cyan",
    "grape",
    "green",
    "pink",
    "violet",
    "indigo",
    "red",
    "yellow",
    "lime",
)
RESERVED_HUES = frozenset({"orange", "gray", "dark", "brandPrimary"})
#: Colours the cards of a strip take after the first, which wears the tab hue (RULES 5:
#: four distinct named colours, as 40 of the 43 shipped templates do).
STRIP_COLORS = ("teal", "grape", "orange", "indigo", "blue", "cyan", "violet", "green", "pink")


def strip_colors(hue: str, n: int) -> list[str]:
    """``n`` distinct Mantine colours for a row of cards: the tab hue, then others."""
    others = [c for c in STRIP_COLORS if c != hue]
    return [hue, *others][:n]


STAGE_QUESTIONS: dict[str, str] = {
    "qc": "How good is each sample or assembly?",
    "alignment": "How well do the reads align, and how deeply?",
    "quantification": "How much of each feature is there?",
    "peaks": "Where are the peaks, and how strong?",
    "variants": "Which variants were called, and how reliable?",
    "fusions": "Which fusions were found, and how well supported?",
    "taxonomy": "Which taxa are present, and how abundant?",
    "annotation": "How are the features annotated?",
    "immune": "Which immune receptors are present?",
    "differential": "What changes between conditions?",
    "benchmarking": "How accurate are the calls?",
    "other": "What else did the run write?",
}
MULTIQC_QUESTION = "What does the MultiQC report say about each sample?"
OTHER_DATA_QUESTION = "What do the other tables of the run show?"

#: Point-drawing figures: with fewer than MIN_FIGURE_POINTS rows they say nothing.
SCATTER_VISU_TYPES = frozenset({"scatter"})
SCATTER_VIZ_KINDS = frozenset(
    {
        "scatter_xy",
        "volcano",
        "manhattan",
        "ma",
        "qq",
        "embedding",
        "knee_plot",
        "ranked_distribution",
    }
)
#: Advanced viz a w4 highlight cannot draw readably (RULES 3).
NOT_HIGHLIGHTABLE = frozenset(
    {
        "genome_view",
        "upset_plot",
        "complex_heatmap",
        "phylogenetic",
        "coverage_track",
        "record_card",
        "ranked_table",
        "molecule_3d",
        "msa",
        "pedigree",
        "oncoplot",
        "contact_map",
    }
)

_AGG_WORDS = {
    "average": "mean",
    "mean": "mean",
    "median": "median",
    "sum": "total",
    "min": "lowest",
    "max": "highest",
    "count": "rows",
    "nunique": "distinct values",
    "std_dev": "standard deviation",
    "variance": "variance",
    "range": "range",
    "mode": "most common value",
}


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


@dataclass
class ToolInfo:
    name: str
    description: str = ""
    homepage: str = ""


@dataclass
class CollectionInfo:
    tag: str
    columns: dict[str, str] = field(default_factory=dict)  # column -> dtype
    description: str = ""
    n_rows: int | None = None
    tool: str = ""
    #: Distinct values per column, when known (a grouping colour is told by it).
    n_unique: dict[str, int] = field(default_factory=dict)


@dataclass
class TabInfo:
    """A child tab, as the composer built it: who wrote it and what it reads."""

    title: str
    stage: str = "other"
    kind: str = "stage"  # stage | multiqc | other
    hue: str = "teal"
    icon: str = "mdi:folder-outline"
    tools: list[ToolInfo] = field(default_factory=list)
    collections: list[CollectionInfo] = field(default_factory=list)
    group: str = ""
    order: int = 0
    # A subject tab split off its stage (Sample space, Agreement...) asks its own question.
    question: str = ""
    # The group a tab plan put it in (RULES 2), kept by ``assign_groups``.
    planned_group: str = ""

    @property
    def slug(self) -> str:
        return slugify(self.title)


@dataclass
class RunInfo:
    title: str  # the project's name
    pipeline: str | None = None  # "nf-core/bacass"
    version: str | None = None
    engine: str | None = None
    source: str = ""  # the results directory's name

    @property
    def label(self) -> str:
        return self.pipeline or self.title


@dataclass
class SampleInfo:
    """The run's samples: a collection to count them in and to filter by."""

    collection: str
    column: str = "sample"
    group_column: str | None = None
    table: bool = True  # False: the filter reads a MultiQC report, there is no sheet to show
    columns: dict[str, str] = field(default_factory=lambda: {"sample": "object"})


@dataclass
class HeadlineCard:
    """A card a tab shows that the Overview may repeat as a key figure."""

    component: dict[str, Any]
    tab: str
    tool: str = ""
    output_label: str = ""
    headline: bool = True


@dataclass
class Overview:
    main: dict[str, Any]
    slots: list[Slot]
    key_figures: list[dict[str, Any]]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "tab"


def _label(column: Any) -> str:
    return re.sub(r"[_\s]+", " ", str(column or "")).strip().lower()


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:] if text and not text[:2].isupper() else text


def short_text(text: str, limit: int = MAX_SECTION_DESCRIPTION) -> str:
    """``text`` cut at a word boundary to ``limit`` characters, with an ellipsis."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:. ")
    return f"{cut}…"


def _component(tagger: Tagger, base: str, ctype: str, **fields: Any) -> dict[str, Any]:
    tag = tagger(base)
    return {
        "component_type": ctype,
        "tag": tag,
        "index": hashlib.sha1(tag.encode()).hexdigest()[:16],
        **fields,
    }


def _set(c: dict[str, Any], x: int, y: int, w: int, h: int) -> None:
    c["layout"] = {"x": x, "y": y, "w": w, "h": h}


def _rows(body: str, width: int, floor: int = 1) -> int:
    return max(floor, estimate_text_rows(body, width))


def _tab_link(title: str, text: str | None = None) -> str:
    """``[text](tab:Title)``; a title with brackets cannot be a link target, so it is plain."""
    text = text or title
    if "(" in title or ")" in title:
        return text
    return f"[{text}](tab:{title})"


def _mdi(icon: str, default: str = "mdi:chart-box-outline") -> str:
    return icon if icon.startswith("mdi:") else default


def card_caption(card: dict[str, Any]) -> str:
    """What a card's number and its secondary show, in a few words (RULES 5)."""
    agg = _AGG_WORDS.get(str(card.get("aggregation")), str(card.get("aggregation") or "value"))
    layout = card.get("secondary_layout")
    by = _label(card.get("breakdown_col"))
    if layout == "box_plot":
        text = f"{agg}, with its spread"
    elif layout == "histogram":
        text = f"{agg}, with its distribution"
    elif layout in ("grid", "compact", "vertical"):
        text = f"{agg}, with its quartiles"
    elif layout in ("donut", "composition"):
        text = f"{agg}, split by {by}" if by else f"{agg}, split into parts"
    elif layout == "top_n":
        text = f"{agg}, with the top {by} ranked" if by else f"{agg}, with its top values"
    elif layout == "threshold":
        cut = card.get("threshold_value")
        text = (
            f"{agg}, against the cut-off of {cut}"
            if cut is not None
            else f"{agg}, against a cut-off"
        )
    elif layout in ("gauge", "coverage"):
        cap = card.get("coverage_max")
        text = f"{agg}, as a share of {cap}" if cap is not None else f"{agg}, as a share"
    elif layout and layout != "none":
        text = f"{agg}, with its {str(layout).replace('_', ' ')} strip"
    else:
        text = f"{agg} of {_label(card.get('column_name'))}"
    return short_text(text, 60)


def _pct_mean(card: dict[str, Any]) -> bool:
    """A mean or median of a percentage column, which RULES 5 flags."""
    return card.get("aggregation") in ("average", "mean", "median") and bool(
        re.search(r"(_pct|percent|_frac)$", str(card.get("column_name") or ""), re.IGNORECASE)
    )


# ---------------------------------------------------------------------------
# Tabs: hue, group, order, question
# ---------------------------------------------------------------------------


def assign_hues(tabs: Sequence[TabInfo], preferred: dict[str, str]) -> None:
    """Give every tab a hue no other tab has: its stage's when free, else the next.

    ``preferred``: stage -> Mantine colour. The MultiQC tab is always orange and the
    Overview keeps ``brandPrimary``, so neither is handed out.
    """
    taken: set[str] = {"orange"} if any(t.kind == "multiqc" for t in tabs) else set()
    for tab in tabs:
        if tab.kind == "multiqc":
            tab.hue = "orange"
    for tab in tabs:
        if tab.kind == "multiqc":
            continue
        want = preferred.get(tab.stage)
        choices = [want] if want and want not in RESERVED_HUES else []
        choices += [h for h in FALLBACK_HUES if h not in taken]
        tab.hue = next((h for h in choices if h not in taken), FALLBACK_HUES[len(taken) % 11])
        taken.add(tab.hue)


def assign_groups(tabs: Sequence[TabInfo]) -> list[TabInfo]:
    """Tab groups and orders (RULES 2); returns the tabs in reading order.

    ``Data & QC`` first (MultiQC, then the quality-control stage), then the analysis
    stages in the order they are given, at most five tabs to a group; included
    tables of unknown tools come last.

    A tab plan's groups are kept as they are, whatever their number or size:
    ``tab_plan.check_plan`` already holds them to the limits of the run (larger
    for a large run), so re-grouping here would only undo a plan it accepted.
    """
    stage_tabs = [t for t in tabs if t.kind == "stage"]
    multiqc = [t for t in tabs if t.kind == "multiqc"]
    other = [t for t in tabs if t.kind == "other"]
    if stage_tabs and all(t.planned_group for t in stage_tabs):
        return _planned_groups(multiqc, stage_tabs, other)
    qc = [t for t in stage_tabs if t.stage == "qc"]
    analysis = [t for t in stage_tabs if t.stage != "qc"] + other
    ordered = [*multiqc, *qc, *analysis]
    for t in [*multiqc, *qc]:
        t.group = DATA_QC
    for i, t in enumerate(analysis):
        t.group = "Results" if i < MAX_TABS_PER_GROUP else "Downstream"
    counters: dict[str, int] = {}
    for t in ordered:
        counters[t.group] = counters.get(t.group, 0) + 1
        t.order = counters[t.group]
    return ordered


def _planned_groups(
    multiqc: list[TabInfo], planned: list[TabInfo], other: list[TabInfo]
) -> list[TabInfo]:
    """The groups and order a tab plan chose: MultiQC first in Data & QC, the
    plan's tabs in its order (its Data & QC tabs first), included tables last."""
    for t in multiqc:
        t.group = DATA_QC
    for t in planned:
        t.group = t.planned_group
    last = planned[-1].group if planned else DATA_QC
    for t in other:
        t.group = last
    ordered = [*multiqc, *[t for t in planned if t.group == DATA_QC]]
    ordered += [t for t in planned if t.group != DATA_QC] + other
    counters: dict[str, int] = {}
    for t in ordered:
        counters[t.group] = counters.get(t.group, 0) + 1
        t.order = counters[t.group]
    return ordered


def default_subtitle(tab: TabInfo) -> str:
    if tab.kind == "multiqc":
        return MULTIQC_QUESTION
    if tab.kind == "other":
        return OTHER_DATA_QUESTION
    question = tab.question or STAGE_QUESTIONS.get(tab.stage, STAGE_QUESTIONS["other"])
    assert len(question.split()) <= MAX_SUBTITLE_WORDS
    return question


def _tool_md(tool: ToolInfo) -> str:
    return f"[{tool.name}]({tool.homepage})" if tool.homepage.startswith("http") else tool.name


def _join(names: Sequence[str]) -> str:
    names = list(names)
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


#: What to look at first, per stage. Qualitative on purpose: a cut-off needs a source (RULES 17).
STAGE_CHECKS: dict[str, str] = {
    "qc": "Check first whether any sample stands apart from the others.",
    "alignment": "Check first whether any sample aligns worse than the rest.",
    "quantification": "Check first that samples of the same group look alike.",
    "peaks": "Check first that replicates agree on where the peaks are.",
    "variants": "Check first how well supported the calls are.",
    "fusions": "Check first how well supported each fusion is.",
    "taxonomy": "Check first that the dominant taxa fit what you expect from the samples.",
    "annotation": "Check first which features carry no annotation.",
    "immune": "Check first that each sample shows the receptors you expect.",
    "differential": "Check first which comparison a figure shows, then which features change.",
    "benchmarking": "Check first how the calls compare with the reference.",
    "other": "Check first which table holds the rows you need.",
}
MULTIQC_CHECK = "Check first whether any sample stands out in several panels."


def _is_table_section(section: dict[str, Any]) -> bool:
    return bool(section.get("collapsed")) or section.get("icon") == "mdi:table"


def _section_part(section: dict[str, Any], with_description: bool) -> str:
    name = str(section.get("name") or "")
    desc = " ".join(str(section.get("description") or "").split()).rstrip(".")
    if with_description and desc:
        return f"{name} ({_lower_first(desc)})"
    return name


def _intro_text(
    tab: TabInfo,
    sections: Sequence[dict[str, Any]],
    *,
    strip: bool,
    filtered: bool,
    with_description: bool,
    max_tools: int,
    max_sections: int,
) -> str:
    """One try at the intro; :func:`default_intro` picks the first that fits."""
    open_sections = [
        s
        for s in sections
        if s.get("name")
        and not _is_table_section(s)
        and s.get("display") != "strip"  # a filter bar, not a section to read
        and s["name"] != f"{tab.title} at a glance"
    ][:max_sections]
    has_tables = any(_is_table_section(s) for s in sections)
    multiqc = tab.kind == "multiqc"

    question = MULTIQC_QUESTION if multiqc else default_subtitle(tab)
    first = [f"This tab answers one question: {_lower_first(question)}"]
    if multiqc:
        first.insert(
            0,
            "This is the MultiQC report of the run, which gathers the quality control output "
            "of the tools that ran.",
        )
    elif tab.tools:
        shown = tab.tools[:max_tools]
        names = _join([_tool_md(t) for t in shown])
        if len(shown) < len(tab.tools):
            names += " and other tools"
        first.append(f"{names} wrote the results shown here.")
    else:
        first.append(
            "These tables were not written by a tool the catalog knows, so they are shown by "
            "their file names."
        )
    if multiqc:
        first.append("Each panel is one plot, grouped by the stage that wrote it.")
    elif strip and has_tables:
        first.append(
            "The cards at the top sum up this tab, and the tables at the bottom hold the rows."
        )
    elif strip:
        first.append("The cards at the top sum up this tab.")
    elif has_tables:
        first.append("The tables at the bottom hold the rows behind the figures.")

    second: list[str] = []
    if open_sections:
        parts = [_section_part(s, with_description) for s in open_sections]
        lead = "The panels are grouped under" if multiqc else "The open sections are"
        if len(parts) == 1 and not multiqc:
            lead = "The open section is"
        second.append(f"{lead} {_join(parts)}.")
    reading = "Hover a mark to see its values"
    if filtered:
        reading += ", and use the sample filters in the left panel to narrow every section"
    second.append(f"{reading}.")
    second.append(MULTIQC_CHECK if multiqc else STAGE_CHECKS.get(tab.stage, STAGE_CHECKS["other"]))
    return "\n\n".join(" ".join(p) for p in (first, second))


def default_intro(
    tab: TabInfo,
    sections: Sequence[dict[str, Any]] = (),
    *,
    strip: bool = False,
    filtered: bool = False,
) -> str:
    """The tab's introduction: its question, its method, its open sections, how to read it.

    Four to six short sentences in two paragraphs of at most three (the lint counts per
    paragraph), at most ``MAX_INTRO_CHARS``. Built only from what the skeleton knows: the
    stage's question, the tools, the section names and descriptions. It cites no number
    and no cut-off. ``sections``: the tab's ``grid_sections``; ``strip``: a KPI strip
    opens the tab; ``filtered``: the tab has left-panel filters.
    """
    attempts = [
        (True, len(tab.tools), 4),
        (False, len(tab.tools), 4),
        (False, 3, 3),
        (False, 2, 2),
        (False, 2, 0),
    ]
    text = ""
    for with_description, max_tools, max_sections in attempts:
        text = _intro_text(
            tab,
            sections,
            strip=strip,
            filtered=filtered,
            with_description=with_description,
            max_tools=max_tools,
            max_sections=max_sections,
        )
        if len(text) <= MAX_INTRO_CHARS:
            break
    return text


# ---------------------------------------------------------------------------
# Child tabs
# ---------------------------------------------------------------------------


def is_scatter(component: dict[str, Any]) -> bool:
    """A point plot: a scatter figure, or an advanced viz that draws one mark per row."""
    kind = component.get("component_type")
    if kind == "figure":
        return component.get("visu_type") in SCATTER_VISU_TYPES
    if kind == "advanced_viz":
        return str(component.get("viz_kind") or "") in SCATTER_VIZ_KINDS
    return False


def group_colour(component: dict[str, Any]) -> str | None:
    """The column a point plot is coloured by: a figure's ``color``, an advanced viz's colour role."""
    if component.get("component_type") == "advanced_viz":
        config = component.get("config") or {}
        found = config.get("color_col") or config.get("category_col") or config.get("group_col")
    else:
        found = (component.get("dict_kwargs") or {}).get("color")
    return found if isinstance(found, str) and found else None


def is_thin_scatter(component: dict[str, Any], collection: CollectionInfo | None) -> bool:
    """A point plot of a collection with fewer rows than points worth drawing.

    Not thin when a grouping colour carries the reading: a few points coloured by
    a column of 2 to ``MIN_FIGURE_POINTS`` values, fewer than the rows (a PCA of 8
    samples coloured by condition shows whether replicates cluster).
    """
    if collection is None or collection.n_rows is None or collection.n_rows >= MIN_FIGURE_POINTS:
        return False
    if not is_scatter(component):
        return False
    colour = group_colour(component)
    n_groups = collection.n_unique.get(colour) if colour else None
    grouped = (
        n_groups is not None and 2 <= n_groups <= MIN_FIGURE_POINTS and n_groups < collection.n_rows
    )
    return not grouped


_SUMMARY_PREFIX = re.compile(r"^(median|mean|avg|average|log2|log10|log|total|sum)_")


def _reading(card: dict[str, Any], across: bool = True) -> tuple[Any, ...]:
    """What a card reads. A count of samples is one reading whichever table it
    counts. Within one tab (``across``), a measure is one whatever table and
    summary it went through on the way (``tpm``, ``median_tpm`` and ``log2_tpm``
    all read TPM); across tabs, two tools' measures of one name are two."""
    column = str(card.get("column_name") or "").lower()
    aggregation = card.get("aggregation")
    if aggregation in ("nunique", "count") or not across:
        if aggregation in ("nunique", "count") and column in _SAMPLE_NAMES:
            return ("samples",)
        return (card.get("data_collection_tag"), column, aggregation)
    base = column
    while (stripped := _SUMMARY_PREFIX.sub("", base)) != base:
        base = stripped
    return ("measure", base)


def _distinct_readings(cards: Sequence[dict[str, Any]]) -> set[tuple[Any, ...]]:
    return {_reading(c) for c in cards}


def pick_cards(
    cards: Sequence[dict[str, Any]], headline_tags: Collection[str] = (), n: int = 4
) -> list[dict[str, Any]]:
    """``n`` cards, one collection at a time: headline ones first, no repeated reading."""
    order = sorted(
        range(len(cards)),
        key=lambda i: (cards[i].get("tag") not in headline_tags, _pct_mean(cards[i]), i),
    )
    picked: list[dict[str, Any]] = []
    seen_reading: set[tuple[Any, ...]] = set()
    seen_dc: set[Any] = set()
    for second_pass in (False, True):
        for i in order:
            card = cards[i]
            reading = _reading(card)
            if card in picked or reading in seen_reading:
                continue
            if not second_pass and card.get("data_collection_tag") in seen_dc:
                continue
            picked.append(card)
            seen_reading.add(reading)
            seen_dc.add(card.get("data_collection_tag"))
            if len(picked) == n:
                return picked
    return picked


def strip_size(available: int) -> int:
    """Full rows of 4 cards (at most ``MAX_STRIP_ROWS``), or 2 when fewer than 4 exist,
    never 3 on a 4-slot row."""
    if available >= 4:
        return 4 * min(available // 4, MAX_STRIP_ROWS)
    return 2 if available >= 2 else available


def _highlightable(c: Mapping[str, Any]) -> bool:
    if c.get("component_type") == "figure":
        return True
    return c.get("component_type") == "advanced_viz" and (
        str(c.get("viz_kind") or "") not in NOT_HIGHLIGHTABLE
    )


def section_leads(tab: dict[str, Any]) -> list[dict[str, Any]]:
    """The first figure that reads at w4 of each open section, in reading order."""
    comps = [c for c in tab.get("components") or [] if _highlightable(c)]
    leads: list[dict[str, Any]] = []
    for section in tab.get("grid_sections") or []:
        if section.get("collapsed"):
            continue
        first = next((c for c in comps if c.get("section") == section.get("name")), None)
        if first is not None:
            leads.append(first)
    return leads


def lead_figure(tab: dict[str, Any]) -> dict[str, Any] | None:
    """The tab's lead figure: the first that reads at w4 in its sections' order, else
    its first plotly figure, else its first advanced viz that reads at w4."""
    leads = section_leads(tab)
    if leads:
        return leads[0]
    comps = tab.get("components") or []
    for c in comps:
        if c.get("component_type") == "figure":
            return c
    return next((c for c in comps if _highlightable(c)), None)


def _tab_context(tab: TabInfo, collection: str | None = None) -> dict[str, Any]:
    """What a filler needs of a tab; of one collection only when ``collection`` is given."""
    return {
        "tab": tab.title,
        "stage": tab.stage,
        "tools": [
            {"name": t.name, "description": t.description, "homepage": t.homepage}
            for t in tab.tools
        ],
        "collections": [
            {
                "tag": c.tag,
                "description": c.description,
                "columns": dict(c.columns),
                **({"n_rows": c.n_rows} if c.n_rows is not None else {}),
            }
            for c in tab.collections
            if collection is None or c.tag == collection
        ],
    }


def default_card_description(card: dict[str, Any], tab: TabInfo) -> str:
    """One sentence on a card's number (RULES 5): what it aggregates, over what, from where."""
    word = _AGG_WORDS.get(
        str(card.get("aggregation") or ""), str(card.get("aggregation") or "value")
    )
    column = re.sub(r"[_\s]+", " ", str(card.get("column_name") or "the value")).strip()
    source = _join([t.name for t in tab.tools]) or "the run's files"
    agg = card.get("aggregation")
    if agg == "count":
        text = f"The number of rows with a {column}, over the rows in view, read from {source}."
    elif agg == "nunique":
        text = f"The number of distinct {column} values in view, read from {source}."
    else:
        text = f"The {word} {column} over the rows in view, read from {source}."
    return short_text(text, 200)


def default_description(component: dict[str, Any], tab: TabInfo) -> str:
    source = _join([t.name for t in tab.tools]) or "the run's files"
    if component.get("component_type") == "table":
        return f"The rows behind this tab, one per record of {component.get('data_collection_tag')}. Source: {source}."
    title = str(component.get("title") or "This figure")
    return (
        f"{title}: one mark per row of {component.get('data_collection_tag')}. "
        "How to read: compare the marks across samples and hover one for its values. "
        f"Source: {source}."
    )


def apply_child_chrome(
    tab: dict[str, Any],
    info: TabInfo,
    tagger: Tagger,
    headline_tags: Collection[str] = (),
) -> list[Slot]:
    """Give a child tab its subtitle, group, intro text and KPI strip, in place.

    ``tab``: the composer's dict with ``grid_sections`` (one per tool, then tables) and
    ``components`` (cards, figures, tables, filters). Colours are applied after, by the
    composer's styling, from ``tab_icon_color``. Returns the slots this tab adds.
    """
    slots: list[Slot] = []
    ctx = _tab_context(info)
    tab["subtitle"] = default_subtitle(info)
    tab["tab_group"] = info.group
    tab["tab_order"] = info.order
    tab["tab_icon_color"] = info.hue
    slots.append(
        Slot(
            id=f"tab.{info.slug}.subtitle",
            kind="short_text",
            tab=info.title,
            field="subtitle",
            default=tab["subtitle"],
            purpose="The question this tab answers, at most 12 words.",
            max_chars=80,
            context=ctx,
        )
    )

    comps: list[dict[str, Any]] = tab.setdefault("components", [])
    # The strip first: the intro says whether the tab opens on one.
    if info.kind != "multiqc":
        _kpi_strip(tab, info, headline_tags, tagger)
    # A section the strip emptied (a tool's cards, now on top), or whose figures
    # moved to a form section, is left out before the intro names the sections.
    used = {c.get("section") for c in comps}
    tab["grid_sections"] = [s for s in tab.get("grid_sections") or [] if s.get("name") in used]
    sections: list[dict[str, Any]] = tab["grid_sections"]
    strip = any(s.get("name") == f"{info.title} at a glance" for s in sections)
    filtered = any(c.get("component_type") == "interactive" for c in comps)
    intro = _component(
        tagger,
        f"{info.slug}-intro",
        "text",
        order=1,
        body=default_intro(info, sections, strip=strip, filtered=filtered),
    )
    comps.insert(0, intro)
    intro_ctx = {
        "tab": ctx["tab"],
        "stage": ctx["stage"],
        "question": tab["subtitle"],
        "tools": ctx["tools"],
        "sections": [
            {
                "name": s.get("name"),
                "description": s.get("description") or "",
                "open": not _is_table_section(s),
            }
            for s in sections
            if s.get("name") != f"{info.title} at a glance" and s.get("display") != "strip"
        ],
        "has_kpi_strip": strip,
        "collections": ctx["collections"],
    }
    slots.append(
        Slot(
            id=f"tab.{info.slug}.intro",
            kind="text",
            tab=info.title,
            tag=intro["tag"],
            field="body",
            default=intro["body"],
            purpose="Intro text of the tab, 4 to 6 short sentences in two paragraphs of at most "
            "3 sentences, no lists: the question the tab answers; the method, with a link to "
            "its tool; what each open section shows, named; how to read the tab and what to "
            "check first. No number or cut-off the context does not give.",
            max_chars=MAX_INTRO_CHARS,
            context=intro_ctx,
        )
    )

    if info.kind != "multiqc":
        for c in comps:
            if c.get("component_type") == "card" and not str(c.get("description") or "").strip():
                c["description"] = default_card_description(c, info)
        for c in comps:
            if (
                c.get("component_type") in ("figure", "advanced_viz", "table")
                and not str(c.get("description") or "").strip()
            ):
                c["description"] = default_description(c, info)
                if c["component_type"] != "table":
                    slots.append(
                        Slot(
                            id=f"tab.{info.slug}.{c['tag']}.description",
                            kind="short_text",
                            tab=info.title,
                            tag=c["tag"],
                            field="description",
                            default=c["description"],
                            purpose="What the figure shows, then a 'How to read:' sentence, "
                            "then 'Source:'.",
                            max_chars=400,
                            context=_tab_context(info, c.get("data_collection_tag")),
                        )
                    )
    return slots


#: Words that make a numeric column an identifier or a coordinate, not a measure.
_NOT_A_MEASURE = frozenset(
    {
        "id", "idx", "index", "start", "end", "stop", "pos", "position", "rank", "row",
        "line", "order", "strand", "version", "year", "seed", "chrom", "chromosome",
        "barcode", "number",
    }
)  # fmt: skip
_TEXT_DTYPES = frozenset({"object", "category", "string", "utf8", "str", "categorical", "enum"})
_SAMPLE_NAMES = ("sample", "sample_id", "sampleid", "sample_name", "samplename")


def _dtype_kind(dtype: str) -> str:
    """``text``, ``float``, ``int`` or ``other`` for a pandas or polars dtype name."""
    d = str(dtype or "").lower()
    if d in _TEXT_DTYPES:
        return "text"
    if d.startswith("float") or d.startswith("decimal"):
        return "float"
    if d.startswith(("int", "uint")):
        return "int"
    return "other"


def _measure_column(columns: dict[str, str]) -> str | None:
    """The collection's main numeric measure: the first float, else int, no id, no percentage."""
    best: tuple[int, int] | None = None
    pick: str | None = None
    for i, (name, dtype) in enumerate(columns.items()):
        kind = _dtype_kind(dtype)
        words = set(re.split(r"[^a-z0-9]+", name.lower()))
        if kind not in ("float", "int") or words & _NOT_A_MEASURE:
            continue
        if _pct_mean({"aggregation": "median", "column_name": name}):
            continue  # RULES 5: no median of a percentage without a filter
        key = (kind == "int", i)
        if best is None or key < best:
            best, pick = key, name
    return pick


def _fallback_cards(tab: dict[str, Any], info: TabInfo, tagger: Tagger) -> list[dict[str, Any]]:
    """A strip for a tab no tool wrote a card for, from the tables the tab itself reads.

    In order: the number of distinct samples (a sample column), the median of a
    collection's main numeric measure, the number of rows of another collection, the
    median of the next collection's measure. Only collections one of the tab's components
    reads (so the tab has the workflow tag and the data) and whose row count is not
    known to be zero. Nothing to count or measure: no card, no strip.
    """
    workflow: dict[str, str] = {}
    for c in tab.get("components") or []:
        if c.get("data_collection_tag") and c.get("workflow_tag"):
            workflow.setdefault(str(c["data_collection_tag"]), str(c["workflow_tag"]))
    usable = [
        c for c in info.collections if c.tag in workflow and (c.n_rows is None or c.n_rows > 0)
    ]

    def card(
        collection: CollectionInfo, column: str, aggregation: str, title: str
    ) -> dict[str, Any]:
        kind = _dtype_kind(collection.columns[column])
        ctype = {"text": "object", "float": "float64", "int": "int64"}[kind]
        if kind == "text" and collection.columns[column].lower() in ("category", "categorical"):
            ctype = "category"
        fields: dict[str, Any] = {
            "workflow_tag": workflow[collection.tag],
            "data_collection_tag": collection.tag,
            "title": title,
            "column_name": column,
            "column_type": ctype,
            "aggregation": aggregation,
        }
        if aggregation == "median":
            fields |= {"aggregations": ["box_plot_stats"], "secondary_layout": "box_plot"}
        return _component(
            tagger, f"{info.slug}-{collection.tag}-{aggregation}-{column}", "card", **fields
        )

    samples: list[dict[str, Any]] = []
    sample_dc: str | None = None
    for coll in usable:
        col = next(
            (
                n
                for n in coll.columns
                if n.lower() in _SAMPLE_NAMES and _dtype_kind(coll.columns[n]) == "text"
            ),
            None,
        )
        if col:
            samples.append(card(coll, col, "nunique", "Samples"))
            sample_dc = coll.tag
            break
    measures: list[dict[str, Any]] = []
    for coll in usable:
        col = _measure_column(coll.columns)
        if col:
            measures.append(card(coll, col, "median", f"Median {_label(col)}"))
    rows: list[dict[str, Any]] = []
    for coll in usable:
        if coll.tag != sample_dc and coll.columns:
            column = next(iter(coll.columns))
            title = short_text(f"Rows of {_label(coll.tag)}", 28)
            rows.append(card(coll, column, "count", title))
            break
    ordered = [*samples, *measures[:1], *rows, *measures[1:]]
    return ordered[: strip_size(len(ordered))]


def _kpi_strip(
    tab: dict[str, Any], info: TabInfo, headline_tags: Collection[str], tagger: Tagger
) -> None:
    comps: list[dict[str, Any]] = tab["components"]
    cards = [c for c in comps if c.get("component_type") == "card"]
    # Every card goes to the strip or nowhere: no row of cards between figures.
    chosen = pick_cards(cards, headline_tags, strip_size(len(_distinct_readings(cards))))
    comps[:] = [c for c in comps if c.get("component_type") != "card"]
    if len(chosen) < 2:
        # One card stretched over the row, or none: count what the tab's own
        # tables hold too (no tool card at all: only that).
        readings = {_reading(c) for c in chosen}
        extra = [c for c in _fallback_cards(tab, info, tagger) if _reading(c) not in readings]
        chosen = [*chosen, *extra]
        chosen = chosen[: strip_size(len(chosen))]
    chosen_ids = {id(c) for c in chosen}
    comps.extend(chosen)
    if not chosen:
        return
    name = f"{info.title} at a glance"
    for c in chosen:
        c["section"] = name
    tab["grid_sections"] = [
        {
            "name": name,
            "icon": "mdi:counter",
            "color": info.hue,
            "description": "The numbers that sum up this tab",
        },
        *(tab.get("grid_sections") or []),
    ]
    # Strip first in component order: the Guide demos the first card.
    comps[:] = [
        *[c for c in comps if c.get("component_type") == "text"],
        *chosen,
        *[c for c in comps if c.get("component_type") != "text" and id(c) not in chosen_ids],
    ]


# ---------------------------------------------------------------------------
# The Overview
# ---------------------------------------------------------------------------


def _filter(
    tagger: Tagger,
    workflow: str,
    sample: SampleInfo,
    column: str,
    section: str,
    strip: bool,
    group: bool,
) -> dict[str, Any]:
    display: dict[str, Any] = {
        "icon_name": "mdi:shape-outline" if group else "mdi:flask-outline",
        "custom_color": "violet" if group else "teal",
    }
    title = _label(column).capitalize() if group else "Sample"
    if strip:
        display["strip_label"] = title
    dtype = sample.columns.get(column, "object")
    return _component(
        tagger,
        f"overview-{'group' if group else 'sample'}-{slugify(section)}",
        "interactive",
        workflow_tag=workflow,
        data_collection_tag=sample.collection,
        interactive_component_type="MultiSelect",
        column_name=column,
        column_type=dtype if dtype in ("object", "category") else "object",
        display=display,
        section=section,
        title=title,
    )


def _filters(
    tagger: Tagger, workflow: str, sample: SampleInfo, section: str, strip: bool
) -> list[dict[str, Any]]:
    """The group filter first, then the sample (RULES 6)."""
    out: list[dict[str, Any]] = []
    if sample.group_column:
        out.append(_filter(tagger, workflow, sample, sample.group_column, section, strip, True))
    out.append(_filter(tagger, workflow, sample, sample.column, section, strip, False))
    return out


def _assay_phrase(names: Sequence[str]) -> str:
    names = list(names)
    if not names:
        return "the files of the run"
    if len(names) > 4:
        return f"{len(names)} tools"
    return _join(names)


def _value_format(card: dict[str, Any]) -> str | None:
    agg = card.get("aggregation")
    if agg in ("count", "nunique"):
        return "integer"
    ctype = str(card.get("column_type") or "")
    if ctype.startswith("int"):
        return "integer" if agg in ("sum", "min", "max", "mode") else "decimals:1"
    column = str(card.get("column_name") or "")
    if re.search(r"(_pct|percent)$", column, re.IGNORECASE):
        return "decimals:1"
    return "decimals:2" if ctype.startswith("float") else None


def _finding_value(card: dict[str, Any]) -> dict[str, Any] | None:
    from pydantic import ValidationError

    from depictio.models.components.lite import TextValueSpec

    spec: dict[str, Any] = {
        "dc": card.get("data_collection_tag"),
        "column": card.get("column_name"),
        "aggregation": card.get("aggregation"),
    }
    if card.get("filter_expr"):
        spec["filter_expr"] = card["filter_expr"]
    fmt = _value_format(card)
    if fmt:
        spec["format"] = fmt
    try:
        TextValueSpec.model_validate(spec)
    except (ValidationError, ValueError):
        return None
    return spec


def _used_color(hue: str, used: set[str]) -> str:
    for shade in (6, 4, 8, 9, 5, 7):
        color = f"{hue}.{shade}"
        if color not in used:
            used.add(color)
            return color
    return f"{hue}.6"


def build_overview(
    run: RunInfo,
    tabs: Sequence[TabInfo],
    tab_docs: Sequence[dict[str, Any]],
    *,
    workflow: str,
    tagger: Tagger,
    sample: SampleInfo | None = None,
    headlines: Sequence[HeadlineCard] = (),
    general: Sequence[dict[str, Any]] = (),
) -> Overview:
    """The Overview tab (RULES 3) and the slots it adds.

    ``tabs``/``tab_docs``: the child tabs in reading order, after
    :func:`apply_child_chrome` (so each has its lead figure and strip).
    ``headlines``: card candidates for the key figures, every tab's cards (the headline
    ones flagged). ``general``: the MultiQC general statistics and the per-sample table.
    """
    slots: list[Slot] = []
    docs = {t.title: d for t, d in zip(tabs, tab_docs, strict=True)}
    hue_of = {t.title: t.hue for t in tabs}
    tab_names = [t.title for t in tabs]
    first_tab = tab_names[0] if tab_names else None
    tools = sorted({t.name for info in tabs for t in info.tools})
    ctx: dict[str, Any] = {
        "run": {
            "title": run.title,
            "pipeline": run.pipeline,
            "version": run.version,
            "engine": run.engine,
        },
        "tabs": [
            {
                "tab": t.title,
                "group": t.group,
                "stage": t.stage,
                "subtitle": docs[t.title].get("subtitle"),
                "tools": [x.name for x in t.tools],
                "collections": [c.tag for c in t.collections],
            }
            for t in tabs
        ],
        **(
            {
                "samples": {
                    "collection": sample.collection,
                    "column": sample.column,
                    "group_column": sample.group_column,
                    "columns": dict(sample.columns),
                }
            }
            if sample
            else {}
        ),
    }

    components: list[dict[str, Any]] = []
    grid: list[dict[str, Any]] = []

    def text_slot(slot_id: str, c: dict[str, Any], purpose: str, **extra: Any) -> None:
        slots.append(
            Slot(
                id=slot_id,
                kind="text",
                tab=run.title,
                tag=c["tag"],
                field="body",
                default=c["body"],
                purpose=purpose,
                context=ctx,
                **extra,
            )
        )

    # -- Hero: one sentence on what the run is, with a link to its parameters.
    version = f" {run.version}" if run.version else ""
    hero_body = (
        f"Results of {run.label}{version}, read from {_assay_phrase(tools)} in the files of "
        "the run. [Run parameters](params:)"
    )
    hero = _component(tagger, "overview-hero", "text", title=run.label, order=1, body=hero_body)
    if run.pipeline and run.pipeline.startswith("nf-core/"):
        name = run.pipeline.split("/", 1)[1]
        base = f"https://raw.githubusercontent.com/nf-core/{name}/master/docs/images"
        hero["logo"] = f"{base}/nf-core-{name}_logo_light.png"
        hero["logo_dark"] = f"{base}/nf-core-{name}_logo_dark.png"
    _set(hero, 0, 0, 8, _rows(hero_body, 8))
    components.append(hero)
    text_slot(
        "overview.hero",
        hero,
        "One sentence on what the run is, ending with the [Run parameters](params:) link.",
        max_chars=240,
    )
    y = hero["layout"]["h"]

    # -- The study and the run, side by side (study only when there are facts).
    run_lines = [
        f"- ![](icon:mdi:source-branch) **Pipeline** {run.label}{version}"
        if run.pipeline
        else f"- ![](icon:mdi:folder-open-outline) **Source** {run.source or run.title}"
    ]
    if run.engine and run.engine != "unknown":
        run_lines.append(f"- ![](icon:mdi:cog-outline) **Engine** {run.engine}")
    if tools:
        run_lines.append(f"- ![](icon:mdi:tools) **Tools** {', '.join(tools)}")
    if tab_names:
        run_lines.append(f"- ![](icon:mdi:tab) **Tabs** {len(tab_names)}, in pipeline order")
    run_body = "### The run\n" + "\n".join(run_lines)
    study: dict[str, Any] | None = None
    if sample is not None and sample.table:
        values: dict[str, Any] = {
            "samples": {
                "dc": sample.collection,
                "column": sample.column,
                "aggregation": "nunique",
                "format": "integer",
            }
        }
        lines = ["- ![](icon:mdi:flask-outline) **Samples** {{samples}} in the run"]
        if sample.group_column:
            values["n_groups"] = {
                "dc": sample.collection,
                "column": sample.group_column,
                "aggregation": "nunique",
                "format": "integer",
            }
            values["top_group"] = {
                "dc": sample.collection,
                "column": sample.group_column,
                "aggregation": "top",
            }
            lines.append(
                f"- ![](icon:mdi:shape-outline) **{_label(sample.group_column).capitalize()}** "
                "{{n_groups}} kinds, most often {{top_group}}"
            )
        lines.append(
            "- ![](icon:mdi:file-table-outline) **Sample sheet** "
            "[one row per sample](section:Sample sheet)"
        )
        study_body = "### The study\n" + "\n".join(lines)
        study = _component(
            tagger, "overview-study", "text", surface="card", values=values, body=study_body
        )
    run_card = _component(tagger, "overview-run", "text", surface="card", body=run_body)
    row_h = max(3, _rows(run_body, 3 if study else 8), _rows(study["body"], 5) if study else 1)
    if study is not None:
        _set(study, 0, y, 5, row_h)
        _set(run_card, 5, y, 3, row_h)
        components.append(study)
        text_slot(
            "overview.study",
            study,
            "Who or what was analysed: one icon line per fact about the samples, each citing "
            "a `values:` entry.",
        )
    else:
        _set(run_card, 0, y, 8, row_h)
    components.append(run_card)
    text_slot(
        "overview.run",
        run_card,
        "The run's facts as an icon list: pipeline and version, engine, tools.",
    )
    y += row_h

    # -- Pipeline steps, one per tab.
    steps_tabs = tabs[:MAX_STEPS]
    if steps_tabs:
        step_lines = []
        for i, t in enumerate(steps_tabs, 1):
            doc_tools = _join([x.name for x in t.tools]) or (
                "The MultiQC report" if t.kind == "multiqc" else "Tables of the run"
            )
            step_lines.append(
                f"{i}. ![](icon:{_mdi(t.icon)}) **{t.title}** {doc_tools} · "
                f"{_tab_link(t.title, 'Open the tab')}"
            )
        steps_body = (
            f"### {len(tab_names)} tab{'s' if len(tab_names) != 1 else ''} from the files to "
            "the findings\n"
            "Each step is a tab of this dashboard, in pipeline order.\n\n"
            "::: steps\n" + "\n".join(step_lines) + "\n:::"
        )
        steps = _component(
            tagger,
            "overview-steps",
            "text",
            surface="card",
            accent=tabs[0].hue,
            body=steps_body,
        )
        h = _rows(steps_body, 8, 3)
        _set(steps, 0, y, 8, h)
        components.append(steps)
        text_slot(
            "overview.steps",
            steps,
            "A heading, one intro line, then a `::: steps` flow of icon-led steps, each "
            "linking its tab.",
        )
        y += h

    # -- About.
    about_lines = [
        "### About this dashboard",
        f"This page sums up one run of {run.label}; each tab behind it answers one "
        "question, in the order of the steps above.",
    ]
    if sample is not None:
        about_lines += [
            "",
            "The sample filters in the left panel apply to every tab. A bar above a section "
            "narrows that section only.",
        ]
    about_body = "\n".join(about_lines)
    about = _component(tagger, "overview-about", "text", surface="card", body=about_body)
    h = _rows(about_body, 8, 2)
    _set(about, 0, y, 8, h)
    components.append(about)
    text_slot(
        "overview.about",
        about,
        "What the dashboard shows, how to use it and where the values come from.",
    )

    # -- Key figures: four cards, one per tab first, each opening its tab.
    bar_filters: list[dict[str, Any]] = []
    if sample is not None:
        bar_filters = _filters(tagger, workflow, sample, "Key figures", strip=True)
    pool: list[HeadlineCard] = []
    per_tab: dict[str, list[HeadlineCard]] = {}
    for h_card in sorted(headlines, key=lambda x: (not x.headline, _pct_mean(x.component))):
        per_tab.setdefault(h_card.tab, []).append(h_card)
    depth = 0
    while any(depth < len(v) for v in per_tab.values()):
        for t in tab_names:
            queue = per_tab.get(t, [])
            if depth < len(queue):
                pool.append(queue[depth])
        depth += 1
    seen_reading: set[tuple[Any, Any, Any]] = set()
    candidates: list[HeadlineCard] = []
    for h_card in pool:
        c = h_card.component
        reading = (c.get("data_collection_tag"), c.get("column_name"), c.get("aggregation"))
        if reading not in seen_reading:
            seen_reading.add(reading)
            candidates.append(h_card)

    used_colors: set[str] = set()
    key_cards: list[dict[str, Any]] = []
    key_cands: list[dict[str, Any]] = []

    def overview_card(h_card: HeadlineCard) -> dict[str, Any]:
        src = copy.deepcopy(h_card.component)
        icon = (src.get("display") or {}).get("icon_name") or "mdi:chart-box-outline"
        for k in ("section", "layout", "display", "icon_name", "icon_color", "title_color"):
            src.pop(k, None)
        tag = tagger(f"overview-{src.get('tag')}")
        title = str(src.get("title") or "")
        if h_card.output_label:
            title = f"{h_card.output_label}: {_lower_first(title)}"
        caption = card_caption(src)
        src |= {
            "tag": tag,
            "index": hashlib.sha1(tag.encode()).hexdigest()[:16],
            "title": title,
            "section": "Key figures",
            "description": short_text(
                f"{title}. Read from {h_card.tool or 'the run'}, over the rows in view.", 200
            ),
            "display": {
                "icon_name": icon,
                "icon_color": _used_color(hue_of.get(h_card.tab, "teal"), used_colors),
                "caption": caption,
                "link": f"tab:{h_card.tab}",
            },
        }
        return src

    if sample is not None and sample.table and first_tab:
        samples_card = _component(
            tagger,
            "overview-samples",
            "card",
            workflow_tag=workflow,
            data_collection_tag=sample.collection,
            title="Samples",
            column_name=sample.column,
            column_type="object",
            aggregation="nunique",
            section="Key figures",
            description="Samples in the run, one row each in the sample sheet.",
            display={
                "icon_name": "mdi:flask-outline",
                "icon_color": _used_color("teal", used_colors),
                "caption": "distinct samples in the run",
                "link": f"tab:{first_tab}",
            },
        )
        key_cards.append(samples_card)
    chosen_cards: list[dict[str, Any]] = []
    # One card per reading: the sheet's sample count is not repeated by a tab's.
    seen = {_reading(c, across=False) for c in key_cards}
    rest: list[HeadlineCard] = []
    for h_card in candidates:
        reading = _reading(h_card.component, across=False)
        if reading in seen or len(key_cards) + len(chosen_cards) >= 4:
            rest.append(h_card)
            continue
        seen.add(reading)
        chosen_cards.append(overview_card(h_card))
    key_cards += chosen_cards
    for h_card in rest:
        if len(key_cands) < 6 and _reading(h_card.component, across=False) not in seen:
            key_cands.append(overview_card(h_card))
    n_key = strip_size(len(key_cards))
    key_cards = key_cards[:n_key]
    widths = {4: [2, 2, 2, 2], 2: [4, 4], 1: [8]}.get(n_key, [])
    for i, (card, w) in enumerate(zip(key_cards, widths, strict=False)):
        _set(card, sum(widths[:i]), 0, w, 2)
    for i, f in enumerate(bar_filters if key_cards else []):
        _set(f, 2 * i, 0, 2, 1)
    if key_cards:
        grid.append(
            {
                "name": "Key figures",
                "icon": "mdi:counter",
                "color": "gray",
                "appearance": "plain",
                "card_variant": "headline",
                **({"filter_bar": True, "visible_filters": 2} if bar_filters else {}),
                "description": "The run in four numbers."
                + (" The filter here narrows these four only." if bar_filters else ""),
            }
        )
        components += [*bar_filters, *key_cards]
        for i, card in enumerate(key_cards, 1):
            slots.append(
                Slot(
                    id=f"overview.key_figure.{i}",
                    kind="card",
                    tab=run.title,
                    tag=card["tag"],
                    field="display",
                    default={k: v for k, v in card.items() if k != "layout"},
                    purpose="A key figure: a card from the catalog's headline renders. Its "
                    "section, layout and icon colour stay.",
                    candidates=[{k: v for k, v in c.items() if k != "layout"} for c in key_cands],
                    context=ctx,
                )
            )
            for field_name, purpose, limit in (
                ("display.caption", "One line under the number: what it is.", 60),
                ("description", "What the number is and where it comes from.", 200),
            ):
                value = (
                    card["display"]["caption"]
                    if field_name == "display.caption"
                    else card["description"]
                )
                slots.append(
                    Slot(
                        id=f"overview.key_figure.{i}.{field_name.split('.')[-1]}",
                        kind="short_text",
                        tab=run.title,
                        tag=card["tag"],
                        field=field_name,
                        default=value,
                        purpose=purpose,
                        max_chars=limit,
                        context=ctx,
                    )
                )

    # -- Findings: live-value rows, then up to four highlights in rows of two.
    find_filters: list[dict[str, Any]] = []
    if sample is not None:
        find_filters = _filters(tagger, workflow, sample, "Findings", strip=True)
    find_values: dict[str, Any] = {}
    rows: list[str] = []
    for t in tabs:
        if t.kind == "multiqc":
            continue
        doc = docs[t.title]
        strip_cards = [
            c
            for c in doc.get("components") or []
            if c.get("component_type") == "card" and c.get("section") == f"{t.title} at a glance"
        ]
        for card in strip_cards:
            spec = _finding_value(card)
            if spec is None:
                continue
            name = f"v{len(find_values) + 1}"
            find_values[name] = spec
            tool = next(
                (c.tool for c in t.collections if c.tag == card.get("data_collection_tag")), ""
            )
            title = _lower_first(str(card.get("title") or ""))
            rows.append(
                f"- **{{{{{name}}}}}** {title}"
                + (f" – {tool}" if tool else "")
                + f" {_tab_link(t.title)}"
            )
            break
        if len(rows) == 4:
            break
    findings_text: dict[str, Any] | None = None
    if rows:
        findings_body = "\n".join(rows)
        findings_text = _component(
            tagger,
            "overview-findings",
            "text",
            surface="card",
            values=find_values,
            body=findings_body,
            section="Findings",
        )
    highlights: list[dict[str, Any]] = []
    picks: list[tuple[TabInfo, dict[str, Any]]] = []
    analysis = [t for t in tabs if t.kind != "multiqc"]
    for t in analysis:
        lead = lead_figure(docs[t.title])
        if lead is not None and len(picks) < 4:
            picks.append((t, lead))
    if len(picks) < 2:
        # One tab of findings: its next section's lead makes the pair.
        for t in analysis:
            for figure in section_leads(docs[t.title]):
                if len(picks) < 2 and all(figure is not f for _, f in picks):
                    picks.append((t, figure))
    for t, lead in picks:
        highlights.append(
            _component(
                tagger,
                f"overview-hl-{t.slug}",
                "highlight",
                section="Findings",
                source_tab=t.title,
                source_component=lead["index"],
                caption=short_text(
                    f"{lead.get('title') or 'This figure'}, as drawn in the {t.title} tab.", 160
                ),
            )
        )
    if len(highlights) == 3:
        highlights = highlights[:2]
    if findings_text is not None or highlights:
        fy = 0
        if findings_text is not None:
            fh = _rows(findings_text["body"], 8, 2)
            _set(findings_text, 0, 0, 8, fh)
            fy = fh
            components.append(findings_text)
            slots.append(
                Slot(
                    id="overview.findings",
                    kind="text",
                    tab=run.title,
                    tag=findings_text["tag"],
                    field="body",
                    default=findings_text["body"],
                    purpose="Three or four result rows `- **{{v}}** claim [Tab](tab:Tab)`; each "
                    "value is a live `values:` entry. Do not state a number a run may contradict.",
                    context=ctx,
                )
            )
        for i, hl in enumerate(highlights):
            _set(
                hl,
                4 * (i % 2) if len(highlights) > 1 else 0,
                fy + 4 * (i // 2),
                4 if len(highlights) > 1 else 8,
                4,
            )
            components.append(hl)
            slots.append(
                Slot(
                    id=f"overview.highlight.{i + 1}.caption",
                    kind="short_text",
                    tab=run.title,
                    tag=hl["tag"],
                    field="caption",
                    default=hl["caption"],
                    purpose="A caption under the highlighted figure: how to read it.",
                    max_chars=160,
                    context=ctx,
                )
            )
        grid.append(
            {
                "name": "Findings",
                "icon": "mdi:star-outline",
                "color": "gray",
                "appearance": "plain",
                "figure_style": "minimal",
                **({"filter_bar": True, "visible_filters": 2} if find_filters else {}),
                "description": "What the data says, each with the tab that shows it.",
            }
        )
        for i, f in enumerate(find_filters):
            _set(f, 2 * i, 0, 2, 1)
        components += find_filters

    # -- How to read: the tabs by group, a bare link each (RULES 3; the tab header asks
    # its question, so the list does not repeat it).
    if tabs:
        groups: dict[str, list[TabInfo]] = {}
        for t in tabs:
            groups.setdefault(t.group, []).append(t)
        parts: list[str] = []
        for group, members in groups.items():
            parts.append(f"### {group}")
            parts += [f"- {_tab_link(t.title)}" for t in members]
            parts.append("")
        how_body = "\n".join(parts).rstrip()
        how = _component(
            tagger,
            "overview-how-to-read",
            "text",
            body=how_body,
            section="How to read this dashboard",
        )
        _set(how, 0, 0, 8, _rows(how_body, 8, 2))
        components.append(how)
        grid.append(
            {
                "name": "How to read this dashboard",
                "icon": "mdi:information-outline",
                "color": "gray",
                "appearance": "plain",
                "description": "The tabs by group, in reading order",
            }
        )
        text_slot(
            "overview.how_to_read",
            how,
            "A `###` heading per tab group, then a `-` list of bare `[Tab](tab:Tab)` links.",
        )

    # -- General statistics (collapsed) and the sample sheet (pinned bottom).
    if general:
        grid.append(
            {
                "name": "General statistics",
                "icon": "mdi:table",
                "color": "gray",
                "collapsed": True,
                "description": "One row per sample, across the tools of the run",
            }
        )
        components += list(general)
    filter_sections: list[dict[str, Any]] = []
    if sample is not None:
        if sample.table:
            sheet = _component(
                tagger,
                "overview-sample-sheet",
                "table",
                workflow_tag=workflow,
                data_collection_tag=sample.collection,
                title="Samples of the run",
                description="One row per sample of the run. Tick rows to narrow every tab to those samples.",
                columns=list(sample.columns),
                row_selection_enabled=True,
                row_selection_column=sample.column,
                section="Sample sheet",
            )
            _set(sheet, 0, 0, 8, 6)
            components.append(sheet)
            grid.append(
                {
                    "name": "Sample sheet",
                    "icon": "mdi:table-account",
                    "color": "gray",
                    "description": "The samples of the run, one row each",
                    "collapsed": True,
                    "persistent": True,
                    "pin": "bottom",
                }
            )
        left = _filters(tagger, workflow, sample, "Sample filters", strip=False)
        for i, f in enumerate(left):
            _set(f, 0, 3 * i, 1, 3)
        components += left
        filter_sections.append(
            {
                "name": "Sample filters",
                "icon": "mdi:filter-variant",
                "color": "teal",
                "description": "Applies to every tab",
                "persistent": True,
                "pin": "top",
            }
        )

    main: dict[str, Any] = {
        "title": run.title,
        "subtitle": f"Composed from {run.source}" if run.source else "Composed from the catalog",
        "project_tag": run.title,
        "main_tab_name": "Overview",
        "tab_icon": "mdi:compass-outline",
        "tab_icon_color": "brandPrimary",
        "filter_panel_default": "collapsed",
        "content_width_default": "compact",
        "show_tab_header": False,
    }
    if sample is not None and sample.group_column:
        main["category_colors"] = {sample.group_column: "auto"}
    main["grid_sections"] = grid
    if filter_sections:
        main["filter_sections"] = filter_sections
    main["components"] = components
    return Overview(main=main, slots=slots, key_figures=key_cards)
