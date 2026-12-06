import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Badge,
  Text,
  useMantineColorScheme,
  useMantineTheme,
} from '@mantine/core';
import Plot from './LegendAwarePlot';
import {
  VizControlGroup,
  VizFullRow,
  VizMultiSelect,
  VizNumberInput,
  VizSegmented,
  VizSlider,
  VizSwitch,
} from './controls/VizControls';

import {
  InteractiveFilter,
  SankeyResult,
  StoredMetadata,
  dispatchSankey,
  pollSankey,
} from '../../api';
import { plotOverflow, resolveCategoricalPalette, stableColorMap, TAB10_PALETTE } from '../../colors';
import { useCategoryColorSource, useCategoryPalette } from '../../hooks/useCategoryColors';
import AdvancedVizFrame from './AdvancedVizFrame';
import {
  isLossLabel,
  isUnassigned,
  lineageIsOneHue,
  lineageShade,
  remainderColour,
  unassignedGrey,
} from './hierarchyColors';
import { pinnedPalette } from './phylo/palette';
import { laterStepPins } from './sankeyPins';
import { applyDataTheme, applyLayoutTheme } from './plotlyTheme';
import { PLOT_CHROME } from '../../palettes.generated';
import {
  formatFlow,
  gappedLabel,
  labelHalo,
  LINK_HOVERTEMPLATE,
  linkHoverParts,
  nodeLabelWithTotal,
  nodeTotals,
  valueUnit,
} from './sankeyLabels';
import { fitSankeyTraces } from './sankeyFit';
import { usePersistedVizControl } from './usePersistedVizControl';

interface SankeyConfig {
  step_cols: string[];
  /** Full ordered list of ranks/columns the user can wire as steps. The
   *  in-viz Depth slider picks the prefix slice. When unset, the renderer
   *  falls back to ``step_cols`` (i.e. depth control becomes a no-op). */
  available_step_cols?: string[] | null;
  value_col?: string | null;
  /** Human label for the value column shown in hover tooltips. Defaults to
   *  the column name. Use for example "rel. abundance" when value_col is
   *  "abundance" but the units are fractions of 1. */
  value_label?: string | null;
  /** "fraction" → display value × 100% in hover. "count" → integer flow.
   *  "raw" (default) → just the number as-is. */
  value_format?: 'raw' | 'fraction' | 'count' | null;
  sort_mode?: 'alphabetical' | 'total_flow' | 'input';
  color_mode?: 'source' | 'target' | 'step';
  link_opacity?: number;
  min_link_value?: number;
  show_node_labels?: boolean;
}

interface Props {
  metadata: StoredMetadata & { viz_kind?: string; config?: SankeyConfig };
  filters: InteractiveFilter[];
  refreshTick?: number;
}

function hexWithAlpha(hex: string, alpha: number): string {
  // Mantine palette entries are 7-char hex literals (#rrggbb). Append the alpha
  // byte as two hex chars so Plotly's link colour accepts opacity per-link.
  const a = Math.max(0, Math.min(255, Math.round(alpha * 255)))
    .toString(16)
    .padStart(2, '0');
  return `${hex}${a}`;
}

const PLOT_STYLE = { width: '100%', height: '100%' } as const;
const PLOT_CONFIG = { displaylogo: false, responsive: true } as any;

