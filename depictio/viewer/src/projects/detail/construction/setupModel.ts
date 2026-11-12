import { DECISION_REVIEW_BELOW, type RunTrace, type StepRecord } from 'depictio-react-core';

import { modelLabel, stepLabel } from './shared';

// ---------------------------------------------------------------------------
// What built this run: pipeline, template mode, and the models of each engine.
//
// A step may carry `inputs.config` (the server writes it on `fill` and
// `figure_design`): { llm_model, jev_model, jev_endpoint, jev_min_confidence,
// jev_enabled }. It wins over anything inferred from a model id.
// ---------------------------------------------------------------------------

export const PROVIDER_OPENROUTER = 'OpenRouter';
export const PROVIDER_REFRACT = 'Refract (EMBL)';

interface StepConfig {
  llm_model?: string;
  jev_model?: string;
  jev_endpoint?: string;
  jev_min_confidence?: number;
  jev_enabled?: boolean;
}

const str = (v: unknown): string | undefined =>
  typeof v === 'string' && v.trim() ? v.trim() : undefined;

function configOf(step: StepRecord): StepConfig | null {
  const raw = (step.inputs as { config?: unknown } | undefined)?.config;
  if (!raw || typeof raw !== 'object') return null;
  const c = raw as Record<string, unknown>;
  return {
    llm_model: str(c.llm_model),
    jev_model: str(c.jev_model),
    jev_endpoint: str(c.jev_endpoint),
    jev_min_confidence: typeof c.jev_min_confidence === 'number' ? c.jev_min_confidence : undefined,
    jev_enabled: typeof c.jev_enabled === 'boolean' ? c.jev_enabled : undefined,
  };
}

