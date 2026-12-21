/**
 * Pure helpers of the section yearbook: what the rows say about the layout
 * (sections, tile extents, category values) and how they reach the GenomeSpy
 * dataset. No DOM, no React.
 *
 * The facts come from the JSON sample the renderer fetches first: it is hash
 * sampled, so it holds every section of a real table and the shape of each.
 * The full table (Arrow) then fills the same dataset; the spec built from the
 * sample keeps working because it names fields, not rows.
 */

import { defaultGalleryColumns, fitGalleryColumns, LABEL_BAND } from './yearbookSpec';

export type ColumnarRows = Record<string, unknown[]>;

export interface YearbookFacets {
  /** Distinct sections, in gallery order. */
  sections: string[];
  /** Smallest x and y of each section, aligned with `sections`. */
  origins: Array<[number, number]>;
  /** Largest extent any section has, padded a little. */
  tile: { width: number; height: number };
  galleryColumns: number;
  /** Distinct values of each category column, most frequent first. */
  categories: Record<string, string[]>;
  /** Rows the facts were read from. */
  rowCount: number;
  /** Padded extent of the embedding columns, when the table has them. */
  embedding: { x: [number, number]; y: [number, number] } | null;
}

/** A section / category value as the string both data paths agree on. */
export const asKey = (value: unknown): string => (value == null ? '' : String(value));

/** `2` before `10`, `S2` before `S10`. */
export const compareSections = (a: string, b: string): number =>
  a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });

const finite = (value: unknown): number | null => {
  if (value == null || value === '') return null;
  const n = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(n) ? n : null;
};

/** Slack around a tile so cells the sample missed stay inside their slot. */
export const TILE_PADDING = 0.04;
/** Distinct values kept per category: more than a legend can name. */
export const MAX_CATEGORY_VALUES = 60;

export function rowCountOf(rows: ColumnarRows | null | undefined): number {
  if (!rows) return 0;
  const first = Object.values(rows)[0];
  return first ? first.length : 0;
}

export interface FacetFields {
  x: string;
  y: string;
  section: string;
  categories: string[];
  embeddingX?: string | null;
  embeddingY?: string | null;
}

/** Slack around the embedding extent: the sample misses the outermost cells. */
export const EMBEDDING_PADDING = 0.06;

function paddedExtent(values: unknown[] | undefined): [number, number] | null {
  if (!values) return null;
  let lo = Infinity;
  let hi = -Infinity;
  for (const v of values) {
    const n = finite(v);
    if (n === null) continue;
    if (n < lo) lo = n;
    if (n > hi) hi = n;
  }
  if (!Number.isFinite(lo)) return null;
  const span = hi - lo || Math.abs(lo) || 1;
  return [lo - span * EMBEDDING_PADDING, hi + span * EMBEDDING_PADDING];
}

