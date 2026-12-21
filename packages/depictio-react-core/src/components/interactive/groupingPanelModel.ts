/**
 * What the Analysis panel says about its grouping source and about the tiles
 * the groups reach, as plain data: the wording lives here, next to its tests,
 * and `SelectionGroupsPanel` only lays it out.
 */

import { describeReach, noTileReceivesGroups, type GroupReachSnapshot, type ReachTile } from '../../groupReach';
import { isMySelections, MY_SELECTIONS } from '../../mySelections';
import type { LabelScope } from '../../sessionAnnotations';
import { CARDS_DEFAULT, type ColorByState, type GroupingDisplay } from '../../selectionGroups';

/** Who can see the source's labels. */
export type SourceSharing = 'shared' | 'private' | 'page';

export interface SourceSummary {
  /** "My selections", "Annotation: response" or "No source". */
  badge: string;
  kind: 'mine' | 'annotation' | 'none';
  /** Short badge text of who sees it, null with no source. */
  sharing: SourceSharing | null;
  sharingLabel: string;
  /** The one line the panel shows: switching deletes nothing, and where the
   *  labels live. The rest is `explanation` + `persistence`, in a tooltip. */
  summary: string;
  /** What the groups are, and that switching deletes nothing. */
  explanation: string;
  /** The line under it: what is and is not saved. */
  persistence: string;
}

/** The active source, in the words the panel shows. */
export function summarizeSource(
  active: { name: string; scope?: LabelScope } | undefined,
  ephemeral: boolean,
): SourceSummary {
  if (!active) {
    return {
      badge: 'No source',
      kind: 'none',
      sharing: null,
      sharingLabel: '',
      summary: 'Pick a label column, or save a selection.',
      explanation: `Pick a label column, or save a selection to start ${MY_SELECTIONS}.`,
      persistence: 'Colours, groups and card comparisons are a temporary view, not saved with the dashboard.',
    };
  }
  const mine = isMySelections({ name: active.name });
  const sharing: SourceSharing = ephemeral
    ? 'page'
    : active.scope === 'shared'
      ? 'shared'
      : 'private';
  const where =
    active.scope === 'account'
      ? 'your account'
      : active.scope === 'browser'
        ? 'this browser'
        : null;
  return {
    badge: mine ? MY_SELECTIONS : `Annotation: ${active.name}`,
    kind: mine ? 'mine' : 'annotation',
    sharing,
    sharingLabel:
      sharing === 'shared'
        ? 'Shared'
        : sharing === 'page'
          ? 'This page only'
          : where === 'your account'
            ? 'Private to you'
            : 'Private, this browser',
    summary: `Switching keeps every set. ${
      sharing === 'shared'
        ? 'Labels are shared on this dashboard.'
        : sharing === 'page'
          ? 'Labels last until this page closes.'
          : `Labels stay in ${where ?? 'this browser'}.`
    }`,
    explanation: `${
      mine
        ? 'One group per selection you save.'
        : 'One group per label of this Metadata column.'
    } Switching source keeps every set: nothing is deleted.`,
    persistence:
      sharing === 'shared'
        ? 'Temporary view: colours and comparisons are not saved with the dashboard. These labels are shared on it: everyone who opens it sees them, read-only.'
        : sharing === 'page'
          ? 'Temporary view: kept until this page closes, and not saved with the dashboard.'
          : `Temporary view: colours and comparisons are not saved with the dashboard. The labels stay in ${where ?? 'this browser'}, visible to you only.`,
  };
}

/** Each group's share of the keys held by all the groups, 0 to 1. */
export function groupShares(counts: readonly number[]): number[] {
  const total = counts.reduce((sum, n) => sum + Math.max(0, n), 0);
  return counts.map((n) => (total > 0 ? Math.max(0, n) / total : 0));
}

export function formatShare(share: number): string {
  const pct = share * 100;
  if (pct > 0 && pct < 1) return '<1%';
  return `${Math.round(pct)}%`;
}

export interface ReachSummary {
  /** "Colours 3 figures, bands 1 table", or null when nothing is known. */
  line: string | null;
  reached: ReachTile[];
  missed: ReachTile[];
  /** Set when tiles answered and none drew the groups. */
  warning: string | null;
  /** The groups are in use but no tile has answered yet (figures further down
   *  the page mount as they scroll in): say so rather than nothing. */
  pending: boolean;
}

