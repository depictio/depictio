import React, { useCallback, useMemo } from 'react';
import { Group, Text, Slider } from '@mantine/core';
import { CompactControlSlot } from 'depictio-components';

import { InteractiveFilter, StoredMetadata } from '../../api';
import ComponentSkeleton from '../ComponentSkeleton';
import {
  InteractiveFrame,
  InteractiveTitle,
  SLIDER_MARK_LABEL_STYLE,
  SLIDER_MARKS_CLASS,
  interactiveAccent,
} from './frame';
import BoundInput from './BoundInput';
import { buildNumericScale, formatSliderValue, sliderBounds, typedToDomain } from './numericScale';
import { useColumnRange } from './useInteractiveData';

/**
 * Single-value Slider renderer for the React viewer.
 *
 * Mirror of the Dash `_build_slider_component` for `interactive_component_type === "Slider"`.
 * Reads the column's precomputed specs via `fetchColumnRange`, then renders a Mantine
 * `Slider` whose stops come from the column's own granularity (`buildNumericScale`).
 * On change emits `{index, value, column_name, interactive_component_type: 'Slider'}`
 * upstream.
 *
 * Bounds come from `useColumnRange`, the one cache every slider on the same
 * (dc_id, column) shares — the filter bar's included.
 */

const SliderRenderer: React.FC<{
  metadata: StoredMetadata;
  filters: InteractiveFilter[];
  onChange?: (filter: InteractiveFilter) => void;
  /** Compact rendering — drops the inner Paper, defaults marks to hidden. */
  compact?: boolean;
}> = ({ metadata, filters, onChange, compact }) => {
  const defaultState = (metadata.default_state || {}) as Record<string, unknown>;
  const useLogScale = ((defaultState.scale as string) || 'linear') === 'log10';
  const marksNumber = Math.max(
    2,
    typeof defaultState.marks_number === 'number' ? (defaultState.marks_number as number) : 5,
  );

  const { data: range, loading, error: fetchError } = useColumnRange(
    metadata.dc_id,
    metadata.column_name,
  );
  // Log bounds are transformed (matches Dash utils.py:791-793), which is why a
  // non-positive end is an error rather than a fallback.
  const { bounds, error: boundsError } = useMemo(
    () => sliderBounds(range, metadata.column_name, useLogScale),
    [range, metadata.column_name, useLogScale],
  );
  const error = fetchError ?? boundsError;

  const filterEntry = filters.find((f) => f.index === metadata.index);
  const selectedValue =
    typeof filterEntry?.value === 'number' ? (filterEntry!.value as number) : null;

  const scale = useMemo(
    () =>
      bounds
        ? buildNumericScale(bounds, {
            marksNumber,
            // Log bounds are transformed: whole numbers on them say nothing
            // about the column's own granularity.
            continuous: useLogScale,
            // Display label uses the original (non-log) value for log-scale
            // sliders, matching the Dash port at utils.py:184-198.
            format: (v) => formatSliderValue(useLogScale ? 10 ** v : v),
          })
        : null,
    [bounds, marksNumber, useLogScale],
  );

  // YAML wins; otherwise compact mode hides marks for higher density — except
  // on a discrete scale, where the marks are the only thing saying which values
  // the thumb can reach.
  const marksVisible =
    typeof metadata.show_marks === 'boolean'
      ? metadata.show_marks
      : !compact || Boolean(scale?.discrete);
  // `show_mark_labels: false` keeps the ticks and drops their text; unset labels
  // every tick, as it always has.
  const labelsVisible = marksVisible && metadata.show_mark_labels !== false;
  // A restricted slider still needs its marks passed even when their labels are
  // suppressed — they are what it snaps to.
  const marks = !scale
    ? undefined
    : labelsVisible
      ? scale.marks
      : marksVisible || scale.discrete
        ? scale.marks.map((m) => ({ value: m.value }))
        : undefined;

  // Hook order is fixed for every render — keep useCallback BEFORE any
  // early returns. Otherwise React's hook-count check (error #310) trips on
  // the loading→loaded transition.
  const handleChange = useCallback(
    (next: number) => {
      onChange?.({
        index: metadata.index,
        value: next,
        column_name: metadata.column_name,
        interactive_component_type: 'Slider',
        filter_expr: metadata.filter_expr,
        // The comparison the server applies (gte when absent).
        metadata: {
          dc_id: metadata.dc_id,
          column_name: metadata.column_name,
          interactive_component_type: 'Slider',
          slider_mode: metadata.slider_mode,
        },
      });
    },
    [
      onChange,
      metadata.index,
      metadata.column_name,
      metadata.filter_expr,
      metadata.dc_id,
      metadata.slider_mode,
    ],
  );

  if (error) {
    return (
      <InteractiveFrame compact={compact}>
        <Text size="xs" c="red" className="dashboard-error">
          {error}
        </Text>
      </InteractiveFrame>
    );
  }

  if (loading || !bounds || !scale) {
    return (
      <InteractiveFrame compact={compact}>
        <ComponentSkeleton variant="control" />
      </InteractiveFrame>
    );
  }

  const value = selectedValue != null ? selectedValue : bounds.min;
  const typeValue = (typed: number | string) => {
    const next = typedToDomain(typed, {
      min: bounds.min,
      max: bounds.max,
      log: useLogScale,
      integer: scale.step === 1 && Number.isInteger(bounds.min) && Number.isInteger(bounds.max),
    });
    if (next !== null && next !== value) handleChange(next);
  };
  const readout = (v: number) => formatSliderValue(useLogScale ? 10 ** v : v);
  // Mantine takes a palette name on `color`; a raw hex has to be painted onto
  // the parts, which is also where the tick-label size is set.
  const accent = interactiveAccent(metadata);
  const rawAccent = accent?.startsWith('#') || accent?.startsWith('rgb') || accent?.startsWith('var(');

  return (
    <InteractiveFrame compact={compact}>
      <InteractiveTitle
        metadata={metadata}
        compact={compact}
        right={
          <Text size="xs" c="dimmed" style={{ fontVariantNumeric: 'tabular-nums' }}>
            {readout(value)}
          </Text>
        }
      />
      <CompactControlSlot compact={compact}>
        <Slider
          className={SLIDER_MARKS_CLASS}
          min={bounds.min}
          max={bounds.max}
          step={scale.step}
          restrictToMarks={scale.discrete}
          value={value}
          onChangeEnd={handleChange}
          marks={marks}
          size={compact ? 'sm' : 'md'}
          thumbSize={compact ? 12 : undefined}
          color={accent && !rawAccent ? accent : undefined}
          styles={{
            markLabel: SLIDER_MARK_LABEL_STYLE,
            ...(accent && rawAccent
              ? {
                  bar: { backgroundColor: accent },
                  thumb: { borderColor: accent, backgroundColor: accent },
                }
              : {}),
          }}
          label={readout}
          // Mark labels hang below the track, so they need the room a compact
          // slider otherwise gives away.
          mb={compact ? (labelsVisible ? 'sm' : 0) : 'xs'}
        />
      </CompactControlSlot>
      <Group justify="flex-end" mt={compact ? 4 : 'xs'}>
        <BoundInput
          label={`${metadata.column_name ?? 'Slider'} value`}
          value={useLogScale ? 10 ** value : value}
          format={formatSliderValue}
          onCommit={typeValue}
        />
      </Group>
    </InteractiveFrame>
  );
};

export default SliderRenderer;
