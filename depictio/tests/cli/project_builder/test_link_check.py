"""Do the values of two collections meet: the links worth making, and each link's check."""

from __future__ import annotations

import gzip

import polars as pl
import pytest

from depictio.cli.cli.utils.data_root import LocalDataRoot
from depictio.project_builder import link_check as lc
from depictio.project_builder.assemble import DcDraft, MultiQCProps, TableProps, WildcardDraft
from depictio.project_builder.errors import BuilderRefused

SAMPLES = ["SAMPLE1_PE", "SAMPLE2_PE", "SAMPLE3_SE"]


def _table(tag, columns, *, metadata=False, type_="table") -> lc.Collected:
    """A collection whose columns are given as ``{name: [cells]}``."""
    return lc.Collected(
        tag=tag,
        type=type_,
        metadata=metadata,
        columns={name: lc.column_values(cells) for name, cells in columns.items()},
    )


def _multiqc(names) -> lc.Collected:
    return lc.Collected(tag="multiqc", type="multiqc", names=list(names))


# ── the values of a column ───────────────────────────────────────────────────


class TestColumnValues:
    def test_identifiers_are_kept_trimmed_and_blanks_are_not(self):
        column = lc.column_values([" S1", "S2 ", "", None, "S1"])
        assert column.values == {"S1", "S2"}
        assert column.rows == 3
        assert not column.unique

    def test_a_column_of_distinct_values_is_a_key(self):
        assert lc.column_values(["a", "b", "c"]).unique

    def test_integers_are_identifiers_and_decimals_are_not(self):
        assert lc.column_values(["1", "2", "30"]).values == {"1", "2", "30"}
        assert lc.column_values(["18.4", "24.9"]).rejected
        assert lc.column_values(["1", "2", "3.5"]).rejected
        assert lc.column_values(["1e-3", "2"]).rejected is False  # no decimal point: text

    def test_a_long_text_is_no_identifier(self):
        assert lc.column_values(["x" * (lc.MAX_VALUE_CHARS + 1)]).rejected

    def test_distinct_values_are_capped(self):
        column = lc.column_values([f"s{i}" for i in range(lc.MAX_KEPT + 50)])
        assert len(column.values) == lc.MAX_KEPT
        assert column.capped
        assert not column.unique

    def test_rows_add_up_across_files(self):
        column = lc.ColumnValues()
        column.add({"S1"}, 4)
        column.add({"S1", "S2"}, 3)
        assert (column.values, column.rows) == ({"S1", "S2"}, 7)


# ── overlaps ─────────────────────────────────────────────────────────────────


class TestOverlap:
    def test_every_source_value_is_found(self):
        overlap = lc.direct_overlap({"a", "b"}, {"a", "b", "c"})
        assert (overlap.matched, overlap.total, overlap.status) == (2, 2, "full")
        assert overlap.found == ["a", "b"]
        assert overlap.target_unreached == ["c"]

    def test_some_are_found(self):
        overlap = lc.direct_overlap({"a", "b", "z"}, {"a", "b", "c"})
        assert (overlap.matched, overlap.status) == (2, "partial")
        assert overlap.missing == ["z"]

    def test_none_is_found_and_both_sides_have_examples(self):
        overlap = lc.direct_overlap({"x1", "x2"}, {"y1", "y2", "y3", "y4"})
        assert overlap.status == "none"
        assert overlap.missing == ["x1", "x2"]
        assert overlap.target_unreached == ["y1", "y2", "y3"]

    def test_examples_are_three_at_most(self):
        overlap = lc.direct_overlap({f"v{i}" for i in range(9)}, set())
        assert len(overlap.missing) == lc.EXAMPLES

    def test_the_sample_mapping_reaches_a_multiqc_report_through_its_variants(self):
        names = ["S1", "S1_1", "S2_1", "S2_2", "S9"]
        overlap = lc.multiqc_overlap({"S1", "S2", "S3"}, names)
        assert (overlap.matched, overlap.total) == (2, 3)
        assert overlap.missing == ["S3"]
        assert overlap.target_unreached == ["S9"]

    def test_a_multiqc_report_of_other_samples_is_reached_by_none(self):
        assert lc.multiqc_overlap({"A", "B"}, ["X", "Y"]).status == "none"

    @pytest.mark.parametrize(
        ("resolver", "pattern", "matched"),
        [
            ("direct", None, 0),
            ("pattern", "{sample}.bam", 2),
            ("wildcard", None, 2),
            ("regex", None, 2),
        ],
    )
    def test_the_other_resolvers_follow_their_own_rules(self, resolver, pattern, matched):
        target = {"S1.bam", "S2.bam", "S9.bam"}
        overlap = lc.resolved_overlap({"S1", "S2", "S3"}, target, resolver, pattern)
        assert overlap is not None
        assert overlap.matched == matched

    def test_a_regex_comparison_too_big_is_not_made(self):
        big = {f"s{i}" for i in range(1000)}
        assert lc.resolved_overlap(big, big | {"x"}, "regex") is None


