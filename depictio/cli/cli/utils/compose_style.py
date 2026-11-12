"""Icons and colours of a composed dashboard, after RULES.md (sections 5 and 7).

- a tab has one hue (``tab_icon_color``) no other tab has; every section of it takes
  that colour, except tables, which stay gray;
- a row of cards takes distinct named colours, the first the tab hue, and each card's icon says what it measures (the words of its column), else how it shows its
  value (a box plot's, a donut's);
- a card with a secondary layout has a caption saying what the secondary shows;
- filters are coloured by what they filter, with Mantine palette names (the sample teal, the
  group violet), the same on every tab.

Nothing here knows a tool. Colours are Mantine names (``teal``, ``teal.6``), never hex:
data colours (``category_colors``) are not set here and never replaced by a tab hue.

Every icon used here must reach the viewer's production icon subset, built
from the literals in viewer sources and shipped dashboards only
(``depictio/viewer/scripts/generate-icon-subset.mjs``); a unit test checks it.
"""

from __future__ import annotations

import re
import zlib
from collections.abc import Iterable, Sequence
from typing import Any

from depictio.models.dashboard_rules.skeleton import card_caption, strip_colors

# Mantine colours a filter takes when its column says nothing, one per column name.
FILTER_PALETTE = ("blue", "orange", "green", "red", "grape", "cyan", "pink", "lime")
SAMPLE_COLOR = "teal"
GROUP_COLOR = "violet"

# What a column measures, by the words of its name → icon. First
# match wins, so the more specific come first ("gc" before "percent": "GC
# content (%)" is about GC).
_ENTITIES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("sample", "samples"), "mdi:flask"),
    (("gc",), "mdi:dna"),
    (
        ("pvalue", "padj", "qvalue", "fdr", "pval", "significance", "significant"),
        "mdi:alert-circle",
    ),
    (("log2fc", "logfc", "fold", "fc", "delta", "diff", "change"), "mdi:chart-line-variant"),
    (("pct", "percent", "percentage", "frac", "fraction", "ratio", "rate", "prop"), "mdi:percent"),
    (("coverage", "cov", "depth"), "mdi:chart-areaspline"),
    (("dup", "dups", "duplicate", "duplicates", "duplication"), "mdi:content-duplicate"),
    (("identity", "ani", "similarity", "match", "matches", "containment"), "mdi:fingerprint"),
    (("length", "len", "size", "bp", "kb", "mb", "width", "insert"), "mdi:ruler"),
    (("quality", "qual", "phred", "mapq", "q30", "q20"), "mdi:check-decagram"),
    (("score", "confidence", "probability", "prob"), "mdi:gauge"),
    (
        ("shannon", "simpson", "diversity", "evenness", "richness", "entropy", "chao1"),
        "mdi:chart-bell-curve",
    ),
    (
        (
            "species",
            "taxon",
            "taxa",
            "genus",
            "taxonomy",
            "otu",
            "asv",
            "bacteria",
            "rank",
            "phylum",
            "kingdom",
        ),
        "mdi:bacteria",
    ),
    (("virus", "viral", "phage", "lineage", "clade"), "mdi:virus"),
    (("protein", "peptide", "amino", "aa"), "mdi:molecule"),
    (
        ("gene", "genes", "transcript", "transcripts", "exon", "sequence", "seq", "contig", "orf"),
        "mdi:dna",
    ),
    (
        ("abundance", "expression", "tpm", "fpkm", "cpm", "rpkm", "intensity", "copy"),
        "mdi:chart-bar",
    ),
    (("read", "reads", "count", "counts", "num", "number", "total", "n"), "mdi:counter"),
    (
        ("error", "errors", "mismatch", "mismatches", "fail", "failed", "missing"),
        "mdi:alert-outline",
    ),
    (("strand", "orientation", "direction"), "mdi:arrow-left-right"),
    (("start", "end", "stop", "position", "pos", "coord"), "mdi:map-marker"),
    (("time", "duration", "runtime", "seconds", "elapsed"), "mdi:clock-outline"),
    (("date", "year", "day", "month", "season"), "mdi:calendar-outline"),
    (("mass", "weight"), "mdi:scale-balance"),
    (("temperature", "temp"), "mdi:thermometer"),
    (
        ("lat", "latitude", "lon", "longitude", "location", "site", "country", "island"),
        "mdi:map-marker-outline",
    ),
    (("group", "groups", "condition", "treatment", "population", "cohort"), "mdi:earth"),
)
# A card nothing names: the icon of how it shows its value.
_LAYOUT_ICON = {
    "box_plot": "mdi:chart-box-outline",
    "histogram": "mdi:chart-histogram",
    "grid": "mdi:grid-large",
    "compact": "mdi:chart-box-outline",
    "vertical": "mdi:chart-box-outline",
    "donut": "mdi:chart-donut",
    "composition": "mdi:chart-donut",
    "top_n": "mdi:chart-bar",
    "concentration": "mdi:format-list-group",
    "threshold": "mdi:check-decagram",
    "gauge": "mdi:gauge",
    "coverage": "mdi:counter",
    "uniqueness": "mdi:decimal",
    "completeness": "mdi:check-circle-outline",
    "trend": "mdi:chart-line",
}
_AGG_ICON = {"nunique": "mdi:shape-outline", "count": "mdi:counter", "sum": "mdi:sigma"}
_FILTER_DEFAULT_ICON = "mdi:filter-variant"
# A section's icon from what it holds: advanced visualisation kinds and figure
# types, by the words of their name.
_SECTION_ICONS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("sunburst", "donut", "pie", "composition"), "mdi:chart-donut"),
    (("tree", "phylogeny", "phylogenetic", "dendrogram"), "mdi:family-tree"),
    (("upset", "venn", "overlap", "set"), "mdi:set-merge"),
    (("sankey", "flow", "alluvial"), "mdi:relation-many-to-many"),
    (
        ("pca", "pcoa", "umap", "tsne", "ordination", "embedding", "clustering"),
        "mdi:chart-scatter-plot-hexbin",
    ),
    (("coverage", "track", "depth", "profile"), "mdi:chart-areaspline"),
    (("heatmap", "matrix", "dotplot", "dot"), "mdi:grid-large"),
    (("volcano", "manhattan", "ma", "scatter", "scatter_xy"), "mdi:chart-scatter-plot"),
    (("box", "violin", "strip"), "mdi:chart-box-outline"),
    (("histogram", "density", "distribution"), "mdi:chart-bell-curve"),
    (("line", "rarefaction", "curve", "trend"), "mdi:chart-line"),
    (("bar", "barplot", "stacked", "lollipop"), "mdi:chart-bar"),
)


