/**
 * How a country map (`map_type: choropleth_country`) frames and styles its geo
 * subplot, for the figures drawn in the browser (the builder's live preview).
 *
 * The figure a dashboard tile shows is built by the server
 * (`depictio/api/v1/services/map/render.py`, `_render_country_map`); this is
 * the same framing and chrome so the preview looks like what will be saved.
 * `GEO_FRAMES` is the server's `_GEO_FRAMES`, value for value:
 * `test_geo_frames_match_the_viewer` reads the block between the markers.
 */
import {
  divergingPalette,
  plotChrome,
  semanticColor,
  sequentialPalette,
  toColorscale,
} from '../../palettes';
import type { ColorScheme } from '../../palettes';

/** Natural Earth 1:50m, as the server draws (`countries.GEO_RESOLUTION`). */
export const GEO_RESOLUTION = 50;

type GeoFrame = {
  projection: Record<string, unknown>;
  lonaxis: { range: [number, number] };
  lataxis: { range: [number, number] };
};

// <geo-frames>
export const GEO_FRAMES: Record<string, GeoFrame> = {
  "world": {
    "projection": {"type": "robinson"},
    "lataxis": {"range": [-57, 84]},
    "lonaxis": {"range": [-170, 190]}
  },
  "europe": {
    "projection": {"type": "conic conformal", "rotation": {"lon": 11}, "parallels": [43, 62]},
    "lonaxis": {"range": [-25, 45]},
    "lataxis": {"range": [33.5, 71.5]}
  },
  "africa": {
    "projection": {"type": "mercator"},
    "lonaxis": {"range": [-20, 54]},
    "lataxis": {"range": [-36, 38]}
  },
  "asia": {
    "projection": {"type": "mercator"},
    "lonaxis": {"range": [26, 150]},
    "lataxis": {"range": [-11, 56]}
  },
  "north america": {
    "projection": {"type": "conic conformal", "rotation": {"lon": -100}, "parallels": [29.5, 45.5]},
    "lonaxis": {"range": [-168, -52]},
    "lataxis": {"range": [7, 74]}
  },
  "south america": {
    "projection": {"type": "mercator"},
    "lonaxis": {"range": [-88, -33]},
    "lataxis": {"range": [-56, 13]}
  }
};
// </geo-frames>

/** `#RRGGBB` `a` moved `t` of the way to `b`. */
function mix(a: string, b: string, t: number): string {
  const ch = (hex: string, i: number) => parseInt(hex.slice(i, i + 2), 16);
  const out = [1, 3, 5].map((i) => Math.round(ch(a, i) + (ch(b, i) - ch(a, i)) * t));
  return `#${out.map((v) => v.toString(16).padStart(2, '0').toUpperCase()).join('')}`;
}

/** The fill of land the data never mentions (server: `no_data`). */
export function noDataColor(scheme: ColorScheme): string {
  return mix(semanticColor('na', scheme), plotChrome(scheme).surface, scheme === 'dark' ? 0.1 : 0.45);
}

/** The projections `geo_projection` may name besides `auto` (server: `_PROJECTIONS`). */
export const GEO_PROJECTIONS = ['robinson', 'natural earth', 'equal earth', 'mercator'] as const;

/** Mercator's latitude window (server: `_MERCATOR_LAT`). */
const MERCATOR_LAT: [number, number] = [-55, 75];

/**
 * The frame of `scope` drawn in `projection` (server: `_geo_frame`). `auto`
 * keeps the scope's own projection; a named one replaces it, turned to the
 * window's middle on a region, and Mercator clamps the latitudes.
 */