# ── suggestions ──────────────────────────────────────────────────────────────


def _viralrecon() -> dict[str, lc.Collected]:
    return {
        "samplesheet": _table(
            "samplesheet",
            {
                "sample": SAMPLES,
                "site": ["Heidelberg", "Grenoble", "Hinxton"],
                "ct": ["18.4", "24.9", "21.7"],
            },
            metadata=True,
        ),
        "variants": _table(
            "variants", {"SAMPLE": SAMPLES * 40, "POS": [str(i) for i in range(120)]}
        ),
        # Its own seqName holds the sample and a reference: no value in common.
        "nextclade": _table(
            "nextclade",
            {"sample": SAMPLES, "seqName": [f"{s} MN908947.3" for s in SAMPLES]},
        ),
        "multiqc": _multiqc(SAMPLES),
    }


class TestSuggestions:
    def test_the_samplesheet_leads_to_every_collection_that_holds_its_samples(self):
        found = lc.suggest_links(_viralrecon())
        top = [
            (s.source_tag, s.source_column, s.target_tag, s.target_field, s.resolver)
            for s in found[:3]
        ]
        assert sorted(top) == [
            ("samplesheet", "sample", "multiqc", "sample_name", "sample_mapping"),
            ("samplesheet", "sample", "nextclade", "sample", "direct"),
            ("samplesheet", "sample", "variants", "SAMPLE", "direct"),
        ]
        assert all(s.overlap.matched == s.overlap.total == 3 for s in found[:3])
        assert len(found) == 3

    def test_a_column_whose_values_only_contain_the_sample_is_not_suggested(self):
        found = lc.suggest_links(_viralrecon())
        assert not [s for s in found if s.target_field == "seqName" or s.source_column == "seqName"]

    def test_a_decimal_column_is_never_a_side(self):
        found = lc.suggest_links(
            {"a": _table("a", {"x": ["1.5", "2.5"]}), "b": _table("b", {"x": ["1.5", "2.5"]})}
        )
        assert found == []

    def test_the_metadata_table_is_the_source_whichever_way_the_values_run(self):
        found = lc.suggest_links(
            {
                "variants": _table("variants", {"SAMPLE": ["S1", "S2"]}),
                "sheet": _table("sheet", {"sample": ["S1", "S2", "S3"]}, metadata=True),
            }
        )
        assert [(s.source_tag, s.target_tag) for s in found] == [("sheet", "variants")]
        assert found[0].overlap.matched == 2
        assert found[0].overlap.total == 3

    def test_without_a_metadata_table_the_larger_share_leads(self):
        found = lc.suggest_links(
            {
                "a": _table("a", {"id": ["S1", "S2"]}),
                "b": _table("b", {"id": ["S1", "S2", "S3", "S4"]}),
            }
        )
        assert [(s.source_tag, s.target_tag) for s in found] == [("a", "b")]

    def test_a_pair_already_linked_either_way_is_not_suggested_again(self):
        data = _viralrecon()
        assert [
            s.target_tag for s in lc.suggest_links(data, linked=[("samplesheet", "variants")])
        ] == [
            "multiqc",
            "nextclade",
        ]
        reverse = lc.suggest_links(data, linked=[("variants", "samplesheet")])
        assert ("samplesheet", "variants") not in {(s.source_tag, s.target_tag) for s in reverse}

    def test_a_target_already_filtered_by_a_link_is_not_offered_another_source(self):
        found = lc.suggest_links(_viralrecon(), linked=[("samplesheet", "multiqc")])
        assert "multiqc" not in {s.target_tag for s in found}

    def test_one_shared_value_is_a_coincidence(self):
        found = lc.suggest_links(
            {
                "a": _table("a", {"id": ["S1", "S2", "S3"]}),
                "b": _table("b", {"id": ["S1", "X", "Y"]}),
            }
        )
        assert found == []

    def test_a_collection_nothing_could_be_read_of_takes_no_part(self):
        data = _viralrecon()
        data["variants"].problem = "none of its files could be read as a table."
        assert "variants" not in {s.target_tag for s in lc.suggest_links(data)}

    def test_integers_that_name_the_same_rows_are_found(self):
        found = lc.suggest_links(
            {
                "a": _table("a", {"patient": ["1", "2", "3"]}),
                "b": _table("b", {"patient": ["2", "3", "4"]}),
            }
        )
        assert len(found) == 1
        assert found[0].overlap.matched == 2


