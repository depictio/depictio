import React, { useContext, useEffect, useMemo, useState } from 'react';
import {
  Badge,
  Text,
  useMantineColorScheme,
  useMantineTheme,
} from '@mantine/core';
import Plot from './LegendAwarePlot';

import {
  ComplexHeatmapResult,
  dispatchComplexHeatmap,
  fetchAdvancedVizData,
  fetchPolarsSchema,
  InteractiveFilter,
  pollComplexHeatmap,
  StoredMetadata,
} from '../../api';
import { columnCategoryColors, pinsForColumns } from '../../categoryColors';
import { useCategoryColorSource } from '../../hooks/useCategoryColors';
import AdvancedVizFrame from './AdvancedVizFrame';
import {
  VizControlGroup,
  VizFullRow,
  VizMultiSelect,
  VizSelect,
  VizSwitch,
} from './controls/VizControls';
import {
  annotationStripCategories,
  recolourAnnotationStrips,
  type Trace,
} from './heatmapAnnotationColors';
import { GroupColouringReportContext } from '../../groupReach';
import { GROUP_FILTER_INDEX_PREFIX } from '../../selectionGroups';
import type { GroupRenderState } from '../../selectionGroups';
import { InSplitPanelContext } from './AdvancedVizExtras';
import { namedColumns } from './namedColumns';
import { withRanksInOrder } from './phylo/view';
import { applyDataTheme, applyLayoutTheme } from './plotlyTheme';
import { inkStructure, recolourMissingCells, withSequentialScale } from './heatmapInk';
import {
  heatmapValueLabel,
  prettifyName,
  refineHeatmap,
  withTickInk,
} from './heatmapReadability';
import { DEFAULT_PALETTE_ID, PALETTES, PLOT_CHROME } from '../../palettes.generated';
import { usePersistedVizControl } from './usePersistedVizControl';
import { demandForPx } from './contentDemand';
import { heatmapDemandPx } from './heatmapDemand';

/** Column labels along the bottom, the title strip and the colourbar, none of
 *  which scale with the number of rows. */
const HEATMAP_CHROME_PX = 130;
/** The column dendrogram, drawn above the matrix when the columns cluster. */
const COL_DENDROGRAM_PX = 70;
/** One column-annotation strip. */
const ANNOTATION_BAND_PX = 22;

type ClusterMethod = 'ward' | 'single' | 'complete' | 'average';
type ClusterMetric = 'euclidean' | 'correlation' | 'cosine';

interface ComplexHeatmapConfig {
  /** Deprecated/unused: data comes from the component's resolved dc_id
   *  (metadata.dc_id), not these fields. Optional for back-compat. */
  matrix_wf_id?: string;
  matrix_dc_id?: string;
  index_column: string;
  value_columns?: string[] | null;
  /** Regex naming the value columns, for a matrix with one column per sample of
   *  the run. The worker resolves it against the frame's numeric columns;
   *  mutually exclusive with value_columns. */
  value_columns_pattern?: string | null;
  row_annotation_cols?: string[];
  /** Per-column categorical annotations rendered as a top strip.
   *  Shape: ``{annotation_name: {column_label: category_value}}``.
   *  Aligned to value_columns order server-side. */
  col_annotations?: Record<string, Record<string, string>> | null;
  /** Columns of the linked metadata DC to draw as a top strip. The server
   *  resolves which DC that is from the project's declared links, keeping only
   *  a source marked `metatype: Metadata`, so the component names columns and
   *  never a data collection. Empty (the default) resolves nothing. */
  col_annotation_cols?: string[];
  /** Which linked metadata DC `col_annotation_cols` reads from, for a matrix
   *  linked to more than one. Only consulted when `col_annotation_cols` is
   *  non-empty. */
  annotation_source_dc_tag?: string | null;
  /** Optional palette overrides for the col-annotation track. Shape:
   *  ``{annotation_name: {category_value: hex}}``. Lets dashboards pin
   *  domain colours (e.g. habitat → Set1) across PCoA / UpSet / heatmap. */
  col_annotation_colors?: Record<string, Record<string, string>> | null;
  cluster_rows?: boolean;
  cluster_cols?: boolean;
  cluster_method?: 'ward' | 'single' | 'complete' | 'average';
  cluster_metric?: 'euclidean' | 'correlation' | 'cosine';
  /** Per-axis overrides of the shared method / distance. Null or absent keeps
   *  the shared value, so a heatmap saved before them clusters as it did. */
  row_cluster_method?: ClusterMethod | null;
  row_cluster_metric?: ClusterMetric | null;
  col_cluster_method?: ClusterMethod | null;
  col_cluster_metric?: ClusterMetric | null;
  /** Long-format input: the table holds one line per (row, column) pair and
   *  the worker pivots it to a matrix before clustering. Needs the row and
   *  column columns; the value column is optional with `count`. */
  long_row_column?: string | null;
  long_col_column?: string | null;
  long_value_column?: string | null;
  long_aggregation?: 'mean' | 'sum' | 'count' | 'first';
  normalize?: 'none' | 'row_z' | 'col_z' | 'log1p';
  colorscale?: string | null;
  /** Shortest a row may be drawn (px) when the tile asks the grid for height.
   *  Unset: 12, with a 320 px floor on the matrix (see heatmapDemand.ts). */
  min_cell_px?: number | null;
  /** Most grid rows the tile may ask for. Default: the advanced_viz ceiling. */
  max_rows?: number | null;
}

