import type { InteractiveFilter } from '../../api';

/**
 * The tile-controls placement values the config and the dashboard setting
 * still accept, and the strings a tile echoes under its title.
 *
 * Pure logic, kept out of the React files for the same reason as
 * `kneeThinning` or `upsetHover`: the vitest suite runs in a node environment
 * with no DOM, so anything it covers must be importable without React or
 * Mantine.
 *
 * The placement itself no longer changes anything: a tile's settings are
 * always its chips and panel (`controls/VizChips.tsx`). The type and the
 * validator stay because the dashboard settings drawer and the report editor
 * still read and write the value.
 */
export type ControlsPlacement = 'popover' | 'rail' | 'header';

/** The values the config accepts. */
export const CONTROLS_PLACEMENTS: readonly ControlsPlacement[] = ['popover', 'rail', 'header'];

export function isControlsPlacement(value: unknown): value is ControlsPlacement {
  return typeof value === 'string' && (CONTROLS_PLACEMENTS as readonly string[]).includes(value);
}

/** `55000000` -> `55,000,000`, and an open-ended contig as the bare chromosome. */
export function formatRegion(chrom: string, start: number, end: number): string {
  if (!Number.isFinite(start) || !Number.isFinite(end)) return chrom;
  return `${chrom}:${Math.round(start).toLocaleString()}-${Math.round(end).toLocaleString()}`;
}

/**
 * The region a `genome_selection` filter carries, as a string for the echo.
 *
 * Column-agnostic on purpose: the echo says what the reader selected, and a
 * tile that follows a region it did not emit should say the same thing. Two
 * chromosomes are not somewhere to zoom, so they read as a count instead.
 */
export function genomeRegionEcho(filters: readonly InteractiveFilter[] | undefined): string | null {
  if (!filters?.length) return null;
  let chroms: string[] = [];
  let range: [number, number] | null = null;
  for (const f of filters) {
    if (f.source !== 'genome_selection') continue;
    const value = f.value;
    if (
      f.interactive_component_type === 'RangeSlider' &&
      Array.isArray(value) &&
      value.length === 2
    ) {
      const lo = Number(value[0]);
      const hi = Number(value[1]);
      if (Number.isFinite(lo) && Number.isFinite(hi) && hi > lo) range = [lo, hi];
    } else if (Array.isArray(value) && value.length) {
      chroms = value.map((v) => String(v));
    }
  }
  if (!chroms.length) return null;
  if (chroms.length > 1) return `${chroms.length} chromosomes`;
  return range ? formatRegion(chroms[0], range[0], range[1]) : chroms[0];
}

export interface EchoInputs {
  /** What the renderer wants said, when it knows better than the frame (the
   *  group summary of a group_compare, for instance). */
  echo?: string;
  /** Server-side downsampling state, the frame's own default source. */
  reduction?: { displayed: number; total: number; full: boolean } | null;
  /** Rows the renderer actually has in hand, used when nothing was sampled:
   *  most tiles never reduce, and a count that only appears once the server
   *  had to downsample is a count nobody learns to read. */
  rows?: number | null;
  /** Region carried by a `genome_selection` filter that reached this tile. */
  region?: string | null;
}

/**
 * The one dim line under the title: what this tile is currently showing.
 *
 * `343 / 343 rows` is deliberately said even when nothing is filtered, the
 * reference portals echo the full count too, and a number that only appears
 * once something is selected is a number nobody trusts.
 */
export function selectionEcho({ echo, reduction, region, rows }: EchoInputs): string | null {
  const parts: string[] = [];
  if (echo) parts.push(echo);
  else if (reduction && Number.isFinite(reduction.total) && reduction.total > 0) {
    parts.push(
      reduction.full || reduction.displayed >= reduction.total
        ? `${reduction.total.toLocaleString()} rows`
        : `${reduction.displayed.toLocaleString()} / ${reduction.total.toLocaleString()} rows`,
    );
  } else if (rows && rows > 0) {
    parts.push(`${rows.toLocaleString()} rows`);
  }
  if (region) parts.push(region);
  return parts.length ? parts.join(' · ') : null;
}
