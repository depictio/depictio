/**
 * Pure spec builder of the `contact_map` kind's GenomeSpy renderer.
 *
 * The matrix is a `raster` mark in a `triangle` projection (the half a symmetric
 * map has to show, turned 45 degrees so its diagonal runs along the genome
 * axis). Under it sit the 1D tracks (genes, bars, intervals) on the same x
 * scale, so a domain boundary lines up with the gene or peak under it. Two
 * matrices are compared the way the upstream `higlass-raster-mirrored` example
 * does: the first as an upward triangle, the second as a downward one, no
 * spacing between them, the second's axis on top.
 *
 * Two data paths, one layout:
 *  - `table`: each matrix is a named dataset the view fills with raster tiles
 *    (`hicRasterTiles.ts`), so cooler triplets in Delta draw like a `.hic`.
 *  - `hic`: each matrix is GenomeSpy's lazy `hic` source on a presigned URL;
 *    the tile planner reads the file's byte ranges as the axis moves.
 *
 * No DOM, no React and no colour literals: the renderer resolves the colours
 * from the Mantine theme.
 */

import {
  BRUSH_PARAM,
  BUILTIN_ASSEMBLIES,
  DATA_ASSEMBLY,
  GENES_DATASET_NAME,
  GENOME_SCALE_NAME,
} from '../genomespy/genomeSpySpec';
import type { Contig, GeneRow, GenomeSpyThemeColors } from '../genomespy/genomeSpySpec';
import { brushTrigger } from '../genomespy/interactionMode';
import type { InteractionMode } from '../genomespy/interactionMode';

/** Spec param the lazy `hic` source reads its normalisation from. */
export const NORMALIZATION_PARAM = 'normalization';

/** The normalisations a `.hic` file may carry. A file holds the ones it was
 *  built with; one it lacks yields empty tiles, not an error. */
export const HIC_NORMALIZATIONS: readonly string[] = ['NONE', 'VC', 'VC_SQRT', 'KR', 'SCALE'];

export const DEFAULT_RASTER_SCHEME = 'juiceboxred';

/** Spec params the colour scale reads (`liveColour`): a new domain (a zoom, a
 *  resolution, a filter changes the counts) or scheme reaches the open embed
 *  through `setSpecParam`, so nothing is rebuilt and the view keeps its state. */
export const COLOUR_DOMAIN_PARAM = 'colourDomain';
export const COLOUR_SCHEME_PARAM = 'colourScheme';

/** One matrix of the layout. */
export interface HicMatrix {
  /** Short stable key: names the view and, on the table path, its dataset. */
  key: string;
  /** Title drawn beside the triangle (a sample name). */
  title: string;
  /** Presigned URL of the `.hic` file; unset on the table path. */
  url?: string | null;
}

export type TrackKind = 'genes' | 'bars' | 'rect';

/** One 1D lane under the matrices. */
export interface HicTrack {
  kind: TrackKind;
  label: string;
  /** Dataset the lane reads: rows `{chrom, start, end, value?}`. */
  dataset: string;
  /** Resolved CSS colour. */
  color: string;
}

export interface HicRegion {
  chrom: string;
  start: number;
  end: number;
}

