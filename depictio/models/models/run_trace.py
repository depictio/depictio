"""What an automatic run did, step by step: the chain a reader traces back.

From a run folder to a dashboard, a run goes through a fixed chain of steps
(``STEP_ORDER``): detect the pipeline, pick a template or compose one, capture
the files, lay out the skeleton, fill its slots, design the figures, check that
they render, ingest, check the live dashboard. Each step is a
:class:`StepRecord`: what came in, what came out, what was checked (and whether
it held), the decisions it took and every call it made to an agent (the Jev
decision model, an LLM), with the prompt, the answer, what was kept and why.

A ``RunTrace`` is written next to a template as ``run_trace.yaml`` and stored on
the project when it is ingested; the run report (``report.html``) and the
project's Construction tab draw it as a chain. ``DecisionLog`` stays the flat
list of decisions; :meth:`RunTrace.decision_log` rebuilds it from the steps.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from depictio.models.models.decisions import Decision, DecisionLog
from depictio.models.models.fiche import ComponentFiche

StepName = Literal[
    "detect",  # which pipeline (and version) wrote the folder
    "template",  # a bundled template fits, or compose one
    "capture",  # the run's files become collections (catalog, unknown files)
    "tab_plan",  # an LLM plans the tabs by question, Jev arbitrates against the stage layout
    "skeleton",  # the dashboard laid out by the rules, with its slots
    "figures",  # each tab's figures picked, annotated and described
    "figure_design",  # agents propose richer figures per tab question, Jev arbitrates
    "render_check",  # each kept figure drawn on the run's own data
    "fill",  # the AI fills the slots (key figures, texts)
    "ingest",  # the template ingested into a project
    "live_check",  # the live dashboard checked on the server
]

#: The chain, in the order a run takes it.
STEP_ORDER: tuple[str, ...] = (
    "detect",
    "template",
    "capture",
    "tab_plan",
    "skeleton",
    "figures",
    "figure_design",
    "render_check",
    "fill",
    "ingest",
    "live_check",
)

StepStatus = Literal["ok", "warn", "fail", "skipped"]

Engine = Literal["rule", "jev", "llm", "subagent", "user"]


class StepAbout(BaseModel):
    """What a step is for, who decides in it and why: the same for every run."""

    model_config = ConfigDict(extra="forbid")

    title: str
    label: str = Field(description="One or two words, for the chain's node")
    purpose: str
    engines: list[Engine]
    how: str = Field(description="How each engine is used in this step")
    why: str = Field(description="Why this engine, and not another, decides here")


#: One entry per step, shown above its record in the report and the Construction tab.
STEP_ABOUT: dict[str, StepAbout] = {
    "detect": StepAbout(
        label="Detect",
        title="Detect the pipeline",
        purpose="Name the pipeline (and its version) that wrote the run folder.",
        engines=["rule"],
        how="Reads the folder's own records: Nextflow's pipeline_info and log, Snakemake's "
        ".snakemake directory, the MultiQC report's metadata.",
        why="These files state the pipeline outright: there is nothing to guess, so no model "
        "is asked.",
    ),
    "template": StepAbout(
        label="Template",
        title="Choose a template",
        purpose="Use a bundled template made for this pipeline, or compose one from the catalog.",
        engines=["rule"],
        how="Looks up the bundled templates by pipeline and version; when none fits, the "
        "dashboard is composed from the catalog of known tool outputs.",
        why="A bundled template is curated by hand and always wins; composing is the fallback.",
    ),
    "capture": StepAbout(
        label="Capture",
        title="Capture the files",
        purpose="Turn the run's files into data collections: which tool wrote each file, "
        "and how to read it.",
        engines=["rule", "jev"],
        how="Matches every file against the catalog's patterns and recipes (rule). A tabular "
        "file no pattern knows is listed with a proposal; Jev can settle whether it is "
        "included and where.",
        why="The catalog knows each tool's output layout, so a match is exact and "
        "reproducible; only files outside the catalog need a judgement.",
    ),
    "tab_plan": StepAbout(
        label="Tab plan",
        title="Plan the tabs by question",
        purpose="Group the run's collections into tabs that each answer one question, the way "
        "a hand-made dashboard does (Copy number, Drivers, Sample space), whatever stage "
        "wrote them.",
        engines=["llm", "jev", "rule"],
        how="The LLM reads every collection (tool, description, columns, figures) and proposes "
        "the tabs, their questions, icons and groups. Rules check the plan (each collection "
        "once, no stage names, short questions, known icons, RULES 2 groups) and send the "
        "errors back once. Jev places a collection that fits two tabs, and judges the plan "
        "against the stage layout.",
        why="Which question a collection serves is biology the catalog does not record, so "
        "a model reads it; the rules keep the plan buildable, and a confident Jev can keep "
        "the stage layout when the plan reads worse.",
    ),
    "skeleton": StepAbout(
        label="Layout",
        title="Lay out the dashboard",
        purpose="Build the dashboard's structure from the authoring rules (RULES.md), and "
        "mark what the AI may write.",
        engines=["rule"],
        how="An Overview, the tabs of the tab plan (one per pipeline stage without it), a key-figure strip, sections, filters "
        "and tables; every text and key figure the AI may fill becomes a slot with a default "
        "the rules wrote.",
        why="Layout, colours and structure come from rules so every dashboard reads the same "
        "way; the AI writes content, never layout.",
    ),
    "figures": StepAbout(
        label="Figures",
        title="Design the figures",
        purpose="For each tab's question, keep the figures that answer it, annotate them, "
        "and set the rest aside.",
        engines=["rule"],
        how="Each figure is classed by the reading it gives (a verdict per sample, a "
        "distribution, a composition... RULES 21); duplicates and figures the data cannot "
        "draw are dropped; marks are added only with a source (RULES 17).",
        why="A figure earns its place by the question it answers, not because a file allows "
        "it; an unsourced cut-off would mislead a reader.",
    ),
    "figure_design": StepAbout(
        label="Figure design",
        title="Design figures with agents",
        purpose="For each tab's question, propose richer figures than the catalog's renders "
        "(volcano, embedding, heatmap, scatter with references...) on the run's real columns.",
        engines=["llm", "jev", "rule"],
        how="The LLM reads the tab's question, the profile of its columns and the schema of "
        "the visualisations that fit, and proposes a few figures, each mark with its source. "
        "Rules validate every proposal (schema, columns, data range); Jev arbitrates when a "
        "proposal and a catalog render compete for the same reading.",
        why="Choosing a figure for a question needs judgement over the data a rule table "
        "cannot encode; a closed choice between valid candidates is what Jev answers with a "
        "confidence; the rules keep anything unsourced or undrawable out.",
    ),
    "render_check": StepAbout(
        label="Render check",
        title="Check the rendering",
        purpose="Draw every kept figure on the run's own rows before anyone sees it.",
        engines=["rule"],
        how="Runs each figure on the collection's rows as read locally and counts the marks "
        "drawn; an advanced visualisation is checked for the columns it binds.",
        why="A figure that draws nothing is caught here, not by a reader facing an empty chart.",
    ),
    "fill": StepAbout(
        label="Texts",
        title="Write the content",
        purpose="Fill the slots: which measure each key figure shows, and the texts.",
        engines=["jev", "llm", "rule"],
        how="Jev (a decision model) settles closed choices with a confidence, such as which "
        "measure a key figure shows; below its confidence floor the LLM chooses. The LLM "
        "writes the texts: tab questions, intros, findings, captions. Every answer is checked "
        "against the rules; a refused one keeps the skeleton's default.",
        why="Choosing among known options is a classification Jev answers cheaply and with a "
        "measurable confidence; prose needs a language model. Rules guard both.",
    ),
    "ingest": StepAbout(
        label="Ingest",
        title="Ingest",
        purpose="Load the collections and import the dashboard into a project.",
        engines=["rule"],
        how="Reads every collection into Delta tables and imports the dashboard YAML.",
        why="Deterministic: the same template on the same run gives the same project.",
    ),
    "live_check": StepAbout(
        label="Live check",
        title="Check the live dashboard",
        purpose="Render every tile on the server, on the ingested data.",
        engines=["rule"],
        how="Asks the server to render each component and records what fails.",
        why="The local check reads files; only the server sees the data as a reader will.",
    ),
}

#: Longest prompt or answer kept per call: enough to read, short enough to store.
MAX_CALL_TEXT = 6000


_CLIPPED = " [... clipped]"


def _clip(text: Any) -> str:
    s = "" if text is None else str(text)
    return s if len(s) <= MAX_CALL_TEXT else s[: MAX_CALL_TEXT - len(_CLIPPED)] + _CLIPPED


class Check(BaseModel):
    """One verification: what was checked, on what, and whether it held."""

    model_config = ConfigDict(extra="forbid")

    name: str
    passed: bool
    subject: str | None = None
    detail: str = ""


class AgentCall(BaseModel):
    """One call to an agent: who, asked what, answered what, and what came of it."""

    model_config = ConfigDict(extra="forbid")

    agent: Literal["jev", "llm", "subagent"]
    model: str | None = None
    role: str = Field(description="What the call was for: 'key figures', 'texts of QC'...")
    prompt: str = ""
    response: str = ""
    outcome: Literal["kept", "partly_kept", "rejected", "failed", "unsure"] = "kept"
    reason: str = ""
    confidence: float | None = Field(default=None, ge=0, le=1)
    attempt: int = 1
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: float | None = Field(default=None, ge=0)
    duration_ms: int | None = Field(default=None, ge=0)
    cached: bool = Field(default=False, description="Answered from the gateway's cache")
    filled: list[str] = Field(
        default_factory=list, description="Slot ids or component tags this call wrote"
    )
    components: list[str] = Field(
        default_factory=list, description="Tags of the components this call wrote or chose"
    )
    tabs: list[str] = Field(
        default_factory=list, description="Tabs whose own fields (subtitle...) this call wrote"
    )

    @classmethod
    def make(cls, **fields: Any) -> AgentCall:
        """An ``AgentCall`` with its prompt and response clipped to ``MAX_CALL_TEXT``."""
        for key in ("prompt", "response"):
            if key in fields:
                fields[key] = _clip(fields[key])
        return cls(**fields)


class Artefact(BaseModel):
    """Something a step produced that a reader may want to see: a before/after, a figure."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["diff", "figure", "file"]
    subject: str
    before: Any = None
    after: Any = None
    data: Any = Field(default=None, description="A Plotly figure JSON, a file path...")


class StepRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step: StepName
    about: StepAbout | None = Field(
        default=None, description="What the step is for: always STEP_ABOUT's current text"
    )
    status: StepStatus = "ok"
    summary: str = ""
    duration_ms: int | None = Field(default=None, ge=0)
    inputs: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    checks: list[Check] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    calls: list[AgentCall] = Field(default_factory=list)
    artefacts: list[Artefact] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _fill_about(cls, data: Any) -> Any:
        """Always the current STEP_ABOUT text: a stored copy may predate it."""
        if isinstance(data, dict) and data.get("step") in STEP_ABOUT:
            data = {**data, "about": STEP_ABOUT[data["step"]]}
        return data

    def check(self, name: str, passed: bool, subject: str | None = None, detail: str = "") -> None:
        self.checks.append(Check(name=name, passed=passed, subject=subject, detail=detail))

    def cost_usd(self) -> float:
        return sum(c.cost_usd or 0.0 for c in self.calls)

    def settle(self) -> None:
        """``warn`` when a check failed or a call was rejected, unless already ``fail``."""
        if self.status in ("fail", "skipped"):
            return
        failed = any(not c.passed for c in self.checks)
        rejected = any(c.outcome in ("rejected", "failed") for c in self.calls)
        if failed or rejected or any(d.needs_review for d in self.decisions):
            self.status = "warn"


