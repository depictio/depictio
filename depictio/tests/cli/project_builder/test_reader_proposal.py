"""Reader options proposed from the start of a table, and honoured by ingestion."""

from __future__ import annotations

import pytest

from depictio.cli.cli.utils.data_root import LocalDataRoot
from depictio.project_builder import infer, match, reader_proposal, reading, validate
from depictio.project_builder.assemble import DcDraft, ReaderOptions, TableProps

from ..s3_stubs import write_tree

FILES = {
    "plain.csv": "id,val\na,1\nb,2\n",
    "comments.csv": "# made by a tool\n# version 1\nid,val\na,1\nb,2\n",
    "feature-table.tsv": "# Constructed from biom file\n#OTU ID\ts1\ts2\nf1\t1\t2\nf2\t3\t4\n",
    "metadata.tsv": "id\tval\n#q2:types\tnumeric\na\t1\nb\t2\n",
    "hashed-metadata.tsv": "#SampleID\tval\n#q2:types\tnumeric\na\t1\nb\t2\n",
    "regions.bed.tsv": "chr1\t0\t100\t5\nchr1\t100\t200\t7\nchr2\t0\t90\t1\n",
    "rownames.tsv": "A\tB\nr1\t1\t2\nr2\t3\t4\nr3\t5\t6\n",
    "pretty.tsv": "id\tcount\tshare\na\t1,234\t45%\nb\t2,345\t50.5%\nc\t3,456\t12%\n",
    "words.csv": "id,name\na,x\nb,y\n",
}


@pytest.fixture
def root(tmp_path):
    return LocalDataRoot(
        str(write_tree(tmp_path / "out", {k: v.encode() for k, v in FILES.items()}))
    )


def _reader(root, rel):
    return infer.suggest(root, rel)["reader"]


class TestProposal:
    def test_a_table_that_reads_as_is_gets_none(self, root):
        for rel in ("plain.csv", "words.csv"):
            assert _reader(root, rel) is None

    def test_leading_comment_lines_are_skipped(self, root):
        assert _reader(root, "comments.csv") == {"skip_rows": 2}

    def test_a_hash_header_is_kept(self, root):
        assert _reader(root, "feature-table.tsv") == {"skip_rows": 1}

    def test_the_qiime2_types_row_is_skipped_after_the_header(self, root):
        assert _reader(root, "metadata.tsv") == {"skip_rows_after_header": 1}
        assert _reader(root, "hashed-metadata.tsv") == {"skip_rows_after_header": 1}

    def test_a_first_row_of_numbers_means_no_header(self, root):
        assert _reader(root, "regions.bed.tsv") == {"has_header": False}

    def test_a_header_one_name_short_gets_an_index_column(self, root):
        assert _reader(root, "rownames.tsv") == {
            "has_header": False,
            "skip_rows": 1,
            "new_columns": ["index", "A", "B"],
        }

    def test_numbers_written_as_text_are_hinted(self, root):
        assert infer.suggest(root, "pretty.tsv")["hints"] == [
            {"column": "count", "kind": "thousands"},
            {"column": "share", "kind": "percent"},
        ]
        assert infer.suggest(root, "plain.csv")["hints"] == []


class TestHonoured:
    """With the proposal in the collection, ingestion reads the file."""

    @pytest.mark.parametrize(
        "rel, sep, columns",
        [
            ("comments.csv", ",", ["id", "val"]),
            ("feature-table.tsv", "\t", ["#OTU ID", "s1", "s2"]),
            ("metadata.tsv", "\t", ["id", "val"]),
            ("regions.bed.tsv", "\t", ["column_1", "column_2", "column_3", "column_4"]),
            ("rownames.tsv", "\t", ["index", "A", "B"]),
        ],
    )
    def test_the_read_follows_the_options(self, root, rel, sep, columns):
        proposal = _reader(root, rel)
        fmt = "tsv" if sep == "\t" else "csv"
        kwargs = ReaderOptions(**proposal).polars_kwargs()
        read = reading.read_for_ingest(root, rel, fmt, kwargs)
        assert read["ok"] is True, read
        assert read["columns"] == columns

    def test_without_the_options_ingestion_refuses_the_rownames_file(self, root):
        read = reading.read_for_ingest(root, "rownames.tsv", "tsv", {})
        assert read["ok"] is False

    def test_the_collection_checks_and_matches_with_them(self, root):
        dc = DcDraft(
            tag="rownames",
            type="table",
            mode="single",
            path="rownames.tsv",
            props=TableProps(
                format="tsv",
                separator="\t",
                reader=ReaderOptions(**_reader(root, "rownames.tsv")),
            ),
        )
        found = match.match_collection(root, "flat", None, dc)
        assert found["ingest_ok"] is True
        assert list(found["schema"]) == ["index", "A", "B"]


class TestValidated:
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"skip_rows_after_header": 1},
            {"new_columns": ["a", "b"], "has_header": False, "skip_rows": 1},
            {"truncate_ragged_lines": True},
        ],
    )
    def test_the_new_options_are_accepted(self, kwargs):
        validate._check_reader_options({"format": "csv", "polars_kwargs": kwargs}, "dc")

    @pytest.mark.parametrize(
        "kwargs",
        [{"skip_rows_after_header": True}, {"new_columns": "a"}, {"new_columns": [1]}],
    )
    def test_a_bad_value_is_refused(self, kwargs):
        with pytest.raises(Exception):
            validate._check_reader_options({"format": "csv", "polars_kwargs": kwargs}, "dc")

    def test_the_server_offers_them(self):
        from depictio.project_builder import capabilities

        offered = capabilities.capabilities("standalone", None)["reader_options"]
        assert {"skip_rows_after_header", "new_columns", "truncate_ragged_lines"} <= set(offered)


def test_the_proposal_module_reads_nothing_it_cannot(root):
    assert reader_proposal.propose(root, "missing.csv", ",") == {"reader": None, "hints": []}
