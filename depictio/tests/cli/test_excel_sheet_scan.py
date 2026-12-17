"""``polars_kwargs: {sheet_name: X}`` of a data collection reaches ``pl.read_excel`` at ingestion (#1525).

The UI upload and a hand-written ``project.yaml`` end in the same place: the
CLI's format dispatch (``deltatables._lazy_scan_path``) reads the workbook with
the collection's ``polars_kwargs``, so the sheet named there is the table.
"""

from __future__ import annotations

import polars as pl
import pytest

from depictio.cli.cli.utils.deltatables import _lazy_scan_path
from depictio.models.models.data_collections_types.table import DCTableConfig
from depictio.tests.excel_workbook import COUNTRIES, FUNDERS, write_workbook


@pytest.fixture
def workbook(tmp_path):
    return write_workbook(tmp_path / "funding.xlsx")


def _scan(path, kwargs):
    # A test file in the temp dir, read as the CLI would (unconfined).
    return _lazy_scan_path(str(path), "xlsx", kwargs, confine=False).collect()


def test_no_sheet_reads_the_first(workbook):
    assert _scan(workbook, {}).equals(FUNDERS)


def test_the_named_sheet_is_the_table(workbook):
    frame = _scan(workbook, {"sheet_name": "Countries"})
    assert frame.columns == COUNTRIES.columns
    assert frame["country"].to_list() == ["CH", "DE"]
    assert frame["applications"].dtype == pl.Int64


def test_a_collection_config_carries_the_sheet_to_the_reader(workbook):
    config = DCTableConfig(format="xlsx", polars_kwargs={"sheet_name": "Countries"})
    assert _scan(workbook, dict(config.polars_kwargs)).height == COUNTRIES.height


def test_an_unknown_sheet_fails_loudly(workbook):
    with pytest.raises(Exception, match="Nope"):
        _scan(workbook, {"sheet_name": "Nope"})
