"""mosdepth file names carry the sample with or without a stage token.

sarek writes ``<sample>.<stage>.regions.bed.gz``; mosdepth's own default, which
methylseq, nanoseq, raredisease and circdna publish as is, is
``<prefix>.regions.bed.gz``. Both must yield a sample, or every row of a
single-token run carries a null key and every filter on it matches nothing.
"""

from __future__ import annotations

import gzip
from pathlib import Path

import polars as pl
import pytest

from depictio.catalog.mosdepth.regions import NO_STAGE
from depictio.recipes import execute_recipe


def _write_tables(root: Path, frame: pl.DataFrame, *, header: bool, compress: bool = False) -> None:
    """Write each ``source_path`` of ``frame`` as the file the recipe's glob reads.

    The recipes read mosdepth's own files from the data root, so a test lays them
    out there. A column a file does not have (a bed with no name column) is left
    out of that file, the way mosdepth leaves it out.
    """
    for path, rows in frame.partition_by("source_path", as_dict=True, include_key=False).items():
        target = root / str(path[0] if isinstance(path, tuple) else path)
        target.parent.mkdir(parents=True, exist_ok=True)
        table = rows.select([c for c in rows.columns if rows[c].null_count() < rows.height])
        text = table.write_csv(separator="\t", include_header=header)
        if compress:
            target.write_bytes(gzip.compress(text.encode()))
        else:
            target.write_text(text)


def _regions(paths: list[str]) -> pl.DataFrame:
    rows = [(p, "chr1", "0", "1000", "30.0") for p in paths]
    return pl.DataFrame(
        rows, schema=["source_path", "chrom", "start", "end", "coverage"], orient="row"
    )


def test_regions_read_the_depth_after_a_named_capture_bed(tmp_path: Path) -> None:
    # A capture bed with a name column makes mosdepth write `chrom start end name
    # depth`: the four declared columns put the gene names in `coverage` and the
    # depth in a fifth. Read as coverage, every window of a real exome came out 0.
    named = pl.DataFrame(
        [
            ("T.recal.regions.bed.gz", "chr1", "0", "100", "ref|DDX11L1", "72.0"),
            ("T.recal.regions.bed.gz", "chr1", "200", "500", "ref|WASH7P", "40.0"),
        ],
        schema=["source_path", "chrom", "start", "end", "coverage", "column_5"],
        orient="row",
    )
    plain = _regions(["N.recal.regions.bed.gz"])
    frame = pl.concat([named, plain], how="diagonal")
    _write_tables(tmp_path, frame, header=False, compress=True)
    out = execute_recipe("mosdepth/regions.py", tmp_path)
    depth = dict(zip(out["sample"], out["value"], strict=True))
    assert depth["T"] == pytest.approx((100 * 72.0 + 300 * 40.0) / 400)
    assert depth["N"] == pytest.approx(30.0)


def _summary(paths: list[str]) -> pl.DataFrame:
    rows = [(p, "chr1", "1000", "30000", "30.0", "0", "60") for p in paths]
    return pl.DataFrame(
        rows,
        schema=["source_path", "chrom", "length", "bases", "mean", "min", "max"],
        orient="row",
    )


def test_regions_reads_both_spellings(tmp_path: Path) -> None:
    _write_tables(
        tmp_path,
        _regions(["a/SAMPLE_A.regions.bed.gz", "b/NA12878.md.regions.bed.gz"]),
        header=False,
        compress=True,
    )
    out = execute_recipe("mosdepth/regions.py", tmp_path).sort("sample")
    assert out["sample"].to_list() == ["NA12878", "SAMPLE_A"]
    assert out["stage"].to_list() == ["md", NO_STAGE]
    assert out["sample_stage"].to_list() == ["NA12878 (md)", f"SAMPLE_A ({NO_STAGE})"]


def test_summary_reads_both_spellings(tmp_path: Path) -> None:
    _write_tables(
        tmp_path,
        _summary(["SAMPLE_A.mosdepth.summary.txt", "NA12878.recal.mosdepth.summary.txt"]),
        header=True,
    )
    out = execute_recipe("mosdepth/summary.py", tmp_path).sort("sample")
    assert out["sample"].to_list() == ["NA12878", "SAMPLE_A"]
    assert out["stage"].to_list() == ["recal", NO_STAGE]


def test_xy_check_names_the_columns_it_needs(tmp_path: Path) -> None:
    (tmp_path / "mosdepth-xy-coverage-plot.txt").write_text(
        "Sample\tchrX\tchrY\nS1.md\t30.0\t1.0\n"
    )
    with pytest.raises(ValueError, match="Chromosome X"):
        execute_recipe("mosdepth/xy_sex_check.py", tmp_path)
