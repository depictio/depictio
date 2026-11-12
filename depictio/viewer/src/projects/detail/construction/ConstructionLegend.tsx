import React from 'react';
import { Group, Paper, Text, Tooltip } from '@mantine/core';
import { BookOpen, EyeOff, Gavel, Shapes, Star } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { Z_LAYERS } from 'depictio-react-core';

import { AsideMark, DeciderIcon, Glyph, Heading, OriginChip, OriginSwatch, StatusChip } from './shared';
import type { Attribution } from './traceModel';
import { LEGEND_GROUPS, LEGEND_ITEMS, type LegendItem } from './tracePure';

/** The light icon before each legend group's name. */
const GROUP_ICONS: Record<string, LucideIcon> = {
  Origin: Shapes,
  Status: Star,
  'Decided by': Gavel,
  'Left off': EyeOff,
};

/** A sample of each decider, worded as its tooltip: the icons are the ones the tiles draw. */
const sampleDecider = (item: LegendItem, engine: string): Attribution => ({
  engine,
  label: item.tip,
  confidence: engine === 'jev' ? 0.8 : undefined,
});

/** The glyph of one entry, drawn by the component that draws it on the page. */
const Sample: React.FC<{ item: LegendItem }> = ({ item }) => {
  switch (item.key) {
    case 'catalog':
    case 'ai':
    case 'revised':
      return (
        <Group gap={6} wrap="nowrap">
          <OriginSwatch origin={item.key} />
          <OriginChip origin={item.key} />
        </Group>
      );
    case 'lead':
    case 'folded':
      return <StatusChip status={item.key} />;
    case 'rule':
    case 'llm':
    case 'jev':
      return (
        <Group gap={6} wrap="nowrap">
          <DeciderIcon attribution={sampleDecider(item, item.key)} size={18} />
          <Text size="sm">{item.label}</Text>
        </Group>
      );
    default:
      return (
        <Tooltip label={item.tip} withArrow openDelay={120} zIndex={Z_LAYERS.tooltip}>
          <Group gap={6} wrap="nowrap">
            <span className="cn-aside-swatch cn-frame cn-swatch" data-origin="catalog" aria-hidden />
            <AsideMark />
          </Group>
        </Tooltip>
      );
  }
};

/**
 * The key to the page: every origin frame, status mark and decider icon the
 * tiles draw, drawn by the same components, each with a one-sentence tooltip.
 * It sits under the tab's header, right above the figures it explains.
 */
export const ConstructionLegend: React.FC = () => (
  <Paper radius="md" className="cn-card cn-legend" data-testid="construction-legend">
    <Group gap="xs" wrap="wrap" align="center" style={{ rowGap: 6 }}>
      <Group gap={6} wrap="nowrap" align="center">
        <Glyph icon={BookOpen} size={16} className="cn-muted-icon" />
        <Text size="sm" c="dimmed" fw={700}>
          How to read the tiles
        </Text>
      </Group>
      {LEGEND_GROUPS.map((group) => (
        <Group
          key={group}
          gap="sm"
          wrap="wrap"
          align="center"
          className="cn-legend-group"
          data-group={group}
          style={{ rowGap: 4 }}
        >
          <Heading icon={GROUP_ICONS[group] ?? Shapes}>{group}</Heading>
          {LEGEND_ITEMS.filter((i) => i.group === group).map((item) => (
            <span key={item.key} data-testid="legend-item" data-key={item.key}>
              <Sample item={item} />
            </span>
          ))}
        </Group>
      ))}
    </Group>
  </Paper>
);
