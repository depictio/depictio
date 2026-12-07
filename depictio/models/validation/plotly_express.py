"""
Plotly Express Parameter Validation.

Provides fast validation of dict_kwargs against plotly express function signatures.
This is designed for YAML validation where we need to check parameter names
without actually building figures (which requires data).

Usage:
    from depictio.models.validation.plotly_express import (
        validate_dict_kwargs,
        get_px_parameters,
        SUPPORTED_CHART_TYPES,
    )

    # Validate figure component parameters
    is_valid, errors = validate_dict_kwargs("scatter", {"x": "col1", "colour": "col2"})
    # errors: [{"loc": ("dict_kwargs", "colour"), "msg": "Invalid parameter 'colour'..."}]
"""

import inspect
from typing import Any

import plotly.express as px

from depictio.models.components.constants import (
    SECONDARY_AXIS_AGGREGATIONS,
    SECONDARY_AXIS_PARAMS,
    SECONDARY_AXIS_TYPES,
    SECONDARY_AXIS_VISU_TYPES,
)

# Supported chart types mapped to their px functions
PX_FUNCTIONS: dict[str, Any] = {
    "scatter": px.scatter,
    "line": px.line,
    "bar": px.bar,
    "box": px.box,
    "histogram": px.histogram,
    "violin": px.violin,
    # "heatmap" is now handled by plotly-complexheatmap, not px.density_heatmap
    "pie": px.pie,
    "area": px.area,
    "funnel": px.funnel,
    "treemap": px.treemap,
    "sunburst": px.sunburst,
    "icicle": px.icicle,
    "scatter_3d": px.scatter_3d,
    "line_3d": px.line_3d,
    "scatter_polar": px.scatter_polar,
    "line_polar": px.line_polar,
    "bar_polar": px.bar_polar,
    "scatter_geo": px.scatter_geo,
    "choropleth": px.choropleth,
    "density_contour": px.density_contour,
    "density_heatmap": px.density_heatmap,
    "imshow": px.imshow,
    "ecdf": px.ecdf,
    "strip": px.strip,
    "parallel_coordinates": px.parallel_coordinates,
    "parallel_categories": px.parallel_categories,
    "scatter_matrix": px.scatter_matrix,
}

SUPPORTED_CHART_TYPES = list(PX_FUNCTIONS.keys())

# Common typos and their corrections
COMMON_TYPOS: dict[str, str] = {
    "colour": "color",
    "colours": "color",
    "x_axis": "x",
    "y_axis": "y",
    "xaxis": "x",
    "yaxis": "y",
    "label": "labels",
    "hover": "hover_data",
    "size_col": "size",
    "color_col": "color",
    "facet": "facet_col",
    "facet_column": "facet_col",
    "facet_row_col": "facet_row",
    "trendline_type": "trendline",
    "animation": "animation_frame",
    "marginal_plot": "marginal_x",
}

# Visualization types that bypass standard px parameter validation
# because they use custom rendering libraries (e.g. plotly-complexheatmap)
CUSTOM_VISU_TYPES: frozenset[str] = frozenset({"heatmap", "umap"})

# Parameter cache to avoid repeated signature inspection
_parameter_cache: dict[str, set[str]] = {}


def get_px_parameters(visu_type: str) -> set[str]:
    """Get valid parameter names for a plotly express function.

    The figure builder's own series keys (``y2``, ``y2_type``, ``y2_agg``) count
    as parameters of the visualisations that draw a secondary axis: they are
    not px's, but a figure declaring them is valid.

    Args:
        visu_type: Chart type (scatter, line, bar, etc.)

    Returns:
        Set of valid parameter names, empty set if visu_type unknown
    """
    if visu_type in _parameter_cache:
        return _parameter_cache[visu_type]

    func = PX_FUNCTIONS.get(visu_type)
    if not func:
        return set()

    sig = inspect.signature(func)
    params = set(sig.parameters.keys())
    if visu_type in SECONDARY_AXIS_VISU_TYPES:
        params |= set(SECONDARY_AXIS_PARAMS)
    _parameter_cache[visu_type] = params
    return params