/** Read the layout facts off a column-oriented row set. */
export function deriveFacets(
  rows: ColumnarRows,
  fields: FacetFields,
  galleryColumns?: number | null,
  /** Pixel aspect (width / height) of the gallery: picks the default columns. */
  galleryAspect?: number | null,
): YearbookFacets {
  const n = rowCountOf(rows);
  // No section column: one tile holds every cell.
  const sectionCol = fields.section ? (rows[fields.section] ?? []) : null;
  const xs = rows[fields.x] ?? [];
  const ys = rows[fields.y] ?? [];

  const extents = new Map<string, { x0: number; x1: number; y0: number; y1: number }>();
  for (let i = 0; i < n; i += 1) {
    const key = sectionCol ? asKey(sectionCol[i]) : '';
    let e = extents.get(key);
    if (!e) {
      e = { x0: Infinity, x1: -Infinity, y0: Infinity, y1: -Infinity };
      extents.set(key, e);
    }
    const x = finite(xs[i]);
    const y = finite(ys[i]);
    if (x !== null) {
      if (x < e.x0) e.x0 = x;
      if (x > e.x1) e.x1 = x;
    }
    if (y !== null) {
      if (y < e.y0) e.y0 = y;
      if (y > e.y1) e.y1 = y;
    }
  }

  const sections = [...extents.keys()].sort(compareSections);
  const origins: Array<[number, number]> = [];
  let width = 0;
  let height = 0;
  for (const key of sections) {
    const e = extents.get(key)!;
    const x0 = Number.isFinite(e.x0) ? e.x0 : 0;
    const y0 = Number.isFinite(e.y0) ? e.y0 : 0;
    const x1 = Number.isFinite(e.x1) ? e.x1 : x0;
    const y1 = Number.isFinite(e.y1) ? e.y1 : y0;
    // A tile is centred on its section, like the upstream yearbook's data.
    origins.push([(x0 + x1) / 2, (y0 + y1) / 2]);
    width = Math.max(width, x1 - x0);
    height = Math.max(height, y1 - y0);
  }
  // A degenerate extent (one point, one column) still needs a tile.
  const side = Math.max(width, height, 1);
  const tile = {
    width: (width > 0 ? width : side) * (1 + TILE_PADDING),
    height: (height > 0 ? height : side) * (1 + TILE_PADDING),
  };
  // Each section is centred in its tile; the pitch (the larger side) keeps
  // neighbours apart.

  const ex = fields.embeddingX ? paddedExtent(rows[fields.embeddingX]) : null;
  const ey = fields.embeddingY ? paddedExtent(rows[fields.embeddingY]) : null;
  const embeddingExtent = ex && ey ? { x: ex, y: ey } : null;
  const embeddingX = fields.embeddingX;
  const embeddingY = fields.embeddingY;

  const categories: Record<string, string[]> = {};
  for (const col of fields.categories) {
    const counts = new Map<string, number>();
    for (const v of rows[col] ?? []) {
      const key = asKey(v);
      if (key === '') continue;
      counts.set(key, (counts.get(key) ?? 0) + 1);
    }
    categories[col] = [...counts.entries()]
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
      .slice(0, MAX_CATEGORY_VALUES)
      .map(([k]) => k);
  }

  return {
    sections,
    origins,
    tile,
    galleryColumns: Math.max(
      1,
      Math.min(
        galleryColumns ??
          (galleryAspect
            ? fitGalleryColumns(
                sections.length,
                galleryAspect,
                (tile.height + Math.max(tile.width, tile.height) * LABEL_BAND) / Math.max(tile.width, tile.height, Number.EPSILON),
              )
            : defaultGalleryColumns(sections.length)),
        Math.max(1, sections.length),
      ),
    ),
    categories,
    rowCount: n,
    embedding: embeddingX && embeddingY ? embeddingExtent : null,
  };
}

/** True when the distinct values were cut at `MAX_CATEGORY_VALUES`. */
export function categoryTruncated(rows: ColumnarRows, column: string): boolean {
  const seen = new Set<string>();
  for (const v of rows[column] ?? []) {
    const key = asKey(v);
    if (key !== '') seen.add(key);
    if (seen.size > MAX_CATEGORY_VALUES) return true;
  }
  return false;
}

/**
 * The rows with a semantic-zoom rank when the table has none: a seeded
 * shuffle of `0..n-1`, so "the first k% of ranks" is a uniform subset (the
 * Arrow route does the same on the server). Returns the input untouched when
 * the column is there.
 */
export function withShuffleRank(rows: ColumnarRows, rankField: string, seed = 1540): ColumnarRows {
  if (rows[rankField]) return rows;
  const n = rowCountOf(rows);
  const rank = new Array<number>(n);
  for (let i = 0; i < n; i += 1) rank[i] = i;
  // mulberry32: tiny, deterministic, good enough for a display order.
  let a = seed >>> 0;
  const next = () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  for (let i = n - 1; i > 0; i -= 1) {
    const j = Math.floor(next() * (i + 1));
    const tmp = rank[i];
    rank[i] = rank[j];
    rank[j] = tmp;
  }
  return { ...rows, [rankField]: rank };
}

