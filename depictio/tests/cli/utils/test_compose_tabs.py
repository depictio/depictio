"""The optional tab planner of the composer: its brief, and its plan laid out.

A fake planner stands in for ``POST /ai/plan-tabs``; no model and no server is
called. The run is the catalog conformance run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from depictio.cli.cli.utils.compose import ComposedTemplate, compose_template
from depictio.models.dashboard_rules.tab_plan import TabPlanRequest

REPO = Path(__file__).resolve().parents[4]
CONFORMANCE = REPO / "depictio" / "projects" / "init" / "catalog_conformance" / "run_1"


class Planner:
    """Records the request; answers with a plan built from it, or what it was given."""

    def __init__(self, answer: Any = "plan"):
        self.answer = answer
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: dict[str, Any]) -> dict[str, Any] | None:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer != "plan":
            return self.answer
        brief = TabPlanRequest.model_validate(request)
        tags = [c.tag for c in brief.collections]
        half = max(1, len(tags) // 2)
        return {
            "plan": {
                "tabs": [
                    {
                        "title": "Read depth",
                        "question": "Is every sample sequenced deeply enough?",
                        "icon": "mdi:layers-outline",
                        "group": "Data & QC",
                        "collections": tags[:half],
                    },
                    {
                        "title": "Findings",
                        "question": "What did the run find?",
                        "icon": "mdi:target",
                        "group": "Results",
                        "collections": tags[half:],
                    },
                ]
            },
            "decided_by": "llm",
            "reason": "tabs named by the question each answers",
            "trace_step": {"step": "tab_plan", "summary": "2 tabs planned by question"},
        }


def _compose(tmp_path: Path, planner) -> ComposedTemplate:
    result = compose_template(CONFORMANCE, out_dir=tmp_path, planner=planner)
    assert isinstance(result, ComposedTemplate)
    return result


def _dashboard(result: ComposedTemplate) -> dict:
    return yaml.safe_load((result.template_dir / "dashboards/composed.yaml").read_text())


def _tabs_decision(result: ComposedTemplate) -> dict:
    decisions = yaml.safe_load((result.template_dir / "decisions.yaml").read_text())
    items = decisions if isinstance(decisions, list) else decisions["decisions"]
    return next(d for d in items if d["step"] == "tabs")


@pytest.fixture(scope="module")
def baseline(tmp_path_factory) -> ComposedTemplate:
    return _compose(tmp_path_factory.mktemp("baseline"), None)


@pytest.fixture(scope="module")
def planned(tmp_path_factory):
    planner = Planner()
    return _compose(tmp_path_factory.mktemp("planned"), planner), planner


def test_the_brief_lists_every_collection_and_the_stage_layout(planned, baseline):
    _, planner = planned
    brief = TabPlanRequest.model_validate(planner.requests[0])
    stage_tags = {tag for tab in brief.stage_layout for tag in tab.collections}
    assert {c.tag for c in brief.collections} == stage_tags
    assert any(c.figures for c in brief.collections)
    # The stage layout as laid out before chartless tabs are dropped.
    titles = {t.title for t in brief.stage_layout}
    baseline_titles = {t["title"] for t in _dashboard(baseline)["tabs"]}
    assert baseline_titles - {"MultiQC", "Other data"} <= titles


def test_a_plan_replaces_the_stage_tabs(planned):
    result, _ = planned
    tabs = _dashboard(result)["tabs"]
    titles = [t["title"] for t in tabs]
    assert "Read depth" in titles and "Findings" in titles
    depth = next(t for t in tabs if t["title"] == "Read depth")
    assert depth["tab_icon"] == "mdi:layers-outline"
    assert depth["tab_group"] == "Data & QC"
    findings = next(t for t in tabs if t["title"] == "Findings")
    assert findings["tab_group"] == "Results"
    # Data & QC tabs come before the analysis group.
    assert titles.index("Read depth") < titles.index("Findings")


def test_the_tabs_decision_and_the_trace_name_the_planner(planned):
    result, _ = planned
    decision = _tabs_decision(result)
    assert decision["by"] == "llm"
    trace = yaml.safe_load((result.template_dir / "run_trace.yaml").read_text())
    assert any(s["step"] == "tab_plan" for s in trace["steps"])


@pytest.mark.parametrize(
    "answer",
    [
        RuntimeError("server off"),
        {"plan": None, "decided_by": "rule", "errors": ["tab 'Variants' names a pipeline stage"]},
        {
            "plan": None,
            "decided_by": "jev",
            "confidence": 0.9,
            "reason": "the stage layout reads better",
        },
    ],
)
def test_without_a_plan_the_stage_layout_stands(tmp_path, baseline, answer):
    result = _compose(tmp_path, Planner(answer))
    titles = [t["title"] for t in _dashboard(result)["tabs"]]
    assert titles == [t["title"] for t in _dashboard(baseline)["tabs"]]
    decision = _tabs_decision(result)
    assert decision["by"] in ("rule", "jev")
    assert decision["reason"].startswith("One tab per catalog stage")


def test_a_plan_that_drops_a_collection_is_not_used(tmp_path, baseline):
    planner = Planner()
    full = planner  # build a plan, then drop its last collection

    def partial(request):
        answer = full(request)
        answer["plan"]["tabs"][-1]["collections"] = answer["plan"]["tabs"][-1]["collections"][:-1]
        return answer

    result = _compose(tmp_path, partial)
    titles = [t["title"] for t in _dashboard(result)["tabs"]]
    assert titles == [t["title"] for t in _dashboard(baseline)["tabs"]]
    assert "leaves out" in _tabs_decision(result)["reason"]
