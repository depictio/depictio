/**
 * A table the project declared by hand is offered only the renders its columns
 * can draw, so the picker's tab list is a subset of the output's `renders_as`.
 * Everything that addresses a render (the preview iframe's `<output>-<i>` id,
 * the `use:` reference, the YAML snippet) must follow the render itself, not the
 * tab's position.
 *
 * Regression: tab "Manhattan plot" previewed the lollipop, "histogram" the
 * oncoplot. Run like advancedVizEdit.test.ts (react-core's vitest, rooted here).
 */
import { describe, expect, it } from 'vitest';
import type { CatalogRender } from 'depictio-react-core';

import {
  buildTileSnippet,
  catalogRenderId,
  catalogUseRef,
} from '../../src/catalog-shared/tileSnippet';

// iVar "Variant calls" with no `mutation_label` column: lollipop (0) is not
// offered, so the manhattan is the first tab but the third render.
const OFFERED: CatalogRender[] = [
  { component: 'advanced_viz', kind: 'manhattan', id: 'manhattan', title: 'Allele frequency', render_index: 2 },
  { component: 'figure', visu_type: 'histogram', title: 'Allele frequency distribution', render_index: 3 },
  { component: 'card', column: 'POS', aggregation: 'count', title: 'Variant calls', render_index: 4 },
] as unknown as CatalogRender[];

describe('catalogRenderId', () => {
  it('uses the position the server sent, not the tab position', () => {
    expect(OFFERED.map((r, i) => catalogRenderId('ivar_variants_long', r, i))).toEqual([
      'ivar_variants_long-2',
      'ivar_variants_long-3',
      'ivar_variants_long-4',
    ]);
  });

  it('falls back to the tab position when the match offers the whole list', () => {
    const whole = { component: 'card' } as unknown as CatalogRender;
    expect(catalogRenderId('x_out', whole, 3)).toBe('x_out-3');
    expect(catalogRenderId('x_out', undefined, 0)).toBe('x_out-0');
  });

  it('keeps render_index 0 (a falsy index is still an index)', () => {
    const first = { component: 'card', render_index: 0 } as unknown as CatalogRender;
    expect(catalogRenderId('x_out', first, 5)).toBe('x_out-0');
  });
});

describe('references follow the render, not its tab', () => {
  const ctx = { toolId: 'ivar', outputId: 'ivar_variants_long', dcTag: 'calls', wfTag: 'wf', title: 'Variant calls' };

  it('use: names the render id, or the output when the render has none', () => {
    expect(catalogUseRef('ivar', 'ivar_variants_long', OFFERED[0])).toBe('ivar/manhattan');
    expect(catalogUseRef('ivar', 'ivar_variants_long', OFFERED[1])).toBe('ivar/variants_long');
  });

  it('the snippet describes the render it is given', () => {
    const manhattan = buildTileSnippet(ctx, OFFERED[0]);
    expect(manhattan).toContain('use: ivar/manhattan');
    expect(manhattan).not.toContain('lollipop');
    const histogram = buildTileSnippet(ctx, OFFERED[1]);
    expect(histogram).toContain('visu_type: histogram');
    expect(histogram).toContain('title: "Allele frequency distribution"');
  });
});
