import { describe, expect, it } from 'vitest';

import {
  categoriesByCount,
  categoryChip,
  countryCategoryLegend,
  countryGeoLayout,
  countryScaleLegend,
  geoFrame,
  noDataColor,
  noDataLegendTrace,
  valueTicks,
} from './countryMapStyle';

// The same cases as the server's `TestValueTicks`
// (depictio/tests/api/v1/test_map_render_country.py): the builder preview and
// a saved tile must label the bar alike.
describe('valueTicks', () => {
  it('labels both ends and rounded steps that keep clear of them', () => {
    expect(valueTicks(60, 1126, true)).toEqual({
      tickvals: [60, 250, 500, 750, 1126],
      tickFormat: ',.0f',
      hoverFormat: ',.1~f',
    });
    expect(valueTicks(0, 10, true).tickvals).toEqual([0, 2, 4, 6, 8, 10]);
  });

  it('picks decimals from the step', () => {
    expect(valueTicks(0, 1, false)).toEqual({
      tickvals: [0, 0.2, 0.4, 0.6, 0.8, 1],
      tickFormat: ',.1f',
      hoverFormat: ',.2~f',
    });
    const quarter = valueTicks(0, 12.5, false);
    expect(quarter.tickvals).toEqual([0, 2.5, 5, 7.5, 10, 12.5]);
    expect(quarter.tickFormat).toBe(',.1f');
  });

  it('never steps below one on whole numbers', () => {
    expect(valueTicks(1, 3, true).tickvals).toEqual([1, 2, 3]);
  });

  it('gives a single tick for a single value', () => {
    expect(valueTicks(5, 5, true).tickvals).toEqual([5]);
  });
});

// The server's `test_projection_frames_match_the_viewer` checks the same cases.
describe('geoFrame', () => {
  it('draws the world in Robinson by default', () => {
    expect(geoFrame('world').projection).toEqual({ type: 'robinson' });
    expect(geoFrame('world', 'auto').projection).toEqual({ type: 'robinson' });
    expect(countryGeoLayout(undefined, 'light').projection).toEqual({ type: 'robinson' });
  });

  it('clamps Mercator to sensible latitudes', () => {
    expect(geoFrame('world', 'mercator').lataxis.range).toEqual([-55, 75]);
  });

  it('turns a region in a world projection to its middle', () => {
    expect(geoFrame('south america', 'mercator').projection).toEqual({
      type: 'mercator',
      rotation: { lon: -60 },
    });
    expect(geoFrame('asia', 'equal earth').projection).toEqual({
      type: 'equal earth',
      rotation: { lon: 88 },
    });
  });

  it('keeps the region projection for auto or an unknown name', () => {
    expect(geoFrame('europe', 'polar').projection.type).toBe('conic conformal');
    expect(countryGeoLayout('europe', 'dark', 'auto').projection).toMatchObject({
      type: 'conic conformal',
    });
  });
});

describe('category legend', () => {
  it('orders chips by countries covered, ties by name, Other last', () => {
    const counts = new Map([
      ['Other', 30],
      ['physics', 4],
      ['Biology', 12],
      ['Chemistry', 4],
    ]);
    expect(categoriesByCount(counts)).toEqual(['Biology', 'Chemistry', 'physics', 'Other']);
  });

  it('names a chip with its count', () => {
    expect(categoryChip('Life sciences', 18)).toBe('Life sciences · 18');
  });

  it('sits under the map, centred', () => {
    const legend = countryCategoryLegend('light', 'Field');
    expect(legend).toMatchObject({ orientation: 'h', xanchor: 'center', yanchor: 'top' });
  });
});

describe('scale legend', () => {
  it('lays the colour bar flat under the map with the No data chip beside it', () => {
    const { colorbar, legend } = countryScaleLegend('dark', 'Funding', [0, 5, 10], ',.0f');
    expect(colorbar).toMatchObject({
      orientation: 'h',
      yanchor: 'top',
      tickvals: [0, 5, 10],
      tickformat: ',.0f',
    });
    const barEnd = (colorbar.x as number) + (colorbar.len as number) / 2;
    expect(legend.x as number).toBeGreaterThan(barEnd);
    expect(legend.itemclick).toBe(false);
  });

  it('paints the No data chip in the no-data grey', () => {
    for (const scheme of ['light', 'dark'] as const) {
      const trace = noDataLegendTrace(scheme);
      expect(trace.name).toBe('No data');
      expect((trace.marker as { color: string }).color).toBe(noDataColor(scheme));
    }
  });
});
