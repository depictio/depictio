import React, { lazy, Suspense, useContext, useMemo, useRef } from 'react';
import { ActionIcon, Tooltip, useMantineColorScheme, useMantineTheme } from '@mantine/core';
import { Icon } from '@iconify/react';
import { DepictioCard } from 'depictio-components';
import type { GridApi } from 'ag-grid-community';

import { FigureStyleRequest, InteractiveFilter, StoredMetadata } from '../api';
import { useAutofitHeight } from './autofit';
import { compactKeepsStrip, resolveCardVariant, stripIsMinimal } from './cardVariant';
import ImageRenderer from './ImageRenderer';
import TextRenderer from './TextRenderer';
import { useTabLinkResolver } from './tabLinks';
import type { TabLinkTarget } from './tabLinks';
import HighlightBlock from './HighlightBlock';
import { describeAggregation } from './card/describe';
import LazyMount, { CellPlaceholder } from './LazyMount';
import MultiSelectRenderer from './interactive/MultiSelectRenderer';
import RangeSliderRenderer from './interactive/RangeSliderRenderer';
import SliderRenderer from './interactive/SliderRenderer';
import DatePickerRenderer from './interactive/DatePickerRenderer';
import CheckboxSwitchRenderer from './interactive/CheckboxSwitchRenderer';
import SegmentedControlRenderer from './interactive/SegmentedControlRenderer';
import TextInputRenderer from './interactive/TextInputRenderer';
import TimelineRenderer from './interactive/TimelineRenderer';
import GroupCompareStrip, { type GroupComparePayload } from './card/GroupCompareStrip';
import SecondaryMetrics, {
  NUMERIC_LAYOUTS,
  breakdownHasShares,
  type SecondaryLayout,
} from './card/SecondaryMetrics';
import { cardNumberFormat, explicitCardFormat, formatNumber } from './card/metrics/format';
import { wrapWithChrome } from './chrome';
import { ChromeSourceProvider } from './chrome/ExportContext';
import { resolveFigureStyle } from './figureStyle';
import LoadAllButton, { LoadAllState } from './chrome/LoadAllButton';
import { TILE_ACTION_STYLE } from './chrome/actionStyles';
import SaveGroupAction, {
  SaveGroupContext,
  SelectionHintAction,
  selectionCandidateFor,
} from './chrome/SaveGroupAction';
import MapDataButton from './map/MapDataButton';
import { SectionColorContext } from './SectionIcon';
import { paletteHex } from '../paletteColor';
import {
  cardScopedFilters,
  clearedSelectionFilters,
  isMapSelectionEnabled,
  isSourceFilterActive,
  ownSelection,
  supportsSelectionGrouping,
} from '../selection';
import { ActiveHighlight } from '../highlight';
import type { GroupRenderState } from '../selectionGroups';
import { appUrl } from '../basePath';

// Heavy renderers are lazy-loaded so plotly / ag-grid / jbrowse resolve into
// their own async chunks (see `manualChunks` in depictio/viewer/vite.config.ts)
// instead of the entry bundle. A dashboard that uses none of them never parses
// them, and first paint no longer blocks on the whole visualisation stack.
// `figure` / `table` / `multiqc` already gate their own data fetch via an
// internal `useInView`, so they just need the Suspense chunk boundary; the
// branches that fetch on mount (`advanced_viz`, `jbrowse`) are additionally
// viewport-gated with `LazyMount`. The whole advanced_viz family (its ~17
// renderers + the ag-grid its data popover pulls in) collapses into one chunk
// behind `AdvancedVizDispatch`.
const FigureRenderer = lazy(() => import('./FigureRenderer'));
const TableRenderer = lazy(() => import('./TableRenderer'));
const MapRenderer = lazy(() => import('./MapRenderer'));
const JBrowseRenderer = lazy(() => import('./JBrowseRenderer'));
const MultiQCRenderer = lazy(() => import('./MultiQCRenderer'));
const AdvancedVizDispatch = lazy(() => import('./advanced_viz/AdvancedVizDispatch'));

interface ComponentRendererProps {
  metadata: StoredMetadata;
  filters: InteractiveFilter[];
  onFilterChange?: (filter: InteractiveFilter) => void;
  /** Computed value from bulk compute endpoint. Parent manages the state. */
  cardValue?: unknown;
  /** Secondary aggregations for multi-metric cards (keyed by aggregation name). */
  cardSecondaryValues?: Record<string, unknown>;
  /** True while the parent's bulk compute is in flight. */
  cardLoading?: boolean;
  /** Required for figure/table fetches. */
  dashboardId?: string;
  /** Counter to invalidate data-fetching effects on realtime updates. */
  refreshTick?: number;
  /** Batch currently highlighted; renderers glow its rows when the DC matches. */
  activeHighlight?: ActiveHighlight | null;
  /** Selection groups to color figures by (figure components only). */
  groupRender?: GroupRenderState;
  /** Extra action-icon nodes appended to the chrome row. Editor uses this to inject the per-cell "..." edit menu. */
  extraActions?: React.ReactNode;
  /** Show the drag handle (3×3 grip) on the chrome — typically only in editor mode. */
  showDragHandle?: boolean;
  /** Compact rendering — used by InteractiveGroupCard so grouped slider /
   *  rangeslider / timeline children drop their own Paper and tighten internal
   *  spacing. Marks default to hidden unless the metadata sets show_marks=true. */
  compact?: boolean;
}

