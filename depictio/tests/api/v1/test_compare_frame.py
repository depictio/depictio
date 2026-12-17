"""``_compare_frame``: the rows a comparison reads, with the scan replaced by a frame."""

from __future__ import annotations

import polars as pl
import pytest
from bson import ObjectId
from fastapi import HTTPException

from depictio.api.v1.endpoints.dashboards_endpoints import routes

DC_ID = str(ObjectId())
GROUPS = [{"name": "a", "column_name": "sp", "values": ["x"], "color": "#112233"}]


class _FakeDeltatables:
    def find_one(self, *_args, **_kwargs):
        return {"delta_table_location": "s3://bucket/dc"}


@pytest.fixture
def scan(monkeypatch):
    data = pl.LazyFrame({"sp": ["x", "y"], "len": [1.5, 2.5], "name": ["p", "q"]})
    monkeypatch.setattr("depictio.api.v1.db.deltatables_collection", _FakeDeltatables())
    monkeypatch.setattr(
        "depictio.api.v1.deltatables_utils.open_deltatable_scan", lambda **_kw: data
    )


def _frame(y_column, dc_type="table"):
    return routes._compare_frame(
        dc_id=DC_ID,
        dc_info={"dc_type": dc_type, "workflow_id": str(ObjectId())},
        y_column=y_column,
        groups=GROUPS,
        delta_version=None,
    )


def test_reads_only_the_measure_and_the_group_columns(scan):
    assert sorted(_frame("len").columns) == ["len", "sp"]


def test_count_reads_the_group_column_only(scan):
    assert _frame(None).columns == ["sp"]


def test_a_text_column_is_not_a_measure(scan):
    with pytest.raises(HTTPException) as exc:
        _frame("name")
    assert exc.value.status_code == 400


def test_an_unknown_column_is_404(scan):
    with pytest.raises(HTTPException) as exc:
        _frame("nope")
    assert exc.value.status_code == 404


def test_only_tables_compare(scan):
    with pytest.raises(HTTPException) as exc:
        _frame("len", dc_type="multiqc")
    assert exc.value.status_code == 400
