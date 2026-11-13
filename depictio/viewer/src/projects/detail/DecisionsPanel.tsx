import React, { useMemo, useState } from 'react';
import {
  Badge,
  Card,
  Group,
  Progress,
  SegmentedControl,
  Stack,
  Table,
  Text,
  Title,
  Tooltip,
} from '@mantine/core';
import {
  DECISION_REVIEW_BELOW,
  DECISION_STEPS,
  decisionNeedsReview,
  type Decision,
  type DecisionBy,
  type DecisionStep,
} from 'depictio-react-core';

const STEP_LABELS: Record<DecisionStep, string> = {
  detect: 'Pipeline detection',
  template: 'Template choice',
  recognise: 'Recognised files',
  left_out: 'Outputs left out',
  unknown_file: 'Unknown files',
  tabs: 'Dashboard tabs',
  figure: 'Figures',
  colour: 'Chart colours',
  analysis: 'Analysis mode',
  slot: 'Dashboard slots',
  gate: 'Checks on filled slots',
  lint: 'Authoring rules',
  update: 'Template update',
};

const BY_LABELS: Record<DecisionBy, string> = {
  rule: 'Rule',
  jev: 'Jev',
  llm: 'LLM',
  default: 'Default',
  user: 'User',
};

// Mantine palette names, so the badges follow the theme.
const BY_COLORS: Record<DecisionBy, string> = {
  rule: 'gray',
  jev: 'violet',
  llm: 'blue',
  default: 'orange',
  user: 'teal',
};

interface TemplateOriginLike {
  decisions?: Decision[];
}

