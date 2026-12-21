import { describe, expect, it } from 'vitest';

import { splitFigureByGroups } from './components/advanced_viz/groupSplit';
import {
  describeReach,
  getGroupReach,
  groupColouringOutcome,
  noTileReceivesGroups,
  reportGroupReach,
  subscribeGroupReach,
} from './groupReach';
import type { GroupRenderState } from './selectionGroups';

const counts = () => {
  const { reported, applied } = getGroupReach();
  return { reported, applied };
};

describe('groupReach', () => {
  it('pools what each tile reported, and forgets a tile that withdraws', () => {
    reportGroupReach('fig-1', false);
    reportGroupReach('viz-1', false);
    expect(counts()).toEqual({ reported: 2, applied: 0 });
    expect(noTileReceivesGroups(getGroupReach())).toBe(true);

    reportGroupReach('viz-1', true);
    expect(counts()).toEqual({ reported: 2, applied: 1 });
    expect(noTileReceivesGroups(getGroupReach())).toBe(false);

    reportGroupReach('fig-1', null);
    reportGroupReach('viz-1', null);
    expect(counts()).toEqual({ reported: 0, applied: 0 });
    expect(getGroupReach().tiles).toEqual([]);
  });

  it('says nothing until some tile has answered', () => {
    expect(noTileReceivesGroups({ reported: 0, applied: 0 })).toBe(false);
  });

  it('keeps the snapshot and stays quiet when nothing changed', () => {
    let calls = 0;
    const unsubscribe = subscribeGroupReach(() => {
      calls += 1;
    });
    reportGroupReach('fig-2', true);
    const before = getGroupReach();
    reportGroupReach('fig-2', true);
    reportGroupReach('never-reported', null);
    expect(getGroupReach()).toBe(before);
    expect(calls).toBe(1);
    reportGroupReach('fig-2', null);
    unsubscribe();
  });

  it('counts a component once, and as reached when any mount of it drew the groups', () => {
    // The grid's tile and its fullscreen copy: the copy is not given the groups.
    reportGroupReach('fig-3', true, { title: 'Scatter' }, 'grid');
    reportGroupReach('fig-3', false, { title: 'Scatter' }, 'fullscreen');
    expect(counts()).toEqual({ reported: 1, applied: 1 });
    expect(noTileReceivesGroups(getGroupReach())).toBe(false);

    // The copy leaving, or the other way round, does not erase the answer.
    reportGroupReach('fig-3', null, {}, 'fullscreen');
    expect(counts()).toEqual({ reported: 1, applied: 1 });
    reportGroupReach('fig-3', false, {}, 'fullscreen');
    reportGroupReach('fig-3', null, {}, 'grid');
    expect(counts()).toEqual({ reported: 1, applied: 0 });
    reportGroupReach('fig-3', null, {}, 'fullscreen');
    expect(counts()).toEqual({ reported: 0, applied: 0 });
  });

  it('lists what each tile is, so the panel can name the ones the groups reached', () => {
    reportGroupReach('a', true, { title: 'PCA', noun: 'figure', mode: 'colours' });
    reportGroupReach('b', true, { title: 'Box', noun: 'figure', mode: 'colours' });
    reportGroupReach('c', true, { title: 'General Stats', noun: 'table', mode: 'bands' });
    reportGroupReach('d', true, { title: 'Violin', noun: 'figure', mode: 'split' });
    reportGroupReach('e', false, { title: 'Heatmap', noun: 'figure' });
    const { tiles } = getGroupReach();
    expect(tiles.map((t) => [t.id, t.title, t.applied])).toEqual([
      ['a', 'PCA', true],
      ['b', 'Box', true],
      ['c', 'General Stats', true],
      ['d', 'Violin', true],
      ['e', 'Heatmap', false],
    ]);
    expect(describeReach(tiles)).toEqual(['Colours 2 figures', 'Splits 1 figure', 'Bands 1 table']);
    for (const id of 'abcde') reportGroupReach(id, null);
  });

  it('describes nothing when no tile drew the groups', () => {
    reportGroupReach('f', false, { title: 'Heatmap' });
    expect(describeReach(getGroupReach().tiles)).toEqual([]);
    reportGroupReach('f', null);
  });
});

describe('groupColouringOutcome', () => {
  /** Two points whose sample id sits at customdata slot 0. */
  const figure = () => ({
    data: [{ type: 'scatter', x: [1, 2], y: [1, 2], customdata: [['s1'], ['s2']] }],
    layout: {},
  });
  const groupsOf = (values: string[]): GroupRenderState => ({
    colorByGroup: true,
    groups: [{ name: 'Soil', column_name: 'sample_id', values, color: 'soil' }],
  });

  it('has nothing to judge without active groups or a figure', () => {
    const f = figure();
    const other = figure();
    expect(groupColouringOutcome(undefined, f, other)).toBeNull();
    expect(groupColouringOutcome({ ...groupsOf(['s1']), colorByGroup: false }, f, other)).toBeNull();
    expect(groupColouringOutcome({ colorByGroup: true, groups: [] }, f, other)).toBeNull();
    expect(groupColouringOutcome(groupsOf(['s1']), null, null)).toBeNull();
  });

  it('reads a changed figure as grouped and an identical one as not', () => {
    const f = figure();
    expect(groupColouringOutcome(groupsOf(['s1']), f, figure())).toBe(true);
    expect(groupColouringOutcome(groupsOf(['s1']), f, f)).toBe(false);
  });

  it("follows splitFigureByGroups' refusal to repaint a figure nothing matched", () => {
    const f = figure();
    const matched = groupsOf(['s1']);
    const unmatched = groupsOf(['peak_7']);
    const opts = { identitySlot: 0, facetable: false };
    expect(
      groupColouringOutcome(matched, f, splitFigureByGroups(f, { ...opts, groupRender: matched })),
    ).toBe(true);
    expect(
      groupColouringOutcome(unmatched, f, splitFigureByGroups(f, { ...opts, groupRender: unmatched })),
    ).toBe(false);
  });
});
