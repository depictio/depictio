/**
 * The `spatial_cells` kind's GenomeSpy renderer: the section "yearbook".
 *
 * An embedding of every cell, a gallery with one tile per section (slide,
 * replicate) and linked bar charts, on one WebGL canvas. Brushing the
 * embedding or the gallery, or hovering a bar, lights the same cells
 * everywhere and recounts the bars inside GenomeSpy's dataflow. The spec is in
 * `yearbookSpec.ts`; this file fetches the cells, hands them to the embed and
 * publishes a committed brush as a dashboard selection.
 *
 * Data path, in two steps over one named dataset:
 *
 *  1. The JSON route's hash sample (10k cells) opens the tile at once and
 *     fixes the layout: sections, tile extents, category values.
 *  2. Where the table is bigger, the Arrow route streams the cells (up to the
 *     server's cap) into the same dataset (`datasets.load`). A server that has
 *     the route off, or the offline bundle, keeps the sample on screen.
 *
 * Mounted only for `renderer: genomespy`, so a tile on the Plotly renderer
 * never downloads GenomeSpy nor holds a WebGL slot. A failed embed hands the
 * tile back to the Plotly renderer through `onUnavailable`.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Text, useMantineColorScheme, useMantineTheme } from '@mantine/core';
import type { RootSpec } from '@genome-spy/core/spec/root.js';

import {
  AdvancedVizKind,
  fetchAdvancedVizData,
  fetchAdvancedVizDataArrow,
  InteractiveFilter,
  StoredMetadata,
} from '../../../api';
import { plotOverflow, resolveCategoricalPalette, stableColorMap } from '../../../colors';
import { usePinnedCategoryColors } from '../../../hooks/useCategoryColors';
import { semanticColor } from '../../../palettes';
import {
  advancedVizCategoryFocusFilter,
  advancedVizSelectionColumn,
  advancedVizRangeSelectionFilter,
  categoryFocusValues,
  filtersForSelector,
  hasOwnSelection,
} from '../../../selection';
import { useWebglSlot } from '../../../webglBudget';
import AdvancedVizFrame from '../AdvancedVizFrame';
import { VizControlGroup, VizNumberInput } from '../controls/VizControls';
import InteractionModeSwitch from '../genomespy/InteractionModeSwitch';
import type { InteractionMode } from '../genomespy/interactionMode';
import { isGenomeSpyLive, setGenomeSpyRows, useGenomeSpy } from '../genomespy/useGenomeSpy';
import { plotlyThemeColors } from '../plotlyTheme';
import { usePersistedVizControl } from '../usePersistedVizControl';
import {
  brushSelection,
  deriveFacets,
  facetsSignature,
  rowsToObjects,
  sortedByRank,
  withShuffleRank,
} from './yearbookData';
import type { ColumnarRows, YearbookFacets } from './yearbookData';
import {
  buildYearbookSpec,
  EXPRESSION_BRUSH,
  EXPRESSION_VIEW,
  galleryGeometry,
  LEGEND_VIEW,
  TISSUE_BRUSH,
  TISSUE_VIEW,
  TYPE_FOCUS,
  YEARBOOK_DATASET,
} from './yearbookSpec';
import { legendAction, tuplesToApply } from './legendFocus';
import type { CategorySnapshotLike } from './legendFocus';
import type { YearbookFields } from './yearbookSpec';

/** Read keys are fields of `SpatialCellsConfig`
 *  (depictio/models/components/advanced_viz/configs.py); the alignment test
 *  checks this file as a companion of the renderer. */
interface SpatialCellsGenomeSpyConfig {
  cell_id_col?: string;
  x_col?: string;
  y_col?: string;
  sample_col?: string | null;
  category_col?: string | null;
  selection_enabled?: boolean;
  section_col?: string | null;
  embedding_x_col?: string | null;
  embedding_y_col?: string | null;
  category_cols?: string[] | null;
  rank_col?: string | null;
  gallery_columns?: number | null;
}

