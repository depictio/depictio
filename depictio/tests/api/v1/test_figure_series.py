"""Several lines, bar + line on a secondary axis, sunburst / treemap (#1522).

Application statistics without code: submitted and granted applications per
year as two series of one chart, the success rate on a right-hand axis over
the counts, and a two-level ring (continent, then country) built straight from
a table of applications.
"""

import polars as pl
import pytest

from depictio.api.v1.services.figure.aggregate import build_aggregated_figure, plan_aggregation
from depictio.api.v1.services.figure.definitions import (
    ALLOWED_VISUALIZATIONS,
    get_visualization_registry,
)
from depictio.api.v1.services.figure.figure_builder import (
    HIERARCHY_MISSING_LABEL,
    create_figure_from_data,
    normalize_series_kwargs,
    referenced_columns,
)
from depictio.api.v1.services.figure.mantine_templates import ensure_mantine_templates
from depictio.api.v1.services.figure.models import ParameterCategory, ParameterType
from depictio.api.v1.services.figure.parameter_discovery import ParameterInspector


@pytest.fixture(autouse=True)
def _templates():
    ensure_mantine_templates()


#: One row per application.
APPS = pl.DataFrame(
    {
        "year": [2021, 2021, 2021, 2022, 2022, 2023, 2023, 2023],
        "continent": ["Europe", "Europe", "Asia", "Europe", None, "Asia", "Asia", "Europe"],
        "country": ["FR", "DE", "JP", "FR", "XX", "JP", None, "DE"],
        "submitted": [3, 5, 2, 4, 1, 6, 2, 3],
        "granted": [1, 2, 1, 2, 0, 3, 1, 1],
        "amount": [10.0, 20.0, 5.0, None, 1.0, 30.0, 2.0, 8.0],
    }
).with_columns((pl.col("granted") / pl.col("submitted")).alias("rate"))


def _params(func: str) -> dict:
    return {p.name: p for p in ParameterInspector().discover_parameters(func)}


# ---------------------------------------------------------------------------
# Parameter discovery: what the builder offers
# ---------------------------------------------------------------------------


class TestDiscovery:
    @pytest.mark.parametrize("visu", ["line", "scatter", "bar", "area"])
    def test_y_takes_several_columns(self, visu):
        y = _params(visu)["y"]
        assert y.type == ParameterType.MULTI_SELECT
        assert y.category == ParameterCategory.CORE

    @pytest.mark.parametrize("visu", ["box", "violin", "histogram", "ecdf", "strip"])
    def test_y_stays_one_column_elsewhere(self, visu):
        params = _params(visu)
        if "y" in params:
            assert params["y"].type == ParameterType.COLUMN
        assert "y2" not in params

    @pytest.mark.parametrize("visu", ["bar", "line", "scatter"])
    def test_secondary_axis_follows_y(self, visu):
        names = [p.name for p in ParameterInspector().discover_parameters(visu)]
        i = names.index("y")
        assert names[i + 1 : i + 4] == ["y2", "y2_type", "y2_agg"]
        params = _params(visu)
        assert params["y2"].type == ParameterType.COLUMN
        assert params["y2_type"].options == ["line", "scatter", "bar"]
        assert params["y2_agg"].depends_on == ["y2"]

    def test_area_has_no_secondary_axis(self):
        assert "y2" not in _params("area")

    @pytest.mark.parametrize("visu", ["sunburst", "treemap"])
    def test_hierarchies_take_an_ordered_path(self, visu):
        params = _params(visu)
        assert params["path"].type == ParameterType.MULTI_SELECT
        assert params["path"].required
        assert params["values"].type == ParameterType.COLUMN
        assert not params["values"].required
        assert "color" in params
        # px refuses `path` together with these, so the builder no longer offers them.
        assert not {"names", "parents", "ids"} & set(params)

    @pytest.mark.parametrize("visu", ["sunburst", "treemap"])
    def test_hierarchies_are_in_the_builder(self, visu):
        assert visu in ALLOWED_VISUALIZATIONS
        assert visu in get_visualization_registry()


# ---------------------------------------------------------------------------
# Several Y columns
# ---------------------------------------------------------------------------


