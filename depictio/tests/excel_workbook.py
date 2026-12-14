"""A tiny two-sheet workbook for tests, written with polars (xlsxwriter), never committed."""

from __future__ import annotations

from pathlib import Path

import polars as pl
import xlsxwriter

FUNDERS = pl.DataFrame({"funder": ["ERC", "SNF", "DFG"], "awarded": [12, 7, 9]})
COUNTRIES = pl.DataFrame(
    {"country": ["CH", "DE"], "rate": [0.31, 0.27], "applications": [120, 240], "note": [None, "x"]}
)


def write_workbook(path: Path, *, empty_sheet: bool = False) -> Path:
    """``Funders`` (2 columns, 3 rows) then ``Countries`` (4 columns, 2 rows)."""
    with xlsxwriter.Workbook(str(path)) as workbook:
        FUNDERS.write_excel(workbook, worksheet="Funders")
        COUNTRIES.write_excel(workbook, worksheet="Countries")
        if empty_sheet:
            workbook.add_worksheet("Blank")
    return path


def workbook_bytes(tmp_path: Path, **kwargs) -> bytes:
    return write_workbook(tmp_path / "workbook.xlsx", **kwargs).read_bytes()
