import { describe, expect, it } from 'vitest';

import { chromsOf, columnsToCells, columnsToTrackRows, contigsFromCells, resolutionsOf } from './hicData';

const rows = {
  c1: ['chr1', 'chr1', 'chr2', 'chr1'],
  s1: [0, 0, 0, 100],
  c2: ['chr1', 'chr1', 'chr2', 'chr1'],
  s2: [0, 100, 0, 100],
  n: [5, 2, 7, 3],
  sample: ['a', 'b', 'a', 'a'],
  res: [100, 100, 100, 200],
};
const cols = { chrom1: 'c1', start1: 's1', chrom2: 'c2', start2: 's2', count: 'n', sample: 'sample', resolution: 'res' };

describe('columnsToCells', () => {
  it('keeps one chromosome, sample and resolution', () => {
    const cells = columnsToCells(rows, cols, { chrom: 'chr1', sample: 'a', resolution: 100 });
    expect(cells.count).toEqual([5]);
  });

  it('keeps everything without a filter', () => {
    expect(columnsToCells(rows, cols).count).toHaveLength(4);
  });

  it('ignores a sample filter when the table has no sample column', () => {
    const cells = columnsToCells(rows, { ...cols, sample: null }, { sample: 'a' });
    expect(cells.count).toHaveLength(4);
  });
});

describe('frame facts', () => {
  it('lists resolutions ascending and chromosomes in order', () => {
    expect(resolutionsOf(rows, 'res')).toEqual([100, 200]);
    expect(resolutionsOf(rows, null)).toEqual([]);
    expect(chromsOf(rows, 'c1')).toEqual(['chr1', 'chr2']);
  });

  it('sizes contigs past the last bin', () => {
    const contigs = contigsFromCells(columnsToCells(rows, cols, { resolution: 100 }), 100);
    expect(contigs.map((c) => c.name)).toEqual(['chr1', 'chr2']);
    expect(contigs[0].size).toBeGreaterThan(200);
  });
});

describe('columnsToTrackRows', () => {
  const track = { chr: ['chr1', 'chr2', 'chr1'], a: [10, 5, 30], b: [20, 9, null], v: [1, 2, 3] };
  it('cuts to a chromosome and widens an open interval', () => {
    const out = columnsToTrackRows(track, { chrom: 'chr', start: 'a', end: 'b', value: 'v' }, 'chr1');
    expect(out).toEqual([
      { chrom: 'chr1', start: 10, end: 20, value: 1 },
      { chrom: 'chr1', start: 30, end: 31, value: 3 },
    ]);
  });

  it('drops a row without a value when a value is asked for', () => {
    const out = columnsToTrackRows({ chr: ['chr1'], a: [1], v: [null] }, { chrom: 'chr', start: 'a', value: 'v' }, null);
    expect(out).toEqual([]);
  });
});
