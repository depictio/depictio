"""``map_type: choropleth_country``: a world map from country codes or names.

Plotly ships the geometry (``geo`` subplot, ``locationmode="ISO-3"``), so there
is no GeoJSON. Locations are resolved to ISO3 server-side so the values that
match no country can be listed instead of silently disappearing.
"""

from __future__ import annotations

import pandas as pd
import pytest

from depictio.api.v1.services.map.countries import resolve_locations, to_iso3
from depictio.api.v1.services.map.render import render_map


def _trigger(**overrides) -> dict:
    return {"map_type": "choropleth_country", "locations_column": "country", **overrides}


def _trace(fig):
    (trace,) = _fills(fig)
    return trace


def _fills(fig):
    """The traces that colour countries (not the label or "No data" ones)."""
    return [t for t in fig.data if t.type == "choropleth"]


def _category(name: str) -> str:
    """A legend chip's category, without its " · N" count."""
    return name.rsplit(" · ", 1)[0]


class TestCountryMatching:
    @pytest.mark.parametrize(
        ("value", "mode", "expected"),
        [
            ("FRA", "iso3", "FRA"),
            (" fra ", "iso3", "FRA"),
            ("FR", "iso2", "FRA"),
            ("gb", "iso2", "GBR"),
            ("France", "country_names", "FRA"),
            ("united states of america", "country_names", "USA"),
            ("UK", "country_names", "GBR"),
            ("Viet Nam", "country_names", "VNM"),
            ("Côte d'Ivoire", "country_names", "CIV"),
            ("Türkiye", "country_names", "TUR"),
            ("Korea, Republic of", "country_names", "KOR"),
            ("Bosnia & Herzegovina", "country_names", "BIH"),
        ],
    )
    def test_matches(self, value: str, mode: str, expected: str):
        assert to_iso3(value, mode) == expected

    @pytest.mark.parametrize(
        ("value", "mode"),
        [
            ("France", "iso3"),  # a name is not a code
            ("FRA", "iso2"),
            ("FR", "country_names"),  # a code is not a name
            ("Atlantis", "country_names"),
            ("ZZZ", "iso3"),
        ],
    )
    def test_no_match(self, value: str, mode: str):
        assert to_iso3(value, mode) is None

    def test_resolve_lists_each_unmatched_value_once_and_skips_blanks(self):
        iso3, unmatched = resolve_locations(
            ["France", "Atlantis", "", None, "Atlantis", "Narnia", float("nan")],
            "country_names",
        )
        assert iso3 == ["FRA", None, None, None, None, None, None]
        assert unmatched == ["Atlantis", "Narnia"]

    def test_embedded_tables_are_consistent(self):
        from depictio.api.v1.services.map.countries import _BY_NAME, _ISO2, _NAMES

        assert len(_NAMES) >= 240
        assert set(_ISO2.values()) == set(_NAMES)
        assert set(_BY_NAME.values()) <= set(_NAMES)


