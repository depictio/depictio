"""The viralrecon figures that read the sample sheet's group, run on data (F2, F3).

``test_template_code_figures`` only proves a code figure runs in the sandbox; these two
check what it draws: the depth axis of ``Depth and breadth by group`` has an explicit
range around the data, and ``Lineages per group`` leaves the ``NA`` lineage out.
"""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest
import yaml

from depictio.api.v1.services.figure.code_executor import SimpleCodeExecutor
from depictio.api.v1.services.figure.groups import code_group_globals

BASE = (
    Path(__file__).resolve().parents[2] / "projects/nf-core/viralrecon/3.0.0/dashboards/base.yaml"
)


def _code(tag: str) -> str:
    found: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("tag") == tag and "code_content" in node:
                found.append(node["code_content"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(yaml.safe_load(BASE.read_text()))
    assert len(found) == 1, tag
    return found[0].replace("{GROUP_COL_DISPLAY}", "Site").replace("{GROUP_COL}", "site")


def _run(tag: str, df: pl.DataFrame):
    ok, fig, message = SimpleCodeExecutor().execute_code(_code(tag), df, code_group_globals())
    assert ok, message
    return fig


def test_depth_by_group_axis_follows_the_data() -> None:
    df = pl.DataFrame(
        {
            "sample": ["a", "b", "c", "d"],
            "coverage_median": [1000.0, 3000.0, 5000.0, 10000.0],
            "pct_genome_covered_10x": [95.0, 90.0, 99.0, 70.0],
            "site": ["n", "n", "s", "s"],
        }
    )
    fig = _run("vr-qc-depth-breadth-group", df)
    assert fig.layout.xaxis.type == "log"
    low, high = fig.layout.xaxis.range
    # 10x line to twice the deepest sample: 10 ** range, not billions.
    assert 10**low == pytest.approx(5.0)
    assert 10**high == pytest.approx(20000.0)


def test_lineages_per_group_leaves_na_out() -> None:
    df = pl.DataFrame(
        {
            "sample": ["a", "b", "c", "d", "e"],
            "lineage": ["B.1.1.7", "B.1.1.7", "NA", "Unassigned", None],
            "site": ["n", "s", "n", "s", "n"],
        }
    )
    fig = _run("vr-lin-lineage-by-group", df)
    shown = {t.name for t in fig.data}
    assert shown == {"B.1.1.7", "Unassigned"}
