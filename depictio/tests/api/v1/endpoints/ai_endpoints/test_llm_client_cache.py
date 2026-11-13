"""The completion cache keeps only answers worth replaying."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from depictio.api.v1.endpoints.ai_endpoints import llm_client


def _response(content: str, finish_reason: str = "stop"):
    message = SimpleNamespace(content=content)
    usage = SimpleNamespace(prompt_tokens=5, completion_tokens=16000, total_tokens=16005)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish_reason)], usage=usage
    )


@pytest.fixture
def litellm(monkeypatch):
    answers: list = []
    calls: list = []

    def completion(**kwargs):
        calls.append(kwargs)
        return answers.pop(0)

    monkeypatch.setattr(llm_client, "_litellm", lambda: SimpleNamespace(completion=completion))
    monkeypatch.setattr(llm_client, "_cache", type(llm_client._cache)())
    return answers, calls


MESSAGES = [{"role": "user", "content": "fill the slots"}]


def test_a_full_answer_is_replayed_from_the_cache(litellm):
    answers, calls = litellm
    answers.append(_response('{"a": 1}'))
    llm_client.completion_with_usage(MESSAGES, model="m")
    second = llm_client.completion_with_usage(MESSAGES, model="m")
    assert len(calls) == 1 and second.cached


@pytest.mark.parametrize(
    "first",
    [_response(""), _response("   "), _response('{"a": ', finish_reason="length")],
    ids=["empty", "blank", "cut-at-max-tokens"],
)
def test_an_empty_or_truncated_answer_is_not_cached(litellm, first):
    """A reasoning model can spend every token thinking; the retry must ask again."""
    answers, calls = litellm
    answers.extend([first, _response('{"a": 1}')])
    llm_client.completion_with_usage(MESSAGES, model="m")
    second = llm_client.completion_with_usage(MESSAGES, model="m")
    assert len(calls) == 2 and not second.cached and second.content == '{"a": 1}'


def test_parse_json_reads_the_object_when_prose_follows_or_precedes_it():
    from depictio.api.v1.endpoints.ai_endpoints.llm_client import parse_json

    assert parse_json('{"a": 1}\n\nWait: all tabs meet the minimum.') == {"a": 1}
    assert parse_json('Here is the plan:\n```json\n{"a": [1, 2]}\n```') == {"a": [1, 2]}
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
