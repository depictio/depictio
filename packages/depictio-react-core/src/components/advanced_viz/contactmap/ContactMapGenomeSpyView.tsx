/**
 * The `contact_map` kind's GenomeSpy renderer: a triangle map on GenomeSpy's
 * `raster` mark, with 1D tracks (genes, bars, intervals) on the same x axis and,
 * optionally, a second matrix mirrored under it.
 *
 * Mounted only for `renderer: genomespy`, so a tile on the Plotly renderer never
 * downloads GenomeSpy nor holds a WebGL slot. Two data paths share one layout:
 *
 *  - `source: table`: cooler triplets in Delta, read through the same window
 *    job as the Plotly renderer and turned into raster tiles in the browser
 *    (`hicRasterTiles.ts`). Zooming past a factor of two asks for the window at
 *    the resolution it deserves.
 *  - `source: hic`: a `.hic` file the browser range-reads itself through
 *    GenomeSpy's lazy `hic` source, on the presigned URL the indexed-file
 *    manifest hands out. Live server only: the static bundle has no manifest.
 *
 * The axis brush publishes the same `genome_selection` pair a `genome_view`
 * does; a region another tile sends moves this one.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ActionIcon, Badge, Group, Loader, Text, TextInput, Tooltip, useMantineColorScheme, useMantineTheme } from '@mantine/core';
import { Icon } from '@iconify/react';
import type { RootSpec } from '@genome-spy/core/spec/root.js';

import {
  authFetch,
  ContactMapResult,
  dispatchContactMap,
  fetchAdvancedVizData,
  HttpStatusError,
  InteractiveFilter,
  pollContactMap,
  StoredMetadata,
} from '../../../api';
import { resolveCategoricalPalette } from '../../../colors';
import { useViewWindow } from '../../../highlight/viewWindow';
import { genomeRegionFilters } from '../../../selection';
import { useWebglSlot } from '../../../webglBudget';
import AdvancedVizFrame from '../AdvancedVizFrame';
import { VizControlGroup, VizInlineField, VizSelect, VizSwitch } from '../controls/VizControls';
import AddTrackControl from './AddTrackControl';
import { chooseResolution, DEFAULT_BINS_PER_PIXEL, DEFAULT_PIXELS, formatResolution, shouldRefetchWindow } from '../contactMapBinning';
import { useFollowedRegion } from '../genomicAxis';
import { loadGeneAnnotation } from '../genomespy/geneAnnotations';
import {
  BUILTIN_ASSEMBLIES,
  regionFromInterval,
} from '../genomespy/genomeSpySpec';
import type { Contig, GeneRow, GenomeSpyThemeColors } from '../genomespy/genomeSpySpec';
import { fetchIndexedFileManifest } from '../genomespy/fileSpec';
import type { IndexedFileManifest } from '../genomespy/fileSpec';
import { filtersForGenomeViewFetch } from '../genomespy/genomeViewData';
import InteractionModeSwitch from '../genomespy/InteractionModeSwitch';
import type { InteractionMode } from '../genomespy/interactionMode';
import {
  isGenomeSpyLive,
  loadAssemblyContigs,
  onScaleDomainChange,
  readViewDomain,
  setGenomeSpyRows,
  setSpecParam,
  useGenomeSpy,
  zoomToRegion,
} from '../genomespy/useGenomeSpy';
import { formatLocus } from '../genomespy/locusParse';
import { windowRows } from '../genomespy/overlayRows';
import { useViewWindowPublish } from '../genomespy/useViewWindowPublish';
import { approxSameWindow, CODE_ZOOM_QUIET_MS, windowFromDomain } from '../genomespy/viewWindowPublish';
import { plotlyThemeColors } from '../plotlyTheme';
import { usePersistedVizControl } from '../usePersistedVizControl';
import type { ContactMapConfig, ContactMapTrackConfig } from './contactMapConfig';
import {
  chromsOf,
  columnsToCells,
  columnsToTrackRows,
  contigsFromCells,
  resolutionsOf,
} from './hicData';
import type { Columns } from './hicData';
import { contigOrigins, maxSeparationBp, REFUSAL_MESSAGE, robustColourDomain, sharedColourDomain, windowToRasterTile } from './hicRasterTiles';
import { atFinestDetail, jumpTarget, minSpanBp, scaledWindow } from './navigation';
import type { TileResult, WindowCells } from './hicRasterTiles';
import {
  buildHicGenomeSpySpec,
  datasetOfMatrix,
  datasetOfTrack,
  COLOUR_DOMAIN_PARAM,
  COLOUR_SCHEME_PARAM,
  DEFAULT_RASTER_SCHEME,
  fallbackColourDomain,
  HIC_NORMALIZATIONS,
  NORMALIZATION_PARAM,
} from './hicSpec';
import type { HicMatrix, HicRegion, HicTrack } from './hicSpec';

export interface ContactMapGenomeSpyViewProps {
  metadata: StoredMetadata & { viz_kind?: string; config?: ContactMapConfig };
  filters: InteractiveFilter[];
  refreshTick?: number;
  /** Takes the brushed region. Without it the tile draws no brush. */
  onFilterChange?: (filter: InteractiveFilter) => void;
  /** The table path cannot draw (no WebGL runtime, a failed chunk): the host
   *  falls back to the Plotly renderer. Never called for a `.hic` source,
   *  which Plotly cannot read. */
  onUnavailable?: (reason: string) => void;
}

interface Window {
  chrom: string;
  start: number;
  end: number;
}

interface Frame {
  cells: WindowCells;
  resolution: number | null;
}

interface LoadedFrames {
  frames: Frame[];
  chrom: string;
  window: Window | null;
  resolutions: number[];
  truncated: boolean;
}

/** The span the table's tiles cover on the chromosome, with a bin of margin:
 *  what a table opens on when nothing names a window (a table rarely holds the
 *  whole contig, and a contig-wide axis would shrink it to a dot). */
function tableExtent(
  results: readonly TileResult[],
  contigOrigin: number,
  contigSize: number,
  chrom: string,
): Window | null {
  let lo = Infinity;
  let hi = -Infinity;
  for (const r of results) {
    const d = r.tile?.dimensions.column;
    if (!d) continue;
    lo = Math.min(lo, d.origin - contigOrigin);
    hi = Math.max(hi, d.origin - contigOrigin + d.count * d.step);
  }
  if (!Number.isFinite(lo) || !(hi > lo)) return null;
  const pad = Math.max(1, (hi - lo) * 0.02);
  return { chrom, start: Math.max(0, Math.round(lo - pad)), end: Math.min(contigSize, Math.round(hi + pad)) };
}

