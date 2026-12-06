"""Long-format input of the clustered heatmap: one line per (row, column) pair.

A spreadsheet export is rarely a matrix. Funding applications arrive as
``funder, country, success_rate`` lines; the heatmap wants funders down the side
and countries across the top. ``pivot_long_to_wide`` makes that matrix on the
server (the same place the matrix itself is built), so a user never has to
reshape the file by hand. It is deliberately the one reshape the heatmap offers:
pick the row column, the column column and the value, and say how lines sharing a
pair combine.
"""

from __future__ import annotations

import re
from datetime import date

import polars as pl

LONG_AGGREGATIONS: tuple[str, ...] = ("mean", "sum", "count", "first")

_CELL_ROW = "__depictio_row__"
_CELL_COL = "__depictio_col__"
_CELL_VAL = "__depictio_cell__"


_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})(?:-(\d{2}))?$")


def _order_key(label: str) -> tuple[int, float] | None:
    """Where a label sits on its own scale, or None when it names no position.

    A number is its value; an ISO date (``2024-03`` or ``2024-03-31``) its day
    count. The kind is part of the key so a mixed axis is never ordered.
    """
    text = str(label).strip()
    if _NUMBER.match(text):
        return (0, float(text))
    match = _ISO_DATE.match(text)
    if match:
        try:
            day = date(int(match[1]), int(match[2]), int(match[3] or 1))
        except ValueError:
            return None
        return (1, float(day.toordinal()))
    return None


def ordered_axis_keys(labels: list[str]) -> list[tuple[int, float]] | None:
    """Sort keys of an axis whose labels are positions (years, dates, numbers).

    ``None`` when the axis is not ordered: fewer than two labels, any label that
    is not a number or an ISO date, or numbers mixed with dates. Such an axis has
    a natural order that clustering would scramble (2019, 2018, 2021...), so it is
    kept in that order unless the author asks to cluster it.
    """
    if len(labels) < 2:
        return None
    keys = [_order_key(label) for label in labels]
    if any(k is None for k in keys):
        return None
    if len({k[0] for k in keys if k is not None}) != 1:
        return None
    return [k for k in keys if k is not None]


def natural_order(labels: list[str]) -> list[str]:
    """``labels`` in their natural order when the axis is ordered, else as given."""
    keys = ordered_axis_keys(labels)
    if keys is None:
        return list(labels)
    ranked = sorted(range(len(labels)), key=lambda i: keys[i])
    return [labels[i] for i in ranked]


def pivot_long_to_wide(
    df: pl.DataFrame,
    *,
    row_column: str,
    col_column: str,
    value_column: str | None,
    aggregation: str = "mean",
    carry_columns: list[str] | None = None,
) -> tuple[pl.DataFrame, list[str]]:
    """Pivot a long table to a matrix frame, one row per ``row_column`` value.

    Returns ``(frame, value_columns)``. The frame holds ``row_column`` first, then
    one column per distinct ``col_column`` value (named by its text, in order of
    first appearance), then ``carry_columns``: row-level columns (annotations)
    reduced to the first value seen for each row. ``value_columns`` names the
    pivoted columns, so the caller does not mistake a carried numeric annotation
    for part of the matrix.

    Lines sharing a (row, column) pair combine with ``aggregation``. A pair with
    no line stays null: it has no value, and drawing it as 0 would claim one (a
    0 % success rate where nobody applied). The heatmap clusters around such a
    hole and paints it as "no data". ``count`` is the exception: no line is a
    count of 0. Rows keep their order of first appearance.

    Raises ``ValueError`` naming the missing column or the unusable value.
    """
    if aggregation not in LONG_AGGREGATIONS:
        raise ValueError(
            f"long_aggregation {aggregation!r} is not one of {', '.join(LONG_AGGREGATIONS)}"
        )
    carry = [c for c in (carry_columns or []) if c not in (row_column, col_column, value_column)]
    needed = [row_column, col_column, *([value_column] if value_column else []), *carry]
    missing = [c for c in needed if c not in df.columns]
    if missing:
        raise ValueError(
            f"long-format heatmap: column(s) {missing} not in the data collection "
            f"(columns: {df.columns[:20]})"
        )
    if value_column is None and aggregation != "count":
        raise ValueError(f"long-format heatmap: aggregation {aggregation!r} needs a value column")
    if value_column is not None and aggregation != "count":
        dtype = df.schema[value_column]
        if not dtype.is_numeric():
            raise ValueError(
                f"long-format heatmap: value column {value_column!r} is {dtype}, not numeric"
            )

    # A cell has no meaning without both labels: a blank row or column name
    # would become a "null" series that nothing can label.
    lines = df.filter(pl.col(row_column).is_not_null() & pl.col(col_column).is_not_null())
    # Private names for the two keys: a column value may equal the row column's
    # own name ("sample" as a funder), which a pivot cannot hold side by side.
    lines = lines.with_columns(
        pl.col(row_column).cast(pl.Utf8).alias(_CELL_ROW),
        pl.col(col_column).cast(pl.Utf8).alias(_CELL_COL),
    )
    if aggregation == "count" or value_column is None:
        cell = pl.len()
    else:
        cell = getattr(pl.col(value_column), aggregation)()
    cells = lines.group_by([_CELL_ROW, _CELL_COL], maintain_order=True).agg(
        cell.cast(pl.Float64).alias(_CELL_VAL)
    )
    wide = cells.pivot(
        on=_CELL_COL,
        index=_CELL_ROW,
        values=_CELL_VAL,
        aggregate_function="first",
        maintain_order=True,
    )
    # A frame cannot hold two columns of one name: a column value that reads like
    # the row column (or a carried one) keeps its place with a marker.
    taken = {row_column, *carry}
    renames = {c: f"{c} (column)" for c in wide.columns if c != _CELL_ROW and c in taken}
    if renames:
        wide = wide.rename(renames)
    value_columns = [c for c in wide.columns if c != _CELL_ROW]
    if not value_columns:
        raise ValueError("long-format heatmap: no (row, column) pair left to draw")
    # NaN (a mean over NaN lines) and null both mean "no value": one null.
    counted = aggregation == "count" or value_column is None
    cells_out = [pl.col(c).cast(pl.Float64).fill_nan(None) for c in value_columns]
    if counted:
        cells_out = [e.fill_null(0.0) for e in cells_out]
    wide = wide.with_columns(cells_out)
    if carry:
        extras = lines.group_by(_CELL_ROW, maintain_order=True).agg(
            [pl.col(c).drop_nulls().first().alias(c) for c in carry]
        )
        wide = wide.join(extras, on=_CELL_ROW, how="left", maintain_order="left")
    # An ordered axis (years, dates, numbers) is laid out in its own order, not in
    # the order the lines happen to arrive: a table sorted by country would
    # otherwise draw 2019 before 2018.
    value_columns = natural_order(value_columns)
    wide = wide.select([pl.col(_CELL_ROW).alias(row_column), *value_columns, *carry])
    row_labels = wide[row_column].cast(pl.Utf8).to_list()
    row_keys = ordered_axis_keys(row_labels)
    if row_keys is not None:
        order = sorted(range(len(row_labels)), key=lambda i: row_keys[i])
        wide = wide[order]
    return wide, value_columns
