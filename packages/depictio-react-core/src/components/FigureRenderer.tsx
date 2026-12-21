import React, { useEffect, useMemo, useRef, useState } from 'react';
import { themeReferenceGuides } from '../referenceGuideTheme';
import { Paper, Text, Stack, Badge, Group, useMantineColorScheme } from '@mantine/core';
import Plot from 'react-plotly.js';

import {
  renderFigure,
  InteractiveFilter,
  StoredMetadata,
  FigureResponse,
  FigureStyleRequest,
  RenderFigureOptions,
} from '../api';
import {
  GROUP_DECLINED_REASONS,
  groupBadgeLabel,
  groupBadgeReasons,
  summarizeGroupStatus,
} from '../groupStatus';
import { useReportGroupReach } from '../groupReach';
import GroupStatusBadge from './GroupStatusBadge';
import type { GroupRenderState } from '../selectionGroups';
import { useDataVersionRequest } from '../dataVersions';
import { useChangeMark } from '../changeMarks';
import { useFigureDiffOverlay } from '../hooks/useComponentDiff';
import { renderDefinitionKey } from '../renderKey';
import { enqueueFetch, isStaleFetch } from '../fetchQueue';
import { extractScatterSelection, selectsByDrag, supportsPointSelection } from '../selection';
import { useInView } from '../hooks/useInView';
import { useNewItemIds } from '../hooks/useNewItemIds';
import { useTransientFlag } from '../hooks/useTransientFlag';
import { panelsForGrouping, type PanelSpec } from '../splitPanels';
import SplitPanels from './advanced_viz/SplitPanels';
import { drawnOncePerPanel, splitPanelsUsable } from '../figureSplit';
import { InSplitPanelContext } from './advanced_viz/AdvancedVizExtras';
import { ActiveHighlight } from '../highlight';
import { asNumberArray, extractCustomdataIds } from '../plotlyData';
import { markSelectedPoints, standingSelectionValues } from '../standingSelection';
import { adaptGlTraces, PlotlyTrace, useWebglSlot } from '../webglBudget';
import { followSeriesHover } from '../figureHover';
import { tintSingleSeries } from '../figureTint';
import { useTabHue } from '../tabColor';
import { useUiScale } from '../uiScale';
import { applyChromePlotly } from '../chrome/plotlyPatch';
import { PLOT_FONT_SIZES } from '../palettes.generated';
import { useChromeStyle } from '../chrome/chromeStyle';
import { useContentDemand } from './autofit';
import { usePlotlyFollowsBox } from './usePlotlyFollowsBox';
import RefetchOverlay from './RefetchOverlay';
import DiffSummaryChip from './chrome/DiffSummaryChip';
import ComponentSkeleton from './ComponentSkeleton';
import { useReportLoadStatus } from './DashboardLoadingProvider';
import { LoadAllState } from './chrome/LoadAllButton';
import { TileSubtitle, TileTitleRow } from './chrome/ComponentInfo';
import { titleCarriesDescription } from './chrome/descriptionText';
import { CARD_FRAME } from './cardFrame';
import FigureHeader from './FigureHeader';
import { useGenomeBrowserTarget } from './jbrowse/browserTarget';
import { openInGenomeBrowser } from './jbrowse/openAction';
import { contigOfClickedMark } from './jbrowse/contigClick';
import { figurePlotConfig, resolveFigureStyle } from './figureStyle';
import type { TabLinkTarget } from './tabLinks';
import { stripOverlayPoints, supportsAnnotation } from '../annotations/layer';
import { clearDrawnSelection, usePlotAnnotationLayer } from './annotations/usePlotAnnotationLayer';
import { PLOT_SORT_DEFAULT, applyPlotSort, isSortable } from '../plotSort';
import type { PlotSort } from '../plotSort';
import PlotSortMenu from './PlotSortMenu';

interface FigureRendererProps {
  dashboardId: string;
  metadata: StoredMetadata;
  filters: InteractiveFilter[];
  /** Receives a filter entry whenever the user lassos / clicks points. Pass
   *  ``value: []`` to clear. The parent merges by ``(index, source)``. */
  onFilterChange?: (filter: InteractiveFilter) => void;
  /** Counter to force refetch on realtime updates even when filters are unchanged. */
  refreshTick?: number;
  /** Batch to glow — a live arrival (auto-fade) or a pinned re-selection from
   *  the event log. Its ``ids`` are matched against the scatter customdata. */
  activeHighlight?: ActiveHighlight | null;
  /** Reports the sample/full state so the chrome can render a "load all points"
   *  action icon. ``null`` when the figure isn't downsampled. */
  onLoadAllState?: (state: LoadAllState | null) => void;
  /** Receives the sort menu for the tile's action row (#1488); null when the
   *  figure has nothing to sort. Without it the menu sits in the header. */
  onSortMenu?: (menu: React.ReactNode | null) => void;
  /** Selection groups to color the figure by. Folded into the render request;
   *  the server annotates rows and colors traces by group membership. */
  groupRender?: GroupRenderState;
  /** Render another component's figure in this tile: a highlight showing a
   *  figure that lives on another tab. Everything else (load status, the
   *  selection this tile emits) stays keyed on `metadata.index`. */
  renderSource?: { dashboardId: string; componentId: string };
  /** Style the server draws the plot in, over the figure's own. */
  styleRequest?: FigureStyleRequest;
  /** The tab the figure comes from, linked from a showcase header. */
  sourceLink?: TabLinkTarget | null;
  /** One panel of a split: the plot alone, no frame, header or caption. */
  bare?: boolean;
  /** View-only category sort (#1488), handed to a split's panels by the tile. */
  sort?: PlotSort;
}

