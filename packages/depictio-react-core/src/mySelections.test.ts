import { describe, expect, it } from 'vitest';

import { deriveAnnotationGroups } from './annotationGroups';
import {
  assignLabel,
  convertLegacyGroups,
  describeConversion,
  describeMoves,
  editColumn,
  MY_SELECTIONS,
  removeLabel,
  renameLabel,
  saveSelectionAsLabel,
  undoConflicts,
} from './mySelections';
import { labelGroupKey, type SelectionGroup } from './selectionGroups';
import type { AnnotationColumn, DashboardAnnotations } from './sessionAnnotations';

const TARGET = { dcId: 'dc1', keyColumn: 'sample' };

const column = (values: Record<string, string>, name = MY_SELECTIONS, id = 'm1'): AnnotationColumn => ({
  id,
  name,
  dcId: 'dc1',
  keyColumn: 'sample',
  values,
});

const annotations = (columns: AnnotationColumn[], active: string | null = null): DashboardAnnotations => ({
  version: 2,
  columns,
  activeColumnId: active,
});

const legacy = (
  name: string,
  values: string[],
  extra: Partial<SelectionGroup> = {},
): SelectionGroup => ({
  id: `grp-${name}`,
  name,
  color: `#${name}`,
  dcId: 'dc1',
  columnName: 'sample',
  values,
  createdAt: 1,
  filterActive: false,
  ...extra,
});

describe('move messages', () => {
  it('says how many values moved from which group', () => {
    const { column: next, moved, emptied } = assignLabel(column({ S1: 'Group 1', S2: 'Group 1', S3: 'Group 1', S4: 'Group 1' }), ['S1', 'S2', 'S3'], 'Group 2');
    expect(describeMoves(moved, emptied)).toBe('3 values moved from Group 1.');
    expect(describeMoves(moved, emptied, 'variety')).toBe('3 variety values moved from Group 1.');
    expect(next.values).toMatchObject({ S1: 'Group 2', S4: 'Group 1' });
  });

  it('uses the singular for one value and names several sources', () => {
    expect(describeMoves([{ from: 'A', count: 1 }])).toBe('1 value moved from A.');
    expect(
      describeMoves([
        { from: 'Group 1', count: 3 },
        { from: 'Group 2', count: 2 },
      ]),
    ).toBe('3 values moved from Group 1, 2 from Group 2.');
  });

  it('says when a move empties a group, and says nothing when nothing moved', () => {
    const { moved, emptied } = assignLabel(column({ S1: 'A' }), ['S1'], 'B');
    expect(emptied).toEqual(['A']);
    expect(describeMoves(moved, emptied)).toBe('1 value moved from A. A is empty now, so it is gone.');
    expect(describeMoves([])).toBeNull();
    expect(assignLabel(column({ S1: 'A' }), ['S1'], 'A').moved).toEqual([]);
  });
});

