import React, { useMemo } from 'react';
import { Box, Group, Stack, Text, Title, Tooltip, UnstyledButton } from '@mantine/core';
import { ChevronRight, EyeOff, Info, Scale } from 'lucide-react';
import { Z_LAYERS } from 'depictio-react-core';

import { usePreviewStore, useTabComponents, useTabSections } from './ComponentPreview';
import { useFigureFilter } from './FigureFilter';
import { FigureThumb, FigureTile } from './FigureTile';
import { Glyph } from './shared';
import type { FigureEntry, SetAsideEntry, TabStory, TraceIndex } from './traceModel';
import { groupBySection, matchesFilter } from './tracePure';

const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

/** Jev's side of a tab in a few words: "1 duel, 3 judgements". */
export function jevSummary(story: TabStory): string {
  const parts: string[] = [];
  if (story.duels.length > 0) parts.push(plural(story.duels.length, 'duel'));
  if (story.judged.length > 0) parts.push(plural(story.judged.length, 'judgement'));
  return parts.join(', ');
}

const AsideItem: React.FC<{
  entry: SetAsideEntry;
  index: TraceIndex;
  dim: boolean;
  selected: boolean;
  onSelect: (tag: string) => void;
}> = ({ entry, index, dim, selected, onSelect }) => {
  const fiche = index.byTag.get(entry.tag);
  return (
    <Tooltip
      label={entry.reason || 'Set aside'}
      withArrow
      multiline
      maw={280}
      openDelay={120}
      zIndex={Z_LAYERS.tooltip}
    >
      <UnstyledButton
        className="cn-aside-item"
        data-testid="set-aside-row"
        data-tag={entry.tag}
        data-dim={dim || undefined}
        aria-pressed={selected}
        aria-label={`${entry.title}, set aside`}
        onClick={() => onSelect(entry.tag)}
      >
        {entry.recoverable && fiche && <FigureThumb fiche={fiche} scale={0.16} maxHeight={60} />}
        <Text size="10px" fw={600} lineClamp={2} mt={entry.recoverable ? 4 : 0}>
          {entry.title}
        </Text>
      </UnstyledButton>
    </Tooltip>
  );
};

/**
 * One tab drawn as its dashboard is: the question as a header, Jev's part in a
 * line, then its figures grouped by section in the dashboard's order (the tab
 * document's declared sections, then the stored layout's rows and columns),
 * each framed by where it came from. What was set aside sits below as small
 * greyed thumbnails; a line says why the AI added nothing when that is so.
 */
export const TabMirror: React.FC<{
  story: TabStory;
  index: TraceIndex;
  selectedTag: string | null;
  jevOpen: boolean;
  onSelect: (tag: string) => void;
  onOpenJev: () => void;
}> = ({ story, index, selectedTag, jevOpen, onSelect, onOpenJev }) => {
  const { filter } = useFigureFilter();
  const store = usePreviewStore();
  const live = useTabComponents(store, story.tab);
  const declared = useTabSections(store, story.tab);

  const groups = useMemo(
    () =>
      groupBySection<FigureEntry>(
        story.figures,
        {
          section: (f) => live?.get(f.tag)?.metadata.section ?? index.byTag.get(f.tag)?.section,
          position: (f) => live?.get(f.tag)?.layout,
        },
        declared ?? [],
      ),
    [story.figures, live, declared, index],
  );
  const aside = story.setAside.length + story.rejected.length;
  const jev = jevSummary(story);

  return (
    <Stack gap="md" data-testid="tab-mirror" data-tab={story.tab} style={{ minWidth: 0 }}>
      <Stack gap={4}>
        <Title order={4} style={{ wordBreak: 'break-word' }}>
          {story.tab}
        </Title>
        {story.question && (
          <Text size="sm" c="dimmed" data-testid="tab-question">
            {story.question}
          </Text>
        )}
        {jev && (
          <UnstyledButton
            onClick={onOpenJev}
            aria-pressed={jevOpen}
            className="cn-filter-btn"
            style={{ alignSelf: 'flex-start' }}
            data-testid="jev-line"
          >
            <Group gap={6} wrap="nowrap" align="center">
              <Glyph icon={Scale} size={13} />
              Jev arbitration: {jev}
              <Glyph icon={ChevronRight} size={13} />
            </Group>
          </UnstyledButton>
        )}
      </Stack>

      {story.figures.length === 0 && (
        <Text size="sm" c="dimmed">
          No figure on this tab.
        </Text>
      )}

      {groups.map((group) => (
        <Stack gap={6} key={group.name ?? '\u0000none'} data-testid="mirror-section" data-section={group.name ?? ''}>
          {(group.name || groups.length > 1) && (
            <Group gap={6} align="center">
              <Text size="xs" c="dimmed" fw={700} tt="uppercase" className="cn-msection-title">
                {group.name ?? 'Other figures'}
              </Text>
              <Text size="xs" c="dimmed">
                {group.items.length}
              </Text>
            </Group>
          )}
          <Box className="cn-mgrid">
            {group.items.map((entry) => {
              const fiche = index.byTag.get(entry.tag);
              return fiche ? (
                <FigureTile
                  key={entry.tag}
                  entry={entry}
                  fiche={fiche}
                  dim={!matchesFilter(filter, entry)}
                  selected={selectedTag === entry.tag}
                  onSelect={onSelect}
                />
              ) : null;
            })}
          </Box>
        </Stack>
      ))}

      {aside > 0 && (
        <Stack gap={6} data-testid="section-aside">
          <Group gap={6} align="center">
            <Glyph icon={EyeOff} size={14} className="cn-muted-icon" />
            <Text size="xs" c="dimmed" fw={700} tt="uppercase" className="cn-msection-title">
              Set aside ({aside})
            </Text>
          </Group>
          <Box className="cn-aside-strip">
            {story.setAside.map((entry) => (
              <AsideItem
                key={entry.tag}
                entry={entry}
                index={index}
                dim={!matchesFilter(filter, { origin: entry.origin, jev: entry.jev, aside: true })}
                selected={selectedTag === entry.tag}
                onSelect={onSelect}
              />
            ))}
            {story.rejected.map((r, i) => (
              <Tooltip
                key={`${r.label}-${i}`}
                label={r.reason ? `Refused: ${r.reason}` : 'Refused by the checks'}
                withArrow
                multiline
                maw={280}
                openDelay={120}
                zIndex={Z_LAYERS.tooltip}
              >
                <Box
                  className="cn-aside-item"
                  tabIndex={0}
                  data-testid="set-aside-row"
                  data-dim={!matchesFilter(filter, { origin: 'ai', aside: true }) || undefined}
                >
                  <Text size="10px" fw={600} lineClamp={2}>
                    {r.label}
                  </Text>
                  <Text size="10px" c="dimmed">
                    refused
                  </Text>
                </Box>
              </Tooltip>
            ))}
          </Box>
        </Stack>
      )}

      {story.ai.length === 0 && story.aiWhy && (
        <Group gap={6} wrap="nowrap" align="flex-start" data-testid="ai-why">
          <Glyph icon={Info} size={15} className="cn-muted-icon" style={{ marginTop: 3 }} />
          <Text size="sm" c="dimmed">
            <Text span inherit fw={600} c="var(--mantine-color-text)">
              Why the AI added nothing:
            </Text>{' '}
            {story.aiWhy}
          </Text>
        </Group>
      )}
    </Stack>
  );
};
