import React, { useEffect, useState } from 'react';
import { Button, Checkbox, Group, PasswordInput, Stack } from '@mantine/core';
import { Icon } from '@iconify/react';
import {
  apiErrorCode,
  forgetLabToken,
  keepLabToken,
  keptLabToken,
  saveLabConnection,
} from 'depictio-react-core';
import type { LabPlatform } from 'depictio-react-core';

import { IconLine } from './LabIcons';

type Source = 'typed' | 'tab' | 'profile';

/** The user's token for one platform: the one this tab kept, the one kept in
 *  the profile (sent as an empty string), or the one typed. */
export function useLabToken(platform: LabPlatform | null) {
  const [token, setToken] = useState('');
  const [source, setSource] = useState<Source>('typed');
  const [remember, setRemember] = useState(false);
  useEffect(() => {
    const found = platform ? keptLabToken(platform.id) : '';
    setToken(found);
    setRemember(false);
    if (found) setSource('tab');
    else setSource(platform?.connection ? 'profile' : 'typed');
  }, [platform]);
  return {
    token,
    source,
    ready: source === 'profile' || token.trim() !== '',
    setToken,
    remember,
    setRemember,
    /** The platform answered to it: no need to ask for it again. */
    accepted: () => {
      if (!platform || source !== 'typed' || !token) return;
      keepLabToken(platform.id, token);
      setSource('tab');
      // The tab has it already: a failure only means asking again next time.
      if (remember) saveLabConnection(platform.id, token).catch(() => undefined);
    },
    /** Ask for another one. The profile's stays until it is replaced there. */
    forget: () => {
      if (platform) forgetLabToken(platform.id);
      setToken('');
      setSource('typed');
    },
  };
}

export type LabToken = ReturnType<typeof useLabToken>;

/** Whether the platform refused the token itself, so that keeping it is useless. */
export const tokenRefused = (err: unknown): boolean =>
  ['lab_token_refused', 'lab_token_missing'].includes(apiErrorCode(err) ?? '');

/** Asks for the token, or says that there is one. */
export const LabTokenInput: React.FC<{
  platform: LabPlatform | null;
  access: LabToken;
  disabled?: boolean;
}> = ({ platform, access, disabled }) => {
  const label = platform?.label ?? 'LabID';
  if (access.source !== 'typed') {
    return (
      <Group justify="space-between" wrap="nowrap" data-testid="lab-token-kept">
        <IconLine icon="mdi:key-outline" color="green" title={`Connected to ${label}`}>
          {access.source === 'profile'
            ? `As ${platform?.connection?.username}, with the token kept in your profile.`
            : 'This tab keeps your token until you close it or sign out.'}
        </IconLine>
        <Button
          size="compact-sm"
          variant="subtle"
          color="gray"
          onClick={access.forget}
          disabled={disabled}
          style={{ flexShrink: 0 }}
        >
          Change token
        </Button>
      </Group>
    );
  }
  return (
    <Stack gap="xs">
      <PasswordInput
        label={`${label} token`}
        description="Asked once: this tab keeps it until you close it."
        leftSection={<Icon icon="mdi:key-outline" width={16} />}
        value={access.token}
        onChange={(event) => access.setToken(event.currentTarget.value)}
        disabled={disabled}
        autoComplete="new-password"
        data-1p-ignore
        data-lpignore="true"
        data-testid="lab-token"
      />
      {platform?.can_remember && (
        <Checkbox
          size="xs"
          label="Keep it in my profile"
          description="Encrypted on the server, until you disconnect there."
          checked={access.remember}
          onChange={(event) => access.setRemember(event.currentTarget.checked)}
          disabled={disabled}
          data-testid="lab-token-remember"
        />
      )}
    </Stack>
  );
};
