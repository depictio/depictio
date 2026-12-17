import { describe, expect, it } from 'vitest';
import {
  PLOT_SORT_DEFAULT,
  applyPlotSort,
  categoryAxes,
  groupSortReason,
  type PlotSort,
} from './plotSort';

const sort = (key: PlotSort['key'], dir: PlotSort['dir'] = 'asc'): PlotSort => ({ key, dir });

// Stacked horizontal bars: totals a=3, b=10, c=6, d=1.
const stacked = [
  { type: 'bar', orientation: 'h', y: ['a', 'b', 'c', 'd'], x: [1, 4, 2, 1] },
  { type: 'bar', orientation: 'h', y: ['a', 'b', 'c', 'd'], x: [2, 6, 4, 0] },
];
const orderOf = (layout: Record<string, any>, axis: string) => layout[axis]?.categoryarray;

describe('categoryAxes', () => {
  it('finds the category axis of bars, with their totals', () => {
    const [axis] = categoryAxes(stacked);
    expect(axis.axis).toBe('yaxis');
    expect(axis.horizontal).toBe(true);
    expect(axis.categories).toEqual(['a', 'b', 'c', 'd']);
    expect(axis.values).toEqual([3, 10, 6, 1]);
  });

  it('uses the median for box traces', () => {
    const [axis] = categoryAxes([{ type: 'box', x: ['p', 'p', 'p', 'q', 'q'], y: [1, 9, 5, 2, 4] }]);
    expect(axis.axis).toBe('xaxis');
    expect(axis.categories).toEqual(['p', 'q']);
    expect(axis.values).toEqual([5, 3]);
  });

  it('reads one box per trace from the trace name', () => {
    const [axis] = categoryAxes([
      { type: 'violin', name: 's1', y: [1, 2, 3] },
      { type: 'violin', name: 's2', y: [7, 8, 9] },
    ]);
    expect(axis.categories).toEqual(['s1', 's2']);
    expect(axis.values).toEqual([2, 8]);
  });

  it('reads values Plotly ships as base64 typed arrays', () => {
    const y = { dtype: 'f8', bdata: 'AAAAAAAA+D8zMzMzMzMRQAAAAAAAABZAAAAAAAAAIkA=' };
    const [axis] = categoryAxes([{ type: 'box', x: ['a', 'b', 'c', 'd'], y }]);
    expect(axis.values).toEqual([1.5, 4.3, 5.5, 9]);
  });

  it('finds nothing to sort on a scatter or an empty figure', () => {
    expect(categoryAxes([{ type: 'scatter', x: [1], y: [2] }])).toEqual([]);
    expect(categoryAxes([])).toEqual([]);
  });
});

describe('applyPlotSort', () => {
  // Horizontal bars with a reversed axis: the first category is on top.
  const layout = { yaxis: { autorange: 'reversed' } };

  it('keeps the layout as it is for report order', () => {
    expect(applyPlotSort(stacked, layout, PLOT_SORT_DEFAULT)).toBe(layout);
  });

  it('by value descending puts the largest total first', () => {
    const out = applyPlotSort(stacked, layout, sort('value', 'desc'));
    expect(orderOf(out, 'yaxis')).toEqual(['b', 'c', 'a', 'd']);
    expect((out.yaxis as any).categoryorder).toBe('array');
    expect((out.yaxis as any).autorange).toBe('reversed');
  });

  it('by value ascending puts the smallest first', () => {
    expect(orderOf(applyPlotSort(stacked, layout, sort('value', 'asc')), 'yaxis')).toEqual(['d', 'a', 'c', 'b']);
  });

  it('by name sorts naturally', () => {
    const data = [{ type: 'bar', x: ['s10', 's2', 's1'], y: [1, 2, 3] }];
    expect(orderOf(applyPlotSort(data, {}, sort('name', 'asc')), 'xaxis')).toEqual(['s1', 's2', 's10']);
    expect(orderOf(applyPlotSort(data, {}, sort('name', 'desc')), 'xaxis')).toEqual(['s10', 's2', 's1']);
  });

  it('reads top first on a horizontal axis Plotly draws bottom-up', () => {
    // No reversed autorange: the first array item sits at the bottom, so the
    // array runs the other way for the largest to be on top.
    const out = applyPlotSort(stacked, {}, sort('value', 'desc'));
    expect(orderOf(out, 'yaxis')).toEqual(['d', 'a', 'c', 'b']);
  });

  it('by group puts each group together, in legend order, ungrouped last', () => {
    const groups = [
      { name: 'G1', members: new Set(['b', 'd']) },
      { name: 'G2', members: new Set(['c']) },
    ];
    const out = applyPlotSort(stacked, layout, sort('group'), groups);
    expect(orderOf(out, 'yaxis')).toEqual(['b', 'd', 'c', 'a']);
    const rev = applyPlotSort(stacked, layout, sort('group', 'desc'), groups);
    expect(orderOf(rev, 'yaxis')).toEqual(['c', 'b', 'd', 'a']);
  });

  it('group then value sorts within each group', () => {
    const groups = [
      { name: 'G1', members: new Set(['b', 'd']) },
      { name: 'G2', members: new Set(['a', 'c']) },
    ];
    const out = applyPlotSort(stacked, layout, sort('group_value', 'desc'), groups);
    expect(orderOf(out, 'yaxis')).toEqual(['b', 'd', 'c', 'a']);
  });

  it('falls back to report order for a group sort with no groups', () => {
    expect(applyPlotSort(stacked, layout, sort('group'))).toBe(layout);
  });

  it('does not touch the input layout', () => {
    const frozen = Object.freeze({ yaxis: Object.freeze({ autorange: 'reversed' }) });
    expect(() => applyPlotSort(stacked, frozen, sort('name'))).not.toThrow();
  });

  it('sorts a box plot by median', () => {
    const data = [{ type: 'box', x: ['p', 'p', 'q', 'q'], y: [1, 3, 8, 10] }];
    expect(orderOf(applyPlotSort(data, {}, sort('value', 'desc')), 'xaxis')).toEqual(['q', 'p']);
  });
});

describe('groupSortReason', () => {
  it('is null when groups are known', () => {
    expect(groupSortReason(true, 'multiqc')).toBeNull();
  });
  it('says why it is off', () => {
    expect(groupSortReason(false, 'multiqc')).toMatch(/Overlay/);
    expect(groupSortReason(false, 'figure')).toMatch(/column/);
  });
});
