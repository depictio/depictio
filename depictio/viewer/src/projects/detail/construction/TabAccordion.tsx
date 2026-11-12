import React, { useState } from 'react';
import { Accordion, Box, Group, Stack, Text, UnstyledButton } from '@mantine/core';
import {
  CircleCheck,
  EyeOff,
  Info,
  LayoutGrid,
  PanelTop,
  PencilLine,
  Scale,
  WandSparkles,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

import { DuelCard } from './DuelCard';
import { useFigureFilter } from './FigureFilter';
import { FigureThumb, ProvenanceGrid } from './ProvenanceGrid';
import { CountPill, DeciderIcon, Disclosure, Glyph, IconPill, OriginChip } from './shared';
import type { Attribution, JudgedEntry, SetAsideEntry, TabStory, TraceIndex } from './traceModel';
import { matchesFilter } from './tracePure';

const pct = (x: number): number => Math.round(x * 100);
const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

/** A proposal the checks refused: no component was ever made, so no thumbnail either. */
const REFUSED: Attribution = { engine: 'rule', label: 'refused by the checks' };

/** A tab holds an AI decision when the AI proposed, revised or was arbitrated on one of its figures. */
const hasAiDecision = (s: TabStory): boolean =>
  s.ai.length > 0 ||
  s.duels.length > 0 ||
  s.judged.length > 0 ||
  s.figures.some((f) => f.origin !== 'catalog');

/** Jev's side of a tab in a chip: its confidence in the duel. */
function duelChip(story: TabStory): string | null {
  const [first] = story.duels;
  if (!first) return null;
  if (story.duels.length > 1) return plural(story.duels.length, 'duel');
  if (first.confidence == null) return 'Jev duel';
  return first.decided === 'jev'
    ? `Jev ${pct(first.confidence)}%`
    : `Jev unsure ${pct(first.confidence)}%`;
}

const Header: React.FC<{ story: TabStory }> = ({ story }) => {
  const ai = story.figures.filter((f) => f.origin === 'ai').length;
  const revised = story.figures.filter((f) => f.origin === 'revised').length;
  const aside = story.setAside.length + story.rejected.length;
  const duel = duelChip(story);
  return (
    <Group gap="sm" wrap="nowrap" align="center" style={{ minWidth: 0 }}>
      <span className="cn-chip" data-tone="paper" style={{ width: 30, height: 30 }}>
        <Glyph icon={PanelTop} size={17} />
      </span>
      <Stack gap={4} style={{ minWidth: 0, flex: 1 }}>
        <Group gap={6} wrap="wrap" align="center" style={{ rowGap: 4 }}>
          <Text fw={700} size="md" style={{ wordBreak: 'break-word' }}>
            {story.tab}
          </Text>
          <IconPill icon={LayoutGrid} color="neutral">
            {plural(story.figures.length, 'figure')}
          </IconPill>
          {ai > 0 && (
            <IconPill icon={WandSparkles} color="accent">
              {ai} AI
            </IconPill>
          )}
          {revised > 0 && (
            <IconPill icon={PencilLine} color="accent">
              {revised} revised
            </IconPill>
          )}
          {duel && (
            <IconPill icon={Scale} color="accent">
              {duel}
            </IconPill>
          )}
          {aside > 0 && (
            <IconPill icon={EyeOff} color="neutral">
              {aside} set aside
            </IconPill>
          )}
        </Group>
        {story.question && (
          <Text size="xs" c="dimmed" truncate="end" data-testid="tab-question">
            {story.question}
          </Text>
        )}
      </Stack>
    </Group>
  );
};

/** A titled, foldable block of a tab with its icon and count. */
const Section: React.FC<{
  icon: LucideIcon;
  title: string;
  count?: number;
  defaultOpen?: boolean;
  testId: string;
  children: React.ReactNode;
}> = ({ icon, title, count, defaultOpen = false, testId, children }) => (
  <Box data-testid={testId}>
    <Disclosure
      defaultOpen={defaultOpen}
      title={
        <Box component="span" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <Glyph icon={icon} size={15} />
          {title}
          {count != null && <CountPill>{count}</CountPill>}
        </Box>
      }
    >
      <Box pt={4}>{children}</Box>
    </Disclosure>
  </Box>
);

const TitleButton: React.FC<{ tag: string; title: string; onOpen: (tag: string) => void }> = ({
  tag,
  title,
  onOpen,
}) => (
  <UnstyledButton
    onClick={() => onOpen(tag)}
    aria-label={`Open ${title}`}
    style={{ minWidth: 0, textAlign: 'left' }}
  >
    <Text size="sm" fw={600} style={{ wordBreak: 'break-word' }}>
      {title}
    </Text>
  </UnstyledButton>
);

/** One usefulness judgement, on a line: the figure, keep or set aside, how sure Jev was. */
const JudgedLine: React.FC<{ entry: JudgedEntry; onOpen: (tag: string) => void }> = ({
  entry,
  onOpen,
}) => (
  <Group gap={8} wrap="nowrap" align="center" data-testid="judged-line" data-answer={entry.answer}>
    <Glyph icon={entry.answer === 'keep' ? CircleCheck : EyeOff} size={15} className="cn-muted-icon" />
    <Box style={{ flex: 1, minWidth: 0 }}>
      <TitleButton tag={entry.tag} title={entry.title} onOpen={onOpen} />
    </Box>
    <Text size="xs" c="dimmed" style={{ whiteSpace: 'nowrap' }}>
      {entry.answer}
      {entry.confidence != null ? ` · ${pct(entry.confidence)}%` : ''}
    </Text>
  </Group>
);

const SetAsideRow: React.FC<{
  entry: SetAsideEntry;
  index: TraceIndex;
  dim: boolean;
  onOpen: (tag: string) => void;
}> = ({ entry, index, dim, onOpen }) => {
  const fiche = index.byTag.get(entry.tag);
  return (
    <Group
      gap="sm"
      wrap="nowrap"
      align="center"
      className="cn-row"
      data-testid="set-aside-row"
      data-tag={entry.tag}
      data-dim={dim || undefined}
    >
      {entry.recoverable && fiche && <FigureThumb fiche={fiche} scale={0.2} />}
      <Stack gap={2} style={{ flex: 1, minWidth: 0 }}>
        <Group gap={6} wrap="wrap" align="center">
          <TitleButton tag={entry.tag} title={entry.title} onOpen={onOpen} />
          <OriginChip origin={entry.origin} />
        </Group>
        {entry.reason && (
          <Text size="xs" c="dimmed" lineClamp={2}>
            {entry.reason}
          </Text>
        )}
      </Stack>
      <DeciderIcon attribution={entry.decider} />
    </Group>
  );
};

const Body: React.FC<{ story: TabStory; index: TraceIndex; onOpen: (tag: string) => void }> = ({
  story,
  index,
  onOpen,
}) => {
  const { filter } = useFigureFilter();
  const aside = story.setAside.length + story.rejected.length;
  const jev = story.duels.length > 0 || story.judged.length > 0;
  return (
    <Stack gap="md" data-testid="tab-body">
      <Section icon={LayoutGrid} title="Figures" count={story.figures.length} defaultOpen testId="section-figures">
        <ProvenanceGrid figures={story.figures} index={index} onOpen={onOpen} />
      </Section>

      {jev && (
        <Section
          icon={Scale}
          title="Jev arbitration"
          count={story.duels.length + story.judged.length}
          testId="section-jev"
        >
          <Stack gap="xs">
            {story.duels.map((duel) => (
              <DuelCard
                key={duel.candidates.map((c) => c.label).join('|')}
                duel={duel}
                index={index}
                onOpen={onOpen}
              />
            ))}
            {story.judged.length > 0 && (
              <Stack gap={4}>
                <Text size="xs" c="dimmed">
                  Does each figure help answer the tab's question?
                </Text>
                {story.judged.map((j) => (
                  <JudgedLine key={j.tag} entry={j} onOpen={onOpen} />
                ))}
              </Stack>
            )}
          </Stack>
        </Section>
      )}

      {aside > 0 && (
        <Section icon={EyeOff} title="Set aside" count={aside} testId="section-aside">
          <Stack gap={6}>
            {story.setAside.map((entry) => (
              <SetAsideRow
                key={entry.tag}
                entry={entry}
                index={index}
                dim={!matchesFilter(filter, { origin: entry.origin, jev: entry.jev, aside: true })}
                onOpen={onOpen}
              />
            ))}
            {story.rejected.map((r, i) => (
              <Group
                key={`${r.label}-${i}`}
                gap="sm"
                wrap="nowrap"
                align="center"
                className="cn-row"
                data-testid="set-aside-row"
                data-dim={!matchesFilter(filter, { origin: 'ai', aside: true }) || undefined}
              >
                <Stack gap={2} style={{ flex: 1, minWidth: 0 }}>
                  <Group gap={6} wrap="wrap" align="center">
                    <Text size="sm" fw={600} style={{ wordBreak: 'break-word' }}>
                      {r.label}
                    </Text>
                    <OriginChip origin="ai" />
                  </Group>
                  <Text size="xs" c="dimmed" lineClamp={2}>
                    {r.reason ? `Refused: ${r.reason}` : 'Refused'}
                  </Text>
                </Stack>
                <DeciderIcon attribution={REFUSED} />
              </Group>
            ))}
          </Stack>
        </Section>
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

/**
 * One foldable item per dashboard tab: its name, question and a few chips in
 * the header; inside, the figures in one provenance grid, Jev's arbitration,
 * what was set aside, and why the AI added nothing when it did not. The first
 * tab where the AI decided something opens at first; the others stay folded and
 * mount their live thumbnails only once opened.
 */
export const TabAccordion: React.FC<{
  stories: TabStory[];
  index: TraceIndex;
  onOpen: (tag: string) => void;
}> = ({ stories, index, onOpen }) => {
  const [open, setOpen] = useState<string[]>(() => {
    const first = stories.find(hasAiDecision) ?? stories[0];
    return first ? [first.tab] : [];
  });
  // A tab's thumbnails are live renders: draw them once its item has been opened.
  const [seen, setSeen] = useState<ReadonlySet<string>>(() => new Set(open));
  const change = (next: string[]) => {
    setOpen(next);
    setSeen((cur) => new Set([...cur, ...next]));
  };
  return (
    <Accordion
      multiple
      variant="separated"
      radius="md"
      value={open}
      onChange={change}
      chevronPosition="right"
      classNames={{ item: 'cn-card', control: 'cn-acc-control' }}
      data-testid="construction-tabs"
    >
      {stories.map((story) => (
        <Accordion.Item key={story.tab} value={story.tab} data-testid="tab-story" data-tab={story.tab}>
          <Accordion.Control>
            <Header story={story} />
          </Accordion.Control>
          <Accordion.Panel>
            {seen.has(story.tab) && <Body story={story} index={index} onOpen={onOpen} />}
          </Accordion.Panel>
        </Accordion.Item>
      ))}
    </Accordion>
  );
};
