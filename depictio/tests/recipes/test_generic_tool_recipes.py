"""Catalog recipes that read a tool's own files from the data root.

The composer builds a dashboard from the catalog with no pipeline knowledge, so
a recipe for mosdepth, VCFtools, MSIsensor-pro or NGSCheckMate has to find the
tool's files by the names the tool writes. These tests lay the files out under a
pipeline layout the recipe was not written for and read them back.
"""

from __future__ import annotations

import gzip
from pathlib import Path

import polars as pl
import pytest

from depictio.recipes import execute_recipe

_VCF = "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS1\n"


def _write(path: Path, text: str, *, gz: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if gz:
        path.write_bytes(gzip.compress(text.encode()))
    else:
        path.write_text(text)


# ---------------------------------------------------------------------------
# mosdepth and VCFtools tables, found wherever the pipeline published them
# ---------------------------------------------------------------------------


def test_mosdepth_summary_is_found_in_any_layout(tmp_path: Path) -> None:
    table = "chrom\tlength\tbases\tmean\tmin\tmax\nchr1\t1000\t30000\t30.0\t0\t60\ntotal\t1000\t30000\t30.0\t0\t60\n"
    _write(tmp_path / "qc/mosdepth/S1/S1.recal.mosdepth.summary.txt", table)
    out = execute_recipe("mosdepth/summary.py", tmp_path)
    assert out["sample"].unique().to_list() == ["S1"]
    assert out["stage"].unique().to_list() == ["recal"]
    assert sorted(out["chrom"].to_list()) == ["chr1", "total"]


def test_vcftools_filter_summary_reads_sample_and_caller_from_the_name(tmp_path: Path) -> None:
    table = (
        "FILTER\tN_VARIANTS\tN_Ts\tN_Tv\tTs/Tv\nPASS\t90\t60\t30\t2.0\nLowQual\t10\t4\t6\t0.67\n"
    )
    _write(tmp_path / "stats/S1.strelka.FILTER.summary", table)
    out = execute_recipe("vcftools/filter_summary.py", tmp_path)
    assert out["sample"].unique().to_list() == ["S1"]
    assert out["caller"].unique().to_list() == ["strelka"]
    assert out.filter(pl.col("is_pass"))["pct_of_calls"].to_list() == [pytest.approx(90.0)]


def test_vcftools_tstv_by_quality_is_found_in_any_layout(tmp_path: Path) -> None:
    table = (
        "QUAL_THRESHOLD\tN_Ts_LT_QUAL_THRESHOLD\tN_Tv_LT_QUAL_THRESHOLD\tTs/Tv_LT_QUAL_THRESHOLD\t"
        "N_Ts_GT_QUAL_THRESHOLD\tN_Tv_GT_QUAL_THRESHOLD\tTs/Tv_GT_QUAL_THRESHOLD\n"
        "0.0\t0\t0\t-nan\t60\t30\t2.0\n10.0\t5\t5\t1.0\t55\t25\t2.2\n"
    )
    _write(tmp_path / "x/S1.deepvariant.TsTv.qual", table)
    out = execute_recipe("vcftools/tstv_qual.py", tmp_path)
    assert out["series"].unique().to_list() == ["S1 / deepvariant"]
    assert out["ts_tv_above"].to_list() == [pytest.approx(2.0), pytest.approx(2.2)]


# ---------------------------------------------------------------------------
# Structural variants out of any caller's VCF
# ---------------------------------------------------------------------------


def test_sv_calls_keep_structural_variants_only(tmp_path: Path) -> None:
    sv = (
        _VCF
        + "chr1\t1000\tMantaDEL:1\tACGT\t<DEL>\t50\tPASS\tEND=1500;SVTYPE=DEL;SVLEN=-500\tGT\t0/1\n"
        + "chr2\t5000\tMantaBND:2:0\tA\tA]chr3:900]\t60\tPASS\tSVTYPE=BND;MATEID=MantaBND:2:1\tGT\t0/1\n"
        + "chr3\t900\tMantaBND:2:1\tG\t[chr2:5000[G\t60\tPASS\tSVTYPE=BND;MATEID=MantaBND:2:0\tGT\t0/1\n"
    )
    snv = _VCF + "chr1\t200\t.\tA\tG\t30\tPASS\tDP=20\tGT\t0/1\n"
    candidate = _VCF + "chr1\t10\t.\tA\t<DUP>\t.\tPASS\tSVTYPE=DUP;SVLEN=100\tGT\t0/1\n"
    _write(tmp_path / "variant_calling/manta/S1/S1.manta.diploid_sv.vcf.gz", sv, gz=True)
    _write(tmp_path / "variant_calling/freebayes/S1/S1.freebayes.vcf.gz", snv, gz=True)
    _write(tmp_path / "variant_calling/manta/S1/S1.manta.candidate_sv.vcf.gz", candidate, gz=True)

    out = execute_recipe("vcf/sv_calls.py", tmp_path)
    assert out["caller"].unique().to_list() == ["manta"]
    assert sorted(out["svtype"].to_list()) == ["BND", "BND", "DEL"]
    # A breakend is two records and one event.
    assert out.filter(pl.col("primary")).height == 2
    deletion = out.filter(pl.col("svtype") == "DEL").row(0, named=True)
    assert (deletion["size_bp"], deletion["end"], deletion["link_pos"]) == (500, 1500, 1500)


def test_sv_calls_are_empty_for_a_small_variant_run(tmp_path: Path) -> None:
    # A small-variant VCF that happens to match the file name still has no SV record.
    _write(
        tmp_path / "S1.sv.vcf.gz",
        _VCF + "chr1\t200\t.\tA\tG\t30\tPASS\tDP=20\tGT\t0/1\n",
        gz=True,
    )
    with pytest.raises(ValueError, match="no structural-variant record"):
        execute_recipe("vcf/sv_calls.py", tmp_path)


# ---------------------------------------------------------------------------
# bcftools indel spectrum
# ---------------------------------------------------------------------------


def test_indel_spectrum_is_a_share_of_the_callsets_indels() -> None:
    sections = pl.DataFrame(
        {
            "sample": ["S1"] * 4,
            "caller": ["strelka"] * 4,
            "section": ["indel_length"] * 4,
            "bin": [-1.0, 1.0, 2.0, 40.0],
            "label": [None] * 4,
            "count": [60, 30, 5, 5],
        },
        schema_overrides={"label": pl.Utf8},
    )
    out = execute_recipe(
        "bcftools/indel_spectrum.py", Path("."), extra_sources={"sections": sections}
    ).sort("length")
    # The 40 bp indel is outside the +/- 20 bp window but stays in the denominator.
    assert out["length"].to_list() == [-1, 1, 2]
    assert out["fraction"].to_list() == [
        pytest.approx(0.6),
        pytest.approx(0.3),
        pytest.approx(0.05),
    ]
    assert out["indel_class"].to_list() == ["deletion", "insertion", "insertion"]


# ---------------------------------------------------------------------------
# MSIsensor-pro and NGSCheckMate
# ---------------------------------------------------------------------------


def test_msisensorpro_reads_the_summary_and_skips_the_site_tables(tmp_path: Path) -> None:
    folder = tmp_path / "variant_calling/msisensorpro/T_vs_N"
    _write(folder / "T_vs_N", "Total_Number_of_Sites\tNumber_of_Unstable_Sites\t%\n400\t24\t6.00\n")
    _write(folder / "T_vs_N_dis", "chr1 100 AAAAG 8[A] TGTTT\nchr1 200 AAAAG 9[A] TGTTT\n")
    _write(
        folder / "T_vs_N_unstable", "chr1\t100\tAAAAG\t8\t0.1\t0.2\nchr1\t200\tAAAAG\t9\t0.1\t0.2\n"
    )
    out = execute_recipe("msisensorpro/msi.py", tmp_path)
    assert out.to_dicts() == [
        {"sample": "T_vs_N", "total_sites": 400, "unstable_sites": 24, "msi_score": 6.0}
    ]


def test_ngscheckmate_labels_pairs_and_keeps_the_tools_call(tmp_path: Path) -> None:
    _write(
        tmp_path / "reports/ngscheckmate/ngscheckmate_all.txt",
        "A.ngscheckmate.vcf\tmatched\tB.ngscheckmate.vcf\t0.80\t107.5\n"
        "A.ngscheckmate.vcf\tunmatched\tC.ngscheckmate.vcf\t0.10\t98.0\n",
    )
    out = execute_recipe("ngscheckmate/matches.py", tmp_path).sort("sample_b")
    assert out["pair"].to_list() == ["A / B", "A / C"]
    assert out["is_match"].to_list() == [True, False]
    assert out["correlation"].to_list() == [pytest.approx(0.8), pytest.approx(0.1)]
