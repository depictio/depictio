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
