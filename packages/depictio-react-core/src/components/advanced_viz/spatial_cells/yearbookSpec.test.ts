import { describe, expect, it } from 'vitest';

import {
  buildYearbookSpec,
  defaultGalleryColumns,
  DEFAULT_EMPHASIS,
  densityBoost,
  densityOpacity,
  EXPRESSION_BRUSH,
  fitGalleryColumns,
  galleryGeometry,
  LABEL_BAND,
  LEGEND_VIEW,
  overviewFraction,
  tileSlot,
  TISSUE_BRUSH,
  TYPE_FOCUS,
  YEARBOOK_DATASET,
} from './yearbookSpec';
import type { YearbookInput } from './yearbookSpec';

const COLORS = { text: 'rgb(1, 2, 3)', grid: 'rgb(4, 5, 6)', muted: 'rgb(7, 8, 9)', accent: 'rgb(10, 11, 12)', baseline: 'rgb(13, 14, 15)' };

const round2 = (n: number): number => Math.round(n * 1e6) / 1e6;

const input = (patch: Partial<YearbookInput> = {}): YearbookInput => ({
  fields: {
    x: 'spatialX',
    y: 'spatialY',
    section: 'section',
    embeddingX: 'umapX',
    embeddingY: 'umapY',
    categories: ['cellGroup', 'subclass', 'region'],
    rank: 'drawRank',
  },
  sections: ['1', '2', '10'],
  origins: [
    [0, 0],
    [5, 6],
    [1, 2],
  ],
  tile: { width: 10, height: 8 },
  galleryColumns: 2,
  total: 4_000_000,
  colour: { domain: ['a', 'b'], range: ['rgb(1, 1, 1)', 'rgb(2, 2, 2)'] },
  colors: COLORS,
  ...patch,
});

type Json = Record<string, any>;
const build = (patch?: Partial<YearbookInput>): Json => buildYearbookSpec(input(patch)) as Json;

const walk = (node: unknown, visit: (n: Json) => void): void => {
  if (Array.isArray(node)) node.forEach((n) => walk(n, visit));
  else if (node && typeof node === 'object') {
    visit(node as Json);
    Object.values(node).forEach((n) => walk(n, visit));
  }
};
const views = (spec: Json): Json[] => {
  const out: Json[] = [];
  walk(spec, (n) => {
    if (typeof n.name === 'string' && (n.mark || n.layer || n.hconcat || n.vconcat)) out.push(n);
  });
  return out;
};
const names = (spec: Json): string[] => views(spec).map((v) => v.name);
const param = (spec: Json, name: string): Json => spec.params.find((p: Json) => p.name === name);

describe('gallery geometry', () => {
  it('places sections in reading order', () => {
    expect(tileSlot(0, 4)).toEqual({ column: 0, row: 0 });
    expect(tileSlot(5, 4)).toEqual({ column: 1, row: 1 });
  });

  it('sizes the gallery from the tile pitch', () => {
    const g = galleryGeometry(5, 2, { width: 10, height: 8 });
    expect(g).toMatchObject({ pitch: 10, tileHeight: 8, columns: 2, rows: 3, width: 20 });
    expect(g.pitchY).toBeCloseTo(8 + 10 * LABEL_BAND);
    expect(g.height).toBeCloseTo(3 * (8 + 10 * LABEL_BAND));
  });

  it('pads the short side to the pixel aspect the view will get', () => {
    const wide = galleryGeometry(2, 2, { width: 10, height: 10 }, 3);
    expect(wide.width / wide.height).toBeCloseTo(3);
    expect(wide.width).toBeGreaterThanOrEqual(20);
    const tall = galleryGeometry(4, 1, { width: 10, height: 10 }, 0.5);
    expect(tall.width / tall.height).toBeCloseTo(0.5);
  });

  it('fits square tiles to the aspect of the box', () => {
    expect(fitGalleryColumns(59, 1)).toBeGreaterThanOrEqual(7);
    expect(fitGalleryColumns(59, 1)).toBeLessThanOrEqual(9);
    expect(fitGalleryColumns(59, 3)).toBeGreaterThan(fitGalleryColumns(59, 1));
    expect(fitGalleryColumns(1, 3)).toBe(1);
    expect(fitGalleryColumns(6, Number.NaN)).toBe(defaultGalleryColumns(6));
  });

  it('never has more columns than tiles', () => {
    expect(galleryGeometry(3, 10, { width: 1, height: 1 }).columns).toBe(3);
  });

  it('defaults to a landscape grid', () => {
    expect(defaultGalleryColumns(1)).toBe(1);
    expect(defaultGalleryColumns(59)).toBe(10);
    expect(defaultGalleryColumns(2)).toBe(2);
  });

  it('budgets the overview and boosts small tables', () => {
    expect(overviewFraction(4_000_000, 800_000)).toBeCloseTo(0.2);
    expect(overviewFraction(1000, 800_000)).toBe(1);
    expect(densityBoost(4_000_000)).toBe(1);
    expect(densityBoost(10_000)).toBe(8);
  });

  it('raises the overview opacity of a small table, up to a cap', () => {
    expect(densityOpacity(4_000_000, 0.2)).toBe(0.2);
    expect(densityOpacity(250_000, 0.2)).toBeCloseTo(0.4);
    expect(densityOpacity(10_000, 0.2)).toBe(0.9);
    expect(densityOpacity(10_000, 0.6, 0.95)).toBe(0.95);
    expect(densityOpacity(0, 0.2)).toBe(0.9);
  });
});

