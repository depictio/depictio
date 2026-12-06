"""Map figure rendering (extracted from depictio.dash.modules.map_component.utils).

Produces Plotly figures + data-info dicts from a DataFrame + trigger config.
The Dash-side `build_map` skeleton stays with the dash/ tree.
"""

import math
from typing import Any

from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.services.multiqc.themes import get_theme_template
from depictio.models import palettes

# Reference viewport for the fit: the server does not know the panel's real
# size, so assume a conservative dashboard tile. Underestimating keeps every
# point on screen in larger panels; only a panel *narrower* than this could
# clip edge points. A panel narrower than this is exactly what the docked map
# is, which is why the bounding box travels to the client in ``data_info`` and
# the viewer redoes the fit against the container it actually measured.
_FIT_VIEWPORT_PX = (600, 400)
# Fraction of a zoom level held back so edge markers are not flush against the
# frame (matches the client-side CoordinatesMapPreview).
_FIT_ZOOM_PADDING = 0.5
_FIT_MAX_ZOOM = 12
_FIT_SINGLE_POINT_ZOOM = 9


def _lat_rad(lat: float) -> float:
    sin = math.sin(lat * math.pi / 180.0)
    rad = math.log((1 + sin) / (1 - sin)) / 2
    return max(min(rad, math.pi), -math.pi) / 2


def _lat_from_rad(y: float) -> float:
    """Inverse of :func:`_lat_rad`: a projected ordinate back to degrees."""
    return math.degrees(math.asin(math.tanh(y * 2)))


def _compute_auto_zoom(
    lats: list[float], lons: list[float]
) -> tuple[dict[str, float], int, dict[str, float] | None]:
    """Center, zoom and bounding box that frame every point, web-Mercator fit.

    Mirrors the classic getBoundsZoom (and the client-side ``fitBoundsZoom``
    in ``CoordinatesMapPreview.tsx``): project the latitude span through the
    Mercator function, take the tighter of the lat/lon fits against a 512px
    world tile, and hold back half a level of padding. The previous formula
    (``int(log2(360/range)) + 1``) ignored the viewport, treated latitude
    degrees as longitude degrees, and its ``+ 1`` landed a full level too
    tight — Mediterranean-wide points rendered with the outer sites clipped.

    The bounding box is returned alongside because the zoom is only as good as
    the viewport guess it was computed against: the viewer re-runs this same
    fit once it has measured its container.

    Args:
        lats: List of latitude values.
        lons: List of longitude values.

    Returns:
        Tuple of (center_dict, zoom_level, bounds_dict or None when there is
        nothing to frame).
    """
    if not lats or not lons:
        return {"lat": 0.0, "lon": 0.0}, 2, None

    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)
    bounds = {
        "min_lat": min_lat,
        "max_lat": max_lat,
        "min_lon": min_lon,
        "max_lon": max_lon,
    }

    # The vertical middle of a Mercator viewport is the middle of the
    # *projected* span, not of the raw degrees: the projection stretches
    # towards the poles, so the arithmetic mean of two latitudes sits below
    # (northern hemisphere) or above (southern) the pixel the map centres on.
    # The offset grows with the span and is most visible in a short viewport,
    # which is the docked panel.
    center = {
        "lat": _lat_from_rad((_lat_rad(min_lat) + _lat_rad(max_lat)) / 2),
        "lon": (min_lon + max_lon) / 2,
    }

    if max_lat - min_lat == 0 and max_lon - min_lon == 0:
        return center, _FIT_SINGLE_POINT_ZOOM, bounds

    world = 512.0
    width_px, height_px = _FIT_VIEWPORT_PX
    lat_fraction = (_lat_rad(max_lat) - _lat_rad(min_lat)) / math.pi
    lon_diff = max_lon - min_lon
    if lon_diff < 0:
        lon_diff += 360.0
    lon_fraction = lon_diff / 360.0

    eps = 1e-12
    lat_zoom = math.log2(height_px / world / max(lat_fraction, eps))
    lon_zoom = math.log2(width_px / world / max(lon_fraction, eps))
    zoom = min(lat_zoom, lon_zoom) - _FIT_ZOOM_PADDING
    zoom = max(1, min(int(zoom), _FIT_MAX_ZOOM))

    return center, zoom, bounds


def _fit_payload(bounds: dict[str, float] | None) -> dict[str, float] | None:
    """The bounding box plus the constants the client needs to redo the fit.

    Shipping the constants rather than letting the viewer hardcode them is what
    keeps a re-fit against a measured container from drifting away from the
    server's own framing when either end is tuned.
    """
    if not bounds:
        return None
    return {
        **bounds,
        "padding": _FIT_ZOOM_PADDING,
        "max_zoom": float(_FIT_MAX_ZOOM),
        "single_point_zoom": float(_FIT_SINGLE_POINT_ZOOM),
    }


def _compute_geojson_center_zoom(
    geojson: dict,
) -> tuple[dict[str, float], int, dict[str, float] | None]:
    """Compute center, zoom and bounds from GeoJSON FeatureCollection coordinates.

    Recursively extracts all coordinate pairs from GeoJSON geometry
    and delegates to _compute_auto_zoom(). The bounds matter most here: a
    choropleth's geometry never reaches the client as coordinates it could
    measure itself, so forwarding this is the only way the viewer can re-fit
    one.

    Args:
        geojson: GeoJSON FeatureCollection dict.

    Returns:
        Tuple of (center_dict, zoom_level, bounds_dict or None).
    """
    lats: list[float] = []
    lons: list[float] = []

    def _extract_coords(obj: Any) -> None:
        """Recursively extract [lon, lat] pairs from GeoJSON geometry coordinates."""
        if isinstance(obj, list):
            # A coordinate pair is [lon, lat] (2 or 3 floats)
            if len(obj) >= 2 and all(isinstance(x, (int, float)) for x in obj[:2]):
                lons.append(float(obj[0]))
                lats.append(float(obj[1]))
            else:
                for item in obj:
                    _extract_coords(item)

    for feature in geojson.get("features", []):
        geometry = feature.get("geometry", {})
        coords = geometry.get("coordinates", [])
        _extract_coords(coords)

    return _compute_auto_zoom(lats, lons)


def _fallback_palette(theme: str) -> list[str]:
    """Colours for categories no map names: the brand colorway, else the default palette."""
    try:
        from depictio.api.v1.services.branding import resolve_effective_brand_theme

        plots = resolve_effective_brand_theme().plots
        brand = plots and ((theme == "dark" and plots.colorway_dark) or plots.colorway)
    except Exception:
        brand = None
    return list(brand or palettes.categorical(None, theme))


def _dashboard_column_colors(category_colors: Any, column: str | None) -> dict[str, str]:
    """The dashboard's colours for one column, ``{}`` when it pins none.

    ``category_colors`` is the dashboard family's effective map
    (``effective_category_colors``). A ``"*"`` key is a template's "colour every
    other value from the data", resolved at import; a stray one is not a value.
    """
    if not column or not isinstance(category_colors, dict):
        return {}
    values = category_colors.get(column)
    if not isinstance(values, dict):
        return {}
    return {str(k): v for k, v in values.items() if str(k) != "*" and isinstance(v, str) and v}


