import { Button, Divider, Stack, Text } from '@mantine/core';
import { Eye } from 'lucide-react';
import { appUrl, enterInternalReadonly } from 'depictio-react-core';
import type { ReadonlyScope } from 'depictio-react-core';

import { postAuthDestination } from '../postAuthTarget';

interface Props {
  /** The glass sign-in card draws its own "or" separator. */
  glass?: boolean;
  /** `internal`: the request came from one of the instance's internal
   *  networks (#1526). `public`: the instance opens its "Public" projects to
   *  everyone, without an account. */
  scope?: ReadonlyScope;
}

const COPY: Record<ReadonlyScope, { button: string; text: string }> = {
  internal: {
    button: 'Browse read-only',
    text: 'You are on an internal network: the projects opened to it can be read without signing in. Nothing can be changed this way.',
  },
  public: {
    button: 'Browse public projects',
    text: 'Some projects on this instance are public: they can be read without an account. Nothing can be changed this way.',
  },
};

/**
 * The sign-in page's second door, when the server offers this request
 * read-only access without an account: from an internal network (#1526), or
 * to the instance's "Public" projects. The server decides who qualifies and
 * what they read; this button only records the visitor's choice. Sign-in
 * stays above it, unchanged.
 */
export default function InternalReadonlyOption({ glass = false, scope = 'internal' }: Props) {
  const browse = () => {
    enterInternalReadonly(scope);
    window.location.assign(appUrl(postAuthDestination()));
  };
  const copy = COPY[scope];
  return (
    <Stack gap={6} mt={glass ? 0 : 'sm'}>
      {glass ? <div className="gp-auth-or">or</div> : <Divider label="or" labelPosition="center" />}
      <Button
        variant="default"
        fullWidth
        leftSection={<Eye size={18} strokeWidth={1.8} aria-hidden />}
        onClick={browse}
        data-testid="browse-internal-readonly"
        data-scope={scope}
      >
        {copy.button}
      </Button>
      <Text size="xs" c="dimmed" ta="center">
        {copy.text}
      </Text>
    </Stack>
  );
}
