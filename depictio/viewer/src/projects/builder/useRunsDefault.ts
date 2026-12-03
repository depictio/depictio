/**
 * The first workflow starts as "Sequencing runs" when the data root's first-level
 * folders look like runs (`run_2026-11-03`, `run_2026-11-10`...): the same reading
 * the structure field's "Detect" button does, done once for a draft nobody has
 * touched. With Flat, a file picked in a run would be scanned by its full path
 * (one file); read inside each run it matches every run.
 *
 * Never over the reader's choices: a draft restored from storage, a draft with
 * collections, a workflow that is not the plain flat one, or a template loaded
 * over it, are left as they are. The reader can switch back to Flat.
 *
 * One listing of the root's first level, the one "Detect" asks for, in both
 * modes; a failed reading changes nothing.
 */
import { useEffect, useRef } from 'react';
import type { Dispatch } from 'react';

import { acceptsRunsDefault, builderRunsRegex } from 'depictio-react-core';
import type { BuilderAction, BuilderRootSpec, BuilderState } from 'depictio-react-core';

import { isDraftEmpty } from './source/useTemplateStart';

/** The builder's own first workflow, flat and untouched, in a draft with no work. */
export function isUntouchedFlatStart(state: BuilderState): boolean {
  if (!isDraftEmpty(state) || state.workflows.length !== 1) return false;
  const [workflow] = state.workflows;
  return workflow.structure === 'flat' && !workflow.fromTemplate && !workflow.runs_regex?.trim();
}

export function useRunsDefault(options: {
  root: BuilderRootSpec | null;
  /** The folder whose saved draft (or fresh one) the state holds. */
  loadedRoot: string | null;
  /** That draft was read from storage: the reader's own. */
  restored: boolean;
  state: BuilderState;
  dispatch: Dispatch<BuilderAction>;
}): void {
  const { root, loadedRoot, restored, state, dispatch } = options;
  const location = root?.data_root ?? null;
  const storageKey = JSON.stringify(root?.storage ?? null);
  const rootRef = useRef(root);
  rootRef.current = root;
  const stateRef = useRef(state);
  stateRef.current = state;
  // The folder whose reading was applied or judged: asked once per folder.
  const settledFor = useRef<string | null>(null);
  const ready = Boolean(location) && loadedRoot === location;

  useEffect(() => {
    const spec = rootRef.current;
    if (!ready || !spec || settledFor.current === spec.data_root) return undefined;
    if (restored) {
      settledFor.current = spec.data_root;
      return undefined;
    }
    const controller = new AbortController();
    builderRunsRegex(spec, { signal: controller.signal })
      .then((found) => {
        if (controller.signal.aborted) return;
        settledFor.current = spec.data_root;
        const current = stateRef.current;
        if (!acceptsRunsDefault(found) || !isUntouchedFlatStart(current)) return;
        dispatch({
          type: 'workflow/patch',
          id: current.workflows[0].id,
          patch: { structure: 'sequencing-runs', runs_regex: found.regex },
        });
      })
      .catch(() => undefined);
    return () => controller.abort();
    // `root.storage` is a fresh object per render; its key decides.
  }, [ready, location, storageKey, restored, dispatch]);
}
