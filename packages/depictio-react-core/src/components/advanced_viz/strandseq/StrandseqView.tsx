import React, { useCallback, useEffect, useMemo, useRef } from 'react';
import { Text } from '@mantine/core';
import type { RootSpec } from '@genome-spy/core/spec/root.js';

import type { InteractiveFilter, StoredMetadata } from '../../../api';
import { genomeRegionFilters } from '../../../selection';
import type { FollowedRegion } from '../genomicAxis';
import { regionFromInterval } from '../genomespy/genomeSpySpec';
import { useGenomeSpy, zoomToRegion } from '../genomespy/useGenomeSpy';
import type { GenomeSpyBackend } from '../genomespy/useGenomeSpy';
import { buildStrandseqSpec } from './strandseqSpec';
import type { StrandseqColors } from './strandseqSpec';
import type { StrandBin } from './strandseqLayout';

export interface StrandseqViewProps {
  metadata: StoredMetadata;
  bins: readonly StrandBin[];
  cells: readonly string[];
  laneHeight: number;
  yScale: 'shared' | 'per_cell';
  colors: StrandseqColors;
  backend: GenomeSpyBackend;
  /** Chromosome and start columns of the collection, which the brush filters on. */
  chromColumn: string;
  startColumn: string;
  /** A region brushed elsewhere on the dashboard (or the opening locus). */
  followedRegion: FollowedRegion | null;
  onFilterChange?: (filter: InteractiveFilter) => void;
  /** A click on a lane: the cell it belongs to. */
  onPickCell?: (cell: string) => void;
  onLegend?: (legend: { sv: string; color: string }[]) => void;
}

/**
 * The `strandseq` GenomeSpy embed: stacked per-cell lanes on one genome axis.
 *
 * Same mount model as `cnv_profile`'s locus view: the spec is rebuilt when the
 * shape changes (cells, scale, colours, data) and the hook remounts the embed.
 * Strand-seq tables are cells x bins, so the rows live in the spec; a changed
 * cell pick is a new spec rather than a dataset swap.
 */
const StrandseqView: React.FC<StrandseqViewProps> = ({
  metadata,
  bins,
  cells,
  laneHeight,
  yScale,
  colors,
  backend,
  chromColumn,
  startColumn,
  followedRegion,
  onFilterChange,
  onPickCell,
  onLegend,
}) => {
  const brush = Boolean(onFilterChange);
  const colourKey = JSON.stringify(colors);
  const cellsKey = cells.join('\u0000');
  const built = useMemo(
    () =>
      bins.length > 0 && cells.length > 0
        ? buildStrandseqSpec({ bins, cells, laneHeight, yScale, colors, brush })
        : null,
    // `cells` and `colors` are keyed by value: hosts hand fresh objects each render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [bins, cellsKey, laneHeight, yScale, colourKey, brush],
  );
  const spec = (built?.spec ?? null) as RootSpec | null;
  const contigs = built?.contigs ?? null;

  const legendKey = JSON.stringify(built?.svLegend ?? []);
  useEffect(() => {
    onLegend?.(built?.svLegend ?? []);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [legendKey]);

  const handleBrush = useCallback(
    (interval: number[] | null) => {
      if (!onFilterChange || !contigs) return;
      const region = regionFromInterval(contigs, interval);
      for (const filter of genomeRegionFilters(metadata, chromColumn, startColumn, region)) {
        onFilterChange(filter);
      }
    },
    [onFilterChange, contigs, metadata, chromColumn, startColumn],
  );
  const handlePick = useCallback(
    (datum: Readonly<Record<string, unknown>>) => {
      const cell = datum.cell;
      if (typeof cell === 'string' && cell !== '') onPickCell?.(cell);
    },
    [onPickCell],
  );

  const containerRef = useRef<HTMLDivElement | null>(null);
  const { api, error } = useGenomeSpy(containerRef, spec, {
    backend,
    onBrush: brush ? handleBrush : undefined,
    onPick: onPickCell ? handlePick : undefined,
    scrollLanes: false,
  });

  useEffect(() => {
    if (!api || !followedRegion) return;
    const size = contigs?.find((c) => c.name === followedRegion.chrom)?.size;
    if (size === undefined) return;
    const end = Number.isFinite(followedRegion.end) ? Math.min(followedRegion.end, size) : size;
    zoomToRegion(api, { chrom: followedRegion.chrom, start: followedRegion.start, end }).catch(
      () => undefined,
    );
  }, [api, followedRegion, contigs]);

  const message = error ?? (built ? null : 'No cells to draw');
  return (
    <div style={{ position: 'relative', width: '100%', height: '100%', minHeight: 200 }}>
      <div
        ref={containerRef}
        className="depictio-strandseq"
        style={{ position: 'absolute', inset: 0, overflowY: 'auto' }}
      />
      {message ? (
        <Text
          size="sm"
          c="dimmed"
          style={{
            position: 'absolute',
            inset: 0,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            pointerEvents: 'none',
            textAlign: 'center',
          }}
        >
          {message}
        </Text>
      ) : null}
    </div>
  );
};

export default StrandseqView;