/**
 * Renders ONE component based on metadata.component_type, wrapped in a
 * `ComponentChrome` that adds metadata/fullscreen/download/reset action icons.
 *
 * Also tells that chrome where the component comes from (`ChromeSource`): the
 * dashboard it is drawn against and the filters it is drawn with, which an
 * action such as Export needs and `metadata` does not carry.
 */
const ComponentRenderer: React.FC<ComponentRendererProps> = (props) => {
  const { dashboardId, filters } = props;
  const source = useMemo(() => ({ dashboardId, filters }), [dashboardId, filters]);
  return (
    <ChromeSourceProvider value={source}>
      <ComponentRendererBody {...props} />
    </ChromeSourceProvider>
  );
};

const ComponentRendererBody: React.FC<ComponentRendererProps> = ({
  metadata,
  filters,
  onFilterChange,
  cardValue,
  cardSecondaryValues,
  cardLoading,
  dashboardId,
  refreshTick,
  activeHighlight,
  groupRender,
  extraActions,
  showDragHandle,
  compact,
}) => {
  // Two states of one chrome slot, scoped to the component types that can be a
  // selection source and therefore receive `chromeExtras`: figure, table, map,
  // image, and advanced_viz once its config opts in:
  //
  //   selection present → SaveGroupAction, the in-place "save as group" action
  //   analysis engaged  → SelectionHintAction, marking "you can select here"
  //
  // Both render nothing when no app-level SaveGroupContext is mounted (project
  // previews, catalog), which is also the signal that this host is interactive
  // at all — those roots are the ones that pass `onFilterChange` down.
  const saveGroupApi = useContext(SaveGroupContext);
  const saveCandidate = selectionCandidateFor(filters, metadata.index);
  const showSelectionHint =
    !saveCandidate &&
    Boolean(saveGroupApi?.analysisEngaged) &&
    supportsSelectionGrouping(metadata, Boolean(saveGroupApi));
  const chromeExtras =
    saveCandidate || showSelectionHint ? (
      <>
        {saveCandidate ? <SaveGroupAction filter={saveCandidate} /> : <SelectionHintAction />}
        {extraActions}
      </>
    ) : (
      extraActions
    );

  if (metadata.component_type === 'card') {
    return wrapWithChrome(
      'card',
      metadata,
      undefined,
      <CardRenderer
        metadata={metadata}
        value={cardValue}
        secondaryValues={cardSecondaryValues}
        loading={cardLoading}
        filterApplied={cardScopedFilters(filters, metadata).length > 0}
      />,
      { extraActions, showDragHandle },
    );
  }

  if (metadata.component_type === 'interactive') {
    const onResetFilter = onFilterChange
      ? () => onFilterChange({ index: metadata.index, value: null })
      : undefined;
    const subType = metadata.interactive_component_type;
    let inner: React.ReactNode;
    if (subType === 'MultiSelect' || subType === 'Select') {
      inner = (
        <MultiSelectRenderer
          metadata={metadata}
          filters={filters}
          onChange={onFilterChange}
          compact={compact}
        />
      );
    } else if (subType === 'RangeSlider') {
      inner = (
        <RangeSliderRenderer
          metadata={metadata}
          filters={filters}
          onChange={onFilterChange}
          compact={compact}
        />
      );
    } else if (subType === 'Slider') {
      inner = (
        <SliderRenderer
          metadata={metadata}
          filters={filters}
          onChange={onFilterChange}
          compact={compact}
        />
      );
    } else if (subType === 'DatePicker' || subType === 'DateRangePicker') {
      inner = (
        <DatePickerRenderer
          metadata={metadata}
          filters={filters}
          onChange={onFilterChange}
          compact={compact}
        />
      );
    } else if (subType === 'Checkbox' || subType === 'Switch') {
      inner = (
        <CheckboxSwitchRenderer
          metadata={metadata}
          filters={filters}
          onChange={onFilterChange}
          compact={compact}
        />
      );
    } else if (subType === 'SegmentedControl') {
      inner = (
        <SegmentedControlRenderer
          metadata={metadata}
          filters={filters}
          onChange={onFilterChange}
          compact={compact}
        />
      );
    } else if (subType === 'TextInput') {
      inner = (
        <TextInputRenderer
          metadata={metadata}
          filters={filters}
          onChange={onFilterChange}
          compact={compact}
        />
      );
    } else if (subType === 'Timeline') {
      inner = (
        <TimelineRenderer
          metadata={metadata}
          filters={filters}
          onChange={onFilterChange}
          compact={compact}
          refreshTick={refreshTick}
        />
      );
    } else {
      inner = (
        <div className="dashboard-error" style={{ fontSize: '0.75rem' }}>
          Interactive type "{subType}" not yet ported to the React viewer.
        </div>
      );
    }
    // Reset button is "active" (enabled, filled orange) when THIS interactive
    // component has sourced a non-empty filter. Interactive components emit
    // with no `source` discriminator (only chart/table selections use one),
    // so the active check matches on `index` + empty-value semantics.
    const sourceFilterActive = isSourceFilterActive(filters, metadata.index, undefined);
    // Always the compact chrome, not just at compact density: an interactive
    // control is a title line and its input at every density and in every
    // placement, so there is never a corner for a tile-sized icon to sit in.
    // See `compact` in ComponentChrome.
    return wrapWithChrome('interactive', metadata, undefined, inner, { onResetFilter, extraActions, showDragHandle, sourceFilterActive, compact: true });
  }

  if (metadata.component_type === 'figure' && dashboardId) {
    return (
      <FigureBlock
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        onFilterChange={onFilterChange}
        refreshTick={refreshTick}
        activeHighlight={activeHighlight}
        groupRender={groupRender}
        extraActions={chromeExtras}
        showDragHandle={showDragHandle}
      />
    );
  }

  if (metadata.component_type === 'highlight' && dashboardId) {
    // Another tab's figure, looked up there and drawn here with this tab's
    // filters. A figure goes through FigureBlock, rendered by the server from
    // its own tab in the highlight's style; an advanced visualisation is drawn
    // client-side in that style, its link to the source tab in the chrome.
    return (
      <HighlightBlock metadata={metadata} extraActions={extraActions} showDragHandle={showDragHandle}>
        {({ metadata: shown, renderSource, styleRequest, sourceLink }) =>
          shown.component_type === 'advanced_viz' ? (
            <LazyMount>
              <AdvancedVizDispatch
                metadata={shown}
                dashboardId={dashboardId}
                filters={filters}
                refreshTick={refreshTick}
                // The `minimal` header links the source tab itself; any other
                // style keeps the link in the chrome.
                extraActions={
                  <>
                    {sourceLink && resolveFigureStyle(shown.figure_style) !== 'minimal' && (
                      <SourceTabAction link={sourceLink} />
                    )}
                    {extraActions}
                  </>
                }
                sourceLink={sourceLink}
                showDragHandle={showDragHandle}
                groupRender={groupRender}
              />
            </LazyMount>
          ) : (
            <FigureBlock
              dashboardId={dashboardId}
              metadata={shown}
              filters={filters}
              refreshTick={refreshTick}
              activeHighlight={activeHighlight}
              groupRender={groupRender}
              extraActions={extraActions}
              showDragHandle={showDragHandle}
              renderSource={renderSource}
              styleRequest={styleRequest}
              sourceLink={sourceLink}
            />
          )
        }
      </HighlightBlock>
    );
  }

  if (metadata.component_type === 'table' && dashboardId) {
    return (
      <TableBlock
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        onFilterChange={onFilterChange}
        refreshTick={refreshTick}
        activeHighlight={activeHighlight}
        groupRender={groupRender}
        extraActions={chromeExtras}
        showDragHandle={showDragHandle}
      />
    );
  }

  if (metadata.component_type === 'image' && dashboardId) {
    const selectionEnabled = !!metadata.image_column && !!onFilterChange;
    const onResetSelection =
      selectionEnabled && onFilterChange
        ? () =>
            onFilterChange({
              index: metadata.index,
              value: [],
              source: 'image_selection',
            })
        : undefined;
    const sourceFilterActive = isSourceFilterActive(filters, metadata.index, 'image_selection');
    return wrapWithChrome(
      'image',
      metadata,
      undefined,
      <ImageRenderer
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        onFilterChange={onFilterChange}
        refreshTick={refreshTick}
        activeHighlight={activeHighlight}
      />,
      {
        onResetFilter: onResetSelection,
        extraActions: chromeExtras,
        showDragHandle,
        sourceFilterActive,
        selectionCount: ownSelection(filters, metadata.index).count,
      },
    );
  }

  if (metadata.component_type === 'map' && dashboardId) {
    return (
      <MapBlock
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        onFilterChange={onFilterChange}
        refreshTick={refreshTick}
        extraActions={chromeExtras}
        showDragHandle={showDragHandle}
        groupRender={groupRender}
      />
    );
  }

  if (metadata.component_type === 'jbrowse' && dashboardId) {
    return (
      <JBrowseBlock
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        onFilterChange={onFilterChange}
        refreshTick={refreshTick}
        extraActions={chromeExtras}
        showDragHandle={showDragHandle}
      />
    );
  }

  if (metadata.component_type === 'text') {
    // A text tile with live values is computed with the cards: its entry in
    // the bulk-compute response is the map of its values, by name.
    const liveValues =
      cardValue && typeof cardValue === 'object' && !Array.isArray(cardValue)
        ? (cardValue as Record<string, unknown>)
        : null;
    return wrapWithChrome(
      'text',
      metadata,
      undefined,
      <TextRenderer metadata={metadata} liveValues={liveValues} liveLoading={cardLoading} />,
      { extraActions, showDragHandle },
    );
  }

  if (metadata.component_type === 'multiqc' && dashboardId) {
    return (
      <MultiQCBlock
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        refreshTick={refreshTick}
        groupRender={groupRender}
        extraActions={extraActions}
        showDragHandle={showDragHandle}
      />
    );
  }

  if (metadata.component_type === 'advanced_viz') {
    // Every advanced_viz renderer fires its data fetch on mount. Gate on the
    // viewport so a 25–30 component dashboard doesn't enqueue all ~30 at once
    // (and never fetches for panels the user scrolls past). LazyMount also
    // supplies the Suspense boundary for the lazily-loaded dispatch chunk.
    // Unlike jbrowse/multiqc the chrome can't be hoisted outside the gate here:
    // AdvancedVizDispatch owns the wrapWithChrome call because the chrome's
    // extraActions come from the renderer's own popovers, and that whole module
    // is the lazy chunk. A deferred panel therefore shows a bare skeleton.
    return (
      <LazyMount>
        <AdvancedVizDispatch
          metadata={metadata}
          dashboardId={dashboardId}
          filters={filters}
          refreshTick={refreshTick}
          onFilterChange={onFilterChange}
          // chromeExtras, not the raw extraActions: an embedding or a Manhattan
          // that opts into selection is a selection source like any scatter, so
          // its tile needs the same save-as-group action. Passing the raw slot
          // left the group creatable only from the Analysis panel, with nothing
          // on the tile to say the lasso had produced anything.
          extraActions={chromeExtras}
          showDragHandle={showDragHandle}
          // The same grouping state figures get. Renderers that plot one point
          // per row apply it client-side (see `groupSplit`); the rest ignore it.
          groupRender={groupRender}
        />
      </LazyMount>
    );
  }

  // Wrapped like every other branch, even though there is nothing to act on:
  // the chrome is what carries the static-bundle tier badge, and this fallback
  // also catches the typed branches above when `dashboardId` is missing. Left
  // bare, exactly the tiles a bundle degraded hardest would be the only ones
  // with no badge explaining why.
  return wrapWithChrome(
    metadata.component_type || 'unknown',
    metadata,
    undefined,
    <div className="dashboard-error" style={{ fontSize: '0.75rem' }}>
      Component type "{metadata.component_type}" not yet ported.
    </div>,
    { extraActions, showDragHandle },
  );
};

