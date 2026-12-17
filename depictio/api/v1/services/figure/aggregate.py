"""Scan-level aggregation for reducing visualisations.

Plotly Express takes a *frame* and reduces it client-of-Polars-side: `px.box`
receives every row and ships every raw value inside the trace, so a 28 M-row box
plot means a 28 M-row collect plus tens of MB of trace JSON. But a box plot is
seven numbers per group, a histogram is one count per bin, a density heatmap is
a count per cell — all of which Polars can compute as a pushdown over parquet
without materialising a single row.

This module plans that reduction from the builder's ``dict_kwargs`` and executes
it against a lazy Delta scan (``deltatables_utils.open_deltatable_scan``).

Design rules:

- **Exactness first.** ``histogram`` / ``density_*`` / ``bar`` / ``funnel`` are
  computed exactly — the aggregate is the same number px would have arrived at,
  just reached without collecting. ``violin`` and ``ecdf`` are approximate (they
  need the distribution's shape, which has no small exact summary). ``box`` is
  exact except for its three quartiles on large frames: those are order
  statistics, the only reduction here that forces Polars to sort, so above
  ``box_sample_rows_per_group`` they are computed on a per-group sample while
  the extremes and counts stay exact. Every approximate path says so via
  ``render_stats["sampled"]``.
- **Bail loudly rather than approximate silently.** ``plan_aggregation`` returns
  ``None`` for anything it can't reproduce faithfully, and the caller falls back
  to the full-load px path. A wrong figure is far worse than a slow one.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from typing import Any

import plotly.express as px
import plotly.graph_objects as go
import polars as pl

from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.services.multiqc.themes import get_theme_template
from depictio.models import palettes
from depictio.recipes.lib.contigs import sort_by_axis

# Reducing visualisations this module can serve. Everything else (the scatter
# family, line/area) is a mark-per-row plot handled by sampling in figure_builder.
# ``funnel`` is deliberately absent: its px signature puts the *value* on x and
# the stage on y (inverted relative to bar), and a funnel's input is a handful of
# stages already — there is no frame to reduce, so it would be risk without gain.
AGGREGATED_VISU = frozenset(
    {"box", "histogram", "density_heatmap", "density_contour", "bar", "violin", "ecdf"}
)

# How the plan is executed:
#   "reduce"    — exact Polars aggregate → graph_objects trace (no px involved)
#   "groupby"   — exact Polars group-by → px on the tiny aggregated frame
#   "subsample" — scan-level uniform subsample → px on the sample (approximate)
_MODE_BY_VISU = {
    "box": "reduce",
    "histogram": "reduce",
    "density_heatmap": "reduce",
    "density_contour": "reduce",
    "bar": "groupby",
    "violin": "subsample",
    "ecdf": "subsample",
}

# Kwargs that change what the marks *mean*, in ways an aggregate can't reproduce.
# Presence of any of these aborts planning. Being conservative here is the whole
# safety story: an unrecognised kwarg must never be silently dropped.
_UNSUPPORTED_KWARGS = frozenset(
    {
        # Extra traces derived from the raw rows.
        "marginal", "marginal_x", "marginal_y", "trendline", "trendline_options",
        "trendline_scope", "trendline_color_override",
        # Per-row identity we'd have to carry through the aggregate.
        "hover_data", "custom_data", "hover_name", "text", "base",
        "error_x", "error_y", "error_z", "size", "symbol", "pattern_shape",
        "line_dash", "line_group", "dimensions",
        # Per-frame animation needs the frame column as a group key *and* an
        # ordering; not worth the complexity for the win.
        "animation_frame", "animation_group",
        # Alternate reductions / layouts we don't reimplement.
        "histfunc", "histnorm", "cumulative", "orientation", "barnorm", "groupnorm",
        "ecdfnorm", "ecdfmode",
        # Both need the raw values a five-number summary no longer has: `points`
        # draws one mark per row on top of the box, and a notch is derived from
        # the sample size around the median. `_build_box` emits neither, so
        # leaving them in the passthrough list meant a box that asked for them
        # got a plain box back and nothing said so.
        "points", "notched",
        # A secondary-axis series (#1522) is a trace `figure_builder` adds after
        # the px call. A bar plan takes it off first and reduces it on the scan
        # (`_secondary_frame`); on every other type it leaves the fast path.
        "y2", "y2_type", "y2_agg",
    }
)  # fmt: skip

# Column-role kwargs the plan understands. Anything else that names a column
# would be dropped by the aggregate, so it lives in _UNSUPPORTED_KWARGS above.
_ROLE_KWARGS = frozenset({"x", "y", "z", "color", "facet_row", "facet_col"})

# Styling kwargs that survive the aggregate untouched (they never reference a
# column). Passed through to px, or onto the layout for the graph_objects paths.
_STYLE_PASSTHROUGH = frozenset(
    {
        "title", "labels", "template", "color_discrete_sequence", "color_discrete_map",
        "color_continuous_scale", "range_color", "category_orders", "log_x", "log_y",
        "range_x", "range_y", "barmode", "boxmode", "violinmode",
        "height", "width", "opacity", "nbins", "nbinsx", "nbinsy", "text_auto",
        # Panel wrap count only — the data reduction is per facet_col category
        # either way. Refusing it would kick every Split-mode figure off the
        # scan aggregation onto a full-frame load.
        "facet_col_wrap",
    }
)  # fmt: skip

# Passthrough kwargs an author may have written as a JSON string in the
# dashboard YAML. The px path decodes these in ``figure_builder``; this module
# is upstream of that, so it decodes its own copy — see ``_as_json``.
_JSON_STYLE_KEYS = frozenset(
    {"color_discrete_map", "color_discrete_sequence", "color_continuous_scale",
     "category_orders", "labels"}
)  # fmt: skip

# Default bin counts when the user didn't pick one. px lets Plotly choose in the
# browser; we must choose server-side because we're the one binning.
_DEFAULT_NBINS = 40
#: Fewest bins an automatic histogram of a small table gets.
_MIN_AUTO_NBINS = 5
_DEFAULT_NBINS_2D = 60

# Upper bound on distinct groups an exact reduction may produce. A group-by on an
# accidentally-high-cardinality column (an ID) would otherwise turn "aggregate to
# something small" into "materialise millions of groups" — the exact failure mode
# this module exists to prevent. Above it we bail to the px path, which at least
# applies its own row cap.
_MAX_GROUPS = 5_000


@dataclass
class AggPlan:
    """A planned reduction: which columns play which role, and how to execute."""

    visu_type: str
    mode: str
    x: str | None = None
    y: str | None = None
    #: Several value columns (``bar`` only: px's wide form, #1522). Each is
    #: summed per group and px draws one series per column; ``y`` is unset then.
    y_columns: list[str] = field(default_factory=list)
    color: str | None = None
    facet_row: str | None = None
    facet_col: str | None = None
    style: dict[str, Any] = field(default_factory=dict)
    #: A secondary-axis series over the bars (``bar`` only, #1522): the spec
    #: ``figure_builder.pop_secondary_axis`` returns. Reduced on the scan too.
    secondary: dict[str, Any] | None = None
    #: ``light`` / ``dark``: picks the variant of the default palette when the
    #: figure sets no colours of its own (set by ``build_aggregated_figure``).
    theme: str = "light"

    @property
    def group_keys(self) -> list[str]:
        """Columns the aggregate groups by, in trace-construction order."""
        keys = [self.x, self.color, self.facet_row, self.facet_col]
        seen: list[str] = []
        for k in keys:
            if k and k not in seen:
                seen.append(k)
        return seen

    @property
    def needed_columns(self) -> list[str]:
        y2 = self.secondary["column"] if self.secondary else None
        cols = self.group_keys + [c for c in (self.y, *self.y_columns, self.x, y2) if c]
        seen: list[str] = []
        for c in cols:
            if c not in seen:
                seen.append(c)
        return seen


def plan_aggregation(visu_type: str, dict_kwargs: dict) -> AggPlan | None:
    """Plan a scan-level reduction, or ``None`` if the figure must go through px.

    ``None`` is returned for: a visu type we don't reduce, a non-dict spec, any
    kwarg in ``_UNSUPPORTED_KWARGS``, a column role whose value isn't a plain
    column name, a missing required role, or faceting on a graph_objects path
    (px builds facet subplots for us; hand-rolling them isn't worth it).
    """
    if not isinstance(dict_kwargs, dict):
        return None
    visu = (visu_type or "").lower()
    if visu not in AGGREGATED_VISU:
        return None

    mode = _MODE_BY_VISU[visu]

    from depictio.api.v1.services.figure.figure_builder import (
        normalize_series_kwargs,
        pop_secondary_axis,
    )

    # Same reading of a list `y` as the px path: one column is that column,
    # several drop `color` (see `normalize_series_kwargs`).
    dict_kwargs = normalize_series_kwargs(dict_kwargs)
    # A bar's secondary series reduces on the scan like the bars do (one row
    # per x for a summed or averaged line); every other type keeps the keys,
    # which `_UNSUPPORTED_KWARGS` then refuses.
    secondary = None
    if visu == "bar":
        dict_kwargs = dict(dict_kwargs)
        secondary = pop_secondary_axis(dict_kwargs)

    style: dict[str, Any] = {}
    roles: dict[str, str | None] = {}
    y_columns: list[str] = []
    for key, value in dict_kwargs.items():
        if value is None or value == "" or value == []:
            continue
        if key in _UNSUPPORTED_KWARGS:
            logger.debug(f"plan_aggregation: {visu} not planned — unsupported kwarg {key!r}")
            return None
        if key == "y" and isinstance(value, list):
            # Several value columns: a bar sums each per group, exactly as px
            # stacks each column's rows. The other reductions take one column.
            if visu != "bar" or not all(isinstance(c, str) for c in value):
                logger.debug(f"plan_aggregation: {visu} not planned — several y columns")
                return None
            y_columns = list(value)
            continue
        if key in _ROLE_KWARGS:
            if not isinstance(value, str):
                logger.debug(f"plan_aggregation: {visu} not planned — {key!r} is not a column name")
                return None
            roles[key] = value
        elif key in _STYLE_PASSTHROUGH:
            style[key] = _as_json(value) if key in _JSON_STYLE_KEYS else value
        else:
            # Unknown key: it may well name a column. Refuse rather than guess.
            logger.debug(f"plan_aggregation: {visu} not planned — unrecognised kwarg {key!r}")
            return None

    plan = AggPlan(
        visu_type=visu,
        mode=mode,
        x=roles.get("x"),
        y=roles.get("y"),
        y_columns=y_columns,
        secondary=secondary,
        color=roles.get("color"),
        facet_row=roles.get("facet_row"),
        facet_col=roles.get("facet_col"),
        style=style,
    )

    # graph_objects paths build their own traces and have no subplot machinery.
    if mode == "reduce" and (plan.facet_row or plan.facet_col):
        logger.debug(f"plan_aggregation: {visu} not planned — faceting needs the px path")
        return None

    # A density grid is binned here, in linear space, while px hands the raw
    # values to Plotly, which bins in the axis's own coordinates — log-spaced
    # bins on a log axis. Same kwarg, different edges, so this one goes back to
    # px rather than drawing a grid that disagrees with the axis under it.
    # `histogram` handles its own log binning below; `box` bins nothing.
    if visu in ("density_heatmap", "density_contour") and (
        style.get("log_x") or style.get("log_y")
    ):
        logger.debug(f"plan_aggregation: {visu} not planned — log axes need px's binning")
        return None

    # Required roles per type.
    if visu in ("box", "violin") and not plan.y:
        return None
    if visu in ("histogram", "ecdf") and not plan.x:
        return None
    if visu in ("density_heatmap", "density_contour") and not (plan.x and plan.y):
        return None
    if visu == "bar" and not plan.x:
        return None

    return plan


def build_aggregated_figure(
    scan: pl.LazyFrame,
    plan: AggPlan,
    theme: str = "light",
    render_stats: dict | None = None,
    template_override: str | None = None,
) -> go.Figure | None:
    """Execute ``plan`` against ``scan`` and return the figure.

    Returns ``None`` when the reduction turns out not to be viable after looking
    at the data (missing column, cardinality blow-up); the caller then falls back
    to the px path. Never raises for data reasons — a fallback is always better
    than a failed render.

    ``template_override`` pins an explicit Plotly template (component- or
    dashboard-level choice); left ``None`` the figure follows the UI theme.
    """
    from depictio.api.v1.services.figure.mantine_templates import ensure_mantine_templates

    ensure_mantine_templates()
    template = template_override or get_theme_template(theme)
    plan = replace(plan, theme=theme)

    try:
        available = set(scan.collect_schema().names())
    except Exception as e:
        logger.warning(f"build_aggregated_figure: schema read failed: {e}")
        return None

    missing = [c for c in plan.needed_columns if c not in available]
    if missing:
        logger.debug(f"build_aggregated_figure: columns {missing} absent — falling back")
        return None

    try:
        if plan.mode == "reduce":
            fig = _build_reduce(scan, plan, render_stats)
        elif plan.mode == "groupby":
            fig = _build_groupby(scan, plan, template, render_stats)
        else:
            fig = _build_subsample(scan, plan, template, render_stats)
    except Exception as e:
        logger.warning(
            f"build_aggregated_figure: {plan.visu_type} aggregation failed "
            f"({type(e).__name__}: {e}) — falling back to the full-load path"
        )
        return None

    if fig is None:
        return None

    if plan.mode == "reduce":
        # px applies the template itself; the graph_objects paths must do it here.
        fig.update_layout(template=template, title=plan.style.get("title"))
        _apply_axis_style(fig, plan)
    from depictio.api.v1.services.figure.figure_builder import (
        default_margin,
        make_room_for_title_and_legend,
    )

    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=default_margin(fig),
        uirevision="persistent",
    )

    make_room_for_title_and_legend(fig)
    # The margins above are a floor, not a ceiling. Fixed, they clip whatever
    # doesn't fit: a bar chart over long category names ("Candidatus_Sacchari-
    # bacteria") rotates its ticks, needs far more than 40px below the plot, and
    # rendered with its labels cut off mid-glyph and the axis title written over
    # them. `automargin` lets each axis grow the margin to fit its own ticks and
    # title, so the tight default still applies to the figures that fit it.
    # Applied here and in `figure_builder`, which pins the same margins for the
    # px path. No-op on figures without cartesian axes (the map family).
    fig.update_xaxes(automargin=True)
    fig.update_yaxes(automargin=True)
    if render_stats is not None:
        render_stats["aggregated"] = True
    return fig


# --------------------------------------------------------------------------- #
# Exact reductions → graph_objects
# --------------------------------------------------------------------------- #


def _apply_axis_style(fig: go.Figure, plan: AggPlan) -> None:
    """Apply the style kwargs that shape the axes rather than the marks.

    px consumes `log_x` / `log_y` / `range_x` / `range_y` / `height` / `width`
    itself, so the two px-backed modes get them for free. The graph_objects
    builders assemble their own figure, and these kwargs sat in `plan.style`
    read by nobody: a histogram asking for a log x axis was accepted, planned,
    and drawn linear, with nothing in the logs to say so.

    A range on a log axis is given in log10 units, the same asymmetry that
    catches shapes and annotations — trace data on that axis stays untransformed.
    A non-positive endpoint has no log to take, so such a range is dropped whole
    rather than half-applied.
    """
    log_x = bool(plan.style.get("log_x"))
    log_y = bool(plan.style.get("log_y"))
    if log_x:
        fig.update_xaxes(type="log")
    if log_y:
        fig.update_yaxes(type="log")

    def _range(value: Any, log: bool) -> list[float] | None:
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            return None
        try:
            lo, hi = float(value[0]), float(value[1])
        except (TypeError, ValueError):
            return None
        if not log:
            return [lo, hi]
        if lo <= 0 or hi <= 0:
            return None
        return [math.log10(lo), math.log10(hi)]

    x_range = _range(plan.style.get("range_x"), log_x)
    if x_range:
        fig.update_xaxes(range=x_range)
    y_range = _range(plan.style.get("range_y"), log_y)
    if y_range:
        fig.update_yaxes(range=y_range)

    size = {k: plan.style[k] for k in ("height", "width") if plan.style.get(k)}
    if size:
        fig.update_layout(**size)


def _build_reduce(scan: pl.LazyFrame, plan: AggPlan, render_stats: dict | None) -> go.Figure | None:
    if plan.visu_type == "box":
        return _build_box(scan, plan, render_stats)
    if plan.visu_type == "histogram":
        return _build_histogram(scan, plan, render_stats)
    return _build_density(scan, plan, render_stats)


def _as_json(value: Any) -> Any:
    """Decode a kwarg that may still be the JSON string an author typed.

    ``color_discrete_map`` and friends arrive from the dashboard YAML as strings
    (``'{"Setosa": "#4C72B0"}'``); the px path decodes them in
    ``figure_builder``, which the aggregate path never reaches. Anything that
    isn't a JSON string is returned untouched, so a caller that already passed a
    dict keeps it.
    """
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (json.JSONDecodeError, ValueError):
        return value


def _trace_colors(plan: AggPlan, names: list[str]) -> list[str | None]:
    """The colour each trace gets, matching what px would have chosen.

    The graph_objects builders add their traces by hand, so nothing assigns a
    colour and Plotly falls back to its own default palette — which is how a
    figure whose author set ``color_discrete_map`` rendered in the default blue/
    red/green while the box plots beside it, built through px, used the map.

    ``color_discrete_map`` wins per name, then ``color_discrete_sequence`` by
    position, then the brand colorway, then the default depictio palette. Same
    precedence px applies, and the sequence cycles the same way for more groups
    than colours.
    """
    mapping = _as_json(plan.style.get("color_discrete_map")) or {}
    sequence = _as_json(plan.style.get("color_discrete_sequence"))
    if not isinstance(sequence, list) or not sequence:
        from depictio.api.v1.services.branding import resolve_effective_brand_theme

        # A branded instance re-tints the mantine templates' colorway, which
        # the px path picks up implicitly — mirror it here so graph_objects
        # builders don't fall back to Plotly's default palette on those
        # deployments. Resolved theme = env defaults + admin overrides, with a
        # colorway derived from the brand palette when none was set explicitly.
        plots = resolve_effective_brand_theme().plots
        brand = plots and ((plan.theme == "dark" and plots.colorway_dark) or plots.colorway)
        sequence = brand or palettes.categorical(None, plan.theme)
    if not isinstance(mapping, dict):
        mapping = {}
    return [mapping.get(name) or sequence[i % len(sequence)] for i, name in enumerate(names)]


def _by_key(frame: pl.DataFrame, keys: list[str], column: str) -> dict[tuple, Any]:
    """``{key tuple: value}`` for a small grouped frame."""
    return {tuple(row[k] for k in keys): row[column] for row in frame.iter_rows(named=True)}


def _attach_quartiles(base: pl.DataFrame, quartiles: pl.DataFrame, keys: list[str]) -> pl.DataFrame:
    """Attach ``_q1``/``_med``/``_q3`` to ``base``, matching on the group keys.

    Done by dict lookup rather than ``DataFrame.join`` for two reasons. Both
    frames are bounded by ``_MAX_GROUPS``, so this is a few thousand tuples at
    worst and the join buys nothing. More importantly, a join that matches null
    group keys needs the kwarg Polars renamed from ``join_nulls`` to
    ``nulls_equal`` — passing either one pins this module to a Polars version,
    and getting it wrong is not a loud failure: the default drops null keys, so
    px's null group would silently vanish from the plot.
    """
    lookup = {
        tuple(row[k] for k in keys): (row["_q1"], row["_med"], row["_q3"])
        for row in quartiles.iter_rows(named=True)
    }
    picked: dict[str, list] = {"_q1": [], "_med": [], "_q3": []}
    for row in base.iter_rows(named=True):
        q1, med, q3 = lookup.get(tuple(row[k] for k in keys), (None, None, None))
        picked["_q1"].append(q1)
        picked["_med"].append(med)
        picked["_q3"].append(q3)
    return base.with_columns(
        [pl.Series(name, values, dtype=pl.Float64) for name, values in picked.items()]
    )


def _group_stride_expr(base: pl.DataFrame, keys: list[str], strides: list[int]) -> pl.Expr:
    """Per-group sampling stride as an inline ``when/then`` chain.

    Built from the tiny exact-pass frame rather than joined back onto the scan.
    A join would cost more than the whole aggregate it is meant to speed up (a
    join over the 14 M-row scan measured ~330 ms against an 81 ms floor), and
    ``LazyFrame.join`` additionally defaults to ``nulls_equal=False``, which
    would silently drop px's null group. A ``when/then`` chain is bounded by
    ``box_sample_max_groups`` branches and stays a scan-level filter.
    """
    chain: Any = pl
    for row, stride in zip(base.iter_rows(named=True), strides):
        cond: pl.Expr | None = None
        for k in keys:
            value = row[k]
            test = pl.col(k).is_null() if value is None else (pl.col(k) == pl.lit(value))
            cond = test if cond is None else (cond & test)
        assert cond is not None  # keys is non-empty whenever this is called
        chain = chain.when(cond).then(pl.lit(stride, dtype=pl.UInt64))
    return chain.otherwise(pl.lit(1, dtype=pl.UInt64))


def _sampled_quartiles(
    scan: pl.LazyFrame,
    plan: AggPlan,
    keys: list[str],
    base: pl.DataFrame,
    counts: list[int],
    per_group: int,
) -> pl.DataFrame | None:
    """Quartiles over a ~``per_group``-row hash sample of each group.

    Returns ``None`` when the sample collapsed and the caller must fall back to
    the exact computation. That check is not paranoia: the hash is taken over a
    *struct of column values*, so it decides per distinct value tuple rather
    than per row. On a low-cardinality projection — a discrete ``y`` with a few
    dozen distinct values — every tuple can hash to the same residue class and
    the "sample" comes back empty or missing whole groups.
    """
    y = plan.y
    assert y is not None

    # ceil division: a group at or below the target gets stride 1, i.e. keeps
    # every row, so small groups come through bit-identical to the exact path.
    strides = [max(1, -(-n // per_group)) for n in counts]

    stride_expr = _group_stride_expr(base, keys, strides)
    sampled_scan = scan.filter(pl.struct(keys + [y]).hash(seed=0) % stride_expr == 0)
    got = (
        sampled_scan.group_by(keys)
        .agg(
            pl.col(y).quantile(0.25, interpolation="linear").alias("_q1"),
            pl.col(y).median().alias("_med"),
            pl.col(y).quantile(0.75, interpolation="linear").alias("_q3"),
            pl.len().alias("_ns"),
        )
        .collect()
    )

    if got.height != base.height:
        logger.info(
            f"_build_box: sample kept {got.height}/{base.height} groups — "
            "hash collapsed on a low-cardinality projection, computing exactly"
        )
        return None

    # A group should retain about n/stride rows. Landing far below that means
    # the distinct-tuple collapse thinned it, not the stride. A quarter of the
    # expectation is deliberately loose: integer strides already undershoot (a
    # 21 032-row group at stride 3 keeps ~7 011, not 10 000), and this guard is
    # here to catch a collapse, not to police sample size.
    kept = _by_key(got, keys, "_ns")
    for row, n, stride in zip(base.iter_rows(named=True), counts, strides):
        got_rows = kept.get(tuple(row[k] for k in keys))
        if got_rows is None or got_rows < max(1, n // stride // 4):
            logger.info("_build_box: sample thinner than the stride implies — computing exactly")
            return None
    return got.drop("_ns")


def _build_box(scan: pl.LazyFrame, plan: AggPlan, render_stats: dict | None) -> go.Figure | None:
    """Box plot from precomputed quartiles.

    Plotly accepts the five-number summary directly (``q1``/``median``/``q3``/
    ``lowerfence``/``upperfence``), which is the whole reason this is cheap: the
    trace carries seven numbers per box instead of every underlying value.

    Two passes. The first is exact and cheap — ``min``/``max``/``mean``/``len``
    are streaming reductions with no sort, and it settles the ``_MAX_GROUPS``
    cardinality question before any expensive work happens. The second computes
    the three quartiles, which are order statistics and therefore the only part
    that makes Polars sort; on a large frame that pass is sampled per group (see
    ``_sampled_quartiles``).

    The extremes and the count deliberately come from the *exact* pass even when
    the quartiles are sampled: a sampled minimum measured +4.25 against a true
    minimum of −0.074 on a 14 M-row group, i.e. sampling visibly shortens the
    whiskers, while the quartiles themselves stay within ~3 % of an IQR.

    Fences follow Tukey (1.5·IQR) clipped to the observed min/max, matching what
    px draws for ``boxpoints=False``. Outlier markers are deliberately not
    emitted — they are per-row data, and re-introducing them would re-introduce
    the payload this path exists to avoid. Load-All still shows the exact px box.
    """
    from depictio.api.v1.configs.config import settings

    # Deduplicated: `x` and `color` are routinely the same column ("one box per
    # variety, coloured by variety"), and passing it twice makes Polars reject
    # the group_by outright. That raised inside `build_aggregated_figure`, which
    # caught it and fell back to px — so the commonest box plot there is quietly
    # never took this path at all.
    keys = plan.group_keys
    y = plan.y
    assert y is not None  # guaranteed by plan_aggregation

    # Pass 1 — exact, no sort, and the cardinality gate.
    base_exprs = [
        pl.col(y).min().alias("_min"),
        pl.col(y).max().alias("_max"),
        pl.col(y).mean().alias("_mean"),
        pl.len().alias("_n"),
    ]
    base = (
        scan.group_by(keys, maintain_order=True).agg(base_exprs).collect()
        if keys
        else scan.select(base_exprs).collect()
    )
    if base.height == 0:
        return None
    if base.height > _MAX_GROUPS:
        logger.info(f"_build_box: {base.height} groups exceeds cap {_MAX_GROUPS} — falling back")
        return None

    # ``interpolation="linear"`` is required, not cosmetic: Polars defaults to
    # "nearest", which snaps each quartile to an actual data point and would put
    # the box edges in a slightly different place than px (and than the card
    # path's ``_agg_value``, which also asks for linear). Same figure, two
    # quartile conventions, is exactly the kind of drift this path must not add.
    quartile_exprs = [
        pl.col(y).quantile(0.25, interpolation="linear").alias("_q1"),
        pl.col(y).median().alias("_med"),
        pl.col(y).quantile(0.75, interpolation="linear").alias("_q3"),
    ]

    # Sample only where it pays. Grouped quantiles get *cheaper* as cardinality
    # rises — each group's sort is smaller — so past ~64 groups the per-group
    # sample costs more than the sort it replaces (measured: 500 groups, 310 ms
    # sampled against 179 ms exact). And a frame whose largest group already
    # fits the target has nothing to sample.
    per_group = int(settings.performance.box_sample_rows_per_group)
    max_groups = int(settings.performance.box_sample_max_groups)
    counts = [int(n) for n in base["_n"].to_list()]
    quartiles: pl.DataFrame | None = None
    sampled = False
    if keys and per_group > 0 and base.height <= max_groups and max(counts) > per_group:
        quartiles = _sampled_quartiles(scan, plan, keys, base, counts, per_group)
        sampled = quartiles is not None

    if quartiles is None:
        quartiles = (
            scan.group_by(keys, maintain_order=True).agg(quartile_exprs).collect()
            if keys
            else scan.select(quartile_exprs).collect()
        )

    stats = _attach_quartiles(base, quartiles, keys) if keys else base.hstack(quartiles)

    stats = stats.with_columns(
        (pl.col("_q3") - pl.col("_q1")).alias("_iqr"),
    ).with_columns(
        pl.max_horizontal(pl.col("_q1") - 1.5 * pl.col("_iqr"), pl.col("_min")).alias("_lf"),
        pl.min_horizontal(pl.col("_q3") + 1.5 * pl.col("_iqr"), pl.col("_max")).alias("_uf"),
    )
    if plan.x:
        stats = sort_by_axis(stats, plan.x)

    fig = go.Figure()
    # One trace per colour value so the legend and grouping match px.box.
    groups = (
        stats.partition_by(plan.color, as_dict=True, include_key=True)
        if plan.color
        else {(None,): stats}
    )
    names = [str(k[0]) if isinstance(k, tuple) else str(k) for k in groups]
    colors = _trace_colors(plan, names)
    for (key, part), color in zip(groups.items(), colors):
        name = str(key[0]) if isinstance(key, tuple) else str(key)
        fig.add_trace(
            go.Box(
                marker_color=color,
                x=part[plan.x].to_list() if plan.x else None,
                q1=part["_q1"].to_list(),
                median=part["_med"].to_list(),
                q3=part["_q3"].to_list(),
                lowerfence=part["_lf"].to_list(),
                upperfence=part["_uf"].to_list(),
                mean=part["_mean"].to_list(),
                name=name if plan.color else (plan.y or ""),
                boxpoints=False,
                customdata=part["_n"].to_list(),
                hovertemplate="n=%{customdata}<extra></extra>",
            )
        )
    if plan.color:
        fig.update_layout(boxmode=plan.style.get("boxmode", "group"), legend_title_text=plan.color)
    fig.update_layout(
        xaxis_title=plan.x or "",
        yaxis_title=plan.y or "",
    )
    if render_stats is not None:
        render_stats["rows_displayed"] = stats.height
        render_stats["sampled"] = sampled
        if sampled:
            render_stats["total_rows"] = int(stats["_n"].sum())
    return fig


def _build_histogram(
    scan: pl.LazyFrame, plan: AggPlan, render_stats: dict | None
) -> go.Figure | None:
    """Exact histogram: bin edges from a min/max pushdown, counts from a group-by.

    Emitted as ``go.Bar`` with zero gap rather than ``go.Histogram`` — the latter
    would want the raw values again, defeating the purpose.

    ``log_x`` bins the log of the value rather than the value. Plotly bins in the
    axis's own coordinates, so that is what px would have produced; equal-width
    linear bins under a log axis would instead pile the whole distribution into
    the first bar and stretch the rest into slivers, which is the shape a log
    axis is asked for to avoid. Values at or below zero have no log and drop out,
    as they do in px.
    """
    x = plan.x
    assert x is not None
    chosen = plan.style.get("nbins") or plan.style.get("nbinsx")
    nbins = max(1, min(int(chosen or _DEFAULT_NBINS), 1000))
    log_x = bool(plan.style.get("log_x"))

    if log_x:
        scan = scan.filter(pl.col(x) > 0)
    binned = pl.col(x).log10() if log_x else pl.col(x)

    bounds = scan.select(
        binned.min().alias("lo"), binned.max().alias("hi"), pl.len().alias("n")
    ).collect()
    lo, hi, total = bounds["lo"][0], bounds["hi"][0], bounds["n"][0]
    if lo is None or hi is None or total == 0:
        return None
    if not chosen:
        # Forty bins over fifteen values is a comb of one-count spikes with gaps
        # between them, not a distribution: a small table gets about sqrt(n)
        # bins, at least five, as Plotly's own automatic binning would give it.
        nbins = min(_DEFAULT_NBINS, max(_MIN_AUTO_NBINS, math.ceil(math.sqrt(total))))
    if hi == lo:
        # Degenerate: a single value. One bin, width 1, centred on it.
        lo, hi = lo - 0.5, hi + 0.5
    width = (hi - lo) / nbins

    keys = ["_bin"] + ([plan.color] if plan.color else [])
    counts = (
        scan.with_columns(
            ((binned - lo) / width).floor().cast(pl.Int64).clip(0, nbins - 1).alias("_bin")
        )
        .group_by(keys, maintain_order=True)
        .agg(pl.len().alias("_count"))
        .collect()
        .sort("_bin", maintain_order=True)
    )
    if counts.height == 0:
        return None

    fig = go.Figure()
    groups = (
        counts.partition_by(plan.color, as_dict=True, include_key=True)
        if plan.color
        else {(None,): counts}
    )
    # Bin centres for the *dense* 0..nbins-1 range. A group-by only returns bins
    # that got at least one row, so an empty bin would otherwise vanish and the
    # bars either side would sit adjacent — reading as a continuous distribution
    # where there is actually a gap. Reindex so every bin is present, count 0.
    centres = [lo + (b + 0.5) * width for b in range(nbins)]
    if log_x:
        # Trace data on a log axis is passed untransformed — Plotly takes the
        # log itself — so the bin centres go back to linear here.
        centres = [10**c for c in centres]
    names = [str(k[0]) if isinstance(k, tuple) else str(k) for k in groups]
    colors = _trace_colors(plan, names)
    # px puts `opacity` on the trace, which is the whole point of `barmode:
    # overlay` — without it the front series hides the ones behind it.
    opacity = plan.style.get("opacity")
    for (key, part), color in zip(groups.items(), colors):
        name = str(key[0]) if isinstance(key, tuple) else str(key)
        dense = [0] * nbins
        for b, c in zip(part["_bin"], part["_count"]):
            dense[b] = c
        fig.add_trace(
            go.Bar(
                x=centres,
                y=dense,
                name=name if plan.color else (x or ""),
                # Bar width is read in the axis's coordinates, so a constant
                # linear width is wrong on a log axis. The centres are evenly
                # spaced there, so with `bargap=0` Plotly's own autosizing
                # arrives at exactly the bin pitch.
                width=None if log_x else width,
                marker_color=color,
                opacity=opacity,
            )
        )
    fig.update_layout(
        bargap=0,
        barmode=plan.style.get("barmode", "stack" if plan.color else "relative"),
        xaxis_title=x,
        yaxis_title="count",
    )
    if plan.color:
        fig.update_layout(legend_title_text=plan.color)
    if render_stats is not None:
        render_stats["rows_displayed"] = counts.height
        render_stats["rows_scanned"] = int(total)
        render_stats["sampled"] = False
    return fig


def _build_density(
    scan: pl.LazyFrame, plan: AggPlan, render_stats: dict | None
) -> go.Figure | None:
    """2-D bin counts → heatmap / contour. Exact, and the payload is the grid."""
    x, y = plan.x, plan.y
    assert x is not None and y is not None
    nx = max(1, min(int(plan.style.get("nbinsx") or _DEFAULT_NBINS_2D), 500))
    ny = max(1, min(int(plan.style.get("nbinsy") or _DEFAULT_NBINS_2D), 500))

    bounds = scan.select(
        pl.col(x).min().alias("xlo"),
        pl.col(x).max().alias("xhi"),
        pl.col(y).min().alias("ylo"),
        pl.col(y).max().alias("yhi"),
    ).collect()
    xlo, xhi, ylo, yhi = (bounds[c][0] for c in ("xlo", "xhi", "ylo", "yhi"))
    if None in (xlo, xhi, ylo, yhi):
        return None
    if xhi == xlo:
        xlo, xhi = xlo - 0.5, xhi + 0.5
    if yhi == ylo:
        ylo, yhi = ylo - 0.5, yhi + 0.5
    wx, wy = (xhi - xlo) / nx, (yhi - ylo) / ny

    cells = (
        scan.with_columns(
            ((pl.col(x) - xlo) / wx).floor().cast(pl.Int64).clip(0, nx - 1).alias("_bx"),
            ((pl.col(y) - ylo) / wy).floor().cast(pl.Int64).clip(0, ny - 1).alias("_by"),
        )
        .group_by(["_bx", "_by"])
        .agg(pl.len().alias("_count"))
        .collect()
    )
    if cells.height == 0:
        return None

    # Dense z grid — absent cells are 0, which is what a density plot means.
    z = [[0 for _ in range(nx)] for _ in range(ny)]
    for bx, by, count in zip(cells["_bx"], cells["_by"], cells["_count"]):
        z[by][bx] = count

    x_centres = [xlo + (i + 0.5) * wx for i in range(nx)]
    y_centres = [ylo + (j + 0.5) * wy for j in range(ny)]
    trace_cls = go.Heatmap if plan.visu_type == "density_heatmap" else go.Contour
    kwargs: dict[str, Any] = {"z": z, "x": x_centres, "y": y_centres}
    if plan.style.get("color_continuous_scale"):
        kwargs["colorscale"] = plan.style["color_continuous_scale"]
    fig = go.Figure(trace_cls(**kwargs))
    fig.update_layout(xaxis_title=x, yaxis_title=y)
    if render_stats is not None:
        render_stats["rows_displayed"] = cells.height
        render_stats["sampled"] = False
    return fig


# --------------------------------------------------------------------------- #
# Exact group-by → px on the aggregated frame
# --------------------------------------------------------------------------- #


def _build_groupby(
    scan: pl.LazyFrame, plan: AggPlan, template: str, render_stats: dict | None
) -> go.Figure | None:
    """``bar``: sum y per group (or count rows when there's no y).

    px.bar does not aggregate — it stacks one segment per row — so a raw-row bar
    chart over millions of rows is both enormous and, once sampled, wrong. Doing
    the group-by here gives px exactly the frame a reader assumes it's seeing.
    """
    keys = plan.group_keys
    if not keys:
        return None
    if (plan.y and plan.y in keys) or set(plan.y_columns) & set(keys):
        # Bars coloured by their own value (``color=y``): there is no sum to take
        # over a key, so px draws the rows as they are.
        return None
    if plan.y_columns:
        # Wide form: each column summed per group, one series per column.
        agg: Any = [pl.col(c).sum().alias(c) for c in plan.y_columns]
    elif plan.y:
        agg = pl.col(plan.y).sum().alias(plan.y)
    else:
        agg = pl.len().alias("count")
    # In first-seen order, as px orders the raw rows: a hash group-by hands the
    # groups back in a different order on every run, and with them the traces.
    frame = scan.group_by(keys, maintain_order=True).agg(agg).collect()
    if frame.height == 0:
        return None
    if frame.height > _MAX_GROUPS:
        logger.info(
            f"_build_groupby: {frame.height} groups exceeds cap {_MAX_GROUPS} — falling back"
        )
        return None
    if plan.x:
        frame = sort_by_axis(frame, plan.x)

    from depictio.api.v1.services.figure.figure_builder import (
        add_secondary_axis,
        label_wide_series,
        style_series_figure,
    )

    kwargs = _px_kwargs(plan, template)
    kwargs["y"] = list(plan.y_columns) or plan.y or "count"
    fig = getattr(px, plan.visu_type)(frame, **kwargs)
    label_wide_series(fig, kwargs)
    if plan.secondary:
        secondary = _secondary_frame(scan, plan)
        if secondary is None:
            return None
        add_secondary_axis(fig, secondary, plan.visu_type, kwargs, plan.secondary, reduced=True)
    # The px path's default look of several series (`style_series_figure`):
    # same colours, legend, axes and tooltip whichever path drew the bars.
    style_series_figure(
        fig,
        plan.visu_type,
        kwargs,
        theme=plan.theme,
        secondary=any(t.yaxis not in (None, "y") for t in fig.data),
    )
    if render_stats is not None:
        render_stats["rows_displayed"] = frame.height
        render_stats["sampled"] = False
    return fig


def _secondary_frame(scan: pl.LazyFrame, plan: AggPlan) -> pl.DataFrame | None:
    """The secondary series' (x, value) rows, reduced on the scan when it reduces.

    The same reduction ``figure_builder`` applies to the frame it plots
    (``secondary_axis_reduction``), so the fast path and the px path draw the
    same series. A raw-row series (a line of every row) is collected only up
    to ``_MAX_GROUPS`` rows; above that the figure goes back to the px path.
    """
    from depictio.api.v1.services.figure.figure_builder import (
        _secondary_axis_frame,
        secondary_axis_reduction,
        secondary_axis_refusal,
    )

    assert plan.secondary is not None and plan.x  # guaranteed by plan_aggregation
    column = plan.secondary["column"]
    reduction = secondary_axis_reduction(plan.secondary)
    refusal = secondary_axis_refusal(scan.collect_schema()[column], reduction)
    if column == plan.x or refusal:
        # Nothing to reduce: add_secondary_axis reads why from the empty frame
        # (the same column twice, or a text column to sum) and leaves the bars.
        return scan.select(list(dict.fromkeys([plan.x, column]))).head(0).collect()
    projected = scan.select([plan.x, column])
    if reduction is None:
        if int(projected.select(pl.len()).collect().item()) > _MAX_GROUPS:
            logger.info("_secondary_frame: raw secondary series too long — falling back")
            return None
        return projected.collect()
    frame = _secondary_axis_frame(projected, plan.x, column, reduction)
    return frame if frame.height <= _MAX_GROUPS else None


# --------------------------------------------------------------------------- #
# Approximate: scan-level subsample → px
# --------------------------------------------------------------------------- #


def _build_subsample(
    scan: pl.LazyFrame, plan: AggPlan, template: str, render_stats: dict | None
) -> go.Figure | None:
    """``violin`` / ``ecdf``: shapes of a distribution, which need the values.

    There is no small exact summary for a KDE or an ECDF, so these get a uniform
    scan-level subsample instead of an aggregate — approximate, and flagged as
    sampled so the viewer's reduction badge tells the reader. The sample is drawn
    with a hash filter rather than by collecting and sampling, so the full frame
    is still never materialised.
    """
    from depictio.api.v1.configs.config import settings

    cap = int(settings.performance.figure_max_points)
    total = int(scan.select(pl.len()).collect().item())
    if total == 0:
        return None

    sampled = False
    frame_scan = scan
    if cap > 0 and total > cap:
        # Hash a struct of the projected columns so the keep/drop decision is
        # per-row rather than per-value: hashing a single column would keep or
        # drop *every* row sharing a value, which for a grouped violin would
        # take whole categories in or out.
        stride = -(-total // cap)  # ceil
        frame_scan = scan.filter(pl.struct(plan.needed_columns).hash(seed=0) % stride == 0)
        sampled = True

    frame = frame_scan.collect()
    if frame.height == 0:
        return None

    fig = getattr(px, plan.visu_type)(frame, **_px_kwargs(plan, template))
    if render_stats is not None:
        render_stats["rows_displayed"] = frame.height
        render_stats["rows_scanned"] = total
        render_stats["sampled"] = sampled
        render_stats["total_rows"] = total
    return fig


# --------------------------------------------------------------------------
# Content demand
# --------------------------------------------------------------------------

# Grid geometry, mirrored from packages/depictio-react-core/src/components/
# autofit.ts: a span of n rows offers 112n - 12 px.
_GRID_ROW_PX = 100
_GRID_ROW_GAP_PX = 12
# What a categorical figure spends before its first category: title, axis
# labels, tick labels, margins.
_DEMAND_CHROME_PX = 110
# Room one category is worth. A bar thinner than this reads as a rule rather
# than a bar; much thicker and two categories fill a screen.
_DEMAND_PER_CATEGORY_PX = 44
# Facet strip title, once per row of panels beyond the first.
_DEMAND_FACET_TITLE_PX = 24
# A vertical legend's entry, and its title. Four groups split by eleven phyla
# are four bars beside an eleven-line legend: the legend sets the height.
_DEMAND_PER_LEGEND_ENTRY_PX = 20
_DEMAND_LEGEND_TITLE_PX = 24
# Counting stops here: past it the answer is "taller than any tile", which the
# clamp settles anyway, and the loop is walking raw trace values.
_DEMAND_MAX_CATEGORIES = 64
# The visu types whose category count is a statement about height. A scatter or
# a line says nothing: ten thousand points want the same box as ten.
_DEMAND_VISU_TYPES = frozenset({"bar", "box", "violin"})


def _categorical_values(fig_dict: dict[str, Any]) -> int:
    """How many distinct categories the figure plots, across every trace."""
    seen: set[str] = set()
    for trace in fig_dict.get("data") or []:
        if not isinstance(trace, dict):
            continue
        # A horizontal bar/box puts its categories on y; everything else on x.
        values = trace.get("y" if trace.get("orientation") == "h" else "x")
        if not isinstance(values, (list, tuple)):
            continue
        for value in values:
            if value is None:
                continue
            seen.add(str(value))
            if len(seen) >= _DEMAND_MAX_CATEGORIES:
                return len(seen)
    return len(seen)


def _vertical_legend_entries(fig_dict: dict[str, Any]) -> int:
    """How many lines the figure's legend takes, when it is a column.

    Zero for a hidden or horizontal legend: a horizontal one wraps across the
    width and says little about the height. Entries are counted as Plotly
    draws them, one per named trace shown in the legend.
    """
    layout = fig_dict.get("layout")
    layout = layout if isinstance(layout, dict) else {}
    legend = layout.get("legend")
    hidden = layout.get("showlegend") is False
    horizontal = isinstance(legend, dict) and legend.get("orientation") == "h"
    if hidden or horizontal:
        return 0
    names = {
        str(trace["name"])
        for trace in fig_dict.get("data") or []
        if isinstance(trace, dict) and trace.get("showlegend") is not False and trace.get("name")
    }
    # Plotly hides the legend of a single trace unless asked to show it.
    return len(names) if len(names) > 1 else 0


def _facet_rows(fig_dict: dict[str, Any]) -> int:
    """How many rows of panels the figure lays out.

    Read off the y axes' domains rather than the plan: px stacks `facet_row`
    panels vertically and puts `facet_col` panels side by side, so the number
    of distinct vertical bands is exactly the number of heights to add up.
    """
    bands: set[tuple[float, float]] = set()
    layout = fig_dict.get("layout")
    if not isinstance(layout, dict):
        return 1
    for key, axis in layout.items():
        if not key.startswith("yaxis") or not isinstance(axis, dict):
            continue
        domain = axis.get("domain")
        if isinstance(domain, (list, tuple)) and len(domain) == 2:
            try:
                bands.add((round(float(domain[0]), 3), round(float(domain[1]), 3)))
            except (TypeError, ValueError):
                continue
    return max(1, len(bands))


def figure_content_demand(visu_type: str, fig_dict: Any) -> dict[str, int] | None:
    """The grid rows this figure's content needs, or None if it has no opinion.

    A categorical figure's height is its category count: two bars want two
    rows, not the five the author guessed when the data had twenty. Computed
    here because only the builder knows the count, a Plotly figure fills
    whatever box the client gives it, so the client can only measure the box
    back.

    Returns None for every other visu type, and for a figure that turned out
    to have no categorical axis at all (a code-mode figure declaring
    ``bar``, a bar of one aggregate). The client treats None as "no demand"
    and leaves the tile at its stored height.
    """
    if visu_type not in _DEMAND_VISU_TYPES or not isinstance(fig_dict, dict):
        return None
    categories = _categorical_values(fig_dict)
    if categories <= 0:
        return None
    facets = _facet_rows(fig_dict)
    per_facet = categories * _DEMAND_PER_CATEGORY_PX
    height = _DEMAND_CHROME_PX + facets * per_facet
    if facets > 1:
        height += facets * _DEMAND_FACET_TITLE_PX
    entries = _vertical_legend_entries(fig_dict)
    if entries:
        legend = _DEMAND_LEGEND_TITLE_PX + entries * _DEMAND_PER_LEGEND_ENTRY_PX
        height = max(height, _DEMAND_CHROME_PX + legend)
    rows = math.ceil((height + _GRID_ROW_GAP_PX) / (_GRID_ROW_PX + _GRID_ROW_GAP_PX))
    return {"rows": max(1, rows)}


def _px_kwargs(plan: AggPlan, template: str) -> dict[str, Any]:
    """Rebuild the px call from the plan's roles + the passthrough styling."""
    kwargs: dict[str, Any] = {
        k: v for k, v in plan.style.items() if k not in ("nbins", "nbinsx", "nbinsy")
    }
    kwargs["template"] = template
    for role in ("x", "y", "color", "facet_row", "facet_col"):
        value = getattr(plan, role)
        if value:
            kwargs[role] = value
    return kwargs
