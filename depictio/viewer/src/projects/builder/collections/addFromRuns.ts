/**
 * "Add all as collections": one collection per file shape the runs hold,
 * each started the way a click on its file starts one (`newDcForm`, then the
 * server's suggestion, then its one-click `{sample}` wildcard), saved without
 * the form. Requests go one after the other; a shape whose suggestion fails
 * is skipped and named.
 */
import { builderMatch, builderReducer, builderSuggest, normalizeDcDraft } from 'depictio-react-core';
import type {
  BuilderAction,
  BuilderCapabilities,
  BuilderRootSpec,
  BuilderState,
  BuilderWorkflowState,
} from 'depictio-react-core';

import { applySuggestion, newDcForm, withPathWildcard } from './dcForm';

export interface RunsShapeToAdd {
  shape: string;
  /** A file of that shape, relative to the data root. */
  example: string;
}

export interface AddedFromRuns {
  /** The `dc/save` actions, in order, ready to dispatch. */
  actions: BuilderAction[];
  /** The tags they create. */
  tags: string[];
  /** Shapes left out, with why. */
  skipped: { shape: string; reason: string }[];
}

function holdsFile(state: BuilderState, file: string): boolean {
  return Object.values(state.claimed).some((files) => files.includes(file));
}

export async function collectionsFromShapes(
  root: BuilderRootSpec,
  state: BuilderState,
  workflow: BuilderWorkflowState,
  shapes: RunsShapeToAdd[],
  options: { remote: boolean; capabilities: BuilderCapabilities; signal?: AbortSignal },
): Promise<AddedFromRuns> {
  const { remote, capabilities, signal } = options;
  const out: AddedFromRuns = { actions: [], tags: [], skipped: [] };
  // The draft as it will be once the actions so far are in: tags stay unique.
  let working = state;
  const wf = { structure: workflow.structure, runs_regex: workflow.runs_regex };
  for (const { shape, example } of shapes) {
    if (signal?.aborted) break;
    // A collection added a moment ago already reads this file.
    if (holdsFile(working, example)) continue;
    try {
      const suggestion = await builderSuggest(root, example, [], { signal }, wf);
      if (suggestion.type === null || suggestion.large) {
        out.skipped.push({ shape, reason: suggestion.reason ?? (suggestion.large ? 'over 50 MB' : 'not a table') });
        continue;
      }
      let form = applySuggestion(working, newDcForm(working, example, workflow.id, capabilities), suggestion, capabilities);
      if (suggestion.path_wildcard) form = withPathWildcard(form, suggestion.path_wildcard);
      let files: string[] | undefined;
      let schema: Record<string, string> | null | undefined;
      try {
        const matched = await builderMatch(root, wf, normalizeDcDraft(form.dc, { remote, capabilities }), { signal });
        files = matched.files;
        schema = matched.schema;
      } catch {
        // Saved without its files: the tree shows them once the collection is opened.
      }
      const action: BuilderAction = { type: 'dc/save', workflowId: workflow.id, dc: form.dc, files, schema };
      const next = builderReducer(working, action);
      if (next === working) {
        out.skipped.push({ shape, reason: 'the draft refused it' });
        continue;
      }
      working = next;
      out.actions.push(action);
      out.tags.push(form.dc.tag);
    } catch (err) {
      if (signal?.aborted) break;
      out.skipped.push({ shape, reason: (err as Error).message || 'no suggestion' });
    }
  }
  return out;
}
