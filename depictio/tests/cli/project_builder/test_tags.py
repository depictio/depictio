"""Tags from the tool or the meaningful folder, and recognition that needs the path."""

from __future__ import annotations

import pytest

from depictio.cli.cli.utils.compose import match_files
from depictio.cli.cli.utils.data_root import LocalDataRoot
from depictio.project_builder import infer

from ..s3_stubs import write_tree

T = b"a\tb\n1\t2\n"
C = b"a,b\n1,2\n"
S = ("SAMPLE1_PE", "SAMPLE2_PE", "SAMPLE3_SE")
TREE = {
    **{f"run_1/variants/ivar/consensus/bcftools/nextclade/{s}.csv": C for s in S},
    **{f"run_1/variants/ivar/consensus/bcftools/pangolin/{s}.pangolin.csv": C for s in S},
    **{f"run_1/variants/bowtie2/mosdepth/genome/{s}.mosdepth.summary.txt": T for s in S},
    "run_1/variants/bowtie2/mosdepth/genome/all_samples.mosdepth.coverage.tsv": T,
    "run_1/variants/bowtie2/mosdepth/genome/all_samples.mosdepth.heatmap.tsv": T,
    "run_1/variants/ivar/consensus/bcftools/nextclade/report.csv": C,
    **{f"run_1/quast/contigs_reports/all_alignments_{s}-consensus.tsv": T for s in S},
    "overall_summary.tsv": T,
    "run_1/variants/ivar/variants_long_table.csv": C,
}


@pytest.fixture
def root(tmp_path):
    return LocalDataRoot(str(write_tree(tmp_path / "out", TREE)))


def tag(root, rel, runs=False):
    return infer.suggest(root, rel, runs=runs, runs_regex=r"^run_\d$" if runs else None)["tag"]


class TestTags:
    @pytest.mark.parametrize(
        "rel, expected",
        [
            ("run_1/variants/ivar/consensus/bcftools/nextclade/SAMPLE1_PE.csv", "nextclade"),
            ("run_1/variants/ivar/consensus/bcftools/pangolin/SAMPLE2_PE.pangolin.csv", "pangolin"),
            (
                "run_1/variants/bowtie2/mosdepth/genome/all_samples.mosdepth.coverage.tsv",
                "mosdepth_coverage",
            ),
            (
                "run_1/variants/bowtie2/mosdepth/genome/all_samples.mosdepth.heatmap.tsv",
                "mosdepth_heatmap",
            ),
            (
                "run_1/variants/bowtie2/mosdepth/genome/SAMPLE1_PE.mosdepth.summary.txt",
                "mosdepth_summary",
            ),
            ("run_1/variants/ivar/variants_long_table.csv", "variants_long_table"),
        ],
    )
    def test_flat_and_runs(self, root, rel, expected):
        for runs in (False, True):
            assert tag(root, rel, runs) == expected

    def test_never_the_run_or_a_sample(self, root):
        for rel in TREE:
            if rel.endswith((".csv", ".tsv", ".txt")):
                for runs in (False, True):
                    value = tag(root, rel, runs)
                    assert not value.startswith("run_1"), (rel, value)
                    assert "sample1" not in value, (rel, value)

    def test_a_name_that_says_nothing_takes_the_recognised_tool(self, root):
        assert (
            tag(root, "run_1/variants/ivar/consensus/bcftools/nextclade/report.csv") == "nextclade"
        )


class TestRecognitionNeedsContext:
    def _tools(self, root, rel):
        return {c["tool_id"] for c in infer.suggest(root, rel)["catalog"]}

    def test_a_loose_alternate_glob_does_not_recognise_a_mosdepth_summary(self, root):
        tools = self._tools(
            root, "run_1/variants/bowtie2/mosdepth/genome/SAMPLE1_PE.mosdepth.summary.txt"
        )
        assert "genomescope" not in tools
        # By its path alone the file still names its tool (the badge also asks
        # for the columns, see TestRecognitionNeedsColumns).
        assert "mosdepth" in {
            m.tool_id
            for m in match_files(
                ["run_1/variants/bowtie2/mosdepth/genome/SAMPLE1_PE.mosdepth.summary.txt"],
                strict=True,
            )
        }

    def test_a_bare_extension_glob_recognises_nothing(self, root):
        assert self._tools(root, "overall_summary.tsv") == set()

    def test_quast_files_are_not_ivar(self, root):
        assert "ivar" not in self._tools(
            root, "run_1/quast/contigs_reports/all_alignments_SAMPLE1_PE-consensus.tsv"
        )


class TestRecognitionNeedsColumns:
    """An output a recipe makes recognises a raw table only when its columns feed
    some of the output's renders."""

    REL = "run_1/variants/ivar/consensus/bcftools/nextclade/SAMPLE1_PE.csv"

    def _outputs(self, columns):
        return {
            m.output_id for m in match_files([self.REL], strict=True, columns_of=lambda _p: columns)
        }

    def test_the_columns_of_the_recipe_output_recognise_it(self):
        assert "nextclade_report" in self._outputs(
            ["clade", "coverage", "qc_overallStatus", "totalMissing", "seqName"]
        )

    def test_a_table_feeding_no_render_is_not_recognised(self):
        assert "nextclade_report" not in self._outputs(["foo", "bar"])

    def test_a_table_feeding_some_renders_is_recognised_for_those(self):
        found = [
            m
            for m in match_files(
                [self.REL], strict=True, columns_of=lambda _p: ["clade", "coverage"]
            )
            if m.output_id == "nextclade_report"
        ]
        assert [m.renders for m in found] == [["card", "table", "card"]]

    def test_unknown_columns_recognise_no_recipe_output(self):
        assert "nextclade_report" not in self._outputs(None)

    def test_without_the_rule_the_path_alone_decides(self):
        assert "nextclade_report" in {m.output_id for m in match_files([self.REL], strict=True)}
