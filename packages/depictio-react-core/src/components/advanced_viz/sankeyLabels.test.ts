import { describe, expect, it } from 'vitest';

import {
  compactNumber,
  formatFlow,
  formatMoney,
  gappedLabel,
  parseMoneyUnit,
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

  it('rolls a money unit up instead of stacking prefixes', () => {
    expect(formatMoney(8300, 'M€')).toBe('8.3 B€');
    expect(formatMoney(168, 'M€')).toBe('168 M€');
    expect(formatMoney(0.9, 'M€')).toBe('900 k€');
    expect(formatMoney(2500, 'k€')).toBe('2.5 M€');
    expect(formatMoney(12.46, 'M€')).toBe('12.5 M€');
    expect(formatMoney(8300, 'M$')).toBe('8.3 B$');
    expect(formatMoney(1.2e6, 'M£')).toBe('1.2 T£');
    expect(formatMoney(4, '€')).toBe('4 €');
  });

  it('keeps zero and negatives readable', () => {
    expect(formatMoney(0, 'M€')).toBe('0 €');
    expect(formatMoney(-8300, 'M€')).toBe('-8.3 B€');
    expect(formatMoney(-0.9, 'M€')).toBe('-900 k€');
  });

  it('only recognises a money symbol behind an optional magnitude', () => {
    expect(parseMoneyUnit('M€')).toEqual({ factor: 1e6, symbol: '€' });
    expect(parseMoneyUnit('Md€')).toEqual({ factor: 1e9, symbol: '€' });
    expect(formatMoney(8.3, 'Md€')).toBe('8.3 B€');
    expect(parseMoneyUnit('$')).toEqual({ factor: 1, symbol: '$' });
    expect(parseMoneyUnit('count')).toBeNull();
    expect(parseMoneyUnit('')).toBeNull();
    expect(formatMoney(5, 'count')).toBeNull();
  });

  it('formats a flow by the way the component says its values are', () => {
    expect(formatFlow(3100, 'raw', 'M€')).toBe('3.1 B€');
    expect(formatFlow(9200, 'raw', '')).toBe('9.2 k');
    expect(formatFlow(9200, 'raw', 'count')).toBe('9.2 k count');
    expect(formatFlow(0.234, 'fraction', '')).toBe('23.4%');
    expect(formatFlow(12, 'count', '')).toBe('12');
  });
});

describe('node labels', () => {
  it('carry their total: the larger of what enters and what leaves', () => {
    const totals = nodeTotals(LINKS, 4);
    expect(totals).toEqual([9200, 2000, 3100, 8100]);
    expect(nodeLabelWithTotal('Europe', totals[0], 'raw', 'M€')).toBe('Europe · 9.2 B€');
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
    expect(parts[0]).toEqual(['Europe', 'Starting grant', '3.1 B€', '34%', '28%']);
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

describe('gappedLabel', () => {
  it('pads the side of the label that touches its node', () => {
    expect(gappedLabel('Europe', 0, 2)).toBe('\u00a0\u00a0Europe');
    expect(gappedLabel('Advanced', 1, 2)).toBe('Advanced\u00a0\u00a0');
    expect(gappedLabel('Mid', 1, 3)).toBe('\u00a0\u00a0Mid');
    expect(gappedLabel('Last', 2, 3)).toBe('Last\u00a0\u00a0');
  });

  it('leaves a hidden label empty and a one-step flow on the right', () => {
    expect(gappedLabel('', 1, 2)).toBe('');
    expect(gappedLabel('Only', 0, 1)).toBe('\u00a0\u00a0Only');
  });
});