export function geoFrame(scope: string | undefined, projection?: string | null): GeoFrame {
  const frame = GEO_FRAMES[scope && GEO_FRAMES[scope] ? scope : 'world'];
  if (!projection || !(GEO_PROJECTIONS as readonly string[]).includes(projection)) return frame;
  const [lonLo, lonHi] = frame.lonaxis.range;
  let [latLo, latHi] = frame.lataxis.range;
  const proj: Record<string, unknown> = { type: projection };
  if (scope && scope !== 'world' && GEO_FRAMES[scope]) {
    proj.rotation = { lon: Math.round((lonLo + lonHi) / 2) };
  }
  if (projection === 'mercator') {
    latLo = Math.max(latLo, MERCATOR_LAT[0]);
    latHi = Math.min(latHi, MERCATOR_LAT[1]);
  }
  return { projection: proj, lonaxis: { range: [lonLo, lonHi] }, lataxis: { range: [latLo, latHi] } };
}

/** The `layout.geo` of a country map framing `scope` (`world` when unknown). */
export function countryGeoLayout(
  scope: string | undefined,
  scheme: ColorScheme,
  projection?: string | null,
): Record<string, unknown> {
  const key = scope && GEO_FRAMES[scope] ? scope : 'world';
  const frame = geoFrame(key, projection);
  const chrome = plotChrome(scheme);
  return {
    resolution: GEO_RESOLUTION,
    fitbounds: false,
    projection: frame.projection,
    lataxis: { ...frame.lataxis, showgrid: false },
    lonaxis: { ...frame.lonaxis, showgrid: false },
    bgcolor: 'rgba(0,0,0,0)',
    showframe: key !== 'world',
    framecolor: chrome.axis_line,
    framewidth: 1,
    showcoastlines: false,
    showocean: false,
    showlakes: false,
    showrivers: false,
    showsubunits: false,
    showland: true,
    landcolor: noDataColor(scheme),
    showcountries: true,
    countrycolor: chrome.surface,
    countrywidth: 0.5,
  };
}

/** The colour scale for `name` (server: `_country_colorscale`, palette ramps
 *  only; a Plotly scale name goes to Plotly as written). */
export function countryColorscale(
  name: string | undefined | null,
  scheme: ColorScheme,
): string | [number, string][] {
  if (!name || name === 'theme_sequential') {
    const ramp = sequentialPalette(null, scheme);
    const skip = scheme === 'dark' ? 2 : 1;
    return toColorscale(ramp.length > skip + 1 ? ramp.slice(skip) : ramp);
  }
  if (name === 'theme_diverging') return toColorscale(divergingPalette(null, scheme));
  return name;
}

function niceStep(span: number, target: number): number {
  const raw = span / Math.max(target, 1);
  const mag = 10 ** Math.floor(Math.log10(raw));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * mag >= raw) return m * mag;
  return 10 * mag;
}

/**
 * Ticks for the horizontal colour bar (server: `_value_ticks`): both ends, then
 * rounded steps between them that give way where they would crowd an end.
 * Returns the tick values and the d3 formats for ticks and tooltip to use when
 * the author set none.
 */
export function valueTicks(
  lo: number,
  hi: number,
  integer: boolean,
): { tickvals: number[]; tickFormat: string; hoverFormat: string } {
  if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi <= lo) {
    const v = Number.isFinite(lo) ? lo : 0;
    return {
      tickvals: [v],
      tickFormat: integer || Math.abs(v) >= 100 ? ',.0f' : ',.2~f',
      hoverFormat: ',.3~f',
    };
  }
  const span = hi - lo;
  let step = niceStep(span, 5);
  if (integer) step = Math.max(step, 1);
  const first = Math.ceil(lo / step) * step;
  const inner: number[] = [];
  for (let k = 0; first + k * step < hi && k < 50; k += 1) {
    const v = Number((first + k * step).toPrecision(12));
    if (v - lo > 0.15 * span && hi - v > 0.15 * span) inner.push(v);
  }
  let decimals = integer ? 0 : Math.max(0, -Math.floor(Math.log10(step)));
  if (!integer && Number((step / 10 ** Math.floor(Math.log10(step))).toFixed(6)) === 2.5) {
    decimals += 1;
  }
  return {
    tickvals: [lo, ...inner, hi],
    tickFormat: `,.${decimals}f`,
    hoverFormat: `,.${decimals + 1}~f`,
  };
}