class TestSeveralY:
    @pytest.mark.parametrize("visu", ["line", "scatter", "bar", "area"])
    def test_one_series_per_column(self, visu):
        fig = create_figure_from_data(APPS, visu, {"x": "year", "y": ["submitted", "granted"]})
        assert [t.name for t in fig.data] == ["submitted", "granted"]

    def test_a_one_column_list_is_that_column(self):
        fig = create_figure_from_data(APPS, "line", {"x": "year", "y": ["submitted"]})
        assert len(fig.data) == 1
        assert list(fig.data[0].y) == APPS["submitted"].to_list()

    def test_color_is_left_out_of_several_columns(self):
        # px would pour both columns into each continent's trace and join them
        # into one line; each column stays its own series instead.
        fig = create_figure_from_data(
            APPS, "line", {"x": "year", "y": ["submitted", "granted"], "color": "continent"}
        )
        assert [t.name for t in fig.data] == ["submitted", "granted"]

    def test_series_take_their_labels(self):
        fig = create_figure_from_data(
            APPS,
            "line",
            {"x": "year", "y": ["submitted", "granted"], "labels": {"submitted": "Applications"}},
        )
        assert [t.name for t in fig.data] == ["Applications", "granted"]
        # The column stays the series' group: what the offline binder reads.
        assert [t.legendgroup for t in fig.data] == ["submitted", "granted"]
        assert fig.layout.yaxis.title.text == "Applications, granted"
        assert not fig.layout.legend.title.text

    def test_normalize_keeps_single_series_kwargs(self):
        kwargs = {"x": "year", "y": "submitted", "color": "continent"}
        assert normalize_series_kwargs(kwargs) == kwargs
        assert normalize_series_kwargs({"y": ["a"], "color": "c"}) == {"y": "a", "color": "c"}
        assert normalize_series_kwargs({"y": ["a", "b"], "color": "c"}) == {"y": ["a", "b"]}

    def test_projection_keeps_every_series_column(self):
        cols = referenced_columns("line", {"x": "year", "y": ["submitted", "granted"]})
        assert cols == {"year", "submitted", "granted"}

    def test_bar_aggregate_sums_each_column(self):
        plan = plan_aggregation("bar", {"x": "year", "y": ["submitted", "granted"]})
        assert plan is not None and plan.y_columns == ["submitted", "granted"]
        fig = build_aggregated_figure(APPS.lazy(), plan)
        assert fig is not None
        by_name = {t.name: dict(zip(t.x, t.y)) for t in fig.data}
        expected = APPS.group_by("year").agg(pl.col("submitted").sum(), pl.col("granted").sum())
        for row in expected.iter_rows(named=True):
            assert by_name["submitted"][row["year"]] == row["submitted"]
            assert by_name["granted"][row["year"]] == row["granted"]

    def test_bar_aggregate_with_one_column_list_is_the_plain_plan(self):
        plan = plan_aggregation("bar", {"x": "year", "y": ["submitted"]})
        assert plan is not None and plan.y == "submitted" and plan.y_columns == []

    @pytest.mark.parametrize("visu", ["box", "histogram", "violin"])
    def test_other_reductions_skip_several_columns(self, visu):
        assert plan_aggregation(visu, {"x": "year", "y": ["submitted", "granted"]}) is None


# ---------------------------------------------------------------------------
# Secondary y axis
# ---------------------------------------------------------------------------


