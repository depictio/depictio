/**
 * What the server finds when it compares the values of the draft's collections
 * (`POST /projects/builder/links_check`): the links worth making and, for each
 * link of the draft, how many of its source values reach the target. Asked
 * once the draft settles (a short debounce), the previous question dropped when
 * a newer one starts. Only collections whose matched files are known are sent.
 */
import { useEffect, useMemo, useState } from 'react';

import { builderLinksCheck, normalizeDcDraft } from 'depictio-react-core';
import type {
  BuilderCapabilities,
  BuilderDcDraft,
  BuilderLinkCheck,
  BuilderLinkCheckRef,
  BuilderLinkSuggestion,
  BuilderRootSpec,
  BuilderState,
} from 'depictio-react-core';

const DEBOUNCE_MS = 400;

export interface LinksCheck {
  status: 'idle' | 'loading' | 'ready' | 'error';
  suggestions: BuilderLinkSuggestion[];
  /** By index of `state.links`; absent for a link not complete enough to check. */
  checks: Map<number, BuilderLinkCheck>;
}

/** The collections of the draft whose matched files are known, as the server takes
 *  them. */
export function draftCollections(
  state: BuilderState,
  remote: boolean,
  capabilities: BuilderCapabilities,
): { collection: BuilderDcDraft; files: string[] }[] {
  return state.workflows.flatMap((w) =>
    w.data_collections.flatMap((dc) => {
      const files = state.claimed[dc.tag] ?? (dc.mode === 'single' && dc.path ? [dc.path] : []);
      return files.length ? [{ collection: normalizeDcDraft(dc, { remote, capabilities }), files }] : [];
    }),
  );
}

const NONE: LinksCheck = { status: 'idle', suggestions: [], checks: new Map() };

export function useLinksCheck(
  root: BuilderRootSpec,
  remote: boolean,
  state: BuilderState,
  capabilities: BuilderCapabilities,
): LinksCheck {
  const [result, setResult] = useState<LinksCheck>(NONE);

  // The question, as the server takes it; its JSON is the effect's key.
  const question = useMemo(() => {
    const collections = draftCollections(state, remote, capabilities);
    const indexes: number[] = [];
    const links: BuilderLinkCheckRef[] = [];
    state.links.forEach((link, index) => {
      if (!link.source_tag || !link.target_tag) return;
      indexes.push(index);
      links.push({
        source_tag: link.source_tag,
        source_column: link.source_column,
        target_tag: link.target_tag,
        resolver: link.resolver ?? null,
        target_field: link.target_field ?? null,
        pattern: link.pattern ?? null,
      });
    });
    return { collections, links, indexes };
  }, [state.workflows, state.claimed, state.links, remote, capabilities]);
  const key = JSON.stringify([question.collections, question.links, root.data_root]);

  useEffect(() => {
    if (question.collections.length === 0) {
      setResult(NONE);
      return undefined;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      setResult((prev) => ({ ...prev, status: 'loading' }));
      builderLinksCheck(root, question.collections, question.links, { signal: controller.signal })
        .then((answer) => {
          if (controller.signal.aborted) return;
          const checks = new Map<number, BuilderLinkCheck>();
          answer.checks.forEach((check, i) => checks.set(question.indexes[i], check));
          setResult({ status: 'ready', suggestions: answer.suggestions, checks });
        })
        .catch(() => {
          if (!controller.signal.aborted) setResult({ ...NONE, status: 'error' });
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
