import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { ColorSwatch, Group, Text, useMantineColorScheme, useMantineTheme } from '@mantine/core';

import { fetchAdvancedVizData } from '../../api';
import type { InteractiveFilter, StoredMetadata } from '../../api';
import { resolveCategoricalPalette, TAB10_PALETTE } from '../../colors';
import { advancedVizSelectionColumn, advancedVizSelectionFilter } from '../../selection';
import { useWebglSlot } from '../../webglBudget';
import AdvancedVizFrame from './AdvancedVizFrame';
import { VizMultiSelect, VizSegmented } from './controls/VizControls';
import { useFollowedRegion } from './genomicAxis';
import { filtersForGenomeViewFetch } from './genomespy/genomeViewData';
import { parseLocusText } from './genomespy/locusParse';
import { plotlyThemeColors } from './plotlyTheme';
import { usePersistedVizControl } from './usePersistedVizControl';
import StrandseqView from './strandseq/StrandseqView';
import {
  MAX_CELLS_CAP,
  STRAND_STATES,
  cellsOf,
  chooseCells,
  parseStrandRows,
} from './strandseq/strandseqLayout';
import type { StrandseqColors } from './strandseq/strandseqSpec';

/** Mirrors `StrandseqConfig` in depictio/models/components/advanced_viz/configs.py.
 *  Every key read here has a field there, and `test_advanced_viz_config_alignment`
 *  enforces it. */
interface StrandseqConfig {
  cell_col: string;
  chr_col: string;
  start_col: string;
  end_col: string;
  watson_col: string;
  crick_col: string;
  state_col?: string | null;
  sv_col?: string | null;
  sv_color_col?: string | null;
  selection_enabled?: boolean;
  selection_column?: string | null;
  max_cells?: number;
  initial_cells?: string[] | null;
  lane_height?: number;
  y_scale?: 'shared' | 'per_cell';
  state_threshold?: number;
  region_filter_enabled?: boolean;
  follow_region_filter?: boolean;
  default_region?: string | null;
}

interface Props {
  metadata: StoredMetadata & { viz_kind?: string; config?: StrandseqConfig };
  filters: InteractiveFilter[];
  refreshTick?: number;
  onFilterChange?: (filter: InteractiveFilter) => void;
}

const VIZ_KIND = 'strandseq' as const;
const DEFAULT_MAX_CELLS = 8;
const DEFAULT_LANE_HEIGHT = 96;
const DEFAULT_THRESHOLD = 0.85;

/**
 * Strand-seq cells on a genome axis: Watson reads above and Crick reads below
 * the baseline of each cell, a strand-state ribbon and the SV calls under it,
 * many cells stacked with a cell picker. See docs/design/strandseq-visualisation.md.
 *
 * The cell picker lists the cells the dashboard filters leave in the table, so
 * a lasso on a quality scatter or a row pick in a cells table decides what
 * stacks here; the reader can still add or drop cells inside that set.
 */
