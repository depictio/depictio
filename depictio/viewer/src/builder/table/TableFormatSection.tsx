/**
 * "Formatting" section of the table builder: a column list with a live mini
 * distribution each, a panel per column (how its cells are drawn, palette,
 * range, header distribution, summary), conditional rules and a one-click
 * "Suggest formatting". Edits `columns_format`, `format_rules` and
 * `summary_row` of the builder config; `buildMetadata` saves them through
 * `normalizeTableFormat`. Previews are drawn by the renderer's own helpers on
 * a sample of the collection's rows, so what the builder shows is what the
 * table draws.
 */
import React, { useEffect, useMemo, useState } from 'react';
import {
  ActionIcon,
  Badge,
  Button,
  ColorSwatch,
  Group,
  NumberInput,
  ScrollArea,
  SegmentedControl,
  Select,
  SimpleGrid,
  Stack,
  Switch,
  Text,
  TextInput,
  UnstyledButton,
} from '@mantine/core';
import { Icon } from '@iconify/react';
import {
  MiniDistribution,
  TABLE_FORMAT_COLORS,
  TABLE_FORMAT_OPERATORS,
  TABLE_SUMMARY_FUNCTIONS,
  TableCellBody,
  cellFormatStyle,
  cellKinds,
  columnStatsFromRows,
  fetchDataCollectionPreview,
  suggestFormat,
  type ColumnFormatSpec,
  type ColumnStat,
  type FormatRuleSpec,
  type TableCellDisplay,
  type TableFormatOperator,
  type TableRuleIcon,
  type TableSummaryFunction,
} from 'depictio-react-core';
import { useBuilderStore, type ColumnSpec } from '../store/useBuilderStore';
import { useBuilderPreviewFilters } from '../useBuilderPreviewFilters';
import { Field } from '../shared/BuilderSections';
import { isNumericColumnType, type TableFormatConfig } from './tableFormatConfig';

/** Rows sampled for the previews (the real table's stats come from the server). */
const SAMPLE_ROWS = 200;

type DisplayChoice = 'text' | TableCellDisplay;

interface DisplayCard {
  value: DisplayChoice;
  label: string;
  icon: string;
  hint: string;
  /** Which kinds of column may take it. */
  kinds: ReadonlyArray<'numeric' | 'category' | 'list'>;
}

const DISPLAY_CARDS: DisplayCard[] = [
  { value: 'text', label: 'Text', icon: 'mdi:format-text', hint: 'The value as is', kinds: ['numeric', 'category', 'list'] },
  { value: 'bar', label: 'Bar', icon: 'mdi:chart-bar', hint: 'A bar from the range\'s start', kinds: ['numeric'] },
  { value: 'gradient_bar', label: 'Gradient bar', icon: 'mdi:gradient-horizontal', hint: 'A bar fading along the scale', kinds: ['numeric'] },
  { value: 'diverging_bar', label: 'Diverging bar', icon: 'mdi:arrow-split-vertical', hint: 'A bar either side of a centre', kinds: ['numeric'] },
  { value: 'scale', label: 'Colour scale', icon: 'mdi:palette', hint: 'Cell tint by value', kinds: ['numeric'] },
  { value: 'pills', label: 'Pills', icon: 'mdi:tag-outline', hint: 'One colour per category', kinds: ['category'] },
  { value: 'sparkline', label: 'Sparkline', icon: 'mdi:chart-line-variant', hint: 'A list of numbers as a line', kinds: ['list'] },
];

const RULE_ICONS = [
  { value: '', label: 'No icon' },
  { value: 'up', label: 'Arrow up' },
  { value: 'down', label: 'Arrow down' },
  { value: 'flag', label: 'Flag' },
];

/** What kind of values a builder column holds, from its declared type. */
function columnKind(type: string | undefined): 'numeric' | 'category' | 'list' {
  if (isNumericColumnType(type)) return 'numeric';
  if (/list|array/i.test(type ?? '')) return 'list';
  return 'category';
}

