"""Tab planning: the LLM proposes, the rules check, Jev arbitrates (all fakes, no network)."""

from __future__ import annotations

import json

import pytest

from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.ai_endpoints import decide, llm_client, tab_planner
from depictio.models.dashboard_rules.tab_plan import (
    PlanCollection,
    StageTab,
    TabPlanRequest,
)
from depictio.models.models.run_trace import StepRecord


def collection(tag: str, stage: str = "other") -> PlanCollection:
    return PlanCollection(
        tag=tag,
        tool="tool",
        stage=stage,
        name=tag,
        description=f"{tag} output",
        columns=["sample", "value"],
        n_rows=10,
        figures=["Per sample (bar)", "Distribution (histogram)"],
    )


REQUEST = TabPlanRequest(
    run={"pipeline": "nf-core/oncoanalyser", "version": "3.0.0", "n_samples": 4},
    collections=[collection(t) for t in ("fastqc", "purple", "linx", "sage")],
    stage_layout=[
        StageTab(title="Quality control", collections=["fastqc"]),
        StageTab(title="Variants", collections=["purple", "linx", "sage"]),
    ],
)


def tab(title, tags, group="Genome", icon="mdi:dna"):
    return {
        "title": title,
        "question": f"What does {title.lower()} show?",
        "icon": icon,
        "group": group,
        "collections": tags,
        "why": "Read it to decide.",
    }


def plan(ambiguous=None):
    return {
        "tabs": [
            tab("Sequencing QC", ["fastqc"], "Data & QC", "mdi:quality-high"),
            tab("Copy number", ["purple"]),
            tab("Structural variants", ["linx"]),
            tab("Small variants", ["sage"], "Variants"),
        ],
        "ambiguous": ambiguous or [],
    }


class FakeLLM:
    """Answers each call with the next payload (the last one repeats); keeps the prompts."""

    def __init__(self, *payloads):
        self.payloads, self.calls = list(payloads), []

    def __call__(self, messages, model):
        self.calls.append(messages)
        payload = self.payloads[min(len(self.calls), len(self.payloads)) - 1]
        content = payload if isinstance(payload, str) else json.dumps(payload)
        usage = llm_client.CompletionUsage(10, 10, 20, 0.001)
        return llm_client.Completion(content=content, usage=usage, cached=False)


def run(fake, request=REQUEST):
    return tab_planner.plan_tabs(request, complete=fake)


@pytest.fixture(autouse=True)
def jev_off(monkeypatch):
    monkeypatch.setattr(settings.ai, "jev_enabled", False)


@pytest.fixture
def jev(monkeypatch):
    """Jev picks the option containing ``answer['pick']`` at ``answer['confidence']`` for a
    placement; for the plan against the stage layout, ``answer['duel']`` at
    ``answer['duel_confidence']``."""
    monkeypatch.setattr(decide, "jev_enabled", lambda: True)
    answer = {
        "pick": "Small variants",
        "confidence": 0.95,
        "duel": "question plan",
        "duel_confidence": 0.95,
    }
    asked = []

    def ask(state, question):
        asked.append((state, question))
        values = [c["value"] for c in question["choices"]]
        if "question plan" in values:
            choice, confidence = answer["duel"], answer["duel_confidence"]
        else:
            choice = next(v for v in values if answer["pick"] in v)
            confidence = answer["confidence"]
        return {"answers": [{"choice": choice, "confidence": confidence}]}

    monkeypatch.setattr(decide, "_ask_jev", ask)
    answer["asked"] = asked
    return answer


def test_a_valid_plan_is_kept_and_decided_by_the_llm():
    fake = FakeLLM(plan())
    out = run(fake)
    assert out.decided_by == "llm" and out.errors == []
    assert [t.title for t in out.plan.tabs] == [
        "Sequencing QC",
        "Copy number",
        "Structural variants",
        "Small variants",
    ]
    assert len(fake.calls) == 1
    system, user = (m["content"] for m in fake.calls[0])
    assert "never after a tool, a file or a pipeline stage" in system
    assert "\u2014" not in system and "\u2013" not in system
    assert "purple" in user and "mdi:quality-high" in user


def test_the_planner_is_blind_to_any_layout():
    """Neither the stage layout nor example titles reach the model: the plan is drawn
    from the collections alone."""
    fake = FakeLLM(plan())
    run(fake)
    system, user = (m["content"] for m in fake.calls[0])
    assert "Stage layout" not in user and "Variants:" not in user
    assert "stage other" not in user
    for title in ("Tumor profile", "Copy number", "Drivers", "Sample space", "Sequencing QC"):
        assert title not in system


def test_the_trace_step_is_a_tab_plan_record():
    out = run(FakeLLM(plan()))
    step = StepRecord.model_validate(out.trace_step)
    assert step.step == "tab_plan"
    assert step.summary == "4 tabs planned by question"
    assert [c.agent for c in step.calls] == ["llm"]
    assert any(d.step == "tabs" and d.by == "llm" for d in step.decisions)


def test_a_repair_turn_fixes_an_invalid_first_answer():
    bad = plan()
    bad["tabs"][1]["title"] = "Variants"
    fake = FakeLLM(bad, plan())
    out = run(fake)
    assert out.decided_by == "llm" and out.plan is not None
    assert len(fake.calls) == 2
    repair = fake.calls[1]
    assert [m["role"] for m in repair] == ["system", "user", "assistant", "user"]
    assert "names a pipeline stage" in repair[-1]["content"]
    assert "Fix these and answer the whole plan again" in repair[-1]["content"]
    step = StepRecord.model_validate(out.trace_step)
    assert [c.outcome for c in step.calls] == ["rejected", "kept"]


