import React, { useEffect, useState } from 'react';
import {
  ActionIcon,
  Badge,
  Button,
  Center,
  Divider,
  Grid,
  Group,
  Loader,
  Pagination,
  Paper,
  Pill,
  SegmentedControl,
  Stack,
  Text,
  TextInput,
  ThemeIcon,
  Tooltip,
  UnstyledButton,
} from '@mantine/core';
import { useDebouncedValue } from '@mantine/hooks';
import { Icon } from '@iconify/react';
import { browseLabData, listLabDatasets, listLabFiles, startLabImport } from 'depictio-react-core';
import type {
  LabDataset,
  LabFileListing,
  LabImport,
  LabPlatform,
  LabScope,
  LabScopeKind,
  LabScopePage,
  LabWhose,
} from 'depictio-react-core';

import { fileSize } from '../fromRun/fileSize';
import { plural } from '../fromRun/plural';
import { LabFilesPicker } from './LabFilesPicker';
import { CardHead, DATASET_ICON, EmptyNote, ErrorNote, LabIDLogo, SCOPE_KINDS, ScopeIcon } from './LabIcons';
import { LabScopeDetails } from './LabScopeDetails';
import { tokenRefused } from './LabTokenInput';

const WHOSE: { value: LabWhose; label: string }[] = [
  { value: 'mine', label: 'Mine' },
  { value: 'lab', label: 'My lab' },
  { value: 'all', label: 'All' },
];

