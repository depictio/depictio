/**
 * Import from a lab data platform (LabID): connect with one's own token, choose
 * a study, a project or a collection, tick files, copy them. The Project
 * Builder then opens on the copy, like on any folder.
 */
import React, { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Anchor,
  AppShell,
  Badge,
  Button,
  Center,
  Container,
  Grid,
  Group,
  Loader,
  Pagination,
  Paper,
  SegmentedControl,
  Select,
  Stack,
  Text,
  TextInput,
  Title,
  UnstyledButton,
} from '@mantine/core';
import { useDebouncedValue } from '@mantine/hooks';
import { Icon } from '@iconify/react';
import {
  appUrl,
  browseLabData,
  listLabFiles,
  listLabPlatforms,
  listOpenLabImports,
  pullLabImport,
  startLabImport,
  writeBuilderHandoff,
} from 'depictio-react-core';
import type {
  LabFileListing,
  LabImport,
  LabPlatform,
  LabScope,
  LabScopeKind,
  LabScopePage,
} from 'depictio-react-core';

import { usePageTitle } from '../../branding';
import { AppSidebar, ThemeToggle } from '../../chrome';
import { plural } from '../fromRun/plural';
import { PROJECT_BUILDER_ROUTE } from '../builder/mode';
import { formatSize } from './format';
import { LabFilesPicker } from './LabFilesPicker';
import { LabImportProgress } from './LabImportProgress';
import { LabTokenInput } from './LabTokenInput';
import { useLabImportPoll } from './useLabImportPoll';

const ErrorNote: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <Alert color="red" icon={<Icon icon="mdi:alert-circle-outline" width={18} />} role="alert">
    {children}
  </Alert>
);

