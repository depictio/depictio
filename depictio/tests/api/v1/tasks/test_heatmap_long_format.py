"""Long-format heatmap input and per-axis clustering, as the compute task sees them.

A spreadsheet export is a list of (row, column, value) lines, not a matrix. The
heatmap task pivots such a table before it resolves its value columns, so these
tests pin the pivot (cells, aggregation, gaps, order), the errors that name what
is wrong, the clustering flags per axis, and that a payload reaches the library
with each axis's own method and metric.
"""

from __future__ import annotations

from types import SimpleNamespace

import polars as pl
import pytest

from depictio.api.v1.celery_tasks import (
    _heatmap_clustering_flags,
    _pivot_long_heatmap_frame,
    _resolve_heatmap_value_columns,
)
from depictio.api.v1.services.advanced_viz.heatmap_long import pivot_long_to_wide


def _lines() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "funder": ["A", "A", "B", "B", "B", "C", None],
            "country": ["fr", "de", "fr", "fr", "es", "de", "fr"],
            "rate": [0.2, 0.4, 0.1, 0.3, 0.5, 0.9, 7.0],
            "region": ["north", "north", "south", "south", "south", "east", "west"],
        }
    )


def test_pivot_makes_one_row_per_funder_and_one_column_per_country() -> None:
    wide, cols = pivot_long_to_wide(
        _lines(), row_column="funder", col_column="country", value_column="rate"
    )
    assert wide.columns == ["funder", "fr", "de", "es"]
    assert cols == ["fr", "de", "es"]
    # Rows and columns keep their order of first appearance.
    assert wide["funder"].to_list() == ["A", "B", "C"]
    # A line without a funder is dropped, not drawn as a "null" row.
    assert wide.height == 3


def test_pivot_averages_lines_sharing_a_pair_and_reads_a_gap_as_zero() -> None:
    wide, _ = pivot_long_to_wide(
        _lines(), row_column="funder", col_column="country", value_column="rate"
    )
    by_funder = {r["funder"]: r for r in wide.iter_rows(named=True)}
    assert by_funder["B"]["fr"] == pytest.approx(0.2)  # mean of 0.1 and 0.3
    assert by_funder["A"]["es"] == 0.0  # no line for the pair
    assert by_funder["C"]["de"] == pytest.approx(0.9)


@pytest.mark.parametrize(
    ("aggregation", "expected"),
    [("sum", 0.4), ("mean", 0.2), ("first", 0.1), ("count", 2.0)],
)
def test_aggregation_decides_how_a_pair_combines(aggregation: str, expected: float) -> None:
    wide, _ = pivot_long_to_wide(
        _lines(),
        row_column="funder",
        col_column="country",
        value_column="rate",
        aggregation=aggregation,
    )
    cell = wide.filter(pl.col("funder") == "B")["fr"].item()
    assert cell == pytest.approx(expected)


def test_count_needs_no_value_column() -> None:
    wide, cols = pivot_long_to_wide(
        _lines(),
        row_column="funder",
        col_column="country",
        value_column=None,
        aggregation="count",
    )
    assert cols == ["fr", "de", "es"]
    assert wide.filter(pl.col("funder") == "B")["fr"].item() == 2.0


def test_row_annotations_ride_along_without_joining_the_matrix() -> None:
    wide, cols = pivot_long_to_wide(
        _lines(),
        row_column="funder",
        col_column="country",
        value_column="rate",
        carry_columns=["region"],
    )
    assert wide.columns == ["funder", *cols, "region"]
    assert wide["region"].to_list() == ["north", "south", "east"]
    assert "region" not in cols


