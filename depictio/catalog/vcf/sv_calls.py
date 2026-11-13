"""One row per structural-variant record a caller wrote into its VCF.

Reads the structural-variant callers' VCFs itself, one line per row, and
keeps the records that are structural variants, parsed by
``depictio.recipes.lib.vcf.sv_to_long``: type (``SVTYPE``), length (``SVLEN``)
and end (``END``) next to the locus, the quality and the FILTER.

The files are found by the name Manta gives its structural-variant callsets
(``diploid_sv``, ``somatic_sv``, ``tumor_sv``, or ``diploidSV``, ``somaticSV``,
``tumorSV``). They are read on their own rather than from the ``vcf_calls_raw``
scan of ``vcf/variants.py``, which holds every caller's VCF, small variants
included, and whose scan a composer builds from whichever recipe asks for it
first. A caller that names its VCF otherwise (TIDDIT's ``<prefix>.tiddit.vcf.gz``)
is not matched.

A record is a structural variant when it says so itself: an ``SVTYPE`` in its
INFO, a symbolic ALT (``<DEL>``, ``<DUP>``...) or a breakend ALT. A
small-variant caller's VCF has none of these, so its rows stay in
``vcf_variants`` alone, and the recipe needs no list of caller names. Callers'
pre-genotype candidate files (Manta's ``candidate_sv``, ``candidateSV``,
``candidateSmallIndels``) are not a callset and are left out.

Records are kept as written, so a breakend (BND) is two rows, one per side.
``primary`` is true on one record of each event; a count of events filters on
it. ``link_chrom`` / ``link_pos`` are the far end of an event, for the genome
chord: the mate of a breakend, the end of a deletion, duplication or inversion.
They are null on the second record of a breakend (one chord per event) and on
an insertion, which has a single locus.

A run whose VCFs hold no structural variant has nothing to show, so the recipe
raises and the collection, being optional, is skipped.
"""

from __future__ import annotations

import polars as pl

from depictio.models.models.transforms import RecipeSource
from depictio.recipes.lib.vcf import SOURCE_PATH_COL, sv_to_long

#: A VCF read one whole line per row, header lines dropped. No VCF line holds the
#: separator, so the line lands whole in ``raw_line``.
_LINES = {
    "separator": "\x1f",
    "has_header": False,
    "new_columns": ["raw_line"],
    "comment_prefix": "#",
    "quote_char": None,
    "infer_schema_length": 0,
    "truncate_ragged_lines": True,
}

# INPUT SCHEMA: the columns each source must contain, checked before transform().
SOURCES: list[RecipeSource] = [
    RecipeSource(
        ref="calls",
        # Manta names its structural-variant callsets `<prefix>.diploid_sv`,
        # `.somatic_sv` and `.tumor_sv` (`diploidSV`, `somaticSV`, `tumorSV` in its
        # own output folder): one pattern, no list of caller names.
        glob_pattern="**/*[sS][vV].vcf.gz",
        format="csv",
        read_kwargs=_LINES,
        source_path=SOURCE_PATH_COL,
        input_schema={"raw_line": pl.Utf8, "source_path": pl.Utf8},
    ),
]

# OUTPUT SCHEMA: the columns transform() returns, checked after it.
OUTPUT_SCHEMA: dict[str, type[pl.DataType]] = {
    "sample": pl.Utf8,
    "caller": pl.Utf8,
    "chrom": pl.Utf8,
    "pos": pl.Int64,
    "end": pl.Int64,
    "svtype": pl.Utf8,
    "svlen": pl.Int64,
    "size_bp": pl.Int64,
    "qual": pl.Float64,
    "filter_status": pl.Utf8,
    "is_pass": pl.Boolean,
    "imprecise": pl.Boolean,
    "primary": pl.Boolean,
    "mate_chrom": pl.Utf8,
    "mate_pos": pl.Int64,
    "link_chrom": pl.Utf8,
    "link_pos": pl.Int64,
}

#: A caller's pre-genotype candidate files, named so by Manta.
_CANDIDATE_RE = r"(?i)candidate"
#: The event types an SVTYPE or a symbolic ALT names; anything else (``NON_REF``,
#: ``*``) is a placeholder of a small-variant caller, not a structural variant.
_SV_TYPES = ["DEL", "DUP", "INS", "INV", "BND", "CNV", "TRA", "CPX", "TANDEM"]


def transform(sources: dict[str, pl.DataFrame]) -> pl.DataFrame:
    """Parse the structural-variant records of the scanned VCF lines into one row each."""
    name = pl.col(SOURCE_PATH_COL).str.split("/").list.last()
    raw = sources["calls"].filter(~name.str.contains(_CANDIDATE_RE))
    out = sv_to_long(raw).filter(
        pl.col("svtype").is_in(_SV_TYPES) | pl.col("svtype").str.starts_with("DUP")
    )
    if out.is_empty():
        raise ValueError("vcf sv_calls: no structural-variant record among the scanned VCFs")
    linked = pl.col("primary") & (pl.col("svtype") != "INS")
    out = out.with_columns(
        pl.when(linked)
        .then(pl.coalesce(pl.col("mate_chrom"), pl.col("chrom")))
        .alias("link_chrom"),
        pl.when(linked).then(pl.coalesce(pl.col("mate_pos"), pl.col("end"))).alias("link_pos"),
    )
    return out.select(list(OUTPUT_SCHEMA)).sort(["sample", "caller", "chrom", "pos"])
