/**
 * The render switcher of a catalog output: the kinds (Plots, Cards, Filters,
 * Tables, and one tab per plot type: Figure, Advanced viz...) as an underlined
 * tab row, each in its component type's colour, then
 * the open kind's renders as pills named by their title.
 *
 * One component for the two surfaces that show a catalog output, the catalog
 * site (`catalog-preview/OutputView`) and the builder's "Pick from catalog"
 * panel, so the same output reads the same way in both.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { Box, Button, Group, Tabs, Text, Tooltip } from '@mantine/core';
import type { MantineColor, MantineSpacing } from '@mantine/core';
import { Icon } from '@iconify/react';
import { componentTypeVisual } from 'depictio-react-core';
import { groupRenders, renderButtonLabel } from '../catalog-preview/renderGroups';

export interface SwitcherRender {
  /** Component type (`figure`, `advanced_viz`, `card`...). */
  type: string;
  /** What the render is, e.g. "volcano" or "median · column": the pill's
   *  fallback label and part of its tooltip. */
  kind: string;
  title?: string;
  /** Extra tooltip text, e.g. an advanced-viz kind's description. */
  hint?: string;
}

interface RenderSwitcherProps {
  renders: SwitcherRender[];
  selectedIdx: number;
  onSelect: (index: number) => void;
  /** Colour of the tab row's underline, `undefined` for the chrome's own. */
  tabsColor?: MantineColor;
  px?: MantineSpacing;
  className?: string;
  style?: React.CSSProperties;
}

const RenderSwitcher: React.FC<RenderSwitcherProps> = ({
  renders,
  selectedIdx,
  onSelect,
  tabsColor,
  px = 'lg',
  className,
  style,
}) => {
  const types = useMemo(() => renders.map((r) => r.type), [renders]);
  const groups = useMemo(() => groupRenders(types), [types]);
  const activeGroup = groups.find((g) => g.indices.includes(selectedIdx)) ?? groups[0];

  // The render last opened in each kind, so going back to a kind reopens it.
  const [lastPick, setLastPick] = useState<Record<string, number>>({});
  useEffect(() => setLastPick({}), [types]);
  useEffect(() => {
    const g = groups.find((x) => x.indices.includes(selectedIdx));
    if (g) setLastPick((prev) => (prev[g.key] === selectedIdx ? prev : { ...prev, [g.key]: selectedIdx }));
  }, [groups, selectedIdx]);

  return (
    <Box
      px={px}
      className={['cp-switch', className].filter(Boolean).join(' ')}
      style={{ borderBottom: '1px solid var(--mantine-color-default-border)', flexShrink: 0, ...style }}
    >
      <Tabs
        value={activeGroup?.key ?? null}
        onChange={(key) => {
          const g = groups.find((x) => x.key === key);
          if (g) onSelect(lastPick[g.key] ?? g.indices[0]);
        }}
        variant="default"
        color={tabsColor}
        className="cp-kinds"
      >
        <Tabs.List style={{ flexWrap: 'nowrap', overflowX: 'auto' }}>
          {groups.map((g) => {
            const visual = componentTypeVisual(g.type);
            return (
              <Tabs.Tab
                key={g.key}
                value={g.key}
                data-testid="catalog-render-kind"
                // Space-separated, so a test finds a render's kind with `~=`.
                data-render-indices={g.indices.join(' ')}
                // depictio's own visual for the type (icon and colour of the
                // "new component" grid), once per kind rather than per render.
                color={visual.color}
                leftSection={<Icon icon={visual.icon} width={16} color={visual.color} />}
                // A kind with one render opens it directly: no second row to pick from.
                data-render-index={g.indices.length === 1 ? g.indices[0] : undefined}
                data-render-kind={g.indices.length === 1 ? renders[g.indices[0]].kind : undefined}
                data-component={g.indices.length === 1 ? renders[g.indices[0]].type : undefined}
                rightSection={
                  <Text component="span" fz="xs" c="dimmed">
                    {g.indices.length}
                  </Text>
                }
              >
                {g.label || visual.label}
              </Tabs.Tab>
            );
          })}
        </Tabs.List>
      </Tabs>
      {activeGroup && activeGroup.indices.length > 1 ? (
        <Group gap={6} wrap="wrap" py={8} className="cp-renders">
          {activeGroup.indices.map((i) => {
            const r = renders[i];
            const title = r.title ?? '';
            const isActive = i === selectedIdx;
            const tip = [title ? `${title} (${r.kind})` : r.kind, r.hint].filter(Boolean).join('. ');
            return (
              <Tooltip key={i} label={tip} openDelay={400} withArrow multiline maw={320}>
                <Button
                  size="xs"
                  radius="xl"
                  variant={isActive ? 'light' : 'subtle'}
                  color={isActive ? componentTypeVisual(r.type).color : 'gray'}
                  data-active={isActive || undefined}
                  data-testid="catalog-render-tab"
                  data-render-index={i}
                  data-render-kind={r.kind}
                  data-component={r.type}
                  onClick={() => onSelect(i)}
                  // Mantine's button label is `overflow: hidden` on a line box the
                  // same height as the font, so descenders are cut off.
                  styles={{
                    root: { fontWeight: isActive ? 600 : 450, flexShrink: 0 },
                    label: { lineHeight: 1.5, overflow: 'visible' },
                  }}
                >
                  {renderButtonLabel(title, r.kind)}
                </Button>
              </Tooltip>
            );
          })}
        </Group>
      ) : null}
    </Box>
  );
};

export default RenderSwitcher;
