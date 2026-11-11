"""A run trace: steps in chain order, each with its checks and agent calls."""

from __future__ import annotations

import pytest

from depictio.models.models.decisions import Decision
from depictio.models.models.fiche import ComponentFiche
from depictio.models.models.run_trace import MAX_CALL_TEXT, AgentCall, RunTrace, StepRecord


def test_a_step_is_timed_and_warns_on_a_failed_check_or_a_rejected_call():
    trace = RunTrace()
    with trace.step("capture") as step:
        step.check("described", True)
    with trace.step("fill") as step:
        step.calls.append(AgentCall(agent="llm", role="texts", outcome="rejected"))
    assert [s.status for s in trace.steps] == ["ok", "warn"]
    assert all(s.duration_ms is not None for s in trace.steps)
    assert trace.status() == "warn"


def test_an_exception_fails_the_step_and_goes_on_up():
    trace = RunTrace()
    with pytest.raises(RuntimeError), trace.step("skeleton"):
        raise RuntimeError("no tab")
    (step,) = trace.steps
    assert step.status == "fail" and "no tab" in step.checks[0].detail
    assert trace.status() == "fail"


def test_a_step_made_elsewhere_takes_its_place_in_the_chain():
    trace = RunTrace(steps=[StepRecord(step="detect"), StepRecord(step="figures")])
    trace.add_step(StepRecord(step="fill"))
    trace.add_step(StepRecord(step="capture"))
    assert [s.step for s in trace.steps] == ["detect", "capture", "figures", "fill"]


def test_a_long_prompt_is_clipped_and_the_trace_round_trips():
    call = AgentCall.make(agent="jev", role="r", prompt="x" * (MAX_CALL_TEXT * 2), cost_usd=0.01)
    assert len(call.prompt) == MAX_CALL_TEXT and call.prompt.endswith("[... clipped]")
    decision = Decision(step="figure", subject="t", question="q", answer="lead", by="rule")
    trace = RunTrace(
        run={"pipeline": "nf-core/bacass"},
        steps=[StepRecord(step="fill", calls=[call], decisions=[decision])],
        fiches=[ComponentFiche(tag="t", tab="QC", component_type="figure", decisions=[decision])],
    )
    again = RunTrace.from_yaml(trace.to_yaml())
    assert again == trace
    assert again.cost_usd() == pytest.approx(0.01)
    assert again.decision_log().decisions == [decision]
    fiche = again.fiche("t")
    assert fiche is not None
    assert fiche.ai_source() == {
        "flow": "compose",
        "fiche": {"tag": "t", "tab": "QC", "component_type": "figure"},
    }