def test_a_column_value_equal_to_the_row_column_name_does_not_clash() -> None:
    lines = pl.DataFrame({"funder": ["A", "B"], "country": ["funder", "x"], "rate": [1.0, 2.0]})
    wide, cols = pivot_long_to_wide(
        lines, row_column="funder", col_column="country", value_column="rate"
    )
    assert cols == ["funder (column)", "x"]
    assert wide.columns == ["funder", "funder (column)", "x"]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"row_column": "nope", "col_column": "country", "value_column": "rate"},
            "not in the data",
        ),
        ({"row_column": "funder", "col_column": "country", "value_column": None}, "needs a value"),
        (
            {"row_column": "funder", "col_column": "country", "value_column": "region"},
            "not numeric",
        ),
        (
            {
                "row_column": "funder",
                "col_column": "country",
                "value_column": "rate",
                "aggregation": "median",
            },
            "not one of",
        ),
    ],
)
def test_an_unusable_mapping_says_what_is_wrong(kwargs: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        pivot_long_to_wide(_lines(), **kwargs)


def test_task_helper_leaves_a_matrix_alone() -> None:
    df = _lines()
    out, index, annotations = _pivot_long_heatmap_frame(df, {}, "sample_id", ["region"])
    assert out is df
    assert index == "sample_id"
    assert annotations == ["region"]


def test_task_helper_pivots_and_reindexes_on_the_row_column() -> None:
    payload = {
        "long_row_column": "funder",
        "long_col_column": "country",
        "long_value_column": "rate",
        "long_aggregation": "sum",
    }
    out, index, annotations = _pivot_long_heatmap_frame(_lines(), payload, "sample_id", ["region"])
    assert annotations == ["region"]
    assert index == "funder"
    assert out.columns == ["funder", "fr", "de", "es", "region"]
    assert out.filter(pl.col("funder") == "B")["fr"].item() == pytest.approx(0.4)


@pytest.mark.parametrize(
    ("row_metric", "col_metric", "n_rows", "n_cols", "expected"),
    [
        # Rows by correlation need two columns; columns by euclidean need no more.
        ("correlation", "euclidean", 40, 1, (False, False)),
        ("euclidean", "correlation", 40, 1, (True, False)),
        # Columns by correlation need two rows.
        ("euclidean", "correlation", 1, 11, (False, False)),
        ("correlation", "euclidean", 1, 11, (False, True)),
        ("correlation", "correlation", 40, 11, (True, True)),
    ],
)
def test_each_axis_is_judged_by_its_own_metric(
    row_metric: str, col_metric: str, n_rows: int, n_cols: int, expected: tuple[bool, bool]
) -> None:
    flags = _heatmap_clustering_flags(
        n_rows,
        n_cols,
        True,
        True,
        "euclidean",
        row_metric=row_metric,
        col_metric=col_metric,
    )
    assert flags == expected


def test_without_overrides_the_shared_metric_applies_to_both_axes() -> None:
    assert _heatmap_clustering_flags(40, 1, True, True, "correlation") == (False, False)
    assert _heatmap_clustering_flags(40, 1, True, True, "euclidean") == (True, False)


class _Recorder:
    """Stands in for ComplexHeatmap: records the kwargs the task hands the library."""

    seen: dict = {}

    @classmethod
    def from_dataframe(cls, pdf, **kwargs):
        cls.seen = {"frame": pdf, **kwargs}
        return SimpleNamespace(to_plotly=lambda: _figure())


def _figure():
    import plotly.graph_objects as go

    return go.Figure()


def _run_task(monkeypatch, payload: dict, frame: pl.DataFrame) -> dict:
    import plotly_complexheatmap

    from depictio.api.v1 import celery_tasks

    monkeypatch.setattr(plotly_complexheatmap, "ComplexHeatmap", _Recorder)
    monkeypatch.setattr(
        "depictio.api.v1.db.deltatables_collection",
        SimpleNamespace(find_one=lambda *_a, **_k: {"delta_table_location": "s3://x/y"}),
    )
    monkeypatch.setattr(
        "depictio.api.v1.deltatables_utils.load_deltatable_lite", lambda **_k: frame
    )
    oid = "0" * 24
    return celery_tasks.compute_complex_heatmap.run(
        {"wf_id": oid, "dc_id": oid, "index_column": "sample_id", **payload}
    )


def test_task_pivots_a_long_table_before_resolving_value_columns(monkeypatch) -> None:
    result = _run_task(
        monkeypatch,
        {
            "long_row_column": "funder",
            "long_col_column": "country",
            "long_value_column": "rate",
            "cluster_rows": False,
            "cluster_cols": False,
        },
        _lines(),
    )
    assert result["columns"] == ["fr", "de", "es"]
    assert result["row_count"] == 3
    assert _Recorder.seen["index_column"] == "funder"
    assert _Recorder.seen["value_columns"] == ["fr", "de", "es"]


def test_task_hands_each_axis_its_own_method_and_metric(monkeypatch) -> None:
    _run_task(
        monkeypatch,
        {
            "long_row_column": "funder",
            "long_col_column": "country",
            "long_value_column": "rate",
            "cluster_method": "ward",
            "cluster_metric": "euclidean",
            "row_cluster_method": "average",
            "row_cluster_metric": "correlation",
            "col_cluster_method": "single",
        },
        _lines(),
    )
    seen = _Recorder.seen
    assert (seen["cluster_method"], seen["cluster_metric"]) == ("ward", "euclidean")
    assert (seen["row_cluster_method"], seen["row_cluster_metric"]) == ("average", "correlation")
    # An axis with no override of its own keeps the shared value.
    assert (seen["col_cluster_method"], seen["col_cluster_metric"]) == ("single", "euclidean")


def test_task_without_overrides_clusters_both_axes_alike(monkeypatch) -> None:
    wide = pl.DataFrame({"sample_id": ["a", "b", "c"], "x": [1.0, 2.0, 3.0], "y": [3.0, 1.0, 2.0]})
    _run_task(monkeypatch, {"cluster_method": "complete", "cluster_metric": "cosine"}, wide)
    seen = _Recorder.seen
    for axis in ("row", "col"):
        assert seen[f"{axis}_cluster_method"] == "complete"
        assert seen[f"{axis}_cluster_metric"] == "cosine"
    assert seen["value_columns"] == ["x", "y"]


@pytest.mark.parametrize("annotation", ["country", "funder", "rate"])
def test_an_axis_picked_as_a_row_annotation_does_not_fail_the_tile(
    monkeypatch, annotation: str
) -> None:
    """The builder offers every categorical column as a row annotation, the axes
    of a long list included. An axis is not a per-row category: the pivot holds
    no such column (the column axis, the value) or holds it as the index (the
    row axis), so it is dropped rather than failing the tile's select."""
    result = _run_task(
        monkeypatch,
        {
            "long_row_column": "funder",
            "long_col_column": "country",
            "long_value_column": "rate",
            "row_annotation_cols": ["region", annotation],
            "cluster_rows": False,
            "cluster_cols": False,
        },
        _lines(),
    )
    assert result["columns"] == ["fr", "de", "es"]
    assert list(_Recorder.seen["row_annotations"]) == ["region"]


def test_a_matrix_only_value_list_left_from_the_matrix_shape_is_reported() -> None:
    """Sample columns picked while the heatmap was a matrix are not columns of
    the pivot: the error names what to clear instead of a bare missing column."""
    payload = {
        "long_row_column": "funder",
        "long_col_column": "country",
        "long_value_column": "rate",
    }
    out, index, _ = _pivot_long_heatmap_frame(_lines(), payload, "sample_id", [])
    assert index == "funder"
    with pytest.raises(ValueError, match="value_columns"):
        _resolve_heatmap_value_columns(
            out, ["sample_1", "sample_2"], None, excluded={index}, long_format=True
        )
