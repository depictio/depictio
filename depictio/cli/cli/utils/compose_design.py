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
  or undrawable out (RULES 17). The answer may also revise catalog tiles (a
  colour, a title, display options, sourced marks) and hand back proposals Jev
  set aside; both go through the same trial: lite model, then the run's rows.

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
from depictio.models.dashboard_rules import figure_text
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
#: A colour splits the reading only with a few groups: not one, not a legend as long as the data.
COLOUR_MIN, COLOUR_MAX = 2, 20
TITLE_MAX = 90
REASON_MAX = 200
#: Config fields that draw a cut-off, a reference line or a band: a mark (as the server reads them).
_MARK_KEY = re.compile(
    r"threshold|cutoff|cut_off|reference_(line|value|x|position|highlight)|shaded_bands"
)
_COLOUR_ROLE = re.compile(r"colou?r|group")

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
    cards = [
        {
            "tag": str(component.get("tag")),
            "title": str(component.get("title") or ""),
            "column": str(component.get("column_name") or ""),
            "aggregation": str(component.get("aggregation") or ""),
            "collection": str(component.get("data_collection_tag") or ""),
        }
        for component in components
        if component.get("component_type") == "card"
    ]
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
        "cards": cards,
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
    if colour := _tile_colour(component):
        out["color"] = colour
    return out


def _is_colour_role(name: str) -> bool:
    return name.endswith("_col") and (name == "category_col" or bool(_COLOUR_ROLE.search(name)))


def _tile_colour(component: Mapping[str, Any]) -> str | None:
    """The column a tile is coloured by: a figure's ``color``, an advanced viz's colour role."""
    if component.get("component_type") == "figure":
        colour = (component.get("dict_kwargs") or {}).get("color")
        return colour if isinstance(colour, str) and colour else None
    config = component.get("config") or {}
    for key in ("color_col", *config):
        value = config.get(key)
        if (key == "color_col" or _is_colour_role(key)) and isinstance(value, str) and value:
            return value
    return None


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
    annotated: list[str] = field(default_factory=list)  # existing tiles a revision changed
    unmarked: list[tuple[str, str]] = field(
        default_factory=list
    )  # (tag, why the revision was refused)
    #: ``{tag, changes, reason}`` per revised tile; ``changes`` is ``{field: {before, after}}``.
    revised: list[dict[str, Any]] = field(default_factory=list)
    #: Valid figures Jev set aside as adding nothing, with their definition (the dashboard lists them).
    set_aside: list[dict[str, Any]] = field(default_factory=list)
    #: Each revised tile as it was before the revision, tag ``<live tag>--before``, so the
    #: viewer can draw before and after side by side. Only successful revisions leave one.
    before_revision: list[dict[str, Any]] = field(default_factory=list)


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
        if not isinstance(item, Mapping):
            continue
        outcome.rejected.append((str(item.get("title") or ""), str(item.get("reason") or "")))
        if item.get("by") == "jev" and isinstance(item.get("component"), Mapping):
            _set_aside(
                item, outcome, final_tags, profiles, frame_of_tag, validate, new_tag, workflow
            )
    by_tag = {str(c.get("tag")): c for c in components}
    # "annotated" is the former key of "revised".
    for entry in answer.get("revised") or answer.get("annotated") or []:
        if not isinstance(entry, Mapping):
            continue
        tag = final_tags.get(str(entry.get("tag")), str(entry.get("tag")))
        component = by_tag.get(tag)
        if component is None:
            outcome.unmarked.append((tag, "not a tile of this tab"))
            continue
        original = copy.deepcopy(component)
        problem, changes = _apply_revision(component, entry, profiles, frame_of_tag, validate)
        if problem:
            outcome.unmarked.append((tag, problem))
        else:
            outcome.annotated.append(tag)
            # A tile revised twice keeps its first state: that is what the user saw before.
            before_tag = f"{tag}{compose_trace.BEFORE_SUFFIX}"
            if not any(b.get("tag") == before_tag for b in outcome.before_revision):
                original["tag"] = before_tag
                original["index"] = hashlib.sha1(before_tag.encode()).hexdigest()[:16]
                outcome.before_revision.append(original)
            reason = " ".join(str(entry.get("reason") or "").split())[:REASON_MAX]
            outcome.revised.append({"tag": tag, "changes": changes, "reason": reason})
    _apply_card_titles(components, answer.get("card_titles"), outcome)
    return outcome


