"""An ordered axis of a long-list heatmap (years, dates, numbers) keeps its order.

Clustering reorders by similarity, so a year axis clustered by default read
2019, 2018, 2021... The pivot lays an ordered axis out in its own order and the
task leaves it unclustered unless the author asked for the clustering.
"""

from __future__ import annotations

import polars as pl
import pytest

from depictio.api.v1.celery_tasks import _auto_cluster_flags
from depictio.api.v1.services.advanced_viz.heatmap_long import (
    natural_order,
    ordered_axis_keys,
    pivot_long_to_wide,
)


@pytest.mark.parametrize(
    "labels",
    [
        ["2019", "2018", "2021"],
        ["1.5", "10", "-2"],
        ["2024-03", "2023-12", "2024-01"],
        ["2024-03-31", "2023-12-01"],
    ],
)
def test_numbers_and_iso_dates_are_ordered_axes(labels: list[str]) -> None:
    assert ordered_axis_keys(labels) is not None


@pytest.mark.parametrize(
    "labels",
    [
        ["France", "Spain"],  # names
        ["2019", "Spain"],  # one label that is not a position
        ["2019", "2020-01"],  # a number next to a date
        ["2019"],  # one label has no order
        ["2024-13", "2024-01"],  # not a date
        [],
    ],
)
def test_other_axes_are_not_ordered(labels: list[str]) -> None:
    assert ordered_axis_keys(labels) is None


def test_natural_order_sorts_numerically_not_alphabetically() -> None:
    assert natural_order(["10", "9", "100"]) == ["9", "10", "100"]
    assert natural_order(["2024-03", "2023-12"]) == ["2023-12", "2024-03"]
    assert natural_order(["b", "a"]) == ["b", "a"]


def test_pivot_lays_years_out_in_order_whatever_the_lines_order() -> None:
    lines = pl.DataFrame(
        {
            "country": ["fr", "fr", "fr", "de", "de", "de"],
            "year": [2019, 2018, 2021, 2021, 2018, 2019],
            "rate": [0.2, 0.1, 0.3, 0.6, 0.4, 0.5],
        }
    )
    wide, cols = pivot_long_to_wide(
        lines, row_column="country", col_column="year", value_column="rate"
    )
    assert cols == ["2018", "2019", "2021"]
    assert wide.columns == ["country", "2018", "2019", "2021"]
    fr = wide.filter(pl.col("country") == "fr").row(0, named=True)
    assert (fr["2018"], fr["2019"], fr["2021"]) == (0.1, 0.2, 0.3)


def test_pivot_orders_numeric_rows_and_keeps_named_rows_as_they_come() -> None:
    numeric = pl.DataFrame({"r": [3, 1, 2], "c": ["a", "a", "a"], "v": [3.0, 1.0, 2.0]})
    wide, _ = pivot_long_to_wide(numeric, row_column="r", col_column="c", value_column="v")
    assert wide["r"].to_list() == ["1", "2", "3"]
    named = pl.DataFrame({"r": ["z", "a"], "c": ["x", "x"], "v": [1.0, 2.0]})
    wide, _ = pivot_long_to_wide(named, row_column="r", col_column="c", value_column="v")
    assert wide["r"].to_list() == ["z", "a"]


def _flags(**kw) -> tuple[bool, bool]:
    args = {
        "cluster_rows": True,
        "cluster_cols": True,
        "rows_asked": False,
        "cols_asked": False,
        "row_labels": ["France", "Spain", "Italy"],
        "col_labels": ["2019", "2018", "2021"],
    }
    args.update(kw)
    return _auto_cluster_flags(**args)


def test_an_unasked_year_axis_is_not_clustered_but_the_named_axis_is() -> None:
    assert _flags() == (True, False)


def test_an_author_who_asks_for_the_clustering_gets_it() -> None:
    assert _flags(cols_asked=True) == (True, True)


def test_an_author_who_turns_it_off_gets_that_too() -> None:
    assert _flags(cluster_cols=False, cols_asked=True) == (True, False)


def test_rows_are_judged_like_columns() -> None:
    assert _flags(row_labels=["1", "2", "3"], col_labels=["a", "b"]) == (False, True)
