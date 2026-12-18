/**
 * Pure layout for the `strandseq` view: rows -> bins, strand state, cell
 * choice and the count scale. No DOM, no React, no colours.
 *
 * A row is one bin of one cell: the reads of the Watson (minus) and Crick
 * (plus) strands. The view draws Watson above the baseline and Crick below, a
 * strand-state ribbon (WW / WC / CC) and, when the table carries them, the SV
 * call covering the bin.
 */

export type StrandState = 'WW' | 'WC' | 'CC';

export const STRAND_STATES: readonly StrandState[] = ['WW', 'WC', 'CC'];

/** Most lanes one tile draws; mirrors `StrandseqConfig.max_cells`. */
export const MAX_CELLS_CAP = 24;

export interface StrandseqColumns {
  cell: string;
  chrom: string;
  start: string;
  end: string;
  watson: string;
  crick: string;
  state?: string | null;
  sv?: string | null;
  svColor?: string | null;
}

/** One bin as GenomeSpy reads it. The field names are this module's own. */
export interface StrandBin {
  cell: string;
  chrom: string;
  start: number;
  end: number;
  /** Watson reads, drawn above the baseline. */
  w: number;
  /** Crick reads as a negative number, drawn below it. */
  c: number;
  state: StrandState;
  /** SV call covering the bin ('' when none). */
  sv: string;
  svColor: string;
}

function num(v: unknown): number | null {
  if (v === null || v === undefined || v === '') return null;
  const n = typeof v === 'number' ? v : Number(v);
  return Number.isFinite(n) ? n : null;
}

/**
 * The strand state of a bin read off its counts: the strand carrying at least
 * `threshold` of the reads gives WW (Watson) or CC (Crick), anything else is
 * WC. A bin with no reads is WC: nothing says it is homozygous.
 */
export function deriveState(watson: number, crick: number, threshold: number): StrandState {
  const total = watson + crick;
  if (total <= 0) return 'WC';
  if (watson / total >= threshold) return 'WW';
  if (crick / total >= threshold) return 'CC';
  return 'WC';
}

function normaliseState(value: unknown): StrandState | null {
  if (typeof value !== 'string') return null;
  const s = value.trim().toUpperCase();
  if (s === 'WW' || s === 'CC' || s === 'WC') return s;
  if (s === 'CW') return 'WC';
  return null;
}

/** Column-oriented rows (the data endpoint's shape) to bins. Rows with no
 *  cell, chromosome or numeric position and counts are dropped. */
export function parseStrandRows(
  rows: Record<string, unknown[]>,
  cols: StrandseqColumns,
  threshold: number,
): StrandBin[] {
  const cell = rows[cols.cell];
  const chrom = rows[cols.chrom];
  const start = rows[cols.start];
  const end = rows[cols.end];
  const watson = rows[cols.watson];
  const crick = rows[cols.crick];
  if (!cell || !chrom || !start || !end || !watson || !crick) return [];
  const state = cols.state ? rows[cols.state] : undefined;
  const sv = cols.sv ? rows[cols.sv] : undefined;
  const svColor = cols.svColor ? rows[cols.svColor] : undefined;
  const out: StrandBin[] = [];
  for (let i = 0; i < cell.length; i += 1) {
    const c = cell[i];
    const ch = chrom[i];
    const s = num(start[i]);
    const e = num(end[i]);
    const w = num(watson[i]);
    const k = num(crick[i]);
    if (c === null || c === undefined || c === '' || ch === null || ch === undefined || ch === '') continue;
    if (s === null || e === null || w === null || k === null) continue;
    const wc = Math.max(0, w);
    const cc = Math.max(0, k);
    const svValue = sv?.[i];
    out.push({
      cell: String(c),
      chrom: String(ch),
      start: s,
      end: Math.max(e, s + 1),
      w: wc,
      c: -cc,
      state: normaliseState(state?.[i]) ?? deriveState(wc, cc, threshold),
      sv: svValue === null || svValue === undefined ? '' : String(svValue),
      svColor: typeof svColor?.[i] === 'string' ? (svColor[i] as string) : '',
    });
  }
  return out;
}

/** Cells in first-seen order. */
export function cellsOf(bins: readonly StrandBin[]): string[] {
  const seen = new Set<string>();
  for (const b of bins) seen.add(b.cell);
  return [...seen];
}

/**
 * The cells to draw: the chosen ones that exist, else `initial` that exist,
 * else the first cells of the data, never more than `max`.
 */
export function chooseCells(
  available: readonly string[],
  chosen: readonly string[] | null | undefined,
  initial: readonly string[] | null | undefined,
  max: number,
): string[] {
  const cap = Math.max(1, Math.min(MAX_CELLS_CAP, max));
  const have = new Set(available);
  const pick = (list: readonly string[] | null | undefined) =>
    (list ?? []).filter((c, i, a) => have.has(c) && a.indexOf(c) === i);
  const fromChosen = pick(chosen);
  if (chosen && chosen.length > 0 && fromChosen.length > 0) return fromChosen.slice(0, cap);
  const fromInitial = pick(initial);
  if (fromInitial.length > 0) return fromInitial.slice(0, cap);
  return available.slice(0, cap);
}

/** Highest single-strand count of the bins of `cells` (1 when empty). */
export function countRange(bins: readonly StrandBin[], cells: ReadonlySet<string>): number {
  let max = 0;
  for (const b of bins) {
    if (!cells.has(b.cell)) continue;
    max = Math.max(max, b.w, -b.c);
  }
  return Math.max(1, max);
}

/** `ceil` to a round number so the axis ticks are readable (87 -> 100, 430 -> 500). */
export function niceMax(value: number): number {
  if (!(value > 0)) return 1;
  const exp = 10 ** Math.floor(Math.log10(value));
  const m = value / exp;
  const step = m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10;
  return step * exp;
}

/** Per-lane count domain: shared across the lanes, or fitted to each cell. */
export function laneDomains(
  bins: readonly StrandBin[],
  cells: readonly string[],
  mode: 'shared' | 'per_cell',
): Map<string, [number, number]> {
  const out = new Map<string, [number, number]>();
  if (mode === 'shared') {
    const m = niceMax(countRange(bins, new Set(cells)));
    for (const c of cells) out.set(c, [-m, m]);
    return out;
  }
  for (const c of cells) {
    const m = niceMax(countRange(bins, new Set([c])));
    out.set(c, [-m, m]);
  }
  return out;
}

/** Distinct SV classes of the picked cells, most frequent first. */
export function svClasses(bins: readonly StrandBin[], cells: ReadonlySet<string>): string[] {
  const n = new Map<string, number>();
  for (const b of bins) {
    if (b.sv === '' || !cells.has(b.cell)) continue;
    n.set(b.sv, (n.get(b.sv) ?? 0) + 1);
  }
  return [...n.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([k]) => k);
}

/** The colour the data gives an SV class (first bin that carries one). */
export function svDataColours(bins: readonly StrandBin[]): Map<string, string> {
  const out = new Map<string, string>();
  for (const b of bins) {
    if (b.sv !== '' && b.svColor !== '' && !out.has(b.sv)) out.set(b.sv, b.svColor);
  }
  return out;
}

/** Keep only the bins of the picked cells, in the data's order. */
export function binsOfCells(bins: readonly StrandBin[], cells: readonly string[]): StrandBin[] {
  const keep = new Set(cells);
  return bins.filter((b) => keep.has(b.cell));
}
