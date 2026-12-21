/**
 * Helpers for chart/table/map selection-as-filter wiring.
 *
 * The Dash viewer stores selections in ``interactive-values-store`` with a
 * ``source`` discriminator (``scatter_selection`` / ``table_selection`` /
 * ``map_selection`` / ``tree_selection``) so passive components can merge them
 * alongside regular interactive filters. The React viewer mirrors that protocol via
 * ``InteractiveFilter.source`` and uses the helpers below to extract values
 * from Plotly/AG Grid events and to merge / clear by ``(index, source)``.
 */

import type { InteractiveFilter, InteractiveFilterSource, StoredMetadata } from './api';

/**
 * Values a given map currently has selected, read back out of the filter list.
 *
 * A map's own selection is stripped before it fetches (it must keep showing
 * every point), so the filter list is the only record of what is selected. The
 * map re-derives it from here to repaint the highlight — which matters most
 * after a tab switch, where the map remounts from scratch while the selection
 * it made is still filtering the rest of the dashboard.
 */
export function mapSelectionValues(
  filters: InteractiveFilter[],
  componentIndex: string,
): string[] {
  return selectionValuesFor(filters, componentIndex, 'map_selection') ?? [];
}

/**
 * The values a component's own selection holds, read back out of the filter
 * list, or `null` when it has none standing.
 *
 * A component that strips its own selection before fetching keeps no other
 * record of it, so this is how it repaints the highlight — and how it notices
 * a Reset made elsewhere (the chrome, the panel's "clear selections").
 */
export function selectionValuesFor(
  filters: InteractiveFilter[],
  componentIndex: string,
  source: InteractiveFilterSource,
): string[] | null {
  for (const f of filters) {
    if (f.index !== componentIndex || f.source !== source) continue;
    if (Array.isArray(f.value) && f.value.length > 0) return f.value.map((v) => String(v));
  }
  return null;
}

/** A filter is "source-active" for this component when an entry exists with
 *  matching `index`, the expected `source` discriminator, and a non-empty
 *  value (avoid false-positives for filters that were emitted then cleared
 *  but kept in the array with `value: []`). Drives the chrome's Reset. */
export function isSourceFilterActive(
  filters: InteractiveFilter[],
  componentIndex: string,
  expectedSource: InteractiveFilter['source'],
): boolean {
  for (const f of filters) {
    if (f.index !== componentIndex) continue;
    if (f.source !== expectedSource) continue;
    const v = f.value;
    if (v == null) continue;
    if (Array.isArray(v) && v.length === 0) continue;
    return true;
  }
  return false;
}

/**
 * The filter entry a map emits for a set of selected values.
 *
 * Shared so that every way of selecting on a map — lassoing points, clicking
 * one, ticking rows in its underlying-data table — produces the *same* entry.
 * They are all one selection: they land on the same `(index, 'map_selection')`
 * key, so whichever was used last replaces the others, and the map's highlight
 * reads back out of it. Passing `[]` clears.
 */
export function mapSelectionFilter(
  metadata: StoredMetadata,
  values: string[],
): InteractiveFilter {
  const selectionColumn =
    typeof metadata.selection_column === 'string'
      ? (metadata.selection_column as string)
      : undefined;
  return {
    index: metadata.index,
    value: values,
    source: 'map_selection',
    column_name: selectionColumn,
    interactive_component_type: 'MultiSelect',
    metadata: {
      dc_id: metadata.dc_id,
      column_name: selectionColumn,
      interactive_component_type: 'MultiSelect',
      selection_column: selectionColumn,
    },
  };
}

/**
 * Whether a map should emit selections at all.
 *
 * Choropleth is excluded because its shapes are non-point geometries that
 * Plotly's selection events don't cover. `hasHandler` folds in the caller's own
 * "is anyone listening" check, so read-only hosts light up no lasso affordance.
 */
export function isMapSelectionEnabled(metadata: StoredMetadata, hasHandler: boolean): boolean {
  return (
    Boolean(metadata.selection_enabled) &&
    (metadata.map_type as string) !== 'choropleth_map' &&
    (metadata.map_type as string) !== 'choropleth_country' &&
    hasHandler
  );
}

/** Kinds whose config model defaults `selection_enabled` to true. */
const SELECTION_ON_BY_DEFAULT: ReadonlySet<string> = new Set([
  'molecule_3d',
  'msa',
  'sequence_track',
  'hmm_logo',
  'secondary_structure',
  'domain_architecture',
  'pae_matrix',
  'ramachandran',
]);

/**
 * The DC column an advanced_viz component emits its selection on, or
 * `undefined` when it cannot emit one at all.
 *
 * Only a few viz kinds carry a per-row (or per-curve) identity to select on,
 * or, for the UpSet, a known set of rows behind each bar; every other kind
 * aggregates (bins, taxa) and would emit an envelope pointing at nothing. Each is opt-in per component, so a shipped
 * dashboard keeps the drag behaviour it has today until its YAML asks for the
 * lasso.
 *
 * Embedding falls back to `sample_id_col` because that is already the value it
 * writes into every point's customdata, and profile falls back to `series_col`
 * for the same reason: a profile point belongs to a curve, and the curve is
 * what the reader is picking. Manhattan has no defensible fallback: one point
 * there is a row of a long variant table keyed by (sample, chromosome,
 * position), so selecting on the sample column and selecting on a per-variant
 * label are two different questions and only the dashboard knows which one it
 * is asking.
 *
 * This is the single source of truth for the capability: the renderers gate
 * their Plotly handlers on it and `supportsSelectionGrouping` gates the
 * chrome's marker on it, so the affordance and the behaviour cannot disagree.
 */
