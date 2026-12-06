/**
 * What a country map (`map_type: choropleth_country`) could not draw, read off
 * its `render_map` response metadata. Kept free of React so it can be tested.
 */

/** A list of location values and how many there are in all (the list is capped). */
export interface LocationList {
  values: string[];
  total: number;
}

export interface LeftOff {
  /** Values that matched no country (a typo, or the wrong location mode). */
  unmatched: LocationList | null;
  /** Values that matched a country too small to have a shape on the world
   *  outline (Singapore, Malta...): Plotly drops those without a word. */
  undrawn: LocationList | null;
}

function parseLocationList(values: unknown, total: unknown): LocationList | null {
  if (!Array.isArray(values)) return null;
  const list = values.map(String);
  const count = typeof total === 'number' ? total : list.length;
  return count > 0 ? { values: list, total: count } : null;
}

/** `metadata.unmatched_*` / `undrawn_*` of a map response, null when the map
 *  left nothing off (every map type but a country map). */
export function parseLeftOff(metadata: unknown): LeftOff | null {
  if (!metadata || typeof metadata !== 'object') return null;
  const raw = metadata as Record<string, unknown>;
  const unmatched = parseLocationList(raw.unmatched_locations, raw.unmatched_total);
  const undrawn = parseLocationList(raw.undrawn_locations, raw.undrawn_total);
  return unmatched || undrawn ? { unmatched, undrawn } : null;
}

/** How many location values the map left off, both kinds together. */
export function leftOffTotal(left: LeftOff): number {
  return (left.unmatched?.total ?? 0) + (left.undrawn?.total ?? 0);
}
