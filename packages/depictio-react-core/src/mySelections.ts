/**
 * "My selections": hand-made groups as a label column (#1613).
 *
 * A lasso or a table selection saved as a group is not a second list next to
 * the label columns: it writes its name onto the keys it holds, in an
 * ordinary session annotation column called "My selections". The Analysis
 * panel then has one grouping source at a time (the active label column), and
 * "My selections" is one source among the others: it can be shared like any
 * other label column, and the budget of 24 groups applies to it alone.
 *
 * A key carries at most one label per column, so saving a selection that
 * overlaps an earlier group moves those keys; `describeMoves` says so.
 *
 * Everything here is pure: the viewer hook writes the results where the
 * labels live (the account, the browser, or the dashboard's shared labels).
 */

import { annotationColumnBudget, distinctLabels } from './annotationGroups';
import {
  labelGroupKey,
  type LabelStyles,
  MAX_GROUP_VALUES,
  type SelectionGroup,
} from './selectionGroups';
import {
  type AnnotationColumn,
  type AnnotationTarget,
  type DashboardAnnotations,
  emptyAnnotations,
  MAX_ANNOTATION_COLUMNS,
  MAX_ANNOTATION_KEYS,
  MAX_LABEL_LENGTH,
  newAnnotationId,
} from './sessionAnnotations';

/** The default name of the column hand-made groups are written to. */
export const MY_SELECTIONS = 'My selections';

/** The server's name for rows in no group; a label may not take it. */
const OTHER_LABEL = 'Other';

/** Whether a column is one of the hand-made-group columns, by its name. */
export function isMySelections(column: Pick<AnnotationColumn, 'name'>): boolean {
  return column.name === MY_SELECTIONS || column.name.startsWith(`${MY_SELECTIONS} (`);
}

/** The "My selections" column of one table and key, if there is one. */
export function findMySelections(
  columns: readonly AnnotationColumn[],
  target: AnnotationTarget,
): AnnotationColumn | undefined {
  return columns.find(
    (c) => isMySelections(c) && c.dcId === target.dcId && c.keyColumn === target.keyColumn,
  );
}

/**
 * The name of a new "My selections" column: plain when free, else qualified by
 * its key column ("My selections (sample_id)"), so every selection on another
 * table or key has a column of its own rather than being dropped or merged.
 */
export function newColumnName(taken: Iterable<string>, keyColumn: string): string {
  const used = new Set(taken);
  if (!used.has(MY_SELECTIONS)) return MY_SELECTIONS;
  const named = `${MY_SELECTIONS} (${keyColumn})`.slice(0, MAX_LABEL_LENGTH);
  if (!used.has(named)) return named;
  for (let n = 2; ; n += 1) {
    const candidate = `${MY_SELECTIONS} (${keyColumn} ${n})`.slice(0, MAX_LABEL_LENGTH);
    if (!used.has(candidate)) return candidate;
  }
}

/** `desired` as a label no other label of the column uses, or null when blank. */
export function uniqueLabel(desired: string, taken: Iterable<string>): string | null {
  const used = new Set(taken);
  used.add(OTHER_LABEL);
  const base = desired.trim().slice(0, MAX_LABEL_LENGTH);
  if (!base) return null;
  if (!used.has(base)) return base;
  for (let n = 2; ; n += 1) {
    const suffix = ` ${n}`;
    const candidate = base.slice(0, MAX_LABEL_LENGTH - suffix.length) + suffix;
    if (!used.has(candidate)) return candidate;
  }
}

// --- Moving keys between labels ----------------------------------------------

/** Keys that left a label for another one. */
export interface Move {
  from: string;
  count: number;
}

export interface Assignment {
  column: AnnotationColumn;
  moved: Move[];
  /** Labels the move left without a key (they are gone from the column). */
  emptied: string[];
}

