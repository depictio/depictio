import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Menu } from '@mantine/core';
import { Icon } from '@iconify/react';
import type { IHeaderParams } from 'ag-grid-community';

import {
  cellKinds,
  columnAccent,
  hasHistogram,
  type ColumnFormatSpec,
  type ColumnStat,
} from './tableFormat';
import { MiniDistribution } from './tableMiniCharts';
import type { ShowAs } from './tableFormatDraft';

/** The row under the pointer, shared with every column header so each can mark
 *  the row's value on its own distribution. Kept outside React state: a hover
 *  would otherwise re-render the whole table. */
export interface HoverStore {
  get: () => Record<string, unknown> | null;
  set: (row: Record<string, unknown> | null) => void;
  subscribe: (listener: () => void) => () => void;
}

export function createHoverStore(): HoverStore {
  let row: Record<string, unknown> | null = null;
  const listeners = new Set<() => void>();
  return {
    get: () => row,
    set: (next) => {
      if (next === row) return;
      row = next;
      listeners.forEach((l) => l());
    },
    subscribe: (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
  };
}

/** What a column header reads, through refs (a change repaints the header
 *  without replacing the column definitions). */
export interface HeaderFormatContext {
  field: string;
  numeric: boolean;
  formatRef: React.MutableRefObject<{ columns_format?: Record<string, ColumnFormatSpec> }>;
  statsRef: React.MutableRefObject<Record<string, ColumnStat>>;
  hover: HoverStore;
  /** Set only where the author can persist a change (the editor); the header
   *  shows no "Show as..." menu without it. */
  onChangeRef: React.MutableRefObject<
    ((column: string, change: { show: ShowAs } | { histogram: boolean }) => void) | null
  >;
}

/** Fixed height the header's histogram strip adds under the label. */
export const HEADER_HISTOGRAM_PX = 14;

const NUMERIC_CHOICES: Array<{ show: ShowAs; label: string }> = [
  { show: 'plain', label: 'Plain' },
  { show: 'bar', label: 'Bar' },
  { show: 'gradient_bar', label: 'Gradient bar' },
  { show: 'diverging_bar', label: 'Diverging bar' },
  { show: 'scale', label: 'Colour scale' },
];
const CATEGORY_CHOICES: Array<{ show: ShowAs; label: string }> = [
  { show: 'plain', label: 'Plain' },
  { show: 'pills', label: 'Pills' },
];

/** The header's current choice among the "Show as" entries. */
function currentShow(format: ColumnFormatSpec | undefined): ShowAs {
  const k = cellKinds(format);
  if (k.pills) return 'pills';
  if (k.sparkline) return 'sparkline';
  if (k.bar) return k.bar;
  if (k.scale) return 'scale';
  return 'plain';
}

/**
 * AG Grid header of a formatted table: the column's label and sort (as the
 * default header does), a mini distribution under it when the column asks for
 * one (`histogram`), with the hovered row's value marked on it, and, in the
 * editor only, a "Show as..." menu writing the same `columns_format` the
 * builder writes.
 */
export const TableColumnHeader: React.FC<
  IHeaderParams & { ctx?: HeaderFormatContext }
> = ({ displayName, enableSorting, progressSort, column, ctx, enableMenu, showColumnMenu }) => {
  const [sort, setSort] = useState<string | null | undefined>(column.getSort());
  useEffect(() => {
    const onSort = () => setSort(column.getSort());
    column.addEventListener('sortChanged', onSort);
    return () => column.removeEventListener('sortChanged', onSort);
  }, [column]);

  const hovered = useSyncExternalStore(
    ctx?.hover.subscribe ?? (() => () => undefined),
    () => ctx?.hover.get() ?? null,
  );
  const format = ctx?.formatRef.current.columns_format?.[ctx.field];
  const stat = ctx?.statsRef.current[ctx.field];
  const showChart = !!format?.histogram && hasHistogram(stat);
  const onChange = ctx?.onChangeRef.current ?? null;
  const choices = ctx?.numeric ? NUMERIC_CHOICES : CATEGORY_CHOICES;
  const active = currentShow(format);
  const accent = columnAccent(format);
  const rootRef = useRef<HTMLDivElement>(null);
  // The column's colour reaches the header cell around this component (AG
  // Grid owns it), where the stylesheet draws the accent bar.
  useEffect(() => {
    const cell = rootRef.current?.closest<HTMLElement>('.ag-header-cell');
    if (!cell) return undefined;
    if (accent) {
      cell.classList.add('depictio-col-accent');
      cell.style.setProperty('--depictio-col-accent', accent);
    } else {
      cell.classList.remove('depictio-col-accent');
      cell.style.removeProperty('--depictio-col-accent');
    }
    return () => {
      cell.classList.remove('depictio-col-accent');
      cell.style.removeProperty('--depictio-col-accent');
    };
  }, [accent]);

  return (
    <div
      ref={rootRef}
      data-testid="table-column-header"
      style={{ width: '100%', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 1 }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 5, minWidth: 0 }}>
        <Icon
          icon={ctx?.numeric ? 'tabler:hash' : 'tabler:letter-case'}
          width={12}
          height={12}
          aria-hidden
          data-testid="table-column-type"
          style={{ flex: '0 0 auto', color: 'var(--mantine-color-dimmed)', opacity: 0.8 }}
        />
        <span
          role={enableSorting ? 'button' : undefined}
          onClick={enableSorting ? (e) => progressSort(e.shiftKey) : undefined}
          style={{
            flex: '1 1 auto',
            minWidth: 0,
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap',
            fontWeight: 500,
            letterSpacing: '0.01em',
            cursor: enableSorting ? 'pointer' : undefined,
          }}
        >
          {displayName}
        </span>
        {sort && (
          <Icon
            icon={sort === 'asc' ? 'tabler:arrow-up' : 'tabler:arrow-down'}
            width={13}
            height={13}
            aria-label={sort === 'asc' ? 'sorted ascending' : 'sorted descending'}
          />
        )}
        {onChange && ctx && (
          <Menu withinPortal position="bottom-end" shadow="md" width={190}>
            <Menu.Target>
              <button
                type="button"
                aria-label={`Show ${displayName} as`}
                data-testid="table-show-as"
                onClick={(e) => e.stopPropagation()}
                style={{
                  all: 'unset',
                  cursor: 'pointer',
                  display: 'inline-flex',
                  opacity: 0.7,
                }}
              >
                <Icon icon="tabler:chart-bar" width={14} height={14} />
              </button>
            </Menu.Target>
            <Menu.Dropdown onClick={(e) => e.stopPropagation()}>
              <Menu.Label>Show as</Menu.Label>
              {choices.map((c) => (
                <Menu.Item
                  key={c.show}
                  onClick={() => onChange(ctx.field, { show: c.show })}
                  rightSection={
                    active === c.show ? <Icon icon="tabler:check" width={14} height={14} /> : null
                  }
                >
                  {c.label}
                </Menu.Item>
              ))}
              <Menu.Divider />
              <Menu.Item
                onClick={() => onChange(ctx.field, { histogram: !format?.histogram })}
                rightSection={
                  format?.histogram ? <Icon icon="tabler:check" width={14} height={14} /> : null
                }
              >
                Distribution in header
              </Menu.Item>
            </Menu.Dropdown>
          </Menu>
        )}
        {enableMenu && (
          <button
            type="button"
            aria-label={`${displayName} filter`}
            onClick={(e) => {
              e.stopPropagation();
              showColumnMenu(e.currentTarget);
            }}
            style={{ all: 'unset', cursor: 'pointer', display: 'inline-flex', opacity: 0.6 }}
          >
            <Icon icon="tabler:filter" width={13} height={13} />
          </button>
        )}
      </div>
      {showChart && (
        <MiniDistribution
          stat={stat}
          hovered={ctx && hovered ? hovered[ctx.field] : undefined}
          format={format}
          height={HEADER_HISTOGRAM_PX - 2}
        />
      )}
    </div>
  );
};
