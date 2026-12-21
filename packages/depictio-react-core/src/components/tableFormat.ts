/**
 * Column formatting of a table tile: in-cell data bars, a colour scale,
 * conditional rules and the pinned summary row.
 *
 * Pure, so the rules are executed by a test rather than re-read in a review.
 * The grid (`TableRenderer`) only turns what these return into AG Grid cell
 * and row styles. Nothing here names a colour: every colour is a Mantine CSS
 * variable, so the table follows the theme, and the bar's own colour is the
 * overridable `--depictio-table-bar` (see `styles/table-design.css`).
 *
 * The server (`depictio/api/v1/services/table_format.py`) and the offline
 * runtime (`depictio-static-core/src/tableFormat.ts`) compute `column_stats`
 * and `summary` the same way; this module only reads them.
 */

export type TableFormatOperator = '>' | '<' | '>=' | '<=' | '==' | '!=' | 'between';
export type TableSummaryFunction = 'sum' | 'mean' | 'min' | 'max' | 'count';
export type TableScale = 'sequential' | 'diverging';
/** How a column's cells are drawn; mirrors `TableCellDisplay` in lite.py. */
export type TableCellDisplay =
  | 'bar'
  | 'gradient_bar'
  | 'diverging_bar'
  | 'scale'
  | 'pills'
  | 'sparkline';
export type TableRuleIcon = 'up' | 'down' | 'flag';

export interface ColumnFormatSpec {
  bar?: boolean;
  scale?: TableScale | null;
  /** Richer cell display; wins over `bar` for the bar part of a cell. */
  display?: TableCellDisplay | null;
  /** A histogram (numeric) / top values (category) in the column header. */
  histogram?: boolean;
  /** A Mantine palette name; the bar's, the scale's and the pills' base colour. */
  palette?: string | null;
  /** Fixed [min, max] the bar/scale is drawn against instead of the data's range. */
  domain?: [number, number] | null;
  /** Where a diverging bar is centred (default 0 when the range spans it). */
  midpoint?: number | null;
}

export interface FormatRuleSpec {
  column: string;
  operator: TableFormatOperator;
  value: number | string | [number, number];
  color: string;
  target?: 'cell' | 'row';
  /** A small icon drawn in the cell a rule matches. */
  icon?: TableRuleIcon | null;
}

/** What the server (or the offline runtime) answers per column of
 *  `columns_format`: a range for bars/scales, `hist` for a numeric header
 *  histogram, `top`/`other`/`total` for a category one. */
export interface ColumnStat {
  min?: number | null;
  max?: number | null;
  hist?: number[];
  top?: Array<[string, number]>;
  other?: number;
  total?: number;
}

/** Mantine palette names a rule may use; mirrors `TABLE_FORMAT_COLORS` in
 *  `depictio/models/components/lite.py`. */
export const TABLE_FORMAT_COLORS = [
  'gray',
  'red',
  'pink',
  'grape',
  'violet',
  'indigo',
  'blue',
  'cyan',
  'teal',
  'green',
  'lime',
  'yellow',
  'orange',
] as const;

export const TABLE_FORMAT_OPERATORS: readonly TableFormatOperator[] = [
  '>',
  '<',
  '>=',
  '<=',
  '==',
  '!=',
  'between',
];

export const TABLE_SUMMARY_FUNCTIONS: readonly TableSummaryFunction[] = [
  'sum',
  'mean',
  'min',
  'max',
  'count',
];

