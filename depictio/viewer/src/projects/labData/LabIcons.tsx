/**
 * How LabID looks here: its own mark, and its own glyph for each kind of
 * object (a microscope for a study, a diagram for a project, a database for
 * data), as light icons in the blue of its interface. The page's actions keep
 * Depictio's colours.
 */
import React from 'react';
import { Group, Image, Stack, Text, ThemeIcon } from '@mantine/core';
import type { MantineSize } from '@mantine/core';
import { Icon } from '@iconify/react';
import { appUrl } from 'depictio-react-core';
import type { LabScopeKind } from 'depictio-react-core';

export const LAB_COLOR = 'blue';

export const SCOPE_KINDS: Record<LabScopeKind, { icon: string; one: string; many: string }> = {
  study: { icon: 'mdi:microscope', one: 'Study', many: 'Studies' },
  project: { icon: 'mdi:graph-outline', one: 'Project', many: 'Projects' },
  collection: { icon: 'mdi:database-outline', one: 'Collection', many: 'Collections' },
};

/** LabID's mark: one blue that reads on light and dark alike. */
export const LabIDLogo: React.FC<{ size?: number }> = ({ size = 24 }) => (
  <Image
    src={appUrl(`${import.meta.env.BASE_URL}logos/labid.png`)}
    alt=""
    w={size}
    h={size}
    fit="contain"
    style={{ flexShrink: 0, display: 'inline-block' }}
  />
);

/** A tinted icon: the one form every icon of these pages takes. */
export const LightIcon: React.FC<{
  icon: string;
  color?: string;
  size?: MantineSize | number;
  width?: number;
}> = ({ icon, color, size = 'md', width = 16 }) => (
  <ThemeIcon variant="light" color={color} size={size} radius="md" style={{ flexShrink: 0 }}>
    <Icon icon={icon} width={width} />
  </ThemeIcon>
);

export const ScopeIcon: React.FC<{ kind: LabScopeKind; size?: MantineSize | number; width?: number }> = ({
  kind,
  ...rest
}) => <LightIcon icon={SCOPE_KINDS[kind].icon} color={LAB_COLOR} {...rest} />;

const FILE_LOOKS: [RegExp, string, string | undefined][] = [
  [/\.(tsv|csv|txt|tab)(\.|$)/i, 'mdi:file-delimited-outline', undefined],
  [/\.(png|jpe?g|svg|gif|tiff?)$/i, 'mdi:file-image-outline', 'grape'],
  [/\.(html?|json|ya?ml|xml)$/i, 'mdi:file-code-outline', 'orange'],
  [/\.(gz|zip|tar|bz2|xz)$/i, 'mdi:folder-zip-outline', 'yellow'],
];

/** The icon and palette of a file, from its name; a table takes the page's own colour. */
export function fileLook(path: string): { icon: string; color?: string } {
  const found = FILE_LOOKS.find(([pattern]) => pattern.test(path));
  return found
    ? { icon: found[1], color: found[2] }
    : { icon: 'mdi:file-document-outline', color: 'gray' };
}

/** A light icon, a line of text and what it means. */
export const IconLine: React.FC<{
  icon: string;
  color?: string;
  title: React.ReactNode;
  children?: React.ReactNode;
  testId?: string;
}> = ({ icon, color, title, children, testId }) => (
  <Group gap="sm" wrap="nowrap" align="center" data-testid={testId}>
    <LightIcon icon={icon} color={color} />
    <Stack gap={0} style={{ minWidth: 0 }}>
      <Text size="sm" fw={500} lh={1.35}>
        {title}
      </Text>
      {children && (
        <Text size="xs" c="dimmed" lh={1.35}>
          {children}
        </Text>
      )}
    </Stack>
  </Group>
);

/** The head of a card: an icon or the mark, a title, and what the card is for. */
export const CardHead: React.FC<{
  mark: React.ReactNode;
  title: React.ReactNode;
  subtitle?: React.ReactNode;
  right?: React.ReactNode;
}> = ({ mark, title, subtitle, right }) => (
  <Group justify="space-between" wrap="nowrap" align="center" gap="sm">
    <Group gap="sm" wrap="nowrap" style={{ minWidth: 0 }}>
      {mark}
      <Stack gap={0} style={{ minWidth: 0 }}>
        <Text fw={600} lh={1.3} style={{ overflowWrap: 'anywhere' }}>
          {title}
        </Text>
        {subtitle && (
          <Text size="xs" c="dimmed" lh={1.35} lineClamp={2}>
            {subtitle}
          </Text>
        )}
      </Stack>
    </Group>
    {right}
  </Group>
);

/** Nothing to show yet, and why. */
export const EmptyNote: React.FC<{ icon: string; color?: string; children: React.ReactNode }> = ({
  icon,
  color = 'gray',
  children,
}) => (
  <Stack align="center" gap="sm" py="xl">
    <LightIcon icon={icon} color={color} size={48} width={26} />
    <Text size="sm" c="dimmed" ta="center" maw={340}>
      {children}
    </Text>
  </Stack>
);
