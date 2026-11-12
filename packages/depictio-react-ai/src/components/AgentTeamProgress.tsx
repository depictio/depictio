import React, { useEffect, useRef, useState } from 'react';
import {
  Alert,
  Anchor,
  Badge,
  Box,
  Button,
  Collapse,
  Group,
  Loader,
  Paper,
  Progress,
  Stack,
  Text,
  ThemeIcon,
} from '@mantine/core';
import { useElementSize } from '@mantine/hooks';
import { Icon } from '@iconify/react';

import { AI_COLOR, aiColorVar } from '../icons';
import {
  advanceStageTimes,
  deriveProgressSteps,
  deriveRunOutcome,
  formatElapsed,
  formatUsd,
} from '../agentProgress';
import type { ProgressStep, StageTimes } from '../agentProgress';
import type { AgentRunTraceState } from '../agentRuns';
import { EMPTY_NAMES } from '../agentNames';
import { runStatusVisual, verdictVisual, VERDICT_ORDER } from '../agentVisuals';
import type { AgentProfile } from '../types';
import { useDashboardNames } from '../useDashboardNames';
import AgentRunTrace from './AgentRunTrace';

/** Width of the drawer from which the stages lay out side by side. */
const HORIZONTAL_FROM_PX = 600;
/** The stage icon's disc, and the ring that spins around it while it works. */
const ICON_PX = 34;
const RING_PX = 46;

const END_NOTE: Partial<Record<AgentRunTraceState['status'], { color: string; text: string }>> = {
  cancelled: { color: 'yellow', text: 'The run was stopped before it finished.' },
  failed: { color: 'red', text: 'The run failed. The stages above show how far it got.' },
  budget: { color: 'yellow', text: 'The run stopped because its budget was used up.' },
  partial: {
    color: 'yellow',
    text: 'An agent ran out of budget, so some findings were not double-checked. The report says which.',
  },
};

interface Tone {
  /** A Mantine palette name. */
  color: string;
  /** Waiting or skipped stages sit back. */
  dim: boolean;
}

function toneOf(step: ProgressStep): Tone {
  switch (step.state) {
    case 'running':
      return { color: AI_COLOR, dim: false };
    case 'done':
      return { color: 'teal', dim: false };
    case 'stopped':
      return { color: step.stoppedBy === 'error' ? 'red' : 'yellow', dim: false };
    default:
      return { color: 'gray', dim: true };
  }
}

/** The small mark in the corner of a finished or stopped stage's icon. */
function cornerIcon(step: ProgressStep): string | null {
  if (step.state === 'done') return 'material-symbols:check';
  if (step.state === 'stopped') return 'material-symbols:priority-high';
  if (step.state === 'skipped') return 'material-symbols:remove';
  return null;
}

/** One line under a stage's name: what it does now, what it produced, or why
 *  it did not. */
function stageLine(step: ProgressStep): string {
  if (step.state === 'running') return step.live ?? 'Working…';
  if (step.state === 'pending') return 'Waiting';
  return step.detail ?? '';
}

const StageIcon: React.FC<{ step: ProgressStep }> = ({ step }) => {
  const tone = toneOf(step);
  const corner = cornerIcon(step);
  return (
    <Box
      pos="relative"
      w={RING_PX}
      h={RING_PX}
      bg="var(--mantine-color-body)"
      style={{ flexShrink: 0, borderRadius: '50%', zIndex: 1 }}
      data-stage-icon={step.role}
    >
      {step.state === 'running' && (
        <Loader
          size={RING_PX}
          type="oval"
          color={AI_COLOR}
          style={{ position: 'absolute', top: 0, left: 0 }}
          aria-label="Working"
        />
      )}
      <ThemeIcon
        size={ICON_PX}
        radius="xl"
        variant={step.state === 'done' ? 'filled' : 'light'}
        color={tone.color}
        style={{
          position: 'absolute',
          top: (RING_PX - ICON_PX) / 2,
          left: (RING_PX - ICON_PX) / 2,
          opacity: tone.dim ? 0.55 : 1,
        }}
      >
        <Icon icon={step.icon} width={19} />
      </ThemeIcon>
      {corner && (
        <ThemeIcon
          size={16}
          radius="xl"
          variant="filled"
          color={tone.color}
          style={{
            position: 'absolute',
            right: -1,
            bottom: -1,
            border: '2px solid var(--mantine-color-body)',
            boxSizing: 'content-box',
          }}
        >
          <Icon icon={corner} width={10} />
        </ThemeIcon>
      )}
    </Box>
  );
};