def _apply_card_titles(components: list[dict[str, Any]], titles: Any, outcome: TabOutcome) -> None:
    """Write the card titles the designer gave, each checked again here, and record them.

    The server checked them; the composer does not trust a reply it did not write. A title
    is kept only if it is 1 to ``CARD_TITLE_MAX`` characters with no digit (but in a
    name) and no dash, and no other card of the tab carries it. Each kept one is a
    ``revised`` row (``changes.title``), so it reaches the run trace like any revision.
    """
    if not isinstance(titles, Mapping):
        return
    cards = {str(c.get("tag")): c for c in components if c.get("component_type") == "card"}
    for tag, raw in titles.items():
        card = cards.get(str(tag))
        if card is None:
            outcome.unmarked.append((str(tag), "not a card of this tab"))
            continue
        problem = figure_text.card_title_problem(raw)
        title = " ".join(str(raw).split()) if problem is None else ""
        if problem is None and any(
            str(other.get("title") or "").casefold() == title.casefold()
            for other_tag, other in cards.items()
            if other_tag != str(tag)
        ):
            problem = f"another card of the tab is already titled '{title}'"
        if problem:
            outcome.unmarked.append((str(tag), problem))
            continue
        before = card.get("title")
        if title == before:
            continue
        card["title"] = title
        outcome.revised.append(
            {
                "tag": str(tag),
                "changes": {"title": {"before": before, "after": title}},
                "reason": "the designer wrote the card's title",
            }
        )


def _set_aside(
    item: Mapping[str, Any],
    outcome: TabOutcome,
    final_tags: dict[str, str],
    profiles: Mapping[str, CollectionProfile],
    frame_of_tag: Callable[[str], Any],
    validate: Callable[[dict[str, Any]], str | None],
    new_tag: Callable[[str], str],
    workflow: str,
) -> None:
    """Keep a proposal Jev set aside as a valid definition, and record it as dropped.

    The choice is recorded whether or not the definition still checks out here;
    only a valid one reaches ``outcome.set_aside`` for the dashboard to list.
    """
    component = copy.deepcopy(dict(item["component"]))
    raw_tag = str(component.get("tag") or item.get("tag") or item.get("title") or "figure")
    title = str(component.get("title") or item.get("title") or raw_tag)
    confidence = item.get("confidence")
    confidence = (
        float(confidence)
        if isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
        else 0.0
    )
    tag = new_tag(raw_tag)
    final_tags[str(item.get("tag") or raw_tag)] = tag
    dc = component.get("data_collection_tag")
    problem = _admit(component, {"title": title}, profiles, workflow, MAX_PER_TAB, TabOutcome())
    if problem is None:
        component["tag"] = tag
        component["index"] = hashlib.sha1(tag.encode()).hexdigest()[:16]
        problem = validate(component)
    if problem is None:
        frame = frame_of_tag(str(dc))
        if frame is not None:
            problem = compose_trace.data_problem(component, frame)
    if problem is None and (marks := unsourced_marks(component)):
        problem = f"draws {', '.join(marks)} and its sources were not carried over (RULES 17)"
    if problem is None:
        outcome.set_aside.append(component)
    form = form_of(component, profiles.get(str(dc))) if problem is None else None
    outcome.dropped.append(
        FigureChoice(
            tag,
            title,
            form or "detail",
            str(dc) if dc else None,
            "dropped",
            reason=(
                f"set aside by Jev ({confidence:.2f}): it adds nothing the tab does not "
                "already answer" + (f" (not kept as a definition: {problem})" if problem else "")
            ),
            decided_by="jev",
            confidence=confidence,
        )
    )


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


def _colour_problem(column: Any, profile: CollectionProfile | None) -> str | None:
    """Why ``column`` cannot colour a tile of this collection, or ``None``."""
    col = profile.columns.get(column) if profile is not None and isinstance(column, str) else None
    if col is None:
        return f"colour {column} is not a column of the collection"
    n_unique = col.n_unique or 0
    if not COLOUR_MIN <= n_unique <= COLOUR_MAX:
        return f"colour {column} has {n_unique} distinct values; a colour needs {COLOUR_MIN} to {COLOUR_MAX}"
    if profile is not None and profile.n_rows and n_unique >= profile.n_rows:
        return f"colour {column} holds one value per row, so it groups nothing"
    return None


def _clean(component: Mapping[str, Any]) -> dict[str, Any]:
    """A component without the composer's private keys, as the lite models read it."""
    return {k: v for k, v in component.items() if not str(k).startswith("_")}