/** The rows in ascending `rankField` order (the order the Arrow route streams
 *  them in), so the browser never has to sort what it draws. */
export function sortedByRank(rows: ColumnarRows, rankField: string): ColumnarRows {
  const rank = rows[rankField];
  if (!rank) return rows;
  const n = rowCountOf(rows);
  const order = Array.from({ length: n }, (_, i) => i).sort((a, b) => Number(rank[a]) - Number(rank[b]));
  const out: ColumnarRows = {};
  for (const [key, column] of Object.entries(rows)) out[key] = order.map((i) => column[i]);
  return out;
}

/** Column-oriented rows to the row objects a GenomeSpy dataset takes. */
export function rowsToObjects(rows: ColumnarRows): Array<Record<string, unknown>> {
  const keys = Object.keys(rows);
  const n = rowCountOf(rows);
  const out = new Array<Record<string, unknown>>(n);
  for (let i = 0; i < n; i += 1) {
    const row: Record<string, unknown> = {};
    for (const k of keys) row[k] = rows[k][i];
    out[i] = row;
  }
  return out;
}

/** Stable text of what shapes the spec: a change rebuilds the embed, rows never do. */
export function facetsSignature(facets: YearbookFacets): string {
  return JSON.stringify([
    facets.sections,
    facets.origins,
    facets.tile,
    facets.galleryColumns,
    facets.categories,
    facets.embedding,
  ]);
}

export interface BrushInterval {
  x?: readonly [number, number] | null;
  y?: readonly [number, number] | null;
}

/** Slack around a tile slot when deciding which sections a brush reaches. */
const SLOT_SLACK = 0.05;

/** Words the server's filter-expression guard refuses anywhere in the text
 *  (`depictio/models/components/filter_expr.py`), strings included. */
const GUARDED_WORDS = new Set([
  'import', 'exec', 'eval', 'compile', 'getattr', 'setattr', 'delattr', 'globals', 'locals', 'vars', 'dir',
  'open', 'os', 'sys', 'subprocess', 'shutil', 'pathlib', 'lambda', 'def', 'class', 'for', 'while', 'with',
  'raise', 'yield', 'assert', 'del', 'global', 'nonlocal', 'breakpoint', 'print', 'input',
]);

/** A name that can sit inside a quoted filter expression and clear the guard. */
export function isGuardSafe(name: string): boolean {
  if (!/^[A-Za-z0-9_.\- ]{1,80}$/.test(name) || /__\w+__/.test(name)) return false;
  return !name.split(/[^A-Za-z0-9_]+/).some((token) => GUARDED_WORDS.has(token));
}

const numberLiteral = (n: number): string => String(Number(n.toPrecision(10)));

const between = (column: string, range: readonly [number, number]): string =>
  `col('${column}').is_between(${numberLiteral(range[0])}, ${numberLiteral(range[1])})`;

const ordered = (range: readonly [number, number]): [number, number] =>
  range[0] <= range[1] ? [range[0], range[1]] : [range[1], range[0]];

export interface BrushSelectionInput {
  /** The gallery brush, in gallery units. */
  tissue: BrushInterval | null;
  /** The embedding brush, in embedding units. */
  expression: BrushInterval | null;
  fields: {
    x: string;
    y: string;
    /** The section column, or null for a table with one tile. */
    section: string | null;
    embeddingX: string | null;
    embeddingY: string | null;
  };
  sections: readonly string[];
  /** Section centres, aligned with `sections` (the spec's `sectionOriginX/Y`). */
  origins: ReadonlyArray<readonly [number, number]>;
  geometry: { pitch: number; pitchY: number; tileHeight: number; columns: number };
  /** Section values are numbers in the table: written unquoted. */
  sectionIsNumeric: boolean;
}

/** A brush as a dashboard filter: a coarse range plus the exact predicate. */
export interface BrushSelection {
  /** Column of the coarse range (a plain RangeSlider filter). */
  column: string;
  range: [number, number];
  /** The exact selection as a Polars filter expression, applied with the range. */
  expr: string;
  /** Sections the gallery brush reaches (empty for the embedding alone). */
  sections: string[];
}

