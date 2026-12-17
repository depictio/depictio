import React, { createContext, Suspense, lazy, useState } from 'react';
import { ActionIcon, Divider, Group, Popover, Stack, Text } from '@mantine/core';
import { Icon } from '@iconify/react';

// Lazy, matching `MapDataButton`: AG Grid is ~250kB plus its own stylesheets,
// and this module is now also reached from the (otherwise grid-free) map path,
// where a static import would drag the whole vendor-aggrid chunk onto a
// dashboard that never opens a table. Mantine unmounts a closed dropdown, so it
// resolves on first open and never otherwise.
const DataGridBody = lazy(() => import('../data/DataGridBody'));
import type { DataGridSelection, TierAnnotation } from '../data/DataGridBody';
import DataGridModal from '../data/DataGridModal';
import type { LoadAllState } from '../chrome/LoadAllButton';
import { useFullscreenPortalTarget } from '../chrome/useFullscreenPortalTarget';
import { TILE_ACTION_STYLE } from '../chrome/actionStyles';
import { useZoomSyncMember } from '../../highlight/zoomSync';
import { VizControlsGrid } from './controls/VizControls';
import type { OpenLocusReader } from '../jbrowse/locusForAction';

/**
 * Bridges the per-renderer Settings + Show-data popovers into ComponentChrome's
 * `extraActions` slot — that way the ActionIcons sit in the same hover-revealed
 * row as metadata/fullscreen/download/reset and match their Mantine styling:
 * size=sm, and the cluster's subtle-at-rest / filled-when-engaged pair, so a
 * popover that is open reads as open. Not floating in the panel header.
 *
 * Wiring:
 *  - AdvancedVizDispatch holds the published payload and renders an
 *    <AdvancedVizExtrasProvider> around the renderer.
 *  - AdvancedVizFrame, when given controls / dataRows, calls
 *    `publish(payload)` — the raw fields, not finished JSX, so the inspector
 *    can present the same content docked.
 *  - AdvancedVizDispatch builds the two Popovers from that payload and passes
 *    them to chrome's `extraActions` slot.
 *
 * The popovers themselves use Mantine's Floating-UI-backed Popover which
 * portals the dropdown to document.body — so even when the chrome action
 * row fades out on mouseleave (the action row is opacity-gated), an OPEN
 * dropdown stays visible. Closing requires a click outside (closeOnClickOutside).
 */

/**
 * What a framed renderer publishes about itself.
 *
 * Structured rather than pre-wrapped JSX: the dispatch builds the popovers out
 * of it, and the inspector builds docked tabs out of the same fields. Publishing
 * finished popovers, as this did originally, left the inspector nothing it could
 * re-present.
 */
export interface AdvancedVizExtrasPayload {
  /** Tier-2 settings JSX, rendered bare in a tab or inside the settings popover. */
  controls?: React.ReactNode;
  /**
   * The encoding tier (axes, colour-by, normalise, rank, run button), split
   * out from the cosmetic `controls` so a surface can present the two
   * differently: the frame draws it inline under `controls_placement: header`,
   * the inspector lists it first, and the popover keeps it above the cosmetic
   * tier when nothing has been pinned out.
   */
  primaryControls?: React.ReactNode;
  data?: {
    rows: Record<string, unknown[]>;
    columns?: string[];
    tierAnnotation?: TierAnnotation;
  };
  /** Column of `data.rows` identifying a drawn point, when the tile's plot and
   *  table share a highlight (see `highlight/`). */
  highlightColumn?: string;
  /** The renderer drew nothing: the filters leave it no data. A split hides
   *  such a panel (an empty "Other" says nothing) unless every panel is. */
  empty?: boolean;
  /** The frame shows the controls docked beside or above the plot, so the
   *  chrome row offers a toggle for them rather than a popover. */
  docked?: boolean;
  /** The tile follows and leads zoom sync: the row offers its switch. */
  zoomSync?: boolean;
  /** Reduced-sampling state, when the renderer can expand to the full view.
   *  Shaped as `LoadAllState` so the dispatch can hand it straight to
   *  `LoadAllButton`. */
  reduction?: LoadAllState;
  /** A genomic tile says where it is looking (its last clicked point, its
   *  visible window), read when the "Open in genome browser" action is used.
   *  Stable across renders: the dispatch holds the payload in state. */
  openLocus?: OpenLocusReader;
}

