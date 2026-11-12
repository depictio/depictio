import type { ComponentFiche } from 'depictio-react-core';

// Pure helpers of the Construction tab: no React, no CSS, so the node checks
// (dev/construction_check.mjs) can bundle them. `shared.tsx` re-exports them.

// A relative path, not 'depictio-react-core': the package entry pulls in every
// React component, which the check's bundle cannot resolve.
export { DECISION_REVIEW_BELOW } from '../../../../../../packages/depictio-react-core/src/decisions';

const PROVIDER_PREFIX = /^(?:openrouter|openai|anthropic|zai-org|deepseek-ai|typesafe)\//i;

/**
 * A model id as a reader says it: "openrouter/anthropic/claude-sonnet-5.5" ->
 * "Sonnet 5.5", "jev-1.13" -> "Jev 1.13", "jev-systemone" -> "Jev (Refract)".
 * An id it does not know comes back bare (provider prefixes stripped).
 */
export function modelLabel(model?: string | null): string {
  let id = (model ?? '').trim();
  while (PROVIDER_PREFIX.test(id)) id = id.replace(PROVIDER_PREFIX, '');
  if (!id) return '';
  const lower = id.toLowerCase();
  if (lower === 'jev-systemone') return 'Jev (Refract)';
  const jev = /^jev[-_ ]?(.*)$/.exec(lower);
  if (jev) return jev[1] ? `Jev ${jev[1]}` : 'Jev';
  const claude = /^claude[-_](sonnet|haiku|opus|fable)(?:[-_](.+))?$/.exec(lower);
  if (claude) {
    const family = claude[1][0].toUpperCase() + claude[1].slice(1);
    const parts = (claude[2] ?? '').split(/[-_]/).filter((p) => p && !/^\d{8}$/.test(p));
    const version = parts.every((p) => /^[\d.]+$/.test(p)) ? parts.join('.') : parts.join(' ');
    return version ? `${family} ${version}` : family;
  }
  return id;
}

/**
 * Slot ids are dotted ("overview.key_figure.1"), tags are dashed; the run's
 * slots.yaml is not here to join them. An id links when it, or a dotted prefix
 * of it, is a fiche tag once dots and underscores are dashes.
 */
export function makeFicheResolver(fiches: ComponentFiche[]): (id: string) => string | null {
  const tags = new Set(fiches.map((f) => f.tag));
  const dash = (s: string): string => s.replace(/[._]/g, '-');
  return (id) => {
    if (tags.has(id)) return id;
    const parts = id.split('.');
    for (let n = parts.length; n >= 2; n -= 1) {
      const candidate = dash(parts.slice(0, n).join('.'));
      if (tags.has(candidate)) return candidate;
    }
    return null;
  };
}

// ---------------------------------------------------------------------------
// Provenance of a figure: where it came from, and the filter that shows it
// ---------------------------------------------------------------------------

/** Where a figure came from: the catalog's rules, the AI, or a catalog figure the AI revised. */
export type Origin = 'catalog' | 'ai' | 'revised';

/** The shared filter of the page: which figures stay lit in every tab's grid. */
export type FilterKey = 'all' | 'ai' | 'revised' | 'jev' | 'aside';

export const FILTER_LABELS: Record<FilterKey, string> = {
  all: 'All',
  ai: 'AI',
  revised: 'Revised',
  jev: 'Jev',
  aside: 'Set aside',
};

/** What the filter reads off a figure or a set-aside row. */
export interface Filterable {
  origin: Origin;
  /** The decision model weighed it (a duel candidate or a usefulness judgement). */
  jev?: boolean;
  /** A set-aside row, not a figure on the dashboard. */
  aside?: boolean;
}

/** Does the figure stay lit under this filter? */
export function matchesFilter(filter: FilterKey, item: Filterable): boolean {
  switch (filter) {
    case 'ai':
      return item.origin === 'ai';
    case 'revised':
      return item.origin === 'revised';
    case 'jev':
      return !!item.jev;
    case 'aside':
      return !!item.aside;
    default:
      return true;
  }
}

export const ORIGIN_LABELS: Record<Origin, string> = {
  catalog: 'Catalog',
  ai: 'AI',
  revised: 'Catalog, revised by the AI',
};

/** One field of a figure the AI revised. */
export interface Revision {
  field: string;
  before: unknown;
  after: unknown;
}

const showValue = (v: unknown): string => {
  if (v == null || v === '') return 'none';
  if (typeof v === 'string') return v;
  if (typeof v === 'number' || typeof v === 'boolean') return String(v);
  if (Array.isArray(v)) return v.map(showValue).join(', ');
  return JSON.stringify(v);
};

/** "colour: none → likelihood", for the first `max` changes, then "+2 more". */
export function revisionLine(revisions: Revision[], max = 2): string {
  // The title is last: the tile already shows the new one, the colour or mark is the news.
  const shown = [...revisions]
    .sort((a, b) => Number(a.field === 'title') - Number(b.field === 'title'))
    .slice(0, max)
    .map((r) => `${r.field.replace(/_/g, ' ')}: ${showValue(r.before)} → ${showValue(r.after)}`);
  const rest = revisions.length - shown.length;
  return rest > 0 ? `${shown.join('; ')}; +${rest} more` : shown.join('; ');
}

/** The `changes` object of a revision ({field: {before, after}}) as a list. */
export function readChanges(changes: unknown): Revision[] {
  if (!changes || typeof changes !== 'object' || Array.isArray(changes)) return [];
  return Object.entries(changes as Record<string, unknown>).map(([field, raw]) => {
    const r = raw && typeof raw === 'object' && !Array.isArray(raw) ? (raw as Record<string, unknown>) : {};
    return { field, before: r.before, after: r.after };
  });
}
