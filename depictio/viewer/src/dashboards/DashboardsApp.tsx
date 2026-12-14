import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  ActionIcon,
  AppShell,
  Box,
  Button,
  Center,
  Group,
  Loader,
  Stack,
  Text,
  Title,
} from '@mantine/core';
import { useDisclosure } from '@mantine/hooks';
import { notifications } from '@mantine/notifications';
import { Icon } from '@iconify/react';

import { createDashboard, isInternalReadonly, deleteDashboard as apiDeleteDashboard, duplicateDashboard as apiDuplicateDashboard, editDashboard as apiEditDashboard, exportDashboardJson, importDashboardJson, listDashboards, listProjects, useBrandAccents, appUrl } from 'depictio-react-core';
import type {
  CreateDashboardInput,
  DashboardListEntry,
  EditDashboardInput,
  ImportDashboardOptions,
  ProjectListEntry,
} from 'depictio-react-core';

import { useCurrentUser } from '../hooks/useCurrentUser';
import { AppSidebar, LoadErrorCard } from '../chrome';
import TourButton from '../coach/TourButton';
import DashboardsList from './DashboardsList';
import type { ViewMode } from './hooks/useDashboardViewPrefs';
import CreateDashboardModal from './CreateDashboardModal';
import EditDashboardModal from './EditDashboardModal';
import DeleteDashboardModal from './DeleteDashboardModal';
import { recordOpen as recordDashboardOpen } from './lib/dashboardRecents';
import { usePageTitle } from '../branding';
import { GlassPage, useGlassPages } from '../chrome/variants/glass/pages';
import { Plus } from 'lucide-react';
import '../chrome/variants/glass/pages/listing.css';

/** Separate storage key from the in-dashboard tab sidebar
 *  (`tab-sidebar-collapsed:<familyId>`, see useSidebarOpen) so the management
 *  page keeps its own open/closed state. */
const SIDEBAR_KEY = 'dashboards-sidebar-collapsed';

function useDashboardsSidebar(): [boolean, () => void] {
  const [opened, setOpened] = useState<boolean>(() => {
    try {
      const raw = localStorage.getItem(SIDEBAR_KEY);
      if (raw == null) return true;
      return JSON.parse(raw) === false;
    } catch {
      return true;
    }
  });
  const toggle = useCallback(() => {
    setOpened((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(SIDEBAR_KEY, JSON.stringify(!next));
      } catch {
        /* ignore */
      }
      return next;
    });
  }, []);
  return [opened, toggle];
}

/** The backend sends the deployment's default view as a plain string, so an
 *  unknown value (a newer backend, a retired mode) falls back to the
 *  listing's own default rather than reaching the grid. */
function asViewMode(value: string | null): ViewMode | null {
  return value === 'thumbnails' || value === 'table' ? value : null;
}

