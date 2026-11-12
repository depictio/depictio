import React from 'react';
import { Badge, Tooltip, UnstyledButton } from '@mantine/core';
import { Icon } from '@iconify/react';
import type { RunTrace } from 'depictio-react-core';

import { modelLabel } from './construction/shared';

/** What an automatic run with agents left on a project: the template it built
 *  and the models that wrote or chose part of it. */
export interface AiAssist {
  templateId: string | null;
  /** Language models that wrote texts or proposed figures, by reader label. */
  writers: string[];
  /** Decision models that chose between options, by reader label. */
  deciders: string[];
}

const uniq = (xs: string[]) => [...new Set(xs.filter(Boolean))];

/** The project's AI assist, or null when no agent took part in building it
 *  (a run without `--ai` still leaves a trace, but only rules in it). */
export function readAiAssist(templateOrigin: unknown): AiAssist | null {
  if (!templateOrigin || typeof templateOrigin !== 'object') return null;
  const origin = templateOrigin as { template_id?: unknown; run_trace?: RunTrace | null };
  const calls = (origin.run_trace?.steps ?? []).flatMap((s) => s.calls ?? []);
  if (calls.length === 0) return null;
  const by = (kind: string) =>
    uniq(calls.filter((c) => c.agent === kind).map((c) => modelLabel(c.model)));
  return {
    templateId: typeof origin.template_id === 'string' ? origin.template_id : null,
    writers: uniq([...by('llm'), ...by('subagent')]),
    deciders: by('jev'),
  };
}

function assistLine(assist: AiAssist): string {
  const parts = [
    assist.writers.length ? `${assist.writers.join(', ')} wrote texts and proposed figures` : '',
    assist.deciders.length ? `${assist.deciders.join(', ')} chose between options` : '',
  ].filter(Boolean);
  return parts.length ? `${parts.join('; ')}.` : 'Agents took part in the run.';
}

/** "AI-assisted" on the project head: the run that built the project and its
 *  dashboards had agents in it. A click opens the Construction tab. */
export const AiAssistedBadge: React.FC<{ assist: AiAssist | null; onOpen?: () => void }> = ({
  assist,
  onOpen,
}) => {
  if (!assist) return null;
  const badge = (
    <Badge
      size="sm"
      variant="light"
      color="violet"
      radius="sm"
      leftSection={<Icon icon="mdi:creation-outline" width={12} />}
      style={{ cursor: onOpen ? 'pointer' : 'default' }}
      data-testid="project-ai-badge"
    >
      AI-assisted
    </Badge>
  );
  return (
    <Tooltip
      multiline
      withinPortal
      w={320}
      label={
        <div>
          <div>An automatic run built this project and its dashboards, with agents.</div>
          <div>{assistLine(assist)}</div>
          {onOpen && <div>Click to see how, step by step.</div>}
        </div>
      }
    >
      {onOpen ? (
        <UnstyledButton onClick={onOpen} aria-label="How the AI built this project">
          {badge}
        </UnstyledButton>
      ) : (
        badge
      )}
    </Tooltip>
  );
};

/** The small mark on a dashboard card that the same run built. */
export const AiAssistedMark: React.FC<{ assist: AiAssist }> = ({ assist }) => (
  <Tooltip withinPortal multiline w={280} label={`Built by the AI-assisted run. ${assistLine(assist)}`}>
    <Badge
      size="xs"
      variant="light"
      color="violet"
      radius="sm"
      leftSection={<Icon icon="mdi:creation-outline" width={10} />}
      data-testid="project-dashboard-ai-mark"
    >
      AI
    </Badge>
  </Tooltip>
);
