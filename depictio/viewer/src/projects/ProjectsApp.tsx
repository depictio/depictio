import React, { useCallback, useEffect, useState } from 'react';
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
  Tooltip,
} from '@mantine/core';
import { useDisclosure } from '@mantine/hooks';
import { notifications } from '@mantine/notifications';
import { Icon } from '@iconify/react';
import { GlassPage, useGlassPages } from '../chrome/variants/glass/pages';
import { Plus } from 'lucide-react';
import '../chrome/variants/glass/pages/listing.css';

import {
  createProject,
  createProjectFromRun,
  deleteProject as apiDeleteProject,
  importProjectZip,
  isInternalReadonly,
  listProjects,
  updateProject as apiUpdateProject,
  useBrandAccents,
  appUrl,
} from 'depictio-react-core';
import type {
  CreateProjectInput,
  EditProjectInput,
  FromRunReport,
  FromRunRequest,
  ProjectListEntry,
} from 'depictio-react-core';

import { useCurrentUser } from '../hooks/useCurrentUser';
import { useAuthMode } from '../auth/hooks/useAuthMode';
import TourButton from '../coach/TourButton';
import { ImportProjectDialog } from './ImportProjectDialog';
import { uploadFiles } from './create/FilesDropArea';
import type { TableUploadOutcome } from './create/FilesDropArea';
import { MigrationRequestsBanner } from './MigrationRequestsBanner';
import { AppSidebar, LoadErrorCard } from '../chrome';
import ProjectsList from './ProjectsList';
import CreateProjectModal from './CreateProjectModal';
import { RunCreatedModal } from './fromRun';
import type { RunCreatedContext } from './fromRun';
import EditProjectModal from './EditProjectModal';
import { LabImportMenu } from './labData/LabImportMenu';
import DeleteProjectModal from './DeleteProjectModal';
import { usePageTitle } from '../branding';

/** Separate storage key from the in-dashboard tab sidebar
 *  (`tab-sidebar-collapsed:<familyId>`, see useSidebarOpen) so the projects
 *  management page keeps its own open/closed state. Mirrors `DashboardsApp.tsx`. */
const SIDEBAR_KEY = 'projects-sidebar-collapsed';

