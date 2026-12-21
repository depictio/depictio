import { describe, expect, it } from 'vitest';

import {
  contigOrigins,
  maxSeparationBp,
  positiveQuantile,
  robustColourDomain,
  sharedColourDomain,
  windowToRasterTile,
} from './hicRasterTiles';

const contigs = [
  { name: 'chr1', size: 1000 },
  { name: 'chr2', size: 500 },
  { name: 'chr3', size: 300 },
];

const cells = (rows: Array<[string, number, string, number, number]>) => ({
  chrom1: rows.map((r) => r[0]),
  start1: rows.map((r) => r[1]),
  chrom2: rows.map((r) => r[2]),
  start2: rows.map((r) => r[3]),
  count: rows.map((r) => r[4]),
});

describe('windowToRasterTile', () => {
  it('linearises the origin with the sizes of the contigs before it', () => {
    const r = windowToRasterTile(
      cells([
        ['chr2', 100, 'chr2', 100, 5],
        ['chr2', 100, 'chr2', 150, 3],
      ]),
      contigs,
    );
    expect(r.refusal).toBeNull();
    expect(r.chrom).toBe('chr2');
    expect(r.tile!.dimensions.column).toEqual({ origin: 1100, step: 50, count: 2 });
    expect(r.tile!.dimensions.row).toEqual({ origin: 1100, step: 50, count: 2 });
  });

  it('fills row-major and mirrors the upper triangle', () => {
    const r = windowToRasterTile(
      cells([
        ['chr1', 0, 'chr1', 0, 9],
        ['chr1', 0, 'chr1', 100, 4],
        ['chr1', 100, 'chr1', 200, 7],
      ]),
      contigs,
      { resolution: 100 },
    );
    const v = Array.from(r.tile!.fields.value);
    // 3 x 3: [row][col]
    expect(v[0 * 3 + 0]).toBe(9);
    expect(v[0 * 3 + 1]).toBe(4);
    expect(v[1 * 3 + 0]).toBe(4);
    expect(v[1 * 3 + 2]).toBe(7);
    expect(v[2 * 3 + 1]).toBe(7);
  });

  it('marks missing cells NaN, the value GenomeSpy reads as no data', () => {
    const r = windowToRasterTile(
      cells([
        ['chr1', 0, 'chr1', 0, 1],
        ['chr1', 200, 'chr1', 200, 1],
      ]),
      contigs,
      { resolution: 100 },
    );
    expect(Number.isNaN(r.tile!.fields.value[1])).toBe(true);
    expect(r.tile!.fields.value).toHaveLength(9);
  });

  it('infers the step from the smallest gap when no resolution is given', () => {
    const r = windowToRasterTile(
      cells([
        ['chr1', 100, 'chr1', 100, 1],
        ['chr1', 100, 'chr1', 300, 1],
        ['chr1', 200, 'chr1', 300, 1],
      ]),
      contigs,
    );
    expect(r.resolution).toBe(100);
    expect(r.tile!.dimensions.column.origin).toBe(100);
    expect(r.tile!.dimensions.column.count).toBe(3);
  });

  it('leaves inter-chromosomal pairs out and counts them', () => {
    const r = windowToRasterTile(
      cells([
        ['chr1', 0, 'chr1', 0, 2],
        ['chr1', 0, 'chr2', 0, 8],
      ]),
      contigs,
      { resolution: 100 },
    );
    expect(r.interSkipped).toBe(1);
    expect(r.tile!.dimensions.column.count).toBe(1);
    expect(r.max).toBe(2);
  });

  it('refuses a window of inter-chromosomal pairs only', () => {
    const r = windowToRasterTile(cells([['chr1', 0, 'chr2', 0, 8]]), contigs, { resolution: 100 });
    expect(r.tile).toBeNull();
    expect(r.refusal).toBe('inter_chromosomal');
  });

  it('refuses a window that spans two chromosomes', () => {
    const r = windowToRasterTile(
      cells([
        ['chr1', 0, 'chr1', 0, 1],
        ['chr2', 0, 'chr2', 0, 1],
      ]),
      contigs,
      { resolution: 100 },
    );
    expect(r.refusal).toBe('multi_chromosome');
  });

  it('refuses an empty window, an unknown chromosome and a one-bin table without resolution', () => {
    expect(windowToRasterTile(cells([]), contigs).refusal).toBe('empty');
    expect(
      windowToRasterTile(cells([['chrZ', 0, 'chrZ', 0, 1]]), contigs, { resolution: 10 }).refusal,
    ).toBe('unknown_chromosome');
    expect(windowToRasterTile(cells([['chr1', 0, 'chr1', 0, 1]]), contigs).refusal).toBe('no_resolution');
  });

  it('refuses a square over the cell budget', () => {
    const r = windowToRasterTile(
      cells([['chr1', 0, 'chr1', 900, 1]]),
      contigs,
      { resolution: 1, maxCells: 1000 },
    );
    expect(r.refusal).toBe('too_large');
  });

  it('can read a zero count as a missing cell (log scale)', () => {
    const r = windowToRasterTile(
      cells([
        ['chr1', 0, 'chr1', 0, 0],
        ['chr1', 100, 'chr1', 100, 5],
      ]),
      contigs,
      { resolution: 100, zeroAsMissing: true },
    );
    expect(Number.isNaN(r.tile!.fields.value[0])).toBe(true);
    expect(r.minPositive).toBe(5);
  });

  it('meets the locus constraints GenomeSpy checks: integer origin, positive step and count', () => {
    const r = windowToRasterTile(cells([['chr3', 50, 'chr3', 100, 3]]), contigs, { resolution: 50 });
    const d = r.tile!.dimensions.column;
    expect(Number.isInteger(d.origin) && d.origin >= 0).toBe(true);
    expect(d.step).toBeGreaterThan(0);
    expect(Number.isInteger(d.count) && d.count > 0).toBe(true);
  });
});