class TestSecondaryAxis:
    def test_bar_with_a_rate_line_on_the_right(self):
        fig = create_figure_from_data(
            APPS,
            "bar",
            {
                "x": "year",
                "y": "submitted",
                "y2": "rate",
                "y2_agg": "mean",
                "labels": '{"rate": "Success rate", "submitted": "Applications"}',
            },
        )
        assert [t.type for t in fig.data] == ["bar", "scatter"]
        line = fig.data[1]
        assert line.yaxis == "y2" and line.mode == "lines"
        assert line.name == "Success rate"
        axis = fig.layout.yaxis2
        assert axis.overlaying == "y" and axis.side == "right"
        assert axis.title.text == "Success rate"
        means = APPS.group_by("year").agg(pl.col("rate").mean()).sort("year")
        assert list(line.x) == means["year"].to_list()
        assert list(line.y) == pytest.approx(means["rate"].to_list())
        # With a second series beside it, the bars get a legend entry too, and
        # the legend leaves the right edge to the new axis's ticks.
        assert fig.data[0].name == "Applications" and fig.data[0].showlegend
        assert fig.layout.legend.orientation == "h"

    def test_raw_rows_without_aggregation(self):
        fig = create_figure_from_data(
            APPS, "line", {"x": "year", "y": "submitted", "y2": "rate", "y2_type": "scatter"}
        )
        dots = fig.data[1]
        assert dots.mode == "markers" and dots.yaxis == "y2"
        assert list(dots.y) == pytest.approx(APPS["rate"].to_list())

    def test_secondary_bars_are_summed_like_a_bar_chart(self):
        fig = create_figure_from_data(
            APPS, "line", {"x": "year", "y": "rate", "y2": "submitted", "y2_type": "bar"}
        )
        bars = fig.data[-1]
        assert bars.type == "bar" and bars.yaxis == "y2"
        totals = APPS.group_by("year").agg(pl.col("submitted").sum()).sort("year")
        assert list(bars.y) == totals["submitted"].to_list()

    def test_several_y_and_a_secondary_axis(self):
        fig = create_figure_from_data(
            APPS,
            "bar",
            {"x": "year", "y": ["submitted", "granted"], "y2": "rate", "y2_agg": "mean"},
        )
        assert [t.yaxis for t in fig.data] == ["y", "y", "y2"]

    def test_next_free_axis_beside_marginals(self):
        fig = create_figure_from_data(
            APPS, "scatter", {"x": "year", "y": "submitted", "y2": "rate", "marginal_x": "box"}
        )
        secondary = fig.data[-1]
        assert secondary.yaxis == "y3" and secondary.xaxis == fig.data[0].xaxis
        assert fig.layout.yaxis3.overlaying == "y"

    @pytest.mark.parametrize(
        "extra",
        [{"orientation": "h"}, {"facet_col": "continent"}],
    )
    def test_skipped_where_a_second_axis_has_no_place(self, extra):
        fig = create_figure_from_data(
            APPS, "bar", {"x": "year", "y": "submitted", "y2": "rate", **extra}
        )
        assert fig.data and not any(t.name == "rate" for t in fig.data)
        layout = fig.layout.to_plotly_json()
        assert not any(v.get("overlaying") for k, v in layout.items() if k.startswith("yaxis"))

    def test_projection_keeps_y2(self):
        kwargs = {"x": "year", "y": "submitted", "y2": "rate"}
        assert referenced_columns("bar", kwargs) == {"year", "submitted", "rate"}

    @pytest.mark.parametrize(
        "extra",
        [
            {"y2_agg": "mean"},
            {"y2_type": "bar"},
            {"y2_type": "scatter"},
            {"y2_agg": "count", "y2_type": "line"},
        ],
    )
    def test_bar_fast_path_draws_the_same_series(self, extra):
        # Bars reduce on the scan (one bar per year, not a stack of rows); the
        # secondary series is reduced there too, to the numbers px would show.
        kwargs = {"x": "year", "y": "submitted", "y2": "rate", **extra}
        plan = plan_aggregation("bar", kwargs)
        assert plan is not None and plan.secondary is not None
        fast = build_aggregated_figure(APPS.lazy(), plan)
        slow = create_figure_from_data(APPS, "bar", kwargs)
        assert fast is not None
        assert [t.yaxis for t in fast.data] == ["y", "y2"]
        assert list(fast.data[0].y) == (
            APPS.group_by("year", maintain_order=True)
            .agg(pl.col("submitted").sum())
            .sort("year")["submitted"]
            .to_list()
        )
        assert list(fast.data[1].x) == list(slow.data[1].x)
        assert list(fast.data[1].y) == pytest.approx(list(slow.data[1].y))
        assert fast.layout.yaxis2.overlaying == "y"

    @pytest.mark.parametrize("visu", ["box", "histogram", "violin"])
    def test_other_fast_paths_leave_a_secondary_axis_to_px(self, visu):
        assert plan_aggregation(visu, {"x": "year", "y": "submitted", "y2": "rate"}) is None

    def test_ignored_on_a_chart_without_one(self):
        fig = create_figure_from_data(APPS, "box", {"x": "year", "y": "submitted", "y2": "rate"})
        assert len(fig.data) == 1 and fig.data[0].type == "box"

    @pytest.mark.parametrize("x", ["year", "continent"])
    @pytest.mark.parametrize("fast", [False, True])
    def test_secondary_bars_sit_beside_the_bars(self, x, fast):
        # plotly.js lays bars out per subplot: a right-hand axis is a subplot of
        # its own, so without a width and offset each secondary bar is drawn
        # full width over the main bar at the same x and hides it.
        kwargs = {"x": x, "y": "submitted", "y2": "granted", "y2_type": "bar"}
        if fast:
            plan = plan_aggregation("bar", kwargs)
            assert plan is not None
            fig = build_aggregated_figure(APPS.lazy(), plan)
        else:
            fig = create_figure_from_data(APPS, "bar", kwargs)
        bars, secondary = fig.data
        assert secondary.yaxis == "y2" and secondary.type == "bar"
        # One year apart, or one category.
        assert bars.width == pytest.approx(0.4) and bars.offset == pytest.approx(-0.4)
        assert secondary.width == pytest.approx(0.4) and secondary.offset == 0

    def test_secondary_bars_beside_stacked_bars(self):
        fig = create_figure_from_data(
            APPS,
            "bar",
            {"x": "year", "y": ["submitted", "granted"], "y2": "amount", "y2_type": "bar"},
        )
        *stacked, secondary = fig.data
        assert len(stacked) == 2 and secondary.yaxis == "y2"
        # Still stacked: an explicit offset does not take a bar out of its stack.
        assert fig.layout.barmode == "relative"
        assert all(t.offset == pytest.approx(-0.4) for t in stacked)
        assert secondary.offset == 0

    def test_secondary_bars_beside_grouped_bars(self):
        fig = create_figure_from_data(
            APPS,
            "bar",
            {
                "x": "year",
                "y": "submitted",
                "color": "continent",
                "barmode": "group",
                "y2": "rate",
                "y2_type": "bar",
                "y2_agg": "mean",
            },
        )
        *grouped, secondary = fig.data
        # One offset group per colour plus the secondary axis's own, all in
        # one alignment group across both subplots.
        groups = {t.alignmentgroup for t in fig.data}
        assert len(groups) == 1
        offsets = [t.offsetgroup for t in fig.data]
        assert len(set(offsets)) == len(offsets) and secondary.offsetgroup == "y2"
        assert all(t.offset is None for t in grouped)

    def test_secondary_bars_on_dates_measure_the_step_in_ms(self):
        days = APPS.with_columns(
            pl.date(pl.col("year"), 1, 1).alias("day"),
        )
        fig = create_figure_from_data(
            days, "bar", {"x": "day", "y": "submitted", "y2": "granted", "y2_type": "bar"}
        )
        step = 365 * 24 * 3600 * 1000  # 2021-01-01 -> 2022-01-01
        assert fig.data[1].width == pytest.approx(0.4 * step)

    @pytest.mark.parametrize("fast", [False, True])
    @pytest.mark.parametrize("extra", [{"y2_type": "bar"}, {"y2_agg": "sum"}, {"y2_agg": "mean"}])
    def test_a_text_column_costs_the_secondary_series_not_the_chart(self, extra, fast):
        # Polars refuses a sum of text: the whole figure used to become an
        # error card for a secondary column picked from the full column list.
        kwargs = {"x": "year", "y": "submitted", "y2": "country", **extra}
        if fast:
            plan = plan_aggregation("bar", kwargs)
            assert plan is not None
            fig = build_aggregated_figure(APPS.lazy(), plan)
        else:
            fig = create_figure_from_data(APPS, "bar", kwargs)
        assert fig is not None
        assert [t.type for t in fig.data] == ["bar"]
        assert not fig.layout.annotations

    def test_a_text_column_can_still_be_counted(self):
        fig = create_figure_from_data(
            APPS, "bar", {"x": "year", "y": "submitted", "y2": "country", "y2_agg": "count"}
        )
        assert [t.yaxis for t in fig.data] == ["y", "y2"]


