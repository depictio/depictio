import { describe, expect, it } from 'vitest';

import { atFinestDetail, jumpTarget, minSpanBp, scaledWindow } from './navigation';

const contigs = [
  { name: 'chr7', size: 159_345_973 },
  { name: 'chr8', size: 145_138_636 },
];

describe('minSpanBp', () => {
  it('is a few bins of the finest resolution, never under 1 kb', () => {
    expect(minSpanBp(10_000)).toBe(80_000);
    expect(minSpanBp(25)).toBe(1_000);
    expect(minSpanBp(null)).toBe(1_000);
  });
});

describe('atFinestDetail', () => {
  it('fires only on the finest bins, at a span of a handful of them', () => {
    expect(atFinestDetail(100_000, 10_000, 10_000)).toBe(true);
    expect(atFinestDetail(100_000, 10_000, 50_000)).toBe(false);
    expect(atFinestDetail(2_000_000, 10_000, 10_000)).toBe(false);
    expect(atFinestDetail(100, null, null)).toBe(false);
  });
});

describe('scaledWindow', () => {
  const win = { chrom: 'chr8', start: 1_000_000, end: 2_000_000 };

  it('zooms about the centre', () => {
    expect(scaledWindow(win, 0.5, 145_138_636, 1000)).toEqual({ chrom: 'chr8', start: 1_250_000, end: 1_750_000 });
    expect(scaledWindow(win, 2, 145_138_636, 1000)).toEqual({ chrom: 'chr8', start: 500_000, end: 2_500_000 });
  });

  it('stops at the narrowest span and at the contig ends', () => {
    expect(scaledWindow({ chrom: 'chr8', start: 0, end: 100_000 }, 0.01, 1_000_000, 80_000)).toMatchObject({
      end: 80_000 + 10_000,
    });
    const out = scaledWindow({ chrom: 'chr8', start: 100, end: 900 }, 100, 1000, 10);
    expect(out).toEqual({ chrom: 'chr8', start: 0, end: 1000 });
  });

  it('shifts rather than shrinks when a side runs off the contig', () => {
    const out = scaledWindow({ chrom: 'chr8', start: 0, end: 1000 }, 2, 10_000, 10);
    expect(out).toEqual({ chrom: 'chr8', start: 0, end: 2000 });
  });
});

describe('jumpTarget', () => {
  it('reads a locus, whole contigs and the chr prefix', () => {
    expect(jumpTarget('chr8:127,000,000-128,000,000', contigs, null, 1000)).toEqual({
      chrom: 'chr8',
      start: 127_000_000,
      end: 128_000_000,
    });
    expect(jumpTarget('7', contigs, null, 1000)).toEqual({ chrom: 'chr7', start: 0, end: 159_345_973 });
  });

  it('widens a window under the minimum and refuses unknown text', () => {
    const t = jumpTarget('chr8:1,000,000-1,000,100', contigs, null, 80_000)!;
    expect(t.end - t.start).toBe(80_000);
    expect(jumpTarget('nonsense', contigs, null, 1000)).toBeNull();
  });
});
