"""Deterministic grid layout for a composed dashboard.

Every component gets an explicit ``layout`` box: without one the importer falls
back to the legacy 48-column auto layout, which on the 8-column grid makes
12-row tiles. The rules follow the shipped templates and the AI generator's
layout (#1028), so a composed dashboard reads like a hand-written one:

- each section restarts at ``y: 0`` (the viewer packs sections separately);
- inside a section: text, then cards in full rows (4 x w2, the remainder
  3/3/2, 4/4 or one wide), then figures and MultiQC plots in pairs (a lone one
  widened), then advanced visualisations full width, then tables full width;
- filters stack in the 1-column left panel.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from depictio.models.components.text_layout import estimate_text_rows

GRID_COLS = 8
CARD = (2, 2)
CHART = (4, 5)
ADVANCED = (8, 7)
TABLE = (8, 6)
FILTER = (1, 3)
TEXT_CHARS_PER_ROW = 300  # the shipped-YAML test's budget for a text tile's height

_ORDER = {"text": 0, "card": 1, "figure": 2, "multiqc": 2, "advanced_viz": 3, "table": 4}


def card_row_widths(n: int) -> list[int]:
    """Widths for ``n`` cards so every row is full: rows of four, then 3/3/2, 4/4 or 8.

    One card left over after full rows borrows one of them: five cards are
    3/3/2 then 4/4, not four and a lone card stretched across the grid.
    """
    widths: list[int] = []
    full, rest = divmod(n, 4)
    if rest == 1 and full:
        full -= 1
        widths += [CARD[0]] * (4 * full) + [3, 3, 2, 4, 4]
        return widths
    widths += [CARD[0]] * (4 * full)
    widths += {0: [], 1: [8], 2: [4, 4], 3: [3, 3, 2]}[rest]
    return widths


def table_height(rows: int, paginated: bool = True) -> int:
    """Stored grid rows of a table: the floor of RULES 10, which the viewer shrinks to fit.

    ``rows`` and ``paginated`` are kept for the callers that know a table's length; a
    table is autofitted to its content at render, so the stored height is only a floor.
    """
    return TABLE[1]


def text_height(body: str, width: int = GRID_COLS) -> int:
    """Rows a text tile needs: the estimate the shipped-dashboard lint sizes it by."""
    return max(1, estimate_text_rows(body, width), -(-len(body) // TEXT_CHARS_PER_ROW))


def _set(component: dict, x: int, y: int, w: int, h: int) -> None:
    component["layout"] = {"x": x, "y": y, "w": w, "h": h}


def layout_section(components: list[dict], heights: dict[str, int] | None = None) -> int:
    """Lay one grid section out in place, ordered by kind; returns its height."""
    ordered = sorted(components, key=lambda c: _ORDER.get(c["component_type"], 5))
    y = 0
    texts = [c for c in ordered if c["component_type"] == "text"]
    cards = [c for c in ordered if c["component_type"] == "card"]
    charts = [c for c in ordered if c["component_type"] in ("figure", "multiqc")]
    advanced = [c for c in ordered if c["component_type"] == "advanced_viz"]
    tables = [c for c in ordered if c["component_type"] == "table"]
    other = [
        c
        for c in ordered
        if c["component_type"] not in ("text", "card", "figure", "multiqc", "advanced_viz", "table")
    ]

    for text in texts:
        h = text_height(str(text.get("body") or ""))
        _set(text, 0, y, GRID_COLS, h)
        y += h

    x = 0
    for card, w in zip(cards, card_row_widths(len(cards)), strict=True):
        if x + w > GRID_COLS:
            x, y = 0, y + CARD[1]
        _set(card, x, y, w, CARD[1])
        x += w
    if cards:
        y += CARD[1]

    for i in range(0, len(charts), 2):
        pair = charts[i : i + 2]
        if len(pair) == 1:
            # A lone tile (a MultiQC table among them) may say how tall it is.
            h = (heights or {}).get(pair[0].get("tag", ""), CHART[1])
            _set(pair[0], 0, y, GRID_COLS, h)
            y += h
            continue
        _set(pair[0], 0, y, CHART[0], CHART[1])
        _set(pair[1], CHART[0], y, CHART[0], CHART[1])
        y += CHART[1]

    for comp in [*advanced, *other]:
        _set(comp, 0, y, *ADVANCED)
        y += ADVANCED[1]

    for table in tables:
        h = (heights or {}).get(table.get("tag", ""), TABLE[1])
        _set(table, 0, y, TABLE[0], h)
        y += h

    components[:] = ordered
    return y


def layout_filters(components: Iterable[dict]) -> None:
    """Stack filter controls in the left panel."""
    y = 0
    for component in components:
        _set(component, 0, y, *FILTER)
        y += FILTER[1]


def layout_dashboard(dashboard: dict, heights: dict[str, int] | None = None) -> None:
    """Lay out every section of one dashboard (or tab) document in place.

    ``heights``: a tile's height by tag, for tables whose length is known.
    """
    # A filter section and a grid section may share a name (the import keys them
    # by kind and name): a filter is an interactive component of a filter section.
    filter_names = {s["name"] for s in dashboard.get("filter_sections") or []}
    by_section: dict[tuple[bool, str | None], list[dict]] = {}
    for component in dashboard.get("components") or []:
        section = component.get("section")
        is_filter = component.get("component_type") == "interactive" and section in filter_names
        by_section.setdefault((is_filter, section), []).append(component)
    for (is_filter, _), members in by_section.items():
        if all("layout" in c for c in members):
            continue  # laid out by whoever wrote it (the Overview skeleton)
        if is_filter:
            layout_filters(members)
        else:
            layout_section(members, heights)


def _section_rows(dashboard: dict, name: str) -> int:
    return max(
        (
            c["layout"]["y"] + c["layout"]["h"]
            for c in dashboard.get("components") or []
            if c.get("section") == name and "layout" in c
        ),
        default=0,
    )


def fit_open_sections(
    dashboard: dict[str, Any], max_open: int = 3, max_rows: int = 20, skip: Iterable[str] = ()
) -> None:
    """Collapse the detail sections that do not fit the tab's height budget (RULES 4, 11).

    The first section (the KPI strip) stays open and counts against ``max_rows``; of the
    detail sections after it, the first stays open whatever its height, and the next ones
    while there are at most ``max_open`` of them and the rows still fit. ``skip``: sections
    left as they are.
    """
    skipped = set(skip)
    grid = dashboard.get("grid_sections") or []
    used = 0
    detail_open = 0
    for i, section in enumerate(grid):
        name = section["name"]
        rows = _section_rows(dashboard, name)
        if name in skipped or rows == 0 or section.get("collapsed"):
            continue
        members = [c for c in dashboard["components"] if c.get("section") == name]
        if i == 0 and all(c.get("component_type") == "card" for c in members):
            used += rows
            continue
        if detail_open < max_open and (detail_open == 0 or used + rows <= max_rows):
            detail_open += 1
            used += rows
        else:
            section["collapsed"] = True
