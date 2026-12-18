import { describe, expect, it } from 'vitest';

import { planGroup } from './controlsDock';

describe('planGroup', () => {
  it('draws no caption among the chips', () => {
    expect(planGroup('Lines', ['Line width', 'Band opacity'], 'row')).toEqual({
      caption: null,
      adoptTitle: false,
    });
  });

  it("hands a lone unlabelled control the group's title among the chips", () => {
    expect(planGroup('View', [null], 'row')).toEqual({ caption: null, adoptTitle: true });
    expect(planGroup('View', ['  '], 'row').adoptTitle).toBe(true);
    expect(planGroup('View', [null, null], 'row').adoptTitle).toBe(false);
    expect(planGroup('Legend', ['Legend'], 'row').adoptTitle).toBe(false);
  });

  it('drops a stacked caption that only repeats its one control', () => {
    expect(planGroup('Legend', ['Legend'], 'stack').caption).toBeNull();
    expect(planGroup('Legend', [' legend '], 'stack').caption).toBeNull();
  });

  it('keeps a stacked caption that says something its controls do not', () => {
    expect(planGroup('Legend', ['Position'], 'stack').caption).toBe('Legend');
    expect(planGroup('Legend', ['Legend', 'Size'], 'stack').caption).toBe('Legend');
    expect(planGroup('Axes', [null], 'stack')).toEqual({ caption: 'Axes', adoptTitle: false });
  });
});