/** The studies, projects or collections, and the files of the chosen one. */
export const LabBrowser: React.FC<{
  platform: LabPlatform;
  token: string;
  onAccepted: () => void;
  onRefused: (message: string) => void;
  onStarted: (started: LabImport) => void;
  onDisconnect: () => void;
}> = ({ platform, token, onAccepted, onRefused, onStarted, onDisconnect }) => {
  const [kind, setKind] = useState<LabScopeKind>('study');
  // One's own first: a lab can hold hundreds of studies.
  const [whose, setWhose] = useState<LabWhose>('mine');
  const [project, setProject] = useState<{ id: string; name: string } | null>(null);
  const [search, setSearch] = useState('');
  const [query] = useDebouncedValue(search, 300);
  const [page, setPage] = useState(1);
  const [scopes, setScopes] = useState<LabScopePage | null>(null);
  const [scopesError, setScopesError] = useState<string | null>(null);
  const [scope, setScope] = useState<LabScope | null>(null);
  const [listing, setListing] = useState<LabFileListing | null>(null);
  const [datasets, setDatasets] = useState<LabDataset[] | null>(null);
  const [filesError, setFilesError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);

  useEffect(() => {
    const abort = new AbortController();
    setScopes(null);
    setScopesError(null);
    browseLabData({ platform: platform.id, token, kind, search: query, page, whose, project_id: project?.id ?? null }, abort.signal)
      .then((found) => {
        setScopes(found);
        onAccepted();
      })
      .catch((err: Error) => {
        if (abort.signal.aborted) return;
        setScopesError(err.message);
        if (tokenRefused(err)) onRefused(err.message);
      });
    return () => abort.abort();
    // The two callbacks only write the token down: they never ask for a new read.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [platform.id, token, kind, query, page, whose, project]);

  useEffect(() => {
    setListing(null);
    setDatasets(null);
    setFilesError(null);
    setStartError(null);
    setSelected(new Set());
    if (!scope) return undefined;
    const abort = new AbortController();
    const asked = { platform: platform.id, token, kind: scope.kind, scope_id: scope.id };
    listLabFiles(asked, abort.signal)
      .then((files) => {
        setListing(files);
        // Only for files that can be listed: more columns, once they are there.
        listLabDatasets(asked, abort.signal)
          .then(setDatasets)
          .catch(() => !abort.signal.aborted && setDatasets([]));
      })
      .catch((err: Error) => {
        if (!abort.signal.aborted) setFilesError(err.message);
      });
    return () => abort.abort();
  }, [platform.id, token, scope]);

  const chosen = listing?.files.filter((file) => selected.has(file.id)) ?? [];
  const bytes = chosen.reduce((sum, file) => sum + (file.size ?? 0), 0);
  const tooMuch = listing !== null && bytes > listing.max_import_bytes;

  const start = async () => {
    if (!scope) return;
    setStarting(true);
    setStartError(null);
    try {
      onStarted(
        await startLabImport({
          platform: platform.id,
          token,
          kind: scope.kind,
          scope_id: scope.id,
          file_ids: chosen.map((file) => file.id),
        }),
      );
    } catch (err) {
      setStartError((err as Error).message);
      setStarting(false);
    }
  };

  const showStudiesOf = (id: string, name: string) => {
    setKind('study');
    setProject({ id, name });
    setWhose('all');
    setSearch('');
    setPage(1);
  };

  return (
    <Grid gutter="md">
      <Grid.Col span={{ base: 12, md: 5, xl: 4 }}>
        <Paper withBorder p="md">
          <Stack gap="sm">
            <CardHead
              mark={<LabIDLogo size={30} />}
              title={platform.label}
              subtitle="What your account can read"
              right={
                <Tooltip label="Change token" withArrow>
                  <ActionIcon
                    variant="light"
                    color="gray"
                    size="lg"
                    onClick={onDisconnect}
                    aria-label="Change token"
                  >
                    <Icon icon="mdi:key-change" width={18} />
                  </ActionIcon>
                </Tooltip>
              }
            />
            <SegmentedControl
              fullWidth
              size="xs"
              value={kind}
              onChange={(value) => {
                setKind(value as LabScopeKind);
                setProject(null);
                setPage(1);
              }}
              data={(Object.keys(SCOPE_KINDS) as LabScopeKind[]).map((value) => ({
                value,
                label: (
                  <Center style={{ gap: 4 }}>
                    <Icon icon={SCOPE_KINDS[value].icon} width={14} />
                    <span>{SCOPE_KINDS[value].many}</span>
                  </Center>
                ),
              }))}
            />
            <SegmentedControl
              fullWidth
              size="xs"
              value={whose}
              onChange={(value) => {
                setWhose(value as LabWhose);
                setPage(1);
              }}
              data={WHOSE}
              aria-label="Whose"
              data-testid="lab-whose"
            />
            {project && (
              <Pill
                size="md"
                withRemoveButton
                style={{ alignSelf: 'flex-start', maxWidth: '100%' }}
                onRemove={() => {
                  setProject(null);
                  setPage(1);
                }}
                removeButtonProps={{ 'aria-label': 'Show every project' }}
                data-testid="lab-project-filter"
              >
                Project: {project.name}
              </Pill>
            )}
            <TextInput
              placeholder={`Search, or paste a ${platform.label} link`}
              aria-label="Search by name, link or ID"
              leftSection={<Icon icon="mdi:magnify" width={18} />}
              value={search}
              onChange={(event) => {
                setSearch(event.currentTarget.value);
                setPage(1);
              }}
            />
            {scopesError && <ErrorNote>{scopesError}</ErrorNote>}
            {!scopes && !scopesError && (
              <Center py="lg">
                <Loader size="sm" />
              </Center>
            )}
            {scopes?.items.length === 0 && (
              <>
                <EmptyNote icon={SCOPE_KINDS[kind].icon}>
                  {whose === 'all'
                    ? 'Nothing found that your account can read.'
                    : `Nothing found in ${whose === 'mine' ? 'what you own' : 'your lab'}.`}
                </EmptyNote>
                {whose !== 'all' && (
                  <Button variant="light" size="xs" onClick={() => setWhose('all')}>
                    Look in everything I can read
                  </Button>
                )}
              </>
            )}
            <Stack gap={4} data-testid="lab-scopes">
              {scopes?.items.map((item) => {
                const active = scope?.id === item.id;
                return (
                  <UnstyledButton
                    key={item.id}
                    onClick={() => setScope(item)}
                    aria-pressed={active}
                    p="xs"
                    style={{
                      borderRadius: 'var(--mantine-radius-sm)',
                      background: active ? 'var(--mantine-primary-color-light)' : undefined,
                    }}
                  >
                    <Group wrap="nowrap" gap="sm">
                      <ScopeIcon kind={item.kind} size="lg" width={19} />
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <Text size="sm" fw={active ? 600 : 500} style={{ overflowWrap: 'anywhere' }}>
                          {item.name}
                        </Text>
                        {item.parent && (
                          <Text size="xs" c="dimmed" truncate title={item.parent}>
                            {item.parent}
                          </Text>
                        )}
                        <Text size="xs" c="dimmed" style={{ overflowWrap: 'anywhere' }}>
                          {[item.owner, item.lab].filter(Boolean).join(' · ')}
                        </Text>
                        <Text size="xs" c="dimmed" ff="monospace" truncate title={item.id}>
                          {item.id}
                        </Text>
                      </div>
                      {item.projects.length > 0 && (
                        <Tooltip label="Already in Depictio" withArrow>
                          <ThemeIcon
                            variant="light"
                            color="green"
                            size="sm"
                            radius="xl"
                            aria-label="Already in Depictio"
                          >
                            <Icon icon="mdi:check" width={12} />
                          </ThemeIcon>
                        </Tooltip>
                      )}
                      {item.dataset_count != null && (
                        <Tooltip label={plural(item.dataset_count, 'dataset')} withArrow>
                          <Badge
                            variant="light"
                            color="gray"
                            tt="none"
                            leftSection={<Icon icon={DATASET_ICON} width={10} />}
                            style={{ flexShrink: 0 }}
                            aria-label={plural(item.dataset_count, 'dataset')}
                          >
                            {item.dataset_count}
                          </Badge>
                        </Tooltip>
                      )}
                    </Group>
                  </UnstyledButton>
                );
              })}
            </Stack>
            {scopes && scopes.pages > 1 && (
              <Pagination size="sm" total={scopes.pages} value={page} onChange={setPage} />
            )}
          </Stack>
        </Paper>
      </Grid.Col>
      <Grid.Col span={{ base: 12, md: 7, xl: 8 }}>
        <Paper withBorder p="md">
          {!scope ? (
            <EmptyNote icon="mdi:cursor-default-click-outline">
              Choose a study, a project or a collection to see its files.
            </EmptyNote>
          ) : (
            <Stack gap="sm">
              <LabScopeDetails
                scope={scope}
                platformLabel={platform.label}
                onProject={showStudiesOf}
              />
              <Divider />
              {filesError && <ErrorNote>{filesError}</ErrorNote>}
              {!listing && !filesError && (
                <Center py="xl">
                  <Loader />
                </Center>
              )}
              {listing?.files.length === 0 && (
                <EmptyNote icon="mdi:file-hidden">No file here can be read.</EmptyNote>
              )}
              {listing && listing.files.length > 0 && (
                <>
                  <LabFilesPicker
                    key={scope.id}
                    files={listing.files}
                    datasets={datasets}
                    selected={selected}
                    onChange={setSelected}
                    maxFileBytes={listing.max_file_bytes}
                  />
                  {startError && <ErrorNote>{startError}</ErrorNote>}
                  <Group justify="space-between">
                    <Text size="sm" c={tooMuch ? 'red' : undefined} data-testid="lab-selection">
                      {plural(chosen.length, 'file')} selected, {fileSize(bytes)}
                      {tooMuch && ` (at most ${fileSize(listing.max_import_bytes)})`}
                    </Text>
                    <Button
                      leftSection={<Icon icon="mdi:tray-arrow-down" width={16} />}
                      onClick={start}
                      loading={starting}
                      disabled={chosen.length === 0 || tooMuch}
                      data-testid="lab-copy"
                    >
                      Copy files
                    </Button>
                  </Group>
                </>
              )}
            </Stack>
          )}
        </Paper>
      </Grid.Col>
    </Grid>
  );
};
