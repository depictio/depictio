import React, { useMemo } from 'react';
import {
  Anchor,
  Badge,
  Card,
  Group,
  Paper,
  SimpleGrid,
  Stack,
  Table,
  Text,
  Title,
  Tooltip,
} from '@mantine/core';
import type { AgentCall, Decision, StepRecord, TraceArtefact } from 'depictio-react-core';

import { formatCost } from '../DecisionsPanel';
import { ChecksList } from '../FicheView';
import { EngineChip, engineMeta, engineSummary, isUsed, stepEngineUse } from './engines';
import {
  asText,
  CallNumber,
  cardId,
  cssColor,
  Disclosure,
  duration,
  KeyValues,
  Mono,
  NumberDot,
  OUTCOME_LABELS,
  outcomeColor,
  prettyResponse,
  StatusBadge,
  stepTitle,
  type TraceContext,
} from './shared';

/** A slot id or tag that stands for a fiche becomes a link to it. */
const FicheLink: React.FC<{ id: string; ctx: TraceContext }> = ({ id, ctx }) => {
  const tag = ctx.resolveFiche(id);
  return tag ? (
    <Anchor component="button" type="button" size="sm" ta="left" onClick={() => ctx.onFiche(tag)}>
      {id}
    </Anchor>
  ) : (
    <>{id}</>
  );
};

// ---------------------------------------------------------------------------
// Who decides
// ---------------------------------------------------------------------------

const WhoDecides: React.FC<{ step: StepRecord }> = ({ step }) => {
  const uses = stepEngineUse(step);
  const about = step.about;
  return (
    <Paper
      withBorder
      radius="md"
      p="sm"
      data-testid="who-decides"
      style={{ background: 'var(--mantine-color-default-hover)' }}
    >
      <Stack gap="xs">
        <Text size="xs" c="dimmed" fw={700} tt="uppercase">
          Who decides
        </Text>
        <Group gap="xs" wrap="wrap">
          {uses.map((u) => (
            <EngineChip
              key={u.engine}
              engine={u.engine}
              detail={engineSummary(u)}
              dimmed={!isUsed(u) && u.engine !== 'rule'}
            />
          ))}
        </Group>
        {about?.how && (
          <Text size="sm">
            <b>How.</b> {about.how}
          </Text>
        )}
        {about?.why && (
          <Text size="sm">
            <b>Why this way.</b> {about.why}
          </Text>
        )}
      </Stack>
    </Paper>
  );
};

// ---------------------------------------------------------------------------
// Agent calls
// ---------------------------------------------------------------------------

const Fact: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
  <Text size="xs" c="dimmed">
    {label} <Text span size="xs" c="var(--mantine-color-text)" fw={600}>{children}</Text>
  </Text>
);

const CallBlock: React.FC<{
  call: AgentCall;
  stepIndex: number;
  callIndex: number;
  ctx: TraceContext;
}> = ({ call: c, stepIndex, callIndex, ctx }) => {
  const meta = engineMeta(c.agent);
  const n = `${stepIndex + 1}.${callIndex + 1}`;
  const filled = c.filled ?? [];
  return (
    <Paper
      withBorder
      radius="md"
      p="sm"
      id={cardId.call(stepIndex, callIndex)}
      data-testid="construction-call-block"
      style={{ borderLeft: `4px solid ${cssColor(meta.color)}`, scrollMarginTop: 80 }}
    >
      <Stack gap="xs">
        <Group gap="xs" wrap="wrap">
          <CallNumber n={n} color={meta.color} />
          <EngineChip engine={c.agent} />
          <Text size="sm" fw={600} style={{ wordBreak: 'break-word' }}>
            {c.role}
          </Text>
          <Badge variant="light" size="sm" color={outcomeColor(c)}>
            {OUTCOME_LABELS[c.outcome ?? 'kept'] ?? c.outcome}
          </Badge>
          {(c.attempt ?? 1) > 1 && (
            <Text size="xs" c="dimmed">
              try {c.attempt}
            </Text>
          )}
        </Group>
        <Group gap="md" wrap="wrap">
          {c.model && <Fact label="model">{c.model}</Fact>}
          {c.confidence != null && <Fact label="confidence">{c.confidence.toFixed(2)}</Fact>}
          {c.tokens_in != null && (
            <Fact label="tokens">
              {c.tokens_in.toLocaleString()} → {(c.tokens_out ?? 0).toLocaleString()}
            </Fact>
          )}
          {!!c.cost_usd && <Fact label="cost">{formatCost(c.cost_usd)}</Fact>}
          {c.cached ? (
            <Tooltip label="Answered from the gateway's cache">
              <Badge variant="light" color="gray" size="sm">
                cached
              </Badge>
            </Tooltip>
          ) : (
            c.duration_ms != null && <Fact label="time">{duration(c.duration_ms)}</Fact>
          )}
        </Group>
        {c.reason && (
          <Text size="sm">
            <b>Why:</b> {c.reason}
          </Text>
        )}
        <Group gap={6} wrap="wrap" align="baseline">
          <Text size="sm" fw={700}>
            Wrote:
          </Text>
          {filled.length > 0 ? (
            filled.map((id, k) => (
              <Text key={id} size="sm" span>
                <FicheLink id={id} ctx={ctx} />
                {k < filled.length - 1 ? ',' : ''}
              </Text>
            ))
          ) : (
            <Text size="sm" c="dimmed">
              nothing
            </Text>
          )}
        </Group>
        <Disclosure title="Prompt and result">
          <SimpleGrid cols={{ base: 1, md: 2 }} spacing="xs">
            <Stack gap={2} style={{ minWidth: 0 }}>
              <Text size="xs" c="dimmed" fw={700} tt="uppercase">
                Prompt
              </Text>
              <Mono maxHeight={340}>{c.prompt || 'no prompt'}</Mono>
            </Stack>
            <Stack gap={2} style={{ minWidth: 0 }}>
              <Text size="xs" c="dimmed" fw={700} tt="uppercase">
                Result
              </Text>
              <Mono maxHeight={340}>{c.response ? prettyResponse(c.response) : 'no answer'}</Mono>
            </Stack>
          </SimpleGrid>
        </Disclosure>
      </Stack>
    </Paper>
  );
};

