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
        assert line.yaxis == "y2" and line.mode.startswith("lines")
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
        # Drawn first, under the line (`TestSeriesLook`).
        bars = fig.data[0]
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


# ---------------------------------------------------------------------------
# The default look (styling the author did not set)
# ---------------------------------------------------------------------------

#: One row per year: the counts are in the thousands, the rate a fraction.
YEARLY = pl.DataFrame(
    {
        "year": [2019, 2020, 2021, 2022, 2023],
        "europe": [3100, 3200, 3350, 3700, 3850],
        "asia": [950, 1010, 980, 1150, 1270],
        "africa": [160, 170, 175, 190, 210],
        "applications": [5200, 5450, 5500, 6100, 6500],
        "success_rate": [0.144, 0.150, 0.154, 0.151, 0.149],
    }
)


def _palette(theme: str = "light") -> list[str]:
    from depictio.models import palettes

    return palettes.categorical(None, theme)


def _colour(trace) -> str:
    return (trace.marker.color if trace.type == "bar" else trace.line.color).upper()


class TestSeriesLook:
    def test_several_lines(self):
        fig = create_figure_from_data(
            YEARLY, "line", {"x": "year", "y": ["europe", "asia", "africa"]}
        )
        # The theme's categorical palette, in order.
        assert [_colour(t) for t in fig.data] == [c.upper() for c in _palette()[:3]]
        for trace in fig.data:
            assert trace.line.width == pytest.approx(2.5)
            assert trace.line.shape in (None, "linear")
            # Five points: a dot on each, ringed in the surface colour.
            assert trace.mode == "lines+markers"
            assert trace.marker.line.width
        assert fig.layout.hovermode == "x unified"
        assert fig.data[0].hovertemplate.startswith("%{fullData.name}")
        legend = fig.layout.legend
        assert legend.orientation == "h" and legend.yanchor == "bottom" and legend.y > 1
        assert not legend.title.text
        # Light grid on y only, thousands in full, one tick per year.
        assert fig.layout.yaxis.gridcolor and fig.layout.xaxis.showgrid is False
        assert fig.layout.yaxis.tickformat == ","
        assert fig.layout.xaxis.dtick == 1

    def test_dark_theme_takes_the_dark_palette(self):
        fig = create_figure_from_data(
            YEARLY, "line", {"x": "year", "y": ["europe", "asia"]}, theme="dark"
        )
        assert [_colour(t) for t in fig.data] == [c.upper() for c in _palette("dark")[:2]]

    @pytest.mark.parametrize("fast", [False, True])
    def test_bars_and_a_rate_line_on_the_right(self, fast):
        kwargs = {"x": "year", "y": "applications", "y2": "success_rate"}
        if fast:
            plan = plan_aggregation("bar", kwargs)
            assert plan is not None
            fig = build_aggregated_figure(YEARLY.lazy(), plan)
        else:
            fig = create_figure_from_data(YEARLY, "bar", kwargs)
        bars, line = fig.data
        # Bars first and under the line, see-through; the line takes the next colour.
        assert bars.type == "bar" and line.type == "scatter"
        # The right-hand axis is drawn on top already: no zorder, which would
        # stop plotly.js drawing the axis lines.
        assert bars.zorder is None and line.zorder is None
        assert 0 < bars.marker.opacity < 1
        palette = [c.upper() for c in _palette()]
        assert _colour(bars) == palette[0] and _colour(line) == palette[1]
        # Both axes titled after their columns; the right one has no grid of its own.
        assert fig.layout.yaxis.title.text == "applications"
        assert fig.layout.yaxis2.title.text == "success_rate"
        assert fig.layout.yaxis2.showgrid is False
        assert fig.layout.yaxis.tickformat == ","
        assert fig.layout.yaxis2.tickformat.endswith("%")
        assert fig.layout.yaxis2.hoverformat == ".1%"
        assert fig.layout.hovermode == "x unified"
        assert fig.layout.legend.orientation == "h" and fig.layout.legend.y > 1

    def test_a_line_on_the_left_is_drawn_over_bars_on_the_right(self):
        # plotly.js draws an overlaying axis's traces over the main one's: the
        # line disappeared behind the bars. Bars first, the line above them.
        fig = create_figure_from_data(
            YEARLY,
            "line",
            {"x": "year", "y": "success_rate", "y2": "applications", "y2_type": "bar"},
        )
        assert [t.type for t in fig.data] == ["bar", "scatter"]
        bars, line = fig.data
        assert bars.yaxis == "y2" and line.yaxis in (None, "y")
        assert line.zorder > bars.zorder
        # Colours keep the series order, not the drawing order.
        palette = [c.upper() for c in _palette()]
        assert _colour(line) == palette[0] and _colour(bars) == palette[1]

    def test_lines_coloured_by_a_column(self):
        long = YEARLY.unpivot(
            index="year", on=["europe", "asia"], variable_name="continent", value_name="apps"
        )
        fig = create_figure_from_data(
            long, "line", {"x": "year", "y": "apps", "color": "continent"}
        )
        assert fig.layout.hovermode == "x unified"
        assert fig.layout.legend.orientation == "h"
        # The legend names the column the colours stand for.
        assert fig.layout.legend.title.text == "continent"

    def test_author_choices_win(self):
        fig = create_figure_from_data(
            YEARLY,
            "line",
            {
                "x": "year",
                "y": ["europe", "asia"],
                "color_discrete_sequence": ["#111111", "#222222"],
                "markers": False,
                "line_shape": "spline",
                "hover_data": ["applications"],
            },
        )
        assert [_colour(t) for t in fig.data] == ["#111111", "#222222"]
        assert all(t.mode == "lines" for t in fig.data)
        assert all(t.line.shape == "spline" for t in fig.data)
        assert "applications" in fig.data[0].hovertemplate

    def test_a_pinned_colour_names_the_secondary_series(self):
        """The success rate keeps one colour whatever the tile draws before it."""
        for y in ("applications", ["applications", "europe"]):
            fig = create_figure_from_data(
                YEARLY,
                "bar",
                {
                    "x": "year",
                    "y": y,
                    "y2": "success_rate",
                    "y2_type": "line",
                    "color_discrete_map": {"success_rate": "#F49E17", "europe": "#3B6FB6"},
                },
            )
            line = next(t for t in fig.data if t.yaxis == "y2")
            assert _colour(line).upper() == "#F49E17"

    def test_a_pinned_colour_names_a_single_series(self):
        for visu in ("bar", "line"):
            fig = create_figure_from_data(
                YEARLY,
                visu,
                {
                    "x": "year",
                    "y": "applications",
                    "y2": "success_rate",
                    "y2_type": "line",
                    "color_discrete_map": {"applications": "#18974C", "success_rate": "#F49E17"},
                },
            )
            first = next(t for t in fig.data if t.yaxis in (None, "y"))
            assert _colour(first) == "#18974C"

    def test_a_pinned_colour_may_be_stored_as_json(self):
        fig = create_figure_from_data(
            YEARLY,
            "bar",
            {
                "x": "year",
                "y": "applications",
                "y2": "success_rate",
                "y2_type": "line",
                "color_discrete_map": '{"success_rate": "#D41645"}',
            },
        )
        line = next(t for t in fig.data if t.yaxis == "y2")
        assert _colour(line).upper() == "#D41645"

    def test_a_title_sits_above_the_legend_row(self):
        fig = create_figure_from_data(
            YEARLY,
            "bar",
            {"x": "year", "y": "applications", "y2": "success_rate", "title": "Applications"},
        )
        title = fig.layout.title
        assert title.yref == "container" and title.y == 1 and title.yanchor == "top"
        assert fig.layout.margin.t >= 80

    def test_no_value_labels_on_bars_under_a_line(self):
        import json

        from depictio.api.v1.services.figure.annotations import apply_annotations

        fig = create_figure_from_data(
            YEARLY, "bar", {"x": "year", "y": "applications", "y2": "success_rate"}
        )
        marked = apply_annotations(
            json.loads(fig.to_json()), None, figure_style="default", theme="light"
        )
        assert not any(t.get("texttemplate") for t in marked["data"])
        plain = create_figure_from_data(YEARLY, "bar", {"x": "year", "y": "applications"})
        marked = apply_annotations(
            json.loads(plain.to_json()), None, figure_style="default", theme="light"
        )
        assert marked["data"][0].get("texttemplate")

    def test_a_single_series_keeps_its_look(self):
        fig = create_figure_from_data(YEARLY, "line", {"x": "year", "y": "europe"})
        assert fig.layout.hovermode is None and fig.layout.legend.orientation is None

    def test_number_formats(self):
        from depictio.api.v1.services.figure.figure_builder import axis_number_format

        assert axis_number_format([[0.12, 0.18]]) == (".0%", ".1%")
        assert axis_number_format([[0.144, 0.154]]) == (".1%", ".1%")
        assert axis_number_format([[1200, 5300]]) == (",", ",.2~f")
        assert axis_number_format([[12000, 53000]]) == ("~s", ",.2~f")
        assert axis_number_format([[600, 700], [500, 400]], stacked=True)[0] == ","
        # Small numbers keep plotly's ticks (`~s` would write 0.5 as 500m), and
        # whole numbers in [0, 1] are no rate.
        assert axis_number_format([[1.5, 12.25]]) is None
        assert axis_number_format([[0, 1, 1]]) is None


