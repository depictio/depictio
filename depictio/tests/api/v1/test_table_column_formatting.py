"""``column_stats`` and ``summary`` of a table that asks for column formatting.

Bars and colour scales need each column's range, the pinned summary row one
aggregate per column. Both are taken over the *filtered rows* (not the page
the grid holds) and at the table's pin, and a table that asks for neither gets
the response it always got. Same harness as ``test_pinned_table_render``: a
real two-commit Delta table, with only Mongo and the link resolver stubbed.
"""

from __future__ import annotations

import math

import polars as pl
import pytest
from fastapi import Response

from depictio.api.v1 import deltatables_utils
from depictio.api.v1.endpoints.dashboards_endpoints import routes, version_store
from depictio.api.v1.services import table_format
from depictio.api.v1.services.table_format import (
    aggregate_table_format,
    format_columns,
    is_numeric_dtype,
)

DASHBOARD_ID = "507f1f77bcf86cd799439011"
PROJECT_ID = "507f1f77bcf86cd799439012"
WF_ID = "507f1f77bcf86cd799439013"
DC_ID = "646b0f3c1e4a2d7f8e5b9101"

V0 = pl.DataFrame(
    {
        "sample": ["s1", "s2", "s3", "s4", "s5"],
        "species": ["setosa", "setosa", "versicolor", "virginica", None],
        "petal_length": [1.4, 1.3, 4.5, 5.5, None],
        "n_reads": [10, 20, 30, 40, 50],
    }
)
V1 = V0.with_columns(pl.col("petal_length") * 2, pl.col("n_reads") + 1)
SETOSA = [
    {
        "index": "species-filter",
        "column_name": "species",
        "interactive_component_type": "MultiSelect",
        "value": ["setosa"],
    }
]
PINNED = {"data_versions": {DC_ID: 0}}
FORMAT = {
    "columns_format": {"petal_length": {"bar": True}, "n_reads": {"scale": "sequential"}},
    "summary_row": {"n_reads": "sum", "petal_length": "mean", "species": "count"},
}


class _DictCache:
    def __init__(self):
        self.store: dict = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, data, ttl=None):
        self.store[key] = data
        return True

    def exists(self, key):
        return key in self.store

    def delete_pattern(self, pattern):
        return 0


@pytest.fixture()
def table(tmp_path, monkeypatch):
    """A table tile factory over a two-commit Delta table, plus the cold cache."""
    from depictio.api import cache as cache_module

    path = str(tmp_path / "iris_delta")
    V0.write_delta(path)
    V1.write_delta(path, mode="overwrite")
    dashboard: dict = {
        "dashboard_id": DASHBOARD_ID,
        "project_id": PROJECT_ID,
        "is_main_tab": True,
        "stored_metadata": [],
    }
    stub = _DictCache()
    monkeypatch.setattr(cache_module, "get_cache", lambda: stub)
    monkeypatch.setattr(deltatables_utils, "_get_aggregation_version", lambda _dc: "7")
    monkeypatch.setattr(deltatables_utils, "polars_s3_config", {})
    monkeypatch.setattr(
        routes,
        "dashboards_collection",
        type("C", (), {"find_one": lambda _self, *a, **k: dashboard})(),
    )
    monkeypatch.setattr(routes, "check_project_permission", lambda *a, **k: True)
    monkeypatch.setattr(routes, "_resolve_link_filters_cached", lambda **kw: kw["filters"])
    monkeypatch.setattr(version_store, "get_version", lambda vid: None)
    monkeypatch.setattr(routes, "_require_live_data_collection", lambda *a, **k: None)
    deltatables_utils.clear_memory_cache()
    deltatables_utils._DELTA_SCHEMA_CACHE.clear()

    def render(component_extra: dict | None = None, **body) -> dict:
        dashboard["stored_metadata"] = [
            {
                "index": "table-1",
                "component_type": "table",
                "wf_id": WF_ID,
                "dc_id": DC_ID,
                "dc_config": {"delta_location": path, "type": "table", "size_bytes": 0},
                **(component_extra or {}),
            }
        ]
        return routes.render_table_endpoint(
            DASHBOARD_ID, "table-1", body, Response(), current_user=None, access_token=None
        )

    render.cache = stub  # type: ignore[attr-defined]
    yield render
    deltatables_utils.clear_memory_cache()
    deltatables_utils._DELTA_SCHEMA_CACHE.clear()


def test_a_plain_table_response_is_unchanged(table):
    result = table()
    assert result["format"] == {}
    assert "column_stats" not in result
    assert "summary" not in result
    assert not [k for k in table.cache.store if k.startswith("tablefmt_")]


