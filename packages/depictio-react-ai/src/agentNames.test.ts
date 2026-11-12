import { describe, expect, it } from 'vitest';

import {
  agentTitle,
  cleanToolError,
  describeToolCall,
  EMPTY_NAMES,
  humanizeIds,
} from './agentNames';
import { advanceStageTimes, countVerdicts, deriveProgressSteps, overallVerdictLine } from './agentProgress';
import { EMPTY_AGENT_TRACE, reduceAgentRunEvent } from './agentRuns';
import type { AgentRunEvent } from './types';

const DC = 'a'.repeat(24);
const names = { ...EMPTY_NAMES, dcs: { [DC]: 'purple_drivers' }, components: { b1: 'Volcano plot' } };

describe('describeToolCall', () => {
  it('names the data a query looks at, never its id', () => {
    const call = { call_id: 'c1', tool: 'query_data', args: { dc_id: DC, code: 'df' } };
    expect(describeToolCall(call, names)).toBe('Querying purple_drivers');
    expect(describeToolCall({ ...call, ok: true }, names, 'done')).toBe('Queried purple_drivers');
    expect(describeToolCall({ ...call, args: {} }, names)).toBe('Querying the data');
  });
});

describe('cleanToolError', () => {
  it('keeps the reason of a refused query and drops the wrapping', () => {
    const raw =
      'error: Query failed: {"untrusted": "BlockedByPolicy: attribute \'to_list\' is not allowed"} Allowed form: one expression';
    expect(cleanToolError(raw)).toBe("The query was refused: attribute 'to_list' is not allowed.");
  });
  it('reads a failure that is not a policy refusal', () => {
    expect(cleanToolError('error: Query failed: {"untrusted": "column x not found"}')).toBe(
      'The call did not work: column x not found.',
    );
  });
});

describe('names', () => {
  it('writes an agent as role and topic in words', () => {
    expect(agentTitle('analyst', 'variant_calling')).toBe('Analyst on variant calling');
    expect(agentTitle('skeptic', null)).toBe('Sceptic');
  });
  it('replaces the ids it knows and leaves the others', () => {
    const other = 'c'.repeat(24);
    expect(humanizeIds(`see ${DC} and ${other}`, names)).toBe(`see purple_drivers and ${other}`);
  });
});

describe('verdict line', () => {
  it('counts verdicts and reads them as a sentence', () => {
    const c = countVerdicts([{ verdict: 'confirmed' }, { verdict: 'confirmed' }, { verdict: 'unverified' }, {}]);
    expect(overallVerdictLine(c)).toBe('2 of 3 findings confirmed, 1 not verified.');
    expect(overallVerdictLine(countVerdicts([{}]))).toBeNull();
  });
});

describe('live stage line and clocks', () => {
  const events: AgentRunEvent[] = [
    { type: 'run_started', data: { run_id: 'r', team: ['analyst/qc@1', 'skeptic@1'] } },
    { type: 'agent_started', data: { agent_id: 'analyst/qc@1', role: 'analyst', topic: 'qc' } },
    { type: 'tool_call', data: { agent_id: 'analyst/qc@1', call_id: 'c1', tool: 'query_data', args: { dc_id: DC } } },
  ];
  const trace = events.reduce(reduceAgentRunEvent, EMPTY_AGENT_TRACE);

  it('says what the running stage is doing', () => {
    const steps = deriveProgressSteps(trace, names);
    expect(steps[0]).toMatchObject({ state: 'running', live: 'Querying purple_drivers', icon: 'mdi:magnify' });
  });

  it('starts a clock when a stage runs and stops it when it leaves running', () => {
    const t0 = advanceStageTimes({}, deriveProgressSteps(trace, names), 1000);
    expect(t0.analyst).toEqual({ startedAt: 1000 });
    const done = events
      .concat({ type: 'agent_finished', data: { agent_id: 'analyst/qc@1', status: 'ok' } })
      .reduce(reduceAgentRunEvent, EMPTY_AGENT_TRACE);
    const t1 = advanceStageTimes(t0, deriveProgressSteps(done, names), 5000);
    expect(t1.analyst).toEqual({ startedAt: 1000, endedAt: 5000 });
  });
});
