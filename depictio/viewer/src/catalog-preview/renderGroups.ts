/**
 * The render switcher of a catalog output, grouped by what a render is.
 *
 * `renders_as` lists renders in the order a module author wrote them, which
 * put a KPI or a filter first as often as a plot. A reader comes to see the
 * figures, so the switcher shows them first, one kind per plot type (Figure,
 * Advanced viz, MultiQC...), then cards, filters, tables. A kind no group
 * names goes last, as is.
 * Pure, so the order is tested without rendering the page.
 */

export interface RenderGroup {
  key: string;
  /** The kind's name; empty for a plot kind, which takes its type's label. */
  label: string;
  /** The component type whose depictio visual (icon, colour) stands for the
   *  kind: the same as in the "new component" grid, once per kind. */
  type: string;
  /** Indices into the output's `renders`, in their authored order. */
  indices: number[];
}

/** Plot types: one kind each, named and coloured by the type itself, so a tab
 *  never wears one type's colour over another type's renders. */
const PLOT_TYPES: readonly string[] = [
  'figure',
  'advanced_viz',
  'multiqc',
  'image',
  'jbrowse',
  'map',
  'geojson',
  'phylogeny',
];

/** The other kinds, after the plots, in this order. */
const GROUPS: ReadonlyArray<{ key: string; label: string; types: readonly string[] }> = [
  { key: 'cards', label: 'Cards', types: ['card'] },
  { key: 'filters', label: 'Filters', types: ['interactive'] },
  { key: 'tables', label: 'Tables', types: ['table'] },
];

export function groupRenders(types: readonly string[]): RenderGroup[] {
  // Plot kinds in the order their first render was authored.
  const plots: RenderGroup[] = [];
  const out: RenderGroup[] = GROUPS.map((g) => ({
    key: g.key,
    label: g.label,
    type: g.types[0],
    indices: [],
  }));
  const other: RenderGroup = { key: 'other', label: 'Other', type: '', indices: [] };
  types.forEach((type, i) => {
    if (PLOT_TYPES.includes(type)) {
      let group = plots.find((g) => g.type === type);
      if (!group) {
        group = { key: `plot:${type}`, label: '', type, indices: [] };
        plots.push(group);
      }
      group.indices.push(i);
      return;
    }
    const at = GROUPS.findIndex((g) => g.types.includes(type));
    const group = at >= 0 ? out[at] : other;
    group.indices.push(i);
    if (!group.type) group.type = type;
  });
  return [...plots, ...out, other].filter((g) => g.indices.length > 0);
}

/** The render the page opens on: the first plot, else the first render. */
export function firstRender(types: readonly string[]): number {
  const groups = groupRenders(types);
  return groups.length ? groups[0].indices[0] : 0;
}

/** A render's name on its button: its title, cut with an ellipsis past `max`. */
export function renderButtonLabel(title: unknown, fallback: string, max = 36): string {
  const text = typeof title === 'string' && title.trim() ? title.trim() : fallback;
  return text.length > max ? `${text.slice(0, max - 1).trimEnd()}\u2026` : text;
}
