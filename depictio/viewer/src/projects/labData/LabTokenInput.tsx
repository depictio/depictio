import React from 'react';
import { PasswordInput } from '@mantine/core';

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
    value={value}
    onChange={(event) => onChange(event.currentTarget.value)}
    disabled={disabled}
    autoComplete="new-password"
    data-1p-ignore
    data-lpignore="true"
    data-testid="lab-token"
  />
);
