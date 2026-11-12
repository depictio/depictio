import React, { useEffect, useMemo, useState } from 'react';
import {
  Accordion,
  Alert,
  Anchor,
  Badge,
  Button,
  Card,
  Code,
  Collapse,
  Divider,
  Grid,
  Group,
  Loader,
  Modal,
  Paper,
  Progress,
  ScrollArea,
  Stack,
  Text,
  Textarea,
  ThemeIcon,
  Title,
  Tooltip,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import { fetchAgentRun } from '../api';
import { useAnalysisReport } from '../hooks';
import { AI_COLOR, AI_ICON, aiColorVar } from '../icons';
import { renderInlineMarkdown } from 'depictio-react-core';
import { countVerdicts, overallVerdictLine } from '../agentProgress';
import { findingThreadIds } from '../agentRuns';
import { humanizeIds } from '../agentNames';
import type { NameLookup } from '../agentNames';
import { reportStatusVisual, verdictVisual, VERDICT_ORDER } from '../agentVisuals';
import { useDashboardNames } from '../useDashboardNames';
import MarkdownLite, { renderInline } from './MarkdownLite';
import type {
  AgentFindingFilter,
  AgentReportEvidence,
  AgentReportFinding,
  AgentRun,
  AnalysisReport,
  Finding,
} from '../types';
import ExecutionTrace from './ExecutionTrace';

interface Props {
  dashboardId: string;
  opened: boolean;
  onClose: () => void;
  /** Active InteractiveFilter list, forwarded so the default collection
   *  is loaded with the rows the user currently sees. */
  activeFilters?: unknown[];
  /** Report to show on opening (a team run's report), picked from the
   *  dashboard's history once it loads. */
  initialReportId?: string | null;
  /** Takes the reader to a figure: the host closes nothing, this modal does.
   *  `dashboardId` is the tab holding it (null when the report does not say). */
  onOpenComponent?: (dashboardId: string | null, componentIndex: string) => void;
  /** Sets the dashboard's filter widgets to what a finding shows. */
  onApplyFilters?: (filters: AgentFindingFilter[], dashboardId: string | null) => void;
  /** Whether `onApplyFilters` has a widget to set for these filters; the
   *  button is hidden when it has none. Defaults to true. */
  canApplyFilters?: (filters: AgentFindingFilter[], dashboardId: string | null) => boolean;
  /** Opens the comments drawer on a note an agent team wrote. */
  onOpenThread?: (threadId: string) => void;
}

const CONFIDENCE_COLOR: Record<Finding['confidence'], string> = {
  low: 'gray',
  medium: 'blue',
  high: 'teal',
};

function formatDuration(ms: number): string {
  const s = Math.round(ms / 1000);
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

/** The stats line under a report: the analysis budget for `/ai/analyze`
 *  reports; for an agent's report, the run behind it (team, tool calls, cost,
 *  duration) once loaded. Zero stats an agent report never fills are left out. */
export function reportStats(report: AnalysisReport, run: AgentRun | null): string {
  const parts: string[] = [report.model];
  if (report.agent) {
    if (run) {
      const team = run.team?.length ?? 0;
      if (team) parts.push(`team of ${team}`);
      const calls = run.budget?.tool_calls ?? 0;
      if (calls) parts.push(`${calls} tool ${calls === 1 ? 'call' : 'calls'}`);
      const spent = run.budget?.spent_usd ?? 0;
      if (spent > 0) parts.push(spent < 0.01 ? '<$0.01' : `$${spent.toFixed(2)}`);
      const start = Date.parse(run.created_at);
      const end = run.finished_at ? Date.parse(run.finished_at) : NaN;
      if (Number.isFinite(start) && Number.isFinite(end) && end > start) {
        parts.push(formatDuration(end - start));
      }
    }
    const b = report.budget_spent;
    if (b.steps > 0) parts.push(`${b.steps} steps`);
    if (b.tokens > 0) parts.push(`${b.tokens.toLocaleString()} tokens`);
    return parts.filter(Boolean).join(' · ');
  }
  const b = report.budget_spent;
  parts.push(`${b.steps} steps`, `${b.tokens.toLocaleString()} tokens`, `${Math.round(b.seconds)}s`);
  return parts.filter(Boolean).join(' · ');
}

/**
 * Full-screen surface for read-only analysis runs.
 *
 * This is deliberately not a chat: the deliverable is a report — a
 * summary plus findings, each pinned to the executed steps that prove it
 * and, for a team's report, to the figure it is about. There is no Apply
 * button for dashboard changes anywhere in this surface and never will be;
 * the server strips actions in this mode. A team's finding can only open its
 * figure or set the filters that show what it saw, both the reader's click.
 */
const AIAnalysisModal: React.FC<Props> = ({
  dashboardId,
  opened,
  onClose,
  activeFilters,
  initialReportId,
  onOpenComponent,
  onApplyFilters,
  canApplyFilters,
  onOpenThread,
}) => {
  const { run, cancel, reset, pending, state, history, loadHistory } =
    useAnalysisReport(dashboardId);
  const [prompt, setPrompt] = useState('');
  const [viewing, setViewing] = useState<AnalysisReport | null>(null);

  useEffect(() => {
    if (opened) void loadHistory();
  }, [opened, loadHistory]);

  // Open on the requested report once the history holds it.
  useEffect(() => {
    if (!opened || !initialReportId) return;
    const target = history.find((h) => h.id === initialReportId);
    if (target) {
      reset();
      setViewing(target);
    }
  }, [opened, initialReportId, history, reset]);

  // The live run wins over a history selection.
  const report = state.report ?? viewing;

  // An agent report's own budget is empty: its stats come from the run.
  const runId = report?.agent?.run_id ?? null;
  const [teamRun, setTeamRun] = useState<AgentRun | null>(null);
  useEffect(() => {
    setTeamRun(null);
    if (!opened || !runId) return;
    let alive = true;
    fetchAgentRun(runId)
      .then((r) => alive && setTeamRun(r))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [opened, runId]);
  const threadsByFinding = useMemo(() => findingThreadIds(teamRun), [teamRun]);

  // Figure titles and data collection tags: the chips, and the ids that slip
  // into a summary, read as names.
  const names = useDashboardNames(dashboardId, opened && Boolean(report?.agent));
  const steps = state.report ? state.report.steps : state.steps.length ? state.steps : (viewing?.steps ?? []);

  const submit = () => {
    const text = prompt.trim();
    if (!text || pending) return;
    setViewing(null);
    void run(text, { activeFilters });
  };

  const budgetPct =
    state.budget && state.budget.max_steps > 0
      ? Math.min(100, (state.budget.steps_used / state.budget.max_steps) * 100)
      : null;

  const agentFindings = report?.agent_findings ?? [];
  const verdicts = countVerdicts(agentFindings);
  const verdictLine = overallVerdictLine(verdicts);
  const reportStatus = report ? reportStatusVisual(report.status) : null;
  const selectedId = report?.id ?? null;

  // Leaving the modal first: a click that takes the reader to the dashboard
  // must not leave a full-screen report on top of it.
  const leaveThen = <A extends unknown[]>(fn: ((...args: A) => void) | undefined) =>
    fn
      ? (...args: A) => {
          onClose();
          fn(...args);
        }
      : undefined;

  return (
    <Modal
      opened={opened}
      onClose={onClose}
      fullScreen
      title={
        <Group gap="xs">
          <Icon icon={AI_ICON} width={20} />
          <Title order={4}>Analyze this dashboard</Title>
          <Badge variant="light" color={AI_COLOR}>
            read-only
          </Badge>
        </Group>
      }
    >
      <Grid gutter="md">
        <Grid.Col span={{ base: 12, md: 8 }}>
          <Stack gap="md">
            <Group align="flex-end" gap="xs">
              <Textarea
                flex={1}
                autosize
                minRows={2}
                maxRows={5}
                label="Question"
                placeholder="e.g. Which samples are atypical relative to their own group, and on which metric?"
                value={prompt}
                onChange={(e) => setPrompt(e.currentTarget.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    submit();
                  }
                }}
              />
              {pending ? (
                <Button color="red" variant="light" onClick={cancel}>
                  Cancel
                </Button>
              ) : (
                <Button onClick={submit} disabled={!prompt.trim()}>
                  Analyze
                </Button>
              )}
            </Group>

            {pending && (
              <Group gap="xs">
                <Loader size="xs" />
                <Text size="sm" c="dimmed">
                  {state.status || 'working'}
                </Text>
                {state.budget && (
                  <Text size="xs" c="dimmed" ml="auto">
                    step {state.budget.steps_used}/{state.budget.max_steps} ·{' '}
                    {state.budget.tokens_used.toLocaleString()} tokens ·{' '}
                    {Math.round(state.budget.seconds)}s
                  </Text>
                )}
              </Group>
            )}
            {budgetPct !== null && pending && <Progress value={budgetPct} size="xs" />}

            {state.plan && (
              <Alert
                variant="light"
                color={AI_COLOR}
                icon={<Icon icon="material-symbols:route" width={16} />}
                title="Plan"
              >
                <MarkdownLite text={state.plan} />
              </Alert>
            )}

            {state.error && (
              <Alert variant="light" color="red" title="Analysis failed">
                {state.error}
              </Alert>
            )}

            {report && reportStatus && (
              <Stack gap="md">
                <Group gap="xs">
                  <Badge
                    variant="light"
                    color={reportStatus.color}
                    leftSection={<Icon icon={reportStatus.icon} width={12} />}
                  >
                    {reportStatus.label}
                  </Badge>
                  {report.agent && (
                    <Tooltip label="Written by an agent team">
                      <Badge
                        variant="light"
                        color="violet"
                        leftSection={<Icon icon="mdi:robot-outline" width={12} />}
                      >
                        {report.agent.name}
                      </Badge>
                    </Tooltip>
                  )}
                  <Text size="xs" c="dimmed">
                    {reportStats(report, teamRun)}
                  </Text>
                </Group>

                {report.narrative_md && (
                  <Paper
                    withBorder
                    radius="md"
                    p="md"
                    style={{ borderColor: aiColorVar(3) }}
                    data-testid="report-summary"
                  >
                    <Group gap="sm" align="flex-start" wrap="nowrap">
                      <ThemeIcon size={34} radius="md" variant="light" color={AI_COLOR}>
                        <Icon icon={AI_ICON} width={20} />
                      </ThemeIcon>
                      <Stack gap="xs" style={{ flex: 1, minWidth: 0 }}>
                        <Text size="sm" fw={700}>
                          {report.agent ? 'What the team found' : 'Summary'}
                        </Text>
                        <MarkdownLite text={humanizeIds(report.narrative_md, names)} />
                        {verdictLine && (
                          <Stack gap={6} data-testid="report-verdict-line">
                            <Divider />
                            <Group gap={6}>
                              {VERDICT_ORDER.filter((k) => verdicts[k] > 0).map((k) => {
                                const v = verdictVisual(k);
                                return (
                                  <Badge
                                    key={k}
                                    variant="light"
                                    color={v.color}
                                    leftSection={<Icon icon={v.icon} width={12} />}
                                  >
                                    {verdicts[k]} {v.label.toLowerCase()}
                                  </Badge>
                                );
                              })}
                            </Group>
                            <Text size="sm" fw={500}>
                              {verdictLine}
                            </Text>
                          </Stack>
                        )}
                      </Stack>
                    </Group>
                  </Paper>
                )}

                {report.findings.length > 0 && (
                  <Stack gap="xs">
                    <Title order={6}>Findings</Title>
                    {report.findings.map((f, i) => (
                      <Card key={i} withBorder radius="md" p="sm">
                        <Group gap="xs" wrap="nowrap" align="flex-start">
                          <Badge
                            size="sm"
                            variant="light"
                            color={CONFIDENCE_COLOR[f.confidence]}
                          >
                            {f.confidence}
                          </Badge>
                          <Text size="sm" flex={1}>
                            {renderInlineMarkdown(f.claim)}
                          </Text>
                          <Tooltip label="Steps this claim is grounded in">
                            <Badge size="sm" variant="outline" color="gray">
                              evidence: {f.evidence_step_ids.map((n) => `#${n}`).join(', ')}
                            </Badge>
                          </Tooltip>
                        </Group>
                      </Card>
                    ))}
                  </Stack>
                )}

                {agentFindings.length > 0 && (
                  <AgentFindings
                    key={report.id}
                    findings={agentFindings}
                    componentTitles={names.components}
                    names={names}
                    threadsByFinding={threadsByFinding}
                    onOpenComponent={leaveThen(onOpenComponent)}
                    onApplyFilters={leaveThen(onApplyFilters)}
                    canApplyFilters={canApplyFilters}
                    onOpenThread={leaveThen(onOpenThread)}
                  />
                )}

                {report.warnings.length > 0 && (
                  <Stack gap={2}>
                    {report.warnings.map((w, i) => (
                      <Text key={i} size="xs" c="dimmed">
                        {w}
                      </Text>
                    ))}
                  </Stack>
                )}
              </Stack>
            )}

            {steps.length > 0 && (
              <Stack gap="xs">
                <Title order={6}>Execution trace</Title>
                <ExecutionTrace steps={steps} />
              </Stack>
            )}
          </Stack>
        </Grid.Col>

        <Grid.Col span={{ base: 12, md: 4 }}>
          <Stack gap="xs">
            <Group gap="xs">
              <Icon icon="material-symbols:history" width={16} />
              <Title order={6}>Previous analyses</Title>
            </Group>
            <Divider />
            <ScrollArea style={{ maxHeight: 'calc(100vh - 180px)' }} offsetScrollbars>
              <Stack gap="xs">
                {history.length === 0 && (
                  <Text size="xs" c="dimmed">
                    No analyses yet for this dashboard.
                  </Text>
                )}
                {history.map((h) => (
                  <HistoryCard
                    key={h.id}
                    report={h}
                    selected={h.id === selectedId}
                    onSelect={() => {
                      reset();
                      setViewing(h);
                    }}
                  />
                ))}
              </Stack>
            </ScrollArea>
          </Stack>
        </Grid.Col>
      </Grid>
    </Modal>
  );
};

/** One past analysis: an icon for how it ended, the question, the date and,
 *  for a team's report, how its findings fared. */
const HistoryCard: React.FC<{
  report: AnalysisReport;
  selected: boolean;
  onSelect: () => void;
}> = ({ report: h, selected, onSelect }) => {
  const st = reportStatusVisual(h.status);
  const agentFindings = h.agent_findings ?? [];
  const counts = countVerdicts(agentFindings);
  const total = h.findings.length + agentFindings.length;
  return (
    <Card
      withBorder
      radius="md"
      p="sm"
      style={{
        cursor: 'pointer',
        borderColor: selected ? aiColorVar(5) : undefined,
        background: selected ? 'var(--mantine-color-default-hover)' : undefined,
      }}
      onClick={onSelect}
      data-testid="report-history-item"
    >
      <Group gap="sm" wrap="nowrap" align="flex-start">
        <Tooltip label={st.label}>
          <ThemeIcon size={26} radius="xl" variant="light" color={st.color} style={{ flexShrink: 0 }}>
            <Icon icon={h.agent ? 'mdi:account-group-outline' : st.icon} width={16} />
          </ThemeIcon>
        </Tooltip>
        <Stack gap={4} style={{ flex: 1, minWidth: 0 }}>
          <Text size="sm" lineClamp={2}>
            {h.prompt}
          </Text>
          <Text size="xs" c="dimmed">
            {new Date(h.created_at).toLocaleString()}
            {h.agent ? ' · agent team' : ''}
            {h.status !== 'complete' ? ` · ${st.label.toLowerCase()}` : ''}
          </Text>
          <Group gap={6}>
            {agentFindings.length > 0 && VERDICT_ORDER.some((k) => counts[k] > 0) ? (
              VERDICT_ORDER.filter((k) => counts[k] > 0).map((k) => {
                const v = verdictVisual(k);
                return (
                  <Tooltip key={k} label={`${counts[k]} ${v.label.toLowerCase()}`}>
                    <Badge
                      size="xs"
                      variant="light"
                      color={v.color}
                      leftSection={<Icon icon={v.icon} width={10} />}
                    >
                      {counts[k]}
                    </Badge>
                  </Tooltip>
                );
              })
            ) : (
              <Text size="xs" c="dimmed">
                {total} {total === 1 ? 'finding' : 'findings'}
              </Text>
            )}
          </Group>
        </Stack>
      </Group>
    </Card>
  );
};

const EVIDENCE_VALUES_CHARS = 400;

const EvidenceRow: React.FC<{ evidence: AgentReportEvidence; names: NameLookup }> = ({
  evidence: ev,
  names,
}) => {
  const values =
    ev.values == null
      ? null
      : (() => {
          const text = JSON.stringify(ev.values);
          return text.length > EVIDENCE_VALUES_CHARS ? `${text.slice(0, EVIDENCE_VALUES_CHARS)}…` : text;
        })();
  return (
    <Stack gap={4}>
      <Group gap={6} wrap="nowrap" align="flex-start">
        <Icon icon="material-symbols:data-object" width={14} style={{ flexShrink: 0, marginTop: 3 }} />
        <Text size="xs" style={{ minWidth: 0 }}>
          {humanizeIds(ev.note, names)}
        </Text>
      </Group>
      {ev.query && (
        <Code block fz="xs" ml={20} style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
          {ev.query}
        </Code>
      )}
      {values && (
        <Code block fz="xs" ml={20} style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
          {values}
        </Code>
      )}
    </Stack>
  );
};

/** One finding of an agent report as an accordion item: the verdict, title,
 *  confidence and the figure it is about on the header; the detail, the
 *  sceptic's reason, the actions and the folded evidence inside. */
const AgentFindingItem: React.FC<{
  finding: AgentReportFinding;
  index: number;
  componentTitles: Record<string, string>;
  names: NameLookup;
  threadIds: string[];
  onOpenComponent?: (dashboardId: string | null, componentIndex: string) => void;
  onApplyFilters?: (filters: AgentFindingFilter[], dashboardId: string | null) => void;
  canApplyFilters?: (filters: AgentFindingFilter[], dashboardId: string | null) => boolean;
  onOpenThread?: (threadId: string) => void;
}> = ({
  finding: f,
  componentTitles,
  names,
  threadIds,
  onOpenComponent,
  onApplyFilters,
  canApplyFilters,
  onOpenThread,
}) => {
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const v = f.verdict ? verdictVisual(f.verdict) : null;
  const figure = f.component_title ?? (f.component_index ? componentTitles[f.component_index] : null);
  const filters = f.filters ?? [];
  const tab = f.dashboard_id ?? null;
  const showApply =
    Boolean(onApplyFilters) &&
    filters.length > 0 &&
    // An expression filter has no widget to set: never offered.
    !filters.some((x) => x.operator === 'expr') &&
    (canApplyFilters ? canApplyFilters(filters, tab) : true);
  const showOpen = Boolean(onOpenComponent) && Boolean(f.component_index);
  return (
    <Accordion.Item value={f.finding_id ?? f.title} data-testid="report-finding">
      <Accordion.Control>
        <Group gap="sm" wrap="nowrap" align="flex-start">
          <Tooltip label={v ? `${v.label}: ${v.meaning}` : 'No verdict'} multiline w={260}>
            <ThemeIcon
              size={30}
              radius="xl"
              variant="light"
              color={v?.color ?? 'gray'}
              style={{ flexShrink: 0 }}
            >
              <Icon icon={v?.icon ?? 'material-symbols:help-outline'} width={19} />
            </ThemeIcon>
          </Tooltip>
          <Stack gap={4} style={{ flex: 1, minWidth: 0 }}>
            <Text size="sm" fw={600}>
              {f.title}
            </Text>
            <Group gap={6} wrap="wrap">
              <Badge size="xs" variant="light" color={CONFIDENCE_COLOR[f.confidence] ?? 'gray'}>
                {f.confidence} confidence
              </Badge>
              {v && (
                <Badge size="xs" variant="light" color={v.color}>
                  {v.label}
                </Badge>
              )}
              {figure && (
                <Badge
                  size="xs"
                  variant="outline"
                  color="gray"
                  maw={260}
                  leftSection={<Icon icon="mdi:chart-box-outline" width={11} />}
                >
                  {figure}
                </Badge>
              )}
              {f.tab_title && (
                <Badge
                  size="xs"
                  variant="outline"
                  color="gray"
                  maw={200}
                  leftSection={<Icon icon="mdi:tab" width={11} />}
                >
                  {f.tab_title}
                </Badge>
              )}
            </Group>
          </Stack>
        </Group>
      </Accordion.Control>
      <Accordion.Panel>
        <Stack gap="sm">
          <Text size="sm" component="div">
            {renderInline(humanizeIds(f.detail, names))}
          </Text>

          {v && f.verdict_reason && (
            <Alert
              variant="light"
              color={v.color}
              p="xs"
              icon={<Icon icon={v.icon} width={16} />}
              title={v.label}
            >
              <Text size="xs">{humanizeIds(f.verdict_reason, names)}</Text>
            </Alert>
          )}

          {(showOpen || showApply || (onOpenThread && threadIds.length > 0)) && (
            <Group gap="xs">
              {showOpen && (
                <Button
                  size="compact-sm"
                  variant="light"
                  color={AI_COLOR}
                  leftSection={<Icon icon="mdi:chart-box-outline" width={15} />}
                  onClick={() => onOpenComponent!(tab, f.component_index!)}
                  data-testid="finding-open-figure"
                >
                  Open figure
                </Button>
              )}
              {showApply && (
                <Tooltip
                  label={filters.map((x) => `${x.column} ${x.operator} ${String(x.value)}`).join(' · ')}
                  multiline
                  w={300}
                  withArrow
                >
                  <Button
                    size="compact-sm"
                    variant="light"
                    color={AI_COLOR}
                    leftSection={<Icon icon="mdi:filter-variant" width={15} />}
                    onClick={() => onApplyFilters!(filters, tab)}
                    data-testid="finding-apply-filters"
                  >
                    Apply filters
                  </Button>
                </Tooltip>
              )}
              {onOpenThread &&
                threadIds.map((id, i) => (
                  <Button
                    key={id}
                    size="compact-sm"
                    variant="light"
                    color="violet"
                    leftSection={<Icon icon="mdi:comment-outline" width={15} />}
                    onClick={() => onOpenThread(id)}
                    data-testid="finding-open-thread"
                  >
                    {threadIds.length > 1 ? `See annotation ${i + 1}` : 'See annotation'}
                  </Button>
                ))}
            </Group>
          )}

          {f.evidence.length > 0 && (
            <Stack gap={4}>
              <Anchor
                component="button"
                size="xs"
                c="dimmed"
                style={{ alignSelf: 'flex-start' }}
                onClick={() => setEvidenceOpen((o) => !o)}
                aria-expanded={evidenceOpen}
              >
                <Group gap={2} component="span" wrap="nowrap">
                  <Icon
                    icon={
                      evidenceOpen
                        ? 'material-symbols:keyboard-arrow-down'
                        : 'material-symbols:keyboard-arrow-right'
                    }
                    width={14}
                  />
                  Evidence ({f.evidence.length})
                </Group>
              </Anchor>
              <Collapse in={evidenceOpen}>
                <Stack gap="xs" pl={4}>
                  {f.evidence.map((ev, j) => (
                    <EvidenceRow key={j} evidence={ev} names={names} />
                  ))}
                </Stack>
              </Collapse>
            </Stack>
          )}
        </Stack>
      </Accordion.Panel>
    </Accordion.Item>
  );
};

/** Findings of an agent-written report as a collapsible list: the first one
 *  opens, the rest are a header each (verdict, title, confidence, figure). */
const AgentFindings: React.FC<{
  findings: AgentReportFinding[];
  /** Component titles by index; the fallback when the finding names no figure. */
  componentTitles: Record<string, string>;
  names: NameLookup;
  /** Notes the run wrote, by finding id. */
  threadsByFinding: Record<string, string[]>;
  onOpenComponent?: (dashboardId: string | null, componentIndex: string) => void;
  onApplyFilters?: (filters: AgentFindingFilter[], dashboardId: string | null) => void;
  canApplyFilters?: (filters: AgentFindingFilter[], dashboardId: string | null) => boolean;
  onOpenThread?: (threadId: string) => void;
}> = ({ findings, componentTitles, names, threadsByFinding, ...actions }) => {
  const keyOf = (f: AgentReportFinding) => f.finding_id ?? f.title;
  const [opened, setOpened] = useState<string[]>(() => (findings[0] ? [keyOf(findings[0])] : []));
  return (
    <Stack gap="xs" data-testid="agent-report-findings">
      <Group justify="space-between">
        <Title order={6}>Agent findings</Title>
        <Group gap={4}>
          <Button
            size="compact-xs"
            variant="subtle"
            color="gray"
            onClick={() => setOpened(findings.map(keyOf))}
          >
            Open all
          </Button>
          <Button size="compact-xs" variant="subtle" color="gray" onClick={() => setOpened([])}>
            Close all
          </Button>
        </Group>
      </Group>
      <Accordion multiple variant="separated" radius="md" value={opened} onChange={setOpened}>
        {findings.map((f, i) => (
          <AgentFindingItem
            key={keyOf(f)}
            finding={f}
            index={i}
            componentTitles={componentTitles}
            names={names}
            threadIds={f.finding_id ? (threadsByFinding[f.finding_id] ?? []) : []}
            {...actions}
          />
        ))}
      </Accordion>
    </Stack>
  );
};

export default AIAnalysisModal;
