import React, { useEffect, useMemo, useState } from 'react';
import { Box, Group, SimpleGrid, Stack, Table, Text, Title, UnstyledButton } from '@mantine/core';
import { useMediaQuery } from '@mantine/hooks';
import { Icon } from '@iconify/react';
import type { AgentCall, Decision, StepRecord, TraceCheck } from 'depictio-react-core';

import { formatCost } from '../DecisionsPanel';
import { CallBlock } from './CallBlock';
import { ComponentStrip, type ComponentRef } from './ComponentStrip';
import { DiffRow, TabTextBlock } from './Diff';
import { chainEngines, EngineChip, engineMeta, isUsed, stepEngineUse } from './engines';
import {
  cardId,
  cssColor,
  Disclosure,
  duration,
  IconPill,
  KeyValues,
  OUTCOME_COLORS,
  OUTCOME_ICONS,
  OUTCOME_LABELS,
  OUTCOME_ORDER,
  outcomeOf,
  revealAndFlash,
  STATUS_ICONS,
  STATUS_LABELS,
  StatusBadge,
  statusVar,
  stepIcon,
  stepLabel,
  stepTitle,
} from './shared';
import {
  callComponentTags,
  componentDiffs,
  otherDiffs,
  stepAttribution,
  stepKeptTags,
  tabDiffs,
  type TraceIndex,
} from './traceModel';

const CONFIDENCE_LOW = 0.7;

// ---------------------------------------------------------------------------
// Pieces of a step
// ---------------------------------------------------------------------------

const StepDecisions: React.FC<{ rows: Decision[] }> = ({ rows }) => (
  <Table.ScrollContainer minWidth={720}>
    <Table verticalSpacing="xs" highlightOnHover data-testid="step-decisions">
      <Table.Thead>
        <Table.Tr>
          <Table.Th w={40}>#</Table.Th>
          <Table.Th>Subject</Table.Th>
          <Table.Th>Question</Table.Th>
          <Table.Th>Answer</Table.Th>
          <Table.Th>By</Table.Th>
          <Table.Th>Conf.</Table.Th>
          <Table.Th>Why</Table.Th>
        </Table.Tr>
      </Table.Thead>
      <Table.Tbody>
        {rows.map((d, i) => (
          <Table.Tr key={`${d.subject}-${i}`}>
            <Table.Td>
              <Text size="xs" c="dimmed">
                {i + 1}
              </Text>
            </Table.Td>
            <Table.Td>
              <Text size="xs" ff="monospace" style={{ wordBreak: 'break-word' }}>
                {d.subject}
              </Text>
            </Table.Td>
            <Table.Td>
              <Text size="sm">{d.question}</Text>
            </Table.Td>
            <Table.Td>
              <Text size="sm" fw={600} style={{ wordBreak: 'break-word' }}>
                {d.answer}
              </Text>
            </Table.Td>
            <Table.Td>
              <EngineChip engine={d.by} size="xs" />
            </Table.Td>
            <Table.Td>
              {d.confidence != null && (
                <Text size="xs" c={d.confidence < CONFIDENCE_LOW ? 'orange' : undefined}>
                  {d.confidence.toFixed(2)}
                </Text>
              )}
            </Table.Td>
            <Table.Td>
              <Text size="xs" c="dimmed">
                {d.reason}
              </Text>
            </Table.Td>
          </Table.Tr>
        ))}
      </Table.Tbody>
    </Table>
  </Table.ScrollContainer>
);

/** Checks as rows with a tick or a cross. */
const CheckRows: React.FC<{ checks: TraceCheck[] }> = ({ checks }) => (
  <Stack gap={4} data-testid="step-checks">
    {checks.map((c, i) => (
      <Group key={`${c.name}-${i}`} gap={6} wrap="nowrap" align="flex-start">
        <Icon
          icon={c.passed ? 'mdi:check-circle' : 'mdi:close-circle'}
          width={18}
          role="img"
          aria-label={c.passed ? 'Passed' : 'Failed'}
          style={{
            flex: '0 0 auto',
            marginTop: 1,
            color: cssColor(c.passed ? 'teal' : 'red'),
          }}
        />
        <Text size="sm" style={{ minWidth: 0, wordBreak: 'break-word' }}>
          {c.name}
          {c.subject && (
            <Text span size="xs" c="dimmed" ff="monospace">
              {' '}
              {c.subject}
            </Text>
          )}
          {c.detail && (
            <Text span size="xs" c="dimmed">
              {' '}
              {c.detail}
            </Text>
          )}
        </Text>
      </Group>
    ))}
  </Stack>
);