interface Props {
  metadata: StoredMetadata & { viz_kind?: string; config?: ComplexHeatmapConfig };
  filters: InteractiveFilter[];
  refreshTick?: number;
  /** The dashboard's groups (an analysis grouping, or the runs of "What's
   *  new"): drawn as one more column strip, the matrix itself untouched. */
  groupRender?: GroupRenderState;
}

/** The column strip the groups are drawn as. A clustered matrix cut per group
 *  would cluster each cut on its own, so the groups annotate the columns
 *  instead, in the groups' colours. */
const GROUP_STRIP = 'Group';

const CLUSTER_METHODS: { value: ClusterMethod; label: string }[] = [
  { value: 'ward', label: 'Ward' },
  { value: 'single', label: 'Single' },
  { value: 'complete', label: 'Complete' },
  { value: 'average', label: 'Average' },
];
const CLUSTER_METRICS: { value: ClusterMetric; label: string }[] = [
  { value: 'euclidean', label: 'Euclidean' },
  { value: 'correlation', label: 'Correlation' },
  { value: 'cosine', label: 'Cosine' },
];

/** The select value standing for "no override: use the shared choice". */
const SAME_AS_SHARED = 'shared';
/** A per-axis select's value as the config stores it: null for the shared one. */
const axisChoice = <T extends string>(v: string | null): T | null =>
  v && v !== SAME_AS_SHARED ? (v as T) : null;

/** Index prefix of the constraints a split panel adds to the dashboard's
 *  filters (see `valueConstraint` in splitPanels.ts). */
const PANEL_CONSTRAINT_PREFIX = `${GROUP_FILTER_INDEX_PREFIX}panel:`;

/** The filters a split panel shares with its siblings: everything but the
 *  panel's own constraints. */
function withoutPanelConstraints(filters: InteractiveFilter[]): InteractiveFilter[] {
  return filters.filter((f) => !String(f.index ?? '').startsWith(PANEL_CONSTRAINT_PREFIX));
}

/** The figure's layout for a split panel: no tick labels, no legend, thin
 *  margins. At panel size the row and column names cannot be read, and they,
 *  the strip legend and the margins together left Plotly no room to draw
 *  ("Something went wrong with axis scaling"). Hover still names every cell,
 *  and the panel's title names its group. */
function withoutTickLabels(layout: unknown): Record<string, unknown> {
  const out: Record<string, unknown> = {
    ...((layout as Record<string, unknown>) ?? {}),
    showlegend: false,
    margin: { l: 8, r: 8, t: 8, b: 8 },
  };
  for (const [key, axis] of Object.entries(out)) {
    if (/^[xy]axis\d*$/.test(key) && axis && typeof axis === 'object') {
      out[key] = { ...(axis as Record<string, unknown>), showticklabels: false, automargin: false };
    }
  }
  return out;
}

