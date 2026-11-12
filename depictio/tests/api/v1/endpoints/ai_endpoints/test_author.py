"""Filling a template skeleton: the AI writes content into slots, never layout."""

from __future__ import annotations

import json

import pytest
import yaml

from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.ai_endpoints import author, decide, llm_client
from depictio.models.dashboard_rules.slots import Slot, SlotSet

DOC = {
    "main_dashboard": {
        "title": "nf-core/bacass",
        "main_tab_name": "Overview",
        "components": [
            {
                "component_type": "text",
                "tag": "overview-findings",
                "values": {"n50": {"dc": "quast", "column": "n50", "aggregation": "median"}},
                "body": "- **{{n50}}** median N50 [Quality control](tab:Quality control)",
            },
            {
                "component_type": "card",
                "tag": "kf-1",
                "section": "Key figures",
                "column_name": "n_contigs",
                "aggregation": "median",
                "display": {"icon_color": "gray.6"},
                "layout": {"x": 0, "y": 0, "w": 2, "h": 2},
            },
        ],
    },
    "tabs": [{"title": "Quality control", "subtitle": "Quality control", "components": []}],
}

CANDIDATES = [
    {"column_name": "n_contigs", "aggregation": "median", "data_collection_tag": "quast"},
    {"column_name": "n50", "aggregation": "median", "data_collection_tag": "quast"},
]

SLOTS = SlotSet(
    slots=[
        Slot(
            id="overview.key_figures.1",
            kind="card",
            tab="nf-core/bacass",
            tag="kf-1",
            field=".",
            default=CANDIDATES[0],
            purpose="The first key figure",
            candidates=CANDIDATES,
        ),
        Slot(
            id="overview.findings",
            kind="text",
            tab="nf-core/bacass",
            tag="overview-findings",
            field="body",
            default=DOC["main_dashboard"]["components"][0]["body"],
            purpose="The findings",
        ),
        Slot(
            id="tab.qc.subtitle",
            kind="short_text",
            tab="Quality control",
            field="subtitle",
            default="Quality control",
            purpose="The question the tab answers",
            max_chars=80,
        ),
    ]
)


class FakeLLM:
    def __init__(self, cards: dict, texts: dict):
        self.cards, self.texts, self.calls = cards, texts, []

    def __call__(self, messages, model):
        user = messages[-1]["content"]
        self.calls.append(user)
        payload = self.cards if "candidates" in user else self.texts.get(user.split("\n")[0], {})
        usage = llm_client.CompletionUsage(10, 10, 20, 0.001)
        return llm_client.Completion(content=json.dumps(payload), usage=usage, cached=False)


def run(fake, **kw):
    return author.author_template(yaml.safe_dump(DOC), SLOTS.to_yaml(), complete=fake, **kw)


@pytest.fixture(autouse=True)
def jev_off(monkeypatch):
    monkeypatch.setattr(settings.ai, "jev_enabled", False)


def test_slots_are_filled_and_layout_is_kept():
    fake = FakeLLM(
        cards={
            "overview.key_figures.1": {
                "choice": 1,
                "caption": "median, with its spread",
                "description": "Half the assembly sits in contigs this long.",
            }
        },
        texts={
            "Tab: nf-core/bacass": {
                "overview.findings": "- **{{n50}}** is the median N50 [Quality control](tab:Quality control)"
            },
            "Tab: Quality control": {"tab.qc.subtitle": "How contiguous is each assembly?"},
        },
    )
    out = run(fake)
    card = out.doc["main_dashboard"]["components"][1]
    assert card["column_name"] == "n50"
    assert card["layout"] == {"x": 0, "y": 0, "w": 2, "h": 2}
    assert card["display"]["icon_color"] == "gray.6"
    assert card["display"]["caption"] == "median, with its spread"
    assert out.doc["tabs"][0]["subtitle"] == "How contiguous is each assembly?"
    assert out.filled == 3 and out.kept == 0
    assert {d.by for d in out.log.decisions if d.step == "slot"} == {"llm"}
    assert out.cost_usd == pytest.approx(0.003)


