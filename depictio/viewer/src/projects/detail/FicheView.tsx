import React from 'react';
import { Badge, Box, Code, Group, SimpleGrid, Stack, Text } from '@mantine/core';
import type { ComponentFiche, FicheStatus, TraceCheck } from 'depictio-react-core';

import { DecisionsTable } from './DecisionsPanel';

/** Mantine palette names, so the badges follow the theme (light and dark). */
export const FICHE_STATUS_COLORS: Record<FicheStatus, string> = {
  lead: 'teal',
  kept: 'blue',
  folded: 'orange',
  dropped: 'red',
  card: 'gray',
  table: 'gray',
  text: 'gray',
};

export const FICHE_STATUS_LABELS: Record<FicheStatus, string> = {
  lead: 'Lead',
  kept: 'Kept',
  folded: 'Folded',
  dropped: 'Dropped',
  card: 'Card',
  table: 'Table',
  text: 'Text',
};

export const FicheStatusBadge: React.FC<{ status?: FicheStatus }> = ({ status = 'kept' }) => (
  <Badge variant="light" size="sm" color={FICHE_STATUS_COLORS[status] ?? 'gray'}>
    {FICHE_STATUS_LABELS[status] ?? status}
  </Badge>
);

/** A step's check or a fiche's check (the latter has no subject). */
type CheckLike = Pick<TraceCheck, 'name' | 'passed'> & Partial<Pick<TraceCheck, 'detail' | 'subject'>>;

/** Passed checks in teal with a tick, failed ones in red with a cross. */
export const ChecksList: React.FC<{ checks?: CheckLike[] }> = ({ checks }) => {
  if (!checks || checks.length === 0) return null;
  return (
    <Stack gap={2} data-testid="checks-list">
      {checks.map((c, i) => {
        const subject = c.subject;
        return (
          <Group key={`${c.name}-${i}`} gap={6} wrap="nowrap" align="flex-start">
            <Text size="sm" c={c.passed ? 'teal' : 'red'} fw={700} aria-label={c.passed ? 'passed' : 'failed'}>
              {c.passed ? '✓' : '✗'}
            </Text>
            <Text size="sm" style={{ minWidth: 0, wordBreak: 'break-word' }}>
              {c.name}
              {subject ? ` (${subject})` : ''}
              {c.detail ? (
                <Text span size="xs" c="dimmed">
                  {' '}
                  {c.detail}
                </Text>
              ) : null}
            </Text>
          </Group>
        );
      })}
    </Stack>
  );
};

const Row: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
  <>
    <Text size="xs" c="dimmed" fw={600} pt={2}>
      {label}
    </Text>
    <Box style={{ minWidth: 0, wordBreak: 'break-word' }}>{children}</Box>
  </>
);

const Lines: React.FC<{ items: React.ReactNode[] }> = ({ items }) => (
  <Stack gap={2}>
    {items.map((item, i) => (
      <Text key={i} size="sm">
        {item}
      </Text>
    ))}
  </Stack>
);

interface FicheViewProps {
  fiche: ComponentFiche;
  /** Rendered under "Written by": the agent calls that wrote this tile. */
  writtenBy?: React.ReactNode;
  /** Narrow container (the Inspector): stack label above value. */
  compact?: boolean;
  /** The component drawn live: beside the fields on a wide screen, above them on a narrow one. */
  preview?: React.ReactNode;
  /** The component's description as the dashboard shows it (its info popover). */
  description?: string;
}

/**
 * A component's provenance sheet: where its data comes from (files, recipe,
 * collection, columns), the question of its tab and the reading it gives, why
 * it is on the dashboard, the marks it draws with their source, what was set
 * aside, and the checks it passed. Decisions, when the sheet carries any (the
 * run trace's copy does, the one on `ai_source` does not), come last.
 * Shared by the project's Construction tab and the Inspector's Fiche tab.
 */
