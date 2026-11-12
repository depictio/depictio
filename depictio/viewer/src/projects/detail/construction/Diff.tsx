import React from 'react';
import { SimpleGrid, Stack, Text } from '@mantine/core';
import type { TraceArtefact } from 'depictio-react-core';

import { asText, cssColor, Disclosure, Mono, useStripOpen } from './shared';

/** A slot's value before and after the AI: the skeleton's default against what it wrote. */
export const DiffRow: React.FC<{ artefact: TraceArtefact; showSubject?: boolean }> = ({
  artefact: a,
  showSubject = true,
}) => (
  <Stack gap={4}>
    {showSubject && (
      <Text size="sm" fw={600} ff="monospace" style={{ wordBreak: 'break-word' }}>
        {a.subject}
      </Text>
    )}
    <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="xs">
      <Stack gap={2} style={{ minWidth: 0 }}>
        <Text size="xs" c="dimmed">
          Before (skeleton default)
        </Text>
        <Mono maxHeight={200} accent={cssColor('red')}>
          {asText(a.before)}
        </Mono>
      </Stack>
      <Stack gap={2} style={{ minWidth: 0 }}>
        <Text size="xs" c="dimmed">
          After (AI value)
        </Text>
        <Mono maxHeight={200} accent={cssColor('green')}>
          {asText(a.after)}
        </Mono>
      </Stack>
    </SimpleGrid>
  </Stack>
);

/** The last segment of a slot id: "tab.qc.subtitle" -> "subtitle". */
const fieldOf = (subject: string): string => subject.split('.').pop() ?? subject;

/**
 * A tab's own text (subtitle, intro) as a call wrote it, each field before and
 * after. Folded like the component strips, and opened with them by "Expand all".
 */
export const TabTextBlock: React.FC<{ tab: string; diffs: TraceArtefact[] }> = ({ tab, diffs }) => {
  const [open, setOpen] = useStripOpen(false);
  const title = (
    <>
      Tab {tab}
      <Text span size="xs" c="dimmed" fw={400}>
        {diffs.length > 0 ? ` · its own texts (${diffs.length})` : ' · texts written'}
      </Text>
    </>
  );
  if (diffs.length === 0) {
    return (
      <Text size="sm" fw={600} data-testid="tab-text-block">
        {title}
      </Text>
    );
  }
  return (
    <Stack gap={6} data-testid="tab-text-block">
      <Disclosure title={title} open={open} onOpenChange={setOpen}>
        <Stack gap={6}>
          {diffs.map((a, i) => (
            <Stack gap={2} key={`${a.subject}-${i}`}>
              <Text size="xs" c="dimmed" fw={600} tt="capitalize">
                {fieldOf(a.subject).replace(/_/g, ' ')}
              </Text>
              <DiffRow artefact={a} showSubject={false} />
            </Stack>
          ))}
        </Stack>
      </Disclosure>
    </Stack>
  );
};
