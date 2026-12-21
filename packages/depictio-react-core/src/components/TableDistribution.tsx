import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Text, Loader, Stack } from '@mantine/core';
import Plot from 'react-plotly.js';

import { renderTable, type InteractiveFilter, type TableDistributionRequest } from '../api';
import { enqueueFetch, isStaleFetch } from '../fetchQueue';
import type { GroupRenderState } from '../selectionGroups';
import { baseColor, type ColumnFormatSpec } from './tableFormat';
import {
  distributionFigure,
  sampledLabel,
  type DistributionTheme,
} from './tableDistributionFigure';

/** Plotly cannot read CSS variables: resolve the theme's own to colours at
 *  draw time (never a literal), through a probe element in the page. */
function resolveCssColor(probe: HTMLElement, variable: string, fallback: string): string {
  probe.style.color = `var(${variable}, ${fallback})`;
  return getComputedStyle(probe).color || fallback;
}

function readTheme(
  el: HTMLElement | null,
  columns: readonly string[],
  formats: Record<string, ColumnFormatSpec> | undefined,
): DistributionTheme {
  const probe = el ?? document.body;
  const holder = document.createElement('span');
  probe.appendChild(holder);
  try {
    const base = resolveCssColor(holder, '--mantine-primary-color-filled', 'currentColor');
    const columnColors: Record<string, string> = {};
    for (const c of columns) {
      const f = formats?.[c];
      if (!f) continue;
      const v = /^var\((--[^,)]+)\)$/.exec(baseColor(f));
      if (v) columnColors[c] = resolveCssColor(holder, v[1], base);
    }
    return {
      text: resolveCssColor(holder, '--mantine-color-text', 'currentColor'),
      grid: resolveCssColor(holder, '--mantine-color-default-border', 'currentColor'),
      base,
      other: resolveCssColor(holder, '--mantine-color-gray-6', 'currentColor'),
      columnColors,
    };
  } finally {
    probe.removeChild(holder);
  }
}

/** Compact: a strip of violins, never the whole tile. */
const DISTRIBUTION_HEIGHT_PX = 300;

/**
 * The Distribution view of a table tile: a violin per formatted numeric
 * column and the filtered rows over it as points, coloured by the active
 * grouping. The rows are the server's `distribution` (thinned to a cap, so the
 * caption says "Showing n of N"), never the grid's own loaded pages. A click on
 * a point hands its row key to the table (`onPickRow`).
 */
const TableDistribution: React.FC<{
  dashboardId: string;
  tileIndex: string;
  filters: InteractiveFilter[];
  versionBody?: Record<string, unknown>;
  /** Fetch key: a change refetches (filters, pins, refresh tick, definition). */
  fetchKey: string;
  request: TableDistributionRequest;
  keyColumn?: string;
  groupRender?: GroupRenderState;
  dcId?: string;
  columnsFormat?: Record<string, ColumnFormatSpec>;
  priority?: number;
  onPickRow?: (key: string) => void;
}> = ({
  dashboardId,
  tileIndex,
  filters,
  versionBody,
  fetchKey,
  request,
  keyColumn,
  groupRender,
  dcId,
  columnsFormat,
  priority = 0,
  onPickRow,
}) => {
  const [data, setData] = useState<{
    rows: Array<Record<string, unknown>>;
    total: number;
    sampled: number;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const filtersRef = useRef(filters);
  filtersRef.current = filters;
  const requestRef = useRef(request);
  requestRef.current = request;

  useEffect(() => {
    let cancelled = false;
    const ctrl = new AbortController();
    setError(null);
    enqueueFetch(
      () =>
        renderTable(
          dashboardId,
          tileIndex,
          filtersRef.current,
          0,
          1,
          undefined,
          'desc',
          ctrl.signal,
          versionBody,
          requestRef.current,
        ),
      priority,
    )
      .then((res) => {
        if (cancelled) return;
        const d = res.distribution;
        setData(d ? { rows: d.rows, total: d.total, sampled: d.sampled } : { rows: [], total: 0, sampled: 0 });
      })
      .catch((err) => {
        if (cancelled || isStaleFetch(err)) return;
        setError(err?.message || String(err));
      });
    return () => {
      cancelled = true;
      ctrl.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dashboardId, tileIndex, fetchKey]);

  const figure = useMemo(
    () =>
      data
        ? distributionFigure(
            data.rows,
            request.columns,
            groupRender,
            keyColumn,
            readTheme(wrapRef.current, request.columns, columnsFormat),
            dcId,
          )
        : null,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [data, groupRender, keyColumn, dcId, columnsFormat, request.columns.join('\u0000')],
  );

  return (
    <div
      ref={wrapRef}
      data-testid="table-distribution"
      style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', position: 'relative' }}
    >
      {error ? (
        <Stack style={{ flex: 1 }} justify="center" align="center">
          <Text size="sm" c="red">
            Distribution failed: {error}
          </Text>
        </Stack>
      ) : !figure ? (
        <Stack style={{ flex: 1 }} justify="center" align="center">
          <Loader size="sm" />
        </Stack>
      ) : data && data.rows.length === 0 ? (
        <Stack style={{ flex: 1 }} justify="center" align="center">
          <Text size="sm" c="dimmed">
            No rows to draw.
          </Text>
        </Stack>
      ) : (
        <>
          <div style={{ height: DISTRIBUTION_HEIGHT_PX, flex: '0 0 auto', maxHeight: '100%' }}>
            <Plot
              data={figure.data as never[]}
              layout={{ ...figure.layout, autosize: true } as never}
              config={{ displaylogo: false, responsive: true }}
              style={{ width: '100%', height: '100%' }}
              useResizeHandler
              onClick={(ev) => {
                const pt = ev.points?.[0] as unknown as { customdata?: unknown[] } | undefined;
                const key = pt?.customdata?.[0];
                if (key !== null && key !== undefined && onPickRow) onPickRow(String(key));
              }}
            />
          </div>
          {data && (
            <Text size="xs" c="dimmed" ta="right" data-testid="table-distribution-caption">
              {sampledLabel(data.sampled, data.total)}
            </Text>
          )}
        </>
      )}
    </div>
  );
};

export default TableDistribution;
