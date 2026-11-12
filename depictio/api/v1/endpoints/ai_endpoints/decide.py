"""Typed decisions without prose: rules first, then a System One model, then the caller's fallback.

Several AI steps are choices, not writing: which collection a prompt is about,
which specialist topic breaks a tie, whether a drafted finding is backed by its
evidence. Sending them to the chat model costs a full completion and returns
free text to parse. ``decide`` answers them as typed decisions instead:

1. the caller's deterministic rule settles the clear cases (it never calls this
   module when the rule is enough);
2. Jev (TypeSafe's System One model, through OpenRouter's Decisions API) answers
   the ambiguous ones with a probability per option, when ``settings.ai.jev_enabled``;
3. otherwise, or below ``jev_min_confidence``, or on any error, ``None`` comes
   back and the caller keeps its own path (the LLM, or a rule-based default).

Jev is opt-in because the decision state (column names, collection tags, sample
names) leaves the server. Nothing here ever raises: a decision is an
optimisation, never a dependency.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from depictio.api.v1.configs.config import settings

logger = logging.getLogger(__name__)

DecisionSource = Literal["rule", "jev", "default"]

# Jev's state limit before it switches to a slower long-context mode; the
# decisions asked here stay far below it, so a larger state is truncated.
_MAX_STATE_CHARS = 30_000


@dataclass(frozen=True)
class Decision:
    """One answered question."""

    value: str | bool
    confidence: float
    source: DecisionSource
    probabilities: dict[str, float] = field(default_factory=dict)

    def describe(self) -> str:
        if self.source == "jev":
            return f"decided by Jev (confidence {self.confidence:.2f})"
        return f"decided by {self.source}"


def jev_enabled() -> bool:
    return bool(settings.ai.jev_enabled) and _jev_key() is not None


def _jev_key() -> str | None:
    if settings.ai.jev_api_key is not None:
        return settings.ai.jev_api_key.get_secret_value() or None
    # The server LLM key is reused only when it is an OpenRouter key.
    if settings.ai.api_key is not None and settings.ai.default_model.startswith("openrouter/"):
        return settings.ai.api_key.get_secret_value() or None
    return None


def _number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _probabilities(raw: Any) -> dict[str, float]:
    """``{value: p}`` from either a mapping or a ``[{value, probability}]`` list."""
    if isinstance(raw, dict):
        return {str(k): p for k, v in raw.items() if (p := _number(v)) is not None}
    if isinstance(raw, list):
        out: dict[str, float] = {}
        for item in raw:
            if isinstance(item, dict) and "value" in item:
                p = _number(item.get("probability"))
                if p is not None:
                    out[str(item["value"])] = p
        return out
    return {}


def parse_answer(payload: Any, kind: str, options: list[str] | None) -> Decision | None:
    """Read the first answer of a Decisions API response, leniently.

    The API is young: the reader takes ``choice`` / ``probability`` /
    ``confidence`` and the probabilities as a mapping or as a list of
    ``{value, probability}``, and refuses anything it cannot map onto the
    question.
    """
    if not isinstance(payload, dict):
        return None
    answers = payload.get("answers") or payload.get("decisions") or payload.get("results")
    if isinstance(answers, dict) and answers and all(isinstance(v, dict) for v in answers.values()):
        # OpenRouter names each answer after its question; one question is asked.
        answers = list(answers.values())
    if isinstance(answers, list) and answers:
        answer = answers[0]
    elif isinstance(payload.get("answer"), dict):
        answer = payload["answer"]
    else:
        answer = payload
    if not isinstance(answer, dict):
        return None

    probabilities = _probabilities(answer.get("probabilities") or answer.get("distribution"))

    if answer.get("type") == "refusal":
        return None
    if kind == "predicate":
        p = _number(answer.get("noul", answer.get("probability", answer.get("value"))))
        if p is None or not 0.0 <= p <= 1.0:
            return None
        return Decision(value=p >= 0.5, confidence=max(p, 1 - p), source="jev")

    choice = answer.get("choice", answer.get("selected", answer.get("value")))
    if isinstance(choice, int) and options and 0 <= choice < len(options):
        choice = options[choice]
    if not isinstance(choice, str) or (options and choice not in options):
        return None
    confidence = _number(answer.get("confidence"))
    if confidence is None:
        confidence = probabilities.get(choice)
    if confidence is None:
        return None
    return Decision(value=choice, confidence=confidence, source="jev", probabilities=probabilities)


def _wire_body(state: str, question: dict[str, Any]) -> dict[str, Any]:
    """The request body in the dialect of ``jev_url``.

    OpenRouter's Decisions API names each question and takes a choice's options
    as the keys of ``criteria`` (option -> description); a condition is a
    ``noul`` question. An OpenAI-style gateway (Refract's ``jev-systemone``)
    takes ``input`` and a list of questions with ``choices``.
    """
    state = state[:_MAX_STATE_CHARS]
    if "openrouter.ai" not in settings.ai.jev_url:
        # The gateway's dialect has no description per choice: only the values go.
        if any("description" in c for c in question.get("choices") or []):
            question = {
                **question,
                "choices": [{"value": c["value"]} for c in question["choices"]],
            }
        return {"model": settings.ai.jev_model, "input": state, "questions": [question]}
    asked: dict[str, Any] = {"instructions": question.get("instructions", "")}
    if question.get("type") == "predicate":
        asked["type"] = "noul"
    else:
        choices = question.get("choices") or []
        asked.update(
            type="choice",
            criteria={str(c["value"]): str(c.get("description") or c["value"]) for c in choices},
        )
    return {"model": settings.ai.jev_model, "state": state, "questions": {"q": asked}}


def _ask_jev(state: str, question: dict[str, Any]) -> Any:
    response = httpx.post(
        settings.ai.jev_url,
        headers={"Authorization": f"Bearer {_jev_key()}"},
        json=_wire_body(state, question),
        timeout=settings.ai.jev_timeout_s,
    )
    response.raise_for_status()
    return response.json()


def decide_choice(
    state: str,
    criteria: str,
    options: list[str],
    *,
    keep_unsure: bool = False,
    descriptions: list[str] | None = None,
) -> Decision | None:
    """Pick one of ``options`` for ``state``; ``None`` when undecided.

    ``keep_unsure`` returns an answer below ``jev_min_confidence`` too, for a
    caller that records it and hands the choice on. ``descriptions`` (one per
    option, same order) tell the decision model what each option is: the
    Decisions API reads them as the value of each criterion, a gateway ignores
    them. Blocking (call it through ``asyncio.to_thread`` from async code).
    """
    if not options or not jev_enabled():
        return None
    if len(options) == 1:
        return Decision(value=options[0], confidence=1.0, source="rule")
    if descriptions is not None and len(descriptions) != len(options):
        descriptions = None
    from depictio.api.v1.endpoints.ai_endpoints import agent_trace

    prompt = f"{state}\n\nQuestion: {criteria}\nOptions: " + " | ".join(options)
    if descriptions:
        prompt += "\n" + "\n".join(
            f"- {o}: {d}" for o, d in zip(options, descriptions, strict=True)
        )
    choices: list[dict[str, str]] = [{"value": option} for option in options]
    for choice, description in zip(choices, descriptions or [], strict=False):
        if description:
            choice["description"] = description
    start = time.perf_counter()
    try:
        payload = _ask_jev(
            state,
            {
                "type": "choice",
                "instructions": criteria,
                "choices": choices,
            },
        )
    except Exception as exc:  # noqa: BLE001, a decision is never a dependency
        logger.warning(f"decide: Jev choice failed, falling back: {exc}")
        agent_trace.record(
            agent="jev",
            model=str(settings.ai.jev_model),
            role=criteria,
            prompt=prompt,
            outcome="failed",
            reason=f"{type(exc).__name__}: {exc}",
            duration_ms=int((time.perf_counter() - start) * 1000),
        )
        return None
    decision = parse_answer(payload, "choice", options)
    sure = decision is not None and decision.confidence >= settings.ai.jev_min_confidence
    agent_trace.record(
        agent="jev",
        model=str(settings.ai.jev_model),
        role=criteria,
        prompt=prompt,
        response=json.dumps(payload, ensure_ascii=False, default=str),
        outcome="kept" if sure else ("unsure" if decision is not None else "failed"),
        reason=(
            ""
            if sure
            else "below the confidence floor; the LLM chooses"
            if decision is not None
            else "no readable choice in the answer"
        ),
        confidence=decision.confidence if decision is not None else None,
        duration_ms=int((time.perf_counter() - start) * 1000),
    )
    if decision is None or (not keep_unsure and not sure):
        return None
    return decision


def decide_condition(state: str, criteria: str) -> Decision | None:
    """Does ``criteria`` hold for ``state``? ``None`` when undecided."""
    if not jev_enabled():
        return None
    try:
        payload = _ask_jev(state, {"type": "predicate", "instructions": criteria})
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"decide: Jev condition failed, falling back: {exc}")
        return None
    decision = parse_answer(payload, "predicate", None)
    if decision is None or decision.confidence < settings.ai.jev_min_confidence:
        return None
    return decision
