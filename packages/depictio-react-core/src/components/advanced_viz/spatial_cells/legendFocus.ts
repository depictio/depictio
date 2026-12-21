/**
 * The legend of a `spatial_cells` tile as a dashboard filter.
 *
 * A legend click selects cell types inside GenomeSpy (`typeFocus`). The view
 * publishes the picked values as a `MultiSelect` on the colour column, and
 * follows the dashboard's filter back the other way (a reload with `#filters=`,
 * the chrome's reset, a filter chip removed). The two directions meet in
 * `applied`, the set the legend and the dashboard last agreed on: a change that
 * equals it is the echo of the other direction and goes nowhere, which is what
 * keeps `setValue` -> subscribe -> emit -> filters -> `setValue` from looping.
 */

/** A category selection as the embed API reports it. */
export interface CategorySnapshotLike {
  active?: boolean;
  values?: ReadonlyArray<ReadonlyArray<unknown>>;
}

/** The types a snapshot holds, as strings; empty when nothing is picked. */
export function snapshotValues(snapshot: CategorySnapshotLike | null | undefined): string[] {
  if (!snapshot?.active || !snapshot.values) return [];
  const out: string[] = [];
  for (const tuple of snapshot.values) {
    const v = tuple[0];
    if (v != null && !out.includes(String(v))) out.push(String(v));
  }
  return out;
}

/** Same members, whatever the order. */
export function sameValues(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false;
  const set = new Set(a);
  return b.every((v) => set.has(v));
}

/** What a legend notification asks for. */
export type LegendAction =
  | { kind: 'publish'; values: string[] }
  | { kind: 'clear' }
  | { kind: 'ignore' };

/**
 * The legend notified. A different set is published (`[]` is the clear). The
 * same set is the echo of the dashboard setting the legend (`echoing`), or, if
 * it is not, the reader clicking the one type already picked: GenomeSpy
 * re-selects it, and a second click is expected to put it back (shift-click
 * and a click on the background clear on their own).
 */
export function legendAction(
  applied: readonly string[],
  snapshot: CategorySnapshotLike | null | undefined,
  echoing: boolean,
): LegendAction {
  const next = snapshotValues(snapshot);
  if (!sameValues(applied, next)) return { kind: 'publish', values: next };
  return !echoing && next.length === 1 ? { kind: 'clear' } : { kind: 'ignore' };
}

/** The dashboard's filter changed: the tuples to put on the legend, an empty
 *  array to clear it, or `null` when the legend already shows them. */
export function tuplesToApply(
  applied: readonly string[],
  wanted: readonly string[],
): string[][] | null {
  return sameValues(applied, wanted) ? null : wanted.map((v) => [v]);
}
