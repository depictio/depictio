import React, { useEffect, useMemo, useState } from 'react';
import {
  Accordion,
  Alert,
  Anchor,
  Badge,
  Code,
  Collapse,
  CopyButton,
  Divider,
  Group,
  Modal,
  ScrollArea,
  Stack,
  Switch,
  Table,
  Text,
  TextInput,
  Tooltip,
  UnstyledButton,
  ActionIcon,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import type { DashboardData } from 'depictio-react-core';
import {
  describeRevisionMismatch,
  fetchProject,
  readTemplateRevision,
  templateRevisionMismatch,
  Z_LAYERS,
} from 'depictio-react-core';
import {
  parseTemplateOrigin,
  TemplateChip,
  TemplateSourceLogo,
  type ParsedTemplate,
} from '../projects/template';
import { AI_COLOR, AI_ICON } from 'depictio-react-ai';
import RunProvenanceCard from '../projects/detail/RunProvenanceCard';
import { formatDateTime } from '../lib/datetime';
import {
  isUnsetProvenanceValue,
  matchesProvenanceQuery,
  type ProvenanceEntryLike,
} from '../lib/provenance';

interface DashboardInfoBodyProps {
  dashboard: DashboardData | null;
  /** False while the host surface is hidden, which skips the project fetch. */
  active?: boolean;
}

/** "yyyy-mm-dd HH:MM" in the viewer's local timezone — same format the
 *  dashboards list uses. */
function formatTimestamp(raw: string): string {
  return formatDateTime(raw, raw);
}

/** Pull the first owner's email from a permissions blob, regardless of
 *  exact shape (server uses ``permissions.owners[].email``). */
function pickOwnerEmail(dashboard: DashboardData | null): string | null {
  const perms = dashboard?.permissions as { owners?: Array<{ email?: string }> } | undefined;
  return perms?.owners?.[0]?.email ?? null;
}

/** The run provenance a project's `template_origin` carries, flattened for
 *  display; empty when the project was not built from a template run. */
export function readRunProvenance(templateOrigin: unknown): {
  entries: ProvenanceEntryLike[];
  files: string[];
} {
  const origin = templateOrigin as {
    run_provenance?: Array<{
      source?: string;
      key?: string;
      value?: string;
      group?: string;
      highlight?: boolean;
    }>;
    run_provenance_files?: unknown;
  } | null;
  const entries = Array.isArray(origin?.run_provenance)
    ? origin.run_provenance
        .filter((e) => e && e.key)
        .map((e) => ({
          source: String(e.source ?? ''),
          key: String(e.key),
          value: String(e.value ?? ''),
          group: String(e.group ?? 'Other'),
          highlight: Boolean(e.highlight),
        }))
    : [];
  const files = Array.isArray(origin?.run_provenance_files)
    ? origin.run_provenance_files.map(String)
    : [];
  return { entries, files };
}

/** Re-group the flat entry list the way the report's endpoint already does —
 *  consecutive runs of the same group, in collection order. */
export function groupRunProvenance(
  entries: ProvenanceEntryLike[],
): Array<{ group: string; entries: ProvenanceEntryLike[] }> {
  const out: Array<{ group: string; entries: ProvenanceEntryLike[] }> = [];
  for (const e of entries) {
    const name = e.group || 'Other';
    const last = out[out.length - 1];
    if (last && last.group === name) last.entries.push(e);
    else out.push({ group: name, entries: [e] });
  }
  return out;
}

/**
 * Read-only metadata about the current dashboard: the same fields the
 * dashboards list shows (project, owner, visibility, modified date) plus the
 * dashboard / project IDs.
 *
 * Surface-agnostic. `SettingsDrawer` renders it in a right-hand drawer; the
 * inspector's Info tab renders it docked whenever no component is selected.
 */
const DashboardInfoBody: React.FC<DashboardInfoBodyProps> = ({ dashboard, active = true }) => {
  const [projectName, setProjectName] = useState<string | null>(null);
  // Raw template_origin blob from the dashboard's owning project (when
  // instantiated from a template), so we can render a TemplateChip.
  const [projectTemplateOrigin, setProjectTemplateOrigin] = useState<unknown>(null);

  const dashboardId =
    (dashboard?.dashboard_id as string | undefined) ||
    (dashboard?._id as string | undefined) ||
    null;
  const projectId = (dashboard?.project_id as string | undefined) || null;
  const title = (typeof dashboard?.title === 'string' && dashboard.title) || null;
  const subtitle = (typeof dashboard?.subtitle === 'string' && dashboard.subtitle) || null;
  const ownerEmail = pickOwnerEmail(dashboard);
  const isPublic = Boolean(dashboard?.is_public);
  const lastSavedRaw =
    (typeof dashboard?.last_saved_ts === 'string' && dashboard.last_saved_ts) || null;
  const lastSaved = lastSavedRaw ? formatTimestamp(lastSavedRaw) : null;
  const realtimeEnabled = Boolean(
    (dashboard?.project_realtime as { enabled?: boolean } | undefined)?.enabled,
  );
  const isMainTab =
    typeof dashboard?.is_main_tab === 'boolean' ? (dashboard.is_main_tab as boolean) : null;
  const parentDashboardId = (dashboard?.parent_dashboard_id as string | undefined) || null;
  // Only an unreviewed draft is worth a row; a promoted dashboard reads like
  // any other.
  const aiDraft = dashboard?.ai_generation?.status === 'draft' ? dashboard.ai_generation : null;

  // Resolve project_id → project.name + template_origin asynchronously.
  // Skip enrichment to keep the request small (we only need name +
  // template_origin, which the lite payload already carries).
  useEffect(() => {
    if (!projectId || !active) {
      setProjectName(null);
      setProjectTemplateOrigin(null);
      return;
    }
    let cancelled = false;
    fetchProject(projectId, { skipEnrichment: true })
      .then(({ project }) => {
        if (cancelled) return;
        setProjectName(project.name ?? null);
        setProjectTemplateOrigin((project as { template_origin?: unknown }).template_origin ?? null);
      })
      .catch(() => {
        if (cancelled) return;
        setProjectName(null);
        setProjectTemplateOrigin(null);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, active]);

  const parsedTemplate = parseTemplateOrigin(projectTemplateOrigin);

  // The run-provenance keys the template flagged as highlights — the primer /
  // truncation / filtering settings a reader needs to interpret the dashboard.
  // The complete listing lives in the ingestion report; this is the digest.
  const { entries: runProvenance, files: runProvenanceFiles } =
    readRunProvenance(projectTemplateOrigin);

  return (
    <Stack gap="md">
      {title && (
        <Stack gap={2}>
          <Text size="lg" fw={600}>
            {title}
          </Text>
          {subtitle && (
            <Text size="sm" c="dimmed">
              {subtitle}
            </Text>
          )}
        </Stack>
      )}

      <Divider />

      <Stack gap="sm">
        <MetaRow
          icon="mdi:jira"
          color="teal"
          label="Project"
          value={
            projectName && projectId ? (
              <Tooltip label={`Open project: ${projectName}`} withArrow withinPortal>
                <Anchor
                  href={`/projects/${projectId}`}
                  size="sm"
                  fw={500}
                  style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}
                >
                  {projectName}
                  <Icon icon="mdi:open-in-new" width={12} />
                </Anchor>
              </Tooltip>
            ) : projectName ? (
              <Text size="sm" fw={500}>
                {projectName}
              </Text>
            ) : (
              <Text size="sm" c="dimmed">
                {projectId ? 'Loading…' : '—'}
              </Text>
            )
          }
        />
        {parsedTemplate && (
          <MetaRow
            icon="mdi:source-branch"
            color="green"
            label="Template"
            value={
              <Stack gap={4}>
                <TemplateChip parsed={parsedTemplate} verbose />
                <TemplateRevisionNote
                  dashboardOrigin={dashboard?.template_origin}
                  projectOrigin={projectTemplateOrigin}
                />
              </Stack>
            }
          />
        )}
        {projectId && (
          <MetaRow
            icon="mdi:clipboard-check-outline"
            color="indigo"
            label="Ingestion"
            value={
              <Anchor href={`/projects/${projectId}#ingestion`} size="sm" fw={500}>
                View ingestion report
              </Anchor>
            }
          />
        )}
        {runProvenance.length > 0 && (
          <MetaRow
            icon="mdi:tune-variant"
            color="orange"
            label="Run parameters"
            value={
              <RunParameters
                entries={runProvenance}
                files={runProvenanceFiles}
                projectId={projectId}
                template={parsedTemplate}
              />
            }
          />
        )}
        {ownerEmail && (
          <MetaRow
            icon="mdi:account-circle-outline"
            color="blue"
            label="Owner"
            value={<Text size="sm">{ownerEmail}</Text>}
          />
        )}
        <MetaRow
          icon={isPublic ? 'mdi:earth' : 'mdi:lock'}
          color={isPublic ? 'teal' : 'violet'}
          label="Visibility"
          value={
            <Badge color={isPublic ? 'teal' : 'violet'} variant="light" size="md">
              {isPublic ? 'Public' : 'Private'}
            </Badge>
          }
        />
        {aiDraft && (
          <MetaRow
            icon={AI_ICON}
            color={AI_COLOR}
            label="AI draft"
            value={
              <Group gap="xs" wrap="nowrap">
                <Badge color={AI_COLOR} variant="light" size="md">
                  Not yet promoted
                </Badge>
                <Text size="xs" c="dimmed" lineClamp={1}>
                  {aiDraft.model}
                </Text>
              </Group>
            }
          />
        )}
        {lastSaved && (
          <MetaRow
            icon="mdi:clock-outline"
            color="gray"
            label="Last modified"
            value={<Text size="sm">{lastSaved}</Text>}
          />
        )}
        {realtimeEnabled && (
          <MetaRow
            icon="mdi:flash"
            color="orange"
            label="Realtime"
            value={
              <Badge color="orange" variant="light" size="md">
                Enabled
              </Badge>
            }
          />
        )}
        {isMainTab === false && parentDashboardId && (
          <MetaRow
            icon="mdi:tab"
            color="grape"
            label="Parent tab"
            value={<Code>{parentDashboardId}</Code>}
          />
        )}
      </Stack>

      {(dashboardId || projectId) && (
        <IdentifiersBlock dashboardId={dashboardId} projectId={projectId} />
      )}
    </Stack>
  );
};

/**
 * Which revision of its template the dashboard comes from, under the template
 * chip: "Template revision v1.2.0 · imported <date>", and a warning when the
 * project was ingested with another revision than the one the dashboard was
 * imported from. A dashboard with no stamp (built in the viewer, or imported
 * before stamps existed) falls back to the project's revision, so the line
 * still says which revision the project runs.
 */
const TemplateRevisionNote: React.FC<{
  dashboardOrigin: unknown;
  projectOrigin: unknown;
}> = ({ dashboardOrigin, projectOrigin }) => {
  const dashboard = readTemplateRevision(dashboardOrigin);
  const project = readTemplateRevision(projectOrigin);
  const mismatch = templateRevisionMismatch(dashboardOrigin, projectOrigin);
  if (!dashboard && !project) return null;
  return (
    <Stack gap={4} data-testid="template-revision">
      {dashboard ? (
        <Text size="xs" c="dimmed">
          Template revision <b>v{dashboard.version}</b>
          {dashboard.at ? ` · imported ${formatTimestamp(dashboard.at)}` : ''}
        </Text>
      ) : project ? (
        <Text size="xs" c="dimmed">
          Template revision <b>v{project.version}</b> (project)
        </Text>
      ) : null}
      {mismatch && (
        <Alert
          color="yellow"
          variant="light"
          p="xs"
          icon={<Icon icon="mdi:alert-outline" width={16} />}
          data-testid="template-revision-mismatch"
        >
          <Text size="xs">
            {describeRevisionMismatch(mismatch)} Ingest again with --reset-dashboards to bring it up
            to date; edits made in the viewer are lost.
          </Text>
        </Alert>
      )}
    </Stack>
  );
};

interface MetaRowProps {
  icon: string;
  /** Mantine palette name (e.g. `teal`), not a CSS value — the row builds the
   *  var itself so call sites stay on the theme rather than hand-writing it. */
  color: string;
  label: string;
  value: React.ReactNode;
}

const MetaRow: React.FC<MetaRowProps> = ({ icon, color, label, value }) => (
  <Group gap="sm" wrap="nowrap" align="center">
    <Icon icon={icon} width={20} color={`var(--mantine-color-${color}-6)`} />
    <Stack gap={0} style={{ flex: 1, minWidth: 0 }}>
      <Text size="xs" c="dimmed" tt="uppercase" fw={700}>
        {label}
      </Text>
      {value}
    </Stack>
  </Group>
);

/**
 * Dashboard / project IDs, folded by default: technical detail for someone
 * filing an issue or calling the API, not something a reader needs on every
 * open. Local state, so the drawer and the inspector's Info tab each start
 * folded.
 */
const IdentifiersBlock: React.FC<{ dashboardId: string | null; projectId: string | null }> = ({
  dashboardId,
  projectId,
}) => {
  const [open, setOpen] = useState(false);
  return (
    <Stack gap="xs" data-testid="dashboard-identifiers">
      <UnstyledButton
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        data-testid="dashboard-identifiers-toggle"
      >
        <Divider
          labelPosition="left"
          my={4}
          label={
            <Group gap={4} wrap="nowrap">
              <Icon icon={open ? 'mdi:chevron-down' : 'mdi:chevron-right'} width={14} />
              <span>Identifiers</span>
            </Group>
          }
        />
      </UnstyledButton>
      <Collapse in={open}>
        <Stack gap="xs">
          {dashboardId && <CopyableId label="Dashboard ID" value={dashboardId} />}
          {projectId && <CopyableId label="Project ID" value={projectId} />}
        </Stack>
      </Collapse>
    </Stack>
  );
};

const CopyableId: React.FC<{ label: string; value: string }> = ({ label, value }) => (
  <Group gap="xs" wrap="nowrap" align="center">
    <Stack gap={0} style={{ flex: 1, minWidth: 0 }}>
      <Text size="xs" c="dimmed" tt="uppercase" fw={700}>
        {label}
      </Text>
      <Code style={{ overflowWrap: 'anywhere' }}>{value}</Code>
    </Stack>
    <CopyButton value={value} timeout={1500}>
      {({ copied, copy }) => (
        <Tooltip label={copied ? 'Copied' : 'Copy'} withArrow withinPortal>
          <ActionIcon variant="subtle" color={copied ? 'teal' : 'gray'} size="sm" onClick={copy}>
            <Icon icon={copied ? 'mdi:check' : 'mdi:content-copy'} width={14} />
          </ActionIcon>
        </Tooltip>
      )}
    </CopyButton>
  </Group>
);

/**
 * The pipeline's own settings, from a 400px drawer.
 *
 * Two levels, because the two readings want different room. The template's
 * `provenance.highlight` keys stay inline — the handful of settings needed to
 * read the dashboard at all (primers, truncation, filtering thresholds), short
 * enough for a key/value table at panel width. Everything else opens in a
 * modal running the SAME component as the ingestion report, rather than a
 * cramped copy of it: a 235-row grouped table needs the width, and one
 * implementation means one behaviour to learn.
 *
 * Highlighting therefore decides the ORDER of discovery, not what exists —
 * which is what keeps the mechanism honest for a pipeline whose template
 * names no highlight at all.
 */
const RunParameters: React.FC<{
  entries: ProvenanceEntryLike[];
  files: string[];
  projectId: string | null;
  /** The template the project was instantiated from, when there is one — it
   *  names who wrote the files these values were read from. */
  template: ParsedTemplate | null;
}> = ({ entries, files, projectId, template }) => {
  const [modalOpen, setModalOpen] = useState(false);
  const highlights = useMemo(() => entries.filter((e) => e.highlight), [entries]);

  const groups = useMemo(() => groupRunProvenance(entries), [entries]);

  return (
    <>
      <Accordion
        variant="default"
        chevronPosition="left"
        styles={{
          item: { border: 'none' },
          control: { padding: 0 },
          content: { padding: 0 },
          label: { padding: 0 },
        }}
      >
        <Accordion.Item value="run-params">
          <Accordion.Control>
            <Text size="sm" fw={500}>
              {highlights.length > 0
                ? `${highlights.length} key settings`
                : `${entries.length} parameters`}
            </Text>
          </Accordion.Control>
          <Accordion.Panel>
            {highlights.length > 0 && (
              <Table verticalSpacing={2} withRowBorders={false}>
                <Table.Tbody>
                  {highlights.map((e) => (
                    <Table.Tr key={e.key}>
                      <Table.Td px={0} w={150}>
                        <Text size="xs" fw={500} style={{ overflowWrap: 'anywhere' }}>
                          {e.key}
                        </Text>
                      </Table.Td>
                      <Table.Td px={0}>
                        <Code fz={11} style={{ overflowWrap: 'anywhere' }}>
                          {e.value}
                        </Code>
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            )}
            <Group gap="sm" mt={6} wrap="nowrap">
              <Anchor
                component="button"
                type="button"
                size="xs"
                fw={500}
                onClick={() => setModalOpen(true)}
              >
                All {entries.length} parameters →
              </Anchor>
              {projectId && (
                <Anchor href={`/projects/${projectId}#ingestion`} size="xs" fw={500}>
                  Ingestion report →
                </Anchor>
              )}
            </Group>
          </Accordion.Panel>
        </Accordion.Item>
      </Accordion>

      <RunParametersModal
        opened={modalOpen}
        onClose={() => setModalOpen(false)}
        template={template}
        groups={groups}
        files={files}
      />
    </>
  );
};

/**
 * Every parameter the run recorded, in a dialog: the Settings drawer's "All
 * parameters" and a dashboard's own `params:` links (RunParametersHost) open
 * the same one.
 */
export const RunParametersModal: React.FC<{
  opened: boolean;
  onClose: () => void;
  template: ParsedTemplate | null;
  groups: Array<{ group: string; entries: ProvenanceEntryLike[] }>;
  files: string[];
  /** Pre-filled search, e.g. `dada2` from a `params:dada2` link. */
  initialQuery?: string;
}> = ({ opened, onClose, template, groups, files, initialQuery }) => (
  <Modal
    opened={opened}
    onClose={onClose}
    title={<RunParametersTitle template={template} />}
    // Centre the title on the dialog's own axis. Mantine lays the header
    // out as title-then-close with asymmetric padding, so a title box that
    // merely grows still ends up short of centre by half the button. Take
    // the button out of the flow instead and the title box is the header.
    styles={{
      header: { position: 'relative', justifyContent: 'center', paddingRight: 16 },
      title: { flex: 1, marginRight: 0 },
      close: { position: 'absolute', top: 12, right: 12 },
    }}
    size="xl"
    // Above the Settings drawer that may have opened it.
    zIndex={Z_LAYERS.nestedOverlay}
    scrollAreaComponent={ScrollArea.Autosize}
  >
    <Stack gap="sm">
      <ProvenanceOriginNote template={template} />
      <RunProvenanceCard
        groups={groups}
        files={files}
        withCard={false}
        withHeading={false}
        initialQuery={initialQuery}
      />
    </Stack>
  </Modal>
);

/**
 * Modal header for the run parameters: the pipeline's brand mark, then the
 * template that wrote the values underneath the title.
 *
 * The mark comes from the template-source registry, so a Snakemake or Galaxy
 * template gets its own without a second code path — but in practice this
 * reads "nf-core", because nf-core is where the convention these values are
 * collected under comes from.
 */
const RunParametersTitle: React.FC<{ template: ParsedTemplate | null }> = ({ template }) => (
  <Group gap="sm" wrap="nowrap" align="center" justify="center">
    {template ? (
      <TemplateSourceLogo source={template.source} size={30} />
    ) : (
      <Icon icon="mdi:tune-variant" width={28} color="var(--mantine-color-orange-6)" />
    )}
    <Stack gap={0}>
      <Text fw={700} size="lg" ta="center">
        Run parameters
      </Text>
      {template && (
        <Text size="sm" fw={500} ff="monospace" ta="center">
          {template.repo ? `${template.source}/${template.repo}` : template.source}
          {template.version ? ` v${template.version.replace(/^v/i, '')}` : ''}
        </Text>
      )}
    </Stack>
  </Group>
);

/**
 * Where these values came from, which is the one thing a reader can get wrong
 * here.
 *
 * Nothing on this screen is Depictio's own reading of the data: the CLI parses
 * files the run left behind and stores what they said. Saying so matters most
 * for nf-core, whose `pipeline_info/` dump is a convention of the nf-core
 * template rather than a Nextflow feature, which is exactly why a pipeline
 * from outside that ecosystem has to name its own files in the template.
 */
const ProvenanceOriginNote: React.FC<{ template: ParsedTemplate | null }> = ({ template }) => (
  <Alert
    variant="light"
    color="gray"
    p="sm"
    radius="md"
    icon={<Icon icon="mdi:file-document-outline" width={18} />}
  >
    <Text size="sm">
      Depictio computes none of these values. They are read at ingestion from the files the run
      itself wrote.{' '}
      {template?.source.toLowerCase() === 'nf-core' ? (
        <>
          Every nf-core pipeline dumps <Code fz={12}>pipeline_info/params_*.json</Code> and a
          software versions YAML when it finishes. Nextflow on its own writes neither, so a
          pipeline from outside nf-core declares its own provenance files in its template.
        </>
      ) : (
        <>Which files to read is declared by the template that created this project.</>
      )}
    </Text>
  </Alert>
);

export default DashboardInfoBody;
