"""The builder's first guess for a picked file: type, scan rule, format and catalog matches."""

from __future__ import annotations

import re

import pytest

from depictio.cli.cli.utils.compose import glob_regex
from depictio.project_builder import infer
from depictio.project_builder.errors import BuilderRefused

from ..s3_stubs import write_tree

# ── file type and format ─────────────────────────────────────────────────────


class TestGuessType:
    @pytest.mark.parametrize(
        ("name", "dc_type"),
        [
            ("multiqc.parquet", "multiqc"),
            # Only the parquet is the MultiQC data collection; any other parquet is a table.
            ("data.parquet", "table"),
            ("multiqc_report.html", "table"),
            ("tree.nwk", "phylogeny"),
            ("tree.newick", "phylogeny"),
            ("tree.tree", "phylogeny"),
            ("tree.nex", "phylogeny"),
            ("tree.nexus", "phylogeny"),
            ("areas.geojson", "geojson"),
            ("S1.vcf.gz", "indexed_file"),
            ("calls.bcf", "table"),  # BCF is not a GenomeSpy lazy source
            ("S1.bam", "indexed_file"),
            ("cov.bw", "indexed_file"),
            ("cov.bigwig", "indexed_file"),
            ("peaks.bb", "indexed_file"),
            ("peaks.bigbed", "indexed_file"),
            ("gm12878.hic", "indexed_file"),
            ("genes.gff3.gz", "indexed_file"),
            ("genes.gff.gz", "indexed_file"),
            ("ref.fa", "indexed_file"),
            ("ref.fasta", "indexed_file"),
            ("regions.bed.gz", "indexed_file"),
            ("samplesheet.csv", "table"),
            ("quant.tsv", "table"),
            ("notes.txt", "table"),
            ("unknown.xyz", "table"),
            # Case never changes what a file is.
            ("TREE.NWK", "phylogeny"),
            ("S1.VCF.GZ", "indexed_file"),
        ],
    )
    def test_by_name(self, name, dc_type):
        assert infer.guess_type(name) == dc_type

    def test_it_guesses_every_type_but_image_which_only_the_user_picks(self):
        names = [
            "multiqc.parquet",
            "t.nwk",
            "a.geojson",
            "a.vcf.gz",
            "a.csv",
            "photo.png",
            "cells.ome.tif",
            "s1.zarr",
        ]
        guessed = {infer.guess_type(n) for n in names}
        # A track file is an indexed file by name; a genomic tracks collection
        # is offered for it only where this Depictio has one (see suggest).
        assert guessed == set(infer.DC_TYPES) - {"image", "genomic_tracks"}


class TestFormats:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("a.csv", ("csv", ",")),
            ("a.tsv", ("tsv", "\t")),
            ("a.tab", ("tsv", "\t")),
            ("a.txt", ("tsv", "\t")),
            ("a.parquet", ("parquet", None)),
            # A gzipped table is read through the suffix under the .gz.
            ("a.tsv.gz", ("tsv", "\t")),
            ("a.csv.gz", ("csv", ",")),
            ("A.CSV", ("csv", ",")),
            ("a.bin", (None, None)),
            ("a.gz", (None, None)),
            ("noextension", (None, None)),
        ],
    )
    def test_table_format(self, name, expected):
        assert infer.table_format(name) == expected

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("S1.vcf.gz", "vcf"),
            ("S1.VCF.GZ", "vcf"),
            ("S1.bam", "bam"),
            ("cov.bw", "bigwig"),
            ("peaks.bigbed", "bigbed"),
            ("gm12878.hic", "hic"),
            ("genes.gff3.gz", "gff3"),
            ("genes.gff.gz", "gff3"),
            ("ref.fasta", "fasta"),
            ("regions.bed.gz", "tabix"),
            ("samplesheet.csv", None),
            # ".gz" alone says nothing: the longest suffix has to match.
            ("notes.txt.gz", None),
        ],
    )
    def test_indexed_format(self, name, expected):
        assert infer.indexed_format(name) == expected


