import React, { useMemo, useState } from 'react';
import { Box, Group, Paper, Stack, Text, Title } from '@mantine/core';
import { Cog, CircleDollarSign, LayoutDashboard, ListOrdered, Timer } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import type { RunStepStatus, RunTrace, StepRecord } from 'depictio-react-core';

import { DecisionsPanel, formatCost } from './DecisionsPanel';
import {
  PreviewStoreProvider,
  useRecoverableTags,
  useStoreFor,
} from './construction/ComponentPreview';
import { ComponentModal } from './construction/ComponentModal';
import { engineMeta } from './construction/engines';
import { FigureFilterProvider } from './construction/FigureFilter';
import { HowItWorks } from './construction/HowItWorks';
import { RunSetup } from './construction/RunSetup';
import { RunStepper } from './construction/RunStepper';
import { buildRunSetup } from './construction/setupModel';
import {
  duration,
  Disclosure,
  Glyph,
  IconPill,
  StatusBadge,
  useConstructionScope,
} from './construction/shared';
import { TabExplorer } from './construction/TabExplorer';
import { buildTraceIndex, howCounts, runNumbers, tabStories } from './construction/traceModel';

function readTrace(templateOrigin: unknown): RunTrace | null {
  if (!templateOrigin || typeof templateOrigin !== 'object') return null;
  const t = (templateOrigin as { run_trace?: unknown }).run_trace;
  if (!t || typeof t !== 'object') return null;
  const trace = t as RunTrace;
  return (trace.steps?.length ?? 0) > 0 || (trace.fiches?.length ?? 0) > 0 ? trace : null;
}

function traceStatus(steps: StepRecord[]): RunStepStatus | null {
  if (steps.length === 0) return null;
  const states = new Set(steps.map((s) => s.status ?? 'ok'));
  if (states.has('fail')) return 'fail';
  return states.has('warn') ? 'warn' : 'ok';
}

const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

const Fact: React.FC<{ icon: LucideIcon; children: React.ReactNode }> = ({ icon, children }) => (
  <Group gap={6} wrap="nowrap" align="center">
    <Glyph icon={icon} size={16} className="cn-muted-icon" />
    <Text size="sm">{children}</Text>
  </Group>
);

/**
 * The run in one glance: what was built, the models that built it and the
 * numbers a newcomer asks for first. The full setup sits in the technical detail.
 */
const RunSummary: React.FC<{
  trace: RunTrace;
  status: RunStepStatus | null;
  tabs: number;
}> = ({ trace, status, tabs }) => {
  const setup = useMemo(() => buildRunSetup(trace), [trace]);
  const numbers = useMemo(() => runNumbers(trace.steps ?? []), [trace]);
  const name = [setup.pipeline, setup.version].filter(Boolean).join(' ');
  return (
    <Stack gap="xs" data-testid="run-summary">
      <Group gap="sm" align="center" wrap="nowrap">
        <span className="cn-chip" data-tone="accent" style={{ width: 40, height: 40 }}>
          <Glyph icon={Cog} size={20} />
        </span>
        <Stack gap={0} style={{ flex: 1, minWidth: 0 }}>
          <Text size="xs" c="dimmed" fw={700} tt="uppercase">
            Construction run
          </Text>
          <Group gap="xs" align="center">
            <Title order={3} style={{ wordBreak: 'break-word' }}>
              {name || 'Construction'}
            </Title>
            {status && <StatusBadge status={status} />}
          </Group>
        </Stack>
      </Group>
      {setup.templateMode && (
        <Text size="sm" c="dimmed">
          {setup.templateMode === 'composed'
            ? 'Composed from the catalog, then completed by AI models.'
            : 'Started from a bundled template, then completed by AI models.'}
        </Text>
      )}
      <Group gap="lg" style={{ rowGap: 6 }} data-testid="run-facts">
        <Fact icon={LayoutDashboard}>{plural(tabs, 'tab')}</Fact>
        {numbers.cost > 0 && <Fact icon={CircleDollarSign}>{formatCost(numbers.cost)}</Fact>}
        {numbers.timeMs > 0 && <Fact icon={Timer}>{duration(numbers.timeMs)}</Fact>}
      </Group>
      {setup.models.length > 0 && (
        <Group gap={6} style={{ rowGap: 6 }} data-testid="run-models">
          <Text size="xs" c="dimmed" fw={700} tt="uppercase">
            Built with
          </Text>
          {setup.models.map((m) => (
            <IconPill
              key={`${m.engine}|${m.model}`}
              icon={engineMeta(m.engine).icon}
              color="accent"
              title={m.model || undefined}
            >
              {m.label}
              {m.engine === 'jev' ? ' · decision model' : ' · language model'}
            </IconPill>
          ))}
        </Group>
      )}
    </Stack>
  );
};

