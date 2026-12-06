#!/usr/bin/env python3
"""Hand-drawn before/after of the access check on the dashboard family export (#1533).

The deprecated ``GET /dashboards/{id}/yaml/family`` tested ``current_user is None``,
which never holds (``get_user_or_anonymous`` always returns a user), so any
signed-in account got the ZIP. It now runs the check ``GET /dashboards/{id}/yaml``
runs. Built on the shared sketch toolkit; the seeded jitter makes re-runs
byte-identical.

Usage::

    python dev/diagrams/yaml_family_access.py            # writes docs/images/*.svg/.png
    python dev/diagrams/yaml_family_access.py --no-png   # svg only (no browser render)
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
    PINK,
    RED,
    TICK_GREEN,
    WHITE,
    Box,
    Sketch,
    tick,
    write,
)

OUT = Path(__file__).resolve().parent.parent.parent / "docs" / "images" / "yaml-family-access"

W, H = 1360, 560


def box_h(n: int) -> float:
    """Height of a titled box holding ``n`` lines of text."""
    return 44 + 21 * n if n else 44


def build_before_after() -> Sketch:
    s = Sketch(W, H, seed=5)
    s.heading(
        50,
        58,
        "Dashboard family export: who gets the ZIP",
        "The deprecated `/yaml/family` route now runs the same access check as `/yaml`.",
    )
    for col, (label, colour, x) in enumerate((("Before", RED, 60), ("After", TICK_GREEN, 740))):
        s.text(x, 140, label, size=22, weight="bold", anchor="start", colour=colour)
        req = Box(x, 160, 560, 50, WHITE, "")
        s.rect(req)
        s.text(req.cx, req.y + 32, "`GET /dashboards/{id}/yaml/family`", size=16)
        s.arrow(req.cx, req.bottom + 6, req.cx, req.bottom + 50)
        if col == 0:
            q = Box(
                x,
                262,
                560,
                box_h(2),
                BLUE,
                "`current_user is None` ?",
                (
                    "never true: `get_user_or_anonymous` always",
                    "returns a user, the anonymous one at worst",
                ),
            )
            s.box(q)
            s.arrow(q.cx, q.bottom + 6, q.cx, q.bottom + 50)
            r = Box(
                x,
                q.bottom + 56,
                560,
                box_h(1),
                PINK,
                "ZIP for any signed-in account",
                ("even with no right at all on the project",),
            )
            s.box(r, colour=RED)
            s.cross(r.x + 30, r.y + 24, size=9)
        else:
            q = Box(
                x,
                262,
                560,
                box_h(2),
                BLUE,
                "Same check as `/yaml`",
                (
                    "public project, or `viewer` on the project;",
                    "no project: the dashboard must be public",
                ),
            )
            s.box(q)
            s.arrow(q.cx - 120, q.bottom + 6, q.cx - 170, q.bottom + 50)
            s.arrow(q.cx + 120, q.bottom + 6, q.cx + 170, q.bottom + 50, colour=RED)
            a = Box(x, q.bottom + 56, 250, box_h(1), GREEN, "ZIP", ("access granted",))
            b = Box(x + 310, q.bottom + 56, 250, box_h(1), PINK, "403", ("otherwise",))
            s.box(a, colour=TICK_GREEN)
            tick(s, a.x + 30, a.y + 22)
            s.box(b, colour=RED)
            s.cross(b.x + 30, b.y + 24, size=9)
    s.text(
        50,
        H - 36,
        "The route is kept for now; removing it is a separate topic.",
        size=14.5,
        anchor="start",
        colour=DIM,
    )
    return s


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-png", action="store_true", help="skip the browser PNG render")
    args = parser.parse_args()
    write(build_before_after(), OUT, "before_after", png=not args.no_png)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
