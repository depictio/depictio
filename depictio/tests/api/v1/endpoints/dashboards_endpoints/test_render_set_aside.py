"""A figure set aside during composition renders by its id, like a placed one."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from depictio.api.v1.endpoints.dashboards_endpoints.routes import _render_component


def _fig(index: str, title: str) -> dict:
    return {"index": index, "component_type": "figure", "title": title}


def test_a_set_aside_figure_renders_from_its_definition():
    dashboard = {
        "stored_metadata": [_fig("a", "placed")],
        "set_aside_metadata": [_fig("b", "aside")],
    }
    assert _render_component(dashboard, "b", "figure", None)["title"] == "aside"


def test_a_placed_figure_wins_over_a_set_aside_one_with_the_same_id():
    dashboard = {
        "stored_metadata": [_fig("a", "placed")],
        "set_aside_metadata": [_fig("a", "aside")],
    }
    assert _render_component(dashboard, "a", "figure", None)["title"] == "placed"


def test_an_unknown_id_is_still_404():
    dashboard = {
        "stored_metadata": [_fig("a", "placed")],
        "set_aside_metadata": [_fig("b", "aside")],
    }
    with pytest.raises(HTTPException) as err:
        _render_component(dashboard, "c", "figure", None)
    assert err.value.status_code == 404


def test_a_before_revision_figure_renders_from_its_definition():
    dashboard = {
        "stored_metadata": [_fig("a", "placed")],
        "before_revision_metadata": [_fig("a--before", "earlier")],
    }
    assert _render_component(dashboard, "a--before", "figure", None)["title"] == "earlier"
    assert _render_component(dashboard, "a", "figure", None)["title"] == "placed"
