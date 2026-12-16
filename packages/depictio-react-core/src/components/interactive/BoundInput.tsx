import React, { useEffect, useRef, useState } from 'react';
import { NumberInput, Text } from '@mantine/core';

/**
 * A slider value that is plain text until it is wanted: hover underlines it,
 * click turns it into a small number box for typing an exact value.
 *
 * What is typed stays local and is reported once, on blur or Enter, so a
 * six-digit number is one filter update and not six; Escape drops it.
 * `value` is the slider's current value as the reader reads it; the text
 * always shows it again after a commit. `onCommit` receives the raw typed
 * number or an empty string and decides what it means (clamping, step, order).
 */
const BoundInput: React.FC<{
  value: number;
  onCommit: (typed: number | string) => void;
  label: string;
  /** Digits on display. The typed text is never rounded. */
  format?: (v: number) => string;
  width?: number;
}> = ({ value, onCommit, label, format, width = 64 }) => {
  const shown = format ? Number(format(value)) : value;
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<number | string>(shown);
  const cancelled = useRef(false);
  useEffect(() => {
    if (!editing) setDraft(shown);
  }, [shown, editing]);

  const finish = () => {
    setEditing(false);
    // Untouched box: its text is the rounded display of `value`, not a new value.
    if (!cancelled.current && draft !== shown) onCommit(draft);
    cancelled.current = false;
  };

  if (!editing) {
    return (
        <Text
          component="button"
          type="button"
          size="xs"
          c="dimmed"
          aria-label={label}
          title="Click to type an exact value"
          onClick={() => {
            setDraft(shown);
            setEditing(true);
          }}
          style={{
            font: 'inherit',
            background: 'none',
            border: 0,
            padding: '0 2px',
            cursor: 'text',
            fontVariantNumeric: 'tabular-nums',
          }}
          className="bound-value"
        >
          {shown}
        </Text>
    );
  }

  return (
    <NumberInput
      aria-label={label}
      size="xs"
      w={width}
      hideControls
      autoFocus
      onFocus={(e) => e.currentTarget.select()}
      value={draft}
      onChange={setDraft}
      onBlur={finish}
      onKeyDown={(e) => {
        if (e.key === 'Enter') finish();
        if (e.key === 'Escape') {
          cancelled.current = true;
          finish();
        }
      }}
      styles={{ input: { fontVariantNumeric: 'tabular-nums', textAlign: 'center' } }}
    />
  );
};

export default BoundInput;
