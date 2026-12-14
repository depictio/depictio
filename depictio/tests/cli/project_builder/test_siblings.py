"""Per-sample files in one folder are one collection, from a single run."""

from __future__ import annotations

import pytest

from depictio.cli.cli.utils.data_root import LocalDataRoot
from depictio.project_builder import infer, match, runs, siblings
from depictio.project_builder.assemble import DcDraft, TableProps, WildcardDraft

from ..s3_stubs import write_tree

CSV = b"sample,value\nS,1\n"
TSV = b"gene\tcount\nA\t1\n"
REPORT = b"1.5\t3\tU\tunclassified\n2.5\t4\tR\troot\n"

SAMPLES = ("SAMPLE1_PE", "SAMPLE2_PE", "SAMPLE3_SE")
TREE = {
    **{f"variants/ivar/consensus/bcftools/nextclade/{s}.csv": CSV for s in SAMPLES},
    **{f"variants/ivar/consensus/bcftools/pangolin/{s}.pangolin.csv": CSV for s in SAMPLES},
    **{f"kraken2/{s}.kraken2.report.txt": REPORT for s in SAMPLES},
    **{f"variants/ivar/{s}.tsv": TSV for s in SAMPLES},
    "variants/ivar/variants_long_table.csv": CSV,
    **{f"quast/contigs_reports/all_alignments_{s}-consensus.tsv": TSV for s in SAMPLES},
    "quast/contigs_reports/misassemblies_report.tsv": TSV,
    "quast/contigs_reports/transposed_report.tsv": TSV,
    "mosdepth/genome/all_samples.mosdepth.coverage.tsv": TSV,
    **{f"mosdepth/genome/{s}.mosdepth.coverage.tsv": TSV for s in SAMPLES},
    "lone/one.csv": CSV,
}


@pytest.fixture
def root(tmp_path):
    return LocalDataRoot(str(write_tree(tmp_path / "out", TREE)))


class TestGroups:
    def test_names_of_one_kind_form_a_group(self):
        names = [f"{s}.pangolin.csv" for s in SAMPLES]
        assert siblings.sibling_group(names[0], names) == names

    def test_a_file_of_its_own_is_no_sibling(self):
        names = [f"{s}.csv" for s in SAMPLES] + ["variants_long_table.csv"]
        assert "variants_long_table.csv" not in siblings.sibling_group("SAMPLE1_PE.csv", names)
        assert siblings.sibling_group("variants_long_table.csv", names) == []

    def test_two_tables_named_by_words_are_not_siblings(self):
        assert siblings.sibling_group("samplesheet.csv", ["samplesheet.csv", "images.csv"]) == []

    def test_an_aggregate_is_no_sample(self):
        names = ["all_samples.cov.tsv", "S1.cov.tsv", "S2.cov.tsv"]
        assert siblings.sibling_group("S1.cov.tsv", names) == ["S1.cov.tsv", "S2.cov.tsv"]

    def test_the_other_extension_is_another_group(self):
        names = ["S1_PE.csv", "S2_PE.csv", "S1_PE.tsv"]
        assert siblings.sibling_group("S1_PE.csv", names) == ["S1_PE.csv", "S2_PE.csv"]
        assert siblings.sibling_group("S1_PE.tsv", names) == []

    def test_known_sample_ids_settle_a_name_with_no_digit(self):
        names = ["ctrl.csv", "treat.csv", "notes.csv"]
        assert siblings.sibling_group("ctrl.csv", names) == []
        assert siblings.sibling_group("ctrl.csv", names, samples=["ctrl", "treat"]) == [
            "ctrl.csv",
            "treat.csv",
        ]


class TestSuggest:
    @pytest.mark.parametrize(
        "path, glob",
        [
            (
                "variants/ivar/consensus/bcftools/nextclade/SAMPLE1_PE.csv",
                "variants/ivar/consensus/bcftools/nextclade/*.csv",
            ),
            (
                "variants/ivar/consensus/bcftools/pangolin/SAMPLE2_PE.pangolin.csv",
                "variants/ivar/consensus/bcftools/pangolin/*.pangolin.csv",
            ),
            ("kraken2/SAMPLE1_PE.kraken2.report.txt", "kraken2/*.kraken2.report.txt"),
            ("variants/ivar/SAMPLE3_SE.tsv", "variants/ivar/*.tsv"),
            (
                "quast/contigs_reports/all_alignments_SAMPLE1_PE-consensus.tsv",
                "quast/contigs_reports/all_alignments_*-consensus.tsv",
            ),
        ],
    )
    def test_a_per_sample_file_is_the_scan_over_all_its_siblings(self, root, path, glob):
        suggestion = infer.suggest(root, path)
        assert suggestion["mode"] == "recursive"
        assert suggestion["glob"] == glob
        assert suggestion["path_wildcard"] is not None
        dc = DcDraft(
            tag="t",
            type="table",
            mode="recursive",
            regex=suggestion["path_wildcard"]["pattern"],
            wildcards=[WildcardDraft(**w) for w in suggestion["path_wildcard"]["wildcards"]],
            props=TableProps(format="csv", separator=","),
        )
        assert match.match_collection(root, "flat", None, dc)["count"] == 3

    def test_a_table_of_its_own_stays_one_file(self, root):
        suggestion = infer.suggest(root, "variants/ivar/variants_long_table.csv")
        assert suggestion["mode"] == "single"
        assert suggestion["path_wildcard"] is None

    def test_a_lone_file_stays_one_file(self, root):
        assert infer.suggest(root, "lone/one.csv")["mode"] == "single"

    def test_the_tag_names_the_folder_not_the_sample(self, root):
        assert (
            infer.suggest(root, "variants/ivar/consensus/bcftools/nextclade/SAMPLE1_PE.csv")["tag"]
            == "nextclade"
        )


class TestTagsDoNotCarryTheRun:
    def test_a_run_folder_is_no_part_of_a_tag(self, tmp_path):
        base = write_tree(
            tmp_path / "out", {"run_1/qc/summary.csv": CSV, "qiime2/taxonomy.tsv": TSV}
        )
        root = LocalDataRoot(str(base))
        assert infer.suggest(root, "run_1/qc/summary.csv")["tag"] == "summary"
        assert infer.suggest(root, "qiime2/taxonomy.tsv")["tag"] == "qiime2_taxonomy"


class TestOneRunOverview:
    def test_siblings_become_one_shape_each(self, tmp_path):
        files = {f"run_1/{k}": v for k, v in TREE.items()}
        root = LocalDataRoot(str(write_tree(tmp_path / "out", files)))
        overview = runs.overview(root, r"^run_\d$")
        shapes = [e["shape"] for e in overview["layout"]]
        assert "variants/ivar/consensus/bcftools/nextclade/*.csv" in shapes
        assert "kraken2/*.kraken2.report.txt" in shapes
        assert "variants/ivar/variants_long_table.csv" in shapes
        assert not any("SAMPLE1_PE" in s for s in shapes)
        assert shapes.index("variants/ivar/*.tsv") < shapes.index("kraken2/*.kraken2.report.txt")
