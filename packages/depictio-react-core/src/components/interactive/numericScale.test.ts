import { describe, expect, it } from 'vitest';

import { buildNumericScale, labelledStops } from './numericScale';

describe('labelledStops', () => {
  it('captions every stop when there are few', () => {
    expect([...labelledStops(5)]).toEqual([0, 1, 2, 3, 4]);
  });

  it('captions at most six, always the first and the last', () => {
    for (let count = 7; count <= 40; count += 1) {
      const out = labelledStops(count);
      expect(out.size).toBeLessThanOrEqual(6);
      expect(out.has(0)).toBe(true);
      expect(out.has(count - 1)).toBe(true);
    }
  });

  // Gaps between consecutive captions, in stops.
  const gaps = (count: number) => {
    const idx = [...labelledStops(count)].sort((a, b) => a - b);
    return idx.slice(1).map((v, i) => v - idx[i]);
  };

  it.each([7, 8, 10, 12, 13, 20, 40])('keeps %i stops\' captions at least two apart, the last too', (count) => {
    const g = gaps(count);
    expect(Math.min(...g)).toBeGreaterThanOrEqual(2);
    // Evenly spread: no gap more than one stop wider than another.
    expect(Math.max(...g) - Math.min(...g)).toBeLessThanOrEqual(1);
  });

  it('never draws the caption before the last right beside it', () => {
    // Eight years used to caption 2018, 2020, 2022, 2024 and 2025.
    expect([...labelledStops(8)].sort((a, b) => a - b)).toEqual([0, 2, 5, 7]);
    expect([...labelledStops(12)].sort((a, b) => a - b)).toEqual([0, 2, 4, 7, 9, 11]);
    expect([...labelledStops(13)].sort((a, b) => a - b)).toEqual([0, 2, 5, 7, 10, 12]);
    expect([...labelledStops(7)].sort((a, b) => a - b)).toEqual([0, 2, 4, 6]);
  });

  it('captions all six of six stops', () => {
    expect(gaps(6)).toEqual([1, 1, 1, 1, 1]);
  });
});

describe('buildNumericScale', () => {
  it('keeps a mark per year but labels only a few', () => {
    // Twelve years: the case whose captions ran into each other.
    const scale = buildNumericScale({ min: 2010, max: 2021, dtype: 'int64' });
    expect(scale.discrete).toBe(true);
    expect(scale.marks.map((m) => m.value)).toEqual(
      Array.from({ length: 12 }, (_, i) => 2010 + i),
    );
    const labelled = scale.marks.filter((m) => m.label);
    expect(labelled.length).toBeLessThanOrEqual(6);
    expect(labelled[0].label).toBe('2010');
    expect(labelled[labelled.length - 1].label).toBe('2021');
  });

  it('labels every stop of a short scale', () => {
    const scale = buildNumericScale({ min: 1, max: 4, dtype: 'int64' });
    expect(scale.marks.map((m) => m.label)).toEqual(['1', '2', '3', '4']);
  });
});

import { typedRangeBound, typedToDomain } from './numericScale';

describe('typedToDomain', () => {
  const o = { min: 4.3, max: 7.9 };
  it('keeps an in-range value exactly', () => {
    expect(typedToDomain('5.123', o)).toBe(5.123);
  });
  it('clamps to the column range', () => {
    expect(typedToDomain(100, o)).toBe(7.9);
    expect(typedToDomain(-3, o)).toBe(4.3);
  });
  it('refuses what is not a number', () => {
    expect(typedToDomain('', o)).toBeNull();
    expect(typedToDomain('abc', o)).toBeNull();
    expect(typedToDomain(Infinity, o)).toBeNull();
  });
  it('rounds on a whole-number column', () => {
    expect(typedToDomain(5.4, { min: 1, max: 9, integer: true })).toBe(5);
    expect(typedToDomain(99, { min: 1, max: 9, integer: true })).toBe(9);
  });
  it('maps a log10 slider and refuses non-positive values', () => {
    const l = { min: 0, max: 3, log: true };
    expect(typedToDomain(100, l)).toBeCloseTo(2);
    expect(typedToDomain(1e6, l)).toBe(3);
    expect(typedToDomain(0, l)).toBeNull();
    expect(typedToDomain(-5, l)).toBeNull();
  });
});

describe('typedRangeBound', () => {
  const o = { min: 0, max: 10 };
  it('moves only the typed end', () => {
    expect(typedRangeBound('low', 2, [0, 10], o)).toEqual([2, 10]);
    expect(typedRangeBound('high', 8, [0, 10], o)).toEqual([0, 8]);
  });
  it('never lets the ends cross', () => {
    expect(typedRangeBound('low', 9, [2, 5], o)).toEqual([5, 5]);
    expect(typedRangeBound('high', 1, [2, 5], o)).toEqual([2, 2]);
  });
  it('clamps then keeps the range when the input is unusable', () => {
    expect(typedRangeBound('high', 99, [2, 5], o)).toEqual([2, 10]);
    expect(typedRangeBound('low', '', [2, 5], o)).toEqual([2, 5]);
  });
});
