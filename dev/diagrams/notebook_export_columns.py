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
    ORANGE,
    PINK,
    VIOLET,
    YELLOW,
    Box,
    Sketch,
    write,
)

app = typer.Typer(add_completion=False)

W, H = 1460, 640
OK = "#2b8a3e"


def build_columns() -> Sketch:
    s = Sketch(W, H, seed=11)
    s.heading(
        46,
        52,
        "A notebook export loads the columns a report reads",
        "per data collection; the whole table only when the columns cannot be known",
    )

    # -- what the generator knows -------------------------------------------
    s.text(60, 128, "what the report reads", size=19, weight="bold", anchor="start")
    tiles = Box(
        60,
        146,
        330,
        92,
        BLUE,
        "table, card, figure tiles",
        ("`columns[]`, `column_name`, bindings",),
    )
    filt = Box(
        60, 262, 330, 92, YELLOW, "filters, groups, panels", ("the exported state, funnel stages",)
    )
    code = Box(60, 430, 330, 92, PINK, "a code-mode figure", ("free code: any column may be read",))
    for b in (tiles, filt, code):
        s.box(b)

    # -- the column set ------------------------------------------------------
    s.text(520, 128, "per data collection", size=19, weight="bold", anchor="start")
    cols = Box(
        520,
        190,
        360,
        130,
        GREEN,
        "column set",
        ("every string that names a column", "of the schema, in table order"),
    )
    s.box(cols)
    s.text(700, 354, "e.g. 14 columns in the table, 3 read", size=14, colour=DIM)
    whole = Box(
        520,
        430,
        360,
        92,
        ORANGE,
        "cannot be known",
        ("code mode, unknown schema,", "a comma in a column name"),
    )
    s.box(whole)

    # -- what the .qmd says --------------------------------------------------
    s.text(1010, 128, "the generated .qmd", size=19, weight="bold", anchor="start")
    narrow = Box(
        1010,
        190,
        400,
        130,
        VIOLET,
        "narrow load",
        ("`client.data('<dc_id>',`", "`  columns=['gene', 'impact', 'year'])`"),
    )
    s.box(narrow)
    full = Box(1010, 430, 400, 92, WHITE_FILL, "whole table", ("`client.data('<dc_id>')`",))
    s.box(full)

    # -- arrows ---------------------------------------------------------------
    s.arrow(390, 192, 520, 232)
    s.arrow(390, 308, 520, 280)
    s.arrow(390, 476, 520, 476)
    s.arrow(880, 255, 1010, 255)
    s.arrow(880, 476, 1010, 476)
    s.text(
        1210,
        560,
        "every name is escaped on its way into the document",
        size=14,
        colour=DIM,
    )
    s.text(1210, 584, "(`qmd_safe`, `test_injection.py`)", size=14, colour=DIM)
    s.text(
        60,
        H - 24,
        "the data endpoint already takes `columns`; a table past the row limit still needs narrowing",
        size=13,
        colour=DIM,
        anchor="start",
    )
    return s


WHITE_FILL = "#ffffff"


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
