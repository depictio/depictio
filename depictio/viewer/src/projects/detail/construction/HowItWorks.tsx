import React from 'react';
import { Box, Group, List, Stack, Text, Title, UnstyledButton } from '@mantine/core';
import { LibraryBig, PencilLine, Scale, WandSparkles } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

import { useFigureFilter } from './FigureFilter';
import { Disclosure, Glyph } from './shared';
import type { HowCounts } from './traceModel';
import { FILTER_LABELS, type FilterKey } from './tracePure';

const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

interface StepProps {
  n: number;
  icon: LucideIcon;
  title: string;
  /** The headline count: "12 figures". */
  big: string;
  /** What it was about, or that it did nothing. */
  small: string;
  /** The filter the step lights; a step with none is only told. */
  filter?: FilterKey;
}

const Step: React.FC<StepProps> = ({ n, icon, title, big, small, filter: key }) => {
  const { filter, toggle } = useFigureFilter();
  const active = key !== undefined && filter === key;
  const body = (
    <Group gap="sm" wrap="nowrap" align="flex-start">
      <span className="cn-step-badge" style={{ width: 36, height: 36 }}>
        <Glyph icon={icon} size={18} />
        <span className="cn-step-num" style={{ width: 16, height: 16, fontSize: 10 }}>
          {n}
        </span>
      </span>
      <Stack gap={0} style={{ minWidth: 0 }}>
        <Text size="xs" c="dimmed" fw={700} tt="uppercase">
          {title}
        </Text>
        <Text size="md" fw={700}>
          {big}
        </Text>
        <Text size="xs" c="dimmed">
          {small}
        </Text>
      </Stack>
    </Group>
  );
  return key ? (
    <UnstyledButton
      className="cn-how-step"
      data-filter={key}
      data-active={active || undefined}
      data-testid="how-step"
      aria-pressed={active}
      title={active ? 'Show every figure again' : `Light up only what this step touched (${FILTER_LABELS[key]})`}
      onClick={() => toggle(key)}
    >
      {body}
    </UnstyledButton>
  ) : (
    <Box className="cn-how-step" data-testid="how-step">
      {body}
    </Box>
  );
};

const FILTERS: FilterKey[] = ['all', 'ai', 'revised', 'jev', 'aside'];

/**
 * The build in four steps, left to right: the catalog's rules place figures,
 * the AI proposes and revises, Jev arbitrates, the AI writes the texts. The
 * steps that touch figures double as the page's filter (the grids dim what the
 * step did not touch); the buttons under them set it too.
 */
export const HowItWorks: React.FC<{ counts: HowCounts }> = ({ counts }) => {
  const { filter, toggle } = useFigureFilter();
  const jev = counts.duels + counts.judged;
  return (
    <Stack gap="sm" data-testid="how-it-works">
      <Title order={4}>How the AI built this dashboard</Title>
      <Box className="cn-how">
        <Step
          n={1}
          icon={LibraryBig}
          title="Catalog"
          big={plural(counts.catalog, 'figure')}
          small="placed by rules"
        />
        <Step
          n={2}
          icon={WandSparkles}
          title="AI proposes"
          big={counts.proposed === 0 ? 'Nothing added' : `${counts.proposed} proposed`}
          small={`${counts.kept} kept, ${counts.revised} revised`}
          filter="ai"
        />
        <Step
          n={3}
          icon={Scale}
          title="Jev arbitrates"
          big={jev === 0 ? 'Not used' : plural(counts.duels, 'duel')}
          small={jev === 0 ? 'no decision to take' : plural(counts.judged, 'usefulness judgement')}
          filter="jev"
        />
        <Step
          n={4}
          icon={PencilLine}
          title="AI writes"
          big={plural(counts.texts, 'text')}
          small="titles, intros, notes"
        />
      </Box>
      <Group gap={6} wrap="wrap" align="center" data-testid="figure-filter">
        <Text size="xs" c="dimmed" fw={700} tt="uppercase">
          Show
        </Text>
        {FILTERS.map((key) => (
          <UnstyledButton
            key={key}
            className="cn-filter-btn"
            aria-pressed={key === filter}
            data-filter={key}
            onClick={() => (key === 'all' ? filter !== 'all' && toggle(filter) : toggle(key))}
          >
            {FILTER_LABELS[key]}
            {key === 'aside' && counts.setAside > 0 ? ` ${counts.setAside}` : ''}
            {key === 'revised' && counts.revised > 0 ? ` ${counts.revised}` : ''}
          </UnstyledButton>
        ))}
      </Group>
      <Disclosure title="How to read this page">
        <List size="sm" spacing={4} c="dimmed">
          <List.Item>Each tab below lists its figures once, the lead first. Open a tab to see them.</List.Item>
          <List.Item>
            The chip says where a figure came from: the catalog, the AI, or a catalog figure the AI
            revised (the change is written under it).
          </List.Item>
          <List.Item>
            The round icon says who decided: a gear for the composer's rules, a robot for a language
            model, a scale for Jev with how sure it was. Hover it for the details.
          </List.Item>
          <List.Item>Pick a step or a button above to light up only the figures it touched.</List.Item>
          <List.Item>Click a figure to open its sheet.</List.Item>
        </List>
      </Disclosure>
    </Stack>
  );
};
