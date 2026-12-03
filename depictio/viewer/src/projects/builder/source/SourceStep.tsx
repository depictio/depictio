/**
 * The "Source & project" step: where the files are (picked in server mode,
 * fixed in standalone mode), and the project's name, description,
 * visibility and realtime switch. Fields "New project" already asked show as
 * one line, editable on demand, rather than being asked again.
 *
 * The data management platform URL stays in the draft (an imported template
 * may carry one) but is not asked: nothing reads it yet (LabID, later).
 *
 * Realtime only does something on a server with real-time events on
 * (`DEPICTIO_EVENTS_ENABLED`, off by default), and only once dashboards
 * exist: they update when data is ingested again (`depictio watch` on a
 * local folder, `depictio ingest`, or the project's Data refresh). Nothing
 * watches an S3 prefix.
 */
import React, { useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Collapse,
  Group,
  Loader,
  Paper,
  SegmentedControl,
  Stack,
  Switch,
  Text,
  Textarea,
  TextInput,
} from '@mantine/core';
import { FactBadge, StatusBadge } from '../../badges';
import { Icon } from '@iconify/react';

import { useBrandAccents } from 'depictio-react-core';
import type { BuilderAction, BuilderProjectFields } from 'depictio-react-core';

import { plural } from '../../fromRun/plural';
import { useBuilderCapabilities } from '../BuilderCapabilitiesContext';
import { useBuilderMode } from '../BuilderModeContext';
import { ShownPath } from '../ShownPath';
import type { RootProbe, ServerRoot } from './useServerRoot';
import type { StandaloneRoot } from './useStandaloneRoot';

const SectionTitle: React.FC<{ icon: string; children: React.ReactNode }> = ({ icon, children }) => {
  const accent = useBrandAccents();
  return (
    <Group gap="xs">
      <Icon icon={icon} width={18} color={`var(--mantine-color-${accent.secondary}-6)`} />
      <Text fw={600}>{children}</Text>
    </Group>
  );
};

/** What reading the root's top level found. */
const ProbeLine: React.FC<{ probe: RootProbe; current: string; hint: string | null }> = ({
  probe,
  current,
  hint,
}) => {
  const accent = useBrandAccents();
  if (probe.status === 'idle' || !current) return null;
  if (probe.status === 'loading' || probe.location !== current) {
    return (
      <Group gap="xs" data-testid="builder-root-status" data-state="loading">
        <Loader size="xs" color={accent.secondary} />
        <Text size="sm" c="dimmed">
          Reading the folder...
        </Text>
      </Group>
    );
  }
  if (probe.status === 'error') {
    return (
      <Alert
        color="red"
        variant="light"
        icon={<Icon icon="mdi:folder-alert-outline" width={16} />}
        data-testid="builder-root-status"
        data-state="error"
      >
        <Stack gap={4}>
          <Text size="sm">{probe.error}</Text>
          {hint && (
            <Text size="sm" c="dimmed">
              {hint}
            </Text>
          )}
        </Stack>
      </Alert>
    );
  }
  const folders = probe.listing.entries.filter((e) => e.is_dir).length;
  const files = probe.listing.entries.length - folders;
  return (
    <Group gap="xs" data-testid="builder-root-status" data-state="ready">
      <Icon icon="mdi:check-circle" width={16} color={`var(--mantine-color-${accent.secondary}-6)`} />
      <Text size="sm">
        {probe.listing.root_label || current}: {plural(folders, 'folder')}, {plural(files, 'file')} at the top
        {probe.listing.truncated ? ' (and more)' : ''}.
      </Text>
    </Group>
  );
};

interface SourceStepProps {
  server: ServerRoot | null;
  standalone: StandaloneRoot | null;
  localDataRootsEnabled: boolean;
  project: BuilderProjectFields;
  dispatch: React.Dispatch<BuilderAction>;
  remote: boolean;
  /** Names of the projects that exist (server mode). */
  existingNames: string[];
  /** What Depictio recognised in the folder, and the template it offers
   *  (server mode). */
  templateStart?: React.ReactNode;
  /** The name, description and visibility came from "New project". */
  projectGiven?: boolean;
}