export default ComponentRenderer;

// ---------------------------------------------------------------------------
// Per-type wrappers that own refs locally — keeps hooks-rules-of-hooks happy
// (no useRef inside a switch).

const TableBlock: React.FC<{
  dashboardId: string;
  metadata: StoredMetadata;
  filters: InteractiveFilter[];
  onFilterChange?: (filter: InteractiveFilter) => void;
  refreshTick?: number;
  activeHighlight?: ActiveHighlight | null;
  groupRender?: GroupRenderState;
  extraActions?: React.ReactNode;
  showDragHandle?: boolean;
}> = ({
  dashboardId,
  metadata,
  filters,
  onFilterChange,
  refreshTick,
  activeHighlight,
  groupRender,
  extraActions,
  showDragHandle,
}) => {
  const agGridApiRef = useRef<GridApi | null>(null);
  const [loadAllState, setLoadAllState] = React.useState<LoadAllState | null>(null);
  const selectionEnabled = Boolean(metadata.row_selection_enabled) && !!onFilterChange;
  const onResetSelection =
    selectionEnabled && onFilterChange
      ? () => {
          agGridApiRef.current?.deselectAll();
          onFilterChange({
            index: metadata.index,
            value: [],
            source: 'table_selection',
          });
        }
      : undefined;
  const sourceFilterActive = isSourceFilterActive(filters, metadata.index, 'table_selection');
  const combinedExtras =
    loadAllState || extraActions ? (
      <>
        {loadAllState && <LoadAllButton state={loadAllState} />}
        {extraActions}
      </>
    ) : undefined;
  return wrapWithChrome(
    'table',
    metadata,
    undefined,
    <Suspense fallback={<CellPlaceholder variant="table" />}>
      <TableRenderer
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        agGridApiRef={agGridApiRef}
        onFilterChange={onFilterChange}
        refreshTick={refreshTick}
        activeHighlight={activeHighlight}
        groupRender={groupRender}
        onLoadAllState={setLoadAllState}
      />
    </Suspense>,
    {
      agGridApiRef,
      onResetFilter: onResetSelection,
      extraActions: combinedExtras,
      showDragHandle,
      sourceFilterActive,
      selectionCount: ownSelection(filters, metadata.index).count,
    },
  );
};