@pytest.mark.parametrize(
    "bad,reason",
    [
        ("- **{{total}}** contigs", "placeholder"),
        ("- see [QC](tab:QC)", "does not exist"),
        ("N50 — good", "dash"),
        ("", "empty"),
    ],
)
def test_a_bad_text_keeps_the_default(bad, reason):
    fake = FakeLLM(cards={}, texts={"Tab: nf-core/bacass": {"overview.findings": bad}})
    out = run(fake, only=["overview.findings"])
    assert (
        out.doc["main_dashboard"]["components"][0]["body"]
        == DOC["main_dashboard"]["components"][0]["body"]
    )
    (decision,) = [d for d in out.log.decisions if d.subject == "overview.findings"]
    assert decision.by == "default" and (reason in decision.reason or bad == "")
    assert decision.needs_review


def test_jev_settles_the_card_choice(monkeypatch):
    monkeypatch.setattr(
        decide,
        "decide_choice",
        lambda state, criteria, options, **kw: decide.Decision(
            value=options[1], confidence=0.9, source="jev", probabilities={options[1]: 0.9}
        ),
    )
    fake = FakeLLM(
        cards={"overview.key_figures.1": {"choice": 0, "caption": "c", "description": "d"}},
        texts={},
    )
    out = run(fake, only=["overview.key_figures.1"])
    assert out.doc["main_dashboard"]["components"][1]["column_name"] == "n50"
    (decision,) = [d for d in out.log.decisions if d.subject == "overview.key_figures.1"]
    assert decision.by == "jev" and decision.confidence == 0.9
    caption = next(d for d in out.log.decisions if d.subject == "overview.key_figures.1.caption")
    assert caption.by == "llm" and caption.answer == "c"
    assert "choice fixed to 1" in fake.calls[0]


def test_a_failed_call_keeps_every_default():
    def broken(messages, model):
        raise RuntimeError("gateway down")

    out = run(broken)
    assert out.filled == 0 and out.kept == 3
    assert all(d.by == "default" for d in out.log.decisions if d.step == "slot")


def test_check_text_allows_params_and_legends():
    slot = SLOTS.get("overview.findings")
    assert slot is not None
    text = "{{param:genome}} {{legend:group}} {{n50}}"
    assert author.check_text(text, slot, DOC, {"Quality control"}) is None


def test_a_key_figures_own_caption_slot_is_left_to_the_card_pass():
    caption = Slot(
        id="overview.key_figures.1.caption",
        kind="short_text",
        tab="nf-core/bacass",
        tag="kf-1",
        field="display.caption",
        default="total",
    )
    slots = SlotSet(slots=[*SLOTS.slots, caption])
    fake = FakeLLM(cards={}, texts={})
    author.author_template(yaml.safe_dump(DOC), slots.to_yaml(), complete=fake)
    assert not any("overview.key_figures.1.caption" in call for call in fake.calls)


def test_an_unsure_jev_answer_is_not_a_decision_and_the_llm_chooses(monkeypatch):
    monkeypatch.setattr(
        decide,
        "decide_choice",
        lambda state, criteria, options, **kw: decide.Decision(
            value=options[0], confidence=0.4, source="jev", probabilities={options[0]: 0.4}
        ),
    )
    fake = FakeLLM(
        cards={"overview.key_figures.1": {"choice": 1, "caption": "c", "description": "d"}},
        texts={},
    )
    out = run(fake, only=["overview.key_figures.1"])
    assert out.doc["main_dashboard"]["components"][1]["column_name"] == "n50"
    # Below the floor Jev's pick is not used, so the only decision is the LLM's,
    # and it says why Jev's answer was set aside.
    (llm,) = [d for d in out.log.decisions if d.subject == "overview.key_figures.1"]
    assert llm.by == "llm"
    assert "unsure (0.40, below the 0.70 floor)" in llm.reason
    assert "choice fixed" not in fake.calls[0]


