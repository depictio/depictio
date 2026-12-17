// Fail when a component type is given a colour outside the shared palette.
//
// `packages/depictio-react-core/src/componentTypeMeta.ts` is the one place that
// says which colour a component type has. A surface that keeps its own
// `{ figure: '#9966cc' }` map drifts from the type grid (Tool Studio, the
// catalog KPI bar and the Monitoring tasks pane all did). This scans source for
// a component-type key given a colour literal on the same line, and for the two
// non-brand type accents anywhere outside the module, and exits 1 on a hit.
//
//   pnpm run check:type-colours

import { readFile, readdir } from 'node:fs/promises';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = join(HERE, '../../..');
const ROOTS = [join(REPO, 'depictio/viewer/src'), join(REPO, 'packages')];
const EXTENSIONS = new Set(['.ts', '.tsx']);

const TYPES = 'figure|card|interactive|table|multiqc|image|jbrowse|advanced_viz|highlight|map|text';
const COLOUR = String.raw`(?:#[0-9a-fA-F]{3,8}|var\(--(?:mantine|cl)-[^'"\s)]*\)?|(?:blue|cyan|grape|gray|green|indigo|lime|orange|pink|red|teal|violet|yellow|dark))`;
// `figure: '#9966cc'`, `card: { color: 'teal' }`, `table: { name: 'Table', color: '#6495ed' }`.
const TYPE_COLOURED = new RegExp(
  String.raw`\b(?:${TYPES})['"]?\s*:\s*(?:\{[^}]*?\b(?:color|accent|colour)\s*:\s*)?['"]${COLOUR}['"]`,
);
// The two accents that are not in the brand palette: only the shared module may spell them.
const STRAY_ACCENT = /#(?:d6336c|e91e63)\b/i;

const ALLOWED = new Set([
  'packages/depictio-react-core/src/componentTypeMeta.ts',
  'packages/depictio-react-core/src/brandColors.ts',
  'packages/depictio-react-core/src/palettes.generated.ts',
  // Data-collection types (table, image, map...), not component types.
  'depictio/viewer/src/projects/dcTypeIcon.tsx',
]);

async function* walk(dir) {
  for (const entry of await readdir(dir, { withFileTypes: true }).catch(() => [])) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name !== 'node_modules' && entry.name !== 'dist') yield* walk(full);
    } else if (EXTENSIONS.has(entry.name.slice(entry.name.lastIndexOf('.')))) {
      yield full;
    }
  }
}

const hits = [];
for (const root of ROOTS) {
  for await (const file of walk(root)) {
    const rel = relative(REPO, file);
    if (ALLOWED.has(rel) || /\.test\.tsx?$/.test(rel) || rel.includes('node_modules')) continue;
    const lines = (await readFile(file, 'utf8')).split('\n');
    lines.forEach((text, i) => {
      if (TYPE_COLOURED.test(text) || STRAY_ACCENT.test(text)) {
        hits.push(`${rel}:${i + 1}: ${text.trim()}`);
      }
    });
  }
}

if (hits.length) {
  console.error('Component type colours must come from componentTypeVisual (depictio-react-core):\n');
  for (const h of hits) console.error('  ' + h);
  process.exit(1);
}
console.log('OK: no component type colour outside componentTypeMeta.ts');
