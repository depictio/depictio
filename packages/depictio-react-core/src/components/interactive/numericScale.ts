/**
 * Where a numeric slider is allowed to stop, and which stops it names.
 *
 * Both sliders used to divide their range into a hundred steps and label five
 * evenly spaced positions, whatever the column held. On a whole-number column
 * spanning a handful of values — a year, a run index, a replicate number — that
 * yields a fractional step, so the thumb lands between two values the column
 * never takes and the values it does take are reachable only by luck or by
 * dragging to an end.
 *
 * Such a column is therefore laid out from its own values: one step per value,
 * one mark per value, and the slider restricted to those marks. Everything
 * wider or fractional keeps the continuous treatment, which is the right one
 * for a measurement.
 */

/** Above this many stops, one mark per value stops being a scale and turns into
 *  a row of overlapping labels — a wide column is better served by a few evenly
 *  spaced anchors. */
const MAX_DISCRETE_STOPS = 12;

/** Captions a discrete scale draws at most. Twelve years on a Filters-panel
 *  slider is a row of four-digit labels running into each other; the other
 *  stops keep their tick, uncaptioned, so every value stays reachable. */
const MAX_DISCRETE_LABELS = 6;

/**
 * Which of `count` discrete stops carry a caption: the first, the last and a
 * few evenly spread between them (`round(j * last / (k - 1))`), so the bounds
 * are always named and no two captions are next-door neighbours.
 *
 * Every n-th stop plus the last used to leave the last stride short: eight
 * years captioned 2018, 2020, 2022, 2024 and 2025, the last two drawn into
 * each other. Spreading the captions evenly keeps every gap within one stop of
 * the others, and fewer captions are drawn when that is what keeps them at
 * least two stops apart.
 */
export function labelledStops(count: number, maxLabels: number = MAX_DISCRETE_LABELS): Set<number> {
  const out = new Set<number>();
  if (count <= 0) return out;
  if (count <= maxLabels) {
    for (let i = 0; i < count; i += 1) out.add(i);
    return out;
  }
  const last = count - 1;
  const captions = Math.max(2, Math.min(maxLabels, Math.floor(last / 2) + 1));
  for (let j = 0; j < captions; j += 1) out.add(Math.round((j * last) / (captions - 1)));
  return out;
}

/** Marks drawn on a continuous scale when the author has not asked for a
 *  specific number. */
const DEFAULT_MARKS = 5;

export interface SliderMark {
  value: number;
  /** Omitted for a mark that should sit on the track without a caption. */
  label?: string;
}

/** Column facts the layout is derived from. `dtype` and `unique` come from the
 *  DC specs; both are optional so a caller with bounds alone still gets a
 *  sensible scale. */
export interface ColumnScaleStats {
  min: number;
  max: number;
  dtype?: string | null;
  unique?: number | null;
}

export interface NumericScale {
  step: number;
  marks: SliderMark[];
  /** True when every stop is a value the column actually takes. The slider can
   *  then be restricted to the marks without hiding anything from the user. */
  discrete: boolean;
}

/**
 * Slider value as a reader would write it: an integer bare, a fraction with
 * enough decimals to tell neighbouring stops apart and no more.
 *
 * Three decimals is the ceiling whatever the magnitude. Below 1 this used to
 * spell out four, which on a sub-unit column turned every mark and every drag
 * readout into a wall of digits nobody was reading; a fourth decimal has never
 * been what tells two stops apart at a width the Filters panel can offer.
 */
export function formatSliderValue(v: number): string {
  if (!Number.isFinite(v)) return String(v);
  if (Number.isInteger(v)) return String(v);
  const abs = Math.abs(v);
  const decimals = abs >= 100 ? 1 : abs >= 1 ? 2 : 3;
  return String(Number(v.toFixed(decimals)));
}

export interface NumericScaleOptions {
  /** Marks on a continuous scale. Ignored by a discrete one, which marks every
   *  value it has. */
  marksNumber?: number;
  /** Force the continuous treatment — a log10 slider works on transformed
   *  bounds, where whole numbers mean nothing about the underlying column. */
  continuous?: boolean;
  format?: (value: number) => string;
}

