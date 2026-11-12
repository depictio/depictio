import React from 'react';
import { Box, Group, Paper, SimpleGrid, Stack, Text } from '@mantine/core';
import { Check, Crown, Scale } from 'lucide-react';
import type { ComponentFiche } from 'depictio-react-core';

import { ComponentStrip } from './ComponentStrip';
import { cssColor, Disclosure, Glyph, OriginChip } from './shared';
import { RULE_ATTRIBUTION, type Duel, type DuelCandidate, type TraceIndex } from './traceModel';

/** At most this many candidates are drawn side by side; the rest are listed. */
const SHOWN = 3;

const pct = (x: number): number => Math.round(x * 100);

/** How sure the decision model was, against the floor under which its answer is not used. */
export const Gauge: React.FC<{ duel: Duel }> = ({ duel }) => {
  const { confidence, floor, decided } = duel;
  const sure = decided === 'jev';
  return (
    <Stack gap={4} data-testid="duel-gauge">
      <Text size="sm" fw={600}>
        {confidence == null
          ? sure
            ? 'Jev chose'
            : "Jev was unsure, so the AI's own order was kept"
          : sure
            ? `Jev was ${pct(confidence)}% sure`
            : `Jev was unsure (${pct(confidence)}%), so the AI's own order was kept`}
      </Text>
      {confidence != null && (
        <Box
          role="img"
          aria-label={`Confidence ${pct(confidence)}%, floor ${pct(floor)}%`}
          style={{ position: 'relative', height: 8, maxWidth: 420, marginBottom: 14 }}
        >
          <Box
            style={{
              position: 'absolute',
              inset: 0,
              borderRadius: 4,
              background: 'var(--cn-well)',
              overflow: 'hidden',
            }}
          >
            <Box
              style={{
                width: `${Math.max(0, Math.min(1, confidence)) * 100}%`,
                height: '100%',
                background: sure ? 'var(--cn-accent)' : cssColor('orange'),
              }}
            />
          </Box>
          {/* The floor: under it, Jev's answer is not used. */}
          <Box
            style={{
              position: 'absolute',
              left: `${floor * 100}%`,
              top: -3,
              bottom: -3,
              width: 2,
              borderRadius: 1,
              background: 'var(--mantine-color-text)',
            }}
          />
          <Text
            size="10px"
            c="dimmed"
            style={{
              position: 'absolute',
              left: `${floor * 100}%`,
              top: 12,
              transform: 'translateX(-50%)',
              whiteSpace: 'nowrap',
            }}
          >
            {pct(floor)}% floor
          </Text>
        </Box>
      )}
    </Stack>
  );
};

const Candidate: React.FC<{
  candidate: DuelCandidate;
  fiche?: ComponentFiche;
  winner: boolean;
  crowned: boolean;
  index: TraceIndex;
  onOpen: (tag: string) => void;
}> = ({ candidate, fiche, winner, crowned, index, onOpen }) => (
  <Stack
    gap={4}
    data-testid="duel-candidate"
    data-winner={winner || undefined}
    style={{
      minWidth: 0,
      padding: 6,
      borderRadius: 'var(--cn-radius)',
      outline: winner ? '2px solid var(--cn-accent)' : '1px solid var(--cn-hair)',
      outlineOffset: winner ? 0 : -1,
    }}
  >
    <Group gap={6} wrap="nowrap" justify="space-between">
      <OriginChip origin={candidate.byAi ? 'ai' : 'catalog'} />
      {winner && (
        <Group gap={4} wrap="nowrap" style={{ color: 'var(--cn-accent-fg)' }}>
          <Glyph icon={crowned ? Crown : Check} size={14} />
          <Text size="xs" fw={700} c="inherit">
            {crowned ? 'Chosen' : 'Kept first'}
          </Text>
        </Group>
      )}
    </Group>
    {fiche ? (
      <ComponentStrip
        refs={[
          {
            fiche,
            attribution: index.attribution.get(fiche.tag) ?? RULE_ATTRIBUTION,
            diffs: [],
          },
        ]}
        onOpen={onOpen}
        collapsible={false}
        scale={0.4}
        quiet
      />
    ) : (
      <Text size="sm" fw={600} style={{ wordBreak: 'break-word' }}>
        {candidate.title}
      </Text>
    )}
  </Stack>
);

/**
 * One time the decision model arbitrated: the question, the figures it chose
 * among side by side (the winner ringed), and how sure it was against the floor.
 */
export const DuelCard: React.FC<{
  duel: Duel;
  index: TraceIndex;
  onOpen: (tag: string) => void;
  /** One candidate per row, for a narrow column (the drawer). */
  stacked?: boolean;
}> = ({ duel, index, onOpen, stacked }) => {
  const winnerIx = duel.candidates.findIndex((c) =>
    duel.winnerLabel ? c.label === duel.winnerLabel : c.tag != null && c.tag === duel.winnerTag,
  );
  // The winner first, then the others by the probability they were given.
  const ordered = duel.candidates
    .map((c, i) => ({ c, i }))
    .sort((a, b) =>
      a.i === winnerIx ? -1 : b.i === winnerIx ? 1 : (b.c.probability ?? 0) - (a.c.probability ?? 0) || a.i - b.i,
    );
  const shown = ordered.slice(0, SHOWN);
  const more = ordered.slice(SHOWN);
  return (
    <Paper radius="md" p="xs" className="cn-card" data-testid="duel-card" style={{ minWidth: 0 }}>
      <Stack gap="xs">
        <Group gap={8} wrap="nowrap" align="center">
          <span className="cn-chip" data-tone="accent" data-size="sm" style={{ width: 24, height: 24 }}>
            <Glyph icon={Scale} size={14} />
          </span>
          <Text size="sm" fw={600} style={{ minWidth: 0 }}>
            {duel.question}
          </Text>
        </Group>
        <SimpleGrid cols={stacked ? 1 : { base: 1, sm: Math.min(3, shown.length) }} spacing="xs">
          {shown.map(({ c, i }) => (
            <Candidate
              key={c.label}
              candidate={c}
              fiche={c.tag ? index.byTag.get(c.tag) : undefined}
              winner={i === winnerIx}
              crowned={duel.decided === 'jev'}
              index={index}
              onOpen={onOpen}
            />
          ))}
        </SimpleGrid>
        {more.length > 0 && (
          <Disclosure title={`${more.length} more candidate${more.length === 1 ? '' : 's'}`}>
            <Stack gap={2}>
              {more.map(({ c }) => (
                <Text key={c.label} size="sm">
                  {c.title}
                  <Text span size="xs" c="dimmed">
                    {c.byAi ? ' (AI)' : ' (catalog)'}
                  </Text>
                </Text>
              ))}
            </Stack>
          </Disclosure>
        )}
        <Gauge duel={duel} />
      </Stack>
    </Paper>
  );
};
