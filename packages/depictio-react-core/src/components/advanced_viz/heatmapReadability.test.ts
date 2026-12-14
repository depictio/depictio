import { describe, expect, it } from 'vitest';

import {
  bottomMarginPx,
  cellValueFontSize,
  formatCellValue,
  formatCompact,
  heatmapValueLabel,
  inferValueFormat,
  parseColour,
  prettifyName,
  readableInk,
  refineHeatmap,
  sampleColourscale,
  tickFontSize,
  withTickInk,
  truncateLabel,
  zRows,
} from './heatmapReadability';

const LIGHT_INK = '#343A40';
const DARK_INK = '#E9ECEF';
const SCALE = [
  [0, '#f7fcf5'],
  [1, '#00441b'],
];

function figure(nx = 4, ny = 3) {
  const x = Array.from({ length: nx }, (_, i) => i);
  const y = Array.from({ length: ny }, (_, i) => i);
  const z = y.map((r) => x.map((c) => (r * nx + c) / (nx * ny)));
  const customdata = y.map((r) => x.map((c) => [`row${r}`, `${2018 + c}`]));
  return {
    data: [
      { type: 'scatter', x: [0, 1], y: [0, 1] },
      { type: 'heatmap', x, y, z, customdata, colorscale: SCALE, xaxis: 'x2', yaxis: 'y2' },
    ],
    layout: {
      margin: { l: 5, r: 174, t: 30, b: 110 },
      xaxis2: {
        domain: [0.1, 1],
        ticktext: x.map((c) => `${2018 + c}`),
        tickfont: { size: 10 },
        tickangle: -45,
      },
      yaxis2: {
        domain: [0, 1],
        ticktext: y.map((r) => (r === 0 ? 'The Democratic Republic of the Congo' : `row${r}`)),
        tickfont: { size: 9 },
      },
    },
  };
}

const opts = {
  rowTitle: 'Country',
  colTitle: 'Year',
  valueLabel: 'Success rate',
  valueName: 'success_rate',
  normalize: 'none',
  size: { width: 1000, height: 500 },
  inkOnLightCell: LIGHT_INK,
  inkOnDarkCell: DARK_INK,
};

describe('value format', () => {
  it('reads a rate in 0..1 as a percentage, and nothing else', () => {
    expect(inferValueFormat('success_rate', 0.05, 0.4, 'none')).toBe('percent');
    expect(inferValueFormat('success_rate', 0.05, 1.4, 'none')).toBe('number');
    expect(inferValueFormat('p_value', 0, 1, 'none')).toBe('number');
    expect(inferValueFormat('success_rate', 0, 1, 'row_z')).toBe('number');
  });

  it('writes cells in their format', () => {
    expect(formatCellValue(0.1423, 'percent')).toBe('14%');
    expect(formatCellValue(0.1423, 'percent', 1)).toBe('14.2%');
    expect(formatCellValue(NaN, 'percent')).toBe('');
    expect(formatCompact(12345)).toBe('12k');
    expect(formatCompact(1234)).toBe('1.2k');
    expect(formatCompact(250)).toBe('250');
    expect(formatCompact(12.34)).toBe('12.3');
    expect(formatCompact(0.0712)).toBe('0.07');
    expect(formatCompact(0)).toBe('0');
  });

  it('names the cells', () => {
    expect(heatmapValueLabel('success_rate', 'mean', 'none')).toBe('Success rate');
    expect(heatmapValueLabel('funding_meur', 'sum', 'none')).toBe('Funding meur (sum)');
    expect(heatmapValueLabel(null, 'count', 'none')).toBe('Count');
    expect(heatmapValueLabel('x', 'mean', 'row_z')).toBe('Row z-score');
    expect(prettifyName('long_col')).toBe('Long col');
    expect(prettifyName('GDP')).toBe('GDP');
  });
});

describe('labels', () => {
  it('cuts a long label with an ellipsis and leaves a short one', () => {
    expect(truncateLabel('Democratic Republic of the Congo', 12)).toBe('Democratic\u2026');
    expect(truncateLabel('France', 12)).toBe('France');
    expect(truncateLabel('France', 1)).toBe('France');
  });

  it('shrinks the tick label with the room a row has', () => {
    expect(tickFontSize(null)).toBe(12);
    expect(tickFontSize(20)).toBe(12);
    expect(tickFontSize(15)).toBe(11);
    expect(tickFontSize(11)).toBe(10);
  });
});