def test_the_skeletons_pick_is_always_the_first_candidate():
    slot = SLOTS.get("overview.key_figures.1")
    assert slot is not None
    other = slot.model_copy(update={"candidates": [CANDIDATES[1]]})
    assert author._with_default_first(other).candidates == [CANDIDATES[0], CANDIDATES[1]]


def test_two_key_figures_never_show_the_same_measure():
    import copy

    doc = copy.deepcopy(DOC)
    second = {**doc["main_dashboard"]["components"][1], "tag": "kf-2", "column_name": "gc"}
    doc["main_dashboard"]["components"].append(second)
    gc = {"column_name": "gc", "aggregation": "mean", "data_collection_tag": "quast"}
    slots = SlotSet(
        slots=[
            SLOTS.slots[0],
            Slot(
                id="overview.key_figures.2",
                kind="card",
                tab="nf-core/bacass",
                tag="kf-2",
                field=".",
                default=gc,
                candidates=[gc, CANDIDATES[1]],
            ),
        ]
    )
    pick_n50 = {"choice": 1, "caption": "c", "description": "d"}
    fake = FakeLLM(
        cards={"overview.key_figures.1": pick_n50, "overview.key_figures.2": pick_n50}, texts={}
    )
    out = author.author_template(yaml.safe_dump(doc), slots.to_yaml(), complete=fake)
    columns = [c.get("column_name") for c in out.doc["main_dashboard"]["components"][1:]]
    assert columns == ["n50", "gc"]
    assert any(
        d.step == "gate" and d.subject == "overview.key_figures.2" for d in out.log.decisions
    )


def test_a_text_that_breaks_a_rule_goes_back_to_the_default(monkeypatch):
    from types import SimpleNamespace

    calls = []

    def lint(doc):
        calls.append(doc)
        if len(calls) > 1:
            return []
        return [
            SimpleNamespace(
                severity="error", rule_id="prose.x", where="overview-findings", message="too long"
            )
        ]

    monkeypatch.setattr(author, "lint_dashboard", lint)
    fake = FakeLLM(
        cards={},
        texts={"Tab: nf-core/bacass": {"overview.findings": "- **{{n50}}** median N50"}},
    )
    out = run(fake, only=["overview.findings"])
    body = out.doc["main_dashboard"]["components"][0]["body"]
    assert body == DOC["main_dashboard"]["components"][0]["body"]
    assert out.filled == 0 and out.kept == 1 and out.lint_errors == []


def test_an_empty_answer_is_asked_once_more():
    answers = iter(["", json.dumps({"tab.qc.subtitle": "How contiguous is each assembly?"})])

    def flaky(messages, model):
        usage = llm_client.CompletionUsage(1, 1, 2, 0.0)
        return llm_client.Completion(content=next(answers), usage=usage, cached=False)

    out = run(flaky, only=["tab.qc.subtitle"])
    assert out.doc["tabs"][0]["subtitle"] == "How contiguous is each assembly?"


def test_an_unreadable_answer_keeps_its_tokens_and_cost_in_the_trace():
    """A call that thought until max_tokens was paid for; the trace says so."""
    answers = iter(["", json.dumps({"tab.qc.subtitle": "How contiguous is each assembly?"})])

    def flaky(messages, model):
        usage = llm_client.CompletionUsage(40, 16000, 16040, 0.05)
        return llm_client.Completion(content=next(answers), usage=usage, cached=False)

    out = run(flaky, only=["tab.qc.subtitle"])
    first, second = out.step.calls
    assert (first.attempt, first.outcome) == (1, "failed")
    assert first.tokens_out == 16000 and first.cost_usd == 0.05
    assert "no JSON" in first.reason
    assert (second.attempt, second.outcome) == (2, "kept")
    assert out.cost_usd == pytest.approx(0.10)


