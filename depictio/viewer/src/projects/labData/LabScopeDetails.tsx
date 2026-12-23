import React from 'react';
import {
  ActionIcon,
  Anchor,
  Badge,
  Button,
  Collapse,
  CopyButton,
  Group,
  SimpleGrid,
  Spoiler,
  Stack,
  Text,
  Tooltip,
} from '@mantine/core';
import { useLocalStorage } from '@mantine/hooks';
import { Icon } from '@iconify/react';
import { appUrl } from 'depictio-react-core';
import type { LabScope } from 'depictio-react-core';

import { formatDate } from '../../lib/datetime';
import { plural } from '../fromRun/plural';
import { CardHead, DATASET_ICON, SCOPE_KINDS, ScopeIcon } from './LabIcons';

/** The page's own colour: Mantine's links are blue in the dark scheme. */
const LINK = 'var(--mantine-primary-color-light-color)';

export const Fact: React.FC<{ icon: string; name: string; children: React.ReactNode }> = ({
  icon,
  name,
  children,
}) => (
  <Stack gap={2} style={{ minWidth: 0 }}>
    <Group gap={5} wrap="nowrap" c="dimmed">
      {/* Font Awesome fills its box, Material leaves a margin. */}
      <Icon icon={icon} width={icon.startsWith('fa6') ? 11 : 13} style={{ flexShrink: 0 }} />
      <Text size="xs">{name}</Text>
    </Group>
    <Text size="sm" component="div" style={{ overflowWrap: 'anywhere' }}>
      {children}
    </Text>
  </Stack>
);

/** Links to the projects already made from a study here. */
export const MadeProjects: React.FC<{ projects: LabScope['projects'] }> = ({ projects }) => (
  <Group gap="xs" data-testid="lab-made-projects">
    <Badge variant="light" color="green" tt="none" leftSection={<Icon icon="mdi:check" width={12} />}>
      Already in Depictio
    </Badge>
    {projects.map((project) => (
      <Anchor c={LINK} key={project.id} size="sm" href={appUrl(`/projects/${project.id}`)}>
        {project.name}
      </Anchor>
    ))}
  </Group>
);

/** What the platform says of the chosen study, project or collection. */
export const LabScopeDetails: React.FC<{
  scope: LabScope;
  platformLabel: string;
  /** List the studies of a project. */
  onProject: (id: string, name: string) => void;
}> = ({ scope, platformLabel, onProject }) => {
  const kind = SCOPE_KINDS[scope.kind];
  const { parent, parent_id: parentId } = scope;
  const [open, setOpen] = useLocalStorage({ key: 'depictio-lab-details-open', defaultValue: true });
  return (
    <Stack gap="sm" data-testid="lab-scope-details">
      <CardHead
        mark={<ScopeIcon kind={scope.kind} size={40} width={22} />}
        title={scope.name}
        subtitle={[kind.one, scope.owner, scope.lab].filter(Boolean).join(' · ')}
        right={
          scope.web_url && (
            <Button
              component="a"
              href={scope.web_url}
              target="_blank"
              rel="noreferrer"
              size="xs"
              variant="subtle"
              color="gray"
              rightSection={<Icon icon="mdi:open-in-new" width={14} />}
              style={{ flexShrink: 0 }}
            >
              Open in {platformLabel}
            </Button>
          )
        }
      />
      {scope.projects.length > 0 && <MadeProjects projects={scope.projects} />}
      <Button
        variant="subtle"
        color="gray"
        size="compact-sm"
        justify="flex-start"
        style={{ alignSelf: 'flex-start' }}
        leftSection={<Icon icon={open ? 'mdi:chevron-down' : 'mdi:chevron-right'} width={16} />}
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        data-testid="lab-details-toggle"
      >
        Metadata
      </Button>
      <Collapse in={open}>
        <Stack gap="sm">
          {scope.description && (
            <Spoiler maxHeight={66} showLabel="Show more" hideLabel="Show less" fz="sm">
              <Text size="sm" style={{ whiteSpace: 'pre-line', overflowWrap: 'anywhere' }}>
                {scope.description}
              </Text>
            </Spoiler>
          )}
          <SimpleGrid cols={{ base: 1, xs: 2, lg: 3 }} spacing="md" verticalSpacing="sm">
            {scope.owner && (
              <Fact icon="mdi:account-outline" name="Owner">
                {scope.owner}
              </Fact>
            )}
            {scope.lab && (
              <Fact icon="mdi:account-group-outline" name="Lab">
                {scope.lab}
              </Fact>
            )}
            {parent && (
              <Fact icon={SCOPE_KINDS.project.icon} name="Project">
                {parentId ? (
                  <Tooltip label="See its studies" withArrow>
                    <Anchor c={LINK}
                      component="button"
                      type="button"
                      size="sm"
                      ta="left"
                      onClick={() => onProject(parentId, parent)}
                    >
                      {parent}
                    </Anchor>
                  </Tooltip>
                ) : (
                  parent
                )}
              </Fact>
            )}
            {scope.kind === 'project' && scope.study_count != null && (
              <Fact icon={SCOPE_KINDS.study.icon} name="Studies">
                <Anchor c={LINK}
                  component="button"
                  type="button"
                  size="sm"
                  onClick={() => onProject(scope.id, scope.name)}
                  data-testid="lab-project-studies"
                >
                  See {plural(scope.study_count, 'study', 'studies')}
                </Anchor>
              </Fact>
            )}
            {scope.dataset_count != null && (
              <Fact icon={DATASET_ICON} name="Datasets">
                {scope.dataset_count}
              </Fact>
            )}
            {scope.created && (
              <Fact icon="mdi:calendar-plus-outline" name="Created">
                {formatDate(scope.created)}
              </Fact>
            )}
            {scope.modified && (
              <Fact icon="mdi:calendar-edit-outline" name="Modified">
                {formatDate(scope.modified)}
              </Fact>
            )}
            {scope.details.map(({ name, value }) => (
              <Fact key={`${name}:${value}`} icon="mdi:tag-outline" name={name}>
                {value}
              </Fact>
            ))}
          </SimpleGrid>
          <Group gap={6} wrap="nowrap">
            <Text size="xs" c="dimmed">
              {kind.one} ID
            </Text>
            <Text size="xs" ff="monospace" style={{ overflowWrap: 'anywhere' }}>
              {scope.id}
            </Text>
            <CopyButton value={scope.id} timeout={1500}>
              {({ copied, copy }) => (
                <Tooltip label={copied ? 'Copied' : 'Copy the ID'} withArrow>
                  <ActionIcon
                    size="sm"
                    variant="subtle"
                    color={copied ? 'green' : 'gray'}
                    onClick={copy}
                    aria-label="Copy the ID"
                  >
                    <Icon icon={copied ? 'mdi:check' : 'mdi:content-copy'} width={14} />
                  </ActionIcon>
                </Tooltip>
              )}
            </CopyButton>
          </Group>
        </Stack>
      </Collapse>
    </Stack>
  );
};
