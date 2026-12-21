import { describe, expect, it } from 'vitest';

import { MAX_SERVER_GROUPS } from '../../sessionAnnotations';
import { heightForRows } from '../autofit';
import { MAX_STACKED_ROWS, capStackedGroups } from './GroupCompareStrip';

describe('capStackedGroups', () => {
  it('shows every group up to the cap and folds none', () => {
    expect(capStackedGroups(3)).toEqual({ shown: 3, hidden: 0 });
    expect(capStackedGroups(MAX_STACKED_ROWS)).toEqual({ shown: MAX_STACKED_ROWS, hidden: 0 });
  });

  it('folds the remainder, up to the server maximum', () => {
    expect(capStackedGroups(MAX_SERVER_GROUPS)).toEqual({
      shown: MAX_STACKED_ROWS,
      hidden: MAX_SERVER_GROUPS - MAX_STACKED_ROWS,
    });
    expect(capStackedGroups(0)).toEqual({ shown: 0, hidden: 0 });
  });

  it('keeps the strip within the tallest tile a card may have', () => {
    // All + groups + Other + the "+N more" note, ~30px a row, plus ~110px of
    // header: must fit the room a card's maximum span offers.
    const rows = 1 + MAX_STACKED_ROWS + 1;
    expect(rows * 30 + 18 + 110).toBeLessThanOrEqual(heightForRows(4));
  });
});
