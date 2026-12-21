"""
Lite Component Models.

Minimal component models for user-defined dashboards (YAML/Python).
Full component models inherit from these and add runtime fields.

Architecture:
    FigureLiteComponent (user-definable, YAML-friendly)
        ↓ inherits
    FigureComponent (adds runtime/rendering fields)

Index vs Tag:
    - `tag`: User-friendly identifier written in YAML (e.g., 'scatter-1', 'my-chart')
    - `index`: Internal UUID, auto-generated if not provided

    Users write `tag` in YAML, system manages `index` as UUID internally.
"""

import math
import re
import uuid
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
)

from depictio.models.components.color_scale import ColorScale
from depictio.models.components.constants import (
    AGGREGATION_COMPATIBILITY,
    COLUMN_TYPES,
    FLOATING_PANEL_STATES,
    INTERACTIVE_COMPATIBILITY,
    INTERACTIVE_PLACEMENTS,
    MAP_AGGREGATIONS,
    MAP_GEO_PROJECTIONS,
    MAP_GEO_SCOPES,
    MAP_LOCATION_MODES,
    MAP_PLACEMENTS,
    MAP_STYLES,
    MAP_TYPES,
    MAX_INTERACTIVE_GROUP_SIZE,
    TIMELINE_TIMESCALES,
    TOP_PANEL_INTERACTIVE_TYPES,
    VISU_TYPES,
)
from depictio.models.components.types import CardVariant, FigureStyle, ReferenceStat

#: Namespace for deriving a component's `index` from its YAML `tag`.
#: Fixed forever: changing it silently renames every tagged component, which
#: severs each one from its own version history.
_COMPONENT_TAG_NAMESPACE = uuid.UUID("b3f1a7c4-6d2e-4f88-9a05-1c7e2b9d4e60")


def index_from_tag(tag: str | None, scope: str | None = None) -> str:
    """Stable component id for a tag, or a fresh random one when untagged.

    ``scope`` namespaces the id within a tab family: a main tab passes none, so
    its ids are its tags' alone, and a child tab passes its title (see
    ``DashboardDataLite.tag_scope``). Without it, a tag reused on two tabs of one
    family (iris's overview and petal tabs share eight) named one component
    twice, and restoring one of them from history overwrote the other.
    """
    tag = (tag or "").strip()
    if not tag:
        return str(uuid.uuid4())
    scope = (scope or "").strip()
    name = f"{scope}\n{tag}" if scope else tag
    return str(uuid.uuid5(_COMPONENT_TAG_NAMESPACE, name))


class BaseLiteComponent(BaseModel):
    """Base class for lite dashboard components.

    Contains only the fields users need to define a component.
    Runtime fields (wf_id, dc_id, dc_config, etc.) are added by full components.

    Users should provide `tag` for identification. The `index` (UUID) is
    auto-generated if not provided.
    """

    model_config = ConfigDict(extra="allow")

    # Component identification
    tag: str | None = Field(
        default=None, description="User-friendly identifier (e.g., 'scatter-1')"
    )
    index: str | None = Field(
        default=None, description="Internal UUID (auto-generated if not provided)"
    )
    component_type: str = Field(..., description="Component type")

    # Display
    title: str = Field(default="", description="Component title")
    description: str = Field(default="", description="Component description/subtitle")
    title_size: str = Field(
        default="sm",
        description="Title size: 'h1', 'h2', 'h3', or 'sm' (default)",
    )
    title_align: str = Field(
        default="left",
        description="Title alignment: 'left' (default), 'center', or 'right'",
    )

    # Layout
    section: str | None = Field(
        default=None,
        description="Optional section name. Components sharing a section render "
        "together under one collapsible accordion header — in the left filter panel "
        "for interactive components, in the main grid for every other type. "
        "Components with no section render above the first section. Declare a "
        "section's icon and default collapse state via the dashboard-level "
        "`filter_sections` (left panel) or `grid_sections` (main grid) list.",
    )
    fit: Literal["auto", "fixed"] | None = Field(
        default=None,
        description="Whether the tile's height follows its content ('auto') or stays at the "
        "height the layout gives it ('fixed'). Written in YAML inside the layout block, as "
        "`layout: {x, y, w, h, fit: fixed}`. Unset means the per-type default: content-fitted "
        "for text, card, table and advanced_viz, fixed for figure and multiqc, whose aspect "
        "ratio is an authoring decision. The editor writes 'fixed' when a reader resizes a "
        "tile by hand, so a height set on purpose is never argued with.",
    )

    # Data source references (human-readable tags)
    workflow_tag: str = Field(default="", description="Workflow tag (e.g., 'python/iris_workflow')")
    data_collection_tag: str = Field(
        default="", description="Data collection tag (e.g., 'iris_table')"
    )

    @model_validator(mode="after")
    def ensure_index(self) -> "BaseLiteComponent":
        """Give the component an id, derived from its tag when it has one.

        A random id per parse means the *same* component, imported twice, is
        two unrelated components. Nothing looks wrong at first — the dashboard
        renders fine — but every feature that follows a component through time
        matches on `index` across snapshots: version history, "restore just
        this one", comparing a chart against its former self. With fresh ids
        none of them can match, and the component-history modal reports "this
        component did not exist in that version" for a component that plainly
        did.

        UUID5 puts that identity in the one place the author already controls.
        The tag is the name they gave it, so two YAMLs describing the same
        dashboard now agree on ids as well as on names.

        Untagged components stay random: with nothing stable to derive from, a
        shared constant would be worse than uniqueness, since every untagged
        component would then collide with every other.
        """
        if not self.index:
            self.index = index_from_tag(self.tag)
        return self


class ReferenceLine(BaseModel):
    """A guide line on a UI figure: a fixed value, or a statistic of the data on show.

    ``value`` draws the line where the author says; ``stat`` draws it at the
    median (mean, p75..p99) of ``column`` over the filtered rows, computed by
    the server figure builder and labelled as such ("median of this table"),
    which is how RULES.md §17 lets a data-defined reference onto a plot.
    Exactly one of the two.
    """

    model_config = ConfigDict(extra="forbid")

    axis: Literal["x", "y"] = Field(
        description="`y` draws a horizontal line at a y value, `x` a vertical one at an x value"
    )
    value: float | None = Field(default=None, description="Where the line sits")
    stat: ReferenceStat | None = Field(
        default=None,
        description="Place the line at this statistic of `column` over the rows on show",
    )
    column: str | None = Field(
        default=None, description="The numeric column `stat` is computed over"
    )
    label: str | None = Field(
        default=None,
        description="Text naming the line on the plot. Unset names the statistic "
        "(`median of this table`) or writes `y = value`",
    )
    source: str | None = Field(
        default=None,
        description="Where the line's value comes from: a tool's default, a paper, "
        "the data on show. Shown in the line's label and hover, so a reader can "
        "tell an authored threshold from a data-defined one.",
    )

    @model_validator(mode="after")
    def _value_or_stat(self) -> "ReferenceLine":
        if (self.value is None) == (self.stat is None):
            raise ValueError("a reference line takes exactly one of `value` or `stat`")
        if self.stat is not None and not self.column:
            raise ValueError("a reference line with `stat` needs the `column` it is computed over")
        return self


class FigureAnnotations(BaseModel):
    """The automatic marks a figure draws on itself, declared rather than drawn.

    With no block at all, each mark is automatic by figure type (bar labels on
    up to 12 unstacked bars, n under box and violin plots, cell values up to 400
    cells, a note when categories are folded). Once a block is given, it lists
    the marks to draw: a field left out is off, so `annotations: {}` draws none.
    """

    model_config = ConfigDict(extra="forbid")

    bar_labels: Literal["value", "percent"] | None = Field(
        default=None,
        description="Label every bar with its value, or its share of the total (`percent`).",
    )
    group_n: bool | None = Field(
        default=None,
        description="Write the number of rows behind each group (its `n`), beside "
        "the group's name or in its legend entry.",
    )
    cell_values: bool | None = Field(
        default=None,
        description="Print each cell's value inside it (a heatmap's or matrix's cells).",
    )
    hidden_note: bool | None = Field(
        default=None,
        description="A note saying what the figure does not show (folded categories, "
        "sampled points).",
    )


class FigureLiteComponent(BaseLiteComponent):
    """Lite figure component for user definition.

    Example YAML:
        - tag: scatter-1
          component_type: figure
          workflow_tag: python/iris_workflow
          data_collection_tag: iris_table
          visu_type: scatter
          dict_kwargs:
            x: sepal.length
            y: sepal.width
            color: variety
          selection_enabled: true
          selection_column: sample_id
    """

    component_type: Literal["figure"] = "figure"

    # Visualization type
    visu_type: str = Field(
        default="scatter", description="Chart type (scatter, box, histogram, etc.)"
    )

    # Plotly Express parameters
    dict_kwargs: dict[str, Any] = Field(
        default_factory=dict,
        description="Parameters passed to Plotly Express (x, y, color, etc.)",
    )

    # Code mode (alternative to dict_kwargs for custom transformations)
    mode: str = Field(default="ui", description="Rendering mode: 'ui' or 'code'")
    code_content: str | None = Field(default=None, description="Python code for code mode figures")

    # Selection filtering (enables scatter selection to filter other components)
    selection_enabled: bool = Field(default=False, description="Enable scatter selection filtering")
    selection_column: str | None = Field(
        default=None, description="Column to extract from selected points"
    )

    # Per-figure font emphasis (rendered client-side by FigureRenderer)
    font_scale: float | None = Field(
        default=None,
        gt=0,
        description="Font-size multiplier applied to the whole figure layout font "
        "(axis labels, ticks, legend). Unset/1 = default size.",
    )

    # Showcase look (see FigureStyle) and the card header that goes with it.
    figure_style: FigureStyle | None = Field(
        default=None,
        description="How the figure is drawn. Unset takes the style of the grid section "
        "the figure sits in (`figure_style`), else `default`. `default`: the overview look "
        "-- one hue where colour only repeats the axis, bars sorted biggest first, "
        "Other/Unclassified/NA last and in grey, more than 8 colours folded into a grey "
        "Other (colour only, no data dropped), light grid, markers sized by point count. "
        "`classic`: the drawing exactly as the figure builds it. `minimal`: the landing-page "
        "look (on top of the overview look) -- the title in the card header beside an icon badge with the subtitle "
        "inline, a transparent plot with faint dashed grid lines and no axis lines, small "
        "grey ticks, the legend in one line under the plot, large markers without "
        "outlines, tight margins, and the toolbar only on hover. Grouped bars get a "
        "coloured underline per group.",
    )
    subtitle: str | None = Field(
        default=None,
        description="A few words after the title in the card header, dimmed "
        '("relative abundance per sample", "Bray-Curtis"). Drawn by the `minimal` style.',
    )
    icon_name: str | None = Field(
        default=None,
        description="Iconify id of the badge before the title in the card header "
        "(`minimal` style), e.g. `mdi:chart-scatter-plot`.",
    )
    icon_color: str | None = Field(
        default=None,
        description="Colour of the header badge: a Mantine palette name, optionally with a "
        "shade 0-9 (`orange`, `orange.4`), or a CSS colour. Unset uses the brand's primary colour.",
    )
    hide_legend: bool | None = Field(
        default=None,
        description="Draw the figure without its legend, for a tile too small for one. "
        "Unset keeps the legend the figure has.",
    )
    caption: str | None = Field(
        default=None,
        description="A line or two under the plot saying how to read it (what a mark is, "
        "what a filter does to it), in any style.",
    )
    link: str | None = Field(
        default=None,
        description="The tab this figure summarises, as `tab:<name>`: a landing page's "
        "figure drawn from an analysis tab's data links back to it, as an icon at the end "
        "of the card header (`minimal` style) or in the tile's actions.",
    )
    click_opens_browser: bool | None = Field(
        default=None,
        description="A click on a bar or point opens the family's genome browser on the "
        "contig the mark's category axis names (`x`, or `y` on a horizontal bar). For a "
        "chart of one bar per contig; a `total` bar opens nothing. Needs a genome browser "
        "in the tab family, else the click does nothing. Independent of the figure's own "
        "selection.",
    )

    reference_lines: list[ReferenceLine] = Field(
        default_factory=list,
        description="Guide lines drawn over a UI-mode figure: `{axis: x|y, value}` at a "
        "fixed place, or `{axis, stat: median|mean|p75|p90|p95|p99, column}` at a "
        "statistic of the rows on show, computed server-side after the filters and named "
        "as such on the plot (`median of this table`).",
    )
    annotations: FigureAnnotations | None = Field(
        default=None,
        description="The automatic marks the figure draws on itself, declared rather "
        "than drawn: `{bar_labels: value|percent, group_n: true, cell_values: false, "
        "hidden_note: true}`. Unset means each mark is automatic by figure type; a "
        "given block draws only the marks it turns on (`{}` draws none).",
    )

    @model_validator(mode="after")
    def validate_figure_constraints(self) -> "FigureLiteComponent":
        """Validate figure-specific cross-field constraints."""
        if self.mode == "ui":
            if self.visu_type not in VISU_TYPES:
                valid = ", ".join(VISU_TYPES)
                raise ValueError(
                    f"Invalid visu_type '{self.visu_type}' for mode='ui'. Valid values: {valid}"
                )
        elif self.mode == "code":
            if not self.code_content or not self.code_content.strip():
                raise ValueError("code_content is required and must be non-empty when mode='code'")
        else:
            raise ValueError(f"Invalid mode '{self.mode}'. Valid values: 'ui', 'code'")

        if self.selection_enabled and not self.selection_column:
            raise ValueError("selection_column is required when selection_enabled=True")

        if self.reference_lines and self.mode != "ui":
            raise ValueError("reference_lines are drawn on UI-mode figures only")

        if self.annotations is not None and self.mode != "ui":
            raise ValueError("annotations are drawn on UI-mode figures only")

        return self


