import React, { useEffect, useState } from 'react';
import { Button, Group, PasswordInput } from '@mantine/core';
import { Icon } from '@iconify/react';
import { apiErrorCode, forgetLabToken, keepLabToken, keptLabToken } from 'depictio-react-core';

import { IconLine } from './LabIcons';

/** The user's token for one platform: the one this tab kept, or the one typed. */
export function useLabToken(platform: string | null) {
  const [token, setToken] = useState('');
  const [kept, setKept] = useState(false);
  useEffect(() => {
    const found = platform ? keptLabToken(platform) : '';
    setToken(found);
    setKept(found !== '');
  }, [platform]);
  return {
    token,
    kept,
    setToken,
    /** The platform answered to it: no need to ask for it again in this tab. */
    accepted: () => {
      if (!platform || !token) return;
      keepLabToken(platform, token);
      setKept(true);
    },
    forget: () => {
      if (platform) forgetLabToken(platform);
      setToken('');
      setKept(false);
    },
  };
}

export type LabToken = ReturnType<typeof useLabToken>;

/** Whether the platform refused the token itself, so that keeping it is useless. */
export const tokenRefused = (err: unknown): boolean =>
  apiErrorCode(err) === 'lab_token_refused';

/** Asks for the token, or says that there is one. */
export const LabTokenInput: React.FC<{
  label: string;
  access: LabToken;
  disabled?: boolean;
}> = ({ label, access, disabled }) =>
  access.kept ? (
    <Group justify="space-between" wrap="nowrap" data-testid="lab-token-kept">
      <IconLine icon="mdi:key-outline" color="green" title={`Connected to ${label}`}>
        This tab keeps your token until you close it or sign out.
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
  ) : (
    <PasswordInput
      label={`${label} token`}
      description="Asked once: this tab keeps it until you close it. Depictio's server does not."
      leftSection={<Icon icon="mdi:key-outline" width={16} />}
      value={access.token}
      onChange={(event) => access.setToken(event.currentTarget.value)}
      disabled={disabled}
      autoComplete="new-password"
      data-1p-ignore
      data-lpignore="true"
      data-testid="lab-token"
    />
  );