export function advancedVizSelectionColumn(metadata: StoredMetadata): string | undefined {
  const config = (metadata.config ?? {}) as Record<string, unknown>;
  const kind = typeof metadata.viz_kind === 'string' ? metadata.viz_kind : '';
  // The protein kinds select by default (their models default
  // `selection_enabled` to true), so a stored blob that omits the key still
  // emits; every other kind stays opt-in.
  const enabled =
    typeof config.selection_enabled === 'boolean'
      ? config.selection_enabled
      : SELECTION_ON_BY_DEFAULT.has(kind);
  if (!enabled) return undefined;
  const configColumn = (key: string): string | undefined => {
    const value = config[key];
    return typeof value === 'string' && value ? value : undefined;
  };
  const named = configColumn('selection_column');
  switch (kind) {
    case 'embedding':
      return named ?? configColumn('sample_id_col');
    case 'stacked_bar':
      // A clicked bar is one sample: the sample column unless another is named.
      return named ?? configColumn('sample_id_col');
    case 'manhattan':
      return named;
    case 'genome_view':
      // Same reasoning as the Manhattan: a mark is one feature at one locus and
      // the dashboard has to name the column a pick stands for. The region
      // brush is a separate path (`genomeRegionFilters` below) that needs no
      // opt-in, because a chromosome and a position range are never ambiguous.
      return named;
    case 'profile':
      return named ?? configColumn('series_col');
    case 'spatial_cells':
      // A lassoed cell is its id; the coordinates are numeric and the
      // category is a grouping, so neither names the cells that were caught.
      return named ?? configColumn('cell_id_col') ?? 'cell_id';
    case 'scatter_xy':
      // The label column, because that is what identifies a point: the axes are
      // numeric by definition and the colour column is a grouping, so filtering
      // on either would select a band rather than the points that were clicked.
      return named ?? configColumn('label_col');
    case 'upset_plot':
      // A clicked intersection selects the rows it counts, by the value they
      // hold in this column. Nothing else in the config names the matrix's
      // element column, and the right one is not even that: it is the column
      // the other tiles' data shares (a taxon's Phylum, say, where the matrix
      // keys taxa by a lineage string no other table carries).
      return named;
    case 'genome_chord':
      // A chord is one named link between two loci, so its label is the
      // identifier. The two chromosome columns are a grouping and the positions
      // are numeric, so neither could stand in for it.
      return named ?? configColumn('label_col');
    case 'molecule_3d':
    case 'sequence_track':
    case 'hmm_logo':
    case 'secondary_structure':
    case 'pae_matrix':
    case 'ramachandran':
      // A picked residue is a position; the entity half travels in the
      // `residue_selection` filter pair, not in this scatter-style column.
      return configColumn('position_col') ?? 'position';
    case 'domain_architecture':
      // A click on a domain picks its span as a residue range (the pair
      // above) and, beside it, the domain by name: the label column is what
      // identifies it, as a chord's is for a link. `selection_column` names a
      // per-hit key when several hits share a label.
      return named ?? configColumn('label_col') ?? 'label';
    case 'allele_grid':
      // A click on a half picks the allele it holds: the allele column is what
      // a peptide-by-allele prediction table (epitopeprediction) joins on. A
      // click on a sample label picks the sample instead, on `sample_id_col`
      // (the renderer names it): the same filter key, so the last gesture
      // wins.
      return named ?? configColumn('allele_col') ?? 'allele';
    case 'pedigree':
      // A symbol is one individual: the column a sample-keyed table joins on.
      return named ?? configColumn('individual_col') ?? 'individual';
    case 'ranked_table':
      // A row is one candidate: its key when it has one (a variant id, since a
      // gene repeats), else the title column.
      return named ?? configColumn('title_col') ?? 'title';
    case 'msa':
      // A row click picks one sequence of the alignment.
      return configColumn('seq_id_col') ?? 'seq_id';
    case 'lollipop':
      // A stem is a variant at a position of a feature. Its label names it
      // when one is bound; otherwise the pick is the position, whose feature
      // half travels in the `residue_selection` pair like the protein kinds.
      return named ?? configColumn('label_col') ?? configColumn('position_col') ?? 'position';
    case 'ranked_distribution':
      // A box and its lollipop are one feature, and its id is what the other
      // tiles join on; the display label may repeat across features.
      return named ?? configColumn('feature_id_col') ?? 'feature_id';
    default:
      // `ideogram` lands here on purpose: a karyotype emits a region, not a
      // value selection. A click on a chromosome or a drag along it publishes
      // the `genome_selection` pair (`genomeRegionFilters` below), gated by
      // its own `region_filter_enabled`; a single mark is too small to pick.
      return undefined;
  }
}

/** Kinds that read their drawn selection back out of the filter list. */
// The allele grid repaints its picked alleles from the filter list too, so a
// Reset from the chrome clears the highlight with the filter.
const CHROME_RESET_KINDS = new Set(['upset_plot', 'allele_grid', 'pedigree', 'ranked_table']);

/**
 * Whether the tile's chrome offers "Reset selection" for an advanced_viz.
 *
 * Only for a kind that draws its selection from the filter list, so clearing
 * the filter clears the highlight too. The scatter kinds keep Plotly's own
 * lasso, which a Reset from the chrome would leave drawn over points that no
 * longer filter anything; they clear by a double-click in the plot.
 */
export function advancedVizChromeReset(metadata: StoredMetadata): boolean {
  return (
    CHROME_RESET_KINDS.has(typeof metadata.viz_kind === 'string' ? metadata.viz_kind : '') &&
    advancedVizSelectionColumn(metadata) !== undefined
  );
}

/**
 * The filter entry an advanced_viz renderer emits for a set of selected
 * values, in the same `scatter_selection` shape FigureRenderer produces.
 *
 * Deliberately not a source of its own (the phylogeny's `tree_selection` is,
 * and that is exactly why its selections cross-filter but can never become an
 * analysis group: `SELECTION_SOURCES` in selectionGroups.ts does not list it).
 * Reusing `scatter_selection` means these renderers reach the Analysis panel
 * through the path scatter figures already use. Passing `[]` clears.
 */
export function advancedVizSelectionFilter(
  metadata: StoredMetadata,
  selectionColumn: string,
  values: string[],
): InteractiveFilter {
  return {
    index: metadata.index,
    value: values,
    source: 'scatter_selection',
    column_name: selectionColumn,
    interactive_component_type: 'MultiSelect',
    metadata: {
      dc_id: metadata.dc_id,
      column_name: selectionColumn,
      interactive_component_type: 'MultiSelect',
      selection_column: selectionColumn,
    },
  };
}

