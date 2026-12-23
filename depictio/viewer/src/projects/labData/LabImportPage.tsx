/**
 * Import from a lab data platform (LabID): connect with one's own token, choose
 * a study, a project or a collection, tick files, copy them. The Project
 * Builder then opens on the copy, like on any folder.
 */
import React, { useCallback, useEffect, useState } from 'react';
import {
  AppShell,
  Button,
  Checkbox,
  Center,
  Container,
  Group,
  Loader,
  Paper,
  Select,
  Stack,
  Text,
  Title,
} from '@mantine/core';
import { Icon } from '@iconify/react';
import {
  appUrl,
  listLabPlatforms,
  listOpenLabImports,
  pullLabImport,
  shareLabImport,
  useBrandAccents,
  writeBuilderHandoff,
} from 'depictio-react-core';
import type {
  LabImport,
  LabPlatform,
} from 'depictio-react-core';

import { usePageTitle } from '../../branding';
import { AppSidebar, ThemeToggle } from '../../chrome';
import { GlassPage, useGlassPages } from '../../chrome/variants/glass/pages';
import { useSectionPalettes } from '../../chrome/variants/glass/pages/GlassPage';
import { BuilderStepper } from '../builder/BuilderStepper';
import { plural } from '../fromRun/plural';
import { PROJECT_BUILDER_ROUTE } from '../builder/mode';
import { LabBrowser } from './LabBrowser';
import { CardHead, ErrorNote, IconLine, LabIDLogo, LightIcon, SCOPE_KINDS, ScopeIcon } from './LabIcons';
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

const LabImportPage: React.FC = () => {
  usePageTitle('Import from LabID');
  const glass = useGlassPages();
  const palettes = useSectionPalettes();
  const accent = useBrandAccents();
  const [platforms, setPlatforms] = useState<LabPlatform[] | null>(null);
  const [platformsError, setPlatformsError] = useState<string | null>(null);
  const [platformId, setPlatformId] = useState<string | null>(null);
  const [current, setCurrent] = useState<LabImport | null>(null);
  const platform =
    platforms?.find((entry) => entry.id === (current?.platform ?? platformId)) ?? null;
  const access = useLabToken(platform);
  const { token } = access;
  const [connected, setConnected] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const [resumeError, setResumeError] = useState<string | null>(null);
  const [resuming, setResuming] = useState(false);
  const [sharing, setSharing] = useState(false);
  const [shareError, setShareError] = useState<string | null>(null);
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

  const share = async (on: boolean) => {
    if (!current) return;
    setSharing(true);
    setShareError(null);
    try {
      const { share_with_lab } = await shareLabImport(current.id, on);
      // The copy may have moved on meanwhile: only take the choice.
      setCurrent((now) => now && { ...now, share_with_lab });
    } catch (err) {
      setShareError((err as Error).message);
    } finally {
      setSharing(false);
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
            <LabTokenInput platform={platform} access={access} />
          )}
          <IconLine icon="mdi:lock-outline" color="gray" title="The project will be private">
            The copy then follows Depictio&apos;s permissions, not those of {platform?.label ?? 'LabID'}.
          </IconLine>
          {current.lab_group && (
            <Checkbox
              label={`Let ${current.lab_group} see it`}
              description="Its members can open the project, not change it."
              checked={current.share_with_lab}
              onChange={(event) => share(event.currentTarget.checked)}
              disabled={sharing}
              data-testid="lab-share"
            />
          )}
          {shareError && <ErrorNote>{shareError}</ErrorNote>}
          <Group justify="flex-end">
            {current.status === 'incomplete' && (
              <Button
                variant="default"
                leftSection={<Icon icon="mdi:refresh" width={16} />}
                onClick={resume} loading={resuming} disabled={!access.ready}>
                Try again
              </Button>
            )}
            <Button
              rightSection={<Icon icon="mdi:arrow-right" width={16} />}
              onClick={openBuilder}
              disabled={current.status === 'running' || current.copied_count === 0 || sharing}
              data-testid="lab-open-builder"
            >
              {current.status === 'incomplete' ? 'Continue with the copied files' : 'Build the project'}
            </Button>
          </Group>
        </Stack>
      </Paper>
    );
  } else if (connected && platform) {
    content = (
      <LabBrowser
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
            if (!access.ready || !platform) return;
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
            <IconLine icon="mdi:eye-outline" title="Read only">
              Nothing is changed on {platform?.label ?? 'the platform'}.
            </IconLine>
            <IconLine icon="mdi:shield-key-outline" title="Your own access">
              You only see what your account can read.
            </IconLine>
            <IconLine icon="mdi:lock-outline" title="A private project">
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
            <LabTokenInput platform={platform} access={access} />
            <Group justify="flex-end">
              <Button
                type="submit"
                rightSection={<Icon icon="mdi:arrow-right" width={16} />} disabled={!access.ready} data-testid="lab-connect">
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
          setConnected(target === 1 && access.ready);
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
