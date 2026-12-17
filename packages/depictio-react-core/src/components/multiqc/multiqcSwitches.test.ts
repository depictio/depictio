import { describe, expect, it } from 'vitest';

import { applySwitches, readSwitches, switchDefaults } from './multiqcSwitches';

const SW = {
  cp: true,
  log: true,
  pct_active: false,
  log_active: false,
  counts_label: 'Counts',
  percent_label: 'Percentages',
  log_label: 'Log10',
  axes: ['xaxis'],
};

const figure = (sw: unknown = SW) => ({
  data: [
    { type: 'bar', orientation: 'h', name: 'a', y: ['s1', 's2'], x: [1, 2] },
    { type: 'bar', orientation: 'h', name: 'b', y: ['s1', 's2'], x: [3, 2] },
  ],
  layout: { meta: { depictio_switches: sw }, xaxis: { autorangeoptions: {} } },
});

describe('readSwitches', () => {
  it('reads the stamp, and nothing from a plain figure', () => {
    expect(readSwitches(figure().layout)?.cp).toBe(true);
    expect(readSwitches({})).toBeNull();
    expect(readSwitches(undefined)).toBeNull();
    expect(readSwitches({ meta: { depictio_switches: { cp: false, log: false } } })).toBeNull();
  });
});

describe('switchDefaults', () => {
  it('follows the *_active flags', () => {
    expect(switchDefaults({ ...SW, pct_active: true })).toEqual({ pct: true, log: false });
    expect(switchDefaults({ ...SW, log_active: true })).toEqual({ pct: false, log: true });
  });
});

describe('applySwitches', () => {
  it('leaves the figure alone in its default view', () => {
    const fig = figure();
    expect(applySwitches(fig, { pct: false, log: false })).toBe(fig);
  });

  it('turns each bar into its share of the sample total', () => {
    const out = applySwitches(figure(), { pct: true, log: false });
    expect(out.data[0].x).toEqual([25, 50]);
    expect(out.data[1].x).toEqual([75, 50]);
    expect((out.layout.xaxis as Record<string, unknown>).ticksuffix).toBe('%');
  });

  it('a sample with no reads stays at 0, not NaN', () => {
    const fig = figure();
    fig.data[0].x = [0, 2];
    fig.data[1].x = [0, 2];
    expect(applySwitches(fig, { pct: true, log: false }).data[0].x).toEqual([0, 50]);
  });

  it('works on vertical bars', () => {
    const fig = {
      data: [
        { type: 'bar', orientation: 'v', x: ['s1'], y: [1] },
        { type: 'bar', orientation: 'v', x: ['s1'], y: [1] },
      ],
      layout: { meta: { depictio_switches: { ...SW, axes: ['yaxis'] } } },
    };
    expect(applySwitches(fig, { pct: true, log: false }).data[0].y).toEqual([50]);
  });

  it('sets the switched axes to log', () => {
    const out = applySwitches(figure(), { pct: false, log: true });
    expect((out.layout.xaxis as Record<string, unknown>).type).toBe('log');
    expect(out.data[0].x).toEqual([1, 2]);
  });

  it('does not touch the data of a line plot in percentages', () => {
    const line = {
      data: [{ type: 'scatter', x: [1, 2], y: [1, 10] }],
      layout: { meta: { depictio_switches: { ...SW, cp: false, axes: ['yaxis'] } } },
    };
    const out = applySwitches(line, { pct: true, log: true });
    expect(out.data[0].y).toEqual([1, 10]);
    expect(((out.layout as Record<string, unknown>).yaxis as Record<string, unknown>).type).toBe('log');
  });

  it('never mutates its input', () => {
    const fig = figure();
    applySwitches(fig, { pct: true, log: true });
    expect(fig.data[0].x).toEqual([1, 2]);
  });
});
