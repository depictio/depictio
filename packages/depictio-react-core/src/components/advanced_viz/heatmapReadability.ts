/**
 * What a clustered heatmap needs to be read at normal zoom: labels that are big
 * enough, axes that say what they are, values in the cells when the grid is
 * small enough to hold them, a colour bar that names its value, and a hover that
 * reads like a sentence.
 *
 * plotly-complexheatmap sizes its text for a figure of its own (9-10 px ticks, an
 * untitled colour bar, `value: 0.134` on hover). This pass runs on the figure the
 * server built and changes only text, titles, the colour bar and one overlay
 * trace; it never moves a cell, so the ordering the worker chose stays exactly
 * as drawn. Every colour comes from the caller (the plot chrome tokens, the
 * colour scale on the trace): nothing here is a literal colour.
 */
import { decodeBdata, isPlotlyTypedArray } from '../../plotlyData';
import { isMissingCellsTrace } from './heatmapInk';

type Trace = Record<string, any>;
type Layout = Record<string, any>;

export type ValueFormat = 'percent' | 'number';

const RATE_NAME = /(rate|ratio|fraction|proportion|share|pct|percent)/i;

/** "success_rate" → "Success rate". Left alone when it already has capitals. */
export function prettifyName(name: string | null | undefined): string {
  const text = String(name ?? '')
    .replace(/[_]+/g, ' ')
    .trim();
  if (!text) return '';
  return text === text.toLowerCase() ? text.charAt(0).toUpperCase() + text.slice(1) : text;
}

/**
 * Percent for a rate (a value column named like one, every cell within 0..1),
 * otherwise a plain number. Nothing is guessed from the range alone: a p-value
 * or a correlation sits in 0..1 too, and "5%" would be a lie for them.
 */
export function inferValueFormat(
  valueName: string | null | undefined,
  zmin: number,
  zmax: number,
  normalize: string | null | undefined,
): ValueFormat {
  if (normalize && normalize !== 'none') return 'number';
  if (!valueName || !RATE_NAME.test(valueName)) return 'number';
  return zmin >= 0 && zmax <= 1 ? 'percent' : 'number';
}

/** A number as short as it can be and still be told apart: 1.2k, 340, 12.5, 0.07. */
export function formatCompact(v: number): string {
  if (!Number.isFinite(v)) return '';
  const a = Math.abs(v);
  if (a >= 1e9) return `${trim(v / 1e9, 1)}G`;
  if (a >= 1e6) return `${trim(v / 1e6, 1)}M`;
  if (a >= 1e4) return `${trim(v / 1e3, 0)}k`;
  if (a >= 1e3) return `${trim(v / 1e3, 1)}k`;
  if (a >= 100) return String(Math.round(v));
  if (a >= 10) return trim(v, 1);
  if (a >= 1) return trim(v, 2);
  if (a === 0) return '0';
  return trim(v, 2);
}

function trim(v: number, digits: number): string {
  return String(Number(v.toFixed(digits)));
}

/** A cell value in its format; `digits` is the decimals of a percentage. */
export function formatCellValue(v: number, format: ValueFormat, digits = 0): string {
  if (!Number.isFinite(v)) return '';
  if (format === 'percent') return `${(v * 100).toFixed(digits)}%`;
  return formatCompact(v);
}

/** A label cut to `max` characters with an ellipsis; the full text is the hover's. */
export function truncateLabel(label: string, max: number): string {
  const text = String(label);
  if (max < 2 || text.length <= max) return text;
  return `${text.slice(0, max - 1).trimEnd()}…`;
}

// --- contrast ---------------------------------------------------------------

type Rgb = [number, number, number];

/** `#rgb`, `#rrggbb`, `rgb(...)` and `rgba(...)`; null for anything else. */
export function parseColour(colour: unknown): Rgb | null {
  if (typeof colour !== 'string') return null;
  const c = colour.trim().toLowerCase();
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/.exec(c);
  if (hex) {
    const h = hex[1].length === 3 ? hex[1].replace(/./g, (d) => d + d) : hex[1];
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
  }
  const rgb = /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/.exec(c);
  if (rgb) return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])];
  return null;
}

