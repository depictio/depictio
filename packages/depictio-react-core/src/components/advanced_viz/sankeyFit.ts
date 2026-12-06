/**
 * Re-fits a Sankey's pinned node centres to the plot it is drawn in.
 *
 * The compute pins `node.x` / `node.y` so the sort order survives Plotly's own
 * layout, but it cannot know the plot's height, and with pinned positions the
 * fit depends on it: Plotly sizes each node `value * k`, with
 * `k = min over columns of (1 - (n - 1) * pad) / column total` (the busiest
 * column fills the height less its pads), then only ever pushes an
 * overlapping pinned node *down*. A stack laid out for one pad fraction
 * therefore runs off the bottom of a plot whose `node.pad` is a larger share
 * of its height (a tall column, a short tile), or off the top for a smaller
 * one. Once the renderer knows its plot height it recomputes `y` for the pad
 * it actually draws with: the busiest column then runs exactly from the top of
 * the plot to the bottom.
 *
 * Same stacking as `_sankey_stack_y` (depictio/api/v1/celery_tasks.py) and
 * `sankeyStackY` (packages/depictio-static-core/src/sankey.ts), read from the
 * trace alone: a column is the nodes sharing an `x`, ordered by their pinned
 * `y` (the sort order the compute chose).
 */

/** d3-sankey's cap on the share of the height the longest column's pads take. */
const MAX_PADDED_SPACE = 2 / 3;

/** Plotly's default `node.pad`, for a trace that does not set one. */
const PLOTLY_DEFAULT_PAD = 20;

interface SankeyTraceLike {
  type?: unknown;
  node?: { x?: unknown; y?: unknown; pad?: unknown };
  link?: { source?: unknown; target?: unknown; value?: unknown };
}

function numbers(v: unknown): number[] | null {
  if (!Array.isArray(v)) return null;
  return v.map((n) => Number(n));
}

/** Node centres for `padFraction`, column by column (the shared stacking). */
export function stackSankeyY(
  columns: readonly (readonly number[])[],
  nodeValue: readonly number[],
  padFraction: number,
): number[] {
  const y = new Array<number>(nodeValue.length).fill(0.5);
  const longest = columns.reduce((m, c) => Math.max(m, c.length), 0);
  const pad = longest > 1 ? Math.min(padFraction, MAX_PADDED_SPACE / (longest - 1)) : padFraction;
  let scale = Infinity;
  for (const members of columns) {
    let total = 0;
    for (const i of members) total += nodeValue[i];
    if (total > 0) scale = Math.min(scale, (1 - pad * (members.length - 1)) / total);
  }
  if (!Number.isFinite(scale)) scale = 0;
  for (const members of columns) {
    const heights = members.map((i) => nodeValue[i] * scale);
    const count = members.length;
    const slack = 1 - heights.reduce((a, h) => a + h, 0);
    const gap = count > 1 ? slack / (count - 1) : 0;
    let cursor = count > 1 ? 0 : slack / 2;
    members.forEach((i, k) => {
      y[i] = Math.min(0.999, Math.max(0.001, cursor + heights[k] / 2));
      cursor += heights[k] + gap;
    });
  }
  return y;
}

/**
 * The trace's `node.y` re-fitted to a plot `plotHeightPx` tall, or `null` when
 * the trace pins no positions (Plotly then lays it out itself) or the height
 * is unknown.
 */
export function fitSankeyNodeY(trace: SankeyTraceLike, plotHeightPx: number): number[] | null {
  if (!(plotHeightPx > 0)) return null;
  const xs = numbers(trace.node?.x);
  const ys = numbers(trace.node?.y);
  if (!xs || !ys || xs.length === 0 || xs.length !== ys.length) return null;
  const n = xs.length;
  const sources = numbers(trace.link?.source) ?? [];
  const targets = numbers(trace.link?.target) ?? [];
  const values = numbers(trace.link?.value) ?? [];

  const incoming = new Array<number>(n).fill(0);
  const outgoing = new Array<number>(n).fill(0);
  for (let k = 0; k < values.length; k++) {
    const v = Number.isFinite(values[k]) ? values[k] : 0;
    if (sources[k] >= 0 && sources[k] < n) outgoing[sources[k]] += v;
    if (targets[k] >= 0 && targets[k] < n) incoming[targets[k]] += v;
  }
  const nodeValue = incoming.map((v, i) => Math.max(v, outgoing[i]));

  const byX = new Map<number, number[]>();
  xs.forEach((x, i) => {
    const members = byX.get(x);
    if (members) members.push(i);
    else byX.set(x, [i]);
  });
  const columns = [...byX.values()].map((members) =>
    [...members].sort((a, b) => ys[a] - ys[b] || a - b),
  );

  const padPx = Number(trace.node?.pad ?? PLOTLY_DEFAULT_PAD);
  const pad = Number.isFinite(padPx) && padPx >= 0 ? padPx : PLOTLY_DEFAULT_PAD;
  return stackSankeyY(columns, nodeValue, pad / plotHeightPx);
}

/** `data` with every pinned Sankey trace re-fitted to `plotHeightPx`. */
export function fitSankeyTraces(data: unknown[], plotHeightPx: number | null): unknown[] {
  if (!plotHeightPx) return data;
  return data.map((trace) => {
    if (!trace || typeof trace !== 'object') return trace;
    const t = trace as SankeyTraceLike & Record<string, unknown>;
    if (t.type !== 'sankey') return trace;
    const y = fitSankeyNodeY(t, plotHeightPx);
    return y ? { ...t, node: { ...(t.node as object), y } } : trace;
  });
}
