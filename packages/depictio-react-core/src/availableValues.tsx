/**
 * Cross-DC "available values" intersection — supports greying out values in
 * interactive filter dropdowns that the metadata declares but that are not
 * present in any of the data collections actually loaded by the dashboard.
 *
 * Model
 * -----
 * The dashboard has N data collections used by figures / tables / multiqc.
 * If those DCs join on a shared column (typically sample_id), the set of
 * values "present in the loaded data" is the INTERSECTION of unique values of
 * that column across all participating DCs. A filter's source DC might
 * declare more values than are actually represented — we use the intersection
 * to mark the unrepresented values as disabled.
 *
 * Heuristic (v1, intentionally simple)
 * ------------------------------------
 * For a filter on (dc_id_F, column_F):
 *   1. Walk dashboard.stored_metadata for distinct dc_ids referenced by
 *      figure / table / multiqc / map / image components.
 *   2. For each such dc_id (including the filter's own), call
 *      `fetchUniqueValues(dc_id, column_F)`. Other delta DCs are asked only
 *      when their (session-cached) specs list column_F, so a DC lacking the
 *      column costs no request (it used to answer 404 per column). A DC
 *      missing the column is treated as "no constraint from this DC" rather
 *      than "everything excluded".
 *   3. Intersect the successful results.
 *   4. Cache the resulting Set keyed by `${dc_id_F}|${column_F}`.
 *
 * When fewer than 2 DCs return data the intersection is meaningless (no
 * cross-DC narrowing possible) — we return `null` and the consumer skips
 * the greying-out behavior entirely.
 */
import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import {
  fetchFunnelValues,
  fetchMultiQCSampleMappings,
  fetchUniqueValuePage,
  fetchUniqueValuePageAt,
  InteractiveFilter,
  StoredMetadata,
} from './api';
import type { UniqueValuePage } from './api';
import { dataPinBody, isDataVersionActive, useDataVersions } from './dataVersions';
import { fetchSpecsCached, multiqcDcIds, specsHaveColumn } from './dcSpecs';
import { isExcludeFilter } from './activeFilters';
import { filtersInScope, type FilterScopes } from './filterScope';

/** Funnel result for one interactive component (issue #939). */
export interface FunnelComponentState {
  status: 'ok' | 'unrestricted' | 'unsupported' | 'error';
  /** Values that still lead to a non-empty result set — null when the
   *  component is unrestricted (every value available). */
  set: Set<string> | null;
  truncated: boolean;
}

interface AvailableValuesContextValue {
  /** Trigger a compute for this (dc_id, column) if not already done. When
   *  `ownIndex` is provided the component is also registered as a funnel
   *  target (its availability is recomputed on every filter change while the
   *  funnel toggle is on). */
  request: (dcId: string, columnName: string, ownIndex?: string) => void;
  /** Get the availability Set, or null when everything is available / not yet
   *  computed. With the funnel active and `ownIndex` given, returns the live
   *  funnel set (filters minus the component's own selection); otherwise the
   *  static cross-DC intersection. */
  getSet: (dcId: string, columnName: string, ownIndex?: string) => Set<string> | null;
  /** Whether funnel filtering is currently on (drives the colored option
   *  markers and per-component badges). */
  funnelActive: boolean;
  /** Detailed funnel state for one component, or null when inactive/unknown. */
  getFunnelState: (ownIndex: string) => FunnelComponentState | null;
}

const AvailableValuesContext =
  createContext<AvailableValuesContextValue | null>(null);

/** `pinKey` is the active data version's pins, empty for live data: an
 *  intersection computed over one version's values says nothing about
 *  another's. */
function key(dcId: string, columnName: string, pinKey: string): string {
  return `${dcId}|${columnName}|${pinKey}`;
}

interface DataDcEntry {
  dcId: string;
  /** ``component_type`` of the first metadata entry referencing this dc_id —
   *  used to pick the right "fetch unique values for this DC" path
   *  (deltatables for table/figure/map/image/card, multiqc sample mappings
   *  for multiqc DCs which don't expose row data via the delta endpoint). */
  type: string;
}

/** Walks the dashboard metadata and returns the distinct `dc_id`s that
 *  contribute to the "loaded data" view — figures, tables, multiqc, map,
 *  image. Cards count too (their values are computed against a DC), but
 *  they don't expose row data to the user so we still include them since
 *  the join semantics apply equally. */
