/**
 * Small multiples, as a partition of rows rather than a property of any chart.
 *
 * A split is one idea: cut the rows into named subsets and draw the whole
 * component once per subset. Nothing in that sentence mentions what is being
 * drawn, which is why it works for a sunburst as readily as for a QQ plot:
 * the renderer is asked for nothing, it is simply built again against less
 * data. Whether a given kind *should* be split is a separate question, answered
 * per kind by `groupingModeForKind` at the end of this file.
 *
 * Every subset is expressed as extra `InteractiveFilter` entries appended to
 * the dashboard's own. That is the whole generalisation: because a cell is a
 * *list* of constraints and not a single "facet column", splitting by two
 * dimensions is the concatenation of two constraint lists, and splitting by
 * three is three. `crossPanels` is therefore about ten lines, and the wrapper
 * that renders panels never learns how many dimensions produced them.
 *
 * Riding on filters also means each panel goes through the ordinary fetch
 * path: server-side predicate building, cross-DC link resolution and the load
 * cache all apply, so a subset defined on one collection can narrow a
 * component reading another.
 */

import type { AdvancedVizKind, InteractiveFilter } from './api';
import { GROUP_FILTER_INDEX_PREFIX, GROUP_FILTER_SOURCE } from './selectionGroups';
import type { GroupRenderDef, GroupRenderState } from './selectionGroups';
import { phyloGroupingMode } from './components/advanced_viz/phyloGrouping';

/** One cell of a split: what to call it, and what to add to the filters. */
export interface PanelSpec {
  name: string;
  /** Tint for the panel's label. Absent means "use the default text colour". */
  color?: string;
  /** Constraints for this cell alone, appended to the dashboard's filters. */
  constraints: InteractiveFilter[];
}

/** A value constraint in the shape the group projection already uses, so the
 *  server treats a panel exactly as it treats an active group filter. */
function valueConstraint(
  key: string,
  columnName: string,
  values: string[],
  dcId?: string,
  exclude = false,
): InteractiveFilter {
  return {
    index: `${GROUP_FILTER_INDEX_PREFIX}panel:${key}`,
    value: values,
    column_name: columnName,
    interactive_component_type: 'MultiSelect',
    source: GROUP_FILTER_SOURCE,
    metadata: {
      dc_id: dcId,
      column_name: columnName,
      interactive_component_type: 'MultiSelect',
      // "In none of these": the server negates the value test, after resolving
      // the values through links like any other (`filter_excludes`).
      ...(exclude ? { exclude: true } : {}),
    },
  };
}

/** The rows no group holds. Kept in step with `OTHER_LABEL` / `OTHER_COLOR` in
 *  `depictio/api/v1/services/figure/groups.py`, which names the same rows in a
 *  server-faceted figure. */
export const OTHER_LABEL = 'Other';
export const OTHER_COLOR = '#adb5bd';

/** The first panel of the "what's new" split: every row. Kept in step with
 *  `OVERALL_LABEL` in `depictio/api/v1/services/figure/groups.py`. */
export const OVERALL_LABEL = 'All';
export const OVERALL_COLOR = '#495057';

/** `panels` after an "All" panel that narrows nothing. */
export function withOverallPanel(panels: PanelSpec[]): PanelSpec[] {
  return panels.length > 1 ? [{ name: OVERALL_LABEL, color: OVERALL_COLOR, constraints: [] }, ...panels] : panels;
}

/** One panel per analysis group, then "Other" when `showOther`: the rows in
 *  none of the groups, like the figures the server facets.
 *
 *  "Other" is one excluding constraint per (collection, column) the groups were
 *  drawn on, holding all their values there: a row is in no group when no
 *  group's values name it, and the constraints of a panel are a conjunction.
 *  Without it a single saved group was one panel, below the two a split needs,
 *  so it never split, while a column of the metadata panel (two values or
 *  more) did. */
export function panelsFromGroups(
  groups: GroupRenderDef[],
  { showOther = false }: { showOther?: boolean } = {},
): PanelSpec[] {
  const kept = groups.filter((g) => (g.values ?? []).length > 0);
  const panels: PanelSpec[] = kept.map((g) => ({
    name: g.name,
    color: g.color,
    constraints: [valueConstraint(g.name, g.column_name, g.values, g.dc_id)],
  }));
  if (!showOther || kept.length === 0) return panels;
  const union = new Map<string, { columnName: string; dcId?: string; values: Set<string> }>();
  for (const g of kept) {
    const key = `${g.dc_id ?? ''}\u0000${g.column_name}`;
    const slot = union.get(key) ?? { columnName: g.column_name, dcId: g.dc_id, values: new Set<string>() };
    for (const value of g.values) slot.values.add(value);
    union.set(key, slot);
  }
  panels.push({
    name: OTHER_LABEL,
    color: OTHER_COLOR,
    constraints: [...union.values()].map((slot) =>
      valueConstraint(
        `${OTHER_LABEL}:${slot.columnName}`,
        slot.columnName,
        [...slot.values],
        slot.dcId,
        true,
      ),
    ),
  });
  return panels;
}

