/**
 * Every component builder offers the shared "About this component" field
 * (`DescriptionSection`), and every builder offers the section picker
 * (`PlacementSection`). `buildMetadata` saves `config.description` and
 * `section` for every type, so a builder without the control leaves them
 * writable from the YAML only (#1563, #1564).
 *
 * Source contract, like the other checks here: the viewer has no component
 * test harness. Run like advancedVizEdit.test.ts:
 *   pnpm --filter depictio-react-core exec vitest run --root ../../depictio/viewer tests/builder
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const BUILDERS: Record<string, string> = {
  card: 'card/CardBuilder.tsx',
  figure: 'figure/FigureUIMode.tsx',
  interactive: 'interactive/InteractiveBuilder.tsx',
  table: 'table/TableBuilder.tsx',
  map: 'map/MapBuilder.tsx',
  multiqc: 'multiqc/MultiQCBuilder.tsx',
  image: 'image/ImageBuilder.tsx',
  text: 'text/TextBuilder.tsx',
  highlight: 'highlight/HighlightBuilder.tsx',
  advanced_viz: 'advanced_viz/AdvancedVizBuilder.tsx',
  jbrowse: 'jbrowse/JBrowseBuilder.tsx',
};

const read = (rel: string) =>
  readFileSync(resolve(__dirname, '../../src/builder', rel), 'utf8');

describe.each(Object.entries(BUILDERS))('%s builder', (_type, file) => {
  const src = read(file);
  it('offers the shared Description field', () => {
    expect(src).toMatch(/<DescriptionSection\b/);
  });
  it('offers the section picker', () => {
    expect(src).toMatch(/<PlacementSection\b/);
  });
});

describe('Description field is one component', () => {
  it.each(Object.entries(BUILDERS))('%s has no private Description input', (_t, file) => {
    expect(read(file)).not.toMatch(/label="Description"/);
  });
});
