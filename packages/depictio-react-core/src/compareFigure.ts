/**
 * "Compare by this label" (#1376): a temporary figure of one measure across a
 * session label. The label becomes the groups of the request; the server draws
 * the figure from a closed list of types (`services/figure/compare.py`) and
 * nothing is stored, so the dashboard never changes.
 */
import { distinctLabels } from './annotationGroups';
import { isNumericSpecType } from './components/advanced_viz/parallel_coordinates/axisSelection';
import type { AnnotationColumn } from './sessionAnnotations';

import type { CompareType } from './api';

export type { CompareType };

/** The types the server draws, as the picker lists them. */
export const COMPARE_TYPES: ReadonlyArray<{ value: CompareType; label: string; needsMeasure: boolean }> = [
  { value: 'box', label: 'Box', needsMeasure: true },
  { value: 'violin', label: 'Violin', needsMeasure: true },
  { value: 'bar', label: 'Bar (mean ± sd)', needsMeasure: true },
  { value: 'count', label: 'Count', needsMeasure: false },
];

export interface CompareGroup {
  name: string;
  column_name: string;
  values: string[];
  color: string;
  dc_id: string;
}

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

/** One group per distinct label of `column`, keyed on its key column. */
export function compareGroups(column: AnnotationColumn, palette: readonly string[]): CompareGroup[] {
  const keys = new Map<string, string[]>();
  for (const [key, label] of Object.entries(column.values)) {
    if (!label) continue;
    keys.set(label, [...(keys.get(label) ?? []), key]);
  }
  return distinctLabels(column).map((label, i) => ({
    name: label,
    column_name: column.keyColumn,
    values: (keys.get(label) ?? []).sort(collator.compare),
    color: palette[i % palette.length],
    dc_id: column.dcId,
  }));
}

/** The numeric columns of a `/deltatables/specs` answer (list or dict shape). */
export function numericMeasures(specs: unknown): string[] {
  if (Array.isArray(specs)) {
    return (specs as Array<{ name?: string; type?: string | null }>)
      .filter((s) => s?.name && isNumericSpecType(s.type))
      .map((s) => s.name as string);
  }
  if (specs && typeof specs === 'object') {
    return Object.entries(specs as Record<string, { type?: string | null }>)
      .filter(([, s]) => isNumericSpecType(s?.type))
      .map(([name]) => name);
  }
  return [];
}