export interface BuildHicSpecInput {
  source: 'table' | 'hic';
  matrices: readonly HicMatrix[];
  /** A `.hic` source needs a built-in assembly: the file's contigs must equal it. */
  assembly: string | null;
  /** Contigs of the axis (the assembly's, or the table's). */
  contigs: readonly Contig[];
  normalization: string;
  scheme: string;
  logScale: boolean;
  /** One scale for every matrix. Unset, each matrix takes its visible range. */
  colourDomain: readonly [number, number] | null;
  /** The domain and scheme are spec params (`COLOUR_DOMAIN_PARAM`,
   *  `COLOUR_SCHEME_PARAM`) the caller moves with `setSpecParam`, not literals:
   *  the spec keeps its identity when they change. `colourDomain` and `scheme`
   *  are then only the opening values. */
  liveColour?: { domain: boolean };
  /** The window the embed opens on. A `.hic` source needs one: a window wider
   *  than the tile budget is refused by GenomeSpy. */
  initialRegion: HicRegion | null;
  tracks: readonly HicTrack[];
  /** Gene lane rows (already cut to the axis), or null for none. */
  genes: readonly GeneRow[] | null;
  colors: GenomeSpyThemeColors;
  /** Brush that publishes the region as a dashboard filter. */
  brush: { enabled: boolean; mode: InteractionMode };
  /** Min height of one triangle, in px. */
  triangleMinHeight?: number;
  /** The room the embed has, in px. Given, the triangles keep their true shape
   *  (height = half the plot width, the 45 degree edges meeting at the apex)
   *  and the lanes take what is left; unset, a triangle grows to fill. */
  layout?: { width: number; height: number } | null;
  /** Table path: the widest separation (bp) the data holds. A triangle taller
   *  than that is empty, so it is cropped to it. */
  maxSeparationBp?: number | null;
  /** Lane titles go inside the lane, top left, instead of a column to the left
   *  of the plot, so the plot spans the whole embed: the x axis then lines up
   *  with a browser stacked under it (`link_group`). Bars lanes lose their y
   *  axis, which would take that room back. */
  inlineTitles?: boolean;
}

export interface BuiltHicSpec {
  spec: Record<string, unknown>;
  /** Named datasets the view fills (table path matrices, track rows, genes). */
  matrixDatasets: string[];
}

const TRACK_HEIGHT = 40;
const GENE_HEIGHT = 34;
const DEFAULT_TRIANGLE_MIN = 160;
/** Room the x axis (labels and ticks) takes under the last lane. */
const AXIS_HEIGHT = 34;
/** Room a matrix title takes beside its triangle. */
const TITLE_HEIGHT = 22;
/** Left room of a side title ("genes", "CTCF peaks") and right breathing room. */
const SIDE_TITLE_WIDTH = 110;
const PLOT_MARGIN = 24;
/** Breathing room an inline-titled plot keeps on each side (axis label overhang). */
const INLINE_MARGIN = 8;
/** A lane grows with spare height, up to this many times its own height. */
const MAX_LANE_GROWTH = 2.2;

interface Sizes {
  triangle: number | { grow: number; minPx: number };
  lane: number;
  gene: number;
}

/**
 * Heights of the stack. A triangle's height is the largest separation it
 * shows, so it only keeps its true shape when it is half the plot width: any
 * more shows contacts from outside the window (a speckle field with a white
 * band where the matrix begins), any less crops the apex.
 */
export function stackSizes(input: BuildHicSpecInput, lanes1d: number, hasGenes: boolean): Sizes {
  const min = input.triangleMinHeight ?? DEFAULT_TRIANGLE_MIN;
  if (!input.layout) return { triangle: { grow: 1, minPx: min }, lane: TRACK_HEIGHT, gene: GENE_HEIGHT };
  const { width, height } = input.layout;
  const n = Math.max(1, input.matrices.length);
  const laneBase = (lanes1d - (hasGenes ? 1 : 0)) * TRACK_HEIGHT + (hasGenes ? GENE_HEIGHT : 0);
  const titles = input.matrices.filter((m) => m.title).length * TITLE_HEIGHT;
  const plotWidth = input.inlineTitles
    ? Math.max(120, width - 2 * INLINE_MARGIN)
    : Math.max(120, width - (lanes1d > 0 ? SIDE_TITLE_WIDTH : PLOT_MARGIN) - PLOT_MARGIN);
  const room = height - laneBase - AXIS_HEIGHT - titles;
  const region = input.initialRegion;
  const span = region ? region.end - region.start : 0;
  // The apex height is half the separation, on the x scale of the plot.
  const dataHeight =
    input.maxSeparationBp && span > 0 ? (input.maxSeparationBp / 2 / span) * plotWidth + 6 : Infinity;
  const wanted = Math.min(plotWidth / 2, dataHeight);
  const triangle = Math.round(Math.max(Math.min(min, wanted), Math.min(wanted, room / n)));
  const spare = room - triangle * n;
  const growth = laneBase > 0 ? Math.min(MAX_LANE_GROWTH, Math.max(1, 1 + spare / laneBase)) : 1;
  return {
    triangle,
    lane: Math.round(TRACK_HEIGHT * growth),
    gene: Math.round(GENE_HEIGHT * growth),
  };
}

