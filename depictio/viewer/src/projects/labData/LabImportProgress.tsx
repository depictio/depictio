import React from 'react';
import { Alert, Group, Progress, ScrollArea, Stack, Text } from '@mantine/core';
import { Icon } from '@iconify/react';
import type { LabImport } from 'depictio-react-core';

import { fileSize } from '../fromRun/fileSize';
import { plural } from '../fromRun/plural';
import { IconLine } from './LabIcons';

const LOOK = {
  running: { icon: 'mdi:tray-arrow-down', color: undefined },
  ready: { icon: 'mdi:check-circle-outline', color: 'green' },
  incomplete: { icon: 'mdi:alert-outline', color: 'orange' },
} as const;

/** How far a copy is, and the files it could not bring. */
export const LabImportProgress: React.FC<{ current: LabImport; pollError?: string | null }> = ({
  current,
  pollError,
}) => {
  const running = current.status === 'running';
  const left = current.failed_count + current.unavailable_count;
  const share = current.file_count ? ((current.copied_count + left) / current.file_count) * 100 : 0;
  const look = LOOK[current.status];
  return (
    <Stack gap="sm" data-testid="lab-import-progress" data-state={current.status}>
      <div aria-live="polite">
        <IconLine
          icon={look.icon}
          color={look.color}
          title={`${current.copied_count} of ${plural(current.file_count, 'file')} copied`}
        >
          {running && pollError
            ? 'The server did not answer just now. Trying again.'
            : `${fileSize(current.total_bytes)} in all${running ? '. You can leave this page: the copy goes on.' : ''}`}
        </IconLine>
      </div>
      <Progress
        value={share}
        animated={running}
        color={look.color}
        aria-label="Files copied"
      />
      {current.error && (
        <Alert variant="light" color="orange" icon={<Icon icon="mdi:alert-outline" width={18} />}>
          {current.error}
        </Alert>
      )}
      {left > 0 && !running && (
        <Stack gap="xs">
          <Text size="sm" fw={500}>
            {plural(left, 'file')} not copied
          </Text>
          <ScrollArea.Autosize mah={220}>
            <Stack gap="xs">
              {current.problems.map((problem) => (
                <IconLine
                  key={problem.path}
                  icon="mdi:file-alert-outline"
                  color="orange"
                  title={problem.path}
                >
                  {problem.reason}
                </IconLine>
              ))}
            </Stack>
          </ScrollArea.Autosize>
          {left > current.problems.length && (
            <Group>
              <Text size="xs" c="dimmed">
                and {left - current.problems.length} more
              </Text>
            </Group>
          )}
        </Stack>
      )}
    </Stack>
  );
};
