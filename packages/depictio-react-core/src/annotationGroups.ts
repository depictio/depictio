/**
 * Selection groups derived from session annotations.
 *
 * One grouping source at a time (#1613): the active annotation column. Each
 * distinct non-empty label becomes one group
 * `{name: label, dcId: column.dcId, columnName: column.keyColumn, values: keys}`, so the Analysis
 * panel filters, colours and splits by it. Hand-made groups (lasso, table
 * selection) are labels of the "My selections" column (`mySelections.ts`), not
 * a second list next to it. A label keeps its colour and its filter toggle
 * across recomputations, and across a switch to another column and back
 * (`LabelStyles`, keyed by `labelGroupKey`).
 */

import {
  type AnnotationColumn,
  type DashboardAnnotations,
  MAX_SERVER_GROUPS,
} from './sessionAnnotations';
import { TAB10_PALETTE } from './colors';
import {
  type LabelStyles,
  labelGroupKey,
  nextGroupColor,
  type SelectionGroup,
  uniqueGroupName,
} from './selectionGroups';

/** The server's name for rows in no group (`OTHER_LABEL`); a group may not take it. */
const OTHER_LABEL = 'Other';

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

/** Distinct labels of a column, in natural order. */
export function distinctLabels(column: AnnotationColumn): string[] {
  return [...new Set(Object.values(column.values).filter((v) => v !== ''))].sort(collator.compare);
}

export type Budget = { ok: true } | { ok: false; reason: string };

/** Why a column cannot be the grouping source, or ok. Only the active column
 *  counts against the server's 24 groups: no other source is drawn beside it. */
export function annotationColumnBudget(column: AnnotationColumn): Budget {
  const labels = distinctLabels(column).length;
  if (labels === 0) return { ok: false, reason: 'This annotation has no labels yet.' };
  if (labels > MAX_SERVER_GROUPS) {
    return {
      ok: false,
      reason: `Charts show at most ${MAX_SERVER_GROUPS} groups: this annotation has ${labels} labels.`,
    };
  }
  return { ok: true };
}

/**
 * The full group list once `annotations` are applied to `groups`.
 * Pure: `now` stamps groups that did not exist before.
 */
export function deriveAnnotationGroups(
  annotations: DashboardAnnotations | null,
  groups: SelectionGroup[],
  palette: readonly string[] = TAB10_PALETTE,
  now: number = Date.now(),
  hiddenLabels: ReadonlySet<string> = new Set(),
  styles: LabelStyles = {},
): SelectionGroup[] {
  const column = annotations?.columns.find((c) => c.id === annotations.activeColumnId);
  if (!annotations || !column || !annotationColumnBudget(column).ok) return [];

  const previous = new Map(
    groups
      .filter((g) => g.annotationColumnId === column.id)
      .map((g) => [g.annotationLabel ?? g.name, g] as const),
  );
  const keysByLabel = new Map<string, string[]>();
  for (const [key, label] of Object.entries(column.values)) {
    if (!label) continue;
    const keys = keysByLabel.get(label) ?? [];
    keys.push(key);
    keysByLabel.set(label, keys);
  }

  const out: SelectionGroup[] = [];
  // A placeholder so no derived group is named like the server's "Other".
  const reserved = { id: '__other__', name: OTHER_LABEL } as SelectionGroup;
  for (const label of distinctLabels(column)) {
    // Removed from the analysis with its x: the label stays in the Metadata
    // panel, the group comes back when the column is picked again.
    if (hiddenLabels.has(labelGroupKey(column.id, label))) continue;
    const prev = previous.get(label);
    const remembered = styles[labelGroupKey(column.id, label)];
    const values = (keysByLabel.get(label) ?? []).sort(collator.compare);
    out.push({
      id: prev?.id ?? `annotation:${column.id}:${label}`,
      name: uniqueGroupName(label, [...out, reserved]),
      color: prev?.color ?? remembered?.color ?? nextGroupColor(out, palette),
      dcId: column.dcId,
      columnName: column.keyColumn,
      values,
      createdAt: prev?.createdAt ?? remembered?.createdAt ?? now,
      filterActive: prev?.filterActive ?? remembered?.filterActive ?? false,
      annotationColumnId: column.id,
      annotationLabel: label,
    });
  }
  return out;
}

/** Whether two group lists are the same, so a recomputation can keep the old array. */
export function sameGroups(a: SelectionGroup[], b: SelectionGroup[]): boolean {
  if (a.length !== b.length) return false;
  return a.every((g, i) => {
    const h = b[i];
    return (
      g.id === h.id &&
      g.name === h.name &&
      g.color === h.color &&
      g.dcId === h.dcId &&
      g.columnName === h.columnName &&
      g.filterActive === h.filterActive &&
      g.annotationColumnId === h.annotationColumnId &&
      g.annotationLabel === h.annotationLabel &&
      g.values.length === h.values.length &&
      g.values.every((v, j) => v === h.values[j])
    );
  });
}
