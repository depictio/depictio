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