export const REALTIME_EVENTS_OFF_REASON =
  'Real-time events are off on this server (DEPICTIO_EVENTS_ENABLED)';
const REALTIME_STANDALONE_WARNING = 'Takes effect only on a server with real-time events on';
const REALTIME_DESCRIPTION =
  'Live-update dashboards when new data is ingested (depictio watch, depictio ingest or Data refresh).';
const REALTIME_S3_NOTE = 'No watcher for S3: re-ingest with Data refresh or a scheduled depictio ingest.';

/** The realtime switch, gated on whether the server has real-time events. */
const RealtimeSwitch: React.FC<{
  checked: boolean;
  remote: boolean;
  onChange: (checked: boolean) => void;
}> = ({ checked, remote, onChange }) => {
  const accent = useBrandAccents();
  const mode = useBuilderMode();
  const { capabilities } = useBuilderCapabilities();
  const eventsEnabled = capabilities.realtime.events_enabled;
  const off = mode === 'server' && eventsEnabled === false;
  return (
    <Stack gap={4}>
      <Switch
        label="Realtime"
        description={
          <>
            {REALTIME_DESCRIPTION}
            {remote && (
              <>
                <br />
                {REALTIME_S3_NOTE}
              </>
            )}
          </>
        }
        checked={checked && !off}
        disabled={off}
        onChange={(e) => onChange(e.currentTarget.checked)}
        color={accent.secondary}
        data-testid="builder-project-realtime"
      />
      {off && (
        <Group gap={6} wrap="nowrap" pl={54} data-testid="builder-project-realtime-reason">
          <Icon icon="mdi:lock-outline" width={14} color="var(--mantine-color-dimmed)" style={{ flexShrink: 0 }} />
          <Text size="xs" c="dimmed">
            {REALTIME_EVENTS_OFF_REASON}
          </Text>
        </Group>
      )}
      {mode === 'standalone' && (
        <Group gap={6} wrap="nowrap" pl={54} data-testid="builder-project-realtime-warning">
          <Icon icon="mdi:alert-outline" width={14} color="var(--mantine-color-yellow-6)" style={{ flexShrink: 0 }} />
          <Text size="xs" c="dimmed">
            {REALTIME_STANDALONE_WARNING}
          </Text>
        </Group>
      )}
    </Stack>
  );
};

/** Settings most projects leave alone, folded under a one-line summary of their values. */
const MoreOptions: React.FC<{ summary: string; children: React.ReactNode }> = ({ summary, children }) => {
  const [open, setOpen] = useState(false);
  return (
    <div data-testid="builder-project-more">
      <Button
        variant="subtle"
        size="compact-sm"
        color="gray"
        justify="flex-start"
        leftSection={<Icon icon={open ? 'mdi:chevron-down' : 'mdi:chevron-right'} width={16} />}
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        data-testid="builder-project-more-toggle"
      >
        <Group gap={8} wrap="nowrap" component="span">
          <Text span size="sm" fw={600} inherit>
            More options
          </Text>
          <Text span size="xs" c="dimmed" fw={400} data-testid="builder-project-more-summary">
            {summary}
          </Text>
        </Group>
      </Button>
      <Collapse in={open}>
        <Stack gap="sm" pt={6} pl={4}>
          {children}
        </Stack>
      </Collapse>
    </div>
  );
};

