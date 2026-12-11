/**
 * The columns of the collection being edited as the files hold them (a bounded
 * sample of every matched file, not the one previewed), each with the other
 * collections that hold its values: one `links_check` question about that
 * collection. The edited collection replaces its saved self in the question.
 * Asked only while the Columns view is open, once the draft settles.
 */
import { useEffect, useMemo, useState } from 'react';

import { builderLinksCheck, normalizeDcDraft } from 'depictio-react-core';
import type {
  BuilderCapabilities,
  BuilderColumnInfo,
  BuilderDcDraft,
  BuilderRootSpec,
  BuilderState,
} from 'depictio-react-core';

import { draftCollections } from '../review/useLinksCheck';

const DEBOUNCE_MS = 300;
/** The tag the edited collection goes by when it has none yet. */
const DRAFT_TAG = '(this collection)';

export interface ColumnProfile {
  status: 'idle' | 'loading' | 'ready' | 'error';
  /** The tag the collection was asked as. */
  tag: string;
  columns: BuilderColumnInfo[];
  /** Said by the server when the files could not be read. */
  problem: string | null;
}

const NONE: ColumnProfile = { status: 'idle', tag: DRAFT_TAG, columns: [], problem: null };

export function useColumnProfile(
  root: BuilderRootSpec,
  remote: boolean,
  state: BuilderState,
  capabilities: BuilderCapabilities,
  /** The collection open in the form, and the files it matches. */
  edited: { dc: BuilderDcDraft; originalTag: string | null; files: string[] } | null,
  enabled: boolean,
): ColumnProfile {
  const [result, setResult] = useState<ColumnProfile>(NONE);

  const question = useMemo(() => {
    if (!enabled || !edited || edited.files.length === 0) return null;
    try {
      const tag = edited.dc.tag.trim() || DRAFT_TAG;
      const others = draftCollections(state, remote, capabilities).filter(
        (c) => c.collection.tag !== edited.originalTag && c.collection.tag !== tag,
      );
      const own = { collection: normalizeDcDraft({ ...edited.dc, tag }, { remote, capabilities }), files: edited.files };
      return { tag, collections: [own, ...others] };
    } catch {
      return null;
    }
  }, [enabled, edited, state, remote, capabilities]);
  const key = JSON.stringify([question, root.data_root]);

  useEffect(() => {
    if (!question) {
      setResult(NONE);
      return undefined;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      setResult((prev) => ({ ...prev, tag: question.tag, status: 'loading' }));
      builderLinksCheck(root, question.collections, [], {
        suggest: false,
        columnsOf: question.tag,
        signal: controller.signal,
      })
        .then((answer) => {
          if (controller.signal.aborted) return;
          setResult({
            status: 'ready',
            tag: question.tag,
            columns: answer.columns,
            problem: answer.collections[question.tag]?.problem ?? null,
          });
        })
        .catch((err: Error) => {
          if (!controller.signal.aborted) {
            setResult({ ...NONE, tag: question.tag, status: 'error', problem: err.message || null });
          }
        });
    }, DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
    // The key stands for the question and the root.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  return result;
}
