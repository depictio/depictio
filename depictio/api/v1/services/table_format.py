"""Column-formatting aggregates of a table tile (data bars, colour scale, summary row).

A bar or a colour scale needs the column's range, and the pinned summary row
needs one aggregate per column. Both are taken over the **filtered rows, not the
page the grid happens to hold**, in one lazy Polars pass, so the cost is a
column scan rather than a materialised frame.

Semantics, shared with the offline runtime (``packages/depictio-static-core/src/
tableFormat.ts``, parity-checked by ``fixtures/table-format-expected.json``):

- nulls and non-finite floats (NaN, +-inf) are not values: they take no part in
  a range or an aggregate, and ``count`` leaves them out;
- ``sum`` of nothing is 0; ``mean``/``min``/``max`` of nothing is ``None``;
- ``count`` works on any column (non-null values); the other functions and
  ``columns_format`` need a numeric column, and a column that is not numeric (or
  absent) is skipped silently, since the tile's configuration can outlive the
  table's schema;
- a result that is not finite (a float sum overflowing) is ``None``, never a
  JSON ``Infinity`` the response could not carry;
- a header histogram (``histogram: true``) has ``HIST_BINS`` bins of equal width
  between the column's minimum and maximum (the last bin holds the maximum; a
  constant column puts everything in bin 0), counted over the same usable
  values; a category column gets its ``TOP_CATEGORIES`` most frequent values
  (ties by value, ascending) and the count of the rest;
- a distribution sample keeps every ``ceil(total / cap)``-th filtered row, in
  table order, so the same rows are kept offline.
"""

from __future__ import annotations

import math
from typing import Any

import polars as pl

SUMMARY_FUNCTIONS = ("sum", "mean", "min", "max", "count")

#: Bins of a header histogram, and values a category histogram names.
HIST_BINS = 20
TOP_CATEGORIES = 8
#: Rows a distribution view draws at most; a larger table is thinned to it.
DISTRIBUTION_CAP = 2000
#: Cell displays that need the column's range (``NUMERIC_CELL_DISPLAYS`` in lite.py).
_RANGED_DISPLAYS = ("bar", "gradient_bar", "diverging_bar", "scale")


#: Dtype names that hold other values: ``List(Int64)`` mentions "int" but is no number.
_NESTED_PREFIXES = ("list", "array", "struct")


def is_numeric_dtype(dtype: Any) -> bool:
    """A scalar integer or float column (the grid's ``numericColumn`` typing, minus nested dtypes).

    A nested column is skipped on its own rather than reaching an aggregate that
    would fail and cost the whole tile its formatting.
    """
    text = str(dtype).lower()
    if text.startswith(_NESTED_PREFIXES):
        return False
    return any(t in text for t in ("int", "float", "double"))


def _is_float(dtype: Any) -> bool:
    text = str(dtype).lower()
    return "float" in text or "double" in text


def _values(column: str, dtype: Any) -> pl.Expr:
    """The column's usable values: non-null, and finite when it is a float."""
    expr = pl.col(column)
    if _is_float(dtype):
        expr = expr.filter(expr.is_finite())
    return expr


def is_category_dtype(dtype: Any) -> bool:
    """A text, categorical, enum or boolean column: what a category histogram counts."""
    text = str(dtype).lower()
    if text.startswith(_NESTED_PREFIXES):
        return False
    return any(t in text for t in ("str", "cat", "enum", "bool"))


def format_columns(
    columns_format: dict[str, Any] | None,
    summary_row: dict[str, Any] | None,
    schema: dict[str, Any],
) -> tuple[list[str], dict[str, str]]:
    """The columns that need a range, and the usable summary entries.

    ``columns_format`` values come from a stored dict (``{"bar": true}``); a
    malformed entry is ignored rather than failing the page. A column is ranged
    for a bar, a scale, a numeric ``display`` or a header histogram.
    """
    ranged: list[str] = []
    for column, spec in (columns_format or {}).items():
        if not isinstance(spec, dict):
            continue
        if not (
            spec.get("bar")
            or spec.get("scale")
            or spec.get("display") in _RANGED_DISPLAYS
            or spec.get("histogram")
        ):
            continue
        if column in schema and is_numeric_dtype(schema[column]):
            ranged.append(column)

    summary: dict[str, str] = {}
    for column, fn in (summary_row or {}).items():
        if fn not in SUMMARY_FUNCTIONS or column not in schema:
            continue
        if fn == "count" or is_numeric_dtype(schema[column]):
            summary[column] = fn
    return ranged, summary


