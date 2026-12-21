/**
 * depictio-react-core — shared grid + renderer code for the Depictio SPA viewer
 * and the Dash custom-component package. Consumers import the high-level
 * components (DashboardGrid, ComponentRenderer) and the API helpers; renderers
 * are also exported in case a host wants to wire one up directly.
 */

// Realtime highlight keyframes (depictio-row-new / depictio-card-new). Imported
// once here so consumers don't need to add the stylesheet manually.
import './styles/realtime-highlight.css';
// Before any Plot mounts: re-attach Plotly listeners after StrictMode's remount.
import './plotlyStrictMode';
// Before any Plot mounts: plain wheel scrolls the page, Ctrl / Cmd + wheel zooms.
import './plotlyZoomGate';
import './plotlySkipIdenticalUpdate';
// A resize that finds the box at the size of the last draw is not a redraw.
import './plotlySkipIdleResize';

// Grid + top-level renderer
export { default as DashboardGrid, SectionSummary } from './components/DashboardGrid';
export { DensityContext, useDensity } from './components/density';
export type { Density } from './components/density';
// Linked view sections (`display` on a grid section): the pure rules the
// viewer's `?layout=` switch shares with the grid.
export { effectiveDisplay } from './components/sectionGroups';
export type { LayoutOverride } from './components/sectionGroups';
export type { ComponentSection } from './utils/groupInteractive';
// Content-aware sizing: the demand channel renderers publish on, and the two
// predicates a host needs to offer "size this tile to its content" as an action.
export {
  publishContentDemand,
  useContentDemand,
  effectiveFit,
  isAutofitted,
} from './components/autofit';
export type { ContentDemand, FitMode } from './components/autofit';
export { default as PersistentSectionsHost } from './components/PersistentSectionsHost';
export type { PersistentSectionsHostProps } from './components/PersistentSectionsHost';
// The grid's own geometry + per-type default box, for consumers that render a
// single component outside a grid and want the size it would really have.
export {
  GRID_COLS,
  GRID_ROW_HEIGHT,
  GRID_ROW_GAP,
  gridBoxHeight,
  defaultLayoutForType,
} from './api';
// Thrown by the fetch helpers on a non-2xx response; `status` lets a poller
// stop on a refusal instead of retrying it forever.
export { HttpStatusError } from './api';
// Why a dashboard failed to load (missing, refused, unavailable), from the status.
export { classifyLoadError } from './loadError';
export type { LoadErrorInfo, LoadErrorKind } from './loadError';
export { default as ComponentRenderer } from './components/ComponentRenderer';
export { default as ErrorBoundary } from './components/ErrorBoundary';
export { default as ComponentSkeleton } from './components/ComponentSkeleton';
export type { SkeletonVariant } from './components/ComponentSkeleton';

// Dashboard-wide load registry: renderers report their status, the viewer's
// progress bar reads the aggregate. Absent provider → reporting is a no-op.
export {
  DashboardLoadingProvider,
  ComponentIndexContext,
  useReportLoadStatus,
  useDashboardLoadSummary,
  TRACKED_LOAD_TYPES,
} from './components/DashboardLoadingProvider';
export type {
  ComponentLoadStatus,
  DashboardLoadSummary,
} from './components/DashboardLoadingProvider';

// Per-type renderers (top-level)
export { default as FigureRenderer } from './components/FigureRenderer';
export { default as TableRenderer } from './components/TableRenderer';
export {
  TABLE_FORMAT_COLORS,
  TABLE_FORMAT_OPERATORS,
  TABLE_SUMMARY_FUNCTIONS,
  PILL_PALETTE,
  barLayout,
  binColor,
  columnAccent,
  cellFormatStyle,
  cellKinds,
  columnStatsFromRows,
  matchingRuleIcon,
  needsCellRenderer,
  normalizeColumn,
  rowFormatStyle,
  histogramBin,
  numberList,
  pillColor,
  scaleBackground,
  sparklinePoints,
  suggestFormat,
} from './components/tableFormat';
export type {
  ColumnFormatSpec,
  ColumnStat,
  FormatRuleSpec,
  TableCellDisplay,
  TableFormatOperator,
  TableRuleIcon,
  TableScale,
  TableSummaryFunction,
} from './components/tableFormat';
export { CellBody as TableCellBody } from './components/tableCells';
export {
  DataBar as TableDataBar,
  MiniCategoryBars,
  MiniDistribution,
  MiniHistogram,
  Pill as TablePill,
  Sparkline as TableSparkline,
} from './components/tableMiniCharts';
export {
  TableFormatDraftProvider,
  applyShowAs,
  useTableFormatDraft,
} from './components/tableFormatDraft';
export type { ShowAs, TableFormatDraftSink, TableFormatPatch } from './components/tableFormatDraft';
export type { TableDistributionRequest } from './api';
export { default as ImageRenderer } from './components/ImageRenderer';
export { default as PhylogeneticRenderer } from './components/advanced_viz/PhylogeneticRenderer';
export { imageS3Path, imageServeUrl } from './components/advanced_viz/spatial_cells/spatialLayout';
export { default as MapRenderer } from './components/MapRenderer';
export { default as TextRenderer } from './components/TextRenderer';
export {
  default as Glyph,
  glyphColorVar,
  isImagePath,
  isMultiqcIcon,
  multiqcLogoOverride,
  multiqcLogoSrc,
  setMultiqcLogoSources,
  themedIconSrc,
} from './components/Glyph';
export type { MultiqcLogoSources, MultiqcLogoVariant } from './components/Glyph';
// Offline hosts (the static bundle): GenomeSpy fonts and gene tables without a
// network (components/advanced_viz/genomespy/offlineAssets.ts).
export {
  setGeneAssetSource,
  setGenomeSpyFontsEmbeddedOnly,
  withEmbeddedFonts,
} from './components/advanced_viz/genomespy/offlineAssets';
export type { GeneAssetSource } from './components/advanced_viz/genomespy/offlineAssets';
export {
  DEFAULT_PALETTE_SHADE,
  paletteHex,
  paletteName,
  paletteShade,
  paletteVar,
  parsePaletteColor,
} from './paletteColor';
export type { ParsedPalette } from './paletteColor';
export { TabColorContext, tabHueHex, useTabHue } from './tabColor';
export { tintSingleSeries } from './figureTint';
export { applyMarksOff } from './figureMarks';
export type { MarksOffPatch } from './figureMarks';
export { TabLinkContext, tabLinkKey, useTabLinkResolver } from './components/tabLinks';
export type { TabLinkResolver, TabLinkTarget } from './components/tabLinks';
export { GenomeBrowserTargetContext, useGenomeBrowserTarget } from './components/jbrowse/browserTarget';
export type { GenomeBrowserTarget } from './components/jbrowse/browserTarget';
export { genomeSelectionRegion, locusForAction } from './components/jbrowse/locusForAction';
export { isGenomicKind } from './components/advanced_viz/genomicAxis';
export type { OpenLocusReader, OpenLocusSource } from './components/jbrowse/locusForAction';
export {
  groupTabs,
  sameTabGroup,
  tabGroupNames,
  tabGroupOf,
  tabIdsInGroup,
  tabOrderAfterGroupMove,
  tabOrderAfterRegroup,
  tabOrderEntries,
} from './components/tabGroups';
export type { EditableTab, GroupableTab, TabGroup } from './components/tabGroups';
export { tabDisplayName, tabFamilyOf } from './components/tabFamily';
export type { FamilyTab } from './components/tabFamily';
export { canCopyToTab, copyComponentToTab } from './components/copyToTab';
export type { CopyToTabInput } from './components/copyToTab';
export { parseBlocks } from './components/blockMarkdown';
export type { Block as MarkdownBlock } from './components/blockMarkdown';
export { MARKDOWN_CHEATSHEET } from './components/markdownCheatsheet';
export type {
  MarkdownExample,
  MarkdownExampleGroup,
  MarkdownRendering,
} from './components/markdownCheatsheet';
export { formatTextValue, hasLiveValues, splitPlaceholders } from './components/textValues';
export { listTextVariables } from './components/textVariables';
export type { TextVariableRow } from './components/textVariables';
export type { TextSegment } from './components/textValues';
export { default as JBrowseRenderer } from './components/JBrowseRenderer';
export { default as MultiQCRenderer } from './components/MultiQCRenderer';