/** WCAG relative luminance. */
export function luminance([r, g, b]: Rgb): number {
  const lin = (v: number) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

export function contrastRatio(a: Rgb, b: Rgb): number {
  const la = luminance(a);
  const lb = luminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

/** The colour of a scale at `t` in 0..1, interpolated between its stops. */
export function sampleColourscale(scale: unknown, t: number): Rgb | null {
  if (!Array.isArray(scale) || scale.length === 0) return null;
  const stops: Array<[number, Rgb]> = [];
  for (const entry of scale) {
    if (!Array.isArray(entry) || entry.length < 2) return null;
    const rgb = parseColour(entry[1]);
    if (!rgb) return null;
    stops.push([Number(entry[0]), rgb]);
  }
  const x = Math.min(1, Math.max(0, t));
  if (x <= stops[0][0]) return stops[0][1];
  for (let i = 1; i < stops.length; i++) {
    const [p1, c1] = stops[i];
    if (x <= p1) {
      const [p0, c0] = stops[i - 1];
      const f = p1 === p0 ? 0 : (x - p0) / (p1 - p0);
      return [0, 1, 2].map((k) => c0[k] + (c1[k] - c0[k]) * f) as Rgb;
    }
  }
  return stops[stops.length - 1][1];
}

/** Whichever of the two inks reads better on `background`. */
export function readableInk(background: Rgb | null, onLight: string, onDark: string): string {
  const a = parseColour(onLight);
  const b = parseColour(onDark);
  if (!background || !a || !b) return onLight;
  return contrastRatio(background, a) >= contrastRatio(background, b) ? onLight : onDark;
}

// --- the figure -------------------------------------------------------------

/** The most cells that still get their value written in them. */
export const MAX_ANNOTATED_CELLS = 400;

export interface CellRoom {
  /** Pixels one cell is wide / tall, null while the tile has not been measured. */
  pitchX: number | null;
  pitchY: number | null;
}

/** Font size of a cell value, or null when the cell cannot hold one. */
export function cellValueFontSize(
  nCells: number,
  room: CellRoom,
  sampleChars: number,
): number | null {
  if (nCells === 0 || nCells > MAX_ANNOTATED_CELLS) return null;
  const { pitchX, pitchY } = room;
  if (pitchX == null || pitchY == null) return null;
  if (pitchY < 13) return null;
  const size = Math.min(12, Math.max(9, Math.floor(pitchY * 0.62)));
  if (sampleChars * size * 0.6 + 6 > pitchX) return null;
  return size;
}

/** Tick-label size for the room a row or column has. */
export function tickFontSize(pitch: number | null, base = 12): number {
  if (pitch == null) return base;
  if (pitch >= 17) return base;
  if (pitch >= 14) return base - 1;
  return base - 2;
}

function axisKey(ref: unknown, kind: 'xaxis' | 'yaxis'): string {
  const m = /^[xy](\d*)$/.exec(String(ref ?? ''));
  return m && m[1] && m[1] !== '1' ? `${kind}${m[1]}` : kind;
}

function numbers(field: unknown): number[] {
  if (isPlotlyTypedArray(field)) return decodeBdata(field);
  if (Array.isArray(field)) return (field as unknown[]).map(Number);
  return [];
}

/** The z matrix of a heatmap trace as rows, whatever transport it arrived in. */
export function zRows(trace: Trace, nx: number, ny: number): number[][] | null {
  const z = trace.z;
  if (isPlotlyTypedArray(z)) {
    const flat = decodeBdata(z);
    if (flat.length !== nx * ny) return null;
    return Array.from({ length: ny }, (_, r) => flat.slice(r * nx, (r + 1) * nx));
  }
  if (Array.isArray(z) && z.every((row) => Array.isArray(row))) {
    // A cell with no value arrives as null, which Number() would read as 0 and
    // write a "0" in: it stays NaN, so it gets no text.
    return (z as unknown[][]).map((row) =>
      row.map((v) => (v === null || v === undefined || v === '' ? NaN : Number(v))),
    );
  }
  return null;
}

export interface RefineOptions {
  /** Longest a tick label is drawn before the ellipsis; the hover keeps the rest. */
  maxLabelChars?: number;
  rowTitle?: string | null;
  colTitle?: string | null;
  /** What the cells are, as the colour bar and the hover name it. */
  valueLabel: string;
  valueName?: string | null;
  normalize?: string | null;
  /** Pixel size of the plot area's container; null until measured. */
  size: { width: number; height: number } | null;
  /** Plot-chrome ink for a cell value on a light and on a dark cell. */
  inkOnLightCell: string;
  inkOnDarkCell: string;
}

/** Plotly's distance from the axis line to its tick labels (tick + pad), px. */
const TICK_LABEL_OFFSET_PX = 4;
/** Room an axis title of `font.size` 12 takes under the labels: Plotly's ~3px
 *  offset plus a line of text. */
const AXIS_TITLE_BAND_PX = 3 + Math.ceil(12 * 1.2);
/** Air under the last line of the band. */
const BOTTOM_GAP_PX = 4;

/**
 * The bottom margin a heatmap's column labels need, plus their title when
 * there is one: a label of `chars` characters at `fontPx` is a box
 * `chars * 0.6em` long and one line tall; turned by `tickangle` it reaches
 * `|sin| * length + |cos| * fontPx` below the axis.
 */
export function bottomMarginPx(
  chars: number,
  fontPx: number,
  tickangle: unknown,
  titled: boolean,
): number {
  const angle = (Math.abs(Number(tickangle) || 0) * Math.PI) / 180;
  const labels =
    chars > 0
      ? TICK_LABEL_OFFSET_PX +
        Math.abs(Math.sin(angle)) * chars * fontPx * 0.6 +
        Math.abs(Math.cos(angle)) * fontPx
      : 0;
  return Math.ceil(labels + (titled ? AXIS_TITLE_BAND_PX : 0) + BOTTOM_GAP_PX);
}

/**
 * The figure with readable labels, titles, colour bar, hover and cell values.
 * Returns the inputs untouched when the figure is not one plain heatmap (a
 * split draws several; their panels keep the library's compact text).
 */
export function refineHeatmap(
  data: Trace[],
  layout: Layout,
  opts: RefineOptions,
): { data: Trace[]; layout: Layout; axes?: { x: string; y: string } } {
  // The "no data" overlay paints the value heatmap's holes; it is not a second
  // value heatmap.
  const heatmaps = data.filter(
    (t) => t && (t.type === 'heatmap' || t.type === 'heatmapgl') && !isMissingCellsTrace(t),
  );
  if (heatmaps.length !== 1) return { data, layout };
  const hm = heatmaps[0];
  const xs = numbers(hm.x);
  const ys = numbers(hm.y);
  const nx = xs.length;
  const ny = ys.length;
  if (!nx || !ny) return { data, layout };

  const xKey = axisKey(hm.xaxis, 'xaxis');
  const yKey = axisKey(hm.yaxis, 'yaxis');
  const xAxis = { ...(layout[xKey] || {}) } as Layout;
  const yAxis = { ...(layout[yKey] || {}) } as Layout;
  const margin = { ...(layout.margin || {}) } as Record<string, number>;

  const rows = zRows(hm, nx, ny);
  const finite = rows ? rows.flat().filter(Number.isFinite) : [];
  const zmin = Number.isFinite(hm.zmin) ? Number(hm.zmin) : finite.length ? Math.min(...finite) : 0;
  const zmax = Number.isFinite(hm.zmax) ? Number(hm.zmax) : finite.length ? Math.max(...finite) : 1;
  const format = inferValueFormat(opts.valueName, zmin, zmax, opts.normalize);

  // Room per cell, from the measured container and the axes' share of it.
  const span = (axis: Layout): number => {
    const d = axis.domain as number[] | undefined;
    return Array.isArray(d) && d.length === 2 ? d[1] - d[0] : 1;
  };
  const room: CellRoom = opts.size
    ? {
        pitchX:
          (Math.max(0, opts.size.width - (margin.l ?? 0) - (margin.r ?? 0)) * span(xAxis)) / nx,
        pitchY:
          (Math.max(0, opts.size.height - (margin.t ?? 0) - (margin.b ?? 0)) * span(yAxis)) / ny,
      }
    : { pitchX: null, pitchY: null };

  // Tick labels: larger, cut to a length, the full text left to the hover.
  const maxChars = opts.maxLabelChars ?? 22;
  const rowSize = tickFontSize(room.pitchY);
  const colSize = 12;
  const cut = (axis: Layout, size: number, limit: number): number => {
    const texts = Array.isArray(axis.ticktext) ? (axis.ticktext as unknown[]).map(String) : null;
    if (texts) axis.ticktext = texts.map((t) => truncateLabel(t, limit));
    axis.tickfont = { ...(axis.tickfont || {}), size };
    return Math.max(0, ...(texts ?? []).map((t) => Math.min(t.length, limit)));
  };
  const longestRow = cut(yAxis, rowSize, maxChars);
  const longestCol = cut(xAxis, colSize, maxChars);
  // Upright column labels when each fits its own column; the library tilts them.
  if (room.pitchX != null && longestCol * colSize * 0.6 + 6 <= room.pitchX) xAxis.tickangle = 0;

  const label = (text: string | null | undefined, standoff: number) =>
    text ? { text, font: { size: 12 }, standoff } : undefined;
  const rowTitle = label(opts.rowTitle, 8);
  const colTitle = label(opts.colTitle, 6);
  if (rowTitle) yAxis.title = rowTitle;
  if (colTitle) xAxis.title = colTitle;

  // The right band holds the row labels, their title and the colour bar.
  const labelPx = Math.ceil(longestRow * rowSize * 0.6);
  margin.r = Math.max(margin.r ?? 0, labelPx + (rowTitle ? 28 : 0) + 84);
  // The bottom band holds the column labels at the size and angle just set,
  // and their title under them. A flat 96px left ~50-80px of blank figure
  // under a row of four-digit years.
  const bottomPx = bottomMarginPx(
    xAxis.showticklabels === false ? 0 : longestCol,
    colSize,
    xAxis.tickangle,
    Boolean(colTitle),
  );
  margin.b = colTitle ? bottomPx : Math.max(margin.b ?? 0, bottomPx);

  // Colour bar: named, formatted ticks, slim.
  const valueTitle =
    opts.valueLabel.length > 14 ? opts.valueLabel.replace(/ \(/, '<br>(') : opts.valueLabel;
  const colorbar = {
    ...(hm.colorbar || {}),
    title: { text: valueTitle, side: 'top', font: { size: 11 } },
    tickfont: { ...(hm.colorbar?.tickfont || {}), size: 11 },
    tickformat: format === 'percent' ? '.0%' : '.3~g',
    nticks: 5,
    thickness: 14,
    len: 0.4,
    xpad: 10,
    ypad: 10,
  };

  const hovertemplate =
    '%{customdata[0]} · %{customdata[1]}: <b>%{z:' +
    (format === 'percent' ? '.1%' : '.3~g') +
    '}</b><extra></extra>';

  const out: Trace[] = data.map((t) => {
    if (t === hm) return { ...hm, colorbar, hovertemplate };
    if (isMissingCellsTrace(t)) {
      return { ...t, hovertemplate: '%{customdata[0]} · %{customdata[1]}: <i>no data</i><extra></extra>' };
    }
    return t;
  });

  // Values in the cells, in whichever ink reads on the cell they sit on.
  const digits = format === 'percent' && (room.pitchX ?? 0) >= 52 ? 1 : 0;
  const sample = rows ? formatCellValue(zmax, format, digits) : '';
  const size = rows ? cellValueFontSize(nx * ny, room, Math.max(sample.length, 3)) : null;
  if (rows && size) {
    const span01 = zmax - zmin || 1;
    const px: number[] = [];
    const py: number[] = [];
    const text: string[] = [];
    const colour: string[] = [];
    rows.forEach((row, r) =>
      row.forEach((v, c) => {
        if (!Number.isFinite(v)) return;
        px.push(xs[c]);
        py.push(ys[r]);
        text.push(formatCellValue(v, format, digits));
        colour.push(
          readableInk(
            sampleColourscale(hm.colorscale, (v - zmin) / span01),
            opts.inkOnLightCell,
            opts.inkOnDarkCell,
          ),
        );
      }),
    );
    out.push({
      type: 'scatter',
      mode: 'text',
      x: px,
      y: py,
      text,
      textfont: { size, color: colour },
      xaxis: hm.xaxis,
      yaxis: hm.yaxis,
      hoverinfo: 'skip',
      showlegend: false,
      cliponaxis: false,
    });
  }

  return {
    data: out,
    layout: { ...layout, [xKey]: xAxis, [yKey]: yAxis, margin },
    axes: { x: xKey, y: yKey },
  };
}

/** The colour-bar and hover name of what a heatmap's cells hold. */
export function heatmapValueLabel(
  valueColumn: string | null | undefined,
  aggregation: string | null | undefined,
  normalize: string | null | undefined,
): string {
  if (normalize === 'row_z') return 'Row z-score';
  if (normalize === 'col_z') return 'Column z-score';
  const base =
    aggregation === 'count' || !valueColumn ? 'Count' : prettifyName(valueColumn) || 'Value';
  const agg =
    aggregation && aggregation !== 'mean' && aggregation !== 'count' ? ` (${aggregation})` : '';
  const log = normalize === 'log1p' ? ' (log1p)' : '';
  return `${base}${agg}${log}`;
}

/**
 * The heatmap's tick labels and axis titles in `ink`. The shared chrome draws tick text in the
 * muted grey, which is right beside a plot's decoration and too faint for the
 * labels a reader has to read to know what a row is; applied after the theme.
 */
export function withTickInk(
  layout: Layout,
  axes: { x: string; y: string } | undefined,
  ink: string,
): Layout {
  if (!axes) return layout;
  const out: Layout = { ...layout };
  for (const key of [axes.x, axes.y]) {
    const axis = (out[key] || {}) as Layout;
    const title = axis.title as Layout | undefined;
    out[key] = {
      ...axis,
      tickfont: { ...(axis.tickfont || {}), color: ink },
      ...(title && typeof title === 'object'
        ? { title: { ...title, font: { ...(title.font || {}), color: ink } } }
        : {}),
    };
  }
  return out;
}
