import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { readSelectionGroups, writeSelectionGroups } from './selectionGroups';

// The suite runs under node: a one-key localStorage stands in for the browser's.
const store = new Map<string, string>();
beforeEach(() => {
  store.clear();
  (globalThis as unknown as { window: unknown }).window = {
    localStorage: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => void store.set(k, v),
      removeItem: (k: string) => void store.delete(k),
    },
  };
});
afterEach(() => {
  delete (globalThis as unknown as { window?: unknown }).window;
});

const KEY = 'depictio:selection-groups:d1';
const put = (payload: Record<string, unknown>) => store.set(KEY, JSON.stringify({ groups: [], colorBy: { kind: 'groups' }, ...payload }));

describe('"Break cards down by group" default', () => {
  it('reads a v3 payload without the flag as never chosen', () => {
    put({ version: 3 });
    expect(readSelectionGroups('d1')?.compareInCards).toBeUndefined();
  });

  it('keeps an explicit choice, false included', () => {
    put({ version: 3, compareInCards: false });
    expect(readSelectionGroups('d1')?.compareInCards).toBe(false);
    put({ version: 3, compareInCards: true });
    expect(readSelectionGroups('d1')?.compareInCards).toBe(true);
  });

  it('reads the false that v1 and v2 wrote for everyone as never chosen', () => {
    put({ version: 2, compareInCards: false });
    expect(readSelectionGroups('d1')?.compareInCards).toBeUndefined();
    put({ version: 1, compareInCards: false, colorByGroup: true });
    expect(readSelectionGroups('d1')?.compareInCards).toBeUndefined();
  });

  it('writes the flag only once it was chosen', () => {
    writeSelectionGroups('d1', [], { kind: 'groups' }, null, 'color', true, true, true);
    expect(JSON.parse(store.get(KEY) as string)).not.toHaveProperty('compareInCards');
    writeSelectionGroups('d1', [], { kind: 'groups' }, false, 'color', true, true, true);
    expect(JSON.parse(store.get(KEY) as string).compareInCards).toBe(false);
  });

  it('stores nothing for a state that never chose anything', () => {
    writeSelectionGroups('d1', [], { kind: 'none' }, null);
    expect(store.has(KEY)).toBe(false);
  });
});
