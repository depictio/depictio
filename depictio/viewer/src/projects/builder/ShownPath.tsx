/**
 * A path written short: relative to where `depictio project-builder` was
 * started (`viralrecon-runs/project.yaml`), else under `~`, else with its
 * middle cut when long. The whole path is one hover or one copy away.
 */
import React from 'react';
import { ActionIcon, Code, CopyButton, Group, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';

import { middleEllipsis, relativeToFolder, shortenHome, useBrandAccents } from 'depictio-react-core';

/** `path` as shown: relative to `launchDir` when under it, else `~/...`, then
 *  middle-ellipsised past `maxLength`. */
export function shownPath(
  path: string,
  options: { launchDir?: string | null; home?: string | null; maxLength?: number } = {},
): string {
  const { launchDir, home, maxLength = 56 } = options;
  const relative = launchDir ? relativeToFolder(launchDir, path) : null;
  if (relative !== null) return middleEllipsis(relative || '.', maxLength);
  return middleEllipsis(shortenHome(path, home), maxLength);
}

export const ShownPath: React.FC<{
  path: string;
  launchDir?: string | null;
  home?: string | null;
  maxLength?: number;
  /** A copy button (the full path). */
  copy?: boolean;
  testId?: string;
}> = ({ path, launchDir, home, maxLength, copy = true, testId }) => {
  const accent = useBrandAccents();
  return (
    <Group gap={2} wrap="nowrap" component="span" style={{ display: 'inline-flex', verticalAlign: 'middle' }}>
      <Tooltip label={path} withArrow multiline maw={420} style={{ wordBreak: 'break-all' }}>
        <Code data-testid={testId} data-full-path={path} style={{ whiteSpace: 'nowrap' }}>
          {shownPath(path, { launchDir, home, maxLength })}
        </Code>
      </Tooltip>
      {copy && (
        <CopyButton value={path} timeout={1500}>
          {({ copied, copy: doCopy }) => (
            <Tooltip label={copied ? 'Copied' : 'Copy the full path'} withArrow>
              <ActionIcon
                variant="subtle"
                size="xs"
                color={copied ? accent.secondary : 'gray'}
                onClick={doCopy}
                aria-label="Copy the full path"
                data-testid={testId ? `${testId}-copy` : undefined}
              >
                <Icon icon={copied ? 'mdi:check' : 'mdi:content-copy'} width={13} />
              </ActionIcon>
            </Tooltip>
          )}
        </CopyButton>
      )}
    </Group>
  );
};
