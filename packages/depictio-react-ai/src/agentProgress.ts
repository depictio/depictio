/**
 * Plain-language progress of an agent-team run: the trace (already folded from
 * the SSE events by `agentRuns.ts`) read as five steps a newcomer can follow,
 * and the outcome of a finished run as a short summary.
 *
 * No React here, so the mapping is unit-tested in node.
 */

import { splitAgentId, traceReportId } from './agentRuns';
import type { AgentLane, AgentRunTraceState, TraceFinding, TraceThread } from './agentRuns';
import type { AgentVerdict } from './types';

export type ProgressStepState = 'pending' | 'running' | 'done' | 'skipped' | 'stopped';

export interface ProgressStep {
  /** The agent role behind the step (`analyst`, `skeptic`...). */
  role: string;
  title: string;
  state: ProgressStepState;
  /** A short count or note ("4 findings"), when known. */
  detail: string | null;
}

/** The pipeline's roles in the order a run goes through them. */
const STEP_TITLES: [string, string][] = [
  ['analyst', 'Investigating the data'],
  ['skeptic', 'Double-checking each finding'],
  ['annotator', 'Pinning confirmed findings on the figures'],
  ['questioner', 'Writing open questions'],
  ['reporter', 'Writing the report'],
];

const KNOWN_ROLES = new Set(STEP_TITLES.map(([r]) => r));

const VERDICT_ORDER: AgentVerdict[] = ['confirmed', 'weakened', 'refuted', 'unverified'];

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function roleOf(lane: AgentLane): string {
  return lane.role ?? splitAgentId(lane.agent_id).role;
}

/** The verdict counts as "3 confirmed, 1 weakened" (zero counts left out). */
export function verdictSummary(verdicts: AgentRunTraceState['verdicts']): string {
  const counts: Record<AgentVerdict, number> = {
    confirmed: 0,
    weakened: 0,
    refuted: 0,
    unverified: 0,
  };
  Object.values(verdicts).forEach((v) => {
    counts[v.verdict] = (counts[v.verdict] ?? 0) + 1;
  });
  return VERDICT_ORDER.filter((k) => counts[k] > 0)
    .map((k) => `${counts[k]} ${k}`)
    .join(', ');
}

/** What the annotator wrote: figure annotations plus plain comments. */
function notesPinned(lanes: AgentLane[]): number {
  return lanes.reduce((sum, l) => {
    if (l.counts && (l.counts.annotations != null || l.counts.comments != null)) {
      return sum + (l.counts.annotations ?? 0) + (l.counts.comments ?? 0);
    }
    return sum + l.threads.filter((t) => t.kind === 'comment').length;
  }, 0);
}

function questionsWritten(lanes: AgentLane[]): number {
  return lanes.reduce((sum, l) => {
    if (l.counts?.questions != null) return sum + l.counts.questions;
    return sum + l.threads.filter((t) => t.kind === 'question').length;
  }, 0);
}

