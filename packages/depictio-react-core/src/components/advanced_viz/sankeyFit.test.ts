import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

import { dropUnlinkedSankeyNodes, fitSankeyNodeY, fitSankeyTraces } from './sankeyFit';

// Six continents into four types, the largest first, as the compute pins them
// (two columns at x = 0.001 / 0.999, centres in sort order).
function trace(pad: number) {
  const continents = [120, 90, 60, 45, 25, 10];
  const share = [0.4, 0.3, 0.2, 0.1];
  const source: number[] = [];
  const target: number[] = [];
  const v: number[] = [];
  continents.forEach((total, c) =>
    share.forEach((s, t) => {
      source.push(c);
      target.push(6 + t);
      v.push(total * s);
    }),
  );
  return {
    type: 'sankey',
    arrangement: 'snap',
    node: {
      pad,
      x: [...Array(6).fill(0.001), ...Array(4).fill(0.999)],
      // Any increasing centres: only their order is read.
      y: [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.1, 0.3, 0.5, 0.7],
    },
    link: { source, target, value: v },
  };
}

// Plotly's own sizing, then its push-down of overlapping pinned nodes.
function plotlyBoxes(t: ReturnType<typeof trace>, y: number[], plotH: number) {
  const pad = t.node.pad / plotH;
  const n = t.node.x.length;
  const inc = new Array(n).fill(0);
  const out = new Array(n).fill(0);
  t.link.value.forEach((v, k) => {
    out[t.link.source[k]] += v;
    inc[t.link.target[k]] += v;
  });
  const val = inc.map((v, i) => Math.max(v, out[i]));
  const cols = [
    [0, 1, 2, 3, 4, 5],
    [6, 7, 8, 9],
  ];
  let k = Infinity;
  for (const c of cols) k = Math.min(k, (1 - pad * (c.length - 1)) / c.reduce((a, i) => a + val[i], 0));
  const box: [number, number][] = [];
  for (const c of cols) {
    let floor = 0;
    for (const i of [...c].sort((a, b) => y[a] - y[b])) {
      const top = Math.max(y[i] - (val[i] * k) / 2, floor);
      box[i] = [top, top + val[i] * k];
      floor = top + val[i] * k + pad;
    }
  }
  return box;
}

describe('fitSankeyNodeY', () => {
  it.each([
    [14, 300],
    [26, 376],
    [26, 306],
    [30, 300],
    [30, 456],
  ])('keeps every node inside a plot with pad %ipx, %ipx tall', (pad, plotH) => {
    const t = trace(pad);
    const y = fitSankeyNodeY(t, plotH)!;
    for (const [top, bottom] of plotlyBoxes(t, y, plotH)) {
      expect(top).toBeGreaterThanOrEqual(-1e-9);
      expect(bottom).toBeLessThanOrEqual(1 + 1e-9);
    }
  });

  it('keeps the pinned order within each column', () => {
    const t = trace(26);
    t.node.y = [0.6, 0.5, 0.4, 0.3, 0.2, 0.1, 0.1, 0.3, 0.5, 0.7]; // continents reversed
    const y = fitSankeyNodeY(t, 380)!;
    const continents = [5, 4, 3, 2, 1, 0].map((i) => y[i]);
    expect(continents).toEqual([...continents].sort((a, b) => a - b));
  });

  it('leaves a trace without pinned positions alone', () => {
    expect(fitSankeyNodeY({ node: {}, link: {} }, 400)).toBeNull();
    expect(fitSankeyNodeY(trace(26), 0)).toBeNull();
    const data = [{ type: 'bar' }, { type: 'sankey', node: {}, link: {} }];
    expect(fitSankeyTraces(data, 400)).toEqual(data);
    expect(fitSankeyTraces(data, null)).toBe(data);
  });

  it('matches the compute at the pad it assumes (static-core fixture)', () => {
    // The compute pins for a pad of 0.07 of the height; re-fitting its own
    // output at that fraction must give back the same centres.
    const fixture = JSON.parse(
      readFileSync(
        join(__dirname, '../../../../depictio-static-core/fixtures/sankey-expected.json'),
        'utf-8',
      ),
    ) as { cases: { expected: { figure: { data: { node: { y: number[]; pad: number } }[] } } }[] };
    for (const c of fixture.cases) {
      const t = c.expected.figure.data[0];
      if (!t.node.y.length) continue;
      const y = fitSankeyNodeY(t as never, t.node.pad / 0.07)!;
      y.forEach((v, i) => expect(v).toBeCloseTo(t.node.y[i], 9));
    }
  });
});

describe('dropUnlinkedSankeyNodes', () => {
  // The dashboard's continent -> scheme flow: "Unknown" sums to 0 €, so its
  // only links carry 0 and Plotly drops it, then reads node.x / node.y by the
  // nodes it kept. Left in, every scheme took the position of the next one
  // and Africa the one meant for Unknown, below the plot.
  function withZeroNode() {
    const t = trace(26);
    return {
      ...t,
      node: {
        ...t.node,
        label: ['A', 'B', 'C', 'D', 'E', 'F', 'Unknown', 'S1', 'S2', 'S3', 'S4'],
        color: ['c0', 'c1', 'c2', 'c3', 'c4', 'c5', 'cU', 's1', 's2', 's3', 's4'],
        x: [...Array(7).fill(0.001), ...Array(4).fill(0.999)],
        y: [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.999, 0.1, 0.3, 0.5, 0.7],
      },
      link: {
        source: [...t.link.source, 6],
        target: [...t.link.target.map((i) => i + 1), 8],
        value: [...t.link.value, 0],
        label: [...t.link.value.map((_, k) => `l${k}`), 'Unknown -> S2'],
      },
    };
  }

  it('drops a node whose links all carry 0, and re-indexes the links', () => {
    const out = dropUnlinkedSankeyNodes(withZeroNode());
    expect(out.node.label).toEqual(['A', 'B', 'C', 'D', 'E', 'F', 'S1', 'S2', 'S3', 'S4']);
    expect(out.node.color).toEqual(['c0', 'c1', 'c2', 'c3', 'c4', 'c5', 's1', 's2', 's3', 's4']);
    expect(out.node.x).toHaveLength(10);
    expect(out.link.value).toHaveLength(24);
    expect(out.link.label).not.toContain('Unknown -> S2');
    expect(Math.max(...(out.link.target as number[]))).toBe(9);
    expect(out.node.pad).toBe(26);
  });

  it('leaves a trace Plotly keeps whole untouched', () => {
    const t = trace(26);
    expect(dropUnlinkedSankeyNodes(t)).toBe(t);
  });

  it('fits the kept nodes inside the plot', () => {
    const [fitted] = fitSankeyTraces([withZeroNode()], 542) as ReturnType<typeof trace>[];
    expect(fitted.node.x).toHaveLength(10);
    for (const [top, bottom] of plotlyBoxes(fitted, fitted.node.y, 542)) {
      expect(top).toBeGreaterThanOrEqual(-1e-9);
      expect(bottom).toBeLessThanOrEqual(1 + 1e-9);
    }
  });

  it('drops them before the plot height is known too', () => {
    const [out] = fitSankeyTraces([withZeroNode()], null) as ReturnType<typeof trace>[];
    expect(out.node.x).toHaveLength(10);
  });
});
