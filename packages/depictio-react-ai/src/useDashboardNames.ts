/**
 * The names a dashboard gives its parts (figure titles, data collection tags),
 * fetched once per dashboard so the agent surfaces can show them in place of
 * ids. Best effort: a failed fetch leaves the names empty and the surfaces
 * speak in plain words instead.
 */

import { useEffect, useMemo, useState } from 'react';
import { fetchDashboard, fetchDataVersionStatus } from 'depictio-react-core';
import type { StoredMetadata } from 'depictio-react-core';

import { EMPTY_NAMES, humanizeSlug, profileNames } from './agentNames';
import type { NameLookup } from './agentNames';
import type { AgentProfile } from './types';

/** Names change rarely; a minute is long enough to share one fetch between
 *  the drawer and the full report and short enough to follow a rename. */
const CACHE_MS = 60_000;

type Fetched = Pick<NameLookup, 'components' | 'dcs'>;
const cache = new Map<string, { at: number; value: Promise<Fetched> }>();

/** What to call a component with no title of its own. */
function componentName(m: StoredMetadata): string | null {
  const title = (m as { title?: unknown }).title;
  if (typeof title === 'string' && title.trim()) return title.trim();
  if (m.tag) return humanizeSlug(m.tag);
  return null;
}

async function load(dashboardId: string): Promise<Fetched> {
  const [dashboard, status] = await Promise.all([
    fetchDashboard(dashboardId).catch(() => null),
    fetchDataVersionStatus(dashboardId, {}).catch(() => null),
  ]);
  const components: Record<string, string> = {};
  (dashboard?.stored_metadata ?? []).forEach((m) => {
    const name = m.index ? componentName(m) : null;
    if (name) components[String(m.index)] = name;
  });
  const dcs: Record<string, string> = {};
  (status?.collections ?? []).forEach((c) => {
    if (c.dc_id && c.data_collection_tag) dcs[c.dc_id] = c.data_collection_tag;
  });
  return { components, dcs };
}

export function loadDashboardNames(dashboardId: string): Promise<Fetched> {
  const hit = cache.get(dashboardId);
  if (hit && Date.now() - hit.at < CACHE_MS) return hit.value;
  const value = load(dashboardId);
  cache.set(dashboardId, { at: Date.now(), value });
  return value;
}

/** Names for `dashboardId`'s components and data collections, plus the agent
 *  profiles' display names when they are passed in. Fetches only while
 *  `enabled`, so a closed panel costs nothing. */
export function useDashboardNames(
  dashboardId: string,
  enabled: boolean,
  profiles?: AgentProfile[],
): NameLookup {
  const [fetched, setFetched] = useState<Fetched | null>(null);
  useEffect(() => {
    if (!enabled || !dashboardId) return;
    let alive = true;
    loadDashboardNames(dashboardId).then((f) => alive && setFetched(f));
    return () => {
      alive = false;
    };
  }, [enabled, dashboardId]);
  const profileMap = useMemo(() => (profiles ? profileNames(profiles) : null), [profiles]);
  return useMemo(
    () =>
      fetched || profileMap
        ? { ...EMPTY_NAMES, ...fetched, profiles: profileMap ?? EMPTY_NAMES.profiles }
        : EMPTY_NAMES,
    [fetched, profileMap],
  );
}
