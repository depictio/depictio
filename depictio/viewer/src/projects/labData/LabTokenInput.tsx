import React from 'react';
import { PasswordInput } from '@mantine/core';
import { Icon } from '@iconify/react';

/** The user's own token. Held by the page while it is open, stored nowhere. */
export const LabTokenInput: React.FC<{
  label: string;
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
}> = ({ label, value, onChange, disabled }) => (
  <PasswordInput
    label={`${label} token`}
    description="Used for this import only. Depictio does not keep it."
    leftSection={<Icon icon="mdi:key-outline" width={16} />}
    value={value}
    onChange={(event) => onChange(event.currentTarget.value)}
    disabled={disabled}
    autoComplete="new-password"
    data-1p-ignore
    data-lpignore="true"
    data-testid="lab-token"
  />
);
