"""
Shared domain constants for component validation.

Extracted from dash modules so the model layer can validate enum-like fields
without importing Dash/DMC dependencies (which would cause circular imports).

Sources:
    - VISU_TYPES: depictio/api/v1/services/figure/definitions.py (ALLOWED_VISUALIZATIONS)
    - INTERACTIVE_COMPATIBILITY: dash/modules/interactive_component/utils.py (agg_functions dict)
    - AGGREGATION_COMPATIBILITY: dash/modules/card_component/utils.py (agg_functions dict)
"""

# ---------------------------------------------------------------------------
# Valid column data types
# ---------------------------------------------------------------------------

COLUMN_TYPES: tuple[str, ...] = (
    "int64",
    "float64",
    "bool",
    "datetime",
    "timedelta",
    "category",
    "object",
)

# ---------------------------------------------------------------------------
# Valid figure visualization types
# ---------------------------------------------------------------------------

#: What a UI-mode figure may declare. Mirrors ``ALLOWED_VISUALIZATIONS`` in
#: ``depictio/api/v1/services/figure/definitions.py`` (the curated set the
#: builder dropdown is populated from at runtime) plus ``heatmap``, which the
#: builder renders through the complex-heatmap path rather than as a Plotly
#: Express constructor and is therefore absent from that set.
#:
#: Duplicated rather than imported because the model layer is shared with the
#: CLI and must not pull in the API package. It drifted once: this list stayed
#: on the types a since-deleted Dash module offered while the registry grew, so
#: every YAML dashboard declaring a strip or an ECDF was rejected for a chart
#: the UI would happily build. `test_visu_types_match_registry` fails if the two
#: lists part ways again.
#:
#: Keep in step with ``ChartType`` in components/types.py too: both describe the
#: same figure component, and a value in one and not the other is a figure that
#: validates in one layer and is rejected in the next.
VISU_TYPES: tuple[str, ...] = (
    "scatter",
    "line",
    "bar",
    "box",
    "violin",
    "histogram",
    "ecdf",
    "strip",
    "area",
    "funnel",
    "density_heatmap",
    "density_contour",
    "sunburst",
    "treemap",
    "heatmap",
)

# ---------------------------------------------------------------------------
# Series a UI-mode figure draws beyond the single px call (#1522)
# ---------------------------------------------------------------------------

#: Visualisations whose ``y`` may name several columns: Plotly Express' wide
#: form, one series per column. Everywhere else ``y`` is one column.
MULTI_Y_VISU_TYPES: frozenset[str] = frozenset({"line", "scatter", "bar", "area"})

#: Visualisations that may draw a second series on a right-hand y axis.
SECONDARY_AXIS_VISU_TYPES: frozenset[str] = frozenset({"bar", "line", "scatter"})

#: ``dict_kwargs`` keys of that series. Not Plotly Express parameters: the
#: figure builder pops them before the px call and adds the trace itself.
SECONDARY_AXIS_PARAMS: tuple[str, ...] = ("y2", "y2_type", "y2_agg")

#: How the secondary series is drawn.
SECONDARY_AXIS_TYPES: tuple[str, ...] = ("line", "scatter", "bar")

#: How the secondary series reduces the rows sharing an x value. Unset draws
#: the rows as they are, except a bar, which sums them as a px bar does.
SECONDARY_AXIS_AGGREGATIONS: tuple[str, ...] = ("sum", "mean", "median", "min", "max", "count")

#: Hierarchical charts: ``path`` lists their levels, outermost first.
HIERARCHY_VISU_TYPES: frozenset[str] = frozenset({"sunburst", "treemap"})

# ---------------------------------------------------------------------------
# Interactive component type × column_type compatibility
# column_type → list of valid interactive_component_type values
# ---------------------------------------------------------------------------

INTERACTIVE_COMPATIBILITY: dict[str, list[str]] = {
    "int64": ["Slider", "RangeSlider"],
    "float64": ["Slider", "RangeSlider"],
    # "bool": ["Checkbox", "Switch"],  # Not yet implemented in frontend
    "bool": [],
    "datetime": ["DateRangePicker", "Timeline"],
    "timedelta": [],  # No interactive component supported for timedelta
    "category": ["Select", "MultiSelect", "SegmentedControl"],
    "object": ["Select", "MultiSelect", "SegmentedControl", "TextInput"],
}

# Match modes of a TextInput: a regular expression (default) or literal text.
TEXT_MATCH_MODES: tuple[str, ...] = ("regex", "contains")

# ---------------------------------------------------------------------------
# Interactive component placement options
# ---------------------------------------------------------------------------

