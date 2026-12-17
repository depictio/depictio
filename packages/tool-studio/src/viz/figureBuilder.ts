/**
 * Build a Plotly `{data, layout}` for a UI-mode figure from the in-memory
 * fixture — what the offline api shim serves `previewFigure` / `renderFigure`
 * from.
 *
 * IMPORTANT: this is a CLIENT-SIDE APPROXIMATION, the instant first answer.
 * depictio's authoritative figure is built in Python by plotly-express
 * (`create_figure_from_data`); Tool Studio runs that very code under Pyodide
 * (`./exactFigures.ts`) and swaps its figure in once the engine has loaded in
 * the background. This builder serves until then, and whenever the exact path
 * cannot (Pyodide unavailable, a package it lacks), so facets, trendlines and
 * marginals are not reproduced here and the theme is only close.
 */
// Import the shared palette from its module directly (not the barrel) so we
// don't pull react-core's full renderer tree — and its heavy peers — into this
// backend-less bundle.
import { TAB10_PALETTE } from 'depictio-react-core/colors';
import {
  computeReferenceStat,
  referenceStatLabel,
} from 'depictio-react-core/components/advanced_viz/referenceStats';
import type { FigureRender, ParsedFixture, RenderSpec } from '../types';

/** Tags a guide line so `applyPlotlyTheme` gives it the scheme's guide colour. */
export const REFERENCE_LINE_NAME = 'reference_line';

export interface PlotlyFigure {
  data: Record<string, unknown>[];
  layout: Record<string, unknown>;
  /** dict_kwargs the client preview can't reproduce (facets, trendline,
   *  marginals…) but that ARE exported and rendered by depictio. Surfaced as a
   *  note under the preview so the author knows they're not being ignored. */
  ignoredParams?: string[];
}

/** Reason a render can't be previewed (heavy advanced_viz, missing binding). */
export interface PreviewUnavailable {
  unavailable: true;
  reason: string;
}

export type PreviewResult = PlotlyFigure | PreviewUnavailable;

export function isUnavailable(r: PreviewResult): r is PreviewUnavailable {
  return (r as PreviewUnavailable).unavailable === true;
}

// ── column accessors ───────────────────────────────────────────────────────

function col(rows: Record<string, unknown>[], name?: string): unknown[] {
  if (!name) return [];
  return rows.map((r) => r[name]);
}
function numCol(rows: Record<string, unknown>[], name?: string): number[] {
  return col(rows, name).map((v) => (v === '' || v == null ? NaN : Number(v)));
}
function isNumericColumn(fixture: ParsedFixture, name?: string): boolean {
  const c = fixture.columns.find((x) => x.name === name);
  return c ? c.dtype === 'Int64' || c.dtype === 'Float64' : false;
}

const baseLayout = (): Record<string, unknown> => ({
  autosize: true,
  margin: { l: 50, r: 20, t: 30, b: 45 },
  showlegend: true,
});

// Plotly.js has no Plotly-Express engine, so these px-only kwargs can't be
// reproduced client-side — they're exported and rendered faithfully by
// depictio. We list any that are set so the preview can flag them.
const EXPORT_ONLY_KWARGS = [
  'facet_col',
  'facet_row',
  'facet_col_wrap',
  'trendline',
  'trendline_options',
  'marginal',
  'marginal_x',
  'marginal_y',
  'animation_frame',
  'animation_group',
] as const;

// Marker symbols cycled for a categorical `symbol` binding (mirrors px order).
const MARKER_SYMBOLS = ['circle', 'square', 'diamond', 'cross', 'x', 'triangle-up', 'star', 'pentagon', 'hexagon', 'triangle-down'];

const asBool = (v: unknown): boolean => v === true || v === 'true' || v === 'True' || v === '1';
const asNum = (v: unknown): number | undefined => {
  if (v === '' || v == null) return undefined;
  const n = Number(v);
  return Number.isFinite(n) ? n : undefined;
};
/** Parse a range kwarg ("0,10" or "[0, 10]") into [min, max] if both finite. */
const asRange = (v: unknown): [number, number] | undefined => {
  if (v == null || v === '') return undefined;
  const nums = String(v)
    .replace(/[[\]]/g, '')
    .split(',')
    .map((s) => Number(s.trim()))
    .filter((n) => Number.isFinite(n));
  return nums.length >= 2 ? [nums[0], nums[1]] : undefined;
};

