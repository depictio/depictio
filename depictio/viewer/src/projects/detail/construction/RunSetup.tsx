import React, { useMemo } from 'react';
import {
  Box,
  Group,
  Paper,
  RingProgress,
  SimpleGrid,
  Stack,
  Text,
  ThemeIcon,
  Title,
  Tooltip,
} from '@mantine/core';
import { Icon } from '@iconify/react';
import type { RunStepStatus, RunTrace } from 'depictio-react-core';

import { formatCost } from '../DecisionsPanel';
import { engineMeta } from './engines';
import {
  buildRunSetup,
  PROVIDER_OPENROUTER,
  PROVIDER_REFRACT,
  type ModelUse,
  type RunSetupInfo,
} from './setupModel';
import { cssColor, duration, IconPill, StatusBadge } from './shared';

const PROVIDER_COLORS: Record<string, string> = {
  [PROVIDER_OPENROUTER]: 'indigo',
  [PROVIDER_REFRACT]: 'cyan',
};

const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

// ---------------------------------------------------------------------------
// Line 1: what was run, where from, how the template was made
// ---------------------------------------------------------------------------

const MetaItem: React.FC<{
  icon: string;
  label: string;
  children: React.ReactNode;
  grow?: boolean;
  title?: string;
}> = ({ icon, label, children, grow, title }) => (
  <Group
    gap={6}
    wrap="nowrap"
    align="center"
    title={title}
    style={{ minWidth: 0, flex: grow ? '1 1 240px' : '0 1 auto' }}
  >
    <Icon icon={icon} width={18} aria-label={label} role="img" style={{ flex: '0 0 auto', opacity: 0.7 }} />
    {children}
  </Group>
);

const SourceLine: React.FC<{ setup: RunSetupInfo }> = ({ setup }) => (
  <Group gap="lg" align="center" style={{ rowGap: 6 }}>
    {setup.folder && (
      <MetaItem icon="mdi:folder-outline" label="Source folder" grow>
        <Tooltip label={setup.folder} multiline maw={420} openDelay={200}>
          <Text size="sm" ff="monospace" truncate="start" style={{ minWidth: 0 }}>
            {setup.folder}
          </Text>
        </Tooltip>
      </MetaItem>
    )}
    {setup.templateMode && (
      <MetaItem
        icon={setup.templateMode === 'composed' ? 'mdi:puzzle-outline' : 'mdi:file-document-outline'}
        label="Template"
        title={setup.templateNote}
      >
        <Text size="sm">
          {setup.templateMode === 'composed' ? 'Composed from the catalog' : 'Bundled template'}
          {setup.templateId && (
            <Text span size="xs" c="dimmed" ff="monospace">
              {' '}
              {setup.templateId}
            </Text>
          )}
        </Text>
      </MetaItem>
    )}
    {setup.date && (
      <MetaItem icon="mdi:calendar-outline" label="Run date">
        <Text size="sm">{setup.date}</Text>
      </MetaItem>
    )}
  </Group>
);

// ---------------------------------------------------------------------------
// Models: one tile per engine and model actually used
// ---------------------------------------------------------------------------

const Tile: React.FC<{
  engine: 'llm' | 'jev' | 'rule';
  kind: string;
  title: string;
  titleHint?: string;
  chip?: React.ReactNode;
  children?: React.ReactNode;
}> = ({ engine, kind, title, titleHint, chip, children }) => {
  const meta = engineMeta(engine);
  return (
    <Paper
      withBorder
      radius="md"
      p="sm"
      data-testid="model-tile"
      data-engine={engine}
      style={{ minWidth: 0, borderLeft: `4px solid ${cssColor(meta.color)}` }}
    >
      <Stack gap={8}>
        <Group gap="sm" wrap="nowrap" align="center">
          <ThemeIcon variant="light" color={meta.color} size={38} radius="md">
            <Icon icon={meta.icon} width={22} aria-hidden />
          </ThemeIcon>
          <Stack gap={0} style={{ flex: 1, minWidth: 0 }}>
            <Text size="xs" c="dimmed" fw={700} tt="uppercase">
              {kind}
            </Text>
            <Tooltip label={titleHint ?? title} disabled={!titleHint} openDelay={200}>
              <Text fw={700} truncate>
                {title}
              </Text>
            </Tooltip>
          </Stack>
        </Group>
        {chip}
        {children}
      </Stack>
    </Paper>
  );
};

