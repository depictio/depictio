/*
 * EditorApp — React SPA root for the editor experience.
 *
 * Data flow:
 *   1. Mount → fetchDashboard(id) + fetchAllDashboards({ familyOf: id }) in parallel.
 *   2. Filter state changes → debounced bulkComputeCards (same as App.tsx).
 *   3. Layout drag (left or right panel) → debounced 500ms POST to
 *      /depictio/api/v1/dashboards/save/{id} with the FULL DashboardData,
 *      mutating only `left_panel_layout_data` / `right_panel_layout_data`.
 *   4. Delete → strip from `stored_metadata` + both layout arrays, POST same
 *      endpoint, then re-fetch dashboard.
 *
 * Cross-app navigation URLs:
 *   - Edit component:   /dashboard-edit/{dashboardId}/component/edit/{componentId}
 *   - Add component:    /dashboard-edit/{dashboardId}/component/add/{newUuid}
 *   - Read-only viewer: /dashboard/{dashboardId}
 *   - Editor:           /dashboard/{dashboardId}/edit
 *
 * TODO (post-MVP): factor shared data-loading into a `useDashboardState` hook
 * so App.tsx and EditorApp.tsx don't drift. For now we duplicate the
 * fetch/debounce wiring deliberately to keep `App.tsx` untouched.
 */
import React, {
  useEffect,
  useState,
  useCallback,
  useRef,
  useMemo,
} from 'react';
import {
  ActionIcon,
  Anchor,
  Badge,
  Button,
  Center,
  Group,
  Text,
  Loader,
  Box,
  Paper,
  Stack,
  Title,
  Tooltip,
  useComputedColorScheme,
} from '@mantine/core';
import { useDisclosure, useMediaQuery } from '@mantine/hooks';
import { notifications } from '@mantine/notifications';
import { Icon } from '@iconify/react';
import { useSidebarOpen } from './hooks/useSidebarOpen';
import { readCachedTabFamily, writeCachedTabFamily } from './hooks/tabFamilyCache';
import { useContentScaleStyle } from './hooks/useUiScalePref';
import TabLinkProvider from './chrome/TabLinkProvider';
import GenomeBrowserTargetProvider from './chrome/GenomeBrowserTargetProvider';
import { setContentWidthScope, useContentMaxWidth } from './hooks/useContentWidthPref';
import { useFilterPanelOpen } from './hooks/useFilterPanelOpen';
import { FILTER_PANEL_WIDTH_VAR, useFilterPanelWidth } from './hooks/useFilterPanelWidth';
import { useCurrentUser } from './hooks/useCurrentUser';
import { isDashboardOwner } from './lib/dashboardOwnership';
import { FILTER_PANEL_RESIZER_WIDTH } from './components/FilterPanelResizer';
import Inspector from './chrome/inspector/Inspector';
import { useInspectorChrome } from './chrome/inspector/useInspectorChrome';
import InspectorProviders from './chrome/inspector/InspectorProviders';
import type { Layout } from 'react-grid-layout';
import 'react-grid-layout/css/styles.css';
import 'react-resizable/css/styles.css';

import {
  fetchDashboard,
  fetchAllDashboards,
  bulkComputeCards,
  hasLiveValues,
  AlwaysSelectedPickers,
  ScopeBanner,
  scopeUnits,
  canCopyToTab,
  canHighlight,
  copyComponentToTab,
  createTab,
  deleteTab,
  groupTabs,
  highlightOnTab,
  reorderTabs,
  tabDisplayName,
  tabLinkKey,
  tabGroupNames,
  updateTab,
  DashboardGrid,
  FilterPanel,
  TopPanel,
  stripBoxPrefix,
  mergeFiltersBySource,
  enrichFilterWithDcId,
  useDataCollectionUpdates,
  RealtimeIndicator,
  useRealtimeJournal,
  batchIdsFromPayload,
  authFetch,
  ChromeButton,
  uploadDashboardLogo,
  updateDashboardAppearance,
  useMapPanel,
  useCrossTabComponents,
  PersistentSectionsHost,
  MapPanelControl,
  MapPanelDock,
  MapPanelSurface,
  partitionFloating,
  isFloatingComponent,
  FILTER_PANEL_RAIL_WIDTH,
  countActiveFilters,
  readEditorFilters,
  writeEditorFilters,
  useSelectionGroups,
  useArmAnalysisOnCompare,
  withShared,
  annotationColumnBudget,
  labelScope,
  useCategoricalColumns,
  cardBulkOptions,
  useColorByColumnRender,
  resolveGroupRender,
  SelectionGroupsPanel,
  SaveGroupContext,
  BrandScope,
  buildGuideModel,
  resolveGuideSettings,
  CategoryColorsContext,
  TabColorContext,
  barSectionNames,
  filtersInScope,
  hasSectionBar,
  isBarMember,
  isBarSection,
  isStripSection,
  mergeFilterScopes,
  planScopedRequests,
  sectionFilterScopes,
  AdvancedVizConfigDraftProvider,
  AdvancedVizPlacementDefaultProvider,
  DataVersionProvider,
  HttpStatusError,
  dataVersionBody,
  dataPinBody,
  fetchDashboardVersion,
  isExcludeFilter,
  fetchDashboardChanges,
  panelsFromGroups,
  panelsForGrouping,
  buildAnalysisState,
  isCurrentDataOnlyType,
  isHttpStatus,
  DATA_VERSION_GONE_EVENT,
  HighlightProvider,
  appUrl,
  appPathname,
} from 'depictio-react-core';
import type {
  DataVersionGoneDetail,
  DataVersionPins,
  DashboardData,
  DashboardPermissions,
  DashboardSummary,
  BrandTheme,
  FilterScopes,
  FilterSectionSpec,
  PersistentSection,
  InteractiveFilter,
  StoredMetadata,
  RealtimeMode,
  ActiveHighlight,
  RealtimeJournalEntry,
  GroupRenderState,
  ControlsPlacement,
  BulkComputeOptions,
} from 'depictio-react-core';
import { canResetAnalysis } from 'depictio-react-core';

import GridItemEditOverlay from './components/GridItemEditOverlay';
import SectionModal from './components/sections/SectionModal';
import GroupingHeaderControl, {
  ANALYSIS_PANEL_WIDTH_PX,
} from './components/GroupingHeaderControl';
import AnnotationPanel from './components/annotations/AnnotationPanel';
import MetadataHeaderControl, {
  useMetadataPanelWidth,
} from './components/annotations/MetadataHeaderControl';
import { useAnnotationTables } from './components/annotations/useAnnotationTables';
import { useGroupRowCounts } from './components/annotations/useGroupRowCounts';
import { useGroupingSource } from './components/annotations/useGroupingSource';
import {
  defaultAnnotationTable,
  warmAnnotationTable,
} from './components/annotations/annotationTableRead';
import {
  type AnnotationStorage,
  useDashboardAnnotations,
} from './components/annotations/useDashboardAnnotations';
import SectionsModal from './components/sections/SectionsModal';
import { applySectionOp, groupWith, sectionsFor } from './components/sections/sectionMutations';
import type { SectionKind, SectionOp } from './components/sections/sectionMutations';
import { Sidebar, RunParametersHost, SettingsDrawer, TabIntro, TabModal, tabIntroShown } from './chrome';
import type { HeaderAction } from './chrome/Header';
import ShellHost from './chrome/shell/ShellHost';
import DashboardLoadError from './chrome/DashboardLoadError';
import type { FilterPanelOptions } from './chrome/shell/types';
import type { TabDefaults, TabModalSubmitPayload } from './chrome';
import { useChromeVariant } from './chrome/variants';
import { useTabGroupActions } from './chrome/useTabGroupActions';
import ComponentVersionModal from './versions/ComponentVersionModal';
import DataVersionPanel from './versions/DataVersionPanel';
import VersionHistoryPanel, { type RestoreOutcome } from './versions/VersionHistoryPanel';
import { useVersionHistory } from './versions/useVersionHistory';
import { useChangesSinceEnabled } from './hooks/useChangesSinceEnabled';
import ChangeMarksProvider from './changes/ChangeMarksProvider';
import ChangesHeaderButton from './changes/ChangesHeaderButton';
import type { NewsSplit } from './changes/newsSplit';
import DataVersionBanner from './versions/DataVersionBanner';
import type { PinnedLabel } from './versions/dataVersionStatus';
import { useDataVersionStatus } from './versions/useDataVersionStatus';
import { collectDataCollections } from './versions/useDatasetHistories';
import NotesFooter from './components/NotesFooter';
import { dashboardHref } from './dashboards/lib/dashboardLinks';
import './chrome/chrome.css';
import { usePageTitle } from './branding';
import { DashboardGuide, useGuideRoute } from './guide';
import { DashboardSpotlight } from './spotlight';
import { focusComponent as focusSpotlightTile } from './spotlight/focus';
import { useLayoutOverride } from './layoutOverride';
import type { GuideAuthorSettings, SettingsSectionKey } from './chrome/SettingsDrawer';
import { focusComponent } from './lib/focusComponent';

const API_BASE = appUrl('/depictio/api/v1');
const SAVE_DEBOUNCE_MS = 500;

/** Analysis and Metadata share the right edge: the Drawer slide (250 ms) and a
 *  margin, before the second one opens. */
const RIGHT_PANEL_SWAP_MS = 280;

/**
 * Dash app base — the component add/edit pages live in the Dash editor on a
 * different port than the FastAPI-served React SPA. In dev: 5122 (Dash) vs
 * 8122 (FastAPI). In production both are typically behind one reverse proxy
 * and same-origin routing works; in that case the env var is empty and we
 * fall back to the current origin.
 */
function dashOrigin(): string {
  const env = (import.meta as unknown as { env?: Record<string, string> }).env;
  if (env?.VITE_DASH_ORIGIN) return env.VITE_DASH_ORIGIN.replace(/\/$/, '');
  // Dev convention: same hostname, port 5122.
  if (
    typeof window !== 'undefined' &&
    window.location.hostname &&
    window.location.port === '8122'
  ) {
    return `${window.location.protocol}//${window.location.hostname}:5122`;
  }
  return '';
}

/** Local POST wrapper for layout/component persistence. Surfaces the response
 *  body on failure so callers can debug 422 validation errors at the console.
 *  Pass `forceScreenshot=true` for an explicit Save click — the backend bypasses
 *  its 1h auto-save debounce and re-queues a fresh thumbnail. Auto-saves should
 *  omit it so drag/resize/rename bursts don't overwhelm the celery worker.
 *
 *  Goes through ``authFetch`` rather than a hand-rolled Authorization header:
 *  an editor session routinely outlives the 1h access token, and a bare header
 *  read from localStorage would make every autosave 401 ("Invalid token") with
 *  nothing to refresh it — silently dropping the user's work. ``authFetch``
 *  refreshes near expiry and retries once on a 401. */
async function saveDashboard(
  dashboardId: string,
  dashboardData: DashboardData,
  opts: { forceScreenshot?: boolean } = {},
): Promise<void> {
  const url = opts.forceScreenshot
    ? `${API_BASE}/dashboards/save/${dashboardId}?force_screenshot=true`
    : `${API_BASE}/dashboards/save/${dashboardId}`;
  const res = await authFetch(url, {
    method: 'POST',
    body: JSON.stringify(dashboardData),
  });
  if (!res.ok) {
    const text = await res.text().catch(() => '');
    throw new Error(`Failed to save dashboard: ${res.status} ${text}`);
  }
}

type SaveStatus = 'idle' | 'saving' | 'saved' | 'error';

/**
 * The "…" a section header carries in the editor.
 *
 * One mark for "this section's settings" wherever a section is drawn — the
 * grid, the filter panel, and a section fanned out from another tab, which
 * differ only in where the click leads and in what the tooltip says.
 */
const SectionActionButton: React.FC<{
  label: string;
  ariaLabel?: string;
  onActivate: () => void;
}> = ({ label, ariaLabel = 'Edit section', onActivate }) => (
  <Tooltip label={label} withArrow multiline w={240}>
    <ActionIcon
      size="sm"
      variant="subtle"
      color="gray"
      aria-label={ariaLabel}
      data-testid="section-edit-actions"
      onClick={(e) => {
        e.stopPropagation();
        onActivate();
      }}
    >
      <Icon icon="mdi:dots-vertical" width={16} />
    </ActionIcon>
  </Tooltip>
);