// ── basic figures (visu_type + dict_kwargs) ────────────────────────────────

/**
 * The figure's `reference_lines`, as depictio's server builder draws them
 * (`services/figure/reference_lines.py`): dashed, in the scheme's guide colour
 * (set by `applyPlotlyTheme`), named on the plot.
 * A `stat` line is placed on the whole fixture, which is every row the Studio
 * has, and named as such ("median of this table").
 */
function applyReferenceLines(
  layout: Record<string, unknown>,
  render: FigureRender,
  rows: Record<string, unknown>[],
): void {
  const shapes: Record<string, unknown>[] = [];
  const annotations: Record<string, unknown>[] = [];
  for (const ref of render.reference_lines ?? []) {
    const value =
      ref.value !== undefined
        ? ref.value
        : ref.stat && ref.column
          ? computeReferenceStat(col(rows, ref.column), ref.stat)
          : null;
    if (value === null || !Number.isFinite(value)) continue;
    const label =
      ref.label || (ref.value === undefined && ref.stat ? referenceStatLabel(ref.stat) : `${ref.axis} = ${value}`);
    // Coloured by `applyPlotlyTheme`, which knows the scheme.
    const name = REFERENCE_LINE_NAME;
    const line = { width: 1, dash: 'dash' };
    const font = { size: 10 };
    if (ref.axis === 'y') {
      shapes.push({ name, type: 'line', xref: 'paper', x0: 0, x1: 1, y0: value, y1: value, line });
      annotations.push({ name, xref: 'paper', x: 1, y: value, text: label, showarrow: false, xanchor: 'right', yanchor: 'bottom', font });
    } else {
      shapes.push({ name, type: 'line', yref: 'paper', y0: 0, y1: 1, x0: value, x1: value, line });
      annotations.push({ name, yref: 'paper', y: 1, x: value, text: label, showarrow: false, xanchor: 'left', yanchor: 'top', font });
    }
  }
  if (shapes.length) {
    layout.shapes = [...((layout.shapes as unknown[]) ?? []), ...shapes];
    layout.annotations = [...((layout.annotations as unknown[]) ?? []), ...annotations];
  }
}

