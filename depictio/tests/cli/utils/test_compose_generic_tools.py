"""The composer captures a tool's files from the catalog alone.

Recipes whose input is a raw collection the composer cannot build (a table that
needs the path of the file each row came from) were left out with "needs the
'<x>_raw' collection, not found". The tools below read their own files, so the
composer only has to recognise them.
"""

from __future__ import annotations

import gzip
from pathlib import Path

from depictio.cli.cli.utils.compose import compose_run

_VCF = "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS1\n"


def _put(root: Path, rel: str, text: str, *, gz: bool = False) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(gzip.compress(text.encode())) if gz else target.write_text(text)


def _run(tmp_path: Path) -> Path:
    _put(
        tmp_path,
        "reports/mosdepth/S1/S1.recal.mosdepth.summary.txt",
        "chrom\tlength\tbases\tmean\tmin\tmax\nchr1\t1000\t30000\t30.0\t0\t60\ntotal\t1000\t30000\t30.0\t0\t60\n",
    )
    _put(
        tmp_path,
        "reports/mosdepth/S1/S1.recal.regions.bed.gz",
        "chr1\t0\t500\t31.0\nchr1\t500\t1000\t29.0\n",
        gz=True,
    )
    _put(
        tmp_path,
        "reports/vcftools/strelka/S1/S1.strelka.FILTER.summary",
        "FILTER\tN_VARIANTS\tN_Ts\tN_Tv\tTs/Tv\nPASS\t90\t60\t30\t2.0\nLowQual\t10\t4\t6\t0.67\n",
    )
    _put(
        tmp_path,
        "reports/vcftools/strelka/S1/S1.strelka.TsTv.qual",
        "QUAL_THRESHOLD\tN_Ts_LT_QUAL_THRESHOLD\tN_Tv_LT_QUAL_THRESHOLD\tTs/Tv_LT_QUAL_THRESHOLD\t"
        "N_Ts_GT_QUAL_THRESHOLD\tN_Tv_GT_QUAL_THRESHOLD\tTs/Tv_GT_QUAL_THRESHOLD\n"
        "0.0\t0\t0\t-nan\t60\t30\t2.0\n",
    )
    _put(
        tmp_path,
        "variant_calling/manta/S1/S1.manta.diploid_sv.vcf.gz",
        _VCF + "chr1\t1000\tMantaDEL:1\tACGT\t<DEL>\t50\tPASS\tEND=1500;SVTYPE=DEL;SVLEN=-500\tGT\t0/1\n",
        gz=True,
    )
    _put(
        tmp_path,
        "variant_calling/msisensorpro/T_vs_N/T_vs_N",
        "Total_Number_of_Sites\tNumber_of_Unstable_Sites\t%\n400\t24\t6.00\n",
    )
    _put(
        tmp_path,
        "reports/ngscheckmate/ngscheckmate_all.txt",
        "A.ngscheckmate.vcf\tmatched\tB.ngscheckmate.vcf\t0.80\t107.5\n",
    )
    return tmp_path


def test_tools_that_read_their_own_files_are_captured(tmp_path: Path) -> None:
    composition = compose_run(_run(tmp_path))
    tags = {c.tag for c in composition.collections}
    assert {
        "mosdepth_summary",
        "mosdepth_regions",
        "vcftools_filter_summary",
        "vcftools_tstv_qual",
        "vcf_sv_calls",
        "msisensorpro_msi",
        "ngscheckmate_matches",
    } <= tags
