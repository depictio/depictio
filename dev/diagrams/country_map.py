#!/usr/bin/env python3
"""Hand-drawn schema of the country-level world map (#1523).

``map_type: choropleth_country`` needs no GeoJSON: a table column of countries
(ISO 3, ISO 2 or names) is matched to ISO 3, its rows are combined per country,
and the countries are drawn on Plotly's built-in world outline, framed by
``geo_scope`` and projected by ``geo_projection``. Built on the shared sketch
toolkit; the seeded jitter makes re-runs byte-identical.

Usage::

    python dev/diagrams/country_map.py            # writes docs/images/*.svg/.png
    python dev/diagrams/country_map.py --no-png   # svg only (no browser render)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from sketch import (  # noqa: E402
    DIM,
    GOLD,
    GREY,
    INK,
    LIGHT_GREY,
    ORANGE,
    ORANGE_INK,
    PINK,
    RED,
    VIOLET,
    WHITE,
    YELLOW,
    Box,
    Sketch,
    tick,
    warning,
    write,
)

OUT = Path(__file__).resolve().parent.parent.parent / "docs" / "images" / "country-map"

W, H = 1640, 960

# A sequential ramp, light to dark: the palette's own, as the map draws it.
RAMP = ("#d0ebff", "#a5d8ff", "#74c0fc", "#4dabf7", "#228be6")

# What the table holds, how its locations read, and the ISO 3 each matches.
ROWS = (
    ("France", "0.31", "FRA"),
    ("DEU", "0.28", "DEU"),
    ("IT", "0.25", "ITA"),
    ("France", "0.35", "FRA"),
    ("Egypt", "0.22", "EGY"),
    ("Atlantis", "0.40", None),
)


def badge(s: Sketch, cx: float, cy: float, n: int) -> None:
    """A numbered step marker: the reading order of the picture."""
    s.dot(cx, cy, 14, fill=GOLD, width=1.8)
    s.text(cx, cy + 5.5, str(n), size=16, weight="bold")


def country(
    s: Sketch, pts: list[tuple[float, float]], fill: str, label: str = "", *, ink: str = INK
) -> None:
    s.poly(pts, fill=fill, colour=WHITE, amount=0.8)
    if label:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        s.text(sum(xs) / len(xs), sum(ys) / len(ys) + 5, label, size=13, colour=ink)


def build_flow() -> Sketch:
    s = Sketch(W, H, seed=1523)
    s.heading(
        40,
        52,
        "A world map from a column of countries",
        "`map_type: choropleth_country` needs no GeoJSON: the countries are matched, combined, "
        "and drawn on the built-in world outline.",
    )

    # ---- 1. the table --------------------------------------------------
    tb = Box(40, 140, 360, 300, WHITE, "")
    s.rect(tb)
    badge(s, tb.x, tb.y, 1)
    s.text(
        tb.x + 24, tb.y + 32, "a table column of countries", size=15, anchor="start", weight="bold"
    )
    s.shade(tb.x + 10, tb.y + 48, tb.w - 20, 28, fill=LIGHT_GREY, opacity=1.0)
    s.text(tb.x + 26, tb.y + 67, "`country`", size=14, anchor="start")
    s.text(tb.x + 160, tb.y + 67, "`success_rate`", size=14, anchor="start")
    for i, (loc, val, _iso) in enumerate(ROWS):
        yy = tb.y + 102 + i * 28
        s.text(
            tb.x + 26, yy, loc, size=14, anchor="start", colour=RED if loc == "Atlantis" else INK
        )
        s.text(tb.x + 160, yy, val, size=14, anchor="start")
    s.text(
        tb.x + 24,
        tb.bottom - 16,
        "ISO 3, ISO 2 or English names",
        size=13,
        anchor="start",
        colour=DIM,
    )

    s.arrow(tb.right + 4, 290, 470, 290)

    # ---- 2. match to ISO 3 ---------------------------------------------
    mt = Box(472, 140, 300, 300, YELLOW, "")
    s.rect(mt)
    badge(s, mt.x, mt.y, 2)
    s.text(mt.cx, mt.y + 32, "match to ISO 3", size=17, weight="bold")
    s.text(
        mt.cx,
        mt.y + 54,
        "`location_mode`: `iso3` / `iso2` / `country_names`",
        size=11.5,
        colour=DIM,
    )
    for i, (loc, _val, iso) in enumerate(ROWS[:3] + ROWS[4:]):
        yy = mt.y + 92 + i * 34
        s.text(mt.x + 24, yy, loc, size=14, anchor="start")
        s.arrow(mt.x + 112, yy - 5, mt.x + 160, yy - 5)
        if iso:
            s.text(mt.x + 172, yy, f"`{iso}`", size=14, anchor="start")
            tick(s, mt.right - 30, yy - 6, size=6)
        else:
            s.text(mt.x + 172, yy, "no country", size=14, anchor="start", colour=RED)
            s.cross(mt.right - 30, yy - 6, size=6)
    s.text(mt.cx, mt.bottom - 16, "unmatched values go to the badge", size=12.5, colour=DIM)

    s.arrow(mt.right + 4, 290, 840, 290)

    # ---- 3. combine per country + frame --------------------------------
    ag = Box(842, 140, 360, 300, VIOLET, "")
    s.rect(ag)
    badge(s, ag.x, ag.y, 3)
    s.text(ag.cx, ag.y + 32, "combine, then frame", size=17, weight="bold")
    s.text(ag.x + 22, ag.y + 66, "`choropleth_aggregation`", size=14, anchor="start")
    s.text(
        ag.x + 34,
        ag.y + 90,
        "numbers: `mean`, `sum`, `count`, `min`, `max`",
        size=12.5,
        anchor="start",
        colour=DIM,
    )
    s.text(
        ag.x + 34,
        ag.y + 110,
        "`FRA`: mean(0.31, 0.35) = 0.33",
        size=12.5,
        anchor="start",
        colour=DIM,
    )
    s.text(
        ag.x + 34,
        ag.y + 132,
        "text: `mode`, the most frequent value,",
        size=12.5,
        anchor="start",
        colour=DIM,
    )
    s.text(
        ag.x + 34,
        ag.y + 150,
        "coloured by category (ties: first A-Z)",
        size=12.5,
        anchor="start",
        colour=DIM,
    )
    s.line(
        ag.x + 20,
        ag.y + 168,
        ag.right - 20,
        ag.y + 168,
        colour=GREY,
        amount=0.4,
        passes=1,
        width=1.2,
    )
    s.text(ag.x + 22, ag.y + 196, "`geo_scope: europe`", size=14, anchor="start")
    s.text(
        ag.x + 34,
        ag.y + 218,
        "only the region's countries are",
        size=12.5,
        anchor="start",
        colour=DIM,
    )
    s.text(ag.x + 34, ag.y + 236, "coloured and counted", size=12.5, anchor="start", colour=DIM)
    s.text(ag.x + 22, ag.y + 266, "`geo_projection: auto`", size=14, anchor="start")
    s.text(
        ag.x + 34,
        ag.y + 286,
        "or robinson, natural earth, equal earth, mercator",
        size=11.5,
        anchor="start",
        colour=DIM,
    )

    s.arrow(ag.right + 4, 290, 1268, 290)

    # ---- 4. the map ----------------------------------------------------
    mp = Box(1270, 140, 330, 440, WHITE, "")
    s.rect(mp)
    badge(s, mp.x, mp.y, 4)
    # the badge above the map
    nb = Box(mp.x + 20, mp.y + 18, 290, 30, ORANGE, "")
    s.rect(nb, colour=ORANGE_INK)
    warning(s, nb.x + 18, nb.cy, size=8)
    s.text(nb.x + 36, nb.cy + 5, "1 not shown: Atlantis", size=13, anchor="start")
    # a stylised Europe: the region's countries coloured, the rest grey
    fx, fy = mp.x + 20, mp.y + 62
    s.frame(fx, fy, 290, 250, fill=WHITE, colour=GREY)
    country(
        s,
        [(fx + 40, fy + 90), (fx + 110, fy + 70), (fx + 130, fy + 150), (fx + 60, fy + 170)],
        RAMP[3],
        "FRA",
        ink=WHITE,
    )
    country(
        s,
        [(fx + 112, fy + 30), (fx + 180, fy + 24), (fx + 190, fy + 100), (fx + 128, fy + 112)],
        RAMP[2],
        "DEU",
    )
    country(
        s,
        [(fx + 136, fy + 128), (fx + 184, fy + 116), (fx + 214, fy + 196), (fx + 180, fy + 210)],
        RAMP[1],
        "ITA",
    )
    country(
        s,
        [(fx + 194, fy + 24), (fx + 270, fy + 20), (fx + 276, fy + 110), (fx + 200, fy + 102)],
        LIGHT_GREY,
    )
    country(
        s,
        [(fx + 10, fy + 150), (fx + 56, fy + 176), (fx + 50, fy + 218), (fx + 12, fy + 214)],
        LIGHT_GREY,
    )
    country(
        s,
        [(fx + 190, fy + 222), (fx + 280, fy + 214), (fx + 282, fy + 246), (fx + 196, fy + 246)],
        LIGHT_GREY,
        "EGY",
        ink=DIM,
    )
    # the colour bar under the map
    by = fy + 272
    for i, c in enumerate(RAMP):
        s.shade(fx + 10 + i * 36, by, 36, 14, fill=c, opacity=1.0)
    s.frame(fx + 10, by, 180, 14, fill="none", colour=INK)
    s.text(fx + 10, by + 32, "0.25", size=11.5, colour=DIM)
    s.text(fx + 190, by + 32, "0.33", size=11.5, colour=DIM)
    s.text(fx + 100, by - 8, "Success rate", size=12, colour=DIM)
    s.shade(fx + 212, by, 14, 14, fill=LIGHT_GREY, opacity=1.0, colour=GREY)
    s.text(fx + 232, by + 12, "No data", size=11.5, anchor="start", colour=DIM)
    s.text(mp.cx, mp.bottom - 20, "EGY is in the window, not in Europe: grey", size=12, colour=DIM)

    # ---- the badge, explained ------------------------------------------
    bd = Box(40, 500, 560, 196, PINK, "")
    s.rect(bd, colour=RED, dashed=True)
    s.text(
        bd.x + 24,
        bd.y + 32,
        "The badge says what the map does not draw",
        size=16,
        anchor="start",
        weight="bold",
    )
    s.cross(bd.x + 36, bd.y + 66, size=7)
    s.text(bd.x + 58, bd.y + 71, "values that match no country", size=14, anchor="start")
    s.text(bd.x + 58, bd.y + 91, "Atlantis, Narnia, typos", size=12.5, anchor="start", colour=DIM)
    s.cross(bd.x + 36, bd.y + 120, size=7)
    s.text(bd.x + 58, bd.y + 125, "countries matched but with no shape", size=14, anchor="start")
    s.text(
        bd.x + 58,
        bd.y + 145,
        "on the 1:50m outline: Gibraltar, Tuvalu, Reunion",
        size=12.5,
        anchor="start",
        colour=DIM,
    )
    s.text(bd.x + 24, bd.bottom - 14, "a popover lists both", size=12.5, anchor="start", colour=DIM)

    # ---- the yaml ------------------------------------------------------
    ym = Box(640, 500, 562, 284, LIGHT_GREY, "")
    s.rect(ym, colour=GREY)
    s.text(ym.x + 22, ym.y + 30, "in a dashboard YAML", size=15, anchor="start", weight="bold")
    yaml = (
        "`map_type: choropleth_country`",
        "`locations_column: country`",
        "`location_mode: country_names`",
        "`geo_scope: europe       # world by default`",
        "`geo_projection: auto    # Robinson on the world`",
        "`color_column: success_rate`",
        "`choropleth_aggregation: mean   # or mode`",
        '`value_format: ".0%"`',
    )
    for i, line in enumerate(yaml):
        s.text(ym.x + 22, ym.y + 62 + i * 27, line, size=14, anchor="start")

    # ---- legends -------------------------------------------------------
    lg = Box(40, 724, 560, 160, WHITE, "")
    s.rect(lg, colour=GREY)
    s.text(
        lg.x + 24, lg.y + 30, "Under the map, never over it", size=16, anchor="start", weight="bold"
    )
    s.text(
        lg.x + 24,
        lg.y + 58,
        "numbers: a colour bar, min and max ticks, `value_format`",
        size=13,
        anchor="start",
        colour=DIM,
    )
    s.text(
        lg.x + 24,
        lg.y + 82,
        "categories: chips with their country count, largest first",
        size=13,
        anchor="start",
        colour=DIM,
    )
    for i, (label, fill) in enumerate(
        (("Life sciences · 17", "#a5d8ff"), ("Physics · 9", "#ffd8a8"), ("Other · 3", LIGHT_GREY))
    ):
        cx = lg.x + 24 + i * 178
        s.rect(Box(cx, lg.y + 100, 166, 30, fill, ""), colour=GREY)
        s.text(cx + 83, lg.y + 120, label, size=12.5)

    s.text(
        640,
        H - 130,
        "Hover: the country, its value, its rank (`3rd of 23`);",
        size=14,
        anchor="start",
        colour=DIM,
    )
    s.text(
        640,
        H - 108,
        "top values printed on their country when it is big enough.",
        size=14,
        anchor="start",
        colour=DIM,
    )
    s.text(
        640,
        H - 70,
        "Every region is a window on the same world outline,",
        size=14,
        anchor="start",
        colour=DIM,
    )
    s.text(
        640,
        H - 48,
        "not Plotly's per-continent files: neighbours stay, one outline to bundle.",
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