# ── the columns of a collection ──────────────────────────────────────────────


class TestColumnsView:
    def test_each_column_has_a_dtype_distinct_values_and_examples(self):
        column = lc.column_values(["S1", "S2", "S1"])
        assert (column.dtype, len(column.values), column.examples) == ("String", 2, ["S1", "S2"])
        assert lc.column_values(["1", "2"]).dtype == "Int64"
        assert lc.column_values(["1.5", "2"]).dtype == "Float64"
        assert lc.column_values(["1", "x"]).dtype == "String"

    def test_a_rejected_column_still_shows_what_it_holds(self):
        column = lc.column_values(["18.4", "24.9"])
        assert column.rejected
        assert column.examples == ["18.4", "24.9"]

    def test_the_wildcard_comes_first_and_matches_the_samplesheet(self, tmp_path):
        root = LocalDataRoot(str(_run_folder(tmp_path)))
        collections = _collections(root.location)
        answer = lc.check_links(root, collections, [], suggest=False, columns_of="nextclade")
        columns = answer["columns"]
        assert columns[0]["name"] == "sample"
        assert columns[0]["from_file_name"] is True
        assert columns[0]["dtype"] == "String"
        assert columns[0]["distinct"] == 3
        assert columns[0]["examples"] == SAMPLES
        assert columns[0]["values"] == SAMPLES
        hints = {m["tag"]: (m["field"], m["matched"], m["total"]) for m in columns[0]["matches"]}
        assert hints["samplesheet"] == ("sample", 3, 3)
        assert hints["variants"] == ("SAMPLE", 3, 3)
        assert hints["multiqc"] == ("sample_name", 3, 3)
        seq = next(c for c in columns if c["name"] == "seqName")
        assert seq["from_file_name"] is False
        assert len(seq["examples"]) <= 5
        assert seq["matches"] == []

    def test_a_shared_count_or_repeated_value_is_not_a_match_hint(self):
        data = {
            "a": _table(
                "a", {"id": ["S1", "S2", "S3"], "n": ["2", "2", "3"], "lineage": ["B", "B", "A"]}
            ),
            "b": _table(
                "b",
                {
                    "sample": ["S1", "S2", "S3"],
                    "reads": ["2", "3", "4"],
                    "lineage": ["A", "B", "B"],
                },
            ),
        }
        by_name = {c["name"]: c["matches"] for c in lc.profile_columns(data, "a")}
        # Unlike names meet only on a key column: id is one per row, so it reaches sample.
        assert [(m["tag"], m["field"], m["matched"]) for m in by_name["id"]] == [("b", "sample", 3)]
        # The same name is a hint whatever the values; a repeated count under another name is not.
        assert [m["field"] for m in by_name["lineage"]] == ["lineage"]
        assert by_name["n"] == []

    def test_the_columns_of_an_unknown_collection_are_none(self, tmp_path):
        root = LocalDataRoot(str(_run_folder(tmp_path)))
        answer = lc.check_links(root, _collections(root.location), [], columns_of="nope")
        assert answer["columns"] == []