/** One panel per distinct value of a column — the other half of the "Color by"
 *  control, where the dimension is a real column rather than saved groups. */
export function panelsFromColumnValues(
  columnName: string,
  values: string[],
  colorMap?: Record<string, string>,
  dcId?: string,
): PanelSpec[] {
  return values.map((value) => ({
    name: value,
    color: colorMap?.[value],
    constraints: [valueConstraint(`${columnName}=${value}`, columnName, [value], dcId)],
  }));
}

/**
 * Two dimensions at once: every combination of a cell from each.
 *
 * The constraints simply concatenate, because a filter list is already a
 * conjunction. Nothing downstream needs to know the panels came from two
 * sources rather than one.
 */
export function crossPanels(rows: PanelSpec[], columns: PanelSpec[]): PanelSpec[] {
  if (rows.length === 0) return columns;
  if (columns.length === 0) return rows;
  const out: PanelSpec[] = [];
  for (const row of rows) {
    for (const column of columns) {
      out.push({
        name: `${row.name} · ${column.name}`,
        color: row.color ?? column.color,
        constraints: [...row.constraints, ...column.constraints],
      });
    }
  }
  return out;
}

/** The dashboard's filters plus one cell's constraints. */
export function panelFilters(base: InteractiveFilter[], panel: PanelSpec): InteractiveFilter[] {
  return [...base, ...panel.constraints];
}

/**
 * The cells the dashboard's "Color by … / Split" control is asking for.
 *
 * The two halves of that control are two partitions of the same kind: saved
 * groups are value sets on a column, a categorical column is its own values.
 * Resolving both here is what lets one wrapper serve both, and what leaves
 * room for a second dimension later — `crossPanels` takes it from here without
 * anything downstream changing.
 */
/** The values a categorical control pins `columnName` to, or `null` when
 *  nothing in `filters` narrows that column to a named set. Ranges, free text
 *  and empty selections all answer `null`: they scope rows without naming
 *  which values survive, so they cannot say what the cells should be. */
function pinnedValues(
  columnName: string,
  filters: readonly InteractiveFilter[],
): Set<string> | null {
  const pinned = new Set<string>();
  for (const filter of filters) {
    if ((filter.column_name ?? filter.metadata?.column_name) !== columnName) continue;
    const kind = filter.interactive_component_type ?? filter.metadata?.interactive_component_type;
    if (kind !== 'MultiSelect' && kind !== 'Select' && kind !== 'SegmentedControl') continue;
    const raw = filter.value;
    for (const value of Array.isArray(raw) ? raw : [raw]) {
      if (typeof value === 'string' || typeof value === 'number') pinned.add(String(value));
    }
  }
  return pinned.size > 0 ? pinned : null;
}

export function panelsForGrouping(
  groupRender: GroupRenderState | undefined,
  filters: readonly InteractiveFilter[] = [],
): PanelSpec[] {
  if (!groupRender || groupRender.display !== 'facet') return [];
  if (groupRender.colorByGroup) {
    // The "what's new" split (keepColor) compares runs, all of them named:
    // there is no "Other" there, only its optional "All" panel.
    const showOther = !groupRender.keepColor && groupRender.showOther !== false;
    const panels = panelsFromGroups(groupRender.groups ?? [], { showOther });
    return groupRender.showOverall ? withOverallPanel(panels) : panels;
  }
  const column = groupRender.colorByColumn;
  // A column split needs its value set up front, and the palette the dashboard
  // computed from the column's unfiltered universe is exactly that.
  if (!column?.colorMap) return [];
  const universe = Object.keys(column.colorMap);
  if (universe.length === 0) return [];
  // A filter on that same column is the user naming the cells they want, so a
  // column with more values than a grid can hold becomes splittable by being
  // narrowed first rather than being refused outright. Colours still come from
  // the unfiltered palette, so a value keeps its tint however far you narrow.
  const pinned = pinnedValues(column.columnName, filters);
  const values = pinned ? universe.filter((value) => pinned.has(value)) : universe;
  // An empty intersection means the filter names values this palette never saw,
  // which is a different column wearing the same name. Split on nothing.
  if (values.length === 0) return [];
  return panelsFromColumnValues(column.columnName, values, column.colorMap);
}

/** Above this many groups the split is refused and the component renders whole.
 *  One fetch per panel, and small multiples stop being legible well before
 *  this. Deliberately well under the server's `MAX_FACET_CATEGORIES` (12),
 *  which faces a single query rather than one per panel. */
