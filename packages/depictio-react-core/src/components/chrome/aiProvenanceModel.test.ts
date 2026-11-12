import { describe, expect, it } from 'vitest';

import {
  aiTone,
  checksSummary,
  decidedByLabel,
  modelLabel,
  sourceHref,
} from './aiProvenanceModel';

const fiche = (decided?: Parameters<typeof decidedByLabel>[0]) => ({
  tag: 't',
  tab: 'QC',
  component_type: 'figure',
  decided,
});

describe('aiTone', () => {
  it('is agent for an LLM or Jev decision, or a prompt', () => {
    expect(aiTone({ flow: 'compose', fiche: fiche({ by: 'llm' }) })).toBe('agent');
    expect(aiTone({ flow: 'compose', fiche: fiche({ by: 'jev' }) })).toBe('agent');
    expect(aiTone({ flow: 'builder', prompt: 'a violin' })).toBe('agent');
    expect(aiTone({ flow: 'compose', prompt: 'x', fiche: fiche({ by: 'rule' }) })).toBe('agent');
  });
  it('is rule for a rule-placed fiche, and agent for a bare ai_source', () => {
    expect(aiTone({ flow: 'compose', fiche: fiche({ by: 'rule' }) })).toBe('rule');
    expect(aiTone({ flow: 'compose', fiche: fiche() })).toBe('rule');
    expect(aiTone({ flow: 'compose' })).toBe('agent');
  });
});

describe('modelLabel', () => {
  it('shortens Claude and Jev ids', () => {
    expect(modelLabel('openrouter/anthropic/claude-sonnet-5.5')).toBe('Sonnet 5.5');
    expect(modelLabel('claude-sonnet-5-5')).toBe('Sonnet 5.5');
    expect(modelLabel('typesafe/jev-1.13')).toBe('Jev 1.13');
    expect(modelLabel('some/other-model')).toBe('other-model');
    expect(modelLabel(null)).toBe('');
  });
});

describe('decidedByLabel', () => {
  it('words each engine', () => {
    expect(decidedByLabel(undefined)).toBe('Rule');
    expect(decidedByLabel({ by: 'llm', model: 'claude-sonnet-5-5', what: 'texts' })).toBe(
      'Written by Sonnet 5.5',
    );
    expect(
      decidedByLabel({ by: 'jev', model: 'typesafe/jev-1.13', confidence: 0.81, floor: 0.7, options: 5 }),
    ).toBe('Chosen by Jev 1.13 · 81% sure (floor 70%) among 5');
  });
});

describe('sourceHref and checksSummary', () => {
  it('links URLs and DOIs only', () => {
    expect(sourceHref('data')).toBeNull();
    expect(sourceHref('https://example.org/x')).toBe('https://example.org/x');
    expect(sourceHref('doi:10.1000/abc')).toBe('https://doi.org/10.1000/abc');
    expect(sourceHref('Smith 2020')).toBeNull();
  });
  it('counts passed checks and lists the failed ones', () => {
    expect(checksSummary([])).toBeNull();
    const got = checksSummary([
      { name: 'a', passed: true },
      { name: 'b', passed: false, detail: 'why' },
    ]);
    expect(got?.line).toBe('1 of 2 passed');
    expect(got?.failed).toEqual([{ name: 'b', detail: 'why' }]);
  });
});