class TestCountryRender:
    def test_iso3_without_value_column_counts_rows_per_country(self):
        df = pd.DataFrame({"country": ["FRA", "FRA", "DEU", "ESP", "FRA"]})
        fig, info = render_map(df, _trigger())
        trace = _trace(fig)
        assert trace.type == "choropleth"
        assert trace.locationmode == "ISO-3"
        by_code = dict(zip(trace.locations, trace.z, strict=True))
        assert by_code == {"FRA": 3, "DEU": 1, "ESP": 1}
        assert info["displayed_count"] == 5 and info["total_count"] == 5
        assert info["unmatched_locations"] == [] and info["unmatched_total"] == 0
        # A geo figure frames itself: nothing for the viewer to fit as tiles.
        assert info["fit"] is None and info["center"] is None and info["zoom"] is None
        assert fig.layout.geo.projection.type == "robinson"
        # Countries the data never mentions stay visible as outlines, and the
        # figure draws no tile subplot at all.
        assert fig.layout.geo.showcountries is True
        assert not fig.layout.map.zoom

    def test_country_names_in_any_spelling_aggregate_together(self):
        df = pd.DataFrame(
            {"country": ["France", "FRANCE", "france", "Germany"], "n": [1, 2, 3, 10]}
        )
        fig, _ = render_map(
            df,
            _trigger(location_mode="country_names", color_column="n", choropleth_aggregation="sum"),
        )
        by_code = dict(zip(_trace(fig).locations, _trace(fig).z, strict=True))
        assert by_code == {"FRA": 6, "DEU": 10}

    def test_iso2_is_mapped_to_iso3(self):
        df = pd.DataFrame({"country": ["FR", "DE", "FR"]})
        fig, _ = render_map(df, _trigger(location_mode="iso2"))
        assert set(_trace(fig).locations) == {"FRA", "DEU"}

    @pytest.mark.parametrize(
        ("aggregation", "expected"),
        [("sum", 30.0), ("mean", 15.0), ("min", 10.0), ("max", 20.0), ("count", 2)],
    )
    def test_aggregations(self, aggregation: str, expected: float):
        df = pd.DataFrame({"country": ["ITA", "ITA", "SWE"], "v": [10.0, 20.0, 5.0]})
        fig, _ = render_map(df, _trigger(color_column="v", choropleth_aggregation=aggregation))
        by_code = dict(zip(_trace(fig).locations, _trace(fig).z, strict=True))
        assert by_code["ITA"] == expected

    def test_unmatched_values_are_reported_and_counted_out(self):
        df = pd.DataFrame({"country": ["France", "Atlantis", "Atlantis", "Narnia", None, "Peru"]})
        fig, info = render_map(df, _trigger(location_mode="country_names"))
        assert set(_trace(fig).locations) == {"FRA", "PER"}
        assert info["unmatched_locations"] == ["Atlantis", "Narnia"]
        assert info["unmatched_total"] == 2
        assert info["displayed_count"] == 2  # matched rows only; the total keeps all 6
        assert info["total_count"] == 6

    def test_a_wrong_mode_matches_nothing_and_says_so(self):
        df = pd.DataFrame({"country": ["France", "Spain"]})
        fig, info = render_map(df, _trigger(location_mode="iso3"))
        assert info["displayed_count"] == 0
        assert info["unmatched_locations"] == ["France", "Spain"]
        assert "No country matched" in fig.layout.annotations[0].text

    def test_missing_column_does_not_raise(self):
        fig, info = render_map(pd.DataFrame({"x": [1]}), _trigger())
        assert "not found" in fig.layout.annotations[0].text
        assert info["displayed_count"] == 0

    def test_the_authors_own_country_and_iso3_columns_survive(self):
        df = pd.DataFrame({"country": ["FRA"], "iso3": ["x"], "v": [4]})
        fig, _ = render_map(df, _trigger(color_column="v", choropleth_aggregation="sum"))
        assert list(_trace(fig).locations) == ["FRA"]

    def test_unaggregated_value_column_is_drawn_as_is(self):
        df = pd.DataFrame({"country": ["FRA", "DEU"], "rate": [0.2, 0.4]})
        fig, _ = render_map(df, _trigger(color_column="rate"))
        assert list(_trace(fig).z) == [0.2, 0.4]

    def test_theme_and_title(self):
        df = pd.DataFrame({"country": ["FRA"]})
        fig, _ = render_map(df, _trigger(title="Applicants"), theme="dark")
        assert fig.layout.title.text == "Applicants"
        assert fig.layout.paper_bgcolor == "rgba(0,0,0,0)"
        assert fig.layout.template.layout.font.color is not None


