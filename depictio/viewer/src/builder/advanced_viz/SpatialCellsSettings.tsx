/**
 * spatial_cells: what the role mapping cannot say.
 *
 * The cell table's columns go through the usual role mapping (and the marker
 * list through the Marker columns picker beside it). What is left is the frame
 * (image y-down or plot y-up), how several images are shown, the optional
 * image underlay (an Image DC of previews, one per sample, or a URL template)
 * and whether a lasso selects cells. All plain config, written as viz
 * overrides like the protein kinds' settings.
 *
 * `renderer: genomespy` swaps the frame and underlay for the section yearbook's
 * columns (section, embedding, categories, draw rank, gallery width). Those
 * fields are nullable: clearing one writes `null`, which the model accepts.
 */
import React, { useEffect, useMemo, useState } from 'react';
import {
  Group,
  MultiSelect,
  NumberInput,
  Paper,
  SegmentedControl,
  Select,
  Stack,
  Switch,
  Text,
} from '@mantine/core';
import { fetchProjectFromDashboard } from 'depictio-react-core';
import type { WorkflowEntry } from 'depictio-react-core';
import { useBuilderStore } from '../store/useBuilderStore';
import { companionOptions } from './proteinBindings';
import { ColumnPicker, CompanionPicker, str, useDcColumns } from './protein/common';

export interface SpatialCellsSettingsProps {
  /** What Save will write: the role bindings, the saved blob and the overrides. */
  config: Record<string, unknown> | null;
  /** Writes config fields; `undefined` drops a key the saved config never had. */
  onChange: (patch: Record<string, unknown>) => void;
}

/** A clearable column select for a nullable config field. */
const OptionalColumn: React.FC<{
  label: string;
  description?: string;
  field: string;
  columns: string[];
  config: Record<string, unknown> | null;
  onChange: (patch: Record<string, unknown>) => void;
}> = ({ label, description, field, columns, config, onChange }) => {
  const value = str(config?.[field]);
  const data = value && !columns.includes(value) ? [value, ...columns] : columns;
  return (
    <Select
      size="xs"
      label={label}
      description={description}
      data={data}
      value={value}
      onChange={(v) => onChange({ [field]: v })}
      placeholder="None"
      clearable
      searchable
    />
  );
};

