import { useEffect, useState } from 'react';
import { getLabImport } from 'depictio-react-core';
import type { LabImport } from 'depictio-react-core';

const POLL_MS = 1500;

/** Follows a copy until it ends. A poll that fails is tried again: the copy
 *  runs on the server whether or not this page hears from it. */
export function useLabImportPoll(
  initial: LabImport | null,
  onChange: (next: LabImport) => void,
): string | null {
  const [error, setError] = useState<string | null>(null);
  const id = initial?.id;
  const running = initial?.status === 'running';
  useEffect(() => {
    if (!id || !running) return undefined;
    let live = true;
    let timer = 0;
    const ask = async () => {
      try {
        const next = await getLabImport(id);
        if (!live) return;
        setError(null);
        onChange(next);
        if (next.status !== 'running') return;
      } catch (err) {
        if (!live) return;
        setError((err as Error).message);
      }
      timer = window.setTimeout(ask, POLL_MS);
    };
    timer = window.setTimeout(ask, POLL_MS);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [id, running, onChange]);
  return error;
}
