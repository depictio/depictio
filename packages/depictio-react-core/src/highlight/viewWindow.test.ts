import { describe, expect, it, vi } from 'vitest';

import { createViewWindowStore, sameViewWindow, viewWindowFor } from './viewWindow';

const win = (over = {}) => ({ sourceIndex: 'jb', entity: 'chr1', start: 10, end: 20, ...over });

describe('createViewWindowStore', () => {
  it('holds the last window and notifies only on a change', () => {
    const store = createViewWindowStore();
    const listener = vi.fn();
    store.subscribe(listener);
    store.publish(win());
    store.publish(win());
    expect(listener).toHaveBeenCalledTimes(1);
    store.publish(win({ end: 30 }));
    expect(listener).toHaveBeenCalledTimes(2);
    expect(store.get()).toEqual(win({ end: 30 }));
  });

  it('a sourced clear only removes that source window', () => {
    const store = createViewWindowStore();
    store.publish(win({ sourceIndex: 'a' }));
    store.publish(null, 'b');
    expect(store.get()?.sourceIndex).toBe('a');
    store.publish(null, 'a');
    expect(store.get()).toBeNull();
  });

  it('dispose drops the window and the listeners', () => {
    const store = createViewWindowStore();
    const listener = vi.fn();
    store.subscribe(listener);
    store.dispose();
    store.publish(win());
    expect(listener).not.toHaveBeenCalled();
  });
});

describe('viewWindowFor / sameViewWindow', () => {
  it('ignores the tile own window', () => {
    expect(viewWindowFor(win(), 'jb')).toBeNull();
    expect(viewWindowFor(win(), 'cov')).toEqual(win());
    expect(viewWindowFor(null, 'cov')).toBeNull();
  });

  it('compares every field', () => {
    expect(sameViewWindow(win(), win())).toBe(true);
    expect(sameViewWindow(win(), win({ entity: 'chr2' }))).toBe(false);
    expect(sameViewWindow(null, win())).toBe(false);
    expect(sameViewWindow(win({ entityAliases: ['a'] }), win({ entityAliases: ['a'] }))).toBe(true);
    expect(sameViewWindow(win({ entityAliases: ['a'] }), win({ entityAliases: ['b'] }))).toBe(false);
    expect(sameViewWindow(win({ entityAliases: ['a'] }), win())).toBe(false);
  });
});

describe('link groups', () => {
  it('a grouped window reaches only its own group', () => {
    const grouped = win({ group: 'chr8' });
    expect(viewWindowFor(grouped, 'other', 'chr8')).toEqual(grouped);
    expect(viewWindowFor(grouped, 'other')).toBeNull();
    expect(viewWindowFor(grouped, 'other', 'chr7')).toBeNull();
    expect(viewWindowFor(win(), 'other', 'chr8')).toBeNull();
    expect(viewWindowFor(win(), 'other')).not.toBeNull();
  });

  it('the group is part of what makes two windows the same', () => {
    expect(sameViewWindow(win(), win({ group: 'g' }))).toBe(false);
    expect(sameViewWindow(win({ group: 'g' }), win({ group: 'g' }))).toBe(true);
  });
});

describe('one window per link group', () => {
  it('two groups do not overwrite each other', () => {
    const store = createViewWindowStore();
    const a = win({ sourceIndex: 'jb-a', group: 'a', start: 1, end: 2 });
    const b = win({ sourceIndex: 'jb-b', group: 'b', start: 5, end: 6 });
    store.publish(a);
    store.publish(b);
    expect(store.get('a')).toEqual(a);
    expect(store.get('b')).toEqual(b);
    expect(store.get()).toBeNull();
    const plain = win({ sourceIndex: 'jb-c' });
    store.publish(plain);
    expect(store.get()).toEqual(plain);
    expect(store.get('a')).toEqual(a);
  });

  it('a late tile reads the latest window of its own group', () => {
    const store = createViewWindowStore();
    store.publish(win({ group: 'a', end: 99 }));
    store.publish(win({ sourceIndex: 'other', group: 'b' }));
    expect(viewWindowFor(store.get('a'), 'late', 'a')?.end).toBe(99);
  });

  it('a clear is scoped to its source and group', () => {
    const store = createViewWindowStore();
    store.publish(win({ sourceIndex: 'x', group: 'a' }));
    store.publish(win({ sourceIndex: 'y', group: 'b' }));
    const listener = vi.fn();
    store.subscribe(listener);
    store.publish(null, 'x', 'b');
    expect(listener).not.toHaveBeenCalled();
    store.publish(null, 'x', 'a');
    expect(store.get('a')).toBeNull();
    expect(store.get('b')?.sourceIndex).toBe('y');
    store.publish(null, 'y');
    expect(store.get('b')).toBeNull();
  });
});