/** Put `label` on `keys` in `column`; a key held by another label moves. */
export function assignLabel(
  column: AnnotationColumn,
  keys: readonly string[],
  label: string,
): Assignment {
  const values = { ...column.values };
  const counts = new Map<string, number>();
  for (const key of new Set(keys)) {
    const before = values[key];
    if (before === label) continue;
    if (before) counts.set(before, (counts.get(before) ?? 0) + 1);
    values[key] = label;
  }
  const left = new Set(Object.values(values));
  const moved = [...counts].map(([from, count]) => ({ from, count }));
  return {
    column: { ...column, values },
    moved,
    emptied: moved.map((m) => m.from).filter((from) => !left.has(from)),
  };
}

/** "3 values", or "3 <key column> values" when the column is known: a count of
 *  keys, which are rows of the table only when the key is unique. */
const countValues = (n: number, keyColumn?: string) =>
  `${n.toLocaleString()} ${keyColumn ? `${keyColumn} ` : ''}${n === 1 ? 'value' : 'values'}`;

/**
 * What a save moved, in a sentence ("3 variety values moved from Group 1"), or
 * null when it moved nothing. Several sources read "3 variety values moved from
 * Group 1, 2 from Group 2". A label the move emptied is named last. It counts
 * values of the key column, not rows or samples: one value may be many rows.
 */
export function describeMoves(
  moved: readonly Move[],
  emptied: readonly string[] = [],
  keyColumn?: string,
): string | null {
  if (moved.length === 0) return null;
  const parts = moved.map((m, i) =>
    i === 0 ? `${countValues(m.count, keyColumn)} moved from ${m.from}` : `${m.count.toLocaleString()} from ${m.from}`,
  );
  const tail =
    emptied.length === 0
      ? ''
      : emptied.length === 1
        ? ` ${emptied[0]} is empty now, so it is gone.`
        : ` ${emptied.join(', ')} are empty now, so they are gone.`;
  return `${parts[0]}${parts.slice(1).map((p) => `, ${p}`).join('')}.${tail}`;
}

// --- Saving a selection -------------------------------------------------------

export interface SaveSelectionInput {
  /** The reader's own annotations (null: none yet). */
  own: DashboardAnnotations | null;
  /** The labels shared on the dashboard. */
  shared: readonly AnnotationColumn[];
  /** Whether this reader may change the shared labels. */
  canShare: boolean;
  /** The table and key column the selected values belong to. */
  target: AnnotationTarget;
  keys: readonly string[];
  /** The group's name: it becomes the label. */
  name: string;
  /** Whether the account may keep labels on this table and key (the server
   *  refuses a whole save otherwise). A column made for a target it may not
   *  is kept in this browser only. Default: yes. */
  accountEligible?: (target: AnnotationTarget) => boolean;
}

export type SaveSelectionResult =
  | {
      ok: true;
      /** The reader's own annotations after the save (the column is active). */
      own: DashboardAnnotations;
      /** The shared labels after the save, or null when they did not change. */
      shared: AnnotationColumn[] | null;
      columnId: string;
      columnName: string;
      /** The label the keys now carry (the name asked for, made unique). */
      label: string;
      created: boolean;
      /** Another grouping source was active and is now replaced by this one. */
      switched: boolean;
      moved: Move[];
      emptied: string[];
      message: string | null;
    }
  | { ok: false; reason: string };

/**
 * Write a selection into "My selections" as one label. The column is the one
 * of the selection's table and key (the reader's own, else the shared one when
 * they may change it), created when there is none. It becomes the active
 * grouping source: a group saved into a column that is not drawn would vanish.
 */
