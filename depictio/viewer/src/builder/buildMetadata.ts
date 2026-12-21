/**
 * Translates the in-flight builder state into a persisted stored_metadata
 * dict matching the canonical schemas under depictio/models/components/.
 *
 * Each per-type branch produces exactly the keys that the corresponding
 * `save_*_to_dashboard()` helper in depictio/dash/modules/* writes today,
 * so no Pydantic validation regressions on POST /dashboards/save.
 */
import type { FigureAnnotations, FigureReferenceLine, StoredMetadata } from 'depictio-react-core';
import {
  defaultInteractiveTitle,
  normalizeCardVariant,
  normalizeFigureStyle,
  readMultiqcSelection,
} from 'depictio-react-core';
import type { BuilderState } from './store/useBuilderStore';
import { autoCardTitle } from './card/cardTitle';
import { normalizeTableFormat, type TableFormatConfig } from './table/tableFormatConfig';
import { buildAdvancedVizConfigBlob, mergedPresetConfig } from './advanced_viz/configBlob';

/** Augment an unknown record with type-narrowing safety. */
function as<T extends Record<string, unknown>>(v: unknown): T {
  return (v || {}) as T;
}

export function buildMetadata(state: BuilderState): StoredMetadata {
  const base: StoredMetadata = {
    index: state.componentId!,
    component_type: state.componentType!,
    wf_id: state.wfId || undefined,
    dc_id: state.dcId || undefined,
    project_id: state.projectId || undefined,
    // Set here rather than in each per-type branch: `section` lives on the base
    // component model, `PlacementSection` is offered by every builder, and
    // `base` is spread after `existing` everywhere — so the picker's choice
    // always wins, including clearing it back to unsectioned. Empty string from
    // a cleared Select means "no section", which must persist as undefined.
    section: as<{ section?: string }>(state.config).section?.trim() || undefined,
    last_updated: new Date().toISOString(),
    // Persist catalog origin so the dashboard can show a "from catalog" badge.
    // Preserved through edits via the ...existing spread in per-type builders.
    ...(state.catalogSource ? { catalog_source: state.catalogSource } : {}),
    // The tile's info popover ("About this component"). A catalog render seeds
    // it; set on the base so every component type keeps it, not only cards.
    ...(as<{ description?: string | null }>(state.config).description?.trim()
      ? { description: as<{ description?: string }>(state.config).description!.trim() }
      : {}),
  };
  // For edit mode, preserve any existing keys we don't explicitly set
  // (e.g. parent_index, panel, dc_config caches).
  const existing = state.existing ? { ...state.existing } : {};

  switch (state.componentType) {
    case 'card':
      return buildCard(state, base, existing);
    case 'figure':
      return buildFigure(state, base, existing);
    case 'interactive':
      return buildInteractive(state, base, existing);
    case 'table':
      return buildTable(state, base, existing);
    case 'multiqc':
      return buildMultiqc(state, base, existing);
    case 'image':
      return buildImage(state, base, existing);
    case 'map':
      return buildMap(state, base, existing);
    case 'jbrowse':
      return buildJBrowse(state, base, existing);
    case 'text':
      return buildText(state, base, existing);
    case 'advanced_viz':
      return buildAdvancedViz(state, base, existing);
    case 'highlight':
      return buildHighlight(state, base, existing);
    default:
      return { ...existing, ...base };
  }
}

function clampOrder(v: unknown): 1 | 2 | 3 | 4 | 5 | 6 {
  const n = typeof v === 'number' ? v : Number(v);
  if (!Number.isFinite(n)) return 1;
  const t = Math.trunc(n);
  if (t < 1) return 1;
  if (t > 6) return 6;
  return t as 1 | 2 | 3 | 4 | 5 | 6;
}

// ---- per-type --------------------------------------------------------------

