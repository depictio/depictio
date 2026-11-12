import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Accordion,
  Alert,
  Anchor,
  Badge,
  Box,
  Button,
  Code,
  Collapse,
  Group,
  Loader,
  Progress,
  Stack,
  Text,
  Tooltip,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import { AI_COLOR, AI_ICON, aiColorVar } from '../icons';
import { laneVerdicts, traceReportId } from '../agentRuns';
import type { AgentLane, AgentRunTraceState, TraceFinding, TraceToolCall, TraceVerdict } from '../agentRuns';
import { formatUsd } from '../agentProgress';
import {
  agentTitle,
  cleanToolError,
  describeToolCall,
  EMPTY_NAMES,
  humanizeIds,
} from '../agentNames';
import type { NameLookup } from '../agentNames';
import { runStatusVisual, verdictVisual, VERDICT_ORDER, VERDICT_VISUALS } from '../agentVisuals';
import type { AgentVerdict } from '../types';

export const VERDICT_COLOR: Record<AgentVerdict, string> = {
  confirmed: VERDICT_VISUALS.confirmed.color,
  weakened: VERDICT_VISUALS.weakened.color,
  refuted: VERDICT_VISUALS.refuted.color,
  unverified: VERDICT_VISUALS.unverified.color,
};

const CONFIDENCE_COLOR: Record<TraceFinding['confidence'], string> = {
  low: 'gray',
  medium: 'blue',
  high: 'teal',
};

type LaneStyle = { color: string; icon: string; label: string };

const FALLBACK_LANE: LaneStyle = { color: 'gray', icon: 'material-symbols:circle-outline', label: '' };

const LANE_STATUS: Record<string, LaneStyle> = {
  pending: { color: 'gray', icon: 'material-symbols:schedule-outline', label: 'waiting' },
  running: { color: AI_COLOR, icon: 'mdi:loading', label: 'working' },
  cancelled: { color: 'gray', icon: 'material-symbols:cancel-outline', label: 'stopped' },
  skipped: { color: 'gray', icon: 'material-symbols:skip-next-outline', label: 'skipped' },
  ok: { color: 'teal', icon: 'material-symbols:check-circle-outline', label: 'done' },
  budget: { color: 'yellow', icon: 'material-symbols:savings-outline', label: 'out of budget' },
  error: { color: 'red', icon: 'material-symbols:error-outline', label: 'error' },
};

/** A verdict badge, with the skeptic's reason on hover. */
export const VerdictBadge: React.FC<{ verdict: TraceVerdict | AgentVerdict }> = ({ verdict }) => {
  const v = typeof verdict === 'string' ? { verdict } : verdict;
  const visual = verdictVisual(v.verdict);
  const badge = (
    <Badge
      size="xs"
      variant="light"
      color={visual.color}
      leftSection={<Icon icon={visual.icon} width={11} />}
    >
      {v.verdict === 'unverified' ? visual.label.toLowerCase() : v.verdict}
    </Badge>
  );
  return 'reason' in v && v.reason ? (
    <Tooltip label={v.reason} multiline w={280} withArrow>
      {badge}
    </Tooltip>
  ) : (
    badge
  );
};

/** Count badges a finished lane shows, beyond its findings and verdicts. */
const COUNT_LABELS: [string, string, string][] = [
  ['annotations', 'annotation', 'annotations'],
  ['comments', 'comment', 'comments'],
  ['questions', 'question', 'questions'],
];

const ARG_VALUE_CHARS = 80;

function argValue(v: unknown): string {
  if (v == null) return 'null';
  if (typeof v === 'string') return v.length > ARG_VALUE_CHARS ? `${v.slice(0, ARG_VALUE_CHARS)}…` : v;
  if (typeof v === 'number' || typeof v === 'boolean') return String(v);
  if (Array.isArray(v)) {
    const flat = v.every((x) => x == null || ['string', 'number', 'boolean'].includes(typeof x));
    const text = flat ? v.map(String).join(', ') : `${v.length} items`;
    return text.length > ARG_VALUE_CHARS ? `${v.length} items` : text;
  }
  const text = JSON.stringify(v);
  return text.length > ARG_VALUE_CHARS ? `${Object.keys(v as object).length} fields` : text;
}