# ── config by example ────────────────────────────────────────────────────────


class TestAntiUnify:
    def test_nothing_to_generalise_is_an_error(self):
        with pytest.raises(ValueError, match="at least one path"):
            infer.anti_unify([])

    def test_one_example_cannot_say_what_varies_so_the_name_is_kept_at_any_depth(self):
        assert infer.anti_unify(["star/S1/quant.tsv"]) == "**/quant.tsv"
        assert infer.anti_unify(["samplesheet.csv"]) == "**/samplesheet.csv"

    def test_examples_at_one_depth_are_generalised_segment_by_segment(self):
        paths = ["star/S1/quant.tsv", "star/S2/quant.tsv", "star/S3/quant.tsv"]
        assert infer.anti_unify(paths) == "star/S*/quant.tsv"

    def test_segments_that_all_differ_become_a_bare_wildcard(self):
        assert infer.anti_unify(["a/x/1.tsv", "b/y/2.tsv"]) == "*/*/*.tsv"

    def test_identical_examples_stay_literal(self):
        assert infer.anti_unify(["a/b.tsv", "a/b.tsv"]) == "a/b.tsv"

    def test_the_common_prefix_and_suffix_of_a_segment_are_kept(self):
        assert infer.anti_unify(["S1.tsv", "S2.tsv"]) == "S*.tsv"
        assert infer.anti_unify(["x/pre_1_post.txt", "x/pre_22_post.txt"]) == "x/pre_*_post.txt"

    def test_examples_at_mixed_depths_keep_only_the_file_name_at_any_depth(self):
        assert infer.anti_unify(["quant.tsv", "star/S2/quant.tsv"]) == "**/quant.tsv"
        assert infer.anti_unify(["a/S1.tsv", "b/c/S2.tsv"]) == "**/S*.tsv"

    @pytest.mark.parametrize(
        "paths",
        [
            ["star/S1/quant.tsv"],
            ["star/S1/quant.tsv", "star/S2/quant.tsv"],
            ["quant.tsv", "star/S2/quant.tsv"],
            ["a/x/1.tsv", "b/y/2.tsv"],
        ],
    )
    def test_the_glob_matches_every_example_it_was_made_from(self, paths):
        regex = re.compile(glob_regex(infer.anti_unify(paths)))
        assert all(regex.match(path) for path in paths)

    def test_an_overlapping_prefix_and_suffix_keep_the_extension(self):
        glob = infer.anti_unify(["x/S1.tsv", "x/S11.tsv"])
        regex = re.compile(glob_regex(glob))
        assert regex.match("x/S1.tsv") and regex.match("x/S11.tsv")
        assert not regex.match("x/S1.tsv.bak")


# ── suggest ──────────────────────────────────────────────────────────────────

SUGGESTION_KEYS = {
    "reader",
    "hints",
    "path",
    "tag",
    "type",
    "reason",
    "mode",
    "glob",
    "regex",
    "format",
    "separator",
    "catalog",
    "multiqc",
    "store",
    "tracks",
    "path_wildcard",
    "ignored",
    "large",
    "in_run",
    "warnings",
}


