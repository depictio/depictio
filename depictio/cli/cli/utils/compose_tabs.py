"""The composer's side of the tab plan: brief the planner, read its answer.

``write_template`` lays a composed dashboard's tabs out in *units*, one per tab:
``(stage, subject, members, planned)``. Without a planner the units are the stage
layout (one tab per catalog stage, crowded ones split by subject). With one, the
run's collections and that stage layout go to ``POST /ai/plan-tabs``
(:mod:`depictio.models.dashboard_rules.tab_plan`), and a plan the server
validated replaces the units: each planned tab keeps the stage most of its
figures come from, for the forms, styles and fallbacks the rules key on.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from depictio.models.components.advanced_viz.catalog import STAGE_LABELS
from depictio.models.dashboard_rules.figure_design import SUBJECT_TABS, form_of
from depictio.models.dashboard_rules.skeleton import STAGE_QUESTIONS
from depictio.models.dashboard_rules.tab_plan import (
    PlanCollection,
    PlannedTab,
    PlanRun,
    StageTab,
    TabPlanRequest,
    TabPlanResponse,
)
from depictio.models.models.run_trace import StepRecord

if TYPE_CHECKING:
    from depictio.cli.cli.utils.compose import Collection, Tile

#: ``(stage, subject, members, planned)``: one tab of the layout.
Unit = tuple[str, str | None, list["Collection"], PlannedTab | None]

MAX_COLUMNS = 15
MAX_FIGURES = 12


@dataclass
class PlanOutcome:
    """The units to lay out, and how they were decided."""

    units: list[Unit]
    #: The ``tabs`` decision: who decided, with what confidence and why.
    by: str = "rule"
    confidence: float | None = None
    reason: str = ""
    step: StepRecord | None = None
    groups: dict[str, str] = field(default_factory=dict)  # tab title -> planned group


def _figures(tiles: Sequence[Tile]) -> list[str]:
    out = []
    for tile in tiles:
        component = tile.component
        if component.get("component_type") not in ("figure", "advanced_viz"):
            continue
        if component.get("viz_kind") == "record_card":
            continue
        form = form_of(component) or "figure"
        out.append(f"{component.get('title') or component.get('tag')} ({form})")
    return out[:MAX_FIGURES]


def plan_request(
    units: Sequence[Unit],
    tiles: Mapping[str, Sequence[Tile]],
    *,
    run: Mapping[str, Any],
    n_samples: int | None,
    group_columns: Sequence[str],
    row_count: Callable[[Collection], int | None],
) -> TabPlanRequest:
    """The planner's brief: every collection a tab would hold, and the stage layout."""
    collections: list[PlanCollection] = []
    seen: set[str] = set()
    stage_layout: list[StageTab] = []
    for stage, subject, members, _ in units:
        if not members:
            continue
        if subject is None:
            title, question = STAGE_LABELS.get(stage, stage), STAGE_QUESTIONS.get(stage, "")
        else:
            title, question, _ = SUBJECT_TABS[subject]
        stage_layout.append(
            StageTab(
                title=title,
                question=question,
                collections=[c.tag for c in members],
            )
        )
        for collection in members:
            if collection.tag in seen:
                continue
            seen.add(collection.tag)
            outputs = collection.outputs
            collections.append(
                PlanCollection(
                    tag=collection.tag,
                    tool=collection.tool.name if collection.tool else "",
                    stage=collection.stage,
                    name="; ".join(o.name for o in outputs if getattr(o, "name", None)),
                    description=(collection.description or "")[:400],
                    columns=list(collection.columns)[:MAX_COLUMNS],
                    n_rows=row_count(collection),
                    figures=_figures(tiles.get(collection.tag, ())),
                )
            )
    return TabPlanRequest(
        run=PlanRun(
            title=str(run.get("title") or ""),
            pipeline=run.get("pipeline"),
            version=run.get("version"),
            n_samples=n_samples,
            group_columns=list(group_columns),
        ),
        collections=collections,
        stage_layout=stage_layout,
    )


def _main_stage(members: Sequence[Collection], tiles: Mapping[str, Sequence[Tile]]) -> str:
    """The stage most of the tab's figures come from (ties: the first collection's)."""
    weights: Counter[str] = Counter()
    for collection in members:
        weights[collection.stage] += max(1, len(_figures(tiles.get(collection.tag, ()))))
    return weights.most_common(1)[0][0] if weights else "other"


def plan_units(
    reply: Mapping[str, Any] | None,
    units: list[Unit],
    tiles: Mapping[str, Sequence[Tile]],
    by_tag: Mapping[str, Collection],
    *,
    error: str = "",
) -> PlanOutcome:
    """The planner's answer as units, or the stage layout with the reason it stays."""
    if error or not isinstance(reply, Mapping):
        why = error or "no answer"
        step = StepRecord(
            step="tab_plan",
            status="warn",
            summary="the tab planner did not answer; one tab per pipeline stage",
        )
        step.check("the planner answered", False, detail=why)
        return PlanOutcome(units, reason=f"the planner did not answer ({why})", step=step)

    response = TabPlanResponse.model_validate(dict(reply))
    step: StepRecord | None = None
    if isinstance(response.trace_step, Mapping):
        try:
            step = StepRecord.model_validate(dict(response.trace_step))
        except Exception:  # noqa: BLE001, the trace is a record, never a blocker
            step = None
    if response.plan is None:
        reason = response.reason or "; ".join(response.errors[:3]) or "no plan"
        return PlanOutcome(
            units,
            by=response.decided_by,
            confidence=response.confidence,
            reason=f"stage layout kept: {reason}",
            step=step,
        )

    # Every collection the stage layout holds must land in a planned tab; the
    # server checked it, this guards a stale or partial answer.
    planned_tags = {tag for tab in response.plan.tabs for tag in tab.collections}
    expected = {c.tag for _, _, members, _ in units for c in members}
    if expected - planned_tags:
        missing = ", ".join(sorted(expected - planned_tags))
        return PlanOutcome(
            units,
            reason=f"stage layout kept: the plan leaves out {missing}",
            step=step,
        )

    planned_units: list[Unit] = []
    groups: dict[str, str] = {}
    for tab in response.plan.tabs:
        members = [by_tag[tag] for tag in tab.collections if tag in by_tag]
        if not members:
            continue
        planned_units.append((_main_stage(members, tiles), None, members, tab))
        groups[tab.title] = tab.group
    # Stages holding only included files of unknown tools keep a tab of their own.
    for stage, subject, members, planned in units:
        if not members and subject is None:
            planned_units.append((stage, subject, members, planned))
    moved = ", ".join(f"{tag} to {title}" for tag, title in response.placed_by_jev.items())
    reason = response.reason or "tabs named by the question each answers"
    if moved:
        reason += f"; Jev placed {moved}"
    return PlanOutcome(
        planned_units,
        by=response.decided_by,
        confidence=response.confidence,
        reason=reason,
        step=step,
        groups=groups,
    )
