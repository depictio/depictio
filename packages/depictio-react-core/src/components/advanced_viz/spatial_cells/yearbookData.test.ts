import { describe, expect, it } from 'vitest';

import {
  categoryTruncated,
  compareSections,
  deriveFacets,
  facetsSignature,
  brushSelection,
  isGuardSafe,
  MAX_CATEGORY_VALUES,
  rowsToObjects,
  sortedByRank,
  withShuffleRank,
} from './yearbookData';

const rows = {
  id: ['a', 'b', 'c', 'd', 'e'],
  x: [10, 12, 100, 104, 50],
  y: [5, 9, 40, 48, 20],
  sec: [10, 10, 2, 2, 1],
  kind: ['t', 't', 'u', 't', 't'],
};
const fields = { x: 'x', y: 'y', section: 'sec', categories: ['kind'] };

describe('deriveFacets embedding', () => {
  const emb = { ...rows, ex: [0, 10, -5, 5, 2], ey: [1, 1, 3, 3, 2] };
  it('reads a padded extent', () => {
    const f = deriveFacets(emb, { ...fields, embeddingX: 'ex', embeddingY: 'ey' });
    expect(f.embedding!.x[0]).toBeLessThan(-5);
    expect(f.embedding!.x[1]).toBeGreaterThan(10);
    expect(f.embedding!.y[0]).toBeLessThan(1);
  });
  it('has none without the columns', () => {
    expect(deriveFacets(rows, fields).embedding).toBeNull();
    expect(deriveFacets(rows, { ...fields, embeddingX: 'nope', embeddingY: 'nada' }).embedding).toBeNull();
  });
  it('picks columns from the gallery aspect', () => {
    const wide = deriveFacets(rows, fields, null, 4);
    const tall = deriveFacets(rows, fields, null, 0.3);
    expect(wide.galleryColumns).toBeGreaterThanOrEqual(tall.galleryColumns);
  });
});

describe('deriveFacets', () => {
  const f = deriveFacets(rows, fields);

  it('orders sections numerically', () => {
    expect(f.sections).toEqual(['1', '2', '10']);
    expect(['10', '2', '1'].sort(compareSections)).toEqual(['1', '2', '10']);
  });

  it('centres each section in its tile', () => {
    expect(f.origins).toEqual([
      [50, 20],
      [102, 44],
      [11, 7],
    ]);
  });

  it('sizes tiles by the largest section, padded', () => {
    expect(f.tile.width).toBeCloseTo(4 * 1.04);
    expect(f.tile.height).toBeCloseTo(8 * 1.04);
  });

  it('lists category values by frequency', () => {
    expect(f.categories.kind).toEqual(['t', 'u']);
  });

  it('defaults the gallery columns and honours a choice', () => {
    expect(f.galleryColumns).toBe(3);
    expect(deriveFacets(rows, fields, 2).galleryColumns).toBe(2);
    expect(deriveFacets(rows, fields, 99).galleryColumns).toBe(3);
  });

  it('puts a table without sections in one tile', () => {
    const one = deriveFacets(rows, { ...fields, section: '' });
    expect(one.sections).toEqual(['']);
    expect(one.origins).toEqual([[57, 26.5]]);
  });

  it('survives an empty extent', () => {
    const one = deriveFacets({ x: [1], y: [1], s: ['a'] }, { x: 'x', y: 'y', section: 's', categories: [] });
    expect(one.tile.width).toBeGreaterThan(0);
  });

  it('has a stable signature', () => {
    expect(facetsSignature(f)).toBe(facetsSignature(deriveFacets(rows, fields)));
    expect(facetsSignature(f)).not.toBe(facetsSignature(deriveFacets(rows, fields, 2)));
  });

  it('flags truncated category lists', () => {
    const many = { c: Array.from({ length: MAX_CATEGORY_VALUES + 5 }, (_, i) => `v${i}`) };
    expect(categoryTruncated(many, 'c')).toBe(true);
    expect(categoryTruncated(rows, 'kind')).toBe(false);
  });
});