class TestSuggest:
    def test_a_table_set_is_a_recursive_scan_over_the_glob_that_fits_all_of_it(self, root):
        suggestion = infer.suggest(
            root, "star/S1/quant.tsv", ["star/S2/quant.tsv", "star/S3/quant.tsv"]
        )
        assert set(suggestion) == SUGGESTION_KEYS
        assert suggestion["path"] == "star/S1/quant.tsv"
        assert suggestion["type"] == "table"
        assert suggestion["mode"] == "recursive"
        assert suggestion["glob"] == "star/S*/quant.tsv"
        assert suggestion["regex"] == glob_regex("star/S*/quant.tsv")
        assert (suggestion["format"], suggestion["separator"]) == ("tsv", "\t")
        assert suggestion["tag"] == "star_quant"
        assert suggestion["multiqc"] is False
        # The suggested regex selects the three files, not the neighbours.
        regex = re.compile(suggestion["regex"])
        assert [p for p in ("star/S1/quant.tsv", "star/S3/quant.tsv") if regex.match(p)]
        assert not regex.match("star/summary.txt")

    def test_a_lone_table_is_a_single_file_with_the_recursive_glob_ready(self, root):
        suggestion = infer.suggest(root, "samplesheet.csv")
        assert suggestion["type"] == "table"
        assert suggestion["mode"] == "single"
        assert suggestion["glob"] == "**/samplesheet.csv"
        assert suggestion["regex"] == glob_regex("**/samplesheet.csv")
        assert (suggestion["format"], suggestion["separator"]) == ("csv", ",")
        assert suggestion["tag"] == "samplesheet"

    def test_a_multiqc_parquet_is_a_recursive_scan_of_that_path(self, root):
        rel = "multiqc/multiqc_data/multiqc.parquet"
        suggestion = infer.suggest(root, rel)
        assert suggestion["type"] == "multiqc"
        assert suggestion["multiqc"] is True
        assert suggestion["mode"] == "recursive"
        assert suggestion["glob"] == rel
        assert suggestion["tag"] == "multiqc"
        assert (suggestion["format"], suggestion["separator"]) == (None, None)
        assert re.match(suggestion["regex"], rel)

    def test_a_newick_tree_is_a_single_phylogeny_file(self, root):
        suggestion = infer.suggest(root, "trees/tree.nwk")
        assert suggestion["type"] == "phylogeny"
        assert suggestion["mode"] == "single"
        assert suggestion["glob"] == "**/tree.nwk"
        assert suggestion["separator"] is None
        assert suggestion["multiqc"] is False

    def test_a_nexus_tree_suggests_its_format(self, tmp_path):
        from depictio.cli.cli.utils.data_root import LocalDataRoot

        write_tree(tmp_path, {"trees/tree.nex": b"#NEXUS\n", "trees/tree.nwk": b"(a,b);"})
        local = LocalDataRoot(str(tmp_path))
        assert infer.suggest(local, "trees/tree.nwk")["format"] == "newick"
        assert infer.suggest(local, "trees/tree.nex")["format"] == "nexus"

    def test_an_indexed_file_is_every_file_of_its_kind_anywhere(self, root, monkeypatch):
        # Where track collections exist a VCF is offered as one (test_new_kinds);
        # this is the indexed-file rule, on a Depictio without them.
        from depictio.project_builder import capabilities

        monkeypatch.setattr(capabilities, "genomic_tracks_model", lambda: None)
        suggestion = infer.suggest(root, "variants/S1.vcf.gz")
        assert suggestion["type"] == "indexed_file"
        assert suggestion["mode"] == "recursive"
        assert suggestion["glob"] == "**/*.vcf.gz"
        assert suggestion["format"] == "vcf"
        assert suggestion["separator"] is None
        regex = re.compile(suggestion["regex"])
        assert regex.match("variants/S1.vcf.gz") and regex.match("S9.vcf.gz")
        assert not regex.match("variants/S1.vcf.gz.tbi")

    def test_indexed_files_with_examples_use_the_glob_that_fits_them(self, root):
        suggestion = infer.suggest(root, "variants/S1.vcf.gz", ["variants/S2.vcf.gz"])
        assert (suggestion["mode"], suggestion["glob"]) == ("recursive", "variants/S*.vcf.gz")

    def test_a_geojson_is_a_single_file(self, root):
        suggestion = infer.suggest(root, "regions/areas.geojson")
        assert (suggestion["type"], suggestion["mode"]) == ("geojson", "single")
        assert suggestion["format"] is None

    def test_catalog_matches_have_a_stable_shape(self, root):
        catalog = infer.suggest(root, "multiqc/multiqc_data/multiqc.parquet")["catalog"]
        assert catalog, "the shipped catalog knows MultiQC's parquet"
        for entry in catalog:
            assert set(entry) == {"tool_id", "output_id", "renders"}
            assert isinstance(entry["tool_id"], str) and entry["tool_id"]
            assert isinstance(entry["output_id"], str) and entry["output_id"]
            assert isinstance(entry["renders"], list)
        # One entry per (tool, output), however many ways the output matched.
        keys = [(e["tool_id"], e["output_id"]) for e in catalog]
        assert len(keys) == len(set(keys))
        assert {e["tool_id"] for e in catalog} == {"multiqc"}

    def test_a_file_the_catalog_does_not_know_has_no_matches(self, root):
        assert infer.suggest(root, "star/S1/quant.tsv")["catalog"] == []

    def test_a_blank_example_is_ignored(self, root):
        with_blank = infer.suggest(root, "star/S1/quant.tsv", ["", "star/S2/quant.tsv"])
        assert with_blank["glob"] == "star/S*/quant.tsv"
        # A file with no twin elsewhere stays one file.
        assert infer.suggest(root, "trees/tree.nwk", [""])["mode"] == "single"

    def test_the_tag_is_a_slug_of_the_file_prefixed_by_its_top_folder(self, tmp_path):
        from depictio.cli.cli.utils.data_root import LocalDataRoot

        write_tree(
            tmp_path,
            {
                "Star Results/My Sample.1.tsv": b"a\n",
                "star/star_counts.csv.gz": b"a\n",
                "S1.tsv": b"a\n",
            },
        )
        local = LocalDataRoot(str(tmp_path))
        # The folder is added unless the file name already says it.
        assert (
            infer.suggest(local, "Star Results/My Sample.1.tsv")["tag"] == "star_results_my_sample"
        )
        assert infer.suggest(local, "star/star_counts.csv.gz")["tag"] == "star_counts"
        assert infer.suggest(local, "S1.tsv")["tag"] == "s1"

    @pytest.mark.parametrize("rel", ["", "nope.csv", "star/S9/quant.tsv"])
    def test_a_file_that_is_not_there_is_a_404(self, root, rel):
        with pytest.raises(BuilderRefused) as exc:
            infer.suggest(root, rel)
        assert (exc.value.status, exc.value.code) == (404, "file_missing")

    @pytest.mark.parametrize("rel", ["../outside.csv", "/etc/passwd", "~/x.csv", "a\x00b.csv"])
    def test_a_path_leaving_the_root_is_refused_before_it_is_looked_up(self, root, rel):
        with pytest.raises(BuilderRefused) as exc:
            infer.suggest(root, rel)
        assert (exc.value.status, exc.value.code) == (400, "builder_path_refused")

    def test_an_example_leaving_the_root_is_refused_too(self, root):
        with pytest.raises(BuilderRefused) as exc:
            infer.suggest(root, "star/S1/quant.tsv", ["../outside/quant.tsv"])
        assert exc.value.code == "builder_path_refused"

    def test_an_s3_prefix_is_suggested_for_like_a_folder(self, s3_root, root):
        for rel, examples in (
            ("star/S1/quant.tsv", ["star/S2/quant.tsv"]),
            ("samplesheet.csv", []),
            ("variants/S1.vcf.gz", []),
        ):
            assert infer.suggest(s3_root, rel, examples) == infer.suggest(root, rel, examples)
        with pytest.raises(BuilderRefused) as exc:
            infer.suggest(s3_root, "star/S9/quant.tsv")
        assert exc.value.code == "file_missing"