// ---------------------------------------------------------------------------
// Values the AI changed, decisions
// ---------------------------------------------------------------------------

const DiffRow: React.FC<{ artefact: TraceArtefact; ctx: TraceContext }> = ({ artefact: a, ctx }) => (
  <Stack gap={4}>
    <Text size="sm" fw={600} ff="monospace">
      <FicheLink id={a.subject} ctx={ctx} />
    </Text>
    <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="xs">
      <Stack gap={2} style={{ minWidth: 0 }}>
        <Text size="xs" c="dimmed">
          Skeleton default
        </Text>
        <Mono maxHeight={200} accent={cssColor('red')}>
          {asText(a.before)}
        </Mono>
      </Stack>
      <Stack gap={2} style={{ minWidth: 0 }}>
        <Text size="xs" c="dimmed">
          AI value
        </Text>
        <Mono maxHeight={200} accent={cssColor('green')}>
          {asText(a.after)}
        </Mono>
      </Stack>
    </SimpleGrid>
  </Stack>
);

const CONFIDENCE_LOW = 0.7;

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

// ---------------------------------------------------------------------------
// One card per step
// ---------------------------------------------------------------------------

const Section: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
  <Stack gap={4}>
    <Text size="xs" c="dimmed" fw={700} tt="uppercase">
      {label}
    </Text>
    {children}
  </Stack>
);

const StepCard: React.FC<{ step: StepRecord; index: number; ctx: TraceContext }> = ({
  step: s,
  index,
  ctx,
}) => {
  const calls = s.calls ?? [];
  const decisions = s.decisions ?? [];
  const diffs = useMemo(() => (s.artefacts ?? []).filter((a) => a.kind === 'diff'), [s.artefacts]);
  const cost = calls.reduce((sum, c) => sum + (c.cost_usd ?? 0), 0);
  const timing = [
    s.duration_ms ? duration(s.duration_ms) : '',
    cost > 0 ? formatCost(cost) : '',
  ].filter(Boolean);
  const hasSummary = !!s.summary || (s.checks ?? []).length > 0;
  return (
    <Card
      withBorder
      radius="md"
      padding="md"
      id={cardId.step(index)}
      data-testid="construction-step-card"
      style={{ scrollMarginTop: 80 }}
    >
      <Stack gap="md">
        <Group justify="space-between" align="center" wrap="nowrap" gap="sm">
          <Group gap="sm" wrap="nowrap" style={{ minWidth: 0 }}>
            <NumberDot n={index + 1} status={s.status} />
            <Title order={5} style={{ wordBreak: 'break-word' }}>
              {stepTitle(s)}
            </Title>
            <StatusBadge status={s.status} />
          </Group>
          {timing.length > 0 && (
            <Text size="sm" c="dimmed" style={{ whiteSpace: 'nowrap' }}>
              {timing.join(' · ')}
            </Text>
          )}
        </Group>

        {s.about?.purpose && <Text size="md">{s.about.purpose}</Text>}

        {s.about && <WhoDecides step={s} />}

        {hasSummary && (
          <Section label="What happened">
            {s.summary && <Text size="sm">{s.summary}</Text>}
            <ChecksList checks={s.checks} />
          </Section>
        )}

        <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="md">
          <Section label="In">
            <KeyValues data={s.inputs} />
          </Section>
          <Section label="Out">
            <KeyValues data={s.outputs} />
          </Section>
        </SimpleGrid>

        {calls.length > 0 && (
          <Section label={`Agent calls (${calls.length})`}>
            <Stack gap="xs">
              {calls.map((c, j) => (
                <CallBlock key={j} call={c} stepIndex={index} callIndex={j} ctx={ctx} />
              ))}
            </Stack>
          </Section>
        )}

        {diffs.length > 0 && (
          <Disclosure title={`Values the AI changed (${diffs.length})`}>
            <Stack gap="sm">
              {diffs.map((a, i) => (
                <DiffRow key={`${a.subject}-${i}`} artefact={a} ctx={ctx} />
              ))}
            </Stack>
          </Disclosure>
        )}

        {decisions.length > 0 && (
          <Disclosure
            title={`Decisions (${decisions.length})`}
            defaultOpen={decisions.length <= 6}
          >
            <StepDecisions rows={decisions} />
          </Disclosure>
        )}
      </Stack>
    </Card>
  );
};

export const StepCards: React.FC<{ steps: StepRecord[]; ctx: TraceContext }> = ({ steps, ctx }) => (
  <Stack gap="md" data-testid="construction-steps">
    <Title order={5}>Step by step</Title>
    {steps.map((s, i) => (
      <StepCard key={`${s.step}-${i}`} step={s} index={i} ctx={ctx} />
    ))}
  </Stack>
);