def render_map(
    df: Any,
    trigger_data: dict,
    theme: str = "light",
    existing_metadata: dict | None = None,
    access_token: str | None = None,
    category_colors: dict | None = None,
) -> tuple[Any, dict]:
    """Render a Plotly map figure from DataFrame and configuration.

    Supports scatter_map, density_map, and choropleth_map. Converts Polars
    DataFrames to pandas, builds kwargs for Plotly Express, and applies theme styling.

    Args:
        df: Polars or pandas DataFrame with data.
        trigger_data: Configuration dict from map-trigger store.
        theme: Theme name ('light' or 'dark').
        existing_metadata: Previous render metadata with stored center/zoom
            to preserve viewport when filters change.
        category_colors: The dashboard family's ``{column: {value: colour}}``
            (``effective_category_colors``). A value of ``color_column`` it
            names is drawn in that colour, as on every other tile; the
            component's own ``color_discrete_map`` still wins value by value.

    Note:
        Selection highlighting is entirely client-side (``MapRenderer`` sets
        ``selectedpoints`` on the traces it hands Plotly). The server never
        sees a map's own selection: the viewer strips that filter before
        fetching, so the figure returned here is always the unhighlighted one.

    Returns:
        Tuple of (plotly_figure, data_info_dict).
    """
    import plotly.express as px
    import plotly.graph_objects as go

    map_type = trigger_data.get("map_type", "scatter_map")
    # Legacy React builder writes saved before the canonical-key rename used
    # plotly-short keys (`lat`, `lon`, `color`, `size`). Fall back to those so
    # old Map components keep rendering until the user re-saves through the
    # current builder (which writes `*_column` keys).
    lat_column = trigger_data.get("lat_column") or trigger_data.get("lat", "")
    lon_column = trigger_data.get("lon_column") or trigger_data.get("lon", "")
    color_column = trigger_data.get("color_column") or trigger_data.get("color")
    size_column = trigger_data.get("size_column") or trigger_data.get("size")
    hover_columns = trigger_data.get("hover_columns", [])
    text_column = trigger_data.get("text_column")
    map_style = trigger_data.get("map_style", "carto-positron")
    default_zoom = trigger_data.get("default_zoom")
    default_center = trigger_data.get("default_center")
    opacity = trigger_data.get("opacity", 1.0)
    size_max = trigger_data.get("size_max", 15)
    z_column = trigger_data.get("z_column")
    radius = trigger_data.get("radius")
    selection_enabled = trigger_data.get("selection_enabled", False)
    selection_column = trigger_data.get("selection_column")
    title = trigger_data.get("title")
    extra_kwargs = trigger_data.get("dict_kwargs", {})
    # Choropleth-specific
    locations_column = trigger_data.get("locations_column")
    featureidkey = trigger_data.get("featureidkey", "id")
    geojson_data = trigger_data.get("geojson_data")
    geojson_url = trigger_data.get("geojson_url")
    choropleth_aggregation = trigger_data.get("choropleth_aggregation")
    color_continuous_scale = trigger_data.get("color_continuous_scale")
    range_color = trigger_data.get("range_color")
    geojson_dc_id = trigger_data.get("geojson_dc_id")

    # Resolve GeoJSON from data collection if no inline/URL source provided
    if map_type == "choropleth_map" and not geojson_data and not geojson_url and geojson_dc_id:
        from depictio.api.v1.deltatables_utils import load_geojson_from_s3

        geojson_data = load_geojson_from_s3(geojson_dc_id, TOKEN=access_token)
        if not geojson_data:
            logger.warning(f"Failed to load GeoJSON from DC {geojson_dc_id}")

    # Auto-switch map_style to match current theme
    if theme == "dark" and map_style in ("open-street-map", "carto-positron"):
        map_style = "carto-darkmatter"
    elif theme != "dark" and map_style == "carto-darkmatter":
        map_style = "carto-positron"

    # Convert Polars to pandas
    if hasattr(df, "to_pandas"):
        pandas_df = df.to_pandas()
    else:
        pandas_df = df

    total_count = len(pandas_df)

    # A country map needs none of the tile-map machinery below (no centre, zoom
    # or basemap: Plotly's own geometry is the map), so it has its own path.
    if map_type == "choropleth_country":
        return _render_country_map(
            pandas_df,
            locations_column=locations_column or "",
            location_mode=trigger_data.get("location_mode") or "iso3",
            geo_scope=trigger_data.get("geo_scope") or "world",
            geo_projection=trigger_data.get("geo_projection") or "auto",
            value_format=trigger_data.get("value_format") or None,
            color_discrete_map=trigger_data.get("color_discrete_map"),
            category_colors=category_colors,
            color_column=color_column,
            hover_columns=hover_columns,
            choropleth_aggregation=choropleth_aggregation,
            color_continuous_scale=color_continuous_scale,
            range_color=range_color,
            opacity=opacity,
            extra_kwargs=extra_kwargs,
            title=title,
            theme=theme,
            total_count=total_count,
        )

    # Drop rows with missing required columns
    if map_type in ("scatter_map", "density_map"):
        if lat_column in pandas_df.columns and lon_column in pandas_df.columns:
            pandas_df = pandas_df.dropna(subset=[lat_column, lon_column])
    elif map_type == "choropleth_map" and locations_column:
        if locations_column in pandas_df.columns:
            pandas_df = pandas_df.dropna(subset=[locations_column])
    displayed_count = len(pandas_df)

    if displayed_count == 0:
        template = get_theme_template(theme)
        fig = px.scatter(template=template)
        fig.add_annotation(
            text="No valid data found",
            xref="paper",
            yref="paper",
            x=0.5,
            y=0.5,
            showarrow=False,
            font={"size": 16},
        )
        fig.update_xaxes(visible=False)
        fig.update_yaxes(visible=False)
        data_info = {"displayed_count": 0, "total_count": total_count}
        return fig, data_info

    # Compute center and zoom - reuse stored values on re-renders to prevent
    # viewport jumping when filters reduce the visible point set
    stored_center = (existing_metadata or {}).get("center")
    stored_zoom = (existing_metadata or {}).get("zoom")

    # Bounds of what is plotted, forwarded to the client so it can redo the fit
    # against the container it measured. Left None whenever the viewport did
    # not come from the data: an authored default or a viewport carried across
    # a filter change is a deliberate choice, and re-fitting would discard it.
    fit_bounds: dict[str, float] | None = None

    if default_center and default_zoom is not None:
        center = default_center
        zoom = default_zoom
    elif stored_center and stored_zoom is not None:
        # Re-render after filtering: keep the original viewport
        center = stored_center
        zoom = stored_zoom
    else:
        # First render: compute from data extent
        if map_type == "choropleth_map" and geojson_data:
            center, zoom, fit_bounds = _compute_geojson_center_zoom(geojson_data)
        elif lat_column in pandas_df.columns and lon_column in pandas_df.columns:
            lats = pandas_df[lat_column].tolist()
            lons = pandas_df[lon_column].tolist()
            center, zoom, fit_bounds = _compute_auto_zoom(lats, lons)
        else:
            center, zoom = {"lat": 0.0, "lon": 0.0}, 2
        if default_zoom is not None:
            zoom = default_zoom
            fit_bounds = None
        if default_center is not None:
            center = default_center
            fit_bounds = None

    # Lock color mapping so palette doesn't shift when data is filtered
    # Priority: existing_metadata > trigger_data > dict_kwargs > auto-generated
    locked_map = (existing_metadata or {}).get("color_discrete_map")
    color_discrete_map = (
        locked_map
        or trigger_data.get("color_discrete_map")
        or extra_kwargs.get("color_discrete_map")
    )
    # The dashboard's colours for the colour column, so a category is drawn on
    # the map in the colour every other tile gives it. A locked map already
    # carries them from the render that locked it.
    dashboard_map = {} if locked_map else _dashboard_column_colors(category_colors, color_column)
    if (
        (dashboard_map or not color_discrete_map)
        and color_column
        and color_column in pandas_df.columns
    ):
        unique_vals = sorted(pandas_df[color_column].dropna().unique().tolist(), key=str)
        # The brand colorway when the instance has one, else the default depictio
        # palette: a map's categories and the figures beside it share colours.
        palette = _fallback_palette(theme)
        auto_map = {str(v): palette[i % len(palette)] for i, v in enumerate(unique_vals)}
        if dashboard_map:
            from depictio.api.v1.services.figure.figure_builder import merge_category_colors

            # Under the component's own map, value by value, as figures get
            # them; a value neither names keeps its palette slot.
            color_discrete_map = merge_category_colors(
                {color_column: {**auto_map, **dashboard_map}},
                {"color": color_column, "color_discrete_map": color_discrete_map},
            )["color_discrete_map"]
            # Left in, the component's own map would replace the merged one
            # when ``extra_kwargs`` is laid over the Plotly kwargs.
            extra_kwargs = {k: v for k, v in extra_kwargs.items() if k != "color_discrete_map"}
        else:
            color_discrete_map = auto_map

    # Build kwargs common to all map types
    # NOTE: opacity is NOT passed here — px.scatter_map opacity interacts with
    # size encoding and produces uneven marker transparency. Instead we force
    # uniform marker.opacity via update_traces after figure creation.
    common_kwargs: dict[str, Any] = {
        "map_style": map_style,
        "zoom": zoom,
        "center": center,
    }

    try:
        if map_type == "density_map":
            fig = _render_density_map(
                pandas_df,
                lat_column=lat_column,
                lon_column=lon_column,
                z_column=z_column,
                radius=radius,
                extra_kwargs=extra_kwargs,
                **common_kwargs,
            )
        elif map_type == "choropleth_map":
            fig = _render_choropleth_map(
                pandas_df,
                geojson_data=geojson_data,
                geojson_url=geojson_url,
                locations_column=locations_column or "",
                featureidkey=featureidkey,
                color_column=color_column,
                hover_columns=hover_columns,
                choropleth_aggregation=choropleth_aggregation,
                color_continuous_scale=color_continuous_scale,
                range_color=range_color,
                opacity=opacity,
                extra_kwargs=extra_kwargs,
                color_discrete_map=color_discrete_map if dashboard_map else None,
                **common_kwargs,
            )
        else:
            if map_type != "scatter_map":
                logger.warning(f"Unsupported map_type: {map_type}, falling back to scatter_map")
            fig = _render_scatter_map(
                pandas_df,
                lat_column=lat_column,
                lon_column=lon_column,
                color_column=color_column,
                size_column=size_column,
                hover_columns=hover_columns,
                text_column=text_column,
                size_max=size_max,
                selection_enabled=selection_enabled,
                selection_column=selection_column,
                extra_kwargs=extra_kwargs,
                opacity=opacity,
                color_discrete_map=color_discrete_map,
                **common_kwargs,
            )

        # Common layout updates
        # map.uirevision preserves the user's current pan/zoom/bearing/pitch
        # across re-renders.  This is map-viewport-specific and does NOT
        # preserve trace selection state (we clear that with selectedpoints=None).
        layout_kwargs: dict[str, Any] = {
            # The theme's template, as every other figure gets: without it the
            # map kept Plotly's default one, whose dark-navy text (legend,
            # hover) was unreadable on a dark page.
            "template": get_theme_template(theme),
            "margin": {"l": 0, "r": 0, "t": 30 if title else 0, "b": 0},
            "paper_bgcolor": "rgba(0,0,0,0)",
            "map": {"uirevision": "preserve"},
        }
        if title:
            layout_kwargs["title"] = {
                "text": title,
                "x": 0.5,
                "xanchor": "center",
                "font": {"size": 14},
            }
        fig.update_layout(**layout_kwargs)

    except Exception as e:
        logger.error(f"Map rendering failed: {e}", exc_info=True)
        # The fallback figure carries an annotation and no map subplot at all,
        # so there is nothing for a client-side re-fit to act on.
        fit_bounds = None
        template = get_theme_template(theme)
        fig = go.Figure()
        fig.update_layout(template=template)
        fig.add_annotation(
            text=f"Map error: {e}",
            xref="paper",
            yref="paper",
            x=0.5,
            y=0.5,
            showarrow=False,
            font={"size": 14, "color": "red"},
        )
        fig.update_xaxes(visible=False)
        fig.update_yaxes(visible=False)

    data_info = {
        "displayed_count": displayed_count,
        "total_count": total_count,
        "center": center,
        "zoom": zoom,
        "fit": _fit_payload(fit_bounds),
        "color_discrete_map": color_discrete_map,
    }

    return fig, data_info


