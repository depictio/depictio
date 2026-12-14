"""Several Y columns, a secondary Y axis and sunburst/treemap in the model layer (#1522).

What a YAML / CLI / catalog figure may declare:
- ``y`` as a list of columns (px's wide form), ``y2`` / ``y2_type`` / ``y2_agg``
  on the charts that draw a secondary axis, ``path`` on the hierarchies;
- ``sunburst`` and ``treemap`` as ``visu_type``;
- all of it survives lite -> full -> lite unchanged.
"""

import pytest
from pydantic import ValidationError

from depictio.models.components.advanced_viz.catalog import Render
from depictio.models.components.constants import (
    SECONDARY_AXIS_PARAMS,
    SECONDARY_AXIS_VISU_TYPES,
    VISU_TYPES,
)
from depictio.models.components.lite import FigureLiteComponent
from depictio.models.models.dashboards import DashboardDataLite
from depictio.models.validation.plotly_express import get_px_parameters, validate_dict_kwargs

FIGURE = {
    "tag": "apps-1",
    "component_type": "figure",
    "workflow_tag": "python/funding",
    "data_collection_tag": "applications",
}

COMBO = {
    "x": "year",
    "y": ["submitted", "granted"],
    "y2": "success_rate",
    "y2_type": "line",
    "y2_agg": "mean",
}
RING = {"path": ["continent", "country"], "values": "amount", "color": "continent"}


class TestValidation:
    def test_secondary_axis_keys_are_parameters_of_the_charts_that_draw_it(self):
        for visu in SECONDARY_AXIS_VISU_TYPES:
            assert set(SECONDARY_AXIS_PARAMS) <= get_px_parameters(visu)
            assert validate_dict_kwargs(visu, COMBO) == (True, [])

    def test_secondary_axis_keys_are_refused_elsewhere(self):
        valid, errors = validate_dict_kwargs("box", {"y": "v", "y2": "w"})
        assert not valid
        assert errors[0]["loc"] == ("dict_kwargs", "y2")

    @pytest.mark.parametrize(
        ("key", "value"),
        [("y2_type", "area"), ("y2_agg", "average"), ("y2", ["a", "b"]), ("y", ["a", 3])],
    )
    def test_unusable_series_values_are_refused(self, key, value):
        valid, errors = validate_dict_kwargs("bar", {"x": "year", "y": "a", key: value})
        assert not valid
        assert errors[-1]["loc"] == ("dict_kwargs", key)

    def test_sunburst_path_validates(self):
        assert validate_dict_kwargs("sunburst", RING) == (True, [])
        assert validate_dict_kwargs("treemap", RING) == (True, [])
        valid, errors = validate_dict_kwargs("sunburst", {"path": "continent"})
        assert not valid and errors[0]["loc"] == ("dict_kwargs", "path")


class TestVisuTypes:
    @pytest.mark.parametrize("visu", ["sunburst", "treemap"])
    def test_hierarchies_are_ui_figures(self, visu):
        assert visu in VISU_TYPES
        comp = FigureLiteComponent(**FIGURE, visu_type=visu, dict_kwargs=RING)
        assert comp.visu_type == visu

    def test_unknown_visu_type_still_refused(self):
        with pytest.raises(ValidationError, match="Invalid visu_type"):
            FigureLiteComponent(**FIGURE, visu_type="icicle")


class TestRoundTrip:
    @pytest.mark.parametrize(("visu", "kwargs"), [("bar", COMBO), ("sunburst", RING)])
    def test_lite_full_lite_keeps_the_series(self, visu, kwargs):
        dash = DashboardDataLite(
            title="Funding", components=[{**FIGURE, "visu_type": visu, "dict_kwargs": kwargs}]
        )
        full = dash.to_full()
        stored = full["stored_metadata"][0]
        assert stored["visu_type"] == visu
        assert stored["dict_kwargs"] == kwargs
        restored = DashboardDataLite.from_full({**full, "stored_layout_data": []})
        comp = restored.components[0]
        comp = comp if isinstance(comp, dict) else comp.model_dump()
        assert comp["visu_type"] == visu
        # The lite form names the kwargs `figure_params`.
        assert (comp.get("figure_params") or comp.get("dict_kwargs")) == kwargs
        assert (
            DashboardDataLite.from_full({**full, "stored_layout_data": []}).to_full()[
                "stored_metadata"
            ][0]["dict_kwargs"]
            == kwargs
        )


class TestCatalogRender:
    def test_bound_columns_read_lists_and_y2(self):
        render = Render(component="figure", visu_type="bar", dict_kwargs=COMBO)
        assert {"year", "submitted", "granted", "success_rate"} <= render.bound_columns()

    def test_sunburst_render_binds_its_path(self):
        render = Render(component="figure", visu_type="sunburst", dict_kwargs=RING)
        assert {"continent", "country", "amount"} <= render.bound_columns()
