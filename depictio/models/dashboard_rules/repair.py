"""Safe, deterministic repairs for the lint findings that have exactly one right answer.

``repair_dashboard`` never invents content. It raises heights to their floor, replaces
em dashes, lays a card row out as 4 x w2 or 2 x w4, and drops styling keys the rules
forbid. Everything else (a long section description, a missing caption, a duplicated
icon colour) needs a decision and stays a lint finding.
"""

from __future__ import annotations

import copy
from typing import Any

from depictio.models.dashboard_rules._common import (
    LEGACY_CARD_KEYS_FOR_REPAIR,
    Component,
    Tab,
    card_rows,
    components,
    display_of,
    grid_sections,
    height_floor,
    int_of,
    is_compact_card,
    label,
    layout_of,
)
from depictio.models.dashboard_rules.prose import EM_DASH

# Fields where an em dash can be replaced without breaking a reference: section and tab
# names are link targets (``section:``, ``tab:``) and stay as authored.
_PROSE_KEYS = ("subtitle", "description", "body", "caption", "title")
_SPACED = f" {EM_DASH} "


def _replace_em_dash(text: str) -> str:
    return text.replace(_SPACED, " – ").replace(EM_DASH, ", ")


def _fix_em_dashes(tab: Tab, fixes: list[str]) -> None:
    def fix(owner: dict[str, Any], key: str, where: str) -> None:
        value = owner.get(key)
        if isinstance(value, str) and EM_DASH in value:
            owner[key] = _replace_em_dash(value)
            fixes.append(
                f"{where}: replaced an em dash in {key} (' – ' between clauses, else a comma)"
            )

    if tab.get("subtitle"):
        fix(tab, "subtitle", "tab")
    for section in grid_sections(tab):
        fix(section, "description", f"section '{section.get('name')}'")
    for c in components(tab):
        for key in _PROSE_KEYS:
            fix(c, key, label(c))
        display = c.get("display")
        if isinstance(display, dict):
            fix(display, "caption", label(c))


def _section_key(c: Component) -> str | None:
    return c.get("section") or None


def _fix_heights(tab: Tab, fixes: list[str]) -> None:
    """Raise heights to their floor, then push the rows below down by the growth."""
    raised: list[tuple[Component, int, int]] = []  # (component, old bottom, delta)
    for c in components(tab):
        layout = layout_of(c)
        h, y = int_of(layout.get("h")), int_of(layout.get("y"))
        floor = height_floor(tab, c)
        if h is None or floor is None or h >= floor:
            continue
        raised.append((c, (y or 0) + h, floor - h))
        fixes.append(f"{label(c)}: raised h from {h} to {floor} ({c.get('component_type')} floor)")
        layout["h"] = floor
    if not raised:
        return
    for c in components(tab):
        layout = layout_of(c)
        y = int_of(layout.get("y"))
        if y is None:
            continue
        shift = max(
            (
                delta
                for r, old_bottom, delta in raised
                if r is not c and _section_key(r) == _section_key(c) and old_bottom <= y
            ),
            default=0,
        )
        if shift:
            layout["y"] = y + shift


def _shift_below(tab: Tab, section: str | None, from_y: int, delta: int, skip: set[int]) -> None:
    for c in components(tab):
        if id(c) in skip or _section_key(c) != section:
            continue
        layout = layout_of(c)
        y = int_of(layout.get("y"))
        if y is not None and y >= from_y:
            layout["y"] = y + delta


def _fix_card_rows(tab: Tab, fixes: list[str]) -> None:
    for row in sorted(card_rows(tab), key=lambda r: (r.section or "", -r.y)):
        # Bottom-up so a shift of the rows below never moves a row not yet repaired.
        if all(is_compact_card(tab, c) for c in row.cards):
            continue
        n = len(row.slots)
        where = f"section '{row.section}'" if row.section else f"row y={row.y}"
        if n == 4:
            if any(s.w != 2 for s in row.slots):
                for i, slot in enumerate(row.slots):
                    for c in slot.cards:
                        layout_of(c).update({"x": 2 * i, "w": 2})
                fixes.append(f"{where}: laid the 4 cards out as 4 x w2")
        elif n == 2:
            if any(s.w != 4 for s in row.slots):
                for i, slot in enumerate(row.slots):
                    for c in slot.cards:
                        layout_of(c).update({"x": 4 * i, "w": 4})
                fixes.append(f"{where}: laid the 2 cards out as 2 x w4")
        elif n == 3:
            extra = row.slots[2]
            height = max(int_of(layout_of(c).get("h")) or 2 for c in row.cards)
            for i, slot in enumerate(row.slots[:2]):
                for c in slot.cards:
                    layout_of(c).update({"x": 4 * i, "w": 4})
            moved = {id(c) for c in extra.cards}
            _shift_below(tab, row.section, row.y + height, height, moved)
            for c in extra.cards:
                layout_of(c).update({"x": 0, "y": row.y + height, "w": 4})
            names = ", ".join(label(c) for c in extra.cards)
            fixes.append(
                f"{where}: 3 cards on a 4-slot row; re-widthed the first two to w4 and moved "
                f"{names} to the next row (add a fourth card to pair it, or merge two)"
            )


def _fix_legacy_and_fit(tab: Tab, fixes: list[str]) -> None:
    for c in components(tab):
        layout = layout_of(c)
        if layout.get("fit") == "fixed":
            layout.pop("fit")
            fixes.append(f"{label(c)}: dropped layout fit: fixed")
        if c.get("component_type") != "card":
            continue
        removed = []
        for owner in (c, display_of(c)):
            for key in LEGACY_CARD_KEYS_FOR_REPAIR:
                if key in owner:
                    owner.pop(key)
                    removed.append(key)
            if owner.get("icon_style") == "badge":
                owner.pop("icon_style")
                removed.append("icon_style: badge")
        if removed:
            fixes.append(f"{label(c)}: removed {', '.join(removed)}")


def _repair_tab(tab: Tab, fixes: list[str]) -> None:
    _fix_card_rows(tab, fixes)
    _fix_heights(tab, fixes)
    _fix_legacy_and_fit(tab, fixes)
    _fix_em_dashes(tab, fixes)


def repair_dashboard(doc: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """A repaired deep copy of ``doc`` (a tab, or a ``{main_dashboard, tabs}`` document).

    Returns ``(repaired, fixes)``; ``fixes`` lists, in plain words, what was changed.
    The input is never modified. Run :func:`lint_dashboard` on the result for what is left.
    """
    repaired = copy.deepcopy(doc)
    fixes: list[str] = []
    if "main_dashboard" in repaired:
        tabs = [repaired.get("main_dashboard") or {}, *(repaired.get("tabs") or [])]
    else:
        tabs = [repaired]
    for tab in tabs:
        if isinstance(tab, dict):
            _repair_tab(tab, fixes)
    return repaired, fixes