// Card helpers — exposed so the builder preview in `depictio/viewer` can
// render the same SecondaryMetrics strip the dashboard grid renders.
export { default as SecondaryMetrics } from './components/card/SecondaryMetrics';
export {
  BREAKDOWN_LAYOUTS,
  isBreakdownLayout,
  NUMERIC_LAYOUTS,
  isNumericLayout,
  STAT_LIST_LAYOUTS,
} from './components/card/SecondaryMetrics';
export type { SecondaryLayout } from './components/card/SecondaryMetrics';
// Card styles: the grid, the editor and the card builder resolve a card's style
// against its section's through the same helpers.
export {
  CARD_VARIANTS,
  normalizeCardVariant,
  resolveCardVariant,
  withSectionCardVariant,
  variantForPick,
  compactKeepsStrip,
  stripIsMinimal,
} from './components/cardVariant';
export type { CardVariant } from './components/cardVariant';
// Figure styles: same rule, for a figure's `figure_style` and its section's.
export {
  FIGURE_STYLES,
  normalizeFigureStyle,
  resolveFigureStyle,
  withSectionFigureStyle,
  withSectionStyles,
  figureStyleForPick,
  figurePlotConfig,
} from './components/figureStyle';
export type { FigureStyle } from './components/figureStyle';
export { default as FigureHeader } from './components/FigureHeader';
// Highlights: another tab's figure shown again (component_type 'highlight').
export {
  canHighlight,
  findHighlightSource,
  highlightMetadata,
  highlightOnTab,
  highlightSourceRef,
  highlightStyleRequest,
  resolveHighlightTab,
} from './components/highlightTile';
export type { HighlightOnTabInput, HighlightRef } from './components/highlightTile';
export type { FigureHeaderProps } from './components/FigureHeader';
export type {
  HistogramPayload,
  ThresholdPayload,
  CompletenessPayload,
  AttritionPayload,
  TrendPayload,
  UniquenessPayload,
  // Exported for the same reason as the rest: a consumer that computes these
  // payloads itself (Tool Studio, with no backend) has to name their shapes.
  BreakdownPayload,
} from './components/card/SecondaryMetrics';

// Interactive renderers
export { default as MultiSelectRenderer } from './components/interactive/MultiSelectRenderer';
export { default as TextInputRenderer } from './components/interactive/TextInputRenderer';
export { default as RangeSliderRenderer } from './components/interactive/RangeSliderRenderer';
export { default as SliderRenderer } from './components/interactive/SliderRenderer';
export { default as DatePickerRenderer } from './components/interactive/DatePickerRenderer';
export { default as CheckboxSwitchRenderer } from './components/interactive/CheckboxSwitchRenderer';
// `always_selected` Selects: the host-level automatic pick, and the rules the
// controls share (see components/interactive/alwaysSelected.ts).
export { AlwaysSelectedPickers } from './components/interactive/AlwaysSelectedPickers';
export {
  autoPickValue,
  isAlwaysSelected,
  ownFilterValues,
  rankPickOptions,
  singlePick,
} from './components/interactive/alwaysSelected';
export type { PickableOption } from './components/interactive/alwaysSelected';
// The tab's scope (its `always_selected` filters): the banner under the header.
export { ScopeBanner } from './components/interactive/ScopeBanner';
export {
  alwaysSelectedComponents,
  bannerFactItems,
  scopeUnits,
  unitSteps,
} from './components/interactive/scope';
export { default as SegmentedControlRenderer } from './components/interactive/SegmentedControlRenderer';
export { default as TimelineRenderer } from './components/interactive/TimelineRenderer';
// The one frame every interactive control renders inside — exported so the
// builder can label a component the way the viewer would.
export {
  INTERACTIVE_FRAME,
  InteractiveFrame,
  InteractiveTitle,
  defaultInteractiveTitle,
  interactiveAccent,
  interactiveAccentRaw,
  interactiveIcon,
  interactiveTitle,
} from './components/interactive/frame';

// Layout helpers (filter sidebar grouping + top panel)
export { default as FilterPanel } from './components/interactive/FilterPanel';
export { FILTER_PANEL_RAIL_WIDTH } from './components/interactive/FilterPanel';
export type { FilterPanelProps } from './components/interactive/FilterPanel';
export { default as SelectionGroupsPanel } from './components/interactive/SelectionGroupsPanel';
export type {
  SelectionGroupsPanelProps,
  LabelColumnChoice,
} from './components/interactive/SelectionGroupsPanel';
export { SaveGroupContext } from './components/chrome/SaveGroupAction';
export type { SaveGroupApi } from './components/chrome/SaveGroupAction';
export { default as InteractiveGroupCard } from './components/InteractiveGroupCard';
// One swatch for every place a section is drawn — the two panel headers and the
// viewer's authoring UI — so a section named "QC" never looks different
// depending on where you meet it.
export {
  default as SectionIcon,
  DEFAULT_SECTION_PALETTE,
  resolveSectionColor,
  SectionColorContext,
  sectionColorVar,
} from './components/SectionIcon';
// The section chrome itself, for surfaces that show a section without a grid
// behind it (the dashboard Guide's demo).
export {
  SectionAccordion,
  SectionAccordionItem,
  SectionHeader,
} from './components/SectionAccordion';
export { default as TopPanel } from './components/TopPanel';
export { groupInteractiveComponents } from './utils/groupInteractive';
export type { InteractiveGroup } from './utils/groupInteractive';

// Filter bars: a grid section drawn as one compact row of its interactive
// components (`display: 'strip'`, filtering the tab), or a section of tiles
// with a bar of its own (`filter_bar`, filtering that section only). The
// placement rules are exported so the apps route those components out of the
// filter panel by the same predicate the grid uses to draw them, and the
// scoping rules so every fetch applies the same "which filters reach which
// component".
export {
  EmptyBar,
  FilterStrip,
  FilterStripControl,
  FilterStripSection,
  isMemberActive as isFilterMemberActive,
  SectionFilterBar,
} from './components/interactive/strip/FilterStrip';
export type {
  FilterStripProps,
  FilterStripSectionProps,
  FilterStripVariant,
  SectionFilterBarProps,
} from './components/interactive/strip/FilterStrip';
export {
  SECTION_BAR_DEFAULT_VISIBLE,
  barSectionNames,
  hasSectionBar,
  isBarMember,
  isBarSection,
  isStripSection,
  partitionBarMembers,
  sectionBarNames,
  sectionRuns,
  stripControlKind,
  stripLabel,
  stripShowsIcon,
  visibleFilterCount,
} from './components/interactive/strip/stripLayout';
export type { StripControlKind } from './components/interactive/strip/stripLayout';
export {
  NO_FILTER_SCOPES,
  activeFilterSignature,
  filtersInScope,
  mergeFilterScopes,
  planScopedRequests,
  scopedFilterIds,
  sectionFilterScopes,
  sectionScopeKey,
} from './filterScope';
export type { FilterScopes, ScopedRequest } from './filterScope';
export {
  MAX_STRIP_CHIPS,
  MAX_STRIP_SEGMENTS,
  categoricalDisplay,
  chipSelectionMode,
  filterEvent,
  orderCategoricalOptions,
  selectedValues,
  toggleChip,
} from './components/interactive/categoricalOptions';
export { useColumnRange, useUniqueValues } from './components/interactive/useInteractiveData';

