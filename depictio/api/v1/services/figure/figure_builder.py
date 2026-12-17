"""Figure construction helpers extracted from
depictio.dash.modules.figure_component.callbacks.core.

These functions build Plotly figures from a DataFrame plus user-provided
parameters (either UI dict_kwargs or executed user code). They are Dash-free so
the API/Celery preview path can use them without importing the Dash app.
"""

import ast
import re
from typing import Any

import plotly.express as px
import plotly.graph_objects as go

from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.services.figure.error_figure import create_error_figure
from depictio.api.v1.services.figure.heatmap import collect_heatmap_kwargs
from depictio.api.v1.services.multiqc.themes import get_theme_template
from depictio.models.models.branding import BrandTheme, resolve_brand_theme

# Above this row count, per-marker plots are downsampled before being handed to
# Plotly: a 1M-row scatter serialises to tens of MB of trace JSON that stalls the
# browser, and beyond ~50k markers the extra points are visually indistinguishable.
FIGURE_MAX_POINTS = 50_000

# Template names that mean "follow the UI theme" rather than an explicit style
# choice. Legacy components carry `template: "mantine_light"` as a stamped
# default, so honoring it literally would lock them to light mode.
_THEME_FOLLOW_TEMPLATES = frozenset({"mantine_light", "mantine_dark"})


def resolve_template_override(requested: str | None) -> str | None:
    """The explicit Plotly template a component/dashboard picked, if any.

    Returns ``None`` for unset values and for the mantine sentinels — both mean
    "use the theme-matched mantine template".
    """
    if requested and requested not in _THEME_FOLLOW_TEMPLATES:
        return requested
    return None


def merge_dashboard_brand_theme(brand_theme: Any, dict_kwargs: dict, theme: str = "light") -> dict:
    """Apply a dashboard's brand theme figure defaults to a figure's kwargs (#397).

    ``brand_theme`` is a ``BrandTheme`` or its dict form (what Mongo stores).
    It is resolved first, so a dashboard that only sets ``primary`` still hands
    the figure a derived colorway — the same one the SPA received.

    Component-explicit choices always win:
    - ``colorway`` fills ``color_discrete_sequence`` only when the component
      sets neither a sequence nor a ``color_discrete_map`` (the brand's
      ``colorway_dark`` when ``theme`` is ``dark`` and the brand has one).
      With no brand colorway nothing is set: the figure's template carries the
      default depictio palette (``mantine_templates``), which px reads.
    - ``template`` applies only when the component's own template is unset or a
      mantine sentinel (i.e. "follow the UI theme" — see
      ``resolve_template_override``).
    """
    if not brand_theme:
        return dict_kwargs

    brand = brand_theme if isinstance(brand_theme, BrandTheme) else BrandTheme(**brand_theme)
    plots = resolve_brand_theme(brand).plots
    if not plots:
        return dict_kwargs

    merged = dict(dict_kwargs)
    colorway = (theme == "dark" and plots.colorway_dark) or plots.colorway
    if (
        colorway
        and not merged.get("color_discrete_sequence")
        and not merged.get("color_discrete_map")
    ):
        merged["color_discrete_sequence"] = colorway
    if plots.template and resolve_template_override(merged.get("template")) is None:
        merged["template"] = plots.template
    return merged


def merge_category_colors(category_colors: Any, dict_kwargs: dict) -> dict:
    """Colour a figure's categories the way the dashboard colours them.

    ``category_colors`` is the dashboard family's ``{column: {value: colour}}``
    (see ``effective_category_colors``). When the figure colours by a column that
    has an entry, that entry becomes its ``color_discrete_map``, so a category
    is drawn in one colour on every tile.

    The component's own ``color_discrete_map`` still wins value by value: it is
    laid over the dashboard's rather than replaced by it. Apply after
    ``merge_dashboard_brand_theme``, so values the map does not name keep the
    brand's colorway. Code-mode figures build their own kwargs; they receive
    the same map as ``depictio_category_colors`` instead.
    """
    if not isinstance(category_colors, dict) or not isinstance(dict_kwargs, dict):
        return dict_kwargs
    column = dict_kwargs.get("color")
    path = dict_kwargs.get("path")
    if not column and isinstance(path, list) and path:
        # A sunburst or treemap without a colour column draws each top-level
        # branch in one colour (`style_hierarchy_figure`): the first level's.
        column = path[0]
    if not isinstance(column, str) or not column:
        return dict_kwargs
    palette = category_colors.get(column)
    if not isinstance(palette, dict):
        return dict_kwargs
    palette = {str(k): v for k, v in palette.items() if isinstance(v, str) and v}
    if not palette:
        return dict_kwargs

    explicit = dict_kwargs.get("color_discrete_map")
    if isinstance(explicit, str) and explicit.strip():
        # Stored from the builder or YAML as a JSON string; parsed the same way
        # `create_figure_from_data` would.
        import json

        try:
            explicit = json.loads(explicit)
        except (json.JSONDecodeError, ValueError):
            explicit = None
    merged = dict(dict_kwargs)
    merged["color_discrete_map"] = {**palette, **(explicit if isinstance(explicit, dict) else {})}
    return merged


# Scatter-family plots — one marker per row, and the only types we force to WebGL.
_POINT_PLOT_TYPES = frozenset(
    {"scatter", "scatter_3d", "scatter_ternary", "scatter_polar", "strip"}
)

# Plot types that materialise one mark/vertex per row, so downsampling both cuts
# the serialised payload and stays visually faithful: the scatter family plus
# line/area (one vertex per row) and ecdf (one step per row).
#
# Deliberately NOT sampled — these aggregate or bin, so every row shapes the
# result: box, violin, histogram, density_heatmap, density_contour, funnel.
# They are instead computed as a Polars aggregation over the lazy scan (see
# ``services/figure/aggregate.py``), which is both exact and far cheaper.
#
# ``bar`` was in this set and had to come out: px.bar does NOT aggregate, it
# emits one stacked segment per row, so a random sample scales every bar's
# height by the sample ratio — silently wrong output, not an approximation.
# Bars now go through the same group-by aggregation as the other reducing types.
#
# Kept in sync with ``isPointPlot`` in viewer/src/builder/figure/FigureUIMode.tsx.
_SAMPLABLE_PLOT_TYPES = _POINT_PLOT_TYPES | frozenset({"line", "area", "ecdf"})

# Ordered (non-random) decimation applies to these: a series is defined by the
# order of its vertices, so a random sample thins it unevenly and visibly
# deforms the line. See ``_decimate_ordered``.
_ORDERED_PLOT_TYPES = frozenset({"line", "area"})

# Plotly Express keyword args whose value is a single DataFrame column name.
#
# This must stay a **superset** of every px kwarg that names a column, across
# every constructor — not just the ones in ``ALLOWED_VISUALIZATIONS`` today.
# Omitting one is a hard bug, not a missed optimisation: the column is projected
# away before px sees the frame and px raises ``Value of '<kwarg>' is not the
# name of a column``, so the figure renders as an error card (and, in the
# serverless export, freezes with ``binding_miss`` because the pruned parquet no
# longer carries the column). A *spurious* entry is harmless by comparison —
# ``_project_scan`` intersects with the real schema and the serverless binder
# intersects with ``df.columns``, so a name that is not a column is dropped.
#
# Deliberately NOT here: ``marginal_x``/``marginal_y`` (values are trace kinds —
# "rug"/"box"/… — and the extra trace reads the existing x/y columns),
# ``trendline``, ``line_shape``, ``orientation``, ``facet_col_wrap`` and the
# ``*_spacing`` params — none of them name a column.
_PX_COLUMN_PARAMS: frozenset[str] = frozenset(
    {
        "x", "y", "y2", "z", "color", "size", "symbol", "line_dash", "line_group",
        "pattern_shape", "hover_name", "text", "names", "values", "ids", "parents",
        "facet_col", "facet_row", "animation_frame", "animation_group", "base",
        "r", "theta", "a", "b", "c", "x_start", "x_end", "lat", "lon", "locations",
        "error_x", "error_y", "error_z",
        "error_x_minus", "error_y_minus", "error_z_minus",
    }
)  # fmt: skip

# Plotly Express keyword args whose value is a list (or ``{col: bool}`` dict) of
# column names.
_PX_COLUMN_LIST_PARAMS: frozenset[str] = frozenset(
    {"hover_data", "custom_data", "dimensions", "path"}
)

# Visualisations that read the whole frame (or a column set we can't reliably
# enumerate from dict_kwargs): projecting them risks dropping needed columns, so
# signal a full load instead.
_WHOLE_FRAME_VISU: frozenset[str] = frozenset(
    {
        "heatmap", "scatter_matrix", "parallel_coordinates",
        "parallel_categories", "imshow", "scatter_geo", "choropleth",
    }
)  # fmt: skip


def referenced_columns(visu_type: str, dict_kwargs: dict) -> set[str] | None:
    """Columns a UI-mode figure references, for scan-level column projection (#7).

    Returns the set of column names the Plotly Express call will read from the
    DataFrame, so the loader can project the Delta scan to just those columns
    (it folds in any filter columns and schema-guards the result). Returns
    ``None`` whenever projection is unsafe — a whole-frame visualisation
    (heatmap, scatter_matrix, …), a column list we can't parse, or a non-dict
    spec — so the caller falls back to a full load. Missing a referenced column
    would silently break the figure, so this errs toward ``None`` on any
    uncertainty.

    Code-mode figures must never be projected via this helper — arbitrary user
    code can reference any column — so callers gate on ``mode != "code"``.
    """
    import json

    if not isinstance(dict_kwargs, dict):
        return None
    if (visu_type or "").lower() in _WHOLE_FRAME_VISU:
        return None

    cols: set[str] = set()
    for key, value in dict_kwargs.items():
        if value is None or value == "" or value == []:
            continue
        if key in _PX_COLUMN_PARAMS:
            # error_x/y/z may be a dict config carrying no column — only a bare
            # string names a column. ``y`` may list several (px's wide form).
            if isinstance(value, str):
                cols.add(value)
            elif isinstance(value, (list, tuple)):
                cols.update(v for v in value if isinstance(v, str))
        elif key in _PX_COLUMN_LIST_PARAMS:
            parsed = value
            if isinstance(parsed, str):
                try:
                    parsed = json.loads(parsed)
                except (json.JSONDecodeError, ValueError):
                    # Opaque string we can't decompose into column names — don't
                    # risk projecting away a column it might reference.
                    return None
            if isinstance(parsed, dict):
                cols.update(k for k in parsed if isinstance(k, str))
            elif isinstance(parsed, (list, tuple)):
                cols.update(v for v in parsed if isinstance(v, str))
            else:
                return None
        # Unknown keys are Plotly styling params (templates, colour maps, …)
        # that take literal values, not column names — safe to ignore.
    return cols or None


