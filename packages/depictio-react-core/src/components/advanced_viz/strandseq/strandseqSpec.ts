/**
 * Pure GenomeSpy spec builder for the `strandseq` view.
 *
 * One block per picked cell, top to bottom:
 *
 * 1. the counts lane: Watson reads as bars above the baseline, Crick reads as
 *    bars below it, both on one symmetric count scale, the baseline a rule;
 * 2. a strand-state ribbon: one rectangle per bin coloured WW / WC / CC;
 * 3. an SV ribbon (only when the table carries SV calls): one rectangle per
 *    bin covered by a call, coloured by call class.
 *
 * A single genome axis runs under the stack. Colours come in through
 * `StrandseqColors`, resolved from the Mantine theme by the renderer, so this
 * module holds no colour literal and vitest covers it in node.
 */
import {
  BRUSH_PARAM,
  DATASET_NAME,
  DATA_ASSEMBLY,
  GENOME_SCALE_NAME,
  contigsFromRows,
} from '../genomespy/genomeSpySpec';
import type { Contig } from '../genomespy/genomeSpySpec';
import { laneDomains, svClasses, svDataColours } from './strandseqLayout';
import type { StrandBin, StrandState } from './strandseqLayout';

export interface StrandseqColors {
  textColor: string;
  gridColor: string;
  watson: string;
  crick: string;
  state: Record<StrandState, string>;
  /** Fallback colours for SV classes the data gives none (cycled). */
  svPalette: readonly string[];
}

export interface StrandseqSpecInput {
  bins: readonly StrandBin[];
  /** The cells to draw, top to bottom. */
  cells: readonly string[];
  laneHeight: number;
  yScale: 'shared' | 'per_cell';
  colors: StrandseqColors;
  /** Declare the interval brush that becomes the dashboard's region filter. */
  brush: boolean;
}

export interface BuiltStrandseqSpec {
  spec: Record<string, unknown>;
  contigs: Contig[];
  /** SV class -> colour, in legend order (empty without SV calls). */
  svLegend: { sv: string; color: string }[];
  /** Pixel height of the whole stack, for the tile to size to. */
  contentHeight: number;
}

export const RIBBON_HEIGHT = 9;
/** Fields the plot reads start with `_`: GenomeSpy's default tooltip hides them,
 *  so the hover shows the reader's numbers (positive Watson and Crick reads,
 *  state, SV call), not the signed values the bars are drawn from. */
export const WATSON_FIELD = '_w';
export const CRICK_FIELD = '_c';

/** One bin as the embed's dataset holds it. */
export function toDatum(b: StrandBin): Record<string, unknown> {
  return {
    cell: b.cell,
    chrom: b.chrom,
    start: b.start,
    end: b.end,
    watson: b.w,
    crick: -b.c,
    state: b.state,
    sv: b.sv,
    [WATSON_FIELD]: b.w,
    [CRICK_FIELD]: b.c,
  };
}
const CELL_GAP = 10;
const CELL_TITLE = 28;
const AXIS_HEIGHT = 36;

const LOCUS_X = {
  chrom: 'chrom',
  pos: 'start',
  type: 'locus',
  scale: { name: GENOME_SCALE_NAME },
  axis: { chromGrid: true, grid: false, title: null },
};
const LOCUS_X2 = { chrom: 'chrom', pos: 'end' };
/** Every lane but the last hides its x axis: one genome ruler under the stack. */
const BARE_X = { ...LOCUS_X, axis: null };

function cellFilter(cell: string, extra?: string) {
  const expr = `datum.cell === ${JSON.stringify(cell)}${extra ? ` && ${extra}` : ''}`;
  return [{ type: 'filter', expr }];
}

/** SV class -> colour: the data's own colour, else the palette in turn. */
export function svLegendOf(
  bins: readonly StrandBin[],
  cells: readonly string[],
  palette: readonly string[],
): { sv: string; color: string }[] {
  const picked = new Set(cells);
  const own = svDataColours(bins);
  return svClasses(bins, picked).map((sv, i) => ({
    sv,
    color: own.get(sv) ?? palette[i % Math.max(1, palette.length)] ?? '',
  }));
}