// Category colours (`DashboardData.category_colors`): one categorical value,
// one colour, on every surface. The pure resolver is what the figure code
// shares with the filter bar; the hook binds it to the dashboard and theme.
export {
  NEUTRAL_CATEGORY_COLOR,
  categoryColor,
  categoryColorMap,
  dashboardColorway,
  hasPinnedColors,
  pinnedCategoryColor,
  pinnedCategoryDots,
  sortCategoryValues,
} from './categoryColors';
export type { CategoryColorSource } from './categoryColors';
export {
  CategoryColorsContext,
  useCategoryColorMap,
  useCategoryColorSource,
  useCategoryDotColors,
  useCategoryPalette,
} from './hooks/useCategoryColors';
export { extractLayoutItems, stripBoxPrefix } from './utils/leftPanelLayout';
export { activeFiltersFor, countActiveFilters, isExcludeFilter } from './activeFilters';
export {
  PANEL_TOGGLE_EVENTS,
  SIDEBAR_TOGGLE_EVENT,
  FILTER_PANEL_TOGGLE_EVENT,
  ANALYSIS_PANEL_TOGGLE_EVENT,
  METADATA_PANEL_TOGGLE_EVENT,
  INSPECTOR_TOGGLE_EVENT,
  dispatchPanelToggle,
  PANEL_RESIZE_END_EVENT,
  beginPanelResize,
  endPanelResize,
  isPanelResizing,
} from './utils/panelToggle';
export type { PanelToggleDetail } from './utils/panelToggle';
export { OPEN_RUN_PARAMETERS_EVENT, openRunParameters } from './utils/runParameters';
export type { OpenRunParametersDetail } from './utils/runParameters';
// Advanced-viz ↔ inspector bridge. Deliberately a separate module from the
// renderers so importing it doesn't pull in the plotly-heavy lazy chunk.
export { AdvancedVizInspectorProvider } from './components/advanced_viz/AdvancedVizInspectorBridge';
export type { AdvancedVizInspectorPublisher } from './components/advanced_viz/AdvancedVizInspectorBridge';
export type { AdvancedVizExtrasPayload } from './components/advanced_viz/AdvancedVizExtras';
// Advanced-viz config write-back. Separate module for the same reason as the
// inspector bridge: a provider can be mounted without the lazy renderer chunk.
export { AdvancedVizConfigDraftProvider } from './components/advanced_viz/AdvancedVizConfigDraft';
export type {
  VizConfigDraftSink,
  VizConfigPatch,
} from './components/advanced_viz/AdvancedVizConfigDraft';
// The phylogenetic viz's sources and ranks, for the builder. Pure modules, so
// the same light-import reasoning applies.
export {
  abundanceRankCoverage,
  phyloSourcePatch,
  preferredTipMetadata,
  tipLabelColumn,
} from './components/advanced_viz/phylo/sources';
export type { PhyloDcRef, PhyloSource } from './components/advanced_viz/phylo/sources';
export { orderTaxonomicRanks } from './components/advanced_viz/phylo/view';
export { rankChoices as phyloRankChoices } from './components/advanced_viz/phylo/view';
// Dashboard-level default for where advanced-viz controls are drawn. Free of
// renderer imports, like the two providers above, so the app shell can mount it
// without pulling the plotly-heavy lazy chunk onto its boot path.
export {
  AdvancedVizPlacementDefaultProvider,
  CONTROLS_PLACEMENTS,
  isControlsPlacement,
} from './components/advanced_viz/AdvancedVizInlineControls';
export type { ControlsPlacement } from './components/advanced_viz/AdvancedVizInlineControls';
// The controls container, so the inspector lays controls out like the popover.
export { VizControlsGrid } from './components/advanced_viz/controls/VizControls';
// The shared show-data grid, so the inspector can dock the same table the
// renderers' popovers show.
export { default as DataGridBody } from './components/data/DataGridBody';
export type { TierAnnotation } from './components/data/DataGridBody';
export { readMultiqcSelection } from './utils/multiqcSelection';
export type { MultiqcSelection } from './utils/multiqcSelection';

// MultiQC sub-renderers
export { default as MultiQCFigure } from './components/multiqc/MultiQCFigure';
export { default as MultiQCGeneralStats } from './components/multiqc/MultiQCGeneralStats';

// Chrome (per-component action toolbar)
export {
  ComponentChrome,
  MetadataPopover,
  MetadataBody,
  CatalogButton,
  CatalogOrigin,
  FullscreenButton,
  DownloadButton,
  ResetButton,
  LoadAllButton,
  SelectionHintAction,
  InspectorProvider,
  useInspectorControl,
  CommentsButton,
  CommentsControlProvider,
  useCommentsControl,
  ExportButton,
  ChromeSourceProvider,
  ComponentExportControlProvider,
  useChromeSource,
  useComponentExportControl,
  actionsFor,
  canDuplicate,
  wrapWithChrome,
  EDIT_MENU_STYLE,
  FULLSCREEN_EXIT_ICON,
  LOAD_ALL_ACTIVE_ICON,
  TILE_ACTION_STYLE,
  StaticBadgeProvider,
  StaticTierBadge,
  useIsStaticBundle,
} from './components/chrome';
export type {
  ComponentChromeProps,
  ChromeAction,
  ChromeSource,
  CommentsControl,
  ComponentExportControl,
  ComponentExportTarget,
  EditMenuStyleKey,
  InspectorControl,
  LoadAllState,
  TileActionStyle,
  TileActionStyleKey,
  WrapWithChromeOpts,
  StaticTierEntry,
  StaticTierMap,
} from './components/chrome';
// Tier badge vocabulary — shared between the in-bundle StaticTierBadge and the
// viewer's Export-static preflight modal. Aliased to avoid generic names in
// the package namespace. Note 'live' is absent (see StaticBadgeContext).
export {
  BADGE_LABEL as STATIC_TIER_BADGE_LABEL,
  BADGE_COLOR as STATIC_TIER_BADGE_COLOR,
  // Curated per-verdict sentence — the modal promises what the badge will say.
  staticTierExplanation,
} from './components/chrome/StaticBadgeContext';

// Component comments & annotation threads (/comments API).
export {
  TAB_THREAD_KEY,
  fetchCommentAccess,
  fetchCommentThreads,
  fetchCommentCounts,
  createCommentThread,
  addThreadComment,
  editThreadComment,
  deleteThreadComment,
  updateCommentThread,
  reviewCommentThread,
  deleteCommentThread,
  fetchPublishedAnnotations,
  signServeImageUrls,
  signDashboardLogoUrls,
  dashboardLogoIdFromUrl,
} from './api';
export { useSignedDashboardLogoUrl } from './useSignedDashboardLogoUrl';
export type {
  CommentThreadStatus,
  CommentViewState,
  CommentSelection,
  CommentAnchor,
  CommentAgentInfo,
  CommentAuthor,
  CommentEvidence,
  CommentReview,
  ThreadComment,
  ThreadStaleness,
  CommentThread,
  ThreadCreatePayload,
  AnnotationPatch,
  ThreadUpdatePayload,
  CommentCounts,
  PublishedAnnotation,
  ListThreadsOptions,
} from './api';

// Component export: what each component of a dashboard can be served as, and
// the URL that serves it (`/export/...`, on when `embed_enabled`).
export { fetchExportManifest, componentExportPath, compactExportFilters } from './api';
export type {
  ComponentExportFormat,
  ComponentExportManifestEntry,
  ComponentExportParams,
} from './api';

