/**
 * tableFormat — the numbers behind a table tile's column formatting (data
 * bars, colour scale, pinned summary row) over decoded columns, offline.
 *
 * Mirrors ``depictio/api/v1/services/table_format.py`` (what the server's
 * `render_table_endpoint` answers as `column_stats` / `summary`), checked by
 * ``fixtures/table-format-expected.json`` (written by
 * ``scripts/generate_table_format_fixture.py``):
 *
 * - the figures are taken over the **filtered rows** (the `mask`), not the
 *   page the grid holds;
 * - nulls and non-finite floats (NaN, +-inf) are not values: they take no part
 *   in a range or an aggregate, and `count` leaves them out;
 * - `sum` of nothing is 0; `mean` / `min` / `max` of nothing is null;
 * - `count` works on any column; the other functions and `columns_format`
 *   need a numeric column (same dtype test as the server); a column that is
 *   not numeric, or absent, is skipped silently;
 * - a result that is not finite is null;
 * - a header histogram (`histogram: true`) has `HIST_BINS` equal bins between
 *   the column's minimum and maximum (the last one holds the maximum, a
 *   constant column falls in bin 0); a category column gets its
 *   `TOP_CATEGORIES` most frequent values (ties by value, ascending) and the
 *   count of the rest;
 * - a distribution sample keeps every `ceil(total / cap)`-th filtered row in
 *   table order.
 *
 * `column_stats` is returned only when the tile has a `columns_format`, and
 * `summary` only when it has a `summary_row`, like the server.
 */

export type SummaryFunction = 'sum' | 'mean' | 'min' | 'max' | 'count';

export const HIST_BINS = 20;
export const TOP_CATEGORIES = 8;
export const DISTRIBUTION_CAP = 2000;

/** Cell displays that need the column's range. */
const RANGED_DISPLAYS: readonly string[] = ['bar', 'gradient_bar', 'diverging_bar', 'scale'];

export interface ColumnFormatSpec {
  bar?: boolean;
  scale?: string | null;
  display?: string | null;
  histogram?: boolean;
}

export interface TableFormatSpec {
  columns_format?: Record<string, ColumnFormatSpec | null> | null;
  summary_row?: Record<string, string> | null;
}

export interface ColumnStat {
  min?: number | null;
  max?: number | null;
  /** HIST_BINS counts, numeric columns with `histogram`. */
  hist?: number[];
  /** Most frequent values of a category column with `histogram`. */
  top?: Array<[string, number]>;
  other?: number;
  total?: number;
}

export interface TableFormatNumbers {
  column_stats?: Record<string, ColumnStat>;
  summary?: Record<string, number | null>;
}

export interface DistributionSample {
  rows: Record<string, unknown>[];
  total: number;
  sampled: number;
}

const SUMMARY_FUNCTIONS: readonly string[] = ['sum', 'mean', 'min', 'max', 'count'];

/** Same test as the server's `is_numeric_dtype`: a Polars dtype name holding
 *  int, float or double ("Int64", "UInt32", "Float64"), never a nested one. */
export function isNumericDtype(dtype: string | undefined): boolean {
  const text = (dtype ?? '').toLowerCase();
  // A nested column ("List(Int64)") holds numbers but is not one.
  if (/^(list|array|struct)/.test(text)) return false;
  return text.includes('int') || text.includes('float') || text.includes('double');
}

/** Text, categorical, enum or boolean: what a category histogram counts (the
 *  server's `is_category_dtype`). */
export function isCategoryDtype(dtype: string | undefined): boolean {
  const text = (dtype ?? '').toLowerCase();
  if (/^(list|array|struct)/.test(text)) return false;
  return ['str', 'cat', 'enum', 'bool'].some((t) => text.includes(t));
}

function isFloatDtype(dtype: string | undefined): boolean {
  const text = (dtype ?? '').toLowerCase();
  return text.includes('float') || text.includes('double');
}

