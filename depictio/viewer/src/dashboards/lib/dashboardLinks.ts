/** Build the in-app href for a dashboard viewer/editor route. Used to wire
 *  cards and sidebar tabs as native `<a href>` elements so browser-level
 *  open-in-new-tab (middle-click, Cmd/Ctrl+Click, Shift+Click, context menu)
 *  works without explicit support code. */

import type { DashboardListEntry } from 'depictio-react-core';

export type DashboardMode = 'view' | 'edit';

/** The read-only compare view a link keeps (`?since=` / `?before_run=`). */
export interface CarriedReadOnly {
  since: string | null;
  beforeRun: string | null;
}

export function dashboardHref(
  dashboardId: string,
  mode: DashboardMode = 'view',
  versionId?: string | null,
  readOnly?: CarriedReadOnly | null,
): string {
  const base =
    mode === 'edit' ? `/dashboard-edit/${dashboardId}` : `/dashboard/${dashboardId}`;
  // Tab switching is a full page navigation, so a param the view is read
  // from has to be carried or the first tab click drops back to the live
  // dashboard. A version snapshot is family-scoped: the same id is valid on
  // every sibling tab. `?since=` / `?before_run=` (the compare view, #1432)
  // are family-scoped too. Neither means anything in the editor.
  if (mode === 'edit') return base;
  const params: string[] = [];
  if (versionId) params.push(`version=${encodeURIComponent(versionId)}`);
  if (readOnly?.beforeRun) params.push(`before_run=${encodeURIComponent(readOnly.beforeRun)}`);
  else if (readOnly?.since) params.push(`since=${encodeURIComponent(readOnly.since)}`);
  return params.length ? `${base}?${params.join('&')}` : base;
}

export function dashboardHrefFor(d: DashboardListEntry, mode: DashboardMode = 'view'): string {
  return dashboardHref(String(d.dashboard_id), mode);
}

/** Detect whether a mouse event should bypass SPA navigation and fall through
 *  to the browser (open-in-new-tab, window, etc.). Returns true when the
 *  click should NOT be intercepted by the React onClick handler. */
function isModifiedClick(
  e: React.MouseEvent<HTMLElement> | MouseEvent,
): boolean {
  // Non-primary button (middle, right) — let the browser handle it.
  if (e.button !== 0) return true;
  return e.metaKey || e.ctrlKey || e.shiftKey || e.altKey;
}

/** Build an `onClick` for an `<a href>` rendered as a Mantine `component="a"`.
 *  - Lets modified clicks (middle/Cmd/Ctrl/Shift/Alt + non-left button) fall
 *    through so the browser opens a new tab/window.
 *  - On a plain left-click, prevents default navigation and invokes ``onPlain``
 *    so the SPA router can take over.
 *  Pass a falsy ``onPlain`` (``undefined``/``false``/``null``) to allow native
 *  navigation only — useful for conditional callbacks like
 *  ``cb && (() => cb(id))``. */
export function dashboardLinkClickHandler(
  onPlain: (() => void) | undefined | null | false,
): (e: React.MouseEvent<HTMLElement>) => void {
  return (e) => {
    if (!onPlain) return;
    if (isModifiedClick(e)) return;
    e.preventDefault();
    onPlain();
  };
}
