import { describe, expect, it } from 'vitest';

import { buildTrack, isNumericType, suggestTrackBinding, trackCandidates } from './trackSuggest';

const col = (name: string, type = 'Float64') => ({ name, type });

describe('suggestTrackBinding', () => {
  it('reads a BED-like peak table as intervals', () => {
    expect(
      suggestTrackBinding([col('chrom', 'String'), col('start', 'Int64'), col('end', 'Int64'), col('peak_id', 'String')]),
    ).toEqual({ kind: 'rect', chrom_col: 'chrom', start_col: 'start', end_col: 'end', value_col: null });
  });

  it('a numeric score makes it bars', () => {
    const b = suggestTrackBinding([
      col('chrom', 'String'),
      col('start', 'Int64'),
      col('end', 'Int64'),
      col('peak_id', 'String'),
      col('score'),
    ]);
    expect(b).toMatchObject({ kind: 'bars', value_col: 'score' });
  });

  it('prefers a named signal over a generic count', () => {
    const b = suggestTrackBinding([
      col('chr', 'String'),
      col('bin_start', 'Int64'),
      col('n_reads', 'Int64'),
      col('insulation_score'),
    ]);
    expect(b).toMatchObject({ chrom_col: 'chr', start_col: 'bin_start', end_col: null, value_col: 'insulation_score' });
  });

  it('never takes a string column as the value', () => {
    expect(
      suggestTrackBinding([col('chrom', 'String'), col('start', 'Int64'), col('score', 'String')]),
    ).toMatchObject({ kind: 'rect', value_col: null });
  });

  it('needs a chromosome and a start', () => {
    expect(suggestTrackBinding([col('start', 'Int64'), col('value')])).toBeNull();
    expect(suggestTrackBinding([col('chrom', 'String'), col('value')])).toBeNull();
  });

  it('does not bind one column twice', () => {
    const b = suggestTrackBinding([col('chrom', 'String'), col('position', 'Int64'), col('score')]);
    expect(b?.start_col).toBe('position');
    expect(b?.end_col).toBeNull();
    expect(b?.value_col).toBe('score');
  });
});

describe('isNumericType', () => {
  it('knows the spellings the specs endpoint uses', () => {
    for (const t of ['int64', 'Int64', 'UInt32', 'float64', 'Float32', 'numeric', 'double']) expect(isNumericType(t)).toBe(true);
    for (const t of ['String', 'object', 'Utf8', 'boolean', undefined]) expect(isNumericType(t)).toBe(false);
  });
});

describe('trackCandidates', () => {
  const dcs = [
    { wf_id: 'w', dc_id: 'own', tag: 'contacts', columns: [col('chrom1', 'String'), col('start1', 'Int64')] },
    { wf_id: 'w', dc_id: 'peaks', tag: 'ctcf', columns: [col('chrom', 'String'), col('start', 'Int64')] },
    { wf_id: 'w', dc_id: 'plain', tag: 'samples', columns: [col('sample', 'String'), col('age', 'Int64')] },
    { wf_id: 'w', dc_id: 'used', tag: 'tads', columns: [col('chrom', 'String'), col('start', 'Int64')] },
  ];
  it('drops the tile own collection, non-genomic tables and tracks already added', () => {
    const out = trackCandidates(dcs, 'own', [{ kind: 'rect', dc_id: 'used' }]);
    expect(out.map((c) => c.dc_id)).toEqual(['peaks']);
  });
});

describe('buildTrack', () => {
  const c = { wf_id: 'w', dc_id: 'peaks', tag: 'ctcf' };
  const rect = { kind: 'rect' as const, chrom_col: 'chrom', start_col: 'start', end_col: 'end', value_col: null };
  it('writes the ids and only the value column of a bars track', () => {
    expect(buildTrack(c, rect)).toMatchObject({ kind: 'rect', dc_id: 'peaks', wf_id: 'w', label: 'ctcf', value_col: null });
    expect(buildTrack(c, { ...rect, kind: 'bars', value_col: 'score', label: ' CTCF ' })).toMatchObject({
      kind: 'bars',
      value_col: 'score',
      label: 'CTCF',
    });
  });
  it('refuses a bars track with no value column', () => {
    expect(buildTrack(c, { ...rect, kind: 'bars' })).toBeNull();
  });
});