class TestCountriesTooSmallToDraw:
    """A valid code with no shape on the world outline (Gibraltar, Tuvalu...).

    Country maps draw on Plotly's 1:50m world file (235 countries: Malta,
    Singapore and Luxembourg have a shape there, not at 1:110m); the rest of
    ISO 3166-1 matches but is never drawn, and Plotly says nothing. The renderer
    lists those values beside the unmatched ones so the tile does not pass for
    complete.
    """

    def test_matched_but_undrawn_values_are_reported(self):
        df = pd.DataFrame({"country": ["Gibraltar", "France", "Tuvalu", "Gibraltar", "Atlantis"]})
        _, info = render_map(df, _trigger(location_mode="country_names"))
        assert info["unmatched_locations"] == ["Atlantis"]
        assert info["undrawn_locations"] == ["Gibraltar", "Tuvalu"]
        assert info["undrawn_total"] == 2

    def test_small_countries_have_a_shape_at_50m(self):
        df = pd.DataFrame({"country": ["MLT", "SGP", "LUX", "AND", "BHR"]})
        fig, info = render_map(df, _trigger())
        assert info["undrawn_locations"] == [] and info["undrawn_total"] == 0
        assert fig.layout.geo.resolution == 50

    def test_nothing_undrawn_when_every_country_has_a_shape(self):
        df = pd.DataFrame({"country": ["FRA", "DEU"]})
        _, info = render_map(df, _trigger())
        assert info["undrawn_locations"] == [] and info["undrawn_total"] == 0

    def test_only_undrawn_countries_are_listed_not_hidden(self):
        df = pd.DataFrame({"country": ["GIB", "TUV", "gib"]})
        _, info = render_map(df, _trigger())
        assert info["undrawn_locations"] == ["GIB", "TUV", "gib"]
        assert info["unmatched_total"] == 0

    def test_drawn_ids_match_plotly_outline(self):
        """``WORLD_OUTLINE_ISO3`` is the outline the viewer bundles, id for id."""
        import json
        from pathlib import Path

        from depictio.api.v1.services.map.countries import (
            _NAMES,
            GEO_RESOLUTION,
            WORLD_OUTLINE_ISO3,
        )

        assert WORLD_OUTLINE_ISO3 <= set(_NAMES)
        root = Path(__file__).resolve().parents[4]
        found = sorted((root / "node_modules" / ".pnpm").glob("plotly.js@*/node_modules/plotly.js"))
        name = f"world_{GEO_RESOLUTION}m.json"
        topo = [p / "dist" / "topojson" / name for p in found]
        topo = [p for p in topo if p.exists()]
        if not topo:
            pytest.skip("plotly.js is not installed (pnpm install)")
        data = json.loads(topo[-1].read_text())
        ids = {g.get("id") for g in data["objects"]["countries"]["geometries"]} - {None}
        assert ids == WORLD_OUTLINE_ISO3

    def test_the_viewer_bundles_the_outline_the_server_draws_on(self):
        """``geoAssets.ts`` must load the file ``geo.resolution`` asks for, or the
        viewer goes to a CDN its CSP blocks (and an offline bundle has none)."""
        from pathlib import Path

        from depictio.api.v1.services.map.countries import GEO_RESOLUTION

        root = Path(__file__).resolve().parents[4]
        assets = root / "packages/depictio-react-core/src/components/map/geoAssets.ts"
        assert f"topojson/world_{GEO_RESOLUTION}m.json" in assets.read_text()


def _grants() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "country": ["FRA", "FRA", "FRA", "DEU", "DEU", "ITA", "ITA", "ESP"],
            "field": ["Life", "Life", "Physics", "Physics", "Social", "Social", "Life", None],
            "amount": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0],
        }
    )


class TestModeAggregation:
    def test_most_frequent_value_per_country(self):
        from depictio.api.v1.services.map.render import _aggregate_by_location

        out, col = _aggregate_by_location(_grants(), "country", "field", "mode")
        assert col == "field"
        assert dict(zip(out["country"], out["field"], strict=True)) == {
            "FRA": "Life",
            "DEU": "Physics",  # tie Physics / Social: first alphabetically
            "ITA": "Life",  # tie Social / Life, whatever the row order
        }

    def test_ties_do_not_depend_on_row_order(self):
        from depictio.api.v1.services.map.render import _aggregate_by_location

        df = _grants()
        a, _ = _aggregate_by_location(df, "country", "field", "mode")
        b, _ = _aggregate_by_location(df.iloc[::-1], "country", "field", "mode")
        assert a.sort_values("country").values.tolist() == b.sort_values("country").values.tolist()

    def test_a_country_with_only_nulls_has_no_category(self):
        from depictio.api.v1.services.map.render import _aggregate_by_location

        out, _ = _aggregate_by_location(_grants(), "country", "field", "mode")
        assert "ESP" not in set(out["country"])

    def test_mode_without_value_column_leaves_the_frame(self):
        from depictio.api.v1.services.map.render import _aggregate_by_location

        df = _grants()
        out, col = _aggregate_by_location(df, "country", None, "mode")
        assert out is df and col is None


