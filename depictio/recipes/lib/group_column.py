"""Which metadata column groups the samples: the one rule behind ``GROUP_COL``.

The CLI resolves ``GROUP_COL`` with it when a template declares none, and the
recipes that name a group column (the ampliseq PCoA colour, the UpSet sets) fall
back to it when the template does not hand them the resolved value. One rule,
so a recipe never carries a column the dashboard does not ask for (#1478).
"""

from __future__ import annotations

import polars as pl

# Names a sample sheet gives its grouping column, tried (case-insensitively, in this
# order) among the columns that group, before the first one in sheet order. Without
# it a run-level column such as `run`, which a sheet often lists before `site`, would
# win on position alone. Kept to the one name a sheet uses for the thing to compare
# samples on, so other pipelines' sheets keep the column they had.
PREFERRED_GROUP_COLUMNS: tuple[str, ...] = ("site",)


def pick_group_column(cols: list[str], rows: list[list[str]], default: str | None) -> str | None:
    """The metadata column ``GROUP_COL`` should name, or None when there is none.

    ``cols[0]`` is the sample id column, the rest are annotation columns. A
    declared default wins when the metadata has that column. Else the first
    annotation column that actually groups samples: at least two distinct
    values, and fewer than there are samples (a column unique per sample, like a
    free-text name, is a "group" of one sample each, which nothing can be
    compared on). Columns equal to the ID column count as unique. Among those
    columns, a name in ``PREFERRED_GROUP_COLUMNS`` comes first, else the first in
    sheet order. Without rows to judge from, or when no column qualifies, the
    first annotation column.
    """
    annotation_cols = [c for c in cols[1:] if c]
    if not annotation_cols:
        return None
    if default and default in annotation_cols:
        return default
    if rows:
        ids = [row[0] if row else "" for row in rows]
        grouping = []
        for col in annotation_cols:
            i = cols.index(col)
            values = [row[i].strip() if i < len(row) else "" for row in rows]
            values = [v for v in values if v]
            distinct = set(values)
            if values == ids or not 2 <= len(distinct) < len(values):
                continue
            grouping.append(col)
        for name in PREFERRED_GROUP_COLUMNS:
            for col in grouping:
                if col.lower() == name:
                    return col
        if grouping:
            return grouping[0]
    return annotation_cols[0]


def group_column_of(metadata: pl.DataFrame, id_col: str, declared: str | None = None) -> str | None:
    """``pick_group_column`` over a metadata frame whose sample ids are ``id_col``."""
    cols = [id_col, *[c for c in metadata.columns if c != id_col]]
    frame = metadata.select(cols).cast({c: pl.Utf8 for c in cols}).fill_null("")
    return pick_group_column(cols, [list(r) for r in frame.rows()], declared)
