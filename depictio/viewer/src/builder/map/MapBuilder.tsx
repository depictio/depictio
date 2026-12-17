/**
 * Map builder. Mirrors design_map() in
 * depictio/dash/modules/map_component/design_ui.py — Plotly Express
 * scatter_map / density_map / choropleth_map with lat/lon/color/size pickers,
 * hover columns, map style, opacity, and cross-filter selection toggle.
 *
 * `choropleth_country` is the odd one out: a world map from a column of country
 * codes or names, drawn with Plotly's own country outlines. No lat/lon, no
 * basemap, no selection; it asks for the location column, how it is written,
 * the region to frame, and what to draw per country: a number (a value column
 * and how to aggregate it, or a row count) on a colour scale, or a category
 * (the most frequent value of a text column) in the palette's colours.
 */
import React, { useEffect, useState } from 'react';
import {
  MultiSelect,
  SegmentedControl,
  Select,
  Slider,
  Stack,
  Text,
  TextInput,
} from '@mantine/core';
import { fetchDataCollectionConfig } from 'depictio-react-core';
import { useBuilderStore } from '../store/useBuilderStore';
import ColumnSelect, { NUMERIC_TYPES } from '../shared/ColumnSelect';
import CrossFilterSection from '../shared/CrossFilterSection';
import DesignShell from '../shared/DesignShell';
import { BuilderSection, BuilderSections, Field } from '../shared/BuilderSections';
import DescriptionSection from '../shared/DescriptionSection';
import PlacementSection from '../shared/PlacementSection';
import MapPreview from './MapPreview';

const MAP_TYPES = [
  { value: 'scatter_map', label: 'Scatter (markers)' },
  { value: 'density_map', label: 'Density / heat' },
  { value: 'choropleth_map', label: 'Choropleth' },
  { value: 'choropleth_country', label: 'Countries (world map)' },
];

const LOCATION_MODES = [
  { value: 'iso3', label: 'ISO 3 codes (FRA, DEU)' },
  { value: 'iso2', label: 'ISO 2 codes (FR, DE)' },
  { value: 'country_names', label: 'Country names (France, Germany)' },
];

const NUMBER_AGGREGATIONS = ['sum', 'mean', 'min', 'max'];

const COUNTRY_AGGREGATIONS = [
  { value: 'count', label: 'Count' },
  { value: 'sum', label: 'Sum' },
  { value: 'mean', label: 'Mean' },
  { value: 'min', label: 'Min' },
  { value: 'max', label: 'Max' },
  { value: 'mode', label: 'Most frequent value (category)' },
];

// The region a country map frames (`geo_scope`, MAP_GEO_SCOPES server-side).
const GEO_SCOPES = [
  { value: 'world', label: 'World' },
  { value: 'europe', label: 'Europe' },
  { value: 'africa', label: 'Africa' },
  { value: 'asia', label: 'Asia' },
  { value: 'north america', label: 'North America' },
  { value: 'south america', label: 'South America' },
];

// How a country map projects its frame (`geo_projection`, MAP_GEO_PROJECTIONS
// server-side).
const GEO_PROJECTION_OPTIONS = [
  { value: 'auto', label: 'Automatic (Robinson for the world)' },
  { value: 'robinson', label: 'Robinson' },
  { value: 'natural earth', label: 'Natural Earth' },
  { value: 'equal earth', label: 'Equal Earth (true areas)' },
  { value: 'mercator', label: 'Mercator' },
];

// A short, curated list: the palette's own ramps first (they follow the
// dashboard's palette and the light / dark theme), two perceptually uniform
// multi-hue scales, two single-hue ones, and one diverging. Any other Plotly
// scale name still works from YAML.
const COLOR_SCALES = [
  {
    group: 'Sequential',
    items: [
      { value: 'theme_sequential', label: 'Palette (default)' },
      { value: 'Blues', label: 'Blues' },
      { value: 'Teal', label: 'Teal' },
      { value: 'Viridis', label: 'Viridis' },
      { value: 'Cividis', label: 'Cividis (colour-blind safe)' },
    ],
  },
  {
    group: 'Diverging',
    items: [{ value: 'theme_diverging', label: 'Palette diverging, centred on the median' }],
  },
];

const VALUE_FORMATS = [
  { value: '', label: 'Automatic' },
  { value: ',.0f', label: 'Whole number (1,234)' },
  { value: ',.1f', label: 'One decimal (1,234.5)' },
  { value: '.0%', label: 'Percent (12%), values from 0 to 1' },
  { value: '.1%', label: 'Percent (12.3%), values from 0 to 1' },
  { value: '~s', label: 'Compact (1.2k, 3.4M)' },
];

