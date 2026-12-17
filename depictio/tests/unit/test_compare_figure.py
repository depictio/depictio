"""The closed-list comparison figure behind "Compare by this label"."""

import math

import polars as pl
import pytest

from depictio.api.v1.services.figure.compare import (
    COMPARE_TYPES,
    CompareRequestError,
    build_compare_figure,
    sanitize_compare_request,
)

GROUPS = [
    {"name": "low", "column_name": "sp", "values": ["a"], "color": "#1f77b4"},
    {"name": "high", "column_name": "sp", "values": ["b", "c"], "color": "#ff7f0e"},
]


@pytest.fixture
def frame() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "sp": ["a", "a", "b", "b", "c", "d"],
            "len": [1.0, 3.0, 10.0, 12.0, 14.0, 99.0],
            "name": ["x"] * 6,
        }
    )


def test_closed_list_of_types():
    assert COMPARE_TYPES == ("box", "violin", "bar", "count")


@pytest.mark.parametrize("kind,trace", [("box", "box"), ("violin", "violin")])
def test_box_and_violin_draw_one_trace_per_group(frame, kind, trace):
    fig = build_compare_figure(frame, kind, "len", GROUPS)
    assert [t["type"] for t in fig["data"]] == [trace, trace]
    assert [t["name"] for t in fig["data"]] == ["low", "high"]
    assert fig["data"][1]["y"] == [10.0, 12.0, 14.0]
    assert fig["data"][0]["marker"]["color"] == "#1f77b4"


def test_rows_outside_every_group_are_left_out(frame):
    fig = build_compare_figure(frame, "box", "len", GROUPS)
    assert 99.0 not in [v for t in fig["data"] for v in t["y"]]


def test_bar_shows_mean_with_standard_deviation(frame):
    fig = build_compare_figure(frame, "bar", "len", GROUPS)
    (bar,) = fig["data"]
    assert bar["type"] == "bar"
    assert bar["x"] == ["low", "high"]
    assert bar["y"] == [2.0, 12.0]
    assert bar["error_y"]["array"][0] == pytest.approx(math.sqrt(2.0))
    assert bar["error_y"]["array"][1] == pytest.approx(2.0)


def test_count_counts_rows_per_group(frame):
    fig = build_compare_figure(frame, "count", None, GROUPS)
    assert fig["data"][0]["y"] == [2, 3]


def test_first_matching_group_wins(frame):
    overlap = GROUPS + [{"name": "all-b", "column_name": "sp", "values": ["b"], "color": "#000000"}]
    fig = build_compare_figure(frame, "count", None, overlap)
    assert fig["data"][0]["y"] == [2, 3, 0]


def test_sanitize_accepts_only_known_options():
    ok = sanitize_compare_request(
        {"type": "box", "dc_id": "abc", "y_column": "len", "groups": GROUPS, "theme": "dark"}
    )
    assert ok["type"] == "box" and ok["theme"] == "dark" and len(ok["groups"]) == 2


@pytest.mark.parametrize(
    "body",
    [
        {"type": "scatter", "dc_id": "a", "y_column": "len", "groups": GROUPS},
        {"type": "box", "dc_id": "", "y_column": "len", "groups": GROUPS},
        {"type": "box", "dc_id": "a", "y_column": "", "groups": GROUPS},
        {"type": "box", "dc_id": "a", "y_column": "len", "groups": []},
        {"type": "box", "dc_id": "a", "y_column": "len", "groups": GROUPS, "figure": {"data": []}},
        {"type": "box", "dc_id": "a", "y_column": "len", "groups": GROUPS, "code_content": "x"},
        {"type": "box", "dc_id": "a", "y_column": "len", "groups": GROUPS, "component": {}},
    ],
)
def test_sanitize_refuses_free_definitions_and_bad_input(body):
    with pytest.raises(CompareRequestError):
        sanitize_compare_request(body)


def test_count_needs_no_measure():
    ok = sanitize_compare_request({"type": "count", "dc_id": "a", "groups": GROUPS})
    assert ok["y_column"] is None