describe('saveSelectionAsLabel', () => {
  const save = (over: Partial<Parameters<typeof saveSelectionAsLabel>[0]> = {}) =>
    saveSelectionAsLabel({
      own: null,
      shared: [],
      canShare: false,
      target: TARGET,
      keys: ['S1', 'S2'],
      name: 'Group 1',
      ...over,
    });

  it('creates "My selections", labels the keys and makes it the active source', () => {
    const r = save();
    expect(r.ok).toBe(true);
    if (!r.ok) return;
    expect(r.created).toBe(true);
    expect(r.own.columns).toHaveLength(1);
    expect(r.own.columns[0]).toMatchObject({ name: MY_SELECTIONS, dcId: 'dc1', keyColumn: 'sample', values: { S1: 'Group 1', S2: 'Group 1' } });
    expect(r.own.activeColumnId).toBe(r.columnId);
    expect(r.message).toBeNull();
  });

  it('moves keys of an earlier group and says so', () => {
    const first = save();
    if (!first.ok) throw new Error('first');
    const r = save({ own: first.own, keys: ['S2', 'S3'], name: 'Group 2' });
    expect(r.ok && r.message).toBe('1 sample value moved from Group 1.');
    expect(r.ok && r.own.columns[0].values).toEqual({ S1: 'Group 1', S2: 'Group 2', S3: 'Group 2' });
    expect(r.ok && r.created).toBe(false);
  });

  it('makes a duplicate group name unique instead of merging the two', () => {
    const first = save();
    if (!first.ok) throw new Error('first');
    const r = save({ own: first.own, keys: ['S5'], name: 'Group 1' });
    expect(r.ok && r.label).toBe('Group 1 2');
  });

  it('reports a switch when another grouping source was active', () => {
    const own = annotations([column({}, 'response', 'r1'), column({ S9: 'x' }, 'batch', 'b1')], 'b1');
    const r = save({ own });
    expect(r.ok && r.switched).toBe(true);
    expect(r.ok && r.own.activeColumnId).not.toBe('b1');
    // The other column is untouched and stays in the picker.
    expect(r.ok && r.own.columns.find((c) => c.id === 'b1')?.values).toEqual({ S9: 'x' });
  });

  it('refuses past the 24 groups the charts show, in the budget wording', () => {
    const full = column(Object.fromEntries(Array.from({ length: 24 }, (_, i) => [`T${i}`, `L${i}`])));
    const r = save({ own: annotations([full]) });
    expect(r.ok).toBe(false);
    expect(!r.ok && r.reason).toMatch(/at most 24 groups/);
  });

  it('writes to the shared column when the reader may change it', () => {
    const shared = [column({ S9: 'x' }, MY_SELECTIONS, 'sh1')];
    const r = save({ shared, canShare: true });
    expect(r.ok && r.shared?.[0].values).toEqual({ S9: 'x', S1: 'Group 1', S2: 'Group 1' });
    expect(r.ok && r.own.columns).toHaveLength(0);
    expect(r.ok && r.own.activeColumnId).toBe('sh1');
  });

  it('keeps a shared column the reader cannot edit untouched and uses a column of their own', () => {
    const shared = [column({ S9: 'x' }, MY_SELECTIONS, 'sh1')];
    const r = save({ shared, canShare: false });
    expect(r.ok && r.shared).toBeNull();
    expect(r.ok && r.own.columns[0].name).toBe(`${MY_SELECTIONS} (sample)`);
  });

  it('gives a selection on another table or key a column of its own', () => {
    const first = save();
    if (!first.ok) throw new Error('first');
    const r = save({ own: first.own, target: { dcId: 'dc2', keyColumn: 'id' } });
    expect(r.ok && r.own.columns.map((c) => c.name)).toEqual([MY_SELECTIONS, `${MY_SELECTIONS} (id)`]);
  });

  it('keeps a column in this browser when the account cannot hold that table', () => {
    const r = save({ accountEligible: () => false, canShare: true, shared: [column({}, MY_SELECTIONS, 'sh1')] });
    expect(r.ok && r.own.columns[0].local).toBe(true);
    expect(r.ok && r.shared).toBeNull();
  });

  it('refuses an empty selection or a blank name', () => {
    expect(save({ keys: [] }).ok).toBe(false);
    expect(save({ name: '  ' }).ok).toBe(false);
  });
});

describe('one grouping source at a time', () => {
  it('draws only the active column, whichever source it is', () => {
    const saved = saveSelectionAsLabel({
      own: annotations([column({ S5: 'yes', S6: 'no' }, 'response', 'r1')], 'r1'),
      shared: [],
      canShare: false,
      target: TARGET,
      keys: ['S1', 'S2'],
      name: 'Group 1',
    });
    if (!saved.ok) throw new Error('save');
    expect(deriveAnnotationGroups(saved.own, []).map((g) => g.name)).toEqual(['Group 1']);
    const back = { ...saved.own, activeColumnId: 'r1' };
    expect(deriveAnnotationGroups(back, []).map((g) => g.name)).toEqual(['no', 'yes']);
  });
});

