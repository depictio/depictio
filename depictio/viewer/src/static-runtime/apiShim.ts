/**
 * Offline API shim for the serverless static-bundle runtime.
 *
 * vite.combined.config.ts redirects every import of the real
 * `depictio-react-core` api.ts to this module (see vite-plugins/module-shim).
 * It re-exports the real api unchanged, then overrides only the render-path
 * data functions so the real App + ComponentRenderer render from the bundle
 * manifest. Phase 0: every override serves the component's *frozen* payload —
 * later phases route live tiers through depictio-static-core's query kernels.
 *
 * Keying (mirrors catalog-preview's mockApi): figure/table/map/image/multiqc/
 * jbrowse payloads by component index; interactive + advanced_viz requests
 * carry a dc_id, resolved to a component index via the dashboard document.
 * `fetchComponentData` is intentionally NOT shimmed — it has no callers
 * (RFC errata #5).
 *
 * SHIM SURFACE. The rule is: every api.ts export that touches the network AND
 * sits in the static entry's module graph must be overridden here. That graph
 * was walked from `static-runtime/combined/main.tsx` (which mounts App directly — no
 * router, so builder/, dashboards/, admin/, profile/, cli-agents/ and auth/
 * are absent from the bundle entirely, and their api calls are unreachable by
 * construction, not by luck). The one management page a bundle mounts is the
 * project page (`ProjectPage` -> the live `ProjectDetailApp`): its reads are
 * answered below from the manifest, its server-only parts are swapped out at
 * build time (projectServerStubs.tsx) and its write paths refuse here.
 * `scripts/check-static-shim.mjs` walks the same graph. Two traps the first
 * walk found:
 *   - reachability is not "fires on page load". `fetchMapData` and
 *     `fetchProject` are one user click deep (a map's data popover; the
 *     header's Settings gear, which unlike Edit carries no `isStaticBundle`
 *     guard) — a clean load trace proves nothing about them.
 *   - a shimmed function does not make its module safe: `availableValues`
 *     dispatches to `fetchUniqueValues` (shimmed) OR
 *     `fetchMultiQCSampleMappings` (was not).
 * The static-export calls (`preflightStaticExport` & co.) are refused below
 * and `canExportStatic` answers false: the export modal IS in the graph
 * (`SettingsDrawer` renders it) and its opener lives in `SettingsDrawer`'s
 * Export section, a surface that IS reachable in a bundle, behind the
 * `!isStaticBundle` guard.
 *
 * NOT an api.ts concern, but the last thing standing between a bundle and a
 * zero-network load: Iconify. `../icons` registers only the source-SCANNED
 * icon subset, so an icon named solely in dashboard YAML/Mongo (mdi:penguin,
 * mdi:island, …) misses and @iconify/react falls back to its three public API
 * hosts — measured as 6 aborted requests on the penguins bundle, present both
 * before and after this file's overrides. STILL OPEN; the fix belongs at the
 * static entry beside `import '../icons'`, not here
 * (`addAPIProvider('', { resources: [] })` refuses the fallback outright).
 */

// Real api (importer === this file, so the shim plugin lets it through).
export * from '../../../../packages/depictio-react-core/src/api';

import type {
  AdvancedVizDataRequest,
  AdvancedVizDataResponse,
  CrossTabComponentsResponse,
  DashboardData,
  DashboardListEntry,
  DCLink,
  DashboardSummary,
  FigureResponse,
  FloatingComponent,
  FloatingComponentsResponse,
  RenderFigureOptions,
  FunnelStageColumn,
  FunnelValuesResponse,
  InteractiveFilter,
  JBrowseCallDensity,
  JBrowseCallsResponse,
  JBrowseGeneHit,
  PersistentSection,
  PreviewResult,
  ProjectJoinEntry,
  ProjectJoinsResponse,
  ProjectListEntry,
  ResolverInfo,
  ResolvedGroupsResult,
  StoredMetadata,
  TextFilterMatchesResult,
  VizSuggestionsResponse,
} from '../../../../packages/depictio-react-core/src/api';

import {
  base64ToBytes,
  scopeRegionFilters,
  type GroupingOutcome,
  type GroupingRequest,
  distributionSample,
  tableFormatNumbers,
  type TableFormatSpec,
} from 'depictio-static-core';

import {
  bundle,
  bundledTabs,
  familyMetadata,
  frozenPayload,
  interactiveIndexFor,
  rawBundle,
} from './bundle';
import { bundleDashboards, linkAsApiLink, projectAsApiProject } from './projectModel';
import {
  columnRangeLive,
  computeCardsLive,
  contactMapLive,
  coverageTrackLive,
  dataRefFor,
  previewLive,
  fetchAdvancedVizDataLive,
  renderFigureLive,
  renderPrologueFigureLive,
  renderTableLive,
  specsLive,
  userColumns,
  keptValues,
  sankeyLive,
  type ContactMapLiveRequest,
  type CoverageTrackLiveRequest,
  type SankeyLiveRequest,
} from './liveData';
import {
  funnelValuesLive,
  rankedValuesLive,
  resolvedGroupsLive,
  rowValuesLive,
  textFilterMatchesLive,
  uniqueValuePageLive,
} from './interactiveLive';
import { themedFrozenFigure } from './mantinePlotlyTemplate';
import { withReachableBasemap } from './mapBasemap';
import { pythonJob, pythonJobFor, runPythonJob, TooManyRowsError } from './pyodide/jobs';
import { renderMultiQCGeneralStatsStatic, renderMultiQCStatic } from './multiqcShim';

// ---- authFetch: object files and the structure resolver ---------------------

/** One `blob:` URL per shipped object, created on first use. */
const objectUrls = new Map<string, string>();

