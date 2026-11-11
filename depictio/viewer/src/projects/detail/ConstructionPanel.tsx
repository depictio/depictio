import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Anchor,
  Badge,
  Box,
  Button,
  Card,
  Code,
  Collapse,
  Group,
  SimpleGrid,
  Stack,
  Table,
  Text,
  Title,
  UnstyledButton,
} from '@mantine/core';
import type {
  AgentCall,
  AgentKind,
  ComponentFiche,
  RunStepStatus,
  RunTrace,
  StepRecord,
  TraceArtefact,
} from 'depictio-react-core';

import { DecisionsPanel, DecisionsTable, formatCost } from './DecisionsPanel';
import { ChecksList, FicheStatusBadge, FicheView } from './FicheView';

// ---------------------------------------------------------------------------
// Look-up tables. Colours are Mantine CSS variables, so the chain follows the
// theme in light and dark.
// ---------------------------------------------------------------------------

const STEP_NAMES: Record<string, string> = {
  detect: 'Detect',
  template: 'Template',
  capture: 'Capture',
  skeleton: 'Skeleton',
  figures: 'Figures',
  render_check: 'Render check',
  fill: 'Fill',
  ingest: 'Ingest',
  live_check: 'Live check',
};

const stepName = (step: string): string => STEP_NAMES[step] ?? step.replace(/_/g, ' ');

const STATUS_COLORS: Record<RunStepStatus, string> = {
  ok: 'green',
  warn: 'orange',
  fail: 'red',
  skipped: 'gray',
};

const STATUS_LABELS: Record<RunStepStatus, string> = {
  ok: 'OK',
  warn: 'Warning',
  fail: 'Failed',
  skipped: 'Skipped',
};

const AGENT_COLORS: Record<AgentKind, string> = {
  jev: 'violet',
  llm: 'blue',
  subagent: 'cyan',
};

const AGENT_LABELS: Record<AgentKind, string> = {
  jev: 'Jev decision',
  llm: 'LLM call',
  subagent: 'Subagent',
};

const cssColor = (name: string): string => `var(--mantine-color-${name}-6)`;
const statusVar = (s: RunStepStatus | undefined): string => cssColor(STATUS_COLORS[s ?? 'ok'] ?? 'gray');

const kept = (c: AgentCall): boolean => (c.outcome ?? 'kept') === 'kept' || c.outcome === 'partly_kept';

const OUTCOME_LABELS: Record<string, string> = {
  kept: 'Kept',
  partly_kept: 'Partly kept',
  rejected: 'Rejected',
  failed: 'Failed',
  unsure: 'Unsure',
};

const outcomeColor = (c: AgentCall): string =>
  kept(c) ? 'teal' : c.outcome === 'unsure' ? 'orange' : 'red';

const seconds = (ms?: number | null): string => (ms == null ? '' : `${(ms / 1000).toFixed(1)} s`);

const asText = (v: unknown): string => (typeof v === 'string' ? v : JSON.stringify(v, null, 2));

// ---------------------------------------------------------------------------
// The chain, drawn by hand: step nodes in a row, agent calls hung below.
// ---------------------------------------------------------------------------

const SW = 150;
const SH = 60;
const GAP = 34;
const CH = 26;
const CALL_GAP = 6;
const MAX_CALLS = 8;
const PAD = 6;

type Selection =
  | { kind: 'step'; step: number }
  | { kind: 'call'; step: number; call: number };

const sameSelection = (a: Selection | null, b: Selection): boolean =>
  !!a &&
  a.kind === b.kind &&
  a.step === b.step &&
  (a.kind === 'step' || (b.kind === 'call' && a.call === b.call));

interface ChainProps {
  steps: StepRecord[];
  selected: Selection | null;
  onSelect: (s: Selection) => void;
}