/** A tool call's arguments: `code` as a code block, the rest as key: value. */
const ToolCallArgs: React.FC<{ args: unknown; names: NameLookup }> = ({ args, names }) => {
  if (!args || typeof args !== 'object' || Array.isArray(args)) return null;
  const { code, ...rest } = args as Record<string, unknown>;
  const entries = Object.entries(rest).filter(([k, v]) => v !== undefined && k !== 'evidence');
  if (typeof code !== 'string' && !entries.length) return null;
  return (
    <Stack gap={2}>
      {entries.length > 0 && (
        <Text size="xs" c="dimmed" style={{ wordBreak: 'break-word' }}>
          {entries.map(([k, v], i) => (
            <React.Fragment key={k}>
              {i > 0 && ' · '}
              <Text span size="xs" fw={500}>
                {k}
              </Text>
              : {humanizeIds(argValue(v), names)}
            </React.Fragment>
          ))}
        </Text>
      )}
      {typeof code === 'string' && (
        <Code block fz="xs" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
          {code}
        </Code>
      )}
    </Stack>
  );
};

const hasArgs = (args: unknown): boolean => {
  if (!args || typeof args !== 'object' || Array.isArray(args)) return false;
  const { code, ...rest } = args as Record<string, unknown>;
  return typeof code === 'string' || Object.entries(rest).some(([k, v]) => v !== undefined && k !== 'evidence');
};

/** "6 rows" out of a query's summary, when it says so. */
function rowsNote(call: TraceToolCall): string | null {
  const m = /rows_out:\s*(\d+)/.exec(call.summary ?? '');
  if (!m) return null;
  const n = Number(m[1]);
  return `${n} ${n === 1 ? 'row' : 'rows'}`;
}

/**
 * One tool call in words: what it did, what came of it (rows, or one plain
 * sentence on why it was refused), with its raw arguments and ids folded
 * behind "Details".
 */
const ToolCallRow: React.FC<{ call: TraceToolCall; names: NameLookup }> = ({ call, names }) => {
  const [open, setOpen] = useState(false);
  const inFlight = call.ok === undefined;
  const failed = call.ok === false;
  const note = failed ? cleanToolError(call.summary) : rowsNote(call);
  const hasDetails = hasArgs(call.args) || Boolean(call.summary);
  return (
    <Stack gap={2}>
      <Group gap={6} wrap="nowrap" align="flex-start">
        {inFlight ? (
          <Loader size={12} color={AI_COLOR} style={{ marginTop: 2 }} />
        ) : (
          <Icon
            icon={failed ? 'material-symbols:block' : 'material-symbols:check'}
            width={14}
            color={`var(--mantine-color-${failed ? 'red' : 'teal'}-6)`}
            style={{ flexShrink: 0, marginTop: 2 }}
          />
        )}
        <Box style={{ flex: 1, minWidth: 0 }}>
          <Text size="xs" fw={500}>
            {describeToolCall(call, names, inFlight ? 'now' : 'done')}
            {!failed && note && (
              <Text span size="xs" c="dimmed" fw={400}>
                {' '}
                · {note}
                {call.truncated ? ' (cut short)' : ''}
              </Text>
            )}
          </Text>
          {failed && (
            <Text size="xs" c="red">
              {note}
            </Text>
          )}
        </Box>
        {hasDetails && (
          <Anchor
            component="button"
            size="xs"
            c="dimmed"
            style={{ flexShrink: 0 }}
            onClick={() => setOpen((v) => !v)}
            aria-expanded={open}
          >
            {open ? 'Hide details' : 'Details'}
          </Anchor>
        )}
      </Group>
      <Collapse in={open}>
        <Stack gap={4} pl={20} pb={4}>
          <Group gap={6}>
            <Badge size="xs" variant="outline" color="gray">
              {call.tool}
            </Badge>
            <Text size="xs" c="dimmed" ff="monospace">
              call {call.call_id.slice(0, 8)}
            </Text>
          </Group>
          <ToolCallArgs args={call.args} names={names} />
          {call.summary && (
            <Text size="xs" c="dimmed" style={{ wordBreak: 'break-word' }}>
              Result: {humanizeIds(call.summary, names)}
            </Text>
          )}
        </Stack>
      </Collapse>
    </Stack>
  );
};

interface Props {
  trace: AgentRunTraceState;
  /** Opens the comments drawer on a thread the run wrote. Without it the
   *  thread ids are listed as plain text. */
  onOpenThread?: (threadId: string) => void;
  /** Opens the run's report. */
  onOpenReport?: (reportId: string) => void;
  /** Figure titles, data collection tags and agent names, for words in place
   *  of ids. */
  names?: NameLookup;
}

