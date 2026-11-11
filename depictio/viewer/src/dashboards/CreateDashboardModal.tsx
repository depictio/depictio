import React, { useCallback, useEffect, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Box,
  Button,
  Checkbox,
  Divider,
  FileButton,
  Grid,
  Group,
  Modal,
  Paper,
  Select,
  Stack,
  Tabs,
  Text,
  Textarea,
  TextInput,
  Title,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import type {
  CreateDashboardInput,
  ImportDashboardOptions,
  ProjectListEntry,
} from 'depictio-react-core';
import { AI_COLOR, AI_ICON, GenerateDashboardPanel, GenerationHistory } from 'depictio-react-ai';
import type { GenerateDataCollection } from 'depictio-react-ai';

import { UnstyledDropZone } from '../components/UnstyledDropZone';
import {
  WORKFLOW_SYSTEM_OPTIONS,
  WORKFLOW_ICON_MAP,
  WORKFLOW_COLOR_MAP,
  isWorkflowSelected,
} from './lib/workflowIcons';
import { useListingAccents } from '../lib/useListingAccents';

const COLOR_OPTIONS: { value: string; label: string }[] = [
  { value: 'gray', label: 'Gray' },
  { value: 'red', label: 'Red' },
  { value: 'pink', label: 'Pink' },
  { value: 'grape', label: 'Grape' },
  { value: 'violet', label: 'Violet' },
  { value: 'indigo', label: 'Indigo' },
  { value: 'blue', label: 'Blue' },
  { value: 'cyan', label: 'Cyan' },
  { value: 'teal', label: 'Teal' },
  { value: 'green', label: 'Green' },
  { value: 'lime', label: 'Lime' },
  { value: 'yellow', label: 'Yellow' },
  { value: 'orange', label: 'Orange' },
  { value: 'dark', label: 'Dark' },
];

const DEFAULT_ICON = 'mdi:view-dashboard';
const DEFAULT_COLOR = 'orange';

export type CreateTab = 'create' | 'import' | 'generate';

/** Wiring for the "Auto" (AI) tab; the host owns the project fetch
 *  and the navigation into the editor. */
export interface GenerateTabProps {
  loadProject: (projectId: string) => Promise<{ dataCollections: GenerateDataCollection[] }>;
  onOpen: (dashboardId: string) => void;
  serverKeyAvailable: boolean;
  /** Public/demo mode: the tab stays visible but inert, like Import. */
  disabled?: boolean;
}

interface CreateDashboardModalProps {
  opened: boolean;
  projects: ProjectListEntry[];
  existingTitles: string[];
  onClose: () => void;
  onCreate: (input: CreateDashboardInput) => Promise<string>;
  onImport: (
    jsonContent: Record<string, unknown>,
    opts: ImportDashboardOptions,
  ) => Promise<void>;
  /** When true, the Import tab is disabled and the import button stays
   *  inert. Set in public/demo deployments where importing user-supplied
   *  YAML/JSON would let an anonymous visitor write into shared projects. */
  disableImport?: boolean;
  /** The project already chosen when the dialog opens (from a project page). */
  initialProjectId?: string | null;
  /** The "Auto" (AI) tab. Undefined hides it, which is the case
   *  whenever the server's `ai_generate_dashboard` feature is off. */
  generate?: GenerateTabProps;
  /** Tab the dialog opens on. Defaults to Create; a host re-entering a
   *  generation run it left in flight opens on Generate. */
  initialTab?: CreateTab;
}

const projectOptions = (projects: ProjectListEntry[]) =>
  projects
    .map((p) => {
      const value = String(p._id ?? p.id ?? '');
      return value ? { value, label: p.name } : null;
    })
    .filter((o): o is { value: string; label: string } => o !== null);

const CreateDashboardModal: React.FC<CreateDashboardModalProps> = ({
  opened,
  projects,
  existingTitles,
  onClose,
  onCreate,
  onImport,
  disableImport = false,
  initialProjectId = null,
  generate,
  initialTab = 'create',
}) => {
  const accent = useListingAccents('dashboards');
  const [tab, setTab] = useState<CreateTab>('create');
  const canGenerate = Boolean(generate);

  // Which project the Generate tab is pointed at, so "Previous generations"
  // beside it lists that project's runs. The panel owns the picker, and the
  // one thing it tells the host about a selection is the collection fetch —
  // so that is where the id is read off.
  const [generateProjectId, setGenerateProjectId] = useState<string | null>(null);
  const [historyTick, setHistoryTick] = useState(0);
  const loadProjectForGenerate = useCallback(
    (projectId: string) => {
      setGenerateProjectId(projectId);
      if (!generate) return Promise.resolve({ dataCollections: [] });
      return generate.loadProject(projectId);
    },
    [generate],
  );
  // Re-read the runs each time the tab is opened: one may have finished (or
  // been started from another window) since it was last on screen.
  useEffect(() => {
    if (tab === 'generate') setHistoryTick((t) => t + 1);
  }, [tab]);

  const [title, setTitle] = useState('');
  const [subtitle, setSubtitle] = useState('');
  const [projectId, setProjectId] = useState<string>('');
  const [icon, setIcon] = useState(DEFAULT_ICON);
  const [iconColor, setIconColor] = useState(DEFAULT_COLOR);
  const [workflowSystem, setWorkflowSystem] = useState('none');
  const [createSubmitting, setCreateSubmitting] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  const [importFileName, setImportFileName] = useState<string | null>(null);
  const [importJson, setImportJson] = useState<Record<string, unknown> | null>(null);
  const [importTargetProject, setImportTargetProject] = useState<string | null>(null);
  const [validateIntegrity, setValidateIntegrity] = useState(true);
  const [importSubmitting, setImportSubmitting] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);

  useEffect(() => {
    if (!opened) return;
    // Asking for a tab that is not on offer lands on Create rather than on a
    // panel with no tab above it.
    setTab(initialTab === 'generate' && !canGenerate ? 'create' : initialTab);
    setTitle('');
    setSubtitle('');
    setProjectId(initialProjectId ?? '');
    setIcon(DEFAULT_ICON);
    setIconColor(DEFAULT_COLOR);
    setWorkflowSystem('none');
    setCreateSubmitting(false);
    setCreateError(null);
    setImportFileName(null);
    setImportJson(null);
    setImportTargetProject(null);
    setValidateIntegrity(true);
    setImportSubmitting(false);
    setImportError(null);
    // `initialTab` is only ever changed by the host in the same commit that
    // opens the dialog, so this cannot reset a form under the user.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opened, initialTab, canGenerate]);

  const trimmedTitle = title.trim();
  const titleConflict =
    trimmedTitle.length > 0 && existingTitles.includes(trimmedTitle);
  const canCreate =
    trimmedTitle.length > 0 && projectId.length > 0 && !createSubmitting;

  // When a workflow system is selected, its logo + brand color override the
  // custom icon/color (mirrors Dash's `build_icon_preview`).
  const workflowActive = isWorkflowSelected(workflowSystem);
  const effectiveIcon = workflowActive ? WORKFLOW_ICON_MAP[workflowSystem] : icon;
  const effectiveColor = workflowActive
    ? WORKFLOW_COLOR_MAP[workflowSystem]
    : iconColor || DEFAULT_COLOR;

  const handleCreate = async () => {
    if (!canCreate) return;
    setCreateSubmitting(true);
    setCreateError(null);
    try {
      await onCreate({
        title: trimmedTitle,
        subtitle: subtitle.trim() || undefined,
        project_id: projectId,
        icon: workflowActive ? effectiveIcon : icon.trim() || undefined,
        icon_color: workflowActive ? effectiveColor : iconColor || undefined,
        workflow_system: workflowSystem,
      });
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : 'Failed to create dashboard');
      setCreateSubmitting(false);
    }
  };

  const handleFileChosen = async (file: File | null) => {
    setImportError(null);
    if (!file) {
      setImportFileName(null);
      setImportJson(null);
      return;
    }
    setImportFileName(file.name);
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as Record<string, unknown>;
      setImportJson(parsed);
    } catch (err) {
      setImportJson(null);
      setImportError(
        err instanceof Error ? `Could not parse JSON: ${err.message}` : 'Could not parse JSON',
      );
    }
  };

  const handleImport = async () => {
    if (!importJson) return;
    setImportSubmitting(true);
    setImportError(null);
    try {
      await onImport(importJson, {
        projectId: importTargetProject || undefined,
        validateIntegrity,
      });
    } catch (err) {
      setImportError(err instanceof Error ? err.message : 'Failed to import dashboard');
      setImportSubmitting(false);
    }
  };

  const previewIsImage =
    !!effectiveIcon &&
    (/^(\/|https?:\/\/|data:)/.test(effectiveIcon) ||
      /\.(png|svg|jpe?g|webp)$/i.test(effectiveIcon));

  return (
    <Modal
      opened={opened}
      onClose={onClose}
      className="depictio-form-modal"
      withCloseButton
      centered
      closeOnClickOutside={false}
      closeOnEscape={false}
      shadow="xl"
      radius="md"
      size={1100}
      zIndex={10000}
      padding={28}
      overlayProps={{ blur: 3, backgroundOpacity: 0.55 }}
    >
      <Stack gap="lg" data-testid="create-dashboard-modal">
        <Group justify="center" gap="sm">
          <Icon
            icon="mdi:view-dashboard-outline"
            width={40}
            height={40}
            color={`var(--mantine-color-${accent.tertiary}-6)`}
          />
          <Title order={1} c={accent.tertiary} m={0}>
            New Dashboard
          </Title>
        </Group>

        <Tabs
          value={tab}
          onChange={(v) => setTab((v as CreateTab | null) ?? 'create')}
          variant="pills"
          color={accent.tertiary}
          className="depictio-modal-tabs"
        >
          <Tabs.List justify="center">
            <Tabs.Tab
              value="create"
              leftSection={<Icon icon="mdi:plus" width={18} />}
            >
              <Text size="md" fw={500} style={{ fontFamily: 'Virgil' }}>
                Create New
              </Text>
            </Tabs.Tab>
            <Tabs.Tab
              value="import"
              leftSection={<Icon icon="mdi:import" width={18} />}
              disabled={disableImport}
              title={
                disableImport
                  ? 'Dashboard import is disabled in public/demo mode'
                  : undefined
              }
            >
              <Text size="md" fw={500} style={{ fontFamily: 'Virgil' }}>
                Import
              </Text>
            </Tabs.Tab>
            {generate && (
              <Tabs.Tab
                value="generate"
                // Overrides the list's brand colour: every AI affordance in
                // the app wears AI_COLOR, and this pill is one of them.
                color={AI_COLOR}
                leftSection={<Icon icon={AI_ICON} width={18} />}
                disabled={generate.disabled}
                title={
                  generate.disabled
                    ? 'Dashboard generation is disabled in public/demo mode'
                    : "Drafted by AI from the project's data, then reviewed tile by tile"
                }
                data-testid="generate-dashboard-tab"
              >
                <Text size="md" fw={500} style={{ fontFamily: 'Virgil' }}>
                  Auto
                </Text>
              </Tabs.Tab>
            )}
          </Tabs.List>

        <Tabs.Panel value="create" pt="lg">
          <Stack gap="lg">
            <Grid gutter="xl">
              <Grid.Col span={{ base: 12, sm: 7 }}>
                <Stack gap="md">
                  <TextInput
                    label="Dashboard Title"
                    description="Give your dashboard a descriptive name"
                    placeholder="Enter dashboard title"
                    value={title}
                    onChange={(e) => setTitle(e.currentTarget.value)}
                    required
                    leftSection={<Icon icon="mdi:text-box-outline" width={16} />}
                    data-autofocus
                    data-testid="dashboard-title-input"
                  />
                  <Textarea
                    label="Dashboard Subtitle (Optional)"
                    description="Add a brief description for your dashboard"
                    placeholder="Enter subtitle (optional)"
                    value={subtitle}
                    onChange={(e) => setSubtitle(e.currentTarget.value)}
                    autosize
                    minRows={2}
                    maxRows={4}
                  />
                  <Select
                    label="Project"
                    description="Select the project this dashboard belongs to"
                    placeholder="Select a project"
                    data={projectOptions(projects)}
                    value={projectId || null}
                    onChange={(v) => setProjectId(v ?? '')}
                    required
                    comboboxProps={{ withinPortal: false }}
                    leftSection={<Icon icon="mdi:folder-outline" width={16} />}
                    data-testid="dashboard-projects"
                  />
                  {titleConflict && (
                    <Alert color="red" icon={<Icon icon="mdi:alert" />} variant="light">
                      Dashboard title must be unique
                    </Alert>
                  )}
                  {createError && (
                    <Alert
                      color="red"
                      icon={<Icon icon="mdi:alert-circle" />}
                      variant="light"
                    >
                      {createError}
                    </Alert>
                  )}
                </Stack>
              </Grid.Col>

              <Grid.Col span={{ base: 12, sm: 5 }}>
                <Paper shadow="sm" radius="md" withBorder p="md" h="100%">
                  <Stack gap="md">
                    <Text size="sm" fw={700} c="dimmed">
                      Icon Customization
                    </Text>

                    <Stack gap={4} align="center">
                      <Text size="xs" c="dimmed">
                        Preview
                      </Text>
                      {previewIsImage ? (
                        <img
                          src={effectiveIcon}
                          alt=""
                          style={{
                            width: 48,
                            height: 48,
                            objectFit: 'contain',
                            borderRadius: '50%',
                          }}
                        />
                      ) : (
                        <ActionIcon
                          color={effectiveColor}
                          radius="xl"
                          size="lg"
                          variant="filled"
                          aria-hidden
                        >
                          <Icon
                            icon={effectiveIcon || DEFAULT_ICON}
                            width={24}
                            height={24}
                          />
                        </ActionIcon>
                      )}
                    </Stack>

                    <Divider />

                    <TextInput
                      label="Dashboard Icon"
                      description="Icon from Iconify (e.g., mdi:chart-line)"
                      placeholder="mdi:view-dashboard"
                      value={icon}
                      onChange={(e) => setIcon(e.currentTarget.value)}
                      leftSection={<Icon icon="mdi:emoticon-outline" width={16} />}
                      size="sm"
                      disabled={workflowActive}
                    />
                    <Box mt={-8}>
                      <a
                        href="https://pictogrammers.com/library/mdi/"
                        target="_blank"
                        rel="noreferrer"
                        style={{ textDecoration: 'none' }}
                      >
                        <Group gap={4}>
                          <Icon icon="mdi:open-in-new" width={14} />
                          <Text size="xs" c="blue">
                            Browse MDI icons
                          </Text>
                        </Group>
                      </a>
                    </Box>

                    <Select
                      label="Icon Color"
                      description="Color for the dashboard icon"
                      data={COLOR_OPTIONS}
                      value={iconColor}
                      onChange={(v) => setIconColor(v ?? '')}
                      leftSection={<Icon icon="mdi:palette" width={16} />}
                      size="sm"
                      allowDeselect={false}
                      comboboxProps={{ withinPortal: false }}
                      disabled={workflowActive}
                    />

                    <Divider
                      label="Workflow System (Optional)"
                      labelPosition="center"
                      mt="xs"
                    />
                    <Select
                      label="Workflow System"
                      description="Auto-set icon based on workflow"
                      data={WORKFLOW_SYSTEM_OPTIONS}
                      value={workflowSystem}
                      onChange={(v) => setWorkflowSystem(v ?? 'none')}
                      leftSection={<Icon icon="mdi:cog-outline" width={16} />}
                      size="sm"
                      allowDeselect={false}
                      comboboxProps={{ withinPortal: false }}
                    />
                    <Text size="xs" c="dimmed" mt={-8}>
                      Selecting a workflow will override the custom icon
                    </Text>
                  </Stack>
                </Paper>
              </Grid.Col>
            </Grid>

            <Group justify="center" gap="md" mt="md">
              <Button
                variant="outline"
                color="gray"
                radius="md"
                onClick={onClose}
                disabled={createSubmitting}
              >
                Cancel
              </Button>
              <Button
                color={accent.tertiary}
                radius="md"
                leftSection={<Icon icon="mdi:plus" width={16} />}
                loading={createSubmitting}
                disabled={!canCreate || titleConflict}
                onClick={handleCreate}
                data-testid="create-dashboard-submit"
              >
                Create Dashboard
              </Button>
            </Group>
          </Stack>
        </Tabs.Panel>

        <Tabs.Panel value="import" pt="lg">
          <Stack gap="lg">
            <Grid gutter="xl">
              <Grid.Col span={{ base: 12, sm: 6 }}>
                <Paper p="lg" radius="md" withBorder h="100%">
                  <Stack gap="md">
                    <Text size="sm" fw={500}>
                      Upload JSON File
                    </Text>
                    <FileButton accept="application/json" onChange={handleFileChosen}>
                      {(props) => (
                        <UnstyledDropZone {...props}>
                          <Stack gap="sm" align="center">
                            <Icon
                              icon="mdi:file-upload-outline"
                              width={48}
                              color="var(--mantine-color-gray-6)"
                            />
                            <Text size="sm" c="dimmed">
                              Click to upload
                            </Text>
                            <Text size="xs" c="dimmed">
                              Accepts .json files
                            </Text>
                          </Stack>
                        </UnstyledDropZone>
                      )}
                    </FileButton>
                    {importFileName && (
                      <Group gap="xs">
                        <Icon icon="mdi:file-document-outline" width={16} />
                        <Text size="sm" c="dimmed">
                          {importFileName}
                        </Text>
                      </Group>
                    )}
                  </Stack>
                </Paper>
              </Grid.Col>

              <Grid.Col span={{ base: 12, sm: 6 }}>
                <Stack gap="md">
                  <Alert
                    color="blue"
                    variant="light"
                    icon={<Icon icon="mdi:information-outline" />}
                  >
                    Upload a JSON file exported from Depictio to import a dashboard. The
                    import will validate that data collections exist in the target
                    project.
                  </Alert>
                  <Select
                    label="Target Project"
                    description="Select the project to import the dashboard into"
                    placeholder="Select a project..."
                    data={projectOptions(projects)}
                    value={importTargetProject}
                    onChange={(v) => setImportTargetProject(v)}
                    searchable
                    clearable
                    comboboxProps={{ withinPortal: false }}
                  />
                  <Checkbox
                    label="Validate data integrity (check that data collections exist)"
                    checked={validateIntegrity}
                    onChange={(e) => setValidateIntegrity(e.currentTarget.checked)}
                  />
                  {importError && (
                    <Alert
                      color="red"
                      icon={<Icon icon="mdi:alert-circle" />}
                      variant="light"
                    >
                      {importError}
                    </Alert>
                  )}
                </Stack>
              </Grid.Col>
            </Grid>

            <Group justify="center" gap="md" mt="md">
              <Button
                variant="outline"
                color="gray"
                radius="md"
                onClick={onClose}
                disabled={importSubmitting}
              >
                Cancel
              </Button>
              <Button
                color={accent.tertiary}
                radius="md"
                leftSection={<Icon icon="mdi:import" width={16} />}
                loading={importSubmitting}
                disabled={disableImport || !importJson || importSubmitting}
                onClick={handleImport}
              >
                Import Dashboard
              </Button>
            </Group>
          </Stack>
        </Tabs.Panel>

        {generate && (
          // keepMounted: a run in flight survives a look at the other tabs.
          <Tabs.Panel value="generate" pt="lg" keepMounted>
            <Grid gutter="lg">
              <Grid.Col span={{ base: 12, md: 8 }}>
                <GenerateDashboardPanel
                  projects={projectOptions(projects).map((o) => ({ id: o.value, name: o.label }))}
                  loadProject={loadProjectForGenerate}
                  onOpen={generate.onOpen}
                  serverKeyAvailable={generate.serverKeyAvailable}
                  // The panel draws this tab's footer, so its Cancel closes
                  // the modal like the one under Create and Import.
                  onClose={onClose}
                />
              </Grid.Col>
              <Grid.Col span={{ base: 12, md: 4 }}>
                <GenerationHistory
                  projectId={generateProjectId}
                  onOpen={generate.onOpen}
                  refreshKey={historyTick}
                />
              </Grid.Col>
            </Grid>
          </Tabs.Panel>
        )}
      </Tabs>
      </Stack>
    </Modal>
  );
};

export default CreateDashboardModal;
