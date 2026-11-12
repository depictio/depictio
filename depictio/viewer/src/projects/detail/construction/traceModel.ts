import type {
  AgentCall,
  ComponentFiche,
  Decision,
  StepRecord,
  TraceArtefact,
} from 'depictio-react-core';

import { makeFicheResolver, modelLabel } from './shared';

// ---------------------------------------------------------------------------
// Joining the trace to the components it is about.
//
// The trace names components three ways: by tag (`AgentCall.components`, a
// fiche's `tag`), by slot id ("overview.key_figure.1", what `filled`, the
// decisions and the diff artefacts carry), and, for a text slot of a tab, by a
// path with the tag in the middle ("tab.<slug>.<tag>.<field>"). Everything here
// turns the second and third into the first.
// ---------------------------------------------------------------------------

/** Who put a component where it is, as the badge says it. */
export interface Attribution {
  /** The engine key, for the badge's colour. */
  engine: string;
  /** "written by Sonnet 5.5", "chosen by Jev (0.82)", "rule". */
  label: string;
}

export const RULE_ATTRIBUTION: Attribution = { engine: 'rule', label: 'rule' };

const MODEL_ENGINES = new Set(['jev', 'llm', 'subagent', 'user']);

const withConfidence = (label: string, confidence?: number | null): string =>
  confidence != null ? `${label} (${confidence.toFixed(2)})` : label;

function engineAttribution(
  engine: string,
  model: string | null | undefined,
  confidence: number | null | undefined,
): Attribution {
  switch (engine) {
    case 'llm':
    case 'subagent':
      return { engine, label: `written by ${modelLabel(model) || 'an LLM'}` };
    case 'jev':
      return { engine, label: withConfidence('chosen by Jev', confidence) };
    case 'user':
      return { engine, label: 'chosen by a person' };
    case 'default':
      return { engine, label: 'default kept' };
    default:
      return RULE_ATTRIBUTION;
  }
}

export const decisionAttribution = (d: Decision, call?: AgentCall): Attribution =>
  engineAttribution(d.by, d.model ?? call?.model, d.confidence);

export const callAttribution = (c: AgentCall): Attribution =>
  engineAttribution(c.agent, c.model, c.confidence);

// ---------------------------------------------------------------------------
// Slot id -> fiche tag
// ---------------------------------------------------------------------------

const norm = (s: string): string => s.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '');

/** "tab.<slug>.<tag>.<field>" -> "<tag>"; the tag may itself hold dots. */
function middleSegment(id: string): string | null {
  const parts = id.split('.');
  return parts[0] === 'tab' && parts.length >= 4 ? parts.slice(2, -1).join('.') : null;
}

export type TagOf = (id: string) => string | null;

/**
 * The fiche tag an id stands for, in the context of one step: a tag as it is,
 * a slot the step's diffs name a tag for (`before.tag` of a key-figure card),
 * the middle segment of a tab text path, then the dotted-prefix match.
 */
export function makeTagOf(fiches: ComponentFiche[], step?: StepRecord): TagOf {
  const tags = new Set(fiches.map((f) => f.tag));
  const resolve = makeFicheResolver(fiches);
  const viaDiff = new Map<string, string>();
  for (const a of step?.artefacts ?? []) {
    if (a.kind !== 'diff') continue;
    const tag = (a.before as { tag?: unknown } | null | undefined)?.tag;
    const found = typeof tag === 'string' ? resolve(tag) : null;
    if (found) viaDiff.set(a.subject, found);
  }
  return (id) => {
    if (tags.has(id)) return id;
    const diffed = viaDiff.get(id);
    if (diffed) return diffed;
    const middle = middleSegment(id);
    const fromMiddle = middle ? resolve(middle) : null;
    return fromMiddle ?? resolve(id);
  };
}

const diffsOf = (step: StepRecord): TraceArtefact[] =>
  (step.artefacts ?? []).filter((a) => a.kind === 'diff');

/** The components a call wrote or chose: `components`, else what `filled` resolves to. */
export function callComponentTags(call: AgentCall, tagOf: TagOf): string[] {
  const out = new Set<string>();
  for (const t of call.components ?? []) {
    const tag = tagOf(t);
    if (tag) out.add(tag);
  }
  if (out.size === 0) {
    for (const id of call.filled ?? []) {
      const tag = tagOf(id);
      if (tag) out.add(tag);
    }
  }
  return [...out];
}

/** The diffs of one step that are about one component. */
export function componentDiffs(tag: string, step: StepRecord, tagOf: TagOf): TraceArtefact[] {
  return diffsOf(step).filter((a) => tagOf(a.subject) === tag);
}

/** The diffs of one step that are the tab's own fields (subtitle, intro...) of `tab`. */
export function tabDiffs(tab: string, step: StepRecord, tagOf: TagOf): TraceArtefact[] {
  const want = norm(tab);
  return diffsOf(step).filter((a) => {
    if (tagOf(a.subject)) return false;
    const parts = a.subject.split('.').map(norm);
    return parts[0] === want || (parts[0] === 'tab' && parts[1] === want);
  });
}