const Section: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
  <Stack gap={4}>
    <Text size="xs" c="dimmed" fw={700} tt="uppercase">
      {label}
    </Text>
    {children}
  </Stack>
);

const isScalar = (data?: Record<string, unknown>): boolean =>
  Object.values(data ?? {}).every((v) => v === null || typeof v !== 'object');

/** Stacked bar of what became of the agent calls, with a count per outcome. */
const OutcomeSummary: React.FC<{ calls: AgentCall[] }> = ({ calls }) => {
  const counts = OUTCOME_ORDER.map((o) => ({
    outcome: o,
    n: calls.filter((c) => outcomeOf(c) === o).length,
  })).filter((x) => x.n > 0);
  if (counts.length === 0) return null;
  const text = counts.map((x) => `${x.n} ${(OUTCOME_LABELS[x.outcome] ?? x.outcome).toLowerCase()}`).join(', ');
  return (
    <Stack gap={6} data-testid="outcome-summary">
      <Box
        role="img"
        aria-label={`Outcome of ${calls.length} calls: ${text}`}
        style={{
          display: 'flex',
          height: 8,
          borderRadius: 4,
          overflow: 'hidden',
          background: 'var(--mantine-color-default-border)',
          maxWidth: 420,
        }}
      >
        {counts.map((x) => (
          <Box
            key={x.outcome}
            title={`${x.n} ${OUTCOME_LABELS[x.outcome]}`}
            style={{ flex: x.n, background: cssColor(OUTCOME_COLORS[x.outcome]) }}
          />
        ))}
      </Box>
      <Group gap={6}>
        {counts.map((x) => (
          <IconPill key={x.outcome} icon={OUTCOME_ICONS[x.outcome]} color={OUTCOME_COLORS[x.outcome]}>
            {x.n} {(OUTCOME_LABELS[x.outcome] ?? x.outcome).toLowerCase()}
          </IconPill>
        ))}
      </Group>
    </Stack>
  );
};

/** Figures step: how many of the figures were kept, folded under a tab, or dropped. */
const FigureCounts: React.FC<{ index: TraceIndex }> = ({ index }) => {
  const f = index.fiches;
  const kept = f.filter((x) => x.status === 'lead' || x.status === 'kept').length;
  const folded = f.filter((x) => x.status === 'folded').length;
  const dropped = f.filter((x) => x.status === 'dropped').length;
  if (kept + folded + dropped === 0) return null;
  return (
    <Group gap={6} data-testid="figure-counts">
      <IconPill icon="mdi:check-circle-outline" color="teal">
        {kept} kept
      </IconPill>
      <IconPill icon="mdi:arrow-collapse-vertical" color="yellow" muted={folded === 0}>
        {folded} folded
      </IconPill>
      <IconPill icon="mdi:close-circle-outline" color="red" muted={dropped === 0}>
        {dropped} dropped
      </IconPill>
    </Group>
  );
};

const SmallFact: React.FC<{ icon: string; label: string; children: React.ReactNode }> = ({
  icon,
  label,
  children,
}) => (
  <Group gap={3} wrap="nowrap" align="center">
    <Icon icon={icon} width={14} role="img" aria-label={label} style={{ opacity: 0.7 }} />
    <Text size="xs" c="dimmed">
      {children}
    </Text>
  </Group>
);

// ---------------------------------------------------------------------------
// The rail: a badge per step, the line to the next coloured by who worked
// ---------------------------------------------------------------------------