def _series_value_errors(visu_type: str, dict_kwargs: dict[str, Any]) -> list[dict[str, Any]]:
    """Values of the multi-series keys that no figure can draw.

    Only the keys this layer defines are checked (``y2_type``, ``y2_agg``) plus
    the shape of ``y``, ``y2`` and ``path``: a list where one column is meant
    would otherwise reach px and fail at render time.
    """
    errors: list[dict[str, Any]] = []

    def error(key: str, msg: str) -> None:
        errors.append({"loc": ("dict_kwargs", key), "msg": msg, "type": "value_error"})

    # px reads a list ``y`` in wide form on every cartesian constructor; the
    # builder offers it on ``MULTI_Y_VISU_TYPES`` only, but a YAML elsewhere is
    # still a figure px draws.
    y = dict_kwargs.get("y")
    if isinstance(y, list) and not all(isinstance(c, str) and c for c in y):
        error("y", "'y' must list column names.")
    y2 = dict_kwargs.get("y2")
    if y2 not in (None, "") and not isinstance(y2, str):
        error("y2", "'y2' takes one column name.")
    y2_type = dict_kwargs.get("y2_type")
    if y2_type not in (None, "") and y2_type not in SECONDARY_AXIS_TYPES:
        error("y2_type", f"'y2_type' must be one of {list(SECONDARY_AXIS_TYPES)}.")
    y2_agg = dict_kwargs.get("y2_agg")
    if y2_agg not in (None, "") and y2_agg not in SECONDARY_AXIS_AGGREGATIONS:
        error("y2_agg", f"'y2_agg' must be one of {list(SECONDARY_AXIS_AGGREGATIONS)}.")
    path = dict_kwargs.get("path")
    if path not in (None, "", []) and not (
        isinstance(path, list) and all(isinstance(c, str) and c for c in path)
    ):
        error("path", "'path' must list column names, outermost level first.")
    return errors


def get_common_parameters() -> set[str]:
    """Get parameters common to most px functions.

    Useful for showing users what parameters are typically available.
    """
    common = {
        "data_frame",
        "x",
        "y",
        "color",
        "title",
        "labels",
        "hover_data",
        "hover_name",
        "template",
        "width",
        "height",
        "opacity",
        "color_discrete_sequence",
        "color_continuous_scale",
    }
    return common


def validate_dict_kwargs(
    visu_type: str,
    dict_kwargs: dict[str, Any] | None,
    raise_on_error: bool = False,
) -> tuple[bool, list[dict[str, Any]]]:
    """Validate dict_kwargs against plotly express signature.

    This performs fast parameter name validation suitable for YAML parsing.
    It does NOT validate parameter values (which would require data context).

    Args:
        visu_type: Chart type (scatter, line, bar, etc.)
        dict_kwargs: Dictionary of parameters to validate
        raise_on_error: If True, raise ValidationError instead of returning errors

    Returns:
        Tuple of (is_valid, errors)
        - is_valid: True if all parameters are valid
        - errors: List of error dictionaries with loc, msg, type keys
    """
    if dict_kwargs is None:
        return True, []

    if visu_type in CUSTOM_VISU_TYPES:
        return True, []

    errors: list[dict[str, Any]] = []

    # Check visu_type is valid
    if visu_type not in PX_FUNCTIONS:
        errors.append(
            {
                "loc": ("visu_type",),
                "msg": f"Unknown chart type: '{visu_type}'. Valid types: {SUPPORTED_CHART_TYPES}",
                "type": "value_error",
            }
        )
        # Can't validate kwargs without valid visu_type
        if raise_on_error and errors:
            from pydantic import ValidationError

            raise ValidationError.from_exception_data("PlotlyExpress", errors)
        return False, errors

    # Get valid parameters for this chart type
    valid_params = get_px_parameters(visu_type)

    # Check for invalid parameter names
    for key in dict_kwargs:
        if key not in valid_params:
            # Check if it's a common typo
            suggestion = ""
            if key in COMMON_TYPOS:
                correct = COMMON_TYPOS[key]
                if correct in valid_params:
                    suggestion = f" Did you mean '{correct}'?"

            errors.append(
                {
                    "loc": ("dict_kwargs", key),
                    "msg": f"Invalid parameter '{key}' for px.{visu_type}.{suggestion}",
                    "type": "value_error",
                }
            )
    errors.extend(_series_value_errors(visu_type, dict_kwargs))

    if raise_on_error and errors:
        from pydantic import ValidationError

        raise ValidationError.from_exception_data("PlotlyExpress", errors)

    return len(errors) == 0, errors


def validate_figure_component(
    visu_type: str,
    dict_kwargs: dict[str, Any] | None,
    mode: str = "ui",
) -> tuple[bool, list[dict[str, Any]], list[str]]:
    """Validate a complete figure component configuration.

    Args:
        visu_type: Chart type
        dict_kwargs: Chart parameters
        mode: "ui" or "code"

    Returns:
        Tuple of (is_valid, errors, warnings)
    """
    errors: list[dict[str, Any]] = []
    warnings: list[str] = []

    if visu_type in CUSTOM_VISU_TYPES:
        return True, errors, warnings

    # In code mode, dict_kwargs validation is less strict
    if mode == "code":
        if visu_type not in PX_FUNCTIONS:
            warnings.append(f"Chart type '{visu_type}' not in standard px functions")
        return True, errors, warnings

    # UI mode: full validation
    is_valid, param_errors = validate_dict_kwargs(visu_type, dict_kwargs)
    errors.extend(param_errors)

    # Check for recommended parameters
    if dict_kwargs:
        if "x" not in dict_kwargs and "x" in get_px_parameters(visu_type):
            if visu_type not in ("pie", "treemap", "sunburst", "icicle"):
                warnings.append("Consider specifying 'x' parameter for clearer visualizations")
        if "title" not in dict_kwargs:
            warnings.append("Consider adding a 'title' for better dashboard readability")

    return is_valid, errors, warnings
