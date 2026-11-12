"""Record every call an agent answers, for the run trace (``RunTrace``).

One place per kind of agent writes here: ``author._ask`` for the LLM and
``decide.decide_choice`` for the Jev decision model. Outside a
:func:`recording` block nothing is kept, so the other AI routes pay nothing.
A recording follows the call into ``asyncio.to_thread`` (contextvars are copied).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlparse

from depictio.models.models.run_trace import AgentCall

_calls: ContextVar[list[AgentCall] | None] = ContextVar("agent_calls", default=None)


@contextmanager
def recording() -> Iterator[list[AgentCall]]:
    calls: list[AgentCall] = []
    token = _calls.set(calls)
    try:
        yield calls
    finally:
        _calls.reset(token)


def record(**fields: Any) -> AgentCall | None:
    """Keep one call, when a recording is open; the prompt and answer are clipped."""
    calls = _calls.get()
    if calls is None:
        return None
    call = AgentCall.make(**fields)
    calls.append(call)
    return call


def last() -> AgentCall | None:
    calls = _calls.get()
    return calls[-1] if calls else None


def render_messages(messages: list[dict[str, Any]]) -> str:
    """A chat prompt as a reader would read it: each role, then its text."""
    parts = []
    for message in messages:
        content = message.get("content")
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        parts.append(f"[{message.get('role', '?')}]\n{content}")
    return "\n\n".join(parts)


def _host(url: str | None) -> str | None:
    return urlparse(url).hostname if url else None


def run_config(model: str) -> dict[str, Any]:
    """The models and endpoints a step ran on, never a key: the run's setup, for the trace."""
    from depictio.api.v1.configs.config import settings
    from depictio.api.v1.endpoints.ai_endpoints import decide

    endpoint = _host(settings.ai.api_base)
    if endpoint is None and model.startswith("openrouter/"):
        endpoint = "openrouter.ai"
    return {
        "llm_model": model,
        "llm_endpoint": endpoint or "provider default",
        "jev_enabled": decide.jev_enabled(),
        "jev_model": settings.ai.jev_model,
        "jev_endpoint": _host(settings.ai.jev_url),
        "jev_min_confidence": settings.ai.jev_min_confidence,
    }