const MapBlock: React.FC<{
  dashboardId: string;
  metadata: StoredMetadata;
  filters: InteractiveFilter[];
  onFilterChange?: (filter: InteractiveFilter) => void;
  refreshTick?: number;
  extraActions?: React.ReactNode;
  showDragHandle?: boolean;
  groupRender?: GroupRenderState;
}> = ({
  dashboardId,
  metadata,
  filters,
  onFilterChange,
  refreshTick,
  extraActions,
  showDragHandle,
  groupRender,
}) => {
  // MapRenderer builds the display-settings popover, because it is the one
  // that restyles the figure and reads the current values back off it, and
  // publishes it up here for the chrome action row. Same hand-off as
  // TableBlock's `onLoadAllState`, and the reason the popover import stays
  // inside the lazy map chunk rather than landing in this eager module.
  const [settingsNode, setSettingsNode] = React.useState<React.ReactNode>(null);
  const selectionEnabled = isMapSelectionEnabled(metadata, !!onFilterChange);
  const onResetSelection =
    selectionEnabled && onFilterChange
      ? () =>
          onFilterChange({
            index: metadata.index,
            value: [],
            source: 'map_selection',
          })
      : undefined;
  const sourceFilterActive = isSourceFilterActive(filters, metadata.index, 'map_selection');
  // Settings then "show underlying data", riding the same `extraActions` slot
  // advanced_viz uses and in the same order, so `actionsFor('map')` needs no
  // change. The explicit key is there because the settings action only appears
  // once the figure lands: without it ComponentChrome's
  // `React.Children.toArray` would re-key the data button by position and
  // remount it at that moment. MapRenderer keys its own node for the same
  // reason.
  const mapExtras = (
    <>
      {extraActions}
      {settingsNode}
      <MapDataButton
        key="map-data"
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        onFilterChange={onFilterChange}
      />
    </>
  );
  return wrapWithChrome(
    'map',
    metadata,
    undefined,
    <Suspense fallback={<CellPlaceholder />}>
      <MapRenderer
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        onFilterChange={onFilterChange}
        refreshTick={refreshTick}
        onSettingsNode={setSettingsNode}
        groupRender={groupRender}
      />
    </Suspense>,
    {
      onResetFilter: onResetSelection,
      extraActions: mapExtras,
      showDragHandle,
      sourceFilterActive,
      selectionCount: ownSelection(filters, metadata.index).count,
    },
  );
};