class RunTrace(BaseModel):
    """The steps of one run, in the order taken, and the fiche of each component."""

    model_config = ConfigDict(extra="forbid")

    run: dict[str, Any] = Field(default_factory=dict, description="Pipeline, version, folder")
    steps: list[StepRecord] = Field(default_factory=list)
    fiches: list[ComponentFiche] = Field(default_factory=list)

    @contextmanager
    def step(self, name: StepName, summary: str = "") -> Iterator[StepRecord]:
        """Open a step, time it, settle its status; an exception marks it ``fail`` and goes on up."""
        record = StepRecord(step=name, summary=summary)
        self.steps.append(record)
        start = time.perf_counter()
        try:
            yield record
        except Exception as exc:
            record.status = "fail"
            record.check("completed", False, detail=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            record.duration_ms = int((time.perf_counter() - start) * 1000)
            record.settle()

    def get(self, name: str) -> StepRecord | None:
        return next((s for s in reversed(self.steps) if s.step == name), None)

    def add_step(self, record: StepRecord) -> None:
        """Insert a step made elsewhere (the server's fill step) at its place in the chain."""
        rank = {n: i for i, n in enumerate(STEP_ORDER)}
        at = len(self.steps)
        for i, existing in enumerate(self.steps):
            if rank.get(existing.step, 99) > rank.get(record.step, 99):
                at = i
                break
        self.steps.insert(at, record)

    def calls(self) -> list[AgentCall]:
        return [c for s in self.steps for c in s.calls]

    def cost_usd(self) -> float:
        return sum(s.cost_usd() for s in self.steps)

    def status(self) -> StepStatus:
        states = {s.status for s in self.steps}
        if "fail" in states:
            return "fail"
        return "warn" if "warn" in states else "ok"

    def decision_log(self) -> DecisionLog:
        return DecisionLog(decisions=[d for s in self.steps for d in s.decisions])

    def fiche(self, tag: str) -> ComponentFiche | None:
        return next((f for f in self.fiches if f.tag == tag), None)

    def to_yaml(self) -> str:
        return yaml.safe_dump(
            self.model_dump(mode="json", exclude_defaults=True),
            sort_keys=False,
            allow_unicode=True,
        )

    @classmethod
    def from_yaml(cls, text: str) -> RunTrace:
        return cls.model_validate(yaml.safe_load(text) or {})
