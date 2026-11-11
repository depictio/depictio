import React, { useMemo, useRef, useState } from 'react';
import { Card, Group, Paper, SimpleGrid, Stack, Text, Title } from '@mantine/core';
import type { RunStepStatus, RunTrace, StepRecord } from 'depictio-react-core';

import { DecisionsPanel, formatCost } from './DecisionsPanel';
import { ComponentGallery } from './construction/ComponentGallery';
import { ChainLegend, ConstructionChain } from './construction/ConstructionChain';
import { engineMeta } from './construction/engines';
import { StepCards } from './construction/StepCards';
import {
  cardId,
  duration,
  makeFicheResolver,
  revealAndFlash,
  StatusBadge,
  type TraceContext,
} from './construction/shared';

function readTrace(templateOrigin: unknown): RunTrace | null {
  if (!templateOrigin || typeof templateOrigin !== 'object') return null;
  const t = (templateOrigin as { run_trace?: unknown }).run_trace;
  if (!t || typeof t !== 'object') return null;
  const trace = t as RunTrace;
  return (trace.steps?.length ?? 0) > 0 || (trace.fiches?.length ?? 0) > 0 ? trace : null;
}

function traceStatus(steps: StepRecord[]): RunStepStatus {
  const states = new Set(steps.map((s) => s.status ?? 'ok'));
  if (states.has('fail')) return 'fail';
  return states.has('warn') ? 'warn' : 'ok';
}

const StatCard: React.FC<{ label: string; value: React.ReactNode; sub?: string }> = ({
  label,
  value,
  sub,
}) => (
  <Paper withBorder radius="md" p="sm" data-testid="construction-stat">
    <Text size="xs" c="dimmed" fw={700} tt="uppercase">
      {label}
    </Text>
    <Text fz={26} fw={700} lh={1.2}>
      {value}
    </Text>
    {sub && (
      <Text size="xs" c="dimmed" mt={2}>
        {sub}
      </Text>
    )}
  </Paper>
);

/** "40 Rule, 21 Default, 4 Jev, 20 LLM" */
function breakdown(counts: Record<string, number>, order: string[]): string {
  return order
    .filter((k) => (counts[k] ?? 0) > 0)
    .map((k) => `${counts[k]} ${engineMeta(k).label}`)
    .join(', ');
}

/**
 * How the AI built this project: the header's numbers, the run at a glance (a
 * numbered chain of steps with the engines and agent calls under each), one
 * card per step in order, then the components drawn live by tab. Read from
 * `template_origin.run_trace`; a project whose run left no trace falls back to
 * the flat decision list.
 */
export const ConstructionPanel: React.FC<{ templateOrigin: unknown; projectId?: string }> = ({
  templateOrigin,
  projectId,
}) => {
  const trace = useMemo(() => readTrace(templateOrigin), [templateOrigin]);
  const steps = useMemo(() => trace?.steps ?? [], [trace]);
  const fiches = useMemo(() => trace?.fiches ?? [], [trace]);

  // `n` makes asking for the same fiche twice a new request, so it scrolls again.
  const [focusFiche, setFocusFiche] = useState<{ tag: string; n: number } | null>(null);
  const focusCount = useRef(0);

  const ctx = useMemo<TraceContext>(
    () => ({
      fiches,
      resolveFiche: makeFicheResolver(fiches),
      onFiche: (tag) => {
        focusCount.current += 1;
        setFocusFiche({ tag, n: focusCount.current });
        revealAndFlash(cardId.fiches);
      },
      onCall: (step, call) => revealAndFlash(cardId.call(step, call)),
      onStep: (step) => revealAndFlash(cardId.step(step)),
    }),
    [fiches],
  );

  const stats = useMemo(() => {
    const calls = steps.flatMap((s) => s.calls ?? []);
    const decisions = steps.flatMap((s) => s.decisions ?? []);
    const byDecision: Record<string, number> = {};
    decisions.forEach((d) => {
      byDecision[d.by] = (byDecision[d.by] ?? 0) + 1;
    });
    const byCall: Record<string, number> = {};
    calls.forEach((c) => {
      byCall[c.agent] = (byCall[c.agent] ?? 0) + 1;
    });
    return {
      calls: calls.length,
      decisions: decisions.length,
      byDecision,
      byCall,
      cost: calls.reduce((sum, c) => sum + (c.cost_usd ?? 0), 0),
      time: steps.reduce((sum, s) => sum + (s.duration_ms ?? 0), 0),
      onDashboard: fiches.filter((f) => f.status !== 'dropped').length,
      setAside: fiches.filter((f) => f.status === 'dropped').length,
    };
  }, [steps, fiches]);

  if (!trace) return <DecisionsPanel templateOrigin={templateOrigin} />;

  const status = traceStatus(steps);
  const run = trace.run ?? {};
  const name = [run.pipeline, run.version].filter(Boolean).join(' ') || String(run.folder ?? '');

  return (
    <Card withBorder radius="md" padding="lg" data-testid="construction-panel">
      <Stack gap="xl">
        <Stack gap="md">
          <Stack gap={2}>
            <Group gap="xs" align="center">
              <Title order={3}>{name || 'Construction'}</Title>
              {steps.length > 0 && <StatusBadge status={status} />}
            </Group>
            {typeof run.folder === 'string' && run.folder && (
              <Text size="xs" c="dimmed" ff="monospace" style={{ wordBreak: 'break-all' }}>
                {run.folder}
              </Text>
            )}
          </Stack>
          <SimpleGrid cols={{ base: 2, sm: 3, lg: 6 }} spacing="sm">
            <StatCard label="Steps" value={steps.length} />
            <StatCard
              label="Decisions"
              value={stats.decisions}
              sub={breakdown(stats.byDecision, ['rule', 'default', 'jev', 'llm', 'subagent', 'user'])}
            />
            <StatCard
              label="Agent calls"
              value={stats.calls}
              sub={breakdown(stats.byCall, ['jev', 'llm', 'subagent'])}
            />
            <StatCard
              label="Components"
              value={stats.onDashboard}
              sub={stats.setAside > 0 ? `${stats.setAside} set aside` : 'on the dashboard'}
            />
            <StatCard label="AI cost" value={stats.cost > 0 ? formatCost(stats.cost) : '$0'} />
            {stats.time > 0 && <StatCard label="Time" value={duration(stats.time)} />}
          </SimpleGrid>
        </Stack>

        {steps.length > 0 && (
          <Stack gap="xs">
            <Title order={5}>The run at a glance</Title>
            <ConstructionChain steps={steps} onStep={ctx.onStep} onCall={ctx.onCall} />
            <ChainLegend />
          </Stack>
        )}

        {steps.length > 0 && <StepCards steps={steps} ctx={ctx} />}

        <ComponentGallery
          projectId={projectId}
          fiches={fiches}
          steps={steps}
          focus={focusFiche}
          ctx={ctx}
        />
      </Stack>
    </Card>
  );
};

export default ConstructionPanel;
