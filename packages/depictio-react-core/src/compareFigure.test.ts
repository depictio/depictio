import { describe, expect, it } from 'vitest';

import { COMPARE_TYPES, compareGroups, numericMeasures } from './compareFigure';
import type { AnnotationColumn } from './sessionAnnotations';

const column = (values: Record<string, string>): AnnotationColumn => ({
  id: 'c1',
  name: 'Diet',
  dcId: 'dc-meta',
  keyColumn: 'sample',
  values,
});

describe('compareGroups', () => {
  it('turns each label into one group, in natural order, with a colour each', () => {
    const groups = compareGroups(column({ s1: 'B2', s2: 'B10', s3: 'B2', s4: '' }), ['#111111', '#222222']);
    expect(groups).toEqual([
      { name: 'B2', column_name: 'sample', values: ['s1', 's3'], color: '#111111', dc_id: 'dc-meta' },
      { name: 'B10', column_name: 'sample', values: ['s2'], color: '#222222', dc_id: 'dc-meta' },
    ]);
  });

  it('cycles the palette past its end', () => {
    const groups = compareGroups(column({ a: '1', b: '2', c: '3' }), ['#111111', '#222222']);
    expect(groups.map((g) => g.color)).toEqual(['#111111', '#222222', '#111111']);
  });
});

describe('numericMeasures', () => {
  it('keeps numeric columns of the specs, in either shape', () => {
    expect(
      numericMeasures([
        { name: 'sample', type: 'object' },
        { name: 'len', type: 'float64' },
        { name: 'n', type: 'Int64' },
      ]),
    ).toEqual(['len', 'n']);
    expect(numericMeasures({ a: { type: 'int32' }, b: { type: 'string' } })).toEqual(['a']);
  });

  it('is empty for anything else', () => {
    expect(numericMeasures(null)).toEqual([]);
  });
});

describe('COMPARE_TYPES', () => {
  it('is the closed list the server draws', () => {
    expect(COMPARE_TYPES.map((t) => t.value)).toEqual(['box', 'violin', 'bar', 'count']);
  });
});
