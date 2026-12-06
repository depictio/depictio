#!/usr/bin/env python3
"""Hand-drawn schema of the multi-sheet Excel upload (#1525).

A dropped workbook is read once for its sheets (name, size, first rows), the
user ticks the ones they want, and each ticked sheet becomes its own table data
collection, named after it. The Project Builder gets the same choice as a
``sheet_name`` option. Built on the shared sketch toolkit; the seeded jitter
makes re-runs byte-identical.

Usage::

    python dev/diagrams/excel_sheets.py            # writes docs/images/*.svg/.png
    python dev/diagrams/excel_sheets.py --no-png   # svg only (no browser render)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from sketch import (  # noqa: E402
    BLUE,
    DIM,
    GREEN,
    GREY,
    INK,
    LIGHT_GREY,
    TICK_GREEN,
    VIOLET,
    WHITE,
    YELLOW,
    Box,
    Sketch,
    browser,
    circle,
    ellipse,
    field,
    table_stack,
    tick,
    write,
)

OUT = Path(__file__).resolve().parent.parent.parent / "docs" / "images" / "excel-sheets"

W, H = 1640, 860

SHEETS = (
    # name, columns, rows, ticked
    ("Applications", 6, "1 240", True),
    ("Countries", 3, "40", True),
    ("Funders", 4, "12", False),
    ("Notes", 0, "0", False),
)


def badge(s: Sketch, cx: float, cy: float, n: int) -> None:
    """A numbered step marker: the reading order of the picture."""
    s.dot(cx, cy, 14, fill="#ffd43b", width=1.8)
    s.text(cx, cy + 5.5, str(n), size=16, weight="bold")


def checkbox(s: Sketch, x: float, y: float, ticked: bool, *, enabled: bool = True) -> None:
    s.rect(Box(x, y, 18, 18, WHITE if enabled else LIGHT_GREY, ""), colour=INK if enabled else GREY)
    if ticked:
        tick(s, x + 9, y + 9, size=6)


def eye(s: Sketch, cx: float, cy: float) -> None:
    ellipse(s, cx, cy, 11, 6, WHITE)
    circle(s, cx, cy, 3, "#adb5bd")


def workbook(s: Sketch, x: float, y: float, w: float, h: float) -> None:
    """A spreadsheet: a grid with sheet tabs along its bottom edge."""
    s.rect(Box(x, y, w, h, WHITE, ""))
    s.shade(x + 2, y + 2, w - 4, 24, fill=GREEN, opacity=1.0)
    for i in range(1, 6):
        s.line(x, y + i * 26, x + w, y + i * 26, colour=GREY, amount=0.4, passes=1, width=1)
    for i in range(1, 4):
        s.line(x + i * w / 4, y, x + i * w / 4, y + 156, colour=GREY, amount=0.4, passes=1, width=1)
    tab_y = y + h - 30
    s.line(x, tab_y, x + w, tab_y, amount=0.6, passes=1)
    tx = x + 6
    for i, (name, *_rest) in enumerate(SHEETS):
        tw = 10 + len(name) * 7.2
        s.rect(
            Box(tx, tab_y + 3, tw, 22, WHITE if i else GREEN, ""), colour=INK if i == 0 else GREY
        )
        s.text(tx + tw / 2, tab_y + 19, name, size=11.5, colour=INK if i == 0 else DIM)
        tx += tw + 4


def build_flow() -> Sketch:
    s = Sketch(W, H, seed=1525)
    s.heading(
        40,
        52,
        "One Excel workbook, one table per sheet",
        "Add data reads the workbook's sheets, the user ticks the ones they want, "
        "and each ticked sheet becomes its own table data collection.",
    )

    # ---- 1. the dropped workbook ---------------------------------------
    wb_x, wb_y = 40, 150
    s.text(wb_x + 22, wb_y - 14, "`grants.xlsx` dropped on Add data", size=15, anchor="start")
    workbook(s, wb_x, wb_y, 330, 200)
    badge(s, wb_x, wb_y, 1)
    s.text(wb_x, wb_y + 232, "4 sheets, one of them empty", size=13.5, anchor="start", colour=DIM)

    # ---- 1 -> the endpoint ---------------------------------------------
    s.arrow(wb_x + 340, 250, 448, 250)
    s.text(410, 236, "upload", size=13, colour=DIM)

    # ---- 2. the endpoint ---------------------------------------------
    api = Box(450, 128, 470, 244, YELLOW, "")
    s.rect(api)
    badge(s, api.x, api.y, 2)
    s.text(api.cx, api.y + 34, "`POST /depictio/api/v1/datacollections/excel_sheets`", size=14.5)
    s.text(api.cx, api.y + 58, "read-only: nothing is written, size-bounded", size=13, colour=DIM)
    s.text(api.x + 24, api.y + 92, "one entry per sheet:", size=14, anchor="start")
    rows = (
        ("`name`", "the sheet's name"),
        ("`column_count`, `columns`", "its size and first column names"),
        ("`row_count`", "how many rows"),
        ("`rows`", "the first rows, for the preview"),
        ("`empty`", "listed, but never pre-ticked"),
    )
    for i, (key, what) in enumerate(rows):
        yy = api.y + 118 + i * 24
        s.text(api.x + 36, yy, key, size=13.5, anchor="start")
        s.text(api.right - 24, yy, what, size=13, anchor="end", colour=DIM)

    # ---- 2 -> the picker ----------------------------------------------
    s.arrow(api.right + 2, 250, 988, 250)
    s.text(954, 236, "sheets", size=13, colour=DIM)

    # ---- 3. the sheet picker -------------------------------------------
    px, py, pw, ph = 990, 128, 610, 350
    browser(s, px, py, pw, ph)
    badge(s, px, py, 3)
    s.text(px + 24, py + 58, "grants.xlsx", size=16, anchor="start", weight="bold")
    s.text(px + pw - 24, py + 58, "one checkbox per sheet", size=13, anchor="end", colour=DIM)
    for i, (name, cols, nrows, ticked) in enumerate(SHEETS):
        ry = py + 78 + i * 50
        empty = cols == 0
        row = Box(px + 20, ry, pw - 40, 42, BLUE if ticked else WHITE, "")
        s.rect(row, colour=INK if ticked else GREY)
        checkbox(s, row.x + 14, ry + 12, ticked, enabled=not empty)
        s.text(row.x + 46, ry + 27, name, size=15, anchor="start", colour=INK if not empty else DIM)
        detail = "empty sheet" if empty else f"{cols} columns · {nrows} rows"
        s.text(row.x + 190, ry + 27, detail, size=13, anchor="start", colour=DIM)
        if not empty:
            eye(s, row.right - 26, ry + 21)
    s.text(
        px + 24,
        py + ph - 40,
        "the eye shows the first rows;",
        size=12.5,
        anchor="start",
        colour=DIM,
    )
    s.text(
        px + 24,
        py + ph - 18,
        "Add / Next wait while the workbook is read",
        size=12.5,
        anchor="start",
        colour=DIM,
    )

    # ---- 3 -> 4. the tables --------------------------------------------
    s.arrow(1295, py + ph + 6, 1295, 550)
    s.text(1280, 516, "submit: one `/create_from_upload`", size=13, anchor="end", colour=DIM)
    s.text(1280, 536, "per ticked sheet, with its `sheet_name`", size=13, anchor="end", colour=DIM)

    out = Box(990, 558, 610, 210, GREEN, "")
    s.rect(out, colour=TICK_GREEN)
    badge(s, out.x, out.y, 4)
    s.text(out.cx, out.y + 32, "One table data collection per ticked sheet", size=17, weight="bold")
    for i, name in enumerate(("Applications", "Countries")):
        tx = out.x + 50 + i * 200
        table_stack(s, tx, out.y + 64, 110, 76, WHITE, n=1)
        s.text(tx + 55, out.y + 170, name, size=15, weight="bold")
        s.text(tx + 55, out.y + 192, "named after its sheet", size=12.5, colour=DIM)
    s.text(out.right - 24, out.y + 100, "Funders, Notes:", size=13, anchor="end", colour=DIM)
    s.text(
        out.right - 24, out.y + 122, "not ticked, not created", size=13, anchor="end", colour=DIM
    )

    # ---- the Project Builder door --------------------------------------
    pb = Box(40, 558, 880, 210, VIOLET, "")
    s.rect(pb, dashed=True)
    s.text(
        64, pb.y + 32, "Same choice in the Project Builder", size=17, anchor="start", weight="bold"
    )
    s.text(
        64,
        pb.y + 56,
        "a table of format `xlsx` / `xls` gets a Sheet option",
        size=13.5,
        anchor="start",
        colour=DIM,
    )
    field(s, 64, pb.y + 76, 300, "Sheet", "Applications")
    s.arrow(380, pb.y + 110, 470, pb.y + 110)
    code = Box(484, pb.y + 74, 410, 92, WHITE, "")
    s.rect(code, colour=GREY)
    for i, line in enumerate(
        ("`format: xlsx`", "`sheet_name: Applications`", "`# or sheet_id: 0, never both`")
    ):
        s.text(
            code.x + 16,
            code.y + 26 + i * 26,
            line,
            size=14,
            anchor="start",
            colour=DIM if i == 2 else INK,
        )
    s.text(
        64,
        pb.y + 192,
        "in the table config of the scan; unset reads the first sheet, as before",
        size=13,
        anchor="start",
        colour=DIM,
    )

    s.text(
        40,
        H - 50,
        "Unchanged by design: a plain-folder New project still reads only the first sheet "
        "of an .xlsx it finds.",
        size=14.5,
        anchor="start",
        colour=DIM,
    )
    return s


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-png", action="store_true", help="skip the browser PNG render")
    args = parser.parse_args()
    write(build_flow(), OUT, "flow", png=not args.no_png)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