const StepBadge: React.FC<{ n: number; step: StepRecord; size: number }> = ({ n, step, size }) => {
  const color = statusVar(step.status);
  const mark = Math.round(size * 0.46);
  return (
    <Box
      role="img"
      aria-label={`Step ${n}, ${stepLabel(step)}, ${STATUS_LABELS[step.status ?? 'ok']}`}
      style={{
        position: 'relative',
        flex: '0 0 auto',
        width: size,
        height: size,
        borderRadius: '50%',
        background: color,
        color: 'var(--mantine-color-white)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        opacity: step.status === 'skipped' ? 0.7 : 1,
      }}
    >
      <Icon icon={stepIcon(step.step)} width={Math.round(size * 0.55)} aria-hidden />
      <Box
        aria-hidden
        style={{
          position: 'absolute',
          right: -3,
          bottom: -3,
          width: mark,
          height: mark,
          borderRadius: '50%',
          background: 'var(--mantine-color-body)',
          border: `1.5px solid ${color}`,
          color,
          fontSize: Math.max(9, Math.round(size * 0.27)),
          fontWeight: 700,
          lineHeight: 1,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
        }}
      >
        {n}
      </Box>
    </Box>
  );
};

/** Grey when only rules ran; the colour of the agents that did, a gradient for several. */
function railBackground(step: StepRecord): string {
  const agents = stepEngineUse(step)
    .filter((u) => isUsed(u) && (u.engine === 'jev' || u.engine === 'llm' || u.engine === 'subagent'))
    .map((u) => cssColor(engineMeta(u.engine).color));
  if (agents.length === 0) return 'var(--mantine-color-default-border)';
  if (agents.length === 1) return agents[0];
  return `linear-gradient(to bottom, ${agents.join(', ')})`;
}

// ---------------------------------------------------------------------------
// One step
// ---------------------------------------------------------------------------

interface RowProps {
  index: TraceIndex;
  i: number;
  last: boolean;
  badge: number;
  gap: number;
  onOpen: (tag: string) => void;
}