export function buildNumericScale(
  stats: ColumnScaleStats,
  options: NumericScaleOptions = {},
): NumericScale {
  const format = options.format ?? formatSliderValue;
  const { min, max } = stats;
  const span = max - min;

  // A constant column: one stop, and a step that is merely legal (Mantine
  // rejects 0) since there is nowhere to move.
  if (!Number.isFinite(span) || span <= 0) {
    return { step: 1, marks: [{ value: min, label: format(min) }], discrete: false };
  }

  // The dtype is the reliable signal; bounds are the fallback for callers that
  // do not carry specs (the catalog preview's mock API, say). A float column
  // whose min and max happen to be whole is then treated as whole-number too,
  // which costs nothing: its stops are still values it could hold.
  const integral = stats.dtype
    ? /^u?int/i.test(stats.dtype)
    : Number.isInteger(min) && Number.isInteger(max);

  const stops = span + 1;
  // `unique` short of `stops` means the integers are not contiguous — the
  // column skips some of the values between its bounds. Marking every integer
  // would then offer values it never takes, so that case falls through to the
  // continuous branch (which still steps by 1, so it never offers a fraction
  // either).
  const contiguous = stats.unique == null || stats.unique === stops;
  if (integral && !options.continuous && stops <= MAX_DISCRETE_STOPS && contiguous) {
    // Every stop keeps its mark (the slider is restricted to them), but only
    // a few are captioned: a label per value overlaps once there are more than
    // a handful.
    const captioned = labelledStops(stops);
    return {
      step: 1,
      marks: Array.from({ length: stops }, (_, i) =>
        captioned.has(i) ? { value: min + i, label: format(min + i) } : { value: min + i },
      ),
      discrete: true,
    };
  }

  const count = Math.max(2, options.marksNumber ?? DEFAULT_MARKS);
  const seen = new Set<number>();
  const marks: SliderMark[] = [];
  for (let i = 0; i < count; i += 1) {
    const raw = min + (span / (count - 1)) * i;
    // Rounding keeps a whole-number column's anchors on whole numbers, and
    // keeps the label formatter off fractions it would have to spell out.
    const value = integral ? Math.round(raw) : raw;
    if (seen.has(value)) continue;
    seen.add(value);
    marks.push({ value, label: format(value) });
  }

  return { step: integral ? 1 : span / 100, marks, discrete: false };
}

/** The range a column's specs report, as `fetchColumnRange` returns it. */
export interface ColumnRangeLike {
  min: number | null;
  max: number | null;
  dtype?: string | null;
  unique?: number | null;
}

/**
 * A range slider's bounds from the column's specs. A missing end falls back to
 * 0 / 100 — what the range slider has always drawn rather than an error, so a
 * column whose specs predate min/max still gets a control.
 */
export function rangeSliderBounds(range: ColumnRangeLike | null | undefined): ColumnScaleStats | null {
  if (!range) return null;
  return {
    min: typeof range.min === 'number' ? range.min : 0,
    max: typeof range.max === 'number' ? range.max : 100,
    dtype: range.dtype,
    unique: range.unique,
  };
}

/**
 * A single-value slider's bounds, or why there are none. Unlike the range
 * slider it needs real bounds, and on a log10 scale they are transformed — so
 * a non-positive end cannot be drawn at all.
 */
export function sliderBounds(
  range: ColumnRangeLike | null | undefined,
  columnName: string | undefined,
  logScale: boolean,
): { bounds: ColumnScaleStats | null; error: string | null } {
  if (!range) return { bounds: null, error: null };
  if (typeof range.min !== 'number' || typeof range.max !== 'number') {
    return { bounds: null, error: `No numeric min/max available for column "${columnName}".` };
  }
  if (!logScale) {
    return {
      bounds: { min: range.min, max: range.max, dtype: range.dtype, unique: range.unique },
      error: null,
    };
  }
  if (range.min <= 0 || range.max <= 0) {
    return {
      bounds: null,
      error: `Cannot apply log10 scale to column "${columnName}" — non-positive bounds.`,
    };
  }
  return { bounds: { min: Math.log10(range.min), max: Math.log10(range.max) }, error: null };
}

/** How a typed number is brought onto a slider's domain. */
export interface TypedBoundOptions {
  /** Slider domain: the transformed one on a log10 slider. */
  min: number;
  max: number;
  /** The typed number is a column value and the domain is its log10. */
  log?: boolean;
  /** The column takes whole numbers only: a typed 5.4 lands on 5. A continuous
   *  column keeps exactly what was typed, since an exact bound is the point. */
  integer?: boolean;
}

/**
 * A number typed into a bound box, as a slider-domain value inside
 * [min, max]; null when it is not a number (an emptied box) or cannot exist on
 * the scale (zero or less on a log10 slider), so the caller can put the old
 * value back instead of filtering on garbage.
 */
export function typedToDomain(
  typed: number | string,
  { min, max, log = false, integer = false }: TypedBoundOptions,
): number | null {
  if (typed === '' || typed === null) return null;
  let v = typeof typed === 'number' ? typed : Number(typed);
  if (!Number.isFinite(v)) return null;
  if (log) {
    if (v <= 0) return null;
    v = Math.log10(v);
  } else if (integer) {
    v = Math.round(v);
  }
  return Math.min(max, Math.max(min, v));
}

/**
 * The range after one end is typed. The other end stays put and an end cannot
 * cross it (min <= max): a low bound typed above the high one stops at the high
 * one, and the other way round.
 */
export function typedRangeBound(
  end: 'low' | 'high',
  typed: number | string,
  current: [number, number],
  options: TypedBoundOptions,
): [number, number] {
  const v = typedToDomain(typed, options);
  if (v === null) return current;
  return end === 'low' ? [Math.min(v, current[1]), current[1]] : [current[0], Math.max(v, current[0])];
}
