import { Button, Divider, Stack, Text } from '@mantine/core';
import { Eye } from 'lucide-react';
import { enterInternalReadonly } from 'depictio-react-core';

import { postAuthDestination } from '../postAuthTarget';

interface Props {
  /** The glass sign-in card draws its own "or" separator. */
  glass?: boolean;
}

/**
 * The sign-in page's second door on an instance that offers internal read-only
 * access (#1526): a visitor whose request came from one of the instance's
 * internal networks may browse the projects opened to it without an account.
 * The server decides who qualifies and what they read; this button only
 * records the visitor's choice. Sign-in stays above it, unchanged.
 */
export default function InternalReadonlyOption({ glass = false }: Props) {
  const browse = () => {
    enterInternalReadonly();
    window.location.assign(postAuthDestination());
  };
  return (
    <Stack gap={6} mt={glass ? 0 : 'sm'}>
      {glass ? <div className="gp-auth-or">or</div> : <Divider label="or" labelPosition="center" />}
      <Button
        variant="default"
        fullWidth
        leftSection={<Eye size={18} strokeWidth={1.8} aria-hidden />}
        onClick={browse}
        data-testid="browse-internal-readonly"
      >
        Browse read-only
      </Button>
      <Text size="xs" c="dimmed" ta="center">
        You are on an internal network: the projects opened to it can be read without
        signing in. Nothing can be changed this way.
      </Text>
    </Stack>
  );
}
