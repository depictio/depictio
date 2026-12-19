"""CIDER's CDR3 sequences, one row per sample and PASS sequence.

``<sample>.cider.vdj.tsv.gz`` lists every candidate IG or TCR sequence with
the reads assigned to it (``assignedReads``, CIDER's abundance estimate) and a
``filter`` column: ``PASS`` for a viable CDR3, else the reasons it was
filtered. Only the PASS rows are kept, since the others are not clonotypes.

``clone_share`` is the sequence's reads over all PASS reads of the same sample
and cell type (TR loci are T cells, IG loci B cells), so the largest share in a
sample is its top clonotype: near 1 for a clonally expanded repertoire, small for
a diverse one. ``productive`` is an in-frame CDR3 without a stop codon, and is
null when CIDER wrote neither column. ``cdr3_length`` is the length of ``cdr3_aa`` (a
stop codon counts as one residue), ``v_family`` the V gene without its allele and
member suffix (``TRBV6-5*01`` is ``TRBV6``), ``d_gene`` the D gene when CIDER aligned
one, and ``shm_status`` CIDER's somatic hypermutation call from the V gene identity
(``UNMUTATED`` at 98% or more, ``MUTATED_BORDERLINE`` at 97% or more, else
``MUTATED``). The sample is the file name before
``.cider.vdj.tsv.gz``: the tumor DNA id or the tumor RNA id.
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
            "cdr3Seq": pl.Utf8,
            "cdr3AA": pl.Utf8,
            "locus": pl.Utf8,
            "assignedReads": pl.Utf8,
        },
        glob_pattern="**/*.cider.vdj.tsv.gz",
        format="tsv",
        read_kwargs={"infer_schema_length": 0},
        source_path="source_path",
    ),
]

# OUTPUT SCHEMA: the columns transform() returns, checked after it.
OUTPUT_SCHEMA: dict[str, type[pl.DataType]] = {
    "clone_id": pl.Utf8,
    "sample": pl.Utf8,
    "locus": pl.Utf8,
    "cell_type": pl.Utf8,
    "cdr3_aa": pl.Utf8,
    "cdr3_seq": pl.Utf8,
    "cdr3_length": pl.Int64,
    "assigned_reads": pl.Int64,
    "clone_share": pl.Float64,
    "productive": pl.Boolean,
    "v_gene": pl.Utf8,
    "v_family": pl.Utf8,
    "d_gene": pl.Utf8,
    "j_gene": pl.Utf8,
    "shm_status": pl.Utf8,
}
OPTIONAL_OUTPUT_SCHEMA: dict[str, type[pl.DataType]] = {}

_SAMPLE_RE = r"([^/]+)\.cider\.vdj\.tsv\.gz$"
_OPTIONAL = ("filter", "inFrame", "containsStop", "vGene", "dGene", "jGene", "SHMStatus")
# TRBV6-5*01 -> TRBV6, IGLV5-52*01 -> IGLV5, TRAV14/DV4*01 -> TRAV14
_V_FAMILY_RE = r"^([A-Za-z]+[0-9]+)"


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


def _or_null(col: str) -> pl.Expr:
    """The column, with an empty string (a gene CIDER did not call) as null."""
    return pl.when(pl.col(col) == "").then(None).otherwise(pl.col(col))


def transform(sources: dict[str, pl.DataFrame]) -> pl.DataFrame:
    df = sources["vdj"]
    if "Filter" in df.columns and "filter" not in df.columns:
        df = df.rename({"Filter": "filter"})
    for raw in _OPTIONAL:
        if raw not in df.columns:
            df = df.with_columns(pl.lit(None, pl.Utf8).alias(raw))
    df = df.filter(pl.col("filter").is_null() | (pl.col("filter") == "PASS"))
    has_frame = pl.col("inFrame").is_not_null() | pl.col("containsStop").is_not_null()
    out = df.with_row_index("_row").select(
        pl.col("source_path").str.extract(_SAMPLE_RE, 1).alias("sample"),
        pl.col("locus"),
        cell_type(pl.col("locus")).alias("cell_type"),
        pl.col("cdr3AA").alias("cdr3_aa"),
        pl.col("cdr3Seq").alias("cdr3_seq"),
        pl.col("cdr3AA").str.len_chars().cast(pl.Int64).alias("cdr3_length"),
        pl.col("assignedReads").cast(pl.Int64, strict=False).alias("assigned_reads"),
        pl.when(has_frame).then(_flag("inFrame") & ~_flag("containsStop")).alias("productive"),
        _or_null("vGene").alias("v_gene"),
        _or_null("vGene").str.extract(_V_FAMILY_RE, 1).alias("v_family"),
        _or_null("dGene").alias("d_gene"),
        _or_null("jGene").alias("j_gene"),
        _or_null("SHMStatus").alias("shm_status"),
        pl.col("_row"),
    )
    # Copies of one sequence (rare) are numbered, so the record key stays unique.
    copy = pl.col("_row").rank("ordinal").over(["sample", "locus", "cdr3_seq"]).cast(pl.Utf8)
    reads = pl.col("assigned_reads").fill_null(0)
    return (
        out.with_columns(
            pl.format("{}|{}|{}|{}", "sample", "locus", "cdr3_seq", copy).alias("clone_id"),
            (reads / reads.sum().over(["sample", "cell_type"])).alias("clone_share"),
        )
        .select(list(OUTPUT_SCHEMA))
        .sort(["sample", "locus", "assigned_reads"], descending=[False, False, True])
    )
