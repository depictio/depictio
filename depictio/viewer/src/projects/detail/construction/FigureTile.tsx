import React from 'react';
import { Box, Group, Stack, Text, UnstyledButton } from '@mantine/core';
import { useElementSize } from '@mantine/hooks';
import type { ComponentFiche } from 'depictio-react-core';

import { ComponentPreview, previewSize, useFicheLive, usePreviewStore } from './ComponentPreview';
import type { LiveComponent } from './ComponentPreview';
import { DeciderIcon, OriginChip, StatusChip } from './shared';
import type { FigureEntry } from './traceModel';
import { ORIGIN_LABELS, revisionLine } from './tracePure';

/** The dashboard width a figure is laid out at before it is shrunk (a usual desktop canvas). */
const DASHBOARD_WIDTH = 1200;
/** A thumbnail never grows taller than this unless asked. */
const MAX_THUMB_HEIGHT = 170;
/** A mirror tile's thumbnail: tall enough to read the figure, short enough for a row of them. */
const TILE_THUMB_HEIGHT = 300;
/** A record card shows one row once a row is picked: in a thumbnail it is a short placeholder. */
const RECORD_CARD_HEIGHT = 120;

interface ThumbProps {
  fiche: ComponentFiche;
  /** Shrink factor; without it, the thumbnail fills its container. */
  scale?: number;
  maxHeight?: number;
  /** Draw this definition instead of the fiche's live one (a revised tile's original). */
  override?: LiveComponent | null;
}

/**
 * A figure drawn small: laid out at the size it has on its dashboard, then
 * shrunk (to `scale`, else to fill the container). Not interactive.
 */
export const FigureThumb: React.FC<ThumbProps> = ({
  fiche,
  scale: fixed,
  maxHeight = MAX_THUMB_HEIGHT,
  override,
}) => {
  const store = usePreviewStore();
  const current = useFicheLive(store, fiche);
  const live = override ?? current;
  const { ref, width } = useElementSize<HTMLDivElement>();
  // The figure at the size it has on the dashboard, then shrunk to fill the container.
  const full = previewSize(fiche.component_type, live?.layout, DASHBOARD_WIDTH);
  const scale = fixed ?? (width > 0 && full.width > 0 ? Math.min(width / full.width, 1) : 0);
  const boxWidth = full.width * scale;
  const recordCard = (live?.metadata as { viz_kind?: string } | undefined)?.viz_kind === 'record_card';
  const boxHeight = Math.min(full.height * scale, recordCard ? Math.min(maxHeight, RECORD_CARD_HEIGHT) : maxHeight);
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
 * One figure of the mirror, as wide as it is on the dashboard: its thumbnail
 * and title, framed by origin (grey / accent / dashed accent), with chips that
 * name the origin, the lead or folded mark and who put it there. A revised
 * figure says its change in a dimmed line. A click selects it.
 */
export const FigureTile: React.FC<{
  entry: FigureEntry;
  fiche: ComponentFiche;
  dim: boolean;
  selected: boolean;
  /** Columns of the mirror's 8-column grid this tile spans. */
  span: number;
  onSelect: (tag: string) => void;
}> = ({ entry, fiche, dim, selected, span, onSelect }) => (
  <UnstyledButton
    className="cn-mtile cn-frame"
    data-testid="provenance-tile"
    data-tag={entry.tag}
    data-origin={entry.origin}
    data-status={entry.status}
    data-dim={dim || undefined}
    aria-pressed={selected}
    aria-label={`${entry.title}, ${ORIGIN_LABELS[entry.origin]}`}
    style={{ gridColumn: `span ${span}` }}
    onClick={() => onSelect(entry.tag)}
  >
    <FigureThumb fiche={fiche} maxHeight={TILE_THUMB_HEIGHT} />
    <Stack gap={6} p={8}>
      <Text size="sm" fw={600} lineClamp={2} style={{ wordBreak: 'break-word' }}>
        {entry.title}
      </Text>
      <Group gap={6} wrap="wrap" align="center">
        <OriginChip origin={entry.origin} />
        {(entry.status === 'lead' || entry.status === 'folded') && <StatusChip status={entry.status} />}
        <DeciderIcon attribution={entry.decider} />
      </Group>
      {entry.revisions.length > 0 && (
        <Text size="xs" c="dimmed" lineClamp={2} data-testid="revision-line">
          {revisionLine(entry.revisions)}
        </Text>
      )}
    </Stack>
  </UnstyledButton>
);