class TestComparingTwoCollections:
    def test_the_pairs_that_share_values_come_most_shared_first(self):
        data = _viralrecon()
        pairs = lc.compare_columns(data, "samplesheet", "variants")
        assert [(p["source_column"], p["target_field"]) for p in pairs] == [("sample", "SAMPLE")]
        assert (pairs[0]["matched"], pairs[0]["total"]) == (3, 3)

    def test_a_multiqc_report_is_a_target(self):
        pairs = lc.compare_columns(_viralrecon(), "samplesheet", "multiqc")
        assert [(p["source_column"], p["target_field"], p["resolver"]) for p in pairs] == [
            ("sample", "sample_name", "sample_mapping")
        ]

    def test_one_shared_value_is_shown_here(self):
        data = {
            "a": _table("a", {"x": ["S1", "S2"]}),
            "b": _table("b", {"y": ["S1", "S9"]}),
        }
        assert [(p["matched"], p["total"]) for p in lc.compare_columns(data, "a", "b")] == [(1, 2)]

    def test_unknown_collections_share_nothing(self):
        assert lc.compare_columns(_viralrecon(), "samplesheet", "nope") == []


# ── checking a link ──────────────────────────────────────────────────────────


class TestCheckLink:
    def test_a_link_that_reaches_every_value(self):
        check = lc.check_link(
            lc.LinkRef("samplesheet", "sample", "variants", "direct", "SAMPLE"), _viralrecon()
        )
        assert (check["status"], check["matched"], check["total"]) == ("full", 3, 3)
        assert check["source_examples"] == SAMPLES

    def test_a_link_to_a_multiqc_report_defaults_to_the_sample_mapping(self):
        check = lc.check_link(lc.LinkRef("samplesheet", "sample", "multiqc"), _viralrecon())
        assert (check["status"], check["matched"]) == ("full", 3)

    def test_a_partial_link_names_what_is_missing(self):
        data = _viralrecon()
        data["samplesheet"] = _table(
            "samplesheet", {"sample": [*SAMPLES, "SAMPLE4_PE"]}, metadata=True
        )
        check = lc.check_link(
            lc.LinkRef("samplesheet", "sample", "variants", "direct", "SAMPLE"), data
        )
        assert (check["status"], check["matched"], check["total"]) == ("partial", 3, 4)
        assert check["source_examples"] == ["SAMPLE4_PE"]

    def test_a_link_with_no_value_in_common_shows_both_sides(self):
        check = lc.check_link(
            lc.LinkRef("samplesheet", "sample", "nextclade", "direct", "seqName"), _viralrecon()
        )
        assert (check["status"], check["matched"]) == ("none", 0)
        assert check["source_examples"] == SAMPLES
        assert check["target_examples"] == [f"{s} MN908947.3" for s in SAMPLES]

    def test_the_target_column_defaults_to_the_source_columns_name(self):
        check = lc.check_link(lc.LinkRef("samplesheet", "sample", "nextclade"), _viralrecon())
        assert check["status"] == "full"

    def test_what_cannot_be_compared_says_why(self):
        data = _viralrecon()
        for ref, reason in (
            (
                lc.LinkRef("samplesheet", "ct", "variants", "direct", "SAMPLE"),
                "no text or integer column",
            ),
            (lc.LinkRef("samplesheet", "sample", "variants"), "Pick the target column"),
            (lc.LinkRef("samplesheet", "sample", "nowhere"), "no file read yet"),
        ):
            check = lc.check_link(ref, data)
            assert check["status"] == "unchecked"
            assert reason in check["reason"]

    def test_a_collection_that_could_not_be_read_is_named(self):
        data = _viralrecon()
        data["multiqc"].problem = "no sample name could be read from its report."
        check = lc.check_link(lc.LinkRef("samplesheet", "sample", "multiqc"), data)
        assert check["status"] == "unchecked"
        assert check["reason"].startswith("multiqc:")


# ── reading a folder ─────────────────────────────────────────────────────────


def _run_folder(tmp_path):
    base = tmp_path / "runs"
    (base / "samplesheet.csv").parent.mkdir(parents=True)
    (base / "samplesheet.csv").write_text(
        "sample,site,ct\nSAMPLE1_PE,Heidelberg,18.4\nSAMPLE2_PE,Grenoble,24.9\nSAMPLE3_SE,Hinxton,21.7\n"
    )
    for run, sample in zip(("run_1", "run_2", "run_3"), SAMPLES, strict=True):
        folder = base / run / "nextclade"
        folder.mkdir(parents=True)
        (folder / f"{sample}.csv").write_text(f"index;seqName\n0;{sample} MN908947.3\n")
        variants = base / run / "variants"
        variants.mkdir()
        (variants / "long.csv").write_text(f"SAMPLE,POS\n{sample},241\n{sample},300\n")
        report = base / run / "multiqc"
        report.mkdir()
        pl.DataFrame(
            {
                "type": ["plot_input_row", "plot_input_row", "plot_input_row", "run_metadata"],
                "sample": [sample, f"{sample}_1", "ACGT" * 8, None],
            }
        ).write_parquet(report / "multiqc.parquet")
    return base


