"""The raw "provider" collection a recipe reads through ``dc_ref``.

A recipe that reads another collection (``<tool>_raw``) gets a provider built from
its own matched files. Five things kept the composer from building it, so the
recipe was left out with "needs the '<x>_raw' collection, not found":

1. the path column (``source_path``) was looked for in the file, where it never is;
2. the provider scan did not add that column (``include_file_paths``);
3. the header check parsed a column opening with numbers as numbers, and rejected the
   file for a later ``X``;
4. a file whose extension is not csv/tsv/txt/parquet was never a table, whatever the
   format a source declares;
5. the provider held the files of the first dependent only.
"""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest

from depictio.cli.cli.utils.compose import (
    Collection,
    Skipped,
    _collection_frame,
    _has_columns,
    _resolve_dependencies,
    compose_run,
    read_sample,
    table_format,
)


def _put(root: Path, rel: str, text: str) -> str:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    return rel


def _dependent(files: list[str], tag: str = "peaks", **kwargs) -> Collection:
    kwargs.setdefault("needs", ["x_raw"])
    return Collection(
        tag=tag, kind="recipe", config={}, description="a recipe", files=files, **kwargs
    )


def _provider(collections: list[Collection]) -> Collection:
    providers = [c for c in collections if c.kind == "provider"]
    assert len(providers) == 1, [c.tag for c in collections]
    return providers[0]


def _kwargs(collection: Collection) -> dict:
    return collection.config["dc_specific_properties"].get("polars_kwargs", {})


# ---------------------------------------------------------------------------
# 1. The path column is not looked for in the file
# ---------------------------------------------------------------------------


def test_path_column_is_not_required_in_the_raw_file(tmp_path: Path) -> None:
    rel = _put(tmp_path, "a/S1.tsv", "chr\tstart\nchr1\t5\n")
    skipped: list[Skipped] = []
    dependent = _dependent([rel], need_columns={"x_raw": ["chr", "source_path"]})
    ordered = _resolve_dependencies([dependent], skipped, tmp_path)
    assert skipped == []
    assert _provider(ordered).files == [rel]
    assert ordered[0].kind == "provider" and ordered[-1] is dependent


def test_other_columns_are_still_required(tmp_path: Path) -> None:
    rel = _put(tmp_path, "a/S1.tsv", "chr\tstart\nchr1\t5\n")
    skipped: list[Skipped] = []
    dependent = _dependent([rel], need_columns={"x_raw": ["chr", "end", "source_path"]})
    ordered = _resolve_dependencies([dependent], skipped, tmp_path)
    assert ordered == []
    assert "needs the 'x_raw' collection, not found" in skipped[0].why


def test_a_source_path_with_another_name_is_not_required_either(tmp_path: Path) -> None:
    rel = _put(tmp_path, "a/S1.tsv", "chr\tstart\nchr1\t5\n")
    skipped: list[Skipped] = []
    dependent = _dependent(
        [rel], need_columns={"x_raw": ["chr", "origin"]}, path_columns={"x_raw": "origin"}
    )
    ordered = _resolve_dependencies([dependent], skipped, tmp_path)
    assert skipped == []
    assert _provider(ordered).files == [rel]


# ---------------------------------------------------------------------------
# 2. The provider scan adds the path column
# ---------------------------------------------------------------------------


def test_provider_scan_includes_the_file_path_column(tmp_path: Path) -> None:
    rel = _put(tmp_path, "a/S1.tsv", "chr\tstart\nchr1\t5\n")
    dependent = _dependent([rel], need_columns={"x_raw": ["chr", "source_path"]})
    provider = _provider(_resolve_dependencies([dependent], [], tmp_path))
    kwargs = _kwargs(provider)
    assert kwargs["include_file_paths"] == "source_path"
    assert kwargs["separator"] == "\t"  # the table config is otherwise unchanged
    assert provider.config["dc_specific_properties"]["format"] == "tsv"


def test_provider_scan_uses_the_sources_own_path_name(tmp_path: Path) -> None:
    rel = _put(tmp_path, "a/S1.tsv", "chr\tstart\nchr1\t5\n")
    dependent = _dependent(
        [rel], need_columns={"x_raw": ["chr", "origin"]}, path_columns={"x_raw": "origin"}
    )
    provider = _provider(_resolve_dependencies([dependent], [], tmp_path))
    assert _kwargs(provider)["include_file_paths"] == "origin"


