import type { DashboardListEntry } from 'depictio-react-core';

/** Others' copies of a dashboard (#1584). On a public project every visitor's
 *  duplicate lands in the same lists; by default a reader sees their own
 *  dashboards and the project's originals, and others' copies sit behind a
 *  filter. Display only: nothing here changes who may read or edit what. */

export type CopyScope = 'mine' | 'all';

export const copyScopeKey = 'depictio.dashboards.copyScope.v1';

export interface CopyContext {
  currentUserEmail: string | null;
  /** project id -> emails of its owners and editors: the people whose copies
   *  count as the project's own. */
  curators: Map<string, Set<string>>;
}

/** What a copy records of its source (`DashboardData.copied_from`). */
export function copyLabel(
  d: DashboardListEntry,
): { sourceId: string; title: string } | null {
  const c = d.copied_from;
  if (!c || !c.dashboard_id) return null;
  return { sourceId: String(c.dashboard_id), title: c.title || 'a dashboard' };
}

/** A copy that somebody else made and that the project's owners and editors
 *  did not make: the ones the default listing leaves out. A dashboard that is
 *  not a copy is never one, so a project's originals always stay. */
export function isOthersCopy(d: DashboardListEntry, ctx: CopyContext): boolean {
  if (!copyLabel(d)) return false;
  const owners = (d.permissions?.owners ?? []).map((o) => o?.email).filter(Boolean) as string[];
  if (ctx.currentUserEmail && owners.includes(ctx.currentUserEmail)) return false;
  const curators = ctx.curators.get(String(d.project_id ?? ''));
  return !owners.some((e) => curators?.has(e));
}

export function countOthersCopies(entries: DashboardListEntry[], ctx: CopyContext): number {
  return entries.filter((d) => d.is_main_tab !== false && isOthersCopy(d, ctx)).length;
}

export function readCopyScope(): CopyScope {
  try {
    return sessionStorage.getItem(copyScopeKey) === 'all' ? 'all' : 'mine';
  } catch {
    return 'mine';
  }
}

export function writeCopyScope(scope: CopyScope): void {
  try {
    sessionStorage.setItem(copyScopeKey, scope);
  } catch {
    /* private window: the choice just lasts until the page reloads */
  }
}

/** project id -> owner and editor emails, from the project list. */
export function curatorsByProject(
  projects: Array<{ _id?: string; id?: string; permissions?: DashboardListEntry['permissions'] }>,
): Map<string, Set<string>> {
  const out = new Map<string, Set<string>>();
  for (const p of projects) {
    const id = String(p._id ?? p.id ?? '');
    if (!id) continue;
    const emails = [...(p.permissions?.owners ?? []), ...(p.permissions?.editors ?? [])]
      .map((u) => u?.email)
      .filter(Boolean) as string[];
    out.set(id, new Set(emails));
  }
  return out;
}