const SpatialCellsSettings: React.FC<SpatialCellsSettingsProps> = ({ config, onChange }) => {
  const dashboardId = useBuilderStore((s) => s.dashboardId);
  const boundDcId = useBuilderStore((s) => s.dcId);
  const [workflows, setWorkflows] = useState<WorkflowEntry[] | null>(null);

  useEffect(() => {
    if (!dashboardId) return;
    let cancelled = false;
    fetchProjectFromDashboard(dashboardId)
      .then(({ project }) => {
        if (!cancelled) setWorkflows(project.workflows ?? []);
      })
      .catch(() => {
        if (!cancelled) setWorkflows([]);
      });
    return () => {
      cancelled = true;
    };
  }, [dashboardId]);

  const imageOptions = useMemo(
    () => companionOptions(workflows ?? [], 'background', boundDcId),
    [workflows, boundDcId],
  );
  const imageColumns = useDcColumns(str(config?.background_dc_id));
  const tableColumns = useDcColumns(boundDcId);
  const genomespy = config?.renderer === 'genomespy';
  const categoryCols = Array.isArray(config?.category_cols)
    ? (config.category_cols as unknown[]).filter((c): c is string => typeof c === 'string')
    : [];
  const galleryColumns = typeof config?.gallery_columns === 'number' ? config.gallery_columns : '';
  const yAxis = str(config?.y_axis) ?? 'image';
  const sampleDisplay = str(config?.sample_display) ?? 'select';
  const scale = typeof config?.background_image_scale === 'number' ? config.background_image_scale : 1;

  return (
    <Paper withBorder p="md" radius="md">
      <Stack gap="sm">
        <Stack gap={4}>
          <Text size="xs" fw={500}>
            Renderer
          </Text>
          <SegmentedControl
            size="xs"
            value={genomespy ? 'genomespy' : 'plotly'}
            onChange={(v) => onChange({ renderer: v })}
            data={[
              { value: 'plotly', label: 'Plotly' },
              { value: 'genomespy', label: 'GenomeSpy (millions of cells)' },
            ]}
          />
        </Stack>

        {genomespy ? (
          <>
            <Text fw={600} size="sm">
              Section yearbook
            </Text>
            <Group grow gap="xs" align="flex-start">
              <OptionalColumn
                label="Section"
                description="One gallery tile per value (slide, replicate)"
                field="section_col"
                columns={tableColumns}
                config={config}
                onChange={onChange}
              />
              <OptionalColumn
                label="Draw rank"
                description="Stable shuffle, so a sample is unbiased"
                field="rank_col"
                columns={tableColumns}
                config={config}
                onChange={onChange}
              />
            </Group>
            <Group grow gap="xs" align="flex-start">
              <Select
                size="xs"
                label="Embedding X"
                data={str(config?.embedding_x_col) && !tableColumns.includes(str(config?.embedding_x_col) as string)
                  ? [str(config?.embedding_x_col) as string, ...tableColumns]
                  : tableColumns}
                value={str(config?.embedding_x_col)}
                // Both axes or none: clearing one clears the pair.
                onChange={(v) => onChange(v ? { embedding_x_col: v } : { embedding_x_col: null, embedding_y_col: null })}
                placeholder="None"
                clearable
                searchable
              />
              <Select
                size="xs"
                label="Embedding Y"
                data={str(config?.embedding_y_col) && !tableColumns.includes(str(config?.embedding_y_col) as string)
                  ? [str(config?.embedding_y_col) as string, ...tableColumns]
                  : tableColumns}
                value={str(config?.embedding_y_col)}
                onChange={(v) => onChange(v ? { embedding_y_col: v } : { embedding_x_col: null, embedding_y_col: null })}
                placeholder="None"
                clearable
                searchable
              />
            </Group>
            <MultiSelect
              size="xs"
              label="Categories"
              description="The first colours the cells and the legend; the others each get a linked bar chart (up to 6)"
              data={Array.from(new Set([...categoryCols, ...tableColumns]))}
              value={categoryCols}
              onChange={(v) => onChange({ category_cols: v.length ? v : null })}
              maxValues={6}
              searchable
              clearable
            />
            <NumberInput
              size="xs"
              label="Gallery columns"
              description="Tiles per row; empty picks a landscape grid"
              value={galleryColumns}
              min={1}
              max={64}
              allowDecimal={false}
              onChange={(v) => onChange({ gallery_columns: typeof v === 'number' && v >= 1 ? v : null })}
            />
          </>
        ) : (
          <>
        <Text fw={600} size="sm">
          Spatial frame
        </Text>
        <Group grow gap="xs" align="flex-end">
          <Stack gap={4}>
            <Text size="xs" fw={500}>
              Y axis
            </Text>
            <SegmentedControl
              size="xs"
              value={yAxis}
              onChange={(v) => onChange({ y_axis: v })}
              data={[
                { value: 'image', label: 'Image (y down)' },
                { value: 'cartesian', label: 'Plot (y up)' },
              ]}
            />
          </Stack>
          <Stack gap={4}>
            <Text size="xs" fw={500}>
              Samples
            </Text>
            <SegmentedControl
              size="xs"
              value={sampleDisplay}
              onChange={(v) => onChange({ sample_display: v })}
              data={[
                { value: 'select', label: 'One at a time' },
                { value: 'facet', label: 'Side by side' },
              ]}
            />
          </Stack>
        </Group>

        <CompanionPicker
          label="Image underlay"
          description="Optional Image collection with one preview per sample, drawn under the cells"
          base="background"
          options={imageOptions}
          config={config}
          onChange={onChange}
          loading={workflows === null}
          emptyMessage="No image collection in this project"
        />
        {config?.background_dc_id ? (
          <>
            <Group grow gap="xs">
              <ColumnPicker
                label="Sample"
                field="background_sample_col"
                fallback="sample"
                columns={imageColumns}
                config={config}
                onChange={onChange}
              />
              <ColumnPicker
                label="Width (px)"
                field="background_width_col"
                fallback="width"
                columns={imageColumns}
                config={config}
                onChange={onChange}
              />
              <ColumnPicker
                label="Height (px)"
                field="background_height_col"
                fallback="height"
                columns={imageColumns}
                config={config}
                onChange={onChange}
              />
            </Group>
            <NumberInput
              size="xs"
              label="Coordinate units per image pixel"
              description="1 when the centroids are in pixels of this image; the downscale factor of a preview"
              value={scale}
              min={0.0001}
              decimalScale={4}
              // Emptied, the field falls back to its default: a null is refused.
              onChange={(v) => onChange({ background_image_scale: Number(v) > 0 ? Number(v) : 1 })}
            />
          </>
        ) : null}
          </>
        )}

        <Switch
          size="xs"
          label={
            genomespy
              ? 'Brush selects cells (emits their ids as a dashboard filter)'
              : 'Lasso selects cells (emits their ids as a dashboard filter)'
          }
          checked={config?.selection_enabled === true}
          onChange={(e) => onChange({ selection_enabled: e.currentTarget.checked })}
        />
      </Stack>
    </Paper>
  );
};

export default SpatialCellsSettings;