export interface SpatialCellsGenomeSpyViewProps {
  metadata: StoredMetadata & { viz_kind?: string; config?: SpatialCellsGenomeSpyConfig };
  filters: InteractiveFilter[];
  refreshTick?: number;
  /** Takes the brushed cells. Without it the tile publishes no selection. */
  onFilterChange?: (filter: InteractiveFilter) => void;
  /** GenomeSpy cannot draw this tile (no WebGL runtime, a failed chunk): the
   *  host falls back to the Plotly renderer. */
  onUnavailable?: (reason: string) => void;
}

const SPATIAL_CELLS_VIZ_KIND: AdvancedVizKind = 'spatial_cells';

/** Rank column the server writes when the table has none of its own. */
const SYNTHETIC_RANK = '__depictio_rank';
/** Label of the one tile of a table without a section column. */
const SINGLE_SECTION = 'All cells';

/** The next power of two: a spec keyed on it survives a filter that changes the
 *  cell count by a little (a remount would drop the reader's brushes). */
function sizeBucket(total: number): number {
  if (!(total > 1)) return 1;
  return 2 ** Math.ceil(Math.log2(total));
}

/** Rough pixel aspect of the gallery inside a tile of `width` x `height`: the
 *  embedding takes its share of the width, the bar charts and their labels a
 *  fixed strip, the legend and padding a band of the height. Quantised, so a
 *  few pixels either way pick the same columns. */
function estimateGalleryAspect(width: number, height: number): number {
  const barsStrip = 300;
  const chrome = 110;
  const usableW = Math.max(120, width - barsStrip - 56);
  const galleryW = usableW * (2.1 / 3.1);
  const galleryH = Math.max(120, height - chrome);
  return Math.round((galleryW / galleryH) * 8) / 8;
}

const compactNumber = (n: number): string =>
  n >= 1_000_000 ? `${(n / 1_000_000).toFixed(n >= 10_000_000 ? 0 : 1)}M` : n >= 10_000 ? `${Math.round(n / 1000)}k` : String(n);

interface Reduction {
  /** Cells in the table (after the dashboard's other filters). */
  total: number;
  /** Cells on screen. */
  shown: number;
  /** The tile shows a sample, not every cell. */
  sampled: boolean;
}

interface IntervalSnapshotLike {
  active: boolean;
  intervals: { x?: readonly [number, number] | null; y?: readonly [number, number] | null };
}

interface SelectionLike {
  type: string;
  subscribe: (listener: (snapshot: IntervalSnapshotLike) => void, options?: { delivery?: 'change' | 'commit' }) => () => void;
  getValue?: () => IntervalSnapshotLike;
  clear: () => void;
}

interface LegendSelectionLike {
  subscribe: (listener: (snapshot: CategorySnapshotLike) => void) => () => void;
  setValue: (keys: string[][]) => void;
  clear: () => void;
}

/** Rows of the first Arrow stage: about one tenth of a MERFISH-scale table. */
const FIRST_STAGE_ROWS = 400_000;