def test_stats_and_summary_cover_all_rows_not_the_page(table):
    """A page of two rows still reports the range and total of the whole table."""
    result = table(FORMAT, limit=2, **PINNED)

    assert len(result["rows"]) == 2
    assert result["total"] == 5
    assert result["column_stats"] == {
        "petal_length": {"min": 1.3, "max": 5.5},
        "n_reads": {"min": 10, "max": 50},
    }
    assert result["summary"]["n_reads"] == 150
    assert result["summary"]["petal_length"] == pytest.approx((1.4 + 1.3 + 4.5 + 5.5) / 4)
    assert result["summary"]["species"] == 4  # the null species is not counted


def test_stats_and_summary_follow_the_filter(table):
    result = table(FORMAT, filters=SETOSA, **PINNED)

    assert result["total"] == 2
    assert result["column_stats"]["petal_length"] == {"min": 1.3, "max": 1.4}
    assert result["column_stats"]["n_reads"] == {"min": 10, "max": 20}
    assert result["summary"] == {
        "n_reads": 30,
        "petal_length": pytest.approx(1.35),
        "species": 2,
    }


@pytest.mark.parametrize("pinned_first", [True, False], ids=["pinned-first", "live-first"])
def test_stats_and_summary_are_read_at_the_pin(table, pinned_first):
    """V1 doubles every length and adds one read: the two commits disagree everywhere."""
    if pinned_first:
        pinned, live = table(FORMAT, **PINNED), table(FORMAT)
    else:
        live, pinned = table(FORMAT), table(FORMAT, **PINNED)

    assert pinned["summary"]["n_reads"] == 150
    assert pinned["column_stats"]["petal_length"]["max"] == 5.5
    assert live["summary"]["n_reads"] == 155
    assert live["column_stats"]["petal_length"]["max"] == 11.0


RULE = {"column": "n_reads", "operator": ">", "value": 25, "color": "red", "target": "row"}


def test_the_response_carries_the_spec_it_was_computed_from(table):
    """Only the non-empty keys; ``{}`` (still present) for a plain table."""
    assert table()["format"] == {}
    assert table({"columns_format": {}, "format_rules": [], "summary_row": {}})["format"] == {}

    result = table({**FORMAT, "format_rules": [RULE]}, **PINNED)

    assert result["format"] == {**FORMAT, "format_rules": [RULE]}
    only_rules = table({"format_rules": [RULE]})
    assert only_rules["format"] == {"format_rules": [RULE]}
    assert "column_stats" not in only_rules and "summary" not in only_rules


@pytest.mark.parametrize("version_has_it", [True, False], ids=["version-has", "live-has"])
def test_a_definition_version_render_returns_the_versions_format(
    table, monkeypatch, version_has_it
):
    """The version's bars and rules, not the live dashboard's, and the numbers match."""
    version_def = {"index": "table-1", "component_type": "table", "wf_id": WF_ID, "dc_id": DC_ID}
    if version_has_it:
        live, past = {}, {**FORMAT, "format_rules": [RULE]}
    else:
        live, past = {**FORMAT, "format_rules": [RULE]}, {}
    monkeypatch.setattr(
        routes,
        "_definition_tab",
        lambda _dashboard, _version: {"stored_metadata": [{**version_def, **past}]},
    )

    rendered = table(live, definition_version="v1", **PINNED)

    if version_has_it:
        assert rendered["format"] == past
        assert rendered["summary"]["n_reads"] == 150
        assert "column_stats" in rendered
    else:
        # Present and empty: the grid takes it as "no formatting" rather than
        # falling back to the live dashboard's.
        assert rendered["format"] == {}
        assert "summary" not in rendered and "column_stats" not in rendered


def test_a_rule_on_a_hidden_column_still_reads_its_value(table):
    """Rows are projected to the visible columns; a rule's column is not dropped."""
    hidden = {"cols_json": {"n_reads": {"hide": True}}}
    plain = table(hidden)
    ruled = table({**hidden, "format_rules": [RULE]})

    assert "n_reads" not in plain["rows"][0]
    assert [r["n_reads"] for r in ruled["rows"]] == [11, 21, 31, 41, 51]
    # A column the schema does not have is not requested.
    unknown = table({**hidden, "format_rules": [{**RULE, "column": "nope"}]})
    assert "nope" not in unknown["rows"][0]


