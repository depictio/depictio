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
    (trace,) = fig.data
    return trace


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
        assert fig.layout.geo.projection.type == "equal earth"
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
        names = [t.name for t in fig.data]
        assert names == ["Life", "Physics"]  # alphabetical: colour follows the value
        slots = palettes.categorical(None, "light")
        assert [t.colorscale[0][1] for t in fig.data] == slots[:2]
        assert info["color_discrete_map"] == {"Life": slots[0], "Physics": slots[1]}
        assert fig.layout.legend.orientation == "h"

    def test_text_column_defaults_to_mode(self):
        fig, info = render_map(_grants(), _trigger(color_column="field"))
        assert info["value_kind"] == "qualitative"
        assert {t.name for t in fig.data} == {"Life", "Physics"}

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
        names = [t.name for t in fig.data]
        assert names[-1] == "Other" and len(names) == palettes.load()["slots"] + 1
        assert info["color_discrete_map"]["Other"] == palettes.semantic("other", "light")
        # The tooltip still names the country's own value.
        other = fig.data[-1]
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
        assert "%{z:.0%}" in fig.data[0].hovertemplate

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
        assert fig.data[0].marker.line.width == 0.5


class TestGeoScope:
    def test_world_is_equal_earth_unframed(self):
        fig, info = render_map(_grants(), _trigger())
        assert info["geo_scope"] == "world"
        assert fig.layout.geo.projection.type == "equal earth"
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
        assert fig.layout.geo.projection.type == "equal earth"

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
        assert "MLT" in list(fig.data[0].locations)
        assert info["undrawn_total"] == 0
