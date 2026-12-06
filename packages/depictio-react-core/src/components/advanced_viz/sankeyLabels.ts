/**
 * Text of a flow diagram: node labels that carry their total ("Europe · 9.2 k
 * M€"), the sentence a link says on hover ("Europe → Starting grant: 3.1 k M€
 * (34% of Europe)"), and the compact number format both share.
 *
 * Pure functions of the link arrays: the renderer feeds them what the worker
 * built and puts the result on the trace.
 */

export interface SankeyLinks {
  source: number[];
  target: number[];
  value: number[];
}

/** The unit a value label names in brackets: "Funding (M EUR)" gives "M€". */
export function valueUnit(valueLabel: string | null | undefined): string {
  const m = /\(([^()]+)\)\s*$/.exec(String(valueLabel ?? ''));
  if (!m) return '';
  return m[1]
    .trim()
    .replace(/\s*EUR$/i, '€')
    .replace(/\s*USD$/i, '$')
    .replace(/\s*GBP$/i, '£');
}

/** 9200 → "9.2 k", 1530000 → "1.5 M", 42 → "42", 0.31 → "0.31". */
export function compactNumber(v: number): string {
  if (!Number.isFinite(v)) return '—';
  const a = Math.abs(v);
  const scaled = (d: number, digits: number, suffix: string) =>
    `${Number((v / d).toFixed(digits))} ${suffix}`;
  if (a >= 1e9) return scaled(1e9, 1, 'G');
  if (a >= 1e6) return scaled(1e6, 1, 'M');
  if (a >= 1e3) return scaled(1e3, 1, 'k');
  if (a >= 100) return String(Math.round(v));
  if (a >= 10) return String(Number(v.toFixed(1)));
  return String(Number(v.toFixed(2)));
}

export type FlowFormat = 'raw' | 'fraction' | 'count';

// A unit that is a money symbol with a magnitude prefix: "M€" is millions of
// euros. The value is rolled into the unit on display ("8 300 M€" is "8.3 Md€")
// instead of stacking an SI prefix on top of it ("8.3 k M€").
const MONEY = /^(Md|[kMGB])?([\u20ac$\u00a3])$/;
const PREFIX_FACTOR: Record<string, number> = { '': 1, k: 1e3, M: 1e6, G: 1e9, B: 1e9, Md: 1e9 };

/** Scale steps by currency: the euro says "Md" for 1e9 (French), the others "B". */
function moneySteps(symbol: string): Array<[number, string]> {
  const billion = symbol === '\u20ac' ? 'Md' : 'B';
  return [
    [1e12, 'T'],
    [1e9, billion],
    [1e6, 'M'],
    [1e3, 'k'],
    [1, ''],
  ];
}

/** `{factor, symbol}` of a prefixed money unit ("M€" gives 1e6 and "€"), else null. */
export function parseMoneyUnit(unit: string): { factor: number; symbol: string } | null {
  const m = MONEY.exec(unit.trim());
  return m ? { factor: PREFIX_FACTOR[m[1] ?? ''], symbol: m[2] } : null;
}

function roundedBody(x: number): string {
  const a = Math.abs(x);
  if (a >= 100) return String(Math.round(x));
  return String(Number(x.toFixed(1)));
}

/** A value in a money unit, scaled so it reads in 1 to 999: 8300 "M€" gives "8.3 Md€". */
export function formatMoney(v: number, unit: string): string | null {
  const parsed = parseMoneyUnit(unit);
  if (!parsed) return null;
  const base = v * parsed.factor;
  const a = Math.abs(base);
  const steps = moneySteps(parsed.symbol);
  const [div, prefix] = steps.find(([d]) => a >= d) ?? steps[steps.length - 1];
  const body = a < 1 && a > 0 ? String(Number(base.toFixed(2))) : roundedBody(base / div);
  return `${body} ${prefix}${parsed.symbol}`;
}

/** A flow in the way the component says its values are: share, count or measure. */
export function formatFlow(v: number, format: FlowFormat, unit: string): string {
  if (!Number.isFinite(v)) return '\u2014';
  if (format === 'fraction') return `${Number((v * 100).toFixed(1))}%`;
  const money = unit ? formatMoney(v, unit) : null;
  if (money) return money;
  const body = compactNumber(v);
  return unit ? `${body} ${unit}` : body;
}

/** What flows through each node: the larger of what enters and what leaves. */
export function nodeTotals(links: SankeyLinks, nodeCount: number): number[] {
  const inflow = new Array<number>(nodeCount).fill(0);
  const outflow = new Array<number>(nodeCount).fill(0);
  links.value.forEach((raw, i) => {
    const v = Number(raw);
    if (!Number.isFinite(v)) return;
    outflow[links.source[i]] += v;
    inflow[links.target[i]] += v;
  });
  return inflow.map((x, i) => Math.max(x, outflow[i]));
}

/** `label` cut to `max` characters; the full text stays in the hover. */
export function shortLabel(label: string, max: number): string {
  const text = String(label);
  if (text.length <= max) return text;
  return `${text.slice(0, Math.max(1, max - 1)).trimEnd()}…`;
}

/** "Europe · 9.2 k M€": the name, then what flows through it. */
export function nodeLabelWithTotal(
  label: string,
  total: number,
  format: FlowFormat,
  unit: string,
  maxChars = 24,
): string {
  return `${shortLabel(label, maxChars)} · ${formatFlow(total, format, unit)}`;
}

/** Share of `part` in `whole`, as "34%" (one decimal under 10%, none above). */
export function shareText(part: number, whole: number): string {
  if (!Number.isFinite(part) || !Number.isFinite(whole) || whole <= 0) return '—';
  const pct = (part / whole) * 100;
  return `${pct < 10 ? Number(pct.toFixed(1)) : Math.round(pct)}%`;
}

/**
 * Per-link hover pieces, in the order the template reads them:
 * [source, target, flow, share of the source node, share of the whole].
 */
export function linkHoverParts(
  links: SankeyLinks,
  labels: string[],
  totals: number[],
  format: FlowFormat,
  unit: string,
): string[][] {
  const grand = links.value.reduce((a, v) => a + (Number.isFinite(Number(v)) ? Number(v) : 0), 0);
  return links.value.map((raw, i) => {
    const v = Number(raw);
    const s = links.source[i];
    return [
      labels[s] ?? '',
      labels[links.target[i]] ?? '',
      formatFlow(v, format, unit),
      shareText(v, totals[s]),
      shareText(v, grand),
    ];
  });
}

export const LINK_HOVERTEMPLATE =
  '<b>%{customdata[0]} → %{customdata[1]}</b>: %{customdata[2]} ' +
  '(%{customdata[3]} of %{customdata[0]})<br>%{customdata[4]} of all flow<extra></extra>';

/** A halo in the surface colour around label text: reads over links and nodes alike. */
export function labelHalo(surface: string): string {
  return `0 0 2px ${surface}, 0 0 2px ${surface}, 0 0 4px ${surface}, 0 0 6px ${surface}`;
}

const LABEL_GAP = '\u00a0\u00a0';

/**
 * A label with air between it and its node bar. Plotly sets a label flush
 * against the bar (to its right for the first half of the columns, to its left
 * for the rest); non-breaking spaces on the bar's side keep the text off it.
 */
export function gappedLabel(label: string, stepIndex: number, stepCount: number): string {
  if (!label) return label;
  const leftOfNode = stepCount > 1 && stepIndex / (stepCount - 1) > 0.5;
  return leftOfNode ? `${label}${LABEL_GAP}` : `${LABEL_GAP}${label}`;
}