class TestQualitativeMap:
    def test_categories_are_discrete_traces_in_the_palette(self):
        from depictio.models import palettes

        fig, info = render_map(
            _grants(), _trigger(color_column="field", choropleth_aggregation="mode")
        )
        assert info["value_kind"] == "qualitative"
        names = [t.name for t in _fills(fig)]
        assert names == ["Life · 2", "Physics · 1"]
        slots = palettes.categorical(None, "light")
        assert [t.colorscale[0][1] for t in _fills(fig)] == slots[:2]
        assert info["color_discrete_map"] == {"Life": slots[0], "Physics": slots[1]}
        assert fig.layout.legend.orientation == "h"

    def test_text_column_defaults_to_mode(self):
        fig, info = render_map(_grants(), _trigger(color_column="field"))
        assert info["value_kind"] == "qualitative"
        assert {_category(t.name) for t in _fills(fig)} == {"Life", "Physics"}

    def test_dark_theme_takes_the_dark_slots(self):
        from depictio.models import palettes

        _, info = render_map(
            _grants(), _trigger(color_column="field", choropleth_aggregation="mode"), theme="dark"
        )
        assert info["color_discrete_map"]["Life"] == palettes.categorical(None, "dark")[0]

    def test_pinned_colours_win(self):
        _, info = render_map(
            _grants(),
            _trigger(
                color_column="field",
                choropleth_aggregation="mode",
                color_discrete_map={"Physics": "#123456"},
            ),
        )
        assert info["color_discrete_map"]["Physics"] == "#123456"

    def test_dashboard_category_colours_apply(self):
        _, info = render_map(
            _grants(),
            _trigger(color_column="field", choropleth_aggregation="mode"),
            category_colors={"field": {"Life": "#ABCDEF"}},
        )
        assert info["color_discrete_map"]["Life"] == "#ABCDEF"

    def test_values_past_the_palette_fold_into_other(self):
        from depictio.models import palettes

        codes = ["FRA", "DEU", "ITA", "ESP", "PRT", "NLD", "BEL", "AUT", "CHE", "POL"]
        df = pd.DataFrame({"country": codes, "cat": [f"c{i:02d}" for i in range(len(codes))]})
        fig, info = render_map(df, _trigger(color_column="cat", choropleth_aggregation="mode"))
        names = [_category(t.name) for t in _fills(fig)]
        assert names[-1] == "Other" and len(names) == palettes.load()["slots"] + 1
        assert info["color_discrete_map"]["Other"] == palettes.semantic("other", "light")
        # The tooltip still names the country's own value.
        other = _fills(fig)[-1]
        assert {row[0] for row in other.customdata} == {"c08", "c09"}


class TestQuantitativeStyle:
    def test_default_scale_is_the_palette_sequential_without_its_page_stop(self):
        from depictio.models import palettes

        fig, info = render_map(
            _grants(), _trigger(color_column="amount", choropleth_aggregation="sum")
        )
        assert info["value_kind"] == "quantitative"
        ramp = palettes.sequential(None, "light")
        scale = [c for _, c in fig.layout.coloraxis.colorscale]
        assert scale[0] == ramp[1] and scale[-1] == ramp[-1]
        bar = fig.layout.coloraxis.colorbar
        assert bar.thickness == 10 and bar.title.text == "Total amount"

    def test_single_hue_scale_is_trimmed_and_flipped_in_dark(self):
        light, _ = render_map(
            _grants(), _trigger(color_column="amount", color_continuous_scale="Blues")
        )
        dark, _ = render_map(
            _grants(), _trigger(color_column="amount", color_continuous_scale="Blues"), theme="dark"
        )
        lstops = [c for _, c in light.layout.coloraxis.colorscale]
        dstops = [c for _, c in dark.layout.coloraxis.colorscale]
        assert lstops[0] != "rgb(247,251,255)"  # the near-white end is gone
        assert dstops == lstops[::-1]

    def test_diverging_is_centred_on_the_median(self):
        fig, _ = render_map(
            _grants(),
            _trigger(
                color_column="amount",
                choropleth_aggregation="sum",
                color_continuous_scale="theme_diverging",
            ),
        )
        # sums: FRA 6, DEU 9, ITA 13, ESP 8 -> median 8.5
        assert fig.layout.coloraxis.cmid == 8.5

    def test_value_format_reaches_the_bar_and_the_tooltip(self):
        fig, _ = render_map(
            _grants(),
            _trigger(color_column="amount", choropleth_aggregation="mean", value_format=".0%"),
        )
        assert fig.layout.coloraxis.colorbar.tickformat == ".0%"
        assert "%{z:.0%}" in _trace(fig).hovertemplate

    def test_author_label_names_the_value(self):
        fig, _ = render_map(
            _grants(),
            _trigger(
                color_column="amount",
                choropleth_aggregation="sum",
                dict_kwargs={"labels": {"amount": "M€"}},
            ),
        )
        assert fig.layout.coloraxis.colorbar.title.text == "M€"

    def test_neutral_chrome(self):
        from depictio.models import palettes

        fig, _ = render_map(_grants(), _trigger(color_column="amount"))
        geo = fig.layout.geo
        assert not geo.showcoastlines and not geo.showlakes and not geo.showocean
        assert geo.showland and geo.landcolor
        assert geo.countrycolor == palettes.chrome("light")["surface"]
        assert _trace(fig).marker.line.width == 0.5


