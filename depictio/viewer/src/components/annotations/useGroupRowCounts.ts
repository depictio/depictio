import { useEffect, useMemo, useState } from 'react';
import { countGroupRows, type SelectionGroup } from 'depictio-react-core';

import { readAnnotationTable } from './annotationTableRead';

/** What the Analysis panel quotes of a group's size: the rows it covers in its
 *  table, and that table's rows. */
export type GroupRows = Record<string, { rows: number; totalRows: number }>;

/**
 * Row counts of the groups, from the same cached read the Metadata panel uses
 * (`readAnnotationTable`): a group's keys are not one row each (a variety, a
 * sample with several reads), so "1" says little. Empty until read, and for a
 * past version or a table too big to read, where the panel falls back to
 * counting keys.
 */
export function useGroupRowCounts(
  dashboardId: string | undefined,
  groups: SelectionGroup[],
  enabled: boolean,
): GroupRows {
  const [rows, setRows] = useState<GroupRows>({});
  // Stable across renders that keep the same groups: the effect re-reads only
  // when a group's table, key column or keys change.
  const signature = useMemo(
    () => JSON.stringify(groups.map((g) => [g.id, g.dcId ?? '', g.columnName, g.values])),
    [groups],
  );

  useEffect(() => {
    if (!enabled || !dashboardId || groups.length === 0) {
      setRows({});
      return;
    }
    let cancelled = false;
    const byDc = new Map<string, SelectionGroup[]>();
    for (const g of groups) {
      if (!g.dcId) continue;
      byDc.set(g.dcId, [...(byDc.get(g.dcId) ?? []), g]);
    }
    void (async () => {
      const next: GroupRows = {};
      for (const [dcId, list] of byDc) {
        const load = await readAnnotationTable({ dashboardId, dcId, pinned: false }).catch(() => null);
        if (!load || load.kind !== 'ready') continue;
        // A group names its own key column: count per column.
        const byColumn = new Map<string, SelectionGroup[]>();
        for (const g of list) byColumn.set(g.columnName, [...(byColumn.get(g.columnName) ?? []), g]);
        for (const [column, gs] of byColumn) {
          const counts = countGroupRows(load.table.rows, column, gs);
          for (const g of gs) next[g.id] = { rows: counts[g.id] ?? 0, totalRows: load.table.rows.length };
        }
      }
      if (!cancelled) setRows(next);
    })();
    return () => {
      cancelled = true;
    };
    // `signature` stands for `groups`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dashboardId, enabled, signature]);

  return rows;
}
