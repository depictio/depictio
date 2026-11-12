import { describe, expect, it } from 'vitest';

import { deriveProgressSteps, deriveRunOutcome, verdictSummary } from './agentProgress';
import { EMPTY_AGENT_TRACE, reduceAgentRunEvent } from './agentRuns';
import type { AgentRunEvent } from './types';

const fold = (events: AgentRunEvent[]) => events.reduce(reduceAgentRunEvent, EMPTY_AGENT_TRACE);

const START: AgentRunEvent = {
  type: 'run_started',
  data: {
    run_id: 'r1',
    team: ['analyst/qc@1', 'skeptic@1', 'annotator@1', 'questioner@1', 'reporter@1'],
  },
};

const FINDING = (id: string): AgentRunEvent => ({
  type: 'finding',
  data: { agent_id: 'analyst/qc@1', finding_id: id, title: `Finding ${id}`, confidence: 'high', evidence: [] },
});

describe('deriveProgressSteps', () => {
  it('is empty until the team is known', () => {
    expect(deriveProgressSteps({ ...EMPTY_AGENT_TRACE, status: 'running' })).toEqual([]);
  });

  it('shows the five steps pending, then the analysts running with a count', () => {
    const t = fold([START, { type: 'agent_started', data: { agent_id: 'analyst/qc@1', role: 'analyst', topic: 'qc' } }, FINDING('f1')]);
    const steps = deriveProgressSteps(t);
    expect(steps.map((s) => s.state)).toEqual(['running', 'pending', 'pending', 'pending', 'pending']);
    expect(steps[0]).toMatchObject({ title: 'Investigating the data', detail: '1 finding' });
  });

  it('counts the skeptic progress, then the verdicts', () => {
    const base: AgentRunEvent[] = [
      START,
      { type: 'agent_started', data: { agent_id: 'analyst/qc@1', role: 'analyst' } },
      FINDING('f1'),
      FINDING('f2'),
      { type: 'agent_finished', data: { agent_id: 'analyst/qc@1', status: 'ok' } },
      { type: 'agent_started', data: { agent_id: 'skeptic@1', role: 'skeptic' } },
      { type: 'verdict', data: { finding_id: 'f1', verdict: 'confirmed', agent_id: 'skeptic@1' } },
    ];
    const mid = deriveProgressSteps(fold(base))[1];
    expect(mid).toMatchObject({ state: 'running', detail: '1 of 2 checked' });
    const done = deriveProgressSteps(
      fold([
        ...base,
        { type: 'verdict', data: { finding_id: 'f2', verdict: 'weakened', agent_id: 'skeptic@1' } },
        { type: 'agent_finished', data: { agent_id: 'skeptic@1', status: 'ok' } },
      ]),
    )[1];
    expect(done).toMatchObject({ state: 'done', detail: '1 confirmed, 1 weakened' });
  });

  it('leaves no step spinning once the run was cancelled', () => {
    const t = fold([START, { type: 'agent_started', data: { agent_id: 'analyst/qc@1', role: 'analyst' } }]);
    const steps = deriveProgressSteps({ ...t, status: 'cancelled' });
    expect(steps[0].state).toBe('stopped');
    expect(steps[1].state).toBe('skipped');
  });

  it('only lists the roles on the team', () => {
    const t = fold([{ type: 'run_started', data: { run_id: 'r2', team: ['analyst/qc@1', 'reporter@1'] } }]);
    expect(deriveProgressSteps(t).map((s) => s.role)).toEqual(['analyst', 'reporter']);
  });
});

describe('deriveRunOutcome', () => {
  it('summarises what the run wrote and the confirmed findings', () => {
    const t = fold([
      START,
      FINDING('f1'),
      FINDING('f2'),
      { type: 'verdict', data: { finding_id: 'f1', verdict: 'confirmed', agent_id: 'skeptic@1' } },
      { type: 'verdict', data: { finding_id: 'f2', verdict: 'refuted', agent_id: 'skeptic@1' } },
      { type: 'thread_created', data: { agent_id: 'annotator@1', thread_id: 't1', kind: 'comment', finding_id: 'f1' } },
      { type: 'agent_finished', data: { agent_id: 'annotator@1', status: 'ok', counts: { annotations: 1, comments: 1 } } },
      { type: 'agent_finished', data: { agent_id: 'questioner@1', status: 'ok', counts: { questions: 1 } } },
      { type: 'report_created', data: { agent_id: 'reporter@1', report_id: 'rep1' } },
      { type: 'run_finished', data: { run_id: 'r1', status: 'complete' } },
    ]);
    const o = deriveRunOutcome(t);
    expect(o.notes).toBe(2);
    expect(o.questions).toBe(1);
    expect(o.reportId).toBe('rep1');
    expect(o.confirmed.map((c) => c.finding.finding_id)).toEqual(['f1']);
    expect(o.confirmed[0].threads.map((x) => x.thread_id)).toEqual(['t1']);
    expect(o.firstThreadId).toBe('t1');
  });
});

describe('verdictSummary', () => {
  it('leaves zero counts out', () => {
    expect(verdictSummary({ a: { verdict: 'confirmed' }, b: { verdict: 'confirmed' } })).toBe('2 confirmed');
    expect(verdictSummary({})).toBe('');
  });
});