def test_a_failed_scan_runs_once_and_costs_only_the_formatting(table, monkeypatch):
    calls: list[int] = []

    def boom(*a, **k):
        calls.append(1)
        raise RuntimeError("scan failed")

    monkeypatch.setattr(table_format, "aggregate_table_format", boom)
    result = table(FORMAT)

    assert result["total"] == 5 and "column_stats" not in result and "summary" not in result
    assert len(calls) == 1


def test_a_repeated_block_is_served_from_the_cache(table, monkeypatch):
    table(FORMAT, **PINNED)
    calls: list[int] = []
    from depictio.api.v1.services import table_format

    monkeypatch.setattr(
        table_format, "aggregate_table_format", lambda *a, **k: calls.append(1) or ({}, {})
    )
    again = table(FORMAT, start=2, **PINNED)

    assert calls == []
    assert again["summary"]["n_reads"] == 150


def test_non_numeric_and_unknown_columns_are_skipped_silently(table):
    result = table(
        {
            "columns_format": {"species": {"bar": True}, "ghost": {"scale": "diverging"}},
            "summary_row": {"species": "sum", "ghost": "max", "n_reads": "max"},
        },
        **PINNED,
    )

    assert result["column_stats"] == {}
    assert result["summary"] == {"n_reads": 50}


def test_only_the_asked_keys_are_returned(table):
    only_bar = table({"columns_format": {"n_reads": {"bar": True}}}, **PINNED)
    assert "summary" not in only_bar and "column_stats" in only_bar
    only_summary = table({"summary_row": {"n_reads": "min"}}, **PINNED)
    assert "column_stats" not in only_summary and only_summary["summary"] == {"n_reads": 10}
    switched_off = table({"columns_format": {"n_reads": {"bar": False}}}, **PINNED)
    assert switched_off["column_stats"] == {}


# ── the aggregation itself ──────────────────────────────────────────────────


def test_non_finite_floats_and_nulls_are_not_values():
    frame = pl.LazyFrame(
        {"x": [1.0, float("nan"), float("inf"), None, 3.0], "t": ["a", None, "b", "c", None]}
    )
    schema = dict(frame.collect_schema())

    stats, summary = aggregate_table_format(
        frame,
        schema,
        ["x"],
        {"x": "sum", "t": "count"},
    )

    assert stats == {"x": {"min": 1.0, "max": 3.0}}
    assert summary == {"x": 4.0, "t": 3}
    stats2, summary2 = aggregate_table_format(frame, schema, [], {"x": "count", "t": "count"})
    assert summary2 == {"x": 2, "t": 3} and stats2 == {}


def test_an_empty_selection_sums_to_zero_and_has_no_range():
    frame = pl.LazyFrame({"x": pl.Series([], dtype=pl.Float64)})
    schema = dict(frame.collect_schema())

    stats, summary = aggregate_table_format(frame, schema, ["x"], {"x": "sum"})
    assert stats == {"x": {"min": None, "max": None}}
    assert summary == {"x": 0.0}
    _, mean = aggregate_table_format(frame, schema, [], {"x": "mean"})
    assert mean == {"x": None}


def test_an_overflowing_sum_is_null_not_infinity():
    frame = pl.LazyFrame({"x": [1.7e308, 1.7e308]})
    _, summary = aggregate_table_format(frame, dict(frame.collect_schema()), [], {"x": "sum"})
    assert summary == {"x": None}
    assert not any(isinstance(v, float) and math.isinf(v) for v in summary.values())


def test_format_columns_ignores_malformed_specs():
    schema = {"a": pl.Int64, "b": pl.Utf8}
    ranged, summary = format_columns(
        {"a": {"bar": True}, "b": {"bar": True}, "c": "oops", "z": {}},
        {"a": "median", "b": "count"},
        schema,
    )
    assert ranged == ["a"]
    assert summary == {"b": "count"}
    assert is_numeric_dtype(pl.Float32) and not is_numeric_dtype(pl.Utf8)


def test_a_nested_column_is_not_numeric_and_costs_nothing_else():
    """``List(Int64)`` names an int, but sums and ranges of lists are no numbers."""
    nested = pl.List(pl.Int64)
    assert not is_numeric_dtype(nested)
    assert not is_numeric_dtype(pl.Array(pl.Float64, 2))
    assert not is_numeric_dtype(pl.Struct({"a": pl.Int64}))

    schema = {"a": pl.Int64, "tags": nested}
    ranged, summary = format_columns(
        {"a": {"bar": True}, "tags": {"bar": True}},
        {"a": "sum", "tags": "sum", "tags2": "count"},
        schema,
    )
    assert ranged == ["a"]
    assert summary == {"a": "sum"}


