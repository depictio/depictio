import React from 'react';
import { Badge, Group, Paper, SimpleGrid, Stack, Text, Tooltip } from '@mantine/core';
import { CircleQuestionMark } from 'lucide-react';
import type { AgentCall } from 'depictio-react-core';

import { formatCost } from '../DecisionsPanel';
import { EngineChip, engineMeta } from './engines';
import {
  CallNumber,
  cardId,
  Disclosure,
  duration,
  IconPill,
  modelLabel,
  Mono,
  OUTCOME_ICONS,
  OUTCOME_LABELS,
  OUTCOME_COLORS,
  outcomeOf,
  prettyResponse,
} from './shared';

const Fact: React.FC<{ label: string; title?: string; children: React.ReactNode }> = ({
  label,
  title,
  children,
}) => (
  <Text size="xs" c="dimmed" title={title}>
    {label}{' '}
    <Text span size="xs" c="var(--mantine-color-text)" fw={600}>
      {children}
    </Text>
  </Text>
);

interface CallBlockProps {
  call: AgentCall;
  stepIndex: number;
  callIndex: number;
  /** Slots it wrote that no component or tab claims, listed when there is nothing richer to show. */
  wrote?: string[];
  /** Give the block the id the summary band scrolls to; off where the call is shown a second time. */
  anchor?: boolean;
  /** Show the call's number ("6.2"). Off where the run's steps are not on screen. */
  numbered?: boolean;
  /** Replaces the call's role as its title. */
  title?: string;
  /** What the call produced: the components it wrote, the tab texts. */
  children?: React.ReactNode;
}

/**
 * One agent call: who (engine, model), what for, how it came out, what it cost,
 * then what it produced (`children`) and, folded, its prompt and result.
 */
export const CallBlock: React.FC<CallBlockProps> = ({
  call: c,
  stepIndex,
  callIndex,
  wrote,
  anchor = true,
  numbered = true,
  title,
  children,
}) => {
  const meta = engineMeta(c.agent);
  const n = `${stepIndex + 1}.${callIndex + 1}`;
  return (
    <Paper
      radius="md"
      p="sm"
      className="cn-card"
      id={anchor ? cardId.call(stepIndex, callIndex) : undefined}
      data-testid="construction-call-block"
      style={{ scrollMarginTop: 80, minWidth: 0 }}
    >
      <Stack gap="xs">
        <Group gap="xs" wrap="wrap">
          {numbered && <CallNumber n={n} tone={meta.tone} />}
          <EngineChip engine={c.agent} />
          <Text size="sm" fw={600} style={{ wordBreak: 'break-word' }}>
            {title ?? c.role}
          </Text>
          <IconPill
            icon={OUTCOME_ICONS[outcomeOf(c)] ?? CircleQuestionMark}
            color={OUTCOME_COLORS[outcomeOf(c)] ?? 'gray'}
          >
            {OUTCOME_LABELS[outcomeOf(c)] ?? c.outcome}
          </IconPill>
          {(c.attempt ?? 1) > 1 && (
            <Text size="xs" c="dimmed">
              try {c.attempt}
            </Text>
          )}
        </Group>
        <Group gap="md" wrap="wrap">
          {c.model && (
            <Fact label="model" title={c.model}>
              {modelLabel(c.model)}
            </Fact>
          )}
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
        {wrote && wrote.length > 0 && (
          <Text size="xs" c="dimmed" style={{ wordBreak: 'break-word' }}>
            Wrote: {wrote.join(', ')}
          </Text>
        )}
        {children}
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
