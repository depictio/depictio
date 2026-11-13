"""Plan the tabs of a composed dashboard by question: the LLM proposes, rules check, Jev arbitrates.

Without a template the composer laid out one tab per catalog stage. A hand-made
dashboard names each tab by the question it answers instead (RULES.md 2 and 4).
This step asks, once per run:

1. the LLM, given every collection (tool, description, columns, figures) and
   nothing of any layout (no stage tabs, no template: the plan is drawn blind), for the tabs: title, question, icon, group,
   the collections each holds, and the collections that read equally well in
   two tabs;
2. the rules (:func:`check_plan`), with one repair turn that sends the errors
   back; a plan that stays invalid is refused and the stage layout stands;
3. Jev, for every ambiguous collection, on which of its tabs it belongs to;
4. Jev, on the plan against the stage layout: only a confident "stage layout"
   keeps the stage layout.

Nothing is saved. Synchronous (call it from a thread); every agent call is
recorded for the run trace's ``tab_plan`` step.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.ai_endpoints import agent_trace, author, decide, llm_client
from depictio.models.dashboard_rules.skeleton import DATA_QC
from depictio.models.dashboard_rules.tab_plan import (
    MAX_GROUP_WORDS,
    MAX_QUESTION_WORDS,
    MAX_TITLE_WORDS,
    MIN_TAB_FIGURES,
    STAGE_WORDS,
    TAB_ICONS,
    PlanCollection,
    PlanLimits,
    TabPlan,
    TabPlanRequest,
    TabPlanResponse,
    apply_placements,
    check_plan,
    is_large_run,
    plan_limits,
    plan_summary,
)
from depictio.models.models.decisions import Decision
from depictio.models.models.run_trace import StepRecord

logger = logging.getLogger(__name__)

Complete = author.Complete

#: Columns listed per collection in the prompt.
MAX_PROMPT_COLUMNS = 15

_QUESTION_PLAN, _STAGE_LAYOUT = "question plan", "stage layout"

#: Collections that draw figures per tab, as the prompt asks for them.
TARGET_COLLECTIONS_PER_TAB = "3 to 6"
#: Tabs a large run usually has, as the prompt says.
LARGE_RUN_USUAL_TABS = "8 to 14"


def system_prompt(limits: PlanLimits, large: bool = False) -> str:
    """The planner's system prompt, with the limits the run is held to."""
    scale = (
        f"This is a large run: it usually takes {LARGE_RUN_USUAL_TABS} tabs, and you may use them. Do not merge distinct questions to stay near a smaller number."
        if large
        else "Do not merge distinct questions just to have fewer tabs."
    )
    groups = (
        "one analysis group"
        if limits.max_analysis_groups == 1
        else f"one to {limits.max_analysis_groups} analysis groups"
    )
    return f"""\
You plan the tabs of a scientific dashboard for one analysis run. A biologist reads the tabs from left to right and asks one question per tab.

Plan one tab per question a biologist asks of this run, from broad to narrow: is the data good, then what the samples are, then the findings, then the details of single entities. Name each tab after the subject of its question, the thing the reader inspects (a measurement, a class of entities, a comparison), in plain words and at most {MAX_TITLE_WORDS} words; never after a tool, a file or a pipeline stage ({", ".join(sorted(STAGE_WORDS))}).

Decide the grouping from what each collection measures, not from the tool that wrote it. Collections that answer the same question share a tab, whatever tool or step wrote them. One tool often writes outputs that answer different questions (data quality, a catalog of entities, positions along the genome, effects on genes or proteins, agreement between methods): give each question its own tab. A tab needs at least {MIN_TAB_FIGURES} figures to be worth opening; merge a smaller one into the tab its question is closest to. Use "Other results" only as a last resort.

Size: one tab per distinct question, roughly one tab per {TARGET_COLLECTIONS_PER_TAB} collections that draw figures, and never a tab of a single figure. {scale}

Layout rules:
- Every collection is placed in exactly one tab, by its tag.
- Every tab draws at least {MIN_TAB_FIGURES} figures (count the figures listed under its collections).
- QC collections go in the group "{DATA_QC}", and its tabs come first.
- After that, {groups} (at most {limits.max_analysis_groups}) named in at most {MAX_GROUP_WORDS} words for what their tabs analyse. A group has at most {limits.max_tabs_per_group} tabs, and the whole plan at most {limits.max_tabs}. Keep the tabs of a group together.
- The question of a tab is at most {MAX_QUESTION_WORDS} words and ends with '?'.
- The icon is one of the list you are given, nothing else.
- "why" is one sentence: what the reader decides on this tab.
- Plain English, no em dashes, no en dashes.

If a collection reads equally well in two of your tabs, keep it in the better one and list it in "ambiguous" with the titles of both tabs as options (the tab it is in included). Do not list a collection that clearly belongs in one tab.

Reply with JSON only, in this shape:
{{{{"tabs": [{{{{"title": "...", "question": "...?", "icon": "mdi:...", "group": "...", "collections": ["<tag>"], "why": "..."}}}}], "ambiguous": [{{{{"collection": "<tag>", "options": ["<tab title>", "<tab title>"]}}}}]}}}}"""


