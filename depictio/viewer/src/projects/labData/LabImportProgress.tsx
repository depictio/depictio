import React from 'react';
import { Alert, List, Progress, Stack, Text } from '@mantine/core';
import { Icon } from '@iconify/react';
import type { LabImport } from 'depictio-react-core';

import { plural } from '../fromRun/plural';

/** How far a copy is, and the files it could not bring. */
export const LabImportProgress: React.FC<{ current: LabImport; pollError?: string | null }> = ({
  current,
  pollError,
}) => {
  const handled = current.copied_count + current.failed_count + current.unavailable_count;
  const share = current.file_count ? (handled / current.file_count) * 100 : 0;
  const left = current.failed_count + current.unavailable_count;
  return (
    <Stack gap="xs" data-testid="lab-import-progress" data-state={current.status}>
      <Text size="sm" aria-live="polite">
        {current.copied_count} of {plural(current.file_count, 'file')} copied
        {current.status === 'running' ? '…' : '.'}
      </Text>
      <Progress
        value={share}
        animated={current.status === 'running'}
        color={current.status === 'incomplete' ? 'orange' : undefined}
        aria-label="Files copied"
      />
      {pollError && current.status === 'running' && (
        <Text size="xs" c="dimmed">
          The server did not answer just now. Trying again.
        </Text>
      )}
      {current.error && (
        <Alert color="orange" icon={<Icon icon="mdi:alert-outline" width={18} />}>
          {current.error}
        </Alert>
      )}
      {left > 0 && current.status !== 'running' && (
        <Stack gap={4}>
          <Text size="sm">{plural(left, 'file')} not copied:</Text>
          <List size="xs">
            {current.problems.map((problem) => (
              <List.Item key={problem.path}>
                {problem.path}: {problem.reason}
              </List.Item>
            ))}
          </List>
          {left > current.problems.length && (
            <Text size="xs" c="dimmed">
              and {left - current.problems.length} more
            </Text>
          )}
        </Stack>
      )}
    </Stack>
  );
};