/** The stretch of line between two stages: lit once the first is done. */
const lineColor = (lit: boolean) =>
  lit ? 'var(--mantine-color-teal-5)' : 'var(--mantine-color-default-border)';

interface StageProps {
  step: ProgressStep;
  index: number;
  count: number;
  /** Previous stage done: the line coming in is lit. */
  prevDone: boolean;
  elapsed: string | null;
}

const StageVertical: React.FC<StageProps> = ({ step, index, count, elapsed }) => {
  const tone = toneOf(step);
  const last = index === count - 1;
  const line = stageLine(step);
  return (
    <Group wrap="nowrap" align="stretch" gap="sm" data-state={step.state} data-testid={`stage-${step.role}`}>
      <Stack align="center" gap={0} style={{ flexShrink: 0 }}>
        <StageIcon step={step} />
        {!last && (
          <Box
            w={2}
            style={{ flex: 1, minHeight: 10, background: lineColor(step.state === 'done') }}
            aria-hidden
          />
        )}
      </Stack>
      <Box style={{ flex: 1, minWidth: 0 }} pb={last ? 0 : 'sm'} pt={4} opacity={tone.dim ? 0.6 : 1}>
        <Group justify="space-between" wrap="nowrap" gap="xs">
          <Text size="sm" fw={step.state === 'running' ? 700 : 600}>
            {step.title}
          </Text>
          {elapsed && (
            <Text size="xs" c="dimmed" style={{ flexShrink: 0, fontVariantNumeric: 'tabular-nums' }}>
              {elapsed}
            </Text>
          )}
        </Group>
        {line && (
          <Text size="xs" c={step.state === 'stopped' ? tone.color : 'dimmed'} lineClamp={2}>
            {line}
          </Text>
        )}
        {step.state === 'stopped' && step.reason && step.reason !== line && (
          <Text size="xs" c="dimmed">
            {step.reason}
          </Text>
        )}
      </Box>
    </Group>
  );
};

const StageHorizontal: React.FC<StageProps> = ({ step, index, count, prevDone, elapsed }) => {
  const tone = toneOf(step);
  const line = stageLine(step);
  const half = (lit: boolean, side: 'left' | 'right') => (
    <Box
      aria-hidden
      h={2}
      w="50%"
      style={{
        position: 'absolute',
        top: RING_PX / 2 - 1,
        [side]: 0,
        background: lineColor(lit),
      }}
    />
  );
  return (
    <Stack
      gap={4}
      align="center"
      pos="relative"
      px={4}
      data-state={step.state}
      data-testid={`stage-${step.role}`}
      style={{ minWidth: 0 }}
    >
      {index > 0 && half(prevDone, 'left')}
      {index < count - 1 && half(step.state === 'done', 'right')}
      <StageIcon step={step} />
      <Text size="sm" fw={step.state === 'running' ? 700 : 600} ta="center" opacity={tone.dim ? 0.6 : 1}>
        {step.shortTitle}
      </Text>
      <Text
        size="xs"
        c={step.state === 'stopped' ? tone.color : 'dimmed'}
        ta="center"
        lineClamp={3}
        style={{ minHeight: 16 }}
      >
        {line}
      </Text>
      {elapsed && (
        <Text size="xs" c="dimmed" style={{ fontVariantNumeric: 'tabular-nums' }}>
          {elapsed}
        </Text>
      )}
    </Stack>
  );
};

/** Per-stage clocks of a run watched while it goes. A run opened from history
 *  never saw a stage start, so it has none. */
