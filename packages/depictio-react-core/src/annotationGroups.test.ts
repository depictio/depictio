import { describe, expect, it } from 'vitest';

import {
  annotationColumnBudget,
  deriveAnnotationGroups,
  distinctLabels,
  sameGroups,
} from './annotationGroups';
import type { DashboardAnnotations } from './sessionAnnotations';
import { labelGroupKey, type LabelStyles, type SelectionGroup } from './selectionGroups';

const PALETTE = ['#a', '#b', '#c', '#d'];

const annotations = (values: Record<string, string>, active: string | null = 'c1'): DashboardAnnotations => ({
  version: 2,
  columns: [
    { id: 'c1', name: 'response', dcId: 'dc1', keyColumn: 'sample', values },
    { id: 'c2', name: 'batch', dcId: 'dc1', keyColumn: 'sample', values: { S1: 'b1', S2: 'b2' } },
  ],
  activeColumnId: active,
});

const lasso: SelectionGroup = {
  id: 'grp-1',
  name: 'Lasso',
  color: '#a',
  dcId: 'dc1',
  columnName: 'sample',
  values: ['S9'],
  createdAt: 1,
  filterActive: true,
};

describe('deriveAnnotationGroups', () => {
  it('keys groups on the compared column own table and key', () => {
    const a: DashboardAnnotations = {
      version: 2,
      columns: [{ id: 'm', name: 'site', dcId: 'dc2', keyColumn: 'sample_id', values: { A: 'x' } }],
      activeColumnId: 'm',
    };
    expect(deriveAnnotationGroups(a, [], PALETTE, 1)[0]).toMatchObject({ dcId: 'dc2', columnName: 'sample_id' });
  });

  it('makes one group per distinct label, keyed on the key column', () => {
    const out = deriveAnnotationGroups(annotations({ S1: 'yes', S2: 'no', S3: 'yes' }), [], PALETTE, 5);
    expect(out.map((g) => [g.name, g.values, g.columnName, g.dcId])).toEqual([
      ['no', ['S2'], 'sample', 'dc1'],
      ['yes', ['S1', 'S3'], 'sample', 'dc1'],
    ]);
    expect(out.every((g) => g.annotationColumnId === 'c1' && !g.filterActive)).toBe(true);
  });

  it('derives only the active column: no second list of hand-made groups', () => {
    const out = deriveAnnotationGroups(annotations({ S1: 'yes' }), [lasso], PALETTE, 5);
    expect(out.map((g) => g.name)).toEqual(['yes']);
    expect(out.every((g) => g.annotationColumnId === 'c1')).toBe(true);
  });

  it('keeps a label colour and filter toggle across recomputation', () => {
    const first = deriveAnnotationGroups(annotations({ S1: 'yes', S2: 'no' }), [], PALETTE, 5);
    const toggled = first.map((g) => (g.name === 'yes' ? { ...g, filterActive: true, color: '#d' } : g));
    const next = deriveAnnotationGroups(annotations({ S1: 'yes', S2: 'yes', S3: 'maybe' }), toggled, PALETTE, 9);
    const yes = next.find((g) => g.name === 'yes')!;
    expect(yes).toMatchObject({ color: '#d', filterActive: true, values: ['S1', 'S2'], createdAt: 5 });
    expect(next.map((g) => g.name)).toEqual(['maybe', 'yes']);
  });

  it('replaces the groups of another annotation when the active one changes', () => {
    const first = deriveAnnotationGroups(annotations({ S1: 'yes' }), [], PALETTE);
    const out = deriveAnnotationGroups({ ...annotations({ S1: 'yes' }), activeColumnId: 'c2' }, first, PALETTE);
    expect(out.map((g) => g.name)).toEqual(['b1', 'b2']);
  });

  it('drops derived groups when nothing is active', () => {
    const first = deriveAnnotationGroups(annotations({ S1: 'yes' }), [], PALETTE);
    expect(deriveAnnotationGroups(annotations({ S1: 'yes' }, null), first)).toEqual([]);
    expect(deriveAnnotationGroups(null, first)).toEqual([]);
  });

  it('restores colours and filter toggles when a column is picked again', () => {
    const first = deriveAnnotationGroups(annotations({ S1: 'yes', S2: 'no' }), [], PALETTE, 5);
    const toggled = first.map((g) => (g.name === 'yes' ? { ...g, filterActive: true, color: '#d' } : g));
    const styles: LabelStyles = Object.fromEntries(
      toggled.map((g) => [
        labelGroupKey('c1', g.annotationLabel!),
        { color: g.color, filterActive: g.filterActive, createdAt: g.createdAt },
      ]),
    );
    // Switch to batch (nothing of c1 survives in the groups), then back.
    const other = deriveAnnotationGroups({ ...annotations({ S1: 'yes', S2: 'no' }), activeColumnId: 'c2' }, toggled, PALETTE, 6, new Set(), styles);
    expect(other.every((g) => g.annotationColumnId === 'c2')).toBe(true);
    const back = deriveAnnotationGroups(annotations({ S1: 'yes', S2: 'no' }), other, PALETTE, 7, new Set(), styles);
    expect(back.find((g) => g.name === 'yes')).toMatchObject({ color: '#d', filterActive: true, createdAt: 5 });
    expect(back.find((g) => g.name === 'no')).toMatchObject({ filterActive: false });
  });

  it('renames a label that collides with "Other"', () => {
    const out = deriveAnnotationGroups(annotations({ S1: 'Lasso', S2: 'Other' }), [], PALETTE);
    expect(out.map((g) => [g.name, g.annotationLabel])).toEqual([
      ['Lasso', 'Lasso'],
      ['Other 2', 'Other'],
    ]);
  });

  it('derives nothing past the server group cap', () => {
    const many = Object.fromEntries(Array.from({ length: 25 }, (_, i) => [`S${i}`, `L${i}`]));
    expect(deriveAnnotationGroups(annotations(many), [])).toEqual([]);
  });
});

