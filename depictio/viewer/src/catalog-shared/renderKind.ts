/**
 * What a catalog render looks like, as a short label.
 *
 * plotly's `histogram` over a categorical column draws one bar per category (the
 * row count, or the sum of `y`), which reads as a bar chart: the label says so
 * rather than repeating the declared `visu_type`. Column types are not known
 * here, so the server sends the label as `display_kind` (same rule as
 * `display_kind` in depictio/models/components/advanced_viz/catalog.py:
 * categorical x -> "bar (count)", with y -> "bar (sum)", numeric -> "histogram").
 *
 * A label only. The tile, its YAML snippet and the component built from the
 * render keep reading `visu_type` as declared.
 */

import type { CatalogRender } from 'depictio-react-core';

type FigureLabelInput = Pick<CatalogRender, 'visu_type' | 'display_kind' | 'dict_kwargs'>;

/** The label of a UI-mode figure: the server's `display_kind`, else the one rule
 *  that needs no column types (a `bar` with no `y` counts rows), else `visu_type`. */
export function figureKindLabel(render: FigureLabelInput): string {
  if (render.display_kind) return render.display_kind;
  const kwargs = render.dict_kwargs ?? {};
  if (render.visu_type === 'bar' && typeof kwargs.x === 'string' && typeof kwargs.y !== 'string') {
    return 'bar (count)';
  }
  return render.visu_type ?? '';
}
