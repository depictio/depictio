import { describe, expect, it } from 'vitest';

import { listTextVariables } from './textVariables';

describe('listTextVariables', () => {
  const values = {
    share: { dc: 'abund', column: 'reads', aggregation: 'top_share', format: 'percent' },
    n: { dc: 'abund', column: 'sample', aggregation: 'nunique' },
  };

  it('lists each declared value with its definition and formatted value', () => {
    const rows = listTextVariables({ title: '', body: '{{share}} of {{n}}', values }, {
      share: 0.256,
      n: 12,
    });
    expect(rows).toEqual([
      { key: 'share', kind: 'value', definition: 'abund.reads · top_share', value: '26%' },
      { key: 'n', kind: 'value', definition: 'abund.sample · nunique', value: '12' },
    ]);
  });

  it('adds run parameters and legends cited in the text, once', () => {
    const rows = listTextVariables(
      { title: '{{param:ref}}', body: '{{param:ref}} {{legend:group}}' },
      { 'param:ref': 'GRCh38' },
    );
    expect(rows.map((r) => [r.key, r.kind, r.value])).toEqual([
      ['param:ref', 'param', 'GRCh38'],
      ['legend:group', 'legend', ''],
    ]);
  });

  it('shows a dash for a value that has not been computed', () => {
    const rows = listTextVariables({ values }, null);
    expect(rows.map((r) => r.value)).toEqual(['–', '–']);
  });
});
