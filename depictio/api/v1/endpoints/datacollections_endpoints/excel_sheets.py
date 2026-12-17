"""The sheets of an uploaded Excel workbook, each with a column preview.

Feeds the sheet picker of Add data and New project: a workbook is dropped, the
reader chooses its sheets, and one table collection is made per sheet
(``/create_from_upload`` with ``sheet_name``). Read-only and bounded: nothing is
stored, only the header and a few rows of each sheet are read, and the number of
sheets and columns listed is capped.
"""

from __future__ import annotations

import os
import tempfile
from typing import Any

from fastapi import HTTPException

from depictio.api.v1.configs.logging_init import logger

EXCEL_EXTENSIONS = ("xlsx", "xls")
#: Same ceiling as ``/create_from_upload``: a workbook the preview takes can be created.
MAX_WORKBOOK_BYTES = 50 * 1024 * 1024
#: Sheets listed; a workbook with more is refused rather than half shown.
MAX_SHEETS = 100
#: Rows read per sheet for the preview (the header plus these).
PREVIEW_ROWS = 5
#: Columns named per sheet; ``column_count`` still says how many there are.
MAX_PREVIEW_COLUMNS = 200
_MAX_CELL_CHARS = 80


def excel_format(filename: str | None) -> str | None:
    """``xlsx`` or ``xls`` from a file name, None for any other extension."""
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    return ext if ext in EXCEL_EXTENSIONS else None


def _cell_text(value: Any) -> str | None:
    """A cell as short text. Excel stores every number as a float: 12.0 reads 12."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)[:_MAX_CELL_CHARS]


def _sheet_preview(workbook: Any, name: str) -> dict[str, Any]:
    """One sheet's header, row count and first rows; never raises for a bad sheet."""
    entry: dict[str, Any] = {
        "name": name,
        "hidden": False,
        "row_count": 0,
        "column_count": 0,
        "columns": [],
        "rows": [],
        "empty": True,
    }
    try:
        sheet = workbook.load_sheet_by_name(name, n_rows=PREVIEW_ROWS)
        entry["hidden"] = str(sheet.visible).lower() != "visible"
        frame = sheet.to_polars()
    except Exception as exc:  # noqa: BLE001 - one unreadable sheet must not hide the others
        logger.debug(f"Sheet {name!r} could not be previewed: {exc}")
        entry["error"] = "This sheet could not be read."
        return entry
    if frame.width == 0:
        return entry
    entry["empty"] = False
    entry["column_count"] = frame.width
    # The sheet's own count is the row count of what a table would hold.
    entry["row_count"] = int(sheet.total_height)
    shown = frame.select(frame.columns[:MAX_PREVIEW_COLUMNS])
    entry["columns"] = list(shown.columns)
    entry["rows"] = [[_cell_text(value) for value in row] for row in shown.rows()]
    return entry


def list_excel_sheets(content: bytes, filename: str) -> dict[str, Any]:
    """The sheets of a workbook with a bounded preview each.

    400 for an empty or unreadable file, 413 above the size limit, 422 for a file
    that is not an Excel workbook or holds too many sheets.
    """
    file_format = excel_format(filename)
    if file_format is None:
        raise HTTPException(status_code=422, detail="Drop an .xlsx or .xls workbook.")
    if not content:
        raise HTTPException(status_code=400, detail=f"Empty upload: {filename}")
    if len(content) > MAX_WORKBOOK_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"File too large ({len(content) / (1024 * 1024):.1f}MB > "
                f"{MAX_WORKBOOK_BYTES / (1024 * 1024):.0f}MB limit)."
            ),
        )

    import fastexcel

    fd, temp_path = tempfile.mkstemp(suffix=f".{file_format}")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        try:
            workbook = fastexcel.read_excel(temp_path)
            names = list(workbook.sheet_names)
        except Exception as exc:  # noqa: BLE001 - the message names a temp path
            logger.warning(f"Workbook {filename!r} could not be opened: {exc}")
            raise HTTPException(
                status_code=400, detail=f"Could not read {filename} as an Excel workbook."
            ) from exc
        if len(names) > MAX_SHEETS:
            raise HTTPException(
                status_code=422,
                detail=f"This workbook has {len(names)} sheets; the limit is {MAX_SHEETS}.",
            )
        return {
            "filename": os.path.basename(filename.replace("\\", "/")),
            "file_format": file_format,
            "sheets": [_sheet_preview(workbook, name) for name in names],
        }
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
