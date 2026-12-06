/**
 * The "expected shape" help for sankey and the clustered heatmap: the why-not
 * text on a tile, the example CSV, and the long-format heatmap bindings.
 *
 * Run like kindPicker.test.ts (the viewer package has no vitest of its own).
 */
import { describe, expect, it } from 'vitest';
import type { VizKindSuggestion } from 'depictio-react-core';
import {
  bindingKey,
  buildAdvancedVizConfigBlob,
  heatmapShapeOverrides,
  mergedPresetConfig,
  rolesFromConfigBlob,
} from '../../src/builder/advanced_viz/configBlob';
import { exampleCsv, whyNotLines } from '../../src/builder/advanced_viz/kindPicker';

const suggestion = (
  viz_kind: string,
  score: number,
  extra: Partial<VizKindSuggestion> = {},
): VizKindSuggestion => ({
  viz_kind,
  score,
  role_candidates: {},
  unmet_roles: [],
  weak_roles: [],
  ...extra,
});

describe('whyNotLines', () => {
  it('says in words why a table does not fit, with the roles no column fills', () => {
    const s = suggestion('complex_heatmap', 0.25, {
      match: 'weak',
      reasons: ['needs a wide numeric matrix (8+ float columns, has 1)'],
      unmet_roles: ['index'],
    });
    expect(whyNotLines(s)).toEqual([
      'needs a wide numeric matrix (8+ float columns, has 1)',
      'missing: index',
    ]);
  });

  it('does not print the evidence of a pickable match as a misfit', () => {
    // A shape match under the bar fits; its reasons say why it does.
    const s = suggestion('complex_heatmap', 0.7, {
      match: 'shape',
      reasons: ['long table: funder (rows) x country (columns), cells from success_rate'],
    });
    expect(whyNotLines(s)).toEqual([]);
    const sankey = suggestion('sankey', 0.7, { match: 'shape', reasons: ['2 categorical columns'] });
    expect(whyNotLines(sankey)).toEqual([]);
    // A role no column fills is still worth saying.
    expect(whyNotLines({ ...s, unmet_roles: ['index'] })).toEqual(['missing: index']);
  });

  it('reads the reasons of an older backend (no match) as before', () => {
    const s = suggestion('sankey', 0.25, { reasons: ['needs 2+ categorical columns'] });
    expect(whyNotLines(s)).toEqual(['needs 2+ categorical columns']);
  });

  it('is silent for a recommended kind, and without a suggestion', () => {
    expect(whyNotLines(suggestion('volcano', 1, { match: 'named', reasons: ['x'] }))).toEqual([]);
    expect(whyNotLines(undefined)).toEqual([]);
  });
});

describe('exampleCsv', () => {
  it('writes the header and every line, ending with a newline', () => {
    const csv = exampleCsv({
      header: ['funder', 'country', 'success_rate'],
      rows: [
        ['Research Council', 'France', 0.31],
        ['Foundation', 'Spain', 0.09],
      ],
    });
    expect(csv).toBe(
      'funder,country,success_rate\nResearch Council,France,0.31\nFoundation,Spain,0.09\n',
    );
  });

  it('quotes cells holding a comma, a quote or a line break', () => {
    const csv = exampleCsv({
      header: ['a', 'b'],
      rows: [
        ['x, y', 'say "hi"'],
        ['l1\nl2', 3],
      ],
    });
    expect(csv).toBe('a,b\n"x, y","say ""hi"""\n"l1\nl2",3\n');
  });
});

