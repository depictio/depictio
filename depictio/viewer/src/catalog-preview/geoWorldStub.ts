/**
 * Stand-in for plotly.js's 1:50m world topojson in the catalog preview build.
 *
 * `vite.catalog-preview.config.ts` aliases the file here, so the single-file
 * preview does not inline the outline. `ensureGeoTopojson` (react-core,
 * `components/map/geoAssets.ts`) then registers nothing and plotly.js fetches
 * the outline itself, as it does for any file the app does not bundle.
 */
const worldOutline: unknown = undefined;

export default worldOutline;
