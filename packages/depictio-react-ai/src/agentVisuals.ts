/**
 * Icons, colours and plain words for the agent-team surfaces (the stage flow,
 * the technical trace, the report), so a verdict or a run status looks the
 * same wherever it appears. Pure data: no React.
 *
 * The icon ids are string literals on purpose: the viewer's icon-subset
 * scanner reads them from package sources to bundle them (the app's CSP
 * blocks Iconify's network fallback).
 */

import { AI_COLOR } from './icons';
import type { AgentRunStatus, AgentVerdict } from './types';

export interface StageVisual {
  icon: string;
  /** One or two words, for a narrow stage node. */
  short: string;
}

/** The pipeline's roles, one icon each. */
export const STAGE_VISUALS: Record<string, StageVisual> = {
  analyst: { icon: 'mdi:magnify', short: 'Investigate' },
  skeptic: { icon: 'mdi:shield-check-outline', short: 'Double-check' },
  annotator: { icon: 'mdi:pin-outline', short: 'Pin findings' },
  questioner: { icon: 'mdi:help-circle-outline', short: 'Open questions' },
  reporter: { icon: 'mdi:file-document-outline', short: 'Report' },
};

export const FALLBACK_STAGE_VISUAL: StageVisual = { icon: 'mdi:robot-outline', short: 'Agent' };

export const stageVisual = (role: string): StageVisual =>
  STAGE_VISUALS[role] ?? FALLBACK_STAGE_VISUAL;

export interface VerdictVisual {
  color: string;
  icon: string;
  /** The word shown on a badge. */
  label: string;
  /** What the verdict means, for a tooltip. */
  meaning: string;
}

export const VERDICT_VISUALS: Record<AgentVerdict, VerdictVisual> = {
  confirmed: {
    color: 'teal',
    icon: 'material-symbols:check-circle-outline',
    label: 'Confirmed',
    meaning: 'The sceptic re-ran the numbers and the finding holds.',
  },
  weakened: {
    color: 'yellow',
    icon: 'material-symbols:warning-outline',
    label: 'Weakened',
    meaning: 'The finding holds only in part, or with caveats.',
  },
  refuted: {
    color: 'red',
    icon: 'material-symbols:cancel-outline',
    label: 'Refuted',
    meaning: 'The sceptic could not reproduce the finding.',
  },
  unverified: {
    color: 'gray',
    icon: 'material-symbols:help-outline',
    label: 'Not verified',
    meaning: 'The sceptic could not check this finding.',
  },
};

export const verdictVisual = (v: AgentVerdict): VerdictVisual =>
  VERDICT_VISUALS[v] ?? VERDICT_VISUALS.unverified;

export const VERDICT_ORDER: AgentVerdict[] = ['confirmed', 'weakened', 'refuted', 'unverified'];

export interface RunStatusVisual {
  color: string;
  icon: string;
  label: string;
}

export const RUN_STATUS_VISUALS: Record<'idle' | AgentRunStatus, RunStatusVisual> = {
  idle: { color: 'gray', icon: 'material-symbols:circle-outline', label: 'Not started' },
  running: { color: AI_COLOR, icon: 'mdi:progress-clock', label: 'Running' },
  complete: { color: 'teal', icon: 'material-symbols:check-circle-outline', label: 'Complete' },
  partial: { color: 'yellow', icon: 'material-symbols:warning-outline', label: 'Partly done' },
  cancelled: { color: 'gray', icon: 'material-symbols:cancel-outline', label: 'Stopped' },
  failed: { color: 'red', icon: 'material-symbols:error-outline', label: 'Failed' },
  budget: { color: 'yellow', icon: 'material-symbols:savings-outline', label: 'Out of budget' },
};

/** A status this build has not heard of draws as a plain grey dot. */
export const runStatusVisual = (status: string): RunStatusVisual =>
  RUN_STATUS_VISUALS[status as keyof typeof RUN_STATUS_VISUALS] ?? {
    color: 'gray',
    icon: 'material-symbols:circle-outline',
    label: status,
  };

/** Status of a stored analysis report (single-model analyses and team reports). */
export const REPORT_STATUS_VISUALS: Record<string, RunStatusVisual> = {
  running: RUN_STATUS_VISUALS.running,
  complete: RUN_STATUS_VISUALS.complete,
  failed: RUN_STATUS_VISUALS.failed,
  cancelled: RUN_STATUS_VISUALS.cancelled,
};

export const reportStatusVisual = (status: string): RunStatusVisual =>
  REPORT_STATUS_VISUALS[status] ?? runStatusVisual(status);
