#!/usr/bin/env python3
"""Render how a notebook export picks the columns of each data collection, as a
hand-drawn SVG (+ PNG).

* ``columns`` — the tiles, filters and exported state name columns; those that
  exist in the collection's schema are what ``client.data(<dc>, columns=[...])``
  loads. A code-mode figure (free code), an unknown schema or a column name with
  a comma loads the whole table instead (#1497).

Usage:
    python dev/diagrams/notebook_export_columns.py --out docs/images/notebook-export-columns
    # writes <out>_columns.svg/.png

See sketch.py for the drawing primitives and the PNG rendering requirements.
"""

from __future__ import annotations

import sys
from pathlib import Path

import typer

sys.path.insert(0, str(Path(__file__).parent))

from sketch import (  # noqa: E402
    BLUE,
    DIM,
    GREEN,
    INK,
    ORANGE,
    PINK,
    YELLOW,
    Box,
    Sketch,
    terminal,
    tick,
    write,
)

app = typer.Typer(add_completion=False)

W, H = 1500, 900
OK = "#2b8a3e"
GREY_INK = "#adb5bd"

# crisprseq_indels, as the issue measured it: 14 columns, the tiles read 3.
COLUMNS = [
    "sample",
    "guide",
    "gene",
    "chrom",
    "start",
    "end",
    "indel_type",
    "indel_size",
    "reads",
    "freq",
    "quality",
    "strand",
    "barcode",
    "batch",
]
READ = {"sample": "table + filter", "indel_type": "figure", "reads": "card"}
COL_W, COL_H = 46, 190


def table_columns(s: Sketch, x: float, y: float, *, read: set[str], all_read: bool) -> None:
    """The collection drawn as its columns: read ones coloured, the rest faded."""
    for i, name in enumerate(COLUMNS):
        used = all_read or name in read
        box = Box(x + i * COL_W, y, COL_W - 4, COL_H, GREEN if used else LIGHT, "")
        s.rect(box, colour=INK if used else GREY_INK)
        s.text_rotated(
            box.cx + 5,
            y + COL_H - 10,
            f"`{name}`",
            rotate=-90,
            size=14,
            colour=INK if used else GREY_INK,
            anchor="start",
        )
        if used:
            tick(s, box.cx, y + 22, size=7, colour=OK)


def build_columns() -> Sketch:
    s = Sketch(W, H, seed=11)
    s.heading(
        46,
        52,
        "A notebook export loads the columns a report reads",
        "`crisprseq_indels`: 1,114,773 rows, 14 columns; the tiles read 3 of them",
    )

    # -- tiles, above the table ------------------------------------------------
    tx = 60
    tiles = [
        ("table tile", "`columns: [sample, ...]`", BLUE, "sample"),
        ("filter", "`indel_type = deletion`", YELLOW, "indel_type"),
        ("card", "`sum of reads`", ORANGE, "reads"),
    ]
    ty = 120
    tcx = {}
    for i, (title, line, fill, col) in enumerate(tiles):
        box = Box(tx + i * 240, ty, 215, 76, fill, title, (line,))
        s.box(box)
        tcx[col] = box
    tx0, ty0 = 60, 290
    table_columns(s, tx0, ty0, read=set(READ), all_read=False)
    for col, box in tcx.items():
        i = COLUMNS.index(col)
        s.arrow(box.cx, box.bottom + 4, tx0 + i * COL_W + COL_W / 2 - 2, ty0 - 6, colour=OK)

    s.text(
        tx0,
        ty0 + COL_H + 30,
        "the data collection, column by column: 11 are never transferred",
        size=16,
        colour=DIM,
        anchor="start",
    )

    # -- the .qmd ---------------------------------------------------------------
    qx, qy = 800, 270
    terminal(s, qx, qy, 640, 200, "the generated .qmd")
    s.text(qx + 14, qy + 74, "`df_indels = client.data(`", size=15, anchor="start")
    s.text(qx + 14, qy + 98, "`    '646b0f3c1e4a2d7f8e5b8ca1',`", size=15, anchor="start")
    s.text(
        qx + 14,
        qy + 122,
        "`    columns=['sample', 'indel_type', 'reads'])`",
        size=15,
        anchor="start",
        colour=OK,
    )
    s.text(
        qx + 14,
        qy + 160,
        "every name goes through `qmd_safe`, the injection test still applies",
        size=13,
        colour=DIM,
        anchor="start",
    )
    s.arrow(tx0 + 14 * COL_W + 10, ty0 + 100, qx - 6, ty0 + 100, colour=OK)

    # size, drawn to scale
    s.text(qx, 540, "what crosses the API", size=17, weight="bold", anchor="start")
    s.rect(Box(qx, 558, 14 * 40, 30, PINK, ""))
    s.text(
        qx + 8, 579, "whole table: 14 columns, a 413 past the row limit", size=14, anchor="start"
    )
    s.rect(Box(qx, 602, 3 * 40, 30, GREEN, ""))
    s.text(qx + 3 * 40 + 12, 623, "3 columns: only what a tile reads", size=14, anchor="start")

    # -- the fallback ------------------------------------------------------------
    fy = 720
    s.shade(40, fy - 40, W - 80, 190, fill=ORANGE, opacity=0.35)
    s.text(
        60,
        fy - 8,
        "when the columns cannot be known: the whole table, as before",
        size=18,
        weight="bold",
        anchor="start",
    )
    code = Box(
        60, fy + 12, 330, 84, PINK, "a code-mode figure", ("free code: any column may be read",)
    )
    s.box(code)
    reasons = Box(
        60 + 400,
        fy + 12,
        330,
        84,
        WHITE_FILL,
        "also",
        ("unknown schema at export,", "a comma in a column name"),
    )
    s.box(reasons)
    for b in (code, reasons):
        s.arrow(b.right + 4, b.cy, b.right + 60, b.cy)
    table_columns_small(s, 960, fy + 12)
    s.text(1090, fy + 124, "all 14 columns: `client.data('<dc_id>')`", size=16, colour=DIM)
    return s


LIGHT = "#f1f3f5"
WHITE_FILL = "#ffffff"


def table_columns_small(s: Sketch, x: float, y: float) -> None:
    for i in range(14):
        s.rect(Box(x + i * 18, y, 15, 84, GREEN, ""))


@app.command()
def main(
    out: Path = typer.Option(
        Path("docs/images/notebook-export-columns"),
        "--out",
        help="Output prefix; <out>_<name>.svg and .png are written next to it.",
    ),
    png: bool = typer.Option(True, help="Also render the PNG through Playwright."),
) -> None:
    """Write the columns schema under --out."""
    write(build_columns(), out, "columns", png=png)


if __name__ == "__main__":
    app()