/** A gateway host ("openrouter.ai", "llm.example.org") as a provider name. */
export function providerFromHost(host: string): string {
  const h = host.toLowerCase();
  if (h.includes('openrouter')) return PROVIDER_OPENROUTER;
  if (h.includes('refract') || h.includes('embl')) return PROVIDER_REFRACT;
  return host.replace(/^https?:\/\//i, '').replace(/\/.*$/, '');
}

/** The provider a model id points at, or null when the id says nothing. */
export function providerFromModel(model?: string | null): string | null {
  const id = (model ?? '').trim().toLowerCase();
  if (!id) return null;
  if (id.startsWith('openrouter/') || id.startsWith('typesafe/')) return PROVIDER_OPENROUTER;
  if (
    id.startsWith('openai/zai-org/') ||
    id.startsWith('openai/deepseek-ai/') ||
    id.startsWith('zai-org/') ||
    id.startsWith('deepseek-ai/') ||
    id.includes('jev-systemone') ||
    /glm/.test(id) ||
    /deepseek/.test(id)
  ) {
    return PROVIDER_REFRACT;
  }
  return null;
}

export interface ModelUse {
  engine: 'llm' | 'jev';
  /** The raw model id ('' when the trace names none). */
  model: string;
  label: string;
  provider: string | null;
  /** Short names of the steps that used it. */
  steps: string[];
  calls: number;
  tokensIn: number;
  tokensOut: number;
  cost: number;
  /** Jev only: its decisions, how many reached the confidence floor, and the floor if known. */
  decisions: number;
  sure: number;
  floor: number | null;
}

export interface RunSetupInfo {
  pipeline: string;
  version: string;
  folder: string;
  templateMode: 'composed' | 'bundled' | null;
  templateId: string;
  templateNote: string;
  date: string;
  models: ModelUse[];
  ruleDecisions: number;
  /** Config says Jev was off for this run. */
  jevOff: boolean;
}

function readDate(run: Record<string, unknown>): string {
  for (const key of ['date', 'run_date', 'started_at', 'created_at', 'timestamp']) {
    const v = run[key];
    if (typeof v !== 'string' && typeof v !== 'number') continue;
    const d = new Date(v);
    if (!Number.isNaN(d.getTime())) {
      return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
    }
  }
  return '';
}

export function buildRunSetup(trace: RunTrace): RunSetupInfo {
  const steps = trace.steps ?? [];
  const run = (trace.run ?? {}) as Record<string, unknown>;
  const detect = steps.find((s) => s.step === 'detect');
  const template = steps.find((s) => s.step === 'template');
  const pick = (key: string): string =>
    str(run[key]) ??
    str((detect?.outputs as Record<string, unknown> | undefined)?.[key]) ??
    str((detect?.inputs as Record<string, unknown> | undefined)?.[key]) ??
    str((template?.inputs as Record<string, unknown> | undefined)?.[key]) ??
    '';

  let templateMode: RunSetupInfo['templateMode'] = null;
  if (template) {
    templateMode = /compos/i.test(template.summary ?? '') ? 'composed' : 'bundled';
  }
  const templateId =
    str((template?.outputs as Record<string, unknown> | undefined)?.template_id) ??
    str(run.template_id) ??
    '';

  const uses = new Map<string, ModelUse>();
  let ruleDecisions = 0;
  let jevOff = false;
  const useOf = (
    engine: 'llm' | 'jev',
    model: string,
    provider: string | null,
    floor: number | null,
  ): ModelUse => {
    const key = `${engine}|${model}`;
    let u = uses.get(key);
    if (!u) {
      u = {
        engine,
        model,
        label: modelLabel(model) || (engine === 'jev' ? 'Jev' : 'LLM'),
        provider,
        steps: [],
        calls: 0,
        tokensIn: 0,
        tokensOut: 0,
        cost: 0,
        decisions: 0,
        sure: 0,
        floor,
      };
      uses.set(key, u);
    }
    u.provider = u.provider ?? provider;
    u.floor = u.floor ?? floor;
    return u;
  };

  // The run's Jev, for a Jev decision recorded without a model id (the CLI's
  // figure placement copies the designer's verdict): it is the same model, and
  // giving it its own tile showed two decision models for one.
  const runJev =
    steps.flatMap((s) => s.calls ?? []).find((c) => c.agent === 'jev' && c.model)?.model ||
    steps.map((s) => configOf(s)?.jev_model).find(Boolean) ||
    '';

  for (const s of steps) {
    const cfg = configOf(s);
    if (cfg?.jev_enabled === false) jevOff = true;
    const floor = cfg?.jev_min_confidence ?? null;
    const jevProvider = (model: string): string | null =>
      cfg?.jev_endpoint ? providerFromHost(cfg.jev_endpoint) : providerFromModel(model);
    const name = stepLabel(s);
    const touch = (u: ModelUse): void => {
      if (!u.steps.includes(name)) u.steps.push(name);
    };

    for (const c of s.calls ?? []) {
      if (c.agent === 'jev') {
        const model = c.model || cfg?.jev_model || runJev;
        const u = useOf('jev', model, jevProvider(model), floor);
        u.calls += 1;
        u.tokensIn += c.tokens_in ?? 0;
        u.tokensOut += c.tokens_out ?? 0;
        u.cost += c.cost_usd ?? 0;
        touch(u);
      } else {
        const model = c.model ?? cfg?.llm_model ?? '';
        const u = useOf('llm', model, providerFromModel(model), null);
        u.calls += 1;
        u.tokensIn += c.tokens_in ?? 0;
        u.tokensOut += c.tokens_out ?? 0;
        u.cost += c.cost_usd ?? 0;
        touch(u);
      }
    }

    for (const d of s.decisions ?? []) {
      if (d.by === 'rule') ruleDecisions += 1;
      if (d.by !== 'jev') continue;
      const model = d.model || cfg?.jev_model || runJev;
      const u = useOf('jev', model, jevProvider(model), floor);
      u.decisions += 1;
      if (d.confidence == null || d.confidence >= (u.floor ?? DECISION_REVIEW_BELOW)) u.sure += 1;
      touch(u);
    }

    // A configured model that never answered is still part of the setup.
    if (cfg?.llm_model && ![...uses.values()].some((u) => u.engine === 'llm')) {
      touch(useOf('llm', cfg.llm_model, providerFromModel(cfg.llm_model), null));
    }
    if (cfg?.jev_model && cfg.jev_enabled !== false && ![...uses.values()].some((u) => u.engine === 'jev')) {
      touch(useOf('jev', cfg.jev_model, jevProvider(cfg.jev_model), floor));
    }
  }

  return {
    pipeline: pick('pipeline'),
    version: pick('version'),
    folder: pick('folder'),
    templateMode,
    templateId,
    templateNote: template?.summary ?? '',
    date: readDate(run),
    models: [...uses.values()],
    ruleDecisions,
    jevOff,
  };
}
