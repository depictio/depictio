import React, { useEffect, useRef, useState } from 'react';
import { Group, NumberInput, Popover, Text } from '@mantine/core';

/** One number box of the hover card. Typed text stays local and is reported
 *  once, on blur or Enter (one filter update, not one per digit); Escape drops
 *  it. `value` is what the slider holds, shown rounded by `format`; an
 *  untouched box never reports its rounded text back as a new value. */
const BoundField: React.FC<{
  value: number;
  onCommit: (typed: number | string) => void;
  label: string;
  caption?: string;
  format?: (v: number) => string;
}> = ({ value, onCommit, label, caption, format }) => {
  const shown = format ? Number(format(value)) : value;
  const [draft, setDraft] = useState<number | string>(shown);
  const [focused, setFocused] = useState(false);
  const cancelled = useRef(false);
  useEffect(() => {
    if (!focused) setDraft(shown);
  }, [shown, focused]);

  const finish = () => {
    setFocused(false);
    if (!cancelled.current && draft !== shown) onCommit(draft);
    cancelled.current = false;
    setDraft(shown);
  };

  return (
    <Group gap={6} wrap="nowrap">
      {caption ? (
        <Text size="xs" c="dimmed">
          {caption}
        </Text>
      ) : null}
      <NumberInput
        aria-label={label}
        size="xs"
        w={72}
        hideControls
        value={draft}
        onChange={setDraft}
        onFocus={(e) => {
          setFocused(true);
          e.currentTarget.select();
        }}
        onBlur={finish}
        onKeyDown={(e) => {
          if (e.key === 'Enter') e.currentTarget.blur();
          if (e.key === 'Escape') {
            cancelled.current = true;
            e.currentTarget.blur();
          }
        }}
        styles={{ input: { fontVariantNumeric: 'tabular-nums', textAlign: 'center' } }}
      />
    </Group>
  );
};

export interface BoundFieldSpec {
  label: string;
  caption?: string;
  value: number;
  onCommit: (typed: number | string) => void;
}

/**
 * Exact-value entry for a slider that takes no room at rest: a small card with
 * the number boxes opens under the control while the pointer rests on it, and
 * stays open while one of its boxes has the focus (so typing is never cut off
 * by the pointer drifting away). Keyboard focus on a box opens it too.
 */
const BoundHoverEditor: React.FC<{
  fields: BoundFieldSpec[];
  format?: (v: number) => string;
  children: React.ReactNode;
}> = ({ fields, format, children }) => {
  const [opened, setOpened] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout>>();
  const typing = useRef(false);
  const hovering = useRef(false);
  const blocked = useRef(false);
  const schedule = (next: boolean, delay: number) => {
    clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      if (next && blocked.current) return;
      if (!next && (typing.current || hovering.current)) return;
      setOpened(next);
    }, delay);
  };
  useEffect(() => () => clearTimeout(timer.current), []);

  return (
    <Popover
      opened={opened}
      position="bottom"
      withArrow
      shadow="md"
      withinPortal
      trapFocus={false}
      closeOnClickOutside={false}
    >
      <Popover.Target>
        <div
          // While the card is open the thumbs' own value bubbles would say the
          // same thing twice (see sliderMarks.css).
          className={opened ? 'bound-card-open' : undefined}
          // Grabbing a handle is dragging, not typing: the card gets out of the
          // way and the handles' bubbles come back until the pointer leaves.
          onPointerDown={() => {
            clearTimeout(timer.current);
            blocked.current = true;
            setOpened(false);
          }}
          onMouseEnter={() => {
            hovering.current = true;
            if (!blocked.current) schedule(true, 450);
          }}
          onMouseLeave={() => {
            hovering.current = false;
            blocked.current = false;
            schedule(false, 200);
          }}
        >
          {children}
        </div>
      </Popover.Target>
      <Popover.Dropdown
        p="xs"
        onMouseEnter={() => {
          hovering.current = true;
          schedule(true, 0);
        }}
        onMouseLeave={() => {
          hovering.current = false;
          schedule(false, 200);
        }}
        onFocus={() => {
          typing.current = true;
        }}
        onBlur={() => {
          typing.current = false;
          schedule(false, 200);
        }}
      >
        <Group gap="sm" wrap="nowrap">
          {fields.map((f) => (
            <BoundField key={f.label} {...f} format={format} />
          ))}
        </Group>
      </Popover.Dropdown>
    </Popover>
  );
};

export default BoundHoverEditor;
