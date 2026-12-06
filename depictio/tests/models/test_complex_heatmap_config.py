"""`ComplexHeatmapConfig` names its value columns by list or by pattern, never both.

A template whose heatmap columns are one per sample of the run cannot list
them: a list written against one run fails on every other. The pattern is the
field that makes such a template portable, so these tests pin that it is
accepted, that it must compile, and that it cannot be combined with a list.
"""

from __future__ import annotations

import pytest
from pydantic import TypeAdapter, ValidationError

from depictio.models.components.advanced_viz.configs import ComplexHeatmapConfig, VizConfig


def test_pattern_is_accepted() -> None:
    cfg = ComplexHeatmapConfig(value_columns_pattern=r"\.mLb\.clN$")
    assert cfg.value_columns_pattern == r"\.mLb\.clN$"
    assert cfg.value_columns is None


def test_neither_field_still_means_every_numeric_column() -> None:
    cfg = ComplexHeatmapConfig()
    assert cfg.value_columns is None
    assert cfg.value_columns_pattern is None


def test_list_and_pattern_are_mutually_exclusive() -> None:
    with pytest.raises(ValidationError, match="mutually exclusive"):
        ComplexHeatmapConfig(value_columns=["a"], value_columns_pattern="a")


def test_pattern_must_compile() -> None:
    with pytest.raises(ValidationError, match="regular expression"):
        ComplexHeatmapConfig(value_columns_pattern="(unclosed")


def test_empty_pattern_is_rejected() -> None:
    # An empty pattern matches every numeric column, which is the default with
    # extra steps; omit the field instead.
    with pytest.raises(ValidationError):
        ComplexHeatmapConfig(value_columns_pattern="")


def test_pattern_survives_the_viz_config_union() -> None:
    cfg = TypeAdapter(VizConfig).validate_python(
        {"viz_kind": "complex_heatmap", "value_columns_pattern": r"_R\d+$"}
    )
    assert isinstance(cfg, ComplexHeatmapConfig)
    assert cfg.value_columns_pattern == r"_R\d+$"


def test_height_caps_are_opt_in() -> None:
    cfg = ComplexHeatmapConfig()
    assert cfg.min_cell_px is None
    assert cfg.max_rows is None


def test_height_caps_survive_the_viz_config_union() -> None:
    cfg = TypeAdapter(VizConfig).validate_python(
        {"viz_kind": "complex_heatmap", "min_cell_px": 6, "max_rows": 8}
    )
    assert isinstance(cfg, ComplexHeatmapConfig)
    assert (cfg.min_cell_px, cfg.max_rows) == (6, 8)


@pytest.mark.parametrize("field, value", [("min_cell_px", 1), ("max_rows", 2), ("max_rows", 17)])
def test_height_caps_are_bounded(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        ComplexHeatmapConfig(**{field: value})


# --- Long-format input -------------------------------------------------------


def test_long_format_is_off_by_default() -> None:
    cfg = ComplexHeatmapConfig()
    assert cfg.long_row_column is None
    assert cfg.long_col_column is None
    assert cfg.long_value_column is None
    assert cfg.long_aggregation == "mean"


def test_long_format_names_rows_columns_and_value() -> None:
    cfg = ComplexHeatmapConfig(
        long_row_column="funder",
        long_col_column="country",
        long_value_column="success_rate",
        long_aggregation="sum",
    )
    assert (cfg.long_row_column, cfg.long_col_column) == ("funder", "country")
    assert cfg.long_aggregation == "sum"


def test_long_format_needs_both_axes() -> None:
    with pytest.raises(ValidationError, match="long_row_column and long_col_column"):
        ComplexHeatmapConfig(long_row_column="funder", long_value_column="rate")
    with pytest.raises(ValidationError, match="long_row_column and long_col_column"):
        ComplexHeatmapConfig(long_col_column="country", long_value_column="rate")


def test_long_format_needs_a_value_unless_it_counts() -> None:
    with pytest.raises(ValidationError, match="needs long_value_column"):
        ComplexHeatmapConfig(long_row_column="funder", long_col_column="country")
    cfg = ComplexHeatmapConfig(
        long_row_column="funder", long_col_column="country", long_aggregation="count"
    )
    assert cfg.long_value_column is None


def test_long_format_columns_must_differ() -> None:
    with pytest.raises(ValidationError, match="three different columns"):
        ComplexHeatmapConfig(
            long_row_column="funder", long_col_column="funder", long_value_column="rate"
        )


def test_long_aggregation_is_a_closed_set() -> None:
    with pytest.raises(ValidationError):
        ComplexHeatmapConfig(
            long_row_column="a",
            long_col_column="b",
            long_value_column="c",
            long_aggregation="median",  # type: ignore[arg-type]
        )


def test_a_stray_aggregation_alone_is_not_long_mode() -> None:
    assert ComplexHeatmapConfig(long_aggregation="sum").long_row_column is None


# --- Per-axis clustering ------------------------------------------------------


def test_per_axis_clustering_defaults_to_the_shared_choice() -> None:
    cfg = ComplexHeatmapConfig(cluster_method="average", cluster_metric="cosine")
    assert cfg.row_cluster_method is None
    assert cfg.row_cluster_metric is None
    assert cfg.col_cluster_method is None
    assert cfg.col_cluster_metric is None


def test_per_axis_clustering_is_accepted_and_validated() -> None:
    cfg = ComplexHeatmapConfig(
        row_cluster_method="average",
        row_cluster_metric="correlation",
        col_cluster_method="complete",
        col_cluster_metric="cosine",
    )
    assert (cfg.row_cluster_method, cfg.row_cluster_metric) == ("average", "correlation")
    assert (cfg.col_cluster_method, cfg.col_cluster_metric) == ("complete", "cosine")
    with pytest.raises(ValidationError):
        ComplexHeatmapConfig(row_cluster_method="centroid")  # type: ignore[arg-type]


def test_an_old_saved_config_still_validates() -> None:
    cfg = TypeAdapter(VizConfig).validate_python(
        {"viz_kind": "complex_heatmap", "cluster_method": "ward", "cluster_metric": "euclidean"}
    )
    assert isinstance(cfg, ComplexHeatmapConfig)
    assert cfg.row_cluster_method is None


def test_long_format_survives_the_viz_config_union() -> None:
    cfg = TypeAdapter(VizConfig).validate_python(
        {
            "viz_kind": "complex_heatmap",
            "long_row_column": "funder",
            "long_col_column": "country",
            "long_value_column": "rate",
        }
    )
    assert isinstance(cfg, ComplexHeatmapConfig)
    assert cfg.long_value_column == "rate"
