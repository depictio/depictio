import React from 'react';
import { Box, Group, Stack, Text, UnstyledButton } from '@mantine/core';
import { useElementSize } from '@mantine/hooks';
import type { ComponentFiche } from 'depictio-react-core';

import { ComponentPreview, previewSize, useFicheLive, usePreviewStore } from './ComponentPreview';
import { DeciderIcon, StatusChip } from './shared';
import type { FigureEntry } from './traceModel';
import { ORIGIN_LABELS, revisionLine } from './tracePure';

/** The width a thumbnail lays its figure out at before shrinking it (about the dashboard's own). */
const REFERENCE_WIDTH = 640;
/** A thumbnail never grows taller than this unless asked. */
const MAX_THUMB_HEIGHT = 170;
/** A tile of the mirror keeps its thumbnail shorter, so a section reads as a row of figures. */
const TILE_THUMB_HEIGHT = 130;

interface ThumbProps {
  fiche: ComponentFiche;
  /** Shrink factor; without it, the thumbnail fills its container. */
  scale?: number;
  maxHeight?: number;
}

/**
 * A figure drawn small: laid out at the size it has on its dashboard, then
 * shrunk (to `scale`, else to fill the container). Not interactive.
 */
export const FigureThumb: React.FC<ThumbProps> = ({
  fiche,
  scale: fixed,
  maxHeight = MAX_THUMB_HEIGHT,
}) => {
  const store = usePreviewStore();
  const live = useFicheLive(store, fiche);
  const { ref, width } = useElementSize<HTMLDivElement>();
  const scale = fixed ?? (width > 0 ? width / REFERENCE_WIDTH : 0);
  const full = previewSize(fiche.component_type, live?.layout, REFERENCE_WIDTH);
  const boxWidth = full.width * scale;
  const boxHeight = Math.min(full.height * scale, maxHeight);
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

/**
 * One figure of the mirror: its thumbnail and title, framed by origin
 * (grey / accent / dashed accent), with the lead or folded mark and who put it
 * there. A revised figure says its change in one dimmed line. A click selects it.
 */
export const FigureTile: React.FC<{
  entry: FigureEntry;
  fiche: ComponentFiche;
  dim: boolean;
  selected: boolean;
  onSelect: (tag: string) => void;
}> = ({ entry, fiche, dim, selected, onSelect }) => (
  <UnstyledButton
    className="cn-mtile cn-frame"
    data-testid="provenance-tile"
    data-tag={entry.tag}
    data-origin={entry.origin}
    data-status={entry.status}
    data-dim={dim || undefined}
    aria-pressed={selected}
    aria-label={`${entry.title}, ${ORIGIN_LABELS[entry.origin]}`}
    onClick={() => onSelect(entry.tag)}
  >
    <FigureThumb fiche={fiche} maxHeight={TILE_THUMB_HEIGHT} />
    <Stack gap={4} p={6}>
      <Group gap={4} wrap="nowrap" align="flex-start" justify="space-between">
        <Text size="xs" fw={600} lineClamp={2} style={{ wordBreak: 'break-word', flex: 1, minWidth: 0 }}>
          {entry.title}
        </Text>
        <Group gap={4} wrap="nowrap" style={{ flex: 'none' }}>
          {(entry.status === 'lead' || entry.status === 'folded') && (
            <StatusChip status={entry.status} compact />
          )}
          <DeciderIcon attribution={entry.decider} size={12} />
        </Group>
      </Group>
      {entry.revisions.length > 0 && (
        <Text size="10px" c="dimmed" lineClamp={1} data-testid="revision-line">
          {revisionLine(entry.revisions)}
        </Text>
      )}
    </Stack>
  </UnstyledButton>
);