function buildCard(
  state: BuilderState,
  base: StoredMetadata,
  existing: Record<string, unknown>,
): StoredMetadata {
  const c = as<{
    title?: string;
    column_name?: string;
    column_type?: string;
    aggregation?: string;
    aggregations?: string[] | null;
    secondary_layout?:
      | 'vertical'
      | 'compact'
      | 'box_plot'
      | 'top_n'
      | 'coverage'
      | 'concentration'
      | 'composition'
      | 'donut'
      | 'histogram'
      | 'threshold'
      | 'completeness'
      | 'attrition';
    breakdown_col?: string | null;
    trend_col?: string | null;
    coverage_max?: number | null;
    top_n_count?: number;
    threshold_value?: number | null;
    threshold_direction?: string;
    threshold_warn?: number | null;
    attrition_cols?: string[] | null;
    background_color?: string;
    title_color?: string;
    icon_name?: string;
    title_font_size?: string;
    variant?: string | null;
    caption?: string | null;
    decimals?: number | null;
    format?: string | null;
    link?: string | null;
    description?: string | null;
  }>(state.config);
  // `format` wins over `decimals` (and YAML validation refuses the pair), so a
  // card with a format saves no `decimals`.
  const format = c.format?.trim() || undefined;
  const title =
    (c.title && c.title.trim()) ||
    autoCardTitle(c.aggregation, c.column_name, c.column_type);
  return {
    ...existing,
    ...base,
    title,
    column_name: c.column_name,
    column_type: c.column_type,
    aggregation: c.aggregation,
    // Multi-metric block — only persist when the user picked a non-default
    // layout. ``null`` is the wire-level "no extras" signal the dashboard
    // renderer + server check; ``undefined`` would be stripped by JSON and
    // confuse the bulk_compute path. The StoredMetadata interface types
    // these loosely (``string[]`` etc.), so cast through ``as unknown`` to
    // satisfy the typeguard without widening the public type.
    aggregations: (c.aggregations ?? null) as unknown as string[] | undefined,
    secondary_layout: c.secondary_layout ?? 'vertical',
    breakdown_col: (c.breakdown_col ?? null) as unknown as string | undefined,
    // The trend layout's ordered axis; without it a trend card renders no line.
    trend_col: (c.trend_col ?? null) as unknown as string | undefined,
    coverage_max: (c.coverage_max ?? null) as unknown as number | undefined,
    top_n_count: typeof c.top_n_count === 'number' ? c.top_n_count : 3,
    // QC layouts. Same ``null``-not-``undefined`` rule as the block above: the
    // server distinguishes "no threshold set" from "field absent".
    threshold_value: (c.threshold_value ?? null) as unknown as number | undefined,
    threshold_direction: (c.threshold_direction ?? 'min') as unknown as string | undefined,
    threshold_warn: (c.threshold_warn ?? null) as unknown as number | undefined,
    attrition_cols: (c.attrition_cols ?? []) as unknown as string[] | undefined,
    background_color: c.background_color || '',
    title_color: c.title_color || '',
    icon_name: c.icon_name || 'mdi:chart-line',
    title_font_size: (c.title_font_size as 'xs' | 'sm' | 'md' | 'lg' | 'xl') || 'md',
    // Display block. Set after `...existing` even when empty: undefined drops
    // the key, so clearing a field in the form clears it on the saved card
    // rather than letting the previous value ride through.
    // Any known style, `default` included: the builder only stores `default`
    // to opt a card out of its section's style. An unknown value is dropped
    // rather than saved as a style no renderer draws.
    variant: normalizeCardVariant(c.variant) ?? undefined,
    caption: c.caption?.trim() || undefined,
    format,
    decimals: !format && typeof c.decimals === 'number' ? c.decimals : undefined,
    link: c.link?.trim() || undefined,
    description: c.description?.trim() || undefined,
  };
}

/**
 * The tile's look, as the "Card header & style" section sets it: the same in
 * both modes, since it sits on the metadata rather than in the Plotly kwargs.
 * Every key is written, an empty field as undefined, so clearing a field in
 * the builder clears it on the saved figure instead of `existing` keeping it.
 */
function figureDisplay(config: unknown): Partial<StoredMetadata> {
  const c = as<{
    title?: string;
    subtitle?: string;
    figure_style?: string | null;
    icon_name?: string | null;
    icon_color?: string | null;
    hide_legend?: boolean | null;
    link?: string | null;
    caption?: string | null;
  }>(config);
  return {
    title: c.title?.trim() || undefined,
    subtitle: c.subtitle?.trim() || undefined,
    figure_style: normalizeFigureStyle(c.figure_style) ?? undefined,
    icon_name: c.icon_name || undefined,
    icon_color: c.icon_color || undefined,
    hide_legend: c.hide_legend ? true : undefined,
    link: c.link?.trim() || undefined,
    caption: c.caption?.trim() || undefined,
  };
}

