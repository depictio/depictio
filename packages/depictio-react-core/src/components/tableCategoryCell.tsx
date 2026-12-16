import React, { createContext, useContext } from 'react';
import type { ICellRendererParams } from 'ag-grid-community';

import { hasPinnedColors, pinnedCategoryColor } from '../categoryColors';
import type { CategoryColorSource } from '../categoryColors';

/**
 * A table cell that wears its category colour: a dot, then the value.
 *
 * Only a column the dashboard gives colours to (`category_colors`, own or
 * inherited) gets one, the same rule as a filter's chips: the dot is the
 * colour every figure draws that value in, so it carries a meaning. A value the
 * author did not list takes no dot, and a column without pinned colours is
 * left as plain text, since a colour handed out by position would read as a
 * meaning it does not have.
 */
export function pinnedColourColumns(
  source: CategoryColorSource | null | undefined,
  fields: readonly string[],
): Set<string> {
  const out = new Set<string>();
  for (const f of fields) if (hasPinnedColors(source, f)) out.add(f);
  return out;
}

/** How a coloured value is drawn: a chip tinted with its colour (the default,
 *  a soft badge), or a plain dot before the value. */
export type CategoryCellStyle = 'dot' | 'chip';
export const CategoryCellStyleContext = createContext<CategoryCellStyle>('chip');

/** Cell renderer reading the latest colour source through a ref, so a colour
 *  change repaints the cell without replacing the column definitions (which
 *  would reset the reader's sort). */
export function categoryDotCellRenderer(
  sourceRef: React.MutableRefObject<CategoryColorSource | null | undefined>,
  field: string,
) {
  const CategoryDotCell: React.FC<ICellRendererParams> = ({ value }) => {
    const style = useContext(CategoryCellStyleContext);
    if (value === null || value === undefined || value === '') return null;
    const colour = pinnedCategoryColor(sourceRef.current, field, value);
    if (colour && style === 'chip') {
      return (
        <span
          data-testid="table-category-chip"
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 6,
            maxWidth: '100%',
            padding: '1px 9px',
            borderRadius: 999,
            lineHeight: 1.5,
            fontWeight: 500,
            background: `color-mix(in srgb, ${colour} 16%, transparent)`,
            border: `1px solid color-mix(in srgb, ${colour} 28%, transparent)`,
            color: `color-mix(in srgb, ${colour} 72%, var(--mantine-color-text))`,
          }}
        >
          <span
            aria-hidden
            style={{ flex: '0 0 auto', width: 7, height: 7, borderRadius: '50%', background: colour }}
          />
          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{String(value)}</span>
        </span>
      );
    }
    return (
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
        {colour && (
          <span
            aria-hidden
            data-testid="table-category-dot"
            style={{
              flex: '0 0 auto',
              width: 9,
              height: 9,
              borderRadius: '50%',
              background: colour,
            }}
          />
        )}
        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{String(value)}</span>
      </span>
    );
  };
  return CategoryDotCell;
}
