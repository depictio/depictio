/**
 * Import from a lab data platform (LabID): connect with one's own token, choose
 * a study, a project or a collection, tick files, copy them. The Project
 * Builder then opens on the copy, like on any folder.
 */
import React, { useCallback, useEffect, useState } from 'react';
import {
  ActionIcon,
  Alert,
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
  Tooltip,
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
  useBrandAccents,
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
import { GlassPage, useGlassPages } from '../../chrome/variants/glass/pages';
import { useSectionPalettes } from '../../chrome/variants/glass/pages/GlassPage';
import { BuilderStepper } from '../builder/BuilderStepper';
import { fileSize } from '../fromRun/fileSize';
import { plural } from '../fromRun/plural';
import { PROJECT_BUILDER_ROUTE } from '../builder/mode';
import { CardHead, DATASET_ICON, EmptyNote, IconLine, LabIDLogo, LAB_COLOR, LightIcon, SCOPE_KINDS, ScopeIcon } from './LabIcons';
import { LabFilesPicker } from './LabFilesPicker';
import { LabImportProgress } from './LabImportProgress';
import { LabTokenInput, tokenRefused, useLabToken } from './LabTokenInput';
import { useLabImportPoll } from './useLabImportPoll';

const STEPS = [
  { name: 'Connect', hint: 'With your own token' },
  { name: 'Choose files', hint: 'From a study or a project' },
  { name: 'Copy', hint: 'Then build the project' },
] as const;

/** Why the step after each one cannot be opened from the bar. */
const NEXT_REASONS = [
  'Connect first.',
  'Choose files, then copy them.',
  'Use the button below to build the project.',
];

const ErrorNote: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <Alert variant="light" color="red" icon={<Icon icon="mdi:alert-circle-outline" width={18} />} role="alert">
    {children}
  </Alert>
);

