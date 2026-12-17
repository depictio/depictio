/**
 * Sorting the categories of a plot, in the browser (#1488, #360).
 *
 * View only: the choice lives in the tile's state, is never saved in the
 * dashboard, and reorders the category axis of the figure the server already
 * drew (`categoryorder: 'array'`), so no new render is made. One pure function
 * serves the MultiQC tiles and the generic Plotly figures.
 *
 * Bars, box and violin traces (a strip plot is a box with its points) have a
 * category axis; a heatmap, a line or a scatter does not and is left alone.
 */

import { decodeBdata, isPlotlyTypedArray } from './plotlyData';

export type PlotSortKey = 'report' | 'name' | 'value' | 'group' | 'group_value';
export type PlotSortDir = 'asc' | 'desc';

export interface PlotSort {
  key: PlotSortKey;
  dir: PlotSortDir;
}

export const PLOT_SORT_DEFAULT: PlotSort = { key: 'report', dir: 'asc' };

/** The samples (or category values) one group holds, in legend order. */
export interface PlotSortGroup {
  name: string;
  members: ReadonlySet<string>;
}

export interface CategoryAxis {
  /** Layout key, e.g. `xaxis`, `yaxis2`. */
  axis: string;
  horizontal: boolean;
  /** In the order the figure lists them. */
  categories: string[];
  /** Bar total, or box/violin median, per category (same order). */
  values: number[];
}

const SORTABLE = new Set(['bar', 'box', 'violin']);

function arrayOf(v: unknown): unknown[] | null {
  if (Array.isArray(v)) return v;
  if (isPlotlyTypedArray(v)) return decodeBdata(v);
  if (ArrayBuffer.isView(v) && !(v instanceof DataView)) return Array.from(v as unknown as ArrayLike<unknown>);
  return null;
}

function axisKey(ref: unknown, base: 'x' | 'y'): string {
  const s = typeof ref === 'string' && /^[xy]\d*$/.test(ref) ? ref : base;
  return `${s[0]}axis${s.slice(1)}`;
}

function median(xs: number[]): number {
  const s = [...xs].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

/** The category axes of a figure, with each category's value. */
export function categoryAxes(data: readonly unknown[] | null | undefined): CategoryAxis[] {
  const byAxis = new Map<
    string,
    { horizontal: boolean; kind: 'bar' | 'box'; cats: Map<string, number[]> }
  >();
  for (const raw of data ?? []) {
    const t = raw as Record<string, unknown> | null;
    if (!t || typeof t !== 'object' || t.visible === false) continue;
    const type = typeof t.type === 'string' ? t.type : 'scatter';
    if (!SORTABLE.has(type)) continue;
    const horizontal = t.orientation === 'h';
    const catRaw = arrayOf(horizontal ? t.y : t.x);
    const valRaw = arrayOf(horizontal ? t.x : t.y);
    const kind = type === 'bar' ? 'bar' : 'box';
    let cats: unknown[];
    let vals: unknown[];
    if (catRaw?.length) {
      cats = catRaw;
      vals = valRaw ?? [];
    } else if (kind === 'box' && typeof t.name === 'string' && valRaw?.length) {
      // One box per trace: the trace's name is its category.
      cats = new Array(valRaw.length).fill(t.name);
      vals = valRaw;
    } else continue;
    const key = axisKey(horizontal ? t.yaxis : t.xaxis, horizontal ? 'y' : 'x');
    let entry = byAxis.get(key);
    if (!entry) {
      entry = { horizontal, kind, cats: new Map() };
      byAxis.set(key, entry);
    }
    if (entry.kind !== kind || entry.horizontal !== horizontal) continue;
    cats.forEach((c, i) => {
      if (c == null) return;
      const id = String(c);
      const list = entry!.cats.get(id) ?? [];
      const v = Number(vals[i]);
      if (Number.isFinite(v)) list.push(v);
      entry!.cats.set(id, list);
    });
  }
  return [...byAxis.entries()].map(([axis, e]) => {
    const categories = [...e.cats.keys()];
    const values = categories.map((c) => {
      const xs = e.cats.get(c)!;
      if (!xs.length) return 0;
      return e.kind === 'bar' ? xs.reduce((a, b) => a + b, 0) : median(xs);
    });
    return { axis, horizontal: e.horizontal, categories, values };
  });
}

/** Whether the figure has anything to sort. */
export function isSortable(data: readonly unknown[] | null | undefined): boolean {
  return categoryAxes(data).length > 0;
}

function orderCategories(
  axis: CategoryAxis,
  sort: PlotSort,
  groups: readonly PlotSortGroup[] | undefined,
): string[] {
  const idx = axis.categories.map((_, i) => i);
  const sign = sort.dir === 'desc' ? -1 : 1;
  const groupOf = (c: string): number => {
    const g = groups?.findIndex((x) => x.members.has(c)) ?? -1;
    return g;
  };
  const byValue = (a: number, b: number) => sign * (axis.values[a] - axis.values[b]);
  const byName = (a: number, b: number) =>
    sign * axis.categories[a].localeCompare(axis.categories[b], undefined, { numeric: true, sensitivity: 'base' });
  const cmp = (a: number, b: number): number => {
    switch (sort.key) {
      case 'name':
        return byName(a, b);
      case 'value':
        return byValue(a, b);
      case 'group':
      case 'group_value': {
        const ga = groupOf(axis.categories[a]);
        const gb = groupOf(axis.categories[b]);
        if (ga !== gb) {
          // Ungrouped samples close the plot, whichever the direction.
          if (ga < 0) return 1;
          if (gb < 0) return -1;
          return (sort.key === 'group' ? sign : 1) * (ga - gb);
        }
        return sort.key === 'group_value' ? byValue(a, b) : 0;
      }
      default:
        return 0;
    }
  };
  // Ties keep report order (the index tiebreak).
  return idx.sort((a, b) => cmp(a, b) || a - b).map((i) => axis.categories[i]);
}

/**
 * The layout with each category axis in the chosen order. `report` (or a group
 * sort with no groups) returns `layout` itself, so a memo downstream stays put.
 *
 * The array is the order the axis reads in the figure's frame: a horizontal
 * axis Plotly draws bottom-up (no reversed autorange) takes it reversed, so
 * the first category is always the top one.
 */
export function applyPlotSort(
  data: readonly unknown[] | null | undefined,
  layout: Record<string, unknown> | undefined,
  sort: PlotSort,
  groups?: readonly PlotSortGroup[],
): Record<string, unknown> {
  const base = layout ?? {};
  if (sort.key === 'report') return base;
  if ((sort.key === 'group' || sort.key === 'group_value') && !groups?.length) return base;
  const axes = categoryAxes(data);
  if (!axes.length) return base;
  const out: Record<string, unknown> = { ...base };
  for (const axis of axes) {
    const current = (base[axis.axis] ?? {}) as Record<string, unknown>;
    let order = orderCategories(axis, sort, groups);
    if (axis.horizontal && current.autorange !== 'reversed') order = order.reverse();
    out[axis.axis] = { ...current, categoryorder: 'array', categoryarray: order };
  }
  return out;
}

/** Why "by group" is off, for the menu's hover; null when it is on. */
export function groupSortReason(available: boolean, kind: 'multiqc' | 'figure'): string | null {
  if (available) return null;
  return kind === 'multiqc'
    ? 'Groups are known only when Analysis mode draws them on the plot (Overlay).'
    : 'Groups are known only when the category axis is the column the groups were made on.';
}
