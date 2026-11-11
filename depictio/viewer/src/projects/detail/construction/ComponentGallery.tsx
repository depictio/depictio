import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Anchor,
  Box,
  Button,
  Card,
  CloseButton,
  Group,
  SimpleGrid,
  Stack,
  Text,
  Title,
} from '@mantine/core';
import type { AgentCall, ComponentFiche, StepRecord } from 'depictio-react-core';

import { FicheStatusBadge, FicheView } from '../FicheView';
import {
  ComponentPreview,
  liveFor,
  PreviewStoreProvider,
  useStoreFor,
  useTabComponents,
} from './ComponentPreview';
import { cardId, CountPill, type TraceContext } from './shared';

const FICHE_ORDER: Record<string, number> = {
  lead: 0,
  kept: 1,
  folded: 2,
  card: 3,
  table: 4,
  text: 5,
  dropped: 6,
};

interface Writer {
  step: number;
  call: number;
  call_: AgentCall;
}

interface GalleryProps {
  projectId?: string;
  fiches: ComponentFiche[];
  steps: StepRecord[];
  /** A request to open one fiche; `n` makes asking twice for the same one a new request. */
  focus: { tag: string; n: number } | null;
  ctx: TraceContext;
}

/**
 * The components, by tab: a tile per fiche with the real component drawn live
 * (lazily, once the tile nears the viewport), and, for the one picked, its
 * fiche next to a large live preview.
 */
export const ComponentGallery: React.FC<GalleryProps> = ({
  projectId,
  fiches,
  steps,
  focus,
  ctx,
}) => {
  const store = useStoreFor(projectId);
  const tabs = useMemo(() => [...new Set(fiches.map((f) => f.tab))], [fiches]);
  const counts = useMemo(() => {
    const m = new Map<string, number>();
    fiches.forEach((f) => m.set(f.tab, (m.get(f.tab) ?? 0) + 1));
    return m;
  }, [fiches]);
  const [tab, setTab] = useState<string | null>(
    () =>
      tabs.find((t) => fiches.some((f) => f.tab === t && f.status === 'lead')) ?? tabs[0] ?? null,
  );
  const [picked, setPicked] = useState<string | null>(null);
  const detailRef = useRef<HTMLDivElement | null>(null);
  const live = useTabComponents(store, tab);

  // A link from a step or a call asks for one fiche: switch to its tab and open it.
  useEffect(() => {
    if (!focus) return;
    const f = fiches.find((x) => x.tag === focus.tag);
    if (!f) return;
    setTab(f.tab);
    setPicked(f.tag);
  }, [focus, fiches]);

  // Scroll to the detail once it is mounted.
  useEffect(() => {
    if (!picked) return;
    const t = window.setTimeout(
      () => detailRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' }),
      60,
    );
    return () => window.clearTimeout(t);
  }, [picked, focus?.n]);

  const rows = useMemo(
    () =>
      fiches
        .filter((f) => f.tab === tab)
        .sort(
          (a, b) => (FICHE_ORDER[a.status ?? 'kept'] ?? 9) - (FICHE_ORDER[b.status ?? 'kept'] ?? 9),
        ),
    [fiches, tab],
  );
  const current = fiches.find((f) => f.tag === picked) ?? null;
  const currentLive = useTabComponents(store, current?.tab ?? null);

  const writers = useMemo<Writer[]>(() => {
    if (!current) return [];
    const out: Writer[] = [];
    steps.forEach((s, i) =>
      (s.calls ?? []).forEach((c, j) => {
        if ((c.filled ?? []).some((id) => ctx.resolveFiche(id) === current.tag))
          out.push({ step: i, call: j, call_: c });
      }),
    );
    return out;
  }, [current, steps, ctx]);

  if (fiches.length === 0) return null;
  return (
    <PreviewStoreProvider value={store}>
      <Stack gap="sm" id={cardId.fiches} data-testid="construction-fiches" style={{ scrollMarginTop: 80 }}>
        <Group gap="xs">
          <Title order={5}>The components</Title>
          <CountPill>{fiches.length}</CountPill>
        </Group>
        <Text size="sm" c="dimmed">
          Every tile the run placed or set aside, drawn as it renders on the dashboard. Click one
          for its fiche.
        </Text>
        <Group gap={6}>
          {tabs.map((t) => (
            <Button
              key={t}
              size="compact-sm"
              radius="xl"
              variant={t === tab ? 'light' : 'default'}
              onClick={() => setTab(t)}
              rightSection={<CountPill active={t === tab}>{counts.get(t) ?? 0}</CountPill>}
            >
              {t}
            </Button>
          ))}
        </Group>
        <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="sm">
          {rows.map((f) => {
            const selected = f.tag === picked;
            return (
              <Box
                key={f.tag}
                role="button"
                tabIndex={0}
                aria-pressed={selected}
                data-testid="fiche-card"
                onClick={() => setPicked(f.tag)}
                onKeyDown={(e: React.KeyboardEvent) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    setPicked(f.tag);
                  }
                }}
                style={{
                  cursor: 'pointer',
                  minWidth: 0,
                  overflow: 'hidden',
                  background: 'var(--mantine-color-body)',
                  borderRadius: 'var(--mantine-radius-md)',
                  border: `${selected ? 2 : 1}px solid ${
                    selected ? 'var(--mantine-color-blue-6)' : 'var(--mantine-color-default-border)'
                  }`,
                  opacity: f.status === 'dropped' ? 0.9 : 1,
                }}
              >
                <ComponentPreview
                  fiche={f}
                  live={tab === f.tab ? (live ? liveFor(live, f) : undefined) : undefined}
                  store={store}
                  mode="tile"
                />
                <Stack
                  gap={2}
                  p="xs"
                  style={{ borderTop: '1px solid var(--mantine-color-default-border)' }}
                >
                  <Group gap={6} wrap="nowrap">
                    <FicheStatusBadge status={f.status} />
                    {f.section && (
                      <Text size="xs" c="dimmed" truncate>
                        {f.section}
                      </Text>
                    )}
                  </Group>
                  <Text size="sm" fw={600} lineClamp={2} style={{ wordBreak: 'break-word' }}>
                    {f.title || f.tag}
                  </Text>
                  <Text size="xs" c="dimmed" truncate>
                    {[f.component_type, f.kind, f.tool].filter(Boolean).join(' · ')}
                  </Text>
                </Stack>
              </Box>
            );
          })}
        </SimpleGrid>
        <div ref={detailRef} style={{ scrollMarginTop: 80 }}>
          {current && (
            <Card withBorder radius="md" padding="md" data-testid="fiche-detail">
              <Group justify="flex-end" mb={-8}>
                <CloseButton aria-label="Close the fiche" onClick={() => setPicked(null)} />
              </Group>
              <FicheView
                fiche={current}
                preview={
                  <ComponentPreview
                    fiche={current}
                    live={currentLive ? liveFor(currentLive, current) : undefined}
                    store={store}
                    mode="large"
                  />
                }
                writtenBy={
                  writers.length > 0 ? (
                    <Stack gap={2}>
                      {writers.map((w) => (
                        <Anchor
                          key={`${w.step}:${w.call}`}
                          component="button"
                          type="button"
                          size="sm"
                          ta="left"
                          onClick={() => ctx.onCall(w.step, w.call)}
                        >
                          {w.step + 1}.{w.call + 1} {w.call_.agent} · {w.call_.role}
                        </Anchor>
                      ))}
                    </Stack>
                  ) : undefined
                }
              />
            </Card>
          )}
        </div>
      </Stack>
    </PreviewStoreProvider>
  );
};