# ---------------------------------------------------------------------------
# The run trace's fill step: every agent call, what it wrote, what changed
# ---------------------------------------------------------------------------


def test_the_fill_step_records_each_llm_call_and_what_it_wrote():
    fake = FakeLLM(
        cards={"overview.key_figures.1": {"choice": 1, "caption": "c", "description": "d"}},
        texts={
            "Tab: nf-core/bacass": {
                "overview.findings": "- **{{n50}}** is the median N50 [Quality control](tab:Quality control)"
            },
            "Tab: Quality control": {"tab.qc.subtitle": "How contiguous is each assembly?"},
        },
    )
    step = run(fake).step
    assert step.step == "fill" and step.status == "ok"
    roles = [c.role for c in step.calls]
    assert roles[0] == "key figures" and "texts of Quality control" in roles
    cards = step.calls[0]
    assert cards.agent == "llm" and cards.outcome == "kept"
    assert cards.filled == [
        "overview.key_figures.1",
        "overview.key_figures.1.caption",
        "overview.key_figures.1.description",
    ]
    # Construction linkage: the components and the tabs each call wrote.
    assert cards.components == ["kf-1"] and cards.tabs == []
    texts = {c.role: c for c in step.calls if c.role.startswith("texts of")}
    assert texts["texts of nf-core/bacass"].components == ["overview-findings"]
    assert texts["texts of nf-core/bacass"].tabs == []
    assert texts["texts of Quality control"].components == []
    assert texts["texts of Quality control"].tabs == ["Quality control"]
    assert "[user]" in cards.prompt and cards.tokens_in == 10 and cards.cost_usd == 0.001
    diffs = {a.subject: a for a in step.artefacts}
    assert diffs["tab.qc.subtitle"].before == "Quality control"
    assert diffs["tab.qc.subtitle"].after == "How contiguous is each assembly?"
    assert step.outputs["filled"] == 3 and step.cost_usd() == pytest.approx(0.003)


def test_a_refused_text_marks_its_call_rejected_and_the_step_warns():
    fake = FakeLLM(cards={}, texts={"Tab: Quality control": {"tab.qc.subtitle": "x" * 200}})
    step = run(fake, only=["tab.qc.subtitle"]).step
    (call,) = step.calls
    assert call.outcome == "rejected" and "tab.qc.subtitle" in call.reason
    assert step.status == "warn" and not step.artefacts


def test_a_failed_call_is_traced_twice_with_its_error():
    def broken(messages, model):
        raise RuntimeError("gateway down")

    step = run(broken, only=["tab.qc.subtitle"]).step
    assert [(c.attempt, c.outcome) for c in step.calls] == [(1, "failed"), (2, "failed")]
    assert "gateway down" in step.calls[0].reason
    assert not next(c for c in step.checks if c.name == "every agent call answered").passed


def test_a_jev_call_is_traced_with_its_confidence(monkeypatch):
    monkeypatch.setattr(decide, "jev_enabled", lambda: True)
    monkeypatch.setattr(
        decide,
        "_ask_jev",
        lambda state, question: {
            "answers": [{"type": "choice", "probabilities": {"0": 0.2, "1": 0.8}}]
        },
    )

    def parse(payload, kind, options):
        return decide.Decision(
            value=options[1], confidence=0.8, source="jev", probabilities={options[1]: 0.8}
        )

    monkeypatch.setattr(decide, "parse_answer", parse)
    fake = FakeLLM(cards={"overview.key_figures.1": {"caption": "c", "description": "d"}}, texts={})
    step = run(fake, only=["overview.key_figures.1"]).step
    jev = next(c for c in step.calls if c.agent == "jev")
    assert jev.outcome == "kept" and jev.confidence == 0.8
    assert jev.role == "measure of overview.key_figures.1" and jev.filled == [jev.role[11:]]
    assert "Options:" in jev.prompt and "probabilities" in jev.response


