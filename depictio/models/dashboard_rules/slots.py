"""The slots of a template skeleton: the parts an AI may fill, and nothing else.

The skeleton (``skeleton.py``) lays a dashboard out by the authoring rules:
tabs, sections, colours, heights, positions. Every part whose content depends
on the data (which number a key figure shows, the intro of a tab, the findings,
a caption) is a *slot*: the skeleton writes a deterministic default into the
dashboard YAML, so the template is valid and follows the rules as it stands,
and lists the slot in ``slots.yaml`` beside it. An AI filler may then replace a
slot's value, and only that; colours, layout and sections never come from it.

A slot is addressed by tab title, component tag and a dotted field path
(``display.caption``), or by tab title and a tab-level field when ``tag`` is
None (``subtitle``).
"""

from __future__ import annotations

import copy
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

SlotKind = Literal[
    "text",  # a markdown body (intro, about, study, run, steps, findings)
    "short_text",  # one line: a tab subtitle (a question), a caption, a description
    "card",  # a key figure: one of `candidates` (each a card dict), then its caption
    "choice",  # one of `candidates` (strings or dicts), e.g. a tab's lead figure
]


class Slot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="Stable id, e.g. 'overview.key_figures.1', 'tab.qc.intro'")
    kind: SlotKind
    tab: str = Field(description="Title of the tab the slot is on (the main tab's title too)")
    tag: str | None = Field(default=None, description="Component tag; None for a tab-level field")
    field: str = Field(description="Dotted path in the component (or the tab), e.g. 'body'")
    default: Any = Field(description="The value the skeleton wrote; kept when filling fails")
    purpose: str = Field(default="", description="What the slot is for, in one sentence")
    max_chars: int | None = None
    candidates: list[Any] = Field(default_factory=list)
    context: dict[str, Any] = Field(
        default_factory=dict,
        description="What a filler needs: collections, columns, tool descriptions, tab names",
    )


class SlotSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slots: list[Slot] = Field(default_factory=list)

    def get(self, slot_id: str) -> Slot | None:
        return next((s for s in self.slots if s.id == slot_id), None)

    def to_yaml(self) -> str:
        return yaml.safe_dump(
            self.model_dump(exclude_defaults=True), sort_keys=False, allow_unicode=True
        )

    @classmethod
    def from_yaml(cls, text: str) -> SlotSet:
        return cls.model_validate(yaml.safe_load(text) or {})


def _tabs(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """The multi-tab document's tabs, main first."""
    main = doc.get("main_dashboard")
    if isinstance(main, dict):
        return [main, *[t for t in doc.get("tabs") or [] if isinstance(t, dict)]]
    return [doc]


def find_target(doc: dict[str, Any], slot: Slot) -> dict[str, Any] | None:
    """The dict that holds the slot's field: the component, or the tab."""
    for tab in _tabs(doc):
        if tab.get("title") != slot.tab:
            continue
        if slot.tag is None:
            return tab
        for component in tab.get("components") or []:
            if isinstance(component, dict) and component.get("tag") == slot.tag:
                return component
    return None


def read_slot(doc: dict[str, Any], slot: Slot) -> Any:
    target = find_target(doc, slot)
    if target is None:
        return None
    node: Any = target
    for key in slot.field.split("."):
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


#: What a card shows (its data and how it reads it), as opposed to where it sits.
CARD_CONTENT_KEYS = frozenset(
    {
        "workflow_tag",
        "data_collection_tag",
        "title",
        "column_name",
        "column_type",
        "aggregation",
        "aggregations",
        "secondary_layout",
        "breakdown_col",
        "top_n_count",
        "coverage_max",
        "threshold_value",
        "threshold_direction",
        "threshold_warn",
        "attrition_cols",
        "trend_col",
        "filter_expr",
        "format",
    }
)


def apply_slot(doc: dict[str, Any], slot: Slot, value: Any) -> dict[str, Any]:
    """A copy of ``doc`` with the slot's field set to ``value``.

    A ``card`` slot's value is a card dict: its keys are merged into the
    component (the skeleton's layout, section and colours win over the
    value's, so a filler cannot move or recolour a card). Raises
    ``KeyError`` when the slot's tab or component is not in the document.
    """
    out = copy.deepcopy(doc)
    target = find_target(out, slot)
    if target is None:
        raise KeyError(f"slot {slot.id}: no tab '{slot.tab}' or component '{slot.tag}'")
    if slot.kind == "card" and isinstance(value, dict):
        protected = {k: target[k] for k in ("tag", "index", "section", "layout") if k in target}
        colour = (target.get("display") or {}).get("icon_color")
        # Another card's content replaces the old one's whole: a field the new card
        # lacks (a box plot's ``aggregations`` on a count of text) must not stay behind.
        for key in CARD_CONTENT_KEYS - value.keys():
            target.pop(key, None)
        target.update(copy.deepcopy(value))
        target.update(protected)
        if colour is not None:
            target.setdefault("display", {})["icon_color"] = colour
        return out
    keys = slot.field.split(".")
    node = target
    for key in keys[:-1]:
        node = node.setdefault(key, {})
    node[keys[-1]] = value
    return out