// API surface — fetchers, payload types, filter types
export {
  fetchDashboard,
  fetchAllDashboards,
  fetchFloatingComponents,
  fetchCrossTabComponents,
  fetchSpecs,
  fetchUniqueValues,
  fetchBreakdown,
  fetchCardMetric,
  fetchCardHeroValue,
  fetchColumnRange,
  fetchComponentData,
  bulkComputeCards,
  renderFigure,
  renderTable,
  fetchImagePaths,
  renderMap,
  fetchJBrowseSession,
  fetchTracksPreview,
  fetchUcscTracks,
  renderMultiQC,
  renderMultiQCGeneralStats,
  fetchServerStatus,
  fetchServerInfo,
  fetchVersionCheckAdmin,
  updateVersionCheckAdmin,
  resetVersionCheckAdmin,
  runVersionCheckAdmin,
  fetchPublicConfig,
  onPublicConfig,
  fetchCurrentUser,
  updateTab,
  deleteTab,
  reorderTabs,
  createTab,
  // Builder helpers
  fetchWorkflowsForUser,
  fetchProjectFromDashboard,
  fetchDeltaShape,
  fetchDataCollectionConfig,
  fetchDataCollectionPreview,
  fetchDashboardVersions,
  fetchDashboardVersion,
  createDashboardVersion,
  pinDashboardVersion,
  unpinDashboardVersion,
  renameDashboardVersion,
  deleteDashboardVersion,
  restoreDashboardVersion,
  fetchVersionCompatibility,
  fetchDeltaHistory,
  restoreComponentFromVersion,
  fetchDataVersionStatus,
  fetchUniqueValuesAt,
  fetchColumnRangeAt,
  HttpError,
  isHttpStatus,
  isStaleDataVersionError,
  isStaleDataVersionDetail,
  DATA_VERSION_GONE_EVENT,
  DEFINITION_COLLECTION_CHANGED_MESSAGE,
  previewFigure,
  previewMultiQC,
  fetchMultiQCBuilderOptions,
  analyzeFigureCode,
  fetchFigureParameterDiscovery,
  fetchFigureVisualizationList,
  upsertComponent,
  saveDashboardNotes,
  // Per-user dashboard filter state
  fetchDashboardFilterState,
  saveDashboardFilterState,
  deleteDashboardFilterState,
  uploadDashboardLogo,
  updateDashboardAppearance,
  // Instance branding (admin panel)
  fetchBrandingAdmin,
  updateBrandingAdmin,
  updateInstanceLook,
  resetBrandingAdmin,
  fetchBrandPresets,
  resolveBrandTheme,
  uploadBrandingLogo,
  // Auth helpers (React /auth page)
  fetchAuthStatus,
  loginUser,
  registerUser,
  createTemporaryUser,
  getAnonymousSession,
  oidcLoginUrl,
  oidcCallbackUrl,
  exchangeMagicToken,
  persistSession,
  clearSession,
  internalReadonlySession,
  isInternalReadonly,
  enterInternalReadonly,
  readonlyScope,
  leaveInternalReadonly,
  INTERNAL_SESSION_HEADER,
  AUTH_SESSION_EVENT,
  currentSessionId,
  validateSession,
  authFetch,
  refreshAccessToken,
  startSessionKeepAlive,
  stopSessionKeepAlive,
  // Dashboard management
  listDashboards,
  listProjects,
  createDashboard,
  editDashboard,
  deleteDashboard,
  duplicateDashboard,
  importDashboardJson,
  importDashboardYaml,
  validateDashboardJson,
  exportDashboardJson,
  // Serverless static export
  preflightStaticExport,
  dispatchStaticExport,
  pollStaticExport,
  downloadStaticExport,
  canExportStatic,
  getStaticExportAccess,
  bundleOpeningFilters,
  getPublicBundleStatus,
  publicBundleDownloadUrl,
  setPublicOfflineDownload,
  setInternalAnonymousRead,
  // Project management
  fetchProject,
  fetchIngestionReport,
  fetchProjectRuns,
  fetchProjectRunFiles,
  fetchIngestionHealth,
  fetchDataCollectionFiles,
  createProject,
  createProjectFromManifest,
  createProjectFromRun,
  listLocalDirs,
  listS3Dirs,
  inspectFolder,
  previewRunFile,
  previewRemoteUrl,
  findRunFolders,
  testRunStorage,
  builderCapabilities,
  builderTracksManifest,
  builderWriteManifest,
  builderTree,
  builderSuggest,
  builderRunsRegex,
  builderRunsOverview,
  builderMatch,
  builderLinksCheck,
  builderTemplate,
  builderFromTemplate,
  builderMetadata,
  builderContext,
  builderPlan,
  builderWrite,
  ApiDetailError,
  apiErrorCode,
  refreshManifest,
  getManifestRefreshRun,
  listProjectTemplates,
  updateProject,
  deleteProject,
  lockProject,
  unlockProject,
  listMigrationRequests,
  getMigrationRequest,
  regenerateMigrationThumbnails,
  approveMigrationRequest,
  rejectMigrationRequest,
  revalidateMigrationRequest,
  listMigrationTargets,
  createMigrationTarget,
  deleteMigrationTarget,
  listPushTargets,
  checkPush,
  getPushDestinations,
  startPush,
  listPushes,
  getPush,
  retryPush,
  listMigrationInvites,
  createMigrationInvite,
  revokeMigrationInvite,
  retryMigrationRequest,
  toggleProjectVisibility,
  setProjectVisibility,
  updateProjectPermissions,
  getProjectStorage,
  setProjectStorage,
  deleteProjectStorage,
  testProjectStorage,
  importProjectZip,
  exportProjectZip,
  exportProjectTemplate,
  fetchUserByEmail,
  fetchMultiQCByDataCollection,
  renameDataCollection,
  deleteDataCollection,
  createDataCollectionFromUpload,
  previewExcelSheets,
  createDataCollectionFromUrl,
  fetchTableEditStatus,
  setTableEditLock,
  setTableCoordinates,
  fetchTableForEdit,
  patchTableCells,
  restoreTableVersion,
  mergeTableFile,
  TableEditError,
  addTablesFromFolder,
  attachRun,
  // Groups (membership, group admins, project sharing)
  listGroups,
  listMyGroups,
  fetchGroup,
  fetchProjectEffectiveAccess,
  previewGroupMembers,
  searchShareCandidates,
  SHARE_CANDIDATE_MIN_QUERY,
  createGroup,
  updateGroup,
  deleteGroup,
  addGroupMember,
  removeGroupMember,
  setGroupAdmin,
  setGroupPI,
  setGroupPendingPI,
  // Admin
  listAllUsers,
  deleteUser,
  setUserAdmin,
  listAllProjects,
  listAllDashboards,
  listExampleProjects,
  cleanExampleProjects,
  // Admin backup & restore
  listBackups,
  getBackupSchedule,
  updateBackupSchedule,
  createBackup,
  downloadBackup,
  uploadBackup,
  validateBackup,
  restoreBackup,
  // Admin monitoring (Log & Task)
  fetchMonitoringTasks,
  fetchMonitoringTask,
  fetchIngestionRuns,
  fetchIngestionRun,
  fetchCliAgents,
  triggerCliAgentRun,
  fetchProjectIngestionRuns,
  fetchIngestionTriggerStatus,
  triggerProjectIngestion,
  fetchJob,
  fetchAppLogs,
  fetchMonitoringHealth,
  fetchLogCaptureLevel,
  setLogCaptureLevel,
  // Profile + CLI tokens
  fetchCurrentUserFull,
  editPassword,
  setAdminCredentials,
  adminCreateUser,
  fetchMyAvatarBlob,
  uploadMyAvatar,
  deleteMyAvatar,
  listLongLivedTokens,
  createLongLivedToken,
  deleteLongLivedToken,
  generateAgentConfig,
  // Cross-DC links
  listProjectLinks,
  createProjectLink,
  updateProjectLink,
  deleteProjectLink,
  listLinkResolvers,
  fetchLinkSuggestions,
  fetchMultiQCSampleMappings,
  fetchLinkMappingPreview,
  // Table joins
  listProjectJoins,
  previewProjectJoin,
  createProjectJoin,
  deleteProjectJoin,
  // Funnel filtering (issue #939)
  fetchFunnelValues,
  fetchNotebookPreflight,
  exportNotebook,
  startNotebookRender,
  fetchNotebookRenderStatus,
  downloadNotebookRender,
  fetchNotebookRenderBlob,
  ReportLayerConflict,
  fetchReportLayer,
  saveReportLayer,
  fetchReportOutline,
  startReportPreview,
  // MultiQC management (multipart uploads)
  createAssetDataCollection,
  createMultiQCDataCollection,
  checkMultiQCUniformity,
  appendMultiQCFiles,
  replaceMultiQCFiles,
  clearMultiQCDC,
  // Table DC management (multipart uploads)
  appendTableFiles,
  replaceTableFiles,
  clearTableDC,
  // Advanced viz
  fetchAdvancedVizKinds,
  fetchAdvancedVizData,
  fetchPolarsSchema,
  fetchVizSuggestions,
  fetchPhylogenyNewick,
  fetchGeojson,
  dispatchComputeEmbedding,
  pollComputeEmbedding,
  dispatchComplexHeatmap,
  pollComplexHeatmap,
  dispatchUpset,
  pollUpset,
  // Catalog compose + preview
  fetchCatalogCompose,
  fetchCatalogPreviewPayload,
} from './api';
export type {
  AdminBrandingState,
  BulkComputeOptions,
  BrandPreset,
  FloatingComponent,
  FloatingComponentsResponse,
  PersistentSection,
  CrossTabComponentsResponse,
  TableMutationResult,
  RoleDtypeSpec,
  IngestionReport,
  RecipeInput,
  ProjectRun,
  RunScan,
  RunFile,
  RunFileChange,
  RunReportChange,
  RunFiles,
  RunScanFiles,
  IngestionDataCollection,
  IngestionRun,
  IngestionSummary,
  RegisteredFile,
  VizKindSuggestion,
  VizSuggestionContext,
  VizSuggestionMatch,
  VizSuggestionsResponse,
  CatalogRender,
  FigureReferenceLine,
  FigureAnnotations,
  CatalogOutputMatch,
  CatalogModule,
  CatalogComposeResponse,
  CatalogPreviewRender,
  CatalogPreviewPayload,
  BreakdownPayloadDTO,
  CatalogSource,
  FigureStyleRequest,
  PermissionsGroup,
  GroupSummary,
  MyGroup,
  GroupMember,
  GroupDetail,
  AccessSource,
  EffectiveAccess,
  EffectiveAccessUser,
  GroupMemberPreview,
  ShareCandidate,
} from './api';
// Selection-as-filter helpers (Plotly/AG Grid → InteractiveFilter)
export {
  extractScatterSelection,
  extractRowSelection,
  mergeFiltersBySource,
  clearFiltersBySource,
  hasSelectionFilters,
  enrichFilterWithDcId,
  supportsSelectionGrouping,
  genomeRegionFilters,
  genomePosFilterIndex,
  regionFromFilters,
  isRegionFilter,
  cardScopedFilters,
} from './selection';
export type { GenomeRegionSelection } from './selection';