export const MAX_PANELS = 6;

/** What a chart type does when the dashboard asks to split by groups: deal
 *  itself into panels, colour its marks by group in one panel, or neither. */
export type GroupingMode = 'split' | 'colour' | 'none';

/**
 * The split policy, per kind.
 *
 * Keyed on the kind rather than on anything the rows could reveal, because the
 * answer is about what the chart means, not about what it was fed. Typed over
 * every kind the client knows, so a new kind does not compile until someone
 * has placed it.
 */
export const GROUPING_MODE_BY_KIND: Readonly<Record<AdvancedVizKind, GroupingMode>> = {
  // Split. A group is a subset of the rows the chart summarises, so the chart
  // rebuilt from each subset is a real answer, and side by side is how those
  // distributions are compared.
  qq: 'split',
  rarefaction: 'split',
  coverage_track: 'split',
  stacked_bar: 'split',
  stacked_taxonomy: 'split',
  sunburst: 'split',
  sankey: 'split',
  oncoplot: 'split',
  signal_matrix: 'split',
  // A panel per group: a matrix of samples by samples keeps the columns of its
  // rows (the worker cuts both axes), so each panel is that group against
  // itself, clustered on its own. In the overlay the groups are a strip above
  // the columns.
  complex_heatmap: 'split',

  // Colour in one panel. The marks share one coordinate space, and panels cost
  // the comparison the chart exists for: an ordination rebuilt per group is a
  // different ordination with incomparable axes, a Manhattan loses its
  // genome-wide axis. Drawn whole these also keep their selection tool, which
  // read-only panels drop, and they are where groups are drawn in the first
  // place. Each renderer colours by group itself.
  embedding: 'colour',
  manhattan: 'colour',
  scatter_xy: 'colour',
  profile: 'colour',
  volcano: 'colour',
  ma: 'colour',
  lollipop: 'colour',
  da_barplot: 'colour',
  metric_ci_bars: 'colour',
  // Cells sit in the frame of their image: a per-group panel would redraw the
  // same tissue with holes in it, so a group is a colour on the cells.
  spatial_cells: 'colour',

  // Neither. Either the rows are not samples a group can name (terms, truth-set
  // results, one locus's structure), or a subset re-derives the layout itself
  // (a tree, a clustered matrix, set intersections), so panels would not be
  // comparable. Drawn whole and badged, so the tile does not pass for one that
  // honoured the split. Whatever they already do with filters is untouched.
  // The full tree. Summarised by rank it splits: `groupingModeForComponent`.
  phylogenetic: 'none',
  dot_plot: 'none',
  upset_plot: 'none',
  enrichment: 'none',
  pr_benchmark: 'none',
  roc_pr_curve: 'none',
  confusion_matrix: 'none',
  fusion_structure: 'none',
  gene_arrow_track: 'none',
  gsea_running_score: 'none',
  sashimi: 'none',
  // A binned matrix re-derived per group would rebuild its own bins and axes.
  // Neither renderer takes a `groupRender`
  // prop (no selection/grouping wiring; see the kind's renderer docstring).
  contact_map: 'none',
  knee_plot: 'none',
  damage_profile: 'none',
  // Same genome-wide axis as the Manhattan, so splitting is out for the same
  // reason; the genome view colours by chromosome or by its category column
  // and does not take the dashboard's groups, so it is honest about doing
  // neither.
  genome_view: 'none',
  strandseq: 'none',
  // Computed on demand between two groups: the groups are the input, not a
  // split to apply on top.
  group_compare: 'none',
  // One gene's lanes, a segment profile and a chord ring each read as one
  // figure; per-group copies would not share an axis worth comparing.
  transcript_structure: 'none',
  cnv_profile: 'none',
  genome_chord: 'none',
  // A karyotype already draws one per sample when `sample_col` is bound, on
  // one shared length scale; per-group copies would rebuild that scale.
  ideogram: 'none',
  // One row read as text: there is no mark for a group to colour and no
  // distribution for a panel to re-derive.
  record_card: 'none',
  // Every polyline already stands for one sample, and the axes are shared, so
  // splitting would redraw the same axes beside each other; the kind colours by
  // its own `group_col` rather than taking the dashboard's groups.
  parallel_coordinates: 'none',
  // One entity's structure, alignment or residue ruler: a residue axis shared
  // with the linked protein tiles, which per-group copies would break.
  molecule_3d: 'none',
  msa: 'none',
  sequence_track: 'none',
  // The same residue axis, one entity at a time: a profile HMM's logo, the
  // secondary-structure ribbon, a protein's domain layout, its PAE matrix and
  // its backbone angles. Each is bound to the entity the linked protein tiles
  // show, so per-group copies would draw the same protein side by side.
  hmm_logo: 'none',
  secondary_structure: 'none',
  domain_architecture: 'none',
  pae_matrix: 'none',
  ramachandran: 'none',
  // One box per feature across every sample: the rows are features, which no
  // sample group names, and a per-group copy would rank them again on its own
  // axis, so two panels would not share the order the picture is about.
  ranked_distribution: 'none',
  // One row per sample already: a group is a set of rows, and the grid shows
  // it by its rows, not by panels re-deriving columns, colours and the allele
  // legend's frequencies per subset. Drawn whole and badged.
  allele_grid: 'none',
  // Parents live in other rows of the same table: a per-group copy would draw
  // a child under a parent that the group filtered out. Drawn whole and badged.
  pedigree: 'none',
  // One ordering of candidates: a per-group copy would rank the same rows again
  // on its own subset, so two tables would not share the order the list is about.
  ranked_table: 'none',
};

