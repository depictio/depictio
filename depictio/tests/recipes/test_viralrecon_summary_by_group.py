"""`nf-core/viralrecon/summary_by_group.py`: the summary plus the sample sheet's GROUP_COL.

The template builds this collection only when ``METADATA_FILE`` is given, and hands the
recipe ``GROUP_COL`` and ``METADATA_ID_COL`` as ``group_col`` / ``id_col``.
"""

from __future__ import annotations

from pathlib import Path

import polars as pl

from depictio.recipes import execute_recipe

RECIPE = "nf-core/viralrecon/summary_by_group.py"


def _summary() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "sample": ["s1", "s2", "s3"],
            "coverage_median": [120.0, 8.0, 300.0],
            "lineage": ["BA.1", "BA.2", "BA.1"],
        }
    )


def _sheet() -> pl.DataFrame:
    # `run` splits nothing (one value), `site` splits the samples, `s3` is not in the sheet.
    return pl.DataFrame(
        {
            "sample": ["s1", "s2", "s4"],
            "run": ["r1", "r1", "r1"],
            "site": ["north", "south", "north"],
        }
    )


def _run(tmp_path: Path, params: dict[str, str] | None, sheet: pl.DataFrame | None = None):
    return execute_recipe(
        RECIPE,
        tmp_path,
        extra_sources={"summary": _summary(), "metadata": _sheet() if sheet is None else sheet},
        params=params,
    )


def test_the_group_column_is_joined_and_the_summary_kept(tmp_path: Path) -> None:
    out = _run(tmp_path, {"group_col": "site", "id_col": "sample"})
    assert out.columns == ["sample", "coverage_median", "lineage", "site"]
    assert dict(zip(out["sample"], out["site"], strict=True)) == {
        "s1": "north",
        "s2": "south",
        "s3": "Unknown",
    }
    assert out["coverage_median"].to_list() == [120.0, 8.0, 300.0]


def test_a_custom_id_column_is_honoured(tmp_path: Path) -> None:
    sheet = _sheet().rename({"sample": "ID"})
    out = _run(tmp_path, {"group_col": "site", "id_col": "ID"}, sheet)
    assert out["site"].to_list() == ["north", "south", "Unknown"]


def test_without_a_group_col_the_picking_rule_chooses_one(tmp_path: Path) -> None:
    """`run` has one value, so the first column that splits the samples is `site`."""
    for params in (None, {"group_col": "__no_group__"}, {"group_col": "{GROUP_COL}"}):
        out = _run(tmp_path, params)
        assert "site" in out.columns, params


def test_site_is_preferred_to_an_earlier_run_column(tmp_path: Path) -> None:
    """A sheet listing `run` before `site`, both splitting the samples, groups by `site`."""
    sheet = pl.DataFrame(
        {
            "sample": ["s1", "s2", "s3"],
            "run": ["r1", "r1", "r2"],
            "site": ["north", "south", "north"],
        }
    )
    out = _run(tmp_path, None, sheet)
    assert out.columns[-1] == "site"
    assert "run" not in out.columns