function buildFigure(
  state: BuilderState,
  base: StoredMetadata,
  existing: Record<string, unknown>,
): StoredMetadata {
  // Cross-filtering toggle lives on the figure config (not dict_kwargs) since
  // it applies to both UI and code modes — keys match the renderer's reads in
  // packages/depictio-react-core/src/components/ComponentRenderer.tsx
  // (selection_enabled / scatter_selection source).
  const c = as<{
    selection_enabled?: boolean;
    selection_column?: string;
    max_points?: number | null;
    reference_lines?: FigureReferenceLine[] | null;
    annotations?: FigureAnnotations | null;
  }>(state.config);
  const maxPoints = typeof c.max_points === 'number' ? c.max_points : null;
  const display = figureDisplay(state.config);
  // Guide lines (a fixed cut-off, or a median of this table computed by the
  // server builder): from the catalog render that seeded the config, else the
  // ones the edited figure already had. A UI-mode field only.
  const referenceLines =
    c.reference_lines ?? (existing.reference_lines as FigureReferenceLine[] | undefined);
  // Its automatic marks block, by the same rule. UI mode only: the model
  // refuses it on a code figure.
  const annotations = c.annotations ?? (existing.annotations as FigureAnnotations | undefined);
  if (state.figureMode === 'code') {
    return {
      ...existing,
      ...base,
      ...display,
      mode: 'code',
      code_content: state.codeContent,
      visu_type: state.visuType, // hint for renderers
      // dict_kwargs intentionally cleared in code mode
      dict_kwargs: {},
      reference_lines: undefined,
      annotations: undefined,
      selection_enabled: Boolean(c.selection_enabled),
      selection_column: c.selection_column,
    };
  }
  return {
    ...existing,
    ...base,
    ...display,
    mode: 'ui',
    visu_type: state.visuType,
    dict_kwargs: state.dictKwargs,
    ...(Array.isArray(referenceLines) && referenceLines.length
      ? { reference_lines: referenceLines }
      : {}),
    ...(annotations ? { annotations } : {}),
    code_content: null,
    selection_enabled: Boolean(c.selection_enabled),
    selection_column: c.selection_column,
    max_points: maxPoints,
  };
}

/** Exported so the interactive builder's live preview is fed the metadata the
 *  save will write, not a look-alike. */
