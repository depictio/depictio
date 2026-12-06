/**
 * Live preview for the Map builder. Pulls rows directly from
 * /deltatables/preview/{dc_id} and renders a Plotly scatter_map (or
 * density_map) inline, so the user sees an actual DC-specific map without
 * a save round-trip.
 *
 * Choropleth needs a geojson DC + feature ID lookup, which isn't doable
 * client-side from preview rows alone — that case falls back to a summary.
 *
 * A country map (`choropleth_country`) needs no geometry beyond what Plotly
 * ships, so it previews: rows are aggregated per country here, over the same
 * sample, and drawn with Plotly's own ISO-3 / country-name matching. ISO 2
 * codes are only resolved server-side (the matching table lives there), so that
 * mode previews after save.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { Stack, Text, useMantineColorScheme } from '@mantine/core';
import Plot from 'react-plotly.js';
import {
  assignColors,
  categoriesByCount,
  categoryChip,
  collapseMapAttribution,
  countryCategoryLegend,
  countryColorscale,
  countryGeoLayout,
  countryScaleLegend,
  noDataLegendTrace,
  valueTicks,
  ensureGeoTopojson,
  fetchDataCollectionPreview,
  plotChrome,
} from 'depictio-react-core';
import type { PreviewResult } from 'depictio-react-core';
import { useBuilderStore } from '../store/useBuilderStore';
import { useBuilderPreviewFilters } from '../useBuilderPreviewFilters';
import PreviewPanel from '../shared/PreviewPanel';

interface MapConfig {
  map_type?: string;
  lat_column?: string;
  lon_column?: string;
  color_column?: string;
  size_column?: string;
  hover_columns?: string[];
  map_style?: string;
  opacity?: number;
  locations_column?: string;
  location_mode?: string;
  geo_scope?: string;
  geo_projection?: string;
  choropleth_aggregation?: string;
  color_continuous_scale?: string;
  value_format?: string;
}

/** The most frequent value per country, ties to the first alphabetically
 *  (server: `_mode_by_location`). */
function modeByCountry(
  rows: Array<Record<string, unknown>>,
  locationsColumn: string,
  valueColumn: string,
): { locations: string[]; categories: string[] } {
  const counts = new Map<string, Map<string, number>>();
  for (const row of rows) {
    const loc = row?.[locationsColumn];
    const cell = row?.[valueColumn];
    if (loc == null || String(loc).trim() === '' || cell == null) continue;
    const key = String(loc).trim();
    const bucket = counts.get(key) ?? new Map<string, number>();
    bucket.set(String(cell), (bucket.get(String(cell)) ?? 0) + 1);
    counts.set(key, bucket);
  }
  const locations: string[] = [];
  const categories: string[] = [];
  for (const [loc, bucket] of counts) {
    const best = [...bucket.entries()].sort(
      (a, b) =>
        b[1] - a[1] ||
        a[0].toLowerCase().localeCompare(b[0].toLowerCase()) ||
        a[0].localeCompare(b[0]),
    )[0];
    locations.push(loc);
    categories.push(best[0]);
  }
  return { locations, categories };
}

/** One value per country from the sample rows: the aggregation of the value
 *  column, or the number of rows when there is none. Mirrors the server's
 *  `_aggregate_by_location` for the aggregations a sample can answer. */
function aggregateByCountry(
  rows: Array<Record<string, unknown>>,
  locationsColumn: string,
  valueColumn: string | undefined,
  aggregation: string | undefined,
): { locations: string[]; values: number[] } {
  // `count` counts rows, or a value column's non-null values of any type (as
  // pandas does); every other aggregation reads numbers.
  const agg = aggregation ?? (valueColumn ? 'last' : 'count');
  const groups = new Map<string, number[]>();
  for (const row of rows) {
    const loc = row?.[locationsColumn];
    if (loc == null || String(loc).trim() === '') continue;
    const key = String(loc).trim();
    const cell = valueColumn ? row?.[valueColumn] : 1;
    const raw = agg === 'count' ? (cell == null ? NaN : 1) : Number(cell);
    const bucket = groups.get(key) ?? [];
    if (Number.isFinite(raw)) bucket.push(raw);
    groups.set(key, bucket);
  }
  const locations: string[] = [];
  const values: number[] = [];
  for (const [loc, nums] of groups) {
    if (!nums.length) continue;
    let value: number;
    if (agg === 'count') value = nums.length;
    // No aggregation: the server draws each row as written, so the country
    // shows the last one painted.
    else if (agg === 'last') value = nums[nums.length - 1];
    else if (agg === 'mean') value = nums.reduce((a, b) => a + b, 0) / nums.length;
    else if (agg === 'min') value = Math.min(...nums);
    else if (agg === 'max') value = Math.max(...nums);
    else value = nums.reduce((a, b) => a + b, 0);
    locations.push(loc);
    values.push(value);
  }
  return { locations, values };
}