describe('long-format heatmap bindings', () => {
  it('saves the row, column and value roles under the config keys the model reads', () => {
    const blob = buildAdvancedVizConfigBlob('complex_heatmap', {
      long_row: 'funder',
      long_col: 'country',
      long_value: 'success_rate',
    });
    expect(blob).toMatchObject({
      viz_kind: 'complex_heatmap',
      long_row_column: 'funder',
      long_col_column: 'country',
      long_value_column: 'success_rate',
    });
    expect(blob).not.toHaveProperty('long_row_col');
  });

  it('reads them back into roles when a saved component is edited', () => {
    expect(
      rolesFromConfigBlob('complex_heatmap', {
        viz_kind: 'complex_heatmap',
        long_row_column: 'funder',
        long_col_column: 'country',
        long_value_column: 'success_rate',
        long_aggregation: 'sum',
      }),
    ).toEqual({ long_row: 'funder', long_col: 'country', long_value: 'success_rate' });
  });

  it('keeps the aggregation as a viz-control extra, not a binding', () => {
    const blob = buildAdvancedVizConfigBlob(
      'complex_heatmap',
      { long_row: 'a', long_col: 'b', long_value: 'c' },
      { long_aggregation: 'sum' },
    );
    expect(blob.long_aggregation).toBe('sum');
  });

  it('a sankey weight is the generic value column', () => {
    expect(bindingKey('sankey', 'value')).toBe('value_col');
    expect(bindingKey('complex_heatmap', 'long_row')).toBe('long_row_column');
    expect(buildAdvancedVizConfigBlob('sankey', { steps: ['a', 'b'], value: 'n' })).toMatchObject({
      step_cols: ['a', 'b'],
      value_col: 'n',
    });
  });
});

describe('heatmap table-shape switch on a saved heatmap', () => {
  // A matrix heatmap saved with its sample columns.
  const saved = {
    viz_kind: 'complex_heatmap',
    index_column: 'gene',
    value_columns: ['sample_1', 'sample_2'],
  };
  const longMapping = { long_row: 'funder', long_col: 'country', long_value: 'rate' };

  it('does not carry the matrix sample columns into the long list', () => {
    const overrides = heatmapShapeOverrides(saved, null, 'long');
    const blob = buildAdvancedVizConfigBlob(
      'complex_heatmap',
      longMapping,
      mergedPresetConfig({ config: saved, viz_overrides: overrides }),
    );
    // The pivot's columns are countries: a stale sample list fails the tile.
    expect(blob.value_columns ?? null).toBeNull();
    expect(blob.long_row_column).toBe('funder');
  });

  it('drops a template pattern too', () => {
    const template = { viz_kind: 'complex_heatmap', value_columns_pattern: '^S\\d+$' };
    const overrides = heatmapShapeOverrides(template, null, 'long');
    const blob = buildAdvancedVizConfigBlob(
      'complex_heatmap',
      longMapping,
      mergedPresetConfig({ config: template, viz_overrides: overrides }),
    );
    expect(blob.value_columns_pattern ?? null).toBeNull();
  });

  it('back to the matrix restores what was saved, without the long keys', () => {
    const toLong = heatmapShapeOverrides(saved, null, 'long');
    const back = heatmapShapeOverrides(saved, toLong, 'matrix');
    const blob = buildAdvancedVizConfigBlob(
      'complex_heatmap',
      { index: 'gene' },
      mergedPresetConfig({ config: saved, viz_overrides: back }),
    );
    expect(blob.value_columns).toEqual(['sample_1', 'sample_2']);
    expect(blob.long_row_column ?? null).toBeNull();
  });

  it('back to the matrix from a saved long list clears its keys', () => {
    const savedLong = {
      viz_kind: 'complex_heatmap',
      long_row_column: 'funder',
      long_col_column: 'country',
      long_value_column: 'rate',
      long_aggregation: 'sum',
    };
    const back = heatmapShapeOverrides(savedLong, null, 'matrix');
    const blob = buildAdvancedVizConfigBlob(
      'complex_heatmap',
      { index: 'funder' },
      mergedPresetConfig({ config: savedLong, viz_overrides: back }),
    );
    expect(blob.long_row_column ?? null).toBeNull();
    expect(blob.long_col_column ?? null).toBeNull();
    expect(blob.long_value_column ?? null).toBeNull();
    expect(blob.long_aggregation).toBe('mean');
  });
});
