import React, { useState } from 'react';
import { Badge, Box, Code, Collapse, Stack, Text, UnstyledButton } from '@mantine/core';
import type {
  AgentCall,
  ComponentFiche,
  RunStepStatus,
  StepRecord,
} from 'depictio-react-core';

// ---------------------------------------------------------------------------
// Look-up tables. Colours are Mantine palette names or CSS variables, so the
// whole tab follows the theme in light and dark.
// ---------------------------------------------------------------------------

const STEP_NAMES: Record<string, string> = {
  detect: 'Detect',
  template: 'Template',
  capture: 'Capture',
  skeleton: 'Layout',
  figures: 'Figures',
  render_check: 'Render check',
  fill: 'Write',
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

export const callKept = (c: AgentCall): boolean =>
  (c.outcome ?? 'kept') === 'kept' || c.outcome === 'partly_kept';

export const OUTCOME_LABELS: Record<string, string> = {
  kept: 'Kept',
  partly_kept: 'Partly kept',
  rejected: 'Rejected',
  failed: 'Failed',
  unsure: 'Unsure',
};

export const outcomeColor = (c: AgentCall): string =>
  callKept(c) ? 'teal' : c.outcome === 'unsure' ? 'orange' : 'red';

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
      { boxShadow: '0 0 0 3px var(--mantine-color-blue-5)' },
      { boxShadow: '0 0 0 3px var(--mantine-color-blue-5)', offset: 0.6 },
      { boxShadow: '0 0 0 3px transparent' },
    ],
    { duration: 1800, easing: 'ease-out' },
  );
}

// ---------------------------------------------------------------------------
// What the trace links to
// ---------------------------------------------------------------------------

export interface TraceContext {
  fiches: ComponentFiche[];
  /** The fiche tag a slot id or component tag stands for, when one does. */
  resolveFiche: (id: string) => string | null;
  onFiche: (tag: string) => void;
  onCall: (step: number, call: number) => void;
  onStep: (step: number) => void;
}

/**
 * Slot ids are dotted ("overview.key_figure.1"), tags are dashed; the run's
 * slots.yaml is not here to join them. An id links when it, or a dotted prefix
 * of it, is a fiche tag once dots and underscores are dashes.
 */
export function makeFicheResolver(fiches: ComponentFiche[]): (id: string) => string | null {
  const tags = new Set(fiches.map((f) => f.tag));
  const dash = (s: string): string => s.replace(/[._]/g, '-');
  return (id) => {
    if (tags.has(id)) return id;
    const parts = id.split('.');
    for (let n = parts.length; n >= 2; n -= 1) {
      const candidate = dash(parts.slice(0, n).join('.'));
      if (tags.has(candidate)) return candidate;
    }
    return null;
  };
}

// ---------------------------------------------------------------------------
// Small building blocks
// ---------------------------------------------------------------------------

/** A collapsible block; closed by default unless `defaultOpen`. */
export const Disclosure: React.FC<{
  title: React.ReactNode;
  defaultOpen?: boolean;
  children: React.ReactNode;
}> = ({ title, defaultOpen = false, children }) => {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <Stack gap={6}>
      <UnstyledButton onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <Text size="sm" fw={600} c="blue">
          {open ? '▾' : '▸'} {title}
        </Text>
      </UnstyledButton>
      <Collapse in={open}>{children}</Collapse>
    </Stack>
  );
};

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

/** A number in a coloured circle: the step's place in the chain, coloured by its status. */
export const NumberDot: React.FC<{ n: number; status?: RunStepStatus; size?: number }> = ({
  n,
  status,
  size = 28,
}) => (
  <Box
    aria-hidden
    style={{
      flex: '0 0 auto',
      width: size,
      height: size,
      borderRadius: '50%',
      background: statusVar(status),
      color: 'var(--mantine-color-white)',
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      fontWeight: 700,
      fontSize: size > 24 ? 14 : 12,
    }}
  >
    {n}
  </Box>
);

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
      background: active ? 'var(--mantine-color-blue-filled)' : 'var(--mantine-color-default-hover)',
      color: active ? 'var(--mantine-color-white)' : 'var(--mantine-color-dimmed)',
      border: active ? undefined : '1px solid var(--mantine-color-default-border)',
    }}
  >
    {children}
  </Box>
);

/** A call's number ("7.5"), in its engine's colour. */
export const CallNumber: React.FC<{ n: string; color: string }> = ({ n, color }) => (
  <Box
    component="span"
    style={{
      display: 'inline-block',
      padding: '0 8px',
      borderRadius: 6,
      fontFamily: 'var(--mantine-font-family-monospace)',
      fontSize: 12,
      fontWeight: 700,
      lineHeight: '22px',
      background: `var(--mantine-color-${color}-filled)`,
      color: 'var(--mantine-color-white)',
    }}
  >
    {n}
  </Box>
);
