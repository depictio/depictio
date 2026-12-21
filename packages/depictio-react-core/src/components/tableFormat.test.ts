import { describe, expect, it } from 'vitest';

import {
  barWidthPercent,
  cellFormatStyle,
  formatSummaryValue,
  fraction,
  hasTableFormat,
  matchingRuleColor,
  ruleColors,
  ruleMatches,
  rowFormatStyle,
  scaleBackground,
  summaryRowData,
  type FormatRuleSpec,
  effectiveFormat,
  barLayout,
  binColor,
  columnAccent,
  cellKinds,
  columnStatsFromRows,
  divergingMidpoint,
  effectiveStat,
  histogramBin,
  matchingRuleIcon,
  needsCellRenderer,
  normalizeColumn,
  numberList,
  pillColor,
  sparklinePoints,
  suggestFormat,
} from './tableFormat';

const rule = (r: Partial<FormatRuleSpec>): FormatRuleSpec => ({
  column: 'x',
  operator: '>',
  value: 1,
  color: 'red',
  ...r,
});

describe('ruleMatches', () => {
  it.each([
    ['>', 2, 3, true],
    ['>', 3, 3, false],
    ['>=', 3, 3, true],
    ['<', 3, 4, false],
    ['<', 3, 2, true],
    ['<=', 3, 3, true],
    ['==', 3, 3, true],
    ['==', 3, '3', true],
    ['!=', 3, 4, true],
    ['!=', 3, 3, false],
  ] as const)('%s %s on %s is %s', (operator, limit, cell, expected) => {
    expect(ruleMatches(rule({ operator, value: limit }), cell)).toBe(expected);
  });

  it('between is inclusive at both ends', () => {
    const r = rule({ operator: 'between', value: [1, 2] });
    expect([0.99, 1, 1.5, 2, 2.01].map((v) => ruleMatches(r, v))).toEqual([
      false,
      true,
      true,
      true,
      false,
    ]);
  });

  it('compares text for == and !=, never for ordering', () => {
    expect(ruleMatches(rule({ operator: '==', value: 'setosa' }), 'setosa')).toBe(true);
    expect(ruleMatches(rule({ operator: '!=', value: 'setosa' }), 'virginica')).toBe(true);
    expect(ruleMatches(rule({ operator: '>', value: 1 }), 'text')).toBe(false);
  });

  it('a missing value matches nothing, not even !=', () => {
    for (const operator of ['>', '<', '>=', '<=', '==', '!='] as const) {
      expect(ruleMatches(rule({ operator, value: 1 }), null)).toBe(false);
      expect(ruleMatches(rule({ operator, value: 1 }), undefined)).toBe(false);
    }
    expect(ruleMatches(rule({ operator: 'between', value: [0, 9] }), null)).toBe(false);
  });

  it('numeric strings read as numbers; NaN and Infinity as no value', () => {
    expect(ruleMatches(rule({ operator: '>', value: 1 }), '2.5')).toBe(true);
    expect(ruleMatches(rule({ operator: '>', value: 1 }), Number.NaN)).toBe(false);
    expect(ruleMatches(rule({ operator: '>', value: 1 }), Number.POSITIVE_INFINITY)).toBe(false);
  });
});

describe('matchingRuleColor', () => {
  const rules = [
    rule({ column: 'a', operator: '>', value: 0, color: 'blue' }),
    rule({ column: 'a', operator: '>', value: 10, color: 'red' }),
    rule({ column: 'b', operator: '<', value: 5, color: 'teal', target: 'row' }),
  ];
  it('lets a later matching rule win', () => {
    expect(matchingRuleColor(rules, 'cell', { a: 11, b: 9 }, 'a')).toBe('red');
    expect(matchingRuleColor(rules, 'cell', { a: 5, b: 9 }, 'a')).toBe('blue');
    expect(matchingRuleColor(rules, 'cell', { a: -1, b: 9 }, 'a')).toBeNull();
  });
  it('keeps cell and row targets apart, and cell rules to their column', () => {
    expect(matchingRuleColor(rules, 'row', { a: 1, b: 1 })).toBe('teal');
    expect(matchingRuleColor(rules, 'cell', { a: 1, b: 1 }, 'b')).toBeNull();
  });
});

