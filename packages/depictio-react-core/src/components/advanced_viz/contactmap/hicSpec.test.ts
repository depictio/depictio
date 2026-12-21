import { describe, expect, it } from 'vitest';

import { BRUSH_PARAM, GENES_DATASET_NAME, GENOME_SCALE_NAME } from '../genomespy/genomeSpySpec';
import {
  buildHicGenomeSpySpec,
  COLOUR_DOMAIN_PARAM,
  COLOUR_SCHEME_PARAM,
  datasetOfMatrix,
  datasetOfTrack,
  NORMALIZATION_PARAM,
} from './hicSpec';
import type { BuildHicSpecInput } from './hicSpec';

const colors = { textColor: 't', gridColor: 'g', ruleColor: 'r', palette: ['p0', 'p1'] };

function input(over: Partial<BuildHicSpecInput> = {}): BuildHicSpecInput {
  return {
    source: 'table',
    matrices: [{ key: 'a', title: 'Control' }],
    assembly: 'hg19',
    contigs: [
      { name: 'chr7', size: 159138663 },
      { name: 'chr8', size: 146364022 },
    ],
    normalization: 'KR',
    scheme: 'juiceboxred',
    logScale: true,
    colourDomain: null,
    initialRegion: { chrom: 'chr7', start: 101766005, end: 113444896 },
    tracks: [],
    genes: null,
    colors,
    brush: { enabled: true, mode: 'select' },
    ...over,
  };
}

type View = Record<string, any>;
const views = (spec: Record<string, unknown>) => spec.vconcat as View[];

