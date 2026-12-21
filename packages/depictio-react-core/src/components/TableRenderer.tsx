import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Paper,
  Text,
  Stack,
  Badge,
  Group,
  ActionIcon,
  Menu,
  Tooltip,
  SegmentedControl,
  useMantineColorScheme,
} from '@mantine/core';
import { Icon } from '@iconify/react';
import { AgGridReact } from 'ag-grid-react';
import 'ag-grid-community/styles/ag-grid.css';
import 'ag-grid-community/styles/ag-theme-alpine.css';
import type {
  ColDef,
  GridReadyEvent,
  ValueGetterParams,
  IDatasource,
  GridApi,
  SelectionChangedEvent,
  SortChangedEvent,
} from 'ag-grid-community';
import type { CellMouseOverEvent, IRowNode, RowClickedEvent } from 'ag-grid-community';

import { renderTable, InteractiveFilter, StoredMetadata, type TableResponse } from '../api';
import { useDataVersionRequest } from '../dataVersions';
import { useOverlayNewRuns } from '../changeMarks';
import { renderDefinitionKey } from '../renderKey';
import {
  createTableDatasource,
  isTableReady,
  tableGridIdentity,
  tableGridKey,
} from './tableVersionFollow';
import { LoadAllState } from './chrome/LoadAllButton';
import { TileSubtitle, TileTitleRow } from './chrome/ComponentInfo';
import { titleCarriesDescription } from './chrome/descriptionText';
import { visibleTableColumns } from './tableColumns';
import {
  cellFormatStyle,
  formatSummaryValue,
  rowFormatStyle,
  summaryRowData,
  effectiveFormat,
  hasHistogram,
  needsCellRenderer,
  type TableFormatSpec,
  type ColumnStat,
} from './tableFormat';
import { FormattedCell, type CellFormatContext } from './tableCells';
import {
  HEADER_HISTOGRAM_PX,
  TableColumnHeader,
  createHoverStore,
  type HeaderFormatContext,
} from './TableColumnHeader';
import { applyShowAs, useTableFormatDraft } from './tableFormatDraft';
import { bandStyle, groupLegend, hasGroupBands, rowGroup } from './tableGroups';
import { distributionRequest } from './tableDistributionFigure';
import type { GroupRenderState } from '../selectionGroups';
import { categoryDotCellRenderer, pinnedColourColumns } from './tableCategoryCell';
import { useCategoryColorSource } from '../hooks/useCategoryColors';
import { extractRowSelection } from '../selection';
import { useInView } from '../hooks/useInView';
import { enqueueFetch, isStaleFetch } from '../fetchQueue';
import { useNewItemIds } from '../hooks/useNewItemIds';
import { useTransientFlag } from '../hooks/useTransientFlag';
import { ActiveHighlight } from '../highlight';
import { useHighlight, usePublishHighlight } from '../highlight/bus';
import { genomicFromRowByName, rowMatcher, type RowMatcher } from '../highlight/genomicHover';
import { useGenomeBrowserTarget } from './jbrowse/browserTarget';
import { centreGenomeBrowser } from './jbrowse/openAction';
import { usePickedRowKeysJson } from './jbrowse/genomeTracksStore';
import { pickedRowMatcher } from './jbrowse/pickedColour';
import { useUiScale } from '../uiScale';
import { rowsForHeight, useContentDemand } from './autofit';
import RefetchOverlay from './RefetchOverlay';
import ComponentSkeleton from './ComponentSkeleton';
import { useReportLoadStatus } from './DashboardLoadingProvider';
import { useAnnotationLayer } from '../annotations/AnnotationLayerContext';
import { DEFAULT_ANNOTATE_OPTIONS } from '../annotations/layer';
import {
  buildRowAnnotationMap,
  EMPTY_ROW_ANNOTATIONS,
  exportColumnKeys,
  markedRowsFromSelection,
  rowAnnotationBadge,
  rowAnnotationClasses,
  rowAnnotationContentKey,
} from '../annotations/tableRows';
import { tableAnnotationColumn } from '../annotations/plotDecorate';
import { annotationPaletteVars } from '../annotations/resolveColor';
import { isAnnotateEscape } from '../annotations/escape';
import type { RowAnnotationMap } from '../annotations/tableRows';
import type { RenderableAnnotation } from '../annotations/types';
import AnnotateToolbar from './annotations/AnnotateToolbar';
import InlineAnnotationEditor from './annotations/InlineAnnotationEditor';
import '../styles/table-annotations.css';
import '../styles/table-design.css';
import {
  TABLE_DENSITIES,
  defaultDensity,
  densityDemandPx,
  densityHeaderHeight,
  densityRowHeight,
  readStoredDensity,
  storeDensity,
} from './tableDensity';
import type { TableDensity } from './tableDensity';

// Plotly is heavy: the Distribution view's chunk loads only when it is opened.
const TableDistribution = lazy(() => import('./TableDistribution'));

const NO_ANNOTATIONS: RenderableAnnotation[] = [];
/** Pinned-left column carrying the ①② badges of annotated rows. Hidden while
 *  the table has no marked rows (toggled via the column API, never by
 *  replacing ``columnDefs``, which would reset the user's sort). */
const ANNOTATION_COL_ID = '__depictio_annotation';

/** `positionColumn` of the hover a table publishes: no residue axis carries
 *  this name, so the protein tiles ignore the event. */
const RECORD_POSITION_COLUMN = '__record__';

/**
 * Lights the rows another tile's hover refers to. It lives in its own
 * component so a hover re-renders this one (a few lines) and not the table:
 * the matcher goes into `matcherRef`, which the table's `getRowClass` reads,
 * and only the rendered rows whose state flipped are redrawn. The bus already
 * delivers one event per animation frame. Nothing here touches filters, so
 * nothing refetches.
 */
const TableHoverLink: React.FC<{
  ownIndex: string;
  selectionColumn?: string;
  gridApiRef: React.RefObject<GridApi | null>;
  matcherRef: React.MutableRefObject<RowMatcher | null>;
}> = ({ ownIndex, selectionColumn, gridApiRef, matcherRef }) => {
  const hovered = useHighlight(ownIndex);
  const litRef = useRef<Set<IRowNode>>(new Set());
  useEffect(() => {
    const matcher = rowMatcher(hovered, selectionColumn);
    matcherRef.current = matcher;
    const api = gridApiRef.current;
    if (!api || api.isDestroyed()) return;
    const before = litRef.current;
    if (!matcher && before.size === 0) return;
    const now = new Set<IRowNode>();
    if (matcher) {
      for (const node of api.getRenderedNodes()) {
        if (node.data && matcher(node.data as Record<string, unknown>)) now.add(node);
      }
    }
    const flipped: IRowNode[] = [];
    for (const n of now) if (!before.has(n)) flipped.push(n);
    for (const n of before) if (!now.has(n)) flipped.push(n);
    litRef.current = now;
    if (flipped.length) api.redrawRows({ rowNodes: flipped });
  }, [hovered, selectionColumn, gridApiRef, matcherRef]);
  // The grid is rebuilt (new data version, "show all"): drop the stale nodes.
  useEffect(
    () => () => {
      litRef.current = new Set();
      matcherRef.current = null;
    },
    [matcherRef],
  );
  return null;
};

/**
 * Marks the rows a genome browser of the dashboard points at (the pick, else
 * its best call), the way `TableHoverLink` lights a hover: the matcher goes
 * into `matcherRef` and only the rows whose state flipped are redrawn. The
 * browser paints the same rows' features in the same colour.
 */
const TablePickLink: React.FC<{
  dashboardId: string;
  gridApiRef: React.RefObject<GridApi | null>;
  matcherRef: React.MutableRefObject<RowMatcher | null>;
}> = ({ dashboardId, gridApiRef, matcherRef }) => {
  const keysJson = usePickedRowKeysJson(dashboardId);
  const litRef = useRef<Set<IRowNode>>(new Set());
  useEffect(() => {
    const matcher = pickedRowMatcher(JSON.parse(keysJson) as Array<Record<string, unknown>>);
    matcherRef.current = matcher;
    const api = gridApiRef.current;
    if (!api || api.isDestroyed()) return;
    const before = litRef.current;
    const now = new Set<IRowNode>();
    if (matcher) {
      for (const node of api.getRenderedNodes()) {
        if (node.data && matcher(node.data as Record<string, unknown>)) now.add(node);
      }
    }
    const flipped: IRowNode[] = [];
    for (const n of now) if (!before.has(n)) flipped.push(n);
    for (const n of before) if (!now.has(n)) flipped.push(n);
    litRef.current = now;
    if (flipped.length) api.redrawRows({ rowNodes: flipped });
  }, [keysJson, gridApiRef, matcherRef]);
  useEffect(
    () => () => {
      litRef.current = new Set();
      matcherRef.current = null;
    },
    [matcherRef],
  );
  return null;
};

