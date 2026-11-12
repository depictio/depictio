import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Box, Group, Modal, Skeleton, Stack, Text } from '@mantine/core';
import { useElementSize, useMediaQuery } from '@mantine/hooks';
import { useBrandScopeAttributes, Z_LAYERS } from 'depictio-react-core';

import { FicheStatusBadge, FicheView } from '../FicheView';
import { CallBlock } from './CallBlock';
import {
  ComponentPreview,
  largeHeight,
  liveFor,
  previewSize,
  usePreviewStore,
  useTabComponents,
} from './ComponentPreview';
import { AttributionPill } from './ComponentStrip';
import { DiffRow } from './Diff';
import { stepTitle, useConstructionScope } from './shared';
import {
  componentDiffs,
  producersOf,
  RULE_ATTRIBUTION,
  type TraceIndex,
} from './traceModel';

const NARROW_QUERY = '(max-width: 40em)';
/** A card or a filter stays card-sized: stretching a KPI across the modal says nothing. */
const NARROW_TYPES = new Set(['card', 'interactive']);
const MIN_PREVIEW_HEIGHT = 280;

const Heading: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <Text size="xs" c="dimmed" fw={700} tt="uppercase">
    {children}
  </Text>
);

/** The component large, its fiche, what the AI changed and the calls that made it. */
const Body: React.FC<{ index: TraceIndex; tag: string }> = ({ index, tag }) => {
  const fiche = index.byTag.get(tag);
  const store = usePreviewStore();
  const map = useTabComponents(store, fiche?.tab ?? null);
  const { ref, width } = useElementSize<HTMLDivElement>();
  const producers = useMemo(() => producersOf(index, tag), [index, tag]);
  const diffs = useMemo(
    () =>
      index.steps.flatMap((s, i) =>
        componentDiffs(tag, s, index.tagOfStep[i]).map((a) => ({ step: i, artefact: a })),
      ),
    [index, tag],
  );
  if (!fiche) return null;

  const live = map ? liveFor(map, fiche) : undefined;
  const size = previewSize(fiche.component_type, live?.layout, width);
  const previewWidth = NARROW_TYPES.has(fiche.component_type)
    ? Math.min(width, 480)
    : width;
  const previewHeight = live?.layout
    ? Math.max(size.height, MIN_PREVIEW_HEIGHT)
    : largeHeight(fiche.component_type);

  return (
    <Stack gap="lg" data-testid="component-modal-body">
      <Box ref={ref as React.RefObject<HTMLDivElement>} style={{ minWidth: 0 }}>
        {width > 0 && (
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
                {step + 1}. {stepTitle(index.steps[step])}
              </Text>
              <DiffRow artefact={artefact} />
            </Stack>
          ))}
        </Stack>
      )}

      {producers.length > 0 && (
        <Stack gap="xs">
          <Heading>Agent calls that produced it</Heading>
          {producers.map((p) => (
            <Stack gap={2} key={`${p.step}:${p.call}`}>
              <Text size="xs" c="dimmed">
                {p.step + 1}. {stepTitle(p.stepRecord)}
              </Text>
              <CallBlock
                call={p.callRecord}
                stepIndex={p.step}
                callIndex={p.call}
                anchor={false}
              />
            </Stack>
          ))}
        </Stack>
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

  const attribution = (shown && index.attribution.get(shown)) || RULE_ATTRIBUTION;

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
          <AttributionPill attribution={attribution} />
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
