import React, { useCallback, useEffect, useState } from 'react';
import { Button, Center, Group, Loader, PasswordInput, Stack, Text } from '@mantine/core';
import { Icon } from '@iconify/react';
import { deleteLabConnection, forgetLabToken, listLabPlatforms, saveLabConnection } from 'depictio-react-core';
import type { LabPlatform } from 'depictio-react-core';

import { formatDate } from '../lib/datetime';
import { CardHead, ErrorNote, LabIDLogo } from '../projects/labData/LabIcons';

const Connection: React.FC<{ platform: LabPlatform; onChanged: () => Promise<void> }> = ({
  platform,
  onChanged,
}) => {
  const { id, label, connection } = platform;
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
      // This tab may hold the one it replaces or removes.
      forgetLabToken(id);
      setToken('');
      await onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Stack gap="sm" data-testid={`lab-connection-${id}`}>
      <CardHead
        mark={<LabIDLogo size={30} />}
        title={label}
        subtitle={
          connection
            ? `Connected as ${connection.username} since ${formatDate(connection.connected_at)}` +
              (connection.expires_at ? `, until ${formatDate(connection.expires_at)}` : '')
            : 'Not connected'
        }
        right={
          connection && (
            <Button
              size="xs"
              variant="light"
              color="red"
              leftSection={<Icon icon="mdi:link-variant-off" width={14} />}
              onClick={() => run(() => deleteLabConnection(id))}
              loading={busy}
              data-testid="lab-disconnect"
            >
              Disconnect
            </Button>
          )
        }
      />
      {!connection && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            if (token.trim()) void run(() => saveLabConnection(id, token));
          }}
        >
          <Group align="flex-end" wrap="nowrap">
            <PasswordInput
              label={`${label} token`}
              leftSection={<Icon icon="mdi:key-outline" width={16} />}
              value={token}
              onChange={(event) => setToken(event.currentTarget.value)}
              autoComplete="new-password"
              data-1p-ignore
              data-lpignore="true"
              style={{ flex: 1 }}
            />
            <Button type="submit" loading={busy} disabled={!token.trim()} data-testid="lab-keep">
              Connect
            </Button>
          </Group>
        </form>
      )}
      {error && <ErrorNote>{error}</ErrorNote>}
    </Stack>
  );
};

/** The lab data platforms the user can stay connected to. */
const LabConnections: React.FC = () => {
  const [platforms, setPlatforms] = useState<LabPlatform[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(
    () =>
      listLabPlatforms()
        .then(setPlatforms)
        .catch((err: Error) => setError(err.message)),
    [],
  );
  useEffect(() => {
    void load();
  }, [load]);
  if (error) return <ErrorNote>{error}</ErrorNote>;
  if (!platforms) {
    return (
      <Center py="md">
        <Loader size="sm" />
      </Center>
    );
  }
  return (
    <Stack gap="lg">
      {platforms.map((platform) => (
        <Connection key={platform.id} platform={platform} onChanged={load} />
      ))}
      <Text size="xs" c="dimmed">
        Your token is encrypted on this server and never shown again. Depictio only reads with it,
        but the token itself may also allow changes: disconnect when you no longer need it.
      </Text>
    </Stack>
  );
};

export default LabConnections;
