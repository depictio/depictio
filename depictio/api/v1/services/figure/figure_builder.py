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


def label_wide_series(fig: go.Figure, kwargs: dict[str, Any]) -> None:
    """Name px's wide-form series and axis the way the author labels columns.

    px names each series by its column and titles the shared axis "value"
    and the legend "variable". A column with a ``labels`` entry shows that
    label in the legend; an unlabelled "value" axis takes the series' names
    (a few of them) and the "variable" legend title goes. The trace keeps the
    column as its ``legendgroup``, which is what the serverless binder reads.
    """
    y = kwargs.get("y")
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
    sequence = kwargs.get("color_discrete_sequence")
    colour = (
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
    # axis now draws its ticks; laid out in a row under the plot instead,
    # unless the author placed it. Against the bottom of the whole figure, as
    # the minimal style does (`style_presets._style_legend`): a paper-relative
    # offset lands on the x-axis title in a short tile. The legend reserves
    # the bottom margin it takes.
    if fig.layout.legend.orientation is None and fig.layout.legend.y is None:
        fig.update_layout(
            legend={
                "orientation": "h",
                "x": 0.5,
                "xanchor": "center",
                "y": 0,
                "yref": "container",
                "yanchor": "bottom",
                "title": {"text": ""},
            }
        )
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

        fig = plot_func(plot_df, **cleaned_kwargs)
        _value_axis_title_from_labels(fig, visu_type, cleaned_kwargs)
        label_wide_series(fig, cleaned_kwargs)
        if secondary_axis:
            add_secondary_axis(fig, plot_df, visu_type, cleaned_kwargs, secondary_axis)

        layout_updates: dict[str, Any] = {
            "paper_bgcolor": "rgba(0,0,0,0)",
            "plot_bgcolor": "rgba(0,0,0,0)",
            "margin": {"l": 50, "r": 20, "t": 40, "b": 40},
            "uirevision": "persistent",
        }

        if selection_enabled:
            layout_updates["clickmode"] = "event+select"
            layout_updates["dragmode"] = "lasso"

        fig.update_layout(**layout_updates)
        # A floor, not a ceiling — see the same pair in `aggregate.py`. Without
        # this a fixed 40px bottom margin clips rotated category labels
        # mid-glyph and lets the axis title overwrite them.
        fig.update_xaxes(automargin=True)
        fig.update_yaxes(automargin=True)

        return fig

    except Exception as e:
        logger.error(f"Figure creation failed: {e}", exc_info=True)
        return create_error_figure(f"Error: {str(e)}", theme)