function useProjectsSidebar(): [boolean, () => void] {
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

/** The reference projects seeded with Depictio, in order of preference: what
 *  "See an example" opens, the first one the reader can see on this server.
 *  nf-core/ampliseq shows a real pipeline run end to end; iris and Palmer
 *  penguins are the small fallbacks (the published wheel ships only those). */
const EXAMPLE_PROJECT_IDS = [
  '646b0f3c1e4a2d7f8e5b8ca2', // nf-core/ampliseq
  '646b0f3c1e4a2d7f8e5b8c9a', // iris
  '646b0f3c1e4a2d7f8e5b8c9d', // Palmer penguins
];

const ProjectsApp: React.FC = () => {
  const accent = useBrandAccents();
  const [projects, setProjects] = useState<ProjectListEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<{ error: unknown } | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  const [createOpened, { open: openCreate, close: closeCreate }] = useDisclosure(false);
  const [editTarget, setEditTarget] = useState<ProjectListEntry | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ProjectListEntry | null>(null);
  const [importOpened, setImportOpened] = useState(false);
  /** From-run report whose ingestion is still running on the workers, with
   *  what the create dialog knew about the run (template name, what was read
   *  in the folder). Kept so the user can watch it finish instead of being
   *  redirected to a dashboard whose collections are still empty. */
  const [createdRun, setCreatedRun] = useState<{
    report: FromRunReport | null;
    context: RunCreatedContext;
    /** Why the project could not be created. */
    error: string | null;
    uploads: TableUploadOutcome[];
    retry: () => void;
  } | null>(null);

  const [mobileOpened, { toggle: toggleMobile }] = useDisclosure(false);
  const [desktopOpened, toggleDesktop] = useProjectsSidebar();
  const { user, localDataRootsEnabled, remoteBrowseEnabled } = useCurrentUser();
  const { status: authStatus, loading: authLoading } = useAuthMode();
  // Fail closed while the auth status is still loading — on the very first
  // frame `authStatus` is null so `is_public_mode` would silently evaluate
  // to false, letting a fast clicker open the create-project modal before
  // the gate engages. Treat unknown auth as "assume restricted" until we've
  // seen the response.
  const isPublic = authLoading || Boolean(authStatus?.is_public_mode);
  // Admins bypass the public-mode gate so they can still administer a
  // public/demo deployment. Mirrored server-side in
  // `projects_endpoints.routes.create_project`.
  // A visitor browsing read-only from an internal network (#1526) has no
  // account to create a project with.
  const readOnlyVisitor = !authLoading && !user && isInternalReadonly();
  const createDisabled = (isPublic && !user?.is_admin) || readOnlyVisitor;
  const createDisabledReason = readOnlyVisitor
    ? 'Sign in to create a project: read-only access without an account cannot change anything'
    : null;

  const exampleProject = EXAMPLE_PROJECT_IDS.map((id) =>
    projects.find((p) => String(p._id ?? p.id) === id),
  ).find(Boolean);
  const exampleHref = exampleProject ? `/projects/${exampleProject._id ?? exampleProject.id}` : null;

  usePageTitle('Projects');
  const glass = useGlassPages();

  useEffect(() => {
    setLoading(true);
    setLoadError(null);
    listProjects()
      .then(setProjects)
      .catch((err: unknown) => {
        setLoadError({ error: err });
      })
      .finally(() => setLoading(false));
  }, [refreshKey]);

  const refresh = useCallback(() => setRefreshKey((k) => k + 1), []);

  const handleCreate = useCallback(
    async (input: CreateProjectInput, options?: { keepOpen?: boolean }) => {
      const result = await createProject(input);
      // A project started from data gets its tables next: the dialog stays
      // until `handleProjectReady`.
      if (options?.keepOpen) return result;
      notifications.show({
        color: 'teal',
        title: 'Project created',
        message: `"${input.name}" is ready.`,
        autoClose: 2500,
      });
      closeCreate();
      refresh();
      return result;
    },
    [closeCreate, refresh],
  );

  const handleProjectReady = useCallback(
    (projectId: string, name: string, tableId?: string | null) => {
      notifications.show({
        color: 'teal',
        title: 'Project created',
        message: `"${name}" is ready.`,
        autoClose: 2500,
      });
      closeCreate();
      refresh();
      const query = tableId ? `?table=${encodeURIComponent(tableId)}` : '';
      window.location.assign(appUrl(`/projects/${projectId}${query}`));
    },
    [closeCreate, refresh],
  );

  const handleImport = useCallback(
    async (file: File, overwrite: boolean) => {
      const result = await importProjectZip(file, overwrite);
      notifications.show({
        color: 'teal',
        title: 'Project imported',
        message: result.message || 'Imported successfully.',
        autoClose: 2500,
      });
      closeCreate();
      refresh();
    },
    [closeCreate, refresh],
  );

  // The waiting screen opens at once, before the server answered: creating
  // the project and importing its dashboards takes a while, and the ingestion
  // after it longer still. Files dropped next to the run go in once the project
  // exists; the collections are appended, so this does not wait for the ingestion.
  const handleCreateFromRun = useCallback(
    (input: FromRunRequest, context: RunCreatedContext) => {
      const launch = async () => {
        setCreatedRun({ report: null, context, error: null, uploads: [], retry: launch });
        let report: FromRunReport;
        try {
          report = await createProjectFromRun(input);
        } catch (err) {
          const error = (err as Error).message || 'Failed to create project from run folder.';
          setCreatedRun((cur) => (cur ? { ...cur, error } : cur));
          return;
        }
        setCreatedRun((cur) => (cur ? { ...cur, report } : cur));
        refresh();
        if (report.project_id && context.extraFiles?.length) {
          await uploadFiles(
            report.project_id,
            context.extraFiles,
            context.takenTableNames ?? [],
            (uploads) => setCreatedRun((cur) => (cur ? { ...cur, uploads } : cur)),
            context.skipCoordinates,
          );
          refresh();
        }
      };
      closeCreate();
      void launch();
    },
    [closeCreate, refresh],
  );

  const handleEdit = useCallback(
    async (projectId: string, input: EditProjectInput) => {
      await apiUpdateProject(projectId, input);
      notifications.show({
        color: 'teal',
        title: 'Project updated',
        message: 'Changes saved.',
        autoClose: 2000,
      });
      setEditTarget(null);
      refresh();
    },
    [refresh],
  );

  const handleView = useCallback((project: ProjectListEntry) => {
    const projectId = (project._id ?? project.id) as string;
    if (projectId) window.location.assign(appUrl(`/projects/${projectId}`));
  }, []);

  const handleDelete = useCallback(
    async (projectId: string) => {
      await apiDeleteProject(projectId);
      notifications.show({
        color: 'teal',
        title: 'Project deleted',
        message: 'Project and all linked dashboards removed.',
        autoClose: 2500,
      });
      setDeleteTarget(null);
      refresh();
    },
    [refresh],
  );

  const body = (
    <>
      <MigrationRequestsBanner />
      {loading ? (
        <Center mih={200}>
          <Loader />
        </Center>
      ) : loadError ? (
        <Center mih={200}>
          <LoadErrorCard subject="projects" error={loadError.error} onRetry={refresh} />
        </Center>
      ) : (
        <ProjectsList
          projects={projects}
          currentUserId={user?.id ?? null}
          isAdmin={Boolean(user?.is_admin)}
          createDisabled={createDisabled}
          onCreateClick={openCreate}
          onView={handleView}
          onEdit={(p) => setEditTarget(p)}
          onDelete={(p) => setDeleteTarget(p)}
        />
      )}
    </>
  );

  const modals = (
    <>
      <CreateProjectModal
        opened={createOpened}
        existingNames={projects.map((p) => p.name).filter(Boolean) as string[]}
        onClose={closeCreate}
        onCreate={handleCreate}
        onProjectReady={handleProjectReady}
        onOpenImport={() => {
          closeCreate();
          setImportOpened(true);
        }}
        exampleHref={exampleHref}
        onCreateFromRun={handleCreateFromRun}
        localDataRootsEnabled={localDataRootsEnabled}
        remoteBrowseEnabled={remoteBrowseEnabled}
        // Mirrored server-side: a call carrying a private bucket's details
        // is refused to non-admins in public mode.
        privateBucketDisabledReason={
          createDisabled
            ? 'Private buckets are disabled in public/demo mode for non-admin users.'
            : null
        }
      />
      <ImportProjectDialog
        opened={importOpened}
        onClose={() => setImportOpened(false)}
        onImport={handleImport}
      />
      <RunCreatedModal
        opened={createdRun !== null}
        report={createdRun?.report ?? null}
        context={createdRun?.context ?? null}
        error={createdRun?.error ?? null}
        uploads={createdRun?.uploads ?? []}
        onRetry={createdRun?.retry ?? null}
        onClose={() => setCreatedRun(null)}
      />
      <EditProjectModal
        opened={Boolean(editTarget)}
        project={editTarget}
        onClose={() => setEditTarget(null)}
        onSubmit={handleEdit}
      />
      <DeleteProjectModal
        opened={Boolean(deleteTarget)}
        project={deleteTarget}
        onClose={() => setDeleteTarget(null)}
        onConfirm={handleDelete}
      />
    </>
  );

  if (glass) {
    return (
      <>
        <GlassPage
          section="projects"
          title="Projects"
          description="The data behind your dashboards: workflows, data collections and who can use them."
          titleProps={{ 'data-tour-id': 'projects-header' }}
          actions={
            <>
              <TourButton />
              <Tooltip
                label={
                  createDisabledReason ??
                  'Project creation is disabled in public or demo mode for non-admin users'
                }
                disabled={!createDisabled}
                withArrow
              >
                <Button
                  leftSection={<Plus size={17} strokeWidth={2} aria-hidden />}
                  onClick={openCreate}
                  disabled={createDisabled}
                  data-disabled={createDisabled ? true : undefined}
                  data-tour-id="projects-create"
                >
                  New project
                </Button>
              </Tooltip>
              <LabImportMenu disabled={createDisabled} />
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
              icon="mdi:jira"
              width={22}
              color={`var(--mantine-color-${accent.secondary}-6)`}
            />
            <Title order={3} c={accent.secondary} data-tour-id="projects-header">
              Projects
            </Title>
          </Group>
          <Group gap="sm" wrap="nowrap">
            <TourButton />
            {/* Visitors in public/demo mode see the button visibly disabled
                rather than hidden — keeps the affordance discoverable while
                making it obvious that login/elevated permissions are needed.
                Admins bypass the gate. Mirrors
                `app_layout.return_create_project_button` in Dash. */}
            <Tooltip
              label={
                createDisabledReason ??
                'Project creation is disabled in public/demo mode for non-admin users'
              }
              disabled={!createDisabled}
              withArrow
            >
              <Button
                color={accent.secondary}
                variant="filled"
                size="md"
                onClick={openCreate}
                disabled={createDisabled}
                data-disabled={createDisabled ? true : undefined}
                style={{ fontFamily: 'Virgil' }}
                data-tour-id="projects-create"
              >
                + New Project
              </Button>
            </Tooltip>
            <LabImportMenu disabled={createDisabled} size="md" color={accent.secondary} />
          </Group>
        </Group>
      </AppShell.Header>

      <AppShell.Navbar p="md">
        <AppSidebar active="projects" />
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

export default ProjectsApp;
