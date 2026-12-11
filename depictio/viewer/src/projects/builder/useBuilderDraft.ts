/**
 * The draft of the current data root: loaded from localStorage when the root
 * is set (`depictio:project-builder:draft:v1:<data_root>`), saved after every
 * edit, so a refresh never loses the work. Another root has its own draft;
 * one without a saved draft starts fresh but keeps the project fields
 * already typed.
 *
 * The root and its draft change together, in one reducer state, so a draft
 * is never saved under another root's key.
 */
import { useCallback, useEffect, useReducer, useRef } from 'react';
import type { Dispatch } from 'react';

import {
  builderReducer,
  clearBuilderDraft,
  initialBuilderState,
  loadBuilderDraft,
  saveBuilderDraft,
} from 'depictio-react-core';
import type { BuilderAction, BuilderState } from 'depictio-react-core';

interface Holder {
  root: string | null;
  draft: BuilderState;
  /** The draft was read from a saved one, not started fresh for this root. */
  restored: boolean;
  /** Bumped each time the draft starts fresh (a folder loaded, Start over). */
  epoch: number;
}

/** `draft` null: none was saved; start fresh with the project fields typed
 *  so far, read here rather than at dispatch so an edit still queued is
 *  never lost. */
type HolderAction =
  | BuilderAction
  | { type: 'root/load'; root: string; draft: BuilderState | null }
  | { type: 'holder/reset'; state: BuilderState };

function holderReducer(holder: Holder, action: HolderAction): Holder {
  if (action.type === 'root/load') {
    return {
      root: action.root,
      draft: action.draft ?? { ...initialBuilderState(), project: holder.draft.project },
      restored: action.draft !== null,
      epoch: holder.epoch + 1,
    };
  }
  if (action.type === 'holder/reset') {
    return { ...holder, draft: action.state, restored: false, epoch: holder.epoch + 1 };
  }
  const draft = builderReducer(holder.draft, action);
  return draft === holder.draft ? holder : { ...holder, draft };
}

export function useBuilderDraft(dataRoot: string | null): {
  state: BuilderState;
  dispatch: Dispatch<BuilderAction>;
  /** The folder whose saved draft (or fresh one) the state holds: null until
   *  the first folder is read. */
  loadedRoot: string | null;
  /** The draft of `loadedRoot` was saved earlier (the reader's own choices),
   *  rather than started fresh. */
  restored: boolean;
  /** Changes each time the draft starts fresh: a folder loaded, or Start over. */
  epoch: number;
  /** Drop the draft of this root and start over. */
  reset: () => void;
  /** Forget the saved draft (the project was created). */
  forget: () => void;
} {
  const [holder, dispatchHolder] = useReducer(holderReducer, undefined, () => ({
    root: null,
    draft: initialBuilderState(),
    restored: false,
    epoch: 0,
  }));
  const holderRef = useRef(holder);
  holderRef.current = holder;

  useEffect(() => {
    if (!dataRoot || dataRoot === holderRef.current.root) return;
    dispatchHolder({ type: 'root/load', root: dataRoot, draft: loadBuilderDraft(dataRoot) });
  }, [dataRoot]);

  useEffect(() => {
    if (holder.root) saveBuilderDraft(holder.root, holder.draft);
  }, [holder]);

  const reset = useCallback(() => {
    const root = holderRef.current.root;
    if (root) clearBuilderDraft(root);
    // Starting over keeps what was said of the project (its name...).
    dispatchHolder({
      type: 'holder/reset',
      state: { ...initialBuilderState(), project: holderRef.current.draft.project },
    });
  }, []);

  const forget = useCallback(() => {
    const root = holderRef.current.root;
    if (root) clearBuilderDraft(root);
  }, []);

  return { state: holder.draft, dispatch: dispatchHolder, loadedRoot: holder.root, restored: holder.restored, epoch: holder.epoch, reset, forget };
}