export function formatCost(usd: number): string {
  return usd < 0.01 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(2)}`;
}

const ConfidenceBar: React.FC<{ value: number }> = ({ value }) => (
  <Group gap="xs" wrap="nowrap" w={110}>
    <Progress
      value={value * 100}
      size="sm"
      w={70}
      color={value < DECISION_REVIEW_BELOW ? 'orange' : 'teal'}
      aria-label={`Confidence ${Math.round(value * 100)}%`}
    />
    <Text size="xs" c="dimmed">
      {Math.round(value * 100)}%
    </Text>
  </Group>
);

const DecisionRow: React.FC<{ decision: Decision }> = ({ decision: d }) => {
  const probabilities = Object.entries(d.probabilities ?? {}).sort((a, b) => b[1] - a[1]);
  const answer = (
    <Text size="sm" fw={500}>
      {d.answer}
    </Text>
  );
  return (
    <Table.Tr data-testid="decision-row">
      <Table.Td>
        <Text size="sm" ff="monospace" style={{ wordBreak: 'break-word' }}>
          {d.subject}
        </Text>
      </Table.Td>
      <Table.Td>
        <Text size="sm">{d.question}</Text>
        {d.reason && (
          <Text size="xs" c="dimmed" mt={2}>
            {d.reason}
          </Text>
        )}
      </Table.Td>
      <Table.Td>
        {probabilities.length > 0 ? (
          <Tooltip
            withArrow
            multiline
            label={
              <Stack gap={0}>
                {probabilities.map(([option, p]) => (
                  <Text key={option} size="xs">
                    {option}: {(p * 100).toFixed(0)}%
                  </Text>
                ))}
              </Stack>
            }
          >
            {answer}
          </Tooltip>
        ) : (
          answer
        )}
      </Table.Td>
      <Table.Td>
        <Group gap={6} wrap="nowrap">
          <Badge variant="light" color={BY_COLORS[d.by]} size="sm">
            {BY_LABELS[d.by]}
          </Badge>
          {d.model && (
            <Text size="xs" c="dimmed">
              {d.model}
            </Text>
          )}
        </Group>
      </Table.Td>
      <Table.Td>{d.confidence != null && <ConfidenceBar value={d.confidence} />}</Table.Td>
    </Table.Tr>
  );
};

/**
 * The rows of one group of decisions: subject, question and reason, answer (with
 * the option probabilities on hover), who decided and how sure. Shared with the
 * Construction tab, which lists a step's or a fiche's decisions the same way.
 */
export const DecisionsTable: React.FC<{ rows: Decision[] }> = ({ rows }) => (
  <Table.ScrollContainer minWidth={560}>
    <Table verticalSpacing="xs" highlightOnHover>
      <Table.Thead>
        <Table.Tr>
          <Table.Th>Subject</Table.Th>
          <Table.Th>Question</Table.Th>
          <Table.Th>Answer</Table.Th>
          <Table.Th>Decided by</Table.Th>
          <Table.Th>Confidence</Table.Th>
        </Table.Tr>
      </Table.Thead>
      <Table.Tbody>
        {rows.map((d, i) => (
          <DecisionRow key={`${d.subject}-${i}`} decision={d} />
        ))}
      </Table.Tbody>
    </Table>
  </Table.ScrollContainer>
);

/**
 * The decisions an automatic run took to build this project (pipeline, template,
 * tabs, slots...), grouped by step, each with who answered and how sure.
 * "To review" lists the uncertain ones: model answers under 70% confidence and
 * fallbacks. Read from `template_origin.decisions`.
 */
export const DecisionsPanel: React.FC<{ templateOrigin: unknown }> = ({ templateOrigin }) => {
  const origin = (templateOrigin && typeof templateOrigin === 'object'
    ? templateOrigin
    : {}) as TemplateOriginLike;
  const decisions = useMemo(() => origin.decisions ?? [], [origin.decisions]);
  const [view, setView] = useState<'all' | 'review'>('all');

  const shown = useMemo(
    () => (view === 'review' ? decisions.filter(decisionNeedsReview) : decisions),
    [decisions, view],
  );
  const grouped = useMemo(
    () =>
      DECISION_STEPS.map((step) => ({
        step,
        rows: shown.filter((d) => d.step === step),
      })).filter((g) => g.rows.length > 0),
    [shown],
  );
  const summary = useMemo(() => {
    const counts: Partial<Record<DecisionBy, number>> = {};
    let cost = 0;
    let hasCost = false;
    for (const d of decisions) {
      counts[d.by] = (counts[d.by] ?? 0) + 1;
      if (d.cost_usd != null) {
        cost += d.cost_usd;
        hasCost = true;
      }
    }
    return { counts, cost: hasCost ? cost : null };
  }, [decisions]);
  const reviewCount = useMemo(() => decisions.filter(decisionNeedsReview).length, [decisions]);

  if (decisions.length === 0) {
    return (
      <Card withBorder radius="md" padding="lg" data-testid="decisions-panel">
        <Text c="dimmed" size="sm">
          No decisions recorded for this project (it was not built by the automatic flow).
        </Text>
      </Card>
    );
  }

  return (
    <Card withBorder radius="md" padding="lg" data-testid="decisions-panel">
      <Stack gap="md">
        <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm">
          <Stack gap={4}>
            <Title order={4}>Decisions</Title>
            <Group gap="xs">
              <Text size="sm" c="dimmed">
                {decisions.length} decision{decisions.length === 1 ? '' : 's'}
              </Text>
              {(Object.keys(BY_LABELS) as DecisionBy[])
                .filter((by) => summary.counts[by])
                .map((by) => (
                  <Badge key={by} variant="light" color={BY_COLORS[by]} size="sm">
                    {BY_LABELS[by]} {summary.counts[by]}
                  </Badge>
                ))}
              {summary.cost != null && (
                <Text size="sm" c="dimmed">
                  Cost {formatCost(summary.cost)}
                </Text>
              )}
            </Group>
          </Stack>
          <SegmentedControl
            size="xs"
            value={view}
            onChange={(v: string) => setView(v as 'all' | 'review')}
            data={[
              { value: 'all', label: 'All' },
              { value: 'review', label: `To review (${reviewCount})` },
            ]}
          />
        </Group>

        {grouped.length === 0 && (
          <Text c="dimmed" size="sm">
            Nothing to review: every model answer was above{' '}
            {Math.round(DECISION_REVIEW_BELOW * 100)}% confidence.
          </Text>
        )}

        {grouped.map(({ step, rows }) => (
          <Stack key={step} gap="xs" data-testid={`decisions-step-${step}`}>
            <Group gap="xs">
              <Text fw={600} size="sm">
                {STEP_LABELS[step]}
              </Text>
              <Badge variant="default" size="xs" circle>
                {rows.length}
              </Badge>
            </Group>
            <DecisionsTable rows={rows} />
          </Stack>
        ))}
      </Stack>
    </Card>
  );
};

export default DecisionsPanel;
