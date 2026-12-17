import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Accordion,
  Anchor,
  Badge,
  Button,
  Center,
  Group,
  Paper,
  Space,
  Stack,
  Text,
  Title,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import type { DashboardListEntry, ProjectListEntry } from 'depictio-react-core';
import { parseTemplateOrigin } from 'depictio-react-core';
import { useListingAccents } from '../lib/useListingAccents';
import { useGlassPages } from '../chrome/variants/glass/pages';

import DashboardsToolbar from './DashboardsToolbar';
import CopyScopeControl from './CopyScopeControl';
import {
  curatorsByProject,
  isOthersCopy,
  readCopyScope,
  writeCopyScope,
} from './lib/copies';
import type { CopyScope } from './lib/copies';
import SharedViewBanner from '../components/listing/SharedViewBanner';
import type { SharedViewScope } from '../components/listing/SharedViewBanner';
import { listingUrl } from '../lib/listingUrl';
import DashboardThumbnailView from './views/DashboardThumbnailView';
import DashboardTableView, { useDashboardTableColumns } from './views/DashboardTableView';
import TableDisplayMenu from '../components/TableDisplayMenu';
import { DEFAULT_DENSITY, useDashboardViewPrefs } from './hooks/useDashboardViewPrefs';
import type { ViewMode } from './hooks/useDashboardViewPrefs';
import { useDashboardFilters } from './hooks/useDashboardFilters';
import { useDashboardPinsAndRecents } from './hooks/useDashboardPinsAndRecents';
import {
  type GroupedDashboards,
  groupByParent,
  projectNameLookup,
  projectTemplateLookup,
} from './lib/splitDefaultSections';

interface DashboardsListProps {
  dashboards: DashboardListEntry[];
  projects: ProjectListEntry[];
  currentUserEmail: string | null;
  /** Deployment default for the view mode, from the auth round-trip. It only
   *  reaches someone who never picked a view themselves. */
  defaultView?: ViewMode | null;
  /** When true, pin button is rendered but disabled. Public/demo deployments
   *  pass this so anon visitors don't accumulate per-browser preferences that
   *  bleed across visitor sessions. */
  pinDisabled?: boolean;
  onView: (d: DashboardListEntry) => void;
  onEdit: (d: DashboardListEntry) => void;
  onDelete: (d: DashboardListEntry) => void;
  onDuplicate: (d: DashboardListEntry) => void;
  onExport: (d: DashboardListEntry) => void;
  onCreateClick: () => void;
  onBulkExport: (dashboards: DashboardListEntry[]) => void;
  onBulkDelete: (dashboards: DashboardListEntry[]) => void;
}

const RECENTS_VISIBLE_CAP = 8;

export interface CategoryInfo {
  label: string;
  color: string;
}

/** The default sections' hues on a Glass page. The page's own colour goes to
 *  the dashboards you own, the rest take calm, distinct hues; Public matches
 *  the globe on the Visibility tag, and no section borrows the Projects teal. */
const GLASS_SECTION_INK: Record<string, string> = {
  owned: 'var(--mantine-primary-color-filled)',
  accessed: 'var(--mantine-color-indigo-5)',
  public: 'var(--mantine-color-cyan-6)',
  nfcore: 'var(--mantine-color-green-6)',
  demo: 'var(--mantine-color-pink-5)',
};

const SectionHeader: React.FC<{
  icon: string;
  color: string;
  label: string;
  count: number;
}> = ({ icon, color, label, count }) => (
  <Group gap="xs">
    <Icon icon={icon} width={18} color={color} />
    <Text size="lg" fw={700}>
      {label} ({count})
    </Text>
  </Group>
);

/** Empty placeholder shown when a section ("Owned", "Public", ...) has no
 *  dashboards matching the current filters. Mirrors the section's icon/color
 *  so the user sees *which* bucket is empty at a glance. */
