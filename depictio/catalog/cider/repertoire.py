"""CIDER's immune repertoire, one row per sample and cell type (T cell, B cell).

Reads the PASS sequences of ``<sample>.cider.vdj.tsv.gz`` and the locus reads of
``<sample>.cider.locus_stats.tsv`` and summarises each sample's T-cell (TR loci,
``TRA/TRD`` is one locus) and B-cell (IG loci) repertoire. Every sample gets both
rows, even without a PASS sequence: its counts are then 0 and what is undefined is
null.

* ``locus_reads`` is the sum of ``readsTotal`` over the cell type's loci. In DNA it
  includes the germline copies every cell carries, so it is **not** an infiltration
  measure on its own; ``rearranged_reads`` is.
* ``clonotypes`` counts the PASS sequences, ``productive_clonotypes`` the in-frame
  ones without a stop codon.
* ``rearranged_reads`` is the sum of ``assignedReads`` over the PASS sequences,
  CIDER's estimate of the reads that hold a rearranged receptor: the infiltration
  signal.
* ``top_clone_share`` is the share of ``rearranged_reads`` held by the largest sequence.
* ``shannon`` is the Shannon entropy (natural log) of the PASS read shares.
* ``clonality`` is ``1 - shannon / ln(clonotypes)``: one minus Pielou's evenness, the
  clonality of Adaptive Biotechnologies' immunoSEQ (1 minus the normalised Shannon
  entropy of the clone frequencies). It runs from 0 (every clone the same size) to 1
  (one clone holds everything) and is null below two clonotypes, where evenness is
  undefined. Here the clones are CIDER's PASS sequences and their read counts are
  abundance estimates, not cell counts.
* ``median_cdr3_length`` is the median CDR3 amino acid length of the PASS sequences.
* ``hypermutated_share`` (B cells only, null for T cells) is the share of IGH PASS
  sequences whose ``SHMStatus`` is ``MUTATED`` (V gene identity below 97%, CIDER's
  README); ``MUTATED_BORDERLINE`` (97% or more) and ``UNMUTATED`` (98% or more) are not
  counted.

The sample is the file name before ``.cider.vdj.tsv.gz`` or
``.cider.locus_stats.tsv``: the tumor DNA id or the tumor RNA id.
"""

from __future__ import annotations

import polars as pl

from depictio.models.models.transforms import RecipeSource

# INPUT SCHEMA: the columns each source must contain, checked before transform().
SOURCES: list[RecipeSource] = [
    RecipeSource(
        ref="vdj",
        input_schema={
            "source_path": pl.Utf8,
            "cdr3AA": pl.Utf8,
            "locus": pl.Utf8,
            "assignedReads": pl.Utf8,
        },
        glob_pattern="**/*.cider.vdj.tsv.gz",
        format="tsv",
        read_kwargs={"infer_schema_length": 0},
        source_path="source_path",
    ),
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
    "repertoire_id": pl.Utf8,
    "sample": pl.Utf8,
    "cell_type": pl.Utf8,
    "locus_reads": pl.Int64,
    "clonotypes": pl.Int64,
    "productive_clonotypes": pl.Int64,
    "rearranged_reads": pl.Int64,
    "top_clone_share": pl.Float64,
    "shannon": pl.Float64,
    "clonality": pl.Float64,
    "median_cdr3_length": pl.Float64,
    "hypermutated_share": pl.Float64,
}
OPTIONAL_OUTPUT_SCHEMA: dict[str, type[pl.DataType]] = {}

_VDJ_RE = r"([^/]+)\.cider\.vdj\.tsv\.gz$"
_STATS_RE = r"([^/]+)\.cider\.locus_stats\.tsv$"
_OPTIONAL = ("filter", "inFrame", "containsStop", "SHMStatus")
CELL_TYPES = ("T cell", "B cell")
# The mutated class of CIDER's README: V gene identity below 97%.
MUTATED = "MUTATED"


def cell_type(locus: pl.Expr) -> pl.Expr:
    """T cell for a TCR locus (TR*), B cell for an immunoglobulin locus (IG*)."""
    return (
        pl.when(locus.str.starts_with("TR"))
        .then(pl.lit("T cell"))
        .when(locus.str.starts_with("IG"))
        .then(pl.lit("B cell"))
        .otherwise(pl.lit("Other"))
    )


def _flag(col: str) -> pl.Expr:
    return pl.col(col).str.to_lowercase() == "true"


