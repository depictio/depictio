import { useCallback, useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react';
import { notifications } from '@mantine/notifications';
import {
  convertLegacyGroups,
  describeConversion,
  editColumn,
  groupFromSelectionFilter,
  isMySelections,
  labelGroupKey,
  nextGroupColor,
  removeLabel,
  renameLabel,
  saveSelectionAsLabel,
  undoConflicts,
} from 'depictio-react-core';
import type {
  AnnotationColumn,
  AnnotationTarget,
  DashboardAnnotations,
  InteractiveFilter,
  SelectionGroup,
  SelectionGroupsApi,
} from 'depictio-react-core';

import type { DashboardAnnotationsState } from './useDashboardAnnotations';
import type { AnnotationTablesState } from './useAnnotationTables';

/** A sentence the Analysis panel keeps on screen until it is dismissed. */
export interface GroupingNotice {
  id: number;
  text: string;
  /** Put things back as they were (the earlier groups that overlapped). */
  undo?: () => void;
}

export interface GroupingSource {
  /** The selection becomes a label of "My selections". Null when it cannot (see
   *  `createFailure`). A label of the dashboard's shared column is saved on the
   *  server first, so that answer is a promise: a refusal (a published
   *  dashboard, a lost permission) leaves the selection where it was. */
  createGroup: (
    filter: InteractiveFilter,
    name: string,
    color?: string,
  ) => SelectionGroup | null | Promise<SelectionGroup | null>;
  /** Why the last `createGroup` returned null, in the budget's wording. */
  createFailure: () => string | null;
  /** Rename (a label of "My selections") or recolour a group. */
  updateGroup: (id: string, patch: { name?: string; color?: string }) => void;
  /** Delete a hand-made group for good, or hide a label of another column. */
  deleteGroup: (id: string) => void;
  /** Pick the one grouping source (a label column), or none. */
  pickLabelColumn: (id: string | null) => void;
  /** The groups whose names a new one must not take, and whose colours it avoids:
   *  the active column's and the labels of every "My selections" column. */
  namingGroups: SelectionGroup[];
  notice: GroupingNotice | null;
  dismissNotice: () => void;
  /** Set when a conversion made a column active without being asked; read by
   *  `useArmAnalysisOnCompare` so it does not arm the analysis for it. */
  quietColumn: MutableRefObject<string | null>;
}

interface Args {
  groupsApi: SelectionGroupsApi;
  /** The reader's own annotations (not the shared ones). */
  own: DashboardAnnotationsState;
  tables: Pick<
    AnnotationTablesState,
    'tables' | 'shared' | 'canShare' | 'loaded' | 'ok' | 'saveShared'
  >;
  /** Own and shared columns, as the reader sees them. */
  view: DashboardAnnotations | null;
  /** A `?version=` view of a past version: nothing is written from it. */
  preview?: boolean;
}

function errorToast(message: string): void {
  notifications.show({ color: 'red', message });
}

/**
 * One grouping source at a time (#1613): hand-made groups are labels of the
 * session annotation column "My selections", and the Analysis panel draws the
 * one active label column. This hook is the glue the roots share: it writes a
 * saved selection into that column (the reader's own, or the dashboard's
 * shared one), renames and deletes its labels, picks the source, and turns the
 * groups of earlier versions into labels once.
 */
export function useGroupingSource({ groupsApi, own, tables, view, preview = false }: Args): GroupingSource {
  const { annotations, setAnnotations, loaded, loadError, pending, saveError, browserUnavailable } = own;
  const { shared, canShare, saveShared } = tables;
  const { groups, legacyGroups, labelStyles } = groupsApi;

  // The newest values, read by callbacks that run several times in one event.
  const ownRef = useRef(annotations);
  ownRef.current = annotations;
  const sharedRef = useRef(shared);
  sharedRef.current = shared;
  const failure = useRef<string | null>(null);
  const quietColumn = useRef<string | null>(null);
  const [notice, setNotice] = useState<GroupingNotice | null>(null);
  const noticeId = useRef(0);

  const say = useCallback((text: string, undo?: () => void) => {
    noticeId.current += 1;
    setNotice({ id: noticeId.current, text, undo });
  }, []);
  const dismissNotice = useCallback(() => setNotice(null), []);

  const writeOwn = useCallback(
    (next: DashboardAnnotations) => {
      ownRef.current = next;
      setAnnotations(next);
    },
    [setAnnotations],
  );
  const writeShared = useCallback(
    (next: AnnotationColumn[], rollback?: () => void) => {
      const before = sharedRef.current;
      sharedRef.current = next;
      void saveShared(next).then((error) => {
        if (!error) return;
        // A refused save leaves the server with the labels it had: put them
        // (and what was derived from the edit) back, or the next save would
        // resend the edit that failed. A later edit already built on this one
        // owns the ref by now and is left alone.
        if (sharedRef.current === next) sharedRef.current = before;
        rollback?.();
        errorToast(error);
      });
    },
    [saveShared],
  );

  // Whether the account may keep labels on a table and key: the server refuses
  // a whole save otherwise, so such a column stays in this browser.
  const accountEligible = useCallback(
    (target: AnnotationTarget) =>
      tables.tables.some(
        (t) => t.dc_id === target.dcId && t.eligible && t.key_columns.includes(target.keyColumn),
      ),
    [tables.tables],
  );

  const columnOf = useCallback(
    (id: string) => view?.columns.find((c) => c.id === id),
    [view],
  );

  const namingGroups = useMemo(() => {
    const out = [...groups];
    for (const c of view?.columns ?? []) {
      if (!isMySelections(c) || c.id === view?.activeColumnId) continue;
      for (const label of new Set(Object.values(c.values))) {
        const look = labelStyles[labelGroupKey(c.id, label)];
        out.push({
          id: `annotation:${c.id}:${label}`,
          name: label,
          color: look?.color ?? '',
          dcId: c.dcId,
          columnName: c.keyColumn,
          values: [],
          createdAt: 0,
          filterActive: false,
          annotationColumnId: c.id,
          annotationLabel: label,
        });
      }
    }
    return out;
  }, [groups, view, labelStyles]);

  const createGroup = useCallback(
    (
      filter: InteractiveFilter,
      name: string,
      color?: string,
    ): SelectionGroup | null | Promise<SelectionGroup | null> => {
      failure.current = null;
      const draft = groupFromSelectionFilter(filter, name, color ?? nextGroupColor(namingGroups));
      if (!draft) return null;
      if (!draft.dcId) {
        failure.current = 'This selection is not tied to a table, so it cannot be saved as a group.';
        return null;
      }
      const saved = saveSelectionAsLabel({
        own: ownRef.current,
        shared: sharedRef.current,
        canShare,
        target: { dcId: draft.dcId, keyColumn: draft.columnName },
        keys: draft.values,
        name: draft.name,
        accountEligible,
      });
      if (!saved.ok) {
        failure.current = saved.reason;
        return null;
      }
      const group: SelectionGroup = {
        ...draft,
        id: `annotation:${saved.columnId}:${saved.label}`,
        name: saved.label,
        annotationColumnId: saved.columnId,
        annotationLabel: saved.label,
      };
      const finish = (next: DashboardAnnotations) => {
        writeOwn(next);
        // A label the move emptied is gone: its colour is not kept for a name
        // someone gives again.
        for (const gone of saved.emptied) groupsApi.forgetLabelStyle(saved.columnId, gone);
        const parts = [
          saved.message,
          saved.switched ? `Grouping by ${saved.columnName} now: one grouping source at a time.` : null,
        ].filter((p): p is string => Boolean(p));
        if (parts.length > 0) notifications.show({ color: 'blue', message: parts.join(' ') });
      };
      // Set before the label exists, so the group is drawn in the colour asked for.
      groupsApi.setLabelStyle(saved.columnId, saved.label, { color: draft.color, filterActive: false });
      if (!saved.shared) {
        finish(saved.own);
        return group;
      }
      // The dashboard's shared column: the server answers first, and a refusal
      // (published dashboard, lost permission) keeps the selection in the form.
      const before = sharedRef.current;
      sharedRef.current = saved.shared;
      return saveShared(saved.shared).then((error) => {
        if (error) {
          sharedRef.current = before;
          failure.current = error;
          groupsApi.forgetLabelStyle(saved.columnId, saved.label);
          return null;
        }
        const base = ownRef.current ?? saved.own;
        finish({ ...base, activeColumnId: saved.columnId });
        return group;
      });
    },
    [namingGroups, groupsApi, canShare, accountEligible, writeOwn, saveShared],
  );

  const createFailure = useCallback(() => failure.current, []);

  const groupColumn = useCallback(
    (id: string): { group: SelectionGroup; column: AnnotationColumn } | null => {
      const group = groups.find((g) => g.id === id);
      const column = group?.annotationColumnId ? columnOf(group.annotationColumnId) : undefined;
      return group && column ? { group, column } : null;
    },
    [groups, columnOf],
  );

  /** Apply an edit to a column wherever it lives; says so when it cannot. */
  const applyEdit = useCallback(
    (
      columnId: string,
      edit: (c: AnnotationColumn) => AnnotationColumn,
      rollback?: () => void,
    ): boolean => {
      const done = editColumn(ownRef.current, sharedRef.current, canShare, columnId, edit);
      if (!done) {
        notifications.show({
          color: 'orange',
          message: 'These labels are shared on this dashboard: only whoever shares them can change them.',
        });
        return false;
      }
      writeOwn(done.own);
      if (done.shared) writeShared(done.shared, rollback);
      return true;
    },
    [canShare, writeOwn, writeShared],
  );

  const updateGroup = useCallback(
    (id: string, patch: { name?: string; color?: string }) => {
      const hit = groupColumn(id);
      if (patch.name?.trim() && hit && isMySelections(hit.column)) {
        const from = hit.group.annotationLabel ?? hit.group.name;
        const renamed = renameLabel(hit.column, from, patch.name);
        if (renamed && renamed.label !== from) {
          const look = labelStyles[labelGroupKey(hit.column.id, from)];
          const restore = () => {
            groupsApi.setLabelStyle(hit.column.id, from, {
              color: look?.color ?? hit.group.color,
              filterActive: look?.filterActive ?? hit.group.filterActive,
            });
            groupsApi.forgetLabelStyle(hit.column.id, renamed.label);
          };
          if (applyEdit(hit.column.id, () => renamed.column, restore)) {
            groupsApi.setLabelStyle(hit.column.id, renamed.label, {
              color: patch.color ?? hit.group.color,
              filterActive: look?.filterActive ?? hit.group.filterActive,
            });
            groupsApi.forgetLabelStyle(hit.column.id, from);
            return;
          }
        }
      }
      if (patch.color) groupsApi.updateGroup(id, { color: patch.color });
    },
    [groupColumn, applyEdit, groupsApi, labelStyles],
  );

  const deleteGroup = useCallback(
    (id: string) => {
      const hit = groupColumn(id);
      if (hit && isMySelections(hit.column)) {
        const label = hit.group.annotationLabel ?? hit.group.name;
        const look = labelStyles[labelGroupKey(hit.column.id, label)];
        const restore = () =>
          groupsApi.setLabelStyle(hit.column.id, label, {
            color: look?.color ?? hit.group.color,
            filterActive: look?.filterActive ?? hit.group.filterActive,
          });
        if (applyEdit(hit.column.id, (c) => removeLabel(c, label), restore)) {
          groupsApi.forgetLabelStyle(hit.column.id, label);
          // The group list follows the labels; the hook only degrades "by
          // groups" mode when the last one goes. Nothing is hidden: the label
          // is gone, and a new one of the same name must show.
          groupsApi.deleteGroup(id, { hide: false });
        }
        return;
      }
      groupsApi.deleteGroup(id);
    },
    [groupColumn, applyEdit, groupsApi, labelStyles],
  );

  const pickLabelColumn = useCallback(
    (id: string | null) => {
      const base = ownRef.current ?? { version: 2 as const, columns: [], activeColumnId: null };
      writeOwn({ ...base, activeColumnId: id });
    },
    [writeOwn],
  );

  // The groups of earlier versions become labels, once. It waits for the labels
  // and the tables to be read (a column the account cannot hold must stay in
  // this browser, and a failed read says nothing about which can), never runs
  // on a past version, and never runs twice for the same state. Only the groups
  // it converted are adopted; the others keep filtering where they were.
  const seen = useRef<Set<string>>(new Set());
  const { adoptLegacy, releaseLegacy } = groupsApi;
  const [awaiting, setAwaiting] = useState(false);
  useEffect(() => {
    if (preview || !loaded || loadError || !tables.loaded || !tables.ok) return;
    // Each group once (also under StrictMode, which runs the effect twice, and
    // after an adoption shrank the list to the groups that were skipped).
    const fresh = legacyGroups.filter((g) => !seen.current.has(g.id));
    if (fresh.length === 0) return;
    for (const g of fresh) seen.current.add(g.id);
    const result = convertLegacyGroups(ownRef.current, fresh, {
      sharedNames: sharedRef.current.map((c) => c.name),
      accountEligible,
    });
    if (!result) return;
    if (result.convertedIds.length > 0) {
      const active = result.own.activeColumnId;
      quietColumn.current = active !== ownRef.current?.activeColumnId ? active : null;
      writeOwn(result.own);
      adoptLegacy(result.styles, result.convertedIds);
      setAwaiting(true);
    }
    const text = describeConversion(result);
    if (text) {
      const conflicts = result.conflicts;
      say(
        text,
        conflicts.length > 0
          ? () => {
              if (ownRef.current) writeOwn(undoConflicts(ownRef.current, conflicts));
              setNotice(null);
            }
          : undefined,
      );
      notifications.show({ color: result.skipped.length > 0 ? 'orange' : 'blue', message: text });
    }
  }, [
    preview,
    loaded,
    loadError,
    tables.loaded,
    tables.ok,
    legacyGroups,
    accountEligible,
    writeOwn,
    adoptLegacy,
    say,
  ]);

  // The earlier groups stay in storage until the labels that replace them are
  // kept: a save to the account is debounced and may fail, and a tab closed
  // in between would lose the groups with nothing to show for them.
  useEffect(() => {
    if (!awaiting || pending || saveError || browserUnavailable) return;
    releaseLegacy();
    setAwaiting(false);
  }, [awaiting, pending, saveError, browserUnavailable, releaseLegacy]);

  return {
    createGroup,
    createFailure,
    updateGroup,
    deleteGroup,
    pickLabelColumn,
    namingGroups,
    notice,
    dismissNotice,
    quietColumn,
  };
}