def _collections(base):
    sheet = DcDraft(
        tag="samplesheet",
        type="table",
        mode="single",
        path="samplesheet.csv",
        props=TableProps(format="csv"),
    )
    nextclade = DcDraft(
        tag="nextclade",
        type="table",
        mode="recursive",
        regex=r"nextclade/{sample}\.csv$",
        wildcards=[WildcardDraft(name="sample", regex="[A-Za-z0-9_]+")],
        props=TableProps(format="csv", separator=";"),
    )
    variants = DcDraft(
        tag="variants",
        type="table",
        mode="recursive",
        regex=r"long\.csv$",
        props=TableProps(format="csv"),
    )
    multiqc = DcDraft(
        tag="multiqc",
        type="multiqc",
        mode="recursive",
        regex=r"multiqc\.parquet$",
        props=MultiQCProps(),
    )
    return [
        (sheet, ["samplesheet.csv"]),
        (nextclade, [f"run_{i}/nextclade/{s}.csv" for i, s in enumerate(SAMPLES, 1)]),
        (variants, [f"run_{i}/variants/long.csv" for i in (1, 2, 3)]),
        (multiqc, [f"run_{i}/multiqc/multiqc.parquet" for i in (1, 2, 3)]),
    ]


class TestReadingTheFolder:
    def test_the_demo_folder_gives_its_three_links_and_each_checks_out(self, tmp_path):
        root = LocalDataRoot(str(_run_folder(tmp_path)))
        links = [lc.LinkRef("samplesheet", "sample", "nextclade")]
        answer = lc.check_links(root, _collections(root.location), links)
        assert [
            (
                s["source_tag"],
                s["source_column"],
                s["target_tag"],
                s["resolver"],
                s["matched"],
                s["total"],
            )
            for s in answer["suggestions"]
        ] == [
            ("samplesheet", "sample", "multiqc", "sample_mapping", 3, 3),
            ("samplesheet", "sample", "variants", "direct", 3, 3),
        ]
        assert answer["checks"][0]["status"] == "full"
        assert answer["collections"]["nextclade"] == {"problem": None, "sampled": False}

    def test_scan_wildcards_are_columns_and_a_shared_row_is_not(self, tmp_path):
        root = LocalDataRoot(str(_run_folder(tmp_path)))
        collected = lc.collect(root, *_collections(root.location)[1])
        assert collected.columns["sample"].values == set(SAMPLES)
        assert collected.columns["seqName"].values == {f"{s} MN908947.3" for s in SAMPLES}

    def test_a_multiqc_report_gives_its_sample_names_without_sequences(self, tmp_path):
        root = LocalDataRoot(str(_run_folder(tmp_path)))
        collected = lc.collect(root, *_collections(root.location)[3])
        assert collected.names == sorted([*SAMPLES, *(f"{s}_1" for s in SAMPLES)])

    def test_a_gzipped_table_and_a_different_separator_are_read(self, tmp_path):
        (tmp_path / "t.tsv.gz").write_bytes(gzip.compress(b"id\tx\nS1\ta\nS2\tb\n"))
        root = LocalDataRoot(str(tmp_path))
        dc = DcDraft(
            tag="t", type="table", mode="single", path="t.tsv.gz", props=TableProps(format="tsv")
        )
        assert lc.collect(root, dc, ["t.tsv.gz"]).columns["id"].values == {"S1", "S2"}

    def test_a_parquet_table_gives_its_text_and_integer_columns(self, tmp_path):
        pl.DataFrame({"id": ["S1", "S2"], "n": [1, 2], "score": [0.5, 0.7]}).write_parquet(
            tmp_path / "t.parquet"
        )
        root = LocalDataRoot(str(tmp_path))
        dc = DcDraft(
            tag="t",
            type="table",
            mode="single",
            path="t.parquet",
            props=TableProps(format="parquet"),
        )
        collected = lc.collect(root, dc, ["t.parquet"])
        assert set(collected.columns) == {"id", "n"}

    def test_files_are_a_sample_and_the_answer_says_so(self, tmp_path):
        for i in range(lc.MAX_FILES + 2):
            (tmp_path / f"f{i:02d}.csv").write_text(f"id\ns{i}\n")
        root = LocalDataRoot(str(tmp_path))
        dc = DcDraft(
            tag="t",
            type="table",
            mode="recursive",
            regex=r"f\d+\.csv$",
            props=TableProps(format="csv"),
        )
        collected = lc.collect(root, dc, [f"f{i:02d}.csv" for i in range(lc.MAX_FILES + 2)])
        assert collected.sampled
        assert len(collected.columns["id"].values) == lc.MAX_FILES

    def test_rows_are_a_sample_too(self, tmp_path, monkeypatch):
        monkeypatch.setattr(lc, "MAX_ROWS", 3)
        (tmp_path / "t.csv").write_text("id\n" + "\n".join(f"s{i}" for i in range(10)) + "\n")
        root = LocalDataRoot(str(tmp_path))
        dc = DcDraft(
            tag="t", type="table", mode="single", path="t.csv", props=TableProps(format="csv")
        )
        collected = lc.collect(root, dc, ["t.csv"])
        assert collected.columns["id"].values == {"s0", "s1", "s2"}
        assert collected.sampled

    def test_a_file_that_is_gone_is_a_problem_not_a_failure(self, tmp_path):
        root = LocalDataRoot(str(tmp_path))
        dc = DcDraft(
            tag="t", type="table", mode="single", path="gone.csv", props=TableProps(format="csv")
        )
        assert "could be read" in (lc.collect(root, dc, ["gone.csv"]).problem or "")
        assert lc.collect(root, dc, []).problem == "no file matched yet."

    def test_a_path_leaving_the_root_is_refused(self, tmp_path):
        root = LocalDataRoot(str(tmp_path))
        dc = DcDraft(
            tag="t", type="table", mode="single", path="a.csv", props=TableProps(format="csv")
        )
        with pytest.raises(BuilderRefused) as refused:
            lc.collect(root, dc, ["../etc/passwd"])
        assert refused.value.code == "builder_path_refused"

    def test_only_the_collections_a_link_names_are_read_without_suggestions(self, tmp_path):
        root = LocalDataRoot(str(_run_folder(tmp_path)))
        links = [lc.LinkRef("samplesheet", "sample", "variants", "direct", "SAMPLE")]
        answer = lc.check_links(root, _collections(root.location), links, suggest=False)
        assert set(answer["collections"]) == {"samplesheet", "variants"}
        assert answer["suggestions"] == []
        assert answer["checks"][0]["status"] == "full"

    def test_two_collections_with_one_tag_are_refused(self, tmp_path):
        root = LocalDataRoot(str(tmp_path))
        collections = _collections(str(tmp_path))
        with pytest.raises(BuilderRefused):
            lc.check_links(root, [collections[0], collections[0]], [])


