import { useCallback, useMemo } from 'react';
import { notifications } from '@mantine/notifications';
import type { DashboardData } from 'depictio-react-core';
import type { AgentFindingFilter, ApplyActionsPayload, ResolvedFilter } from 'depictio-react-ai';

import { dashboardHref } from '../dashboards/lib/dashboardLinks';
import { focusComponent, hrefWithComponent } from '../spotlight/focus';

/** How long to look for a figure of this tab: the report modal is still
 *  closing and a folded section has to open and mount. */
const HERE_TIMEOUT_MS = 4000;
/** How long to look for another tab's figure on this page (a section pinned to
 *  every tab) before going to its tab. */
const ELSEWHERE_TIMEOUT_MS = 500;

type Meta = Record<string, unknown>;

const asList = (value: unknown): unknown[] => (Array.isArray(value) ? value : [value]);

/** The value a widget of `widgetType` takes for `filter`, or undefined when
 *  the widget cannot show it (a range given to a select, a bound with no other
 *  end). */
function widgetValue(widgetType: string | undefined, filter: AgentFindingFilter): unknown {
  const op = filter.operator;
  if (op === 'eq' || op === 'in') {
    const values = asList(filter.value);
    if (!values.length) return undefined;
    if (widgetType === 'MultiSelect') return values;
    if ((widgetType === 'Select' || widgetType === 'SegmentedControl') && values.length === 1) {
      return values[0];
    }
    return undefined;
  }
  if (op === 'between' && widgetType === 'RangeSlider') {
    const range = asList(filter.value);
    return range.length === 2 && range.every((x) => typeof x === 'number') ? range : undefined;
  }
  return undefined;
}

/**
 * The finding's filters as filter-widget settings on this tab: each filter
 * becomes a `set_widget` for every interactive widget on its column that can
 * show the value. Filters with no such widget are dropped, so an empty result
 * means the finding cannot be applied here.
 */
export function resolveFindingFilters(
  storedMetadata: Meta[] | undefined,
  filters: AgentFindingFilter[],
): ResolvedFilter[] {
  // An `expr` filter is free text over columns, not a widget value: a finding
  // that needs one cannot be reproduced with widgets, so none is applied
  // (half of its filters would show rows the finding does not talk about).
  if (filters.some((f) => f.operator === 'expr')) return [];
  const widgets = (storedMetadata ?? []).filter(
    (m) => m?.component_type === 'interactive' && typeof m.column_name === 'string' && m.index,
  );
  const out: ResolvedFilter[] = [];
  filters.forEach((f) => {
    widgets
      .filter((w) => w.column_name === f.column)
      .forEach((w) => {
        const value = widgetValue(w.interactive_component_type as string | undefined, f);
        if (value === undefined) return;
        out.push({
          kind: 'set_widget',
          component_id: String(w.index),
          value,
          description: `${f.column}: ${asList(value).join(', ')}`,
          label: f.column,
        });
      });
  });
  return out;
}

function notifyNotShown(): void {
  notifications.show({
    color: 'gray',
    title: 'That figure is not on screen',
    message: 'It may be hidden at this screen size, or inside a panel that is closed.',
    autoClose: 4000,
  });
}

interface Options {
  /** The tab being read or edited. */
  currentDashboardId: string | null | undefined;
  dashboard: DashboardData | null | undefined;
  mode: 'view' | 'edit';
  /** The app's own plan application (`handleApplyAIActions`). */
  applyActions: (payload: ApplyActionsPayload) => void;
  /** Before landing on a figure: close what covers the canvas (the Guide, a
   *  phone's tab list). */
  onBeforeFocus?: (index: string | null) => void;
  /** Before leaving for another tab, which is a full page load; false stays. */
  onBeforeLeave?: () => Promise<boolean | void> | boolean | void;
}

/**
 * What a deep-check finding can do on the dashboard: open its figure (in
 * place when it is on this tab, else on its tab), set the filter widgets to
 * what it shows, both through the paths the dashboard search and the AI plan
 * already use. The AI package never reaches into the dashboard itself, so the
 * apps hand these callbacks to the panel.
 */
export function useAIFindingActions({
  currentDashboardId,
  dashboard,
  mode,
  applyActions,
  onBeforeFocus,
  onBeforeLeave,
}: Options) {
  const metadata = dashboard?.stored_metadata as Meta[] | undefined;

  const onOpenComponent = useCallback(
    async (tabId: string | null, index: string) => {
      onBeforeFocus?.(index);
      if (!tabId || tabId === currentDashboardId) {
        if (!(await focusComponent(index, { timeoutMs: HERE_TIMEOUT_MS }))) notifyNotShown();
        return;
      }
      if (await focusComponent(index, { timeoutMs: ELSEWHERE_TIMEOUT_MS })) return;
      if ((await onBeforeLeave?.()) === false) return;
      window.location.assign(hrefWithComponent(dashboardHref(tabId, mode), index));
    },
    [currentDashboardId, mode, onBeforeFocus, onBeforeLeave],
  );

  const sameTab = useCallback(
    (tabId: string | null) => !tabId || tabId === currentDashboardId,
    [currentDashboardId],
  );

  // A finding of another tab names that tab's columns and data: its filters
  // are not set on this one.
  const canApplyFilters = useCallback(
    (filters: AgentFindingFilter[], tabId: string | null) =>
      sameTab(tabId) && resolveFindingFilters(metadata, filters).length > 0,
    [metadata, sameTab],
  );

  const onApplyFilters = useCallback(
    (filters: AgentFindingFilter[], tabId: string | null) => {
      const resolved = sameTab(tabId) ? resolveFindingFilters(metadata, filters) : [];
      if (!resolved.length) {
        notifications.show({
          color: 'gray',
          title: 'No filter to set',
          message: 'This tab has no filter widget that can show these values.',
          autoClose: 4000,
        });
        return;
      }
      applyActions({ actions: { filters: [], figure_mutations: [] }, resolved });
      notifications.show({
        color: 'teal',
        title: 'Filters applied',
        message: resolved.map((r) => r.description).join(' · '),
        autoClose: 4000,
      });
    },
    [metadata, sameTab, applyActions],
  );

  return useMemo(
    () => ({ onOpenComponent, onApplyFilters, canApplyFilters }),
    [onOpenComponent, onApplyFilters, canApplyFilters],
  );
}