const SankeyRenderer: React.FC<Props> = ({ metadata, filters, refreshTick }) => {
  const config = (metadata.config || {}) as SankeyConfig;
  const theme = useMantineTheme();
  const { colorScheme } = useMantineColorScheme();
  const isDark = colorScheme === 'dark';

  // Master list of step columns the user can choose from. Falls back to the
  // configured step_cols when the dashboard didn't supply an extended list,
  // so the depth slider degrades gracefully into a fixed-length step view.
  const allSteps = useMemo<string[]>(
    () =>
      Array.isArray(config.available_step_cols) && config.available_step_cols.length >= 2
        ? config.available_step_cols
        : config.step_cols || [],
    [config.available_step_cols, config.step_cols],
  );
  // Initial depth: prefer the configured step_cols length so dashboards can
  // override; otherwise fall back to 3 (a balanced default that picks the
  // first three ranks, e.g. Kingdom → Phylum → Class for taxonomy DCs).
  const [depth, setDepth] = usePersistedVizControl(
    metadata,
    'depth',
    Math.max(2, Math.min(allSteps.length, (config.step_cols || []).length || 3)),
  );
  const effectiveStepCols = useMemo<string[]>(() => allSteps.slice(0, depth), [allSteps, depth]);
  type SortMode = NonNullable<SankeyConfig['sort_mode']>;
  type ColorMode = NonNullable<SankeyConfig['color_mode']>;
  const [sortMode, setSortMode] = usePersistedVizControl<SortMode>(metadata, 'sort_mode', 'total_flow');
  const [colorMode, setColorMode] = usePersistedVizControl<ColorMode>(metadata, 'color_mode', 'source');
  const [linkOpacity, setLinkOpacity] = usePersistedVizControl(metadata, 'link_opacity', 0.4);
  const [minLinkValue, setMinLinkValue] = usePersistedVizControl(metadata, 'min_link_value', 0);
  const [showNodeLabels, setShowNodeLabels] = usePersistedVizControl(metadata, 'show_node_labels', true);
  const [stepFilters, setStepFilters] = useState<Record<string, string[]>>({});

  const [result, setResult] = useState<SankeyResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [computeStatus, setComputeStatus] = useState<string | null>(null);
  const [computeMs, setComputeMs] = useState<number | null>(null);
  // Step-picker options and the data popover both come from the compute
  // result, which aggregates every row of the filtered collection. A separate
  // row fetch used to feed them, capped at 5,000 rows: on a larger collection
  // the pickers missed values and the popover reported a row count that was
  // really the cap.
  const stepOptions = useMemo<Record<string, string[]>>(() => {
    const fromServer = result?.step_options;
    if (fromServer) return fromServer;
    // An API that predates `step_options`: the nodes still list every value of
    // the active steps.
    const out: Record<string, string[]> = {};
    for (const node of result?.nodes ?? []) {
      (out[node.step] = out[node.step] || []).push(node.label);
    }
    for (const col of Object.keys(out)) out[col] = Array.from(new Set(out[col])).sort();
    return out;
  }, [result]);

  /** The aggregated flows as a table: one row per link, which is what the
   *  figure draws, so the popover and the picture always agree. */
  const flowRows = useMemo<Record<string, unknown[]> | null>(() => {
    const trace = (result?.figure?.data?.[0] ?? null) as {
      link?: { source?: number[]; target?: number[]; value?: number[] };
    } | null;
    const link = trace?.link;
    if (!result || !link?.source || !link.target || !link.value) return null;
    const nodes = result.nodes;
    const out: Record<string, unknown[]> = {
      from_step: [],
      from: [],
      to_step: [],
      to: [],
      flow: [],
    };
    for (let i = 0; i < link.source.length; i++) {
      const a = nodes[link.source[i]];
      const b = nodes[link.target[i]];
      if (!a || !b) continue;
      out.from_step.push(a.step);
      out.from.push(a.label);
      out.to_step.push(b.step);
      out.to.push(b.label);
      out.flow.push(link.value[i]);
    }
    return out;
  }, [result]);

  const echo = useMemo(() => {
    if (!result) return undefined;
    const rows = result.input_rows ?? result.row_count;
    return `${rows.toLocaleString()} rows in ${result.link_count.toLocaleString()} flows`;
  }, [result]);

  useEffect(() => {
    if (!metadata.wf_id || !metadata.dc_id) {
      setError('Sankey: missing data binding');
      setLoading(false);
      return;
    }
    if (!effectiveStepCols || effectiveStepCols.length < 2) {
      setError('Sankey: ≥2 step columns required');
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    setComputeStatus('Aggregating flow…');
    setComputeMs(null);

    const payload = {
      wf_id: metadata.wf_id,
      dc_id: metadata.dc_id,
      step_cols: effectiveStepCols,
      value_col: config.value_col ?? null,
      sort_mode: sortMode,
      min_link_value: minLinkValue,
      step_filters: Object.fromEntries(
        Object.entries(stepFilters).filter(([, v]) => v.length > 0),
      ),
      // Every step the depth control can reach, so its pickers are listed
      // before the reader deepens the flow.
      option_cols: allSteps,
      filter_metadata: filters,
    };

    let pollTimer: ReturnType<typeof setTimeout> | undefined;
    const accept = (r: SankeyResult) => {
      if (cancelled) return;
      setResult(r);
      setComputeMs(r.compute_ms ?? null);
      setComputeStatus(null);
      setLoading(false);
    };

    dispatchSankey(payload)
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
            const status = await pollSankey(job.job_id);
            if (cancelled) return;
            if (status.status === 'done' && status.result) accept(status.result);
            else if (status.status === 'failed') {
              setError(status.error || 'Compute task failed');
              setLoading(false);
            } else pollTimer = setTimeout(tick, 1000);
          } catch (err) {
            if (!cancelled) {
              setError(err instanceof Error ? err.message : String(err));
              setLoading(false);
            }
          }
        };
        pollTimer = setTimeout(tick, 400);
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
    JSON.stringify(effectiveStepCols),
    JSON.stringify(allSteps),
    config.value_col,
    sortMode,
    minLinkValue,
    JSON.stringify(stepFilters),
  ]);

  /** Categorical palette: depictio's shared one, as the other viz use.
   *  The dashboard's colorway (its brand's) comes first when it has one. */
  const categorySource = useCategoryColorSource();
  const categoryPalette = useCategoryPalette();
  const themePalette = useMemo<string[]>(
    () => [...resolveCategoricalPalette(theme, TAB10_PALETTE, isDark)],
    [theme, isDark],
  );
  const palette = useMemo<string[]>(
    () => (categoryPalette && categoryPalette.length ? [...categoryPalette] : themePalette),
    [categoryPalette, themePalette],
  );

  // Client-side recolour + opacity tweak on the server-built sankey figure.
  // Re-running the celery task for a colour pick would be wasted work — we
  // already have the full node + link metadata.
  const figureSpec = useMemo<{ data: unknown[]; layout: Record<string, unknown> } | null>(() => {
    if (!result) return null;
    const nodes = result.nodes;
    const fig = JSON.parse(JSON.stringify(result.figure)) as {
      data: Array<Record<string, unknown>>;
      layout: Record<string, unknown>;
    };
    const trace = fig.data[0] ?? {};
    const link = (trace.link as { source: number[]; target: number[]; value: number[] } | undefined) ?? {
      source: [],
      target: [],
      value: [],
    };

    // Step-colour map keyed by node step_index so each level gets a distinct
    // tint when colorMode='step'. Nodes within a step share a hue.
    const stepHues = result.step_cols.map((_, i) => palette[i % palette.length]);

    // Every node wears its lineage's colour: a first-step value its own (the
    // dashboard's colour for that column when it pins one, a Kingdom, say),
    // anything after it the colour of the first-step value most of its flow
    // comes from, lighter at each step. A phylum then reads as part of its
    // kingdom instead of as one more of forty hues. Unclassified is grey.
    const firstStep = result.step_cols[0];
    const rootValues = nodes.filter((n) => n.step_index === 0).map((n) => n.label);
    const rootColours = stableColorMap(
      stepOptions[firstStep]?.length ? stepOptions[firstStep] : rootValues,
      palette,
      pinnedPalette(categorySource, null, firstStep),
      isDark ? 'dark' : 'light',
      plotOverflow(theme),
    );
    const inflow = new Map<number, Array<{ from: number; value: number }>>();
    link.source.forEach((src, i) => {
      const list = inflow.get(link.target[i]) ?? [];
      list.push({ from: src, value: Number(link.value[i]) || 0 });
      inflow.set(link.target[i], list);
    });
    const rootOf = new Map<number, number>();
    const findRoot = (i: number, guard = 0): number => {
      const hit = rootOf.get(i);
      if (hit != null) return hit;
      const incoming = inflow.get(i);
      let root = i;
      if (incoming?.length && guard < 32) {
        const main = incoming.reduce((a, b) => (b.value > a.value ? b : a));
        root = findRoot(main.from, guard + 1);
      }
      rootOf.set(i, root);
      return root;
    };
    const placeInStep = new Map<number, number>();
    const perStep = new Map<number, number>();
    nodes.forEach((n, i) => {
      const k = perStep.get(n.step_index) ?? 0;
      placeInStep.set(i, k);
      perStep.set(n.step_index, k + 1);
    });
    // A later step whose column the dashboard pins (`category_colors`: a
    // grant type, say) wears those colours rather than its lineage's, so a
    // value is drawn in one colour on every tile and under every filter.
    const pinnedColour = laterStepPins(result.step_cols, (col) =>
      pinnedPalette(categorySource, null, col),
    );
    const lineageColour = nodes.map((n, i) => {
      if (isUnassigned(n.label)) return remainderColour(n.label, isDark);
      const pinned = pinnedColour(n.step_index, n.label);
      if (pinned) return pinned;
      const root = nodes[findRoot(i)];
      if (!root || isUnassigned(root.label)) return remainderColour(root?.label, isDark);
      return lineageShade(rootColours.get(root.label), n.step_index, placeInStep.get(i) ?? 0, isDark);
    });
    // One root gives every node its hue: the steps then tell the flows apart.
    const byStep = colorMode === 'step' || lineageIsOneHue(rootValues);
    // A dead end (reads "Lost" at a step) is grey, and so is every flow into
    // it, so what a step drops reads apart from what it keeps.
    const lossGrey = unassignedGrey(isDark);
    const isLoss = nodes.map((n) => isLossLabel(n.label));
    const nodeColors = nodes.map((n, i) => {
      if (isLoss[i]) return lossGrey;
      if (byStep) return pinnedColour(n.step_index, n.label) ?? stepHues[n.step_index] ?? palette[0];
      return lineageColour[i];
    });

    function baseColorFor(src: number, tgt: number): string {
      if (isLoss[tgt] || isLoss[src]) return lossGrey;
      if (byStep) {
        const node = colorMode === 'target' ? tgt : src;
        return stepHues[nodes[node]?.step_index ?? 0] ?? palette[0];
      }
      return lineageColour[colorMode === 'target' ? tgt : src];
    }

    const linkColors = link.source.map((src, i) =>
      hexWithAlpha(baseColorFor(src, link.target[i]), linkOpacity),
    );

    // Per-link total flow used as the denominator for the percentage shown
    // in the hover. Plotly's Sankey doesn't expose the trace total via
    // customdata, so we bake the share into the customdata array per link.
    const totalFlow = link.value.reduce((acc, v) => acc + (Number.isFinite(v) ? v : 0), 0) || 1;

    // Resolve the human-readable value-axis labels for the hover tooltip.
    // - When value_label is set in config we use it as-is.
    // - Otherwise fall back to value_col (when present) or the generic "flow".
    const valueFormat = (config.value_format || 'raw') as 'raw' | 'fraction' | 'count';

    // Resolve the source / target step names from the server-supplied
    // step_cols. This makes the hover line read e.g.
    // "Phylum: Proteobacteria → Class: Gammaproteobacteria" instead of just
    // "Proteobacteria → Gammaproteobacteria" — much clearer when several
    // ranks have overlapping taxon names (Unclassified appears at every rank).
    const stepCols = result.step_cols;
    const sourceStepNames = link.source.map((s) => stepCols[nodes[s]?.step_index ?? 0] || '');
    const targetStepNames = link.target.map((t) => stepCols[nodes[t]?.step_index ?? 0] || '');

    // The text of the diagram: every node says what flows through it, every
    // link says how much and how much of its source that is.
    const unit = valueUnit(config.value_label);
    const plainLabels = nodes.map((n) => n.label);
    const totals = nodeTotals(link, nodes.length);
    const linkCustomdata = linkHoverParts(link, plainLabels, totals, valueFormat, unit);

    const nodeLabels = showNodeLabels
      ? nodes.map((n, i) =>
          gappedLabel(
            nodeLabelWithTotal(n.label, totals[i], valueFormat, unit),
            n.step_index,
            stepCols.length,
          ),
        )
      : nodes.map(() => '');
    const chrome = PLOT_CHROME[isDark ? 'dark' : 'light'];
    fig.data[0] = {
      ...trace,
      node: {
        ...(trace.node as object),
        label: nodeLabels,
        color: nodeColors,
        // Slim bars with air between them: the flows carry the picture, the
        // nodes only mark where they meet.
        thickness: 18,
        pad: 26,
        line: { width: 0 },
        // Per-node hover shows the rank → taxon and the total flow through
        // the node. Plotly substitutes `%{value}` with the summed in/out flow
        // it computed when laying out the trace.
        customdata: nodes.map((n, i) => [
          stepCols[n.step_index] || '',
          n.label,
          formatFlow(totals[i], valueFormat, unit),
        ]),
        hovertemplate:
          '<b>%{customdata[0]}: %{customdata[1]}</b><br>' +
          'Total: %{customdata[2]}<extra></extra>',
      },
      // Bold, large enough to read at normal zoom, and haloed in the surface
      // colour so a label stays legible where it crosses a link.
      textfont: {
        size: 13,
        weight: 600,
        color: chrome.text,
        shadow: labelHalo(chrome.surface),
      },
      link: {
        ...link,
        color: linkColors,
        customdata: linkCustomdata,
        hovertemplate: LINK_HOVERTEMPLATE,
      },
    };

    return {
      data: fig.data,
      layout: {
        ...fig.layout,
        template: isDark ? 'plotly_dark' : 'plotly_white',
        plot_bgcolor: 'rgba(0,0,0,0)',
        paper_bgcolor: 'rgba(0,0,0,0)',
        autosize: true,
        font: {
          size: 13,
          color: isDark ? theme.colors.gray[2] : theme.colors.gray[8],
        },
        // Room above and below for the label of a node at the very top or bottom:
        // text is centred on its node and would otherwise sit on the tile edge.
        margin: { l: 8, r: 8, t: 20, b: 24 },
      },
    };
  }, [
    result,
    palette,
    categorySource,
    stepOptions,
    colorMode,
    linkOpacity,
    showNodeLabels,
    isDark,
    theme.colors,
    config.value_col,
    config.value_label,
    config.value_format,
    theme,
  ]);

  // Encoding tier: how many steps the flow runs through, what the link colour
  // means and how the nodes are ordered, most used first (a docked panel shows
  // the first few, see DockedControls). Opacity, labels, the minimum link and
  // the per-step value filters are the second tier.
  const primaryControls = useMemo(
    () => (
      <>
        {/* Depth picker: SegmentedControl chosen over Slider because (a) the
            value set is tiny (2..available_step_cols.length, typically 2-6)
            and (b) Slider marks visually bleed into the controls below it.
            Hidden entirely when the dashboard didn't supply an
            available_step_cols list longer than the configured step_cols.
            The label is a plain string so its truncation keeps the full step
            chain as a tooltip. */}
        {allSteps.length > 2 ? (
          <VizSegmented
            label={`Depth: ${effectiveStepCols.join(' → ')}`}
            aria-label="Depth"
            value={String(depth)}
            onChange={(v) => setDepth(Number(v))}
            data={Array.from({ length: allSteps.length - 1 }, (_, i) => {
              const n = i + 2;
              return { value: String(n), label: String(n) };
            })}
          />
        ) : null}
        <VizSegmented
          label="Colour links by"
          value={colorMode}
          onChange={(v) => setColorMode(v as typeof colorMode)}
          data={[
            { value: 'source', label: 'Lineage' },
            { value: 'target', label: 'Target' },
            { value: 'step', label: 'Step' },
          ]}
        />
        <VizSegmented
          label="Sort nodes"
          value={sortMode}
          onChange={(v) => setSortMode(v as typeof sortMode)}
          data={[
            { value: 'total_flow', label: 'By flow' },
            { value: 'alphabetical', label: 'A–Z' },
            { value: 'input', label: 'Input' },
          ]}
        />
      </>
    ),
    [allSteps, depth, effectiveStepCols, sortMode, colorMode],
  );

  const controls = useMemo(
    () => (
      <>
        <VizControlGroup title="Display">
          <VizSlider
            label="Link opacity"
            value={linkOpacity}
            onChange={setLinkOpacity}
            min={0.1}
            max={1}
            step={0.05}
            thumbLabel={(v) => v.toFixed(2)}
          />
          <VizSwitch
            checked={showNodeLabels}
            onChange={(e) => setShowNodeLabels(e.currentTarget.checked)}
            label="Show node labels"
          />
        </VizControlGroup>
        <VizControlGroup title="Filters">
          <VizNumberInput
            label="Min link value"
            value={minLinkValue}
            onChange={(v) => setMinLinkValue(Math.max(0, Number(v) || 0))}
            min={0}
            step={1}
          />
          {effectiveStepCols.map((col) => (
            <VizMultiSelect
              key={col}
              label={col}
              value={stepFilters[col] ?? []}
              onChange={(v) => setStepFilters((prev) => ({ ...prev, [col]: v }))}
              data={(stepOptions[col] ?? []).map((s) => ({ value: s, label: s }))}
              placeholder={stepOptions[col]?.length ? 'All values' : 'Loading…'}
              searchable
              clearable
            />
          ))}
          {computeStatus ? (
            <VizFullRow>
              <Badge size="sm" color="grape" variant="light" radius="sm" fullWidth>
                {computeStatus}
              </Badge>
            </VizFullRow>
          ) : null}
          {computeMs != null && !computeStatus && result ? (
            <VizFullRow>
              <Text size="xs" c="dimmed">
                Built in {computeMs} ms ({result.node_count} nodes / {result.link_count} links)
              </Text>
            </VizFullRow>
          ) : null}
        </VizControlGroup>
      </>
    ),
    [
      effectiveStepCols,
      linkOpacity,
      minLinkValue,
      showNodeLabels,
      stepFilters,
      stepOptions,
      computeStatus,
      computeMs,
      result,
    ],
  );

  // The plot area's height, read back from Plotly once it has laid the figure
  // out (and after every resize): the pinned node centres are re-fitted to it,
  // or a tall column runs off the plot (see sankeyFit.ts).
  const [plotHeight, setPlotHeight] = useState<number | null>(null);
  const syncPlotHeight = useCallback((_figure: unknown, graphDiv: unknown) => {
    const h = (graphDiv as { _fullLayout?: { _size?: { h?: number } } } | null)?._fullLayout?._size?.h;
    if (typeof h !== 'number' || !(h > 0)) return;
    setPlotHeight((prev) => (prev !== null && Math.abs(prev - h) < 1 ? prev : h));
  }, []);

  // Themed once per figure, so a parent re-render does not redraw the plot.
  const plotData = useMemo(
    () => (figureSpec ? fitSankeyTraces(applyDataTheme(figureSpec.data, isDark, theme), plotHeight) : null),
    [figureSpec, isDark, theme, plotHeight],
  );
  const plotLayout = useMemo(
    () =>
      figureSpec
        ? applyLayoutTheme(
            { ...(figureSpec.layout as any), width: undefined, height: undefined, autosize: true },
            isDark,
            theme,
          )
        : null,
    [figureSpec, isDark, theme],
  );

  return (
    <AdvancedVizFrame
      title={metadata.title || 'Categorical flow'}
      subtitle={
        (metadata as { description?: string; subtitle?: string }).description ||
        (metadata as { description?: string; subtitle?: string }).subtitle
      }
      primaryControls={primaryControls}
      controls={controls}
      loading={loading}
      error={error}
      dataRows={flowRows ?? undefined}
      dataColumns={['from_step', 'from', 'to_step', 'to', 'flow']}
      echo={echo}
    >
      {figureSpec && plotData && plotLayout ? (
        <Plot
          data={plotData as any}
          layout={plotLayout as any}
          useResizeHandler
          style={PLOT_STYLE}
          config={PLOT_CONFIG}
          onInitialized={syncPlotHeight}
          onUpdate={syncPlotHeight}
        />
      ) : null}
    </AdvancedVizFrame>
  );
};

export default SankeyRenderer;
