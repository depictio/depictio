/**
 * The structure of a clustered heatmap (dendrogram branches, annotation cell
 * outlines) drawn in the plot's muted ink of the scheme on show.
 *
 * plotly-complexheatmap draws that structure in a fixed near-black
 * (`#444444` branches, `#333333` outlines), which vanishes on a dark surface
 * and reads heavier than the data on a light one. Only those two library
 * colours are replaced; every colour the data carries is left as it came.
 */
type Trace = Record<string, unknown>;

const LIBRARY_INK = new Set(['#444444', '#333333']);

const isInk = (c: unknown): boolean => typeof c === 'string' && LIBRARY_INK.has(c.toLowerCase());

/**
 * The trace plotly-complexheatmap adds over the cells that hold no value: a
 * one-colour heatmap in the chrome's neutral grey, hovered as "no data". It is
 * not a value heatmap, so nothing that restyles or reads the value scale may
 * touch it.
 */
export function isMissingCellsTrace(trace: unknown): boolean {
  const meta = (trace as Trace | null)?.meta as Trace | undefined;
  return !!meta && typeof meta === 'object' && meta.complexheatmap === 'missing';
}

/**
 * The no-data cells painted `colour`, the neutral of the scheme on show.
 *
 * The compute paints them once, in whichever theme its request named (the
 * worker draws light unless told otherwise, and a cached result serves both
 * schemes), so on a dark surface they came out a bright light grey: the top of
 * the dark ramp, which runs light = high. The renderer knows the scheme on
 * show, so it repaints them here.
 */
export function recolourMissingCells<T>(data: T[], colour: string): T[] {
  return data.map((trace) => {
    if (!isMissingCellsTrace(trace)) return trace;
    return {
      ...(trace as unknown as Trace),
      colorscale: [
        [0, colour],
        [1, colour],
      ],
    } as unknown as T;
  });
}

/** An evenly spaced Plotly colourscale from a ramp's stops. */
export function rampToColorscale(ramp: readonly string[]): Array<[number, string]> {
  const last = ramp.length - 1;
  return ramp.map((c, i) => [last > 0 ? i / last : 0, c]);
}

/**
 * Cells on their own scale (a rate, a count) have no midpoint to diverge from,
 * so the heatmap wears the shared sequential ramp of the scheme on show instead
 * of the library's teal-grey-orange one. Only heatmap traces are touched.
 */
export function withSequentialScale<T>(data: T[], ramp: readonly string[]): T[] {
  if (ramp.length < 2) return data;
  const scale = rampToColorscale(ramp);
  return data.map((trace) => {
    const t = trace as unknown as Trace;
    if (!t || typeof t !== 'object' || t.type !== 'heatmap' || isMissingCellsTrace(t)) return trace;
    return { ...t, colorscale: scale } as unknown as T;
  });
}

export function inkStructure<T>(data: T[], ink: string): T[] {
  return data.map((trace) => {
    const t = trace as unknown as Trace;
    if (!t || typeof t !== 'object') return trace;
    const line = t.line as Trace | undefined;
    const marker = t.marker as Trace | undefined;
    const markerLine = marker?.line as Trace | undefined;
    const lineInk = line && isInk(line.color);
    const outlineInk = markerLine && isInk(markerLine.color);
    if (!lineInk && !outlineInk) return trace;
    const out: Trace = { ...t };
    if (lineInk) out.line = { ...line, color: ink };
    if (outlineInk) out.marker = { ...marker, line: { ...markerLine, color: ink } };
    return out as unknown as T;
  });
}