# The number formats a card's `format` and a text tile's live value share. The
# viewer prints both with one function (`formatNumber`, card/metrics/format.ts).
VALUE_FORMAT = re.compile(r"^(percent|integer|si|decimals:[0-6])$")


def validate_value_format(value: object) -> None:
    """Refuse a `format` outside the shared vocabulary (unset passes)."""
    if value is not None and not (isinstance(value, str) and VALUE_FORMAT.match(value)):
        raise ValueError(f"format '{value}' is not one of: percent, integer, si, decimals:N (0-6)")


class CardLiteComponent(BaseLiteComponent):
    """Lite card component for user definition.

    Supports single-metric cards (backwards-compatible) and multi-metric summary cards.
    Optional ``filter_expr`` pre-filters data before aggregation using Polars expressions.

    Example YAML (single metric):
        - tag: card-1
          component_type: card
          workflow_tag: python/iris_workflow
          data_collection_tag: iris_table
          aggregation: average
          column_name: sepal.length
          column_type: float64

    Example YAML (multi-metric summary):
        - tag: summary-card
          component_type: card
          workflow_tag: python/iris_workflow
          data_collection_tag: iris_table
          aggregation: average
          aggregations: [median, std_dev, min, max]
          column_name: sepal.length
          column_type: float64

    Example YAML (conditional aggregation):
        - tag: filtered-card
          component_type: card
          workflow_tag: python/my_workflow
          data_collection_tag: samples
          aggregation: count
          column_name: cell_count
          column_type: float64
          filter_expr: "(col('cell_count') >= 5) & (col('pop') == 'AMR')"
    """

    component_type: Literal["card"] = "card"

    # Aggregation configuration
    aggregation: str = Field(..., description="Primary (hero) aggregation function")
    column_name: str = Field(..., description="Column to aggregate")
    column_type: str | None = Field(
        default=None,
        description="Data type of column (int64, float64, bool, datetime, timedelta, "
        "category, object). When provided, aggregation compatibility is validated.",
    )

    # Multi-metric support
    aggregations: list[str] | None = Field(
        default=None,
        description="Secondary aggregation functions displayed below the hero metric",
    )

    # Conditional aggregation
    filter_expr: str | None = Field(
        default=None,
        description="Polars filter expression applied before aggregation "
        "(e.g. \"col('cell_count') >= 5\")",
    )

    # Styling (optional)
    icon_name: str | None = Field(default=None, description="Iconify icon name")
    icon_color: str | None = Field(default=None, description="Icon color")
    title_color: str | None = Field(default=None, description="Title text color")
    title_font_size: str | None = Field(default=None, description="Title font size")
    value_font_size: str | None = Field(default=None, description="Value font size")
    caption: str | None = Field(
        default=None,
        description="One line under the value, in place of the aggregation label "
        '("(Nunique) · Top 3 = 100%"), which moves to a tooltip on the header. For a '
        "headline number whose method a reader does not need at first glance.",
    )
    icon_style: Literal["watermark", "badge"] | None = Field(
        default=None,
        description="`watermark` (default): large faint icon revealed on hover. `badge`: "
        "small icon on a tint of `icon_color`, always shown beside the title — for a "
        "row of headline numbers whose icons tie each card to a tab.",
    )
    variant: CardVariant | None = Field(
        default=None,
        description="How the card is drawn. Unset takes the style of the grid section "
        "the card sits in (`card_variant`), else `default`: coloured title and value "
        "over the aggregation label. `headline`: a key-figure card for a landing page. "
        "The value is drawn large, the icon sits faint on the right at all times, a "
        "coverage strip shrinks to its bar and a composition strip to its bar and "
        "legend line (the rest stays in the tooltip). `compact`: a low card, title and "
        "value on one line when the card is wide enough, no strip beyond a slim bar -- "
        "for a strip of many small numbers. `minimal`: headline type with no frame, "
        "shadow or background -- for figures sitting on a tinted section or in prose. "
        "`accent`: headline type with a rail of the card's colour down its left edge and "
        "the full strip kept -- to single out a few cards on an analysis tab. `split`: a "
        "stat tile, the icon in a tinted block on the left and the figure beside it.",
    )
    decimals: int | None = Field(
        default=None,
        ge=0,
        le=6,
        description="Decimal places for a fractional value (default: up to 4, trailing "
        "zeros dropped). `2` shows a median Shannon of 7.0831 as 7.08. For a percentage "
        "or an SI suffix, use `format` instead.",
    )
    format: str | None = Field(
        default=None,
        description="How the value prints. `percent` for a 0-1 fraction (0.41 shows as "
        "41%, 0.047 as 4.7%), `integer` (12,346), `si` (214k, 3.7M) or `decimals:N` "
        "(N from 0 to 6). The strip below follows it for numbers of the same column: box "
        "plot labels, threshold cut-off, histogram axis, trend buckets, a median or max in "
        "a stat list. Counts (rows passing, `count`, `nunique`) stay whole numbers, with an "
        "SI suffix under `si`. Set either `format` or `decimals`, not both. Unset: as "
        "`decimals` says, else magnitude-aware rounding.",
    )
    link: str | None = Field(
        default=None,
        description="Where clicking the card goes: `tab:<name>` for a sibling tab (by its "
        "displayed name, resolved per instance like a text tile's tab links), or a URL. "
        "A key figure on a landing page opens the tab that explains it.",
    )

    # Multi-metric layout style.
    #   - ``vertical`` (default): stacked secondary aggregations under the hero
    #   - ``compact``: horizontal strip of secondary aggregations
    #   - ``grid``: two columns of secondary aggregations. The readable option
    #     between four and six, where ``compact`` squeezes each column below a
    #     legible width and ``vertical`` grows taller than the card.
    #   - ``box_plot``: Tukey box-and-whisker from min/q1/median/q3/max
    #   - ``top_n``: mini horizontal bar chart of the top-N values of
    #     ``breakdown_col`` (cardinality view for ``count`` / ``nunique``
    #     cards). Server groups by ``breakdown_col`` + counts + sorts.
    #   - ``coverage``: horizontal fill bar of ``value / coverage_max`` (e.g.
    #     "44 of 44 samples"). No extra server compute — the renderer reads
    #     the card's hero value as the numerator.
    #   - ``gauge``: the same ``value / coverage_max``, drawn as a dial. Reads
    #     faster when the number is a *level* rather than a quantity; same
    #     relationship to ``coverage`` as ``donut`` has to ``composition``.
    #   - ``concentration``: same backend as ``top_n`` (groups by
    #     ``breakdown_col``) but the renderer surfaces only the top-N share
    #     (e.g. "Top 3 cover 18%").
    #   - ``composition``: same backend as ``top_n``, drawn as a single 100%-wide
    #     stacked bar (top-N segments + an "Other" remainder) with an evenness
    #     caption. Where ``top_n`` ranks and ``concentration`` quantifies
    #     dominance, this one shows what the column is *made of*, and whether it
    #     is balanced.
    #   - ``donut``: same backend again, drawn as a ring with the distinct-value
    #     count in the hole and a legend beside it. Part-of-a-whole reads faster
    #     on a ring than on a bar — one dominant category is a visibly
    #     three-quarter-full circle.
    #   - ``histogram``: binned sparkline of the column. The one view ``box_plot``
    #     structurally cannot give: a five-number summary is blind to modality,
    #     so a bimodal column and a flat one draw the same box.
    #   - ``threshold``: pass / warn / fail counts against ``threshold_value``.
    #     The QC question every sequencing pipeline asks and no other layout
    #     answers — a box-plot shows the spread but never says whether three
    #     samples are unusable.
    #   - ``completeness``: filled vs missing (null) values. A hero ``count``
    #     already skips nulls, so a card can look complete while the column is
    #     half empty.
    #   - ``uniqueness``: distinct vs repeated values. The other half of the
    #     data-quality pair — ``completeness`` counts what is absent, this
    #     counts what is duplicated, which nothing else surfaces because
    #     nothing is missing.
    #   - ``attrition``: retention across ``attrition_cols`` in pipeline order
    #     (reads in → trimmed → mapped → deduplicated).
    #   - ``trend``: the hero aggregation per bucket of ``trend_col``. Where
    #     ``attrition`` walks a sequence of columns, this walks the values of
    #     one — the only layout that answers "is this number moving".
    secondary_layout: Literal[
        "vertical",
        "compact",
        "grid",
        "box_plot",
        "top_n",
        "coverage",
        "gauge",
        "concentration",
        "composition",
        "donut",
        "histogram",
        "threshold",
        "completeness",
        "uniqueness",
        "attrition",
        "trend",
    ] = Field(
        default="vertical",
        description=(
            "Layout of the secondary strip. ``vertical`` / ``compact`` / ``grid`` use "
            "the ``aggregations`` list; ``box_plot`` uses ``box_plot_stats``; ``top_n``, "
            "``concentration``, ``composition`` and ``donut`` use ``breakdown_col``; "
            "``coverage`` and ``gauge`` use ``coverage_max``; ``trend`` uses "
            "``trend_col``; ``histogram``, ``completeness`` and ``uniqueness`` need no "
            "extra config. Under every other layout, the scalar ``aggregations`` are "
            "listed in a compact line below the strip (not on a headline card)."
        ),
    )
    breakdown_col: str | None = Field(
        default=None,
        description=(
            "Column to group by when ``secondary_layout`` is ``top_n``, "
            "``concentration``, ``composition`` or ``donut``. The renderer shows "
            "the top-N most-frequent values of this column (and their share of "
            "the total). Ignored otherwise."
        ),
    )
    top_n_count: int = Field(
        default=3,
        ge=1,
        le=5,
        description=(
            "Number of values to surface in the secondary strip when "
            "``secondary_layout`` is ``top_n``, ``concentration``, "
            "``composition`` or ``donut``. Capped at 5 — past that the strip "
            "becomes illegibly cramped at typical card sizes "
            "(w=2, h=2 ≈ 280×120 px)."
        ),
    )
    coverage_max: float | None = Field(
        default=None,
        description=(
            "Denominator for ``secondary_layout: coverage`` and ``gauge`` — the "
            "theoretical maximum the hero value can reach (e.g. 44 samples in the "
            "cohort, 11 SARS-CoV-2 ORFs). When null the renderer falls back to plain "
            "vertical layout."
        ),
    )
    trend_col: str | None = Field(
        default=None,
        description=(
            "Ordered column the ``secondary_layout: trend`` sparkline is bucketed "
            "along — a date, a timestamp, or any sortable number (a run index, a "
            "year). The card's own column is what gets aggregated inside each "
            "bucket; without this the strip is not rendered."
        ),
    )
    threshold_value: float | None = Field(
        default=None,
        description=(
            "QC cut-off for ``secondary_layout: threshold``. Rows are counted as "
            "passing or failing against it; without a value the strip is not "
            "rendered."
        ),
    )
    threshold_direction: Literal["min", "max"] = Field(
        default="min",
        description=(
            "Which side of ``threshold_value`` passes. ``min`` means at-least "
            "(coverage, %Q30 — higher is better), ``max`` means at-most "
            "(duplication, contamination — lower is better). Explicit because "
            "inferring it would silently invert a QC verdict."
        ),
    )
    threshold_warn: float | None = Field(
        default=None,
        description=(
            "Optional softer cut-off between pass and fail. Must lie on the "
            "failing side of ``threshold_value`` (below it for ``min``, above it "
            "for ``max``), the only place a warn band is meaningful; anything "
            "else is rejected at validation."
        ),
    )
    attrition_cols: list[str] = Field(
        default_factory=list,
        description=(
            "Ordered stage columns for ``secondary_layout: attrition``, after "
            "the card's own column (which is the first stage). The order is the "
            "pipeline's order and is the content of the chart — the stages are "
            "never sorted by value."
        ),
    )
    follow_region_filter: bool = Field(
        default=False,
        description=(
            "Let a locus navigator's genome region (its brush or ``default_region``) "
            "narrow this card. Off by default: a region is a place to look, so a "
            "card keeps summarising the whole collection while the tracks follow "
            "the locus."
        ),
    )

    @field_validator("column_type")
    @classmethod
    def validate_column_type(cls, v: str | None) -> str | None:
        if v is not None and v not in COLUMN_TYPES:
            valid = ", ".join(COLUMN_TYPES)
            raise ValueError(f"Invalid column_type '{v}'. Valid values: {valid}")
        return v

    @model_validator(mode="after")
    def validate_aggregation_for_column_type(self) -> "CardLiteComponent":
        """Validate aggregation × column_type compatibility when column_type is provided."""
        if self.column_type is None:
            return self
        valid_aggs = AGGREGATION_COMPATIBILITY.get(self.column_type, [])
        if not valid_aggs:
            return self

        # Validate primary aggregation
        if self.aggregation not in valid_aggs:
            valid = ", ".join(valid_aggs)
            raise ValueError(
                f"Invalid aggregation '{self.aggregation}' for column_type='{self.column_type}'. "
                f"Valid aggregations: {valid}"
            )

        # Validate secondary aggregations
        if self.aggregations:
            for agg in self.aggregations:
                if agg not in valid_aggs:
                    valid = ", ".join(valid_aggs)
                    raise ValueError(
                        f"Invalid secondary aggregation '{agg}' for "
                        f"column_type='{self.column_type}'. Valid aggregations: {valid}"
                    )

        return self

    @model_validator(mode="after")
    def normalize_box_plot_stats_layout(self) -> "CardLiteComponent":
        """Pair ``box_plot_stats`` with the one layout that can draw it.

        ``box_plot_stats`` is a compound aggregation (a 10-field dict); only
        ``secondary_layout: box_plot`` renders it. Declared alone under a
        stat-list layout it used to surface as the literal label — so when it
        is the only secondary aggregation, the layout is auto-corrected to
        ``box_plot``. Mixed with scalar aggregations the layout is left alone
        (the renderer drops the dict row from the list).
        """
        if self.aggregations == ["box_plot_stats"] and self.secondary_layout in (
            "vertical",
            "compact",
            "grid",
        ):
            self.secondary_layout = "box_plot"
        return self

    @model_validator(mode="after")
    def validate_threshold_warn_side(self) -> "CardLiteComponent":
        """Reject a ``threshold_warn`` on the passing side of ``threshold_value``.

        The server used to drop such a warn band silently, so a template author
        saw a strip with no warn segment and no reason why.
        """
        if self.threshold_warn is None:
            return self
        if self.threshold_value is None:
            raise ValueError(
                "threshold_warn requires threshold_value: the warn band sits between "
                "the threshold_value cut-off and threshold_warn."
            )
        higher_is_better = self.threshold_direction == "min"
        if higher_is_better and not self.threshold_warn < self.threshold_value:
            raise ValueError(
                f"threshold_warn ({self.threshold_warn}) must be below threshold_value "
                f"({self.threshold_value}) when threshold_direction is 'min' (higher is "
                "better): the warn band lies on the failing side of the cut-off. Use "
                "threshold_direction: max if lower values pass."
            )
        if not higher_is_better and not self.threshold_warn > self.threshold_value:
            raise ValueError(
                f"threshold_warn ({self.threshold_warn}) must be above threshold_value "
                f"({self.threshold_value}) when threshold_direction is 'max' (lower is "
                "better): the warn band lies on the failing side of the cut-off. Use "
                "threshold_direction: min if higher values pass."
            )
        return self

    @model_validator(mode="after")
    def validate_format(self) -> "CardLiteComponent":
        """Check `format` against the shared vocabulary, and against `decimals`.

        Both are read where a template writes them too, inside the `display`
        block, which the model otherwise keeps as an unvalidated extra.
        """
        display = (self.model_extra or {}).get("display")
        nested: dict[str, Any] = display if isinstance(display, dict) else {}
        fmt = self.format if self.format is not None else nested.get("format")
        decimals = self.decimals if self.decimals is not None else nested.get("decimals")
        validate_value_format(fmt)
        if fmt is not None and decimals is not None:
            raise ValueError(
                f"set either format ('{fmt}') or decimals ({decimals}), not both: "
                "`format: decimals:N` is the same as `decimals: N`, and the other formats "
                "set their own precision"
            )
        if fmt == "percent" and self.aggregation in ("count", "nunique"):
            raise ValueError(
                f"format 'percent' reads a 0-1 fraction, and a '{self.aggregation}' card "
                "counts rows; use `integer` or `si`"
            )
        return self

    @model_validator(mode="after")
    def validate_filter_expr_safety(self) -> "CardLiteComponent":
        """Validate filter_expr is safe if provided."""
        if self.filter_expr is not None:
            from depictio.models.components.filter_expr import validate_filter_expr

            validate_filter_expr(self.filter_expr)
        return self

    @model_validator(mode="after")
    def validate_no_category_aggregation(self) -> "CardLiteComponent":
        """`top` / `top_share` name a category, which a card has nowhere to show.

        They exist for a text tile's live values (``TextValueSpec``); checked here
        too because, without a ``column_type``, nothing else would stop them.
        """
        for agg in [self.aggregation, *(self.aggregations or [])]:
            if agg in TEXT_ONLY_AGGREGATIONS:
                raise ValueError(
                    f"aggregation '{agg}' is only available to a text tile's `values`, "
                    "not to a card"
                )
        return self


