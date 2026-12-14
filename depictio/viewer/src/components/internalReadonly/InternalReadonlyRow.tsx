import React, { useState } from 'react';
import { Alert, Button, Checkbox, Group, List, Modal, Stack, Switch, Text } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { Building2 } from 'lucide-react';
import { setInternalAnonymousRead } from 'depictio-react-core';

import { useServerInfo } from '../../hooks/useServerInfo';

/** Whether this instance offers internal read-only access (#1526):
 *  `DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ENABLED` with networks configured. Off
 *  while the answer is pending. */
export function useInternalReadonlyFeature(): boolean {
  const { info } = useServerInfo();
  return info?.features?.internal_readonly === true;
}

const TITLE = 'Internal read-only access';

/**
 * The owner's switch that opens a project to anonymous visitors from the
 * instance's internal networks (#1526), beside visibility on the Permissions
 * page. Turning it on asks for an explicit acknowledgement of what it means;
 * turning it off is immediate. Shown while the instance offers the feature,
 * and on a project that still has it on, so an owner can always close it.
 *
 * `variant="glass"` renders as a `.pm-visibility` row (Paper chrome), the
 * default as a Mantine `Switch` with label and description.
 */
const InternalReadonlyRow: React.FC<{
  projectId: string;
  projectName?: string;
  enabled: boolean;
  canManage: boolean;
  /** Editing is locked (a published project) and the reader is not an admin. */
  lockedForMe?: boolean;
  variant?: 'glass' | 'classic';
  iconStroke?: number;
  onChanged: (enabled: boolean) => void;
}> = ({
  projectId,
  projectName,
  enabled,
  canManage,
  lockedForMe = false,
  variant = 'classic',
  iconStroke,
  onChanged,
}) => {
  const featureOn = useInternalReadonlyFeature();
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [acknowledged, setAcknowledged] = useState(false);
  const [busy, setBusy] = useState(false);

  if (!featureOn && !enabled) return null;

  const apply = async (next: boolean) => {
    setBusy(true);
    try {
      const res = await setInternalAnonymousRead(projectId, next, next);
      onChanged(res.internal_anonymous_read);
      setConfirmOpen(false);
      notifications.show({
        color: 'teal',
        title: next ? 'Open to internal read-only access' : 'Internal read-only access closed',
        message: next
          ? 'Visitors from the internal networks can now read this project without signing in.'
          : 'Visitors without an account can no longer read this project.',
      });
    } catch (err) {
      notifications.show({
        color: 'red',
        title: 'Internal read-only access not changed',
        message: (err as Error).message,
      });
    } finally {
      setBusy(false);
    }
  };

  const onToggle = (checked: boolean) => {
    if (checked) {
      setAcknowledged(false);
      setConfirmOpen(true);
    } else {
      void apply(false);
    }
  };

  const text = lockedForMe
    ? `${enabled ? 'Visitors from the internal networks can read it without signing in.' : 'Closed to visitors without an account.'} Editing is locked: only an administrator can change it.`
    : enabled
      ? 'Visitors from the internal networks can read its dashboards and data without signing in. They cannot change anything.'
      : 'Let visitors from this instance’s internal networks read it without signing in. Read-only, nothing else is opened.';
  const disabled = !canManage || lockedForMe || busy || (!featureOn && !enabled);

  const modal = (
    <Modal
      opened={confirmOpen}
      onClose={() => setConfirmOpen(false)}
      title={`Open ${projectName ? `“${projectName}”` : 'this project'} to internal read-only access?`}
      size="lg"
      centered
    >
      <Stack gap="sm">
        <Text size="sm">
          Anyone whose request reaches this instance from one of its internal networks will be
          able to read this project without signing in:
        </Text>
        <List size="sm" spacing={4}>
          <List.Item>its dashboards, their tables, figures and filter values;</List.Item>
          <List.Item>
            the data behind them, and, when the administrator allows it, an offline copy of each
            dashboard;
          </List.Item>
          <List.Item>nothing else: no other project, no editing, no comments, no tokens.</List.Item>
        </List>
        <Alert variant="light" color="yellow">
          Visitors are not identified: the instance only knows their network address. Do not
          open a project holding data that not everyone on those networks may see.
        </Alert>
        <Checkbox
          checked={acknowledged}
          onChange={(e) => setAcknowledged(e.currentTarget.checked)}
          label="I understand that anyone on the internal networks can read this project without an account."
          data-testid="project-internal-readonly-ack"
        />
        <Group justify="flex-end" gap="sm">
          <Button variant="default" onClick={() => setConfirmOpen(false)} disabled={busy}>
            Cancel
          </Button>
          <Button
            onClick={() => void apply(true)}
            disabled={!acknowledged}
            loading={busy}
            data-testid="project-internal-readonly-confirm"
          >
            Open read-only access
          </Button>
        </Group>
      </Stack>
    </Modal>
  );

  if (variant === 'glass') {
    return (
      <div className="pm-visibility" data-testid="project-internal-readonly-row">
        <span className="pm-chip">
          <Building2 size={20} strokeWidth={iconStroke} aria-hidden />
        </span>
        <div className="pm-visibility-body">
          <div className="pm-visibility-title">{TITLE}</div>
          <div className="pm-visibility-text">{text}</div>
        </div>
        <Switch
          checked={enabled}
          onChange={(e) => onToggle(e.currentTarget.checked)}
          disabled={disabled}
          aria-label={TITLE}
          data-testid="project-internal-readonly-switch"
        />
        {modal}
      </div>
    );
  }
  return (
    <>
      <Switch
        mt="xs"
        label={TITLE}
        description={text}
        checked={enabled}
        onChange={(e) => onToggle(e.currentTarget.checked)}
        disabled={disabled}
        data-testid="project-internal-readonly-switch"
      />
      {modal}
    </>
  );
};

export default InternalReadonlyRow;