class TestGeoScope:
    def test_world_is_robinson_unframed(self):
        fig, info = render_map(_grants(), _trigger())
        assert info["geo_scope"] == "world"
        assert fig.layout.geo.projection.type == "robinson"
        assert fig.layout.geo.showframe is False

    def test_europe_frames_a_window_of_the_world_outline(self):
        fig, info = render_map(_grants(), _trigger(geo_scope="europe"))
        geo = fig.layout.geo
        assert info["geo_scope"] == "europe"
        # Not Plotly's per-continent file: the one bundled outline, cropped.
        assert geo.scope is None
        assert geo.projection.type == "conic conformal"
        lon, lat = list(geo.lonaxis.range), list(geo.lataxis.range)
        assert lon[0] < -9 < 30 < lon[1]  # Lisbon to Helsinki
        assert lat[0] < 36 < 70 < lat[1]  # Gibraltar to the North Cape
        assert geo.showframe is True

    def test_unknown_scope_falls_back_to_world(self):
        fig, info = render_map(_grants(), _trigger(geo_scope="mars"))
        assert info["geo_scope"] == "world"
        assert fig.layout.geo.projection.type == "robinson"

    def test_every_model_projection_is_known(self):
        from depictio.api.v1.services.map.render import _PROJECTIONS
        from depictio.models.components.constants import MAP_GEO_PROJECTIONS

        assert set(MAP_GEO_PROJECTIONS) == {"auto", *_PROJECTIONS}

    @pytest.mark.parametrize("projection", ["natural earth", "equal earth", "robinson"])
    def test_a_named_projection_replaces_the_default(self, projection):
        fig, info = render_map(_grants(), _trigger(geo_projection=projection))
        assert info["geo_projection"] == projection
        geo = fig.layout.geo
        assert geo.projection.type == projection
        # The world keeps its window, Antarctica cropped.
        assert list(geo.lataxis.range) == [-57, 84]

    def test_mercator_clamps_the_poles(self):
        fig, _ = render_map(_grants(), _trigger(geo_projection="mercator"))
        assert fig.layout.geo.projection.type == "mercator"
        assert list(fig.layout.geo.lataxis.range) == [-55, 75]

    def test_a_region_in_a_world_projection_is_turned_to_its_middle(self):
        fig, _ = render_map(_grants(), _trigger(geo_scope="europe", geo_projection="robinson"))
        geo = fig.layout.geo
        assert geo.projection.type == "robinson"
        assert geo.projection.rotation.lon == 10  # (-25 + 45) / 2
        assert list(geo.lonaxis.range) == [-25, 45]

    def test_auto_and_unknown_keep_the_scope_projection(self):
        for projection in ("auto", "polar", None):
            fig, info = render_map(
                _grants(), _trigger(geo_scope="europe", geo_projection=projection)
            )
            assert fig.layout.geo.projection.type == "conic conformal"
            assert info["geo_projection"] == "auto"

    def test_projection_frames_match_the_viewer(self):
        """``geoFrame`` in the builder applies a projection as ``_geo_frame`` does:
        the cases ``countryMapStyle.test.ts`` checks are these."""
        from depictio.api.v1.services.map.render import _geo_frame

        assert _geo_frame("world", "mercator")["lataxis"]["range"] == [-55, 75]
        assert _geo_frame("south america", "mercator")["projection"] == {
            "type": "mercator",
            "rotation": {"lon": -60},
        }
        assert _geo_frame("asia", "equal earth")["projection"]["rotation"] == {"lon": 88}

    def test_every_model_scope_has_a_frame(self):
        from depictio.api.v1.services.map.render import _GEO_FRAMES
        from depictio.models.components.constants import MAP_GEO_SCOPES

        assert set(MAP_GEO_SCOPES) == set(_GEO_FRAMES)

    def test_geo_frames_match_the_viewer(self):
        """The builder preview frames regions as the server does."""
        import json
        from pathlib import Path

        from depictio.api.v1.services.map.render import _GEO_FRAMES

        root = Path(__file__).resolve().parents[4]
        ts_path = root / "packages/depictio-react-core/src/components/map/countryMapStyle.ts"
        block = ts_path.read_text().split("// <geo-frames>")[1].split("// </geo-frames>")[0]
        obj = block[block.index("{") : block.rindex("}") + 1]
        assert json.loads(obj) == _GEO_FRAMES

    def test_malta_is_drawn_in_europe(self):
        df = pd.DataFrame({"country": ["MLT", "FRA"], "v": [1.0, 2.0]})
        fig, info = render_map(df, _trigger(color_column="v", geo_scope="europe"))
        assert "MLT" in list(_trace(fig).locations)
        assert info["undrawn_total"] == 0


def _funding() -> pd.DataFrame:
    """One value per country, big and small countries, world-wide."""
    rows = {
        "USA": 1126.0,
        "CHN": 755.0,
        "DEU": 700.0,
        "LUX": 690.0,
        "BRA": 400.0,
        "AUS": 350.0,
        "IND": 300.0,
        "CAN": 250.0,
        "FRA": 120.0,
        "ITA": 60.0,
    }
    return pd.DataFrame({"country": list(rows), "funding": list(rows.values())})


