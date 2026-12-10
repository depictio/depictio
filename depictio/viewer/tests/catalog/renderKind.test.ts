/** The label of a figure render: what it draws, not the declared plotly mode. */
import { describe, expect, it } from 'vitest';
import { figureKindLabel } from '../../src/catalog-shared/renderKind';

describe('figureKindLabel', () => {
  it('uses the server label when there is one', () => {
    expect(
      figureKindLabel({ visu_type: 'histogram', display_kind: 'bar (count)', dict_kwargs: { x: 'lineage' } }),
    ).toBe('bar (count)');
  });

  it('keeps a histogram a histogram without a server label', () => {
    expect(figureKindLabel({ visu_type: 'histogram', dict_kwargs: { x: 'vaf' } })).toBe('histogram');
  });

  it('counts a bar with no y, and leaves one with a y alone', () => {
    expect(figureKindLabel({ visu_type: 'bar', dict_kwargs: { x: 'phase' } })).toBe('bar (count)');
    expect(figureKindLabel({ visu_type: 'bar', dict_kwargs: { x: 'phase', y: 'n' } })).toBe('bar');
  });
});
