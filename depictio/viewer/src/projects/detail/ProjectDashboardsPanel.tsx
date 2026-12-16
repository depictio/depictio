import React, { useEffect, useMemo, useState } from 'react';
import { Anchor, Group, Stack, Text } from '@mantine/core';
import { Icon } from '@iconify/react';
import { ArrowUpRight, LayoutDashboard, Layers } from 'lucide-react';
import { listDashboards, fetchProject, appUrl } from 'depictio-react-core';
import type { DashboardListEntry, ProjectListEntry } from 'depictio-react-core';

import { STROKE, useGlassPages } from '../../chrome/variants/glass/pages';
import { coerceString, isImagePath, resolveAssetUrl } from '../../dashboards/lib/format';
import { ProjectPart } from './ProjectPart';
import { useCurrentUser } from '../../hooks/useCurrentUser';
import CopyOf from '../../dashboards/CopyOf';
import CopyScopeControl from '../../dashboards/CopyScopeControl';
import {
  copyLabel,
  curatorsByProject,
  isOthersCopy,
  readCopyScope,
  writeCopyScope,
} from '../../dashboards/lib/copies';
import type { CopyScope } from '../../dashboards/lib/copies';

interface DashboardRow {
  id: string;
  title: string;
  subtitle?: string;
  tabs: number;
  lastSaved?: string;
  /** The list entry, for the "Copy of" mark. */
  entry: DashboardListEntry;
  /** The dashboard's own icon (an Iconify id or an image path) and colour. */
  icon: string;
  iconColor?: string;
}

/** The dashboard's icon as it shows on its card: an image path as an image,
 *  anything else as an Iconify glyph in the dashboard's colour. */
const DashboardGlyph: React.FC<{ row: DashboardRow; size: number }> = ({ row, size }) =>
  isImagePath(row.icon) ? (
    <img
      src={appUrl(resolveAssetUrl(row.icon))}
      alt=""
      width={size}
      height={size}
      style={{ objectFit: 'contain' }}
    />
  ) : (
    <Icon
      icon={row.icon}
      width={size}
      height={size}
      color={row.iconColor ? `var(--mantine-color-${row.iconColor}-6)` : undefined}
      aria-hidden
    />
  );

/** The project's dashboards (main tabs, with their tab count), each a link
 *  to the viewer, as the page's collapsible Dashboards part. */
