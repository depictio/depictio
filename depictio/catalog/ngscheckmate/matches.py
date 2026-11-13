"""NGSCheckMate sample-identity matches, one row per pair of inputs.

NGSCheckMate compares every pair of the samples it was given and writes its
verdict to ``<prefix>_all.txt``, five tab-separated fields and no header::

    <sample A>.vcf   matched|unmatched   <sample B>.vcf   <correlation>   <average depth>

``matched`` and ``unmatched`` are the tool's own call, made from its trained
classifier on the genotype correlation and the depth; this recipe adds no
cut-off of its own. A pair that matches is the same individual: the two
libraries of one patient, or a mix-up.

The input name ends in the extension of what NGSCheckMate read (``.vcf``,
``.bam``...), and a pipeline often adds its own tag (``.ngscheckmate``): both
are dropped from the sample label.

Output schema:
    sample_a, sample_b : Utf8   the two inputs, extension removed
    pair : Utf8                 "<sample A> / <sample B>"
    match_call : Utf8           matched / unmatched, NGSCheckMate's own call
    is_match : Boolean          match_call == "matched"
    correlation : Float64       genotype correlation of the pair
    depth : Float64             average depth over the compared SNPs
"""

from __future__ import annotations

import polars as pl

from depictio.models.models.transforms import RecipeSource

# INPUT SCHEMA: the columns each source must contain, checked before transform().
SOURCES: list[RecipeSource] = [
    RecipeSource(
        ref="matches",
        glob_pattern="**/*ngscheckmate*_all.txt",
        format="tsv",
        read_kwargs={
            "has_header": False,
            "new_columns": ["sample_a", "match_call", "sample_b", "correlation", "depth"],
            "infer_schema_length": 0,
            "quote_char": None,
        },
        input_schema={
            "sample_a": pl.Utf8,
            "match_call": pl.Utf8,
            "sample_b": pl.Utf8,
            "correlation": pl.Utf8,
            "depth": pl.Utf8,
        },
    ),
]

# OUTPUT SCHEMA: the columns transform() returns, checked after it.
OUTPUT_SCHEMA: dict[str, type[pl.DataType]] = {
    "sample_a": pl.Utf8,
    "sample_b": pl.Utf8,
    "pair": pl.Utf8,
    "match_call": pl.Utf8,
    "is_match": pl.Boolean,
    "correlation": pl.Float64,
    "depth": pl.Float64,
}

#: What follows the sample id in an input's name: an optional pipeline tag, then the
#: extension NGSCheckMate read.
_SUFFIX_RE = r"(?:\.ngscheckmate)?\.(?:vcf|bam|cram|fastq|fq|bcf)(?:\.gz)?$"


def _label(column: str) -> pl.Expr:
    return pl.col(column).str.split("/").list.last().str.replace(_SUFFIX_RE, "").alias(column)


def transform(sources: dict[str, pl.DataFrame]) -> pl.DataFrame:
    """One row per pair NGSCheckMate compared."""
    df = (
        sources["matches"]
        .with_columns(_label("sample_a"), _label("sample_b"))
        .with_columns(
            pl.col("correlation").cast(pl.Float64, strict=False),
            pl.col("depth").cast(pl.Float64, strict=False),
            (pl.col("sample_a") + pl.lit(" / ") + pl.col("sample_b")).alias("pair"),
            (pl.col("match_call") == "matched").alias("is_match"),
        )
        .filter(pl.col("match_call").is_in(["matched", "unmatched"]))
    )
    return df.select(list(OUTPUT_SCHEMA)).sort(["sample_a", "sample_b"])
