import React, { createContext, useContext } from 'react';

import type { ColumnFormatSpec } from './tableFormat';

/**
 * Carries a column-format change made on a table's header ("Show as...") out
 * to whoever owns the component's config.
 *
 * Same rule as `AdvancedVizConfigDraft`: a null context (the viewer, a
 * read-only preview) means nobody can persist the result, so the header offers
 * no menu at all. Only the editor provides a sink, which makes a reader
 * writing to a dashboard structurally impossible. The patch is the tile's
 * whole new `columns_format`; the sink writes it where the builder's table
 * section writes it, so both doors save the same document.
 */
export type TableFormatPatch = Record<string, ColumnFormatSpec>;

export type TableFormatDraftSink = (componentIndex: string, columnsFormat: TableFormatPatch) => void;

export const TableFormatDraftContext = createContext<TableFormatDraftSink | null>(null);

export const TableFormatDraftProvider: React.FC<{
  value: TableFormatDraftSink | null;
  children: React.ReactNode;
}> = ({ value, children }) => (
  <TableFormatDraftContext.Provider value={value}>{children}</TableFormatDraftContext.Provider>
);

export function useTableFormatDraft(): TableFormatDraftSink | null {
  return useContext(TableFormatDraftContext);
}

/**
 * The tile's `columns_format` once a column is shown another way. `show`:
 * 'plain' drops the column's display options (keeping its header histogram),
 * a display sets it (and drops the older `bar` / `scale` flags it replaces),
 * 'histogram' toggles the header distribution. An entry left with nothing in
 * it is removed.
 */
export type ShowAs = 'plain' | 'bar' | 'gradient_bar' | 'diverging_bar' | 'scale' | 'pills' | 'sparkline';

export function applyShowAs(
  current: Record<string, ColumnFormatSpec> | undefined,
  column: string,
  change: { show: ShowAs } | { histogram: boolean },
): TableFormatPatch {
  const next: TableFormatPatch = { ...(current ?? {}) };
  const spec: ColumnFormatSpec = { ...(next[column] ?? {}) };
  if ('histogram' in change) {
    if (change.histogram) spec.histogram = true;
    else delete spec.histogram;
  } else {
    delete spec.bar;
    delete spec.scale;
    delete spec.display;
    if (change.show === 'plain') {
      delete spec.palette;
      delete spec.domain;
      delete spec.midpoint;
    } else {
      spec.display = change.show;
    }
  }
  if (Object.keys(spec).length === 0) delete next[column];
  else next[column] = spec;
  return next;
}
