import React, { useEffect, useMemo, useState } from 'react';
import { Badge, Button, Group, Loader, MultiSelect, Select, Stack, Text } from '@mantine/core';
import { Icon } from '@iconify/react';

import { AI_COLOR } from '../icons';
import { agentRunId, splitAgentId } from '../agentRuns';
import { runStatusVisual } from '../agentVisuals';
import { useAgentProfiles, useAgentRoute, useAgentRun } from '../useAgentTeam';
import type { AgentProfile, AgentRouteResponse, AgentRunSummary, AgentTeamMember } from '../types';

/** "12 Nov, 14:05": when a run started, short enough for a picker row. */
export function formatRunWhen(iso: string): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return '';
  return at.toLocaleString(undefined, {
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  });
}

const QUESTION_CHARS = 60;
const shortQuestion = (q: string) =>
  q.length > QUESTION_CHARS ? `${q.slice(0, QUESTION_CHARS).trimEnd()}…` : q;

/** Team options offered beside the routed team: each role paired with each
 *  topic pack, named like the server names them (`role/topic@<role version>`). */
export function composeTeamOptions(
  profiles: AgentProfile[],
  routed: AgentTeamMember[],
  selected: string[],
): { value: string; label: string }[] {
  const out = new Map<string, string>();
  const label = (id: string) => {
    const { role, topic } = splitAgentId(id);
    return topic ? `${role} · ${topic}` : role;
  };
  routed.forEach((m) => out.set(m.agent_id, label(m.agent_id)));
  const roles = profiles.filter((p) => p.kind === 'role');
  const topics = profiles.filter((p) => p.kind === 'topic');
  roles.forEach((r) =>
    topics.forEach((t) => {
      const id = `${r.id}/${t.id}@${r.version}`;
      if (!out.has(id)) out.set(id, `${r.name} · ${t.name}`);
    }),
  );
  selected.forEach((id) => {
    if (!out.has(id)) out.set(id, label(id));
  });
  return [...out.entries()].map(([value, l]) => ({ value, label: l }));
}

/** Everything the panel needs of an agent-team run: the run itself (one at a
 *  time per dashboard), the team the router proposes for the question and the
 *  user's edits to it. */
export interface AgentTeamApi {
  run: ReturnType<typeof useAgentRun>;
  profiles: AgentProfile[];
  route: AgentRouteResponse | null;
  routing: boolean;
  routeError: string | null;
  team: string[];
  setTeam: (team: string[]) => void;
  /** True once the user picked a team: routing then stops overwriting it. */
  teamTouched: boolean;
  resetTeam: () => void;
  /** Starts a run on `text` with the routed (or user-picked) team. */
  submit: (text: string) => void;
}

interface ControllerProps {
  dashboardId: string;
  /** The question being typed: the router proposes a team for it. */
  question: string;
  /** Whether to route the question (a dry run on the server per pause in typing). */
  routeEnabled: boolean;
  children: (api: AgentTeamApi) => React.ReactNode;
}

/**
 * Owns the agent-team state for the analyze panel and hands it to `children`.
 * A component rather than a hook so that it is mounted only when the server
 * offers agent teams: mounting it lists the dashboard's runs and picks up a run
 * still going, calls the panel must not make when the feature is off.
 */
export const AgentTeamController: React.FC<ControllerProps> = ({
  dashboardId,
  question,
  routeEnabled,
  children,
}) => {
  const [team, setTeam] = useState<string[]>([]);
  // Once the user edits the team, routing stops overwriting it.
  const [teamTouched, setTeamTouched] = useState(false);
  const profiles = useAgentProfiles(true);
  const { route, loading, error } = useAgentRoute(dashboardId, question, routeEnabled);
  const run = useAgentRun(dashboardId);
  const { loadHistory, pending, trace } = run;

  useEffect(() => {
    if (route && !teamTouched) setTeam(route.team.map((m) => m.agent_id));
  }, [route, teamTouched]);

  useEffect(() => {
    void loadHistory();
  }, [loadHistory]);
  // A finished run joins the history list.
  useEffect(() => {
    if (!pending && trace.runId) void loadHistory();
  }, [pending, trace.runId, loadHistory]);

  const api: AgentTeamApi = {
    run,
    profiles,
    route,
    routing: loading,
    routeError: error,
    team,
    setTeam: (t) => {
      setTeam(t);
      setTeamTouched(true);
    },
    teamTouched,
    resetTeam: () => {
      setTeamTouched(false);
      if (route) setTeam(route.team.map((m) => m.agent_id));
    },
    submit: (text) => {
      const q = text.trim();
      if (!q || pending) return;
      void run.run(q, { team: teamTouched ? team : undefined });
    },
  };
  return <>{children(api)}</>;
};