const ComplexHeatmapRenderer: React.FC<Props> = ({ metadata, filters, refreshTick, groupRender }) => {
  const config = (metadata.config || {}) as ComplexHeatmapConfig;
  const { colorScheme } = useMantineColorScheme();
  const theme = useMantineTheme();
  const isDark = colorScheme === 'dark';

  // Tier-2 controls — change any of these and a new Celery task is
  // dispatched (cache-keyed so repeats are instant).
  // null: the author set nothing, and the worker decides (on, except for an
  // ordered axis of a long list such as years, which keeps its own order).
  const [clusterRows, setClusterRows] = usePersistedVizControl<boolean | null>(
    metadata,
    'cluster_rows',
    null,
  );
  const [clusterCols, setClusterCols] = usePersistedVizControl<boolean | null>(
    metadata,
    'cluster_cols',
    null,
  );
  // Which axes the worker clustered in the end, for the switches and the room
  // the dendrograms take while the author's own choice is unset.
  const [drawnClustering, setDrawnClustering] = useState<{ rows: boolean; cols: boolean } | null>(
    null,
  );
  const clusterRowsOn = clusterRows ?? drawnClustering?.rows ?? true;
  const clusterColsOn = clusterCols ?? drawnClustering?.cols ?? true;
  const [normalize, setNormalize] = usePersistedVizControl<
    NonNullable<ComplexHeatmapConfig['normalize']>
  >(metadata, 'normalize', 'none');
  const [clusterMethod, setClusterMethod] = usePersistedVizControl<
    NonNullable<ComplexHeatmapConfig['cluster_method']>
  >(metadata, 'cluster_method', 'ward');
  const [clusterMetric, setClusterMetric] = usePersistedVizControl<
    NonNullable<ComplexHeatmapConfig['cluster_metric']>
  >(metadata, 'cluster_metric', 'euclidean');
  // Per-axis choices: null means "same as the shared one" (the default).
  const [rowClusterMethod, setRowClusterMethod] = usePersistedVizControl<ClusterMethod | null>(
    metadata,
    'row_cluster_method',
    null,
  );
  const [rowClusterMetric, setRowClusterMetric] = usePersistedVizControl<ClusterMetric | null>(
    metadata,
    'row_cluster_metric',
    null,
  );
  const [colClusterMethod, setColClusterMethod] = usePersistedVizControl<ClusterMethod | null>(
    metadata,
    'col_cluster_method',
    null,
  );
  const [colClusterMetric, setColClusterMetric] = usePersistedVizControl<ClusterMetric | null>(
    metadata,
    'col_cluster_metric',
    null,
  );
  // Editable in the popover but deliberately not persisted through the Tier-2
  // channel: this is a column binding, and bindings are owned by the builder's
  // mapping. Routed through the override channel it would be stripped as
  // role-derived on the way to the saved blob, so the write would look accepted
  // and then vanish.
  const [rowAnnotationCols, setRowAnnotationCols] = useState<string[]>(
    config.row_annotation_cols ?? [],
  );
  // Column strips, same non-persisted reasoning as the row bindings above. The
  // options are not a column subset of this DC but of the linked metadata one,
  // so unlike `annotationOptions` they cannot be derived from the schema here:
  // the server resolves the link and reports them back with the figure.
  const [colAnnotationCols, setColAnnotationCols] = useState<string[]>(
    config.col_annotation_cols ?? [],
  );

  // The dashboard pins of the strip columns, sent so the server keeps the slots
  // they hold free and folds the rest of the tail into Other (a pinned colour is
  // never repeated by an unpinned value).
  const pinSource = useCategoryColorSource();
  const annotationPins = useMemo(() => pinsForColumns(pinSource, [...rowAnnotationCols, ...colAnnotationCols]), [pinSource, JSON.stringify([...rowAnnotationCols, ...colAnnotationCols])]);
  const annotationPinsKey = JSON.stringify(annotationPins);
  const [colAnnotationOptions, setColAnnotationOptions] = useState<string[]>([]);
  const [colAnnotationConstant, setColAnnotationConstant] = useState<string[]>([]);
  const [schema, setSchema] = useState<Record<string, string> | null>(null);

  const [figure, setFigure] = useState<ComplexHeatmapResult['figure'] | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [computeStatus, setComputeStatus] = useState<string | null>(null);
  const [computeMs, setComputeMs] = useState<number | null>(null);
  const [dims, setDims] = useState<{ rows: number; cols: number } | null>(null);

  // Each column the groups name, by its group (the first group wins, as on the
  // server), and each group's colour.
  const inSplit = useContext(InSplitPanelContext);
  const groupStrip = useMemo(() => {
    if (inSplit || !groupRender?.colorByGroup) return null;
    const groups = groupRender.groups.filter((g) => g.values.length > 0);
    if (groups.length === 0) return null;
    const byColumn: Record<string, string> = {};
    for (const g of groups) {
      for (const v of g.values) if (!(String(v) in byColumn)) byColumn[String(v)] = g.name;
    }
    const colours: Record<string, string> = {};
    for (const g of groups) colours[g.name] = g.color;
    return { byColumn, colours };
  }, [inSplit, groupRender]);
  const groupColumns = groupStrip ? JSON.stringify(groupStrip.byColumn) : null;

  // Sample of the underlying matrix powering the Show-data popover.
  const [dataRows, setDataRows] = useState<Record<string, unknown[]> | null>(null);
  // The value columns the worker drew. A sample group never narrows the rows of
  // a feature-by-sample matrix, only its columns, so a split panel's sample can
  // only be told from its siblings' by these.
  const [drawnColumns, setDrawnColumns] = useState<string[] | null>(null);

  useEffect(() => {
    if (!metadata.wf_id || !metadata.dc_id) {
      setError('ComplexHeatmap: missing data binding');
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    setComputeStatus('Building heatmap…');
    setComputeMs(null);
    setDrawnColumns(null);

    const payload = {
      wf_id: metadata.wf_id,
      dc_id: metadata.dc_id,
      index_column: config.index_column,
      value_columns: config.value_columns ?? null,
      // Sent only when set: the cache key hashes the whole payload, so an
      // always-present null would recompute every heatmap cached before it.
      ...(config.value_columns_pattern ? { value_columns_pattern: config.value_columns_pattern } : {}),
      row_annotation_cols: rowAnnotationCols,
      // The groups' strip only when there are groups: the payload, and so the
      // cache key, of a heatmap drawn without them stays what it was.
      col_annotations: groupStrip
        ? { ...(config.col_annotations ?? {}), [GROUP_STRIP]: groupStrip.byColumn }
        : (config.col_annotations ?? null),
      col_annotation_cols: colAnnotationCols,
      annotation_source_dc_tag: config.annotation_source_dc_tag ?? null,
      col_annotation_colors: config.col_annotation_colors ?? null,
      ...(annotationPins ? { category_colors: annotationPins } : {}),
      // Sent only when chosen, so a heatmap nobody touched keeps its cache key
      // and the worker keeps the say on an ordered axis.
      ...(clusterRows != null ? { cluster_rows: clusterRows } : {}),
      ...(clusterCols != null ? { cluster_cols: clusterCols } : {}),
      cluster_method: clusterMethod,
      cluster_metric: clusterMetric,
      // Per-axis overrides and the long-format mapping ride along only when
      // set: the cache key hashes the whole payload, so an always-present null
      // would recompute every heatmap cached before these existed.
      ...(rowClusterMethod ? { row_cluster_method: rowClusterMethod } : {}),
      ...(rowClusterMetric ? { row_cluster_metric: rowClusterMetric } : {}),
      ...(colClusterMethod ? { col_cluster_method: colClusterMethod } : {}),
      ...(colClusterMetric ? { col_cluster_metric: colClusterMetric } : {}),
      ...(config.long_row_column && config.long_col_column
        ? {
            long_row_column: config.long_row_column,
            long_col_column: config.long_col_column,
            ...(config.long_value_column ? { long_value_column: config.long_value_column } : {}),
            long_aggregation: config.long_aggregation ?? 'mean',
          }
        : {}),
      normalize,
      colorscale: config.colorscale ?? null,
      filter_metadata: filters,
      // A panel of a split reads against the whole view: the worker clusters
      // the rows and sets the colour range once on the filters the panels have
      // in common, so the panels share one row order and one scale.
      ...(inSplit ? { shared_from_filters: withoutPanelConstraints(filters) } : {}),
    };

    let pollTimer: ReturnType<typeof setTimeout> | undefined;
    const accept = (result: ComplexHeatmapResult) => {
      if (cancelled) return;
      setFigure(result.figure);
      setDims({ rows: result.row_count, cols: result.col_count });
      setDrawnClustering(
        typeof result.cluster_rows === 'boolean' && typeof result.cluster_cols === 'boolean'
          ? { rows: result.cluster_rows, cols: result.cluster_cols }
          : null,
      );
      setDrawnColumns(result.columns ?? []);
      setColAnnotationOptions(result.available_col_annotations ?? []);
      setColAnnotationConstant(result.constant_col_annotations ?? []);
      setComputeMs(result.compute_ms ?? null);
      setComputeStatus(null);
      setLoading(false);
    };

    dispatchComplexHeatmap(payload)
      .then((job) => {
        if (cancelled) return;
        if (job.status === 'done' && job.result) {
          accept(job.result);
          return;
        }
        if (job.status === 'failed') {
          setError(job.error || 'Compute task failed');
          setLoading(false);
          return;
        }
        const tick = async () => {
          if (cancelled) return;
          try {
            const status = await pollComplexHeatmap(job.job_id);
            if (cancelled) return;
            if (status.status === 'done' && status.result) accept(status.result);
            else if (status.status === 'failed') {
              setError(status.error || 'Compute task failed');
              setLoading(false);
            } else pollTimer = setTimeout(tick, 1500);
          } catch (err) {
            if (!cancelled) {
              setError(err instanceof Error ? err.message : String(err));
              setLoading(false);
            }
          }
        };
        pollTimer = setTimeout(tick, 800);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : String(err));
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
      if (pollTimer) clearTimeout(pollTimer);
    };
  }, [
    metadata.wf_id,
    metadata.dc_id,
    JSON.stringify(filters),
    refreshTick,
    clusterRows,
    clusterCols,
    normalize,
    clusterMethod,
    clusterMetric,
    rowClusterMethod,
    rowClusterMetric,
    colClusterMethod,
    colClusterMetric,
    config.long_row_column,
    config.long_col_column,
    config.long_value_column,
    config.long_aggregation,
    config.index_column,
    JSON.stringify(config.value_columns),
    config.value_columns_pattern,
    JSON.stringify(rowAnnotationCols),
    JSON.stringify(colAnnotationCols),
    groupColumns,
    annotationPinsKey,
    inSplit,
  ]);

  // The annotation strips wear the dashboard's colours for their column (a
  // condition is the colour here it is on every other tile); the component's
  // own `col_annotation_colors`, which the server already drew, win per value.
  const categorySource = useCategoryColorSource();
  const plotData = useMemo(() => {
    if (!figure) return null;
    const ownColours = config.col_annotation_colors;
    const recoloured = recolourAnnotationStrips(figure.data as Trace[], (strip) =>
      strip === GROUP_STRIP && groupStrip
        ? groupStrip.colours
        : columnCategoryColors(categorySource, strip, ownColours?.[strip]),
    );
    const chrome = PLOT_CHROME[isDark ? 'dark' : 'light'];
    // No-data cells in the scheme's neutral border grey: off both ends of
    // either ramp (light runs light = low, dark runs light = high).
    const inked = recolourMissingCells(inkStructure(recoloured, chrome.muted), chrome.hover_border);
    // Cells on their own scale have no midpoint: the shared sequential ramp,
    // unless the component names a scale or z-scores the cells (which do).
    const onOwnScale = normalize === 'none' || normalize === 'log1p';
    const scaled =
      !config.colorscale && onOwnScale
        ? withSequentialScale(inked, PALETTES[DEFAULT_PALETTE_ID].sequential[isDark ? 'dark' : 'light'])
        : inked;
    return scaled;
  }, [figure, categorySource, config.col_annotation_colors, config.colorscale, normalize, isDark, groupStrip]);

  // The plot's container, measured in steps so a drag-resize does not rebuild
  // the figure on every pixel: how much room a cell has decides its label size
  // and whether its value is written in it.
  const [plotEl, setPlotEl] = useState<HTMLElement | null>(null);
  const [box, setBox] = useState<{ width: number; height: number } | null>(null);
  useEffect(() => {
    if (!plotEl) return undefined;
    const measure = () => {
      const { width, height } = plotEl.getBoundingClientRect();
      setBox(width > 0 && height > 0 ? { width, height } : null);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(plotEl);
    return () => observer.disconnect();
  }, [plotEl]);
  const plotSize = useMemo(
    () => (box ? { width: Math.round(box.width / 16) * 16, height: Math.round(box.height / 16) * 16 } : null),
    [box],
  );
  const isLong = Boolean(config.long_row_column && config.long_col_column);
  const refined = useMemo(() => {
    if (!figure || !plotData) return null;
    const layout = figure.layout as Record<string, unknown>;
    if (inSplit) return { data: plotData, layout };
    const chrome = PLOT_CHROME;
    return refineHeatmap(plotData as Trace[], layout, {
      rowTitle: prettifyName(isLong ? config.long_row_column : config.index_column) || null,
      colTitle: isLong ? prettifyName(config.long_col_column) : null,
      valueLabel: heatmapValueLabel(
        isLong ? config.long_value_column : null,
        isLong ? config.long_aggregation : null,
        normalize,
      ),
      valueName: isLong ? config.long_value_column : null,
      normalize,
      size: plotSize,
      inkOnLightCell: chrome.light.text,
      inkOnDarkCell: chrome.dark.text,
    });
  }, [
    figure,
    plotData,
    inSplit,
    isLong,
    config.long_row_column,
    config.long_col_column,
    config.long_value_column,
    config.long_aggregation,
    config.index_column,
    normalize,
    plotSize,
  ]);
  const plotLayout = useMemo(() => {
    if (!figure) return null;
    const base = inSplit
      ? withoutTickLabels(figure.layout)
      : ((refined?.layout ?? figure.layout) as Record<string, unknown>);
    const themed = applyLayoutTheme(
      { ...base, width: undefined, height: undefined, autosize: true },
      isDark,
      theme,
    );
    return inSplit ? themed : withTickInk(themed, refined?.axes, PLOT_CHROME[isDark ? 'dark' : 'light'].text);
  }, [figure, refined, inSplit, isDark, theme]);
  const themedData = useMemo(
    () => (refined ? applyDataTheme(refined.data, isDark, theme) : null),
    [refined, isDark, theme],
  );

  // Whether the groups reached the columns, for the dispatch's "not grouped"
  // badge: the server leaves out a strip with fewer than two values.
  const reportColouring = useContext(GroupColouringReportContext);
  const groupMatched = useMemo(() => {
    if (!groupStrip || !figure) return null;
    return annotationStripCategories(figure.data as Trace[]).has(GROUP_STRIP);
  }, [groupStrip, figure]);
  useEffect(() => {
    if (!reportColouring || groupMatched === null) return;
    reportColouring(groupMatched);
    return () => reportColouring(null);
  }, [reportColouring, groupMatched]);

  // Fetch the column schema once so the MultiSelect knows what's available.
  useEffect(() => {
    if (!metadata.dc_id) return;
    let cancelled = false;
    fetchPolarsSchema(metadata.dc_id)
      .then((s) => {
        if (!cancelled) setSchema(s);
      })
      .catch(() => {
        /* schema is best-effort — fall back to config-only options */
      });
    return () => {
      cancelled = true;
    };
  }, [metadata.dc_id]);

  const valueColumns = useMemo(
    () => namedColumns(config.value_columns, config.value_columns_pattern, schema),
    [config.value_columns, config.value_columns_pattern, schema],
  );

  const annotationOptions = useMemo(() => {
    // The axes of a long list are not per-row categories (the worker drops them).
    const valueSet = new Set([
      ...valueColumns,
      ...(config.long_row_column && config.long_col_column
        ? [config.long_row_column, config.long_col_column, config.long_value_column]
        : []),
    ]);
    const opts: string[] = [];
    if (schema) {
      for (const col of Object.keys(schema)) {
        if (col === config.index_column) continue;
        if (valueSet.has(col)) continue;
        opts.push(col);
      }
    }
    // Always include current selections even if schema-fetch failed.
    for (const c of rowAnnotationCols) if (!opts.includes(c)) opts.push(c);
    return withRanksInOrder(opts);
  }, [
    schema,
    config.index_column,
    valueColumns,
    rowAnnotationCols,
    config.long_row_column,
    config.long_col_column,
    config.long_value_column,
  ]);

  // What the column-annotation picker shows selected: the requested columns
  // that the server could actually paint. A template names the fields worth
  // annotating for the pipeline (`read_type`, `strandedness`), and any given
  // cohort leaves some of them constant. Showing those as selected pills would
  // claim strips that are not on the chart, so the control reflects the figure
  // and the greyed-out options below explain the difference.
  const drawnColAnnotations = useMemo(
    () => colAnnotationCols.filter((c) => colAnnotationOptions.includes(c)),
    [colAnnotationCols, colAnnotationOptions],
  );

  // The rows the server actually painted, at the shortest cell still worth
  // calling a band, plus the bands that sit above them: the column dendrogram
  // when the columns cluster, and one strip per drawn annotation. Row
  // annotations are a right-side strip and cost no height.
  const drawnRows = dims?.rows ?? 0;
  // `min_cell_px` unset: the shortest readable row, with a floor on the matrix
  // so a small one (a 12-run correlation) does not shrink to a strip.
  const minCellPx = config.min_cell_px;
  const maxRows = config.max_rows;
  const bandsPx =
    (clusterColsOn ? COL_DENDROGRAM_PX : 0) + drawnColAnnotations.length * ANNOTATION_BAND_PX;
  const contentDemand = useMemo(
    () =>
      demandForPx(heatmapDemandPx(drawnRows, HEATMAP_CHROME_PX + bandsPx, minCellPx), {
        max: maxRows ?? undefined,
      }),
    [drawnRows, bandsPx, minCellPx, maxRows],
  );

  const colAnnotationData = useMemo(
    () => [
      ...colAnnotationOptions.map((value) => ({ value, label: value })),
      ...colAnnotationConstant.map((value) => ({
        value,
        label: `${value} (one value here)`,
        disabled: true,
      })),
    ],
    [colAnnotationOptions, colAnnotationConstant],
  );

  // Best-effort fetch of a small data sample (max 200 rows) for the
  // Show-data popover — separate from the heatmap dispatch.
  // In a split panel the sample is of the columns the worker drew, and it waits
  // for them: the split compares what its panels publish to tell whether the
  // grouping said anything, and the configured columns are the same on every
  // panel, so publishing them first would cancel the split.
  // A long list has no row-id column and its drawn columns are values of the
  // column column, not columns of the table: the sample is of its own lines.
  const longCols = useMemo(
    () =>
      config.long_row_column && config.long_col_column
        ? [config.long_row_column, config.long_col_column, config.long_value_column].filter(
            (c): c is string => Boolean(c),
          )
        : null,
    [config.long_row_column, config.long_col_column, config.long_value_column],
  );
  const previewCols = useMemo(
    () =>
      longCols ?? [
        config.index_column,
        ...(inSplit && drawnColumns && drawnColumns.length > 0 ? drawnColumns : valueColumns).slice(
          0,
          12,
        ),
      ],
    [longCols, config.index_column, valueColumns, inSplit, drawnColumns],
  );
  const previewReady = !inSplit || drawnColumns !== null;
  useEffect(() => {
    if (!previewReady) {
      setDataRows(null);
      return;
    }
    if (!metadata.wf_id || !metadata.dc_id || previewCols.length < 1) return;
    let cancelled = false;
    fetchAdvancedVizData({
      wfId: metadata.wf_id,
      dcId: metadata.dc_id,
      columns: previewCols,
      filters,
      limitRows: 200,
      vizKind: 'complex_heatmap',
    })
      .then((res) => {
        if (!cancelled) setDataRows(res.rows);
      })
      .catch(() => {
        /* preview is best-effort */
      });
    return () => {
      cancelled = true;
    };
  }, [metadata.wf_id, metadata.dc_id, JSON.stringify(previewCols), JSON.stringify(filters), refreshTick, previewReady]);

  // Memo the controls JSX so its reference is stable across renders.
  // AdvancedVizFrame publishes `controls` up to a parent state via useEffect;
  // a fresh JSX reference on every render would refire the publish effect →
  // setState → re-render → fresh JSX → loop (manifested as React's
  // "Maximum update depth exceeded" warning).
  // Encoding tier: normalisation and the two clustering choices decide what
  // the matrix *is*, each of them re-runs the Celery build. The annotation
  // tracks and the build status describe the same matrix, so they stay behind
  // the icon.
  const primaryControls = useMemo(
    () => (
      <>
        <VizControlGroup title="Values">
          <VizSelect
            label="Normalisation"
            value={normalize}
            onChange={(v) => v && setNormalize(v as typeof normalize)}
            data={[
              { value: 'none', label: 'None' },
              { value: 'row_z', label: 'Row z-score' },
              { value: 'col_z', label: 'Column z-score' },
              { value: 'log1p', label: 'log1p' },
            ]}
          />
        </VizControlGroup>
        <VizControlGroup title="Clustering">
          <VizSelect
            label="Clustering method"
            value={clusterMethod}
            onChange={(v) => v && setClusterMethod(v as typeof clusterMethod)}
            data={CLUSTER_METHODS}
          />
          <VizSelect
            label="Distance"
            value={clusterMetric}
            onChange={(v) => v && setClusterMetric(v as typeof clusterMetric)}
            data={CLUSTER_METRICS}
          />
          <VizSwitch
            checked={clusterRowsOn}
            onChange={(e) => setClusterRows(e.currentTarget.checked)}
            label="Cluster rows"
          />
          <VizSwitch
            checked={clusterColsOn}
            onChange={(e) => setClusterCols(e.currentTarget.checked)}
            label="Cluster columns"
          />
        </VizControlGroup>
        <VizControlGroup title="Per-axis clustering">
          <VizSelect
            label="Row method"
            value={rowClusterMethod ?? SAME_AS_SHARED}
            onChange={(v) => setRowClusterMethod(axisChoice<ClusterMethod>(v))}
            data={[{ value: SAME_AS_SHARED, label: 'Same as above' }, ...CLUSTER_METHODS]}
            disabled={!clusterRowsOn}
          />
          <VizSelect
            label="Row distance"
            value={rowClusterMetric ?? SAME_AS_SHARED}
            onChange={(v) => setRowClusterMetric(axisChoice<ClusterMetric>(v))}
            data={[{ value: SAME_AS_SHARED, label: 'Same as above' }, ...CLUSTER_METRICS]}
            disabled={!clusterRowsOn}
          />
          <VizSelect
            label="Column method"
            value={colClusterMethod ?? SAME_AS_SHARED}
            onChange={(v) => setColClusterMethod(axisChoice<ClusterMethod>(v))}
            data={[{ value: SAME_AS_SHARED, label: 'Same as above' }, ...CLUSTER_METHODS]}
            disabled={!clusterColsOn}
          />
          <VizSelect
            label="Column distance"
            value={colClusterMetric ?? SAME_AS_SHARED}
            onChange={(v) => setColClusterMetric(axisChoice<ClusterMetric>(v))}
            data={[{ value: SAME_AS_SHARED, label: 'Same as above' }, ...CLUSTER_METRICS]}
            disabled={!clusterColsOn}
          />
        </VizControlGroup>
      </>
    ),
    [
      normalize,
      clusterMethod,
      clusterMetric,
      rowClusterMethod,
      rowClusterMetric,
      colClusterMethod,
      colClusterMetric,
      clusterRowsOn,
      clusterColsOn,
    ],
  );

  const controls = useMemo(
    () => (
      <>
        <VizControlGroup title="Annotations">
          <VizMultiSelect
            label="Row annotations"
            description="Metadata columns drawn as side tracks (categorical auto-coloured, numeric → bar)"
            value={rowAnnotationCols}
            onChange={setRowAnnotationCols}
            data={annotationOptions}
            placeholder={annotationOptions.length === 0 ? 'No DC columns loaded yet' : 'Pick columns'}
            searchable
            clearable
          />
          {colAnnotationData.length > 0 ? (
            <VizMultiSelect
              label="Column annotations"
              description="Sample metadata drawn as strips above the columns"
              value={drawnColAnnotations}
              onChange={setColAnnotationCols}
              data={colAnnotationData}
              placeholder={drawnColAnnotations.length === 0 ? 'Pick columns' : ''}
              searchable
              clearable
            />
          ) : null}
          {computeStatus ? (
            <VizFullRow>
              <Badge size="sm" color="grape" variant="light" radius="sm" fullWidth>
                {computeStatus}
              </Badge>
            </VizFullRow>
          ) : null}
          {computeMs != null && !computeStatus ? (
            <VizFullRow>
              <Text size="xs" c="dimmed">
                Built in {computeMs} ms ({dims?.rows ?? '?'} rows × {dims?.cols ?? '?'} cols)
              </Text>
            </VizFullRow>
          ) : null}
        </VizControlGroup>
      </>
    ),
    [
      rowAnnotationCols,
      annotationOptions,
      drawnColAnnotations,
      colAnnotationData,
      computeStatus,
      computeMs,
      dims,
    ],
  );

  return (
    <AdvancedVizFrame
      title={metadata.title || 'ComplexHeatmap'}
      subtitle={(metadata as any).description || (metadata as any).subtitle}
      primaryControls={primaryControls}
      controls={controls}
      contentDemand={contentDemand}
      loading={loading}
      error={error}
      emptyMessage={undefined}
      empty={dims != null && (dims.rows === 0 || dims.cols === 0)}
      dataRows={dataRows ?? undefined}
      dataColumns={previewCols}
      // The matrix as drawn. Without it the frame echoes the 200-row sample the
      // data popover holds, which reads as if the table had 200 rows.
      echo={dims ? `${dims.rows.toLocaleString()} rows \u00d7 ${dims.cols.toLocaleString()} columns` : undefined}
    >
      {figure ? (
        <div style={{ width: '100%', height: '100%' }}>
        <Plot
          data={(themedData ?? []) as any}
          // plotly-complexheatmap bakes an explicit width/height into its
          // figure layout (sized for its own jupyter/standalone use case);
          // strip them so the chart fills the chrome panel responsively.
          // applyLayoutTheme retints every axis / colorbar / legend / title
          // baked at server-render time so the dark/light flip is total.
          layout={plotLayout as any}
          useResizeHandler
          style={{ width: '100%', height: '100%' }}
          config={{ displaylogo: false, responsive: true } as any}
          onInitialized={(_figure: unknown, graphDiv: HTMLElement) => setPlotEl(graphDiv)}
        />
        </div>
      ) : null}
    </AdvancedVizFrame>
  );
};

export default ComplexHeatmapRenderer;
