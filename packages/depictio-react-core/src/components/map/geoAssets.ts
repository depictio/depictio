/**
 * Country outlines for a country-level map (`map_type: choropleth_country`).
 *
 * Unlike the tile maps, a `choropleth` trace draws on a plotly `geo` subplot,
 * and plotly.js fetches that subplot's topojson from `https://cdn.plot.ly/`
 * when it first needs it. The viewer's CSP does not allow that host, and a
 * static (offline) bundle has no network at all, so the outline ships with the
 * app instead: the file plotly.js would have fetched is loaded lazily, in a
 * chunk of its own in the viewer (`plotly-geo-world`, vite.config.ts) and
 * inlined in the single-file static runtime, and handed over through the
 * `PlotlyGeoAssets` registry plotly.js reads before it goes to the network.
 *
 * Only the 1:50m world file is bundled: every country map draws on it, the
 * server frames a region with a projection and a lon/lat window rather than
 * Plotly's per-continent files (`render.py`, `_GEO_FRAMES`), and sets
 * `geo.resolution: 50` (Malta, Luxembourg, Singapore have a shape at 50m, not
 * at 110m). A figure that asks for another scope or resolution (through
 * `dict_kwargs`) keeps plotly.js's own fetch.
 */

type TopoLoader = () => Promise<{ default: unknown }>;

const LOADERS: Record<string, TopoLoader> = {
  world_50m: () => import('plotly.js/dist/topojson/world_50m.json'),
};

interface GeoAssets {
  topojson?: Record<string, unknown>;
}

/** The topojson name plotly.js derives for a geo layout: `<scope>_<resolution>m`. */
export function topojsonNameFor(layout: Record<string, unknown> | undefined): string | null {
  const geo = layout?.geo as { scope?: unknown; resolution?: unknown } | undefined;
  if (!geo) return null;
  const scope = typeof geo.scope === 'string' && geo.scope ? geo.scope : 'world';
  const resolution = typeof geo.resolution === 'number' ? geo.resolution : 110;
  return `${scope.replace(/ /g, '-')}_${resolution}m`;
}

/** Whether a figure draws on a geo subplot (a `choropleth` / `scattergeo` trace). */
export function hasGeoSubplot(figure: { data?: unknown[] } | null | undefined): boolean {
  return ((figure?.data as Array<{ type?: unknown }> | undefined) ?? []).some((t) => {
    const type = String(t?.type ?? '');
    return type === 'choropleth' || type === 'scattergeo';
  });
}

/**
 * Put the outline a geo figure needs where plotly.js will find it. Resolves
 * (never rejects) once it is in place; a figure without a geo trace, or one
 * asking for a file that is not bundled, is left to plotly.js.
 */
export async function ensureGeoTopojson(figure: {
  data?: unknown[];
  layout?: Record<string, unknown>;
}): Promise<void> {
  if (!hasGeoSubplot(figure)) return;
  const name = topojsonNameFor(figure.layout);
  const load = name ? LOADERS[name] : undefined;
  if (!name || !load || typeof window === 'undefined') return;
  const w = window as unknown as { PlotlyGeoAssets?: GeoAssets };
  const assets = (w.PlotlyGeoAssets ??= {});
  const topojson = (assets.topojson ??= {});
  if (topojson[name] !== undefined) return;
  try {
    // A build that stubs the file out (the catalog preview) hands back
    // nothing: plotly.js then fetches it, as it would have.
    const outline = (await load()).default;
    if (outline != null) topojson[name] = outline;
  } catch {
    // Left empty: plotly.js falls back to fetching it, as it would have.
  }
}