function buildBasicFigure(fixture: ParsedFixture, render: FigureRender): PreviewResult {
  const { rows } = fixture;
  if (render.code != null) {
    return { unavailable: true, reason: 'Code-mode figure — run it in Code Mode or depictio.' };
  }
  // A sunburst / treemap sums a `path` hierarchy, and a list `y` or a `y2`
  // series draws more than this quick preview's one trace per group: the exact
  // (Pyodide) preview renders them; this one says so rather than drawing a lookalike.
  if (render.visu_type === 'sunburst' || render.visu_type === 'treemap') {
    return { unavailable: true, reason: 'Hierarchies render in the exact preview only.' };
  }
  if (Array.isArray(render.dict_kwargs?.y) || render.dict_kwargs?.y2) {
    return { unavailable: true, reason: 'Several series render in the exact preview only.' };
  }
  const kw = render.dict_kwargs ?? {};
  const x = kw.x;
  const y = kw.y;
  const color = kw.color;
  const symbol = kw.symbol;
  const sizeCol = kw.size;
  const textCol = kw.text;

  if (!x && render.visu_type !== 'box' && render.visu_type !== 'violin' && render.visu_type !== 'strip') {
    return { unavailable: true, reason: 'Set an x binding to preview.' };
  }

  const layout = baseLayout();
  layout.xaxis = { title: { text: x || '' } };
  layout.yaxis = { title: { text: y || '' } };

  // ── styling kwargs that map onto plotly.js layout / traces ────────────────
  if (asBool(kw.log_x)) (layout.xaxis as Record<string, unknown>).type = 'log';
  if (asBool(kw.log_y)) (layout.yaxis as Record<string, unknown>).type = 'log';
  const rangeX = asRange(kw.range_x);
  if (rangeX) (layout.xaxis as Record<string, unknown>).range = rangeX;
  const rangeY = asRange(kw.range_y);
  if (rangeY) (layout.yaxis as Record<string, unknown>).range = rangeY;
  if (kw.title) layout.title = { text: kw.title };
  const opacity = asNum(kw.opacity);
  const horizontal = kw.orientation === 'h';

  // Group rows by categorical color and/or symbol → one trace per combination
  // (mirrors plotly-express). Continuous (numeric) color uses a colorscale
  // instead of grouping and is handled per-trace below.
  const colorCat = color && !isNumericColumn(fixture, color);
  const symbolCat = symbol && !isNumericColumn(fixture, symbol);
  const grouping = Boolean(colorCat || symbolCat);
  const colorVals = colorCat ? rows.map((r) => String(r[color] ?? '—')) : null;
  const symbolVals = symbolCat ? rows.map((r) => String(r[symbol] ?? '—')) : null;
  const colorCats = colorVals ? [...new Set(colorVals)] : [];
  const symbolCats = symbolVals ? [...new Set(symbolVals)] : [];

  const groups = new Map<string, number[]>();
  if (grouping) {
    rows.forEach((_, i) => {
      const key = `${colorVals?.[i] ?? ''} ${symbolVals?.[i] ?? ''}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key)!.push(i);
    });
  } else {
    groups.set('all', rows.map((_, i) => i));
  }

  const pick = <T,>(arr: T[], idx: number[]) => idx.map((i) => arr[i]);
  const xs = col(rows, x);
  const ys = numCol(rows, y);
  const palette = TAB10_PALETTE;

  // Marker sizes from a numeric `size` column, scaled to a legible range.
  let sizes: number[] | null = null;
  if (sizeCol && isNumericColumn(fixture, sizeCol)) {
    const raw = numCol(rows, sizeCol);
    const finite = raw.filter((n) => Number.isFinite(n));
    const lo = Math.min(...finite);
    const hi = Math.max(...finite);
    const span = hi - lo || 1;
    sizes = raw.map((n) => (Number.isFinite(n) ? 5 + ((n - lo) / span) * 17 : 6));
  }
  const texts = textCol ? col(rows, textCol).map((v) => String(v ?? '')) : null;

  const data: Record<string, unknown>[] = [];
  let gi = 0;
  for (const [key, idx] of groups) {
    const [colorKey, symbolKey] = key === 'all' ? ['', ''] : key.split(' ');
    const colorIdx = colorCats.length ? colorCats.indexOf(colorKey) : gi;
    const traceColor = palette[(colorIdx < 0 ? gi : colorIdx) % palette.length];
    const symbolMark = symbolCats.length ? MARKER_SYMBOLS[Math.max(0, symbolCats.indexOf(symbolKey)) % MARKER_SYMBOLS.length] : undefined;
    const name = grouping ? [colorKey, symbolKey].filter(Boolean).join(' · ') : y || x || '';
    const gx = pick(xs, idx);
    const gy = pick(ys, idx);
    switch (render.visu_type) {
      case 'histogram': {
        const trace: Record<string, unknown> = { type: 'histogram', x: horizontal ? undefined : gx, y: horizontal ? gx : undefined, name, marker: { color: traceColor }, opacity: opacity ?? (grouping ? 0.7 : 1) };
        const nbins = asNum(kw.nbinsx ?? kw.nbins);
        if (nbins) trace[horizontal ? 'nbinsy' : 'nbinsx'] = nbins;
        if (kw.histfunc) trace.histfunc = kw.histfunc;
        data.push(trace);
        break;
      }
      case 'bar':
        data.push({ type: 'bar', x: horizontal ? gy : gx, y: horizontal ? gx : gy, orientation: horizontal ? 'h' : 'v', name, marker: { color: traceColor }, opacity, text: texts ? pick(texts, idx) : undefined });
        break;
      case 'line':
        data.push({ type: 'scatter', mode: 'lines+markers', x: gx, y: gy, name, line: { color: traceColor }, opacity });
        break;
      case 'box':
        data.push({ type: 'box', y: y ? gy : (gx as number[]), x: y && x ? gx : undefined, name, marker: { color: traceColor }, opacity });
        break;
      case 'violin':
        data.push({ type: 'violin', y: y ? gy : (gx as number[]), x: y && x ? gx : undefined, name, line: { color: traceColor }, opacity, box: { visible: false }, points: false });
        break;
      case 'strip':
        // px.strip = a box trace with only its jittered points visible.
        data.push({ type: 'box', y: y ? gy : (gx as number[]), x: y && x ? gx : undefined, name, boxpoints: 'all', jitter: 0.5, pointpos: 0, fillcolor: 'rgba(0,0,0,0)', line: { width: 0 }, marker: { color: traceColor }, opacity });
        break;
      case 'area':
        data.push({ type: 'scatter', mode: 'lines', x: gx, y: gy, name, stackgroup: 'one', line: { color: traceColor }, opacity });
        break;
      case 'ecdf': {
        // Empirical CDF of x: sorted values against their cumulative share.
        const vals = (gx as unknown[]).map(Number).filter((n) => Number.isFinite(n)).sort((a, b) => a - b);
        data.push({ type: 'scatter', mode: 'lines', line: { shape: 'hv', color: traceColor }, x: vals, y: vals.map((_, i) => (i + 1) / vals.length), name, opacity });
        layout.yaxis = { title: { text: 'probability' } };
        break;
      }
      case 'funnel':
        data.push({ type: 'funnel', x: gy, y: gx, name, marker: { color: traceColor }, opacity });
        break;
      case 'density_heatmap':
        data.push({ type: 'histogram2d', x: gx, y: gy, colorscale: 'Blues' });
        layout.showlegend = false;
        break;
      case 'density_contour':
        data.push({ type: 'histogram2dcontour', x: gx, y: gy, colorscale: 'Blues', contours: { coloring: 'lines' }, name });
        break;
      case 'heatmap':
        // density heatmap of x,y — Plotly 2d histogram.
        data.push({ type: 'histogram2d', x: gx, y: gy, colorscale: 'Blues' });
        layout.showlegend = false;
        break;
      case 'scatter':
      default:
        if (color && !colorCat) {
          // continuous color → colorscale
          data.push({
            type: 'scattergl',
            mode: texts ? 'markers+text' : 'markers',
            x: gx,
            y: gy,
            text: texts ? pick(texts, idx) : undefined,
            textposition: 'top center',
            marker: { color: pick(numCol(rows, color), idx), colorscale: 'Viridis', showscale: true, size: sizes ? pick(sizes, idx) : undefined, symbol: symbolMark, opacity },
            name,
          });
          layout.showlegend = grouping;
        } else {
          data.push({
            type: 'scattergl',
            mode: texts ? 'markers+text' : 'markers',
            x: gx,
            y: gy,
            name,
            text: texts ? pick(texts, idx) : undefined,
            textposition: 'top center',
            marker: { color: traceColor, size: sizes ? pick(sizes, idx) : undefined, symbol: symbolMark, opacity },
          });
        }
        break;
    }
    gi++;
  }
  if (grouping && render.visu_type === 'histogram') layout.barmode = 'overlay';
  if (kw.barmode && (render.visu_type === 'bar' || render.visu_type === 'histogram')) layout.barmode = kw.barmode;
  applyReferenceLines(layout, render, rows);

  const ignoredParams = EXPORT_ONLY_KWARGS.filter((k) => kw[k] != null && kw[k] !== '' && kw[k] !== 'false');
  return ignoredParams.length ? { data, layout, ignoredParams: [...ignoredParams] } : { data, layout };
}

// ── simple advanced_viz previews (lifted from react-core renderers) ─────────

export function buildPreview(fixture: ParsedFixture, render: RenderSpec): PreviewResult {
  if (render.component === 'figure') return buildBasicFigure(fixture, render);
  // Everything else has a real depictio renderer that draws it from the shim.
  return { unavailable: true, reason: 'Rendered without Plotly.' };
}
