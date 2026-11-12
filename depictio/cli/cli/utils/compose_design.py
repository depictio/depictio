"""Hand a tab's figures to an agent: the brief it reads, and its answer checked locally.

``compose_template(designer=...)`` asks one agent, once for the whole run, to
propose richer figures than the catalog's renders for each stage tab's question.
This module holds the two halves around that call:

- :func:`tab_brief` / :func:`build_request`: what the agent reads per tab (the
  question, the columns of each collection with their range or a few values, the
  visualisations whose schema fits, the figures the catalog already gives);
- :func:`apply_answer`: each proposal of the answer is validated against the lite
  models and the run's own rows (:func:`compose_trace.data_problem`). A proposal
  that fails is dropped with its reason; one that passes joins the tab's
  components, marked with ``DESIGNED_KEY`` for ``design_tab`` to place, annotate
  and describe. Nothing here trusts the agent: the rules keep anything unsourced
  or undrawable out (RULES 17).

The request and response shapes are the contract of ``POST /ai/design-figures``.
"""

from __future__ import annotations

import copy
import hashlib
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from depictio.cli.cli.utils import compose_trace
from depictio.models.components.advanced_viz.catalog import CatalogMark
from depictio.models.dashboard_rules.figure_design import (
    CATALOG_MARKS_KEY,
    DESIGNED_KEY,
    FORM_SECTIONS,
    CollectionProfile,
    ColumnProfile,
    FigureChoice,
    annotate,
    form_of,
)

#: Proposals a tab keeps from one answer.
MAX_PER_TAB = 3
#: Columns of a collection the brief describes.
MAX_COLUMNS = 40
MAX_EXAMPLES = 5
EXAMPLE_CHARS = 40
MAX_SUGGESTED_KINDS = 3

_TEXT_DTYPES = frozenset({"String", "Utf8", "Categorical", "Enum"})