export function buildInteractive(
  state: BuilderState,
  base: StoredMetadata,
  existing: Record<string, unknown>,
): StoredMetadata {
  const c = as<{
    interactive_component_type?: string;
    column_name?: string;
    column_type?: string;
    title?: string;
    color?: string;
    icon_name?: string;
    section?: string;
    group?: string;
    placement?: string;
    show_marks?: boolean;
    show_mark_labels?: boolean;
    strip_label?: string;
    strip_icon?: boolean;
    show_histogram?: boolean;
    always_selected?: boolean;
    multiple?: boolean;
    default_by?: string;
    default_order?: 'asc' | 'desc';
    banner_facts?: StoredMetadata['banner_facts'];
    placeholder?: string;
    case_sensitive?: boolean;
    match_mode?: 'regex' | 'contains';
  }>(state.config);
  // Mirror Dash design_interactive: the form surfaces only the basics, no
  // default value/range, marks, or scale. Those are derived at render time.
  // The fallback title is the viewer's own default, so an author who leaves the
  // field empty gets the same string the renderer would have shown.
  // No `title_size`: interactive titles render at one fixed size so the Filters
  // panel stays uniform (see `components/interactive/frame.tsx`).
  const title =
    (c.title && c.title.trim()) ||
    defaultInteractiveTitle(c.interactive_component_type, c.column_name);
  // `placement: 'top'` is allow-listed to Timeline and SegmentedControl in the Pydantic model
  // (validate_placement in depictio/models/components/lite.py). Clamp here so
  // switching an existing top-placed Timeline to another variant can't save a
  // component the backend will then reject.
  const placement =
    c.placement === 'top' &&
    (c.interactive_component_type === 'Timeline' || c.interactive_component_type === 'SegmentedControl')
      ? 'top'
      : 'left';
  return {
    ...existing,
    ...base,
    interactive_component_type: c.interactive_component_type,
    column_name: c.column_name,
    column_type: c.column_type,
    title,
    color: c.color ?? '',
    // The renderers read `icon_color`, then `color`, then `custom_color` (see
    // `interactiveAccentRaw`), so a stale one of the other two would outrank
    // the colour picked here. Writing all three keeps the saved dashboard on
    // the colour the preview showed; `custom_color` is also the key a YAML
    // export carries.
    icon_color: c.color || undefined,
    custom_color: c.color || undefined,
    icon_name: c.icon_name ?? 'bx:slider-alt',
    // Empty string from a cleared Autocomplete means "no group", which must
    // persist as undefined so the panel treats it as ungrouped. (`section` is
    // set once on `base`.)
    group: c.group?.trim() || undefined,
    placement,
    show_marks: c.show_marks,
    show_mark_labels: c.show_mark_labels,
    // Filter-bar display: both stored only when they differ from the default
    // (the title; the badge shown), so components outside a bar stay clean.
    strip_label: c.strip_label?.trim() || undefined,
    strip_icon: c.strip_icon === false ? false : undefined,
    // Authored in YAML rather than in the form (`InteractiveComponent.
    // show_histogram`), so the builder's job here is only to carry it through:
    // `loadExisting` seeds the config bag from the stored metadata, and
    // without this line saving an edit would silently drop the setting.
    show_histogram: c.show_histogram,
    // TextInput options, stored only while the control is a TextInput and only
    // when they differ from the default: the model rejects them on any other
    // control, so switching the variant away must not carry them into a save the
    // backend then refuses.
    placeholder:
      c.interactive_component_type === 'TextInput' ? c.placeholder?.trim() || undefined : undefined,
    case_sensitive:
      c.interactive_component_type === 'TextInput' && c.case_sensitive === true ? true : undefined,
    match_mode:
      c.interactive_component_type === 'TextInput' && c.match_mode === 'contains'
        ? 'contains'
        : undefined,
    // Stored only while on and while the control is still a Select: the model
    // rejects the flag on any other control, so switching the variant away
    // must not carry it into a save the backend then refuses.
    always_selected:
      c.interactive_component_type === 'Select' && c.always_selected === true ? true : undefined,
    // YAML only as well: lets the always-on Select hold several values.
    multiple:
      c.interactive_component_type === 'Select' && c.always_selected === true && c.multiple === true
        ? true
        : undefined,
    // Set in YAML only (no builder control): kept through an edit while the
    // flag it ranks for is on.
    default_by:
      c.interactive_component_type === 'Select' && c.always_selected === true
        ? c.default_by
        : undefined,
    default_order:
      c.interactive_component_type === 'Select' && c.always_selected === true
        ? c.default_order
        : undefined,
    // The scope banner's facts: YAML only too, and only valid with the flag.
    banner_facts:
      c.interactive_component_type === 'Select' && c.always_selected === true
        ? c.banner_facts
        : undefined,
  };
}

function buildTable(
  state: BuilderState,
  base: StoredMetadata,
  existing: Record<string, unknown>,
): StoredMetadata {
  const c = as<{
    cols_json?: Record<string, unknown>;
    striped?: boolean;
    compact?: boolean;
    export_csv?: boolean;
    page_size?: number;
    row_selection_enabled?: boolean;
    row_selection_column?: string;
    columns_format?: TableFormatConfig['columns_format'];
    format_rules?: TableFormatConfig['format_rules'];
    summary_row?: TableFormatConfig['summary_row'];
  }>(state.config);
  return {
    ...existing,
    ...base,
    // Column formatting: only what is complete, and the keys left out (not
    // empty) for a tile with none, so a plain table's document is unchanged.
    // `undefined` also drops a key the edited tile carried in `existing`.
    ...normalizeTableFormat(c),
    cols_json: c.cols_json ?? {},
    striped: c.striped ?? true,
    compact: c.compact ?? false,
    export_csv: c.export_csv ?? false,
    page_size: typeof c.page_size === 'number' ? c.page_size : 100,
    // Row selection drives `table_selection` filters in
    // packages/depictio-react-core/src/components/ComponentRenderer.tsx —
    // mirrors what map / figure do with `selection_enabled`.
    row_selection_enabled: Boolean(c.row_selection_enabled),
    row_selection_column: c.row_selection_column,
  };
}