const StepRow: React.FC<RowProps> = ({ index, i, last, badge, gap, onOpen }) => {
  const s: StepRecord = index.steps[i];
  const tagOf = index.tagOfStep[i];
  const calls = s.calls ?? [];
  const decisions = s.decisions ?? [];
  const checks = s.checks ?? [];
  const failed = checks.filter((c) => !c.passed);
  const passed = checks.filter((c) => c.passed);

  const { callRefs, stripRefs, other } = useMemo(() => {
    const stepCalls = s.calls ?? [];
    const refOf = (tag: string, call?: AgentCall): ComponentRef | null => {
      const fiche = index.byTag.get(tag);
      return fiche
        ? {
            fiche,
            attribution: stepAttribution(tag, s, tagOf, call),
            diffs: componentDiffs(tag, s, tagOf),
          }
        : null;
    };
    const keep = (r: ComponentRef | null): r is ComponentRef => r !== null;
    const perCall = stepCalls.map((c) =>
      callComponentTags(c, tagOf)
        .map((t) => refOf(t, c))
        .filter(keep),
    );
    const already = new Set(perCall.flat().map((r) => r.fiche.tag));
    const tabs = stepCalls.flatMap((c) => c.tabs ?? []);
    return {
      callRefs: perCall,
      stripRefs: stepKeptTags(s, index.fiches, tagOf)
        .filter((t) => !already.has(t))
        .map((t) => refOf(t))
        .filter(keep),
      other: otherDiffs(s, tagOf, tabs),
    };
  }, [index, s, tagOf]);

  const cost = calls.reduce((sum, c) => sum + (c.cost_usd ?? 0), 0);
  const hasInOut = Object.keys(s.inputs ?? {}).length > 0 || Object.keys(s.outputs ?? {}).length > 0;
  const outputsInline = calls.length === 0 && isScalar(s.outputs) && Object.keys(s.outputs ?? {}).length > 0;
  const about = s.about;

  return (
    <Box
      id={cardId.step(i)}
      data-testid="timeline-row"
      data-step={s.step}
      data-step-index={i}
      style={{ display: 'flex', gap, scrollMarginTop: 80, borderRadius: 'var(--mantine-radius-md)' }}
    >
      <Box
        style={{
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          flex: '0 0 auto',
          width: badge,
        }}
      >
        <StepBadge n={i + 1} step={s} size={badge} />
        {!last && (
          <Box
            aria-hidden
            data-testid="rail-segment"
            style={{
              flex: 1,
              width: 3,
              minHeight: 16,
              marginTop: 4,
              borderRadius: 2,
              background: railBackground(s),
            }}
          />
        )}
      </Box>
      <Stack gap="sm" style={{ flex: 1, minWidth: 0, paddingBottom: last ? 0 : 28 }}>
        <Group gap="xs" wrap="wrap" align="center">
          <Title order={5} style={{ wordBreak: 'break-word' }}>
            {stepTitle(s)}
          </Title>
          {chainEngines(s).map((e) => (
            <EngineChip key={e} engine={e} size="xs" />
          ))}
          <StatusBadge status={s.status} />
          {(s.duration_ms || cost > 0) && (
            <Group gap="sm" ml="auto" wrap="nowrap">
              {!!s.duration_ms && (
                <SmallFact icon="mdi:timer-outline" label="Duration">
                  {duration(s.duration_ms)}
                </SmallFact>
              )}
              {cost > 0 && (
                <SmallFact icon="mdi:currency-usd" label="Cost">
                  {formatCost(cost)}
                </SmallFact>
              )}
            </Group>
          )}
        </Group>

        {s.summary && <Text size="sm">{s.summary}</Text>}

        {(s.step === 'fill' || s.step === 'figure_design') && <OutcomeSummary calls={calls} />}
        {s.step === 'figures' && <FigureCounts index={index} />}

        {(about?.purpose || about?.how || about?.why) && (
          <Disclosure title="What this step is for, how and why">
            <Stack gap={4}>
              {about.purpose && (
                <Text size="sm">
                  <b>What it is for.</b> {about.purpose}
                </Text>
              )}
              {about.how && (
                <Text size="sm">
                  <b>How.</b> {about.how}
                </Text>
              )}
              {about.why && (
                <Text size="sm">
                  <b>Why this way.</b> {about.why}
                </Text>
              )}
            </Stack>
          </Disclosure>
        )}

        {failed.length > 0 && <CheckRows checks={failed} />}
        {passed.length > 0 && (
          <Disclosure title={`${passed.length} check${passed.length === 1 ? '' : 's'} passed`}>
            <CheckRows checks={passed} />
          </Disclosure>
        )}

        {outputsInline && <KeyValues data={s.outputs} />}
        {hasInOut && !outputsInline && (
          <Disclosure title="Inputs and outputs">
            <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="md">
              <Section label="In">
                <KeyValues data={s.inputs} />
              </Section>
              <Section label="Out">
                <KeyValues data={s.outputs} />
              </Section>
            </SimpleGrid>
          </Disclosure>
        )}

        {calls.length > 0 && (
          <Stack gap="xs">
            {calls.map((c, j) => {
              const refs = callRefs[j];
              const tabs = c.tabs ?? [];
              return (
                <CallBlock
                  key={j}
                  call={c}
                  stepIndex={i}
                  callIndex={j}
                  wrote={refs.length === 0 && tabs.length === 0 ? c.filled : undefined}
                >
                  {refs.length > 0 && <ComponentStrip refs={refs} onOpen={onOpen} />}
                  {tabs.map((t) => (
                    <TabTextBlock key={t} tab={t} diffs={tabDiffs(t, s, tagOf)} />
                  ))}
                </CallBlock>
              );
            })}
          </Stack>
        )}

        {stripRefs.length > 0 && (
          <Section label={`Components (${stripRefs.length})`}>
            <ComponentStrip refs={stripRefs} onOpen={onOpen} />
          </Section>
        )}

        {other.length > 0 && (
          <Disclosure title={`Values the AI changed (${other.length})`}>
            <Stack gap="sm">
              {other.map((a, k) => (
                <DiffRow key={`${a.subject}-${k}`} artefact={a} />
              ))}
            </Stack>
          </Disclosure>
        )}

        {decisions.length > 0 && (
          <Disclosure title={`Decisions (${decisions.length})`}>
            <StepDecisions rows={decisions} />
          </Disclosure>
        )}
      </Stack>
    </Box>
  );
};