class TestAntiUnifyTokens:
    """What differs across a token boundary varies as whole tokens."""

    def test_names_differing_across_an_underscore_vary_as_a_whole(self):
        names = ["n/SAMPLE1_PE.csv", "n/SAMPLE2_PE.csv", "n/SAMPLE3_SE.csv"]
        assert infer.anti_unify(names) == "n/*.csv"
        assert infer.path_wildcard("n/*.csv") == {
            "pattern": r"^n/{sample}\.csv$",
            "wildcards": [{"name": "sample", "regex": "[^/]+?"}],
        }

    def test_a_difference_inside_one_token_keeps_the_shared_start_and_end(self):
        assert infer.anti_unify(["n/SAMPLE1_PE.csv", "n/SAMPLE2_PE.csv"]) == "n/SAMPLE*_PE.csv"
        assert infer.anti_unify(["sample1_counts.tsv", "sample2_counts.tsv"]) == (
            "sample*_counts.tsv"
        )

    def test_the_glob_still_matches_every_example(self):
        names = ["x/a_one-1.tsv", "x/b_two-22.tsv", "x/c_three-3.tsv"]
        regex = re.compile(glob_regex(infer.anti_unify(names)))
        assert all(regex.match(name) for name in names)


class TestTags:
    def test_a_run_folder_is_not_part_of_the_tag(self):
        from depictio.project_builder.infer import _tag_for

        path = "run_7/sample_a/info/labels.tsv"
        assert _tag_for(path, runs=True) == "labels"

    def test_a_top_folder_still_prefixes_a_flat_path(self):
        from depictio.project_builder.infer import _tag_for

        assert _tag_for("star/quant.sf") == "star_quant"

    def test_ticked_files_are_named_after_the_folder_that_does_not_vary(self):
        from depictio.project_builder.infer import _tag_for_glob

        assert (
            _tag_for_glob("*/counts/*.info_raw", "r1/s1/counts/s1.info_raw", runs=True) == "counts"
        )

    def test_a_shared_file_name_stays_the_tag(self):
        from depictio.project_builder.infer import _tag_for_glob

        assert _tag_for_glob("*/info/labels.tsv", "r1/s1/info/labels.tsv", runs=True) == "labels"

    def test_a_scan_is_never_named_after_the_folder_its_example_sits_in(self):
        from depictio.project_builder.infer import _tag_for_glob

        assert _tag_for_glob("*/counts.tsv", "S1/counts.tsv") == "counts"
        assert _tag_for_glob("**/counts.tsv", "S1/counts.tsv") == "counts"
        assert _tag_for_glob("star/*/quant.sf", "star/S1/quant.sf") == "star_quant"
        assert _tag_for_glob("star/*/quant.sf", "star/S1/quant.sf", runs=True) == "quant"