/**
 * What a committed brush selects, as predicates instead of a list of cells.
 *
 * The embedding brush is a box on the embedding columns. The gallery brush is
 * a box in gallery units, and a cell sits at `x - originX[section] + slotX`
 * (the spec's `galleryX`), so inside section `s` the same box is
 * `x in [gx0 - slotX + originX, gx1 - slotX + originX]`: one rectangle per
 * section the box reaches. Both active means both hold. Nothing is read back
 * from the canvas: the cost no longer depends on how many cells are inside.
 *
 * Returns null when the brush cannot be written as an expression the server
 * accepts (a section or column name the guard would refuse) or reaches no
 * section.
 */
export function brushSelection(input: BrushSelectionInput): BrushSelection | null {
  const { tissue, expression, fields } = input;
  const columns = [fields.x, fields.y, fields.section, fields.embeddingX, fields.embeddingY];
  if (columns.some((c) => c != null && !isGuardSafe(c))) return null;

  const hasTissue = Boolean(tissue?.x && tissue?.y);
  const hasExpression = Boolean(expression && (expression.x || expression.y) && fields.embeddingX && fields.embeddingY);
  if (!hasTissue && !hasExpression) return null;

  const embeddingTerm = hasExpression
    ? [
        expression!.x ? between(fields.embeddingX as string, ordered(expression!.x)) : null,
        expression!.y ? between(fields.embeddingY as string, ordered(expression!.y)) : null,
      ]
        .filter((t): t is string => t !== null)
        .join(' & ')
    : null;

  if (!hasTissue) {
    const range = expression!.x ?? expression!.y;
    const column = expression!.x ? (fields.embeddingX as string) : (fields.embeddingY as string);
    return { column, range: ordered(range as readonly [number, number]), expr: embeddingTerm as string, sections: [] };
  }

  const { pitch, pitchY, tileHeight, columns: galleryColumns } = input.geometry;
  const gx = ordered(tissue!.x as readonly [number, number]);
  const gy = ordered(tissue!.y as readonly [number, number]);
  const terms: string[] = [];
  const reached: string[] = [];
  let lo = Infinity;
  let hi = -Infinity;
  const count = fields.section ? input.sections.length : 1;
  for (let i = 0; i < count; i += 1) {
    const name = fields.section ? input.sections[i] : '';
    if (fields.section && !isGuardSafe(name)) return null;
    const column = i % galleryColumns;
    const row = Math.floor(i / galleryColumns);
    const slotX = column * pitch;
    const slotY = row * pitchY;
    const slack = pitch * SLOT_SLACK;
    if (gx[1] < slotX - slack || gx[0] > slotX + pitch + slack) continue;
    if (gy[1] < slotY - slack || gy[0] > slotY + tileHeight + slack) continue;
    const [ox, oy] = input.origins[i] ?? [0, 0];
    const parts: string[] = [];
    if (fields.section) {
      parts.push(`col('${fields.section}') == ${input.sectionIsNumeric ? numberLiteral(Number(name)) : `'${name}'`}`);
    }
    const xRange: [number, number] = [gx[0] - (slotX + pitch / 2) + ox, gx[1] - (slotX + pitch / 2) + ox];
    parts.push(between(fields.x, xRange));
    parts.push(between(fields.y, [gy[0] - (slotY + tileHeight / 2) + oy, gy[1] - (slotY + tileHeight / 2) + oy]));
    lo = Math.min(lo, xRange[0]);
    hi = Math.max(hi, xRange[1]);
    terms.push(`(${parts.join(' & ')})`);
    reached.push(name);
  }
  if (!terms.length) return null;
  const union = terms.join(' | ');
  return {
    column: fields.x,
    range: [lo, hi],
    expr: embeddingTerm ? `(${embeddingTerm}) & (${union})` : union,
    sections: reached,
  };
}
