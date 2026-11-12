"""Accessors and layout facts shared by the lint and the repair.

A dashboard is read in the lite YAML/dict shape: a tab is a dict with ``title``,
``grid_sections``, ``components`` (each with ``tag``, ``component_type``,
``layout`` {x, y, w, h}, ``section``, ...). Nothing here validates; a key that is
absent or malformed is skipped, never an error.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from typing import Any

Tab = dict[str, Any]
Component = dict[str, Any]

GRID_COLUMNS = 8

# Stored-height floors by component type (RULES.md section 10).
HEIGHT_FLOORS: dict[str, int] = {
    "card": 2,
    "table": 6,
    "figure": 4,
    "advanced_viz": 5,
    "multiqc": 4,
    "highlight": 4,
    "jbrowse": 9,
}
CARD_COMPACT_FLOOR = 1

# Card styling keys the rules forbid (RULES 5).
LEGACY_CARD_KEYS_FOR_REPAIR = ("title_color", "title_font_size", "value_font_size")
GENOME_VIEW_FLOOR = 4

# Fields of a component or a tab that a reader sees as prose.
TEXT_KEYS = ("title", "description", "body", "caption", "subtitle")


#: Rows of 4 cards a tab's KPI strip may hold. Every card of a tab sits in its
#: strip, at the top: a row of cards between figures reads as a stray strip.
MAX_STRIP_ROWS = 2


def components(tab: Tab, component_type: str | None = None) -> list[Component]:
    return [
        c
        for c in tab.get("components") or []
        if isinstance(c, dict)
        and (component_type is None or c.get("component_type") == component_type)
    ]


def label(c: Component) -> str:
    return str(c.get("tag") or c.get("index") or c.get("title") or "?")


def layout_of(c: Component) -> dict[str, Any]:
    layout = c.get("layout")
    return layout if isinstance(layout, dict) else {}


def int_of(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def display_of(c: Component) -> dict[str, Any]:
    display = c.get("display")
    return display if isinstance(display, dict) else {}


def card_field(c: Component, key: str) -> Any:
    """A card option set either at the top level or under ``display:``."""
    value = c.get(key)
    return value if value is not None else display_of(c).get(key)


def is_main_tab(tab: Tab) -> bool:
    flag = tab.get("is_main_tab")
    if flag is not None:
        return bool(flag)
    return bool(tab.get("main_tab_name"))


def grid_sections(tab: Tab) -> list[dict[str, Any]]:
    return [s for s in tab.get("grid_sections") or [] if isinstance(s, dict)]


def filter_sections(tab: Tab) -> list[dict[str, Any]]:
    return [s for s in tab.get("filter_sections") or [] if isinstance(s, dict)]


def section_named(tab: Tab, name: Any) -> dict[str, Any] | None:
    for section in grid_sections(tab):
        if section.get("name") == name:
            return section
    return None


def tab_title(tab: Tab) -> str:
    return str(tab.get("title") or tab.get("main_tab_name") or "tab")


def section_components(tab: Tab, section: str | None) -> list[Component]:
    """Components of one grid section (``None``: those with no section)."""
    return [c for c in components(tab) if (c.get("section") or None) == section]


def autofits(tab: Tab, comp: Component) -> bool:
    """Whether the viewer sizes this tile to its content at render."""
    return tab.get("autofit") is not False and layout_of(comp).get("fit") != "fixed"


def config_of(c: Component) -> dict[str, Any]:
    config = c.get("config")
    return config if isinstance(config, dict) else {}


def viz_kind(c: Component) -> str:
    config = config_of(c)
    return str(c.get("viz_kind") or config.get("viz_kind") or "")


def is_compact_card(tab: Tab, c: Component) -> bool:
    variant = c.get("variant")
    if variant is None:
        variant = (section_named(tab, c.get("section")) or {}).get("card_variant")
    return variant == "compact"


def estimate_text_floor(tab: Tab, c: Component) -> int | None:
    """Rows a text tile needs, as the shipped dashboard lint sizes it (None: unknown)."""
    try:
        from depictio.models.components.text_layout import estimate_text_rows
    except ImportError:  # pragma: no cover - the lint then skips the text floor
        return None
    layout = layout_of(c)
    need = estimate_text_rows(str(c.get("body") or ""), layout.get("w") or GRID_COLUMNS)
    return math.ceil(need / 2) if autofits(tab, c) else need


def height_floor(tab: Tab, c: Component) -> int | None:
    """The least stored ``h`` this component should have, or None when no floor applies."""
    kind = c.get("component_type")
    if kind == "text":
        return estimate_text_floor(tab, c)
    if kind == "card":
        return CARD_COMPACT_FLOOR if is_compact_card(tab, c) else HEIGHT_FLOORS["card"]
    if kind == "advanced_viz" and viz_kind(c) == "genome_view":
        return GENOME_VIEW_FLOOR
    return HEIGHT_FLOORS.get(str(kind))


# ---------------------------------------------------------------------------
# Card rows
# ---------------------------------------------------------------------------


class CardSlot:
    """One column slot of a card row: the cards in it (route alternates share a slot)."""

    def __init__(self, x: int, w: int | None, cards: list[Component]) -> None:
        self.x = x
        self.w = w
        self.cards = cards


class CardRow:
    def __init__(self, section: str | None, y: int, slots: list[CardSlot]) -> None:
        self.section = section
        self.y = y
        self.slots = slots

    @property
    def cards(self) -> list[Component]:
        return [c for s in self.slots for c in s.cards]


def card_rows(tab: Tab) -> list[CardRow]:
    """Rows (same section and ``y``) whose every tile is a card, with at least one card."""
    rows: dict[tuple[str | None, int], list[Component]] = {}
    for c in components(tab):
        if c.get("component_type") == "interactive":
            continue
        layout = layout_of(c)
        y = int_of(layout.get("y"))
        if y is None:
            continue
        rows.setdefault((c.get("section") or None, y), []).append(c)
    out: list[CardRow] = []
    for (section, y), tiles in rows.items():
        if not all(t.get("component_type") == "card" for t in tiles):
            continue
        by_x: dict[int, list[Component]] = {}
        for card in tiles:
            x = int_of(layout_of(card).get("x"))
            if x is None:
                break
            by_x.setdefault(x, []).append(card)
        else:
            slots = [
                CardSlot(x, int_of(layout_of(cards[0]).get("w")), cards)
                for x, cards in sorted(by_x.items())
            ]
            out.append(CardRow(section, y, slots))
    return out


# ---------------------------------------------------------------------------
# Text fields
# ---------------------------------------------------------------------------


def text_fields(tab: Tab) -> Iterator[tuple[str, str]]:
    """``(where, text)`` for every reader-facing string of a tab.

    ``where`` is ``tab.<key>``, ``section.<key>`` or ``<tag>.<key>``; a live value's
    filter reads ``<tag>.values.<name>`` (it can pin a megatest sample as surely as
    prose can, but it is not prose).
    """
    for key in ("title", "subtitle", "main_tab_name"):
        if tab.get(key):
            yield f"tab.{key}", str(tab[key])
    for section in [*grid_sections(tab), *filter_sections(tab)]:
        for key in ("name", "description"):
            if section.get(key):
                yield f"section.{key}", str(section[key])
    for c in components(tab):
        for key in TEXT_KEYS:
            if c.get(key):
                yield f"{label(c)}.{key}", str(c[key])
        caption = display_of(c).get("caption")
        if caption:
            yield f"{label(c)}.display.caption", str(caption)
        for name, spec in (c.get("values") or {}).items():
            if isinstance(spec, dict) and spec.get("filter_expr"):
                yield f"{label(c)}.values.{name}", str(spec["filter_expr"])


_SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def is_snake_case(name: str) -> bool:
    return bool(_SNAKE_RE.match(name))
