/**
 * A contact-map window (the rows `contact_map_window` serves) as a GenomeSpy
 * `raster` tile.
 *
 * A raster mark draws one datum per tile: a pair of dimensions (`column`,
 * `row`), each `{ origin, step, count }` in linearised genome coordinates, and a
 * row-major field of `count x count` cells. This is the shape the lazy `hic`
 * source builds itself (`hicTiles.js`); building it here lets the table path
 * (cooler triplets in Delta) go through the same mark, so a Hi-C tile looks the
 * same whichever store the matrix came from.
 *
 * Pure: no DOM, no GenomeSpy import. The contig list is the assembly's, in
 * assembly order, because the linearised origin of a chromosome is the sum of
 * the sizes before it (what `locus` scales use).
 */

import type { Contig } from '../genomespy/genomeSpySpec';

export interface RasterDimension {
  /** Linearised coordinate of the first cell's start. */
  origin: number;
  /** Width of one cell, in bases. */
  step: number;
  /** Number of cells along this dimension. */
  count: number;
}

export interface RasterTile {
  dimensions: { column: RasterDimension; row: RasterDimension };
  fields: { value: Float32Array };
}

/** Why a window did not become a tile. */
export type TileRefusal =
  /** No intra-chromosomal cell. */
  | 'empty'
  /** Every cell pairs two chromosomes: a raster of one chromosome has no place for it. */
  | 'inter_chromosomal'
  /** The cells span more than one chromosome. */
  | 'multi_chromosome'
  /** The chromosome is not on the assembly's axis. */
  | 'unknown_chromosome'
  /** One bin only, or a flat table with no way to tell its resolution. */
  | 'no_resolution'
  /** The square would hold more cells than the budget. */
  | 'too_large';

export interface WindowCells {
  chrom1: readonly unknown[];
  start1: readonly unknown[];
  chrom2: readonly unknown[];
  start2: readonly unknown[];
  count: readonly unknown[];
}

export interface TileOptions {
  /** Bin size of the rows; unset it is the smallest gap between two starts. */
  resolution?: number | null;
  /** Largest square, in cells. Default 4 Mi, GenomeSpy's own tile budget. */
  maxCells?: number;
  /** A count of 0 (or less) is a missing cell: a log colour scale has no place for it. */
  zeroAsMissing?: boolean;
}

export interface TileResult {
  tile: RasterTile | null;
  refusal: TileRefusal | null;
  chrom: string | null;
  resolution: number | null;
  /** Cells that pair two chromosomes and were left out. */
  interSkipped: number;
  /** Largest and smallest positive value of the tile (the colour domain). */
  max: number | null;
  minPositive: number | null;
}

export const MAX_TILE_CELLS = 4 * 1024 * 1024;

/** Linearised origin of every contig, in the order given. */
export function contigOrigins(contigs: readonly Contig[]): Map<string, { origin: number; size: number }> {
  const out = new Map<string, { origin: number; size: number }>();
  let acc = 0;
  for (const c of contigs) {
    out.set(c.name, { origin: acc, size: c.size });
    acc += c.size;
  }
  return out;
}

const refused = (refusal: TileRefusal, extra: Partial<TileResult> = {}): TileResult => ({
  tile: null,
  refusal,
  chrom: null,
  resolution: null,
  interSkipped: 0,
  max: null,
  minPositive: null,
  ...extra,
});

/** The smallest positive gap between sorted distinct starts, or null. */
function inferStep(starts: readonly number[]): number | null {
  const sorted = Array.from(new Set(starts)).sort((a, b) => a - b);
  let step = Infinity;
  for (let i = 1; i < sorted.length; i++) {
    const gap = sorted[i] - sorted[i - 1];
    if (gap > 0 && gap < step) step = gap;
  }
  return Number.isFinite(step) ? step : null;
}

/**
 * The window as one raster tile, mirrored across the diagonal: the table may
 * hold the upper triangle only (cooler does), and the triangle projection reads
 * the cells on both sides.
 */
export function windowToRasterTile(
  cells: WindowCells,
  contigs: readonly Contig[],
  options: TileOptions = {},
): TileResult {
  const origins = contigOrigins(contigs);
  const n = Math.min(
    cells.chrom1.length,
    cells.start1.length,
    cells.chrom2.length,
    cells.start2.length,
    cells.count.length,
  );

  const a: number[] = [];
  const b: number[] = [];
  const v: number[] = [];
  let chrom: string | null = null;
  let interSkipped = 0;
  for (let i = 0; i < n; i++) {
    const c1 = String(cells.chrom1[i]);
    const c2 = String(cells.chrom2[i]);
    if (c1 !== c2) {
      interSkipped += 1;
      continue;
    }
    const s1 = Number(cells.start1[i]);
    const s2 = Number(cells.start2[i]);
    const value = Number(cells.count[i]);
    if (!Number.isFinite(s1) || !Number.isFinite(s2) || !Number.isFinite(value)) continue;
    if (chrom === null) chrom = c1;
    else if (chrom !== c1) return refused('multi_chromosome', { interSkipped });
    a.push(s1);
    b.push(s2);
    v.push(value);
  }
  if (chrom === null) return refused(interSkipped > 0 ? 'inter_chromosomal' : 'empty', { interSkipped });

  const contig = origins.get(chrom);
  if (!contig) return refused('unknown_chromosome', { chrom, interSkipped });

  const step = options.resolution && options.resolution > 0 ? options.resolution : inferStep([...a, ...b]);
  if (!step) return refused('no_resolution', { chrom, interSkipped });

  let lo = Infinity;
  let hi = -Infinity;
  for (let i = 0; i < a.length; i++) {
    lo = Math.min(lo, a[i], b[i]);
    hi = Math.max(hi, a[i], b[i]);
  }
  const first = Math.floor(lo / step) * step;
  const count = Math.floor((hi - first) / step) + 1;
  const maxCells = options.maxCells ?? MAX_TILE_CELLS;
  if (count * count > maxCells) return refused('too_large', { chrom, resolution: step, interSkipped });

  const values = new Float32Array(count * count).fill(NaN);
  let max = -Infinity;
  let minPositive = Infinity;
  for (let i = 0; i < a.length; i++) {
    let value = v[i];
    if (options.zeroAsMissing && value <= 0) continue;
    if (value < 0) value = NaN;
    const col = Math.floor((a[i] - first) / step);
    const row = Math.floor((b[i] - first) / step);
    values[row * count + col] = value;
    values[col * count + row] = value;
    if (Number.isFinite(value)) {
      if (value > max) max = value;
      if (value > 0 && value < minPositive) minPositive = value;
    }
  }

  const dimension: RasterDimension = { origin: contig.origin + first, step, count };
  return {
    tile: { dimensions: { column: { ...dimension }, row: { ...dimension } }, fields: { value: values } },
    refusal: null,
    chrom,
    resolution: step,
    interSkipped,
    max: Number.isFinite(max) ? max : null,
    minPositive: Number.isFinite(minPositive) ? minPositive : null,
  };
}