def _finite(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def histogram_columns(
    columns_format: dict[str, Any] | None, schema: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """``(numeric, category)`` columns whose spec asks for a header histogram."""
    numeric: list[str] = []
    category: list[str] = []
    for column, spec in (columns_format or {}).items():
        if not isinstance(spec, dict) or not spec.get("histogram") or column not in schema:
            continue
        if is_numeric_dtype(schema[column]):
            numeric.append(column)
        elif is_category_dtype(schema[column]):
            category.append(column)
    return numeric, category


def _bin_expr(column: str, dtype: Any, lo: float, hi: float) -> pl.Expr:
    """Bin index (0..HIST_BINS-1) of each usable value, null for the others."""
    values = _values(column, dtype)
    if hi == lo:
        return values.cast(pl.Float64).mul(0).cast(pl.Int64)
    width = (hi - lo) / HIST_BINS
    idx = ((values.cast(pl.Float64) - lo) / width).floor().clip(0, HIST_BINS - 1)
    return idx.cast(pl.Int64)


def _histograms(
    scan: pl.LazyFrame,
    schema: dict[str, Any],
    column_stats: dict[str, dict[str, Any]],
    numeric: list[str],
) -> None:
    """Add ``hist`` (HIST_BINS counts) to the stats of each numeric column, in one pass."""
    exprs: list[pl.Expr] = []
    spans: dict[str, tuple[float, float]] = {}
    for column in numeric:
        stat = column_stats.get(column)
        if not stat or stat["min"] is None or stat["max"] is None:
            continue
        lo, hi = float(stat["min"]), float(stat["max"])
        spans[column] = (lo, hi)
        bins = _bin_expr(column, schema[column], lo, hi)
        for i in range(HIST_BINS):
            exprs.append((bins == i).sum().alias(f"bin\x1f{column}\x1f{i}"))
    if not exprs:
        return
    row = scan.select(exprs).collect().row(0, named=True)
    for column in spans:
        column_stats[column]["hist"] = [
            int(row[f"bin\x1f{column}\x1f{i}"] or 0) for i in range(HIST_BINS)
        ]


def _top_categories(scan: pl.LazyFrame, column: str, total: int) -> dict[str, Any]:
    """The ``TOP_CATEGORIES`` most frequent values of a column, and the count of the rest."""
    counts = (
        scan.select(pl.col(column).cast(pl.Utf8).alias("value"))
        .drop_nulls()
        .group_by("value")
        .len()
        .sort(["len", "value"], descending=[True, False])
        .head(TOP_CATEGORIES)
        .collect()
    )
    top = [[str(v), int(n)] for v, n in zip(counts["value"], counts["len"], strict=True)]
    return {"top": top, "other": max(0, total - sum(n for _, n in top)), "total": total}


def sample_distribution(
    scan: pl.LazyFrame,
    schema: dict[str, Any],
    columns: list[str],
    extra: list[str],
    cap: int = DISTRIBUTION_CAP,
) -> dict[str, Any]:
    """Rows of a distribution view: ``columns`` (numeric, usable) + ``extra`` (grouping/key).

    ``{"rows": [...], "total": N, "sampled": n}``: ``total`` counts the filtered
    rows, ``rows`` keeps every ``ceil(total / cap)``-th one in table order.
    """
    wanted = [c for c in dict.fromkeys([*columns, *extra]) if c in schema]
    numeric = [c for c in columns if c in schema and is_numeric_dtype(schema[c])]
    if not numeric:
        return {"rows": [], "total": 0, "sampled": 0}
    frame = scan.select(wanted).collect()
    total = frame.height
    step = max(1, math.ceil(total / cap)) if cap > 0 else 1
    if step > 1:
        frame = frame.gather_every(step)
    rows = []
    for record in frame.to_dicts():
        rows.append({k: _finite(v) for k, v in record.items()})
    return {"rows": rows, "total": total, "sampled": len(rows)}


def aggregate_table_format(
    scan: pl.LazyFrame,
    schema: dict[str, Any],
    ranged: list[str],
    summary: dict[str, str],
    histogram: tuple[list[str], list[str]] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """``(column_stats, summary_values)`` of a filtered scan.

    One pass for the ranges and aggregates; ``histogram`` (the result of
    ``histogram_columns``) adds one more for the bins and one per category
    column, as ``hist`` / ``top`` keys of that column's stats.
    """
    hist_numeric, hist_category = histogram or ([], [])
    exprs: list[pl.Expr] = []
    for column in hist_category:
        exprs.append(pl.col(column).count().alias(f"total\x1f{column}"))
    for column in ranged:
        values = _values(column, schema[column])
        exprs.append(values.min().alias(f"min\x1f{column}"))
        exprs.append(values.max().alias(f"max\x1f{column}"))
    for column, fn in summary.items():
        values = _values(column, schema[column])
        agg = {
            "sum": values.sum,
            "mean": values.mean,
            "min": values.min,
            "max": values.max,
            "count": values.count,
        }[fn]()
        exprs.append(agg.alias(f"{fn}\x1f{column}\x1f"))

    if not exprs:
        return {}, {}
    row = scan.select(exprs).collect().row(0, named=True)

    column_stats = {
        column: {
            "min": _finite(row[f"min\x1f{column}"]),
            "max": _finite(row[f"max\x1f{column}"]),
        }
        for column in ranged
    }
    summary_values = {
        column: _finite(row[f"{fn}\x1f{column}\x1f"]) for column, fn in summary.items()
    }
    if hist_numeric:
        _histograms(scan, schema, column_stats, hist_numeric)
    for column in hist_category:
        column_stats[column] = _top_categories(scan, column, int(row[f"total\x1f{column}"] or 0))
    return column_stats, summary_values