const EditorApp: React.FC = () => {
  const [dashboard, setDashboard] = useState<DashboardData | null>(null);
  // Seeded like the viewer's (see `tabFamilyCache`), so the tab rail is drawn
  // before the dashboard lands. Every tab write refetches it from the server.
  const [allDashboards, setAllDashboards] = useState<DashboardSummary[]>(() =>
    readCachedTabFamily(extractDashboardId()),
  );
  const [error, setError] = useState<string | null>(null);
  // What the dashboard fetch threw, kept as thrown so the error page can tell a
  // missing dashboard from a refused one from a server that is down.
  const [loadFailure, setLoadFailure] = useState<{ error: unknown } | null>(null);
  // Bumped by "Try again": the load effect depends on it.
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  // Seed synchronously from the per-tab store so a builder round-trip (add or
  // edit a component — a full page navigation) comes back with the filters
  // still active and every tile's FIRST fetch already filtered (#196). An
  // effect-time hydrate would let the grid fetch once unfiltered first, which
  // is exactly the bug this fixes.
  const [filters, setFilters] = useState<InteractiveFilter[]>(() => {
    const id = extractDashboardId();
    return id ? readEditorFilters(id) : [];
  });
  const [cardValues, setCardValues] = useState<Record<string, unknown>>({});
  const [cardSecondaryValues, setCardSecondaryValues] = useState<
    Record<string, Record<string, unknown>>
  >({});
  const [cardsLoading, setCardsLoading] = useState(false);
  const [saveStatus, setSaveStatus] = useState<SaveStatus>('idle');
  const [mobileOpened, { toggle: toggleMobile }] = useDisclosure(false);
  const [settingsOpened, { open: openSettings, close: closeSettings }] = useDisclosure(false);
  const [searchOpened, { open: openSearch, close: closeSearch }] = useDisclosure(false);
  // The section the settings open on when something asks for one (the Guide's
  // "Open Your view"); unset, they open on the one last visited.
  const [settingsSection, setSettingsSection] = useState<SettingsSectionKey | undefined>();
  const openSettingsAt = useCallback(
    (section?: SettingsSectionKey) => {
      setSettingsSection(section);
      openSettings();
    },
    [openSettings],
  );
  const contentScaleStyle = useContentScaleStyle();
  const contentMaxWidth = useContentMaxWidth();
  // Bumped after a plot_theme save lands so figure components refetch and pick
  // up the new dashboard-level template/colorway (the server reads plot_theme
  // from the DB at render time, so the request body doesn't change).
  const [plotThemeTick, setPlotThemeTick] = useState(0);
  const [sectionsOpened, { open: openSections, close: closeSections }] = useDisclosure(false);
  /** The one add/edit dialog. `fromManager` is what sends the user back to the
   *  Sections manager on close — the manager closes while this is open rather
   *  than stacking two dialogs. */
  const [sectionModal, setSectionModal] = useState<{
    open: boolean;
    kind: SectionKind;
    target: FilterSectionSpec | null;
    fromManager: boolean;
  }>({ open: false, kind: 'grid', target: null, fromManager: false });
  const {
    user: currentUser,
    loading: userLoading,
    inspectorEnabled,
    isSingleUserMode,
  } = useCurrentUser();
  // `control` is null while the flag is off, so no provider value reaches the
  // component chrome and no inspect action is rendered anywhere.
  const { control: inspectorControl, aside: inspectorAside } =
    useInspectorChrome(inspectorEnabled);
  // Tab modal state — `mode` decides between create vs edit. `target` is the
  // tab being edited (or null for create). `submitting` blocks Save while a
  // request is in flight.
  const [tabModalState, setTabModalState] = useState<{
    open: boolean;
    mode: 'create' | 'edit';
    target: DashboardSummary | null;
    submitting: boolean;
    /** Create mode: the Group the new tab is prefilled with. */
    group?: string | null;
  }>({ open: false, mode: 'create', target: null, submitting: false });

  const dashboardId = extractDashboardId();

  // Saved selection groups — same hook and same storage key as the viewer, so
  // groups made in one mode are visible in the other. Groups stay out of the
  // `filters` state and are composed in only where data is fetched. Scoped to
  // the dashboard FAMILY (parent id) so groups carry across tabs — see App.tsx.
  const groupingScopeId = useMemo(() => {
    if (!dashboard) return undefined;
    const parent = dashboard.parent_dashboard_id as string | null | undefined;
    const id = parent || dashboard.dashboard_id || dashboardId;
    return id ? String(id) : undefined;
  }, [dashboard, dashboardId]);
  const groupsApi = useSelectionGroups(groupingScopeId);
  // "What's new" views (#1397), as in App.tsx: virtual New / Seen before
  // groups that stand in for the author's own while Split / Overlay is on.
  // Display state only, never stored: it reaches the figures and cards through
  // `groupRender`, `bulkOptions` and `combinedFilters`, and none of those is
  // part of the saved document (`filters` and `groupsApi` stay as they were).
  const [newsSplit, setNewsSplit] = useState<NewsSplit | null>(null);
  const runNews = newsSplit && newsSplit.groups.length > 0 ? newsSplit : null;
  const runSplit = runNews?.mode === 'split' ? runNews : null;
  const runOverlay = runNews?.mode === 'overlay' ? runNews : null;
  const newOnlyFilters = useMemo(
    () => (runNews?.mode === 'new' ? panelsFromGroups(runNews.groups)[0]?.constraints ?? [] : []),
    [runNews],
  );
  // Categorical columns offered by the global "Color by" select, and the stable
  // palette of the selected column (built from its unfiltered universe so
  // colours survive filtering). Read here too: under Column the cards break
  // down by that column's values (`cardBulkOptions`).
  const colorByColumns = useCategoricalColumns(dashboard?.stored_metadata);
  const colorByColumnRender = useColorByColumnRender(groupsApi.colorBy, colorByColumns);
  const bulkOptions = useMemo<BulkComputeOptions | undefined>(
    () =>
      runSplit
        ? { groups: runSplit.groups, compareGroups: true, showOther: runSplit.showOther, showOverall: true }
        : cardBulkOptions({
            colorBy: groupsApi.colorBy,
            compareInCards: groupsApi.compareInCards,
            showOverall: groupsApi.showOverall,
            groupOptions: groupsApi.bulkOptions,
            columnRender: colorByColumnRender,
          }),
    [
      runSplit,
      groupsApi.colorBy,
      groupsApi.compareInCards,
      groupsApi.showOverall,
      groupsApi.bulkOptions,
      colorByColumnRender,
    ],
  );
  const combinedFilters = useMemo(
    () =>
      groupsApi.groupFilters.length > 0 || newOnlyFilters.length > 0
        ? [...filters, ...groupsApi.groupFilters, ...newOnlyFilters]
        : filters,
    [filters, groupsApi.groupFilters, newOnlyFilters],
  );
  // Authors see the panel as viewers will. Cross-tab (floating) filter
  // persistence is deliberately viewer-only: an editing session's filter state
  // is scratch across dashboards, and carrying it between tabs would be
  // surprising here. Same-dashboard persistence within this browser tab is a
  // different matter — see editorFilters.ts, which keeps filters alive across
  // the builder round-trip.
  const crossTab = useCrossTabComponents(dashboardId ?? '');

  // Same family scoping as the viewer — see App.tsx `panelScopeId`.
  const panelScopeId = crossTab.familyId ?? dashboardId;

  // Tab sidebar: same per-family key as the viewer, so both agree.
  const [desktopOpened, toggleDesktop, foldDesktop] = useSidebarOpen(panelScopeId);

  // Left filter panel chrome — same hooks and same storage keys as the viewer,
  // so collapsing or resizing in one mode carries over to the other.
  const {
    width: filterPanelWidth,
    resizing: filterPanelResizing,
    layoutRef: filterPanelLayoutRef,
    beginResize: beginFilterPanelResize,
    nudge: nudgeFilterPanelWidth,
  } = useFilterPanelWidth(panelScopeId);
  // The swing spans both variable tracks: collapsing takes the panel down to
  // the rail *and* the drag handle down to nothing. The grid gaps don't move,
  // so they cancel out.
  const [filterPanelOpened, toggleFilterPanel, foldFilterPanel] = useFilterPanelOpen(
    panelScopeId,
    filterPanelWidth + FILTER_PANEL_RESIZER_WIDTH - FILTER_PANEL_RAIL_WIDTH,
  );
  const isNarrow = useMediaQuery('(max-width: 48em)', false, { getInitialValueInEffect: false });
  const [filterDrawerOpened, { open: openFilterDrawer, close: closeFilterDrawer }] =
    useDisclosure(false);
  // Widening past the breakpoint unmounts the drawer without closing it, which
  // would leave it primed to reappear the next time the window narrows.
  useEffect(() => {
    if (!isNarrow) closeFilterDrawer();
  }, [isNarrow, closeFilterDrawer]);

  // The family's version list: one instance for the whole editor. The tile
  // menu's History entry, the component history modal and the settings'
  // History and Data version sections all read it, so it is loaded on mount
  // (the tile entry hides itself on a dashboard with no versions rather than
  // opening onto an empty pane) and reloaded after every write that can record
  // or change a version.
  const [historyComponent, setHistoryComponent] = useState<StoredMetadata | null>(null);
  const versionHistory = useVersionHistory(dashboardId, Boolean(dashboardId));
  // `?settings=history&at=<version_id>`: a link from the viewer's "Changed
  // since your last visit" panel. Read once on load (the initializer is a pure
  // read), open History on that version, then drop the params so a reload or a
  // copied address does not reopen it.
  // The version this user saw on their last visit to the viewer (#1397), for
  // History's "Last viewed" mark. A read: the editor never moves a mark.
  const changesSinceEnabled = useChangesSinceEnabled();
  const [lastViewedVersionId, setLastViewedVersionId] = useState<string | null>(null);
  useEffect(() => {
    if (!changesSinceEnabled || !dashboardId) return;
    let live = true;
    fetchDashboardChanges(dashboardId)
      .then((cs) => {
        if (live) setLastViewedVersionId(cs.first_visit ? null : cs.baseline_version_id);
      })
      .catch(() => {
        /* History simply shows no mark */
      });
    return () => {
      live = false;
    };
  }, [changesSinceEnabled, dashboardId]);
  const [focusVersionId] = useState<string | null>(() => {
    try {
      const params = new URLSearchParams(window.location.search);
      return params.get('settings') === 'history' ? params.get('at')?.trim() || null : null;
    } catch {
      return null;
    }
  });
  useEffect(() => {
    if (!focusVersionId) return;
    openSettingsAt('history');
    try {
      const url = new URL(window.location.href);
      url.searchParams.delete('settings');
      url.searchParams.delete('at');
      window.history.replaceState(window.history.state, '', url.toString());
    } catch {
      // The address stays as it was; harmless.
    }
    // Once, on load.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const {
    versions: familyVersions,
    loading: versionsLoading,
    reload: reloadVersions,
  } = versionHistory;
  // Every save records a version or folds into the newest one, so the list
  // follows the save status rather than each of the dozen call sites. Tab
  // writes go through `refreshTabList`, restores through `handleRestored`.
  useEffect(() => {
    if (saveStatus === 'saved') void reloadVersions();
  }, [saveStatus, reloadVersions]);

  const bulkCtrl = useRef<AbortController | null>(null);

  // Data time travel: view-state only, never persisted, cleared by a reload.
  // The viewer only ever pins a `?version=` preview; choosing data is here.
  const [dataPins, setDataPins] = useState<DataVersionPins>({});
  // The stored version whose data stamps drive the view: its id and its name
  // for the banner. Which collections it reaches is the server's to say
  // (`useDataVersionStatus` below).
  const [asOf, setAsOf] = useState<{ versionId: string; label: string } | null>(null);
  const asOfVersionId = asOf?.versionId ?? null;
  const asOfRef = useRef<string | null>(null);
  asOfRef.current = asOfVersionId;
  const versionBody = useMemo(
    () => dataVersionBody({ asOfVersionId, pins: dataPins }),
    [asOfVersionId, dataPins],
  );
  const versionKey = JSON.stringify(versionBody);
  const timeTravelling = Object.keys(versionBody).length > 0;
  // Every pin the editor holds, named, keyed by collection id: two collections
  // may share a tag. A `null` version is a collection kept on its latest data
  // under a version's data.
  const pinnedLabels = useMemo<PinnedLabel[]>(() => {
    const byId = new Map(
      collectDataCollections(dashboard?.stored_metadata).map((c) => [c.dcId, c.label]),
    );
    return Object.entries(dataPins)
      .filter(([, v]) => typeof v === 'number' || (v === null && asOfVersionId))
      .map(([dcId, version]) => ({
        dcId,
        label: byId.get(dcId) ?? dcId,
        version: typeof version === 'number' ? version : null,
      }));
  }, [dataPins, dashboard?.stored_metadata, asOfVersionId]);
  const clearDataVersions = useCallback(() => {
    setDataPins({});
    setAsOf(null);
  }, []);
  const handleAsOfChange = useCallback((versionId: string, label: string) => {
    setAsOf({ versionId, label });
    // A version's stamps replace per-collection pins rather than mixing
    // with pins chosen against another baseline.
    setDataPins({});
  }, []);
  /** The version behind "Data version" is gone (deleted, or pruned by a later
   *  save): drop it, once, and say so, rather than leave every render failing
   *  under a banner that names it. */
  const dropStaleDataVersion = useCallback(
    (versionId: string) => {
      if (asOfRef.current !== versionId) return;
      asOfRef.current = null;
      clearDataVersions();
      notifications.show({
        color: 'yellow',
        title: 'Data version no longer available',
        message: 'The version whose data you were viewing no longer exists. Showing current data.',
      });
    },
    [clearDataVersions],
  );
  // Every render path raises this on a stale `as_of_version` (see `api.ts`).
  useEffect(() => {
    const onGone = (event: Event) => {
      const id = (event as CustomEvent<DataVersionGoneDetail>).detail?.asOfVersionId;
      if (id) dropStaleDataVersion(id);
    };
    window.addEventListener(DATA_VERSION_GONE_EVENT, onGone);
    return () => window.removeEventListener(DATA_VERSION_GONE_EVENT, onGone);
  }, [dropStaleDataVersion]);
  // The commit the version recorded per collection, for the picker's "this
  // version's data" option. A 404 is the version gone.
  const [asOfStamps, setAsOfStamps] = useState<Record<string, number | undefined>>({});
  useEffect(() => {
    setAsOfStamps({});
    if (!asOfVersionId) return;
    let cancelled = false;
    fetchDashboardVersion(asOfVersionId)
      .then((detail) => {
        if (cancelled) return;
        const stamps: Record<string, number | undefined> = {};
        for (const stamp of detail.data_collections || []) {
          stamps[String(stamp.dc_id)] =
            stamp.version_kind === 'delta' && typeof stamp.delta_version === 'number'
              ? stamp.delta_version
              : undefined;
        }
        setAsOfStamps(stamps);
      })
      .catch((err) => {
        if (!cancelled && isHttpStatus(err, 404)) dropStaleDataVersion(asOfVersionId);
      });
    return () => {
      cancelled = true;
    };
  }, [asOfVersionId, dropStaleDataVersion]);
  // What the banner says about each collection. Rechecked when the version
  // list reloads, since a save can prune the version in use.
  const dataVersionStatus = useDataVersionStatus(
    dashboardId,
    timeTravelling ? dataPinBody({ asOfVersionId, pins: dataPins }) : null,
    familyVersions,
  );
  const currentDataOnlyCount = useMemo(
    () =>
      (dashboard?.stored_metadata || []).filter((m) => isCurrentDataOnlyType(m.component_type))
        .length,
    [dashboard?.stored_metadata],
  );
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Set once the editor is navigating away from a tab that no longer exists;
  // every save is refused from then on (see `scheduleSave`).
  const leavingRef = useRef(false);
  // Latest dashboard ref so the debounced save uses fresh state. We update
  // it synchronously alongside setDashboard via `applyDashboard` — relying on
  // a post-render useEffect lets react-grid-layout's onLayoutChange fire with
  // a stale ref, which then re-saves the prior (pre-duplicate/delete) state.
  const dashboardRef = useRef<DashboardData | null>(null);
  const applyDashboard = useCallback((d: DashboardData | null) => {
    dashboardRef.current = d;
    setDashboard(d);
  }, []);

  // Has the user done anything since the document last came from the server?
  // react-grid-layout reports the layout it settles on as soon as it mounts:
  // a stored layout compacted, `box-` ids bared, filter heights normalised.
  // Saving that would write a change nobody made, and every write records a
  // dashboard version, so opening an imported dashboard (or restoring one)
  // would add a version by itself. Layout reports persist only once this is set.
  const userActedRef = useRef(false);
  useEffect(() => {
    const arm = () => {
      userActedRef.current = true;
    };
    window.addEventListener('pointerdown', arm, true);
    window.addEventListener('keydown', arm, true);
    return () => {
      window.removeEventListener('pointerdown', arm, true);
      window.removeEventListener('keydown', arm, true);
    };
  }, []);
  /** Replace the document with the server's copy: the settled-layout report
   *  that follows describes no edit, so it must not be saved. */
  const applyServerDashboard = useCallback(
    (d: DashboardData) => {
      userActedRef.current = false;
      applyDashboard(d);
    },
    [applyDashboard],
  );

  /** Open component history for one tile (grid or filter panel).
   *
   * The overlay knows only the component id, since that is what the grid keys
   * on; the modal needs the whole stored metadata to render the component as
   * it is *now* for the compare view. Resolved here rather than passed down,
   * so the grid does not have to carry the dashboard document.
   */
  const handleOpenComponentHistory = useCallback(
    (componentId: string) => {
      const found = (dashboardRef.current?.stored_metadata || []).find(
        (m) => String(m.index) === String(componentId),
      );
      if (found) setHistoryComponent(found);
    },
    [],
  );

  // Withheld on a dashboard with no recorded versions, which hides the menu
  // item: an action that can only open an empty pane is worse than none.
  const openComponentHistory =
    familyVersions.length > 0 ? handleOpenComponentHistory : undefined;

  const isOwner = isDashboardOwner(dashboard, currentUser?.email ?? null);

  // Editor route is owner-only. Visitors who land here without permission
  // (typed the URL, opened a public dashboard, etc.) get bounced to the
  // read-only viewer. We wait for both the dashboard fetch AND the auth
  // probe so the redirect runs against a known answer, not a transient
  // null. Backend enforces with 403s on write endpoints regardless.
  useEffect(() => {
    if (userLoading) return;
    if (!dashboard || !dashboardId) return;
    if (!isOwner) {
      window.location.replace(appUrl(`/dashboard/${dashboardId}`));
      return;
    }
    // Published read-only (#1303): the editor is closed to everyone.
    if (dashboard.published_lock) {
      notifications.show({
        color: 'orange',
        title: 'Read-only',
        message: 'Editing of this dashboard is locked. An administrator must unlock it to edit.',
      });
      window.location.replace(appUrl(`/dashboard/${dashboardId}`));
    }
  }, [userLoading, dashboard, dashboardId, isOwner]);

  // Keep the browser tab title in sync with the dashboard name.
  usePageTitle(dashboard?.title || dashboardId);

  // Fetch dashboard + tab list
  useEffect(() => {
    if (!dashboardId) {
      setError('No dashboard ID in URL. Expected /dashboard/<id>/edit.');
      setLoadFailure({
        error: new HttpStatusError('No dashboard ID in URL. Expected /dashboard/<id>/edit.', 404),
      });
      setLoading(false);
      return;
    }
    Promise.all([fetchDashboard(dashboardId), fetchAllDashboards({ familyOf: dashboardId })])
      .then(([dash, all]) => {
        applyServerDashboard(dash);
        setAllDashboards(all);
        writeCachedTabFamily(all);
        // Drop seeded filters whose emitting component no longer exists (it
        // was deleted while the user was in the builder) — a ghost filter
        // would keep narrowing the grid with nothing on screen to release it.
        // Floating-map selections are exempt: a floating component lives on
        // another tab's stored_metadata, so an unknown index is expected there.
        const known = new Set((dash.stored_metadata || []).map((m) => m.index));
        setFilters((prev) =>
          prev.filter((f) => known.has(f.index) || f.source === 'map_selection'),
        );
      })
      .catch((err) => {
        setError(`Failed to load dashboard: ${err.message || err}`);
        setLoadFailure({ error: err });
      })
      .finally(() => setLoading(false));
  }, [dashboardId, loadAttempt]);

  const retryLoad = useCallback(() => {
    setError(null);
    setLoadFailure(null);
    setLoading(true);
    setLoadAttempt((n) => n + 1);
  }, []);

  // Section-bar scopes, as the viewer builds them (App.tsx): which filters
  // reach only their own section's components.
  const filterScopes = useMemo(
    () =>
      mergeFilterScopes(
        sectionFilterScopes(dashboard?.stored_metadata, dashboard?.grid_sections),
        ...crossTab.persistentSections
          .filter(
            (s) =>
              s.kind === 'grid' && s.owner_dashboard_id !== dashboardId && hasSectionBar(s.spec),
          )
          .map((s) =>
            sectionFilterScopes(
              s.components.map((c) => c.metadata),
              [s.spec],
              s.owner_dashboard_id,
            ),
          ),
      ),
    [dashboard?.stored_metadata, dashboard?.grid_sections, crossTab.persistentSections, dashboardId],
  );

  // Bulk-compute card values when filters change (mirrors App.tsx, one request
  // per distinct filter set so a section bar narrows its own cards only).
  useEffect(() => {
    if (!dashboard || !dashboardId) return;
    // Text tiles with live values (`{{name}}`, `{{param:KEY}}`) ride along.
    const cards = (dashboard.stored_metadata || [])
      .filter((m) => m.component_type === 'card' || hasLiveValues(m))
      .map((m) => ({ id: m.index, scope: typeof m.section === 'string' ? m.section : null }));
    if (cards.length === 0) return;

    const timer = setTimeout(() => {
      setCardsLoading(true);
      // Keep previous card values mounted while the new bulk-compute is in
      // flight; CardRenderer dims the value via ``cardLoading`` instead of
      // snapping to ``…``. See App.tsx for the matching change.
      if (bulkCtrl.current) bulkCtrl.current.abort();
      bulkCtrl.current = new AbortController();
      const signal = bulkCtrl.current.signal;
      Promise.all(
        planScopedRequests(cards, combinedFilters, filterScopes).map((req) =>
          bulkComputeCards(
            dashboardId,
            req.filters,
            req.ids,
            bulkOptions,
            // See App.tsx: prevents a slow superseded compare-on response from
            // overwriting a newer one.
            signal,
            // Cards follow the data pins like every other renderer.
            versionBody,
          ),
        ),
      )
        .then((responses) => {
          const values: Record<string, unknown> = {};
          const secondary: Record<string, Record<string, unknown>> = {};
          for (const res of responses) {
            Object.assign(values, res.values);
            Object.assign(secondary, res.secondary_values || {});
          }
          setCardValues(values);
          setCardSecondaryValues(secondary);
        })
        .catch((err) => {
          if (err?.name !== 'AbortError') {
            console.warn('[EditorApp] bulk-compute failed:', err);
          }
        })
        .finally(() => {
          if (!signal.aborted) setCardsLoading(false);
        });
    }, 250);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    dashboard,
    dashboardId,
    stableFilterKey(combinedFilters),
    filterScopes,
    // Undefined while compare is off, so group edits don't refire the fetch.
    JSON.stringify(bulkOptions ?? null),
    versionKey,
  ]);

  // Mirror the live filters into the per-tab store so they survive the
  // builder's full-page round-trip (see editorFilters.ts). Writing on every
  // change (rather than at the navigation sites) keeps the add-component and
  // GridItemEditOverlay free of filter plumbing; clearing all filters removes
  // the entry, so "Reset" leaves nothing behind.
  useEffect(() => {
    if (dashboardId) writeEditorFilters(dashboardId, filters);
  }, [dashboardId, stableFilterKey(filters)]);

  const handleFilterChange = useCallback(
    (update: InteractiveFilter) => {
      const enriched = enrichFilterWithDcId(update, dashboard?.stored_metadata);
      setFilters((prev) => mergeFiltersBySource(prev, enriched));
    },
    [dashboard],
  );

  // In-place "save selection as group" on components with a live selection
  // (mirrors App.tsx).
  // Analysis mode, tracked separately from whether the header panel is open.
  // Mantine dismisses a Popover on mousedown outside it, and that mousedown is
  // the one that starts a lasso — so tying the mode to `analysisOpen` would
  // erase every capability marker exactly when the user acts on one. Opening
  // the panel arms the mode; only the button (or a second click on it) ends it.
  // `armed` is persisted with the groups (a tab switch is a full page
  // navigation, so local state would drop the mode on every tab the groups
  // survive into); `open` stays local, since restoring an open popover on
  // arrival would be worse than closing it.
  const [analysisOpen, setAnalysisOpen] = useState(false);
  const { analysisArmed, setAnalysisArmed } = groupsApi;
  // The Metadata panel shares the right edge with Analysis: opening one closes
  // the other first, and opens once that slide is over (mirrors App.tsx).
  const [metadataOpen, setMetadataOpen] = useState(false);
  const [metadataWidth, setMetadataWidth] = useMetadataPanelWidth();
  const swapTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (swapTimer.current) clearTimeout(swapTimer.current);
    },
    [],
  );
  const openAfter = useCallback((otherWasOpen: boolean, open: () => void) => {
    if (swapTimer.current) clearTimeout(swapTimer.current);
    swapTimer.current = null;
    if (otherWasOpen) swapTimer.current = setTimeout(open, RIGHT_PANEL_SWAP_MS);
    else open();
  }, []);
  const handleAnalysisOpenChange = useCallback(
    (next: boolean) => {
      if (next) {
        setMetadataOpen(false);
        openAfter(metadataOpen, () => setAnalysisOpen(true));
        setAnalysisArmed(true);
      } else {
        setAnalysisOpen(false);
      }
    },
    [setAnalysisArmed, metadataOpen, openAfter],
  );
  const handleAnalysisToggle = useCallback(() => {
    const next = !analysisOpen;
    handleAnalysisOpenChange(next);
    setAnalysisArmed(next);
  }, [analysisOpen, handleAnalysisOpenChange, setAnalysisArmed]);
  const handleMetadataOpenChange = useCallback(
    (next: boolean) => {
      if (next) {
        setAnalysisOpen(false);
        openAfter(analysisOpen, () => setMetadataOpen(true));
      } else {
        setMetadataOpen(false);
      }
    },
    [analysisOpen, openAfter],
  );

  // Session labels on a metadata table, as in the viewer (see App.tsx): kept on
  // the account for a signed-in account, in the browser otherwise; each label of
  // the active column becomes a group.
  const annotationStorage: AnnotationStorage | null = userLoading
    ? null
    : isSingleUserMode || (currentUser && !currentUser.is_temporary)
      ? 'account'
      : 'browser';
  const annotationsState = useDashboardAnnotations(groupingScopeId, annotationStorage);
  const annotationTablesState = useAnnotationTables(
    dashboard && dashboardId ? dashboardId : undefined,
    asOfVersionId ?? null,
  );
  const annotationTables = annotationTablesState.tables;
  const hasMetadataTable = annotationTables.some((t) => t.eligible);
  // Rows each group covers, for the Analysis panel's cards (not on a past version).
  const groupRows = useGroupRowCounts(dashboard && dashboardId ? dashboardId : undefined, groupsApi.groups, !asOfVersionId);
  const annotationView = useMemo(
    () => withShared(annotationsState.annotations, annotationTablesState.shared),
    [annotationsState.annotations, annotationTablesState.shared],
  );
  const { syncAnnotationGroups } = groupsApi;
  useEffect(() => {
    if (annotationsState.loaded) syncAnnotationGroups(annotationView);
  }, [annotationsState.loaded, annotationView, syncAnnotationGroups]);
  // One grouping source at a time: hand-made groups are labels of "My selections".
  const groupingSource = useGroupingSource({
    groupsApi,
    own: annotationsState,
    tables: annotationTablesState,
    view: annotationView,
  });
  // "Compare in the charts" on a label column arms Analysis, coloured by its groups.
  useArmAnalysisOnCompare(
    annotationView?.activeColumnId,
    annotationsState.loaded,
    groupsApi,
    groupingSource.quietColumn,
  );
  const annotationPins = useMemo(
    () => (timeTravelling ? dataPinBody({ asOfVersionId, pins: dataPins }) : null),
    [timeTravelling, asOfVersionId, dataPins],
  );
  // The panel's table is read once the page is idle, not when it opens.
  useEffect(() => {
    if (!dashboardId || !hasMetadataTable || annotationPins) return;
    const warm = () =>
      warmAnnotationTable(
        dashboardId,
        defaultAnnotationTable(
          annotationTables,
          annotationView?.columns,
          annotationView?.activeColumnId,
        ),
      );
    if (typeof window.requestIdleCallback === 'function') {
      const handle = window.requestIdleCallback(warm, { timeout: 4000 });
      return () => window.cancelIdleCallback(handle);
    }
    const timer = window.setTimeout(warm, 1500);
    return () => window.clearTimeout(timer);
  }, [dashboardId, hasMetadataTable, annotationPins, annotationTables, annotationView]);
  const labelColumnChoices = useMemo(
    () =>
      (annotationView?.columns ?? []).map((c) => {
        const budget = annotationColumnBudget(c);
        return {
          id: c.id,
          name: c.name,
          active: c.id === annotationView?.activeColumnId,
          blocked: budget.ok ? null : budget.reason,
          scope: labelScope(c, annotationStorage ?? 'browser'),
        };
      }),
    [annotationView, annotationStorage],
  );
  const pickLabelColumn = groupingSource.pickLabelColumn;

  const saveGroupApi = useMemo(
    () => ({
      groups: groupingSource.namingGroups,
      createGroup: groupingSource.createGroup,
      failureReason: groupingSource.createFailure,
      clearSelection: handleFilterChange,
      // "Engaged" spans both ways into analysis: the panel being open (the user
      // is looking for where to act) and a grouping mode being on (the
      // dashboard is already repainted by one). Outside those, capable
      // components stay unmarked so ordinary viewing is unchanged.
      analysisEngaged: analysisArmed || groupsApi.colorBy.kind !== 'none',
    }),
    [
      groupingSource.namingGroups,
      groupingSource.createGroup,
      groupingSource.createFailure,
      handleFilterChange,
      analysisArmed,
      groupsApi.colorBy.kind,
    ],
  );


  // Persistent sections owned by *sibling* tabs. They render here exactly as
  // the viewer draws them — read-only, on their own surfaces — so an author
  // laying out this tab sees the space they take. Everything editable stays
  // keyed on this dashboard's own `stored_metadata`: a foreign member must
  // never reach the layout merges that write `left_panel_layout_data` /
  // `right_panel_layout_data`, nor the ⋮ menus that delete or re-section a
  // component this document does not own.
  const foreignPersistentSections = useMemo(
    () => crossTab.persistentSections.filter((s) => s.owner_dashboard_id !== dashboardId),
    [crossTab.persistentSections, dashboardId],
  );
  const foreignFilterSections = useMemo(
    () => foreignPersistentSections.filter((s) => s.kind === 'filter'),
    [foreignPersistentSections],
  );
  const foreignGridSections = useMemo(
    () => foreignPersistentSections.filter((s) => s.kind === 'grid'),
    [foreignPersistentSections],
  );
  const topGridSections = useMemo(
    () => foreignGridSections.filter((s) => s.spec.pin !== 'bottom'),
    [foreignGridSections],
  );
  const bottomGridSections = useMemo(
    () => foreignGridSections.filter((s) => s.spec.pin === 'bottom'),
    [foreignGridSections],
  );

  // The viewer's fan-out, previewed: read-only surfaces of their own, so a
  // foreign `pin: top` section is visible while laying this tab out without
  // ever entering its editable grid. Rendered through the grid's
  // `beforeSections` slot so it sits after this tab's own unsectioned
  // components (title / intro text), exactly as the viewer draws it.
  // One panel per kind of thing that can float: maps, 3D structures and genome
  // browsers.
  const floatingByKind = useMemo(() => partitionFloating(crossTab.floating), [crossTab.floating]);
  const mapPanel = useMapPanel({
    components: floatingByKind.map,
    familyId: crossTab.familyId,
    filters,
    onFilterChange: handleFilterChange,
  });
  const structurePanel = useMapPanel({
    kind: 'structure',
    components: floatingByKind.structure,
    familyId: crossTab.familyId,
    filters,
    onFilterChange: handleFilterChange,
  });
  const genomePanel = useMapPanel({
    kind: 'genome',
    components: floatingByKind.genome,
    familyId: crossTab.familyId,
    filters,
    onFilterChange: handleFilterChange,
  });

  /** Debounced save: schedule a POST 500ms after the last layout mutation. */
  const scheduleSave = useCallback(
    (next: DashboardData) => {
      // Leaving a tab a restore deleted: `/save` upserts, so any save from
      // here on would bring the tab back from the stale state on screen.
      if (!dashboardId || leavingRef.current) return;
      applyDashboard(next);
      setSaveStatus('saving');
      if (saveTimer.current) clearTimeout(saveTimer.current);
      saveTimer.current = setTimeout(() => {
        const payload = dashboardRef.current;
        if (!payload) return;
        saveDashboard(dashboardId, payload)
          .then(() => setSaveStatus('saved'))
          .catch((err) => {
            console.error('[EditorApp] save failed:', err);
            setSaveStatus('error');
          });
      }, SAVE_DEBOUNCE_MS);
    },
    [dashboardId, applyDashboard],
  );

  /** The single write path for every section change.
   *
   *  Reduces against `dashboardRef.current` rather than the `dashboard` state
   *  variable so the manager — which may be a render behind — can't clobber a
   *  concurrent layout drag, and vice versa. `scheduleSave` writes the ref
   *  synchronously, so a burst of ops (a rename followed by an update, from one
   *  Save click) composes correctly. */
  const handleSectionOp = useCallback(
    (op: SectionOp) => {
      const cur = dashboardRef.current;
      if (!cur) return;
      const next = applySectionOp(cur, op);
      // Reference equality is the reducer's "rejected" signal (duplicate name,
      // move past an end). Saving anyway would burn a request per no-op.
      if (next === cur) return;
      scheduleSave(next);
    },
    [scheduleSave],
  );

  const handleMoveToSection = useCallback(
    (componentId: string, section: string | null) =>
      handleSectionOp({ op: 'assign', componentId, section }),
    [handleSectionOp],
  );

  /** Layout entries for components this document actually holds.
   *
   *  The read-only rendering already keeps fanned-out members out of the
   *  editable grids, but that rule is spread across a section flag and a merge
   *  skip. This is the boundary where it has to hold no matter what: an entry
   *  keyed on another tab's component would be an orphan in this dashboard's
   *  layout, and the components it belongs to would still live over there. */
  const ownLayoutOnly = useCallback((layout: Layout[], cur: DashboardData) => {
    const own = new Set((cur.stored_metadata ?? []).map((m) => m.index));
    return layout.filter((item) => own.has(stripBoxPrefix(String(item.i))));
  }, []);

  /** Per-figure font-size multiplier, stored on the component's
   *  stored_metadata entry so the viewer renders the same emphasis. Goes
   *  through the debounced save like layout nudges — stepping A− / A+
   *  repeatedly produces one POST. */
  const handleComponentFontScale = useCallback(
    (componentId: string, scale: number) => {
      const cur = dashboardRef.current;
      if (!cur) return;
      const next = {
        ...cur,
        stored_metadata: (cur.stored_metadata || []).map((m) =>
          m.index === componentId ? { ...m, font_scale: scale === 1 ? undefined : scale } : m,
        ),
      };
      scheduleSave(next);
    },
    [scheduleSave],
  );

  /** Sizing intent, stored beside the font scale and for the same reason: the
   *  grid reads it off `stored_metadata`, and react-grid-layout would drop it
   *  from a layout item on the first drag. `fixed` is written when the user
   *  resizes a tile by hand, the height they chose then outranks anything the
   *  content asks for, and `auto` by the tile's "Reset to auto height". The
   *  height itself rides the same debounced save as any layout nudge. */
  const handleComponentFit = useCallback(
    (componentId: string, fit: 'auto' | 'fixed') => {
      const cur = dashboardRef.current;
      if (!cur) return;
      const current = (cur.stored_metadata || []).find((m) => m.index === componentId);
      if (current?.fit === fit) return;
      const next = {
        ...cur,
        stored_metadata: (cur.stored_metadata || []).map((m) =>
          m.index === componentId ? { ...m, fit } : m,
        ),
      };
      scheduleSave(next);
    },
    [scheduleSave],
  );
  const handleTileFixed = useCallback(
    (componentId: string) => handleComponentFit(componentId, 'fixed'),
    [handleComponentFit],
  );
  const handleResetFit = useCallback(
    (componentId: string) => handleComponentFit(componentId, 'auto'),
    [handleComponentFit],
  );

  /**
   * Advanced-viz config write-back: a Tier-2 control the author touched while
   * editing (a threshold, a rank, where the controls are pinned) is merged into
   * that component's stored config and saved with the same debounce as a layout
   * nudge. The viewer mounts no sink, so a reader's changes stay local, which
   * is the whole rule `AdvancedVizConfigDraft` encodes: only a surface that can
   * persist the result provides one.
   */
  const handleVizConfigDraft = useCallback(
    (componentId: string, patch: Record<string, unknown>) => {
      const cur = dashboardRef.current;
      if (!cur || !componentId) return;
      const next = {
        ...cur,
        stored_metadata: (cur.stored_metadata || []).map((m) =>
          m.index === componentId
            ? { ...m, config: { ...((m.config as Record<string, unknown>) || {}), ...patch } }
            : m,
        ),
      };
      scheduleSave(next);
    },
    [scheduleSave],
  );

  /** Dashboard-level brand theme (#397). Goes through the targeted
   *  `PATCH /dashboards/appearance` rather than the full-document save: an
   *  appearance edit and an in-flight layout save would otherwise be
   *  last-writer-wins against each other. Not debounced either — the server
   *  resolves the theme from the DB at figure-render time, so figures can only
   *  refetch once the write has landed. */
  const handleBrandThemeChange = useCallback(
    (theme: BrandTheme | null) => {
      const cur = dashboardRef.current;
      if (!cur || !dashboardId) return;
      applyDashboard({ ...cur, brand_theme: theme });
      setSaveStatus('saving');
      updateDashboardAppearance(dashboardId, theme)
        .then(() => {
          setSaveStatus('saved');
          setPlotThemeTick((t) => t + 1);
        })
        .catch((err) => {
          console.error('[EditorApp] brand theme save failed:', err);
          setSaveStatus('error');
        });
    },
    [dashboardId, applyDashboard],
  );

  /** Dashboard logo upload. The upload endpoint stamps the URL onto the
   *  dashboard's brand theme itself (file write + field update in one
   *  ownership-checked call), so on success only the local state needs it.
   *  Errors propagate to the drawer, which displays them. */
  const handleUploadLogo = useCallback(
    async (file: File) => {
      const cur = dashboardRef.current;
      if (!cur || !dashboardId) return;
      setSaveStatus('saving');
      try {
        const logoUrl = await uploadDashboardLogo(dashboardId, file);
        // Re-read the ref: another action (appearance, layout…) may have
        // advanced the dashboard while the upload was in flight — merging
        // into the pre-await snapshot would silently revert it.
        const latest = dashboardRef.current ?? cur;
        applyDashboard({
          ...latest,
          brand_theme: {
            ...(latest.brand_theme ?? {}),
            logo_url: logoUrl,
            logo_mode: 'custom',
          },
        });
        setSaveStatus('saved');
      } catch (err) {
        setSaveStatus('error');
        throw err;
      }
    },
    [dashboardId, applyDashboard],
  );

  const handleLeftLayoutChange = useCallback(
    (newLayout: Layout[]) => {
      const cur = dashboardRef.current;
      if (!cur) return;
      // Not before the user has acted: see `userActedRef`.
      if (!userActedRef.current) return;
      const next = ownLayoutOnly(newLayout, cur);
      // Skip no-op writes during the initial mount where react-grid-layout
      // emits the layout it was just given.
      const prev = cur.left_panel_layout_data;
      if (layoutsEqual(prev, next)) return;
      scheduleSave({ ...cur, left_panel_layout_data: next });
    },
    [scheduleSave, ownLayoutOnly],
  );

  const handleRightLayoutChange = useCallback(
    (newLayout: Layout[]) => {
      const cur = dashboardRef.current;
      if (!cur) return;
      if (!userActedRef.current) return;
      const next = ownLayoutOnly(newLayout, cur);
      const prev = cur.right_panel_layout_data;
      if (layoutsEqual(prev, next)) return;
      scheduleSave({ ...cur, right_panel_layout_data: next });
    },
    [scheduleSave, ownLayoutOnly],
  );

  /** Delete: strip from stored_metadata + both layouts, save, then refetch. */
  const handleDeleteComponent = useCallback(
    async (componentId: string) => {
      if (!dashboardId) return;
      const cur = dashboardRef.current;
      if (!cur) return;
      const next: DashboardData = {
        ...cur,
        stored_metadata: (cur.stored_metadata || []).filter(
          (m) => m.index !== componentId,
        ),
        left_panel_layout_data: stripFromLayout(
          cur.left_panel_layout_data,
          componentId,
        ),
        right_panel_layout_data: stripFromLayout(
          cur.right_panel_layout_data,
          componentId,
        ),
      };
      // Cancel any pending debounced save — we're saving NOW.
      if (saveTimer.current) {
        clearTimeout(saveTimer.current);
        saveTimer.current = null;
      }
      applyDashboard(next);
      setSaveStatus('saving');
      try {
        await saveDashboard(dashboardId, next);
        const fresh = await fetchDashboard(dashboardId);
        applyDashboard(fresh);
        setSaveStatus('saved');
      } catch (err) {
        console.error('[EditorApp] delete failed:', err);
        setSaveStatus('error');
      }
    },
    [dashboardId, applyDashboard],
  );

  /**
   * Persist the dashboard-level funnel-filtering default (issue #939). Same
   * save-now pattern as delete: apply optimistically, POST the full document.
   */
  const handleToggleFunnelFiltering = useCallback(
    async (enabled: boolean) => {
      if (!dashboardId) return;
      const cur = dashboardRef.current;
      if (!cur) return;
      const next = { ...cur, funnel_filtering: enabled };
      if (saveTimer.current) {
        clearTimeout(saveTimer.current);
        saveTimer.current = null;
      }
      applyDashboard(next);
      setSaveStatus('saving');
      try {
        await saveDashboard(dashboardId, next);
        setSaveStatus('saved');
      } catch (err) {
        console.error('[EditorApp] funnel toggle save failed:', err);
        setSaveStatus('error');
      }
    },
    [dashboardId, applyDashboard],
  );

  // The width preference is per tab, opening at the author's
  // `content_width_default` until the reader picks one, as in the viewer.
  useEffect(() => {
    setContentWidthScope(dashboardId ?? null, dashboard?.content_width_default);
  }, [dashboardId, dashboard?.content_width_default]);

  /**
   * The tab's display defaults from the settings drawer: page width, filter
   * panel and tab header. Dashboard-level settings like funnel filtering, so
   * the same save-now path: apply optimistically, POST the full document.
   * The brand theme's targeted PATCH takes a brand theme and nothing else.
   */
  const handleTabDefaultsChange = useCallback(
    async (patch: TabDefaults) => {
      if (!dashboardId) return;
      const cur = dashboardRef.current;
      if (!cur) return;
      const next = { ...cur, ...patch };
      if (saveTimer.current) {
        clearTimeout(saveTimer.current);
        saveTimer.current = null;
      }
      applyDashboard(next);
      setSaveStatus('saving');
      try {
        await saveDashboard(dashboardId, next);
        setSaveStatus('saved');
      } catch (err) {
        console.error('[EditorApp] tab defaults save failed:', err);
        setSaveStatus('error');
      }
    },
    [dashboardId, applyDashboard],
  );

  /**
   * Persist the dashboard-wide autofit switch. Same save-now pattern: the
   * whole grid re-lays out on the answer, so it should not sit in a debounce
   * behind an unrelated layout nudge.
   */
  const handleToggleAutofit = useCallback(
    async (enabled: boolean) => {
      if (!dashboardId) return;
      const cur = dashboardRef.current;
      if (!cur) return;
      const next = { ...cur, autofit: enabled };
      if (saveTimer.current) {
        clearTimeout(saveTimer.current);
        saveTimer.current = null;
      }
      applyDashboard(next);
      setSaveStatus('saving');
      try {
        await saveDashboard(dashboardId, next);
        setSaveStatus('saved');
      } catch (err) {
        console.error('[EditorApp] autofit toggle save failed:', err);
        setSaveStatus('error');
      }
    },
    [dashboardId, applyDashboard],
  );

  /**
   * Duplicate: deep-clone the source component's stored_metadata entry, give
   * it a fresh UUID, and stack a layout entry directly below the source in
   * whichever panel (left/right) the source lives in. POSTs the full
   * DashboardData and re-fetches on success — same pattern as delete.
   */
  const handleDuplicateComponent = useCallback(
    async (componentId: string) => {
      if (!dashboardId) return;
      const cur = dashboardRef.current;
      if (!cur) return;
      const source = (cur.stored_metadata || []).find(
        (m) => m.index === componentId,
      );
      if (!source) {
        console.warn(
          '[EditorApp] duplicate: source metadata not found for',
          componentId,
        );
        return;
      }

      const newId =
        typeof crypto !== 'undefined' &&
        typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : fallbackUuid();

      // Deep-clone via structuredClone with a JSON fallback for older runtimes.
      const cloned: StoredMetadata = (typeof structuredClone === 'function'
        ? structuredClone(source)
        : (JSON.parse(JSON.stringify(source)) as StoredMetadata)) as StoredMetadata;
      (cloned as { index: string }).index = newId;
      // Strip any MongoDB-side identifiers that might have ridden along with
      // the source dict — keeping them on the clone makes the backend think
      // we're updating an existing document and triggers either a 422 or a
      // silent overwrite of the source.
      const cloneScratch = cloned as Record<string, unknown>;
      delete cloneScratch._id;
      delete cloneScratch.id;
      // Append " (copy)" to title if present, but don't fail on unusual shapes.
      const maybeTitled = cloned as unknown as { title?: unknown };
      if (typeof maybeTitled.title === 'string' && maybeTitled.title.length) {
        maybeTitled.title = `${maybeTitled.title} (copy)`;
      }

      // Decide which panel the source lives in by scanning layouts for
      // either `box-${id}` or the bare id (matching stripBoxPrefix logic).
      const inLeft = layoutContains(cur.left_panel_layout_data, componentId);
      const inRight = layoutContains(cur.right_panel_layout_data, componentId);
      // Default fallback: interactive components → left, everything else → right.
      const targetPanel: 'left' | 'right' = inLeft
        ? 'left'
        : inRight
        ? 'right'
        : source.component_type === 'interactive'
        ? 'left'
        : 'right';

      const sourceLayoutEntry =
        targetPanel === 'left'
          ? findLayoutEntry(cur.left_panel_layout_data, componentId)
          : findLayoutEntry(cur.right_panel_layout_data, componentId);

      // Stack immediately below the source. compactType="vertical" downstream
      // will resolve any overlap.
      const newLayoutEntry: Layout = {
        i: `box-${newId}`,
        x: sourceLayoutEntry?.x ?? 0,
        y:
          (sourceLayoutEntry?.y ?? 0) +
          (sourceLayoutEntry?.h ?? (targetPanel === 'left' ? 2 : 4)),
        w: sourceLayoutEntry?.w ?? (targetPanel === 'left' ? 1 : 6),
        h: sourceLayoutEntry?.h ?? (targetPanel === 'left' ? 2 : 4),
      };

      const next: DashboardData = {
        ...cur,
        stored_metadata: [...(cur.stored_metadata || []), cloned],
        left_panel_layout_data:
          targetPanel === 'left'
            ? appendToLayout(cur.left_panel_layout_data, newLayoutEntry)
            : cur.left_panel_layout_data,
        right_panel_layout_data:
          targetPanel === 'right'
            ? appendToLayout(cur.right_panel_layout_data, newLayoutEntry)
            : cur.right_panel_layout_data,
      };

      // Cancel any pending debounced save — we're saving NOW.
      if (saveTimer.current) {
        clearTimeout(saveTimer.current);
        saveTimer.current = null;
      }
      applyDashboard(next);
      setSaveStatus('saving');
      try {
        await saveDashboard(dashboardId, next);
        const fresh = await fetchDashboard(dashboardId);
        applyDashboard(fresh);
        setSaveStatus('saved');
        // Scroll the freshly placed component into view + brief highlight pulse
        // so the user can see where it landed (otherwise auto-placed items at
        // the bottom are easy to miss). Deferred two frames so
        // react-grid-layout has positioned the new item.
        requestAnimationFrame(() =>
          requestAnimationFrame(() => {
            focusComponent(newId, { defer: false });
          }),
        );
        notifications.show({
          color: 'teal',
          title: 'Component duplicated',
          message: 'Scrolled to the new copy.',
          autoClose: 2000,
        });
      } catch (err) {
        console.error('[EditorApp] duplicate failed:', err);
        setSaveStatus('error');
        notifications.show({
          color: 'red',
          title: 'Duplicate failed',
          message: err instanceof Error ? err.message : String(err),
          autoClose: 5000,
        });
      }
    },
    [dashboardId, applyDashboard],
  );

  /**
   * The same Edit / Delete menu a grid tile carries, for the component in a
   * floating panel (a map, a 3D structure or a genome browser).
   *
   * A component with `placement: floating` claims no grid cell, so it never
   * gets a `renderItemOverlay`, so without this there is no way to edit or delete
   * one again short of hand-typing its component id into the edit URL.
   *
   * Only for components this tab owns. `handleDeleteComponent` strips the
   * component from *this* dashboard's `stored_metadata`, so on one authored on a
   * sibling tab it would save a document unchanged and look like the delete
   * silently failed. Those are editable from the tab that owns them, which is
   * the tab the panel's own tab strip names.
   */
  const panelEditActions = useCallback(
    (componentType: string, componentId: string, ownerDashboardId: string) => {
      if (!dashboardId || ownerDashboardId !== dashboardId) return null;
      return (
        <GridItemEditOverlay
          dashboardId={ownerDashboardId}
          componentId={componentId}
          editMode
          onDelete={handleDeleteComponent}
          componentType={componentType}
        />
      );
    },
    [dashboardId, handleDeleteComponent],
  );
  const renderMapPanelEditActions = useCallback(
    (componentId: string, ownerDashboardId: string) =>
      panelEditActions('map', componentId, ownerDashboardId),
    [panelEditActions],
  );
  const renderStructurePanelEditActions = useCallback(
    (componentId: string, ownerDashboardId: string) =>
      panelEditActions('advanced_viz', componentId, ownerDashboardId),
    [panelEditActions],
  );
  const renderGenomePanelEditActions = useCallback(
    (componentId: string, ownerDashboardId: string) =>
      panelEditActions('jbrowse', componentId, ownerDashboardId),
    [panelEditActions],
  );

  const interactiveComponents = useMemo(
    () =>
      (dashboard?.stored_metadata || []).filter(
        (m) => m.component_type === 'interactive',
      ),
    [dashboard],
  );
  // Same placement split as the viewer (App.tsx). Without it, `placement: 'top'`
  // controls render in the left filter column while editing and jump to the
  // bottom strip on save, so the editor never shows the real layout.
  const topComponents = useMemo(
    () => interactiveComponents.filter((m) => m.placement === 'top'),
    [interactiveComponents],
  );
  // Grid sections with a filter bar (App.tsx draws the same split): their
  // interactive components render in the grid, not in the filter panel.
  const barNames = useMemo(
    () => barSectionNames(dashboard?.grid_sections as FilterSectionSpec[] | undefined),
    [dashboard?.grid_sections],
  );
  const barComponents = useMemo(
    () => interactiveComponents.filter((m) => isBarMember(m, barNames)),
    [interactiveComponents, barNames],
  );
  const leftComponents = useMemo(() => {
    const own = interactiveComponents.filter(
      (m) => m.placement !== 'top' && !isBarMember(m, barNames),
    );
    const seen = new Set(own.map((m) => m.index));
    // Controls fanned out from a sibling tab's persistent filter section, same
    // as the viewer does: their renderers fetch options by dc_id/column, not by
    // dashboard id. `readOnlyPanelSections` below keeps them out of the panel's
    // editable grid.
    const foreign = foreignFilterSections
      .flatMap((s) => s.components.map((c) => c.metadata))
      .filter((m) => !seen.has(m.index) && m.placement !== 'top');
    return foreign.length ? [...own, ...foreign] : own;
  }, [interactiveComponents, foreignFilterSections, barNames]);
  // Section chrome for the panel — own specs plus the foreign persistent ones,
  // own winning a name clash. Distinct from the `filterSections` memo below,
  // which feeds the ⋮ "Move to section" menus and must stay own-only: a
  // component cannot move into a section another tab owns.
  const panelFilterSections = useMemo(() => {
    const own = dashboard?.filter_sections ?? [];
    const names = new Set(own.map((s) => s.name));
    const foreign = foreignFilterSections.map((s) => s.spec).filter((s) => !names.has(s.name));
    return foreign.length ? [...own, ...foreign] : own;
  }, [dashboard?.filter_sections, foreignFilterSections]);
  // Same exclusion as `panelFilterSections`, and it has to be: a section is
  // read-only because a sibling tab owns it, and an own section that happens to
  // share the name is a different section. Without this, declaring a section
  // named like a sibling's persistent one would freeze this tab's own filters —
  // no drag, no per-component menu — and drop them from every later
  // `left_panel_layout_data` write, since the merge skips read-only sections.
  /** Component ids this dashboard document holds, as opposed to the ones fanned
   *  out from sibling tabs. */
  const ownComponentIndices = useMemo(
    () => new Set((dashboard?.stored_metadata ?? []).map((m) => m.index)),
    [dashboard?.stored_metadata],
  );
  const readOnlyPanelSections = useMemo(() => {
    const ownNames = new Set((dashboard?.filter_sections ?? []).map((s) => s.name));
    return foreignFilterSections
      .map((s) => s.spec.name)
      .filter((name) => !ownNames.has(name));
  }, [dashboard?.filter_sections, foreignFilterSections]);
  /** Open the add/edit dialog on one section, by name.
   *
   *  A section a component names but the dashboard never declared has no spec
   *  to patch — `update` maps over the declared list and would be a no-op — so
   *  it is materialised first, exactly as opening the manager does. */
  const openSectionEditor = useCallback(
    (kind: SectionKind, sectionName: string) => {
      const cur = dashboardRef.current;
      const declared = cur
        ? sectionsFor(cur, kind).find((s) => s.name === sectionName)
        : undefined;
      if (!declared) handleSectionOp({ op: 'materialize', kind });
      setSectionModal({
        open: true,
        kind,
        target: declared ?? { name: sectionName },
        fromManager: false,
      });
    },
    [handleSectionOp],
  );
  // A section is edited from where it is seen: its header carries the same "…"
  // a component's chrome does. Named sections only — the unsectioned bucket has
  // no header to host it.
  const renderGridSectionAction = (sectionName: string | null) => {
    if (sectionName === null) return null;
    const action = (
      <SectionActionButton
        label={`Edit “${sectionName}”`}
        onActivate={() => openSectionEditor('grid', sectionName)}
      />
    );
    // A persistent section this tab owns but excludes: the viewer leaves it
    // out here, the editor keeps it so it can still be edited. Marked, so the
    // author doesn't wonder why readers of this tab never see it.
    const spec = ((dashboard?.grid_sections as FilterSectionSpec[] | undefined) || []).find(
      (s) => s.name === sectionName,
    );
    const here = activeTab ? tabLinkKey(tabDisplayName(activeTab)) : '';
    const hiddenHere = Boolean(
      here && spec?.persistent && spec.exclude_tabs?.some((t) => tabLinkKey(t) === here),
    );
    if (!hiddenHere) return action;
    return (
      <Group gap={6} wrap="nowrap">
        <Tooltip
          label="Excluded from this tab: readers see it on the dashboard's other tabs only. Shown here so it can be edited."
          withArrow
          multiline
          w={260}
        >
          <Badge size="sm" variant="light" color="gray" leftSection={<Icon icon="mdi:eye-off-outline" width={12} />}>
            Hidden on this tab
          </Badge>
        </Tooltip>
        {action}
      </Group>
    );
  };
  // Filter names and dc_ids are resolved against the family, not just this
  // tab: a fanned-out control has no entry in this dashboard's metadata, so
  // the active-filter summary would fall back to the raw column name.
  const summaryMetadata = useMemo(() => {
    const own = dashboard?.stored_metadata || [];
    const seen = new Set(own.map((m) => m.index));
    const extras = foreignPersistentSections
      .flatMap((s) => s.components.map((c) => c.metadata))
      .filter((m) => !seen.has(m.index));
    return extras.length ? [...own, ...extras] : own;
  }, [dashboard, foreignPersistentSections]);
  // Sections offered by the filter controls' ⋮ menus. Keyed on the spec list
  // rather than the whole dashboard so a card value or layout nudge doesn't
  // re-render every overlay.
  const filterSections = useMemo(
    () => dashboard?.filter_sections ?? [],
    [dashboard?.filter_sections],
  );
  // A filter can also move into a filter bar — a grid section shown as a
  // strip, or a section of tiles with a bar of its own — and a tile cannot
  // join a strip, so the two menus split the bars between them. A bar wins a
  // name clash with a filter section: a component naming that section is
  // drawn in the bar (see `isBarMember`).
  const stripSpecs = useMemo(
    () =>
      ((dashboard?.grid_sections as FilterSectionSpec[] | undefined) ?? [])
        .filter(isBarSection)
        .map((s) => (s.icon ? s : { ...s, icon: 'mdi:tune-variant' })),
    [dashboard?.grid_sections],
  );
  const filterMoveSections = useMemo(() => {
    if (stripSpecs.length === 0) return filterSections;
    const bars = new Set(stripSpecs.map((s) => s.name));
    return [...filterSections.filter((s) => !bars.has(s.name)), ...stripSpecs];
  }, [filterSections, stripSpecs]);
  const tileMoveSections = useMemo(
    () =>
      ((dashboard?.grid_sections as FilterSectionSpec[] | undefined) ?? []).filter(
        (s) => !isStripSection(s),
      ),
    [dashboard?.grid_sections],
  );
  // How many controls move together, per component. Precomputed once instead of
  // per overlay so the callback below can depend on this rather than on the
  // whole `dashboard`.
  const filterGroupSizes = useMemo(() => {
    const sizes = new Map<string, number>();
    const metadata = dashboard?.stored_metadata ?? [];
    for (const m of metadata) {
      if (m.group) sizes.set(m.index, groupWith(metadata, m.index).size);
    }
    return sizes;
  }, [dashboard?.stored_metadata]);

  // Per-filter edit / duplicate / delete menu. FilterPanel injects it into
  // each control's chrome, including controls nested inside a group card.
  const renderFilterItemOverlay = useCallback(
    (component: StoredMetadata) =>
      // A control fanned out from a sibling tab can share a bucket with this
      // tab's own filters when both sections carry the same name. It is not in
      // this document, so none of these actions could reach it.
      !ownComponentIndices.has(component.index) ? null : (
      <GridItemEditOverlay
        dashboardId={dashboardId!}
        componentId={component.index}
        editMode
        onDelete={handleDeleteComponent}
        onDuplicate={handleDuplicateComponent}
        componentType={component.component_type}
        sections={filterMoveSections}
        currentSection={component.section ?? null}
        onMoveToSection={handleMoveToSection}
        groupSize={filterGroupSizes.get(component.index) ?? 1}
        // Filters need history as much as charts do: a dropdown that became a
        // segmented control keeps its title and column, so its history is the
        // only place the change is visible at all.
        onOpenHistory={openComponentHistory}
      />
    ),
    [
      dashboardId,
      handleDeleteComponent,
      handleDuplicateComponent,
      filterMoveSections,
      handleMoveToSection,
      filterGroupSizes,
      ownComponentIndices,
      openComponentHistory,
    ],
  );

  const cardComponents = useMemo(
    () =>
      (dashboard?.stored_metadata || []).filter(
        (m) => m.component_type === 'card',
      ),
    [dashboard],
  );
  const otherComponents = useMemo(
    () =>
      (dashboard?.stored_metadata || []).filter(
        (m) =>
          m.component_type !== 'card' &&
          m.component_type !== 'interactive' &&
          // Floating maps and 3D structures live in the floating panels, not
          // the grid (see App.tsx).
          !isFloatingComponent(m),
      ),
    [dashboard],
  );

  // Tab family: parent dashboard + its child tabs (mirrors App.tsx).
  const tabSiblings = useMemo(() => {
    // Not gated on `dashboard`: the seeded family draws the rail before it lands.
    if (!allDashboards.length) return [] as DashboardSummary[];
    const dashId = String(
      dashboard?.dashboard_id || dashboard?._id || dashboardId || '',
    );
    const current = allDashboards.find((d) => d.dashboard_id === dashId);
    const parentId = current?.parent_dashboard_id || dashId;
    const family = allDashboards.filter(
      (d) => d.dashboard_id === parentId || d.parent_dashboard_id === parentId,
    );
    return family.sort((a, b) => {
      // Mirrors depictio/dash/layouts/tab_callbacks.py: parent (tab_order=0) first,
      // then children sorted by tab_order. Title is a stable tiebreaker.
      const ao = a.tab_order ?? (a.parent_dashboard_id ? 1 : 0);
      const bo = b.tab_order ?? (b.parent_dashboard_id ? 1 : 0);
      if (ao !== bo) return ao - bo;
      return (a.title || '').localeCompare(b.title || '');
    });
  }, [dashboard, allDashboards, dashboardId]);

  const activeTab = useMemo(
    () => tabSiblings.find((d) => d.dashboard_id === dashboardId) || null,
    [tabSiblings, dashboardId],
  );
  // The family's existing groups, offered when a tab is created or edited.
  const tabGroupOptions = useMemo(() => tabGroupNames(tabSiblings), [tabSiblings]);
  // The names `exclude_tabs` matches against, offered by the section form.
  const tabNames = useMemo(() => tabSiblings.map(tabDisplayName), [tabSiblings]);
  // Where a component's "Copy to tab…" can send it: every other tab.
  const copyTargets = useMemo(
    () => tabSiblings.filter((d) => d.dashboard_id !== dashboardId),
    [tabSiblings, dashboardId],
  );

  /**
   * Copy to tab: add a copy of the component to a sibling tab's document and
   * save that tab. The target is fetched fresh rather than taken from any
   * cache, and saved through the same `/save` this tab uses; this tab's own
   * document is not touched, so a pending layout save here is unaffected.
   */
  const handleCopyToTab = useCallback(
    async (componentId: string, targetId: string) => {
      const cur = dashboardRef.current;
      const source = cur?.stored_metadata?.find((m) => m.index === componentId);
      const targetTab = tabSiblings.find((d) => d.dashboard_id === targetId);
      if (!cur || !source || !targetTab) return;
      const targetName = tabDisplayName(targetTab);
      const newId =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : fallbackUuid();
      try {
        const target = await fetchDashboard(targetId);
        const { dashboard: next, component } = copyComponentToTab({
          source,
          sourceLayoutData: cur.right_panel_layout_data,
          target,
          newId,
        });
        await saveDashboard(targetId, next);
        notifications.show({
          color: 'teal',
          title: `Copied to “${targetName}”`,
          message: (
            <Stack gap={2}>
              <Text size="sm">
                {component.section
                  ? `At the bottom of its “${component.section}” section there.`
                  : next.grid_sections?.length
                    ? // Unsectioned tiles are drawn above a tab's sections.
                      'Above that tab’s sections, in none of them: “Move to section” there files it.'
                    : 'At the bottom of that tab.'}
              </Text>
              <Anchor href={appUrl(dashboardHref(targetId, 'edit'))} size="sm" fw={600}>
                Open “{targetName}”
              </Anchor>
            </Stack>
          ),
          autoClose: 6000,
        });
      } catch (err) {
        console.error('[EditorApp] copy to tab failed:', err);
        notifications.show({
          color: 'red',
          title: `Copy to “${targetName}” failed`,
          message: err instanceof Error ? err.message : String(err),
          autoClose: 5000,
        });
      }
    },
    [tabSiblings],
  );

  /**
   * Highlight on: add a highlight of the figure to another tab, a reference
   * that renders the figure from this tab rather than a copy of it. Fetched
   * and saved like a copy; this tab's document is not touched.
   */
  const handleHighlightOnTab = useCallback(
    async (componentId: string, targetId: string) => {
      const cur = dashboardRef.current;
      const source = cur?.stored_metadata?.find((m) => m.index === componentId);
      const targetTab = tabSiblings.find((d) => d.dashboard_id === targetId);
      const sourceTab = tabSiblings.find((d) => d.dashboard_id === dashboardId);
      if (!cur || !source || !targetTab || !dashboardId) return;
      const targetName = tabDisplayName(targetTab);
      const newId =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : fallbackUuid();
      try {
        const target = await fetchDashboard(targetId);
        const { dashboard: next } = highlightOnTab({
          source,
          sourceComponents: cur.stored_metadata,
          sourceDashboardId: dashboardId,
          sourceTabName: sourceTab ? tabDisplayName(sourceTab) : cur.title ?? '',
          sourceLayoutData: cur.right_panel_layout_data,
          target,
          newId,
        });
        await saveDashboard(targetId, next);
        notifications.show({
          color: 'teal',
          title: `Highlighted on “${targetName}”`,
          message: (
            <Stack gap={2}>
              <Text size="sm">
                {next.grid_sections?.length
                  ? 'Above that tab’s sections: “Move to section” there files it, its menu’s Edit sets its title and style.'
                  : 'At the bottom of that tab. Its menu’s Edit sets its title and style.'}
              </Text>
              <Anchor href={appUrl(dashboardHref(targetId, 'edit'))} size="sm" fw={600}>
                Open “{targetName}”
              </Anchor>
            </Stack>
          ),
          autoClose: 6000,
        });
      } catch (err) {
        console.error('[EditorApp] highlight on tab failed:', err);
        notifications.show({
          color: 'red',
          title: `Highlight on “${targetName}” failed`,
          message: err instanceof Error ? err.message : String(err),
          autoClose: 5000,
        });
      }
    },
    [tabSiblings, dashboardId],
  );
  const parentTab = useMemo(
    () => tabSiblings.find((d) => !d.parent_dashboard_id) || null,
    [tabSiblings],
  );
  // The reader's chrome style (Glass or Classic, see chrome/variants).
  useChromeVariant();

  const handleResetAllFilters = useCallback(() => {
    setFilters([]);
    // Mirrors App.tsx: group filters narrow the dashboard too.
    groupsApi.deactivateAllGroupFilters();
  }, [groupsApi.deactivateAllGroupFilters]);
  // A bar's "Reset" (App.tsx): its own controls' values go, nothing else.
  const handleResetFilterIndices = useCallback((indices: string[]) => {
    const drop = new Set(indices);
    setFilters((prev) => prev.filter((f) => !(drop.has(f.index) && f.source === undefined)));
  }, []);
  // The tab-wide filters, for what sits in no section (the maps).
  const tabFilters = useMemo(
    () => filtersInScope(combinedFilters, filterScopes, null),
    [combinedFilters, filterScopes],
  );

  // Filter-active groups as removable active-filter summary rows.
  const groupSummaryRows = groupsApi.summaryRows;
  // Memoised for the grid's per-item render memo (mirrors App.tsx).
  const groupRender = useMemo(
    () =>
      runSplit
        ? {
            groups: runSplit.groups,
            colorByGroup: true,
            display: 'facet' as const,
            showOther: runSplit.showOther,
            keepColor: true,
            // "All" first, then each new run, then the runs seen before.
            showOverall: true,
          }
        : runOverlay
          ? {
              // One panel: the new runs in the dashboard's colour, the runs
              // seen before in grey (mirrors App.tsx).
              groups: runOverlay.groups,
              colorByGroup: true,
              display: 'color' as const,
              showOther: runOverlay.showOther,
              keepColor: false,
            }
          : resolveGroupRender(
              groupsApi.colorBy,
              groupsApi.renderGroups,
              colorByColumnRender,
              groupsApi.displayMode,
              groupsApi.showOther,
            ),
    [
      groupsApi.colorBy,
      groupsApi.renderGroups,
      colorByColumnRender,
      groupsApi.displayMode,
      groupsApi.showOther,
      runSplit,
      runOverlay,
    ],
  );
  // The view on screen as the one object the exports take (mirrors App.tsx),
  // so Settings > Export works from the editor too: it is where the author
  // customises the report.
  const computedColorScheme = useComputedColorScheme('light');
  const getAnalysisState = useCallback(
    () =>
      buildAnalysisState({
        filters: combinedFilters,
        groups: groupsApi.groups,
        colorBy: groupsApi.colorBy,
        displayMode: groupsApi.displayMode,
        showOther: groupsApi.showOther,
        showOverall: groupsApi.showOverall,
        compareInCards: groupsApi.compareInCards,
        funnel: { enabled: dashboard?.funnel_filtering ?? true, order: [] },
        splitPanels: groupRender ? panelsForGrouping(groupRender, combinedFilters) : [],
        // Time travel in the editor exports the data it shows.
        dataVersions: timeTravelling ? { asOfVersionId, pins: dataPins } : null,
        dashboardId: dashboardId ?? '',
        familyId: groupingScopeId ?? null,
        theme: computedColorScheme,
      }),
    [
      combinedFilters,
      groupsApi.groups,
      groupsApi.colorBy,
      groupsApi.displayMode,
      groupsApi.showOther,
      groupsApi.showOverall,
      groupsApi.compareInCards,
      dashboard?.funnel_filtering,
      groupRender,
      timeTravelling,
      asOfVersionId,
      dataPins,
      dashboardId,
      groupingScopeId,
      computedColorScheme,
    ],
  );
  // A view that redraws the canvas is no edit. The click that turned it on
  // armed `userActedRef`, and a grid re-measuring what it now draws would
  // report a layout that gets saved: disarm it, as for a server copy. The
  // next click or key press arms it again. Done during render, like the fetch
  // generation in App.tsx: the grid's layout callbacks run in the same commit,
  // before any effect of this component could.
  const lastRunNewsRef = useRef(runNews);
  if (lastRunNewsRef.current !== runNews) {
    lastRunNewsRef.current = runNews;
    userActedRef.current = false;
  }

  // Reset sits in the Analysis panel's header: every analysis mode back to
  // defaults, and no grouping source. The labels themselves are kept.
  const analysisHasSource = labelColumnChoices.some((l) => l.active);
  const canResetAnalysisNow = canResetAnalysis({
    colorBy: groupsApi.colorBy,
    compareInCards: groupsApi.compareInCards,
    displayMode: groupsApi.displayMode,
    showOther: groupsApi.showOther,
    showOverall: groupsApi.showOverall,
    hasSource: analysisHasSource,
  });
  const resetAnalysis = () => {
    groupsApi.resetAnalysis();
    if (analysisHasSource) pickLabelColumn?.(null);
  };

  // The Grouping panel's body, mounted in the header popover (mirrors App.tsx).
  const groupsSection = (
    <SelectionGroupsPanel
      filters={filters}
      components={dashboard?.stored_metadata ?? []}
      groups={groupsApi.groups}
      colorBy={groupsApi.colorBy}
      colorByColumns={colorByColumns}
      compareInCards={groupsApi.compareInCards}
      onCreateGroup={groupingSource.createGroup}
      createFailure={groupingSource.createFailure}
      namingGroups={groupingSource.namingGroups}
      notice={groupingSource.notice}
      onDismissNotice={groupingSource.dismissNotice}
      onClearSelection={handleFilterChange}
      onUpdateGroup={groupingSource.updateGroup}
      onDeleteGroup={groupingSource.deleteGroup}
      onToggleGroupFilter={groupsApi.toggleGroupFilter}
      onColorByChange={groupsApi.setColorBy}
      onCompareInCardsChange={groupsApi.setCompareInCards}
      displayMode={groupsApi.displayMode}
      onDisplayModeChange={groupsApi.setDisplayMode}
      showOther={groupsApi.showOther}
      onShowOtherChange={groupsApi.setShowOther}
      showOverall={groupsApi.showOverall}
      onShowOverallChange={groupsApi.setShowOverall}
      labelColumns={labelColumnChoices}
      onPickLabelColumn={pickLabelColumn}
      onOpenMetadata={() => handleMetadataOpenChange(true)}
      groupRows={groupRows}
      onFocusTile={(id) => void focusSpotlightTile(id)}
    />
  );

  // ---- Realtime: WebSocket subscription mirrors App.tsx ---------------------
  const [realtimeMode, setRealtimeMode] = useState<RealtimeMode>(() => {
    try {
      const v = localStorage.getItem('depictio.realtime.mode');
      return v === 'auto' ? 'auto' : 'manual';
    } catch {
      return 'manual';
    }
  });
  const [realtimePaused, setRealtimePaused] = useState(false);
  const persistRealtimeMode = useCallback((next: RealtimeMode) => {
    setRealtimeMode(next);
    try {
      localStorage.setItem('depictio.realtime.mode', next);
    } catch {
      // ignore quota / private mode
    }
  }, []);
  const triggerRealtimeRefresh = useCallback(() => {
    setFilters((prev) => [...prev]);
  }, []);
  const [journal, appendJournal, clearJournal] = useRealtimeJournal(50);

  // Per-batch highlight (mirrors App.tsx). Live arrivals glow transiently;
  // the event log can pin a past batch. The nonce re-arms the fade window.
  const [activeHighlight, setActiveHighlight] = useState<ActiveHighlight | null>(null);
  const highlightNonce = useRef(0);
  const applyHighlight = useCallback(
    (batch: { idColumn?: string; ids: string[] }, dcId?: string, sticky = false, batchKey?: string) => {
      highlightNonce.current += 1;
      const nonce = highlightNonce.current;
      setActiveHighlight((prev) => {
        // A live (non-sticky) arrival must not replace a pinned batch.
        if (!sticky && prev?.sticky) return prev;
        return { ...batch, dcId, sticky, batchKey, nonce };
      });
    },
    [],
  );
  const handleHighlightBatch = useCallback(
    (entry: RealtimeJournalEntry) => {
      const batch = batchIdsFromPayload(entry.payload);
      if (!batch) return;
      applyHighlight(batch, entry.dataCollectionId, true, entry.receivedAt);
    },
    [applyHighlight],
  );
  const handleClearHighlight = useCallback(() => setActiveHighlight(null), []);

  const onRealtimeUpdate = useCallback(
    (
      event: {
        event_type: string;
        data_collection_id?: string;
        dashboard_id?: string;
        payload?: Record<string, unknown>;
      },
      auto: boolean,
    ) => {
      const payload = event.payload || {};
      const op = payload.operation as string | undefined;
      const tag = payload.data_collection_tag as string | undefined;
      const summary =
        [op && `op=${op}`, tag && `tag=${tag}`].filter(Boolean).join(' ') ||
        event.event_type;
      appendJournal({
        eventType: event.event_type,
        dataCollectionId: event.data_collection_id,
        dashboardId: event.dashboard_id,
        summary,
        payload,
      });
      if (auto) {
        const batch = batchIdsFromPayload(payload);
        if (batch) applyHighlight(batch, event.data_collection_id, false);
        triggerRealtimeRefresh();
        return;
      }
      notifications.show({
        title: 'Data updated',
        message: 'A linked data collection just changed. Click to refresh.',
        color: 'blue',
        autoClose: 8000,
        onClick: () => triggerRealtimeRefresh(),
      });
    },
    [triggerRealtimeRefresh, appendJournal, applyHighlight],
  );
  // Gated on the project's ``realtime.enabled`` flag (project.yaml). Static
  // projects never mount the WebSocket / indicator.
  const realtimeEnabled = Boolean(dashboard?.project_realtime?.enabled);
  const realtime = useDataCollectionUpdates(dashboardId, {
    enabled: realtimeEnabled && Boolean(dashboardId),
    mode: realtimeMode,
    paused: realtimePaused,
    onUpdate: onRealtimeUpdate,
  });

  const handleAddComponent = useCallback(() => {
    if (!dashboardId) return;
    const newId =
      typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : fallbackUuid();
    // React-side stepper page (was: cross-origin Dash editor).
    window.location.assign(
      appUrl(`/dashboard-edit/${dashboardId}/component/add/${newId}`),
    );
  }, [dashboardId]);

  /** Refetch the family's tab list so tab edits show up in the sidebar
   *  without a full page reload. Called after every tab write (edit, delete,
   *  reorder, regroup), each of which also records a version of the family on
   *  the server, so the version list follows along. */
  const refreshTabList = useCallback(async () => {
    void reloadVersions();
    try {
      const all = dashboardId ? await fetchAllDashboards({ familyOf: dashboardId }) : [];
      setAllDashboards(all);
      // A renamed, added or removed tab is what the viewer should seed next.
      writeCachedTabFamily(all);
    } catch (err) {
      console.warn('[EditorApp] refresh tab list failed:', err);
    }
  }, [reloadVersions, dashboardId]);

  const openCreateTabModal = useCallback((group?: string | null) => {
    setTabModalState({
      open: true,
      mode: 'create',
      target: null,
      submitting: false,
      group: group ?? null,
    });
  }, []);

  // Tab groups: the sidebar's group menus, "+ New group" and a tab's "Move to
  // group". Persisted as tab patches + a reorder, then the list refreshes.
  const tabGroupActions = useTabGroupActions({
    tabs: tabSiblings,
    refresh: refreshTabList,
    openCreateTab: openCreateTabModal,
  });

  const openEditTabModal = useCallback((tab: DashboardSummary) => {
    setTabModalState({
      open: true,
      mode: 'edit',
      target: tab,
      submitting: false,
    });
  }, []);

  const closeTabModal = useCallback(() => {
    setTabModalState((s) => ({ ...s, open: false, submitting: false }));
  }, []);

  const handleTabModalSubmit = useCallback(
    async (payload: TabModalSubmitPayload) => {
      setTabModalState((s) => ({ ...s, submitting: true }));
      try {
        if (tabModalState.mode === 'create') {
          // Resolve parent: the current dashboard is either the parent itself
          // (main tab) or a child whose `parent_dashboard_id` points at it.
          const cur = dashboardRef.current;
          const currentSummary = allDashboards.find(
            (d) => d.dashboard_id === dashboardId,
          );
          const parentId =
            currentSummary?.parent_dashboard_id ||
            String(cur?.dashboard_id || dashboardId || '');
          if (!parentId) throw new Error('No parent dashboard id available.');
          const newId = await createTab(parentId, {
            title: payload.title,
            tab_icon: payload.tab_icon,
            tab_icon_color: payload.tab_icon_color,
            tab_group: payload.tab_group,
          });
          notifications.show({
            color: 'teal',
            title: 'Tab created',
            message: payload.title,
            autoClose: 2000,
          });
          setTabModalState({
            open: false,
            mode: 'create',
            target: null,
            submitting: false,
          });
          // Navigate to the new tab — preserves edit mode via the same
          // `/dashboard-edit/{id}` route we're already on.
          window.location.assign(appUrl(`/dashboard-edit/${newId}`));
          return;
        }

        const target = tabModalState.target;
        if (!target) throw new Error('No tab to edit.');
        await updateTab(target.dashboard_id, payload);
        notifications.show({
          color: 'teal',
          title: 'Tab updated',
          message: payload.title,
          autoClose: 2000,
        });
        setTabModalState({
          open: false,
          mode: 'edit',
          target: null,
          submitting: false,
        });
        await refreshTabList();
      } catch (err) {
        console.error('[EditorApp] tab modal submit failed:', err);
        notifications.show({
          color: 'red',
          title: 'Tab save failed',
          message: err instanceof Error ? err.message : String(err),
          autoClose: 4000,
        });
        setTabModalState((s) => ({ ...s, submitting: false }));
      }
    },
    [
      tabModalState.mode,
      tabModalState.target,
      dashboardId,
      allDashboards,
      refreshTabList,
    ],
  );

  const handleDeleteTab = useCallback(
    async (tab: DashboardSummary) => {
      // Backend rejects deleting the main tab — guard here too so we never
      // even attempt the call (also keeps the menu intent clear).
      if (!tab.parent_dashboard_id) {
        notifications.show({
          color: 'red',
          title: 'Cannot delete main tab',
          message: 'Delete the parent dashboard from /dashboards instead.',
          autoClose: 3000,
        });
        return;
      }
      if (
        typeof window !== 'undefined' &&
        !window.confirm(`Delete tab "${tab.title || tab.dashboard_id}"?`)
      ) {
        return;
      }
      try {
        await deleteTab(tab.dashboard_id);
        notifications.show({
          color: 'teal',
          title: 'Tab deleted',
          message: tab.title || tab.dashboard_id,
          autoClose: 2000,
        });
        // Navigate to the parent (or first remaining sibling) so we don't
        // sit on a now-deleted dashboard id.
        const parentId = tab.parent_dashboard_id;
        if (tab.dashboard_id === dashboardId && parentId) {
          window.location.assign(appUrl(`/dashboard-edit/${parentId}`));
        } else {
          await refreshTabList();
        }
      } catch (err) {
        console.error('[EditorApp] delete tab failed:', err);
        notifications.show({
          color: 'red',
          title: 'Delete tab failed',
          message: err instanceof Error ? err.message : String(err),
          autoClose: 4000,
        });
      }
    },
    [dashboardId, refreshTabList],
  );

  const handleMoveTab = useCallback(
    async (tab: DashboardSummary, direction: 'up' | 'down') => {
      // Build the new ordering by swapping `tab` with its neighbor in the
      // child-only list, as the sidebar shows it: grouped, so the neighbor is
      // the one above or below in the same group, and a move renumbers the
      // whole list in that order (which also gathers a group an author had
      // interleaved). The main tab keeps tab_order=0 and isn't part of the
      // reorder payload.
      const family = tabSiblings.length
        ? tabSiblings
        : allDashboards.filter((d) => d.parent_dashboard_id === tab.parent_dashboard_id);
      const sections = groupTabs(family).map((section) =>
        section.tabs.filter((t) => t.parent_dashboard_id),
      );
      const section = sections.find((ts) =>
        ts.some((c) => c.dashboard_id === tab.dashboard_id),
      );
      if (!section) return;
      const idx = section.findIndex((c) => c.dashboard_id === tab.dashboard_id);
      const swapIdx = direction === 'up' ? idx - 1 : idx + 1;
      if (swapIdx < 0 || swapIdx >= section.length) return;

      [section[idx], section[swapIdx]] = [section[swapIdx], section[idx]];
      const tabOrders = sections.flat().map((c, i) => ({
        dashboard_id: c.dashboard_id,
        tab_order: i + 1,
      }));
      const parentId = tab.parent_dashboard_id;
      if (!parentId) return;
      try {
        await reorderTabs(parentId, tabOrders);
        await refreshTabList();
      } catch (err) {
        console.error('[EditorApp] reorder tabs failed:', err);
        notifications.show({
          color: 'red',
          title: 'Reorder failed',
          message: err instanceof Error ? err.message : String(err),
          autoClose: 4000,
        });
      }
    },
    [tabSiblings, allDashboards, refreshTabList],
  );

  /** Closing a sections dialog flushes the debounce: the next thing a user does
   *  after touching sections is often "Edit" or "Add", both of which navigate
   *  away with `window.location.assign` and would drop a pending save. */
  const flushSectionSave = useCallback(() => {
    if (!dashboardId) return;
    const cur = dashboardRef.current;
    if (!cur) return;
    if (saveTimer.current) {
      clearTimeout(saveTimer.current);
      saveTimer.current = null;
    }
    setSaveStatus('saving');
    saveDashboard(dashboardId, cur)
      .then(() => setSaveStatus('saved'))
      .catch((err) => {
        console.error('[EditorApp] section save failed:', err);
        setSaveStatus('error');
      });
  }, [dashboardId]);

  const handleCloseSections = useCallback(() => {
    closeSections();
    flushSectionSave();
  }, [closeSections, flushSectionSave]);

  /** Cancel and save both land here. Returning to the manager when that is
   *  where the dialog came from is what makes editing several sections in a
   *  row bearable. */
  const handleCloseSectionModal = useCallback(() => {
    // Outside the updater: React re-invokes those in dev, and this one opens a
    // dialog.
    if (sectionModal.fromManager) openSections();
    setSectionModal((prev) => ({ ...prev, open: false }));
    flushSectionSave();
  }, [sectionModal.fromManager, openSections, flushSectionSave]);

  /** "Manage all sections", the other direction of the same swap. */
  const handleManageAllSections = useCallback(() => {
    setSectionModal((prev) => ({ ...prev, open: false, fromManager: false }));
    openSections();
    flushSectionSave();
  }, [openSections, flushSectionSave]);

  const handleManagerAdd = useCallback(
    (kind: SectionKind) => {
      closeSections();
      setSectionModal({ open: true, kind, target: null, fromManager: true });
    },
    [closeSections],
  );
  const handleManagerEdit = useCallback(
    (kind: SectionKind, spec: FilterSectionSpec) => {
      closeSections();
      setSectionModal({ open: true, kind, target: spec, fromManager: true });
    },
    [closeSections],
  );
  /** The header's Add menu: a new grid section, the common case. */
  const handleAddSection = useCallback(
    () => setSectionModal({ open: true, kind: 'grid', target: null, fromManager: false }),
    [],
  );

  /** A persistent section can only be changed where it is declared. Rather
   *  than leave it inert on every other tab, its header carries a jump to the
   *  tab that owns it. Flushes first: the navigation is a full page load and
   *  would drop a pending layout save. */
  const goToOwnerTab = (ownerDashboardId: string) => {
    flushSectionSave();
    window.location.assign(appUrl(`/dashboard-edit/${ownerDashboardId}`));
  };
  const renderPersistentSectionAction = (section: PersistentSection) => (
    <SectionActionButton
      label={`Owned by ${
        section.owner_tab_title ? `“${section.owner_tab_title}”` : 'another tab'
      } — open that tab to edit it`}
      ariaLabel="Edit on the owning tab"
      onActivate={() => goToOwnerTab(section.owner_dashboard_id)}
    />
  );
  // The viewer's fan-out, previewed: read-only surfaces of their own, so a
  // foreign section is visible while laying this tab out without ever entering
  // its editable grid. Handed to the grid as `beforeSections` so it lands after
  // this tab's own unsectioned components. Declared here, below the section
  // action renderer and `groupRender`: it reads both.
  const topSectionsHost =
    topGridSections.length > 0 ? (
      <div>
        <PersistentSectionsHost
          sections={topGridSections}
          familyId={crossTab.familyId}
          slot="top"
          filters={filters}
          filterScopes={filterScopes}
          onResetBarFilters={handleResetFilterIndices}
          onFilterChange={handleFilterChange}
          groupRender={groupRender}
          bulkOptions={bulkOptions}
          renderSectionActions={renderPersistentSectionAction}
          autofit={dashboard?.autofit !== false}
        />
      </div>
    ) : null;

  // The panel's list also holds the persistent sections a sibling tab owns.
  // Those get the jump instead of this tab's editor: the modal only knows this
  // dashboard's own specs. The grid needs no such branch — its foreign sections
  // render in `PersistentSectionsHost`, which takes its own action.
  const foreignFilterSectionsByName = new Map(
    foreignFilterSections.map((s) => [s.spec.name, s] as const),
  );
  const renderPanelSectionAction = (sectionName: string | null) => {
    if (sectionName === null) return null;
    const foreign = foreignFilterSectionsByName.get(sectionName);
    if (foreign) return renderPersistentSectionAction(foreign);
    return (
      <SectionActionButton
        label={`Edit “${sectionName}”`}
        onActivate={() => openSectionEditor('filter', sectionName)}
      />
    );
  };

  /**
   * Reload the family after a restore landed on the server.
   *
   * Cancels the pending debounced save first. Without that, a drag from just
   * before the restore fires ~500 ms later and POSTs the *pre-restore* state
   * back over the freshly restored document — the dashboard visibly reverts a
   * moment after the success notification, which reads as "restore did not
   * work". The layout listeners also fire on remount with the new layout,
   * which `layoutsEqual` then correctly treats as a no-op.
   *
   * A restore can delete the tab being edited (a version that predates it).
   * Staying would leave its grid on screen, and the next drag would `/save`
   * it back into existence from the stale state, so the editor leaves for the
   * family's main tab instead: when the version is known not to hold the tab,
   * or when the refetch answers 404. Any other refetch failure is shown, not
   * swallowed: the editor would otherwise sit on the pre-restore state.
   *
   * Also reloads the version list, which now starts with the `restore` row
   * (and the pre-restore state it captured first): the settings stay open on
   * History and show it, and the tile menu's History entry sees it too. And
   * the cross-tab components, since a restore can change the parent's
   * persistent sections and floating maps as well.
   */
  const handleRestored = useCallback(
    (outcome?: RestoreOutcome) => {
      if (!dashboardId) return;
      if (saveTimer.current) {
        clearTimeout(saveTimer.current);
        saveTimer.current = null;
      }
      setSaveStatus('idle');
      const familyMainId =
        outcome?.familyId ||
        (dashboardRef.current?.parent_dashboard_id as string | null | undefined) ||
        crossTab.familyId ||
        dashboardId;
      const leave = () => {
        leavingRef.current = true;
        if (saveTimer.current) {
          clearTimeout(saveTimer.current);
          saveTimer.current = null;
        }
        window.location.assign(appUrl(dashboardHref(String(familyMainId), 'edit')));
      };
      const removed =
        outcome?.removesCurrentTab ||
        Boolean(outcome?.result.deleted_tab_ids?.includes(dashboardId));
      if (removed && String(familyMainId) !== dashboardId) {
        leave();
        return;
      }
      // A restore can rename, recreate or delete tabs, so the sidebar and the
      // header breadcrumb need the family again, not just this tab. This also
      // reloads the version list.
      void refreshTabList();
      crossTab.reload();
      fetchDashboard(dashboardId)
        .then(applyServerDashboard)
        .catch((err) => {
          if (isHttpStatus(err, 404) && String(familyMainId) !== dashboardId) {
            leave();
            return;
          }
          notifications.show({
            color: 'red',
            title: 'Could not reload the restored dashboard',
            message: `${err instanceof Error ? err.message : String(err)}. Reload the page before editing.`,
          });
        });
    },
    [dashboardId, applyServerDashboard, refreshTabList, crossTab],
  );

  /** Force-save: cancel any pending debounce and POST current state now.
   *  Mirrors depictio/dash/layouts/save.py:save_dashboard_minimal — uses
   *  Mantine notifications for success/failure feedback (no persistent header
   *  text). */
  const handleForceSave = useCallback(async () => {
    if (!dashboardId) return;
    const cur = dashboardRef.current;
    if (!cur) return;
    if (saveTimer.current) {
      clearTimeout(saveTimer.current);
      saveTimer.current = null;
    }
    setSaveStatus('saving');
    const notifId = notifications.show({
      loading: true,
      title: 'Saving dashboard…',
      message: '',
      autoClose: false,
      withCloseButton: false,
    });
    try {
      await saveDashboard(dashboardId, cur, { forceScreenshot: true });
      setSaveStatus('saved');
      notifications.update({
        id: notifId,
        loading: false,
        color: 'teal',
        title: 'Dashboard saved',
        message: '',
        icon: null,
        autoClose: 2000,
        withCloseButton: true,
      });
    } catch (err) {
      console.error('[EditorApp] force-save failed:', err);
      setSaveStatus('error');
      notifications.update({
        id: notifId,
        loading: false,
        color: 'red',
        title: 'Save failed',
        message: err instanceof Error ? err.message : String(err),
        icon: null,
        autoClose: 4000,
        withCloseButton: true,
      });
    }
  }, [dashboardId]);

  // ---- Guide --------------------------------------------------------------
  // The same page the viewer offers, plus the author's switch for it. Both
  // settings live on the main tab, for the whole family.
  const guideSettings = useMemo(
    () => resolveGuideSettings(dashboard, tabSiblings),
    [dashboard, tabSiblings],
  );
  const guide = useGuideRoute(Boolean(dashboard) && !loading && !error && guideSettings.enabled);
  const editorComponents = useMemo(
    () => [...cardComponents, ...otherComponents],
    [cardComponents, otherComponents],
  );
  const guideModel = useMemo(
    () =>
      guide.open && dashboard
        ? buildGuideModel({
            tabs: tabSiblings,
            currentId: dashboardId,
            components: editorComponents,
            gridSections: dashboard.grid_sections as FilterSectionSpec[] | undefined,
            fannedOutSections: foreignGridSections,
            panelComponents: leftComponents,
            panelSections: panelFilterSections,
            floating: crossTab.floating,
            // The header's own condition for the Analysis button.
            analysisAvailable: Boolean(dashboard),
            inspector: Boolean(inspectorControl),
            mode: 'edit',
            // The tile menu offers History only once a version exists.
            hasVersions: familyVersions.length > 0,
          })
        : null,
    [
      guide.open,
      familyVersions.length,
      dashboard,
      tabSiblings,
      dashboardId,
      editorComponents,
      foreignGridSections,
      leftComponents,
      panelFilterSections,
      crossTab.floating,
      inspectorControl,
    ],
  );
  const openGuideFromSidebar = useCallback(() => {
    guide.openGuide();
    if (isNarrow && mobileOpened) toggleMobile();
  }, [guide, isNarrow, mobileOpened, toggleMobile]);
  const closeGuideFromSidebar = useCallback(() => {
    guide.closeGuide();
    if (isNarrow && mobileOpened) toggleMobile();
  }, [guide, isNarrow, mobileOpened, toggleMobile]);
  useEffect(() => {
    if (guide.open) setAnalysisOpen(false);
  }, [guide.open]);
  // Before the dashboard search lands on something of this tab: as in the
  // viewer, the Guide and a phone's tab list cover the canvas, and a filter
  // lives in a drawer on a phone.
  const uncoverForSearch = useCallback(
    (index: string | null) => {
      if (guide.open) guide.closeGuide();
      if (isNarrow && mobileOpened) toggleMobile();
      if (index && isNarrow && leftComponents.some((m) => m.index === index)) openFilterDrawer();
    },
    [guide, isNarrow, mobileOpened, toggleMobile, leftComponents, openFilterDrawer],
  );
  // The tab's scope, as in the viewer: the banner under the header.
  const scope = useMemo(() => scopeUnits(summaryMetadata, filterScopes), [summaryMetadata, filterScopes]);
  /** Before the search leaves for another tab, which is a full page load: save
   *  what the debounce still holds, and wait for it, or a layout change made a
   *  moment ago leaves with the page. A failed save keeps the author here. */
  const saveBeforeLeaving = useCallback(async (): Promise<boolean> => {
    if (!dashboardId || !saveTimer.current) return true;
    clearTimeout(saveTimer.current);
    saveTimer.current = null;
    const cur = dashboardRef.current;
    if (!cur) return true;
    setSaveStatus('saving');
    try {
      await saveDashboard(dashboardId, cur);
      setSaveStatus('saved');
      return true;
    } catch (err) {
      console.error('[EditorApp] save before leaving the tab failed:', err);
      setSaveStatus('error');
      notifications.show({
        color: 'red',
        title: "Couldn't save this tab",
        message: 'Your last change is not saved yet, so you are still on this tab.',
      });
      return false;
    }
  }, [dashboardId]);

  /**
   * The Guide's author settings, from the settings' Guide section. They are
   * the main tab's: there, the full-document save every tab default takes;
   * from a child tab, the targeted tab patch on the main tab, shown at once in
   * the family list the Guide reads them from and refetched if it fails.
   */
  const handleGuideSettingsChange = useCallback(
    async (patch: Partial<GuideAuthorSettings>) => {
      if (!dashboardId) return;
      const cur = dashboardRef.current;
      if (!cur) return;
      const parentId =
        typeof cur.parent_dashboard_id === 'string' ? cur.parent_dashboard_id : null;
      const mainId = parentId || dashboardId;
      setAllDashboards((prev) =>
        prev.map((d) => (d.dashboard_id === mainId ? { ...d, ...patch } : d)),
      );
      setSaveStatus('saving');
      if (!parentId) {
        const next = { ...cur, ...patch };
        if (saveTimer.current) {
          clearTimeout(saveTimer.current);
          saveTimer.current = null;
        }
        applyDashboard(next);
        try {
          await saveDashboard(dashboardId, next);
          setSaveStatus('saved');
        } catch (err) {
          console.error('[EditorApp] guide settings save failed:', err);
          setSaveStatus('error');
        }
        return;
      }
      try {
        await updateTab(mainId, patch);
        setSaveStatus('saved');
      } catch (err) {
        console.error('[EditorApp] guide settings save failed:', err);
        setSaveStatus('error');
        notifications.show({
          color: 'red',
          title: "Couldn't save the Guide settings",
          message: err instanceof Error ? err.message : String(err),
        });
        void refreshTabList();
      }
    },
    [dashboardId, applyDashboard, refreshTabList],
  );

  // The page's regions, handed to the active chrome style's Shell (see
  // chrome/shell/types.ts), which decides where each one goes.
  const ready = Boolean(dashboard) && !loading && !error;
  const headerActions: HeaderAction[] = [];
  if (dashboard) {
    // "What's new" (#1397): a read of what changed since the author's last
    // visit. Renders nothing on a first visit, when nothing changed, or with
    // the feature off.
    headerActions.push({ id: 'changes', group: 'read', node: <ChangesHeaderButton /> });
    headerActions.push({
      id: 'analysis',
      group: 'read',
      node: (
        <GroupingHeaderControl
          groupCount={groupsApi.groups.length}
          colorBy={groupsApi.colorBy}
          opened={analysisOpen}
          onOpenedChange={handleAnalysisOpenChange}
          armed={analysisArmed}
          onToggle={handleAnalysisToggle}
          pushesContent={!isNarrow}
          onReset={resetAnalysis}
          canReset={canResetAnalysisNow}
        >
          {groupsSection}
        </GroupingHeaderControl>
      ),
    });
  }
  if (dashboard && dashboardId && hasMetadataTable) {
    headerActions.push({
      id: 'metadata',
      group: 'read',
      node: (
        <MetadataHeaderControl
          labelCount={annotationView?.columns.length ?? 0}
          opened={metadataOpen}
          onOpenedChange={handleMetadataOpenChange}
          pushesContent={!isNarrow}
          width={metadataWidth}
          onWidthChange={setMetadataWidth}
        >
          <AnnotationPanel
            dashboardId={dashboardId}
            projectId={dashboard?.project_id}
            tables={annotationTables}
            sharing={annotationTablesState}
            pins={annotationPins}
            state={annotationsState}
            onDataWritten={() => setPlotThemeTick((t) => t + 1)}
          />
        </MetadataHeaderControl>
      ),
    });
  }
  if (realtimeEnabled) {
    headerActions.push({
      id: 'realtime',
      group: 'read',
      node: (
        <span data-tour-id="realtime-indicator" style={{ display: 'inline-flex' }}>
          <RealtimeIndicator
            status={realtime.status}
            mode={realtimeMode}
            paused={realtimePaused}
            pendingUpdate={realtime.pendingUpdate}
            onModeChange={persistRealtimeMode}
            onPausedChange={setRealtimePaused}
            onAcknowledgePending={() => {
              realtime.acknowledgePending();
              triggerRealtimeRefresh();
            }}
            journal={journal}
            onClearJournal={clearJournal}
            onHighlightBatch={handleHighlightBatch}
            onClearHighlight={handleClearHighlight}
            activeHighlightKey={activeHighlight?.batchKey}
          />
        </span>
      ),
    });
  }
  const guideEntry =
      guideSettings.enabled && dashboard
        ? {
            open: guide.open,
            href: guide.href,
            onOpen: openGuideFromSidebar,
            onClose: closeGuideFromSidebar,
          }
        : undefined;
  // Docked: the authoring column (drag, overlays, section menus). Elsewhere
  // (the phone drawer, a layout's popover): the reading form — drag-reordering
  // needs a stable panel width to lay its grid out against.
  const filterPanel = (opts?: FilterPanelOptions) =>
    !dashboard ? null : opts?.docked ? (
      <FilterPanel
        components={leftComponents}
        allMetadata={summaryMetadata}
        filters={filters}
        onFilterChange={handleFilterChange}
        onResetAllFilters={handleResetAllFilters}
        layoutData={dashboard.left_panel_layout_data}
        filterSections={panelFilterSections}
        readOnlySections={readOnlyPanelSections}
        renderSectionActions={renderPanelSectionAction}
        dashboardId={dashboardId}
        stateScopeId={panelScopeId}
        headerActions={
          <>
            <MapPanelControl panel={mapPanel} />
            <MapPanelControl panel={structurePanel} />
            <MapPanelControl panel={genomePanel} />
          </>
        }
        // No refreshTick: the editor threads no realtime refresh
        // counter into any of its grids, so the left panel matches
        // RightComponentGrid rather than inventing state here.
        editMode
        renderItemOverlay={renderFilterItemOverlay}
        onLayoutChange={handleLeftLayoutChange}
        collapsed={!filterPanelOpened}
        onToggleCollapsed={toggleFilterPanel}
        groupSummaryRows={groupSummaryRows}
        footer={
          <>
            <MapPanelDock
              panel={mapPanel}
              // Docked maps render data: include group filters (the
              // tab's; a section bar's stay with its section).
              filters={tabFilters}
              onFilterChange={handleFilterChange}
              renderEditActions={renderMapPanelEditActions}
              followedByDock={structurePanel.docked || genomePanel.docked}
            />
            <MapPanelDock
              panel={structurePanel}
              filters={tabFilters}
              onFilterChange={handleFilterChange}
              renderEditActions={renderStructurePanelEditActions}
              followedByDock={genomePanel.docked}
            />
            <MapPanelDock
              panel={genomePanel}
              filters={tabFilters}
              onFilterChange={handleFilterChange}
              renderEditActions={renderGenomePanelEditActions}
            />
          </>
        }
      />
    ) : (
      <FilterPanel
        components={leftComponents}
        allMetadata={summaryMetadata}
        filters={filters}
        onFilterChange={handleFilterChange}
        onResetAllFilters={handleResetAllFilters}
        layoutData={dashboard.left_panel_layout_data}
        filterSections={panelFilterSections}
        dashboardId={dashboardId}
        groupSummaryRows={groupSummaryRows}
        stateScopeId={panelScopeId}
        headerActions={
          <>
            <MapPanelControl panel={mapPanel} />
            <MapPanelControl panel={structurePanel} />
            <MapPanelControl panel={genomePanel} />
          </>
        }
      />
    );
  const boot = (
    <>
      {/* Louder here than in the viewer by consequence: this surface saves,
          and a chart edited against data you did not realise was historical
          is the mistake worth preventing. Saving still writes only layout
          and component config — never data — but the point is that you know
          what you were looking at. */}
      {timeTravelling && (
        <DataVersionBanner
          pinned={pinnedLabels}
          asOfLabel={asOf?.label}
          collections={dataVersionStatus.collections}
          statusError={dataVersionStatus.error}
          currentDataOnly={currentDataOnlyCount}
          onClear={clearDataVersions}
        />
      )}
      {ready && <ScopeBanner units={scope} filters={filters} onFilterChange={handleFilterChange} />}
      {loading && (
        <Group p="lg">
          <Loader size="sm" />
          <Text>Loading dashboard…</Text>
        </Group>
      )}
    </>
  );
  const canvas =
    ready && dashboard ? (
      <Box
        data-tour-id="editor-grid"
        data-testid="dashboard-content"
        // A strip or the scope banner leads the canvas (layout.css trims the
        // canvas's top padding under it).
        data-lead={topComponents.length > 0 || scope.length > 0 ? '' : undefined}
        // Under the Guide: kept mounted for when it closes; the filter
        // panel stays beside it (see App.tsx).
        aria-hidden={guide.open || undefined}
        style={{
          visibility: guide.open ? 'hidden' : undefined,
          // The same page width as the viewer, so the author lays the
          // tab out at the width its readers get. Padding goes here
          // rather than as `px`/`py` props: Mantine writes those as
          // paddingLeft/Right, which beat this paddingInline.
          padding: 4,
          ...(contentMaxWidth !== null
            ? {
                paddingInline: `max(4px, calc((100% - ${contentMaxWidth}px) / 2))`,
                transition: 'padding 200ms ease',
              }
            : null),
          height: '100%',
          minWidth: 0,
          overflowY: 'auto',
          overflowX: 'hidden',
          // Content font-size preference — scales the dashboard tiles
          // below, never the surrounding chrome (header, sidebar, panel).
          ...contentScaleStyle,
        }}
      >
        {/* Same placement as the viewer: the tab's description leads
            the canvas, ahead of any foreign pinned section. */}
        <TabIntro dashboard={dashboard} activeTab={activeTab} />
        <RightComponentGrid
          beforeSections={topSectionsHost}
          dashboardId={dashboardId!}
          cardComponents={cardComponents}
          otherComponents={otherComponents}
          barComponents={barComponents}
          layoutData={dashboard.right_panel_layout_data}
          gridSections={dashboard.grid_sections}
          tileMoveSections={tileMoveSections}
          filters={combinedFilters}
          controlFilters={filters}
          filterScopes={filterScopes}
          onResetFilters={handleResetFilterIndices}
          renderStripItemOverlay={renderFilterItemOverlay}
          groupRender={groupRender}
          onFilterChange={handleFilterChange}
          cardValues={cardValues}
          cardSecondaryValues={cardSecondaryValues}
          cardsLoading={cardsLoading}
          onLayoutChange={handleRightLayoutChange}
          onDeleteComponent={handleDeleteComponent}
          onDuplicateComponent={handleDuplicateComponent}
          copyTargets={copyTargets}
          onCopyToTab={handleCopyToTab}
          onHighlightOnTab={handleHighlightOnTab}
          onAddComponent={handleAddComponent}
          activeHighlight={activeHighlight}
          onMoveToSection={handleMoveToSection}
          renderSectionActions={renderGridSectionAction}
          onComponentFontScale={handleComponentFontScale}
          onTileFixed={handleTileFixed}
          onResetFit={handleResetFit}
          autofit={dashboard?.autofit !== false}
          refreshTick={plotThemeTick}
          onOpenComponentHistory={openComponentHistory}
        />
        {bottomGridSections.length > 0 && (
          <div>
            <PersistentSectionsHost
              sections={bottomGridSections}
              familyId={crossTab.familyId}
              slot="bottom"
              filters={filters}
              filterScopes={filterScopes}
              onResetBarFilters={handleResetFilterIndices}
              onFilterChange={handleFilterChange}
              groupRender={groupRender}
              bulkOptions={bulkOptions}
              renderSectionActions={renderPersistentSectionAction}
              autofit={dashboard?.autofit !== false}
            />
          </div>
        )}
      </Box>
    ) : null;
  // Mirrors the viewer's footer strip so `placement: 'top'` controls sit where
  // they will actually render, instead of appearing in the left column only
  // while editing.
  const topStrip =
    ready && topComponents.length > 0 ? (
      <Box
        px="md"
        py={6}
        style={{
          flexShrink: 0,
          width: '100%',
          borderTop: '1px solid var(--mantine-color-default-border)',
          background: 'var(--mantine-color-body)',
        }}
      >
        <Box style={contentScaleStyle}>
          <TopPanel
            components={topComponents}
            filters={filters}
            onFilterChange={handleFilterChange}
          />
        </Box>
      </Box>
    ) : null;
  const overlays = (
    <>
      {/* Fixed furniture above the Guide's layer, hidden with the canvas. */}
      <div style={guide.open ? { visibility: 'hidden' } : undefined}>
        {dashboard && dashboardId && !inspectorEnabled && (
          <NotesFooter
            dashboardId={dashboardId}
            initialContent={(dashboard.notes_content as string) ?? ''}
            permissions={dashboard.permissions as DashboardPermissions | undefined}
            // A notes save records a version too, outside `saveStatus`.
            onSaved={reloadVersions}
          />
        )}
        {dashboard && dashboardId && (
          <MapPanelSurface
            panel={mapPanel}
            // Floating maps render data: include group filters (the tab's).
            filters={tabFilters}
            onFilterChange={handleFilterChange}
            renderEditActions={renderMapPanelEditActions}
          />
        )}
        {dashboard && dashboardId && (
          <MapPanelSurface
            panel={structurePanel}
            filters={tabFilters}
            onFilterChange={handleFilterChange}
            renderEditActions={renderStructurePanelEditActions}
          />
        )}
        {dashboard && dashboardId && (
          <MapPanelSurface
            panel={genomePanel}
            filters={tabFilters}
            onFilterChange={handleFilterChange}
            renderEditActions={renderGenomePanelEditActions}
          />
        )}
      </div>
      {guide.open && guideModel && dashboard && dashboardId && (
        <DashboardGuide
          model={guideModel}
          dashboardId={dashboardId}
          dashboard={dashboard}
          components={editorComponents}
          tabs={tabSiblings}
          persistentSections={crossTab.persistentSections}
          dashboardName={parentTab?.title || dashboard.title || 'Dashboard'}
          tabName={guideModel.tabs.current?.label ?? dashboard.title ?? 'the tab'}
          intro={guideSettings.intro}
          mode="edit"
          onClose={guide.closeGuide}
          onOpenYourView={() => openSettingsAt('view')}
          metadata={
            hasMetadataTable
              ? {
                  // A past view keeps the part but not the live rows.
                  table: annotationPins
                    ? null
                    : (defaultAnnotationTable(
                        annotationTables,
                        annotationView?.columns,
                        annotationView?.activeColumnId,
                      ) ?? null),
                  open: () => {
                    guide.closeGuide();
                    handleMetadataOpenChange(true);
                  },
                }
              : undefined
          }
        />
      )}
    </>
  );
  const outside = (
    <>
      <SettingsDrawer
        opened={settingsOpened}
        onClose={closeSettings}
        dashboard={dashboard}
        onToggleFunnelFiltering={handleToggleFunnelFiltering}
        onToggleAutofit={handleToggleAutofit}
        onChangeBrandTheme={handleBrandThemeChange}
        onUploadLogo={handleUploadLogo}
        onChangeTabDefaults={handleTabDefaultsChange}
        guide={{
          // Read whether or not the Guide is on: the switch is how it comes
          // back.
          settings: { show_guide: guideSettings.enabled, guide_intro: guideSettings.intro },
          onChange: handleGuideSettingsChange,
        }}
        // Version history and data time travel are edit-mode only: all of it
        // writes or re-points the dashboard at data it was not saved with.
        // Anyone who can edit sees both; deleting a version is owner-only, as
        // on the server. The bodies are built here rather than in the
        // settings, so the viewer never imports them.
        historyPanel={
          dashboardId ? (
            <VersionHistoryPanel
              dashboardId={dashboardId}
              history={versionHistory}
              canDelete={isOwner}
              dataVersionId={asOfVersionId}
              focusVersionId={focusVersionId}
              lastViewedVersionId={lastViewedVersionId}
              selfId={currentUser?.id ?? null}
              onRestored={handleRestored}
            />
          ) : undefined
        }
        dataVersionPanel={
          dashboardId ? (
            // Re-pointing at older data only changes what is *displayed* (a
            // save writes layout and component config, never data), and the
            // banner over the grid says so while it lasts.
            <DataVersionPanel
              metadata={dashboard?.stored_metadata}
              history={versionHistory}
              pins={dataPins}
              pinnedLabels={pinnedLabels}
              onPinsChange={setDataPins}
              asOfVersionId={asOfVersionId}
              asOfLabel={asOf?.label ?? null}
              asOfStamps={asOfStamps}
              onAsOfChange={handleAsOfChange}
              onClear={clearDataVersions}
              onDone={closeSettings}
            />
          ) : undefined
        }
        initialSection={settingsSection}
        dashboardId={dashboardId}
        staticExport
        getAnalysisState={getAnalysisState}
        previewing={false}
        canEditReport={!dashboard?.published_lock}
      />
      {/* Opens on a dashboard's `params:` links. */}
      <RunParametersHost dashboard={dashboard} />
      {/* Cmd/Ctrl+K and the header's magnifier: search every tab, landing in
          the editor of the tab a result is on. */}
      <DashboardSpotlight
        opened={searchOpened}
        onOpen={openSearch}
        onClose={closeSearch}
        tabs={tabSiblings}
        currentId={dashboardId}
        dashboard={dashboard}
        mode="edit"
        ready={Boolean(dashboard) && !loading && !error}
        onBeforeFocus={uncoverForSearch}
        onBeforeLeave={saveBeforeLeaving}
      />

      {tabGroupActions.modals}

      <ComponentVersionModal
        opened={historyComponent !== null}
        onClose={() => setHistoryComponent(null)}
        metadata={historyComponent}
        dashboardId={dashboardId}
        versions={familyVersions}
        loadingVersions={versionsLoading}
        // Restoring one component writes, so it is offered only here and only
        // to someone who could edit the dashboard anyway.
        canRestore={isOwner}
        onRestored={handleRestored}
      />

      <TabModal
        opened={tabModalState.open}
        mode={tabModalState.mode}
        tab={tabModalState.target}
        groupOptions={tabGroupOptions}
        initialGroup={tabModalState.group}
        onClose={closeTabModal}
        onSubmit={handleTabModalSubmit}
        submitting={tabModalState.submitting}
      />

      <SectionsModal
        opened={sectionsOpened}
        onClose={handleCloseSections}
        dashboard={dashboard}
        onOp={handleSectionOp}
        onAdd={handleManagerAdd}
        onEdit={handleManagerEdit}
      />

      <SectionModal
        opened={sectionModal.open}
        target={sectionModal.target}
        kind={sectionModal.kind}
        dashboard={dashboard}
        onOp={handleSectionOp}
        onClose={handleCloseSectionModal}
        onManageAll={handleManageAllSections}
        tabNames={tabNames}
        currentTabName={activeTab ? tabDisplayName(activeTab) : undefined}
      />
    </>
  );

  // The dashboard could not be loaded: nothing to edit, so none of the editor
  // chrome (title, tab list, filter panel) is drawn around it.
  if (loadFailure) {
    return (
      <DashboardLoadError
        error={loadFailure.error}
        resourceId={dashboardId}
        onRetry={retryLoad}
      />
    );
  }

  return (
    <>
    {/* One hover bus for the whole view: pinned sections rendered outside
        DashboardGrid share it (the grid's own provider reuses this one). */}
    <HighlightProvider>
    {/* Renderers read their pin from here, as in the viewer's preview. */}
    <DataVersionProvider asOfVersionId={asOfVersionId} pins={dataPins} dashboardId={dashboardId}>
    {/* `always_selected` Selects take their first option, as in the viewer.
        Filter state only: nothing here writes to the dashboard. */}
    <AlwaysSelectedPickers
      components={summaryMetadata}
      filters={filters}
      onFilterChange={handleFilterChange}
    />
    <InspectorProviders control={inspectorControl}>
    {/* Tier-2 viz controls an author touches here are written back onto the
        component's config; the dashboard-wide default decides where every
        advanced-viz tile draws them unless the tile states its own. */}
    <AdvancedVizConfigDraftProvider value={handleVizConfigDraft}>
    <AdvancedVizPlacementDefaultProvider value={dashboard?.advanced_viz_controls}>
    <SaveGroupContext.Provider value={saveGroupApi}>
    {/* Same scoping as the viewer, so an editor sees the override they are
        editing without it escaping into the rest of the app. */}
    <BrandScope theme={dashboard?.brand_theme ?? dashboard?.inherited_brand_theme}>
    {/* The viewer's `category_colors` scope, so a filter bar's chips take the
        colours readers will see. */}
    <CategoryColorsContext.Provider value={dashboard}>
    <TabColorContext.Provider value={typeof dashboard?.tab_icon_color === 'string' ? dashboard.tab_icon_color : null}>
    {/* Tab links in text resolve here too, so the canvas shows them as the
        viewer does rather than as plain text. */}
    <TabLinkProvider tabs={tabSiblings} mode="edit">
      <GenomeBrowserTargetProvider dashboardId={dashboardId ?? null} dashboard={dashboard} tabs={tabSiblings}>
    {/* "What's new" (#1397): the change set, the marks on the canvas and the
        Overlay / Split views. Looks only: `recordVisits` is off, so an editor
        open never counts as a visit nor moves the author's mark, and what it
        draws stays out of the saved document. */}
    <ChangeMarksProvider
      dashboardId={dashboardId ?? null}
      familyId={groupingScopeId}
      projectId={dashboard?.project_id ? String(dashboard.project_id) : null}
      previewVersionId={null}
      userLoading={userLoading}
      readerId={currentUser?.id ?? currentUser?.email ?? null}
      canEdit
      components={summaryMetadata}
      filters={combinedFilters}
      onSplitChange={setNewsSplit}
      recordVisits={false}
    >
    <ShellHost
      mode="edit"
      isNarrow={Boolean(isNarrow)}
      ready={ready}
      headerProps={{
        dashboardId,
        dashboard,
        activeTab,
        parentTab,
        mobileOpened,
        desktopOpened,
        onToggleMobile: toggleMobile,
        onToggleDesktop: toggleDesktop,
        onOpenSettings: () => openSettingsAt(),
        onOpenFilters: isNarrow && leftComponents.length > 0 ? openFilterDrawer : undefined,
        filterCount: countActiveFilters(filters) + groupSummaryRows.length,
        onOpenSearch: dashboard ? openSearch : undefined,
        cardsLoading,
        mode: 'edit',
        onAddComponent: handleAddComponent,
        onAddSection: handleAddSection,
        onSave: handleForceSave,
        isOwner,
        extraActions: headerActions,
      }}
      nav={{
        node: (
        <Sidebar
          tabs={tabSiblings}
          activeId={dashboardId}
          mode="edit"
          onAddTab={() => openCreateTabModal()}
          onEditTab={openEditTabModal}
          onDeleteTab={handleDeleteTab}
          onMoveTab={handleMoveTab}
          onRenameGroup={tabGroupActions.onRenameGroup}
          onMoveGroup={tabGroupActions.onMoveGroup}
          onAddTabToGroup={tabGroupActions.onAddTabToGroup}
          onUngroup={tabGroupActions.onUngroup}
          onNewGroup={tabGroupActions.onNewGroup}
          onMoveTabToGroup={tabGroupActions.onMoveTabToGroup}
          brandTheme={dashboard?.brand_theme ?? dashboard?.inherited_brand_theme}
          guide={guideEntry}
        />
        ),
        tabs: tabSiblings,
        activeId: dashboardId,
        guide: guideEntry,
        mobileOpened,
        desktopOpened,
        toggleMobile,
        toggleDesktop,
        fold: foldDesktop,
      }}
      boot={boot}
      canvas={canvas}
      topStrip={topStrip}
      tabIntro={ready && tabIntroShown(dashboard, activeTab)}
      filters={{
        members: leftComponents,
        values: filters,
        onChange: handleFilterChange,
        reset: handleResetAllFilters,
        count: countActiveFilters(filters) + groupSummaryRows.length,
        panel: filterPanel,
        docked: {
          opened: filterPanelOpened,
          toggle: toggleFilterPanel,
          fold: foldFilterPanel,
          width: filterPanelWidth,
          widthVar: FILTER_PANEL_WIDTH_VAR,
          layoutRef: filterPanelLayoutRef,
          resizing: filterPanelResizing,
          beginResize: beginFilterPanelResize,
          nudge: nudgeFilterPanelWidth,
        },
        drawer: { opened: filterDrawerOpened, open: openFilterDrawer, close: closeFilterDrawer },
      }}
      overlays={overlays}
      outside={outside}
      inspector={{
        enabled: inspectorEnabled,
        node: <Inspector dashboard={dashboard} dashboardId={dashboardId} onNotesSaved={reloadVersions} />,
        aside: inspectorAside,
      }}
      analysis={{
        open: analysisOpen || metadataOpen,
        widthPx: metadataOpen ? metadataWidth : ANALYSIS_PANEL_WIDTH_PX,
      }}
      guideOpen={guide.open}
    />
    </ChangeMarksProvider>
      </GenomeBrowserTargetProvider>
    </TabLinkProvider>
    </TabColorContext.Provider>
    </CategoryColorsContext.Provider>
    </BrandScope>
    </SaveGroupContext.Provider>
    </AdvancedVizPlacementDefaultProvider>
    </AdvancedVizConfigDraftProvider>
    </InspectorProviders>
    </DataVersionProvider>
    </HighlightProvider>
    </>
  );
};

