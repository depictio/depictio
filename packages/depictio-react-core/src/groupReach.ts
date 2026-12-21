/**
 * Whether the analysis groups reached each tile on screen, pooled for the
 * Analysis panel.
 *
 * Each tile already knows its own answer (a figure from the server's
 * `group_colored`, an advanced viz from whether its split narrowed anything or
 * its recolour matched any point) and shows it as a badge. The panel needs the
 * sum: when every tile on the tab said no, the groups are doing nothing here,
 * and a reader looking at the panel rather than at each tile should be told so.
 *
 * A module-level store rather than a context: the panel and the grid are
 * mounted in different corners of each app, and a provider would have to be
 * threaded through both. Tiles report by component index (one entry per
 * mounted instance, pooled per component) and withdraw on unmount, so the
 * store only ever describes what is mounted. It also remembers what each tile
 * is, so the panel can say which ones the groups reached.
 */

import { createContext, useContext, useEffect, useId, useSyncExternalStore } from 'react';

import type { GroupRenderState } from './selectionGroups';

/** What a tile is, for the panel's sentence ("3 figures, 1 table"). */
export type ReachNoun = 'figure' | 'table';

/** How a tile draws the groups: recoloured, one panel per group, or the
 *  General Stats table's coloured bands. */
export type ReachMode = 'colours' | 'split' | 'bands';

/** What a tile says about itself next to its answer. */
export interface ReachInfo {
  title?: string;
  noun?: ReachNoun;
  mode?: ReachMode;
}

/** One component's pooled answer. */
export interface ReachTile {
  id: string;
  title: string;
  noun: ReachNoun;
  mode: ReachMode;
  applied: boolean;
}

export interface GroupReachSnapshot {
  /** Components that were asked to draw the groups and know whether they did. */
  reported: number;
  /** Of those, the ones that drew them. */
  applied: number;
  /** Each of those components, in the order they first answered. */
  tiles: readonly ReachTile[];
}

interface Entry {
  componentId: string;
  applied: boolean;
  info: ReachInfo;
}

// One entry per mounted instance, not per component: the same tile can be
// mounted twice at once (the grid and its fullscreen copy, a pinned view), and
// one instance leaving must not erase what the other said.
const entries = new Map<string, Entry>();
const listeners = new Set<() => void>();
const EMPTY: GroupReachSnapshot = { reported: 0, applied: 0, tiles: [] };
let snapshot: GroupReachSnapshot = EMPTY;

function publish(): void {
  const byComponent = new Map<string, ReachTile>();
  for (const { componentId, applied, info } of entries.values()) {
    const before = byComponent.get(componentId);
    // A component drew the groups when any of its instances did.
    if (before && (before.applied || !applied)) continue;
    byComponent.set(componentId, {
      id: componentId,
      title: info.title || before?.title || '',
      noun: info.noun ?? before?.noun ?? 'figure',
      mode: info.mode ?? before?.mode ?? 'colours',
      applied,
    });
  }
  const tiles = [...byComponent.values()];
  // A fresh object only when something changed: `useSyncExternalStore`
  // compares snapshots by identity.
  snapshot = tiles.length
    ? { reported: tiles.length, applied: tiles.filter((t) => t.applied).length, tiles }
    : EMPTY;
  listeners.forEach((listener) => listener());
}

const sameInfo = (a: ReachInfo, b: ReachInfo) =>
  a.title === b.title && a.noun === b.noun && a.mode === b.mode;

/** Record whether the groups reached `componentId`. `null` withdraws the
 *  tile: it was not asked, or cannot tell. `instance` tells apart two mounts of
 *  the same component (default: the component itself). */
export function reportGroupReach(
  componentId: string,
  applied: boolean | null,
  info: ReachInfo = {},
  instance: string = componentId,
): void {
  if (!componentId) return;
  const key = `${componentId}\u0000${instance}`;
  if (applied === null) {
    if (!entries.delete(key)) return;
  } else {
    const before = entries.get(key);
    if (before && before.applied === applied && sameInfo(before.info, info)) return;
    entries.set(key, { componentId, applied, info });
  }
  publish();
}