type Publisher = (payload: AdvancedVizExtrasPayload | null) => void;

export const AdvancedVizExtrasContext = createContext<Publisher | null>(null);

/** How many rows of panels the tile holds when it is split into small
 *  multiples. Every panel reports the height one whole figure needs, and the
 *  panels then share the tile: without this scale each row got a fraction of
 *  what its legend and strips need, and the figure drew over itself. */
export const SplitRowsContext = createContext<number>(1);

/** True inside a panel of a split. Panels are read side by side, so a figure
 *  keeps what they compare (the value axis) the same across them and trades
 *  its side legend for one under the bars, which leaves them the width. */
export const InSplitPanelContext = createContext<boolean>(false);

interface ProviderProps {
  children: React.ReactNode;
  /** Receives the latest payload the framed renderer wants to publish. */
  onChange: Publisher;
}

export const AdvancedVizExtrasProvider: React.FC<ProviderProps> = ({ children, onChange }) => (
  <AdvancedVizExtrasContext.Provider value={onChange}>{children}</AdvancedVizExtrasContext.Provider>
);

interface SettingsPopoverProps {
  controls: React.ReactNode;
  /** Drawn at the right of the header: the placement picker, so the
   *  controls can be pinned into the tile from where they are read. */
  headerAction?: React.ReactNode;
}