/**
 * A brush as a rule, not a list: a range on one column plus the exact
 * predicate as a filter expression.
 *
 * A tile that brushes millions of cells (`spatial_cells` on GenomeSpy) cannot
 * name them: an id list is read back from the canvas (slow), capped, and
 * larger than the 200 KB a persisted filter state may hold. The brush is a
 * box (or a few, one per tissue section), so it travels as the ordinary
 * `RangeSlider` on one column (`add_filter`: `col >= lo & col <= hi`, which the
 * Delta scan pushes down) and the server ANDs `filter_expr` onto it. Every
 * other tile, a link into another collection and a card filter by it the way
 * they filter by any range.
 */
export function advancedVizRangeSelectionFilter(
  metadata: StoredMetadata,
  column: string,
  range: readonly [number, number] | null,
  filterExpr?: string,
): InteractiveFilter {
  const cleared = range === null;
  const entry: InteractiveFilter = {
    index: metadata.index,
    value: cleared ? [] : [range[0], range[1]],
    source: 'scatter_selection',
    column_name: column,
    interactive_component_type: 'RangeSlider',
    metadata: {
      dc_id: metadata.dc_id,
      column_name: column,
      interactive_component_type: 'RangeSlider',
      selection_column: column,
      // One region, however many cells it holds: the "Clear selection (N)" label.
      selection_count: 1,
    },
  };
  if (!cleared && filterExpr) {
    entry.filter_expr = filterExpr;
    entry.metadata = { ...entry.metadata, filter_expr: filterExpr };
  }
  return entry;
}

/** Index suffix of the legend half of a `spatial_cells` selection: the cell
 *  types the reader picked in the tile's legend. Own key, so it coexists with
 *  the brush's range (`mergeFiltersBySource` dedupes by `(index, source)`) and
 *  the two AND on the server. */
export const CATEGORY_FOCUS_INDEX_SUFFIX = '::type';

export function categoryFocusFilterIndex(componentIndex: string): string {
  return `${componentIndex}${CATEGORY_FOCUS_INDEX_SUFFIX}`;
}

/**
 * The filter a legend click on a `spatial_cells` tile emits: the picked values
 * of the colour column as an ordinary `MultiSelect` (`col in (...)`), so every
 * other tile, a card and a link into another collection narrow by them like by
 * any picked categories. `[]` clears (`mergeFiltersBySource` drops it).
 */
export function advancedVizCategoryFocusFilter(
  metadata: StoredMetadata,
  column: string,
  values: readonly string[],
): InteractiveFilter {
  return {
    index: categoryFocusFilterIndex(metadata.index),
    value: [...values],
    source: 'scatter_selection',
    column_name: column,
    interactive_component_type: 'MultiSelect',
    metadata: {
      dc_id: metadata.dc_id,
      column_name: column,
      interactive_component_type: 'MultiSelect',
      selection_column: column,
    },
  };
}

/** The legend picks a tile has published, read back from the filter list. */
export function categoryFocusValues(
  filters: readonly InteractiveFilter[],
  componentIndex: string,
): string[] {
  return (
    selectionValuesFor(
      filters as InteractiveFilter[],
      categoryFocusFilterIndex(componentIndex),
      'scatter_selection',
    ) ?? []
  );
}

/** A genomic region as a `genome_view` brush reports it. */
export interface GenomeRegionSelection {
  /** Chromosomes the brush covers, in genome order. */
  chroms: string[];
  /** Position range inside the chromosome, or null when the brush spans
   *  several: one `[start, end]` pair has no meaning across contigs. */
  range: [number, number] | null;
}

/** Index suffix of the position-range half of a region selection.
 *
 *  `mergeFiltersBySource` dedupes by `(index, source)`, so the two halves of a
 *  region need two keys. Suffixing the emitting component's own index keeps
 *  them recognisably one selection, keeps "clear" able to drop each half, and
 *  keeps `clearFiltersBySource(filters, 'genome_selection')` able to drop
 *  both. */
export const GENOME_POS_INDEX_SUFFIX = '::pos';

export function genomePosFilterIndex(componentIndex: string): string {
  return `${componentIndex}${GENOME_POS_INDEX_SUFFIX}`;
}

/** True for either half of a genome region pair (`source: 'genome_selection'`). */
export function isRegionFilter(f: InteractiveFilter): boolean {
  return f.source === 'genome_selection';
}

/** A genome region or a residue range: a place to look, never a subset a
 *  card should summarise (see `cardScopedFilters`). */
function isLocusFilter(f: InteractiveFilter): boolean {
  return isRegionFilter(f) || isResidueFilter(f);
}

/**
 * The filters a card reads: every active filter except a genome region or a
 * residue range, unless the card opts in with `follow_region_filter`.
 *
 * A region is a place to look, not a subset to summarise, so a card keeps
 * summarising the whole collection while the tracks follow the locus (or the
 * protein tiles follow the residue pick). Mirrors
 * `depictio/api/v1/region_scope.py`, which applies the same rule server-side
 * in `bulk_compute_cards` and the card preview routes.
 */
export function cardScopedFilters(
  filters: InteractiveFilter[],
  card: { follow_region_filter?: unknown } | null | undefined,
): InteractiveFilter[] {
  if (card?.follow_region_filter === true) return filters;
  return filters.some(isLocusFilter) ? filters.filter((f) => !isLocusFilter(f)) : filters;
}

/**
 * The filter pair a `genome_view` region brush emits.
 *
 * A genomic region is not a value, it is a chromosome *and* a position range,
 * and the dashboard's filter pipeline only knows columns. So the brush becomes
 * two ordinary entries the existing backend already understands:
 *
 * - a `MultiSelect` on the tile's `chr_col`, carrying the brushed chromosomes;
 * - a `RangeSlider` on the tile's `pos_col`, carrying `[start, end]`
 *   (`deltatables_utils.add_filter` turns that into
 *   `col >= start & col <= end`).
 *
 * Both carry the emitting tile's `dc_id`, so a second tile bound to the *same*
 * collection narrows immediately, and a tile on a *different* collection
 * receives them through the project's links whenever that link joins on the
 * same chromosome / position columns. Nothing new is needed server-side.
 *
 * Passing `null` (or a region with no chromosomes) returns the cleared form of
 * both entries, which `mergeFiltersBySource` drops.
 */