function useStageClock(runId: string | null, steps: ProgressStep[], track: boolean) {
  const store = useRef<{ runId: string | null; times: Record<string, StageTimes> }>({
    runId: null,
    times: {},
  });
  if (store.current.runId !== runId) store.current = { runId, times: {} };
  const [now, setNow] = useState(() => Date.now());
  const anyRunning = steps.some((s) => s.state === 'running');
  useEffect(() => {
    if (!anyRunning) return undefined;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [anyRunning]);
  if (track) store.current.times = advanceStageTimes(store.current.times, steps, Date.now());
  const elapsedOf = (role: string): string | null => {
    const t = store.current.times[role];
    if (t?.startedAt === undefined) return null;
    const ms = (t.endedAt ?? Math.max(now, t.startedAt)) - t.startedAt;
    return t.endedAt !== undefined && ms < 1000 ? null : formatElapsed(ms);
  };
  const all = Object.values(store.current.times);
  const started = all.map((t) => t.startedAt).filter((x): x is number => x !== undefined);
  let total: string | null = null;
  if (started.length > 0) {
    const open = anyRunning || all.some((t) => t.startedAt !== undefined && t.endedAt === undefined);
    const ends = all.map((t) => t.endedAt).filter((x): x is number => x !== undefined);
    const end = open || ends.length === 0 ? Math.max(now, ...started) : Math.max(...ends);
    total = formatElapsed(end - Math.min(...started));
  }
  return { elapsedOf, total };
}

interface Props {
  trace: AgentRunTraceState;
  /** The question of this run. */
  question: string | null;
  pending: boolean;
  /** A run-level failure (the stream could not be opened or broke). */
  error: string | null;
  onCancel: () => void;
  /** Opens the comments drawer on a thread the run wrote. */
  onOpenThread?: (threadId: string) => void;
  /** Opens the run's report. */
  onOpenReport?: (reportId: string) => void;
  /** The dashboard the run is on: its figure titles and data collection tags
   *  replace ids in the live lines and the technical details. */
  dashboardId?: string;
  /** The agent profiles, for agents named in words. */
  profiles?: AgentProfile[];
}

/**
 * An agent-team run as a "Team at work" card: one icon per stage
 * (investigate, double-check, pin, ask, report) that fills in from the run's
 * events, each saying what it is doing, how long it took and what it produced,
 * with the run's cost at the bottom. A result card says what was written once
 * the run is over. The per-agent trace stays one click away under "Technical
 * details".
 */
const AgentTeamProgress: React.FC<Props> = ({
  trace,
  question,
  pending,
  error,
  onCancel,
  onOpenThread,
  onOpenReport,
  dashboardId,
  profiles,
}) => {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const { ref: boxRef, width } = useElementSize();
  const fetched = useDashboardNames(
    dashboardId ?? '',
    Boolean(dashboardId) && trace.status !== 'idle',
    profiles,
  );
  const names = dashboardId ? fetched : EMPTY_NAMES;
  const steps = deriveProgressSteps(trace, names);
  const clock = useStageClock(trace.runId, steps, pending);
  if (trace.status === 'idle' && !error) return null;

  const running = trace.status === 'running';
  const finished = !running && trace.status !== 'idle';
  const outcome = deriveRunOutcome(trace);
  const endNote = END_NOTE[trace.status];
  const status = runStatusVisual(trace.status);
  const horizontal = width >= HORIZONTAL_FROM_PX && steps.length > 1;
  const { budget } = trace;
  const budgetPct =
    budget.limit_usd && budget.limit_usd > 0
      ? Math.min(100, (budget.spent_usd / budget.limit_usd) * 100)
      : null;

  const written: string[] = [];
  if (outcome.notes > 0) {
    written.push(`${outcome.notes} ${outcome.notes === 1 ? 'note' : 'notes'} pinned on figures`);
  }
  if (outcome.questions > 0) {
    written.push(`${outcome.questions} open ${outcome.questions === 1 ? 'question' : 'questions'}`);
  }
  if (outcome.reportId) written.push('Report saved');

  const verdictCounts = VERDICT_ORDER.map((v) => ({
    verdict: v,
    n: Object.values(trace.verdicts).filter((x) => x.verdict === v).length,
  })).filter((x) => x.n > 0);

  return (
    <Stack gap="sm" data-testid="agent-team-progress">
      {/* The team at work: its own card, apart from the question box above
          and from the result below. */}
      <Paper
        withBorder
        radius="md"
        p="sm"
        ref={boxRef}
        style={{ borderColor: aiColorVar(3) }}
        data-testid="agent-team-work"
      >
        <Stack gap="sm">
          <Group justify="space-between" wrap="nowrap" gap="xs">
            <Group gap="xs" wrap="nowrap" style={{ minWidth: 0 }}>
              <ThemeIcon size={26} radius="md" variant="light" color={AI_COLOR}>
                <Icon icon="mdi:account-group-outline" width={17} />
              </ThemeIcon>
              <Text size="sm" fw={700}>
                Team at work
              </Text>
              <Badge
                size="sm"
                variant="light"
                color={status.color}
                leftSection={<Icon icon={status.icon} width={12} />}
              >
                {status.label}
              </Badge>
            </Group>
            <Group gap="xs" wrap="nowrap">
              {clock.total && (
                <Text size="xs" c="dimmed" style={{ fontVariantNumeric: 'tabular-nums' }}>
                  {clock.total}
                </Text>
              )}
              {pending && (
                <Button
                  size="compact-xs"
                  variant="light"
                  color="red"
                  onClick={onCancel}
                  data-testid="agent-team-cancel"
                >
                  Cancel
                </Button>
              )}
            </Group>
          </Group>

          {question && (
            <Text
              size="xs"
              c="dimmed"
              lineClamp={2}
              pl="xs"
              style={{ borderLeft: `3px solid ${aiColorVar(3)}` }}
            >
              {question}
            </Text>
          )}

          {error && (
            <Alert variant="light" color="red" p="xs" title="Team run failed">
              <Text size="xs">{error}</Text>
            </Alert>
          )}
          {trace.errors.map((e, i) => (
            <Alert key={i} variant="light" color="red" p="xs">
              <Text size="xs">{e}</Text>
            </Alert>
          ))}

          {steps.length === 0 && running && (
            <Group gap="xs">
              <Loader size="xs" color={AI_COLOR} />
              <Text size="xs" c="dimmed">
                Assembling the team…
              </Text>
            </Group>
          )}

          {steps.length > 0 && (
            <Box
              data-testid="agent-team-steps"
              style={
                horizontal
                  ? { display: 'grid', gridTemplateColumns: `repeat(${steps.length}, minmax(0, 1fr))` }
                  : undefined
              }
            >
              {steps.map((s, i) => {
                const Stage = horizontal ? StageHorizontal : StageVertical;
                return (
                  <Stage
                    key={s.role}
                    step={s}
                    index={i}
                    count={steps.length}
                    prevDone={i > 0 && steps[i - 1].state === 'done'}
                    elapsed={clock.elapsedOf(s.role)}
                  />
                );
              })}
            </Box>
          )}

          {trace.status !== 'idle' && (
            <Stack gap={4} data-testid="agent-team-cost">
              <Group justify="space-between" gap="xs" wrap="nowrap">
                <Text size="xs" c="dimmed">
                  Cost so far {formatUsd(budget.spent_usd)}
                  {budget.limit_usd != null ? ` of ${formatUsd(budget.limit_usd)} budget` : ''}
                </Text>
                <Text size="xs" c="dimmed">
                  {budget.tool_calls}
                  {budget.max_tool_calls != null ? ` of ${budget.max_tool_calls}` : ''} tool calls
                </Text>
              </Group>
              {budgetPct !== null && (
                <Progress
                  value={budgetPct}
                  size="xs"
                  color={budgetPct >= 90 ? 'red' : budgetPct >= 70 ? 'yellow' : AI_COLOR}
                  animated={running}
                  aria-label="Budget spent"
                />
              )}
            </Stack>
          )}
        </Stack>
      </Paper>

      {finished && (
        <Paper withBorder radius="md" p="sm" data-testid="agent-team-result">
          <Stack gap="xs">
            <Group gap={6}>
              <Icon icon="material-symbols:fact-check-outline" width={16} />
              <Text size="sm" fw={600}>
                {trace.status === 'complete' ? 'Result' : 'Partial result'}
              </Text>
            </Group>

            {endNote && (
              <Text size="xs" c={endNote.color}>
                {endNote.text}
              </Text>
            )}

            {verdictCounts.length > 0 && (
              <Group gap={6}>
                {verdictCounts.map(({ verdict, n }) => {
                  const v = verdictVisual(verdict);
                  return (
                    <Badge
                      key={verdict}
                      size="sm"
                      variant="light"
                      color={v.color}
                      leftSection={<Icon icon={v.icon} width={12} />}
                    >
                      {n} {v.label.toLowerCase()}
                    </Badge>
                  );
                })}
              </Group>
            )}

            {written.length > 0 ? (
              <Stack gap={2}>
                {written.map((w) => (
                  <Group key={w} gap={6} wrap="nowrap">
                    <Icon icon="material-symbols:check" width={14} color="var(--mantine-color-teal-6)" />
                    <Text size="xs">{w}</Text>
                  </Group>
                ))}
              </Stack>
            ) : (
              <Text size="xs" c="dimmed">
                Nothing was written to the dashboard.
              </Text>
            )}

            {outcome.confirmed.length > 0 ? (
              <Stack gap={4}>
                <Text size="xs" fw={600}>
                  Confirmed findings
                </Text>
                {outcome.confirmed.map(({ finding, threads }) => {
                  const figure =
                    finding.component_title ??
                    (finding.component_index ? names.components[finding.component_index] : null);
                  return (
                    <Group key={finding.finding_id} gap={6} wrap="nowrap" align="flex-start">
                      <Icon
                        icon="material-symbols:check-circle-outline"
                        width={14}
                        color="var(--mantine-color-teal-6)"
                        style={{ flexShrink: 0, marginTop: 2 }}
                      />
                      <Stack gap={2} style={{ flex: 1, minWidth: 0 }}>
                        <Text size="xs">{finding.title}</Text>
                        {figure && (
                          <Badge
                            size="xs"
                            variant="outline"
                            color="gray"
                            maw={220}
                            leftSection={<Icon icon="mdi:chart-box-outline" width={11} />}
                          >
                            {figure}
                          </Badge>
                        )}
                      </Stack>
                      {onOpenThread && threads[0] && (
                        <Anchor
                          component="button"
                          size="xs"
                          style={{ flexShrink: 0 }}
                          onClick={() => onOpenThread(threads[0].thread_id)}
                        >
                          See note
                        </Anchor>
                      )}
                    </Group>
                  );
                })}
              </Stack>
            ) : (
              trace.status === 'complete' && (
                <Text size="xs" c="dimmed">
                  No finding was confirmed.
                </Text>
              )
            )}

            {(outcome.reportId && onOpenReport) ||
            (onOpenThread && outcome.firstThreadId && outcome.notes + outcome.questions > 0) ? (
              <Group gap="xs">
                {outcome.reportId && onOpenReport && (
                  <Button
                    size="compact-xs"
                    variant="light"
                    color={AI_COLOR}
                    leftSection={<Icon icon="material-symbols:description-outline" width={14} />}
                    onClick={() => onOpenReport(outcome.reportId!)}
                  >
                    Open report
                  </Button>
                )}
                {onOpenThread && outcome.firstThreadId && outcome.notes + outcome.questions > 0 && (
                  <Button
                    size="compact-xs"
                    variant="light"
                    color={AI_COLOR}
                    leftSection={<Icon icon="mdi:comment-outline" width={14} />}
                    onClick={() => onOpenThread(outcome.firstThreadId!)}
                  >
                    Review notes and questions
                  </Button>
                )}
              </Group>
            ) : null}
            {outcome.notes + outcome.questions > 0 && (
              <Text size="xs" c="dimmed">
                Notes and questions are proposals: accept or dismiss them in the comments panel.
              </Text>
            )}
          </Stack>
        </Paper>
      )}

      {trace.status !== 'idle' && (
        <>
          <Anchor
            component="button"
            size="xs"
            c="dimmed"
            onClick={() => setDetailsOpen((v) => !v)}
            aria-expanded={detailsOpen}
            style={{ alignSelf: 'flex-start' }}
          >
            {detailsOpen ? 'Hide technical details' : 'Show technical details'}
          </Anchor>
          <Collapse in={detailsOpen}>
            <AgentRunTrace
              trace={trace}
              names={names}
              onOpenThread={onOpenThread}
              onOpenReport={onOpenReport}
            />
          </Collapse>
        </>
      )}
    </Stack>
  );
};

export default AgentTeamProgress;