const Chain: React.FC<ChainProps> = ({ steps, selected, onSelect }) => {
  const [hover, setHover] = useState<string | null>(null);
  const most = Math.min(MAX_CALLS, Math.max(0, ...steps.map((s) => (s.calls ?? []).length)));
  const anyExtra = steps.some((s) => (s.calls ?? []).length > MAX_CALLS);
  const width = steps.length * (SW + GAP) + PAD * 2;
  const height = SH + 30 + most * (CH + CALL_GAP) + (anyExtra ? 24 : 0) + PAD * 2;
  const activate = (fn: () => void) => (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      fn();
    }
  };
  const markerId = 'construction-arrow';

  return (
    <Box style={{ overflowX: 'auto', paddingBottom: 4 }} data-testid="construction-chain">
      <svg
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        role="group"
        aria-label="Steps of the automatic run"
        style={{ display: 'block' }}
      >
        <defs>
          <marker
            id={markerId}
            viewBox="0 0 10 10"
            refX={9}
            refY={5}
            markerWidth={7}
            markerHeight={7}
            orient="auto"
          >
            <path d="M0,0 L10,5 L0,10 z" style={{ fill: 'var(--mantine-color-dimmed)' }} />
          </marker>
        </defs>
        {steps.map((s, i) => {
          const x = PAD + i * (SW + GAP);
          const y = PAD;
          const calls = s.calls ?? [];
          const checks = s.checks ?? [];
          const failed = checks.filter((c) => !c.passed).length;
          const stepSel: Selection = { kind: 'step', step: i };
          const isSel = sameSelection(selected, stepSel);
          const key = `s${i}`;
          const sub = [
            checks.length ? `${checks.length - failed}/${checks.length} checks` : '',
            (s.decisions ?? []).length ? `${s.decisions!.length} dec.` : '',
          ]
            .filter(Boolean)
            .join(' · ');
          return (
            <g key={key}>
              {i > 0 && (
                <line
                  x1={x - GAP + 2}
                  y1={y + SH / 2}
                  x2={x - 3}
                  y2={y + SH / 2}
                  strokeWidth={1.5}
                  markerEnd={`url(#${markerId})`}
                  style={{ stroke: 'var(--mantine-color-dimmed)' }}
                />
              )}
              <g
                role="button"
                tabIndex={0}
                aria-label={`${stepName(s.step)}, ${STATUS_LABELS[s.status ?? 'ok']}`}
                aria-pressed={isSel}
                data-testid={`construction-step-${s.step}`}
                style={{ cursor: 'pointer', outline: 'none' }}
                onClick={() => onSelect(stepSel)}
                onKeyDown={activate(() => onSelect(stepSel))}
                onMouseEnter={() => setHover(key)}
                onMouseLeave={() => setHover(null)}
                onFocus={() => setHover(key)}
                onBlur={() => setHover(null)}
              >
                <rect
                  x={x}
                  y={y}
                  width={SW}
                  height={SH}
                  rx={9}
                  strokeWidth={isSel || hover === key ? 2.5 : 1.5}
                  style={{ fill: 'var(--mantine-color-body)', stroke: statusVar(s.status) }}
                />
                <rect
                  x={x}
                  y={y}
                  width={6}
                  height={SH}
                  rx={3}
                  style={{ fill: statusVar(s.status) }}
                />
                <text
                  x={x + 14}
                  y={y + 24}
                  fontSize={13}
                  fontWeight={600}
                  style={{ fill: 'var(--mantine-color-text)' }}
                >
                  {stepName(s.step)}
                </text>
                <text
                  x={x + 14}
                  y={y + 44}
                  fontSize={11}
                  style={{ fill: 'var(--mantine-color-dimmed)' }}
                >
                  {sub}
                </text>
              </g>
              {calls.slice(0, MAX_CALLS).map((c, j) => {
                const cy = y + SH + 22 + j * (CH + CALL_GAP);
                const cx = x + 16;
                const callSel: Selection = { kind: 'call', step: i, call: j };
                const isCallSel = sameSelection(selected, callSel);
                const ckey = `c${i}:${j}`;
                const label = `${c.agent} · ${shortRole(c.role)}`;
                return (
                  <g key={ckey}>
                    <path
                      d={`M${x + 8},${y + SH} V${cy + CH / 2} H${cx}`}
                      fill="none"
                      strokeWidth={1.2}
                      style={{ stroke: 'var(--mantine-color-default-border)' }}
                    />
                    <g
                      role="button"
                      tabIndex={0}
                      aria-label={`${AGENT_LABELS[c.agent] ?? c.agent}: ${c.role}, ${
                        OUTCOME_LABELS[c.outcome ?? 'kept'] ?? c.outcome
                      }`}
                      aria-pressed={isCallSel}
                      data-testid={`construction-call-${i}-${j}`}
                      style={{ cursor: 'pointer', outline: 'none' }}
                      onClick={() => onSelect(callSel)}
                      onKeyDown={activate(() => onSelect(callSel))}
                      onMouseEnter={() => setHover(ckey)}
                      onMouseLeave={() => setHover(null)}
                      onFocus={() => setHover(ckey)}
                      onBlur={() => setHover(null)}
                    >
                      <title>{label}</title>
                      <rect
                        x={cx}
                        y={cy}
                        width={SW - 16}
                        height={CH}
                        rx={6}
                        strokeWidth={isCallSel || hover === ckey ? 2.2 : 1.2}
                        strokeDasharray={kept(c) ? undefined : '4 3'}
                        style={{
                          fill: 'var(--mantine-color-body)',
                          stroke: cssColor(AGENT_COLORS[c.agent] ?? 'gray'),
                        }}
                      />
                      <circle
                        cx={cx + 10}
                        cy={cy + CH / 2}
                        r={4}
                        style={{ fill: cssColor(outcomeColor(c)) }}
                      />
                      <text
                        x={cx + 20}
                        y={cy + 17}
                        fontSize={11}
                        style={{ fill: 'var(--mantine-color-dimmed)' }}
                      >
                        {label.length > 22 ? `${label.slice(0, 21)}…` : label}
                      </text>
                    </g>
                  </g>
                );
              })}
              {calls.length > MAX_CALLS && (
                <text
                  x={x + 18}
                  y={y + SH + 22 + MAX_CALLS * (CH + CALL_GAP) + 14}
                  fontSize={11}
                  style={{ fill: 'var(--mantine-color-dimmed)', cursor: 'pointer' }}
                  onClick={() => onSelect(stepSel)}
                >
                  {`+${calls.length - MAX_CALLS} more calls`}
                </text>
              )}
            </g>
          );
        })}
      </svg>
    </Box>
  );
};