describe('contrast', () => {
  it('parses hex and rgb colours', () => {
    expect(parseColour('#fff')).toEqual([255, 255, 255]);
    expect(parseColour('#00441b')).toEqual([0, 68, 27]);
    expect(parseColour('rgba(10, 20, 30, 0.5)')).toEqual([10, 20, 30]);
    expect(parseColour('viridis')).toBeNull();
  });

  it('interpolates a colour scale', () => {
    expect(sampleColourscale(SCALE, 0)).toEqual([247, 252, 245]);
    expect(sampleColourscale(SCALE, 1)).toEqual([0, 68, 27]);
    const mid = sampleColourscale(SCALE, 0.5)!;
    expect(mid[0]).toBeCloseTo(123.5);
    expect(sampleColourscale([[0, 'red']], 0.5)).toBeNull();
  });

  it('picks the ink that reads on the cell', () => {
    expect(readableInk(sampleColourscale(SCALE, 0), LIGHT_INK, DARK_INK)).toBe(LIGHT_INK);
    expect(readableInk(sampleColourscale(SCALE, 1), LIGHT_INK, DARK_INK)).toBe(DARK_INK);
    expect(readableInk(null, LIGHT_INK, DARK_INK)).toBe(LIGHT_INK);
  });
});

describe('cell values', () => {
  const room = { pitchX: 90, pitchY: 18 };
  it('are written when the grid is small and the cell has room', () => {
    expect(cellValueFontSize(320, room, 3)).toBeGreaterThanOrEqual(9);
  });

  it('are left out of a big grid, a short cell, a narrow cell or an unmeasured tile', () => {
    expect(cellValueFontSize(401, room, 3)).toBeNull();
    expect(cellValueFontSize(100, { pitchX: 90, pitchY: 12 }, 3)).toBeNull();
    expect(cellValueFontSize(100, { pitchX: 20, pitchY: 18 }, 4)).toBeNull();
    expect(cellValueFontSize(100, { pitchX: null, pitchY: null }, 3)).toBeNull();
  });
});

describe('zRows', () => {
  it('reads nested rows', () => {
    expect(
      zRows(
        {
          z: [
            [1, 2],
            [3, 4],
          ],
        },
        2,
        2,
      ),
    ).toEqual([
      [1, 2],
      [3, 4],
    ]);
  });
  it('reads a typed array by its shape', () => {
    const buf = new Float64Array([1, 2, 3, 4, 5, 6]);
    const bdata = btoa(String.fromCharCode(...new Uint8Array(buf.buffer)));
    expect(zRows({ z: { dtype: 'f8', bdata } }, 3, 2)).toEqual([
      [1, 2, 3],
      [4, 5, 6],
    ]);
    expect(zRows({ z: { dtype: 'f8', bdata } }, 4, 2)).toBeNull();
  });
  it('reads a cell with no value as NaN, not 0', () => {
    const rows = zRows({ z: [[1, null]] }, 2, 1) as number[][];
    expect(rows[0][0]).toBe(1);
    expect(Number.isNaN(rows[0][1])).toBe(true);
  });
});