describe('buildYearbookSpec', () => {
  it('reads the cells from a named dataset', () => {
    const spec = build();
    expect(spec.datasets).toEqual({ [YEARBOOK_DATASET]: [] });
    expect(spec.data).toEqual({ name: YEARBOOK_DATASET });
  });

  it('puts every section on the gallery through array params', () => {
    const spec = build();
    expect(param(spec, 'sectionOrder').value).toEqual(['1', '2', '10']);
    expect(param(spec, 'sectionOriginX').value).toEqual([0, 5, 1]);
    expect(param(spec, 'sectionOriginY').value).toEqual([0, 6, 2]);
    expect(param(spec, 'galleryColumns').value).toBe(2);
    expect(param(spec, 'tilePitch').value).toBe(10);
    const formulas = (spec.transform as Json[]).filter((t) => t.type === 'formula');
    const byName = Object.fromEntries(formulas.map((f) => [f.as, f.expr]));
    expect(byName.galleryIndex).toContain('indexof(sectionOrder');
    expect(byName.galleryX).toContain('sectionOriginX[datum.galleryIndex]');
    expect(byName.galleryX).toContain('datum.galleryIndex % galleryColumns');
    expect(byName.galleryY).toContain('floor(datum.galleryIndex / galleryColumns)');
    const tissue = views(spec).find((v) => v.name === 'tissue')!;
    expect(tissue.encoding.x.scale.domain).toEqual([0, 20]);
    expect(tissue.encoding.y.scale.domain).toEqual([0, round2(2 * (8 + 10 * LABEL_BAND))]);
    expect(tissue.encoding.y.scale.reverse).toBe(true);
  });

  it('links the two brushes and the hovered bar into one highlight', () => {
    const spec = build();
    const tissue = views(spec).find((v) => v.name === 'tissue')!;
    const refs = tissue.predicates.highlighted.and.map((p: Json) => p.param);
    expect(refs).toEqual([EXPRESSION_BRUSH, TISSUE_BRUSH, 'hoveredCategory', TYPE_FOCUS]);
    const left = spec.hconcat[0];
    expect(left.encoding.color.condition.test).toEqual({ ref: 'highlighted' });
    expect(left.encoding.color.condition.field).toBe('cellGroup');
    expect(left.encoding.color.condition.scale.range).toEqual(['rgb(1, 1, 1)', 'rgb(2, 2, 2)']);
    expect(left.encoding.color.value).toBe(COLORS.muted);
  });

  it('binds the legend to a type focus that fades the rest', () => {
    const spec = build();
    const left = spec.hconcat[0];
    expect(left.name).toBe(LEGEND_VIEW);
    // pushed to the root so the flow can read it, like the brushes
    expect(left.params).toEqual([
      { name: TYPE_FOCUS, push: 'outer', bind: 'legend', select: { type: 'point', encodings: ['color'] } },
    ]);
    expect(spec.params).toContainEqual({ name: TYPE_FOCUS, persist: false });
    const tissue = views(spec).find((v) => v.name === 'tissue')!;
    const { focused } = tissue.predicates;
    // inside the selection AND a selection exists, so an empty one fades nothing
    expect(focused.and.slice(0, -1)).toEqual(tissue.predicates.highlighted.and);
    const any = focused.and[focused.and.length - 1].or;
    expect(any.every((t: Json) => t.empty === false)).toBe(true);
    const { opacity, size, order } = tissue.encoding;
    expect(opacity.condition).toEqual({ test: { ref: 'focused' }, value: DEFAULT_EMPHASIS.focusOpacity });
    expect(opacity.value.expr).toContain(`selectionActive(${TYPE_FOCUS})`);
    expect(opacity.value.expr).toContain(`${DEFAULT_EMPHASIS.dimOpacityGallery} :`);
    expect(size.condition.test).toEqual({ ref: 'focused' });
    expect(order.condition.value).toBe(1);
    const emb = views(spec).find((v) => v.name === 'expression')!;
    expect(emb.encoding.opacity.value.expr).toContain(`${DEFAULT_EMPHASIS.dimOpacityEmbedding} :`);
  });

  it('narrows the bars and counts by the legend pick, not the brush sample', () => {
    const spec = build();
    const branches = (spec.transform as Json[]).filter((t) => t.type === 'branch');
    const filterOf = (branch: Json) =>
      (branch.transform as Json[]).filter((t) => t.type === 'filter' && t.param === TYPE_FOCUS);
    const cells = branches.find((b) => (b.transform as Json[]).some((t) => t.dataset === 'brushedCells'))!;
    expect(filterOf(cells)).toEqual([
      { type: 'filter', param: TYPE_FOCUS, fields: { color: 'cellGroup' }, empty: true },
    ]);
    const sample = branches.find((b) => (b.transform as Json[]).some((t) => t.param === 'brushSampleHits'))!;
    expect(filterOf(sample)).toEqual([]);
    // the titles and cohorts read "in selection" for a legend pick too
    const topBars = JSON.stringify(spec);
    expect(topBars).toContain(`selectionActive(${TISSUE_BRUSH}) || selectionActive(${TYPE_FOCUS}) ? 'Top`);
  });

  it('has no legend focus without a colour category', () => {
    const spec = build({ fields: { ...input().fields, categories: [] } });
    expect(JSON.stringify(spec)).not.toContain(TYPE_FOCUS);
  });

  it('lets the emphasis be overridden', () => {
    const tissue = views(build({ emphasis: { focusOpacity: 0.5, focusScale: 2 } })).find((v) => v.name === 'tissue')!;
    expect(tissue.encoding.opacity.condition.value).toBe(0.5);
    expect(tissue.encoding.size.condition.value.expr).toContain('2 * (');
  });

  it('pins the embedding domain, which GenomeSpy would infer from no rows', () => {
    const spec = build({ embeddingDomain: { x: [-2, 3], y: [0.5, 9] } });
    const emb = views(spec).find((v) => v.name === 'expression')!;
    expect(emb.encoding.x.scale).toMatchObject({ domain: [-2, 3], zoom: true });
    expect(emb.encoding.y.scale).toMatchObject({ domain: [0.5, 9], zoom: true });
    const bare = views(build()).find((v) => v.name === 'expression')!;
    expect(bare.encoding.x.scale.domain).toBeUndefined();
  });

  it('fills the tile instead of fixing an aspect ratio', () => {
    const spec = build();
    for (const name of ['expression', 'yearbook']) {
      const v = views(spec).find((n) => n.name === name)!;
      expect(v.aspectRatio).toBeUndefined();
      expect(v.width.maxPx).toBeUndefined();
    }
  });

  it('draws each section label in a band below its tile', () => {
    const spec = build();
    const labels = views(spec).find((v) => v.name === 'sectionLabels')!;
    const y = labels.transform.find((t: Json) => t.as === 'labelY').expr as string;
    expect(y).toContain('* tilePitchY + tileHeight + labelBand * ');
    expect(param(spec, 'labelBand').value).toBeCloseTo(10 * LABEL_BAND);
    const byName = Object.fromEntries(
      (spec.transform as Json[]).filter((t) => t.type === 'formula').map((f) => [f.as, f.expr]),
    );
    // Cells are centred in the tile, above the label band.
    expect(byName.galleryY).toContain('* tilePitchY + tileHeight / 2');
    expect(byName.galleryX).toContain('* tilePitch + tilePitch / 2');
    expect(byName.galleryY).not.toContain('labelBand');
    expect(param(spec, 'tileHeight').value).toBe(8);
  });

  it('shows only "All sections" in the share chart until something is selected', () => {
    const share = views(build()).find((v) => v.name === 'shareComparison2')!;
    const domain = share.encoding.fill.scale.domain.expr as string;
    expect(domain).toContain("selectionActive(expressionBrush)");
    expect(domain).toContain("['Brushed', 'All sections'] : ['All sections']");
    expect(share.scales.yOffset.domain.expr).toBe(domain);
    expect(share.encoding.fill.scale.range.expr).toContain(COLORS.accent);
  });

  it('titles the canvas like the upstream yearbook, with the share written under the tiles', () => {
    const spec = build();
    const title = spec.title as Json;
    expect((title.text as Json).expr).toMatch(/^cellTotalLabel \+ ' linked cells across \d+ sections'$/);
    expect(title.subtitle).toContain('Shift-drag to select');
    expect(spec.padding).toBe(12);
    expect(spec.spacing).toBe(22);
    const embedding = views(spec).find((v) => v.name === 'expression')!;
    const gallery = views(spec).find((v) => v.name === 'yearbook')!;
    expect(embedding.width.grow).toBe(1);
    expect(gallery.width.grow).toBe(2.1);
  });

  it('makes a bar chart of each further category', () => {
    const spec = build();
    expect(names(spec)).toEqual(expect.arrayContaining(['topCounts', 'shareComparison2']));
    const published = JSON.stringify(spec.transform);
    expect(published).toContain('brushedCounts2');
    expect(published).toContain('brushedSectionCounts');
    expect(published).toContain('brushedCells');
    expect(published).toContain('topColours');
  });

  it('drops the bars with a single category and the embedding without one', () => {
    const spec = build({
      fields: { ...input().fields, embeddingX: null, embeddingY: null, categories: ['cellGroup'] },
    });
    expect(spec.hconcat).toHaveLength(1);
    expect(names(spec)).not.toContain('expression');
    expect(spec.params.map((p: Json) => p.name)).not.toContain(EXPRESSION_BRUSH);
    expect(JSON.stringify(spec)).not.toContain(EXPRESSION_BRUSH);
    const tissue = views(spec).find((v) => v.name === 'tissue')!;
    // the tissue brush and the legend focus
    expect(tissue.predicates.highlighted.and).toHaveLength(2);
  });

  it('colours by the accent when no category is given', () => {
    const spec = build({ fields: { ...input().fields, categories: [] } });
    expect(spec.hconcat[0].encoding.color.condition).toEqual({ test: { ref: 'highlighted' }, value: COLORS.accent });
    expect(spec.hconcat[0].legends).toBeUndefined();
  });

  it('labels a table without sections with a constant', () => {
    const spec = build({ sections: ['All cells'], origins: [[0, 0]], sectionConstant: 'All cells' });
    expect(spec.transform[0]).toMatchObject({ type: 'formula', expr: '"All cells"', as: 'section' });
  });

  it('leaves the colour domain to GenomeSpy when none is given', () => {
    const spec = build({ colour: { domain: null, range: ['rgb(1, 1, 1)'] } });
    expect(spec.hconcat[0].encoding.color.condition.scale.domain).toBeUndefined();
  });

  it('writes no colour literal of its own', () => {
    const text = JSON.stringify(build());
    expect(text).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    const allowed = new Set(Object.values(COLORS).concat(['rgb(1, 1, 1)', 'rgb(2, 2, 2)']));
    const found = text.match(/rgb\([^)]*\)/g) ?? [];
    for (const c of found) expect(allowed.has(c)).toBe(true);
  });

  it('quotes awkward column names', () => {
    const spec = build({ fields: { ...input().fields, x: 'x "pos"' } });
    const gx = (spec.transform as Json[]).find((t) => t.as === 'galleryX')!;
    expect(gx.expr).toContain('datum["x \\"pos\\""]');
  });
});