/** The studies, projects or collections, and the files of the chosen one. */
const Browser: React.FC<{
  platform: LabPlatform;
  token: string;
  onStarted: (started: LabImport) => void;
  onDisconnect: () => void;
}> = ({ platform, token, onStarted, onDisconnect }) => {
  const [kind, setKind] = useState<LabScopeKind>('study');
  const [search, setSearch] = useState('');
  const [query] = useDebouncedValue(search, 300);
  const [page, setPage] = useState(1);
  const [scopes, setScopes] = useState<LabScopePage | null>(null);
  const [scopesError, setScopesError] = useState<string | null>(null);
  const [scope, setScope] = useState<LabScope | null>(null);
  const [listing, setListing] = useState<LabFileListing | null>(null);
  const [filesError, setFilesError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);

  useEffect(() => {
    const abort = new AbortController();
    setScopes(null);
    setScopesError(null);
    browseLabData({ platform: platform.id, token, kind, search: query, page }, abort.signal)
      .then(setScopes)
      .catch((err: Error) => {
        if (!abort.signal.aborted) setScopesError(err.message);
      });
    return () => abort.abort();
  }, [platform.id, token, kind, query, page]);

  useEffect(() => {
    setListing(null);
    setFilesError(null);
    setStartError(null);
    setSelected(new Set());
    if (!scope) return undefined;
    const abort = new AbortController();
    listLabFiles({ platform: platform.id, token, kind: scope.kind, scope_id: scope.id }, abort.signal)
      .then(setListing)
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

  return (
    <Grid gutter="md">
      <Grid.Col span={{ base: 12, md: 4 }}>
        <Paper withBorder p="md">
          <Stack gap="sm">
            <Group justify="space-between">
              <Text fw={600}>{platform.label}</Text>
              <Button size="compact-sm" variant="subtle" color="gray" onClick={onDisconnect}>
                Change token
              </Button>
            </Group>
            <SegmentedControl
              fullWidth
              size="xs"
              value={kind}
              onChange={(value) => {
                setKind(value as LabScopeKind);
                setPage(1);
              }}
              data={[
                { value: 'study', label: 'Studies' },
                { value: 'project', label: 'Projects' },
                { value: 'collection', label: 'Collections' },
              ]}
            />
            <TextInput
              placeholder="Search"
              aria-label="Search by name"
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
              <Text size="sm" c="dimmed">
                Nothing found that your account can read.
              </Text>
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
                    <Group justify="space-between" wrap="nowrap" gap="xs">
                      <Text size="sm" fw={active ? 600 : 500} style={{ overflowWrap: 'anywhere' }}>
                        {item.name}
                      </Text>
                      {item.dataset_count != null && (
                        <Badge variant="light" color="gray" tt="none" style={{ flexShrink: 0 }}>
                          {plural(item.dataset_count, 'dataset')}
                        </Badge>
                      )}
                    </Group>
                    {item.parent && (
                      <Text size="xs" c="dimmed">
                        {item.parent}
                      </Text>
                    )}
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
      <Grid.Col span={{ base: 12, md: 8 }}>
        <Paper withBorder p="md">
          {!scope ? (
            <Text c="dimmed" ta="center" py="xl">
              Choose a study, a project or a collection to see its files.
            </Text>
          ) : (
            <Stack gap="sm">
              <div>
                <Title order={4}>{scope.name}</Title>
                {scope.description && (
                  <Text size="sm" c="dimmed" lineClamp={2}>
                    {scope.description}
                  </Text>
                )}
              </div>
              {filesError && <ErrorNote>{filesError}</ErrorNote>}
              {!listing && !filesError && (
                <Center py="xl">
                  <Loader />
                </Center>
              )}
              {listing?.files.length === 0 && (
                <Text c="dimmed" py="md">
                  No file here can be read.
                </Text>
              )}
              {listing && listing.files.length > 0 && (
                <>
                  <LabFilesPicker
                    key={scope.id}
                    files={listing.files}
                    selected={selected}
                    onChange={setSelected}
                    maxFileBytes={listing.max_file_bytes}
                  />
                  {startError && <ErrorNote>{startError}</ErrorNote>}
                  <Group justify="space-between">
                    <Text size="sm" c={tooMuch ? 'red' : undefined} data-testid="lab-selection">
                      {plural(chosen.length, 'file')} selected, {formatSize(bytes)}
                      {tooMuch && ` (at most ${formatSize(listing.max_import_bytes)})`}
                    </Text>
                    <Button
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

const LabImportPage: React.FC = () => {
  usePageTitle('Import from LabID');
  const [platforms, setPlatforms] = useState<LabPlatform[] | null>(null);
  const [platformsError, setPlatformsError] = useState<string | null>(null);
  const [platformId, setPlatformId] = useState<string | null>(null);
  const [token, setToken] = useState('');
  const [connected, setConnected] = useState(false);
  const [current, setCurrent] = useState<LabImport | null>(null);
  const [resumeError, setResumeError] = useState<string | null>(null);
  const [resuming, setResuming] = useState(false);
  const [open, setOpen] = useState<LabImport[]>([]);
  const onProgress = useCallback((next: LabImport) => setCurrent(next), []);
  const pollError = useLabImportPoll(current, onProgress);

  useEffect(() => {
    listLabPlatforms()
      .then((found) => {
        setPlatforms(found);
        setPlatformId(found[0]?.id ?? null);
      })
      .catch((err: Error) => setPlatformsError(err.message));
    // A shortcut only: a new import works without it.
    listOpenLabImports()
      .then(setOpen)
      .catch(() => undefined);
  }, []);

  const platform = platforms?.find((entry) => entry.id === platformId) ?? null;

  const resume = async () => {
    if (!current) return;
    setResuming(true);
    setResumeError(null);
    try {
      setCurrent(await pullLabImport(current.id, token));
    } catch (err) {
      setResumeError((err as Error).message);
    } finally {
      setResuming(false);
    }
  };

  const openBuilder = () => {
    if (!current) return;
    writeBuilderHandoff({
      dataRoot: current.location,
      storage: null,
      project: {
        name: current.scope_name,
        description: current.scope_description || null,
        isPublic: false,
      },
    });
    window.location.assign(appUrl(PROJECT_BUILDER_ROUTE));
  };

  let content: React.ReactNode;
  if (platformsError) {
    content = <ErrorNote>{platformsError}</ErrorNote>;
  } else if (!platforms) {
    content = (
      <Center mih={200}>
        <Loader />
      </Center>
    );
  } else if (current) {
    content = (
      <Paper withBorder p="lg" maw={680} mx="auto">
        <Stack>
          <Title order={4}>{current.scope_name}</Title>
          <LabImportProgress current={current} pollError={pollError} />
          {resumeError && <ErrorNote>{resumeError}</ErrorNote>}
          {current.status === 'incomplete' && (
            <LabTokenInput label={platform?.label ?? 'LabID'} value={token} onChange={setToken} />
          )}
          <Group justify="flex-end">
            {current.status === 'incomplete' && (
              <Button variant="default" onClick={resume} loading={resuming} disabled={!token.trim()}>
                Try again
              </Button>
            )}
            <Button
              onClick={openBuilder}
              disabled={current.status === 'running' || current.copied_count === 0}
              data-testid="lab-open-builder"
            >
              {current.status === 'incomplete' ? 'Continue with the copied files' : 'Build the project'}
            </Button>
          </Group>
          <Text size="xs" c="dimmed">
            The project will be private. The copy then follows Depictio&apos;s permissions, not those
            of {platform?.label ?? 'LabID'}.
          </Text>
        </Stack>
      </Paper>
    );
  } else if (connected && platform) {
    content = (
      <Browser
        key={platform.id}
        platform={platform}
        token={token}
        onStarted={setCurrent}
        onDisconnect={() => {
          setConnected(false);
          setToken('');
        }}
      />
    );
  } else {
    content = (
      <Stack maw={520} mx="auto">
        {open.length > 0 && (
          <Paper withBorder p="lg" data-testid="lab-open-imports">
            <Stack gap="sm">
              <Text fw={600}>Imports without a project</Text>
              {open.map((entry) => (
                <Group key={entry.id} justify="space-between" wrap="nowrap">
                  <div>
                    <Text size="sm" style={{ overflowWrap: 'anywhere' }}>
                      {entry.scope_name}
                    </Text>
                    <Text size="xs" c="dimmed">
                      {entry.copied_count} of {plural(entry.file_count, 'file')} copied
                    </Text>
                  </div>
                  <Button size="xs" variant="default" onClick={() => setCurrent(entry)}>
                    Continue
                  </Button>
                </Group>
              ))}
            </Stack>
          </Paper>
        )}
        <Paper withBorder p="lg">
        <form
          onSubmit={(event) => {
            event.preventDefault();
            if (token.trim() && platform) setConnected(true);
          }}
        >
          <Stack>
            <Text>
              Copy files you can read on {platform?.label ?? 'the platform'} and make a project from
              them. Nothing is changed there.
            </Text>
            {platforms.length > 1 && (
              <Select
                label="Platform"
                value={platformId}
                onChange={setPlatformId}
                allowDeselect={false}
                data={platforms.map((entry) => ({ value: entry.id, label: entry.label }))}
              />
            )}
            <LabTokenInput label={platform?.label ?? 'Access'} value={token} onChange={setToken} />
            {platform && (
              <Anchor href={platform.url} target="_blank" rel="noreferrer" size="sm">
                Open {platform.label}
              </Anchor>
            )}
            <Group justify="flex-end">
              <Button type="submit" disabled={!token.trim()} data-testid="lab-connect">
                Connect
              </Button>
            </Group>
          </Stack>
        </form>
        </Paper>
      </Stack>
    );
  }

  return (
    <AppShell
      layout="alt"
      header={{ height: 64 }}
      navbar={{ width: 260, breakpoint: 'sm', collapsed: { mobile: true } }}
      padding="md"
    >
      <AppShell.Header>
        <Group h="100%" px="md" justify="space-between" wrap="nowrap">
          <Group gap="sm" wrap="nowrap">
            <Icon icon="mdi:flask-outline" width={22} />
            <Title order={3}>Import from {platform?.label ?? 'LabID'}</Title>
          </Group>
          <Group gap="sm" wrap="nowrap">
            <ThemeToggle />
            <Button
              component="a"
              href={appUrl('/projects')}
              variant="subtle"
              color="gray"
              leftSection={<Icon icon="mdi:arrow-left" width={16} />}
            >
              Back to Projects
            </Button>
          </Group>
        </Group>
      </AppShell.Header>
      <AppShell.Navbar p="md">
        <AppSidebar active="projects" />
      </AppShell.Navbar>
      <AppShell.Main>
        <Container size="xl" px={0}>
          {content}
        </Container>
      </AppShell.Main>
    </AppShell>
  );
};

export default LabImportPage;