function collectDataDcs(metadataList: StoredMetadata[] | undefined): DataDcEntry[] {
  if (!metadataList) return [];
  // A DC bound to any multiqc component is a MultiQC DC, whatever other
  // component (card, figure) also references it first.
  const multiqc = multiqcDcIds(metadataList);
  const byId = new Map<string, DataDcEntry>();
  for (const m of metadataList) {
    if (!m.dc_id) continue;
    const t = multiqc.has(m.dc_id) ? 'multiqc' : m.component_type;
    if (
      t === 'figure' ||
      t === 'table' ||
      t === 'multiqc' ||
      t === 'map' ||
      t === 'image' ||
      t === 'card'
    ) {
      if (!byId.has(m.dc_id)) byId.set(m.dc_id, { dcId: m.dc_id, type: t });
    }
  }
  return Array.from(byId.values());
}

/** The dashboard endpoint doesn't return `project_id` at the top level — it
 *  only lives on each `stored_metadata` entry. Pick the first non-empty
 *  one; we assume a single project per dashboard which is the case
 *  everywhere in depictio today (dashboard owns the project_id 1:1). */
function deriveProjectId(metadataList: StoredMetadata[] | undefined): string | undefined {
  if (!metadataList) return undefined;
  for (const m of metadataList) {
    if (m.project_id) return m.project_id;
  }
  return undefined;
}

/** Multiqc samples are routinely stored with a per-read / per-lane /
 *  per-replicate suffix like ``NA12878_R1`` / ``NA12878_R2``, while the
 *  metadata table they link to carries the bare canonical id ``NA12878``.
 *  Exact-string intersection would miss them all, so we expand each multiqc
 *  name with its suffix-stripped base form.
 *
 *  Mirrors ``SampleMappingResolver._SAMPLE_SUFFIX_RE`` in
 *  ``depictio/api/v1/endpoints/links_endpoints/resolvers.py``. The regex is
 *  deliberately restricted to explicit prefix letters (R/L/REP/TECH) so we
 *  don't over-strip IDs that legitimately end in ``_<digits>`` like
 *  ``Sample_2024`` or ``Patient_42`` — generic separator splitting would
 *  silently collapse unrelated samples into one base. */
const SAMPLE_SUFFIX_RE = /_(?:R\d+|L\d+|REP\d+|TECH\d+)$/i;

function expandWithPrefixes(name: string): string[] {
  if (!name) return [];
  const base = name.replace(SAMPLE_SUFFIX_RE, '');
  return base !== name ? [name, base] : [name];
}

// MultiQC DCs don't expose row-level data — only a per-project sample-name
// list (via sample_mappings). That list is column-agnostic, so including it
// in the "available values" intersection is only meaningful when the
// filter's column conceptually IS the sample identifier. For any other
// column (habitat, condition, timepoint, …) the intersection of habitat
// values against sample names is the empty set, which would grey out every
// option. This allowlist matches the column naming conventions depictio
// pipelines use for the sample link (case-insensitive).
const SAMPLE_COLUMN_NAMES = new Set([
  'sample',
  'sample_id',
  'sample_name',
  'sampleid',
  'samplename',
  'sample-id',
  'sample-name',
]);

function isSampleColumn(columnName: string): boolean {
  return SAMPLE_COLUMN_NAMES.has(columnName.toLowerCase());
}

export interface AvailableFilterValuesProviderProps {
  dashboardMetadata: StoredMetadata[] | undefined;
  /** Project ID — required to resolve MultiQC sample mappings (the
   *  `/links/{projectId}/multiqc/{dcId}/sample-mappings` endpoint is
   *  scoped per project). Optional: when not provided, the provider
   *  derives it from `dashboardMetadata[i].project_id` (the dashboards
   *  endpoint doesn't expose project_id at the top level). When still
   *  absent, multiqc DCs are skipped and the intersection falls back to
   *  whatever delta-table DCs contribute. */
  projectId?: string;
  /** Funnel filtering (issue #939). When `enabled`, registered components'
   *  availability is recomputed on every (debounced) filter change: the
   *  backend answers, per component, which of its values still lead to a
   *  non-empty result set under every OTHER active filter — cross-DC links
   *  included. Pass the shell's debounced filter list so the funnel refetch
   *  cadence matches figures/cards. */
  funnel?: {
    enabled: boolean;
    dashboardId: string;
    filters: InteractiveFilter[];
    /** Section-bar scopes (`filterScope.ts`). A control's remaining values are
     *  computed against the filters its own scope sees: a section bar's
     *  controls against the tab's filters plus that bar's, every other control
     *  against the tab's alone. One request per scope; one in all without. */
    scopes?: FilterScopes;
  };
  children: React.ReactNode;
}

