/**
 * Standalone single-file build for `depictio catalog preview`.
 *
 * Produces ONE self-contained HTML (JS + CSS inlined) that renders the viewer's
 * real `ComponentRenderer` from an embedded payload — no API, fully offline. The
 * shared `apiShimPlugin` (packages/depictio-react-core/viteApiShim.ts) redirects
 * every `depictio-react-core` import of the real `api.ts` to
 * `src/offline/mockApi.ts` (which itself imports the real api), so the
 * renderers read embedded payloads instead of fetching. Tool Studio uses the
 * same plugin with a shim that computes payloads instead of looking them up.
 */
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { viteSingleFile } from 'vite-plugin-singlefile';
import fs from 'node:fs';
import path from 'path';
import { apiShimPlugin } from '../../packages/depictio-react-core/viteApiShim';

const SHIM = path.resolve(__dirname, 'src/offline/mockApi.ts');

/** The page is one file, so its tab icon cannot be a sibling `favicon.svg`:
 *  inline the viewer's own (public/favicon.svg) as a data URI. */
function inlineFavicon(): Plugin {
  return {
    name: 'catalog-preview-favicon',
    // After Vite has rewritten the public path (`/favicon.svg` -> `./favicon.svg`).
    transformIndexHtml: {
      order: 'post',
      handler(html) {
        const svg = fs.readFileSync(path.resolve(__dirname, 'public/favicon.svg'));
        return html.replace(
          /href="(?:\.?\/)?favicon\.svg"/,
          `href="data:image/svg+xml;base64,${svg.toString('base64')}"`,
        );
      },
    },
  };
}

export default defineConfig({
  base: './',
  plugins: [react(), apiShimPlugin(SHIM), inlineFavicon(), viteSingleFile()],
  build: {
    outDir: 'dist-catalog-preview',
    emptyOutDir: true,
    sourcemap: false,
    assetsInlineLimit: 100_000_000,
    cssCodeSplit: false,
    rollupOptions: {
      input: path.resolve(__dirname, 'catalog-preview.html'),
    },
  },
  resolve: {
    alias: [
      {
        find: 'depictio-components',
        replacement: path.resolve(__dirname, '../../packages/depictio-components/src/lib'),
      },
      {
        find: 'depictio-react-core',
        replacement: path.resolve(__dirname, '../../packages/depictio-react-core/src'),
      },
      { find: /^plotly\.js$/, replacement: 'plotly.js/dist/plotly' },
      // The single-file build inlines every dynamic import, so the real
      // 3Dmol.js would ride along in every catalog page. The stub throws a
      // friendly "3D preview unavailable in the catalog" the molecule_3d
      // renderer shows as its empty state.
      { find: /^3dmol$/, replacement: path.resolve(__dirname, 'src/catalog-preview/threeDmolStub.ts') },
      // The world outline a country map draws on (plotly.js's 1:50m topojson,
      // 0.2 MB gzip) ships with the viewer and the offline bundle, where
      // plotly.js cannot fetch it. The catalog preview is a page on the web and
      // no catalog template draws a country map: the stub leaves the outline to
      // plotly.js's own fetch rather than inline it in every catalog page.
      {
        find: /^plotly\.js\/dist\/topojson\/world_50m\.json$/,
        replacement: path.resolve(__dirname, 'src/catalog-preview/geoWorldStub.ts'),
      },
    ],
    dedupe: [
      'react',
      'react-dom',
      '@mantine/core',
      '@mantine/hooks',
      '@mantine/dates',
      '@iconify/react',
      'dayjs',
      'plotly.js',
      'react-plotly.js',
      'ag-grid-community',
      'ag-grid-react',
      'react-grid-layout',
      'cytoscape',
    ],
  },
});