class TestLabelPoints:
    def test_label_points_cover_the_outline(self):
        from depictio.api.v1.services.map.countries import LABEL_POINTS, WORLD_OUTLINE_ISO3

        assert set(LABEL_POINTS) == WORLD_OUTLINE_ISO3

    @pytest.mark.parametrize(
        ("code", "lat_range", "lon_range"),
        [
            # Concave or crossing shapes, where a centroid lands off the land.
            ("ITA", (41.0, 46.5), (8.0, 16.0)),
            ("NOR", (58.0, 66.0), (6.0, 14.0)),
            ("HRV", (44.5, 46.5), (14.0, 18.5)),
            ("RUS", (50.0, 70.0), (40.0, 140.0)),
            ("FJI", (-19.0, -16.0), (176.0, 180.0)),
            ("USA", (33.0, 45.0), (-110.0, -85.0)),
        ],
    )
    def test_points_sit_inside_their_country(self, code, lat_range, lon_range):
        from depictio.api.v1.services.map.countries import LABEL_POINTS

        lat, lon, area = LABEL_POINTS[code]
        assert lat_range[0] <= lat <= lat_range[1]
        assert lon_range[0] <= lon <= lon_range[1]
        assert area > 0


class TestValueTicks:
    """The same cases as ``countryMapStyle.test.ts`` (the builder preview)."""

    def test_ends_and_rounded_steps_clear_of_them(self):
        from depictio.api.v1.services.map.render import _value_ticks

        assert _value_ticks(60, 1126, True) == ([60, 250, 500, 750, 1126], ",.0f", ",.1~f")
        assert _value_ticks(0, 10, True)[0] == [0, 2, 4, 6, 8, 10]

    def test_decimals_follow_the_step(self):
        from depictio.api.v1.services.map.render import _value_ticks

        assert _value_ticks(0, 1, False) == ([0, 0.2, 0.4, 0.6, 0.8, 1], ",.1f", ",.2~f")
        ticks, fmt, _ = _value_ticks(0, 12.5, False)
        assert ticks == [0, 2.5, 5, 7.5, 10, 12.5] and fmt == ",.1f"

    def test_whole_numbers_never_step_below_one(self):
        from depictio.api.v1.services.map.render import _value_ticks

        assert _value_ticks(1, 3, True)[0] == [1, 2, 3]

    def test_a_single_value_is_one_tick(self):
        from depictio.api.v1.services.map.render import _value_ticks

        assert _value_ticks(5, 5, True)[0] == [5]


class TestScaleLegend:
    def test_colour_bar_lies_flat_under_the_map_with_its_ends_labelled(self):
        fig, _ = render_map(_funding(), _trigger(color_column="funding", value_format=",.0f"))
        bar = fig.layout.coloraxis.colorbar
        assert bar.orientation == "h" and bar.yanchor == "top" and bar.y <= 0
        assert bar.len >= 0.6
        ticks = list(bar.tickvals)
        assert ticks[0] == 60 and ticks[-1] == 1126
        assert bar.tickformat == ",.0f"

    def test_no_data_chip_sits_right_of_the_bar(self):
        from depictio.api.v1.services.map.render import _hex_mix
        from depictio.models import palettes

        fig, _ = render_map(_funding(), _trigger(color_column="funding"))
        (chip,) = [t for t in fig.data if t.name == "No data"]
        grey = _hex_mix(palettes.semantic("na", "light"), palettes.chrome("light")["surface"], 0.45)
        assert chip.marker.color == grey == fig.layout.geo.landcolor
        bar = fig.layout.coloraxis.colorbar
        assert fig.layout.legend.x > bar.x + bar.len / 2
        assert fig.layout.legend.itemclick is False

    def test_auto_format_without_value_format(self):
        df = pd.DataFrame({"country": ["FRA", "DEU", "ITA"], "rate": [0.112, 0.15, 0.17]})
        fig, _ = render_map(df, _trigger(color_column="rate", choropleth_aggregation="mean"))
        assert fig.layout.coloraxis.colorbar.tickformat == ",.2f"
        assert "%{z:,.3~f}" in _trace(fig).hovertemplate


class TestCategoryLegend:
    def test_chips_carry_counts_by_size_then_no_data(self):
        df = pd.DataFrame(
            {
                "country": ["FRA", "DEU", "ITA", "ESP", "PRT", "BEL"],
                "field": ["Alpha", "Zeta", "Zeta", "Zeta", "Beta", "Beta"],
            }
        )
        fig, info = render_map(df, _trigger(color_column="field", choropleth_aggregation="mode"))
        assert [t.name for t in fig.data] == ["Zeta · 3", "Beta · 2", "Alpha · 1", "No data"]
        # The colour still follows the value, not its rank.
        from depictio.models import palettes

        slots = palettes.categorical(None, "light")
        assert info["color_discrete_map"] == {"Alpha": slots[0], "Beta": slots[1], "Zeta": slots[2]}
        legend = fig.layout.legend
        assert legend.orientation == "h" and legend.yanchor == "top"


