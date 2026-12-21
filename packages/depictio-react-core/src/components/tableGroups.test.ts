import { describe, expect, it } from 'vitest';

import { bandStyle, groupLegend, hasGroupBands, rowGroup } from './tableGroups';
import type { GroupRenderState } from '../selectionGroups';

const groups: GroupRenderState = {
  colorByGroup: true,
  groups: [
    { name: 'Early', column_name: 'sample', values: ['a', 'b'], color: '#111111' },
    { name: 'Late', column_name: 'sample', values: ['c'], color: '#222222', dc_id: 'other' },
  ],
};

describe('rowGroup', () => {
  it('bands a row by the first group holding its value', () => {
    expect(rowGroup({ sample: 'a' }, groups, 'dc1')).toEqual({ name: 'Early', color: '#111111' });
  });

  it('leaves a row of no group, or of a group on another collection, plain', () => {
    expect(rowGroup({ sample: 'z' }, groups, 'dc1')).toBeNull();
    expect(rowGroup({ sample: 'c' }, groups, 'dc1')).toBeNull();
    expect(rowGroup({ sample: 'c' }, groups, 'other')).toEqual({ name: 'Late', color: '#222222' });
  });

  it('is off without a grouping', () => {
    expect(rowGroup({ sample: 'a' }, undefined)).toBeNull();
    expect(rowGroup({ sample: 'a' }, { ...groups, colorByGroup: false })).toBeNull();
  });

  it('bands by a Color-by column through its colour map', () => {
    const render: GroupRenderState = {
      groups: [],
      colorByGroup: false,
      colorByColumn: { columnName: 'species', colorMap: { setosa: '#abcdef' } },
    };
    expect(rowGroup({ species: 'setosa' }, render)).toEqual({ name: 'setosa', color: '#abcdef' });
    expect(rowGroup({ species: 'x' }, render)).toBeNull();
    expect(groupLegend(render)).toEqual([{ name: 'setosa', color: '#abcdef' }]);
  });
});

describe('legend and style', () => {
  it('lists the groups in order', () => {
    expect(groupLegend(groups).map((g) => g.name)).toEqual(['Early', 'Late']);
    expect(hasGroupBands(groups)).toBe(true);
    expect(hasGroupBands({ groups: [], colorByGroup: true })).toBe(false);
  });

  it('draws a band as an edge and a faint tint, nothing for no group', () => {
    expect(bandStyle(null)).toBeUndefined();
    expect(bandStyle({ name: 'g', color: '#111111' })?.boxShadow).toContain('#111111');
  });
});
