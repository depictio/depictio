import React, { useEffect, useState } from 'react';
import { NumberInput } from '@mantine/core';

/**
 * A small number box beside a slider, for typing an exact value.
 *
 * Holds what is being typed locally and reports it once, on blur or Enter, so
 * a six-digit number is one filter update and not six. `value` is the slider's
 * current value as the reader reads it; whenever it changes (a drag, a reset,
 * a clamp) the box shows it again. `onCommit` receives the raw typed number or
 * an empty string, and decides what it means (clamping, step, ordering).
 */
const BoundInput: React.FC<{
  value: number;
  onCommit: (typed: number | string) => void;
  label: string;
  /** Digits on display, e.g. 'formatSliderValue'. The typed text is never rounded. */
  format?: (v: number) => string;
  width?: number;
}> = ({ value, onCommit, label, format, width = 76 }) => {
  const shown = format ? Number(format(value)) : value;
  const [draft, setDraft] = useState<number | string>(shown);
  useEffect(() => setDraft(shown), [shown]);

  const commit = () => {
    // Untouched box: its text is the rounded display of `value`, not a new value.
    if (draft !== shown) onCommit(draft);
    // A refused or clamped entry leaves `value` unchanged, so the effect above
    // would not run: put the box back on the slider's value ourselves.
    setDraft(shown);
  };

  return (
    <NumberInput
      aria-label={label}
      size="xs"
      w={width}
      hideControls
      value={draft}
      onChange={setDraft}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') commit();
      }}
      styles={{ input: { fontVariantNumeric: 'tabular-nums', textAlign: 'center' } }}
    />
  );
};

export default BoundInput;
