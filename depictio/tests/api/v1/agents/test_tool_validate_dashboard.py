"""validate_dashboard: the authoring rules as an agent tool."""

from __future__ import annotations

import asyncio

import pytest
import yaml

from depictio.api.v1.agents.registry import ToolError
from depictio.api.v1.agents.tools.dashboards import ValidateDashboardArgs, validate_dashboard

GOOD_AND_BAD = {
    "title": "Run overview",
    "components": [
        {
            "tag": "intro",
            "component_type": "text",
            "body": "Reads per sample — the first look.",
            "layout": {"x": 0, "y": 0, "w": 8, "h": 2},
        },
    ],
}


def _run(text: str) -> dict:
    return asyncio.run(validate_dashboard(None, ValidateDashboardArgs(yaml_text=text)))  # type: ignore[arg-type]


def test_returns_violations_and_a_repaired_copy():
    out = _run(yaml.safe_dump(GOOD_AND_BAD))
    assert set(out) == {"errors", "warnings", "violations", "fixes_applied", "repaired_yaml"}
    # The em dash is one of the fixes with a single right answer.
    assert out["fixes_applied"], out
    assert "—" not in (out["repaired_yaml"] or "")
    assert all(v["rule_id"] != "prose.no_em_dash" for v in out["violations"])


@pytest.mark.parametrize("text", ["a: [unclosed", "- just\n- a list\n"])
def test_refuses_what_is_not_a_dashboard(text):
    with pytest.raises(ToolError):
        _run(text)