export function genomeRegionFilters(
  metadata: StoredMetadata,
  chrColumn: string,
  posColumn: string,
  region: GenomeRegionSelection | null,
): InteractiveFilter[] {
  const chroms = region?.chroms ?? [];
  const range = chroms.length ? (region?.range ?? null) : null;
  return [
    {
      index: metadata.index,
      value: chroms,
      source: 'genome_selection',
      column_name: chrColumn,
      interactive_component_type: 'MultiSelect',
      metadata: {
        dc_id: metadata.dc_id,
        column_name: chrColumn,
        interactive_component_type: 'MultiSelect',
        selection_column: chrColumn,
      },
    },
    {
      index: genomePosFilterIndex(metadata.index),
      // `[]` rather than `null` so both halves clear through the same rule
      // `mergeFiltersBySource` applies to every other selection source.
      value: range ?? [],
      source: 'genome_selection',
      column_name: posColumn,
      interactive_component_type: 'RangeSlider',
      metadata: {
        dc_id: metadata.dc_id,
        column_name: posColumn,
        interactive_component_type: 'RangeSlider',
        selection_column: posColumn,
      },
    },
  ];
}

/**
 * The columns one genomic tile binds for the region roles.
 *
 * Every genomic kind names these three differently (`chr_col`/`pos_col`,
 * `chromosome_col`/`position_col`, `chrom_col`/`start_col`/`end_col`,
 * `contig_col`, `chrom1_col`/`start1_col`), so the mapping from a kind's
 * config to this shape lives in one place:
 * `components/advanced_viz/genomicAxis.ts`.
 */
export interface RegionRoleColumns {
  chrom: string;
  start: string;
  /** Interval kinds only (a bin, an exon, a segment). A range filter on the
   *  end column widens the region the same way one on the start column does. */
  end?: string;
}

/**
 * Read a region back out of the dashboard's filter list, for a tile that
 * follows one instead of emitting it.
 *
 * Deliberately column-keyed rather than index-keyed: the point of the region
 * filter is that *any* tile or sidebar control naming the same chromosome and
 * position columns drives it, so a plain `Chromosome` multi-select in the left
 * panel zooms a following tile exactly as another tile's brush does. Only a
 * single chromosome yields a region: "chr1 and chr7" is not somewhere to zoom.
 *
 * Two call shapes, because the roles a kind binds are not always two columns:
 * the historical `(filters, chrColumn, posColumn)` and a role map
 * `(filters, {chrom, start, end?})` for interval kinds, where a range filter
 * on either coordinate column contributes to the region.
 */
export function regionFromFilters(
  filters: InteractiveFilter[],
  roles: RegionRoleColumns,
): { chrom: string; start: number; end: number } | null;
export function regionFromFilters(
  filters: InteractiveFilter[],
  chrColumn: string,
  posColumn: string,
): { chrom: string; start: number; end: number } | null;
export function regionFromFilters(
  filters: InteractiveFilter[],
  chrOrRoles: string | RegionRoleColumns,
  posColumn?: string,
): { chrom: string; start: number; end: number } | null {
  const roles: RegionRoleColumns =
    typeof chrOrRoles === 'string'
      ? { chrom: chrOrRoles, start: posColumn ?? '' }
      : chrOrRoles;
  let chrom: string | null = null;
  let range: [number, number] | null = null;
  for (const f of filters) {
    const column = f.column_name ?? f.metadata?.column_name;
    if (column === roles.chrom && Array.isArray(f.value)) {
      if (f.value.length !== 1) return null;
      chrom = String(f.value[0]);
    } else if (
      (column === roles.start || (roles.end && column === roles.end)) &&
      Array.isArray(f.value) &&
      f.value.length === 2
    ) {
      const lo = Number(f.value[0]);
      const hi = Number(f.value[1]);
      if (Number.isFinite(lo) && Number.isFinite(hi) && hi > lo) {
        // Start and end columns of the same interval kind describe one span,
        // so two range filters widen to their union rather than the last seen.
        range = range
          ? [Math.min(range[0], lo), Math.max(range[1], hi)]
          : [lo, hi];
      }
    }
  }
  if (!chrom) return null;
  // A chromosome with no range is still somewhere to zoom: the contig.
  if (!range) return { chrom, start: 0, end: Number.POSITIVE_INFINITY };
  return { chrom, start: range[0], end: range[1] };
}

/** Index suffix of the position-range half of a residue selection, the
 *  `::pos` of a genome region for the same reason (two halves, two keys). */
export const RESIDUE_RANGE_INDEX_SUFFIX = '::res';

export function residueRangeFilterIndex(componentIndex: string): string {
  return `${componentIndex}${RESIDUE_RANGE_INDEX_SUFFIX}`;
}

/** Index suffix of the chain half of a residue pick on a complex, which
 *  numbers each chain on its own (`chainSelectionFilter` builds the entry). */
export const CHAIN_SELECTION_INDEX_SUFFIX = '::chain';

export function chainSelectionFilterIndex(componentIndex: string): string {
  return `${componentIndex}${CHAIN_SELECTION_INDEX_SUFFIX}`;
}

/** True for either half of a residue selection (`source: 'residue_selection'`). */
export function isResidueFilter(f: InteractiveFilter): boolean {
  return f.source === 'residue_selection';
}

/** The column a filter applies to, wherever it carries it. */
export function filterColumn(f: InteractiveFilter): string | undefined {
  return f.column_name ?? f.metadata?.column_name;
}

/** What a protein tile picked: a residue range on one entity. */
export interface ResidueRangeSelection {
  /** Column naming the protein (or family) the range belongs to. `null` or
   *  omitted when the bound tables hold one entity only: the range half is
   *  then emitted alone. */
  entityColumn?: string | null;
  /** Column holding the 1-based residue number. */
  positionColumn: string;
  /** The picked entity. `null` with a range means "this range, any entity". */
  entity?: string | null;
  /** First residue of the range; `null` clears the selection. */
  start: number | null;
  /** Last residue, inclusive. Defaults to `start` (a single residue). */
  end?: number | null;
  /** The emitting tile's DC, for the backend's link resolution. */
  dcId?: string;
}

