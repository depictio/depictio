import React, { createContext, useContext, useEffect, useRef, useState } from 'react';
import { ActionIcon, Group, LoadingOverlay, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';

import { StoredMetadata } from '../../api';
import CatalogButton from './CatalogButton';
import { useEscapeClear } from './escapeClear';
import MetadataPopover from './MetadataPopover';
import FullscreenButton from './FullscreenButton';
import InspectButton from './InspectButton';
import { useInspectorControl } from './InspectorContext';
import CommentsButton from './CommentsButton';
import CurrentDataBadge from './CurrentDataBadge';
import { useCommentsControl } from './CommentsContext';
import ExportButton from './ExportButton';
import { useChromeSource, useComponentExportControl } from './ExportContext';
import { isDataVersionActive, useDataVersions } from '../../dataVersions';
import AnnotateButton from './AnnotateButton';
import { useAnnotationLayer } from '../../annotations/AnnotationLayerContext';
import { componentSupportsAnnotation } from '../../annotations/plotDecorate';
import DownloadButton from './DownloadButton';
import ResetButton from './ResetButton';
import ClearSelectionButton from './ClearSelectionButton';
import SaveGroupAction, { SaveGroupContext, SelectionHintAction } from './SaveGroupAction';
import { supportsSelectionGrouping } from '../../selection';
import { useGroupingColorVar } from '../../selectionGroups';
import { actionsFor, type ChromeAction as TypeChromeAction } from './chromeActions';
import { TILE_ACTION_STYLE } from './actionStyles';
import ComponentInfo from './ComponentInfo';
import { titleCarriesDescription } from './descriptionText';
import './chrome.css';

export { actionsFor };

/**
 * Lets a host mark up the tiles of an AI draft from outside the chrome,
 * without threading a prop through the grid, the renderer dispatch and
 * `wrapWithChrome`'s ten call sites — the same reasoning (and the same
 * shape) as `InspectorContext` next door.
 *
 * Only marks: the decisions themselves are taken in the draft banner's
 * review bar, so a tile never grows a control of its own. Mounted only by
 * the editor, and only on a dashboard the AI generated and nobody has
 * reviewed yet. A null context — the default — is the off state: the chrome
 * paints no outline, which is every other host and every promoted dashboard.
 */
export interface DraftReviewControl {
  /** Tile still awaiting a Keep / Remove decision — painted with a subtle
   *  outline so what is left to review is legible at a glance. */
  isUnreviewed?: (metadata: StoredMetadata) => boolean;
  /** Tile whose regeneration is streaming: the chrome scrims it, so the
   *  stale render is visibly not the answer yet. */
  isBusy?: (metadata: StoredMetadata) => boolean;
  /** The one tile the review bar is currently talking about. Outlined
   *  harder than the rest, so "3 / 12" has an answer on the canvas. */
  isCurrent?: (metadata: StoredMetadata) => boolean;
}

export const DraftReviewContext = createContext<DraftReviewControl | null>(null);

/** `value={null}` is the disabled state, so a host can mount this
 *  unconditionally and decide per dashboard. */
export const DraftReviewProvider: React.FC<{
  value: DraftReviewControl | null;
  children: React.ReactNode;
}> = ({ value, children }) => (
  <DraftReviewContext.Provider value={value}>{children}</DraftReviewContext.Provider>
);

export function useDraftReview(): DraftReviewControl | null {
  return useContext(DraftReviewContext);
}

/** Every action the chrome draws: the per-type ones (`actionsFor`, the table
 *  the Guide also reads), plus those that depend on the viewer rather than on
 *  the component type. */
export type ChromeAction = TypeChromeAction | 'ai' | 'comments' | 'annotate' | 'export';

export interface ComponentChromeProps {
  metadata: StoredMetadata;
  componentType: string;
  /** Title prop is ignored — renderers display their own titles. Kept for API parity. */
  title?: string;
  onResetFilter?: () => void;
  children: React.ReactNode;
  agGridApiRef?: React.RefObject<{ exportDataAsCsv: () => void } | null>;
  /** Element to fullscreen — defaults to the chrome wrapper itself. */
  fullscreenRef?: React.RefObject<HTMLDivElement | null>;
  /**
   * Additional action-icon nodes appended after the standard actions in the
   * chrome row. Editor uses this to inject the per-cell "..." edit menu so it
   * lives in the same hover cluster (single z-index, no overlap with the
   * input widget on interactive components).
   */
  extraActions?: React.ReactNode;
  /** When true, render the drag-handle action (3×3 grip). The actual drag is
   *  wired by react-grid-layout via `draggableHandle=".react-grid-dragHandle"`. */
  showDragHandle?: boolean;
  /** When true, this component is the SOURCE of an active dashboard filter
   *  (e.g. a scatter selection, a table row selection, a map polygon). A
   *  selection source then shows its clear action even without hover (see
   *  `showClear` below); an interactive control's in-row reset switches to a
   *  filled-orange style instead. */
  sourceFilterActive?: boolean;
  /** Values the tile's own selection holds, for the clear action's
   *  "Clear selection (N)" label. Omitted or 0 leaves the count out. */
  selectionCount?: number;
  /**
   * Render the action row at the density of a filter-panel row rather than of a
   * dashboard tile.
   *
   * The row floats at the component's top-right, and a tile has a corner to
   * spare there. An interactive control does not: it is a title line and its
   * input, so a `sm` ActionIcon lands on the select's chevron or the slider's
   * track. It also puts a second, larger set of icons next to the `xs` ones an
   * `InteractiveGroupCard` header already carries, which reads as two unrelated
   * toolbars stacked in a ~280px column rather than as one hierarchy.
   *
   * Only the chrome's own geometry changes — which actions exist, and what they
   * do, is unaffected. The sizing itself lives in chrome.css, because each
   * action is its own component with its own hard-coded `size`.
   */
  compact?: boolean;
  /** Tile of a draft that has not been reviewed yet: paints a subtle dashed
   *  outline (see `unreviewedOutline`). Falls back to the context. */
  unreviewed?: boolean;
  /** A regeneration for this tile is in flight: scrims the rendered
   *  component. Falls back to the context. */
  draftBusy?: boolean;
}

/** Action-row orientation per component type. Mirrors `button_configs` in
 *  `depictio/dash/layouts/edit.py:282-334` (figure/multiqc/map = vertical,
 *  everything else horizontal). */
export function orientationFor(componentType: string): 'horizontal' | 'vertical' {
  switch (componentType) {
    case 'figure':
    case 'multiqc':
    case 'map':
    case 'advanced_viz':
    case 'jbrowse':
      return 'vertical';
    default:
      return 'horizontal';
  }
}

/**
 * Per-component action chrome. Renders the wrapped component as-is and adds a
 * floating, hover-revealed action-icon row at top-right. The chrome itself is
 * background-less so the renderer's own Paper/styling shows through.
 *
 * Fullscreen: the chrome wrapper itself is the fullscreen target. The Plotly
 * div is found via querySelector inside the wrapper — no prop drilling into
 * each renderer needed.
 */
const ComponentChrome: React.FC<ComponentChromeProps> = ({
  metadata,
  componentType,
  onResetFilter,
  children,
  agGridApiRef,
  fullscreenRef: externalFullscreenRef,
  extraActions,
  showDragHandle = false,
  sourceFilterActive = false,
  selectionCount,
  compact = false,
  unreviewed,
  draftBusy,
}) => {
  const localFullscreenRef = useRef<HTMLDivElement | null>(null);
  const fullscreenRef = externalFullscreenRef ?? localFullscreenRef;

  const [isFullscreenActive, setIsFullscreenActive] = useState(false);
  // Keyboard focus on one of the row's own actions. Tracked here rather than
  // with `:has(:focus-visible)` in CSS: that selector makes the browser redo
  // style for the whole document on every DOM write, which stalled a Plotly
  // draw (one forced style pass per text measurement) for seconds.
  const [actionsKbFocus, setActionsKbFocus] = useState(false);
  useEffect(() => {
    const onChange = () => {
      setIsFullscreenActive(document.fullscreenElement === fullscreenRef.current);
    };
    document.addEventListener('fullscreenchange', onChange);
    return () => document.removeEventListener('fullscreenchange', onChange);
  }, [fullscreenRef]);

  // Prepended rather than folded into `actionsFor`, which stays a pure function
  // of the component type: whether this action exists is a property of the app
  // (is the inspector enabled?), not of the component. A null control — the
  // default when no provider is mounted — leaves the chrome exactly as it was.
  const inspector = useInspectorControl();
  const actions: ChromeAction[] = [];
  if (inspector) actions.push('inspect');
  // Same again for comments: the viewer only provides a control to users who
  // may comment (editors and owners), on every component type alike.
  const comments = useCommentsControl();
  const commentOpenCount = comments?.openCounts[metadata.index] ?? 0;
  const commentProposedCount = comments?.proposedCounts[metadata.index] ?? 0;
  const commentStaleCount = comments?.staleCounts[metadata.index] ?? 0;
  // A component with threads keeps its comments icon on screen without hover:
  // the count is the point, and a hover-only badge would hide it.
  const persistentComments =
    commentOpenCount > 0 || commentProposedCount > 0 || commentStaleCount > 0;
  if (comments) actions.push('comments');
  // Annotate mode: cartesian Plotly figures, the advanced_viz kinds whose
  // renderer wires the annotation layer, and tables with a row-id column; and
  // only when the app's annotation layer lets this user create annotations
  // and the mounted renderer reports it can capture in its current view (not
  // a 3D embedding, a multi-panel barplot tab...).
  const annotationLayer = useAnnotationLayer();
  const canAnnotateHere =
    Boolean(annotationLayer?.canAnnotate) &&
    componentSupportsAnnotation(componentType, metadata as Record<string, unknown>) &&
    Boolean(annotationLayer?.isAnnotatable(String(metadata.index)));
  const annotateActive =
    canAnnotateHere && annotationLayer?.annotate?.componentIndex === String(metadata.index);
  if (canAnnotateHere) actions.push('annotate');
  // Export / embed: a property of the app (is the export API on?) and of where
  // the tile comes from, so it is prepended from context like the two above.
  // Left out where the API has nothing to serve: a JBrowse tile is an iframe
  // onto a live server, and a tile drawn from a past version would export the
  // live dashboard under a label that says otherwise.
  const exporter = useComponentExportControl();
  const chromeSource = useChromeSource();
  const dataVersions = useDataVersions();
  const showingPast =
    isDataVersionActive(dataVersions) || Boolean(dataVersions.definitionVersionId);
  const exportTarget =
    exporter && chromeSource?.dashboardId && componentType !== 'jbrowse' && !showingPast
      ? {
          dashboardId: chromeSource.dashboardId,
          componentId: chromeSource.componentId ?? String(metadata.index),
          componentType,
          vizKind: (metadata as { viz_kind?: string | null }).viz_kind ?? null,
          title: typeof metadata.title === 'string' ? metadata.title : undefined,
          filters: chromeSource.filters,
        }
      : null;
  if (exportTarget) actions.push('export');
  // Same reasoning as `inspect`: whether this action exists is a property of
  // the component's provenance, not of its type.
  if (metadata.catalog_source) actions.push('catalog');
  // AI provenance sits next to catalog provenance: both say where the
  // component's config came from, neither depends on the component type.
  const aiPrompt =
    typeof metadata.ai_source?.prompt === 'string' ? metadata.ai_source.prompt.trim() : '';
  const aiLabel = aiPrompt ? `Authored with AI: "${aiPrompt}"` : 'Authored with AI';
  if (metadata.ai_source) actions.push('ai');
  /**
   * The author's own prose about this component, from `description` in the
   * dashboard YAML. Every renderer but advanced_viz used to drop it on the
   * floor, so a card explaining that it exists to demonstrate `filter_expr`
   * said that to nobody. Surfacing it here rather than in each renderer keeps
   * it out of the tile's own layout: a card has room for a title and a number,
   * an interactive for a label and its control, and neither can grow a
   * paragraph.
   *
   * A tile whose renderer draws a title row (a figure, a table, an advanced
   * viz) carries it there instead: a one-line subtitle and an info icon beside
   * the title open the same popover (`ComponentInfo`), so the toolbar does not
   * offer a second way in. `titleCarriesDescription` is the one predicate both
   * sides ask.
   */
  const description = typeof metadata.description === 'string' ? metadata.description.trim() : '';
  const hasDescription =
    Boolean(description) && !titleCarriesDescription(componentType, metadata);
  // Sits directly before `metadata` (always first in `actionsFor`): both answer
  // "what is this component", the prose one before the structured one.
  if (hasDescription) actions.push('description');
  actions.push(...actionsFor(componentType));

  /**
   * Whether the tile draws its clear-selection action.
   *
   * A figure, table, map, image or advanced viz selection is easy to miss, and
   * nothing else on screen says the tile is filtering the dashboard, so the
   * way out stays visible while the selection lasts. It is a slot of the action
   * row, but the one slot that escapes the hover-only default: at rest it shows
   * alone, with no row frame and the other icons hidden, and on hover the whole
   * row appears around it. It sits in the slot nearest the tile corner (first
   * in a vertical row, last in a horizontal one), so the lone icon at rest
   * stays in the corner rather than floating beside empty slots.
   *
   * An interactive control is excluded. Its frame is a title line and the
   * control itself, so a corner icon lands on the slider track or the select's
   * chevron, and its active filter is already legible in the control. It keeps
   * the in-row reset, hover-only, which turns filled-orange when revealed.
   */
  const showClear =
    sourceFilterActive && Boolean(onResetFilter) && componentType !== 'interactive';
  // Escape over the tile (or with the focus in it) does what the button does.
  const escapeHandlers = useEscapeClear(
    fullscreenRef as React.RefObject<HTMLElement | null>,
    showClear ? onResetFilter : undefined,
    componentType === 'advanced_viz' || componentType === 'jbrowse' ? String(metadata.index) : undefined,
  );
  const vertical = orientationFor(componentType) === 'vertical';

  // Draft review. The prop wins where a host can pass one; otherwise the
  // provider answers per component, and with neither this is all inert.
  const draftReview = useDraftReview();
  const isUnreviewed = unreviewed ?? draftReview?.isUnreviewed?.(metadata) ?? false;
  const isRegenerating = draftBusy ?? draftReview?.isBusy?.(metadata) ?? false;
  const isCurrentReview = draftReview?.isCurrent?.(metadata) ?? false;
  // Outline rather than border: the renderers already draw their own Paper,
  // and an outline is painted outside the box model, so a tile sized to the
  // pixel by the grid does not move. Dashed and inset for the same reason the
  // selection-capable marker is (see chrome.css). Cyan repeats
  // depictio-react-ai's AI_COLOR, which this package cannot import — react-ai
  // depends on react-core, not the reverse.
  const unreviewedOutline: React.CSSProperties = {
    // A hairline, and one shade lighter than the selection marker's: on a
    // fresh draft EVERY tile carries this, so it has to read as "not looked
    // at yet" across a whole dashboard without shouting on any one tile.
    outline: '1px dashed var(--mantine-color-cyan-3)',
    outlineOffset: '-1px',
    borderRadius: 'var(--mantine-radius-md)',
  };
  // The tile the review bar names. Solid and twice as thick, because exactly
  // one tile carries it at a time and it has to be findable on a canvas where
  // every other generated tile is already dashed.
  const currentReviewOutline: React.CSSProperties = {
    outline: '2px solid var(--mantine-color-cyan-6)',
    outlineOffset: '-2px',
    borderRadius: 'var(--mantine-radius-md)',
  };

  const renderAction = (action: ChromeAction) => {
    switch (action) {
      case 'inspect':
        if (!inspector) return null;
        return (
          <InspectButton
            key="inspect"
            componentId={metadata.index}
            active={inspector.selectedId === metadata.index}
            onInspect={inspector.select}
          />
        );
      case 'comments':
        if (!comments) return null;
        return (
          <CommentsButton
            key="comments"
            componentId={metadata.index}
            openCount={commentOpenCount}
            proposedCount={commentProposedCount}
            staleCount={commentStaleCount}
            onOpen={comments.openDrawer}
          />
        );
      case 'annotate':
        if (!canAnnotateHere || !annotationLayer) return null;
        return (
          <AnnotateButton
            key="annotate"
            active={annotateActive}
            onToggle={() =>
              annotationLayer.setAnnotate(
                annotateActive ? null : String(metadata.index),
                annotateActive ? null : 'range',
              )
            }
          />
        );
      case 'export':
        if (!exporter || !exportTarget) return null;
        return <ExportButton key="export" target={exportTarget} onOpen={exporter.open} />;
      case 'catalog':
        if (!metadata.catalog_source) return null;
        return <CatalogButton key="catalog" source={metadata.catalog_source} />;
      case 'ai':
        if (!metadata.ai_source) return null;
        return (
          // A badge, not a button: nothing to open, so like `description` the
          // tooltip is the whole payload and hover, focus and touch all reveal
          // it. The label doubles as the aria-label because Mantine's Tooltip
          // wires no aria-describedby. The icon id is a literal on purpose:
          // the icon-subset scanner reads string literals, not imports. The
          // colour repeats depictio-react-ai's AI_COLOR, which this package
          // cannot import (react-ai depends on react-core, not the reverse).
          <Tooltip
            key="ai"
            label={aiLabel}
            withArrow
            multiline
            w={260}
            openDelay={200}
            position="bottom-end"
            events={{ hover: true, focus: true, touch: true }}
          >
            <ActionIcon variant="subtle" color="cyan" size="sm" aria-label={aiLabel}>
              <Icon icon="material-symbols:auto-awesome-outline" width={16} height={16} />
            </ActionIcon>
          </Tooltip>
        );
      case 'description':
        if (!hasDescription) return null;
        return (
          <ComponentInfo
            key="description"
            description={description}
            title={typeof metadata.title === 'string' ? metadata.title : undefined}
            trigger="toolbar"
          />
        );
      case 'metadata':
        return <MetadataPopover key="metadata" metadata={metadata} />;
      case 'fullscreen':
        return <FullscreenButton key="fullscreen" fullscreenRef={fullscreenRef} />;
      case 'download':
        return (
          <DownloadButton
            key="download"
            componentType={componentType}
            metadata={metadata}
            agGridApiRef={agGridApiRef}
            fullscreenRef={fullscreenRef}
          />
        );
      case 'reset':
        // Skip reset entirely when the host didn't wire one up, and on every
        // selection source: their clear action is the standalone one drawn
        // slot of its own (see `showClear`), only while there is something to
        // clear.
        if (!onResetFilter || componentType !== 'interactive') return null;
        return (
          <ResetButton
            key="reset"
            onResetFilter={onResetFilter}
            active={sourceFilterActive}
          />
        );
    }
  };

  // Analysis mode marks the components a selection can be saved from. Derived
  // from the context rather than threaded as a prop because `wrapWithChrome`
  // has ten call sites and only four component types can ever match — and the
  // context being mounted at all is the same signal that this host is
  // interactive (see the chromeExtras comment in ComponentRenderer).
  const saveGroupApi = useContext(SaveGroupContext);
  const selectionCapable =
    Boolean(saveGroupApi?.analysisEngaged) &&
    supportsSelectionGrouping(metadata, Boolean(saveGroupApi));
  const groupingColorVar = useGroupingColorVar();

  // Flatten `extraActions` once, then split the grouping action off the front.
  // It leads the stack — above metadata and the rest — because it is the only
  // action that answers "what can I do with this component *right now*"; the
  // others are always-available utilities. Flattening fragments first is what
  // lets `<>{save}{extras}</>` from ComponentRenderer contribute separately.
  const extraChildren = React.useMemo(() => {
    const collected: React.ReactNode[] = [];
    const walk = (node: React.ReactNode) => {
      if (node == null || node === false) return;
      if (Array.isArray(node)) {
        node.forEach(walk);
        return;
      }
      if (React.isValidElement(node) && node.type === React.Fragment) {
        React.Children.forEach((node.props as { children?: React.ReactNode }).children, walk);
        return;
      }
      collected.push(node);
    };
    walk(extraActions);
    return React.Children.toArray(collected);
  }, [extraActions]);
  const isGroupingAction = (child: React.ReactNode) =>
    React.isValidElement(child) &&
    (child.type === SelectionHintAction || child.type === SaveGroupAction);
  const groupingActions = extraChildren.filter(isGroupingAction);
  const otherActions = extraChildren.filter((c) => !isGroupingAction(c));

  const wrapAction = (
    child: React.ReactNode,
    key: string,
    extraClass = '',
    tileAction?: string,
  ) => (
    <span
      key={key}
      data-tile-action={tileAction}
      // The escape from the hover-only default has to live on THIS span, not on
      // the action inside it: the rule that hides the row targets
      // `.depictio-component-actions > *`, and `opacity` applies to the whole
      // subtree, so a class on the inner button could never win.
      className={'dgl-no-drag' + extraClass}
      style={{ display: 'inline-flex', alignItems: 'center' }}
      onMouseDown={(e) => e.stopPropagation()}
      onTouchStart={(e) => e.stopPropagation()}
      onPointerDown={(e) => e.stopPropagation()}
    >
      {child}
    </span>
  );
  // The clear-selection slot, placed by orientation in the row below: the end
  // nearest the tile corner, see `showClear`.
  const clearSlot =
    showClear && onResetFilter
      ? wrapAction(
          <ClearSelectionButton onClear={onResetFilter} count={selectionCount} />,
          'clear-selection',
          ' depictio-clear-selection',
          // The Guide's legend knows it as the tile's reset.
          'reset',
        )
      : null;

  return (
    <div
      ref={fullscreenRef as React.RefObject<HTMLDivElement>}
      {...escapeHandlers}
      // Finds the component on the page by its index, wherever it is drawn —
      // a grid tile, the filter panel, a filter bar, a section pinned from
      // another tab. The dashboard search scrolls to and rings what this marks.
      data-component-index={metadata.index}
      // Its title, for a tile that names this one (a linked genome view).
      data-component-title={typeof metadata.title === 'string' ? metadata.title : undefined}
      // What the tile holds, so a chrome style can frame each kind its own way.
      data-component-type={componentType}
      className={
        'depictio-component-chrome' +
        (isFullscreenActive ? ' fullscreen-active' : '') +
        (selectionCapable ? ' depictio-selection-capable' : '')
      }
      style={{
        ...(selectionCapable
          ? ({ '--depictio-grouping-color': groupingColorVar } as React.CSSProperties)
          : {}),
        ...(isCurrentReview
          ? currentReviewOutline
          : isUnreviewed
            ? unreviewedOutline
            : {}),
      }}
    >
      <Group
        gap={compact ? 2 : 4}
        className={
          'depictio-component-actions' +
          (vertical ? ' depictio-actions-vertical' : '') +
          // Cards only: the top-right corner is where a card draws its value's
          // icon, so the row moves to the quiet bottom edge. Still horizontal.
          (componentType === 'card' ? ' depictio-actions-bottom' : '') +
          // No backdrop pinned on without hover: the two slots that stay
          // visible (the analysis marker, the clear-selection action) carry
          // their own `light` tint, and a pinned backdrop framed the row's
          // empty slots around them.
          (compact ? ' is-compact' : '')
        }
        wrap="nowrap"
        data-kb-focus={actionsKbFocus || undefined}
        onFocus={(e: React.FocusEvent<HTMLElement>) => {
          if (e.target.matches(':focus-visible')) setActionsKbFocus(true);
        }}
        onBlur={() => setActionsKbFocus(false)}
      >
        {vertical && clearSlot}
        {/* Grouping action first (after the grip, which stays where authors
         * expect it): the analysis marker / save-as-group action belongs above
         * metadata, not buried at the end of the utility icons. */}
        {groupingActions.map((child, i) =>
          wrapAction(
            child,
            `grouping-${i}`,
            child != null && React.isValidElement(child) && child.type === SelectionHintAction
              ? ' depictio-selection-hint'
              : '',
            'group',
          ),
        )}
        {/* Drag handle sits alongside the other action icons. drag is gated
         * via `draggableHandle=".react-grid-dragHandle"` on the GridLayout;
         * non-handle icons stop propagation to prevent accidental drag. */}
        {showDragHandle && (
          // Wrapped in a span so it sits as the same kind of flex child as
          // the other action icons; the wrapper itself carries the
          // `react-grid-dragHandle` class so a mousedown anywhere on it (or
          // its descendants) is recognised by react-grid-layout's
          // draggableHandle selector. NO stopPropagation here — drag MUST
          // bubble up.
          <span
            className="react-grid-dragHandle depictio-drag-handle"
            data-tile-action="drag"
            style={{ display: 'inline-flex', alignItems: 'center' }}
          >
            <ActionIcon
              variant="subtle"
              color={TILE_ACTION_STYLE.drag.color}
              size="sm"
              aria-label={TILE_ACTION_STYLE.drag.label}
              tabIndex={-1}
            >
              <Icon icon={TILE_ACTION_STYLE.drag.icon} width={16} height={16} />
            </ActionIcon>
          </span>
        )}
        {actions.map((a) => {
          // Render first and skip actions that produce nothing (e.g. `reset`
          // with no `onResetFilter`). Emitting an empty wrapper span would
          // leave a `gap`-sized hole in the row, so any following icon (the
          // Load-All toggle) looks detached / misaligned from the rest.
          const node = renderAction(a);
          if (!node) return null;
          const isPersistentComments = a === 'comments' && persistentComments;
          const isActiveAnnotate = a === 'annotate' && annotateActive;
          return (
            <span
              key={a}
              // Names the action for anything pointing at it from outside
              // the row (the Guide's legend rings the icon it describes).
              // The renderers' own actions carry the same attribute.
              data-tile-action={a}
              className={
                'dgl-no-drag' +
                (isPersistentComments ? ' depictio-comments-persistent' : '') +
                (isActiveAnnotate ? ' depictio-annotate-active' : '')
              }
              style={{ display: 'inline-flex', alignItems: 'center' }}
              onMouseDown={(e) => e.stopPropagation()}
              onTouchStart={(e) => e.stopPropagation()}
              onPointerDown={(e) => e.stopPropagation()}
            >
              {node}
            </span>
          );
        })}
        {/* Per-child wrap so each extra action becomes its own flex item in
         *  the chrome row (= one cell in the vertical column for figure /
         *  map / multiqc / advanced_viz). Wrapping all extras in a single
         *  span would force them to share one slot and break the vertical
         *  orientation. */}
        {otherActions.map((child, i) => wrapAction(child, `extra-${i}`))}
        {!vertical && clearSlot}
      </Group>
      {/* The tile is being rewritten server-side: what is on screen is the
       *  previous answer, so it is scrimmed rather than left to look current.
       *  Sits under the action row's z-index so the chrome stays reachable. */}
      <LoadingOverlay
        visible={isRegenerating}
        zIndex={1050}
        overlayProps={{ blur: 1 }}
        loaderProps={{ size: 'sm', color: 'cyan' }}
      />
      {children}
      {/* Pinned at the bottom-left, out of the action row: a hover-only badge
       *  would let the tile pass for the past at rest, and the top-left is
       *  where a figure draws its title. Renders nothing on live data. */}
      <span className="depictio-current-data-badge dgl-no-drag">
        <CurrentDataBadge componentType={componentType} />
      </span>
    </div>
  );
};

export default ComponentChrome;