/**
 * Legend order of a qualitative map's categories (server: `category_order`):
 * by how many countries each covers, largest first; ties alphabetically;
 * "Other" last.
 */
export function categoriesByCount(counts: Map<string, number>): string[] {
  return [...counts.keys()].sort((a, b) => {
    if ((a === 'Other') !== (b === 'Other')) return a === 'Other' ? 1 : -1;
    const d = (counts.get(b) ?? 0) - (counts.get(a) ?? 0);
    if (d) return d;
    const fa = a.toLocaleLowerCase();
    const fb = b.toLocaleLowerCase();
    if (fa !== fb) return fa < fb ? -1 : 1;
    return a < b ? -1 : a > b ? 1 : 0;
  });
}

/** A category chip's text: "Life sciences · 18". */
export function categoryChip(name: string, count: number): string {
  return `${name} · ${count}`;
}

/** The legend-only trace whose chip explains the grey (server: "No data"). */
export function noDataLegendTrace(scheme: ColorScheme): Record<string, unknown> {
  return {
    type: 'scattergeo',
    lat: [null],
    lon: [null],
    mode: 'markers',
    marker: { symbol: 'square', size: 11, color: noDataColor(scheme), line: { width: 0 } },
    name: 'No data',
    showlegend: true,
    hoverinfo: 'skip',
    legendrank: 100000,
  };
}

/** Where the bar sits and how long it is, as a share of the figure's width. */
const BAR_X = 0.4;
const BAR_LEN = 0.7;

/** The horizontal colour bar under a quantitative map, and the legend holding
 *  the "No data" chip to its right (server: `coloraxis_colorbar` + `legend`). */
export function countryScaleLegend(
  scheme: ColorScheme,
  title: string,
  ticks: number[],
  tickFormat: string,
): { colorbar: Record<string, unknown>; legend: Record<string, unknown> } {
  const chrome = plotChrome(scheme);
  const font = { size: 11, color: chrome.text };
  return {
    colorbar: {
      orientation: 'h',
      title: { text: title, side: 'top', font: { ...font, color: chrome.muted } },
      thickness: 10,
      len: BAR_LEN,
      lenmode: 'fraction',
      x: BAR_X,
      xanchor: 'center',
      y: -0.01,
      yanchor: 'top',
      ypad: 4,
      outlinewidth: 0,
      ticks: 'outside',
      ticklen: 3,
      tickcolor: chrome.axis_line,
      tickfont: { size: 10, color: chrome.muted },
      ...(ticks.length ? { tickmode: 'array', tickvals: ticks } : {}),
      ...(tickFormat ? { tickformat: tickFormat } : {}),
    },
    legend: {
      orientation: 'h',
      x: BAR_X + BAR_LEN / 2 + 0.03,
      xanchor: 'left',
      y: -0.01,
      yanchor: 'top',
      // An empty title the bar's title's height: the chip sits level with the
      // bar, not with its title.
      title: { text: ' ', side: 'top left', font },
      font: { ...font, color: chrome.muted },
      bgcolor: 'rgba(0,0,0,0)',
      borderwidth: 0,
      itemclick: false,
      itemdoubleclick: false,
    },
  };
}

/** The chip row under a qualitative map (server: `legend`). */
export function countryCategoryLegend(scheme: ColorScheme, title: string): Record<string, unknown> {
  const chrome = plotChrome(scheme);
  const font = { size: 11, color: chrome.text };
  return {
    orientation: 'h',
    x: 0.5,
    xanchor: 'center',
    y: -0.01,
    yanchor: 'top',
    title: { text: title, side: 'top center', font: { ...font, color: chrome.muted } },
    font,
    bgcolor: 'rgba(0,0,0,0)',
    borderwidth: 0,
    traceorder: 'normal',
    itemsizing: 'constant',
  };
}
