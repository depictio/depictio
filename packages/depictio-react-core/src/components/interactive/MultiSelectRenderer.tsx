import React, { useMemo } from 'react';
import { Group } from '@mantine/core';
import { CompactControlSlot, DepictioMultiSelect } from 'depictio-components';
import ComponentSkeleton from '../ComponentSkeleton';

import { InteractiveFilter, StoredMetadata } from '../../api';
import { useAvailableSet, useFunnelState } from '../../availableValues';
import {
  isAlwaysSelected,
  isMultipleAlwaysSelected,
  rankPickOptions,
  singlePick,
} from './alwaysSelected';
import { optionOrderOf, orderCategoricalOptions } from './categoricalOptions';
import ExcludeSwitch, { EXCLUDE_HOST_CLASS, excludeFlag, useExcludeMode } from './ExcludeSwitch';
import { FunnelAvailabilityBadge, FunnelOptionMarker } from './funnelDecorations';
import {
  INTERACTIVE_FRAME,
  InteractiveFrame,
  InteractiveTitle,
  interactiveAccent,
  interactiveAccentRaw,
} from './frame';
import { optionLabel } from './scope';
import { useRankedValues, useSearchedValues, useUniqueValues } from './useInteractiveData';

const MultiSelectRenderer: React.FC<{
  metadata: StoredMetadata;
  filters: InteractiveFilter[];
  onChange?: (filter: InteractiveFilter) => void;
  /** Compact rendering — drops the frame, relies on the parent group's card. */
  compact?: boolean;
}> = ({ metadata, filters, onChange, compact }) => {
  // Shared with every other control on the same column (see useInteractiveData).
  // A failed fetch leaves the select empty rather than replacing it.
  const { data: listed, truncated, loading } = useUniqueValues(
    metadata.dc_id,
    metadata.column_name,
    metadata.filter_expr,
    metadata.order_by,
  );

  const entry = filters.find((f) => f.index === metadata.index);
  const selected = (entry?.value as string[]) || [];
  const [exclude, setExclude] = useExcludeMode(metadata, entry);
  // Past the server's limit the typed text is searched on the server, and the
  // selection stays listed (a pill needs its option) (#1418).
  const { values: options, onSearchChange } = useSearchedValues(
    metadata.dc_id,
    metadata.column_name,
    metadata.filter_expr,
    metadata.order_by,
    listed,
    truncated,
    selected,
  );
  // `always_selected`: one value, never none. The host makes the automatic
  // pick (`AlwaysSelectedPickers`); here a user's change is kept to one value
  // and the clear button goes.
  const alwaysSelected = isAlwaysSelected(metadata);
  // With `multiple` the filter may hold several values, but still never none.
  const several = isMultipleAlwaysSelected(metadata);

  // Grey out values that the filter's source DC declares but that aren't
  // present in the dashboard's joined data — see `availableValues.tsx`.
  // With funnel filtering on, the set is live instead: values that no longer
  // lead to a non-empty result set under every OTHER active filter.
  // Sort order: available values first (so they're immediately visible),
  // then unavailable (greyed) values; alphabetical within each bucket using
  // a locale-aware natural compare so `Sample_2` sorts before `Sample_10`.
  const availableSet = useAvailableSet(metadata.dc_id, metadata.column_name, metadata.index);
  const funnel = useFunnelState(metadata.index);
  const optionItems = useMemo(
    () =>
      orderCategoricalOptions(options, availableSet, optionOrderOf(metadata)).map((v) =>
        availableSet
          ? { value: v, label: optionLabel(metadata, v), disabled: !availableSet.has(v) }
          : { value: v, label: optionLabel(metadata, v) },
      ),
    [options, availableSet, metadata],
  );

  // Clearing the only value falls back on the best-ranked option (`default_by`).
  const { data: ranking } = useRankedValues(
    metadata.dc_id,
    metadata.column_name,
    alwaysSelected ? metadata.default_by : undefined,
    metadata.default_order,
  );

  // Skeleton on first load so this widget matches the rest of the dashboard's
  // loading treatment instead of flashing an empty select. Framed like the
  // loaded state, so the panel row doesn't gain a border on arrival.
  if (loading) {
    return (
      <InteractiveFrame compact={compact}>
        <ComponentSkeleton variant="control" />
      </InteractiveFrame>
    );
  }

  // Funnel decorations: a colored dot per option (still-filterable vs
  // exhausted) and an "n/N available" badge on the control itself.
  const funnelHighlight = funnel.active && availableSet !== null;
  const availableCount = funnelHighlight
    ? options.filter((v) => availableSet!.has(v)).length
    : null;

  return (
    <InteractiveFrame compact={compact}>
      <InteractiveTitle metadata={metadata} compact={compact} />
      <CompactControlSlot compact={compact}>
        <Group gap={6} wrap="nowrap" align="center" className={EXCLUDE_HOST_CLASS}>
        <div style={{ flex: 1, minWidth: 0 }}>
        <DepictioMultiSelect
          bare
          size={compact ? 'xs' : INTERACTIVE_FRAME.controlSize}
          column_name={metadata.column_name}
          accent={interactiveAccent(metadata)}
          options={optionItems}
          onSearchChange={onSearchChange}
          value={selected}
          placeholder={`Select ${metadata.column_name || 'values'}…`}
          renderOption={
            funnelHighlight
              ? ({ option }) => (
                  <FunnelOptionMarker
                    label={option.label}
                    available={availableSet!.has(option.value)}
                  />
                )
              : undefined
          }
          clearable={!alwaysSelected}
          onChange={(next) =>
            onChange?.({
              index: metadata.index,
              value: alwaysSelected ? singlePick(next, rankPickOptions(optionItems, ranking), several) : next,
              column_name: metadata.column_name,
              interactive_component_type: metadata.interactive_component_type,
              filter_expr: metadata.filter_expr,
              ...excludeFlag(exclude && !alwaysSelected),
            })
          }
        />
        </div>
        {alwaysSelected ? null : (
          <ExcludeSwitch
              color={interactiveAccentRaw(metadata)}
              exclude={exclude}
              onChange={(next) => {
                setExclude(next);
                // Same values, other mode: switching keeps the selection.
                onChange?.({
                  index: metadata.index,
                  value: selected,
                  column_name: metadata.column_name,
                  interactive_component_type: metadata.interactive_component_type,
                  filter_expr: metadata.filter_expr,
                  ...excludeFlag(next),
                });
              }}
            />
        )}
        </Group>
        {funnelHighlight && (
          <FunnelAvailabilityBadge
            available={availableCount ?? 0}
            total={options.length}
            truncated={funnel.state?.truncated}
          />
        )}
      </CompactControlSlot>
    </InteractiveFrame>
  );
};

export default MultiSelectRenderer;