export function subscribeGroupReach(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getGroupReach(): GroupReachSnapshot {
  return snapshot;
}

/** True when at least one tile answered and none of them drew the groups. */
export function noTileReceivesGroups(reach: Pick<GroupReachSnapshot, 'reported' | 'applied'>): boolean {
  return reach.reported > 0 && reach.applied === 0;
}

/** The pooled answer, re-rendering whenever a tile's changes. */
export function useGroupReach(): GroupReachSnapshot {
  return useSyncExternalStore(subscribeGroupReach, getGroupReach, getGroupReach);
}

/** Report this tile's answer for as long as it holds, withdrawing it when the
 *  answer becomes `null` or the tile unmounts. Each mount reports on its own. */
export function useReportGroupReach(
  componentId: string | undefined,
  applied: boolean | null,
  info: ReachInfo = {},
): void {
  const instance = useId();
  const { title, noun, mode } = info;
  useEffect(() => {
    if (!componentId || applied === null) return;
    reportGroupReach(componentId, applied, { title, noun, mode }, instance);
    return () => reportGroupReach(componentId, null, {}, instance);
  }, [componentId, applied, title, noun, mode, instance]);
}

const MODE_ORDER: readonly ReachMode[] = ['colours', 'split', 'bands'];
const MODE_VERB: Record<ReachMode, string> = {
  colours: 'Colours',
  split: 'Splits',
  bands: 'Bands',
};

/** The tiles that drew the groups, by how they drew them: "Colours 3 figures",
 *  "Bands 1 table". Empty when none did. */
export function describeReach(tiles: readonly ReachTile[]): string[] {
  const parts: string[] = [];
  for (const mode of MODE_ORDER) {
    for (const noun of ['figure', 'table'] as const) {
      const n = tiles.filter((t) => t.applied && t.mode === mode && t.noun === noun).length;
      if (n) parts.push(`${MODE_VERB[mode]} ${n} ${noun}${n === 1 ? '' : 's'}`);
    }
  }
  return parts;
}

/**
 * Where an advanced viz renderer drawn whole says whether its recolour matched.
 *
 * Only the renderer can tell: it recolours its finished figure with
 * `splitFigureByGroups`, which hands the figure back untouched when no point
 * belongs to a group, and an untouched tile looks exactly like one that
 * ignores grouping. A context rather than the store above, because the answer
 * is for the dispatch that mounted the renderer, which owns the tile's badge
 * and derives the tile's reach from it.
 */
export const GroupColouringReportContext = createContext<
  ((matched: boolean | null) => void) | null
>(null);

/** Whether the dashboard colours by groups and has some to colour by. */
export function groupColouringActive(groupRender: GroupRenderState | undefined): boolean {
  return Boolean(groupRender?.colorByGroup) && (groupRender?.groups.length ?? 0) > 0;
}

/** Whether recolouring `figure` by the groups drew any of them. `null` when
 *  there is nothing to judge: no active groups, or no figure yet. Otherwise an
 *  identity check, since `splitFigureByGroups` returns its input exactly when
 *  no point matched. */
export function groupColouringOutcome(
  groupRender: GroupRenderState | undefined,
  figure: unknown,
  groupedFigure: unknown,
): boolean | null {
  if (!groupColouringActive(groupRender) || !figure) return null;
  return groupedFigure !== figure;
}

/** Report this renderer's `groupColouringOutcome` to the dispatch, from an
 *  effect, withdrawing it when there is nothing to judge or the renderer
 *  unmounts. A no-op without a provider (the catalog, previews), and silent
 *  in a panel of a split, which is handed no groups. */
export function useReportGroupColouring(
  groupRender: GroupRenderState | undefined,
  figure: unknown,
  groupedFigure: unknown,
): void {
  const report = useContext(GroupColouringReportContext);
  const matched = groupColouringOutcome(groupRender, figure, groupedFigure);
  useEffect(() => {
    if (!report || matched === null) return;
    report(matched);
    return () => report(null);
  }, [report, matched]);
}