function toNumber(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value === 'bigint') return Number(value);
  if (typeof value === 'string' && value.trim() !== '') {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

/**
 * Whether `rule` holds for a cell value. A null / missing value never
 * matches, whatever the operator (`!=` included): "no value" is not "a
 * different value". Numeric operators read the cell as a number; `==` / `!=`
 * compare numbers when both sides are numbers and text otherwise.
 */
export function ruleMatches(rule: FormatRuleSpec, cell: unknown): boolean {
  if (cell === null || cell === undefined || cell === '') return false;
  const { operator, value } = rule;
  if (operator === 'between') {
    if (!Array.isArray(value) || value.length !== 2) return false;
    const n = toNumber(cell);
    return n !== null && n >= value[0] && n <= value[1];
  }
  if (Array.isArray(value)) return false;
  if (operator === '==' || operator === '!=') {
    const a = toNumber(cell);
    const b = typeof value === 'number' ? value : toNumber(value);
    const equal = a !== null && b !== null ? a === b : String(cell) === String(value);
    return operator === '==' ? equal : !equal;
  }
  const n = toNumber(cell);
  const limit = typeof value === 'number' ? value : toNumber(value);
  if (n === null || limit === null) return false;
  switch (operator) {
    case '>':
      return n > limit;
    case '<':
      return n < limit;
    case '>=':
      return n >= limit;
    case '<=':
      return n <= limit;
    default:
      return false;
  }
}

/** Colour of the last rule of `target` that matches `row`, or null. A later
 *  rule wins, so an author orders them from general to specific. */
export function matchingRuleColor(
  rules: readonly FormatRuleSpec[] | undefined,
  target: 'cell' | 'row',
  row: Record<string, unknown> | undefined,
  column?: string,
): string | null {
  if (!rules || !row) return null;
  let color: string | null = null;
  for (const rule of rules) {
    if ((rule.target ?? 'cell') !== target) continue;
    if (target === 'cell' && rule.column !== column) continue;
    if (ruleMatches(rule, row[rule.column])) color = rule.color;
  }
  return color;
}

/**
 * Where `value` sits between the column's min and max, 0..1; null when it
 * has no place (no value, no range, or a value that is not a number). A
 * range of one value (`min === max`) is a full bar: there is nothing for it
 * to be smaller than.
 */
export function fraction(value: unknown, stat: ColumnStat | undefined): number | null {
  const n = toNumber(value);
  if (n === null || !stat || stat.min == null || stat.max == null) return null;
  if (stat.max === stat.min) return 1;
  return Math.min(1, Math.max(0, (n - stat.min) / (stat.max - stat.min)));
}

/** The range a bar or scale is drawn against: the column's `domain` when the
 *  author fixed one, else the data's own range. */
export function effectiveStat(
  stat: ColumnStat | undefined,
  format: ColumnFormatSpec | undefined,
): ColumnStat | undefined {
  const d = format?.domain;
  if (Array.isArray(d) && d.length === 2 && Number.isFinite(d[0]) && Number.isFinite(d[1])) {
    return { min: d[0], max: d[1] };
  }
  return stat;
}

/** Width of a data bar in percent (0..100), or null. */
export function barWidthPercent(value: unknown, stat: ColumnStat | undefined): number | null {
  const f = fraction(value, stat);
  return f === null ? null : Math.round(f * 1000) / 10;
}

/** The bar's colour: its own hook, else the table's accent (which follows the
 *  theme's primary colour). Set `--depictio-table-bar` on a parent to override. */
const BAR_COLOR =
  'var(--depictio-table-bar, var(--depictio-table-accent-resolved, var(--mantine-primary-color-filled)))';

/** Lightest and strongest tint of the colour scale, in percent of the colour. */
const SCALE_MIN_PERCENT = 6;
const SCALE_MAX_PERCENT = 62;

function isPalette(name: string | null | undefined): name is string {
  return !!name && (TABLE_FORMAT_COLORS as readonly string[]).includes(name);
}

/** The base colour of a column: its Mantine `palette`, else the theme accent. */
export function baseColor(format: ColumnFormatSpec | undefined): string {
  return isPalette(format?.palette) ? `var(--mantine-color-${format!.palette}-6)` : BAR_COLOR;
}

/**
 * Cell tint of the colour scale: a Mantine colour mixed into transparent.
 * `sequential` ramps the column's colour (its palette, else the theme's primary
 * colour) from faint (the minimum) to strong (the maximum); `diverging` goes
 * blue below the range's midpoint and orange above it, strongest at both ends
 * and faint in the middle.
 */
export function scaleBackground(
  value: unknown,
  stat: ColumnStat | undefined,
  scale: TableScale,
  format?: ColumnFormatSpec,
): string | null {
  const f = fraction(value, stat);
  if (f === null) return null;
  const ramp = (t: number) =>
    Math.round(SCALE_MIN_PERCENT + t * (SCALE_MAX_PERCENT - SCALE_MIN_PERCENT));
  if (scale === 'sequential') {
    const base = isPalette(format?.palette)
      ? `var(--mantine-color-${format!.palette}-6)`
      : 'var(--mantine-primary-color-filled)';
    return `color-mix(in srgb, ${base} ${ramp(f)}%, transparent)`;
  }
  const side = f < 0.5 ? 'blue' : 'orange';
  const strength = Math.abs(f - 0.5) * 2;
  return `color-mix(in srgb, var(--mantine-color-${side}-6) ${ramp(strength)}%, transparent)`;
}

/** CSS variables of a Mantine palette name; an unknown name falls back to gray. */
export function ruleColors(color: string): { background: string; text: string } {
  const name = (TABLE_FORMAT_COLORS as readonly string[]).includes(color) ? color : 'gray';
  return {
    background: `var(--mantine-color-${name}-light)`,
    text: `var(--mantine-color-${name}-light-color)`,
  };
}

/** The bar kind and colour scale a column asks for, once `bar: true` and
 *  `display` are read together (`display` wins for the bar). */
export function cellKinds(format: ColumnFormatSpec | undefined): {
  bar: 'bar' | 'gradient_bar' | 'diverging_bar' | null;
  scale: TableScale | null;
  pills: boolean;
  sparkline: boolean;
} {
  const d = format?.display ?? null;
  const bar =
    d === 'bar' || d === 'gradient_bar' || d === 'diverging_bar' ? d : format?.bar ? 'bar' : null;
  const scale = format?.scale ?? (d === 'scale' ? 'sequential' : null);
  return { bar, scale, pills: d === 'pills', sparkline: d === 'sparkline' };
}

/**
 * Where a diverging bar is centred: the author's `midpoint`, else 0 when the
 * range spans it, else the middle of the range.
 */
export function divergingMidpoint(
  stat: ColumnStat | undefined,
  format: ColumnFormatSpec | undefined,
): number | null {
  if (typeof format?.midpoint === 'number' && Number.isFinite(format.midpoint)) {
    return format.midpoint;
  }
  const lo = stat?.min;
  const hi = stat?.max;
  if (lo == null || hi == null) return null;
  return lo < 0 && hi > 0 ? 0 : (lo + hi) / 2;
}

/** Share of the bar's strength at its faint end (gradient bar, scale bins). */
const GRADIENT_FROM_PERCENT = 18;

/** Solid Mantine colour `strength` percent strong, over nothing. */
const mix = (colour: string, strength: number | string) =>
  `color-mix(in srgb, ${colour} ${typeof strength === 'number' ? `${Math.round(strength)}%` : strength}, transparent)`;

/** A bar's strength is the grid's own `--depictio-bar-mix` (a percentage), so a
 *  bar reads as strongly in the dark theme as in the light one. */
const BAR_MIX = 'var(--depictio-bar-mix, 30%)';
const barMix = (colour: string, k: number) => mix(colour, `calc(${BAR_MIX} * ${k})`);

/**
 * Where a data bar sits inside its track and how it is filled, all in percent
 * of the track, for the cell renderer to draw as a rounded, inset bar.
 *   - `bar`: the column's colour, from the left edge to the value.
 *   - `gradient_bar`: the same colour fading in along the column's range, so a
 *     short bar is faint and a long one ends strong (the gradient is stretched
 *     over the whole track and the bar reveals the part up to its value).
 *   - `diverging_bar`: grows from the midpoint to the left (blue) or to the
 *     right (orange), with `axis` marking the midpoint.
 */
export interface BarLayout {
  left: number;
  width: number;
  /** CSS `background` of the bar. */
  fill: string;
  /** Width of the fill's background as a percent of the bar (gradient only). */
  fillSize: number | null;
  /** Position of the midpoint axis, percent of the track (diverging only). */
  axis: number | null;
}

export function barLayout(
  kind: 'bar' | 'gradient_bar' | 'diverging_bar',
  value: unknown,
  stat: ColumnStat | undefined,
  format: ColumnFormatSpec | undefined,
): BarLayout | null {
  const f = fraction(value, stat);
  if (f === null || !stat || stat.min == null || stat.max == null) return null;
  if (kind === 'diverging_bar') {
    const mid = divergingMidpoint(stat, format);
    const n = toNumber(value);
    if (mid === null || n === null) return null;
    const span = stat.max - stat.min;
    const at = (x: number) =>
      span === 0 ? 50 : Math.min(100, Math.max(0, ((x - stat.min!) / span) * 100));
    const m = at(mid);
    const v = at(n);
    const side = v >= m ? 'orange' : 'blue';
    return {
      left: Math.min(m, v),
      width: Math.abs(v - m),
      fill: barMix(`var(--mantine-color-${side}-6)`, 1),
      fillSize: null,
      axis: m,
    };
  }
  const width = Math.round(f * 1000) / 10;
  const base = baseColor(format);
  if (kind === 'gradient_bar') {
    return {
      left: 0,
      width,
      fill: `linear-gradient(to right, ${barMix(base, 0.3)}, ${barMix(base, 1.7)})`,
      fillSize: width > 0 ? 100 / (width / 100) : 100,
      axis: null,
    };
  }
  return { left: 0, width, fill: barMix(base, 1), fillSize: null, axis: null };
}

/**
 * The colour of bin `i` of `n` in a column's header distribution, so the header
 * is drawn in the colours of the column's own cells: the palette (else the
 * theme accent) for plain and gradient bars, blue/orange around the midpoint
 * for the diverging ones, the scale's ramp for a colour scale.
 */
export function binColor(
  i: number,
  n: number,
  stat: ColumnStat | undefined,
  format: ColumnFormatSpec | undefined,
): string {
  const t = n <= 1 ? 1 : (i + 0.5) / n;
  const kinds = cellKinds(format);
  const base = baseColor(format);
  const side = (x: number, divergeAt: number) => (x < divergeAt ? 'blue' : 'orange');
  if (kinds.bar === 'diverging_bar') {
    const mid = divergingMidpoint(stat, format);
    const lo = stat?.min;
    const hi = stat?.max;
    if (mid !== null && lo != null && hi != null) {
      return mix(`var(--mantine-color-${side(lo + t * (hi - lo), mid)}-6)`, 80);
    }
  }
  if (kinds.scale === 'diverging') {
    const strength = Math.abs(t - 0.5) * 2;
    return mix(`var(--mantine-color-${side(t, 0.5)}-6)`, 30 + strength * 55);
  }
  if (kinds.bar === 'gradient_bar' || kinds.scale === 'sequential') {
    return mix(base, GRADIENT_FROM_PERCENT + 10 + t * 70);
  }
  return mix(base, 75);
}

/** The colour a column is known by (CSS `background` of its header accent):
 *  its palette, else the theme accent; blue to orange for a diverging one.
 *  Null for a plain or pill column, whose colours come from the values. */
export function columnAccent(format: ColumnFormatSpec | undefined): string | null {
  const k = cellKinds(format);
  if (k.pills) return null;
  if (k.bar === 'diverging_bar' || k.scale === 'diverging') {
    return 'linear-gradient(to right, var(--mantine-color-blue-6), var(--mantine-color-orange-6))';
  }
  if (!format || (!format.display && !format.bar && !format.scale && !format.histogram)) return null;
  const c = baseColor(format);
  return `linear-gradient(to right, ${c}, ${c})`;
}

/**
 * Inline style of one cell: the tint of a colour scale or matching cell rule
 * (a rule wins over the scale). Data bars are drawn by the cell renderer (see
 * `barLayout`). Undefined when nothing applies, so a plain cell stays plain.
 */
export function cellFormatStyle(args: {
  column: string;
  value: unknown;
  row: Record<string, unknown> | undefined;
  format: ColumnFormatSpec | undefined;
  stat: ColumnStat | undefined;
  rules: readonly FormatRuleSpec[] | undefined;
}): Record<string, string> | undefined {
  const { column, value, row, format, rules } = args;
  const stat = effectiveStat(args.stat, format);
  const style: Record<string, string> = {};
  const kinds = cellKinds(format);

  if (kinds.scale) {
    const tint = scaleBackground(value, stat, kinds.scale, format);
    if (tint) style.backgroundColor = tint;
  }
  const ruleColor = matchingRuleColor(rules, 'cell', row, column);
  if (ruleColor) {
    const { background, text } = ruleColors(ruleColor);
    style.backgroundColor = background;
    style.color = text;
  }
  return Object.keys(style).length ? style : undefined;
}

/** Stable palette names pills draw from (gray is the neutral and left out). */
export const PILL_PALETTE = TABLE_FORMAT_COLORS.filter((c) => c !== 'gray');

/** The Mantine colour of a category: a hash of its text, so a value keeps its
 *  colour across renders, filters and tiles. */
export function pillColor(value: unknown): string {
  const text = String(value);
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return PILL_PALETTE[(h >>> 0) % PILL_PALETTE.length];
}

/** The numbers of a list-valued cell: an array, or a JSON / comma-separated
 *  text of one. Non-numeric entries are dropped. */
export function numberList(value: unknown): number[] {
  let items: unknown[] = [];
  if (Array.isArray(value)) items = value;
  else if (typeof value === 'string' && value.trim() !== '') {
    const text = value.trim().replace(/^\[|\]$/g, '');
    items = text.split(',');
  }
  const out: number[] = [];
  for (const it of items) {
    const n = toNumber(it);
    if (n !== null) out.push(n);
  }
  return out;
}

/** SVG polyline points of a sparkline in a `w` x `h` box (1px padding); '' under 2 values. */
export function sparklinePoints(values: readonly number[], w: number, h: number): string {
  if (values.length < 2) return '';
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const span = hi - lo;
  const pad = 1.5;
  return values
    .map((v, i) => {
      const x = pad + (i / (values.length - 1)) * (w - 2 * pad);
      const y = span === 0 ? h / 2 : h - pad - ((v - lo) / span) * (h - 2 * pad);
      return `${Math.round(x * 10) / 10},${Math.round(y * 10) / 10}`;
    })
    .join(' ');
}

/** The icon of the last matching cell rule that has one, or null. */
export function matchingRuleIcon(
  rules: readonly FormatRuleSpec[] | undefined,
  row: Record<string, unknown> | undefined,
  column: string,
): TableRuleIcon | null {
  if (!rules || !row) return null;
  let icon: TableRuleIcon | null = null;
  for (const rule of rules) {
    if ((rule.target ?? 'cell') !== 'cell' || rule.column !== column) continue;
    if (rule.icon && ruleMatches(rule, row[rule.column])) icon = rule.icon;
  }
  return icon;
}

/** Whether a column's cells need a renderer (a bar, pills, sparkline, a rule icon)
 *  beyond the style a cell gets from `cellFormatStyle`. */
export function needsCellRenderer(
  format: ColumnFormatSpec | undefined,
  rules: readonly FormatRuleSpec[] | undefined,
  column: string,
): boolean {
  const kinds = cellKinds(format);
  if (kinds.pills || kinds.sparkline || kinds.bar) return true;
  return (rules ?? []).some((r) => r.column === column && !!r.icon && (r.target ?? 'cell') === 'cell');
}

/** Which of the `bins` equal bins a value falls in (the last holds the maximum), or null. */
export function histogramBin(value: unknown, stat: ColumnStat | undefined): number | null {
  const n = toNumber(value);
  const bins = stat?.hist?.length ?? 0;
  if (n === null || bins === 0 || stat?.min == null || stat?.max == null) return null;
  if (stat.max === stat.min) return 0;
  const b = Math.floor(((n - stat.min) / (stat.max - stat.min)) * bins);
  return Math.min(bins - 1, Math.max(0, b));
}

/** Whether a column header can draw a mini distribution from these numbers. */
export function hasHistogram(stat: ColumnStat | undefined): boolean {
  return !!stat && ((stat.hist?.length ?? 0) > 0 || (stat.top?.length ?? 0) > 0);
}

/** The columns whose type decides how they may be shown: the one-click defaults. */
export function suggestFormat(
  columns: ReadonlyArray<{ field: string; numeric: boolean; categorical?: boolean }>,
): Record<string, ColumnFormatSpec> {
  const out: Record<string, ColumnFormatSpec> = {};
  for (const c of columns) {
    if (c.numeric) out[c.field] = { display: 'bar', histogram: true };
    else if (c.categorical) out[c.field] = { display: 'pills', histogram: true };
  }
  return out;
}

/**
 * The stats of a column worked out in the browser from a sample of rows: the
 * builder's live preview uses it (the server answers for the real table, over
 * the filtered rows). Same shape and bins as the server's: 20 equal bins over
 * [min, max], the 8 most frequent values with an "other" remainder.
 */
export function columnStatsFromRows(
  rows: ReadonlyArray<Record<string, unknown>>,
  column: string,
  numeric: boolean,
): ColumnStat {
  if (numeric) {
    const values = rows
      .map((r) => toNumber(r[column]))
      .filter((v): v is number => v !== null);
    if (values.length === 0) return { min: null, max: null, hist: Array(20).fill(0) };
    const min = Math.min(...values);
    const max = Math.max(...values);
    const hist: number[] = Array(20).fill(0);
    for (const v of values) {
      const b = max === min ? 0 : Math.min(19, Math.floor(((v - min) / (max - min)) * 20));
      hist[b] += 1;
    }
    return { min, max, hist };
  }
  const counts = new Map<string, number>();
  let total = 0;
  for (const r of rows) {
    const v = r[column];
    if (v === null || v === undefined || v === '') continue;
    const k = String(v);
    counts.set(k, (counts.get(k) ?? 0) + 1);
    total += 1;
  }
  const sorted = [...counts.entries()].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
  const top = sorted.slice(0, 8);
  const shown = top.reduce((n, [, c]) => n + c, 0);
  return { top, other: total - shown, total };
}

/** One column's spec as stored: only the options that are set and complete. */
export function normalizeColumn(spec: ColumnFormatSpec | undefined): ColumnFormatSpec | null {
  if (!spec) return null;
  const out: ColumnFormatSpec = {};
  if (spec.bar) out.bar = true;
  if (spec.scale) out.scale = spec.scale;
  if (spec.display) out.display = spec.display;
  if (spec.histogram) out.histogram = true;
  if (spec.palette && (TABLE_FORMAT_COLORS as readonly string[]).includes(spec.palette)) {
    out.palette = spec.palette;
  }
  const d = spec.domain;
  if (d && Number.isFinite(d[0]) && Number.isFinite(d[1]) && d[0] <= d[1]) out.domain = [d[0], d[1]];
  if (typeof spec.midpoint === 'number' && Number.isFinite(spec.midpoint)) out.midpoint = spec.midpoint;
  return Object.keys(out).length ? out : null;
}

/** Inline style of a whole row from the last matching `row` rule, or undefined. */
export function rowFormatStyle(
  rules: readonly FormatRuleSpec[] | undefined,
  row: Record<string, unknown> | undefined,
): Record<string, string> | undefined {
  const color = matchingRuleColor(rules, 'row', row);
  if (!color) return undefined;
  const { background, text } = ruleColors(color);
  return { backgroundColor: background, color: text };
}

/** Whether the tile asks for any formatting at all. */
export function hasTableFormat(meta: {
  columns_format?: Record<string, ColumnFormatSpec> | null;
  format_rules?: readonly FormatRuleSpec[] | null;
  summary_row?: Record<string, TableSummaryFunction> | null;
}): boolean {
  return (
    Object.keys(meta.columns_format ?? {}).length > 0 ||
    (meta.format_rules?.length ?? 0) > 0 ||
    Object.keys(meta.summary_row ?? {}).length > 0
  );
}

/**
 * The pinned bottom row: the summary values, plus a label in the first
 * column ("Total" when every function is a sum, the function's name when
 * there is one, "Summary" otherwise) unless that column carries a value of its
 * own. Null when there is nothing to show.
 */
export function summaryRowData(
  summary: Record<string, number | null> | undefined,
  spec: Record<string, TableSummaryFunction> | undefined,
  columnOrder: readonly string[],
): Record<string, unknown> | null {
  if (!summary || !spec) return null;
  const shown = columnOrder.filter((c) => c in spec && c in summary);
  if (shown.length === 0) return null;
  const row: Record<string, unknown> = {};
  for (const col of shown) row[col] = summary[col];
  const first = columnOrder[0];
  if (first !== undefined && !(first in row)) {
    const fns = new Set(shown.map((c) => spec[c]));
    const only = fns.size === 1 ? [...fns][0] : null;
    row[first] = only === null ? 'Summary' : only === 'sum' ? 'Total' : only;
  }
  return row;
}

/** The three keys that make up a table tile's formatting, as stored and as a render echoes them. */
export interface TableFormatSpec {
  columns_format?: Record<string, ColumnFormatSpec>;
  format_rules?: FormatRuleSpec[];
  summary_row?: Record<string, TableSummaryFunction>;
}

/**
 * The spec the grid draws from: a response's `format` when it carries one,
 * however empty (a stored version without formatting clears the live
 * dashboard's), else the tile's own metadata (a host that does not send it).
 */
export function effectiveFormat(
  response: { format?: TableFormatSpec } | undefined,
  metadata: TableFormatSpec,
): TableFormatSpec {
  return response?.format ?? metadata;
}

/** Display text of a summary value: grouped integers, up to 3 decimals. */
export function formatSummaryValue(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value !== 'number') return String(value);
  return Number.isInteger(value)
    ? value.toLocaleString('en-US')
    : value.toLocaleString('en-US', { maximumFractionDigits: 3 });
}
