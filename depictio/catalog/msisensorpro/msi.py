"""MSIsensor-pro microsatellite instability, one row per summary file.

MSIsensor-pro writes, for each tumour/normal pair, a summary named after the
output prefix and, beside it, the site tables ``<prefix>_dis``,
``<prefix>_germline``, ``<prefix>_somatic`` and ``<prefix>_unstable``. The
summary has no extension and is one tab-separated header and one row::

    Total_Number_of_Sites  Number_of_Unstable_Sites  %

The score is the ``%`` column: the share of the evaluated microsatellite sites
that are unstable in the tumour against the normal. No cut-off is applied
here: the tool publishes none with the number, and the right one depends on
the assay.

The files are matched by the folder they sit in (``msisensorpro/<prefix>/``),
and the site tables are read too, as far as their first few rows: only the
summary carries the three columns, the others yield no score and are dropped.
``n_rows`` keeps that read cheap whatever the size of a site table.

Output schema:
    sample : Utf8            the prefix MSIsensor-pro was run under (the pair)
    total_sites : Int64      microsatellite sites evaluated
    unstable_sites : Int64   sites that are unstable
    msi_score : Float64      share of unstable sites, in percent
"""

from __future__ import annotations

import polars as pl

from depictio.models.models.transforms import RecipeSource

# INPUT SCHEMA: the columns each source must contain, checked before transform().
SOURCES: list[RecipeSource] = [
    RecipeSource(
        ref="raw",
        glob_pattern="**/msisensorpro/*/*",
        format="tsv",
        # A summary is one row; a site table is cut after a few lines.
        read_kwargs={"infer_schema_length": 0, "n_rows": 5, "truncate_ragged_lines": True},
        source_path="source_path",
        input_schema={
            "Total_Number_of_Sites": pl.Utf8,
            "Number_of_Unstable_Sites": pl.Utf8,
            "%": pl.Utf8,
            "source_path": pl.Utf8,
        },
    ),
]

# OUTPUT SCHEMA: the columns transform() returns, checked after it.
OUTPUT_SCHEMA: dict[str, type[pl.DataType]] = {
    "sample": pl.Utf8,
    "total_sites": pl.Int64,
    "unstable_sites": pl.Int64,
    "msi_score": pl.Float64,
}


def transform(sources: dict[str, pl.DataFrame]) -> pl.DataFrame:
    """One row per MSIsensor-pro summary."""
    raw = sources["raw"]
    needed = ("Total_Number_of_Sites", "Number_of_Unstable_Sites", "%")
    if any(c not in raw.columns for c in needed):
        raise ValueError("msisensorpro msi: no MSIsensor-pro summary among the matched files")
    scores = raw.select(
        pl.col("source_path").str.split("/").list.last().alias("sample"),
        pl.col("Total_Number_of_Sites").cast(pl.Int64, strict=False).alias("total_sites"),
        pl.col("Number_of_Unstable_Sites").cast(pl.Int64, strict=False).alias("unstable_sites"),
        pl.col("%").cast(pl.Float64, strict=False).alias("msi_score"),
    ).filter(pl.col("msi_score").is_not_null())
    if scores.is_empty():
        raise ValueError("msisensorpro msi: no MSIsensor-pro summary among the matched files")
    return scores.unique(subset="sample", keep="first").select(list(OUTPUT_SCHEMA)).sort("sample")