// Map panel: a map lifted out of the grid, available from every tab as a
// floating card or as a dock under the filter panel. Mount both shells — each
// renders nothing unless the panel is in its mode. The same shell holds a
// floating `molecule_3d` tile (the 3D structure panel): one `useMapPanel` call
// per kind, over `partitionFloating` of the family's floating components.
// Consumers that draw their own Plotly map (the builder / project previews)
// need this too — plotly leaves every map's basemap credit expanded on first
// paint. See the helper's own docstring.
export { collapseMapAttribution } from './components/map/collapseMapAttribution';
export { ensureGeoTopojson } from './components/map/geoAssets';
export {
  GEO_FRAMES,
  GEO_PROJECTIONS,
  GEO_RESOLUTION,
  categoriesByCount,
  categoryChip,
  countryCategoryLegend,
  countryColorscale,
  countryGeoLayout,
  countryScaleLegend,
  geoFrame,
  noDataColor,
  noDataLegendTrace,
  valueTicks,
} from './components/map/countryMapStyle';
export { default as MapPanelControl } from './components/mapPanel/MapPanelControl';
export type { MapPanelControlProps } from './components/mapPanel/MapPanelControl';
export { default as MapPanelSurface } from './components/mapPanel/MapPanelSurface';
export type { MapPanelSurfaceProps } from './components/mapPanel/MapPanelSurface';
export { default as MapPanelDock } from './components/mapPanel/MapPanelDock';
export type { MapPanelDockProps } from './components/mapPanel/MapPanelDock';
export { useMapPanel } from './components/mapPanel/useMapPanel';
export type { MapPanel, UseMapPanelOptions } from './components/mapPanel/useMapPanel';
export {
  FLOATING_VIZ_KINDS,
  PANEL_KINDS,
  floatingPanelKindOf,
  isFloatingComponent,
  partitionFloating,
} from './components/mapPanel/panelKinds';
export type { FloatingPanelKind, PanelKindSpec } from './components/mapPanel/panelKinds';
export { useCrossTabComponents } from './hooks/useCrossTabComponents';
export type { CrossTabComponents } from './hooks/useCrossTabComponents';
export type {
  MapPanelMode,
  MapPanelCardSize,
  MapPanelState,
} from './components/mapPanel/useMapPanelState';
export {
  readCrossTabFilters,
  writeCrossTabFilters,
  clearCrossTabFilters,
  persistableCrossTabFilters,
} from './crossTabFilters';
export type { CrossTabFilterPayload } from './crossTabFilters';
export {
  encodeFiltersForHash,
  decodeFiltersFromHash,
  readFiltersFromLocation,
  syncFiltersToLocation,
  buildFilterShareUrl,
  sanitizeRestoredFilters,
  filterComponentIndex,
} from './filterShare';
export { default as GenomeDebugPanel } from './components/genomeLink/GenomeDebugPanel';
export {
  readEditorFilters,
  writeEditorFilters,
  clearEditorFilters,
} from './editorFilters';
export type { EditorFilterPayload } from './editorFilters';

// Selection groups: named, colored snapshots of selections ("select & compare")
export {
  GROUP_FILTER_SOURCE,
  GROUP_FILTER_INDEX_PREFIX,
  MAX_GROUP_VALUES,
  GROUPING_COLOR,
  useGroupingColor,
  useGroupingColorVar,
  COLOR_BY_NONE,
  resolveGroupRender,
  selectableSelectionFilters,
  groupFromSelectionFilter,
  groupsToFilters,
  groupsRenderPayload,
  nextGroupColor,
  uniqueGroupName,
  defaultGroupName,
  readSelectionGroups,
  writeSelectionGroups,
} from './selectionGroups';
export type {
  SelectionGroup,
  SelectionGroupsPayload,
  GroupRenderDef,
  GroupRenderState,
  ColorByState,
  GroupingDisplay,
} from './selectionGroups';
export {
  GROUP_DECLINED_REASONS,
  GROUP_KIND_NOT_SPLIT_REASON,
  groupBadgeLabel,
  summarizeGroupStatus,
} from './groupStatus';
export type { GroupStatusEntry, GroupStatusSummary } from './groupStatus';
export { useSelectionGroups } from './hooks/useSelectionGroups';
export type { SelectionGroupsApi } from './hooks/useSelectionGroups';
export { useArmAnalysisOnCompare } from './hooks/useArmAnalysisOnCompare';
export {
  annotationsProblem,
  emptyAnnotations,
  mergeAccountAndLocal,
  MAX_ANNOTATION_COLUMNS,
  columnsFor,
  MAX_ANNOTATION_KEYS,
  MAX_ANNOTATION_ROWS,
  LABEL_SCOPE,
  MAX_LABEL_LENGTH,
  MAX_SERVER_GROUPS,
  copyName,
  labelScope,
  newAnnotationId,
  normaliseLabel,
  parseAnnotations,
  parseSharedColumns,
  readBrowserAnnotations,
  setLabel,
  splitForAccount,
  withShared,
  writeBrowserAnnotations,
} from './sessionAnnotations';
export { buildMetadataSheet, metadataSheetName } from './metadataSheet';
export type {
  AnnotationColumn,
  AnnotationTarget,
  BrowserRead,
  DashboardAnnotations,
  LabelScope,
} from './sessionAnnotations';
export {
  fetchAnnotationTables,
  fetchDashboardAnnotations,
  saveDashboardAnnotations,
  saveSharedLabels,
} from './api';
export type { AnnotationTable, AnnotationTablesLoad, SharedLabelsSave } from './api';
export type { AnnotationsLoad, AnnotationsSave } from './api';
export {
  annotationColumnBudget,
  deriveAnnotationGroups,
  distinctLabels,
  sameGroups,
} from './annotationGroups';
export type { Budget } from './annotationGroups';
export {
  asKey,
  fileColumnKeys,
  matchDroppedTable,
  MAX_DROP_BYTES,
  parseDroppedTable,
  parsePastedBlock,
} from './annotationInput';
export type { DropMatch, ParsedTable } from './annotationInput';
export { planAnnotationMerge, suggestedMergeMode } from './annotationMerge';
export type { AnnotationMergeMode, AnnotationMergeReport } from './annotationMerge';
export { useCategoricalColumns, useColorByColumnRender } from './hooks/useColorByColumns';
export { defaultFilterValue, withInteractiveDefaults } from './interactiveDefaults';
export type { ColorByColumn, ColorByColumnRender } from './hooks/useColorByColumns';
export type { GroupSummaryRow } from './components/interactive/ActiveFilterSummary';

// Cross-DC available-values intersection (powers greying-out unavailable
// options in interactive filter dropdowns) + the funnel-filtering layer on
// top of it (issue #939).
export {
  AvailableFilterValuesProvider,
  useAvailableSet,
  useFunnelState,
} from './availableValues';
export type { FunnelComponentState } from './availableValues';
export { default as FunnelView } from './components/interactive/FunnelView';
export type { FunnelViewProps } from './components/interactive/FunnelView';

// Data time travel: which Delta commit each collection is read at. Set by the
// viewer, consumed by every renderer's fetch.
export {
  DataVersionProvider,
  useDataVersions,
  useDataVersionRequest,
  dataVersionBody,
  dataPinBody,
  isDataVersionActive,
} from './dataVersions';
export {
  CurrentDataBadge,
  isCurrentDataOnlyType,
  showsCurrentDataOnly,
  CURRENT_DATA_HINT,
} from './components/chrome/CurrentDataBadge';
export { renderDefinitionKey } from './renderKey';
export type { DataVersionPins, DataVersionState } from './dataVersions';

// Real-time event subscription (WebSocket /events/ws)
export {
  useDataCollectionUpdates,
  useMonitoringEvents,
  ADMIN_MONITORING_CHANNEL,
  realtimeAvailable,
} from './realtime';
export type {
  RealtimeStatus,
  RealtimeMode,
  RealtimeEvent,
  MonitoringLiveEvent,
  MigrationLiveEvent,
} from './realtime';
export { default as RealtimeIndicator } from './components/RealtimeIndicator';
export { useRealtimeJournal } from './hooks/useRealtimeJournal';
export type { RealtimeJournalEntry } from './hooks/useRealtimeJournal';
export { batchIdsFromPayload } from './highlight';
export type { ActiveHighlight } from './highlight';

// Dashboard-wide UI scale (font-size) preference. The viewer app owns the
// provider; Plotly/AG Grid renderers consume the value for their non-Mantine
// pixel metrics.
export { UiScaleContext, useUiScale, UI_SCALE_STEPS, UI_SCALE_DEFAULT } from './uiScale';

// Brand theme (#397): the shared shape and its mapping onto Mantine. Lives
// here rather than in the viewer so every entry point that mounts its own
// MantineProvider (catalog preview, dev harnesses) can build the same theme.
export {
  BRAND_PALETTES,
  brandAccent,
  BrandingContext,
  LOGO_PALETTES,
  brandCssVariablesResolver,
  buildDepictioTheme,
  depictioTheme,
  isEmptyBrandTheme,
  isHexColor,
  mergeBrandThemes,
  isMantinePaletteName,
  resolveBrandLogo,
  useBrandAccent,
  useBrandAccents,
  useBranding,
} from './brandTheme';
export type {
  BrandPlots,
  BrandRole,
  BrandSurfaces,
  BrandTheme,
  DepictioThemeOptions,
  LogoMode,
  TintMode,
} from './brandTheme';