def test_a_plan_that_stays_invalid_keeps_the_stage_layout():
    bad = plan()
    bad["tabs"][1]["title"] = "Variants"
    out = run(FakeLLM(bad))
    assert out.plan is None and out.decided_by == "rule"
    assert any("names a pipeline stage" in e for e in out.errors)
    assert out.reason.startswith("no valid plan")
    step = StepRecord.model_validate(out.trace_step)
    assert step.summary.startswith("plan refused: ") and step.summary.endswith("stage layout kept")


def test_no_json_gives_no_plan():
    out = run(FakeLLM("sorry, no plan"))
    assert out.plan is None and out.decided_by == "rule" and out.errors


def test_an_llm_error_gives_no_plan():
    def boom(messages, model):
        raise RuntimeError("down")

    out = tab_planner.plan_tabs(REQUEST, complete=boom)
    assert out.plan is None and out.decided_by == "rule"
    step = StepRecord.model_validate(out.trace_step)
    assert all(c.outcome == "failed" for c in step.calls)


def test_an_unreadable_shape_is_repaired():
    fake = FakeLLM({"tabs": "nope"}, plan())
    out = run(fake)
    assert out.plan is not None and len(fake.calls) == 2


def test_a_confident_jev_places_an_ambiguous_collection(jev):
    ambiguous = [{"collection": "purple", "options": ["Copy number", "Small variants"]}]
    first = plan(ambiguous)
    first["tabs"][3]["collections"] = ["sage", "linx"]
    first["tabs"][2]["collections"] = ["extra"]
    # purple sits in Copy number with a companion so the move leaves that tab non-empty
    first["tabs"][1]["collections"] = ["purple", "extra2"]
    request = REQUEST.model_copy(
        update={"collections": [*REQUEST.collections, collection("extra"), collection("extra2")]}
    )
    out = run(FakeLLM(first), request)
    assert out.placed_by_jev == {"purple": "Small variants"}
    assert "purple" in next(t for t in out.plan.tabs if t.title == "Small variants").collections
    assert "purple" not in next(t for t in out.plan.tabs if t.title == "Copy number").collections
    assert out.plan.ambiguous == []
    step = StepRecord.model_validate(out.trace_step)
    assert "1 collection placed by Jev" in step.summary
    state, question = jev["asked"][0]
    assert "purple" in state
    assert all("description" in c for c in question["choices"])


def test_an_unsure_jev_leaves_the_placement(jev):
    jev["confidence"] = 0.3
    ambiguous = [{"collection": "linx", "options": ["Structural variants", "Small variants"]}]
    first = plan(ambiguous)
    first["tabs"][3]["collections"] = ["sage", "extra"]
    request = REQUEST.model_copy(
        update={"collections": [*REQUEST.collections, collection("extra")]}
    )
    out = run(FakeLLM(first), request)
    assert out.placed_by_jev == {}
    assert "linx" in next(t for t in out.plan.tabs if t.title == "Structural variants").collections


def test_a_confident_stage_layout_duel_drops_the_plan(jev):
    jev["duel"] = "stage layout"
    out = run(FakeLLM(plan()))
    assert out.plan is None and out.decided_by == "jev"
    assert out.confidence == pytest.approx(0.95)
    step = StepRecord.model_validate(out.trace_step)
    assert step.step == "tab_plan" and step.summary.startswith("stage layout kept")
    duel = next(c for c in step.calls if c.agent == "jev")
    assert duel.confidence == pytest.approx(0.95)
    state, _ = next(a for a in jev["asked"] if "Question plan" in a[0])
    assert "Stage layout" in state and "Quality control" in state


def test_a_confident_question_plan_duel_is_decided_by_jev(jev):
    out = run(FakeLLM(plan()))
    assert out.plan is not None and out.decided_by == "jev"
    assert out.confidence == pytest.approx(0.95)


def test_an_unsure_duel_leaves_the_llms_plan(jev):
    jev["duel"], jev["duel_confidence"] = "stage layout", 0.4
    out = run(FakeLLM(plan()))
    assert out.plan is not None and out.decided_by == "llm" and out.confidence is None


def test_no_duel_without_a_stage_layout(jev):
    request = REQUEST.model_copy(update={"stage_layout": []})
    out = run(FakeLLM(plan()), request)
    assert out.decided_by == "llm" and jev["asked"] == []


def big_request():
    return TabPlanRequest(collections=[collection(f"c{i}") for i in range(30)])


def system_of(request):
    return tab_planner._messages(request)[0]["content"]


def test_the_prompt_states_the_small_limits_and_the_tab_scale():
    system = system_of(REQUEST)
    assert "one to 2 analysis groups (at most 2)" in system
    assert "at most 5 tabs, and the whole plan at most 12" in system
    assert "3 to 6 collections that draw figures" in system
    assert "never a tab of a single figure" in system
    assert "large run" not in system
    assert "Do not merge distinct questions" in system


def test_the_prompt_widens_the_limits_for_a_large_run():
    system = system_of(big_request())
    assert "one to 3 analysis groups (at most 3)" in system
    assert "at most 6 tabs, and the whole plan at most 20" in system
    assert "usually takes 8 to 14 tabs" in system
    assert "\u2014" not in system and "\u2013" not in system


def test_the_prompt_names_no_pipeline_or_template_title():
    system = system_of(big_request()).lower()
    for word in ("sarek", "rnaseq", "oncoanalyser", "nf-core", "chipseq", "ampliseq"):
        assert word not in system
