import { describe, expect, it } from 'vitest';

import type { GroupReachSnapshot, ReachTile } from '../../groupReach';
import {
  canResetAnalysis,
  figureDisplayMode,
  figureDisplayValue,
  colourByView,
  countGroupRows,
  describeGroupSize,
  formatShare,
  groupShares,
  cardsCopy,
  panelBlocks,
  summarizeReach,
  summarizeSource,
} from './groupingPanelModel';

const tile = (id: string, applied: boolean, over: Partial<ReachTile> = {}): ReachTile => ({
  id,
  title: id,
  noun: 'figure',
  mode: 'colours',
  applied,
  ...over,
});
const snapshot = (tiles: ReachTile[]): GroupReachSnapshot => ({
  reported: tiles.length,
  applied: tiles.filter((t) => t.applied).length,
  tiles,
});

describe('summarizeSource', () => {
  it('names My selections and an annotation column apart', () => {
    expect(summarizeSource({ name: 'My selections', scope: 'account' }, false)).toMatchObject({
      badge: 'My selections',
      kind: 'mine',
      sharing: 'private',
      sharingLabel: 'Private to you',
    });
    expect(summarizeSource({ name: 'response', scope: 'browser' }, false)).toMatchObject({
      badge: 'Annotation: response',
      kind: 'annotation',
      sharingLabel: 'Private, this browser',
    });
  });

  it('says a shared source is shared, and that a page-only one dies with the page', () => {
    expect(summarizeSource({ name: 'My selections (id)', scope: 'shared' }, false)).toMatchObject({
      badge: 'My selections',
      sharing: 'shared',
      sharingLabel: 'Shared',
    });
    const page = summarizeSource({ name: 'response', scope: 'browser' }, true);
    expect(page.sharing).toBe('page');
    expect(page.persistence).toContain('until this page closes');
  });

  it('always says switching deletes nothing, and opens with a prompt when there is no source', () => {
    expect(summarizeSource({ name: 'x', scope: 'account' }, false).explanation).toContain('nothing is deleted');
    const none = summarizeSource(undefined, false);
    expect(none).toMatchObject({ kind: 'none', sharing: null });
    expect(none.persistence).toContain('temporary view');
  });
});

describe('groupShares', () => {
  it('splits the keys by group, and survives an empty list', () => {
    expect(groupShares([1, 1, 2])).toEqual([0.25, 0.25, 0.5]);
    expect(groupShares([])).toEqual([]);
    expect(groupShares([0, 0])).toEqual([0, 0]);
  });
  it('formats a small share as <1% rather than 0%', () => {
    expect(formatShare(0.5)).toBe('50%');
    expect(formatShare(0.004)).toBe('<1%');
    expect(formatShare(0)).toBe('0%');
  });
});

describe('summarizeReach', () => {
  it('says nothing when groups are not asked for', () => {
    expect(summarizeReach(snapshot([tile('a', true)]), false)).toEqual({
      line: null,
      reached: [],
      missed: [],
      warning: null,
      pending: false,
    });
    expect(summarizeReach(snapshot([]), true).warning).toBeNull();
  });

  it('counts the tiles that drew the groups, by how and what they are', () => {
    const reach = snapshot([
      tile('a', true),
      tile('b', true),
      tile('c', true, { noun: 'table', mode: 'bands' }),
      tile('d', false),
    ]);
    const s = summarizeReach(reach, true);
    expect(s.line).toBe('Colours 2 figures, Bands 1 table');
    expect(s.reached.map((t) => t.id)).toEqual(['a', 'b', 'c']);
    expect(s.missed.map((t) => t.id)).toEqual(['d']);
    expect(s.warning).toBeNull();
  });

  it('warns only when every tile that answered said no, so figures that recolour never trigger it', () => {
    expect(summarizeReach(snapshot([tile('a', false), tile('b', false)]), true).warning).toMatch(
      /No figure or table has drawn these groups/,
    );
    // One tile drew them: the "none" sentence must not appear.
    expect(summarizeReach(snapshot([tile('a', false), tile('b', true)]), true).warning).toBeNull();
  });
});

describe('summarizeSource summary line', () => {
  it('is one short line with the rest kept for the tooltip', () => {
    const mine = summarizeSource({ name: 'My selections', scope: 'browser' }, false);
    expect(mine.summary).toBe('Switching keeps every set. Labels stay in this browser.');
    expect(mine.persistence).toContain('Temporary view');
    expect(summarizeSource({ name: 'x', scope: 'shared' }, false).summary).toContain('shared');
    expect(summarizeSource({ name: 'x', scope: 'browser' }, true).summary).toContain('page closes');
  });
});

describe('group size', () => {
  const rows = [
    ...Array.from({ length: 50 }, () => ({ variety: 'Setosa' })),
    ...Array.from({ length: 50 }, () => ({ variety: 'Virginica' })),
    ...Array.from({ length: 50 }, () => ({ variety: 'Versicolor' })),
  ];
  it('counts the rows a group covers, not its keys', () => {
    const counts = countGroupRows(rows, 'variety', [
      { id: 'a', values: ['Setosa'] },
      { id: 'b', values: ['Virginica', 'Versicolor'] },
      { id: 'c', values: ['none'] },
    ]);
    expect(counts).toEqual({ a: 50, b: 100, c: 0 });
  });
  it('says rows and keys, with the share of the table', () => {
    const size = describeGroupSize({ keys: 1, keyColumn: 'variety', rows: 50, totalRows: 150, keysInAllGroups: 2 });
    expect(size.text).toBe('50 rows \u00b7 1 variety');
    expect(size.share).toBeCloseTo(1 / 3);
    expect(size.basis).toBe('rows');
    expect(describeGroupSize({ keys: 2, keyColumn: 'variety', rows: 100, totalRows: 150, keysInAllGroups: 3 }).text).toBe(
      '100 rows \u00b7 2 variety values',
    );
  });
  it('falls back to keys, and says values, when rows are unknown', () => {
    const size = describeGroupSize({ keys: 1, keyColumn: 'variety', rows: null, totalRows: null, keysInAllGroups: 2 });
    expect(size).toEqual({ text: '1 value', share: 0.5, basis: 'values' });
  });
});