def _merge_extra_kwargs(kwargs: dict[str, Any], extra_kwargs: dict) -> None:
    """Merge non-None extra kwargs into the Plotly Express kwargs dict."""
    for k, v in extra_kwargs.items():
        if v is not None:
            kwargs[k] = v


def _render_scatter_map(
    df: Any,
    lat_column: str,
    lon_column: str,
    color_column: str | None,
    size_column: str | None,
    hover_columns: list[str],
    text_column: str | None,
    size_max: int,
    selection_enabled: bool,
    selection_column: str | None,
    extra_kwargs: dict,
    opacity: float = 1.0,
    color_discrete_map: dict[str, str] | None = None,
    **common_kwargs: Any,
) -> Any:
    """Render a scatter_map figure."""
    import plotly.express as px

    kwargs: dict[str, Any] = {
        "data_frame": df,
        "lat": lat_column,
        "lon": lon_column,
        "size_max": size_max,
        **common_kwargs,
    }

    if color_column and color_column in df.columns:
        kwargs["color"] = color_column
        if color_discrete_map:
            kwargs["color_discrete_map"] = color_discrete_map
    if size_column and size_column in df.columns:
        kwargs["size"] = size_column
    if text_column and text_column in df.columns:
        kwargs["text"] = text_column
    if hover_columns:
        valid_hover = [c for c in hover_columns if c in df.columns]
        if valid_hover:
            kwargs["hover_data"] = valid_hover

    # Inject selection_column into custom_data.
    #
    # Stringified, and passed as an array rather than a column name: plotly.py
    # >= 6 serialises a *numeric* custom_data column as a base64 typed array
    # (``{"dtype": "i1", "bdata": ..., "shape": ...}``) instead of a nested
    # list, and the viewer reads ``customdata`` straight off the trace to
    # decide which points to highlight. It compares with ``String(...)``
    # anyway, so text is the shape both ends already agree on. Passing an
    # array-like keeps the column out of the hovertemplate.
    if selection_enabled and selection_column and selection_column in df.columns:
        kwargs["custom_data"] = [df[selection_column].astype(str)]

    _merge_extra_kwargs(kwargs, extra_kwargs)

    fig = px.scatter_map(**kwargs)

    # Force uniform marker opacity (px.scatter_map varies it with size encoding)
    # When no size column is used, set a visible default marker size
    marker_updates: dict[str, Any] = {"opacity": opacity}
    if not size_column:
        marker_updates["size"] = size_max
    fig.update_traces(marker=marker_updates)

    # Enable selection mode — keep pan as default drag, lasso available in toolbar
    if selection_enabled:
        fig.update_layout(
            clickmode="event+select",
            dragmode="pan",
        )

    return fig


def _render_density_map(
    df: Any,
    lat_column: str,
    lon_column: str,
    z_column: str | None,
    radius: int | None,
    extra_kwargs: dict,
    **common_kwargs: Any,
) -> Any:
    """Render a density_map figure."""
    import plotly.express as px

    kwargs: dict[str, Any] = {
        "data_frame": df,
        "lat": lat_column,
        "lon": lon_column,
        **common_kwargs,
    }

    if z_column and z_column in df.columns:
        kwargs["z"] = z_column
    if radius is not None:
        kwargs["radius"] = radius

    _merge_extra_kwargs(kwargs, extra_kwargs)

    return px.density_map(**kwargs)


def _aggregate_by_location(
    df: Any,
    locations_column: str,
    value_column: str | None,
    aggregation: str | None,
) -> tuple[Any, str | None]:
    """One row per location: ``aggregation`` of ``value_column``.

    Returns the frame to plot and the column that carries the value. Without an
    aggregation, or one that needs a value column the frame lacks (every one but
    ``count``), the frame comes back untouched. ``count`` with no value column counts rows per
    location into a ``count`` column, so nothing about the author's own
    columns is overwritten.
    """
    if not aggregation or locations_column not in df.columns:
        return df, value_column
    if aggregation == "count":
        if value_column and value_column in df.columns:
            # Non-null values per location.
            out = df.groupby(locations_column, as_index=False).agg(
                **{value_column: (value_column, "count")}
            )
            return out, value_column
        count_name = "count" if "count" != locations_column else "count_"
        out = (
            df.groupby(locations_column, as_index=False).size().rename(columns={"size": count_name})
        )
        return out, count_name
    if aggregation == "mode":
        if value_column and value_column in df.columns:
            return _mode_by_location(df, locations_column, value_column), value_column
        return df, value_column
    if value_column and value_column in df.columns:
        # sum, mean, min, max
        out = df.groupby(locations_column, as_index=False).agg(
            **{value_column: (value_column, aggregation)}
        )
        return out, value_column
    return df, value_column


