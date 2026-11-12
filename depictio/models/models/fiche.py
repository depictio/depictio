"""A component's provenance sheet (fiche): where its data comes from and why it is there.

For each tile an automatic run puts on a dashboard, a fiche holds the chain a
reader asks about: the run's files it reads (the scan pattern or the catalog
recipe, the paths seen), the collection and the columns it binds, the question
of its tab and the reading it gives (its *form*: a per-sample QC verdict, a
distribution...), why it was chosen and what was set aside for it, the marks it
draws with their source (RULES.md 17), whether it rendered on the run's data,
and who decided each part, with how sure they were.

Fiches are keyed by component tag (stable across imports, see the dashboard
versioning notes): ``fiches`` of a :class:`~depictio.models.models.run_trace.RunTrace`,
and ``ai_source.fiche`` of the component itself, so the Inspector shows it.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from depictio.models.models.decisions import Decision


class FicheMark(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    value: str
    source: str = Field(description="'data' when the run defines it, else the citation")


class FicheCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    passed: bool
    detail: str = ""


class FicheDecision(BaseModel):
    """Who put the component where it is: the last agent that decided on it, else a rule."""

    model_config = ConfigDict(extra="forbid")

    by: Literal["rule", "llm", "jev", "default", "user"]
    model: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    floor: float | None = Field(default=None, ge=0, le=1, description="Jev's confidence floor")
    options: int | None = Field(default=None, ge=1, description="Candidates it was chosen among")
    what: str = Field(default="", description="What was decided: 'proposed', 'chosen', 'texts'...")
    reason: str = ""


class ComponentFiche(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tag: str
    tab: str
    title: str = ""
    component_type: str
    kind: str | None = Field(default=None, description="viz_kind, visu_type or 'code'")
    status: Literal["lead", "kept", "folded", "dropped", "card", "table", "text"] = "kept"
    section: str | None = None
    # The data, from file to column.
    files: list[str] = Field(default_factory=list, description="Scan patterns or paths read")
    recipe: str | None = None
    tool: str | None = None
    collection: str | None = None
    columns: list[str] = Field(default_factory=list)
    # The story.
    question: str = Field(default="", description="The question of its tab")
    form: str | None = Field(default=None, description="The reading it gives (RULES 21)")
    interest: str = Field(default="", description="Why it is on the dashboard")
    alternatives: list[str] = Field(default_factory=list, description="What was set aside")
    marks: list[FicheMark] = Field(default_factory=list)
    checks: list[FicheCheck] = Field(default_factory=list)
    decided: FicheDecision | None = None
    decisions: list[Decision] = Field(default_factory=list)

    def ai_source(self) -> dict[str, Any]:
        """The fiche as the component's ``ai_source`` carries it.

        Its decisions stay in the run trace: the dashboard YAML a person edits
        keeps the story, not the log.
        """
        fiche = self.model_dump(mode="json", exclude_defaults=True, exclude={"decisions"})
        return {"flow": "compose", "fiche": fiche}
