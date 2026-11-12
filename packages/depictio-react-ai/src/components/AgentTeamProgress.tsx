import React, { useState } from 'react';
import {
  Alert,
  Anchor,
  Button,
  Collapse,
  Group,
  Loader,
  Paper,
  Stack,
  Text,
  ThemeIcon,
  Timeline,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import { AI_COLOR } from '../icons';
import { deriveProgressSteps, deriveRunOutcome } from '../agentProgress';
import type { ProgressStep, ProgressStepState } from '../agentProgress';
import type { AgentRunTraceState } from '../agentRuns';
import AgentRunTrace from './AgentRunTrace';

const STEP_ICON: Record<Exclude<ProgressStepState, 'running'>, { icon: string; color: string }> = {
  pending: { icon: 'material-symbols:circle-outline', color: 'gray' },
  done: { icon: 'material-symbols:check', color: 'teal' },
  skipped: { icon: 'material-symbols:remove', color: 'gray' },
  stopped: { icon: 'material-symbols:stop-circle-outline', color: 'yellow' },
};

const BULLET_SIZE = 22;

function Bullet({ state }: { state: ProgressStepState }) {
  if (state === 'running') return <Loader size={14} color={AI_COLOR} />;
  const { icon, color } = STEP_ICON[state];
  return (
    <ThemeIcon size={BULLET_SIZE} radius="xl" variant={state === 'done' ? 'filled' : 'light'} color={color}>
      <Icon icon={icon} width={13} />
    </ThemeIcon>
  );
}

function stepDescription(step: ProgressStep): string | null {
  if (step.detail) return step.detail;
  if (step.state === 'running') return 'In progress…';
  if (step.state === 'pending') return 'Waiting';
  return null;
}

const END_NOTE: Partial<Record<AgentRunTraceState['status'], { color: string; text: string }>> = {
  cancelled: { color: 'yellow', text: 'The run was stopped before it finished.' },
  failed: { color: 'red', text: 'The run failed. The steps above show how far it got.' },
  budget: { color: 'yellow', text: 'The run stopped because its budget was used up.' },
};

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
}

/**
 * An agent-team run in plain language: a vertical list of steps (investigate,
 * double-check, pin, ask, report) that fills in from the run's events, then a
 * result card saying what was written. The full per-agent trace stays one
 * click away under "Technical details".
 */
const AgentTeamProgress: React.FC<Props> = ({
  trace,
  question,
  pending,
  error,
  onCancel,
  onOpenThread,
  onOpenReport,
}) => {
  const [detailsOpen, setDetailsOpen] = useState(false);
  if (trace.status === 'idle' && !error) return null;

  const steps = deriveProgressSteps(trace);
  const running = trace.status === 'running';
  const finished = !running && trace.status !== 'idle';
  const outcome = deriveRunOutcome(trace);
  // The timeline line is drawn up to the last step that is no longer waiting.
  const active = steps.reduce((last, s, i) => (s.state === 'pending' ? last : i), -1);
  const endNote = END_NOTE[trace.status];

  const written: string[] = [];
  if (outcome.notes > 0) {
    written.push(`${outcome.notes} ${outcome.notes === 1 ? 'note' : 'notes'} pinned on figures`);
  }
  if (outcome.questions > 0) {
    written.push(`${outcome.questions} open ${outcome.questions === 1 ? 'question' : 'questions'}`);
  }
  if (outcome.reportId) written.push('Report saved');

  return (
    <Stack gap="xs" data-testid="agent-team-progress">
      {question && (
        <Group gap="xs" wrap="nowrap" align="flex-start">
          <Text size="xs" fw={600} lineClamp={2} style={{ flex: 1, minWidth: 0 }}>
            {question}
          </Text>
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
        <Timeline
          active={active}
          bulletSize={BULLET_SIZE}
          lineWidth={2}
          color={AI_COLOR}
          data-testid="agent-team-steps"
        >
          {steps.map((s) => (
            <Timeline.Item
              key={s.role}
              bullet={<Bullet state={s.state} />}
              title={
                <Text size="sm" fw={s.state === 'running' ? 600 : 500} c={s.state === 'pending' || s.state === 'skipped' ? 'dimmed' : undefined}>
                  {s.title}
                </Text>
              }
              data-state={s.state}
            >
              <Text size="xs" c="dimmed">
                {stepDescription(s)}
              </Text>
            </Timeline.Item>
          ))}
        </Timeline>
      )}

      {finished && (
        <Paper withBorder radius="sm" p="xs" data-testid="agent-team-result">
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
                  Confirmed findings{outcome.verdicts ? ` (${outcome.verdicts})` : ''}
                </Text>
                {outcome.confirmed.map(({ finding, threads }) => (
                  <Group key={finding.finding_id} gap={6} wrap="nowrap" align="flex-start">
                    <Icon
                      icon="material-symbols:check-circle-outline"
                      width={14}
                      color="var(--mantine-color-teal-6)"
                      style={{ flexShrink: 0, marginTop: 2 }}
                    />
                    <Text size="xs" style={{ flex: 1, minWidth: 0 }}>
                      {finding.title}
                    </Text>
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
                ))}
              </Stack>
            ) : (
              trace.status === 'complete' && (
                <Text size="xs" c="dimmed">
                  No finding was confirmed{outcome.verdicts ? ` (${outcome.verdicts})` : ''}.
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
            <AgentRunTrace trace={trace} onOpenThread={onOpenThread} onOpenReport={onOpenReport} />
          </Collapse>
        </>
      )}
    </Stack>
  );
};

export default AgentTeamProgress;
