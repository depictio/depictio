"""Wildcards named by what they capture, and the folders that are not samples."""

from __future__ import annotations

import re

import pytest

from depictio.cli.cli.utils.data_root import LocalDataRoot
from depictio.project_builder import infer, match
from depictio.project_builder.assemble import DcDraft, TableProps, WildcardDraft

from ..s3_stubs import write_tree

TSV = b"gene\tcount\nA\t1\n"
CSV = b"a,b\n1,2\n"
SAMPLES = ("SAMPLE1_PE", "SAMPLE2_PE", "SAMPLE3_SE")

TREE = {
    "run_1/variants/bowtie2/mosdepth/genome/all_samples.mosdepth.coverage.tsv": TSV,
    "run_1/variants/bowtie2/mosdepth/amplicon/all_samples.mosdepth.coverage.tsv": TSV,
    **{f"run_1/variants/bowtie2/mosdepth/genome/{s}.mosdepth.coverage.tsv": TSV for s in SAMPLES},
    **{
        f"run_1/variants/ivar/snpeff/bcftools_stats/{s}.snpeff.bcftools_stats.txt": TSV
        for s in SAMPLES
    },
    **{f"run_1/variants/ivar/bcftools_stats/{s}.bcftools_stats.txt": TSV for s in SAMPLES},
    **{f"run_1/quast/contigs_reports/all_alignments_{s}-consensus.tsv": TSV for s in SAMPLES},
    "run_1/qiime2/barplot/level-2.csv": CSV,
    "run_1/qiime2/barplot/level-3.csv": CSV,
    "run_2/variants/ivar/snpeff/bcftools_stats/S9.snpeff.bcftools_stats.txt": TSV,
}


@pytest.fixture
def root(tmp_path):
    return LocalDataRoot(str(write_tree(tmp_path / "out", TREE)))


def _dc(suggestion, fmt="tsv", sep="\t"):
    return DcDraft(
        tag="t",
        type="table",
        mode="recursive",
        regex=suggestion["path_wildcard"]["pattern"],
        wildcards=[WildcardDraft(**w) for w in suggestion["path_wildcard"]["wildcards"]],
        props=TableProps(format=fmt, separator=sep),
    )


class TestNames:
    @pytest.mark.parametrize(
        "values, kwargs, expected",
        [
            (["SAMPLE1_PE", "SAMPLE2_PE"], {}, "sample"),
            (["SRR123", "SRR456"], {}, "sample"),
            (["ERR9", "ERR10"], {}, "sample"),
            (["x1", "y2"], {"known": {"x1", "y2"}}, "sample"),
            (["ctrl", "treat"], {"known": {"ctrl"}}, "sample"),
            (["2", "3"], {"prefix": "level-"}, "level"),
            (["genome", "amplicon"], {"in_folder": True, "parent": "mosdepth"}, "mosdepth"),
            (["genome", "amplicon"], {"in_folder": True}, "group"),
            (["2", "3"], {}, "part"),
            ([], {}, "sample"),
        ],
    )
    def test_by_what_it_captures(self, values, kwargs, expected):
        assert infer.wildcard_name(values, **kwargs) == expected


class TestFalseSampleFolder:
    def test_a_folder_named_in_the_file_name_stays_fixed(self, root):
        path = "run_1/variants/ivar/snpeff/bcftools_stats/SAMPLE1_PE.snpeff.bcftools_stats.txt"
        answer = infer.suggest(root, path, runs=True, runs_regex=r"^run_\d$")
        # snpeff and bcftools_stats are in the file name but are folders of the
        # layout, not samples: only the file name varies.
        assert answer["glob"].startswith("variants/ivar/snpeff/bcftools_stats/*")
        assert [w["name"] for w in answer["path_wildcard"]["wildcards"]] == ["sample"]

    def test_the_run_alternatives_are_one_scan(self, root):
        path = "run_1/variants/bowtie2/mosdepth/genome/all_samples.mosdepth.coverage.tsv"
        answer = infer.suggest(root, path, runs=True, runs_regex=r"^run_\d$")
        assert answer["glob"] == "variants/bowtie2/mosdepth/*/all_samples.mosdepth.coverage.tsv"

    def test_the_two_mosdepth_folders_are_alternatives_of_the_parent_name(self, root):
        answer = infer.suggest(
            root, "run_1/variants/bowtie2/mosdepth/genome/all_samples.mosdepth.coverage.tsv"
        )
        assert (
            answer["glob"] == "run_1/variants/bowtie2/mosdepth/*/all_samples.mosdepth.coverage.tsv"
        )
        assert [w["name"] for w in answer["path_wildcard"]["wildcards"]] == ["mosdepth"]
        assert "{mosdepth}" in answer["path_wildcard"]["pattern"]


class TestKeptOutOfTheValue:
    def test_the_shared_prefix_stays_literal(self, root):
        answer = infer.suggest(
            root, "run_1/quast/contigs_reports/all_alignments_SAMPLE1_PE-consensus.tsv"
        )
        assert answer["path_wildcard"]["pattern"] == (
            r"^run_1/quast/contigs_reports/all_alignments_{sample}\-consensus\.tsv$"
        )
        found = match.match_collection(root, "flat", None, _dc(answer))
        assert found["count"] == 3

    def test_a_word_before_a_number_names_the_wildcard(self, root):
        answer = infer.suggest(root, "run_1/qiime2/barplot/level-2.csv")
        assert answer["glob"] == "run_1/qiime2/barplot/level-*.csv"
        assert [w["name"] for w in answer["path_wildcard"]["wildcards"]] == ["level"]
        assert answer["path_wildcard"]["pattern"] == r"^run_1/qiime2/barplot/level\-{level}\.csv$"


class TestAggregates:
    def test_all_samples_is_left_out_of_a_per_sample_scan(self, root):
        answer = infer.suggest(
            root, "run_1/variants/bowtie2/mosdepth/genome/SAMPLE1_PE.mosdepth.coverage.tsv"
        )
        assert answer["glob"] == "run_1/variants/bowtie2/mosdepth/genome/*.mosdepth.coverage.tsv"
        wildcard = answer["path_wildcard"]["wildcards"][0]
        assert wildcard["name"] == "sample"
        assert "all_samples" in wildcard["regex"]
        found = match.match_collection(root, "flat", None, _dc(answer))
        assert sorted(found["files"]) == [
            f"run_1/variants/bowtie2/mosdepth/genome/{s}.mosdepth.coverage.tsv" for s in SAMPLES
        ]
        regex = re.compile(
            answer["path_wildcard"]["pattern"].replace("{sample}", f"({wildcard['regex']})")
        )
        assert not regex.match(
            "run_1/variants/bowtie2/mosdepth/genome/all_samples.mosdepth.coverage.tsv"
        )
