"""The decisions an automatic run takes, each with who took it and how sure it was.

From a run folder to a dashboard, a dozen choices are made: which pipeline wrote
the folder, whether a bundled template fits, which files the catalog knows, what
to do with the others, how the tabs split, then what fills each slot of the
dashboard. A rule settles most of them; a decision model (Jev) or an LLM settles
the ambiguous ones. A ``DecisionLog`` keeps them all, in order, so a reader can
see why the dashboard looks the way it does and which choices to review first
(the uncertain ones), and so a template carries the reasons it was built with.

Written next to a template as ``decisions.yaml`` and stored on the project
(``TemplateOrigin.decisions``) when that template is ingested.
"""

from __future__ import annotations

from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

DecisionBy = Literal["rule", "jev", "llm", "default", "user"]
"""Who settled it: a deterministic rule, the Jev decision model, an LLM, the
fallback when nothing else could (``default``), or a person."""

DecisionStep = Literal[
    "detect",  # which pipeline (and version) wrote the folder
    "template",  # a bundled template, or compose one
    "recognise",  # a file group the catalog knows: collection, tool, stage
    "left_out",  # a catalog output not composed, and why
    "unknown_file",  # a tabular file the catalog does not know: include it or not, where
    "tabs",  # how the collections split into tabs
    "figure",  # a figure kept, folded or set aside for its tab's question
    "colour",  # a chart that compared samples in one flat colour, split by a category
    "analysis",  # which components of a tab can start a selection group (analysis mode)
    "slot",  # what fills one slot of the dashboard
    "gate",  # a filled slot checked (renders, values resolve), kept or reverted
    "lint",  # an authoring-rule fix or a rule still broken
    "update",  # a template update: added, removed or changed against a new run
]

# Below this confidence a Jev or LLM decision is listed as one to review.
REVIEW_BELOW = 0.7


class Decision(BaseModel):
    """One choice: the question, the answer, who answered and how sure."""

    model_config = ConfigDict(extra="forbid")

    step: DecisionStep
    subject: str = Field(description="What it is about: a file, a collection, a slot id, a tab")
    question: str
    answer: str
    by: DecisionBy
    options: list[str] = Field(default_factory=list, description="The choices offered, if closed")
    model: str | None = Field(default=None, description="The model that answered (jev or llm)")
    confidence: float | None = Field(default=None, ge=0, le=1)
    probabilities: dict[str, float] = Field(default_factory=dict)
    reason: str = ""
    cost_usd: float | None = Field(default=None, ge=0)

    @property
    def needs_review(self) -> bool:
        """An uncertain model answer, or a fallback after the models failed."""
        if self.by == "default":
            return True
        return self.by in ("jev", "llm") and (
            self.confidence is not None and self.confidence < REVIEW_BELOW
        )


class DecisionLog(BaseModel):
    """The decisions of one run, in the order they were taken."""

    model_config = ConfigDict(extra="forbid")

    decisions: list[Decision] = Field(default_factory=list)

    def add(
        self, step: DecisionStep, subject: str, question: str, answer: Any, **fields: Any
    ) -> Decision:
        decision = Decision(
            step=step, subject=subject, question=question, answer=str(answer), **fields
        )
        self.decisions.append(decision)
        return decision

    def extend(self, other: DecisionLog) -> None:
        self.decisions.extend(other.decisions)

    def by_step(self, step: DecisionStep) -> list[Decision]:
        return [d for d in self.decisions if d.step == step]

    def to_review(self) -> list[Decision]:
        return [d for d in self.decisions if d.needs_review]

    def cost_usd(self) -> float:
        return sum(d.cost_usd or 0.0 for d in self.decisions)

    def to_yaml(self) -> str:
        data = [d.model_dump(exclude_defaults=True) for d in self.decisions]
        return yaml.safe_dump({"decisions": data}, sort_keys=False, allow_unicode=True)

    @classmethod
    def from_yaml(cls, text: str) -> DecisionLog:
        data = yaml.safe_load(text) or {}
        return cls.model_validate({"decisions": data.get("decisions") or []})
