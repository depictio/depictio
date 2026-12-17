import { AUTH_SESSION_EVENT } from 'depictio-react-core';
import type { DashboardSummary } from 'depictio-react-core';

/**
 * The tab list of the dashboard families this browser tab visited, kept in
 * sessionStorage. A tab switch is a page navigation, so the viewer used to boot
 * with an empty tab rail and a header showing the raw id until the dashboard
 * and its family arrived, then drew the whole chrome at once. Seeding from
 * here draws the header and the tab rail on the first frame; the server's
 * answer replaces it as soon as it lands, so a renamed or removed tab is off
 * screen within one round trip. Only what the listing already sends anyone
 * who can open the dashboard is stored, and only for this browser tab.
 */
const STORAGE_KEY = 'depictio:tab-families';
const MAX_FAMILIES = 5;

// Signing in or out in this browser tab drops the seed: the next reader may not
// be allowed the tab titles the previous one saw.
if (typeof window !== 'undefined') {
  window.addEventListener(AUTH_SESSION_EVENT, () => {
    try {
      sessionStorage.removeItem(STORAGE_KEY);
    } catch {
      // Storage blocked: nothing was stored either.
    }
  });
}

function readAll(): DashboardSummary[][] {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter(Array.isArray) : [];
  } catch {
    return [];
  }
}

/** The cached family holding `tabId`, or an empty list. */
export function readCachedTabFamily(tabId: string | null | undefined): DashboardSummary[] {
  if (!tabId) return [];
  return readAll().find((family) => family.some((d) => d?.dashboard_id === tabId)) ?? [];
}

/** Remember `family` (one dashboard's tabs), most recent first. */
export function writeCachedTabFamily(family: DashboardSummary[]): void {
  if (!family.length) return;
  const ids = new Set(family.map((d) => d.dashboard_id));
  const others = readAll().filter((f) => !f.some((d) => ids.has(d?.dashboard_id)));
  try {
    sessionStorage.setItem(
      STORAGE_KEY,
      JSON.stringify([family, ...others].slice(0, MAX_FAMILIES)),
    );
  } catch {
    // Storage full or blocked: the next visit boots without the seed, as before.
  }
}