class TestDirectLabels:
    def _labels(self, fig):
        (trace,) = [t for t in fig.data if t.type == "scattergeo" and t.mode == "text"]
        return trace

    def test_top_values_on_big_enough_countries(self):
        fig, info = render_map(_funding(), _trigger(color_column="funding", value_format=",.0f"))
        # Top five: USA, CHN, DEU, LUX, BRA. Luxembourg is too small for a label
        # on a world map and Germany too, and neither is replaced from below.
        assert info["labelled_countries"] == ["USA", "CHN", "BRA"]
        trace = self._labels(fig)
        assert list(trace.customdata) == [1126.0, 755.0, 400.0]
        assert trace.texttemplate == "%{customdata:,.0f}"
        assert trace.hoverinfo == "skip" and trace.showlegend is False

    def test_a_region_labels_more_and_smaller_countries(self):
        _, info = render_map(_funding(), _trigger(color_column="funding", geo_scope="europe"))
        # Only Europe's countries fall inside the frame; Germany now has room.
        assert info["labelled_countries"] == ["DEU", "FRA", "ITA"]

    def test_ink_contrasts_with_the_fill(self):
        from depictio.api.v1.services.map.render import _label_inks

        dark_ink, light_ink = _label_inks()
        for theme in ("light", "dark"):
            fig, info = render_map(_funding(), _trigger(color_column="funding"), theme=theme)
            colors = dict(
                zip(info["labelled_countries"], self._labels(fig).textfont.color, strict=True)
            )
            # The default ramp runs to its deepest step at the top in light,
            # to its palest in dark: the largest value takes the opposite ink.
            assert colors["USA"] == (light_ink if theme == "light" else dark_ink)

    def test_crowded_labels_give_way(self):
        from depictio.api.v1.services.map.render import _direct_label_codes

        points = {
            "AAA": (50.0, 10.0, 500.0),
            "BBB": (50.5, 11.0, 500.0),
            "CCC": (10.0, 100.0, 500.0),
        }
        codes = _direct_label_codes({"AAA": 3, "BBB": 2, "CCC": 1}, "world", points)
        assert codes == ["AAA", "CCC"]

    def test_qualitative_maps_print_no_numbers(self):
        fig, info = render_map(
            _grants(), _trigger(color_column="field", choropleth_aggregation="mode")
        )
        assert info["labelled_countries"] == []
        assert not [t for t in fig.data if getattr(t, "mode", None) == "text"]


class TestHoverCard:
    def test_quantitative_card_names_the_rank(self):
        fig, _ = render_map(_funding(), _trigger(color_column="funding", value_format=",.0f"))
        trace = _trace(fig)
        assert trace.hovertemplate.startswith("<b>%{hovertext}</b>")
        assert "%{z:,.0f}" in trace.hovertemplate and "%{customdata[0]}" in trace.hovertemplate
        ranks = dict(zip(trace.locations, (row[0] for row in trace.customdata), strict=True))
        assert ranks["USA"] == "1st of 10" and ranks["DEU"] == "3rd of 10"
        assert ranks["ITA"] == "10th of 10"

    def test_ties_share_a_rank(self):
        df = pd.DataFrame({"country": ["FRA", "DEU", "ITA"], "v": [5.0, 5.0, 1.0]})
        fig, _ = render_map(df, _trigger(color_column="v", choropleth_aggregation="sum"))
        trace = _trace(fig)
        ranks = dict(zip(trace.locations, (row[0] for row in trace.customdata), strict=True))
        assert ranks == {"DEU": "1st of 3", "FRA": "1st of 3", "ITA": "3rd of 3"}

    def test_qualitative_card_gives_the_dominant_share(self):
        fig, _ = render_map(
            _grants(), _trigger(color_column="field", choropleth_aggregation="mode")
        )
        shares = {}
        for trace in _fills(fig):
            for loc, row in zip(trace.locations, trace.customdata, strict=True):
                shares[loc] = (row[0], row[1])
        # FRA: Life, Life, Physics. DEU: Physics, Social (tie, alphabetical).
        assert shares["FRA"] == ("Life", "2 of 3 rows (67%)")
        assert shares["DEU"] == ("Physics", "1 of 2 rows (50%)")
        assert "%{customdata[1]}" in _fills(fig)[0].hovertemplate

    def test_author_hover_columns_follow_the_card(self):
        df = _funding().assign(region=["A"] * 10)
        fig, _ = render_map(
            df,
            _trigger(
                color_column="funding",
                hover_columns=["region"],
            ),
        )
        assert "region: %{customdata[1]}" in _trace(fig).hovertemplate