export function saveSelectionAsLabel(input: SaveSelectionInput): SaveSelectionResult {
  const { shared, canShare, target } = input;
  const eligible = input.accountEligible?.(target) ?? true;
  const keys = [...new Set(input.keys.filter((k) => k !== ''))];
  if (keys.length === 0) return { ok: false, reason: 'Nothing is selected.' };
  if (keys.length > MAX_GROUP_VALUES) {
    return {
      ok: false,
      reason: `A group holds at most ${MAX_GROUP_VALUES.toLocaleString()} values.`,
    };
  }
  const own = input.own ?? emptyAnnotations();
  const ownHit = findMySelections(own.columns, target);
  const sharedHit = ownHit || !canShare || !eligible ? undefined : findMySelections(shared, target);
  const hit = ownHit ?? sharedHit;
  if (!hit && own.columns.length + shared.length >= MAX_ANNOTATION_COLUMNS) {
    return {
      ok: false,
      reason: `At most ${MAX_ANNOTATION_COLUMNS} annotations: remove one in Metadata to save a selection.`,
    };
  }
  const base: AnnotationColumn = hit ?? {
    id: newAnnotationId(),
    name: newColumnName([...own.columns, ...shared].map((c) => c.name), target.keyColumn),
    dcId: target.dcId,
    keyColumn: target.keyColumn,
    values: {},
    ...(eligible ? {} : { local: true as const }),
  };
  const label = uniqueLabel(input.name, distinctLabels(base));
  if (!label) return { ok: false, reason: 'A group needs a name.' };
  const { column, moved, emptied } = assignLabel(base, keys, label);
  if (Object.keys(column.values).length > MAX_ANNOTATION_KEYS) {
    return {
      ok: false,
      reason: `"${column.name}" can label at most ${MAX_ANNOTATION_KEYS.toLocaleString()} rows.`,
    };
  }
  const budget = annotationColumnBudget(column);
  if (!budget.ok) return { ok: false, reason: `${budget.reason} Remove a group first.` };

  const inShared = sharedHit !== undefined;
  const nextOwn: DashboardAnnotations = {
    ...own,
    columns: inShared
      ? own.columns
      : hit
        ? own.columns.map((c) => (c.id === column.id ? column : c))
        : [...own.columns, column],
    activeColumnId: column.id,
  };
  return {
    ok: true,
    own: nextOwn,
    shared: inShared ? shared.map((c) => (c.id === column.id ? column : c)) : null,
    columnId: column.id,
    columnName: column.name,
    label,
    created: !hit,
    switched: own.activeColumnId !== null && own.activeColumnId !== column.id,
    moved,
    emptied,
    message: describeMoves(moved, emptied, target.keyColumn),
  };
}

// --- Editing a label column in place ------------------------------------------

export interface ColumnEdit {
  own: DashboardAnnotations;
  /** The shared labels after the edit, or null when they did not change. */
  shared: AnnotationColumn[] | null;
}

/** Apply `edit` to a column wherever it lives; null when it cannot be changed here. */
export function editColumn(
  own: DashboardAnnotations | null,
  shared: readonly AnnotationColumn[],
  canShare: boolean,
  columnId: string,
  edit: (column: AnnotationColumn) => AnnotationColumn,
): ColumnEdit | null {
  const mine = own?.columns.find((c) => c.id === columnId);
  if (own && mine) {
    return {
      own: { ...own, columns: own.columns.map((c) => (c.id === columnId ? edit(c) : c)) },
      shared: null,
    };
  }
  if (canShare && shared.some((c) => c.id === columnId)) {
    return {
      own: own ?? emptyAnnotations(),
      shared: shared.map((c) => (c.id === columnId ? edit(c) : c)),
    };
  }
  return null;
}

/** `column` without `label`: every key that carried it is unlabelled. */
export function removeLabel(column: AnnotationColumn, label: string): AnnotationColumn {
  const values: Record<string, string> = {};
  for (const [key, value] of Object.entries(column.values)) if (value !== label) values[key] = value;
  return { ...column, values };
}

/** `column` with `from` renamed `to` (made unique among the other labels). */
export function renameLabel(
  column: AnnotationColumn,
  from: string,
  to: string,
): { column: AnnotationColumn; label: string } | null {
  const label = uniqueLabel(
    to,
    distinctLabels(column).filter((l) => l !== from),
  );
  if (!label) return null;
  if (label === from) return { column, label };
  const values: Record<string, string> = {};
  for (const [key, value] of Object.entries(column.values)) values[key] = value === from ? label : value;
  return { column: { ...column, values }, label };
}

// --- Converting the groups of earlier versions --------------------------------

/** Keys that two groups of an earlier version both held; the first kept them. */
export interface LegacyConflict {
  columnId: string;
  /** The label that kept the keys (the earlier group's). */
  kept: string;
  /** The label that lost them. */
  lost: string;
  keys: string[];
}

/** A group that could not be converted, and why. */
export interface LegacySkip {
  name: string;
  reason: string;
}

