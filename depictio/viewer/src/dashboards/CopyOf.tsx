import React from 'react';
import { Anchor, Text } from '@mantine/core';
import { appUrl } from 'depictio-react-core';
import type { DashboardListEntry } from 'depictio-react-core';

import { copyLabel } from './lib/copies';
import { dashboardHref } from './lib/dashboardLinks';

/** "Copy of <source>" for a duplicated dashboard, linking to its source (#1584).
 *  Nothing for a dashboard that is not a copy. */
export const CopyOf: React.FC<{ dashboard: DashboardListEntry }> = ({ dashboard }) => {
  const label = copyLabel(dashboard);
  if (!label) return null;
  return (
    <Text size="xs" c="dimmed" lineClamp={1} data-testid="copy-of">
      Copy of{' '}
      <Anchor href={appUrl(dashboardHref(label.sourceId))} size="xs">
        {label.title}
      </Anchor>
    </Text>
  );
};

export default CopyOf;
