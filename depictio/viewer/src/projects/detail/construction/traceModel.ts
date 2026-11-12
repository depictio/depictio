import type {
  AgentCall,
  ComponentFiche,
  Decision,
  StepRecord,
  TraceArtefact,
} from 'depictio-react-core';

import { DECISION_REVIEW_BELOW, makeFicheResolver, modelLabel } from './tracePure';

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

// ---------------------------------------------------------------------------
// The story of each tab: what the catalog offered, what the AI added, what
// ended on the dashboard, and when the decision model arbitrated.
//
// All of it is read from the trace the run already wrote: the `figures` step
// (the composer's rules per tab), the `figure_design` step (one LLM call per
// tab, Jev's duels) and the fiches. Pure functions, no React.
// ---------------------------------------------------------------------------

/** One figure a duel was about. */
export interface DuelCandidate {
  /** The option as the decision model was shown it: "Title (kind, collection)". */
  label: string;
  /** The title alone, the label without its trailing "(kind, collection)". */
  title: string;
  /** The fiche the label stands for, when it can be matched by title. */
  tag?: string;
  /** Proposed by the AI (else it comes from the catalog). */
  byAi: boolean;
  /** The probability the decision model gave it, when it gave one. */
  probability?: number;
}

/** A question put to the decision model among several figures. */
export interface Duel {
  tab: string;
  /** Plain words: "Which figure should lead the Genome tab?". */
  question: string;
  candidates: DuelCandidate[];
  winnerTag?: string;
  winnerLabel?: string;
  confidence?: number;
  /** Below this confidence the model's answer is not used. */
  floor: number;
  /** 'jev' when the model was sure enough; 'unsure' when the AI's own order stood. */
  decided: 'jev' | 'unsure';
}

/** A figure the AI proposed that never reached the dashboard (no fiche exists for it). */
export interface RejectedProposal {
  label: string;
  reason: string;
}

export interface TabStory {
  tab: string;
  question: string;
  /** What the catalog offered, set aside ones included. */
  catalog: string[];
  /** What the AI proposed, set aside ones included. */
  ai: string[];
  /** On the dashboard: the lead first, folded ones last. */
  onDashboard: string[];
  lead?: string;
  /** Why the AI proposed nothing, in its own words. */
  aiWhy?: string;
  rejected: RejectedProposal[];
  duels: Duel[];
  /** One sentence for the card's header. */
  summary: string;
}

const FIGURE_TYPES = new Set(['figure', 'advanced_viz']);

/** A figure-like component: the plots a tab is about, not its cards, tables and filters. */
export const isFigureLike = (f: ComponentFiche): boolean => FIGURE_TYPES.has(f.component_type);

const asRecord = (v: unknown): Record<string, unknown> | null =>
  v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : null;

const strings = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [];

const pct = (x: number): number => Math.round(x * 100);

const capitalise = (s: string): string => (s ? s[0].toUpperCase() + s.slice(1) : s);

/** The text with exactly one final full stop (or ? / !). */
const sentence = (s: string): string => {
  const t = s.trim().replace(/\s+/g, ' ');
  return /[.!?]$/.test(t) ? t : `${t}.`;
};

const firstSentence = (s: string, max = 170): string => {
  const first = s.trim().split(/(?<=[.!?])\s+/)[0] ?? '';
  return first.length > max ? `${first.slice(0, max - 1).trimEnd()}…` : first;
};

/** The JSON object of a model answer, tolerating a code fence around it. */
function parseAnswer(text?: string): Record<string, unknown> | null {
  const t = (text ?? '').trim();
  if (!t) return null;
  const body = t.replace(/^```(?:json)?\s*/i, '').replace(/```\s*$/, '');
  try {
    return asRecord(JSON.parse(body));
  } catch {
    const why = /"why"\s*:\s*"((?:[^"\\]|\\.)*)"/.exec(body);
    if (!why) return null;
    try {
      return { why: JSON.parse(`"${why[1]}"`) as string, proposals: /"proposals"\s*:\s*\[\s*\]/.test(body) ? [] : undefined };
    } catch {
      return null;
    }
  }
}

