"""Reading a table as ingestion reads it: what the plan and the matches predict."""

from __future__ import annotations

from depictio.cli.cli.utils.data_root import LocalDataRoot
from depictio.cli.cli.utils.file_preview import preview_root_file
from depictio.project_builder import match, plan, reading
from depictio.project_builder.assemble import (
    DcDraft,
    ReaderOptions,
    TableProps,
    build_template,
)

from ..s3_stubs import write_tree
from ._fixtures import project, table_dc

# A QIIME 2 relative abundance table: a comment line narrower than the table.
REL_TABLE = b"# Constructed from biom file\n#OTU ID\ts1\ts2\nA\t1\t2\nB\t3\t4\n"
# SnpEff's genes table: a comment line, then the header (itself starting with #).
GENES = (
    b"# The following table is formatted as tab separated values.\n#GeneName\tGeneId\tn\nN\tg1\t1\n"
)
GOOD = b"gene\tcount\nA\t1\nB\t2\n"


def _tsv(tag: str, path: str, **fields) -> DcDraft:
    return DcDraft(
        tag=tag,
        type="table",
        mode="single",
        path=path,
        props=TableProps(format="tsv", separator="\t", **fields),
    )


class TestReadForIngest:
    def test_a_table_ingestion_reads(self, tmp_path):
        root = LocalDataRoot(str(write_tree(tmp_path / "r", {"a.tsv": GOOD})))
        read = reading.read_for_ingest(root, "a.tsv", "tsv", {"separator": "\t"})
        assert read["ok"] is True
        assert read["schema"] == {"gene": "String", "count": "Int64"}

    def test_a_comment_line_over_a_wider_table_is_refused(self, tmp_path):
        root = LocalDataRoot(str(write_tree(tmp_path / "r", {"rel-table-2.tsv": REL_TABLE})))
        read = reading.read_for_ingest(root, "rel-table-2.tsv", "tsv", {"separator": "\t"})
        assert read["ok"] is False
        assert "found more fields than defined in" in read["error"]
        assert "Consider setting" not in read["error"]

    def test_the_reader_options_are_honoured(self, tmp_path):
        root = LocalDataRoot(str(write_tree(tmp_path / "r", {"x.tsv": REL_TABLE})))
        read = reading.read_for_ingest(root, "x.tsv", "tsv", {"separator": "\t", "skip_rows": 1})
        assert read["ok"] is True
        assert read["columns"] == ["#OTU ID", "s1", "s2"]

    def test_a_json_sheet_is_not_judged(self, tmp_path):
        root = LocalDataRoot(str(write_tree(tmp_path / "r", {"p.json": b'{"a": 1}'})))
        assert reading.read_for_ingest(root, "p.json", "csv", {})["ok"] is None


class TestMatchPredictsIngestion:
    def test_a_refused_file_is_named(self, tmp_path):
        root = LocalDataRoot(
            str(write_tree(tmp_path / "r", {"ok.tsv": GOOD, "rel-table-2.tsv": REL_TABLE}))
        )
        result = match.match_collection(root, "flat", None, _tsv("rel", "rel-table-2.tsv"))
        assert result["ingest_ok"] is False
        assert result["ingest_failed"] == 1
        assert result["ingest_errors"][0]["file"] == "rel-table-2.tsv"
        assert result["schema"] is None

    def test_a_good_file_is_ok(self, tmp_path):
        root = LocalDataRoot(str(write_tree(tmp_path / "r", {"ok.tsv": GOOD})))
        result = match.match_collection(root, "flat", None, _tsv("ok", "ok.tsv"))
        assert (result["ingest_ok"], result["ingest_failed"], result["ingest_errors"]) == (
            True,
            0,
            [],
        )

    def test_the_reader_options_make_the_file_readable(self, tmp_path):
        root = LocalDataRoot(str(write_tree(tmp_path / "r", {"g.tsv": GENES})))
        dc = _tsv("genes", "g.tsv", reader=ReaderOptions(skip_rows=1))
        result = match.match_collection(root, "flat", None, dc)
        assert result["ingest_ok"] is True
        assert list(result["schema"]) == ["#GeneName", "GeneId", "n"]
        assert (
            match.match_collection(root, "flat", None, _tsv("genes", "g.tsv"))["ingest_ok"] is False
        )


class TestPlanPredictsIngestion:
    def test_a_row_per_collection_says_whether_it_will_ingest(self, tmp_path):
        root = LocalDataRoot(
            str(write_tree(tmp_path / "r", {"ok.tsv": GOOD, "rel-table-2.tsv": REL_TABLE}))
        )
        template = build_template(
            project(
                _tsv("fine", "ok.tsv"),
                _tsv("rel", "rel-table-2.tsv"),
                table_dc("sheet", path="ok.tsv"),
            )
        )
        rows = {
            r["data_collection_tag"]: r
            for r in plan.plan_inline(template, root)["data_collections"]
        }
        assert rows["fine"]["ingest_ok"] is True
        assert rows["rel"]["ingest_ok"] is False
        assert rows["rel"]["ingest_failed"] == 1
        assert "found more fields" in rows["rel"]["ingest_errors"][0]["error"]


class TestPreviewDoesNotStripSilently:
    def test_the_default_read_counts_the_lines_it_drops(self, tmp_path):
        root = LocalDataRoot(str(write_tree(tmp_path / "r", {"x.tsv": REL_TABLE})))
        preview = preview_root_file(root, "x.tsv")
        assert preview.columns == ["#OTU ID", "s1", "s2"]
        assert preview.skipped_lines == 1
        assert preview.skipped_text == ["# Constructed from biom file"]

    def test_with_the_reader_options_it_reads_what_ingestion_reads(self, tmp_path):
        root = LocalDataRoot(str(write_tree(tmp_path / "r", {"x.tsv": REL_TABLE})))
        preview = preview_root_file(root, "x.tsv", reader={"skip_rows": 1}, infer_types=True)
        assert preview.columns == ["#OTU ID", "s1", "s2"]
        assert preview.skipped_lines == 1
        assert preview.dtypes == {"#OTU ID": "String", "s1": "Int64", "s2": "Int64"}

    def test_without_the_options_ingestions_refusal_is_shown(self, tmp_path):
        root = LocalDataRoot(str(write_tree(tmp_path / "r", {"x.tsv": REL_TABLE})))
        preview = preview_root_file(root, "x.tsv", reader={})
        assert preview.format == "none"
        assert "found more fields" in (preview.read_error or "")