function objectUrl(uri: string): string | null {
  const hit = objectUrls.get(uri);
  if (hit) return hit;
  if (!uri.startsWith('inline:')) return null;
  const b64 = rawBundle().inline_blobs?.[uri.slice('inline:'.length)];
  if (b64 === undefined) return null;
  const url = URL.createObjectURL(new Blob([base64ToBytes(b64) as BlobPart]));
  objectUrls.set(uri, url);
  return url;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const INDEXED_RE = /\/files\/indexed\/([^/?#]+)/;
const RESOLVE_RE = /\/advanced_viz\/structure\/resolve(?:[?#]|$)/;

/** Normalise a resolver identifier the way `resolveKey` does. */
function idKey(v: unknown): string | null {
  const s = typeof v === 'string' ? v.replace(/\s+/g, '').toUpperCase() : '';
  return s || null;
}

const READ_ONLY = 'not available in a read-only static bundle';

/**
 * A call a bundle answers with a rejection and no request: a write path, or a
 * read of server state the file does not carry. `what` is the message (most
 * say what is `READ_ONLY`). The callers catch it as they would an HTTP error.
 */
function refuse(what: string): (..._args: unknown[]) => Promise<never> {
  return async () => {
    throw new Error(what);
  };
}

/**
 * `authFetch` stand-in. The real one reaches the API; offline it answers the
 * two object reads the protein tiles make from the manifest and refuses the
 * rest as a 503 Response (never a network call):
 *
 * - `GET /files/indexed/{dc_id}` → `objects[dc_id]` with a `blob:` URL per
 *   shipped file (the renderer's loader fetches and gunzips it as usual);
 * - `POST /advanced_viz/structure/resolve` → the resolver answer frozen at
 *   export for the same uniprot / gene / sequence, else 404 "not found".
 */
export async function authFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const url = String(input);
  const indexed = INDEXED_RE.exec(url);
  if (indexed) {
    const dcId = decodeURIComponent(indexed[1]);
    const coll = rawBundle().objects?.[dcId];
    if (!coll) {
      return jsonResponse(
        { detail: 'This file collection is not in the bundle.' },
        404,
      );
    }
    const files = coll.files
      .map((f) => ({
        sample: f.sample,
        name: f.name,
        size_bytes: f.size_bytes,
        url: objectUrl(f.uri),
        index_url: null,
      }))
      .filter((f) => f.url !== null);
    return jsonResponse({
      data_collection_id: dcId,
      format: coll.format,
      index_suffix: '',
      assembly: null,
      sample_col: 'sample',
      // blob: URLs do not expire; the renderer's refresh tick re-reads this.
      expires_in: 24 * 3600,
      files,
    });
  }
  if (RESOLVE_RE.test(url)) {
    let ask: Record<string, unknown> = {};
    try {
      ask = JSON.parse(String(init.body ?? '{}')) as Record<string, unknown>;
    } catch {
      ask = {};
    }
    const want = {
      uniprot: idKey(ask.uniprot),
      gene: idKey(ask.gene),
      sequence: idKey(ask.sequence),
    };
    const hit = (rawBundle().resolved_structures ?? []).find(
      (r) =>
        (want.uniprot && idKey(r.uniprot) === want.uniprot) ||
        (want.gene && idKey(r.gene) === want.gene) ||
        (want.sequence && idKey(r.sequence) === want.sequence),
    );
    const modelUrl = hit ? objectUrl(hit.uri) : null;
    if (!hit || !modelUrl) {
      return jsonResponse(
        { detail: 'No structure for this protein was resolved when the bundle was built.' },
        404,
      );
    }
    return jsonResponse({
      url: modelUrl,
      source: 'cache',
      origin: hit.origin ?? null,
      upstream: null,
      accession: hit.accession ?? null,
      sequence: hit.model_sequence,
      format: 'pdb',
    });
  }
  return jsonResponse({ detail: `Not available in a read-only bundle: ${url}` }, 503);
}

// ---- dashboard shell -------------------------------------------------------

/** Stand-in workflow id for a bundle whose document has none. Every
 *  advanced_viz renderer gates its data fetch on a truthy `metadata.wf_id` and
 *  otherwise renders "missing data binding"; the id itself is inert offline
 *  (the shim's `fetchAdvancedVizData` keys on `dcId` alone).
 *
 *  Both producers now write a real workflow id — producer A the Mongo one,
 *  producer B its synthetic `synthetic_wf_id(workflow_tag)` — so this fill
 *  only ever fires for bundles built before that, which must keep rendering. */
const BUNDLE_WF_ID = 'static-bundle';

/** Cached so the document keeps one identity across App's re-fetches. */
let dashboardDoc: DashboardData | null = null;

interface DocComponent {
  component_type?: string;
  dc_id?: string | null;
  wf_id?: string | null;
}

/** True for an advanced_viz component that would render live but is missing
 *  the workflow id its renderer insists on. */
function needsWorkflowId(m: DocComponent): boolean {
  return (
    m.component_type === 'advanced_viz' &&
    !m.wf_id &&
    Boolean(m.dc_id) &&
    Boolean(dataRefFor(String(m.dc_id)))
  );
}

export async function fetchDashboard(_dashboardId: string): Promise<DashboardData> {
  if (dashboardDoc) return dashboardDoc;
  const doc = bundle().dashboard.doc as { stored_metadata?: DocComponent[] };
  const meta = doc.stored_metadata;
  dashboardDoc = (
    Array.isArray(meta) && meta.some(needsWorkflowId)
      ? {
          ...doc,
          stored_metadata: meta.map((m) => (needsWorkflowId(m) ? { ...m, wf_id: BUNDLE_WF_ID } : m)),
        }
      : doc
  ) as unknown as DashboardData;
  return dashboardDoc;
}

export async function fetchAllDashboards(): Promise<DashboardSummary[]> {
  // No sibling tabs in a bundle — the sidebar renders the single dashboard.
  return [];
}

/** Floating-map panel surface (`useMapPanel`), one request per page load.
 *
 *  Mirrors `/dashboards/floating_components/{id}`, including the part that
 *  makes the endpoint exist at all: it walks the whole TAB FAMILY, because a
 *  floating map is authored on one tab and rendered on every one. So this
 *  reads `bundledTabs()` — NOT `bundle().dashboard.doc`, which is only the tab
 *  on screen and would drop a map authored on a sibling. A single-tab bundle
 *  has no `tabs` array and is its own family.
 *
 *  Worth shimming even though the real function already resolves empty on a
 *  network failure instead of throwing: unshimmed it still ATTEMPTED the
 *  fetch, and a bundle's contract is zero requests, not zero fatal ones.
 *
 *  Component ids are uuids and the frozen section spans the family, so a
 *  sibling tab's map resolves its payload through `renderMap` unchanged —
 *  and producer A freezes every `map` component regardless of placement, so
 *  the payload is there. Never throws: the caller uses this result to prune
 *  filters hydrated from storage, and a rejection would leave a stale
 *  cross-tab selection applied with nothing left to prune it. */
export async function fetchFloatingComponents(
  dashboardId: string,
): Promise<FloatingComponentsResponse> {
  const raw = rawBundle();
  const tabs = bundledTabs();
  const family = tabs.length
    ? tabs.map((t) => ({ id: t.id, title: t.title, doc: t.doc }))
    : [{ id: raw.dashboard.id || dashboardId, title: raw.dashboard.title, doc: raw.dashboard.doc }];

  const components = [];
  for (const tab of family) {
    const meta =
      (tab.doc as { stored_metadata?: (DocComponent & { placement?: string })[] })
        .stored_metadata ?? [];
    for (const m of meta) {
      if (m.component_type === 'map' && m.placement === 'floating') {
        // `dashboard_id` is the OWNING tab, which is what MapRenderer fetches
        // against — not necessarily the tab being viewed.
        components.push({
          dashboard_id: tab.id,
          tab_title: tab.title,
          metadata: m as unknown as StoredMetadata,
        });
      }
    }
  }

  // Endpoint: `parent_dashboard_id or dashboard_id` — a main tab is its own
  // parent. The viewer keys panel state and cross-tab filter persistence on
  // this, so it must be the family id, not a placeholder. `bundledTabs()`
  // already sorts the main tab first.
  const entryDoc = raw.dashboard.doc as { parent_dashboard_id?: string | null };
  const parentId = tabs.length
    ? (tabs.find((t) => t.is_main_tab)?.id ?? tabs[0].id)
    : String(entryDoc.parent_dashboard_id || raw.dashboard.id || dashboardId);
  return { parent_dashboard_id: parentId, components };
}

// App's ingestion-banner effect is best-effort and swallows failures.
export const fetchProjectFromDashboard = refuse('static bundle: no project backend');

/** The project, from the summary producer A ships (`manifest.project`).
 *
 *  Its readers in a dashboard are the Settings drawer's About section (name,
 *  template, key run parameters, the project link that opens the bundle's
 *  project page) and the Run parameters dialog a text tile's `params:` link
 *  opens — both work offline once this answers. A bundle without a project
 *  (producer B, older exports) still rejects, which both readers already
 *  catch and render as "no project". */
export async function fetchProject(
  _projectId: string,
  _options: { skipEnrichment?: boolean } = {},
): Promise<{ project: ProjectListEntry; delta_locations: Record<string, string> }> {
  const manifest = rawBundle();
  const project = manifest.project;
  if (!project) throw new Error('static bundle: no project backend');
  return {
    project: projectAsApiProject(project, manifest) as unknown as ProjectListEntry,
    delta_locations: {},
  };
}

export const fetchIngestionHealth = refuse('static bundle: no ingestion backend');

// ---- the project page (the live ProjectDetailApp, mounted by ProjectPage) ---

/** Ingestion reports live on the server. Their readers on the project page
 *  (the header's run names, a derived collection's lineage) keep the facts
 *  the project document gives them on a rejection. */
export const fetchIngestionReport = refuse('static bundle: no ingestion reports');

/** The links section and the collection viewer's Links: the summary's links,
 *  without their value mappings (never shipped). */
export async function listProjectLinks(_projectId: string): Promise<DCLink[]> {
  return (rawBundle().project?.links ?? []).map(linkAsApiLink) as unknown as DCLink[];
}

/** Resolvers only matter to the link editor, which a bundle never opens. */
export async function listLinkResolvers(_projectId: string): Promise<ResolverInfo[]> {
  return [];
}

/** A link's resolved mapping is computed on the server from its value
 *  mappings, which a bundle does not carry. */
export const fetchLinkMappingPreview = refuse(`Link mappings are ${READ_ONLY}.`);

/** The links section's joins table: the summary's join facts, without the
 *  ids, row counts and dashboards a bundle does not carry (their columns
 *  read "—"). */
export async function listProjectJoins(_projectId: string): Promise<ProjectJoinsResponse> {
  const joins = rawBundle().project?.joins ?? [];
  return {
    joins: joins.map(
      (j): ProjectJoinEntry => ({
        name: j.name ?? '',
        left_dc: j.left_dc,
        right_dc: j.right_dc,
        on_columns: j.on_columns,
        how: (j.how ?? 'left') as ProjectJoinEntry['how'],
        description: j.description ?? null,
        left_dc_id: null,
        right_dc_id: null,
        left_tag: j.left_dc,
        right_tag: j.right_dc,
        result_dc_id: null,
        result_tag: null,
        result_dc_tag: null,
        row_count: null,
        column_count: null,
        executed_at: null,
        last_error: null,
        last_checked_at: null,
      }),
    ),
    can_edit: false,
  };
}

// The joins' write paths: the server computes and stores the joined table.
// The create modal is not offered in a bundle (`useIsStaticBundle`); these
// refuse all the same, without a request.
export const previewProjectJoin = refuse(`Editing the project is ${READ_ONLY}.`);
export const createProjectJoin = refuse(`Editing the project is ${READ_ONLY}.`);
export const deleteProjectJoin = refuse(`Editing the project is ${READ_ONLY}.`);

/** A MultiQC collection's reports and samples are read from object storage;
 *  the viewer shows the collection's facts instead in a bundle. */
export const fetchMultiQCByDataCollection = refuse(`MultiQC reports are ${READ_ONLY}.`);
/** A bundle ships each MultiQC figure at its stored dataset only, so there
 *  is no other dataset to switch to: the view menu offers none. */
export const fetchMultiQCBuilderOptionsShared = refuse(
  `Other MultiQC datasets are ${READ_ONLY}.`,
);

// The project page's write paths. Their controls are not offered in a bundle
// (`useIsStaticBundle`); these refuse all the same, without a request.
export const renameDataCollection = refuse(`Editing the project is ${READ_ONLY}.`);
export const deleteDataCollection = refuse(`Editing the project is ${READ_ONLY}.`);
export const updateProjectLink = refuse(`Editing the project is ${READ_ONLY}.`);
export const deleteProjectLink = refuse(`Editing the project is ${READ_ONLY}.`);
export const setTableEditLock = refuse(`Table editing is ${READ_ONLY}.`);
export const restoreTableVersion = refuse(`Data history is ${READ_ONLY}.`);

/** The "Recommended advanced charts" pills score the collection's schema on
 *  the server: offline, no pills rather than a guess. */
export async function fetchVizSuggestions(dcId: string): Promise<VizSuggestionsResponse> {
  return { data_collection_id: dcId, schema: {}, viz_kinds: [] };
}

/** The project's dashboards: this bundle's tab family, each a link the
 *  bundle's navigation answers in place. */
export async function listDashboards(): Promise<DashboardListEntry[]> {
  return bundleDashboards(rawBundle()) as unknown as DashboardListEntry[];
}

/** A collection's first rows: read from its bundled Parquet through the same
 *  engine the dashboard uses. A collection the file does not carry is refused
 *  with what to say (the project page shows "not included" before asking). */
export async function fetchDataCollectionPreview(
  dcId: string,
  limit = 100,
  _filters: InteractiveFilter[] = [],
  version?: number | null,
): Promise<PreviewResult> {
  if (version != null) throw new Error(`Past versions are ${READ_ONLY}.`);
  if (!dataRefFor(dcId)) throw new Error('This data collection is not included in this file.');
  return { ...(await previewLive(dcId, limit)), filter_applied: false, version: null };
}

// ---- "changes since" (notifications bell, component diff) ------------------
// A bundle is one export: there is no later ingestion to announce and no
// reader state to persist. The bell is hidden in a bundle; these answer if a
// caller reaches them anyway, without a request.

export async function fetchChangesInbox() {
  return { items: [], server_held: false, followed_project_ids: [] as string[] };
}

export async function markProjectSeen(_projectId: string) {
  return { persisted: false };
}

export async function saveChangesPrefs<M>(markMode: M) {
  return { persisted: false, mark_mode: markMode };
}

export async function fetchChangesPrefs() {
  return {
    mark_mode: 'sticky' as const,
    default_mark_mode: 'sticky' as const,
    server_held: false,
  };
}

export async function markDashboardSeen(_dashboardId: string, _componentKeys?: string[]) {
  return { persisted: false };
}

export async function recordDashboardVisit(_dashboardId: string) {
  return { persisted: false };
}

export async function recordProjectVisit(_projectId: string) {
  return { persisted: false };
}

export async function fetchProjectTimeline() {
  return { events: [], next_before: null };
}

export const fetchDashboardChanges = refuse('static bundle: no change history to compare against');

export const fetchProjectChanges = refuse('static bundle: no change history to compare against');

export const fetchComponentDiff = refuse('static bundle: no change history to compare against');

export const saveDashboardNotes = refuse('static bundle: read-only — notes cannot be saved');

// ---- frozen render-path lookups (keyed by component index) -----------------

/** dc_id of a figure component, from the dashboard document. */
/** Family-wide (active tab first): a highlight draws another tab's figure,
 *  and a persistent section its owner tab's, under that component's id. */
function figureMetaFor(componentId: string): Record<string, unknown> | undefined {
  return familyMetadata().find(
    (c) => c.component_type === 'figure' && String(c.index ?? '') === componentId,
  ) as Record<string, unknown> | undefined;
}

function figureDcIdFor(componentId: string): string {
  return String(figureMetaFor(componentId)?.dc_id ?? '');
}

export async function renderFigure(
  dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[] = [],
  theme: 'light' | 'dark' = 'light',
  _fullLoad = false,
  _signal?: AbortSignal,
  options?: RenderFigureOptions,
): Promise<FigureResponse> {
  // A figure tile can draw on a map too (`px.scatter_map` in a code figure):
  // its basemap gets the same offline fallback as a map tile's, or the style
  // fetch fails offline and Plotly throws `Map error.` (`./mapBasemap.ts`).
  const figure = await renderFigureUnmapped(dashboardId, componentId, filters, theme, options);
  return withReachableBasemap(figure, theme, { retheme: false });
}

async function renderFigureUnmapped(
  _dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[],
  theme: 'light' | 'dark',
  options?: RenderFigureOptions,
): Promise<FigureResponse> {
  // Live path (phase 5b): a figure with a binding table refills from the
  // bundled Parquet under the current filter state — the RFC §4
  // bind-and-refill runtime. Gating is by BINDING PRESENCE, never by the
  // component's mode field: the producer only emits bindings[cid] for
  // figures it could bind (ui-mode, or — phase 6 — code-mode with a
  // transpiled prologue), so a code-mode figure with both bindings[cid] and
  // a non-empty prologues[cid] takes the live path below, while a figure
  // with a prologue but NO binding falls through to frozen and never
  // renders live. Figures without a prologue keep the ui-mode refill
  // unchanged. The theme template swap is shared with the frozen path
  // (themedFrozenFigure only replaces layout.template, exactly like the
  // live server re-templating on a color-scheme flip).
  const binding = bundle().bindings?.[componentId];
  if (binding) {
    const dcId = figureDcIdFor(componentId);
    if (dcId && dataRefFor(dcId)) {
      // A genome region / residue pick reaches a figure only when its
      // encodings name a region column, or when it opts in
      // (`scope_region_filters(…, "figure", component)`, before links).
      filters = scopeRegionFilters(filters, 'figure', figureMetaFor(componentId));
      const prologue = bundle().prologues?.[componentId];
      try {
        // Selection groups / colour-by / split: a ui-mode figure only. The
        // server never rewrites a code figure's kwargs (it colours one only
        // when its own code spreads the group kwargs), and a replayed one
        // draws from a derived frame its groups' columns may not be in.
        const hasPrologue = prologue !== undefined && prologue.length > 0;
        const grouped =
          hasPrologue || figureMetaFor(componentId)?.mode === 'code'
            ? null
            : await groupingRequestFor(dcId, options);
        const live = hasPrologue
          ? // Phase 6: replay the transpiled prologue over the mask-selected
            // base rows, then refill from the derived frame. displayed/total
            // count DERIVED rows (post-reshape) — what the figure plots.
            await renderPrologueFigureLive(binding, prologue, dcId, filters)
          : await renderFigureLive(binding, dcId, filters, grouped?.request);
        const outcome: GroupingOutcome | undefined = hasPrologue
          ? undefined
          : (live as { grouping?: GroupingOutcome }).grouping;
        return themedFrozenFigure(
          {
            figure: live.figure,
            metadata: {
              filter_applied: live.filterApplied,
              was_sampled: binding.sampled,
              displayed_data_count: live.displayed,
              total_data_count: live.total,
              full_data_loaded: !binding.sampled,
              // What the server reports for the override: whether it drew the
              // figure coloured, and how each group reached this collection.
              group_colored: outcome?.groupColored ?? false,
              column_colored: outcome?.columnColored ?? null,
              ...(grouped?.status ? { group_status: grouped.status } : {}),
            },
          },
          theme,
        );
      } catch (e) {
        // Structural degradation (RFC §4): a refill (or prologue replay)
        // that cannot complete falls back to the frozen snapshot rather than
        // rendering wrong data. Prologue figures ship WITHOUT a frozen
        // payload — for those, frozenPayload() below throws its readable
        // "no frozen figure payload" error, which the FigureRenderer
        // surfaces as the component's error state (same behavior as any
        // frozen-payload miss today).
        console.error(
          `static bundle: live figure refill failed for "${componentId}" — serving frozen payload`,
          e,
        );
      }
    }
  }
  // Python-live (RFC §13.6): a code figure the transpiler could not bind
  // re-runs its code in the server's sandbox inside Pyodide, over the rows
  // the current filters select. Its frozen payload stays the fallback: no
  // runtime, a failed boot, or a frame above the tile's row limit.
  const pyJob = pythonJob(componentId);
  if (pyJob && pyJob.job === 'code_figure') {
    const dcId = figureDcIdFor(componentId) ?? pyJob.dc_id;
    try {
      const { result } = await runPythonJob<FigureResponse>(
        { ...pyJob, dc_id: dcId },
        {},
        scopeRegionFilters(filters, 'figure', figureMetaFor(componentId)),
      );
      return themedFrozenFigure(result, theme);
    } catch (e) {
      if (!(e instanceof TooManyRowsError)) {
        const message = e instanceof Error ? e.message : String(e);
        // The server shows a code error as the figure; do the same rather
        // than passing the export-time snapshot off as this filter state.
        if (!/Python runtime|bundle/i.test(message)) {
          return themedFrozenFigure(codeErrorFigure(message), theme);
        }
      }
      console.error(`static bundle: Python figure failed for "${componentId}"`, e);
    }
  }
  // FigureRenderer re-requests on every color-scheme flip (the live path
  // sends `theme` to the server, which re-templates the figure). Offline
  // equivalent: swap the frozen figure's layout.template with the matching
  // client-side mantine template so frozen figures follow the theme too.
  return themedFrozenFigure(frozenPayload<FigureResponse>(componentId, 'figure'), theme);
}

/**
 * The grouping a render request asks of a figure on `dcId`, as the refill
 * takes it. Groups win over a column override, as on the server; each group
 * is first pointed at a column of this collection (or dropped), through the
 * bundled links (`resolve_group_defs_for_dc`), and `status` says which
 * happened to each, as the response's `group_status`.
 */
async function groupingRequestFor(
  dcId: string,
  options: RenderFigureOptions | undefined,
): Promise<{
  request: GroupingRequest;
  status?: ResolvedGroupsResult['status'];
} | null> {
  if (!options) return null;
  if (options.colorByGroup && options.groups && options.groups.length > 0) {
    const resolved = await resolvedGroupsLive(dcId, options.groups);
    return {
      request: {
        groups: resolved.groups,
        colorByGroup: true,
        display: options.display,
        showOther: options.showOther,
      },
      status: resolved.status,
    };
  }
  if (options.colorByColumn) {
    return { request: { colorByColumn: options.colorByColumn, display: options.display } };
  }
  return null;
}

/** The server's code-error figure, in its words (create_error_figure). */
function codeErrorFigure(message: string): FigureResponse {
  return {
    figure: {
      data: [],
      layout: {
        xaxis: { visible: false },
        yaxis: { visible: false },
        annotations: [
          {
            text: `Code execution error: ${message}`,
            showarrow: false,
            xref: 'paper',
            yref: 'paper',
            x: 0.5,
            y: 0.5,
          },
        ],
      },
    },
    metadata: {},
  } as unknown as FigureResponse;
}

/** A frozen map (producers keep the dashboard's own `map_style`): re-templated
 *  for the reader's theme like every frozen figure, its basemap swapped by the
 *  same light/dark rule `render_map` applies live, and replaced by a blank
 *  background when the tile host cannot be reached, so an offline reader still
 *  gets the markers (`./mapBasemap.ts`). */
export async function renderMap(
  _dashboardId: string,
  componentId: string,
  _filters: InteractiveFilter[] = [],
  theme: 'light' | 'dark' = 'light',
) {
  const payload = themedFrozenFigure(frozenPayload<FigureResponse>(componentId, 'map'), theme);
  return (await withReachableBasemap(payload, theme)) as never;
}

/** The "show data" popover behind every map (`MapDataButton`, rendered by both
 *  ComponentRenderer and the floating panel). Fires on user click, so it never
 *  showed up in a page-load network trace — but it is a live POST all the same.
 *
 *  Rejects rather than serving an approximation: a map is a FROZEN-tier
 *  component, so its DC is only in the bundle when some *other* live component
 *  happens to share it, and the endpoint's own column order + truncation rules
 *  are not reproduced here. `MapDataButton` catches and renders `err.message`
 *  inside the popover, so this text is what the user reads. */
export async function fetchMapData(
  _dashboardId: string,
  _componentId: string,
  _filters: InteractiveFilter[],
  _signal?: AbortSignal,
) {
  throw new Error('static bundle: the map data table is not exported');
}

/** The table component's document entry (its dc_id and column formatting). */
function tableMetaFor(componentId: string): Record<string, unknown> | undefined {
  return familyMetadata().find(
    (c) => c.component_type === 'table' && String(c.index ?? '') === componentId,
  );
}

/** dc_id of a table component, from the dashboard document. */
function tableDcIdFor(componentId: string): string {
  return String(tableMetaFor(componentId)?.dc_id ?? '');
}

export async function renderTable(
  _dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[] = [],
  start = 0,
  limit = 100,
  sortBy?: string | null,
  sortDir: 'asc' | 'desc' = 'desc',
  // Positions of the live signature (abort signal, time-travel pins): a
  // bundle has neither, but the Distribution request follows them.
  _signal?: AbortSignal,
  _dataVersions?: Record<string, unknown>,
  distribution?: { columns?: string[]; extra?: string[] },
) {
  // Live path (phase 3): a table whose data collection ships in the bundle
  // recomputes every page offline — filter, then sort, then slice — through
  // the shared sortSlice kernel, mirroring the server's
  // render_table_endpoint contract exactly (single sort key, sort_dir
  // default desc, limit clamped 1..500, total = filtered count).
  const meta = tableMetaFor(componentId);
  const dcId = String(meta?.dc_id ?? '');
  // Column formatting (bars, colour scale, summary row): the tile's own keys,
  // answered as `column_stats` / `summary` over the filtered rows.
  const format = {
    columns_format: meta?.columns_format as TableFormatSpec['columns_format'],
    summary_row: meta?.summary_row as TableFormatSpec['summary_row'],
  };
  // Echoed like the server's `format`: the bundle's document already holds the
  // exported state's definition (a pinned export ships the version's), so the
  // grid draws from the same spec the numbers were computed from. Non-empty
  // keys only, and always present (`{}` for a plain table), as the server does.
  const echoed = Object.fromEntries(
    (['columns_format', 'format_rules', 'summary_row'] as const)
      .map((k) => [k, meta?.[k]] as const)
      .filter(([, v]) => v && Object.keys(v as object).length > 0),
  );
  const echo = { format: echoed as TableFormatSpec };
  if (dcId && dataRefFor(dcId)) {
    try {
      return {
        ...(await renderTableLive(dcId, filters, start, limit, sortBy, sortDir, format, distribution)),
        ...echo,
      };
    } catch (e) {
      // Structural degradation (RFC §4): a live page that cannot be computed
      // falls back to the frozen snapshot rather than rendering wrong data.
      console.error(
        `static bundle: live table failed for "${componentId}" — serving frozen payload`,
        e,
      );
    }
  }
  const t = frozenPayload<{
    columns: { field: string; headerName: string; type: string }[];
    rows: Record<string, unknown>[];
    total: number;
  }>(componentId, 'table');
  // A frozen payload is the unfiltered table: its numbers can be taken from
  // the rows only when it holds all of them, and only when no filter applies
  // (a filtered view would show the whole table's range and totals).
  const frozenNumbers =
    t.rows.length === t.total && filters.length === 0
      ? tableFormatNumbers(
          Object.fromEntries(t.columns.map((c) => [c.field, t.rows.map((r) => r[c.field])])),
          null,
          Object.fromEntries(
            t.columns.map((c) => [c.field, c.type === 'numericColumn' ? 'Float64' : 'String']),
          ),
          format,
        )
      : {};
  // Same condition for the Distribution view: a frozen snapshot that holds
  // every row, unfiltered, can be sampled; otherwise the view stays empty.
  const frozenDistribution =
    distribution && t.rows.length === t.total && filters.length === 0
      ? distributionSample(
          Object.fromEntries(t.columns.map((c) => [c.field, t.rows.map((r) => r[c.field])])),
          null,
          Object.fromEntries(
            t.columns.map((c) => [c.field, c.type === 'numericColumn' ? 'Float64' : 'String']),
          ),
          distribution,
        )
      : undefined;
  return {
    ...frozenNumbers,
    ...(frozenDistribution ? { distribution: frozenDistribution } : {}),
    ...echo,
    columns: t.columns,
    rows: t.rows.slice(start, start + limit),
    total: t.total,
    sort_by: null,
    sort_dir: 'desc' as const,
  };
}

/** A gallery's export-time snapshot: its rows, each image a thumbnail the
 *  producer shipped (`inline:obj_…`), served here as a `blob:` URL — the
 *  renderer uses an absolute URL as is. */
export async function fetchImagePaths(_dashboardId: string, componentId: string) {
  const p = frozenPayload<{ rows?: Record<string, unknown>[]; image_column?: string; paths?: unknown[] }>(
    componentId,
    'image',
  );
  const col = p.image_column ?? '';
  const asUrl = (v: unknown) =>
    typeof v === 'string' && v.startsWith('inline:') ? (objectUrl(v) ?? v) : v;
  return {
    ...p,
    rows: (p.rows ?? []).map((r) => ({ ...r, [col]: asUrl(r[col]) })),
    paths: (p.paths ?? []).map(asUrl),
  } as never;
}

/** A bundle's gallery ships its thumbnails as `inline:` blobs, so nothing here
 *  reads serve/image and no signature is needed: the exchange answers empty
 *  and the renderers keep their (already loadable) URLs. */
export async function signServeImageUrls(_s3Paths: string[]): Promise<Record<string, string>> {
  return {};
}

/** Same for brand logos: offline, a relative `/dashboards/logo/...` URL cannot
 *  load either way, and the signature exchange has no API to talk to. */
export async function signDashboardLogoUrls(_dashboardIds: string[]): Promise<Record<string, string>> {
  return {};
}

export async function fetchJBrowseSession(_dashboardId: string, componentId: string) {
  return frozenPayload(componentId, 'jbrowse') as never;
}

/** The genome browser's region navigator and density strip read the
 *  `locus_from` regions from the server, ranked and paged under the live
 *  filters. Not reproduced offline yet: the navigator and the strip stay
 *  empty, the browser itself draws from the bundled files. */
export async function fetchJBrowseCalls(): Promise<JBrowseCallsResponse> {
  return { total: 0, rows: [] };
}

export async function fetchJBrowseCallDensity(): Promise<JBrowseCallDensity> {
  return { bin_size: 0, max: 0, tracks: [], truncated: 0 };
}

/** Gene names resolve through UCSC's search, a network service: offline the
 *  locus box takes coordinates and the bundled tracks' feature names only. */
export async function searchJBrowseGenes(): Promise<JBrowseGeneHit[]> {
  return [];
}

/** Live path: `render_multiqc` never recomputed anything at request time — it
 *  fetched a figure keyed on inputs frozen into `stored_metadata` (s3 locations,
 *  module, plot, dataset, theme), then ran the pure `patch_multiqc_figures` over
 *  it (patching.py:59). Both halves are in the bundle, so the shipped payload is
 *  re-sliced under the current filters instead of being served verbatim.
 *  Degrades to the unpatched figure on any resolution failure — never an error
 *  tile. */
export async function renderMultiQC(
  _dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[] = [],
  theme: 'light' | 'dark' = 'light',
) {
  return (await renderMultiQCStatic(componentId, filters, theme)) as never;
}

export async function renderMultiQCGeneralStats(
  _dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[] = [],
) {
  return (await renderMultiQCGeneralStatsStatic(componentId, filters)) as never;
}

// ---- cards (App calls bulkComputeCards once, data flows down as props) -----

export async function bulkComputeCards(
  _dashboardId: string,
  filters: InteractiveFilter[],
  componentIds?: string[],
) {
  // Live-tier cards (phase 1: bundles with data_refs) compute through the
  // query engine with the current filter state; frozen card payloads (phase-0
  // bundles, or frozen-tier cards in mixed bundles) merge in unchanged.
  const live = await computeCardsLive(filters, componentIds).catch((e) => {
    console.error('static bundle: live card computation failed', e);
    return {
      values: {} as Record<string, unknown>,
      secondary_values: {} as Record<string, Record<string, unknown>>,
      aggregations: {} as Record<string, string[]>,
      filter_applied: false,
      filter_count: 0,
    };
  });
  const values: Record<string, unknown> = {};
  const secondary_values: Record<string, Record<string, unknown>> = {};
  const aggregations: Record<string, string[]> = {};
  for (const [, entry] of Object.entries(bundle().frozen)) {
    if (entry.kind !== 'card') continue;
    const p = entry.payload as {
      values?: Record<string, unknown>;
      secondary_values?: Record<string, Record<string, unknown>>;
      aggregations?: Record<string, string[]>;
    };
    Object.assign(values, p.values ?? {});
    Object.assign(secondary_values, p.secondary_values ?? {});
    Object.assign(aggregations, p.aggregations ?? {});
  }
  if (componentIds) {
    for (const key of Object.keys(values)) {
      if (!componentIds.includes(key)) delete values[key];
    }
  }
  // Live results win over any frozen snapshot of the same component — the
  // secondary map WHOLE: a live card's frozen breakdown/histogram strip is the
  // export-time snapshot, which must not survive under live hero numbers.
  Object.assign(values, live.values);
  for (const [idx, sec] of Object.entries(live.secondary_values)) secondary_values[idx] = sec;
  Object.assign(aggregations, live.aggregations);
  return {
    values,
    secondary_values,
    aggregations,
    filter_applied: live.filter_applied,
    filter_count: live.filter_count,
  };
}

// ---- interactive (requests carry dc_id + column, not a component id) -------

interface InteractiveFrozen {
  unique?: string[];
  range?: { min: number | null; max: number | null };
  specs?: Record<string, unknown>;
}

function interactiveFrozen(dcId: string, columnName?: string, kind = 'interactive'): InteractiveFrozen {
  const index = interactiveIndexFor(dcId, columnName);
  if (!index) {
    throw new Error(
      `static bundle: no interactive component for dc "${dcId}"${columnName ? ` column "${columnName}"` : ''}`,
    );
  }
  return frozenPayload<InteractiveFrozen>(index, kind);
}

export async function fetchUniqueValues(
  dcId: string,
  columnName: string,
  filterExpr?: string | null,
  orderBy?: string | null,
  // A bundle holds the whole list: the server's cap does not apply.
  limit?: number,
): Promise<string[]> {
  return (await fetchUniqueValuePage(dcId, columnName, { filterExpr, orderBy, limit })).values;
}

/** `fetchUniqueValuePage`. Live data follows the server's contract (search,
 *  limit, `truncated`); a frozen bundle holds the whole list, so it is never
 *  cut and a search narrows it here. */
export async function fetchUniqueValuePage(
  dcId: string,
  columnName: string,
  query: {
    filterExpr?: string | null;
    orderBy?: string | null;
    limit?: number;
    search?: string | null;
  } = {},
): Promise<{ values: string[]; truncated: boolean }> {
  // The component's own scope (`filter_expr`, through its `__fe__` companion)
  // and the `order_by` companion column, as `/deltatables/unique_values`.
  if (dataRefFor(dcId)) return uniqueValuePageLive(dcId, columnName, query);
  const values = interactiveFrozen(dcId, columnName, 'unique-values').unique ?? [];
  const q = query.search?.trim().toLowerCase();
  return { values: q ? values.filter((v) => v.toLowerCase().includes(q)) : values, truncated: false };
}

/** `fetchUniqueValuePage` at a data version: a bundle carries no pins. */
export async function fetchUniqueValuePageAt(
  _dashboardId: string,
  dcId: string,
  columnName: string,
  _pins: unknown,
  query: { filterExpr?: string | null; orderBy?: string | null; search?: string | null } = {},
): Promise<{ values: string[]; truncated: boolean }> {
  return fetchUniqueValuePage(dcId, columnName, query);
}

/** The time-travel variant (`POST /filter_options`): a bundle is one point in
 *  time and carries no pins, so it is the plain option list. */
export async function fetchUniqueValuesAt(
  _dashboardId: string,
  dcId: string,
  columnName: string,
  _pins: unknown,
  filterExpr?: string | null,
  orderBy?: string | null,
): Promise<string[]> {
  return fetchUniqueValues(dcId, columnName, filterExpr, orderBy);
}

export async function fetchColumnRangeAt(
  _dashboardId: string,
  dcId: string,
  columnName: string,
  _pins: unknown,
) {
  return fetchColumnRange(dcId, columnName);
}

export async function fetchColumnRange(dcId: string, columnName: string) {
  if (dataRefFor(dcId)) return columnRangeLive(dcId, columnName);
  return interactiveFrozen(dcId, columnName, 'column-range').range ?? { min: null, max: null };
}

export async function fetchSpecs(dcId: string): Promise<Record<string, unknown>> {
  if (dataRefFor(dcId)) return specsLive(dcId);
  return interactiveFrozen(dcId, undefined, 'specs').specs ?? {};
}

/** `availableValues`' multiqc branch — the asymmetric sibling of
 *  `fetchUniqueValues` above. Same provider, same effect, but a multiqc DC
 *  exposes its sample list only through this per-project endpoint, and the
 *  bundle carries no sample-mapping table. Fires when a bundle pairs a multiqc
 *  DC with an interactive filter over a sample-like column; `availableValues`
 *  runs both branches under `Promise.allSettled` and drops the rejection, so
 *  the filter falls back to the values it can resolve. */
export async function fetchMultiQCSampleMappings(
  _projectId: string,
  _dcId: string,
): Promise<Record<string, string[]>> {
  throw new Error('static bundle: multiqc sample mappings are not exported');
}

// ---- advanced viz (requests carry dc_id) -----------------------------------

interface AdvancedVizMeta {
  index?: string;
  component_type?: string;
  viz_kind?: string;
  dc_id?: string | null;
  config?: {
    viz_kind?: string;
    tree_dc_id?: string | null;
    metadata_dc_id?: string | null;
  } | null;
}

/**
 * Component index whose frozen payload answers a request for `dcId`.
 *
 * TWO id namespaces reach this lookup. Most advanced_viz tiles are found by
 * their own `dc_id`, but a phylogenetic tile reads two collections —
 * `PhylogeneticRenderer` pulls the tree from `config.tree_dc_id` and the tip
 * metadata from `config.metadata_dc_id` — and both of those lookups must land
 * on the one component whose frozen payload carries the merged answer.
 *
 * The two namespaces can collide: nothing stops another advanced_viz from
 * owning the very DC a phylogenetic tile names as its metadata source, and a
 * single first-match over the array then hands whichever component happens to
 * come first the other's payload — silently, because no caller checks. So the
 * search is ordered instead. `vizKind` is the caller's own kind (every caller
 * knows it: the request carries it, and the newick fetch is phylogenetic by
 * construction) and settles the collision; within one kind, owning the DC
 * outranks merely referencing it in config. The last two passes ignore the kind
 * so a manifest whose components predate `viz_kind` still resolves.
 */
function advancedVizIndexFor(dcId: string, vizKind?: string): string {
  const components = (familyMetadata() as AdvancedVizMeta[]).filter(
    (c) => c.component_type === 'advanced_viz',
  );
  const owns = (c: AdvancedVizMeta) => String(c.dc_id ?? '') === dcId;
  const refers = (c: AdvancedVizMeta) => {
    const cfg = c.config ?? {};
    return String(cfg.tree_dc_id ?? '') === dcId || String(cfg.metadata_dc_id ?? '') === dcId;
  };
  // Kind lives top-level or inside the config blob, depending on how the
  // component was authored (mirrors `advanced_viz_kind` in serverless/pruning.py).
  const sameKind = (c: AdvancedVizMeta) =>
    Boolean(vizKind) && (c.viz_kind ?? c.config?.viz_kind) === vizKind;

  const meta =
    components.find((c) => sameKind(c) && owns(c)) ??
    components.find((c) => sameKind(c) && refers(c)) ??
    components.find(owns) ??
    components.find(refers);
  if (!meta?.index) {
    throw new Error(`static bundle: no advanced_viz component for dc "${dcId}"`);
  }
  return meta.index;
}

export async function fetchAdvancedVizData(
  req: AdvancedVizDataRequest,
  _signal?: AbortSignal,
): Promise<AdvancedVizDataResponse> {
  // Live path (phase 4): a data-path advanced_viz kind whose DC ships in the
  // bundle recomputes `/advanced_viz/data` offline — mask, project, reduce by
  // the kind's sampling policy — so intra-viz controls and the global filters
  // both move real data instead of a snapshot. Routing is by DATA_REF
  // presence, matching the producers' own live gate: they bundle the DC (and
  // emit no frozen payload) exactly for these components. Everything else —
  // phylogenetic, whose source is a tree rather than a frame, and every
  // pre-phase-4 bundle — keeps the frozen payload.
  if (dataRefFor(req.dcId)) {
    // Deliberately NOT wrapped in a try/catch: a live component has no frozen
    // payload to fall back to, so swallowing the error would only turn a
    // readable message into an empty chart. Every advanced_viz renderer has
    // its own error state and shows what the throw said.
    //
    // `signal` is ignored: the work is local and synchronous once the table is
    // open, so there is no in-flight request to abort — the renderers' own
    // `cancelled` flags already discard a superseded result.
    return fetchAdvancedVizDataLive(req);
  }
  return frozenPayload<AdvancedVizDataResponse>(
    advancedVizIndexFor(req.dcId, req.vizKind),
    'advanced-viz-data',
  );
}

/** The DC's polars schema, straight off the DataRef the producer wrote —
 *  dtype strings pass through unchanged (they were serialised from the same
 *  `pl.DataFrame.schema` this endpoint reads server-side), companions
 *  excluded. Renderers treat this as best-effort decoration (annotation
 *  pickers, hover extras) and catch failures, but a bundled DC can answer it
 *  exactly, and the real implementation would network-fail offline. */
export async function fetchPolarsSchema(dcId: string): Promise<Record<string, string>> {
  const ref = dataRefFor(dcId);
  if (!ref) throw new Error(`static bundle: no data_ref for dc "${dcId}"`);
  return Object.fromEntries(userColumns(ref).map((c) => [c.name, c.dtype]));
}

export async function fetchPhylogenyNewick(dcId: string): Promise<string> {
  const p = frozenPayload<{ newick?: string }>(
    advancedVizIndexFor(dcId, 'phylogenetic'),
    'newick',
  );
  return p.newick ?? '';
}

// Celery dispatch/poll kinds: the compute has no in-browser equivalent, so the
// result is frozen at export time — dispatch returns a finished job
// immediately and poll echoes it (catalog-preview precedent). `coverage_track`
// (phase 8), `sankey` and `contact_map` left this family: their computes are
// replayed live over the bundled Parquet, see the overrides below.
function finishedJob(dcId: string, vizKind?: string) {
  // The kind disambiguates a DC several advanced_viz tiles read (a frozen
  // UMAP over the same table as a live sunburst).
  const p = frozenPayload<{ result?: unknown }>(advancedVizIndexFor(dcId, vizKind), 'compute');
  return { job_id: dcId, status: 'done' as const, result: p.result, from_cache: true };
}
/** A Celery-shaped job answered by the Python runtime, or `null` to fall back
 *  to the frozen echo (no runtime, too many rows). A refusal the server would
 *  also give is a failed job with its message. */
async function pythonComputeJob(
  dcId: string,
  kind: 'group_compare' | 'embedding',
  payload: { filter_metadata?: InteractiveFilter[] },
): Promise<unknown | null> {
  const hit = pythonJobFor(dcId, kind);
  if (!hit) return null;
  try {
    const { result } = await runPythonJob(hit[1], payload, payload.filter_metadata ?? []);
    return { job_id: dcId, status: 'done' as const, result, from_cache: false };
  } catch (e) {
    if (e instanceof TooManyRowsError) return null;
    const message = e instanceof Error ? e.message : String(e);
    if (/Python runtime|bundle/i.test(message)) {
      console.error(`static bundle: Python ${kind} failed`, e);
      return null;
    }
    return { job_id: dcId, status: 'failed' as const, error: message };
  }
}

/** A computed embedding without the Python runtime (UMAP always: umap-learn
 *  needs numba, which has no WebAssembly build). The export-time coordinates
 *  stay; the points whose sample the current filters exclude are dropped, so
 *  the tile follows the filters without pretending to recompute the layout. */
async function filteredFrozenEmbedding(p: {
  dc_id: string;
  feature_id_col?: string;
  filter_metadata?: InteractiveFilter[];
}) {
  const job = finishedJob(p.dc_id, 'embedding');
  const result = job.result as Record<string, unknown> | undefined;
  const ids = result?.sample_ids;
  const idCol = p.feature_id_col || 'sample_id';
  const ref = dataRefFor(p.dc_id);
  if (!Array.isArray(ids) || !ref || !(p.filter_metadata ?? []).length) return job;
  if (!userColumns(ref).some((c) => c.name === idCol)) return job;
  const keep = await keptValues(p.dc_id, idCol, p.filter_metadata ?? []);
  if (keep === null) return job;
  const n = ids.length;
  const rows = ids.map((v, i) => (keep.has(String(v)) ? i : -1)).filter((i) => i >= 0);
  const pick = (obj: Record<string, unknown>): Record<string, unknown> => {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(obj)) {
      if (Array.isArray(v) && v.length === n) out[k] = rows.map((i) => v[i]);
      else if (k === 'extras' && v && typeof v === 'object') out[k] = pick(v as Record<string, unknown>);
      else out[k] = v;
    }
    return out;
  };
  return { ...job, result: pick(result ?? {}) };
}

export async function dispatchComputeEmbedding(p: {
  dc_id: string;
  feature_id_col?: string;
  filter_metadata?: InteractiveFilter[];
}) {
  const live = await pythonComputeJob(p.dc_id, 'embedding', p);
  if (live) return live as never;
  return (await filteredFrozenEmbedding(p)) as never;
}
export async function pollComputeEmbedding(jobId: string) {
  return finishedJob(jobId, 'embedding') as never;
}
export async function dispatchComplexHeatmap(p: { dc_id: string }) {
  return finishedJob(p.dc_id, 'complex_heatmap') as never;
}
export async function pollComplexHeatmap(jobId: string) {
  return finishedJob(jobId, 'complex_heatmap') as never;
}
export async function dispatchUpset(p: { dc_id: string }) {
  return finishedJob(p.dc_id, 'upset_plot') as never;
}
export async function pollUpset(jobId: string) {
  return finishedJob(jobId, 'upset_plot') as never;
}
/** Live path (phase 8): `coverage_track` dispatches to Celery on a server, but
 *  its task is a projection + two whitelist masks + a sort + a
 *  per-(chromosome, sample) rolling mean, all of which commute with the
 *  dashboard filters — so the browser recomputes it from the bundled Parquet
 *  and the tile responds to filters instead of freezing. Gated on DATA_REF
 *  presence like every other live path; a bundle built before phase 8 still
 *  carries the frozen `compute` payload and takes the echo below.
 *
 *  The compute resolves inside the dispatch, so the renderer's `status ===
 *  'done'` branch accepts it and `pollCoverageTrack` is never reached for a
 *  live component. Not wrapped in a try/catch, for the same reason
 *  `fetchAdvancedVizData` is not: there is no frozen payload behind it, so
 *  swallowing the throw would trade a readable message for an empty chart. */
export async function dispatchCoverageTrack(p: CoverageTrackLiveRequest) {
  if (dataRefFor(p.dc_id)) {
    return {
      job_id: p.dc_id,
      status: 'done' as const,
      result: await coverageTrackLive(p),
      from_cache: false,
    } as never;
  }
  return finishedJob(p.dc_id, 'coverage_track') as never;
}
export async function pollCoverageTrack(jobId: string) {
  return finishedJob(jobId, 'coverage_track') as never;
}
/** sankey is `compute_live` like contact_map: every step of the task commutes
 *  with the filters, so the browser replays it over the bundled Parquet
 *  (`sankeyLive`) at every filter state. A bundle built before that carries
 *  no data_ref and takes the frozen echo. */
export async function dispatchSankey(p: SankeyLiveRequest) {
  if (dataRefFor(p.dc_id)) {
    return {
      job_id: p.dc_id,
      status: 'done' as const,
      result: await sankeyLive(p),
      from_cache: false,
    } as never;
  }
  return finishedJob(p.dc_id, 'sankey') as never;
}
export async function pollSankey(jobId: string) {
  return finishedJob(jobId, 'sankey') as never;
}
/** contact_map windows are `compute_live`: every step of the task commutes
 *  with the filters, so the browser replays it over the bundled Parquet
 *  (`contactMapLive`) for whatever window the reader pans to. A bundle built
 *  before that carries no data_ref and takes the frozen echo. */
export async function dispatchContactMap(p: ContactMapLiveRequest) {
  if (dataRefFor(p.dc_id)) {
    return {
      job_id: p.dc_id,
      status: 'done' as const,
      result: await contactMapLive(p),
      from_cache: false,
    } as never;
  }
  return finishedJob(p.dc_id, 'contact_map') as never;
}
export async function pollContactMap(jobId: string) {
  return finishedJob(jobId, 'contact_map') as never;
}

interface GroupSelector {
  label?: string;
  column?: string;
  values?: unknown[];
}
function sameSelector(a: GroupSelector | undefined, b: GroupSelector | undefined): boolean {
  if (!a || !b) return false;
  const vals = (s: GroupSelector) => (s.values ?? []).map(String).sort().join('\u0001');
  return a.column === b.column && vals(a) === vals(b);
}
/** group_compare is frozen at its OPENING pair (the producer also points the
 *  tile's defaults at that pair and turns auto_run on). The frozen result is
 *  handed back only for that pair and test; another one is a failed job
 *  saying why, never the opening pair's rows under another label. Filters do
 *  not reach it, like every frozen tile (its tier badge says so). */
export async function dispatchGroupCompare(p: {
  dc_id: string;
  group_a?: GroupSelector;
  group_b?: GroupSelector;
  test?: string;
  log_transform?: boolean;
  filter_metadata?: InteractiveFilter[];
}) {
  // Python-live: any pair, any filter state, the server's own function.
  const live = await pythonComputeJob(p.dc_id, 'group_compare', p);
  if (live) return live as never;
  const index = advancedVizIndexFor(p.dc_id, 'group_compare');
  const frozen = bundle().frozen[index]?.payload as
    | { result?: unknown; request?: { group_a?: GroupSelector; group_b?: GroupSelector; test?: string; log_transform?: boolean } }
    | undefined;
  const req = frozen?.request;
  if (
    req &&
    !(
      sameSelector(p.group_a, req.group_a) &&
      sameSelector(p.group_b, req.group_b) &&
      (p.test ?? 'wilcoxon') === (req.test ?? 'wilcoxon') &&
      (p.log_transform ?? true) === (req.log_transform ?? true)
    )
  ) {
    return {
      job_id: p.dc_id,
      status: 'failed' as const,
      error:
        `This bundle holds the comparison of ${req.group_a?.label ?? 'A'} vs ` +
        `${req.group_b?.label ?? 'B'}, computed when it was ` +
        'exported. Another pair or test needs the live dashboard.',
    } as never;
  }
  return finishedJob(p.dc_id, 'group_compare') as never;
}
export async function pollGroupCompare(jobId: string) {
  return finishedJob(jobId, 'group_compare') as never;
}

// ---- interactive endpoints beyond the option list (audit §3 item 6) --------

/** Funnel filtering (on by default): which of each component's values still
 *  lead somewhere under the OTHER active filters. It used to reject on every
 *  filter change, so options were never narrowed. */
export async function fetchFunnelValues(
  _dashboardId: string,
  filters: unknown[],
  targetIndexes: string[],
  includeStages = false,
  _signal?: AbortSignal,
  stageColumn?: FunnelStageColumn | null,
): Promise<FunnelValuesResponse> {
  return funnelValuesLive(filters as InteractiveFilter[], targetIndexes, includeStages, stageColumn);
}

/** `always_selected` + `default_by`: the value the Select starts on. */
export async function fetchRankedValues(
  dcId: string,
  columnName: string,
  by: string,
  order: 'asc' | 'desc' = 'desc',
): Promise<string[]> {
  return rankedValuesLive(dcId, columnName, by, order);
}

/** `banner_facts`: a few columns of the row a filter value names. */
export async function fetchRowValues(
  dcId: string,
  column: string,
  value: string,
  columns: readonly string[],
  filterExpr?: string | null,
): Promise<Record<string, unknown> | null> {
  return rowValuesLive(dcId, column, value, columns, filterExpr);
}

/** The TextInput "N of M values match" readout. */
export async function fetchTextFilterMatches(
  _dashboardId: string,
  request: Parameters<typeof textFilterMatchesLive>[0],
  _signal?: AbortSignal,
): Promise<TextFilterMatchesResult> {
  return textFilterMatchesLive(request);
}

/** Selection groups captured on another collection, translated through the
 *  bundled links for an advanced viz's client-side recolour. */
export async function fetchResolvedGroups(
  _dashboardId: string,
  dcId: string,
  groups: Array<{ name: string; column_name: string; values: string[]; color: string; dc_id?: string }>,
  _signal?: AbortSignal,
): Promise<ResolvedGroupsResult> {
  return resolvedGroupsLive(dcId, groups);
}

/** Persistent sections and floating components of the whole tab family —
 *  `get_cross_tab_components` over the bundled tab documents. Without it the
 *  persistent filter strips and floating maps of a family vanished on every
 *  child tab. Never throws (the viewer prunes hydrated filters with it). */
export async function fetchCrossTabComponents(
  dashboardId: string,
  _versionId?: string | null,
): Promise<CrossTabComponentsResponse> {
  const raw = rawBundle();
  const tabs = bundledTabs();
  const family = tabs.length
    ? tabs.map((t) => ({ id: t.id, title: t.title, doc: t.doc as Record<string, unknown> }))
    : [{ id: raw.dashboard.id || dashboardId, title: raw.dashboard.title, doc: raw.dashboard.doc as Record<string, unknown> }];

  type Spec = { name?: string; persistent?: boolean; display?: string; filter_bar?: boolean };
  type Meta = Record<string, unknown> & { section?: string; component_type?: string; index?: string };
  const isFloating = (m: Meta) =>
    m.placement === 'floating' &&
    (m.component_type === 'map' ||
      m.component_type === 'jbrowse' ||
      (m.component_type === 'advanced_viz' && m.viz_kind === 'molecule_3d'));

  const floating: FloatingComponent[] = [];
  const persistent: PersistentSection[] = [];
  for (const tab of family) {
    const metas = ((tab.doc.stored_metadata as Meta[] | undefined) ?? []).filter(Boolean);
    for (const m of metas) {
      if (isFloating(m)) {
        floating.push({ dashboard_id: tab.id, tab_title: tab.title, metadata: m as unknown as StoredMetadata } as FloatingComponent);
      }
    }
    const grid = (tab.doc.grid_sections as Spec[] | undefined) ?? [];
    const filterSpecs = (tab.doc.filter_sections as Spec[] | undefined) ?? [];
    const barNames = new Set(grid.filter((s) => s.display === 'strip' || s.filter_bar).map((s) => s.name));
    for (const [kind, specs] of [
      ['grid', grid],
      ['filter', filterSpecs],
    ] as const) {
      for (const spec of specs) {
        if (!spec.persistent) continue;
        const members = metas
          .filter((m) => m.section === spec.name)
          .filter((m) => {
            const isFilter = m.component_type === 'interactive' && !barNames.has(m.section);
            return isFilter === (kind === 'filter') && !isFloating(m);
          })
          .map((m) => ({ dashboard_id: tab.id, tab_title: tab.title, metadata: m as unknown as StoredMetadata }));
        const indices = new Set(members.map((m) => String((m.metadata as unknown as Meta).index ?? '')));
        const layouts =
          kind === 'grid'
            ? (((tab.doc.right_panel_layout_data as Record<string, unknown>[] | undefined) ?? []).filter(
                (item) =>
                  item && typeof item === 'object' && indices.has(String(item.i ?? '').replace(/^box-/, '')),
              ) as never[])
            : [];
        persistent.push({
          kind,
          owner_dashboard_id: tab.id,
          owner_tab_title: tab.title,
          spec,
          components: members,
          layouts,
        } as unknown as PersistentSection);
      }
    }
  }
  const entryDoc = raw.dashboard.doc as { parent_dashboard_id?: string | null };
  const parentId = tabs.length
    ? (tabs.find((t) => t.is_main_tab)?.id ?? tabs[0].id)
    : String(entryDoc.parent_dashboard_id || raw.dashboard.id || dashboardId);
  return { parent_dashboard_id: parentId, floating, persistent_sections: persistent };
}

// ---- server-state features: honest no-ops in a read-only bundle -----------

/** Saved filter state lives in the server's per-user store; a bundle has none
 *  and must not write one. */
export async function fetchDashboardFilterState(_dashboardId: string) {
  return null;
}
export async function saveDashboardFilterState(): Promise<{ persisted: boolean }> {
  return { persisted: false };
}

/** A bundle is one point in time: nothing is pinned, nothing is versioned. */
export async function fetchDataVersionStatus(): Promise<{ collections: never[] }> {
  return { collections: [] };
}

const unavailable = { ok: false as const, status: 0, detail: READ_ONLY };

export async function fetchDashboardAnnotations() {
  return unavailable;
}
export async function fetchAnnotationTables() {
  return unavailable;
}
export const saveDashboardAnnotations = refuse(`Annotations are ${READ_ONLY}.`);
export const saveSharedLabels = refuse(`Shared labels are ${READ_ONLY}.`);
export const fetchCompareFigure = refuse(`Comparison figures are ${READ_ONLY}.`);
export const fetchTableEditStatus = refuse(`Table editing is ${READ_ONLY}.`);
export const fetchTableForEdit = refuse(`Table editing is ${READ_ONLY}.`);
export const patchTableCells = refuse(`Table editing is ${READ_ONLY}.`);
export const mergeTableFile = refuse(`Table editing is ${READ_ONLY}.`);
/** `{}` is what the real call answers on a miss: the spatial underlay (the
 *  one caller) then draws the cells without a background image. */
export async function fetchDataCollectionConfig(): Promise<Record<string, unknown>> {
  return {};
}
export async function fetchMyAvatarBlob(): Promise<Blob | null> {
  return null;
}
export const fetchExportManifest = refuse(`Component export is ${READ_ONLY}.`);
// The export modal's opener is guarded by `!isStaticBundle`; these keep a
// future second opener from reaching a server all the same.
export const preflightStaticExport = refuse(`Exporting is ${READ_ONLY}.`);
export const dispatchStaticExport = refuse(`Exporting is ${READ_ONLY}.`);
export const pollStaticExport = refuse(`Exporting is ${READ_ONLY}.`);
export const downloadStaticExport = refuse(`Exporting is ${READ_ONLY}.`);
/** The Export button's state: a bundle has no server to export from. */
/** The view the bundle was exported at (`initial_filters`), to open on; null
 *  when it was exported at the dashboard's defaults. */
export function bundleOpeningFilters(): InteractiveFilter[] | null {
  const filters = rawBundle().initial_filters ?? [];
  return filters.length > 0 ? (filters as unknown as InteractiveFilter[]) : null;
}

export async function getStaticExportAccess(): Promise<{ allowed: boolean; public: boolean }> {
  return { allowed: false, public: false };
}

export async function canExportStatic(): Promise<boolean> {
  return false;
}
/** A visitor's offline copy (#1480): a bundle is that copy already, and the
 *  Export section is hidden in it; none to offer. */
export async function getPublicBundleStatus(): Promise<null> {
  return null;
}
export function publicBundleDownloadUrl(): string {
  return '';
}
export const setPublicOfflineDownload = refuse(`Changing the offline download is ${READ_ONLY}.`);
// The notebook export (#1034) builds its document from the server's own copy
// of the dashboard, its data and its funnel: nothing a bundle could answer. The
// Settings "Export" section is hidden in a bundle; these refuse any other
// opener without a request.
export async function fetchNotebookPreflight(): Promise<never> {
  throw new Error(`Exporting is ${READ_ONLY}.`);
}
export async function exportNotebook(): Promise<never> {
  throw new Error(`Exporting is ${READ_ONLY}.`);
}
export async function startNotebookRender(): Promise<never> {
  throw new Error(`Exporting is ${READ_ONLY}.`);
}
export async function startReportPreview(): Promise<never> {
  throw new Error(`Exporting is ${READ_ONLY}.`);
}
// The report layer is the server's, and editing it needs the server: a bundle
// refuses, so the viewer offers no "Customise report" in it.
export async function fetchReportLayer(): Promise<never> {
  throw new Error(`Editing the report is ${READ_ONLY}.`);
}
export async function fetchNotebookRenderStatus(): Promise<never> {
  throw new Error(`Exporting is ${READ_ONLY}.`);
}
export async function downloadNotebookRender(): Promise<never> {
  throw new Error(`Exporting is ${READ_ONLY}.`);
}

// Comments: a write path with a server-side ACL. `can_comment: false` is what
// the real call answers a viewer without access, so the comments UI hides.
export async function fetchCommentAccess(): Promise<{ can_comment: boolean }> {
  return { can_comment: false };
}
export async function fetchCommentThreads(): Promise<never[]> {
  return [];
}
export async function fetchCommentCounts(): Promise<{ open: Record<string, number>; proposed: Record<string, number> }> {
  return { open: {}, proposed: {} };
}
export async function fetchPublishedAnnotations(): Promise<never[]> {
  return [];
}
export const createCommentThread = refuse(`Comments are ${READ_ONLY}.`);
export const updateCommentThread = refuse(`Comments are ${READ_ONLY}.`);
export const deleteCommentThread = refuse(`Comments are ${READ_ONLY}.`);
export const reviewCommentThread = refuse(`Comments are ${READ_ONLY}.`);
export const addThreadComment = refuse(`Comments are ${READ_ONLY}.`);
export const editThreadComment = refuse(`Comments are ${READ_ONLY}.`);
export const deleteThreadComment = refuse(`Comments are ${READ_ONLY}.`);

/** The brand-theme draft preview: its caller falls back to the unresolved
 *  draft on a rejection, which is the right answer with no server. */
export const resolveBrandTheme = refuse(`Brand theme resolution is ${READ_ONLY}.`);

/** Server details (version, links): there is no server. The store reads a
 *  rejection as "unknown" and the chrome shows nothing. */
export const fetchServerInfo = refuse('static bundle: no server');

// Version history and data time travel (edit-mode UI): a bundle is one point
// in time, so there is no history to list and nothing to restore.
export const fetchDashboardVersions = refuse(`Version history is ${READ_ONLY}.`);
export const fetchDashboardVersion = refuse(`Version history is ${READ_ONLY}.`);
export const restoreComponentFromVersion = refuse(`Version history is ${READ_ONLY}.`);
export const fetchDeltaHistory = refuse(`Data history is ${READ_ONLY}.`);

/**
 * api.ts network calls the static graph reaches that are deliberately left
 * unshimmed, each with why that is safe. `scripts/check-static-shim.mjs`
 * fails on any reachable networked api export that is neither defined in
 * this module (or tabApiShim) nor listed here. Empty today: everything the
 * graph reaches is shimmed.
 */
export const OFFLINE_UNSUPPORTED: Record<string, string> = {};
