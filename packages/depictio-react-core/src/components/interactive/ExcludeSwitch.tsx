import React, { useState } from 'react';
import { ActionIcon, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';

import type { InteractiveFilter, StoredMetadata } from '../../api';
import { INTERACTIVE_FRAME } from './frame';
import './excludeSwitch.css';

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
/**
 * One small toggle beside the control, in the control's own colour. Include is
 * the default and needs no chrome, so in Include mode the button only shows
 * while the control is hovered or focused (the parent carries
 * `EXCLUDE_HOST_CLASS`); in Exclude mode it stays visible and filled, so a
 * reader always sees that the selection is removed rather than kept.
 */
export const EXCLUDE_HOST_CLASS = 'depictio-exclude-host';

const ExcludeSwitch: React.FC<{
  exclude: boolean;
  onChange: (exclude: boolean) => void;
  /** The control's accent colour; the theme's primary colour when unset. */
  color?: string;
}> = ({ exclude, onChange, color }) => (
  <Tooltip
    label={
      exclude
        ? 'Excluding the selected values. Click to keep them instead'
        : 'Keeping the selected values. Click to exclude them instead'
    }
    withinPortal
  >
    <ActionIcon
      className="depictio-exclude-toggle"
      data-active={exclude}
      variant={exclude ? 'light' : 'subtle'}
      color={color}
      size={`input-${INTERACTIVE_FRAME.controlSize}`}
      onClick={() => onChange(!exclude)}
      aria-pressed={exclude}
      aria-label={exclude ? 'Exclude the selected values' : 'Include the selected values'}
      style={{ flexShrink: 0 }}
      data-testid="exclude-switch"
    >
      <Icon icon={exclude ? 'mdi:filter-remove-outline' : 'mdi:filter-outline'} width={16} height={16} />
    </ActionIcon>
  </Tooltip>
);

export default ExcludeSwitch;
