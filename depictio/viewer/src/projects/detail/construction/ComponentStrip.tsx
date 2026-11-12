import React, { useState } from 'react';
import { Box, Button, Group, Stack, Text, UnstyledButton } from '@mantine/core';
import { useElementSize } from '@mantine/hooks';
import { Star } from 'lucide-react';
import type { ComponentFiche, TraceArtefact } from 'depictio-react-core';

import { DiffRow } from './Diff';
import {
  ComponentPreview,
  liveFor,
  previewSize,
  usePreviewStore,
  useTabComponents,
} from './ComponentPreview';
import { engineMeta } from './engines';
import { Disclosure, Glyph, useStripOpen } from './shared';
import type { Attribution } from './traceModel';

/** A component on its way to the screen: its fiche, who put it there, what the AI changed in it. */
export interface ComponentRef {
  fiche: ComponentFiche;
  attribution: Attribution;
  diffs: TraceArtefact[];
  /** A line under the title (why it was set aside...). */
  caption?: string;
  /** Drawn faded: a figure that is not on the dashboard. */
  dimmed?: boolean;
  /** Marked with a star: the lead of its tab. */
  starred?: boolean;
}

/** "written by Sonnet 5.5", "chosen by Jev (0.82)", "rule": the accent for an agent, a neutral for the rest. */
export const AttributionPill: React.FC<{ attribution: Attribution }> = ({ attribution }) => {
  const { tone } = engineMeta(attribution.engine);
  return (
    <Box
      component="span"
      className="cn-pill"
      data-tone={tone}
      data-testid="attribution-pill"
      data-engine={attribution.engine}
      title={attribution.label}
      style={{
        display: 'inline-block',
        padding: '0 8px',
        borderRadius: 10,
        fontSize: 11,
        lineHeight: '18px',
        overflow: 'hidden',
        textOverflow: 'ellipsis',
      }}
    >
      {attribution.label}
    </Box>
  );
};

/** A set-aside component has no box on the dashboard: a small placeholder. */
const SET_ASIDE_SIZE = { width: 220, height: 110 };

/** Strip thumbnails: each component laid out at its dashboard size, then shrunk. */
const STRIP_SCALE = 0.55;

const StripItem: React.FC<{
  item: ComponentRef;
  containerWidth: number;
  scale: number;
  quiet: boolean;
  onOpen: (tag: string) => void;
}> = ({ item, containerWidth, scale: stripScale, quiet, onOpen }) => {
  const { fiche, attribution, diffs, caption, dimmed, starred } = item;
  const store = usePreviewStore();
  const map = useTabComponents(store, fiche.tab);
  const live = map ? liveFor(map, fiche) : undefined;
  const [hovered, setHovered] = useState(false);
  const title = fiche.title || fiche.tag;

  const size =
    fiche.status === 'dropped'
      ? { width: Math.min(containerWidth, SET_ASIDE_SIZE.width), height: SET_ASIDE_SIZE.height }
      : (() => {
          // The box it has on a dashboard as wide as this container, shrunk.
          const full = previewSize(fiche.component_type, live?.layout, containerWidth);
          return { width: full.width * stripScale, height: full.height * stripScale };
        })();
  const scale = fiche.status === 'dropped' ? 1 : stripScale;

  return (
    <Stack
      gap={4}
      data-testid="strip-item"
      data-tag={fiche.tag}
      style={{ width: size.width, maxWidth: '100%', flex: '0 0 auto', minWidth: 0 }}
    >
      <Box
        style={{
          position: 'relative',
          borderRadius: 'var(--mantine-radius-md)',
          opacity: dimmed ? 0.55 : 1,
          outline: hovered ? '2px solid var(--cn-ring)' : '2px solid transparent',
          outlineOffset: 1,
        }}
      >
        <ComponentPreview
          fiche={fiche}
          live={live}
          store={store}
          mode="large"
          height={size.height}
          scale={scale}
        />
        {starred && (
          <span
            className="cn-chip"
            data-tone="accent"
            data-size="sm"
            title="Lead of the tab"
            style={{ position: 'absolute', top: 4, left: 4, zIndex: 3, width: 22, height: 22 }}
          >
            <Glyph icon={Star} size={13} label="Lead of the tab" />
          </span>
        )}
        {/* The component is shown, not used: one click anywhere on it opens its sheet. */}
        <UnstyledButton
          aria-label={`Open ${title}`}
          onClick={() => onOpen(fiche.tag)}
          onMouseEnter={() => setHovered(true)}
          onMouseLeave={() => setHovered(false)}
          onFocus={() => setHovered(true)}
          onBlur={() => setHovered(false)}
          style={{
            position: 'absolute',
            inset: 0,
            zIndex: 2,
            borderRadius: 'var(--mantine-radius-md)',
            cursor: 'pointer',
          }}
        />
      </Box>
      <Group gap={6} wrap="wrap" align="center">
        <Text size="xs" fw={600} style={{ wordBreak: 'break-word', minWidth: 0 }}>
          {title}
        </Text>
        {!quiet && <AttributionPill attribution={attribution} />}
      </Group>
      {caption && (
        <Text size="xs" c="dimmed" style={{ wordBreak: 'break-word' }}>
          {caption}
        </Text>
      )}
      {diffs.length > 0 && (
        <Disclosure title="Before and after">
          <Stack gap="xs">
            {diffs.map((a, i) => (
              <DiffRow key={`${a.subject}-${i}`} artefact={a} showSubject={false} />
            ))}
          </Stack>
        </Disclosure>
      )}
    </Stack>
  );
};

