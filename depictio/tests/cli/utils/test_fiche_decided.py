"""Who decided each tile: ``decided`` of a fiche, from the whole run trace."""

from __future__ import annotations

from depictio.cli.cli.utils.compose_trace import assign_decided, attach_fiches, tile_decisions
from depictio.models.models.decisions import Decision
from depictio.models.models.fiche import ComponentFiche
from depictio.models.models.run_trace import AgentCall, StepRecord


def _fiche(tag: str, ctype: str = "figure") -> ComponentFiche:
    return ComponentFiche(tag=tag, tab="QC", component_type=ctype)


def _trace() -> tuple[list[ComponentFiche], list[StepRecord]]:
    fiches = [
        _fiche("by_rule"),
        _fiche("by_llm"),
        _fiche("by_jev"),
        _fiche("intro", "text"),
    ]
    figures = StepRecord(
        step="figures",
        decisions=[
            Decision(
                step="figure",
                subject="by_rule",
                question="q",
                answer="lead",
                by="rule",
                reason="the only per-sample verdict",
            ),
            Decision(step="figure", subject="by_jev", question="q", answer="lead", by="rule"),
        ],
    )
    design = StepRecord(
        step="figure_design",
        inputs={"config": {"jev_min_confidence": 0.75}},
        decisions=[
            Decision(
                step="figure",
                subject="by_llm",
                question="keep it?",
                answer="kept",
                by="llm",
                model="openrouter/anthropic/claude-sonnet-5.5",
                reason="answers the question",
            ),
            Decision(
                step="figure",
                subject="by_jev",
                question="which first?",
                answer="volcano",
                by="jev",
                model="typesafe/jev-1.13",
                confidence=0.81,
                options=["a", "b", "c", "d", "e"],
                reason="the clearest",
            ),
        ],
        calls=[
            AgentCall(agent="llm", model="claude-sonnet-5-5", role="design", components=["by_jev"])
        ],
    )
    fill = StepRecord(
        step="fill",
        calls=[
            AgentCall(
                agent="llm",
                model="openrouter/anthropic/claude-sonnet-5.5",
                role="texts",
                components=["intro"],
            )
        ],
    )
    return fiches, [figures, design, fill]


def test_a_tile_nobody_but_the_rules_touched_is_placed_by_rule():
    fiches, steps = _trace()
    got = tile_decisions(steps, fiches)["by_rule"]
    assert (got.by, got.what, got.reason) == ("rule", "placed", "the only per-sample verdict")


def test_an_llm_proposal_is_proposed_by_the_llm():
    fiches, steps = _trace()
    got = tile_decisions(steps, fiches)["by_llm"]
    assert (got.by, got.what) == ("llm", "proposed")
    assert got.model == "openrouter/anthropic/claude-sonnet-5.5"


def test_jev_beats_the_llm_proposal_and_a_rule_and_carries_its_floor_and_options():
    fiches, steps = _trace()
    got = tile_decisions(steps, fiches)["by_jev"]
    assert (got.by, got.what, got.model) == ("jev", "chosen", "typesafe/jev-1.13")
    assert (got.confidence, got.floor, got.options) == (0.81, 0.75, 5)


def test_jev_wins_whatever_the_order_of_the_steps():
    fiches, steps = _trace()
    design = steps[1]
    design.decisions.reverse()
    design.calls = []
    assert tile_decisions(steps, fiches)["by_jev"].by == "jev"


def test_the_floor_defaults_to_0_7_without_a_config():
    fiches, steps = _trace()
    steps[1].inputs = {}
    assert tile_decisions(steps, fiches)["by_jev"].floor == 0.7


def test_a_text_the_fill_step_wrote_is_texts_by_the_llm():
    fiches, steps = _trace()
    got = tile_decisions(steps, fiches)["intro"]
    assert (got.by, got.what) == ("llm", "texts")


def test_a_rejected_call_does_not_credit_the_model():
    fiches, steps = _trace()
    steps[2].calls[0].outcome = "rejected"
    assert "intro" not in tile_decisions(steps, fiches)


def test_a_slot_id_resolves_through_the_tab_text_path():
    fiches = [_fiche("intro", "text")]
    step = StepRecord(
        step="fill",
        decisions=[
            Decision(step="slot", subject="tab.qc.intro.body", question="q", answer="a", by="llm")
        ],
    )
    assert tile_decisions([step], fiches)["intro"].what == "texts"


def test_assign_decided_gives_every_fiche_a_decision_and_attach_stamps_ai_source():
    fiches, steps = _trace()
    documents = [{"components": [{"tag": t.tag} for t in fiches] + [{"tag": "stray"}]}]
    attach_fiches(documents, fiches, steps)
    by_tag = {c["tag"]: c for c in documents[0]["components"]}
    assert by_tag["by_rule"]["ai_source"]["fiche"]["decided"]["by"] == "rule"
    assert by_tag["by_jev"]["ai_source"]["fiche"]["decided"]["by"] == "jev"
    assert by_tag["by_jev"]["ai_source"]["fiche"]["decided"]["floor"] == 0.75
    assert "ai_source" not in by_tag["stray"]
    assert all(f.decided is not None for f in fiches)


def test_attach_without_steps_leaves_decided_alone():
    fiches, _ = _trace()
    documents = [{"components": [{"tag": "by_rule"}]}]
    attach_fiches(documents, fiches)
    assert "decided" not in documents[0]["components"][0]["ai_source"]["fiche"]
    assign_decided(fiches, [])
    assert fiches[0].decided is not None and fiches[0].decided.by == "rule"