export const ProjectDashboardsPanel: React.FC<{ projectId: string }> = ({ projectId }) => {
  const glass = useGlassPages();
  const [all, setAll] = useState<DashboardListEntry[] | null>(null);
  const [projects, setProjects] = useState<ProjectListEntry[]>([]);
  const { user } = useCurrentUser();
  // Others' copies (#1584): shared with the dashboards page for the session.
  const [copyScope, setCopyScopeState] = useState<CopyScope>(readCopyScope);
  const setCopyScope = (scope: CopyScope) => {
    writeCopyScope(scope);
    setCopyScopeState(scope);
  };

  useEffect(() => {
    let live = true;
    Promise.all([
      listDashboards(true),
      // Its owners and editors decide whose copies count as the project's own.
      fetchProject(projectId, { skipEnrichment: true }).then((r) => r.project).catch(() => null),
    ])
      .then(([d, p]) => {
        if (!live) return;
        setProjects(p ? [p] : []);
        setAll(d);
      })
      .catch(() => {
        if (live) setAll([]);
      });
    return () => {
      live = false;
    };
  }, [projectId]);

  const copyCtx = useMemo(
    () => ({ currentUserEmail: user?.email ?? null, curators: curatorsByProject(projects) }),
    [user, projects],
  );
  const othersCount = useMemo(
    () =>
      (all ?? []).filter(
        (d) =>
          String(d.project_id ?? '') === projectId &&
          !d.parent_dashboard_id &&
          isOthersCopy(d, copyCtx),
      ).length,
    [all, projectId, copyCtx],
  );

  const rows = useMemo<DashboardRow[]>(() => {
    const mine = (all ?? []).filter((d) => String(d.project_id ?? '') === projectId);
    const childCount = new Map<string, number>();
    mine.forEach((d) => {
      if (d.parent_dashboard_id) {
        const p = String(d.parent_dashboard_id);
        childCount.set(p, (childCount.get(p) ?? 0) + 1);
      }
    });
    return mine
      .filter((d) => !d.parent_dashboard_id)
      .filter((d) => copyScope === 'all' || !isOthersCopy(d, copyCtx))
      .map((d) => ({
        entry: d,
        id: d.dashboard_id,
        title: d.title || 'Untitled dashboard',
        subtitle: d.subtitle || undefined,
        tabs: 1 + (childCount.get(d.dashboard_id) ?? 0),
        lastSaved: typeof d.last_saved_ts === 'string' ? d.last_saved_ts.slice(0, 16) : undefined,
        icon: coerceString(d.icon, 'mdi:view-dashboard'),
        iconColor: coerceString(d.icon_color, '') || undefined,
      }))
      .sort((a, b) => a.title.localeCompare(b.title));
  }, [all, projectId, copyScope, copyCtx]);

  // Nothing until the list arrives, so the page does not flash "none".
  if (all === null) return null;

  const summary = `${rows.length} dashboard${rows.length === 1 ? '' : 's'}`;
  const empty = (
    <Text size="sm" c="dimmed" data-testid="project-dashboards-empty">
      No dashboard is built on this project yet.
    </Text>
  );

  return (
    <ProjectPart id="dashboards" icon={LayoutDashboard} title="Dashboards" summary={summary}>
      <div data-testid="project-dashboards">
        <CopyScopeControl scope={copyScope} othersCount={othersCount} onChange={setCopyScope} />
        {!rows.length ? (
          empty
        ) : glass ? (
          <div className="pd-wf-grid">
            {rows.map((r) => (
              <a
                key={r.id}
                className="pd-wf-card pd-dash-card"
                href={appUrl(`/dashboard/${r.id}`)}
                data-testid="project-dashboard-link"
              >
                <span className="pd-wf-chip">
                  <DashboardGlyph row={r} size={22} />
                </span>
                <span className="pd-wf-body">
                  <span className="pd-wf-name">{r.title}</span>
                  {r.subtitle && <span className="pd-wf-meta">{r.subtitle}</span>}
                  {copyLabel(r.entry) && (
                    // The whole card is a link, so the source is named, not linked.
                    <span className="pd-wf-meta" data-testid="copy-of">
                      Copy of {copyLabel(r.entry)?.title}
                    </span>
                  )}
                  <span className="pd-wf-meta">
                    <Layers size={13} strokeWidth={STROKE} aria-hidden />
                    {r.tabs} tab{r.tabs === 1 ? '' : 's'}
                    {r.lastSaved ? ` · saved ${r.lastSaved.replace('T', ' ')}` : ''}
                  </span>
                </span>
                <span className="pd-dash-open" aria-hidden>
                  <ArrowUpRight size={16} strokeWidth={STROKE} />
                </span>
              </a>
            ))}
          </div>
        ) : (
          <Stack gap="xs">
            {rows.map((r) => (
              <Group key={r.id} gap="xs" wrap="nowrap">
                <DashboardGlyph row={r} size={18} />
                <Anchor href={appUrl(`/dashboard/${r.id}`)} fw={600} data-testid="project-dashboard-link">
                  {r.title}
                </Anchor>
                <Text size="sm" c="dimmed" truncate>
                  {r.tabs} tab{r.tabs === 1 ? '' : 's'}
                  {r.subtitle ? ` · ${r.subtitle}` : ''}
                </Text>
                <CopyOf dashboard={r.entry} />
              </Group>
            ))}
          </Stack>
        )}
      </div>
    </ProjectPart>
  );
};
