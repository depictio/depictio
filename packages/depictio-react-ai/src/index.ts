/**
 * Public surface of depictio-react-ai.
 */

// The one AI affordance icon (star) — hosts reuse it for their own AI
// entry points (menus, builder buttons) so the cue stays uniform.
export { AI_COLOR, AI_ICON, aiColorVar } from './icons';

// Components
export { default as AIAnalyzePanel } from './components/AIAnalyzePanel';
export { default as AIKeySection } from './components/AIKeySection';
export { default as ActionsPreview } from './components/ActionsPreview';
export type { ApplyActionsPayload } from './components/ActionsPreview';
export { default as AIAnalysisModal } from './components/AIAnalysisModal';
export { default as AIDraftBanner, formatGeneratedAt } from './components/AIDraftBanner';
export { default as DraftReviewPanel } from './components/DraftReviewPanel';
export type {
  DraftReviewPanelProps,
  DraftReviewSection,
  DraftTile,
} from './components/DraftReviewPanel';
export { default as ExecutionTrace } from './components/ExecutionTrace';
export { default as AgentRunTrace, VerdictBadge, VERDICT_COLOR } from './components/AgentRunTrace';
export {
  default as AgentTeamPanel,
  AgentTeamController,
  composeTeamOptions,
} from './components/AgentTeamPanel';
export type { AgentTeamApi } from './components/AgentTeamPanel';
export { default as AgentTeamProgress } from './components/AgentTeamProgress';
export {
  advanceStageTimes,
  countVerdicts,
  deriveProgressSteps,
  deriveRunOutcome,
  formatElapsed,
  formatUsd,
  overallVerdictLine,
  verdictSummary,
} from './agentProgress';
export type {
  ProgressStep,
  ProgressStepState,
  RunOutcome,
  StageTimes,
  StoppedBy,
} from './agentProgress';
export {
  agentTitle,
  cleanToolError,
  describeToolCall,
  EMPTY_NAMES,
  humanizeIds,
} from './agentNames';
export type { NameLookup } from './agentNames';
export {
  runStatusVisual,
  stageVisual,
  verdictVisual,
  VERDICT_VISUALS,
} from './agentVisuals';
export { useDashboardNames } from './useDashboardNames';
export { default as GenerationHistory } from './components/GenerationHistory';
export type { GenerationHistoryProps } from './components/GenerationHistory';
export { default as GenerateDashboardPanel } from './components/GenerateDashboardPanel';
export type {
  GenerateDataCollection,
  GenerateJoinInfo,
  GenerateProjectOption,
} from './components/GenerateDashboardPanel';
export { default as GenerationProgress } from './components/GenerationProgress';
export type { GenerationProgressProps } from './components/GenerationProgress';

export {
  cancelAgentRun,
  fetchAgentProfiles,
  fetchAgentRun,
  fetchAgentRuns,
  parseSSEFrame,
  routeAgentRun,
  splitSSEFrames,
  streamAgentRun,
  componentFromPrompt,
  fetchGenerations,
  getAIHealth,
  getAnalyses,
  promoteGeneratedDashboard,
  resolveFilters,
  reviewComponent,
  streamAnalyze,
  streamGenerateDashboard,
  streamPost,
  streamRegenerateComponent,
  streamRegenerateSection,
  suggestComponents,
} from './api';
export type {
  AgentRunStreamHandlers,
  AIHealth,
  AIStreamHandlers,
  AnalyzeStreamHandlers,
  SSEFrame,
} from './api';

export {
  acceptableThreads,
  agentRunId,
  agentRunLabel,
  agentRunToTrace,
  EMPTY_AGENT_TRACE,
  filterThreads,
  findingThreadIds,
  laneVerdicts,
  reduceAgentRunEvent,
  runIdsOf,
  splitAgentId,
  threadRunId,
  threadVerdicts,
  traceReportId,
} from './agentRuns';
export type {
  AgentLane,
  AgentRunTraceState,
  ThreadFilter,
  TraceFinding,
  TraceThread,
  TraceToolCall,
  TraceVerdict,
} from './agentRuns';
export { useAgentProfiles, useAgentRoute, useAgentRun } from './useAgentTeam';
export type { AgentRouteState, AgentRunOptions } from './useAgentTeam';

export { useAISession, useAIStore } from './store';
export type { AIChatMessage, AISession } from './store';

export {
  GENERATE_DASHBOARD_SESSION_ID,
  useAIHealth,
  useAnalysisReport,
  useAnalyze,
  useComponentFromPrompt,
  useGenerateDashboard,
  useGenerationRun,
  useRegenerateComponent,
  useResolveFilters,
  useSuggestComponents,
} from './hooks';
export type {
  AnalysisRunState,
  GenerateDashboardRunOptions,
  GenerateDashboardRunState,
  GenerationRun,
  GenerationRunSummary,
  RegenerateRunState,
  RunSpend,
} from './hooks';

export type {
  AgentEvidenceRef,
  AgentFindingFilter,
  AgentFindingLocation,
  AgentFindingRecord,
  AgentProfile,
  AgentRecord,
  AgentReportEvidence,
  AgentReportFinding,
  AgentRouteRequest,
  AgentRouteResponse,
  AgentRouting,
  AgentRun,
  AgentRunBudget,
  AgentRunEvent,
  AgentRunEventType,
  AgentRunOutputs,
  AgentRunRequest,
  AgentRunStatus,
  AgentRunSummary,
  AgentStatus,
  AgentTeamMember,
  AgentToolCallRecord,
  AgentVerdict,
  ReportAgentInfo,
  AIComponentChecks,
  AIGenerationInfo,
  AISectionRationale,
  AIStreamEvent,
  AIStreamEventType,
  AnalysesResponse,
  AnalysisReport,
  AnalysisResult,
  AnalyzeMode,
  AnalyzeRequest,
  BudgetSpent,
  BudgetTick,
  Finding,
  CheckLayer,
  CheckStatus,
  ComponentCheck,
  RecordedCheck,
  ComponentFromPromptRequest,
  ComponentFromPromptResponse,
  ComponentSuggestion,
  ComponentType,
  DashboardActions,
  DashboardPlan,
  ExecutionStep,
  FigureMutation,
  FilterAction,
  FilterProposal,
  GenerateDashboardRequest,
  GeneratedComponentEvent,
  GeneratedDashboardEvent,
  GenerationCounts,
  GenerationSummary,
  PlannedComponent,
  PlannedSection,
  PromoteGeneratedDashboardResponse,
  RegenerateRequest,
  RegeneratedComponentsEvent,
  ResolveFiltersRequest,
  ResolveFiltersResponse,
  ResolvedFilter,
  ReviewComponentRequest,
  ReviewComponentResponse,
  RoutedCollection,
  RoutingInfo,
  SuggestComponentsRequest,
  SuggestComponentsResponse,
  ThresholdSpec,
} from './types';