describe('bar width and scale', () => {
  const stat = { min: 10, max: 30 };
  it('places a value between min and max', () => {
    expect(fraction(10, stat)).toBe(0);
    expect(fraction(20, stat)).toBe(0.5);
    expect(fraction(30, stat)).toBe(1);
    expect(barWidthPercent(25, stat)).toBe(75);
  });
  it('clamps, and gives a one-value range a full bar', () => {
    expect(fraction(99, stat)).toBe(1);
    expect(fraction(-5, stat)).toBe(0);
    expect(fraction(7, { min: 7, max: 7 })).toBe(1);
  });
  it('has no place for a missing value or range', () => {
    expect(fraction(null, stat)).toBeNull();
    expect(fraction('abc', stat)).toBeNull();
    expect(fraction(5, undefined)).toBeNull();
    expect(fraction(5, { min: null, max: null })).toBeNull();
  });
  it('tints with Mantine variables only, strongest at the ends of a diverging scale', () => {
    const low = scaleBackground(10, stat, 'diverging')!;
    const mid = scaleBackground(20, stat, 'diverging')!;
    const high = scaleBackground(30, stat, 'diverging')!;
    expect(low).toContain('--mantine-color-blue-6');
    expect(high).toContain('--mantine-color-orange-6');
    const pct = (s: string) => Number(/ (\d+)%,/.exec(s)![1]);
    expect(pct(low)).toBeGreaterThan(pct(mid));
    expect(pct(high)).toBeGreaterThan(pct(mid));
    expect(scaleBackground(10, stat, 'sequential')).toContain('--mantine-primary-color-filled');
    for (const css of [low, mid, high]) expect(css).not.toMatch(/#[0-9a-f]{3,8}\b|rgba?\(/i);
  });
});

describe('cell and row styles', () => {
  const stat = { min: 0, max: 100 };
  it('is undefined when nothing applies', () => {
    expect(
      cellFormatStyle({
        column: 'x',
        value: 1,
        row: { x: 1 },
        format: undefined,
        stat: undefined,
        rules: [],
      }),
    ).toBeUndefined();
  });
  it('leaves the bar to the renderer, and a rule overrides the scale tint', () => {
    const style = cellFormatStyle({
      column: 'x',
      value: 50,
      row: { x: 50 },
      format: { bar: true, scale: 'sequential' },
      stat,
      rules: [rule({ operator: '>', value: 40, color: 'red' })],
    })!;
    expect(style.backgroundImage).toBeUndefined();
    expect(style.backgroundColor).toBe('var(--mantine-color-red-light)');
    expect(style.color).toBe('var(--mantine-color-red-light-color)');
  });
  it('colours a whole row from a row rule', () => {
    const rules = [rule({ column: 'x', operator: '<', value: 5, color: 'orange', target: 'row' })];
    expect(rowFormatStyle(rules, { x: 1 })).toEqual({
      backgroundColor: 'var(--mantine-color-orange-light)',
      color: 'var(--mantine-color-orange-light-color)',
    });
    expect(rowFormatStyle(rules, { x: 9 })).toBeUndefined();
  });
  it('falls back to gray for a colour the palette does not hold', () => {
    expect(ruleColors('chartreuse').background).toBe('var(--mantine-color-gray-light)');
  });
});

describe('summary row', () => {
  const order = ['name', 'a', 'b'];
  it('labels the first column "Total" when every function is a sum', () => {
    expect(summaryRowData({ a: 3, b: 4 }, { a: 'sum', b: 'sum' }, order)).toEqual({
      name: 'Total',
      a: 3,
      b: 4,
    });
  });
  it('names the function when there is one, "Summary" when they differ', () => {
    expect(summaryRowData({ a: 3 }, { a: 'mean' }, order)?.name).toBe('mean');
    expect(summaryRowData({ a: 3, b: 4 }, { a: 'sum', b: 'max' }, order)?.name).toBe('Summary');
  });
  it('keeps the first column for its own value, and skips hidden columns', () => {
    expect(summaryRowData({ name: 7, a: 3 }, { name: 'count', a: 'sum' }, order)).toEqual({
      name: 7,
      a: 3,
    });
    expect(summaryRowData({ gone: 1 }, { gone: 'sum' }, order)).toBeNull();
  });
  it('is absent without a summary', () => {
    expect(summaryRowData(undefined, { a: 'sum' }, order)).toBeNull();
    expect(summaryRowData({}, {}, order)).toBeNull();
  });
  it('shows a missing aggregate as empty and rounds the rest', () => {
    expect(formatSummaryValue(null)).toBe('');
    expect(formatSummaryValue(1234567)).toBe('1,234,567');
    expect(formatSummaryValue(3.14159265)).toBe('3.142');
  });
});

describe('hasTableFormat', () => {
  it('is false for empty or absent keys', () => {
    expect(hasTableFormat({})).toBe(false);
    expect(hasTableFormat({ columns_format: {}, format_rules: [], summary_row: {} })).toBe(false);
    expect(hasTableFormat({ summary_row: { a: 'sum' } })).toBe(true);
  });
});

describe('effectiveFormat', () => {
  const live = { format_rules: [{ column: 'a', operator: '>' as const, value: 1, color: 'red' }] };

  it('uses the response spec when there is one', () => {
    const past = { summary_row: { a: 'sum' as const } };
    expect(effectiveFormat({ format: past }, live)).toBe(past);
  });

  it('treats an empty spec as the answer, clearing the live formatting', () => {
    expect(effectiveFormat({ format: {} }, live)).toEqual({});
  });

  it('falls back to the metadata only when the response carries none', () => {
    expect(effectiveFormat({}, live)).toBe(live);
    expect(effectiveFormat(undefined, live)).toBe(live);
  });
});

describe('richer cell displays', () => {
  const stat = { min: 0, max: 10 };

  it('reads bar and display together, display winning', () => {
    expect(cellKinds({ bar: true }).bar).toBe('bar');
    expect(cellKinds({ bar: true, display: 'gradient_bar' }).bar).toBe('gradient_bar');
    expect(cellKinds({ display: 'scale' }).scale).toBe('sequential');
    expect(cellKinds({ display: 'pills' }).pills).toBe(true);
    expect(cellKinds(undefined)).toEqual({ bar: null, scale: null, pills: false, sparkline: false });
  });

  it('a fixed domain replaces the data range', () => {
    expect(effectiveStat(stat, { domain: [2, 4] })).toEqual({ min: 2, max: 4 });
    expect(effectiveStat(stat, {})).toBe(stat);
    expect(barLayout('bar', 3, effectiveStat(stat, { domain: [2, 4] }), { domain: [2, 4] })?.width).toBe(50);
  });

  it('a plain bar is one solid colour, a gradient bar fades in along the range', () => {
    const plain = barLayout('bar', 5, stat, undefined)!;
    const grad = barLayout('gradient_bar', 5, stat, undefined)!;
    expect(plain.width).toBe(50);
    expect(plain.fill).not.toContain('linear-gradient');
    expect(grad.fill).toContain('linear-gradient');
    // The gradient is stretched over the whole track: a half bar shows half of it.
    expect(grad.fillSize).toBe(200);
    expect(barLayout('gradient_bar', 9, stat, undefined)?.fillSize).toBeCloseTo(111.1, 1);
  });

  it('a palette colours the bar, an unknown one is ignored', () => {
    expect(barLayout('bar', 5, stat, { palette: 'teal' })?.fill).toContain('--mantine-color-teal-6');
    expect(barLayout('bar', 5, stat, { palette: '#ff0000' })?.fill).not.toContain('#ff0000');
  });

  it('a diverging bar grows from the midpoint, blue below and orange above', () => {
    const range = { min: -10, max: 10 };
    expect(divergingMidpoint(range, undefined)).toBe(0);
    expect(divergingMidpoint({ min: 2, max: 6 }, undefined)).toBe(4);
    expect(divergingMidpoint(range, { midpoint: 5 })).toBe(5);
    const up = barLayout('diverging_bar', 5, range, undefined)!;
    expect(up.fill).toContain('orange');
    expect([up.left, up.width, up.axis]).toEqual([50, 25, 50]);
    const down = barLayout('diverging_bar', -5, range, undefined)!;
    expect(down.fill).toContain('blue');
    expect([down.left, down.width]).toEqual([25, 25]);
    expect(barLayout('diverging_bar', null, range, undefined)).toBeNull();
  });

  it('the header draws in the colours of the column cells', () => {
    const range = { min: 0, max: 10 };
    expect(binColor(3, 10, range, { display: 'bar', palette: 'grape' })).toContain('--mantine-color-grape-6');
    expect(binColor(0, 10, range, { display: 'scale', scale: 'diverging' })).toContain('blue');
    expect(binColor(9, 10, range, { display: 'scale', scale: 'diverging' })).toContain('orange');
    expect(binColor(0, 10, range, { display: 'diverging_bar' })).toContain('blue');
    expect(binColor(9, 10, range, { display: 'diverging_bar' })).toContain('orange');
    const pct = (c: string) => Number(/ (\d+)%,/.exec(c)![1]);
    expect(pct(binColor(9, 10, range, { display: 'gradient_bar' }))).toBeGreaterThan(
      pct(binColor(0, 10, range, { display: 'gradient_bar' })),
    );
  });

  it('a column has one accent: its palette, blue to orange when diverging, none for pills', () => {
    expect(columnAccent({ display: 'bar', palette: 'teal' })).toContain('teal');
    expect(columnAccent({ display: 'scale', scale: 'diverging' })).toContain('orange');
    expect(columnAccent({ display: 'pills' })).toBeNull();
    expect(columnAccent(undefined)).toBeNull();
  });

  it('pills keep their colour per value and never use a colour code', () => {
    expect(pillColor('setosa')).toBe(pillColor('setosa'));
    expect(pillColor('setosa')).toMatch(/^[a-z]+$/);
  });

  it('reads the numbers of a list cell', () => {
    expect(numberList([1, '2', null, 'x'])).toEqual([1, 2]);
    expect(numberList('[1, 2, 3]')).toEqual([1, 2, 3]);
    expect(numberList(null)).toEqual([]);
  });

  it('draws a sparkline only from two values', () => {
    expect(sparklinePoints([1], 40, 12)).toBe('');
    expect(sparklinePoints([0, 1], 40, 12).split(' ')).toHaveLength(2);
    expect(sparklinePoints([5, 5, 5], 40, 12)).toContain(',6');
  });

  it('a rule icon follows the last matching rule that has one', () => {
    const rules: FormatRuleSpec[] = [
      rule({ column: 'x', operator: '>', value: 1, icon: 'up' }),
      rule({ column: 'x', operator: '>', value: 5, icon: 'flag' }),
    ];
    expect(matchingRuleIcon(rules, { x: 3 }, 'x')).toBe('up');
    expect(matchingRuleIcon(rules, { x: 7 }, 'x')).toBe('flag');
    expect(matchingRuleIcon(rules, { x: 0 }, 'x')).toBeNull();
    expect(needsCellRenderer(undefined, rules, 'x')).toBe(true);
    expect(needsCellRenderer(undefined, rules, 'y')).toBe(false);
    expect(needsCellRenderer({ display: 'bar' }, undefined, 'x')).toBe(true);
    expect(needsCellRenderer({ display: 'sparkline' }, undefined, 'x')).toBe(true);
  });

  it('finds the histogram bin of a value, the maximum in the last', () => {
    const h = { min: 0, max: 10, hist: new Array(20).fill(1) };
    expect(histogramBin(0, h)).toBe(0);
    expect(histogramBin(10, h)).toBe(19);
    expect(histogramBin(5, h)).toBe(10);
    expect(histogramBin('x', h)).toBeNull();
    expect(histogramBin(1, { min: 3, max: 3, hist: [4, 0] })).toBe(0);
  });

  it('suggests a display per column type, never for other columns', () => {
    expect(
      suggestFormat([
        { field: 'a', numeric: true },
        { field: 'b', numeric: false, categorical: true },
        { field: 'c', numeric: false },
      ]),
    ).toEqual({ a: { display: 'bar', histogram: true }, b: { display: 'pills', histogram: true } });
  });
});

describe('columnStatsFromRows', () => {
  it('bins a numeric column over its own range, nulls left out', () => {
    const rows = [{ x: 0 }, { x: 10 }, { x: null }, { x: 5 }, { x: 'abc' }];
    const stat = columnStatsFromRows(rows, 'x', true);
    expect(stat.min).toBe(0);
    expect(stat.max).toBe(10);
    expect(stat.hist).toHaveLength(20);
    expect(stat.hist?.reduce((a, b) => a + b, 0)).toBe(3);
    expect(stat.hist?.[0]).toBe(1);
    expect(stat.hist?.[19]).toBe(1);
  });

  it('counts the most frequent categories, the rest as other', () => {
    const rows = Array.from({ length: 12 }, (_, i) => ({ g: `v${i % 10}` })).concat([{ g: 'v0' }]);
    const stat = columnStatsFromRows(rows, 'g', false);
    expect(stat.top).toHaveLength(8);
    expect(stat.top?.[0]).toEqual(['v0', 3]);
    expect(stat.total).toBe(13);
    expect((stat.other ?? 0) + (stat.top ?? []).reduce((n, [, c]) => n + c, 0)).toBe(13);
  });
});

describe('normalizeColumn', () => {
  it('keeps only options that are set and complete', () => {
    expect(normalizeColumn({ bar: false, scale: null, display: null, histogram: false })).toBeNull();
    expect(normalizeColumn(undefined)).toBeNull();
    expect(
      normalizeColumn({
        display: 'diverging_bar',
        histogram: true,
        palette: 'teal',
        domain: [0, 10],
        midpoint: 5,
      }),
    ).toEqual({ display: 'diverging_bar', histogram: true, palette: 'teal', domain: [0, 10], midpoint: 5 });
  });

  it('drops an unknown palette, an inverted or non-finite domain, a non-finite midpoint', () => {
    expect(
      normalizeColumn({ bar: true, palette: 'hotpink', domain: [5, 1], midpoint: Number.NaN }),
    ).toEqual({ bar: true });
    expect(normalizeColumn({ bar: true, domain: [0, Number.POSITIVE_INFINITY] })).toEqual({ bar: true });
  });
});