def _decimate_ordered(plot_df, x_col: str | None, cap: int):
    """Thin a series to ~``cap`` rows while preserving its visual shape.

    Random sampling is wrong for line/area: the mark is defined by the *order*
    of its vertices, so dropping rows uniformly at random thins dense and sparse
    stretches alike and turns a smooth series into a jagged one — and it can drop
    the spikes, which are usually the whole point of looking at the series.

    This is the M4 idea: sort by x, cut into ``cap // 4`` equal-width buckets and
    keep each bucket's first / last / min / max row. At the pixel resolution a
    plot actually has, that is visually indistinguishable from the full series
    (every vertical extent is preserved) at a fraction of the vertices.

    Falls back to an ordered stride when there's no usable x column to sort on.
    """
    import polars as pl

    if plot_df.height <= cap:
        return plot_df

    if not x_col or x_col not in plot_df.columns:
        # No x to order by — take every k-th row. Still better than random:
        # spacing stays uniform, so the series keeps its shape.
        stride = max(1, plot_df.height // cap)
        return plot_df.gather_every(stride)

    n_buckets = max(1, cap // 4)
    ordered = plot_df.sort(x_col, nulls_last=True).with_row_index("_row_idx")
    # Bucket by position rather than by x value so irregularly-spaced series
    # (gaps, bursts) still get an even vertex budget across their length.
    bucket = (pl.col("_row_idx") * n_buckets // ordered.height).alias("_bucket")

    y_candidates = [
        c
        for c, dt in zip(ordered.columns, ordered.dtypes)
        if c not in (x_col, "_row_idx") and dt.is_numeric()
    ]
    keep = [
        pl.col("_row_idx").first().alias("_k_first"),
        pl.col("_row_idx").last().alias("_k_last"),
    ]
    if y_candidates:
        # Preserve vertical extent on the first numeric column — that's the one
        # carrying the spikes we must not lose.
        y = y_candidates[0]
        keep += [
            pl.col("_row_idx").sort_by(pl.col(y)).first().alias("_k_min"),
            pl.col("_row_idx").sort_by(pl.col(y)).last().alias("_k_max"),
        ]

    idx = (
        ordered.with_columns(bucket)
        .group_by("_bucket")
        .agg(keep)
        .select(pl.concat_list(pl.exclude("_bucket")).alias("_idx"))
        .explode("_idx")
        .unique()
        .drop_nulls()
    )
    return (
        ordered.join(idx, left_on="_row_idx", right_on="_idx", how="semi")
        .sort("_row_idx")
        .drop("_row_idx")
    )


# Code that picks its own trace colours; the dashboard's are then left alone.
_CODE_SETS_COLORS_RE = re.compile(
    r"color_discrete_(?:map|sequence)|marker_color|\bcolorway\b|update_traces\([^)]*color"
)
# A colour map taken from the analysis groups (`color_discrete_map=
# depictio_group_kwargs.get("color_discrete_map", {})`, as the ampliseq
# templates write it): no colours of the code's own while no group is set.
_GROUP_COLOR_REF_RE = re.compile(
    r"color_discrete_map\s*=\s*depictio_group_kwargs\.get\([^()]*(?:\([^()]*\)[^()]*)*\)"
    r"(?:\s*or\s*\{\s*\})?"
)


def recolor_code_figure(
    fig: Any, category_colors: Any, code: str | None, *, grouped: bool = False
) -> bool:
    """Draw a code-mode figure's categories in the dashboard's colours.

    UI-mode figures get the dashboard's ``category_colors`` as their
    ``color_discrete_map`` (``merge_category_colors``). Code builds its own
    kwargs, so a ``px.histogram(..., color="locality")`` that names no colours
    came out in Plotly's default cycle while every other tile drew Athens in
    the dashboard's blue. After the code has run, its traces are recoloured
    when their names are the values of one column the dashboard colours, every
    name but "Other" known. Code that sets colours itself (a discrete map or
    sequence, a marker colour, a colorway) is left as written; a map read from
    the analysis groups counts as the code's own only while ``grouped`` (the
    request carries groups, so that map holds their colours).

    Returns whether the figure was recoloured.
    """
    if not isinstance(category_colors, dict) or not category_colors or fig is None:
        return False
    if code and not grouped:
        code = _GROUP_COLOR_REF_RE.sub("", code)
    if code and _CODE_SETS_COLORS_RE.search(code):
        return False
    traces = [t for t in getattr(fig, "data", ()) if getattr(t, "name", None)]
    names = {str(t.name) for t in traces} - {"Other"}
    if not names:
        return False
    palette = next(
        (
            {str(k): v for k, v in values.items() if isinstance(v, str) and v}
            for values in category_colors.values()
            if isinstance(values, dict) and names <= {str(k) for k in values}
        ),
        None,
    )
    if not palette:
        return False
    for trace in traces:
        colour = palette.get(str(trace.name))
        if not colour:
            continue
        if hasattr(trace, "marker"):
            trace.marker.color = colour
        line = getattr(trace, "line", None)
        if line is not None and getattr(line, "color", None) is not None:
            line.color = colour
        if getattr(trace, "fillcolor", None) is not None:
            trace.fillcolor = colour
    return True


# A `template=` keyword argument, not the tail of `hovertemplate=` or
# `texttemplate=`: the word boundary rules out an identifier character before
# it, the lookahead an `==` comparison.
_TEMPLATE_KWARG_RE = re.compile(r"\btemplate\s*=(?!=)")


def code_sets_template(code: str) -> bool:
    """Whether user figure code picks its own Plotly template.

    Code mode keeps the author's template and applies the theme's only when the
    code chose none. The check used to be the substring ``"template="``, which
    every ``hovertemplate=`` and ``texttemplate=`` also contains, so a figure
    that merely formatted its hover text lost the theme template and drew in
    Plotly's default look.

    Read from the syntax tree: a ``template=`` keyword in any call, an
    assignment to a ``.template`` attribute (``fig.layout.template = …``) or to
    ``templates.default``, or a ``"template"`` key in a dict literal
    (``fig.update_layout({"template": …})``). Code that does not parse falls
    back to a word-bounded match on the keyword.
    """
    if not code:
        return False
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return bool(_TEMPLATE_KWARG_RE.search(code))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if any(kw.arg == "template" for kw in node.keywords):
                return True
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if not isinstance(target, ast.Attribute):
                    continue
                if target.attr == "template":
                    return True
                if (
                    target.attr == "default"
                    and isinstance(target.value, ast.Attribute)
                    and target.value.attr == "templates"
                ):
                    return True
        elif isinstance(node, ast.Dict):
            if any(isinstance(k, ast.Constant) and k.value == "template" for k in node.keys):
                return True
    return False


# What a viewer sees when a code figure fails. The full message (executor
# output, traceback tail) goes to the logs and to editors only.
CODE_ERROR_GENERIC_MESSAGE = "This figure's code failed."


def process_code_mode_figure(
    code_content: str,
    df: Any,
    current_theme: str,
    task_id: str,
    extra_globals: dict[str, Any] | None = None,
    error_detail: bool = True,
) -> tuple[bool, go.Figure | None, str | None]:
    """
    Process a figure in code mode by executing user-provided code.

    Args:
        code_content: User-provided Python code to execute
        df: DataFrame to pass to the code execution
        current_theme: Current theme name for styling
        task_id: Task ID for logging
        extra_globals: Extra names to bind in the sandbox, e.g. the grouping
            kwargs a code figure spreads to honour the Colour/Split toggle
        error_detail: Whether the caller may see the failure detail. An
            editor keeps the executor message; a viewer or anonymous visitor
            gets the generic message, with no traceback lines or paths.

    Returns:
        Tuple of (success, figure, visu_type):
        - success: Whether code execution succeeded
        - figure: The generated figure (or None on failure)
        - visu_type: Detected visualization type (or None on failure)
    """
    if not code_content:
        logger.error(f"[{task_id}] Code mode but no code_content")
        return False, None, None

    from depictio.api.v1.services.figure.code_executor import SimpleCodeExecutor
    from depictio.api.v1.services.figure.code_mode import (
        extract_visualization_type_from_code,
    )

    executor = SimpleCodeExecutor()
    success, fig, message = executor.execute_code(code_content, df, extra_globals)

    if not success:
        logger.error(f"[{task_id}] Code execution failed: {message}")
        if not error_detail:
            return False, create_error_figure(CODE_ERROR_GENERIC_MESSAGE, current_theme), None
        return False, create_error_figure(f"Code execution error: {message}", current_theme), None

    detected_visu_type = extract_visualization_type_from_code(code_content)

    if not code_sets_template(code_content):
        theme_template = f"mantine_{current_theme}"
        fig.update_layout(template=theme_template)

    fig.update_layout(uirevision="persistent")

    return True, fig, detected_visu_type


def _value_axis_title_from_labels(fig: Any, visu_type: str, kwargs: dict[str, Any]) -> None:
    """Title a histogram's value axis with the author's label, not px's formula.

    ``px.histogram`` writes its aggregate into the value axis title: "sum of
    Samples", "avg of Mean part of the score", "count (normalized as percent)".
    An author who named that column in ``labels`` wrote the title the reader
    should see, so it replaces px's. The counting form (no value column) takes
    the label of ``count``.
    """
    labels = kwargs.get("labels")
    if visu_type != "histogram" or not isinstance(labels, dict):
        return
    horizontal = kwargs.get("orientation") == "h"
    value_col = kwargs.get("x" if horizontal else "y")
    key = value_col if isinstance(value_col, str) else "count"
    title = labels.get(key)
    if not title:
        return
    if horizontal:
        fig.update_xaxes(title_text=title)
    else:
        fig.update_yaxes(title_text=title)


# px parameters whose stored value is a JSON string (the builder serialises
# maps and lists into text fields) and must be parsed before reaching px.
JSON_PARSEABLE_PX_PARAMS: frozenset[str] = frozenset(
    {
        "color_discrete_map",
        "color_continuous_scale",
        "category_orders",
        "labels",
        "hover_data",
        "custom_data",
        "trendline_options",
        "line_dash_map",
        "symbol_map",
        "pattern_shape_map",
        "size_map",
    }
)

# px parameters for which an empty string is a meaningful value.
KEEP_EMPTY_STRING_PX_PARAMS: frozenset[str] = frozenset(
    {"parents", "names", "ids", "hover_name", "hover_data", "custom_data"}
)


def clean_px_kwargs(dict_kwargs: dict) -> dict:
    """The builder's ``dict_kwargs`` as the keyword arguments px receives.

    Drops ``None``/empty values, parses the JSON-string parameters, keeps
    booleans as they are. Shared by :func:`create_figure_from_data` and the
    notebook export, so a generated ``px.<visu_type>(...)`` call carries
    exactly what the server passed.
    """
    import json

    cleaned: dict = {}
    for k, v in dict_kwargs.items():
        if v is None:
            continue
        if k in JSON_PARSEABLE_PX_PARAMS and isinstance(v, str) and v.strip():
            try:
                v = json.loads(v)
            except (json.JSONDecodeError, ValueError):
                logger.warning(f"Failed to parse {k} as JSON: {v}, skipping")
                continue
        if isinstance(v, bool):
            cleaned[k] = v
        elif v != "" and v != [] or (k in KEEP_EMPTY_STRING_PX_PARAMS and v == ""):
            cleaned[k] = v
    return cleaned


# Defaults for the trendline kinds whose px function has no default of its own:
# `rolling` needs a window and `ewm` one of com/span/halflife/alpha, otherwise
# px raises and the figure is an error card.
_TRENDLINE_OPTION_DEFAULTS: dict[str, dict[str, Any]] = {
    "rolling": {"window": 5, "min_periods": 1},
    "ewm": {"span": 5},
}
_EWM_DECAY_OPTIONS = frozenset({"com", "span", "halflife", "alpha"})


def _prepare_trendline(plot_df: Any, kwargs: dict[str, Any]) -> Any:
    """Make a trendline request one px can fit; returns the frame to plot.

    px treats only nulls as missing. An ``inf`` (a ``-log10(0)`` p-value) or a
    ``NaN`` reaches the fit: LOWESS then returns fewer points than px expects
    (``missing-data-handling failure in trendline code``) and OLS fits garbage.
    Those rows cannot be drawn anyway, so they leave the frame. ``kwargs`` gets
    the default options of the windowed kinds when the author set none.
    """
    import polars as pl

    kind = kwargs.get("trendline")
    if not kind:
        return plot_df
    options = kwargs.get("trendline_options")
    options = dict(options) if isinstance(options, dict) else {}
    defaults = _TRENDLINE_OPTION_DEFAULTS.get(kind)
    if defaults and not (set(options) & (_EWM_DECAY_OPTIONS if kind == "ewm" else {"window"})):
        options = {**defaults, **options}
    if options:
        kwargs["trendline_options"] = options

    for axis in ("x", "y"):
        col = kwargs.get(axis)
        if isinstance(col, str) and col in plot_df.columns:
            if plot_df[col].dtype in (pl.Float32, pl.Float64):
                plot_df = plot_df.filter(pl.col(col).is_finite().fill_null(True))
    return plot_df


def normalize_series_kwargs(dict_kwargs: dict) -> dict:
    """``y`` as the figure draws it (#1522).

    A one-column list is that column: the figure is the single-series one it
    always was, and the aggregation fast path and the serverless binder keep
    treating it as such. With several columns px draws one series per column
    (wide form) and colours them by column; a ``color`` column on top would
    pour every column into each colour's trace and join unrelated values into
    one line, so it is left out. Everything that reads the series (the figure,
    the aggregate, the binder) goes through here so they agree.
    """
    if not isinstance(dict_kwargs, dict):
        return dict_kwargs
    y = dict_kwargs.get("y")
    if not isinstance(y, (list, tuple)):
        return dict_kwargs
    columns = [c for c in y if isinstance(c, str) and c]
    out = dict(dict_kwargs)
    if len(columns) == 1:
        out["y"] = columns[0]
    elif columns:
        out["y"] = columns
        if out.pop("color", None):
            logger.info("Several Y columns: each is its own series, so 'color' is not used")
    else:
        out.pop("y", None)
    return out


def draws_series_per_column(dict_kwargs: Any) -> bool:
    """Whether the figure draws one series per ``y`` column (several of them).

    Such a figure has no colour column of its own to take (see
    ``normalize_series_kwargs``), so a dashboard-wide "Colour by" or group
    colouring cannot apply to it and must not be reported as applied.
    """
    y = dict_kwargs.get("y") if isinstance(dict_kwargs, dict) else None
    return isinstance(y, (list, tuple)) and len([c for c in y if isinstance(c, str) and c]) > 1


def label_wide_series(fig: go.Figure, kwargs: dict[str, Any]) -> None:
    """Name px's wide-form series and axis the way the author labels columns.

    px names each series by its column and titles the shared axis "value"
    and the legend "variable". A column with a ``labels`` entry shows that
    label in the legend; an unlabelled "value" axis takes the series' names
    (a few of them) and the "variable" legend title goes. The trace keeps the
    column as its ``legendgroup``, which is what the serverless binder reads.

    A single series (``y`` one column, no colour column) takes the colour
    ``color_discrete_map`` names for its column, as a wide-form series does:
    px reads that map only through a colour column, and a map turns the
    brand's colorway off (``merge_dashboard_brand_theme``), so the series
    would otherwise fall back to the template's first colour.
    """
    y = kwargs.get("y")
    if isinstance(y, str) and not kwargs.get("color"):
        colour = secondary_axis_pinned_colour(kwargs.get("color_discrete_map"), y)
        if colour:
            for trace in fig.data:
                if trace.type == "bar":
                    trace.marker.color = colour
                elif trace.type == "scatter":
                    trace.update(line={"color": colour}, marker={"color": colour})
    if not isinstance(y, list):
        return
    labels = kwargs.get("labels") if isinstance(kwargs.get("labels"), dict) else {}
    for trace in fig.data:
        if isinstance(trace.name, str) and trace.name in y and labels.get(trace.name):
            trace.name = str(labels[trace.name])
    if "variable" not in labels:
        fig.update_layout(legend_title_text="")
    if "value" not in labels:
        title = ", ".join(str(labels.get(c) or c) for c in y) if len(y) <= 3 else ""
        fig.for_each_yaxis(
            lambda axis: axis.update(title_text=title) if axis.title.text == "value" else None
        )


def pop_secondary_axis(kwargs: dict[str, Any]) -> dict[str, Any] | None:
    """Take the secondary-axis keys out of px's kwargs; their spec, if usable.

    ``y2``/``y2_type``/``y2_agg`` are not px parameters, so they always leave
    ``kwargs``. Returns ``{"column", "type", "agg"}`` when ``y2`` names a
    column, else ``None``. An unknown type falls back to a line and an unknown
    aggregation to none, rather than failing a figure over a styling key.
    """
    from depictio.models.components.constants import (
        SECONDARY_AXIS_AGGREGATIONS,
        SECONDARY_AXIS_TYPES,
    )

    column = kwargs.pop("y2", None)
    kind = kwargs.pop("y2_type", None)
    agg = kwargs.pop("y2_agg", None)
    if not isinstance(column, str) or not column:
        return None
    return {
        "column": column,
        "type": kind if kind in SECONDARY_AXIS_TYPES else "line",
        "agg": agg if agg in SECONDARY_AXIS_AGGREGATIONS else None,
    }


def _secondary_axis_frame(plot_df: Any, x: str, column: str, agg: str | None) -> Any:
    """The (x, value) rows the secondary series draws: raw, or one per x.

    ``plot_df`` may be a LazyFrame (the aggregation fast path reduces on the
    scan); a reduced frame always comes back collected.
    """
    import polars as pl

    from depictio.recipes.lib.contigs import sort_by_axis

    frame = plot_df.select([x, column])
    if not agg:
        return frame
    value = pl.col(column)
    expr = {
        "sum": value.sum(),
        "mean": value.mean(),
        "median": value.median(),
        "min": value.min(),
        "max": value.max(),
        "count": value.count(),
    }[agg]
    frame = frame.group_by(x, maintain_order=True).agg(expr.alias(column))
    if isinstance(frame, pl.LazyFrame):
        frame = frame.collect()
    return sort_by_axis(frame, x)


def secondary_axis_reduction(spec: dict[str, Any]) -> str | None:
    """How the secondary series reduces each x's rows: its ``agg``, else a
    bar's sum (what a px bar of the column shows), else none (raw rows)."""
    return spec.get("agg") or ("sum" if spec.get("type") == "bar" else None)


#: Reductions that only mean something over numbers. Polars refuses a ``sum``
#: of text outright (and a ``mean`` of it is all nulls), which must cost the
#: figure its secondary series, not the whole chart. A date has a mean and a
#: median but no sum.
_NUMERIC_REDUCTIONS = frozenset({"sum", "mean", "median"})


def secondary_axis_refusal(dtype: Any, reduction: str | None) -> str | None:
    """Why a column of ``dtype`` cannot be reduced by ``reduction``, if it cannot."""
    import polars as pl

    if reduction not in _NUMERIC_REDUCTIONS:
        return None
    ok = dtype.is_numeric() or dtype == pl.Boolean
    if reduction != "sum":
        ok = ok or (dtype.is_temporal() and dtype not in (pl.Duration, pl.Time))
    return None if ok else f"a {reduction} needs a numeric column, not {dtype}"


def _place_secondary_bars(fig: go.Figure, trace: Any, positions: Any) -> None:
    """Put secondary bars beside the bars of the main axis, not over them.

    plotly.js lays bars out per subplot, and a right-hand axis is a subplot of
    its own: left alone, each secondary bar is drawn full width on top of the
    main bar at the same x and hides it. In ``group`` mode the two subplots
    share an alignment group, and each axis is its own offset group (the main
    bars keep theirs). Otherwise (px's default ``relative``, where the main
    bars stack) both take half the slot through an explicit ``width`` and
    ``offset``, which plotly applies after stacking, in units of the x axis:
    one category, or the smallest step between the x values.
    """
    import polars as pl

    main = [t for t in fig.data if t.type == "bar"]
    if not main:
        return
    if fig.layout.barmode == "group":
        shared = main[0].alignmentgroup or "depictio"
        for t in main:
            t.alignmentgroup = shared
            t.offsetgroup = t.offsetgroup or "y"
        trace.alignmentgroup = shared
        trace.offsetgroup = trace.yaxis
        return

    series = pl.Series(positions)
    step: float | None = 1.0
    if series.dtype.is_numeric() or series.dtype.is_temporal():
        if series.dtype.is_temporal():
            # Date axes measure widths in milliseconds.
            series = series.cast(pl.Datetime("ms")).dt.epoch("ms")
        distinct = series.drop_nulls().unique().sort().cast(pl.Float64)
        diffs = distinct.diff().drop_nulls()
        step = float(diffs.min()) if len(diffs) else None
    if not step:
        return  # a single x value: one bar each, nothing to share
    width = 0.4 * step
    for t in main:
        t.width = width
        t.offset = -width
    trace.width = width
    trace.offset = 0


def secondary_axis_pinned_colour(color_map: Any, column: str) -> str | None:
    """The colour ``color_discrete_map`` names for the secondary series, if any.

    The map may come as stored from the builder or YAML, a JSON string.
    """
    if isinstance(color_map, str) and color_map.strip():
        import json

        try:
            color_map = json.loads(color_map)
        except (json.JSONDecodeError, ValueError):
            return None
    if not isinstance(color_map, dict):
        return None
    colour = color_map.get(column)
    return colour if isinstance(colour, str) and colour else None


def add_secondary_axis(
    fig: go.Figure,
    plot_df: Any,
    visu_type: str,
    kwargs: dict[str, Any],
    spec: dict[str, Any],
    *,
    reduced: bool = False,
) -> bool:
    """Draw ``spec``'s column against a right-hand y axis over the px figure.

    The series reads the frame the px call read (same filters, same sampling)
    and shares its x. Rows are drawn as they are unless ``agg`` reduces the
    rows of each x value; a bar with no ``agg`` is summed per x, which is what
    a px bar of the same column shows (``secondary_axis_reduction``).
    ``reduced`` says ``plot_df`` already holds that reduction (the
    aggregation fast path computes it on the scan). Skipped (and logged) where
    a second axis has no single place to go: no x column, a horizontal chart,
    facets. Returns whether the series was added.
    """
    from depictio.models.components.constants import SECONDARY_AXIS_VISU_TYPES

    column = spec["column"]
    x = kwargs.get("x")
    reason = None
    if visu_type not in SECONDARY_AXIS_VISU_TYPES:
        reason = f"{visu_type} draws no secondary axis"
    elif not isinstance(x, str) or x not in plot_df.columns:
        reason = "it needs an X column"
    elif column not in plot_df.columns or column == x:
        reason = f"'{column}' is not a column it can plot"
    elif kwargs.get("orientation") == "h":
        reason = "a horizontal chart has no right-hand y axis"
    elif kwargs.get("facet_row") or kwargs.get("facet_col"):
        reason = "a faceted chart has one y axis per panel"
    else:
        # A reduced frame holds the reduction's result, so an empty one (the
        # fast path found nothing it could reduce) still says why here.
        reason = secondary_axis_refusal(plot_df.schema[column], secondary_axis_reduction(spec))
    if reason:
        logger.info(f"Secondary y axis not drawn: {reason}")
        return False

    kind = spec.get("type") or "line"
    frame = (
        plot_df.select([x, column])
        if reduced
        else _secondary_axis_frame(plot_df, x, column, secondary_axis_reduction(spec))
    )

    labels = kwargs.get("labels") if isinstance(kwargs.get("labels"), dict) else {}
    label = str(labels.get(column) or column)
    x_label = str(labels.get(x) or x)

    main = fig.data[0] if fig.data else None
    x_ref = (getattr(main, "xaxis", None) or "x") if main is not None else "x"
    y_ref = (getattr(main, "yaxis", None) or "y") if main is not None else "y"
    taken = [
        int(key[5:] or 1)
        for key in fig.layout.to_plotly_json()
        if key.startswith("yaxis") and (key[5:] == "" or key[5:].isdigit())
    ]
    axis_number = max([1, *taken]) + 1

    # The series takes the next colour of the figure's own sequence when one
    # is set (a brand colorway, a palette pick); otherwise the template's
    # colorway colours it by trace index, as it does every other trace.
    # An entry of ``color_discrete_map`` for the column wins, the way it names
    # the colour of a wide-form series: the success rate then keeps one colour
    # on every tile that draws it, whatever else the tile draws first.
    sequence = kwargs.get("color_discrete_sequence")
    pinned = secondary_axis_pinned_colour(kwargs.get("color_discrete_map"), column)
    colour = pinned or (
        sequence[len(fig.data) % len(sequence)]
        if isinstance(sequence, list) and sequence and isinstance(sequence[0], str)
        else None
    )

    common: dict[str, Any] = {
        "x": frame[x].to_list(),
        "y": frame[column].to_list(),
        "name": label,
        "legendgroup": f"y{axis_number}",
        "xaxis": x_ref,
        "yaxis": f"y{axis_number}",
        "hovertemplate": f"{x_label}=%{{x}}<br>{label}=%{{y}}<extra></extra>",
    }
    if kind == "bar":
        trace: Any = go.Bar(**common, marker={"color": colour} if colour else None)
        _place_secondary_bars(fig, trace, frame[x])
    else:
        trace = go.Scatter(
            **common,
            mode="lines" if kind == "line" else "markers",
            line={"color": colour} if colour and kind == "line" else None,
            marker={"color": colour} if colour else None,
        )

    # A single px series carries no name and no legend entry; with a second
    # series beside it the legend has to say which is which.
    primary = list(fig.data)
    if len(primary) == 1 and not primary[0].name:
        y = kwargs.get("y")
        primary[0].name = str(labels.get(y) or y) if isinstance(y, str) else "y"
        primary[0].showlegend = True

    fig.add_trace(trace)
    fig.update_layout(
        {
            f"yaxis{axis_number}": {
                "title": {"text": label},
                "overlaying": y_ref,
                "side": "right",
                "anchor": x_ref,
                "showgrid": False,
            }
        }
    )
    # The default legend sits just right of the plot, where the right-hand
    # axis now draws its ticks: `style_series_figure` lays it out in a row
    # over the plot, unless the author placed it.
    return True


#: Shown in place of a missing level value, so a row whose country is unknown
#: still counts under its continent rather than failing the whole chart.
HIERARCHY_MISSING_LABEL = "(missing)"


def _prepare_hierarchy(plot_df: Any, kwargs: dict[str, Any]) -> Any:
    """A frame px can build a ``path`` hierarchy from; returns the frame to plot.

    px refuses a null level under a non-null one ("None entries cannot have
    not-None children"), so a missing value becomes ``(missing)``. ``path``
    excludes ``names``/``parents``/``ids`` in px, and a builder left with one
    of them from an older parameter set would fail, so they go. A null size
    adds nothing to its segment's sum, so it counts as 0.
    """
    import polars as pl

    path = kwargs.get("path")
    if not isinstance(path, list) or not path:
        return plot_df
    for key in ("names", "parents", "ids"):
        kwargs.pop(key, None)
    fills = [
        pl.col(c).cast(pl.Utf8).fill_null(HIERARCHY_MISSING_LABEL)
        for c in path
        if isinstance(c, str) and c in plot_df.columns and plot_df[c].null_count()
    ]
    values = kwargs.get("values")
    if (
        isinstance(values, str)
        and values in plot_df.columns
        and plot_df[values].dtype.is_numeric()
        and plot_df[values].null_count()
    ):
        fills.append(pl.col(values).fill_null(0))
    return plot_df.with_columns(fills) if fills else plot_df


# ---------------------------------------------------------------------------
# The default look of several series and of hierarchies (#1522)
#
# Applied to the px figure where the author left the option unset: a value the
# kwargs or the figure already carry is never replaced. Every colour comes from
# the figure's own palette (its ``color_discrete_sequence``, else its
# template's colorway: the theme's categorical palette or the brand's) and the
# chrome tokens of ``depictio.models.palettes``; nothing here names a hex.

#: Bars that share the plot with a line are drawn a little see-through, so the
#: line, the accent, reads over them.
COMBO_BAR_OPACITY = 0.6
COMBO_BAR_GAP = 0.4
#: Plot types the series look applies to.
_SERIES_VISU_TYPES = frozenset({"line", "area", "bar", "scatter"})
_SCATTER_TRACE_TYPES = frozenset({"scatter", "scattergl"})
#: Integer x values (years, cycles) get a tick each up to this many.
_MAX_UNIT_TICKS = 20
#: The hover of one series in a unified (one box per x) tooltip.
SERIES_HOVERTEMPLATE = "%{fullData.name}: <b>%{y}</b><extra></extra>"


def _theme_mode(theme: str | None) -> str:
    return "dark" if theme == "dark" else "light"


def _figure_palette(fig: go.Figure, kwargs: dict[str, Any], mode: str) -> list[str]:
    """The categorical colours the figure draws in, in order."""
    from depictio.models import palettes

    sequence = kwargs.get("color_discrete_sequence")
    if isinstance(sequence, list) and sequence and all(isinstance(c, str) for c in sequence):
        return list(sequence)
    try:
        colorway = fig.layout.template.layout.colorway
    except AttributeError:
        colorway = None
    if colorway:
        return [str(c) for c in colorway]
    return palettes.categorical(None, mode)


def _own_colour(trace: Any) -> str | None:
    """The single colour a trace is drawn in, if it carries one."""
    marker = getattr(trace, "marker", None)
    colour = getattr(marker, "color", None) if marker is not None else None
    if isinstance(colour, str):
        return colour
    line = getattr(trace, "line", None)
    colour = getattr(line, "color", None) if line is not None else None
    return colour if isinstance(colour, str) else None


def _set_trace_colour(trace: Any, colour: str) -> None:
    if trace.type == "bar":
        trace.marker.color = colour
        return
    trace.line.color = colour
    trace.marker.color = colour


def _finite(values: Any) -> Any:
    """``values`` as a float array without NaN/inf, or None when not numeric."""
    import numpy as np

    if values is None:
        return None
    try:
        array = np.asarray(values, dtype=float)
    except (TypeError, ValueError):
        return None
    if array.ndim != 1:
        return None
    return array[np.isfinite(array)]


def axis_number_format(arrays: list[Any], *, stacked: bool = False) -> tuple[str, str] | None:
    """``(tickformat, hoverformat)`` for an axis drawing ``arrays``, or None.

    A rate (every value a fraction in [0, 1], not all whole) reads as a
    percentage. An axis that reaches a thousand writes its ticks in full with
    a separator (``2,000``), one that reaches ten thousand compact SI ticks
    (``20k``, ``1.2M``): one style per axis, never ``800`` beside ``1.2k``.
    The hover keeps the full number. Anything else keeps plotly's own ticks:
    ``~s`` would write 0.25 as ``250m``.
    """
    import numpy as np

    values = [v for v in (_finite(a) for a in arrays) if v is not None and v.size]
    if not values:
        return None
    joined = np.concatenate(values)
    low, high = float(joined.min()), float(joined.max())
    if low >= 0 and high <= 1 and bool(np.any(joined != np.round(joined))):
        return (".0%" if high - low >= 0.05 else ".1%"), ".1%"
    peak = sum(float(np.abs(v).max()) for v in values) if stacked else float(np.abs(joined).max())
    if peak >= 10000:
        return "~s", ",.2~f"
    if peak >= 1000:
        return ",", ",.2~f"
    return None


def _unit_ticks(values: Any) -> bool:
    """Whole numbers few enough for a tick each (years): no ``2019.5`` tick."""
    import numpy as np

    array = _finite(values)
    if array is None or array.size == 0 or bool(np.any(array != np.round(array))):
        return False
    distinct = np.unique(array)
    span = float(distinct.max() - distinct.min())
    return 1 < distinct.size <= _MAX_UNIT_TICKS and span <= _MAX_UNIT_TICKS


def _axis_ref_key(ref: str | None, letter: str) -> str:
    """``y2`` -> ``yaxis2``; ``y``/None -> ``yaxis``."""
    suffix = ref[1:] if isinstance(ref, str) and ref.startswith(letter) else ""
    return f"{letter}axis{suffix}"


#: Contrast a series colour must reach against the page to be set as axis text
#: (WCAG AA for the small tick labels).
AXIS_TEXT_CONTRAST = 4.5
#: The px default title of a wide-form value axis.
_WIDE_VALUE_TITLE = "value"
#: An axis title names at most this many series (``label_wide_series`` too).
_MAX_NAMED_AXIS_SERIES = 3


def series_text_colour(colour: str, mode: str) -> str | None:
    """``colour`` as text on the plot's page: the same hue, deepened on a light
    page (lightened on a dark one) until it reads. None when it is not a hex
    colour (a ``rgb()`` or named colour is left to the theme's ink)."""
    from depictio.models import palettes
    from depictio.models.palettes import ui_hues

    if not (isinstance(colour, str) and colour.startswith("#") and len(colour) in (4, 7)):
        return None
    if len(colour) == 4:
        colour = "#" + "".join(c * 2 for c in colour[1:])
    page = palettes.chrome(mode)["surface"]
    try:
        lightness, chroma, hue = ui_hues.hex_to_oklch(colour)
        out = colour.upper()
        step = -0.01 if mode == "light" else 0.01
        while ui_hues.contrast(out, page) < AXIS_TEXT_CONTRAST and 0.05 < lightness < 0.98:
            lightness += step
            out = ui_hues.oklch_to_hex(lightness, chroma, hue).upper()
    except (ValueError, TypeError, IndexError):
        return None
    return out


def _series_label(trace: Any) -> str:
    import html

    return html.escape(str(trace.name or ""), quote=False)


def colour_axes_by_series(fig: go.Figure, by_axis: dict[str, list[Any]], mode: str) -> None:
    """Tie each y axis of a two-axis figure to the series it measures.

    An axis carrying one series wears that series' colour (made readable as
    text): title, tick labels and axis line. An axis carrying several keeps
    neutral ticks (no one series owns them) and its title lists the series,
    each name in its own colour, so bars still map to the left axis. Every
    part the author styled is kept.
    """
    from depictio.models import palettes

    for key, on_axis in by_axis.items():
        axis = fig.layout[key]
        named = [t for t in on_axis if t.name and _own_colour(t)]
        if not named:
            continue
        if len(on_axis) == 1:
            ink = series_text_colour(_own_colour(on_axis[0]) or "", mode)
            if ink is None:
                continue
            if axis.title.font.color is None:
                axis.title.font.color = ink
            if axis.tickfont.color is None:
                axis.tickfont.color = ink
            if axis.linecolor is None:
                axis.linecolor = ink
                if axis.showline is None:
                    axis.showline = True
            continue
        # Only the title px or ``label_wide_series`` wrote (the names, comma
        # separated); a title the author chose, or a long list, stays.
        title = axis.title.text
        written = (None, _WIDE_VALUE_TITLE, ", ".join(str(t.name) for t in on_axis))
        if title not in written or len(named) > _MAX_NAMED_AXIS_SERIES:
            continue
        parts = []
        for trace in named:
            ink = series_text_colour(_own_colour(trace) or "", mode)
            label = _series_label(trace)
            parts.append(f"<span style='color:{ink}'>{label}</span>" if ink else label)
        axis.title.text = " · ".join(parts)
        # The text between the names (and a name in no colour of its own) is
        # title ink, not the theme's faint tick grey.
        if axis.title.font.color is None:
            axis.title.font.color = palettes.chrome(mode)["text"]


def style_series_figure(
    fig: go.Figure,
    visu_type: str,
    kwargs: dict[str, Any],
    *,
    theme: str = "light",
    secondary: bool = False,
) -> bool:
    """Give a figure of several series its default look; True when it did.

    Several series: several Y columns, a secondary axis, or a line/area chart
    drawn as more than one line (px ``color``). One plot only: facets,
    animation frames, marginals and horizontal charts keep px's look.

    - each series in the figure's palette, in order (a secondary series
      without a colour takes the next slot);
    - lines at the palette's width, a dot on each point of a short series, in
      a ring of the surface colour (``markers`` the author set wins); the line
      shape stays as drawn (no smoothing);
    - bars beside a line are see-through and drawn first, under the line;
      a line on the left over bars on the right takes a higher ``zorder``
      (plotly.js draws a right-hand axis's traces over the left one's, so
      that line disappeared behind the bars);
    - with two y axes, each wears its series' colour
      (``colour_axes_by_series``), and a rate on the right starts at zero;
    - one tooltip per x listing every series (``x unified``), each line
      "name: value" (kept as px wrote it when the author chose hover data);
    - the legend in a row over the plot, without a title for column names;
    - a light grid on the main y axis only (none on a right-hand axis, none
      along x), readable ticks (``axis_number_format``), a tick per year.
    """
    from depictio.models import palettes

    traces = list(fig.data)
    several = isinstance(kwargs.get("y"), list)
    lines_by_colour = visu_type in ("line", "area") and len(traces) >= 2
    if visu_type not in _SERIES_VISU_TYPES or not (several or secondary or lines_by_colour):
        return False
    if any(kwargs.get(k) for k in ("facet_row", "facet_col", "animation_frame")):
        return False
    if kwargs.get("orientation") == "h":
        return False
    if not traces or any(t.type not in _SCATTER_TRACE_TYPES | {"bar"} for t in traces):
        return False

    mode = _theme_mode(theme)
    chrome = palettes.chrome(mode)

    # Colours: the palette in order, for every series that has none yet.
    palette = _figure_palette(fig, kwargs, mode)
    for i, trace in enumerate(traces):
        if _own_colour(trace) is None:
            _set_trace_colour(trace, palette[i % len(palette)])

    bars = [t for t in traces if t.type == "bar"]
    drawn_over = [t for t in traces if t.type in _SCATTER_TRACE_TYPES]
    lines = [t for t in drawn_over if "lines" in (t.mode or "")]

    # Bar + line: the bars recede, the line is drawn on top of them.
    if bars and drawn_over:
        for trace in bars:
            if trace.marker.opacity is None and trace.opacity is None:
                trace.marker.opacity = COMBO_BAR_OPACITY

        # Only bars on a right-hand axis need ``zorder`` to sit under a line on
        # the left one (an overlaying axis is drawn on top, so bars on the left
        # already are). plotly.js 2.35 draws no axis line once traces carry a
        # zorder, so it is set only where it is needed.
        def on_right(trace: Any) -> bool:
            return trace.yaxis not in (None, "y")

        if any(on_right(t) for t in bars) and any(not on_right(t) for t in drawn_over):
            for trace in bars:
                if trace.zorder is None:
                    trace.zorder = 0
            for trace in drawn_over:
                if trace.zorder is None:
                    trace.zorder = 1
        if fig.layout.bargap is None:
            # Slimmer bars: a block as wide as its slot outweighs the line.
            fig.layout.bargap = COMBO_BAR_GAP
        ordered = bars + drawn_over
        if ordered != traces:
            fig.data = tuple(ordered)

    spec = palettes.line_style(len(lines))
    for trace in lines:
        if trace.line.width is None:
            trace.line.width = spec["width"]
        n = len(trace.x) if trace.x is not None else 0
        if (
            trace.mode == "lines"
            and not trace.fill
            and kwargs.get("markers") is None
            and 0 < n <= spec["marker_max_points"]
        ):
            trace.mode = "lines+markers"
            if trace.marker.size is None:
                trace.marker.size = palettes.line_marker_size(trace.line.width)
            if trace.marker.color is None:
                trace.marker.color = trace.line.color
            if trace.marker.line.width is None:
                trace.marker.line.width = 1.5
                trace.marker.line.color = chrome["surface"]

    # One tooltip per x. Not for a scatter: its x values repeat, row by row.
    if visu_type != "scatter" and fig.layout.hovermode is None:
        fig.layout.hovermode = "x unified"
        if not (kwargs.get("hover_name") or kwargs.get("hover_data")):
            for trace in fig.data:
                trace.hovertemplate = SERIES_HOVERTEMPLATE

    legend = fig.layout.legend
    if legend.orientation is None and legend.y is None:
        fig.update_layout(
            legend={
                "orientation": "h",
                "x": 0,
                "xanchor": "left",
                "y": 1.02,
                "yanchor": "bottom",
                "itemsizing": "constant",
                "bgcolor": "rgba(0,0,0,0)",
            }
        )
        if several or secondary:
            # The series are columns: a "variable" title says nothing.
            fig.update_layout(legend_title_text="")

    # Axes.
    stacking = fig.layout.barmode in (None, "relative", "stack")
    by_axis: dict[str, list[Any]] = {}
    for trace in fig.data:
        by_axis.setdefault(_axis_ref_key(trace.yaxis, "y"), []).append(trace)
    for key, on_axis in by_axis.items():
        axis = fig.layout[key]
        stacked = stacking and sum(1 for t in on_axis if t.type == "bar") > 1
        formats = axis_number_format([t.y for t in on_axis], stacked=stacked)
        if formats and axis.tickformat is None and axis.type in (None, "linear", "-"):
            axis.tickformat = formats[0]
            if axis.hoverformat is None:
                axis.hoverformat = formats[1]
        if axis.overlaying:
            if axis.showgrid is None:
                axis.showgrid = False
            if axis.zeroline is None:
                axis.zeroline = False
        elif axis.gridcolor is None:
            axis.gridcolor = chrome["grid"]
        if axis.overlaying and formats and formats[0].endswith("%"):
            # A rate measured from zero: 14.4-15.4% drawn full height made a
            # one-point change look like a collapse.
            if axis.range is None and axis.rangemode is None and axis.autorange is None:
                axis.rangemode = "tozero"
    if secondary:
        colour_axes_by_series(fig, by_axis, mode)
    xaxis = fig.layout.xaxis
    if xaxis.showgrid is None:
        xaxis.showgrid = False
    if xaxis.dtick is None and xaxis.tickmode is None and _unit_ticks(fig.data[0].x):
        xaxis.dtick = 1
        if xaxis.tickformat is None:
            xaxis.tickformat = "d"
    return True


#: Margins around a plot with cartesian axes: room for tick labels and titles
#: (``automargin`` grows them when the labels need more).
AXES_MARGIN = {"l": 50, "r": 20, "t": 40, "b": 40}
#: Margins around a figure with no axes (treemap, sunburst, icicle, pie, funnel
#: area): nothing to label below or beside it, so the axis margins were dead
#: space under the tiles. The tile header names the figure, so without a plot
#: title the top is as tight as the sides (``AXIS_FREE_TITLE_MARGIN_T`` with one;
#: a treemap, see ``default_margin``, none at all).
AXIS_FREE_MARGIN = {"l": 8, "r": 8, "t": 8, "b": 8}
#: Top margin of an axis-free figure that carries a plot title.
AXIS_FREE_TITLE_MARGIN_T = 40
#: Trace types drawn without cartesian axes.
AXIS_FREE_TRACE_TYPES = frozenset({"treemap", "sunburst", "icicle", "pie", "funnelarea"})


def default_margin(fig: go.Figure) -> dict[str, int]:
    """The default margins for ``fig``: tight when no trace has axes.

    A treemap without its path bar gets no top margin at all: plotly pads the
    root of the tree like any parent (``marker.pad.t``, the header strip of a
    branch), an empty strip at the top of the plot that already parts the
    tiles from the tile header. A visible path bar is drawn in the top margin
    once a reader zooms in, so it keeps the margin.
    """
    if fig.data and all(t.type in AXIS_FREE_TRACE_TYPES for t in fig.data):
        margin = dict(AXIS_FREE_MARGIN)
        if fig.layout.title.text:
            margin["t"] = AXIS_FREE_TITLE_MARGIN_T
        elif all(t.type == "treemap" and t.pathbar.visible is False for t in fig.data):
            margin["t"] = 0
        return margin
    return dict(AXES_MARGIN)


#: Top margin when a title and the legend row of ``style_series_figure`` share
#: the space over the plot: the title pinned to the top edge, the legend under it.
TITLE_AND_LEGEND_MARGIN_PX = 84


def make_room_for_title_and_legend(fig: go.Figure) -> None:
    """Keep a plot title off the legend row laid over the plot.

    Call after the figure's margins are set. plotly centres the title in the
    top margin, which the legend has just grown: the two were drawn over each
    other. The title goes to the top edge and the margin holds both.
    """
    legend = fig.layout.legend
    title = fig.layout.title
    if not (title.text and legend.orientation == "h" and legend.yanchor == "bottom"):
        return
    if legend.y is None or legend.y < 1:
        return
    if title.yref is None and title.y is None:
        title.update(yref="container", y=1, yanchor="top", pad={"t": 14})
    current = fig.layout.margin.t
    if current is None or current < TITLE_AND_LEGEND_MARGIN_PX:
        fig.layout.margin.t = TITLE_AND_LEGEND_MARGIN_PX


def _hierarchy_value_format(values: Any) -> str:
    """Whole numbers (and anything from a hundred up) in full, else 3 digits."""
    import numpy as np

    array = _finite(values)
    if array is None or array.size == 0:
        return ",.0f"
    if float(np.abs(array).max()) >= 100 or bool(np.all(array == np.round(array))):
        return ",.0f"
    return ",.3~g"


#: How far each level of a hierarchy steps from its parent (OKLCH): lighter on
#: a light page, deeper on a dark one, so the inner rings stay the loud ones.
HIERARCHY_LEVEL_TINT = {
    "light": {"dL": 0.075, "dC": -0.025},
    "dark": {"dL": -0.065, "dC": -0.02},
}
#: The deepest and lightest a tinted level gets, so it keeps a trace of its hue.
_HIERARCHY_LIGHTNESS_BOUNDS = (0.38, 0.93)


def _ink_on(fill: str) -> str:
    """Dark or light text for a label set inside ``fill``: the one that reads best.

    The two inks are the light theme's text and surface tokens, the same in
    both themes: a tile's colour, not the page's, decides.
    """
    from depictio.models import palettes
    from depictio.models.palettes.cvd import contrast_ratio

    light = palettes.chrome("light")
    dark_ink, light_ink = light["hover_text"], light["surface"]
    try:
        darker = contrast_ratio(dark_ink, fill) >= contrast_ratio(light_ink, fill)
    except (ValueError, TypeError, IndexError):
        return dark_ink
    return dark_ink if darker else light_ink


def hierarchy_node_colours(
    ids: list[Any],
    parents: list[Any],
    labels: list[Any],
    palette: list[str],
    mode: str,
    explicit: dict[str, str] | None = None,
) -> list[str]:
    """One colour per node: its top-level branch's hue, a tint lighter per level.

    Branches take the palette in the order of their names (a reorder of the
    data, or a filter that changes the sizes, does not repaint them); a
    remainder name (Other, Unknown, NA) takes its semantic grey, and an entry
    of the author's ``color_discrete_map`` wins.
    """
    from depictio.models import palettes
    from depictio.models.palettes import ui_hues

    parent_of = {str(i): (str(p) if p not in (None, "") else "") for i, p in zip(ids, parents)}
    label_of = {str(i): str(label) for i, label in zip(ids, labels)}

    def root_and_depth(node: str) -> tuple[str, int]:
        depth = 0
        seen = {node}
        while parent_of.get(node):
            node = parent_of[node]
            if node in seen:  # a cycle: plotly refuses it anyway
                break
            seen.add(node)
            depth += 1
        return node, depth

    def remainder(node: str) -> Any:
        label = label_of.get(node, "")
        return "na" if label == HIERARCHY_MISSING_LABEL else palettes.reserved_kind(label)

    tops = [str(i) for i in ids if not parent_of.get(str(i))]
    hues: dict[str, str] = {}
    free = sorted(
        (t for t in tops if remainder(t) is None),
        key=lambda t: label_of.get(t, "").casefold(),
    )
    for i, top in enumerate(free):
        hues[top] = palette[i % len(palette)]
    for top in tops:
        kind = remainder(top)
        if kind is not None:
            hues[top] = palettes.semantic(kind, mode)
        own = (explicit or {}).get(label_of.get(top, ""))
        if isinstance(own, str) and own:
            hues[top] = own

    tint = HIERARCHY_LEVEL_TINT[_theme_mode(mode)]
    colours: list[str] = []
    for node in (str(i) for i in ids):
        top, depth = root_and_depth(node)
        hue = hues.get(top) or palette[0]
        if depth:
            try:
                lightness, _, _ = ui_hues.hex_to_oklch(hue)
                target = lightness + tint["dL"] * depth
                target = (
                    min(target, max(lightness, _HIERARCHY_LIGHTNESS_BOUNDS[1]))
                    if tint["dL"] > 0
                    else max(target, min(lightness, _HIERARCHY_LIGHTNESS_BOUNDS[0]))
                )
                hue = ui_hues.adjusted(hue, {"dL": target - lightness, "dC": tint["dC"] * depth})
            except (ValueError, TypeError, IndexError):
                pass  # not a hex colour (a CSS name): every level in the hue itself
        colours.append(hue)
    return colours


#: Corner radius of a treemap tile, the radius bars use too.
_HIERARCHY_CORNER_RADIUS_PX = 6


def _hierarchy_texttemplates(trace: Any, visu_type: str, value_format: str) -> str | list[str]:
    """A label per node: a branch names itself and its share, a leaf its name.

    A treemap's branch is its header strip, one line: the name and the total.
    A leaf tile is the name over its value. A sunburst's branch ring is wide
    enough for the name over its share of the whole; an outer slice keeps the
    name alone, the room a narrow wedge has.
    """
    ids = list(trace.ids) if trace.ids is not None else []
    parent_of = dict(zip(ids, list(trace.parents) if trace.parents is not None else []))
    # A node is drawn as a branch only when its children are drawn too: below
    # `maxdepth` a node with children is the outermost ring, a leaf to the eye.
    max_depth = trace.maxdepth if isinstance(trace.maxdepth, int) and trace.maxdepth > 0 else None

    def depth(node: Any) -> int:
        level, seen = 1, set()
        while parent_of.get(node) and node not in seen:
            seen.add(node)
            node = parent_of[node]
            level += 1
        return level

    has_children = {p for p in parent_of.values() if p}
    parents = {node for node in has_children if max_depth is None or depth(node) < max_depth}
    # The value under the name, smaller and paler: the name is read first.
    small = "<span style='font-size:0.8em;font-weight:400;fill-opacity:0.72'>"
    if visu_type == "treemap":
        branch = f"<b>%{{label}}</b>   {small}%{{value:{value_format}}}</span>"
        leaf = f"<b>%{{label}}</b><br>{small}%{{value:{value_format}}}</span>"
    else:
        branch = (
            f"<b>%{{label}}</b><br>{small}%{{value:{value_format}}} · %{{percentRoot:.0%}}</span>"
        )
        leaf = f"<b>%{{label}}</b><br>{small}%{{value:{value_format}}}</span>"
    if not ids:
        return leaf
    return [branch if node in parents else leaf for node in ids]


def style_hierarchy_figure(
    fig: go.Figure, visu_type: str, kwargs: dict[str, Any], *, theme: str = "light"
) -> bool:
    """Give a sunburst or treemap its default look; True when it did.

    - each top-level branch in a colour of the figure's palette, every level
      below it a little lighter (``hierarchy_node_colours``), unless the author
      colours by a column; the labels in the ink that reads on their tile;
    - a thin gap in the surface colour between the tiles;
    - the label on each tile (a treemap adds the value); a name too small to
      read is hidden rather than shrunk;
    - a tooltip naming the label, the value and its share of the whole.
    """
    from depictio.models import palettes

    if visu_type not in ("sunburst", "treemap") or len(fig.data) != 1:
        return False
    trace = fig.data[0]
    if trace.type != visu_type:
        return False
    mode = _theme_mode(theme)
    chrome = palettes.chrome(mode)

    if not kwargs.get("color") and trace.marker.colors is None and trace.ids is not None:
        explicit = kwargs.get("color_discrete_map")
        colours = hierarchy_node_colours(
            list(trace.ids),
            list(trace.parents) if trace.parents is not None else [],
            list(trace.labels) if trace.labels is not None else list(trace.ids),
            _figure_palette(fig, kwargs, mode),
            mode,
            explicit if isinstance(explicit, dict) else None,
        )
        trace.marker.colors = colours
        if trace.insidetextfont.color is None:
            trace.insidetextfont.color = [_ink_on(c) for c in colours]

    if trace.marker.line.width is None:
        trace.marker.line.width = 2.5 if visu_type == "sunburst" else 2
        trace.marker.line.color = chrome["surface"]

    value_format = _hierarchy_value_format(trace.values)
    if trace.texttemplate is None and trace.textinfo is None:
        trace.texttemplate = _hierarchy_texttemplates(trace, visu_type, value_format)
    if visu_type == "treemap":
        if trace.root.color is None:
            trace.root.color = "rgba(0,0,0,0)"
        # The levels are tinted already: plotly's own fade darkened a header
        # after picking its text colour, dark text on a darkened header.
        if trace.marker.depthfade is None:
            trace.marker.depthfade = False
        if trace.marker.pad.t is None:
            trace.marker.pad = {"t": 24, "l": 4, "r": 4, "b": 4}
        if trace.marker.cornerradius is None:
            trace.marker.cornerradius = _HIERARCHY_CORNER_RADIUS_PX
        # A tile's name sits in its middle, as a slice's does; the branch
        # headers keep their strip along the top.
        if trace.textposition is None:
            trace.textposition = "middle center"
        # The path bar is drawn in the top margin once a reader zooms in, so
        # it needed a margin that stood empty over the tiles until then: a
        # band under the tile header. Clicking a zoomed branch's header zooms
        # back out, so the bar adds nothing a reader needs.
        if trace.pathbar.visible is None:
            trace.pathbar.visible = False
        # A size most tiles fit: the uniform text hides a label rather than
        # shrinking it, and at plotly's 12px a third of the leaves went blank.
        if trace.insidetextfont.size is None:
            trace.insidetextfont.size = 11
    if fig.layout.uniformtext.mode is None:
        fig.update_layout(uniformtext={"minsize": 10, "mode": "hide"})

    if not (kwargs.get("hover_name") or kwargs.get("hover_data") or kwargs.get("color")):
        values = kwargs.get("values")
        labels = kwargs.get("labels") if isinstance(kwargs.get("labels"), dict) else {}
        measure = str(labels.get(values) or values) if isinstance(values, str) else "Rows"
        trace.hovertemplate = (
            f"<b>%{{label}}</b><br>{measure}: %{{value:{value_format}}}"
            "<br>%{percentRoot:.1%} of the total<extra></extra>"
        )
    return True


def _check_columns_exist(plot_df: Any, kwargs: dict[str, Any]) -> None:
    """Raise a ``ValueError`` naming the parameter and column px cannot find.

    px would raise on the same input, but its message lists the columns of the
    frame it was handed, which the loader has projected down to the referenced
    columns: the list is no guide to what the data collection holds. Only bare
    column names are checked (a list for ``y`` is checked per entry); anything
    px reads differently, such as a dict or an array, is left to px.
    """
    present = set(plot_df.columns)
    for param in sorted(_PX_COLUMN_PARAMS & kwargs.keys()):
        value = kwargs[param]
        names = [value] if isinstance(value, str) else value
        if not isinstance(names, (list, tuple)):
            continue
        for name in names:
            if isinstance(name, str) and name not in present:
                raise ValueError(
                    f"Column '{name}' (parameter '{param}') is not in the data collection: "
                    f"pick another column or clear '{param}'."
                )


def create_figure_from_data(
    df: Any,
    visu_type: str,
    dict_kwargs: dict,
    theme: str = "light",
    selection_enabled: bool = False,
    selection_column: str | None = None,
    max_points: int | None = None,
    render_stats: dict[str, Any] | None = None,
) -> go.Figure:
    """
    Create Plotly figure from DataFrame and parameters.

    Args:
        df: Polars DataFrame with data
        visu_type: Visualization type (scatter, line, bar, box)
        dict_kwargs: Figure parameters
        theme: Theme name (light or dark)
        selection_enabled: Whether to enable scatter selection filtering
        selection_column: Column to include in customdata for selection extraction
        max_points: Point-plot downsampling target (falls back to
            ``FIGURE_MAX_POINTS``). Only applies to the scatter family.
        render_stats: Optional out-dict. When provided, it is populated with
            ``{"displayed": int, "sampled": bool}`` reflecting the plotted marker
            count so the caller can surface a "sampled" indicator to the client.

    Returns:
        Plotly Figure object
    """

    import polars as pl

    try:
        # Modern plotly.express consumes Polars natively (via narwhals), so we
        # keep the frame in Polars and skip the full pandas copy that used to
        # happen on every figure. plotly-complexheatmap (the heatmap branch
        # below) also accepts Polars now, so no conversion is needed there either.
        if isinstance(df, pl.DataFrame):
            plot_df = df
        elif hasattr(df, "to_pandas"):
            # e.g. a pyarrow Table — normalise to Polars once.
            plot_df = pl.from_pandas(df.to_pandas())
        else:
            # Legacy pandas input.
            plot_df = pl.from_pandas(df)

        # `mantine_light`/`mantine_dark` Plotly templates are registered
        # natively now that Dash/dmc is gone. Ensure they exist before px
        # consumes the template name — covers every caller (API inline, Celery
        # task, worker prerender), not just the endpoint-level guards.
        from depictio.api.v1.services.figure.mantine_templates import ensure_mantine_templates

        ensure_mantine_templates()

        template = get_theme_template(theme)

        cleaned_kwargs = normalize_series_kwargs(clean_px_kwargs(dict_kwargs))
        secondary_axis = pop_secondary_axis(cleaned_kwargs)

        # An explicit template choice (component picker or dashboard brand theme)
        # wins; otherwise follow the UI theme (see resolve_template_override).
        if resolve_template_override(cleaned_kwargs.get("template")) is None:
            cleaned_kwargs["template"] = template

        if selection_enabled and selection_column and selection_column in plot_df.columns:
            existing_custom_data = cleaned_kwargs.get("custom_data", [])
            if isinstance(existing_custom_data, str):
                # If it's a single column name, convert to list
                existing_custom_data = [existing_custom_data]
            elif not isinstance(existing_custom_data, list):
                existing_custom_data = []

            if selection_column not in existing_custom_data:
                cleaned_kwargs["custom_data"] = [selection_column] + list(existing_custom_data)

        # Heatmap uses plotly-complexheatmap instead of px
        if visu_type.lower() == "heatmap":
            from plotly_complexheatmap import ComplexHeatmap

            # Extract dynamic column annotations from recipe-generated column
            if "_col_annotations_json" in plot_df.columns:
                if "col_annotations" not in cleaned_kwargs or not cleaned_kwargs.get(
                    "col_annotations"
                ):
                    try:
                        raw_val = plot_df["_col_annotations_json"][0]
                        if isinstance(raw_val, str):
                            cleaned_kwargs["col_annotations"] = raw_val
                        elif isinstance(raw_val, dict):
                            cleaned_kwargs["col_annotations"] = raw_val
                    except Exception as e:
                        logger.error(f"Failed to extract _col_annotations_json: {e}")
                plot_df = plot_df.drop("_col_annotations_json")

            heatmap_kwargs = collect_heatmap_kwargs(cleaned_kwargs)

            # Sanitize col_annotations: remove annotations with None/empty values
            # (ComplexHeatmap crashes on None in categorical color mapping)
            if "col_annotations" in heatmap_kwargs and isinstance(
                heatmap_kwargs["col_annotations"], dict
            ):
                heatmap_kwargs["col_annotations"] = {
                    k: v
                    for k, v in heatmap_kwargs["col_annotations"].items()
                    if not any(val is None or val == "" for val in v.get("values", []))
                }

            hm = ComplexHeatmap.from_dataframe(plot_df, **heatmap_kwargs)
            fig = hm.to_plotly()
            fig.update_layout(
                autosize=True,
                width=None,
                height=None,
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
            )
            return fig

        # Gate on the curated registry, not a stale hand-maintained subset.
        # The previous hardcoded list (scatter/line/bar/box/histogram) silently
        # downgraded every advanced Plotly Express type — density_heatmap,
        # density_contour, area, funnel, strip, violin, ecdf, scatter_matrix —
        # to scatter, even though they're all in ALLOWED_VISUALIZATIONS and
        # picked up by parameter discovery in the builder. Use the same
        # registry the builder uses so add-a-viz only touches one place.
        from depictio.api.v1.services.figure.definitions import (
            ALLOWED_VISUALIZATIONS,
        )

        if visu_type not in ALLOWED_VISUALIZATIONS:
            logger.warning(
                f"Unsupported visualization type: {visu_type!r} "
                f"(not in ALLOWED_VISUALIZATIONS), defaulting to scatter"
            )
            visu_type = "scatter"

        # Plotly rejects NaN in the marker `size` property with a hard
        # ValueError. When the user picks a column that has missing values for
        # some rows (common in viralrecon summary metrics where unassigned
        # samples have null variant counts), drop those rows so the rest of
        # the dataset still renders.
        size_col = cleaned_kwargs.get("size")
        if isinstance(size_col, str) and size_col in plot_df.columns:
            # Drop both null and (for float columns) NaN — Plotly rejects either
            # in marker.size. ``is_not_nan`` is only valid on float dtypes.
            keep = pl.col(size_col).is_not_null()
            if plot_df[size_col].dtype in (pl.Float32, pl.Float64):
                keep = keep & pl.col(size_col).is_not_nan()
            before = plot_df.height
            plot_df = plot_df.filter(keep)
            dropped = before - plot_df.height
            if dropped:
                logger.info(
                    f"create_figure_from_data: dropped {dropped} row(s) with "
                    f"NaN in size column '{size_col}'"
                )
            if plot_df.height == 0:
                # px sizes markers from ``size.max()``, which is None on an
                # empty frame and fails with an opaque "NoneType / int".
                if before:
                    raise ValueError(
                        f"Column '{size_col}' (parameter 'size') has no value in any row: "
                        "pick another size column or clear 'size'."
                    )
                raise ValueError(
                    f"No rows to plot with 'size' set to '{size_col}': "
                    "the data is empty after filtering."
                )

        plot_df = _prepare_trendline(plot_df, cleaned_kwargs)
        plot_df = _prepare_hierarchy(plot_df, cleaned_kwargs)

        # Downsample very large mark-per-row plots and prefer WebGL so the
        # serialised figure stays small and the browser stays responsive.
        # ``max_points``: None → module default; <= 0 → sampling disabled (the
        # caller asked for a full, uncapped render); > 0 → explicit cap.
        if max_points is None:
            point_cap: int | None = FIGURE_MAX_POINTS
        elif max_points <= 0:
            point_cap = None
        else:
            point_cap = max_points
        if (
            point_cap is not None
            and visu_type in _SAMPLABLE_PLOT_TYPES
            and plot_df.height > point_cap
        ):
            original_height = plot_df.height
            if visu_type in _ORDERED_PLOT_TYPES:
                # Series: thin by ordered decimation, never at random.
                plot_df = _decimate_ordered(plot_df, cleaned_kwargs.get("x"), point_cap)
                how = "decimated"
            else:
                plot_df = plot_df.sample(n=point_cap, seed=0)
                how = "downsampled"
            if render_stats is not None:
                render_stats["sampled"] = True
            logger.info(
                f"create_figure_from_data: {how} {visu_type} from "
                f"{original_height} to {plot_df.height} points to cap payload size"
            )
        if render_stats is not None:
            render_stats.setdefault("sampled", False)
            render_stats["displayed"] = plot_df.height
        if visu_type == "scatter":
            # px.scatter renders SVG by default for small N; force WebGL so even
            # the capped point count draws on the GPU instead of as DOM/SVG nodes.
            # (Unsupported kwargs are dropped by the signature filter below.)
            cleaned_kwargs.setdefault("render_mode", "webgl")

        plot_func = getattr(px, visu_type)

        # Drop kwargs the target px function doesn't accept. The builder's
        # dict_kwargs can carry leftovers from a previous visu type (e.g.,
        # `markers=True` chosen while in line/scatter still in dict_kwargs
        # after the user switches to strip / funnel which don't take that
        # kwarg). Without this filter px raises a hard TypeError and the
        # whole render fails. The signature inspection is cheap (cached per
        # function by inspect) and forwarding-friendly via **kwargs.
        import inspect

        try:
            sig = inspect.signature(plot_func)
            accepts_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if not accepts_var_kw:
                allowed_names = set(sig.parameters.keys())
                dropped = {k: cleaned_kwargs[k] for k in cleaned_kwargs if k not in allowed_names}
                if dropped:
                    logger.info(
                        f"create_figure_from_data: dropping {len(dropped)} kwarg(s) "
                        f"not accepted by px.{visu_type}: {sorted(dropped.keys())}"
                    )
                    cleaned_kwargs = {k: v for k, v in cleaned_kwargs.items() if k in allowed_names}
        except (ValueError, TypeError) as sig_err:
            # signature() can fail on C-extension callables; fall through and
            # let plotly handle (or fail loudly on) whatever we pass.
            logger.debug(
                f"create_figure_from_data: signature inspection failed for "
                f"px.{visu_type}: {sig_err}"
            )

        _check_columns_exist(plot_df, cleaned_kwargs)

        fig = plot_func(plot_df, **cleaned_kwargs)
        _value_axis_title_from_labels(fig, visu_type, cleaned_kwargs)
        label_wide_series(fig, cleaned_kwargs)
        secondary_added = bool(secondary_axis) and add_secondary_axis(
            fig, plot_df, visu_type, cleaned_kwargs, secondary_axis
        )
        style_series_figure(fig, visu_type, cleaned_kwargs, theme=theme, secondary=secondary_added)
        style_hierarchy_figure(fig, visu_type, cleaned_kwargs, theme=theme)

        layout_updates: dict[str, Any] = {
            "paper_bgcolor": "rgba(0,0,0,0)",
            "plot_bgcolor": "rgba(0,0,0,0)",
            "margin": default_margin(fig),
            "uirevision": "persistent",
        }

        if selection_enabled:
            layout_updates["clickmode"] = "event+select"
            layout_updates["dragmode"] = "lasso"

        fig.update_layout(**layout_updates)
        make_room_for_title_and_legend(fig)
        # A floor, not a ceiling — see the same pair in `aggregate.py`. Without
        # this a fixed 40px bottom margin clips rotated category labels
        # mid-glyph and lets the axis title overwrite them.
        fig.update_xaxes(automargin=True)
        fig.update_yaxes(automargin=True)

        return fig

    except Exception as e:
        logger.error(f"Figure creation failed: {e}", exc_info=True)
        return create_error_figure(f"Error: {str(e)}", theme)