describe('withShuffleRank', () => {
  it('adds a deterministic permutation', () => {
    const a = withShuffleRank(rows, 'r');
    const b = withShuffleRank(rows, 'r');
    expect(a.r).toEqual(b.r);
    expect([...(a.r as number[])].sort((p, q) => p - q)).toEqual([0, 1, 2, 3, 4]);
  });

  it('keeps a rank column the table has', () => {
    const own = { ...rows, r: [4, 3, 2, 1, 0] };
    expect(withShuffleRank(own, 'r')).toBe(own);
  });
});

describe('rowsToObjects / sortedByRank', () => {
  it('turns columns into rows', () => {
    expect(rowsToObjects({ a: [1, 2], b: ['x', 'y'] })).toEqual([
      { a: 1, b: 'x' },
      { a: 2, b: 'y' },
    ]);
  });

  it('orders every column by the rank column', () => {
    expect(sortedByRank({ r: [2, 0, 1], v: ['c', 'a', 'b'] }, 'r')).toEqual({ r: [0, 1, 2], v: ['a', 'b', 'c'] });
    const noRank = { v: [1] };
    expect(sortedByRank(noRank, 'r')).toBe(noRank);
  });
});

describe('brushSelection', () => {
  const base = {
    fields: { x: 'sx', y: 'sy', section: 'sec', embeddingX: 'ux', embeddingY: 'uy' },
    sections: ['1', '2'],
    origins: [
      [100, 200],
      [300, 400],
    ] as Array<[number, number]>,
    geometry: { pitch: 10, pitchY: 12, tileHeight: 10, columns: 2 },
    sectionIsNumeric: true,
    tissue: null,
    expression: null,
  };

  it('is nothing without a brush', () => {
    expect(brushSelection(base)).toBeNull();
  });

  it('turns an embedding brush into a range and an expression', () => {
    const sel = brushSelection({ ...base, expression: { x: [1, 2], y: [3, 4] } });
    expect(sel).toEqual({
      column: 'ux',
      range: [1, 2],
      expr: "col('ux').is_between(1, 2) & col('uy').is_between(3, 4)",
      sections: [],
    });
  });

  it('maps a tissue brush back to the spatial box of the section it sits on', () => {
    // Slot 1 (column 1, row 0): gallery x 10-20, centre 15; y 0-10, centre 5.
    const sel = brushSelection({ ...base, tissue: { x: [11, 14], y: [2, 6] } });
    expect(sel?.sections).toEqual(['2']);
    expect(sel?.column).toBe('sx');
    expect(sel?.range).toEqual([296, 299]);
    expect(sel?.expr).toBe("(col('sec') == 2 & col('sx').is_between(296, 299) & col('sy').is_between(397, 401))");
  });

  it('ORs the sections a wide brush crosses and quotes text sections', () => {
    const sel = brushSelection({ ...base, sectionIsNumeric: false, tissue: { x: [4, 16], y: [1, 3] } });
    expect(sel?.sections).toEqual(['1', '2']);
    expect(sel?.expr).toContain("col('sec') == '1'");
    expect(sel?.expr).toContain(") | (");
  });

  it('ANDs the embedding brush onto a tissue brush', () => {
    const sel = brushSelection({
      ...base,
      tissue: { x: [11, 14], y: [2, 6] },
      expression: { x: [0, 1], y: [0, 1] },
    });
    expect(sel?.expr.startsWith("(col('ux').is_between(0, 1) & col('uy').is_between(0, 1)) & (")).toBe(true);
  });

  it('reaches no section when the brush is off every tile', () => {
    expect(brushSelection({ ...base, tissue: { x: [500, 600], y: [0, 5] } })).toBeNull();
  });

  it('refuses names the server guard would refuse', () => {
    expect(isGuardSafe('S 12')).toBe(true);
    expect(isGuardSafe("a'b")).toBe(false);
    expect(isGuardSafe('open')).toBe(false);
    expect(isGuardSafe('__x__')).toBe(false);
    expect(brushSelection({ ...base, sections: ['1', 'import'], tissue: { x: [4, 16], y: [1, 3] } })).toBeNull();
  });
});