# ---------------------------------------------------------------------------
# Header histograms, category counts and the Distribution sample
# ---------------------------------------------------------------------------

HIST = {
    "columns_format": {
        "petal_length": {"histogram": True},
        "species": {"histogram": True},
        "n_reads": {"display": "diverging_bar", "midpoint": 30},
    }
}


def test_histogram_bins_count_every_usable_value_over_the_filtered_rows(table):
    result = table(HIST, **PINNED)

    stats = result["column_stats"]
    hist = stats["petal_length"]["hist"]
    assert len(hist) == table_format.HIST_BINS
    assert sum(hist) == 4  # the null length is not a value
    assert hist[0] == 2 and hist[-1] == 1  # 1.3, 1.4 | 5.5 holds the maximum
    assert stats["species"] == {
        "top": [["setosa", 2], ["versicolor", 1], ["virginica", 1]],
        "other": 0,
        "total": 4,
    }
    # a diverging bar needs the range, not a histogram
    assert stats["n_reads"] == {"min": 10, "max": 50}

    narrowed = table(HIST, filters=SETOSA, **PINNED)["column_stats"]
    assert sum(narrowed["petal_length"]["hist"]) == 2
    assert narrowed["species"]["top"] == [["setosa", 2]]


def test_a_constant_column_puts_every_value_in_the_first_bin():
    frame = pl.DataFrame({"k": [5, 5, 5]})
    schema = dict(frame.schema)
    hist = ["k"], []
    ranged, _ = format_columns({"k": {"histogram": True}}, {}, schema)
    stats, _ = aggregate_table_format(frame.lazy(), schema, ranged, {}, hist)
    assert stats["k"]["hist"] == [3] + [0] * (table_format.HIST_BINS - 1)


def test_category_histogram_names_the_top_values_and_counts_the_rest():
    values = [f"v{i}" for i in range(12) for _ in range(12 - i)]
    frame = pl.DataFrame({"c": values + [None]})
    schema = dict(frame.schema)
    stats, _ = aggregate_table_format(
        frame.lazy(),
        schema,
        [],
        {},
        table_format.histogram_columns({"c": {"histogram": True}}, schema),
    )
    top = stats["c"]["top"]
    assert [name for name, _ in top] == [f"v{i}" for i in range(table_format.TOP_CATEGORIES)]
    assert stats["c"]["total"] == len(values)
    assert stats["c"]["other"] == sum(12 - i for i in range(table_format.TOP_CATEGORIES, 12))


def test_a_plain_column_format_gets_no_histogram_keys(table):
    stats = table(FORMAT, **PINNED)["column_stats"]
    assert all(set(v) == {"min", "max"} for v in stats.values())


def test_the_distribution_sample_is_only_sent_when_asked(table):
    assert "distribution" not in table(FORMAT, **PINNED)
    result = table(
        FORMAT,
        distribution={"columns": ["petal_length", "n_reads"], "extra": ["species", "sample"]},
        **PINNED,
    )
    sample = result["distribution"]
    assert sample["total"] == 5 and sample["sampled"] == 5
    assert {"petal_length", "n_reads", "species", "sample"} <= set(sample["rows"][0])

    narrowed = table(
        FORMAT, filters=SETOSA, distribution={"columns": ["petal_length"], "extra": []}, **PINNED
    )["distribution"]
    assert narrowed["total"] == 2


def test_a_large_table_is_thinned_to_the_cap_in_table_order():
    frame = pl.DataFrame({"x": list(range(10))})
    sample = table_format.sample_distribution(frame.lazy(), dict(frame.schema), ["x"], [], cap=3)
    assert sample["total"] == 10
    assert [r["x"] for r in sample["rows"]] == [0, 4, 8]  # every ceil(10 / 3) = 4th row
    assert sample["sampled"] == 3


def test_a_distribution_of_a_text_column_is_empty():
    frame = pl.DataFrame({"t": ["a", "b"]})
    assert (
        table_format.sample_distribution(frame.lazy(), dict(frame.schema), ["t"], [])["rows"] == []
    )


def test_new_display_options_make_a_column_ranged():
    schema = {"a": pl.Int64, "b": pl.Float64, "c": pl.Utf8}
    ranged, _ = format_columns(
        {
            "a": {"display": "diverging_bar"},
            "b": {"display": "pills"},
            "c": {"display": "gradient_bar"},
        },
        {},
        schema,
    )
    assert ranged == ["a"]  # pills need no range; a text column cannot have one
