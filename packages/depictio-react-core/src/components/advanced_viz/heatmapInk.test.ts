import { describe, expect, it } from 'vitest';

import { PALETTES, PLOT_CHROME, DEFAULT_PALETTE_ID } from '../../palettes.generated';
import { inkStructure, recolourMissingCells, withSequentialScale } from './heatmapInk';

describe('withSequentialScale', () => {
  const ramp = ['#F9F2FE', '#9262BC', '#331851'];

  it('puts the ramp on heatmap traces, evenly spaced', () => {
    const [heat] = withSequentialScale(
      [{ type: 'heatmap', z: [[1]], colorscale: 'x' }],
      ramp,
    ) as Record<string, any>[];
    expect(heat.colorscale).toEqual([
      [0, '#F9F2FE'],
      [0.5, '#9262BC'],
      [1, '#331851'],
    ]);
    expect(heat.z).toEqual([[1]]);
  });

  it('leaves the "no data" overlay in its own grey', () => {
    const grey = { type: 'heatmap', colorscale: [[0, '#DEE2E6']], meta: { complexheatmap: 'missing' } };
    expect(withSequentialScale([grey], ramp)[0]).toBe(grey);
  });

  it('leaves other traces and a ramp too short to draw alone', () => {
    const line = { type: 'scatter', line: { color: '#444444' } };
    expect(withSequentialScale([line], ramp)[0]).toBe(line);
    const heat = { type: 'heatmap' };
    expect(withSequentialScale([heat], ['#000000'])[0]).toBe(heat);
  });
});

describe('inkStructure', () => {
  it('redraws the library ink of branches and outlines in the given ink', () => {
    const [branch, cell] = inkStructure(
      [
        { type: 'scatter', mode: 'lines', line: { color: '#444444', width: 1 } },
        { type: 'bar', marker: { color: '#925FC4', line: { color: '#333333', width: 0.5 } } },
      ],
      '#909296',
    ) as Record<string, any>[];
    expect(branch.line).toEqual({ color: '#909296', width: 1 });
    expect(cell.marker.line.color).toBe('#909296');
    expect(cell.marker.color).toBe('#925FC4');
  });

  it('leaves data colours alone', () => {
    const heat = { type: 'heatmap', z: [[1]] };
    const coloured = { type: 'scatter', line: { color: '#925FC4' } };
    const out = inkStructure([heat, coloured], '#909296');
    expect(out[0]).toBe(heat);
    expect(out[1]).toBe(coloured);
  });
});

describe('recolourMissingCells', () => {
  const missing = {
    type: 'heatmap',
    name: 'no data',
    meta: { complexheatmap: 'missing' },
    z: [[1, null]],
    colorscale: [
      [0, '#DEE2E6'],
      [1, '#DEE2E6'],
    ],
  };
  const values = { type: 'heatmap', z: [[0.1, 0.2]], colorscale: 'x' };

  it('repaints only the no-data layer', () => {
    const [v, m] = recolourMissingCells([values, missing], '#373A40') as Record<string, any>[];
    expect(v).toBe(values);
    expect(m.colorscale).toEqual([
      [0, '#373A40'],
      [1, '#373A40'],
    ]);
    expect(m.z).toBe(missing.z);
  });

  it('the dark neutral is off both ends of the dark ramp', () => {
    // The compute drew the layer light (#DEE2E6): on a dark page it read as
    // the top of the ramp, which runs light = high there.
    const lum = (hex: string) => {
      const n = parseInt(hex.slice(1), 16);
      return 0.2126 * (n >> 16) + 0.7152 * ((n >> 8) & 255) + 0.0722 * (n & 255);
    };
    const ramp = PALETTES[DEFAULT_PALETTE_ID].sequential.dark;
    const grey = PLOT_CHROME.dark.hover_border;
    expect(Math.abs(lum(grey) - lum(ramp[ramp.length - 1]))).toBeGreaterThan(120);
    expect(lum(grey)).toBeGreaterThan(lum(ramp[0]));
    expect(grey).not.toBe(PLOT_CHROME.light.hover_border);
  });
});