const ProviderChip: React.FC<{ provider: string | null }> = ({ provider }) =>
  provider ? (
    <Box>
      <IconPill
        icon="mdi:server-network-outline"
        color={PROVIDER_COLORS[provider] ?? 'gray'}
        title={`Served by ${provider}`}
      >
        {provider}
      </IconPill>
    </Box>
  ) : null;

const StepsLine: React.FC<{ steps: string[] }> = ({ steps }) =>
  steps.length > 0 ? (
    <Text size="xs" c="dimmed">
      in {steps.join(', ')}
    </Text>
  ) : null;

const ModelTile: React.FC<{ use: ModelUse }> = ({ use }) => {
  const tokens =
    use.tokensIn > 0 || use.tokensOut > 0
      ? `${use.tokensIn.toLocaleString()} → ${use.tokensOut.toLocaleString()} tokens`
      : '';
  const facts = [
    use.calls > 0 ? plural(use.calls, 'call') : '',
    tokens,
    use.cost > 0 ? formatCost(use.cost) : '',
  ].filter(Boolean);
  const isJev = use.engine === 'jev';
  const pct = use.decisions > 0 ? Math.round((use.sure / use.decisions) * 100) : 0;
  return (
    <Tile
      engine={use.engine}
      kind={isJev ? 'Decision model' : 'Language model'}
      title={use.label}
      titleHint={use.model || undefined}
      chip={<ProviderChip provider={use.provider} />}
    >
      {facts.length > 0 && <Text size="xs">{facts.join(' · ')}</Text>}
      {isJev && use.decisions > 0 && (
        <Group gap="sm" wrap="nowrap" align="center">
          <RingProgress
            size={48}
            thickness={6}
            roundCaps
            sections={[{ value: pct, color: cssColor('violet') }]}
            label={
              <Text ta="center" size="10px" fw={700} lh={1}>
                {pct}%
              </Text>
            }
            aria-label={`${use.sure} of ${use.decisions} decisions sure`}
          />
          <Stack gap={0}>
            <Text size="sm" fw={600}>
              {use.sure}/{use.decisions} sure
            </Text>
            <Text size="xs" c="dimmed">
              {use.floor != null ? `confidence floor ${use.floor.toFixed(2)}` : 'decisions'}
            </Text>
          </Stack>
        </Group>
      )}
      <StepsLine steps={use.steps} />
    </Tile>
  );
};

// ---------------------------------------------------------------------------
// KPI row
// ---------------------------------------------------------------------------

const Kpi: React.FC<{ icon: string; label: string; value: React.ReactNode; sub?: string }> = ({
  icon,
  label,
  value,
  sub,
}) => (
  <Group
    gap={8}
    wrap="nowrap"
    align="center"
    data-testid="construction-stat"
    style={{ flex: '1 1 130px', minWidth: 0 }}
  >
    <ThemeIcon variant="light" color="gray" size={32} radius="md">
      <Icon icon={icon} width={18} aria-hidden />
    </ThemeIcon>
    <Stack gap={0} style={{ minWidth: 0 }}>
      <Text fz={20} fw={700} lh={1.1}>
        {value}
      </Text>
      <Text size="xs" c="dimmed" truncate title={sub ? `${label}, ${sub}` : label}>
        {label}
        {sub ? ` · ${sub}` : ''}
      </Text>
    </Stack>
  </Group>
);

/**
 * The header of the Construction tab: which pipeline was built, from where, how
 * the template came about, which models of which provider did the work, and the
 * run's numbers. Models come from the steps' `inputs.config` when the server
 * wrote it, else from the calls and decisions themselves.
 */