class TestAxesWearTheirSeries:
    """With two y axes, each one shows which series it measures."""

    @staticmethod
    def _contrast(ink: str, theme: str) -> float:
        from depictio.models import palettes
        from depictio.models.palettes.ui_hues import contrast

        return contrast(ink, palettes.chrome(theme)["surface"])

    @pytest.mark.parametrize("theme", ["light", "dark"])
    @pytest.mark.parametrize("fast", [False, True])
    def test_one_series_per_axis(self, theme, fast):
        from depictio.api.v1.services.figure.figure_builder import (
            AXIS_TEXT_CONTRAST,
            series_text_colour,
        )
        from depictio.models.palettes.ui_hues import hex_to_oklch

        kwargs = {"x": "year", "y": "applications", "y2": "success_rate"}
        if fast:
            plan = plan_aggregation("bar", kwargs)
            assert plan is not None
            fig = build_aggregated_figure(YEARLY.lazy(), plan, theme=theme)
        else:
            fig = create_figure_from_data(YEARLY, "bar", kwargs, theme=theme)
        bars, line = fig.data
        for axis, trace in ((fig.layout.yaxis, bars), (fig.layout.yaxis2, line)):
            ink = series_text_colour(_colour(trace), theme)
            assert axis.title.font.color == ink
            assert axis.tickfont.color == ink
            assert axis.linecolor == ink and axis.showline is True
            # The series' hue, readable as text on the page.
            assert self._contrast(ink, theme) >= AXIS_TEXT_CONTRAST
            assert hex_to_oklch(ink)[2] == pytest.approx(hex_to_oklch(_colour(trace))[2], abs=6)

    def test_several_series_on_one_axis_are_named_in_its_title(self):
        fig = create_figure_from_data(
            YEARLY,
            "bar",
            {"x": "year", "y": ["applications", "europe"], "y2": "success_rate"},
        )
        main = fig.layout.yaxis
        # No one series owns the ticks: they stay in the theme's ink.
        assert main.tickfont.color is None and main.linecolor is None
        title = main.title.text
        assert "applications" in title and "europe" in title and " · " in title
        assert title.count("<span style='color:#") == 2
        # The right-hand axis still wears its single series.
        assert fig.layout.yaxis2.tickfont.color is not None

    @pytest.mark.parametrize("theme", ["light", "dark"])
    @pytest.mark.parametrize("style", [None, "default", "minimal"])
    def test_a_title_naming_several_series_reads(self, theme, style):
        import json
        import re

        from depictio.api.v1.services.figure.figure_builder import AXIS_TEXT_CONTRAST
        from depictio.api.v1.services.figure.style_presets import apply_figure_style
        from depictio.models import palettes

        fig = create_figure_from_data(
            YEARLY,
            "bar",
            {"x": "year", "y": ["applications", "europe"], "y2": "success_rate"},
            theme=theme,
        )
        figure = json.loads(fig.to_json())
        if style:
            figure = apply_figure_style(figure, style, theme=theme)
        title = figure["layout"]["yaxis"]["title"]
        # The text between the names is title ink, not the faint tick grey.
        base = title["font"]["color"]
        assert base == palettes.chrome(theme)["text"]
        assert base != palettes.chrome(theme)["muted"]
        names = re.findall(r"<span style='color:(#[0-9A-Fa-f]{6})'>", title["text"])
        assert len(names) == 2
        for ink in [base, *names]:
            assert self._contrast(ink, theme) >= AXIS_TEXT_CONTRAST

    def test_one_axis_keeps_the_theme_ink(self):
        fig = create_figure_from_data(YEARLY, "line", {"x": "year", "y": ["europe", "asia"]})
        assert fig.layout.yaxis.tickfont.color is None
        assert fig.layout.yaxis.title.font.color is None

    def test_a_rate_on_the_right_starts_at_zero(self):
        fig = create_figure_from_data(
            YEARLY, "bar", {"x": "year", "y": "applications", "y2": "success_rate"}
        )
        assert fig.layout.yaxis2.rangemode == "tozero"

    @pytest.mark.parametrize("style", ["default", "minimal"])
    def test_figure_styles_keep_the_series_ink(self, style):
        import json

        from depictio.api.v1.services.figure.style_presets import apply_figure_style

        fig = create_figure_from_data(
            YEARLY, "bar", {"x": "year", "y": "applications", "y2": "success_rate"}
        )
        ink = fig.layout.yaxis2.tickfont.color
        styled = apply_figure_style(json.loads(fig.to_json()), style)
        y2 = styled["layout"]["yaxis2"]
        assert y2["tickfont"]["color"] == ink
        assert y2["title"]["font"]["color"] == ink

    def test_a_named_axis_title_is_kept(self):
        fig = create_figure_from_data(
            YEARLY,
            "bar",
            {
                "x": "year",
                "y": ["applications", "europe"],
                "y2": "success_rate",
                "labels": {"value": "Count"},
            },
        )
        assert fig.layout.yaxis.title.text == "Count"


