import React from 'react';
import { Icon } from '@iconify/react';
import type { ICellRendererParams } from 'ag-grid-community';

import {
  cellKinds,
  effectiveStat,
  matchingRuleIcon,
  ruleColors,
  matchingRuleColor,
  type ColumnFormatSpec,
  type ColumnStat,
  type FormatRuleSpec,
  type TableRuleIcon,
} from './tableFormat';
import { DataBar, Pill, Sparkline } from './tableMiniCharts';

/** What a column's cell renderer reads on every paint, through refs: a change
 *  of spec repaints cells without replacing the column definitions (which would
 *  reset the reader's sort). */
export interface CellFormatContext {
  field: string;
  formatRef: React.MutableRefObject<{
    columns_format?: Record<string, ColumnFormatSpec>;
    format_rules?: FormatRuleSpec[];
    summary_row?: Record<string, string>;
  }>;
  /** The column's numbers (bars read its range). */
  statsRef?: React.MutableRefObject<Record<string, ColumnStat>>;
}

const RULE_ICONS: Record<TableRuleIcon, string> = {
  up: 'tabler:arrow-up',
  down: 'tabler:arrow-down',
  flag: 'tabler:flag',
};

const text = (v: unknown) => (v === null || v === undefined ? '' : String(v));

/** What a formatted cell shows for a value: a bar with the number beside it,
 *  a pill, a sparkline, or the plain text. Shared with the builder's samples. */
export const CellBody: React.FC<{
  value: unknown;
  format: ColumnFormatSpec | undefined;
  stat: ColumnStat | undefined;
}> = ({ value, format, stat }) => {
  const kinds = cellKinds(format);
  if (kinds.pills) return <Pill value={value} />;
  if (kinds.sparkline) return <Sparkline value={value} format={format} />;
  if (kinds.bar) {
    return (
      <DataBar
        kind={kinds.bar}
        value={value}
        display={text(value)}
        stat={effectiveStat(stat, format)}
        format={format}
      />
    );
  }
  return <>{text(value)}</>;
};

/**
 * Cells that are more than a styled number: data bars, category pills, an
 * inline sparkline for a list of numbers, and the small icon a rule puts next
 * to the value. Colour-scale tints stay cell styles (see `cellFormatStyle`).
 * The pinned summary row is drawn by it too, each value tagged with its
 * function ("mean", "sum", ...).
 */
export const FormattedCell: React.FC<
  ICellRendererParams & { ctx?: CellFormatContext }
> = ({ value, data, node, ctx }) => {
  if (!ctx) return <>{text(value)}</>;
  const spec = ctx.formatRef.current;
  if (node?.rowPinned) {
    const fn = spec.summary_row?.[ctx.field];
    if (!fn || value === null || value === undefined || value === '') return <>{text(value)}</>;
    return (
      <span className="depictio-summary-cell">
        <span className="depictio-summary-fn">{fn}</span>
        <span>{text(value)}</span>
      </span>
    );
  }
  const format = spec.columns_format?.[ctx.field];
  const row = data as Record<string, unknown> | undefined;
  const icon = matchingRuleIcon(spec.format_rules, row, ctx.field);
  const ruleColor = matchingRuleColor(spec.format_rules, 'cell', row, ctx.field);
  const body = <CellBody value={value} format={format} stat={ctx.statsRef?.current[ctx.field]} />;

  if (!icon) return body;
  const tone = ruleColor ? ruleColors(ruleColor).text : undefined;
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, minWidth: 0, width: '100%' }}>
      {body}
      <Icon
        icon={RULE_ICONS[icon]}
        width={14}
        height={14}
        data-testid="table-rule-icon"
        style={{ flex: '0 0 auto', color: tone }}
      />
    </span>
  );
};