def test_nothing_is_recorded_outside_a_recording():
    from depictio.api.v1.endpoints.ai_endpoints import agent_trace

    assert agent_trace.record(agent="llm", role="x") is None


def test_a_call_names_the_components_of_the_card_text_slots_it_wrote():
    caption = Slot(
        id="overview.key_figures.1.caption",
        kind="short_text",
        tab="nf-core/bacass",
        tag="kf-1",
        field="display.caption",
        default="total",
    )
    slots = SlotSet(slots=[*SLOTS.slots, caption])
    fake = FakeLLM(
        cards={"overview.key_figures.1": {"choice": 1, "caption": "c", "description": "d"}},
        texts={},
    )
    out = author.author_template(
        yaml.safe_dump(DOC), slots.to_yaml(), complete=fake, only=["overview.key_figures.1"]
    )
    (call,) = out.step.calls
    assert call.components == ["kf-1"]


def test_a_card_whose_slot_has_no_tag_takes_the_tag_its_default_carries():
    slot = Slot(
        id="k", kind="card", tab="T", field=".", default={"tag": "kf-9", "column_name": "a"}
    )
    plain = Slot(id="t", kind="short_text", tab="T", field="subtitle", default="x")
    from depictio.models.models.run_trace import AgentCall

    call = AgentCall.make(agent="llm", role="r", filled=["k", "t", "k"])
    author._link_calls([call], [slot, plain])
    assert call.components == ["kf-9"] and call.tabs == ["T"]


MEASURES = [
    {"column_name": "n_contigs", "aggregation": "median", "data_collection_tag": "quast"},
    {"column_name": "n50", "aggregation": "median", "data_collection_tag": "quast"},
    {"column_name": "gc", "aggregation": "mean", "data_collection_tag": "quast", "tool": "QUAST"},
    {
        "column_name": "l50",
        "aggregation": "max",
        "data_collection_tag": "quast",
        "description": "Contigs needed for half the assembly",
    },
]


def four_cards():
    import copy

    doc = copy.deepcopy(DOC)
    doc["main_dashboard"]["components"] = [
        {
            **DOC["main_dashboard"]["components"][1],
            "tag": f"kf-{i + 1}",
            "column_name": m["column_name"],
        }
        for i, m in enumerate(MEASURES)
    ]
    slots = SlotSet(
        slots=[
            Slot(
                id=f"overview.key_figures.{i + 1}",
                kind="card",
                tab="nf-core/bacass",
                tag=f"kf-{i + 1}",
                field=".",
                default=m,
                candidates=MEASURES,
            )
            for i, m in enumerate(MEASURES)
        ]
    )
    return doc, slots


def test_jev_is_asked_one_key_figure_at_a_time_without_the_measures_already_taken(monkeypatch):
    asked = []

    def last_option(state, criteria, options, **kw):
        asked.append({"state": state, "options": list(options), "descriptions": kw["descriptions"]})
        return decide.Decision(
            value=options[-1], confidence=0.95, source="jev", probabilities={options[-1]: 0.95}
        )

    monkeypatch.setattr(decide, "decide_choice", last_option)
    doc, slots = four_cards()
    fake = FakeLLM(cards={}, texts={})
    out = author.author_template(yaml.safe_dump(doc), slots.to_yaml(), complete=fake)
    columns = [c["column_name"] for c in out.doc["main_dashboard"]["components"]]
    assert len(set(columns)) == 4
    # Four, then three, then two candidates; the fourth key figure has one left: no question.
    assert [len(a["options"]) for a in asked] == [4, 3, 2]
    assert not any("already show" in a["state"] for a in asked[:1])
    assert "l50" in asked[1]["state"] and not any("l50" in o for o in asked[1]["options"])
    assert "l50" in asked[2]["state"] and "gc" in asked[2]["state"]
    assert not any("gc" in o or "l50" in o for o in asked[2]["options"])
    for question in asked:
        assert len(question["descriptions"]) == len(question["options"])
    first = asked[0]["descriptions"]
    assert "median of n_contigs" in first[0] and "from quast" in first[0]
    assert "QUAST / quast" in first[2] and "Contigs needed for half the assembly" in first[3]


