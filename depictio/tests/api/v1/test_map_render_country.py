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
        assert fig.layout.geo.projection.type == "natural earth"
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
    """A valid code with no shape on the world outline (Singapore, Malta...).

    Plotly's 110m world file has 175 countries; the rest of ISO 3166-1 matches
    but is never drawn, and Plotly says nothing. The renderer lists those
    values beside the unmatched ones so the tile does not pass for complete.
    """

    def test_matched_but_undrawn_values_are_reported(self):
        df = pd.DataFrame({"country": ["Singapore", "France", "Malta", "Singapore", "Atlantis"]})
        _, info = render_map(df, _trigger(location_mode="country_names"))
        assert info["unmatched_locations"] == ["Atlantis"]
        assert info["undrawn_locations"] == ["Singapore", "Malta"]
        assert info["undrawn_total"] == 2

    def test_nothing_undrawn_when_every_country_has_a_shape(self):
        df = pd.DataFrame({"country": ["FRA", "DEU"]})
        _, info = render_map(df, _trigger())
        assert info["undrawn_locations"] == [] and info["undrawn_total"] == 0

    def test_only_undrawn_countries_are_listed_not_hidden(self):
        df = pd.DataFrame({"country": ["SGP", "MLT", "sgp"]})
        _, info = render_map(df, _trigger())
        assert info["undrawn_locations"] == ["SGP", "MLT", "sgp"]
        assert info["unmatched_total"] == 0

    def test_drawn_ids_match_plotly_outline(self):
        """``WORLD_110M_ISO3`` is the outline the viewer bundles, id for id."""
        import json
        from pathlib import Path

        from depictio.api.v1.services.map.countries import _NAMES, WORLD_110M_ISO3

        assert WORLD_110M_ISO3 <= set(_NAMES)
        root = Path(__file__).resolve().parents[4]
        found = sorted((root / "node_modules" / ".pnpm").glob("plotly.js@*/node_modules/plotly.js"))
        topo = [p / "dist" / "topojson" / "world_110m.json" for p in found]
        topo = [p for p in topo if p.exists()]
        if not topo:
            pytest.skip("plotly.js is not installed (pnpm install)")
        data = json.loads(topo[-1].read_text())
        ids = {g.get("id") for g in data["objects"]["countries"]["geometries"]} - {None}
        assert ids == WORLD_110M_ISO3