class TestHierarchyLook:
    @pytest.mark.parametrize("visu", ["sunburst", "treemap"])
    @pytest.mark.parametrize("theme", ["light", "dark"])
    def test_one_palette_colour_per_branch(self, visu, theme):
        fig = create_figure_from_data(
            APPS,
            visu,
            {"path": ["continent", "country"], "values": "amount"},
            theme=theme,
        )
        trace = fig.data[0]
        colours = dict(zip(trace.ids, trace.marker.colors))
        palette = [c.upper() for c in _palette(theme)]
        # Branches in the order of their names, every level below a tint of it.
        assert colours["Asia"].upper() == palette[0]
        assert colours["Europe"].upper() == palette[1]
        assert colours["Europe/FR"].upper() not in palette
        # A missing level is a remainder: grey, not a palette colour.
        assert colours[HIERARCHY_MISSING_LABEL].upper() not in palette
        assert len(trace.insidetextfont.color) == len(trace.ids)
        assert trace.marker.line.width and trace.marker.line.color
        assert "%{percentRoot" in trace.hovertemplate and "amount" in trace.hovertemplate
        assert fig.layout.uniformtext.mode == "hide"

    @pytest.mark.parametrize("visu, top", [("sunburst", 8), ("treemap", 0)])
    def test_no_axis_margins_around_a_figure_without_axes(self, visu, top):
        """No band between the tile header and the plot: the header names the
        figure. A treemap's root is padded like a branch header (plotly's
        ``marker.pad.t``), so it needs no top margin of its own."""
        kwargs = {"path": ["continent", "country"], "values": "amount"}
        margin = create_figure_from_data(APPS, visu, kwargs).layout.margin
        assert (margin.l, margin.r, margin.t, margin.b) == (8, 8, top, 8)

    def test_treemap_hides_the_path_bar(self):
        """Drawn in the top margin once zoomed in, it needed one that stood
        empty over the tiles; a zoomed branch's own header zooms back out."""
        fig = create_figure_from_data(
            APPS, "treemap", {"path": ["continent", "country"], "values": "amount"}
        )
        assert fig.data[0].pathbar.visible is False

    def test_a_treemap_showing_its_path_bar_keeps_the_top_margin(self):
        import plotly.graph_objects as go

        from depictio.api.v1.services.figure.figure_builder import default_margin

        assert default_margin(go.Figure(go.Treemap(pathbar={"visible": True})))["t"] == 8

    @pytest.mark.parametrize("trace", ["Pie", "Icicle", "Funnelarea", "Treemap", "Sunburst"])
    def test_every_axis_free_kind_gets_the_tight_margins(self, trace):
        import plotly.graph_objects as go

        from depictio.api.v1.services.figure.figure_builder import default_margin

        fig = go.Figure(getattr(go, trace)())
        assert default_margin(fig) == {"l": 8, "r": 8, "t": 8, "b": 8}
        fig.add_trace(go.Scatter())
        assert default_margin(fig)["b"] == 40

    def test_a_titled_treemap_keeps_room_for_its_title(self):
        fig = create_figure_from_data(
            APPS,
            "treemap",
            {"path": ["continent", "country"], "values": "amount", "title": "Funding"},
        )
        assert fig.layout.margin.b == 8 and fig.layout.margin.t >= 40

    def test_a_chart_with_axes_keeps_the_axis_margins(self):
        fig = create_figure_from_data(APPS, "bar", {"x": "year", "y": "submitted"})
        assert fig.layout.margin.b == 40 and fig.layout.margin.l == 50

    def test_treemap_shows_the_value(self):
        fig = create_figure_from_data(
            APPS, "treemap", {"path": ["continent", "country"], "values": "amount"}
        )
        assert all("%{value" in t for t in fig.data[0].texttemplate)

    @pytest.mark.parametrize("visu", ["sunburst", "treemap"])
    def test_a_branch_and_a_leaf_are_labelled_apart(self, visu):
        """A branch carries its total on one line (treemap header) or its share
        (sunburst ring); a leaf its name over its value. Both show the value."""
        fig = create_figure_from_data(
            APPS, visu, {"path": ["continent", "country"], "values": "amount"}
        )
        trace = fig.data[0]
        templates = dict(zip(trace.ids, trace.texttemplate))
        branch, leaf = templates["Europe"], templates["Europe/FR"]
        assert branch != leaf
        assert "%{value" in branch and "%{value" in leaf
        assert "<br>" in leaf
        if visu == "sunburst":
            assert "%{percentRoot" in branch

    def test_below_maxdepth_a_node_is_labelled_as_a_leaf(self):
        """With ``maxdepth`` the outer ring shown is drawn as leaves, though its
        nodes have children further down."""
        fig = create_figure_from_data(
            APPS,
            "sunburst",
            {"path": ["continent", "country", "year"], "values": "amount", "maxdepth": 2},
        )
        trace = fig.data[0]
        templates = dict(zip(trace.ids, trace.texttemplate))
        assert templates["Europe/FR"] != templates["Europe"]

    def test_treemap_tiles_are_rounded_and_centred(self):
        fig = create_figure_from_data(
            APPS, "treemap", {"path": ["continent", "country"], "values": "amount"}
        )
        trace = fig.data[0]
        assert trace.marker.cornerradius and trace.marker.cornerradius > 0
        assert trace.textposition == "middle center"

    def test_a_colour_column_keeps_px_colours(self):
        fig = create_figure_from_data(
            APPS, "sunburst", {"path": ["continent", "country"], "color": "continent"}
        )
        assert "continent" in fig.data[0].hovertemplate

    def test_dashboard_colours_follow_the_first_level(self):
        from depictio.api.v1.services.figure.figure_builder import merge_category_colors

        kwargs = merge_category_colors(
            {"continent": {"Europe": "#123456"}},
            {"path": ["continent", "country"]},
        )
        fig = create_figure_from_data(APPS, "sunburst", kwargs)
        colours = dict(zip(fig.data[0].ids, fig.data[0].marker.colors))
        assert colours["Europe"] == "#123456"


class TestColourOverridesWithSeveralY:
    def test_several_y_columns_take_no_colour_override(self):
        from depictio.api.v1.services.figure.figure_builder import draws_series_per_column

        assert draws_series_per_column({"y": ["submitted", "granted"]})
        assert not draws_series_per_column({"y": ["submitted"]})
        assert not draws_series_per_column({"y": "submitted"})