export default EditorApp;

// ---------------------------------------------------------------------------
// Right grid
// ---------------------------------------------------------------------------

interface RightComponentGridProps {
  /** Forwarded to `DashboardGrid.beforeSections` (and shown above the empty
   *  state) — the foreign `pin: top` persistent sections. */
  beforeSections?: React.ReactNode;
  dashboardId: string;
  cardComponents: StoredMetadata[];
  otherComponents: StoredMetadata[];
  /** Interactive components drawn in a filter bar (a grid section with
   *  `display: 'strip'` or `filter_bar`). They take no grid cell. */
  barComponents: StoredMetadata[];
  layoutData: unknown;
  gridSections?: FilterSectionSpec[];
  /** The grid sections a tile can move into: every section but the bars. */
  tileMoveSections: FilterSectionSpec[];
  filters: InteractiveFilter[];
  /** The filter state the bars' controls show, without the group filters. */
  controlFilters: InteractiveFilter[];
  /** Section-bar scopes (`filterScope.ts`), and a bar's "Reset". */
  filterScopes: FilterScopes;
  onResetFilters: (indices: string[]) => void;
  /** The ⋮ menu of each filter in a bar — the filter panel's own. */
  renderStripItemOverlay: (metadata: StoredMetadata) => React.ReactNode;
  onFilterChange: (filter: InteractiveFilter) => void;
  cardValues: Record<string, unknown>;
  cardSecondaryValues: Record<string, Record<string, unknown>>;
  cardsLoading: boolean;
  onLayoutChange: (newLayout: Layout[]) => void;
  onDeleteComponent: (componentId: string) => void;
  onDuplicateComponent: (componentId: string) => void;
  /** Sibling tabs a component can be copied to, and the copy itself. */
  copyTargets: DashboardSummary[];
  onCopyToTab: (componentId: string, targetDashboardId: string) => void;
  /** Adds a highlight of a figure to another tab (same targets as a copy). */
  onHighlightOnTab: (componentId: string, targetDashboardId: string) => void;
  onAddComponent: () => void;
  activeHighlight?: ActiveHighlight | null;
  groupRender?: GroupRenderState;
  /** Fired by each cell's "Move to section" action. The names on offer are
   *  derived from `gridSections`, which this component already receives. */
  onMoveToSection: (componentId: string, section: string | null) => void;
  /** Per-section header action — the "…" that opens that section's settings. */
  renderSectionActions?: (sectionName: string | null) => React.ReactNode;