/**
 * The filter pair a protein tile emits for a residue range.
 *
 * The genome region's shape (`genomeRegionFilters`) on protein coordinates:
 * a `MultiSelect` on the entity column carrying `[entity]` and a `RangeSlider`
 * on the position column carrying `[start, end]` (inclusive, so a single
 * residue is `[p, p]`). Both are ordinary column filters, so a residue or
 * variant table naming the same two columns narrows with no server change,
 * and every protein tile reads the range back by column name
 * (`residueRangeFromFilters`), whichever tile or sidebar control set it.
 *
 * `start: null` returns the cleared form of both halves (`value: []`), which
 * `mergeFiltersBySource` drops: that is how a tile resets its selection.
 */
export function residueRangeFilters(
  index: string,
  selection: ResidueRangeSelection,
): InteractiveFilter[] {
  const { entityColumn, positionColumn, dcId } = selection;
  const lo = selection.start;
  const hiRaw = selection.end ?? selection.start;
  const valid = lo != null && hiRaw != null && Number.isFinite(lo) && Number.isFinite(hiRaw);
  const range: [number, number] | [] = valid
    ? [Math.round(Math.min(lo, hiRaw)), Math.round(Math.max(lo, hiRaw))]
    : [];
  const entity = valid && selection.entity != null && selection.entity !== ''
    ? [String(selection.entity)]
    : [];
  const half = (
    halfIndex: string,
    value: string[] | [number, number] | [],
    column: string,
    componentType: 'MultiSelect' | 'RangeSlider',
  ): InteractiveFilter => ({
    index: halfIndex,
    value,
    source: 'residue_selection',
    column_name: column,
    interactive_component_type: componentType,
    metadata: {
      dc_id: dcId,
      column_name: column,
      interactive_component_type: componentType,
      selection_column: column,
    },
  });
  const rangeHalf = half(residueRangeFilterIndex(index), range, positionColumn, 'RangeSlider');
  return entityColumn
    ? [half(index, entity, entityColumn, 'MultiSelect'), rangeHalf]
    : [rangeHalf];
}

/** The entity a filter list names on `entityColumn`, when it names exactly
 *  one (any source: another tile's pick, a sidebar selector). */
export function residueEntityFromFilters(
  filters: readonly InteractiveFilter[],
  entityColumn: string | null | undefined,
): string | null {
  if (!entityColumn) return null;
  let entity: string | null = null;
  for (const f of filters) {
    if (filterColumn(f) !== entityColumn) continue;
    const v = f.value;
    if (Array.isArray(v)) {
      if (v.length === 0) continue;
      if (v.length !== 1) return null;
      entity = String(v[0]);
    } else if (typeof v === 'string' || typeof v === 'number') {
      entity = String(v);
    }
  }
  return entity;
}

/**
 * Read a residue range back out of the filter list, BY COLUMN NAME and from
 * any source, so another tile's click, a sidebar position slider or a table
 * of the same columns all drive a following tile the same way
 * (`regionFromFilters` for proteins).
 *
 * Returns `null` when no range is set on `positionColumn`, or when the entity
 * column carries several entities (a range on "A and B" is nowhere to look).
 * `entity` is `null` when nothing names one: the range then applies to
 * whichever entity the reading tile shows.
 */
export function residueRangeFromFilters(
  filters: readonly InteractiveFilter[],
  entityColumn: string | null | undefined,
  positionColumn: string,
): { entity: string | null; start: number; end: number } | null {
  let range: [number, number] | null = null;
  let entityValues = 0;
  let entity: string | null = null;
  for (const f of filters) {
    const column = filterColumn(f);
    if (entityColumn && column === entityColumn) {
      const v = f.value;
      const values = Array.isArray(v) ? v : v == null || v === '' ? [] : [v];
      if (values.length === 0) continue;
      entityValues = values.length;
      entity = values.length === 1 ? String(values[0]) : null;
    } else if (column === positionColumn && Array.isArray(f.value) && f.value.length === 2) {
      const lo = Number(f.value[0]);
      const hi = Number(f.value[1]);
      if (!Number.isFinite(lo) || !Number.isFinite(hi)) continue;
      const span: [number, number] = [Math.min(lo, hi), Math.max(lo, hi)];
      // Several range filters on the position column (a tile's pick and a
      // sidebar slider) all apply server-side, so what is left is their
      // intersection; an empty intersection selects nothing.
      range = range ? [Math.max(range[0], span[0]), Math.min(range[1], span[1])] : span;
    }
  }
  if (!range || range[0] > range[1]) return null;
  if (entityValues > 1) return null;
  return { entity, start: range[0], end: range[1] };
}

/**
 * `filters` without the position halves of every `residue_selection` on
 * `positionColumn`, whichever tile emitted them.
 *
 * For a tile that draws the whole protein along that column (a lollipop, a
 * per-residue profile): a picked range is a place to look, so the tile keeps
 * every position and shades the range instead of being clipped to it. The
 * entity half stays, so a pick on another protein still switches the tile to
 * that protein's rows.
 */
export function withoutResidueRanges(
  filters: InteractiveFilter[],
  positionColumn: string,
): InteractiveFilter[] {
  return filters.filter(
    (f) =>
      !(
        isResidueFilter(f) &&
        filterColumn(f) === positionColumn &&
        f.index.endsWith(RESIDUE_RANGE_INDEX_SUFFIX)
      ),
  );
}

/** The filter list a residue-emitting tile renders against: every filter
 *  except both halves of its own `residue_selection`, so it keeps drawing the
 *  whole protein and rings its pick instead of hiding the rest. */
export function filtersExcludingOwnResidue(
  filters: InteractiveFilter[],
  componentIndex: string,
): InteractiveFilter[] {
  const resIndex = residueRangeFilterIndex(componentIndex);
  return filters.filter(
    (f) => !(isResidueFilter(f) && (f.index === componentIndex || f.index === resIndex)),
  );
}

/**
 * The filter list a selection-source component should render against: every
 * dashboard filter *except* the one it emitted itself.
 *
 * A component that filtered on its own selection would only ever draw the rows
 * it already picked, so the selection could never be widened again. It keeps
 * every row and dims the excluded ones instead. A `spatial_cells` tile's legend
 * picks (`categoryFocusFilterIndex`) are part of its own selection.
 */
