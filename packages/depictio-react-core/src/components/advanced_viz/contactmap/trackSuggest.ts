/**
 * "Add track" for a Hi-C tile: which data collections of the project can draw a
 * 1D track under the matrix, and which of their columns to bind.
 *
 * Pure (names and types in, a binding out) so the auto-detection is testable
 * without a server. The track resolver itself is unchanged: what this returns
 * is a `ContactMapTrackConfig`, read by the same code that reads an authored one.
 */
import type { ContactMapTrackConfig } from './contactMapConfig';

export interface ColumnInfo {
  name: string;
  /** Polars / Delta type name as the specs endpoint reports it. */
  type?: string;
}

/** What a data collection offers, for the picker. */
export interface TrackCandidate {
  wf_id: string;
  dc_id: string;
  tag: string;
  columns: ColumnInfo[];
}

export interface TrackBinding {
  kind: 'bars' | 'rect';
  chrom_col: string;
  start_col: string;
  end_col: string | null;
  value_col: string | null;
}

const CHROM = /^(chrom|chromosome|chr|seqnames?|seqid|contig|#?chrom)$/i;
const START = /^(start|chromstart|chrom_start|begin|bin_start|bin|pos|position|start_pos|window_start)$/i;
const END = /^(end|chromend|chrom_end|stop|bin_end|end_pos|window_end)$/i;
// Most specific first: an insulation score beats a generic "count".
const VALUE = [
  /^(score|signal|value)$/i,
  /insulation|coverage|enrichment|log2?fc|fold|zscore|z_score|pileup|intensity/i,
  /score|signal|value|mean|avg|depth|density/i,
  /count|reads?|n$/i,
];

const NUMERIC = /^(u?int\d*|float\d*|f\d+|double|decimal|number|numeric|integer|int)$/i;

/** Whether a reported column type is numeric (the specs endpoint says `int64`,
 *  `Float64`, `numeric`, ... depending on the path). */
export function isNumericType(type: string | undefined): boolean {
  if (!type) return false;
  return NUMERIC.test(type.trim()) || /^(int|uint|float)/i.test(type.trim());
}

const find = (columns: readonly ColumnInfo[], re: RegExp, skip: ReadonlySet<string> = new Set()): ColumnInfo | undefined =>
  columns.find((c) => !skip.has(c.name) && re.test(c.name));

/**
 * The binding a table of genomic intervals suggests, or `null` when it has no
 * chromosome and start column (it cannot draw under a genome axis).
 *
 * A numeric value column makes it a `bars` track (an insulation score, a
 * coverage), none makes it `rect` (domains, boundaries, peaks).
 */
export function suggestTrackBinding(columns: readonly ColumnInfo[]): TrackBinding | null {
  const chrom = find(columns, CHROM);
  if (!chrom) return null;
  const taken = new Set([chrom.name]);
  const start = find(columns, START, taken);
  if (!start) return null;
  taken.add(start.name);
  const end = find(columns, END, taken);
  if (end) taken.add(end.name);
  let value: ColumnInfo | undefined;
  for (const re of VALUE) {
    value = columns.find((c) => !taken.has(c.name) && isNumericType(c.type) && re.test(c.name));
    if (value) break;
  }
  return {
    kind: value ? 'bars' : 'rect',
    chrom_col: chrom.name,
    start_col: start.name,
    end_col: end?.name ?? null,
    value_col: value?.name ?? null,
  };
}

/** Candidates that can draw a track: a table whose columns hold a position. The
 *  tile's own collection is left out, and so is anything already on it. */
export function trackCandidates(
  candidates: readonly TrackCandidate[],
  ownDcId: string | undefined,
  existing: readonly ContactMapTrackConfig[],
): TrackCandidate[] {
  const used = new Set(existing.map((t) => t.dc_id).filter(Boolean));
  return candidates.filter(
    (c) => c.dc_id !== ownDcId && !used.has(c.dc_id) && suggestTrackBinding(c.columns) !== null,
  );
}

/** A track config from the picker's choices. `bars` needs a value column. */
export function buildTrack(
  candidate: Pick<TrackCandidate, 'wf_id' | 'dc_id' | 'tag'>,
  binding: TrackBinding & { label?: string },
): ContactMapTrackConfig | null {
  if (binding.kind === 'bars' && !binding.value_col) return null;
  return {
    kind: binding.kind,
    label: binding.label?.trim() || (binding.kind === 'bars' ? binding.value_col : candidate.tag) || candidate.tag,
    wf_id: candidate.wf_id,
    dc_id: candidate.dc_id,
    chrom_col: binding.chrom_col,
    start_col: binding.start_col,
    end_col: binding.end_col,
    value_col: binding.kind === 'bars' ? binding.value_col : null,
  };
}