/** Number of a decoded cell, or null when it is not a value (null, NaN, inf
 *  when `finiteOnly`, anything not a number). */
function usable(cell: unknown, finiteOnly: boolean): number | null {
  if (cell === null || cell === undefined) return null;
  const n = typeof cell === 'bigint' ? Number(cell) : cell;
  if (typeof n !== 'number') return null;
  if (finiteOnly && !Number.isFinite(n)) return null;
  return n;
}

function finiteOrNull(n: number | null): number | null {
  return n !== null && Number.isFinite(n) ? n : null;
}

interface Aggregate {
  count: number;
  sum: number;
  min: number | null;
  max: number | null;
}

function aggregate(
  values: ArrayLike<unknown>,
  mask: Uint8Array | null,
  finiteOnly: boolean,
): Aggregate {
  const out: Aggregate = { count: 0, sum: 0, min: null, max: null };
  const n = mask !== null ? mask.length : values.length;
  for (let i = 0; i < n; i++) {
    if (mask !== null && mask[i] !== 1) continue;
    const v = usable(values[i], finiteOnly);
    if (v === null) continue;
    out.count += 1;
    out.sum += v;
    if (out.min === null || v < out.min) out.min = v;
    if (out.max === null || v > out.max) out.max = v;
  }
  return out;
}

/** `HIST_BINS` counts of the usable values between `lo` and `hi`. */
function histogram(
  values: ArrayLike<unknown>,
  mask: Uint8Array | null,
  finiteOnly: boolean,
  lo: number,
  hi: number,
): number[] {
  const bins = new Array<number>(HIST_BINS).fill(0);
  const width = (hi - lo) / HIST_BINS;
  const n = mask !== null ? mask.length : values.length;
  for (let i = 0; i < n; i++) {
    if (mask !== null && mask[i] !== 1) continue;
    const v = usable(values[i], finiteOnly);
    if (v === null) continue;
    const idx = hi === lo ? 0 : Math.max(0, Math.min(HIST_BINS - 1, Math.floor((v - lo) / width)));
    bins[idx] += 1;
  }
  return bins;
}

/** Most frequent values of a category column (ties by value, code-point order). */
function topCategories(values: ArrayLike<unknown>, mask: Uint8Array | null): ColumnStat {
  const counts = new Map<string, number>();
  const n = mask !== null ? mask.length : values.length;
  let total = 0;
  for (let i = 0; i < n; i++) {
    if (mask !== null && mask[i] !== 1) continue;
    const cell = values[i];
    if (cell === null || cell === undefined) continue;
    const key = String(cell);
    counts.set(key, (counts.get(key) ?? 0) + 1);
    total += 1;
  }
  const ordered = [...counts.entries()].sort((a, b) =>
    b[1] !== a[1] ? b[1] - a[1] : a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0,
  );
  const top = ordered.slice(0, TOP_CATEGORIES);
  const shown = top.reduce((acc, [, c]) => acc + c, 0);
  return { top, other: Math.max(0, total - shown), total };
}

/** Rows of the Distribution view: the selected rows' `columns` (numeric) and
 *  `extra` values, thinned to every `ceil(total / cap)`-th row. */
export function distributionSample(
  columns: Record<string, ArrayLike<unknown>>,
  mask: Uint8Array | null,
  dtypes: Record<string, string>,
  wanted: { columns?: string[]; extra?: string[] },
  cap = DISTRIBUTION_CAP,
): DistributionSample {
  const numeric = (wanted.columns ?? []).filter(
    (c) => columns[c] !== undefined && isNumericDtype(dtypes[c]),
  );
  if (numeric.length === 0) return { rows: [], total: 0, sampled: 0 };
  const names = [...new Set([...numeric, ...(wanted.extra ?? []).filter((c) => columns[c] !== undefined)])];
  const first = columns[names[0]];
  const n = mask !== null ? mask.length : first.length;
  const picked: number[] = [];
  for (let i = 0; i < n; i++) if (mask === null || mask[i] === 1) picked.push(i);
  const total = picked.length;
  const step = cap > 0 ? Math.max(1, Math.ceil(total / cap)) : 1;
  const rows: Record<string, unknown>[] = [];
  for (let k = 0; k < picked.length; k += step) {
    const row: Record<string, unknown> = {};
    for (const name of names) {
      const cell = columns[name][picked[k]];
      const value = typeof cell === 'bigint' ? Number(cell) : cell;
      row[name] = typeof value === 'number' && !Number.isFinite(value) ? null : (value ?? null);
    }
    rows.push(row);
  }
  return { rows, total, sampled: rows.length };
}

