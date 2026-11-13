"""Analysis mode readiness: switch selection on where a pick means something.

In the viewer's analysis mode a reader lassoes or clicks a selection on a component,
saves it as a named group, then colours figures by those groups. Which components can
start a selection is decided client-side (``supportsSelectionGrouping`` and
``advancedVizSelectionColumn`` in ``packages/depictio-react-core/src/selection.ts``);
this module mirrors that decision in Python (:func:`supports_selection_grouping`) and
is the rule that turns the flags on for a composed tab (:func:`make_analysis_ready`).

A selection is a set of values of one column, so the column must name something a
reader can group: a sample, or an entity (a gene, a variant, a peak). It is never a
column with one value (nothing to pick) and never free text that differs on every row
without being an id (a group of one-off strings means nothing in another tile).

A pure function of the components and the collections' profiles: no I/O.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from depictio.models.dashboard_rules.figure_design import (
    CollectionProfile,
    ColumnProfile,
    _norm_column,
)

#: Words that make a column an identifier of the thing a row (or a mark) is.
ENTITY_WORDS = frozenset(
    "id name key gene transcript isoform variant contig scaffold bin peptide fusion protein "
    "feature sample cluster family allele guide orf peak region locus asv otu taxon".split()
)

TEXT_DTYPES = frozenset({"String", "Utf8", "Categorical", "Enum"})

#: Scatter-like figures a lasso can select on (the viewer's ``supportsSelectionGrouping``).
SELECTABLE_VISU_TYPES = frozenset({"scatter", "scatter_3d"})

#: Advanced visualisations whose kinds select by default in the viewer
#: (``SELECTION_ON_BY_DEFAULT`` in selection.ts).
SELECTION_ON_BY_DEFAULT = frozenset(
    {
        "molecule_3d",
        "msa",
        "sequence_track",
        "hmm_logo",
        "secondary_structure",
        "domain_architecture",
        "pae_matrix",
        "ramachandran",
    }
)

#: Per kind, the config fields the viewer falls back to when ``selection_column`` is unset
#: (selection.ts ``advancedVizSelectionColumn``), then the default column name it uses.
_VIZ_FALLBACK: dict[str, tuple[tuple[str, ...], str | None]] = {
    "embedding": (("sample_id_col",), None),
    "stacked_bar": (("sample_id_col",), None),
    "manhattan": ((), None),
    "genome_view": ((), None),
    "profile": (("series_col",), None),
    "spatial_cells": (("cell_id_col",), "cell_id"),
    "scatter_xy": (("label_col",), None),
    "upset_plot": ((), None),
    "genome_chord": (("label_col",), None),
    "molecule_3d": (("position_col",), "position"),
    "sequence_track": (("position_col",), "position"),
    "hmm_logo": (("position_col",), "position"),
    "secondary_structure": (("position_col",), "position"),
    "pae_matrix": (("position_col",), "position"),
    "ramachandran": (("position_col",), "position"),
    "domain_architecture": (("label_col",), "label"),
    "allele_grid": (("allele_col",), "allele"),
    "pedigree": (("individual_col",), "individual"),
    "ranked_table": (("title_col",), "title"),
    "msa": (("seq_id_col",), "seq_id"),
    "lollipop": (("label_col", "position_col"), "position"),
    "ranked_distribution": (("feature_id_col",), "feature_id"),
}
#: The protein kinds pick a residue: they never read ``selection_column``.
_IGNORES_NAMED = frozenset(
    {
        "molecule_3d",
        "msa",
        "sequence_track",
        "hmm_logo",
        "secondary_structure",
        "pae_matrix",
        "ramachandran",
    }
)


def advanced_viz_selection_column(component: Mapping[str, Any]) -> str | None:
    """The column an advanced viz emits its selection on, or ``None`` when it cannot.

    The Python twin of ``advancedVizSelectionColumn`` for the kinds above.
    """
    config = component.get("config") or {}
    kind = str(component.get("viz_kind") or "")
    enabled = config.get("selection_enabled")
    if not isinstance(enabled, bool):
        enabled = kind in SELECTION_ON_BY_DEFAULT
    if not enabled or kind not in _VIZ_FALLBACK:
        return None

    def named(key: str) -> str | None:
        value = config.get(key)
        return value if isinstance(value, str) and value else None

    fields, default = _VIZ_FALLBACK[kind]
    if kind not in _IGNORES_NAMED and (found := named("selection_column")):
        return found
    for key in fields:
        if found := named(key):
            return found
    return default


def supports_selection_grouping(component: Mapping[str, Any]) -> bool:
    """Whether the viewer lets a reader save a selection on this component as a group."""
    kind = component.get("component_type")
    if kind == "figure":
        visu = component.get("visu_type") or "scatter"
        return bool(component.get("selection_enabled")) and visu in SELECTABLE_VISU_TYPES
    if kind == "table":
        return bool(component.get("row_selection_enabled"))
    if kind == "map":
        return bool(component.get("selection_enabled")) and (
            component.get("map_type") != "choropleth_map"
        )
    if kind == "image":
        return bool(component.get("image_column"))
    if kind == "advanced_viz":
        return advanced_viz_selection_column(component) is not None
    if kind == "jbrowse":
        return bool(component.get("selection_enabled"))
    return False


# ---------------------------------------------------------------------------
# Which columns can be picked on
# ---------------------------------------------------------------------------


def is_identifier(name: str) -> bool:
    """A column named like an identifier: ``gene``, ``variant_key``, ``sampleId``, ``peak_id``."""
    words = set(re.split(r"[^a-z0-9]+", name.lower()))
    return (
        bool(words & ENTITY_WORDS)
        or _norm_column(name) == "sample"
        or bool(re.search(r"[a-z]I[dD]$", name))
    )


def _per_row(profile: CollectionProfile, col: ColumnProfile) -> bool:
    return (
        bool(profile.n_rows) and col.n_unique is not None and col.n_unique >= (profile.n_rows or 0)
    )


def usable_key(profile: CollectionProfile, name: Any) -> bool:
    """Whether the values of ``name`` can be grouped by a reader.

    A text column with two or more values. When it holds a different value on every
    row it must be an identifier by name (a unique free-text column is not a thing a
    reader selects), and a column of paths names a file, not a record.
    """
    col = profile.columns.get(name) if isinstance(name, str) else None
    if col is None or col.dtype not in TEXT_DTYPES or col.n_unique is None:
        return False
    if col.n_unique < 2 or (profile.n_rows and col.n_null >= profile.n_rows):
        return False
    if any("/" in example for example in col.examples):
        return False
    return not _per_row(profile, col) or is_identifier(str(name))


def sample_column(profile: CollectionProfile) -> str | None:
    """The column naming the sample of each row, when the collection has one."""
    return next(
        (n for n in profile.columns if _norm_column(n) == "sample" and usable_key(profile, n)),
        None,
    )


def entity_column(profile: CollectionProfile) -> str | None:
    """An identifier that names each row once (a variant key, a peak id), sample aside."""
    return next(
        (
            n
            for n, col in profile.columns.items()
            if _norm_column(n) != "sample" and usable_key(profile, n) and _per_row(profile, col)
        ),
        None,
    )


def row_key(profile: CollectionProfile) -> str | None:
    """The column that says what one point (or row) is.

    The sample when each row is one sample; else the column naming each row; else the
    sample the rows belong to (a pick then names the samples it touches).
    """
    sample = sample_column(profile)
    if sample is not None and _per_row(profile, profile.columns[sample]):
        return sample
    return entity_column(profile) or sample


# ---------------------------------------------------------------------------
# The pass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Enabled:
    """One component the pass made selectable, and the column its selection is on."""

    tag: str
    kind: str  # "table", "scatter", "embedding"...
    column: str
    title: str = ""

    def __str__(self) -> str:
        label = f"{self.kind} '{self.title}'" if self.title else self.kind
        return f"{label} on {self.column}"


def _enable_figure(component: dict[str, Any], profile: CollectionProfile) -> Enabled | None:
    if component.get("mode") == "code":
        return None  # code draws its own marks; the selection column is not ours to bind
    visu = component.get("visu_type") or "scatter"
    if visu not in SELECTABLE_VISU_TYPES or component.get("selection_enabled"):
        return None
    column = row_key(profile)
    if column is None:
        return None
    component["selection_enabled"] = True
    component["selection_column"] = column
    return Enabled(str(component.get("tag")), str(visu), column, str(component.get("title") or ""))


def _enable_table(component: dict[str, Any], profile: CollectionProfile) -> Enabled | None:
    if component.get("row_selection_enabled"):
        return None
    column = row_key(profile)
    # A table that lists some columns only returns the values of those it shows.
    shown = component.get("columns") or []
    if column is None or (shown and column not in shown):
        return None
    component["row_selection_enabled"] = True
    component["row_selection_column"] = column
    return Enabled(str(component.get("tag")), "table", column, str(component.get("title") or ""))


def _viz_column(kind: str, config: Mapping[str, Any], profile: CollectionProfile) -> str | None:
    """The column a kind's selection is on, or ``None`` when no column fits it."""

    def bound(key: str) -> str | None:
        value = config.get(key)
        return value if isinstance(value, str) and value else None

    if kind in ("embedding", "stacked_bar"):
        # A point or a bar is one sample: the config's own sample column.
        found = bound("sample_id_col")
        return found if found and usable_key(profile, found) else None
    if kind == "scatter_xy":
        found = bound("label_col")
        return found if found and usable_key(profile, found) else row_key(profile)
    if kind == "profile":
        # A curve is the series; only a sample or an entity is something to group.
        found = bound("series_col")
        return found if found and usable_key(profile, found) and is_identifier(found) else None
    if kind in ("manhattan", "genome_view"):
        # The viewer has no default for a mark: name the entity it stands for.
        found = bound("feature_col")
        if found and usable_key(profile, found) and is_identifier(found):
            return found
        return entity_column(profile)
    if kind == "spatial_cells":
        found = bound("cell_id_col")
        return found if found and usable_key(profile, found) else None
    return None


