import { describe, expect, it } from 'vitest';

import {
  defaultDensity,
  densityDemandPx,
  densityHeaderHeight,
  densityRowHeight,
  isTableDensity,
} from './tableDensity';

describe('tableDensity', () => {
  it('keeps what a table drew before: compact when authored so, else AG Grid heights', () => {
    expect(defaultDensity(true)).toBe('compact');
    expect(defaultDensity(false)).toBe('comfortable');
    expect(defaultDensity(undefined)).toBe('comfortable');
    expect(densityRowHeight('comfortable', 1)).toBeUndefined();
    expect(densityHeaderHeight('comfortable', 1)).toBeUndefined();
    expect(densityRowHeight('compact', 1)).toBe(28);
    expect(densityHeaderHeight('compact', 1)).toBe(32);
  });

  it('scales heights with the font preference', () => {
    expect(densityRowHeight('cozy', 1.25)).toBe(40);
    expect(defaultDensity(false, true)).toBe('cozy');
    expect(defaultDensity(true, true)).toBe('compact');
    expect(densityDemandPx('comfortable', 1)).toEqual({ row: 42, header: 48 });
    expect(densityDemandPx('compact', 1)).toEqual({ row: 28, header: 32 });
  });

  it('recognises only its own values', () => {
    expect(isTableDensity('cozy')).toBe(true);
    expect(isTableDensity('tiny')).toBe(false);
    expect(isTableDensity(null)).toBe(false);
  });
});