// ---------------------------------------------------------------------------
// The step index (desktop): where you are in the run
// ---------------------------------------------------------------------------

/** The step crossing the upper part of the viewport. */
function useActiveStep(count: number): number {
  const [active, setActive] = useState(0);
  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return undefined;
    const visible = new Set<number>();
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          const i = Number((e.target as HTMLElement).dataset.stepIndex);
          if (Number.isNaN(i)) continue;
          if (e.isIntersecting) visible.add(i);
          else visible.delete(i);
        }
        if (visible.size > 0) setActive(Math.min(...visible));
      },
      { rootMargin: '-15% 0px -70% 0px' },
    );
    for (let i = 0; i < count; i += 1) {
      const el = document.getElementById(cardId.step(i));
      if (el) io.observe(el);
    }
    return () => io.disconnect();
  }, [count]);
  return active;
}

const StepIndex: React.FC<{ steps: StepRecord[]; active: number }> = ({ steps, active }) => (
  <Stack
    component="nav"
    aria-label="Steps of the run"
    gap={2}
    data-testid="step-index"
    style={{ position: 'sticky', top: 80 }}
  >
    {steps.map((s, i) => {
      const on = i === active;
      return (
        <UnstyledButton
          key={`${s.step}-${i}`}
          onClick={() => revealAndFlash(cardId.step(i))}
          aria-current={on ? 'step' : undefined}
          aria-label={`Go to step ${i + 1}, ${stepLabel(s)}`}
          style={{
            padding: '5px 8px',
            borderRadius: 'var(--mantine-radius-md)',
            background: on ? 'var(--mantine-color-blue-light)' : 'transparent',
            color: on ? 'var(--mantine-color-blue-light-color)' : 'var(--mantine-color-text)',
          }}
        >
          <Group gap={8} wrap="nowrap" align="center">
            <Icon
              icon={stepIcon(s.step)}
              width={18}
              aria-hidden
              style={{ flex: '0 0 auto', color: statusVar(s.status) }}
            />
            <Text size="sm" fw={on ? 700 : 500} truncate style={{ flex: 1, minWidth: 0 }}>
              {stepLabel(s)}
            </Text>
            {(s.status === 'warn' || s.status === 'fail') && (
              <Icon
                icon={STATUS_ICONS[s.status]}
                width={14}
                aria-hidden
                style={{ flex: '0 0 auto', color: statusVar(s.status) }}
              />
            )}
          </Group>
        </UnstyledButton>
      );
    })}
  </Stack>
);

/**
 * The run as one vertical stepper: a rail of icon badges (coloured by status,
 * numbered), a line between them coloured by who worked, and to the right of
 * each badge what the step did. On a wide screen a slim index at the side shows
 * where you are and jumps to a step.
 */
export const RunStepper: React.FC<{ index: TraceIndex; onOpen: (tag: string) => void }> = ({
  index,
  onOpen,
}) => {
  const small = useMediaQuery('(max-width: 36em)');
  const badge = small ? 32 : 42;
  const active = useActiveStep(index.steps.length);
  return (
    <Box style={{ display: 'flex', gap: 'var(--mantine-spacing-lg)', alignItems: 'flex-start' }}>
      <Stack gap={0} data-testid="run-timeline" style={{ flex: 1, minWidth: 0 }}>
        {index.steps.map((s, i) => (
          <StepRow
            key={`${s.step}-${i}`}
            index={index}
            i={i}
            last={i === index.steps.length - 1}
            badge={badge}
            gap={small ? 8 : 14}
            onOpen={onOpen}
          />
        ))}
      </Stack>
      <Box visibleFrom="md" style={{ flex: '0 0 168px', alignSelf: 'stretch' }}>
        <StepIndex steps={index.steps} active={active} />
      </Box>
    </Box>
  );
};