#: The kinds the pass handles (the rest need a column only their data model can name).
VIZ_KINDS = ("embedding", "stacked_bar", "scatter_xy", "profile", "manhattan", "genome_view")


def _enable_viz(component: dict[str, Any], profile: CollectionProfile) -> Enabled | None:
    kind = str(component.get("viz_kind") or "")
    config = component.get("config")
    if (
        kind not in VIZ_KINDS
        or not isinstance(config, dict)
        or supports_selection_grouping(component)
    ):
        return None
    column = _viz_column(kind, config, profile)
    if column is None:
        return None
    config["selection_enabled"] = True
    # Kinds that fall back to a bound column need no second field; the others do.
    if advanced_viz_selection_column(component) != column:
        config["selection_column"] = column
    return Enabled(str(component.get("tag")), kind, column, str(component.get("title") or ""))


def make_analysis_ready(
    components: Sequence[dict[str, Any]],
    profiles: Mapping[str, CollectionProfile],
    check: Callable[[dict[str, Any]], str | None] | None = None,
) -> list[Enabled]:
    """Switch selection on, in place, wherever a pick is meaningful; return what was enabled.

    ``profiles``: by collection tag. A component of an unknown collection, or one whose
    collection has no sample or entity column to pick on, is left as it is. ``check``: a
    veto on the changed copy of a component (its problem, or ``None``).
    """
    enabled: list[Enabled] = []
    for component in components:
        profile = profiles.get(str(component.get("data_collection_tag")))
        if profile is None:
            continue
        kind = component.get("component_type")
        trial = copy.deepcopy(component)
        done: Enabled | None = None
        if kind == "figure":
            done = _enable_figure(trial, profile)
        elif kind == "table":
            done = _enable_table(trial, profile)
        elif kind == "advanced_viz":
            done = _enable_viz(trial, profile)
        if done is None or (check is not None and check(trial) is not None):
            continue
        component.update(trial)
        enabled.append(done)
    return enabled


def ready_count(components: Sequence[Mapping[str, Any]]) -> int:
    """How many of the components a reader can start a selection group on."""
    return sum(supports_selection_grouping(c) for c in components)


def describe(enabled: Sequence[Enabled], already: int = 0) -> tuple[str, str]:
    """The answer and the reason of a tab's decision."""
    if not enabled:
        return (
            "nothing enabled",
            "no figure, table or visualisation of the tab has a column naming a sample or an "
            "entity with two or more values to select on"
            + (f"; {already} already allow a selection" if already else ""),
        )
    answer = f"{len(enabled)} enabled: " + "; ".join(str(e) for e in enabled)
    reason = (
        "a selection saved as a group colours the other figures; it is switched on where a "
        "column names the sample or the entity a mark stands for (two or more values, an "
        "identifier when it differs on every row)"
        + (f"; {already} more already allowed a selection" if already else "")
    )
    return answer, reason