#: How far past a column's range a mark may sit, as a share of that range.
MARK_SLACK = 0.5
_LINK = re.compile(r"(https?://\S+|\b10\.\d{4,9}/\S+)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# The brief
# ---------------------------------------------------------------------------


def column_profile(series: Any) -> ColumnProfile:
    """A column's dtype, uniques and nulls, plus its range (numeric) or a few values (text)."""
    dtype = str(series.dtype)
    try:
        n_unique: int | None = series.n_unique()
    except Exception:  # noqa: BLE001, unhashable (lists, structs)
        n_unique = None
    low = high = median = None
    examples: tuple[str, ...] = ()
    if series.dtype.is_numeric() and dtype != "Boolean":
        values = series.drop_nulls()
        if values.len():
            found = [values.min(), values.max(), values.median()]
            if all(isinstance(v, (int, float)) and math.isfinite(v) for v in found):
                low, high, median = (float(v) for v in found)
    elif dtype in _TEXT_DTYPES:
        seen = series.drop_nulls().unique(maintain_order=True).head(MAX_EXAMPLES)
        examples = tuple(str(v)[:EXAMPLE_CHARS] for v in seen.to_list())
    return ColumnProfile(
        dtype, n_unique, series.null_count(), min=low, max=high, median=median, examples=examples
    )


def suggested_kinds(profile: CollectionProfile) -> list[dict[str, Any]]:
    """The advanced visualisations whose schema the collection fits, as the AI context lists them.

    Same bar as the server's ``viz_suggestions_for``: a score at or above the
    recommended one, no unmet role and no weak one, the top three.
    """
    schema = {name: col.dtype for name, col in profile.columns.items()}
    if not schema:
        return []
    from depictio.models.components.advanced_viz.schemas import (
        RECOMMENDED_SCORE,
        suggest_viz_kinds,
    )

    ranked = suggest_viz_kinds(schema, dc_type="table")
    picks = [
        s for s in ranked if s.score >= RECOMMENDED_SCORE and not s.unmet_roles and not s.weak_roles
    ]
    return [
        {
            "viz_kind": str(s.viz_kind),
            "score": round(float(s.score), 2),
            "role_candidates": {
                role: list(cols) for role, cols in s.role_candidates.items() if cols
            },
        }
        for s in picks[:MAX_SUGGESTED_KINDS]
    ]


def docs_url(collection: Any) -> str | None:
    """Where the agent reads how the tool's output is read: the output's reading, else the tool's page."""
    for output in getattr(collection, "outputs", None) or []:
        reading = getattr(output, "reading", None)
        if reading is not None and getattr(reading, "url", None):
            return str(reading.url)
    tool = getattr(collection, "tool", None)
    return str(tool.homepage) if tool is not None and getattr(tool, "homepage", None) else None


def collection_brief(collection: Any, workflow: str, profile: CollectionProfile) -> dict[str, Any]:
    """One collection as the agent reads it."""
    suggestions = suggested_kinds(profile)
    named = {col for s in suggestions for cols in s["role_candidates"].values() for col in cols}
    # The columns the suggestions bind first, so the 40 kept are the ones that matter.
    ordered = sorted(profile.columns, key=lambda name: name not in named)[:MAX_COLUMNS]
    return {
        "tag": collection.tag,
        "workflow_tag": workflow,
        "tool": collection.tool.name if getattr(collection, "tool", None) else None,
        "description": collection.description or "",
        "docs_url": docs_url(collection),
        "n_rows": profile.n_rows or 0,
        "sample_column": profile.sample_column,
        "group_column": profile.group_column,
        "columns": {
            name: {
                "dtype": profile.columns[name].dtype,
                "n_unique": profile.columns[name].n_unique or 0,
                "n_null": profile.columns[name].n_null,
                "min": profile.columns[name].min,
                "max": profile.columns[name].max,
                "median": profile.columns[name].median,
                "examples": list(profile.columns[name].examples),
            }
            for name in ordered
        },
        "suggested_kinds": suggestions,
    }


def tab_brief(
    *,
    tab: str,
    stage: str,
    question: str,
    tools: Sequence[str],
    collections: Sequence[tuple[Any, CollectionProfile]],
    components: Sequence[Mapping[str, Any]],
    workflow: str,
) -> dict[str, Any]:
    """One tab's brief: its question, its collections, the figures the catalog already gives."""
    profiles = {c.tag: p for c, p in collections}
    catalog = []
    for component in components:
        dc = str(component.get("data_collection_tag"))
        form = form_of(component, profiles.get(dc))
        if form is None or component.get("viz_kind") == "record_card":
            continue
        catalog.append(
            {
                "tag": str(component.get("tag")),
                "title": str(component.get("title") or ""),
                "component_type": str(component.get("component_type")),
                "kind": compose_trace._kind(component),
                "form": form,
                "collection": dc,
                **_tile_bindings(component),
            }
        )
    return {
        "tab": tab,
        "stage": stage,
        "question": question,
        "tools": list(tools),
        "collections": [collection_brief(c, workflow, p) for c, p in collections],
        "catalog": catalog,
    }


def _tile_bindings(component: Mapping[str, Any]) -> dict[str, Any]:
    """What a catalog tile draws on, for the agent to place a mark on the right column."""
    out: dict[str, Any] = {}
    kwargs = component.get("dict_kwargs") or {}
    axes = {a: kwargs[a] for a in ("x", "y") if isinstance(kwargs.get(a), str) and kwargs[a]}
    if axes:
        out["axes"] = axes
    config = component.get("config") or {}
    binds = {
        k: v
        for k, v in config.items()
        if k.endswith(("_col", "_column")) and isinstance(v, str) and v
    }
    if binds:
        out["binds"] = binds
    marks = [
        str(m.get("value"))
        for m in component.get(CATALOG_MARKS_KEY) or []
        if isinstance(m, Mapping) and m.get("value")
    ]
    if marks:
        out["marks"] = marks
    return out


def build_request(
    run: Mapping[str, Any], tabs: Sequence[dict[str, Any]], max_per_tab: int = MAX_PER_TAB
) -> dict[str, Any]:
    """The body of ``POST /ai/design-figures``."""
    return {
        "run": {
            "title": str(run.get("title") or ""),
            "pipeline": run.get("pipeline"),
            "version": run.get("version"),
        },
        "max_per_tab": max_per_tab,
        "tabs": list(tabs),
    }


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------


@dataclass
class TabOutcome:
    """What one tab made of the designer's answer."""

    accepted: list[str] = field(default_factory=list)  # tags joined to the tab
    dropped: list[FigureChoice] = field(default_factory=list)  # proposals the local check refused
    rejected: list[tuple[str, str]] = field(default_factory=list)  # (title, reason) by the server
    preferred: list[str] = field(default_factory=list)  # tags, in the server's order
    renamed: dict[str, str] = field(default_factory=dict)  # server tag -> the tag written
    annotated: list[str] = field(default_factory=list)  # existing tiles that took a designer mark
    unmarked: list[tuple[str, str]] = field(default_factory=list)  # (tag, why the mark was refused)


def unsourced_marks(component: Mapping[str, Any]) -> list[str]:
    """The lines and cut-offs a config draws, whatever their source (RULES 17)."""
    config = component.get("config") or {}
    found = []
    if config.get("reference_line") in ("horizontal", "vertical", "diagonal"):
        found.append("reference_line")
    for key in ("score_threshold", "reference_x"):
        if config.get(key) is not None:
            found.append(key)
    if config.get("shaded_bands"):
        found.append("shaded_bands")
    for key in (
        *compose_trace._P_THRESHOLDS,
        *compose_trace._EFFECT_THRESHOLDS,
        "fold_change_threshold",
    ):
        if config.get(key) is not None:
            found.append(key)
    return found


def _annotations(proposal: Mapping[str, Any]) -> tuple[list[dict[str, str]], int]:
    """The proposal's annotations that name a source, and how many named none."""
    kept: list[dict[str, str]] = []
    unsourced = 0
    for item in proposal.get("annotations") or []:
        if not isinstance(item, Mapping):
            continue
        kind, value, source = (str(item.get(k) or "").strip() for k in ("kind", "value", "source"))
        if kind and value and source:
            kept.append({"kind": kind, "value": value, "source": source})
        else:
            unsourced += 1
    return kept, unsourced


def apply_answer(
    tab: str,
    components: list[dict[str, Any]],
    answer: Mapping[str, Any],
    *,
    profiles: Mapping[str, CollectionProfile],
    frame_of_tag: Callable[[str], Any],
    validate: Callable[[dict[str, Any]], str | None],
    new_tag: Callable[[str], str],
    workflow: str,
    max_per_tab: int = MAX_PER_TAB,
) -> TabOutcome:
    """Validate a tab's proposals and join the good ones to ``components``, in place.

    ``validate``: the lite-model check (``None`` when the component is valid).
    ``new_tag``: a unique tag from a base (the composer's tagger).
    Accepted tiles carry ``DESIGNED_KEY`` until ``design_tab`` has placed them.
    """
    outcome = TabOutcome()
    final_tags: dict[str, str] = {}
    for rank, proposal in enumerate(answer.get("proposals") or []):
        if not isinstance(proposal, Mapping):
            continue
        raw = proposal.get("component")
        component = copy.deepcopy(raw) if isinstance(raw, Mapping) else {}
        title = str(component.get("title") or component.get("tag") or f"proposal {rank + 1}")
        form_hint = proposal.get("form")
        by = proposal.get("decided_by") if proposal.get("decided_by") in ("llm", "jev") else "llm"
        confidence = proposal.get("confidence")
        confidence = (
            float(confidence)
            if isinstance(confidence, (int, float))
            and not isinstance(confidence, bool)
            and 0 <= confidence <= 1
            else None
        )

        def drop(reason: str) -> None:
            outcome.dropped.append(
                FigureChoice(
                    new_tag(str(component.get("tag") or title)),
                    title,
                    form_hint if form_hint in FORM_SECTIONS else "detail",
                    component.get("data_collection_tag"),
                    "dropped",
                    reason=f"proposed by {by}, dropped: {reason}",
                    decided_by=by,
                    confidence=confidence,
                )
            )

        problem = _admit(component, proposal, profiles, workflow, max_per_tab, outcome)
        if problem:
            drop(problem)
            continue
        dc = str(component["data_collection_tag"])
        profile = profiles.get(dc)
        raw_tag = str(component.get("tag") or title)
        component["tag"] = new_tag(raw_tag)
        component["index"] = hashlib.sha1(component["tag"].encode()).hexdigest()[:16]
        problem = validate(component)
        if problem is None:
            frame = frame_of_tag(dc)
            if frame is not None:
                problem = compose_trace.data_problem(component, frame)
        annotations, _ = _annotations(proposal)
        if problem is None and not annotations:
            marks = unsourced_marks(component)
            if marks and not annotate(copy.deepcopy(component), "detail", profile):
                problem = (
                    f"draws {', '.join(marks)} with no source for it (RULES 17): "
                    "name where the line or cut-off comes from"
                )
        if problem:
            drop(problem)
            continue
        form = form_hint if form_hint in FORM_SECTIONS else None
        form = form or form_of(component, profile) or "detail"
        component[DESIGNED_KEY] = {
            "form": form,
            "interest": str(proposal.get("interest") or "").strip()[:300],
            "annotations": annotations,
            "decided_by": by,
            "confidence": confidence,
            "rank": rank,
        }
        components.append(component)
        final_tags[raw_tag] = component["tag"]
        outcome.accepted.append(component["tag"])
    outcome.renamed = final_tags
    known = {str(c.get("tag")) for c in components}
    for tag in answer.get("preferred") or []:
        mapped = final_tags.get(str(tag), str(tag))
        if mapped in known and mapped not in outcome.preferred:
            outcome.preferred.append(mapped)
    for item in answer.get("rejected") or []:
        if isinstance(item, Mapping):
            outcome.rejected.append((str(item.get("title") or ""), str(item.get("reason") or "")))
    by_tag = {str(c.get("tag")): c for c in components}
    for entry in answer.get("annotated") or []:
        if not isinstance(entry, Mapping):
            continue
        tag = final_tags.get(str(entry.get("tag")), str(entry.get("tag")))
        component = by_tag.get(tag)
        if component is None:
            outcome.unmarked.append((tag, "not a tile of this tab"))
            continue
        problem = _apply_mark(component, entry, profiles, frame_of_tag)
        if problem:
            outcome.unmarked.append((tag, problem))
        else:
            outcome.annotated.append(tag)
    return outcome


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _within(value: float, column: str, profile: CollectionProfile | None) -> str | None:
    """Why ``value`` cannot sit on ``column``'s axis, or ``None``."""
    col = profile.columns.get(column) if profile is not None else None
    if col is None or col.min is None or col.max is None:
        return None
    span = (col.max - col.min) or abs(col.max) or 1.0
    if col.min - MARK_SLACK * span <= value <= col.max + MARK_SLACK * span:
        return None
    return f"{value:g} is outside {column} ({col.min:g} to {col.max:g})"


def mark_source(text: str, fallback_url: str | None = None) -> dict[str, Any]:
    """A designer's source string as a catalog mark source: data, a tool's default, or literature."""
    link = _LINK.search(text)
    url = link.group(1).rstrip(").,;") if link else ""
    if url.startswith("10."):
        url = f"https://doi.org/{url}"
    low = text.strip().lower()
    if low == "data" or low.startswith(("data:", "data ", "data-")):
        return {"type": "data", "cite": text.strip(), **({"url": url} if url else {})}
    kind = "tool_default" if "default" in low else "literature"
    found = url or fallback_url
    cite = text.strip()
    if url and cite.rstrip(").,;") == url:
        # A bare link names its site, so the description does not print it twice.
        cite = re.sub(r"^https?://(www\.)?", "", url).split("/")[0]
    return {"type": kind, "cite": cite, **({"url": found} if found else {})}


def _apply_mark(
    component: dict[str, Any],
    entry: Mapping[str, Any],
    profiles: Mapping[str, CollectionProfile],
    frame_of_tag: Callable[[str], Any],
) -> str | None:
    """Put a designer's mark on a tile the catalog placed, after the same data checks as a proposal."""
    annotations = [a for a in entry.get("annotations") or [] if isinstance(a, Mapping)]
    first = next((a for a in annotations if a.get("source") and a.get("value")), None)
    if first is None:
        return "no sourced annotation (RULES 17)"
    dc = str(component.get("data_collection_tag"))
    profile = profiles.get(dc)
    updates = entry.get("set") if isinstance(entry.get("set"), Mapping) else {}
    axis, at, to = entry.get("axis"), _number(entry.get("at")), _number(entry.get("to"))
    if component.get("component_type") == "advanced_viz":
        if not updates:
            return "an advanced visualisation is marked through its config"
        for key, value in updates.items():
            if key in compose_trace._P_THRESHOLDS and not (
                _number(value) is not None and 0 < float(value) < 1
            ):
                return f"{key} = {value} is not a probability between 0 and 1"
        trial = copy.deepcopy(component)
        trial["config"] = {
            "viz_kind": component.get("viz_kind"),
            **(trial.get("config") or {}),
            **updates,
        }
        frame = frame_of_tag(dc)
        problem = compose_trace.data_problem(trial, frame) if frame is not None else None
        if problem:
            return problem
        config = trial["config"]
    elif component.get("component_type") == "figure":
        column = (component.get("dict_kwargs") or {}).get(axis) if axis in ("x", "y") else None
        if not isinstance(column, str) or at is None:
            return "a figure is marked on a bound axis ('x' or 'y') at a number"
        for value in (at, to):
            if value is not None and (problem := _within(value, column, profile)):
                return problem
    else:
        return f"a {component.get('component_type')} carries no mark"
    kind = str(first.get("kind") or "line")
    mark: dict[str, Any] = {
        "kind": kind if kind in ("line", "band", "threshold", "diagonal") else "line",
        "value": "; ".join(str(a.get("value")) for a in annotations if a.get("value")),
        "source": mark_source(str(first["source"]), entry.get("docs_url")),
        "set": dict(updates),
    }
    if component.get("component_type") == "figure":
        mark.update(axis=axis, at=at, to=to)
    try:
        mark = CatalogMark.model_validate(mark).model_dump(exclude_none=True)
    except ValueError as exc:
        return " ".join(str(exc).split())[:300]
    if component.get("component_type") == "advanced_viz":
        component["config"] = config
    component.setdefault(CATALOG_MARKS_KEY, []).append(mark)
    return None


def _admit(
    component: dict[str, Any],
    proposal: Mapping[str, Any],
    profiles: Mapping[str, CollectionProfile],
    workflow: str,
    max_per_tab: int,
    outcome: TabOutcome,
) -> str | None:
    """Shape a proposal's component for the dashboard, or say why it cannot be one."""
    if not component:
        return "no component"
    if component.get("component_type") not in ("advanced_viz", "figure"):
        return f"a {component.get('component_type')} tile is not a figure"
    if str(component.get("data_collection_tag")) not in profiles:
        return (
            f"names {component.get('data_collection_tag')}, which is not a collection of this tab"
        )
    if len(outcome.accepted) >= max_per_tab:
        return f"the tab takes at most {max_per_tab} proposals"
    for key in ("section", "use", "ai_source", DESIGNED_KEY):
        component.pop(key, None)
    component["workflow_tag"] = workflow
    config = component.get("config")
    if component["component_type"] == "advanced_viz":
        if not isinstance(config, dict) or not component.get("viz_kind"):
            return "an advanced visualisation without a viz_kind and a config"
        config.setdefault("viz_kind", component["viz_kind"])
    component.setdefault("title", str(proposal.get("title") or component.get("tag") or "Figure"))
    return None
