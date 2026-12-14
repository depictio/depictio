import React from 'react';
import { Affix, Badge, Button, Group, Paper, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';
import { appPathname, appUrl, isInternalReadonly, readonlyScope } from 'depictio-react-core';

import { rememberReturnTo } from './postAuthTarget';

const COPY = {
  internal: {
    badge: 'Internal read-only access',
    tip: 'You are browsing without an account from an internal network. Only the projects their owners opened to it are shown, and nothing can be changed.',
  },
  public: {
    badge: 'Public read-only access',
    tip: 'You are browsing without an account. Only the projects their owners made public are shown, and nothing can be changed.',
  },
} as const;

/**
 * Always-visible marker for a visitor browsing read-only without an account,
 * from an internal network (#1526) or among the instance's public projects. Not dismissible: it is the only sign
 * that what they see is limited to the projects opened to the network, and
 * that nothing they do here is saved. Sign-in stays one click away.
 */
const InternalReadonlyMarker: React.FC = () => {
  // Read once: entering or leaving the mode always navigates.
  const [active] = React.useState(isInternalReadonly);
  const [scope] = React.useState(readonlyScope);
  const copy = COPY[scope];
  if (!active || appPathname().startsWith('/auth')) return null;

  const signIn = () => {
    rememberReturnTo();
    window.location.assign(appUrl('/auth'));
  };

  return (
    <Affix position={{ bottom: 16, left: '50%' }} zIndex={300} style={{ transform: 'translateX(-50%)' }}>
      <Paper withBorder shadow="sm" radius="xl" px="sm" py={6} data-testid="internal-readonly-marker">
        <Group gap="sm" wrap="nowrap">
          <Tooltip
            multiline
            w={300}
            label={copy.tip}
          >
            <Badge
              variant="light"
              size="lg"
              leftSection={<Icon icon="mdi:shield-lock-outline" width={14} />}
              style={{ textTransform: 'none' }}
            >
              {copy.badge}
            </Badge>
          </Tooltip>
          <Button size="compact-sm" variant="subtle" onClick={signIn} data-testid="internal-readonly-sign-in">
            Sign in
          </Button>
        </Group>
      </Paper>
    </Affix>
  );
};

export default InternalReadonlyMarker;