describe('annotationColumnBudget', () => {
  const column = (n: number) => ({
    id: 'c1',
    name: 'r',
    dcId: 'dc1',
    keyColumn: 'sample',
    values: Object.fromEntries(Array.from({ length: n }, (_, i) => [`S${i}`, `L${i}`])),
  });
  it('counts the 24 groups the server keeps against the active column alone', () => {
    expect(annotationColumnBudget(column(24))).toEqual({ ok: true });
    const r = annotationColumnBudget(column(25));
    expect(r.ok === false && r.reason).toMatch(/at most 24 groups/);
  });
  it('refuses an empty column', () => {
    expect(annotationColumnBudget(column(0)).ok).toBe(false);
  });
});

describe('helpers', () => {
  it('sorts labels naturally', () => {
    expect(distinctLabels({ id: 'c', name: 'n', dcId: 'dc1', keyColumn: 'sample', values: { a: 'L10', b: 'L2', c: 'L2' } })).toEqual(['L2', 'L10']);
  });
  it('sameGroups compares content', () => {
    const a = deriveAnnotationGroups(annotations({ S1: 'yes' }), [], PALETTE, 1);
    const b = deriveAnnotationGroups(annotations({ S1: 'yes' }), a, PALETTE, 2);
    expect(sameGroups(a, b)).toBe(true);
    const c = deriveAnnotationGroups(annotations({ S1: 'yes', S2: 'yes' }), a, PALETTE, 2);
    expect(sameGroups(a, c)).toBe(false);
  });
});

describe('a label group removed with its × (#1476)', () => {
  it('is not derived back while hidden, and the other labels stay', () => {
    const hidden = new Set([labelGroupKey('c1', 'responder')]);
    const out = deriveAnnotationGroups(
      annotations({ S1: 'responder', S2: 'non', S3: 'responder' }),
      [],
      PALETTE,
      1,
      hidden,
    );
    expect(out.map((g) => g.name)).toEqual(['non']);
  });

  it('only hides that column\'s label', () => {
    const hidden = new Set([labelGroupKey('c2', 'responder')]);
    const out = deriveAnnotationGroups(annotations({ S1: 'responder', S2: 'non' }), [], PALETTE, 1, hidden);
    expect(out.map((g) => g.name).sort()).toEqual(['non', 'responder']);
  });
});