const MAP_STYLES = [
  { value: 'open-street-map', label: 'OpenStreetMap' },
  { value: 'carto-positron', label: 'Carto Light' },
  { value: 'carto-darkmatter', label: 'Carto Dark' },
];

const PLACEMENTS = [
  { value: 'grid', label: 'In grid' },
  { value: 'floating', label: 'Floating panel' },
];

const FLOATING_INITIAL_STATES = [
  { value: 'compact', label: 'Compact card' },
  { value: 'expanded', label: 'Expanded card' },
  { value: 'docked', label: 'Docked in the filter panel' },
  { value: 'hidden', label: 'Hidden' },
];

const OPACITY_MARKS = [
  { value: 0.2, label: '0.2' },
  { value: 0.5, label: '0.5' },
  { value: 0.8, label: '0.8' },
  { value: 1.0, label: '1.0' },
];

const MapBuilder: React.FC = () => {
  const config = useBuilderStore((s) => s.config) as {
    map_type?: string;
    title?: string;
    lat_column?: string;
    lon_column?: string;
    locations_column?: string;
    location_mode?: string;
    geo_scope?: string;
    geo_projection?: string;
    choropleth_aggregation?: string;
    color_continuous_scale?: string;
    value_format?: string;
    color_column?: string;
    size_column?: string;
    hover_columns?: string[];
    map_style?: string;
    opacity?: number;
    selection_enabled?: boolean;
    selection_column?: string;
    placement?: string;
    floating_initial_state?: string;
  };
  const patchConfig = useBuilderStore((s) => s.patchConfig);
  const cols = useBuilderStore((s) => s.cols);
  const dcId = useBuilderStore((s) => s.dcId);

  // When the picked DC has lat_column / lon_column hints (because it was
  // set when the collection was created), pre-fill
  // the Latitude / Longitude pickers — only if the user hasn't already chosen
  // values. Mirrors how the MultiQC builder reads DC-level config defaults.
  const [autofilledFromDc, setAutofilledFromDc] = useState(false);
  useEffect(() => {
    setAutofilledFromDc(false);
    if (!dcId) return;
    let cancelled = false;
    fetchDataCollectionConfig(dcId).then((cfg) => {
      if (cancelled) return;
      const props = cfg?.dc_specific_properties as
        | Record<string, unknown>
        | undefined;
      const latHint = props?.lat_column as string | undefined;
      const lonHint = props?.lon_column as string | undefined;
      // Re-read fresh config from the store so a column the user picked while
      // this fetch was in flight isn't clobbered by the stale closure value.
      const current = useBuilderStore.getState().config as {
        lat_column?: string;
        lon_column?: string;
      };
      const updates: { lat_column?: string; lon_column?: string } = {};
      if (latHint && !current.lat_column) updates.lat_column = latHint;
      if (lonHint && !current.lon_column) updates.lon_column = lonHint;
      if (Object.keys(updates).length > 0) {
        patchConfig(updates);
        setAutofilledFromDc(true);
      }
    });
    return () => {
      cancelled = true;
    };
    // Intentionally key only on `dcId` so we don't loop after patching `config`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dcId]);

  const mapType = config.map_type ?? 'scatter_map';
  const isCountry = mapType === 'choropleth_country';
  const mapStyle = config.map_style ?? 'carto-positron';
  const opacity = typeof config.opacity === 'number' ? config.opacity : 0.8;
  const selectionEnabled = !!config.selection_enabled;
  const placement = config.placement ?? 'grid';

  // A text column can only be drawn by category: its most frequent value per
  // country. A number can be aggregated, or drawn as a category too.
  const valueType = cols.find((c) => c.name === config.color_column)?.type;
  const valueIsNumeric = valueType ? NUMERIC_TYPES.has(valueType) : true;
  const qualitative =
    Boolean(config.color_column) &&
    (config.choropleth_aggregation === 'mode' || !valueIsNumeric);
  const aggregationOptions = COUNTRY_AGGREGATIONS.map((o) => ({
    ...o,
    disabled: !valueIsNumeric && NUMBER_AGGREGATIONS.includes(o.value),
  }));

  const allColumnOptions = cols.map((c) => ({
    value: c.name,
    label: `${c.name} (${c.type})`,
  }));

  const form = (
    <BuilderSections builder="map" required={['coordinates']}>
      <BuilderSection
        value="coordinates"
        icon="mdi:map-marker-radius"
        title={isCountry ? 'Map & countries' : 'Map & coordinates'}
        subtitle={
          isCountry
            ? 'The kind of map and the column holding the countries'
            : 'The kind of map and the latitude / longitude columns'
        }
      >
        <Stack gap="md">
          <Select
            label="Map type"
            data={MAP_TYPES}
            value={mapType}
            onChange={(val) =>
              // A country map has no selection to filter by, and a default
              // location mode keeps the saved component explicit.
              patchConfig(
                val === 'choropleth_country'
                  ? {
                      map_type: val,
                      selection_enabled: false,
                      location_mode: config.location_mode ?? 'iso3',
                      geo_scope: config.geo_scope ?? 'world',
                      geo_projection: config.geo_projection ?? 'auto',
                    }
                  : { map_type: val },
              )
            }
            allowDeselect={false}
          />

          {isCountry ? (
            <>
              <ColumnSelect
                label="Country column"
                description="A column of country codes or names. No GeoJSON needed: the country outlines come with the map."
                value={config.locations_column}
                onChange={(name) => patchConfig({ locations_column: name })}
                required
              />
              <Select
                label="Countries are written as"
                description="Values that match no country are listed on the map instead of being dropped silently."
                data={LOCATION_MODES}
                value={config.location_mode ?? 'iso3'}
                onChange={(val) => val && patchConfig({ location_mode: val })}
                allowDeselect={false}
              />
              <Select
                label="Region"
                description="The part of the world the map frames. Countries outside it are cut off."
                data={GEO_SCOPES}
                value={config.geo_scope ?? 'world'}
                onChange={(val) => val && patchConfig({ geo_scope: val })}
                allowDeselect={false}
                data-testid="map-geo-scope"
              />
              <Select
                label="Projection"
                description="How the round Earth is flattened. Automatic is Robinson for the world and the region's own projection otherwise."
                data={GEO_PROJECTION_OPTIONS}
                value={config.geo_projection ?? 'auto'}
                onChange={(val) => val && patchConfig({ geo_projection: val })}
                allowDeselect={false}
                data-testid="map-geo-projection"
              />
            </>
          ) : (
            <>
              <ColumnSelect
                label="Latitude Column"
                value={config.lat_column}
                onChange={(name) => patchConfig({ lat_column: name })}
                numericOnly
                required
              />

              <ColumnSelect
                label="Longitude Column"
                value={config.lon_column}
                onChange={(name) => patchConfig({ lon_column: name })}
                numericOnly
                required
              />

              {autofilledFromDc && (
                <Text size="xs" c="dimmed" mt={-8}>
                  Pre-filled from data collection metadata
                </Text>
              )}
            </>
          )}
        </Stack>
      </BuilderSection>

      <BuilderSection
        value="marks"
        icon="mdi:map-marker-multiple-outline"
        title="Marks"
        subtitle={
          isCountry
            ? "What each country is coloured by, and the hover tooltip's columns"
            : "Colour, size and the hover tooltip's columns"
        }
      >
        <Stack gap="md">
          <ColumnSelect
            label={isCountry ? 'Value column' : 'Color Column'}
            description={
              isCountry
                ? 'Optional. A number is drawn on a colour scale; a text column by category (its most frequent value per country). Without one, each country is coloured by its number of rows.'
                : undefined
            }
            value={config.color_column}
            onChange={(name, type) => {
              if (!isCountry) {
                patchConfig({ color_column: name ?? undefined });
                return;
              }
              // A text column cannot be summed: default it to its most
              // frequent value, and leave a number's aggregation as chosen.
              const numeric = type ? NUMERIC_TYPES.has(type) : true;
              const agg = config.choropleth_aggregation;
              patchConfig({
                color_column: name ?? undefined,
                ...(name && !numeric && (!agg || NUMBER_AGGREGATIONS.includes(agg))
                  ? { choropleth_aggregation: 'mode' }
                  : {}),
                ...(!name && agg === 'mode' ? { choropleth_aggregation: undefined } : {}),
              });
            }}
            clearable
          />

          {isCountry && (
            <Select
              label="Aggregation"
              description={
                valueIsNumeric
                  ? 'How the rows of one country are combined. Sum, mean, min and max need a value column; most frequent value colours by category.'
                  : 'A text column is drawn by category: the most frequent value of each country (ties go to the first alphabetically).'
              }
              data={aggregationOptions}
              value={config.choropleth_aggregation ?? null}
              onChange={(val) => patchConfig({ choropleth_aggregation: val ?? undefined })}
              placeholder={config.color_column ? 'None (values as they are)' : 'Count (default)'}
              clearable
              data-testid="map-aggregation"
            />
          )}

          {isCountry && !qualitative && (
            <>
              <Select
                label="Colour scale"
                description="Sequential for amounts and rates; diverging when above and below the middle both matter."
                data={COLOR_SCALES}
                value={config.color_continuous_scale ?? 'theme_sequential'}
                onChange={(val) =>
                  patchConfig({
                    color_continuous_scale: !val || val === 'theme_sequential' ? undefined : val,
                  })
                }
                allowDeselect={false}
                data-testid="map-color-scale"
              />
              <Select
                label="Number format"
                description="How values read on the colour bar and in the tooltip."
                data={VALUE_FORMATS}
                value={config.value_format ?? ''}
                onChange={(val) => patchConfig({ value_format: val || undefined })}
                allowDeselect={false}
              />
            </>
          )}

          {isCountry && qualitative && (
            <Text size="xs" c="dimmed">
              Coloured by category, in the dashboard&apos;s palette: a category pinned on the
              dashboard keeps its colour, and values past the palette&apos;s last colour are
              grouped as Other.
            </Text>
          )}

          {mapType === 'scatter_map' && (
            <ColumnSelect
              label="Size Column"
              value={config.size_column}
              onChange={(name) => patchConfig({ size_column: name })}
              numericOnly
              clearable
            />
          )}

          <MultiSelect
            label="Hover Columns"
            description="Columns to show on hover tooltip"
            data={allColumnOptions}
            value={config.hover_columns ?? []}
            onChange={(vals) => patchConfig({ hover_columns: vals })}
            searchable
            clearable
          />
        </Stack>
      </BuilderSection>

      <BuilderSection
        value="appearance"
        icon="mdi:palette-outline"
        title="Appearance"
        subtitle={isCountry ? "Title and opacity" : "Title, base map style and marker opacity"}
      >
        <Stack gap="md">
          <TextInput
            label="Title"
            value={config.title ?? ''}
            onChange={(e) => patchConfig({ title: e.currentTarget.value })}
          />

          {!isCountry && (
            <Field label="Map Style" description="The base map drawn under the marks.">
              <SegmentedControl
                data={MAP_STYLES}
                value={mapStyle}
                onChange={(val) => patchConfig({ map_style: val })}
                fullWidth
              />
            </Field>
          )}

          <Field
            label="Opacity"
            description={
              isCountry
                ? "How opaque the countries are."
                : "How opaque the marks are over the base map."
            }
          >
            <Slider
              min={0.1}
              max={1.0}
              step={0.1}
              value={opacity}
              onChange={(val) => patchConfig({ opacity: val })}
              marks={OPACITY_MARKS}
              mb="md"
            />
          </Field>
        </Stack>
      </BuilderSection>

      <BuilderSection
        value="display"
        icon="mdi:dock-window"
        title="Display"
        subtitle="A tile in the grid, or a floating panel on every tab"
      >
        <Field
          label="Shown as"
          description={
            placement === 'floating'
              ? 'The map leaves the grid and becomes a panel reachable from every tab of this dashboard, through the map button in the header. Viewers can float it, dock it in the filter panel or hide it.'
              : 'The map is a normal dashboard tile on this tab.'
          }
        >
          <SegmentedControl
            data={PLACEMENTS}
            value={placement}
            onChange={(val) => patchConfig({ placement: val })}
            fullWidth
          />
          {placement === 'floating' && (
            <Select
              label="Initial state"
              description="What viewers see on their first visit. Their own choice is remembered afterwards."
              data={FLOATING_INITIAL_STATES}
              value={config.floating_initial_state ?? 'compact'}
              onChange={(val) => val && patchConfig({ floating_initial_state: val })}
              allowDeselect={false}
            />
          )}
        </Field>
      </BuilderSection>

      {!isCountry && (
        <CrossFilterSection
          enabled={selectionEnabled}
          onEnabledChange={(checked) =>
            patchConfig({ selection_enabled: checked })
          }
          column={config.selection_column}
          onColumnChange={(name) => patchConfig({ selection_column: name })}
          columnDescription="Column to extract from selected points"
        />
      )}

      <DescriptionSection />
      <PlacementSection />
    </BuilderSections>
  );

  return <DesignShell formSlot={form} previewSlot={<MapPreview />} />;
};

export default MapBuilder;
