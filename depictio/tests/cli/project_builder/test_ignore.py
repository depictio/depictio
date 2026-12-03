"""The default ignore list: pipeline bookkeeping is not a layout to read."""

from __future__ import annotations

import pytest

from depictio.cli.cli.utils.data_root import LocalDataRoot
from depictio.project_builder import ignore, infer, runs, tree

from ..s3_stubs import write_tree

GOOD = b"a\tb\n1\t2\n"


@pytest.mark.parametrize(
    "rel, is_dir, expected",
    [
        ("pipeline_info", True, "pipeline_info/"),
        ("pipeline_info/params.json", False, "pipeline_info/"),
        ("work", True, "work/"),
        ("work/ab/cd/out.tsv", False, "work/"),
        (".nextflow.log", False, ".nextflow*"),
        ("run.log", False, "*.log"),
        ("report.html", False, "*.html"),
        ("a/b/guide.pdf", False, "*.pdf"),
        ("pkg.zip", False, "*.zip"),
        ("aln/S1.bam", False, "*.bam"),
        ("aln/S1.bam.bai", False, "*.bai"),
        ("pangolin_db", True, "*_db/"),
        ("pangolin/pangolin_db/data/alias_key.csv", False, "*_db/"),
        ("multiqc/multiqc_data/multiqc_citations.txt", False, "multiqc_data/"),
        ("multiqc/multiqc_data/multiqc.parquet", False, None),
        ("multiqc/multiqc_data", True, None),
        ("variants/S1.tsv", False, None),
        ("qiime2/rel-table-2.tsv", False, None),
        ("database/x.tsv", False, None),
    ],
)
def test_the_rules(rel, is_dir, expected):
    assert ignore.ignored_reason(rel, is_dir=is_dir) == expected


def test_large_is_by_size():
    assert ignore.is_large(ignore.LARGE_BYTES + 1) is True
    assert ignore.is_large(ignore.LARGE_BYTES) is False
    assert ignore.is_large(None) is False


TREE = {
    "pipeline_info/params.json": b"{}",
    "work/aa/x.tsv": GOOD,
    "report.html": b"<html/>",
    "S1.bam": b"x",
    "multiqc/multiqc_data/multiqc.parquet": b"PAR1",
    "multiqc/multiqc_data/multiqc_sources.txt": b"a\tb\n",
    "variants/S1.tsv": GOOD,
}


@pytest.fixture
def root(tmp_path):
    return LocalDataRoot(str(write_tree(tmp_path / "out", TREE)))


def test_the_tree_marks_ignored_entries(root):
    top = {e["name"]: e for e in tree.list_folder(root)["entries"]}
    assert top["pipeline_info"]["ignored"] == "pipeline_info/"
    assert top["work"]["ignored"] == "work/"
    assert top["report.html"]["ignored"] == "*.html"
    assert top["S1.bam"]["ignored"] == "*.bam"
    assert top["variants"]["ignored"] is None
    inner = {e["name"]: e for e in tree.list_folder(root, "multiqc/multiqc_data")["entries"]}
    assert inner["multiqc.parquet"]["ignored"] is None
    assert inner["multiqc_sources.txt"]["ignored"] == "multiqc_data/"
    assert tree.list_folder(root, "pipeline_info")["entries"][0]["ignored"] == "pipeline_info/"


def test_the_tree_marks_a_large_file(monkeypatch, root):
    monkeypatch.setattr(ignore, "LARGE_BYTES", 5)
    top = {e["name"]: e for e in tree.list_folder(root, "variants")["entries"]}
    assert top["S1.tsv"]["large"] is True


def test_suggest_says_when_a_file_is_ignored(root):
    suggestion = infer.suggest(root, "work/aa/x.tsv")
    assert suggestion["ignored"] == "work/"
    assert infer.suggest(root, "variants/S1.tsv")["ignored"] is None
    assert infer.suggest(root, "variants/S1.tsv")["large"] is False


RUN_TREE = {
    f"run_{n}/{path}": body
    for n in (1, 2)
    for path, body in {
        "pipeline_info/params.json": b"{}",
        "work/aa/x.tsv": GOOD,
        "variants/summary.tsv": GOOD,
        "variants/notes.txt": b"free text only\nmore of it\n",
        "variants/S1.bam": b"x",
        "report.html": b"<html/>",
        "multiqc/multiqc_data/multiqc.parquet": b"PAR1",
        "multiqc/multiqc_data/multiqc_data.json": b"{}",
        "params.json": b"{}",
        "table.csv": b"a,b\n1,2\n",
    }.items()
}


def test_the_runs_overview_leaves_ignored_files_aside_and_sorts_by_table_ness(tmp_path):
    root = LocalDataRoot(str(write_tree(tmp_path / "out", RUN_TREE)))
    overview = runs.overview(root, r"^run_\d$")
    shapes = [e["shape"] for e in overview["layout"]]
    assert not any(
        "pipeline_info" in s or "work" in s or s.endswith((".html", ".bam")) for s in shapes
    )
    assert "multiqc/multiqc_data/multiqc_data.json" not in shapes
    assert overview["ignored_files"] > 0
    kinds = {e["shape"]: e["kind"] for e in overview["layout"]}
    assert kinds["variants/summary.tsv"] == "table"
    assert kinds["table.csv"] == "table"
    assert kinds["multiqc/multiqc_data/multiqc.parquet"] == "multiqc"
    assert kinds["variants/notes.txt"] == "maybe_table"
    assert kinds["params.json"] == "not_table"
    ranks = [e["rank"] for e in overview["layout"]]
    assert ranks == sorted(ranks)
    json_entry = next(e for e in overview["layout"] if e["shape"] == "params.json")
    assert json_entry["reason"] == "not a table (json)"


def test_a_large_shape_is_flagged(monkeypatch, tmp_path):
    root = LocalDataRoot(str(write_tree(tmp_path / "out", RUN_TREE)))
    monkeypatch.setattr(ignore, "LARGE_BYTES", 5)
    overview = runs.overview(root, r"^run_\d$")
    assert all(e["large"] for e in overview["layout"] if e["shape"] == "variants/summary.tsv")