/** A followed region narrower than this is widened around its centre: a gene
 *  window (a few kb) is one Hi-C bin, and a matrix of one cell says nothing. */
const MIN_REGION_SPAN_BP = 400_000;
/** First window of a `.hic` tile opened with no region: the lazy source refuses
 *  a window wider than its tile budget, and a whole chromosome is. */
const HIC_OPENING_SPAN_BP = 5_000_000;
const ZOOM_DEBOUNCE_MS = 300;
const POLL_MS = 700;
const POLL_TIMEOUT_MS = 60_000;
/** What an API without the window route answers: the only reason to read the whole frame. */
const WINDOW_ROUTE_MISSING = new Set([404, 405]);

const RASTER_SCHEMES = ['juiceboxred', 'higlassfall', 'viridis', 'plasma', 'inferno', 'magma', 'cividis'];

const EMPTY_ROWS: Record<string, unknown>[] = [];
const EMPTY_TRACKS: ContactMapTrackConfig[] = [];

const isBuiltin = (name: string | null | undefined): name is string =>
  Boolean(name) && BUILTIN_ASSEMBLIES.includes(name as string);

const bp = (v: number): string => Math.round(v).toLocaleString('en-US');

const ContactMapGenomeSpyView: React.FC<ContactMapGenomeSpyViewProps> = ({
  metadata,
  filters,
  refreshTick,
  onFilterChange,
  onUnavailable,
}) => {
  const { colorScheme } = useMantineColorScheme();
  const theme = useMantineTheme();
  const isDark = colorScheme === 'dark';
  const config = (metadata.config || {}) as ContactMapConfig;
  const index = String(metadata.index);
  const source = config.source === 'hic' ? 'hic' : 'table';

  const [logScale, setLogScale] = usePersistedVizControl<boolean>(metadata, 'log_scale', config.log_scale ?? true);
  const [scheme, setScheme] = usePersistedVizControl<string>(
    metadata,
    'raster_scheme',
    config.raster_scheme ?? DEFAULT_RASTER_SCHEME,
  );
  // `robust` ends the colour scale at the 99th percentile of the visible cells,
  // so one dark pixel (the diagonal) does not wash the rest out; `full` ends it
  // at the maximum. Two matrices always share the one scale.
  const [colourRange, setColourRange] = usePersistedVizControl<string>(
    metadata,
    'colour_range',
    config.colour_range ?? 'robust',
  );
  const [normalization, setNormalization] = usePersistedVizControl<string>(
    metadata,
    'normalization',
    config.normalization ?? 'NONE',
  );
  // The 1D tracks under the matrix: the authored ones plus what the reader adds
  // from the plot settings (saved with the component in edit mode, else kept
  // for the session).
  const [tracksList, setTracksList] = usePersistedVizControl<ContactMapTrackConfig[]>(
    metadata,
    'tracks',
    config.tracks ?? EMPTY_TRACKS,
  );
  const [interactionMode, setInteractionMode] = useState<InteractionMode>('pan');
  const [pinnedResolution, setPinnedResolution] = useState<number | null>(null);

  const glGranted = useWebglSlot(true);
  const backend = glGranted ? 'webgl' : 'canvas';

  // ---- Which matrices -------------------------------------------------------
  const samples: (string | null)[] = useMemo(() => {
    const pair = config.compare?.samples;
    if (pair && pair.length === 2) return [pair[0], pair[1]];
    return [config.hic_sample ?? null];
  }, [config.compare?.samples?.join('\u0000'), config.hic_sample]);
  const matrixKeys = useMemo(() => samples.map((_, i) => `m${i}`), [samples]);

  // ---- The `.hic` manifest --------------------------------------------------
  const [manifest, setManifest] = useState<IndexedFileManifest | null>(null);
  const [manifestError, setManifestError] = useState<string | null>(null);
  useEffect(() => {
    if (source !== 'hic') return undefined;
    if (!metadata.dc_id) {
      setManifestError('Contact map: missing data binding');
      return undefined;
    }
    let cancelled = false;
    setManifestError(null);
    // Presigned URLs live 15 minutes: a refresh re-signs them.
    fetchIndexedFileManifest(String(metadata.dc_id), (url) => authFetch(url))
      .then((m) => {
        if (!cancelled) setManifest(m);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setManifestError(
          `The .hic source needs a live server (${err instanceof Error ? err.message : String(err)}).`,
        );
      });
    return () => {
      cancelled = true;
    };
  }, [source, metadata.dc_id, refreshTick]);

  const hicUrls: (string | null)[] = useMemo(() => {
    if (source !== 'hic' || !manifest) return samples.map(() => null);
    return samples.map((sample) => {
      const entry = sample ? manifest.files.find((f) => f.sample === sample) : manifest.files[0];
      return entry?.url ?? null;
    });
  }, [source, manifest, samples]);

  // ---- Assembly: contigs and genes -----------------------------------------
  const assemblyName: string | null = useMemo(() => {
    if (isBuiltin(config.assembly)) return config.assembly;
    if (source === 'hic') {
      if (!manifest) return null;
      return isBuiltin(manifest.assembly) ? manifest.assembly : 'hg38';
    }
    return null;
  }, [config.assembly, source, manifest]);

  const [assemblyContigs, setAssemblyContigs] = useState<Contig[] | null>(null);
  const [allGenes, setAllGenes] = useState<GeneRow[] | null>(null);
  const [assemblyReady, setAssemblyReady] = useState(false);
  const wantsGenes = tracksList.some((t) => t.kind === 'genes');
  useEffect(() => {
    let cancelled = false;
    setAssemblyReady(false);
    if (!assemblyName) {
      setAssemblyContigs(null);
      setAllGenes(null);
      // A `.hic` source waits for the manifest to name its assembly.
      setAssemblyReady(source !== 'hic');
      return undefined;
    }
    Promise.all([
      loadAssemblyContigs(assemblyName),
      wantsGenes ? loadGeneAnnotation(assemblyName) : Promise.resolve(null),
    ]).then(([contigs, genesAsset]) => {
      if (cancelled) return;
      setAssemblyContigs(contigs);
      setAllGenes(genesAsset?.genes ?? null);
      setAssemblyReady(true);
    });
    return () => {
      cancelled = true;
    };
  }, [assemblyName, wantsGenes, source]);

  // ---- The window to show ---------------------------------------------------
  // The tile's own brush is left out: it must be able to widen again, and it
  // must not move the view under the cursor.
  const fetchFilters = useMemo(() => filtersForGenomeViewFetch(filters, index), [filters, index]);
  const region = useFollowedRegion(metadata, config as unknown as Record<string, unknown>, fetchFilters);
  const [zoomWindow, setZoomWindow] = useState<Window | null>(null);
  useEffect(() => {
    // A new region supersedes whatever the reader had zoomed to.
    setZoomWindow(null);
  }, [region?.chrom, region?.start, region?.end]);

  // The window the author opens the tile on (`window_start` / `window_end`);
  // a region on the dashboard's filter list overrides it.
  const authored: Window | null =
    config.chrom && config.window_start != null && config.window_end != null && config.window_end > config.window_start
      ? { chrom: config.chrom, start: config.window_start, end: config.window_end }
      : null;
  const followed = region ?? authored;
  const regionWindow: Window | null = useMemo(() => {
    if (!followed || !Number.isFinite(followed.start) || !Number.isFinite(followed.end)) return null;
    if (followed.end <= followed.start) return null;
    const span = followed.end - followed.start;
    if (span >= MIN_REGION_SPAN_BP) return { chrom: followed.chrom, start: followed.start, end: followed.end };
    const centre = (followed.start + followed.end) / 2;
    return {
      chrom: followed.chrom,
      start: Math.max(0, Math.round(centre - MIN_REGION_SPAN_BP / 2)),
      end: Math.round(centre + MIN_REGION_SPAN_BP / 2),
    };
  }, [followed?.chrom, followed?.start, followed?.end]);
  const wanted = zoomWindow ?? regionWindow;

  // ---- Table path: frames ---------------------------------------------------
  const [loaded, setLoaded] = useState<LoadedFrames | null>(null);
  const [loading, setLoading] = useState(source === 'table');
  const [error, setError] = useState<string | null>(null);
  const tileRef = useRef<HTMLDivElement | null>(null);
  // The room the tile has: the triangles are sized from it (see `stackSizes`).
  // A change under 15% keeps the box, so a scrollbar or a resize by a few
  // pixels does not rebuild the embed.
  const [box, setBox] = useState<{ w: number; h: number } | null>(null);
  const observedRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const el = tileRef.current;
    if (!el || observedRef.current === el || typeof ResizeObserver === 'undefined') return undefined;
    observedRef.current = el;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const measure = () => {
      const w = el.clientWidth;
      const h = el.clientHeight;
      if (!w || !h) return;
      setBox((prev) =>
        prev && Math.abs(w - prev.w) / prev.w < 0.15 && Math.abs(h - prev.h) / prev.h < 0.15
          ? prev
          : { w, h },
      );
    };
    measure();
    const ro = new ResizeObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(measure, 250);
    });
    ro.observe(el);
    return () => {
      clearTimeout(timer);
      ro.disconnect();
      observedRef.current = null;
    };
  });
  const apiRef = useRef<ReturnType<typeof useGenomeSpy>['api']>(null);
  const pixels = Math.max(200, Math.round((tileRef.current?.clientWidth || DEFAULT_PIXELS) / 100) * 100);
  const resolutionCol = config.resolution_col || 'resolution';
  const wantedKey = wanted ? `${wanted.chrom}:${Math.round(wanted.start)}-${Math.round(wanted.end)}` : 'whole';

  useEffect(() => {
    if (source !== 'table') return undefined;
    if (!metadata.wf_id || !metadata.dc_id) {
      setError('Contact map: missing data binding');
      setLoading(false);
      return undefined;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    const cellColumns = (named: ContactMapResult['columns'] | null) => ({
      chrom1: named?.chrom1 ?? config.chrom1_col,
      start1: named?.start1 ?? config.start1_col,
      chrom2: named?.chrom2 ?? config.chrom2_col,
      start2: named?.start2 ?? config.start2_col,
      count: named?.count ?? config.count_col,
      sample: null,
      resolution: null,
    });

    const windowed = async (sample: string | null, win: Window): Promise<Frame & { truncated: boolean; resolutions: number[] }> => {
      let job = await dispatchContactMap({
        wf_id: metadata.wf_id!,
        dc_id: metadata.dc_id!,
        chrom1_col: config.chrom1_col,
        start1_col: config.start1_col,
        chrom2_col: config.chrom2_col,
        start2_col: config.start2_col,
        count_col: config.count_col,
        end1_col: config.end1_col ?? null,
        end2_col: config.end2_col ?? null,
        sample_col: config.sample_col ?? null,
        resolution_col: config.resolution_col ?? null,
        chrom: win.chrom,
        start: win.start,
        end: win.end,
        resolution: pinnedResolution,
        pixels,
        target_bins_per_pixel: DEFAULT_BINS_PER_PIXEL,
        sample,
        filter_metadata: fetchFilters,
      });
      const deadline = Date.now() + POLL_TIMEOUT_MS;
      while (job.status === 'pending' && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, POLL_MS));
        if (cancelled) throw new Error('cancelled');
        job = await pollContactMap(job.job_id);
      }
      if (job.status === 'failed') throw new Error(job.error || 'contact map window failed');
      if (job.status !== 'done' || !job.result) throw new Error('contact map window timed out');
      const result = job.result;
      return {
        cells: columnsToCells(result.rows as Columns, cellColumns(result.columns), { chrom: win.chrom }),
        resolution: result.summary.resolution ?? null,
        truncated: Boolean(result.summary.truncated),
        resolutions: result.summary.resolutions ?? [],
      };
    };

    const whole = async (): Promise<LoadedFrames> => {
      const cols = [config.chrom1_col, config.start1_col, config.chrom2_col, config.start2_col, config.count_col];
      for (const extra of [config.sample_col, resolutionCol]) {
        if (extra && !cols.includes(extra)) cols.push(extra);
      }
      const res = await fetchAdvancedVizData({
        wfId: metadata.wf_id!,
        dcId: metadata.dc_id!,
        columns: cols,
        filters: fetchFilters,
        vizKind: 'contact_map',
        roles: {
          chrom1: config.chrom1_col,
          start1: config.start1_col,
          chrom2: config.chrom2_col,
          start2: config.start2_col,
          count: config.count_col,
        },
      });
      const rows = res.rows as Columns;
      const chrom = config.chrom && chromsOf(rows, config.chrom1_col).includes(config.chrom)
        ? config.chrom
        : (chromsOf(rows, config.chrom1_col)[0] ?? '');
      const resolutions = resolutionsOf(rows, resolutionCol);
      // A whole contig deserves the coarsest level (`chooseResolution(null span)`).
      const resolution = pinnedResolution && resolutions.includes(pinnedResolution)
        ? pinnedResolution
        : chooseResolution(resolutions, null, pixels, DEFAULT_BINS_PER_PIXEL);
      const frames = samples.map((sample) => ({
        cells: columnsToCells(
          rows,
          { ...cellColumns(null), sample: config.sample_col ?? null, resolution: resolutions.length ? resolutionCol : null },
          { chrom, sample, resolution },
        ),
        resolution,
      }));
      return { frames, chrom, window: null, resolutions, truncated: Boolean(res.sampling?.degraded) };
    };

    const run = async (): Promise<LoadedFrames> => {
      if (!wanted) return whole();
      try {
        const frames = await Promise.all(samples.map((sample) => windowed(sample, wanted)));
        return {
          frames: frames.map(({ cells, resolution }) => ({ cells, resolution })),
          chrom: wanted.chrom,
          window: wanted,
          resolutions: frames[0]?.resolutions ?? [],
          truncated: frames.some((f) => f.truncated),
        };
      } catch (err) {
        if (cancelled) throw err;
        // Only an API that predates the window route (404 or 405) falls back to
        // the whole frame. Any other failure (a refusal, a server error, a
        // failed job) is shown in the tile: silently reading the full frame
        // there would load the whole table the window exists to avoid.
        if (!(err instanceof HttpStatusError && WINDOW_ROUTE_MISSING.has(err.status))) throw err;
        console.warn('contact_map: windowed fetch unavailable, reading the whole frame', err);
        return whole();
      }
    };

    run()
      .then((next) => {
        if (!cancelled) setLoaded(next);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    source,
    metadata.wf_id,
    metadata.dc_id,
    JSON.stringify(fetchFilters),
    wantedKey,
    samples.join('\u0000'),
    pinnedResolution,
    refreshTick,
  ]);

  // ---- The axis -------------------------------------------------------------
  // Latched: a later fetch that holds fewer chromosomes must not shrink the
  // axis under a live embed.
  const seedContigsRef = useRef<Contig[]>([]);
  if (source === 'table' && !assemblyContigs && loaded) {
    const seen = new Map(seedContigsRef.current.map((c) => [c.name, c.size]));
    for (const frame of loaded.frames) {
      for (const c of contigsFromCells(frame.cells, frame.resolution)) {
        if (c.size > (seen.get(c.name) ?? 0)) seen.set(c.name, c.size);
      }
    }
    if (seen.size !== seedContigsRef.current.length || seedContigsRef.current.some((c) => seen.get(c.name) !== c.size)) {
      seedContigsRef.current = Array.from(seen, ([name, size]) => ({ name, size }));
    }
  }
  const contigs: Contig[] | null =
    assemblyContigs && assemblyContigs.length
      ? assemblyContigs
      : seedContigsRef.current.length
        ? seedContigsRef.current
        : null;
  const contigsRef = useRef(contigs);
  contigsRef.current = contigs;
  const activeChromRef = useRef<string | null>(null);

  const activeChrom: string | null =
    wanted?.chrom ??
    loaded?.chrom ??
    (config.chrom && contigs?.some((c) => c.name === config.chrom) ? config.chrom : (contigs?.[0]?.name ?? null));

  activeChromRef.current = activeChrom;

  // ---- Tiles ----------------------------------------------------------------
  const results: TileResult[] = useMemo(() => {
    if (source !== 'table' || !loaded || !contigs) return [];
    return loaded.frames.map((f) =>
      windowToRasterTile(f.cells, contigs, { resolution: f.resolution, zeroAsMissing: logScale }),
    );
  }, [source, loaded, contigs, logScale]);

  const resultsRef = useRef(results);
  resultsRef.current = results;

  const configDomain =
    config.colour_domain && config.colour_domain.length === 2 && config.colour_domain.every(Number.isFinite)
      ? ([config.colour_domain[0], config.colour_domain[1]] as [number, number])
      : null;
  // Two matrices are read on one scale (the table path); the `.hic` path leaves
  // the scale to GenomeSpy's own extent of the tiles it reads.
  const colourDomain: [number, number] | null =
    configDomain ??
    (source === 'table'
      ? colourRange === 'full'
        ? sharedColourDomain(results, logScale)
        : robustColourDomain(results, logScale)
      : null);
  const colourDomainKey = colourDomain ? colourDomain.map((v) => v.toPrecision(3)).join(',') : '';
  // The colour scale reads its domain and scheme from spec params: a zoom, a
  // resolution or a filter changes the counts, and the embed stays mounted.
  const liveDomain = Boolean(configDomain) || source === 'table';
  const colourDomainRef = useRef(colourDomain);
  colourDomainRef.current = colourDomain;
  const schemeRef = useRef(scheme);
  schemeRef.current = scheme;
  const refusal = results.find((r) => r.refusal && r.refusal !== 'empty')?.refusal ?? null;

  // ---- 1D tracks -------------------------------------------------------------
  const tracksConfig = tracksList;
  const [trackRows, setTrackRows] = useState<Record<number, Array<Record<string, unknown>>>>({});
  const tracksKey = JSON.stringify(tracksConfig);
  useEffect(() => {
    const bound = tracksConfig
      .map((t, i) => ({ t, i }))
      .filter(({ t }) => t.kind !== 'genes' && t.dc_id && t.wf_id);
    if (!bound.length || !activeChrom) {
      setTrackRows({});
      return undefined;
    }
    let cancelled = false;
    Promise.all(
      bound.map(async ({ t, i }) => {
        const chromCol = t.chrom_col || 'chrom';
        const startCol = t.start_col || 'start';
        const cols = [chromCol, startCol, t.end_col, t.value_col, t.sample_col].filter(Boolean) as string[];
        const narrow = genomeRegionFilters(
          { ...metadata, index: `${index}-track${i}`, dc_id: t.dc_id! } as StoredMetadata,
          chromCol,
          startCol,
          { chroms: [activeChrom], range: null },
        ).slice(0, 1);
        const res = await fetchAdvancedVizData({
          wfId: t.wf_id!,
          dcId: t.dc_id!,
          columns: cols,
          filters: [...fetchFilters, ...narrow],
          vizKind: 'contact_map',
          roles: {},
        });
        const rows = res.rows as Columns;
        // A track with a sample column keeps the rows of the sample on top.
        const keep = t.sample_col && samples[0] ? rows[t.sample_col] : null;
        const filtered: Columns = keep
          ? Object.fromEntries(
              Object.entries(rows).map(([k, v]) => [k, v.filter((_, r) => String(keep[r]) === samples[0])]),
            )
          : rows;
        return [
          i,
          columnsToTrackRows(
            filtered,
            { chrom: chromCol, start: startCol, end: t.end_col, value: t.value_col },
            activeChrom,
          ),
        ] as const;
      }),
    )
      .then((entries) => {
        if (!cancelled) setTrackRows(Object.fromEntries(entries));
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setTrackRows({});
        console.warn('contact_map: track data unavailable', err);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tracksKey, activeChrom, JSON.stringify(fetchFilters), samples[0], refreshTick]);

  // ---- The spec -------------------------------------------------------------
  const themeColors = plotlyThemeColors(isDark, theme);
  const palette = resolveCategoricalPalette(theme, null, isDark);
  const colors: GenomeSpyThemeColors = {
    textColor: themeColors.textColor,
    gridColor: themeColors.gridColor,
    ruleColor: themeColors.zeroLineColor,
    palette,
  };
  const hicTracks: HicTrack[] = useMemo(
    () =>
      tracksConfig.map((t, i) => ({
        kind: t.kind,
        label: t.label || (t.kind === 'genes' ? 'genes' : (t.value_col ?? t.kind)),
        dataset: datasetOfTrack(i),
        color: palette[(i + 1) % Math.max(1, palette.length)] ?? colors.textColor,
      })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [tracksKey, palette.join(',')],
  );

  const regionBrushEnabled = Boolean(onFilterChange);
  const mode: InteractionMode = interactionMode === 'select' && !regionBrushEnabled ? 'pointer' : interactionMode;

  // Read through refs: the spec keys on shape, never on the window or the rows.
  const initialRegionRef = useRef<HicRegion | null>(null);

  const ready =
    assemblyReady &&
    contigs !== null &&
    (source === 'hic' ? manifest !== null && hicUrls.every(Boolean) : loaded !== null);

  // The widest contact the table holds, across the matrices (a triangle taller
  // than that is empty). Taken from the first tiles of a chromosome only: a
  // zoom refetch must not rebuild the embed.
  const separationRef = useRef<{ chrom: string; value: number | null } | null>(null);
  if (activeChrom && results.length && separationRef.current?.chrom !== activeChrom) {
    let widest = 0;
    for (const r of results) widest = Math.max(widest, maxSeparationBp(r.tile) ?? 0);
    separationRef.current = { chrom: activeChrom, value: widest > 0 ? widest : null };
  }
  const tableMaxSeparation = separationRef.current?.chrom === activeChrom ? separationRef.current.value : null;

  // A tile in a link group sits over a browser: its plot spans the whole tile.
  const stackedOverBrowser = Boolean(config.link_group);

  const built = useMemo(() => {
    if (!ready || !contigs || !activeChrom || !box) return null;
    const contig = contigs.find((c) => c.name === activeChrom);
    if (!contig) return null;
    // A rebuild (resize, colour scheme) keeps the window the reader zoomed to.
    const live = apiRef.current && isGenomeSpyLive(apiRef.current)
      ? windowFromDomain(readViewDomain(apiRef.current), contigsRef.current)
      : null;
    const open: HicRegion = wanted
      ? { chrom: wanted.chrom, start: wanted.start, end: Math.min(wanted.end, contig.size) }
      : live && live.entity === activeChrom
        ? { chrom: live.entity, start: live.start, end: Math.min(live.end, contig.size) }
        : source === 'hic'
        ? { chrom: activeChrom, start: 0, end: Math.min(contig.size, HIC_OPENING_SPAN_BP) }
        : (tableExtent(resultsRef.current, contigOrigins(contigs).get(activeChrom)?.origin ?? 0, contig.size, activeChrom) ?? {
            chrom: activeChrom,
            start: 0,
            end: contig.size,
          });
    initialRegionRef.current = open;
    const genes = wantsGenes && allGenes ? allGenes.filter((g) => g.chrom === activeChrom) : null;
    return buildHicGenomeSpySpec({
      source,
      matrices: samples.map(
        (sample, i): HicMatrix => ({
          key: matrixKeys[i],
          title: sample ?? (samples.length > 1 ? `Matrix ${i + 1}` : ''),
          url: hicUrls[i],
        }),
      ),
      assembly: assemblyName,
      contigs,
      normalization,
      scheme: schemeRef.current || DEFAULT_RASTER_SCHEME,
      logScale,
      colourDomain: colourDomainRef.current,
      liveColour: { domain: liveDomain },
      initialRegion: open,
      tracks: hicTracks,
      genes,
      colors,
      brush: { enabled: regionBrushEnabled, mode },
      layout: { width: box.w, height: box.h },
      inlineTitles: stackedOverBrowser,
      maxSeparationBp: source === 'table' ? tableMaxSeparation : null,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    ready,
    source,
    assemblyName,
    contigs,
    activeChrom,
    allGenes,
    wantsGenes,
    matrixKeys.join(','),
    samples.join('\u0000'),
    hicUrls.join('\u0000'),
    liveDomain,
    logScale,
    hicTracks,
    colors.textColor,
    colors.gridColor,
    palette.join(','),
    regionBrushEnabled,
    mode,
    box,
    tableMaxSeparation,
    normalization,
    stackedOverBrowser,
  ]);

  // ---- The embed ------------------------------------------------------------
  // The region this tile put on the filter list from its own brush must not be
  // answered by a zoom.
  const zoomingFromCodeRef = useRef(false);
  const handleBrush = useCallback(
    (interval: number[] | null) => {
      if (!onFilterChange || !contigsRef.current || zoomingFromCodeRef.current) return;
      const picked = regionFromInterval(contigsRef.current, interval);
      for (const filter of genomeRegionFilters(metadata, config.chrom1_col, config.start1_col, picked)) {
        onFilterChange(filter);
      }
    },
    [onFilterChange, metadata, config.chrom1_col, config.start1_col],
  );

  const containerRef = useRef<HTMLDivElement | null>(null);
  const { api, error: embedError } = useGenomeSpy(containerRef, (built?.spec ?? null) as RootSpec | null, {
    backend,
    lazySources: source === 'hic',
    onBrush: regionBrushEnabled ? handleBrush : undefined,
    interactionMode: mode,
    dragHint: regionBrushEnabled ? 'drag to select a region' : undefined,
  });

  apiRef.current = api;

  // How many embeds this tile has mounted: a zoom, a resolution or a filter
  // must not add one (read by the e2e check and a console inspection).
  const embedCountRef = useRef(0);
  useEffect(() => {
    if (!api) return;
    embedCountRef.current += 1;
    containerRef.current?.setAttribute('data-embed-count', String(embedCountRef.current));
  }, [api]);

  useEffect(() => {
    if (embedError && source === 'table') onUnavailable?.(embedError);
  }, [embedError, source, onUnavailable]);

  // Matrices and tracks go in as named datasets, never as a URL.
  useEffect(() => {
    if (!api || source !== 'table') return;
    results.forEach((r, i) => {
      setGenomeSpyRows(api, r.tile ? [r.tile as unknown as Record<string, unknown>] : EMPTY_ROWS, datasetOfMatrix(matrixKeys[i]));
    });
  }, [api, source, results, matrixKeys.join(',')]);

  useEffect(() => {
    if (!api) return;
    tracksConfig.forEach((t, i) => {
      if (t.kind === 'genes') return;
      setGenomeSpyRows(api, trackRows[i] ?? EMPTY_ROWS, datasetOfTrack(i));
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, trackRows, tracksKey]);

  useEffect(() => {
    if (!api || !liveDomain) return;
    setSpecParam(api, COLOUR_DOMAIN_PARAM, Array.from(colourDomainRef.current ?? fallbackColourDomain(logScale)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, liveDomain, colourDomainKey, logScale]);

  useEffect(() => {
    if (api) setSpecParam(api, COLOUR_SCHEME_PARAM, scheme || DEFAULT_RASTER_SCHEME);
  }, [api, scheme]);

  // The normalisation is a param of the lazy source: a change re-reads tiles.
  useEffect(() => {
    if (api && source === 'hic') setSpecParam(api, NORMALIZATION_PARAM, normalization);
  }, [api, source, normalization]);

  // A region from another tile moves the view (the spec opens on it already).
  const wantedRegionKey = regionWindow ? `${regionWindow.chrom}:${regionWindow.start}-${regionWindow.end}` : '';
  // Only a region that changed moves it: a rebuilt embed (a refetch at a finer
  // resolution changes the lanes' sizes) opens on the window the reader zoomed
  // to already, and must not be sent back to the authored one.
  const appliedRegionRef = useRef<string | null>(null);
  useEffect(() => {
    if (!api || !regionWindow) return undefined;
    if (appliedRegionRef.current === wantedRegionKey) return undefined;
    const first = appliedRegionRef.current === null;
    appliedRegionRef.current = wantedRegionKey;
    // The first embed opens on the region already.
    if (first) return undefined;
    let cancelled = false;
    zoomingFromCodeRef.current = true;
    void zoomToRegion(api, regionWindow, contigsRef.current).finally(() => {
      if (!cancelled) zoomingFromCodeRef.current = false;
    });
    return () => {
      cancelled = true;
      zoomingFromCodeRef.current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, wantedRegionKey]);

  // The reader zoomed in or out: ask for the window at the resolution it
  // deserves (the table path; the lazy `.hic` source plans its own tiles).
  const loadedWindowRef = useRef<Window | null>(null);
  loadedWindowRef.current =
    loaded?.window ??
    (loaded && contigs?.find((c) => c.name === loaded.chrom)
      ? { chrom: loaded.chrom, start: 0, end: contigs.find((c) => c.name === loaded.chrom)!.size }
      : null);
  useEffect(() => {
    if (!api || source !== 'table') return undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const off = onScaleDomainChange(api, () => {
      clearTimeout(timer);
      if (zoomingFromCodeRef.current) return;
      timer = setTimeout(() => {
        if (!isGenomeSpyLive(api)) return;
        const win = windowFromDomain(readViewDomain(api), contigsRef.current);
        if (!win) return;
        const next: Window = { chrom: win.entity, start: win.start, end: win.end };
        const current = loadedWindowRef.current;
        if (current && current.chrom !== next.chrom) {
          setZoomWindow(next);
        } else if (shouldRefetchWindow(current, next)) {
          setZoomWindow(next);
        }
      }, ZOOM_DEBOUNCE_MS);
    });
    return () => {
      clearTimeout(timer);
      off();
    };
  }, [api, source]);

  // ---- Linked views (`link_group`) ------------------------------------------
  // Tiles that name the same group share one genomic window: the reader's pan
  // or zoom here goes out on the view-window store (no filter, nothing
  // refetched on the dashboard), and a window another tile of the group
  // publishes moves this axis to exactly that span, as the x scale a `vconcat`
  // shares in GenomeSpy does. The tile's own zooms are not published.
  const linkGroup = config.link_group || null;
  const codeZoomEndedRef = useRef(0);
  const { lastPublished } = useViewWindowPublish({
    api,
    index,
    contigs,
    enabled: Boolean(linkGroup),
    group: linkGroup,
    isCodeZoom: () =>
      zoomingFromCodeRef.current || performance.now() - codeZoomEndedRef.current < CODE_ZOOM_QUIET_MS,
  });
  const linked = useViewWindow(index, Boolean(linkGroup), linkGroup);
  useEffect(() => {
    if (!api || !linkGroup || !linked || !contigs) return undefined;
    const win = windowRows(linked, contigs.map((c) => c.name))[0];
    // One chromosome at a time: another contig is not this tile's to show.
    if (!win || win.chrom !== activeChrom) return undefined;
    const target = { chrom: win.chrom, start: Math.max(0, win.start - 1), end: win.end };
    const current = isGenomeSpyLive(api) ? windowFromDomain(readViewDomain(api), contigs) : null;
    if (approxSameWindow({ entity: win.chrom, start: win.start, end: win.end }, current)) return undefined;
    // The window this tile now shows is the group's: not a move to publish back.
    lastPublished.current = { entity: win.chrom, start: win.start, end: win.end };
    let cancelled = false;
    zoomingFromCodeRef.current = true;
    void zoomToRegion(api, target, contigs)
      .catch(() => undefined)
      .finally(() => {
        codeZoomEndedRef.current = performance.now();
        requestAnimationFrame(() => {
          zoomingFromCodeRef.current = false;
        });
        if (cancelled || source !== 'table') return;
        // The table path reads the resolution the span deserves.
        const next: Window = { chrom: target.chrom, start: target.start, end: target.end };
        if (shouldRefetchWindow(loadedWindowRef.current, next)) setZoomWindow(next);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, linked, linkGroup, activeChrom, source]);

  // ---- Chrome ---------------------------------------------------------------
  const resolutions = loaded?.resolutions ?? [];
  const effectiveResolution = results[0]?.resolution ?? null;
  // ---- Navigation bar --------------------------------------------------------
  // What the axis shows now (read off the scale, so a wheel zoom, a drag, a
  // button and a followed browser all update it), a reset to the opening
  // window, zoom buttons and a locus field.
  const [liveWin, setLiveWin] = useState<Window | null>(null);
  useEffect(() => {
    if (!api) {
      setLiveWin(null);
      return undefined;
    }
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = () => {
      if (!isGenomeSpyLive(api)) return;
      const w = windowFromDomain(readViewDomain(api), contigsRef.current);
      setLiveWin((prev) => {
        if (!w) return null;
        const next = { chrom: w.entity, start: w.start, end: w.end };
        return prev && approxSameWindow({ entity: prev.chrom, start: prev.start, end: prev.end }, w) ? prev : next;
      });
    };
    read();
    const off = onScaleDomainChange(api, () => {
      clearTimeout(timer);
      timer = setTimeout(read, 80);
    });
    return () => {
      clearTimeout(timer);
      off();
    };
  }, [api]);

  // The window a reset returns to: the followed or authored region, else what
  // the first whole-contig read of the table covered, else the opening span.
  const homeRef = useRef<{ chrom: string; win: Window } | null>(null);
  if (source === 'table' && activeChrom && contigs && results.length && !wanted && homeRef.current?.chrom !== activeChrom) {
    const contig = contigs.find((c) => c.name === activeChrom);
    if (contig) {
      const extent = tableExtent(results, contigOrigins(contigs).get(activeChrom)?.origin ?? 0, contig.size, activeChrom);
      homeRef.current = { chrom: activeChrom, win: extent ?? { chrom: activeChrom, start: 0, end: contig.size } };
    }
  }
  const activeContig = contigs?.find((c) => c.name === activeChrom) ?? null;
  const finestResolution = resolutions.length ? Math.min(...resolutions) : null;
  const minSpan = minSpanBp(finestResolution);

  // A move on the chromosome on screen goes through the axis (the scale event
  // refetches at the right resolution and publishes to the link group, as a
  // wheel zoom does); another chromosome re-opens the plot on it.
  const goTo = useCallback((win: Window) => {
    const a = apiRef.current;
    if (!a || win.chrom !== activeChromRef.current) {
      setZoomWindow(win);
      return;
    }
    void zoomToRegion(a, win, contigsRef.current).catch(() => undefined);
  }, []);
  const resetView = () => {
    if (!activeContig || !activeChrom) return;
    const home: Window =
      regionWindow && regionWindow.chrom === activeChrom
        ? regionWindow
        : source === 'hic'
          ? { chrom: activeChrom, start: 0, end: Math.min(activeContig.size, HIC_OPENING_SPAN_BP) }
          : (homeRef.current?.chrom === activeChrom ? homeRef.current.win : null) ?? {
              chrom: activeChrom,
              start: 0,
              end: activeContig.size,
            };
    goTo(home);
  };
  const zoomBy = (factor: number) => {
    const current = liveWin ?? wanted;
    if (!current || !activeContig) return;
    goTo(scaledWindow(current, factor, activeContig.size, minSpan));
  };
  const [locusDraft, setLocusDraft] = useState<string | null>(null);
  const [locusError, setLocusError] = useState(false);
  const commitLocus = () => {
    if (locusDraft === null) return;
    const target = contigs ? jumpTarget(locusDraft, contigs, allGenes, minSpan) : null;
    if (!target) {
      setLocusError(true);
      return;
    }
    setLocusError(false);
    setLocusDraft(null);
    goTo(target);
  };
  const visibleSpan = liveWin ? liveWin.end - liveWin.start : null;
  const finestHint =
    source === 'table' && visibleSpan !== null && atFinestDetail(visibleSpan, finestResolution, effectiveResolution);

  const echo = useMemo(() => {
    const parts: string[] = [];
    if (activeChrom) {
      const shown = wanted ?? (source === 'hic' ? initialRegionRef.current : null);
      parts.push(shown ? `${activeChrom}:${bp(shown.start)}-${bp(shown.end)}` : activeChrom);
    }
    if (source === 'hic') parts.push(`.hic · ${normalization}`);
    else if (effectiveResolution) parts.push(formatResolution(effectiveResolution));
    if (loaded?.truncated) parts.push('truncated to the cell budget');
    return parts.length ? parts.join(' · ') : undefined;
  }, [activeChrom, wantedKey, source, normalization, effectiveResolution, loaded?.truncated]);

  const message =
    manifestError ??
    error ??
    (source === 'hic' && manifest && hicUrls.some((u) => !u)
      ? 'No .hic file for the sample set on this tile.'
      : null);

  const primaryControls = (
    <VizControlGroup title="View">
      <InteractionModeSwitch value={mode} onChange={setInteractionMode} selectEnabled={regionBrushEnabled} />
      {source === 'hic' ? (
        <VizSelect
          label="Normalisation"
          value={normalization}
          onChange={(v) => setNormalization(v || 'NONE')}
          data={HIC_NORMALIZATIONS.includes(normalization) ? [...HIC_NORMALIZATIONS] : [...HIC_NORMALIZATIONS, normalization]}
          allowDeselect={false}
        />
      ) : (
        <VizSelect
          label="Resolution"
          value={pinnedResolution === null ? '' : String(pinnedResolution)}
          onChange={(v) => setPinnedResolution(v ? Number(v) : null)}
          data={[
            { value: '', label: resolutions.length ? 'Auto (fits the span)' : 'Single resolution' },
            ...resolutions.map((r) => ({ value: String(r), label: formatResolution(r) })),
          ]}
          disabled={resolutions.length < 2}
          allowDeselect={false}
        />
      )}
    </VizControlGroup>
  );

  const controls = (
    <>
    <VizControlGroup title="Tracks">
      <VizInlineField label="Tracks" controlWidth="fill">
        <AddTrackControl
          tracks={tracksList}
          onChange={setTracksList}
          dcId={metadata.dc_id}
          genesAvailable={isBuiltin(assemblyName)}
        />
      </VizInlineField>
    </VizControlGroup>
    <VizControlGroup title="Colour">
      <VizSelect
        label="Colour scheme"
        value={scheme || DEFAULT_RASTER_SCHEME}
        onChange={(v) => setScheme(v || DEFAULT_RASTER_SCHEME)}
        data={RASTER_SCHEMES}
        allowDeselect={false}
      />
      {source === 'table' ? (
        <VizSelect
          label="Colour range"
          value={colourRange === 'full' ? 'full' : 'robust'}
          onChange={(v) => setColourRange(v === 'full' ? 'full' : 'robust')}
          data={[
            { value: 'robust', label: 'Robust (99th percentile of the window)' },
            { value: 'full', label: 'Full range (to the maximum)' },
          ]}
          allowDeselect={false}
        />
      ) : null}
      <VizSwitch
        checked={logScale}
        onChange={(e) => setLogScale(e.currentTarget.checked)}
        label="Log colour scale"
      />
    </VizControlGroup>
    </>
  );

  return (
    <AdvancedVizFrame
      estimated={Boolean(loaded?.truncated)}
      title={metadata.title || 'Contact map'}
      subtitle={(metadata as { description?: string; subtitle?: string }).description ||
        (metadata as { subtitle?: string }).subtitle}
      echo={echo}
      primaryControls={primaryControls}
      controls={controls}
      // Only the first read hides the plot: a zoom's refetch keeps the drawn map
      // under a corner spinner (stale-while-revalidate), never a grey skeleton.
      loading={source === 'table' ? loading && loaded === null : manifest === null && !manifestError}
      // A failure after the map is drawn is a note over it (the plot stays
      // mounted: replacing it would rebuild the embed on the next success).
      error={
        (source === 'hic' || loaded === null ? message : null) ??
        (embedError && source === 'hic' ? `GenomeSpy: ${embedError}` : null)
      }
      bleedPlot={stackedOverBrowser}
    >
      <div style={{ width: '100%', height: '100%', display: 'flex', flexDirection: 'column' }}>
      {activeContig ? (
        <Group gap={4} wrap="nowrap" px={6} py={2} data-testid="hic-nav" style={{ flex: '0 0 auto' }}>
          <Tooltip label="Zoom out" withArrow openDelay={300}>
            <ActionIcon size="sm" variant="subtle" aria-label="Zoom out" data-testid="hic-zoom-out" onClick={() => zoomBy(2)}>
              <Icon icon="mdi:magnify-minus-outline" width={16} />
            </ActionIcon>
          </Tooltip>
          <Tooltip label="Zoom in" withArrow openDelay={300}>
            <ActionIcon size="sm" variant="subtle" aria-label="Zoom in" data-testid="hic-zoom-in" onClick={() => zoomBy(0.5)}>
              <Icon icon="mdi:magnify-plus-outline" width={16} />
            </ActionIcon>
          </Tooltip>
          <Tooltip label="Reset view" withArrow openDelay={300}>
            <ActionIcon size="sm" variant="subtle" aria-label="Reset view" data-testid="hic-reset-view" onClick={resetView}>
              <Icon icon="mdi:fit-to-screen-outline" width={16} />
            </ActionIcon>
          </Tooltip>
          <TextInput
            size="xs"
            w={230}
            aria-label="Locus or gene"
            data-testid="hic-locus"
            placeholder="chr8:127,000,000-128,000,000 or a gene"
            value={locusDraft ?? (liveWin ? formatLocus(liveWin.chrom, liveWin.start, liveWin.end) : (activeChrom ?? ''))}
            error={locusError}
            onChange={(e) => {
              setLocusDraft(e.currentTarget.value);
              setLocusError(false);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') commitLocus();
              if (e.key === 'Escape') {
                setLocusDraft(null);
                setLocusError(false);
                e.currentTarget.blur();
              }
            }}
            onBlur={() => {
              setLocusDraft(null);
              setLocusError(false);
            }}
          />
          {finestHint ? (
            <Tooltip label="The table holds no finer bins than this: zooming further only enlarges them." withArrow multiline w={240}>
              <Badge size="xs" variant="light" color="gray" data-testid="hic-finest">
                finest resolution{effectiveResolution ? ` (${formatResolution(effectiveResolution)})` : ''}
              </Badge>
            </Tooltip>
          ) : null}
        </Group>
      ) : null}
      <div ref={tileRef} style={{ width: '100%', flex: '1 1 auto', minHeight: 0, position: 'relative' }}>
        <div
          ref={containerRef}
          className="depictio-contactmap-genomespy"
          style={{ width: '100%', height: '100%', minHeight: 240, position: 'relative' }}
        />
        {source === 'table' && loading && loaded !== null ? (
          <Loader
            size="xs"
            data-testid="hic-refreshing"
            style={{ position: 'absolute', top: 6, right: 10, zIndex: 2, pointerEvents: 'none' }}
          />
        ) : null}
        {embedError && source === 'table' ? (
          <Text size="xs" c="red" style={{ position: 'absolute', top: 4, left: 8 }}>
            GenomeSpy: {embedError}
          </Text>
        ) : null}
        {source === 'table' && loaded !== null && (error || refusal) ? (
          <Text
            size="xs"
            c={error ? 'red' : 'dimmed'}
            data-testid="hic-note"
            style={{ position: 'absolute', top: '40%', left: 0, right: 0, textAlign: 'center', pointerEvents: 'none' }}
          >
            {error ?? (refusal ? REFUSAL_MESSAGE[refusal] : '')}
          </Text>
        ) : null}
      </div>
      </div>
    </AdvancedVizFrame>
  );
};

export default ContactMapGenomeSpyView;