class TestSuggestInRuns:
    """A file under a run is suggested as a scan read inside each run."""

    @pytest.fixture
    def runs_root(self, tmp_path):
        from depictio.cli.cli.utils.data_root import LocalDataRoot

        from ..s3_stubs import write_tree

        files = {}
        for run in ("run_1", "run_2"):
            for sample in ("alpha", "bravo"):
                files[f"{run}/{sample}/info/labels.tsv"] = b"id\tv\n1\t2\n"
                files[f"{run}/{sample}/counts/{sample}.dat"] = b"x\ty\n1\t2\n"
        files["sheet.csv"] = b"a,b\n1,2\n"
        return LocalDataRoot(str(write_tree(tmp_path / "root", files)))

    def test_a_file_in_a_run_is_a_scan_without_the_run(self, runs_root):
        answer = infer.suggest(
            runs_root, "run_1/alpha/info/labels.tsv", runs=True, runs_regex=r"^run_\d+$"
        )
        assert answer["mode"] == "recursive"
        assert answer["in_run"] is True
        # alpha and bravo hold the same file: the folder is a wildcard of the scan.
        assert answer["glob"] == "*/info/labels.tsv"
        assert [w["name"] for w in answer["path_wildcard"]["wildcards"]] == ["group"]
        assert answer["tag"] == "labels"

    def test_a_sample_named_in_the_file_becomes_a_wildcard(self, runs_root):
        answer = infer.suggest(
            runs_root, "run_1/alpha/counts/alpha.dat", runs=True, runs_regex=r"^run_\d+$"
        )
        assert answer["glob"] == "*/counts/*.dat"
        assert answer["tag"] == "counts"

    @pytest.fixture
    def self_named_root(self, tmp_path):
        from depictio.cli.cli.utils.data_root import LocalDataRoot

        from ..s3_stubs import write_tree

        files = {}
        for run in ("run_1", "run_2"):
            files[f"{run}/counts/counts.tsv"] = b"id\tv\n1\t2\n"
            files[f"{run}/qc/qc.log"] = b"ok\n"
        return LocalDataRoot(str(write_tree(tmp_path / "root", files)))

    @pytest.fixture
    def sample_named_root(self, tmp_path):
        from depictio.cli.cli.utils.data_root import LocalDataRoot

        from ..s3_stubs import write_tree

        files = {
            f"{run}/{sample}/{sample}.tsv": b"id\tv\n1\t2\n"
            for run in ("run_1", "run_2")
            for sample in ("alpha", "bravo")
        }
        return LocalDataRoot(str(write_tree(tmp_path / "root", files)))

    def test_a_file_named_after_a_fixed_folder_stays_literal(self, self_named_root):
        answer = infer.suggest(
            self_named_root, "run_1/counts/counts.tsv", runs=True, runs_regex=r"^run_\d+$"
        )
        assert answer["glob"] == "**/counts.tsv"

    def test_a_file_named_after_its_sample_folder_becomes_a_wildcard(self, sample_named_root):
        answer = infer.suggest(
            sample_named_root, "run_1/alpha/alpha.tsv", runs=True, runs_regex=r"^run_\d+$"
        )
        assert answer["glob"] == "*/*.tsv"

    def test_a_huge_repeat_count_in_the_runs_regex_is_not_a_crash(self, self_named_root):
        answer = infer.suggest(
            self_named_root, "run_1/counts/counts.tsv", runs=True, runs_regex="a{4294967296}"
        )
        assert answer["in_run"] is False

    def test_ticked_files_generalise_inside_the_run(self, runs_root):
        answer = infer.suggest(
            runs_root,
            "run_1/alpha/info/labels.tsv",
            ["run_2/bravo/info/labels.tsv", "run_1/bravo/info/labels.tsv"],
            runs=True,
            runs_regex=r"^run_\d+$",
        )
        assert answer["glob"] == "*/info/labels.tsv"
        assert answer["mode"] == "recursive"

    def test_a_file_outside_the_runs_stays_one_file(self, runs_root):
        answer = infer.suggest(runs_root, "sheet.csv", runs=True, runs_regex=r"^run_\d+$")
        assert answer["mode"] == "single"
        assert answer["in_run"] is False

    def test_without_runs_the_file_is_read_by_its_path_not_inside_a_run(self, runs_root):
        answer = infer.suggest(runs_root, "run_1/alpha/info/labels.tsv")
        assert answer["in_run"] is False
        # Flat: the same file under the sibling folders is found (see TestSameFileElsewhere).
        assert answer["glob"] == "run_*/*/info/labels.tsv"


