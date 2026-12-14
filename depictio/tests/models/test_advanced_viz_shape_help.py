"""Sankey and clustered-heatmap input shapes: the gate, the why-not text, the examples.

A user with a spreadsheet does not know which shape a kind reads. The suggestion
engine says why a table does not fit, a long table (two categorical columns and a
number) is a heatmap input the builder pivots, and each kind with a non-obvious
input ships an example the builder turns into a downloadable CSV.
"""

from __future__ import annotations

import polars as pl
import pytest

from depictio.models.components.advanced_viz.configs import ComplexHeatmapConfig, SankeyConfig
from depictio.models.components.advanced_viz.schemas import (
    EXPECTED_SHAPES,
    RECOMMENDED_SCORE,
    kind_descriptors,
    role_dtype_specs,
    suggest_viz_kinds,
)

LONG = {"funder": "String", "country": "String", "success_rate": "Float64"}


def _suggestion(schema: dict[str, str], kind: str):
    return next(s for s in suggest_viz_kinds(schema) if s.viz_kind == kind)


def test_a_long_table_qualifies_for_the_heatmap() -> None:
    heatmap = _suggestion(LONG, "complex_heatmap")
    # Pickable and explained, but never announced: any table with two
    # categorical columns and a number looks like this.
    assert 0.5 < heatmap.score < RECOMMENDED_SCORE
    assert heatmap.match == "shape"
    assert heatmap.reasons == (
        "long table: funder (rows) x country (columns), cells from success_rate",
    )


def test_a_long_table_without_a_number_still_says_what_is_missing() -> None:
    heatmap = _suggestion({"funder": "String", "country": "String"}, "complex_heatmap")
    assert heatmap.score < 0.5
    assert heatmap.match == "weak"
    assert "long table" in heatmap.reasons[0]
    assert "needs a wide numeric matrix" in heatmap.reasons[0]


def test_a_wide_matrix_is_still_a_named_match() -> None:
    wide = {"gene_id": "String", **{f"s{i}": "Float64" for i in range(10)}}
    heatmap = _suggestion(wide, "complex_heatmap")
    assert heatmap.score >= RECOMMENDED_SCORE
    assert not any(r.startswith("long table") for r in heatmap.reasons)


def test_a_single_categorical_column_is_not_a_long_table() -> None:
    heatmap = _suggestion({"funder": "String", "rate": "Float64"}, "complex_heatmap")
    assert heatmap.score < 0.5
    assert heatmap.match == "weak"


def test_sankey_says_why_it_does_not_fit() -> None:
    sankey = _suggestion({"funder": "String", "rate": "Float64"}, "sankey")
    assert sankey.match == "weak"
    assert sankey.reasons == ("needs 2+ categorical columns",)


def test_sankey_offers_a_value_column() -> None:
    roles = role_dtype_specs("sankey")
    assert "value" in roles
    assert roles["value"]["required"] is False
    # The role's config key is the generic `<role>_col`, which SankeyConfig reads.
    cfg = SankeyConfig(step_cols=["a", "b"], value_col="applications")
    assert cfg.value_col == "applications"


def test_descriptors_carry_the_expected_shape_for_the_two_kinds_only() -> None:
    by_kind = {d["viz_kind"]: d for d in kind_descriptors()}
    assert by_kind["sankey"]["expected_shape"] is EXPECTED_SHAPES["sankey"]
    assert by_kind["complex_heatmap"]["expected_shape"] is EXPECTED_SHAPES["complex_heatmap"]
    assert by_kind["volcano"]["expected_shape"] is None


@pytest.mark.parametrize(
    ("kind", "example_id"),
    [("sankey", "flows"), ("complex_heatmap", "long"), ("complex_heatmap", "matrix")],
)
def test_every_example_is_a_rectangular_table(kind: str, example_id: str) -> None:
    example = next(e for e in EXPECTED_SHAPES[kind]["examples"] if e["id"] == example_id)
    width = len(example["header"])
    assert example["filename"].endswith(".csv")
    assert example["rows"]
    assert all(len(row) == width for row in example["rows"])
    assert len(set(example["header"])) == width


def _frame(kind: str, example_id: str) -> pl.DataFrame:
    example = next(e for e in EXPECTED_SHAPES[kind]["examples"] if e["id"] == example_id)
    return pl.DataFrame(example["rows"], schema=example["header"], orient="row")


def test_the_sankey_example_is_a_sankey_input() -> None:
    frame = _frame("sankey", "flows")
    schema = {c: str(d) for c, d in frame.schema.items()}
    sankey = _suggestion(schema, "sankey")
    assert sankey.match == "shape"
    assert sankey.score > 0.5
    SankeyConfig(step_cols=["funder", "career_stage", "outcome"], value_col="applications")


def test_the_long_heatmap_example_pivots_with_the_columns_it_proposes() -> None:
    from depictio.api.v1.services.advanced_viz.heatmap_long import pivot_long_to_wide

    frame = _frame("complex_heatmap", "long")
    schema = {c: str(d) for c, d in frame.schema.items()}
    heatmap = _suggestion(schema, "complex_heatmap")
    assert heatmap.reasons[0].startswith("long table: funder (rows) x country (columns)")
    ComplexHeatmapConfig(
        long_row_column="funder", long_col_column="country", long_value_column="success_rate"
    )
    wide, cols = pivot_long_to_wide(
        frame, row_column="funder", col_column="country", value_column="success_rate"
    )
    assert wide.height == 4 and len(cols) == 3


def test_the_matrix_heatmap_example_meets_the_wide_gate() -> None:
    frame = _frame("complex_heatmap", "matrix")
    schema = {c: str(d) for c, d in frame.schema.items()}
    assert _suggestion(schema, "complex_heatmap").score >= RECOMMENDED_SCORE