class TestCatalogPreview:
    """The catalog preview draws a render as a dashboard tile does."""

    @staticmethod
    def _render(visu: str, **dict_kwargs):
        from types import SimpleNamespace

        return SimpleNamespace(
            code=None, visu_type=visu, dict_kwargs=dict_kwargs, reference_lines=[]
        )

    @pytest.mark.parametrize("y2_type", ["line", "bar"])
    def test_one_secondary_series_on_the_bar_fast_path(self, y2_type):
        from depictio.catalog.payload import _figure_payload

        render = self._render(
            "bar", x="year", y="submitted", y2="rate", y2_type=y2_type, y2_agg="mean"
        )
        figure = _figure_payload(APPS, render)["figure"]
        # The aggregated figure carries its secondary series already: adding it
        # again drew it twice, on a y2 and a y3 axis.
        assert [t.get("yaxis") for t in figure["data"]] == ["y", "y2"]
        assert "yaxis3" not in figure["layout"]

    def test_secondary_series_on_the_px_path(self):
        from depictio.catalog.payload import _figure_payload

        render = self._render("line", x="year", y=["submitted", "granted"], y2="rate")
        figure = _figure_payload(APPS, render)["figure"]
        assert [t.get("yaxis") for t in figure["data"]] == ["y", "y", "y2"]

    def test_hierarchy_with_missing_levels(self):
        from depictio.catalog.payload import _figure_payload

        render = self._render("sunburst", path=["continent", "country"])
        figure = _figure_payload(APPS, render)["figure"]
        assert figure["data"][0]["type"] == "sunburst"
        assert HIERARCHY_MISSING_LABEL in figure["data"][0]["labels"]


