/**
 * Names instead of ids. The agent surfaces show what a run touched in the
 * words a reader knows (a figure's title, a data collection's tag, an agent's
 * role and topic) and never the 24-character ids behind them.
 *
 * No React here, so every rule is unit-tested in node.
 */

import type { AgentLane, TraceToolCall } from './agentRuns';
import type { AgentProfile } from './types';

/** What the surfaces resolve ids against. Every map is optional data: a
 *  lookup that finds nothing falls back to words, never to the id. */
export interface NameLookup {
  /** Figure / component titles by component index. */
  components: Record<string, string>;
  /** Data collection tags by data collection id. */
  dcs: Record<string, string>;
  /** Agent role and topic names by profile id (`analyst`, `qc`). */
  profiles: Record<string, string>;
}

export const EMPTY_NAMES: NameLookup = { components: {}, dcs: {}, profiles: {} };

/** `variant_calling` -> `Variant calling`. */
export function humanizeSlug(slug: string): string {
  const words = slug.replace(/[_\-.]+/g, ' ').trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : '';
}

const ROLE_WORDS: Record<string, string> = {
  analyst: 'Analyst',
  skeptic: 'Sceptic',
  annotator: 'Annotator',
  questioner: 'Questioner',
  reporter: 'Reporter',
};

export function profileNames(profiles: AgentProfile[]): Record<string, string> {
  const out: Record<string, string> = {};
  profiles.forEach((p) => {
    if (p.id && p.name) out[p.id] = p.name;
  });
  return out;
}

export function roleName(role: string | null | undefined, names: NameLookup = EMPTY_NAMES): string {
  if (!role) return 'Agent';
  return ROLE_WORDS[role] ?? names.profiles[role] ?? humanizeSlug(role);
}

/** An agent in words: `Analyst on quality control` for an analyst with the
 *  `qc` topic, the bare role for one without. */
export function agentTitle(
  role: string | null | undefined,
  topic: string | null | undefined,
  names: NameLookup = EMPTY_NAMES,
): string {
  const who = roleName(role, names);
  if (!topic) return who;
  const what = (names.profiles[topic] ?? humanizeSlug(topic)).toLowerCase();
  return `${who} on ${what}`;
}

