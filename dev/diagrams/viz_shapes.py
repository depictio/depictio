#!/usr/bin/env python3
"""Hand-drawn schema of the guided shapes for Sankey and ComplexHeatmap (#1524).

A heatmap can now start from a long list (row, column, value), which the worker
pivots into its matrix; a Sankey can weight its flows by a column; and the kind
picker says what shape each kind expects. Built on the shared sketch toolkit;
the seeded jitter makes re-runs byte-identical.

Usage::

    python dev/diagrams/viz_shapes.py            # writes docs/images/*.svg/.png
    python dev/diagrams/viz_shapes.py --no-png   # svg only (no browser render)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from sketch import (  # noqa: E402
    BLUE,
    DIM,
    GOLD,
    GREEN,
    GREY,
    INK,
    LIGHT_GREY,
    ORANGE,
    ORANGE_INK,
    TICK_GREEN,
    VIOLET,
    WHITE,
    YELLOW,
    Box,
    Sketch,
    browser,
    button,
    chip,
    write,
)

OUT = Path(__file__).resolve().parent.parent.parent / "docs" / "images" / "viz-shapes"

W, H = 1640, 1120

# A sequential ramp for the heatmap cells, light (low) to dark (high).
RAMP = {0.2: "#d0ebff", 0.35: "#74c0fc", 0.5: "#228be6"}


def badge(s: Sketch, cx: float, cy: float, label: str) -> None:
    """A step marker: the reading order of the picture."""
    s.dot(cx, cy, 14, fill=GOLD, width=1.8)
    s.text(cx, cy + 5.5, label, size=15, weight="bold")


def long_table(
    s: Sketch, x: float, y: float, header: tuple[str, ...], rows: tuple[tuple[str, ...], ...]
) -> Box:
    w = 360
    box = Box(x, y, w, 52 + 28 * len(rows), WHITE, "")
    s.rect(box)
    s.shade(x + 8, y + 10, w - 16, 28, fill=LIGHT_GREY, opacity=1.0)
    cols = (x + 22, x + 132, x + 240)
    for cx, name in zip(cols, header):
        s.text(cx, y + 29, f"`{name}`", size=13.5, anchor="start")
    for i, row in enumerate(rows):
        for cx, value in zip(cols, row):
            s.text(cx, y + 66 + i * 28, value, size=14, anchor="start")
    return box


def build_flow() -> Sketch:
    s = Sketch(W, H, seed=1524)
    s.heading(
        40,
        52,
        "Sankey and ComplexHeatmap: data in the shape people have",
        "A heatmap from a long list, pivoted by the worker; a Sankey weighted by a column; "
        "and a kind picker that shows the shape it expects.",
    )

    # ===== heatmap lane ======================================================
    s.text(
        40, 132, "ComplexHeatmap · Table shape: Long list", size=19, anchor="start", weight="bold"
    )
    rows = (
        ("ERC", "FRA", "0.30"),
        ("ERC", "FRA", "0.40"),
        ("ERC", "DEU", "0.20"),
        ("MSCA", "DEU", "0.50"),
    )
    tb = long_table(s, 40, 156, ("funder", "country", "success_rate"), rows)
    badge(s, tb.x, tb.y, "1")
    s.text(
        tb.x,
        tb.bottom + 24,
        "row, column, value: one line per pair",
        size=13,
        anchor="start",
        colour=DIM,
    )

    s.arrow(tb.right + 4, tb.cy, 472, tb.cy)

    wk = Box(474, 156, 470, 220, YELLOW, "")
    s.rect(wk)
    chip(s, wk.right - 150, wk.y + 12, 136, "Celery worker", fill=ORANGE)
    badge(s, wk.x, wk.y, "2")
    s.text(
        wk.x + 22, wk.y + 34, "`compute_complex_heatmap`", size=15, anchor="start", weight="bold"
    )
    s.text(
        wk.x + 22,
        wk.y + 56,
        "pivots server-side, before clustering",
        size=13,
        anchor="start",
        colour=DIM,
    )
    keys = (
        ("`long_row_column`", "funder"),
        ("`long_col_column`", "country"),
        ("`long_value_column`", "success_rate"),
        ("`long_aggregation`", "mean · sum · count · first"),
    )
    for i, (k, v) in enumerate(keys):
        yy = wk.y + 92 + i * 26
        s.text(wk.x + 22, yy, k, size=13.5, anchor="start")
        s.text(wk.right - 22, yy, v, size=13, anchor="end", colour=DIM)
    s.text(
        wk.x + 22,
        wk.bottom - 16,
        "two lines on ERC · FRA: mean = 0.35",
        size=13,
        anchor="start",
        colour=DIM,
    )

    s.arrow(wk.right + 4, tb.cy, 1010, tb.cy)

    # the matrix
    mx, my = 1012, 156
    hm = Box(mx, my, 300, 220, WHITE, "")
    s.rect(hm)
    badge(s, hm.x, hm.y, "3")
    cw, ch = 90, 62
    gx, gy = mx + 96, my + 52
    s.text(gx + cw / 2, gy - 12, "FRA", size=13, colour=DIM)
    s.text(gx + cw * 1.5, gy - 12, "DEU", size=13, colour=DIM)
    cells = (("ERC", (0.35, 0.2)), ("MSCA", (None, 0.5)))
    for r, (name, vals) in enumerate(cells):
        s.text(gx - 12, gy + r * ch + 36, name, size=13, anchor="end", colour=DIM)
        for c, v in enumerate(vals):
            fill = LIGHT_GREY if v is None else RAMP[v]
            s.shade(gx + c * cw, gy + r * ch, cw - 4, ch - 4, fill=fill, opacity=1.0, colour=GREY)
            label = "no data" if v is None else f"{v:.2f}"
            ink = WHITE if v == 0.5 else (DIM if v is None else INK)
            s.text(gx + c * cw + (cw - 4) / 2, gy + r * ch + 34, label, size=13, colour=ink)
    s.text(hm.cx, hm.bottom - 18, "rows and columns clustered as before", size=12.5, colour=DIM)

    # missing pair note
    mp = Box(1330, 156, 270, 220, LIGHT_GREY, "")
    s.rect(mp, colour=GREY, dashed=True)
    s.text(
        mp.x + 18, mp.y + 32, "A missing pair is no data", size=15, anchor="start", weight="bold"
    )
    note = (
        "MSCA · FRA has no line:",
        "the cell is a hole, painted",
        'grey and hovered "no data",',
        "not a 0 that would cluster.",
        "",
        "`count` is the exception:",
        "no line is a count of 0.",
    )
    for i, line in enumerate(note):
        s.text(mp.x + 18, mp.y + 62 + i * 21, line, size=13, anchor="start", colour=DIM)

    # ===== sankey lane =======================================================
    sy = 452
    s.text(40, sy, "Sankey · optional Flow weight column", size=19, anchor="start", weight="bold")
    rows2 = (
        ("Europe", "Starting", "5 100"),
        ("Europe", "Advanced", "3 200"),
        ("Asia", "Starting", "900"),
    )
    tb2 = long_table(s, 40, sy + 24, ("continent", "grant", "funding_meur"), rows2)
    badge(s, tb2.x, tb2.y, "1")

    s.arrow(tb2.right + 4, tb2.cy, 472, tb2.cy)
    lane_h = 172
    sk = Box(474, sy + 24, 470, lane_h, VIOLET, "")
    s.rect(sk)
    badge(s, sk.x, sk.y, "2")
    s.text(
        sk.x + 22,
        sk.y + 34,
        "weight = `value_col` (funding_meur)",
        size=15,
        anchor="start",
        weight="bold",
    )
    s.text(
        sk.x + 22,
        sk.y + 62,
        "each flow sums the weight column;",
        size=13,
        anchor="start",
        colour=DIM,
    )
    s.text(
        sk.x + 22,
        sk.y + 84,
        "left empty, every row counts as 1",
        size=13,
        anchor="start",
        colour=DIM,
    )
    s.text(
        sk.x + 22,
        sk.y + 110,
        "steps run left to right, nodes sorted",
        size=13,
        anchor="start",
        colour=DIM,
    )

    s.arrow(sk.right + 4, tb2.cy, 1010, tb2.cy)
    # a drawn Sankey: two sources, two targets, bands as thick lines
    fx, fy = 1012, sy + 24
    fr = Box(fx, fy, 300, lane_h, WHITE, "")
    s.rect(fr)
    badge(s, fr.x, fr.y, "3")
    # node heights follow the weights: Europe 8 300, Asia 900; Starting 6 000, Advanced 3 200
    nodes_l = ((fx + 80, fy + 30, 92, "Europe"), (fx + 80, fy + 134, 12, "Asia"))
    nodes_r = ((fx + 196, fy + 26, 66, "Starting"), (fx + 196, fy + 110, 36, "Advanced"))
    flows = (
        (fy + 58, fy + 54, 56, "#a5d8ff"),
        (fy + 104, fy + 128, 36, "#d0bfff"),
        (fy + 140, fy + 86, 10, "#a5d8ff"),
    )
    for y1, y2, wdt, colour in flows:
        s._parts.append(
            f'<path d="M{fx + 92},{y1} C{fx + 144},{y1} {fx + 144},{y2} {fx + 196},{y2}" '
            f'fill="none" stroke="{colour}" stroke-width="{wdt}" stroke-opacity="0.8"/>'
        )
    for x, y, h, label in nodes_l:
        s.rect(Box(x, y, 12, h, GREY, ""))
        s.text(x - 8, y + h / 2 + 4, label, size=12, anchor="end")
    for x, y, h, label in nodes_r:
        s.rect(Box(x, y, 12, h, GREY, ""))
        s.text(x + 20, y + h / 2 + 4, label, size=12, anchor="start")

    lab = Box(1330, sy + 24, 270, lane_h, LIGHT_GREY, "")
    s.rect(lab, colour=GREY, dashed=True)
    s.text(lab.x + 18, lab.y + 32, "Money reads as money", size=15, anchor="start", weight="bold")
    s.text(
        lab.x + 18, lab.y + 62, '"Funding (M EUR)" gives M€:', size=13, anchor="start", colour=DIM
    )
    s.text(lab.x + 18, lab.y + 84, "8 300 M€ is shown 8.3 B€,", size=13, anchor="start", colour=DIM)
    s.text(lab.x + 18, lab.y + 106, "not 8.3 k M€", size=13, anchor="start", colour=DIM)
    s.text(
        lab.x + 18,
        lab.y + 134,
        "hover: Europe → Starting: 5.1 B€",
        size=12.5,
        anchor="start",
        colour=DIM,
    )

    # ===== the kind picker ===================================================
    py = 720
    s.text(40, py, "Kind picker · what each kind expects", size=19, anchor="start", weight="bold")
    api = Box(40, py + 24, 420, 190, YELLOW, "")
    s.rect(api)
    s.text(
        api.x + 22, api.y + 34, "`GET /advanced_viz/kinds`", size=15, anchor="start", weight="bold"
    )
    s.text(
        api.x + 22,
        api.y + 62,
        "now carries `expected_shape` for",
        size=13.5,
        anchor="start",
        colour=DIM,
    )
    s.text(
        api.x + 22,
        api.y + 84,
        "`sankey` and `complex_heatmap`:",
        size=13.5,
        anchor="start",
        colour=DIM,
    )
    s.text(
        api.x + 22,
        api.y + 112,
        "a sentence, example tables, a CSV",
        size=13.5,
        anchor="start",
        colour=DIM,
    )
    s.text(
        api.x + 22,
        api.y + 150,
        "(also in tool-studio's `kinds.json`)",
        size=12.5,
        anchor="start",
        colour=DIM,
    )

    s.arrow(api.right + 4, api.cy, 526, api.cy)

    bx, by, bw, bh = 528, py + 24, 1072, 300
    browser(s, bx, by, bw, bh)
    tiles = (
        ("Sankey", True, ""),
        ("ComplexHeatmap", True, ""),
        ("Volcano", False, "missing: significance"),
        ("Embedding", False, "needs a wide numeric matrix"),
    )
    tw = 240
    for i, (name, ok, why) in enumerate(tiles):
        t = Box(bx + 20 + i * (tw + 10), by + 46, tw, 90, GREEN if ok else WHITE, "")
        s.rect(t, colour=TICK_GREEN if i == 1 else (INK if ok else GREY))
        s.text(t.cx, t.y + 34, name, size=15, weight="bold", colour=INK if ok else DIM)
        if why:
            s.text(t.cx, t.y + 62, why, size=12.5, colour=ORANGE_INK)
        else:
            s.text(t.cx, t.y + 62, "recommended", size=12.5, colour=TICK_GREEN)
    s.text(
        bx + 20 + 3 * (tw + 10) + tw,
        by + 160,
        "why-not text, on the tile, in orange",
        size=12.5,
        anchor="end",
        colour=ORANGE_INK,
    )

    es = Box(bx + 20, by + 176, 760, 108, BLUE, "")
    s.rect(es)
    s.text(
        es.x + 18,
        es.y + 28,
        "Expected shape · ComplexHeatmap",
        size=15,
        anchor="start",
        weight="bold",
    )
    s.text(
        es.x + 18,
        es.y + 54,
        "Matrix: one row per item, one numeric column per sample",
        size=13,
        anchor="start",
        colour=DIM,
    )
    s.text(
        es.x + 18,
        es.y + 78,
        "Long list: row, column, value; one line per pair",
        size=13,
        anchor="start",
        colour=DIM,
    )
    s.text(
        es.x + 18,
        es.y + 98,
        "each example with a preview of its first rows",
        size=12,
        anchor="start",
        colour=DIM,
    )
    button(s, es.right + 30, es.y + 38, 230, "Example CSV", enabled=True)

    s.text(
        40,
        H - 46,
        "Also in the viewer: no-data cells repainted for the theme on show, a bottom margin sized to "
        "the column labels, and per-axis clustering settings on the heatmap tile.",
        size=14,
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
