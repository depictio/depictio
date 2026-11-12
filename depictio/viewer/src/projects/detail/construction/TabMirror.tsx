import React, { useMemo, useState } from 'react';
import {
  Accordion,
  Badge,
  Box,
  Group,
  Stack,
  Text,
  ThemeIcon,
  Title,
  Tooltip,
  UnstyledButton,
} from '@mantine/core';
import { useElementSize } from '@mantine/hooks';
import { Icon } from '@iconify/react';
import { ChevronRight, EyeOff, Info, Scale } from 'lucide-react';
import {
  resolveSectionColor,
  SectionAccordion,
  SectionAccordionItem,
  SectionHeader,
  Z_LAYERS,
} from 'depictio-react-core';
import type { FilterSectionSpec } from 'depictio-react-core';

import { usePreviewStore, useTabComponents, useTabSections } from './ComponentPreview';
import type { GridBox, TabStyle } from './ComponentPreview';
import { ConstructionLegend } from './ConstructionLegend';
import { useFigureFilter } from './FigureFilter';
import { FigureThumb, FigureTile } from './FigureTile';
import { Glyph } from './shared';
import type { FigureEntry, SetAsideEntry, TabStory, TraceIndex } from './traceModel';
import { groupBySection, matchesFilter } from './tracePure';

const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

/** The dashboard's grid has 8 columns; the mirror keeps them. */
const COLS = 8;

/**
 * How many of the mirror's columns a tile spans: its width on the dashboard,
 * never under a quarter (a narrow card would be unreadable at this scale),
 * half when the dashboard gave none, and wider as the mirror narrows.
 */
export function tileSpan(layout: GridBox | undefined, mirrorWidth: number): number {
  const w = layout && layout.panel !== 'left' ? layout.w : COLS / 2;
  const span = Math.min(COLS, Math.max(2, Math.round(w)));
  if (mirrorWidth > 0 && mirrorWidth < 480) return COLS;
  if (mirrorWidth > 0 && mirrorWidth < 760) return span <= COLS / 2 ? COLS / 2 : COLS;
  return span;
}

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
        {entry.recoverable && fiche && <FigureThumb fiche={fiche} maxHeight={100} />}
        <Text size="xs" fw={600} lineClamp={2} mt={entry.recoverable ? 4 : 0}>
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
  /** The tab's icon and colour, as its dashboard draws them. */
  tabStyle: TabStyle | undefined;
  selectedTag: string | null;
  jevOpen: boolean;
  onSelect: (tag: string) => void;
  onOpenJev: () => void;
}> = ({ story, index, tabStyle, selectedTag, jevOpen, onSelect, onOpenJev }) => {
  const { filter } = useFigureFilter();
  const { ref, width } = useElementSize<HTMLDivElement>();
  const store = usePreviewStore();
  const live = useTabComponents(store, story.tab);
  const specs = useTabSections(store, story.tab);
  const declared = useMemo(() => (specs ?? []).map((x) => x.name), [specs]);
  const specOf = useMemo(
    () => new Map<string, FilterSectionSpec>((specs ?? []).map((x) => [x.name, x])),
    [specs],
  );
  // Every section opens; a click on its header folds it, as on the dashboard.
  const [folded, setFolded] = useState<Set<string>>(() => new Set());

  const groups = useMemo(
    () =>
      groupBySection<FigureEntry>(
        story.figures,
        {
          section: (f) => live?.get(f.tag)?.metadata.section ?? index.byTag.get(f.tag)?.section,
          position: (f) => live?.get(f.tag)?.layout,
        },
        declared,
      ),
    [story.figures, live, declared, index],
  );
  const keyOf = (name: string | null): string => name ?? '\u0000none';
  const keys = groups.map((g) => keyOf(g.name));
  const aside = story.setAside.length + story.rejected.length;
  const jev = jevSummary(story);

  return (
    <Stack
      gap="md"
      ref={ref as React.RefObject<HTMLDivElement>}
      data-testid="tab-mirror"
      data-tab={story.tab}
      style={{ minWidth: 0 }}
    >
      <Stack gap={4}>
        <Group gap={10} wrap="nowrap" align="center">
          <ThemeIcon size={34} radius="md" color={tabStyle?.color ?? 'gray'} style={{ flex: 'none' }}>
            <Icon icon={tabStyle?.icon ?? 'mdi:tab'} width={22} height={22} />
          </ThemeIcon>
          <Title order={4} style={{ wordBreak: 'break-word' }}>
            {story.tab}
          </Title>
        </Group>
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

      <ConstructionLegend />

      {story.figures.length === 0 && (
        <Text size="sm" c="dimmed">
          No figure on this tab.
        </Text>
      )}

      {groups.length > 0 && (
        <SectionAccordion
          value={keys.filter((k) => !folded.has(k))}
          onChange={(open) => setFolded(new Set(keys.filter((k) => !open.includes(k))))}
        >
          {groups.map((group) => {
            const name = group.name ?? 'Other figures';
            const spec = group.name ? specOf.get(group.name) : undefined;
            return (
              <SectionAccordionItem
                key={keyOf(group.name)}
                value={keyOf(group.name)}
                color={resolveSectionColor(spec?.color, name)}
                plain={spec?.appearance === 'plain'}
                name={name}
              >
                <Accordion.Control data-testid="mirror-section-header">
                  <SectionHeader
                    spec={spec ?? { name, icon: 'mdi:shape-outline' }}
                    name={name}
                    badge={
                      <Badge size="sm" variant="light" color="gray" radius="sm">
                        {group.items.length}
                      </Badge>
                    }
                  />
                </Accordion.Control>
                <Accordion.Panel>
                  <Box className="cn-mgrid" data-testid="mirror-section" data-section={group.name ?? ''}>
                    {group.items.map((entry) => {
                      const fiche = index.byTag.get(entry.tag);
                      return fiche ? (
                        <FigureTile
                          key={entry.tag}
                          entry={entry}
                          fiche={fiche}
                          dim={!matchesFilter(filter, entry)}
                          selected={selectedTag === entry.tag}
                          span={tileSpan(live?.get(entry.tag)?.layout, width)}
                          onSelect={onSelect}
                        />
                      ) : null;
                    })}
                  </Box>
                </Accordion.Panel>
              </SectionAccordionItem>
            );
          })}
        </SectionAccordion>
      )}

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