// ---------------------------------------------------------------------------
// Details
// ---------------------------------------------------------------------------

/** A collapsible block; closed by default unless `defaultOpen`. */
const Disclosure: React.FC<{
  title: string;
  defaultOpen?: boolean;
  children: React.ReactNode;
}> = ({ title, defaultOpen = false, children }) => {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <Stack gap={4}>
      <UnstyledButton onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <Text size="sm" fw={600} c="blue">
          {open ? '▾' : '▸'} {title}
        </Text>
      </UnstyledButton>
      <Collapse in={open}>{children}</Collapse>
    </Stack>
  );
};

const KeyValues: React.FC<{ data?: Record<string, unknown> }> = ({ data }) => {
  const rows = Object.entries(data ?? {});
  if (rows.length === 0)
    return (
      <Text size="sm" c="dimmed">
        none
      </Text>
    );
  return (
    <Box style={{ display: 'grid', gridTemplateColumns: 'max-content minmax(0, 1fr)', gap: '4px 12px' }}>
      {rows.map(([k, v]) => (
        <React.Fragment key={k}>
          <Text size="xs" c="dimmed" fw={600} pt={2}>
            {k}
          </Text>
          {v !== null && typeof v === 'object' ? (
            <Code block style={{ maxHeight: 220, overflow: 'auto' }}>
              {asText(v)}
            </Code>
          ) : (
            <Text size="sm" style={{ wordBreak: 'break-word' }}>
              {String(v)}
            </Text>
          )}
        </React.Fragment>
      ))}
    </Box>
  );
};

const KV: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
  <>
    <Text size="xs" c="dimmed" fw={600} pt={2}>
      {label}
    </Text>
    <Box style={{ minWidth: 0, wordBreak: 'break-word' }}>{children}</Box>
  </>
);

const StatusBadge: React.FC<{ status?: RunStepStatus }> = ({ status = 'ok' }) => (
  <Badge variant="light" size="sm" color={STATUS_COLORS[status] ?? 'gray'}>
    {STATUS_LABELS[status] ?? status}
  </Badge>
);

interface TraceContext {
  fiches: ComponentFiche[];
  onFiche: (tag: string) => void;
  onCall: (step: number, call: number) => void;
  onStep: (step: number) => void;
}

/** A subject or slot id that is a fiche's tag becomes a link to that fiche. */
const FicheLink: React.FC<{ id: string; ctx: TraceContext }> = ({ id, ctx }) =>
  ctx.fiches.some((f) => f.tag === id) ? (
    <Anchor component="button" type="button" size="sm" onClick={() => ctx.onFiche(id)}>
      {id}
    </Anchor>
  ) : (
    <>{id}</>
  );

