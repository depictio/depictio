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