def test_provider_scan_without_a_path_column_adds_none(tmp_path: Path) -> None:
    rel = _put(tmp_path, "a/S1.tsv", "chr\tstart\nchr1\t5\n")
    dependent = _dependent([rel], need_columns={"x_raw": ["chr"]})
    provider = _provider(_resolve_dependencies([dependent], [], tmp_path))
    assert "include_file_paths" not in _kwargs(provider)


def test_the_path_column_is_in_the_rows_compose_checks_a_recipe_against(tmp_path: Path) -> None:
    rel = _put(tmp_path, "a/S1.tsv", "chr\tstart\nchr1\t5\n")
    dependent = _dependent([rel], need_columns={"x_raw": ["chr", "source_path"]})
    provider = _provider(_resolve_dependencies([dependent], [], tmp_path))
    frame = _collection_frame(provider, tmp_path)
    assert frame is not None
    assert frame.columns == ["chr", "start", "source_path"]
    assert frame["source_path"].to_list() == [str(tmp_path / rel)]


# ---------------------------------------------------------------------------
# 3. A column that opens with numbers and holds text later
# ---------------------------------------------------------------------------


@pytest.fixture
def late_text(tmp_path: Path) -> Path:
    # `chr` opens with 1, 2, 3 and holds X on the fourth line.
    _put(tmp_path, "peaks.tsv", "chr\tstart\n1\t10\n2\t20\n3\t30\nX\t40\n")
    return tmp_path


def test_header_check_reads_every_column_as_text(late_text: Path) -> None:
    assert _has_columns(late_text, "peaks.tsv", ["chr", "start"])
    assert not _has_columns(late_text, "peaks.tsv", ["chr", "end"])


def test_read_sample_survives_text_after_a_run_of_numbers(late_text: Path) -> None:
    for rows in (1, 3, 1000):
        frame = read_sample(late_text / "peaks.tsv", rows=rows)
        assert frame is not None and frame.columns == ["chr", "start"]
    # The column types a raw collection reports fall back to text for it.
    assert read_sample(late_text / "peaks.tsv", rows=1)["chr"].dtype == pl.String


def test_late_text_does_not_cost_the_recipe_its_provider(late_text: Path) -> None:
    skipped: list[Skipped] = []
    dependent = _dependent(["peaks.tsv"], need_columns={"x_raw": ["chr", "source_path"]})
    ordered = _resolve_dependencies([dependent], skipped, late_text)
    assert skipped == [] and _provider(ordered).files == ["peaks.tsv"]


# ---------------------------------------------------------------------------
# 4. A declared format wins over the extension
# ---------------------------------------------------------------------------


def test_table_format_follows_the_extension_unless_a_format_is_declared() -> None:
    assert table_format("a/S1.strelka.FILTER.summary") is None
    assert table_format("a/S1.tsv") == ("tsv", "\t")
    assert table_format("a/S1.summary", declared="tsv") == ("tsv", "\t")
    assert table_format("a/S1.qual", declared="CSV") == ("csv", ",")
    assert table_format("a/S1.parquet", declared="parquet") == ("parquet", None)
    # The declaration wins over an extension that says otherwise.
    assert table_format("a/S1.csv", declared="tsv") == ("tsv", "\t")
    # A format that is not tabular declares nothing.
    assert table_format("a/S1.summary", declared="vcf") is None


def test_read_sample_reads_a_declared_format(tmp_path: Path) -> None:
    _put(tmp_path, "S1.summary", "FILTER\tN\nPASS\t90\nLowQual\t10\n")
    assert read_sample(tmp_path / "S1.summary") is None
    frame = read_sample(tmp_path / "S1.summary", declared="tsv")
    assert frame is not None and frame.columns == ["FILTER", "N"]


def test_a_declared_format_makes_an_odd_extension_a_provider(tmp_path: Path) -> None:
    rel = _put(tmp_path, "a/S1.summary", "FILTER\tN\nPASS\t90\nLowQual\t10\n")
    columns = {"x_raw": ["FILTER", "N", "source_path"]}
    undeclared = _resolve_dependencies(
        [_dependent([rel], need_columns=columns)], skipped := [], tmp_path
    )
    assert undeclared == [] and "not found" in skipped[0].why

    declared = _dependent([rel], need_columns=columns, need_formats={"x_raw": "tsv"})
    provider = _provider(_resolve_dependencies([declared], [], tmp_path))
    assert provider.files == [rel]
    assert provider.config["dc_specific_properties"]["format"] == "tsv"
    assert _kwargs(provider)["separator"] == "\t"