/** The card a column's stored spec corresponds to. */
function activeDisplay(spec: ColumnFormatSpec | undefined): DisplayChoice {
  const k = cellKinds(spec);
  if (k.bar) return k.bar;
  if (k.scale) return 'scale';
  if (k.pills) return 'pills';
  if (k.sparkline) return 'sparkline';
  return 'text';
}

/** A spec with its drawing options replaced by one card's. */
function withDisplay(spec: ColumnFormatSpec | undefined, choice: DisplayChoice): ColumnFormatSpec {
  const next: ColumnFormatSpec = { ...spec, bar: false, scale: null, display: null };
  if (choice !== 'text') next.display = choice;
  return next;
}

const OPERATOR_LABELS: Record<TableFormatOperator, string> = {
  '>': '>  greater than',
  '<': '<  less than',
  '>=': '>=  at least',
  '<=': '<=  at most',
  '==': '==  equals',
  '!=': '!=  differs from',
  between: 'between (inclusive)',
};

/** The value a rule holds after its operator changes: kept when it still fits. */
function valueForOperator(
  operator: TableFormatOperator,
  value: FormatRuleSpec['value'],
): FormatRuleSpec['value'] {
  if (operator === 'between') return Array.isArray(value) ? value : [0, 0];
  if (Array.isArray(value)) return value[0] ?? 0;
  if (typeof value === 'string' && operator !== '==' && operator !== '!=') {
    const n = Number(value);
    return Number.isFinite(n) ? n : 0;
  }
  return value;
}

const RuleRow: React.FC<{
  rule: FormatRuleSpec;
  columns: { value: string; label: string }[];
  onChange: (next: FormatRuleSpec) => void;
  onRemove: () => void;
}> = ({ rule, columns, onChange, onRemove }) => {
  const textual = rule.operator === '==' || rule.operator === '!=';
  return (
    <Stack
      gap="xs"
      p="xs"
      style={{
        border: '1px solid var(--mantine-color-default-border)',
        borderRadius: 'var(--mantine-radius-sm)',
      }}
    >
      <Group gap="xs" wrap="nowrap" align="flex-end">
        <Select
          size="xs"
          label="Column"
          data={columns}
          value={rule.column || null}
          placeholder="Pick a column"
          searchable
          style={{ flex: 1, minWidth: 0 }}
          onChange={(v) => onChange({ ...rule, column: v ?? '' })}
        />
        <ActionIcon
          variant="subtle"
          color="red"
          aria-label="Remove rule"
          onClick={onRemove}
        >
          <Icon icon="mdi:close" width={16} />
        </ActionIcon>
      </Group>
      <Group gap="xs" wrap="nowrap" align="flex-end">
        <Select
          size="xs"
          label="When"
          data={TABLE_FORMAT_OPERATORS.map((o) => ({ value: o, label: OPERATOR_LABELS[o] }))}
          value={rule.operator}
          allowDeselect={false}
          style={{ flex: 1, minWidth: 0 }}
          onChange={(v) => {
            if (!v) return;
            const operator = v as TableFormatOperator;
            onChange({ ...rule, operator, value: valueForOperator(operator, rule.value) });
          }}
        />
        {rule.operator === 'between' ? (
          <>
            <NumberInput
              size="xs"
              label="From"
              style={{ width: 84 }}
              value={Array.isArray(rule.value) ? rule.value[0] : 0}
              onChange={(v) =>
                onChange({
                  ...rule,
                  value: [
                    typeof v === 'number' ? v : 0,
                    Array.isArray(rule.value) ? rule.value[1] : 0,
                  ],
                })
              }
            />
            <NumberInput
              size="xs"
              label="To"
              style={{ width: 84 }}
              value={Array.isArray(rule.value) ? rule.value[1] : 0}
              onChange={(v) =>
                onChange({
                  ...rule,
                  value: [
                    Array.isArray(rule.value) ? rule.value[0] : 0,
                    typeof v === 'number' ? v : 0,
                  ],
                })
              }
            />
          </>
        ) : textual ? (
          <TextInput
            size="xs"
            label="Value"
            style={{ width: 120 }}
            value={Array.isArray(rule.value) ? '' : String(rule.value ?? '')}
            onChange={(e) => onChange({ ...rule, value: e.currentTarget.value })}
          />
        ) : (
          <NumberInput
            size="xs"
            label="Value"
            style={{ width: 120 }}
            value={typeof rule.value === 'number' ? rule.value : ''}
            onChange={(v) => onChange({ ...rule, value: typeof v === 'number' ? v : '' })}
          />
        )}
      </Group>
      <Group gap="xs" wrap="nowrap" align="flex-end">
        <Select
          size="xs"
          label="Colour"
          data={TABLE_FORMAT_COLORS.map((c) => ({ value: c, label: c }))}
          value={rule.color}
          allowDeselect={false}
          style={{ flex: 1, minWidth: 0 }}
          leftSection={<ColorSwatch size={12} color={`var(--mantine-color-${rule.color}-filled)`} />}
          renderOption={({ option }) => (
            <Group gap="xs" wrap="nowrap">
              <ColorSwatch size={12} color={`var(--mantine-color-${option.value}-filled)`} />
              <Text size="xs">{option.label}</Text>
            </Group>
          )}
          onChange={(v) => v && onChange({ ...rule, color: v })}
        />
        <SegmentedControl
          size="xs"
          value={rule.target ?? 'cell'}
          data={[
            { value: 'cell', label: 'Cell' },
            { value: 'row', label: 'Whole row' },
          ]}
          onChange={(v) => onChange({ ...rule, target: v as 'cell' | 'row' })}
        />
      </Group>
      <Select
        size="xs"
        label="Icon in the cell"
        data={RULE_ICONS}
        value={rule.icon ?? ''}
        allowDeselect={false}
        onChange={(v) => onChange({ ...rule, icon: (v || null) as TableRuleIcon | null })}
      />
    </Stack>
  );
};

