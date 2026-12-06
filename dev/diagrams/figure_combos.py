#!/usr/bin/env python3
"""Hand-drawn schema of figure combinations in the figure builder (#1522).

Several Y columns draw one series each, a secondary Y axis carries its own
series with its own chart type and per-X statistic, and sunburst / treemap take
ordered levels. The server styles each where the author set nothing. Built on
the shared sketch toolkit; the seeded jitter makes re-runs byte-identical.

Usage::

    python dev/diagrams/figure_combos.py            # writes docs/images/*.svg/.png
    python dev/diagrams/figure_combos.py --no-png   # svg only (no browser render)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from sketch import (  # noqa: E402
    DIM,
    GREY,
    INK,
    LIGHT_GREY,
    WHITE,
    YELLOW,
    Box,
    Sketch,
    tick,
    write,
)

OUT = Path(__file__).resolve().parent.parent.parent / "docs" / "images" / "figure-combos"

W, H = 1640, 920

# Two series hues and their deepened text inks (the 4.5:1 versions on white).
S1, S1_INK = "#4dabf7", "#1864ab"
S2, S2_INK = "#f08c00", "#a35200"
# Branch hues of the hierarchy, light tint for the second level.
BRANCH = (("#4dabf7", "#a5d8ff"), ("#f08c00", "#ffd8a8"), ("#40c057", "#b2f2bb"))


def form(s: Sketch, x: float, y: float, w: float, rows: tuple[tuple[str, str], ...]) -> Box:
    """The builder form: field names and the values the author picked."""
    box = Box(x, y, w, 30 + 30 * len(rows), LIGHT_GREY, "")
    s.rect(box, colour=GREY)
    for i, (key, value) in enumerate(rows):
        yy = y + 32 + i * 30
        s.text(x + 16, yy, key, size=13, anchor="start", colour=DIM)
        s.text(x + 130, yy, value, size=13.5, anchor="start")
    return box


def polyline(s: Sketch, pts: list[tuple[float, float]], colour: str) -> None:
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        s.line(x1, y1, x2, y2, colour=colour, width=2.6, amount=0.8, passes=1)
    for px, py in pts:
        s.dot(px, py, 3.5, fill=colour, colour=colour, width=1)


def legend(s: Sketch, x: float, y: float, items: tuple[tuple[str, str], ...]) -> None:
    for i, (label, colour) in enumerate(items):
        lx = x + i * 120
        s.line(lx, y, lx + 18, y, colour=colour, width=3, amount=0.3, passes=1)
        s.text(lx + 24, y + 4, label, size=12, anchor="start", colour=DIM)


def build_flow() -> Sketch:
    s = Sketch(W, H, seed=1522)
    s.heading(
        40,
        52,
        "Figure builder: several series, two axes, hierarchies",
        "What the author picks in the form, and the figure the server draws from it, "
        "styled by default wherever the author set nothing.",
    )

    cw, gap, top = 490, 45, 130
    xs = [40 + i * (cw + gap) for i in range(3)]

    # ===== A. several Y columns =============================================
    x = xs[0]
    s.text(x, top, "Several Y columns", size=19, anchor="start", weight="bold")
    s.text(x, top + 22, "Bar, Line, Scatter, Area", size=13, anchor="start", colour=DIM)
    f = form(
        s, x, top + 40, cw, (("Chart", "Line"), ("X", "year"), ("Y axis", "applications, funded"))
    )
    s.arrow(x + cw / 2, f.bottom + 6, x + cw / 2, f.bottom + 44)
    s.text(
        x + cw / 2 + 12, f.bottom + 30, "one series per column", size=13, anchor="start", colour=DIM
    )
    ch = Box(x, f.bottom + 50, cw, 300, WHITE, "")
    s.rect(ch)
    legend(s, x + 30, ch.y + 26, (("applications", S1), ("funded", S2)))
    ax, ay, aw, ah = x + 60, ch.y + 50, cw - 100, 176
    s.axes(ax, ay, aw, ah, x_ticks=tuple((ax + 30 + i * 100, str(2020 + i)) for i in range(4)))
    polyline(s, [(ax + 30 + i * 100, ay + v) for i, v in enumerate((100, 76, 58, 30))], S1)
    polyline(s, [(ax + 30 + i * 100, ay + v) for i, v in enumerate((160, 146, 134, 124))], S2)
    s.text(
        ch.cx,
        ch.bottom - 14,
        "palette in order · legend in one row above · `x unified` hover",
        size=12,
        colour=DIM,
    )

    # ===== B. secondary Y axis ==============================================
    x = xs[1]
    s.text(x, top, "Secondary Y axis", size=19, anchor="start", weight="bold")
    s.text(
        x,
        top + 22,
        "`y2`, `y2_type`, `y2_agg` on Bar, Line, Scatter",
        size=13,
        anchor="start",
        colour=DIM,
    )
    f = form(
        s,
        x,
        top + 40,
        cw,
        (
            ("Chart", "Bar · Y applications"),
            ("Secondary Y", "success_rate"),
            ("drawn as", "line · per X: mean"),
        ),
    )
    s.arrow(x + cw / 2, f.bottom + 6, x + cw / 2, f.bottom + 44)
    s.text(
        x + cw / 2 + 12,
        f.bottom + 30,
        "own type, own statistic, right axis",
        size=13,
        anchor="start",
        colour=DIM,
    )
    ch = Box(x, f.bottom + 50, cw, 300, WHITE, "")
    s.rect(ch)
    legend(s, x + 30, ch.y + 26, (("applications", S1), ("success rate", S2)))
    ax, ay, aw, ah = x + 70, ch.y + 50, cw - 140, 190
    s.line(ax, ay, ax, ay + ah, colour=S1_INK, amount=1.0, width=1.6)
    s.line(ax + aw, ay, ax + aw, ay + ah, colour=S2_INK, amount=1.0, width=1.6)
    s.line(ax, ay + ah, ax + aw, ay + ah, amount=1.0, width=1.4)
    for i, h in enumerate((130, 110, 150, 92)):
        bx = ax + 22 + i * 90
        s._parts.append(
            f'<rect x="{bx}" y="{ay + ah - h}" width="50" height="{h}" fill="{S1}" fill-opacity="0.6"/>'
        )
    polyline(s, [(ax + 47 + i * 90, ay + v) for i, v in enumerate((66, 56, 76, 46))], S2)
    for i, label in enumerate(("2k", "1k", "0")):
        s.text(ax - 8, ay + 4 + i * 95, label, size=11.5, anchor="end", colour=S1_INK)
    for i, label in enumerate(("40%", "20%", "0%")):
        s.text(ax + aw + 8, ay + 4 + i * 95, label, size=11.5, anchor="start", colour=S2_INK)
    s.text_rotated(ax - 40, ay + ah / 2, "Applications", rotate=-90, size=12, colour=S1_INK)
    s.text_rotated(ax + aw + 50, ay + ah / 2, "Success rate", rotate=90, size=12, colour=S2_INK)
    s.text(
        ch.cx,
        ch.bottom - 14,
        "each axis wears its series' colour · a rate starts at 0",
        size=12,
        colour=DIM,
    )

    # ===== C. hierarchies ===================================================
    x = xs[2]
    s.text(x, top, "Sunburst and treemap", size=19, anchor="start", weight="bold")
    s.text(x, top + 22, "listed under Advanced", size=13, anchor="start", colour=DIM)
    f = form(
        s,
        x,
        top + 40,
        cw,
        (("Chart", "Treemap"), ("Levels", "1. continent  2. country"), ("Size by", "funding")),
    )
    s.arrow(x + cw / 2, f.bottom + 6, x + cw / 2, f.bottom + 44)
    s.text(
        x + cw / 2 + 12,
        f.bottom + 30,
        "ordered levels, outermost first",
        size=13,
        anchor="start",
        colour=DIM,
    )
    ch = Box(x, f.bottom + 50, cw, 300, WHITE, "")
    s.rect(ch)
    tx, ty, tw, th = x + 14, ch.y + 14, cw - 28, 244
    branches = (
        ("Europe", 0.55, (("FRA", 0.4), ("DEU", 0.35), ("ITA", 0.25))),
        ("Asia", 0.3, (("JPN", 0.6), ("IND", 0.4))),
        ("Africa", 0.15, (("EGY", 1.0),)),
    )
    bx = tx
    for (name, share, kids), (dark, light) in zip(branches, BRANCH):
        bw = tw * share
        s.shade(bx, ty, bw - 3, 26, fill=dark, opacity=1.0)
        s.text(bx + 8, ty + 18, name, size=13, anchor="start", weight="bold")
        ky = ty + 28
        for kname, kshare in kids:
            kh = (th - 28) * kshare
            s.shade(bx, ky, bw - 3, kh - 3, fill=light, opacity=1.0)
            s.text(bx + 8, ky + 18, kname, size=12.5, anchor="start")
            ky += kh
        bx += bw
    s.text(
        ch.cx,
        ch.bottom - 14,
        "one palette colour per branch, tinted per depth",
        size=12,
        colour=DIM,
    )

    # ===== the server's default styling =====================================
    sv = Box(40, 690, 1560, 200, YELLOW, "")
    s.rect(sv)
    s.text(
        sv.x + 26,
        sv.y + 34,
        "`figure_builder.py` styles the figure, only where the author set nothing",
        size=16,
        anchor="start",
        weight="bold",
    )
    s.text(
        sv.x + 26,
        sv.y + 56,
        "`style_series_figure`, `style_hierarchy_figure`; the aggregated path too",
        size=13,
        anchor="start",
        colour=DIM,
    )
    points = (
        (
            "Series palette",
            ("the repo palette in order, light and dark,", "2.5px lines, markers on short series"),
        ),
        (
            "Axes coloured by their series",
            (
                "an axis with one series wears its colour,",
                "text deepened to 4.5:1 contrast on the page",
            ),
        ),
        (
            "Tight margins",
            (
                "no axes (sunburst, treemap): tight margins,",
                "a treemap with no path bar: no top margin",
            ),
        ),
    )
    for i, (head, body) in enumerate(points):
        px = sv.x + 26 + i * 512
        tick(s, px + 8, sv.y + 92, size=7)
        s.text(px + 26, sv.y + 98, head, size=14.5, anchor="start", weight="bold")
        for j, part in enumerate(body):
            s.text(px + 26, sv.y + 124 + j * 22, part, size=12.5, anchor="start", colour=DIM)
    s.text(
        sv.x + 26,
        sv.bottom - 14,
        "A title or colour the author set is kept.",
        size=13,
        anchor="start",
        colour=INK,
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