export const FicheView: React.FC<FicheViewProps> = ({
  fiche: f,
  writtenBy,
  compact,
  preview,
  description,
}) => {
  const component = [f.component_type, f.kind].filter(Boolean).join(' · ');
  const decisions = f.decisions ?? [];
  return (
    <Stack gap="sm" data-testid="fiche-view">
      <Group gap="xs" wrap="wrap">
        <Text fw={600} size="md" style={{ wordBreak: 'break-word' }}>
          {f.title || f.tag}
        </Text>
        <FicheStatusBadge status={f.status} />
      </Group>
      <SimpleGrid cols={preview ? { base: 1, md: 2 } : 1} spacing="md">
        {preview && (
          <Box style={{ minWidth: 0 }} data-testid="fiche-preview">
            {preview}
          </Box>
        )}
        <Box
          style={{
            display: 'grid',
            gridTemplateColumns: compact ? '1fr' : 'max-content minmax(0, 1fr)',
            gap: compact ? '2px 0' : '6px 16px',
            alignContent: 'start',
            minWidth: 0,
          }}
        >
          <Row label="Tab">
            <Text size="sm">
              {f.tab}
              {f.section ? ` › ${f.section}` : ''}
            </Text>
          </Row>
          {f.question && (
            <Row label="Question">
              <Text size="sm">{f.question}</Text>
            </Row>
          )}
          {f.form && (
            <Row label="Reading">
              <Text size="sm">{f.form.replace(/_/g, ' ')}</Text>
            </Row>
          )}
          {description && (
            <Row label="Description">
              <Text size="sm" style={{ whiteSpace: 'pre-line' }}>
                {description}
              </Text>
            </Row>
          )}
          {f.interest && (
            <Row label="Why here">
              <Text size="sm">{f.interest}</Text>
            </Row>
          )}
          <Row label="Component">
            <Text size="sm">{component}</Text>
          </Row>
          {f.tool && (
            <Row label="Tool">
              <Text size="sm">{f.tool}</Text>
            </Row>
          )}
          {f.collection && (
            <Row label="Collection">
              <Text size="sm">
                {f.collection}
                {f.recipe ? (
                  <Text span size="xs" c="dimmed">
                    {' '}
                    (recipe {f.recipe})
                  </Text>
                ) : null}
              </Text>
            </Row>
          )}
          {(f.columns?.length ?? 0) > 0 && (
            <Row label="Columns">
              <Group gap={4}>
                {f.columns!.map((c) => (
                  <Code key={c}>{c}</Code>
                ))}
              </Group>
            </Row>
          )}
          {(f.files?.length ?? 0) > 0 && (
            <Row label="Files">
              <Lines items={f.files!.map((p) => <Code key={p}>{p}</Code>)} />
            </Row>
          )}
          {(f.marks?.length ?? 0) > 0 && (
            <Row label="Drawn">
              <Lines
                items={f.marks!.map((m, i) => (
                  <React.Fragment key={`${m.kind}-${i}`}>
                    {m.kind}: {m.value}{' '}
                    <Text span size="xs" c="dimmed">
                      (source: {m.source})
                    </Text>
                  </React.Fragment>
                ))}
              />
            </Row>
          )}
          {(f.alternatives?.length ?? 0) > 0 && (
            <Row label="Set aside">
              <Lines items={f.alternatives!} />
            </Row>
          )}
          {writtenBy && <Row label="Written by">{writtenBy}</Row>}
        </Box>
      </SimpleGrid>
      {(f.checks?.length ?? 0) > 0 && (
        <Stack gap={4}>
          <Text size="sm" fw={600}>
            Checks ({f.checks!.filter((c) => c.passed).length} of {f.checks!.length} passed)
          </Text>
          <ChecksList checks={f.checks} />
        </Stack>
      )}
      {decisions.length > 0 && (
        <Stack gap={4}>
          <Text size="sm" fw={600}>
            {decisions.length} decision{decisions.length === 1 ? '' : 's'}
          </Text>
          <DecisionsTable rows={decisions} />
        </Stack>
      )}
    </Stack>
  );
};

export default FicheView;
