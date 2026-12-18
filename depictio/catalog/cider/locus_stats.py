"""CIDER's locus summary, one row per sample and IG or TCR locus.

``<sample>.cider.locus_stats.tsv`` counts, per locus (IGH, IGK, IGL, TRB, TRG and
``TRA/TRD``, which CIDER reports as one combined locus), the reads mapped to it
(``readsTotal``), the reads used to build the VDJ sequences (``readsUsed``, fewer
after quality filtering and downsampling), the sequences found and the ones that
PASS. ``cell_type`` groups the loci by the cell they come from: the TR loci are T
cells, the IG loci B cells. In DNA the reads mapped to a locus include the germline
copies every cell carries, so their sum is not an infiltration measure on its own
(``cider/repertoire.py`` counts the rearranged reads).
The sample is the file name before ``.cider.locus_stats.tsv``: the tumor DNA id
or the tumor RNA id.
"""

from __future__ import annotations

import polars as pl

from depictio.models.models.transforms import RecipeSource

# INPUT SCHEMA: the columns each source must contain, checked before transform().
SOURCES: list[RecipeSource] = [
    RecipeSource(
        ref="stats",
        input_schema={"source_path": pl.Utf8, "locus": pl.Utf8, "readsTotal": pl.Utf8},
        glob_pattern="**/*.cider.locus_stats.tsv",
        format="tsv",
        read_kwargs={"infer_schema_length": 0},
        source_path="source_path",
    ),
]

# OUTPUT SCHEMA: the columns transform() returns, checked after it.
OUTPUT_SCHEMA: dict[str, type[pl.DataType]] = {
    "locus_id": pl.Utf8,
    "sample": pl.Utf8,
    "locus": pl.Utf8,
    "cell_type": pl.Utf8,
    "reads_total": pl.Int64,
    "reads_used": pl.Int64,
    "down_sampled": pl.Boolean,
    "sequences": pl.Int64,
    "pass_sequences": pl.Int64,
}
OPTIONAL_OUTPUT_SCHEMA: dict[str, type[pl.DataType]] = {}

_SAMPLE_RE = r"([^/]+)\.cider\.locus_stats\.tsv$"
_OPTIONAL = ("readsUsed", "downSampled", "sequences", "passSequences")


def cell_type(locus: pl.Expr) -> pl.Expr:
    """T cell for a TCR locus (TR*), B cell for an immunoglobulin locus (IG*)."""
    return (
        pl.when(locus.str.starts_with("TR"))
        .then(pl.lit("T cell"))
        .when(locus.str.starts_with("IG"))
        .then(pl.lit("B cell"))
        .otherwise(pl.lit("Other"))
    )


def transform(sources: dict[str, pl.DataFrame]) -> pl.DataFrame:
    df = sources["stats"]
    for raw in _OPTIONAL:
        if raw not in df.columns:
            df = df.with_columns(pl.lit(None, pl.Utf8).alias(raw))
    sample = pl.col("source_path").str.extract(_SAMPLE_RE, 1)
    return (
        df.select(
            sample.alias("sample"),
            pl.col("locus"),
            cell_type(pl.col("locus")).alias("cell_type"),
            pl.col("readsTotal").cast(pl.Int64, strict=False).alias("reads_total"),
            pl.col("readsUsed").cast(pl.Int64, strict=False).alias("reads_used"),
            (pl.col("downSampled").str.to_lowercase() == "true").alias("down_sampled"),
            pl.col("sequences").cast(pl.Int64, strict=False).alias("sequences"),
            pl.col("passSequences").cast(pl.Int64, strict=False).alias("pass_sequences"),
        )
        .with_columns(pl.format("{}|{}", pl.col("sample"), pl.col("locus")).alias("locus_id"))
        .select(list(OUTPUT_SCHEMA))
        .sort(["sample", "locus"])
    )
