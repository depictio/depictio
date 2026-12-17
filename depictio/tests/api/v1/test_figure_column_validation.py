"""A figure whose config cannot be drawn says which parameter and column is wrong.

Seen on the workshop instance: a scatter whose ``size`` column held no value
failed with ``unsupported operand type(s) for /: 'NoneType' and 'int'``, and a
scatter whose ``symbol`` column is not in the data collection failed with
Plotly's own text, listing the *projected* frame as the columns to pick from.
Both reach the viewer as the error-figure annotation.
"""

import polars as pl
import pytest

from depictio.api.v1.services.figure.figure_builder import create_figure_from_data
from depictio.api.v1.services.figure.mantine_templates import ensure_mantine_templates


@pytest.fixture(autouse=True)
def _templates():
    ensure_mantine_templates()


def _error_text(fig) -> str:
    assert len(fig.data) == 0 or not any(len(t.x or []) for t in fig.data)
    return " ".join(str(a.text) for a in fig.layout.annotations)


def test_size_column_without_values_is_named():
    df = pl.DataFrame({"x": [1, 2, 3], "y": [1, 2, 3], "n": [None, None, None]}).cast(
        {"n": pl.Float64}
    )
    fig = create_figure_from_data(df, "scatter", {"x": "x", "y": "y", "size": "n"})
    text = _error_text(fig)
    assert "NoneType" not in text
    assert "'n'" in text and "size" in text


def test_size_with_no_rows_left_is_a_clear_message():
    df = pl.DataFrame(
        {"x": [], "y": [], "n": []}, schema={"x": pl.Int64, "y": pl.Int64, "n": pl.Float64}
    )
    fig = create_figure_from_data(df, "scatter", {"x": "x", "y": "y", "size": "n"})
    text = _error_text(fig)
    assert "NoneType" not in text
    assert "no rows" in text.lower()


def test_missing_symbol_column_names_parameter_and_column():
    df = pl.DataFrame({"p_value": [0.1, 0.2], "sum_of_squares": [1.0, 2.0]})
    fig = create_figure_from_data(
        df,
        "scatter",
        {"x": "p_value", "y": "sum_of_squares", "symbol": "sampleID"},
    )
    text = _error_text(fig)
    assert "'sampleID'" in text and "'symbol'" in text
    # The frame handed to px is projected to the referenced columns, so Plotly's
    # "Expected one of [...]" list is not the data collection's column list.
    assert "Expected one of" not in text
    assert "data_frame" not in text


def test_valid_columns_still_draw():
    df = pl.DataFrame({"x": [1, 2], "y": [3, 4], "g": ["a", "b"], "n": [1.0, 2.0]})
    fig = create_figure_from_data(df, "scatter", {"x": "x", "y": "y", "symbol": "g", "size": "n"})
    assert not fig.layout.annotations
    assert sum(len(t.x) for t in fig.data) == 2