const MapPreview: React.FC = () => {
  const dcId = useBuilderStore((s) => s.dcId);
  const config = useBuilderStore((s) => s.config) as MapConfig;

  const [data, setData] = useState<PreviewResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const previewFilters = useBuilderPreviewFilters();
  const filterKey = JSON.stringify(previewFilters);

  const { colorScheme } = useMantineColorScheme();
  const scheme = colorScheme === 'dark' ? 'dark' : 'light';
  const cols = useBuilderStore((s) => s.cols);
  const isCountry = config.map_type === 'choropleth_country';
  const hasInputs = isCountry
    ? Boolean(config.locations_column)
    : Boolean(config.lat_column && config.lon_column);

  useEffect(() => {
    if (!dcId || !hasInputs) {
      setData(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    fetchDataCollectionPreview(dcId, 200, previewFilters)
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch((e) => {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dcId, hasInputs, config.lat_column, config.lon_column, config.locations_column, filterKey]);

  // Country map: aggregated per country, drawn on a geo subplot.
  const countryFig = useMemo(() => {
    const locationsColumn = config.locations_column;
    if (!isCountry || !data?.rows?.length || !locationsColumn) return null;
    const mode = config.location_mode ?? 'iso3';
    if (mode === 'iso2') return null;
    const rows = data.rows as Array<Record<string, unknown>>;
    const locationmode = mode === 'country_names' ? 'country names' : 'ISO-3';
    const opacity = typeof config.opacity === 'number' ? config.opacity : 0.8;
    const chrome = plotChrome(scheme);
    const line = { color: chrome.surface, width: 0.5 };
    const layout = {
      autosize: true,
      margin: { l: 0, r: 0, t: 4, b: 4 },
      geo: countryGeoLayout(config.geo_scope, scheme, config.geo_projection),
      paper_bgcolor: 'rgba(0,0,0,0)',
      font: { color: chrome.text },
    } as Partial<Plotly.Layout>;

    const valueType = cols.find((c) => c.name === config.color_column)?.type;
    const textValue = valueType ? !/^(u?int|float|number|numeric)/.test(valueType) : false;
    if (config.color_column && (config.choropleth_aggregation === 'mode' || textValue)) {
      // Qualitative: one trace per category, the palette's colours in order.
      const { locations, categories } = modeByCountry(rows, locationsColumn, config.color_column);
      if (!locations.length) return null;
      const colors = assignColors(categories, { scheme });
      const counts = new Map<string, number>();
      for (const cat of categories) counts.set(cat, (counts.get(cat) ?? 0) + 1);
      const order = categoriesByCount(counts);
      return {
        data: [
          ...order.map((cat) => {
          const locs = locations.filter((_, i) => categories[i] === cat);
          return {
            type: 'choropleth',
            name: categoryChip(cat, counts.get(cat) ?? 0),
            locations: locs,
            z: locs.map(() => 1),
            locationmode,
            colorscale: [
              [0, colors.get(cat) ?? chrome.muted],
              [1, colors.get(cat) ?? chrome.muted],
            ],
            showscale: false,
            showlegend: true,
            marker: { opacity, line },
            hovertemplate: `<b>%{location}</b><br>${config.color_column}: <b>${cat}</b><extra></extra>`,
          };
          }),
          noDataLegendTrace(scheme),
        ] as unknown as Plotly.Data[],
        layout: {
          ...layout,
          showlegend: true,
          legend: countryCategoryLegend(scheme, config.color_column),
        } as Partial<Plotly.Layout>,
      };
    }

    const { locations, values } = aggregateByCountry(
      rows,
      locationsColumn,
      config.color_column,
      config.choropleth_aggregation,
    );
    if (!locations.length) return null;
    const lo = Math.min(...values);
    const hi = Math.max(...values);
    const ticks = valueTicks(lo, hi, values.every((v) => Number.isInteger(v)));
    const scale = countryScaleLegend(
      scheme,
      config.color_column ?? 'Rows',
      ticks.tickvals,
      config.value_format || ticks.tickFormat,
    );
    const hoverFormat = config.value_format || ticks.hoverFormat;
    return {
      data: [
        {
          type: 'choropleth',
          locations,
          z: values,
          locationmode,
          colorscale: countryColorscale(config.color_continuous_scale, scheme),
          marker: { opacity, line },
          colorbar: scale.colorbar,
          hovertemplate: `<b>%{location}</b><br>${config.color_column ?? 'Rows'}: <b>%{z:${hoverFormat}}</b><extra></extra>`,
        },
        noDataLegendTrace(scheme),
      ] as unknown as Plotly.Data[],
      layout: { ...layout, showlegend: true, legend: scale.legend } as Partial<Plotly.Layout>,
    };
  }, [
    isCountry,
    data,
    cols,
    scheme,
    config.locations_column,
    config.location_mode,
    config.geo_scope,
    config.geo_projection,
    config.color_continuous_scale,
    config.value_format,
    config.color_column,
    config.choropleth_aggregation,
    config.opacity,
  ]);

  const [geoReady, setGeoReady] = useState(false);
  useEffect(() => {
    if (!countryFig) {
      setGeoReady(false);
      return;
    }
    let cancelled = false;
    ensureGeoTopojson({
      data: countryFig.data as unknown[],
      layout: countryFig.layout as Record<string, unknown>,
    }).then(() => {
      if (!cancelled) setGeoReady(true);
    });
    return () => {
      cancelled = true;
    };
  }, [countryFig]);

  const fig = useMemo(() => {
    if (isCountry) return null;
    if (!data?.rows?.length || !config.lat_column || !config.lon_column) return null;
    const lats: number[] = [];
    const lons: number[] = [];
    const colors: (number | string)[] = [];
    const sizes: number[] = [];
    const texts: string[] = [];
    for (const row of data.rows) {
      const la = Number(row?.[config.lat_column]);
      const lo = Number(row?.[config.lon_column]);
      if (!Number.isFinite(la) || !Number.isFinite(lo)) continue;
      lats.push(la);
      lons.push(lo);
      if (config.color_column) colors.push(row?.[config.color_column] as number | string);
      if (config.size_column) {
        const s = Number(row?.[config.size_column]);
        sizes.push(Number.isFinite(s) ? s : 8);
      }
      if (config.hover_columns?.length) {
        texts.push(
          config.hover_columns
            .map((c) => `${c}: ${row?.[c] ?? '—'}`)
            .join('<br>'),
        );
      }
    }
    if (!lats.length) return null;

    const isDensity = config.map_type === 'density_map';
    const opacity =
      typeof config.opacity === 'number' ? config.opacity : 0.8;
    const mapStyle = config.map_style || 'carto-positron';

    const trace: Plotly.Data = isDensity
      ? ({
          type: 'densitymapbox',
          lat: lats,
          lon: lons,
          z: colors.length ? colors : lats.map(() => 1),
          opacity,
          radius: 20,
        } as unknown as Plotly.Data)
      : ({
          type: 'scattermapbox',
          mode: 'markers',
          lat: lats,
          lon: lons,
          marker: {
            size: sizes.length ? sizes : 8,
            color: colors.length ? colors : undefined,
            colorscale: colors.length ? 'Viridis' : undefined,
            opacity,
          },
          text: texts.length ? texts : undefined,
          hoverinfo: texts.length ? 'text' : 'lat+lon',
        } as unknown as Plotly.Data);

    const meanLat = lats.reduce((a, b) => a + b, 0) / lats.length;
    const meanLon = lons.reduce((a, b) => a + b, 0) / lons.length;

    return {
      data: [trace],
      layout: {
        autosize: true,
        margin: { l: 0, r: 0, t: 0, b: 0 },
        mapbox: {
          style: mapStyle,
          center: { lat: meanLat, lon: meanLon },
          zoom: 2,
        },
      } as Partial<Plotly.Layout>,
    };
  }, [isCountry, data, config.lat_column, config.lon_column, config.color_column, config.size_column, config.map_type, config.map_style, config.opacity, config.hover_columns]);

  if (isCountry) {
    if (!config.locations_column) {
      return (
        <PreviewPanel
          minHeight={320}
          empty
          emptyMessage="Pick the column holding the countries to preview the map."
        />
      );
    }
    if ((config.location_mode ?? 'iso3') === 'iso2') {
      return (
        <PreviewPanel minHeight={320}>
          <Text size="sm">ISO 2 codes are matched on the server: the map renders after save.</Text>
        </PreviewPanel>
      );
    }
    return (
      <PreviewPanel minHeight={320} loading={loading} error={error}>
        {countryFig && geoReady && (
          <Plot
            data={countryFig.data}
            layout={countryFig.layout}
            config={{ displaylogo: false, responsive: true }}
            useResizeHandler
            style={{ width: '100%', height: 320 }}
          />
        )}
        {!loading && !error && !countryFig && data && (
          <Text size="sm" c="dimmed">
            No country to draw in the first rows of this collection.
          </Text>
        )}
      </PreviewPanel>
    );
  }

  if (!config.lat_column || !config.lon_column) {
    return (
      <PreviewPanel
        minHeight={320}
        empty
        emptyMessage="Pick latitude and longitude columns to preview the map."
      />
    );
  }

  if (config.map_type === 'choropleth_map') {
    return (
      <PreviewPanel minHeight={320}>
        <Stack gap="xs">
          <Text size="sm">
            Choropleth maps need a GeoJSON data collection — preview will render
            after save.
          </Text>
          <Text size="xs" c="dimmed">
            Configured: <code>{config.lat_column}</code> / <code>{config.lon_column}</code>,
            color by <code>{config.color_column || 'none'}</code>
          </Text>
        </Stack>
      </PreviewPanel>
    );
  }

  return (
    <PreviewPanel minHeight={320} loading={loading} error={error}>
      {fig && (
        <Plot
          data={fig.data}
          layout={fig.layout}
          config={{ displaylogo: false, responsive: true }}
          useResizeHandler
          style={{ width: '100%', height: 320 }}
          onInitialized={(_f, gd) => collapseMapAttribution(gd)}
          onUpdate={(_f, gd) => collapseMapAttribution(gd)}
        />
      )}
    </PreviewPanel>
  );
};

export default MapPreview;
