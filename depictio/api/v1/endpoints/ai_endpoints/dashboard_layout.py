"""Deterministic funnel layout for a generated dashboard.

`layout_dashboard` takes a normalised `DashboardPlan` and the filled lite
component dicts and returns them with an explicit `layout: {x, y, w, h}` and
`section` in the shape `DashboardDataLite` consumes, plus the `filter_sections`
and `grid_sections` specs (`FilterSectionSpec` fields only).

Boxes follow what the builder gives each type by default
(`defaultLayoutForType` in packages/depictio-react-core/src/api.ts) and what
the seeded dashboards use, on the 8-column main grid:

- interactive: x=0, w=1, h=3, stacked in the left panel;
- text: w=8, first in its grid section, tall enough for its body (h=1 for a
  heading alone);
- card: w=2, h=2 in rows of four, or w=4 in rows of two, never three on a
  row (RULES.md 4, 5): a short last row is widened so every row is full
  (3 left: 4/4 then 8, 2 left: 4/4, 1 left: 8). The cards of a row get
  distinct icon colours, and those of a `key_figures` section the
  `headline` variant;
- figure, map, image, multiqc: w=4, h=5 in pairs; a lone trailing one is
  widened to 8;
- advanced_viz: w=8, h=8;
- table: w=8, h=6, last in its section; a section holding nothing but tables
  (and their header) starts collapsed, the way the reference dashboards fold
  their raw-data table.

`y` is section-relative: the viewer draws one sub-grid per section
(`_recompact_main_grid` in dashboards_endpoints/routes.py packs the same way)
and the left panel orders each section's controls by their own `y`.
"""

from __future__ import annotations

import math
from copy import deepcopy
from typing import Any

from depictio.api.v1.endpoints.ai_endpoints.dashboard_plan import DashboardPlan, SectionSpec

GRID_COLS = 8

INTERACTIVE_BOX = {"w": 1, "h": 3}
TEXT_BOX = {"w": GRID_COLS, "h": 1}
CARD_BOX = {"w": 2, "h": 2}
CHART_BOX = {"w": 4, "h": 5}
ADVANCED_VIZ_BOX = {"w": GRID_COLS, "h": 8}
TABLE_BOX = {"w": GRID_COLS, "h": 6}

# Types laid out as half-width charts in pairs.
CHART_TYPES: frozenset[str] = frozenset({"figure", "map", "image", "multiqc"})

# Order the type groups take inside a grid section.
_GROUP_ORDER: tuple[str, ...] = ("text", "card", "chart", "advanced_viz", "table")

_DEFAULT_FILTER_SECTION = "Filters"
_DEFAULT_GRID_SECTION = "Overview"


# Shades the cards of one row take from their section's hue (RULES.md 5: shades
# 4 to 9 stay readable on the light theme), by how many cards the row holds.
_ROW_SHADES: dict[int, tuple[int, ...]] = {2: (5, 8), 4: (4, 6, 8, 9)}
_DEFAULT_HUE = "blue"