const DiffArtefact: React.FC<{ artefact: TraceArtefact; ctx: TraceContext }> = ({
  artefact: a,
  ctx,
}) => (
  <Stack gap={4}>
    <Text size="sm" fw={600}>
      <FicheLink id={a.subject} ctx={ctx} />
    </Text>
    <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="xs">
      <Code
        block
        style={{
          maxHeight: 220,
          overflow: 'auto',
          borderLeft: '3px solid var(--mantine-color-red-6)',
        }}
      >
        {asText(a.before)}
      </Code>
      <Code
        block
        style={{
          maxHeight: 220,
          overflow: 'auto',
          borderLeft: '3px solid var(--mantine-color-green-6)',
        }}
      >
        {asText(a.after)}
      </Code>
    </SimpleGrid>
  </Stack>
);

const StepDetail: React.FC<{ step: StepRecord; index: number; ctx: TraceContext }> = ({
  step: s,
  index,
  ctx,
}) => {
  const calls = s.calls ?? [];
  const decisions = s.decisions ?? [];
  const diffs = (s.artefacts ?? []).filter((a) => a.kind === 'diff');
  return (
    <Stack gap="sm" data-testid="construction-step-detail">
      <Group gap="xs">
        <Title order={5}>{stepName(s.step)}</Title>
        <StatusBadge status={s.status} />
        {s.duration_ms != null && (
          <Text size="xs" c="dimmed">
            {seconds(s.duration_ms)}
          </Text>
        )}
      </Group>
      {s.summary && <Text size="sm">{s.summary}</Text>}
      <ChecksList checks={s.checks} />
      <Disclosure title="Inputs and outputs">
        <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="md">
          <Stack gap={4}>
            <Text size="xs" c="dimmed" tt="uppercase" fw={700}>
              In
            </Text>
            <KeyValues data={s.inputs} />
          </Stack>
          <Stack gap={4}>
            <Text size="xs" c="dimmed" tt="uppercase" fw={700}>
              Out
            </Text>
            <KeyValues data={s.outputs} />
          </Stack>
        </SimpleGrid>
      </Disclosure>
      {calls.length > 0 && (
        <Disclosure title={`${calls.length} agent call${calls.length === 1 ? '' : 's'}`} defaultOpen>
          <Table.ScrollContainer minWidth={520}>
            <Table verticalSpacing="xs" highlightOnHover>
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>Agent</Table.Th>
                  <Table.Th>For</Table.Th>
                  <Table.Th>Outcome</Table.Th>
                  <Table.Th>Wrote</Table.Th>
                  <Table.Th>Conf.</Table.Th>
                  <Table.Th>Cost</Table.Th>
                  <Table.Th>Time</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {calls.map((c, j) => (
                  <Table.Tr key={j}>
                    <Table.Td>
                      <Anchor component="button" type="button" size="sm" onClick={() => ctx.onCall(index, j)}>
                        {c.agent}
                      </Anchor>
                    </Table.Td>
                    <Table.Td>
                      <Text size="sm">{c.role}</Text>
                    </Table.Td>
                    <Table.Td>
                      <Text size="sm" c={outcomeColor(c)}>
                        {OUTCOME_LABELS[c.outcome ?? 'kept'] ?? c.outcome}
                        {(c.attempt ?? 1) > 1 ? ` (try ${c.attempt})` : ''}
                      </Text>
                    </Table.Td>
                    <Table.Td>{(c.filled ?? []).length}</Table.Td>
                    <Table.Td>{c.confidence != null ? c.confidence.toFixed(2) : ''}</Table.Td>
                    <Table.Td>{c.cost_usd ? formatCost(c.cost_usd) : ''}</Table.Td>
                    <Table.Td>{seconds(c.duration_ms)}</Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
        </Disclosure>
      )}
      {diffs.length > 0 && (
        <Disclosure title={`${diffs.length} value${diffs.length === 1 ? '' : 's'} changed (skeleton to AI)`}>
          <Stack gap="sm">
            {diffs.map((a, i) => (
              <DiffArtefact key={`${a.subject}-${i}`} artefact={a} ctx={ctx} />
            ))}
          </Stack>
        </Disclosure>
      )}
      {decisions.length > 0 && (
        <Disclosure
          title={`${decisions.length} decision${decisions.length === 1 ? '' : 's'}`}
          defaultOpen={decisions.length <= 12}
        >
          <DecisionsTable rows={decisions} />
        </Disclosure>
      )}
    </Stack>
  );
};

const CallDetail: React.FC<{
  step: StepRecord;
  stepIndex: number;
  call: AgentCall;
  ctx: TraceContext;
}> = ({ step, stepIndex, call: c, ctx }) => (
  <Stack gap="sm" data-testid="construction-call-detail">
    <Group gap="xs">
      <Title order={5}>
        {AGENT_LABELS[c.agent] ?? c.agent}: {c.role}
      </Title>
      <Badge variant="light" size="sm" color={outcomeColor(c)}>
        {OUTCOME_LABELS[c.outcome ?? 'kept'] ?? c.outcome}
      </Badge>
    </Group>
    <Box style={{ display: 'grid', gridTemplateColumns: 'max-content minmax(0, 1fr)', gap: '4px 16px' }}>
      <KV label="Step">
        <Anchor component="button" type="button" size="sm" onClick={() => ctx.onStep(stepIndex)}>
          {stepName(step.step)}
        </Anchor>
      </KV>
      {c.model && (
        <KV label="Model">
          <Text size="sm">{c.model}</Text>
        </KV>
      )}
      {c.reason && (
        <KV label="Why">
          <Text size="sm">{c.reason}</Text>
        </KV>
      )}
      {c.confidence != null && (
        <KV label="Confidence">
          <Text size="sm">{c.confidence.toFixed(2)}</Text>
        </KV>
      )}
      <KV label="Attempt">
        <Text size="sm">{c.attempt ?? 1}</Text>
      </KV>
      {c.tokens_in != null && (
        <KV label="Tokens">
          <Text size="sm">
            {c.tokens_in} in, {c.tokens_out ?? 0} out
          </Text>
        </KV>
      )}
      {!!c.cost_usd && (
        <KV label="Cost">
          <Text size="sm">{formatCost(c.cost_usd)}</Text>
        </KV>
      )}
      {c.duration_ms != null && (
        <KV label="Time">
          <Text size="sm">{seconds(c.duration_ms)}</Text>
        </KV>
      )}
      <KV label="Wrote">
        {(c.filled ?? []).length > 0 ? (
          <Group gap={8}>
            {c.filled!.map((id) => (
              <Text key={id} size="sm">
                <FicheLink id={id} ctx={ctx} />
              </Text>
            ))}
          </Group>
        ) : (
          <Text size="sm" c="dimmed">
            nothing
          </Text>
        )}
      </KV>
    </Box>
    <Disclosure title="Prompt">
      <Code block style={{ maxHeight: 360, overflow: 'auto' }}>
        {c.prompt || 'no prompt'}
      </Code>
    </Disclosure>
    <Disclosure title="Answer" defaultOpen>
      <Code block style={{ maxHeight: 360, overflow: 'auto' }}>
        {c.response || 'no answer'}
      </Code>
    </Disclosure>
  </Stack>
);

// ---------------------------------------------------------------------------
// Fiches, by tab
// ---------------------------------------------------------------------------

const FICHE_ORDER: Record<string, number> = {
  lead: 0,
  kept: 1,
  folded: 2,
  card: 3,
  table: 4,
  text: 5,
  dropped: 6,
};

const FicheSection: React.FC<{
  fiches: ComponentFiche[];
  steps: StepRecord[];
  focus: { tag: string; n: number } | null;
  ctx: TraceContext;
}> = ({ fiches, steps, focus, ctx }) => {
  const tabs = useMemo(() => [...new Set(fiches.map((f) => f.tab))], [fiches]);
  const [tab, setTab] = useState<string | null>(
    () =>
      tabs.find((t) => fiches.some((f) => f.tab === t && f.status === 'lead')) ?? tabs[0] ?? null,
  );
  const [picked, setPicked] = useState<string | null>(null);
  const detailRef = useRef<HTMLDivElement | null>(null);

  // A link from a step or a call asks for one fiche: switch to its tab and open it.
  useEffect(() => {
    if (!focus) return;
    const f = fiches.find((x) => x.tag === focus.tag);
    if (!f) return;
    setTab(f.tab);
    setPicked(f.tag);
    detailRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
  }, [focus, fiches]);

  const rows = useMemo(
    () =>
      fiches
        .filter((f) => f.tab === tab)
        .sort((a, b) => (FICHE_ORDER[a.status ?? 'kept'] ?? 9) - (FICHE_ORDER[b.status ?? 'kept'] ?? 9)),
    [fiches, tab],
  );
  const current = fiches.find((f) => f.tag === picked) ?? null;

  const writers = useMemo(() => {
    if (!current) return [];
    const out: { step: number; call: number; call_: AgentCall }[] = [];
    steps.forEach((s, i) =>
      (s.calls ?? []).forEach((c, j) => {
        if ((c.filled ?? []).includes(current.tag)) out.push({ step: i, call: j, call_: c });
      }),
    );
    return out;
  }, [current, steps]);

  if (fiches.length === 0) return null;
  return (
    <Stack gap="sm" data-testid="construction-fiches">
      <Group gap="xs">
        <Title order={5}>Component fiches</Title>
        <Badge variant="default" size="xs" circle>
          {fiches.length}
        </Badge>
      </Group>
      <Group gap={6}>
        {tabs.map((t) => (
          <Button
            key={t}
            size="compact-sm"
            radius="xl"
            variant={t === tab ? 'light' : 'default'}
            onClick={() => setTab(t)}
          >
            {t}
          </Button>
        ))}
      </Group>
      <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="xs">
        {rows.map((f) => (
          <UnstyledButton
            key={f.tag}
            onClick={() => setPicked(f.tag)}
            data-testid="fiche-card"
            aria-pressed={f.tag === picked}
            p="xs"
            style={{
              border: `1px solid ${
                f.tag === picked ? 'var(--mantine-color-blue-6)' : 'var(--mantine-color-default-border)'
              }`,
              borderRadius: 'var(--mantine-radius-md)',
              minWidth: 0,
            }}
          >
            <Group gap={6} wrap="nowrap">
              <FicheStatusBadge status={f.status} />
              {f.section && (
                <Text size="xs" c="dimmed" truncate>
                  {f.section}
                </Text>
              )}
            </Group>
            <Text size="sm" fw={600} mt={4} style={{ wordBreak: 'break-word' }}>
              {f.title || f.tag}
            </Text>
            <Text size="xs" c="dimmed" truncate>
              {[f.component_type, f.kind, f.tool].filter(Boolean).join(' · ')}
            </Text>
          </UnstyledButton>
        ))}
      </SimpleGrid>
      <div ref={detailRef}>
        {current && (
          <Card withBorder radius="md" padding="md">
            <FicheView
              fiche={current}
              writtenBy={
                writers.length > 0 ? (
                  <Stack gap={2}>
                    {writers.map((w) => (
                      <Anchor
                        key={`${w.step}:${w.call}`}
                        component="button"
                        type="button"
                        size="sm"
                        ta="left"
                        onClick={() => ctx.onCall(w.step, w.call)}
                      >
                        {w.call_.agent} · {w.call_.role}
                      </Anchor>
                    ))}
                  </Stack>
                ) : undefined
              }
            />
          </Card>
        )}
      </div>
    </Stack>
  );
};

// ---------------------------------------------------------------------------
// The panel
// ---------------------------------------------------------------------------


/** A call's role, short enough for its node: "measure of overview.key_figures.1" -> "key fig. 1". */
function shortRole(role: string): string {
  return role
    .replace(/^measure of /, '')
    .replace(/^overview\./, '')
    .replace(/key_figures?\.(\d+)/, 'key fig. $1')
    .replace(/^texts of /, 'texts: ');
}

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

/**
 * How the AI built this project, step by step: the run's chain of steps with
 * the agent calls (Jev, LLM) hung under each, the detail of a picked step or
 * call (checks, inputs and outputs, before/after, decisions, prompt and
 * answer), then the fiche of every tile by tab. Read from
 * `template_origin.run_trace`; a project whose run left no trace falls back to
 * the flat decision list.
 */
export const ConstructionPanel: React.FC<{ templateOrigin: unknown }> = ({ templateOrigin }) => {
  const trace = useMemo(() => readTrace(templateOrigin), [templateOrigin]);
  const steps = useMemo(() => trace?.steps ?? [], [trace]);
  const fiches = useMemo(() => trace?.fiches ?? [], [trace]);

  const firstOpen = useMemo<Selection | null>(() => {
    if (steps.length === 0) return null;
    const i = steps.findIndex((s) => (s.status ?? 'ok') !== 'ok');
    return { kind: 'step', step: i >= 0 ? i : 0 };
  }, [steps]);
  const [selected, setSelected] = useState<Selection | null>(firstOpen);
  // `n` makes asking for the same fiche twice a new request, so it scrolls again.
  const [focusFiche, setFocusFiche] = useState<{ tag: string; n: number } | null>(null);
  const focusCount = useRef(0);

  useEffect(() => setSelected(firstOpen), [firstOpen]);

  const ctx = useMemo<TraceContext>(
    () => ({
      fiches,
      onFiche: (tag) => {
        focusCount.current += 1;
        setFocusFiche({ tag, n: focusCount.current });
      },
      onCall: (step, call) => setSelected({ kind: 'call', step, call }),
      onStep: (step) => setSelected({ kind: 'step', step }),
    }),
    [fiches],
  );
  const onSelect = useCallback((s: Selection) => setSelected(s), []);

  if (!trace) return <DecisionsPanel templateOrigin={templateOrigin} />;

  const calls = steps.flatMap((s) => s.calls ?? []);
  const cost = calls.reduce((sum, c) => sum + (c.cost_usd ?? 0), 0);
  const status = traceStatus(steps);
  const run = trace.run ?? {};
  const name = [run.pipeline, run.version].filter(Boolean).join(' ') || String(run.folder ?? '');
  const selectedStep = selected ? steps[selected.step] : undefined;
  const selectedCall =
    selected?.kind === 'call' ? selectedStep?.calls?.[selected.call] : undefined;

  return (
    <Card withBorder radius="md" padding="lg" data-testid="construction-panel">
      <Stack gap="lg">
        <Stack gap={4}>
          <Group gap="xs" align="center">
            <Title order={4}>Construction</Title>
            {steps.length > 0 && <StatusBadge status={status} />}
          </Group>
          <Group gap="xs">
            {name && (
              <Text size="sm" fw={500}>
                {name}
              </Text>
            )}
            <Text size="sm" c="dimmed">
              {steps.length} step{steps.length === 1 ? '' : 's'} {'·'} {calls.length} agent call
              {calls.length === 1 ? '' : 's'} {'·'} {fiches.length} fiche
              {fiches.length === 1 ? '' : 's'}
              {cost > 0 ? ` · ${formatCost(cost)}` : ''}
            </Text>
          </Group>
          {typeof run.folder === 'string' && run.folder && (
            <Text size="xs" c="dimmed" style={{ wordBreak: 'break-all' }}>
              {run.folder}
            </Text>
          )}
        </Stack>

        {steps.length > 0 && (
          <Stack gap="xs">
            <Chain steps={steps} selected={selected} onSelect={onSelect} />
            <Group gap="md" wrap="wrap">
              {(['ok', 'warn', 'fail'] as RunStepStatus[]).map((st) => (
                <Group key={st} gap={4} wrap="nowrap">
                  <Box
                    w={10}
                    h={10}
                    style={{ borderRadius: 3, background: statusVar(st) }}
                    aria-hidden
                  />
                  <Text size="xs" c="dimmed">
                    {STATUS_LABELS[st]}
                  </Text>
                </Group>
              ))}
              {(['jev', 'llm'] as AgentKind[]).map((a) => (
                <Group key={a} gap={4} wrap="nowrap">
                  <Box
                    w={10}
                    h={10}
                    style={{ borderRadius: 3, background: cssColor(AGENT_COLORS[a]) }}
                    aria-hidden
                  />
                  <Text size="xs" c="dimmed">
                    {AGENT_LABELS[a]}
                  </Text>
                </Group>
              ))}
              <Text size="xs" c="dimmed">
                Dashed: not kept. Click a step or a call to see it.
              </Text>
            </Group>
          </Stack>
        )}

        {selectedStep && selected && (
          <Card withBorder radius="md" padding="md" bg="var(--mantine-color-body)">
            {selectedCall ? (
              <CallDetail
                key={`${selected.step}:${(selected as { call: number }).call}`}
                step={selectedStep}
                stepIndex={selected.step}
                call={selectedCall}
                ctx={ctx}
              />
            ) : (
              <StepDetail
                key={selected.step}
                step={selectedStep}
                index={selected.step}
                ctx={ctx}
              />
            )}
          </Card>
        )}

        <FicheSection fiches={fiches} steps={steps} focus={focusFiche} ctx={ctx} />
      </Stack>
    </Card>
  );
};

export default ConstructionPanel;