describe('buildHicGenomeSpySpec', () => {
  it('draws one upward triangle raster with the locus scale and its opening domain', () => {
    const { spec } = buildHicGenomeSpySpec(input());
    const [m] = views(spec);
    expect(m.mark).toBe('raster');
    expect(m.projection).toBe('triangle');
    expect(m.encoding.x).toMatchObject({ dimension: 'column', type: 'locus' });
    expect(m.encoding.y).toMatchObject({ dimension: 'row', type: 'locus' });
    expect((spec.scales as any).x.name).toBe(GENOME_SCALE_NAME);
    expect((spec.scales as any).x.domain).toEqual([
      { chrom: 'chr7', pos: 101766005 },
      { chrom: 'chr7', pos: 113444896 },
    ]);
    expect(spec.assembly).toBe('hg19');
    expect(spec.genomes).toBeUndefined();
  });

  it('feeds the table path from named datasets, never a URL', () => {
    const { spec, matrixDatasets } = buildHicGenomeSpySpec(input());
    expect(views(spec)[0].data).toEqual({ name: datasetOfMatrix('a') });
    expect(matrixDatasets).toEqual([datasetOfMatrix('a')]);
    expect((spec.datasets as any)[datasetOfMatrix('a')]).toEqual([]);
    expect(spec.params).toEqual([
      expect.objectContaining({ name: BRUSH_PARAM }),
    ]);
  });

  it('reads a .hic file through the lazy source and binds normalisation to a param', () => {
    const { spec, matrixDatasets } = buildHicGenomeSpySpec(
      input({ source: 'hic', matrices: [{ key: 'a', title: 'GM12878', url: 'https://s3/x.hic?sig=1' }] }),
    );
    expect(views(spec)[0].data).toEqual({
      lazy: { type: 'hic', url: 'https://s3/x.hic?sig=1', normalization: { expr: NORMALIZATION_PARAM } },
    });
    expect(matrixDatasets).toEqual([]);
    const params = spec.params as View[];
    expect(params.find((p) => p.name === NORMALIZATION_PARAM)).toMatchObject({ value: 'KR' });
  });

  it('mirrors two matrices: upper up, lower down, no spacing, axis on the lower, one scale', () => {
    const { spec } = buildHicGenomeSpySpec(
      input({
        matrices: [
          { key: 'a', title: 'Control' },
          { key: 'b', title: 'Treated' },
        ],
        colourDomain: [1, 500],
      }),
    );
    const [up, down] = views(spec);
    expect(spec.spacing).toBe(0);
    expect(up.projection).toBe('triangle');
    expect(down.projection).toEqual({ type: 'triangle', direction: 'down' });
    expect(up.encoding.x.axis).toBeUndefined();
    expect(down.encoding.x.axis).toMatchObject({ orient: 'top' });
    expect(down.title.orient).toBe('bottom');
    expect(up.encoding.color.scale.domain).toEqual([1, 500]);
    expect(down.encoding.color.scale.domain).toEqual([1, 500]);
    expect(up.encoding.color.legend).toMatchObject({ orient: 'top-right' });
    expect(down.encoding.color.legend).toBeNull();
  });

  it('leaves the shared axis to the last lane when two matrices sit above 1D lanes', () => {
    const { spec } = buildHicGenomeSpySpec(
      input({
        matrices: [
          { key: 'a', title: 'Control' },
          { key: 'b', title: 'Treated' },
        ],
        tracks: [{ kind: 'rect', label: 'Peaks', dataset: 'track_0', color: 'teal' }],
      }),
    );
    const v = views(spec);
    // An axis switched off (or turned to the top) on one member of a shared
    // axis would hide the one on the lane.
    expect(v[0].encoding.x.axis).toBeUndefined();
    expect(v[1].encoding.x.axis).toBeUndefined();
    expect(v[2].encoding.x.axis).toMatchObject({ chromGrid: false });
  });

  it('puts the genome axis on the last 1D lane and aligns every lane on the shared x scale', () => {
    const { spec } = buildHicGenomeSpySpec(
      input({
        genes: [{ name: 'GENE1', chrom: 'chr7', start: 1, end: 100, strand: '+' }],
        tracks: [{ kind: 'bars', label: 'CTCF', dataset: 'ds', color: 'c' }],
      }),
    );
    const v = views(spec);
    expect(v.map((x) => x.name)).toEqual(['matrix_a', 'genes', 'track_0']);
    expect(v[0].encoding.x.axis).toBeUndefined();
    expect(v[1].layer[0].encoding.x.axis).toBeUndefined();
    expect(v[2].encoding.x.axis).toMatchObject({ chromGrid: false });
    expect((spec.resolve as any).scale.x).toBe('shared');
    expect((spec.datasets as any)[datasetOfTrack(0)]).toEqual([]);
    expect((spec.datasets as any)[GENES_DATASET_NAME]).toHaveLength(1);
    expect(v[2].encoding.y2).toEqual({ datum: 0 });
  });

  it('draws intervals as a rect lane without a value axis', () => {
    const { spec } = buildHicGenomeSpySpec(
      input({ tracks: [{ kind: 'rect', label: 'TADs', dataset: 'ds', color: 'c' }] }),
    );
    const lane = views(spec)[1];
    expect(lane.encoding.y).toEqual({ value: 0.25 });
  });

  it('keeps the triangle axis when there is nothing below it', () => {
    const { spec } = buildHicGenomeSpySpec(input());
    expect(views(spec)[0].encoding.x.axis).toMatchObject({ chromGrid: false });
  });

  it('shares the explicit colour domain, log or linear, with clamping on', () => {
    const lin = buildHicGenomeSpySpec(input({ logScale: false, colourDomain: [0, 90] }));
    const c = views(lin.spec)[0].encoding.color;
    expect(c.scale).toMatchObject({ type: 'linear', scheme: 'juiceboxred', clamp: true, domain: [0, 90] });
  });

  it('hands the colour domain and scheme to spec params when they are live, so a zoom never rebuilds the spec', () => {
    const { spec } = buildHicGenomeSpySpec(
      input({ colourDomain: [2, 40], liveColour: { domain: true } }),
    );
    const scale = views(spec)[0].encoding.color.scale;
    expect(scale.domain).toEqual({ expr: COLOUR_DOMAIN_PARAM });
    expect(scale.scheme).toEqual({ expr: COLOUR_SCHEME_PARAM });
    const params = spec.params as Array<{ name: string; value: unknown }>;
    expect(params.find((p) => p.name === COLOUR_DOMAIN_PARAM)?.value).toEqual([2, 40]);
    expect(params.find((p) => p.name === COLOUR_SCHEME_PARAM)?.value).toBe('juiceboxred');
  });

  it('keeps the scheme live but the domain to the data when only the scheme is live', () => {
    const { spec } = buildHicGenomeSpySpec(input({ liveColour: { domain: false } }));
    const scale = views(spec)[0].encoding.color.scale;
    expect(scale.scheme).toEqual({ expr: COLOUR_SCHEME_PARAM });
    expect(scale.domain).not.toEqual({ expr: COLOUR_DOMAIN_PARAM });
    expect((spec.params as Array<{ name: string }>).some((p) => p.name === COLOUR_DOMAIN_PARAM)).toBe(false);
  });

  it('declares no live colour params by default', () => {
    const { spec } = buildHicGenomeSpySpec(input());
    const names = ((spec.params ?? []) as Array<{ name: string }>).map((p) => p.name);
    expect(names).not.toContain(COLOUR_DOMAIN_PARAM);
    expect(names).not.toContain(COLOUR_SCHEME_PARAM);
  });

  it('declares no brush param when the region filter is off, and the pointer mode disables the drag', () => {
    expect(buildHicGenomeSpySpec(input({ brush: { enabled: false, mode: 'select' } })).spec.params).toBeUndefined();
    const pointer = buildHicGenomeSpySpec(input({ brush: { enabled: true, mode: 'pointer' } })).spec;
    expect((pointer.params as View[])[0].select.on).toEqual({ type: 'mousedown', filter: 'false' });
  });

  it('derives a custom axis from the contigs when the assembly is not built in', () => {
    const { spec } = buildHicGenomeSpySpec(input({ assembly: null }));
    expect(spec.assembly).toBe('data');
    expect((spec.genomes as any).data.contigs).toHaveLength(2);
  });

  it('bounds the zoom to the chromosome it opens on', () => {
    const { spec } = buildHicGenomeSpySpec(input());
    const extent = (spec.scales as any).x.zoom.extent;
    expect(extent[0]).toEqual({ chrom: 'chr7', pos: 0 });
    expect(extent[1].chrom).toBe('chr7');
    expect(extent[1].pos).toBeGreaterThan(113444896);
  });

  it('opens on no domain when the region is off the axis', () => {
    const { spec } = buildHicGenomeSpySpec(input({ initialRegion: { chrom: 'chrZ', start: 0, end: 10 } }));
    expect((spec.scales as any).x.domain).toBeUndefined();
    expect((spec.scales as any).x.zoom).toBeUndefined();
  });

  it('sizes a triangle from the plot width, not from the tile height', () => {
    const { spec } = buildHicGenomeSpySpec(
      input({ genes: [{ chrom: 'chr7', start: 1, end: 5, name: 'G', strand: '+' } as any], layout: { width: 640, height: 900 } }),
    );
    const [m, genes] = views(spec);
    // (640 - 110 - 24) / 2: the apex of a window as wide as the plot.
    expect(m.height).toBe(253);
    // spare height goes to the lane, up to a cap
    expect(genes.height).toBeGreaterThan(34);
    expect(genes.height).toBeLessThanOrEqual(Math.round(34 * 2.2));
  });

  it('crops the triangles, never the tracks, when the tile is short', () => {
    const { spec } = buildHicGenomeSpySpec(
      input({
        matrices: [
          { key: 'a', title: 'Control' },
          { key: 'b', title: 'Treated' },
        ],
        tracks: [{ kind: 'rect', label: 'Peaks', dataset: 'track_0', color: 'teal' }],
        layout: { width: 1000, height: 500 },
      }),
    );
    const v = views(spec);
    expect(v[0].height).toBe(v[1].height);
    expect(v[0].height * 2 + 40 + 34 + 44).toBeLessThanOrEqual(500);
    expect(v[2].height).toBe(40);
  });

  it('keeps the growing triangle without a measured layout', () => {
    const { spec } = buildHicGenomeSpySpec(input());
    expect(views(spec)[0].height).toMatchObject({ grow: 1 });
  });

  it('crops a triangle to the widest separation the table holds', () => {
    const { spec } = buildHicGenomeSpySpec(
      input({
        initialRegion: { chrom: 'chr7', start: 0, end: 1_000_000 },
        layout: { width: 640, height: 900 },
        maxSeparationBp: 400_000,
      }),
    );
    // 400 kb of a 1 Mb window over a 592 px plot: half of it (apex), plus margin
    expect(views(spec)[0].height).toBe(Math.round((200_000 / 1_000_000) * 592 + 6));
  });

  it('titles lanes inside them, with no side column, when stacked over a browser', () => {
    const base = {
      genes: [{ chrom: 'chr7', start: 1, end: 5, name: 'G', strand: '+' }],
      tracks: [{ kind: 'bars' as const, label: 'CTCF peaks', dataset: 'track_0', color: 'p1' }],
    };
    const side = views(buildHicGenomeSpySpec(input(base)).spec);
    expect(side[1].title).toMatchObject({ orient: 'left' });
    const inline = views(buildHicGenomeSpySpec(input({ ...base, inlineTitles: true })).spec);
    for (const lane of inline.slice(1)) {
      expect(lane.title).toBeUndefined();
      const title = lane.layer.find((l: View) => l.name === 'lane_title');
      expect(title.mark).toMatchObject({ type: 'text', align: 'left', baseline: 'top' });
    }
    expect(inline[2].layer[0].encoding.y.axis).toBeNull();
    expect(inline[2].layer[1].data.values[0].label).toBe('CTCF peaks');
  });
});