// Dashboard chrome style: role-based buttons, swappable at runtime.
export * from './chrome';

// Brand theme editor + live preview, shared by the /admin Branding panel and
// the per-dashboard appearance panel — the two levels edit the same model, so
// they share the controls rather than mirroring each other.
export {
  BrandScope,
  BrandThemeForm,
  BrandThemePreview,
  PLOT_TEMPLATE_OPTIONS,
  useBrandScopeAttributes,
  useResolvedBrandTheme,
} from './components/branding';
export type {
  BrandScopeAttributes,
  BrandFormScope,
  BrandThemeFormProps,
  BrandThemePreviewProps,
} from './components/branding';

// Render-fetch queue. Apps that own the filter state call
// ``bumpFetchGeneration`` when it changes, so requests queued for the previous
// filter are dropped instead of running against a question nobody is asking.
export {
  bumpFetchGeneration,
  currentFetchGeneration,
  fetchQueueState,
  isStaleFetch,
  setFetchConcurrency,
  StaleFetchError,
} from './fetchQueue';

export type {
  StoredMetadata,
  LinkSuggestion,
  GeoJsonCollection,
  GeoJsonFeature,
  TextValueSpec,
  DashboardData,
  FilterSectionSpec,
  CategoryColors,
  DashboardSummary,
  InteractiveFilter,
  InteractiveFilterSource,
  DashboardFilterStateResponse,
  BulkComputeResponse,
  FigureResponse,
  TableResponse,
  JBrowseSessionResponse,
  JBrowseTrackRow,
  UcscTrackOption,
  UcscTrackGroup,
  UcscTracksQuery,
  UcscTracksResponse,
  ServerStatusResponse,
  ServerInfo,
  VersionCheckBlock,
  VersionCheckAdmin,
  PublicConfigResponse,
  CurrentUser,
  UpdateTabPayload,
  TabOrderEntry,
  WorkflowEntry,
  DcShapeResponse,
  PreviewResult,
  DashboardPreviewInfo,
  DataVersionKind,
  DashboardVersionKind,
  DataCollectionStamp,
  DashboardVersionSummary,
  DashboardVersionListResponse,
  DashboardVersionTab,
  DashboardVersionDetail,
  RestoreVersionResult,
  DataPinFields,
  DataVersionCollectionState,
  DataVersionCollectionStatus,
  DataVersionStatusResponse,
  DataVersionGoneDetail,
  CompatibilityCheck,
  CompatibilityReport,
  DeltaVersionEntry,
  DeltaHistoryResponse,
  RestoreComponentResult,
  FigurePreviewRequest,
  MultiQCPreviewRequest,
  MultiQCBuilderOptions,
  CodeAnalysis,
  FigureParameterSpec,
  FigureParameterType,
  FigureParameterCategory,
  FigureVisualizationGroup,
  FigureVisualizationDefinition,
  FigureVisualizationSummary,
  SaveComponentOptions,
  // Auth types
  AuthMode,
  AuthStatusResponse,
  AvatarInfo,
  SessionPayload,
  RegisterResult,
  SsoProvider,
  // Dashboard management types
  DashboardListEntry,
  DashboardPermissions,
  DashboardPermissionsUser,
  ProjectListEntry,
  ProjectVisibility,
  ReadonlyScope,
  DataOrigin,
  FolderTableFile,
  FolderTableCreated,
  FolderTablesReport,
  AttachRunMatch,
  AttachRunReport,
  ProjectProvenance,
  ImportHop,
  PublishedLock,
  CreateDashboardInput,
  EditDashboardInput,
  ImportDashboardOptions,
  ImportDashboardResult,
  // Serverless static export types
  StaticExportTierRow,
  StaticExportLinkRow,
  StaticExportSizeEstimate,
  StaticExportPreflight,
  StaticExportCollection,
  PublicBundleStatus,
  PublicReportStatus,
  PublicCopyFile,
  StaticExportAccess,
  StaticExportTab,
  StaticExportPythonRuntime,
  PythonRuntimeMode,
  StaticExportResult,
  StaticExportJob,
  // Project management types
  CreateProjectInput,
  CreateProjectResult,
  FromManifestRequest,
  FromManifestReport,
  FromRunRequest,
  FromRunReport,
  SharedRunSamples,
  SamplesCheckGap,
  FromRunDCPreview,
  FromRunRecipePreview,
  FromRunRecipeSource,
  DetectedTemplate,
  TemplateMatch,
  LocalDirEntry,
  LocalDirListing,
  S3DirListing,
  FolderRequestOptions,
  RunStorageIn,
  FolderContents,
  FolderInspection,
  RunInfoSummary,
  RunReportFile,
  RunTaskSummary,
  RunInputFile,
  RunFilePreview,
  FoundRunFolder,
  FindRunsResult,
  BuilderCapabilities,
  BuilderStoreSummary,
  BuilderTracksCheck,
  BuilderTracksManifest,
  BuilderTreeEntry,
  BuilderTreeListing,
  BuilderCatalogMatch,
  BuilderSuggestion,
  BuilderRunsRegex,
  BuilderRunsOverview,
  BuilderRunsShape,
  BuilderSchemaMismatch,
  BuilderMatchResult,
  BuilderColumnInfo,
  BuilderColumnPair,
  BuilderLinkCheck,
  BuilderLinkCheckRef,
  BuilderLinkSuggestion,
  BuilderLinksCheck,
  BuilderTemplateResult,
  BuilderBaseCollection,
  BuilderBaseCollectionKind,
  BuilderBaseSource,
  BuilderBaseVariable,
  BuilderBaseWorkflow,
  BuilderScanEdit,
  BuilderSourceEdit,
  BuilderWorkflowEdit,
  BuilderTemplateBaseEdits,
  BuilderTemplateDescription,
  FromRunTemplateEdits,
  BuilderRepoMetadata,
  BuilderContext,
  BuilderWriteResult,
  BuilderRequestOptions,
  ManifestIngestDCResult,
  ManifestRefreshStatus,
  ManifestRefreshEntry,
  ManifestRefreshReport,
  RefreshManifestInput,
  DashboardImportResult,
  TemplateVariable,
  TemplateInfo,
  TemplateListResponse,
  EditProjectInput,
  ProjectPermissionsInput,
  ProjectStorageConfig,
  ProjectStorageConfigInput,
  ProjectStorageTestResult,
  ExportTemplateRequest,
  MultiQCReportSummary,
  MultiQCReportsList,
  CreateDataCollectionUploadInput,
  ExcelSheetPreview,
  ExcelSheetsResponse,
  CreateDataCollectionResult,
  TableEditStatus,
  TableCoordinates,
  TableEditColumn,
  TableColumnKind,
  TableEditData,
  TableCellEdit,
  TableCellError,
  TableEditResult,
  TableRestoreResult,
  TableMergeMode,
  TableMergeColumn,
  TableMergeKeyCandidate,
  TableMergeReport,
  // Admin types
  AdminUser,
  AdminCreateUserInput,
  AdminProject,
  AdminDashboard,
  ExampleProject,
  // Admin backup & restore types
  AdminBackupEntry,
  BackupScheduleStatus,
  BackupCollectionValidation,
  BackupValidationResult,
  BackupCreateResult,
  BackupUploadResult,
  BackupRestoreResult,
  // Admin monitoring types
  MonitoringTaskEvent,
  MonitoringIngestionRun,
  MonitoringIngestionStep,
  MonitoringIngestionDataCollection,
  MonitoringIngestionError,
  MonitoringProgress,
  MonitoringCliAgent,
  IngestionTriggerStatus,
  IngestionTriggerResult,
  JobStatusResponse,
  MonitoringAppLog,
  MonitoringHealth,
  // Profile + CLI token types
  ProfileUser,
  CliToken,
  CreatedToken,
  CliAgentConfig,
  // Link types
  LinkResolverName,
  LinkTargetType,
  DCLink,
  DCLinkConfig,
  CreateLinkInput,
  UpdateLinkInput,
  ResolverInfo,
  LinkMappingPreviewRow,
  LinkMappingPreviewResponse,
  // Table join types
  JoinType,
  ProjectJoinEntry,
  ProjectJoinsResponse,
  JoinInput,
  JoinSideSummary,
  JoinPreview,
  CreateJoinResult,
  DeleteJoinResult,
  JoinDashboardRef,
  JoinRebuildOutcome,
  JoinRenamedColumn,
  // Funnel filtering types (issue #939)
  FunnelTargetResult,
  FunnelStage,
  FunnelValuesResponse,
  NotebookInclusion,
  NotebookPreflight,
  NotebookPreflightComponent,
  // Server-to-server push types
  MigrationRequestStatus,
  MigrationTransferMode,
  MigrationRequestSummary,
  MigrationRequestDetail,
  MigrationDashboardSummary,
  MigrationDcSummary,
  MigrationTarget,
  MigrationTargetList,
  PushPreflightResult,
  PushDestination,
  PushDestinations,
  PushInviteInfo,
  PushRemoteStatus,
  MigrationPush,
  MigrationPushStatus,
  MigrationInvite,
  MigrationInviteState,
  MigrationInviteDefaults,
  MigrationInviteList,
  NotebookRenderStatus,
  NotebookPdfStyle,
  NotebookTheme,
  NotebookRenderOutput,
  CombinedDefaultView,
  ReportDoc,
  ReportCover,
  ReportOrientation,
  ReportTabPlacement,
  ReportTile,
  ReportTab,
  ReportLayer,
  ReportSettings,
  ReportOutlineEntry,
  ReportOutlineTab,
  ReportOutline,
  ReportLayerConflictDetail,
  // MultiQC management types
  CreateMultiQCDCInput,
  MultiQCMutationResult,
  MultiQCUniformityCheckResult,
  // Advanced viz types
  AdvancedVizKind,
  AdvancedVizKindDescriptor,
  KindExampleTable,
  KindExpectedShape,
  AdvancedVizDataResponse,
} from './api';