/** Stable identity for a filter list — mirrors the shell's stableFilterKey. */
function funnelFilterKey(filters: InteractiveFilter[]): string {
  return JSON.stringify(
    filters
      .map((f) => [f.index, f.source ?? null, f.value, isExcludeFilter(f)] as const)
      .sort((a, b) => String(a[0]).localeCompare(String(b[0]))),
  );
}

export const AvailableFilterValuesProvider: React.FC<
  AvailableFilterValuesProviderProps
> = ({ dashboardMetadata, projectId, funnel, children }) => {
  const [cache, setCache] = useState<Record<string, Set<string> | null>>({});
  // Tracks which keys are currently being computed so we don't double-fetch.
  const inFlightRef = useRef<Set<string>>(new Set());

  // While a data version is active, each collection's values are read at that
  // version (`filter_options`): the per-collection endpoint only knows the
  // newest commit, and greying against it would mark the pinned data's own
  // values as absent.
  const versionState = useDataVersions();
  const versioned =
    versionState.dashboardId && isDataVersionActive(versionState)
      ? { dashboardId: versionState.dashboardId, pins: dataPinBody(versionState) }
      : null;
  const pinKey = versioned ? JSON.stringify(versioned.pins) : '';
  const uniqueValuesFor = useCallback(
    (dcId: string, columnName: string) =>
      versioned
        ? fetchUniqueValuePageAt(versioned.dashboardId, dcId, columnName, versioned.pins)
        : fetchUniqueValuePage(dcId, columnName),
    // `pinKey` is the content of `versioned.pins`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [versioned?.dashboardId, pinKey],
  );

  // --- Funnel layer (issue #939) ---------------------------------------
  const funnelEnabled = Boolean(funnel?.enabled && funnel.dashboardId);
  // Components that asked for funnel data (via useAvailableSet's ownIndex).
  const funnelTargetsRef = useRef<Set<string>>(new Set());
  const [funnelTargetsVersion, setFunnelTargetsVersion] = useState(0);
  const [funnelState, setFunnelState] = useState<{
    key: string;
    targets: Record<string, FunnelComponentState>;
  } | null>(null);

  const funnelKey = useMemo(
    () => (funnelEnabled && funnel ? funnelFilterKey(funnel.filters) : ''),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [funnelEnabled, funnel?.filters],
  );

  useEffect(() => {
    if (!funnelEnabled || !funnel) {
      setFunnelState(null);
      return;
    }
    const indexes = Array.from(funnelTargetsRef.current);
    if (indexes.length === 0) return;

    const controller = new AbortController();
    // Targets grouped by the scope they filter in: each group is answered
    // against the filters that scope sees. Without section bars, one group.
    const scopes = funnel.scopes;
    const byScope = new Map<string | null, string[]>();
    for (const index of indexes) {
      const scope = scopes?.get(index) ?? null;
      const group = byScope.get(scope) ?? [];
      group.push(index);
      byScope.set(scope, group);
    }
    // Small extra debounce on top of the shell's deferred filters: a burst of
    // component registrations on mount collapses into one request.
    const timer = window.setTimeout(() => {
      Promise.all(
        [...byScope.entries()].map(([scope, group]) =>
          fetchFunnelValues(
            funnel.dashboardId,
            filtersInScope(funnel.filters, scopes, scope),
            group,
            false,
            controller.signal,
          ),
        ),
      )
        .then((responses) => {
          const targets: Record<string, FunnelComponentState> = {};
          for (const res of responses) {
            for (const [index, t] of Object.entries(res.targets || {})) {
              targets[index] = {
                status: t.status,
                set: t.status === 'ok' ? new Set((t.values || []).map(String)) : null,
                truncated: Boolean(t.truncated),
              };
            }
          }
          setFunnelState({ key: funnelKey, targets });
        })
        .catch((err) => {
          if (controller.signal.aborted) return;
          console.warn('[funnel] fetchFunnelValues failed:', err);
        });
    }, 150);

    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
    // funnelKey is the stable identity of funnel.filters.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [funnelEnabled, funnel?.dashboardId, funnelKey, funnelTargetsVersion, funnel?.scopes]);

  const dcs = useMemo(
    () => collectDataDcs(dashboardMetadata),
    [dashboardMetadata],
  );
  const dcSignature = useMemo(
    () => dcs.map((d) => `${d.type}:${d.dcId}`).join('|'),
    [dcs],
  );
  const effectiveProjectId = useMemo(
    () => projectId ?? deriveProjectId(dashboardMetadata),
    [projectId, dashboardMetadata],
  );

  // Reset cache when the dashboard's set of DCs changes — the intersection
  // becomes stale.
  useEffect(() => {
    setCache({});
    inFlightRef.current = new Set();
  }, [dcSignature]);

  const request = useCallback(
    (dcId: string, columnName: string, ownIndex?: string) => {
      if (ownIndex && !funnelTargetsRef.current.has(ownIndex)) {
        funnelTargetsRef.current.add(ownIndex);
        // Re-arm the funnel effect so newly mounted components get computed.
        setFunnelTargetsVersion((v) => v + 1);
      }
      if (!dcId || !columnName) return;
      const k = key(dcId, columnName, pinKey);
      if (k in cache) return;
      if (inFlightRef.current.has(k)) return;

      // Always include the filter's own source DC in the intersection. The
      // dashboard's "data" components (table/figure/multiqc/etc.) drive the
      // narrowing, but they may not reference the filter's source DC — a
      // common shape is a metadata DC used only by interactive filters
      // alongside a single multiqc report. Without adding the source DC
      // explicitly we'd intersect just the multiqc samples and the
      // narrowing would be backwards (everything in metadata vs nothing
      // present). Treating the filter's source DC as a regular delta-table
      // DC means `fetchUniqueValues(dc, column)` returns the full set of
      // metadata-declared values; the data DCs then trim it.
      const fetchTargets: DataDcEntry[] = dcs.filter(
        // MultiQC DCs contribute only when filtering by a sample-like
        // column — otherwise their sample-name list intersected against
        // an unrelated column (habitat, condition, …) yields ∅ and greys
        // out every option. See `isSampleColumn` above.
        (d) => d.type !== 'multiqc' || isSampleColumn(columnName),
      );
      if (!fetchTargets.some((d) => d.dcId === dcId)) {
        fetchTargets.push({ dcId, type: 'interactive_source' });
      }

      // Nothing to narrow against — only the source DC contributes.
      if (fetchTargets.length < 2) {
        setCache((prev) => ({ ...prev, [k]: null }));
        return;
      }
      inFlightRef.current.add(k);

      // Dispatch per DC type: delta-table DCs (table/figure/map/image/card/
      // interactive_source) expose a per-column unique-values endpoint,
      // multiqc DCs only expose their sample list via the per-project
      // sample-mappings endpoint. Mapping returns `{canonical: [variants...]}`
      // — flatten to a set of all known sample names so it matches whatever
      // convention the metadata table uses (canonical or variant).
      const fetchOne = (entry: DataDcEntry): Promise<Set<string>> => {
        if (entry.type === 'multiqc') {
          if (!effectiveProjectId) return Promise.reject(new Error('no projectId'));
          return fetchMultiQCSampleMappings(effectiveProjectId, entry.dcId).then((mappings) => {
            const out = new Set<string>();
            for (const [canonical, variants] of Object.entries(mappings)) {
              for (const v of expandWithPrefixes(canonical)) out.add(v);
              if (Array.isArray(variants)) {
                for (const variant of variants) {
                  for (const v of expandWithPrefixes(variant)) out.add(v);
                }
              }
            }
            return out;
          });
        }
        // A list the server cut at its limit is an arbitrary subset: a value
        // missing from it may well be in the collection, so intersecting it
        // would grey out (and an always-selected filter re-pick) values that
        // are there (#1418). Any cut list voids the narrowing for the column.
        const asSet = (page: UniqueValuePage): Set<string> => {
          if (page.truncated) throw new CutOptionList();
          return new Set(page.values);
        };
        if (entry.dcId === dcId) {
          // The filter's own source DC carries the column by construction.
          return uniqueValuesFor(entry.dcId, columnName).then(asSet);
        }
        // Another delta DC: ask for its values only when its specs list the
        // column. Absent column (or no specs) = no constraint, no request.
        return fetchSpecsCached(entry.dcId).then((specs) =>
          specsHaveColumn(specs, columnName)
            ? uniqueValuesFor(entry.dcId, columnName).then(asSet)
            : new Set<string>(),
        );
      };

      Promise.allSettled(fetchTargets.map(fetchOne))
        .then((results) => {
          if (results.some((r) => r.status === 'rejected' && r.reason instanceof CutOptionList)) {
            setCache((prev) => ({ ...prev, [k]: null }));
            inFlightRef.current.delete(k);
            return;
          }
          const sets: Set<string>[] = [];
          for (const r of results) {
            // Skip both rejections AND empty fulfilled sets — an empty
            // result means "this DC has no opinion on this column" (e.g.,
            // column missing, multiqc with no sample_mappings yet), not
            // "everything is unavailable". Treating empty as a constraint
            // would grey out every option, which is never what we want.
            if (r.status === 'fulfilled' && r.value.size > 0) sets.push(r.value);
          }
          let intersection: Set<string> | null = null;
          if (sets.length >= 2) {
            // Start from the smallest set to minimize work.
            sets.sort((a, b) => a.size - b.size);
            intersection = new Set(sets[0]);
            for (let i = 1; i < sets.length; i++) {
              const next = sets[i];
              for (const v of intersection) {
                if (!next.has(v)) intersection.delete(v);
              }
            }
          }
          setCache((prev) => ({ ...prev, [k]: intersection }));
          inFlightRef.current.delete(k);
        })
        .catch(() => {
          // All requests failed — cache `null` so consumer skips the
          // greying behavior gracefully.
          setCache((prev) => ({ ...prev, [k]: null }));
          inFlightRef.current.delete(k);
        });
    },
    [cache, dcs, effectiveProjectId, pinKey, uniqueValuesFor],
  );

  const getFunnelState = useCallback(
    (ownIndex: string): FunnelComponentState | null => {
      if (!funnelEnabled || !funnelState) return null;
      return funnelState.targets[ownIndex] ?? null;
    },
    [funnelEnabled, funnelState],
  );

  const getSet = useCallback(
    (dcId: string, columnName: string, ownIndex?: string): Set<string> | null => {
      if (funnelEnabled && ownIndex) {
        const st = funnelState?.targets[ownIndex];
        if (st) {
          // A set the server cut at its limit is a subset: a value missing
          // from it may still lead somewhere, so it narrows nothing (#1418).
          if (st.status === 'ok') return st.truncated ? null : st.set;
          if (st.status === 'unrestricted') return null;
          // unsupported / error → fall through to the static intersection.
        }
        // Not computed yet → static intersection keeps the display sensible
        // while the funnel request is in flight.
      }
      return cache[key(dcId, columnName, pinKey)] ?? null;
    },
    [cache, funnelEnabled, funnelState, pinKey],
  );

  const value = useMemo(
    () => ({ request, getSet, funnelActive: funnelEnabled, getFunnelState }),
    [request, getSet, funnelEnabled, getFunnelState],
  );

  return (
    <AvailableValuesContext.Provider value={value}>
      {children}
    </AvailableValuesContext.Provider>
  );
};

/** Hook for filter renderers — returns the available-value Set for the given
 *  (dc_id, column). The renderer should mark options NOT in the Set as
 *  disabled. Returns `null` when:
 *    - no provider is mounted (legacy use cases), OR
 *    - fewer than two DCs contribute data (nothing to intersect with), OR
 *    - the computation is still in flight.
 *  In all `null` cases the renderer should treat every option as available. */
/** A collection's option list came back cut at the server's limit. */
class CutOptionList extends Error {}

export function useAvailableSet(
  dcId: string | undefined,
  columnName: string | undefined,
  ownIndex?: string,
): Set<string> | null {
  const ctx = useContext(AvailableValuesContext);
  useEffect(() => {
    if (!ctx || !dcId || !columnName) return;
    ctx.request(dcId, columnName, ownIndex);
  }, [ctx, dcId, columnName, ownIndex]);
  if (!ctx || !dcId || !columnName) return null;
  return ctx.getSet(dcId, columnName, ownIndex);
}

/** Whether funnel filtering is active, plus this component's funnel state
 *  (drives the colored option markers and the per-component "n/N" badge). */
export function useFunnelState(ownIndex: string | undefined): {
  active: boolean;
  state: FunnelComponentState | null;
} {
  const ctx = useContext(AvailableValuesContext);
  if (!ctx || !ownIndex) return { active: false, state: null };
  return { active: ctx.funnelActive, state: ctx.getFunnelState(ownIndex) };
}
