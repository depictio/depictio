/**
 * What the "Authored with AI" popover says about a tile, as plain data.
 *
 * Pure (no React), so the tone rule and the wording are tested without a DOM.
 * The viewer's Construction view words the same facts with its own helpers
 * (`modelLabel`, attribution labels); this package cannot import the viewer, so
 * the few it needs are written here.
 */

import type { FicheDecision, ComponentFiche } from '../../decisions';

export type AiTone = 'agent' | 'rule';

export interface AiSourceLike {
  flow?: string;
  prompt?: string;
  fiche?: ComponentFiche;
}

/**
 * 'agent' when a model wrote or chose the tile (an LLM, Jev, a person) or the
 * tile came from a prompt; 'rule' when the composer's rules placed it.
 * A tile with no fiche decision and no prompt keeps the old reading: AI.
 */
export function aiTone(source: AiSourceLike): AiTone {
  if (typeof source.prompt === 'string' && source.prompt.trim()) return 'agent';
  const decided = source.fiche?.decided;
  if (!decided) return source.fiche ? 'rule' : 'agent';
  return decided.by === 'llm' || decided.by === 'jev' ? 'agent' : 'rule';
}

/**
 * "openrouter/anthropic/claude-sonnet-5.5" or "claude-sonnet-5-5" -> "Sonnet 5.5";
 * "typesafe/jev-1.13" -> "Jev 1.13". Anything else: its last path segment.
 */
export function modelLabel(model?: string | null): string {
  if (!model) return '';
  const last = model.split('/').pop() ?? model;
  const jev = /^jev[-_ ]?(.*)$/i.exec(last);
  if (jev) return jev[1] ? `Jev ${jev[1].replace(/-/g, '.')}` : 'Jev';
  const claude = /^claude[-_](opus|sonnet|haiku|fable)(?:[-_](\d+(?:[-_.]\d+)*))?/i.exec(last);
  if (claude) {
    const family = claude[1].charAt(0).toUpperCase() + claude[1].slice(1).toLowerCase();
    const version = claude[2]?.replace(/[-_]/g, '.');
    return version ? `${family} ${version}` : family;
  }
  return last;
}

const pct = (x: number): string => `${Math.round(x * 100)}%`;

/** The "Decided by" row: "Rule", "Written by Sonnet 5.5", "Chosen by Jev 1.13 · 81% sure (floor 70%) among 5". */
export function decidedByLabel(decided: FicheDecision | null | undefined): string {
  if (!decided || decided.by === 'rule') return 'Rule';
  const model = modelLabel(decided.model);
  switch (decided.by) {
    case 'jev': {
      const parts = [`Chosen by ${model || 'Jev'}`];
      const sure: string[] = [];
      if (decided.confidence != null) sure.push(`${pct(decided.confidence)} sure`);
      if (decided.floor != null) sure.push(`(floor ${pct(decided.floor)})`);
      if (decided.options != null) sure.push(`among ${decided.options}`);
      return sure.length ? `${parts[0]} · ${sure.join(' ')}` : parts[0];
    }
    case 'llm': {
      const verb = decided.what === 'proposed' ? 'Proposed' : 'Written';
      return `${verb} by ${model || 'an LLM'}`;
    }
    case 'user':
      return 'Chosen by a person';
    case 'default':
      return 'Default kept';
    default:
      return 'Rule';
  }
}

/** A link for a mark's source when it names a URL or a DOI; null for 'data' or a plain citation. */
export function sourceHref(source: string): string | null {
  const s = source.trim();
  if (/^https?:\/\//i.test(s)) return s;
  const doi = /^(?:doi:\s*|https?:\/\/doi\.org\/)?(10\.\d{4,9}\/\S+)$/i.exec(s);
  return doi ? `https://doi.org/${doi[1]}` : null;
}

/** The checks line: "3 of 4 passed". */
export function checksSummary(checks: ComponentFiche['checks']): {
  line: string;
  failed: { name: string; detail?: string }[];
} | null {
  if (!checks || checks.length === 0) return null;
  const passed = checks.filter((c) => c.passed).length;
  return {
    line: `${passed} of ${checks.length} passed`,
    failed: checks.filter((c) => !c.passed).map((c) => ({ name: c.name, detail: c.detail })),
  };
}
