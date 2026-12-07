#!/usr/bin/env python3
"""Hand-drawn schemas of read-only access without an account.

Two pictures, both for ``docs/internal-readonly-access.md`` and
``docs/project-visibility.md``:

* ``access``: the internal read-only path (#1526): three human decisions, then
  the chain of per-request checks, where the first "no" keeps the old 401.
* ``visibility``: a project's visibility in three positions (Private, Instance,
  Public), who reads a project in each, and what a public-mode instance does.

Built on the shared sketch toolkit; the seeded jitter makes re-runs
byte-identical, so the pictures can be corrected in a diff when the rules move.

Usage::

    python dev/diagrams/internal_readonly_access.py            # svg + png
    python dev/diagrams/internal_readonly_access.py --no-png   # svg only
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
    INK,
    LIGHT_GREY,
    ORANGE,
    PINK,
    RED,
    TICK_GREEN,
    WHITE,
    YELLOW,
    Box,
    Sketch,
    browser,
    circle,
    tick,
    write,
)

OUT = (
    Path(__file__).resolve().parent.parent.parent
    / "docs"
    / "images"
    / "internal-readonly"
    / "internal-readonly"
)


def box_h(n: int) -> float:
    return 44 + 21 * n if n else 44


def badge(s: Sketch, cx: float, cy: float, n: int) -> None:
    circle(s, cx, cy, 15, ORANGE)
    s.text(cx, cy + 6, str(n), size=17, weight="bold")


def no(s: Sketch, x: float, y: float, label: str, w: float = 170) -> None:
    b = Box(x, y, w, 46, PINK, "")
    s.rect(b, colour=RED)
    s.cross(x + 24, y + 23, size=8)
    s.text(x + 44, y + 29, label, size=15, anchor="start", colour=RED)


# -- internal read-only access (#1526) ----------------------------------------


def build_access() -> Sketch:
    W, H = 1640, 1390
    s = Sketch(W, H, seed=11)
    s.heading(
        50,
        58,
        "Internal read-only access on an instance behind sign-in (#1526)",
        "Three human decisions, then a chain of checks on every request. The first “no” keeps the 401 of before.",
    )

    y0 = 120
    setup = [
        (
            "The admin turns it on",
            ("networks, trusted proxies,", "host names (required),", "exports optional"),
        ),
        (
            "The owner opens a project",
            ("switch on its Permissions page", "+ acknowledgement", "`internal_anonymous_read`"),
        ),
        (
            "The visitor chooses",
            ("“Browse read-only”", "on the sign-in page;", "Sign in stays available"),
        ),
    ]
    bw, gap = 420, 110
    for i, (title, lines) in enumerate(setup):
        b = Box(80 + i * (bw + gap), y0, bw, box_h(3), YELLOW, title, lines)
        s.box(b)
        badge(s, b.x, b.y, i + 1)
        if i < 2:
            s.arrow(b.right + 14, b.cy, b.right + gap - 14, b.cy)

    fr = browser(s, 70, 330, 300, 190)
    s.text(fr.cx, fr.y + 70, "visitor without a token", size=17, weight="bold")
    s.text(fr.cx, fr.y + 98, "office / VPN", size=14, colour=DIM)
    s.text(fr.cx, fr.y + 126, "`GET /depictio/api/v1/...`", size=13)

    gates = [
        (
            "A normal instance behind sign-in?",
            "public and single-user mode have their own anonymous user",
            "feature inactive",
        ),
        (
            "`Host` in ALLOWED_HOSTS?",
            "against DNS rebinding; an empty list turns the feature off",
            "refused",
        ),
        (
            "A real address it can trust?",
            "`X-Forwarded-For` read only from a trusted proxy",
            "refused (proxy left out)",
        ),
        (
            "Address in ALLOWED_NETWORKS?",
            "office ranges, never the infrastructure's",
            "401",
        ),
        (
            "Not a call from another site?",
            "`Sec-Fetch-Site: cross-site / same-site` refused",
            "no reader",
        ),
        (
            "A read route?",
            "writes, account, admin, tokens, CLI stay closed",
            "401",
        ),
        (
            "A project opened to it?",
            "its own (`internal_anonymous_read`) + Public ones; never Instance or `*`",
            "invisible",
        ),
    ]
    gx, gw, gh, step = 470, 720, 86, 112
    top = 320
    s.arrow(fr.right + 12, fr.cy, gx - 14, top + gh / 2)
    for i, (q, why, refusal) in enumerate(gates):
        y = top + i * step
        b = Box(gx, y, gw, gh, BLUE, "")
        s.rect(b)
        s.text(b.cx, y + 34, q, size=18, weight="bold")
        s.text(b.cx, y + 62, why, size=14, colour=DIM)
        s.arrow(b.right + 12, b.cy, b.right + 112, b.cy, colour=RED)
        s.text(b.right + 62, b.cy - 8, "no", size=13, colour=RED)
        no(s, b.right + 124, b.cy - 23, refusal, w=250 if len(refusal) > 12 else 170)
        if i < len(gates) - 1:
            s.arrow(b.cx, b.bottom + 4, b.cx, b.bottom + step - gh - 4)
            s.text(b.cx + 26, b.bottom + 18, "yes", size=13, colour=TICK_GREEN)

    yb = top + len(gates) * step - 8
    s.arrow(gx + gw / 2, yb - step + gh + 12, gx + gw / 2, yb - 4)
    ok = Box(
        gx - 40,
        yb,
        gw + 80,
        box_h(3),
        GREEN,
        "Read at viewer level",
        (
            "dashboards, figures, tables, maps, signed images",
            "exports only with EXPORTS_ENABLED: limited per address, no source code",
            "“Internal read-only access” marker + Sign in button",
        ),
    )
    s.box(ok, colour=TICK_GREEN)
    tick(s, ok.x + 28, ok.y + 22)

    note = Box(
        70,
        ok.bottom + 36,
        W - 140,
        box_h(2),
        LIGHT_GREY,
        "Where the instance also opens Public projects (ANONYMOUS_PUBLIC_PROJECTS_ENABLED)",
        (
            "a token-less request that fails the network checks (host, proxy, address) is the public reader instead:",
            "the same principal, Public projects only, no exports. The internal path itself is unchanged.",
        ),
    )
    s.box(note, colour=DIM, dashed=True)
    return s


# -- project visibility in three positions ------------------------------------


AUDIENCES = (
    "Members",
    "Every signed-in account",
    "Internal network, no account",
    "Internet, no account",
)


def audience_column(
    s: Sketch,
    x: float,
    y: float,
    w: float,
    title: str,
    fill: str,
    marks: tuple[str, ...],
    note: str = "",
) -> None:
    col = Box(x, y, w, 330, fill, "")
    s.rect(col)
    s.text(x + w / 2, y + 34, title, size=21, weight="bold")
    for i, (aud, mark) in enumerate(zip(AUDIENCES, marks, strict=True)):
        yy = y + 80 + i * 52
        s.text(x + 60, yy + 6, aud, size=15, anchor="start")
        if mark == "y":
            tick(s, x + 32, yy)
        elif mark == "n":
            s.cross(x + 32, yy, size=8)
        elif mark == "-":
            s.text(x + 32, yy + 6, "=", size=20, colour=DIM, weight="bold")
        else:
            s.text(x + 32, yy + 6, "?", size=20, colour="#e8590c", weight="bold")
    if note:
        s.text(x + w / 2, y + 306, note, size=13, colour=DIM)


def build_visibility() -> Sketch:
    W, H = 1640, 1330
    s = Sketch(W, H, seed=3)
    s.heading(
        50,
        58,
        "A project's visibility in three positions",
        "“Public” used to change meaning with the instance; the owner now picks who reads, project by project.",
    )
    s.text(60, 140, "Before", size=22, weight="bold", anchor="start")
    w, gap, y = 360, 40, 160
    audience_column(s, 60, y, w, "Private", WHITE, ("y", "n", "n", "n"))
    audience_column(
        s,
        60 + (w + gap),
        y,
        w,
        "“Public” behind sign-in",
        LIGHT_GREY,
        ("y", "y", "n", "n"),
        "= every signed-in account",
    )
    audience_column(
        s,
        60 + 2 * (w + gap),
        y,
        w,
        "“Public” in public mode",
        LIGHT_GREY,
        ("y", "y", "y", "y"),
        "= the whole internet",
    )
    audience_column(
        s,
        60 + 3 * (w + gap),
        y,
        w,
        "+ #1526 switch",
        YELLOW,
        ("-", "-", "y", "n"),
        "= unchanged; adds the internal network",
    )

    sy = 560
    s.text(60, sy, "Now, behind sign-in", size=22, weight="bold", anchor="start")
    seg = Box(560, sy - 34, 540, 58, LIGHT_GREY, "")
    s.rect(seg)
    for i, label in enumerate(("Private", "Instance", "Public")):
        cb = Box(568 + i * 178, sy - 27, 170, 44, WHITE if i == 1 else LIGHT_GREY, "")
        if i == 1:
            s.rect(cb)
        s.text(
            cb.cx,
            cb.y + 29,
            label,
            size=18,
            weight="bold" if i == 1 else "normal",
            colour=INK if i == 1 else DIM,
        )
    s.text(
        1130, sy, "a SegmentedControl on the Permissions page", size=14, anchor="start", colour=DIM
    )

    y2 = 610
    w2 = 480
    audience_column(
        s,
        60,
        y2,
        w2,
        "Private",
        WHITE,
        ("y", "n", "?", "n"),
        "`is_public` off · ? = the #1526 switch, unchanged",
    )
    audience_column(
        s,
        60 + w2 + 40,
        y2,
        w2,
        "Instance",
        BLUE,
        ("y", "y", "?", "n"),
        "`is_public` on · ? = the #1526 switch, unchanged",
    )
    audience_column(
        s,
        60 + 2 * (w2 + 40),
        y2,
        w2,
        "Public",
        GREEN,
        ("y", "y", "y", "y"),
        "+ `anonymous_read` · needs the instance switch (off)",
    )

    py = 980
    pm = Box(
        60,
        py,
        W - 120,
        box_h(3),
        YELLOW,
        "On a public-mode instance",
        (
            "Public = `is_public`, as before: its anonymous user already reads every public project, no switch needed.",
            "Instance is disabled (409 from the API): anyone there can get a guest account, so “signed in” narrows nothing.",
            "Single-user mode: Public is disabled, there is nobody else to open the project to.",
        ),
    )
    s.box(pm)

    s.text(
        W / 2,
        H - 170,
        "Public behind sign-in = the #1526 read-only principal with a public scope (a byte of its id):",
        size=16,
    )
    s.text(
        W / 2,
        H - 144,
        "same closed routes, no exports, `Sec-Fetch-Site` check; no network or host requirement.",
        size=16,
    )
    s.text(
        W / 2,
        H - 104,
        "An internet visitor reads Public projects only; an internal one, its own projects + the Public ones.",
        size=15,
        colour=DIM,
    )
    s.text(
        W / 2,
        H - 80,
        "`PUT /projects/{id}/visibility` writes `is_public` and `anonymous_read` together (owners; up to Public: acknowledged).",
        size=15,
        colour=DIM,
    )
    s.text(
        W / 2,
        H - 56,
        "A reader matches `anonymous_read` AND `is_public` AND the switch: turning it off closes every Public project at once.",
        size=15,
        colour=DIM,
    )
    return s


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-png", action="store_true", help="skip the browser PNG render")
    args = parser.parse_args()
    write(build_access(), OUT, "access", png=not args.no_png)
    write(build_visibility(), OUT, "visibility", png=not args.no_png)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