#: The prompt for a small run, the default limits.
SYSTEM_PROMPT = system_prompt(plan_limits([]))


@dataclass
class _Run:
    cost_usd: float = 0.0
    decisions: list[Decision] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------


def _collection_lines(c: PlanCollection) -> str:
    columns = ", ".join(c.columns[:MAX_PROMPT_COLUMNS])
    if len(c.columns) > MAX_PROMPT_COLUMNS:
        columns += f", ... ({len(c.columns)} in all)"
    figures = "; ".join(c.figures) or "none"
    head = f"- {c.tag} (tool {c.tool or 'unknown'}"
    if c.n_rows is not None:
        head += f", {c.n_rows} rows"
    head += ")"
    parts = [head]
    label = ": ".join(p for p in (c.name, c.description) if p)
    if label:
        parts.append(f"  what: {label}")
    parts.append(f"  columns: {columns or 'none listed'}")
    parts.append(f"  figures: {figures}")
    return "\n".join(parts)


def _user_message(request: TabPlanRequest) -> str:
    run = request.run
    bits = [
        f"pipeline {run.pipeline or 'unknown'}",
        f"version {run.version or 'unknown'}",
        f"title {run.title or 'untitled'}",
    ]
    if run.n_samples is not None:
        bits.append(f"{run.n_samples} samples")
    if run.group_columns:
        bits.append("group columns " + ", ".join(run.group_columns))
    lines = [
        "Run: " + "; ".join(bits),
        "",
        f"Collections ({len(request.collections)}):",
        *(_collection_lines(c) for c in request.collections),
        "",
        "Icons you may use: " + ", ".join(TAB_ICONS),
    ]
    return "\n".join(lines)


def _messages(request: TabPlanRequest) -> list[dict[str, Any]]:
    return [
        {
            "role": "system",
            "content": system_prompt(
                plan_limits(request.collections), is_large_run(request.collections)
            ),
        },
        {"role": "user", "content": _user_message(request)},
    ]


def _repair_messages(
    messages: list[dict[str, Any]], answer: dict[str, Any], errors: list[str]
) -> list[dict[str, Any]]:
    return [
        *messages,
        {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)[:12000]},
        {
            "role": "user",
            "content": (
                "The plan breaks these rules:\n"
                + "\n".join(f"- {e}" for e in errors)
                + "\nFix these and answer the whole plan again, in the same JSON shape."
            ),
        },
    ]


# ---------------------------------------------------------------------------
# Reading and checking an answer
# ---------------------------------------------------------------------------


def _parse(answer: dict[str, Any]) -> tuple[TabPlan | None, list[str]]:
    """The plan an answer holds, or the reasons it cannot be read."""
    try:
        return TabPlan.model_validate(answer), []
    except ValidationError as e:
        return None, [
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()[:8]
        ]


def _judge(answer: dict[str, Any], request: TabPlanRequest) -> tuple[TabPlan | None, list[str]]:
    if not answer:
        return None, ["the answer holds no JSON object"]
    plan, errors = _parse(answer)
    if plan is None:
        return None, errors
    return plan, check_plan(plan, request)


def _settle_call(call: Any, errors: list[str]) -> None:
    """Say on the LLM call that the rules refused its plan."""
    if call is None or not errors:
        return
    call.outcome = "rejected"
    call.reason = "; ".join(errors)[:1000]


# ---------------------------------------------------------------------------
# Jev: ambiguous collections, then the plan against the stage layout
# ---------------------------------------------------------------------------


def _traced_choice(
    state: str,
    criteria: str,
    options: list[str],
    descriptions: list[str],
    role: str,
    components: list[str],
) -> decide.Decision | None:
    before = agent_trace.last()
    decision = decide.decide_choice(
        state, criteria, options, keep_unsure=True, descriptions=descriptions
    )
    jev = agent_trace.last()
    if jev is not None and jev is not before and jev.agent == "jev":
        jev.role = role
        jev.components = components
    return decision


