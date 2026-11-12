import React, { useEffect, useMemo, useState } from 'react';
import { Group, Paper, SimpleGrid, Stack, Text, Title } from '@mantine/core';
import { useInViewport } from '@mantine/hooks';
import { CircleQuestionMark, PanelTop } from 'lucide-react';

import { ComponentStrip, type ComponentRef } from './ComponentStrip';
import { DuelCard } from './DuelCard';
import { CountPill, Disclosure, Glyph } from './shared';
import { RULE_ATTRIBUTION, ruleReason, type TabStory as Story, type TraceIndex } from './traceModel';

/** Thumbnails in the three columns: small, the sheet opens on a click. */
const COLUMN_SCALE = 0.4;
const COLUMN_LIMIT = 4;

const Column: React.FC<{
  label: string;
  count: number;
  hint: string;
  children: React.ReactNode;
}> = ({ label, count, hint, children }) => (
  <Stack gap="xs" style={{ minWidth: 0 }} data-testid="story-column">
    <Stack gap={0}>
      <Group gap={6} wrap="nowrap">
        <Text size="xs" c="dimmed" fw={700} tt="uppercase">
          {label}
        </Text>
        <CountPill>{count}</CountPill>
      </Group>
      <Text size="xs" c="dimmed">
        {hint}
      </Text>
    </Stack>
    {children}
  </Stack>
);

/**
 * One tab's story: its question and a sentence on how it came out, then three
 * columns (what the catalog offered, what the AI added, what is on the
 * dashboard) and the duels where the decision model arbitrated. The thumbnails
 * are live renders, so a card draws them only once it nears the screen.
 */
export const TabStoryCard: React.FC<{
  story: Story;
  index: TraceIndex;
  onOpen: (tag: string) => void;
}> = ({ story, index, onOpen }) => {
  const { ref, inViewport } = useInViewport();
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    if (inViewport) setSeen(true);
  }, [inViewport]);

  const refs = useMemo(() => {
    const make = (tag: string, extra: Partial<ComponentRef> = {}): ComponentRef | null => {
      const fiche = index.byTag.get(tag);
      return fiche
        ? {
            fiche,
            attribution: index.attribution.get(tag) ?? RULE_ATTRIBUTION,
            diffs: [],
            ...extra,
          }
        : null;
    };
    const aside = (tag: string): Partial<ComponentRef> => {
      const status = index.byTag.get(tag)?.status;
      if (status === 'dropped') {
        const reason = ruleReason(index, tag);
        return { dimmed: true, caption: reason ? `Set aside: ${reason}` : 'Set aside' };
      }
      if (status === 'folded') return { caption: 'Folded under more figures' };
      return {};
    };
    const list = (items: (ComponentRef | null)[]): ComponentRef[] =>
      items.filter((x): x is ComponentRef => x !== null);
    return {
      catalog: list(story.catalog.map((t) => make(t, aside(t)))),
      ai: list(story.ai.map((t) => make(t, aside(t)))),
      dashboard: list(story.onDashboard.map((t) => make(t, { starred: t === story.lead }))),
    };
  }, [story, index]);

  const strip = (items: ComponentRef[], quiet: boolean): React.ReactNode =>
    seen ? (
      <ComponentStrip
        refs={items}
        onOpen={onOpen}
        limit={COLUMN_LIMIT}
        collapsible={false}
        scale={COLUMN_SCALE}
        quiet={quiet}
      />
    ) : (
      <div style={{ minHeight: 90 }} />
    );

  return (
    <Paper
      ref={ref}
      radius="md"
      p="md"
      className="cn-card"
      data-testid="tab-story"
      data-tab={story.tab}
      style={{ minWidth: 0 }}
    >
      <Stack gap="md">
        <Stack gap={4}>
          <Group gap={8} wrap="nowrap" align="center">
            <span className="cn-chip" data-tone="paper" style={{ width: 30, height: 30 }}>
              <Glyph icon={PanelTop} size={17} />
            </span>
            <Title order={4} style={{ wordBreak: 'break-word' }}>
              {story.tab}
            </Title>
          </Group>
          {story.question && (
            <Group gap={6} wrap="nowrap" align="flex-start">
              <Glyph icon={CircleQuestionMark} size={16} className="cn-muted-icon" style={{ marginTop: 3 }} />
              <Text size="sm" c="dimmed">
                {story.question}
              </Text>
            </Group>
          )}
          <Text size="sm" fw={500} data-testid="tab-summary">
            {story.summary}
          </Text>
        </Stack>

        <SimpleGrid cols={{ base: 1, md: 3 }} spacing="lg">
          <Column
            label="From the catalog"
            count={refs.catalog.length}
            hint="Figures the composer's rules proposed"
          >
            {refs.catalog.length > 0 ? (
              strip(refs.catalog, true)
            ) : (
              <Text size="sm" c="dimmed">
                No figure.
              </Text>
            )}
          </Column>
          <Column label="Added by the AI" count={refs.ai.length} hint="Figures the language model proposed">
            {refs.ai.length > 0 ? (
              strip(refs.ai, true)
            ) : (
              <Stack gap={6}>
                <Text size="sm" c="dimmed">
                  Nothing added.
                </Text>
                {story.aiWhy && (
                  <Disclosure title="Why?">
                    <Text size="sm">{story.aiWhy}</Text>
                  </Disclosure>
                )}
              </Stack>
            )}
            {story.rejected.length > 0 && (
              <Stack gap={2}>
                {story.rejected.map((r, i) => (
                  <Text key={`${r.label}-${i}`} size="xs" c="dimmed">
                    {r.label}: {r.reason ? `refused, ${r.reason}` : 'refused'}
                  </Text>
                ))}
              </Stack>
            )}
          </Column>
          <Column
            label="On the dashboard"
            count={refs.dashboard.length}
            hint="What the tab shows; the star is its lead"
          >
            {refs.dashboard.length > 0 ? (
              strip(refs.dashboard, false)
            ) : (
              <Text size="sm" c="dimmed">
                No figure.
              </Text>
            )}
          </Column>
        </SimpleGrid>

        {story.duels.map((duel) => (
          <DuelCard key={duel.candidates.map((c) => c.label).join('|')} duel={duel} index={index} onOpen={onOpen} />
        ))}
      </Stack>
    </Paper>
  );
};
