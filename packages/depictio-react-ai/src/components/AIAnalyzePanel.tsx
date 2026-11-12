import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Anchor,
  Button,
  Collapse,
  Group,
  Loader,
  Paper,
  ScrollArea,
  Stack,
  Switch,
  Text,
  Textarea,
  Tooltip,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import { useAnalyze } from '../hooks';
import { AI_COLOR, AI_ICON, aiColorVar } from '../icons';
import MarkdownLite from './MarkdownLite';
import { useAISession, useAIStore } from '../store';
import type { AIChatMessage } from '../store';
import ActionsPreview, { type ApplyActionsPayload } from './ActionsPreview';
import AIAnalysisModal from './AIAnalysisModal';
import AgentTeamPanel, { AgentTeamController } from './AgentTeamPanel';
import type { AgentTeamApi } from './AgentTeamPanel';
import AgentTeamProgress from './AgentTeamProgress';
import ExecutionTrace from './ExecutionTrace';
import type { AgentFindingFilter } from '../types';

/** One prompt/answer round: the unit the transcript is grouped, folded
 *  and cleared by. `id` is the user message's id. */
interface Exchange {
  id: string;
  user: AIChatMessage;
  assistant?: AIChatMessage;
}

function groupExchanges(messages: AIChatMessage[]): Exchange[] {
  const out: Exchange[] = [];
  for (const m of messages) {
    if (m.role === 'user') {
      out.push({ id: m.id, user: m });
    } else {
      const last = out[out.length - 1];
      if (last && !last.assistant) {
        last.assistant = m;
      }
    }
  }
  return out;
}

interface Props {
  dashboardId: string;
  /** Optional component the user is currently focused on. */
  selectedComponentId?: string;
  /** Active InteractiveFilter list — forwarded to the backend so the
   *  executor and quantile thresholds see the rows the user sees. */
  activeFilters?: unknown[];
  /** True when the server holds a fallback LLM key, so the panel works
   *  without a user-supplied key. */
  serverKeyAvailable?: boolean;
  /** Apply a resolved plan to the host's stores. When omitted,
   *  ActionsPreview becomes read-only. */
  onApplyActions?: (payload: ApplyActionsPayload) => void;
  /** The server runs agent teams (`features.ai_agents` on /status): adds
   *  the "Deep check" toggle. Off, it is not offered at all. */
  agentsEnabled?: boolean;
  /** Opens the comments drawer on a thread an agent team wrote. */
  onOpenThread?: (threadId: string) => void;
  /** Takes the reader to a figure a finding is about (the tab holding it, or
   *  null when the report does not say, and the figure's index). Without it
   *  the report has no "Open figure" button. */
  onOpenComponent?: (dashboardId: string | null, componentIndex: string) => void;
  /** Sets the dashboard's filter widgets to what a finding shows. Without it
   *  the report has no "Apply filters" button. */
  onApplyFilters?: (filters: AgentFindingFilter[], dashboardId: string | null) => void;
  /** Whether `onApplyFilters` has a widget for these filters; the button is
   *  hidden when it has none. */
  canApplyFilters?: (filters: AgentFindingFilter[], dashboardId: string | null) => boolean;
  /** Rendered inside a docked drawer that already carries the title and the
   *  panel border: no card chrome, no collapse toggle, and the working area is
   *  always open. */
  docked?: boolean;
}

/** Questions offered while the box is empty and nothing has been asked yet. */
const EXAMPLE_QUESTIONS = [
  'Which samples look different from the others?',
  'Summarise what this tab shows',
  'Is any sample failing QC?',
];

/**
 * The "Ask the dashboard" surface: one question box and one Send button.
 *
 * Send runs the single-model analysis. A "Deep check with an agent team"
 * toggle (offered only when the server runs agent teams) sends the same
 * question to a team of agents instead, whose progress shows as plain steps.
 * Rarely needed choices (apply changes, which team, the report view) sit in a
 * collapsed "Options" disclosure.
 *
 * Compact when docked in the right-hand drawer; the non-docked variant (the
 * editor canvas) adds a title row and a collapse toggle.
 */
