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
from pydantic import BaseModel, ConfigDict, Field

from depictio.models.models.decisions import Decision, DecisionLog
from depictio.models.models.fiche import ComponentFiche

StepName = Literal[
    "detect",  # which pipeline (and version) wrote the folder
    "template",  # a bundled template fits, or compose one
    "capture",  # the run's files become collections (catalog, unknown files)
    "skeleton",  # the dashboard laid out by the rules, with its slots
    "figures",  # each tab's figures picked, annotated and described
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
    "skeleton",
    "figures",
    "render_check",
    "fill",
    "ingest",
    "live_check",
)

StepStatus = Literal["ok", "warn", "fail", "skipped"]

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
    filled: list[str] = Field(
        default_factory=list, description="Slot ids or component tags this call wrote"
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
    status: StepStatus = "ok"
    summary: str = ""
    duration_ms: int | None = Field(default=None, ge=0)
    inputs: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    checks: list[Check] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    calls: list[AgentCall] = Field(default_factory=list)
    artefacts: list[Artefact] = Field(default_factory=list)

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
