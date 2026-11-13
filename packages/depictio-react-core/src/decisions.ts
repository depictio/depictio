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
  'colour',
  'analysis',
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
  | 'tab_plan'
  | 'skeleton'
  | 'figures'
  | 'figure_design'
  | 'render_check'
  | 'fill'
  | 'ingest'
  | 'live_check';

export type RunStepStatus = 'ok' | 'warn' | 'fail' | 'skipped';

export type AgentKind = 'jev' | 'llm' | 'subagent';

/** Who can decide in a step (`Engine` in Python): a deterministic rule, the Jev
 *  decision model, a language model, a subagent, or the user. */
export type RunEngine = 'rule' | 'jev' | 'llm' | 'subagent' | 'user';

/** What a step is for, who decides in it and why (`StepAbout` in Python). The
 *  same text for every run; the API always sends the current one. */
export interface StepAbout {
  title: string;
  /** One or two words, for the chain's node. */
  label: string;
  purpose: string;
  engines: RunEngine[];
  /** How each engine is used in this step. */
  how: string;
  /** Why this engine, and not another, decides here. */
  why: string;
}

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
  /** Answered from the gateway's cache; its duration is then about zero. */
  cached?: boolean;
  /** Slot ids or component tags this call wrote. */
  filled?: string[];
  /** Tags of the components this call wrote or chose. */
  components?: string[];
  /** Tabs whose own fields (subtitle...) this call wrote. */
  tabs?: string[];
}

/** Something a step produced. A run writes only `diff` now (the skeleton's
 *  default against the AI's value, per slot id); `figure` and `file` stay valid
 *  for traces stored before. */
export interface TraceArtefact {
  kind: 'diff' | 'figure' | 'file';
  subject: string;
  before?: unknown;
  after?: unknown;
  data?: unknown;
}

export interface StepRecord {
  step: RunStepName;
  about?: StepAbout | null;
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

/** Who put a component where it is: the last agent that decided on it, else a rule. */
export interface FicheDecision {
  by: 'rule' | 'llm' | 'jev' | 'default' | 'user';
  model?: string | null;
  confidence?: number | null;
  /** Jev's confidence floor, when Jev was asked. */
  floor?: number | null;
  /** How many candidates it was chosen among. */
  options?: number | null;
  /** What was decided: 'proposed', 'chosen', 'texts'... */
  what?: string;
  reason?: string;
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
  decided?: FicheDecision | null;
  decisions?: Decision[];
}

export interface RunTrace {
  run?: Record<string, unknown>;
  steps?: StepRecord[];
  fiches?: ComponentFiche[];
}
