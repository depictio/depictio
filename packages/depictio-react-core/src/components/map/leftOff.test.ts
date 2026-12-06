import { describe, expect, it } from 'vitest';

import { leftOffTotal, parseLeftOff } from './leftOff';

describe('parseLeftOff', () => {
  it('is null for a map that left nothing off', () => {
    expect(parseLeftOff(undefined)).toBeNull();
    expect(parseLeftOff({ map_type: 'scatter_map', fit: null })).toBeNull();
    expect(
      parseLeftOff({
        unmatched_locations: [],
        unmatched_total: 0,
        undrawn_locations: [],
        undrawn_total: 0,
      }),
    ).toBeNull();
  });

  it('reads both lists, the total counting past the capped list', () => {
    const left = parseLeftOff({
      unmatched_locations: ['Atlantis'],
      unmatched_total: 3,
      undrawn_locations: ['Singapore', 'Malta'],
      undrawn_total: 2,
    });
    expect(left).toEqual({
      unmatched: { values: ['Atlantis'], total: 3 },
      undrawn: { values: ['Singapore', 'Malta'], total: 2 },
    });
    expect(leftOffTotal(left!)).toBe(5);
  });

  it('keeps a map with only countries too small to draw', () => {
    // Every value matched: nothing is misspelt, but two countries are not on the map.
    const left = parseLeftOff({
      unmatched_locations: [],
      unmatched_total: 0,
      undrawn_locations: ['SGP', 'MLT'],
      undrawn_total: 2,
    });
    expect(left?.unmatched).toBeNull();
    expect(left?.undrawn).toEqual({ values: ['SGP', 'MLT'], total: 2 });
  });

  it('counts the list when the total is missing (an older frozen payload)', () => {
    expect(parseLeftOff({ unmatched_locations: ['X', 'Y'] })?.unmatched?.total).toBe(2);
  });
});