export interface LegacyConversion {
  /** The reader's annotations with the groups written as labels. */
  own: DashboardAnnotations;
  /** Colour and filter toggle of each converted group, as label styles. */
  styles: LabelStyles;
  /** Groups that now exist as labels (counting those found there already). */
  converted: number;
  /** The ids of the groups that are done with: converted, found as labels
   *  already, or wholly contained in an earlier group of their column. The
   *  others (`skipped`) are not touched and must stay where they are. */
  convertedIds: string[];
  skipped: LegacySkip[];
  conflicts: LegacyConflict[];
  /** The "My selections" columns the groups went to, in order of first use. */
  columnIds: string[];
}

/**
 * Turn the hand-made groups of earlier versions (lasso, table selection, kept
 * in this browser, possibly on several columns) into labels of "My selections".
 *
 * Keying: a group is a set of values of one column of one table, and a label
 * column is a map from the keys of one column of one table to labels, so the
 * least lossy home of a group is the column keyed on its own `(table, column)`:
 * nothing is re-keyed, and the groups the charts derive from it are the very
 * ones the reader drew. The first pair found gets "My selections"; another
 * pair gets "My selections (<column>)" rather than being merged or dropped.
 * A group with no table cannot be keyed and is reported, never silently lost.
 *
 * A key holds one label per column. When two groups of a column claim it, the
 * earlier group keeps it and the conflict is returned once, aggregated, for an
 * undo (`undoConflicts`). Pure and idempotent: a group already present as a
 * label with the same keys is not converted again, and no groups, no change.
 *
 * Returns null when there is nothing to convert. When something is converted,
 * the first column used becomes the active one: those groups were what the
 * reader was looking at, and a converted group that is not drawn would read as
 * lost. The label column picked before stays in the picker.
 */