def _confident(decision: Any, options: list[str]) -> bool:
    return (
        decision is not None
        and str(decision.value) in options
        and decision.confidence >= settings.ai.jev_min_confidence
    )


def _jev_decision(
    subject: str,
    question: str,
    options: list[str],
    decision: Any,
    sure: bool,
    reason: str,
    fallback_answer: str,
    model: str,
) -> Decision:
    if sure:
        return Decision(
            step="tabs",
            subject=subject,
            question=question,
            answer=str(decision.value),
            by="jev",
            options=options,
            model=str(settings.ai.jev_model),
            confidence=decision.confidence,
            probabilities=decision.probabilities,
            reason=reason,
        )
    return Decision(
        step="tabs",
        subject=subject,
        question=question,
        answer=fallback_answer,
        by="llm",
        model=model,
        reason=(
            "the decision model was off or unsure"
            + (
                f" ({decision.confidence:.2f}, below the "
                f"{settings.ai.jev_min_confidence:.2f} floor)"
                if decision is not None
                else ""
            )
            + "; the LLM's answer stands"
        ),
    )


def _tab_of(plan: TabPlan, tag: str) -> str | None:
    return next((t.title for t in plan.tabs if tag in t.collections), None)


def _place_ambiguous(
    plan: TabPlan, request: TabPlanRequest, run: _Run, model: str
) -> tuple[TabPlan, dict[str, str]]:
    """Let Jev settle each ambiguous collection; a move that breaks a rule is dropped."""
    if not plan.ambiguous or not decide.jev_enabled():
        return plan, {}
    by_title = {t.title: t for t in plan.tabs}
    summary = plan_summary(plan.tabs)
    known = {c.tag: c for c in request.collections}
    placed: dict[str, str] = {}
    current = plan
    for amb in plan.ambiguous:
        options = [o for o in amb.options if o in by_title]
        collection = known.get(amb.collection)
        if collection is None or len(options) < 2:
            continue
        criteria = f"Which tab should the collection '{amb.collection}' go in?"
        state = f"Collection {_collection_lines(collection)}\nTabs of the plan:\n{summary}"
        decision = _traced_choice(
            state,
            criteria,
            options,
            [by_title[o].question for o in options],
            f"placement of {amb.collection}",
            [amb.collection],
        )
        sure = _confident(decision, options)
        before = _tab_of(current, amb.collection)
        moved = False
        if sure:
            trial = apply_placements(current, {amb.collection: str(decision.value)})
            if _tab_of(trial, amb.collection) != before and not check_plan(trial, request):
                current, moved = trial, True
                placed[amb.collection] = str(decision.value)
        answer = str(decision.value) if sure else (before or options[0])
        reason = (
            f"Jev: placed in '{answer}' ({decision.confidence:.2f})"
            if sure and moved
            else f"Jev: kept in '{answer}' ({decision.confidence:.2f})"
            if sure
            else ""
        )
        run.decisions.append(
            _jev_decision(amb.collection, criteria, options, decision, sure, reason, answer, model)
        )
    return TabPlan(tabs=current.tabs, ambiguous=[]), placed


def _duel(
    plan: TabPlan, request: TabPlanRequest, run: _Run, model: str
) -> tuple[str, float | None, str]:
    """Jev on the plan against the stage layout: ``(winner, confidence, reason)``.

    ``winner`` is ``"plan"`` or ``"stage"`` when Jev is sure, else ``""``.
    """
    if not request.stage_layout or not decide.jev_enabled():
        return "", None, ""
    criteria = (
        "Which layout lets a biologist follow this run from data quality to findings, "
        "one question per tab?"
    )
    options = [_QUESTION_PLAN, _STAGE_LAYOUT]
    state = (
        f"Run: {request.run.pipeline or 'unknown'} {request.run.version or ''}\n\n"
        f"Question plan:\n{plan_summary(plan.tabs)}\n\n"
        f"Stage layout:\n{plan_summary(request.stage_layout)}"
    )
    decision = _traced_choice(
        state,
        criteria,
        options,
        [
            "Tabs named after the questions a biologist asks, collections grouped by question.",
            "One tab per pipeline stage, collections grouped by the tool stage that wrote them.",
        ],
        "question plan or stage layout",
        [],
    )
    sure = _confident(decision, options)
    answer = str(decision.value) if sure else _QUESTION_PLAN
    reason = ""
    if sure:
        reason = f"Jev: {answer} ({decision.confidence:.2f})"
    run.decisions.append(
        _jev_decision("tab plan", criteria, options, decision, sure, reason, answer, model)
    )
    if not sure:
        return "", None, ""
    return ("plan" if answer == _QUESTION_PLAN else "stage"), decision.confidence, reason


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def plan_tabs(
    request: TabPlanRequest,
    *,
    complete: Complete | None = None,
    user_api_key: str | None = None,
) -> TabPlanResponse:
    """Plan the tabs of ``request``; synchronous (use a thread)."""
    call: Complete = complete or (
        lambda messages, model: author._complete(messages, model, user_api_key)
    )
    model = llm_client.model_for("plan")
    run = _Run()
    start = time.perf_counter()
    with agent_trace.recording() as calls:
        response = _plan(request, call, model, run)
        response.trace_step = _plan_step(
            request, response, run, calls, model, time.perf_counter() - start
        ).model_dump(mode="json", exclude_defaults=True)
    return response