describe('contigOrigins', () => {
  it('accumulates in the order given', () => {
    const o = contigOrigins(contigs);
    expect(o.get('chr1')!.origin).toBe(0);
    expect(o.get('chr3')!.origin).toBe(1500);
  });
});

describe('sharedColourDomain', () => {
  it('spans both matrices, from the smallest positive value for a log scale', () => {
    const a = { max: 100, minPositive: 2 };
    const b = { max: 400, minPositive: 1 };
    expect(sharedColourDomain([a, b], true)).toEqual([1, 400]);
    expect(sharedColourDomain([a, b], false)).toEqual([0, 400]);
  });

  it('is null when no matrix has a positive value', () => {
    expect(sharedColourDomain([{ max: null, minPositive: null }], true)).toBeNull();
  });
});

describe('maxSeparationBp', () => {
  it('is the widest gap between two bin starts that holds a value, plus one bin', () => {
    const n = 4;
    const value = new Float32Array(n * n).fill(NaN);
    value[0 * n + 2] = 3;
    value[2 * n + 0] = 3;
    value[1 * n + 1] = 5;
    const tile = {
      dimensions: { column: { origin: 0, step: 10, count: n }, row: { origin: 0, step: 10, count: n } },
      fields: { value },
    } as any;
    expect(maxSeparationBp(tile)).toBe(30);
    expect(maxSeparationBp(null)).toBeNull();
  });
});

describe('robustColourDomain', () => {
  const tileOf = (values: number[]) => {
    const r = windowToRasterTile(
      cells(values.map((v, i) => ['chr1', i * 10, 'chr1', i * 10, v] as [string, number, string, number, number])),
      contigs,
      { resolution: 10, zeroAsMissing: true },
    );
    return r;
  };

  it('ends the scale below one outlier that the full range would follow', () => {
    const values = Array.from({ length: 200 }, (_, i) => 1 + (i % 20));
    values.push(100000);
    const r = tileOf(values);
    expect(sharedColourDomain([r], true)![1]).toBe(100000);
    const robust = robustColourDomain([r], true)!;
    expect(robust[1]).toBeLessThan(100);
    expect(robust[0]).toBe(1);
  });

  it('starts a linear scale at 0 and keeps two matrices on the higher top', () => {
    const a = tileOf(Array.from({ length: 100 }, (_, i) => i + 1));
    const b = tileOf(Array.from({ length: 100 }, (_, i) => 2 * (i + 1)));
    const [lo, hi] = robustColourDomain([a, b], false)!;
    expect(lo).toBe(0);
    expect(hi).toBeGreaterThan(robustColourDomain([a], false)![1]);
  });

  it('is null when no tile holds a positive value, and the quantile skips missing cells', () => {
    expect(robustColourDomain([], true)).toBeNull();
    expect(positiveQuantile(new Float32Array([NaN, 0, -1]), 0.99)).toBeNull();
    expect(positiveQuantile(new Float32Array([NaN, 4, 8]), 0.5)).toBe(8);
  });
});
