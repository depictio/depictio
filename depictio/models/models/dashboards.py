"""
Dashboard Models.

Provides DashboardDataLite (minimal format for YAML/API) and
DashboardData (full model with MongoDB/auth fields).

Architecture:
    DashboardData (MongoDB full)
        ↓ to_lite()
    DashboardDataLite (YAML - user-friendly)
        ↓ to_full()
    DashboardData (MongoDB full)

Component Architecture:
    FigureLiteComponent (user-definable, YAML)
        ↓ inherits
    FigureComponent (adds runtime fields)
"""

import re
from pathlib import Path
from typing import Any, ClassVar, Literal, Optional, get_args

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)

from depictio.models.components.advanced_viz.component import AdvancedVizLiteComponent
from depictio.models.components.lite import (
    CardLiteComponent,
    FigureLiteComponent,
    HighlightLiteComponent,
    ImageLiteComponent,
    InteractiveLiteComponent,
    JBrowseLiteComponent,
    LiteComponent,
    MapLiteComponent,
    MultiQCLiteComponent,
    TableLiteComponent,
    TextLiteComponent,
    index_from_tag,
)
from depictio.models.components.types import CardVariant, FigureStyle
from depictio.models.logging import logger
from depictio.models.models.base import MongoModel, PyObjectId, convert_objectid_to_str
from depictio.models.models.branding import BrandTheme
from depictio.models.models.templates import DashboardTemplateOrigin
from depictio.models.models.users import Permission

# JBrowse component fields carried between the lite (YAML) and full (stored)
# forms, with the lite model's defaults so YAML export stays minimal.
_JBROWSE_FIELDS: tuple[str, ...] = (
    "assembly",
    "location",
    "locus_from",
    "show_density",
    "track_mode",
    "max_tracks",
    "initial_tracks",
    "initial_categories",
    "default_tracks",
    "show_annotation",
    "ucsc_tracks",
    "selection_enabled",
    "selection_column",
    "selection_mode",
    "show_header",
    "show_overview",
    "track_labels",
    "display",
    "variant_color_by",
    "variant_label_by",
    "color_by",
    "color_scale",
    "show_junctions",
    "read_pairs_display",
    "call_stepper",
    "follow_window",
    "auto_height",
    "views",
    "circular_categories",
    "force_load",
    "fetch_size_limit_mb",
    "preset",
    "config_overrides",
)


def _without_nulls(value: Any) -> Any:
    """``value`` (a dict, possibly nested) without its null entries."""
    if isinstance(value, dict):
        return {k: _without_nulls(v) for k, v in value.items() if v is not None}
    return value


_JBROWSE_DEFAULTS: dict[str, Any] = {
    f: JBrowseLiteComponent.model_fields[f].get_default(call_default_factory=True)
    for f in _JBROWSE_FIELDS
}


class LayoutItem(BaseModel):
    """Layout item for grid positioning.

    Represents a component's position and size in the react-grid-layout system.
    """

    i: str = Field(description="Component index/identifier (e.g., 'box-uuid')")
    x: int = Field(default=0, description="X position in grid units")
    y: int = Field(default=0, description="Y position in grid units")
    w: int = Field(default=6, description="Width in grid units")
    h: int = Field(default=4, description="Height in grid units")

    # Additional layout options
    static: bool = Field(default=False, description="Whether the item is fixed/not draggable")
    resizeHandles: list[str] | None = Field(
        default=None, description="Resize handles (e.g., ['se', 's', 'e', 'sw', 'w'])"
    )

    model_config = ConfigDict(extra="allow")


# ============================================================================
# Validation helpers
# ============================================================================

_VALUE_ERROR_PREFIX = re.compile(r"^Value error,\s*")

# `placement` means something different per component type and so defaults
# differently: an interactive control lives in the left filter panel, a map or an
# advanced viz is a normal grid tile. Kept in step with the `placement` fields on
# `InteractiveLiteComponent` / `MapLiteComponent` / `AdvancedVizLiteComponent`.
# Types absent here carry no placement at all, so nothing is ever skipped for them.
_DEFAULT_PLACEMENT: dict[str, str] = {
    "interactive": "left",
    "map": "grid",
    "advanced_viz": "grid",
    "jbrowse": "grid",
}


def _strip_value_error_prefix(msg: str) -> str:
    """Remove Pydantic v2's 'Value error, ' prefix from a message."""
    return _VALUE_ERROR_PREFIX.sub("", msg)


def _parse_component_lines(raw_msg: str) -> list[dict[str, Any]]:
    """Parse '[tag] loc: msg' lines from validate_components_domain output.

    Each line has format: [component_tag] field_location: error message
    Returns a list of structured error dicts with type, tag, loc, and msg.
    """
    clean = _strip_value_error_prefix(raw_msg)
    result: list[dict[str, Any]] = []
    for line in clean.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"\[([^\]]+)\]\s*([^:]*?):\s*(.*)", line)
        if m:
            result.append(
                {
                    "type": "component_error",
                    "tag": m.group(1),
                    "loc": m.group(2).strip() or None,
                    "msg": _strip_value_error_prefix(m.group(3).strip()),
                }
            )
    return result


# ============================================================================
# DashboardDataLite - User-friendly YAML format
# ============================================================================


# A figure's look and card header (see FigureLiteComponent), carried through
# import and export as they are.
FIGURE_DISPLAY_FIELDS: tuple[str, ...] = (
    "figure_style",
    "subtitle",
    "icon_name",
    "icon_color",
    "hide_legend",
    "link",
    "caption",
)

# The fields of a card's secondary strip (see CardLiteComponent), each with the
# default the export leaves out.
_CARD_SECONDARY_DEFAULTS: dict[str, Any] = {
    "secondary_layout": "vertical",
    "breakdown_col": None,
    "top_n_count": 3,
    "coverage_max": None,
    "trend_col": None,
    "threshold_value": None,
    "threshold_direction": "min",
    "threshold_warn": None,
    "attrition_cols": [],
}

# An advanced visualisation's own display keys, beside the figure ones.
ADVANCED_VIZ_DISPLAY_FIELDS: tuple[str, ...] = (*FIGURE_DISPLAY_FIELDS, "controls_placement")

# Where a highlight's figure lives (see HighlightLiteComponent).
HIGHLIGHT_SOURCE_FIELDS: tuple[str, ...] = (
    "source_tab",
    "source_dashboard_id",
    "source_component",
)

# Component types bound to no data collection of their own: neither export nor
# import gives them a workflow or a collection.
UNBOUND_COMPONENT_TYPES: frozenset[str] = frozenset({"text", "highlight"})

# The `category_colors` key standing for "every value not pinned", always with
# the value `auto`. Only YAML and the import see it: the import replaces it by
# real colours, and `strip_auto_category_colors` drops any it did not resolve.
AUTO_CATEGORY_KEY = "*"

# `auto`, or `auto:<column>`: the values ranked by the sum of that numeric
# column first. A column with more values than the palette has slots (phyla,
# genera) then colours its largest and leaves the tail to the figures' Other,
# where a plain `auto` colours none of them.
_AUTO_CATEGORY_SPEC = re.compile(r"auto(?::(?P<rank_by>[^\s:]+))?")


def parse_auto_category_spec(spec: Any) -> tuple[bool, str | None]:
    """Whether `spec` asks the import for colours, and the column ranking the values."""
    match = _AUTO_CATEGORY_SPEC.fullmatch(spec) if isinstance(spec, str) else None
    return (match is not None, match.group("rank_by") if match else None)


def strip_auto_category_colors(category_colors: Any) -> Any:
    """`category_colors` without the `"*": "auto"` entries an import left unresolved.

    A column left with no colour at all is dropped. Anything that is not a
    column map is returned as it is, for the model to accept or refuse.
    """
    if not isinstance(category_colors, dict):
        return category_colors
    out: dict[str, Any] = {}
    for column, mapping in category_colors.items():
        if parse_auto_category_spec(mapping)[0]:
            continue
        if isinstance(mapping, dict):
            mapping = {k: v for k, v in mapping.items() if k != AUTO_CATEGORY_KEY}
            if not mapping:
                continue
        out[column] = mapping
    return out or None


# What a text tile's live value carries only once imported (see `TextValueRuntimeSpec`).
_TEXT_VALUE_RUNTIME_FIELDS: frozenset[str] = frozenset({"dc_id", "wf_id"})


def exportable_text_values(values: Any) -> dict[str, dict[str, Any]] | None:
    """A text tile's `values` as YAML writes them: unset fields and resolved ids left out.

    Takes the stored dicts or the parsed specs alike.
    """
    if not isinstance(values, dict):
        return None
    out: dict[str, dict[str, Any]] = {}
    for name, spec in values.items():
        raw = spec.model_dump() if isinstance(spec, BaseModel) else spec
        if not isinstance(raw, dict):
            continue
        out[str(name)] = {
            k: v for k, v in raw.items() if v is not None and k not in _TEXT_VALUE_RUNTIME_FIELDS
        }
    return out or None


def _banner_facts_payload(facts: Any) -> list[dict[str, Any]]:
    """An interactive component's `banner_facts` as stored: dicts, unset `format` left out.

    Takes the parsed specs or the stored dicts alike, so the same call serves both
    directions of the lite/full conversion.
    """
    out: list[dict[str, Any]] = []
    for fact in facts or []:
        raw = fact.model_dump() if isinstance(fact, BaseModel) else fact
        if isinstance(raw, dict):
            out.append({k: v for k, v in raw.items() if v is not None})
    return out


def _option_cards_payload(cards: Any) -> dict[str, dict[str, Any]]:
    """A SegmentedControl's `option_cards` as stored: dicts, unset fields left out.

    Takes the parsed specs or the stored dicts alike, like `_banner_facts_payload`.
    """
    out: dict[str, dict[str, Any]] = {}
    for value, card in (cards or {}).items():
        raw = card.model_dump() if isinstance(card, BaseModel) else card
        if isinstance(raw, dict):
            out[str(value)] = {k: v for k, v in raw.items() if v is not None}
    return out


