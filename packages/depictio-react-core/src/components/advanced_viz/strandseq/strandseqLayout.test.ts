import { describe, expect, it } from 'vitest';

import {
  binsOfCells,
  chooseCells,
  deriveState,
  laneDomains,
  niceMax,
  parseStrandRows,
  svClasses,
} from './strandseqLayout';

const COLS = { cell: 'cell', chrom: 'chrom', start: 'start', end: 'end', watson: 'w', crick: 'c' };

describe('deriveState', () => {
  it('calls the dominant strand WW or CC and the rest WC', () => {
    expect(deriveState(95, 5, 0.85)).toBe('WW');
    expect(deriveState(5, 95, 0.85)).toBe('CC');
    expect(deriveState(50, 50, 0.85)).toBe('WC');
    expect(deriveState(0, 0, 0.85)).toBe('WC');
  });
});

describe('parseStrandRows', () => {
  const rows = {
    cell: ['a', 'a', '', 'b'],
    chrom: ['chr1', 'chr1', 'chr1', 'chr2'],
    start: [0, 1000, 2000, 0],
    end: [1000, 2000, 3000, 1000],
    w: [10, 'x', 1, 1],
    c: [0, 4, 1, 19],
  };
  it('drops rows without a cell or numeric counts and mirrors Crick below zero', () => {
    const bins = parseStrandRows(rows as Record<string, unknown[]>, COLS, 0.85);
    expect(bins).toHaveLength(2);
    expect(bins[0]).toMatchObject({ cell: 'a', w: 10, c: -0, state: 'WW', sv: '' });
    expect(bins[1]).toMatchObject({ cell: 'b', w: 1, c: -19, state: 'CC' });
  });
  it('prefers a bound state column and normalises it', () => {
    const bins = parseStrandRows(
      { ...rows, st: ['cw', 'WW', 'WW', 'ww'] } as Record<string, unknown[]>,
      { ...COLS, state: 'st' },
      0.85,
    );
    expect(bins.map((b) => b.state)).toEqual(['WC', 'WW']);
  });
  it('returns nothing when a role column is missing', () => {
    expect(parseStrandRows({ cell: ['a'] }, COLS, 0.85)).toEqual([]);
  });
});

describe('chooseCells', () => {
  const avail = ['a', 'b', 'c', 'd'];
  it('keeps the reader choice, then the initial cells, then the first ones', () => {
    expect(chooseCells(avail, ['c', 'zz'], null, 8)).toEqual(['c']);
    expect(chooseCells(avail, null, ['d', 'a'], 8)).toEqual(['d', 'a']);
    expect(chooseCells(avail, [], null, 2)).toEqual(['a', 'b']);
  });
  it('falls back when the choice names no present cell', () => {
    expect(chooseCells(avail, ['zz'], null, 3)).toEqual(['a', 'b', 'c']);
  });
  it('never exceeds the cap', () => {
    const many = Array.from({ length: 40 }, (_, i) => `c${i}`);
    expect(chooseCells(many, many, null, 99)).toHaveLength(24);
  });
});

describe('scales', () => {
  it('rounds to a readable maximum', () => {
    expect(niceMax(87)).toBe(100);
    expect(niceMax(430)).toBe(500);
    expect(niceMax(0)).toBe(1);
  });
  it('shares one domain across lanes, or fits each cell', () => {
    const bins = parseStrandRows(
      { cell: ['a', 'b'], chrom: ['c', 'c'], start: [0, 0], end: [1, 1], w: [20, 400], c: [0, 0] },
      COLS,
      0.85,
    );
    expect(laneDomains(bins, ['a', 'b'], 'shared').get('a')).toEqual([-500, 500]);
    expect(laneDomains(bins, ['a', 'b'], 'per_cell').get('a')).toEqual([-20, 20]);
  });
});

describe('sv classes and cell filter', () => {
  const bins = parseStrandRows(
    {
      cell: ['a', 'a', 'b', 'b'],
      chrom: ['c', 'c', 'c', 'c'],
      start: [0, 1, 2, 3],
      end: [1, 2, 3, 4],
      w: [1, 1, 1, 1],
      c: [1, 1, 1, 1],
      sv: ['inv_h1', 'inv_h1', 'del_hom', ''],
    } as Record<string, unknown[]>,
    { ...COLS, sv: 'sv' },
    0.85,
  );
  it('ranks classes by frequency inside the picked cells only', () => {
    expect(svClasses(bins, new Set(['a', 'b']))).toEqual(['inv_h1', 'del_hom']);
    expect(svClasses(bins, new Set(['b']))).toEqual(['del_hom']);
  });
  it('keeps the bins of the picked cells', () => {
    expect(binsOfCells(bins, ['b'])).toHaveLength(2);
  });
});
