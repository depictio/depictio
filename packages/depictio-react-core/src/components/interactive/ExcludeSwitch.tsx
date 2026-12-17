import React, { useState } from 'react';
import { SegmentedControl, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';

import type { InteractiveFilter, StoredMetadata } from '../../api';

/**
 * Include / Exclude mode of a categorical filter (#1396).
 *
 * Include keeps the rows whose value is selected; Exclude removes them and
 * keeps every other row, including values ingested later. The mode lives on
 * the filter entry (`exclude`), is seeded from the component's own `exclude`
 * (YAML) until the reader chooses, and travels with the entry to the server,
 * through links and in shared links. Absent means Include.
 */

/** The mode in effect: the reader's (the entry) first, the declared one else. */
export function excludeModeOf(
  metadata: StoredMetadata,
  entry: InteractiveFilter | undefined,
): boolean {
  if (entry) return Boolean(entry.metadata?.exclude ?? entry.exclude);
  return Boolean(metadata.exclude);
}

/** The mode in effect plus its setter. An emptied selection drops the filter
 *  entry (`mergeFiltersBySource`), so the choice is also kept here: picking
 *  Exclude first, then the values, must not fall back to Include. */
export function useExcludeMode(
  metadata: StoredMetadata,
  entry: InteractiveFilter | undefined,
): [boolean, (exclude: boolean) => void] {
  const [chosen, setChosen] = useState<boolean | null>(null);
  const exclude = entry ? excludeModeOf(metadata, entry) : (chosen ?? excludeModeOf(metadata, entry));
  return [exclude, setChosen];
}

/** `{ exclude: true }` in Exclude mode, nothing in Include: spread into an emitted filter. */
export function excludeFlag(exclude: boolean): { exclude?: true } {
  return exclude ? { exclude: true } : {};
}

// Icon-only: the control row of a 280px panel has room for a select and a
// ~60px switch, not for two words. The tile's hover toolbar covers the title
// row's right edge, which is why the switch is not placed there.
const MODES = [
  {
    value: 'include',
    label: (
      <Tooltip label="Include: keep the selected values" withinPortal>
        <span style={{ display: 'flex' }} aria-label="Include the selected values">
          <Icon icon="mdi:plus-circle-outline" width={16} height={16} />
        </span>
      </Tooltip>
    ),
  },
  {
    value: 'exclude',
    label: (
      <Tooltip label="Exclude: remove the selected values, keep everything else" withinPortal>
        <span style={{ display: 'flex' }} aria-label="Exclude the selected values">
          <Icon icon="mdi:minus-circle-outline" width={16} height={16} />
        </span>
      </Tooltip>
    ),
  },
];

const ExcludeSwitch: React.FC<{
  exclude: boolean;
  onChange: (exclude: boolean) => void;
}> = ({ exclude, onChange }) => (
  <SegmentedControl
    size="xs"
    data={MODES}
    value={exclude ? 'exclude' : 'include'}
    onChange={(v) => onChange(v === 'exclude')}
    color={exclude ? 'red' : undefined}
    styles={{ label: { padding: '2px 8px' } }}
    style={{ flexShrink: 0 }}
    data-testid="exclude-switch"
  />
);

export default ExcludeSwitch;