interface FigureSet {
  question: string;
  kept: string[];
  dropped: string[];
}

interface Design {
  /** The figure_design step ran (else nothing was proposed by the AI). */
  designed: boolean;
  /** The composer's per-tab outcome, from the `figures` step. */
  figures: Map<string, FigureSet>;
  /** AI tags per tab, in the order they were proposed. */
  aiByTab: Map<string, string[]>;
  aiTags: Set<string>;
  /** The model that proposed each AI tag. */
  aiModel: Map<string, string | null>;
  aiWhy: Map<string, string>;
  rejected: Map<string, RejectedProposal[]>;
  duels: Duel[];
}

const designCache = new WeakMap<TraceIndex, Design>();

const TAB_OF_ROLE = /^figures of (.+)$/;

function readFigureSets(index: TraceIndex): Map<string, FigureSet> {
  const out = new Map<string, FigureSet>();
  const step = index.steps.find((s) => s.step === 'figures');
  for (const [tab, raw] of Object.entries(step?.outputs ?? {})) {
    const r = asRecord(raw);
    if (!r) continue;
    out.set(tab, {
      question: typeof r.question === 'string' ? r.question : '',
      kept: strings(r.kept),
      dropped: strings(r.dropped),
    });
  }
  return out;
}

const labelTitle = (label: string): string => {
  const i = label.lastIndexOf(' (');
  return (i > 0 ? label.slice(0, i) : label).trim();
};