/** The policy for `vizKind`.
 *
 *  A kind missing from the map (one the server knows and this client does not
 *  yet) is split, which is what every kind did before the policy existed: a
 *  new chart keeps the generic behaviour until someone decides otherwise.
 *  `ancombc_differentials` is the legacy name of `da_barplot`, still carried by
 *  dashboards saved before the two were merged. */
export function groupingModeForKind(vizKind: string): GroupingMode {
  const kind = vizKind === 'ancombc_differentials' ? 'da_barplot' : vizKind;
  return Object.prototype.hasOwnProperty.call(GROUPING_MODE_BY_KIND, kind)
    ? GROUPING_MODE_BY_KIND[kind as AdvancedVizKind]
    : 'split';
}

/** The policy for one component: its kind's, except where the answer depends on
 *  how it is configured. A phylogenetic tile summarised by rank splits (each
 *  panel is that group's share of every lineage), the full tree does not (a
 *  tree cut per group loses the topology it is read against). */
export function groupingModeForComponent(vizKind: string, config?: unknown): GroupingMode {
  if (vizKind === 'phylogenetic') {
    return phyloGroupingMode(config as Parameters<typeof phyloGroupingMode>[0]);
  }
  return groupingModeForKind(vizKind);
}

/** What the dashboard's Overlay / Split switch does to a component: whether
 *  the groups show in colour in one panel, and whether it is dealt into a
 *  panel per group. */
export interface GroupDisplays {
  overlay: boolean;
  split: boolean;
}

/**
 * Split kinds that also colour their marks by group when drawn whole, in the
 * Overlay display. Their points are rows, matched to the groups by identity
 * (`splitFigureByGroups`, reported through `useReportGroupColouring`). The
 * other split kinds aggregate — a bar or a band is already a sum — and an
 * overlay draws them as they were.
 */
const SPLIT_KINDS_COLOURED_WHOLE: ReadonlySet<string> = new Set<AdvancedVizKind>([
  'qq',
  'rarefaction',
  'coverage_track',
  // A bar per sample keeps its taxa's colours: the groups are a strip above
  // the bars, one cell per sample.
  'stacked_bar',
  'stacked_taxonomy',
  // Likewise a heatmap: the groups are a strip above its columns.
  'complex_heatmap',
]);

/**
 * `groupingModeForKind` as the two displays see it: a 'colour' kind overlays
 * and is never split, a 'split' kind is split and overlays only when its
 * renderer colours by group, a 'none' kind does neither.
 */
export function groupDisplaysForKind(vizKind: string, config?: unknown): GroupDisplays {
  const mode = groupingModeForComponent(vizKind, config);
  if (mode === 'colour') return { overlay: true, split: false };
  if (mode === 'split') return { overlay: SPLIT_KINDS_COLOURED_WHOLE.has(vizKind), split: true };
  return { overlay: false, split: false };
}

/** Whether the dashboard is asking for this split, the kind takes it, and it
 *  is small enough to honour. Read by the dispatch before it decides how to
 *  render. */
export function shouldSplitIntoPanels(
  panels: PanelSpec[],
  vizKind: string,
  config?: unknown,
): boolean {
  if (groupingModeForComponent(vizKind, config) !== 'split') return false;
  return panels.length > 1 && panels.length <= MAX_PANELS;
}

/** The panels a split shows: every one but those that drew nothing, unless
 *  none drew anything, when they all stay so the tile still says why it is
 *  empty. An empty "Other" or a group with no rows here says nothing. */
export function visiblePanelIndices(count: number, empty: ReadonlySet<number>): number[] {
  const all = Array.from({ length: count }, (_, i) => i);
  const drawn = all.filter((i) => !empty.has(i));
  return drawn.length > 0 ? drawn : all;
}