const AIAnalyzePanel: React.FC<Props> = ({
  dashboardId,
  selectedComponentId,
  activeFilters,
  serverKeyAvailable = false,
  onApplyActions,
  agentsEnabled = false,
  onOpenThread,
  onOpenComponent,
  onApplyFilters,
  canApplyFilters,
  docked = false,
}) => {
  const session = useAISession(dashboardId);
  const reset = useAIStore((s) => s.reset);
  const removeMessages = useAIStore((s) => s.removeMessages);
  const { run: runAnalyze, cancel } = useAnalyze(dashboardId);
  const [prompt, setPrompt] = useState('');
  const [openState, setOpen] = useState(true);
  const open = docked || openState;
  const [analysisOpen, setAnalysisOpen] = useState(false);
  // The report the analysis modal opens on (a team run's report link).
  const [analysisReportId, setAnalysisReportId] = useState<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  // The exchange whose plan currently shapes the dashboard. Single-valued
  // on purpose: applying any plan replaces the previous one wholesale, so
  // older exchanges get their Apply back — that IS the "restore an earlier
  // state" affordance.
  const [appliedId, setAppliedId] = useState<string | null>(null);
  // Off by default: the simple answer comes first, the team is opt-in. The
  // server can stop advertising agents (a flag flipped off): fall back.
  const [deepPicked, setDeep] = useState(false);
  const deep = agentsEnabled && deepPicked;
  // On: the model may propose filters and figure changes to apply (the
  // `mutate` flow). Off: a read-only answer (`analyze`).
  const [allowChanges, setAllowChanges] = useState(true);
  const [optionsOpen, setOptionsOpen] = useState(false);

  const hasCreds = Boolean(session.llmKey) || serverKeyAvailable;

  // All messages in the store are analyze messages.
  const analyzeMessages = session.messages;
  const exchanges = useMemo(() => groupExchanges(analyzeMessages), [analyzeMessages]);

  // Which exchanges are unfolded. A new exchange opens itself and folds
  // the older ones — the fresh answer is what the user is waiting on, the
  // history stays one click away.
  const [openExchanges, setOpenExchanges] = useState<Set<string>>(new Set());
  const lastExchangeId = exchanges[exchanges.length - 1]?.id;
  const prevLastRef = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (lastExchangeId && lastExchangeId !== prevLastRef.current) {
      prevLastRef.current = lastExchangeId;
      setOpenExchanges(new Set([lastExchangeId]));
    }
  }, [lastExchangeId]);

  const toggleExchange = (id: string) =>
    setOpenExchanges((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  useEffect(() => {
    if (!scrollRef.current) return;
    scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [analyzeMessages.length, session.pending]);

  const hasTranscript = analyzeMessages.length > 0;
  const modelName = session.model ? session.model.split('/').pop() : '';

  function send(team: AgentTeamApi | null) {
    const text = prompt.trim();
    const busy = session.pending || Boolean(team?.run.pending);
    if (!text || busy || !hasCreds) return;
    setPrompt('');
    setOpen(true);
    if (deep && team) {
      team.submit(text);
      return;
    }
    void runAnalyze(text, {
      selectedComponentId,
      activeFilters,
      mode: allowChanges ? 'mutate' : 'analyze',
    });
  }

  const render = (team: AgentTeamApi | null) => {
    const teamRun = team?.run;
    const busy = session.pending || Boolean(teamRun?.pending);
    const showExamples = !prompt.trim() && !hasTranscript && (teamRun?.trace.status ?? 'idle') === 'idle';
    return (
    <Paper
      withBorder={!docked}
      radius="md"
      p={docked ? 0 : 'xs'}
      mb={docked ? 0 : 'xs'}
      bg={docked ? 'transparent' : undefined}
      style={docked ? undefined : { borderColor: aiColorVar(3) }}
    >
      <Stack gap="xs">
        <Group gap="xs" align="center" wrap={docked ? 'wrap' : 'nowrap'}>
          {!docked && (
            <>
              <Icon icon={AI_ICON} width={18} color={aiColorVar(6)} />
              <Text size="sm" fw={600}>
                Ask the dashboard
              </Text>
            </>
          )}
          {session.pending && (
            <Group gap={6}>
              <Loader size="xs" />
              <Text size="xs" c="dimmed">
                Thinking…
              </Text>
              <Button size="compact-xs" variant="subtle" color="gray" onClick={cancel}>
                Cancel
              </Button>
            </Group>
          )}
          <Group gap={2} ml="auto">
            {hasTranscript && (
              <Tooltip label="Clear">
                <ActionIcon
                  variant="subtle"
                  color="gray"
                  onClick={() => reset(dashboardId)}
                  aria-label="Clear analyze transcript"
                >
                  <Icon icon="material-symbols:delete-outline" width={16} />
                </ActionIcon>
              </Tooltip>
            )}
            {!docked && (
              <Tooltip label={open ? 'Collapse panel' : 'Expand panel'}>
                <ActionIcon
                  variant="subtle"
                  color="gray"
                  onClick={() => setOpen((v) => !v)}
                  aria-label="Toggle panel"
                >
                  <Icon
                    icon={
                      open
                        ? 'material-symbols:keyboard-arrow-up'
                        : 'material-symbols:keyboard-arrow-down'
                    }
                    width={18}
                  />
                </ActionIcon>
              </Tooltip>
            )}
          </Group>
        </Group>

        {/* The whole working area collapses, not just the transcript —
            collapsed, the panel is a single header line. */}
        <Collapse in={open}>
        <Stack gap="xs">
        {!hasCreds && (
          <Alert color="yellow" variant="light" p="xs">
            <Text size="xs">
              Set an LLM API key from the dashboard settings drawer to start.
            </Text>
          </Alert>
        )}

        <Textarea
          label="Ask a question about this dashboard"
          placeholder="Type your question here"
          value={prompt}
          onChange={(e) => setPrompt(e.currentTarget.value)}
          onKeyDown={(e) => {
            // Enter sends, Shift+Enter inserts a newline — same contract
            // as every chat input.
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              send(team);
            }
          }}
          autosize
          minRows={2}
          maxRows={6}
          disabled={busy}
          data-testid="ai-question"
        />

        {showExamples && (
          <Stack gap={4} data-testid="ai-examples">
            <Text size="xs" c="dimmed">
              For example
            </Text>
            <Group gap={6}>
              {EXAMPLE_QUESTIONS.map((q) => (
                <Button
                  key={q}
                  size="compact-xs"
                  variant="light"
                  color={AI_COLOR}
                  radius="xl"
                  onClick={() => setPrompt(q)}
                  style={{ height: 'auto', paddingBlock: 4 }}
                  styles={{ label: { whiteSpace: 'normal', textAlign: 'left' } }}
                >
                  {q}
                </Button>
              ))}
            </Group>
          </Stack>
        )}

        {agentsEnabled && (
          <Switch
            size="xs"
            color={AI_COLOR}
            checked={deep}
            onChange={(e) => setDeep(e.currentTarget.checked)}
            label="Deep check with an agent team"
            description="Several agents investigate, a sceptic re-checks every finding, and confirmed ones are pinned on the figures. Slower."
            disabled={busy}
            data-testid="ai-deep-toggle"
          />
        )}

        <Group gap="xs" justify="space-between" align="center">
          <Anchor
            component="button"
            size="xs"
            c="dimmed"
            onClick={() => setOptionsOpen((v) => !v)}
            aria-expanded={optionsOpen}
            data-testid="ai-options-toggle"
          >
            <Group gap={2} wrap="nowrap" component="span">
              <Icon
                icon={
                  optionsOpen
                    ? 'material-symbols:keyboard-arrow-down'
                    : 'material-symbols:keyboard-arrow-right'
                }
                width={14}
              />
              Options
            </Group>
          </Anchor>
          <Button
            size="sm"
            variant="filled"
            color={AI_COLOR}
            leftSection={<Icon icon={AI_ICON} width={14} />}
            onClick={() => send(team)}
            disabled={busy || !prompt.trim() || !hasCreds}
            data-testid="ai-send"
          >
            Send
          </Button>
        </Group>

        <Collapse in={optionsOpen}>
          <Stack gap="sm" data-testid="ai-options">
            {!deep && (
              <Switch
                size="xs"
                color={AI_COLOR}
                checked={allowChanges}
                onChange={(e) => setAllowChanges(e.currentTarget.checked)}
                label="Let the AI apply filters and figure changes"
                description="The answer can come with filters or figure tweaks that you review and apply yourself."
                disabled={busy}
                data-testid="ai-allow-changes"
              />
            )}
            {team && <AgentTeamPanel api={team} question={prompt} />}
            {hasCreds && (
              <Anchor
                component="button"
                size="xs"
                style={{ alignSelf: 'flex-start' }}
                onClick={() => setAnalysisOpen(true)}
                data-testid="ai-open-report-view"
              >
                Open the full analysis report view
              </Anchor>
            )}
          </Stack>
        </Collapse>

        {team && teamRun && (
          <AgentTeamProgress
            trace={teamRun.trace}
            question={teamRun.question}
            pending={teamRun.pending}
            error={teamRun.error}
            onCancel={() => void teamRun.cancel()}
            onOpenThread={onOpenThread}
            dashboardId={dashboardId}
            profiles={team.profiles}
            onOpenReport={(id) => {
              setAnalysisReportId(id);
              setAnalysisOpen(true);
            }}
          />
        )}

        {hasTranscript && (
            <ScrollArea.Autosize
              viewportRef={scrollRef}
              mah={docked ? '55vh' : 420}
              offsetScrollbars
            >
              <Stack gap={6} pr="xs">
                {exchanges.map((ex) => {
                  const isOpen = openExchanges.has(ex.id);
                  const a = ex.assistant;
                  const isApplied = a != null && appliedId === a.id;
                  const applicable =
                    a?.result?.actions != null && a.result.mode !== 'analyze' && onApplyActions;
                  const applyExchange = () => {
                    if (!applicable || !a?.result) return;
                    onApplyActions({
                      actions: a.result.actions!,
                      resolved: a.result.resolved_filters ?? [],
                    });
                    setAppliedId(a.id);
                  };
                  return (
                    <Paper key={ex.id} withBorder radius="sm" p={6}>
                      {/* Header row: fold toggle + the question (the
                          text stays selectable — only the chevron toggles). */}
                      <Group gap={6} wrap="nowrap" align="center">
                        <ActionIcon
                          size="sm"
                          variant="subtle"
                          color="gray"
                          onClick={() => toggleExchange(ex.id)}
                          aria-expanded={isOpen}
                          aria-label="Toggle exchange"
                          style={{ flexShrink: 0 }}
                        >
                          <Icon
                            icon={
                              isOpen
                                ? 'material-symbols:keyboard-arrow-up'
                                : 'material-symbols:keyboard-arrow-down'
                            }
                            width={16}
                          />
                        </ActionIcon>
                        <Text
                          size="xs"
                          fw={600}
                          lineClamp={isOpen ? undefined : 1}
                          style={{ flex: 1, minWidth: 0, userSelect: 'text', cursor: 'text' }}
                        >
                          {ex.user.content}
                        </Text>
                        <Text size="xs" c="dimmed" style={{ flexShrink: 0 }}>
                          {new Date(ex.user.ts).toLocaleTimeString()}
                        </Text>
                        {/* Applied is always visible in the header; the header
                            Apply button only stands in while the exchange is
                            folded — unfolded, the Apply lives inside the
                            actions box next to the plan it applies. Both
                            states render the same button (size, icon, shape)
                            so nothing shifts when a plan is applied — only
                            color and clickability change. */}
                        {applicable && (isApplied || !isOpen) && (
                          <Tooltip
                            label={
                              isApplied
                                ? 'This plan is currently applied'
                                : appliedId
                                  ? 'Apply this plan (replaces the currently applied one)'
                                  : 'Apply this plan to the dashboard'
                            }
                          >
                            <Button
                              size="compact-xs"
                              variant="light"
                              color={isApplied ? 'teal' : AI_COLOR}
                              style={{
                                flexShrink: 0,
                                ...(isApplied ? { cursor: 'default' as const } : {}),
                              }}
                              leftSection={<Icon icon="material-symbols:check" width={12} />}
                              onClick={isApplied ? undefined : applyExchange}
                            >
                              {isApplied ? 'Applied' : 'Apply'}
                            </Button>
                          </Tooltip>
                        )}
                        <Tooltip label="Remove this exchange">
                          <ActionIcon
                            size="sm"
                            variant="subtle"
                            color="gray"
                            aria-label="Remove exchange"
                            style={{ flexShrink: 0 }}
                            onClick={() => {
                              removeMessages(
                                dashboardId,
                                [ex.user.id, a?.id].filter((x): x is string => Boolean(x)),
                              );
                              if (isApplied) setAppliedId(null);
                            }}
                          >
                            <Icon icon="material-symbols:close" width={14} />
                          </ActionIcon>
                        </Tooltip>
                      </Group>

                      <Collapse in={isOpen}>
                        <Stack gap={6} mt={6} pl={22}>
                          {a?.content && <MarkdownLite text={a.content} />}
                          {a && !a.content && !session.pending && (
                            <Text size="xs" c="dimmed" fs="italic">
                              The run ended without an answer — check the execution
                              trace below for the failing step.
                            </Text>
                          )}
                          {a?.steps && a.steps.length > 0 && <ExecutionTrace steps={a.steps} />}
                          {/* A read-only reply never gets an actions surface at
                              all: the server has already stripped them, and
                              rendering an empty preview would imply the model
                              simply had nothing to propose. Unfolded, the plan
                              and its Apply share one box; folded, a compact
                              Apply stands in on the header row. */}
                          {a?.result?.actions && a.result.mode !== 'analyze' && (
                            <ActionsPreview
                              actions={a.result.actions}
                              resolved={a.result.resolved_filters ?? []}
                              applied={isApplied}
                              onApply={applicable ? () => applyExchange() : undefined}
                              applyTooltip={
                                appliedId && !isApplied
                                  ? 'Replaces the currently applied plan'
                                  : undefined
                              }
                            />
                          )}
                          {(a?.result?.warnings?.length ?? 0) > 0 && (
                            <Stack gap={2}>
                              {a?.result?.warnings?.map((w, i) => (
                                <Text key={i} size="xs" c="dimmed">
                                  {w}
                                </Text>
                              ))}
                            </Stack>
                          )}
                        </Stack>
                      </Collapse>
                    </Paper>
                  );
                })}
              </Stack>
            </ScrollArea.Autosize>
        )}

        {modelName && (
          <Text size="xs" c="dimmed" data-testid="ai-model-line">
            Answers by {modelName}
          </Text>
        )}
        </Stack>
        </Collapse>
      </Stack>

      <AIAnalysisModal
        dashboardId={dashboardId}
        opened={analysisOpen}
        onClose={() => {
          setAnalysisOpen(false);
          setAnalysisReportId(null);
        }}
        initialReportId={analysisReportId}
        activeFilters={activeFilters}
        onOpenComponent={onOpenComponent}
        onApplyFilters={onApplyFilters}
        canApplyFilters={canApplyFilters}
        onOpenThread={onOpenThread}
      />
    </Paper>
    );
  };

  return agentsEnabled ? (
    <AgentTeamController dashboardId={dashboardId} question={prompt} routeEnabled={hasCreds && deep}>
      {render}
    </AgentTeamController>
  ) : (
    render(null)
  );
};

export default AIAnalyzePanel;
