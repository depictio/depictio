import React, { useEffect, useRef, useState } from 'react';
import { NumberInput } from '@mantine/core';

export interface BoundFieldSpec {
  label: string;
  value: number;
  onCommit: (typed: number | string) => void;
}

/**
 * Exact-value entry with no extra chrome: double-click a slider (or press Enter
 * on a focused handle) and the value bubble of the nearest handle turns into a
 * small number box, right where the bubble is. Nothing is added at rest and no
 * height is reserved.
 *
 * `fields[i]` belongs to the i-th handle. What is typed stays local and is
 * reported once, on blur or Enter (one filter update, not one per digit);
 * Escape drops it. An untouched box never reports its rounded text back as a
 * new value.
 */
const BoundHoverEditor: React.FC<{
  fields: BoundFieldSpec[];
  format?: (v: number) => string;
  children: React.ReactNode;
}> = ({ fields, format, children }) => {
  const wrap = useRef<HTMLDivElement>(null);
  // Which handle is being typed into, and where its centre is in the wrapper.
  const [edit, setEdit] = useState<{ index: number; left: number } | null>(null);
  const [draft, setDraft] = useState<number | string>('');
  const cancelled = useRef(false);

  const shownOf = (i: number) => {
    const v = fields[i].value;
    return format ? Number(format(v)) : v;
  };

  const open = (clientX: number) => {
    const root = wrap.current;
    if (!root) return;
    const thumbs = Array.from(root.querySelectorAll<HTMLElement>('[role="slider"]'));
    if (thumbs.length === 0) return;
    const box = root.getBoundingClientRect();
    let best = 0;
    let bestDist = Infinity;
    thumbs.forEach((t, i) => {
      const r = t.getBoundingClientRect();
      const d = Math.abs(clientX - (r.left + r.width / 2));
      if (d < bestDist) {
        best = i;
        bestDist = d;
      }
    });
    const idx = Math.min(best, fields.length - 1);
    const r = thumbs[idx].getBoundingClientRect();
    setDraft(shownOf(idx));
    cancelled.current = false;
    // Kept inside the control, so a handle at an end does not push the box out.
    const half = 34;
    const left = Math.min(box.width - half, Math.max(half, r.left + r.width / 2 - box.left));
    setEdit({ index: idx, left });
  };

  const finish = () => {
    if (!edit) return;
    const { index } = edit;
    setEdit(null);
    if (!cancelled.current && draft !== shownOf(index)) fields[index].onCommit(draft);
    cancelled.current = false;
  };

  useEffect(() => {
    // The slider moved under an open box (a reset, a clamp elsewhere): drop it.
    if (edit && !fields[edit.index]) setEdit(null);
  }, [edit, fields]);

  return (
    <div
      ref={wrap}
      className={edit ? 'bound-editing' : undefined}
      style={{ position: 'relative' }}
      onDoubleClick={(e) => open(e.clientX)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' && (e.target as HTMLElement).getAttribute('role') === 'slider') {
          const r = (e.target as HTMLElement).getBoundingClientRect();
          open(r.left + r.width / 2);
        }
      }}
    >
      {children}
      {edit ? (
        <NumberInput
          aria-label={fields[edit.index].label}
          size="xs"
          hideControls
          autoFocus
          w={68}
          value={draft}
          onChange={setDraft}
          onFocus={(e) => e.currentTarget.select()}
          onBlur={finish}
          onKeyDown={(e) => {
            e.stopPropagation();
            if (e.key === 'Enter') e.currentTarget.blur();
            if (e.key === 'Escape') {
              cancelled.current = true;
              e.currentTarget.blur();
            }
          }}
          styles={{
            root: {
              position: 'absolute',
              top: -30,
              left: edit.left,
              transform: 'translateX(-50%)',
              zIndex: 5,
            },
            input: {
              fontVariantNumeric: 'tabular-nums',
              textAlign: 'center',
              height: 24,
              minHeight: 24,
              padding: '0 6px',
            },
          }}
        />
      ) : null}
    </div>
  );
};

export default BoundHoverEditor;
