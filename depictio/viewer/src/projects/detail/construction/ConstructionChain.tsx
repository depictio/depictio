import React, { useState } from 'react';
import { Box, Group, Text } from '@mantine/core';
import type { StepRecord } from 'depictio-react-core';

import { chainEngines, engineMeta, ENGINE_ORDER, ENGINES } from './engines';
import {
  callKept,
  cssColor,
  OUTCOME_LABELS,
  outcomeColor,
  shortRole,
  STATUS_LABELS,
  statusVar,
  stepLabel,
} from './shared';

// ---------------------------------------------------------------------------
// The chain, drawn by hand: numbered step nodes in a row, the engines each
// step used under them, the agent calls hung below (numbered 7.1, 7.2...).
// ---------------------------------------------------------------------------

const NW = 172; // node width
const NH = 46;
const GAP = 30;
const PAD = 8;
const CHIP_H = 16;
const CHIP_ROW = 21;
const CHECK_H = 18;
const CH = 26; // call height
const CALL_GAP = 6;
const MAX_CALLS = 12;
const CALL_W = NW + GAP - 22;
const MAX_LABEL = 26;

const chipWidth = (label: string): number => 14 + label.length * 5.8;

/** Chips laid out in rows that fit the node's width. */
function layoutChips(keys: string[]): { key: string; x: number; row: number; w: number }[] {
  const out: { key: string; x: number; row: number; w: number }[] = [];
  let x = 0;
  let row = 0;
  for (const key of keys) {
    const w = chipWidth(engineMeta(key).label);
    if (x > 0 && x + w > NW) {
      row += 1;
      x = 0;
    }
    out.push({ key, x, row, w });
    x += w + 5;
  }
  return out;
}

interface ChainProps {
  steps: StepRecord[];
  onStep: (step: number) => void;
  onCall: (step: number, call: number) => void;
}