# ---------------------------------------------------------------------------
# Sunburst / treemap
# ---------------------------------------------------------------------------


class TestHierarchy:
    @pytest.mark.parametrize("visu", ["sunburst", "treemap"])
    def test_two_levels_from_a_plain_table(self, visu):
        fig = create_figure_from_data(
            APPS, visu, {"path": ["continent", "country"], "values": "amount"}
        )
        assert len(fig.data) == 1 and fig.data[0].type == visu
        ids = set(fig.data[0].ids)
        assert {"Europe", "Asia", "Europe/FR", "Asia/JP"} <= ids
        # Missing values keep their rows, under a named segment.
        assert HIERARCHY_MISSING_LABEL in ids
        assert f"Asia/{HIERARCHY_MISSING_LABEL}" in ids

    def test_sizes_by_row_count_without_values(self):
        fig = create_figure_from_data(APPS, "sunburst", {"path": ["continent"]})
        sizes = dict(zip(fig.data[0].ids, fig.data[0].values))
        assert sizes["Europe"] == 4 and sizes["Asia"] == 3

    def test_values_sum_with_nulls_as_zero(self):
        fig = create_figure_from_data(
            APPS, "sunburst", {"path": ["continent", "country"], "values": "amount"}
        )
        sizes = dict(zip(fig.data[0].ids, fig.data[0].values))
        assert sizes["Europe/FR"] == pytest.approx(10.0)
        assert sizes["Europe"] == pytest.approx(38.0)

    def test_leftover_names_parents_ids_are_dropped(self):
        fig = create_figure_from_data(
            APPS,
            "sunburst",
            {"path": ["continent", "country"], "names": "", "parents": "", "ids": ""},
        )
        assert fig.data[0].type == "sunburst"

    def test_projection_reads_the_path(self):
        cols = referenced_columns(
            "sunburst", {"path": ["continent", "country"], "values": "amount"}
        )
        assert cols == {"continent", "country", "amount"}

    @pytest.mark.parametrize("visu", ["sunburst", "treemap"])
    def test_not_on_the_aggregation_fast_path(self, visu):
        assert plan_aggregation(visu, {"path": ["continent", "country"]}) is None
