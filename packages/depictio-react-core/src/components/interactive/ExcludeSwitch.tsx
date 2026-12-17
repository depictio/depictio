import React, { useState } from 'react';
import { ActionIcon, Tooltip } from '@mantine/core';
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

const tip = (exclude: boolean) =>
  exclude
    ? 'Rows with the selected values are removed. Click to keep only them instead'
    : 'Only rows with the selected values are kept. Click to remove them instead';

interface ToggleProps {
  exclude: boolean;
  onChange: (exclude: boolean) => void;
  /** The control's accent colour, used while excluding. */
  color?: string;
}

/**
 * The field's own filter icon, on its left, is the switch: grey in Include
 * mode (the default, which needs no chrome), tinted with the control's colour
 * in Exclude mode, where the selected values are also struck through.
 */
const ExcludeSwitch: React.FC<ToggleProps> = ({ exclude, onChange, color }) => (
  <Tooltip label={tip(exclude)} withinPortal openDelay={300}>
    <ActionIcon
      variant={exclude ? 'light' : 'subtle'}
      color={exclude ? color : 'gray'}
      size="sm"
      onClick={() => onChange(!exclude)}
      aria-pressed={exclude}
      aria-label={exclude ? 'Exclude the selected values' : 'Include the selected values'}
      data-testid="exclude-switch"
    >
      <Icon icon={exclude ? 'mdi:filter-remove-outline' : 'mdi:filter-outline'} width={15} height={15} />
    </ActionIcon>
  </Tooltip>
);

export default ExcludeSwitch;