function buildMultiqc(
  state: BuilderState,
  base: StoredMetadata,
  existing: Record<string, unknown>,
): StoredMetadata {
  // Persist with `selected_*` keys — the backend's render_multiqc endpoint
  // and depictio.dash.modules.multiqc_component.models.MultiQCState read
  // `selected_module`/`selected_plot`/`selected_dataset`. Earlier the
  // builder used `multiqc_*` here, which silently produced 400s at render.
  const c = as<{ s3_locations?: string[]; is_general_stats?: boolean }>(state.config);
  const sel = readMultiqcSelection(state.config as Record<string, unknown>);
  return {
    ...existing,
    ...base,
    // `|| null` normalizes `undefined` to an explicit null so the wire
    // shape doesn't depend on JSON's `undefined`-stripping behavior.
    selected_module: sel.module || null,
    selected_plot: sel.plot || null,
    selected_dataset: sel.dataset || null,
    s3_locations: c.s3_locations || [],
    is_general_stats: Boolean(c.is_general_stats),
  };
}

function buildImage(
  state: BuilderState,
  base: StoredMetadata,
  existing: Record<string, unknown>,
): StoredMetadata {
  const c = as<{
    image_column?: string;
    s3_base_folder?: string;
    title?: string;
  }>(state.config);
  return {
    ...existing,
    ...base,
    image_column: c.image_column,
    s3_base_folder: c.s3_base_folder,
    title: c.title ?? '',
  };
}

/**
 * A highlight: where its figure lives, and the look it draws it with (the
 * same fields as a figure's, each unset to follow the figure). No binding of
 * its own: the figure has it, on its tab.
 */
function buildHighlight(
  state: BuilderState,
  base: StoredMetadata,
  existing: Record<string, unknown>,
): StoredMetadata {
  const c = as<{
    source_tab?: string | null;
    source_dashboard_id?: string | null;
    source_component?: string | null;
  }>(state.config);
  return {
    ...existing,
    ...base,
    ...figureDisplay(state.config),
    wf_id: undefined,
    dc_id: undefined,
    project_id: undefined,
    source_tab: c.source_tab?.trim() || undefined,
    source_dashboard_id: c.source_dashboard_id?.trim() || undefined,
    source_component: c.source_component?.trim() || undefined,
  };
}

function buildText(
  state: BuilderState,
  base: StoredMetadata,
  existing: Record<string, unknown>,
): StoredMetadata {
  const c = as<{
    title?: string;
    order?: number | string;
    alignment?: string;
    vertical_alignment?: string;
    body?: string;
    surface?: string;
    accent?: string;
  }>(state.config);
  const surface = c.surface === 'card' || c.surface === 'tinted' ? c.surface : 'none';
  return {
    ...existing,
    ...base,
    // Text components are stand-alone — no workflow/DC binding. Ensure these
    // are explicitly undefined even if `existing` had leftover values from a
    // prior component reuse.
    wf_id: undefined,
    dc_id: undefined,
    project_id: undefined,
    title: c.title ?? '',
    order: clampOrder(c.order ?? 1),
    alignment:
      c.alignment === 'center' || c.alignment === 'right' ? c.alignment : 'left',
    vertical_alignment:
      c.vertical_alignment === 'top' || c.vertical_alignment === 'bottom'
        ? c.vertical_alignment
        : 'center',
    body: c.body ?? '',
    surface,
    // An unframed tile draws no accent, so one left over from a framed draft
    // would persist a setting that does nothing.
    accent: surface !== 'none' ? c.accent?.trim() || undefined : undefined,
  };
}

