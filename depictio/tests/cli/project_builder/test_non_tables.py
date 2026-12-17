"""Not everything of a pipeline's output folder is a table."""

from __future__ import annotations

import pytest

from depictio.cli.cli.utils.data_root import LocalDataRoot
from depictio.project_builder import infer

from ..s3_stubs import write_tree

TREE = {
    "report.html": b"<html></html>",
    "multiqc_report.htm": b"<html></html>",
    "params.json": b'{"a": 1}',
    "versions.yml": b"a: 1\n",
    "versions.yaml": b"a: 1\n",
    "run.log": b"line\n",
    "guide.pdf": b"%PDF",
    "bundle.zip": b"PK",
    "genes.gff": b"##gff-version 3\nchr1\t.\tgene\t1\t2\t.\t+\t.\tID=g\n",
    "genes.gtf": b"chr1\t.\tgene\t1\t2\t.\t+\t.\tgene_id g\n",
    "reads.fastq.gz": b"\x1f\x8b",
    "reads.fq": b"@r\nA\n+\nI\n",
    "ref.fa.gz": b"\x1f\x8b",
    "aln.bai": b"BAI",
    "aln.cram": b"CRAM",
    "notes.txt": b"just a few words\nand a second line of them\n",
    "table.txt": b"a\tb\n1\t2\n3\t4\n",
    "table_commas.txt": b"a,b\n1,2\n3,4\n",
    "noext": b"hello world\n",
    "grid.tsv": b"a\tb\n1\t2\n",
    "grid.csv": b"a,b\n1,2\n",
    "tree.nwk": b"((a,b),c);",
    "x.vcf.gz": b"x",
    "x.bam": b"x",
    "ref.fasta": b">a\nAC\n",
}


@pytest.fixture
def folder(tmp_path):
    return LocalDataRoot(str(write_tree(tmp_path / "out", TREE)))


@pytest.mark.parametrize(
    "name, label",
    [
        ("report.html", "html"),
        ("multiqc_report.htm", "html"),
        ("params.json", "json"),
        ("versions.yml", "yaml"),
        ("versions.yaml", "yaml"),
        ("run.log", "log"),
        ("guide.pdf", "pdf"),
        ("bundle.zip", "zip"),
        ("genes.gff", "gff"),
        ("genes.gtf", "gtf"),
        ("reads.fastq.gz", "fastq"),
        ("reads.fq", "fastq"),
        ("ref.fa.gz", "fasta"),
        ("aln.bai", "bai"),
        ("aln.cram", "cram"),
    ],
)
def test_a_file_no_table_reads_gets_a_verdict_and_no_type(folder, name, label):
    suggestion = infer.suggest(folder, name)
    assert suggestion["type"] is None
    assert suggestion["reason"] == f"not a table ({label})"
    assert suggestion["mode"] == "single"


def test_a_txt_is_read_before_it_is_called_a_table(folder):
    assert infer.suggest(folder, "notes.txt")["type"] is None
    assert infer.suggest(folder, "notes.txt")["reason"] == "not a table (txt)"
    tab = infer.suggest(folder, "table.txt")
    assert (tab["type"], tab["format"], tab["separator"]) == ("table", "tsv", "\t")
    commas = infer.suggest(folder, "table_commas.txt")
    assert (commas["type"], commas["format"], commas["separator"]) == ("table", "csv", ",")


def test_a_file_with_no_extension_is_sniffed_too(folder):
    suggestion = infer.suggest(folder, "noext")
    assert suggestion["type"] is None
    assert "not a table" in suggestion["reason"]


def test_the_types_that_read_such_files_are_kept(folder):
    assert infer.suggest(folder, "tree.nwk")["type"] == "phylogeny"
    assert infer.suggest(folder, "x.vcf.gz")["type"] in ("indexed_file", "genomic_tracks")
    assert infer.suggest(folder, "x.bam")["type"] in ("indexed_file", "genomic_tracks")
    assert infer.suggest(folder, "ref.fasta")["type"] in ("indexed_file", "genomic_tracks")
    assert infer.suggest(folder, "grid.tsv")["type"] == "table"
    assert infer.suggest(folder, "grid.csv")["type"] == "table"
    assert infer.suggest(folder, "grid.csv")["reason"] is None
