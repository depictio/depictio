import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { deriveAnnotationGroups, sameGroups } from '../annotationGroups';
import type { DashboardAnnotations } from '../sessionAnnotations';
import type { BulkComputeOptions, InteractiveFilter } from '../api';
import type { GroupSummaryRow } from '../components/interactive/ActiveFilterSummary';
import {
  CARDS_DEFAULT,
  COLOR_BY_NONE,
  groupsRenderPayload,
  groupsToFilters,
  labelGroupKey,
  readSelectionGroups,
  uniqueGroupName,
  writeSelectionGroups,
  type ColorByState,
  type LabelStyle,
  type LabelStyles,
  type GroupingDisplay,
  type GroupRenderDef,
  type SelectionGroup,
} from '../selectionGroups';

/**
 * Per-dashboard selection-group state, shared verbatim by the viewer and
 * editor roots so both apps see the same groups (they share the localStorage
 * key). Groups are annotation state: they sit *next to* the filter list, and
 * the roots compose `groupFilters` into the fetch-bound list themselves.
 *
 * One grouping source at a time (#1613): `groups` are the labels of the active
 * label column, derived from it. Hand-made groups are labels of the "My
 * selections" column (`mySelections.ts`), written by the roots, not held here.
 * What this hook keeps is how each label looks (colour, filter toggle), by
 * `labelGroupKey`, so a column picked again is as it was left.
 */
export interface SelectionGroupsApi {
  /** The groups of the active label column. */
  groups: SelectionGroup[];
  /** Hand-made groups stored by an earlier version, not yet turned into labels
   *  of "My selections", or that could not be (no table, no values, over a
   *  budget). They keep filtering as they were. */
  legacyGroups: SelectionGroup[];
  /** How each label group looks, kept while its column is not the source. */
  labelStyles: LabelStyles;
  /** Dashboard-global "Color by": nothing, the saved groups, or a column. */
  colorBy: ColorByState;
  /** Global "compare groups in cards" toggle. */
  compareInCards: boolean;
  /** Overlay ("color") vs small-multiples ("facet") display of the override. */
  displayMode: GroupingDisplay;
  /** Whether ungrouped rows render as gray "Other" in groups mode. */
  showOther: boolean;
  /** Whether card comparisons include the "All rows" reference entry. */
  showOverall: boolean;
  /** Whether analysis mode is armed. Lives here, with the groups, because a
   *  tab switch is a full page navigation: local state would drop the mode on
   *  every tab the groups themselves survive into. */
  analysisArmed: boolean;
  /** Set (or keep) the colour and filter toggle a label group starts with. */
  setLabelStyle: (columnId: string, label: string, style: Partial<LabelStyle>) => void;
  /** Drop what is remembered of a label (its group was deleted for good). */
  forgetLabelStyle: (columnId: string, label: string) => void;
  /** The earlier groups `ids` are now labels (not yet kept for good): they stop
   *  filtering and drawing, and how they looked is remembered. The other earlier
   *  groups are left as they are. They stay in storage until `releaseLegacy`,
   *  so a reload before the labels are saved converts them again. */
  adoptLegacy: (styles: LabelStyles, ids: readonly string[]) => void;
  /** The labels of the adopted groups are saved: drop those groups from storage. */
  releaseLegacy: () => void;
  /** Patch a group's color (a label's name is renamed in its column, not here). */
  updateGroup: (id: string, patch: { name?: string; color?: string }) => void;
  /** Remove a group from the analysis. A label group is hidden until its column
   *  is picked again, unless `hide` is false (its label is gone for good). */
  deleteGroup: (id: string, opts?: { hide?: boolean }) => void;
  toggleGroupFilter: (id: string) => void;
  /** Replace the groups derived from session annotations with those of
   *  `annotations` (null: none); a label keeps its colour and filter toggle,
   *  also across a switch to another column and back. A no-op when nothing changes. */
  syncAnnotationGroups: (annotations: DashboardAnnotations | null) => void;
  /** Turn off every group's filter participation (dashboard "Reset all"). */
  deactivateAllGroupFilters: () => void;
  /** Back to defaults for every analysis mode (coloring, display, card
   *  comparison), for saved and label groups alike: the panel also unpicks the
   *  label column, and label groups hidden with their × come back. Saved groups,
   *  their filter toggles and the labels themselves are kept — deleting data
   *  stays an explicit per-group action. */
  resetAnalysis: () => void;
  setColorBy: (next: ColorByState) => void;
  setCompareInCards: (on: boolean) => void;
  setDisplayMode: (mode: GroupingDisplay) => void;
  setShowOther: (on: boolean) => void;
  setShowOverall: (on: boolean) => void;
  setAnalysisArmed: (on: boolean) => void;
  /** Projection of filter-active groups into dashboard filters (memoised). */
  groupFilters: InteractiveFilter[];
  /** Render-payload shape for the figure endpoint (memoised). */
  renderGroups: GroupRenderDef[];
  /** Filter-active groups as removable rows for the active-filter summary
   *  (they narrow the data like any filter but live outside the filter list,
   *  so they get their own rows instead of riding onFilterChange). */
  summaryRows: GroupSummaryRow[];
  /** ``bulkComputeCards`` options while "Compare groups in cards" is live,
   *  ``undefined`` otherwise — so effects keyed on it don't refire on group
   *  edits while the comparison is off. */
  bulkOptions: BulkComputeOptions | undefined;
}