# ── the same file elsewhere (Flat) ───────────────────────────────────────────


class TestSameFileElsewhere:
    @pytest.fixture
    def twins(self, tmp_path):
        from depictio.cli.cli.utils.data_root import LocalDataRoot

        files = {
            "a/x/report.csv": b"k,v\n1,2\n",
            "b/x/report.csv": b"k,v\n1,2\n",
            "c/x/report.csv": b"k,v\n1,2\n",
            "c/x/other.csv": b"k,v\n1,2\n",
            "d/y/lonely.csv": b"k,v\n1,2\n",
            "top.csv": b"k,v\n1,2\n",
        }
        return LocalDataRoot(str(write_tree(tmp_path / "root", files)))

    def test_the_file_found_under_sibling_folders_is_a_scan_over_all_of_them(self, twins):
        answer = infer.suggest(twins, "a/x/report.csv")
        assert answer["mode"] == "recursive"
        assert answer["glob"] == "*/x/report.csv"
        assert answer["regex"] == glob_regex("*/x/report.csv")
        assert answer["in_run"] is False
        assert answer["tag"] == "x_report"

    def test_the_varying_folder_is_offered_as_a_wildcard(self, twins):
        answer = infer.suggest(twins, "b/x/report.csv")
        # a, b, c are no sample ids: the wildcard says it is a group.
        assert answer["path_wildcard"]["wildcards"] == [{"name": "group", "regex": "[^/]+"}]
        assert answer["path_wildcard"]["pattern"] == r"^{group}/x/report\.csv$"

    def test_it_is_what_ticking_the_twins_gives(self, twins):
        ticked = infer.suggest(twins, "a/x/report.csv", ["b/x/report.csv", "c/x/report.csv"])
        assert infer.suggest(twins, "a/x/report.csv") == ticked

    def test_a_file_without_a_twin_stays_one_file(self, twins):
        answer = infer.suggest(twins, "d/y/lonely.csv")
        assert (answer["mode"], answer["glob"], answer["path_wildcard"]) == (
            "single",
            "**/lonely.csv",
            None,
        )

    def test_a_file_at_the_root_has_no_sibling_folder(self, twins):
        assert infer.suggest(twins, "top.csv")["mode"] == "single"

    def test_examples_ticked_by_the_reader_are_left_alone(self, twins):
        answer = infer.suggest(twins, "a/x/report.csv", ["b/x/report.csv"])
        assert answer["glob"] == "*/x/report.csv"

    def test_a_root_too_wide_to_search_cheaply_gives_nothing(self, twins, monkeypatch):
        monkeypatch.setattr(infer, "MAX_SEARCH_LISTINGS", 2)
        assert infer.suggest(twins, "a/x/report.csv")["mode"] == "single"

    def test_a_multiqc_report_is_one_collection_named_multiqc(self, tmp_path):
        from depictio.cli.cli.utils.data_root import LocalDataRoot

        rel = "multiqc/multiqc_data/multiqc.parquet"
        files = {f"{run}/{rel}": b"PAR1" for run in ("run_1", "run_2")}
        local = LocalDataRoot(str(write_tree(tmp_path / "root", files)))
        answer = infer.suggest(local, f"run_1/{rel}")
        assert (answer["mode"], answer["glob"], answer["tag"]) == (
            "recursive",
            f"run_*/{rel}",
            "multiqc",
        )

    def test_an_s3_prefix_finds_them_too(self, s3_root, root):
        assert infer.suggest(s3_root, "star/S1/quant.tsv") == infer.suggest(
            root, "star/S1/quant.tsv"
        )
        assert infer.suggest(root, "star/S1/quant.tsv")["glob"] == "star/S*/quant.tsv"


