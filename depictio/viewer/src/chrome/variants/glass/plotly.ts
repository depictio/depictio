import { PLOT_FONT_FAMILY, PLOT_FONT_SIZES, categoricalPalette, plotChrome } from 'depictio-react-core';
import type { ChromePlotlyLayout } from 'depictio-react-core';

/** Plotly cannot read CSS variables: resolve Mantine's to concrete colours. */
function cssVar(name: string): string {
  if (typeof document === 'undefined') return '';
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}
const pick = (name: string) => cssVar(`--mantine-color-${name}`);

/** `#rrggbb` (Mantine's palette format) at an alpha, as Plotly's rgba(). */
function alpha(color: string, a: number): string {
  const m = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(color);
  if (!m) return color;
  const [r, g, b] = [m[1], m[2], m[3]].map((h) => parseInt(h, 16));
  return `rgba(${r}, ${g}, ${b}, ${a})`;
}

/**
 * Glass: charts that sit in the tile rather than on a card of their own.
 *
 * - One family, the app's Inter, in three steps: titles in the text colour,
 *   axis titles dimmed, tick labels faint. Sizes stay the figure's own; the
 *   shared plot sizes (`PLOT_FONT_SIZES`) only fill what it leaves unset, in
 *   `glassPlotlyDefaults`.
 * - Transparent paper and plot: the tile's paper surface shows through.
 * - A whisper of horizontal grid only; zero lines as light as a rule, no
 *   axis lines boxing the plot, no ticks.
 * - The hover label is a small card of the tile's surface with a hairline rim.
 * - Legends lose their box and keep small, even swatches.
 *
 * What a figure may set for itself (margins, legend placement, colorway) is
 * in `glassPlotlyDefaults`, merged under the figure's layout.
 */
export const glassPlotly: ChromePlotlyLayout = (scheme) => {
  const dark = scheme === 'dark';
  const chrome = plotChrome(scheme);
  // The shared plot stack already leads with the bundled 'Inter Variable'.
  const sans = PLOT_FONT_FAMILY;
  const ink = chrome.text;
  const dimmed = dark ? pick('dark-1') : pick('gray-7');
  const faint = chrome.muted;
  const line = dark ? pick('dark-0') : pick('gray-9');
  const surface = chrome.hover_bg;
  const axisPatch = {
    showline: false,
    zerolinecolor: alpha(line, dark ? 0.2 : 0.16),
    zerolinewidth: 1,
    gridcolor: alpha(line, dark ? 0.08 : 0.07),
    gridwidth: 1,
    ticks: '',
    tickfont: { family: sans, color: faint },
    title: { font: { family: sans, color: dimmed }, standoff: 8 },
    automargin: true,
  };
  return {
    font: { family: sans, color: ink },
    title: { font: { family: sans, color: ink }, x: 0, xanchor: 'left', xref: 'paper' },
    paper_bgcolor: 'rgba(0, 0, 0, 0)',
    plot_bgcolor: 'rgba(0, 0, 0, 0)',
    xaxis: { ...axisPatch, showgrid: false },
    yaxis: { ...axisPatch, showgrid: true },
    hoverlabel: {
      bgcolor: surface,
      bordercolor: alpha(line, dark ? 0.18 : 0.12),
      font: { family: sans, color: chrome.hover_text },
      align: 'left',
    },
    legend: {
      bgcolor: 'rgba(0, 0, 0, 0)',
      borderwidth: 0,
      font: { family: sans, color: dimmed },
      title: { font: { family: sans, color: ink } },
      itemsizing: 'constant',
      itemwidth: 30,
    },
    coloraxis: {
      colorbar: { outlinewidth: 0, thickness: 12, ticks: '', tickfont: { family: sans, color: faint } },
    },
    modebar: { bgcolor: 'rgba(0, 0, 0, 0)', color: faint, activecolor: ink },
    bargap: 0.3,
  };
};

/** The keys that place a legend. A figure that sets any of them has placed
 *  its own (an advanced figure's Legend control, a server layout), and a
 *  default filling in the others would only move it somewhere half-chosen. */
const LEGEND_PLACEMENT = ['orientation', 'x', 'y', 'xanchor', 'yanchor', 'xref', 'yref'];

/**
 * Glass defaults: merged under the figure's layout, so every value here
 * only fills what the figure leaves unset.
 *
 * - Tight margins: the axes' automargin makes room for their labels, so the
 *   plot starts on the tile's inner edge, under the header.
 * - The legend, when the figure has not placed it, runs in one row at the
 *   top left of the figure, level with the tile title's edge; Plotly keeps
 *   the plot clear of it. It needs the figure's layout to know that, so it
 *   is only set when the caller passes the layout.
 * - The colorway, from depictio's shared categorical palette for the scheme
 *   (a brand colorway, applied after, wins): a figure's own colorway and any
 *   trace's own colour win over it.
 */
/** Whether a figure draws a title of its own (mirrored by ``theme.py`` ``has_title``). */
export const hasTitle = (layout?: Record<string, unknown>): boolean => {
  const title = layout?.title as unknown;
  const text =
    title && typeof title === 'object' ? (title as Record<string, unknown>).text : title;
  return typeof text === 'string' && text.trim() !== '';
};

export const glassPlotlyDefaults = (
  scheme: 'light' | 'dark',
  layout?: Record<string, unknown>,
): Record<string, unknown> => {
  const colorway = [...categoricalPalette(null, scheme)];
  const own = (layout?.legend ?? {}) as Record<string, unknown>;
  const placeLegend = layout !== undefined && !LEGEND_PLACEMENT.some((k) => own[k] !== undefined);
  // A titled figure keeps its title at the top left (the theme puts it there),
  // so the legend row goes to the bottom left instead of printing over it.
  const top = !hasTitle(layout);
  const sizes = PLOT_FONT_SIZES;
  const axis = { tickfont: { size: sizes.tick }, title: { font: { size: sizes.axis_title } } };
  return {
    margin: { l: 4, r: 8, t: 8, b: 4, pad: 0 },
    // Text sizes a figure left unset: one shared scale for every chart.
    font: { size: sizes.base },
    title: { font: { size: sizes.title } },
    xaxis: axis,
    yaxis: axis,
    hoverlabel: { font: { size: sizes.hover } },
    coloraxis: { colorbar: { tickfont: { size: sizes.colorbar_tick } } },
    ...(colorway.length ? { colorway } : {}),
    legend: {
      font: { size: sizes.legend },
      ...(placeLegend
        ? {
            orientation: 'h',
            x: 0,
            xanchor: 'left',
            xref: 'container',
            y: top ? 1 : 0,
            yanchor: top ? 'top' : 'bottom',
            yref: 'container',
          }
        : {}),
    },
  };
};