def words(text: str) -> list[str]:
    """``shannon_entropy`` / ``readsMapped`` / ``GC content (%)`` → lower-case words."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    found = [w.lower() for w in re.split(r"[^A-Za-z0-9]+", spaced) if w]
    if "%" in text:
        found.append("percent")
    return found


def entity(column: str | None) -> str | None:
    """The icon of what ``column`` measures, when its words say."""
    said = set(words(column or ""))
    for vocabulary, icon in _ENTITIES:
        if said & set(vocabulary):
            return icon
    return None


def icon_for(
    column: str | None,
    aggregation: str | None = None,
    default: str | None = None,
    layout: str | None = None,
) -> str:
    """The icon of a card (or filter) reading ``column``."""
    found = entity(column)
    if found:
        return found
    if layout in _LAYOUT_ICON:
        return _LAYOUT_ICON[layout]
    return _AGG_ICON.get(aggregation or "", default or "mdi:chart-box-outline")


def _stable(text: str, n: int) -> int:
    return zlib.crc32(text.encode()) % n


def section_icon(components: Iterable[dict[str, Any]], default: str) -> str:
    """A section's icon from what it holds: its first chart's kind, else cards or a table."""
    members = list(components)
    for component in members:
        kind = component.get("component_type")
        name = component.get("viz_kind") or component.get("visu_type") or ""
        if kind == "multiqc":
            return "mdi:chart-bar"
        if kind in ("advanced_viz", "figure") and name:
            said = set(words(str(name))) | {str(name).lower()}
            for vocabulary, icon in _SECTION_ICONS:
                if said & set(vocabulary):
                    return icon
    kinds = {c.get("component_type") for c in members}
    if kinds and kinds <= {"table"}:
        return "mdi:table"
    if "card" in kinds and not kinds & {"figure", "advanced_viz", "multiqc"}:
        return "mdi:counter"
    return default


def style_cards(cards: Sequence[dict[str, Any]], tab_color: str) -> None:
    """Icon, icon colour and caption of the cards of one section, under ``display:``.

    A row of cards takes distinct named colours, the first the tab hue (RULES 5), so each
    card reads as its own measure. A value already set is kept.
    """
    for start in range(0, len(cards), 4):
        row = cards[start : start + 4]
        for card, colour in zip(row, strip_colors(tab_color, len(row)), strict=True):
            display = card.setdefault("display", {})
            display.setdefault(
                "icon_name",
                icon_for(
                    card.get("column_name"),
                    card.get("aggregation"),
                    layout=card.get("secondary_layout"),
                ),
            )
            display.setdefault("icon_color", colour)
            if card.get("aggregation") == "sum" and not (
                card.get("format") or display.get("format")
            ):
                # A total of reads runs to ten digits: 1.77 G fits the card, 1,774,179,165 wraps.
                card["format"] = "si"
            if not display.get("caption") and not card.get("caption"):
                display["caption"] = card_caption(card)


def style_filter(component: dict[str, Any]) -> None:
    """The sample teal and the group violet on every tab; other columns keep one colour."""
    column = str(component.get("column_name") or component.get("title") or "")
    said = set(words(column))
    if said & {"sample", "samples"}:
        color = SAMPLE_COLOR
    elif said & {"group", "groups", "condition", "treatment", "population", "cohort"}:
        color = GROUP_COLOR
    else:
        color = FILTER_PALETTE[_stable(column, len(FILTER_PALETTE))]
    component.setdefault(
        "icon_name", icon_for(component.get("column_name"), default=_FILTER_DEFAULT_ICON)
    )
    component.setdefault("custom_color", color)
    component.setdefault("title_size", "md")


def style_document(
    document: dict[str, Any], tab_color: str, keep_icons: Iterable[str] = ()
) -> None:
    """Colour one tab: its sections by its hue, cards in distinct colours led by it, filters by column.

    ``keep_icons``: sections whose icon is chosen by the caller, not from their content.
    """
    keep = set(keep_icons)
    components = document.get("components") or []
    for section in document.get("grid_sections") or []:
        is_table = section.get("icon") == "mdi:table"
        section["color"] = "gray" if is_table else tab_color
        if section["name"] not in keep and not is_table:
            members = [
                c
                for c in components
                if c.get("section") == section["name"] and c.get("component_type") != "interactive"
            ]
            section["icon"] = section_icon(members, section.get("icon") or "mdi:chart-box-outline")
    for section in document.get("filter_sections") or []:
        if not section.get("persistent"):
            section["color"] = tab_color
    by_section: dict[Any, list[dict[str, Any]]] = {}
    for component in components:
        kind = component.get("component_type")
        if kind == "card":
            by_section.setdefault(component.get("section"), []).append(component)
        elif kind == "interactive":
            style_filter(component)
    for cards in by_section.values():
        style_cards(cards, tab_color)
