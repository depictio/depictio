import { getChromeStyle } from './chromeStyle';
import type { ChromeStyle } from './chromeStyle';

type Obj = Record<string, unknown>;

const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);

function deepMerge(base: unknown, patch: Obj): Obj {
  const out: Obj = { ...(isObj(base) ? base : {}) };
  for (const [k, v] of Object.entries(patch)) {
    out[k] = isObj(v) && isObj(out[k]) ? deepMerge(out[k], v) : v;
  }
  return out;
}

/** `xaxis`, `xaxis2`, ... : the axis keys a patch's `xaxis` / `yaxis` covers. */
function axisKeys(layout: Obj, axis: 'xaxis' | 'yaxis'): string[] {
  const keys = Object.keys(layout).filter(
    (k) => k === axis || (k.startsWith(axis) && /^\d+$/.test(k.slice(axis.length))),
  );
  return keys.includes(axis) ? keys : [axis, ...keys];
}

/**
 * Merges `patch` into `layout`. `over` decides who wins a key both set: the
 * patch (true) or the layout (false). A patch's `xaxis` / `yaxis` apply to
 * every x / y axis of the figure (facets included).
 */
function mergeLayout(layout: Obj, patch: Obj, over: boolean): Obj {
  const out: Obj = { ...layout };
  const merge = (cur: unknown, v: unknown): unknown => {
    if (!isObj(v)) return over || cur === undefined ? v : cur;
    if (!isObj(cur)) return over || cur === undefined ? v : cur;
    return over ? deepMerge(cur, v) : deepMerge(v, cur);
  };
  for (const [k, v] of Object.entries(patch)) {
    if ((k === 'xaxis' || k === 'yaxis') && isObj(v)) {
      for (const key of axisKeys(out, k)) out[key] = merge(out[key], v);
    } else {
      out[k] = merge(out[k], v);
    }
  }
  return out;
}

const get = (o: unknown, ...path: string[]): unknown =>
  path.reduce<unknown>((cur, k) => (isObj(cur) ? cur[k] : undefined), o);

/**
 * An axis whose tick labels carry a colour of their own says which series it
 * measures (the server colours a two-axis figure's axes after their series):
 * it keeps that ink, its title's and its line through a style's patch, which
 * would otherwise turn every axis grey and lose the pairing.
 */
function keepSeriesInk(patched: Obj, own: Obj): Obj {
  const out: Obj = { ...patched };
  for (const key of Object.keys(own)) {
    if (!/^[xy]axis\d*$/.test(key)) continue;
    const axis = own[key];
    const tick = get(axis, 'tickfont', 'color');
    // Ticks and line in one colour: the server's series axis, not a preset's grey.
    if (typeof tick !== 'string' || !isObj(axis) || axis.linecolor !== tick) continue;
    if (!isObj(out[key])) continue;
    const next = deepMerge(out[key], { tickfont: { color: tick } });
    const title = get(axis, 'title', 'font', 'color');
    if (typeof title === 'string') {
      next.title = deepMerge(next.title, { font: { color: title } });
    }
    next.linecolor = tick;
    if (axis.showline !== undefined) next.showline = axis.showline;
    out[key] = next;
  }
  return out;
}

/**
 * Applies the active chrome style's Plotly theme to a figure layout: its
 * `plotlyDefaults` fill what the figure leaves unset, then its `plotly` patch
 * overrides, except a series-coloured axis (`keepSeriesInk`). The layout
 * comes back untouched when the style has neither.
 */
export function applyChromePlotly(
  layout: Obj,
  scheme: 'light' | 'dark',
  style: ChromeStyle = getChromeStyle(),
): Obj {
  const defaults = style.plotlyDefaults?.(scheme, layout);
  const patch = style.plotly?.(scheme);
  let out = layout;
  if (defaults) out = mergeLayout(out, defaults, false);
  if (patch) out = keepSeriesInk(mergeLayout(out, patch, true), layout);
  return out;
}
