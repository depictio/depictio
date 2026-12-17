/**
 * The variables a text tile cites, listed for the builder's Variables panel:
 * each declared `values:` entry, each `{{param:KEY}}` and each
 * `{{legend:column}}` the text mentions, with its definition and the value the
 * bulk-compute pass computed for it. Pure, so it is tested without a DOM.
 */
import type { TextValueSpec } from '../api';
import { formatTextValue, splitPlaceholders } from './textValues';

export interface TextVariableRow {
  /** What the braces hold: `name`, `param:KEY` or `legend:column`. */
  key: string;
  kind: 'value' | 'param' | 'legend';
  /** Where the value comes from, in a few words. */
  definition: string;
  /** The value as the tile shows it; empty for a legend (a colour key). */
  value: string;
}

interface TextLike {
  title?: unknown;
  body?: unknown;
  values?: Record<string, TextValueSpec> | null;
}

export function listTextVariables(
  text: TextLike,
  live: Record<string, unknown> | null | undefined,
): TextVariableRow[] {
  const specs = text.values ?? {};
  const rows: TextVariableRow[] = [];
  const seen = new Set<string>();
  const add = (row: TextVariableRow) => {
    if (seen.has(row.key)) return;
    seen.add(row.key);
    rows.push(row);
  };

  for (const [key, spec] of Object.entries(specs)) {
    add({
      key,
      kind: 'value',
      definition: `${spec?.dc}.${spec?.column} · ${spec?.aggregation}`,
      value: formatTextValue(live?.[key], spec?.format),
    });
  }
  for (const source of [text.title, text.body]) {
    if (typeof source !== 'string') continue;
    for (const part of splitPlaceholders(source)) {
      if (part.type !== 'value' || seen.has(part.key)) continue;
      if (part.key.startsWith('legend:')) {
        add({
          key: part.key,
          kind: 'legend',
          definition: `Colour key of ${part.key.slice('legend:'.length)}`,
          value: '',
        });
      } else if (part.param) {
        add({
          key: part.key,
          kind: 'param',
          definition: `Run parameter ${part.key.slice('param:'.length)}`,
          value: formatTextValue(live?.[part.key]),
        });
      }
    }
  }
  return rows;
}
