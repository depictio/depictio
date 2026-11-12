import React from 'react';
import { Group, Text, ThemeIcon, UnstyledButton } from '@mantine/core';
import { Icon } from '@iconify/react';
import { EyeOff, PencilLine, WandSparkles } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

import type { TabStyle } from './ComponentPreview';
import { useFigureFilter } from './FigureFilter';
import { Glyph } from './shared';
import { railCounts } from './traceModel';
import type { TabStory } from './traceModel';

const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

const Mini: React.FC<{ icon: LucideIcon; n: number; title: string }> = ({ icon, n, title }) => (
  <span className="cn-mini" title={title} data-testid="rail-indicator">
    <Glyph icon={icon} size={14} />
    {n}
  </span>
);

/**
 * The dashboard's tabs, one item each: its name, how many figures, and tiny
 * AI / revised / set-aside counts. Beside the mirror on a wide screen, a
 * scrolling row on a narrow one. A tab where the page's filter lights nothing
 * is dimmed (still clickable).
 */
export const TabRail: React.FC<{
  stories: TabStory[];
  selected: string | null;
  onSelect: (tab: string) => void;
  horizontal: boolean;
  /** Each tab's icon and colour, as the dashboard's tab bar draws them. */
  styles: Map<string, TabStyle>;
}> = ({ stories, selected, onSelect, horizontal, styles }) => {
  const { filter } = useFigureFilter();
  return (
    <div
      className="cn-rail-list"
      role="tablist"
      aria-label="Dashboard tabs"
      aria-orientation={horizontal ? 'horizontal' : 'vertical'}
      data-horizontal={horizontal || undefined}
      data-testid="tab-rail"
    >
      {stories.map((story) => {
        const c = railCounts(story, filter);
        const style = styles.get(story.tab);
        const active = story.tab === selected;
        return (
          <UnstyledButton
            key={story.tab}
            className="cn-rail-item"
            role="tab"
            aria-selected={story.tab === selected}
            data-testid="rail-item"
            data-tab={story.tab}
            data-dim={(filter !== 'all' && c.lit === 0) || undefined}
            onClick={() => onSelect(story.tab)}
          >
            <Group gap={8} wrap="nowrap" align="center" justify="space-between">
              <Group gap={8} wrap="nowrap" align="center" style={{ minWidth: 0 }}>
                <ThemeIcon
                  size={28}
                  radius="md"
                  variant={active ? 'filled' : 'light'}
                  color={style?.color ?? 'gray'}
                  style={{ flex: 'none' }}
                >
                  <Icon icon={style?.icon ?? 'mdi:tab'} width={18} height={18} />
                </ThemeIcon>
                <Text size="sm" fw={600} style={{ minWidth: 0, wordBreak: 'break-word' }} c="inherit">
                  {story.tab}
                </Text>
              </Group>
              <Text size="xs" fw={700} c="inherit" title={plural(c.figures, 'figure')}>
                {c.figures}
              </Text>
            </Group>
            {(c.ai > 0 || c.revised > 0 || c.aside > 0) && (
              <Group gap={10} wrap="nowrap" mt={4} pl={36}>
                {c.ai > 0 && <Mini icon={WandSparkles} n={c.ai} title={`${c.ai} proposed by the AI`} />}
                {c.revised > 0 && (
                  <Mini icon={PencilLine} n={c.revised} title={`${c.revised} revised by the AI`} />
                )}
                {c.aside > 0 && <Mini icon={EyeOff} n={c.aside} title={`${c.aside} set aside`} />}
              </Group>
            )}
          </UnstyledButton>
        );
      })}
    </div>
  );
};
