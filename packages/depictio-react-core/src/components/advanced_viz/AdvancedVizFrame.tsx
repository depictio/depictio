import React, {
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { Alert, Badge, Group, Paper, Stack, Text, Tooltip } from '@mantine/core';

import ErrorBoundary from '../ErrorBoundary';
import ComponentSkeleton from '../ComponentSkeleton';
import { GroupStatusBadgeContext } from '../GroupStatusBadge';
import { ComponentIndexContext, useReportLoadStatus } from '../DashboardLoadingProvider';
import { GRID_ROW_GAP_PX, GRID_ROW_PX, publishContentDemand, useAutofitScope } from '../autofit';
import {
  AdvancedVizExtrasContext,
  SplitRowsContext,
  type AdvancedVizExtrasPayload,
  type TierAnnotation,
} from './AdvancedVizExtras';
import { useAdvancedVizCaption, useAdvancedVizShowcase } from './advancedVizShowcase';
import { CARD_FRAME } from '../cardFrame';
import FigureHeader from '../FigureHeader';
import { useDensity } from '../density';
import ComponentInfo, { TileSubtitle, TileTitleRow } from '../chrome/ComponentInfo';
import { ControlsDockContext, ControlsLeadContext, resolveDock } from './controlsDock';
import DockedControls from './DockedControls';
import VizKindBadge from './VizKindBadge';
import './controlsDock.css';
import {
  ControlsPlacementPicker,
  InlineControlsRail,
  InlineControlsStrip,
  RAIL_WIDTH_PX,
  inlineLayoutFor,
  selectionEcho,
  useControlsPlacement,
  useRegionEcho,
} from './AdvancedVizInlineControls';
import { frameTiers } from './frameTiers';
import type { OpenLocusReader } from '../jbrowse/locusForAction';
import { usePlotSlotResize } from './plotSlotResize';
import { categoricalPalette, semanticColor } from '../../palettes';
import { DIRECTION_COLORS } from '../../palettes.generated';

/**
 * Server-side downsampling state, mirroring the scatter-figure reduction badge
 * + Load-All toggle. When `sampled` (or `full`) is set, the frame shows an
 * "N / M pts" badge and publishes a Load-All ActionIcon into the chrome row.
 */
export interface AdvancedVizReduction {
  /** Rows currently shown (post-sampling). */
  displayed: number;
  /** Rows before sampling. */
  total: number;
  /** Server randomly downsampled the returned frame. */
  sampled: boolean;
  /** Full frame currently loaded (Load-All engaged). */
  full: boolean;
  /** A full-load refetch is in flight. */
  loading: boolean;
  /** Flip between the sampled and full views. */
  onToggle: () => void;
}

interface AdvancedVizFrameProps {
  /** Inner content (the viz itself). */
  children: React.ReactNode;
  /** Title rendered at the top of the bordered container. */
  title?: string;
  /** Optional sub-title shown below the title (dim, smaller). */
  subtitle?: string;
  /**
   * Tier-2 controls (sliders / dropdowns / toggles). Where they are drawn is
   * the tile's controls placement (`controls_placement` in the config, see
   * controlsPlacement.ts): in the tile's own strip or rail when pinned there,
   * otherwise docked beside or above the plot where the tile allows, or
   * floating over it (see controlsDock.ts), else behind the Settings
   * ActionIcon in ComponentChrome's hover-revealed action row. Every surface
   * reads the payload published via AdvancedVizExtrasContext, which also feeds
   * the inspector.
   */
  controls?: React.ReactNode;
  /**
   * The encoding tier: the controls that decide *what* is plotted (axes,
   * colour-by, normalise, rank, view switch, gene picker, run button), as
   * opposed to the cosmetic tier in `controls` (opacity, point size, labels).
   *
   * Pass a fragment of individual compact controls, not a pre-arranged Stack:
   * the frame lays the same node out as a strip under the title (`header`), as
   * a column in the rail (`rail`), as the first rows of a docked panel, or
   * hands it to the settings popover ahead of the cosmetic tier (`popover`,
   * the default). Sizes are the renderer's to set, `size="xs"` and an explicit
   * `w`, since Mantine sizes cannot cascade from a wrapper.
   */
  primaryControls?: React.ReactNode;
  /**
   * How many grid rows this tile's content actually needs, published to the
   * autofit channel so a viz with three bars stops occupying five rows. The
   * frame adds the inline controls area's own height when it draws one below
   * the plot.
   */
  contentDemand?: { rows: number };
  /**
   * What this tile is currently showing, as one dim line under the title
   * (`412 / 5,000 rows`, `chr7:55,000,000-56,000,000`, `A (412) vs B (388)`).
   * Renderers that know better than the frame set it; otherwise the frame
   * derives it from `reduction` and from any region filter that reached the
   * tile.
   */
  echo?: string;
  /** Loading state for initial fetch. */
  loading?: boolean;
  /** Error to display in place of children. */
  error?: string | null;
  /** Empty-state message when data fetched but row_count === 0. */
  emptyMessage?: string;
  /** Nothing to draw, for a renderer that draws its own empty state rather
   *  than passing `emptyMessage` (the complex heatmap's server figure). */
  empty?: boolean;
  /**
   * Optional column-oriented row data. Published via the same context so a
   * "Show data" ActionIcon appears in the chrome row with a 50-row preview
   * Popover.
   */
  dataRows?: Record<string, unknown[]>;
  /** Column ordering for the data popover. */
  dataColumns?: string[];
  /**
   * The column of `dataRows` that identifies a drawn point (the volcano's
   * feature id). Set by a tile whose plot and table share a highlight (see
   * `highlight/`): the data views then tick the rows of the highlighted points
   * and report ticked rows back to the plot.
   */
  highlightColumn?: string;
  /** The tile takes part in zoom sync: its row offers the switch. */
  zoomSync?: boolean;
  /** A genomic tile says where it is looking, for the "Open in genome
   *  browser" action (see `AdvancedVizExtrasPayload.openLocus`). */
  openLocus?: OpenLocusReader;
  /**
   * Threshold-aware per-row annotation aligned with `dataRows` (volcano UP/DN/NS,
   * manhattan HIT/MISS, etc.). When set, the data popover prepends a `__tier`
   * column, sorts selected rows to the top, and tints them.
   */
  tierAnnotation?: TierAnnotation;
  /**
   * Tier-level counts rendered as small Badges under the title (e.g.
   * `{ UP: 12, DN: 7, NS: 481 }` for volcano). Order is preserved from the
   * dict's iteration order, so renderers should pass an ordered object.
   */
  counts?: Record<string, number>;
  /**
   * Server-side downsampling state. When present and reduced/full, the frame
   * renders an "N / M pts" badge and a Load-All toggle in the chrome row,
   * matching the scatter-figure UX.
   */
  reduction?: AdvancedVizReduction;
  /**
   * The rows behind this viz were sampled even though it aggregates them, so
   * the values on screen are estimates rather than totals. Set from the
   * server's `sampling.degraded` — see `advanced_viz_no_sample_max_rows`. The
   * frame renders a warning badge; it is deliberately separate from
   * `reduction`, since the renderers that most need to say this are the ones
   * with no Load-All toggle to hang it off.
   */
  estimated?: boolean;
  /** Extra header badges, e.g. the annotation layer's "N/M points found". */
  badges?: React.ReactNode[];
}

/** Subtle Mantine theme colour for each canonical tier name (no hardcoded
 *  literals — respects `feedback_mantine_defaults_no_custom_colors`).
 *
 *  ``BELOW`` is orange (not gray) so that when a renderer flips the
 *  highlight to the below-threshold population, its chip and table tint
 *  actually pop. Renderers that don't want this can pin a different colour
 *  via ``selectedOrder`` semantics — chips outside ``selectedOrder`` always
 *  fall back to gray regardless of their natural colour.
 *
 *  Exported so per-viz renderers (e.g. ManhattanRenderer) can paint their
 *  Plotly markers with the same Mantine palette names — the chip, table
 *  tint, and dot colours all stay in sync without each renderer
 *  reinventing the mapping. */
/** A tier's colour from the shared palette: a direction keeps its red and
 *  blue, a hit the palette's teal against an orange "below", the rest grey.
 *  Mantine's own pink/blue/teal read as one more data colour beside it. */
export function tierColour(tier: string, scheme: 'light' | 'dark' = 'light'): string {
  const slots = categoricalPalette(null, scheme);
  switch (tier) {
    case 'UP':
      return DIRECTION_COLORS.up[scheme];
    case 'DN':
      return DIRECTION_COLORS.down[scheme];
    case 'HIT':
    case 'ABOVE':
      return slots[2];
    case 'BELOW':
      return slots[1];
    default:
      return semanticColor('other', scheme);
  }
}

/** Light-scheme tier colours, for the count chips (Mantine shades them). */
export const TIER_COLORS: Record<string, string> = Object.fromEntries(
  ['UP', 'DN', 'HIT', 'ABOVE', 'BELOW', 'NS', 'MISS'].map((t) => [t, tierColour(t)]),
);

/** "10,000 / 5,000,000 pts" on a chart that sums its rows reads as a display
 *  cap. It isn't: the values themselves are off by the sampling stride, and
 *  that has to be said outright. */
const EstimatedBadge: React.FC = () => (
  <Tooltip
    label="This chart derives its values from the rows it receives, and the collection was too large to send whole — what is shown is an estimate."
    multiline
    w={260}
    withArrow
  >
    <Badge variant="light" color="orange" size="xs" radius="sm">
      estimated
    </Badge>
  </Tooltip>
);

/** The height of the element behind `ref`, 0 while there is none. Measured
 *  again when it resizes and when `remeasureOn` changes (the element may have
 *  come or gone). Rounded, and held within 2 px, so reflow churn does not
 *  re-render the frame. */
function useMeasuredHeight(ref: React.RefObject<HTMLElement | null>, remeasureOn: unknown): number {
  const [height, setHeight] = useState(0);
  useEffect(() => {
    const node = ref.current;
    if (!node || typeof ResizeObserver === 'undefined') {
      setHeight(0);
      return;
    }
    const measureHeight = () =>
      setHeight((prev) => {
        const next = Math.round(node.getBoundingClientRect().height);
        return Math.abs(prev - next) < 2 ? prev : next;
      });
    measureHeight();
    const observer = new ResizeObserver(measureHeight);
    observer.observe(node);
    return () => observer.disconnect();
  }, [ref, remeasureOn]);
  return height;
}

/**
 * Shared wrapper for advanced-viz renderers.
 *
 * Renders a bordered Mantine Paper with the viz title + subtitle at the top
 * and the viz body below. The Settings + Show-data ActionIcons live in the
 * chrome action row (ComponentChrome's `extraActions`) — the frame just
 * publishes their content via context so they get the same styling and
 * hover behaviour as the standard chrome icons.
 */
const AdvancedVizFrame: React.FC<AdvancedVizFrameProps> = ({
  children,
  title,
  subtitle,
  controls,
  primaryControls,
  contentDemand,
  echo,
  loading,
  error,
  emptyMessage,
  empty,
  dataRows,
  dataColumns,
  highlightColumn,
  zoomSync = false,
  openLocus,
  tierAnnotation,
  counts,
  reduction,
  estimated,
  badges,
}) => {
  const publish = useContext(AdvancedVizExtrasContext);
  // A linked view or a docked column asks for a one-line header (`density.ts`).
  const compact = useDensity() === 'compact';
  const dock = useContext(ControlsDockContext);
  // A view switch a router put ahead of this renderer's controls (see
  // VolcanoViews). It decides what is plotted, so it heads the encoding tier
  // wherever that tier is drawn; docked it sits above the fold.
  const lead = useContext(ControlsLeadContext);
  // "not grouped", when the dispatch found the analysis groups cannot reach
  // this component. Null otherwise, and with no provider.
  const groupBadge = useContext(GroupStatusBadgeContext);

  // Report this panel's load status to the dashboard registry (drives the
  // header progress bar). Index arrives via context from AdvancedVizDispatch so
  // we don't thread it through all ~20 per-viz renderers. No-ops with no
  // provider (catalog preview / editor).
  const componentIndex = useContext(ComponentIndexContext);
  useReportLoadStatus(
    componentIndex ?? '',
    componentIndex ? (loading ? 'loading' : error ? 'error' : 'ready') : null,
  );

  // Only surface the reduction affordances once the frame is actually reduced
  // (or fully loaded) — an unsampled small frame has nothing to expand.
  const showReduction = Boolean(reduction && (reduction.sampled || reduction.full));

  // Depend on `reduction`'s *primitive* fields, not the object identity. Several
  // renderers build `reduction={{ …, onToggle: () => … }}` inline, i.e. a fresh
  // object with a fresh callback every render; depending on the object would
  // recompute `extras` every render, re-fire the publish effect below, and —
  // because `publish` setStates in ComponentRenderer, which re-renders this
  // subtree — loop until React aborts with "Maximum update depth exceeded".
  // Reading the primitives keeps `extras` stable across renders that didn't
  // change anything, and the ref lets the Load-All toggle call the latest
  // `onToggle` without its identity churn invalidating the memo.
  const redPresent = Boolean(reduction);
  const redFull = reduction?.full ?? false;
  const redLoading = reduction?.loading ?? false;
  const redDisplayed = reduction?.displayed ?? 0;
  const redTotal = reduction?.total ?? 0;
  const onToggleRef = useRef(reduction?.onToggle);
  onToggleRef.current = reduction?.onToggle;
  const stableToggle = useCallback(() => onToggleRef.current?.(), []);
  // Same for `openLocus`: renderers hand a callback closed over their refs, a
  // fresh function per render, and only whether there is one belongs in the
  // payload's identity.
  const hasOpenLocus = Boolean(openLocus);
  const openLocusRef = useRef(openLocus);
  openLocusRef.current = openLocus;
  const stableOpenLocus = useCallback(() => openLocusRef.current?.() ?? null, []);

  // Where this tile's controls are drawn. Resolved once by the dispatch (which
  // holds the config and the dashboard default) and read here and there, so
  // the strip and the popover cannot disagree about which tier lives where.
  const placementState = useControlsPlacement();
  const { placement } = placementState;
  const regionEcho = useRegionEcho();

  const encoding = useMemo(
    () =>
      lead && primaryControls ? (
        <>
          {lead}
          {primaryControls}
        </>
      ) : (primaryControls ?? lead ?? null),
    [lead, primaryControls],
  );

  // A renderer with only a cosmetic tier still gets a strip under `header`:
  // its controls are promoted, which also leaves the popover empty.
  const tiers = useMemo(
    () => frameTiers(placement, encoding, controls),
    [placement, encoding, controls],
  );
  const stripControls = tiers.primary;
  const cosmeticControls = tiers.cosmetic;

  // The tile's share of its grid row, which decides where the controls dock.
  // Measured rather than read from the layout: a responsive grid puts every
  // tile on its own row on a phone, and a fullscreen tile spans the screen.
  const frameRef = useRef<HTMLDivElement | null>(null);
  const [measure, setMeasure] = useState<{ rowShare: number | null; width: number }>({
    rowShare: null,
    width: 0,
  });
  useLayoutEffect(() => {
    const el = frameRef.current;
    if (!el) return;
    const tile = el.closest('.react-grid-item') as HTMLElement | null;
    const grid = (tile?.parentElement?.closest('.react-grid-layout') ?? null) as HTMLElement | null;
    const update = () => {
      const width = Math.round((tile ?? el).getBoundingClientRect().width);
      const gridW = grid?.getBoundingClientRect().width ?? 0;
      const rowShare = tile && gridW > 0 ? Math.round((width / gridW) * 100) / 100 : null;
      setMeasure((m) => (m.width === width && m.rowShare === rowShare ? m : { rowShare, width }));
    };
    update();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(update);
    ro.observe(tile ?? el);
    if (grid) ro.observe(grid);
    return () => ro.disconnect();
  }, []);
  const showcase = useAdvancedVizShowcase();

  // Docking is what `popover` placement does on a tile with room for it: a
  // tile pinned to its strip or rail already draws its controls in place.
  // Both tiers dock, the encoding one first; the view switch heads the panel
  // and is never folded under "More options". The panel lays them out itself:
  // a column beside the plot, one compact line above it.
  const docking = useMemo(
    () =>
      primaryControls || controls ? (
        <>
          {primaryControls}
          {controls}
        </>
      ) : null,
    [primaryControls, controls],
  );
  const dockSide =
    placement === 'popover' && (docking || lead)
      ? resolveDock(dock?.placement, { ...measure, showcase: Boolean(showcase) })
      : null;
  const docked = dockSide != null;
  const dockOpen = docked && !dock?.collapsed;

  // Publish what this renderer has, not how to draw it. AdvancedVizDispatch
  // turns the payload back into the popovers; the inspector turns the same
  // fields into docked tabs. Publishing finished popovers, as this once did,
  // left the inspector with nothing it could re-present.
  const extras = useMemo<AdvancedVizExtrasPayload | null>(() => {
    const payload: AdvancedVizExtrasPayload = {};
    if (cosmeticControls) payload.controls = cosmeticControls;
    if (stripControls) payload.primaryControls = stripControls;
    if (docked) payload.docked = true;
    if (zoomSync) payload.zoomSync = true;
    if (hasOpenLocus) payload.openLocus = stableOpenLocus;
    if (!loading && !error && (empty || emptyMessage)) payload.empty = true;
    if (dataRows) {
      payload.data = { rows: dataRows, columns: dataColumns, tierAnnotation };
      if (highlightColumn) payload.highlightColumn = highlightColumn;
    }
    if (redPresent && showReduction) {
      payload.reduction = {
        reduced: !redFull,
        full: redFull,
        loading: redLoading,
        toggle: stableToggle,
        noun: 'points',
      };
    }
    return Object.keys(payload).length ? payload : null;
  }, [
    cosmeticControls,
    stripControls,
    docked,
    zoomSync,
    hasOpenLocus,
    stableOpenLocus,
    loading,
    error,
    empty,
    emptyMessage,
    dataRows,
    dataColumns,
    highlightColumn,
    tierAnnotation,
    redPresent,
    redFull,
    redLoading,
    stableToggle,
    showReduction,
  ]);

  useEffect(() => {
    if (!publish) return;
    publish(extras);
    return () => publish(null);
  }, [publish, extras]);

  // The rail moves beside the plot only on a tile wide enough for both. Width
  // rather than the grid's `w`: the frame never sees the layout item, and a
  // dashboard renders at several breakpoints anyway.
  const [frameWidth, setFrameWidth] = useState<number | null>(null);
  useEffect(() => {
    const node = frameRef.current;
    if (!node || typeof ResizeObserver === 'undefined') return;
    const measureWidth = () =>
      setFrameWidth((prev) => {
        const next = node.clientWidth;
        // Sub-pixel churn would re-render the whole subtree on every reflow.
        return prev !== null && Math.abs(prev - next) < 1 ? prev : next;
      });
    measureWidth();
    const observer = new ResizeObserver(measureWidth);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  const hasInlineControls = Boolean(stripControls || cosmeticControls);
  const inlineLayout = inlineLayoutFor(placement, frameWidth, hasInlineControls);

  // An inline area under the plot is content the tile has to make room for:
  // without this, turning the strip on squeezes the figure instead of growing
  // the tile. A side rail takes width, not height, so it adds nothing.
  const inlineRef = useRef<HTMLDivElement | null>(null);
  const inlineHeight = useMeasuredHeight(inlineRef, inlineLayout);

  // The caption under the plot takes height the content demand does not
  // count, so it is measured and added like the strip.
  const caption = useAdvancedVizCaption();
  const captionRef = useRef<HTMLDivElement | null>(null);
  const captionHeight = useMeasuredHeight(captionRef, caption);

  // The strip, the rail, the dock and the badge rows all take room from the
  // plot slot without the window moving, which is the only resize Plotly
  // listens to.
  const plotSlotRef = useRef<HTMLDivElement | null>(null);
  usePlotSlotResize(plotSlotRef);

  // Published under the tile's autofit scope, so a copy drawn in the Guide
  // never resizes the tile on the canvas.
  const autofitScope = useAutofitScope();
  const splitRows = useContext(SplitRowsContext);
  const demandRows = contentDemand?.rows;
  useEffect(() => {
    if (!componentIndex || demandRows === undefined) return;
    const stacked = inlineLayout === 'header' || inlineLayout === 'rail-below';
    const stackedHeight = (stacked ? inlineHeight : 0) + captionHeight;
    const extraRows =
      stackedHeight > 0 ? Math.ceil(stackedHeight / (GRID_ROW_PX + GRID_ROW_GAP_PX)) : 0;
    publishContentDemand(autofitScope + String(componentIndex), {
      rows: (demandRows + extraRows) * splitRows,
    });
  }, [
    autofitScope,
    componentIndex,
    demandRows,
    inlineLayout,
    inlineHeight,
    captionHeight,
    splitRows,
  ]);

  // One dim line saying what is on screen. Derived from the reduction the
  // renderer already publishes unless it passed something better.
  // The rows the renderer handed the data popover, as the count to echo when
  // nothing was sampled, which is most tiles, most of the time.
  const dataRowCount = dataRows ? (Object.values(dataRows)[0]?.length ?? 0) : 0;
  // A landing tile (`minimal`) reads like the figures beside it, which print
  // no row count: it keeps a sample or a region, never the full count.
  const isShowcase = Boolean(showcase);
  const echoText = useMemo(() => {
    const sampled = !redFull && redDisplayed < redTotal;
    return selectionEcho({
      echo,
      reduction:
        redPresent && (sampled || !isShowcase)
          ? { displayed: redDisplayed, total: redTotal, full: redFull }
          : null,
      rows: isShowcase ? null : dataRowCount,
      region: regionEcho,
    });
  }, [echo, redPresent, redDisplayed, redTotal, redFull, dataRowCount, regionEcho, isShowcase]);

  // Tier counts (volcano UP/DN/NS, …). When ``tierAnnotation.selectedOrder``
  // is provided, that's the source of truth for which tier is "highlighted" —
  // chips for selected tiers get the canonical hit colour, the rest dim to
  // gray. This keeps the chips, plot markers, and data table consistent when
  // the user flips highlight above/below. Without selectedOrder (no threshold
  // set), fall back to the per-tier palette.
  const countBadges =
    counts && Object.keys(counts).length > 0 ? (
      <Group gap={4} wrap="nowrap" mt={2}>
        {Object.entries(counts).map(([label, n]) => {
          const selected = tierAnnotation?.selectedOrder;
          const respectSelection = Array.isArray(selected) && selected.length > 0;
          const isSelected = respectSelection ? selected.includes(label) : true;
          const color = respectSelection
            ? isSelected
              ? TIER_COLORS[label] ?? tierColour('HIT')
              : 'gray'
            : TIER_COLORS[label] ?? tierColour('NS');
          return (
            <Badge
              key={label}
              size="xs"
              radius="sm"
              variant={isSelected ? 'light' : 'outline'}
              color={color}
            >
              {label}: {n.toLocaleString()}
            </Badge>
          );
        })}
      </Group>
    ) : null;
  const reductionBadge =
    reduction && showReduction ? (
      <Badge variant="light" color="gray" size="xs" radius="sm">
        {reduction.full
          ? `${reduction.displayed.toLocaleString()} pts (all)`
          : `${reduction.displayed.toLocaleString()} / ${reduction.total.toLocaleString()} pts`}
      </Badge>
    ) : null;
  const extraBadges = badges && badges.length > 0 ? badges : null;
  const echoLine = echoText ? (
    <Text size="xs" c="dimmed" lineClamp={1} data-testid="advanced-viz-echo">
      {echoText}
    </Text>
  ) : null;
  const strip =
    inlineLayout === 'header' ? (
      <div ref={inlineRef} style={{ marginTop: 4 }}>
        <InlineControlsStrip>{stripControls}</InlineControlsStrip>
      </div>
    ) : null;

  // `minimal`: the landing-page tile. The header is the figures' own (badge,
  // title, subtitle inline, the tab it summarises), the frame the metric
  // cards'. The status chips sit at the end of the header line, as on a figure;
  // tier counts keep their own line under it.
  const statusBadges =
    reductionBadge || estimated || groupBadge || extraBadges ? (
      <>
        {reductionBadge}
        {estimated ? <EstimatedBadge /> : null}
        {groupBadge}
        {extraBadges}
      </>
    ) : null;

  const header = showcase ? (
    showcase.icon ||
    title ||
    showcase.subtitle ||
    showcase.source ||
    statusBadges ||
    countBadges ||
    echoLine ||
    strip ? (
      <>
        <FigureHeader
          title={title}
          subtitle={showcase.subtitle}
          icon={showcase.icon || undefined}
          iconColor={showcase.iconColor || undefined}
          source={showcase.source}
          badges={statusBadges ?? undefined}
        />
        {echoLine || countBadges || strip ? (
          <Stack gap={2} mb={6}>
            {echoLine}
            {countBadges}
            {strip}
          </Stack>
        ) : null}
      </>
    ) : null
  ) : compact ? (
    // One line: title, the visualization's type, what is on screen, the
    // status chips. The subtitle moves to the title's info popover, the tier counts
    // and the inline controls keep their own lines under it.
    <Stack gap={2} mb={4}>
      <Group gap={6} wrap="nowrap" style={{ minWidth: 0 }} pr={28}>
        {title ? (
          <Text fw={600} size="sm" truncate style={{ flex: '0 1 auto', minWidth: 0 }}>
            {title}
          </Text>
        ) : null}
        {title && subtitle ? (
          <ComponentInfo description={subtitle} title={title} trigger="title" always />
        ) : null}
        <VizKindBadge />
        {echoText ? (
          <Text
            size="xs"
            c="dimmed"
            truncate
            style={{ flex: '1 1 0', minWidth: 0 }}
            data-testid="advanced-viz-echo"
          >
            {echoText}
          </Text>
        ) : null}
        {statusBadges}
      </Group>
      {countBadges}
      {strip}
    </Stack>
  ) : title ||
    subtitle ||
    echoLine ||
    strip ||
    countBadges ||
    reductionBadge ||
    estimated ||
    groupBadge ||
    extraBadges ? (
    // `dc-tile-head` while a text line leads the stack (see FigureRenderer).
    <Stack gap={2} mb="xs" className={title || subtitle || echoLine ? 'dc-tile-head' : undefined}>
      {title ? (
        <TileTitleRow title={title} description={subtitle ?? ''} />
      ) : null}
      {subtitle ? <TileSubtitle description={subtitle} /> : null}
      {echoLine}
      {countBadges}
      {reductionBadge ? (
        <Group gap={4} wrap="nowrap" mt={2}>
          {reductionBadge}
        </Group>
      ) : null}
      {estimated ? (
        <Group gap={4} wrap="nowrap" mt={2}>
          <EstimatedBadge />
        </Group>
      ) : null}
      {groupBadge ? (
        <Group gap={4} wrap="nowrap" mt={2}>
          {groupBadge}
        </Group>
      ) : null}
      {extraBadges ? (
        <Group gap={4} wrap="wrap" mt={2} style={{ rowGap: 2 }}>
          {extraBadges}
        </Group>
      ) : null}
      {strip}
    </Stack>
  ) : null;

  // Once the plot has drawn, a refetch keeps it mounted under the skeleton
  // instead of swapping it out. Unmounting purges Plotly, and a purged GL plot
  // leaves its WebGL contexts alive until GC, so every filter change on a busy
  // tab used to churn contexts until Chrome evicted a live plot's (a blank
  // UMAP after creating a group). It also removes the flash between renders.
  const hasDrawnRef = useRef(false);
  if (!loading && !error && !emptyMessage) hasDrawnRef.current = true;
  const skeleton = (
    <div style={{ position: 'absolute', inset: 0, display: 'flex', zIndex: 1 }}>
      <ComponentSkeleton variant="block" />
    </div>
  );
  // One shape for the drawn plot, loading or not: `children` always sits at
  // index 0 of the same fragment and only the skeleton after it comes and goes.
  // The loaded state used to render `children` bare. A renderer whose children
  // are a fragment then had a fragment at index 0 while loading and its first
  // element (the plot div) once loaded, so every filter change remounted the
  // plot: a new graph div and a full first draw, twice.
  const drawn = (
    <>
      {children}
      {loading ? skeleton : null}
    </>
  );
  const body = loading ? (
    hasDrawnRef.current ? (
      drawn
    ) : (
      skeleton
    )
  ) : error ? (
    <Alert color="red" title="Failed to render" variant="light">
      <Text size="xs">{error}</Text>
    </Alert>
  ) : emptyMessage ? (
    <div
      data-testid="advanced-viz-empty"
      style={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        height: '100%',
        color: 'var(--mantine-color-dimmed)',
        fontSize: '0.85rem',
      }}
    >
      {emptyMessage}
    </div>
  ) : (
    drawn
  );

  const rail = inlineLayout === 'rail-side' || inlineLayout === 'rail-below';
  const sideBySide = inlineLayout === 'rail-side' || dockSide === 'right';

  return (
    <ErrorBoundary>
      <Paper
        ref={frameRef}
        p={compact ? 'xs' : showcase ? 'md' : 'sm'}
        withBorder={!showcase}
        radius="md"
        style={{
          flex: 1,
          minHeight: 0,
          height: '100%',
          display: 'flex',
          flexDirection: 'column',
          ...(showcase ? CARD_FRAME : { borderWidth: 1.5 }),
        }}
      >
        {header}
        <div
          style={{
            flex: '1 1 auto',
            minHeight: 0,
            display: 'flex',
            flexDirection: sideBySide ? 'row' : 'column',
            gap: dockSide === 'right' ? 10 : rail ? 8 : 0,
          }}
        >
          {dockOpen && dockSide === 'top' ? (
            <DockedControls
              controls={docking}
              lead={lead}
              side="top"
              headerAction={<ControlsPlacementPicker state={placementState} />}
            />
          ) : null}
          <div
            ref={plotSlotRef}
            style={{ flex: '1 1 auto', minHeight: 0, minWidth: 0, position: 'relative' }}
          >
            {body}
          </div>
          {dockOpen && dockSide === 'right' ? (
            <DockedControls
              controls={docking}
              lead={lead}
              side="right"
              headerAction={<ControlsPlacementPicker state={placementState} />}
            />
          ) : null}
          {rail ? (
            <div
              ref={inlineLayout === 'rail-below' ? inlineRef : undefined}
              style={
                inlineLayout === 'rail-side'
                  ? { flex: `0 0 ${RAIL_WIDTH_PX}px`, minHeight: 0, display: 'flex' }
                  : { flex: '0 0 auto' }
              }
            >
              <InlineControlsRail layout={inlineLayout}>
                {stripControls}
                {cosmeticControls}
              </InlineControlsRail>
            </div>
          ) : null}
        </div>
        {caption ? (
          // How to read the plot, under it, as on a figure.
          <div ref={captionRef} style={{ flex: 'none' }}>
            <Text
              size="xs"
              c="dimmed"
              mt={6}
              style={{ lineHeight: 1.45, whiteSpace: 'pre-line' }}
              data-testid="advanced-viz-caption"
            >
              {caption}
            </Text>
          </div>
        ) : null}
      </Paper>
    </ErrorBoundary>
  );
};

export default AdvancedVizFrame;
