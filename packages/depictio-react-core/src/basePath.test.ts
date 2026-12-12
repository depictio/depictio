import { describe, expect, it } from 'vitest';

import { stripBasePath, withBasePath } from './basePath';

const BASE = '/user/x/proxy/8058';

describe('withBasePath', () => {
  it('prefixes a root-relative path', () => {
    expect(withBasePath(BASE, '/dashboards')).toBe(`${BASE}/dashboards`);
    expect(withBasePath(BASE, '/dashboard/abc?version=1#f')).toBe(
      `${BASE}/dashboard/abc?version=1#f`,
    );
    expect(withBasePath(BASE, '/')).toBe(`${BASE}/`);
  });

  it('applies once, so wrapping twice is safe', () => {
    const once = withBasePath(BASE, '/projects');
    expect(withBasePath(BASE, once)).toBe(once);
    expect(withBasePath(BASE, `${BASE}?a=1`)).toBe(`${BASE}?a=1`);
  });

  it('leaves alone what is not a path of this app', () => {
    for (const other of [
      'https://depictio.github.io/docs',
      '//cdn.example.org/x.js',
      'data:image/png;base64,AAAA',
      'blob:http://host/1234',
      '#section',
      '?focus=1',
      'relative/path',
      '',
    ]) {
      expect(withBasePath(BASE, other)).toBe(other);
    }
    expect(withBasePath(BASE, undefined)).toBeUndefined();
    expect(withBasePath(BASE, null)).toBeNull();
  });

  it('is the identity without a base', () => {
    expect(withBasePath('', '/dashboards')).toBe('/dashboards');
  });
});

describe('stripBasePath', () => {
  it('returns the path as the app routes it', () => {
    expect(stripBasePath(BASE, `${BASE}/dashboard/abc`)).toBe('/dashboard/abc');
    expect(stripBasePath(BASE, BASE)).toBe('/');
    // Reached directly (SSH tunnel, headless screenshot): nothing to strip.
    expect(stripBasePath(BASE, '/dashboard/abc')).toBe('/dashboard/abc');
    // A sibling port is not under the base.
    expect(stripBasePath(BASE, `${BASE}1/dashboards`)).toBe(`${BASE}1/dashboards`);
    expect(stripBasePath('', '/dashboards')).toBe('/dashboards');
  });
});