const JBrowseBlock: React.FC<{
  dashboardId: string;
  metadata: StoredMetadata;
  filters: InteractiveFilter[];
  onFilterChange?: (filter: InteractiveFilter) => void;
  refreshTick?: number;
  extraActions?: React.ReactNode;
  showDragHandle?: boolean;
}> = ({
  dashboardId,
  metadata,
  filters,
  onFilterChange,
  refreshTick,
  extraActions,
  showDragHandle,
}) => {
  // The header / overview / status toggles live in the renderer (they drive
  // the JBrowse view model) and are handed up here for the chrome action row,
  // the same hand-off MapBlock uses for its settings popover. The renderer
  // keys its node so ComponentChrome's positional re-keying never remounts it.
  const [toolbarNode, setToolbarNode] = React.useState<React.ReactNode>(null);
  const selectionEnabled = Boolean(metadata.selection_enabled) && !!onFilterChange;
  // The tile's own region ("Use this region") is a selection too: Reset drops
  // it with the track pick, through the same scheme every selection tile uses.
  const ownRegion = ownSelection(filters, metadata.index);
  const onResetSelection =
    (selectionEnabled || ownRegion.filters.length > 0) && onFilterChange
      ? () => {
          if (selectionEnabled) {
            onFilterChange({
              index: metadata.index,
              value: [],
              source: 'jbrowse_selection',
            });
          }
          for (const cleared of clearedSelectionFilters(ownRegion.filters)) onFilterChange(cleared);
        }
      : undefined;
  const sourceFilterActive =
    isSourceFilterActive(filters, metadata.index, 'jbrowse_selection') ||
    ownRegion.filters.length > 0;
  const jbrowseExtras = (
    <>
      {extraActions}
      {toolbarNode}
    </>
  );
  // JBrowse pulls a heavy chunk and fetches its config on mount, so gate the
  // whole thing on the viewport. Chrome stays *outside* the gate (as for
  // multiqc) so a deferred panel still shows its frame and title.
  return wrapWithChrome(
    'jbrowse',
    metadata,
    undefined,
    <LazyMount>
      <Suspense fallback={<CellPlaceholder />}>
        <JBrowseRenderer
          dashboardId={dashboardId}
          metadata={metadata}
          filters={filters}
          onFilterChange={onFilterChange}
          refreshTick={refreshTick}
          onToolbarNode={setToolbarNode}
        />
      </Suspense>
    </LazyMount>,
    {
      onResetFilter: onResetSelection,
      extraActions: jbrowseExtras,
      showDragHandle,
      sourceFilterActive,
    },
  );
};

/** A MultiQC tile: its plot view and sort menus join the tile's action row. */
const MultiQCBlock: React.FC<{
  dashboardId: string;
  metadata: StoredMetadata;
  filters: InteractiveFilter[];
  refreshTick?: number;
  groupRender?: GroupRenderState;
  extraActions?: React.ReactNode;
  showDragHandle?: boolean;
}> = ({ dashboardId, metadata, filters, refreshTick, groupRender, extraActions, showDragHandle }) => {
  const [tileActions, setTileActions] = React.useState<React.ReactNode | null>(null);
  const combinedExtras =
    tileActions || extraActions ? (
      <>
        {tileActions}
        {extraActions}
      </>
    ) : undefined;
  // LazyMount (viewport gate + Suspense boundary) so far-below-the-fold MultiQC
  // panels defer their chunk load + mount until nearly visible — matching
  // advanced_viz/jbrowse. The renderer also gates its own fetch via useInView,
  // but LazyMount additionally spares the eager react-plotly chunk mount on a
  // dense (e.g. 42-panel) dashboard.
  return wrapWithChrome(
    'multiqc',
    metadata,
    undefined,
    <LazyMount>
      <MultiQCRenderer
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        refreshTick={refreshTick}
        groupRender={groupRender}
        onTileActions={setTileActions}
      />
    </LazyMount>,
    { extraActions: combinedExtras, showDragHandle },
  );
};