# ── a file name that belongs to its run ──────────────────────────────────────


class TestNameVariesByRun:
    NEXTCLADE = "variants/ivar/consensus/bcftools/nextclade"

    @pytest.fixture
    def nextclade_root(self, tmp_path):
        from depictio.cli.cli.utils.data_root import LocalDataRoot

        files = {
            f"run_{n}/{self.NEXTCLADE}/{sample}.csv": b"a;b\n1;2\n"
            for n, sample in ((1, "SAMPLE1_PE"), (2, "SAMPLE2_PE"), (3, "SAMPLE3_SE"))
        }
        for n in (1, 2, 3):
            files[f"run_{n}/variants/ivar/summary.csv"] = b"a,b\n1,2\n"
            files[f"run_{n}/variants/ivar/variants_long_table.csv"] = b"a,b\n1,2\n"
            files[f"run_{n}/multiqc/multiqc_data/multiqc.parquet"] = b"x"
        return LocalDataRoot(str(write_tree(tmp_path / "root", files)))

    def suggest(self, root, rel, examples=None):
        return infer.suggest(root, rel, examples, runs=True, runs_regex=r"^run_\d+$")

    def test_a_name_that_differs_in_each_run_is_scanned_by_its_folder(self, nextclade_root):
        answer = self.suggest(nextclade_root, f"run_1/{self.NEXTCLADE}/SAMPLE1_PE.csv")
        assert answer["in_run"] is True
        assert answer["mode"] == "recursive"
        assert answer["glob"] == f"{self.NEXTCLADE}/*.csv"
        assert answer["tag"] == "nextclade"

    def test_the_sample_wildcard_is_offered_in_one_click(self, nextclade_root):
        answer = self.suggest(nextclade_root, f"run_2/{self.NEXTCLADE}/SAMPLE2_PE.csv")
        wildcard = answer["path_wildcard"]
        assert wildcard["pattern"] == rf"^{self.NEXTCLADE}/{{sample}}\.csv$"
        assert wildcard["wildcards"] == [{"name": "sample", "regex": "[^/]+?"}]

    def test_the_separator_of_a_semicolon_csv_is_read_from_the_file(self, nextclade_root):
        answer = self.suggest(nextclade_root, f"run_1/{self.NEXTCLADE}/SAMPLE1_PE.csv")
        assert (answer["format"], answer["separator"]) == ("csv", ";")

    def test_a_name_every_run_has_stays_literal(self, nextclade_root):
        answer = self.suggest(nextclade_root, "run_1/variants/ivar/summary.csv")
        assert answer["glob"] == "**/summary.csv"
        assert answer["path_wildcard"] is None
        assert answer["tag"] == "summary"

    def test_a_file_repeating_its_fixed_folder_name_is_not_a_sample(self, nextclade_root):
        """``variants/ivar/variants_long_table.csv``: ``variants`` is part of the
        file's name, but no sibling folder holds a twin of it."""
        answer = self.suggest(nextclade_root, "run_1/variants/ivar/variants_long_table.csv")
        assert answer["glob"] == "**/variants_long_table.csv"
        assert answer["tag"] == "variants_long_table"

    def test_ticked_examples_across_runs_vary_as_whole_names(self, nextclade_root):
        answer = self.suggest(
            nextclade_root,
            f"run_1/{self.NEXTCLADE}/SAMPLE1_PE.csv",
            [f"run_2/{self.NEXTCLADE}/SAMPLE2_PE.csv", f"run_3/{self.NEXTCLADE}/SAMPLE3_SE.csv"],
        )
        assert answer["glob"] == f"{self.NEXTCLADE}/*.csv"
        assert answer["path_wildcard"]["pattern"] == rf"^{self.NEXTCLADE}/{{sample}}\.csv$"
        assert answer["tag"] == "nextclade"


