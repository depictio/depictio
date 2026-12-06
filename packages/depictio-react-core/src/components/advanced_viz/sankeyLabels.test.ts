import { describe, expect, it } from 'vitest';

import {
  compactNumber,
  formatFlow,
  labelHalo,
  LINK_HOVERTEMPLATE,
  linkHoverParts,
  nodeLabelWithTotal,
  nodeTotals,
  shareText,
  shortLabel,
  valueUnit,
} from './sankeyLabels';

// Europe -> Starting grant 3100, Europe -> Advanced 6100, Asia -> Advanced 2000.
const LABELS = ['Europe', 'Asia', 'Starting grant', 'Advanced'];
const LINKS = { source: [0, 0, 1], target: [2, 3, 3], value: [3100, 6100, 2000] };

describe('units and numbers', () => {
  it('reads the unit from the value label', () => {
    expect(valueUnit('Funding (M EUR)')).toBe('M€');
    expect(valueUnit('Awards (count)')).toBe('count');
    expect(valueUnit('Funding')).toBe('');
    expect(valueUnit(null)).toBe('');
  });

  it('compacts numbers', () => {
    expect(compactNumber(9200)).toBe('9.2 k');
    expect(compactNumber(1530000)).toBe('1.5 M');
    expect(compactNumber(42)).toBe('42');
    expect(compactNumber(0.314)).toBe('0.31');
    expect(compactNumber(Infinity)).toBe('—');
  });

  it('formats a flow by the way the component says its values are', () => {
    expect(formatFlow(3100, 'raw', 'M€')).toBe('3.1 k M€');
    expect(formatFlow(0.234, 'fraction', '')).toBe('23.4%');
    expect(formatFlow(12, 'count', '')).toBe('12');
  });
});

describe('node labels', () => {
  it('carry their total: the larger of what enters and what leaves', () => {
    const totals = nodeTotals(LINKS, 4);
    expect(totals).toEqual([9200, 2000, 3100, 8100]);
    expect(nodeLabelWithTotal('Europe', totals[0], 'raw', 'M€')).toBe('Europe · 9.2 k M€');
  });

  it('cut a long name and keep the total', () => {
    expect(shortLabel('A very long grant scheme name indeed', 12)).toBe('A very long…');
    const label = nodeLabelWithTotal('A very long grant scheme name indeed', 500, 'raw', '', 12);
    expect(label).toBe('A very long… · 500');
  });

  it('ignore a flow that is not a number', () => {
    expect(nodeTotals({ source: [0], target: [1], value: [NaN] }, 2)).toEqual([0, 0]);
  });
});

describe('link hover', () => {
  it('says the flow and its share of the source and of everything', () => {
    const totals = nodeTotals(LINKS, 4);
    const parts = linkHoverParts(LINKS, LABELS, totals, 'raw', 'M€');
    expect(parts[0]).toEqual(['Europe', 'Starting grant', '3.1 k M€', '34%', '28%']);
    expect(parts[2][0]).toBe('Asia');
    expect(parts[2][3]).toBe('100%');
  });

  it('reads as the sentence the template promises', () => {
    expect(LINK_HOVERTEMPLATE).toContain('%{customdata[0]} → %{customdata[1]}');
    expect(LINK_HOVERTEMPLATE).toContain('(%{customdata[3]} of %{customdata[0]})');
  });

  it('shows a dash for a share of nothing', () => {
    expect(shareText(1, 0)).toBe('—');
    expect(shareText(0.5, 100)).toBe('0.5%');
  });
});

describe('halo', () => {
  it('is the given surface colour, never a literal one', () => {
    expect(labelHalo('#123456')).toContain('#123456');
    expect(labelHalo('#123456')).not.toContain('#fff');
  });
});
