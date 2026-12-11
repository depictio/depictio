/**
 * The editor draws the same half rows a reader sees (gridConfig's ROW_SPLIT),
 * so a text tile fits its prose there as tightly as in view mode, and converts
 * back to stored rows before anything is saved.
 */
import { describe, expect, it } from 'vitest';

import { fromSplitRows, toSplitRows } from '../gridConfig';
import { fitLayoutHeights, SPLIT_ROW_PX } from './autofit';
import { buildSplitTree, scaleTreeY, snapTreeToStoredRows, treeLayouts } from './linkedViewSplit';

const tile = (i: string, x: number, y: number, w: number, h: number) => ({ i, x, y, w, h });

describe('fromSplitRows', () => {
  it('is the inverse of toSplitRows', () => {
    const stored = [tile('a', 0, 0, 4, 2), tile('b', 4, 0, 4, 3), tile('c', 0, 3, 8, 5)];
    expect(fromSplitRows(toSplitRows(stored))).toEqual(stored);
  });

  it('keeps a hand-resized odd height and the order of the stack', () => {
    // A tile resized to three half rows over one placed right under it.
    const drawn = [tile('below', 0, 3, 8, 4), tile('text', 0, 0, 8, 3)];
    const out = Object.fromEntries(fromSplitRows(drawn).map((l) => [l.i, [l.y, l.h]]));
    expect(out).toEqual({ text: [0, 2], below: [2, 2] });
  });

  it('never stacks two tiles of one column on the same stored row', () => {
    const drawn = [tile('a', 0, 2, 4, 1), tile('b', 0, 3, 4, 2)];
    const [a, b] = fromSplitRows(drawn);
    expect(b.y).toBeGreaterThanOrEqual(a.y + a.h);
  });
});

describe('text tiles in the editor', () => {
  const members = [{ index: 'text', component_type: 'text' }];

  it('fit within half a row of their prose, as for a reader', () => {
    // 130px of prose: two whole rows (212px) in the old editor units, three
    // half rows (156px) now.
    const [fitted] = fitLayoutHeights(
      members,
      toSplitRows([tile('text', 0, 0, 8, 3)]),
      { text: 130 },
      true,
      SPLIT_ROW_PX,
    );
    expect(fitted.h).toBe(3);
  });

  it('save the stored height, not the fitted one', () => {
    // The layout react-grid-layout reports on mount carries the fitted half
    // rows; the stored height put back is what reaches the save path.
    const reported = [{ ...tile('text', 0, 0, 8, 3) }];
    const restored = reported.map((l) => ({ ...l, h: 3 * 2 }));
    expect(fromSplitRows(restored)).toEqual([tile('text', 0, 0, 8, 3)]);
  });
});

describe('linked view gutters in the editor', () => {
  it('snap to whole stored rows before they are saved', () => {
    const layout = toSplitRows([tile('big', 0, 0, 4, 4), tile('top', 4, 0, 4, 2), tile('bottom', 4, 2, 4, 2)]);
    const found = buildSplitTree(layout);
    expect(found).not.toBeNull();
    // A drag of one half row: the stack is 3 + 5 half rows.
    const dragged = scaleTreeY(found!, 1);
    const column = dragged.root.kind === 'split' ? dragged.root.children[1] : null;
    if (column?.kind !== 'split') throw new Error('expected the stack to be a column split');
    column.sizes = [3, 5];
    const saved = fromSplitRows(treeLayouts(snapTreeToStoredRows(dragged, 2), layout));
    const heights = Object.fromEntries(saved.map((l) => [l.i, l.h]));
    expect(heights.big).toBe(4);
    expect(heights.top + heights.bottom).toBe(4);
  });
});