export function filtersExcludingOwn(
  filters: InteractiveFilter[],
  componentIndex: string,
  source: InteractiveFilterSource,
): InteractiveFilter[] {
  const focusIndex = categoryFocusFilterIndex(componentIndex);
  return filters.filter(
    (f) => !((f.index === componentIndex || f.index === focusIndex) && f.source === source),
  );
}

/**
 * The crossfilter rule for a selector tile: every dashboard filter except its
 * own selection AND every filter, from any source, on the column it selects
 * on (`selectionColumn`, see `advancedVizSelectionColumn`).
 *
 * Filters match by column name across data collections, so a protein tile's
 * residue pick (entity half on `entity`) or a sidebar picker on the same
 * column would otherwise narrow a scatter that selects on `entity` to the one
 * point it names, and the reader could no longer pick another. The tile keeps
 * every point and marks the named ones instead (`valuesOnColumn`). Filters on
 * any other column still narrow it. Without a selection column this is
 * `filtersExcludingOwn`.
 */
export function filtersForSelector(
  filters: InteractiveFilter[],
  componentIndex: string,
  source: InteractiveFilterSource,
  selectionColumn: string | null | undefined,
): InteractiveFilter[] {
  const others = filtersExcludingOwn(filters, componentIndex, source);
  return selectionColumn
    ? others.filter((f) => isTextPatternFilter(f) || filterColumn(f) !== selectionColumn)
    : others;
}

/** A text pattern (the `TextInput` control) names no identity: it narrows the
 *  rows by what they look like. A selector tile therefore keeps it as a filter
 *  even on its own selection column, and never reads it as a picked value
 *  (see `valuesOnColumn`): a pattern typed on a guide column narrows a scatter
 *  that selects guides, where a picked guide would only be marked on it. */
export function isTextPatternFilter(f: InteractiveFilter): boolean {
  return (f.interactive_component_type ?? f.metadata?.interactive_component_type) === 'TextInput';
}

/**
 * Every value the filters name on `column` (any source), as strings. With
 * `exclude`, the entry that component emitted from that source is skipped.
 */
export function valuesOnColumn(
  filters: readonly InteractiveFilter[],
  column: string | null | undefined,
  exclude?: { index: string; source: InteractiveFilterSource },
): Set<string> {
  const out = new Set<string>();
  if (!column) return out;
  for (const f of filters) {
    if (filterColumn(f) !== column || isTextPatternFilter(f)) continue;
    if (exclude && f.index === exclude.index && f.source === exclude.source) continue;
    const values = Array.isArray(f.value) ? f.value : [f.value];
    for (const x of values) if (x != null && x !== '') out.add(String(x));
  }
  return out;
}

/** Whether the dashboard still holds a non-empty selection this component emitted. */
export function hasOwnSelection(
  filters: InteractiveFilter[],
  componentIndex: string,
  source: InteractiveFilterSource,
): boolean {
  return filters.some(
    (f) =>
      f.index === componentIndex &&
      f.source === source &&
      Array.isArray(f.value) &&
      f.value.length > 0,
  );
}

/**
 * The sources a tile's "clear selection" affordance covers: the selections a
 * reader makes by pointing at the tile itself (a lasso, a row pick, a map
 * polygon, a thumbnail, a genome brush).
 *
 * Left out on purpose: `tree_selection` and `axis_selection`, whose tiles
 * carry their own clear control and keep their visual state locally, so a
 * clear from the chrome would drop the filter and leave the clade or the brush
 * drawn; and `group_filter`, which is never in the user's filter list.
 */
const CLEARABLE_SELECTION_SOURCES: ReadonlySet<InteractiveFilterSource> = new Set([
  'scatter_selection',
  'table_selection',
  'map_selection',
  'image_selection',
  'genome_selection',
  'residue_selection',
]);

/** The selection one tile currently contributes to the dashboard. */
export interface OwnSelection {
  /** The non-empty entries this tile emitted, the region's position half
   *  included. Empty when the tile has nothing selected. */
  filters: InteractiveFilter[];
  /** How many values are selected, for the "Clear selection (N)" label. A
   *  region's position half is a range, not picked values, so it adds none. */
  count: number;
}

/**
 * Read back the selection a tile has emitted, keyed on its own index (and the
 * `::pos` / `::res` index of a region's or residue range's second half, and
 * the `::chain` index of a residue pick on a complex) so another tile's
 * selection on the same column never counts as this one's.
 */
export function ownSelection(
  filters: readonly InteractiveFilter[],
  componentIndex: string,
): OwnSelection {
  const posIndex = genomePosFilterIndex(componentIndex);
  const resIndex = residueRangeFilterIndex(componentIndex);
  const chainIndex = chainSelectionFilterIndex(componentIndex);
  const focusIndex = categoryFocusFilterIndex(componentIndex);
  const halves = new Set([componentIndex, posIndex, resIndex, chainIndex, focusIndex]);
  const own: InteractiveFilter[] = [];
  let count = 0;
  let residueHalfOnly = false;
  let focusCount = 0;
  for (const f of filters) {
    if (!halves.has(f.index)) continue;
    if (!f.source || !CLEARABLE_SELECTION_SOURCES.has(f.source)) continue;
    const v = f.value;
    if (v == null || (Array.isArray(v) && v.length === 0)) continue;
    own.push(f);
    if (f.index === componentIndex) {
      const hinted = f.metadata?.selection_count;
      count += typeof hinted === 'number' ? hinted : Array.isArray(v) ? v.length : 1;
    }
    else if (f.index === resIndex || f.index === chainIndex) residueHalfOnly = true;
    else if (f.index === focusIndex) focusCount += Array.isArray(v) ? v.length : 1;
  }
  // A residue range on a single-entity tile has no entity half; it is still
  // one selection the reader can clear (so is a chain pick left on its own).
  if (count === 0 && residueHalfOnly) count = 1;
  // Legend picks alone count the types picked (with a brush, the brush counts).
  if (count === 0) count = focusCount;
  return { filters: own, count };
}

/** The cleared form of each entry, the `[]` shape `mergeFiltersBySource`
 *  drops. Emitting these one by one is what "clear this tile" means. */
export function clearedSelectionFilters(
  filters: readonly InteractiveFilter[],
): InteractiveFilter[] {
  return filters.map((f) => ({ ...f, value: [] }));
}

