"""``summary_metrics`` with the sample sheet's grouping column (``GROUP_COL``) joined on.

The per-sample summary has no condition of its own. This copy adds the one metadata
column the dashboard colours by (the template's ``GROUP_COL``, e.g. ``site``), so a
figure can draw ``color='<GROUP_COL>'`` over depth, breadth or lineage. The template
builds it only when ``METADATA_FILE`` is given; a run without a sample sheet never
sees this collection, nor the tiles bound to it.

Output shape: every ``summary_metrics`` column, then the group column (a sample the
sheet does not list reads ``Unknown``).
"""

import polars as pl

from depictio.models.models.transforms import RecipeSource
from depictio.recipes.lib.group_column import group_column_of

# INPUT SCHEMA: the columns each source must contain, checked before transform().
SOURCES: list[RecipeSource] = [
    RecipeSource(ref="summary", dc_ref="summary_metrics", input_schema={"sample": pl.Utf8}),
    # No input_schema: the id column is the template's METADATA_ID_COL, `sample` by default.
    RecipeSource(ref="metadata", dc_ref="metadata"),
]

# OUTPUT SCHEMA: the columns transform() returns, checked after it.
OUTPUT_SCHEMA: dict[str, type[pl.DataType]] = {"sample": pl.Utf8}
# The group column's name is the run's GROUP_COL, so it is validated dynamically.
OPTIONAL_OUTPUT_SCHEMA: dict[str, type[pl.DataType]] = {}


def transform(sources: dict[str, pl.DataFrame], params: dict | None = None) -> pl.DataFrame:
    """Left-join the group column of the sample sheet onto the per-sample summary."""
    summary = sources["summary"]
    metadata = sources["metadata"]
    params = params or {}

    id_col = params.get("id_col")
    if id_col not in metadata.columns:
        id_col = "sample" if "sample" in metadata.columns else metadata.columns[0]

    group_col = group_column_of(metadata, id_col, params.get("group_col"))
    if group_col is None or group_col == "sample":
        return summary

    groups = (
        metadata.select(
            pl.col(id_col).cast(pl.Utf8).alias("sample"),
            pl.col(group_col).cast(pl.Utf8).alias(group_col),
        )
        .unique(subset=["sample"], keep="first")
        .with_columns(pl.col(group_col).fill_null("Unknown"))
    )
    # The summary may already carry a column of that name (e.g. `lineage`): the sheet's wins.
    base = summary.drop(group_col) if group_col in summary.columns else summary
    return (
        base.with_columns(pl.col("sample").cast(pl.Utf8))
        .join(groups, on="sample", how="left")
        .with_columns(pl.col(group_col).fill_null("Unknown"))
    )