# ── a collection of more files than are read ─────────────────────────────────

SHEET_SAMPLES = [f"SAMPLE_{i}" for i in range(1, 49)]
RUN_SAMPLES = SHEET_SAMPLES[:44]


def _big_folder(tmp_path, *, with_sample_column=False):
    """A 48-sample sheet and 44 nextclade files, one per sample (more than MAX_FILES)."""
    (tmp_path / "samplesheet.csv").write_text(
        "sample,site\n" + "".join(f"{s},Site\n" for s in SHEET_SAMPLES)
    )
    for sample in RUN_SAMPLES:
        folder = tmp_path / "run_1" / "nextclade"
        folder.mkdir(parents=True, exist_ok=True)
        head = "sample,seqName\n" if with_sample_column else "seqName\n"
        row = f"{sample},{sample}\n" if with_sample_column else f"{sample}\n"
        (folder / f"{sample}.csv").write_text(head + row)
    sheet = DcDraft(
        tag="samplesheet",
        type="table",
        mode="single",
        path="samplesheet.csv",
        props=TableProps(format="csv"),
    )
    nextclade = DcDraft(
        tag="nextclade",
        type="table",
        mode="recursive",
        regex=r"nextclade/{sample}\.csv$",
        wildcards=[WildcardDraft(name="sample", regex="[A-Za-z0-9_]+")],
        props=TableProps(format="csv"),
    )
    return [
        (sheet, ["samplesheet.csv"]),
        (nextclade, [f"run_1/nextclade/{s}.csv" for s in RUN_SAMPLES]),
    ]


