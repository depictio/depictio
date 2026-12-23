import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { forgetLabToken, keepLabToken, keptLabToken } from './labToken';

const store = new Map<string, string>();

beforeEach(() => {
  store.clear();
  vi.stubGlobal('window', {
    sessionStorage: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, value),
      removeItem: (key: string) => void store.delete(key),
    },
  });
});
afterEach(() => vi.unstubAllGlobals());

it('keeps a token per platform for a working day', () => {
  keepLabToken('labid', 'one', 0);
  keepLabToken('other', 'two', 0);
  expect(keptLabToken('labid', 1)).toBe('one');
  expect(keptLabToken('other', 1)).toBe('two');
  expect(keptLabToken('labid', 9 * 60 * 60 * 1000)).toBe('');
  expect([...store.values()].join()).not.toContain('one');
});

it('forgets one platform, or all of them', () => {
  keepLabToken('labid', 'one');
  keepLabToken('other', 'two');
  forgetLabToken('labid');
  expect(keptLabToken('labid')).toBe('');
  expect(keptLabToken('other')).toBe('two');
  forgetLabToken();
  expect(store.size).toBe(0);
});

it('asks again when the storage holds something else or is refused', () => {
  store.set('depictio-lab-tokens', 'not json');
  expect(keptLabToken('labid')).toBe('');
  vi.stubGlobal('window', {});
  expect(() => keepLabToken('labid', 'one')).not.toThrow();
  expect(keptLabToken('labid')).toBe('');
});
