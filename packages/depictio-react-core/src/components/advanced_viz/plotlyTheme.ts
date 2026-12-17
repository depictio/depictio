/**
 * Shared dark-mode helpers for Plotly-based advanced-viz renderers.
 *
 * Strategy: every renderer builds its layout / traces however it wants, then
 * passes them through `applyLayoutTheme(...)` / `applyDataTheme(...)` at the
 * `<Plot>` prop level. The helpers explicitly retint every axis, scene
 * subaxis, legend, annotation, coloraxis, and trace colorbar so we don't
 * depend on Plotly's (unreliable) template-vs-layout precedence rules.
 *
 * Text, grid, zero-line and hover tokens, the font and the default colorway
 * come from depictio's shared plot palette (`plotChrome` / `PLOT_FONT_FAMILY` /
 * `categoricalPalette`); a brand colorway on the theme wins over the palette.
 */
import type { MantineTheme } from '@mantine/core';
import { withReadableTitle } from './axisTitle';

import { brandColorway } from '../../colors';
import { PLOT_FONT_FAMILY, PLOT_FONT_SIZES } from '../../palettes.generated';
import { categoricalPalette, plotChrome } from '../../palettes';
import { applyChromePlotly } from '../../chrome/plotlyPatch';

export interface PlotlyThemeColors {
  textColor: string;
  gridColor: string;
  zeroLineColor: string;
  bgColor: string;
  hoverBg: string;
  hoverBorder: string;
  hoverText: string;
  /** The brand's categorical hues, else depictio's shared palette for the scheme. */
  colorway: string[];
}

export function plotlyThemeColors(isDark: boolean, theme: MantineTheme): PlotlyThemeColors {
  const scheme = isDark ? 'dark' : 'light';
  const chrome = plotChrome(scheme);
  return {
    textColor: chrome.text,
    gridColor: chrome.grid,
    zeroLineColor: chrome.zero,
    bgColor: 'rgba(0,0,0,0)',
    hoverBg: chrome.hover_bg,
    hoverBorder: chrome.hover_border,
    hoverText: chrome.hover_text,
    colorway: brandColorway(theme, isDark) ?? [...categoricalPalette(null, scheme)],
  };
}

/** Baseline Plotly layout fragment to spread into a renderer's layout when it
 *  wants to set bg / template / font up-front (kept for backwards-compat with
 *  renderers that prefer the spread style; the post-pass below will overwrite
 *  whatever is set here so the two approaches converge). */
export function plotlyThemeFragment(isDark: boolean, theme: MantineTheme) {
  const c = plotlyThemeColors(isDark, theme);
  return {
    template: isDark ? 'plotly_dark' : 'plotly_white',
    plot_bgcolor: c.bgColor,
    paper_bgcolor: c.bgColor,
    font: { family: PLOT_FONT_FAMILY, size: PLOT_FONT_SIZES.base, color: c.textColor },
    colorway: c.colorway,
  };
}

/** Per-axis theme overrides — same intent as the post-pass below but as an
 *  inline spread for renderers that build axes explicitly. */
export function plotlyAxisOverrides(isDark: boolean, theme: MantineTheme) {
  const c = plotlyThemeColors(isDark, theme);
  return {
    color: c.textColor,
    gridcolor: c.gridColor,
    zerolinecolor: c.zeroLineColor,
    linecolor: c.gridColor,
    tickfont: { size: PLOT_FONT_SIZES.tick, color: c.textColor },
    title: { font: { size: PLOT_FONT_SIZES.axis_title, color: c.textColor } },
  };
}