export const datasetOfMatrix = (key: string): string => `hic_${key}`;
export const datasetOfTrack = (index: number): string => `track_${index}`;

const locus = (pos: string): Record<string, unknown> => ({ chrom: 'chrom', pos, type: 'locus' });

/** An axis on an encoding, or none of the key: `axis: null` on one member of a
 *  shared axis switches the axis off for all of them. */
function withAxis<T extends Record<string, unknown>>(
  encoding: T,
  axis: Record<string, unknown> | null,
): T & { axis?: Record<string, unknown> } {
  return axis ? { ...encoding, axis } : encoding;
}

function sideTitle(text: string, color: string): Record<string, unknown> {
  return { text, orient: 'left', anchor: 'middle', angle: 0, align: 'right', dx: -4, color };
}

/** A lane's title inside it, top left, muted: its own layer on one inline row. */
function inlineTitle(text: string, color: string): Record<string, unknown> {
  return {
    name: 'lane_title',
    data: { values: [{ label: text }] },
    mark: { type: 'text', size: 11, align: 'left', baseline: 'top', dx: 4, dy: 2, opacity: 0.75, tooltip: null },
    encoding: { x: { value: 0 }, y: { value: 1 }, text: { field: 'label' }, color: { value: color } },
  };
}

/** The domain a live scale opens on while the data has not given one. */
export function fallbackColourDomain(logScale: boolean): [number, number] {
  return logScale ? [1, 10] : [0, 1];
}

function colourEncoding(input: BuildHicSpecInput, legend: boolean): Record<string, unknown> {
  const live = input.liveColour;
  const scale: Record<string, unknown> = {
    type: input.logScale ? 'log' : 'linear',
    scheme: live ? { expr: COLOUR_SCHEME_PARAM } : input.scheme || DEFAULT_RASTER_SCHEME,
    clamp: true,
  };
  if (live?.domain) scale.domain = { expr: COLOUR_DOMAIN_PARAM };
  else if (input.colourDomain) scale.domain = Array.from(input.colourDomain);
  return {
    field: 'value',
    type: 'quantitative',
    title: input.source === 'hic' ? `Contacts (${input.normalization})` : 'Contacts',
    scale,
    // A corner legend sits inside the plot, so it cannot move the x axis the
    // tracks below are aligned to.
    // A short ramp keeps it in the corner, off the triangle's slopes.
    // Inline titles let the plot touch the embed's edge, so the ramp's last
    // label would be cut there: the corner it opens on is the left one.
    legend: legend ? { orient: input.inlineTitles ? 'top-left' : 'top-right', gradientLength: 120 } : null,
  };
}

function matrixView(
  input: BuildHicSpecInput,
  matrix: HicMatrix,
  index: number,
  axis: Record<string, unknown> | null,
  height: Sizes['triangle'],
): Record<string, unknown> {
  const mirrored = input.matrices.length > 1;
  const lower = mirrored && index === 1;
  const inset = input.inlineTitles ? { dx: 4 } : {};
  const data: Record<string, unknown> =
    input.source === 'hic'
      ? {
          lazy: {
            type: 'hic',
            url: matrix.url ?? '',
            normalization: { expr: NORMALIZATION_PARAM },
          },
        }
      : { name: datasetOfMatrix(matrix.key) };
  const view: Record<string, unknown> = {
    name: `matrix_${matrix.key}`,
    height,
    projection: lower ? { type: 'triangle', direction: 'down' } : 'triangle',
    data,
    mark: 'raster',
    encoding: {
      x: withAxis({ dimension: 'column', type: 'locus' }, axis),
      y: { dimension: 'row', type: 'locus' },
      color: colourEncoding(input, !lower),
    },
  };
  if (mirrored) {
    view.title = lower
      ? { text: matrix.title, orient: 'bottom', anchor: 'start', color: input.colors.textColor, ...inset }
      : { text: matrix.title, anchor: 'start', color: input.colors.textColor, ...inset };
  } else if (matrix.title) {
    view.title = { text: matrix.title, anchor: 'start', color: input.colors.textColor };
  }
  return view;
}

