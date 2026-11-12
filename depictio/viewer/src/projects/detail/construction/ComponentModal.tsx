import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Box, Group, Modal, Paper, SimpleGrid, Skeleton, Stack, Text } from '@mantine/core';
import { useElementSize, useMediaQuery } from '@mantine/hooks';
import { useBrandScopeAttributes, Z_LAYERS } from 'depictio-react-core';
import type { AgentCall, StepRecord } from 'depictio-react-core';

import { FicheStatusBadge, FicheView } from '../FicheView';
import { CallBlock } from './CallBlock';
import {
  ComponentPreview,
  largeHeight,
  previewSize,
  useFicheBefore,
  useFicheLive,
  usePreviewStore,
} from './ComponentPreview';
import { DiffRow } from './Diff';
import {
  DeciderIcon,
  Disclosure,
  OriginChip,
  modelLabel,
  shortRole,
  stepLabel,
  stepTitle,
  useConstructionScope,
} from './shared';
import {
  componentDiffs,
  howItGotHere,
  producersOf,
  provenanceOf,
  type TraceIndex,
} from './traceModel';
import { revisionLine } from './tracePure';

const NARROW_QUERY = '(max-width: 40em)';
/** A card or a filter stays card-sized: stretching a KPI across the modal says nothing. */
const NARROW_TYPES = new Set(['card', 'interactive']);
const MIN_PREVIEW_HEIGHT = 280;

/** A call's title in plain words: "Texts · Quality control · Sonnet 5.5". */
const callTitle = (step: StepRecord, call: AgentCall): string =>
  [
    stepLabel(step),
    shortRole(call.role).replace(/^.*? of /, '').replace(/^texts: /, ''),
    modelLabel(call.model),
  ]
    .filter(Boolean)
    .join(' · ');

const Heading: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <Text size="xs" c="dimmed" fw={700} tt="uppercase">
    {children}
  </Text>
);

/** The component large, its fiche, what the AI changed and the calls that made it. */
const Body: React.FC<{ index: TraceIndex; tag: string }> = ({ index, tag }) => {
  const fiche = index.byTag.get(tag);
  const store = usePreviewStore();
  const live = useFicheLive(store, fiche);
  const { ref, width } = useElementSize<HTMLDivElement>();
  const producers = useMemo(() => producersOf(index, tag), [index, tag]);
  const prov = useMemo(() => provenanceOf(index, tag), [index, tag]);
  const revisions = prov.revisions;
  const before = useFicheBefore(store, revisions.length > 0 ? fiche : undefined);
  const diffs = useMemo(
    () =>
      index.steps.flatMap((s, i) =>
        componentDiffs(tag, s, index.tagOfStep[i]).map((a) => ({ step: i, artefact: a })),
      ),
    [index, tag],
  );
  if (!fiche) return null;

  const size = previewSize(fiche.component_type, live?.layout, width);
  const previewWidth = NARROW_TYPES.has(fiche.component_type)
    ? Math.min(width, 480)
    : width;
  const previewHeight = live?.layout
    ? Math.max(size.height, MIN_PREVIEW_HEIGHT)
    : largeHeight(fiche.component_type);

  // A revised tile: the catalog's original beside the AI's version, each at full size.
  const compare = revisions.length > 0 && before ? before : null;
  const twoUp = compare !== null && width >= 900;
  const columnWidth = twoUp ? (width - 16) / 2 : width;
  const columnHeight = live?.layout
    ? Math.max(previewSize(fiche.component_type, live.layout, columnWidth).height, MIN_PREVIEW_HEIGHT)
    : largeHeight(fiche.component_type);

  return (
    <Stack gap="lg" data-testid="component-modal-body">
      <Box ref={ref as React.RefObject<HTMLDivElement>} style={{ minWidth: 0 }}>
        {width > 0 && compare && (
          <Stack gap="xs" data-testid="modal-before-after">
            {prov.revisionReason && (
              <Text size="sm">
                <Text span inherit fw={600}>
                  What motivated the revision:
                </Text>{' '}
                {prov.revisionReason}
              </Text>
            )}
            <SimpleGrid cols={twoUp ? 2 : 1} spacing={16}>
              {[
                { key: 'before', label: 'Before: as the catalog placed it', def: compare, origin: 'catalog' },
                { key: 'after', label: 'After: revised by the AI', def: live, origin: 'revised' },
              ].map((side) => (
                <Stack gap={4} key={side.key}>
                  <Text size="xs" c="dimmed" fw={700} tt="uppercase">
                    {side.label}
                  </Text>
                  <Box className="cn-frame" data-origin={side.origin} p={4}>
                    <ComponentPreview
                      fiche={fiche}
                      live={side.def}
                      store={store}
                      mode="large"
                      height={columnHeight}
                    />
                  </Box>
                </Stack>
              ))}
            </SimpleGrid>
          </Stack>
        )}
        {width > 0 && !compare && (
          <Box style={{ width: previewWidth, maxWidth: '100%' }}>
            <ComponentPreview
              fiche={fiche}
              live={live}
              store={store}
              mode="large"
              height={previewHeight}
            />
          </Box>
        )}
      </Box>

      <Paper radius="md" p="sm" className="cn-card" data-testid="in-short">
        <Stack gap={2}>
          <Heading>In short</Heading>
          <Text size="sm">{howItGotHere(index, tag)}</Text>
          {revisions.length > 0 && (
            <Text size="sm" c="dimmed" data-testid="revision-line">
              {revisionLine(revisions, 6)}
            </Text>
          )}
        </Stack>
      </Paper>

      <FicheView
        fiche={fiche}
        description={
          typeof live?.metadata.description === 'string' ? live.metadata.description : undefined
        }
      />

      {diffs.length > 0 && (
        <Stack gap="xs">
          <Heading>Before and after</Heading>
          {diffs.map(({ step, artefact }, k) => (
            <Stack gap={2} key={`${artefact.subject}-${k}`}>
              <Text size="xs" c="dimmed">
                {stepTitle(index.steps[step])}
              </Text>
              <DiffRow artefact={artefact} />
            </Stack>
          ))}
        </Stack>
      )}

      {producers.length > 0 && (
        <Disclosure title={`Agent calls (${producers.length})`}>
          <Stack gap="sm">
            {producers.map((p) => (
              <CallBlock
                key={`${p.step}:${p.call}`}
                call={p.callRecord}
                stepIndex={p.step}
                callIndex={p.call}
                anchor={false}
                numbered={false}
                title={callTitle(p.stepRecord, p.callRecord)}
              />
            ))}
          </Stack>
        </Disclosure>
      )}
    </Stack>
  );
};

