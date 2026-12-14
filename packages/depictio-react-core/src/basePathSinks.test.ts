/**
 * Behind a proxy the app lives under a path prefix, and a root path that skips
 * `appUrl` / `appPathname` (basePath.ts) sends the reader to the proxy's own
 * root: a 404 only that deployment sees. This reads the sources for the forms
 * such a site takes.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const REPO = fileURLToPath(new URL('../../../', import.meta.url));
const ROOTS = ['packages/depictio-react-core/src', 'depictio/viewer/src'];
/** Separate builds that are never served behind the app's proxy. */
const OTHER_BUILDS = ['static-runtime', 'catalog-preview'];

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return OTHER_BUILDS.includes(entry.name) ? [] : sources(path);
    return /\.tsx?$/.test(entry.name) && !entry.name.includes('.test.') ? [path] : [];
  });
}

/** The code without its comments, line numbers kept. */
function code(path: string): string {
  return readFileSync(path, 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, (c) => c.replace(/[^\n]/g, ''))
    .replace(/^\s*\/\/.*$/gm, '');
}

const RULES: [string, RegExp][] = [
  // `url.toString()` is a whole URL built from the address bar, prefix included.
  [
    'navigation without appUrl',
    /window\.(?:location\.(?:assign|replace)|open)\((?!\s*(?:appUrl\(|url\.toString\(\)|''|""|\)))/g,
  ],
  ['location.href set without appUrl', /window\.location\.href\s*=(?!=)(?!\s*appUrl\()/g],
  ['literal root href/src', /[^\w.](?:href|src)=(?:\{\s*)?["'`]\/(?!\/)/g],
  // `authFetch` applies the prefix itself, and `const API_BASE` must not rely on it.
  ['API path without appUrl', /(?<!appUrl\(\s*|authFetch\(\s*)['"`]\/depictio\/api/g],
  ['pathname read without appPathname', /window\.location\.pathname(?:\.(?:startsWith|match)\(|\s*===)/g],
  ['pathname matched without appPathname', /\.(?:test|exec)\(window\.location\.pathname\)/g],
];

describe('app paths leave through basePath', () => {
  const files = ROOTS.flatMap((root) => sources(join(REPO, root))).filter(
    (path) => !path.endsWith('basePath.ts'),
  );

  it('reads the sources', () => {
    expect(files.length).toBeGreaterThan(300);
  });

  it('has no site that skips the prefix', () => {
    const skips = files.flatMap((path) => {
      const text = code(path);
      return RULES.flatMap(([rule, pattern]) =>
        [...text.matchAll(pattern)].map((match) => {
          const line = text.slice(0, match.index).split('\n').length;
          return `${relative(REPO, path)}:${line} ${rule}`;
        }),
      );
    });
    expect(skips).toEqual([]);
  });
});