export const ConstructionChain: React.FC<ChainProps> = ({ steps, onStep, onCall }) => {
  const [hover, setHover] = useState<string | null>(null);
  const markerId = 'construction-arrow';

  const chipLayouts = steps.map((s) => layoutChips(chainEngines(s)));
  const chipRows = Math.max(1, ...chipLayouts.map((l) => (l.length ? l[l.length - 1].row + 1 : 1)));
  const anyChecks = steps.some((s) => (s.checks ?? []).length > 0);
  const callsTop = PAD + NH + 8 + chipRows * CHIP_ROW + (anyChecks ? CHECK_H : 0) + 6;
  const most = Math.min(MAX_CALLS, Math.max(0, ...steps.map((s) => (s.calls ?? []).length)));
  const anyExtra = steps.some((s) => (s.calls ?? []).length > MAX_CALLS);
  const width = steps.length * (NW + GAP) - GAP + PAD * 2 + 6;
  const height = callsTop + most * (CH + CALL_GAP) + (anyExtra ? 22 : 0) + PAD;

  const activate = (fn: () => void) => (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      fn();
    }
  };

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
          const x = PAD + i * (NW + GAP);
          const y = PAD;
          const calls = s.calls ?? [];
          const checks = s.checks ?? [];
          const failed = checks.filter((c) => !c.passed).length;
          const key = `s${i}`;
          const label = stepLabel(s);
          const shown = calls.slice(0, MAX_CALLS);
          const trunkEnd = callsTop + shown.length * (CH + CALL_GAP) - CALL_GAP - CH / 2;
          const chipsTop = y + NH + 8;
          return (
            <g key={key}>
              {i > 0 && (
                <line
                  x1={x - GAP + 3}
                  y1={y + NH / 2}
                  x2={x - 3}
                  y2={y + NH / 2}
                  strokeWidth={1.5}
                  markerEnd={`url(#${markerId})`}
                  style={{ stroke: 'var(--mantine-color-dimmed)' }}
                />
              )}
              {shown.length > 0 && (
                <path
                  d={`M${x + 6},${chipsTop + chipRows * CHIP_ROW + (anyChecks ? CHECK_H : 0) - 2} V${trunkEnd}`}
                  fill="none"
                  strokeWidth={1.2}
                  style={{ stroke: 'var(--mantine-color-default-border)' }}
                />
              )}
              <g
                role="button"
                tabIndex={0}
                aria-label={`Step ${i + 1}, ${label}, ${STATUS_LABELS[s.status ?? 'ok']}`}
                data-testid={`construction-step-${s.step}`}
                style={{ cursor: 'pointer', outline: 'none' }}
                onClick={() => onStep(i)}
                onKeyDown={activate(() => onStep(i))}
                onMouseEnter={() => setHover(key)}
                onMouseLeave={() => setHover(null)}
                onFocus={() => setHover(key)}
                onBlur={() => setHover(null)}
              >
                <rect
                  x={x}
                  y={y}
                  width={NW}
                  height={NH}
                  rx={10}
                  strokeWidth={hover === key ? 2.5 : 1.5}
                  style={{ fill: 'var(--mantine-color-body)', stroke: statusVar(s.status) }}
                />
                <circle cx={x + 24} cy={y + NH / 2} r={13} style={{ fill: statusVar(s.status) }} />
                <text
                  x={x + 24}
                  y={y + NH / 2}
                  fontSize={13}
                  fontWeight={700}
                  textAnchor="middle"
                  dominantBaseline="central"
                  style={{ fill: 'var(--mantine-color-white)' }}
                >
                  {i + 1}
                </text>
                <text
                  x={x + 46}
                  y={y + NH / 2}
                  fontSize={13}
                  fontWeight={600}
                  dominantBaseline="central"
                  style={{ fill: 'var(--mantine-color-text)' }}
                >
                  {label}
                </text>
              </g>
              {chipLayouts[i].map((c) => {
                const meta = engineMeta(c.key);
                return (
                  <g key={c.key} aria-hidden>
                    <rect
                      x={x + c.x}
                      y={chipsTop + c.row * CHIP_ROW}
                      width={c.w}
                      height={CHIP_H}
                      rx={8}
                      style={{ fill: `var(--mantine-color-${meta.color}-light)` }}
                    />
                    <text
                      x={x + c.x + c.w / 2}
                      y={chipsTop + c.row * CHIP_ROW + CHIP_H / 2}
                      fontSize={10}
                      fontWeight={600}
                      textAnchor="middle"
                      dominantBaseline="central"
                      style={{ fill: `var(--mantine-color-${meta.color}-light-color)` }}
                    >
                      {meta.label}
                    </text>
                  </g>
                );
              })}
              {checks.length > 0 && (
                <text
                  x={x + 2}
                  y={chipsTop + chipRows * CHIP_ROW + 10}
                  fontSize={11}
                  style={{
                    fill: failed ? cssColor('red') : 'var(--mantine-color-dimmed)',
                  }}
                >
                  {`${checks.length - failed}/${checks.length} checks`}
                </text>
              )}
              {shown.map((c, j) => {
                const cy = callsTop + j * (CH + CALL_GAP);
                const cx = x + 16;
                const ckey = `c${i}:${j}`;
                const role = shortRole(c.role);
                const text = role.length > MAX_LABEL ? `${role.slice(0, MAX_LABEL - 1)}…` : role;
                const color = cssColor(engineMeta(c.agent).color);
                const n = `${i + 1}.${j + 1}`;
                return (
                  <g key={ckey}>
                    <path
                      d={`M${x + 6},${cy + CH / 2} H${cx}`}
                      fill="none"
                      strokeWidth={1.2}
                      style={{ stroke: 'var(--mantine-color-default-border)' }}
                    />
                    <g
                      role="button"
                      tabIndex={0}
                      aria-label={`Call ${n}: ${engineMeta(c.agent).label}, ${c.role}, ${
                        OUTCOME_LABELS[c.outcome ?? 'kept'] ?? c.outcome
                      }`}
                      data-testid={`construction-call-${i}-${j}`}
                      style={{ cursor: 'pointer', outline: 'none' }}
                      onClick={() => onCall(i, j)}
                      onKeyDown={activate(() => onCall(i, j))}
                      onMouseEnter={() => setHover(ckey)}
                      onMouseLeave={() => setHover(null)}
                      onFocus={() => setHover(ckey)}
                      onBlur={() => setHover(null)}
                    >
                      <title>{`${n} ${c.role}${callKept(c) ? '' : ` (${OUTCOME_LABELS[c.outcome ?? 'kept']})`}`}</title>
                      <rect
                        x={cx}
                        y={cy}
                        width={CALL_W}
                        height={CH}
                        rx={7}
                        strokeWidth={hover === ckey ? 2.2 : 1.3}
                        strokeDasharray={callKept(c) ? undefined : '4 3'}
                        style={{ fill: 'var(--mantine-color-body)', stroke: color }}
                      />
                      <text
                        x={cx + 9}
                        y={cy + CH / 2}
                        fontSize={11}
                        fontWeight={700}
                        dominantBaseline="central"
                        style={{ fill: color }}
                      >
                        {n}
                      </text>
                      <text
                        x={cx + 38}
                        y={cy + CH / 2}
                        fontSize={11}
                        dominantBaseline="central"
                        style={{ fill: 'var(--mantine-color-text)' }}
                      >
                        {text}
                      </text>
                      <circle
                        cx={cx + CALL_W - 10}
                        cy={cy + CH / 2}
                        r={4}
                        style={{ fill: cssColor(outcomeColor(c)) }}
                      />
                    </g>
                  </g>
                );
              })}
              {calls.length > MAX_CALLS && (
                <text
                  x={x + 18}
                  y={callsTop + MAX_CALLS * (CH + CALL_GAP) + 10}
                  fontSize={11}
                  style={{ fill: 'var(--mantine-color-dimmed)', cursor: 'pointer' }}
                  onClick={() => onStep(i)}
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

/** What the chain's colours and shapes mean. */
export const ChainLegend: React.FC = () => (
  <Group gap="md" wrap="wrap" data-testid="construction-legend">
    {ENGINE_ORDER.filter((k) => ['rule', 'jev', 'llm', 'default'].includes(k)).map((k) => (
      <Group key={k} gap={5} wrap="nowrap">
        <Box
          w={10}
          h={10}
          style={{ borderRadius: 3, background: `var(--mantine-color-${ENGINES[k].color}-light-color)` }}
          aria-hidden
        />
        <Text size="xs" c="dimmed">
          <b>{ENGINES[k].label}</b> = {ENGINES[k].gloss}
        </Text>
      </Group>
    ))}
    <Group gap={5} wrap="nowrap">
      <Box
        w={16}
        h={10}
        style={{ borderRadius: 3, border: '1.5px dashed var(--mantine-color-dimmed)' }}
        aria-hidden
      />
      <Text size="xs" c="dimmed">
        dashed = not kept
      </Text>
    </Group>
    <Text size="xs" c="dimmed">
      Circle colour: green OK, orange warning, red failed. Click a step or a call to jump to it.
    </Text>
  </Group>
);
