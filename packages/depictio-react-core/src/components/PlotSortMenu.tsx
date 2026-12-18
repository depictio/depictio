import React from 'react';
import { ActionIcon, Menu, Tooltip } from '@mantine/core';
import { TILE_ACTION_STYLE } from './chrome/actionStyles';
import { Icon } from '@iconify/react';

import { groupSortReason } from '../plotSort';
import type { PlotSort, PlotSortKey } from '../plotSort';
import { PLOT_SORT_DEFAULT } from '../plotSort';

/**
 * The sort menu of a plot tile's header (#1488, #360): a view-only choice of
 * how the categories are ordered, kept in the tile's state and never saved.
 * Its own component, so a tile's header takes it as one node.
 */
export interface PlotSortMenuProps {
  sort: PlotSort;
  onChange: (sort: PlotSort) => void;
  /** Whether the group of each category is known on this plot. */
  groupsKnown: boolean;
  kind: 'multiqc' | 'figure';
  /** Drawn in the tile's action row: that row's size and colour. */
  tileAction?: boolean;
}

const KEYS: { key: PlotSortKey; label: string; needsGroups?: boolean }[] = [
  { key: 'report', label: 'Report order' },
  { key: 'name', label: 'By name' },
  { key: 'value', label: 'By value' },
  { key: 'group', label: 'By group', needsGroups: true },
  { key: 'group_value', label: 'By group, then value', needsGroups: true },
];

/** The menu's items, for a menu that holds the sort with other view settings. */
export const PlotSortItems: React.FC<Omit<PlotSortMenuProps, 'tileAction'>> = ({
  sort,
  onChange,
  groupsKnown,
  kind,
}) => {
  const active = sort.key !== 'report';
  const reason = groupSortReason(groupsKnown, kind);
  const check = (on: boolean) => on ? <Icon icon="mdi:check" width={14} /> : <span style={{ display: 'inline-block', width: 14 }} />;
  return (
    <>
      <Menu.Label>Sort categories</Menu.Label>
      {KEYS.map(({ key, label, needsGroups }) => {
        const off = Boolean(needsGroups) && !groupsKnown;
        const item = (
          <Menu.Item
            key={key}
            leftSection={check(sort.key === key)}
            disabled={off}
            closeMenuOnClick={false}
            onClick={() => onChange({ ...sort, key })}
            data-testid={`plot-sort-${key}`}
          >
            {label}
          </Menu.Item>
        );
        // A disabled item takes no pointer events: the hover sits on a wrapper.
        return off && reason ? (
          <Tooltip key={key} label={reason} multiline w={220} position="left" withArrow>
            <div>{item}</div>
          </Tooltip>
        ) : (
          item
        );
      })}
      <Menu.Divider />
      <Menu.Label>Direction</Menu.Label>
      {(['asc', 'desc'] as const).map((dir) => (
        <Menu.Item
          key={dir}
          leftSection={check(sort.dir === dir)}
          disabled={sort.key === 'report'}
          closeMenuOnClick={false}
          onClick={() => onChange({ ...sort, dir })}
          data-testid={`plot-sort-${dir}`}
        >
          {dir === 'asc' ? 'Ascending' : 'Descending'}
        </Menu.Item>
      ))}
      {active && (
        <>
          <Menu.Divider />
          <Menu.Item onClick={() => onChange(PLOT_SORT_DEFAULT)}>Reset sort</Menu.Item>
        </>
      )}
    </>
  );
};

const PlotSortMenu: React.FC<PlotSortMenuProps> = ({ tileAction = false, ...items }) => {
  const active = items.sort.key !== 'report';
  return (
    <Menu shadow="md" width={210} position="bottom-end" withinPortal>
      <Menu.Target>
        <Tooltip label="Sort categories" openDelay={400}>
          <ActionIcon
            variant={active ? 'light' : 'subtle'}
            color={tileAction ? TILE_ACTION_STYLE.sort.color : active ? undefined : 'gray'}
            size="sm"
            aria-label="Sort categories"
            data-testid="plot-sort-menu"
            data-tile-action={tileAction ? 'sort' : undefined}
          >
            <Icon icon={TILE_ACTION_STYLE.sort.icon} width={16} />
          </ActionIcon>
        </Tooltip>
      </Menu.Target>
      <Menu.Dropdown>
        <PlotSortItems {...items} />
      </Menu.Dropdown>
    </Menu>
  );
};

// Stays in the tile's action row instead of the "More" list.
Object.assign(PlotSortMenu, { tileSlot: 'view' });
export default PlotSortMenu;