/**
 * Pick selection values from a Plotly ``selectedData`` / ``clickData`` event.
 * Mirrors ``extract_scatter_selection_values`` in
 * ``depictio/dash/modules/figure_component/callbacks/selection.py``.
 *
 * Plotly puts the original row identifier into ``customdata`` (an array of
 * arrays). ``selectionColumnIndex`` is the offset within each customdata row
 * that holds the value to filter on.
 */
/**
 * Figure types whose click carries one row's identity in `customdata`, so the
 * figure can be a cross-filter source: scatter clouds (lasso, box and click)
 * and the types whose marks are one row each when the builder puts the key
 * in `customdata` (a bar per variant, a heatmap cell per pair). Histograms,
 * boxes and pies aggregate rows into one mark, so a click there names no row
 * and stays inert. Only the scatter types also get a lasso by default: a lasso
 * on bars is not the gesture, and it would take the drag from pan and zoom.
 */
export function supportsPointSelection(visuType: unknown): boolean {
  return (
    visuType === 'scatter' ||
    visuType === 'scatter_3d' ||
    visuType === 'bar' ||
    visuType === 'heatmap'
  );
}

/** Figure types that default to a lasso / box drag when selection is on. */
export function selectsByDrag(visuType: unknown): boolean {
  return visuType === 'scatter' || visuType === 'scatter_3d';
}

export function extractScatterSelection(
  eventData: { points?: Array<{ customdata?: unknown }> } | null | undefined,
  selectionColumnIndex: number,
): string[] {
  if (!eventData || !eventData.points || eventData.points.length === 0) return [];

  const out: string[] = [];
  const seen = new Set<string>();
  for (const pt of eventData.points) {
    const cd = pt?.customdata;
    // Plotly may deliver per-point customdata as a plain Array, OR — when the
    // trace was built with the typed-array transport (``{dtype, bdata, shape}``)
    // and expanded by ``_fullData`` — as an object with numeric keys (``{0: 1}``).
    // Both cases support ``cd[i]`` lookup, so we just guard against scalars/null.
    if (cd == null || (typeof cd !== 'object')) continue;
    const raw = (cd as Record<number, unknown>)[selectionColumnIndex];
    if (raw === null || raw === undefined) continue;
    const v = String(raw);
    if (seen.has(v)) continue;
    seen.add(v);
    out.push(v);
  }
  return out;
}

/**
 * Pick selection values from AG Grid's selected rows. Mirrors
 * ``extract_row_selection_values`` in
 * ``depictio/dash/modules/table_component/callbacks/selection.py``.
 */
export function extractRowSelection(
  selectedRows: Array<Record<string, unknown>> | null | undefined,
  selectionColumn: string,
): string[] {
  if (!selectedRows || selectedRows.length === 0) return [];

  const out: string[] = [];
  const seen = new Set<string>();
  for (const row of selectedRows) {
    const raw = row?.[selectionColumn];
    if (raw === null || raw === undefined) continue;
    const v = String(raw);
    if (seen.has(v)) continue;
    seen.add(v);
    out.push(v);
  }
  return out;
}

/** The component index a residue pick's half belongs to (its entity half's index). */
function residuePickIndex(index: string): string {
  for (const suffix of [RESIDUE_RANGE_INDEX_SUFFIX, CHAIN_SELECTION_INDEX_SUFFIX]) {
    if (index.endsWith(suffix)) return index.slice(0, -suffix.length);
  }
  return index;
}

/**
 * Mark a selection a tile emits in the same gesture as its residue pick: the
 * label a `domain_architecture` domain click adds beside the domain's span,
 * the point selection a `lollipop` stem click adds beside the residue. It then
 * belongs to the pick, and `mergeFiltersBySource` drops it whenever the pick
 * is replaced or left behind. A selection the tile makes on its own (an `msa`
 * row click, an architecture group) stays unmarked and outlives the picks.
 * The server ignores the field.
 */
export function pairedWithResiduePick(filter: InteractiveFilter): InteractiveFilter {
  return { ...filter, paired_with: 'residue_selection' };
}

/** The tile whose residue gesture a filter belongs to: the emitting tile of a
 *  residue half (entity, `::res` or `::chain`) or of a selection marked with
 *  `pairedWithResiduePick`; null for every other filter. */
function residueGestureTile(f: InteractiveFilter): string | null {
  if (isResidueFilter(f)) return residuePickIndex(f.index);
  if (f.paired_with === 'residue_selection') return f.index;
  return null;
}

/**
 * Residue picks whose entity `next` no longer allows: `next` is another
 * source's pick of values on the entity column of the pick, and the pick's
 * entity is not among them. Returns their component indices.
 */
function residuePicksLeftBehind(
  filters: InteractiveFilter[],
  next: InteractiveFilter,
): Set<string> {
  const stale = new Set<string>();
  const column = filterColumn(next);
  const type = next.interactive_component_type ?? next.metadata?.interactive_component_type;
  if (isResidueFilter(next) || column == null || type === 'RangeSlider') return stale;
  if (!Array.isArray(next.value) || next.value.length === 0) return stale;
  const allowed = new Set(next.value.map(String));
  for (const f of filters) {
    if (!isResidueFilter(f) || filterColumn(f) !== column || !Array.isArray(f.value)) continue;
    if (residuePickIndex(f.index) !== f.index) continue;
    if (f.value.some((v) => !allowed.has(String(v)))) stale.add(f.index);
  }
  return stale;
}

/**
 * Add or replace a filter, deduping by ``(index, source)``.
 *
 * Regular interactive components have ``source === undefined`` and are keyed
 * by ``index`` alone. Selection sources (scatter/table/map) coexist with the
 * same ``index`` because a chart can both be filtered as a passive component
 * AND emit a selection — so we key by the tuple.
 *
 * Passing ``value === null | undefined | []`` clears the matching entry.
 *
 * A ``residue_selection`` also replaces the ones other tiles made on the same
 * column: the protein tiles of a tab share one residue range, so the last
 * gesture wins instead of intersecting with an older pick (a click on residue
 * 22 in 3D then a brush over 40-70 in the alignment would match nothing).
 *
 * A filter that moves the entity column elsewhere drops the residue picks made
 * on the old entity: after residue 30 of gene X, a click on gene Y in a gene
 * scatter would otherwise keep `gene=[X]` alongside `gene=[Y]` and match nothing.
 *
 * Either way the whole gesture of the tile goes, not only its filters on the
 * shared column: the entity and range halves, the chain half, and the
 * selection emitted with the pick (`pairedWithResiduePick`). A domain's label
 * left behind would keep the logo on that family and the hits table narrowed
 * to it; a chain left behind would narrow the next pick's tables to it.
 *
 * An entity or range half also starts its own tile's next pick: the chain
 * half and the paired selection of the previous pick go. Tiles emit them
 * after the pair, so a gesture that has them puts them back, and a pick on a
 * single-chain protein after one on a complex does not keep the old chain.
 * A tile's unmarked selections and the sidebar's filters (no source) are
 * never part of a gesture and stay.
 */
