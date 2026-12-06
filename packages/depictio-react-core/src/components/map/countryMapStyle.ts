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
    "projection": {"type": "equal earth"},
    "lataxis": {"range": [-57, 84]},
    "lonaxis": {"range": [-170, 190]}
  },
  "europe": {
    "projection": {"type": "conic conformal", "rotation": {"lon": 11}, "parallels": [43, 62]},
    "lonaxis": {"range": [-30, 52]},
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

/** The `layout.geo` of a country map framing `scope` (`world` when unknown). */
export function countryGeoLayout(scope: string | undefined, scheme: ColorScheme): Record<string, unknown> {
  const key = scope && GEO_FRAMES[scope] ? scope : 'world';
  const frame = GEO_FRAMES[key];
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
