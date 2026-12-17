import { describe, expect, it } from 'vitest';

import type { InteractiveFilter } from './api';
import { formatFilterValue, isExcludeFilter } from './activeFilters';

const multi = (value: string[], exclude?: boolean, inMetadata = false): InteractiveFilter => ({
  index: 'f1',
  value,
  column_name: 'sample',
  interactive_component_type: 'MultiSelect',
  ...(exclude && !inMetadata ? { exclude: true } : {}),
  ...(exclude && inMetadata ? { metadata: { exclude: true } } : {}),
});

describe('Exclude mode in the active-filters summary (#1396)', () => {
  it('reads the mode from the filter or its metadata; absent means include', () => {
    expect(isExcludeFilter(multi(['S1']))).toBe(false);
    expect(isExcludeFilter(multi(['S1'], true))).toBe(true);
    expect(isExcludeFilter(multi(['S1'], true, true))).toBe(true);
  });

  it('says "not in" for an excluded filter and nothing for an included one', () => {
    expect(formatFilterValue(multi(['S1', 'S2']))).toBe('S1, S2');
    expect(formatFilterValue(multi(['S1', 'S2'], true))).toBe('not in: S1, S2');
    expect(formatFilterValue(multi(['S1', 'S2', 'S3'], true))).toBe('not in: 3 selected');
  });

  it('only applies to a categorical control', () => {
    const range: InteractiveFilter = {
      index: 'r',
      value: [1, 2],
      interactive_component_type: 'RangeSlider',
      exclude: true,
    };
    expect(isExcludeFilter(range)).toBe(false);
  });
});

describe('Exclude mode changes what a render is asked for (#1396)', () => {
  it('has a different signature from the same values included, so tiles refetch', async () => {
    const { activeFilterSignature } = await import('./filterScope');
    expect(activeFilterSignature([multi(['S1'])])).not.toBe(
      activeFilterSignature([multi(['S1'], true)]),
    );
  });
});