/** The studies, projects or collections, and the files of the chosen one. */
const Browser: React.FC<{
  platform: LabPlatform;
  token: string;
  onAccepted: () => void;
  onRefused: (message: string) => void;
  onStarted: (started: LabImport) => void;
  onDisconnect: () => void;
}> = ({ platform, token, onAccepted, onRefused, onStarted, onDisconnect }) => {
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
              <EmptyNote icon={SCOPE_KINDS[kind].icon} color={LAB_COLOR}>
                Nothing found that your account can read.
              </EmptyNote>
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
                          <Text size="xs" c="dimmed">
                            {item.parent}
                          </Text>
                        )}
                      </div>
                      {item.dataset_count != null && (
                        <Badge
                          variant="light"
                          color="gray"
                          tt="none"
                          leftSection={<Icon icon={DATASET_ICON} width={10} />}
                          style={{ flexShrink: 0 }}
                        >
                          {plural(item.dataset_count, 'dataset')}
                        </Badge>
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
            <EmptyNote icon="mdi:cursor-default-click-outline" color={LAB_COLOR}>
              Choose a study, a project or a collection to see its files.
            </EmptyNote>
          ) : (
            <Stack gap="sm">
              <CardHead
                mark={<ScopeIcon kind={scope.kind} size={40} width={22} />}
                title={scope.name}
                subtitle={scope.description || SCOPE_KINDS[scope.kind].one}
              />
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

const LabImportPage: React.FC = () => {
  usePageTitle('Import from LabID');
  const glass = useGlassPages();
  const palettes = useSectionPalettes();
  const accent = useBrandAccents();
  const [platforms, setPlatforms] = useState<LabPlatform[] | null>(null);
  const [platformsError, setPlatformsError] = useState<string | null>(null);
  const [platformId, setPlatformId] = useState<string | null>(null);
  const [current, setCurrent] = useState<LabImport | null>(null);
  const access = useLabToken(current?.platform ?? platformId);
  const { token } = access;
  const [connected, setConnected] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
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
      access.accepted();
    } catch (err) {
      if (tokenRefused(err)) access.forget();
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
          <CardHead
            mark={<ScopeIcon kind={current.scope_kind} size={40} width={22} />}
            title={current.scope_name}
            subtitle={`${SCOPE_KINDS[current.scope_kind].one} on ${platform?.label ?? 'LabID'}`}
            right={<LabIDLogo size={30} />}
          />
          <LabImportProgress current={current} pollError={pollError} />
          {resumeError && <ErrorNote>{resumeError}</ErrorNote>}
          {current.status === 'incomplete' && (
            <LabTokenInput label={platform?.label ?? 'LabID'} access={access} />
          )}
          <Group justify="flex-end">
            {current.status === 'incomplete' && (
              <Button
                variant="default"
                leftSection={<Icon icon="mdi:refresh" width={16} />}
                onClick={resume} loading={resuming} disabled={!token.trim()}>
                Try again
              </Button>
            )}
            <Button
              rightSection={<Icon icon="mdi:arrow-right" width={16} />}
              onClick={openBuilder}
              disabled={current.status === 'running' || current.copied_count === 0}
              data-testid="lab-open-builder"
            >
              {current.status === 'incomplete' ? 'Continue with the copied files' : 'Build the project'}
            </Button>
          </Group>
          <IconLine icon="mdi:lock-outline" color="gray" title="The project will be private">
            The copy then follows Depictio&apos;s permissions, not those of {platform?.label ?? 'LabID'}.
          </IconLine>
        </Stack>
      </Paper>
    );
  } else if (connected && platform) {
    content = (
      <Browser
        key={platform.id}
        platform={platform}
        token={token}
        onAccepted={access.accepted}
        onRefused={(message) => {
          access.forget();
          setRefused(message);
          setConnected(false);
        }}
        onStarted={setCurrent}
        onDisconnect={() => {
          setConnected(false);
          access.forget();
        }}
      />
    );
  } else {
    content = (
      <Stack maw={520} mx="auto">
        {open.length > 0 && (
          <Paper withBorder p="lg" data-testid="lab-open-imports">
            <Stack gap="sm">
              <CardHead
                mark={<LightIcon icon="mdi:progress-clock" color="gray" size="lg" width={19} />}
                title="Imports without a project"
                subtitle="Files already copied, ready to build from"
              />
              {open.map((entry) => (
                <Group key={entry.id} justify="space-between" wrap="nowrap">
                  <IconLine
                    icon={SCOPE_KINDS[entry.scope_kind].icon}
                    color={LAB_COLOR}
                    title={entry.scope_name}
                  >
                    {entry.copied_count} of {plural(entry.file_count, 'file')} copied
                  </IconLine>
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
            if (!token.trim() || !platform) return;
            setRefused(null);
            setConnected(true);
          }}
        >
          <Stack>
            <CardHead
              mark={<LabIDLogo size={44} />}
              title={`Connect to ${platform?.label ?? 'the platform'}`}
              subtitle="Copy files you can read there and make a project from them."
              right={
                platform && (
                  <Button
                    component="a"
                    href={platform.url}
                    target="_blank"
                    rel="noreferrer"
                    size="xs"
                    variant="subtle"
                    color="gray"
                    rightSection={<Icon icon="mdi:open-in-new" width={14} />}
                    style={{ flexShrink: 0 }}
                  >
                    Open
                  </Button>
                )
              }
            />
            <IconLine icon="mdi:eye-outline" color={LAB_COLOR} title="Read only">
              Nothing is changed on {platform?.label ?? 'the platform'}.
            </IconLine>
            <IconLine icon="mdi:shield-key-outline" color={LAB_COLOR} title="Your own access">
              You only see what your account can read.
            </IconLine>
            <IconLine icon="mdi:lock-outline" color={LAB_COLOR} title="A private project">
              You choose later who can see it.
            </IconLine>
            {platforms.length > 1 && (
              <Select
                label="Platform"
                value={platformId}
                onChange={setPlatformId}
                allowDeselect={false}
                data={platforms.map((entry) => ({ value: entry.id, label: entry.label }))}
              />
            )}
            {refused && <ErrorNote>{refused}</ErrorNote>}
            <LabTokenInput label={platform?.label ?? 'the platform'} access={access} />
            <Group justify="flex-end">
              <Button
                type="submit"
                rightSection={<Icon icon="mdi:arrow-right" width={16} />} disabled={!token.trim()} data-testid="lab-connect">
                Connect
              </Button>
            </Group>
          </Stack>
        </form>
        </Paper>
      </Stack>
    );
  }

  const label = platform?.label ?? 'LabID';
  const step = current ? 2 : connected ? 1 : 0;
  const body = (
    <Stack gap="lg">
      <BuilderStepper
        steps={STEPS}
        color={glass ? palettes.projects : undefined}
        active={step}
        reasonFor={(target) => {
          if (target === step) return null;
          if (target > step) return NEXT_REASONS[step];
          return current?.status === 'running' ? 'Wait for the copy to finish.' : null;
        }}
        onSelect={(target) => {
          setCurrent(null);
          // Without a token (an import continued after a reload) there is
          // nothing to choose from: back to the first step.
          setConnected(target === 1 && token.trim() !== '');
        }}
      />
      {content}
    </Stack>
  );
  const back = (variant: 'default' | 'subtle') => (
    <Button
      component="a"
      href={appUrl('/projects')}
      variant={variant}
      color="gray"
      leftSection={<Icon icon="mdi:arrow-left" width={16} />}
    >
      Back to Projects
    </Button>
  );

  if (glass) {
    return (
      <GlassPage
        section="projects"
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10 }}>
            Import from {label}
            <LabIDLogo size={30} />
          </span>
        }
        description="Choose files on the lab platform, copy them, then build a project from the copy."
        crumbs={[{ label: `Import from ${label}` }]}
        actions={back('default')}
      >
        {body}
      </GlassPage>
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
            <LabIDLogo size={26} />
            <Title order={3} c={accent.secondary}>
              Import from {label}
            </Title>
          </Group>
          <Group gap="sm" wrap="nowrap">
            <ThemeToggle />
            {back('subtle')}
          </Group>
        </Group>
      </AppShell.Header>
      <AppShell.Navbar p="md">
        <AppSidebar active="projects" />
      </AppShell.Navbar>
      <AppShell.Main>
        <Container size="xl" px={0}>
          {body}
        </Container>
      </AppShell.Main>
    </AppShell>
  );
};

export default LabImportPage;
