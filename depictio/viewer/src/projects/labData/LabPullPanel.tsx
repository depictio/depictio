import React, { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Divider, Group, SimpleGrid, Stack } from '@mantine/core';
import { Icon } from '@iconify/react';
import { checkLabImport, listLabPlatforms, listProjectLabImports, pullLabImport } from 'depictio-react-core';
import type { LabImport, LabImportChanges, LabPlatform } from 'depictio-react-core';

import { useServerInfo } from '../../hooks/useServerInfo';
import { formatDate } from '../../lib/datetime';
import { fileSize } from '../fromRun/fileSize';
import { plural } from '../fromRun/plural';
import { CardHead, IconLine, LabIDLogo, SCOPE_KINDS } from './LabIcons';
import { LabImportProgress } from './LabImportProgress';
import { LabId } from './LabId';
import { Fact } from './LabScopeDetails';
import { LabTokenInput, tokenRefused, useLabToken } from './LabTokenInput';
import { useLabImportPoll } from './useLabImportPoll';

/** What a look at the platform found, one line per kind of change. */
const Changes: React.FC<{ changes: LabImportChanges }> = ({ changes }) => {
  const { new: added, changed, remaining, missing, outside } = changes;
  return (
    <Stack gap="xs" data-testid="lab-pull-changes">
      {added + changed + remaining === 0 && (
        <IconLine icon="mdi:check-circle-outline" color="green" title="Nothing new" />
      )}
      {added > 0 && (
        <IconLine icon="mdi:file-plus-outline" title={plural(added, 'new file')}>
          {outside > 0 &&
            `${outside} in other folders: after the refresh, check that your collections include them.`}
        </IconLine>
      )}
      {changed > 0 && (
        <IconLine icon="mdi:file-sync-outline" title={plural(changed, 'changed file')}>
          The new version replaces the copy.
        </IconLine>
      )}
      {remaining > 0 && (
        <IconLine
          icon="mdi:file-clock-outline"
          color="orange"
          title={`${plural(remaining, 'file')} not copied last time`}
        />
      )}
      {missing > 0 && (
        <IconLine
          icon="mdi:file-remove-outline"
          color="gray"
          title={`${plural(missing, 'file')} no longer there`}
        >
          The copy is kept.
        </IconLine>
      )}
    </Stack>
  );
};

const OneImport: React.FC<{ initial: LabImport; platform: LabPlatform | null }> = ({
  initial,
  platform,
}) => {
  const [current, setCurrent] = useState(initial);
  const access = useLabToken(platform);
  const { token } = access;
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
      access.accepted();
    } catch (err) {
      if (tokenRefused(err)) access.forget();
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
      <CardHead
        mark={<LabIDLogo size={30} />}
        title="Pull from LabID"
        subtitle={`${SCOPE_KINDS[current.scope_kind].one}: ${current.scope_name}`}
        right={
          current.web_url && (
            <Button
              component="a"
              href={current.web_url}
              target="_blank"
              rel="noreferrer"
              size="xs"
              variant="subtle"
              color="gray"
              rightSection={<Icon icon="mdi:open-in-new" width={14} />}
            >
              Open in LabID
            </Button>
          )
        }
      />
      <LabId id={current.scope_id} label={`${SCOPE_KINDS[current.scope_kind].one} ID`} />
      <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="md" data-testid="lab-pull-facts">
        {current.scope_parent && (
          <Fact icon={SCOPE_KINDS.project.icon} name="Project">
            {current.scope_parent}
          </Fact>
        )}
        {current.scope_lab && (
          <Fact icon="mdi:account-group-outline" name="Lab">
            {current.scope_lab}
          </Fact>
        )}
        <Fact icon="mdi:calendar-import-outline" name="Imported">
          {formatDate(current.created_at)}
        </Fact>
        <Fact icon="mdi:file-multiple-outline" name="Files">
          {current.copied_count} ({fileSize(current.total_bytes)})
        </Fact>
      </SimpleGrid>
      {(running || pulled || current.status === 'incomplete') && (
        <LabImportProgress current={current} pollError={pollError} />
      )}
      {pulled && current.status === 'ready' && (
        <Alert variant="light" color="green" icon={<Icon icon="mdi:check-circle-outline" width={18} />}>The files are copied. Refresh the data below to use them.</Alert>
      )}
      <LabTokenInput platform={platform} access={access} disabled={running} />
      {error && (
        <Alert variant="light" color="red" role="alert" icon={<Icon icon="mdi:alert-circle-outline" width={18} />}>
          {error}
        </Alert>
      )}
      {changes && <Changes changes={changes} />}
      <Group>
        <Button
          variant="default"
          leftSection={<Icon icon="mdi:magnify" width={16} />}
          onClick={check}
          loading={busy && !changes}
          disabled={!access.ready || running}
          data-testid="lab-pull-check"
        >
          Look for new files
        </Button>
        {toCopy > 0 && (
          <Button leftSection={<Icon icon="mdi:tray-arrow-down" width={16} />} onClick={pull} loading={busy} disabled={running} data-testid="lab-pull-run">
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
  const [platforms, setPlatforms] = useState<LabPlatform[]>([]);
  useEffect(() => {
    setImports([]);
    if (!offered) return undefined;
    let live = true;
    listProjectLabImports(projectId)
      .then(async (found) => {
        const known = found.length ? await listLabPlatforms() : [];
        if (!live) return;
        setPlatforms(known);
        setImports(found);
      })
      // The project's own refresh below does not depend on it.
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [offered, projectId]);
  return (
    <>
      {imports.map((entry) => (
        <OneImport
          key={entry.id}
          initial={entry}
          platform={platforms.find((known) => known.id === entry.platform) ?? null}
        />
      ))}
    </>
  );
};