const FigureBlock: React.FC<{
  dashboardId: string;
  metadata: StoredMetadata;
  filters: InteractiveFilter[];
  onFilterChange?: (filter: InteractiveFilter) => void;
  refreshTick?: number;
  activeHighlight?: ActiveHighlight | null;
  groupRender?: GroupRenderState;
  extraActions?: React.ReactNode;
  showDragHandle?: boolean;
  /** A highlight's figure: rendered from its own tab, in the given style. */
  renderSource?: { dashboardId: string; componentId: string };
  styleRequest?: FigureStyleRequest;
  sourceLink?: TabLinkTarget | null;
}> = ({
  dashboardId,
  metadata,
  filters,
  onFilterChange,
  refreshTick,
  activeHighlight,
  groupRender,
  extraActions,
  showDragHandle,
  renderSource,
  styleRequest,
  sourceLink,
}) => {
  const [loadAllState, setLoadAllState] = React.useState<LoadAllState | null>(null);
  const [sortMenu, setSortMenu] = React.useState<React.ReactNode | null>(null);
  // A figure that summarises another tab (`link: tab:<name>`) links to it the
  // way a highlight links to the tab its figure comes from.
  const resolveTab = useTabLinkResolver();
  const ownLink =
    typeof metadata.link === 'string' && metadata.link.startsWith('tab:')
      ? (resolveTab?.(metadata.link.slice(4)) ?? null)
      : null;
  const headerLink = sourceLink ?? ownLink;
  // Without the minimal header, the link sits in the tile's actions.
  const actionLink =
    !sourceLink && ownLink && resolveFigureStyle(metadata.figure_style) !== 'minimal' ? ownLink : null;
  // Only scatter / scatter_3d traces carry the per-row customdata we need for
  // meaningful cross-filter selection. Aggregated visus (histogram, box, bar,
  // pie, …) would emit per-bin envelopes — hide the reset affordance there so
  // chrome stays clean.
  const isScatterLikeForSelection =
    metadata.visu_type === 'scatter' || metadata.visu_type === 'scatter_3d';
  const selectionEnabled =
    Boolean(metadata.selection_enabled) && !!onFilterChange && isScatterLikeForSelection;
  const onResetSelection =
    selectionEnabled && onFilterChange
      ? () =>
          onFilterChange({
            index: metadata.index,
            value: [],
            source: 'scatter_selection',
          })
      : undefined;
  const sourceFilterActive = isSourceFilterActive(filters, metadata.index, 'scatter_selection');
  const combinedExtras =
    loadAllState || sortMenu || actionLink || extraActions ? (
      <>
        {sortMenu}
        {loadAllState && <LoadAllButton state={loadAllState} />}
        {actionLink && <SourceTabAction link={actionLink} />}
        {extraActions}
      </>
    ) : undefined;
  return wrapWithChrome(
    'figure',
    metadata,
    undefined,
    <Suspense fallback={<CellPlaceholder />}>
      <FigureRenderer
        dashboardId={dashboardId}
        metadata={metadata}
        filters={filters}
        onFilterChange={onFilterChange}
        refreshTick={refreshTick}
        activeHighlight={activeHighlight}
        groupRender={groupRender}
        onLoadAllState={setLoadAllState}
        onSortMenu={setSortMenu}
        renderSource={renderSource}
        styleRequest={styleRequest}
        sourceLink={headerLink}
      />
    </Suspense>,
    {
      onResetFilter: onResetSelection,
      extraActions: combinedExtras,
      showDragHandle,
      sourceFilterActive,
      selectionCount: ownSelection(filters, metadata.index).count,
    },
  );
};

/** The chrome's link to the tab a highlighted visualisation comes from. A
 *  highlighted figure carries the same link in its card header instead. */
const SourceTabAction: React.FC<{ link: TabLinkTarget }> = ({ link }) => (
  <Tooltip label={`Open in ${link.label}`} withArrow openDelay={300}>
    <ActionIcon
      component="a"
      href={appUrl(link.href)}
      variant="subtle"
      size="sm"
      aria-label={`Open in ${link.label}`}
      data-testid="highlight-source-action"
      data-tile-action="source"
    >
      <Icon icon={TILE_ACTION_STYLE.source.icon} width={15} />
    </ActionIcon>
  </Tooltip>
);

/**
 * The card's frame, which the tile has to pay for on top of the content: 1.5px
 * of border top and bottom. It is `content-box`, so the border falls outside
 * the height the tile hands the card rather than inside it, and a card whose
 * content fills its tile exactly still loses its frame to the grid cell's
 * `overflow: hidden`. Three pixels of slack is what keeps that from happening,
 * and it is far too little to cost a row on its own.
 */
const CARD_FRAME_PX = 3;