# ---------------------------------------------------------------------------
# 5. The provider holds the files of every dependent
# ---------------------------------------------------------------------------


def test_provider_files_are_the_union_over_its_dependents(tmp_path: Path) -> None:
    a = _put(tmp_path, "a/S1.tsv", "chr\tstart\nchr1\t5\n")
    b = _put(tmp_path, "b/S2.tsv", "chr\tstart\nchr2\t7\n")
    shared = _put(tmp_path, "c/S3.tsv", "chr\tstart\nchr3\t9\n")
    columns = {"x_raw": ["chr", "source_path"]}
    first = _dependent([a, shared], tag="first", need_columns=columns)
    second = _dependent([shared, b], tag="second", need_columns=columns)
    ordered = _resolve_dependencies([first, second], [], tmp_path)
    provider = _provider(ordered)
    assert sorted(provider.files) == sorted({a, b, shared})
    assert len(provider.files) == 3
    # One scan covering all three files.
    assert provider.config["metatype"] == "Aggregate"
    pattern = provider.config["scan"]["scan_parameters"]["regex_config"]["pattern"]
    assert all(f in pattern.replace("\\", "") for f in (a, b, shared))


def test_a_dependent_with_other_columns_does_not_widen_the_provider(tmp_path: Path) -> None:
    a = _put(tmp_path, "a/S1.tsv", "chr\tstart\nchr1\t5\n")
    other = _put(tmp_path, "b/S2.tsv", "gene\tcount\ng1\t5\n")
    first = _dependent([a], tag="first", need_columns={"x_raw": ["chr", "source_path"]})
    second = _dependent([other], tag="second", need_columns={"x_raw": ["gene", "source_path"]})
    ordered = _resolve_dependencies([first, second], [], tmp_path)
    assert _provider(ordered).files == [a]


# ---------------------------------------------------------------------------
# End to end: a tool whose recipe reads a raw scan with the path column
# ---------------------------------------------------------------------------


def test_seqfu_stats_gets_its_raw_collection(tmp_path: Path) -> None:
    _put(
        tmp_path,
        "qc/S1/S1_after.tsv",
        "File\t#Seq\tTotal bp\tAvg\tN50\tN75\tN90\tauN\tMin\tMax\n"
        "S1_R1.fq.gz\t100\t15000\t150.0\t150\t150\t150\t150.0\t140\t151\n",
    )
    composition = compose_run(tmp_path)
    by_tag = {c.tag: c for c in composition.collections}
    assert "seqfu_stats" in by_tag, [s.why for s in composition.skipped]
    raw = by_tag["seqfu_stats_raw"]
    assert raw.kind == "provider" and raw.files == ["qc/S1/S1_after.tsv"]
    assert _kwargs(raw)["include_file_paths"] == "source_path"
    assert not [s for s in composition.skipped if "not found" in s.why]


def test_a_scan_built_for_a_recipe_without_rows_is_not_written(tmp_path: Path) -> None:
    # GenomeScope's broad `**/*summary.txt` reaches another tool's report; no row parses
    # as a GenomeScope summary, so the recipe is dropped and its raw scan goes with it.
    import yaml

    from depictio.cli.cli.utils.compose import ComposedTemplate, compose_template

    _put(tmp_path, "qc/macs_peak.summary.txt", "peaks\tfold\n10\t2.5\n")
    _put(
        tmp_path,
        "qc/S1/S1_after.tsv",
        "File\t#Seq\tTotal bp\tAvg\tN50\tN75\tN90\tauN\tMin\tMax\n"
        "S1_R1.fq.gz\t100\t15000\t150.0\t150\t150\t150\t150.0\t140\t151\n",
    )
    result = compose_template(tmp_path, out_dir=tmp_path / "out")
    assert isinstance(result, ComposedTemplate)
    project = yaml.safe_load((result.template_dir / "template.yaml").read_text())
    tags = {
        dc["data_collection_tag"] for wf in project["workflows"] for dc in wf["data_collections"]
    }
    assert "genomescope_raw" not in tags
    assert {"seqfu_stats_raw", "seqfu_stats"} <= tags