/**
 * The trace of an agent-team run: a budget bar, then one lane per agent
 * listing its tool calls, its findings with the skeptic's verdicts, and the
 * threads and report it wrote. Agents carry their role and topic in words,
 * figures and data their names; ids and raw arguments sit behind "Details".
 */
const AgentRunTrace: React.FC<Props> = ({ trace, onOpenThread, onOpenReport, names = EMPTY_NAMES }) => {
  const { budget } = trace;
  const budgetPct =
    budget.limit_usd && budget.limit_usd > 0
      ? Math.min(100, (budget.spent_usd / budget.limit_usd) * 100)
      : null;
  const reportId = traceReportId(trace);
  const running = trace.status === 'running';

  // Each lane opens once, when it first appears; after that the user's
  // folding is left alone. A different run starts over.
  const [opened, setOpened] = useState<string[]>([]);
  const seen = useRef<{ runId: string | null; ids: Set<string> }>({ runId: null, ids: new Set() });
  useEffect(() => {
    if (seen.current.runId !== trace.runId) {
      seen.current = { runId: trace.runId, ids: new Set() };
      setOpened([]);
    }
    const fresh = trace.lanes.map((l) => l.agent_id).filter((id) => !seen.current.ids.has(id));
    if (!fresh.length) return;
    fresh.forEach((id) => seen.current.ids.add(id));
    setOpened((prev) => [...prev, ...fresh]);
  }, [trace.lanes, trace.runId]);

  const verdictCounts = useMemo(() => {
    const c: Record<AgentVerdict, number> = {
      confirmed: 0,
      weakened: 0,
      refuted: 0,
      unverified: 0,
    };
    Object.values(trace.verdicts).forEach((v) => {
      c[v.verdict] = (c[v.verdict] ?? 0) + 1;
    });
    return c;
  }, [trace.verdicts]);

  if (trace.status === 'idle') return null;
  const status = runStatusVisual(trace.status);

  return (
    <Stack gap="xs" data-testid="agent-run-trace">
      <Group gap="xs" wrap="wrap" align="center">
        <Badge variant="light" color={status.color} leftSection={<Icon icon={status.icon} width={12} />}>
          {status.label}
        </Badge>
        {trace.routing && (
          <Tooltip label="How the team was chosen">
            <Badge variant="outline" color="gray">
              team chosen by {trace.routing.method}
            </Badge>
          </Tooltip>
        )}
        {VERDICT_ORDER.filter((k) => verdictCounts[k] > 0).map((k) => (
          <Badge key={k} variant="light" color={VERDICT_COLOR[k]}>
            {verdictCounts[k]} {verdictVisual(k).label.toLowerCase()}
          </Badge>
        ))}
        {reportId && onOpenReport && (
          <Button
            ml="auto"
            size="compact-xs"
            variant="light"
            color={AI_COLOR}
            leftSection={<Icon icon="material-symbols:description-outline" width={14} />}
            onClick={() => onOpenReport(reportId)}
          >
            Open report
          </Button>
        )}
      </Group>

      <Stack gap={2}>
        <Group gap="xs" justify="space-between">
          <Text size="xs" c="dimmed">
            Budget {formatUsd(budget.spent_usd)}
            {budget.limit_usd != null ? ` of ${formatUsd(budget.limit_usd)}` : ''}
          </Text>
          <Text size="xs" c="dimmed">
            {budget.tool_calls}
            {budget.max_tool_calls != null ? `/${budget.max_tool_calls}` : ''} tool calls
          </Text>
        </Group>
        {budgetPct !== null && (
          <Progress
            value={budgetPct}
            size="sm"
            color={budgetPct >= 90 ? 'red' : budgetPct >= 70 ? 'yellow' : AI_COLOR}
            animated={running}
            aria-label="Budget spent"
          />
        )}
      </Stack>

      {trace.errors.map((e, i) => (
        <Alert key={i} variant="light" color="red" p="xs">
          <Text size="xs">{e}</Text>
        </Alert>
      ))}

      {trace.lanes.length === 0 && running && (
        <Group gap="xs">
          <Loader size="xs" color={AI_COLOR} />
          <Text size="xs" c="dimmed">
            Assembling the team…
          </Text>
        </Group>
      )}

      <Accordion
        multiple
        value={opened}
        onChange={setOpened}
        variant="separated"
        styles={{
          control: { paddingTop: 8, paddingBottom: 8 },
          label: { paddingBlock: 0 },
        }}
      >
        {trace.lanes.map((lane) => {
          // A status this panel does not know yet draws as a plain dot, never a crash.
          const st = LANE_STATUS[lane.status] ?? FALLBACK_LANE;
          const failed = lane.toolCalls.filter((c) => c.ok === false).length;
          const judged = laneVerdicts(trace, lane.agent_id);
          return (
            <Accordion.Item key={lane.agent_id} value={lane.agent_id}>
              <Accordion.Control>
                <Group gap="xs" wrap="nowrap" align="flex-start">
                  <Box style={{ flexShrink: 0, marginTop: 2 }}>
                    {lane.status === 'running' ? (
                      <Loader size={16} color={AI_COLOR} />
                    ) : (
                      <Icon icon={st.icon} width={18} color={`var(--mantine-color-${st.color}-6)`} />
                    )}
                  </Box>
                  <Stack gap={4} style={{ flex: 1, minWidth: 0 }}>
                    <Text size="sm" fw={600}>
                      {agentTitle(lane.role, lane.topic, names)}
                    </Text>
                    <Group gap={6} wrap="wrap">
                      <Badge size="xs" variant="light" color={st.color}>
                        {st.label}
                      </Badge>
                      {(lane.toolCalls.length > 0 || !judged.length) && (
                        <Badge size="xs" variant="light" color="gray">
                          {lane.toolCalls.length} {lane.toolCalls.length === 1 ? 'call' : 'calls'}
                        </Badge>
                      )}
                      {failed > 0 && (
                        <Badge size="xs" variant="light" color="red">
                          {failed} refused
                        </Badge>
                      )}
                      {lane.findings.length > 0 && (
                        <Badge size="xs" variant="light" color={AI_COLOR}>
                          {lane.findings.length} {lane.findings.length === 1 ? 'finding' : 'findings'}
                        </Badge>
                      )}
                      {judged.length > 0 && (
                        <Badge size="xs" variant="light" color={AI_COLOR}>
                          {judged.length} {judged.length === 1 ? 'verdict' : 'verdicts'}
                        </Badge>
                      )}
                      {COUNT_LABELS.some(([k]) => lane.counts?.[k] != null)
                        ? COUNT_LABELS.filter(([k]) => (lane.counts?.[k] ?? 0) > 0).map(
                            ([k, one, many]) => (
                              <Badge key={k} size="xs" variant="light" color="violet">
                                {lane.counts![k]} {lane.counts![k] === 1 ? one : many}
                              </Badge>
                            ),
                          )
                        : lane.threads.length > 0 && (
                            <Badge size="xs" variant="light" color="violet">
                              {lane.threads.length} {lane.threads.length === 1 ? 'note' : 'notes'}
                            </Badge>
                          )}
                    </Group>
                  </Stack>
                </Group>
              </Accordion.Control>
              <Accordion.Panel>
                <LaneBody
                  lane={lane}
                  verdicts={trace.verdicts}
                  judged={judged}
                  names={names}
                  onOpenThread={onOpenThread}
                  onOpenReport={onOpenReport}
                />
              </Accordion.Panel>
            </Accordion.Item>
          );
        })}
      </Accordion>
    </Stack>
  );
};