interface TableRendererProps {
  dashboardId: string;
  metadata: StoredMetadata;
  filters: InteractiveFilter[];
  /** When provided, the grid api is mirrored to this ref so the chrome's
   *  Download button can call `exportDataAsCsv` without prop-drilling. */
  agGridApiRef?: React.RefObject<GridApi | null>;
  /** Receives a filter entry with ``source="table_selection"`` whenever rows
   *  are checked / unchecked. ``value: []`` clears. */
  onFilterChange?: (filter: InteractiveFilter) => void;
  /** Counter to force refetch on realtime updates even when filters are unchanged. */
  refreshTick?: number;
  /** Batch to glow — a live arrival (auto-fade) or a pinned re-selection from
   *  the event log. Its ``ids`` are matched against each row's id column. */
  activeHighlight?: ActiveHighlight | null;
  /** Reports the paginated/full state so the chrome can render a "load all
   *  rows" action icon consistent with the figure. */
  onLoadAllState?: (state: LoadAllState | null) => void;
  /** The dashboard's active grouping ("Color by"): rows are banded by group. */
  groupRender?: GroupRenderState;
}

const MAX_BLOCKS_IN_CACHE = 10;
const DEFAULT_PAGE_SIZE = 100;
/** The selection checkbox and its gap, which column auto-size leaves out. */
const SELECTION_CHECKBOX_PX = 32;
/** Pages the full set must span before the chrome offers "load all rows".
 *  Tied to the author's own page size rather than an absolute row count: a
 *  dashboard that deliberately shows 15 rows at a time has said the table is a
 *  peek at the data, so it reaches "clicking through this is tedious" far
 *  sooner than one paging at 100. */
const LOAD_ALL_MIN_PAGES = 5;
// Server clamps a single render_table request to 500 rows; "Show all" pages
// through in chunks of this size up to the client-side safety ceiling below.
const SERVER_MAX_LIMIT = 500;
// Hard ceiling on rows pulled fully into the browser via "Show all" — beyond
// this the client-side grid would jank; we truncate and warn instead.
const TABLE_FULL_LOAD_CAP = 20000;
// Everything a table tile spends on itself before a single data row: the
// component header, the Paper's padding, the title line and AG Grid's
// pagination footer. Only ever an estimate, being a few pixels out costs at
// most part of one grid row, and the clamp in `fitLayoutHeights` bounds the
// rest.
const TABLE_CHROME_PX = 96;

const clampPageSize = (v: unknown): number =>
  typeof v === 'number' && v > 0 ? Math.min(Math.floor(v), SERVER_MAX_LIMIT) : DEFAULT_PAGE_SIZE;

/**
 * Renders a table component via AG Grid using the infinite row model. The
 * grid pulls pages on demand from the backend via `renderTable`, which already
 * accepts `start` + `limit` query params — no client-side prefetch of all rows.
 *
 * Filter changes purge the infinite cache so the grid re-fetches from row 0
 * with the new filter state.
 */
/** A table with at least this many visible columns keeps its first one pinned. */
const PIN_FIRST_COLUMN_FROM = 6;