const parseConfidence = (d: Decision): number | undefined => {
  if (typeof d.confidence === 'number') return d.confidence;
  const m = /unsure \((\d*\.?\d+)/.exec(d.reason ?? '');
  return m ? Number(m[1]) : undefined;
};

function designOf(index: TraceIndex): Design {
  const cached = designCache.get(index);
  if (cached) return cached;

  const design: Design = {
    designed: false,
    figures: readFigureSets(index),
    aiByTab: new Map(),
    aiTags: new Set(),
    aiModel: new Map(),
    aiWhy: new Map(),
    rejected: new Map(),
    duels: [],
  };
  const addAi = (tab: string, tag: string, model?: string | null): void => {
    const list = design.aiByTab.get(tab) ?? [];
    if (!list.includes(tag)) list.push(tag);
    design.aiByTab.set(tab, list);
    design.aiTags.add(tag);
    if (!design.aiModel.get(tag)) design.aiModel.set(tag, model ?? null);
  };

  index.steps.forEach((step, si) => {
    if (step.step !== 'figure_design') return;
    design.designed = true;
    const tagOf = index.tagOfStep[si];
    const outputs = step.outputs ?? {};

    // The designer's calls: the tags they proposed and, for an empty answer, why.
    for (const call of step.calls ?? []) {
      if (call.agent === 'jev') continue;
      const roleTab = TAB_OF_ROLE.exec(call.role)?.[1];
      const tags = callComponentTags(call, tagOf);
      for (const tag of tags) addAi(roleTab ?? index.byTag.get(tag)?.tab ?? '', tag, call.model);
      const answer = parseAnswer(call.response);
      const proposals = answer?.proposals;
      const why = typeof answer?.why === 'string' ? answer.why.trim() : '';
      if (roleTab && why && tags.length === 0 && (!Array.isArray(proposals) || proposals.length === 0)) {
        design.aiWhy.set(roleTab, why);
      }
    }

    // What the step kept per tab, for a trace whose calls name no components.
    for (const [tab, tags] of Object.entries(asRecord(outputs.kept) ?? {})) {
      for (const id of strings(tags)) {
        const tag = tagOf(id);
        if (tag) addAi(tab, tag);
      }
    }

    // Proposals that never became a component.
    for (const key of ['dropped_locally', 'rejected_by_server']) {
      const rows = outputs[key];
      if (!Array.isArray(rows)) continue;
      for (const raw of rows) {
        const r = asRecord(raw);
        if (!r || typeof r.tab !== 'string') continue;
        const label = typeof r.figure === 'string' ? r.figure : 'a figure';
        const list = design.rejected.get(r.tab) ?? [];
        list.push({
          label: index.byTag.get(tagOf(label) ?? '')?.title ?? label,
          reason: typeof r.reason === 'string' ? r.reason : '',
        });
        design.rejected.set(r.tab, list);
      }
    }
  });

  design.duels = readDuels(index, design);
  designCache.set(index, design);
  return design;
}

function readDuels(index: TraceIndex, design: Design): Duel[] {
  const duels: Duel[] = [];
  const seen = new Set<string>();
  index.steps.forEach((step, si) => {
    if (step.step !== 'figure_design') return;
    const tagOf = index.tagOfStep[si];
    const cfg = asRecord(asRecord(step.inputs)?.config);
    const configFloor = typeof cfg?.jev_min_confidence === 'number' ? cfg.jev_min_confidence : undefined;
    for (const d of step.decisions ?? []) {
      const options = d.options ?? [];
      if (d.step !== 'figure' || options.length < 2 || (d.by !== 'jev' && d.by !== 'llm')) continue;
      const subject = tagOf(d.subject) ?? undefined;
      const tab =
        (subject && index.byTag.get(subject)?.tab) ||
        [...design.aiByTab.entries()].find(([, tags]) => subject && tags.includes(subject))?.[0];
      if (!tab) continue;
      const key = `${tab}|${options.join('|')}`;
      if (seen.has(key)) continue;
      seen.add(key);

      const used = new Set<string>();
      const candidates: DuelCandidate[] = options.map((label) => {
        const title = labelTitle(label);
        const inTab = index.fiches.filter((f) => f.tab === tab && f.title === title && !used.has(f.tag));
        const match = inTab.find(isFigureLike) ?? inTab[0];
        if (match) used.add(match.tag);
        return {
          label,
          title,
          tag: match?.tag,
          byAi: match ? design.aiTags.has(match.tag) : false,
          probability: d.probabilities?.[label],
        };
      });
      const answered = candidates.find((c) => c.label === d.answer);
      const winner = answered ?? candidates.find((c) => c.tag && c.tag === subject);
      const confidence = parseConfidence(d);
      const floorText = /(\d*\.?\d+)\s+floor/.exec(d.reason ?? '');
      const floor = configFloor ?? (floorText ? Number(floorText[1]) : DECISION_REVIEW_BELOW);
      duels.push({
        tab,
        question: `Which figure should lead the ${tab} tab?`,
        candidates,
        winnerTag: winner?.tag ?? subject,
        winnerLabel: winner?.label,
        confidence,
        floor,
        decided: d.by === 'jev' && (confidence == null || confidence >= floor) ? 'jev' : 'unsure',
      });
    }
  });
  return duels;
}

/** Every time the decision model was asked to arbitrate between figures. */
export const duels = (index: TraceIndex): Duel[] => designOf(index).duels;

const ORDER: Record<string, number> = { lead: 0, folded: 2, dropped: 3 };
const rank = (f: ComponentFiche | undefined): number => ORDER[f?.status ?? 'kept'] ?? 1;

const sortedByRank = (tags: string[], index: TraceIndex): string[] =>
  tags
    .map((tag, i) => ({ tag, i, r: rank(index.byTag.get(tag)) }))
    .sort((a, b) => a.r - b.r || a.i - b.i)
    .map((x) => x.tag);

const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

/** The tab's question: the lead's, else the first fiche that carries one (the fill refreshes them). */
function questionOf(fiches: ComponentFiche[], fallback: string): string {
  const lead = fiches.find((f) => f.status === 'lead' && f.question);
  return (lead ?? fiches.find((f) => f.question))?.question ?? fallback;
}

function summaryOf(story: Omit<TabStory, 'summary'>, index: TraceIndex, design: Design): string {
  const parts: string[] = [];
  const kept = story.ai.filter((t) => index.byTag.get(t)?.status !== 'dropped').length;
  if (!design.designed) {
    parts.push(`Composed from the catalog: ${plural(story.onDashboard.length, 'figure')}.`);
  } else if (story.ai.length === 0) {
    parts.push(
      story.aiWhy ? `The AI added nothing: ${firstSentence(story.aiWhy)}` : 'The AI added nothing.',
    );
  } else {
    const outcome = kept === story.ai.length ? 'all kept' : kept === 0 ? 'none kept' : `${kept} kept`;
    parts.push(`The AI proposed ${plural(story.ai.length, 'figure')}, ${outcome}.`);
  }
  for (const duel of story.duels) {
    const title = (tag?: string) => (tag && index.byTag.get(tag)?.title) || 'a figure';
    if (duel.decided === 'unsure') {
      parts.push(
        `Jev was unsure${duel.confidence != null ? ` (${pct(duel.confidence)}%)` : ''}, so the AI's own order stood.`,
      );
      continue;
    }
    const winner = duel.candidates.find((c) => c.label === duel.winnerLabel);
    const runnerUp = duel.candidates
      .filter((c) => c !== winner && (c.probability ?? 0) > 0)
      .sort((a, b) => (b.probability ?? 0) - (a.probability ?? 0))[0];
    const others = duel.candidates.length - 1;
    parts.push(
      `Jev preferred ${winner?.title ?? title(duel.winnerTag)} to ${
        runnerUp ? runnerUp.title : `${others} other candidate${others === 1 ? '' : 's'}`
      }.`,
    );
  }
  return parts.join(' ');
}

/**
 * One story per dashboard tab that holds figures, in dashboard order (the order
 * the fiches first name the tabs). A tab with no figure, the overview, is left out.
 */
export function tabStories(index: TraceIndex): TabStory[] {
  const design = designOf(index);
  const tabs = [...new Set(index.fiches.map((f) => f.tab))];
  const stories: TabStory[] = [];
  for (const tab of tabs) {
    const here = index.fiches.filter((f) => f.tab === tab);
    const set = design.figures.get(tab);
    const named = new Set([...(set?.kept ?? []), ...(set?.dropped ?? [])]);
    const aiTags = (design.aiByTab.get(tab) ?? []).filter((t) => index.byTag.has(t));
    const aiSet = new Set(aiTags);
    // Figures the composer ruled on; without a `figures` step, every figure.
    const figures = here.filter(
      (f) =>
        isFigureLike(f) &&
        (design.figures.size === 0 ||
          ['lead', 'kept', 'folded', 'dropped'].includes(f.status ?? '') ||
          named.has(f.tag) ||
          aiSet.has(f.tag)),
    );
    if (figures.length === 0) continue;
    const tags = figures.map((f) => f.tag);
    const onDashboard = sortedByRank(
      tags.filter((t) => index.byTag.get(t)?.status !== 'dropped'),
      index,
    );
    const base = {
      tab,
      question: questionOf(here, set?.question ?? ''),
      catalog: sortedByRank(
        tags.filter((t) => !aiSet.has(t)),
        index,
      ),
      ai: aiTags,
      onDashboard,
      lead: onDashboard.find((t) => index.byTag.get(t)?.status === 'lead'),
      aiWhy: aiTags.length === 0 ? design.aiWhy.get(tab) : undefined,
      rejected: design.rejected.get(tab) ?? [],
      duels: design.duels.filter((d) => d.tab === tab),
    };
    stories.push({ ...base, summary: summaryOf(base, index, design) });
  }
  return stories;
}

/** The composer's own ruling on a component (`figures` step), else the fiche's copy of it. */
function ruleDecision(index: TraceIndex, tag: string): Decision | undefined {
  for (let i = 0; i < index.steps.length; i += 1) {
    if (index.steps[i].step !== 'figures') continue;
    const found = (index.steps[i].decisions ?? []).find((d) => index.tagOfStep[i](d.subject) === tag);
    if (found) return found;
  }
  return (index.byTag.get(tag)?.decisions ?? []).find((d) => d.step === 'figure');
}

/**
 * How a component got where it is, in one plain sentence: who proposed it, who
 * put it first, or which rule placed it.
 */
export function howItGotHere(index: TraceIndex, tag: string): string {
  const f = index.byTag.get(tag);
  if (!f) return '';
  const design = designOf(index);
  const where = f.section ? `${f.tab} › ${f.section}` : f.tab;
  const rule = ruleDecision(index, tag);
  const reason = (rule?.reason ?? (f.status === 'dropped' ? f.interest : '') ?? '').trim();

  if (design.aiTags.has(tag)) {
    let s = `Proposed by ${modelLabel(design.aiModel.get(tag)) || 'the AI'} for the ${f.tab} tab`;
    const duel = design.duels.find((d) => d.candidates.some((c) => c.tag === tag));
    const conf = duel?.confidence != null ? ` (${pct(duel.confidence)}%)` : '';
    if (duel?.decided === 'jev') {
      const others = duel.candidates.length - 1;
      const against = `against ${others} other candidate${others === 1 ? '' : 's'}`;
      s +=
        duel.winnerTag === tag
          ? `, put first by Jev${conf} ${against}`
          : `, weighed by Jev${conf} ${against} but not chosen to lead`;
    } else if (duel) {
      s += `, where Jev was unsure${conf}, so the AI's own order stood`;
    } else if (f.status === 'dropped' && reason) {
      s += `, then set aside: ${reason}`;
    }
    if (f.collection) s += `; drawn on ${f.collection}`;
    return sentence(s);
  }

  if (f.status === 'dropped') {
    return sentence(`Set aside by the composer's rules in ${f.tab}${reason ? `: ${reason}` : ''}`);
  }
  if (rule && rule.by === 'rule') {
    const verb = f.status === 'lead' ? 'Chosen by the composer\'s rules to lead' : 'Placed by the composer\'s rules in';
    return sentence(`${verb} ${where}${rule.reason ? `: ${rule.reason}` : ''}`);
  }
  const att = index.attribution.get(tag);
  if (att && att.engine !== 'rule') return sentence(`${capitalise(att.label)} in ${where}`);
  return sentence(`Placed by the composer's rules in ${where}`);
}

/** The run's headline numbers, from the trace alone. */
export interface RunNumbers {
  steps: number;
  calls: number;
  /** Texts the LLM wrote (the fill step's slots). */
  texts: number;
  cost: number;
  timeMs: number;
}

export function runNumbers(steps: StepRecord[]): RunNumbers {
  const calls = steps.flatMap((s) => s.calls ?? []);
  const fill = steps.find((s) => s.step === 'fill');
  const filled = fill?.outputs?.filled;
  return {
    steps: steps.length,
    calls: calls.length,
    texts:
      typeof filled === 'number'
        ? filled
        : (fill?.calls ?? []).reduce((n, c) => n + (c.filled?.length ?? 0), 0),
    cost: calls.reduce((sum, c) => sum + (c.cost_usd ?? 0), 0),
    timeMs: steps.reduce((sum, s) => sum + (s.duration_ms ?? 0), 0),
  };
}

/** Why a figure was set aside or folded, in the composer's words ("" when it says nothing). */
export function ruleReason(index: TraceIndex, tag: string): string {
  const f = index.byTag.get(tag);
  const reason = ruleDecision(index, tag)?.reason ?? (f?.status === 'dropped' ? f.interest : '');
  return (reason ?? '').trim();
}