def test_a_default_that_another_key_figure_took_is_replaced_by_a_measure_nobody_shows():
    doc, slots = four_cards()
    # Every answer points at a measure another key figure may already show.
    pick = {"choice": 1, "caption": "c", "description": "d"}
    fake = FakeLLM(cards={s.id: pick for s in slots.slots}, texts={})
    out = author.author_template(yaml.safe_dump(doc), slots.to_yaml(), complete=fake)
    columns = [c["column_name"] for c in out.doc["main_dashboard"]["components"]]
    assert len(set(columns)) == 4 and columns[0] == "n50"


def test_the_fill_step_names_the_models_and_endpoints_it_ran_on(monkeypatch):
    """The Construction tab says up front which configuration built the run."""
    monkeypatch.setattr(settings.ai, "api_base", "https://llm.example.org/v1")
    monkeypatch.setattr(settings.ai, "jev_model", "typesafe/jev-1.13")
    monkeypatch.setattr(settings.ai, "jev_url", "https://openrouter.ai/api/alpha/decisions")
    step = run(FakeLLM(cards={}, texts={}), only=["tab.qc.subtitle"]).step
    config = step.inputs["config"]
    assert config["llm_endpoint"] == "llm.example.org"
    assert config["llm_model"] == llm_client.model_for("prose")
    assert config["jev_model"] == "typesafe/jev-1.13"
    assert config["jev_endpoint"] == "openrouter.ai"
    assert config["jev_enabled"] is False and "jev_min_confidence" in config
    assert not any("key" in k for k in config)


def _intro_slot() -> Slot:
    from depictio.models.dashboard_rules.skeleton import TabInfo, ToolInfo, apply_child_chrome

    tab = {
        "title": "Quality control",
        "grid_sections": [{"name": "Reads", "description": "Reads per sample"}],
        # A section is named in the intro only when it holds something.
        "components": [{"tag": "reads", "component_type": "figure", "section": "Reads"}],
    }
    info = TabInfo("Quality control", stage="qc", tools=[ToolInfo("FastQC")])
    slots = apply_child_chrome(tab, info, lambda base: base)
    return next(s for s in slots if s.id.endswith(".intro"))


def test_the_text_prompt_asks_for_a_real_intro_and_for_no_invented_numbers():
    slot = _intro_slot()
    doc = {"tabs": [{"title": "Quality control", "components": []}]}
    system = author._text_messages("Quality control", [slot], doc, ["Quality control"], "")[0][
        "content"
    ]
    assert "4 to 6 short sentences" in system and "at most 3" in system
    for part in ("question", "method", "each open section", "what to check first"):
        assert part in system
    assert "no number, cut-off or threshold" in system
    assert "at most 3 sentences: the method" not in system  # the old three-sentence brief
    user = author._text_messages("Quality control", [slot], doc, [], "")[1]["content"]
    assert "at most 900 characters" in user and '"sections"' in user and "Reads" in user


def test_an_intro_of_nine_hundred_characters_fits_its_slot_and_a_longer_one_does_not():
    slot = _intro_slot()
    doc = {"tabs": [{"title": "Quality control", "components": [{"tag": slot.tag}]}]}
    tabs = {"Quality control"}
    sentence = "The reads are short. "
    fits = (sentence * 20).strip()
    assert slot.max_chars == 900 and len(fits) <= 900
    assert author.check_text(fits, slot, doc, tabs) is None
    assert "at most 900" in str(author.check_text(sentence * 50, slot, doc, tabs))
    assert author.check_text(slot.default, slot, doc, tabs) is None
