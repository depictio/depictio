/**
 * What the table builder stores for column formatting, and what it saves.
 *
 * The form edits `columns_format`, `format_rules` and `summary_row` freely
 * (half-typed rules, a column with both switches off); `normalizeTableFormat`
 * turns that into the document's keys: only what is complete, and nothing at
 * all (the key left out) when the tile has no formatting, so a plain table's
 * document stays the one it always was.
 */
import { normalizeColumn } from 'depictio-react-core';
import type {
  ColumnFormatSpec,
  FormatRuleSpec,
  TableCellDisplay,
  TableSummaryFunction,
} from 'depictio-react-core';

/** Displays a numeric column can take; pills are for categories, sparklines for lists. */
export const NUMERIC_DISPLAYS: readonly TableCellDisplay[] = [
  'bar',
  'gradient_bar',
  'diverging_bar',
  'scale',
];

export interface TableFormatConfig {
  columns_format?: Record<string, ColumnFormatSpec>;
  format_rules?: FormatRuleSpec[];
  summary_row?: Record<string, TableSummaryFunction>;
}

/** Builder column types the server treats as numeric (bars, colour scale, sum...). */
export function isNumericColumnType(type: string | undefined): boolean {
  return /int|float|double|number|numeric/i.test(type ?? '');
}

function completeRule(rule: FormatRuleSpec): (FormatRuleSpec & { target: 'cell' | 'row' }) | null {
  if (!rule.column) return null;
  const target: 'cell' | 'row' = rule.target === 'row' ? 'row' : 'cell';
  const base = {
    column: rule.column,
    operator: rule.operator,
    color: rule.color,
    target,
    ...(rule.icon ? { icon: rule.icon } : {}),
  };
  const { value } = rule;
  if (rule.operator === 'between') {
    if (!Array.isArray(value) || value.length !== 2) return null;
    const [a, b] = value;
    if (!Number.isFinite(a) || !Number.isFinite(b)) return null;
    return { ...base, value: [Math.min(a, b), Math.max(a, b)] };
  }
  if (Array.isArray(value)) return null;
  if (rule.operator === '==' || rule.operator === '!=') {
    if (typeof value === 'number') return Number.isFinite(value) ? { ...base, value } : null;
    const text = String(value ?? '').trim();
    if (text === '') return null;
    const asNumber = Number(text);
    return { ...base, value: Number.isFinite(asNumber) ? asNumber : text };
  }
  return typeof value === 'number' && Number.isFinite(value) ? { ...base, value } : null;
}

/** The three document keys, each `undefined` when it holds nothing. */
export function normalizeTableFormat(config: TableFormatConfig): {
  columns_format: Record<string, ColumnFormatSpec> | undefined;
  format_rules: (FormatRuleSpec & { target: 'cell' | 'row' })[] | undefined;
  summary_row: Record<string, TableSummaryFunction> | undefined;
} {
  const columnsFormat: Record<string, ColumnFormatSpec> = {};
  for (const [column, spec] of Object.entries(config.columns_format ?? {})) {
    const out = normalizeColumn(spec);
    if (out) columnsFormat[column] = out;
  }
  const rules = (config.format_rules ?? [])
    .map(completeRule)
    .filter((r): r is NonNullable<typeof r> => r !== null);
  const summary = Object.fromEntries(
    Object.entries(config.summary_row ?? {}).filter(([, fn]) => Boolean(fn)),
  );
  return {
    columns_format: Object.keys(columnsFormat).length ? columnsFormat : undefined,
    format_rules: rules.length ? rules : undefined,
    summary_row: Object.keys(summary).length ? summary : undefined,
  };
}