def _mode_by_location(df: Any, locations_column: str, value_column: str) -> Any:
    """The most frequent non-null ``value_column`` per location, as text.

    A tie goes to the value that sorts first (case-insensitively, then as
    written), so the same rows always paint the same colour whatever order the
    table returned them in. A location whose values are all null is left out:
    it has no category to show.
    """
    sub = df[[locations_column, value_column]].dropna(subset=[value_column])
    if sub.empty:
        return sub.iloc[0:0]
    sub = sub.assign(**{value_column: sub[value_column].astype(str)})
    counts = sub.groupby([locations_column, value_column]).size().reset_index(name="__n")
    counts["__fold"] = counts[value_column].str.casefold()
    counts = counts.sort_values(
        [locations_column, "__n", "__fold", value_column],
        ascending=[True, False, True, True],
        kind="mergesort",
    )
    out = counts.drop_duplicates(subset=[locations_column], keep="first")
    return out[[locations_column, value_column]].reset_index(drop=True)


#: How many distinct unmatched values travel to the viewer. The count is exact;
#: the list is for the author to recognise the pattern, not an audit log.
_UNMATCHED_LIST_MAX = 100


def _free_name(df: Any, base: str) -> str:
    """``base``, or ``base_`` repeated until no column of ``df`` has that name."""
    name = base
    while name in df.columns:
        name += "_"
    return name


def _empty_country_figure(theme: str, text: str) -> Any:
    """A placeholder figure carrying one line of text, in the theme's template."""
    import plotly.graph_objects as go

    fig = go.Figure()
    fig.update_layout(template=get_theme_template(theme), paper_bgcolor="rgba(0,0,0,0)")
    fig.add_annotation(
        text=text,
        xref="paper",
        yref="paper",
        x=0.5,
        y=0.5,
        showarrow=False,
        font={"size": 16},
    )
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    return fig


#: How each ``geo_scope`` frames the one world outline every country map draws
#: on (``countries.GEO_RESOLUTION``): a projection and a lon/lat window. Not
#: Plotly's own ``geo.scope``: that swaps in a per-continent file holding only
#: that continent, so Europe floated over a void with North Africa and the
#: Middle East cut away, and every scope would be one more outline to bundle.
#: Here the neighbours stay, as no-data land, and the window crops them.
_GEO_FRAMES: dict[str, dict[str, Any]] = {
    # Robinson: the compromise world projection of atlases. Equal Earth keeps
    # areas true but flattens the north (Alaska, Canada, Russia read squashed);
    # Robinson gives them back their height for a little area distortion.
    # Antarctica is cropped: it never carries data and takes a fifth of the
    # height.
    "world": {
        "projection": {"type": "robinson"},
        "lataxis": {"range": [-57, 84]},
        "lonaxis": {"range": [-170, 190]},
    },
    # Lambert conformal conic, the projection European statistical maps use:
    # Iceland to Cyprus, Lisbon to Moscow, North Africa's coast and Anatolia as
    # context rather than subject. No further east: past Moscow the frame was
    # Russian and Kazakh steppe that most European data leaves grey.
    "europe": {
        "projection": {"type": "conic conformal", "rotation": {"lon": 11}, "parallels": [43, 62]},
        "lonaxis": {"range": [-25, 45]},
        "lataxis": {"range": [33.5, 71.5]},
    },
    "africa": {
        "projection": {"type": "mercator"},
        "lonaxis": {"range": [-20, 54]},
        "lataxis": {"range": [-36, 38]},
    },
    "asia": {
        "projection": {"type": "mercator"},
        "lonaxis": {"range": [26, 150]},
        "lataxis": {"range": [-11, 56]},
    },
    "north america": {
        "projection": {
            "type": "conic conformal",
            "rotation": {"lon": -100},
            "parallels": [29.5, 45.5],
        },
        "lonaxis": {"range": [-168, -52]},
        "lataxis": {"range": [7, 74]},
    },
    "south america": {
        "projection": {"type": "mercator"},
        "lonaxis": {"range": [-88, -33]},
        "lataxis": {"range": [-56, 13]},
    },
}

#: Mercator grows without bound towards the poles: past these latitudes a
#: world map is mostly Greenland and Antarctica, so its window stops there.
_MERCATOR_LAT = (-55.0, 75.0)


def _geo_frame(geo_scope: str, geo_projection: str | None = "auto") -> dict[str, Any]:
    """The frame of ``geo_scope`` drawn in ``geo_projection``.

    ``auto`` (or anything unknown) keeps the scope's own projection. A named
    one replaces it, turned to the middle of the window on a region so the
    region is not drawn at the projection's sheared edge; Mercator also clamps
    the latitudes to ``_MERCATOR_LAT``.
    """
    frame = _GEO_FRAMES.get(geo_scope) or _GEO_FRAMES["world"]
    if not geo_projection or geo_projection == "auto" or geo_projection not in _PROJECTIONS:
        return frame
    projection: dict[str, Any] = {"type": geo_projection}
    lon_lo, lon_hi = frame["lonaxis"]["range"]
    lat_lo, lat_hi = frame["lataxis"]["range"]
    if geo_scope != "world" and geo_scope in _GEO_FRAMES:
        projection["rotation"] = {"lon": round((lon_lo + lon_hi) / 2)}
    if geo_projection == "mercator":
        lat_lo, lat_hi = max(lat_lo, _MERCATOR_LAT[0]), min(lat_hi, _MERCATOR_LAT[1])
    return {
        "projection": projection,
        "lonaxis": {"range": [lon_lo, lon_hi]},
        "lataxis": {"range": [lat_lo, lat_hi]},
    }


#: The projections ``geo_projection`` may name (``MAP_GEO_PROJECTIONS`` less ``auto``).
_PROJECTIONS = frozenset({"robinson", "natural earth", "equal earth", "mercator"})

#: Named colour scales that run from (near) white to one deep hue. Their first
#: stops vanish into the page and into the no-data grey, so the light end is
#: trimmed; on a dark page the ramp is reversed, so the largest value is the one
#: that stands out against the background, not the one that sinks into it.
_SINGLE_HUE_SCALES = frozenset(
    {"blues", "greens", "greys", "oranges", "purples", "reds", "teal", "purp", "emrld", "burg"}
)
_SINGLE_HUE_TRIM = 0.14

#: The values of ``color_continuous_scale`` that pick the palette's own ramps.
THEME_SEQUENTIAL = "theme_sequential"
THEME_DIVERGING = "theme_diverging"


def _hex_mix(a: str, b: str, t: float) -> str:
    """``a`` moved ``t`` of the way to ``b`` (both ``#RRGGBB``)."""
    ra, ga, ba = (int(a[i : i + 2], 16) for i in (1, 3, 5))
    rb, gb, bb = (int(b[i : i + 2], 16) for i in (1, 3, 5))
    return "#{:02X}{:02X}{:02X}".format(
        round(ra + (rb - ra) * t), round(ga + (gb - ga) * t), round(ba + (bb - ba) * t)
    )


def _brand_plots() -> Any:
    """The instance brand's plot colours, or None."""
    try:
        from depictio.api.v1.services.branding import resolve_effective_brand_theme

        return resolve_effective_brand_theme().plots
    except Exception:
        return None