# Controls whose initial state is a ``[low, high]`` pair.
_RANGE_DEFAULT_TYPES: tuple[str, ...] = ("RangeSlider", "DateRangePicker", "DatePicker")
#: Controls that list the distinct values of a column, so ``order_by`` can order them.
_ORDERABLE_TYPES: tuple[str, ...] = ("Select", "MultiSelect", "SegmentedControl")


class OptionCard(BaseModel):
    """How one option of a ``SegmentedControl`` reads when it is drawn as a card.

    Example YAML (under a SegmentedControl's ``option_cards``, keyed by the value):
        SILVA: {label: SILVA 138.2, icon: mdi:bacteria, description: 16S and 18S reads}
    """

    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(
        default=None, description="Title of the card. Unset: the value itself."
    )
    icon: str | None = Field(
        default=None, description="Iconify icon name drawn in the card's chip."
    )
    description: str | None = Field(
        default=None, description="One line under the title: what picking this option shows."
    )


class BannerFact(BaseModel):
    """One fact a scope banner shows for the value an ``always_selected`` filter holds.

    Example YAML (under an interactive component's ``banner_facts``):
        - {column: member_count, label: Members, format: integer, icon: tabler:users-group}
    """

    model_config = ConfigDict(extra="forbid")

    column: str = Field(
        ..., min_length=1, description="Column of the filter's own data collection to read"
    )
    label: str = Field(..., min_length=1, description="Caption printed with the value")
    format: str | None = Field(
        default=None,
        description="`percent`, `integer`, `si` or `decimals:N` (N from 0 to 6). Unset: "
        "numbers as a card prints them, text as is.",
    )
    icon: str | None = Field(
        default=None,
        description="Iconify icon name drawn beside the figure (e.g. `tabler:ruler-measure`). "
        "Unset: one for the kind of value (a number, a share, text).",
    )

    @field_validator("format")
    @classmethod
    def validate_format(cls, v: str | None) -> str | None:
        validate_value_format(v)
        return v


