import { describe, expect, it } from 'vitest';

import { cardBulkOptions, columnValueGroups } from './columnGroups';
import { MAX_SERVER_GROUPS } from './sessionAnnotations';
import type { GroupRenderDef } from './selectionGroups';

const species = {
  columnName: 'species',
  dcId: 'dc1',
  colorMap: { setosa: '#1f77b4', versicolor: '#ff7f0e', virginica: '#2ca02c' },
};

const many = (n: number) => ({
  columnName: 'id',
  colorMap: Object.fromEntries(Array.from({ length: n }, (_, i) => [`v${i}`, '#123456'])),
});

describe('columnValueGroups', () => {
  it('makes one group per value, in the colours the figures give them', () => {
    const r = columnValueGroups(species);
    expect(r).toEqual({
      ok: true,
      groups: [
        { name: 'setosa', column_name: 'species', values: ['setosa'], color: '#1f77b4', dc_id: 'dc1' },
        { name: 'versicolor', column_name: 'species', values: ['versicolor'], color: '#ff7f0e', dc_id: 'dc1' },
        { name: 'virginica', column_name: 'species', values: ['virginica'], color: '#2ca02c', dc_id: 'dc1' },
      ],
    });
  });

  it('waits, without refusing, while the values are not read', () => {
    for (const render of [undefined, { columnName: 'species' }, { columnName: 'species', colorMap: {} }]) {
      const r = columnValueGroups(render);
      expect(r.ok).toBe(false);
      expect(r.ok === false && r.pending).toBe(true);
    }
  });

  it('accepts exactly the server cap and refuses above it, saying why', () => {
    expect(columnValueGroups(many(MAX_SERVER_GROUPS)).ok).toBe(true);
    const r = columnValueGroups(many(MAX_SERVER_GROUPS + 1));
    expect(r.ok).toBe(false);
    if (!r.ok) {
      expect(r.pending).toBe(false);
      expect(r.reason).toContain(`(${MAX_SERVER_GROUPS + 1})`);
      expect(r.reason).toContain(`at most ${MAX_SERVER_GROUPS}`);
    }
  });

  it('keeps a value named Other, which the server would drop as the ungrouped label', () => {
    const r = columnValueGroups({ columnName: 'c', colorMap: { Other: '#111111', a: '#222222' } });
    expect(r.ok && r.groups.map((g) => g.name)).toEqual(['Other (value)', 'a']);
    expect(r.ok && r.groups[0].values).toEqual(['Other']);
  });

  it('clips long names to the server limit and keeps them distinct', () => {
    const long = 'x'.repeat(100);
    const r = columnValueGroups({ columnName: 'c', colorMap: { [long]: '#111111', [long + 'y']: '#222222' } });
    const names = r.ok ? r.groups.map((g) => g.name) : [];
    expect(names.every((n) => n.length <= 80)).toBe(true);
    expect(new Set(names).size).toBe(2);
  });

  it('leaves the colour to the server when it is not #rrggbb, and omits a missing collection', () => {
    const r = columnValueGroups({ columnName: 'c', colorMap: { a: 'var(--x)' } });
    expect(r.ok && r.groups[0]).toEqual({ name: 'a', column_name: 'c', values: ['a'], color: '' });
  });
});

describe('cardBulkOptions', () => {
  const groupOptions = {
    groups: [{ name: 'g', column_name: 'c', values: ['1'], color: '#000000' }] as GroupRenderDef[],
    compareGroups: true,
    showOther: true,
    showOverall: true,
  };
  const base = { compareInCards: true, showOverall: true, groupOptions, columnRender: species };

  it('passes the hook options through under Groups or None', () => {
    expect(cardBulkOptions({ ...base, colorBy: { kind: 'groups' } })).toBe(groupOptions);
    expect(cardBulkOptions({ ...base, colorBy: { kind: 'none' } })).toBe(groupOptions);
  });

  it('breaks cards down by the column values under Column', () => {
    const o = cardBulkOptions({ ...base, colorBy: { kind: 'column', columnName: 'species' } });
    expect(o?.compareGroups).toBe(true);
    expect(o?.showOverall).toBe(true);
    expect(o?.showOther).toBe(false);
    expect(o?.groups?.map((g) => g.name)).toEqual(['setosa', 'versicolor', 'virginica']);
  });

  it('follows the Overall switch and the cards switch under Column', () => {
    const colorBy = { kind: 'column', columnName: 'species' } as const;
    expect(cardBulkOptions({ ...base, colorBy, showOverall: false })?.showOverall).toBe(false);
    expect(cardBulkOptions({ ...base, colorBy, compareInCards: false })).toBeUndefined();
  });

  it('computes cards as one value when the column is over the cap or unread', () => {
    const colorBy = { kind: 'column', columnName: 'id' } as const;
    expect(cardBulkOptions({ ...base, colorBy, columnRender: many(MAX_SERVER_GROUPS + 1) })).toBeUndefined();
    expect(cardBulkOptions({ ...base, colorBy, columnRender: undefined })).toBeUndefined();
  });
});