/**
 * Which tiles the groups reached. `active` is whether the dashboard is asked
 * to colour by groups at all: otherwise nobody was asked, and nothing is said.
 *
 * The warning counts the components that answered, the same ones the line
 * counts, and says only that none of them drew the groups: a tile that never
 * reports (a card, a map) is not in the count, so the sentence does not claim
 * to speak for the whole tab.
 */
export function summarizeReach(
  reach: GroupReachSnapshot,
  active: boolean,
  options: { subject?: 'groups' | 'column'; waited?: boolean } = {},
): ReachSummary {
  const { subject = 'groups', waited = false } = options;
  if (!active) return { line: null, reached: [], missed: [], warning: null, pending: false };
  if (reach.reported === 0) {
    // Some tabs hold no tile that can answer (cards, maps, text): after a
    // short wait say so, rather than keep "Checking" on screen for good.
    return waited
      ? { line: null, reached: [], missed: [], warning: 'Reaches no figure on this tab.', pending: false }
      : { line: null, reached: [], missed: [], warning: null, pending: true };
  }
  const reached = reach.tiles.filter((t) => t.applied);
  const missed = reach.tiles.filter((t) => !t.applied);
  const parts = describeReach(reach.tiles);
  return {
    line: parts.length ? parts.join(', ') : null,
    reached,
    missed,
    warning: noTileReceivesGroups(reach)
      ? subject === 'column'
        ? 'No figure or table has drawn this column. A tile ignores it when its data lacks the column.'
        : 'No figure or table has drawn these groups. A tile ignores them when its data lacks the grouping column.'
      : null,
    pending: false,
  };
}

/**
 * Rows each group covers in `rows`: a row belongs to a group when its value in
 * `column` is one of the group's keys. A group of keys that are not unique per
 * row (a variety, a sample with several reads) covers many rows, which is the
 * number a reader means by "size".
 */
export function countGroupRows(
  rows: readonly Record<string, unknown>[],
  column: string,
  groups: readonly { id: string; values: readonly string[] }[],
): Record<string, number> {
  const owners = new Map<string, string[]>();
  for (const g of groups) {
    for (const v of g.values) {
      const list = owners.get(v) ?? [];
      list.push(g.id);
      owners.set(v, list);
    }
  }
  const out: Record<string, number> = Object.fromEntries(groups.map((g) => [g.id, 0]));
  for (const row of rows) {
    const v = row[column];
    if (v === null || v === undefined) continue;
    for (const id of owners.get(String(v)) ?? []) out[id] += 1;
  }
  return out;
}

export interface GroupSize {
  /** "50 rows · 1 variety", or "2 values" when row counts are unknown. */
  text: string;
  /** Share of the table's rows, or of the groups' keys when rows are unknown. */
  share: number;
  /** What the share is a share of. */
  basis: 'rows' | 'values';
}

/**
 * What a group card says about its size. `rows` is the number of rows the group
 * covers and `totalRows` the table's, both null when not read (a big table, a
 * past version): the card then counts keys and says "values".
 */
export function describeGroupSize(input: {
  keys: number;
  keyColumn: string;
  rows: number | null;
  totalRows: number | null;
  /** The keys held by all groups, for the fallback share. */
  keysInAllGroups: number;
}): GroupSize {
  const { keys, keyColumn, rows, totalRows, keysInAllGroups } = input;
  if (rows !== null && totalRows !== null && totalRows > 0) {
    const noun = keys === 1 ? keyColumn : `${keyColumn} values`;
    return {
      text: `${rows.toLocaleString()} ${rows === 1 ? 'row' : 'rows'} \u00b7 ${keys.toLocaleString()} ${noun}`,
      share: Math.min(1, rows / totalRows),
      basis: 'rows',
    };
  }
  return {
    text: `${keys.toLocaleString()} ${keys === 1 ? 'value' : 'values'}`,
    share: keysInAllGroups > 0 ? keys / keysInAllGroups : 0,
    basis: 'values',
  };
}