/** A real cell of the column, drawn with the renderer's own helpers. */
const SampleCell: React.FC<{
  column: string;
  row: Record<string, unknown>;
  spec: ColumnFormatSpec | undefined;
  stat: ColumnStat | undefined;
  rules: FormatRuleSpec[];
}> = ({ column, row, spec, stat, rules }) => {
  const value = row[column];
  const style = cellFormatStyle({ column, value, row, format: spec, stat, rules });
  return (
    <div
      data-testid="table-format-sample-cell"
      style={{
        ...style,
        position: 'relative',
        overflow: 'hidden',
        padding: '2px 8px',
        minWidth: 72,
        fontSize: 'var(--mantine-font-size-xs)',
        borderRadius: 'var(--mantine-radius-xs)',
      }}
    >
      <TableCellBody value={value} format={spec} stat={stat} />
    </div>
  );
};

const ColumnPanel: React.FC<{
  column: ColumnSpec;
  spec: ColumnFormatSpec | undefined;
  stat: ColumnStat | undefined;
  rows: Array<Record<string, unknown>>;
  rules: FormatRuleSpec[];
  summary: TableSummaryFunction | undefined;
  onSpec: (next: ColumnFormatSpec) => void;
  onSummary: (fn: string | null) => void;
}> = ({ column, spec, stat, rows, rules, summary, onSpec, onSummary }) => {
  const kind = columnKind(column.type);
  const active = activeDisplay(spec);
  const k = cellKinds(spec);
  const diverging = k.bar === 'diverging_bar' || k.scale === 'diverging';
  const coloured = active !== 'text' && active !== 'sparkline';
  const fixed = Array.isArray(spec?.domain);
  const samples = rows.slice(0, 3);
  const patch = (p: Partial<ColumnFormatSpec>) => onSpec({ ...spec, ...p });

  return (
    <Stack gap="sm" data-testid="table-format-column-panel">
      <Group justify="space-between" wrap="nowrap">
        <Text fw={600} size="sm" truncate>
          {column.name}
        </Text>
        <Badge variant="light" size="sm">
          {column.type || kind}
        </Badge>
      </Group>

      <Field label="Cells" description="How the column's values are drawn.">
        <SimpleGrid cols={{ base: 2, sm: 3 }} spacing="xs">
          {DISPLAY_CARDS.filter((c) => c.kinds.includes(kind)).map((c) => {
            const on = active === c.value;
            return (
              <UnstyledButton
                key={c.value}
                aria-pressed={on}
                aria-label={`Show ${column.name} as ${c.label}`}
                data-testid={`table-format-display-${c.value}`}
                onClick={() => onSpec(withDisplay(spec, c.value))}
                p="xs"
                style={{
                  border: `1px solid ${
                    on ? 'var(--mantine-primary-color-filled)' : 'var(--mantine-color-default-border)'
                  }`,
                  background: on ? 'var(--mantine-primary-color-light)' : undefined,
                  borderRadius: 'var(--mantine-radius-sm)',
                }}
              >
                <Group gap={6} wrap="nowrap">
                  <Icon icon={c.icon} width={16} />
                  <Text size="xs" fw={on ? 600 : 500}>
                    {c.label}
                  </Text>
                </Group>
                <Text size="xs" c="dimmed" lh={1.3} mt={2}>
                  {c.hint}
                </Text>
              </UnstyledButton>
            );
          })}
        </SimpleGrid>
      </Field>

      {coloured && (
        <Group gap="xs" wrap="nowrap" align="flex-end">
          <Select
            size="xs"
            label="Colour"
            data={[
              { value: '', label: 'Theme colour' },
              ...TABLE_FORMAT_COLORS.map((c) => ({ value: c, label: c })),
            ]}
            value={spec?.palette ?? ''}
            allowDeselect={false}
            style={{ flex: 1, minWidth: 0 }}
            leftSection={
              <ColorSwatch
                size={12}
                color={
                  spec?.palette
                    ? `var(--mantine-color-${spec.palette}-filled)`
                    : 'var(--mantine-primary-color-filled)'
                }
              />
            }
            onChange={(v) => patch({ palette: v || null })}
          />
          {k.scale && (
            <Select
              size="xs"
              label="Scale"
              data={[
                { value: 'sequential', label: 'Sequential' },
                { value: 'diverging', label: 'Diverging' },
              ]}
              value={k.scale}
              allowDeselect={false}
              w={120}
              onChange={(v) => patch({ scale: (v || null) as ColumnFormatSpec['scale'] })}
            />
          )}
        </Group>
      )}

      {coloured && (
        <Stack gap={6}>
          <Switch
            size="xs"
            label="Fixed range"
            description="Draw against a chosen min and max instead of the data's."
            checked={fixed}
            onChange={(e) =>
              patch({
                domain: e.currentTarget.checked ? [stat?.min ?? 0, stat?.max ?? 1] : null,
              })
            }
          />
          {fixed && spec?.domain && (
            <Group gap="xs" wrap="nowrap">
              <NumberInput
                size="xs"
                label="Min"
                value={spec.domain[0]}
                onChange={(v) =>
                  typeof v === 'number' && patch({ domain: [v, spec.domain![1]] })
                }
              />
              <NumberInput
                size="xs"
                label="Max"
                value={spec.domain[1]}
                onChange={(v) =>
                  typeof v === 'number' && patch({ domain: [spec.domain![0], v] })
                }
              />
            </Group>
          )}
          {diverging && (
            <NumberInput
              size="xs"
              label="Centre"
              description="Where the bar or scale turns around. Empty: 0 when the range spans it, else the middle."
              value={typeof spec?.midpoint === 'number' ? spec.midpoint : ''}
              onChange={(v) => patch({ midpoint: typeof v === 'number' ? v : null })}
            />
          )}
        </Stack>
      )}

      {kind !== 'list' && (
        <Switch
          size="xs"
          label="Distribution in the header"
          description={
            kind === 'numeric'
              ? 'A histogram over the filtered rows; hover a row to see where it falls.'
              : 'The most frequent values over the filtered rows.'
          }
          checked={Boolean(spec?.histogram)}
          onChange={(e) => patch({ histogram: e.currentTarget.checked })}
        />
      )}

      <Select
        size="xs"
        label="Pinned summary"
        data={TABLE_SUMMARY_FUNCTIONS.filter((fn) => kind === 'numeric' || fn === 'count').map(
          (fn) => ({ value: fn, label: fn }),
        )}
        clearable
        placeholder="None"
        disabled={kind === 'list'}
        value={summary ?? null}
        onChange={onSummary}
      />

      {samples.length > 0 && (
        <Field label="Preview" description={`${rows.length} sampled rows`}>
          <Stack gap={4}>
            {stat && (spec?.histogram || kind !== 'list') && (stat.hist || stat.top) && (
              <div style={{ width: 160 }}>
                <MiniDistribution stat={stat} format={spec} height={32} />
              </div>
            )}
            <Group gap="xs">
              {samples.map((row, i) => (
                // eslint-disable-next-line react/no-array-index-key
                <SampleCell key={i} column={column.name} row={row} spec={spec} stat={stat} rules={rules} />
              ))}
            </Group>
          </Stack>
        </Field>
      )}
    </Stack>
  );
};