function countsLane(
  cell: string,
  domain: [number, number],
  laneHeight: number,
  colors: StrandseqColors,
  x: Record<string, unknown>,
): Record<string, unknown> {
  const scale = { domain, nice: false, zero: true };
  const bar = (name: string, field: string, color: string, withAxis: boolean) => ({
    name,
    transform: cellFilter(cell),
    mark: { type: 'rect', minWidth: 1, minOpacity: 0.9 },
    encoding: {
      x,
      x2: LOCUS_X2,
      y: withAxis
        ? { field, type: 'quantitative', scale, title: null, axis: { grid: false, tickCount: 3 } }
        : { field, type: 'quantitative', scale, title: null },
      y2: { datum: 0 },
      color: { value: color },
    },
  });
  return {
    name: `counts_${cell}`,
    height: laneHeight,
    layer: [
      bar(`watson_${cell}`, WATSON_FIELD, colors.watson, true),
      bar(`crick_${cell}`, CRICK_FIELD, colors.crick, false),
      {
        name: `baseline_${cell}`,
        data: { values: [{}] },
        mark: { type: 'rule', color: colors.gridColor, size: 1, tooltip: null },
        encoding: { y: { datum: 0, type: 'quantitative', scale } },
      },
    ],
  };
}

function ribbon(
  name: string,
  cell: string,
  filterExtra: string | undefined,
  color: Record<string, unknown>,
  x: Record<string, unknown>,
): Record<string, unknown> {
  return {
    name,
    height: RIBBON_HEIGHT,
    transform: cellFilter(cell, filterExtra),
    mark: { type: 'rect', minWidth: 1 },
    encoding: { x, x2: LOCUS_X2, y: { value: 0 }, y2: { value: 1 }, color },
  };
}

/** Build the stacked-lanes root spec for the cells and switches given. */
export function buildStrandseqSpec(input: StrandseqSpecInput): BuiltStrandseqSpec {
  const { bins, cells, colors } = input;
  const picked = bins.filter((b) => cells.includes(b.cell));
  const contigs = contigsFromRows(
    bins as unknown as Record<string, unknown>[],
    'chrom',
    'start',
    'end',
  );
  const domains = laneDomains(picked, cells, input.yScale);
  const legend = svLegendOf(picked, cells, colors.svPalette);
  const hasSv = legend.length > 0;

  const stateScale = {
    domain: ['WW', 'WC', 'CC'],
    range: [colors.state.WW, colors.state.WC, colors.state.CC],
  };
  const svScale = {
    domain: legend.map((l) => l.sv),
    range: legend.map((l) => l.color),
  };

  const blocks = cells.map((cell, i) => {
    const lastCell = i === cells.length - 1;
    // The genome ruler sits under the last track of the last cell only.
    const xOf = (lastTrack: boolean) => (lastCell && lastTrack ? LOCUS_X : BARE_X);
    const tracks: Record<string, unknown>[] = [
      countsLane(cell, domains.get(cell) ?? [-1, 1], input.laneHeight, colors, BARE_X),
      ribbon(
        `state_${cell}`,
        cell,
        undefined,
        { field: 'state', type: 'nominal', legend: null, scale: stateScale },
        xOf(!hasSv),
      ),
    ];
    if (hasSv) {
      tracks.push(
        ribbon(
          `sv_${cell}`,
          cell,
          'datum.sv !== ""',
          { field: 'sv', type: 'nominal', legend: null, scale: svScale },
          xOf(true),
        ),
      );
    }
    return {
      name: `cell_${cell}`,
      // The cell id reads horizontally above its lane, not rotated on the axis.
      title: {
        text: cell,
        anchor: 'start',
        orient: 'top',
        frame: 'bounds',
        fontSize: 11,
        fontWeight: 600,
        color: colors.textColor,
        offset: 12,
      },
      spacing: 2,
      vconcat: tracks,
    };
  });

  const spec: Record<string, unknown> = {
    config: {
      view: { fill: null, stroke: null },
      axis: {
        labelColor: colors.textColor,
        titleColor: colors.textColor,
        chromLabelColor: colors.textColor,
        chromTickColor: colors.gridColor,
        chromGridColor: colors.gridColor,
        tickColor: colors.gridColor,
        domainColor: colors.gridColor,
        gridColor: colors.gridColor,
      },
    },
    assembly: DATA_ASSEMBLY,
    genomes: { [DATA_ASSEMBLY]: { contigs } },
    datasets: { [DATASET_NAME]: picked.map(toDatum) },
    data: { name: DATASET_NAME },
    resolve: { axis: { x: 'shared' }, scale: { x: 'shared', y: 'independent' } },
    spacing: CELL_GAP,
    vconcat: blocks,
  };
  if (input.brush) {
    spec.params = [{ name: BRUSH_PARAM, select: { type: 'interval', encodings: ['x'] } }];
  }

  const perCell = CELL_TITLE + input.laneHeight + RIBBON_HEIGHT * (hasSv ? 2 : 1) + 4;
  return {
    spec,
    contigs,
    svLegend: legend,
    contentHeight: cells.length * perCell + Math.max(0, cells.length - 1) * CELL_GAP + AXIS_HEIGHT,
  };
}