def _country_colorscale(name: str | None, theme: str) -> tuple[Any, bool]:
    """The colour scale a quantitative country map uses, and whether it diverges.

    Unset or ``theme_sequential``: the palette's (or the brand's) sequential
    ramp without its first stop, which is the page colour and would read as
    "no data". ``theme_diverging``: the palette's diverging ramp. A single-hue
    Plotly scale is trimmed and flipped for the theme; any other name goes to
    Plotly as written (Viridis, Cividis...).
    """
    plots = _brand_plots()
    dark = theme == "dark"
    if not name or name == THEME_SEQUENTIAL:
        brand = plots and ((dark and plots.sequential_dark) or plots.sequential)
        ramp = list(brand or palettes.sequential(None, theme))
        # The first stop is the page colour; on a dark page the second still sits
        # at the no-data grey's lightness, so the low end starts one stop later.
        skip = 2 if dark else 1
        return palettes.colorscale(ramp[skip:] if len(ramp) > skip + 1 else ramp), False
    if name == THEME_DIVERGING:
        palette_id = getattr(plots, "palette", None) if plots else None
        return palettes.colorscale(palettes.diverging(palette_id, theme)), True
    reversed_ = name.endswith("_r")
    base = name[:-2] if reversed_ else name
    if base.lower() in _SINGLE_HUE_SCALES:
        import plotly.colors as pc

        try:
            stops = pc.get_colorscale(base)
        except Exception:
            return name, False
        n = 9
        colors = pc.sample_colorscale(
            stops, [_SINGLE_HUE_TRIM + (1 - _SINGLE_HUE_TRIM) * i / (n - 1) for i in range(n)]
        )
        if dark != reversed_:
            colors = colors[::-1]
        return palettes.colorscale(colors), False
    return name, False


def _value_label(value_column: str | None, aggregation: str | None, labels: dict) -> str:
    """What the colour means, for the colour bar / legend title and the tooltip.

    The author's own ``labels`` entry (``dict_kwargs.labels``, as Plotly
    Express reads it) wins; else the aggregation and the column.
    """
    if not value_column:
        return "Rows"
    if value_column in labels:
        return str(labels[value_column])
    prefix = {
        "count": "Count of",
        "sum": "Total",
        "mean": "Mean",
        "min": "Min",
        "max": "Max",
        "mode": "Most frequent",
    }.get(aggregation or "")
    return f"{prefix} {value_column}" if prefix else value_column


def _is_numeric(series: Any) -> bool:
    """Whether a pandas column holds numbers (booleans are categories here).

    Read off the dtype's kind rather than ``pandas.api.types``: no import here,
    so two first renders in parallel threads cannot race on a half-initialised
    pandas (seen as ``partially initialized module 'pandas'`` under uvicorn).
    """
    kind = getattr(getattr(series, "dtype", None), "kind", "")
    return kind in ("i", "u", "f")


#: Value labels printed on a country map: the N countries with the largest
#: values, so the numbers a reader looks for first need no hover. More on a
#: region (its countries are bigger on screen) than on the world.
_DIRECT_LABELS = {"world": 5, "europe": 8}
_DIRECT_LABELS_DEFAULT = 6
#: A country takes a label only if its largest polygon covers at least this
#: share of the frame's area (``countries.LABEL_POINTS``): Luxembourg on a world
#: map would carry a number wider than itself, spilling over its neighbours.
_LABEL_MIN_AREA_SHARE = 0.0015
#: Two labels closer than this (as a share of the frame's width / height) would
#: overlap: the smaller value gives way.
_LABEL_GAP = (0.075, 0.05)


def _ordinal(n: int) -> str:
    """``1st``, ``2nd``, ``3rd``, ``11th``, ``22nd``."""
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _nice_step(span: float, target: int) -> float:
    """A 1 / 2 / 2.5 / 5 x 10^k step cutting ``span`` into about ``target`` parts."""
    raw = span / max(target, 1)
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if m * mag >= raw:
            return m * mag
    return 10 * mag


def _value_ticks(lo: float, hi: float, integer: bool) -> tuple[list[float], str, str]:
    """Ticks for a horizontal colour bar, and formats for when the author set none.

    The two ends are always ticks, so the bar reads "from min to max"; rounded
    steps fill the middle and give way where they would crowd an end. Returns
    ``(tickvals, tick format, hover format)``: d3 formats Plotly applies to the
    ticks and the tooltip, the tooltip one decimal finer.
    """
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
        v = lo if math.isfinite(lo) else 0.0
        return [v], ",.0f" if integer or abs(v) >= 100 else ",.2~f", ",.3~f"
    span = hi - lo
    step = _nice_step(span, 5)
    if integer:
        step = max(step, 1.0)
    first = math.ceil(lo / step) * step
    inner = []
    k = 0
    while first + k * step < hi and k < 50:
        v = round(first + k * step, 12)
        if v - lo > 0.15 * span and hi - v > 0.15 * span:
            inner.append(v)
        k += 1
    decimals = 0 if integer else max(0, -math.floor(math.log10(step)))
    if not integer and round(step / 10 ** math.floor(math.log10(step)), 6) == 2.5:
        decimals += 1
    return [lo, *inner, hi], f",.{decimals}f", f",.{decimals + 1}~f"


def _frame_window(
    geo_scope: str, geo_projection: str | None = "auto"
) -> tuple[tuple[float, float], tuple[float, float]]:
    """The lon and lat ranges ``geo_scope`` frames in ``geo_projection``."""
    frame = _geo_frame(geo_scope, geo_projection)
    lon_lo, lon_hi = frame["lonaxis"]["range"]
    lat_lo, lat_hi = frame["lataxis"]["range"]
    return (lon_lo, lon_hi), (lat_lo, lat_hi)


def _in_window(lon: float, lo: float, hi: float) -> float | None:
    """``lon`` moved by whole turns into ``[lo, hi]``, or None if it never lands."""
    for shift in (0.0, 360.0, -360.0):
        if lo <= lon + shift <= hi:
            return lon + shift
    return None


def _direct_label_codes(
    values: dict[str, float],
    geo_scope: str,
    points: dict[str, tuple[float, float, float]],
    geo_projection: str | None = "auto",
) -> list[str]:
    """The countries whose value is printed on the map, largest value first.

    The top ``_DIRECT_LABELS`` values among the countries whose label point
    lies inside the frame; of those, the ones big enough on this frame to hold
    a label and not crowding a label already placed. A country skipped for
    size or crowding is not replaced by the next one down: the labels name the
    top values or nothing.
    """
    (lon_lo, lon_hi), (lat_lo, lat_hi) = _frame_window(geo_scope, geo_projection)
    width = lon_hi - lon_lo
    height = lat_hi - lat_lo
    frame_area = width * (math.sin(math.radians(lat_hi)) - math.sin(math.radians(lat_lo)))
    frame_area *= 180 / math.pi
    n = _DIRECT_LABELS.get(geo_scope, _DIRECT_LABELS_DEFAULT)
    # The top values of the countries this frame shows: on a Europe map the
    # United States' total is not one of the numbers a reader is looking at.
    visible: list[tuple[str, float, float, float]] = []
    for code, value in values.items():
        point = points.get(code)
        if point is None:
            continue
        lat, lon, area = point
        lon_in = _in_window(lon, lon_lo, lon_hi)
        if lon_in is not None and lat_lo <= lat <= lat_hi:
            visible.append((code, value, lat, lon_in))
    ranked = sorted(visible, key=lambda v: (-v[1], v[0]))[:n]
    placed: list[tuple[float, float]] = []
    out: list[str] = []
    for code, _, lat, lon_in in ranked:
        area = points[code][2]
        if area < _LABEL_MIN_AREA_SHARE * frame_area:
            continue
        if any(
            abs(lon_in - px_) / width < _LABEL_GAP[0] and abs(lat - py_) / height < _LABEL_GAP[1]
            for px_, py_ in placed
        ):
            continue
        placed.append((lon_in, lat))
        out.append(code)
    return out


