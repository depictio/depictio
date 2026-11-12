/**
 * The settings' "Set aside during composition" section: the figures the AI
 * composition kept (they passed every gate) but left off the tab, each with a
 * button that adds it back. A row leaves the list once added, because the
 * entry leaves `set_aside_metadata` (see `setAside.ts`).
 */

import React from 'react';
import { Box, Button, Group, Paper, Stack, Text, ThemeIcon } from '@mantine/core';
import { Icon } from '@iconify/react';
import { componentTypeVisual, type StoredMetadata } from 'depictio-react-core';

interface SetAsidePanelProps {
  items: StoredMetadata[];
  /** Adds the entry with this `index` to the tab (the editor's user action). */
  onAdd: (index: string) => void;
}

const SetAsidePanel: React.FC<SetAsidePanelProps> = ({ items, onAdd }) => (
  <Stack gap="sm" data-testid="set-aside-panel">
    <Text size="sm" c="dimmed">
      Valid figures the AI composition left out. Add one back to this tab.
    </Text>
    {items.map((m) => {
      const visual = componentTypeVisual(m.component_type);
      const title = typeof m.title === 'string' && m.title ? m.title : visual.label;
      return (
        <Paper key={String(m.index)} withBorder p="xs" radius="md" data-testid="set-aside-item">
          <Group justify="space-between" wrap="nowrap" gap="sm">
            <Group gap="sm" wrap="nowrap" style={{ minWidth: 0 }}>
              <ThemeIcon variant="light" size="lg" radius="md">
                <Icon icon={visual.icon} width={18} />
              </ThemeIcon>
              <Box style={{ minWidth: 0 }}>
                <Text size="sm" fw={500} truncate>
                  {title}
                </Text>
                {typeof m.tag === 'string' && m.tag && (
                  <Text size="xs" c="dimmed" truncate>
                    {m.tag}
                  </Text>
                )}
              </Box>
            </Group>
            <Button
              size="compact-sm"
              variant="light"
              style={{ flexShrink: 0 }}
              leftSection={<Icon icon="mdi:plus" width={14} />}
              onClick={() => onAdd(String(m.index))}
              aria-label={`Add ${title} to tab`}
              data-testid="set-aside-add"
            >
              Add to tab
            </Button>
          </Group>
        </Paper>
      );
    })}
  </Stack>
);

export default SetAsidePanel;