const CardRenderer: React.FC<{
  metadata: StoredMetadata;
  value?: unknown;
  secondaryValues?: Record<string, unknown>;
  loading?: boolean;
  filterApplied: boolean;
}> = ({ metadata, value, secondaryValues, loading, filterApplied }) => {
  // The card's `format`, else its `decimals`: how the value (and each group's
  // value under a group comparison) prints.
  const valueFormat = cardNumberFormat(metadata);
  // Only an explicit `format` reaches the strips that never followed
  // `decimals`, so a `decimals` card keeps the strip it has always had.
  const explicitFormat = explicitCardFormat(metadata.format);
  const displayValue =
    loading && value == null ? '…' : value != null ? formatValue(value, valueFormat) : '—';

  // Preserve the YAML-declared order; fall back to the keys returned by the
  // server. Drop the hero aggregation if it appears in the list (the API
  // already strips it but defend in depth), and drop synthetic `__…__`
  // payload keys (`__breakdown__`, `__group_compare__`, …) — those are
  // injected below by their own explicit handlers, never as stat rows.
  const aggregationOrder = (metadata.aggregations || Object.keys(secondaryValues || {})).filter(
    (a) => a && a !== metadata.aggregation && !a.startsWith('__'),
  );
  const orderedSecondary = aggregationOrder
    .map((a) => ({ name: a, value: secondaryValues?.[a] }))
    .filter((row) => row.value !== undefined);

  // ``top_n`` / ``concentration`` layouts read their payload from the
  // synthetic ``__breakdown__`` key (server-populated when ``breakdown_col``
  // is bound). Inject it into the rows array — the renderer dispatches on
  // the row name, not on aggregation order.
  const breakdown = secondaryValues?.['__breakdown__'] as
    | {
        column: string;
        total: number;
        top: { name: string; count: number; percent: number }[];
        top_share: number;
        unique_values: number;
        breakdown_kind?: string;
      }
    | undefined;
  if (breakdown !== undefined) {
    orderedSecondary.push({ name: '__breakdown__', value: breakdown });
  }

  // Numeric / QC layouts read their own ``__<layout>__`` key, populated by the
  // same bulk-compute pass. Injected the same way, since the strip dispatches
  // on the row name rather than on aggregation order.
  for (const key of NUMERIC_LAYOUTS) {
    const payload = secondaryValues?.[`__${key}__`];
    if (payload !== undefined && payload !== null) {
      orderedSecondary.push({ name: `__${key}__`, value: payload });
    }
  }

  // "Compare groups in cards": per-group hero values, rendered as its own
  // strip — the comparison is runtime session state, not part of the card's
  // authored config.
  const groupCompare = secondaryValues?.['__group_compare__'] as
    | GroupComparePayload
    | undefined;
  // When the server shipped per-group layout payloads (`layout` set), the
  // strip REPLACES the aggregate secondary rendering: the ~110px strip budget
  // of a default-height card fits one of the two, not both stacked.
  const groupCompareRich = typeof groupCompare?.layout === 'string';

  const coverageMax = typeof metadata.coverage_max === 'number' ? metadata.coverage_max : null;
  // ``coverage`` and ``gauge`` don't rely on the secondary aggregations
  // array — they read the card's hero ``value`` + the YAML-declared
  // ``coverage_max``. So even with empty ``orderedSecondary`` we still render
  // the metrics when those inputs are present.
  const hasSecondaryContent =
    orderedSecondary.length > 0 ||
    ((metadata.secondary_layout === 'coverage' || metadata.secondary_layout === 'gauge') &&
      coverageMax !== null);
  // The grid has already folded the section's `card_variant` into `variant`
  // (see DashboardGrid), so this only has to tell a known style from noise.
  const variant = resolveCardVariant(metadata.variant);
  // A compact card is one line of numbers: it keeps a strip only when the strip
  // is a single bar. The rest of the breakdown is still one hover away in the
  // header tooltip, and switching the card back to another style restores it.
  const stripFitsVariant =
    variant !== 'compact' || compactKeepsStrip(metadata.secondary_layout as string | undefined);
  // Why the card has no value, when the server knows (its data collection was
  // deleted): said on the description line, in place of the aggregation.
  const unavailable =
    typeof secondaryValues?.['__unavailable__'] === 'string'
      ? (secondaryValues['__unavailable__'] as string)
      : null;
  const showSecondaryMetrics =
    !unavailable && !groupCompareRich && hasSecondaryContent && stripFitsVariant;
  // The compact one-line header (value beside the title) buys height for a
  // group-comparison strip, which stacks a row per group and would otherwise
  // not fit. A plain secondary view — a box plot, a donut, a top-N list — is a
  // single strip that fits under the normal header, so it keeps the stacked
  // hero: same title position, same value size as a bare card standing next to
  // it. Using the compact header for both made neighbouring cards disagree on
  // where the value sits and how big it is, and clipped the title to buy space
  // nothing needed.
  const compactHeader = groupCompareRich;

  // Aggregation description line — sits in the existing card slot just below
  // the hero value. We enrich it with breakdown info when available so the
  // "(Count)" line carries useful context (top-N share) without needing its
  // own dedicated row inside the secondary strip. Restructures vertical
  // density: instead of stacking ``(Count) / Top 3 cover 83% of N / bar 1 / …``
  // we get ``(Count · Top 3 = 83%) / bar 1 / …``.
  const caption =
    typeof metadata.caption === 'string' && metadata.caption.trim() ? metadata.caption.trim() : '';

  const aggDesc = (() => {
    if (!metadata.aggregation) return undefined;
    const base = `(${capitalize(metadata.aggregation)})`;
    const layout = metadata.secondary_layout;
    if (
      (layout === 'top_n' || layout === 'concentration') &&
      breakdown &&
      Array.isArray(breakdown.top) &&
      breakdown.top.length > 0 &&
      // A share of the total only exists under count / sum: "Top 3 = 83%"
      // under a max or an average card would be a share of nothing.
      breakdownHasShares(breakdown, metadata.column_name)
    ) {
      const share = Math.round((breakdown.top_share || 0) * 100);
      return `${base} · Top ${breakdown.top.length} = ${share}%`;
    }
    if (
      (layout === 'coverage' || layout === 'gauge') &&
      coverageMax !== null &&
      coverageMax > 0 &&
      typeof value === 'number'
    ) {
      const pct = Math.round((value / coverageMax) * 100);
      const max = explicitFormat ? formatNumber(coverageMax, explicitFormat) : coverageMax;
      return `${base} · ${pct}% of ${max}`;
    }
    return base;
  })();

  // The hover on the title: how the value was computed. The line under the
  // value says it as "(Median)", and when a caption takes that line, or the
  // header is one compact line, the hover is the only place it is said. The
  // author's description is not repeated here: the toolbar's info icon opens it
  // (see ComponentInfo), so a card has one place for it.
  const how = [
    describeAggregation(metadata.aggregation, metadata.column_name),
    // What the visible line adds after its " · ": a top-N share, a % of total.
    aggDesc?.includes(' · ') ? aggDesc.slice(aggDesc.indexOf(' · ') + 3) : null,
    filterApplied ? 'filters applied' : null,
  ]
    .filter(Boolean)
    .join(' · ');
  const howHidden = compactHeader || Boolean(caption);
  const headerTooltip = howHidden && how ? how : undefined;

  // Cards size the grid to themselves, the way text tiles size it to their
  // prose. The height an author picked is a guess made against the content the
  // card had then, and a card that later gains a breakdown (a group-by, a top-N
  // list, several rows where there was one number) needs rows nobody gave it.
  // It has nowhere to put them: the card hides its overflow and centres what it
  // holds, so content it cannot fit is cut off at the top AND the bottom.
  // `contentRef` is the card's height-auto content box, so what we publish is
  // the room the content needs, never the room the tile has.
  const contentRef = useRef<HTMLDivElement | null>(null);
  useAutofitHeight(metadata.index, contentRef, [], (content) => content + CARD_FRAME_PX);

  // While the next bulk-compute is in flight we keep the previous value
  // visible (App.tsx no longer clears `cardValues`), but slightly dim the
  // card to signal "refreshing". 0.6 opacity is enough to read as stale
  // without flicker. Brief transitions smooth out the dim/restore swing.
  const dimming = loading && value != null;
  // `link`: a key figure opens the tab (or page) that explains it. A `tab:`
  // target resolves like a text tile's tab links; unknown here (the editor
  // preview, a tab this instance lacks) it stays a plain card.
  const resolveTab = useTabLinkResolver();
  const rawLink = typeof metadata.link === 'string' ? metadata.link.trim() : '';
  const linkTarget = rawLink.startsWith('tab:') ? resolveTab?.(rawLink.slice(4)) ?? null : null;
  const href = linkTarget
    ? linkTarget.href
    : /^(https?:\/\/|\/)/.test(rawLink)
      ? rawLink
      : null;
  const external = Boolean(href && /^https?:\/\//.test(href));
  // A card with no colour of its own takes its section's, so the cards of a
  // section read as one group. Outside a section it stays neutral.
  // A palette name, the card's or its section's, is resolved to the theme's
  // hex, not a CSS variable: the secondary strip derives its tints from the
  // colour's channels and falls back to teal on anything it cannot parse. Left
  // as a name, `grape` is no CSS colour (the icon drew black) and `cyan` or
  // `lime` drew the CSS keyword, not the theme's shade.
  const sectionColor = useContext(SectionColorContext);
  const theme = useMantineTheme();
  const isDarkScheme = useMantineColorScheme().colorScheme === 'dark';
  const ownColor = metadata.icon_color as string | undefined;
  // `paletteHex` takes `orange` and the shaded `orange.4` alike; the scheme picks
  // the dark tuple of a hue the dashboard scope re-draws in the plot palette.
  const iconColor =
    paletteHex(theme, ownColor, undefined, isDarkScheme) ||
    paletteHex(theme, sectionColor, undefined, isDarkScheme);
  const wrapperStyle: React.CSSProperties = {
    opacity: dimming ? 0.6 : 1,
    transition: 'opacity 120ms ease-out',
    height: '100%',
    display: 'flex',
    flexDirection: 'column',
  };
  const card = (
      <DepictioCard
        contentRef={contentRef}
        title={metadata.title || inferCardTitle(metadata)}
        value={displayValue}
        icon_name={metadata.icon_name}
        icon_color={iconColor}
        icon_style={metadata.icon_style === 'badge' ? 'badge' : 'watermark'}
        variant={variant}
        title_color={metadata.title_color}
        background_color={metadata.background_color}
        title_font_size={metadata.title_font_size || 'md'}
        value_font_size={metadata.value_font_size || 'xl'}
        // With a secondary view the header collapses to one line (value
        // beside the title) and the aggregation description moves into a
        // hover tooltip on that header — both rows yield their height to the
        // strip below.
        // An author's caption takes the description line; the aggregation it
        // displaces is still one hover away on the header.
        aggregation_description={unavailable ?? (compactHeader ? undefined : caption || aggDesc)}
        inline_header={compactHeader}
        header_tooltip={headerTooltip}
        filter_applied={filterApplied}
        secondaryStrip={
          showSecondaryMetrics || groupCompare !== undefined ? (
            <>
              {showSecondaryMetrics && (
                <SecondaryMetrics
                  rows={orderedSecondary}
                  layout={
                    // Cast through the renderer's own exported union rather than
                    // respelling it here — an inline copy silently drops any layout
                    // added later, which is how a new one renders as `vertical`.
                    (metadata.secondary_layout as SecondaryLayout | undefined) || 'vertical'
                  }
                  color={iconColor || (metadata.title_color as string | undefined) || null}
                  coverageValue={typeof value === 'number' ? value : null}
                  coverageMax={coverageMax}
                  minimal={stripIsMinimal(variant)}
                  decimals={typeof metadata.decimals === 'number' ? metadata.decimals : undefined}
                  format={explicitFormat}
                  heroColumn={metadata.column_name}
                />
              )}
              {groupCompare && (
                <GroupCompareStrip
                  payload={groupCompare}
                  // Each group's value is the card's own aggregation.
                  formatValue={(v) => formatValue(v, valueFormat)}
                  coverageMax={coverageMax}
                />
              )}
            </>
          ) : undefined
        }
      />
  );
  return href ? (
    <a
      href={appUrl(href)}
      target={external ? '_blank' : undefined}
      rel={external ? 'noopener noreferrer' : undefined}
      className="depictio-card-link"
      title={linkTarget ? `Open ${linkTarget.label}` : undefined}
      style={{ ...wrapperStyle, color: 'inherit', textDecoration: 'none' }}
    >
      {card}
    </a>
  ) : (
    <div style={wrapperStyle}>{card}</div>
  );
};

/** Exported so the dashboard grid can label a collapsed section's summary
 *  chips exactly the way the cards themselves are labelled. */
export function inferCardTitle(m: StoredMetadata): string {
  if (m.aggregation && m.column_name) {
    return `${capitalize(String(m.aggregation))} of ${m.column_name}`;
  }
  return String(m.column_name || 'Metric');
}

function capitalize(s: string): string {
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Exported alongside `inferCardTitle`, and for the same reason. Numbers get
 *  thousands separators and magnitude-aware rounding (`formatCardNumber`), or
 *  the card's own format (`cardNumberFormat`: its `format`, else `decimals:N`
 *  from its `decimals`, kept as written, 7.10 not 7.1, so a row of figures
 *  lines up). */
export function formatValue(v: unknown, format?: string): string | number {
  if (typeof v === 'number') return formatNumber(v, format);
  return String(v);
}
