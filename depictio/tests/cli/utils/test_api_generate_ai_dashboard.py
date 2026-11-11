"""`depictio ingest --ai`: reading the server's generation stream."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from depictio.cli.cli.utils import api_calls


def test_parse_sse_pairs_each_event_with_its_data():
    lines = [
        "event: plan",
        'data: {"sections": 3}',
        "",
        "event: dashboard",
        'data: {"dashboard_id": "abc"}',
        "",
        "data: not json",
    ]
    assert api_calls.parse_sse(lines) == [
        ("plan", {"sections": 3}),
        ("dashboard", {"dashboard_id": "abc"}),
        ("message", {"raw": "data: not json"}),
    ]


def _fake_stream(monkeypatch, status: int, lines: list[str]):
    response = SimpleNamespace(
        status_code=status, text="refused", read=lambda: None, iter_lines=lambda: iter(lines)
    )

    @contextmanager
    def stream(*_a, **_k):
        yield response

    monkeypatch.setattr(api_calls, "get_http_client", lambda: SimpleNamespace(stream=stream))
    monkeypatch.setattr(api_calls, "generate_api_headers", lambda _c: {})


CONFIG = SimpleNamespace(api_base_url="http://server")


def test_the_last_dashboard_event_wins(monkeypatch):
    _fake_stream(
        monkeypatch,
        200,
        [
            "event: warning",
            'data: {"message": "one tile dropped"}',
            "event: dashboard",
            'data: {"dashboard_id": "d1"}',
        ],
    )
    out = api_calls.api_generate_ai_dashboard(CONFIG, "p1")
    assert out == {"dashboard_id": "d1", "title": "", "warnings": ["one tile dropped"]}


def test_generation_off_says_how_to_turn_it_on(monkeypatch):
    _fake_stream(monkeypatch, 404, [])
    with pytest.raises(RuntimeError, match="DEPICTIO_AI_GENERATE_DASHBOARD_ENABLED"):
        api_calls.api_generate_ai_dashboard(CONFIG, "p1")


def test_a_stream_without_a_dashboard_reports_the_error(monkeypatch):
    _fake_stream(monkeypatch, 200, ["event: error", 'data: {"detail": "no key"}'])
    with pytest.raises(RuntimeError, match="no key"):
        api_calls.api_generate_ai_dashboard(CONFIG, "p1")