const ID_PATTERN = /\b(?:[0-9a-f]{24}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b/gi;

/** A component's title, a data collection's tag, or null for an id nothing knows. */
export function nameOfId(id: string | null | undefined, names: NameLookup): string | null {
  if (!id) return null;
  return names.components[id] ?? names.dcs[id] ?? null;
}

/** Replaces the ids in free text that names know. An id nothing knows is
 *  left as it is: guessing a name would be worse than showing it. */
export function humanizeIds(text: string, names: NameLookup): string {
  if (!text) return text;
  return text.replace(ID_PATTERN, (id) => nameOfId(id, names) ?? id);
}

const argString = (args: unknown, key: string): string | null => {
  if (!args || typeof args !== 'object') return null;
  const v = (args as Record<string, unknown>)[key];
  return typeof v === 'string' && v ? v : null;
};

/** The data a tool call looked at, in words (a data collection tag or a
 *  figure's title), or null. */
export function callTarget(call: TraceToolCall, names: NameLookup): string | null {
  const dc = nameOfId(argString(call.args, 'dc_id'), names);
  if (dc) return dc;
  const component = nameOfId(argString(call.args, 'index'), names);
  if (component) return component;
  const tagInResult = /\bdc_tag:\s*([\w.\-]+)/.exec(call.summary ?? '');
  return tagInResult ? tagInResult[1] : null;
}

/** [while it runs, once done, takes a target, what it speaks of without one]
 *  for the tools a team calls most. */
const TOOL_VERBS: Record<string, [string, string, boolean, string]> = {
  query_data: ['Querying', 'Queried', true, 'the data'],
  get_component_data: ['Reading the data of', 'Read the data of', true, 'a figure'],
  describe_data_collection: ['Looking at', 'Looked at', true, 'a data collection'],
  get_component: ['Reading', 'Read', true, 'a figure'],
  create_annotation: ['Pinning a note on', 'Pinned a note on', true, 'a figure'],
  ask_question: ['Asking an open question about', 'Asked an open question about', true, 'the dashboard'],
  get_dashboard: ['Reading the dashboard', 'Read the dashboard', false, ''],
  list_dashboards: ['Listing the dashboards', 'Listed the dashboards', false, ''],
  list_projects: ['Listing the projects', 'Listed the projects', false, ''],
  list_threads: ['Reading existing notes', 'Read existing notes', false, ''],
  get_thread: ['Reading a note', 'Read a note', false, ''],
  reply: ['Replying to a note', 'Replied to a note', false, ''],
  create_report: ['Writing the report', 'Wrote the report', false, ''],
  update_report: ['Updating the report', 'Updated the report', false, ''],
  list_reports: ['Listing earlier reports', 'Listed earlier reports', false, ''],
  get_report: ['Reading a report', 'Read a report', false, ''],
};

/** A tool call as a short phrase: "Querying purple_drivers" while it runs,
 *  "Queried purple_drivers" once it has. Never an id. */
export function describeToolCall(
  call: TraceToolCall,
  names: NameLookup = EMPTY_NAMES,
  tense: 'now' | 'done' = 'now',
): string {
  const entry = TOOL_VERBS[call.tool];
  if (!entry) {
    const label = call.tool === '?' ? 'a tool' : humanizeSlug(call.tool).toLowerCase();
    return tense === 'now' ? `Running ${label}` : `Ran ${label}`;
  }
  const [now, done, takesTarget, fallback] = entry;
  const verb = tense === 'now' ? now : done;
  if (!takesTarget) return verb;
  return `${verb} ${callTarget(call, names) ?? fallback}`;
}

const MAX_ERROR_CHARS = 220;

function unescapeJsonString(raw: string): string {
  try {
    return JSON.parse(`"${raw}"`) as string;
  } catch {
    return raw.replace(/\\"/g, '"').replace(/\\n/g, ' ');
  }
}

const asSentence = (text: string): string => {
  const t = text.replace(/\s+/g, ' ').trim();
  const cut = t.length > MAX_ERROR_CHARS ? `${t.slice(0, MAX_ERROR_CHARS).trimEnd()}…` : t;
  return /[.!?…]$/.test(cut) ? cut : `${cut}.`;
};

/** A refused or failed call as one plain sentence. The server's text reads
 *  `error: Query failed: {"untrusted": "BlockedByPolicy: <why>"} Allowed
 *  form: ...`; this keeps the why and drops the wrapping and the hint. */
export function cleanToolError(raw: string | null | undefined): string {
  let text = (raw ?? '').trim().replace(/^error:\s*/i, '');
  // The reason sits inside the untrusted envelope; a cut summary may lack its closing quote.
  const wrapped = /"untrusted"\s*:\s*"((?:[^"\\]|\\.)*)/.exec(text);
  if (wrapped) text = unescapeJsonString(wrapped[1]);
  text = text.replace(/^Query failed:\s*/i, '').split(/\s+Allowed form:/)[0].trim();
  const blocked = /^BlockedByPolicy:?\s*(.*)$/is.exec(text);
  if (blocked) {
    const why = blocked[1].trim();
    return asSentence(why ? `The query was refused: ${why}` : 'The query was refused by the safety rules');
  }
  return asSentence(text ? `The call did not work: ${text}` : 'The call did not work');
}

/** The latest call of any lane in `lanes`, the one a "live" line speaks of. */
export function latestCall(lanes: AgentLane[]): TraceToolCall | null {
  for (let i = lanes.length - 1; i >= 0; i -= 1) {
    const calls = lanes[i].toolCalls;
    if (calls.length) return calls[calls.length - 1];
  }
  return null;
}