class FilterSectionSpec(BaseModel):
    """Presentation of one left-panel filter section, or one grid section.

    Only needed to override a section's defaults. A section named by a
    component's ``section`` field but absent from ``filter_sections`` still
    renders — expanded, no icon — and sorts after the declared ones.

    Example YAML:
        filter_sections:
          - name: Sample
            icon: mdi:test-tube
            color: teal
          - name: Quality
            icon: mdi:check-decagram
            collapsed: true

    Filters can also sit on the dashboard itself, as a compact bar, in two
    ways. Both take the interactive components whose ``section`` names the grid
    section, and those leave the left filter panel:

    - ``display: strip`` draws the grid section as a filter bar. Its filters
      join the tab's filters, like the panel's: they narrow every component on
      the tab whose data has the column (directly or through a link).
    - ``filter_bar: true`` gives a grid section of tiles a bar of its own, under
      its heading. Its filters narrow that section's tiles only; the rest of the
      tab, the filter panel and the other tabs ignore them.

    ``visible_filters`` caps how many filters a bar shows before a "More
    filters" toggle (unset: 2 on a section's own bar, all on a filter bar)::

        grid_sections:
          - name: Key figures
            filter_bar: true
            visible_filters: 2
        components:
          - tag: city
            component_type: interactive
            section: Key figures   # drawn in that section's bar, filters it only
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., description="Section name, matched against a component's `section`")
    icon: str | None = Field(default=None, description="Iconify id shown in the section header")
    color: str | None = Field(
        default=None,
        description="Mantine palette name (e.g. 'teal') tinting the section's icon and badge. "
        "Left unset the header renders neutral. Not validated against the palette: an "
        "unknown name falls back to the theme default rather than failing the import.",
    )
    description: str | None = Field(
        default=None, description="Short hint rendered under the section header"
    )
    collapsed: bool = Field(
        default=False,
        description="Start the section collapsed. Defaults to expanded so no filter is "
        "hidden on first visit.",
    )
    persistent: bool = Field(
        default=False,
        description="Render this section on every tab of the dashboard family. Grid "
        "sections appear read-only alongside each sibling tab's own content; filter "
        "sections' controls appear in every tab's filter panel and their values "
        "survive tab switches. No effect on single-tab dashboards.",
    )
    pin: Literal["top", "bottom"] = Field(
        default="top",
        description="Where a persistent section sits relative to the tab's other "
        "sections: 'top' before them, 'bottom' after. Applied on every tab of the "
        "family, the owning one included, so the section keeps the same place "
        "wherever the viewer lands. 'bottom' is what a reference block (a raw-data "
        "table, a legend) usually wants: present everywhere without preceding the "
        "tab's own introduction. Ignored unless `persistent` is set.",
    )
    appearance: Literal["box", "plain"] = Field(
        default="box",
        description="`box` (default): a bordered, foldable section with a header bar. "
        "`plain`: a light heading over the tiles, always open, no frame -- for a "
        "landing page whose tiles carry their own cards. Grid sections only.",
    )
    exclude_tabs: list[str] | None = Field(
        default=None,
        description="Tabs (by displayed name, the owning tab included) a persistent "
        "section is not shown on. A landing tab that already summarises the sample "
        "sheet does not need it pinned under its own key figures. Ignored unless "
        "`persistent` is set.",
    )
    card_variant: CardVariant | None = Field(
        default=None,
        description="The style every card in this section is drawn in, unless the card "
        "sets its own `variant`: one setting turns a row of key figures into headline "
        "(or compact, or minimal) cards, and a card added to the section later "
        "matches them without being told. Unset leaves each card to its own `variant`. "
        "Grid sections only.",
    )
    display: Literal["grid", "strip", "linked"] | None = Field(
        default=None,
        description="How a grid section lays out its members. Unset or `grid`: one tile "
        "each on the dashboard grid. `strip`: a filter bar -- the interactive "
        "components naming this section leave the left filter panel and render as one "
        "compact row of controls (label, chips or a thin slider, dividers between), "
        "ignoring their grid coordinates. Their values filter the whole tab, as the "
        "panel's do. Any non-interactive members still render as tiles below the bar. "
        "`linked`: holds the section's tiles within one screen height so linked "
        "views stay side by side (grid sections of tiles only). `linked` falls "
        "back to a normal stacked section on narrow screens. Grid sections only.",
    )
    filter_bar: bool | None = Field(
        default=None,
        description="Give this grid section a filter bar of its own: the interactive "
        "components naming it leave the left filter panel and render as one compact row "
        "under the section's heading, and their values narrow only this section's tiles "
        "(cards, figures, tables, maps). The rest of the tab and the other tabs ignore "
        "them. Ignored on a `display: strip` section and in `filter_sections`.",
    )
    visible_filters: int | None = Field(
        default=None,
        ge=1,
        description="How many filters a bar shows before a 'More filters' toggle, which "
        "unfolds the rest in place. Unset: 2 on a section's own bar (`filter_bar`), "
        "every filter on a `display: strip` bar. Bars only.",
    )
    figure_style: FigureStyle | None = Field(
        default=None,
        description="The style every figure in this section is drawn in, unless the "
        "figure sets its own `figure_style`: `minimal` gives a row of figures the "
        "landing-page look (title and icon in the card header, faint grid, legend under "
        "the plot). Unset leaves each figure to its own style. Grid sections only.",
    )


class AISectionRationale(BaseModel):
    """Why the planner gave a generated dashboard one of its sections."""

    model_config = ConfigDict(extra="forbid")

    name: str
    kind: Literal["filter", "grid"] = "grid"
    rationale: str = ""


class AIComponentCheck(BaseModel):
    """One gate's verdict on one generated tile.

    Mirrors `ComponentCheck` in the AI package's `schemas.py`, kept as its own
    model here because `AIGenerationInfo` is `extra="forbid"` and the AI
    package is not importable from `depictio/models/`. `layer` and `status`
    are plain strings rather than literals so a draft stamped by a newer
    server still loads on an older one: a gate this build has never heard of
    is something to show, not something to reject the whole dashboard over.
    """

    model_config = ConfigDict(extra="forbid")

    layer: str
    status: str
    detail: str = ""


class AIComponentChecks(BaseModel):
    """The gates one generated tile went through, and what a repair corrected."""

    model_config = ConfigDict(extra="forbid")

    tag: str
    attempts: int = 1
    repair: str = ""
    checks: list[AIComponentCheck] = Field(default_factory=list)


class AIGenerationInfo(BaseModel):
    """Provenance of a dashboard drafted by the AI generator.

    Stamped once by the generation route, flipped to ``promoted`` by the
    promote route, and never writable through the editor's autosave. Absent
    (``None``) on every hand-made dashboard, so it is not part of the YAML
    surface (``DashboardDataLite``) either.

    `reviewed` and `dropped` back the review pass over a draft: which tiles
    the user has accepted (or regenerated and kept) and which planned tiles
    never made it into the draft. `sections` carries the planner's reason for
    each section it laid out, which the draft itself never shows, and `checks`
    which validation gates each tile actually passed, so a reviewer can tell a
    tile that cleared every gate from one that was kept unchecked. All four
    default to empty, so a draft stamped before they existed still loads.
    """

    model_config = ConfigDict(extra="forbid")

    status: Literal["draft", "promoted"] = "draft"
    model: str = Field(..., description="Id of the LLM that produced the draft")
    prompt: str = Field(default="", description="User intent the draft was generated from")
    generated_at: str = Field(..., description="ISO 8601 timestamp of the generation")
    run_id: str = Field(..., description="Id of the generation run record")
    warnings: list[str] = Field(
        default_factory=list, description="Non-fatal issues raised while generating"
    )
    reviewed: list[str] = Field(
        default_factory=list,
        description="Generation tags of the tiles the user has reviewed and kept",
    )
    dropped: list[str] = Field(
        default_factory=list,
        description="Generation tags the run planned but could not deliver",
    )
    sections: list[AISectionRationale] = Field(
        default_factory=list,
        description="The planner's reason for each section, filter panel first then grid",
    )
    checks: list[AIComponentChecks] = Field(
        default_factory=list,
        description="Which validation gates each generated tile went through",
    )
    source_dashboard_id: str | None = Field(
        default=None,
        description="Dashboard an agent draft was copied from; None for generated drafts",
    )
    agent: str | None = Field(
        default=None, description="Name of the agent that proposed the draft, when one did"
    )


def _names_a_kind(comp: dict[str, Any]) -> bool:
    """An advanced-viz dict names its kind: on the tile, in its config or by ``use:``."""
    config = comp.get("config")
    return bool(
        comp.get("viz_kind")
        or (isinstance(config, dict) and config.get("viz_kind"))
        or comp.get("use")
    )


def _floating_errors(components: list[Any]) -> list[str]:
    """A floating advanced viz of a kind that may not float, whatever form it took."""
    from depictio.models.components.advanced_viz.component import floating_kind_error

    errors: list[str] = []
    for i, comp in enumerate(components):
        if isinstance(comp, dict):
            if comp.get("component_type") != "advanced_viz":
                continue
            placement = comp.get("placement")
            config = comp.get("config")
            viz_kind = comp.get("viz_kind") or (
                config.get("viz_kind") if isinstance(config, dict) else None
            )
            tag = comp.get("tag")
        else:
            if getattr(comp, "component_type", None) != "advanced_viz":
                continue
            placement = getattr(comp, "placement", None)
            viz_kind = getattr(comp, "viz_kind", None)
            tag = getattr(comp, "tag", None)
        # A dict whose kind never resolved failed some other check; that is
        # what to report, not a kind of None.
        if placement != "floating" or viz_kind is None:
            continue
        error = floating_kind_error(viz_kind)
        if error:
            errors.append(f"[{tag or f'component[{i}]'}] placement: {error}")
    return errors


class DashboardDataLite(BaseModel):
    """Minimal dashboard format for YAML import/export.

    Uses `tag` for user-friendly component identification, while `index` (UUID)
    is managed internally. Users write `tag` in YAML, system generates UUIDs.

    Example YAML:
        title: "Iris Dashboard demo"
        project_tag: "iris"  # Project name for server-side lookup
        components:
          - tag: scatter-1
            component_type: figure
            workflow_tag: python/iris_workflow
            data_collection_tag: iris_table
            visu_type: scatter
            dict_kwargs:
              x: sepal.length
              y: sepal.width
              color: variety

          - tag: card-1
            component_type: card
            workflow_tag: python/iris_workflow
            data_collection_tag: iris_table
            aggregation: average
            column_name: sepal.length
            column_type: float64

    Usage:
        # Parse YAML
        lite = DashboardDataLite.from_yaml(yaml_content)

        # Export to YAML
        yaml_str = lite.to_yaml()

        # Convert to full format (resolves IDs from MongoDB)
        full_dict = lite.to_full()
    """

    model_config = ConfigDict(extra="allow")

    # Dashboard ID (optional for new dashboards)
    dashboard_id: str | None = Field(default=None, description="Dashboard ID")

    # Project identification (for server-side lookup during import)
    project_tag: str | None = Field(
        default=None,
        description="Project name/tag for server-side lookup. "
        "Used during import to find the target project by name.",
    )

    # Display
    title: str = Field(..., description="Dashboard title")
    subtitle: str = Field(default="", description="Dashboard subtitle")

    # Tab support for YAML import/export
    is_main_tab: bool = Field(
        default=True, description="Whether this is the main tab (root dashboard)"
    )
    parent_dashboard_tag: str | None = Field(
        default=None,
        description="Parent dashboard title for child tabs (resolved during import)",
    )
    tab_order: int = Field(default=0, description="Order of tab within parent (0 = main tab)")
    main_tab_name: str | None = Field(
        default=None, description="Custom name for main tab (defaults to 'Main' if None)"
    )
    tab_icon: str | None = Field(
        default=None, description="Icon for child tabs (e.g., 'mdi:chart-bar')"
    )
    tab_icon_color: str | None = Field(
        default=None,
        description="Colour of the tab icon, also the hue of the tab's single-series plots: a "
        "Mantine palette name, optionally with a shade 0-9 (`teal`, `teal.4`), or a CSS colour.",
    )
    # A dashboard with a dozen tabs reads better in categories (context, then
    # analysis, then QC) than as one flat list. Tabs naming the same group are
    # listed together under it in the sidebar; the main tab is never grouped.
    tab_group: str | None = Field(
        default=None,
        description="Sidebar category for a child tab (e.g. 'Analysis'). Tabs naming the "
        "same group are listed together under that heading; unset means ungrouped.",
    )

    # Dashboard display icon (shown on the management page card)
    icon: str | None = Field(default=None, description="Dashboard icon identifier")
    icon_color: str | None = Field(default=None, description="Dashboard icon color")
    icon_variant: str | None = Field(default=None, description="Dashboard icon variant")
    workflow_system: str | None = Field(
        default=None, description="Workflow system (e.g., 'nf-core', 'snakemake')"
    )

    # Funnel filtering (issue #939). On by default: knowing which values still
    # lead somewhere is the point of a filter panel, so authors should have to
    # opt *out*, not in. The cost is one extra availability query per filter
    # change, which the author can turn off in the dashboard settings.
    funnel_filtering: bool = Field(
        default=True,
        description="Enable funnel filtering: values in other interactive "
        "components that no longer lead to a non-empty result set are "
        "visually distinguished, and the cascading restriction can be "
        "inspected in a funnel overview.",
    )
    # Where the left filter panel starts on a viewer's first visit. A landing
    # tab that is mostly prose reads better without the panel; once the viewer
    # toggles it, their choice is remembered per dashboard family and wins.
    filter_panel_default: Literal["open", "collapsed"] = Field(
        default="open",
        description="Initial state of the left filter panel before the viewer "
        "has toggled it ('open' or 'collapsed').",
    )
    # The page width a tab opens at before the viewer has picked one. A landing
    # page of cards and prose reads better at a reading width than stretched
    # across a wide screen; the viewer's own choice, once made, wins.
    # A landing tab whose first text tile is titled (the study's own name) does
    # not need "Overview" set above it as well.
    show_tab_header: bool = Field(
        default=True,
        description="Show the tab's name (and subtitle) above its canvas. Off for a "
        "tab whose content opens on its own title.",
    )
    # A landing tab that is meant to be read the same way every time (study
    # overview, KPIs) should not inherit what the viewer did elsewhere: the
    # sample filters they set on another tab, or the view they left it in.
    open_with_defaults: bool = Field(
        default=False,
        description="Every visit to this tab starts from its declared filter "
        "defaults: the viewer's remembered view, the filters carried over from "
        "other tabs and the server copy are not applied (a #filters= share link "
        "still is). What the viewer changes here is still carried to other tabs.",
    )
    content_width_default: Literal["full", "wide", "comfortable", "compact"] = Field(
        default="full",
        description="Initial page width before the viewer has picked one: 'full', "
        "'wide' (1600px), 'comfortable' (1240px) or 'compact' (1080px).",
    )
    # The built-in Guide page (how to move around, filter and read the
    # dashboard), opened from the sidebar and the header. On by default; read
    # from the main tab, so it holds for the whole tab family.
    show_guide: bool = Field(
        default=True,
        description="Offer the Guide page in the sidebar and the header. Read from the "
        "main tab for the whole dashboard.",
    )
    guide_intro: str = Field(
        default="",
        description="Optional author note (markdown) shown at the top of the Guide. Read "
        "from the main tab.",
    )

    # Where advanced-viz tiles draw their controls, dashboard-wide. A default,
    # not an override: a tile that states its own `controls_placement` keeps it.
    # Ships as `popover`, i.e. exactly today's behaviour, so switching a whole
    # dashboard to inline controls stays an explicit choice.
    advanced_viz_controls: Literal["popover", "rail", "header"] = Field(
        default="popover",
        description="Default placement of advanced-viz controls on this dashboard: "
        "popover keeps them behind the settings icon, header draws the encoding "
        "controls under each tile title, rail draws every control beside the plot.",
    )

    # Content-aware tile heights, dashboard-wide. On by default: a tile that
    # holds two bars should not spend five rows saying so. Switching it off
    # sizes every tile from its stored height alone, which is what dashboards
    # did before, so an author who laid a tab out by hand can keep it exactly.
    autofit: bool = Field(
        default=True,
        description="Let tiles take the height their content needs, within per-type "
        "bounds and levelled row by row. Components carrying `layout.fit: fixed`, and "
        "tiles a user has resized by hand, keep their stored height either way.",
    )

    # Left filter panel presentation (ordering + icons for named sections)
    filter_sections: list[FilterSectionSpec] = Field(
        default_factory=list,
        description="Optional presentation for the left panel's filter sections. "
        "Declaring a section here fixes its position and lets it carry an icon, a "
        "description and a default collapse state.",
    )
    # Main grid presentation. A separate list from `filter_sections` on purpose:
    # a section named "QC" in the filter panel and one in the grid are two
    # different placements that happen to share a name.
    grid_sections: list[FilterSectionSpec] = Field(
        default_factory=list,
        description="Optional presentation for the main grid's sections. Same shape "
        "as `filter_sections`, applied to non-interactive components -- and to the "
        "interactive components of a section with `display: strip` (a filter bar) or "
        "`filter_bar: true` (the section's own filters).",
    )
    # Category colours (column -> value -> colour), so one category is drawn in
    # one colour everywhere: a filter bar's chip dots, a figure's points, a
    # bar's underline. Shared contract between the filter bar and the figures.
    # `auto` (bare, or as `"*": auto` beside some pins) asks the import to colour
    # every value the data holds; see `_normalise_auto_category_colors`.
    # `auto:<column>` ranks the values by that column first (see
    # `parse_auto_category_spec`).
    category_colors: dict[str, dict[str, str] | str] | None = Field(
        default=None,
        description="Optional fixed colours per categorical value, keyed by column name "
        "then value (e.g. `locality: {Athens: '#1c7ed6'}`). `auto` instead of the value "
        "map (`condition: auto`), or `'*': auto` inside it beside some pinned values, "
        "colours every value the data holds at import, from a colour-blind safe palette; "
        "a re-import keeps the colours values already had. `auto:<column>` ranks the "
        "values by the sum of that numeric column first and colours the largest, for a "
        "column with more values than the palette (`Phylum: 'auto:rel_abundance'`). "
        "Values not listed fall back to the dashboard brand's colorway in the order of "
        "the column's values, then to a neutral grey.",
    )

    @field_validator("category_colors", mode="before")
    @classmethod
    def _normalise_auto_category_colors(cls, value: Any) -> Any:
        """A bare `auto` is the column map `{"*": "auto"}`, so later code sees one shape."""
        if isinstance(value, dict):
            return {
                column: {AUTO_CATEGORY_KEY: spec} if parse_auto_category_spec(spec)[0] else spec
                for column, spec in value.items()
            }
        return value

    @field_validator("category_colors")
    @classmethod
    def _check_auto_category_colors(
        cls, value: dict[str, dict[str, str] | str] | None
    ) -> dict[str, dict[str, str] | str] | None:
        """`"*"` only ever means "every other value", and `auto` only under it."""
        for column, mapping in (value or {}).items():
            if not isinstance(mapping, dict):
                raise ValueError(
                    f"category_colors.{column}: a map of values to colours, or `auto` "
                    f"(got {mapping!r})"
                )
            for key, colour in mapping.items():
                is_auto = parse_auto_category_spec(colour)[0]
                if key == AUTO_CATEGORY_KEY and not is_auto:
                    raise ValueError(
                        f"category_colors.{column}: '*' only takes `auto` or `auto:<column>` "
                        f"(got {colour!r}); pin a value by its name instead"
                    )
                if key != AUTO_CATEGORY_KEY and is_auto:
                    raise ValueError(
                        f"category_colors.{column}.{key}: `auto` colours a whole column; "
                        f"write `{column}: auto`, or `'*': auto` beside the pinned values"
                    )
        return value

    # Dashboard-level brand override (#397). Same shape as the instance
    # branding; unset fields inherit from it, so a dashboard only states what
    # it wants to differ. Covers logo, palette, surfaces and figure defaults.
    brand_theme: BrandTheme | None = Field(
        default=None,
        description="Optional per-dashboard brand override (logo, colors, surfaces, plot "
        "template/colorway). Unset fields inherit the instance branding.",
    )

    # Components using Lite models
    components: list[LiteComponent | dict[str, Any]] = Field(
        default_factory=list, description="List of dashboard components"
    )
    # Valid components the composer set aside instead of placing (a placement
    # loser, a figure judged not useful). Same item type, same tag rules as
    # `components`; they get no layout and no grid slot, so the dashboard shows
    # them as thumbnails and the editor can add one back.
    set_aside: list[LiteComponent | dict[str, Any]] = Field(
        default_factory=list,
        description="Components kept out of the grid: validated like `components`, "
        "but with no layout, so the editor can offer them for adding back.",
    )
    # A tile the composer revised, as it was before the revision (tag
    # `<live tag>--before`). Same item type and tag rules as `set_aside`: no
    # layout, no grid slot; the viewer draws it next to the revised tile.
    before_revision: list[LiteComponent | dict[str, Any]] = Field(
        default_factory=list,
        description="Revised tiles as they were before the revision: validated like "
        "`components`, with no layout. Tag is `<live tag>--before`.",
    )

    # Map component_type string → typed Lite model for domain validation
    _COMPONENT_TYPE_MAP: ClassVar[dict[str, type[BaseModel]]] = {
        "figure": FigureLiteComponent,
        "highlight": HighlightLiteComponent,
        "card": CardLiteComponent,
        "interactive": InteractiveLiteComponent,
        "table": TableLiteComponent,
        "image": ImageLiteComponent,
        "jbrowse": JBrowseLiteComponent,
        "multiqc": MultiQCLiteComponent,
        "map": MapLiteComponent,
        "text": TextLiteComponent,
        "advanced_viz": AdvancedVizLiteComponent,
    }

    @model_validator(mode="after")
    def validate_components_domain(self, info: ValidationInfo) -> "DashboardDataLite":
        """Re-validate components that fell through to dict due to union fallback.

        Pydantic's union resolution tries each variant left-to-right. When a typed
        LiteComponent variant fails (e.g., invalid visu_type), Pydantic falls back
        to dict[str, Any] which always succeeds. This validator catches those cases.
        """
        errors: list[str] = []
        for i, comp in enumerate([*self.components, *self.set_aside, *self.before_revision]):
            if not isinstance(comp, dict):
                # Already validated as a typed model — skip
                continue
            comp_type = comp.get("component_type")
            if comp_type == "advanced_viz" and (info.context or {}).get("stored_export"):
                # Exporting a stored tile: its config may carry keys the model
                # has retired, which the strict model would refuse to round-trip.
                continue
            if comp_type == "advanced_viz" and not _names_a_kind(comp):
                # No kind to validate against: the check that failed it reports
                # its own problem.
                continue
            model_cls = self._COMPONENT_TYPE_MAP.get(comp_type or "")
            if model_cls is None:
                # Unknown component_type — skip (no typed model to validate against)
                continue
            try:
                model_cls.model_validate(comp)
            except ValidationError as exc:
                for err in exc.errors():
                    if comp_type == "advanced_viz" and "Invalid placement" in str(err["msg"]):
                        # Reported once, by `_floating_errors` below.
                        continue
                    loc = ".".join(str(x) for x in err.get("loc", ()))
                    tag = comp.get("tag") or f"component[{i}]"
                    errors.append(f"[{tag}] {loc}: {err['msg']}")
        # A floating viz of a kind that may not float, typed or fallen through
        # to a dict: the placement rule is judged on whatever form it took.
        errors += _floating_errors(self.components)

        if errors:
            raise ValueError("\n".join(errors))

        return self

    @model_validator(mode="after")
    def validate_interactive_groups(self) -> "DashboardDataLite":
        """Enforce group size and one-section-per-group.

        A group split across two sections has no single place to render, so the
        panel would have to silently pick one and drop the other members.
        """
        from depictio.models.components.constants import MAX_INTERACTIVE_GROUP_SIZE

        counts: dict[str, int] = {}
        sections_per_group: dict[str, set[str | None]] = {}
        for comp in self.components:
            if isinstance(comp, dict):
                if comp.get("component_type") != "interactive":
                    continue
                group = comp.get("group")
                section = comp.get("section")
            else:
                if getattr(comp, "component_type", None) != "interactive":
                    continue
                group = getattr(comp, "group", None)
                section = getattr(comp, "section", None)
            if group:
                counts[group] = counts.get(group, 0) + 1
                sections_per_group.setdefault(group, set()).add(section or None)

        oversized = {g: n for g, n in counts.items() if n > MAX_INTERACTIVE_GROUP_SIZE}
        if oversized:
            details = ", ".join(f"'{g}' has {n} members" for g, n in oversized.items())
            raise ValueError(
                f"Interactive component groups exceed the maximum size of "
                f"{MAX_INTERACTIVE_GROUP_SIZE}: {details}"
            )

        split = {g: s for g, s in sections_per_group.items() if len(s) > 1}
        if split:
            details = ", ".join(
                f"'{g}' spans sections {sorted(str(x) for x in s)}" for g, s in split.items()
            )
            raise ValueError(
                f"Interactive component groups must sit in a single section: {details}"
            )
        return self

    @model_validator(mode="after")
    def validate_linked_components(self) -> "DashboardDataLite":
        """Refuse a record card whose `linked_component` names nothing here.

        Checked at parse time rather than left to `to_full`: an unresolved link
        would otherwise import as a card that never follows any selection, with
        nothing on screen to say why.
        """
        from depictio.models.components.advanced_viz.record_link import (
            resolve_linked_components,
        )

        resolve_linked_components(self._component_dicts())
        return self

    @property
    def tag_scope(self) -> str | None:
        """What this tab's tag-derived component ids are namespaced by.

        None on a main tab, so its ids stay the tags' alone. A child tab's title
        otherwise: the same key a multi-tab import files the tab under
        (``<source_key>#<title>``), so a re-import of the same YAML lands on the
        same ids.
        """
        return None if self.is_main_tab else (self.title or None)

    @model_validator(mode="after")
    def validate_unique_tags(self) -> "DashboardDataLite":
        """Refuse two components sharing a tag on one tab.

        Set-aside and before-revision components count too: they share the tab's id namespace.

        A tag is a component's identity: its id is derived from it. Two
        components with one tag got one id, so the second tile rendered the
        first one's definition and a card value computed for one landed on both.
        """
        counts: dict[str, int] = {}
        for comp in [*self.components, *self.set_aside, *self.before_revision]:
            tag = comp.get("tag") if isinstance(comp, dict) else getattr(comp, "tag", None)
            tag = str(tag or "").strip()
            if tag:
                counts[tag] = counts.get(tag, 0) + 1
        duplicated = sorted(tag for tag, n in counts.items() if n > 1)
        if duplicated:
            details = ", ".join(f"'{tag}' ({counts[tag]} components)" for tag in duplicated)
            raise ValueError(
                f"Component tags must be unique within a tab, but these repeat: {details}. "
                "Give each component its own tag."
            )
        return self

    @model_validator(mode="before")
    @classmethod
    def scope_component_indices(cls, data: Any) -> Any:
        """Derive each tagged id within the tab's scope (see ``tag_scope``).

        Done on the raw components, before they parse: a component model
        derives its id from its tag alone, and afterwards a derived id can no
        longer be told from one the YAML wrote. An ``index`` the YAML states is
        always kept, which is what lets an export of a tab whose ids predate
        scoping re-import onto the same ids. A tagged component that stays a
        plain dict (text tiles do) gets its id here too, so every caller sees
        the one ``to_full`` writes.
        """
        if not isinstance(data, dict):
            return data
        is_main = data.get("is_main_tab", True) is not False
        scope = None if is_main else (data.get("title") or None)
        scoped: dict[str, Any] = {}
        for key in ("components", "set_aside", "before_revision"):
            if not isinstance(data.get(key), list):
                continue
            items = []
            for comp in data[key]:
                if (
                    isinstance(comp, dict)
                    and str(comp.get("tag") or "").strip()
                    and not comp.get("index")
                ):
                    comp = {**comp, "index": index_from_tag(str(comp["tag"]), scope)}
                items.append(comp)
            scoped[key] = items
        return {**data, **scoped} if scoped else data

    def _component_dicts(self) -> list[dict[str, Any]]:
        return [c if isinstance(c, dict) else c.model_dump() for c in self.components]

    # Sentinel key names used to inject YAML comment separators between sections.
    # After yaml.dump(), these are replaced by comment lines via _apply_section_comments().
    SENTINEL_OPTIONAL: ClassVar[str] = "__section_optional__"
    SENTINEL_GENERATED: ClassVar[str] = "__section_generated_on_export__"

    # Dashboard-level optional user fields (non-mandatory, non-generated)
    OPTIONAL_DASHBOARD_FIELDS: ClassVar[list[str]] = [
        "subtitle",
        "project_tag",
        "main_tab_name",
        "tab_order",
        "tab_icon",
        "tab_icon_color",
        "tab_group",
        "is_main_tab",
        "parent_dashboard_tag",
        "icon",
        "icon_color",
        "icon_variant",
        "workflow_system",
        "funnel_filtering",
        "filter_panel_default",
        "content_width_default",
        "show_tab_header",
        "open_with_defaults",
        "show_guide",
        "guide_intro",
        "advanced_viz_controls",
        "autofit",
        "filter_sections",
        "grid_sections",
        "category_colors",
        "brand_theme",
    ]

    @staticmethod
    def _apply_section_comments(yaml_str: str) -> str:
        """Replace sentinel keys with YAML comment separators.

        Converts ``__section_optional__: null`` and
        ``__section_generated_on_export__: null`` lines (at any indent level)
        into human-readable comment lines preserving the original indentation.
        """
        import re

        labels = {
            DashboardDataLite.SENTINEL_OPTIONAL: "optional",
            DashboardDataLite.SENTINEL_GENERATED: "generated on export",
        }
        for sentinel, label in labels.items():
            yaml_str = re.sub(
                rf"^(\s*){re.escape(sentinel)}: null\n",
                lambda m, lbl=label: f"{m.group(1)}# --- {lbl} ---\n",
                yaml_str,
                flags=re.MULTILINE,
            )
        return yaml_str

    @classmethod
    def _strip_dashboard_defaults(cls, data: dict[str, Any]) -> None:
        """Strip dashboard-level fields that equal their defaults (in-place)."""
        default_value_fields = {
            "subtitle": "",
            "project_tag": "",
            "parent_dashboard_tag": "",
            "main_tab_name": "",
            "tab_icon": "",
            "tab_icon_color": "",
            "tab_group": "",
            "icon": "mdi:view-dashboard",
            "icon_color": "orange",
            "icon_variant": "filled",
            "filter_panel_default": "open",
            "content_width_default": "full",
            "guide_intro": "",
        }
        for field, default in default_value_fields.items():
            if not data.get(field) or data.get(field) == default:
                data.pop(field, None)
        if data.get("is_main_tab", True) is True:
            data.pop("is_main_tab", None)
        if data.get("show_tab_header", True) is True:
            data.pop("show_tab_header", None)
        if not data.get("open_with_defaults", False):
            data.pop("open_with_defaults", None)
        if data.get("show_guide", True) is True:
            data.pop("show_guide", None)
        if data.get("tab_order", 0) == 0:
            data.pop("tab_order", None)
        if not data.get("workflow_system") or data.get("workflow_system") == "none":
            data.pop("workflow_system", None)

    @classmethod
    def _build_ordered_dashboard_dict(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Build an ordered dashboard dict with sentinel section separators.

        Sections:
          - Mandatory  : title
          - Optional   : user-defined metadata (subtitle, project_tag, icon …)
          - Generated  : dashboard_id (set by the system on export)
          - Content    : components list (last, it's large)

        Sentinel keys (``__section_optional__``, ``__section_generated_on_export__``)
        are replaced by comment lines after ``yaml.dump()`` via
        ``_apply_section_comments()``.
        """
        ordered: dict[str, Any] = {}

        # --- mandatory ---
        if "title" in data:
            ordered["title"] = data["title"]

        # --- optional ---
        optional_data = {f: data[f] for f in cls.OPTIONAL_DASHBOARD_FIELDS if f in data}
        if optional_data:
            ordered[cls.SENTINEL_OPTIONAL] = None
            ordered.update(optional_data)

        # --- generated on export ---
        if "dashboard_id" in data:
            ordered[cls.SENTINEL_GENERATED] = None
            ordered["dashboard_id"] = data["dashboard_id"]

        # --- content ---
        if "components" in data:
            ordered["components"] = data["components"]
        if "set_aside" in data:
            ordered["set_aside"] = data["set_aside"]
        if "before_revision" in data:
            ordered["before_revision"] = data["before_revision"]

        # Catch-all for any unexpected fields
        known = {"title", "dashboard_id", "components", "set_aside", "before_revision"} | set(
            cls.OPTIONAL_DASHBOARD_FIELDS
        )
        for key, val in data.items():
            if key not in known and key not in ordered:
                ordered[key] = val

        return ordered

    def to_yaml(self) -> str:
        """Export to YAML string with section comment separators.

        Sections are separated by ``# --- optional ---`` and
        ``# --- generated on export ---`` comment lines for clarity.
        Mandatory fields come first, generated export metadata last.
        """
        data = self.model_dump(exclude_none=True, mode="json")

        self._strip_dashboard_defaults(data)

        # Clean and order each component
        if "components" in data:
            data["components"] = [
                self._clean_component_for_yaml(comp, self.tag_scope) for comp in data["components"]
            ]
        # Written only when the composer set something aside.
        if data.get("set_aside"):
            data["set_aside"] = [
                self._clean_component_for_yaml(comp, self.tag_scope) for comp in data["set_aside"]
            ]
        else:
            data.pop("set_aside", None)
        if data.get("before_revision"):
            data["before_revision"] = [
                self._clean_component_for_yaml(comp, self.tag_scope)
                for comp in data["before_revision"]
            ]
        else:
            data.pop("before_revision", None)

        ordered = self._build_ordered_dashboard_dict(data)

        raw = yaml.dump(
            ordered, default_flow_style=False, sort_keys=False, allow_unicode=True, indent=4
        )
        return self._apply_section_comments(raw)

    @staticmethod
    def _is_uuid_like(value: str) -> bool:
        """Check whether a string looks like an auto-generated UUID."""
        return value.count("-") >= 4 or len(value) > 30

    @staticmethod
    def _index_is_derived(comp: dict[str, Any], index: Any, scope: str | None) -> bool:
        """Whether a re-import would give ``comp`` this ``index`` without being told.

        True for the id its tag derives within ``scope``, and for a random id on
        an untagged component, which nothing could derive again anyway.
        """
        if not isinstance(index, str):
            return False
        tag = str(comp.get("tag") or "").strip()
        if tag:
            return index == index_from_tag(tag, scope)
        return DashboardDataLite._is_uuid_like(index)

    @staticmethod
    def _is_empty_value(value: Any) -> bool:
        """Check whether a value is empty/falsy for YAML export purposes."""
        return value in ("", None, [], {})

    @staticmethod
    def _get_component_field_order(comp_type: str) -> list[str]:
        """Return field ordering for a component type.

        Fields are grouped into three sections:
          1. Mandatory common fields (required for all components)
          2. Type-specific required + optional user-defined fields
          3. Export-generated fields (tag, layout) — present on export but not
             needed when writing YAML from scratch
        """
        mandatory_common = ["component_type", "workflow_tag", "data_collection_tag"]

        type_sections: dict[str, list[str]] = {
            "figure": [
                # mandatory
                "visu_type",
                # optional user-defined
                "dict_kwargs",
                "figure_params",
                "mode",
                "code_content",
                "selection_enabled",
                "selection_column",
                "max_points",
            ],
            "card": [
                # mandatory
                "aggregation",
                "column_name",
                # optional user-defined
                "column_type",
                "display",
            ],
            "interactive": [
                # mandatory
                "interactive_component_type",
                "column_name",
                # optional user-defined
                "column_type",
                "display",
            ],
            "table": [
                # optional user-defined
                "columns",
                "compact",
                "page_size",
                "sortable",
                "filterable",
                "row_selection_enabled",
                "row_selection_column",
                "row_selection_mode",
            ],
            "image": [
                # mandatory
                "image_column",
                # optional user-defined
                "s3_base_folder",
                "thumbnail_size",
                "columns",
                "max_images",
            ],
            "multiqc": [
                # mandatory
                "selected_module",
                "selected_plot",
            ],
            "jbrowse": [
                # optional user-defined
                *_JBROWSE_FIELDS,
            ],
        }

        # Generated on export — placed last to separate from user-authored fields
        generated = ["tag", "index", "layout", "title"]

        return mandatory_common + type_sections.get(comp_type, []) + generated

    @staticmethod
    def _clean_component_for_yaml(comp: dict[str, Any], scope: str | None = None) -> dict[str, Any]:
        """Clean a single component dict for YAML export.

        Applies per-type field ordering with sentinel section separators:
          1. Mandatory common + type-specific required fields
          2. ``# --- optional ---`` sentinel (if optional fields are present)
          3. Optional user-defined fields
          4. ``# --- generated on export ---`` sentinel (if generated fields are present)
          5. Export-generated fields (tag, layout)

        Also strips empty values, ids a re-import derives again, and table
        defaults. ``scope`` is the tab's ``tag_scope``: an ``index`` its tag
        derives within it is left out, any other is kept, because a re-import
        that lost it would give the component a new id and cut it off from its
        version history.
        Sentinels are replaced by comment lines via ``_apply_section_comments()``.
        """
        comp_type = comp.get("component_type", "")
        if comp_type == "advanced_viz" and isinstance(comp.get("config"), dict):
            comp = {
                **comp,
                "config": DashboardDataLite._exportable_viz_config(
                    comp.get("viz_kind"), comp["config"]
                ),
            }

        # Per-type mandatory field sets
        _MANDATORY_COMMON: set[str] = {"component_type", "workflow_tag", "data_collection_tag"}
        _MANDATORY_BY_TYPE: dict[str, set[str]] = {
            "figure": {"visu_type"},
            "card": {"aggregation", "column_name"},
            "interactive": {"interactive_component_type", "column_name"},
            "image": {"image_column"},
            "multiqc": {"selected_module", "selected_plot"},
            "table": set(),
        }
        _GENERATED: set[str] = {"tag", "index", "layout", "title"}

        mandatory_keys = _MANDATORY_COMMON | _MANDATORY_BY_TYPE.get(comp_type, set())
        table_defaults = {"page_size": 100, "sortable": True, "filterable": True}
        is_table = comp_type == "table"

        field_order = DashboardDataLite._get_component_field_order(comp_type)
        all_keys = list(field_order) + [k for k in comp if k not in field_order]

        mandatory: dict[str, Any] = {}
        optional: dict[str, Any] = {}
        generated: dict[str, Any] = {}

        for key in all_keys:
            if key in mandatory or key in optional or key in generated:
                continue
            if key not in comp:
                continue
            value = comp[key]
            if DashboardDataLite._is_empty_value(value):
                continue
            if key == "index" and DashboardDataLite._index_is_derived(comp, value, scope):
                continue
            if is_table and key in table_defaults and value == table_defaults[key]:
                continue
            if key in mandatory_keys:
                mandatory[key] = value
            elif key in _GENERATED:
                generated[key] = value
            else:
                optional[key] = value

        # Assemble with sentinel separators between non-empty sections
        result: dict[str, Any] = dict(mandatory)
        if optional:
            result[DashboardDataLite.SENTINEL_OPTIONAL] = None
            result.update(optional)
        if generated:
            result[DashboardDataLite.SENTINEL_GENERATED] = None
            result.update(generated)

        return result

    @classmethod
    def from_yaml(cls, content: str) -> "DashboardDataLite":
        """Parse and validate YAML content.

        Supports both single-tab and multi-tab formats:
        - Single: {dashboard_id, title, components, ...}
        - Multi:  {main_dashboard: {...}, tabs: [...]}

        Args:
            content: YAML string content

        Returns:
            Validated DashboardDataLite instance (main dashboard only for multi-tab)

        Raises:
            ValueError: If YAML is invalid
            ValidationError: If data doesn't match schema
        """
        try:
            data = yaml.safe_load(content)
        except yaml.YAMLError as e:
            raise ValueError(f"Invalid YAML: {e}") from e

        if not isinstance(data, dict):
            raise ValueError("YAML must contain a dictionary at root level")

        # Check if this is multi-tab format (has main_dashboard key)
        if "main_dashboard" in data:
            # Multi-tab format: extract main dashboard only
            # Note: Child tabs are ignored during validation (they're imported separately)
            data = data["main_dashboard"]

        return cls.model_validate(data)

    @classmethod
    def from_yaml_file(cls, path: str | Path) -> "DashboardDataLite":
        """Load and validate from YAML file.

        Args:
            path: Path to YAML file

        Returns:
            Validated DashboardDataLite instance

        Raises:
            FileNotFoundError: If file doesn't exist
            ValueError: If content is invalid
        """
        filepath = Path(path)
        if not filepath.exists():
            raise FileNotFoundError(f"YAML file not found: {filepath}")

        return cls.from_yaml(filepath.read_text(encoding="utf-8"))

    def to_yaml_file(self, path: str | Path) -> Path:
        """Export to YAML file.

        Args:
            path: Destination file path

        Returns:
            Path to written file
        """
        filepath = Path(path)
        filepath.parent.mkdir(parents=True, exist_ok=True)
        filepath.write_text(self.to_yaml(), encoding="utf-8")
        return filepath

    @classmethod
    def validate_yaml(cls, content: str) -> tuple[bool, list[dict[str, Any]]]:
        """Validate YAML content without raising exceptions.

        Args:
            content: YAML string content

        Returns:
            Tuple of (is_valid, errors)
            - is_valid: True if validation passed
            - errors: List of error dictionaries (empty if valid).
              Component-level errors have: {type, tag, loc, msg}
              Other errors have: {type, msg}
        """
        try:
            cls.from_yaml(content)
            return True, []
        except ValidationError as e:
            # ValidationError must be caught before ValueError because
            # Pydantic v2's ValidationError is a ValueError subclass.
            parsed: list[dict[str, Any]] = []
            for pydantic_err in e.errors():
                msg = pydantic_err.get("msg", "")
                component_errors = _parse_component_lines(msg)
                if component_errors:
                    parsed.extend(component_errors)
                else:
                    parsed.append(
                        {
                            "type": pydantic_err.get("type", "validation_error"),
                            "loc": pydantic_err.get("loc", ()),
                            "msg": _strip_value_error_prefix(msg),
                        }
                    )
            return False, parsed
        except ValueError as e:
            return False, [{"type": "yaml_error", "msg": str(e)}]

    #: Static mounts that only exist on the instance that uploaded the file.
    _LOCAL_UPLOAD_PREFIXES: ClassVar[tuple[str, ...]] = (
        "/static/dashboard_logos/",
        "/static/branding/",
    )

    @classmethod
    def _exportable_logo_url(cls, logo_url: Any) -> str | None:
        """Only external logo URLs survive an export.

        Uploaded logos live under instance-local static mounts, named after
        this instance's ``dashboard_id`` (which imports re-mint) and never
        shipped with the code — carrying the URL into a YAML/seed would render
        a silently broken image on any other deployment. Hand-written external
        URLs round-trip untouched.
        """
        if not logo_url or not isinstance(logo_url, str):
            return None
        if logo_url.startswith(cls._LOCAL_UPLOAD_PREFIXES):
            return None
        return logo_url

    @classmethod
    def _exportable_brand_theme(cls, brand_theme: Any) -> "BrandTheme | None":
        """A dashboard brand theme safe to ship in a YAML/seed.

        Strips instance-local logo uploads (see ``_exportable_logo_url``) and
        drops a theme that carries nothing but defaults, so an untouched
        dashboard exports no ``brand_theme:`` block at all.
        """
        if not brand_theme:
            return None
        theme = (
            brand_theme
            if isinstance(brand_theme, BrandTheme)
            else BrandTheme(**brand_theme)
            if isinstance(brand_theme, dict)
            else None
        )
        if theme is None:
            return None
        theme = theme.model_copy(deep=True)
        # Derived on every resolve, so shipping it would only let a stale copy
        # travel with the YAML.
        theme.palettes = None
        theme.logo_url = cls._exportable_logo_url(theme.logo_url)
        theme.logo_url_dark = cls._exportable_logo_url(theme.logo_url_dark)
        if theme.logo_mode == "custom" and not theme.logo_url:
            # The URL didn't survive the export, so "custom" would resolve to a
            # broken image on the importing instance. Fall back to inheriting.
            theme.logo_mode = None
        return None if theme.is_empty else theme

    @classmethod
    def from_full(cls, dashboard_data: dict[str, Any]) -> "DashboardDataLite":
        """Convert full dashboard dict to lite format.

        Extracts only user-definable fields from a full dashboard.

        Args:
            dashboard_data: Full dashboard dictionary (from model_dump or MongoDB)

        Returns:
            DashboardDataLite with minimal fields
        """

        def extract_id(value: Any) -> str | None:
            """Extract ID string from various formats (str, dict with $oid)."""
            if value is None:
                return None
            if isinstance(value, dict) and "$oid" in value:
                return value["$oid"]
            return str(value)

        def filter_dict_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
            """Filter out empty/default values from dict_kwargs."""
            defaults = {
                "template": "mantine_light",
                "orientation": "v",
                "log_x": False,
                "log_y": False,
            }
            return {
                k: v
                for k, v in kwargs.items()
                if v not in ("", None, [], {}) and not (k in defaults and v == defaults[k])
            }

        def collect_display_fields(comp: dict, field_names: list[str]) -> dict[str, Any]:
            """Collect non-empty display/styling fields from a component."""
            return {f: comp[f] for f in field_names if comp.get(f)}

        _COLUMN_TYPE_MAP = {
            "datetime64": "datetime",
            "datetime64[ns]": "datetime",
            "timedelta64": "timedelta",
            "timedelta64[ns]": "timedelta",
            "int32": "int64",
            "int16": "int64",
            "uint64": "int64",
            "uint32": "int64",
            "float32": "float64",
        }

        def normalize_column_type(raw: str, default: str) -> str:
            """Normalize raw pandas/numpy dtype strings to valid ColumnType values."""
            return _COLUMN_TYPE_MAP.get(raw, raw) if raw else default

        dashboard_id = extract_id(dashboard_data.get("dashboard_id") or dashboard_data.get("_id"))
        lite_components = []
        # The scope a re-import derives this tab's ids in (see `tag_scope`).
        scope = (
            None
            if dashboard_data.get("is_main_tab", True)
            else (dashboard_data.get("title") or None)
        )
        seen_tags: set[str] = set()

        # Import tag generation function
        from depictio.models.yaml_serialization.utils import generate_component_id

        # Build layout lookup: component_index → {x, y, w, h}
        # All dashboards use split-panel layout: interactives in left_panel_layout_data,
        # all other components in right_panel_layout_data. stored_layout_data is legacy/empty.
        layout_lookup: dict[str, dict[str, int]] = {}
        for panel_key in [
            "stored_layout_data",
            "left_panel_layout_data",
            "right_panel_layout_data",
        ]:
            for layout_item in dashboard_data.get(panel_key, []):
                i_field = layout_item.get("i", "")
                if i_field.startswith("box-"):
                    comp_index = i_field[4:]  # Strip "box-" prefix
                    layout_lookup[comp_index] = {
                        "x": layout_item.get("x", 0),
                        "y": layout_item.get("y", 0),
                        "w": layout_item.get("w", 6),
                        "h": layout_item.get("h", 4),
                    }

        stored_components = list(dashboard_data.get("stored_metadata") or [])
        set_aside_components = list(dashboard_data.get("set_aside_metadata") or [])
        before_components = list(dashboard_data.get("before_revision_metadata") or [])
        lite_set_aside: list[dict[str, Any]] = []
        lite_before: list[dict[str, Any]] = []
        # Placed components first, then the set-aside and before-revision ones:
        # `seen_tags` makes a tag unique across all, as the tab's id namespace is shared.
        for idx, comp in enumerate([*stored_components, *set_aside_components, *before_components]):
            is_set_aside = idx >= len(stored_components)
            is_before = idx >= len(stored_components) + len(set_aside_components)
            comp_type = comp.get("component_type", "figure")

            # Extract workflow and data collection tags (mandatory fields)
            workflow_tag = comp.get("workflow_tag") or comp.get("wf_tag", "")
            dc_config = comp.get("dc_config", {})
            data_collection_tag = comp.get("data_collection_tag") or dc_config.get(
                "data_collection_tag", ""
            )

            # Text components are stand-alone: `to_full` binds neither a workflow
            # nor a data collection to them. Exporting a collection tag inherited
            # from a leftover `dc_config` produced a component the import could
            # not resolve — there is no `workflow_tag` to resolve it against — so
            # every text component was silently dropped on the way back in.
            if comp_type in UNBOUND_COMPONENT_TYPES:
                workflow_tag = ""
                data_collection_tag = ""

            # Generate semantic tag with format: {type}-{semantic_id}-{hash[:6]}
            # Uses existing index if available, otherwise generates from component data.
            #
            # The hash is fed the bindings this export actually writes, not the
            # ones the stored document happens to carry. A text component whose
            # stored `dc_config` still names a collection would otherwise hash
            # with that collection here and without it after a round-trip — the
            # import writes no binding back — so its tag changed on every cycle.
            # Non-text components are unaffected: their resolved tags are what
            # the hash already read.
            tag = comp.get("tag") or generate_component_id(
                {
                    **comp,
                    "workflow_tag": workflow_tag,
                    "wf_tag": workflow_tag,
                    "data_collection_tag": data_collection_tag,
                    "dc_config": {},
                },
                idx,
            )
            # The generated tag hashes what a component shows, so two identical
            # components get one tag, which a re-import refuses (tags are unique
            # per tab). Numbered rather than refused: duplicating a tile is an
            # ordinary thing to do.
            if tag in seen_tags:
                n = 2
                while f"{tag}-{n}" in seen_tags:
                    n += 1
                tag = f"{tag}-{n}"
            seen_tags.add(tag)

            # Log warning if mandatory tags are missing
            if comp_type not in UNBOUND_COMPONENT_TYPES and not workflow_tag:
                logger.warning(
                    f"Component {tag} (type: {comp_type}) missing workflow_tag. "
                    f"Component has wf_id: {comp.get('wf_id') is not None}"
                )
            if comp_type not in UNBOUND_COMPONENT_TYPES and not data_collection_tag:
                logger.warning(
                    f"Component {tag} (type: {comp_type}) missing data_collection_tag. "
                    f"Component has dc_id: {comp.get('dc_id') is not None}"
                )

            lite_comp: dict[str, Any] = {
                "tag": tag,
                "component_type": comp_type,
                "workflow_tag": workflow_tag,
                "data_collection_tag": data_collection_tag,
            }

            # Layout fields - read from stored_layout_data lookup (keyed by component index)
            comp_index_str = str(comp.get("index", ""))
            comp_layout = layout_lookup.get(comp_index_str, {"x": 0, "y": 0, "w": 6, "h": 4})
            # `fit` travels inside the layout block, because that is the only
            # thing it is about, and only when it was set: absent means the
            # per-type default, and writing it on every component would say
            # something the author never did.
            comp_fit = comp.get("fit")
            if comp_fit in ("auto", "fixed"):
                comp_layout = {**comp_layout, "fit": comp_fit}
            if not is_set_aside:
                lite_comp["layout"] = comp_layout

            # Placement & grouping — the mirror of what `to_full` writes, so an
            # export round-trips the left panel's structure instead of flattening
            # every control back into one ungrouped list. Emitted from the shared
            # prologue rather than the interactive branch: a component type that
            # never carries these keys simply contributes nothing.
            #
            # `placement` is skipped at its per-type default so the export stays
            # the minimal diff from the model — writing `placement: grid` on every
            # map is noise, and the map branch below would then have no way to
            # take it back out.
            default_placement = _DEFAULT_PLACEMENT.get(comp_type)
            for field in (
                "placement",
                "group",
                "section",
                "timescale",
                "show_marks",
                "show_mark_labels",
                "show_histogram",
            ):
                val = comp.get(field)
                if val is None:
                    continue
                if field == "placement" and val == default_placement:
                    continue
                lite_comp[field] = val

            if comp.get("title"):
                lite_comp["title"] = comp["title"]
            # The prose behind the title (its hover). `to_full` reads it back
            # for every type, so leaving it out here lost it on a round trip.
            description = comp.get("description")
            if isinstance(description, str) and description.strip():
                lite_comp["description"] = description

            # Assistant provenance (`{flow, prompt}`) travels out with the export
            # so a re-import still knows which tiles the assistant drafted.
            if comp.get("ai_source"):
                lite_comp["ai_source"] = comp["ai_source"]

            if comp_type == "figure":
                lite_comp["visu_type"] = comp.get("visu_type", "scatter")
                figure_params = filter_dict_kwargs(comp.get("dict_kwargs", {}))
                if figure_params:
                    lite_comp["figure_params"] = figure_params
                # Export mode (ui/code), code_content, and selection fields
                lite_comp["mode"] = comp.get("mode", "ui")
                if comp.get("code_content"):
                    lite_comp["code_content"] = comp["code_content"]
                if comp.get("selection_enabled") is not None:
                    lite_comp["selection_enabled"] = comp["selection_enabled"]
                if comp.get("selection_column"):
                    lite_comp["selection_column"] = comp["selection_column"]
                if comp.get("max_points") is not None:
                    lite_comp["max_points"] = comp["max_points"]
                if comp.get("font_scale") and comp["font_scale"] != 1:
                    lite_comp["font_scale"] = comp["font_scale"]
                # The figure's look and card header. Left out when unset, so a
                # figure that follows its section exports no key.
                for field in FIGURE_DISPLAY_FIELDS:
                    if comp.get(field):
                        lite_comp[field] = comp[field]

            elif comp_type == "card":
                lite_comp["aggregation"] = comp.get("aggregation", "")
                lite_comp["column_name"] = comp.get("column_name", "")
                lite_comp["column_type"] = normalize_column_type(
                    comp.get("column_type", ""), "float64"
                )
                # Multi-metric and conditional aggregation fields
                if comp.get("aggregations"):
                    lite_comp["aggregations"] = comp["aggregations"]
                if comp.get("filter_expr"):
                    lite_comp["filter_expr"] = comp["filter_expr"]
                if comp.get("follow_region_filter") is True:
                    lite_comp["follow_region_filter"] = True
                # The secondary strip (breakdown bars, coverage gauge, QC
                # threshold...). Left out at its default, so a plain card
                # exports no key; written otherwise, or a round trip turns
                # every such card back into a vertical one.
                for key, default in _CARD_SECONDARY_DEFAULTS.items():
                    if comp.get(key) not in (None, [], default):
                        lite_comp[key] = comp[key]
                display = collect_display_fields(
                    comp,
                    [
                        "icon_name",
                        "icon_color",
                        "title_color",
                        "title_font_size",
                        "value_font_size",
                        "icon_style",
                        "caption",
                        "variant",
                        "link",
                        "decimals",
                        "format",
                    ],
                )
                # `decimals: 0` is a real setting, not an empty one.
                if comp.get("decimals") == 0:
                    display["decimals"] = 0
                if display:
                    lite_comp["display"] = display

            elif comp_type == "interactive":
                lite_comp["interactive_component_type"] = comp.get("interactive_component_type", "")
                lite_comp["column_name"] = comp.get("column_name", "")
                lite_comp["column_type"] = normalize_column_type(
                    comp.get("column_type", ""), "object"
                )
                # Conditional data scoping
                if comp.get("filter_expr"):
                    lite_comp["filter_expr"] = comp["filter_expr"]
                if comp.get("slider_mode"):
                    lite_comp["slider_mode"] = comp["slider_mode"]
                # Declared initial state (mirror of `to_full`).
                default_state = comp.get("default_state") or {}
                if default_state.get("default_range") is not None:
                    lite_comp["default_range"] = default_state["default_range"]
                elif default_state.get("default_value") is not None:
                    lite_comp["default_value"] = default_state["default_value"]
                if comp.get("option_cards"):
                    lite_comp["option_cards"] = _option_cards_payload(comp["option_cards"])
                if comp.get("order_by"):
                    lite_comp["order_by"] = comp["order_by"]
                if comp.get("always_selected"):
                    lite_comp["always_selected"] = True
                    if comp.get("default_by"):
                        lite_comp["default_by"] = comp["default_by"]
                        if comp.get("default_order") == "asc":
                            lite_comp["default_order"] = "asc"
                    if comp.get("banner_facts"):
                        lite_comp["banner_facts"] = _banner_facts_payload(comp["banner_facts"])
                display = collect_display_fields(
                    comp, ["title_size", "custom_color", "icon_name", "strip_label"]
                )
                # `strip_icon` defaults to on, so only its `False` is a setting —
                # and the truthiness filter above would drop exactly that.
                if comp.get("strip_icon") is False:
                    display["strip_icon"] = False
                if display:
                    lite_comp["display"] = display

            elif comp_type == "table":
                if comp.get("columns"):
                    lite_comp["columns"] = comp["columns"]
                if comp.get("compact"):
                    lite_comp["compact"] = comp["compact"]
                if comp.get("page_size") and comp["page_size"] != 100:
                    lite_comp["page_size"] = comp["page_size"]
                if comp.get("sortable") is False:
                    lite_comp["sortable"] = False
                if comp.get("filterable") is False:
                    lite_comp["filterable"] = False
                if comp.get("row_selection_enabled") is True:
                    lite_comp["row_selection_enabled"] = True
                    if comp.get("row_selection_column"):
                        lite_comp["row_selection_column"] = comp["row_selection_column"]
                    if comp.get("row_selection_mode") == "single":
                        lite_comp["row_selection_mode"] = "single"

            elif comp_type == "image":
                lite_comp["image_column"] = comp.get("image_column", "")
                # NOTE: s3_base_folder is NOT exported - regenerated on import from DC config
                # This keeps YAML minimal and ensures data collection paths are current
                if comp.get("thumbnail_size") and comp["thumbnail_size"] != 150:
                    lite_comp["thumbnail_size"] = comp["thumbnail_size"]
                if comp.get("columns") and comp["columns"] != 4:
                    lite_comp["columns"] = comp["columns"]
                if comp.get("max_images") and comp["max_images"] != 20:
                    lite_comp["max_images"] = comp["max_images"]

            elif comp_type == "jbrowse":
                # Exported only when they differ from the model defaults.
                for f in _JBROWSE_FIELDS:
                    value = comp.get(f)
                    if value is None or value == _JBROWSE_DEFAULTS.get(f):
                        continue
                    if f == "color_scale":
                        value = _without_nulls(value)
                    if f == "locus_from":
                        # One source or a list; the model dump carries every unset key.
                        value = (
                            [_without_nulls(v) for v in value]
                            if isinstance(value, list)
                            else _without_nulls(value)
                        )
                    lite_comp[f] = value
                # `placement: floating` was written by the prologue above; its
                # opening state travels with it, skipped at the default.
                if comp.get("placement") == "floating" and comp.get(
                    "floating_initial_state", "compact"
                ) not in ("compact", None):
                    lite_comp["floating_initial_state"] = comp["floating_initial_state"]

            elif comp_type == "map":
                # Fields exported only when they differ from model defaults
                _MAP_DEFAULT_SKIP = {
                    "map_type": "scatter_map",
                    "map_style": "open-street-map",
                    "opacity": 1.0,
                    "size_max": 15,
                    "featureidkey": "id",
                    "placement": "grid",
                    "floating_initial_state": "compact",
                }
                # Fields exported whenever truthy
                _MAP_TRUTHY_FIELDS = [
                    "lat_column",
                    "lon_column",
                    "color_column",
                    "size_column",
                    "hover_columns",
                    "text_column",
                    "default_center",
                    "z_column",
                    "selection_column",
                    "title",
                    "dict_kwargs",
                    "locations_column",
                    "geojson_data",
                    "geojson_url",
                    "geojson_dc_id",
                    "geojson_dc_tag",
                    "choropleth_aggregation",
                    "color_continuous_scale",
                    "range_color",
                ]
                # Fields exported when not None (even if falsy like 0 or False)
                _MAP_NOT_NONE_FIELDS = [
                    "default_zoom",
                    "radius",
                    "selection_enabled",
                ]

                for field, default in _MAP_DEFAULT_SKIP.items():
                    val = comp.get(field)
                    if val is not None and val != default:
                        lite_comp[field] = val
                for field in _MAP_TRUTHY_FIELDS:
                    if comp.get(field):
                        lite_comp[field] = comp[field]
                for field in _MAP_NOT_NONE_FIELDS:
                    if comp.get(field) is not None:
                        lite_comp[field] = comp[field]

            elif comp_type == "text":
                # The mirror of `to_full`'s text branch. Without it an export
                # kept a text tile's title and nothing else: no body, no level.
                if comp.get("order", 1) != 1:
                    lite_comp["order"] = comp["order"]
                if comp.get("alignment", "left") != "left":
                    lite_comp["alignment"] = comp["alignment"]
                if comp.get("vertical_alignment", "center") != "center":
                    lite_comp["vertical_alignment"] = comp["vertical_alignment"]
                # Before the body that prints them. The ids the import resolved
                # stay behind: another instance resolves the tags afresh.
                text_values = exportable_text_values(comp.get("values"))
                if text_values:
                    lite_comp["values"] = text_values
                if comp.get("body"):
                    lite_comp["body"] = comp["body"]
                if comp.get("surface", "none") != "none":
                    lite_comp["surface"] = comp["surface"]
                if comp.get("accent"):
                    lite_comp["accent"] = comp["accent"]
                for key in ("logo", "logo_dark"):
                    if comp.get(key):
                        lite_comp[key] = comp[key]

            elif comp_type == "highlight":
                # The tab's name is what survives a move to another instance;
                # its id is written only when there is no name to go by.
                for field in HIGHLIGHT_SOURCE_FIELDS:
                    if field == "source_dashboard_id" and comp.get("source_tab"):
                        continue
                    if comp.get(field):
                        lite_comp[field] = str(comp[field])
                for field in FIGURE_DISPLAY_FIELDS:
                    if comp.get(field):
                        lite_comp[field] = comp[field]

            elif comp_type == "advanced_viz":
                # `to_full` reads both back; without them the tile came back as
                # an advanced_viz of no kind, which no renderer draws.
                config = comp.get("config") or {}
                viz_kind = comp.get("viz_kind") or config.get("viz_kind")
                if viz_kind:
                    lite_comp["viz_kind"] = viz_kind
                if config:
                    lite_comp["config"] = dict(config)
                for field in ADVANCED_VIZ_DISPLAY_FIELDS:
                    if comp.get(field):
                        lite_comp[field] = comp[field]
                # `placement: floating` was written by the prologue above; its
                # opening state travels with it, skipped at the default as a
                # map's is.
                if comp.get("placement") == "floating" and comp.get(
                    "floating_initial_state", "compact"
                ) not in ("compact", None):
                    lite_comp["floating_initial_state"] = comp["floating_initial_state"]

            elif comp_type == "multiqc":
                # MultiQC parameters - export only if present in DB
                if comp.get("selected_module"):
                    lite_comp["selected_module"] = comp["selected_module"]
                if comp.get("selected_plot"):
                    lite_comp["selected_plot"] = comp["selected_plot"]

            # The id goes out unless the tag written above derives it again. A
            # stored component keeps no tag, so the one written here is usually
            # generated and derives some other id: dropping the stored one then
            # gave every component a new id on re-import, which cut each off
            # from its version history.
            comp_index = str(comp.get("index") or "").strip()
            if comp_index and comp_index != index_from_tag(tag, scope):
                lite_comp["index"] = comp_index

            if is_before:
                lite_before.append(lite_comp)
            else:
                (lite_set_aside if is_set_aside else lite_components).append(lite_comp)

        return cls.model_validate(
            dict(
                dashboard_id=dashboard_id,
                title=dashboard_data.get("title", "Untitled Dashboard"),
                subtitle=dashboard_data.get("subtitle", ""),
                components=lite_components,
                set_aside=lite_set_aside,
                before_revision=lite_before,
                # Section presentation, so an exported dashboard keeps its accordion
                # order, icons and default collapse rather than falling back to
                # "declared nowhere, sorted by first appearance".
                filter_sections=dashboard_data.get("filter_sections") or [],
                grid_sections=dashboard_data.get("grid_sections") or [],
                category_colors=dashboard_data.get("category_colors") or None,
                funnel_filtering=bool(dashboard_data.get("funnel_filtering", True)),
                filter_panel_default=dashboard_data.get("filter_panel_default") or "open",
                content_width_default=dashboard_data.get("content_width_default") or "full",
                show_tab_header=dashboard_data.get("show_tab_header", True) is not False,
                open_with_defaults=dashboard_data.get("open_with_defaults") is True,
                show_guide=dashboard_data.get("show_guide", True) is not False,
                guide_intro=dashboard_data.get("guide_intro") or "",
                advanced_viz_controls=dashboard_data.get("advanced_viz_controls") or "popover",
                autofit=bool(dashboard_data.get("autofit", True)),
                brand_theme=cls._exportable_brand_theme(dashboard_data.get("brand_theme")),
                # Tab fields
                is_main_tab=dashboard_data.get("is_main_tab", True),
                tab_order=dashboard_data.get("tab_order", 0),
                main_tab_name=dashboard_data.get("main_tab_name"),
                tab_icon=dashboard_data.get("tab_icon"),
                tab_icon_color=dashboard_data.get("tab_icon_color"),
                tab_group=dashboard_data.get("tab_group"),
                # Dashboard display icon fields
                icon=dashboard_data.get("icon"),
                icon_color=dashboard_data.get("icon_color"),
                icon_variant=dashboard_data.get("icon_variant"),
                workflow_system=dashboard_data.get("workflow_system"),
                # parent_dashboard_tag is not set here - it needs to be resolved separately
                # during export by looking up the parent dashboard title
            ),
            # An export describes what is stored, so a tile config its model has
            # since retired must still come out; only an import is held to it.
            context={"stored_export": True},
        )

    @staticmethod
    def _exportable_viz_config(viz_kind: str | None, config: dict[str, Any]) -> dict[str, Any]:
        """An advanced viz's config as a YAML author would write it.

        A parsed config carries every field, defaults included; written out
        as is, a tile's two meaningful settings drown in a page of defaults. Keys left at their
        model default are dropped (the import puts them back), required ones
        and `viz_kind` are kept. A config its model does not accept (an unknown
        kind, a key the model lacks) is written untouched: the import only puts
        the defaults back for a config it can validate.
        """
        from depictio.models.components.advanced_viz.configs import VizConfig

        models = {m.model_fields["viz_kind"].default: m for m in get_args(get_args(VizConfig)[0])}
        model = models.get(viz_kind or config.get("viz_kind"))
        if model is None:
            return dict(config)
        try:
            model.model_validate({**config, "viz_kind": model.model_fields["viz_kind"].default})
        except ValidationError:
            return dict(config)
        # The kind goes first: the import discriminates the config on it.
        out: dict[str, Any] = {"viz_kind": model.model_fields["viz_kind"].default}
        for key, value in config.items():
            field = model.model_fields[key]
            if key == "viz_kind":
                continue
            if field.is_required():
                out[key] = value
            elif value != field.get_default(call_default_factory=True):
                out[key] = value
        return out

    def to_full(self) -> dict[str, Any]:
        """Convert lite format back to full dashboard dict.

        Returns:
            Full dashboard dictionary ready for MongoDB insertion
        """
        from datetime import datetime

        def build_base_component(comp_dict: dict[str, Any]) -> dict[str, Any]:
            """Build base component with common fields."""
            base: dict[str, Any] = {
                "index": comp_dict.get("index")
                or index_from_tag(comp_dict.get("tag"), self.tag_scope),
                "component_type": comp_dict.get("component_type", "figure"),
                "title": comp_dict.get("title", ""),
                "workflow_tag": comp_dict.get("workflow_tag"),
                "data_collection_tag": comp_dict.get("data_collection_tag"),
                "wf_id": None,
                "dc_id": None,
                "dc_config": {},
                "cols_json": {},
                "parent_index": None,
                "last_updated": datetime.now().isoformat(),
            }
            # Title / description / title_size / title_align are common BaseLiteComponent
            # fields — propagate them uniformly so the React renderer sees them
            # on every tile type (figure, table, multiqc, advanced_viz, …).
            for header_field in ("description", "title_size", "title_align"):
                if comp_dict.get(header_field):
                    base[header_field] = comp_dict[header_field]
            # Catalog provenance. The picker writes `catalog_source` straight into
            # stored_metadata client-side, and the chrome reads it to draw the
            # catalog button and the origin block. A YAML-authored component can
            # declare the same thing, so carry it through: without this an
            # imported dashboard built entirely from catalog outputs claims none.
            # `ai_source` is the same kind of record for the assistant's flows
            # (`{flow, prompt}`), written client-side by the builder and kept
            # here so an import does not strip it.
            for provenance_field in ("catalog_source", "use", "ai_source"):
                if comp_dict.get(provenance_field):
                    base[provenance_field] = comp_dict[provenance_field]
            # A `use:` handle already names the tool and the output it came
            # from, so a component that declares one has strictly more
            # provenance than one the picker produced — and yet it went
            # unbadged, because the chrome reads only `catalog_source`. Derive
            # the one from the other rather than asking authors to write both
            # and keep them in step. An explicit `catalog_source` still wins.
            if base.get("use") and not base.get("catalog_source"):
                # Lazy import: models.dashboards is imported early, and the
                # catalog module pulls the whole entry set in behind it.
                from depictio.models.components.advanced_viz.catalog import (
                    catalog_source_for_use,
                )

                derived = catalog_source_for_use(base["use"])
                if derived:
                    base["catalog_source"] = derived
            return base

        full_dict: dict[str, Any] = {
            "title": self.title,
            "subtitle": self.subtitle,
            "version": 1,
            "icon": self.icon or "mdi:view-dashboard",
            "icon_color": self.icon_color or "orange",
            "icon_variant": self.icon_variant or "filled",
            "workflow_system": self.workflow_system or "none",
            "notes_content": "",
            "is_public": False,
            "permissions": {"owners": [], "editors": [], "viewers": []},
            # Tab support fields
            "is_main_tab": self.is_main_tab,
            "tab_order": self.tab_order,
            "main_tab_name": self.main_tab_name,
            "tab_icon": self.tab_icon,
            "tab_icon_color": self.tab_icon_color,
            "tab_group": self.tab_group,
            # Left-panel section presentation, carried through so the viewer can
            # order sections and render their icons.
            "filter_sections": [s.model_dump() for s in self.filter_sections],
            "grid_sections": [s.model_dump() for s in self.grid_sections],
            "category_colors": self.category_colors,
            "funnel_filtering": self.funnel_filtering,
            "filter_panel_default": self.filter_panel_default,
            "content_width_default": self.content_width_default,
            "show_tab_header": self.show_tab_header,
            "open_with_defaults": self.open_with_defaults,
            "show_guide": self.show_guide,
            "guide_intro": self.guide_intro,
            "advanced_viz_controls": self.advanced_viz_controls,
            "autofit": self.autofit,
            "brand_theme": self.brand_theme.model_dump(exclude_none=True)
            if self.brand_theme
            else None,
            # parent_dashboard_tag is resolved to parent_dashboard_id during import
        }

        if self.dashboard_id:
            full_dict["dashboard_id"] = self.dashboard_id

        full_components = []
        # Set-aside components go through the same conversion, after the placed
        # ones so positions in `self.components` stay valid; they are split off
        # below and get no layout item.
        for comp in [*self.components, *self.set_aside, *self.before_revision]:
            comp_dict = comp if isinstance(comp, dict) else comp.model_dump()

            # Unpack nested layout dict (new format) into flat comp_dict fields
            layout_nested = comp_dict.get("layout", {})
            if layout_nested and isinstance(layout_nested, dict):
                comp_dict = {**comp_dict, **layout_nested}

            # Unpack nested display dict (card/interactive styling) into flat comp_dict fields
            # (A jbrowse tile's `display` is a typed block of its own, kept nested.)
            display_nested = comp_dict.get("display", {})
            if (
                display_nested
                and isinstance(display_nested, dict)
                and comp_dict.get("component_type") != "jbrowse"
            ):
                comp_dict = {**comp_dict, **display_nested}

            full_comp = build_base_component(comp_dict)
            comp_type = comp_dict.get("component_type", "figure")

            # `section` applies to every component type — the left panel groups
            # its interactive controls by it, the main grid groups everything
            # else. Written here rather than per-branch so a new component type
            # can't silently lose it.
            full_comp["section"] = comp_dict.get("section")

            # Sizing intent, for the same reason and in the same place: it
            # applies to every component type and the grid reads it off
            # `stored_metadata`, never off the layout item, react-grid-layout
            # drops keys it does not know on the first drag. Written only when
            # the author set one, so the per-type default stays visible as the
            # absence of a value.
            comp_fit = comp_dict.get("fit")
            if comp_fit in ("auto", "fixed"):
                full_comp["fit"] = comp_fit

            if comp_type == "figure":
                # Support figure_params (new YAML key) and dict_kwargs (legacy/internal)
                figure_params = comp_dict.get("figure_params") or comp_dict.get("dict_kwargs", {})
                full_comp.update(
                    {
                        "visu_type": comp_dict.get("visu_type", "scatter"),
                        "dict_kwargs": figure_params,
                        "mode": comp_dict.get("mode", "ui"),  # Use imported mode (ui/code)
                        "code_content": comp_dict.get("code_content"),  # Preserved for code mode
                        "displayed_data_count": 0,
                        "total_data_count": 0,
                        "was_sampled": False,
                        "filter_applied": False,
                        "max_points": comp_dict.get("max_points"),
                        # Selection filtering fields
                        "selection_enabled": comp_dict.get("selection_enabled", False),
                        "selection_column": comp_dict.get("selection_column"),
                        "font_scale": comp_dict.get("font_scale"),
                    }
                )
                for field in FIGURE_DISPLAY_FIELDS:
                    if comp_dict.get(field) is not None:
                        full_comp[field] = comp_dict[field]

            elif comp_type == "card":
                full_comp.update(
                    {
                        "aggregation": comp_dict.get("aggregation", ""),
                        "column_name": comp_dict.get("column_name", ""),
                        "column_type": comp_dict.get("column_type", "float64"),
                        "value": None,
                        "aggregations": comp_dict.get("aggregations"),
                        "filter_expr": comp_dict.get("filter_expr"),
                        # Multi-metric layout style — see
                        # ``CardLiteComponent.secondary_layout`` for the full
                        # list. Everything past the distribution layouts
                        # (vertical / compact / box_plot) needs extra config
                        # fields plumbed through:
                        "secondary_layout": comp_dict.get("secondary_layout", "vertical"),
                        "breakdown_col": comp_dict.get("breakdown_col"),
                        "top_n_count": comp_dict.get("top_n_count", 3),
                        "coverage_max": comp_dict.get("coverage_max"),
                        "threshold_value": comp_dict.get("threshold_value"),
                        "threshold_direction": comp_dict.get("threshold_direction", "min"),
                        "threshold_warn": comp_dict.get("threshold_warn"),
                        "attrition_cols": comp_dict.get("attrition_cols") or [],
                        "trend_col": comp_dict.get("trend_col"),
                        "follow_region_filter": bool(comp_dict.get("follow_region_filter")),
                    }
                )
                for f in [
                    "icon_name",
                    "icon_color",
                    "title_color",
                    "title_font_size",
                    "value_font_size",
                    "icon_style",
                    "caption",
                    "variant",
                    "link",
                    "decimals",
                    "format",
                ]:
                    # `decimals: 0` is a real setting, not an empty one.
                    if comp_dict.get(f) or (f == "decimals" and comp_dict.get(f) == 0):
                        full_comp[f] = comp_dict[f]

            elif comp_type == "interactive":
                full_comp.update(
                    {
                        "interactive_component_type": comp_dict.get(
                            "interactive_component_type", ""
                        ),
                        "column_name": comp_dict.get("column_name", ""),
                        "column_type": comp_dict.get("column_type", "object"),
                        "value": None,
                        # Declared defaults travel as ``default_state``, which the
                        # viewer seeds its initial filter state from.
                        "default_state": (
                            {"default_range": list(comp_dict["default_range"])}
                            if comp_dict.get("default_range") is not None
                            else {"default_value": comp_dict["default_value"]}
                            if comp_dict.get("default_value") is not None
                            else None
                        ),
                        "filter_expr": comp_dict.get("filter_expr"),
                        # Layout / grouping carried through from the lite model so
                        # the React viewer can bucket components into the top panel
                        # or grouped Paper. Default placement is 'left'.
                        "placement": comp_dict.get("placement", "left"),
                        "group": comp_dict.get("group"),
                        "timescale": comp_dict.get("timescale"),
                        "show_marks": comp_dict.get("show_marks"),
                        "show_mark_labels": comp_dict.get("show_mark_labels"),
                        "show_histogram": comp_dict.get("show_histogram"),
                        # Slider comparison (gte when absent); read by
                        # deltatables_utils when the filter is applied.
                        "slider_mode": comp_dict.get("slider_mode"),
                    }
                )
                # Written only when on, so stored components that never set it
                # keep their shape (and their snapshot hash).
                if comp_dict.get("option_cards"):
                    full_comp["option_cards"] = _option_cards_payload(comp_dict["option_cards"])
                if comp_dict.get("order_by"):
                    full_comp["order_by"] = comp_dict["order_by"]
                if comp_dict.get("always_selected"):
                    full_comp["always_selected"] = True
                    if comp_dict.get("default_by"):
                        full_comp["default_by"] = comp_dict["default_by"]
                        if comp_dict.get("default_order") == "asc":
                            full_comp["default_order"] = "asc"
                    if comp_dict.get("banner_facts"):
                        full_comp["banner_facts"] = _banner_facts_payload(comp_dict["banner_facts"])
                for f in ["title_size", "custom_color", "icon_name", "strip_label"]:
                    if comp_dict.get(f):
                        full_comp[f] = comp_dict[f]
                if comp_dict.get("strip_icon") is not None:
                    full_comp["strip_icon"] = bool(comp_dict["strip_icon"])

            elif comp_type == "table":
                full_comp.update(
                    {
                        "columns": comp_dict.get("columns", []),
                        "page_size": comp_dict.get("page_size", 100),
                        "sortable": comp_dict.get("sortable", True),
                        "filterable": comp_dict.get("filterable", True),
                        # Compact row/header heights in the React TableRenderer.
                        "compact": comp_dict.get("compact", False),
                        # Row selection filtering fields
                        "row_selection_enabled": comp_dict.get("row_selection_enabled", False),
                        "row_selection_column": comp_dict.get("row_selection_column"),
                        "row_selection_mode": comp_dict.get("row_selection_mode", "multiple"),
                    }
                )
                for f in ["description", "title_size", "title_align"]:
                    if comp_dict.get(f):
                        full_comp[f] = comp_dict[f]

            elif comp_type == "image":
                # s3_base_folder regeneration: fetch from DC config if not provided
                s3_base_folder = comp_dict.get("s3_base_folder")
                if not s3_base_folder:
                    # Regenerate from dc_config if available
                    dc_config = full_comp.get("dc_config", {})
                    dc_specific_props = dc_config.get("dc_specific_properties", {})
                    s3_base_folder = dc_specific_props.get("s3_base_folder")

                full_comp.update(
                    {
                        "image_column": comp_dict.get("image_column", ""),
                        "s3_base_folder": s3_base_folder,  # Will be None if not found
                        "thumbnail_size": comp_dict.get("thumbnail_size", 150),
                        "columns": comp_dict.get("columns", 4),
                        "max_images": comp_dict.get("max_images", 20),
                    }
                )

            elif comp_type == "jbrowse":
                for f in _JBROWSE_FIELDS:
                    full_comp[f] = comp_dict.get(f, _JBROWSE_DEFAULTS.get(f))
                # Only the settings the YAML sets: the model dump carries every
                # unset one as null.
                if isinstance(full_comp.get("color_scale"), dict):
                    full_comp["color_scale"] = _without_nulls(full_comp["color_scale"]) or None
                if isinstance(full_comp.get("display"), dict):
                    full_comp["display"] = {
                        k: v for k, v in full_comp["display"].items() if v is not None
                    } or None
                # Written only when it floats, like an advanced viz's: a stored
                # grid tile keeps its shape. The layout loop below reads
                # `placement` to give a floating tile no grid slot.
                if comp_dict.get("placement") == "floating":
                    full_comp["placement"] = "floating"
                    full_comp["floating_initial_state"] = (
                        comp_dict.get("floating_initial_state") or "compact"
                    )

            elif comp_type == "map":
                _MAP_FULL_DEFAULTS: dict[str, Any] = {
                    "map_type": "scatter_map",
                    "lat_column": None,
                    "lon_column": None,
                    "color_column": None,
                    "size_column": None,
                    "hover_columns": [],
                    "text_column": None,
                    "map_style": "open-street-map",
                    "default_zoom": None,
                    "default_center": None,
                    "opacity": 1.0,
                    "size_max": 15,
                    "z_column": None,
                    "radius": None,
                    "selection_enabled": False,
                    "selection_column": None,
                    "title": None,
                    "dict_kwargs": {},
                    "locations_column": None,
                    "featureidkey": "id",
                    "geojson_data": None,
                    "geojson_url": None,
                    "geojson_dc_id": None,
                    "geojson_dc_tag": None,
                    "choropleth_aggregation": None,
                    "color_continuous_scale": None,
                    "range_color": None,
                    "placement": "grid",
                    "floating_initial_state": "compact",
                }
                for field, default in _MAP_FULL_DEFAULTS.items():
                    full_comp[field] = comp_dict.get(field, default)
                full_comp.update(
                    {
                        "displayed_data_count": 0,
                        "total_data_count": 0,
                        "was_sampled": False,
                        "filter_applied": False,
                    }
                )

            elif comp_type == "multiqc":
                for f in ["selected_module", "selected_plot"]:
                    if comp_dict.get(f):
                        full_comp[f] = comp_dict[f]

            elif comp_type == "advanced_viz":
                # Carry through the viz_kind + per-kind config block. The React
                # renderer dispatches on viz_kind; without it the tile renders
                # as "advanced_viz (unknown kind)" with no payload fetch.
                viz_kind = comp_dict.get("viz_kind") or (comp_dict.get("config", {}) or {}).get(
                    "viz_kind"
                )
                cfg = comp_dict.get("config") or {}
                # Mirror viz_kind into config so downstream consumers that read
                # only one of the two locations both see the same value.
                if viz_kind and not cfg.get("viz_kind"):
                    cfg = {**cfg, "viz_kind": viz_kind}
                full_comp["viz_kind"] = viz_kind
                full_comp["config"] = cfg
                # The card header, as a figure carries it (see from_full).
                for field in ADVANCED_VIZ_DISPLAY_FIELDS:
                    if comp_dict.get(field) is not None:
                        full_comp[field] = comp_dict[field]
                # A tile lifted into the floating panel. Written only when it
                # floats, unlike a map's always-present pair: every stored advanced
                # viz that never set it keeps its shape, and with it its snapshot
                # hash. The layout loop below reads `placement` to give a floating
                # tile no grid slot.
                if comp_dict.get("placement") == "floating":
                    full_comp["placement"] = "floating"
                    full_comp["floating_initial_state"] = (
                        comp_dict.get("floating_initial_state") or "compact"
                    )

            elif comp_type == "highlight":
                # Rendered by HighlightBlock.tsx, which looks the figure up on
                # its tab; nothing here binds to data.
                for field in (*HIGHLIGHT_SOURCE_FIELDS, *FIGURE_DISPLAY_FIELDS):
                    if comp_dict.get(field) is not None:
                        full_comp[field] = comp_dict[field]

            elif comp_type == "text":
                # Section-header text tile: TextRenderer.tsx reads `order` (H1-H6),
                # `alignment`, `vertical_alignment`, `body`, and inherits `title`
                # from the base.
                order = comp_dict.get("order", 1)
                try:
                    order_int = max(1, min(6, int(order)))
                except (TypeError, ValueError):
                    order_int = 1
                full_comp["order"] = order_int
                full_comp["alignment"] = comp_dict.get("alignment", "left")
                full_comp["vertical_alignment"] = comp_dict.get("vertical_alignment", "center")
                full_comp["body"] = comp_dict.get("body", "")
                full_comp["surface"] = comp_dict.get("surface", "none")
                full_comp["accent"] = comp_dict.get("accent")
                full_comp["logo"] = comp_dict.get("logo")
                full_comp["logo_dark"] = comp_dict.get("logo_dark")
                # The import resolves each value's `dc` to `dc_id` / `wf_id`.
                text_values = exportable_text_values(comp_dict.get("values"))
                if text_values:
                    full_comp["values"] = text_values

            full_components.append(full_comp)

        aside_end = len(self.components) + len(self.set_aside)
        full_before = full_components[aside_end:]
        full_set_aside = full_components[len(self.components) : aside_end]
        full_components = full_components[: len(self.components)]

        # A record card's `linked_component` is written as a tag, but selection
        # filters carry the emitting component's `index`, and a tag is not
        # stored at all. Rewrite it to the index now that every component has
        # one; `full_components` is positional with `self.components`.
        from depictio.models.components.advanced_viz.record_link import (
            resolve_linked_components,
        )

        for card_pos, source_pos in resolve_linked_components(self._component_dicts()).items():
            card = full_components[card_pos]
            card["config"] = {
                **(card.get("config") or {}),
                "linked_component": full_components[source_pos]["index"],
            }

        full_dict["stored_metadata"] = full_components
        full_dict["set_aside_metadata"] = full_set_aside
        full_dict["before_revision_metadata"] = full_before

        # Generate layout using split-panel system:
        # - interactive components → left_panel_layout_data (w=1, static=False)
        # - all other components → right_panel_layout_data (cards static=True, others resizable)
        from depictio.models.yaml_serialization.utils import auto_generate_layout

        left_panel_layout_data: list[dict[str, Any]] = []
        right_panel_layout_data: list[dict[str, Any]] = []
        left_auto_y = 0
        right_auto_y = 0

        for idx, comp in enumerate(full_components):
            comp_obj = self.components[idx]
            comp_dict = comp_obj if isinstance(comp_obj, dict) else comp_obj.model_dump()
            comp_type = comp.get("component_type", "figure")

            # Components lifted out of the grid get no layout item at all: the
            # React shell lays them out itself. 'top' is the Timeline in the
            # TopPanel, 'floating' is a map in the floating panel. Skipping
            # before the auto-layout below also keeps them from consuming a
            # vertical slot the grid would then render as a gap.
            if comp.get("placement") in ("top", "floating"):
                continue

            # Extract x/y/w/h from nested layout (new format), flat fields (legacy), or auto-generate
            layout_nested = comp_dict.get("layout", {})
            if layout_nested and isinstance(layout_nested, dict):
                x = layout_nested.get("x", 0)
                y = layout_nested.get("y", 0)
                w = layout_nested.get("w", 6)
                h = layout_nested.get("h", 4)
            elif all(key in comp_dict for key in ["x", "y", "w", "h"]):
                x = comp_dict["x"]
                y = comp_dict["y"]
                w = comp_dict["w"]
                h = comp_dict["h"]
            else:
                # Auto-generate position based on panel
                if comp_type == "interactive":
                    x, w, h = 0, 1, 3
                    y = left_auto_y
                    left_auto_y += h
                else:
                    auto = auto_generate_layout(idx, comp_type)
                    x, y, w, h = auto["x"], right_auto_y, auto["w"], auto["h"]
                    right_auto_y += h

            # Build layout item -- static and resizeHandles inferred from component type
            layout_item: dict[str, Any] = {
                "i": f"box-{comp['index']}",
                "x": x,
                "y": y,
                "w": w,
                "h": h,
                "static": comp_type == "card",
            }
            if comp_type not in ("interactive", "card"):
                layout_item["resizeHandles"] = ["se", "s", "e", "sw", "w"]

            if comp_type == "interactive":
                left_panel_layout_data.append(layout_item)
            else:
                right_panel_layout_data.append(layout_item)

        full_dict["stored_layout_data"] = []
        full_dict["left_panel_layout_data"] = left_panel_layout_data
        full_dict["right_panel_layout_data"] = right_panel_layout_data
        full_dict["tmp_children_data"] = []
        full_dict["stored_children_data"] = []
        full_dict["buttons_data"] = {
            "unified_edit_mode": True,
            "add_components_button": {"count": 0},
        }

        return full_dict


class DashboardData(MongoModel):
    """Full dashboard model with MongoDB and auth fields.

    Extends DashboardDataLite with:
    - MongoDB document fields (id, project_id, dashboard_id)
    - Permissions (owners, editors, viewers)
    - Versioning and timestamps
    - Tab support
    """

    dashboard_id: PyObjectId
    version: int = 1
    tmp_children_data: list | None = []
    stored_layout_data: list = []
    stored_children_data: list = []
    stored_metadata: list = []
    # Valid components the composer set aside instead of placing. Content, like
    # `stored_metadata`, but with no layout item: the viewer shows them as
    # thumbnails and the editor moves one into `stored_metadata` to add it back.
    set_aside_metadata: list = []
    # Revised tiles as they were before the revision (tag `<live tag>--before`);
    # content like `set_aside_metadata`, no layout item.
    before_revision_metadata: list = []
    stored_edit_dashboard_mode_button: list = []
    # Dual-panel layout storage (for left/right grid layouts)
    left_panel_layout_data: list = []
    right_panel_layout_data: list = []
    # Left-panel filter section presentation. Empty for dashboards saved before
    # sections existed, which renders exactly as it did then.
    filter_sections: list[FilterSectionSpec] = []
    grid_sections: list[FilterSectionSpec] = []
    # Column -> value -> colour. None for dashboards that pin no colours, which
    # then draw categories from the brand colorway exactly as before.
    category_colors: dict[str, dict[str, str]] | None = None

    @field_validator("category_colors", mode="before")
    @classmethod
    def _drop_unresolved_auto_colors(cls, value: Any) -> Any:
        """A stored dashboard never carries `"*": "auto"`: the import resolves it
        from the data, and whatever it could not resolve goes here."""
        return strip_auto_category_colors(value)

    # Funnel filtering (issue #939). On by default; authors opt out per
    # dashboard from the settings drawer.
    funnel_filtering: bool = True
    # Initial left-panel state before the viewer has toggled it.
    filter_panel_default: Literal["open", "collapsed"] = "open"
    # Initial page width before the viewer has picked one.
    content_width_default: Literal["full", "wide", "comfortable", "compact"] = "full"
    # Whether the tab's name is drawn above its canvas.
    show_tab_header: bool = True
    # Whether a visit starts from the declared filter defaults.
    open_with_defaults: bool = False
    # The Guide page and its author note. Read from the main tab for the
    # whole family; a child tab's own copy is ignored.
    show_guide: bool = True
    guide_intro: str = ""
    # Label columns shared on the dashboard: every reader sees them as
    # read-only groups. Read from the main tab for the whole family, and
    # written only by `PUT /dashboards/annotations/{id}/shared` (never by
    # `/save`). Plain dicts in the `AnnotationColumn` shape, which that route
    # validates; typed loosely here so a stored ObjectId-looking value can
    # never make a dashboard unloadable.
    shared_labels: list[dict[str, Any]] = []
    # Dashboard-wide default for where advanced-viz tiles draw their controls.
    # `popover` for every dashboard saved before this existed, which is what
    # they already did; a tile's own `controls_placement` still wins.
    advanced_viz_controls: Literal["popover", "rail", "header"] = "popover"
    # Content-aware tile heights. True for every dashboard saved before this
    # existed: the per-type defaults leave figures and MultiQC panels at their
    # stored height, and the types that do fit only grow unless the reader can
    # see them change. False pins every tile to its stored height.
    autofit: bool = True
    # Dashboard-level brand override (logo, palette, surfaces, figure
    # defaults). None for dashboards saved before the feature existed — those
    # inherit the instance branding exactly as they did before.
    brand_theme: BrandTheme | None = None
    # Provenance of an AI-drafted dashboard. None for every hand-made
    # dashboard. The editor's autosave never writes it (see save_dashboard),
    # so a stored value survives editing untouched.
    ai_generation: AIGenerationInfo | None = None

    @model_validator(mode="before")
    @classmethod
    def _fold_legacy_appearance(cls, data: Any) -> Any:
        """Read the two appearance fields that predate `brand_theme`.

        `logo_url` and `plot_theme` were separate top-level fields before the
        brand theme absorbed them. The model forbids extras, so a document
        still carrying them would fail to load and take the whole dashboard
        down with a 500 rather than just losing its colours.
        """
        if not isinstance(data, dict):
            return data
        if "logo_url" not in data and "plot_theme" not in data:
            return data

        data = dict(data)
        theme = dict(data.get("brand_theme") or {})
        logo_url = data.pop("logo_url", None)
        plot_theme = data.pop("plot_theme", None)
        if logo_url and not theme.get("logo_url"):
            theme["logo_url"] = logo_url
            theme.setdefault("logo_mode", "custom")
        if isinstance(plot_theme, dict) and not theme.get("plots"):
            plots = {k: v for k, v in plot_theme.items() if k in ("template", "colorway")}
            if plots:
                theme["plots"] = plots
        data["brand_theme"] = theme or None
        return data

    buttons_data: dict = {
        "unified_edit_mode": True,  # Default edit mode ON for dashboard owners
        "add_components_button": {"count": 0},
    }
    stored_add_button: dict = {"count": 0}
    title: str
    subtitle: str = ""
    icon: str = "mdi:view-dashboard"
    icon_color: str = "orange"
    icon_variant: str = "filled"
    workflow_system: str = "none"
    notes_content: str = ""
    permissions: Permission
    is_public: bool = False
    last_saved_ts: str = ""
    # Creation timestamp, UTC, "%Y-%m-%d %H:%M:%S". Stamped once on insert and
    # never overwritten by saves, so it stays distinct from `last_saved_ts`.
    # Empty on legacy documents — the API backfills it from the ObjectId.
    creation_time: str = ""
    # Set by the screenshot worker when the thumbnail PNGs land on disk. Used
    # purely as a cache-buster for the listing thumbnails; deliberately separate
    # from `last_saved_ts` so a background screenshot never looks like an edit.
    screenshot_ts: str = ""
    project_id: PyObjectId

    # Tab support (backward compatible)
    is_main_tab: bool = True
    parent_dashboard_id: Optional[PyObjectId] = None
    tab_order: int = 0
    main_tab_name: Optional[str] = None  # Custom name for main tab (defaults to "Main" if None)
    tab_icon: Optional[str] = None  # Icon for child tabs (e.g., "mdi:chart-bar")
    tab_icon_color: Optional[str] = None  # Color for tab icon
    tab_group: Optional[str] = None  # Sidebar category for child tabs (None = ungrouped)
    parent_dashboard_title: Optional[str] = (
        None  # Populated at runtime for child tabs (header display)
    )
    project_realtime: Optional[dict] = (
        None  # Populated at runtime from the parent project's realtime config
    )
    inherited_brand_theme: Optional[dict] = (
        None  # Populated at runtime for a child tab: its main tab's brand_theme
    )
    inherited_category_colors: Optional[dict] = (
        None  # Populated at runtime for a child tab: its main tab's category_colors
    )
    published_lock: Optional[dict] = (
        None  # Populated at runtime from the project's published lock; never stored
    )
    # Stable origin of an imported dashboard (e.g. "nf-core/rnaseq:dashboards/base.yaml"),
    # set by the YAML import so a refresh finds the dashboard it made even after a
    # rename. Server-owned: DashboardDataLite does not have it, so YAML files and
    # exports never carry it, and a save from the viewer cannot change it. None for
    # dashboards built in the viewer and for those imported before it existed.
    source_key: Optional[str] = None
    # The template revision this dashboard was last imported from (id, version,
    # date). Server-owned like `source_key`: not in DashboardDataLite, so YAML
    # files and exports never carry it, and a viewer save cannot change it.
    # Provenance rather than content, so it is in SNAPSHOT_PROVENANCE_FIELDS and a
    # re-import that only moves it records no version. None for dashboards built
    # in the viewer, imported from a plain file, or imported before it existed.
    template_origin: Optional[DashboardTemplateOrigin] = None

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
    )

    @field_serializer("permissions")
    def serialize_permissions(self, permissions: Permission) -> dict[str, Any]:
        return permissions.model_dump()

    @field_serializer("project_id")
    def serialize_project_id(self, project_id: PyObjectId) -> str:
        return str(project_id)

    @field_serializer("dashboard_id")
    def serialize_dashboard_id(self, dashboard_id: PyObjectId) -> str:
        return str(dashboard_id)

    @field_serializer("parent_dashboard_id")
    def serialize_parent_dashboard_id(
        self, parent_dashboard_id: Optional[PyObjectId]
    ) -> Optional[str]:
        return str(parent_dashboard_id) if parent_dashboard_id else None

    @field_serializer("stored_metadata", "set_aside_metadata", "before_revision_metadata")
    def serialize_stored_metadata(self, stored_metadata: list) -> list:
        return convert_objectid_to_str(stored_metadata)

    def to_lite(self) -> DashboardDataLite:
        """Convert to lightweight model for export.

        Returns:
            DashboardDataLite with only user-definable fields
        """
        return DashboardDataLite.from_full(self.model_dump())

    def to_yaml(self) -> str:
        """Export this dashboard to a YAML string.

        Returns:
            YAML string representation of the dashboard
        """
        return self.to_lite().to_yaml()

    def to_yaml_file(self, filepath: str | Path) -> Path:
        """Export this dashboard to a YAML file.

        Args:
            filepath: Destination file path

        Returns:
            Path to the written file
        """
        return self.to_lite().to_yaml_file(filepath)

    @classmethod
    def from_yaml(cls, yaml_content: str, **defaults: Any) -> "DashboardData":
        """Create a DashboardData instance from YAML string.

        Args:
            yaml_content: YAML string content
            **defaults: Default values for required fields (project_id, permissions, etc.)

        Returns:
            DashboardData instance

        Raises:
            ValueError: If YAML is invalid or required fields missing
        """
        lite = DashboardDataLite.from_yaml(yaml_content)
        data = lite.to_full()

        # Merge defaults
        for key, value in defaults.items():
            if key not in data or data[key] is None:
                data[key] = value

        # Ensure required fields
        if "project_id" not in data:
            raise ValueError("project_id is required for DashboardData")
        if "permissions" not in data:
            raise ValueError("permissions is required for DashboardData")
        if "dashboard_id" not in data:
            data["dashboard_id"] = PyObjectId()

        return cls.model_validate(data)

    @classmethod
    def from_yaml_file(cls, filepath: str | Path, **defaults: Any) -> "DashboardData":
        """Create a DashboardData instance from a YAML file.

        Args:
            filepath: Source YAML file path
            **defaults: Default values for required fields

        Returns:
            DashboardData instance

        Raises:
            FileNotFoundError: If file doesn't exist
            ValueError: If file content is invalid
        """
        content = Path(filepath).read_text(encoding="utf-8")
        return cls.from_yaml(content, **defaults)

    def to_dict_yaml_safe(self) -> dict[str, Any]:
        """Convert to a dictionary suitable for YAML serialization.

        All ObjectIds and datetime objects are converted to strings.

        Returns:
            Dictionary with JSON/YAML serializable values
        """
        return convert_objectid_to_str(self.model_dump())
