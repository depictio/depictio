"""A px trendline needs finite x/y (a -log10(0) is inf) and, for the windowed
kinds, an option px has no default for. Neither may turn the figure into an
error card."""

import polars as pl
import pytest

from depictio.api.v1.services.figure.figure_builder import (
    clean_px_kwargs,
    create_figure_from_data,
)
from depictio.api.v1.services.figure.mantine_templates import ensure_mantine_templates

pytest.importorskip("statsmodels")


@pytest.fixture(autouse=True)
def _templates():
    ensure_mantine_templates()


INF = float("inf")
# Two groups; a q-value of 0 gives -log10(q) = inf, as in the ancombc table.
DF = pl.DataFrame(
    {
        "lfc": [0.1, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 0.2, 0.9],
        "qval": [1.0, 1.2, 0.8, 1.9, 2.2, INF, 3.1, 2.7, 0.4, INF],
        "contrast": ["a"] * 5 + ["b"] * 5,
    }
)
BASE = {"x": "lfc", "y": "qval", "color": "contrast"}


def _errors(fig):
    return [a.text for a in fig.layout.annotations if "Error" in (a.text or "")]


def _lines(fig):
    return [t for t in fig.data if t.mode == "lines"]


@pytest.mark.parametrize("kind", ["ols", "lowess", "expanding", "rolling", "ewm"])
def test_trendline_survives_infinite_values(kind):
    fig = create_figure_from_data(DF, "scatter", {**BASE, "trendline": kind})
    assert _errors(fig) == []
    assert len(_lines(fig)) == 2


def test_rows_with_non_finite_values_leave_a_trendline_figure():
    fig = create_figure_from_data(DF, "scatter", {**BASE, "trendline": "lowess"})
    points = [t for t in fig.data if t.mode == "markers"]
    assert sum(len(t.x) for t in points) == 8


def test_no_trendline_keeps_every_row():
    fig = create_figure_from_data(DF, "scatter", BASE)
    assert sum(len(t.x) for t in fig.data) == 10


def test_explicit_trendline_options_are_kept():
    fig = create_figure_from_data(
        DF, "scatter", {**BASE, "trendline": "rolling", "trendline_options": {"window": 2}}
    )
    assert _errors(fig) == []


def test_trendline_options_typed_as_json_text_are_parsed():
    assert clean_px_kwargs({"trendline_options": '{"window": 3}'}) == {
        "trendline_options": {"window": 3}
    }
    fig = create_figure_from_data(
        DF, "scatter", {**BASE, "trendline": "rolling", "trendline_options": '{"window": 2}'}
    )
    assert _errors(fig) == []
