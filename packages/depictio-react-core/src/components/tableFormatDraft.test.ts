import { describe, expect, it } from 'vitest';

import { applyShowAs } from './tableFormatDraft';

describe('applyShowAs', () => {
  it('sets a display and drops the older flags it replaces', () => {
    const next = applyShowAs({ x: { bar: true, scale: 'sequential' } }, 'x', { show: 'pills' });
    expect(next).toEqual({ x: { display: 'pills' } });
  });

  it('plain keeps the header histogram, drops the rest', () => {
    const next = applyShowAs(
      { x: { display: 'bar', histogram: true, palette: 'teal', domain: [0, 1] } },
      'x',
      { show: 'plain' },
    );
    expect(next).toEqual({ x: { histogram: true } });
  });

  it('removes an entry left with nothing, and leaves other columns alone', () => {
    const next = applyShowAs({ x: { display: 'bar' }, y: { histogram: true } }, 'x', { show: 'plain' });
    expect(next).toEqual({ y: { histogram: true } });
  });

  it('toggles the header histogram', () => {
    expect(applyShowAs(undefined, 'x', { histogram: true })).toEqual({ x: { histogram: true } });
    expect(applyShowAs({ x: { histogram: true } }, 'x', { histogram: false })).toEqual({});
  });

  it('does not mutate its input', () => {
    const cur = { x: { display: 'bar' as const } };
    applyShowAs(cur, 'x', { show: 'plain' });
    expect(cur).toEqual({ x: { display: 'bar' } });
  });
});