def _plan(request: TabPlanRequest, complete: Complete, model: str, run: _Run) -> TabPlanResponse:
    what = "tab plan"
    messages = _messages(request)
    answer = author._ask(complete, messages, model, run, what)
    llm_call = agent_trace.last() if answer else None
    plan, errors = _judge(answer, request)
    _settle_call(llm_call, errors)
    if errors and answer:
        # One more go, with the exact errors. No answer at all was already tried twice.
        retry = _repair_messages(messages, answer, errors)
        answer = author._ask(complete, retry, model, run, what + " (repair)")
        llm_call = agent_trace.last() if answer else None
        plan, errors = _judge(answer, request)
        _settle_call(llm_call, errors)
    if plan is None or errors:
        reason = "no valid plan: " + (errors[0] if errors else "no answer")
        run.decisions.append(
            Decision(
                step="tabs",
                subject="tab plan",
                question="How do the collections split into tabs?",
                answer=_STAGE_LAYOUT,
                by="rule",
                reason=f"{reason}; the stage layout stands",
            )
        )
        return TabPlanResponse(plan=None, decided_by="rule", reason=reason, errors=errors)

    if llm_call is not None:
        llm_call.tabs = [t.title for t in plan.tabs]
    run.decisions.append(
        Decision(
            step="tabs",
            subject="tab plan",
            question="How do the collections split into tabs?",
            answer=f"{len(plan.tabs)} tabs by question",
            by="llm",
            model=model,
            reason="; ".join(t.why for t in plan.tabs if t.why)[:600]
            or "the plan passes the layout rules",
        )
    )

    plan, placed = _place_ambiguous(plan, request, run, model)
    winner, confidence, reason = _duel(plan, request, run, model)
    if winner == "stage":
        return TabPlanResponse(
            plan=None,
            decided_by="jev",
            confidence=confidence,
            reason=reason,
            placed_by_jev=placed,
        )
    return TabPlanResponse(
        plan=plan,
        decided_by="jev" if winner == "plan" else "llm",
        confidence=confidence,
        reason=reason or "the plan passes the layout rules",
        placed_by_jev=placed,
    )


def _plan_step(
    request: TabPlanRequest,
    response: TabPlanResponse,
    run: _Run,
    calls: list[Any],
    model: str,
    seconds: float,
) -> StepRecord:
    plan = response.plan
    if plan is not None:
        n = len(plan.tabs)
        summary = f"{n} tab{'s' if n != 1 else ''} planned by question"
        if response.placed_by_jev:
            k = len(response.placed_by_jev)
            summary += f"; {k} collection{'s' if k != 1 else ''} placed by Jev"
    elif response.decided_by == "jev":
        summary = f"stage layout kept: {response.reason}"
    else:
        first = response.errors[0] if response.errors else response.reason
        summary = f"plan refused: {first}; stage layout kept"
    step = StepRecord(
        step="tab_plan",
        summary=summary,
        duration_ms=int(seconds * 1000),
        inputs={
            "collections": len(request.collections),
            "stage_tabs": len(request.stage_layout),
            "config": agent_trace.run_config(model),
        },
        outputs={
            "decided_by": response.decided_by,
            "tabs": [t.title for t in plan.tabs] if plan else [],
            "placed_by_jev": response.placed_by_jev,
            "errors": response.errors,
        },
        decisions=list(run.decisions),
        calls=list(calls),
    )
    step.check(
        "the plan passes the layout rules",
        plan is not None or response.decided_by == "jev",
        detail="; ".join(response.errors[:5]),
    )
    step.check(
        "every agent call answered",
        all(c.outcome != "failed" for c in calls),
        detail=", ".join(c.role for c in calls if c.outcome == "failed"),
    )
    step.settle()
    return step
