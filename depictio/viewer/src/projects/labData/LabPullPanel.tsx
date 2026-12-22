import React, { useCallback, useEffect, useState } from 'react';
import { Alert, Anchor, Button, Divider, Group, Stack, Text } from '@mantine/core';
import { checkLabImport, listProjectLabImports, pullLabImport } from 'depictio-react-core';
import type { LabImport, LabImportChanges } from 'depictio-react-core';

import { useServerInfo } from '../../hooks/useServerInfo';
import { plural } from '../fromRun/plural';
import { LabImportProgress } from './LabImportProgress';
import { LabTokenInput } from './LabTokenInput';
import { useLabImportPoll } from './useLabImportPoll';

function changesText(changes: LabImportChanges): string {
  const parts = [
    changes.new && `${changes.new} new`,
    changes.changed && `${changes.changed} changed`,
    changes.remaining && `${changes.remaining} not copied last time`,
  ].filter(Boolean);
  const found = parts.length ? `Files to copy: ${parts.join(', ')}.` : 'Nothing new.';
  const notes = [
    changes.missing && `${plural(changes.missing, 'file')} no longer there: the copy is kept.`,
    changes.outside &&
      `${plural(changes.outside, 'new file')} in other folders: after the refresh, check that your collections include them.`,
  ].filter(Boolean);
  return [found, ...notes].join(' ');
}

const OneImport: React.FC<{ initial: LabImport }> = ({ initial }) => {
  const [current, setCurrent] = useState(initial);
  const [token, setToken] = useState('');
  const [changes, setChanges] = useState<LabImportChanges | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pulled, setPulled] = useState(false);
  const onProgress = useCallback((next: LabImport) => setCurrent(next), []);
  const pollError = useLabImportPoll(current, onProgress);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const check = () =>
    run(async () => {
      setPulled(false);
      setChanges(await checkLabImport(current.id, token));
    });
  const pull = () =>
    run(async () => {
      setCurrent(await pullLabImport(current.id, token));
      setChanges(null);
      setPulled(true);
    });
  const running = current.status === 'running';
  const toCopy = changes ? changes.new + changes.changed + changes.remaining : 0;

  return (
    <Stack gap="sm" data-testid="lab-pull">
      <div>
        <Text fw={600}>Imported from {current.scope_name}</Text>
        {current.web_url && (
          <Anchor href={current.web_url} target="_blank" rel="noreferrer" size="sm">
            Open the source
          </Anchor>
        )}
      </div>
      {(running || pulled || current.status === 'incomplete') && (
        <LabImportProgress current={current} pollError={pollError} />
      )}
      {pulled && current.status === 'ready' && (
        <Alert color="teal">The files are copied. Refresh the data below to use them.</Alert>
      )}
      <LabTokenInput label="LabID" value={token} onChange={setToken} disabled={running} />
      {error && (
        <Alert color="red" role="alert">
          {error}
        </Alert>
      )}
      {changes && <Text size="sm">{changesText(changes)}</Text>}
      <Group>
        <Button
          variant="default"
          onClick={check}
          loading={busy && !changes}
          disabled={!token.trim() || running}
          data-testid="lab-pull-check"
        >
          Look for new files
        </Button>
        {toCopy > 0 && (
          <Button onClick={pull} loading={busy} disabled={running} data-testid="lab-pull-run">
            Copy {plural(toCopy, 'file')}
          </Button>
        )}
      </Group>
      <Divider />
    </Stack>
  );
};

/** Pull again from the lab data platform a project was made from. Renders
 *  nothing for any other project. */
export const LabPullPanel: React.FC<{ projectId: string; canMutate: boolean }> = ({
  projectId,
  canMutate,
}) => {
  const { info } = useServerInfo();
  const offered = canMutate && info?.features?.lab_data === true;
  const [imports, setImports] = useState<LabImport[]>([]);
  useEffect(() => {
    setImports([]);
    if (!offered) return undefined;
    let live = true;
    listProjectLabImports(projectId)
      .then((found) => live && setImports(found))
      // The project's own refresh below does not depend on it.
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [offered, projectId]);
  return (
    <>
      {imports.map((entry) => (
        <OneImport key={entry.id} initial={entry} />
      ))}
    </>
  );
};
