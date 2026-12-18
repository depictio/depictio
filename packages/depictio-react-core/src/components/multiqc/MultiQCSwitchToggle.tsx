import React from 'react';
import { ActionIcon, Menu, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';

import { useBrandScopeAttributes } from '../branding';
import { Z_LAYERS } from '../../zLayers';
import { TILE_ACTION_STYLE } from '../chrome/actionStyles';
import type { MultiQCSwitches, MultiQCView } from './multiqcSwitches';
import { PlotSortItems } from '../PlotSortMenu';
import type { PlotSortMenuProps } from '../PlotSortMenu';

/**
 * The plot's view: its dataset when the plot has several (the one chosen at
 * creation is the default), then Counts / Percentages and Log10, as MultiQC
 * draws them (#1501), and the order of its categories. One icon opening a
 * menu with a check on the active view. On a tile it sits in the
 * action row as the viz settings button, as an advanced viz's does. Shown only
 * for a plot whose config declares the switch; a view setting, never saved.
 */
const MultiQCSwitchToggle: React.FC<{
  switches: MultiQCSwitches | null;
  view: MultiQCView | null;
  onChange: (view: MultiQCView) => void;
  /** The plot's datasets, when it has more than one, and the one shown. */
  datasets?: string[];
  dataset?: string | null;
  onDataset?: (dataset: string) => void;
  /** The category sort, when the plot can be sorted. */
  sortMenu?: Omit<PlotSortMenuProps, 'tileAction'> | null;
  /** Drawn in the tile's action row, in that row's style. */
  tileAction?: boolean;
}> = ({ switches, view, onChange, datasets = [], dataset, onDataset, sortMenu, tileAction = false }) => {
  const brandScope = useBrandScopeAttributes();
  const check = (on: boolean) =>
    on ? <Icon icon="mdi:check" width={14} /> : <span style={{ display: 'inline-block', width: 14 }} />;
  const hasView = (datasets.length > 1 && onDataset) || (switches && view && (switches.cp || switches.log));
  const sorted = Boolean(sortMenu && sortMenu.sort.key !== 'report');
  return (
    <Menu position={tileAction ? "bottom-end" : "bottom-start"} withinPortal shadow="md" width={220} zIndex={Z_LAYERS.tooltip}>
      <Menu.Target>
        <Tooltip label="Plot view" withArrow zIndex={Z_LAYERS.tooltip}>
          <ActionIcon
            variant={view?.pct || view?.log || sorted ? 'light' : 'subtle'}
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
        {datasets.length > 1 && onDataset && (
          <>
            <Menu.Label>Dataset</Menu.Label>
            {datasets.map((d) => (
              <Menu.Item key={d} leftSection={check(d === dataset)} onClick={() => onDataset(d)}>
                {d}
              </Menu.Item>
            ))}
            {switches && view && (switches.cp || switches.log) && <Menu.Divider />}
          </>
        )}
        {switches && view && switches.cp && (
          <>
            <Menu.Label>Values</Menu.Label>
            <Menu.Item
              closeMenuOnClick={false}
              leftSection={check(!view.pct)}
              onClick={() => onChange({ ...view, pct: false })}
            >
              {switches.counts_label}
            </Menu.Item>
            <Menu.Item
              closeMenuOnClick={false}
              leftSection={check(view.pct)}
              onClick={() => onChange({ ...view, pct: true })}
            >
              {switches.percent_label}
            </Menu.Item>
          </>
        )}
        {switches && view && switches.cp && switches.log && <Menu.Divider />}
        {switches && view && switches.log && (
          <>
            <Menu.Label>Scale</Menu.Label>
            <Menu.Item
              closeMenuOnClick={false}
              leftSection={check(view.log)}
              onClick={() => onChange({ ...view, log: !view.log })}
            >
              {switches.log_label}
            </Menu.Item>
          </>
        )}
        {sortMenu && (
          <>
            {hasView && <Menu.Divider />}
            <PlotSortItems {...sortMenu} />
          </>
        )}
      </Menu.Dropdown>
    </Menu>
  );
};

// Stays in the tile's action row instead of the "More" list.
Object.assign(MultiQCSwitchToggle, { tileSlot: 'view' });
export default MultiQCSwitchToggle;
