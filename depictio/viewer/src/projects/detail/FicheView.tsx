import React, { useState } from 'react';
import { Anchor, Badge, Box, Button, Code, Group, SimpleGrid, Stack, Text } from '@mantine/core';
import { CircleQuestionMark, Database, EyeOff, Gavel, Ruler, ShieldCheck } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { DescriptionBody } from 'depictio-react-core';
import type { ComponentFiche, FicheStatus, TraceCheck } from 'depictio-react-core';

import { DecisionsTable } from './DecisionsPanel';
import { Glyph } from './construction/shared';
import { modelLabel } from './construction/tracePure';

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

/** A titled group of fields: a small dimmed header with a light icon, then its rows. */
const Section: React.FC<{
  icon: LucideIcon;
  title: string;
  compact?: boolean;
  /** Rows of label / value pairs (`Row`); false puts `children` as they are. */
  rows?: boolean;
  children: React.ReactNode;
}> = ({ icon, title, compact, rows = true, children }) => (
  <Stack gap={6} data-testid="fiche-section" data-section={title}>
    <Group gap={6} wrap="nowrap" align="center">
      <Glyph icon={icon} size={15} className="cn-muted-icon" />
      <Text size="xs" c="dimmed" fw={700} tt="uppercase" style={{ letterSpacing: '0.04em' }}>
        {title}
      </Text>
    </Group>
    {rows ? (
      <Box
        style={{
          display: 'grid',
          gridTemplateColumns: compact ? '1fr' : 'max-content minmax(0, 1fr)',
          gap: compact ? '2px 0' : '6px 16px',
          alignContent: 'start',
          minWidth: 0,
        }}
      >
        {children}
      </Box>
    ) : (
      children
    )}
  </Stack>
);

/** Files beyond this many are folded behind "Show N more". */
const FILES_SHOWN = 3;

const FileList: React.FC<{ files: string[] }> = ({ files }) => {
  const [all, setAll] = useState(false);
  const shown = all ? files : files.slice(0, FILES_SHOWN);
  const rest = files.length - FILES_SHOWN;
  return (
    <Stack gap={2}>
      <Lines items={shown.map((p) => <Code key={p}>{p}</Code>)} />
      {rest > 0 && (
        <Button
          variant="subtle"
          size="compact-xs"
          onClick={() => setAll((a) => !a)}
          style={{ alignSelf: 'flex-start' }}
        >
          {all ? 'Show fewer' : `Show ${rest} more`}
        </Button>
      )}
    </Stack>
  );
};

const LINK_PATTERN = /(https?:\/\/[^\s)]+|\b10\.\d{4,9}\/[^\s)]+)/g;

/** A mark's source with any URL or DOI in it turned into a link. */
export function linkifySource(source: string): React.ReactNode[] {
  return source.split(LINK_PATTERN).map((part, i) => {
    if (i % 2 === 0) return part;
    const trailing = /[.,;:]+$/.exec(part)?.[0] ?? '';
    const target = trailing ? part.slice(0, -trailing.length) : part;
    const href = /^https?:/i.test(target) ? target : `https://doi.org/${target}`;
    return (
      <React.Fragment key={i}>
        <Anchor href={href} target="_blank" rel="noopener noreferrer" size="xs">
          {target}
        </Anchor>
        {trailing}
      </React.Fragment>
    );
  });
}

/** `FicheDecision` in decisions.ts, which the package entry does not re-export. */
type FicheDecision = NonNullable<ComponentFiche['decided']>;

const ENGINE_NAMES: Record<FicheDecision['by'], string> = {
  rule: 'The composer\'s rules',
  llm: 'The language model',
  jev: 'Jev',
  default: 'The default',
  user: 'A person',
};

/** What a fiche's `what` reads as after the deciding party. */
const WHAT_VERBS: Record<string, string> = {
  revised: 'revised it',
  judged: "judged that it helps answer the tab's question",
};