# ── the separator of a table ─────────────────────────────────────────────────


class TestSeparatorSniffed:
    @pytest.fixture
    def tables(self, tmp_path):
        from depictio.cli.cli.utils.data_root import LocalDataRoot

        files = {
            "semi.csv": b"sample;reads\nS1;1\nS2;2\n",
            "comma.csv": b"sample,reads\nS1,1\n",
            "tabbed.tsv": b"sample\treads\nS1\t1\n",
            "commas.tsv": b"sample,reads\nS1,1\n",
            "one.csv": b"sample\nS1\nS2\n",
        }
        return LocalDataRoot(str(write_tree(tmp_path / "root", files)))

    @pytest.mark.parametrize(
        ("rel", "expected"),
        [
            ("semi.csv", ("csv", ";")),
            ("comma.csv", ("csv", ",")),
            ("tabbed.tsv", ("tsv", "\t")),
            # The file says commas, whatever its name promises.
            ("commas.tsv", ("csv", ",")),
            # One column says nothing: the extension's separator stays.
            ("one.csv", ("csv", ",")),
        ],
    )
    def test_the_file_beats_its_extension(self, tables, rel, expected):
        answer = infer.suggest(tables, rel)
        assert (answer["format"], answer["separator"]) == expected

    def test_a_file_that_cannot_be_read_keeps_the_extensions_separator(self, tables, monkeypatch):
        def broken(*_args, **_kwargs):
            raise OSError("gone")

        monkeypatch.setattr(type(tables), "read_head", broken)
        assert infer.suggest(tables, "semi.csv")["separator"] == ","