/** One storage read resolved against the defaults, shared by the mount-time
 *  initialisers and the switch-dashboards re-hydration below so the two can't
 *  disagree on what "no stored payload" means. */
function hydrate(dashboardId: string | undefined) {
  const stored = dashboardId ? readSelectionGroups(dashboardId) : null;
  const all = stored?.groups ?? [];
  return {
    groups: all.filter((g) => g.annotationColumnId),
    legacy: all.filter((g) => !g.annotationColumnId),
    labelStyles: stored?.labelStyles ?? {},
    colorBy: stored?.colorBy ?? COLOR_BY_NONE,
    // null: never chosen, so the default (on) applies and nothing is stored.
    cardsChoice: stored?.compareInCards ?? null,
    displayMode: stored?.displayMode ?? ('color' as GroupingDisplay),
    showOther: stored?.showOther ?? true,
    showOverall: stored?.showOverall ?? true,
    analysisArmed: stored?.analysisArmed ?? false,
    hiddenLabels: stored?.hiddenLabels ?? [],
  };
}

export function useSelectionGroups(dashboardId: string | undefined): SelectionGroupsApi {
  // Lazily read once (per-state lazy initialisers would each re-parse the same
  // localStorage payload).
  const [initial] = useState(() => hydrate(dashboardId));
  const [groups, setGroups] = useState<SelectionGroup[]>(initial.groups);
  const [legacyGroups, setLegacyGroups] = useState<SelectionGroup[]>(initial.legacy);
  // Earlier groups already turned into labels, kept in storage until those
  // labels are durable (see `releaseLegacy`).
  const [adoptedLegacy, setAdoptedLegacy] = useState<SelectionGroup[]>([]);
  const legacyRef = useRef(legacyGroups);
  legacyRef.current = legacyGroups;
  const [labelStyles, setLabelStyles] = useState<LabelStyles>(initial.labelStyles);
  const [colorBy, setColorByState] = useState<ColorByState>(initial.colorBy);
  const [cardsChoice, setCardsChoice] = useState<boolean | null>(initial.cardsChoice);
  const compareInCards = cardsChoice ?? CARDS_DEFAULT;
  const setCompareInCardsState = setCardsChoice;
  const [displayMode, setDisplayModeState] = useState<GroupingDisplay>(initial.displayMode);
  const [showOther, setShowOtherState] = useState<boolean>(initial.showOther);
  const [showOverall, setShowOverallState] = useState<boolean>(initial.showOverall);
  const [analysisArmed, setAnalysisArmedState] = useState<boolean>(initial.analysisArmed);
  const [hiddenLabels, setHiddenLabels] = useState<string[]>(initial.hiddenLabels);
  // Read by the annotation sync, which must see a × at once: the group it
  // removed would otherwise be derived back before the state lands.
  const hiddenRef = useRef(hiddenLabels);
  hiddenRef.current = hiddenLabels;

  // Which dashboard id the current state actually reflects. The write-through
  // below must not run for a dashboardId the state hasn't been re-hydrated for
  // yet: on page load the id typically arrives one commit before the stored
  // values land in state, and writing (or key-removing, for all-default state)
  // in that window destroys the payload if the page reloads before the next
  // commit re-writes it. State rather than a ref so the write effect of the
  // pre-hydration commit still sees the old value.
  const [hydratedFor, setHydratedFor] = useState(dashboardId);

  // Re-hydrate when the mounted app switches dashboards under us.
  const idRef = useRef(dashboardId);
  useEffect(() => {
    if (idRef.current === dashboardId) return;
    idRef.current = dashboardId;
    const next = hydrate(dashboardId);
    setGroups(next.groups);
    setLegacyGroups(next.legacy);
    setAdoptedLegacy([]);
    setLabelStyles(next.labelStyles);
    setColorByState(next.colorBy);
    setCardsChoice(next.cardsChoice);
    setDisplayModeState(next.displayMode);
    setShowOtherState(next.showOther);
    setShowOverallState(next.showOverall);
    setAnalysisArmedState(next.analysisArmed);
    setHiddenLabels(next.hiddenLabels);
    setHydratedFor(dashboardId);
  }, [dashboardId]);

  // Write-through: any state change lands in storage so a reload (or the
  // sibling viewer/editor app) picks it up.
  useEffect(() => {
    if (!dashboardId || hydratedFor !== dashboardId) return;
    writeSelectionGroups(
      dashboardId,
      [...legacyGroups, ...adoptedLegacy, ...groups],
      colorBy,
      cardsChoice,
      displayMode,
      showOther,
      showOverall,
      analysisArmed,
      hiddenLabels,
      labelStyles,
    );
  }, [
    dashboardId,
    hydratedFor,
    groups,
    legacyGroups,
    adoptedLegacy,
    labelStyles,
    colorBy,
    cardsChoice,
    displayMode,
    showOther,
    showOverall,
    analysisArmed,
    hiddenLabels,
  ]);

  const groupsRef = useRef(groups);
  groupsRef.current = groups;

  // What each label group looks like is remembered as it changes (a colour
  // pick, a filter toggle), so picking its column again restores it.
  useEffect(() => {
    setLabelStyles((prev) => {
      let next = prev;
      for (const g of groups) {
        if (!g.annotationColumnId) continue;
        const key = labelGroupKey(g.annotationColumnId, g.annotationLabel ?? g.name);
        const seen = prev[key];
        if (
          seen &&
          seen.color === g.color &&
          seen.filterActive === g.filterActive &&
          seen.createdAt === g.createdAt
        ) {
          continue;
        }
        if (next === prev) next = { ...prev };
        next[key] = { color: g.color, filterActive: g.filterActive, createdAt: g.createdAt };
      }
      return next;
    });
  }, [groups]);

  const setLabelStyle = useCallback(
    (columnId: string, label: string, style: Partial<LabelStyle>) => {
      const key = labelGroupKey(columnId, label);
      setLabelStyles((prev) => {
        const before = prev[key];
        return {
          ...prev,
          [key]: {
            color: style.color ?? before?.color ?? '',
            filterActive: style.filterActive ?? before?.filterActive ?? false,
            ...(before?.createdAt !== undefined ? { createdAt: before.createdAt } : {}),
          },
        };
      });
    },
    [],
  );

  const forgetLabelStyle = useCallback((columnId: string, label: string) => {
    const key = labelGroupKey(columnId, label);
    setLabelStyles((prev) => {
      if (!(key in prev)) return prev;
      const { [key]: _gone, ...rest } = prev;
      return rest;
    });
  }, []);

  const adoptLegacy = useCallback((styles: LabelStyles, ids: readonly string[]) => {
    if (ids.length === 0) return;
    const taken = new Set(ids);
    // Read from the ref, not inside an updater: updaters must stay pure.
    const adopted = legacyRef.current.filter((g) => taken.has(g.id));
    setLabelStyles((prev) => ({ ...prev, ...styles }));
    if (adopted.length === 0) return;
    setLegacyGroups((prev) => prev.filter((g) => !taken.has(g.id)));
    setAdoptedLegacy((was) => [...was.filter((g) => !taken.has(g.id)), ...adopted]);
  }, []);

  const releaseLegacy = useCallback(() => setAdoptedLegacy((prev) => (prev.length > 0 ? [] : prev)), []);

  const updateGroup = useCallback((id: string, patch: { color?: string }) => {
    const color = patch.color;
    if (!color) return;
    setGroups((prev) => prev.map((g) => (g.id === id ? { ...g, color } : g)));
  }, []);

  const deleteGroup = useCallback((id: string, opts?: { hide?: boolean }) => {
    // A label group's × removes it from the analysis; for a column other than
    // "My selections" its label lives in the Metadata panel, which this does
    // not edit: the group is hidden until its label column is picked again.
    const target = groupsRef.current.find((g) => g.id === id);
    if (target?.annotationColumnId && opts?.hide !== false) {
      const key = labelGroupKey(target.annotationColumnId, target.annotationLabel ?? target.name);
      if (!hiddenRef.current.includes(key)) {
        hiddenRef.current = [...hiddenRef.current, key];
        setHiddenLabels(hiddenRef.current);
      }
    }
    // Deleting the last group while coloring/comparing by groups leaves a
    // dangling mode; degrade rather than keep a stale toggle. The decision
    // reads the ref (updaters must stay pure under StrictMode); the removal
    // itself is a functional update so rapid deletes compose.
    if (groupsRef.current.filter((g) => g.id !== id).length === 0) {
      setColorByState((cb) => (cb.kind === 'groups' ? COLOR_BY_NONE : cb));
      setCompareInCardsState(false);
    }
    setGroups((prev) => prev.filter((g) => g.id !== id));
  }, []);

  const toggleGroupFilter = useCallback((id: string) => {
    const flip = (prev: SelectionGroup[]) =>
      prev.some((g) => g.id === id)
        ? prev.map((g) => (g.id === id ? { ...g, filterActive: !g.filterActive } : g))
        : prev;
    setGroups(flip);
    setLegacyGroups(flip);
  }, []);

  // Read by the sync, which must see a style set just before a label is written.
  const stylesRef = useRef(labelStyles);
  stylesRef.current = labelStyles;

  // The label column the last sync saw: picking a column (again) brings back
  // the label groups hidden from it. `undefined` until the first sync, so a
  // reload keeps what was hidden.
  const syncedColumnRef = useRef<string | null | undefined>(undefined);
  const syncAnnotationGroups = useCallback((annotations: DashboardAnnotations | null) => {
    const active = annotations?.activeColumnId ?? null;
    if (syncedColumnRef.current !== undefined && syncedColumnRef.current !== active) {
      if (hiddenRef.current.length > 0) {
        hiddenRef.current = [];
        setHiddenLabels([]);
      }
    }
    syncedColumnRef.current = active;
    // The stamp is taken outside the updater, which must stay pure.
    const now = Date.now();
    const hidden = new Set(hiddenRef.current);
    const styles = stylesRef.current;
    setGroups((prev) => {
      const next = deriveAnnotationGroups(annotations, prev, undefined, now, hidden, styles);
      return sameGroups(prev, next) ? prev : next;
    });
  }, []);

  const deactivateAllGroupFilters = useCallback(() => {
    const off = (prev: SelectionGroup[]) =>
      prev.some((g) => g.filterActive) ? prev.map((g) => ({ ...g, filterActive: false })) : prev;
    setGroups(off);
    setLegacyGroups(off);
  }, []);

  const resetAnalysis = useCallback(() => {
    // The label column is unpicked by the caller (it lives in the annotations),
    // which brings back what was hidden from it on the next pick.
    hiddenRef.current = [];
    setHiddenLabels([]);
    setColorByState(COLOR_BY_NONE);
    setCardsChoice(null);
    setDisplayModeState('color');
    setShowOtherState(true);
    setShowOverallState(true);
  }, []);

  // Earlier hand-made groups keep filtering and colouring until they are
  // turned into labels (or when the labels cannot be read to do so).
  const effective = useMemo(
    () => (legacyGroups.length > 0 ? [...legacyGroups, ...groups] : groups),
    [legacyGroups, groups],
  );
  const groupFilters = useMemo(() => groupsToFilters(effective), [effective]);
  const renderGroups = useMemo(() => groupsRenderPayload(effective), [effective]);

  const summaryRows = useMemo<GroupSummaryRow[]>(
    () =>
      effective
        .filter((g) => g.filterActive)
        .map((g) => ({
          id: g.id,
          name: g.name,
          color: g.color,
          count: g.values.length,
          onClear: () => toggleGroupFilter(g.id),
        })),
    [effective, toggleGroupFilter],
  );

  const bulkOptions = useMemo<BulkComputeOptions | undefined>(
    () =>
      // Only while colouring by groups: under a column, cards comparing
      // selection groups beside figures grouped by another column would put two
      // grouping semantics on screen at once, and with no colouring there is
      // nothing to break down. The switch keeps its value meanwhile.
      compareInCards && colorBy.kind === 'groups' && renderGroups.length > 0
        ? { groups: renderGroups, compareGroups: true, showOther, showOverall }
        : undefined,
    [compareInCards, colorBy.kind, renderGroups, showOther, showOverall],
  );

  return useMemo(
    () => ({
      groups,
      legacyGroups,
      labelStyles,
      colorBy,
      compareInCards,
      displayMode,
      showOther,
      showOverall,
      analysisArmed,
      setLabelStyle,
      forgetLabelStyle,
      adoptLegacy,
      releaseLegacy,
      updateGroup,
      deleteGroup,
      toggleGroupFilter,
      syncAnnotationGroups,
      deactivateAllGroupFilters,
      resetAnalysis,
      // React state setters are identity-stable — expose them directly.
      setColorBy: setColorByState,
      setCompareInCards: setCompareInCardsState,
      setDisplayMode: setDisplayModeState,
      setShowOther: setShowOtherState,
      setShowOverall: setShowOverallState,
      setAnalysisArmed: setAnalysisArmedState,
      groupFilters,
      renderGroups,
      summaryRows,
      bulkOptions,
    }),
    [
      groups,
      legacyGroups,
      labelStyles,
      colorBy,
      compareInCards,
      displayMode,
      showOther,
      showOverall,
      analysisArmed,
      setLabelStyle,
      forgetLabelStyle,
      adoptLegacy,
      releaseLegacy,
      updateGroup,
      deleteGroup,
      toggleGroupFilter,
      syncAnnotationGroups,
      deactivateAllGroupFilters,
      resetAnalysis,
      groupFilters,
      renderGroups,
      summaryRows,
      bulkOptions,
    ],
  );
}

export default useSelectionGroups;
