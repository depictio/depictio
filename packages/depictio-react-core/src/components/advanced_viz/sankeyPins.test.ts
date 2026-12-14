import { describe, expect, it } from 'vitest';

import { laterStepPins } from './sankeyPins';

const pins: Record<string, Record<string, string>> = {
  continent: { Europe: '#18974c' },
  grant_type: { Advanced: '#734595' },
};

describe('laterStepPins', () => {
  const colour = laterStepPins(['continent', 'grant_type'], (col) => pins[col]);

  it('names the pinned colour of a later step', () => {
    expect(colour(1, 'Advanced')).toBe('#734595');
  });

  it('leaves the first step to the lineage palette', () => {
    expect(colour(0, 'Europe')).toBeUndefined();
  });

  it('leaves an unpinned value or column alone', () => {
    expect(colour(1, 'Synergy')).toBeUndefined();
    expect(laterStepPins(['continent', 'field'], (col) => pins[col])(1, 'Advanced')).toBeUndefined();
  });
});