export const SourceStep: React.FC<SourceStepProps> = ({
  server,
  standalone,
  localDataRootsEnabled,
  project,
  dispatch,
  remote,
  existingNames,
  templateStart = null,
  projectGiven = false,
}) => {
  const accent = useBrandAccents();
  const name = project.name.trim();
  const nameUsed = name.length > 0 && existingNames.some((n) => n.toLowerCase() === name.toLowerCase());
  // A given project opens folded, unless its name needs fixing.
  const [editingProject, setEditingProject] = useState(false);
  const folded = projectGiven && !editingProject && name.length > 0 && !nameUsed;
  const patch = (p: Partial<BuilderProjectFields>) => dispatch({ type: 'project/patch', patch: p });

  return (
    <Stack gap="md" p="md" maw={820} mx="auto" data-testid="builder-source-step">
      <Paper withBorder radius="md" p="md">
        <Stack gap="sm">
          <SectionTitle icon="mdi:folder-search-outline">Where the files are</SectionTitle>
          {server && (
            <>
              <TextInput
                label="Data root"
                description={
                  localDataRootsEnabled
                    ? 'A folder on this server (a full path, or one starting with ~/) or an s3:// location.'
                    : 'The s3:// location holding the data.'
                }
                required
                placeholder={localDataRootsEnabled ? '~/results/survey' : 's3://bucket/results/survey/'}
                value={server.value}
                onChange={(e) => server.setValue(e.currentTarget.value)}
                leftSection={<Icon icon="mdi:folder-outline" width={16} />}
                error={server.inputError}
                spellCheck={false}
                inputContainer={(input) =>
                  server.browseEnabled ? (
                    <Group gap="xs" wrap="nowrap" align="flex-start">
                      <Box style={{ flex: 1, minWidth: 0 }}>{input}</Box>
                      <Button
                        variant="default"
                        leftSection={<Icon icon="mdi:folder-open-outline" width={16} />}
                        onClick={server.openBrowser}
                        data-testid="builder-root-browse"
                      >
                        Browse
                      </Button>
                    </Group>
                  ) : (
                    input
                  )
                }
                data-testid="builder-root-input"
              />
              {server.privateBucket}
              <ProbeLine probe={server.probe} current={server.trimmed} hint={server.refusalHint} />
            </>
          )}
          {standalone && (
            <>
              {standalone.status === 'loading' && (
                <Group gap="xs">
                  <Loader size="xs" color={accent.secondary} />
                  <Text size="sm" c="dimmed">
                    Asking the builder server which folder it serves...
                  </Text>
                </Group>
              )}
              {standalone.status === 'error' && (
                <Alert color="red" variant="light" icon={<Icon icon="mdi:alert-circle-outline" width={16} />}>
                  <Stack gap="xs" align="flex-start">
                    <Text size="sm">{standalone.error}</Text>
                    <Button size="xs" variant="light" color="red" onClick={standalone.retry}>
                      Try again
                    </Button>
                  </Stack>
                </Alert>
              )}
              {standalone.status === 'ready' && (
                <Stack gap={6}>
                  <Group gap="xs" wrap="nowrap" align="flex-start">
                    <Text size="xs" fw={700} c="dimmed" tt="uppercase" w={96} pt={4} style={{ flexShrink: 0 }}>
                      Data root
                    </Text>
                    <ShownPath
                      path={standalone.context.data_root}
                      launchDir={standalone.context.launch_dir}
                      home={standalone.context.home}
                      testId="builder-root-fixed"
                    />
                  </Group>
                  <Group gap="xs" wrap="nowrap" align="flex-start">
                    <Text size="xs" fw={700} c="dimmed" tt="uppercase" w={96} pt={4} style={{ flexShrink: 0 }}>
                      Writes to
                    </Text>
                    <ShownPath
                      path={standalone.context.out_dir}
                      launchDir={standalone.context.launch_dir}
                      home={standalone.context.home}
                    />
                    <StatusBadge color={standalone.context.writable ? 'green' : 'yellow'}>
                      {standalone.context.writable ? 'writable' : 'read-only'}
                    </StatusBadge>
                  </Group>
                  <Text size="xs" c="dimmed">
                    The folder this builder was started on. To use another one, start{' '}
                    <Text span ff="monospace" size="xs">
                      depictio project-builder &lt;dir&gt;
                    </Text>{' '}
                    on it.
                  </Text>
                </Stack>
              )}
            </>
          )}
        </Stack>
      </Paper>

      {templateStart}

      {folded ? (
        <Paper withBorder radius="md" p="md" data-testid="builder-project-summary">
          <Group justify="space-between" wrap="nowrap" align="flex-start">
            <Stack gap={4} style={{ minWidth: 0 }}>
              <SectionTitle icon="mdi:folder-star-outline">Project</SectionTitle>
              <Group gap="xs" wrap="nowrap">
                <Text fw={600} truncate>
                  {name}
                </Text>
                <FactBadge icon={project.is_public ? 'mdi:earth' : 'mdi:lock-outline'}>
                  {project.is_public ? 'public' : 'private'}
                </FactBadge>
              </Group>
              {project.description.trim() && (
                <Text size="sm" c="dimmed" lineClamp={2}>
                  {project.description}
                </Text>
              )}
              <Text size="xs" c="dimmed">
                As entered in New project.
              </Text>
            </Stack>
            <Button
              variant="subtle"
              size="xs"
              color={accent.secondary}
              leftSection={<Icon icon="mdi:pencil-outline" width={14} />}
              onClick={() => setEditingProject(true)}
              data-testid="builder-project-edit"
            >
              Edit
            </Button>
          </Group>
        </Paper>
      ) : (
      <Paper withBorder radius="md" p="md">
        <Stack gap="sm">
          <SectionTitle icon="mdi:folder-star-outline">Project</SectionTitle>
          <TextInput
            label="Project name"
            description="Give the project a descriptive name"
            required
            placeholder="e.g. Coastal survey 2024"
            value={project.name}
            onChange={(e) => patch({ name: e.currentTarget.value })}
            leftSection={<Icon icon="mdi:folder-outline" width={16} />}
            error={nameUsed ? 'A project with this name already exists.' : undefined}
            data-testid="builder-project-name"
          />
          <Textarea
            label="Description"
            placeholder="Optional: what this project is about"
            value={project.description}
            onChange={(e) => patch({ description: e.currentTarget.value })}
            autosize
            minRows={2}
            maxRows={5}
            data-testid="builder-project-description"
          />
          <MoreOptions
            summary={`${project.is_public ? 'Public' : 'Private'} · Realtime ${project.realtime ? 'on' : 'off'}`}
          >
            <Stack gap={4}>
              {/* As the projects list shows visibility: earth on green, lock on grape. */}
              <SegmentedControl
                size="xs"
                w={220}
                value={project.is_public ? 'public' : 'private'}
                onChange={(v) => patch({ is_public: v === 'public' })}
                color={project.is_public ? 'green' : 'grape'}
                data={[
                  {
                    value: 'private',
                    label: (
                      <Group gap={4} justify="center" wrap="nowrap" component="span">
                        <Icon icon="mdi:lock-outline" width={13} />
                        <span>Private</span>
                      </Group>
                    ),
                  },
                  {
                    value: 'public',
                    label: (
                      <Group gap={4} justify="center" wrap="nowrap" component="span">
                        <Icon icon="mdi:earth" width={13} />
                        <span>Public</span>
                      </Group>
                    ),
                  },
                ]}
                data-testid="builder-project-public"
              />
              <Text size="xs" c="dimmed">
                {project.is_public
                  ? 'Public: every user of the instance can see this project.'
                  : 'Private: only you, and whoever you share it with, can see this project.'}
              </Text>
            </Stack>
            <RealtimeSwitch
              checked={project.realtime}
              remote={remote}
              onChange={(realtime) => patch({ realtime })}
            />
          </MoreOptions>
        </Stack>
      </Paper>
      )}
    </Stack>
  );
};