/** "Jev 1.13 chose among 5 options, 81% sure (floor 70%)", as the sheet says who decided. */
function decidedSentence(d: FicheDecision): string {
  const who =
    d.by === 'rule' || d.by === 'default' || d.by === 'user'
      ? ENGINE_NAMES[d.by]
      : modelLabel(d.model) || ENGINE_NAMES[d.by];
  const verb = (d.what && WHAT_VERBS[d.what]) || d.what || 'decided';
  const parts = [`${who} ${verb}`];
  if (d.options != null && d.options > 1) parts.push(`among ${d.options} options`);
  if (d.confidence != null) {
    const floor = d.floor != null ? ` (floor ${Math.round(d.floor * 100)}%)` : '';
    parts.push(`${Math.round(d.confidence * 100)}% sure${floor}`);
  }
  return parts.join(', ');
}

interface FicheViewProps {
  fiche: ComponentFiche;
  /** Rendered under "Written by": the agent calls that wrote this tile. */
  writtenBy?: React.ReactNode;
  /** Narrow container (the Inspector): stack label above value, one column. */
  compact?: boolean;
  /** The component drawn live: beside the fields on a wide screen, above them on a narrow one. */
  preview?: React.ReactNode;
  /** The component's description as the dashboard shows it (its info popover). */
  description?: string;
}

/**
 * A component's provenance sheet, in sections: its question and reading, its
 * data (tool, collection, columns, files), the marks it draws and where they
 * come from, the checks it passed, what was set aside instead and who decided.
 * Decisions, when the sheet carries any (the run trace's copy does, the one on
 * `ai_source` does not), come last.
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
  const hasData = !!(f.tool || f.collection || f.columns?.length || f.files?.length);
  const checks = f.checks ?? [];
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
        <Stack gap="md" style={{ minWidth: 0 }}>
          <Section icon={CircleQuestionMark} title="Question and reading" compact={compact}>
            <Row label="Tab">
              <Text size="sm">
                {f.tab}
                {f.section ? ` › ${f.section}` : ''}
              </Text>
            </Row>
            <Row label="Component">
              <Text size="sm">{component}</Text>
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
                <DescriptionBody text={description} />
              </Row>
            )}
            {f.interest && (
              <Row label="Why here">
                <Text size="sm">{f.interest}</Text>
              </Row>
            )}
          </Section>

          {hasData && (
            <Section icon={Database} title="Data" compact={compact}>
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
                  <FileList files={f.files!} />
                </Row>
              )}
            </Section>
          )}

          {(f.marks?.length ?? 0) > 0 && (
            <Section icon={Ruler} title="Marks and interpretation" compact={compact} rows={false}>
              <Lines
                items={f.marks!.map((m, i) => (
                  <React.Fragment key={`${m.kind}-${i}`}>
                    {m.kind}: {m.value}{' '}
                    <Text span size="xs" c="dimmed">
                      (source: {linkifySource(m.source)})
                    </Text>
                  </React.Fragment>
                ))}
              />
            </Section>
          )}

          {checks.length > 0 && (
            <Section icon={ShieldCheck} title="Checks" compact={compact} rows={false}>
              <Text size="sm" fw={600}>
                {checks.filter((c) => c.passed).length} of {checks.length} passed
              </Text>
              <ChecksList checks={checks} />
            </Section>
          )}

          {(f.alternatives?.length ?? 0) > 0 && (
            <Section icon={EyeOff} title="Set aside instead" compact={compact} rows={false}>
              <Lines items={f.alternatives!} />
            </Section>
          )}

          {(f.decided || writtenBy) && (
            <Section icon={Gavel} title="Decided by" compact={compact}>
              {f.decided && (
                <Row label="Decision">
                  <Text size="sm">{decidedSentence(f.decided)}</Text>
                </Row>
              )}
              {f.decided?.reason && (
                <Row label="Reason">
                  <Text size="sm">{f.decided.reason}</Text>
                </Row>
              )}
              {writtenBy && <Row label="Written by">{writtenBy}</Row>}
            </Section>
          )}
        </Stack>
      </SimpleGrid>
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
