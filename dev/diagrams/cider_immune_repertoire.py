#!/usr/bin/env python3
"""Render how CIDER's outputs become the oncoanalyser Immune repertoire tab, as a
hand-drawn SVG (+ PNG).

* ``flow`` — the reads CIDER looks at (germline IG/TCR loci in every cell, a
  rearranged VDJ in a lymphocyte only), its two files per sample, the three data
  collections the recipes build, and the sections of the tab that read them.

Usage:
    python dev/diagrams/cider_immune_repertoire.py --out /tmp/cider
    # writes <out>_flow.svg/.png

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
    GREY,
    ORANGE,
    PINK,
    VIOLET,
    WHITE,
    YELLOW,
    Box,
    Sketch,
    chip,
    page,
    tick,
    write,
)

app = typer.Typer(add_completion=False)

W, H = 1760, 820
OK = "#2b8a3e"
SEG_W, SEG_H = 26, 26


def segments(s: Sketch, x: float, y: float, parts: list[tuple[str, str]]) -> float:
    """A locus drawn as its gene segments, left to right; returns the right edge."""
    for label, fill in parts:
        if not label:
            s.line(x, y + SEG_H / 2, x + 16, y + SEG_H / 2, colour=GREY, amount=0.4, passes=1)
            x += 16
            continue
        box = Box(x, y, SEG_W, SEG_H, fill, "")
        s.rect(box)
        s.text(box.cx, y + 18, label, size=13)
        x += SEG_W + 3
    return x


def build_flow() -> Sketch:
    s = Sketch(W, H)
    s.heading(
        46,
        52,
        "CIDER reads the immune receptors in the tumor reads",
        "nf-core/oncoanalyser runs it on the tumor DNA and the tumor RNA; three collections feed the Immune repertoire tab",
    )
    top = 150

    # 1. what is in the reads
    s.text(60, top, "in the tumor reads", size=17, colour=DIM, anchor="start")
    s.text(60, top + 48, "every cell: the germline locus", size=15, anchor="start")
    germ = [("V", GREY_FILL), ("V", GREY_FILL), ("V", GREY_FILL), ("", ""), ("D", GREY_FILL), ("", ""),
            ("J", GREY_FILL), ("J", GREY_FILL), ("", ""), ("C", GREY_FILL)]
    segments(s, 60, top + 62, germ)
    s.text(60, top + 128, "a T or B cell only: a rearranged one", size=15, anchor="start")
    end = segments(s, 60, top + 142, [("V", BLUE), ("D", YELLOW), ("J", ORANGE), ("", ""), ("C", GREY_FILL)])
    # the CDR3 is the V-D-J junction
    s.line(60 + SEG_W * 0.5, top + 178, 60 + SEG_W * 2.5 + 6, top + 178, amount=0.6, passes=1)
    s.text(60 + SEG_W * 1.5 + 3, top + 198, "`CDR3`", size=13)
    s.text(end + 10, top + 160, "unique to its clone", size=13, colour=DIM, anchor="start")
    s.text(60, top + 248, "TR loci = T cells", size=14, colour=DIM, anchor="start")
    s.text(60, top + 270, "IG loci = B cells", size=14, colour=DIM, anchor="start")
    s.text(60, top + 292, "CIDER counts TRA and TRD together", size=14, colour=DIM, anchor="start")

    # 2. CIDER and its files
    s.arrow(360, top + 130, 420, top + 130)
    cider = chip(s, 430, top + 70, 170, "CIDER (hmftools)", fill=ORANGE)
    s.text(cider.cx, cider.bottom + 22, "per sample", size=13, colour=DIM)
    page(s, 440, top + 170, 150, 64, WHITE)
    s.text(515, top + 198, "`.locus_stats.tsv`", size=12.5)
    s.text(515, top + 220, "reads per locus", size=12.5, colour=DIM)
    page(s, 440, top + 250, 150, 64, WHITE)
    s.text(515, top + 278, "`.vdj.tsv.gz`", size=12.5)
    s.text(515, top + 300, "every candidate CDR3", size=12.5, colour=DIM)

    # 3. the collections
    col_x, col_w = 680, 400
    dcs = [
        ("`cider_locus_stats`", "reads per sample and locus", "(germline and rearranged)"),
        ("`cider_cdr3`", "the CDR3s that PASS: reads, share,", "V/D/J, length, hypermutation"),
        ("`cider_repertoire`", "per sample and cell type: rearranged", "reads, clonality, top clone, SHM"),
    ]
    for i, (name, l1, l2) in enumerate(dcs):
        y = top + 20 + i * 120
        box = Box(col_x, y, col_w, 92, VIOLET, "")
        s.rect(box)
        s.text(box.cx, y + 30, name, size=15)
        s.text(box.cx, y + 56, l1, size=14, colour=DIM)
        s.text(box.cx, y + 77, l2, size=14, colour=DIM)
    s.text(col_x + col_w / 2, top, "data collections (recipes)", size=17, colour=DIM)
    s.arrow(600, top + 202, col_x - 10, top + 66)
    s.arrow(600, top + 282, col_x - 10, top + 186)
    s.arrow(600, top + 290, col_x - 10, top + 296, dashed=True)
    s.arrow(600, top + 210, col_x - 10, top + 290, dashed=True)

    # 4. the tab
    tab_x, tab_w = 1170, 540
    s.text(tab_x + tab_w / 2, top, "Immune repertoire tab", size=17, colour=DIM)
    frame = Box(tab_x, top + 20, tab_w, 360, WHITE, "")
    s.rect(frame)
    rows = [
        ("at a glance", "TCR reads, clonotypes, clonality, hypermutated IGH", PINK),
        ("infiltration", "rearranged reads against clonality, reads by locus", PINK),
        ("clonal structure", "largest clones, rank abundance, CDR3 lengths", PINK),
        ("V gene usage", "V gene families per sample", PINK),
        ("tables", "per sample, CDR3 sequences, loci", GREY_FILL),
    ]
    for i, (name, what, fill) in enumerate(rows):
        y = top + 38 + i * 68
        band = Box(tab_x + 18, y, tab_w - 36, 54, fill, "")
        s.rect(band)
        s.text(band.x + 14, y + 24, name, size=15, weight="bold", anchor="start")
        s.text(band.x + 14, y + 44, what, size=13.5, colour=DIM, anchor="start")
    for y in (top + 66, top + 186, top + 296):
        s.arrow(col_x + col_w + 10, y, tab_x - 10, y)

    # the one thing to keep in mind
    s.shade(40, top + 420, W - 80, 104, fill=GREEN, opacity=0.35)
    tick(s, 70, top + 456, size=9)
    s.text(
        94,
        top + 462,
        "The infiltrate is read from the rearranged reads, the ones on a CDR3 that passes.",
        size=16,
        anchor="start",
        colour=OK,
    )
    s.text(
        94,
        top + 492,
        "In DNA most reads on the loci are germline: they measure depth. "
        "RNA counts expression too, so compare DNA with DNA and RNA with RNA.",
        size=15,
        anchor="start",
    )
    s.text(
        60,
        top + 580,
        "Clonality = 1 - Shannon entropy / ln(sequences): 0 when every sequence holds the same reads, "
        "1 when one clone holds them all.",
        size=14,
        colour=DIM,
        anchor="start",
    )
    s.text(
        60,
        top + 606,
        "A run without CIDER (`--processes_exclude cider`, or a panel run) has none of the three "
        "collections, and the tab is dropped.",
        size=14,
        colour=DIM,
        anchor="start",
    )
    return s


GREY_FILL = "#f1f3f5"


@app.command()
def main(
    out: Path = typer.Option(
        Path("docs/images/cider-immune-repertoire"),
        "--out",
        help="Output prefix; <out>_<name>.svg and .png are written next to it.",
    ),
    png: bool = typer.Option(True, help="Also render the PNG through Playwright."),
) -> None:
    """Write the flow schema under --out."""
    write(build_flow(), out, "flow", png=png)


if __name__ == "__main__":
    app()