class InteractiveLiteComponent(BaseLiteComponent):
    """Lite interactive component for user definition.

    Supports optional ``filter_expr`` to pre-filter the underlying data before
    computing component options (Select/MultiSelect) or ranges (Slider/RangeSlider).
    This allows scoped filters — e.g., a dropdown showing only varieties where
    ``sepal.length > 5``.

    Example YAML (standard):
        - tag: filter-1
          component_type: interactive
          workflow_tag: python/iris_workflow
          data_collection_tag: iris_table
          interactive_component_type: MultiSelect
          column_name: variety
          column_type: object

    Example YAML (pre-filtered options):
        - tag: filtered-variety
          component_type: interactive
          workflow_tag: python/iris_workflow
          data_collection_tag: iris_table
          interactive_component_type: MultiSelect
          column_name: variety
          column_type: object
          filter_expr: "col('sepal.length') > 5"

    Example YAML (text search on a sequence column):
        - component_type: interactive
          interactive_component_type: TextInput
          workflow_tag: nf-core/crisprseq
          data_collection_tag: guides
          column_name: guide
          column_type: object
          title: Guide sequence
          placeholder: "e.g. ^CCA|GG$"

    A TextInput keeps the rows of a string column whose text matches what is
    typed, read as a regular expression: ``GGG$`` ends with GGG, ``^ACG`` starts
    with ACG, ``A{5,}`` holds a run of five A, and a plain substring is one too.
    Letter case is ignored unless ``case_sensitive: true``; ``match_mode: contains``
    matches the characters literally (``A+`` is then an A and a plus). Empty
    text is no filter, and a pattern the server's regex engine rejects filters
    nothing (it is logged, never an error). Null cells never match.

    Linked collections: a pattern cannot be translated like a list of ids, so it
    is resolved on its own collection. The rows whose column matches are found
    there, and the linked collection is filtered on the link's join values of
    those rows, as a Select on the same column would be.
    """

    component_type: Literal["interactive"] = "interactive"

    # Filter configuration
    interactive_component_type: str = Field(
        ..., description="Filter type (RangeSlider, MultiSelect, etc.)"
    )
    column_name: str = Field(..., description="Column to filter on")
    column_type: str | None = Field(
        default=None,
        description="Data type of column (int64, float64, bool, datetime, timedelta, "
        "category, object). When provided, component type compatibility is validated.",
    )

    # Conditional data scoping
    filter_expr: str | None = Field(
        default=None,
        description="Polars filter expression to pre-filter data before computing "
        "component options/ranges (e.g. \"col('sepal.length') > 5\")",
    )

    # Layout & grouping
    placement: str = Field(
        default="left",
        description="Where to render this component in the React viewer: "
        "'left' (default — left filters sidebar) or 'top' (top panel above the grid). "
        "Only specific component types (e.g. 'Timeline') support 'top'.",
    )
    group: str | None = Field(
        default=None,
        description="Optional group identifier. Interactive components sharing the same "
        "group are rendered together inside one collapsible card. Up to "
        f"{MAX_INTERACTIVE_GROUP_SIZE} components per group.",
    )

    # Timeline-specific
    timescale: str | None = Field(
        default=None,
        description="Default timescale for the Timeline component "
        "('year' | 'month' | 'day' | 'hour' | 'minute'). Required when "
        "interactive_component_type='Timeline'.",
    )

    # Display density
    show_marks: bool | None = Field(
        default=None,
        description="Whether the component renders tick marks (Slider / RangeSlider / "
        "Timeline). When omitted, the renderer picks a sensible default — visible for "
        "ungrouped components, hidden for components inside a 'group' for higher "
        "compaction. Set explicitly to True/False to override.",
    )
    show_mark_labels: bool | None = Field(
        default=None,
        description="Slider / RangeSlider only: whether the tick marks carry their value "
        "labels. Omitted (or True) labels every tick, as before; False keeps the ticks "
        "and drops the labels. Has no effect when 'show_marks' hides the ticks.",
    )
    show_histogram: bool | None = Field(
        default=None,
        description="RangeSlider only: draw the column's histogram above the slider so the "
        "reader sees the distribution they are thresholding. Omitted means off.",
    )

    slider_mode: Literal["gte", "gt", "lte", "lt", "eq", "ne"] | None = Field(
        default=None,
        description="Slider only: comparison with the value; gte (threshold) by default",
    )

    # Initial state, applied on first load (and on "Reset all").
    default_value: Any | None = Field(
        default=None,
        description="Value the filter starts with. Select / MultiSelect: one value or a "
        "list of values; SegmentedControl: one value; Slider: a number; Checkbox / "
        "Switch: a boolean; TextInput: a string. RangeSlider and DateRangePicker use "
        "``default_range``.",
    )
    default_range: list[Any] | None = Field(
        default=None,
        description="Initial ``[low, high]`` for RangeSlider (numbers) or DateRangePicker "
        "(ISO dates).",
    )
    always_selected: bool = Field(
        default=False,
        description="Select only: the filter always holds exactly one value. Whenever it "
        "is empty (first load, 'Reset all', cleared) or holds a value its list no longer "
        "offers, it takes the first enabled option of its own list; it cannot be cleared, "
        "and a new pick replaces the current one. For tab-local pickers feeding tiles that "
        "show one unit at a time (one structure, one family): a data-derived default that "
        "fits any run, where a ``default_value`` would name one run's unit.",
    )

    exclude: bool = Field(
        default=False,
        description="Select / MultiSelect / SegmentedControl: start in Exclude mode. The "
        "selected values are removed and every other value is kept, including values "
        "ingested later. Default False (Include: keep the selected values). The reader "
        "can switch the mode on the filter; it is saved with the filter state and in "
        "shared links.",
    )

    multiple: bool = Field(
        default=False,
        description="always_selected Select only: the filter may hold several values, "
        "never none. It still starts on the first option of its list (or the one "
        "``default_by`` ranks first) and takes it back when emptied. For a tab-local "
        "picker whose tiles read one unit by default but can compare a few (one guide, "
        "or the guides of an analysis group).",
    )

    default_by: str | None = Field(
        default=None,
        description="always_selected Select only: a numeric column of the same data "
        "collection that ranks the options. The filter then starts on the option whose "
        "largest value of this column is highest (``default_order`` flips it), instead of "
        "the first in the list, e.g. the family with the most members. The list itself "
        "stays alphabetical. Unset: the first enabled option.",
    )
    default_order: Literal["desc", "asc"] = Field(
        default="desc",
        description="With ``default_by``: ``desc`` starts on the largest value, ``asc`` on "
        "the smallest.",
    )
    order_by: str | None = Field(
        default=None,
        description="Select / MultiSelect / SegmentedControl: a column of the same data "
        "collection that orders the options, e.g. a ``time_order`` next to a "
        "``time_point``. Each option follows the smallest value of this column it "
        "carries (numerically when every one is a number, else naturally). Unset, "
        "options sort naturally, and options that all end in a duration (``30min``, "
        "``2h``, ``GM_1d``) sort by that duration, so ``30min`` comes before ``1h`` "
        "and ``18h`` after ``2h``.",
    )
    banner_facts: list[BannerFact] | None = Field(
        default=None,
        description="always_selected Select only: facts shown in the scope banner of a tab "
        "whose filter is this one. Each is read from the first row of the filter's own "
        "data collection whose filter column equals the picked value; ``format`` uses the "
        "shared number vocabulary (percent, integer, si, decimals:N). Only valid with "
        "``always_selected: true``.",
    )

    option_cards: dict[str, OptionCard] | None = Field(
        default=None,
        description="SegmentedControl: draw the control as one card per option, "
        "keyed by the option's value, each with a label, an icon and a line of "
        "description, instead of a plain row of labels. A value with no entry keeps "
        "its own name as the title. For a choice that changes what the whole tab "
        "shows (a reference database, a model), where the labels alone do not say "
        "what the reader gets.",
    )

    # TextInput-specific
    placeholder: str | None = Field(
        default=None,
        description="TextInput only: hint shown in the empty box, e.g. 'e.g. ^CCA|GG$'.",
    )
    case_sensitive: bool | None = Field(
        default=None,
        description="TextInput only: match letter case exactly. Unset means False: a "
        "sequence column is usually upper case but people type either.",
    )
    match_mode: Literal["regex", "contains"] | None = Field(
        default=None,
        description="TextInput only: 'regex' (the default when unset) reads the text as a regular "
        "expression, a plain substring being one too ('GGG$' ends with GGG, '^ACG' starts "
        "with ACG, 'A{5,}' is a run of five A); 'contains' matches it as literal text, "
        "metacharacters included.",
    )

    # Styling (optional)
    title_size: str | None = Field(default=None, description="Title size")
    custom_color: str | None = Field(default=None, description="Custom accent color")
    icon_name: str | None = Field(default=None, description="Iconify icon name")

    # Filter bar (a grid section with `display: strip`). Ignored elsewhere.
    strip_label: str | None = Field(
        default=None,
        description="Short label shown in a filter bar instead of the title "
        "(e.g. 'Habitat' for 'Sampling habitat'). Unset uses the title.",
    )
    strip_icon: bool | None = Field(
        default=None,
        description="Whether a filter bar draws the icon badge before the label. "
        "Unset means shown.",
    )

    @field_validator("banner_facts")
    @classmethod
    def drop_empty_banner_facts(cls, v: list[BannerFact] | None) -> list[BannerFact] | None:
        """An empty list shows nothing, so it is the same as unset."""
        return v or None

    @field_validator("column_type")
    @classmethod
    def validate_column_type(cls, v: str | None) -> str | None:
        if v is not None and v not in COLUMN_TYPES:
            valid = ", ".join(COLUMN_TYPES)
            raise ValueError(f"Invalid column_type '{v}'. Valid values: {valid}")
        return v

    @model_validator(mode="after")
    def validate_defaults(self) -> "InteractiveLiteComponent":
        """Check that a declared default fits the control it is declared on.

        Without this a misplaced default (``default_value`` on a RangeSlider)
        was accepted by ``extra="allow"`` and never applied.
        """
        kind = self.interactive_component_type
        if self.default_range is not None:
            if kind not in _RANGE_DEFAULT_TYPES:
                raise ValueError(
                    f"default_range is only valid for {', '.join(_RANGE_DEFAULT_TYPES)}; "
                    f"use default_value for a {kind}."
                )
            if len(self.default_range) != 2:
                raise ValueError(f"default_range must be [low, high], got {self.default_range!r}.")
            low, high = self.default_range
            if kind == "RangeSlider":
                if not all(
                    isinstance(v, int | float) and not isinstance(v, bool) for v in (low, high)
                ):
                    raise ValueError(
                        f"RangeSlider default_range must be numbers, got {self.default_range!r}."
                    )
                if low > high:
                    raise ValueError(f"default_range low ({low}) is above high ({high}).")
        if self.default_value is not None and kind in _RANGE_DEFAULT_TYPES:
            raise ValueError(f"{kind} takes default_range: [low, high], not default_value.")
        if self.default_value is not None and kind == "Slider":
            if isinstance(self.default_value, bool) or not isinstance(
                self.default_value, int | float
            ):
                raise ValueError(
                    f"Slider default_value must be a number, got {self.default_value!r}."
                )
        if kind == "TextInput":
            if self.default_value is not None and not isinstance(self.default_value, str):
                raise ValueError(
                    f"TextInput default_value must be a string, got {self.default_value!r}."
                )
        else:
            for option, is_set in (
                ("placeholder", self.placeholder is not None),
                ("case_sensitive", self.case_sensitive is not None),
                ("match_mode", self.match_mode is not None),
            ):
                if is_set:
                    raise ValueError(f"{option} is only valid for a TextInput, not {kind}.")
        if isinstance(self.default_value, list) and kind != "MultiSelect" and kind != "Select":
            raise ValueError(
                f"A list default_value is only valid for Select / MultiSelect, not {kind}."
            )
        if self.exclude and kind not in _ORDERABLE_TYPES:
            raise ValueError(
                f"exclude removes the selected values of {', '.join(_ORDERABLE_TYPES)}, "
                f"not of a {kind}."
            )
        if self.option_cards is not None and not (
            kind == "SegmentedControl" or (kind == "Select" and self.always_selected)
        ):
            raise ValueError(
                "option_cards is only valid for a SegmentedControl, or for an always_selected "
                f"Select (its scope banner reads the labels), not {kind}."
            )
        if self.order_by is not None and kind not in _ORDERABLE_TYPES:
            raise ValueError(
                f"order_by orders the options of {', '.join(_ORDERABLE_TYPES)}, not a {kind}."
            )
        if self.default_by is not None and not self.always_selected:
            raise ValueError(
                "default_by ranks the options an always_selected Select starts on: set "
                "always_selected too, or drop default_by."
            )
        if self.banner_facts is not None and not self.always_selected:
            raise ValueError(
                "banner_facts are read for the value an always_selected filter holds: set "
                "always_selected too, or drop banner_facts."
            )
        if self.multiple and not (self.always_selected and kind == "Select"):
            raise ValueError(
                "multiple lets an always_selected Select hold several values: set "
                "always_selected on a Select too, or drop multiple."
            )
        if self.always_selected:
            if kind != "Select":
                raise ValueError(
                    f"always_selected is only valid for a Select, not {kind}: a MultiSelect "
                    "holds any number of values and other controls have no option list."
                )
            if isinstance(self.default_value, list) and len(self.default_value) > 1:
                raise ValueError(
                    "always_selected holds exactly one value, so its default_value names "
                    f"one, not {len(self.default_value)}."
                )
        return self

    def default_state_payload(self) -> dict[str, Any] | None:
        """The ``default_state`` a stored component carries for these defaults."""
        if self.default_range is not None:
            return {"default_range": list(self.default_range)}
        if self.default_value is not None:
            return {"default_value": self.default_value}
        return None

    @model_validator(mode="after")
    def validate_interactive_type_for_column_type(self) -> "InteractiveLiteComponent":
        """Validate interactive_component_type × column_type when column_type is provided."""
        if self.column_type is None:
            return self
        valid_types = INTERACTIVE_COMPATIBILITY.get(self.column_type, [])
        if not valid_types:
            raise ValueError(
                f"No interactive components are supported for column_type='{self.column_type}'"
            )
        if self.interactive_component_type not in valid_types:
            valid = ", ".join(valid_types)
            raise ValueError(
                f"Invalid interactive_component_type '{self.interactive_component_type}' "
                f"for column_type='{self.column_type}'. "
                f"Valid types: {valid}"
            )
        return self

    @model_validator(mode="after")
    def validate_filter_expr_safety(self) -> "InteractiveLiteComponent":
        """Validate filter_expr is safe if provided."""
        if self.filter_expr is not None:
            from depictio.models.components.filter_expr import validate_filter_expr

            validate_filter_expr(self.filter_expr)
        return self

    @model_validator(mode="after")
    def validate_placement(self) -> "InteractiveLiteComponent":
        """Validate placement value and that only allow-listed types use 'top'."""
        if self.placement not in INTERACTIVE_PLACEMENTS:
            valid = ", ".join(INTERACTIVE_PLACEMENTS)
            raise ValueError(f"Invalid placement '{self.placement}'. Valid values: {valid}")
        if (
            self.placement == "top"
            and self.interactive_component_type not in TOP_PANEL_INTERACTIVE_TYPES
        ):
            allowed = ", ".join(TOP_PANEL_INTERACTIVE_TYPES)
            raise ValueError(
                f"placement='top' is only supported for interactive_component_type "
                f"in [{allowed}], got '{self.interactive_component_type}'"
            )
        return self

    @model_validator(mode="after")
    def validate_timescale(self) -> "InteractiveLiteComponent":
        """Timeline requires a timescale; other types must not set one."""
        if self.interactive_component_type == "Timeline":
            if self.timescale is None:
                valid = ", ".join(TIMELINE_TIMESCALES)
                raise ValueError(
                    f"timescale is required for Timeline components. Valid values: {valid}"
                )
            if self.timescale not in TIMELINE_TIMESCALES:
                valid = ", ".join(TIMELINE_TIMESCALES)
                raise ValueError(f"Invalid timescale '{self.timescale}'. Valid values: {valid}")
        elif self.timescale is not None:
            raise ValueError("timescale is only valid for interactive_component_type='Timeline'")
        return self


# ---------------------------------------------------------------------------
# Live values in a text tile
# ---------------------------------------------------------------------------

# Aggregations that name a category rather than reduce to a number. A text
# value can print one in a sentence; a card has no place for it.
TEXT_ONLY_AGGREGATIONS: tuple[str, ...] = ("top", "top_share")

# Every card aggregation that reduces to one scalar, plus the category ones.
# `box_plot_stats` is a ten-field payload, nothing a sentence can print.
TEXT_VALUE_AGGREGATIONS: tuple[str, ...] = (
    *sorted(
        {agg for aggs in AGGREGATION_COMPATIBILITY.values() for agg in aggs} - {"box_plot_stats"}
    ),
    *TEXT_ONLY_AGGREGATIONS,
)

# The two placeholder forms, as the viewer reads them (textValues.ts): the
# content between `{{` and `}}`, with no space anywhere.
TEXT_VALUE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,11}$")
TEXT_PARAM_PLACEHOLDER = re.compile(r"^param:[A-Za-z0-9_.-]+$")
# `{{legend:column}}`: a fact line's colour key for a column the dashboard colours.
TEXT_LEGEND_PLACEHOLDER = re.compile(r"^legend:[A-Za-z0-9_.-]+$")
# Anything between double braces is meant as a placeholder. The viewer prints
# one of neither form as is, braces included, so validation refuses it.
TEXT_PLACEHOLDER = re.compile(r"\{\{([^{}]*)\}\}")


def text_placeholders(*texts: str | None) -> list[str]:
    """The contents of every ``{{...}}`` in ``texts``, in order."""
    return [m.group(1) for text in texts if text for m in TEXT_PLACEHOLDER.finditer(text)]