const StrandseqRenderer: React.FC<Props> = ({ metadata, filters, refreshTick, onFilterChange }) => {
  const { colorScheme } = useMantineColorScheme();
  const theme = useMantineTheme();
  const isDark = colorScheme === 'dark';
  const config = (metadata.config || {}) as StrandseqConfig;
  const glGranted = useWebglSlot(true);

  const maxCells = Math.min(MAX_CELLS_CAP, Math.max(1, config.max_cells ?? DEFAULT_MAX_CELLS));
  const laneHeight = config.lane_height ?? DEFAULT_LANE_HEIGHT;
  const threshold = config.state_threshold ?? DEFAULT_THRESHOLD;
  const [yScale, setYScale] = usePersistedVizControl<'shared' | 'per_cell'>(
    metadata,
    'y_scale',
    config.y_scale ?? 'shared',
  );
  const [chosen, setChosen] = usePersistedVizControl<string[] | null>(metadata, 'initial_cells', null);

  const columns = useMemo(() => {
    const cols: string[] = [];
    for (const col of [
      config.cell_col,
      config.chr_col,
      config.start_col,
      config.end_col,
      config.watson_col,
      config.crick_col,
      config.state_col,
      config.sv_col,
      config.sv_color_col,
    ]) {
      if (col && !cols.includes(col)) cols.push(col);
    }
    return cols;
  }, [
    config.cell_col,
    config.chr_col,
    config.start_col,
    config.end_col,
    config.watson_col,
    config.crick_col,
    config.state_col,
    config.sv_col,
    config.sv_color_col,
  ]);

  // The tile's own brushed region filters this collection's columns; fetching
  // through it would narrow the lanes to what was just brushed.
  const filtersForFetch = useMemo(
    () => filtersForGenomeViewFetch(filters, metadata.index),
    [filters, metadata.index],
  );

  const [rows, setRows] = useState<Record<string, unknown[]> | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const wfId = metadata.wf_id;
    const dcId = metadata.dc_id;
    if (!wfId || !dcId) {
      setError('Strand-seq: missing data binding');
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    fetchAdvancedVizData({
      wfId,
      dcId,
      columns,
      filters: filtersForFetch,
      vizKind: VIZ_KIND,
      roles: {
        cell: config.cell_col,
        chr: config.chr_col,
        start: config.start_col,
        end: config.end_col,
        watson: config.watson_col,
        crick: config.crick_col,
        ...(config.state_col ? { state: config.state_col } : {}),
        ...(config.sv_col ? { sv: config.sv_col } : {}),
        ...(config.sv_color_col ? { sv_color: config.sv_color_col } : {}),
      },
    })
      .then((res) => {
        if (!cancelled) setRows(res.rows);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [metadata.wf_id, metadata.dc_id, JSON.stringify(columns), JSON.stringify(filtersForFetch), refreshTick]);

  const bins = useMemo(
    () =>
      rows
        ? parseStrandRows(
            rows,
            {
              cell: config.cell_col,
              chrom: config.chr_col,
              start: config.start_col,
              end: config.end_col,
              watson: config.watson_col,
              crick: config.crick_col,
              state: config.state_col,
              sv: config.sv_col,
              svColor: config.sv_color_col,
            },
            threshold,
          )
        : [],
    [rows, config, threshold],
  );
  const allCells = useMemo(() => cellsOf(bins), [bins]);
  const cells = useMemo(
    () => chooseCells(allCells, chosen, config.initial_cells, maxCells),
    [allCells, chosen, config.initial_cells, maxCells],
  );

  // Colours from the theme, never literals: Watson and Crick keep the orange /
  // teal pair of the Strand-seq literature, at the shade that reads on the
  // current scheme.
  const colors = useMemo<StrandseqColors>(() => {
    const shade = isDark ? 4 : 7;
    const watson = theme.colors.orange[shade];
    const crick = theme.colors.teal[shade];
    const { textColor, gridColor } = plotlyThemeColors(isDark, theme);
    return {
      textColor,
      gridColor,
      watson,
      crick,
      state: { WW: watson, WC: theme.colors.gray[isDark ? 6 : 4], CC: crick },
      svPalette: resolveCategoricalPalette(theme, TAB10_PALETTE, isDark),
    };
  }, [isDark, theme]);

  // The opening locus, then any region brushed elsewhere on the dashboard.
  const followed = useFollowedRegion(metadata, config, filters);
  const opening = useMemo(() => {
    const text = config.default_region?.trim();
    if (!text) return null;
    const parsed = parseLocusText(text);
    return parsed && parsed.chrom
      ? { chrom: parsed.chrom, start: parsed.start ?? 0, end: parsed.end ?? Number.POSITIVE_INFINITY }
      : null;
  }, [config.default_region]);
  const region = (config.follow_region_filter ? followed : null) ?? opening;

  const selectionColumn = advancedVizSelectionColumn(metadata);
  const onPickCell = useCallback(
    (cell: string) => {
      if (!onFilterChange || !selectionColumn) return;
      onFilterChange(advancedVizSelectionFilter(metadata, selectionColumn, [cell]));
    },
    [onFilterChange, selectionColumn, metadata],
  );

  const [svLegend, setSvLegend] = useState<{ sv: string; color: string }[]>([]);

  const primaryControls = (
    <>
      <>
        <VizMultiSelect
          label={`Cells (up to ${maxCells})`}
          data={allCells}
          value={cells}
          onChange={(v) => setChosen(v.slice(0, maxCells))}
          searchable
          clearable
          maxValues={maxCells}
          placeholder={allCells.length ? 'Pick cells' : 'No cells'}
        />
        <VizSegmented
          aria-label="Count scale"
          value={yScale}
          onChange={(v) => setYScale(v as 'shared' | 'per_cell')}
          data={[
            { value: 'shared', label: 'Shared scale' },
            { value: 'per_cell', label: 'Per cell' },
          ]}
        />
      </>
    </>
  );

  const SV_LEGEND_MAX = 8;
  const legend = (
    <Group gap="lg" wrap="wrap" px="xs" py={6} aria-label="Strand-seq legend">
      <LegendGroup title="Reads">
        <LegendItem color={colors.watson} label="Watson (above)" />
        <LegendItem color={colors.crick} label="Crick (below)" />
      </LegendGroup>
      <LegendGroup title="Strand state">
        {STRAND_STATES.map((s) => (
          <LegendItem key={s} color={colors.state[s]} label={s} />
        ))}
      </LegendGroup>
      {svLegend.length > 0 ? (
        <LegendGroup title="SV call">
          {svLegend.slice(0, SV_LEGEND_MAX).map((l) => (
            <LegendItem key={l.sv} color={l.color} label={l.sv} />
          ))}
          {svLegend.length > SV_LEGEND_MAX ? (
            <Text size="xs" c="dimmed">
              +{svLegend.length - SV_LEGEND_MAX} more
            </Text>
          ) : null}
        </LegendGroup>
      ) : null}
    </Group>
  );

  return (
    <AdvancedVizFrame
      title={metadata.title || 'Strand-seq cells'}
      subtitle={(metadata as any).description || (metadata as any).subtitle}
      primaryControls={primaryControls}
      echo={cells.length ? `${cells.length} of ${allCells.length} cells` : undefined}
      loading={loading}
      error={error}
      emptyMessage={rows && allCells.length === 0 ? 'No cells' : undefined}
      dataRows={rows ?? undefined}
      dataColumns={columns}
    >
      <div style={{ display: 'flex', flexDirection: 'column', width: '100%', height: '100%' }}>
        {legend}
        <div style={{ flex: 1, minHeight: 0 }}>
          {rows ? (
            <StrandseqView
              metadata={metadata}
              bins={bins}
              cells={cells}
              laneHeight={laneHeight}
              yScale={yScale}
              colors={colors}
              backend={glGranted ? 'webgl' : 'canvas'}
              chromColumn={config.chr_col}
              startColumn={config.start_col}
              followedRegion={region}
              onFilterChange={config.region_filter_enabled === false ? undefined : onFilterChange}
              onPickCell={selectionColumn ? onPickCell : undefined}
              onLegend={setSvLegend}
            />
          ) : null}
        </div>
      </div>
    </AdvancedVizFrame>
  );
};

const LegendGroup: React.FC<{ title: string; children: React.ReactNode }> = ({ title, children }) => (
  <Group gap="xs" wrap="wrap">
    <Text size="xs" c="dimmed" fw={600} tt="uppercase">
      {title}
    </Text>
    {children}
  </Group>
);

const LegendItem: React.FC<{ color: string; label: string }> = ({ color, label }) => (
  <Group gap={4} wrap="nowrap">
    <ColorSwatch color={color} size={12} withShadow={false} />
    <Text size="xs">{label}</Text>
  </Group>
);

export default StrandseqRenderer;
