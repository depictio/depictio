"""``pick_group_column``: which sample-sheet column ``GROUP_COL`` names when none is declared."""

from __future__ import annotations

from depictio.recipes.lib.group_column import pick_group_column

COLS = ["sample", "run", "site"]
ROWS = [
    ["s1", "r1", "north"],
    ["s2", "r1", "south"],
    ["s3", "r2", "north"],
    ["s4", "r2", "south"],
]


def test_site_wins_over_an_earlier_column_that_also_groups() -> None:
    assert pick_group_column(COLS, ROWS, None) == "site"


def test_the_preference_ignores_case() -> None:
    assert pick_group_column(["ID", "run", "Site"], ROWS, None) == "Site"


def test_a_declared_default_still_wins() -> None:
    assert pick_group_column(COLS, ROWS, "run") == "run"


def test_without_site_the_first_grouping_column_is_kept() -> None:
    assert pick_group_column(["sample", "run", "habitat"], ROWS, None) == "run"


def test_a_site_that_does_not_group_is_not_preferred() -> None:
    rows = [[r[0], r[1], f"site{i}"] for i, r in enumerate(ROWS)]  # one value per sample
    assert pick_group_column(COLS, rows, None) == "run"


def test_without_rows_the_first_annotation_column() -> None:
    assert pick_group_column(COLS, [], None) == "run"