def _rgb(color: str) -> tuple[float, float, float]:
    """``#RRGGBB`` or ``rgb(r, g, b)`` as 0-255 floats."""
    c = color.strip()
    if c.startswith("#"):
        r, g, b = (float(int(c[i : i + 2], 16)) for i in (1, 3, 5))
        return r, g, b
    r, g, b = (float(p) for p in c[c.index("(") + 1 : c.index(")")].split(",")[:3])
    return r, g, b


def _luminance(rgb: tuple[float, float, float]) -> float:
    """WCAG relative luminance."""

    def lin(v: float) -> float:
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = (lin(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: float, b: float) -> float:
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def _fill_at(scale: Any, t: float) -> str:
    """The colour ``scale`` (a name or ``[[pos, colour], ...]``) paints at ``t``."""
    import plotly.colors as pc

    stops = pc.get_colorscale(scale) if isinstance(scale, str) else scale
    return pc.sample_colorscale(stops, [min(max(t, 0.0), 1.0)], colortype="rgb")[0]


def _label_inks() -> tuple[str, str]:
    """The two inks a label inside a coloured fill takes: near-black and white.

    The same two in both themes (the fill, not the page, is the background),
    read off the light chrome: its hover text and its surface.
    """
    light = palettes.chrome("light")
    return light["hover_text"], light["surface"]


def _mode_shares(df: Any, locations_column: str, value_column: str) -> dict[str, str]:
    """Per location, how much of it its most frequent value holds: "3 of 5 rows (60%)".

    Counted the way ``_mode_by_location`` picks the value (non-null rows, the
    same tie rule), so the share always describes the colour shown.
    """
    sub = df[[locations_column, value_column]].dropna(subset=[value_column])
    if sub.empty:
        return {}
    sub = sub.assign(**{value_column: sub[value_column].astype(str)})
    totals = sub.groupby(locations_column).size()
    top = _mode_by_location(sub, locations_column, value_column)
    counts = sub.groupby([locations_column, value_column]).size()
    out: dict[str, str] = {}
    for loc, value in zip(top[locations_column], top[value_column], strict=True):
        n = int(counts.get((loc, value), 0))
        total = int(totals.get(loc, 0))
        if total:
            noun = "row" if total == 1 else "rows"
            out[loc] = f"{n} of {total} {noun} ({n / total:.0%})"
    return out


def _add_direct_labels(
    fig: Any,
    go: Any,
    plot_df: Any,
    iso_col: str,
    value_column: str,
    geo_scope: str,
    scale: Any,
    color_range: tuple[float, float],
    opacity: float,
    surface: str,
    value_format: str,
    geo_projection: str | None = "auto",
) -> list[str]:
    """Print the top values on their countries (``_direct_label_codes``).

    Each label is near-black or white, whichever contrasts more with the fill
    under it (the fill blended with the page by the map's opacity), with a
    soft halo in that fill, so a border crossing the number does not cut it.
    Returns the ISO3 codes labelled.
    """
    from depictio.api.v1.services.map.countries import LABEL_POINTS

    values: dict[str, float] = {}
    for code, value in zip(plot_df[iso_col], plot_df[value_column], strict=True):
        if value == value and value is not None:
            v = float(value)
            values[code] = max(v, values.get(code, v))
    codes = _direct_label_codes(values, geo_scope, LABEL_POINTS, geo_projection)
    if not codes:
        return []
    lo, hi = color_range
    dark_ink, light_ink = _label_inks()
    page = _rgb(surface)
    lats, lons, nums, inks, halos = [], [], [], [], []
    for code in codes:
        lat, lon, _ = LABEL_POINTS[code]
        t = (values[code] - lo) / (hi - lo) if hi > lo else 0.5
        fill = _rgb(_fill_at(scale, t))
        seen = tuple(f * opacity + p * (1 - opacity) for f, p in zip(fill, page, strict=True))
        lum = _luminance((seen[0], seen[1], seen[2]))
        dark_c = _contrast(lum, _luminance(_rgb(dark_ink)))
        light_c = _contrast(lum, _luminance(_rgb(light_ink)))
        fill_css = "rgb({:.0f},{:.0f},{:.0f})".format(*seen)
        lats.append(lat)
        lons.append(lon)
        nums.append(values[code])
        inks.append(dark_ink if dark_c >= light_c else light_ink)
        halos.append(f"0 0 2px {fill_css}, 0 0 3px {fill_css}")
    fmt = f":{value_format}" if value_format else ""
    fig.add_trace(
        go.Scattergeo(
            lat=lats,
            lon=lons,
            mode="text",
            customdata=nums,
            texttemplate=f"%{{customdata{fmt}}}",
            textfont={"size": 10, "color": inks, "shadow": halos, "weight": 600},
            hoverinfo="skip",
            showlegend=False,
            name="labels",
        )
    )
    return codes


def _render_country_map(
    df: Any,
    locations_column: str,
    location_mode: str,
    color_column: str | None,
    hover_columns: list[str],
    choropleth_aggregation: str | None,
    color_continuous_scale: str | None,
    range_color: list[float] | None,
    opacity: float,
    extra_kwargs: dict,
    title: str | None,
    theme: str,
    total_count: int,
    geo_scope: str = "world",
    geo_projection: str = "auto",
    value_format: str | None = None,
    color_discrete_map: dict[str, str] | None = None,
    category_colors: dict | None = None,
) -> tuple[Any, dict]:
    """Render a country map from a column of country codes or names.

    Plotly ships the country geometry, so there is no GeoJSON and no tile
    layer: this is ``px.choropleth`` (a ``geo`` subplot) with
    ``locationmode="ISO-3"``. Locations are resolved to ISO3 here, first, so
    ``USA`` and ``United States`` aggregate together and the values that match
    no country can be handed back (``data_info["unmatched_locations"]``)
    instead of vanishing inside Plotly.

    Quantitative (a number per country): a continuous scale, the palette's
    sequential ramp unless the component names one, under a thin colour bar.
    Qualitative (``choropleth_aggregation="mode"``, or a text value column):
    one colour per category from the dashboard's categorical palette, pinned
    category colours first, values past the palette folded into "Other", a
    legend under the map. ``geo_scope`` frames a region of the same world
    outline (``_GEO_FRAMES``).

    Without a ``color_column`` (or with ``choropleth_aggregation="count"``)
    the value drawn is the number of rows per country.
    """
    import plotly.express as px

    from depictio.api.v1.services.map.countries import (
        GEO_RESOLUTION,
        WORLD_OUTLINE_ISO3,
        country_name,
        in_scope,
        resolve_locations,
    )

    if geo_scope not in _GEO_FRAMES:
        geo_scope = "world"
    if geo_projection not in _PROJECTIONS:
        geo_projection = "auto"
    data_info: dict[str, Any] = {
        "displayed_count": 0,
        "total_count": total_count,
        # No viewport to remember or to re-fit: a geo subplot frames itself.
        "center": None,
        "zoom": None,
        "fit": None,
        "color_discrete_map": None,
        "location_mode": location_mode,
        "geo_scope": geo_scope,
        "geo_projection": geo_projection,
        "unmatched_locations": [],
        "unmatched_total": 0,
        "undrawn_locations": [],
        "undrawn_total": 0,
        "out_of_scope_total": 0,
    }
    if locations_column not in df.columns:
        data_info["error"] = f"Column '{locations_column}' not found"
        return _empty_country_figure(theme, f"Column '{locations_column}' not found"), data_info

    iso_col = _free_name(df, "iso3")
    name_col = _free_name(df, "country")
    raw_values = df[locations_column].tolist()
    iso3, unmatched = resolve_locations(raw_values, location_mode)
    # A region scope is about its own countries: the rest of its window (Egypt
    # and Israel under Europe) stays no-data grey, with no value, no colour and
    # no share of any count, legend or colour range. The world takes them all.
    out_of_scope = {code for code in iso3 if code is not None and not in_scope(code, geo_scope)}
    data_info["out_of_scope_total"] = len(out_of_scope)
    if out_of_scope:
        iso3 = [None if code in out_of_scope else code for code in iso3]
    data_info["unmatched_total"] = len(unmatched)
    data_info["unmatched_locations"] = unmatched[:_UNMATCHED_LIST_MAX]
    # Matched, but with no shape on the outline Plotly draws on (Gibraltar,
    # Tuvalu, Reunion...): Plotly drops those silently, so they are listed too.
    undrawn = list(
        dict.fromkeys(
            str(value).strip()
            for value, code in zip(raw_values, iso3, strict=True)
            if code is not None and code not in WORLD_OUTLINE_ISO3
        )
    )
    data_info["undrawn_total"] = len(undrawn)
    data_info["undrawn_locations"] = undrawn[:_UNMATCHED_LIST_MAX]

    matched = df.assign(**{iso_col: iso3}).dropna(subset=[iso_col])
    displayed_count = len(matched)
    data_info["displayed_count"] = displayed_count
    if displayed_count == 0:
        if unmatched:
            text = "No country matched"
        elif out_of_scope:
            text = "No country in this region"
        else:
            text = "No valid data found"
        return _empty_country_figure(theme, text), data_info

    # Rows per country when nothing says what to draw; an explicit value column
    # with no aggregation is left as the author wrote it.
    aggregation = choropleth_aggregation or (None if color_column else "count")
    if color_column and color_column not in matched.columns:
        color_column = None
        aggregation = aggregation or "count"
    # A text column under no aggregation, or under one only numbers take (sum,
    # mean...), is a category: its most frequent value per country.
    if (
        color_column
        and aggregation not in ("count", "mode")
        and not _is_numeric(matched[color_column])
    ):
        aggregation = "mode"
    plot_df, value_column = _aggregate_by_location(matched, iso_col, color_column, aggregation)
    plot_df = plot_df.assign(**{name_col: plot_df[iso_col].map(country_name)})
    data_info["matched_countries"] = int(plot_df[iso_col].nunique())
    has_value = bool(value_column and value_column in plot_df.columns)
    qualitative = has_value and (aggregation == "mode" or not _is_numeric(plot_df[value_column]))
    data_info["value_kind"] = "qualitative" if qualitative else "quantitative"

    extra = dict(extra_kwargs or {})
    labels = extra.get("labels") if isinstance(extra.get("labels"), dict) else {}
    label = _value_label(value_column if color_column else None, aggregation, labels or {})
    chrome = palettes.chrome(theme)
    surface = chrome["surface"]
    # Land the data never mentions: the "no data" grey, pulled towards the page
    # so it recedes behind every coloured country instead of competing with
    # the light end of the scale.
    no_data = _hex_mix(palettes.semantic("na", theme), surface, 0.1 if theme == "dark" else 0.45)

    kwargs: dict[str, Any] = {
        "data_frame": plot_df,
        "locations": iso_col,
        "locationmode": "ISO-3",
        "hover_name": name_col,
    }
    valid_hover = [c for c in hover_columns or [] if c in plot_df.columns and c != value_column]
    if valid_hover:
        kwargs["hover_data"] = valid_hover
    if has_value:
        kwargs["color"] = value_column
    #: Category name -> countries it colours, for the legend chips.
    category_counts: dict[str, int] = {}
    # Number of customdata slots ahead of the author's hover columns.
    hover_offset = 0
    tick_fmt = hover_fmt = value_format or ""
    ticks: list[float] = []
    color_range: tuple[float, float] | None = None
    scale: Any = None
    if qualitative and value_column:
        pinned = {
            **_dashboard_column_colors(category_colors, color_column),
            **{str(k): v for k, v in (color_discrete_map or {}).items() if isinstance(v, str)},
        }
        values = plot_df[value_column].astype(str)
        mapping = palettes.assign_colors(
            values.tolist(), pinned=pinned, palette=_fallback_palette(theme), mode=theme
        )
        # Past the palette's last slot every value shares the remainder grey:
        # drawn as one "Other" entry, not a legend of identical swatches. The
        # tooltip still names the country's own value.
        remainder = palettes.semantic("other", theme).lower()
        folded = {
            v
            for v, c in mapping.items()
            if c.lower() == remainder and v not in pinned and palettes.reserved_kind(v) is None
        }
        shown_col = _free_name(plot_df, "category")
        plot_df = plot_df.assign(**{shown_col: values.where(~values.isin(folded), "Other")})
        if folded:
            mapping = {k: v for k, v in mapping.items() if k not in folded}
            mapping["Other"] = palettes.semantic("other", theme)
        category_counts = {str(k): int(v) for k, v in plot_df[shown_col].value_counts().items()}
        # Chips by how many countries each colour covers, the largest first: the
        # legend then reads as the map's summary. Ties alphabetically; Other last.
        category_order = palettes.order_with_remainder_last(
            sorted(
                category_counts,
                key=lambda s: (s == "Other", -category_counts[s], s.casefold(), s),
            )
        )
        # How dominant the colour is in its country: "3 of 5 rows (60%)".
        share_col = _free_name(plot_df, "share")
        plot_df = plot_df.assign(
            **{share_col: plot_df[iso_col].map(_mode_shares(matched, iso_col, color_column))}
        )
        kwargs.update(
            data_frame=plot_df,
            color=shown_col,
            color_discrete_map=mapping,
            category_orders={shown_col: category_order},
            hover_data=[value_column, share_col, *valid_hover],
        )
        hover_offset = 2
        data_info["color_discrete_map"] = mapping
    else:
        scale, diverging = _country_colorscale(color_continuous_scale, theme)
        kwargs["color_continuous_scale"] = scale
        if has_value and value_column:
            numbers = plot_df[value_column].astype(float)
            finite = numbers[numbers.notna()]
            if len(finite):
                lo, hi = float(finite.min()), float(finite.max())
                if range_color and len(range_color) == 2:
                    lo, hi = float(range_color[0]), float(range_color[1])
                integer = bool((finite == finite.round()).all())
                ticks, auto_tick, auto_hover = _value_ticks(lo, hi, integer)
                tick_fmt = value_format or auto_tick
                hover_fmt = value_format or auto_hover
                color_range = (lo, hi)
                if diverging and "color_continuous_midpoint" not in extra:
                    mid = float(finite.median())
                    kwargs["color_continuous_midpoint"] = mid
                    half = max(hi - mid, mid - lo)
                    color_range = (mid - half, mid + half)
                # "3rd of 23": where the country stands, largest first.
                rank_col = _free_name(plot_df, "rank")
                ranks = numbers.rank(method="min", ascending=False)
                total = int(finite.size)
                plot_df = plot_df.assign(
                    **{
                        rank_col: [
                            f"{_ordinal(int(r))} of {total}" if r == r else ""
                            for r in ranks.tolist()
                        ]
                    }
                )
                kwargs.update(data_frame=plot_df, hover_data=[rank_col, *valid_hover])
                hover_offset = 1
        if range_color and len(range_color) == 2:
            kwargs["range_color"] = range_color
    extra.pop("color_discrete_map", None)
    _merge_extra_kwargs(kwargs, extra)

    try:
        import plotly.graph_objects as go

        fig = px.choropleth(**kwargs)
        # Thin borders in the page colour: countries read as a mosaic, the way
        # printed statistical maps draw them, and no outline competes with the
        # fills. Opacity lives on the marker (px.choropleth has no argument).
        fig.update_traces(marker={"opacity": opacity, "line": {"color": surface, "width": 0.5}})
        hover_extra = "".join(
            f"<br>{c}: %{{customdata[{i + hover_offset}]}}" for i, c in enumerate(valid_hover)
        )
        muted = chrome["muted"]
        if qualitative:
            shown = (
                f"{label}: <b>%{{customdata[0]}}</b>"
                f"<br><span style='color:{muted}'>%{{customdata[1]}}</span>"
            )
        elif has_value or not color_column:
            fmt = f":{hover_fmt}" if hover_fmt else ""
            shown = f"{label}: <b>%{{z{fmt}}}</b>"
            if hover_offset:
                shown += f"<br><span style='color:{muted}'>%{{customdata[0]}}</span>"
        else:
            shown = ""
        fig.update_traces(
            hovertemplate=f"<b>%{{hovertext}}</b><br>{shown}{hover_extra}<extra></extra>"
        )
        if qualitative:
            # Each chip says what its colour covers: "Life sciences · 18".
            for trace in fig.data:
                name = str(trace.name)
                if name in category_counts:
                    trace.name = f"{name} · {category_counts[name]}"
        drawn = int(plot_df[iso_col].isin(WORLD_OUTLINE_ISO3).sum()) if has_value else 0
        labelled: list[str] = []
        if (
            not qualitative
            and has_value
            and value_column
            and color_range is not None
            and scale is not None
        ):
            labelled = _add_direct_labels(
                fig,
                go,
                plot_df,
                iso_col,
                value_column,
                geo_scope,
                scale,
                color_range,
                opacity,
                surface,
                tick_fmt,
                geo_projection,
            )
        data_info["labelled_countries"] = labelled
        # The grey every country without a value wears gets its own legend chip:
        # without it, grey reads as the scale's low end.
        show_no_data = drawn < len(WORLD_OUTLINE_ISO3)
        if show_no_data:
            fig.add_trace(
                go.Scattergeo(
                    lat=[None],
                    lon=[None],
                    mode="markers",
                    marker={"symbol": "square", "size": 11, "color": no_data, "line": {"width": 0}},
                    name="No data",
                    showlegend=True,
                    hoverinfo="skip",
                    legendrank=100000,
                )
            )
        frame = _geo_frame(geo_scope, geo_projection)
        layout_kwargs: dict[str, Any] = {
            "template": get_theme_template(theme),
            # The legend or the colour bar sits under the map and pushes the
            # bottom margin itself (automargin); the sides are the map's.
            "margin": {"l": 0, "r": 0, "t": 34 if title else 4, "b": 4},
            "paper_bgcolor": "rgba(0,0,0,0)",
            "geo": {
                "uirevision": "preserve",
                "resolution": GEO_RESOLUTION,
                "fitbounds": False,
                "projection": frame["projection"],
                "lataxis": {**frame["lataxis"], "showgrid": False},
                "lonaxis": {**frame["lonaxis"], "showgrid": False},
                "bgcolor": "rgba(0,0,0,0)",
                "domain": {"x": [0, 1], "y": [0, 1]},
                # The world is drawn whole, unframed. A region is a window cut
                # out of it: a hairline frame makes the cut through Russia or
                # the Sahara read as an edge, not as land that stops.
                "showframe": geo_scope != "world",
                "framecolor": chrome["axis_line"],
                "framewidth": 1,
                "showcoastlines": False,
                "showocean": False,
                "showlakes": False,
                "showrivers": False,
                "showsubunits": False,
                "showland": True,
                "landcolor": no_data,
                "showcountries": True,
                "countrycolor": surface,
                "countrywidth": 0.5,
            },
            # The card in the page's own surface and inks; Plotly's default is a
            # grey box the muted rank line could not be read on.
            "hoverlabel": {
                "bgcolor": chrome["hover_bg"],
                "bordercolor": chrome["hover_border"],
                "font": {"size": 12, "color": chrome["hover_text"]},
                "align": "left",
            },
        }
        legend_font = {"size": 11, "color": chrome["text"]}
        if qualitative:
            # Chips in one centred row under the map, wrapping when they must.
            layout_kwargs["showlegend"] = True
            layout_kwargs["legend"] = {
                "orientation": "h",
                "x": 0.5,
                "xanchor": "center",
                "y": -0.01,
                "yanchor": "top",
                "title": {
                    "text": label,
                    "side": "top center",
                    "font": {**legend_font, "color": muted},
                },
                "font": legend_font,
                "bgcolor": "rgba(0,0,0,0)",
                "borderwidth": 0,
                "traceorder": "normal",
                "itemsizing": "constant",
            }
        else:
            # A horizontal bar under the map, most of its width, ends labelled
            # with the min and max; the "No data" chip to its right.
            bar_len = 0.7 if show_no_data else 0.8
            layout_kwargs["coloraxis_colorbar"] = {
                "orientation": "h",
                "title": {"text": label, "side": "top", "font": {**legend_font, "color": muted}},
                "thickness": 10,
                "len": bar_len,
                "lenmode": "fraction",
                "x": 0.5 - (0.1 if show_no_data else 0.0),
                "xanchor": "center",
                "y": -0.01,
                "yanchor": "top",
                "ypad": 4,
                "outlinewidth": 0,
                "ticks": "outside",
                "ticklen": 3,
                "tickcolor": chrome["axis_line"],
                "tickfont": {"size": 10, "color": muted},
                **({"tickmode": "array", "tickvals": ticks} if ticks else {}),
                **({"tickformat": tick_fmt} if tick_fmt else {}),
            }
            if show_no_data:
                layout_kwargs["showlegend"] = True
                layout_kwargs["legend"] = {
                    "orientation": "h",
                    "x": 0.4 + bar_len / 2 + 0.03,
                    "xanchor": "left",
                    "y": -0.01,
                    "yanchor": "top",
                    # An empty title the colour bar's height, so the chip sits
                    # level with the bar rather than with its title.
                    "title": {"text": " ", "side": "top left", "font": legend_font},
                    "font": {**legend_font, "color": muted},
                    "bgcolor": "rgba(0,0,0,0)",
                    "borderwidth": 0,
                    "itemclick": False,
                    "itemdoubleclick": False,
                }
        if title:
            layout_kwargs["title"] = {
                "text": title,
                "x": 0.5,
                "xanchor": "center",
                "font": {"size": 14},
            }
        fig.update_layout(**layout_kwargs)
    except Exception as e:
        logger.error(f"Country map rendering failed: {e}", exc_info=True)
        data_info["error"] = str(e)
        return _empty_country_figure(theme, f"Map error: {e}"), data_info
    return fig, data_info


def _render_choropleth_map(
    df: Any,
    geojson_data: dict | None,
    geojson_url: str | None,
    locations_column: str,
    featureidkey: str,
    color_column: str | None,
    hover_columns: list[str],
    choropleth_aggregation: str | None,
    color_continuous_scale: str | None,
    range_color: list[float] | None,
    opacity: float,
    extra_kwargs: dict,
    color_discrete_map: dict[str, str] | None = None,
    **common_kwargs: Any,
) -> Any:
    """Render a choropleth_map figure with colored polygon regions.

    Supports inline GeoJSON (geojson_data) or URL-based GeoJSON (geojson_url).
    When choropleth_aggregation is set, groups data by locations_column and
    aggregates color_column before plotting.
    """
    import plotly.express as px

    # Resolve GeoJSON source: inline dict or URL string
    geojson = geojson_data or geojson_url

    # Aggregate data if requested (e.g., count samples per country)
    plot_df, color_column = _aggregate_by_location(
        df, locations_column, color_column, choropleth_aggregation
    )

    kwargs: dict[str, Any] = {
        "data_frame": plot_df,
        "geojson": geojson,
        "locations": locations_column,
        "featureidkey": featureidkey,
        "opacity": opacity,
        **common_kwargs,
    }

    if color_column and color_column in plot_df.columns:
        kwargs["color"] = color_column
        # Only consulted by Plotly when the column is categorical; a numeric
        # (or aggregated) one keeps its continuous scale.
        if color_discrete_map:
            kwargs["color_discrete_map"] = color_discrete_map
    if color_continuous_scale:
        kwargs["color_continuous_scale"] = color_continuous_scale
    if range_color and len(range_color) == 2:
        kwargs["range_color"] = range_color
    if hover_columns:
        valid_hover = [c for c in hover_columns if c in plot_df.columns]
        if valid_hover:
            kwargs["hover_data"] = valid_hover

    _merge_extra_kwargs(kwargs, extra_kwargs)

    return px.choropleth_map(**kwargs)
