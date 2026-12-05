"""Binding the #1522 series for the offline runtime, or freezing them by name.

Several ``y`` columns are one trace per column over the same rows; the
secondary-axis series is a trace on an overlaying axis. Both refill from their
own column. A reduced secondary series and a sunburst / treemap (whose nodes
sum their branch) have no per-row array and freeze, with a reason.
"""

from __future__ import annotations

import polars as pl
import pytest

from depictio.api.v1.endpoints.dashboards_endpoints.schema_integrity import referenced_columns
from depictio.api.v1.services.changes.figure_diff import frame_diff
from depictio.serverless.binding import BindingMiss, build_binding_with_reason, planned_figure_miss

DF = pl.DataFrame(
    {
        "year": [2020, 2021, 2022, 2023],
        "submitted": [10, 20, 30, 40],
        "granted": [1, 5, 9, 12],
        "rate": [0.1, 0.25, 0.3, 0.3],
        "continent": ["Europe", "Asia", "Europe", "Asia"],
        "country": ["FR", "JP", "DE", "CN"],
    }
)


def _bind(visu: str, kwargs: dict):
    return build_binding_with_reason({"visu_type": visu, "dict_kwargs": kwargs}, DF)


def test_each_wide_form_series_binds_its_own_column():
    table, miss = _bind("line", {"x": "year", "y": ["submitted", "granted"]})
    assert miss is None and table is not None
    assert [t.fields for t in table.traces] == [
        {"x": "year", "y": "submitted"},
        {"x": "year", "y": "granted"},
    ]
    assert table.group_cols == []


def test_relabelled_series_still_bind_their_column():
    table, miss = _bind(
        "line",
        {"x": "year", "y": ["submitted", "granted"], "labels": {"submitted": "Applications"}},
    )
    assert miss is None and table is not None
    assert [t.fields["y"] for t in table.traces] == ["submitted", "granted"]


def test_wide_form_ignores_color_as_the_figure_does():
    table, miss = _bind("bar", {"x": "year", "y": ["submitted", "granted"], "color": "continent"})
    assert miss is None and table is not None
    assert table.group_cols == []


@pytest.mark.parametrize("kind", ["line", "scatter"])
def test_raw_secondary_series_binds_y2(kind):
    table, miss = _bind("bar", {"x": "year", "y": "submitted", "y2": "rate", "y2_type": kind})
    assert miss is None and table is not None
    assert table.traces[1].fields == {"x": "year", "y": "rate"}
    assert table.traces[1].axes.get("yaxis") == "y2"


def test_reduced_secondary_series_freezes():
    frame = pl.concat([DF, DF])  # two rows per year: a mean is not a row
    table, miss = build_binding_with_reason(
        {
            "visu_type": "line",
            "dict_kwargs": {"x": "year", "y": "submitted", "y2": "rate", "y2_agg": "mean"},
        },
        frame,
    )
    assert table is None and miss is not None


@pytest.mark.parametrize("visu", ["sunburst", "treemap"])
def test_hierarchies_freeze_as_whole_table(visu):
    meta = {"visu_type": visu, "dict_kwargs": {"path": ["continent", "country"]}}
    assert planned_figure_miss(meta) is BindingMiss.WHOLE_FRAME_VISU
    table, miss = build_binding_with_reason(meta, DF)
    assert table is None and miss is BindingMiss.WHOLE_FRAME_VISU


def test_schema_integrity_reads_series_columns():
    component = {
        "component_type": "figure",
        "dict_kwargs": {"x": "year", "y": ["submitted", "granted"], "y2": "rate"},
    }
    assert {"year", "submitted", "granted", "rate"} <= referenced_columns(component)
    ring = {"component_type": "figure", "dict_kwargs": {"path": ["continent", "country"]}}
    assert {"continent", "country"} <= referenced_columns(ring)


def test_change_compare_refuses_several_y_columns():
    component = {"visu_type": "line", "dict_kwargs": {"x": "year", "y": ["submitted", "granted"]}}
    out = frame_diff(DF, DF, component)
    assert out["supported"] is False


def test_change_compare_reads_a_one_column_list():
    component = {"visu_type": "bar", "dict_kwargs": {"x": "year", "y": ["submitted"]}}
    out = frame_diff(DF, DF, component)
    assert out["supported"] is True and out["value_column"] == "submitted"