def _apply_revision(
    component: dict[str, Any],
    entry: Mapping[str, Any],
    profiles: Mapping[str, CollectionProfile],
    frame_of_tag: Callable[[str], Any],
    validate: Callable[[dict[str, Any]], str | None] | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """Revise a tile the catalog placed: colour, title, display options, sourced marks.

    The revision is tried on a deep copy (lite model, then the run's rows) and
    written to ``component`` only when the copy holds. Returns ``(problem,
    changes)``: ``changes`` maps each changed field to ``{before, after}``
    (``marks`` to the mark texts); ``problem`` is set, and the tile untouched,
    when the revision cannot hold.
    """
    dc = str(component.get("data_collection_tag"))
    profile = profiles.get(dc)
    ctype = component.get("component_type")
    if ctype not in ("figure", "advanced_viz"):
        return f"a {ctype} carries no revision", {}
    trial = copy.deepcopy(component)
    changes: dict[str, Any] = {}

    title = entry.get("title")
    if title is not None:
        text = " ".join(title.split()) if isinstance(title, str) else ""
        if not text or len(text) > TITLE_MAX:
            return f"a title is 1 to {TITLE_MAX} characters", {}
        if problem := figure_text.text_problem(text, "title"):
            return problem, {}
        if text != component.get("title"):
            changes["title"] = {"before": component.get("title"), "after": text}
            trial["title"] = text

    annotations = [a for a in entry.get("annotations") or [] if isinstance(a, Mapping)]
    first = next((a for a in annotations if a.get("source") and a.get("value")), None)
    updates = dict(entry["set"]) if isinstance(entry.get("set"), Mapping) else {}
    axis, at, to = entry.get("axis"), _number(entry.get("at")), _number(entry.get("to"))
    mark_set: dict[str, Any] = {}

    if ctype == "advanced_viz":
        config = {"viz_kind": component.get("viz_kind"), **(component.get("config") or {})}
        for key, value in updates.items():
            if key in compose_trace._P_THRESHOLDS and not (
                _number(value) is not None and 0 < float(value) < 1
            ):
                return f"{key} = {value} is not a probability between 0 and 1", {}
            if _is_colour_role(key) and (problem := _colour_problem(value, profile)):
                return problem, {}
            if _MARK_KEY.search(key):
                mark_set[key] = value
        if mark_set and first is None:
            updates = {k: v for k, v in updates.items() if k not in mark_set}
            mark_set = {}
            if not (updates or changes):
                return "no sourced annotation (RULES 17)", {}
        for key, value in updates.items():
            if config.get(key) != value:
                changes[key] = {"before": config.get(key), "after": value}
        trial["config"] = {**config, **updates}
    else:
        if updates:
            return "a figure takes a colour, a title and a line, not a config", {}
        kwargs = component.get("dict_kwargs") or {}
        colour = entry.get("color")
        if colour is not None:
            if problem := _colour_problem(colour, profile):
                return problem, {}
            if colour != kwargs.get("color"):
                changes["color"] = {"before": kwargs.get("color"), "after": colour}
                trial["dict_kwargs"] = {**kwargs, "color": colour}
        if axis is not None or at is not None or to is not None:
            column = kwargs.get(axis) if axis in ("x", "y") else None
            if not isinstance(column, str) or at is None:
                return "a figure is marked on a bound axis ('x' or 'y') at a number", {}
            for value in (at, to):
                if value is not None and (problem := _within(value, column, profile)):
                    return problem, {}
            if first is None:
                if not changes:
                    return "no sourced annotation (RULES 17)", {}
                axis = at = to = None

    mark: dict[str, Any] | None = None
    if first is not None and (mark_set or (ctype == "figure" and axis is not None)):
        kind = str(first.get("kind") or "line")
        mark = {
            "kind": kind if kind in ("line", "band", "threshold", "diagonal") else "line",
            "value": "; ".join(str(a.get("value")) for a in annotations if a.get("value")),
            "source": mark_source(str(first["source"]), entry.get("docs_url")),
            "set": mark_set,
        }
        if ctype == "figure":
            mark.update(axis=axis, at=at, to=to)
        try:
            mark = CatalogMark.model_validate(mark).model_dump(exclude_none=True)
        except ValueError as exc:
            return " ".join(str(exc).split())[:300], {}
        before = [str(m.get("value")) for m in component.get(CATALOG_MARKS_KEY) or []]
        changes["marks"] = {"before": before, "after": [*before, str(mark["value"])]}
    if not changes:
        return "it changes nothing the tile does not already have", {}

    if validate is not None:
        problem = validate(_clean(trial))
        if problem and validate(_clean(component)) is None:
            return problem, {}
    frame = frame_of_tag(dc)
    if frame is not None and (problem := compose_trace.data_problem(trial, frame)):
        return problem, {}

    if "title" in changes:
        component["title"] = trial["title"]
    if ctype == "advanced_viz":
        component["config"] = trial["config"]
    elif "color" in changes:
        component["dict_kwargs"] = trial["dict_kwargs"]
    if mark is not None:
        component.setdefault(CATALOG_MARKS_KEY, []).append(mark)
    return None, changes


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
    for what in ("title", "description"):
        text = component.get(what)
        if isinstance(text, str) and (problem := figure_text.text_problem(text, what)):
            return problem
    return None