export const RunSetup: React.FC<{ trace: RunTrace; status: RunStepStatus | null }> = ({
  trace,
  status,
}) => {
  const setup = useMemo(() => buildRunSetup(trace), [trace]);
  const stats = useMemo(() => {
    const steps = trace.steps ?? [];
    const fiches = trace.fiches ?? [];
    const calls = steps.flatMap((s) => s.calls ?? []);
    return {
      steps: steps.length,
      calls: calls.length,
      decisions: steps.reduce((n, s) => n + (s.decisions?.length ?? 0), 0),
      cost: calls.reduce((sum, c) => sum + (c.cost_usd ?? 0), 0),
      time: steps.reduce((sum, s) => sum + (s.duration_ms ?? 0), 0),
      onDashboard: fiches.filter((f) => f.status !== 'dropped').length,
      setAside: fiches.filter((f) => f.status === 'dropped').length,
    };
  }, [trace]);

  const name = [setup.pipeline, setup.version].filter(Boolean).join(' ');
  const llm = setup.models.filter((m) => m.engine === 'llm');
  const jev = setup.models.filter((m) => m.engine === 'jev');

  return (
    <Paper withBorder radius="md" p="md" data-testid="run-setup" style={{ minWidth: 0 }}>
      <Stack gap="md">
        <Group gap="sm" align="center" wrap="nowrap">
          <ThemeIcon variant="light" color="blue" size={42} radius="md">
            <Icon icon="mdi:cog-play-outline" width={26} aria-hidden />
          </ThemeIcon>
          <Stack gap={0} style={{ flex: 1, minWidth: 0 }}>
            <Text size="xs" c="dimmed" fw={700} tt="uppercase">
              Run setup
            </Text>
            <Group gap="xs" align="center">
              <Title order={3} style={{ wordBreak: 'break-word' }}>
                {name || 'Construction'}
              </Title>
              {status && <StatusBadge status={status} />}
            </Group>
          </Stack>
        </Group>

        <SourceLine setup={setup} />

        <Stack gap={6}>
          <Text size="xs" c="dimmed" fw={700} tt="uppercase">
            Built with
          </Text>
          <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="sm" data-testid="model-tiles">
            {llm.map((m) => (
              <ModelTile key={`llm|${m.model}`} use={m} />
            ))}
            {jev.map((m) => (
              <ModelTile key={`jev|${m.model}`} use={m} />
            ))}
            <Tile
              engine="rule"
              kind="Rules"
              title={setup.ruleDecisions > 0 ? plural(setup.ruleDecisions, 'decision') : 'Deterministic'}
            >
              <Text size="xs" c="dimmed">
                {setup.jevOff && jev.length === 0
                  ? 'Jev was off for this run: rules and the language model decided.'
                  : 'Fixed logic, same answer every time.'}
              </Text>
            </Tile>
          </SimpleGrid>
          {llm.length === 0 && jev.length === 0 && (
            <Text size="xs" c="dimmed">
              No model was called in this run.
            </Text>
          )}
        </Stack>

        <Group gap="md" align="flex-start" style={{ rowGap: 12 }} data-testid="run-kpis">
          <Kpi icon="mdi:stairs" label="Steps" value={stats.steps} />
          <Kpi icon="mdi:robot" label="Agent calls" value={stats.calls} />
          <Kpi icon="mdi:source-branch" label="Decisions" value={stats.decisions} />
          <Kpi
            icon="mdi:view-dashboard-outline"
            label="Components"
            value={stats.onDashboard}
            sub={stats.setAside > 0 ? `${stats.setAside} set aside` : undefined}
          />
          <Kpi icon="mdi:currency-usd" label="AI cost" value={stats.cost > 0 ? formatCost(stats.cost) : '$0'} />
          {stats.time > 0 && <Kpi icon="mdi:timer-outline" label="Time" value={duration(stats.time)} />}
        </Group>
      </Stack>
    </Paper>
  );
};