describe('editing a label column in place', () => {
  const own = annotations([column({ S1: 'A', S2: 'B' })]);
  it('renames a label and keeps its keys', () => {
    const r = renameLabel(own.columns[0], 'A', 'Alpha');
    expect(r?.column.values).toEqual({ S1: 'Alpha', S2: 'B' });
  });
  it('renames to a free name when it collides', () => {
    expect(renameLabel(own.columns[0], 'A', 'B')?.label).toBe('B 2');
    expect(renameLabel(own.columns[0], 'A', ' ')).toBeNull();
  });
  it('removes a label from its keys', () => {
    expect(removeLabel(own.columns[0], 'A').values).toEqual({ S2: 'B' });
  });
  it('edits the shared column only when allowed', () => {
    const shared = [column({ S1: 'A' }, MY_SELECTIONS, 'sh1')];
    expect(editColumn(null, shared, false, 'sh1', (c) => c)).toBeNull();
    expect(editColumn(null, shared, true, 'sh1', (c) => removeLabel(c, 'A'))?.shared?.[0].values).toEqual({});
    expect(editColumn(own, [], false, 'm1', (c) => removeLabel(c, 'A'))?.own.columns[0].values).toEqual({ S2: 'B' });
  });
});

describe('convertLegacyGroups', () => {
  it('turns the groups into labels of one "My selections" column, keeping their look', () => {
    const r = convertLegacyGroups(null, [
      legacy('Group 1', ['S1', 'S2'], { filterActive: true }),
      legacy('Group 2', ['S3']),
    ]);
    expect(r).not.toBeNull();
    if (!r) return;
    expect(r.own.columns).toHaveLength(1);
    const col = r.own.columns[0];
    expect(col).toMatchObject({ name: MY_SELECTIONS, dcId: 'dc1', keyColumn: 'sample' });
    expect(col.values).toEqual({ S1: 'Group 1', S2: 'Group 1', S3: 'Group 2' });
    expect(r.own.activeColumnId).toBe(col.id);
    expect(r.converted).toBe(2);
    expect(r.conflicts).toEqual([]);
    expect(r.styles[labelGroupKey(col.id, 'Group 1')]).toMatchObject({ color: '#Group 1', filterActive: true });
  });

  it('gives each table and key its own column, the first being "My selections"', () => {
    const r = convertLegacyGroups(null, [
      legacy('A', ['S1']),
      legacy('B', ['g1'], { dcId: 'dc2', columnName: 'gene' }),
      legacy('C', ['S2']),
    ]);
    expect(r?.own.columns.map((c) => [c.name, c.dcId, c.keyColumn, c.values])).toEqual([
      [MY_SELECTIONS, 'dc1', 'sample', { S1: 'A', S2: 'C' }],
      [`${MY_SELECTIONS} (gene)`, 'dc2', 'gene', { g1: 'B' }],
    ]);
  });

  it('does not take the name of a label column the reader already has', () => {
    const r = convertLegacyGroups(annotations([column({ X: 'y' }, MY_SELECTIONS, 'old')]), [
      legacy('A', ['S1'], { dcId: 'dc2', columnName: 'gene' }),
    ]);
    expect(r?.own.columns.map((c) => c.name)).toEqual([MY_SELECTIONS, `${MY_SELECTIONS} (gene)`]);
  });

  it('keeps a group of a table the account cannot hold in this browser, as it was', () => {
    const r = convertLegacyGroups(null, [legacy('A', ['S1'])], { accountEligible: () => false });
    expect(r?.own.columns[0].local).toBe(true);
  });

  it('resolves overlaps to the first group and reports them once, with an undo', () => {
    const r = convertLegacyGroups(null, [
      legacy('A', ['S1', 'S2', 'S3']),
      legacy('B', ['S2', 'S3', 'S4']),
    ]);
    if (!r) throw new Error('conversion');
    const col = r.own.columns[0];
    expect(col.values).toEqual({ S1: 'A', S2: 'A', S3: 'A', S4: 'B' });
    expect(r.conflicts).toEqual([{ columnId: col.id, kept: 'A', lost: 'B', keys: ['S2', 'S3'] }]);
    expect(describeConversion(r)).toMatch(/2 values were in two groups/);
    const undone = undoConflicts(r.own, r.conflicts);
    expect(undone.columns[0].values).toEqual({ S1: 'A', S2: 'B', S3: 'B', S4: 'B' });
  });

  it('leaves a key relabelled since alone when undoing', () => {
    const r = convertLegacyGroups(null, [legacy('A', ['S1', 'S2']), legacy('B', ['S1', 'S2'])]);
    if (!r) throw new Error('conversion');
    const edited = { ...r.own, columns: [{ ...r.own.columns[0], values: { ...r.own.columns[0].values, S1: 'Mine' } }] };
    expect(undoConflicts(edited, r.conflicts).columns[0].values).toEqual({ S1: 'Mine', S2: 'B' });
  });

  it('reports a group with no table or no values instead of dropping it silently', () => {
    const r = convertLegacyGroups(null, [
      legacy('Lost', ['S1'], { dcId: undefined }),
      legacy('Empty', []),
      legacy('Kept', ['S2']),
    ]);
    expect(r?.converted).toBe(1);
    // Only the converted group is handed back for adoption: the others stay legacy.
    expect(r?.convertedIds).toEqual(['grp-Kept']);
    expect(r?.skipped.map((s) => s.name)).toEqual(['Lost', 'Empty']);
    expect(describeConversion(r!)).toMatch(/Not converted: Lost \(it was made on no table\)/);
  });

  it('is idempotent: converting again changes nothing more', () => {
    const groups = [legacy('A', ['S1', 'S2']), legacy('B', ['S2', 'S3'])];
    const first = convertLegacyGroups(null, groups);
    if (!first) throw new Error('first');
    // No groups left to convert: nothing happens.
    expect(convertLegacyGroups(first.own, [])).toBeNull();
    // Even with the same groups handed in again, labels already there are not rewritten.
    const again = convertLegacyGroups(first.own, [groups[0]]);
    expect(again?.own.columns).toEqual(first.own.columns);
    expect(again?.conflicts).toEqual([]);
  });

  it('is idempotent after a conflict: a group that lost keys to an earlier one is already there', () => {
    const groups = [legacy('A', ['S1', 'S2', 'S3']), legacy('B', ['S2', 'S3', 'S4'])];
    const first = convertLegacyGroups(null, groups);
    if (!first) throw new Error('first');
    const again = convertLegacyGroups(first.own, groups);
    expect(again?.own.columns).toEqual(first.own.columns);
    expect(again?.conflicts).toEqual([]);
    expect(again?.converted).toBe(2);
    expect(again?.convertedIds).toEqual(['grp-A', 'grp-B']);
  });

  it('counts nothing for a group wholly inside an earlier one, but keeps its style for the undo', () => {
    const r = convertLegacyGroups(null, [
      legacy('A', ['S1', 'S2'], { color: '#111111' }),
      legacy('B', ['S1', 'S2'], { color: '#222222' }),
    ]);
    if (!r) throw new Error('conversion');
    const id = r.own.columns[0].id;
    expect(r.converted).toBe(1);
    expect(r.convertedIds).toEqual(['grp-A', 'grp-B']);
    expect(r.conflicts).toHaveLength(1);
    // B never exists as a label here, yet its look is kept: the undo revives it.
    expect(r.styles[labelGroupKey(id, 'A')]?.color).toBe('#111111');
    expect(r.styles[labelGroupKey(id, 'B')]?.color).toBe('#222222');
    const undone = undoConflicts(r.own, r.conflicts);
    expect(undone.columns[0].values).toEqual({ S1: 'B', S2: 'B' });
  });

  it('keeps the label column the reader had when nothing converts', () => {
    const own = annotations([column({}, 'response', 'r1')], 'r1');
    const r = convertLegacyGroups(own, [legacy('Lost', ['S1'], { dcId: undefined })]);
    expect(r?.own.activeColumnId).toBe('r1');
    expect(r?.converted).toBe(0);
  });
});