// Anonymous browser telemetry — shared with the Tools Studio, which aliases this
// package in its Vite config so both apps use one consent implementation.
export { capture, initTelemetry, isOptedOut, setOptOut } from './telemetry';
export type { TelemetryConfig } from './telemetry';

export { COMPONENT_TYPE_VISUALS, componentTypeVisual } from './componentTypeMeta';
export type { ComponentTypeVisual } from './componentTypeMeta';

// Dashboard search: the index and ranking behind the apps' Cmd/Ctrl+K palette,
// and the request a surface answers by unfolding what hides a component.
export {
  boundColumns,
  buildSpotlightIndex,
  componentKindLabel,
  componentTitle,
  groupSpotlightHits,
  humanizeKind,
  searchSpotlight,
  stripMarkdown,
  SPOTLIGHT_PER_TAB,
} from './spotlight';
export type {
  SpotlightEntry,
  SpotlightGroup,
  SpotlightHit,
  SpotlightSnippet,
  SpotlightTab,
  TextRange,
} from './spotlight';
export {
  REVEAL_COMPONENT_EVENT,
  requestRevealComponent,
  useRevealComponent,
} from './reveal';
export type { RevealComponentDetail } from './reveal';
export { brandColors } from './brandColors';
export { catalogToolUrl } from './catalogLinks';

// Shareable listing views: the /dashboards and /projects pages encode their
// filters into the URL, and both narrow on the template a project came from.
export {
  describeRevisionMismatch,
  matchesTemplateFilter,
  parseTemplateOrigin,
  readTemplateRevision,
  templateFilterValues,
  templateRevisionMismatch,
} from './templateFilter';
export type {
  ParsedTemplate,
  TemplateRevision,
  TemplateRevisionMismatch,
} from './templateFilter';
// "From a run folder": locations, the template catalog per pipeline, and the
// reading of a run-folder plan.
export {
  folderAncestors,
  folderName,
  folderSource,
  isLocalFolderPath,
  isS3Location,
  middleEllipsis,
  normalizeFolder,
  parentFolder,
  pathBarQuery,
  relativeToFolder,
  relativeToRunFolder,
  shortenFolder,
  shortenHome,
} from './runFolderPaths';
export type { FolderSource } from './runFolderPaths';
export { provenanceBadge } from './provenance';
export type { ProvenanceBadgeInfo, ProvenanceState } from './provenance';
export { bareVersion } from './versions';
export {
  compareVersions,
  defaultVersionFor,
  findRunPipeline,
  formatVersion,
  groupRunTemplates,
  isRunFolderCapable,
  runTemplateMatch,
  runTemplateMatchText,
  sameVersion,
  sourceLabel,
  splitTemplateId,
} from './runFolderTemplates';
export type {
  RunPipeline,
  RunPipelineGroup,
  RunTemplateEntry,
  RunTemplateMatch,
  RunTemplateMatchInput,
  RunTemplateVersion,
  TemplateIdParts,
} from './runFolderTemplates';
export {
  groupRunCollections,
  isCollectionReady,
  runCollectionSection,
  runCollectionTotals,
  runFoundNothing,
} from './runFolderReport';
export type { RunCollectionEntry, RunCollectionSection } from './runFolderReport';
export { humanizeVariableName, templateSettingValue } from './runFolderVariables';
export type { TemplateSettingValue } from './runFolderVariables';
export {
  EMPTY_RUN_STORAGE_FIELDS,
  isPrivateBucketRefusal,
  runStorageFieldErrors,
  runStorageFieldsBlank,
  runStorageFromFields,
  s3BucketOf,
  storageForLocation,
} from './runFolderStorage';
export type {
  RunStorageBinding,
  RunStorageFieldErrors,
  RunStorageFields,
} from './runFolderStorage';
export {
  BUILDER_BIOIMAGE_FORMATS,
  BUILDER_CATALOGS,
  BUILDER_DC_TYPES,
  BUILDER_LINK_RESOLVERS,
  DEFAULT_CRS,
  DEFAULT_FREE_ASSEMBLY,
  EMPTY_PROJECT_FIELDS,
  LINK_SOURCE_TYPES,
  METATYPE_DC_TYPES,
  READER_FORMATS,
  EXCEL_FORMATS,
  SINGLE_FILE_DC_TYPES,
  SPATIALDATA_FORMAT,
  TRACK_COLUMN_FIELDS,
  BUILDER_HANDOFF_KEY,
  DEFAULT_ENGINE,
  DEFAULT_WORKFLOW_NAME,
  allBuilderDcs,
  assemblyIssue,
  bioimageFormatOf,
  blockingIssues,
  builderDraftKey,
  builderReducer,
  clearBuilderDraft,
  coordinatesIssue,
  dcTypeAvailability,
  defaultDcProps,
  defaultLinkResolver,
  builderDcColumns,
  builderWildcardValues,
  acceptsRunsDefault,
  defaultLinkTargetField,
  fallbackBuilderCapabilities,
  findBuilderDc,
  globIssue,
  globToRegex,
  initialBuilderState,
  isStorePath,
  isTagTaken,
  readsTrackFiles,
  isTrackFilePath,
  isWorkflowNameTaken,
  linkIssues,
  linkSourceTags,
  linkTargetTags,
  loadBuilderDraft,
  newLinkDraft,
  normalizeDcDraft,
  normalizeReaderOptions,
  offeredDcTypes,
  parseBuilderState,
  regexToGlob,
  saveBuilderDraft,
  seedPropsForCapabilities,
  tableTags,
  tagFromGlob,
  tagFromPath,
  stateFromTemplateBase,
  baseCollections,
  baseDependants,
  collectionFolderStatus,
  collectionMatchSummary,
  templateFileClaims,
  baseCollectionDraft,
  folderStatusOf,
  scopeRemovals,
  baseEditCounts,
  baseIssues,
  WORKFLOW_EDIT_KEYS,
  baseKept,
  baseRemoved,
  baseVariables,
  findProjectCollection,
  toBaseEdits,
  takeBuilderHandoff,
  toProjectDraft,
  uniqueTag,
  validateBuilderState,
  wildcardIssues,
  writeBuilderHandoff,
} from './projectBuilder';
export type {
  WorkflowEditKey,
  CollectionFolderStatus,
  CollectionPlanRow,
  BuilderAction,
  BuilderBioimageFormat,
  BuilderBioimageProps,
  BuilderCatalogName,
  BuilderCustomAssembly,
  BuilderDcDraft,
  BuilderDcProps,
  BuilderDcType,
  BuilderGenomicTracksProps,
  BuilderGeoJSONProps,
  BuilderHandoff,
  BuilderHandoffProject,
  BuilderHandoffDetection,
  BuilderHandoffIntent,
  BuilderImageProps,
  BuilderIndexedFileProps,
  BuilderIssue,
  BuilderLinkDraft,
  BuilderLinkResolver,
  BuilderMetatype,
  BuilderMultiQCProps,
  BuilderPhylogenyProps,
  BuilderProjectDraft,
  BuilderProjectFields,
  BuilderReaderOptions,
  BuilderRootSpec,
  BuilderScanMode,
  BuilderSendOptions,
  BuilderSpatialCoordinates,
  BuilderSpatialDataTableSource,
  BuilderState,
  BuilderStorage,
  BuilderTableProps,
  BuilderTrackColumnField,
  BuilderValidateOptions,
  BuilderWildcard,
  BuilderWorkflowCatalog,
  BuilderWorkflowDraft,
  BuilderWorkflowPatch,
  BuilderWorkflowState,
  BuilderWorkflowStructure,
  DcTypeAvailability,
  LocatedDc,
  BuilderBaseState,
  LocatedBaseCollection,
  ProjectCollection,
} from './projectBuilder';
export {
  asEnum,
  asList,
  asScalar,
  decodeListingParams,
  encodeListingParams,
} from './listingUrlState';
export type { ListingParams } from './listingUrlState';
export {
  ADMIN_TABS,
  EMPTY_INGESTION_FILTERS,
  INGESTION_STATUSES,
  MONITORING_PANES,
  adminUrl,
  parseAdminUrl,
} from './adminUrlState';
export type {
  AdminRoute,
  AdminTab,
  IngestionFilters,
  IngestionStatusFilter,
  MonitoringPane,
  ParsedAdminUrl,
} from './adminUrlState';
export { Z_LAYERS } from './zLayers';
// The dashboard Guide: what it says about a tab, read from the dashboard.
export {
  buildGuideModel,
  GUIDE_ACTIONS,
  GUIDE_EDIT_ACTIONS,
  resolveGuideSettings,
  tileActions,
} from './guide/guideModel';
export {
  actionsTileRank,
  analysisCardRank,
  analysisFigureRank,
  analysisSelectableFigureRank,
  analysisTableRank,
  demoSectionsOf,
  excludedOnTab,
  familyOrder,
  figureDrawsGroups,
  foldableSectionsOf,
  groupDisplaysOf,
  hasCards,
  pickFilterDemo,
  pickFromFamily,
  pinnedDemoSections,
  selectionColumnOf,
  genomeConfigOf,
  genomeTabsOf,
  jbrowseRank,
  siblingDemoSections,
  takesSelection,
} from './guide/demoSources';
export type {
  GuideDemoSection,
  GuideFamilyDoc,
  GuideFamilyPick,
  GuideFilterDemoPick,
  GuideGenomeConfig,
  GuideGenomeSection,
  GuideGenomeTab,
  GuideSiblingSectionsPick,
  PinnedDemoSections,
} from './guide/demoSources';
// Tiles drawn a second time elsewhere on the page (the Guide) measure under a
// scope of their own, so the canvas grid never takes their heights.
export { AutofitScope } from './components/autofit';
export {
  editActionsFor,
  GUIDE_TILE_TYPES,
  ownControlsFor,
  rowActionsFor,
} from './guide/tileActionCatalog';
export type {
  GuideEditAction,
  GuideOwnControl,
  GuideRowAction,
  GuideTileType,
} from './guide/tileActionCatalog';
export type {
  GuideAction,
  GuideActionKey,
  GuideEditActionKey,
  GuideFilterSection,
  GuideGridSection,
  GuideModel,
  GuideModelInput,
  GuideSelectionKind,
  GuideSelectionSource,
  GuideSettings,
  GuideTab,
  GuideTabGroup,
} from './guide/guideModel';

