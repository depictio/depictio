/**
 * The pure half of the Hi-C tile's navigation bar: where a zoom button, the
 * reset button and the locus field send the axis, and when to tell the reader
 * the map cannot show more detail. Nothing here touches GenomeSpy.
 */
import type { GeneRow } from '../genomespy/genomeSpySpec';
import { resolveLocus } from '../genomespy/locusParse';

export interface NavWindow {
  chrom: string;
  start: number;
  end: number;
}

/** Never zoom a button below this many bins across (a block per bin is all a
 *  map shows past it), nor below 1 kb. */
export const MIN_BINS_ACROSS = 8;
export const MIN_SPAN_BP = 1_000;

/** The narrowest span a zoom button goes to: a few bins of the finest
 *  resolution the table holds (or of the one on screen). */
export function minSpanBp(finestResolution: number | null | undefined): number {
  const bin = finestResolution && finestResolution > 0 ? finestResolution : 0;
  return Math.max(MIN_SPAN_BP, bin * MIN_BINS_ACROSS);
}

/** True when the visible span is already as detailed as the data goes: the
 *  tile says so instead of showing a few giant blocks in silence. */
export function atFinestDetail(
  span: number,
  finestResolution: number | null | undefined,
  shownResolution: number | null | undefined,
): boolean {
  if (!(finestResolution && finestResolution > 0)) return false;
  // Only when the shown bins are the finest ones: a coarser level still has
  // finer data to fetch.
  if (shownResolution && shownResolution > finestResolution) return false;
  return span < finestResolution * MIN_BINS_ACROSS * 2;
}

/**
 * The window `factor` times as wide (2 zooms out, 0.5 zooms in) around the
 * centre of `win`, kept on the contig and no narrower than `minSpan`.
 */
export function scaledWindow(
  win: NavWindow,
  factor: number,
  contigSize: number,
  minSpan: number,
): NavWindow {
  const size = Math.max(1, contigSize);
  const span = Math.min(size, Math.max(Math.min(minSpan, size), (win.end - win.start) * factor));
  const centre = (win.start + win.end) / 2;
  let start = centre - span / 2;
  let end = centre + span / 2;
  if (start < 0) {
    end -= start;
    start = 0;
  }
  if (end > size) {
    start -= end - size;
    end = size;
  }
  return { chrom: win.chrom, start: Math.max(0, Math.round(start)), end: Math.round(end) };
}

/**
 * What the locus field's text means: a window on one of the axis contigs (a
 * whole contig when no range is typed, a gene with its flanks), widened to
 * `minSpan` around its centre and kept on the contig. `null` when the text
 * names nothing the axis holds.
 */
export function jumpTarget(
  text: string,
  contigs: readonly { name: string; size: number }[],
  genes: readonly GeneRow[] | null | undefined,
  minSpan: number,
): NavWindow | null {
  const hit = resolveLocus(
    text,
    contigs.map((c) => c.name),
    genes,
  );
  if (!hit) return null;
  const contig = contigs.find((c) => c.name === hit.chrom);
  if (!contig) return null;
  const raw: NavWindow =
    hit.start === null || hit.end === null
      ? { chrom: hit.chrom, start: 0, end: contig.size }
      : { chrom: hit.chrom, start: Math.min(hit.start, hit.end), end: Math.max(hit.start, hit.end) };
  return scaledWindow(raw, 1, contig.size, minSpan);
}