const EmptySectionCard: React.FC<{
  icon: string;
  color: string;
  label: string;
}> = ({ icon, color, label }) => (
  <Paper withBorder radius="md" p="lg">
    <Group justify="center" gap="md" wrap="nowrap">
      <div
        style={{
          width: 48,
          height: 48,
          borderRadius: '50%',
          background: 'var(--mantine-color-default-hover)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          flexShrink: 0,
        }}
      >
        <Icon icon={icon} width={26} color={color} />
      </div>
      <Stack gap={2} style={{ minWidth: 0 }}>
        <Text fw={600}>No {label.toLowerCase()} dashboards</Text>
        <Text c="dimmed" size="sm">
          Dashboards in this group will appear here once they exist.
        </Text>
      </Stack>
    </Group>
  </Paper>
);

// Custom chevron with a fixed-size wrapper so the rotation transform doesn't
// shift the bounding box between open/closed states.
const FIXED_CHEVRON = (
  <span
    style={{
      display: 'inline-flex',
      width: 18,
      height: 18,
      alignItems: 'center',
      justifyContent: 'center',
    }}
  >
    <Icon icon="tabler:chevron-right" width={18} />
  </span>
);

const ACCORDION_STYLES = {
  chevron: {
    transition: 'transform 200ms ease',
    '&[data-rotate]': {
      transform: 'rotate(90deg)',
    },
  },
};

