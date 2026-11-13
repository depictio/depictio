"""The tabs of a composed dashboard, planned by question (RULES.md 2 and 4).

Without a template, the composer used to lay out one tab per catalog stage
(``Variants``, ``Genome``, ``Other results``). A hand-made dashboard instead names
each tab by the question it answers (``Tumor profile``, ``Copy number``,
``Drivers``) and groups the collections that answer it, whatever stage wrote them.
The catalog has no such concept, so an LLM proposes the plan from the run's
inventory; this module is the contract between the composer (which sends the
inventory and lays the tabs out) and the API (which asks the LLM and Jev), and
the rules a plan must pass before it is used.

Pure models and functions: the CLI and the API both import them.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from depictio.models.components.advanced_viz.catalog import STAGE_LABELS
from depictio.models.dashboard_rules.skeleton import (
    DATA_QC,
    LARGE_MAX_TABS_PER_GROUP,
    MAX_TABS_PER_GROUP,
)

#: Tab icons a plan may use: the ones the nf-core templates already put on tabs,
#: so the viewer's bundled icon subset draws every one of them.
TAB_ICONS: tuple[str, ...] = (
    "mdi:quality-high",
    "mdi:check-decagram",
    "mdi:layers-outline",
    "mdi:dna",
    "mdi:target-variant",
    "mdi:target",
    "mdi:account-search-outline",
    "mdi:chart-timeline-variant",
    "mdi:vector-link",
    "mdi:vector-polyline",
    "mdi:molecule",
    "mdi:shield-check-outline",
    "mdi:account-group-outline",
    "mdi:compare-horizontal",
    "mdi:set-merge",
    "mdi:chart-donut",
    "mdi:chart-bar",
    "mdi:chart-box-outline",
    "mdi:chart-scatter-plot",
    "mdi:chart-bell-curve",
    "mdi:chart-line",
    "mdi:map-marker-outline",
    "mdi:scale-balance",
    "mdi:family-tree",
    "mdi:bacteria-outline",
    "mdi:virus",
    "mdi:flask-outline",
    "mdi:test-tube",
    "mdi:waves",
    "mdi:file-document-outline",
    "mdi:tag-outline",
    "mdi:grid",
    "mdi:folder-outline",
)

MAX_TITLE_WORDS = 4
MAX_TITLE_CHARS = 32
MAX_QUESTION_WORDS = 12
MAX_GROUP_WORDS = 2
#: Analysis groups after Data & QC (RULES 2: one or two).
MAX_ANALYSIS_GROUPS = 2
#: A large run (many collections with figures) may take a third group, six tabs a group
#: and up to twenty tabs: its questions are too many to merge without hiding one.
LARGE_MAX_ANALYSIS_GROUPS = 3
LARGE_MAX_TABS = 20
#: A run is large above either threshold: collections that draw a figure, or figures.
LARGE_RUN_COLLECTIONS = 20
LARGE_RUN_FIGURES = 60
MIN_TABS = 2
#: Figures a tab draws at least: a one-figure tab is merged into its neighbour.
MIN_TAB_FIGURES = 2
MAX_TABS = 12

#: Titles that name a pipeline stage rather than a question, as the parity
#: report counts them (``compose_parity._stage_words``).
STAGE_WORDS: frozenset[str] = frozenset(
    {label.lower() for label in STAGE_LABELS.values()} | {"multiqc", "other data", "other results"}
)

_DASHES = re.compile("[‒–—―]")


# ---------------------------------------------------------------------------
# Wire models
# ---------------------------------------------------------------------------


class PlanCollection(BaseModel):
    """One collection of the run, as the planner reads it."""

    tag: str
    tool: str = ""
    #: The catalog stage the composer would have filed it under.
    stage: str = "other"
    #: The catalog output's short name and prose description.
    name: str = ""
    description: str = ""
    columns: list[str] = Field(default_factory=list, max_length=40)
    n_rows: int | None = None
    #: The figures the catalog draws from it, as ``"<title> (<form>)"``.
    figures: list[str] = Field(default_factory=list, max_length=20)


class StageTab(BaseModel):
    """A tab of the stage layout, the baseline a plan competes with."""

    title: str
    question: str = ""
    collections: list[str] = Field(default_factory=list)


class PlanRun(BaseModel):
    title: str = ""
    pipeline: str | None = None
    version: str | None = None
    n_samples: int | None = None
    #: Sample-sheet columns that split the samples into groups (condition...).
    group_columns: list[str] = Field(default_factory=list)


class TabPlanRequest(BaseModel):
    """Body for ``POST /ai/plan-tabs``. Nothing is saved."""

    run: PlanRun = Field(default_factory=PlanRun)
    collections: list[PlanCollection] = Field(default_factory=list, max_length=200)
    stage_layout: list[StageTab] = Field(default_factory=list, max_length=40)


class PlannedTab(BaseModel):
    title: str
    question: str
    icon: str
    group: str
    collections: list[str] = Field(default_factory=list)
    #: One sentence: what the reader decides on this tab.
    why: str = ""


class PlanAmbiguity(BaseModel):
    """A collection that reads as well in two tabs: Jev picks."""

    collection: str
    options: list[str] = Field(default_factory=list)


class TabPlan(BaseModel):
    tabs: list[PlannedTab] = Field(default_factory=list)
    ambiguous: list[PlanAmbiguity] = Field(default_factory=list)


class TabPlanResponse(BaseModel):
    """The plan to lay the tabs out by, or ``None``: keep the stage layout.

    ``decided_by`` says who settled it: ``llm`` (its plan stands), ``jev`` (Jev
    picked between the plan and the stage layout, or placed an ambiguous
    collection) or ``rule`` (no valid plan: the stage layout stays).
    """

    plan: TabPlan | None = None
    decided_by: Literal["llm", "jev", "rule"] = "rule"
    confidence: float | None = None
    reason: str = ""
    #: Rule errors of the last answer, when the plan was refused.
    errors: list[str] = Field(default_factory=list)
    #: Where Jev placed each ambiguous collection: tag -> tab title.
    placed_by_jev: dict[str, str] = Field(default_factory=dict)
    #: The run trace's ``tab_plan`` step (``StepRecord``), with every agent call.
    trace_step: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


def _words(text: str) -> int:
    return len(text.split())


def is_large_run(collections: list[PlanCollection]) -> bool:
    """Whether the run has so many collections with figures that its limits grow."""
    with_figures = sum(1 for c in collections if c.figures)
    figures = sum(len(c.figures) for c in collections)
    return with_figures > LARGE_RUN_COLLECTIONS or figures > LARGE_RUN_FIGURES


class PlanLimits(BaseModel):
    """What a plan may hold, by the size of the run."""

    max_tabs: int
    max_analysis_groups: int
    max_tabs_per_group: int


def plan_limits(collections: list[PlanCollection]) -> PlanLimits:
    """The tab, group and tabs-per-group limits for ``collections``."""
    if is_large_run(collections):
        return PlanLimits(
            max_tabs=LARGE_MAX_TABS,
            max_analysis_groups=LARGE_MAX_ANALYSIS_GROUPS,
            max_tabs_per_group=LARGE_MAX_TABS_PER_GROUP,
        )
    return PlanLimits(
        max_tabs=MAX_TABS,
        max_analysis_groups=MAX_ANALYSIS_GROUPS,
        max_tabs_per_group=MAX_TABS_PER_GROUP,
    )


def check_plan(plan: TabPlan, request: TabPlanRequest) -> list[str]:
    """What breaks the rules in ``plan``, one sentence each; empty when it may be used.

    Every collection is placed exactly once; a tab draws at least two figures
    (when the run has enough for two such tabs); a
    title names a question, not a stage, and is unique; questions are short and
    end with a question mark; icons come from :data:`TAB_ICONS`; ``Data & QC``
    tabs come first, then one or two analysis groups of at most five tabs (up to
    three groups of six, twenty tabs in all, for a large run: :func:`plan_limits`).
    """
    limits = plan_limits(request.collections)
    errors: list[str] = []
    known = {c.tag: c for c in request.collections}
    total_figures = sum(len(c.figures) for c in request.collections)
    tabs = plan.tabs
    if not MIN_TABS <= len(tabs) <= limits.max_tabs:
        errors.append(f"plan {MIN_TABS} to {limits.max_tabs} tabs, not {len(tabs)}")

    seen: dict[str, str] = {}
    titles: set[str] = set()
    for tab in tabs:
        title = tab.title.strip()
        name = f"tab '{title}'"
        if not title:
            errors.append("a tab has no title")
        elif title.lower() in titles:
            errors.append(f"{name} appears twice: titles are unique")
        titles.add(title.lower())
        if title.lower() in STAGE_WORDS:
            errors.append(
                f"{name} names a pipeline stage: name the question it answers "
                "(the measurement, class of entities or comparison the reader inspects)"
            )
        if _words(title) > MAX_TITLE_WORDS or len(title) > MAX_TITLE_CHARS:
            errors.append(
                f"{name} is too long: at most {MAX_TITLE_WORDS} words, {MAX_TITLE_CHARS} characters"
            )
        question = tab.question.strip()
        if not question.endswith("?"):
            errors.append(f"{name}: the question must end with '?'")
        if _words(question) > MAX_QUESTION_WORDS:
            errors.append(
                f"{name}: the question has {_words(question)} words, at most {MAX_QUESTION_WORDS}"
            )
        if _DASHES.search(question) or _DASHES.search(title):
            errors.append(f"{name}: no em or en dashes")
        if tab.icon not in TAB_ICONS:
            errors.append(f"{name}: icon '{tab.icon}' is not in the list")
        if not tab.collections:
            errors.append(f"{name} holds no collection")
        figures = 0
        for tag in tab.collections:
            if tag not in known:
                errors.append(f"{name}: '{tag}' is not a collection of this run")
                continue
            if tag in seen:
                errors.append(
                    f"'{tag}' is placed in both '{seen[tag]}' and '{title}': place it once"
                )
                continue
            seen[tag] = title
            figures += len(known[tag].figures)
        if (
            tab.collections
            and figures < MIN_TAB_FIGURES
            and total_figures >= MIN_TAB_FIGURES * MIN_TABS
        ):
            errors.append(
                f"{name} draws {figures} figure(s), at least {MIN_TAB_FIGURES}: merge it into the tab "
                "whose question is closest"
            )

    missing = [tag for tag in known if tag not in seen]
    if missing:
        errors.append("not placed: " + ", ".join(sorted(missing)) + ". Place every collection once")

    errors.extend(_group_errors(tabs, limits))

    by_title = {t.title.strip(): t for t in tabs}
    for amb in plan.ambiguous:
        if amb.collection not in known:
            errors.append(f"ambiguous: '{amb.collection}' is not a collection of this run")
            continue
        options = [o for o in amb.options if o in by_title]
        if len(options) != len(amb.options) or len(options) < 2:
            errors.append(
                f"ambiguous '{amb.collection}': name two or more of the plan's tab titles"
            )
        elif seen.get(amb.collection) not in options:
            errors.append(
                f"ambiguous '{amb.collection}': its options must include the tab it is placed in"
            )
    return errors


def _group_errors(tabs: list[PlannedTab], limits: PlanLimits) -> list[str]:
    errors: list[str] = []
    groups: list[str] = []
    counts: dict[str, int] = {}
    left_qc = False
    previous: str | None = None
    for tab in tabs:
        group = tab.group.strip()
        if not group:
            errors.append(f"tab '{tab.title}' has no group")
            continue
        if group != DATA_QC and _words(group) > MAX_GROUP_WORDS:
            errors.append(f"group '{group}' is longer than {MAX_GROUP_WORDS} words")
        if group == DATA_QC:
            if left_qc:
                errors.append(f"'{DATA_QC}' tabs come first: move '{tab.title}' up")
        else:
            left_qc = True
        if previous is not None and previous != group and group in counts:
            errors.append(f"group '{group}' is split: keep its tabs together")
        previous = group
        if group not in groups:
            groups.append(group)
        counts[group] = counts.get(group, 0) + 1
    analysis = [g for g in groups if g != DATA_QC]
    if len(analysis) > limits.max_analysis_groups:
        errors.append(
            f"{len(analysis)} analysis groups ({', '.join(analysis)}): "
            f"at most {limits.max_analysis_groups} after '{DATA_QC}'"
        )
    if not analysis and tabs:
        errors.append(f"every tab is in '{DATA_QC}': put the analysis tabs in a group of their own")
    for group, n in counts.items():
        if n > limits.max_tabs_per_group:
            errors.append(f"group '{group}' has {n} tabs, at most {limits.max_tabs_per_group}")
    return errors


def apply_placements(plan: TabPlan, placed: dict[str, str]) -> TabPlan:
    """``plan`` with each ambiguous collection moved to the tab Jev chose.

    A move that would leave a tab without a collection is skipped.
    """
    tabs = [t.model_copy(deep=True) for t in plan.tabs]
    by_title = {t.title: t for t in tabs}
    for tag, title in placed.items():
        target = by_title.get(title)
        source = next((t for t in tabs if tag in t.collections), None)
        if target is None or source is None or source is target or len(source.collections) < 2:
            continue
        source.collections.remove(tag)
        target.collections.append(tag)
    return TabPlan(tabs=tabs, ambiguous=[])


def plan_summary(tabs: list[PlannedTab] | list[StageTab]) -> str:
    """One line per tab: title, question, collections. For prompts and Jev states."""
    return "\n".join(f"- {t.title}: {t.question} [{', '.join(t.collections)}]" for t in tabs)