function retintAxis(axis: unknown, c: PlotlyThemeColors): Record<string, unknown> {
  const a = { ...((axis || {}) as Record<string, unknown>) };
  a.color = c.textColor;
  a.gridcolor = c.gridColor;
  a.zerolinecolor = c.zeroLineColor;
  a.linecolor = c.gridColor;
  const tickfont = (a.tickfont || {}) as Record<string, unknown>;
  // Sizes are the shared plot palette's where the figure set none of its own.
  a.tickfont = { size: PLOT_FONT_SIZES.tick, ...tickfont, color: c.textColor };
  if (a.title != null) {
    const size = PLOT_FONT_SIZES.axis_title;
    if (typeof a.title === 'string') {
      a.title = { text: a.title, font: { size, color: c.textColor } };
    } else {
      const t = a.title as Record<string, unknown>;
      const tf = (t.font || {}) as Record<string, unknown>;
      a.title = { ...t, font: { size, ...tf, color: c.textColor } };
    }
  }
  return a;
}

function retintColorbar(holder: Record<string, unknown>, c: PlotlyThemeColors): Record<string, unknown> {
  const cb = ((holder.colorbar || {}) as Record<string, unknown>) ?? {};
  const tickfont = (cb.tickfont || {}) as Record<string, unknown>;
  const next: Record<string, unknown> = {
    ...cb,
    tickfont: { size: PLOT_FONT_SIZES.colorbar_tick, ...tickfont, color: c.textColor },
  };
  if (cb.title != null) {
    if (typeof cb.title === 'string') {
      next.title = { text: cb.title, font: { color: c.textColor } };
    } else {
      const t = cb.title as Record<string, unknown>;
      const tf = (t.font || {}) as Record<string, unknown>;
      next.title = { ...t, font: { ...tf, color: c.textColor } };
    }
  }
  return { ...holder, colorbar: next };
}

/** Post-pass over a Plotly figure's `layout` dict — retints every axis,
 *  scene subaxis, legend, annotation, coloraxis colorbar, and the global
 *  font so theme switching is reliable regardless of Plotly's template /
 *  layout merge order. Idempotent + safe to call on already-themed layouts. */
