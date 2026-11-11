/**
 * The decisions an automatic run took (`TemplateOrigin.decisions` on a project).
 * Mirrors `depictio/models/models/decisions.py`.
 */

export type DecisionBy = 'rule' | 'jev' | 'llm' | 'default' | 'user';

/** Pipeline order of the steps; the panel groups decisions in this order. */
export const DECISION_STEPS = [
  'detect',
  'template',
  'recognise',
  'left_out',
  'unknown_file',
  'tabs',
  'figure',
  'slot',
  'gate',
  'lint',
  'update',
] as const;

export type DecisionStep = (typeof DECISION_STEPS)[number];

export interface Decision {
  step: DecisionStep;
  subject: string;
  question: string;
  answer: string;
  by: DecisionBy;
  options?: string[];
  model?: string | null;
  confidence?: number | null;
  probabilities?: Record<string, number>;
  reason?: string;
  cost_usd?: number | null;
}

/** Below this confidence a Jev or LLM decision is one to review (REVIEW_BELOW in Python). */
export const DECISION_REVIEW_BELOW = 0.7;

/** An uncertain model answer, or a fallback after the models failed. */
export function decisionNeedsReview(d: Pick<Decision, 'by' | 'confidence'>): boolean {
  if (d.by === 'default') return true;
  return (
    (d.by === 'jev' || d.by === 'llm') &&
    d.confidence != null &&
    d.confidence < DECISION_REVIEW_BELOW
  );
}

// ---------------------------------------------------------------------------
// Run trace: what an automatic run did, step by step
// (`TemplateOrigin.run_trace`). Mirrors `depictio/models/models/run_trace.py`
// and `fiche.py`.
// ---------------------------------------------------------------------------

export type RunStepName =
  | 'detect'
  | 'template'
  | 'capture'
  | 'skeleton'
  | 'figures'
  | 'render_check'
  | 'fill'
  | 'ingest'
  | 'live_check';

export type RunStepStatus = 'ok' | 'warn' | 'fail' | 'skipped';

export type AgentKind = 'jev' | 'llm' | 'subagent';

export type AgentCallOutcome = 'kept' | 'partly_kept' | 'rejected' | 'failed' | 'unsure';

export interface TraceCheck {
  name: string;
  passed: boolean;
  subject?: string | null;
  detail?: string;
}

export interface AgentCall {
  agent: AgentKind;
  model?: string | null;
  role: string;
  prompt?: string;
  response?: string;
  outcome?: AgentCallOutcome;
  reason?: string;
  confidence?: number | null;
  attempt?: number;
  tokens_in?: number | null;
  tokens_out?: number | null;
  cost_usd?: number | null;
  duration_ms?: number | null;
  /** Slot ids or component tags this call wrote. */
  filled?: string[];
}

export interface TraceArtefact {
  kind: 'diff' | 'figure' | 'file';
  subject: string;
  before?: unknown;
  after?: unknown;
  data?: unknown;
}

export interface StepRecord {
  step: RunStepName;
  status?: RunStepStatus;
  summary?: string;
  duration_ms?: number | null;
  inputs?: Record<string, unknown>;
  outputs?: Record<string, unknown>;
  checks?: TraceCheck[];
  decisions?: Decision[];
  calls?: AgentCall[];
  artefacts?: TraceArtefact[];
}

export type FicheStatus = 'lead' | 'kept' | 'folded' | 'dropped' | 'card' | 'table' | 'text';

export interface FicheMark {
  kind: string;
  value: string;
  /** 'data' when the run defines it, else the citation. */
  source: string;
}

export interface FicheCheck {
  name: string;
  passed: boolean;
  detail?: string;
}

/** A component's provenance sheet. Under `ai_source.fiche` it carries no `decisions`. */
export interface ComponentFiche {
  tag: string;
  tab: string;
  title?: string;
  component_type: string;
  kind?: string | null;
  status?: FicheStatus;
  section?: string | null;
  files?: string[];
  recipe?: string | null;
  tool?: string | null;
  collection?: string | null;
  columns?: string[];
  question?: string;
  form?: string | null;
  interest?: string;
  alternatives?: string[];
  marks?: FicheMark[];
  checks?: FicheCheck[];
  decisions?: Decision[];
}

export interface RunTrace {
  run?: Record<string, unknown>;
  steps?: StepRecord[];
  fiches?: ComponentFiche[];
}