describe('summarizeReach waiting and column', () => {
  it('stops saying "checking" once the wait is over', () => {
    const none = { reported: 0, applied: 0, tiles: [] };
    const s = summarizeReach(none, true, { waited: true });
    expect(s.pending).toBe(false);
    expect(s.warning).toBe('Reaches no figure on this tab.');
    expect(summarizeReach(none, false, { waited: true }).warning).toBeNull();
  });

  it('words the warning for a column, not for groups', () => {
    const s = summarizeReach(snapshot([tile('a', false)]), true, { subject: 'column' });
    expect(s.warning).toMatch(/drawn this column/);
  });
});

describe('summarizeReach pending', () => {
  it('is pending, not empty, while no tile has answered', () => {
    expect(summarizeReach({ reported: 0, applied: 0, tiles: [] }, true)).toMatchObject({ pending: true, line: null });
    expect(summarizeReach({ reported: 0, applied: 0, tiles: [] }, false).pending).toBe(false);
    expect(summarizeReach(snapshot([tile('a', true)]), true).pending).toBe(false);
  });
});

describe('colourByView', () => {
  const none = { kind: 'none' } as const;
  it('follows colorBy, and holds a pending segment only while colorBy is none', () => {
    expect(colourByView(none, null)).toBe('none');
    expect(colourByView(none, 'groups')).toBe('groups');
    expect(colourByView(none, 'column')).toBe('column');
    expect(colourByView({ kind: 'groups' }, 'column')).toBe('groups');
    expect(colourByView({ kind: 'column', columnName: 'species' }, null)).toBe('column');
  });
});

describe('figure display', () => {
  it('maps the stored display mode to Overlay / Split and back', () => {
    expect(figureDisplayValue('color')).toBe('overlay');
    expect(figureDisplayValue('facet')).toBe('split');
    expect(figureDisplayMode('overlay')).toBe('color');
    expect(figureDisplayMode('split')).toBe('facet');
  });
});

describe('panelBlocks', () => {
  it('shows the source, the figures and the cards under Groups', () => {
    expect(panelBlocks('groups', { columnChosen: false, compareInCards: true })).toEqual({
      groups: true,
      columnPicker: false,
      columnValues: false,
      noneHint: false,
      figures: true,
      showOther: true,
      cards: true,
      cardsNeedColumn: false,
      showOverall: true,
    });
  });
  it('offers "Show overall" only while the cards break down', () => {
    expect(panelBlocks('groups', { columnChosen: false, compareInCards: false })).toMatchObject({
      cards: true,
      showOverall: false,
    });
  });
  it('shows the picker and a waiting Cards section until a column is chosen, then the values', () => {
    const picking = panelBlocks('column', { columnChosen: false, compareInCards: true });
    expect(picking).toMatchObject({
      columnPicker: true,
      columnValues: false,
      groups: false,
      showOther: false,
      cards: true,
      cardsNeedColumn: true,
      showOverall: false,
    });
    const chosen = panelBlocks('column', { columnChosen: true, compareInCards: true });
    expect(chosen).toMatchObject({
      columnValues: true,
      figures: true,
      groups: false,
      showOther: false,
      cards: true,
      cardsNeedColumn: false,
      showOverall: true,
    });
  });
  it('offers "Show overall" under Column only while the cards break down', () => {
    expect(panelBlocks('column', { columnChosen: true, compareInCards: false })).toMatchObject({
      cards: true,
      showOverall: false,
    });
  });
  it('shows nothing but a hint under None', () => {
    expect(panelBlocks('none', { columnChosen: false, compareInCards: true })).toEqual({
      groups: false,
      columnPicker: false,
      columnValues: false,
      noneHint: true,
      figures: false,
      showOther: false,
      cards: false,
      cardsNeedColumn: false,
      showOverall: false,
    });
  });
});

describe('cardsCopy', () => {
  it('says group under Groups and value under Column', () => {
    expect(cardsCopy('groups').label).toBe('Break cards down by group');
    expect(cardsCopy('column').label).toBe('Break cards down by value');
    expect(cardsCopy('column').description).toContain('per value');
    expect(cardsCopy('groups').description).toContain('per group');
  });
});

describe('canResetAnalysis', () => {
  const base = {
    colorBy: { kind: 'none' } as const,
    compareInCards: true,
    displayMode: 'color' as const,
    showOther: true,
    showOverall: true,
    hasSource: false,
  };
  it('is off at the defaults, on when anything differs', () => {
    expect(canResetAnalysis(base)).toBe(false);
    expect(canResetAnalysis({ ...base, colorBy: { kind: 'groups' } })).toBe(true);
    expect(canResetAnalysis({ ...base, hasSource: true })).toBe(true);
    expect(canResetAnalysis({ ...base, showOther: false })).toBe(true);
    expect(canResetAnalysis({ ...base, displayMode: 'facet' })).toBe(true);
    expect(canResetAnalysis({ ...base, compareInCards: false })).toBe(true);
  });
});
