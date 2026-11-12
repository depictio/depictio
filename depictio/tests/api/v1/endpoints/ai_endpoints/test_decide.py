"""Typed decisions: rules first, Jev when enabled and confident, the caller's path otherwise."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.ai_endpoints import decide, llm_client
from depictio.models.models.users import ALL_TOKEN_SCOPES, MCP_UNSCOPED_SCOPES, effective_scopes


@pytest.fixture
def jev_on(monkeypatch):
    monkeypatch.setattr(settings.ai, "jev_enabled", True)
    monkeypatch.setattr(settings.ai, "jev_api_key", SecretStr("sk-test"))
    monkeypatch.setattr(settings.ai, "jev_min_confidence", 0.7)
    calls: list[dict] = []

    def answer(payload):
        def fake(state, question):
            calls.append({"state": state, "question": question})
            if isinstance(payload, Exception):
                raise payload
            return payload

        monkeypatch.setattr(decide, "_ask_jev", fake)

    answer.calls = calls  # type: ignore[attr-defined]
    return answer


class TestDisabled:
    def test_off_by_default_never_calls_out(self, monkeypatch):
        monkeypatch.setattr(settings.ai, "jev_enabled", False)
        monkeypatch.setattr(decide, "_ask_jev", lambda *a: pytest.fail("called Jev"))
        assert decide.decide_choice("s", "c", ["a", "b"]) is None
        assert decide.decide_condition("s", "c") is None

    def test_enabled_without_a_key_stays_off(self, monkeypatch):
        monkeypatch.setattr(settings.ai, "jev_enabled", True)
        monkeypatch.setattr(settings.ai, "jev_api_key", None)
        monkeypatch.setattr(settings.ai, "api_key", None)
        assert not decide.jev_enabled()


class TestChoice:
    def test_confident_answer_is_taken(self, jev_on):
        jev_on(
            {
                "answers": [
                    {"choice": "b", "confidence": 0.91, "probabilities": {"a": 0.09, "b": 0.91}}
                ]
            }
        )
        d = decide.decide_choice("state", "pick", ["a", "b"])
        assert d is not None and d.value == "b" and d.source == "jev"
        assert d.probabilities["b"] == pytest.approx(0.91)
        assert jev_on.calls[0]["question"] == {
            "type": "choice",
            "instructions": "pick",
            "choices": [{"value": "a"}, {"value": "b"}],
        }

    def test_low_confidence_falls_back(self, jev_on):
        jev_on({"answers": [{"choice": "a", "confidence": 0.4}]})
        assert decide.decide_choice("state", "pick", ["a", "b"]) is None

    def test_an_option_that_was_not_offered_is_refused(self, jev_on):
        jev_on({"answers": [{"choice": "z", "confidence": 0.99}]})
        assert decide.decide_choice("state", "pick", ["a", "b"]) is None

    def test_the_gateway_answer_shape(self, jev_on):
        # As jev-systemone answers through an OpenAI-compatible gateway.
        jev_on(
            {
                "model": "autotrust/JEV-27B-VL",
                "answers": [
                    {
                        "type": "choice",
                        "choice": "a",
                        "probabilities": [
                            {"value": "a", "probability": 0.83},
                            {"value": "b", "probability": 0.17},
                        ],
                        "confidence": 0.83,
                    }
                ],
            }
        )
        d = decide.decide_choice("state", "pick", ["a", "b"])
        assert d is not None and d.value == "a" and d.probabilities == {"a": 0.83, "b": 0.17}

    def test_index_answers_and_probability_only_answers(self, jev_on):
        jev_on({"answers": [{"choice": 1, "probabilities": {"a": 0.2, "b": 0.8}}]})
        d = decide.decide_choice("state", "pick", ["a", "b"])
        assert d is not None and d.value == "b" and d.confidence == pytest.approx(0.8)

    def test_errors_never_raise(self, jev_on):
        jev_on(RuntimeError("timeout"))
        assert decide.decide_choice("state", "pick", ["a", "b"]) is None

    def test_descriptions_travel_with_their_options(self, jev_on):
        jev_on({"answers": [{"choice": "b", "confidence": 0.9}]})
        decide.decide_choice("state", "pick", ["a", "b"], descriptions=["first", "second"])
        assert jev_on.calls[0]["question"]["choices"] == [
            {"value": "a", "description": "first"},
            {"value": "b", "description": "second"},
        ]

    def test_descriptions_of_the_wrong_length_are_ignored(self, jev_on):
        jev_on({"answers": [{"choice": "b", "confidence": 0.9}]})
        decide.decide_choice("state", "pick", ["a", "b"], descriptions=["only one"])
        assert jev_on.calls[0]["question"]["choices"] == [{"value": "a"}, {"value": "b"}]

    def test_a_single_option_is_a_rule(self, jev_on):
        jev_on({"answers": []})
        d = decide.decide_choice("state", "pick", ["only"])
        assert d is not None and d.source == "rule" and not jev_on.calls


class TestCondition:
    def test_probability_maps_to_a_boolean(self, jev_on):
        jev_on({"answers": [{"probability": 0.08}]})
        d = decide.decide_condition("state", "is it backed?")
        assert d is not None and d.value is False and d.confidence == pytest.approx(0.92)

    def test_uncertain_condition_falls_back(self, jev_on):
        jev_on({"answers": [{"probability": 0.55}]})
        assert decide.decide_condition("state", "is it backed?") is None


class TestModelTiers:
    def test_unset_tiers_use_the_default(self, monkeypatch):
        for name in ("plan_model", "prose_model", "fast_model", "agents_model"):
            monkeypatch.setattr(settings.ai, name, None)
        monkeypatch.setattr(settings.ai, "default_model", "m/default")
        assert {llm_client.model_for(t) for t in ("plan", "prose", "fast", "agents")} == {
            "m/default"
        }

    def test_tiers_and_the_legacy_agents_model(self, monkeypatch):
        monkeypatch.setattr(settings.ai, "default_model", "m/default")
        monkeypatch.setattr(settings.ai, "plan_model", "m/plan")
        monkeypatch.setattr(settings.ai, "prose_model", None)
        monkeypatch.setattr(settings.ai, "fast_model", "m/fast")
        monkeypatch.setattr(settings.ai, "agents_model", None)
        assert llm_client.model_for("plan") == "m/plan"
        assert llm_client.model_for("prose") == "m/plan"
        assert llm_client.model_for("fast") == "m/fast"
        assert llm_client.model_for("agents") == "m/plan"
        monkeypatch.setattr(settings.ai, "agents_model", "m/agents")
        assert llm_client.model_for("agents") == "m/agents"


class TestUnscopedTokens:
    def test_rest_keeps_full_access(self):
        assert effective_scopes(None) == ALL_TOKEN_SCOPES

    def test_mcp_reads_only(self):
        assert effective_scopes(None, unscoped=MCP_UNSCOPED_SCOPES) == frozenset({"read"})

    def test_explicit_scopes_are_unchanged_over_mcp(self):
        assert effective_scopes(["annotate"], unscoped=MCP_UNSCOPED_SCOPES) == frozenset(
            {"annotate", "read"}
        )


class TestWire:
    """OpenRouter's Decisions API and the OpenAI-style gateway (Refract) take different bodies."""

    CHOICE = {"type": "choice", "instructions": "pick", "choices": [{"value": "a"}, {"value": "b"}]}

    def test_openrouter_names_its_questions_and_puts_the_options_in_criteria(self, monkeypatch):
        monkeypatch.setattr(settings.ai, "jev_url", "https://openrouter.ai/api/alpha/decisions")
        monkeypatch.setattr(settings.ai, "jev_model", "typesafe/jev-1.13")
        body = decide._wire_body("the state", self.CHOICE)
        assert body == {
            "model": "typesafe/jev-1.13",
            "state": "the state",
            "questions": {
                "q": {"type": "choice", "instructions": "pick", "criteria": {"a": "a", "b": "b"}}
            },
        }

    def test_openrouter_asks_a_condition_as_noul(self, monkeypatch):
        monkeypatch.setattr(settings.ai, "jev_url", "https://openrouter.ai/api/alpha/decisions")
        body = decide._wire_body("s", {"type": "predicate", "instructions": "holds?"})
        assert body["questions"] == {"q": {"type": "noul", "instructions": "holds?"}}

    def test_a_gateway_keeps_the_list_body(self, monkeypatch):
        monkeypatch.setattr(settings.ai, "jev_url", "https://llm.example.org/v1/decisions")
        monkeypatch.setattr(settings.ai, "jev_model", "jev-systemone")
        body = decide._wire_body("s", self.CHOICE)
        assert body == {"model": "jev-systemone", "input": "s", "questions": [self.CHOICE]}

    def test_openrouter_takes_the_descriptions_as_the_criteria(self, monkeypatch):
        monkeypatch.setattr(settings.ai, "jev_url", "https://openrouter.ai/api/alpha/decisions")
        question = {
            "type": "choice",
            "instructions": "pick",
            "choices": [
                {"value": "a", "description": "the first"},
                {"value": "b"},
            ],
        }
        body = decide._wire_body("s", question)
        assert body["questions"]["q"]["criteria"] == {"a": "the first", "b": "b"}

    def test_a_gateway_body_ignores_the_descriptions(self, monkeypatch):
        monkeypatch.setattr(settings.ai, "jev_url", "https://llm.example.org/v1/decisions")
        monkeypatch.setattr(settings.ai, "jev_model", "jev-systemone")
        question = {**self.CHOICE, "choices": [{"value": "a", "description": "x"}, {"value": "b"}]}
        assert decide._wire_body("s", question) == {
            "model": "jev-systemone",
            "input": "s",
            "questions": [self.CHOICE],
        }

    def test_the_default_model_is_the_one_the_decisions_api_serves(self):
        from depictio.api.v1.configs.settings_models import AIConfig

        assert AIConfig.model_fields["jev_model"].default == "typesafe/jev-1.13"


class TestOpenRouterAnswers:
    def test_a_named_choice_answer(self):
        payload = {
            "model": "typesafe/jev-1.13-20260917",
            "answers": {
                "q": {
                    "type": "choice",
                    "choice": "b",
                    "probabilities": {"a": 0.01, "b": 0.99},
                    "confidence": 0.98,
                }
            },
        }
        d = decide.parse_answer(payload, "choice", ["a", "b"])
        assert d is not None and d.value == "b" and d.confidence == pytest.approx(0.98)
        assert d.probabilities == {"a": 0.01, "b": 0.99}

    def test_a_noul_answer_is_the_probability_of_true(self):
        d = decide.parse_answer(
            {"answers": {"q": {"type": "noul", "noul": 0.04}}}, "predicate", None
        )
        assert d is not None and d.value is False and d.confidence == pytest.approx(0.96)

    def test_a_refusal_is_no_decision(self):
        assert decide.parse_answer({"answers": {"q": {"type": "refusal"}}}, "choice", ["a"]) is None