  /** Fired by a figure cell's font-size control with the new multiplier. */
  onComponentFontScale: (componentId: string, scale: number) => void;
  /** Fired when a tile's height is dragged: that tile leaves autofit. */
  onTileFixed: (componentId: string) => void;
  /** Fired by a tile's "Reset to auto height": it rejoins autofit. */
  onResetFit: (componentId: string) => void;
  /** The dashboard's autofit switch, forwarded to the grid. */
  autofit?: boolean;
  /** Bumped when the dashboard plot theme changes, so figures refetch. */
  refreshTick?: number;
  /** Absent when the dashboard has no versions, which hides the menu item. */
  onOpenComponentHistory?: (componentId: string) => void;
}

/**
 * The right pane in the editor: a single draggable + resizable grid that
 * holds every right-panel component (cards + figures + tables + ...). All
 * items live in `right_panel_layout_data` so they can be rearranged together.
 * Rendered via the shared `DashboardGrid` with `isDraggable` / `isResizable` /
 * `editMode` enabled and a `renderItemOverlay` callback that injects the
 * per-cell edit menu.
 */
const RightComponentGrid: React.FC<RightComponentGridProps> = ({
  beforeSections,
  dashboardId,
  cardComponents,
  otherComponents,
  barComponents,
  layoutData,
  gridSections,
  tileMoveSections,
  filters,
  controlFilters,
  filterScopes,
  onResetFilters,
  renderStripItemOverlay,
  onFilterChange,
  cardValues,
  cardSecondaryValues,
  cardsLoading,
  onLayoutChange,
  onDeleteComponent,
  onDuplicateComponent,
  copyTargets,
  onCopyToTab,
  onHighlightOnTab,
  onAddComponent,
  activeHighlight,
  groupRender,
  onMoveToSection,
  renderSectionActions,
  onComponentFontScale,
  onTileFixed,
  onResetFit,
  autofit,
  refreshTick,
  onOpenComponentHistory,
}) => {
  // `?layout=classic`, as in the viewer.
  const layoutOverride = useLayoutOverride();
  const allComponents = useMemo(
    () => [...cardComponents, ...otherComponents, ...barComponents],
    [cardComponents, otherComponents, barComponents],
  );

  if (allComponents.length === 0) {
    return (
      <>
      {beforeSections}
      <Center style={{ height: '100%', minHeight: 320 }}>
        <Stack align="center" gap="md" maw={400}>
          <Box
            style={{
              width: 72,
              height: 72,
              borderRadius: '50%',
              background: 'light-dark(var(--mantine-color-gray-1), var(--mantine-color-dark-5))',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <Icon icon="mdi:view-dashboard-outline" width={36} color="light-dark(var(--mantine-color-gray-5), var(--mantine-color-dark-2))" />
          </Box>
          <Stack gap={4} align="center">
            <Title order={4} fw={700} ta="center">No components yet</Title>
            <Text size="sm" c="dimmed" ta="center">
              Add your first component to start building this dashboard.
            </Text>
          </Stack>
          <ChromeButton
            role="primary"
            icon="add"
            label="Add component"
            onClick={onAddComponent}
          />
        </Stack>
      </Center>
      </>
    );
  }

  return (
    <DashboardGrid
      dashboardId={dashboardId}
      metadataList={allComponents}
      layoutOverride={layoutOverride}
      layoutData={layoutData}
      gridSections={gridSections}
      beforeSections={beforeSections}
      filters={filters}
      controlFilters={controlFilters}
      filterScopes={filterScopes}
      onResetFilters={onResetFilters}
      onFilterChange={onFilterChange}
      cardValues={cardValues}
      cardSecondaryValues={cardSecondaryValues}
      cardValuesLoading={cardsLoading}
      activeHighlight={activeHighlight}
      groupRender={groupRender}
      refreshTick={refreshTick}
      isDraggable={true}
      isResizable={true}
      editMode={true}
      renderSectionActions={renderSectionActions}
      onLayoutChange={onLayoutChange}
      renderStripItemOverlay={renderStripItemOverlay}
      autofit={autofit}
      onTileFixed={onTileFixed}
      renderItemOverlay={(componentId, metadata) => (
        <GridItemEditOverlay
          dashboardId={dashboardId}
          componentId={componentId}
          editMode={true}
          onDelete={onDeleteComponent}
          onDuplicate={onDuplicateComponent}
          componentType={metadata.component_type}
          sections={tileMoveSections}
          currentSection={metadata.section ?? null}
          onMoveToSection={onMoveToSection}
          fontScale={typeof metadata.font_scale === 'number' ? metadata.font_scale : undefined}
          onFontScale={onComponentFontScale}
          copyTargets={canCopyToTab(metadata) ? copyTargets : undefined}
          onCopyToTab={onCopyToTab}
          highlightTargets={canHighlight(metadata) ? copyTargets : undefined}
          onHighlightOnTab={onHighlightOnTab}
          fit={metadata.fit === 'auto' || metadata.fit === 'fixed' ? metadata.fit : undefined}
          onResetFit={autofit === false ? undefined : onResetFit}
          onOpenHistory={onOpenComponentHistory}
        />
      )}
    />
  );
};

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function extractDashboardId(): string | null {
  const path = appPathname();
  const match = path.match(/\/dashboard-edit\/([^/?#]+)/);
  return match?.[1] || null;
}

function stableFilterKey(filters: InteractiveFilter[]): string {
  // Key on (index, source, value) so chart selections coexist with regular
  // filters under the same component index — switching only the ``source``
  // still triggers the bulk-compute re-run.
  const sorted = [...filters].sort((a, b) => {
    if (a.index !== b.index) return a.index.localeCompare(b.index);
    return (a.source ?? '').localeCompare(b.source ?? '');
  });
  return JSON.stringify(sorted.map((f) => [f.index, f.source ?? null, f.value, isExcludeFilter(f)]));
}

/** Strip a single component id from a layout array (or breakpoint dict). */
function stripFromLayout(layoutData: unknown, componentId: string): unknown {
  if (!layoutData) return layoutData;
  if (Array.isArray(layoutData)) {
    return layoutData.filter(
      (it) =>
        !(
          it &&
          typeof it === 'object' &&
          stripBoxPrefix(String((it as Layout).i)) === componentId
        ),
    );
  }
  if (typeof layoutData === 'object') {
    const obj = layoutData as Record<string, unknown>;
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(obj)) {
      if (Array.isArray(v)) {
        out[k] = (v as Layout[]).filter(
          (it) =>
            !(
              it &&
              typeof it === 'object' &&
              stripBoxPrefix(String(it.i)) === componentId
            ),
        );
      } else {
        out[k] = v;
      }
    }
    return out;
  }
  return layoutData;
}

/** Cheap structural compare for layout arrays — avoids unnecessary saves. */
function layoutsEqual(a: unknown, b: unknown): boolean {
  try {
    return JSON.stringify(a) === JSON.stringify(b);
  } catch {
    return false;
  }
}

/** RFC4122-ish v4 UUID for runtimes lacking crypto.randomUUID. */
function fallbackUuid(): string {
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === 'x' ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

/** Yield each layout entry from either an array or breakpoint-keyed dict. */
function eachLayoutEntry(layoutData: unknown): Layout[] {
  if (!layoutData) return [];
  if (Array.isArray(layoutData)) {
    return layoutData.filter(
      (it): it is Layout =>
        Boolean(it) && typeof it === 'object' && 'i' in it,
    );
  }
  if (typeof layoutData === 'object') {
    const obj = layoutData as Record<string, unknown>;
    const out: Layout[] = [];
    for (const v of Object.values(obj)) {
      if (Array.isArray(v)) {
        for (const it of v) {
          if (it && typeof it === 'object' && 'i' in it) out.push(it as Layout);
        }
      }
    }
    return out;
  }
  return [];
}

function layoutContains(layoutData: unknown, componentId: string): boolean {
  return eachLayoutEntry(layoutData).some(
    (it) => stripBoxPrefix(String(it.i)) === componentId,
  );
}

function findLayoutEntry(
  layoutData: unknown,
  componentId: string,
): Layout | undefined {
  return eachLayoutEntry(layoutData).find(
    (it) => stripBoxPrefix(String(it.i)) === componentId,
  );
}

/**
 * Append a new layout entry to either an array layout or each breakpoint of a
 * dict layout. Preserves the original container shape so downstream code keeps
 * working without a normalization step.
 */
function appendToLayout(layoutData: unknown, entry: Layout): unknown {
  if (!layoutData || Array.isArray(layoutData)) {
    return [...((layoutData as Layout[] | null) || []), entry];
  }
  if (typeof layoutData === 'object') {
    const obj = layoutData as Record<string, unknown>;
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(obj)) {
      out[k] = Array.isArray(v) ? [...(v as Layout[]), entry] : v;
    }
    return out;
  }
  return [entry];
}
