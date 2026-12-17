import React from 'react';
import { ActionIcon, Menu, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';

import { useBrandScopeAttributes } from '../branding';
import { Z_LAYERS } from '../../zLayers';
import { TILE_ACTION_STYLE } from '../chrome/actionStyles';
import type { MultiQCSwitches, MultiQCView } from './multiqcSwitches';

/**
 * Counts / Percentages and Log10, as MultiQC draws them (#1501): one icon
 * opening a menu with a check on the active view. On a tile it sits in the
 * action row as the viz settings button, as an advanced viz's does. Shown only
 * for a plot whose config declares the switch; a view setting, never saved.
 */
const MultiQCSwitchToggle: React.FC<{
  switches: MultiQCSwitches;
  view: MultiQCView;
  onChange: (view: MultiQCView) => void;
  /** Drawn in the tile's action row, in that row's style. */
  tileAction?: boolean;
}> = ({ switches, view, onChange, tileAction = false }) => {
  const brandScope = useBrandScopeAttributes();
  const check = (on: boolean) => (on ? <Icon icon="mdi:check" width={14} /> : undefined);
  return (
    <Menu position={tileAction ? "bottom-end" : "bottom-start"} withinPortal shadow="md" width={200} zIndex={Z_LAYERS.tooltip}>
      <Menu.Target>
        <Tooltip label="Plot view" withArrow zIndex={Z_LAYERS.tooltip}>
          <ActionIcon
            variant={view.pct || view.log ? 'light' : 'subtle'}
            color={tileAction ? TILE_ACTION_STYLE.settings.color : 'gray'}
            size="sm"
            aria-label="Plot view"
            data-testid="multiqc-switches"
            data-tile-action={tileAction ? 'settings' : undefined}
          >
            <Icon icon={tileAction ? TILE_ACTION_STYLE.settings.icon : 'mdi:tune-variant'} width={16} height={16} />
          </ActionIcon>
        </Tooltip>
      </Menu.Target>
      <Menu.Dropdown
        className={brandScope?.className}
        data-mantine-color-scheme={brandScope?.['data-mantine-color-scheme']}
      >
        {switches.cp && (
          <>
            <Menu.Label>Values</Menu.Label>
            <Menu.Item
              closeMenuOnClick={false}
              rightSection={check(!view.pct)}
              onClick={() => onChange({ ...view, pct: false })}
            >
              {switches.counts_label}
            </Menu.Item>
            <Menu.Item
              closeMenuOnClick={false}
              rightSection={check(view.pct)}
              onClick={() => onChange({ ...view, pct: true })}
            >
              {switches.percent_label}
            </Menu.Item>
          </>
        )}
        {switches.cp && switches.log && <Menu.Divider />}
        {switches.log && (
          <>
            <Menu.Label>Scale</Menu.Label>
            <Menu.Item
              closeMenuOnClick={false}
              rightSection={check(view.log)}
              onClick={() => onChange({ ...view, log: !view.log })}
            >
              {switches.log_label}
            </Menu.Item>
          </>
        )}
      </Menu.Dropdown>
    </Menu>
  );
};

export default MultiQCSwitchToggle;