export function applyLayoutTheme(
  layout: Record<string, unknown> | undefined,
  isDark: boolean,
  theme: MantineTheme,
): Record<string, unknown> {
  const c = plotlyThemeColors(isDark, theme);
  const out: Record<string, unknown> = { ...(layout || {}) };

  for (const key of Object.keys(out)) {
    if (
      key.startsWith('xaxis') ||
      key.startsWith('yaxis') ||
      key.startsWith('zaxis')
    ) {
      out[key] = withReadableTitle(retintAxis(out[key], c));
    } else if (key === 'scene' || key.startsWith('scene')) {
      const scene = { ...((out[key] || {}) as Record<string, unknown>) };
      for (const sk of ['xaxis', 'yaxis', 'zaxis']) {
        if (scene[sk] != null) scene[sk] = retintAxis(scene[sk], c);
      }
      scene.bgcolor = c.bgColor;
      out[key] = scene;
    } else if (key === 'coloraxis' && typeof out[key] === 'object' && out[key] != null) {
      const axis = retintColorbar(out[key] as Record<string, unknown>, c);
      out[key] = axis.colorbar ? { ...axis, colorbar: withReadableTitle(axis.colorbar) } : axis;
    } else if (key === 'annotations' && Array.isArray(out[key])) {
      out[key] = (out[key] as Array<Record<string, unknown>>).map((a) => {
        const font = (a.font || {}) as Record<string, unknown>;
        // Only retint annotations that didn't pick an explicit colour — leave
        // colour-coded ones (tier badges, signed-effect labels) untouched.
        if (font.color != null) return a;
        return { ...a, font: { size: PLOT_FONT_SIZES.annotation, ...font, color: c.textColor } };
      });
    } else if (key === 'legend' && typeof out[key] === 'object' && out[key] != null) {
      const legend = out[key] as Record<string, unknown>;
      const font = (legend.font || {}) as Record<string, unknown>;
      const titleObj = (legend.title || {}) as Record<string, unknown>;
      const titleFont = (titleObj.font || {}) as Record<string, unknown>;
      out[key] = {
        ...legend,
        font: { size: PLOT_FONT_SIZES.legend, ...font, color: c.textColor },
        bgcolor: c.bgColor,
        title:
          legend.title != null
            ? { ...titleObj, font: { ...titleFont, color: c.textColor } }
            : legend.title,
      };
    } else if (key === 'title' && typeof out[key] === 'object' && out[key] != null) {
      const t = out[key] as Record<string, unknown>;
      const tf = (t.font || {}) as Record<string, unknown>;
      out[key] = { ...t, font: { size: PLOT_FONT_SIZES.title, ...tf, color: c.textColor } };
    }
  }

  // Theme-level overrides win — put them AFTER the per-key pass so explicit
  // theme values aren't clobbered by server-baked defaults from the input.
  // The active chrome style's patch goes last of all.
  return applyChromePlotly({
    ...out,
    template: isDark ? 'plotly_dark' : 'plotly_white',
    plot_bgcolor: c.bgColor,
    paper_bgcolor: c.bgColor,
    font: {
      family: PLOT_FONT_FAMILY,
      size: PLOT_FONT_SIZES.base,
      ...((out.font || {}) as Record<string, unknown>),
      color: c.textColor,
    },
    // A figure's own hover label keeps what it set; the rest is the palette's.
    hoverlabel: {
      bgcolor: c.hoverBg,
      bordercolor: c.hoverBorder,
      ...((out.hoverlabel || {}) as Record<string, unknown>),
      font: {
        size: PLOT_FONT_SIZES.hover,
        color: c.hoverText,
        ...(((out.hoverlabel || {}) as Record<string, unknown>).font as Record<string, unknown> | undefined),
      },
    },
    // Plotly only reaches for the colorway on traces that named no colour of
    // their own, so a figure that colours its traces explicitly is untouched.
    // A brand wins; otherwise the figure's own colorway, then the shared palette.
    colorway: brandColorway(theme, isDark) ?? out.colorway ?? c.colorway,
  }, isDark ? 'dark' : 'light');
}

/** Trace-level retint — covers per-trace `colorbar` (heatmap, contour),
 *  `marker.colorbar` (scatter colour scales), and `textfont` (text-mode
 *  scatter labels). Used for server-built figures whose data array bakes
 *  in light-mode text colours that Plotly's template won't override. */
export function applyDataTheme(
  data: unknown[] | undefined,
  isDark: boolean,
  theme: MantineTheme,
): unknown[] {
  const c = plotlyThemeColors(isDark, theme);
  return (data || []).map((trace) => {
    if (!trace || typeof trace !== 'object') return trace;
    const t = { ...(trace as Record<string, unknown>) };
    if (t.colorbar != null) {
      const retinted = retintColorbar({ colorbar: t.colorbar }, c) as {
        colorbar: Record<string, unknown>;
      };
      t.colorbar = withReadableTitle(retinted.colorbar);
    }
    if (t.marker != null && typeof t.marker === 'object') {
      const marker = { ...(t.marker as Record<string, unknown>) };
      if (marker.colorbar != null) {
        const retinted = retintColorbar({ colorbar: marker.colorbar }, c) as {
          colorbar: Record<string, unknown>;
        };
        marker.colorbar = withReadableTitle(retinted.colorbar);
      }
      t.marker = marker;
    }
    if (t.textfont != null && typeof t.textfont === 'object') {
      const tf = t.textfont as Record<string, unknown>;
      // Only retint when the trace didn't pick a colour itself — preserves
      // tier-coloured labels (volcano UP/DN, manhattan HIT/MISS).
      if (tf.color == null) t.textfont = { ...tf, color: c.textColor };
    }
    return t;
  });
}

/** Backwards-compat alias — older renderers import `applyAxisThemeOverrides`. */
export const applyAxisThemeOverrides = applyLayoutTheme;