interface StripProps {
  refs: ComponentRef[];
  onOpen: (tag: string) => void;
  /** Components drawn before "show all". Each is a live render, so a long list is folded. */
  limit?: number;
  /** Fold the strip under a "Components (N)" toggle. Off where a Disclosure already holds it. */
  collapsible?: boolean;
  /** Open at first; folded by default, opened by its toggle or "Expand all". */
  defaultOpen?: boolean;
  /** Thumbnail scale against the dashboard size. */
  scale?: number;
  /** Leave out the "who put it there" pill (the caller says it another way). */
  quiet?: boolean;
}

/**
 * Components in a wrapping row, each drawn live at the size it has on its
 * dashboard (its grid width and height, scaled to this container), with who put
 * it there and what the AI changed. A click opens its sheet.
 */
export const ComponentStrip: React.FC<StripProps> = ({
  refs,
  onOpen,
  limit = 8,
  collapsible = true,
  defaultOpen,
  scale = STRIP_SCALE,
  quiet = false,
}) => {
  const { ref, width } = useElementSize<HTMLDivElement>();
  const [all, setAll] = useState(false);
  const [open, setOpen] = useStripOpen(defaultOpen ?? false);
  if (refs.length === 0) return null;
  const shown = all ? refs : refs.slice(0, limit);
  const body = (
    <Stack gap="xs" data-testid="component-strip">
      <Box
        ref={ref as React.RefObject<HTMLDivElement>}
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          gap: 12,
          alignItems: 'flex-start',
          minWidth: 0,
        }}
      >
        {width > 0 &&
          shown.map((r) => (
            <StripItem
              key={r.fiche.tag}
              item={r}
              containerWidth={width}
              scale={scale}
              quiet={quiet}
              onOpen={onOpen}
            />
          ))}
      </Box>
      {refs.length > limit && (
        <Button
          variant="subtle"
          size="compact-sm"
          onClick={() => setAll((a) => !a)}
          style={
            {
              alignSelf: 'flex-start',
              '--button-color': 'var(--cn-accent-fg)',
              '--button-hover': 'var(--cn-accent-soft)',
            } as React.CSSProperties
          }
        >
          {all ? 'Show fewer' : `Show all ${refs.length} components`}
        </Button>
      )}
    </Stack>
  );
  if (!collapsible) return body;
  return (
    <Disclosure
      title={`Components (${refs.length})`}
      open={open}
      onOpenChange={setOpen}
    >
      {body}
    </Disclosure>
  );
};
