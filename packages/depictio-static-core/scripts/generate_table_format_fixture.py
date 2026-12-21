"""Regenerate fixtures/table-format-expected.json (tableFormatNumbers parity).

Runs the server's own column-formatting aggregates (depictio/api/v1/services/
table_format.py, what `render_table_endpoint` answers as `column_stats` and
`summary`) over a small synthetic frame, for a set of formatting specs and row
masks, and writes the inputs and the answers for ``test/tableFormat.test.ts``:

    uv run --extra dev python \\
        packages/depictio-static-core/scripts/generate_table_format_fixture.py
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import polars as pl

from depictio.api.v1.services.table_format import (
    aggregate_table_format,
    format_columns,
    histogram_columns,
    sample_distribution,
)

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "packages/depictio-static-core/fixtures/table-format-expected.json"

# The edge cases the aggregates have opinions about: nulls in an int and a
# float column, NaN and both infinities in a float column, a column that is
# all null, a constant column, text, and a float whose sum overflows.
FRAME = pl.DataFrame(
    {
        "length": [5, 3, None, 9, 1, 7, 7, 2],
        "ratio": [0.5, None, float("nan"), 2.25, float("inf"), -1.5, float("-inf"), 4.0],
        "constant": [4, 4, 4, 4, 4, 4, 4, 4],
        "empty": pl.Series([None] * 8, dtype=pl.Int64),
        "label": ["a", "b", None, "d", "e", "f", "g", "h"],
        "huge": [1.7e308, 1.7e308, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
        "cohort": ["x", "x", "y", "x", "y", "y", "x", "y"],
    }
)

MASKS = {
    "cohort_x": [1 if c == "x" else 0 for c in FRAME["cohort"].to_list()],
    # Rows 1, 2, 4 and 6: their floats are null, NaN, inf and -inf.
    "odd_rows": [0, 1, 1, 0, 1, 0, 1, 0],
    "none": [0] * FRAME.height,
}

BAR = {"bar": True}
SCALE = {"scale": "diverging"}

# (name, spec, mask name or None)
CASES = [
    ("bar on an int column", {"columns_format": {"length": BAR}}, None),
    (
        "bar and scale on int and float columns",
        {"columns_format": {"length": BAR, "ratio": {"bar": True, "scale": "sequential"}}},
        None,
    ),
    ("scale only", {"columns_format": {"length": SCALE}}, None),
    ("constant column has a one-value range", {"columns_format": {"constant": BAR}}, None),
    ("all-null column has no range", {"columns_format": {"empty": BAR}}, None),
    (
        "formatting a text, an unknown and a no-op column is skipped",
        {"columns_format": {"label": BAR, "missing": BAR, "length": {"bar": False}}},
        None,
    ),
    (
        "sum of an int, mean of a constant, min of an all-null column",
        {
            "summary_row": {
                "length": "sum",
                "constant": "mean",
                "empty": "min",
            }
        },
        None,
    ),
    (
        "sum of a float column leaves NaN and inf out, max of a huge one",
        {"summary_row": {"ratio": "sum", "huge": "max"}},
        None,
    ),
    ("mean of a float column", {"summary_row": {"ratio": "mean"}}, None),
    ("min of a float column", {"summary_row": {"ratio": "min"}}, None),
    ("max of a float column", {"summary_row": {"ratio": "max"}}, None),
    ("count of a float column leaves NaN and inf out", {"summary_row": {"ratio": "count"}}, None),
    ("count works on text", {"summary_row": {"label": "count"}}, None),
    ("sum of text is skipped", {"summary_row": {"label": "sum", "missing": "count"}}, None),
    ("a float sum that overflows is null", {"summary_row": {"huge": "sum"}}, None),
    ("empty column: sum 0, mean null", {"summary_row": {"empty": "sum"}}, None),
    ("empty column mean", {"summary_row": {"empty": "mean"}}, None),
    (
        "both keys, filtered to a cohort",
        {
            "columns_format": {"length": BAR, "ratio": SCALE},
            "summary_row": {"length": "sum", "ratio": "mean", "label": "count"},
        },
        "cohort_x",
    ),
    (
        "filtered to odd rows",
        {
            "columns_format": {"length": BAR, "ratio": BAR},
            "summary_row": {"length": "sum", "ratio": "max"},
        },
        "odd_rows",
    ),
    (
        "an empty selection: sum 0, the rest null, count 0",
        {
            "columns_format": {"length": BAR},
            "summary_row": {"length": "sum", "ratio": "mean", "label": "count"},
        },
        "none",
    ),
]


HIST = {"histogram": True}

# More cases: header histograms (numeric bins, category counts) and the displays
# that only need the range.
CASES += [
    ("histogram of an int and a float column", {"columns_format": {"length": HIST, "ratio": HIST}}, None),
    (
        "histogram of a constant, an all-null and a huge column",
        {"columns_format": {"constant": HIST, "empty": HIST, "huge": HIST}},
        None,
    ),
    (
        "category histogram counts text and leaves nulls out",
        {"columns_format": {"label": HIST, "cohort": HIST}},
        None,
    ),
    (
        "histogram follows the filter",
        {"columns_format": {"length": HIST, "ratio": HIST, "cohort": HIST}},
        "cohort_x",
    ),
    ("histogram of an empty selection", {"columns_format": {"length": HIST, "cohort": HIST}}, "none"),
    (
        "a numeric display asks for the range only",
        {
            "columns_format": {
                "length": {"display": "diverging_bar", "midpoint": 4},
                "ratio": {"display": "gradient_bar", "histogram": True},
                "cohort": {"display": "pills"},
            }
        },
        None,
    ),
]

# (name, wanted, mask name or None, cap)
DISTRIBUTIONS = [
    ("every row", {"columns": ["length", "ratio"], "extra": ["cohort"]}, None, 2000),
    ("filtered", {"columns": ["length"], "extra": ["label", "cohort"]}, "cohort_x", 2000),
    ("thinned to the cap", {"columns": ["length"], "extra": ["cohort"]}, None, 3),
    ("a text column draws nothing", {"columns": ["label"], "extra": ["cohort"]}, None, 2000),
    ("an empty selection", {"columns": ["length"], "extra": []}, "none", 2000),
]


def encode(value):
    """JSON cannot carry NaN / inf: they travel as strings, the test decodes them."""
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")
    return value


def expected_for(spec, mask):
    frame = FRAME.filter(pl.Series(mask).cast(pl.Boolean)) if mask is not None else FRAME
    schema = dict(FRAME.schema)
    ranged, summary = format_columns(spec.get("columns_format"), spec.get("summary_row"), schema)
    hist = histogram_columns(spec.get("columns_format"), schema)
    out = {}
    if not (ranged or summary or hist[1]):
        stats, values = {}, {}
    else:
        stats, values = aggregate_table_format(frame.lazy(), schema, ranged, summary, hist)
    # Present only when the tile asks, like render_table_endpoint.
    if spec.get("columns_format"):
        out["column_stats"] = stats
    if spec.get("summary_row"):
        out["summary"] = values
    return out


def main() -> None:
    cases = []
    for name, spec, mask_name in CASES:
        mask = MASKS[mask_name] if mask_name else None
        cases.append(
            {
                "name": name,
                "spec": spec,
                "mask": mask_name,
                "expected": expected_for(spec, mask),
            }
        )
    distributions = []
    for name, wanted, mask_name, cap in DISTRIBUTIONS:
        mask = MASKS[mask_name] if mask_name else None
        frame = FRAME.filter(pl.Series(mask).cast(pl.Boolean)) if mask is not None else FRAME
        sample = sample_distribution(
            frame.lazy(), dict(FRAME.schema), wanted["columns"], wanted["extra"], cap
        )
        sample["rows"] = [{k: encode(v) for k, v in row.items()} for row in sample["rows"]]
        distributions.append(
            {"name": name, "wanted": wanted, "mask": mask_name, "cap": cap, "expected": sample}
        )
    fixture = {
        "dtypes": {name: str(dtype) for name, dtype in FRAME.schema.items()},
        "columns": {
            name: [encode(v) for v in FRAME[name].to_list()] for name in FRAME.columns
        },
        "masks": MASKS,
        "cases": cases,
        "distributions": distributions,
    }
    OUT.write_text(json.dumps(fixture, indent=2, sort_keys=False) + "\n")
    print(f"wrote {OUT.relative_to(ROOT)} ({len(cases)} cases, {len(distributions)} samples)")


if __name__ == "__main__":
    main()
