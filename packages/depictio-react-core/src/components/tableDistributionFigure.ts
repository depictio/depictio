/**
 * The Distribution view of a table tile: one violin per formatted numeric
 * column with the rows drawn over it as points, coloured by the active
 * grouping. Pure builders (figure and request) so the figure is tested rather
 * than looked at; `TableDistribution.tsx` only fetches and draws.
 *
 * The rows come from the render endpoint's `distribution` (the filtered rows,
 * thinned to a cap server-side, mirrored offline), never from the grid.
 */
import type { GroupRenderState } from '../selectionGroups';
import type { TableDistributionRequest } from '../api';
import { rowGroup } from './tableGroups';

/** Most columns one Distribution view draws; further ones are left out. */
export const DISTRIBUTION_MAX_COLUMNS = 12;

/** The columns to ask for: the numeric columns of the tile with a format, then
 *  the columns a grouping and the row key read. */
export function distributionRequest(
  numericColumns: readonly string[],
  groupRender: GroupRenderState | undefined,
  keyColumn: string | undefined,
): TableDistributionRequest {
  const extra: string[] = [];
  if (groupRender?.colorByGroup) for (const g of groupRender.groups) extra.push(g.column_name);
  else if (groupRender?.colorByColumn) extra.push(groupRender.colorByColumn.columnName);
  if (keyColumn) extra.push(keyColumn);
  return {
    columns: numericColumns.slice(0, DISTRIBUTION_MAX_COLUMNS),
    extra: [...new Set(extra)],
  };
}

/** Deterministic horizontal offset (-0.7..0.7) of the i-th point, so a redraw
 *  never moves a point. */
export function jitter(i: number): number {
  const h = Math.imul(i + 1, 2654435761) >>> 0;
  return ((h % 1000) / 1000 - 0.5) * 1.4;
}

export interface DistributionTheme {
  text: string;
  grid: string;
  base: string;
  other: string;
  /** Each formatted column's own colour (its palette, resolved), so a violin
   *  and its points match the column's header and bars. */
  columnColors?: Record<string, string>;
}

/** `rgb(r, g, b)` / `rgba(...)` as the same colour at `alpha`; anything else
 *  (a name, a hex) comes back untouched. */
export function withAlpha(color: string, alpha: number): string {
  const m = /^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)/.exec(color);
  return m ? `rgba(${m[1]}, ${m[2]}, ${m[3]}, ${alpha})` : color;
}

function columnColor(theme: DistributionTheme, column: string): string {
  return theme.columnColors?.[column] ?? theme.base;
}

type Row = Record<string, unknown>;

/** One scatter trace per (column, group). `group: null` is every row of a
 *  table with no grouping, or the rows of no group. */
export interface StripSeries {
  column: string;
  name: string;
  color: string;
  x: number[];
  y: number[];
  keys: Array<string | null>;
}

export function stripSeries(
  rows: readonly Row[],
  columns: readonly string[],
  groupRender: GroupRenderState | undefined,
  keyColumn: string | undefined,
  theme: DistributionTheme,
  dcId?: string,
): StripSeries[] {
  const out: StripSeries[] = [];
  const grouped = !!groupRender && (groupRender.colorByGroup || !!groupRender.colorByColumn);
  for (const column of columns) {
    const byName = new Map<string, StripSeries>();
    rows.forEach((row, i) => {
      const v = row[column];
      if (typeof v !== 'number' || !Number.isFinite(v)) return;
      const g = grouped ? rowGroup(row, groupRender, dcId) : null;
      const name = g ? g.name : grouped ? 'Other' : 'Rows';
      const color = g ? g.color : grouped ? theme.other : columnColor(theme, column);
      let s = byName.get(name);
      if (!s) {
        s = { column, name, color, x: [], y: [], keys: [] };
        byName.set(name, s);
      }
      s.x.push(jitter(i));
      s.y.push(v);
      const key = keyColumn ? row[keyColumn] : undefined;
      s.keys.push(key === null || key === undefined ? null : String(key));
    });
    out.push(...byName.values());
  }
  return out;
}

/** Plotly data + layout: one subplot (own y axis) per column, a violin behind
 *  the strip. */
export function distributionFigure(
  rows: readonly Row[],
  columns: readonly string[],
  groupRender: GroupRenderState | undefined,
  keyColumn: string | undefined,
  theme: DistributionTheme,
  dcId?: string,
): { data: Array<Record<string, unknown>>; layout: Record<string, unknown> } {
  const data: Array<Record<string, unknown>> = [];
  const layout: Record<string, unknown> = {
    grid: { rows: 1, columns: Math.max(1, columns.length), pattern: 'independent', xgap: 0.06 },
    paper_bgcolor: 'rgba(0,0,0,0)',
    plot_bgcolor: 'rgba(0,0,0,0)',
    font: { color: theme.text },
    margin: { l: 40, r: 8, t: 8, b: 30 },
    // Ungrouped, every column has its own colour: a one-entry legend would
    // name just one of them.
    showlegend: !!groupRender && (groupRender.colorByGroup || !!groupRender.colorByColumn),
    legend: { orientation: 'h', y: -0.12 },
    hovermode: 'closest',
    dragmode: 'pan',
  };
  columns.forEach((column, c) => {
    const n = c + 1;
    const suffix = n === 1 ? '' : String(n);
    const values = rows
      .map((r) => r[column])
      .filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    layout[`xaxis${suffix}`] = {
      range: [-1, 1],
      showticklabels: false,
      zeroline: false,
      showgrid: false,
      fixedrange: true,
      title: { text: column, font: { size: 11 } },
    };
    layout[`yaxis${suffix}`] = {
      gridcolor: theme.grid,
      zeroline: false,
      automargin: true,
    };
    data.push({
      type: 'violin',
      y: values,
      x0: 0,
      width: 1.6,
      xaxis: `x${suffix}`,
      yaxis: `y${suffix}`,
      points: false,
      box: { visible: true, width: 0.12 },
      meanline: { visible: true },
      fillcolor: withAlpha(columnColor(theme, column), 0.1),
      line: { color: withAlpha(columnColor(theme, column), 0.7), width: 1.2 },
      hoverinfo: 'skip',
      showlegend: false,
      name: column,
    });
  });
  const seenLegend = new Set<string>();
  for (const s of stripSeries(rows, columns, groupRender, keyColumn, theme, dcId)) {
    const n = columns.indexOf(s.column) + 1;
    const suffix = n === 1 ? '' : String(n);
    const first = !seenLegend.has(s.name);
    seenLegend.add(s.name);
    data.push({
      type: 'scattergl',
      mode: 'markers',
      x: s.x,
      y: s.y,
      customdata: s.keys.map((k) => [k]),
      xaxis: `x${suffix}`,
      yaxis: `y${suffix}`,
      name: s.name,
      legendgroup: s.name,
      showlegend: first,
      marker: { color: s.color, size: 5, opacity: 0.8 },
      hovertemplate: `%{customdata[0]}<br>${s.column}: %{y}<extra>${s.name}</extra>`,
    });
  }
  return { data, layout };
}

/** "Showing 1,200 of 25,000 rows" / "25 rows". */
export function sampledLabel(sampled: number, total: number): string {
  const f = (n: number) => n.toLocaleString('en-US');
  return sampled < total ? `Showing ${f(sampled)} of ${f(total)} rows` : `${f(total)} rows`;
}
