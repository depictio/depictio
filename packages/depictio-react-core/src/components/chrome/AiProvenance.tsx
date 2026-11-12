import React from 'react';
import { ActionIcon, Anchor, Code, Group, Popover, ScrollArea, Stack, Text, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';

import { AI_ACTION_STYLE } from './actionStyles';
import {
  aiTone,
  checksSummary,
  decidedByLabel,
  sourceHref,
  type AiSourceLike,
} from './aiProvenanceModel';

const STYLE = AI_ACTION_STYLE;
const MAX_COLUMNS = 4;

const Row: React.FC<{ icon: React.ReactNode; label: string; children: React.ReactNode }> = ({
  icon,
  label,
  children,
}) => (
  <Group gap={8} wrap="nowrap" align="flex-start">
    <Text c="dimmed" component="span" style={{ display: 'flex', paddingTop: 2 }}>
      {icon}
    </Text>
    <Stack gap={0} style={{ minWidth: 0, flex: 1 }}>
      <Text size="xs" c="dimmed">
        {label}
      </Text>
      <div style={{ fontSize: 'var(--mantine-font-size-sm)', overflowWrap: 'anywhere' }}>
        {children}
      </div>
    </Stack>
  </Group>
);

const ICON = { width: 14, height: 14 } as const;

/**
 * The tile's AI badge, as a button: click for the same provenance the project's
 * Construction view gives (who decided it, the question, why it is here, its
 * data, the marks it draws, its checks, the prompt).
 *
 * Two tones. Filled cyan when an agent wrote or chose the tile or a prompt made
 * it; subtle grey when the composer's rules placed it. The badge stays on every
 * tile, the tone says whether an agent was involved. Icon ids are literals on
 * purpose: the icon-subset scanner reads string literals, not imports.
 */
const AiProvenance: React.FC<{ source: AiSourceLike; label: string }> = ({ source, label }) => {
  const agent = aiTone(source) === 'agent';
  const fiche = source.fiche;
  const prompt = typeof source.prompt === 'string' ? source.prompt.trim() : '';
  const checks = checksSummary(fiche?.checks);
  const columns = fiche?.columns ?? [];
  const dataLine = [fiche?.tool, fiche?.collection].filter(Boolean).join(' · ');
  const marks = fiche?.marks ?? [];

  return (
    <Popover position="bottom-end" withArrow shadow="md" width={340}>
      <Popover.Target>
        <Tooltip
          label={label}
          withArrow
          multiline
          w={260}
          openDelay={200}
          position="bottom-end"
          events={{ hover: true, focus: true, touch: true }}
        >
          <ActionIcon
            variant={agent ? 'light' : 'subtle'}
            color={agent ? STYLE.color : 'gray'}
            size="sm"
            aria-label={label}
          >
            {agent ? (
              <Icon icon="material-symbols:auto-awesome" width={16} height={16} />
            ) : (
              <Icon icon="material-symbols:auto-awesome-outline" width={16} height={16} />
            )}
          </ActionIcon>
        </Tooltip>
      </Popover.Target>
      <Popover.Dropdown p="sm">
        <ScrollArea.Autosize mah={460} type="auto">
          <Stack gap="xs">
            <Row icon={<Icon icon="tabler:gavel" {...ICON} />} label="Decided by">
              {decidedByLabel(fiche?.decided)}
              {fiche?.decided?.reason ? (
                <Text size="xs" c="dimmed">
                  {fiche.decided.reason}
                </Text>
              ) : null}
            </Row>
            {fiche?.question ? (
              <Row icon={<Icon icon="tabler:help-circle" {...ICON} />} label="Question">
                {fiche.question}
              </Row>
            ) : null}
            {fiche?.interest ? (
              <Row icon={<Icon icon="tabler:bulb" {...ICON} />} label="Why here">
                {fiche.interest}
              </Row>
            ) : null}
            {dataLine || columns.length > 0 ? (
              <Row icon={<Icon icon="tabler:database" {...ICON} />} label="Data">
                {dataLine}
                {columns.length > 0 ? (
                  <Group gap={4} mt={dataLine ? 2 : 0}>
                    {columns.slice(0, MAX_COLUMNS).map((c) => (
                      <Code key={c}>{c}</Code>
                    ))}
                    {columns.length > MAX_COLUMNS ? (
                      <Text size="xs" c="dimmed">
                        +{columns.length - MAX_COLUMNS}
                      </Text>
                    ) : null}
                  </Group>
                ) : null}
              </Row>
            ) : null}
            {fiche ? (
              <Row icon={<Icon icon="tabler:ruler-2" {...ICON} />} label="Marks">
                {marks.length === 0 ? (
                  'No reference line drawn'
                ) : (
                  <Stack gap={2}>
                    {marks.map((m, i) => {
                      const href = sourceHref(m.source);
                      return (
                        <span key={`${m.kind}-${i}`}>
                          {m.kind}: {m.value}. Source:{' '}
                          {href ? (
                            <Anchor href={href} target="_blank" rel="noreferrer noopener" size="sm">
                              {m.source}
                            </Anchor>
                          ) : m.source === 'data' ? (
                            "the run's own data"
                          ) : (
                            m.source
                          )}
                        </span>
                      );
                    })}
                  </Stack>
                )}
              </Row>
            ) : null}
            {checks ? (
              <Row icon={<Icon icon="tabler:checklist" {...ICON} />} label="Checks">
                {checks.line}
                {checks.failed.map((c) => (
                  <Text key={c.name} size="xs" c="red">
                    {c.name}
                    {c.detail ? `: ${c.detail}` : ''}
                  </Text>
                ))}
              </Row>
            ) : null}
            {prompt ? (
              <Row icon={<Icon icon="tabler:message-2" {...ICON} />} label="Prompt">
                {`“${prompt}”`}
              </Row>
            ) : null}
          </Stack>
        </ScrollArea.Autosize>
      </Popover.Dropdown>
    </Popover>
  );
};

export default AiProvenance;