function geneLane(input: BuildHicSpecInput, axis: Record<string, unknown> | null, height: number): Record<string, unknown> {
  const color = input.colors.palette[0] ?? input.colors.gridColor;
  return {
    name: 'genes',
    height,
    data: { name: GENES_DATASET_NAME },
    ...(input.inlineTitles ? {} : { title: sideTitle('genes', input.colors.textColor) }),
    layer: [
      {
        name: 'gene_bodies',
        mark: { type: 'rect', minWidth: 1, minOpacity: 0.4 },
        encoding: {
          x: withAxis(locus('start'), axis),
          x2: { chrom: 'chrom', pos: 'end' },
          y: { value: 0.55 },
          y2: { value: 0.85 },
          color: { value: color },
        },
      },
      {
        name: 'gene_labels',
        opacity: { unitsPerPixel: [100000, 20000], values: [0, 1] },
        mark: { type: 'text', size: 10, align: 'center', baseline: 'middle', tooltip: null },
        encoding: {
          x: locus('start'),
          x2: { chrom: 'chrom', pos: 'end' },
          y: { value: 0.22 },
          text: { field: 'label' },
          color: { value: input.colors.textColor },
        },
      },
      ...(input.inlineTitles ? [inlineTitle('genes', input.colors.textColor)] : []),
    ],
  };
}

function trackLane(
  input: BuildHicSpecInput,
  track: HicTrack,
  i: number,
  axis: Record<string, unknown> | null,
  height: number,
) {
  const bars = track.kind === 'bars';
  const x = withAxis(locus('start'), axis);
  const encoding: Record<string, unknown> = bars
    ? {
        x,
        x2: { chrom: 'chrom', pos: 'end' },
        y: {
          field: 'value',
          type: 'quantitative',
          scale: { zero: true, nice: true },
          axis: input.inlineTitles ? null : { grid: false, tickCount: 2 },
        },
        y2: { datum: 0 },
        color: { value: track.color },
      }
    : {
        x,
        x2: { chrom: 'chrom', pos: 'end' },
        y: { value: 0.25 },
        y2: { value: 0.75 },
        color: { value: track.color },
      };
  if (input.inlineTitles) {
    return {
      name: `track_${i}`,
      height,
      data: { name: datasetOfTrack(i) },
      layer: [
        { name: 'track_marks', mark: { type: 'rect', minWidth: 1, minOpacity: 0.4 }, encoding },
        inlineTitle(track.label, input.colors.textColor),
      ],
    };
  }
  return {
    name: `track_${i}`,
    height,
    data: { name: datasetOfTrack(i) },
    title: sideTitle(track.label, input.colors.textColor),
    mark: { type: 'rect', minWidth: 1, minOpacity: 0.4 },
    encoding,
  };
}

/** The axis the one lane that carries it draws. */
const GENOME_AXIS = { chromGrid: false, title: null } as const;