// Datawrapper-style chart annotations: types, Plotly conversion, event capture.
export * from './annotations';
export {
  AnnotateToolbar,
  AnnotationColorPicker,
  AnnotationEditor,
  AnnotationForm,
  InlineAnnotationEditor,
} from './components/annotations';
export type {
  AnnotateToolbarProps,
  AnnotationColorPickerProps,
  AnnotationEditorProps,
  AnnotationFormProps,
  InlineAnnotationEditorProps,
} from './components/annotations';
export { HighlightProvider, useHighlight, usePublishHighlight } from './highlight/bus';
export type { HighlightEvent } from './highlight/bus';
export {
  residueRangeFilters,
  residueRangeFromFilters,
  residueEntityFromFilters,
  isResidueFilter,
} from './selection';

export {
  ANALYSIS_STATE_VERSION,
  buildAnalysisState,
  toAnalysisFilter,
  toAnalysisGroup,
  toAnalysisColorBy,
} from './analysisState';
export type {
  AnalysisState,
  AnalysisFilter,
  AnalysisFilterMetadata,
  AnalysisGroup,
  AnalysisColorBy,
  AnalysisFunnel,
  AnalysisSplitPanel,
  AnalysisContext,
  BuildAnalysisStateInput,
} from './analysisState';

export { panelsForGrouping } from './splitPanels';

// What changed since the reader's last visit (#1397).
export {
  fetchDashboardChanges,
  recordDashboardVisit,
  markDashboardSeen,
  fetchProjectChanges,
  recordProjectVisit,
  markProjectSeen,
  fetchProjectTimeline,
  fetchChangesPrefs,
  saveChangesPrefs,
  fetchChangesInbox,
  fetchComponentDiff,
} from './api';
export type {
  MarkMode,
  ReaderBaseline,
  DismissedComponents,
  DataChange,
  FailedIngestion,
  DashboardChange,
  CommentChange,
  DashboardChangeSet,
  ProjectRunChange,
  ProjectDashboardChange,
  ProjectChangeSet,
  ChangesQuery,
  TimelineEvent,
  InboxItem,
  ComponentDiff,
  ComponentDiffMeta,
  SupportedComponentDiff,
  DiffPoint,
  DiffPointsMove,
  DiffPoints,
  DiffGroup,
  DiffGroups,
  DiffSamples,
  DiffRow,
  DiffRowChange,
  DiffRows,
  DiffUnsupported,
} from './api';

// Change marks on the canvas, and the browser-held mark of an anonymous reader (#1397).
export {
  ChangeMarksContext,
  ChangeMarksProviderBase,
  EMPTY_CHANGE_MARKS,
  changeKey,
  useChangeMark,
  useChangeMarkDetails,
  useNewsSplitGroups,
  useOverlayNewRuns,
  useRunUnscoped,
} from './changeMarks';
export type { ChangeReason, ChangeMarksValue } from './changeMarks';
export { OVERALL_COLOR, OVERALL_LABEL, panelFilters, panelsFromGroups } from './splitPanels';
export type { PanelSpec } from './splitPanels';
export {
  DIFF_HOVER,
  DIFF_TRACE_PREFIX,
  applyFigureDiffOverlay,
  buildFigureDiffOverlay,
  diffSummaryParts,
  diffSummaryText,
  isDiffTraceName,
  resolveDiffColors,
} from './figureDiffOverlay';
export type {
  DiffColors,
  FigureDiffOverlay,
  PlotlyFigureLike,
  TracePatch,
} from './figureDiffOverlay';
export { useComponentDiff, useFigureDiffOverlay } from './hooks/useComponentDiff';
export { default as DiffSummaryChip } from './components/chrome/DiffSummaryChip';
export {
  CHANGES_KEY_PREFIX,
  CHANGES_MODE_KEY,
  changesStorageKey,
  isMarkMode,
  mergeLocalDismissed,
  readLocalMode,
  readLocalReader,
  writeLocalBaseline,
  writeLocalMode,
} from './changesStore';
export type { LocalReaderState } from './changesStore';
export {
  fetchUsageReport,
  fetchUsageCsv,
  isUsageOptedOut,
  sendUsageHit,
  setUsageOptOut,
} from './api';
export type { UsageGranularity, UsagePoint, UsageQuery, UsageReport } from './api';
export { CARD_FRAME, CARD_RULE } from './components/cardFrame';

// Shared plot palettes and chrome tokens (one source with the Python side).
export {
  PLOT_FONT_FAMILY,
  PLOT_FONT_SIZES,
} from './palettes.generated';
export type { PlotFontSizes } from './palettes.generated';
export {
  DEFAULT_PALETTE_ID,
  PALETTE_IDS,
  annotationInk,
  assignColors,
  categoricalPalette,
  divergingPalette,
  orderWithRemainderLast,
  plotChrome,
  reservedKind,
  semanticColor,
  sequentialPalette,
  toColorscale,
} from './palettes';
export type { ChromeTokens, ColorScheme, PaletteId, ReservedKind } from './palettes';
export {
  brandColorway,
  defaultCategorical,
  resolveCategoricalPalette,
  stableColorMap,
} from './colors';
// How a table draws a coloured value: the dashboard's dot, or a report's chip.
export { CategoryCellStyleContext } from './components/tableCategoryCell';
export type { CategoryCellStyle } from './components/tableCategoryCell';
export { appPathname, appUrl, BASE_PATH, stripBasePath, withBasePath } from './basePath';
export { COMPARE_TYPES, compareGroups, numericMeasures } from './compareFigure';
export type { CompareGroup } from './compareFigure';
export { fetchCompareFigure } from './api';
export type { CompareFigureResponse, CompareType } from './api';