/** Non-null count of any column (strings, booleans, dates included). */
function countNonNull(values: ArrayLike<unknown>, mask: Uint8Array | null, float: boolean): number {
  const n = mask !== null ? mask.length : values.length;
  let count = 0;
  for (let i = 0; i < n; i++) {
    if (mask !== null && mask[i] !== 1) continue;
    const cell = values[i];
    if (cell === null || cell === undefined) continue;
    // A float column's count leaves NaN and +-inf out, like the server.
    if (float && !Number.isFinite(usable(cell, false) ?? Number.NaN)) continue;
    count += 1;
  }
  return count;
}

/**
 * `column_stats` / `summary` of the mask-selected rows.
 *
 * @param columns decoded columns (`QueryEngine.columns()`), one array per column
 * @param mask    1 = row selected; null = every row
 * @param dtypes  Polars dtype name per column (the DataRef schema)
 */
export function tableFormatNumbers(
  columns: Record<string, ArrayLike<unknown>>,
  mask: Uint8Array | null,
  dtypes: Record<string, string>,
  spec: TableFormatSpec,
): TableFormatNumbers {
  const out: TableFormatNumbers = {};
  const columnsFormat = spec.columns_format ?? {};
  const summaryRow = spec.summary_row ?? {};

  if (Object.keys(columnsFormat).length > 0) {
    const stats: Record<string, ColumnStat> = {};
    for (const [column, format] of Object.entries(columnsFormat)) {
      if (!format) continue;
      const values = columns[column];
      if (values === undefined) continue;
      const dtype = dtypes[column];
      const ranged =
        format.bar ||
        format.scale ||
        (format.display && RANGED_DISPLAYS.includes(format.display)) ||
        format.histogram;
      if (ranged && isNumericDtype(dtype)) {
        const agg = aggregate(values, mask, isFloatDtype(dtype));
        const lo = finiteOrNull(agg.min);
        const hi = finiteOrNull(agg.max);
        const stat: ColumnStat = { min: lo, max: hi };
        if (format.histogram && lo !== null && hi !== null) {
          stat.hist = histogram(values, mask, isFloatDtype(dtype), lo, hi);
        }
        stats[column] = stat;
      } else if (format.histogram && isCategoryDtype(dtype)) {
        stats[column] = topCategories(values, mask);
      }
    }
    out.column_stats = stats;
  }

  if (Object.keys(summaryRow).length > 0) {
    const summary: Record<string, number | null> = {};
    for (const [column, fn] of Object.entries(summaryRow)) {
      const values = columns[column];
      if (!SUMMARY_FUNCTIONS.includes(fn) || values === undefined) continue;
      const numeric = isNumericDtype(dtypes[column]);
      if (fn !== 'count' && !numeric) continue;
      if (fn === 'count') {
        summary[column] = countNonNull(values, mask, isFloatDtype(dtypes[column]));
        continue;
      }
      const agg = aggregate(values, mask, isFloatDtype(dtypes[column]));
      const result =
        fn === 'sum'
          ? agg.sum
          : fn === 'mean'
            ? agg.count === 0
              ? null
              : agg.sum / agg.count
            : fn === 'min'
              ? agg.min
              : agg.max;
      summary[column] = finiteOrNull(result);
    }
    out.summary = summary;
  }
  return out;
}