INTERACTIVE_PLACEMENTS: tuple[str, ...] = ("left", "top")

# Interactive component types that may opt into the top panel.
TOP_PANEL_INTERACTIVE_TYPES: tuple[str, ...] = ("Timeline", "SegmentedControl")

# Valid timescales for the Timeline interactive component.
TIMELINE_TIMESCALES: tuple[str, ...] = ("year", "month", "day", "hour", "minute")

# Maximum number of interactive components that may share the same `group`.
# The cap guards against a group card so tall it defeats the point of grouping.
# It was 3 when a group was an always-expanded stack; groups are collapsible and
# render their members compact now, so a taller card stays usable.
MAX_INTERACTIVE_GROUP_SIZE: int = 6

# ---------------------------------------------------------------------------
# Valid map types and styles
# ---------------------------------------------------------------------------

MAP_TYPES: tuple[str, ...] = (
    "scatter_map",
    "density_map",
    "choropleth_map",
    "choropleth_country",
)

# How a country-level map reads its locations column (``choropleth_country``):
# ISO 3166-1 alpha-3 or alpha-2 codes, or English country names.
MAP_LOCATION_MODES: tuple[str, ...] = ("iso3", "iso2", "country_names")

# The region a country-level map frames (``geo_scope``). Every one draws on the
# same world outline; the scope only sets the projection and the window.
MAP_GEO_SCOPES: tuple[str, ...] = (
    "world",
    "europe",
    "africa",
    "asia",
    "north america",
    "south america",
)

# How a country-level map projects its frame (``geo_projection``). ``auto`` is
# Robinson for the world and each region's own projection otherwise.
MAP_GEO_PROJECTIONS: tuple[str, ...] = (
    "auto",
    "robinson",
    "natural earth",
    "equal earth",
    "mercator",
)

# How the rows of one location are combined on a choropleth. ``mode`` (the most
# frequent value) is the qualitative one: it colours a region by a category.
MAP_AGGREGATIONS: tuple[str, ...] = ("count", "sum", "mean", "min", "max", "mode")

MAP_STYLES: tuple[str, ...] = (
    "open-street-map",
    "carto-positron",
    "carto-darkmatter",
)

# Where a map renders: as a normal dashboard tile, or lifted out of the grid
# into the panel that is available from every tab of the dashboard family.
MAP_PLACEMENTS: tuple[str, ...] = ("grid", "floating")

# How that panel presents itself on a viewer's first visit. 'compact' and
# 'expanded' are the two sizes; as a draggable card they are its footprint, and
# 'docked' pins it below the dashboard's filter panel where they are its height.
# The viewer's own saved preference takes over from then on.
FLOATING_PANEL_STATES: tuple[str, ...] = ("compact", "expanded", "docked", "hidden")

# The advanced visualisation kinds that may leave the grid for a floating panel.
# A protein structure is the one case so far: it earns its place beside a
# dashboard you browse, where a table or a plot would not. Kept to a tuple so
# widening it later is one line here plus the matching set in the React core
# (`FLOATING_VIZ_KINDS`, components/mapPanel/panelKinds.ts); `placement`
# validation, the cross-tab endpoint and the grid exclusion all read it.
FLOATING_ADVANCED_VIZ_KINDS: tuple[str, ...] = ("molecule_3d",)

# ---------------------------------------------------------------------------
# Card aggregation × column_type compatibility
# column_type → list of valid aggregation names
# ---------------------------------------------------------------------------

AGGREGATION_COMPATIBILITY: dict[str, list[str]] = {
    "int64": [
        "count",
        "nunique",
        "sum",
        "average",
        "median",
        "min",
        "max",
        "range",
        "variance",
        "std_dev",
        "skewness",
        "kurtosis",
        # Quantiles are well defined on integers, the builder has always offered
        # this option, and the precompute step already records it — the omission
        # here was the outlier, and it rejected cards the UI could produce.
        "percentile",
        "q1",
        "q3",
        "box_plot_stats",
    ],
    "float64": [
        "count",
        "nunique",
        "sum",
        "average",
        "median",
        "min",
        "max",
        "range",
        "variance",
        "std_dev",
        "percentile",
        "q1",
        "q3",
        "box_plot_stats",
        "skewness",
        "kurtosis",
    ],
    "bool": ["count", "sum", "min", "max"],
    "datetime": ["count", "min", "max"],
    "timedelta": ["count", "sum", "min", "max"],
    "category": ["count", "mode"],
    "object": ["count", "mode", "nunique"],
}
