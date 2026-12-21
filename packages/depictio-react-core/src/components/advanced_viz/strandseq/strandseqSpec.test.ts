import { describe, expect, it } from 'vitest';

import { parseStrandRows } from './strandseqLayout';
import { buildStrandseqSpec, svLegendOf } from './strandseqSpec';
import type { StrandseqColors } from './strandseqSpec';

const COLORS: StrandseqColors = {
  textColor: 'T',
  gridColor: 'G',
  watson: 'W',
  crick: 'C',
  state: { WW: 'sWW', WC: 'sWC', CC: 'sCC' },
  svPalette: ['p0', 'p1'],
};
const COLS = {
  cell: 'cell', chrom: 'chrom', start: 'start', end: 'end', watson: 'w', crick: 'c', sv: 'sv', svColor: 'col',
};
const bins = parseStrandRows(
  {
    cell: ['a', 'a', 'b', 'b'],
    chrom: ['chr1', 'chr1', 'chr1', 'chr1'],
    start: [0, 1000, 0, 1000],
    end: [1000, 2000, 1000, 2000],
    w: [30, 2, 10, 90],
    c: [1, 40, 8, 4],
    sv: ['inv_h1', '', 'del_hom', 'del_hom'],
    col: ['#dd7', '', '', ''],
  } as Record<string, unknown[]>,
  COLS,
  0.85,
);

describe('buildStrandseqSpec', () => {
  const built = buildStrandseqSpec({
    bins, cells: ['a', 'b'], laneHeight: 80, yScale: 'shared', colors: COLORS, brush: true,
  });
  const blocks = built.spec.vconcat as { name: string; vconcat: Record<string, unknown>[] }[];

  it('stacks one block per cell, each with counts, state and SV lanes', () => {
    expect(blocks.map((b) => b.name)).toEqual(['cell_a', 'cell_b']);
    expect(blocks[0].vconcat.map((t) => t.name)).toEqual(['counts_a', 'state_a', 'sv_a']);
  });
  it('mirrors Watson above and Crick below on one symmetric scale', () => {
    const layers = (blocks[0].vconcat[0] as { layer: { encoding: any }[] }).layer;
    expect(layers[0].encoding.y.field).toBe('_w');
    expect(layers[1].encoding.y.field).toBe('_c');
    expect(layers[0].encoding.y.scale.domain).toEqual([-100, 100]);
    expect(layers[0].encoding.color.value).toBe('W');
    expect(layers[1].encoding.color.value).toBe('C');
  });
  it('titles each cell above its lane and keeps bars pickable for the tooltip', () => {
    expect((blocks[0] as any).title).toMatchObject({ text: 'a', orient: 'top' });
    const layers = (blocks[0].vconcat[0] as { layer: { mark: any }[] }).layer;
    expect(layers[0].mark.tooltip).toBeUndefined();
    const rows = (built.spec.datasets as any).rows;
    expect(rows[0]).toMatchObject({ cell: 'a', watson: 30, crick: 1, _w: 30, _c: -1 });
  });
  it('only draws picked cells and brushes on x', () => {
    const onlyB = buildStrandseqSpec({
      bins, cells: ['b'], laneHeight: 80, yScale: 'per_cell', colors: COLORS, brush: false,
    });
    expect((onlyB.spec.datasets as any).rows.every((r: any) => r.cell === 'b')).toBe(true);
    expect(onlyB.spec.params).toBeUndefined();
    expect(built.spec.params).toEqual([
      { name: 'brush', select: { type: 'interval', encodings: ['x'] } },
    ]);
  });
  it('gives SV classes the data colour, else the palette', () => {
    expect(svLegendOf(bins, ['a', 'b'], COLORS.svPalette)).toEqual([
      { sv: 'del_hom', color: 'p0' },
      { sv: 'inv_h1', color: '#dd7' },
    ]);
  });
  it('omits the SV ribbon without SV calls', () => {
    const plain = parseStrandRows(
      { cell: ['a'], chrom: ['c'], start: [0], end: [1], w: [1], c: [1] },
      { cell: 'cell', chrom: 'chrom', start: 'start', end: 'end', watson: 'w', crick: 'c' },
      0.85,
    );
    const b = buildStrandseqSpec({
      bins: plain, cells: ['a'], laneHeight: 60, yScale: 'shared', colors: COLORS, brush: false,
    });
    expect(b.svLegend).toEqual([]);
    expect((b.spec.vconcat as any)[0].vconcat).toHaveLength(2);
  });
});