function buildAdvancedViz(
  state: BuilderState,
  base: StoredMetadata,
  existing: Record<string, unknown>,
): StoredMetadata {
  const c = as<{
    viz_kind?: string;
    column_mapping?: Record<string, string | string[]>;
    preset_config?: Record<string, unknown> | null;
    config?: Record<string, unknown> | null;
    viz_overrides?: Record<string, unknown> | null;
    controls_placement?: StoredMetadata['controls_placement'];
    title?: string;
  }>(state.config);
  // `preset_config` (catalog add) and `config` (edit-mode rehydration of a saved
  // component) both carry viz-control extras the role mapping can't express;
  // overlay them so the threshold/top-N/etc. survive Add and re-Save.
  //
  // `viz_overrides` sits on top: those are the Tier-2 changes the author made in
  // the live preview's settings popover, so they beat whatever the catalog or
  // the last save proposed. Both travel as viz-control extras through
  // buildAdvancedVizConfigBlob's third layer, so nothing else here changes.
  const preset = mergedPresetConfig(c);
  return {
    ...existing,
    ...base,
    viz_kind: c.viz_kind,
    // A catalog render names its tile; without it the renderer falls back to
    // its own default ("Volcano plot" on an MA view, for one).
    ...(c.title?.trim() ? { title: c.title.trim() } : {}),
    config: buildAdvancedVizConfigBlob(c.viz_kind, c.column_mapping || {}, preset),
    // Where the viz controls sit; unset (auto) is left out.
    ...('controls_placement' in c ? { controls_placement: c.controls_placement || null } : {}),
  };
}

function buildMap(
  state: BuilderState,
  base: StoredMetadata,
  existing: Record<string, unknown>,
): StoredMetadata {
  // Schema mirrors MapLiteComponent (depictio/models/components/lite.py) and
  // what depictio/dash/modules/map_component/utils.py reads from trigger_data.
  const c = as<{
    map_type?: string;
    lat_column?: string;
    lon_column?: string;
    locations_column?: string;
    location_mode?: string;
    geo_scope?: string;
    geo_projection?: string;
    choropleth_aggregation?: string;
    color_continuous_scale?: string;
    value_format?: string;
    color_column?: string;
    size_column?: string;
    hover_columns?: string[];
    map_style?: string;
    opacity?: number;
    selection_enabled?: boolean;
    selection_column?: string;
    title?: string;
    placement?: StoredMetadata['placement'];
    floating_initial_state?: StoredMetadata['floating_initial_state'];
  }>(state.config);
  return {
    ...existing,
    ...base,
    map_type: c.map_type ?? 'scatter_map',
    lat_column: c.lat_column,
    lon_column: c.lon_column,
    color_column: c.color_column,
    size_column: c.size_column,
    // Country map (`choropleth_country`): a column of codes or names. Written
    // only for it, so a point map's saved metadata is unchanged (and a GeoJSON
    // choropleth's own fields, carried by `existing`, are not overwritten).
    ...(c.map_type === 'choropleth_country'
      ? {
          locations_column: c.locations_column,
          location_mode: c.location_mode ?? 'iso3',
          geo_scope: c.geo_scope ?? 'world',
          geo_projection: c.geo_projection ?? 'auto',
          choropleth_aggregation: c.choropleth_aggregation,
          color_continuous_scale: c.color_continuous_scale,
          value_format: c.value_format,
        }
      : {}),
    hover_columns: c.hover_columns ?? [],
    map_style: c.map_style ?? 'carto-positron',
    opacity: typeof c.opacity === 'number' ? c.opacity : 1.0,
    selection_enabled: Boolean(c.selection_enabled),
    selection_column: c.selection_column,
    title: c.title ?? '',
    // 'floating' lifts the map out of the grid into the dashboard-wide panel.
    // Written unconditionally so switching back to 'grid' actually clears it.
    placement: c.placement ?? 'grid',
    floating_initial_state: c.floating_initial_state ?? 'compact',
  };
}

/** A stored list of `locus_from` sources. */
type StoredLocusList = Extract<NonNullable<StoredMetadata['locus_from']>, unknown[]>;

/** The `locus_from` fields the builder form edits (one source). */
interface LocusFromForm {
  data_collection_tag?: string;
  chrom_column?: string;
  start_column?: string;
  end_column?: string | null;
  padding?: number;
  max_rows?: number;
}

function clampInt(v: unknown, min: number, max: number, fallback: number): number {
  const n = typeof v === 'number' ? v : Number(v);
  if (v == null || v === '' || !Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, Math.trunc(n)));
}

