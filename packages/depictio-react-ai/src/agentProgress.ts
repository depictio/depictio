/**
 * Plain-language progress of an agent-team run: the trace (already folded from
 * the SSE events by `agentRuns.ts`) read as five steps a newcomer can follow,
 * and the outcome of a finished run as a short summary.
 *
 * No React here, so the mapping is unit-tested in node.
 */

import { splitAgentId, traceReportId } from './agentRuns';
import type { AgentLane, AgentRunTraceState, TraceFinding, TraceThread } from './agentRuns';
import { describeToolCall, EMPTY_NAMES, latestCall } from './agentNames';
import type { NameLookup } from './agentNames';
import { stageVisual } from './agentVisuals';
import type { AgentVerdict } from './types';

export type ProgressStepState = 'pending' | 'running' | 'done' | 'skipped' | 'stopped';

/** Why a stopped step stopped: its agent ran out of budget, failed, or the
 *  run was cancelled under it. */
export type StoppedBy = 'budget' | 'error' | 'cancelled';

export interface ProgressStep {
  /** The agent role behind the step (`analyst`, `skeptic`...). */
  role: string;
  title: string;
  /** One or two words for a narrow stage node ("Double-check"). */
  shortTitle: string;
  /** The stage's icon (an Iconify id). */
  icon: string;
  state: ProgressStepState;
  /** A short count or note ("4 findings"), when known. */
  detail: string | null;
  /** What the stage is doing right now ("Querying purple_drivers"), while it runs. */
  live: string | null;
  /** Set when `state` is `stopped`. */
  stoppedBy: StoppedBy | null;
  /** Plain sentence for a stopped or skipped stage, in the stage's own words. */
  reason: string | null;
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
  names: NameLookup,
): ProgressStep {
  const runEnded = trace.status !== 'running';
  let state: ProgressStepState;
  let stoppedBy: StoppedBy | null = null;
  if (!lanes.length) {
    state = runEnded ? 'skipped' : 'pending';
  } else if (lanes.some((l) => l.status === 'running')) {
    // A run that ended (or was cancelled) leaves no step spinning.
    state = runEnded ? 'stopped' : 'running';
    if (state === 'stopped') stoppedBy = trace.status === 'cancelled' ? 'cancelled' : 'error';
  } else if (lanes.every((l) => (l.status as string) === 'skipped')) {
    state = 'skipped';
  } else if (lanes.every((l) => l.status === 'pending')) {
    state = runEnded ? 'skipped' : 'pending';
  } else if (lanes.some((l) => l.status === 'error')) {
    state = 'stopped';
    stoppedBy = 'error';
  } else if (lanes.some((l) => l.status === 'budget')) {
    state = 'stopped';
    stoppedBy = 'budget';
  } else if (lanes.some((l) => l.status === 'cancelled')) {
    state = 'stopped';
    stoppedBy = 'cancelled';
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
  let reason: string | null = null;
  if (state === 'stopped' && stoppedBy === 'budget') {
    reason = 'The budget ran out before this step finished.';
    detail = detail ? `${detail}, stopped: budget used up` : 'Stopped: budget used up';
  } else if (state === 'stopped' && stoppedBy === 'cancelled') {
    reason = 'The run was stopped before this step finished.';
    if (!detail) detail = 'Stopped before finishing';
  } else if (state === 'stopped') {
    reason = lanes.flatMap((l) => l.errors)[0] ?? 'This step hit an error and stopped.';
    if (!detail) detail = 'Stopped before finishing';
  } else if (state === 'skipped') {
    reason = 'Not needed for this run.';
    detail = 'Not needed for this run';
  }

  // The live line: what the stage is doing this second.
  let live: string | null = null;
  if (state === 'running') {
    const total = findings.length;
    if (role === 'skeptic' && total > 0) {
      const judged = Object.keys(trace.verdicts).length;
      live = `Checking finding ${Math.min(judged + 1, total)} of ${total}`;
    } else {
      const call = latestCall(lanes.filter((l) => l.status === 'running'));
      live = call ? describeToolCall(call, names) : null;
    }
  }
  const visual = stageVisual(role);
  return {
    role,
    title,
    shortTitle: visual.short,
    icon: visual.icon,
    state,
    detail,
    live,
    stoppedBy,
    reason,
  };
}

/** The steps of a run, in pipeline order. Empty until the team is known (the
 *  `run_started` event names it): the caller shows "Assembling the team". */
export function deriveProgressSteps(
  trace: AgentRunTraceState,
  names: NameLookup = EMPTY_NAMES,
): ProgressStep[] {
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
      names,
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
          names,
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

// ---------- Time per stage ----------

export interface StageTimes {
  startedAt?: number;
  endedAt?: number;
}

/**
 * Folds one look at the steps into the clock of each stage: a stage starts the
 * first time it is seen running and ends the first time it is seen anything
 * else afterwards. Only a run watched while it goes has times; one opened from
 * history never saw a stage run, so it records none (the caller does not call
 * this for it). Returns `prev` itself when nothing changed.
 */
export function advanceStageTimes(
  prev: Record<string, StageTimes>,
  steps: ProgressStep[],
  now: number,
): Record<string, StageTimes> {
  let next = prev;
  const set = (role: string, t: StageTimes) => {
    if (next === prev) next = { ...prev };
    next[role] = t;
  };
  steps.forEach((s) => {
    const t = prev[s.role] ?? {};
    if (s.state === 'running' && t.startedAt === undefined) {
      set(s.role, { startedAt: now });
    } else if (s.state !== 'running' && s.state !== 'pending' && t.startedAt !== undefined && t.endedAt === undefined) {
      set(s.role, { ...t, endedAt: now });
    }
  });
  return next;
}

/** 45s, 2m 05s: how long a stage ran or has been running. */
export function formatElapsed(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s}s`;
  return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`;
}

/** Dollars as a short string: `$0.12`, or `<$0.01` for a cost too small to show. */
export function formatUsd(n: number): string {
  return n > 0 && n < 0.01 ? '<$0.01' : `$${n.toFixed(2)}`;
}

// ---------- Verdicts of a report ----------

/** How many findings carry each verdict. A finding with no verdict is not
 *  counted: an older server attaches none, and "unverified" would be a claim. */
export function countVerdicts(
  items: { verdict?: AgentVerdict | null }[],
): Record<AgentVerdict, number> {
  const counts: Record<AgentVerdict, number> = { confirmed: 0, weakened: 0, refuted: 0, unverified: 0 };
  items.forEach((i) => {
    if (i.verdict) counts[i.verdict] = (counts[i.verdict] ?? 0) + 1;
  });
  return counts;
}

/** One sentence on how the findings fared: "4 of 6 findings confirmed, 1
 *  weakened, 1 not verified". Null when no finding has a verdict. */
export function overallVerdictLine(counts: Record<AgentVerdict, number>): string | null {
  const total = VERDICT_ORDER.reduce((n, k) => n + counts[k], 0);
  if (total === 0) return null;
  const noun = total === 1 ? 'finding' : 'findings';
  if (counts.confirmed === total) {
    return total === 1 ? 'The finding was confirmed.' : `All ${total} findings were confirmed.`;
  }
  const rest = (['weakened', 'refuted', 'unverified'] as AgentVerdict[])
    .filter((k) => counts[k] > 0)
    .map((k) => `${counts[k]} ${k === 'unverified' ? 'not verified' : k}`);
  const head = counts.confirmed > 0 ? `${counts.confirmed} of ${total} ${noun} confirmed` : `No finding was confirmed`;
  return [head, ...rest].join(', ') + '.';
}
