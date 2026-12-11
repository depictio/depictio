import type {
  StaticExportPreflight,
  StaticExportPythonRuntime,
  StaticExportTierRow,
} from 'depictio-react-core';
import type { TileGroup } from './TileSummary';

/**
 * What the dashboard-only export's preflight says, in the shapes the export
 * modal draws (pure: no React, so it is unit-tested).
 *
 * The tier vocabulary and its colours live in `depictio-react-core` (the
 * in-bundle badge reads them too); 'live' is deliberately absent there, since
 * the badge only renders non-live tiers, and 'undecided' is the modal's own.
 */

/** Whether the build can still overturn this row's verdict.
 *
 *  Expected to be false on every row now: the endpoint runs the bind-and-refill
 *  builder for real before it answers, so a figure's tier is a verdict rather
 *  than a guess. This path survives for a viewer talking to an older API, which
 *  classified data-free: it called EVERY figure frozen/binding_miss and let the
 *  build upgrade the ones it could redraw. Those rows read as undecided rather
 *  than frozen. The endpoint states it with `provisional`; the inferred
 *  fallback identifies exactly the rows an older one could not settle. */
export function isProvisional(row: StaticExportTierRow): boolean {
  if (typeof row.provisional === 'boolean') return row.provisional;
  return (
    row.component_type === 'figure' && row.tier === 'frozen' && row.reason === 'binding_miss'
  );
}

/** The preflight's rows, with the Python-dependent tiles read as they would be
 *  without the runtime when it is switched off (the preflight runs with it on,
 *  so those tiles read live). */
export function effectiveRows(
  preflight: StaticExportPreflight | null,
  pythonOn: boolean,
): StaticExportTierRow[] {
  const without = pythonOn ? undefined : preflight?.python_runtime?.without;
  return (preflight?.tiers ?? []).map((row) => {
    const fallback = without?.[row.component_id];
    return fallback ? ({ ...row, ...fallback } as StaticExportTierRow) : row;
  });
}

export interface StaticCounts {
  live: number;
  partial: number;
  frozen: number;
  omitted: number;
  undecided: number;
  /** Tiles that follow the filters in the file: live and partial. */
  interactive: number;
  /** Tiles that ship as a picture of the exported view: frozen and omitted. */
  fixed: number;
  total: number;
}

/** Counts recomputed from the rows rather than read from `preflight.counts`, so
 *  the summary and the tile list agree on what is settled: the endpoint's
 *  counts include the undecided figures as frozen. */
export function staticCounts(rows: StaticExportTierRow[]): StaticCounts {
  const counts = { live: 0, partial: 0, frozen: 0, omitted: 0, undecided: 0 };
  for (const row of rows) {
    if (isProvisional(row)) counts.undecided += 1;
    else if (row.tier in counts) counts[row.tier] += 1;
  }
  return {
    ...counts,
    interactive: counts.live + counts.partial,
    fixed: counts.frozen + counts.omitted,
    total: rows.length,
  };
}

/** The tiles that lose something first: a reader opens the list to see what
 *  will not follow the filters, not to scroll past forty "Live" rows. */
const TIER_ORDER: Record<string, number> = { omitted: 0, frozen: 1, partial: 2, live: 3 };

/** The tiles by tab (the preflight's tab order), the ones that lose something
 *  first within each. `explain` words what a tier costs the reader
 *  (`staticTierExplanation`); `undecidedNote` says what an undecided one is. */
export function staticTileGroups(
  preflight: StaticExportPreflight | null,
  rows: StaticExportTierRow[],
  explain: (tier: string, reason?: string | null) => string | null,
  undecidedNote: string,
): TileGroup[] {
  const sorted = [...rows].sort(
    (a, b) =>
      (isProvisional(a) ? -1 : (TIER_ORDER[a.tier] ?? 4)) -
      (isProvisional(b) ? -1 : (TIER_ORDER[b.tier] ?? 4)),
  );
  const tabTitles = new Map((preflight?.tabs ?? []).map((t) => [t.id, t.title || 'Tab']));
  const groups: TileGroup[] = [];
  for (const row of sorted) {
    const groupId = row.tab_id ?? '';
    let group = groups.find((g) => g.id === groupId);
    if (!group) {
      group = { id: groupId, title: tabTitles.get(groupId) ?? 'Tiles', items: [] };
      groups.push(group);
    }
    const undecided = isProvisional(row);
    group.items.push({
      id: row.component_id,
      title: row.title || row.component_id,
      kind: row.component_type,
      status: undecided ? 'undecided' : row.tier,
      // Never the producer's `detail` nor the raw `reason` token: what the
      // reader will lose, in the words the bundle's own badge uses.
      note: undecided ? undecidedNote : explain(row.tier, row.reason),
    });
  }
  const tabOrder = new Map((preflight?.tabs ?? []).map((t, i) => [t.id, t.tab_order ?? i]));
  groups.sort((a, b) => (tabOrder.get(a.id) ?? 0) - (tabOrder.get(b.id) ?? 0));
  return groups;
}

/** The one line the modal's header carries, like the report's "95 tiles · 5
 *  drawn in the document": "126 tiles · 122 interactive · 4 as pictures". */
export function staticSummaryLine(counts: StaticCounts): string {
  return [
    `${counts.total} tile${counts.total === 1 ? '' : 's'}`,
    counts.interactive > 0 ? `${counts.interactive} interactive` : null,
    counts.fixed > 0 ? `${counts.fixed} as pictures` : null,
    counts.undecided > 0 ? `${counts.undecided} undecided` : null,
  ]
    .filter(Boolean)
    .join(' · ');
}

const BYTES_PER_MB = 1024 * 1024;

/** Whole megabytes, never a decimal: the preflight sizes the data from row and
 *  column counts before anything is compressed, so the figure runs about twice
 *  the file a reader gets, and a tenth of a megabyte would be invented
 *  precision. Rounding a fraction up to 1 MB still overstates. */
export function approxMB(bytes: number): string {
  return `${Math.max(1, Math.round(bytes / BYTES_PER_MB))} MB`;
}

/** The Python runtime's cost in megabytes, for the switch's label. */
export function pythonRuntimeMB(info: StaticExportPythonRuntime): number {
  return Math.max(1, Math.round((info.bytes || info.bytes_if_embedded) / 1e6));
}

/** The file name a built bundle downloads as. */
export function staticFileName(title: string | null | undefined, dashboardId: string): string {
  const safe = (title || dashboardId).replace(/[^a-zA-Z0-9._-]+/g, '_');
  return `depictio-${safe}.html`;
}