const TableFormatSection: React.FC = () => {
  const cols = useBuilderStore((s) => s.cols);
  const dcId = useBuilderStore((s) => s.dcId);
  const config = useBuilderStore((s) => s.config) as TableFormatConfig;
  const patchConfig = useBuilderStore((s) => s.patchConfig);
  const previewFilters = useBuilderPreviewFilters();
  const filterKey = JSON.stringify(previewFilters);

  const columnsFormat = config.columns_format ?? {};
  const rules = config.format_rules ?? [];
  const summaryRow = config.summary_row ?? {};
  const columnOptions = cols.map((c) => ({ value: c.name, label: c.name }));

  const [selected, setSelected] = useState<string | null>(null);
  const [rows, setRows] = useState<Array<Record<string, unknown>>>([]);

  // A sample of the collection to draw previews from. The table itself asks
  // the server for stats over every filtered row; a failure here only means
  // the previews stay empty.
  useEffect(() => {
    if (!dcId) {
      setRows([]);
      return undefined;
    }
    let cancelled = false;
    fetchDataCollectionPreview(dcId, SAMPLE_ROWS, previewFilters)
      .then((res) => {
        if (!cancelled) setRows(res.rows);
      })
      .catch(() => {
        if (!cancelled) setRows([]);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dcId, filterKey]);

  const stats = useMemo(() => {
    const out: Record<string, ColumnStat> = {};
    if (rows.length === 0) return out;
    for (const c of cols) {
      const kind = columnKind(c.type);
      if (kind === 'list') continue;
      out[c.name] = columnStatsFromRows(rows, c.name, kind === 'numeric');
    }
    return out;
  }, [rows, cols]);

  const current = cols.find((c) => c.name === selected) ?? cols[0];

  const setColumn = (name: string, next: ColumnFormatSpec) =>
    patchConfig({ columns_format: { ...columnsFormat, [name]: next } });

  const patchSummary = (name: string, fn: string | null) => {
    const next = { ...summaryRow };
    if (fn) next[name] = fn as TableSummaryFunction;
    else delete next[name];
    patchConfig({ summary_row: next });
  };

  const patchRule = (i: number, next: FormatRuleSpec) =>
    patchConfig({ format_rules: rules.map((r, j) => (j === i ? next : r)) });

  // Suggested, never applied behind the author's back: a click merges the
  // defaults under what the author already chose.
  const suggested = suggestFormat(
    cols.map((c) => ({
      field: c.name,
      numeric: columnKind(c.type) === 'numeric',
      categorical: columnKind(c.type) === 'category',
    })),
  );
  const suggestable = Object.keys(suggested).some((name) => !columnsFormat[name]);

  return (
    <Stack gap="md" data-testid="table-format-section">
      <Group justify="space-between" align="flex-start" wrap="nowrap">
        <Text size="xs" c="dimmed" style={{ flex: 1 }}>
          Draw cells as bars, scales or pills, and put each column's distribution in its header.
          Pick a column to set it up.
        </Text>
        <Button
          size="xs"
          variant="light"
          leftSection={<Icon icon="mdi:auto-fix" width={14} />}
          disabled={!suggestable}
          data-testid="table-format-suggest"
          onClick={() => {
            const next = { ...columnsFormat };
            for (const [name, spec] of Object.entries(suggested)) {
              if (!next[name]) next[name] = spec;
            }
            patchConfig({ columns_format: next });
          }}
        >
          Suggest formatting
        </Button>
      </Group>

      <Group align="flex-start" gap="md" wrap="nowrap">
        <ScrollArea h={Math.min(360, 40 + cols.length * 44)} w={220} type="auto" offsetScrollbars>
          <Stack gap={4} data-testid="table-format-columns">
            {cols.map((c) => {
              const spec = columnsFormat[c.name];
              const on = current?.name === c.name;
              const display = activeDisplay(spec);
              const stat = stats[c.name];
              return (
                <UnstyledButton
                  key={c.name}
                  data-testid={`table-format-column-${c.name}`}
                  aria-pressed={on}
                  onClick={() => setSelected(c.name)}
                  px="xs"
                  py={4}
                  style={{
                    border: `1px solid ${
                      on ? 'var(--mantine-primary-color-filled)' : 'var(--mantine-color-default-border)'
                    }`,
                    background: on ? 'var(--mantine-primary-color-light)' : undefined,
                    borderRadius: 'var(--mantine-radius-sm)',
                  }}
                >
                  <Group justify="space-between" wrap="nowrap" gap="xs">
                    <Text size="xs" fw={on ? 600 : 500} truncate style={{ minWidth: 0 }}>
                      {c.name}
                    </Text>
                    {(display !== 'text' || spec?.histogram) && (
                      <Badge size="xs" variant="light">
                        {display !== 'text' ? display.replace('_', ' ') : 'header'}
                      </Badge>
                    )}
                  </Group>
                  {spec?.histogram && stat && (
                    <div style={{ width: '100%', marginTop: 2 }}>
                      <MiniDistribution stat={stat} format={spec} height={14} />
                    </div>
                  )}
                </UnstyledButton>
              );
            })}
          </Stack>
        </ScrollArea>
        <div style={{ flex: 1, minWidth: 0 }}>
          {current && (
            <ColumnPanel
              column={current}
              spec={columnsFormat[current.name]}
              stat={stats[current.name]}
              rows={rows}
              rules={rules}
              summary={summaryRow[current.name]}
              onSpec={(next) => setColumn(current.name, next)}
              onSummary={(fn) => patchSummary(current.name, fn)}
            />
          )}
        </div>
      </Group>

      <Field
        label="Rules"
        description="Colour a cell, or the whole row, when a column meets a condition, and mark it with an icon. When several rules match, the last one wins."
      >
        <Stack gap="xs">
          {rules.map((rule, i) => (
            <RuleRow
              // Rules have no id; their position is the identity while editing.
              // eslint-disable-next-line react/no-array-index-key
              key={i}
              rule={rule}
              columns={columnOptions}
              onChange={(next) => patchRule(i, next)}
              onRemove={() => patchConfig({ format_rules: rules.filter((_, j) => j !== i) })}
            />
          ))}
          <Button
            size="xs"
            variant="light"
            leftSection={<Icon icon="mdi:plus" width={14} />}
            disabled={cols.length === 0}
            onClick={() => {
              const numeric = cols.find((c) => isNumericColumnType(c.type)) ?? cols[0];
              patchConfig({
                format_rules: [
                  ...rules,
                  {
                    column: numeric?.name ?? '',
                    operator: '>',
                    value: 0,
                    color: 'red',
                    target: 'cell',
                  },
                ],
              });
            }}
          >
            Add a rule
          </Button>
        </Stack>
      </Field>
    </Stack>
  );
};

export default TableFormatSection;
