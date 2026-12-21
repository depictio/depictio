import { describe, expect, it } from 'vitest';

import type { InteractiveFilter } from './api';
import {
  advancedVizCategoryFocusFilter,
  categoryFocusFilterIndex,
  categoryFocusValues,
  clearedSelectionFilters,
  filtersExcludingOwn,
  genomePosFilterIndex,
  mergeFiltersBySource,
  ownSelection,
} from './selection';

const f = (
  index: string,
  value: unknown,
  source?: InteractiveFilter['source'],
): InteractiveFilter => ({ index, value, source });

describe('ownSelection', () => {
  it('is empty when the tile has emitted nothing', () => {
    expect(ownSelection([], 'a')).toEqual({ filters: [], count: 0 });
  });

  it('counts the values of the tile own selection, whatever the source', () => {
    for (const source of [
      'scatter_selection',
      'table_selection',
      'map_selection',
      'image_selection',
    ] as const) {
      const own = ownSelection([f('a', ['x', 'y', 'z'], source)], 'a');
      expect(own.count).toBe(3);
      expect(own.filters).toHaveLength(1);
    }
  });

  it('ignores other tiles, cleared entries and plain interactive filters', () => {
    const own = ownSelection(
      [
        f('b', ['x'], 'scatter_selection'),
        f('a', [], 'table_selection'),
        f('a', null, 'scatter_selection'),
        f('a', ['x']),
      ],
      'a',
    );
    expect(own).toEqual({ filters: [], count: 0 });
  });

  it('leaves tree and axis selections to their own tiles', () => {
    const own = ownSelection(
      [f('a', ['t1'], 'tree_selection'), f('a', [1, 2], 'axis_selection')],
      'a',
    );
    expect(own.filters).toHaveLength(0);
  });

  it('takes both halves of a genome region but counts only the chromosomes', () => {
    const own = ownSelection(
      [f('a', ['chr1'], 'genome_selection'), f(genomePosFilterIndex('a'), [10, 20], 'genome_selection')],
      'a',
    );
    expect(own.filters).toHaveLength(2);
    expect(own.count).toBe(1);
  });
});

describe('clearedSelectionFilters', () => {
  it('keeps every key but empties the value', () => {
    const entry: InteractiveFilter = {
      index: 'a',
      value: ['x'],
      source: 'scatter_selection',
      column_name: 'sample',
    };
    expect(clearedSelectionFilters([entry])).toEqual([{ ...entry, value: [] }]);
  });
});

describe('a brush published as a range', () => {
  it('counts as one selection, however wide its range', async () => {
    const { advancedVizRangeSelectionFilter, ownSelection, hasOwnSelection } = await import('./selection');
    const metadata = { index: 'tile', dc_id: 'dc' } as never;
    const f = advancedVizRangeSelectionFilter(metadata, 'x', [1, 9], "col('y').is_between(0, 1)");
    expect(f.source).toBe('scatter_selection');
    expect(f.interactive_component_type).toBe('RangeSlider');
    expect(f.value).toEqual([1, 9]);
    expect(f.filter_expr).toBe("col('y').is_between(0, 1)");
    expect(ownSelection([f], 'tile').count).toBe(1);
    expect(hasOwnSelection([f], 'tile', 'scatter_selection')).toBe(true);
    const cleared = advancedVizRangeSelectionFilter(metadata, 'x', null);
    expect(cleared.value).toEqual([]);
    expect(cleared.filter_expr).toBeUndefined();
    expect(hasOwnSelection([cleared], 'tile', 'scatter_selection')).toBe(false);
  });
});

describe('spatial_cells legend focus', () => {
  const meta = { index: 'sc', dc_id: 'dc1' } as never;
  const focus = (values: string[]) => advancedVizCategoryFocusFilter(meta, 'cellGroup', values);

  it('is a MultiSelect on the colour column under its own index', () => {
    expect(focus(['Immune', 'Neuron'])).toMatchObject({
      index: categoryFocusFilterIndex('sc'),
      value: ['Immune', 'Neuron'],
      source: 'scatter_selection',
      column_name: 'cellGroup',
      interactive_component_type: 'MultiSelect',
      metadata: { dc_id: 'dc1' },
    });
  });

  it('coexists with the brush of the tile (AND) and is read back by index', () => {
    const brush = { index: 'sc', value: [1, 5], source: 'scatter_selection' } as InteractiveFilter;
    const merged = mergeFiltersBySource(mergeFiltersBySource([], brush), focus(['Immune']));
    expect(merged).toHaveLength(2);
    expect(categoryFocusValues(merged, 'sc')).toEqual(['Immune']);
    expect(categoryFocusValues(merged, 'other')).toEqual([]);
  });

  it('is dropped by a cleared entry, and by a chrome clear of the tile', () => {
    const on = mergeFiltersBySource([], focus(['Immune']));
    expect(mergeFiltersBySource(on, focus([]))).toEqual([]);
    const own = ownSelection(on, 'sc');
    expect(own.count).toBe(1);
    expect(clearedSelectionFilters(own.filters).reduce(mergeFiltersBySource, on)).toEqual([]);
  });

  it('counts the picked types on its own, and leaves the brush count alone beside it', () => {
    expect(ownSelection([focus(['a', 'b'])], 'sc').count).toBe(2);
    const brush = {
      index: 'sc',
      value: [1, 5],
      source: 'scatter_selection',
      metadata: { selection_count: 1 },
    } as unknown as InteractiveFilter;
    const both = ownSelection([brush, focus(['a', 'b'])], 'sc');
    expect(both.filters).toHaveLength(2);
    expect(both.count).toBe(1);
  });

  it('is not sent with the tile own fetch', () => {
    const sidebar = { index: 'side', value: ['x'], source: 'interactive' } as unknown as InteractiveFilter;
    const kept = filtersExcludingOwn([focus(['Immune']), sidebar], 'sc', 'scatter_selection');
    expect(kept).toEqual([sidebar]);
  });
});