const NOOP = () => {};

/**
 * Renders a Plotly figure component. Server-side path: FastAPI calls
 * `_create_figure_from_data` (the same function the Dash callback uses) and
 * returns the figure JSON. Client renders via react-plotly.js — no Dash
 * callback round-trip, no `_dash-update-component`.
 *
 * When ``selection_enabled`` is set on the component metadata, lasso / box
 * selections and point clicks are extracted from Plotly events and dispatched
 * via ``onFilterChange`` with ``source="scatter_selection"`` (mirrors the Dash
 * scatter selection callback in
 * ``depictio/dash/modules/figure_component/callbacks/selection.py``).
 */
const FigureRenderer: React.FC<FigureRendererProps> = ({
  dashboardId,
  metadata,
  filters,
  onFilterChange,
  refreshTick,
  activeHighlight,
  onLoadAllState,
  onSortMenu,
  groupRender,
  renderSource,
  styleRequest,
  sourceLink,
  bare = false,
  sort: sortProp,
}) => {
  // View-only category sort (#1488, #360): this tile's state, never saved.
  const [ownSort, setSort] = useState<PlotSort>(PLOT_SORT_DEFAULT);
  const sort = sortProp ?? ownSort;
  const [figure, setFigure] = useState<{ data?: unknown[]; layout?: Record<string, unknown> } | null>(null);
  const [renderMeta, setRenderMeta] = useState<FigureResponse['metadata'] | null>(null);
  // Split a figure the server cannot cut (#1397, #1476): the whole figure is
  // drawn once per group instead, each from that group's rows (the advanced
  // viz `SplitPanels`, one filter per panel). A code figure that never names
  // the groups, or a chart type with no facets, splits at once; any other UI
  // figure after the server answered that its split did not take.
  const splitPanelsKey =
    !bare && groupRender?.display === 'facet'
      ? JSON.stringify(panelsForGrouping(groupRender, filters))
      : '[]';
  const codePanels = useMemo(() => JSON.parse(splitPanelsKey) as PanelSpec[], [splitPanelsKey]);
  const splitting =
    splitPanelsUsable(codePanels.length, Boolean(groupRender?.keepColor)) &&
    drawnOncePerPanel(metadata, renderMeta?.group_split);
  // User opted to render every point for this component (bypasses the cap).
  // Reset whenever the filters change so a new slice starts capped again.
  const [fullLoad, setFullLoad] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const { colorScheme } = useMantineColorScheme();
  // Data time travel: `body` merges into the request, `key` goes in the fetch
  // effect's deps so a pin change actually refetches instead of relabelling
  // stale data.
  const {
    body: versionBody,
    key: versionKey,
    definitionVersionId,
  } = useDataVersionRequest();
  // `metadata.index` is identity and never moves, so a component whose
  // *definition* was swapped underneath a mounted renderer (a restore, an
  // in-place edit) would keep showing the old chart until a page reload.
  const definitionKey = renderDefinitionKey(metadata, definitionVersionId);
  const theme: 'light' | 'dark' = colorScheme === 'dark' ? 'dark' : 'light';
  const chromeStyle = useChromeStyle();
  const uiScale = useUiScale();
  // Per-figure font-size multiplier on top of the dashboard-wide preference.
  const componentFontScale =
    typeof metadata.font_scale === 'number' && metadata.font_scale > 0 ? metadata.font_scale : 1;
  const effectiveFontScale = uiScale * componentFontScale;
  const [containerRef, inView] = useInView<HTMLDivElement>('200px');
  // `minimal`: the showcase look. The server restyles the plot; the viewer
  // draws the card around it — header with badge and subtitle, card frame,
  // toolbar on hover only.
  const showcase = resolveFigureStyle(metadata.figure_style) === 'minimal';
  const renderDashboardId = renderSource?.dashboardId ?? dashboardId;
  const renderComponentId = renderSource?.componentId ?? metadata.index;

  // Cross-filtering needs a mark that names one row. Scatter traces do, and so
  // do bars and heatmap cells whose builder put the key in `customdata` (a
  // bar per variant); histograms / boxes / pies aggregate input rows into
  // bins, so a click there names nothing and legacy metadata with
  // `selection_enabled: true` on one is silently no-op'd. This gate is not the
  // scatter-only machinery below (point cap, GL slot, new-item halo): a bar
  // click is a selection and nothing else.
  const selectionEnabled =
    Boolean(metadata.selection_enabled) && !!onFilterChange && supportsPointSelection(metadata.visu_type);
  const selectionColumn =
    typeof metadata.selection_column === 'string'
      ? (metadata.selection_column as string)
      : undefined;
  const selectionColumnIndex =
    typeof metadata.selection_column_index === 'number'
      ? (metadata.selection_column_index as number)
      : 0;

  // The figure must NOT filter itself by its own scatter selection — otherwise
  // a lasso shrinks the chart to the selected points and the user can't lasso
  // again. Strip our own ``scatter_selection`` entry before fetching. Other
  // components still see it in their filters[] and narrow accordingly.
  //
  // Deliberately NOT stripped: a `group_filter` derived from a selection that
  // was saved on this very figure. Once saved, a group is an ordinary
  // dashboard filter (the live selection slot has been freed), so it narrows
  // its source figure like everything else — see selectionGroups.ts.
  const filtersForFetch = useMemo(
    () =>
      filters.filter(
        (f) => !(f.index === metadata.index && f.source === 'scatter_selection'),
      ),
    [filters, metadata.index],
  );

  // A new filter slice may have a different point count — go back to the capped
  // render so the user re-opts into a full load for the new data.
  useEffect(() => {
    setFullLoad(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(filtersForFetch)]);

  useEffect(() => {
    if (!inView || splitting) return;
    let cancelled = false;
    // Abort the request itself, not just its result handling: a stale render
    // otherwise keeps its queue slot and its API worker for as long as it takes
    // to finish work nobody will look at.
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    // Queued so a dense dashboard doesn't fire every figure's render at once;
    // the vertical position is the priority, so the top of the page paints first.
    const options: RenderFigureOptions | undefined =
      groupRender || styleRequest
        ? {
            ...(groupRender
              ? {
                  groups: groupRender.groups,
                  colorByGroup: groupRender.colorByGroup,
                  colorByColumn: groupRender.colorByColumn,
                  display: groupRender.display,
                  showOther: groupRender.showOther,
                  keepColor: groupRender.keepColor,
                  showOverall: groupRender.showOverall,
                }
              : {}),
            ...(styleRequest ? { style: styleRequest } : {}),
          }
        : undefined;
    enqueueFetch(
      () =>
        renderFigure(
          renderDashboardId,
          renderComponentId,
          filtersForFetch,
          theme,
          fullLoad,
          ctrl.signal,
          options,
          versionBody,
        ),
      metadata.layout?.y ?? 0,
    )
      .then((res) => {
        if (cancelled) return;
        // Keep the previous figure mounted while the next response is in
        // flight; only the data/layout dicts swap. Plotly diffs props, so
        // this avoids the full SVG teardown/init the old "unmount + full
        // loader" pattern triggered.
        setFigure(res.figure);
        setRenderMeta(res.metadata ?? null);
      })
      .catch((err) => {
        // A superseded round is the user changing their mind, not a failure:
        // surfacing it would flash an error on a component that is about to be
        // re-rendered anyway.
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
  }, [renderDashboardId, renderComponentId, JSON.stringify(filtersForFetch), theme, inView, refreshTick, fullLoad, JSON.stringify(groupRender ?? null), JSON.stringify(styleRequest ?? null), versionKey, definitionKey, splitting]);

  // First-paint loader vs refetch overlay: only show the big "Rendering…"
  // block until we have something to show; subsequent fetches keep the
  // previous content visible with a small overlay spinner.
  const isInitialLoad = figure === null;
  const showInitialLoader = !splitting && (!inView || (isInitialLoad && loading));
  const showRefetchOverlay = !isInitialLoad && loading;

  // What this figure's content says it needs, in grid rows. Server-side,
  // because a Plotly figure fills whatever box it is given: nothing in the DOM
  // says two bars are two bars, only the builder that counted the categories
  // does. Absent for the visu types where the count says nothing about the
  // height a reader wants (scatter, line), and ignored altogether unless the
  // component opts in with `layout: {fit: auto}`, figures default to `fixed`.
  useContentDemand(metadata.index, renderMeta?.content_demand ?? null);
  // That demand resizes the tile without resizing the window.
  const plotBoxRef = useRef<HTMLDivElement | null>(null);
  usePlotlyFollowsBox(plotBoxRef, figure !== null);

  // Report load status to the dashboard registry. Off-screen → pending (null);
  // once we have a figure it stays "ready" through any refetch overlay.
  useReportLoadStatus(
    metadata.index,
    !inView ? null : figure != null ? 'ready' : error ? 'error' : 'loading',
  );

  const emitSelection = (values: string[]) => {
    if (!onFilterChange) return;
    onFilterChange({
      index: metadata.index,
      value: values,
      source: 'scatter_selection',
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

  const handleSelected = (event: any) => {
    if (!selectionEnabled || !selectionColumn) return;
    const values = extractScatterSelection(stripOverlayPoints(event), selectionColumnIndex);
    emitSelection(values);
  };

  const handleClick = (event: any) => {
    if (!selectionEnabled || !selectionColumn) return;
    // Treat single-point click as a one-element selection — Dash does the same.
    const values = extractScatterSelection(stripOverlayPoints(event), selectionColumnIndex);
    emitSelection(values);
  };

  // `click_opens_browser`: a bar per contig, and a click on it goes to that
  // contig in the family's genome browser (on its own tab, or by event when it
  // is on this one). It leaves the figure's own selection alone.
  const browserTarget = useGenomeBrowserTarget();
  const clickOpensBrowser = metadata.click_opens_browser === true && browserTarget != null;
  const handleBrowserClick = (event: any) => {
    if (!browserTarget) return;
    const contig = contigOfClickedMark(
      stripOverlayPoints(event),
      metadata.dict_kwargs as Record<string, unknown> | undefined,
    );
    if (contig) openInGenomeBrowser(browserTarget, contig);
  };
  const handlePlotClick =
    selectionEnabled || clickOpensBrowser
      ? (event: any) => {
          handleClick(event);
          if (clickOpensBrowser) handleBrowserClick(event);
        }
      : undefined;

  const handleDeselect = () => {
    if (!selectionEnabled) return;
    emitSelection([]);
  };

  const hasOwnSelection = useMemo(() => {
    return filters.some(
      (f) =>
        f.index === metadata.index &&
        f.source === 'scatter_selection' &&
        Array.isArray(f.value) &&
        f.value.length > 0,
    );
  }, [filters, metadata.index]);

  // Track whether THIS component had its own selection on the previous render
  // so we only fire the clear effect on the true→false transition (someone
  // pressed the chrome reset button or deselected externally). Without this
  // gate the effect would also run on first mount before any selection ever
  // existed.
  const prevHadOwnSelection = useRef(false);

  useEffect(() => {
    const wasActive = prevHadOwnSelection.current;
    prevHadOwnSelection.current = hasOwnSelection;
    if (!wasActive || hasOwnSelection) return;

    // relayout({selections: null}) wipes drawn selection shapes (lasso/box
    // outline) and restyle({selectedpoints: null}) restores the un-dimmed
    // look on every trace. The graph div is the annotation layer's, which
    // tracks it through `plotProps`.
    clearDrawnSelection(annotations.gdRef.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasOwnSelection]);

  // ── New-item highlight pipeline ───────────────────────────────────────────
  // Only wired for scatter visualisations — histograms / box / bar aggregate
  // points and have no per-row identity in the rendered figure dict. The IDs
  // come from the same ``customdata[selection_column_index]`` channel that
  // drives lasso/click selection, so the hook works whether or not selection
  // is enabled on the component.
  const isScatterLike = metadata.visu_type === 'scatter' || metadata.visu_type === 'scatter_3d';
  const highlightDurationMs =
    typeof metadata.highlight_duration_ms === 'number'
      ? (metadata.highlight_duration_ms as number)
      : 3000;
  const highlightColor =
    typeof metadata.highlight_color === 'string' && metadata.highlight_color
      ? (metadata.highlight_color as string)
      : 'rgba(255,193,7,0.85)';

  const figureIds = useMemo<string[]>(() => {
    if (!isScatterLike || !figure || !Array.isArray(figure.data)) return [];
    const out: string[] = [];
    for (const trace of figure.data as Array<{ customdata?: unknown }>) {
      const ids = extractCustomdataIds(trace?.customdata, selectionColumnIndex);
      out.push(...ids);
    }
    return out;
  }, [figure, isScatterLike, selectionColumnIndex]);

  const newIds = useNewItemIds(figureIds, refreshTick);
  const highlightActive = useTransientFlag(refreshTick, highlightDurationMs);

  // Per-batch highlight, payload-driven. The scatter overlay only carries the
  // selection column's values in customdata, so a batch can only match when its
  // ``idColumn`` equals ``selectionColumn``. This is ADDITIVE with the legacy
  // client-side diff: live arrivals overlay via either path, a sticky batch
  // re-overlays with no refetch.
  const batchColumnAligned =
    !!activeHighlight &&
    (!activeHighlight.dcId || activeHighlight.dcId === metadata.dc_id) &&
    (!activeHighlight.idColumn || activeHighlight.idColumn === selectionColumn);
  const batchFadeActive = useTransientFlag(activeHighlight?.nonce, highlightDurationMs);
  const batchHighlightOn =
    batchColumnAligned && (activeHighlight!.sticky || batchFadeActive);
  // Union of the legacy diff (when its window is open) and the batch ids (when
  // its gate is on) — the overlay marks every id in the combined set.
  const effectiveIds = useMemo<Set<string>>(() => {
    const s = new Set<string>();
    if (highlightActive) newIds.forEach((id) => s.add(id));
    if (batchHighlightOn) activeHighlight!.ids.forEach((id) => s.add(id));
    return s;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [highlightActive, newIds, batchHighlightOn, activeHighlight?.ids]);
  const overlayActive = (highlightActive && newIds.size > 0) || batchHighlightOn;

  // Build an overlay trace with markers at the highlighted points' coordinates.
  // We re-derive x/y from the trace's own arrays by matching customdata index →
  // trace index. No mutation of existing traces.
  const overlayTrace = useMemo<Record<string, unknown> | null>(() => {
    if (!overlayActive || !isScatterLike || effectiveIds.size === 0 || !figure) return null;
    const data = (figure.data as Array<{
      x?: unknown;
      y?: unknown;
      customdata?: unknown;
    }>) || [];
    const xs: number[] = [];
    const ys: number[] = [];
    for (const trace of data) {
      const ids = extractCustomdataIds(trace?.customdata, selectionColumnIndex);
      if (ids.length === 0) continue;
      const xArr = asNumberArray(trace?.x);
      const yArr = asNumberArray(trace?.y);
      for (let i = 0; i < ids.length; i++) {
        if (effectiveIds.has(ids[i]) && i < xArr.length && i < yArr.length) {
          xs.push(xArr[i]);
          ys.push(yArr[i]);
        }
      }
    }
    if (xs.length === 0) return null;
    return {
      type: 'scatter',
      mode: 'markers',
      x: xs,
      y: ys,
      marker: {
        size: 16,
        color: highlightColor,
        line: { width: 2, color: '#ff9800' },
        symbol: 'circle-open',
      },
      hoverinfo: 'skip',
      showlegend: false,
      name: '__depictio_new_items',
    };
  }, [overlayActive, isScatterLike, effectiveIds, figure, selectionColumnIndex, highlightColor]);

  // Plotly Express emits `scattergl` above ~1000 points and the server passes
  // that verdict through in the figure JSON, so scatter figures are the ones
  // that consume the scarce GL contexts. Aggregated visus (bar, box,
  // histogram) never do and don't take a slot — see webglBudget.
  const glGranted = useWebglSlot(isScatterLike);

  // A figure that colours by no data column (one series, the template's
  // default colour) is drawn in the tab's hue; see figureTint.
  const tabHue = useTabHue();
  const tinted = useMemo(
    () => tintSingleSeries(figure?.data, figure?.layout, tabHue),
    [figure, tabHue],
  );

  const standingSelection = useMemo(
    () =>
      standingSelectionValues(filters, {
        index: String(metadata.index),
        dcId: typeof metadata.dc_id === 'string' ? metadata.dc_id : undefined,
        column: selectionColumn ?? null,
      }),
    [filters, metadata.index, metadata.dc_id, selectionColumn],
  );

  // "Compare with last visit" (#1397): the previous state laid over the
  // figure. Inert (no request, no overlay) unless the reader switched it on
  // from the tile's change dot, so every other host is unchanged. Not for a
  // tile that draws another tab's figure: its mark is keyed on its own index.
  const { comparing } = useChangeMark(String(metadata.index));
  const diffView = useFigureDiffOverlay({
    dashboardId,
    componentId: String(renderComponentId),
    comparing: comparing && !renderSource,
    filters: filtersForFetch,
    figure,
    rootRef: containerRef,
    theme,
  });

  const figureData = useMemo<unknown[]>(() => {
    let traces = (followSeriesHover(figure?.data ?? [], tinted.data) as PlotlyTrace[]) || [];
    if (standingSelection) traces = markSelectedPoints(traces, standingSelection, selectionColumnIndex);
    const base = diffView.apply(adaptGlTraces(traces, glGranted));
    return overlayTrace ? [...base, overlayTrace] : base;
  }, [figure, tinted, overlayTrace, glGranted, standingSelection, selectionColumnIndex, diffView.apply]);

  // A split panel sits under the tile's own title and its side's label: the
  // figure's Plotly title would only repeat the first, cut to the panel width.
  const inSplitPanel = React.useContext(InSplitPanelContext);
  const baseLayout = useMemo<Record<string, unknown>>(() => {
    // The chrome style's Plotly patch (fonts, backgrounds, grid) lands over the
    // server template, under everything this renderer decides below.
    // Reference lines first take the scheme on show: a figure drawn once for
    // both (the catalog) carries the other scheme's label colour otherwise.
    const srcLayout = applyChromePlotly(
      themeReferenceGuides(tinted.layout, theme),
      theme,
      chromeStyle,
    );
    const base: Record<string, unknown> = {
      ...srcLayout,
      autosize: true,
      margin: {
        l: 50,
        r: 20,
        t: 30,
        b: 50,
        ...((srcLayout.margin as Record<string, unknown>) || {}),
      },
    };
    if (inSplitPanel && srcLayout.title) {
      base.title = undefined;
      base.margin = { ...(base.margin as Record<string, unknown>), t: 10 };
    }
    if (effectiveFontScale !== 1) {
      // The mantine templates set the shared plot base size
      // (`PLOT_FONT_SIZES.base`). Scale it with the dashboard-wide font
      // preference times this figure's own `font_scale` (labels, ticks and
      // legend all inherit layout.font); per-figure size overrides (if any)
      // are preserved by scaling whatever base the server sent.
      const serverFont = (srcLayout.font as Record<string, unknown>) || {};
      const serverSize =
        typeof serverFont.size === 'number' ? serverFont.size : PLOT_FONT_SIZES.base;
      base.font = { ...serverFont, size: serverSize * effectiveFontScale };
    }
    if (selectionEnabled && !base.dragmode && selectsByDrag(metadata.visu_type)) {
      const mode =
        typeof metadata.selection_mode === 'string' ? metadata.selection_mode : 'lasso';
      base.dragmode = mode;
    }
    // uirevision controls when Plotly preserves zoom/pan/legend state. The
    // server bakes in `uirevision: "persistent"` so filter-driven refetches
    // keep the view stable, but that also makes realtime ticks invisible:
    // identical uirevision → Plotly assumes "same view" and skips repaint
    // even when data changes. Always overwrite per refreshTick so a true
    // realtime update produces a unique uirevision and a fresh draw. Filter
    // changes don't bump refreshTick, so zoom/pan still survive those.
    base.uirevision = `tick-${refreshTick ?? 0}`;
    return base;
    // uirevision above stays tied to refreshTick only: entering or leaving
    // annotate mode, or adding an annotation, must not reset the user's zoom.
  }, [tinted, selectionEnabled, metadata.visu_type, metadata.selection_mode, refreshTick, effectiveFontScale, theme, chromeStyle, inSplitPanel]);

  // Sort menu (#1488). "By group" is offered where the group of each category
  // is known: the figure's category axis is the column the groups were made on.
  const categoryColumn = useMemo(() => {
    const kw = (metadata.dict_kwargs ?? {}) as Record<string, unknown>;
    const col = kw.orientation === 'h' ? kw.y : kw.x;
    return typeof col === 'string' ? col : null;
  }, [metadata.dict_kwargs]);
  const sortGroups = useMemo(() => {
    if (!categoryColumn || !groupRender?.colorByGroup) return undefined;
    const matching = groupRender.groups.filter((g) => g.column_name === categoryColumn && g.values?.length);
    return matching.length
      ? matching.map((g) => ({ name: g.name, members: new Set(g.values.map(String)) }))
      : undefined;
  }, [categoryColumn, groupRender]);
  const sortedLayout = useMemo(
    () => applyPlotSort(figure?.data, baseLayout, sort, sortGroups),
    [figure, baseLayout, sort, sortGroups],
  );
  const sortable = !bare && !splitting && !!figure && isSortable(figure.data);
  const groupsKnown = Boolean(sortGroups);
  const sortMenu = sortable ? (
    <PlotSortMenu sort={sort} onChange={setSort} groupsKnown={groupsKnown} kind="figure" />
  ) : null;
  // A tile hands the menu to its action row (`onSortMenu`), next to
  // fullscreen and download; a figure drawn without that row keeps it in its
  // header.
  const headerSortMenu = onSortMenu ? null : sortMenu;
  useEffect(() => {
    if (!onSortMenu) return;
    onSortMenu(
      sortable ? (
        <PlotSortMenu sort={sort} onChange={setSort} groupsKnown={groupsKnown} kind="figure" tileAction />
      ) : null,
    );
  }, [onSortMenu, sortable, sort, groupsKnown]);
  useEffect(() => () => onSortMenu?.(null), [onSortMenu]);

  // ── Annotation layer ──────────────────────────────────────────────────────
  // Datawrapper-style annotations (ranges, reference lines, marked points,
  // arrow notes) are drawn client-side on top of the server figure, and in
  // annotate mode Plotly gestures draw new ones instead of filtering. Marked
  // points match on the raw server traces (before the GL fallback and the
  // new-items halo).
  const annotations = usePlotAnnotationLayer({
    componentIndex: String(metadata.index),
    enabled: supportsAnnotation(metadata),
    data: figureData,
    layout: sortedLayout,
    sourceData: figure?.data,
    pointIdIndex: selectionColumnIndex,
    pointIdColumn: selectionColumn,
  });

  const missingPointsBadges = annotations.badges;

  // "N of M points" indicator. Passive/informational — the full-load toggle
  // itself lives in the component chrome (see the onLoadAllState effect below),
  // matching the table's row indicator for a consistent look and placement.
  const reductionBadge = useMemo(() => {
    if (!renderMeta) return null;
    const displayed = renderMeta.displayed_data_count;
    const total = renderMeta.total_data_count;
    if (typeof displayed !== 'number') return null;
    if (renderMeta.was_sampled && typeof total === 'number') {
      return (
        <Badge variant="light" color="gray" size="xs" radius="sm">
          {displayed.toLocaleString()} / {total.toLocaleString()} pts
        </Badge>
      );
    }
    if (fullLoad && renderMeta.full_data_loaded) {
      return (
        <Badge variant="light" color="gray" size="xs" radius="sm">
          {displayed.toLocaleString()} pts (all)
        </Badge>
      );
    }
    return null;
  }, [renderMeta, fullLoad]);

  // "Grouped" / "by <column>" tag: the server confirmed it colored this figure
  // by the user's selection groups or by the global Color-by column (it may
  // decline, e.g. when the column isn't in this figure's data collection).
  // Explicit because both modes temporarily override the figure's own `color`
  // mapping.
  //
  // A group that could not reach this frame gets a badge too. Silence was the
  // old behaviour and it is indistinguishable from a tile that ignores
  // grouping altogether: the reader has no way to tell "these ids aren't this
  // component's" from "this is broken". The dimmed variant says which groups
  // missed and why, on hover. So does a figure that every group reached but
  // that still drew none of them: a code figure that never spreads the groups,
  // or a chart type the override cannot repaint.
  const groupStatus = summarizeGroupStatus(renderMeta?.group_status);
  const groupColored = Boolean(renderMeta?.group_colored);
  let groupedBadgeLabel: string | null = groupBadgeLabel(groupColored, groupStatus);
  if (!groupedBadgeLabel && renderMeta?.column_colored) {
    groupedBadgeLabel = `by ${renderMeta.column_colored}`;
  }
  // Drawn once per group, the tile is split whatever an earlier whole render
  // said about it: no badge, and it counts as grouped in the Analysis panel.
  const groupedBadge = groupedBadgeLabel && !splitting ? (
    <GroupStatusBadge
      label={groupedBadgeLabel}
      colored={groupColored || Boolean(renderMeta?.column_colored)}
      faulted={groupStatus?.faulted}
      reasons={groupBadgeReasons(
        groupColored,
        groupStatus,
        metadata.mode === 'code' ? GROUP_DECLINED_REASONS.code : GROUP_DECLINED_REASONS.ui,
      )}
    />
  ) : null;
  // Pooled for the Analysis panel, only while groups are asked for and the
  // server has answered for them. Under a column override the question is
  // whether the server recoloured by that column.
  useReportGroupReach(
    metadata.index,
    groupRender?.colorByGroup
      ? splitting || groupStatus
        ? splitting || groupColored
        : null
      : groupRender?.colorByColumn && renderMeta
        ? Boolean(renderMeta.column_colored)
        : null,
    { title: metadata.title, noun: 'figure', mode: splitting ? 'split' : 'colours' },
  );

  // Publish the sample/full state so the chrome can render the "load all points"
  // action icon in the same cluster as reset / fullscreen. Bidirectional: the
  // toggle flips back to the sampled view once fully loaded.
  useEffect(() => {
    if (!onLoadAllState) return;
    const canToggle =
      !!renderMeta && (renderMeta.was_sampled || (fullLoad && !!renderMeta.full_data_loaded));
    onLoadAllState(
      canToggle
        ? {
            reduced: !fullLoad,
            full: fullLoad,
            loading,
            toggle: () => setFullLoad((v) => !v),
            noun: 'points',
          }
        : null,
    );
  }, [onLoadAllState, renderMeta, fullLoad, loading]);

  const subtitle = typeof metadata.subtitle === 'string' ? metadata.subtitle.trim() : '';
  const iconName = typeof metadata.icon_name === 'string' ? metadata.icon_name : '';
  const iconColor = typeof metadata.icon_color === 'string' ? metadata.icon_color : '';
  const caption = !bare && typeof metadata.caption === 'string' ? metadata.caption.trim() : '';
  const showcaseHeader =
    !bare &&
    showcase && Boolean(metadata.title || subtitle || iconName || reductionBadge || groupedBadge || sourceLink);
  // The plain header row: the title and the figure's status chips. A chrome
  // style styles the row (`data-headed` on the tile) and, when the title leads
  // it, the title (`dc-tile-head`), without a `:has()` to look for either.
  // The description rides the title row when this figure has one (the chrome
  // leaves its toolbar icon out then, see `titleCarriesDescription`).
  const infoDescription = titleCarriesDescription('figure', metadata)
    ? String(metadata.description).trim()
    : '';
  const plainHeader =
    !bare &&
    !showcase &&
    Boolean(
      metadata.title || reductionBadge || groupedBadge || missingPointsBadges.length > 0 || headerSortMenu,
    );

  return (
    <Paper
      ref={containerRef}
      p={bare ? 0 : showcase ? 'md' : 'sm'}
      withBorder={!showcase && !bare}
      radius="md"
      className={bare ? 'dc-tile--figure' : 'dc-tile dc-tile--figure'}
      data-showcase={showcase || undefined}
      data-headed={plainHeader || undefined}
      style={{
        flex: 1,
        minHeight: 0,
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
        // The metric cards' frame, so a showcase figure sits in a row of
        // headline cards as one more of them.
        ...(showcase ? CARD_FRAME : {}),
      }}
    >
      {showcaseHeader ? (
        <FigureHeader
          title={metadata.title}
          subtitle={subtitle}
          icon={iconName || undefined}
          iconColor={iconColor || undefined}
          source={sourceLink}
          badges={
            reductionBadge || groupedBadge || missingPointsBadges.length > 0 || headerSortMenu ? (
              <>
                {reductionBadge}
                {groupedBadge}
                {missingPointsBadges}
                {headerSortMenu}
              </>
            ) : undefined
          }
        />
      ) : plainHeader && infoDescription ? (
        // The title row and a one-line subtitle; the full description is one
        // click away on the info icon (see ComponentInfo).
        <Stack gap={2} mb="xs" className="dc-tile-head">
          <TileTitleRow
            title={metadata.title as string}
            description={infoDescription}
            badges={
              <>
                {reductionBadge}
                {groupedBadge}
                {missingPointsBadges}
                {headerSortMenu}
              </>
            }
          />
          <TileSubtitle description={infoDescription} />
        </Stack>
      ) : (
        plainHeader && (
          <Group
            gap="xs"
            mb="xs"
            wrap="nowrap"
            className={metadata.title ? 'dc-tile-head' : undefined}
          >
            {metadata.title && (
              <Text fw={600} size="sm">
                {metadata.title}
              </Text>
            )}
            {reductionBadge}
            {groupedBadge}
            {missingPointsBadges}
            {headerSortMenu && <div style={{ marginLeft: 'auto', paddingRight: 28 }}>{headerSortMenu}</div>}
          </Group>
        )
      )}
      {showInitialLoader && <ComponentSkeleton variant="block" />}
      {error && isInitialLoad && (
        <Stack style={{ flex: 1 }} justify="center" align="center">
          <Text size="sm" c="red">Figure failed: {error}</Text>
        </Stack>
      )}
      {comparing && !renderSource && !bare && !splitting && (
        <DiffSummaryChip
          diff={diffView.diff}
          loading={diffView.loading}
          error={diffView.error}
          matched={diffView.overlay.matched}
        />
      )}
      {splitting && (
        <div style={{ flex: 1, minHeight: 0 }} data-testid="figure-split-panels">
          <SplitPanels
            panels={codePanels}
            filters={filters}
            onIneffective={NOOP}
            renderPanel={(panelFilters, key) => (
              <FigureRenderer
                key={key}
                dashboardId={dashboardId}
                metadata={metadata}
                filters={panelFilters}
                refreshTick={refreshTick}
                renderSource={renderSource}
                styleRequest={styleRequest}
                sort={sort}
                bare
              />
            )}
          />
        </div>
      )}
      {figure && !splitting && (
        <div ref={plotBoxRef} style={{ flex: 1, minHeight: 0, position: 'relative' }}>
          <Plot
            data={annotations.data as any[]}
            layout={annotations.layout}
            revision={refreshTick ?? 0}
            config={figurePlotConfig(showcase ? 'minimal' : 'default')}
            style={{ width: '100%', height: '100%' }}
            useResizeHandler
            // In annotate mode the selection handlers are detached: gestures
            // draw annotations and never filter the dashboard.
            {...annotations.plotProps({
              onSelected: selectionEnabled ? handleSelected : undefined,
              onClick: handlePlotClick,
              onDeselect: selectionEnabled ? handleDeselect : undefined,
            })}
          />
          {annotations.toolbar}
          <RefetchOverlay visible={showRefetchOverlay} />
        </div>
      )}
      {caption && (
        // How to read the plot, under it: what a mark is, what a filter does.
        <Text
          size="xs"
          c="dimmed"
          mt={6}
          style={{ lineHeight: 1.45, flex: 'none', whiteSpace: 'pre-line' }}
          data-testid="figure-caption"
        >
          {caption}
        </Text>
      )}
    </Paper>
  );
};

export default FigureRenderer;