interface ModalProps {
  index: TraceIndex;
  /** The tag whose sheet is open; `null` closes it. */
  tag: string | null;
  onClose: () => void;
}

/**
 * A component's sheet in a modal. Portaled to <body>, so it is put back inside
 * the brand scope by hand; the heavy body (a live render, the calls with their
 * prompts) mounts once the open transition ends.
 */
export const ComponentModal: React.FC<ModalProps> = ({ index, tag, onClose }) => {
  const brandScope = useBrandScopeAttributes();
  const scope = useConstructionScope();
  const narrow = useMediaQuery(NARROW_QUERY, false, { getInitialValueInEffect: false });
  const [ready, setReady] = useState(false);
  // Keep the last sheet drawn while the modal fades out.
  const lastTag = useRef<string | null>(null);
  if (tag) lastTag.current = tag;
  const shown = tag ?? lastTag.current;
  const fiche = shown ? index.byTag.get(shown) : undefined;

  useEffect(() => {
    if (!tag) setReady(false);
  }, [tag]);

  const provenance = shown && fiche ? provenanceOf(index, shown) : null;

  return (
    <Modal
      opened={tag !== null}
      onClose={onClose}
      size="90%"
      fullScreen={narrow}
      zIndex={Z_LAYERS.overlay}
      className={[brandScope?.className, scope.className].filter(Boolean).join(' ')}
      style={scope.style}
      data-mantine-color-scheme={brandScope?.['data-mantine-color-scheme']}
      onEnterTransitionEnd={() => setReady(true)}
      title={
        <Group gap={8} wrap="wrap" style={{ minWidth: 0 }}>
          <Text fw={600} style={{ wordBreak: 'break-word' }}>
            {fiche?.title || shown}
          </Text>
          {fiche && <FicheStatusBadge status={fiche.status} />}
          {provenance && <OriginChip origin={provenance.origin} />}
          {provenance && <DeciderIcon attribution={provenance.decider} />}
        </Group>
      }
      data-testid="component-modal"
    >
      {ready && shown ? (
        <Body index={index} tag={shown} />
      ) : (
        <Skeleton h={320} radius="md" />
      )}
    </Modal>
  );
};
