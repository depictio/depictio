/**
 * Others' copies of a dashboard (#1584): what the default listing hides, how a
 * copy is marked, and the session-kept scope choice.
 *
 *   pnpm --filter depictio-react-core exec vitest run --root ../../depictio/viewer tests/dashboards
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  copyLabel,
  copyScopeKey,
  countOthersCopies,
  isOthersCopy,
  readCopyScope,
  writeCopyScope,
  type CopyContext,
} from '../../src/dashboards/lib/copies';

const owner = (email: string) => ({ permissions: { owners: [{ email }] } });
const dash = (id: string, email: string, copiedFrom?: string) => ({
  dashboard_id: id,
  project_id: 'p1',
  title: id,
  ...owner(email),
  ...(copiedFrom ? { copied_from: { dashboard_id: copiedFrom, title: 'Source' } } : {}),
});

const ctx = (me: string | null): CopyContext => ({
  currentUserEmail: me,
  curators: new Map([['p1', new Set(['admin@x.org', 'editor@x.org'])]]),
});

describe('isOthersCopy', () => {
  it('never hides a dashboard that is not a copy', () => {
    expect(isOthersCopy(dash('a', 'bob@x.org') as never, ctx('me@x.org'))).toBe(false);
  });
  it('hides a copy made by another user', () => {
    expect(isOthersCopy(dash('c', 'bob@x.org', 'a') as never, ctx('me@x.org'))).toBe(true);
  });
  it('keeps my own copy', () => {
    expect(isOthersCopy(dash('c', 'me@x.org', 'a') as never, ctx('me@x.org'))).toBe(false);
  });
  it('keeps a copy owned by a project owner or editor (a curated one)', () => {
    expect(isOthersCopy(dash('c', 'editor@x.org', 'a') as never, ctx('me@x.org'))).toBe(false);
    expect(isOthersCopy(dash('c', 'admin@x.org', 'a') as never, ctx('me@x.org'))).toBe(false);
  });
  it('treats a signed-out reader as nobody: every copy is someone else\'s', () => {
    expect(isOthersCopy(dash('c', 'bob@x.org', 'a') as never, ctx(null))).toBe(true);
  });
});

describe('countOthersCopies', () => {
  it('counts main dashboards only', () => {
    const list = [dash('a', 'admin@x.org'), dash('c1', 'bob@x.org', 'a'), dash('c2', 'eve@x.org', 'a')];
    expect(countOthersCopies(list as never, ctx('me@x.org'))).toBe(2);
  });
});

describe('copyLabel', () => {
  it('names the source, and says nothing for a dashboard that is not a copy', () => {
    expect(copyLabel(dash('c', 'bob@x.org', 'a') as never)).toEqual({
      sourceId: 'a',
      title: 'Source',
    });
    expect(copyLabel(dash('a', 'bob@x.org') as never)).toBeNull();
  });
});

describe('scope kept for the session', () => {
  // The suite runs in node: a Map-backed stand-in for the browser's storage.
  beforeEach(() => {
    const store = new Map<string, string>();
    vi.stubGlobal('sessionStorage', {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => void store.set(k, v),
      clear: () => store.clear(),
    });
  });
  it('defaults to mine + originals', () => {
    expect(readCopyScope()).toBe('mine');
  });
  it('remembers all users', () => {
    writeCopyScope('all');
    expect(readCopyScope()).toBe('all');
    expect(sessionStorage.getItem(copyScopeKey)).toBe('all');
  });
  it('ignores junk', () => {
    sessionStorage.setItem(copyScopeKey, 'zzz');
    expect(readCopyScope()).toBe('mine');
  });
});