const FigureChip: React.FC<{ title: string | null | undefined }> = ({ title }) =>
  title ? (
    <Badge
      size="xs"
      variant="outline"
      color="gray"
      maw={240}
      leftSection={<Icon icon="mdi:chart-box-outline" width={11} />}
    >
      {title}
    </Badge>
  ) : null;

const LaneBody: React.FC<{
  lane: AgentLane;
  verdicts: Record<string, TraceVerdict>;
  /** Verdicts this agent gave (the skeptic's lane). */
  judged: ReturnType<typeof laneVerdicts>;
  names: NameLookup;
  onOpenThread?: (threadId: string) => void;
  onOpenReport?: (reportId: string) => void;
}> = ({ lane, verdicts, judged, names, onOpenThread, onOpenReport }) => {
  const callNumber = (callId: string) => lane.toolCalls.findIndex((c) => c.call_id === callId) + 1;
  return (
    <Stack gap="xs">
      {lane.summary && (
        <Text size="xs" fs="italic">
          {humanizeIds(lane.summary, names)}
        </Text>
      )}
      {lane.errors.map((e, i) => (
        <Text key={i} size="xs" c="red">
          {cleanToolError(e)}
        </Text>
      ))}

      {lane.toolCalls.length > 0 && (
        <Stack gap={4}>
          <Text size="xs" fw={600}>
            What it did
          </Text>
          {lane.toolCalls.map((c) => (
            <ToolCallRow key={c.call_id} call={c} names={names} />
          ))}
        </Stack>
      )}

      {judged.length > 0 && (
        <Stack gap={4}>
          <Text size="xs" fw={600}>
            Verdicts
          </Text>
          {judged.map((j) => (
            <Stack key={j.finding_id} gap={0}>
              <Group gap={6} wrap="nowrap" align="flex-start">
                <VerdictBadge verdict={j.verdict} />
                <Text size="xs" fw={500} style={{ flex: 1, minWidth: 0 }}>
                  {j.title}
                </Text>
              </Group>
              {j.verdict.reason && (
                <Text size="xs" c="dimmed">
                  {humanizeIds(j.verdict.reason, names)}
                </Text>
              )}
            </Stack>
          ))}
        </Stack>
      )}

      {lane.findings.length > 0 && (
        <Stack gap={4}>
          <Text size="xs" fw={600}>
            Findings
          </Text>
          {lane.findings.map((f) => (
            <Stack
              key={f.finding_id}
              gap={2}
              p={6}
              style={{
                borderLeft: `2px solid ${aiColorVar(4)}`,
                borderRadius: 'var(--mantine-radius-xs)',
              }}
            >
              <Group gap={6} wrap="wrap">
                <Badge size="xs" variant="light" color={CONFIDENCE_COLOR[f.confidence] ?? 'gray'}>
                  {f.confidence}
                </Badge>
                {verdicts[f.finding_id] ? (
                  <VerdictBadge verdict={verdicts[f.finding_id]} />
                ) : (
                  <Badge size="xs" variant="outline" color="gray">
                    awaiting sceptic
                  </Badge>
                )}
                <FigureChip
                  title={
                    f.component_title ?? (f.component_index ? names.components[f.component_index] : null)
                  }
                />
                <Text size="sm" fw={500} style={{ flex: 1, minWidth: 160 }}>
                  {f.title}
                </Text>
              </Group>
              {f.detail && (
                <Text size="xs" c="dimmed">
                  {humanizeIds(f.detail, names)}
                </Text>
              )}
              {f.evidence.map((ev, i) => (
                <Group key={i} gap={4} wrap="nowrap" align="flex-start">
                  <Icon icon="material-symbols:data-object" width={12} style={{ flexShrink: 0, marginTop: 2 }} />
                  <Text size="xs" style={{ minWidth: 0 }}>
                    {humanizeIds(ev.note, names)}
                  </Text>
                  {callNumber(ev.call_id) > 0 && (
                    <Badge size="xs" variant="outline" color="gray" ml="auto" style={{ flexShrink: 0 }}>
                      step {callNumber(ev.call_id)}
                    </Badge>
                  )}
                </Group>
              ))}
            </Stack>
          ))}
        </Stack>
      )}

      {lane.threads.length > 0 && (
        <Stack gap={2}>
          <Text size="xs" fw={600}>
            Notes proposed
          </Text>
          {lane.threads.map((t) => {
            const figure = t.component_index ? names.components[t.component_index] : null;
            const label = `${t.kind === 'question' ? 'Question' : 'Note'} ${
              figure ? `on ${figure}` : 'on the tab'
            }`;
            return (
              <Group key={t.thread_id} gap={6} wrap="nowrap">
                <Icon
                  icon={t.kind === 'question' ? 'mdi:help-circle-outline' : 'mdi:comment-outline'}
                  width={14}
                />
                {onOpenThread ? (
                  <Anchor component="button" size="xs" onClick={() => onOpenThread(t.thread_id)}>
                    {label}
                  </Anchor>
                ) : (
                  <Text size="xs">{label}</Text>
                )}
              </Group>
            );
          })}
        </Stack>
      )}

      {lane.reportIds.length > 0 && onOpenReport && (
        <Group gap={6}>
          <Icon icon={AI_ICON} width={14} color={aiColorVar(6)} />
          {lane.reportIds.map((id) => (
            <Anchor key={id} component="button" size="xs" onClick={() => onOpenReport(id)}>
              Report
            </Anchor>
          ))}
        </Group>
      )}

      <Text size="xs" c="dimmed" ff="monospace">
        {lane.agent_id}
      </Text>
    </Stack>
  );
};

export default AgentRunTrace;
