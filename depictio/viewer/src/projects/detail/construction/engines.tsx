import React from 'react';
import { Box } from '@mantine/core';
import { Icon } from '@iconify/react';
import type { AgentCall, Decision, RunEngine, StepRecord } from 'depictio-react-core';

/** Who can decide: the five engines of `StepAbout.engines`, plus `default`,
 *  which is not an engine but the answer a decision falls back to. */
export type EngineKey = RunEngine | 'default';

export const ENGINE_ORDER: EngineKey[] = ['rule', 'jev', 'llm', 'subagent', 'user', 'default'];

export interface EngineMeta {
  label: string;
  /** Mantine palette name. */
  color: string;
  /** What the legend says it is. */
  gloss: string;
  /** Iconify id. */
  icon: string;
}

export const ENGINES: Record<EngineKey, EngineMeta> = {
  rule: { label: 'Rule', color: 'gray', gloss: 'deterministic', icon: 'mdi:ruler-square' },
  jev: { label: 'Jev', color: 'violet', gloss: 'decision model', icon: 'mdi:scale-balance' },
  llm: { label: 'LLM', color: 'blue', gloss: 'language model', icon: 'mdi:robot-outline' },
  subagent: { label: 'Subagent', color: 'cyan', gloss: 'agent', icon: 'mdi:robot-happy-outline' },
  user: { label: 'User', color: 'teal', gloss: 'a person', icon: 'mdi:account-outline' },
  default: { label: 'Default', color: 'orange', gloss: 'fallback kept', icon: 'mdi:backup-restore' },
};

export const engineMeta = (e: string): EngineMeta =>
  ENGINES[e as EngineKey] ?? { label: e, color: 'gray', gloss: '', icon: 'mdi:circle-outline' };

export interface EngineUse {
  engine: EngineKey;
  /** Agent calls made by this engine. */
  calls: number;
  /** Decisions this engine took. */
  decisions: number;
  /** Listed in the step's `about.engines`. */
  allowed: boolean;
}

const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

export const isUsed = (u: EngineUse): boolean => u.calls > 0 || u.decisions > 0;

/** What an engine did in this run, in words: "4 calls, 4 decisions", "deterministic", "not used". */
export function engineSummary(u: EngineUse): string {
  const parts: string[] = [];
  if (u.calls > 0) parts.push(plural(u.calls, 'call'));
  if (u.decisions > 0) parts.push(u.engine === 'default' ? `${u.decisions} kept` : plural(u.decisions, 'decision'));
  if (parts.length > 0) return parts.join(', ');
  return u.engine === 'rule' ? 'deterministic' : 'not used';
}

/**
 * Every engine a step may use (`about.engines`) or did use (by its decisions
 * and its calls), in display order, each with what it did.
 */
export function stepEngineUse(step: StepRecord): EngineUse[] {
  const allowed = new Set<string>(step.about?.engines ?? []);
  const calls = (step.calls ?? []) as AgentCall[];
  const decisions = (step.decisions ?? []) as Decision[];
  const count = (key: EngineKey): EngineUse => ({
    engine: key,
    calls: calls.filter((c) => c.agent === key).length,
    decisions: decisions.filter((d) => d.by === key).length,
    allowed: allowed.has(key),
  });
  return ENGINE_ORDER.map(count).filter(
    (u) => u.allowed || isUsed(u),
  );
}

/** The engines to draw under a step's node: those used, else the deterministic rule. */
export function chainEngines(step: StepRecord): EngineKey[] {
  const uses = stepEngineUse(step);
  const used = uses.filter(isUsed).map((u) => u.engine);
  if (used.length > 0) return used;
  return uses.some((u) => u.engine === 'rule') || (step.about?.engines ?? []).length === 0
    ? ['rule']
    : [];
}

interface EngineChipProps {
  engine: string;
  /** Text after the label ("4 calls"). */
  detail?: string;
  /** Allowed in this step but unused this run. */
  dimmed?: boolean;
  size?: 'xs' | 'sm' | 'md';
}

/** An engine as a chip with its icon; unused ones are dashed and faded. */
export const EngineChip: React.FC<EngineChipProps> = ({ engine, detail, dimmed, size = 'sm' }) => {
  const meta = engineMeta(engine);
  const px = size === 'xs' ? 11 : 12;
  return (
    <Box
      component="span"
      data-engine={engine}
      data-used={dimmed ? 'false' : 'true'}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 4,
        maxWidth: '100%',
        padding: size === 'xs' ? '0 7px 0 5px' : '1px 9px 1px 6px',
        borderRadius: 999,
        fontSize: px,
        fontWeight: 600,
        lineHeight: size === 'xs' ? '18px' : '20px',
        whiteSpace: 'nowrap',
        background: dimmed ? 'transparent' : `var(--mantine-color-${meta.color}-light)`,
        color: `var(--mantine-color-${meta.color}-light-color)`,
        border: dimmed ? `1px dashed var(--mantine-color-${meta.color}-light-color)` : '1px solid transparent',
        opacity: dimmed ? 0.65 : 1,
      }}
    >
      <Icon icon={meta.icon} width={px + 2} aria-hidden style={{ flex: '0 0 auto' }} />
      {meta.label}
      {detail ? ` · ${detail}` : ''}
    </Box>
  );
};