export function buildHicGenomeSpySpec(input: BuildHicSpecInput): BuiltHicSpec {
  const onAxis = new Set(input.contigs.map((c) => c.name));
  const genes = (input.genes ?? [])
    .filter((g) => onAxis.has(g.chrom))
    .map((g) => ({ ...g, label: g.strand ? `${g.name} (${g.strand})` : g.name }));
  const lanes1d = (genes.length ? 1 : 0) + input.tracks.filter((t) => t.kind !== 'genes').length;
  const mirrored = input.matrices.length > 1;

  // The x axis is drawn once. Under the matrices when there are 1D lanes below
  // (the last lane carries it); otherwise the triangle (or, mirrored, the lower
  // one, on top of itself as in the upstream example) shows it.
  const matrixAxis = (index: number): Record<string, unknown> | null => {
    if (lanes1d > 0) return null;
    if (mirrored) return index === 1 ? { ...GENOME_AXIS, orient: 'top' } : null;
    return { ...GENOME_AXIS };
  };

  const sizes = stackSizes(input, lanes1d, genes.length > 0);
  const views: Record<string, unknown>[] = input.matrices.map((m, i) =>
    matrixView(input, m, i, matrixAxis(i), sizes.triangle),
  );
  // The lane that closes the stack owns the axis; the others hide theirs.
  const lanePlan: Array<(axis: Record<string, unknown> | null) => Record<string, unknown>> = [];
  if (genes.length) lanePlan.push((axis) => geneLane(input, axis, sizes.gene));
  input.tracks.forEach((t, i) => {
    if (t.kind !== 'genes') lanePlan.push((axis) => trackLane(input, t, i, axis, sizes.lane));
  });
  const lanes = lanePlan.map((make, i) => make(i === lanePlan.length - 1 ? { ...GENOME_AXIS } : null));
  const stack = [...views, ...lanes];

  const datasets: Record<string, unknown[]> = {};
  const matrixDatasets: string[] = [];
  if (input.source === 'table') {
    for (const m of input.matrices) {
      const name = datasetOfMatrix(m.key);
      datasets[name] = [];
      matrixDatasets.push(name);
    }
  }
  input.tracks.forEach((t, i) => {
    if (t.kind !== 'genes') datasets[datasetOfTrack(i)] = [];
  });
  if (genes.length) datasets[GENES_DATASET_NAME] = genes;

  const builtin =
    input.assembly && BUILTIN_ASSEMBLIES.includes(input.assembly) ? input.assembly : null;
  const xScale: Record<string, unknown> = { name: GENOME_SCALE_NAME };
  const region = input.initialRegion;
  // One chromosome at a time: zooming out stops at its ends instead of
  // wandering onto the whole genome (a window no refetch could answer).
  const axisContig = region ? input.contigs.find((c) => c.name === region.chrom) : null;
  if (axisContig && onAxis.has(axisContig.name) && axisContig.size > 0) {
    xScale.zoom = {
      extent: [
        { chrom: axisContig.name, pos: 0 },
        { chrom: axisContig.name, pos: axisContig.size },
      ],
    };
  }
  if (region && onAxis.has(region.chrom) && region.end > region.start) {
    xScale.domain = [
      { chrom: region.chrom, pos: region.start },
      { chrom: region.chrom, pos: region.end },
    ];
  }

  const spec: Record<string, unknown> = {
    config: {
      view: { fill: null, stroke: null },
      axis: {
        labelColor: input.colors.textColor,
        titleColor: input.colors.textColor,
        tickColor: input.colors.gridColor,
        domainColor: input.colors.gridColor,
        gridColor: input.colors.gridColor,
      },
    },
    assembly: builtin ?? DATA_ASSEMBLY,
    datasets,
    scales: { x: xScale },
    resolve: { axis: { x: 'shared' }, scale: { x: 'shared' } },
    spacing: mirrored ? 0 : 4,
    vconcat: stack,
  };
  // Axis labels may overlap the margin instead of pushing the plot in, so the
  // plot spans the embed edge to edge.
  if (input.inlineTitles) {
    spec.overhang = { left: false, right: false };
    spec.padding = 0;
    for (const view of stack) view.overhang = { left: false, right: false };
  }
  if (!builtin) spec.genomes = { [DATA_ASSEMBLY]: { contigs: Array.from(input.contigs) } };

  const params: Record<string, unknown>[] = [];
  if (input.source === 'hic') {
    params.push({
      name: NORMALIZATION_PARAM,
      value: input.normalization,
    });
  }
  if (input.liveColour) {
    params.push({ name: COLOUR_SCHEME_PARAM, value: input.scheme || DEFAULT_RASTER_SCHEME });
    if (input.liveColour.domain) {
      params.push({
        name: COLOUR_DOMAIN_PARAM,
        value: Array.from(input.colourDomain ?? fallbackColourDomain(input.logScale)),
      });
    }
  }
  if (input.brush.enabled) {
    // On the root, like the genome browser: one drag brushes every lane.
    params.push({
      name: BRUSH_PARAM,
      select: { type: 'interval', encodings: ['x'], on: brushTrigger(input.brush.mode) },
    });
  }
  if (params.length) spec.params = params;

  return { spec, matrixDatasets };
}
