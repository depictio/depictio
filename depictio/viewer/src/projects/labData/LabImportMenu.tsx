import React from 'react';
import { ActionIcon, Menu, Text } from '@mantine/core';
import { Icon } from '@iconify/react';
import { appUrl } from 'depictio-react-core';

import { useServerInfo } from '../../hooks/useServerInfo';
import { LabIDLogo } from './LabIcons';
import { LAB_IMPORT_ROUTE } from './route';

/** The other ways to start a project, next to "New project". Only shown where
 *  the instance has a lab data platform. */
export const LabImportMenu: React.FC<{
  disabled: boolean;
  size?: 'sm' | 'md';
  color?: string;
}> = ({ disabled, size = 'sm', color }) => {
  const { info } = useServerInfo();
  if (!info?.features?.lab_data) return null;
  return (
    <Menu position="bottom-end" withinPortal disabled={disabled}>
      <Menu.Target>
        <ActionIcon
          size={size === 'md' ? 42 : 36}
          variant="light"
          color={color}
          disabled={disabled}
          aria-label="More ways to start a project"
          data-testid="projects-lab-menu"
        >
          <Icon icon="mdi:chevron-down" width={20} />
        </ActionIcon>
      </Menu.Target>
      <Menu.Dropdown>
        <Menu.Item
          component="a"
          href={appUrl(LAB_IMPORT_ROUTE)}
          leftSection={<LabIDLogo size={26} />}
          data-testid="projects-lab-import"
        >
          Import from LabID
          <Text size="xs" c="dimmed">
            Copy files from a study or a project
          </Text>
        </Menu.Item>
      </Menu.Dropdown>
    </Menu>
  );
};