class TextValueSpec(BaseModel):
    """One live value a text tile prints, computed like a card.

    Example YAML (under a text tile's ``values``):
        top: {dc: taxonomy_rel_abundance, column: Phylum, aggregation: top, weight: rel_abundance}
        shannon: {dc: alpha_diversity, column: shannon, aggregation: median, format: "decimals:2"}
    """

    model_config = ConfigDict(extra="forbid")

    dc: str = Field(..., min_length=1, description="data_collection_tag the value is computed on")
    column: str = Field(..., min_length=1, description="Column to aggregate")
    aggregation: str = Field(
        ...,
        description="A card aggregation (count, nunique, sum, average, median, min, max, ...), "
        "or `top` (the category with the largest summed `weight`, row count without one) or "
        "`top_share` (that category's share of the total, a fraction).",
    )
    weight: str | None = Field(
        default=None, description="Column summed per category by `top` / `top_share` only"
    )
    filter_expr: str | None = Field(
        default=None,
        description="Polars filter expression applied before aggregating, as on a card",
    )
    format: str | None = Field(
        default=None,
        description="`percent`, `integer`, `si` or `decimals:N` (N from 0 to 6). Unset: "
        "numbers as a card prints them, text as is.",
    )

    @model_validator(mode="after")
    def validate_value(self) -> "TextValueSpec":
        if self.aggregation not in TEXT_VALUE_AGGREGATIONS:
            raise ValueError(
                f"aggregation '{self.aggregation}' is not one of: "
                f"{', '.join(TEXT_VALUE_AGGREGATIONS)}"
            )
        if self.weight is not None and self.aggregation not in TEXT_ONLY_AGGREGATIONS:
            raise ValueError(
                f"`weight` only applies to {' / '.join(TEXT_ONLY_AGGREGATIONS)}, "
                f"not to '{self.aggregation}'"
            )
        validate_value_format(self.format)
        if self.filter_expr is not None:
            from depictio.models.components.filter_expr import validate_filter_expr

            validate_filter_expr(self.filter_expr)
        return self


class TextValueRuntimeSpec(TextValueSpec):
    """A stored live value: the YAML spec plus the ids its `dc` resolved to at import.

    `None` when the tag did not resolve; the value then computes to null. Never
    written back to YAML.
    """

    dc_id: str | None = Field(default=None, description="Resolved data collection id")
    wf_id: str | None = Field(default=None, description="Workflow holding that collection")


class TextLiteComponent(BaseLiteComponent):
    """Lite text component for narrative section headers + body paragraphs.

    Used to document and organize dashboards (H1–H6 headings with optional
    body text). Renderer in `packages/depictio-react-core/src/components/
    TextRenderer.tsx`.

    Example YAML:
        - tag: section-overview
          component_type: text
          title: Within-Sample Diversity
          order: 2
          alignment: left
          vertical_alignment: top
          body: |
            Shannon, observed features, and Faith's PD measure
            within-sample richness and evenness.

    Live values: ``{{name}}`` in the title or body prints a value declared
    under ``values`` (see ``TextValueSpec``), computed with the dashboard's
    filters as a card is; ``{{param:KEY}}`` prints one of the run's pipeline
    parameters and needs no declaration.

        - component_type: text
          values:
            shannon: {dc: alpha_diversity, column: shannon, aggregation: median}
          body: |
            - Median Shannon diversity: **{{shannon}}**
            - Classified with {{param:dada_ref_taxonomy}}
    """

    component_type: Literal["text"] = "text"

    order: int = Field(default=1, ge=1, le=6, description="Heading level (H1–H6; clamped 1..6)")
    # Overrides the base "sm" default: a text tile without a title_size keeps
    # the size its heading level gives it.
    title_size: str | None = Field(
        default=None,
        description="Visual size of the heading (xs/sm/md/lg/xl); the level (order) "
        "stays the document structure",
    )
    alignment: Literal["left", "center", "right"] = Field(
        default="left", description="Horizontal alignment of the title and body"
    )
    # Centred rather than top-aligned, because a text tile is almost never the
    # height of its own text: the grid sizes it in whole row units, so a
    # one-line heading in an `h: 2` tile spends the remainder as dead space
    # under the text and reads as a rendering slip rather than a choice. Top
    # alignment is still one word away for anyone who wants it.
    vertical_alignment: Literal["top", "center", "bottom"] = Field(
        default="center",
        description="Vertical placement of the text block within its tile",
    )
    # Ahead of the body that prints them, which is also where an export writes them.
    values: dict[str, TextValueSpec] | None = Field(
        default=None,
        description="Live values the title and body print as `{{name}}`, keyed by name "
        "(lower case, digits and `_`, at most 12 characters).",
    )

    body: str = Field(default="", description="Optional paragraph below the heading")
    # A tile on a landing page is a card of its own (a finding, a fact box);
    # one in a tab's flow is prose between figures. `surface` says which.
    surface: Literal["none", "card", "tinted"] = Field(
        default="none",
        description="`none`: bare prose. `card`: framed like a card; with `accent`, a "
        "coloured rule on top. `tinted`: on a tint of `accent` (grey without one).",
    )
    accent: str | None = Field(
        default=None,
        description="Mantine palette name, CSS colour, or `tab:<Tab name>` to borrow a "
        "sibling tab's colour. Colours the `card` rule or the `tinted` ground, and a "
        "body's leading `#` heading, which then reads as a headline figure.",
    )
    logo: str | None = Field(
        default=None,
        description="Image drawn in place of the title, e.g. a pipeline's wordmark "
        "(`/assets/images/workflows/ampliseq.png`). The title stays as its alt text.",
    )
    logo_dark: str | None = Field(
        default=None,
        description="The logo for a dark page. Unset, a dark page draws the title as "
        "text: a wordmark in dark ink would vanish on it.",
    )

    @field_validator("logo", "logo_dark")
    @classmethod
    def _logo_is_an_image(cls, v: str | None) -> str | None:
        if v and not re.match(r"^(/|https://)\S+\.(png|svg|jpe?g|webp)$", v, re.IGNORECASE):
            raise ValueError(
                f"logo {v!r} must be an image path (/assets/...) or an https URL "
                "ending in .png, .svg, .jpg or .webp"
            )
        return v

    # Text tiles don't bind to a data source — keep these optional/empty.
    workflow_tag: str = Field(default="", description="Unused for text components")
    data_collection_tag: str = Field(default="", description="Unused for text components")

    @model_validator(mode="after")
    def validate_values(self) -> "TextLiteComponent":
        """Every placeholder names something, and every value is printed."""
        declared = set(self.values or {})
        bad_names = sorted(n for n in declared if not TEXT_VALUE_NAME.match(n))
        if bad_names:
            raise ValueError(
                f"value name(s) {bad_names} must match {TEXT_VALUE_NAME.pattern} "
                "(lower case, digits and `_`, at most 12 characters)"
            )
        used: set[str] = set()
        for content in text_placeholders(self.title, self.body):
            if TEXT_PARAM_PLACEHOLDER.match(content):
                continue
            if TEXT_LEGEND_PLACEHOLDER.match(content):
                continue
            if not TEXT_VALUE_NAME.match(content):
                raise ValueError(
                    f"{{{{{content}}}}} is not a placeholder the viewer prints: write "
                    "{{name}} (a declared value), {{param:KEY}} (a run parameter, KEY "
                    "of letters, digits, `_`, `.`, `-`) or {{legend:column}} (the colour key "
                    "of a column), with no space inside the braces"
                )
            if content not in declared:
                raise ValueError(
                    f"{{{{{content}}}}} is not a declared value: declare it under `values`, "
                    "or use {{param:KEY}} for a run parameter"
                )
            used.add(content)
        unused = sorted(declared - used)
        if unused:
            raise ValueError(f"value(s) {unused} are declared but not used in the title or body")
        return self


class HighlightLiteComponent(BaseLiteComponent):
    """A figure from another tab of the dashboard, shown again on this one.

    A landing page's showcase tiles are figures that live on the tab that
    explains them. A highlight shows one of them without copying it: the
    figure is drawn from its own definition on its own tab, so an edit there
    shows here too, and this tile only says how to draw it (style, header,
    legend). Filters apply to it as to any figure on this tab, and its header
    links to the tab it comes from.

    The source can be a figure or an advanced visualisation. A figure is
    restyled (`figure_style`, `minimal` unless set); an advanced
    visualisation is drawn as it is on its tab.

    Example YAML:
        - component_type: highlight
          title: Faith PD per locality
          subtitle: at the deepest rarefaction depth
          source_tab: Alpha Diversity
          source_component: trec-fig-alpha-plateau
          icon_name: mdi:chart-scatter-plot
          layout: {x: 0, y: 0, w: 6, h: 7}
    """

    component_type: Literal["highlight"] = "highlight"

    source_tab: str | None = Field(
        default=None,
        description="The tab the figure lives on, by the name its sidebar entry shows "
        "(the parent tab also answers to the dashboard title). Survives an export to "
        "another instance, where tab ids change.",
    )
    source_dashboard_id: str | None = Field(
        default=None,
        description="The tab's dashboard id, which the editor writes. Tried before "
        "`source_tab`, which takes over when the id is unknown (after a re-import).",
    )
    source_component: str = Field(
        ...,
        description="The figure on that tab: its `index`, else its title (case and "
        "spacing ignored). Template figures have a readable index; a figure made in "
        "the editor is best named by its title, since its index is a UUID that a "
        "re-import replaces.",
    )
    figure_style: FigureStyle | None = Field(
        default=None,
        description="Style the figure is drawn in here: `default` (overview look), "
        "`minimal` or `classic` (drawing left as built). Unset: `minimal`, whatever "
        "the source tab draws it in.",
    )
    subtitle: str | None = Field(
        default=None, description="Dimmed words after the title; unset takes the source's."
    )
    icon_name: str | None = Field(
        default=None, description="Iconify id of the header badge; unset takes the source's."
    )
    icon_color: str | None = Field(
        default=None,
        description="Mantine palette name or CSS colour of the badge; unset takes the "
        "source's, else the brand's primary.",
    )
    hide_legend: bool | None = Field(
        default=None, description="Draw the figure without its legend here."
    )
    caption: str | None = Field(
        default=None, description="Lines under the plot; unset takes the source's."
    )

    # The figure is bound to its data on its own tab; the highlight is not.
    workflow_tag: str = Field(default="", description="Unused for highlights")
    data_collection_tag: str = Field(default="", description="Unused for highlights")

    @model_validator(mode="after")
    def validate_source(self) -> "HighlightLiteComponent":
        """A highlight needs a tab to look on and a figure to look for."""
        if not (self.source_tab or "").strip() and not (self.source_dashboard_id or "").strip():
            raise ValueError("a highlight needs `source_tab` (or `source_dashboard_id`)")
        if not self.source_component.strip():
            raise ValueError("a highlight needs `source_component`")
        return self


#: Mantine palette names a formatting rule or colour scale may use. Keep in
#: step with ``TABLE_FORMAT_COLORS`` (React, ``tableFormat.ts``).
TABLE_FORMAT_COLORS: tuple[str, ...] = (
    "gray",
    "red",
    "pink",
    "grape",
    "violet",
    "indigo",
    "blue",
    "cyan",
    "teal",
    "green",
    "lime",
    "yellow",
    "orange",
)

TableFormatOperator = Literal[">", "<", ">=", "<=", "==", "!=", "between"]
TableSummaryFunction = Literal["sum", "mean", "min", "max", "count"]


#: In-cell renderings of a column (``ColumnFormat.display``). ``bar`` and ``scale`` are also
#: reachable through the older ``bar`` / ``scale`` flags, which keep working.
TableCellDisplay = Literal["bar", "gradient_bar", "diverging_bar", "scale", "pills", "sparkline"]

#: Displays that need a numeric column (the grid skips them on any other).
NUMERIC_CELL_DISPLAYS: tuple[str, ...] = ("bar", "gradient_bar", "diverging_bar", "scale")


class ColumnFormat(BaseModel):
    """In-cell visuals of one column: ``columns_format: {col: {...}}``.

    ``bar`` fills the cell in proportion to the value's place between the
    column's minimum and maximum (over the filtered rows, not the page).
    ``scale`` tints the cell along a colour ramp over the same range:
    ``sequential`` low to high, ``diverging`` around the midpoint.

    ``display`` picks a richer rendering: ``gradient_bar`` (the bar is coloured
    along the scale instead of one flat tint), ``diverging_bar`` (a bar growing
    left or right of ``midpoint``, default 0), ``pills`` (a coloured chip per
    category, a stable colour per value) and ``sparkline`` (a cell holding a
    list of numbers). ``histogram`` draws the column's distribution under its
    header (20 bins for a number, the most frequent values for a category).
    ``palette`` is a Mantine colour name for the bar or scale, ``domain`` fixes
    the range instead of reading it from the data.

    Numeric displays need a numeric column; a column that does not fit is
    ignored when the table renders. New keys are written only when set, so a
    table that does not use them stores the same document as before.
    """

    model_config = ConfigDict(extra="forbid")

    bar: bool = Field(default=False, description="Data bar sized by the value within the range")
    scale: Literal["sequential", "diverging"] | None = Field(
        default=None, description="Colour scale over the column's range (unset = none)"
    )
    display: TableCellDisplay | None = Field(
        default=None,
        description="Richer cell rendering: bar, gradient_bar, diverging_bar, scale, pills, "
        "sparkline (unset = plain text or the bar/scale flags)",
    )
    histogram: bool = Field(default=False, description="Mini distribution under the column header")
    palette: str | None = Field(
        default=None, description="Mantine colour name of the bar or scale (unset = theme)"
    )
    domain: tuple[float, float] | None = Field(
        default=None, description="[min, max] of the bar or scale instead of the data's range"
    )
    midpoint: float | None = Field(
        default=None, description="Centre of a diverging bar or scale (default 0)"
    )

    @field_validator("palette")
    @classmethod
    def _known_palette(cls, v: str | None) -> str | None:
        if v is not None and v not in TABLE_FORMAT_COLORS:
            raise ValueError(f"palette must be one of {', '.join(TABLE_FORMAT_COLORS)}; got {v!r}")
        return v

    @model_validator(mode="after")
    def _domain_ordered(self) -> "ColumnFormat":
        bounds = [*(self.domain or ()), *([] if self.midpoint is None else [self.midpoint])]
        if not all(math.isfinite(b) for b in bounds):
            raise ValueError("domain and midpoint must be finite numbers")
        if self.domain is not None and self.domain[0] > self.domain[1]:
            raise ValueError("domain needs [min, max] with min <= max")
        return self

    @model_serializer(mode="wrap")
    def _drop_unset_options(self, handler: Any) -> dict[str, Any]:
        """The options added after ``bar`` / ``scale`` are written only when set, so a
        column that does not use them keeps the stored document (and hash) it had."""
        data = handler(self)
        for key in ("display", "palette", "domain", "midpoint"):
            if data.get(key) is None:
                data.pop(key, None)
        if not data.get("histogram"):
            data.pop("histogram", None)
        return data