def test_ordinals():
    from depictio.api.v1.services.map.render import _ordinal

    assert [_ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 101, 111)] == [
        "1st",
        "2nd",
        "3rd",
        "4th",
        "11th",
        "12th",
        "13th",
        "21st",
        "22nd",
        "101st",
        "111th",
    ]


def _europe_and_neighbours() -> pd.DataFrame:
    """European countries (Russia, Turkey, Cyprus included) and the Europe
    frame's non-European neighbours, Egypt with the largest value by far."""
    return pd.DataFrame(
        {
            "country": ["FRA", "FRA", "DEU", "TUR", "RUS", "CYP", "EGY", "EGY", "ISR", "MAR"],
            "v": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 9000.0, 9000.0, 70.0, 80.0],
            "field": ["Life", "Life", "Physics", "Life", "Physics", "Life"] + ["Social"] * 4,
        }
    )


class TestRegionScope:
    """A region scope colours and counts that region's countries only; its
    window's neighbours stay no-data grey. The world counts everyone."""

    def test_every_country_has_a_region(self):
        from depictio.api.v1.services.map.countries import (
            _NAMES,
            COUNTRY_REGION,
            LABEL_POINTS,
        )

        assert set(LABEL_POINTS) <= set(COUNTRY_REGION)
        assert set(_NAMES) == set(COUNTRY_REGION)

    def test_every_region_scope_is_a_region(self):
        from depictio.api.v1.services.map.countries import REGIONS
        from depictio.api.v1.services.map.render import _GEO_FRAMES

        assert set(_GEO_FRAMES) - {"world"} <= set(REGIONS)

    @pytest.mark.parametrize(
        ("code", "region"),
        [
            ("RUS", "europe"),
            ("TUR", "europe"),
            ("CYP", "europe"),
            ("GEO", "europe"),
            ("ISR", "asia"),
            ("LBN", "asia"),
            ("EGY", "africa"),
            ("MAR", "africa"),
            ("GRL", "north america"),
            ("PAN", "north america"),
            ("COL", "south america"),
            ("AUS", "oceania"),
        ],
    )
    def test_regions(self, code: str, region: str):
        from depictio.api.v1.services.map.countries import COUNTRY_REGION

        assert COUNTRY_REGION[code] == region

    def test_europe_draws_only_europe_in_colour(self):
        fig, info = render_map(
            _europe_and_neighbours(), _trigger(color_column="v", geo_scope="europe")
        )
        trace = _trace(fig)
        assert set(trace.locations) == {"FRA", "DEU", "TUR", "RUS", "CYP"}
        # Egypt, Israel and Morocco are not drawn with a value: the geo's land
        # colour (no data) shows through, and they carry no hover.
        assert info["displayed_count"] == 6
        assert info["matched_countries"] == 5
        assert info["out_of_scope_total"] == 3
        assert info["unmatched_total"] == 0
        # Egypt's 18000 does not stretch the colour range or its ticks.
        assert max(trace.z) == 60.0
        assert max(fig.layout.coloraxis.colorbar.tickvals) <= 60.0
        assert "EGY" not in info["labelled_countries"]

    def test_europe_legend_counts_only_europe(self):
        fig, info = render_map(
            _europe_and_neighbours(),
            _trigger(color_column="field", choropleth_aggregation="mode", geo_scope="europe"),
        )
        names = {t.name for t in _fills(fig)}
        assert names == {"Life · 3", "Physics · 2"}
        assert "Social" not in (info["color_discrete_map"] or {})
        assert info["matched_countries"] == 5

    def test_world_counts_every_country(self):
        fig, info = render_map(_europe_and_neighbours(), _trigger(color_column="v"))
        assert {"EGY", "ISR", "MAR"} <= set(_trace(fig).locations)
        assert info["displayed_count"] == 10
        assert info["matched_countries"] == 8
        assert info["out_of_scope_total"] == 0

    def test_nothing_in_the_region(self):
        df = pd.DataFrame({"country": ["EGY", "ISR"], "v": [1.0, 2.0]})
        fig, info = render_map(df, _trigger(color_column="v", geo_scope="europe"))
        assert info["displayed_count"] == 0
        assert not _fills(fig)
        assert fig.layout.annotations[0].text == "No country in this region"
