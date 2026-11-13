"""Colour: a chart that compares samples or entities is never one flat colour.

A scatter of samples in one colour hides the question it asks (do the replicates
cluster? does a caller differ?). When the collection holds a categorical column that
splits the marks, the chart takes it:

1. the run's group column (condition, treatment, group, status...), 2 to 10 values;
2. else a categorical role of the collection (caller, tool, class, type, category...),
   2 to 12 values;
3. else the chart stays as it is.

Never the chart's own axes (a bar per sample coloured by sample says nothing twice), never
a column that differs on every row, and never a chart that already encodes a category
(a heatmap, a pie, a stacked bar). A pure function of the components and the collections'
profiles; the caller may veto a change with ``check`` (the composer validates the tile and
draws it on the run's rows).
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from depictio.models.dashboard_rules.figure_design import CollectionProfile

#: Name fragments of a sample-group column, the best match first.
GROUP_WORDS = ("group", "condition", "treatment", "population", "cohort", "status", "type")
#: Word-level names of a categorical role of a collection's rows.
ROLE_WORDS = frozenset("caller tool class category kind impact consequence biotype".split())
#: A group column colours well up to the palette Plotly cycles before it repeats a hue (10).
GROUP_MAX = 10
#: A role may run to a dozen values (the composer's group-column limit) before the legend
#: outgrows the plot.
ROLE_MAX = 12
COLOUR_MIN = 2

TEXT_DTYPES = frozenset({"String", "Utf8", "Categorical", "Enum"})

#: Advanced visualisations that compare samples or entities, with their colour role.
COLOUR_ROLES: dict[str, str] = {
    "embedding": "color_col",
    "scatter_xy": "color_col",
    "rarefaction": "group_col",
    "parallel_coordinates": "group_col",
}

#: Figures that draw one mark (or box) per row and take ``color`` without changing what is
#: plotted. Bars are left to the figure design (a sorted bar per sample is coloured there),
#: heatmaps, pies and the like already encode a category.
COLOURABLE_VISU = frozenset(
    {"scatter", "scatter_3d", "histogram", "box", "violin", "strip", "ecdf"}
)


@dataclass(frozen=True)
class Coloured:
    """One chart the rule coloured."""

    tag: str
    title: str
    column: str
    source: str  # "group" (the run's group column) or "role" (a categorical role)
    n_values: int
    kind: str  # the visu_type or viz_kind

    def reason(self) -> str:
        what = "the run's group column" if self.source == "group" else "a categorical role"
        return (
            f"{self.column} ({self.n_values} values) is {what} of the collection; a chart that "
            "compares samples or entities is split by one, not drawn in a single colour"
        )


def _colourable(profile: CollectionProfile, name: str, most: int) -> bool:
    col = profile.columns.get(name)
    if col is None or col.dtype not in TEXT_DTYPES or col.n_unique is None:
        return False
    if name.startswith("_") or not COLOUR_MIN <= col.n_unique <= most:
        return False
    if profile.n_rows and (col.n_unique >= profile.n_rows or col.n_null >= profile.n_rows):
        return False  # one value per row groups nothing
    return not any("/" in example for example in col.examples)


def candidates(
    profile: CollectionProfile,
    group_columns: Iterable[str] = (),
    exclude: Iterable[str] = (),
) -> list[tuple[str, str]]:
    """``(column, source)`` that could colour a chart of this collection, best first."""
    skip = set(exclude)
    found: list[tuple[str, str]] = []

    def add(name: str, source: str, most: int) -> None:
        if name not in skip and _colourable(profile, name, most) and name not in dict(found):
            found.append((name, source))

    for name in group_columns:
        add(name, "group", GROUP_MAX)
    by_word = sorted(
        (
            (min(i for i, w in enumerate(GROUP_WORDS) if w in name.lower()), name)
            for name in profile.columns
            if any(w in name.lower() for w in GROUP_WORDS)
        ),
    )
    for _, name in by_word:
        add(name, "group", GROUP_MAX)
    for name in profile.columns:
        if set(re.split(r"[^a-z0-9]+", name.lower())) & ROLE_WORDS:
            add(name, "role", ROLE_MAX)
    return found


def _strings(values: Iterable[Any]) -> set[str]:
    out: set[str] = set()
    for value in values:
        if isinstance(value, str):
            out.add(value)
        elif isinstance(value, (list, tuple)):
            out |= _strings(value)
    return out


def flat_role(component: Mapping[str, Any]) -> str | None:
    """The colour role of an advanced viz that draws one flat colour, or ``None``."""
    role = COLOUR_ROLES.get(str(component.get("viz_kind") or ""))
    config = component.get("config")
    if role is None or not isinstance(config, Mapping) or config.get(role):
        return None
    return role


def _recode(component: dict[str, Any], before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """Carry new kwargs into a figure written as code, when its code is the kwargs' chart."""
    code = component.get("code_content")
    old = f"kw = {dict(before)!r}"
    if not isinstance(code, str) or code.count(old) != 1:
        return False
    component["code_content"] = code.replace(old, f"kw = {dict(after)!r}")
    return True


