import React, { useEffect, useMemo } from 'react';
import { ActionIcon, Box, Button, Drawer, Group, Paper, Stack, Text } from '@mantine/core';
import { Check, Crown, Scale, X } from 'lucide-react';
import { DescriptionBody, Z_LAYERS, useBrandScopeAttributes } from 'depictio-react-core';

import { FicheStatusBadge } from '../FicheView';
import { useFicheLive, usePreviewStore } from './ComponentPreview';
import { Gauge } from './DuelCard';
import { FigureThumb } from './FigureTile';
import { JevPanel } from './JevPanel';
import { DeciderIcon, Glyph, OriginChip, useConstructionScope } from './shared';
import { duelOf, howItGotHere, provenanceOf } from './traceModel';
import type { Duel, TabStory, TraceIndex } from './traceModel';
import { revisionRows } from './tracePure';

/** What the drawer shows: one figure's story, or a tab's Jev arbitration. */
export type DrawerTarget = { kind: 'figure'; tag: string } | { kind: 'jev' };

const pct = (x: number): number => Math.round(x * 100);

const Heading: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <Text size="xs" c="dimmed" fw={700} tt="uppercase">
    {children}
  </Text>
);

/** The duel a figure stood in: who it was weighed against and how sure Jev was. */
const DuelSummary: React.FC<{ duel: Duel; tag: string }> = ({ duel, tag }) => {
  const rows = [...duel.candidates].sort((a, b) => (b.probability ?? 0) - (a.probability ?? 0));
  return (
    <Stack gap={6} data-testid="drawer-duel">
      <Text size="sm">{duel.question}</Text>
      <Stack gap={2}>
        {rows.map((c) => {
          const winner = duel.winnerLabel ? c.label === duel.winnerLabel : c.tag === duel.winnerTag;
          return (
            <Group key={c.label} gap={6} wrap="nowrap" align="center">
              <Glyph
                icon={winner ? (duel.decided === 'jev' ? Crown : Check) : Scale}
                size={13}
                className={winner ? 'cn-accent-icon' : 'cn-muted-icon'}
              />
              <Text
                size="xs"
                fw={c.tag === tag ? 700 : 400}
                style={{ flex: 1, minWidth: 0, wordBreak: 'break-word' }}
              >
                {c.title}
                <Text span size="xs" c="dimmed">
                  {c.byAi ? ' (AI)' : ' (catalog)'}
                </Text>
              </Text>
              {c.probability != null && (
                <Text size="xs" c="dimmed">
                  {pct(c.probability)}%
                </Text>
              )}
            </Group>
          );
        })}
      </Stack>
      <Gauge duel={duel} />
    </Stack>
  );
};

/** One figure: where it came from, who put it there and why, what changed, Jev's part, what it answers. */
const FigureStory: React.FC<{
  index: TraceIndex;
  tag: string;
  onOpenDetail: (tag: string) => void;
}> = ({ index, tag, onOpenDetail }) => {
  const fiche = index.byTag.get(tag);
  const store = usePreviewStore();
  const live = useFicheLive(store, fiche);
  const prov = useMemo(() => provenanceOf(index, tag), [index, tag]);
  const duel = useMemo(() => duelOf(index, tag), [index, tag]);
  const rows = useMemo(() => revisionRows(prov.revisions), [prov.revisions]);
  const how = useMemo(() => howItGotHere(index, tag), [index, tag]);
  if (!fiche) return null;
  const description =
    typeof live?.metadata.description === 'string' ? live.metadata.description : undefined;
  return (
    <Stack gap="md" data-testid="drawer-figure" data-tag={tag}>
      <Stack gap={6}>
        <Text fw={700} size="md" style={{ wordBreak: 'break-word' }} data-testid="drawer-title">
          {fiche.title || tag}
        </Text>
        <Group gap={6} wrap="wrap" align="center">
          <OriginChip origin={prov.origin} />
          <FicheStatusBadge status={fiche.status} />
        </Group>
        <Group gap={6} wrap="nowrap" align="center" data-testid="drawer-decider">
          <DeciderIcon attribution={prov.decider} />
          <Text size="xs" c="dimmed">
            {prov.decider.label}
          </Text>
        </Group>
      </Stack>

      <FigureThumb fiche={fiche} />

      <Stack gap={2}>
        <Heading>How it got here</Heading>
        <Text size="sm">{how}</Text>
        {prov.revisionReason && rows.length > 0 && !how.includes(prov.revisionReason) && (
          <Text size="xs" c="dimmed">
            {prov.revisionReason}
          </Text>
        )}
      </Stack>

      {rows.length > 0 && (
        <Stack gap={4} data-testid="drawer-revisions">
          <Heading>Before and after</Heading>
          <Box
            style={{
              display: 'grid',
              gridTemplateColumns: 'max-content minmax(0, 1fr)',
              gap: '2px 10px',
            }}
          >
            {rows.map((r) => (
              <React.Fragment key={r.field}>
                <Text size="xs" c="dimmed" fw={600}>
                  {r.field}
                </Text>
                <Text size="xs" style={{ wordBreak: 'break-word' }}>
                  <Text span size="xs" c="dimmed" td="line-through">
                    {r.before}
                  </Text>
                  {' → '}
                  {r.after}
                </Text>
              </React.Fragment>
            ))}
          </Box>
        </Stack>
      )}

      {(duel || prov.judged) && (
        <Stack gap={4} data-testid="drawer-jev">
          <Heading>Jev</Heading>
          {duel && <DuelSummary duel={duel} tag={tag} />}
          {prov.judged && (
            <Text size="sm" data-testid="drawer-judged">
              Judged {prov.judged.answer === 'keep' ? 'useful' : 'not useful enough'}
              {prov.judged.confidence != null ? ` (${pct(prov.judged.confidence)}%)` : ''} to answer the
              tab's question.
            </Text>
          )}
        </Stack>
      )}

      {fiche.question && (
        <Stack gap={2}>
          <Heading>Question</Heading>
          <Text size="sm">{fiche.question}</Text>
        </Stack>
      )}

      {description && (
        <Stack gap={2}>
          <Heading>Description</Heading>
          <DescriptionBody text={description} />
        </Stack>
      )}

      <Button variant="light" size="xs" onClick={() => onOpenDetail(tag)} data-testid="open-full-detail">
        Open full detail
      </Button>
    </Stack>
  );
};