const DashboardsList: React.FC<DashboardsListProps> = ({
  dashboards,
  projects,
  currentUserEmail,
  defaultView,
  pinDisabled = false,
  onView,
  onEdit,
  onDelete,
  onDuplicate,
  onExport,
  onCreateClick,
  onBulkExport,
  onBulkDelete,
}) => {
  const accent = useListingAccents('dashboards');
  const glass = useGlassPages();
  const projectNames = useMemo(() => projectNameLookup(projects), [projects]);
  // Per-project template_origin so the cards can render a TemplateChip
  // without re-fetching the project. Only populated for projects that were
  // instantiated from a template (`projectTemplateLookup` omits the rest).
  const projectTemplates = useMemo(
    () => projectTemplateLookup(projects),
    [projects],
  );
  const {
    prefs,
    arrivedScoped,
    setView,
    setGroupBy,
    setSortBy,
    setSearch,
    setFilters,
    setDensity,
    setOnlyPinned,
    setCardsPerRow,
    setCardBadges,
    clearFilters,
  } = useDashboardViewPrefs(defaultView);
  const { pinnedIds, recents, togglePin } = useDashboardPinsAndRecents();
  // Table mode always passes the section mapping, so Category is offered.
  const tableColumns = useDashboardTableColumns(true);

  const filterCtx = useMemo(
    () => ({ projectNames, projectTemplates, currentUserEmail }),
    [projectNames, projectTemplates, currentUserEmail],
  );

  // Others' copies (#1584): by default my dashboards and the project's
  // originals; the choice is kept for the session.
  const [copyScope, setCopyScopeState] = useState<CopyScope>(readCopyScope);
  const setCopyScope = useCallback((scope: CopyScope) => {
    writeCopyScope(scope);
    setCopyScopeState(scope);
  }, []);
  const copyCtx = useMemo(
    () => ({ currentUserEmail, curators: curatorsByProject(projects) }),
    [currentUserEmail, projects],
  );
  const othersCopyIds = useMemo(
    () =>
      new Set(
        dashboards
          .filter((d) => d.is_main_tab !== false && isOthersCopy(d, copyCtx))
          .map((d) => String(d.dashboard_id)),
      ),
    [dashboards, copyCtx],
  );
  const listed = useMemo(
    () =>
      copyScope === 'all' || othersCopyIds.size === 0
        ? dashboards
        : dashboards.filter(
            (d) =>
              !othersCopyIds.has(String(d.dashboard_id)) &&
              !othersCopyIds.has(String(d.parent_dashboard_id ?? '')),
          ),
    [dashboards, copyScope, othersCopyIds],
  );

  const {
    sections: rawSections,
    totalAfterSearch,
    totalMatching,
    totalDashboards,
  } = useDashboardFilters(listed, prefs, filterCtx);
  const sections = useMemo(
    () =>
      glass
        ? rawSections.map((s) =>
            GLASS_SECTION_INK[s.key] ? { ...s, iconColor: GLASS_SECTION_INK[s.key] } : s,
          )
        : rawSections,
    [glass, rawSections],
  );

  // A link can name a project by id (what the share button emits) or by name
  // (what a person types). Swap any name that resolves onto its id once the
  // projects have loaded, so the toolbar's Project dropdown shows the chip
  // selected rather than a stray unknown value. Idempotent: after the swap
  // the entry is an id and matches nothing here.
  useEffect(() => {
    if (prefs.filters.projects.length === 0 || projectNames.size === 0) return;
    const byName = new Map<string, string>();
    for (const [id, name] of projectNames) byName.set(name.toLowerCase(), id);
    let changed = false;
    const resolved = prefs.filters.projects.map((value) => {
      if (projectNames.has(value)) return value;
      const id = byName.get(value.toLowerCase());
      if (!id) return value;
      changed = true;
      return id;
    });
    if (changed) setFilters({ ...prefs.filters, projects: resolved });
  }, [prefs.filters, projectNames, setFilters]);

  // Build the project / owner option lists for the toolbar dropdowns from the
  // currently-loaded dashboards (cheap, no extra fetch).
  const projectOptions = useMemo(() => {
    const seen = new Map<string, string>();
    for (const d of dashboards) {
      if (d.parent_dashboard_id) continue;
      if (!d.project_id) continue;
      const id = String(d.project_id);
      if (!seen.has(id)) {
        seen.set(id, projectNames.get(id) ?? id);
      }
    }
    return Array.from(seen.entries())
      .map(([value, label]) => ({ value, label }))
      .sort((a, b) => a.label.localeCompare(b.label));
  }, [dashboards, projectNames]);

  // Template options come from the projects the listed dashboards actually
  // belong to, so the dropdown never offers a pipeline that would filter down
  // to nothing. Each source contributes an "all pipelines" entry alongside its
  // individual pipelines.
  const templateOptions = useMemo(() => {
    const bySource = new Map<string, Set<string>>();
    for (const d of dashboards) {
      if (d.parent_dashboard_id) continue;
      const pid = d.project_id ? String(d.project_id) : '';
      if (!pid) continue;
      const parsed = parseTemplateOrigin(projectTemplates.get(pid));
      if (!parsed) continue;
      const pipelines = bySource.get(parsed.source) ?? new Set<string>();
      if (parsed.repo) pipelines.add(parsed.repo);
      bySource.set(parsed.source, pipelines);
    }
    const options: { value: string; label: string }[] = [];
    for (const source of Array.from(bySource.keys()).sort()) {
      const pipelines = Array.from(bySource.get(source) ?? []).sort();
      if (pipelines.length > 1) {
        options.push({ value: source, label: `${source} (all pipelines)` });
      }
      for (const repo of pipelines) {
        options.push({ value: `${source}/${repo}`, label: `${source} / ${repo}` });
      }
      if (pipelines.length === 0) options.push({ value: source, label: source });
    }
    return options;
  }, [dashboards, projectTemplates]);

  const workflowOptions = useMemo(() => {
    const set = new Set<string>();
    for (const d of dashboards) {
      if (d.parent_dashboard_id) continue;
      const wf = typeof d.workflow_system === 'string' ? d.workflow_system.trim() : '';
      if (wf && wf !== 'none') set.add(wf);
    }
    return Array.from(set)
      .sort()
      .map((value) => ({ value, label: value }));
  }, [dashboards]);

  const ownerOptions = useMemo(() => {
    const set = new Set<string>();
    for (const d of dashboards) {
      if (d.parent_dashboard_id) continue;
      const email = d.permissions?.owners?.[0]?.email;
      if (email) set.add(email);
    }
    return [
      { value: '__mine__', label: 'Mine' },
      ...Array.from(set)
        .sort()
        .map((email) => ({ value: email, label: email })),
    ];
  }, [dashboards]);

  // Pinned + Recently opened sections derive from the same filter pipeline
  // so the global search/filter still applies. Both are flat
  // GroupedDashboards[] piles rendered with the chosen view.
  const allGrouped = useMemo(() => groupByParent(dashboards), [dashboards]);
  const allGroupedById = useMemo(() => {
    const map = new Map<string, GroupedDashboards>();
    for (const g of allGrouped) {
      map.set(String(g.parent.dashboard_id), g);
    }
    return map;
  }, [allGrouped]);

  const filteredById = useMemo(() => {
    const set = new Set<string>();
    for (const s of sections) {
      for (const g of s.groups) set.add(String(g.parent.dashboard_id));
    }
    return set;
  }, [sections]);

  const pinnedGroups = useMemo<GroupedDashboards[]>(() => {
    const list: GroupedDashboards[] = [];
    for (const id of pinnedIds) {
      if (!filteredById.has(id)) continue;
      const g = allGroupedById.get(id);
      if (g) list.push(g);
    }
    return list;
  }, [pinnedIds, allGroupedById, filteredById]);

  const recentGroups = useMemo<GroupedDashboards[]>(() => {
    const list: GroupedDashboards[] = [];
    const seen = new Set<string>();
    for (const r of recents) {
      if (seen.has(r.id)) continue;
      if (pinnedIds.has(r.id)) continue;
      if (!filteredById.has(r.id)) continue;
      const g = allGroupedById.get(r.id);
      if (g) {
        list.push(g);
        seen.add(r.id);
      }
      if (list.length >= RECENTS_VISIBLE_CAP) break;
    }
    return list;
  }, [recents, pinnedIds, allGroupedById, filteredById]);

  // The "Favorites only" toolbar toggle filters every visible pile to just the
  // pinned items. Applied here (post `useDashboardFilters`) because pin state
  // lives outside the search/filter pipeline.
  const effectiveSections = useMemo(() => {
    if (!prefs.onlyPinned) return sections;
    return sections
      .map((s) => ({
        ...s,
        groups: s.groups.filter((g) =>
          pinnedIds.has(String(g.parent.dashboard_id)),
        ),
      }))
      .filter((s) => s.groups.length > 0);
  }, [sections, prefs.onlyPinned, pinnedIds]);

  const effectiveRecentGroups = useMemo(
    () => (prefs.onlyPinned ? [] : recentGroups),
    [prefs.onlyPinned, recentGroups],
  );

  // Map each visible dashboard ID to its section's label/color so list & table
  // views can render a Category column without re-deriving from the raw groupBy
  // (the source of truth lives in `useDashboardFilters`).
  const categoryById = useMemo(() => {
    const map = new Map<string, CategoryInfo>();
    for (const s of effectiveSections) {
      for (const g of s.groups) {
        map.set(String(g.parent.dashboard_id), {
          label: s.label,
          color: s.iconColor,
        });
      }
    }
    return map;
  }, [effectiveSections]);

  // Flat ordered list for list/table views: pinned items first (so the user's
  // "promote" intent survives flattening), then everything else in section
  // order. Each id appears at most once.
  const flatOrderedGroups = useMemo<GroupedDashboards[]>(() => {
    const seen = new Set<string>();
    const list: GroupedDashboards[] = [];
    for (const g of pinnedGroups) {
      const id = String(g.parent.dashboard_id);
      if (seen.has(id)) continue;
      list.push(g);
      seen.add(id);
    }
    for (const s of effectiveSections) {
      for (const g of s.groups) {
        const id = String(g.parent.dashboard_id);
        if (seen.has(id)) continue;
        list.push(g);
        seen.add(id);
      }
    }
    return list;
  }, [pinnedGroups, effectiveSections]);

  // Default-open accordion sections (Thumbnails view only). Re-applies on the
  // emptiness signature change AND on groupBy change (section keys flip
  // entirely so the prior open-set is stale). User toggles win until groupBy
  // changes again.
  const [openSections, setOpenSections] = useState<string[]>([]);
  const [userToggled, setUserToggled] = useState(false);
  useEffect(() => {
    setUserToggled(false);
  }, [prefs.groupBy]);

  const defaultOpenKeys = useMemo(() => {
    const keys: string[] = [];
    if (pinnedGroups.length > 0) keys.push('__pinned__');
    if (effectiveRecentGroups.length > 0) keys.push('__recent__');
    for (const s of effectiveSections) {
      if (s.groups.length > 0) keys.push(s.key);
    }
    return keys;
  }, [pinnedGroups.length, effectiveRecentGroups.length, effectiveSections]);
  const defaultOpenSig = defaultOpenKeys.join('|');

  useEffect(() => {
    if (userToggled) return;
    if (dashboards.length === 0) return;
    setOpenSections(defaultOpenSig ? defaultOpenSig.split('|') : []);
  }, [userToggled, dashboards.length, defaultOpenSig]);

  // One Set shared by every card, rebuilt only when the selection changes, so
  // the memoised renderer below doesn't churn on each render.
  const visibleCardBadges = useMemo(
    () => new Set(prefs.cardBadges),
    [prefs.cardBadges],
  );

  // Renderer for the thumbnails view (used inside accordion sections).
  const renderThumbnailsFor = useCallback(
    (groups: GroupedDashboards[]) => (
      <DashboardThumbnailView
        groups={groups}
        projectNames={projectNames}
        projectTemplates={projectTemplates}
        cardsPerRow={prefs.cardsPerRow}
        visibleBadges={visibleCardBadges}
        currentUserEmail={currentUserEmail}
        pinnedIds={pinnedIds}
        pinDisabled={pinDisabled}
        onView={onView}
        onEdit={onEdit}
        onDelete={onDelete}
        onDuplicate={onDuplicate}
        onExport={onExport}
        onTogglePin={togglePin}
      />
    ),
    [
      projectNames,
      projectTemplates,
      prefs.cardsPerRow,
      visibleCardBadges,
      currentUserEmail,
      pinnedIds,
      pinDisabled,
      onView,
      onEdit,
      onDelete,
      onDuplicate,
      onExport,
      togglePin,
    ],
  );

  // Bare empty state when the user has no dashboards at all.
  if (dashboards.length === 0) {
    return (
      <Center mih={400}>
        <Stack align="center" gap="md">
          <Icon
            icon="material-symbols:dashboard-outline"
            width={48}
            color="var(--mantine-color-dimmed)"
          />
          <Title order={4}>No dashboards yet</Title>
          <Text c="dimmed">
            Create your first dashboard or import an existing one.
          </Text>
          <Button leftSection={<Icon icon="mdi:plus" width={14} />} onClick={onCreateClick}>
            New dashboard
          </Button>
        </Stack>
      </Center>
    );
  }

  const noResults = totalAfterSearch === 0 && prefs.search.trim().length > 0;

  // What the shared link narrowed to, spelled out for the banner. Only the
  // filters that hide rows appear here — view mode and sort order travel in
  // the URL too, but they change nothing about *what* the recipient sees.
  const scopeChips: SharedViewScope[] = [];
  const dropFrom = (key: 'templates' | 'projects' | 'workflows' | 'owners', value: string) =>
    setFilters({
      ...prefs.filters,
      [key]: prefs.filters[key].filter((v) => v !== value),
    });
  for (const value of prefs.filters.templates) {
    const opt = templateOptions.find((o) => o.value === value);
    scopeChips.push({
      key: `t:${value}`,
      label: opt?.label ?? value,
      onRemove: () => dropFrom('templates', value),
    });
  }
  for (const id of prefs.filters.projects) {
    scopeChips.push({
      key: `p:${id}`,
      label: projectNames.get(id) ?? id,
      onRemove: () => dropFrom('projects', id),
    });
  }
  for (const value of prefs.filters.workflows) {
    scopeChips.push({
      key: `w:${value}`,
      label: value,
      onRemove: () => dropFrom('workflows', value),
    });
  }
  for (const owner of prefs.filters.owners) {
    scopeChips.push({
      key: `o:${owner}`,
      label: owner === '__mine__' ? 'Mine' : owner,
      onRemove: () => dropFrom('owners', owner),
    });
  }
  if (prefs.filters.visibility !== 'all') {
    scopeChips.push({
      key: 'v',
      label: prefs.filters.visibility === 'public' ? 'Public only' : 'Private only',
      onRemove: () => setFilters({ ...prefs.filters, visibility: 'all' }),
    });
  }
  if (prefs.onlyPinned) {
    scopeChips.push({
      key: 'pinned',
      label: 'Favorites only',
      onRemove: () => setOnlyPinned(false),
    });
  }
  if (prefs.search.trim()) {
    scopeChips.push({
      key: 'q',
      label: `"${prefs.search.trim()}"`,
      onRemove: () => setSearch(''),
    });
  }

  // The same template scope reads just as well on the projects listing, and
  // "show me this pipeline" usually means both. One link per page was the
  // call, so the pages point at each other instead of the share button
  // offering a menu.
  const crossLink =
    prefs.filters.templates.length > 0
      ? {
          href: listingUrl('/projects', { template: prefs.filters.templates }),
          label: 'See the matching projects',
        }
      : undefined;

  const showBanner = arrivedScoped && scopeChips.length > 0;

  // Shared chrome: toolbar + optional banners + content.
  const chrome = (content: React.ReactNode) => (
    <Stack gap="md">
      <DashboardsToolbar
        prefs={prefs}
        projectOptions={projectOptions}
        ownerOptions={ownerOptions}
        templateOptions={templateOptions}
        workflowOptions={workflowOptions}
        matchingCount={totalMatching}
        showFilterChips={!showBanner}
        pinnedCount={pinnedGroups.length}
        pinDisabled={pinDisabled}
        setView={setView}
        setGroupBy={setGroupBy}
        setSortBy={setSortBy}
        setSearch={setSearch}
        setFilters={setFilters}
        setOnlyPinned={setOnlyPinned}
        setCardsPerRow={setCardsPerRow}
        setCardBadges={setCardBadges}
        clearFilters={clearFilters}
        tableDisplay={
          <TableDisplayMenu
            section="dashboards"
            density={prefs.density}
            defaultDensity={DEFAULT_DENSITY}
            onDensityChange={setDensity}
            columns={tableColumns}
          />
        }
      />

      <CopyScopeControl
        scope={copyScope}
        othersCount={othersCopyIds.size}
        onChange={setCopyScope}
      />

      {showBanner && (
        <SharedViewBanner
          scope={scopeChips}
          shown={totalMatching}
          total={totalDashboards}
          noun="dashboard"
          crossLink={crossLink}
          color={accent.tertiary}
          onClearAll={clearFilters}
        />
      )}

      {noResults ? (
        <Paper p="xl" radius="md" withBorder>
          <Stack align="center" gap="sm">
            <Icon
              icon="mdi:magnify-close"
              width={36}
              color="var(--mantine-color-dimmed)"
            />
            <Text fw={500}>No dashboards match your search</Text>
            <Text size="sm" c="dimmed">
              Try a different keyword or
              <Anchor component="button" onClick={clearFilters} ml={4}>
                clear filters
              </Anchor>
              .
            </Text>
            <Badge variant="light" color="gray" className="gp-tag-plain">
              Searched: <strong>"{prefs.search}"</strong>
            </Badge>
          </Stack>
        </Paper>
      ) : (
        content
      )}
    </Stack>
  );

  // Table mode flattens everything into a single section with a Category
  // column. Pinned items float to the top of the flat list.
  if (prefs.view === 'table') {
    if (flatOrderedGroups.length === 0 && !noResults) {
      return chrome(
        <Paper p="xl" radius="md" withBorder>
          <Text c="dimmed" ta="center">
            Nothing to show.
          </Text>
        </Paper>,
      );
    }

    const flatContent = (
        <DashboardTableView
          groups={flatOrderedGroups}
          projectNames={projectNames}
          currentUserEmail={currentUserEmail}
          pinnedIds={pinnedIds}
          pinDisabled={pinDisabled}
          density={prefs.density}
          columns={tableColumns}
          categoryById={categoryById}
          recents={recents}
          onView={onView}
          onEdit={onEdit}
          onDelete={onDelete}
          onDuplicate={onDuplicate}
          onExport={onExport}
          onTogglePin={togglePin}
          onBulkExport={(ids) => {
            const targets = ids
              .map((id) => allGroupedById.get(id)?.parent)
              .filter((d): d is DashboardListEntry => Boolean(d));
            onBulkExport(targets);
          }}
          onBulkDelete={(ids) => {
            const targets = ids
              .map((id) => allGroupedById.get(id)?.parent)
              .filter((d): d is DashboardListEntry => Boolean(d));
            onBulkDelete(targets);
          }}
        />
      );

    return chrome(flatContent);
  }

  // Thumbnails view keeps the accordion-per-section layout.
  const accordionItems: React.ReactNode[] = [];

  const pileSections: {
    key: string;
    icon: string;
    color: string;
    label: string;
    groups: GroupedDashboards[];
  }[] = [
    {
      key: '__pinned__',
      icon: 'mdi:star',
      color: 'var(--mantine-color-yellow-6)',
      label: 'Pinned',
      groups: pinnedGroups,
    },
    {
      key: '__recent__',
      icon: 'mdi:clock-outline',
      color: 'var(--mantine-color-violet-6)',
      label: 'Recently opened',
      groups: effectiveRecentGroups,
    },
  ];

  for (const pile of pileSections) {
    if (pile.groups.length === 0) continue;
    accordionItems.push(
      <Accordion.Item value={pile.key} key={pile.key}>
        <Accordion.Control>
          <SectionHeader
            icon={pile.icon}
            color={pile.color}
            label={pile.label}
            count={pile.groups.length}
          />
        </Accordion.Control>
        <Accordion.Panel>
          <Space h={10} />
          {renderThumbnailsFor(pile.groups)}
        </Accordion.Panel>
      </Accordion.Item>,
    );
  }

  for (const s of effectiveSections) {
    if (s.groups.length === 0 && (prefs.search.trim() || prefs.groupBy !== 'none')) {
      // When the user is searching or grouping, hide empty buckets entirely
      // — only default-section placeholders should remain visible.
      continue;
    }
    accordionItems.push(
      <Accordion.Item value={s.key} key={s.key}>
        <Accordion.Control>
          <SectionHeader
            icon={s.icon}
            color={s.iconColor}
            label={s.label}
            count={s.groups.length}
          />
        </Accordion.Control>
        <Accordion.Panel>
          <Space h={10} />
          {s.groups.length === 0 ? (
            <EmptySectionCard
              icon={s.icon}
              color={s.iconColor}
              label={s.label}
            />
          ) : (
            renderThumbnailsFor(s.groups)
          )}
        </Accordion.Panel>
      </Accordion.Item>,
    );
  }

  return chrome(
    <Accordion
      multiple
      value={openSections}
      onChange={(v) => {
        setUserToggled(true);
        setOpenSections(v as string[]);
      }}
      variant="default"
      chevronPosition="left"
      chevron={FIXED_CHEVRON}
      styles={ACCORDION_STYLES}
    >
      {accordionItems}
    </Accordion>,
  );
};

export default DashboardsList;
