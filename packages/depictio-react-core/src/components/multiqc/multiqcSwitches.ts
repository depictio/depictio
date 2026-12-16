/**
 * The two view switches MultiQC offers on a plot (#1501): Counts / Percentages
 * on bar plots, Log10 on line and bar plots.
 *
 * The server stamps `layout.meta.depictio_switches` from the plot's own config
 * (`build_multiqc_figure`); a figure without it has no switch. The view is a
 * reader's setting, redrawn here from the figure the server sent: nothing is
 * saved and the render request does not change.
 */

export const SWITCHES_META_KEY = 'depictio_switches';

export interface MultiQCSwitches {
  /** Counts / Percentages */
  cp: boolean;
  /** Log10 */
  log: boolean;
  pct_active: boolean;
  log_active: boolean;
  counts_label: string;
  percent_label: string;
  log_label: string;
  /** The axes the switches act on, e.g. `["xaxis"]`. */
  axes: string[];
}

export interface MultiQCView {
  pct: boolean;
  log: boolean;
}

type Layout = Record<string, unknown>;
type Trace = Record<string, unknown>;
interface FigureLike {
  data?: Trace[] | unknown[];
  layout?: Layout;
}

export function readSwitches(layout: Layout | undefined): MultiQCSwitches | null {
  const meta = layout?.meta as Record<string, unknown> | undefined;
  const raw = meta?.[SWITCHES_META_KEY] as Partial<MultiQCSwitches> | undefined;
  if (!raw || !(raw.cp || raw.log)) return null;
  return {
    cp: !!raw.cp,
    log: !!raw.log,
    pct_active: !!raw.pct_active,
    log_active: !!raw.log_active,
    counts_label: raw.counts_label || 'Counts',
    percent_label: raw.percent_label || 'Percentages',
    log_label: raw.log_label || 'Log10',
    axes: Array.isArray(raw.axes) ? raw.axes : [],
  };
}

/** The view the plot's own config starts in. */
export function switchDefaults(sw: MultiQCSwitches): MultiQCView {
  return { pct: sw.cp && sw.pct_active, log: sw.log && sw.log_active };
}

/** Each bar's segments as a share of the bar's total, per category. */
function toPercent(data: Trace[]): Trace[] {
  const bars = data.filter((t) => t.type === 'bar');
  const sample = (t: Trace): { cats: unknown[]; vals: number[]; valKey: 'x' | 'y' } => {
    const horizontal = t.orientation !== 'v';
    const valKey = horizontal ? 'x' : 'y';
    return {
      cats: ((horizontal ? t.y : t.x) as unknown[]) ?? [],
      vals: ((t[valKey] as number[]) ?? []).map((v) => Number(v) || 0),
      valKey,
    };
  };
  const totals = new Map<unknown, number>();
  for (const t of bars) {
    const { cats, vals } = sample(t);
    cats.forEach((c, i) => totals.set(c, (totals.get(c) ?? 0) + (vals[i] ?? 0)));
  }
  return data.map((t) => {
    if (t.type !== 'bar') return t;
    const { cats, vals, valKey } = sample(t);
    return { ...t, [valKey]: vals.map((v, i) => (totals.get(cats[i]) ? (v / (totals.get(cats[i]) as number)) * 100 : 0)) };
  });
}

/** The figure in `view`; the same object when that is the view it came in. */
export function applySwitches<F extends FigureLike>(figure: F, view: MultiQCView): F {
  const sw = readSwitches(figure.layout);
  if (!sw) return figure;
  const pct = sw.cp && view.pct;
  const log = sw.log && view.log;
  if (!pct && !log) return figure;
  const layout: Layout = { ...(figure.layout ?? {}) };
  for (const axis of sw.axes) {
    const prev = (layout[axis] as Layout | undefined) ?? {};
    const range = { ...((prev.autorangeoptions as Layout | undefined) ?? {}) };
    let next: Layout = { ...prev };
    if (pct) {
      next = { ...next, ticksuffix: '%', hoverformat: '.1f' };
      range.minallowed = 0;
      range.maxallowed = 100;
    }
    if (log) {
      next.type = 'log';
      for (const k of ['minallowed', 'maxallowed']) {
        const v = range[k] as number | undefined;
        range[k] = typeof v === 'number' && v > 0 ? Math.log10(v) : undefined;
      }
    }
    layout[axis] = { ...next, autorangeoptions: range };
  }
  const data = figure.data && pct ? toPercent(figure.data as Trace[]) : figure.data;
  return { ...figure, data, layout };
}
