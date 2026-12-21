import { describe, expect, it } from 'vitest';

import {
  DISTRIBUTION_MAX_COLUMNS,
  distributionFigure,
  distributionRequest,
  jitter,
  sampledLabel,
  stripSeries,
} from './tableDistributionFigure';
import type { GroupRenderState } from '../selectionGroups';

const theme = { text: 't', grid: 'g', base: 'b', other: 'o' };
const groups: GroupRenderState = {
  colorByGroup: true,
  groups: [{ name: 'Early', column_name: 'sample', values: ['a'], color: '#111111' }],
};
const rows = [
  { sample: 'a', x: 1, y: 10, id: 'r1' },
  { sample: 'b', x: 2, y: null, id: 'r2' },
  { sample: 'a', x: Number.NaN, y: 30, id: 'r3' },
];

describe('per-column colours', () => {
  it('colours an ungrouped column by its own colour, else the base', () => {
    const t = { ...theme, columnColors: { x: 'rgb(1, 2, 3)' } };
    const s = stripSeries(rows, ['x', 'y'], undefined, undefined, t);
    expect(s.find((r) => r.column === 'x')?.color).toBe('rgb(1, 2, 3)');
    expect(s.find((r) => r.column === 'y')?.color).toBe('b');
    const { data } = distributionFigure(rows, ['x'], undefined, undefined, t);
    expect(data[0].line).toEqual({ color: 'rgba(1, 2, 3, 0.7)', width: 1.2 });
  });
});

describe('distributionRequest', () => {
  it('asks for the numeric columns, then the grouping and key columns once', () => {
    const req = distributionRequest(['x', 'y'], groups, 'sample');
    expect(req).toEqual({ columns: ['x', 'y'], extra: ['sample'] });
    expect(distributionRequest(['x'], undefined, 'id').extra).toEqual(['id']);
  });

  it('caps the columns', () => {
    const many = Array.from({ length: 20 }, (_, i) => `c${i}`);
    expect(distributionRequest(many, undefined, undefined).columns).toHaveLength(DISTRIBUTION_MAX_COLUMNS);
  });
});

describe('stripSeries', () => {
  it('splits points by group, leaves nulls and non-finite values out', () => {
    const s = stripSeries(rows, ['x'], groups, 'id', theme);
    expect(s.map((t) => [t.name, t.y, t.keys])).toEqual([
      ['Early', [1], ['r1']],
      ['Other', [2], ['r2']],
    ]);
    expect(s[0].color).toBe('#111111');
    expect(s[1].color).toBe('o');
  });

  it('draws one series per column without a grouping', () => {
    const s = stripSeries(rows, ['x', 'y'], undefined, undefined, theme);
    expect(s.map((t) => [t.column, t.name, t.y.length])).toEqual([
      ['x', 'Rows', 2],
      ['y', 'Rows', 2],
    ]);
  });

  it('jitter is stable and bounded', () => {
    expect(jitter(3)).toBe(jitter(3));
    for (let i = 0; i < 50; i++) expect(Math.abs(jitter(i))).toBeLessThanOrEqual(0.7);
  });
});

describe('distributionFigure', () => {
  it('has a violin and its own axes per column, and one legend entry per group', () => {
    const { data, layout } = distributionFigure(rows, ['x', 'y'], groups, 'id', theme);
    expect(data.filter((d) => d.type === 'violin')).toHaveLength(2);
    expect(layout).toHaveProperty('yaxis2');
    const legend = data.filter((d) => d.type === 'scattergl' && d.showlegend);
    expect(legend.map((d) => d.name).sort()).toEqual(['Early', 'Other']);
  });
});

describe('sampledLabel', () => {
  it('says how many of how many when thinned', () => {
    expect(sampledLabel(2000, 25000)).toBe('Showing 2,000 of 25,000 rows');
    expect(sampledLabel(25, 25)).toBe('25 rows');
  });
});