class FormatRule(BaseModel):
    """One conditional-formatting rule of a table:

    ``{column, operator, value, color, target}``. ``between`` takes
    ``value: [lo, hi]`` (inclusive); every other operator takes one value.
    ``target`` is the cell itself or the whole row.
    """

    model_config = ConfigDict(extra="forbid")

    column: str = Field(..., min_length=1, description="Column the rule reads")
    operator: TableFormatOperator = Field(..., description="Comparison")
    value: float | str | list[float] = Field(
        ...,
        description="Number or text to compare with; [lo, hi] for 'between'",
    )
    color: str = Field(default="red", description="Mantine palette name (red, teal, ...)")
    target: Literal["cell", "row"] = Field(default="cell", description="Colour the cell or the row")
    icon: Literal["up", "down", "flag"] | None = Field(
        default=None, description="Icon drawn in the cell when the rule matches (unset = none)"
    )

    @model_serializer(mode="wrap")
    def _drop_unset_icon(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        if data.get("icon") is None:
            data.pop("icon", None)
        return data

    @field_validator("color")
    @classmethod
    def _known_color(cls, v: str) -> str:
        if v not in TABLE_FORMAT_COLORS:
            raise ValueError(f"color must be one of {', '.join(TABLE_FORMAT_COLORS)}; got {v!r}")
        return v

    @model_validator(mode="after")
    def _value_matches_operator(self) -> "FormatRule":
        if self.operator == "between":
            if (
                not isinstance(self.value, list)
                or len(self.value) != 2
                or self.value[0] > self.value[1]
            ):
                raise ValueError("'between' needs value: [lo, hi] with lo <= hi")
        elif isinstance(self.value, list):
            raise ValueError(f"operator {self.operator!r} takes one value, not a list")
        elif self.operator in (">", "<", ">=", "<=") and isinstance(self.value, str):
            raise ValueError(f"operator {self.operator!r} compares numbers; got text")
        return self


class TableLiteComponent(BaseLiteComponent):
    """Lite table component for user definition.

    Example YAML:
        - tag: table-1
          component_type: table
          workflow_tag: python/iris_workflow
          data_collection_tag: iris_table
          row_selection_enabled: true
          row_selection_column: sample_id
    """

    component_type: Literal["table"] = "table"

    # Table options (optional)
    columns: list[str] = Field(default_factory=list, description="Columns to display (empty = all)")
    page_size: int = Field(default=100, description="Rows per page")
    sortable: bool = Field(default=True, description="Enable column sorting")
    filterable: bool = Field(default=True, description="Enable column filtering")

    # Row selection filtering (enables table row selection to filter other components)
    row_selection_enabled: bool = Field(default=False, description="Enable row selection filtering")
    row_selection_column: str | None = Field(
        default=None, description="Column to extract from selected rows"
    )
    row_selection_mode: Literal["multiple", "single"] = Field(
        default="multiple",
        description="'single': a click picks one row and drops the previous one (a table "
        "driving a genome browser, which frames one feature); 'multiple' adds it to the "
        "selection",
    )

    # Column formatting (viewer + offline export). Empty = none; the editor and
    # the YAML export write these keys only when set, so a table without
    # formatting stores the same document (and the same version hash) as before.
    columns_format: dict[str, ColumnFormat] = Field(
        default_factory=dict,
        description="Per numeric column: in-cell data bar and/or colour scale",
    )
    format_rules: list[FormatRule] = Field(
        default_factory=list,
        description="Conditional formatting rules, applied in order (a later rule wins)",
    )
    summary_row: dict[str, TableSummaryFunction] = Field(
        default_factory=dict,
        description="Per column: aggregate shown in a pinned bottom row over the filtered "
        "rows (empty = no row). sum/mean/min/max need a numeric column; count works on any",
    )


class ImageLiteComponent(BaseLiteComponent):
    """Lite image component for user definition.

    Example YAML:
        - tag: image-gallery-1
          component_type: image
          workflow_tag: python/image_workflow
          data_collection_tag: image_table
          image_column: image_path
          thumbnail_size: 150
          columns: 4
          max_images: 20
    """

    component_type: Literal["image"] = "image"

    # Image configuration
    image_column: str = Field(..., description="Column containing image paths")
    s3_base_folder: str | None = Field(
        default=None, description="Base S3 folder for images (defaults to data collection folder)"
    )

    # Display options
    thumbnail_size: int = Field(default=150, description="Grid thumbnail size in pixels")
    columns: int = Field(default=4, description="Number of grid columns")
    max_images: int = Field(default=20, description="Maximum images to display")


class JBrowseMateSource(BaseModel):
    """The second locus of a call that has two sides (a fusion, a SV breakend).

    Read from the same row as the primary locus, with the same padding, so the
    browser can show both sides together (``mate_location`` of the payload).
    """

    model_config = ConfigDict(extra="forbid")

    chrom_column: str = Field(..., description="Mate chromosome column")
    start_column: str = Field(..., description="Mate start column")
    end_column: str | None = Field(
        default=None, description="Mate end column (defaults to the mate start)"
    )


class JBrowseLocusSource(BaseModel):
    """Where the genome browser takes its locus from when the dashboard filters.

    When the filtered rows of ``data_collection_tag`` shrink to a handful (a
    table row click, a volcano point, a gene), the view frames the span of
    those rows: from the smallest start to the largest end among the rows on
    the most frequent chromosome (ties: the first seen), plus ``padding`` bp on
    each side. One row frames that row; no jump above ``max_rows``.

    With no such narrowing, and no ``location`` on the component, the view opens
    on the first call: the first row (of the filtered rows, if any) ordered by
    ``sort_by``, else in the collection's own order. The same order drives the
    region picker (sortable, searchable), the next / previous step runs over the
    regions by position, and the density strip counts them per genome bin. With
    ``span_top`` the view opens on the span of the first N calls when they sit within
    ``max_span`` bases of each other, so the best few variants of one locus show together.

    A tile lists several sources when its regions come from several collections
    (peaks, DE genes, variants), possibly of several workflows (``workflow_tag``);
    the first one is the primary source: it frames the view, carries the ``mate``
    and is what "Use this region" filters on.
    """

    model_config = ConfigDict(extra="forbid")

    data_collection_tag: str = Field(..., description="DC holding the coordinates")
    chrom_column: str = Field(..., description="Chromosome column")
    start_column: str = Field(..., description="Start column")
    end_column: str | None = Field(default=None, description="End column (defaults to start)")
    padding: int = Field(default=5000, ge=0, description="Bases added on each side")
    max_rows: int = Field(
        default=20,
        ge=1,
        description="Frame the matching rows only when at most this many rows match",
    )
    sort_by: str | None = Field(
        default=None,
        description="Column the calls are ordered by (first call, stepper); "
        "unset = the collection's own order",
    )
    descending: bool = Field(
        default=True, description="Order calls from the highest sort_by value down"
    )
    span_top: int | None = Field(
        default=None,
        ge=2,
        le=50,
        description="Open the view on the span of the first N calls (in sort_by order) "
        "instead of the first one, when they all lie on one chromosome within max_span "
        "bases of each other; otherwise it opens on the first call alone",
    )
    max_span: int = Field(
        default=1_000_000,
        ge=1,
        description="With span_top: the widest span (bases, first start to last end) the "
        "opening view may cover",
    )
    label_column: str | None = Field(
        default=None, description="Column shown as the name of a call in the stepper"
    )
    locate_column: str | None = Field(
        default=None,
        description="For rows without coordinates: the column whose value (a transcript "
        "id) the gene search looks up first, before label_column",
    )
    frame_gene: bool = Field(
        default=False,
        description="Frame the whole gene a picked row names in label_column (found by the "
        "gene search), not only the row's own span (an ORF, an exon, a transcript)",
    )
    rank_track: int | None = Field(
        default=None,
        ge=1,
        le=50,
        description="Add a track of the first N calls (sort_by order, under the dashboard "
        "filters but not the selections) named by rank and label_column ('#1 GENE')",
    )
    rank_color_by: str | None = Field(
        default=None,
        description="With rank_track: the column whose category colour (the dashboard's "
        "category_colors) fills each call of the rank track, as in a genome_view coloured "
        "by the same column; grey otherwise",
    )
    mate: JBrowseMateSource | None = Field(
        default=None,
        description="Columns of the second side of a call (fusion partner, breakend B)",
    )
    name: str | None = Field(
        default=None,
        description="Name of the source in a list of locus_from (defaults to the "
        "collection tag); unique within the tile",
    )
    color: str | None = Field(
        default=None, description="Mantine palette name the source is drawn with"
    )
    workflow_tag: str | None = Field(
        default=None,
        description="Workflow holding the collection, when several workflows have the tag",
    )
    sample_column: str | None = Field(
        default=None, description="Column naming the sample (library) a region belongs to"
    )
    run_column: str | None = Field(
        default=None, description="Column naming the run a region belongs to"
    )
    columns: list[str] | None = Field(
        default=None, description="Extra columns shown in the region picker"
    )
    search_columns: list[str] | None = Field(
        default=None,
        description="Columns the picker's search box matches, besides label_column",
    )

    @property
    def source_name(self) -> str:
        """The name the source goes by: ``name``, else the collection tag."""
        return (self.name or self.data_collection_tag).strip()


class JBrowseVariantColor(BaseModel):
    """Colour variant (VCF) features by the text of one of their INFO fields.

    The colours are the dashboard's ``category_colors`` for ``column``, so a
    variant shares its colour with the same category in every figure (e.g. a
    snpEff effect coloured as in the Manhattan plot). Needs an annotated VCF.
    A category is matched as a substring of the whole INFO value, in the order
    ``category_colors`` lists them: the first one found wins.
    """

    model_config = ConfigDict(extra="forbid")

    column: str = Field(
        ..., description="category_colors column whose colours are used (e.g. 'EFFECT')"
    )
    info_field: str = Field(
        default="ANN",
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
        description="VCF INFO field read from each variant (snpEff: 'ANN')",
    )
    fallback_color: str | None = Field(
        default=None,
        description="Colour of a variant none of the categories matches (a CSS colour); "
        "unset = JBrowse's own default",
    )
    fallback_label: str | None = Field(
        default=None,
        description="Name of that fallback in the tile's colour key; unset = 'other'",
    )


class JBrowseVariantLabel(BaseModel):
    """Name variant (VCF) features by one ``|``-separated part of an INFO field.

    A VCF's own ID is often a key such as ``21_10950631_T_A``; the gene reads
    better. VEP's ``CSQ`` puts the gene symbol at part 3. A variant with an
    empty part (an intergenic call) keeps its ID.
    """

    model_config = ConfigDict(extra="forbid")

    info_field: str = Field(
        default="CSQ",
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
        description="VCF INFO field read from each variant (VEP: 'CSQ', snpEff: 'ANN')",
    )
    part: int = Field(
        default=3,
        ge=0,
        le=200,
        description="Index of the '|'-separated part shown (VEP CSQ SYMBOL: 3, snpEff ANN gene: 3)",
    )
    score_field: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
        description="VCF INFO field whose value follows the name in brackets, e.g. "
        "'RankScore' (``family:score``, the part after the colon) so the ranked "
        "variant reads 'GENE (14)'; a variant without it keeps the bare name",
    )


