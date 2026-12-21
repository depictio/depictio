/**
 * Column-to-row plumbing of the `contact_map` GenomeSpy renderer: what the
 * whole-frame data route and the window job return (columns), as the cells a
 * raster tile is built from and the rows a 1D lane reads. Pure, no DOM.
 */

import type { Contig } from '../genomespy/genomeSpySpec';
import type { WindowCells } from './hicRasterTiles';

export type Columns = Readonly<Record<string, readonly unknown[]>>;

export interface CellColumns {
  chrom1: string;
  start1: string;
  chrom2: string;
  start2: string;
  count: string;
  sample?: string | null;
  resolution?: string | null;
}

export interface CellFilter {
  /** Keep one chromosome (both bins on it). Unset keeps every intra-chromosomal pair. */
  chrom?: string | null;
  /** Keep the rows of one sample. */
  sample?: string | null;
  /** Keep the rows of one resolution partition. */
  resolution?: number | null;
}

const num = (v: unknown): number | null => {
  if (v === null || v === undefined || v === '') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};

/** The distinct resolutions a frame holds, ascending. */
export function resolutionsOf(rows: Columns, column: string | null | undefined): number[] {
  const values = column ? rows[column] : undefined;
  if (!values) return [];
  const seen = new Set<number>();
  for (const v of values) {
    const n = num(v);
    if (n !== null && n > 0) seen.add(n);
  }
  return Array.from(seen).sort((a, b) => a - b);
}

/** The chromosomes the first bin of a frame sits on, in order of appearance. */
export function chromsOf(rows: Columns, column: string): string[] {
  const seen = new Set<string>();
  for (const v of rows[column] ?? []) {
    if (v !== null && v !== undefined && v !== '') seen.add(String(v));
  }
  return Array.from(seen);
}

/** The rows of a frame that pass the filter, as the cells a tile is built from. */
export function columnsToCells(rows: Columns, cols: CellColumns, filter: CellFilter = {}): WindowCells {
  const c1 = rows[cols.chrom1] ?? [];
  const s1 = rows[cols.start1] ?? [];
  const c2 = rows[cols.chrom2] ?? [];
  const s2 = rows[cols.start2] ?? [];
  const counts = rows[cols.count] ?? [];
  const samples = cols.sample ? rows[cols.sample] : undefined;
  const res = cols.resolution ? rows[cols.resolution] : undefined;
  const n = Math.min(c1.length, s1.length, c2.length, s2.length, counts.length);
  const out: { [K in keyof WindowCells]: unknown[] } = {
    chrom1: [],
    start1: [],
    chrom2: [],
    start2: [],
    count: [],
  };
  for (let i = 0; i < n; i++) {
    if (filter.chrom && (String(c1[i]) !== filter.chrom || String(c2[i]) !== filter.chrom)) continue;
    if (filter.sample && samples && String(samples[i]) !== filter.sample) continue;
    if (filter.resolution && res && num(res[i]) !== filter.resolution) continue;
    out.chrom1.push(c1[i]);
    out.start1.push(s1[i]);
    out.chrom2.push(c2[i]);
    out.start2.push(s2[i]);
    out.count.push(counts[i]);
  }
  return out;
}

/**
 * One contig per chromosome the cells touch, sized past the last bin, in the
 * order the cells name them. The axis of a table whose assembly is not named.
 */
export function contigsFromCells(cells: WindowCells, resolution: number | null): Contig[] {
  const maxBy = new Map<string, number>();
  const note = (chrom: unknown, start: unknown) => {
    const s = num(start);
    if (chrom === null || chrom === undefined || s === null) return;
    const name = String(chrom);
    const end = s + (resolution ?? 0);
    if (end > (maxBy.get(name) ?? 0)) maxBy.set(name, end);
  };
  const n = Math.min(cells.chrom1.length, cells.start1.length, cells.chrom2.length, cells.start2.length);
  for (let i = 0; i < n; i++) {
    note(cells.chrom1[i], cells.start1[i]);
    note(cells.chrom2[i], cells.start2[i]);
  }
  return Array.from(maxBy, ([name, end]) => ({ name, size: Math.max(1, Math.ceil(end * 1.02) + 1) }));
}

export interface TrackColumns {
  chrom: string;
  start: string;
  end?: string | null;
  value?: string | null;
}

/** A companion table's rows as the `{chrom, start, end, value}` a lane reads, cut to one chromosome. */
export function columnsToTrackRows(
  rows: Columns,
  cols: TrackColumns,
  chrom: string | null,
): Array<{ chrom: string; start: number; end: number; value?: number }> {
  const c = rows[cols.chrom] ?? [];
  const s = rows[cols.start] ?? [];
  const e = cols.end ? rows[cols.end] : undefined;
  const v = cols.value ? rows[cols.value] : undefined;
  const out: Array<{ chrom: string; start: number; end: number; value?: number }> = [];
  const n = Math.min(c.length, s.length);
  for (let i = 0; i < n; i++) {
    if (chrom && String(c[i]) !== chrom) continue;
    const start = num(s[i]);
    if (start === null) continue;
    const end = e ? num(e[i]) : null;
    const row: { chrom: string; start: number; end: number; value?: number } = {
      chrom: String(c[i]),
      start,
      // A lane draws a mark one base wide at least.
      end: end !== null && end > start ? end : start + 1,
    };
    if (v) {
      const value = num(v[i]);
      if (value === null) continue;
      row.value = value;
    }
    out.push(row);
  }
  return out;
}
