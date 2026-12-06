"""Multi-sheet Excel upload (#1525): listing the sheets, and reading the chosen one.

``POST /datacollections/excel_sheets`` previews every sheet of a workbook;
``/create_from_upload`` then makes one table per picked sheet, passing
``sheet_name`` down to ``pl.read_excel``. Workbooks are built in the test.
"""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from unittest.mock import patch

import polars as pl
import pytest
from fastapi import HTTPException, UploadFile

from depictio.api.v1.endpoints.datacollections_endpoints import (
    excel_sheets,
    table_manage,
    table_merge,
)
from depictio.api.v1.endpoints.datacollections_endpoints import routes as dc_routes
from depictio.api.v1.endpoints.datacollections_endpoints import utils as dc_utils
from depictio.tests.excel_workbook import COUNTRIES, FUNDERS, workbook_bytes, write_workbook


class TestListSheets:
    def test_every_sheet_comes_with_its_columns(self, tmp_path):
        listed = excel_sheets.list_excel_sheets(workbook_bytes(tmp_path), "funding.xlsx")
        assert listed["file_format"] == "xlsx"
        assert [s["name"] for s in listed["sheets"]] == ["Funders", "Countries"]
        funders, countries = listed["sheets"]
        assert funders["columns"] == ["funder", "awarded"]
        assert funders["row_count"] == 3
        assert funders["column_count"] == 2
        assert funders["rows"][0] == ["ERC", "12"]
        assert countries["columns"] == ["country", "rate", "applications", "note"]
        assert countries["rows"][0] == ["CH", "0.31", "120", None]
        assert countries["row_count"] == 2
        assert not funders["empty"]
        assert not funders["hidden"]

    def test_a_blank_sheet_is_listed_but_empty(self, tmp_path):
        listed = excel_sheets.list_excel_sheets(
            workbook_bytes(tmp_path, empty_sheet=True), "funding.xlsx"
        )
        blank = listed["sheets"][-1]
        assert blank["name"] == "Blank"
        assert blank["empty"] is True
        assert blank["columns"] == []

    def test_the_preview_is_bounded(self, tmp_path, monkeypatch):
        many = pl.DataFrame({f"c{i}": list(range(50)) for i in range(30)})
        path = tmp_path / "wide.xlsx"
        many.write_excel(str(path), worksheet="Wide")
        monkeypatch.setattr(excel_sheets, "MAX_PREVIEW_COLUMNS", 10)
        (sheet,) = excel_sheets.list_excel_sheets(path.read_bytes(), "wide.xlsx")["sheets"]
        assert len(sheet["columns"]) == 10
        assert sheet["column_count"] == 30
        assert sheet["row_count"] == 50
        assert len(sheet["rows"]) == excel_sheets.PREVIEW_ROWS
        assert all(len(row) == 10 for row in sheet["rows"])

    def test_too_many_sheets_are_refused(self, tmp_path, monkeypatch):
        monkeypatch.setattr(excel_sheets, "MAX_SHEETS", 1)
        with pytest.raises(HTTPException) as exc:
            excel_sheets.list_excel_sheets(workbook_bytes(tmp_path), "funding.xlsx")
        assert exc.value.status_code == 422

    @pytest.mark.parametrize(
        ("content", "filename", "status"),
        [
            (b"a,b\n1,2\n", "table.csv", 422),
            (b"", "empty.xlsx", 400),
            (b"this is not a workbook", "broken.xlsx", 400),
        ],
    )
    def test_what_is_not_a_workbook_is_refused(self, content, filename, status):
        with pytest.raises(HTTPException) as exc:
            excel_sheets.list_excel_sheets(content, filename)
        assert exc.value.status_code == status

    def test_the_size_limit_is_the_upload_limit(self, monkeypatch):
        assert excel_sheets.MAX_WORKBOOK_BYTES == dc_utils._MAX_UPLOAD_BYTES
        monkeypatch.setattr(excel_sheets, "MAX_WORKBOOK_BYTES", 10)
        with pytest.raises(HTTPException) as exc:
            excel_sheets.list_excel_sheets(b"x" * 11, "big.xlsx")
        assert exc.value.status_code == 413

    def test_the_route_needs_a_user_and_lists_the_sheets(self, tmp_path):
        content = workbook_bytes(tmp_path)

        def call(user):
            upload = UploadFile(file=io.BytesIO(content), filename="funding.xlsx")
            return asyncio.run(dc_routes.post_excel_sheets(file=upload, current_user=user))

        with pytest.raises(HTTPException) as exc:
            call(None)
        assert exc.value.status_code == 401
        assert [s["name"] for s in call(SimpleNamespace(id="u"))["sheets"]] == [
            "Funders",
            "Countries",
        ]


class TestSheetNameReachesTheReaders:
    def test_it_joins_the_polars_kwargs_of_a_workbook_only(self):
        build = dc_utils._build_polars_kwargs
        assert build("xlsx", ",", None, "none", True, "Countries") == {"sheet_name": "Countries"}
        assert build("xls", ",", None, "none", True, "Old") == {"sheet_name": "Old"}
        assert build("xlsx", ",", None, "none", True) == {}
        assert build("xlsx", ",", None, "none", True, "  ") == {}
        assert "sheet_name" not in build("csv", ",", None, "none", True, "Countries")

    def test_create_from_upload_hands_it_to_the_workflow(self, tmp_path):
        built = {}

        def fake_workflow(**kwargs):
            built.update(kwargs)
            return SimpleNamespace(id="w"), SimpleNamespace(id="d")

        with (
            patch.object(dc_utils, "_editable_project_and_token", return_value=("p", {})),
            patch.object(dc_utils, "_build_table_workflow", side_effect=fake_workflow),
            patch.object(dc_utils, "_push_workflow_and_ingest", return_value={"success": True}),
        ):
            dc_utils._create_dc_from_upload(
                project_id="p",
                name="Countries",
                description="",
                data_type="table",
                file_format="xlsx",
                separator=",",
                custom_separator=None,
                compression="none",
                has_header=True,
                file_bytes=workbook_bytes(tmp_path),
                filename="funding.xlsx",
                current_user=SimpleNamespace(id="u"),
                sheet_name="Countries",
            )
        assert built["polars_kwargs"] == {"sheet_name": "Countries"}
        assert built["file_format"] == "xlsx"

    def test_the_coordinate_check_reads_the_chosen_sheet(self, tmp_path):
        path = write_workbook(tmp_path / "w.xlsx")
        # "country" is on the second sheet only.
        dc_utils._validate_coord_columns_in_file(
            str(path), "xlsx", {"sheet_name": "Countries"}, "country", "rate"
        )
        with pytest.raises(HTTPException) as exc:
            dc_utils._validate_coord_columns_in_file(str(path), "xlsx", {}, "country", "rate")
        assert exc.value.status_code == 400

    def test_a_merge_file_reads_the_chosen_sheet(self, tmp_path):
        content = workbook_bytes(tmp_path)
        assert table_merge._read_incoming(content, "w.xlsx").columns == FUNDERS.columns
        picked = table_merge._read_incoming(content, "w.xlsx", "Countries")
        assert picked.columns == COUNTRIES.columns
        assert picked.height == COUNTRIES.height

    def test_an_unknown_sheet_is_a_clean_400(self, tmp_path):
        with pytest.raises(HTTPException) as exc:
            table_manage._read_uploaded_table(
                workbook_bytes(tmp_path), "w.xlsx", "xlsx", {"sheet_name": "Nope"}
            )
        assert exc.value.status_code == 400
