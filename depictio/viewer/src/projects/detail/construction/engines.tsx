import React from 'react';
import { Box } from '@mantine/core';
import { Bot, Circle, RotateCcw, Ruler, Scale, User, Workflow } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import type { AgentCall, Decision, RunEngine, StepRecord } from 'depictio-react-core';

import { STROKE } from '../../../chrome/variants/glass/pages';
import type { Tone } from './shared';

/** Who can decide: the five engines of `StepAbout.engines`, plus `default`,
 *  which is not an engine but the answer a decision falls back to. */
export type EngineKey = RunEngine | 'default';

export const ENGINE_ORDER: EngineKey[] = ['rule', 'jev', 'llm', 'subagent', 'user', 'default'];

export interface EngineMeta {
  label: string;
  /** Agents (Jev, LLM, subagent) carry the page's accent; the rest stay neutral. The icon and the label tell them apart. */
  tone: Tone;
  /** What the legend says it is. */
  gloss: string;
  icon: LucideIcon;
}

export const ENGINES: Record<EngineKey, EngineMeta> = {
  rule: { label: 'Rule', tone: 'neutral', gloss: 'deterministic', icon: Ruler },
  jev: { label: 'Jev', tone: 'accent', gloss: 'decision model', icon: Scale },
  llm: { label: 'LLM', tone: 'accent', gloss: 'language model', icon: Bot },
  subagent: { label: 'Subagent', tone: 'accent', gloss: 'agent', icon: Workflow },
  user: { label: 'User', tone: 'neutral', gloss: 'a person', icon: User },
  default: { label: 'Default', tone: 'neutral', gloss: 'fallback kept', icon: RotateCcw },
};

export const engineMeta = (e: string): EngineMeta =>
  ENGINES[e as EngineKey] ?? { label: e, tone: 'neutral', gloss: '', icon: Circle };

/** Engines that call a model: the ones the rail and the step index mark with the accent. */
export const isAgentEngine = (e: string): boolean => engineMeta(e).tone === 'accent';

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
  const EngineIcon = meta.icon;
  return (
    <Box
      component="span"
      className="cn-pill"
      data-engine={engine}
      data-used={dimmed ? 'false' : 'true'}
      data-tone={meta.tone}
      data-dimmed={dimmed || undefined}
      style={{
        padding: size === 'xs' ? '0 7px 0 5px' : '1px 9px 1px 6px',
        borderRadius: 999,
        fontSize: px,
        lineHeight: size === 'xs' ? '18px' : '20px',
      }}
    >
      <EngineIcon size={px + 2} strokeWidth={STROKE} aria-hidden style={{ flex: '0 0 auto' }} />
      {meta.label}
      {detail ? ` · ${detail}` : ''}
    </Box>
  );
};