export function convertLegacyGroups(
  own: DashboardAnnotations | null,
  legacy: readonly SelectionGroup[],
  options: {
    /** Names of the shared columns, which a new column must not take. */
    sharedNames?: Iterable<string>;
    /** Whether the account may keep labels on a table and key; if not, the
     *  column is kept in this browser only (as the group was). Default: yes. */
    accountEligible?: (target: AnnotationTarget) => boolean;
  } = {},
): LegacyConversion | null {
  if (legacy.length === 0) return null;
  const base = own ?? emptyAnnotations();
  let columns = [...base.columns];
  const used = new Set<string>([...(options.sharedNames ?? []), ...columns.map((c) => c.name)]);
  const styles: LabelStyles = {};
  const skipped: LegacySkip[] = [];
  const conflictMap = new Map<string, LegacyConflict>();
  const columnIds: string[] = [];
  const convertedIds: string[] = [];
  let converted = 0;

  for (const g of legacy) {
    const keys = [...new Set(g.values.filter((v) => v !== ''))];
    if (!g.dcId) {
      skipped.push({ name: g.name, reason: 'it was made on no table' });
      continue;
    }
    if (keys.length === 0) {
      skipped.push({ name: g.name, reason: 'it holds no values' });
      continue;
    }
    const target = { dcId: g.dcId, keyColumn: g.columnName };
    let column = findMySelections(columns, target);
    if (!column) {
      if (columns.length >= MAX_ANNOTATION_COLUMNS) {
        skipped.push({ name: g.name, reason: `at most ${MAX_ANNOTATION_COLUMNS} annotations` });
        continue;
      }
      const name = newColumnName(used, g.columnName);
      used.add(name);
      column = {
        id: newAnnotationId(),
        name,
        dcId: g.dcId,
        keyColumn: g.columnName,
        values: {},
        ...(options.accountEligible?.(target) === false ? { local: true as const } : {}),
      };
      columns = [...columns, column];
    }
    const current = column;
    // Already there (a second run, or the labels written by an earlier one). A
    // group that lost some of its keys to an earlier one holds fewer keys as a
    // label than it did as a group, so it is "there" when every key it does not
    // hold now is another label's, and it holds nothing else.
    const held = Object.entries(current.values)
      .filter(([, v]) => v === g.name)
      .map(([k]) => k);
    if (held.length > 0) {
      const own = new Set(keys);
      if (held.every((k) => own.has(k)) && keys.every((k) => current.values[k])) {
        styles[labelGroupKey(current.id, g.name)] = {
          color: g.color,
          filterActive: g.filterActive,
          createdAt: g.createdAt,
        };
        if (!columnIds.includes(current.id)) columnIds.push(current.id);
        convertedIds.push(g.id);
        converted += 1;
        continue;
      }
    }
    const label = uniqueLabel(g.name, distinctLabels(current));
    if (!label) {
      skipped.push({ name: g.name, reason: 'it has no name' });
      continue;
    }
    const free = keys.filter((k) => !current.values[k]);
    if (Object.keys(current.values).length + free.length > MAX_ANNOTATION_KEYS) {
      skipped.push({
        name: g.name,
        reason: `a column labels at most ${MAX_ANNOTATION_KEYS.toLocaleString()} rows`,
      });
      continue;
    }
    const values = { ...current.values };
    let placed = 0;
    for (const key of keys) {
      const kept = values[key];
      if (kept && kept !== label) {
        const id = `${current.id}\u0000${kept}\u0000${label}`;
        const entry = conflictMap.get(id) ?? { columnId: current.id, kept, lost: label, keys: [] };
        entry.keys.push(key);
        conflictMap.set(id, entry);
      } else {
        values[key] = label;
        placed += 1;
      }
    }
    convertedIds.push(g.id);
    styles[labelGroupKey(current.id, label)] = {
      color: g.color,
      filterActive: g.filterActive,
      createdAt: g.createdAt,
    };
    // Every key already went to earlier groups: the label does not exist yet,
    // and counts as no conversion. Its style is kept all the same, for the
    // undo, which gives it its keys back and must not draw it in a default colour.
    if (placed === 0) continue;
    const next = { ...current, values };
    columns = columns.map((c) => (c.id === next.id ? next : c));
    if (!columnIds.includes(next.id)) columnIds.push(next.id);
    converted += 1;
  }

  return {
    own: {
      ...base,
      columns,
      activeColumnId: columnIds.length > 0 ? columnIds[0] : base.activeColumnId,
    },
    styles,
    converted,
    convertedIds,
    skipped,
    conflicts: [...conflictMap.values()],
    columnIds,
  };
}

/** The conflicts' keys, once each. */
export function conflictedKeyCount(conflicts: readonly LegacyConflict[]): number {
  return new Set(conflicts.flatMap((c) => c.keys.map((k) => `${c.columnId}\u0000${k}`))).size;
}

/**
 * Undo the resolution of a conversion's conflicts: each contested key goes to
 * the later group that lost it. A key someone relabelled since is left alone.
 */
export function undoConflicts(
  own: DashboardAnnotations,
  conflicts: readonly LegacyConflict[],
): DashboardAnnotations {
  let columns = own.columns;
  for (const c of conflicts) {
    columns = columns.map((col) => {
      if (col.id !== c.columnId) return col;
      const values = { ...col.values };
      for (const key of c.keys) if (values[key] === c.kept) values[key] = c.lost;
      return { ...col, values };
    });
  }
  return { ...own, columns };
}

/** The reader-facing sentence for a conversion (null when there is nothing to say). */
export function describeConversion(conversion: LegacyConversion): string | null {
  const parts: string[] = [];
  if (conversion.converted > 0) {
    parts.push(
      `${conversion.converted} ${conversion.converted === 1 ? 'group' : 'groups'} moved into ${MY_SELECTIONS}, a label column.`,
    );
  }
  const keys = conflictedKeyCount(conversion.conflicts);
  if (keys > 0) {
    parts.push(
      `${keys.toLocaleString()} ${keys === 1 ? 'value was' : 'values were'} in two groups; a value holds one label, so the earlier group kept it.`,
    );
  }
  if (conversion.skipped.length > 0) {
    parts.push(
      `Not converted: ${conversion.skipped.map((s) => `${s.name} (${s.reason})`).join(', ')}.`,
    );
  }
  return parts.length > 0 ? parts.join(' ') : null;
}
