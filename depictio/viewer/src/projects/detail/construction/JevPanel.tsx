import React from 'react';
import { Box, Group, Stack, Text, UnstyledButton } from '@mantine/core';
import { CircleCheck, EyeOff } from 'lucide-react';

import { DuelCard } from './DuelCard';
import { Glyph } from './shared';
import type { JudgedEntry, TabStory, TraceIndex } from './traceModel';

const pct = (x: number): number => Math.round(x * 100);

/** One usefulness judgement, on a line: the figure, keep or set aside, how sure Jev was. */
const JudgedLine: React.FC<{ entry: JudgedEntry; onOpen: (tag: string) => void }> = ({
  entry,
  onOpen,
}) => (
  <Group gap={8} wrap="nowrap" align="center" data-testid="judged-line" data-answer={entry.answer}>
    <Glyph icon={entry.answer === 'keep' ? CircleCheck : EyeOff} size={15} className="cn-muted-icon" />
    <Box style={{ flex: 1, minWidth: 0 }}>
      <UnstyledButton
        onClick={() => onOpen(entry.tag)}
        aria-label={`Open ${entry.title}`}
        style={{ minWidth: 0, textAlign: 'left' }}
      >
        <Text size="sm" fw={600} style={{ wordBreak: 'break-word' }}>
          {entry.title}
        </Text>
      </UnstyledButton>
    </Box>
    <Text size="xs" c="dimmed" style={{ whiteSpace: 'nowrap' }}>
      {entry.answer}
      {entry.confidence != null ? ` · ${pct(entry.confidence)}%` : ''}
    </Text>
  </Group>
);

/**
 * Everything the decision model did on one tab: each duel with its candidates
 * and how sure it was, then its usefulness judgements. A figure's name opens
 * its story.
 */
export const JevPanel: React.FC<{
  story: TabStory;
  index: TraceIndex;
  onSelect: (tag: string) => void;
}> = ({ story, index, onSelect }) => (
  <Stack gap="sm" data-testid="jev-panel">
    {story.duels.map((duel) => (
      <DuelCard
        key={duel.candidates.map((c) => c.label).join('|')}
        duel={duel}
        index={index}
        onOpen={onSelect}
        stacked
      />
    ))}
    {story.judged.length > 0 && (
      <Stack gap={4}>
        <Text size="xs" c="dimmed">
          Does each figure help answer the tab's question?
        </Text>
        {story.judged.map((j) => (
          <JudgedLine key={j.tag} entry={j} onOpen={onSelect} />
        ))}
      </Stack>
    )}
  </Stack>
);
