import React, { createContext, useContext, useEffect, useRef, useState } from 'react';
import { Badge, Box, Code, Collapse, Group, Stack, Text, Tooltip, UnstyledButton } from '@mantine/core';
import {
  BadgeCheck,
  BookOpen,
  ChartColumn,
  ChevronDown,
  ChevronRight,
  Circle,
  CircleAlert,
  CircleCheck,
  CircleMinus,
  CircleQuestionMark,
  CircleX,
  Cog,
  Contrast,
  DatabaseZap,
  FileText,
  EyeOff,
  HeartPulse,
  Layers,
  LayoutGrid,
  PencilLine,
  ScanSearch,
  Star,
  TriangleAlert,
  Upload,
  WandSparkles,
  FolderTree,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { useBrandAccents, Z_LAYERS } from 'depictio-react-core';
import type {
  AgentCall,
  RunStepStatus,
  StepRecord,
} from 'depictio-react-core';

import { STROKE, useGlassPages } from '../../../chrome/variants/glass/pages';
import { engineMeta } from './engines';
import { ORIGIN_TIPS, STATUS_TIPS, type MarkStatus, type Origin } from './tracePure';
import type { Attribution } from './traceModel';
import './construction.css';

// Pure helpers live apart so the node checks can import them without React.
export { makeFicheResolver, modelLabel } from './tracePure';

// ---------------------------------------------------------------------------
// Look-up tables. Colours are Mantine palette names or CSS variables, so the
// whole tab follows the theme in light and dark. Hue is kept for what it
// says: a step's status (green / orange / red), a call's outcome. Everything
// else is the page's accent or a neutral (see construction.css).
// ---------------------------------------------------------------------------

/** Who is lit: the page's accent, or a quiet neutral. */
export type Tone = 'accent' | 'neutral';

/**
 * The tab's scope: the class that defines its tokens (construction.css) and,
 * outside Glass, the accent the project page uses for its own controls (the
 * brand's secondary), so the tab matches in the classic chrome too. Put both on
 * the panel and on the modal, which is portaled out of it.
 */
export function useConstructionScope(): { className: string; style: React.CSSProperties } {
  const glass = useGlassPages();
  const { secondary } = useBrandAccents();
  if (glass) return { className: 'cn-scope', style: {} };
  const style = {
    '--cn-accent': `var(--mantine-color-${secondary}-6)`,
    '--cn-accent-soft': `var(--mantine-color-${secondary}-light)`,
    '--cn-accent-fg': `var(--mantine-color-${secondary}-light-color)`,
    '--cn-on-accent': 'var(--mantine-color-white)',
  } as React.CSSProperties;
  return { className: 'cn-scope', style };
}

/** A lucide icon at the page's stroke. */
export const Glyph: React.FC<{
  icon: LucideIcon;
  size?: number;
  className?: string;
  style?: React.CSSProperties;
  label?: string;
}> = ({ icon: I, size = 16, className, style, label }) => (
  <I
    size={size}
    strokeWidth={STROKE}
    className={className}
    style={style}
    {...(label ? { role: 'img', 'aria-label': label } : { 'aria-hidden': true })}
  />
);

const STEP_NAMES: Record<string, string> = {
  detect: 'Detect',
  template: 'Template',
  capture: 'Capture',
  tab_plan: 'Tab plan',
  skeleton: 'Layout',
  figures: 'Figures',
  figure_design: 'Figure design',
  render_check: 'Render check',
  fill: 'Texts',
  ingest: 'Ingest',
  live_check: 'Live check',
};

/** A step's short name, used only when the API did not send its `about`. */
export const stepName = (step: string): string => STEP_NAMES[step] ?? step.replace(/_/g, ' ');

export const stepLabel = (s: StepRecord): string => s.about?.label || stepName(s.step);
export const stepTitle = (s: StepRecord): string => s.about?.title || stepName(s.step);

export const STATUS_COLORS: Record<RunStepStatus, string> = {
  ok: 'green',
  warn: 'orange',
  fail: 'red',
  skipped: 'gray',
};

export const STATUS_LABELS: Record<RunStepStatus, string> = {
  ok: 'OK',
  warn: 'Warning',
  fail: 'Failed',
  skipped: 'Skipped',
};

export const cssColor = (name: string, shade = 6): string =>
  `var(--mantine-color-${name}-${shade})`;

export const statusVar = (s: RunStepStatus | undefined): string =>
  cssColor(STATUS_COLORS[s ?? 'ok'] ?? 'gray');

/** One icon per step of the run. */
const STEP_ICONS: Record<string, LucideIcon> = {
  detect: ScanSearch,
  template: FileText,
  capture: DatabaseZap,
  tab_plan: FolderTree,
  skeleton: LayoutGrid,
  figures: ChartColumn,
  figure_design: WandSparkles,
  render_check: BadgeCheck,
  fill: PencilLine,
  ingest: Upload,
  live_check: HeartPulse,
};

export const stepIcon = (step: string): LucideIcon => STEP_ICONS[step] ?? Circle;

export const STATUS_ICONS: Record<RunStepStatus, LucideIcon> = {
  ok: CircleCheck,
  warn: TriangleAlert,
  fail: CircleX,
  skipped: CircleMinus,
};

export const callKept = (c: AgentCall): boolean =>
  (c.outcome ?? 'kept') === 'kept' || c.outcome === 'partly_kept';

export const OUTCOME_LABELS: Record<string, string> = {
  kept: 'Kept',
  partly_kept: 'Partly kept',
  rejected: 'Rejected',
  failed: 'Failed',
  unsure: 'Not used: unsure',
};

export const outcomeColor = (c: AgentCall): string =>
  callKept(c) ? 'teal' : c.outcome === 'unsure' ? 'orange' : 'red';

/** The outcomes of an agent call, in the order they are drawn, with their icon and theme colour. */
export const OUTCOME_ORDER = ['kept', 'partly_kept', 'unsure', 'rejected', 'failed'] as const;

export const OUTCOME_ICONS: Record<string, LucideIcon> = {
  kept: CircleCheck,
  partly_kept: Contrast,
  rejected: CircleX,
  unsure: CircleQuestionMark,
  failed: CircleAlert,
};

export const OUTCOME_COLORS: Record<string, string> = {
  kept: 'teal',
  partly_kept: 'yellow',
  unsure: 'orange',
  rejected: 'red',
  failed: 'grape',
};

export const outcomeOf = (c: AgentCall): string => c.outcome ?? 'kept';

/** 340 ms, 4.2 s, 1 min 04 s. */
export function duration(ms?: number | null): string {
  if (ms == null) return '';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const min = Math.floor(ms / 60_000);
  const sec = Math.round((ms % 60_000) / 1000);
  return `${min} min ${String(sec).padStart(2, '0')} s`;
}

export const asText = (v: unknown): string =>
  typeof v === 'string' ? v : (JSON.stringify(v, null, 2) ?? String(v));

/** A model answer pretty-printed when it is JSON, else as it came. */
export function prettyResponse(text: string): string {
  const t = text.trim();
  if (!t || (t[0] !== '{' && t[0] !== '[')) return text;
  try {
    return JSON.stringify(JSON.parse(t), null, 2);
  } catch {
    return text;
  }
}

/** A call's role, short enough for its node: "measure of overview.key_figures.1" -> "key fig. 1". */
export function shortRole(role: string): string {
  return role
    .replace(/^measure of /, '')
    .replace(/^overview\./, '')
    .replace(/key_figures?\.(\d+)/, 'key fig. $1')
    .replace(/^texts of /, 'texts: ');
}

export const cardId = {
  step: (i: number): string => `construction-step-card-${i}`,
  call: (i: number, j: number): string => `construction-call-card-${i}-${j}`,
  fiches: 'construction-components',
};

/** Scroll an element into view and flash a ring around it. */
export function revealAndFlash(id: string): void {
  const el = document.getElementById(id);
  if (!el) return;
  el.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
  el.animate?.(
    [
      { boxShadow: '0 0 0 3px var(--cn-ring)' },
      { boxShadow: '0 0 0 3px var(--cn-ring)', offset: 0.6 },
      { boxShadow: '0 0 0 3px transparent' },
    ],
    { duration: 1800, easing: 'ease-out' },
  );
}

// ---------------------------------------------------------------------------
// What the trace links to
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Small building blocks
// ---------------------------------------------------------------------------

/** A collapsible block; closed by default unless `defaultOpen`. Pass `open`
 *  and `onOpenChange` to drive it from outside. */
export const Disclosure: React.FC<{
  title: React.ReactNode;
  defaultOpen?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  children: React.ReactNode;
}> = ({ title, defaultOpen = false, open: controlled, onOpenChange, children }) => {
  const [inner, setInner] = useState(defaultOpen);
  const open = controlled ?? inner;
  const setOpen = (next: (o: boolean) => boolean) => {
    const value = next(open);
    setInner(value);
    onOpenChange?.(value);
  };
  return (
    <Stack gap={6}>
      <UnstyledButton
        className="cn-disclosure-btn"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
      >
        <Group gap={4} wrap="nowrap" align="center">
          <Glyph icon={open ? ChevronDown : ChevronRight} size={16} className="cn-accent-icon" />
          <Text size="sm" fw={600} style={{ color: 'var(--cn-accent-fg)' }}>
            {title}
          </Text>
        </Group>
      </UnstyledButton>
      <Collapse in={open}>{children}</Collapse>
    </Stack>
  );
};

// ---------------------------------------------------------------------------
// Fold all: one control that opens or closes every component strip
// ---------------------------------------------------------------------------

interface StripFold {
  /** Bumped at each press of the shared control, so a strip reacts once per press. */
  version: number;
  /** What the last press asked for; null before any press. */
  open: boolean | null;
}

const StripFoldContext = createContext<StripFold>({ version: 0, open: null });

/** Holds the shared fold state; the control itself is `StripFoldControl`. */
export const StripFoldProvider: React.FC<{
  value: StripFold;
  children: React.ReactNode;
}> = ({ value, children }) => (
  <StripFoldContext.Provider value={value}>{children}</StripFoldContext.Provider>
);

/**
 * Open state of one component strip: starts at `initial`, flips on its own
 * toggle, and follows the shared control each time it is pressed.
 */
export function useStripOpen(initial: boolean): [boolean, (open: boolean) => void] {
  const fold = useContext(StripFoldContext);
  const [open, setOpen] = useState(initial);
  const seen = useRef(fold.version);
  useEffect(() => {
    if (fold.version === seen.current) return;
    seen.current = fold.version;
    if (fold.open !== null) setOpen(fold.open);
  }, [fold.version, fold.open]);
  return [open, setOpen];
}

/** Monospace, wrapped, scrollable. */
export const Mono: React.FC<{
  children: React.ReactNode;
  maxHeight?: number;
  accent?: string;
}> = ({ children, maxHeight = 260, accent }) => (
  <Code
    block
    style={{
      maxHeight,
      overflow: 'auto',
      whiteSpace: 'pre-wrap',
      wordBreak: 'break-word',
      fontSize: 'var(--mantine-font-size-xs)',
      borderLeft: accent ? `3px solid ${accent}` : undefined,
    }}
  >
    {children}
  </Code>
);

export const KeyValues: React.FC<{ data?: Record<string, unknown> }> = ({ data }) => {
  const rows = Object.entries(data ?? {});
  if (rows.length === 0)
    return (
      <Text size="sm" c="dimmed">
        none
      </Text>
    );
  return (
    <Box
      style={{ display: 'grid', gridTemplateColumns: 'max-content minmax(0, 1fr)', gap: '6px 12px' }}
    >
      {rows.map(([k, v]) => (
        <React.Fragment key={k}>
          <Text size="xs" c="dimmed" fw={600} pt={2}>
            {k}
          </Text>
          {v !== null && typeof v === 'object' ? (
            <Mono maxHeight={200}>{asText(v)}</Mono>
          ) : (
            <Text size="sm" style={{ wordBreak: 'break-word' }}>
              {String(v)}
            </Text>
          )}
        </React.Fragment>
      ))}
    </Box>
  );
};

export const StatusBadge: React.FC<{ status?: RunStepStatus }> = ({ status = 'ok' }) => (
  <Badge variant="light" size="sm" color={STATUS_COLORS[status] ?? 'gray'}>
    {STATUS_LABELS[status] ?? status}
  </Badge>
);

/**
 * An icon and a short text in a tinted pill. `color` is the page's accent or a
 * neutral (`Tone`), or a Mantine palette name when the hue is the message (an
 * outcome). (Not a Mantine badge: its status dot would sit beside the icon.)
 */
export const IconPill: React.FC<{
  icon: LucideIcon;
  color: Tone | string;
  children: React.ReactNode;
  title?: string;
  muted?: boolean;
}> = ({ icon, color, children, title, muted }) => {
  const tone = color === 'accent' || color === 'neutral';
  return (
    <Box
      component="span"
      className="cn-pill"
      data-tone={tone ? color : undefined}
      title={title}
      style={{
        padding: '1px 8px 1px 5px',
        borderRadius: 999,
        fontSize: 12,
        lineHeight: '18px',
        opacity: muted ? 0.6 : 1,
        ...(tone
          ? {}
          : {
              background: `var(--mantine-color-${color}-light)`,
              color: `var(--mantine-color-${color}-light-color)`,
            }),
      }}
    >
      <Glyph icon={icon} size={14} style={{ flex: '0 0 auto' }} />
      <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{children}</span>
    </Box>
  );
};

/** A count in a pill. (Mantine badges carry a status dot in this theme, which would hide the number.) */
export const CountPill: React.FC<{ children: React.ReactNode; active?: boolean }> = ({
  children,
  active,
}) => (
  <Box
    component="span"
    style={{
      display: 'inline-block',
      minWidth: 20,
      padding: '0 6px',
      borderRadius: 10,
      fontSize: 11,
      fontWeight: 700,
      lineHeight: '18px',
      textAlign: 'center',
      background: active ? 'var(--cn-accent)' : 'var(--cn-well)',
      color: active ? 'var(--cn-on-accent)' : 'var(--cn-muted)',
    }}
  >
    {children}
  </Box>
);

/** A call's number ("7.5"): the accent for an agent, a neutral for a rule. */
export const CallNumber: React.FC<{ n: string; tone: Tone }> = ({ n, tone }) => (
  <Box component="span" className="cn-callnum" data-tone={tone}>
    {n}
  </Box>
);

/**
 * Who decided, as an icon alone: a gear for the composer's rules, the model's
 * own icon for a language model, a scale (with its confidence) for Jev. The
 * long label ("written by Sonnet 5.5", "put first by Jev (0.81)") is the tooltip.
 */
export const DeciderIcon: React.FC<{ attribution: Attribution; size?: number }> = ({
  attribution,
  size = 16,
}) => {
  const meta = engineMeta(attribution.engine);
  const DeciderGlyph = attribution.engine === 'rule' ? Cog : meta.icon;
  const sure =
    attribution.engine === 'jev' && attribution.confidence != null
      ? `${Math.round(attribution.confidence * 100)}%`
      : null;
  return (
    <Tooltip label={attribution.label} withArrow openDelay={120} zIndex={Z_LAYERS.tooltip}>
      <Box
        component="span"
        className="cn-decider"
        data-tone={meta.tone}
        data-engine={attribution.engine}
        data-testid="decider-icon"
        tabIndex={0}
        role="img"
        aria-label={attribution.label}
      >
        <Glyph icon={DeciderGlyph} size={size} />
        {sure && <span>{sure}</span>}
      </Box>
    </Tooltip>
  );
};

/** Where a figure came from: the catalog, the AI, or a catalog figure the AI revised. */
export const OriginChip: React.FC<{ origin: Origin; size?: number }> = ({ origin, size = 14 }) => (
  <Tooltip label={ORIGIN_TIPS[origin]} withArrow openDelay={120} zIndex={Z_LAYERS.tooltip}>
    <Box
      component="span"
      className="cn-pill cn-origin"
      data-tone={origin === 'catalog' ? 'neutral' : 'accent'}
      data-origin={origin}
      data-testid="origin-chip"
    >
      {origin === 'ai' ? (
        <>
          <Glyph icon={WandSparkles} size={size} />
          AI
        </>
      ) : (
        <>
          <Glyph icon={BookOpen} size={size} />
          Catalog
          {origin === 'revised' && (
            <>
              <Glyph icon={PencilLine} size={size} />
              AI
            </>
          )}
        </>
      )}
    </Box>
  </Tooltip>
);

/**
 * The frame a figure tile wears for its origin: a grey outline for the catalog,
 * the accent for the AI, a dashed accent for a catalog figure the AI revised.
 * The tiles and the legend both draw it with this class (`cn-frame`), so the
 * legend cannot show a look the tiles do not have.
 */
export const OriginSwatch: React.FC<{ origin: Origin }> = ({ origin }) => (
  <Box
    component="span"
    className="cn-frame cn-swatch"
    data-origin={origin}
    data-testid="origin-swatch"
    aria-hidden
  />
);

/** The lead / folded mark of a figure; `compact` is the icon alone (the tooltip carries the words). */
export const StatusChip: React.FC<{ status: MarkStatus; compact?: boolean; size?: number }> = ({
  status,
  compact,
  size = 14,
}) => (
  <Tooltip label={STATUS_TIPS[status]} withArrow openDelay={120} zIndex={Z_LAYERS.tooltip}>
    <Box
      component="span"
      className="cn-pill cn-origin"
      data-tone={status === 'lead' ? 'accent' : undefined}
      data-compact={compact || undefined}
      data-testid="status-chip"
      tabIndex={compact ? 0 : undefined}
      role={compact ? 'img' : undefined}
      aria-label={compact ? STATUS_TIPS[status] : undefined}
    >
      <Glyph icon={status === 'lead' ? Star : Layers} size={size} />
      {!compact && (status === 'lead' ? 'Lead' : 'Folded')}
    </Box>
  </Tooltip>
);

/** The set-aside mark: a greyed swatch with the crossed eye. */
export const AsideMark: React.FC<{ size?: number }> = ({ size = 14 }) => (
  <Box component="span" className="cn-pill cn-origin" data-testid="aside-mark">
    <Glyph icon={EyeOff} size={size} />
    Set aside
  </Box>
);

/** A small uppercase heading led by a light icon: every titled block of the page uses it. */
export const Heading: React.FC<{ icon: LucideIcon; children: React.ReactNode }> = ({
  icon,
  children,
}) => (
  <Group gap={6} wrap="nowrap" align="center">
    <Glyph icon={icon} size={14} className="cn-muted-icon" />
    <Text size="xs" c="dimmed" fw={700} tt="uppercase">
      {children}
    </Text>
  </Group>
);