/**
 * One colour domain for several tiles, so two matrices are read on the same
 * scale. A log scale starts at the smallest positive value, a linear one at 0.
 */
export function sharedColourDomain(
  results: readonly Pick<TileResult, 'max' | 'minPositive'>[],
  log: boolean,
): [number, number] | null {
  let hi = -Infinity;
  let lo = Infinity;
  for (const r of results) {
    if (r.max !== null && r.max > hi) hi = r.max;
    if (r.minPositive !== null && r.minPositive < lo) lo = r.minPositive;
  }
  if (!Number.isFinite(hi) || hi <= 0) return null;
  if (!log) return [0, hi];
  if (!Number.isFinite(lo)) return null;
  return lo < hi ? [lo, hi] : [Math.max(lo / 10, Number.MIN_VALUE), hi];
}

/** The share of values the robust colour domain keeps below its top. */
export const ROBUST_QUANTILE = 0.99;
const ROBUST_SAMPLE = 200_000;

/** The `q` quantile (0 to 1) of the positive values of a tile, from an even
 *  sample of at most `ROBUST_SAMPLE` cells. `null` when the tile holds none. */
export function positiveQuantile(values: ArrayLike<number>, q: number): number | null {
  const stride = Math.max(1, Math.ceil(values.length / ROBUST_SAMPLE));
  const kept: number[] = [];
  for (let i = 0; i < values.length; i += stride) {
    const v = values[i];
    if (v > 0 && Number.isFinite(v)) kept.push(v);
  }
  if (!kept.length) return null;
  kept.sort((a, b) => a - b);
  return kept[Math.min(kept.length - 1, Math.max(0, Math.floor(q * kept.length)))];
}

/**
 * Like `sharedColourDomain`, but the top is a quantile of the visible cells
 * instead of their maximum: one very dark pixel (the diagonal, a repeat) would
 * otherwise set the scale and wash the rest out. Several tiles share the
 * highest of their quantiles, so two matrices stay comparable. A log scale
 * starts at the smallest positive value, a linear one at 0.
 */
export function robustColourDomain(
  results: readonly Pick<TileResult, 'tile' | 'max' | 'minPositive'>[],
  log: boolean,
  quantile: number = ROBUST_QUANTILE,
): [number, number] | null {
  let hi = -Infinity;
  for (const r of results) {
    const top = r.tile ? positiveQuantile(r.tile.fields.value, quantile) : null;
    if (top !== null && top > hi) hi = top;
  }
  if (!Number.isFinite(hi)) return sharedColourDomain(results, log);
  const full = sharedColourDomain(results, log);
  if (!full) return null;
  if (!log) return [0, hi];
  const lo = full[0];
  return lo < hi ? [lo, hi] : [Math.max(hi / 10, Number.MIN_VALUE), hi];
}

/** What to tell the reader when a window could not be drawn. */
export const REFUSAL_MESSAGE: Record<TileRefusal, string> = {
  empty: 'No contacts in this window.',
  inter_chromosomal: 'These contacts pair two chromosomes; the triangle map shows one chromosome at a time.',
  multi_chromosome: 'The window spans several chromosomes; the triangle map shows one at a time.',
  unknown_chromosome: 'This chromosome is not on the assembly set on the tile.',
  no_resolution: 'The resolution of this table could not be told; set a resolution column.',
  too_large: 'This window holds too many cells to draw; zoom in.',
};

/**
 * Largest separation (bp, between two bin starts) at which the tile holds a
 * value: the height its triangle needs. A table keeps contacts up to some
 * distance only, and a triangle taller than that is empty space.
 */
export function maxSeparationBp(tile: RasterTile | null): number | null {
  if (!tile) return null;
  const count = tile.dimensions.column.count;
  const step = tile.dimensions.column.step;
  const values = tile.fields.value;
  let widest = -1;
  for (let row = 0; row < count; row++) {
    const base = row * count;
    // The upper half only; the walk from the far end finds the widest first.
    for (let col = count - 1; col >= row + Math.max(widest, 0); col--) {
      const v = values[base + col];
      if (v === v && v > 0) {
        widest = Math.max(widest, col - row);
        break;
      }
    }
  }
  return widest < 0 ? null : (widest + 1) * step;
}
