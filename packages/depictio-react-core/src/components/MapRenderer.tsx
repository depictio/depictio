import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Badge,
  Box,
  Button,
  Group,
  NumberInput,
  Paper,
  Popover,
  Select,
  Slider,
  Text,
  Stack,
  rgba,
  useMantineColorScheme,
  useMantineTheme,
} from '@mantine/core';
import Plot from 'react-plotly.js';

import { renderMap, InteractiveFilter, StoredMetadata } from '../api';
import { useDataVersionRequest } from '../dataVersions';
import { renderDefinitionKey } from '../renderKey';
import {
  extractScatterSelection,
  filtersExcludingOwn,
  isMapSelectionEnabled,
  mapSelectionFilter,
  mapSelectionValues,
} from '../selection';
import RefetchOverlay from './RefetchOverlay';
import { usePlotAnnotationLayer } from './annotations/usePlotAnnotationLayer';
import ComponentSkeleton from './ComponentSkeleton';
import { useReportLoadStatus } from './DashboardLoadingProvider';
import GroupStatusBadge from './GroupStatusBadge';
import type { GroupRenderState } from '../selectionGroups';
import { TileSubtitle, TileTitleRow } from './chrome/ComponentInfo';
import { titleCarriesDescription } from './chrome/descriptionText';
import { collapseMapAttribution } from './map/collapseMapAttribution';
import { ensureGeoTopojson, hasGeoSubplot } from './map/geoAssets';
import { leftOffTotal, parseLeftOff } from './map/leftOff';
import type { LeftOff, LocationList } from './map/leftOff';
import MapSplit from './map/MapSplit';
import type { MapPanelShared } from './map/MapSplit';
import { figureSignature, mapGroupBadgeReasons, mapGroupPlan } from './map/split';
import type { MapGroupBadgeReason } from './map/split';
import {
  AppliedFit,
  MapFitSpec,
  computeMapFit,
  mapSubplotKey,
  parseMapFit,
  sameFit,
} from './map/fit';
// The same settings popover every advanced_viz renderer uses, imported from the
// leaf module rather than through AdvancedVizDispatch. That distinction is the
// whole chunking story: `AdvancedVizExtras` imports no renderer, so a map picks
// up the popover without dragging the ~17 plotly-heavy advanced_viz renderers
// onto its chunk. The import lives HERE and not in ComponentRenderer on
// purpose, because ComponentRenderer is eager and the map branch must not put
// any of this on the dashboard's boot path.
import { AdvancedVizSettingsPopover } from './advanced_viz/AdvancedVizExtras';

interface MapRendererProps {
  dashboardId: string;
  metadata: StoredMetadata;
  filters: InteractiveFilter[];
  /** Receives a filter entry with ``source="map_selection"`` whenever the
   *  user lassos / clicks points on the map. ``value: []`` clears. */
  onFilterChange?: (filter: InteractiveFilter) => void;
  /** Counter to force refetch on realtime updates even when filters are unchanged. */
  refreshTick?: number;
  /** Called with whether this map's figure has a legend or colour bar to show
   *  at all, so a host can offer the toggle only when it would do something. */
  onLegendPresence?: (present: boolean) => void;
  /** Receives the display-settings popover, for a host that has an action row
   *  to hang it in. Same shape as TableRenderer's `onLoadAllState`: the
   *  settings belong to the figure they restyle, so they are built here and
   *  the host only has to find them a slot. Null while the figure is still in
   *  flight, and on the map types none of the controls would reach. */
  onSettingsNode?: (node: React.ReactNode) => void;
  /** Overrides for hosts that supply their own chrome. The floating panel draws
   *  its own bordered card and header, so it asks for `bare` to avoid a card
   *  inside a card. */
  /** The dashboard's Analysis mode. In Split the map becomes one small map per
   *  group, all framed the same way; in Overlay it is drawn as it was and
   *  badged "not grouped". Absent means no grouping. */
  groupRender?: GroupRenderState;
  presentation?: {
    /** Render into a plain box instead of a bordered Paper, and skip the title.
     *  Also what moves the legend / colour bar onto the map: it marks the hosts
     *  that are short of width. */
    bare?: boolean;
    /** Show the figure's legend / colour bar. Defaults to true. It overlays the
     *  map either way — this is for hosts narrow enough that a long category
     *  list covers the tiles it is meant to explain. */
    showLegend?: boolean;
  };
}

/** What `MapPanelRenderer` takes beyond what the host passes. */
interface MapPanelProps extends Omit<MapRendererProps, 'groupRender'> {
  /** Set when this map is one panel of a split: read-only, framed by the split
   *  rather than by itself, and reporting to it. */
  shared?: MapPanelShared;
  /** The "not grouped" badge, when the tile is drawn whole against a grouping
   *  the map did not honour. */
  groupBadge?: React.ReactNode;
}

/** Below this tile width a map floats its legend over the basemap. */
const NARROW_MAP_PX = 560;

/**
 * Renders a Plotly map component (px.scatter_map / density_map / choropleth_map).
 * Mirrors FigureRenderer: server returns a Plotly figure dict via
 * ``POST /dashboards/render_map/{id}/{component_id}``, React renders via
 * react-plotly.js. No Leaflet — Depictio's map module is Plotly-based.
 *
 * Selection wiring matches the scatter-figure path (lasso / click → emit a
 * filter with ``source="map_selection"``). Skipped for ``choropleth_map`` —
 * choropleth shapes are non-point geometries that Plotly's selection events
 * don't cover, mirroring Dash's behavior.
 */