export const AdvancedVizSettingsPopover: React.FC<SettingsPopoverProps> = ({ controls, headerAction }) => {
  // Tooltip wraps Popover.Target's child via a sibling span — putting Tooltip
  // *inside* Popover.Target wraps the ActionIcon, which breaks Mantine's
  // ref-forwarding and produces a multi-click open bug (the click-outside
  // detector sees the cloned wrapper as "outside" and closes the popover on
  // the very mousedown that opened it). Native HTML `title` keeps a hover
  // label without an extra wrapper.
  //
  // closeOnClickOutside is disabled here because the controls inside the
  // dropdown include Mantine Selects whose own dropdown menus are portaled
  // to document.body — clicking those was firing the outer popover's
  // "click outside" detector and closing Settings before `onChange` could
  // commit (so users couldn't change the embedding compute method). The
  // popover can still be dismissed by clicking the settings icon again
  // (Mantine toggles on target click), pressing Escape, or via the
  // explicit close-X button in the dropdown header.
  //
  // Controlled `opened` state so the in-dropdown close-X can dismiss it;
  // also keeps Mantine's target-click toggle working.
  const [opened, setOpened] = useState(false);
  // Portaled into the fullscreen element when there is one, otherwise Mantine's
  // default. Without this the dropdown is painted outside the browser's top
  // layer and a fullscreen figure's Settings cannot be used at all.
  const portalTarget = useFullscreenPortalTarget();
  return (
    <Popover
      position="bottom-end"
      shadow="md"
      withArrow
      closeOnClickOutside={false}
      closeOnEscape
      opened={opened}
      onChange={setOpened}
      portalProps={{ target: portalTarget }}
    >
      <Popover.Target>
        <ActionIcon
          variant={opened ? 'filled' : 'subtle'}
          color={TILE_ACTION_STYLE.settings.color}
          size="sm"
          aria-label={TILE_ACTION_STYLE.settings.label}
          title={TILE_ACTION_STYLE.settings.label}
          data-tile-action="settings"
          onClick={() => setOpened((v) => !v)}
        >
          <Icon icon={TILE_ACTION_STYLE.settings.icon} width={16} height={16} />
        </ActionIcon>
      </Popover.Target>
      {/* Capped and scrolled: a renderer with a dozen controls (sashimi has
          region, zoom, three track heights, per-annotation colours, labels)
          builds a dropdown taller than the window, and Mantine then floats it
          past the top edge with its first sections unreachable. The header
          stays out of the scroller so the close button is always in reach. */}
      <Popover.Dropdown p="sm" style={{ minWidth: 320, maxWidth: 420 }}>
        <Stack gap="xs" style={{ maxHeight: 'min(70vh, 560px)' }}>
          <Group justify="space-between" wrap="nowrap" gap="xs">
            <Text size="xs" fw={600} c="dimmed">
              Controls
            </Text>
            <Group gap={6} wrap="nowrap">
              {headerAction}
              <ActionIcon
                variant="subtle"
                size="xs"
                color="gray"
                aria-label="Close viz controls"
                title="Close"
                onClick={() => setOpened(false)}
              >
                <Icon icon="tabler:x" width={14} height={14} />
              </ActionIcon>
            </Group>
          </Group>
          <Divider />
          <div
            style={{
              overflowY: 'auto',
              overflowX: 'hidden',
              // A flex child scrolls only once it is allowed to shrink below
              // its content height.
              minHeight: 0,
              // Room for the scrollbar so it never sits on top of a slider
              // thumb or a colour swatch.
              paddingRight: 6,
            }}
          >
            <VizControlsGrid layout="column">{controls}</VizControlsGrid>
          </div>
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
};

/** The settings icon of a tile whose controls are docked: folds the panel
 *  away and back, filled while it shows. */
export const AdvancedVizDockToggle: React.FC<{ open: boolean; onToggle: () => void }> = ({
  open,
  onToggle,
}) => (
  <ActionIcon
    variant={open ? 'filled' : 'subtle'}
    color={TILE_ACTION_STYLE.settings.color}
    size="sm"
    aria-label={open ? 'Hide viz controls' : 'Show viz controls'}
    aria-pressed={open}
    title={open ? 'Hide viz controls' : 'Show viz controls'}
    data-tile-action="settings"
    onClick={onToggle}
  >
    <Icon icon={TILE_ACTION_STYLE.settings.icon} width={16} height={16} />
  </ActionIcon>
);

/**
 * This tile's zoom sync switch, in its row (see highlight/zoomSync.ts): filled
 * while the tile zooms with the other synced tiles. Hidden until the tile has
 * registered (nothing to sync with outside a dashboard view, or an axis the
 * sync cannot follow).
 */
export const AdvancedVizZoomSyncToggle: React.FC<{ index: string }> = ({ index }) => {
  const { available, member, setMember } = useZoomSyncMember(index);
  if (!available) return null;
  const label = member ? 'Stop syncing zoom' : TILE_ACTION_STYLE.zoomSync.label;
  return (
    <ActionIcon
      variant={member ? 'filled' : 'subtle'}
      size="sm"
      aria-label={label}
      aria-pressed={member}
      title={label}
      data-tile-action="zoom-sync"
      onClick={() => setMember(!member)}
    >
      <Icon icon={TILE_ACTION_STYLE.zoomSync.icon} width={16} height={16} />
    </ActionIcon>
  );
};

export type { TierAnnotation } from '../data/DataGridBody';

interface DataPopoverProps {
  dataRows: Record<string, unknown[]>;
  dataColumns?: string[];
  tierAnnotation?: TierAnnotation;
  /** Ticks the rows of the highlighted points; see `highlight/`. */
  selection?: DataGridSelection;
  /** Whether the table is floating (`FloatingDataTable`) right now. While it is,
   *  the icon stands for it: filled, and a click puts the table away. */
  floating?: boolean;
  /** Present when the tile can float its table: adds the button that does. */
  onFloatingChange?: (open: boolean) => void;
}

/** The columns actually rendered, in order. Shared so the popover can decide
 *  whether to render an icon at all without duplicating the fallback rule. */
function resolveDataColumns(
  dataRows: Record<string, unknown[]>,
  dataColumns?: string[],
): string[] {
  return (dataColumns?.filter((c) => c in dataRows) ?? Object.keys(dataRows)) as string[];
}

/**
 * Popover wrapper around `DataGridBody` — the fallback surface whenever the
 * inspector is disabled, which docks the same grid in a tab instead.
 *
 * closeOnClickOutside is disabled because AG Grid's column menu and filter
 * operator dropdown ("contains", "equals", …) render in their own portal at
 * document.body level. When users clicked those, the outside-click detector saw
 * them as outside and closed the table: the dropdown flashed for ~100ms before
 * everything disappeared, and sorting / filtering became impossible. Dismiss via
 * the close button in the table's header, the icon (toggle), or Escape.
 */
export const AdvancedVizDataPopover: React.FC<DataPopoverProps> = ({
  dataRows,
  dataColumns,
  tierAnnotation,
  selection,
  floating = false,
  onFloatingChange,
}) => {
  // Controlled so the table's own close button can reach it; Mantine only
  // attaches its toggle to the target while uncontrolled, hence the onClick.
  const [opened, setOpened] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const portalTarget = useFullscreenPortalTarget();

  // Hide the icon outright when there is nothing behind it. Unlike the map's
  // popover, whose data only arrives once opened, this one is handed its rows
  // up front - so an icon with no rows behind it is just a dead affordance.
  if (resolveDataColumns(dataRows, dataColumns).length === 0) return null;

  const close = () => {
    setOpened(false);
    setExpanded(false);
  };
  const grid = (
    <Suspense fallback={null}>
      <DataGridBody
        dataRows={dataRows}
        dataColumns={dataColumns}
        tierAnnotation={tierAnnotation}
        selection={selection}
        onClose={close}
        expanded={expanded}
        onToggleExpand={() => setExpanded((v) => !v)}
        onDetach={
          onFloatingChange
            ? () => {
                close();
                onFloatingChange(true);
              }
            : undefined
        }
      />
    </Suspense>
  );

  return (
    <>
      <Popover
        position="bottom-end"
        shadow="md"
        withArrow
        closeOnClickOutside={false}
        closeOnEscape
        opened={opened && !expanded && !floating}
        onChange={setOpened}
        portalProps={{ target: portalTarget }}
      >
        <Popover.Target>
          <ActionIcon
            variant={opened || floating ? 'filled' : 'subtle'}
            color={TILE_ACTION_STYLE.data.color}
            size="sm"
            aria-label={floating ? 'Close the floating data table' : 'Show underlying data'}
            title={floating ? 'Close the floating data table' : TILE_ACTION_STYLE.data.label}
            data-tile-action="data"
            onClick={() => (floating ? onFloatingChange?.(false) : setOpened((v) => !v))}
          >
            <Icon icon={TILE_ACTION_STYLE.data.icon} width={16} height={16} />
          </ActionIcon>
        </Popover.Target>
        <Popover.Dropdown
          p="sm"
          style={{
            width: 'min(820px, 88vw)',
            // Cap the dropdown so it never extends past the viewport;
            // overflow:auto lets users scroll the whole popover when the grid
            // pushes content below the bottom of the screen.
            maxHeight: '85vh',
            overflow: 'auto',
          }}
        >
          {expanded ? null : grid}
        </Popover.Dropdown>
      </Popover>
      {/* Mounted only while enlarged: a closed modal still leaves a portal
          behind, which a fullscreen tile lays out as a child. */}
      {opened && expanded ? (
        <DataGridModal opened onClose={close}>
          {grid}
        </DataGridModal>
      ) : null}
    </>
  );
};