interface BodyProps {
  target: DrawerTarget;
  story: TabStory;
  index: TraceIndex;
  onSelect: (tag: string) => void;
  onOpenDetail: (tag: string) => void;
  onClose: () => void;
}

/** The drawer's content with its title row and close button. */
const DrawerContent: React.FC<BodyProps> = ({
  target,
  story,
  index,
  onSelect,
  onOpenDetail,
  onClose,
}) => (
  <Stack gap="md">
    <Group justify="space-between" wrap="nowrap" align="center">
      <Text size="xs" c="dimmed" fw={700} tt="uppercase">
        {target.kind === 'jev' ? `Jev arbitration in ${story.tab}` : 'Figure story'}
      </Text>
      <ActionIcon
        variant="subtle"
        color="gray"
        size="sm"
        onClick={onClose}
        aria-label="Close the side panel"
        data-testid="drawer-close"
      >
        <Glyph icon={X} size={16} />
      </ActionIcon>
    </Group>
    {target.kind === 'jev' ? (
      <JevPanel story={story} index={index} onSelect={onSelect} />
    ) : (
      <FigureStory index={index} tag={target.tag} onOpenDetail={onOpenDetail} />
    )}
  </Stack>
);

interface DrawerProps extends BodyProps {
  /** Docked beside the mirror (wide), else a Mantine Drawer over the page. */
  docked: boolean;
  /** Something above the page has the keyboard (the full-detail modal): Escape is not ours. */
  suspended: boolean;
}

/**
 * The side panel: docked in the page on a wide screen, a Mantine Drawer on a
 * narrow one. Escape closes it (unless the full-detail modal is up).
 */
export const FigureDrawer: React.FC<DrawerProps & { open: boolean }> = ({
  open,
  docked,
  suspended,
  ...body
}) => {
  const brandScope = useBrandScopeAttributes();
  const scope = useConstructionScope();
  const { onClose } = body;
  useEffect(() => {
    if (!open || !docked || suspended) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, docked, suspended, onClose]);

  if (docked) {
    return open ? (
      <Paper radius="md" className="cn-card cn-drawer" data-testid="figure-drawer" role="complementary">
        <DrawerContent {...body} />
      </Paper>
    ) : null;
  }
  return (
    <Drawer
      opened={open && !suspended}
      onClose={onClose}
      position="right"
      size="min(420px, 100vw)"
      withCloseButton={false}
      zIndex={Z_LAYERS.overlay}
      className={[brandScope?.className, scope.className].filter(Boolean).join(' ')}
      style={scope.style}
      data-mantine-color-scheme={brandScope?.['data-mantine-color-scheme']}
      data-testid="figure-drawer"
    >
      <DrawerContent {...body} />
    </Drawer>
  );
};