/** The diffs of one step that no component and no named tab claims. */
export function otherDiffs(step: StepRecord, tagOf: TagOf, tabs: string[]): TraceArtefact[] {
  const claimed = new Set(tabs.flatMap((t) => tabDiffs(t, step, tagOf)));
  return diffsOf(step).filter((a) => !tagOf(a.subject) && !claimed.has(a));
}

/** The attribution of one component within one step (and, when known, the call that wrote it). */
export function stepAttribution(
  tag: string,
  step: StepRecord,
  tagOf: TagOf,
  call?: AgentCall,
): Attribution {
  const rows = (step.decisions ?? []).filter((d) => tagOf(d.subject) === tag);
  // A decision a model took beats a fallback or a rule that preceded it.
  const decided = [...rows].reverse().find((d) => MODEL_ENGINES.has(d.by)) ?? rows[rows.length - 1];
  if (decided) return decisionAttribution(decided, call);
  return call ? callAttribution(call) : RULE_ATTRIBUTION;
}

// ---------------------------------------------------------------------------
// Rule-only steps: the components they kept
// ---------------------------------------------------------------------------

/** Steps whose outcome is a set of components worth seeing where it was decided. */
const STRIP_STEPS = new Set(['figures', 'figure_design', 'render_check']);
const KEPT_KEYS = new Set(['kept', 'lead', 'components', 'tags', 'chosen', 'added', 'designed', 'adopted']);

function collectKept(v: unknown, key: string, out: string[]): void {
  if (Array.isArray(v)) {
    if (KEPT_KEYS.has(key)) v.forEach((x) => typeof x === 'string' && out.push(x));
    return;
  }
  if (v && typeof v === 'object') {
    for (const [k, inner] of Object.entries(v)) collectKept(inner, k, out);
  }
}

/** The tags a figures / figure_design / render_check step kept or checked, on the dashboard only. */
export function stepKeptTags(step: StepRecord, fiches: ComponentFiche[], tagOf: TagOf): string[] {
  if (!STRIP_STEPS.has(step.step)) return [];
  const raw: string[] = [];
  collectKept(step.outputs ?? {}, '', raw);
  for (const d of step.decisions ?? []) if (d.step === 'figure') raw.push(d.subject);
  if (step.step === 'render_check') {
    for (const f of fiches) {
      if ((f.checks ?? []).some((c) => c.name.startsWith('renders'))) raw.push(f.tag);
    }
  }
  const dropped = new Set(fiches.filter((f) => f.status === 'dropped').map((f) => f.tag));
  const out = new Set<string>();
  for (const id of raw) {
    const tag = tagOf(id);
    if (tag && !dropped.has(tag)) out.add(tag);
  }
  return [...out];
}

// ---------------------------------------------------------------------------
// One index over the whole run
// ---------------------------------------------------------------------------

export interface TraceIndex {
  steps: StepRecord[];
  fiches: ComponentFiche[];
  byTag: Map<string, ComponentFiche>;
  /** `tagOf` for each step, same order as `steps`. */
  tagOfStep: TagOf[];
  /** Who put each component there: the last model to touch it, else a rule. */
  attribution: Map<string, Attribution>;
}

export function buildTraceIndex(steps: StepRecord[], fiches: ComponentFiche[]): TraceIndex {
  const tagOfStep = steps.map((s) => makeTagOf(fiches, s));
  const attribution = new Map<string, Attribution>();
  const set = (tag: string, att: Attribution): void => {
    const known = attribution.get(tag);
    if (!known || MODEL_ENGINES.has(att.engine) || !MODEL_ENGINES.has(known.engine)) {
      attribution.set(tag, att);
    }
  };
  steps.forEach((s, i) => {
    const tagOf = tagOfStep[i];
    for (const d of s.decisions ?? []) {
      const tag = tagOf(d.subject);
      if (tag) set(tag, decisionAttribution(d));
    }
    for (const c of s.calls ?? []) {
      for (const tag of callComponentTags(c, tagOf)) set(tag, stepAttribution(tag, s, tagOf, c));
    }
  });
  return { steps, fiches, byTag: new Map(fiches.map((f) => [f.tag, f])), tagOfStep, attribution };
}

/** Every call that wrote or chose a component, with where it sits in the run. */
export interface Producer {
  step: number;
  call: number;
  stepRecord: StepRecord;
  callRecord: AgentCall;
}

export function producersOf(index: TraceIndex, tag: string): Producer[] {
  const out: Producer[] = [];
  index.steps.forEach((s, i) =>
    (s.calls ?? []).forEach((c, j) => {
      if (callComponentTags(c, index.tagOfStep[i]).includes(tag)) {
        out.push({ step: i, call: j, stepRecord: s, callRecord: c });
      }
    }),
  );
  return out;
}
