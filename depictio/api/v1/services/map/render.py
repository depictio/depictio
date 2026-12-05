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
    if value_column and value_column in df.columns:
        # sum, mean, min, max
        out = df.groupby(locations_column, as_index=False).agg(
            **{value_column: (value_column, aggregation)}
        )
        return out, value_column
    return df, value_column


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
) -> tuple[Any, dict]:
    """Render a world map from a column of country codes or names.

    Plotly ships the country geometry, so there is no GeoJSON and no tile
    layer: this is ``px.choropleth`` (a ``geo`` subplot) with
    ``locationmode="ISO-3"``. Locations are resolved to ISO3 here, first, so
    ``USA`` and ``United States`` aggregate together and the values that match
    no country can be handed back (``data_info["unmatched_locations"]``)
    instead of vanishing inside Plotly.

    Without a ``color_column`` (or with ``choropleth_aggregation="count"``)
    the value drawn is the number of rows per country.
    """
    import plotly.express as px
    import plotly.io as pio

    from depictio.api.v1.services.map.countries import (
        WORLD_110M_ISO3,
        country_name,
        resolve_locations,
    )

    data_info: dict[str, Any] = {
        "displayed_count": 0,
        "total_count": total_count,
        # No viewport to remember or to re-fit: a geo subplot frames itself.
        "center": None,
        "zoom": None,
        "fit": None,
        "color_discrete_map": None,
        "location_mode": location_mode,
        "unmatched_locations": [],
        "unmatched_total": 0,
        "undrawn_locations": [],
        "undrawn_total": 0,
    }
    if locations_column not in df.columns:
        data_info["error"] = f"Column '{locations_column}' not found"
        return _empty_country_figure(theme, f"Column '{locations_column}' not found"), data_info

    iso_col = _free_name(df, "iso3")
    name_col = _free_name(df, "country")
    raw_values = df[locations_column].tolist()
    iso3, unmatched = resolve_locations(raw_values, location_mode)
    data_info["unmatched_total"] = len(unmatched)
    data_info["unmatched_locations"] = unmatched[:_UNMATCHED_LIST_MAX]
    # Matched, but too small for the world outline Plotly draws on (Singapore,
    # Malta, most islands): Plotly drops those silently, so they are listed too.
    undrawn = list(
        dict.fromkeys(
            str(value).strip()
            for value, code in zip(raw_values, iso3, strict=True)
            if code is not None and code not in WORLD_110M_ISO3
        )
    )
    data_info["undrawn_total"] = len(undrawn)
    data_info["undrawn_locations"] = undrawn[:_UNMATCHED_LIST_MAX]

    matched = df.assign(**{iso_col: iso3}).dropna(subset=[iso_col])
    displayed_count = len(matched)
    data_info["displayed_count"] = displayed_count
    if displayed_count == 0:
        text = "No country matched" if unmatched else "No valid data found"
        return _empty_country_figure(theme, text), data_info

    # Rows per country when nothing says what to draw; an explicit value column
    # with no aggregation is left as the author wrote it.
    aggregation = choropleth_aggregation or (None if color_column else "count")
    if color_column and color_column not in matched.columns:
        color_column = None
        aggregation = aggregation or "count"
    plot_df, value_column = _aggregate_by_location(matched, iso_col, color_column, aggregation)
    plot_df = plot_df.assign(**{name_col: plot_df[iso_col].map(country_name)})
    data_info["matched_countries"] = int(plot_df[iso_col].nunique())

    kwargs: dict[str, Any] = {
        "data_frame": plot_df,
        "locations": iso_col,
        "locationmode": "ISO-3",
        "hover_name": name_col,
        "projection": "natural earth",
    }
    if value_column and value_column in plot_df.columns:
        kwargs["color"] = value_column
    if color_continuous_scale:
        kwargs["color_continuous_scale"] = color_continuous_scale
    if range_color and len(range_color) == 2:
        kwargs["range_color"] = range_color
    if hover_columns:
        valid_hover = [c for c in hover_columns if c in plot_df.columns]
        if valid_hover:
            kwargs["hover_data"] = valid_hover
    _merge_extra_kwargs(kwargs, extra_kwargs)

    try:
        fig = px.choropleth(**kwargs)
        # px.choropleth has no opacity argument; it lives on the trace marker.
        fig.update_traces(marker={"opacity": opacity})
        template = get_theme_template(theme)
        # Every country is outlined, matched or not, in the theme's own grid
        # colour: the countries the data never mentions stay visible as empty
        # outlines rather than vanishing into the background.
        outline = pio.templates[template].layout.xaxis.gridcolor
        layout_kwargs: dict[str, Any] = {
            "template": template,
            "margin": {"l": 0, "r": 0, "t": 30 if title else 0, "b": 0},
            "paper_bgcolor": "rgba(0,0,0,0)",
            "geo": {
                "uirevision": "preserve",
                "bgcolor": "rgba(0,0,0,0)",
                "showframe": False,
                "showcoastlines": False,
                "showland": False,
                "showcountries": True,
                "countrycolor": outline,
            },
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