class JBrowseDisplaySettings(BaseModel):
    """Default display settings of the genome browser, per kind of track.

    Every field is optional: unset keeps JBrowse's own default. A viewer's
    choice in the tile's display menu wins over these (kept per tile in the
    browser). ``track_labels``, ``sashimi_arcs`` and ``lower_panel`` overlap the
    top-level ``track_labels``, ``show_junctions`` and ``read_pairs_display``;
    setting both to different values is an error.
    """

    model_config = ConfigDict(extra="forbid")

    # View
    center_line: bool | None = Field(default=None, description="Show the centre line")
    gridlines: bool | None = Field(default=None, description="Show the gridlines")
    cytobands: bool | None = Field(default=None, description="Show the cytobands on the ruler")
    track_outlines: bool | None = Field(default=None, description="Outline each track")
    color_by_cds: bool | None = Field(
        default=None, description="Colour gene features by their coding sequence"
    )
    track_labels: Literal["overlapping", "offset", "hidden"] | None = Field(
        default=None, description="Track label placement"
    )

    # Alignments
    color_scheme: (
        Literal[
            "normal",
            "mappingQuality",
            "strand",
            "perBaseQuality",
            "stranded",
            "pairOrientation",
            "insertSize",
            "tag",
            "modifications",
            "methylation",
        ]
        | None
    ) = Field(default=None, description="How reads are coloured")
    color_tag: str | None = Field(
        default=None, description="Read tag that colours the reads (color_scheme: tag)"
    )
    soft_clipping: bool | None = Field(default=None, description="Show soft-clipped bases")
    mismatch_alpha: bool | None = Field(default=None, description="Fade mismatches by base quality")
    read_height: Literal["normal", "compact", "super_compact"] | None = Field(
        default=None, description="Height of a read row"
    )
    hide_small_indels: bool | None = Field(default=None, description="Hide small indels")
    hide_mismatches: bool | None = Field(default=None, description="Hide mismatches")
    lower_panel: Literal["pileup", "arcs", "cloud"] | None = Field(
        default=None, description="What an alignment track draws under its coverage"
    )
    coverage_height: int | None = Field(
        default=None, ge=20, le=2000, description="Height of the coverage track in pixels"
    )
    sashimi_arcs: bool | None = Field(
        default=None, description="Draw splice-junction arcs over the coverage"
    )
    min_arc_score: int | None = Field(
        default=None, ge=0, description="Hide junction arcs supported by fewer reads"
    )

    # Quantitative (wiggle) tracks
    scale: Literal["linear", "log"] | None = Field(default=None, description="Score scale")
    autoscale: Literal["local", "global", "globalsd", "localsd"] | None = Field(
        default=None, description="How the score range is chosen"
    )
    y_scale: Literal["per_track", "shared"] | None = Field(
        default=None,
        description=(
            "``shared`` puts every quantitative track on one y scale (signal "
            "tracks and alignment coverage each on their own), so tracks compare "
            "at equal height; ``per_track`` (JBrowse's default) scales each alone"
        ),
    )
    renderer: Literal["xyplot", "density", "line"] | None = Field(
        default=None, description="How scores are drawn"
    )
    fill: Literal["filled", "line", "emphasis"] | None = Field(
        default=None, description="Fill of an xy plot"
    )
    summary: Literal["min", "max", "avg", "whiskers"] | None = Field(
        default=None, description="Score summary when zoomed out"
    )

    # Feature tracks
    feature_mode: Literal["normal", "compact", "reducedRepresentation", "collapse"] | None = Field(
        default=None, description="Feature display mode"
    )
    feature_labels: bool | None = Field(default=None, description="Show feature names")
    feature_descriptions: bool | None = Field(default=None, description="Show feature descriptions")
    gene_glyph: Literal["all", "longest", "longestCoding"] | None = Field(
        default=None, description="Which transcripts of a gene are drawn"
    )

    # Variant tracks
    variant_row_height: int | None = Field(
        default=None, ge=1, le=50, description="Row height of a multi-sample variant track"
    )
    phased: bool | None = Field(default=None, description="Draw genotypes as phased haplotypes")

    @model_validator(mode="after")
    def validate_color_tag(self) -> "JBrowseDisplaySettings":
        """``color_tag`` names the tag of ``color_scheme: tag``, and only of that."""
        if self.color_scheme == "tag" and not self.color_tag:
            raise ValueError("display.color_scheme 'tag' requires display.color_tag")
        if self.color_tag and self.color_scheme != "tag":
            raise ValueError("display.color_tag is only used with display.color_scheme 'tag'")
        return self


class JBrowseLiteComponent(BaseLiteComponent):
    """Lite JBrowse (genome browser) component for user definition.

    Binds to a ``genomic_tracks`` data collection. Dashboard filters (and link
    resolution) narrow the manifest, and the browser shows the matching tracks;
    clicking a feature (or changing the visible tracks) emits a
    ``jbrowse_selection`` filter on ``selection_column`` back to the dashboard.

    Example YAML:
        - tag: sv-browser
          component_type: jbrowse
          workflow_tag: strandseq
          data_collection_tag: sv_tracks
          location: chr17:45,000,000-47,000,000
          max_tracks: 12
          selection_enabled: true
          selection_column: cell
          show_header: true
          show_overview: false
    """

    component_type: Literal["jbrowse"] = "jbrowse"

    # Reference / navigation
    assembly: str | None = Field(
        default=None,
        description="Assembly preset overriding the data collection's (e.g. 'hg19')",
    )
    location: str | None = Field(
        default=None, description="Initial locus (e.g. 'chr1:1-1,000,000' or a gene name)"
    )
    locus_from: JBrowseLocusSource | list[JBrowseLocusSource] | None = Field(
        default=None,
        description="Where the regions come from: one source or a list of them (several "
        "collections, possibly of several workflows). The first one is the primary source: "
        "it frames the span of the filtered rows' coordinates and carries the mate",
    )
    show_density: bool | None = Field(
        default=None,
        description="The genome-wide density of the regions of locus_from under the header: "
        "unset offers it in the tile's view menu, hidden; true shows it on opening; false "
        "removes it",
    )

    # Track selection
    track_mode: Literal["filtered", "all"] = Field(
        default="filtered",
        description="'filtered': show the tracks matching the dashboard filters; "
        "'all': keep every track loaded (filters only pick what is shown first)",
    )
    max_tracks: int = Field(default=20, ge=1, le=200, description="Maximum tracks shown")
    initial_tracks: int = Field(
        default=5,
        ge=0,
        le=200,
        description="Tracks shown when no filter is active (first rows of the manifest)",
    )
    initial_categories: list[str] = Field(
        default_factory=list,
        description="Track categories (the manifest's category column) shown when no filter "
        "is active, instead of the first `initial_tracks` rows: the tracks of those "
        "categories that belong to the sample of the first such row, so a caller missing "
        "from a run leaves a gap rather than pulling in the next sample's track",
    )
    default_tracks: list[str] = Field(
        default_factory=list,
        description="Track ids always shown (e.g. an annotation track)",
    )
    show_annotation: bool = Field(
        default=True, description="Show the assembly preset's gene annotation track"
    )
    ucsc_tracks: list[str] = Field(
        default_factory=list,
        description="UCSC Genome Browser tracks shown by default, by UCSC track name "
        "(e.g. 'clinvarMain', 'encodeCcreCombined'); resolved through the UCSC API "
        "for the assembly. Tracks backed by a bigBed / bigWig / VCF file only",
    )

    # Cross-filtering (JBrowse → dashboard)
    selection_enabled: bool = Field(
        default=False, description="Emit a filter when a feature or track is picked"
    )
    selection_column: str | None = Field(
        default=None,
        description="Manifest column emitted (defaults to the DC's sample_column)",
    )
    selection_mode: Literal["feature_click", "visible_tracks"] = Field(
        default="feature_click",
        description="'feature_click': the clicked feature's track; "
        "'visible_tracks': every track open in the view",
    )

    # Display
    show_header: bool = Field(default=True, description="Show the navigation header")
    show_overview: bool = Field(
        default=True, description="Show the overview / ruler bar under the header"
    )
    track_labels: Literal["overlapping", "offset", "hidden"] = Field(
        default="offset", description="Track label placement"
    )

    display: JBrowseDisplaySettings | None = Field(
        default=None,
        description="Default display settings per kind of track (colour scheme, read "
        "height, score scale...); a viewer's own choice in the tile menu wins",
    )

    variant_color_by: JBrowseVariantColor | None = Field(
        default=None,
        description="Colour variant tracks by a category of the dashboard's "
        "category_colors (e.g. the snpEff effect); unset = the track colour",
    )
    variant_label_by: JBrowseVariantLabel | None = Field(
        default=None,
        description="Name variant features by a part of an INFO field (e.g. the "
        "gene of VEP's CSQ) instead of the VCF ID; unset = the ID",
    )

    color_by: str | None = Field(
        default=None,
        description="Column of the tracks manifest whose value colours (from the "
        "dashboard's category_colors) and groups the tracks, e.g. the condition",
    )
    color_scale: ColorScale | None = Field(
        default=None,
        description="Colour the tracks along a sequential ramp instead of one hue per "
        "value: ``{column, order_by, scheme}`` over a column of the tracks manifest "
        "(e.g. the timepoint, ordered by its day). Replaces ``color_by``; the "
        "genome view tiles of the dashboard wear the same colours",
    )
    show_junctions: bool = Field(
        default=False,
        description="Draw splice-junction arcs (sashimi) over the coverage of RNA alignment tracks",
    )
    read_pairs_display: Literal["pileup", "arcs", "cloud"] = Field(
        default="pileup",
        description="How DNA alignment tracks open: 'pileup', 'arcs' (read arcs) or "
        "'cloud' (read cloud); the others stay reachable from the track menu",
    )

    # Navigation helpers and linked view (frontend behaviour, read from stored metadata)
    call_stepper: bool = Field(
        default=True,
        description="Show previous / next through the calls of locus_from in the header",
    )
    follow_window: bool = Field(
        default=True,
        description="Follow the genomic window published by the other genome tiles",
    )
    auto_height: bool = Field(
        default=False,
        description="Let the tile's height follow the open tracks (their heights plus the "
        "header) instead of the stored grid height: it grows and shrinks between 3 and 16 "
        "grid rows, and a tile on the same grid row takes the tallest answer given on that "
        "row. A tile the reader has resized by hand keeps their height",
    )
    views: list[Literal["breakpoint", "circular"]] = Field(
        default_factory=list,
        description="Extra views offered from the toolbar: 'breakpoint' (split view of "
        "both sides of a call; needs locus_from.mate) and 'circular' (SVs and fusions)",
    )
    circular_categories: list[str] = Field(
        default_factory=lambda: ["sv"],
        description="Track categories (manifest category column) the circular view shows",
    )

    # Layout placement (same meaning as on a map)
    placement: str = Field(
        default="grid",
        description="Where to render the browser: 'grid' (default, a normal dashboard "
        "tile) or 'floating' (a panel reachable from every tab of the dashboard).",
    )
    floating_initial_state: str = Field(
        default="compact",
        description="How the floating panel presents itself on a viewer's first visit: "
        "'compact' or 'expanded' (a draggable card), 'docked' (pinned below the "
        "filter panel) or 'hidden' (reachable from the header). Their own saved "
        "preference takes over from then on. Ignored when placement='grid'.",
    )

    # Loading limits
    force_load: bool = Field(
        default=False,
        description="Start with force load on: fetch every track even when the region "
        "holds more data than JBrowse's limits (viewers can toggle it)",
    )
    fetch_size_limit_mb: float | None = Field(
        default=None,
        gt=0,
        le=10_000,
        description="Per-track download limit (MB) before JBrowse asks to force load; "
        "unset = JBrowse's default (1 MB, alignments excepted)",
    )

    # Custom configuration
    preset: str | None = Field(
        default=None,
        description="Named config preset (built-in, or from the DC's `presets`)",
    )
    config_overrides: dict[str, Any] = Field(
        default_factory=dict,
        description="Raw JBrowse config deep-merged last: keys 'formats' (per track "
        "format), 'tracks' (by trackId), 'extra_tracks' (full track configs), "
        "'assembly', 'view' and 'configuration'",
    )

    @property
    def primary_locus(self) -> JBrowseLocusSource | None:
        """The primary source of ``locus_from`` (the first of a list), if any."""
        if isinstance(self.locus_from, list):
            return self.locus_from[0]
        return self.locus_from

    @model_validator(mode="after")
    def validate_locus_sources(self) -> "JBrowseLiteComponent":
        """A list of sources is not empty and its source names are unique."""
        if not isinstance(self.locus_from, list):
            return self
        if not self.locus_from:
            raise ValueError("locus_from: a list needs at least one source")
        names = [s.source_name for s in self.locus_from]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(
                f"locus_from: source names must be unique, got {', '.join(dupes)} twice "
                "(set `name` on the sources that share a data_collection_tag)"
            )
        return self

    @model_validator(mode="after")
    def validate_views(self) -> "JBrowseLiteComponent":
        """Check the placement values, and that the breakpoint view has a mate to frame."""
        if self.placement not in MAP_PLACEMENTS:
            valid = ", ".join(MAP_PLACEMENTS)
            raise ValueError(f"Invalid placement '{self.placement}'. Valid values: {valid}")
        if self.floating_initial_state not in FLOATING_PANEL_STATES:
            valid = ", ".join(FLOATING_PANEL_STATES)
            raise ValueError(
                f"Invalid floating_initial_state '{self.floating_initial_state}'. "
                f"Valid values: {valid}"
            )
        primary = self.primary_locus
        if "breakpoint" in self.views and not (primary and primary.mate):
            raise ValueError("views: 'breakpoint' requires locus_from.mate")
        self._check_display_conflicts()
        return self

    def _check_display_conflicts(self) -> None:
        """Reject a ``display`` field that contradicts its top-level equivalent.

        A legacy field still at its default counts as unset, so only an explicit
        different value on both sides is a conflict (the same value is fine).
        """
        if self.display is None:
            return
        pairs = (
            (
                "track_labels",
                self.display.track_labels,
                "track_labels",
                self.track_labels,
                "offset",
            ),
            (
                "sashimi_arcs",
                self.display.sashimi_arcs,
                "show_junctions",
                self.show_junctions,
                False,
            ),
            (
                "lower_panel",
                self.display.lower_panel,
                "read_pairs_display",
                self.read_pairs_display,
                "pileup",
            ),
        )
        for name, shown, legacy_name, legacy, legacy_default in pairs:
            if shown is not None and legacy != legacy_default and shown != legacy:
                raise ValueError(
                    f"display.{name}={shown!r} contradicts {legacy_name}={legacy!r}; "
                    f"set only one (display.{name} wins)"
                )