class TestMoreFilesThanAreRead:
    def test_a_column_from_the_file_names_holds_every_file_not_the_first_twenty(self, tmp_path):
        assert len(RUN_SAMPLES) > lc.MAX_FILES
        root = LocalDataRoot(str(tmp_path))
        collections = _big_folder(tmp_path)
        links = [lc.LinkRef("samplesheet", "sample", "nextclade", "direct", "sample")]
        answer = lc.check_links(root, collections, links, suggest=False)
        check = answer["checks"][0]
        assert (check["matched"], check["total"]) == (44, 48)
        assert check["status"] == "partial"
        # SAMPLE_45..48 have no file: they are missing, not "not verified".
        assert check["source_examples"] == ["SAMPLE_45", "SAMPLE_46", "SAMPLE_47"]
        assert check["unverified"] is False
        assert check["sampled"] is False
        assert check["sample"] is None

    def test_the_wildcard_column_is_exact_while_the_content_stays_a_sample(self, tmp_path):
        root = LocalDataRoot(str(tmp_path))
        collected = lc.collect(root, *_big_folder(tmp_path)[1])
        assert collected.columns["sample"].values == set(RUN_SAMPLES)
        assert not collected.columns["sample"].incomplete
        assert collected.columns["sample"].unique
        assert collected.wildcards == ["sample"]
        # seqName was read from the first MAX_FILES files only.
        assert len(collected.columns["seqName"].values) == lc.MAX_FILES
        assert collected.columns["seqName"].partial
        assert (collected.files_total, collected.files_read) == (44, lc.MAX_FILES)

    def test_a_column_the_files_hold_keeps_its_own_values(self, tmp_path):
        root = LocalDataRoot(str(tmp_path))
        collected = lc.collect(root, *_big_folder(tmp_path, with_sample_column=True)[1])
        # Read from content (the wildcard does not replace it): the first files only.
        assert len(collected.columns["sample"].values) == lc.MAX_FILES
        assert collected.columns["sample"].partial

    def test_a_content_column_read_from_a_sample_counts_at_least_and_does_not_call_a_miss(
        self, tmp_path
    ):
        root = LocalDataRoot(str(tmp_path))
        collections = _big_folder(tmp_path)
        links = [lc.LinkRef("samplesheet", "sample", "nextclade", "direct", "seqName")]
        check = lc.check_links(root, collections, links, suggest=False)["checks"][0]
        # The first MAX_FILES samples are seen in the files read; the rest is not verified.
        assert (check["matched"], check["total"]) == (lc.MAX_FILES, 48)
        assert check["sampled"] is True
        assert check["unverified"] is True
        assert check["sample"] == {"read": lc.MAX_FILES, "total": 44}

    def test_a_target_read_in_full_is_not_partial_in_the_suggestions(self, tmp_path):
        root = LocalDataRoot(str(tmp_path))
        links = [lc.LinkRef("samplesheet", "sample", "nextclade", "direct", "sample")]
        suggestions = lc.check_links(root, _big_folder(tmp_path), links)["suggestions"]
        assert all(s["partial"] is False for s in suggestions)

    def test_more_paths_than_the_bound_make_the_wildcard_column_partial(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(lc, "MAX_PATHS", 30)
        root = LocalDataRoot(str(tmp_path))
        collected = lc.collect(root, *_big_folder(tmp_path)[1])
        assert len(collected.columns["sample"].values) == 30
        assert collected.columns["sample"].partial
        assert collected.sampled

    def test_a_multiqc_collection_of_more_reports_than_are_read_is_partial(self):
        collected = lc.Collected(
            tag="multiqc",
            type="multiqc",
            names=["S1"],
            files_total=40,
            files_read=20,
            names_partial=True,
        )
        check = lc.check_link(
            lc.LinkRef("sheet", "sample", "multiqc"),
            {"sheet": _table("sheet", {"sample": ["S1", "S2"]}), "multiqc": collected},
        )
        assert (check["matched"], check["total"]) == (1, 2)
        assert check["unverified"] is True
        assert check["sample"] == {"read": 20, "total": 40}