function buildJBrowse(
  state: BuilderState,
  base: StoredMetadata,
  existing: Record<string, unknown>,
): StoredMetadata {
  // Keys and defaults mirror JBrowseLiteComponent (depictio/models/components/
  // lite.py); depictio/api/v1/services/jbrowse/render.py reads them back. Unset
  // optionals are written as null (not undefined) so an edit that clears one
  // actually overrides the value carried in from `existing`.
  const c = as<{
    title?: string;
    assembly?: string | null;
    location?: string | null;
    locus_from?: LocusFromForm | LocusFromForm[] | null;
    track_mode?: string;
    max_tracks?: number;
    initial_tracks?: number;
    default_tracks?: unknown;
    ucsc_tracks?: unknown;
    show_annotation?: boolean;
    selection_enabled?: boolean;
    selection_column?: string | null;
    selection_mode?: string;
    show_header?: boolean;
    show_overview?: boolean;
    track_labels?: string;
    force_load?: boolean;
    fetch_size_limit_mb?: unknown;
    preset?: string | null;
    config_overrides?: unknown;
  }>(state.config);
  // `locus_from` requires the DC and both coordinate columns (JBrowseLocusSource
  // forbids partial objects), so a half-filled section is dropped, not saved.
  // A list of sources: the form edits the first, the others are kept as stored.
  const lfRaw = c.locus_from;
  const lf: LocusFromForm | null | undefined = Array.isArray(lfRaw) ? lfRaw[0] : lfRaw;
  // Stored entries the form never saw went through the model already.
  const lfRest = (Array.isArray(lfRaw) ? lfRaw.slice(1) : []) as StoredLocusList;
  const primaryLocus =
    lf && lf.data_collection_tag && lf.chrom_column && lf.start_column
      ? {
          // Keep what the form does not edit (sort_by, label_column, mate...).
          ...lf,
          data_collection_tag: lf.data_collection_tag,
          chrom_column: lf.chrom_column,
          start_column: lf.start_column,
          end_column: lf.end_column || null,
          padding: clampInt(lf.padding, 0, Number.MAX_SAFE_INTEGER, 5000),
          max_rows: clampInt(lf.max_rows, 1, Number.MAX_SAFE_INTEGER, 20),
        }
      : null;
  const locusFrom = lfRest.length
    ? primaryLocus
      ? [primaryLocus, ...lfRest]
      : lfRest
    : primaryLocus;
  const overrides = c.config_overrides;
  const fetchLimit =
    typeof c.fetch_size_limit_mb === 'number' ? c.fetch_size_limit_mb : Number.NaN;
  return {
    ...existing,
    ...base,
    title: c.title ?? '',
    assembly: c.assembly || null,
    location: c.location?.trim() || null,
    locus_from: locusFrom,
    track_mode: c.track_mode === 'all' ? 'all' : 'filtered',
    max_tracks: clampInt(c.max_tracks, 1, 200, 20),
    initial_tracks: clampInt(c.initial_tracks, 0, 200, 5),
    default_tracks: Array.isArray(c.default_tracks)
      ? c.default_tracks.filter((t): t is string => typeof t === 'string' && t.length > 0)
      : [],
    ucsc_tracks: Array.isArray(c.ucsc_tracks)
      ? [
          ...new Set(
            c.ucsc_tracks.filter((t): t is string => typeof t === 'string' && t.length > 0),
          ),
        ]
      : [],
    show_annotation: c.show_annotation !== false,
    selection_enabled: Boolean(c.selection_enabled),
    // null = the DC's sample_column, resolved server-side.
    selection_column: c.selection_column || null,
    selection_mode: c.selection_mode === 'visible_tracks' ? 'visible_tracks' : 'feature_click',
    show_header: c.show_header !== false,
    show_overview: c.show_overview !== false,
    track_labels:
      c.track_labels === 'overlapping' || c.track_labels === 'hidden'
        ? c.track_labels
        : 'offset',
    force_load: c.force_load === true,
    // null = JBrowse's own per-adapter fetchSizeLimit (the model caps it at 10 000 MB).
    fetch_size_limit_mb:
      Number.isFinite(fetchLimit) && fetchLimit > 0 ? Math.min(fetchLimit, 10_000) : null,
    preset: c.preset || null,
    config_overrides:
      overrides && typeof overrides === 'object' && !Array.isArray(overrides)
        ? (overrides as Record<string, unknown>)
        : {},
  };
}
