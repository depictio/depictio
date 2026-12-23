import React from 'react';
import { ActionIcon, CopyButton, Group, Text, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';

/** An identifier of the platform, whole, with a button to copy it. */
export const LabId: React.FC<{ id: string; label?: string }> = ({ id, label }) => (
  <Group gap={6} wrap="nowrap" style={{ minWidth: 0 }}>
    {label && (
      <Text size="xs" c="dimmed" style={{ flexShrink: 0 }}>
        {label}
      </Text>
    )}
    <Text size="xs" ff="monospace" style={{ overflowWrap: 'anywhere' }}>
      {id}
    </Text>
    <CopyButton value={id} timeout={1500}>
      {({ copied, copy }) => (
        <Tooltip label={copied ? 'Copied' : 'Copy the ID'} withArrow>
          <ActionIcon
            size="sm"
            variant="subtle"
            color={copied ? 'green' : 'gray'}
            onClick={copy}
            aria-label={`Copy ${label ?? 'the ID'}`}
          >
            <Icon icon={copied ? 'mdi:check' : 'mdi:content-copy'} width={14} />
          </ActionIcon>
        </Tooltip>
      )}
    </CopyButton>
  </Group>
);
