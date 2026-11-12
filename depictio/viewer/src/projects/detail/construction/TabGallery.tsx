import React, { useMemo, useState } from 'react';
import { Button, Group, Stack, Text, Title } from '@mantine/core';
import { CircleQuestionMark, LayoutDashboard, PanelTop } from 'lucide-react';
import type { ComponentFiche } from 'depictio-react-core';

import { ComponentStrip, type ComponentRef } from './ComponentStrip';
import { cardId, CountPill, Disclosure, Glyph } from './shared';
import { RULE_ATTRIBUTION, type TraceIndex } from './traceModel';

const FICHE_ORDER: Record<string, number> = {
  lead: 0,
  kept: 1,
  folded: 2,
  card: 3,
  table: 4,
  text: 5,
  dropped: 6,
};

const byStatus = (a: ComponentFiche, b: ComponentFiche): number =>
  (FICHE_ORDER[a.status ?? 'kept'] ?? 9) - (FICHE_ORDER[b.status ?? 'kept'] ?? 9);

/** The tab's question: the lead's, else the first fiche that carries one (the fill refreshes them). */
function tabQuestion(fiches: ComponentFiche[]): string {
  const lead = fiches.find((f) => f.status === 'lead' && f.question);
  return (lead ?? fiches.find((f) => f.question))?.question ?? '';
}

/**
 * The dashboard as it came out, by tab: each tab headed by its question, then
 * its components drawn live at their dashboard size with who put them there.
 * What was set aside is folded under the tab. A click opens a component's sheet.
 */
export const TabGallery: React.FC<{ index: TraceIndex; onOpen: (tag: string) => void }> = ({
  index,
  onOpen,
}) => {
  const { fiches } = index;
  const tabs = useMemo(() => [...new Set(fiches.map((f) => f.tab))], [fiches]);
  const [picked, setPicked] = useState<string | null>(null);
  const tab =
    picked && tabs.includes(picked)
      ? picked
      : (tabs.find((t) => fiches.some((f) => f.tab === t && f.status === 'lead')) ??
        tabs[0] ??
        null);

  const { onDashboard, setAside, question } = useMemo(() => {
    const here = fiches.filter((f) => f.tab === tab);
    const refOf = (fiche: ComponentFiche): ComponentRef => ({
      fiche,
      attribution: index.attribution.get(fiche.tag) ?? RULE_ATTRIBUTION,
      diffs: [],
    });
    return {
      onDashboard: here
        .filter((f) => f.status !== 'dropped')
        .sort(byStatus)
        .map(refOf),
      setAside: here.filter((f) => f.status === 'dropped').map(refOf),
      question: tabQuestion(here),
    };
  }, [fiches, index.attribution, tab]);

  if (fiches.length === 0 || tab === null) return null;
  return (
    <Stack gap="sm" id={cardId.fiches} data-testid="construction-fiches" style={{ scrollMarginTop: 80 }}>
      <Group gap="sm" align="center">
        <span className="cn-chip" data-tone="paper" style={{ width: 32, height: 32 }}>
          <Glyph icon={LayoutDashboard} size={18} />
        </span>
        <Title order={5}>The dashboard, by tab</Title>
        <CountPill>{fiches.length}</CountPill>
      </Group>
      <Group gap={6}>
        {tabs.map((t) => (
          <Button
            key={t}
            size="compact-sm"
            radius="xl"
            variant={t === tab ? 'light' : 'default'}
            // The open tab is lit in the page's accent, not Mantine's primary.
            style={
              t === tab
                ? ({
                    '--button-bg': 'var(--cn-accent-soft)',
                    '--button-hover': 'var(--cn-accent-soft)',
                    '--button-color': 'var(--cn-accent-fg)',
                  } as React.CSSProperties)
                : undefined
            }
            onClick={() => setPicked(t)}
            aria-pressed={t === tab}
            leftSection={<Glyph icon={PanelTop} size={15} />}
            rightSection={
              <CountPill active={t === tab}>
                {fiches.filter((f) => f.tab === t).length}
              </CountPill>
            }
          >
            {t}
          </Button>
        ))}
      </Group>
      <Stack gap="md" key={tab} data-testid="tab-section">
        {question && (
          <Group gap="xs" wrap="nowrap" align="flex-start">
            <span className="cn-chip" data-tone="accent" data-size="sm" style={{ width: 30, height: 30 }}>
              <Glyph icon={CircleQuestionMark} size={17} />
            </span>
            <Stack gap={2} style={{ minWidth: 0 }}>
              <Text size="xs" c="dimmed" fw={700} tt="uppercase">
                Question of this tab
              </Text>
              <Text size="md" fw={500}>
                {question}
              </Text>
            </Stack>
          </Group>
        )}
        <ComponentStrip refs={onDashboard} onOpen={onOpen} limit={12} defaultOpen />
        {setAside.length > 0 && (
          <Disclosure title={`Set aside (${setAside.length})`}>
            <ComponentStrip refs={setAside} onOpen={onOpen} collapsible={false} />
          </Disclosure>
        )}
      </Stack>
    </Stack>
  );
};