def _pass_sequences(vdj: pl.DataFrame) -> pl.DataFrame:
    """One row per PASS sequence: sample, cell type, locus, reads, length, flags."""
    if "Filter" in vdj.columns and "filter" not in vdj.columns:
        vdj = vdj.rename({"Filter": "filter"})
    for raw in _OPTIONAL:
        if raw not in vdj.columns:
            vdj = vdj.with_columns(pl.lit(None, pl.Utf8).alias(raw))
    has_frame = pl.col("inFrame").is_not_null() | pl.col("containsStop").is_not_null()
    return (
        vdj.filter(pl.col("filter").is_null() | (pl.col("filter") == "PASS"))
        .select(
            pl.col("source_path").str.extract(_VDJ_RE, 1).alias("sample"),
            cell_type(pl.col("locus")).alias("cell_type"),
            pl.col("locus"),
            pl.col("assignedReads").cast(pl.Int64, strict=False).fill_null(0).alias("reads"),
            pl.col("cdr3AA").str.len_chars().cast(pl.Float64).alias("cdr3_length"),
            pl.when(has_frame).then(_flag("inFrame") & ~_flag("containsStop")).alias("productive"),
            (pl.col("SHMStatus") == MUTATED).alias("mutated"),
        )
        .filter(pl.col("cell_type").is_in(CELL_TYPES))
    )


def transform(sources: dict[str, pl.DataFrame]) -> pl.DataFrame:
    seqs = _pass_sequences(sources["vdj"])
    stats = (
        sources["stats"]
        .select(
            pl.col("source_path").str.extract(_STATS_RE, 1).alias("sample"),
            cell_type(pl.col("locus")).alias("cell_type"),
            pl.col("readsTotal").cast(pl.Int64, strict=False).alias("reads_total"),
        )
        .filter(pl.col("cell_type").is_in(CELL_TYPES))
        .group_by(["sample", "cell_type"])
        .agg(pl.col("reads_total").sum().alias("locus_reads"))
    )

    # Every sample either file mentions gets both cell types, PASS sequence or not.
    samples = pl.concat(
        [
            seqs.select("sample"),
            sources["stats"].select(
                pl.col("source_path").str.extract(_STATS_RE, 1).alias("sample")
            ),
        ]
    ).unique()
    base = samples.join(pl.DataFrame({"cell_type": list(CELL_TYPES)}), how="cross")

    share = pl.col("reads") / pl.col("reads").sum().over(["sample", "cell_type"])
    entropy_term = pl.when(share > 0).then(share * share.log()).otherwise(0.0)
    per_seq = seqs.with_columns(entropy_term.alias("_h"))
    summary = per_seq.group_by(["sample", "cell_type"]).agg(
        pl.len().cast(pl.Int64).alias("clonotypes"),
        pl.col("productive").fill_null(False).sum().cast(pl.Int64).alias("productive_clonotypes"),
        pl.col("reads").sum().cast(pl.Int64).alias("rearranged_reads"),
        pl.col("reads").max().alias("_top"),
        (0.0 - pl.col("_h").sum()).abs().alias("shannon"),
        pl.col("cdr3_length").median().alias("median_cdr3_length"),
        pl.col("mutated").filter(pl.col("locus") == "IGH").mean().alias("_igh_mutated"),
    )

    out = (
        base.join(stats, on=["sample", "cell_type"], how="left")
        .join(summary, on=["sample", "cell_type"], how="left")
        .with_columns(
            pl.col("clonotypes").fill_null(0),
            pl.col("productive_clonotypes").fill_null(0),
            pl.col("rearranged_reads").fill_null(0),
        )
        .with_columns(
            pl.when(pl.col("rearranged_reads") > 0)
            .then(pl.col("_top") / pl.col("rearranged_reads"))
            .alias("top_clone_share"),
            pl.when(pl.col("clonotypes") > 1)
            .then((1 - pl.col("shannon") / pl.col("clonotypes").cast(pl.Float64).log()).clip(0, 1))
            .alias("clonality"),
            pl.when(pl.col("cell_type") == "B cell")
            .then(pl.col("_igh_mutated"))
            .alias("hypermutated_share"),
        )
        .with_columns(
            pl.format("{}|{}", pl.col("sample"), pl.col("cell_type")).alias("repertoire_id")
        )
    )
    return out.select(list(OUTPUT_SCHEMA)).sort(["sample", "cell_type"])
