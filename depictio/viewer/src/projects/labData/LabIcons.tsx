/**
 * How LabID looks here: its own mark, and the very glyphs of its interface
 * (Font Awesome solid: `getModelIconClasses` and `matchFileExtensionToIconClasses`
 * in labid-ui). An icon without a colour takes the page's own, teal on Projects;
 * only the mark keeps LabID's blue.
 */
import React from 'react';
import { Alert, Group, Image, Stack, Text, ThemeIcon } from '@mantine/core';
import type { MantineSize } from '@mantine/core';
import { Icon } from '@iconify/react';
import { appUrl } from 'depictio-react-core';
import type { LabScopeKind } from 'depictio-react-core';

export const DATASET_ICON = 'fa6-solid:database';

export const SCOPE_KINDS: Record<LabScopeKind, { icon: string; one: string; many: string }> = {
  study: { icon: 'fa6-solid:microscope', one: 'Study', many: 'Studies' },
  project: { icon: 'fa6-solid:diagram-project', one: 'Project', many: 'Projects' },
  collection: { icon: 'fa6-solid:layer-group', one: 'Collection', many: 'Collections' },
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
}) => <LightIcon icon={SCOPE_KINDS[kind].icon} {...rest} />;

const FILE_LOOKS: [RegExp, string, string | undefined][] = [
  [/\.(tsv|csv|txt|tab)(\.|$)/i, 'fa6-solid:file-csv', undefined],
  [/\.(png|jpe?g|svg|gif|tiff?)$/i, 'fa6-solid:file-image', 'grape'],
  [/\.(html?|json|ya?ml|xml)$/i, 'fa6-solid:file-code', 'orange'],
  [/\.(gz|zip|tar|bz2|xz)$/i, 'fa6-solid:file-zipper', 'yellow'],
];

/** The icon and palette of a file, from its name; a table takes the page's own colour. */
export function fileLook(path: string): { icon: string; color?: string } {
  const found = FILE_LOOKS.find(([pattern]) => pattern.test(path));
  return found
    ? { icon: found[1], color: found[2] }
    : { icon: 'fa6-solid:file-lines', color: 'gray' };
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
  color,
  children,
}) => (
  <Stack align="center" gap="sm" py="xl">
    <LightIcon icon={icon} color={color} size={48} width={26} />
    <Text size="sm" c="dimmed" ta="center" maw={340}>
      {children}
    </Text>
  </Stack>
);

/** What went wrong. */
export const ErrorNote: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <Alert variant="light" color="red" icon={<Icon icon="mdi:alert-circle-outline" width={18} />} role="alert">
    {children}
  </Alert>
);