interface Props {
  api: AgentTeamApi;
  /** The question being typed (only worded into the team select's hint). */
  question: string;
}

/**
 * The team choices of the analyze panel's Options: which agents work on a deep
 * check (automatic from the question, or picked) and past runs to reopen.
 * The agents write proposals only: threads land as "proposed" in the comments
 * drawer, for a person to review.
 */
const AgentTeamPanel: React.FC<Props> = ({ api, question }) => {
  const { route, routing, routeError, team, teamTouched, profiles, run } = api;
  const { trace, pending, history, open } = run;

  const options = useMemo(
    () => composeTeamOptions(profiles, route?.team ?? [], team),
    [profiles, route, team],
  );
  const reasons = (route?.team ?? []).filter((m) => m.reason);
  const runsById = useMemo(() => {
    const m = new Map<string, AgentRunSummary>();
    history.forEach((h) => m.set(agentRunId(h), h));
    return m;
  }, [history]);

  return (
    <Stack gap="xs" data-testid="agent-team-panel">
      <MultiSelect
        size="xs"
        label={
          <Group gap={6} component="span">
            <span>Agent team (deep check)</span>
            {routing && <Loader size={10} color={AI_COLOR} />}
            {!teamTouched && (
              <Badge size="xs" variant="outline" color="gray" component="span">
                {route ? `automatic (${route.routing.method})` : 'automatic'}
              </Badge>
            )}
            {teamTouched && (
              <Button size="compact-xs" variant="subtle" color="gray" onClick={api.resetTeam}>
                Back to automatic
              </Button>
            )}
          </Group>
        }
        placeholder={
          question.trim() ? 'Chosen from your question' : 'Type a question and the team is chosen'
        }
        data={options}
        value={team}
        onChange={api.setTeam}
        searchable
        clearable
        disabled={pending}
        data-testid="agent-team-select"
      />

      {reasons.length > 0 && !teamTouched && (
        <Stack gap={2}>
          {reasons.map((m) => (
            <Group key={m.agent_id} gap={6} wrap="nowrap" align="flex-start">
              <Badge size="xs" variant="light" color={AI_COLOR} style={{ flexShrink: 0 }}>
                {m.topic ? `${m.role} · ${m.topic}` : m.role}
              </Badge>
              <Text size="xs" c="dimmed">
                {m.reason}
              </Text>
            </Group>
          ))}
        </Stack>
      )}
      {routeError && (
        <Text size="xs" c="dimmed">
          Could not choose a team for this question ({routeError}); the server picks one at run time.
        </Text>
      )}

      {history.length > 0 && (
        <Group gap="xs" wrap="nowrap">
          <Icon icon="material-symbols:history" width={14} />
          <Select
            size="xs"
            placeholder="Open a previous deep check"
            data={history.map((h) => ({
              value: agentRunId(h),
              label: `${shortQuestion(h.question)} · ${formatRunWhen(h.created_at)} · ${runStatusVisual(h.status).label}`,
            }))}
            renderOption={({ option }) => {
              const h = runsById.get(option.value);
              if (!h) return option.label;
              const st = runStatusVisual(h.status);
              return (
                <Group gap="xs" wrap="nowrap" align="flex-start" style={{ minWidth: 0 }}>
                  <Icon
                    icon={st.icon}
                    width={16}
                    color={`var(--mantine-color-${st.color}-6)`}
                    style={{ flexShrink: 0, marginTop: 2 }}
                  />
                  <div style={{ minWidth: 0 }}>
                    <Text size="xs" fw={500} lineClamp={2}>
                      {shortQuestion(h.question)}
                    </Text>
                    <Text size="xs" c="dimmed">
                      {[formatRunWhen(h.created_at), st.label].filter(Boolean).join(' · ')}
                    </Text>
                  </div>
                </Group>
              );
            }}
            value={trace.runId && !pending ? trace.runId : null}
            onChange={(v) => v && void open(v)}
            disabled={pending}
            style={{ flex: 1 }}
            comboboxProps={{ withinPortal: true }}
          />
        </Group>
      )}
    </Stack>
  );
};

export default AgentTeamPanel;
