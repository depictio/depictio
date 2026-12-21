import { describe, expect, it } from 'vitest';

import { legendAction, sameValues, snapshotValues, tuplesToApply } from './legendFocus';

const snap = (...values: string[]) => ({ active: values.length > 0, values: values.map((v) => [v]) });

describe('legend focus publish and follow', () => {
  it('reads the picked types out of a category snapshot', () => {
    expect(snapshotValues(snap('Immune', 'Neuron'))).toEqual(['Immune', 'Neuron']);
    expect(snapshotValues(snap())).toEqual([]);
    expect(snapshotValues(null)).toEqual([]);
    expect(snapshotValues({ active: false, values: [['Immune']] })).toEqual([]);
  });

  it('compares as sets', () => {
    expect(sameValues(['a', 'b'], ['b', 'a'])).toBe(true);
    expect(sameValues(['a'], ['a', 'b'])).toBe(false);
  });

  it('publishes a click, a shift-click and the shift-click that clears', () => {
    expect(legendAction([], snap('Immune'), false)).toEqual({ kind: 'publish', values: ['Immune'] });
    expect(legendAction(['Immune'], snap('Immune', 'Neuron'), false)).toEqual({
      kind: 'publish',
      values: ['Immune', 'Neuron'],
    });
    expect(legendAction(['Immune'], snap(), false)).toEqual({ kind: 'publish', values: [] });
  });

  it('clears on a second click of the one type picked', () => {
    expect(legendAction(['Immune'], snap('Immune'), false)).toEqual({ kind: 'clear' });
  });

  it('ignores the echo of the dashboard setting the legend, and a no-op', () => {
    expect(legendAction(['Immune'], snap('Immune'), true)).toEqual({ kind: 'ignore' });
    expect(legendAction([], snap(), false)).toEqual({ kind: 'ignore' });
    expect(legendAction(['a', 'b'], snap('b', 'a'), false)).toEqual({ kind: 'ignore' });
  });

  it('puts the dashboard filter on the legend, and clears it when the filter goes', () => {
    expect(tuplesToApply([], ['Immune', 'Neuron'])).toEqual([['Immune'], ['Neuron']]);
    expect(tuplesToApply(['Immune'], [])).toEqual([]);
    expect(tuplesToApply(['Immune'], ['Immune'])).toBeNull();
    expect(tuplesToApply([], [])).toBeNull();
  });
});