/** What the figures are coloured by: the first of the panel's two questions. */
export type ColourByView = 'none' | 'groups' | 'column';

/** A segment clicked before it can take effect: Groups with no group yet (the
 *  source picker lives inside it), Column with no column chosen. */
export type PendingView = 'groups' | 'column' | null;

/**
 * The segment shown under "Colour by". `colorBy` is the truth; `pending` only
 * holds the choice while `colorBy` is still `none`, so the segment does not
 * snap back the instant it is clicked.
 */
export function colourByView(colorBy: ColorByState, pending: PendingView): ColourByView {
  if (colorBy.kind !== 'none') return colorBy.kind;
  return pending ?? 'none';
}

/** How the figures draw the groups or column: overlaid in one chart, or one
 *  panel per group. */
export type FigureDisplay = 'overlay' | 'split';

export const figureDisplayValue = (displayMode: GroupingDisplay): FigureDisplay =>
  displayMode === 'facet' ? 'split' : 'overlay';

export const figureDisplayMode = (next: FigureDisplay): GroupingDisplay =>
  next === 'split' ? 'facet' : 'color';

/** Which blocks of the panel show for a given "Colour by". Figures and cards
 *  are two separate questions: how figures show the groups, and whether the
 *  summary cards break down by them (by group, or by the values of a column). */
export interface PanelBlocks {
  /** Source picker, its badges and note, lasso hint, guide, cards of groups. */
  groups: boolean;
  /** The column picker. */
  columnPicker: boolean;
  /** The column's values with their colours. */
  columnValues: boolean;
  /** The one-line hint under "None". */
  noneHint: boolean;
  /** The Figures section: Overlay / Split. */
  figures: boolean;
  /** "Show ungrouped (Other)". */
  showOther: boolean;
  /** The Cards section: "Break cards down by group" (or by value). */
  cards: boolean;
  /** Under Column with no column yet: the section shows, its switch disabled
   *  until a column is picked (there are no values to break down by). */
  cardsNeedColumn: boolean;
  /** "Show overall (All)", a reference entry of the card breakdown. */
  showOverall: boolean;
}

/**
 * Everything below "Colour by" depends on that choice, so what does not apply
 * is hidden. Cards follow the colouring: one entry per group, or per value of
 * the chosen column. With no colouring there is nothing for them to follow;
 * under Column the section shows at once, its switch waiting for the column.
 */
export function panelBlocks(
  view: ColourByView,
  state: { columnChosen: boolean; compareInCards: boolean },
): PanelBlocks {
  return {
    groups: view === 'groups',
    columnPicker: view === 'column',
    columnValues: view === 'column' && state.columnChosen,
    noneHint: view === 'none',
    figures: view !== 'none',
    showOther: view === 'groups',
    cards: view === 'groups' || view === 'column',
    cardsNeedColumn: view === 'column' && !state.columnChosen,
    showOverall:
      (view === 'groups' || (view === 'column' && state.columnChosen)) && state.compareInCards,
  };
}

/** Whether "Reset" has anything to put back. `compareInCards` is the effective
 *  switch; its default is `CARDS_DEFAULT` (on live, off in a static bundle). */
export function canResetAnalysis(state: {
  colorBy: ColorByState;
  compareInCards: boolean;
  displayMode: GroupingDisplay;
  showOther: boolean;
  showOverall: boolean;
  hasSource: boolean;
}): boolean {
  return !(
    state.colorBy.kind === 'none' &&
    state.compareInCards === CARDS_DEFAULT &&
    state.displayMode === 'color' &&
    state.showOther &&
    state.showOverall &&
    !state.hasSource
  );
}

/** The words of the Cards section, which break down by groups or by values. */
export const CARDS_NEED_COLUMN_HINT = 'Pick a column first';

export function cardsCopy(view: ColourByView): {
  label: string;
  hint: string;
  description: string;
} {
  const byValue = view === 'column';
  return {
    label: byValue ? 'Break cards down by value' : 'Break cards down by group',
    hint: byValue ? 'How summary cards report the column values' : 'How summary cards report the groups',
    description: byValue
      ? 'Each card shows its metric once per value of the column instead of once overall.'
      : 'Each card shows its metric once per group instead of once overall.',
  };
}