const TableRenderer: React.FC<TableRendererProps> = ({
  dashboardId,
  metadata,
  filters,
  agGridApiRef,
  onFilterChange,
  refreshTick,
  activeHighlight,
  onLoadAllState,
  groupRender,
}) => {
  const [colDefs, setColDefs] = useState<ColDef[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [total, setTotal] = useState(0);
  // Column formatting (#1604-#1606): the range of each barred / scaled column
  // and the summary row's values, both over the filtered rows. The grid's
  // column definitions are built once, so their cell styles read them through
  // a ref, and a change repaints the cells (effect below).
  const [formatNumbers, setFormatNumbers] = useState<{
    stats: Record<string, ColumnStat>;
    summary: Record<string, number | null>;
  }>({ stats: {}, summary: {} });
  const formatStatsRef = useRef<Record<string, ColumnStat>>({});
  // The spec the numbers were computed from: the response's `format` (the
  // component as the render resolved it, so a stored version's with a pinned
  // `definition_version`), else this tile's own metadata. Read by every column
  // through the ref, so a change of spec needs no new column definitions.
  const [formatSpec, setFormatSpec] = useState<TableFormatSpec>(() => ({
    columns_format: metadata.columns_format,
    format_rules: metadata.format_rules,
    summary_row: metadata.summary_row,
  }));
  const formatRef = useRef(formatSpec);
  const metadataFormatRef = useRef<TableFormatSpec>(formatSpec);
  metadataFormatRef.current = {
    columns_format: metadata.columns_format,
    format_rules: metadata.format_rules,
    summary_row: metadata.summary_row,
  };
  // The row under the pointer, read by every column header (its distribution
  // marks the row's value) without re-rendering the table on a hover.
  const hoverStore = useRef(createHoverStore()).current;
  // Set only in the editor: the header's "Show as..." menu writes the tile's
  // `columns_format` through it. A viewer has no sink, so no menu.
  const draftSink = useTableFormatDraft();
  const headerChangeRef = useRef<HeaderFormatContext['onChangeRef']['current']>(null);
  headerChangeRef.current = draftSink
    ? (column, change) =>
        draftSink(
          String(metadata.index),
          applyShowAs(metadataFormatRef.current.columns_format, column, change),
        )
    : null;
  const draftSinkRef = useRef(draftSink);
  draftSinkRef.current = draftSink;
  const [view, setView] = useState<'table' | 'distribution'>('table');
  const [numericFields, setNumericFields] = useState<string[]>([]);
  const onFormatNumbers = useCallback((res: TableResponse) => {
    const spec = effectiveFormat(res, metadataFormatRef.current);
    formatRef.current = spec;
    setFormatSpec((prev) => (JSON.stringify(prev) === JSON.stringify(spec) ? prev : spec));
    const stats = res.column_stats ?? {};
    const summary = res.summary ?? {};
    formatStatsRef.current = stats;
    setFormatNumbers((prev) =>
      JSON.stringify(prev.stats) === JSON.stringify(stats) &&
      JSON.stringify(prev.summary) === JSON.stringify(summary)
        ? prev
        : { stats, summary },
    );
  }, []);
  // The identity (data version + definition) the grid was last built for.
  // `ready` is derived from it below, so a new identity unmounts the grid in
  // the same render rather than one render later.
  const [readyFor, setReadyFor] = useState<string | null>(null);
  // "Show all" mode: pull every row (up to a cap) into a client-side grid so
  // the user can scroll/search the whole table on demand. Off by default —
  // the grid stays server-paged (never > a page in the browser).
  const [showAll, setShowAll] = useState(false);
  const [allRows, setAllRows] = useState<Record<string, unknown>[] | null>(null);
  const [allLoading, setAllLoading] = useState(false);
  const [allTruncated, setAllTruncated] = useState(false);

  // Row density: a reader's own choice, kept in this browser only. Starts from
  // what the tile always drew (compact when its author set `compact`).
  const [density, setDensityState] = useState<TableDensity>(
    () =>
      readStoredDensity(String(dashboardId), String(metadata.index)) ??
      defaultDensity(
        metadata.compact,
        Object.values(metadata.columns_format ?? {}).some((f) => !!f && Object.keys(f).length > 0),
      ),
  );
  const setDensity = (d: TableDensity) => {
    setDensityState(d);
    storeDensity(String(dashboardId), String(metadata.index), d);
  };

  const pageSize = clampPageSize(metadata.page_size);
  const { colorScheme } = useMantineColorScheme();
  // Data time travel: `body` merges into the request, `key` goes in the fetch
  // effect's deps so a pin change actually refetches instead of relabelling
  // stale data.
  const {
    body: versionBody,
    key: versionKey,
    definitionVersionId,
  } = useDataVersionRequest();
  // See FigureRenderer: identity does not move when a definition is
  // replaced in place, so both the column and row fetches follow this.
  const definitionKey = renderDefinitionKey(metadata, definitionVersionId);
  // A pin change or a swapped definition is a new grid: new columns, a new
  // total and a datasource that reads the new data (`tableVersionFollow.ts`).
  const gridIdentity = tableGridIdentity(versionKey, definitionKey);
  const gridIdentityRef = useRef(gridIdentity);
  gridIdentityRef.current = gridIdentity;
  const ready = isTableReady(readyFor, gridIdentity);
  const isDark = colorScheme === 'dark';
  // Annotation row colours from Mantine's default palette, so a brand theme
  // that remaps palettes onto data colours cannot blend them into the data.
  const annotationVars = useMemo(() => annotationPaletteVars(isDark ? 'dark' : 'light'), [isDark]);
  const uiScale = useUiScale();
  const [containerRef, inView] = useInView<HTMLDivElement>('200px');

  // The table must NOT filter itself by its own row-selection — otherwise
  // checking a row shrinks the grid to that row and the user can't see / un-
  // select the rest. Strip our own ``table_selection`` entry before fetching.
  // Other components still see it in their filters[] and narrow accordingly.
  const filtersForFetch = useMemo(
    () =>
      filters.filter(
        (f) => !(f.index === metadata.index && f.source === 'table_selection'),
      ),
    [filters, metadata.index],
  );

  const gridApiRef = useRef<GridApi | null>(null);

  // A selection cleared from outside the grid — saved as a group, "Reset all"
  // in the panel — has to untick the rows too, or they stay checked with no
  // filter behind them, and the next tick re-emits them. The figure renderer
  // clears its drawn lasso the same way. `deselectAll` re-emits an empty
  // selection, which is already the state.
  const hasOwnSelection = filters.some(
    (f) =>
      f.index === metadata.index &&
      f.source === 'table_selection' &&
      Array.isArray(f.value) &&
      f.value.length > 0,
  );
  const hadOwnSelection = useRef(hasOwnSelection);
  useEffect(() => {
    if (hadOwnSelection.current && !hasOwnSelection) gridApiRef.current?.deselectAll();
    hadOwnSelection.current = hasOwnSelection;
  }, [hasOwnSelection]);

  // Stable ref to current filters so the IDatasource closure always reads the
  // latest value without us having to recreate the datasource on every render.
  const filtersRef = useRef<InteractiveFilter[]>(filtersForFetch);
  filtersRef.current = filtersForFetch;
  // Server-side sort state — populated either by the bootstrap response
  // (server's default acquisition-timestamp pick) or by the user clicking a
  // column header. We mirror it through a ref so the long-lived datasource
  // closure picks up the latest value without being recreated.
  const sortRef = useRef<{ sortBy: string | null; sortDir: 'asc' | 'desc' }>({
    sortBy: null,
    sortDir: 'desc',
  });
  // Data version the currently-cached row blocks were fetched against. Only
  // meaningful for unsorted tables, whose row order is the scan's own (see the
  // purge in ``datasource.getRows``).
  const dataVersionRef = useRef<string | number | null>(null);

  // Bootstrap, once per grid identity: fetch column defs + total row count via
  // a tiny (start=0, limit=1) call. The infinite row model then takes over for
  // paging. Once ``ready`` flips on, we keep the grid mounted across
  // subsequent filter changes / realtime ticks — only the row cache is
  // purged (see effect below) and ``total`` is refreshed in the
  // ``datasource.getRows`` callback. We deliberately DON'T re-issue
  // ``setColDefs`` on filter / tick changes: that would replace the
  // ``columnDefs`` prop, which AG Grid treats as a full schema swap and
  // resets any user-applied sort the user clicked on a header. A new data
  // version or definition is the exception: it is a different table, so
  // ``ready`` goes false with it and this runs again.
  useEffect(() => {
    if (!inView || ready) return;
    let cancelled = false;
    const ctrl = new AbortController();
    const identity = gridIdentity;
    // Row blocks of another identity are about to be thrown away with their
    // grid; the next first page sets the data version afresh.
    dataVersionRef.current = null;
    setLoading(true);
    setError(null);
    enqueueFetch(
      () =>
        renderTable(
          dashboardId,
          metadata.index,
          filtersForFetch,
          0,
          1,
          undefined,
          'desc',
          ctrl.signal,
          versionBody,
        ),
      metadata.layout?.y ?? 0,
    )
      .then((res) => {
        if (cancelled) return;
        const selectionOn =
          Boolean(metadata.row_selection_enabled) && !!onFilterChange;
        // Honor per-column visibility from the builder (mirrors
        // TablePreview's cols_json[col].hide filter). The /render_table
        // endpoint still returns every column from the dataframe — we
        // restrict what AG Grid renders here so the preview and the final
        // dashboard agree on which columns are visible.
        const colsJson =
          (metadata.cols_json as Record<string, { hide?: boolean }> | undefined) ?? {};
        // Optional YAML `columns` allowlist ("Columns to display"). When
        // non-empty, restrict the grid to exactly those columns (the
        // /render_table endpoint still returns every column), in the
        // allowlist's order, so authors list the key columns first. Combined
        // with the per-column cols_json[].hide flag from the builder.
        const visibleColumns = visibleTableColumns(res.columns, colsJson, metadata.columns);
        // Default sort: prefer whatever column the server picked (it does
        // its own ``acquisition*`` lookup so ingest order matches the image
        // grid). Fall back to the same heuristic client-side in case an
        // older API responds without a ``sort_by`` field. Restrict the
        // fallback to visible columns so we never default-sort on a hidden
        // one. If the server's pick is itself hidden, drop it too — the
        // user has chosen not to surface that column.
        // The server refuses to sort tables past ``table_sort_max_rows``: a sort
        // has to see every row, so on a multi-million-row table one page costs
        // seconds instead of milliseconds. When it says so, every client-side
        // fallback below must stand down too — otherwise we'd send a ``sort_by``
        // the server discards and render unsorted rows under a sorted header,
        // which the infinite row model has no way to detect.
        const sortDisabled = res.sort_disabled === true;
        const serverSort = res.sort_by as string | null | undefined;
        const serverSortVisible =
          !sortDisabled && serverSort && visibleColumns.some((c) => c.field === serverSort)
            ? serverSort
            : null;
        const acquisitionSortField = sortDisabled
          ? null
          : (serverSortVisible ??
            visibleColumns
              .map((c) => c.field)
              .find(
                (f) =>
                  /acquisition/i.test(f) && /(time|date|stamp)/i.test(f),
              ) ??
            null);
        // Last-resort default: newest-first on the row-id column (``index_index``
        // etc.) when it's visible AND numeric. A numeric ingest counter is
        // monotonic, so descending surfaces the most recently added rows at the
        // top — keeping the realtime new-row highlight in view (matching the
        // newest-first image gallery) instead of stranding new rows at the bottom
        // in natural ingest order. Gated on numeric dtype so a string selection
        // column (``sample_id`` etc.) isn't lexicographically mis-sorted; those
        // tables keep their prior natural order. Only used when no
        // acquisition-timestamp sort applies.
        const rowIdCol =
          (typeof metadata.row_selection_column === 'string' &&
            metadata.row_selection_column) ||
          (typeof metadata.selection_column === 'string' &&
            metadata.selection_column) ||
          null;
        const rowIdColMeta = rowIdCol
          ? visibleColumns.find((c) => c.field === rowIdCol)
          : undefined;
        const rowIdSortField =
          !sortDisabled && rowIdColMeta && rowIdColMeta.type === 'numericColumn'
            ? rowIdCol
            : null;
        const defaultSortField = acquisitionSortField ?? rowIdSortField;
        // Acquisition sort honours the server's direction (defaulting desc);
        // the row-id fallback is always descending (newest first).
        const defaultSortDir: 'asc' | 'desc' = acquisitionSortField
          ? ((res.sort_dir as 'asc' | 'desc' | undefined) ?? 'desc')
          : 'desc';
        sortRef.current = { sortBy: defaultSortField, sortDir: defaultSortDir };
        const annotationCol: ColDef[] = rowIdCol
          ? [
              {
                colId: ANNOTATION_COL_ID,
                headerName: '',
                headerTooltip: 'Annotations',
                pinned: 'left',
                lockPinned: true,
                lockPosition: 'left',
                suppressMovable: true,
                suppressHeaderMenuButton: true,
                sortable: false,
                filter: false,
                resizable: false,
                flex: 0,
                width: 48,
                minWidth: 36,
                // Fixed width: `fitColumns` neither auto-sizes nor stretches it.
                suppressAutoSize: true,
                suppressSizeToFit: true,
                hide: true,
                cellClass: 'depictio-annot-badge-cell',
                valueGetter: (p: ValueGetterParams) => {
                  const v = (p.data as Record<string, unknown> | undefined)?.[rowIdCol];
                  return v == null ? '' : rowAnnotationBadge(rowAnnotationsRef.current.get(String(v)));
                },
              },
            ]
          : [];
        const coloured = pinnedColourColumns(
          categorySourceRef.current,
          visibleColumns.map((c) => c.field),
        );
        // A custom header only where it earns its place (a distribution asked
        // for, or the editor's "Show as..."): other tables keep AG Grid's own.
        const customHeader =
          !!draftSinkRef.current ||
          Object.values(effectiveFormat(res, metadataFormatRef.current).columns_format ?? {}).some(
            (f) => f?.histogram,
          );
        setNumericFields(
          visibleColumns.filter((c) => c.type === 'numericColumn').map((c) => c.field),
        );
        setColDefs([
          ...annotationCol,
          ...visibleColumns.map((c, i) => {
            const isNumeric = c.type === 'numericColumn';
            const isDefaultSort = c.field === defaultSortField;
            const dotRenderer = coloured.has(c.field)
              ? categoryDotCellRenderer(categorySourceRef, c.field)
              : undefined;
            // ``type: 'numericColumn'`` is a built-in AG Grid type alias that
            // requires registering ``columnTypes`` on the grid options. We
            // don't, so passing it caused AG Grid to fall back to a no-op
            // type and the cells rendered blank for numeric data. Express
            // the same intent via concrete props instead: right-aligned
            // header/cell, number filter, no fancy formatter.
            return {
              field: c.field,
              headerName: c.headerName,
              // Removing the affordance is the honest signal: AG Grid drops the
              // chevron and the click handler, so the user is never shown a
              // sort control that silently does nothing.
              sortable: !sortDisabled,
              filter: isNumeric ? 'agNumberColumnFilter' : true,
              resizable: true,
              // Cells only: a right-aligned header flips its label and icons,
              // which put a numeric column's filter icon against the previous
              // column's edge, where it read as belonging to that column.
              cellClass: isNumeric ? 'ag-right-aligned-cell' : undefined,
              // Bars, colour scale and cell rules, read from the spec in
              // `formatRef` on every paint, so a column the response's
              // `format` adds or drops needs no new column definition. The
              // summary row (a pinned row) is drawn plain.
              cellStyle: (p: {
                value: unknown;
                data?: Record<string, unknown>;
                node?: { rowPinned?: string | null } | null;
              }) =>
                p.node?.rowPinned
                  ? undefined
                  : cellFormatStyle({
                      column: c.field,
                      value: p.value,
                      row: p.data,
                      format: formatRef.current.columns_format?.[c.field],
                      stat: formatStatsRef.current[c.field],
                      rules: formatRef.current.format_rules,
                    }),
              // Pills, sparklines and rule icons need markup; the rest are
              // cell styles. Selected per paint so a spec change takes effect.
              cellRendererSelector: (p: {
                node?: { rowPinned?: string | null } | null;
              }): { component: React.ComponentType<never>; params?: object } | undefined => {
                const ctx: CellFormatContext = {
                  field: c.field,
                  formatRef,
                  statsRef: formatStatsRef,
                };
                const fmt = formatRef.current;
                if (p.node?.rowPinned) {
                  return fmt.summary_row?.[c.field]
                    ? { component: FormattedCell as React.ComponentType<never>, params: { ctx } }
                    : undefined;
                }
                if (needsCellRenderer(fmt.columns_format?.[c.field], fmt.format_rules, c.field)) {
                  return { component: FormattedCell as React.ComponentType<never>, params: { ctx } };
                }
                return dotRenderer ? { component: dotRenderer as React.ComponentType<never> } : undefined;
              },
              ...(customHeader
                ? {
                    headerComponent: TableColumnHeader,
                    headerComponentParams: {
                      ctx: {
                        field: c.field,
                        numeric: isNumeric,
                        formatRef,
                        statsRef: formatStatsRef,
                        hover: hoverStore,
                        onChangeRef: headerChangeRef,
                      } satisfies HeaderFormatContext,
                    },
                  }
                : {}),
              sort: isDefaultSort ? defaultSortDir : undefined,
              sortIndex: isDefaultSort ? 0 : undefined,
              // Surface the selection checkbox in the first column so users
              // see immediately the table is multi-selectable. ``headerCheckboxSelection``
              // gives a header-level select-all toggle.
              // Past a handful of columns the first one is the row's name: it
              // stays in view while the others scroll under it.
              pinned: visibleColumns.length >= PIN_FIRST_COLUMN_FROM && i === 0 ? ('left' as const) : undefined,
              checkboxSelection: selectionOn && i === 0 ? true : undefined,
              headerCheckboxSelection: selectionOn && i === 0 ? true : undefined,
            };
          }),
        ]);
        setTotal(res.total);
        onFormatNumbers(res);
        setReadyFor(identity);
      })
      .catch((err) => {
        // Superseded / aborted rounds are expected when the user keeps moving a
        // filter — not something to surface as a broken table.
        if (cancelled || isStaleFetch(err)) return;
        setError(err?.message || String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      ctrl.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dashboardId, metadata.index, inView, ready, versionKey, definitionKey]);

  // Not ready and not failed is a bootstrap about to start or running.
  const showInitialLoader = !inView || (!ready && !error);
  const showRefetchOverlay = ready && loading;

  // Report load status to the dashboard registry. Off-screen → pending (null).
  useReportLoadStatus(
    metadata.index,
    !inView ? null : ready ? 'ready' : error ? 'error' : 'loading',
  );

  // When filters change after the grid is mounted, purge the cache so the
  // grid re-requests rows with the new filter state. Watch ``filtersForFetch``
  // (excludes our own row selection) so toggling a row doesn't trigger a
  // self-narrowing refetch.
  useEffect(() => {
    const api = gridApiRef.current;
    // The ref outlives a grid that a new identity unmounted, until the next
    // grid reports ready.
    if (api && !api.isDestroyed() && ready && !showAll) {
      api.purgeInfiniteCache();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(filtersForFetch), ready, refreshTick]);

  // A new filter slice, data version or definition changes the row set: drop
  // back to the paginated (server-paged) view so the user re-opts into a full
  // load for the new data.
  useEffect(() => {
    setShowAll(false);
    setAllRows(null);
    setAllTruncated(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(filtersForFetch), gridIdentity]);

  // Pull every row (capped) into memory by paging the server in chunks, then
  // hand them to a client-side grid. Respects the server's 500-row/request
  // clamp and the client-side ceiling; truncates + warns beyond the cap.
  const loadAllRows = async () => {
    setShowAll(true);
    setAllLoading(true);
    setAllTruncated(false);
    setError(null);
    try {
      const cap = Math.min(total || TABLE_FULL_LOAD_CAP, TABLE_FULL_LOAD_CAP);
      const rows: Record<string, unknown>[] = [];
      for (let start = 0; start < cap; start += SERVER_MAX_LIMIT) {
        const chunk = Math.min(SERVER_MAX_LIMIT, cap - start);
        const res = await renderTable(
          dashboardId,
          metadata.index,
          filtersRef.current,
          start,
          chunk,
          sortRef.current.sortBy,
          sortRef.current.sortDir,
          undefined,
          versionBody,
        );
        rows.push(...(res.rows as Record<string, unknown>[]));
        if (typeof res.total === 'number') setTotal(res.total);
        onFormatNumbers(res);
        if (res.rows.length < chunk) break; // reached the end early
      }
      setAllRows(rows);
      setAllTruncated((total || 0) > TABLE_FULL_LOAD_CAP);
    } catch (err) {
      setError((err as Error)?.message || String(err));
      setShowAll(false);
      setAllRows(null);
    } finally {
      setAllLoading(false);
    }
  };

  const exitShowAll = () => {
    setShowAll(false);
    setAllRows(null);
    setAllTruncated(false);
  };

  // ── New-row highlight pipeline ────────────────────────────────────────────
  // Snapshot the first page's IDs (by ``row_selection_column`` if defined,
  // else fallback to ``selection_column``) on every ``refreshTick`` change.
  // ``useNewItemIds`` only updates its prev-snapshot when the snapshotKey
  // changes, so filter edits don't produce false positives.
  const rowIdColumn =
    typeof metadata.row_selection_column === 'string'
      ? (metadata.row_selection_column as string)
      : typeof metadata.selection_column === 'string'
        ? (metadata.selection_column as string)
        : undefined;
  const [snapshotIds, setSnapshotIds] = useState<string[]>([]);
  useEffect(() => {
    if (!rowIdColumn || !ready) return;
    let cancelled = false;
    const ctrl = new AbortController();
    const snapshotPageSize =
      typeof metadata.page_size === 'number'
        ? Math.min(Math.max(metadata.page_size as number, 1), 200)
        : 50;
    renderTable(
      dashboardId,
      metadata.index,
      filtersForFetch,
      0,
      snapshotPageSize,
      undefined,
      'desc',
      ctrl.signal,
      versionBody,
    )
      .then((res) => {
        if (cancelled) return;
        const ids: string[] = [];
        for (const row of res.rows as Array<Record<string, unknown>>) {
          const v = row?.[rowIdColumn!];
          if (v !== null && v !== undefined) ids.push(String(v));
        }
        setSnapshotIds(ids);
      })
      .catch(() => {
        // Highlight is best-effort — failure here is silent.
      });
    return () => {
      cancelled = true;
      ctrl.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dashboardId, metadata.index, ready, rowIdColumn, JSON.stringify(filtersForFetch), refreshTick, versionKey, definitionKey]);

  const newRowIds = useNewItemIds(snapshotIds, refreshTick);
  const highlightDurationMs =
    typeof metadata.highlight_duration_ms === 'number'
      ? (metadata.highlight_duration_ms as number)
      : 3000;
  const highlightActive = useTransientFlag(refreshTick, highlightDurationMs);

  // Per-batch highlight, payload-driven — glow the exact ids a batch added,
  // matched on the batch's own ``idColumn`` (the DC-wide column the backend
  // diffed), which every row carries in ``params.data``. This is ADDITIVE with
  // the legacy first-page diff below: live arrivals glow via either path, and a
  // sticky batch (re-selected from the event log) re-glows with no refetch.
  const batchDcMatch =
    !!activeHighlight &&
    (!activeHighlight.dcId || activeHighlight.dcId === metadata.dc_id);
  const batchIdColumn = activeHighlight?.idColumn;
  const batchIds = useMemo(
    () => (batchDcMatch && batchIdColumn ? new Set(activeHighlight!.ids) : null),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [batchDcMatch, batchIdColumn, activeHighlight?.ids],
  );
  const batchFadeActive = useTransientFlag(activeHighlight?.nonce, highlightDurationMs);
  const batchHighlightOn = batchDcMatch && (activeHighlight!.sticky || batchFadeActive);
  const batchSticky = !!activeHighlight?.sticky;

  // ── Annotation layer ──────────────────────────────────────────────────────
  // A table takes "points" annotations keyed by its row-id column: marked rows
  // get a coloured stripe + tint and a ①② badge (see annotations/tableRows.ts).
  // The app decides which annotations are visible (all threads for editors,
  // published ones for viewers); a null layer means none and no annotate mode.
  // The column is the chrome's (`tableAnnotationColumn`: an empty
  // row_selection_column falls back to selection_column), independent of the
  // legacy ``rowIdColumn`` above, which keeps driving getRowId and the
  // new-row highlight exactly as before.
  const layer = useAnnotationLayer();
  const componentIndex = String(metadata.index);
  const annotationColumn = tableAnnotationColumn(metadata as Record<string, unknown>);
  const layerItems = layer && annotationColumn ? layer.itemsFor(componentIndex) : NO_ANNOTATIONS;
  const highlightAnnotationId = layer?.highlightId ?? null;
  // Memoised on content: a new items array or a focused thread that marks no
  // row of this table keeps the same map, so the rows are not redrawn.
  const rowAnnotationsKey = useMemo(
    () => rowAnnotationContentKey(layerItems, annotationColumn, highlightAnnotationId),
    [layerItems, annotationColumn, highlightAnnotationId],
  );
  const rowAnnotationInputs = useRef({ layerItems, annotationColumn, highlightAnnotationId });
  rowAnnotationInputs.current = { layerItems, annotationColumn, highlightAnnotationId };
  const rowAnnotations = useMemo<RowAnnotationMap>(() => {
    if (!rowAnnotationsKey) return EMPTY_ROW_ANNOTATIONS;
    const { layerItems: items, annotationColumn: col, highlightAnnotationId: hl } = rowAnnotationInputs.current;
    return buildRowAnnotationMap(items, col, hl);
  }, [rowAnnotationsKey]);
  // The badge column's valueGetter lives in the one-shot ``columnDefs``; it
  // reads the latest map through this ref.
  const rowAnnotationsRef = useRef<RowAnnotationMap>(rowAnnotations);
  rowAnnotationsRef.current = rowAnnotations;
  // A column the dashboard colours (`category_colors`) draws a dot before each
  // value; the cell reads the latest source through this ref.
  const categorySource = useCategoryColorSource();
  const categorySourceRef = useRef(categorySource);
  categorySourceRef.current = categorySource;
  const hasRowAnnotations = rowAnnotations.size > 0;
  const hasRowAnnotationsRef = useRef(hasRowAnnotations);
  hasRowAnnotationsRef.current = hasRowAnnotations;

  // The chrome shows the Annotate action only for tables that report it.
  const reportAnnotatable = layer?.reportAnnotatable;
  const tableAnnotatable = !!annotationColumn;
  useEffect(() => {
    if (!reportAnnotatable) return;
    reportAnnotatable(componentIndex, tableAnnotatable);
    return () => reportAnnotatable(componentIndex, false);
  }, [reportAnnotatable, componentIndex, tableAnnotatable]);

  // Annotate mode: clicking rows builds a marked-rows annotation. It uses its
  // own selection (``annotateSelectedRef``, drawn as a row class), never the
  // grid's row selection: the dashboard's ``table_selection`` -- including
  // rows not loaded in the infinite cache -- is left untouched throughout.
  const annotating =
    !!layer && layer.canAnnotate && !!annotationColumn && layer.annotate?.componentIndex === componentIndex;
  const annotatingRef = useRef(annotating);
  annotatingRef.current = annotating;
  const pendingHere =
    layer?.pending && layer.pending.componentIndex === componentIndex ? layer.pending : null;
  const [annotateSelectedCount, setAnnotateSelectedCount] = useState(0);
  // Stringified row id → raw value (kept so numeric ids stay numeric).
  const annotateSelectedRef = useRef<Map<string, string | number>>(new Map());

  // The row test for the hover in force (set by `TableHoverLink`).
  const hoverMatcherRef = useRef<RowMatcher | null>(null);
  // The rows a genome browser points at (set by `TablePickLink`).
  const pickMatcherRef = useRef<RowMatcher | null>(null);
  const publishHover = usePublishHighlight(componentIndex);
  // What's new, Overlay (#1397): the rows of runs the reader had already seen
  // fade, the new run's rows stay as they are. Rows carry their run in
  // `depictio_run_id`; a table without it is left alone.
  const overlayNewRuns = useOverlayNewRuns(metadata.dc_id as string | undefined);
  const formatRules = formatSpec.format_rules;
  const hasRowRules = (formatRules ?? []).some((r) => r.target === 'row');
  const hasSummary = Object.keys(formatSpec.summary_row ?? {}).length > 0;
  const bands = hasGroupBands(groupRender);
  const tableDcId = typeof metadata.dc_id === 'string' ? (metadata.dc_id as string) : undefined;
  const getRowStyle = useMemo(() => {
    if (overlayNewRuns.length === 0 && !hasRowRules && !hasSummary && !bands) return undefined;
    const fresh = new Set(overlayNewRuns);
    return (params: { data?: Record<string, unknown>; node?: { rowPinned?: string | null } | null }) => {
      // The summary row is a pinned row: bold, never faded or rule-coloured.
      if (params.node?.rowPinned) return { fontWeight: 600 };
      // A group band under the rules: a rule's own colour wins on its row.
      const style: Record<string, string | number> = {
        ...(bands ? bandStyle(rowGroup(params.data, groupRender, tableDcId)) : undefined),
        ...rowFormatStyle(formatRules, params.data),
      };
      const run = params.data?.depictio_run_id;
      if (fresh.size > 0 && run != null && !fresh.has(String(run))) style.opacity = 0.35;
      return Object.keys(style).length ? style : undefined;
    };
  }, [overlayNewRuns, hasRowRules, hasSummary, formatRules, bands, groupRender, tableDcId]);
  // The pinned summary row, labelled in the first visible column and written
  // as display text (grouped integers, up to 3 decimals). Its values follow the
  // filters (server `summary`).
  const summaryRow = useMemo(() => {
    const row = summaryRowData(
      formatNumbers.summary,
      formatSpec.summary_row,
      colDefs.map((c) => c.field).filter((f): f is string => typeof f === 'string'),
    );
    return row
      ? Object.fromEntries(Object.entries(row).map(([k, v]) => [k, formatSummaryValue(v)]))
      : null;
  }, [formatNumbers.summary, formatSpec.summary_row, colDefs]);
  // The cell styles and row styles read the numbers and the spec through refs:
  // a change of either repaints them.
  useEffect(() => {
    const api = gridApiRef.current;
    if (!api || api.isDestroyed()) return;
    api.refreshCells({ force: true });
    api.redrawRows();
    // Headers draw the distributions: they repaint with the numbers too.
    api.refreshHeader();
  }, [formatNumbers.stats, formatSpec]);
  // A grouping switched on or off, or recoloured: the rows are redrawn.
  useEffect(() => {
    const api = gridApiRef.current;
    if (api && !api.isDestroyed()) api.redrawRows();
  }, [groupRender]);
  // Header strip: tall enough for the histograms only when one is drawn.
  const headerChartPx = Object.entries(formatSpec.columns_format ?? {}).some(
    ([col, f]) => f?.histogram && hasHistogram(formatNumbers.stats[col]),
  )
    ? HEADER_HISTOGRAM_PX
    : 0;
  // The header's shadow shows once rows have scrolled under it.
  const gridWrapRef = useRef<HTMLDivElement>(null);
  const onBodyScroll = useCallback((e: { direction?: string; top?: number }) => {
    if (e.direction === 'horizontal') return;
    gridWrapRef.current?.classList.toggle('depictio-scrolled', (e.top ?? 0) > 0);
  }, []);
  const getRowClass = useMemo(() => {
    const legacyOn = !!rowIdColumn && highlightActive && newRowIds.size > 0;
    const batchOn =
      batchHighlightOn && !!batchIds && !!batchIdColumn && batchIds.size > 0;
    const annotOn = !!annotationColumn && rowAnnotations.size > 0;
    const annotSelOn = annotating && !!annotationColumn;
    const realtimeClass = (data: Record<string, unknown>): string | undefined => {
      // A pinned batch gets the steady ``-pinned`` class (stays until cleared);
      // live arrivals (batch or legacy diff) get the one-shot ``-new`` flash.
      if (batchOn) {
        const bv = data[batchIdColumn!];
        if (bv != null && batchIds!.has(String(bv))) {
          return batchSticky ? 'depictio-row-pinned' : 'depictio-row-new';
        }
      }
      if (legacyOn) {
        const lv = data[rowIdColumn!];
        if (lv != null && newRowIds.has(String(lv))) return 'depictio-row-new';
      }
      return undefined;
    };
    return (params: { data?: Record<string, unknown> }) => {
      const data = params.data;
      if (!data) return undefined;
      const classes: string[] = [];
      if (annotOn || annotSelOn) {
        const av = data[annotationColumn!];
        if (av != null) {
          if (annotOn) classes.push(...rowAnnotationClasses(rowAnnotations.get(String(av))));
          if (annotSelOn && annotateSelectedRef.current.has(String(av))) {
            classes.push('depictio-row-annotate-selected');
          }
        }
      }
      const rt = realtimeClass(data);
      if (rt) classes.push(rt);
      // Read at draw time: the hover lands in a ref so it never rebuilds this
      // callback (which would redraw every row on every hover).
      if (hoverMatcherRef.current?.(data)) classes.push('depictio-row-linked');
      if (pickMatcherRef.current?.(data)) classes.push('depictio-row-picked');
      return classes.length ? classes : undefined;
    };
  }, [
    rowIdColumn,
    highlightActive,
    newRowIds,
    batchIds,
    batchIdColumn,
    batchHighlightOn,
    batchSticky,
    rowAnnotations,
    annotationColumn,
    annotating,
  ]);

  // AG Grid only evaluates ``getRowClass`` when a row is first drawn. The
  // new-row highlight resolves via an async snapshot fetch that lands *after*
  // the grid has already painted the refreshed page, so changing the prop
  // alone never re-classes the visible rows. Force a redraw whenever the
  // highlight set flips on (or off) so the flash actually reaches the DOM.
  useEffect(() => {
    gridApiRef.current?.redrawRows();
  }, [getRowClass]);

  // CSV download: while the badge column is displayed, export the displayed
  // columns in their current order minus the badge column; otherwise leave
  // the grid's default (displayed columns, current order) alone.
  const [csvColumnKeys, setCsvColumnKeys] = useState<string[] | null>(null);
  const syncCsvColumns = useCallback((api: GridApi | null) => {
    if (!api || api.isDestroyed()) return;
    const keys = exportColumnKeys(
      api.getAllDisplayedColumns().map((c) => c.getColId()),
      ANNOTATION_COL_ID,
    );
    setCsvColumnKeys((prev) =>
      prev === keys || (prev && keys && prev.length === keys.length && prev.every((k, i) => k === keys[i]))
        ? prev
        : keys,
    );
  }, []);

  // Show the badge column only while some row is marked.
  const syncAnnotationColumn = useCallback((api: GridApi | null) => {
    if (!api || api.isDestroyed() || !api.getColumn(ANNOTATION_COL_ID)) return;
    api.setColumnsVisible([ANNOTATION_COL_ID], hasRowAnnotationsRef.current);
    syncCsvColumns(api);
  }, [syncCsvColumns]);
  useEffect(() => {
    syncAnnotationColumn(gridApiRef.current);
  }, [hasRowAnnotations, ready, colDefs, syncAnnotationColumn]);

  // One datasource per identity. `versionBody` is captured in its fetch, so it
  // is rebuilt when the pin or the definition changes; the grid that the new
  // identity remounts installs it in `onGridReady`, and the effect below covers
  // a datasource rebuilt under a grid that stayed mounted.
  const datasource = useMemo<IDatasource>(() => {
    const identity = gridIdentity;
    return createTableDatasource({
      // Queued: AG Grid's infinite row model fires several blocks at once on
      // first paint, and they'd otherwise contend with every other component's
      // render. Earlier blocks get priority so the visible rows arrive first.
      fetchRows: (start, limit) =>
        enqueueFetch(
          () =>
            renderTable(
              dashboardId,
              metadata.index,
              filtersRef.current,
              start,
              limit,
              sortRef.current.sortBy,
              sortRef.current.sortDir,
              undefined,
              versionBody,
            ),
          start,
        ),
      isCurrent: () => gridIdentityRef.current === identity,
      dataVersionRef,
      purge: () => gridApiRef.current?.purgeInfiniteCache(),
      onTotal: setTotal,
      onStats: onFormatNumbers,
      // A filter change purges the grid's cache and drops every block still
      // queued for the old filters. Those rejections are the mechanism
      // working, not an error to show the user: the grid is already
      // re-requesting the same blocks for the new filters.
      onError: (err) => {
        if (!isStaleFetch(err)) setError((err as Error)?.message || String(err));
      },
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dashboardId, metadata.index, gridIdentity]);

  useEffect(() => {
    const api = gridApiRef.current;
    if (api && !api.isDestroyed() && !showAll) api.setGridOption('datasource', datasource);
    // Installing on a `showAll` flip is `onGridReady`'s job: that remounts.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [datasource]);

  // When the user clicks a header to sort (or clears a sort), capture the
  // new state into ``sortRef`` and purge the infinite cache so the next
  // ``getRows`` call re-fetches from row 0 with the server-side sort. The
  // header click itself doesn't reorder rows because the infinite row model
  // doesn't have all rows loaded — we MUST go back to the server.
  const onSortChanged = (event: SortChangedEvent) => {
    // In "Show all" (client-side) mode AG Grid sorts the in-memory rows itself
    // — no server round-trip, and purgeInfiniteCache would throw.
    if (showAll) return;
    const sorted = event.api.getColumnState().find((c) => c.sort);
    sortRef.current = {
      sortBy: sorted?.colId ?? null,
      sortDir: (sorted?.sort as 'asc' | 'desc' | null) ?? 'desc',
    };
    event.api.purgeInfiniteCache();
  };

  const onGridReady = (event: GridReadyEvent) => {
    gridApiRef.current = event.api;
    if (agGridApiRef) {
      // RefObject's `.current` is readonly in TS but writable at runtime.
      (agGridApiRef as React.MutableRefObject<GridApi | null>).current = event.api;
    }
    // Apply the default sort via the column-state API so the header chevron
    // actually renders. ``colDef.sort`` is supposed to do this implicitly,
    // but with the infinite row model AG Grid sometimes drops the visual
    // indicator on first paint — explicit applyColumnState is the supported
    // workaround. Skipped when the user has already sorted (sortChanged
    // would have run before grid-ready in that case, vanishingly rare).
    if (sortRef.current.sortBy) {
      event.api.applyColumnState({
        state: [
          {
            colId: sortRef.current.sortBy,
            sort: sortRef.current.sortDir,
            sortIndex: 0,
          },
        ],
        defaultState: { sort: null },
      });
    }
    // The datasource only applies to the infinite (server-paged) row model.
    // In "Show all" mode the grid is client-side with rowData, so skip it.
    if (!showAll) {
      event.api.setGridOption('datasource', datasource);
    }
    syncAnnotationColumn(event.api);
  };

  const selectionEnabled = Boolean(metadata.row_selection_enabled) && !!onFilterChange;
  const selectionColumn =
    typeof metadata.row_selection_column === 'string'
      ? (metadata.row_selection_column as string)
      : undefined;

  // Entering or leaving annotate mode starts from an empty annotate selection.
  useEffect(() => {
    if (annotateSelectedRef.current.size === 0) return;
    annotateSelectedRef.current = new Map();
    setAnnotateSelectedCount(0);
    const api = gridApiRef.current;
    if (api && !api.isDestroyed()) api.redrawRows();
  }, [annotating]);

  // A click on a row that names a contig and a position (the usual column
  // names) centres the genome browser of this tab on it. The pending-locus
  // event is what "Open in genome browser" uses on the same tab: no filter,
  // nothing refetched, and a browser on another tab is left alone.
  const browserTarget = useGenomeBrowserTarget();
  const onRowClicked = (event: RowClickedEvent) => {
    if (event.data && !annotatingRef.current) {
      centreGenomeBrowser(browserTarget, genomicFromRowByName(event.data as Record<string, unknown>));
    }
    if (!annotatingRef.current || !annotationColumn || !event.data || pendingHere) return;
    // The checkbox keeps toggling the dashboard selection, as outside annotate mode.
    const target = event.event?.target as Element | null | undefined;
    if (target?.closest?.('.ag-selection-checkbox, .ag-checkbox')) return;
    const raw = (event.data as Record<string, unknown>)[annotationColumn];
    if (typeof raw !== 'string' && typeof raw !== 'number') return;
    if (typeof raw === 'number' && !Number.isFinite(raw)) return;
    const key = String(raw);
    const next = new Map(annotateSelectedRef.current);
    if (next.has(key)) next.delete(key);
    else next.set(key, raw);
    annotateSelectedRef.current = next;
    setAnnotateSelectedCount(next.size);
    event.api.redrawRows({ rowNodes: [event.node] });
  };

  const markSelectedRows = () => {
    const api = gridApiRef.current;
    if (!layer || !annotationColumn || pendingHere) return;
    const geometry = markedRowsFromSelection(
      Array.from(annotateSelectedRef.current.values(), (v) => ({ [annotationColumn]: v })),
      annotationColumn,
    );
    if (!geometry) return;
    layer.onCaptured(componentIndex, geometry, 'points');
    annotateSelectedRef.current = new Map();
    setAnnotateSelectedCount(0);
    if (api && !api.isDestroyed()) api.redrawRows();
  };

  // A click on a row's ①② badge opens the inline editor of the annotation
  // that styles the row, anchored at the badge, or its thread when the app
  // does not edit in place (outside annotate mode, where row clicks belong to
  // the tool). Handled in the capture phase and flagged for AG Grid so the
  // click never toggles the row in the dashboard selection.
  const openAnnotation = layer?.openAnnotation ?? null;
  const badgesClickable = !!openAnnotation && !!annotationColumn && !annotating;
  useEffect(() => {
    const el = containerRef.current;
    if (!el || !badgesClickable || !openAnnotation || !annotationColumn) return;
    const onClick = (e: MouseEvent) => {
      const cell = (e.target as Element | null)?.closest?.('.depictio-annot-badge-cell');
      const rowIndex = Number(cell?.closest('[row-index]')?.getAttribute('row-index'));
      const api = gridApiRef.current;
      if (!cell || !Number.isInteger(rowIndex) || !api || api.isDestroyed()) return;
      const v = (api.getDisplayedRowAtIndex(rowIndex)?.data as Record<string, unknown> | undefined)?.[
        annotationColumn
      ];
      const mark = v == null ? undefined : rowAnnotationsRef.current.get(String(v));
      if (!mark) return;
      // AG Grid's own stop flag (`_stopPropagationForAgGrid`).
      (e as MouseEvent & { __ag_Grid_Stop_Propagation?: boolean }).__ag_Grid_Stop_Propagation = true;
      const r = cell.getBoundingClientRect();
      openAnnotation(mark.id, componentIndex, { x: r.left + r.width / 2, y: r.bottom });
    };
    el.addEventListener('click', onClick, true);
    return () => el.removeEventListener('click', onClick, true);
  }, [badgesClickable, openAnnotation, annotationColumn, componentIndex, containerRef]);

  // Esc cancels the pending label first, then leaves annotate mode.
  useEffect(() => {
    if (!annotating || !layer) return;
    const onKey = (e: KeyboardEvent) => {
      if (!isAnnotateEscape(e, containerRef.current)) return;
      if (pendingHere) layer.cancelPending();
      else layer.setAnnotate(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [annotating, layer, pendingHere, containerRef]);

  // The row under the pointer goes out whole: each subscriber reads its own
  // columns from it (a browser its contig and start, a plot its chrom and
  // position), so a dashboard names no extra field. The selection value rides
  // as the row key for tiles that ring rows. A hover is never a filter.
  const onCellMouseOver = (event: CellMouseOverEvent) => {
    const data = event.data as Record<string, unknown> | undefined;
    if (!data) return;
    hoverStore.set(data);
    const key = rowIdColumn ? data[rowIdColumn] : undefined;
    publishHover({
      record: data,
      rowKeys: key != null && key !== '' ? [String(key)] : undefined,
      start: 0,
      positionColumn: RECORD_POSITION_COLUMN,
    });
  };
  const clearHover = () => {
    hoverStore.set(null);
    publishHover(null);
  };

  const onSelectionChanged = (event: SelectionChangedEvent) => {
    if (!selectionEnabled || !selectionColumn || !onFilterChange) return;
    const selectedRows = event.api.getSelectedRows() as Array<Record<string, unknown>>;
    const values = extractRowSelection(selectedRows, selectionColumn);
    onFilterChange({
      index: metadata.index,
      value: values,
      source: 'table_selection',
      column_name: selectionColumn,
      interactive_component_type: 'MultiSelect',
      metadata: {
        dc_id: metadata.dc_id,
        column_name: selectionColumn,
        interactive_component_type: 'MultiSelect',
        selection_column: selectionColumn,
      },
    });
  };

  // Keep the badge column out of the chrome's CSV download (see syncCsvColumns).
  const csvExportParams = useMemo(
    () => (csvColumnKeys ? { columnKeys: csvColumnKeys } : undefined),
    [csvColumnKeys],
  );

  // Columns size to their header and visible values rather than splitting the
  // width evenly, which truncated long headers next to half-empty flag columns.
  // Capped so one free-text column cannot push the rest off screen; when the
  // fitted columns leave room, they stretch to fill the tile.
  const defaultColDef = useMemo<ColDef>(
    // 96 leaves a short header room for its label, sort and filter icons.
    () => ({ minWidth: 96, maxWidth: 420, resizable: true }),
    [],
  );

  const fitColumns = (api: GridApi) => {
    // skipHeader = false: a column is at least as wide as its header, so a
    // short-valued column does not truncate its own name.
    api.autoSizeAllColumns(false);
    // Auto-size measures the values, not the selection checkbox the first
    // column carries: without its width the sample names were cut to "HG00...".
    const boxed = (api.getColumns() ?? []).filter((c) => c.getColDef().checkboxSelection === true);
    if (boxed.length) {
      api.setColumnWidths(
        boxed.map((c) => ({ key: c, newWidth: c.getActualWidth() + SELECTION_CHECKBOX_PX })),
      );
    }
    const { left, right } = api.getHorizontalPixelRange();
    const viewport = right - left;
    const used = (api.getColumns() ?? []).reduce((sum, c) => sum + c.getActualWidth(), 0);
    if (viewport > 0 && used < viewport) api.sizeColumnsToFit();
  };

  // Fit now, then again once the React cells have painted: a pass that runs
  // before them measures empty cells (a collapsed section opening, a coloured
  // value before its chip, rows that arrive after their columns) and leaves the
  // pinned ID column at its minimum, cutting every sample name.
  const fitSoon = (api: GridApi) => {
    fitColumns(api);
    requestAnimationFrame(() => {
      if (!api.isDestroyed()) fitColumns(api);
    });
    window.setTimeout(() => {
      if (!api.isDestroyed()) fitColumns(api);
    }, 250);
  };

  // New column definitions (a refetch, a filter, a column toggled) come with
  // their minimum width, and the rows they size to arrive later (the infinite
  // model fetches its first block after the definitions): the pinned ID column
  // stayed at its minimum and cut every sample name. Refit at the first model
  // update whose rows hold data.
  const fitPendingRef = useRef(true);
  useEffect(() => {
    fitPendingRef.current = true;
  }, [colDefs]);
  const onModelUpdated = useCallback((e: { api: GridApi }) => {
    // The infinite model shows placeholder rows before its first block lands:
    // wait for a row that carries data, or there is nothing to measure.
    if (!fitPendingRef.current || !e.api.getDisplayedRowAtIndex(0)?.data) return;
    fitPendingRef.current = false;
    fitSoon(e.api);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Page-size options for the pagination footer — always include the
  // configured page size so AG Grid doesn't warn about a missing selector value.
  const pageSizeSelector = useMemo(
    () => Array.from(new Set([pageSize, 10, 25, 50, 100])).sort((a, b) => a - b),
    [pageSize],
  );

  // How tall this table's content is, in grid rows: the chrome it always
  // carries, its header, and the rows one page actually shows. A six-row data
  // collection is a six-row table however big the tile is, and the reader gets
  // the rest of the row back. Published as a demand rather than measured off
  // the DOM because AG Grid stretches to its container, so measuring it would
  // only ever report the tile back to itself.
  //
  // A full page asks for far more than any tile will give it; the grid caps a
  // table at the height its author chose (see `FIT_POLICIES`), so this number
  // only ever makes a table smaller.
  //
  // `total` is the filtered row count the server reported, so the demand
  // follows a filter down to its last few rows and back up again.
  const visibleRows = showAll
    ? Math.min(allRows?.length ?? 0, pageSize)
    : Math.min(total, pageSize);
  const demand = densityDemandPx(density, uiScale);
  const contentDemand = useMemo(
    () =>
      ready && visibleRows > 0
        ? {
            rows: rowsForHeight(
              TABLE_CHROME_PX +
                demand.header +
                visibleRows * demand.row,
            ),
          }
        : null,
    [ready, visibleRows, demand.header, demand.row],
  );
  useContentDemand(metadata.index, contentDemand);

  // The table is "reduced" whenever the full set spans more than one page.
  const hasReduction = ready && (total > pageSize || showAll);

  // ...but spanning a second page is not on its own a reason to offer "load
  // all". The figure only offers it when the server actually sampled the data
  // (`renderMeta.was_sampled`), i.e. when something was genuinely withheld; the
  // table's equivalent is paging deep enough that clicking through is the worse
  // way to read it. Without this, all but the smallest table carried the icon
  // and its "may be slow on large datasets" tooltip — on a few hundred rows
  // that is noise attached to a warning that isn't true.
  const offerLoadAll = ready && (total > pageSize * LOAD_ALL_MIN_PAGES || showAll);

  // Publish the paginated/full state to the chrome so it can render the same
  // "load all" action icon the figure uses (consistent affordance + placement).
  useEffect(() => {
    if (!onLoadAllState) return;
    onLoadAllState(
      offerLoadAll
        ? {
            reduced: !showAll,
            full: showAll,
            loading: allLoading,
            toggle: showAll ? exitShowAll : loadAllRows,
            noun: 'rows',
          }
        : null,
    );
    // exitShowAll/loadAllRows are stable enough across the tracked deps.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onLoadAllState, offerLoadAll, showAll, allLoading]);

  // Informational row-count indicator — same styling/placement as the figure's
  // point indicator. The load-all toggle lives in the chrome (above).
  const rowBadge = hasReduction ? (
    <Badge variant="light" color="gray" size="xs" radius="sm">
      {showAll
        ? `${(allRows?.length ?? 0).toLocaleString()} rows (all)`
        : `${total.toLocaleString()} rows`}
    </Badge>
  ) : null;
  const densityMenu = ready ? (
    <Menu shadow="md" position="bottom-start" withinPortal>
      <Menu.Target>
        <Tooltip label="Row density" withinPortal>
          <ActionIcon
            size="xs"
            variant="subtle"
            color="gray"
            aria-label="Row density"
            data-testid="table-density"
          >
            <Icon icon="tabler:layout-list" width={14} height={14} />
          </ActionIcon>
        </Tooltip>
      </Menu.Target>
      <Menu.Dropdown>
        <Menu.Label>Row density</Menu.Label>
        {TABLE_DENSITIES.map((d) => (
          <Menu.Item
            key={d}
            onClick={() => setDensity(d)}
            leftSection={
              d === density ? <Icon icon="tabler:check" width={14} height={14} /> : <span style={{ width: 14 }} />
            }
          >
            {d === 'compact' ? 'Compact' : d === 'cozy' ? 'Cozy' : 'Comfortable'}
          </Menu.Item>
        ))}
      </Menu.Dropdown>
    </Menu>
  ) : null;
  // Distribution view: only for a table with numeric columns that carry a
  // format (its author said which columns matter).
  const distColumns = (numericFields ?? []).filter((f) => !!formatSpec.columns_format?.[f]);
  const canDistribute = ready && distColumns.length > 0;
  const distView = canDistribute && view === 'distribution';
  const viewToggle = canDistribute ? (
    <SegmentedControl
      size="xs"
      value={view}
      onChange={(v) => setView(v as 'table' | 'distribution')}
      data={[
        { value: 'table', label: 'Table' },
        { value: 'distribution', label: 'Distribution' },
      ]}
      data-testid="table-view-toggle"
    />
  ) : null;
  const request = useMemo(
    () => distributionRequest(distColumns, groupRender, rowIdColumn),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [distColumns.join('\u0000'), groupRender, rowIdColumn],
  );
  // A point clicked in the Distribution view: back to the table, on its row
  // when that row is among the loaded pages (the infinite model holds only
  // those), flashed rather than selected (a selection is a dashboard filter).
  const pickRow = (key: string) => {
    setView('table');
    if (!rowIdColumn) return;
    window.setTimeout(() => {
      const api = gridApiRef.current;
      if (!api || api.isDestroyed()) return;
      api.forEachNode((node) => {
        const v = (node.data as Record<string, unknown> | undefined)?.[rowIdColumn];
        if (v !== null && v !== undefined && String(v) === key) {
          api.ensureNodeVisible(node, 'middle');
          api.flashCells({ rowNodes: [node] });
        }
      });
    }, 60);
  };
  const legend = bands ? groupLegend(groupRender) : [];
  const headBadges =
    rowBadge || densityMenu || viewToggle ? (
      <>
        {rowBadge}
        {viewToggle}
        {densityMenu}
      </>
    ) : null;
  // The description rides the title row (the chrome leaves its toolbar icon out
  // then, see `titleCarriesDescription`).
  const infoDescription = titleCarriesDescription('table', metadata)
    ? String(metadata.description).trim()
    : '';

  return (
    <Paper
      ref={containerRef}
      p="sm"
      withBorder
      radius="md"
      className="dc-tile dc-tile--table"
      style={{
        flex: 1,
        minHeight: 0,
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
      }}
    >
      {infoDescription ? (
        // The title row and a one-line subtitle; the full description is one
        // click away on the info icon (see ComponentInfo).
        <Stack gap={2} mb="xs" className="dc-tile-head">
          <TileTitleRow
            title={metadata.title as string}
            description={infoDescription}
            badges={headBadges}
          />
          <TileSubtitle description={infoDescription} />
        </Stack>
      ) : (
        (metadata.title || headBadges) && (
        // `dc-tile-head`: the title leads the row (a chrome style reads the
        // class instead of looking into the row with `:has()`).
        <Group gap="xs" mb="xs" wrap="nowrap" className={metadata.title ? 'dc-tile-head' : undefined}>
          {metadata.title && (
            <Text fw={600} size="sm">
              {metadata.title}
            </Text>
          )}
          {headBadges}
        </Group>
        )
      )}
      {showInitialLoader && <ComponentSkeleton variant="table" />}
      {error && !ready && (
        <Stack style={{ flex: 1 }} justify="center" align="center">
          <Text size="sm" c="red">Table failed: {error}</Text>
        </Stack>
      )}
      {ready && (
        <>
          {showAll && allTruncated && (
            <Text size="xs" c="orange" mb={6}>
              Table exceeds {TABLE_FULL_LOAD_CAP.toLocaleString()} rows — showing the
              first {TABLE_FULL_LOAD_CAP.toLocaleString()} only.
            </Text>
          )}
          {legend.length > 0 && !distView && (
            <Group gap={6} mb={6} wrap="wrap" data-testid="table-group-legend">
              {legend.map((g) => (
                <Badge
                  key={g.name}
                  variant="outline"
                  size="xs"
                  radius="sm"
                  styles={{ root: { borderColor: g.color, textTransform: 'none' } }}
                  leftSection={
                    <span
                      style={{ width: 8, height: 8, borderRadius: 2, background: g.color, display: 'inline-block' }}
                    />
                  }
                >
                  {g.name}
                </Badge>
              ))}
            </Group>
          )}
          {distView && (
            <Suspense fallback={<ComponentSkeleton variant="table" />}>
              <TableDistribution
                dashboardId={dashboardId}
                tileIndex={metadata.index}
                filters={filtersForFetch}
                versionBody={versionBody}
                fetchKey={JSON.stringify([filtersForFetch, versionKey, definitionKey, refreshTick ?? 0, request])}
                request={request}
                keyColumn={rowIdColumn}
                groupRender={groupRender}
                dcId={tableDcId}
                columnsFormat={formatSpec.columns_format}
                priority={metadata.layout?.y ?? 0}
                onPickRow={pickRow}
              />
            </Suspense>
          )}
          <div
            ref={gridWrapRef}
            onMouseLeave={clearHover}
            className={`depictio-grid ${isDark ? 'ag-theme-alpine-dark' : 'ag-theme-alpine'}${
              badgesClickable ? ' depictio-annot-badges-clickable' : ''
            }`}
            style={
              {
                width: '100%',
                flex: 1,
                minHeight: 0,
                position: 'relative',
                // Hidden, not unmounted, in the Distribution view: the grid
                // keeps its sort, scroll and loaded pages.
                ...(distView ? { display: 'none' } : {}),
                ...annotationVars,
                // Scale the Alpine defaults (13px font, 42px rows, 48px header)
                // with the dashboard-wide font preference. Compact mode sets
                // explicit JS row/header props below, which win over these vars.
                ...(uiScale !== 1
                  ? {
                      '--ag-font-size': `${Math.round(13 * uiScale)}px`,
                      '--ag-row-height': `${Math.round(42 * uiScale)}px`,
                      '--ag-header-height': `${Math.round(48 * uiScale)}px`,
                    }
                  : {}),
              } as React.CSSProperties
            }
          >
            <AgGridReact
              // Remount when switching row models — AG Grid can't swap
              // infinite ↔ client-side on a live instance. uiScale is in the
              // key too: rowHeight/headerHeight are initial-only grid options,
              // so a font-size change needs a fresh grid to take effect. So is
              // the data version + definition: see `tableVersionFollow.ts`.
              key={tableGridKey(showAll, uiScale, `${gridIdentity}-${density}`)}
              columnDefs={colDefs}
              defaultColDef={defaultColDef}
              defaultCsvExportParams={csvExportParams}
              {...(showAll
                ? { rowData: allRows ?? [] }
                : {
                    rowModelType: 'infinite' as const,
                    cacheBlockSize: pageSize,
                    maxBlocksInCache: MAX_BLOCKS_IN_CACHE,
                  })}
              pagination
              paginationPageSize={pageSize}
              // Infinite row model requires paginationPageSize === cacheBlockSize,
              // so a size selector (which changes page size) can't be offered
              // there — only in client-side "Show all" mode.
              paginationPageSizeSelector={showAll ? pageSizeSelector : false}
              rowHeight={densityRowHeight(density, uiScale)}
              headerHeight={
                headerChartPx
                  ? (densityHeaderHeight(density, uiScale) ?? Math.round(40 * uiScale)) + Math.round(headerChartPx * uiScale)
                  : densityHeaderHeight(density, uiScale)
              }
              onGridReady={onGridReady}
              onFirstDataRendered={(e) => fitSoon(e.api)}
              onGridSizeChanged={(e) => fitSoon(e.api)}
              onModelUpdated={onModelUpdated}
              getRowClass={getRowClass}
              onBodyScroll={onBodyScroll}
              getRowStyle={getRowStyle}
              pinnedBottomRowData={summaryRow ? [summaryRow] : undefined}
              getRowId={
                rowIdColumn
                  ? (params: { data?: Record<string, unknown> }) =>
                      String(params.data?.[rowIdColumn] ?? '')
                  : undefined
              }
              // Polars columns can contain ``.`` (iris: ``sepal.length``,
              // ``petal.width``). Without this, AG Grid treats the dot as a
              // path separator and tries ``row.sepal.length`` (nested), which
              // fails because the row has flat keys → empty cells.
              suppressFieldDotNotation
              rowSelection={
                selectionEnabled
                  ? metadata.row_selection_mode === 'single'
                    ? 'single'
                    : 'multiple'
                  : undefined
              }
              // Plain click adds/removes from the selection set — without this
              // AG Grid Community requires Ctrl/Shift modifiers, which is not
              // discoverable. The checkbox column rendered on the first column
              // (configured in ``setColDefs`` above) gives users a visual cue.
              rowMultiSelectWithClick={selectionEnabled || undefined}
              // Annotate mode: a row click goes to the annotate selection
              // (onRowClicked) instead of the dashboard selection.
              suppressRowClickSelection={selectionEnabled ? annotating : undefined}
              onSelectionChanged={selectionEnabled ? onSelectionChanged : undefined}
              onRowClicked={onRowClicked}
              onCellMouseOver={onCellMouseOver}
              onCellMouseOut={clearHover}
              onDisplayedColumnsChanged={(e) => syncCsvColumns(e.api)}
              onSortChanged={onSortChanged}
            />
            <TableHoverLink
              ownIndex={componentIndex}
              selectionColumn={rowIdColumn}
              gridApiRef={gridApiRef}
              matcherRef={hoverMatcherRef}
            />
            <TablePickLink
              dashboardId={dashboardId}
              gridApiRef={gridApiRef}
              matcherRef={pickMatcherRef}
            />
            {annotating && layer && (
              <AnnotateToolbar
                variant="rows"
                tool="points"
                options={DEFAULT_ANNOTATE_OPTIONS}
                onChange={() => undefined}
                onDone={() => layer.setAnnotate(null)}
                pending={pendingHere}
                onSave={layer.savePending}
                onCancel={layer.cancelPending}
                selectedCount={annotateSelectedCount}
                onMarkRows={markSelectedRows}
              />
            )}
            {layer && annotationColumn && <InlineAnnotationEditor componentIndex={componentIndex} />}
            <RefetchOverlay visible={showRefetchOverlay || (showAll && allLoading)} />
          </div>
        </>
      )}
    </Paper>
  );
};

export default TableRenderer;