export function mergeFiltersBySource(
  filters: InteractiveFilter[],
  next: InteractiveFilter,
): InteractiveFilter[] {
  const sameResidueColumn = (f: InteractiveFilter) =>
    isResidueFilter(next) &&
    isResidueFilter(f) &&
    filterColumn(f) != null &&
    filterColumn(f) === filterColumn(next);
  const nextTile = isResidueFilter(next) ? residuePickIndex(next.index) : null;
  const startsPick = nextTile != null && !next.index.endsWith(CHAIN_SELECTION_INDEX_SUFFIX);
  // Tiles whose gesture ends whole: left behind by a move of the entity
  // column, or replaced on a shared column by another tile's residue filter.
  const ended = residuePicksLeftBehind(filters, next);
  for (const f of filters) {
    if (!sameResidueColumn(f)) continue;
    const tile = residuePickIndex(f.index);
    if (tile !== nextTile) ended.add(tile);
  }
  const inEndedGesture = (f: InteractiveFilter) => {
    const tile = residueGestureTile(f);
    if (tile == null) return false;
    if (ended.has(tile)) return true;
    // A new pick of the same tile: all but the pair halves, which the new
    // pair replaces half by half.
    const pairHalf = isResidueFilter(f) && !f.index.endsWith(CHAIN_SELECTION_INDEX_SUFFIX);
    return startsPick && tile === nextTile && !pairHalf;
  };
  const matches = (f: InteractiveFilter) =>
    (f.index === next.index && (f.source ?? null) === (next.source ?? null)) ||
    sameResidueColumn(f) ||
    inEndedGesture(f);

  const cleared =
    next.value === null ||
    next.value === undefined ||
    (Array.isArray(next.value) && next.value.length === 0);

  if (cleared) return filters.filter((f) => !matches(f));

  const without = filters.filter((f) => !matches(f));
  return [...without, next];
}

/**
 * Remove every filter with the given ``source``. Pass ``index`` to scope to a
 * single component (e.g. clearing one chart's lasso without touching others).
 */
export function clearFiltersBySource(
  filters: InteractiveFilter[],
  source: InteractiveFilterSource,
  index?: string,
): InteractiveFilter[] {
  return filters.filter((f) => {
    if (f.source !== source) return true;
    if (index !== undefined && f.index !== index) return true;
    return false;
  });
}

/**
 * True when at least one filter in the list comes from a selection event
 * (used to surface a "Clear all selections" affordance in the sidebar).
 */
export function hasSelectionFilters(filters: InteractiveFilter[]): boolean {
  return filters.some((f) => f.source !== undefined);
}

/**
 * Enrich an emitted filter with its source component's ``dc_id`` (looked up
 * from the dashboard's ``stored_metadata`` by index) so the backend's
 * link-resolver can map cross-DC filters. Interactive renderers don't carry
 * their own dc_id in the emitted shape — this lookup is the single source of
 * truth for the view and editor apps. Returns the update unchanged when a
 * dc_id is already present or no matching source can be found.
 */
export function enrichFilterWithDcId(
  update: InteractiveFilter,
  storedMetadata: StoredMetadata[] | undefined,
): InteractiveFilter {
  if (update.metadata?.dc_id) return update;
  const src = (storedMetadata ?? []).find((m) => String(m.index) === String(update.index));
  const dcId = src?.dc_id;
  if (!dcId) return update;
  return {
    ...update,
    metadata: {
      ...(update.metadata ?? {}),
      dc_id: dcId,
      column_name: update.column_name ?? update.metadata?.column_name,
      interactive_component_type:
        update.interactive_component_type ?? update.metadata?.interactive_component_type,
    },
  };
}

/**
 * Whether this component can produce a selection that becomes an analysis
 * group ("select & compare", issue #89).
 *
 * One predicate for all four selection sources, so the capability marker the
 * chrome draws and the gates the renderers use can never disagree about what
 * is selectable. Each arm mirrors its renderer's own enable check:
 *
 * - `figure` — only scatter / scatter_3d carry the per-row customdata a
 *   meaningful selection needs; aggregated visus emit per-bin envelopes.
 * - `table`  — row selection is opt-in per component.
 * - `map`    — see `isMapSelectionEnabled` (choropleth is excluded).
 * - `image`  — a gallery selects thumbnails, which requires an image column.
 * - `advanced_viz`: see `advancedVizSelectionColumn`, i.e. the embedding,
 *   Manhattan, profile and scatter plots and the UpSet's intersections, each
 *   opt-in and each needing a resolvable column.
 *
 * `hasHandler` folds in the caller's "is anyone listening" check, so read-only
 * hosts (catalog, project previews) advertise nothing.
 */
export function supportsSelectionGrouping(
  metadata: StoredMetadata,
  hasHandler: boolean,
): boolean {
  if (!hasHandler) return false;
  switch (metadata.component_type) {
    case 'figure':
      return (
        Boolean(metadata.selection_enabled) &&
        (metadata.visu_type === 'scatter' || metadata.visu_type === 'scatter_3d')
      );
    case 'table':
      return Boolean(metadata.row_selection_enabled);
    case 'map':
      return isMapSelectionEnabled(metadata, true);
    case 'image':
      return Boolean(metadata.image_column);
    case 'advanced_viz':
      return advancedVizSelectionColumn(metadata) !== undefined;
    case 'jbrowse':
      return Boolean(metadata.selection_enabled);
    default:
      return false;
  }
}
