import React, { useMemo, useState } from 'react';
import { Group, Paper, Stack, Title } from '@mantine/core';
import { Route } from 'lucide-react';
import type { RunStepStatus, RunTrace, StepRecord } from 'depictio-react-core';

import { DecisionsPanel } from './DecisionsPanel';
import { PreviewStoreProvider, useStoreFor } from './construction/ComponentPreview';
import { ComponentModal } from './construction/ComponentModal';
import { RunSetup } from './construction/RunSetup';
import { RunStepper } from './construction/RunStepper';
import { TabGallery } from './construction/TabGallery';
import { Glyph, useConstructionScope } from './construction/shared';
import { buildTraceIndex } from './construction/traceModel';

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

/**
 * How the AI built this project: the run's setup (pipeline, template, the models
 * of each engine and their numbers), the run as one stepper (each agent call with
 * the components it made, drawn live at their dashboard size), then the dashboard
 * by tab. A click on a component opens its sheet. Read from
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
  const store = useStoreFor(projectId);
  const index = useMemo(() => buildTraceIndex(steps, fiches), [steps, fiches]);
  const [open, setOpen] = useState<string | null>(null);
  const scope = useConstructionScope();

  if (!trace) return <DecisionsPanel templateOrigin={templateOrigin} />;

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
          <RunSetup trace={trace} status={traceStatus(steps)} />

          {steps.length > 0 && (
            <Stack gap="md" data-testid="construction-steps">
              <Group gap="sm" align="center">
                <span className="cn-chip" data-tone="paper" style={{ width: 32, height: 32 }}>
                  <Glyph icon={Route} size={18} />
                </span>
                <Title order={5}>Step by step</Title>
              </Group>
              <RunStepper index={index} onOpen={setOpen} />
            </Stack>
          )}

          <TabGallery index={index} onOpen={setOpen} />
        </Stack>
      </Paper>
      <ComponentModal index={index} tag={open} onClose={() => setOpen(null)} />
    </PreviewStoreProvider>
  );
};

export default ConstructionPanel;