describe('refineHeatmap', () => {
  it('titles the axes, enlarges and truncates the labels, names the colour bar', () => {
    const f = figure();
    const out = refineHeatmap(f.data, f.layout, opts);
    const layout = out.layout as any;
    expect(layout.xaxis2.title.text).toBe('Year');
    expect(layout.yaxis2.title.text).toBe('Country');
    expect(layout.yaxis2.tickfont.size).toBeGreaterThanOrEqual(11);
    expect(layout.xaxis2.tickfont.size).toBe(12);
    expect(layout.yaxis2.ticktext[0].endsWith('…')).toBe(true);
    expect(layout.yaxis2.ticktext[0].length).toBeLessThanOrEqual(22);
    expect(layout.xaxis2.tickangle).toBe(0);
    expect(layout.margin.r).toBeGreaterThan(174);
    const heat = out.data.find((t: any) => t.type === 'heatmap') as any;
    expect(heat.colorbar.title.text).toBe('Success rate');
    expect(heat.colorbar.tickformat).toBe('.0%');
    // The hover keeps the full label through customdata and reads as a sentence.
    expect(heat.hovertemplate).toContain('%{customdata[0]} · %{customdata[1]}');
    expect(heat.hovertemplate).toContain('.1%');
    expect(heat.customdata[0][0][0]).toBe('row0');
  });

  it('writes the cell values, each in the ink that reads on its cell', () => {
    const f = figure();
    const out = refineHeatmap(f.data, f.layout, opts);
    const text = out.data[out.data.length - 1] as any;
    expect(text.mode).toBe('text');
    expect(text.text).toHaveLength(12);
    expect(text.hoverinfo).toBe('skip');
    expect(text.xaxis).toBe('x2');
    // The lightest cell takes the dark ink, the darkest the light one.
    expect(text.textfont.color[0]).toBe(LIGHT_INK);
    expect(text.textfont.color[11]).toBe(DARK_INK);
    // A wide cell has room for a decimal.
    expect(text.text[1]).toBe('8.3%');
  });

  it('writes no values into a grid past the limit or a tile not measured yet', () => {
    const big = figure(30, 20);
    expect(refineHeatmap(big.data, big.layout, opts).data).toHaveLength(2);
    const f = figure();
    expect(refineHeatmap(f.data, f.layout, { ...opts, size: null }).data).toHaveLength(2);
  });

  it('leaves a figure with several heatmaps (a split) alone', () => {
    const f = figure();
    const two = [...f.data, f.data[1]];
    const out = refineHeatmap(two, f.layout, opts);
    expect(out.data).toBe(two);
    expect(out.layout).toBe(f.layout);
  });

  it('writes no value into a cell with no data and hovers it as "no data"', () => {
    const f = figure();
    const heat = f.data[1] as any;
    heat.z[0][1] = null;
    const overlay = {
      type: 'heatmap',
      x: heat.x,
      y: heat.y,
      z: heat.z.map((row: unknown[]) => row.map((v) => (v === null ? 1 : null))),
      customdata: heat.customdata,
      colorscale: [
        [0, '#DEE2E6'],
        [1, '#DEE2E6'],
      ],
      hovertemplate: 'row: %{customdata[0]}<br>col: %{customdata[1]}<br>no data<extra></extra>',
      meta: { complexheatmap: 'missing' },
    };
    const out = refineHeatmap([...f.data, overlay], f.layout, opts);
    // Refined, not left alone as a split: the overlay is not a second value heatmap.
    const text = out.data[out.data.length - 1] as any;
    expect(text.mode).toBe('text');
    expect(text.text).toHaveLength(11);
    expect(text.text).not.toContain('0%');
    const grey = out.data.find((t: any) => t.meta?.complexheatmap === 'missing') as any;
    expect(grey.hovertemplate).toContain('no data');
    expect(grey.colorscale).toBe(overlay.colorscale);
  });

  it('does not touch the cell order', () => {
    const f = figure();
    const out = refineHeatmap(f.data, f.layout, opts);
    const heat = out.data.find((t: any) => t.type === 'heatmap') as any;
    expect(heat.z).toBe((f.data[1] as any).z);
    expect(heat.x).toBe((f.data[1] as any).x);
  });
});

describe('bottom margin', () => {
  // Measured in a headless Plotly render of a country x year map (13 years,
  // 12px labels, a 12px "Year" title): labels end 32px under the axis at 45
  // degrees and 24px upright, the title takes the next ~17px. A flat 96px
  // left 47px (tilted) to 63px (upright) of blank figure under the title.
  it('holds the labels and the title and little more', () => {
    expect(bottomMarginPx(4, 12, -45, true)).toBe(55);
    expect(bottomMarginPx(4, 12, 0, true)).toBe(38);
    expect(bottomMarginPx(4, 12, -45, false)).toBe(37);
  });

  it('reaches as far as a turned label does', () => {
    expect(bottomMarginPx(20, 12, -90, false)).toBe(Math.ceil(4 + 20 * 12 * 0.6 + 4));
    expect(bottomMarginPx(0, 12, -90, true)).toBe(3 + 15 + 4);
  });

  it('sizes the bottom band of a titled map to its year labels', () => {
    const f = figure(13, 3);
    f.layout.xaxis2.ticktext = Array.from({ length: 13 }, (_, i) => `${2013 + i}`);
    // Too narrow for upright labels: they stay tilted.
    const out = refineHeatmap(f.data, f.layout, { ...opts, size: { width: 500, height: 400 } });
    const layout = out.layout as any;
    expect(layout.xaxis2.tickangle).toBe(-45);
    expect(layout.margin.b).toBe(55);
    expect(layout.margin.b).toBeLessThan(96);
  });

  it('keeps the library margin of an untitled map when it is larger', () => {
    const f = figure();
    const out = refineHeatmap(f.data, f.layout, { ...opts, colTitle: null });
    expect((out.layout as any).margin.b).toBe(110);
  });
});

describe('withTickInk', () => {
  it('draws the heatmap tick labels in the given ink and leaves other axes alone', () => {
    const f = figure();
    const out = refineHeatmap(f.data, f.layout, opts);
    const layout = withTickInk(
      { ...out.layout, xaxis: { tickfont: { color: 'muted' } } },
      out.axes,
      LIGHT_INK,
    ) as any;
    expect(layout.xaxis2.tickfont).toMatchObject({ color: LIGHT_INK, size: 12 });
    expect(layout.yaxis2.tickfont.color).toBe(LIGHT_INK);
    expect(layout.xaxis2.title.font.color).toBe(LIGHT_INK);
    expect(layout.xaxis.tickfont.color).toBe('muted');
    expect(withTickInk(out.layout, undefined, LIGHT_INK)).toBe(out.layout);
  });
});