const MapPanelRenderer: React.FC<MapPanelProps> = ({
  dashboardId,
  metadata,
  filters,
  onFilterChange,
  refreshTick,
  onLegendPresence,
  onSettingsNode,
  presentation,
  shared,
  groupBadge,
}) => {
  // A panel of a split is a small multiple: selecting in one would filter the
  // others out from under it, so it takes no selection and draws no tools.
  const isPanel = shared != null;
  const sharedView = shared?.view ?? null;
  const sharedKey = shared?.key;
  const reportToSplit = shared?.report;
  const holding = Boolean(shared?.hold) && sharedView == null;
  const plotRef = useRef<HTMLDivElement | null>(null);
  const [figure, setFigure] = useState<{ data?: unknown[]; layout?: Record<string, unknown> } | null>(null);
  const [fitSpec, setFitSpec] = useState<MapFitSpec | null>(null);
  // Country map only: the location values it could not draw.
  const [unmatched, setUnmatched] = useState<LeftOff | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const { colorScheme } = useMantineColorScheme();
  const mantineTheme = useMantineTheme();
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

  const selectionEnabled = !isPanel && isMapSelectionEnabled(metadata, !!onFilterChange);
  const selectionColumn =
    typeof metadata.selection_column === 'string'
      ? (metadata.selection_column as string)
      : undefined;
  const selectionColumnIndex =
    typeof metadata.selection_column_index === 'number'
      ? (metadata.selection_column_index as number)
      : 0;

  // Strip our own ``map_selection`` filter before fetching — see the matching
  // comment in FigureRenderer / TableRenderer.
  const filtersForFetch = useMemo(
    () => filtersExcludingOwn(filters, metadata.index, 'map_selection'),
    [filters, metadata.index],
  );

  // What this map currently has selected. Plotly tracks that internally while
  // the user is lassoing, but not across a remount — and a floating map
  // remounts on every tab switch while its selection keeps filtering the rest
  // of the dashboard. Reading it back from the filter list is what keeps the
  // highlight and the actual filtering in agreement.
  const selectedValues = useMemo(
    () => mapSelectionValues(filters, metadata.index),
    [filters, metadata.index],
  );
  const selectedKey = selectedValues.join('\u0000');

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    renderMap(dashboardId, metadata.index, filtersForFetch, theme, versionBody)
      .then(async (res) => {
        // A country map draws on a geo subplot whose outline must be in place
        // before Plotly asks for it (see `geoAssets.ts`).
        await ensureGeoTopojson(res.figure);
        if (cancelled) return;
        // Keep the previous map mounted while the next response is in
        // flight; Plotly diffs props so swapping data/layout in place
        // avoids the full tile-layer teardown the old loader pattern caused.
        setFigure(res.figure);
        setFitSpec(parseMapFit(res.metadata));
        setUnmatched(parseLeftOff(res.metadata));
      })
      .catch((err) => {
        if (cancelled) return;
        setError(err?.message || String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dashboardId, metadata.index, JSON.stringify(filtersForFetch), theme, refreshTick, versionKey, definitionKey]);

  // Fold the basemap credit down to its ⓘ once the plot has a container to
  // look in. Deliberately an effect and not one of Plotly's `onInitialized` /
  // `onAfterPlot` callbacks: react-plotly.js only fires those once
  // `Plotly.react` resolves, and a map subplot resolves from
  // `resolveOnRender` — a `render` handler that waits for `map.loaded()`. If
  // the last frame maplibre draws happens while that is still false, no further
  // render comes and the promise stays pending for the life of the plot. That
  // was observed on a slow basemap, which is exactly when the credit is late
  // enough to matter. The helper waits for the control to appear on its own.
  useEffect(() => {
    if (!figure) return;
    collapseMapAttribution(plotRef.current);
  }, [figure]);

  const isInitialLoad = figure === null;
  const showInitialLoader = isInitialLoad && loading;
  const showRefetchOverlay = !isInitialLoad && loading;

  // Report load status to the dashboard registry (maps fetch on mount, no
  // viewport gate — so no deferred state).
  // A panel leaves the registry to its split, which reports once for the tile:
  // N panels writing one index would mark it ready as soon as the first landed.
  useReportLoadStatus(
    isPanel ? `${metadata.index}::panel::${sharedKey}` : metadata.index,
    isPanel ? null : figure != null ? 'ready' : error ? 'error' : 'loading',
  );
  useEffect(() => {
    if (!reportToSplit || sharedKey == null) return;
    reportToSplit(sharedKey, {
      status: figure != null ? 'ready' : error ? 'error' : 'loading',
      busy: loading,
      signature: figureSignature(figure),
    });
  }, [reportToSplit, sharedKey, figure, error, loading]);

  const emitSelection = (values: string[]) => {
    if (!onFilterChange) return;
    onFilterChange(mapSelectionFilter(metadata, values));
  };

  /** Lasso/box release and plain click both mean the same thing to a map: the
   *  points Plotly hands back are the new selection. */
  const handlePointSelection = (event: any) => {
    if (!selectionEnabled || !selectionColumn) return;
    emitSelection(extractScatterSelection(event, selectionColumnIndex));
  };

  const handleDeselect = () => {
    if (!selectionEnabled) return;
    emitSelection([]);
  };

  const bare = Boolean(presentation?.bare);
  const showLegend = presentation?.showLegend ?? true;

  // ---------------------------------------------------------------------
  // Re-fitting the viewport to the box we actually got.
  //
  // `render_map` frames the data against a guessed 600x400 viewport, because
  // the server has no idea who is rendering. A grid tile is close enough to
  // that; the docked panel is neither as wide nor anywhere near as tall, so
  // the server's zoom comes back about a level too tight and the outer points
  // fall off the edges. So the server also ships the bounding box it fitted
  // (`metadata.fit`) and we redo the same arithmetic against the measured
  // container. It is the box and not the figure's own traces because a
  // choropleth's geometry is server-side GeoJSON that never reaches us.
  const [boxSize, setBoxSize] = useState<{ width: number; height: number } | null>(null);
  const [appliedFit, setAppliedFit] = useState<AppliedFit | null>(null);
  // True once the viewer has panned or zoomed by hand, which is what stops a
  // resize or a filter change from dragging the map back out from under them.
  // Deliberately never cleared while the plot stays mounted: that is already
  // how the rest of the viewport behaves, because Plotly stores a direct GUI
  // edit and `map.uirevision` holds it against every later figure.
  const userMovedRef = useRef(false);
  const appliedFitRef = useRef<AppliedFit | null>(null);
  const fitRevRef = useRef(0);

  useEffect(() => {
    const el = plotRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (!rect) return;
      // Rounded, and only stored when it actually changed: a sub-pixel
      // reflow must not turn into a state update, let alone one that resizes
      // the plot again.
      const width = Math.round(rect.width);
      const height = Math.round(rect.height);
      if (width < 1 || height < 1) return;
      setBoxSize((prev) =>
        prev && prev.width === width && prev.height === height ? prev : { width, height },
      );
    });
    ro.observe(el);
    return () => ro.disconnect();
    // The observed div only exists once there is a figure to draw, so the
    // observer has to be (re)attached when that flips.
  }, [isInitialLoad]);

  useEffect(() => {
    if (!boxSize) return;
    // Plotly's margins come off the container before the map subplot gets what
    // is left, so the fit has to be against the drawing area rather than the
    // div. The top margin is always given back (see the layout below).
    const margin = (figure?.layout?.margin as Record<string, unknown>) || {};
    const width = boxSize.width - numberOr(margin.l, 0) - numberOr(margin.r, 0);
    const height = boxSize.height - numberOr(margin.b, 0);
    if (width < 1 || height < 1) return;
    // A panel says how big it is even after the viewer has moved it: the split
    // frames every panel against the smallest.
    if (reportToSplit && sharedKey != null) reportToSplit(sharedKey, { box: { width, height } });
    if (userMovedRef.current) return;
    // In a split the framing is the split's, not this panel's own fit: the same
    // extent and zoom in every panel is the point. Without one (the unsplit
    // data had no extent) the panel frames itself like any map.
    if (!sharedView && !fitSpec) return;
    const next = sharedView ?? computeMapFit(fitSpec as MapFitSpec, width, height);
    // The last fit is mirrored in a ref rather than read out of state, so the
    // comparison happens once here instead of inside a state updater React is
    // free to call more than once.
    if (appliedFitRef.current && sameFit(appliedFitRef.current, next)) return;
    fitRevRef.current += 1;
    const applied: AppliedFit = { ...next, revision: `fit-${fitRevRef.current}` };
    appliedFitRef.current = applied;
    setAppliedFit(applied);
  }, [fitSpec, boxSize, figure, sharedView, reportToSplit, sharedKey]);

  /** Plotly reports every user pan / zoom / rotate through relayout, keyed
   *  under the map subplot. Our own re-fits go through props and reach the map
   *  as a `Plotly.react`, which emits `plotly_react` and never this, so
   *  anything arriving here is the viewer's own doing. */
  const handleRelayout = useCallback((event: unknown) => {
    if (!event || typeof event !== 'object') return;
    const moved = Object.keys(event).some((key) => /^map(box)?[._]/.test(key));
    if (moved) userMovedRef.current = true;
  }, []);

  // Does this figure have anything to legend? Plotly only draws a legend for
  // more than one named trace, and a colour bar only for a colour axis — read
  // off the raw figure, not the layout below, so the answer does not flip when
  // the viewer folds the legend away.
  const legendPresent = useMemo(() => {
    if (!figure) return false;
    if (figure.layout?.coloraxis) return true;
    const traces = (figure.data as any[]) || [];
    return traces.filter((t) => t?.showlegend !== false && t?.name).length > 1;
  }, [figure]);

  useEffect(() => {
    onLegendPresence?.(legendPresent);
  }, [legendPresent, onLegendPresence]);

  /** A plate to sit the legend on: it now floats over the basemap, and the
   *  tiles underneath are far too busy to read text off directly. */
  const overlayPlate = useMemo(() => {
    const surface = theme === 'dark' ? mantineTheme.colors.dark[7] : mantineTheme.white;
    const border = theme === 'dark' ? mantineTheme.colors.dark[4] : mantineTheme.colors.gray[3];
    return { bgcolor: rgba(surface, 0.85), bordercolor: rgba(border, 0.9) };
  }, [theme, mantineTheme]);

  // ---------------------------------------------------------------------
  // On-the-fly display settings.
  //
  // Deliberately cosmetic and deliberately client-side: every one of these
  // restyles the figure the server has ALREADY returned, so none of them
  // refetches. That is what makes them instant, and it is also their limit.
  // Anything that would change which rows are drawn belongs in the component's
  // authored config, not here.
  //
  // `null` means "whatever the server drew". The controls display the figure's
  // own value until one is touched, so a control can never claim a value the
  // map is not showing. That matters for the basemap in particular: the server
  // swaps `map_style` by colour scheme (carto-positron ⇄ carto-darkmatter), so
  // the authored value is not reliably what is on screen.
  const [sizeOverride, setSizeOverride] = useState<number | null>(null);
  const [opacityOverride, setOpacityOverride] = useState<number | null>(null);
  const [styleOverride, setStyleOverride] = useState<string | null>(null);

  /** What the server actually drew, read back off the figure. */
  const shown = useMemo(() => {
    const traces = (figure?.data as any[]) || [];
    const typeOf = (t: any) => String(t?.type || '');
    // `startsWith` rather than equality so the legacy `*mapbox` trace names are
    // covered too; both carry the same marker / radius properties.
    const point = traces.find((t) => typeOf(t).startsWith('scattermap'));
    const density = traces.find((t) => typeOf(t).startsWith('densitymap'));
    // `choropleth` (no `map`) is the geo-subplot trace of a country map.
    const region = traces.find(
      (t) => typeOf(t).startsWith('choroplethmap') || typeOf(t) === 'choropleth',
    );
    const rawSize = point?.marker?.size;
    const mapLayout =
      ((figure?.layout?.map || figure?.layout?.mapbox) as Record<string, unknown>) || {};
    return {
      hasPoints: Boolean(point),
      hasDensity: Boolean(density),
      // True when marker size encodes a column: sizes are then per-point and
      // the scale is carried by `sizeref`, so writing a scalar would erase the
      // encoding. The size control rescales `sizeref` in that case.
      sizeEncoded: Array.isArray(rawSize),
      sizeref: numberOr(point?.marker?.sizeref, null),
      // With no size column the server writes `size_max` straight onto
      // `marker.size` (see _render_scatter_map), so a scalar here IS the
      // authored maximum. With one, `size_max` only reaches the figure through
      // `sizeref` and has to come from the metadata.
      size: numberOr(rawSize, numberOr(metadata.size_max, DEFAULT_SIZE_MAX)),
      radius: numberOr(density?.radius, DEFAULT_DENSITY_RADIUS),
      opacity: numberOr(
        point?.marker?.opacity ?? region?.marker?.opacity ?? density?.opacity,
        1,
      ),
      style: styleName(mapLayout.style),
    };
  }, [figure, metadata.size_max]);

  /** Restyle one trace, returning it UNTOUCHED when nothing is overridden. The
   *  identity matters: a fresh object makes Plotly redraw the whole layer, the
   *  same reason `selectedKey` stands in for `selectedValues` below. */
  const applyDisplay = useCallback(
    (trace: any) => {
      const type = String(trace?.type || '');
      if (type.startsWith('densitymap')) {
        if (sizeOverride == null && opacityOverride == null) return trace;
        return {
          ...trace,
          // A density layer has no markers; its `radius` is the equivalent
          // knob, which is why the control relabels itself for one.
          ...(sizeOverride != null ? { radius: sizeOverride } : {}),
          ...(opacityOverride != null ? { opacity: opacityOverride } : {}),
        };
      }
      const isPoint = type.startsWith('scattermap');
      if (!isPoint && !type.startsWith('choroplethmap') && type !== 'choropleth') return trace;
      const marker: Record<string, unknown> = {};
      if (opacityOverride != null) marker.opacity = opacityOverride;
      if (isPoint && sizeOverride != null) {
        if (!shown.sizeEncoded) {
          marker.size = sizeOverride;
        } else if (shown.sizeref != null) {
          // Plotly Express derives `sizeref` as max(value) / size_max², so a
          // new maximum is a pure rescale of what the server computed and
          // needs no knowledge of the data range. The per-point sizes stay as
          // they are, which is what keeps the encoding intact.
          marker.sizeref = shown.sizeref * (shown.size / sizeOverride) ** 2;
        }
      }
      if (Object.keys(marker).length === 0) return trace;
      return { ...trace, marker: { ...(trace?.marker || {}), ...marker } };
    },
    [sizeOverride, opacityOverride, shown],
  );

  const isGeo = useMemo(() => hasGeoSubplot(figure), [figure]);

  const settingsControls = useMemo<React.ReactNode>(() => {
    // Nothing to restyle before the first figure lands, and a choropleth has
    // neither points nor a density layer to size.
    if (!figure) return null;
    const canSize = shown.hasPoints || shown.hasDensity;
    const touched = sizeOverride != null || opacityOverride != null || styleOverride != null;
    return (
      <Stack gap="xs">
        {/* A country map has no basemap: its outlines are the map. */}
        {!isGeo && (
          <Select
            size="xs"
            label="Basemap"
            value={styleOverride ?? shown.style}
            onChange={(v) => v && setStyleOverride(v)}
            data={MAP_STYLE_OPTIONS}
            allowDeselect={false}
          />
        )}
        {canSize && (
          <NumberInput
            size="xs"
            label={shown.hasPoints ? 'Point size' : 'Radius'}
            description={shown.sizeEncoded ? 'Largest marker; the encoding is kept' : undefined}
            value={sizeOverride ?? (shown.hasPoints ? shown.size : shown.radius)}
            onChange={(v) => setSizeOverride(Math.max(1, Number(v) || 1))}
            min={1}
            max={60}
          />
        )}
        <Stack gap={4}>
          <Text size="xs" fw={500}>
            Opacity
          </Text>
          <Slider
            size="xs"
            min={0.1}
            max={1}
            step={0.1}
            value={opacityOverride ?? shown.opacity}
            onChange={setOpacityOverride}
            marks={OPACITY_MARKS}
            mb="xs"
          />
        </Stack>
        <Button
          size="compact-xs"
          variant="subtle"
          color="gray"
          disabled={!touched}
          onClick={() => {
            setSizeOverride(null);
            setOpacityOverride(null);
            setStyleOverride(null);
          }}
        >
          Reset
        </Button>
        <Text size="xs" c="dimmed">
          Display only. Not saved with the dashboard.
        </Text>
      </Stack>
    );
  }, [figure, isGeo, shown, sizeOverride, opacityOverride, styleOverride]);

  // Keyed because the host flattens `extraActions` through
  // `React.Children.toArray`, which keys an unkeyed child by position: the
  // settings action appears only once the figure lands, and the actions in
  // front of it come and go with the selection, so a positional key would
  // remount the popover (closing it) whenever either happened.
  const settingsNode = useMemo<React.ReactNode>(
    () =>
      settingsControls ? (
        <AdvancedVizSettingsPopover key="map-settings" controls={settingsControls} />
      ) : null,
    [settingsControls],
  );

  // Two effects rather than one with a cleanup: a cleanup keyed on the node
  // would publish null between every control change, and the host re-rendering
  // without the popover would close it mid-adjustment.
  // A panel publishes none: the controls restyle one figure, and a popover that
  // changed one panel of several would be a trap.
  useEffect(() => {
    if (!isPanel) onSettingsNode?.(settingsNode);
  }, [onSettingsNode, settingsNode, isPanel]);
  useEffect(() => () => onSettingsNode?.(null), [onSettingsNode]);

  // A legend beside the map takes a column of its own, which a narrow tile (a
  // phone, a half-width tile on a small screen) cannot spare: the fit, which
  // only knows the container, then crops the outermost points. Narrow tiles
  // float it over the map the way a bare host always does.
  //
  // Not a country map: there is no fit to crop (the server frames the region)
  // and no basemap to read the legend off, and its legend (under the map) and
  // colour bar (short, beside it) are laid out by the server for that frame.
  // Floated, the bar was stretched down the whole tile, over the countries.
  const floatLegend =
    !isGeo && (bare || (boxSize !== null && boxSize.width < NARROW_MAP_PX));

  const layout = useMemo<Record<string, unknown>>(() => {
    const base: Record<string, unknown> = {
      ...((figure?.layout as Record<string, unknown>) || {}),
      autosize: true,
      margin: {
        l: 0,
        r: 0,
        b: 0,
        ...((figure?.layout?.margin as Record<string, unknown>) || {}),
        // The title is always drawn above the figure — by a bare host's own
        // header, or by this component's — so the figure gives its strip back
        // to the map instead of repeating it. This has to land AFTER the
        // server's margin: `render_map` reserves 30px and sets a Plotly title
        // whenever the component has one, which read as the name twice.
        t: 0,
      },
    };
    base.title = undefined;
    if (selectionEnabled && !base.dragmode) {
      // Respect a YAML-level ``selection_mode`` ('lasso' | 'select' | 'pan').
      // Default 'lasso' matches the Dash map component default.
      const mode =
        typeof metadata.selection_mode === 'string' ? metadata.selection_mode : 'lasso';
      base.dragmode = mode;
    }
    // Bump uirevision per refreshTick so realtime updates produce a unique
    // value and force Plotly to repaint. Filter changes don't increment
    // refreshTick, so user pan/zoom/bearing still survives those.
    base.uirevision = `tick-${refreshTick ?? 0}`;
    // Selection persistence rides on its own revision axis; left unset it
    // inherits `uirevision`, which deliberately does NOT change when a filter
    // reset empties the selection. Keying it on the selection itself makes
    // Plotly treat each incoming `selectedpoints` as the new starting point
    // rather than something to reconcile against a stashed GUI edit.
    base.selectionrevision = selectedKey || 'none';

    // Float the legend over the map instead of beside it — bare hosts and
    // narrow tiles only.
    //
    // Plotly's default vertical legend sits at x=1.02 — outside the plot area —
    // and `expandMargin` (components/legend/draw.js) turns that into a right
    // margin the map has to give up. On a dock only as wide as the filter panel
    // that ate most of the tiles. Anchoring the legend *inside* the paper takes
    // it off the margin calculation entirely: `doAutoMargin` only grows a
    // margin when a pushed edge would land outside the plot, which an inside
    // anchor never does unless the legend is wider than the whole map.
    // Top *left*, not right: Plotly parks its modebar in the top-right corner
    // of the plot area, and with a zero top margin the two land on top of each
    // other. Bottom-right belongs to the basemap credit.
    //
    // A wide grid tile is not short of width, so it keeps Plotly's own
    // placement at full size: the 10px plate is a trade a narrow tile makes and
    // a full-width map has no reason to.
    if (floatLegend) {
      const srcLegend = (figure?.layout?.legend as Record<string, unknown>) || {};
      base.legend = {
        ...srcLegend,
        x: 0,
        xanchor: 'left',
        y: 1,
        yanchor: 'top',
        bgcolor: overlayPlate.bgcolor,
        bordercolor: overlayPlate.bordercolor,
        borderwidth: 1,
        font: { size: 10, ...((srcLegend.font as Record<string, unknown>) || {}) },
        // Marker size follows the data by default, so a size-encoded map ends up
        // with legend swatches of wildly different sizes.
        itemsizing: 'constant',
      };
    }
    if (!showLegend) base.showlegend = false;

    // Same treatment for a continuous colour bar, which is what a density map
    // or a numeric `color_column` gets *instead of* a legend — the two never
    // appear together, so it can share the left edge. It goes left rather than
    // right for its own reason: tick labels are drawn on the bar's outer side,
    // and at the right edge they would fall off the paper and be clipped.
    // Plotly Express always routes map colour through `layout.coloraxis`, so
    // there is no per-trace colour bar to chase here.
    const coloraxis = figure?.layout?.coloraxis as Record<string, unknown> | undefined;
    if (coloraxis && (floatLegend || !showLegend)) {
      const cb = (coloraxis.colorbar as Record<string, unknown>) || {};
      base.coloraxis = {
        ...coloraxis,
        ...(showLegend ? {} : { showscale: false }),
        ...(floatLegend
          ? {
              colorbar: {
                ...cb,
                x: 0,
                xanchor: 'left',
                y: 0.5,
                yanchor: 'middle',
                len: 0.82,
                thickness: 10,
                outlinewidth: 0,
                bgcolor: overlayPlate.bgcolor,
                bordercolor: overlayPlate.bordercolor,
                borderwidth: 1,
                tickfont: { size: 9, ...((cb.tickfont as Record<string, unknown>) || {}) },
              },
            }
          : {}),
      };
    }

    // Everything that lives on the map subplot itself. Spread over the server's
    // own subplot object so whatever we do not touch — `center`, `zoom`, its
    // `uirevision` — survives, which is what keeps the viewer's pan and zoom
    // across a style change.
    const subplotKey = mapSubplotKey(figure?.layout as Record<string, unknown> | undefined);
    const subplot: Record<string, unknown> = {};
    if (styleOverride) subplot.style = styleOverride;
    if (appliedFit) {
      subplot.center = appliedFit.center;
      subplot.zoom = appliedFit.zoom;
      // The subplot carries its OWN `uirevision` (the server pins it to
      // "preserve") and does not inherit the one above, so without moving it
      // Plotly would treat the fit as a value to reconcile against a stashed
      // GUI edit and drop it on an already-mounted map. It changes only when
      // the fit itself does, so a refetch that lands on the same framing still
      // leaves the viewer's own pan and zoom alone.
      subplot.uirevision = appliedFit.revision;
    }
    if (Object.keys(subplot).length > 0) {
      base[subplotKey] = { ...((base[subplotKey] as Record<string, unknown>) || {}), ...subplot };
    }
    return base;
  }, [
    figure,
    selectionEnabled,
    metadata.selection_mode,
    refreshTick,
    floatLegend,
    selectedKey,
    showLegend,
    overlayPlate,
    styleOverride,
    appliedFit,
  ]);

  // Repaint the selection: dim every point the active filter excludes. Plotly
  // matches ``selectedpoints`` by position within each trace, and the server
  // puts the selectable value at ``selection_column_index`` of each point's
  // ``customdata`` — the same place ``extractScatterSelection`` reads it from
  // when the user draws the selection in the first place.
  //
  // Every trace is rebuilt into a FRESH object carrying an explicit
  // ``selectedpoints``, including when nothing is selected. That is not
  // defensive style, it is the fix for a real bug: react-plotly.js hands
  // ``props.data`` straight to ``Plotly.react`` without copying, and Plotly's
  // ``updateSelectedState`` writes the lasso result back onto ``trace._input``
  // — which *is* the object inside ``figure``, i.e. inside React state. So a
  // lassoed trace is permanently stamped with ``selectedpoints``, and handing
  // it back untouched after a reset re-asserts the selection the user just
  // cleared. ``null`` is Plotly's "no selection at all" value and turns the
  // selected/unselected styling off entirely.
  const data = useMemo<any[]>(() => {
    // Cosmetics first, selection second: the selection branch rebuilds traces
    // anyway, and running the restyle over the raw list keeps each concern
    // reading a plain trace rather than the other one's output.
    const traces = ((figure?.data as any[]) || []).map(applyDisplay);
    if (!selectionEnabled) return traces;
    const wanted = new Set(selectedValues);
    return traces.map((trace) => {
      const points =
        wanted.size === 0
          ? null
          : customdataMatches(trace?.customdata, selectionColumnIndex, wanted);
      if (!points) {
        const { unselected: _unselected, ...rest } = trace ?? {};
        return { ...rest, selectedpoints: null };
      }
      return {
        ...trace,
        selectedpoints: points,
        unselected: { marker: { opacity: UNSELECTED_OPACITY } },
      };
    });
    // `selectedKey` stands in for `selectedValues`, which is a fresh array on
    // every render; without it Plotly would be handed new trace objects each
    // time and redraw the map for nothing.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [figure, selectionEnabled, selectionColumnIndex, selectedKey, applyDisplay]);

  // ── Annotation layer: marked points (or choropleth regions) and notes, in
  // longitude / latitude. Offered on a single map subplot drawing points or
  // regions; a density layer has no mark to point at. Ids come from the
  // selection column's customdata slot on a scatter map (only there when
  // selection is on), from the locations column on a choropleth; without
  // one, points are stored as coordinates.
  const isChoropleth = metadata.map_type === 'choropleth_map';
  const mapAnnotatable = useMemo(() => {
    const traces = ((figure?.data as any[]) || []).filter((t) => {
      const type = String(t?.type || '');
      return type.startsWith('scattermap') || type.startsWith('choroplethmap');
    });
    // One subplot: the layout may declare both `map` and a legacy `mapbox`,
    // so count the subplots the traces draw on.
    const subplots = new Set(
      traces.map((t) => t?.subplot || (String(t.type).endsWith('mapbox') ? 'mapbox' : 'map')),
    );
    return traces.length > 0 && subplots.size === 1;
  }, [figure]);
  const annotationIdColumn = isChoropleth
    ? typeof metadata.locations_column === 'string'
      ? (metadata.locations_column as string)
      : undefined
    : selectionEnabled
      ? selectionColumn
      : undefined;
  const annotations = usePlotAnnotationLayer({
    componentIndex: String(metadata.index),
    enabled: mapAnnotatable && !isPanel,
    data,
    layout,
    surface: 'map',
    pointIdIndex: selectionColumnIndex,
    pointIdColumn: annotationIdColumn,
    pointIdFrom: isChoropleth ? 'location' : 'customdata',
  });
  // react-plotly reports the graph div only once `Plotly.react` resolves,
  // which on a map can wait on the basemap forever (see the attribution
  // effect above): hand it over from the DOM as well.
  const trackAnnotationGraph = annotations.trackGraph;
  useEffect(() => {
    const gd = plotRef.current?.querySelector('.js-plotly-plot');
    if (gd) trackAnnotationGraph(gd);
  }, [figure, data, trackAnnotationGraph]);

  const Shell = bare ? Box : Paper;
  // `Box` takes no Paper props; keep the bordered card for the grid path only.
  const shellProps = bare ? {} : { p: 'sm' as const, withBorder: true, radius: 'md' as const };
  // A titled map carries its description in its header, as a figure does: the
  // chrome leaves its toolbar icon out then (`titleCarriesDescription`).
  const infoDescription = titleCarriesDescription('map', metadata)
    ? String(metadata.description).trim()
    : '';

  return (
    <Shell
      {...shellProps}
      style={{
        flex: 1,
        minHeight: 0,
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
      }}
    >
      {metadata.title && !bare && infoDescription ? (
        // Title, info icon and a one-line subtitle, as a figure draws them.
        <Stack gap={2} mb="xs" className="dc-tile-head">
          <TileTitleRow
            title={metadata.title as string}
            description={infoDescription}
            badges={
              <>
                {annotations.badges}
                {groupBadge}
              </>
            }
          />
          <TileSubtitle description={infoDescription} />
        </Stack>
      ) : (
        metadata.title &&
        !bare && (
          // The title leads the row: `dc-tile-head` (see FigureRenderer).
          <Group gap="xs" mb="xs" wrap="nowrap" className="dc-tile-head">
            <Text fw={600} size="sm">
              {metadata.title}
            </Text>
            {annotations.badges}
            {groupBadge}
          </Group>
        )
      )}
      {unmatched && <UnmatchedLocations {...unmatched} bare={bare} />}
      {showInitialLoader && <ComponentSkeleton variant="block" />}
      {error && isInitialLoad && (
        <Stack style={{ flex: 1 }} justify="center" align="center">
          <Text size="sm" c="red" className="dashboard-error">Map failed: {error}</Text>
        </Stack>
      )}
      {figure && (
        <div
          ref={plotRef}
          style={{ flex: 1, minHeight: 0, position: 'relative' }}
          // A country map lays its legend out under the map, not over it: the
          // chrome styles leave it as drawn (see glass.css).
          data-geo-map={isGeo || undefined}
        >
          {holding && (
            <div style={{ position: 'absolute', inset: 0, zIndex: 2 }}>
              <ComponentSkeleton variant="block" />
            </div>
          )}
          <Plot
            data={annotations.data as any[]}
            layout={annotations.layout}
            revision={refreshTick ?? 0}
            config={{
              displaylogo: false,
              responsive: true,
              scrollZoom: true,
              // `'hover'` is Plotly's own default and the one that suits a map:
              // the toolbar sits *over* the tiles, so pinning it on costs a
              // corner of the map to buttons nobody is reaching for.
              displayModeBar: 'hover',
            }}
            style={{ width: '100%', height: '100%', visibility: holding ? 'hidden' : 'visible' }}
            useResizeHandler
            {...annotations.plotProps({
              onRelayout: handleRelayout,
              onSelected: selectionEnabled ? handlePointSelection : undefined,
              onClick: selectionEnabled ? handlePointSelection : undefined,
              onDeselect: selectionEnabled ? handleDeselect : undefined,
            })}
          />
          {annotations.toolbar}
          {(bare || !metadata.title) && (annotations.badges.length > 0 || groupBadge) && (
            <Group gap={4} style={{ position: 'absolute', bottom: 4, left: 4, zIndex: 1 }}>
              {annotations.badges}
              {groupBadge}
            </Group>
          )}
          <RefetchOverlay visible={showRefetchOverlay} />
        </div>
      )}
    </Shell>
  );
};

const LocationListText: React.FC<{ list: LocationList; testId: string }> = ({ list, testId }) => (
  <Text size="xs" data-testid={testId} style={{ wordBreak: 'break-word' }}>
    {list.values.join(', ')}
    {list.total > list.values.length ? ` and ${list.total - list.values.length} more` : ''}
  </Text>
);

/** What a country map left out: the distinct location values no country
 *  matched, so a typo or the wrong location mode shows up instead of a map
 *  that quietly has fewer countries than the data; and the countries too small
 *  to have a shape at world scale, which Plotly drops without a word. */
const UnmatchedLocations: React.FC<LeftOff & { bare: boolean }> = ({
  unmatched,
  undrawn,
  bare,
}) => {
  const total = leftOffTotal({ unmatched, undrawn });
  return (
    <Group gap={4} mb={bare ? 4 : 'xs'} className="map-unmatched-locations">
      <Popover width={280} position="bottom-start" withArrow shadow="md">
        <Popover.Target>
          <Badge
            size="sm"
            variant="light"
            color="yellow"
            style={{ cursor: 'pointer' }}
            data-testid="map-unmatched-badge"
          >
            {total} {total === 1 ? 'location' : 'locations'} not shown
          </Badge>
        </Popover.Target>
        <Popover.Dropdown>
          <Stack gap="xs">
            {unmatched && (
              <Stack gap={4}>
                <Text size="xs" fw={600}>
                  Not matched to a country
                </Text>
                <Text size="xs" c="dimmed">
                  Check the spelling, or the location mode (ISO codes or country names) in the
                  map&apos;s settings.
                </Text>
                <LocationListText list={unmatched} testId="map-unmatched-list" />
              </Stack>
            )}
            {undrawn && (
              <Stack gap={4}>
                <Text size="xs" fw={600}>
                  Too small to draw at world scale
                </Text>
                <Text size="xs" c="dimmed">
                  These countries are matched, but the world outline has no shape for them.
                </Text>
                <LocationListText list={undrawn} testId="map-undrawn-list" />
              </Stack>
            )}
          </Stack>
        </Popover.Dropdown>
      </Popover>
    </Group>
  );
};

/**
 * The map tile: whole, or one small map per group when the dashboard's Analysis
 * mode is Split.
 *
 * Mirrors what the advanced_viz dispatch does for its kinds. A Split with
 * between two and `MAX_PANELS` cells deals the map into panels (`MapSplit`);
 * anything the map cannot honour (an Overlay, too many groups, groups that do
 * not reach this dataset) draws it whole under a "not grouped" badge, so the
 * tile does not pass for one that took the groups.
 */
const MapRenderer: React.FC<MapRendererProps> = ({ groupRender, ...rest }) => {
  const { dashboardId, metadata, filters } = rest;
  const plan = useMemo(() => mapGroupPlan(groupRender, filters), [groupRender, filters]);
  // Keyed on the cells rather than the filters: the split is judged ineffective
  // by the groups, and a lasso on the whole map must not send it round again.
  const panelKey = plan.kind === 'split' ? JSON.stringify(plan.panels) : null;
  const [ineffectiveKey, setIneffectiveKey] = useState<string | null>(null);
  const onIneffective = useCallback(() => setIneffectiveKey(panelKey), [panelKey]);

  const badgeReason: MapGroupBadgeReason | null =
    plan.kind === 'split'
      ? panelKey !== null && ineffectiveKey === panelKey
        ? 'ineffective'
        : null
      : plan.badge;
  const groupBadge = badgeReason ? (
    <GroupStatusBadge
      key="map-group-badge"
      label="not grouped"
      colored={false}
      reasons={mapGroupBadgeReasons(badgeReason)}
    />
  ) : null;

  if (plan.kind === 'split' && badgeReason == null) {
    return (
      <MapSplit
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        panels={plan.panels}
        refreshTick={rest.refreshTick}
        bare={Boolean(rest.presentation?.bare)}
        onIneffective={onIneffective}
        renderPanel={(panelFilters, shared) => (
          <MapPanelRenderer
            key={shared.key}
            dashboardId={dashboardId}
            metadata={metadata}
            filters={panelFilters}
            refreshTick={rest.refreshTick}
            presentation={{ ...rest.presentation, bare: true }}
            shared={shared}
          />
        )}
      />
    );
  }
  return <MapPanelRenderer {...rest} groupBadge={groupBadge} />;
};

/** Opacity applied to points outside the selection. Matches Plotly's own
 *  default dimming closely enough to read as "these are filtered out". */
const UNSELECTED_OPACITY = 0.2;

/** Basemaps offered on the fly: the same three the map builder offers
 *  (MAP_STYLES in depictio/models/components/constants.py). Deliberately not a
 *  wider list: a viewer should not be able to reach a style the author could
 *  not have chosen, and the rest of Plotly's MapLibre styles need a MapTiler
 *  token this deployment does not carry. */
const MAP_STYLE_OPTIONS = [
  { value: 'open-street-map', label: 'OpenStreetMap' },
  { value: 'carto-positron', label: 'Carto Light' },
  { value: 'carto-darkmatter', label: 'Carto Dark' },
];

/** Same marks the map builder puts on its opacity slider. */
const OPACITY_MARKS = [
  { value: 0.2, label: '0.2' },
  { value: 0.5, label: '0.5' },
  { value: 0.8, label: '0.8' },
  { value: 1.0, label: '1.0' },
];

/** `size_max` default in depictio/api/v1/services/map/render.py. */
const DEFAULT_SIZE_MAX = 15;
/** Plotly Express' own density radius, used when the component authors none. */
const DEFAULT_DENSITY_RADIUS = 30;

/** Narrow an untyped figure / metadata field to a finite number. */
function numberOr<T>(value: unknown, fallback: T): number | T {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}


/**
 * Positions within a trace whose ``customdata`` value is in ``wanted``.
 *
 * Returns ``null`` for a trace that carries no per-point customdata (a density
 * layer, say). The caller turns that into ``selectedpoints: null`` — "this
 * trace has no selection" — rather than an empty array, which Plotly reads as
 * "nothing here is selected" and dims the whole layer. Those are also exactly
 * the traces that used to stay dimmed forever: Plotly stamps
 * ``selectedpoints`` onto every trace a lasso searched, customdata or not.
 */
function customdataMatches(
  customdata: unknown,
  columnIndex: number,
  wanted: Set<string>,
): number[] | null {
  if (!Array.isArray(customdata)) return null;
  const points: number[] = [];
  customdata.forEach((row, i) => {
    if (row == null || typeof row !== 'object') return;
    const raw = (row as Record<number, unknown>)[columnIndex];
    if (raw != null && wanted.has(String(raw))) points.push(i);
  });
  return points;
}

export default MapRenderer;

/** A basemap's name: the style string, or the name an inlined style document
 *  was resolved from (a static bundle inlines Carto's style.json and records
 *  the name under `metadata['depictio:style']`). */
function styleName(style: unknown): string | null {
  if (typeof style === 'string') return style;
  if (style !== null && typeof style === 'object') {
    const name = ((style as { metadata?: Record<string, unknown> }).metadata ?? {})['depictio:style'];
    return typeof name === 'string' ? name : null;
  }
  return null;
}