const SpatialCellsGenomeSpyView: React.FC<SpatialCellsGenomeSpyViewProps> = ({
  metadata,
  filters,
  refreshTick,
  onFilterChange,
  onUnavailable,
}) => {
  const config = (metadata.config ?? {}) as SpatialCellsGenomeSpyConfig;
  const { colorScheme } = useMantineColorScheme();
  const theme = useMantineTheme();
  const isDark = colorScheme === 'dark';
  const scheme = isDark ? 'dark' : 'light';

  const xCol = config.x_col || 'x';
  const yCol = config.y_col || 'y';
  const sectionCol = config.section_col || config.sample_col || null;
  const embeddingX = config.embedding_x_col || null;
  const embeddingY = config.embedding_y_col || null;
  const hasEmbedding = Boolean(embeddingX && embeddingY);
  const categoryCols = useMemo(
    () => (config.category_cols?.length ? config.category_cols : config.category_col ? [config.category_col] : []),
    [config.category_cols, config.category_col],
  );
  const rankField = config.rank_col || SYNTHETIC_RANK;

  const selectionColumn = onFilterChange ? advancedVizSelectionColumn(metadata) : undefined;
  const filtersForFetch = useMemo(
    () => filtersForSelector(filters, metadata.index, 'scatter_selection', selectionColumn),
    [filters, metadata.index, selectionColumn],
  );
  const filterSig = JSON.stringify(filtersForFetch);
  const ownSelectionActive = hasOwnSelection(filters, metadata.index, 'scatter_selection');

  const requiredCols = useMemo(() => {
    // No cell id: nothing here reads it (the brush is a range, the tooltip
    // shows the categories), and a string per row is a third of the payload.
    const cols = [xCol, yCol, ...categoryCols];
    if (sectionCol) cols.push(sectionCol);
    if (hasEmbedding) cols.push(embeddingX as string, embeddingY as string);
    if (config.rank_col) cols.push(config.rank_col);
    return Array.from(new Set(cols));
  }, [xCol, yCol, sectionCol, hasEmbedding, embeddingX, embeddingY, config.rank_col, categoryCols.join('\u0000')]);

  // ---- Controls ---------------------------------------------------------------
  const [galleryColumns, setGalleryColumns] = usePersistedVizControl<number | null>(
    metadata,
    'gallery_columns',
    config.gallery_columns ?? null,
  );
  const [interactionMode, setInteractionMode] = useState<InteractionMode>(selectionColumn ? 'select' : 'pan');
  const selectEnabled = Boolean(selectionColumn);
  const mode: InteractionMode = interactionMode === 'select' && !selectEnabled ? 'pan' : interactionMode;

  // ---- The sample: layout facts and the fallback rows ---------------------------
  const [rows, setRows] = useState<ColumnarRows | null>(null);
  const [reduction, setReduction] = useState<Reduction | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!metadata.wf_id || !metadata.dc_id) {
      setError('Spatial cells: missing data binding');
      setLoading(false);
      return undefined;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    fetchAdvancedVizData({
      wfId: metadata.wf_id,
      dcId: metadata.dc_id,
      columns: requiredCols,
      filters: filtersForFetch,
      fullLoad: false,
      vizKind: SPATIAL_CELLS_VIZ_KIND,
      roles: { x: xCol, y: yCol },
    })
      .then((res) => {
        if (cancelled) return;
        const sample = sortedByRank(withShuffleRank(res.rows as ColumnarRows, rankField), rankField);
        const count = res.row_count ?? 0;
        setRows(sample);
        setReduction({ total: res.total_rows ?? count, shown: count, sampled: Boolean(res.sampled) });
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
  }, [metadata.wf_id, metadata.dc_id, JSON.stringify(requiredCols), filterSig, refreshTick, rankField]);

  // The gallery's pixel aspect, read once from the tile's box (a later resize
  // would remount the embed and refetch the cells): picks tiles per row so the
  // gallery fills its height with square tiles.
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [galleryAspect, setGalleryAspect] = useState<number | null>(null);
  useEffect(() => {
    const el = containerRef.current;
    if (galleryAspect !== null || !el) return undefined;
    const measure = () => {
      const { width, height } = el.getBoundingClientRect();
      if (width < 200 || height < 200) return false;
      setGalleryAspect(estimateGalleryAspect(width, height));
      return true;
    };
    if (measure() || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(() => {
      if (measure()) observer.disconnect();
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [galleryAspect, loading]);

  const facets: YearbookFacets | null = useMemo(
    () =>
      rows
        ? deriveFacets(
            rows,
            {
              x: xCol,
              y: yCol,
              section: sectionCol ?? '',
              categories: categoryCols,
              embeddingX: hasEmbedding ? embeddingX : null,
              embeddingY: hasEmbedding ? embeddingY : null,
            },
            galleryColumns,
            galleryAspect,
          )
        : null,
    [rows, xCol, yCol, sectionCol, categoryCols, galleryColumns, galleryAspect, hasEmbedding, embeddingX, embeddingY],
  );
  const facetsRef = useRef<YearbookFacets | null>(null);
  facetsRef.current = facets;
  const galleryAspectRef = useRef<number | null>(null);
  galleryAspectRef.current = galleryAspect;
  // The section column's values are numbers in the table: the brush's
  // expression compares them as numbers, not as text.
  const sectionsAreNumbers = useRef(false);
  sectionsAreNumbers.current = Boolean(sectionCol && rows && typeof rows[sectionCol]?.[0] === 'number');
  const facetsKey = facets ? facetsSignature(facets) : '';

  // ---- Colours: from the theme, never a literal ---------------------------------
  const themeColors = plotlyThemeColors(isDark, theme);
  const palette = resolveCategoricalPalette(theme, null, isDark);
  const pinned = usePinnedCategoryColors(categoryCols[0]);
  const paletteKey = palette.join(',');
  const pinnedKey = JSON.stringify(pinned ?? {});

  const total = reduction?.total ?? 0;
  const totalBucket = sizeBucket(total);

  const built = useMemo(() => {
    const f = facetsRef.current;
    if (!f || !f.sections.length) return null;
    const colourValues = categoryCols[0] ? (f.categories[categoryCols[0]] ?? []) : [];
    const colourMap = stableColorMap(colourValues, palette, pinned, scheme, plotOverflow(theme));
    const muted = semanticColor('other', scheme);
    const fields: YearbookFields = {
      x: xCol,
      y: yCol,
      section: sectionCol ?? '__section',
      embeddingX: hasEmbedding ? embeddingX : null,
      embeddingY: hasEmbedding ? embeddingY : null,
      categories: categoryCols,
      rank: rankField,
    };
    return buildYearbookSpec({
      fields,
      sections: sectionCol ? f.sections : [SINGLE_SECTION],
      origins: f.origins,
      tile: f.tile,
      galleryColumns: f.galleryColumns,
      total: totalBucket,
      colour: { domain: colourValues, range: colourValues.map((v) => colourMap.get(v)) },
      colors: {
        text: themeColors.textColor,
        grid: themeColors.gridColor,
        muted,
        accent: palette[0] ?? themeColors.textColor,
        baseline: muted,
      },
      sectionConstant: sectionCol ? null : SINGLE_SECTION,
      embeddingDomain: f.embedding,
      galleryAspect,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    facetsKey,
    galleryAspect,
    totalBucket,
    xCol,
    yCol,
    sectionCol,
    hasEmbedding,
    embeddingX,
    embeddingY,
    categoryCols.join('\u0000'),
    rankField,
    paletteKey,
    pinnedKey,
    scheme,
    themeColors.textColor,
    themeColors.gridColor,
  ]);

  // ---- The embed ----------------------------------------------------------------
  const glGranted = useWebglSlot(true);
  const backend = glGranted ? 'webgl' : 'canvas';
  const { api, error: embedError } = useGenomeSpy(containerRef, (built ?? null) as RootSpec | null, {
    backend,
    interactionMode: mode,
    dragHint: selectEnabled ? 'drag to select cells' : undefined,
  });

  useEffect(() => {
    if (embedError) onUnavailable?.(embedError);
  }, [embedError, onUnavailable]);

  // ---- Cells into the embed -------------------------------------------------------
  // The sample first (the tile is usable at once), then the whole table when
  // the Arrow route has it. A later render of the same embed keeps the better
  // data: the rows effect only runs for an embed that has none yet.
  const [arrowShown, setArrowShown] = useState<number | null>(null);
  const loadedForApi = useRef<{ api: unknown; sig: string } | null>(null);
  const dataSig = `${JSON.stringify(requiredCols)}|${filterSig}|${refreshTick ?? ''}`;

  useEffect(() => {
    if (!api || !rows || !reduction) return undefined;
    if (loadedForApi.current?.api === api && loadedForApi.current.sig === dataSig) return undefined;
    loadedForApi.current = { api, sig: dataSig };
    if (!setGenomeSpyRows(api, rowsToObjects(rows), YEARBOOK_DATASET)) return undefined;
    setArrowShown(null);
    try {
      const params = (api as unknown as { params: { get: (n: string) => { setValue: (v: number | string) => void } } })
        .params;
      const exact = Math.max(1, reduction.total);
      params.get('cellTotal').setValue(exact);
      params.get('cellTotalLabel').setValue(exact.toLocaleString('en-US'));
    } catch {
      // The spec keeps its bucketed total.
    }
    if (!reduction.sampled || !metadata.wf_id || !metadata.dc_id) return undefined;

    let cancelled = false;
    const controller = new AbortController();
    (async () => {
      // The table in two stages: a rank-ordered prefix (a uniform subset, what
      // the overview draws anyway) lands within seconds, the whole table
      // replaces it. A table the first stage already covers is one request.
      const stages = reduction.total > FIRST_STAGE_ROWS * 2 ? [FIRST_STAGE_ROWS, undefined] : [undefined];
      // The `minimal` entry registers no table formats: load the Arrow reader.
      await import('@genome-spy/core/data/formats/arrow.js');
      for (const headRows of stages) {
        const res = await fetchAdvancedVizDataArrow(
          {
            wfId: metadata.wf_id as string,
            dcId: metadata.dc_id as string,
            columns: requiredCols,
            filters: filtersForFetch,
            vizKind: SPATIAL_CELLS_VIZ_KIND,
            roles: { x: xCol, y: yCol },
            rankCol: rankField,
            headRows,
          },
          controller.signal,
        );
        if (!res || cancelled || !isGenomeSpyLive(api)) return;
        await api.datasets.load(YEARBOOK_DATASET, res.buffer, { type: 'arrow' });
        if (cancelled) return;
        setArrowShown(res.displayed);
      }
    })().catch((err: unknown) => {
      // The sample stays on screen: a failed stream is a smaller tile, not a broken one.
      if (!cancelled && !controller.signal.aborted) {
        console.warn('spatial_cells: Arrow load failed, keeping what is drawn', err);
      }
    });
    return () => {
      cancelled = true;
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, rows, reduction, dataSig]);

  // ---- A committed brush becomes a dashboard selection ---------------------------
  const [selectionNote, setSelectionNote] = useState<string | null>(null);
  const onFilterChangeRef = useRef(onFilterChange);
  onFilterChangeRef.current = onFilterChange;
  const publishedRef = useRef(false);
  const publishedColumnRef = useRef<string | null>(null);
  const brushesRef = useRef<Map<string, SelectionLike>>(new Map());

  useEffect(() => {
    if (!api || !selectionColumn) return undefined;
    const offs: Array<() => void> = [];
    const selections = new Map<string, SelectionLike>();
    brushesRef.current = selections;
    // Each brush is declared inside the unit view it is drawn on, so it is
    // reached through that view's handle, not the top-level namespace.
    const brushes: Array<[string, string]> = hasEmbedding
      ? [
          [EXPRESSION_BRUSH, EXPRESSION_VIEW],
          [TISSUE_BRUSH, TISSUE_VIEW],
        ]
      : [[TISSUE_BRUSH, TISSUE_VIEW]];
    for (const [name, view] of brushes) {
      try {
        const handle = api.views.get({ scope: [], view } as never);
        const sel = handle.params.getSelection(name) as unknown as SelectionLike;
        if (sel.type === 'interval') selections.set(name, sel);
      } catch (err) {
        console.warn(`spatial_cells: no "${name}" brush on the "${view}" view`, err);
      }
    }

    const snapshotOf = (name: string): IntervalSnapshotLike | null => {
      const sel = selections.get(name);
      const value = sel?.getValue?.();
      return value?.active ? value : null;
    };

    // A committed brush leaves as a rule (ranges plus an exact expression),
    // never as the cells inside it: nothing is read back from the canvas, so
    // the cost does not grow with the selection and no cap applies.
    const publish = () => {
      if (!isGenomeSpyLive(api)) return;
      const emit = onFilterChangeRef.current;
      if (!emit) return;
      const tissue = snapshotOf(TISSUE_BRUSH);
      const expression = hasEmbedding ? snapshotOf(EXPRESSION_BRUSH) : null;
      const clear = () => {
        if (publishedRef.current) {
          publishedRef.current = false;
          emit(advancedVizRangeSelectionFilter(metadata, publishedColumnRef.current ?? xCol, null));
        }
      };
      if (!tissue && !expression) {
        setSelectionNote(null);
        clear();
        return;
      }
      const f = facetsRef.current;
      if (!f) return;
      const sectionCount = sectionCol ? f.sections.length : 1;
      const selection = brushSelection({
        tissue: tissue ? { x: tissue.intervals.x ?? null, y: tissue.intervals.y ?? null } : null,
        expression: expression ? { x: expression.intervals.x ?? null, y: expression.intervals.y ?? null } : null,
        fields: { x: xCol, y: yCol, section: sectionCol, embeddingX, embeddingY },
        sections: f.sections,
        origins: f.origins,
        geometry: galleryGeometry(sectionCount, f.galleryColumns, f.tile, galleryAspectRef.current),
        sectionIsNumeric: sectionsAreNumbers.current,
      });
      if (!selection) {
        setSelectionNote(tissue || expression ? 'This brush reaches no section' : null);
        clear();
        return;
      }
      setSelectionNote(null);
      if (publishedRef.current && publishedColumnRef.current && publishedColumnRef.current !== selection.column) {
        // The brush moved to another column: take the old entry down first.
        emit(advancedVizRangeSelectionFilter(metadata, publishedColumnRef.current, null));
      }
      publishedRef.current = true;
      publishedColumnRef.current = selection.column;
      emit(advancedVizRangeSelectionFilter(metadata, selection.column, selection.range, selection.expr));
    };

    for (const sel of selections.values()) offs.push(sel.subscribe(publish, { delivery: 'commit' }));
    return () => {
      for (const off of offs) off();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, selectionColumn, hasEmbedding, embeddingX, embeddingY, xCol, yCol, sectionCol, metadata.index]);

  // ---- A legend click becomes a dashboard filter ---------------------------------
  // The colour column's picked types, both ways: a click publishes them (like
  // the brush, through `onFilterChange`), and the dashboard's filter drives the
  // legend back (reload with `#filters=`, chrome reset, a chip removed). The
  // tile's own fetch ignores them: every cell stays loaded, the bars and counts
  // narrow inside the flow, the other tiles through the filter.
  const colourColumn = categoryCols[0] ?? null;
  const focusWanted = useMemo(
    () => categoryFocusValues(filters, metadata.index),
    [filters, metadata.index],
  );
  const focusKey = focusWanted.join('\u0000');
  const legendRef = useRef<LegendSelectionLike | null>(null);
  const focusAppliedRef = useRef<string[]>([]);
  // Notifications caused by the dashboard setting the legend arrive within this window.
  const focusEchoUntilRef = useRef(0);

  useEffect(() => {
    if (!api || !selectionColumn || !colourColumn) return undefined;
    let off: (() => void) | null = null;
    try {
      const handle = api.views.get({ scope: [], view: LEGEND_VIEW } as never);
      const sel = handle.params.getSelection(TYPE_FOCUS) as unknown as LegendSelectionLike;
      legendRef.current = sel;
      focusAppliedRef.current = [];
      off = sel.subscribe((snapshot) => {
        const action = legendAction(focusAppliedRef.current, snapshot, Date.now() < focusEchoUntilRef.current);
        if (action.kind === 'clear') {
          sel.clear();
        } else if (action.kind === 'publish') {
          focusAppliedRef.current = action.values;
          onFilterChangeRef.current?.(advancedVizCategoryFocusFilter(metadata, colourColumn, action.values));
        }
      });
    } catch (err) {
      console.warn(`spatial_cells: no "${TYPE_FOCUS}" legend selection`, err);
    }
    return () => {
      off?.();
      legendRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, selectionColumn, colourColumn, metadata.index]);

  useEffect(() => {
    const sel = legendRef.current;
    if (!sel || !api || !isGenomeSpyLive(api)) return;
    const tuples = tuplesToApply(focusAppliedRef.current, focusWanted);
    if (!tuples) return;
    focusAppliedRef.current = focusWanted;
    focusEchoUntilRef.current = Date.now() + 300;
    try {
      if (tuples.length) sel.setValue(tuples);
      else sel.clear();
    } catch (err) {
      console.warn('spatial_cells: legend selection not set', err);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, focusKey]);

  // The dashboard dropped this tile's selection (a clear from the chrome, a
  // reset): empty the brushes so the canvas agrees.
  useEffect(() => {
    if (ownSelectionActive || !publishedRef.current || !api || !isGenomeSpyLive(api)) return;
    publishedRef.current = false;
    for (const sel of brushesRef.current.values()) {
      try {
        sel.clear();
      } catch {
        // The view is gone.
      }
    }
  }, [api, ownSelectionActive]);

  // ---- Chrome ---------------------------------------------------------------------
  const sectionCount = facets?.sections.length ?? 0;
  const shown = arrowShown ?? reduction?.shown ?? 0;
  const echo = useMemo(() => {
    if (!reduction) return undefined;
    const parts = [`${compactNumber(shown)} of ${compactNumber(reduction.total)} cells`];
    if (sectionCol) parts.push(`${sectionCount} sections`);
    return parts.join(' · ');
  }, [reduction, shown, sectionCol, sectionCount]);

  const primaryControls = (
    <VizControlGroup title="View">
      <InteractionModeSwitch value={mode} onChange={setInteractionMode} selectEnabled={selectEnabled} />
    </VizControlGroup>
  );
  const controls = sectionCol ? (
    <VizControlGroup title="Gallery">
      <VizNumberInput
        label="Tiles per row"
        value={galleryColumns ?? facets?.galleryColumns ?? ''}
        min={1}
        max={64}
        onChange={(v) => setGalleryColumns(typeof v === 'number' && v >= 1 ? Math.round(v) : null)}
      />
    </VizControlGroup>
  ) : undefined;

  return (
    <AdvancedVizFrame
      title={metadata.title || 'Spatial cells'}
      subtitle={(metadata as { description?: string; subtitle?: string }).description ||
        (metadata as { subtitle?: string }).subtitle}
      echo={echo}
      primaryControls={primaryControls}
      controls={controls}
      loading={loading}
      error={error ?? (embedError ? `GenomeSpy: ${embedError}` : null)}
      emptyMessage={rows && facets && facets.rowCount === 0 ? 'No cells with coordinates' : undefined}
    >
      <div style={{ width: '100%', height: '100%', position: 'relative' }}>
        <div
          ref={containerRef}
          className="depictio-spatialcells-genomespy"
          style={{ width: '100%', height: '100%', minHeight: 360, position: 'relative' }}
        />
        {selectionNote ? (
          <Text size="xs" c="dimmed" style={{ position: 'absolute', bottom: 4, left: 8 }}>
            {selectionNote}
          </Text>
        ) : null}
      </div>
    </AdvancedVizFrame>
  );
};

export default SpatialCellsGenomeSpyView;