function stepFor(
  trace: AgentRunTraceState,
  role: string,
  title: string,
  lanes: AgentLane[],
): ProgressStep {
  const runEnded = trace.status !== 'running';
  let state: ProgressStepState;
  if (!lanes.length) {
    state = runEnded ? 'skipped' : 'pending';
  } else if (lanes.some((l) => l.status === 'running')) {
    // A run that ended (or was cancelled) leaves no step spinning.
    state = runEnded ? 'stopped' : 'running';
  } else if (lanes.every((l) => (l.status as string) === 'skipped')) {
    state = 'skipped';
  } else if (lanes.some((l) => l.status === 'error' || l.status === 'budget')) {
    state = 'stopped';
  } else {
    state = 'done';
  }

  let detail: string | null = null;
  const findings = trace.lanes.flatMap((l) => (roleOf(l) === 'analyst' ? l.findings : []));
  switch (role) {
    case 'analyst': {
      const n = lanes.reduce((s, l) => s + l.findings.length, 0);
      if (n > 0 || state === 'done') detail = plural(n, 'finding');
      break;
    }
    case 'skeptic': {
      const judged = Object.keys(trace.verdicts).length;
      if (state === 'running' && findings.length > 0) {
        detail = `${Math.min(judged, findings.length)} of ${findings.length} checked`;
      } else if (judged > 0) {
        detail = verdictSummary(trace.verdicts);
      } else if (state === 'done') {
        detail = 'Nothing to check';
      }
      break;
    }
    case 'annotator': {
      const n = notesPinned(lanes);
      if (n > 0 || state === 'done') detail = plural(n, 'note');
      break;
    }
    case 'questioner': {
      const n = questionsWritten(lanes);
      if (n > 0 || state === 'done') detail = plural(n, 'question');
      break;
    }
    case 'reporter':
      if (lanes.some((l) => l.reportIds.length > 0)) detail = 'Report saved';
      break;
    default:
      break;
  }
  if (state === 'stopped' && lanes.some((l) => l.status === 'budget')) {
    detail = detail ? `${detail}, stopped: budget used up` : 'Stopped: budget used up';
  } else if (state === 'stopped' && !detail) {
    detail = 'Stopped before finishing';
  } else if (state === 'skipped') {
    detail = 'Not needed for this run';
  }
  return { role, title, state, detail };
}

/** The steps of a run, in pipeline order. Empty until the team is known (the
 *  `run_started` event names it): the caller shows "Assembling the team". */
export function deriveProgressSteps(trace: AgentRunTraceState): ProgressStep[] {
  const rolesInPlay = new Set<string>([
    ...trace.team.map((m) => m.role ?? splitAgentId(m.agent_id).role),
    ...trace.lanes.map(roleOf),
  ]);
  if (!rolesInPlay.size) return [];
  const steps = STEP_TITLES.filter(([role]) => rolesInPlay.has(role)).map(([role, title]) =>
    stepFor(
      trace,
      role,
      title,
      trace.lanes.filter((l) => roleOf(l) === role),
    ),
  );
  // A role this UI has no plain name for still shows, under its own name.
  [...rolesInPlay]
    .filter((r) => !KNOWN_ROLES.has(r))
    .forEach((role) =>
      steps.push(
        stepFor(
          trace,
          role,
          `Running ${role}`,
          trace.lanes.filter((l) => roleOf(l) === role),
        ),
      ),
    );
  return steps;
}

export interface ConfirmedFinding {
  finding: TraceFinding;
  /** Threads written from this finding (a note on a figure, a question). */
  threads: TraceThread[];
}

export interface RunOutcome {
  /** Notes pinned on figures (annotations and plain comments, proposed). */
  notes: number;
  questions: number;
  reportId: string | null;
  confirmed: ConfirmedFinding[];
  /** "3 confirmed, 1 weakened", or empty when nothing was judged. */
  verdicts: string;
  /** A note any thread opens on (the first one the run wrote). */
  firstThreadId: string | null;
}

/** What a run wrote and which findings stood up to the sceptic. */
export function deriveRunOutcome(trace: AgentRunTraceState): RunOutcome {
  const threads = trace.lanes.flatMap((l) => l.threads);
  const confirmed = trace.lanes
    .flatMap((l) => l.findings)
    .filter((f) => trace.verdicts[f.finding_id]?.verdict === 'confirmed')
    .map((finding) => ({
      finding,
      threads: threads.filter((t) => t.finding_id === finding.finding_id),
    }));
  const annotators = trace.lanes.filter((l) => roleOf(l) === 'annotator');
  const questioners = trace.lanes.filter((l) => roleOf(l) === 'questioner');
  return {
    notes: notesPinned(annotators),
    questions: questionsWritten(questioners),
    reportId: traceReportId(trace),
    confirmed,
    verdicts: verdictSummary(trace.verdicts),
    firstThreadId: threads[0]?.thread_id ?? trace.outputs?.thread_ids?.[0] ?? null,
  };
}