/**
 * How the AI built this project: the build in four steps, a legend, then the
 * dashboard mirrored (a rail of tabs, the selected tab's figures by section
 * with where they came from and who put them there, a side panel with the
 * figure's story and Jev's arbitration, what was set aside). The full sheet of
 * a figure opens in a modal from the side panel. The run itself (setup, steps, agent calls) is folded under
 * "Technical detail". Read from `template_origin.run_trace`; a project whose
 * run left no trace falls back to the flat decision list.
 */
export const ConstructionPanel: React.FC<{ templateOrigin: unknown; projectId?: string }> = ({
  templateOrigin,
  projectId,
}) => {
  const trace = useMemo(() => readTrace(templateOrigin), [templateOrigin]);
  const steps = useMemo(() => trace?.steps ?? [], [trace]);
  const fiches = useMemo(() => trace?.fiches ?? [], [trace]);
  const store = useStoreFor(projectId);
  const index = useMemo(() => buildTraceIndex(steps, fiches), [steps, fiches]);
  const tabNames = useMemo(() => [...new Set(fiches.map((f) => f.tab))], [fiches]);
  const recoverable = useRecoverableTags(store, tabNames);
  const stories = useMemo(() => tabStories(index, recoverable), [index, recoverable]);
  const counts = useMemo(() => howCounts(stories, runNumbers(steps)), [stories, steps]);
  const [open, setOpen] = useState<string | null>(null);
  const scope = useConstructionScope();

  if (!trace) return <DecisionsPanel templateOrigin={templateOrigin} />;

  const calls = steps.reduce((n, s) => n + (s.calls?.length ?? 0), 0);

  return (
    <PreviewStoreProvider value={store}>
      {/* A Paper, not a Card: a Card clips its overflow, which would stop the step index sticking. */}
      <Paper
        radius="md"
        p="lg"
        className={`${scope.className} cn-card`}
        data-testid="construction-panel"
        style={{ minWidth: 0, ...scope.style }}
      >
        <Stack gap="xl">
          <RunSummary trace={trace} status={traceStatus(steps)} tabs={stories.length} />

          <FigureFilterProvider>
            <HowItWorks counts={counts} />
            {stories.length > 0 && (
              <TabExplorer stories={stories} index={index} onOpen={setOpen} modalOpen={open !== null} />
            )}
          </FigureFilterProvider>

          <Box data-testid="construction-technical">
            <Disclosure title={`Technical detail (${plural(steps.length, 'step')}, ${plural(calls, 'agent call')})`}>
              <Stack gap="xl" pt="sm">
                <RunSetup trace={trace} status={traceStatus(steps)} />
                {steps.length > 0 && (
                  <Stack gap="md" data-testid="construction-steps">
                    <Group gap={8} wrap="nowrap" align="center">
                      <Glyph icon={ListOrdered} size={16} className="cn-muted-icon" />
                      <Title order={5}>Step by step</Title>
                    </Group>
                    <RunStepper index={index} onOpen={setOpen} />
                  </Stack>
                )}
              </Stack>
            </Disclosure>
          </Box>
        </Stack>
      </Paper>
      <ComponentModal index={index} tag={open} onClose={() => setOpen(null)} />
    </PreviewStoreProvider>
  );
};

export default ConstructionPanel;