def _figure_trial(
    component: dict[str, Any], column: str, kw: Mapping[str, Any]
) -> dict[str, Any] | None:
    """A copy of the figure coloured by ``column``, or ``None`` when its code cannot follow."""
    trial = copy.deepcopy(component)
    after = {**kw, "color": column}
    trial["dict_kwargs"] = after
    if component.get("mode") == "code" and not _recode(trial, kw, after):
        return None
    return trial


def _colour_one(
    component: dict[str, Any],
    profile: CollectionProfile,
    group_columns: Sequence[str],
    check: Callable[[dict[str, Any]], str | None] | None,
) -> Coloured | None:
    kind = component.get("component_type")
    kw = dict(component.get("dict_kwargs") or {})
    config = dict(component.get("config") or {})
    role = flat_role(component) if kind == "advanced_viz" else None
    if kind == "figure":
        if component.get("visu_type") not in COLOURABLE_VISU or kw.get("color"):
            return None
        axes = _strings(kw.values())
        shown = str(component.get("visu_type"))
    elif role is not None:
        axes = _strings(
            v for k, v in config.items() if k.endswith(("_col", "_cols", "_column", "_columns"))
        )
        shown = str(component.get("viz_kind"))
    else:
        return None
    for column, source in candidates(profile, group_columns, exclude=axes):
        if role is None:
            trial = _figure_trial(component, column, kw)
            if trial is None:
                return None  # code that is not the kwargs' chart cannot follow a new colour
        else:
            trial = copy.deepcopy(component)
            trial["config"] = {**config, role: column}
        if check is not None and check(trial) is not None:
            continue
        for key in ("dict_kwargs", "config", "code_content"):
            if key in trial:
                component[key] = trial[key]
        return Coloured(
            str(component.get("tag")),
            str(component.get("title") or ""),
            column,
            source,
            profile.columns[column].n_unique or 0,
            shown,
        )
    return None


def colour_flat_charts(
    components: Sequence[dict[str, Any]],
    profiles: Mapping[str, CollectionProfile],
    group_columns: Sequence[str] = (),
    check: Callable[[dict[str, Any]], str | None] | None = None,
) -> list[Coloured]:
    """Colour, in place, each chart that compares samples or entities in one flat colour.

    ``profiles``: by collection tag. ``group_columns``: the run's group column names (the
    sample sheet's), tried before any other group-like column the collection holds.
    ``check``: a veto on the changed copy of a component (its problem, or ``None``).
    """
    done: list[Coloured] = []
    for component in components:
        profile = profiles.get(str(component.get("data_collection_tag")))
        if profile is None:
            continue
        if (found := _colour_one(component, profile, group_columns, check)) is not None:
            done.append(found)
    return done