class MultiQCLiteComponent(BaseLiteComponent):
    """Lite MultiQC component for user definition.

    Both selected_module and selected_plot are required: without them the
    component cannot render a specific plot and the YAML would be ambiguous.
    At runtime the Dash model allows None (auto-selects), but in user-defined
    YAML the choice must be explicit.

    Example YAML:
        - tag: fastqc-quality
          component_type: multiqc
          workflow_tag: python/nf_workflow
          data_collection_tag: multiqc_report
          selected_module: fastqc
          selected_plot: per_base_sequence_quality
    """

    component_type: Literal["multiqc"] = "multiqc"

    selected_module: str = Field(..., description="MultiQC module to display (e.g. 'fastqc')")
    selected_plot: str = Field(
        ..., description="Plot within the module (e.g. 'per_base_sequence_quality')"
    )


class MapLiteComponent(BaseLiteComponent):
    """Lite map component for user definition.

    Supports scatter_map, density_map, and choropleth_map visualizations
    using Plotly Express tile-based map functions (no API key required),
    plus choropleth_country: a world map from a column of country codes or
    names, drawn with Plotly's own country geometry (no GeoJSON, no tiles).

    Example YAML:
        - tag: sample-locations
          component_type: map
          workflow_tag: nfcore/ampliseq
          data_collection_tag: sample_metadata
          lat_column: latitude
          lon_column: longitude
          color_column: biome
          size_column: read_count
          hover_columns: [sample_id, collection_date, depth_m]
          map_style: carto-positron
          selection_enabled: true
          selection_column: sample_id
    """

    component_type: Literal["map"] = "map"

    # Map type
    map_type: str = Field(
        default="scatter_map",
        description="Map visualization type (scatter_map, density_map, choropleth_map, "
        "choropleth_country)",
    )

    # Column mappings (required for scatter_map and density_map, not for choropleth_map)
    lat_column: str | None = Field(default=None, description="Column containing latitude values")
    lon_column: str | None = Field(default=None, description="Column containing longitude values")

    # Optional column mappings
    color_column: str | None = Field(default=None, description="Column for marker color encoding")
    size_column: str | None = Field(default=None, description="Column for marker size encoding")
    hover_columns: list[str] = Field(
        default_factory=list, description="Columns to show on hover tooltip"
    )
    text_column: str | None = Field(default=None, description="Column for marker text labels")

    # Map styling
    map_style: str = Field(
        default="carto-positron",
        description="Tile style (open-street-map, carto-positron, carto-darkmatter)",
    )
    default_zoom: int | None = Field(
        default=None, description="Fixed zoom level (auto-computed if not set)"
    )
    default_center: dict[str, float] | None = Field(
        default=None, description="Fixed center as {lat: float, lon: float}"
    )
    opacity: float = Field(default=1.0, description="Marker opacity (0.0 to 1.0)")
    size_max: int = Field(default=15, description="Maximum marker size in pixels")

    # Density map specific
    z_column: str | None = Field(default=None, description="Weight column for density_map")
    radius: int | None = Field(default=None, description="Smoothing radius for density_map")

    # Choropleth map specific
    locations_column: str | None = Field(
        default=None,
        description="Column matching GeoJSON feature IDs (choropleth_map), or holding "
        "country codes / names (choropleth_country)",
    )
    location_mode: str = Field(
        default="iso3",
        description="choropleth_country only: how locations_column is written "
        "(iso3, iso2, country_names). Values that match no country are listed on the "
        "tile rather than silently dropped.",
    )
    geo_scope: str = Field(
        default="world",
        description="choropleth_country only: the region the map frames (world, europe, "
        "africa, asia, north america, south america). Countries outside it are not drawn.",
    )
    geo_projection: str = Field(
        default="auto",
        description="choropleth_country only: the map projection (auto, robinson, "
        "natural earth, equal earth, mercator). auto is Robinson for the world and the "
        "region's own projection (Lambert conic for Europe, Mercator elsewhere) otherwise.",
    )
    featureidkey: str = Field(
        default="id", description="Property path in GeoJSON features to match locations"
    )
    geojson_data: dict[str, Any] | None = Field(
        default=None, description="Inline GeoJSON FeatureCollection dict"
    )
    geojson_url: str | None = Field(
        default=None,
        description="URL to a GeoJSON file (alternative to inline geojson_data)",
    )
    geojson_dc_id: str | None = Field(
        default=None,
        description="Data collection ID for a GeoJSON DC (alternative to geojson_data/geojson_url)",
    )
    geojson_dc_tag: str | None = Field(
        default=None,
        description="Human-readable tag for GeoJSON DC (resolved to geojson_dc_id during import)",
    )
    choropleth_aggregation: str | None = Field(
        default=None,
        description="Aggregation function for choropleth (count, sum, mean, min, max, mode). "
        "Groups data by locations_column and aggregates color_column; 'mode' keeps each "
        "location's most frequent value and colours the map by category.",
    )
    color_continuous_scale: str | None = Field(
        default=None,
        description="Named Plotly color scale (e.g., 'Viridis'), or 'theme_sequential' / "
        "'theme_diverging' for the dashboard palette's own ramps. Unset: the palette's "
        "sequential ramp on a country map, Plotly's default elsewhere.",
    )
    value_format: str | None = Field(
        default=None,
        description="choropleth_country only: d3 number format of the value on the colour "
        "bar and in the tooltip (e.g. '.0%', ',.0f', '~s').",
    )
    range_color: list[float] | None = Field(
        default=None, description="[min, max] for continuous color scale"
    )

    # Selection filtering
    selection_enabled: bool = Field(
        default=False, description="Enable click/lasso selection filtering"
    )
    selection_column: str | None = Field(
        default=None, description="Column to extract from selected points"
    )

    # Display title
    title: str | None = Field(default=None, description="Title displayed above the map")

    # Layout placement
    placement: str = Field(
        default="grid",
        description="Where to render this map: 'grid' (default — a normal dashboard "
        "tile) or 'floating' (a collapsible panel reachable from every tab of the "
        "dashboard).",
    )
    floating_initial_state: str = Field(
        default="compact",
        description="How that panel presents itself on a viewer's first visit: "
        "'compact' or 'expanded' (a draggable card), 'docked' (pinned below the "
        "filter panel) or 'hidden' (reachable from the header). Their own saved "
        "preference takes over from then on. Ignored when placement='grid'.",
    )

    # Pass-through kwargs for extra Plotly Express parameters
    dict_kwargs: dict[str, Any] = Field(
        default_factory=dict,
        description="Additional parameters passed to Plotly Express map function",
    )

    @model_validator(mode="after")
    def validate_map_constraints(self) -> "MapLiteComponent":
        """Validate map-specific cross-field constraints."""
        if self.map_type not in MAP_TYPES:
            valid = ", ".join(MAP_TYPES)
            raise ValueError(f"Invalid map_type '{self.map_type}'. Valid values: {valid}")

        if self.map_style not in MAP_STYLES:
            valid = ", ".join(MAP_STYLES)
            raise ValueError(f"Invalid map_style '{self.map_style}'. Valid values: {valid}")

        if self.placement not in MAP_PLACEMENTS:
            valid = ", ".join(MAP_PLACEMENTS)
            raise ValueError(f"Invalid placement '{self.placement}'. Valid values: {valid}")

        if self.floating_initial_state not in FLOATING_PANEL_STATES:
            valid = ", ".join(FLOATING_PANEL_STATES)
            raise ValueError(
                f"Invalid floating_initial_state '{self.floating_initial_state}'. "
                f"Valid values: {valid}"
            )

        if self.selection_enabled and not self.selection_column:
            raise ValueError("selection_column is required when selection_enabled=True")

        # scatter_map / density_map require lat/lon columns
        if self.map_type in ("scatter_map", "density_map"):
            if not self.lat_column:
                raise ValueError(
                    "lat_column is required when map_type is scatter_map or density_map"
                )
            if not self.lon_column:
                raise ValueError(
                    "lon_column is required when map_type is scatter_map or density_map"
                )

        if self.map_type == "density_map" and not self.z_column:
            raise ValueError("z_column is required when map_type='density_map'")

        # choropleth_country: country codes or names; Plotly ships the geometry,
        # so no GeoJSON and no lat/lon. color_column is optional (rows are
        # counted per country without one).
        if self.map_type == "choropleth_country":
            if not self.locations_column:
                raise ValueError("locations_column is required when map_type='choropleth_country'")
            if self.location_mode not in MAP_LOCATION_MODES:
                valid = ", ".join(MAP_LOCATION_MODES)
                raise ValueError(
                    f"Invalid location_mode '{self.location_mode}'. Valid values: {valid}"
                )
            if self.geo_scope not in MAP_GEO_SCOPES:
                valid = ", ".join(MAP_GEO_SCOPES)
                raise ValueError(f"Invalid geo_scope '{self.geo_scope}'. Valid values: {valid}")
            if self.geo_projection not in MAP_GEO_PROJECTIONS:
                valid = ", ".join(MAP_GEO_PROJECTIONS)
                raise ValueError(
                    f"Invalid geo_projection '{self.geo_projection}'. Valid values: {valid}"
                )
            if self.selection_enabled:
                raise ValueError(
                    "selection_enabled is not supported for choropleth_country "
                    "(Plotly does not support lasso/click selection on choropleth traces)"
                )
            if self.choropleth_aggregation not in (None, "count") and not self.color_column:
                raise ValueError(
                    f"color_column is required when choropleth_aggregation="
                    f"'{self.choropleth_aggregation}' (only 'count' needs no value column)"
                )

        # choropleth_map requires locations_column, geojson source, color_column
        if self.map_type == "choropleth_map":
            if not self.locations_column:
                raise ValueError("locations_column is required when map_type='choropleth_map'")
            if not self.geojson_data and not self.geojson_url and not self.geojson_dc_id:
                raise ValueError(
                    "geojson_data, geojson_url, or geojson_dc_id is required "
                    "when map_type='choropleth_map'"
                )
            if not self.color_column:
                raise ValueError("color_column is required when map_type='choropleth_map'")
            if self.selection_enabled:
                raise ValueError(
                    "selection_enabled is not supported for choropleth_map "
                    "(Plotly does not support lasso/click selection on choropleth traces)"
                )

        if self.choropleth_aggregation and self.choropleth_aggregation not in MAP_AGGREGATIONS:
            raise ValueError(
                f"Invalid choropleth_aggregation '{self.choropleth_aggregation}'. "
                f"Valid values: {', '.join(MAP_AGGREGATIONS)}"
            )

        if self.range_color is not None and len(self.range_color) != 2:
            raise ValueError("range_color must have exactly 2 elements [min, max]")

        if self.default_center is not None:
            if "lat" not in self.default_center or "lon" not in self.default_center:
                raise ValueError("default_center must have 'lat' and 'lon' keys")

        return self


# Lazy import so advanced_viz can depend on lite.BaseLiteComponent without
# a circular import; the union itself is fine to reference after definition.
from depictio.models.components.advanced_viz.component import (  # noqa: E402
    AdvancedVizLiteComponent,
)

# Union type for any lite component
LiteComponent = (
    FigureLiteComponent
    | CardLiteComponent
    | InteractiveLiteComponent
    | TableLiteComponent
    | TextLiteComponent
    | HighlightLiteComponent
    | ImageLiteComponent
    | JBrowseLiteComponent
    | MultiQCLiteComponent
    | MapLiteComponent
    | AdvancedVizLiteComponent
)
