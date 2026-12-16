import React from 'react';
import { Group, SegmentedControl, Text } from '@mantine/core';

import type { CopyScope } from './lib/copies';

/** Mine + originals, or everyone's copies too (#1584). Shown only when
 *  somebody else has copied something, so a project nobody duplicated from
 *  has no extra control. */
export const CopyScopeControl: React.FC<{
  scope: CopyScope;
  othersCount: number;
  onChange: (scope: CopyScope) => void;
}> = ({ scope, othersCount, onChange }) => {
  if (othersCount === 0) return null;
  return (
    <Group gap="sm" data-testid="copy-scope">
      <SegmentedControl
        size="xs"
        value={scope}
        onChange={(v) => onChange(v as CopyScope)}
        data={[
          { value: 'mine', label: 'Mine + originals' },
          { value: 'all', label: `All users (${othersCount} copies by others)` },
        ]}
      />
      {scope === 'mine' && (
        <Text size="xs" c="dimmed">
          {othersCount} cop{othersCount === 1 ? 'y' : 'ies'} by other users hidden
        </Text>
      )}
    </Group>
  );
};

export default CopyScopeControl;