const DashboardsApp: React.FC = () => {
  const accent = useBrandAccents();
  const [dashboards, setDashboards] = useState<DashboardListEntry[]>([]);
  const [projects, setProjects] = useState<ProjectListEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<{ error: unknown } | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  const [createOpened, { open: openCreate, close: closeCreate }] = useDisclosure(false);
  /** `?create_for_project=<id>`: a project page's "Create a dashboard" opens
   *  the dialog on that project. */
  const [requestedProjectId] = useState(() =>
    new URLSearchParams(window.location.search).get('create_for_project'),
  );
  const [editTarget, setEditTarget] = useState<DashboardListEntry | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<DashboardListEntry | null>(null);

  const [mobileOpened, { toggle: toggleMobile }] = useDisclosure(false);
  const [desktopOpened, toggleDesktop] = useDashboardsSidebar();
  const {
    user,
    isPublicMode,
    isDemoMode,
    dashboardsDefaultView,
    loading: authLoading,
  } = useCurrentUser();
  // Public/demo deployments refuse imports from visitors (temporary users):
  // user-supplied dashboard JSON would let them write into shared projects.
  // A signed-in user keeps the tab; the API (`refuse_visitor_import`) then
  // requires editor rights on the target project, as on any instance.
  // Fail closed while auth is loading so the import tab can't be reached on
  // the first frame before `/auth/me/optional` resolves.
  const importDisabled =
    authLoading || ((isPublicMode || isDemoMode) && (!user || Boolean(user.is_temporary)));
  // A visitor browsing read-only from an internal network (#1526) has no
  // account to create anything with: the server would refuse it.
  const readOnlyVisitor = !authLoading && !user && isInternalReadonly();

  usePageTitle('Dashboards');
  const glass = useGlassPages();

  useEffect(() => {
    setLoading(true);
    setLoadError(null);
    Promise.all([listDashboards(true), listProjects()])
      .then(([list, projs]) => {
        setDashboards(list);
        setProjects(projs);
      })
      .catch((err: unknown) => {
        setLoadError({ error: err });
      })
      .finally(() => setLoading(false));
  }, [refreshKey]);

  // Opened once the projects are in, or the dialog's project list is empty.
  const requestHandled = useRef(false);
  useEffect(() => {
    if (!requestedProjectId || loading || requestHandled.current || readOnlyVisitor) return;
    requestHandled.current = true;
    openCreate();
  }, [requestedProjectId, loading, openCreate, readOnlyVisitor]);

  const refresh = useCallback(() => setRefreshKey((k) => k + 1), []);

  const currentUserEmail = user?.email ?? null;

  const handleCreate = useCallback(
    async (input: CreateDashboardInput) => {
      const newId = await createDashboard(input);
      notifications.show({
        color: 'teal',
        title: 'Dashboard created',
        message: `"${input.title}" is ready.`,
        autoClose: 2500,
      });
      closeCreate();
      refresh();
      return newId;
    },
    [closeCreate, refresh],
  );

  const handleImport = useCallback(
    async (jsonContent: Record<string, unknown>, opts: ImportDashboardOptions) => {
      const result = await importDashboardJson(jsonContent, opts);
      notifications.show({
        color: 'teal',
        title: 'Dashboard imported',
        message: result.message || 'Imported successfully.',
        autoClose: 2500,
      });
      closeCreate();
      refresh();
    },
    [closeCreate, refresh],
  );

  const handleEdit = useCallback(
    async (dashboardId: string, input: EditDashboardInput) => {
      await apiEditDashboard(dashboardId, input);
      notifications.show({
        color: 'teal',
        title: 'Dashboard updated',
        message: 'Changes saved.',
        autoClose: 2000,
      });
      setEditTarget(null);
      refresh();
    },
    [refresh],
  );

  const handleDelete = useCallback(
    async (dashboardId: string) => {
      await apiDeleteDashboard(dashboardId);
      notifications.show({
        color: 'teal',
        title: 'Dashboard deleted',
        message: 'Dashboard removed.',
        autoClose: 2000,
      });
      setDeleteTarget(null);
      refresh();
    },
    [refresh],
  );

  const handleDuplicate = useCallback(
    async (dashboard: DashboardListEntry) => {
      try {
        await apiDuplicateDashboard(dashboard.dashboard_id);
        notifications.show({
          color: 'teal',
          title: 'Dashboard duplicated',
          message: `"${dashboard.title} (copy)" is ready.`,
          autoClose: 2500,
        });
        refresh();
      } catch (err) {
        notifications.show({
          color: 'red',
          title: 'Duplicate failed',
          message: (err as Error).message,
        });
      }
    },
    [refresh],
  );

  /** Wrap navigation so opening a dashboard from any view records it in the
   *  Recently opened pile. localStorage-only — see lib/dashboardRecents.ts. */
  const handleView = useCallback((dashboard: DashboardListEntry) => {
    recordDashboardOpen(String(dashboard.dashboard_id));
    window.location.assign(appUrl(`/dashboard/${dashboard.dashboard_id}`));
  }, []);

  const handleExport = useCallback(async (dashboard: DashboardListEntry) => {
    try {
      const payload = await exportDashboardJson(dashboard.dashboard_id);
      const blob = new Blob([JSON.stringify(payload, null, 2)], {
        type: 'application/json',
      });
      const url = URL.createObjectURL(blob);
      const safeTitle = (dashboard.title || dashboard.dashboard_id).replace(
        /[^a-zA-Z0-9._-]+/g,
        '_',
      );
      const a = document.createElement('a');
      a.href = url;
      a.download = `${safeTitle}.json`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    } catch (err) {
      notifications.show({
        color: 'red',
        title: 'Export failed',
        message: (err as Error).message,
      });
    }
  }, []);

  const handleBulkExport = useCallback(
    async (targets: DashboardListEntry[]) => {
      // Sequential to keep download prompts in order; each call yields a
      // separate file, matching the per-row Export JSON action.
      for (const d of targets) {
        // eslint-disable-next-line no-await-in-loop
        await handleExport(d);
      }
    },
    [handleExport],
  );

  const handleBulkDelete = useCallback(
    (targets: DashboardListEntry[]) => {
      if (targets.length === 0) return;
      const first = targets[0];
      // For >1 we still go through the single-row delete modal one at a time
      // to keep the confirmation flow consistent. The user picks them off one
      // at a time after bulk-selecting in the table.
      // (A dedicated bulk-delete modal can come later if the workflow demands it.)
      setDeleteTarget(first);
    },
    [],
  );

  const body = (
    <>
    {loading ? (
      <Center mih={200}>
        <Loader />
      </Center>
    ) : loadError ? (
      <Center mih={200}>
        <LoadErrorCard subject="dashboards" error={loadError.error} onRetry={refresh} />
      </Center>
    ) : (
      <DashboardsList
        dashboards={dashboards}
        projects={projects}
        currentUserEmail={currentUserEmail}
        defaultView={asViewMode(dashboardsDefaultView)}
        onView={handleView}
        onEdit={(d) => setEditTarget(d)}
        onDelete={(d) => setDeleteTarget(d)}
        onDuplicate={handleDuplicate}
        onExport={handleExport}
        onCreateClick={openCreate}
        onBulkExport={handleBulkExport}
        onBulkDelete={handleBulkDelete}
      />
    )}
    </>
  );

  const modals = (
    <>
      <CreateDashboardModal
        opened={createOpened}
        projects={projects}
        existingTitles={dashboards.map((d) => d.title || '').filter(Boolean)}
        onClose={closeCreate}
        onCreate={handleCreate}
        onImport={handleImport}
        disableImport={importDisabled}
        initialProjectId={requestedProjectId}
      />
      <EditDashboardModal
        opened={Boolean(editTarget)}
        dashboard={editTarget}
        onClose={() => setEditTarget(null)}
        onSubmit={handleEdit}
      />
      <DeleteDashboardModal
        opened={Boolean(deleteTarget)}
        dashboard={deleteTarget}
        onClose={() => setDeleteTarget(null)}
        onConfirm={handleDelete}
      />
    </>
  );

  if (glass) {
    return (
      <>
        <GlassPage
          section="dashboards"
          title="Dashboards"
          description="Open, pin and organise the dashboards you can access."
          actions={
            <>
              <TourButton />
              {!readOnlyVisitor && (
                <Button
                  leftSection={<Plus size={17} strokeWidth={2} aria-hidden />}
                  onClick={openCreate}
                  data-testid="new-dashboard-btn"
                  data-tour-id="dashboards-create"
                >
                  New dashboard
                </Button>
              )}
            </>
          }
        >
          {body}
        </GlassPage>
        {modals}
      </>
    );
  }

  return (
    <AppShell
      data-testid="app-shell"
      layout="alt"
      header={{ height: 64 }}
      navbar={{
        width: 260,
        breakpoint: 'sm',
        collapsed: { mobile: !mobileOpened, desktop: !desktopOpened },
      }}
      padding="md"
    >
      <AppShell.Header>
        <Group h="100%" px="md" justify="space-between" wrap="nowrap">
          <Group gap="sm" wrap="nowrap">
            <ActionIcon
              variant="subtle"
              color="gray"
              size="md"
              onClick={toggleMobile}
              hiddenFrom="sm"
              aria-label="Toggle navigation (mobile)"
            >
              <Icon icon="mdi:menu" width={22} />
            </ActionIcon>
            <ActionIcon
              variant="subtle"
              color="gray"
              size="md"
              onClick={toggleDesktop}
              visibleFrom="sm"
              aria-label="Toggle navigation"
            >
              <Icon icon="mdi:menu" width={22} />
            </ActionIcon>
            <Icon
              icon="material-symbols:dashboard"
              width={22}
              color={`var(--mantine-color-${accent.tertiary}-6)`}
            />
            <Title order={3} c={accent.tertiary}>
              Dashboards
            </Title>
          </Group>
          <Group gap="sm" wrap="nowrap">
            <TourButton />
            {!readOnlyVisitor && (
              <Button
                color={accent.tertiary}
                variant="filled"
                size="md"
                onClick={openCreate}
                data-testid="new-dashboard-btn"
                style={{ fontFamily: 'Virgil' }}
                data-tour-id="dashboards-create"
              >
                + New Dashboard
              </Button>
            )}
          </Group>
        </Group>
      </AppShell.Header>

      <AppShell.Navbar p="md">
        <AppSidebar active="dashboards" />
      </AppShell.Navbar>

      <AppShell.Main>
        <Box px="lg" py="md">
          {body}
        </Box>
      </AppShell.Main>

      {modals}
    </AppShell>
  );
};

export default DashboardsApp;
