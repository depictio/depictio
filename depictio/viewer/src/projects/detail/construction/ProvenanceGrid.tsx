import React from 'react';
import { Box, Group, Paper, Stack, Text, UnstyledButton } from '@mantine/core';
import { useElementSize } from '@mantine/hooks';
import { Layers, Star } from 'lucide-react';
import type { ComponentFiche } from 'depictio-react-core';

import { ComponentPreview, previewSize, useFicheLive, usePreviewStore } from './ComponentPreview';
import { useFigureFilter } from './FigureFilter';
import { DeciderIcon, Glyph, OriginChip } from './shared';
import type { FigureEntry, TraceIndex } from './traceModel';
import { matchesFilter, revisionLine } from './tracePure';

/** The width a thumbnail lays its figure out at before shrinking it (about the dashboard's own). */
const REFERENCE_WIDTH = 640;
/** A tile's thumbnail never grows taller than this. */
const MAX_THUMB_HEIGHT = 170;

interface ThumbProps {
  fiche: ComponentFiche;
  /** Shrink factor; without it, the thumbnail fills its container. */
  scale?: number;
}

/**
 * A figure drawn small: laid out at the size it has on its dashboard, then
 * shrunk (to `scale`, else to fill the container). Not interactive.
 */
export const FigureThumb: React.FC<ThumbProps> = ({ fiche, scale: fixed }) => {
  const store = usePreviewStore();
  const live = useFicheLive(store, fiche);
  const { ref, width } = useElementSize<HTMLDivElement>();
  const scale = fixed ?? (width > 0 ? width / REFERENCE_WIDTH : 0);
  const full = previewSize(fiche.component_type, live?.layout, REFERENCE_WIDTH);
  const boxWidth = full.width * scale;
  const boxHeight = Math.min(full.height * scale, MAX_THUMB_HEIGHT);
  return (
    <Box
      ref={ref as React.RefObject<HTMLDivElement>}
      style={{ width: fixed ? full.width * fixed : '100%', maxWidth: '100%', minWidth: 0 }}
      data-testid="figure-thumb"
    >
      {scale > 0 && (
        <Box style={{ width: boxWidth, maxWidth: '100%', pointerEvents: 'none' }}>
          <ComponentPreview
            fiche={fiche}
            live={live}
            store={store}
            mode="large"
            height={boxHeight}
            scale={scale}
          />
        </Box>
      )}
    </Box>
  );
};

const Tile: React.FC<{
  entry: FigureEntry;
  fiche: ComponentFiche;
  dim: boolean;
  onOpen: (tag: string) => void;
}> = ({ entry, fiche, dim, onOpen }) => (
  <Paper
    radius="md"
    className="cn-card cn-tile"
    data-testid="provenance-tile"
    data-tag={entry.tag}
    data-origin={entry.origin}
    data-status={entry.status}
    data-dim={dim || undefined}
  >
    <UnstyledButton
      className="cn-tile-open"
      onClick={() => onOpen(entry.tag)}
      aria-label={`Open ${entry.title}`}
    >
      <FigureThumb fiche={fiche} />
      <Stack gap={6} p="xs">
        <Text size="sm" fw={600} lineClamp={2} style={{ wordBreak: 'break-word' }}>
          {entry.title}
        </Text>
        <Group gap={6} wrap="wrap" align="center">
          <OriginChip origin={entry.origin} />
          {entry.status === 'lead' && (
            <span className="cn-pill cn-origin" data-tone="accent" data-testid="status-chip">
              <Glyph icon={Star} size={12} />
              Lead
            </span>
          )}
          {entry.status === 'folded' && (
            <span className="cn-pill cn-origin" data-testid="status-chip">
              <Glyph icon={Layers} size={12} />
              Folded
            </span>
          )}
          <DeciderIcon attribution={entry.decider} />
        </Group>
        {entry.revisions.length > 0 && (
          <Text size="xs" c="dimmed" lineClamp={2} data-testid="revision-line">
            {revisionLine(entry.revisions)}
          </Text>
        )}
      </Stack>
    </UnstyledButton>
  </Paper>
);

/**
 * One grid for a tab: each figure on the dashboard once (the lead first, then
 * the kept ones, folded ones last), with where it came from and who put it
 * there. The page's filter dims the tiles that do not match.
 */
export const ProvenanceGrid: React.FC<{
  figures: FigureEntry[];
  index: TraceIndex;
  onOpen: (tag: string) => void;
}> = ({ figures, index, onOpen }) => {
  const { filter } = useFigureFilter();
  if (figures.length === 0) {
    return (
      <Text size="sm" c="dimmed">
        No figure on this tab.
      </Text>
    );
  }
  return (
    <Box className="cn-tile-grid" data-testid="provenance-grid">
      {figures.map((entry) => {
        const fiche = index.byTag.get(entry.tag);
        return fiche ? (
          <Tile
            key={entry.tag}
            entry={entry}
            fiche={fiche}
            dim={!matchesFilter(filter, entry)}
            onOpen={onOpen}
          />
        ) : null;
      })}
    </Box>
  );
};