def card_rows(n: int) -> list[list[int]]:
    """Widths per row for `n` cards on the 8-column grid, every row summing to 8.

    Full rows are four cards of w=2. The remainder is never three cards on a
    row: 3 cards become two w=4 and a full-width one on the next row, 2 become
    4/4, 1 becomes 8.
    """
    rows = [[CARD_BOX["w"]] * 4 for _ in range(n // 4)]
    rest = n % 4
    if rest == 3:
        rows.extend([[4, 4], [GRID_COLS]])
    elif rest == 2:
        rows.append([4, 4])
    elif rest == 1:
        rows.append([GRID_COLS])
    return rows


def text_height(comp: dict[str, Any], width: int = GRID_COLS) -> int:
    """Rows a text tile needs for its body (1 for a heading alone), as the lint sizes it."""
    body = str(comp.get("body") or "")
    if not body.strip():
        return TEXT_BOX["h"]
    try:
        from depictio.models.components.text_layout import estimate_text_rows
    except ImportError:  # pragma: no cover
        return TEXT_BOX["h"]
    # The viewer autofits a text tile, so half the estimate is the stored floor.
    return max(TEXT_BOX["h"], math.ceil(estimate_text_rows(body, width) / 2))


def _hue_of(color: Any) -> str | None:
    """A Mantine palette name out of a section colour or a card's `icon_color`."""
    if not isinstance(color, str) or not color.strip():
        return None
    name = color.strip().split(".")[0].casefold()
    from depictio.api.v1.endpoints.ai_endpoints.component_style import COLOR_BY_NAME

    if name in COLOR_BY_NAME:
        return name
    for hue, hex_ in COLOR_BY_NAME.items():
        if hex_.casefold() == name:
            return hue
    return None


def _distinct_icon_colors(row: list[dict[str, Any]], hue: str | None, *, force: bool) -> None:
    """Give the cards of one row distinct icon colours: shades of one hue.

    A row whose cards already differ is left alone unless `force`; a row with
    a repeated colour (or none, under a section colour they would all share)
    is restyled in place. Mutates the card dicts, which are the layout pass's
    own copies.
    """
    if len(row) < 2:
        return
    colors = [c.get("icon_color") for c in row]
    distinct = all(colors) and len({str(c).casefold() for c in colors}) == len(colors)
    if distinct and not force:
        return
    shades = _ROW_SHADES.get(len(row))
    if shades is None:
        shades = tuple(range(4, 10))[: len(row)]
    base = hue or _hue_of(colors[0]) or _DEFAULT_HUE
    for card, shade in zip(row, shades, strict=False):
        card["icon_color"] = f"{base}.{shade}"


def _group_of(component_type: str) -> str:
    if component_type in CHART_TYPES:
        return "chart"
    if component_type in ("text", "card", "advanced_viz", "table"):
        return component_type
    # Anything unknown is laid out as a half-width chart.
    return "chart"


def _layout_grid_section(
    components: list[dict[str, Any]], spec: SectionSpec | None = None
) -> list[dict[str, Any]]:
    """Assign section-relative boxes to one grid section's components, in group order.

    `spec` is the section's plan entry when the caller has it: a
    `key_figures` section draws its cards as headline cards.
    """
    groups: dict[str, list[dict[str, Any]]] = {name: [] for name in _GROUP_ORDER}
    for comp in components:
        groups[_group_of(str(comp.get("component_type", "")))].append(comp)

    out: list[dict[str, Any]] = []
    y = 0
    key_figures = spec is not None and spec.role == "key_figures"
    section_hue = _hue_of(spec.color) if spec is not None and spec.color != "gray" else None

    for comp in groups["text"]:
        h = text_height(comp)
        out.append(_boxed(comp, 0, y, w=TEXT_BOX["w"], h=h))
        y += h

    cards = [dict(c) for c in groups["card"]]
    if key_figures:
        for card in cards:
            card.setdefault("variant", "headline")
    i = 0
    for widths in card_rows(len(cards)):
        row = cards[i : i + len(widths)]
        _distinct_icon_colors(row, section_hue, force=key_figures)
        x = 0
        for card, w in zip(row, widths, strict=True):
            out.append(_boxed(card, x, y, w=w, h=CARD_BOX["h"]))
            x += w
        i += len(widths)
        y += CARD_BOX["h"]

    charts = groups["chart"]
    for start in range(0, len(charts), 2):
        pair = charts[start : start + 2]
        if len(pair) == 2:
            out.append(_boxed(pair[0], 0, y, **CHART_BOX))
            out.append(_boxed(pair[1], CHART_BOX["w"], y, **CHART_BOX))
        else:
            out.append(_boxed(pair[0], 0, y, w=GRID_COLS, h=CHART_BOX["h"]))
        y += CHART_BOX["h"]

    for comp in groups["advanced_viz"]:
        out.append(_boxed(comp, 0, y, **ADVANCED_VIZ_BOX))
        y += ADVANCED_VIZ_BOX["h"]

    for comp in groups["table"]:
        out.append(_boxed(comp, 0, y, **TABLE_BOX))
        y += TABLE_BOX["h"]

    return out


def _layout_filter_section(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    y = 0
    for comp in components:
        out.append(_boxed(comp, 0, y, **INTERACTIVE_BOX))
        y += INTERACTIVE_BOX["h"]
    return out


def _boxed(comp: dict[str, Any], x: int, y: int, *, w: int, h: int) -> dict[str, Any]:
    boxed = dict(comp)
    boxed["layout"] = {"x": x, "y": y, "w": w, "h": h}
    return boxed


def _section_dict(spec: SectionSpec, *, collapsed: bool = False) -> dict[str, Any]:
    """A `FilterSectionSpec`-shaped dict; None-valued keys are left out."""
    out: dict[str, Any] = {"name": spec.name}
    for key in ("icon", "color", "description"):
        value = getattr(spec, key)
        if value:
            out[key] = value
    if spec.role == "key_figures":
        out["card_variant"] = "headline"
    if collapsed:
        out["collapsed"] = True
    return out


def layout_dashboard(
    plan: DashboardPlan, components: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Place every component and describe the sections, deterministically.

    Components are matched to the plan by `tag`; a component the plan does
    not know keeps its own `section` when it has one, else interactives go
    to the first filter section and tiles to the last grid section (a
    default section is created when the plan has none). Sections come out in
    the plan's order, then any section only the components named, in order
    of first appearance; sections nothing landed in are omitted.

    Returns `(components, filter_sections, grid_sections)`: deep copies of the
    inputs with `section` and `layout` set, emitted filter panel first and
    then grid section by grid section, plus the two section spec lists.
    """
    planned = {c.tag: c for c in plan.components}

    filter_specs: dict[str, SectionSpec] = {s.name: s for s in plan.filter_sections}
    grid_specs: dict[str, SectionSpec] = {s.name: s for s in plan.grid_sections}
    filter_members: dict[str, list[dict[str, Any]]] = {name: [] for name in filter_specs}
    grid_members: dict[str, list[dict[str, Any]]] = {name: [] for name in grid_specs}

    for original in components:
        comp = deepcopy(original)
        component_type = str(comp.get("component_type", ""))
        is_filter = component_type == "interactive"
        specs, members = (filter_specs, filter_members) if is_filter else (grid_specs, grid_members)

        entry = planned.get(str(comp.get("tag", "")))
        section = entry.section if entry is not None else str(comp.get("section") or "").strip()
        if not section:
            if specs:
                section = next(iter(specs)) if is_filter else list(specs)[-1]
            else:
                section = _DEFAULT_FILTER_SECTION if is_filter else _DEFAULT_GRID_SECTION
        if section not in specs:
            specs[section] = SectionSpec(name=section)
            members[section] = []
        comp["section"] = section
        members[section].append(comp)

    out_components: list[dict[str, Any]] = []
    out_filter_sections: list[dict[str, Any]] = []
    out_grid_sections: list[dict[str, Any]] = []

    for name, spec in filter_specs.items():
        section_components = filter_members[name]
        if not section_components:
            continue
        out_components.extend(_layout_filter_section(section_components))
        out_filter_sections.append(_section_dict(spec))

    for name, spec in grid_specs.items():
        section_components = grid_members[name]
        if not section_components:
            continue
        out_components.extend(_layout_grid_section(section_components, spec))
        tiles = [c for c in section_components if c.get("component_type") != "text"]
        only_tables = bool(tiles) and all(c.get("component_type") == "table" for c in tiles)
        out_grid_sections.append(_section_dict(spec, collapsed=only_tables))

    return out_components, out_filter_sections, out_grid_sections
