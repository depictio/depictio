import React, { useEffect, useMemo, useState } from 'react';
import {
  Accordion,
  Alert,
  Badge,
  Box,
  Button,
  Center,
  Chip,
  Group,
  Loader,
  Popover,
  ScrollArea,
  Stack,
  Text,
  TextInput,
  Title,
  Tooltip,
  UnstyledButton,
} from '@mantine/core';
import { Icon } from '@iconify/react';
import type { CatalogModule, CatalogOutputMatch, CatalogRender } from 'depictio-react-core';
import {
  componentTypeVisual,
  fetchAdvancedVizKinds,
  fetchCatalogCompose,
  fetchMultiQCBuilderOptions,
  fetchSpecs,
  upsertComponent,
  appUrl,
} from 'depictio-react-core';
import { useBuilderStore } from '../store/useBuilderStore';
import type { ComponentType } from '../store/useBuilderStore';
import { buildMetadata } from '../buildMetadata';
import { rolesFromConfigBlob } from '../advanced_viz/configBlob';
import { useCatalogGlass } from './useCatalogGlass';
import CatalogPreviewPanel, {
  catalogUseRef,
  matchTitle,
  renderVariant,
} from './CatalogPreviewPanel';
import type { VizKinds } from './CatalogPreviewPanel';

interface CatalogTabProps {
  projectId: string;
}

/** The polars dtype of one column of a data collection, or null.
 *
 *  `/deltatables/specs` answers in either of the two shapes StepData and
 *  StepDesign already normalise: a list of column specs, or a name-keyed map.
 *  Both are accepted here for the same reason they are there. A failed fetch is
 *  not fatal — the component still lands, and the Design step re-resolves it. */
async function columnTypeFor(dcId: string, column: string): Promise<string | null> {
  try {
    const specs = await fetchSpecs(dcId);
    if (Array.isArray(specs)) {
      const hit = (specs as Array<{ name?: string; type?: string }>).find(
        (c) => c?.name === column,
      );
      return hit?.type ? String(hit.type) : null;
    }
    const info = (specs as Record<string, { type?: string } | undefined>)?.[column];
    return info?.type ? String(info.type) : null;
  } catch {
    return null;
  }
}

/** Translate one catalog render into the builder-store config the component
 *  type expects.
 *
 *  Async because two component types need the collection itself: a MultiQC
 *  render names a module but not a plot, and an interactive render names a
 *  column but not its type. */
async function buildConfigFromRender(
  render: CatalogRender,
  dcId: string,
): Promise<Record<string, unknown>> {
  // The render's own title and About text travel with every component type.
  const own = {
    ...(render.title ? { title: render.title } : {}),
    ...(render.description ? { description: render.description } : {}),
  };
  return { ...(await buildTypedConfigFromRender(render, dcId)), ...own };
}

async function buildTypedConfigFromRender(
  render: CatalogRender,
  dcId: string,
): Promise<Record<string, unknown>> {
  if (render.component === 'advanced_viz') {
    // `preset_config` carries the catalog preview's computed config (role
    // bindings + data-derived viz-control defaults). buildMetadata overlays its
    // non-role extras so the added component renders exactly like its preview.
    //
    // The mapping is seeded from that grounded config *and* the declared roles,
    // declared last so they win. A list-typed binding has no role to travel in
    // — a sunburst declares only `abundance` and gets its hierarchy inferred
    // server-side — so reading the roles alone left the binding form short of a
    // requirement the offer actually satisfies, and "Edit" rejected an offer
    // whose preview had just rendered.
    return {
      viz_kind: render.kind ?? null,
      column_mapping: {
        ...rolesFromConfigBlob(render.kind, render.config),
        ...(render.roles ?? {}),
      },
      preset_config: render.config ?? null,
    };
  }
  if (render.component === 'figure') {
    return {
      visu_type: render.visu_type ?? 'scatter',
      dict_kwargs: render.dict_kwargs ?? {},
      ...(render.code ? { code_content: render.code, mode: 'code' } : { mode: 'ui' }),
      // Guide lines the preview drew (a median of this table, a fixed cut-off):
      // the added figure draws the same ones.
      ...(!render.code && render.reference_lines?.length
        ? { reference_lines: render.reference_lines }
        : {}),
      // Its automatic marks block, when the catalog declares one.
      ...(!render.code && render.annotations ? { annotations: render.annotations } : {}),
    };
  }
  if (render.component === 'card') {
    // CardBuilder reads column_name (not column) from config. Everything after
    // the first two lines is the secondary strip: the catalog can declare it and
    // the preview renders it, so dropping it here made Add produce a plain
    // number where the preview had just shown a box plot / histogram / top-N.
    return {
      column_name: render.column ?? null,
      aggregation: render.aggregation ?? null,
      ...(render.aggregations?.length ? { aggregations: render.aggregations } : {}),
      ...(render.secondary_layout ? { secondary_layout: render.secondary_layout } : {}),
      ...(render.breakdown_col ? { breakdown_col: render.breakdown_col } : {}),
      ...(render.top_n_count != null ? { top_n_count: render.top_n_count } : {}),
      ...(render.coverage_max != null ? { coverage_max: render.coverage_max } : {}),
      ...(render.threshold_value != null ? { threshold_value: render.threshold_value } : {}),
      ...(render.threshold_direction
        ? { threshold_direction: render.threshold_direction }
        : {}),
      ...(render.threshold_warn != null ? { threshold_warn: render.threshold_warn } : {}),
      ...(render.attrition_cols?.length ? { attrition_cols: render.attrition_cols } : {}),
      ...(render.trend_col ? { trend_col: render.trend_col } : {}),
      ...(render.filter_expr ? { filter_expr: render.filter_expr } : {}),
      ...(render.caption ? { caption: render.caption } : {}),
    };
  }
  if (render.component === 'interactive') {
    // `column_type` is not decoration: InteractiveBuilder derives the allowed
    // variants from it, and an unknown type yields an empty variant list, whose
    // reset effect then nulls `interactive_component_type`. Seeding the type the
    // catalog never states is what keeps the declared MultiSelect alive.
    return {
      interactive_component_type: render.interactive_type ?? null,
      column_name: render.column_name ?? null,
      column_type: render.column_name
        ? await columnTypeFor(dcId, render.column_name)
        : null,
    };
  }
  if (render.component === 'table') {
    // The builder keeps per-column visibility as a bag; the catalog states the
    // visible list, so anything it doesn't name is hidden.
    const colsJson = render.columns?.length
      ? Object.fromEntries(
          (render.columns ?? []).map((name) => [name, { hide: false }]),
        )
      : undefined;
    return {
      ...(colsJson ? { cols_json: colsJson } : {}),
      ...(render.page_size != null ? { page_size: render.page_size } : {}),
      ...(render.row_selection_enabled != null
        ? { row_selection_enabled: render.row_selection_enabled }
        : {}),
      ...(render.row_selection_column
        ? { row_selection_column: render.row_selection_column }
        : {}),
    };
  }
  if (render.component === 'multiqc') {
    return multiqcConfigForSection(dcId, render.section);
  }
  return {};
}

/** Resolve a catalog `section` (a MultiQC *module*) to the concrete
 *  `selected_module` / `selected_plot` pair the renderer needs.
 *
 *  The catalog cannot name a plot: which plots exist depends on the report the
 *  pipeline actually produced. So ask the collection, through the same endpoint
 *  MultiQCBuilder uses, and take the module's first plot — which is also the one
 *  the catalog preview renders.
 *
 *  Report anchors are module-prefixed (`samtools_bowtie2`, `ivar_variants`)
 *  while the catalog names the module (`samtools`, `ivar`), so an exact match is
 *  tried first and a prefix match second — the same normalisation the compose
 *  endpoint applies when it decides which sections a report carries. Matching is
 *  case-insensitive on both arms: a report anchor can carry its tool's own casing
 *  (`iVar`) while the catalog always names the section lowercase (`ivar`), and the
 *  compose endpoint already lowercases both sides the same way.
 *
 *  A module can be present without a plot (a custom-content *table*, e.g.
 *  `summary_conformance_metrics`) — the compose endpoint excludes those from what
 *  it offers (see `_multiqc_sections` in catalog_endpoints/routes.py), so this
 *  should not see one under normal operation. Prefer a plottable candidate
 *  anyway as defense in depth, rather than persisting a null `selected_plot`
 *  that only surfaces as a render-time failure. */
async function multiqcConfigForSection(
  dcId: string,
  section: string | undefined,
): Promise<Record<string, unknown>> {
  const opts = await fetchMultiQCBuilderOptions(dcId);
  const modulePrefix = (anchor: string) => anchor.split(/[-_]/)[0];
  const norm = (s: string) => s.toLowerCase();

  // General Statistics is not a module: the catalog names it `general` (the first
  // token of its anchor) and the options list it apart, under `general_stats`.
  // Matched against `modules` it found nothing and fell back to another module's
  // first plot.
  const general = opts.general_stats?.[0];
  if (section && general && ['general', 'general_stats'].includes(norm(section))) {
    return {
      selected_module: general.module,
      selected_plot: general.plot,
      selected_dataset: null,
      s3_locations: opts.s3_locations ?? [],
      is_general_stats: true,
    };
  }
  const hasPlot = (m: string) => m === 'general_stats' || (opts.plots[m]?.length ?? 0) > 0;

  const candidates = section
    ? opts.modules.filter(
        (m) => norm(m) === norm(section) || norm(modulePrefix(m)) === norm(section),
      )
    : [];
  const anchor = candidates.find(hasPlot) ?? candidates[0] ?? opts.modules.find(hasPlot) ?? opts.modules[0];

  return {
    selected_module: anchor ?? null,
    selected_plot: (anchor && opts.plots[anchor]?.[0]) ?? null,
    selected_dataset: null,
    s3_locations: opts.s3_locations ?? [],
    is_general_stats: anchor === 'general_stats',
  };
}

// ---------------------------------------------------------------------------
// Match row in the left list
// ---------------------------------------------------------------------------

interface MatchRowProps {
  match: CatalogOutputMatch;
  selected: boolean;
  vizKinds: VizKinds;
  onClick: () => void;
}

/** The dot a render's component type gets, in the app's one palette. */
const RenderDot: React.FC<{ type: string; size?: number }> = ({ type, size = 7 }) => (
  <Box
    w={size}
    h={size}
    style={{ borderRadius: '50%', background: componentTypeVisual(type).color, flexShrink: 0 }}
  />
);

const MatchRow: React.FC<MatchRowProps> = ({ match, selected, vizKinds, onClick }) => {
  // The identifiers and the full sentence are what made every row four lines
  // tall. The row shows the catalog's own short `name`; the sentence and the
  // ids go to the tooltip. `renders_as` becomes coloured dots — the count and
  // the mix of component types are legible at a glance, the labels were not
  // worth a line.
  //
  // The tooltip is where those dots get their legend, so it repeats the same
  // dot next to each name: a grey "Advanced viz · Card" line explained the
  // count but not which colour was which.
  const detail = (
    <Stack gap={4}>
      <Text size="xs">{match.description || match.output_id}</Text>
      <Text size="xs" c="dimmed" ff="monospace">{match.output_id}</Text>
      <Text size="xs" c="dimmed">collection: {match.dc_tag}</Text>
      <Stack gap={2} mt={2}>
        {match.renders_as.map((r, i) => {
          const visual = componentTypeVisual(r.component);
          const variant = renderVariant(r, vizKinds);
          return (
            <Group key={i} gap={6} wrap="nowrap">
              <RenderDot type={r.component} size={6} />
              <Text size="xs">{visual.label}</Text>
              {variant && variant !== visual.label && (
                <Text size="xs" c="dimmed">{variant}</Text>
              )}
            </Group>
          );
        })}
      </Stack>
    </Stack>
  );
  return (
    <Tooltip label={detail} withArrow position="right" openDelay={350} multiline maw={340}>
      <UnstyledButton
        onClick={onClick}
        className="bgl-cat-row"
        data-selected={selected || undefined}
        data-testid="catalog-match"
        data-output-id={match.output_id}
        data-dc-tag={match.dc_tag}
        w="100%"
        px="md"
        py={7}
        style={{
          borderLeft: `3px solid ${selected ? 'var(--mantine-color-violet-6)' : 'transparent'}`,
          background: selected ? 'var(--mantine-color-violet-light)' : 'transparent',
          transition: 'background 120ms',
        }}
      >
        <Group gap={6} wrap="nowrap" align="center">
          <Text size="sm" fw={selected ? 600 : 400} lineClamp={1} style={{ flex: 1, minWidth: 0 }}>
            {matchTitle(match)}
          </Text>
          <Group gap={3} wrap="nowrap" style={{ flexShrink: 0 }}>
            {match.renders_as.map((r, i) => (
              <RenderDot key={i} type={r.component} />
            ))}
          </Group>
        </Group>
      </UnstyledButton>
    </Tooltip>
  );
};

// ---------------------------------------------------------------------------
// Tool section header
// ---------------------------------------------------------------------------

/** The tool's sub-functions, as its matched outputs declare them.
 *
 *  `mode` is the catalog's existing name for the part of a tool an output comes
 *  out of: QIIME 2's plugin (`diversity/beta`), mosdepth's run mode
 *  (`amplicon`), iVar's subcommand (`variants`), the producing tool behind a
 *  MultiQC section (`bcftools`). Deduplicated on the leading segment, since
 *  `diversity` and `diversity/beta` are the same plugin.
 *
 *  `run` is dropped: it is what a single-purpose tool's only mode is called
 *  (Pangolin, Nextclade) and it says nothing.
 */
/**
 * The parts of a tool this project actually has: a MultiQC section, a mosdepth
 * mode, a QIIME 2 step.
 *
 * Labelled with the *producing* tool wherever the catalog names one — MultiQC
 * aggregates other tools, so "BCFtools" says more than the `bcftools` anchor —
 * and with the output's own mode otherwise.
 */
function toolFacets(module: CatalogModule): string[] {
  const labels = new Set<string>();
  for (const match of module.matches) {
    const mode = (match.mode || '').split('/')[0].trim();
    // `run` is the catch-all mode of a single-output tool: it names nothing the
    // tool name has not already said.
    const label = match.origin_tool || (mode && mode !== 'run' ? mode : '');
    if (label) labels.add(label);
  }
  return [...labels].sort((a, b) => a.localeCompare(b));
}

/** How many sub-functions fit on the accordion's second line before the rest
 *  becomes a "+n" the header's tooltip spells out in full. */
const TOOL_MODES_SHOWN = 3;

// No per-tool icon: the catalog has no icon to give, and repeating the catalog's
// own hammer on every row carried no information while costing a column of a
// narrow panel.
const ToolLabel: React.FC<{ module: CatalogModule; count: number }> = ({ module, count }) => {
  const { tone } = useCatalogGlass();
  // The second line used to repeat `tool_id`, which for most tools is the name
  // again in lowercase ("QIIME 2" / "qiime2"). What is worth the line is which
  // parts of the tool this project actually has.
  const facets = toolFacets(module);
  const shown = facets.slice(0, TOOL_MODES_SHOWN);
  const subtitle = facets.length
    ? shown.join(' · ') +
      (facets.length > shown.length ? ` +${facets.length - shown.length}` : '')
    : module.tool_id;
  const label = (
    <Group gap="sm" wrap="nowrap">
      <Stack gap={0} style={{ minWidth: 0 }}>
        <Text size="sm" fw={700} lineClamp={1}>
          {module.tool_name}
        </Text>
        <Text size="xs" c="dimmed" lineClamp={1} style={{ fontFamily: 'monospace', fontSize: 10 }}>
          {subtitle}
        </Text>
      </Stack>
      <Badge size="xs" variant="light" color={tone} ml="auto" style={{ flexShrink: 0 }}>
        {count}
      </Badge>
    </Group>
  );
  // The subtitle can only ever show three, and on MultiQC that hides nine. The
  // tooltip is where the whole list lives: the tool named once at the top, then
  // one line per part of it this project has, so the row reads as a heading over
  // its sub-tools rather than as a truncated run-on.
  if (!facets.length) return label;
  return (
    <Tooltip
      label={
        <Stack gap={2}>
          <Text size="xs" fw={700}>
            {module.tool_name}
          </Text>
          {facets.map((facet) => (
            <Text key={facet} size="xs" style={{ fontFamily: 'monospace', fontSize: 10 }}>
              {facet}
            </Text>
          ))}
        </Stack>
      }
      withArrow
      position="right"
      openDelay={350}
    >
      {label}
    </Tooltip>
  );
};

// ---------------------------------------------------------------------------
// Facet filter group — a labelled Chip.Group with per-option counts
// ---------------------------------------------------------------------------

interface FacetProps {
  label: string;
  options: { value: string; label: string; count: number }[];
  selected: string[];
  onChange: (values: string[]) => void;
}

const Facet: React.FC<FacetProps> = ({ label, options, selected, onChange }) => {
  const { tone } = useCatalogGlass();
  if (options.length <= 1) return null; // nothing to filter on
  return (
    <Box>
      <Text size="xs" fw={700} c="dimmed" tt="uppercase" mb={6}>
        {label}
      </Text>
      <Chip.Group multiple value={selected} onChange={onChange}>
        <Group gap={6}>
          {options.map((o) => (
            <Chip key={o.value} value={o.value} size="xs" variant="outline" color={tone} radius="sm">
              {o.label} <Text span c="dimmed" fz={10}>({o.count})</Text>
            </Chip>
          ))}
        </Group>
      </Chip.Group>
    </Box>
  );
};

// ---------------------------------------------------------------------------
// Main component
// ---------------------------------------------------------------------------

const CatalogTab: React.FC<CatalogTabProps> = ({ projectId }) => {
  const { glass, tone } = useCatalogGlass();
  const [modules, setModules] = useState<CatalogModule[] | null>(null);
  // Labels + descriptions for advanced-viz renders. The catalog only stores the
  // `viz_kind` string, and "stacked_bar" is not what the viz is called.
  const [vizKinds, setVizKinds] = useState<VizKinds>(() => new Map());
  const [error, setError] = useState<string | null>(null);
  const [selectedMatch, setSelectedMatch] = useState<CatalogOutputMatch | null>(null);
  const [selectedToolId, setSelectedToolId] = useState('');
  const [selectedToolName, setSelectedToolName] = useState('');
  const [search, setSearch] = useState('');

  // Facet filters, auto-derived from the compose result (see facet options
  // below). There is deliberately no tool facet: the accordion already groups
  // by tool, and its headers carried exactly the same counts.
  const [typeFilter, setTypeFilter] = useState<string[]>([]);
  const [dcFilter, setDcFilter] = useState<string[]>([]);
  // Which tool accordion items are expanded (controlled — start all-open).
  const [openTools, setOpenTools] = useState<string[]>([]);

  const initFromCatalog = useBuilderStore((s) => s.initFromCatalog);
  const dashboardId = useBuilderStore((s) => s.dashboardId);
  const componentId = useBuilderStore((s) => s.componentId);

  useEffect(() => {
    // Cached in the API client after the first call, and purely decorative:
    // a failure leaves the raw viz_kind as the label rather than blocking.
    fetchAdvancedVizKinds()
      .then((kinds) => setVizKinds(new Map(kinds.map((k) => [k.viz_kind, k]))))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    if (!projectId) return;
    fetchCatalogCompose(projectId)
      .then((r) => {
        setModules(r.modules);
        setOpenTools(r.modules.map((m) => m.tool_id)); // start with every tool open
        if (r.modules.length > 0 && r.modules[0].matches.length > 0) {
          setSelectedMatch(r.modules[0].matches[0]);
          setSelectedToolId(r.modules[0].tool_id);
          setSelectedToolName(r.modules[0].tool_name);
        }
      })
      .catch((e: unknown) => setError(String(e)));
  }, [projectId]);

  // ── Facet options with counts (from the full, unfiltered module set) ──────
  const facetOptions = useMemo(() => {
    const types = new Map<string, number>();
    const dcs = new Map<string, number>();
    for (const mod of modules ?? []) {
      for (const m of mod.matches) {
        dcs.set(m.dc_tag, (dcs.get(m.dc_tag) ?? 0) + 1);
        const seen = new Set<string>();
        for (const r of m.renders_as) {
          if (seen.has(r.component)) continue;
          seen.add(r.component);
          types.set(r.component, (types.get(r.component) ?? 0) + 1);
        }
      }
    }
    return {
      types: [...types.entries()]
        .map(([value, count]) => ({ value, label: componentTypeVisual(value).label, count }))
        .sort((a, b) => a.label.localeCompare(b.label)),
      dcs: [...dcs.entries()]
        .map(([value, count]) => ({ value, label: value, count }))
        .sort((a, b) => a.label.localeCompare(b.label)),
    };
  }, [modules]);

  const activeFacetCount = typeFilter.length + dcFilter.length;
  const anyFilterActive = search.trim() !== '' || activeFacetCount > 0;

  const clearFilters = () => {
    setSearch('');
    setTypeFilter([]);
    setDcFilter([]);
  };

  // ── Apply search + facets ─────────────────────────────────────────────────
  const filteredModules = useMemo<CatalogModule[]>(() => {
    if (!modules) return [];
    const q = search.trim().toLowerCase();
    const matchPasses = (mod: CatalogModule, m: CatalogOutputMatch): boolean => {
      if (dcFilter.length && !dcFilter.includes(m.dc_tag)) return false;
      if (typeFilter.length && !m.renders_as.some((r) => typeFilter.includes(r.component)))
        return false;
      if (!q) return true;
      return (
        mod.tool_name.toLowerCase().includes(q) ||
        mod.tool_id.toLowerCase().includes(q) ||
        matchTitle(m).toLowerCase().includes(q) ||
        m.description.toLowerCase().includes(q) ||
        m.output_id.toLowerCase().includes(q) ||
        m.dc_tag.toLowerCase().includes(q)
      );
    };
    return modules
      .map((mod) => ({ ...mod, matches: mod.matches.filter((m) => matchPasses(mod, m)) }))
      .filter((mod) => mod.matches.length > 0);
  }, [modules, search, typeFilter, dcFilter]);

  const selectMatch = (mod: CatalogModule, match: CatalogOutputMatch) => {
    setSelectedMatch(match);
    setSelectedToolId(mod.tool_id);
    setSelectedToolName(mod.tool_name);
  };

  /** Seed the builder store from one catalog render. Returns false when the
   *  render's config could not be resolved (only MultiQC can fail here) — the
   *  store is still seeded, so the caller lands the user in the Design step
   *  with the collection bound and the selection left to make. */
  const seedStore = async (
    match: CatalogOutputMatch,
    toolId: string,
    toolName: string,
    render: CatalogRender,
    previewOverrides: Record<string, unknown> | null,
  ): Promise<boolean> => {
    let config: Record<string, unknown> = {};
    let resolved = true;
    try {
      config = await buildConfigFromRender(render, match.dc_id);
    } catch {
      resolved = false;
    }
    // Whatever the author tuned in the preview's own settings popover travels
    // with the offer, on both Add and Edit, so the component that lands is the
    // one they were looking at rather than the catalog's untouched default.
    if (previewOverrides && Object.keys(previewOverrides).length > 0) {
      config = { ...config, viz_overrides: previewOverrides };
    }
    initFromCatalog({
      componentType: render.component as ComponentType,
      wfId: match.wf_id,
      dcId: match.dc_id,
      projectId,
      config,
      source: {
        toolId,
        toolName,
        outputId: match.output_id,
        description: match.description,
        use: catalogUseRef(toolId, match.output_id, render),
      },
    });
    return resolved;
  };

  const handleAdd = (match: CatalogOutputMatch, toolId: string, toolName: string) =>
    async (render: CatalogRender, overrides: Record<string, unknown> | null) => {
      await seedStore(match, toolId, toolName, render, overrides);
    };

  // Quick-add: pre-fill store, build metadata, save to backend, navigate.
  const handleDirectAdd = (match: CatalogOutputMatch, toolId: string, toolName: string) =>
    async (render: CatalogRender, overrides: Record<string, unknown> | null) => {
      if (!dashboardId || !componentId) return;
      // An unresolved config would be saved as a component that cannot render,
      // with no way back to fix it — show the Design step instead.
      if (!(await seedStore(match, toolId, toolName, render, overrides))) return;
      // Zustand set() is synchronous — read the updated state immediately.
      const state = useBuilderStore.getState();
      try {
        const metadata = buildMetadata(state);
        await upsertComponent(dashboardId, metadata, { appendLayout: true });
        window.location.assign(appUrl(`/dashboard-edit/${dashboardId}`));
      } catch {
        // Fall back to Edit & Add so the user can fix the issue in the Design step.
        // (seedStore is already called above, so the Design step will show.)
      }
    };

  // The three pre-list states fill the surface the browser occupies, the same
  // way the split panel below does. `py="xl"` alone left them pinned to the top
  // of an otherwise empty screen.
  // ── Loading ──────────────────────────────────────────────────────────────
  if (!modules && !error) {
    return (
      <Center style={{ flex: 1 }} mih={520}>
        <Stack align="center" gap={4}>
          <Loader size="sm" />
          <Text size="xs" c="dimmed">Matching your data against the catalog…</Text>
        </Stack>
      </Center>
    );
  }

  // ── Error ────────────────────────────────────────────────────────────────
  if (error) {
    return (
      <Center style={{ flex: 1 }} mih={520}>
        <Alert color="red" title="Could not load catalog">{error}</Alert>
      </Center>
    );
  }

  // ── Empty ────────────────────────────────────────────────────────────────
  if (modules?.length === 0) {
    return (
      <Center style={{ flex: 1 }} mih={520}>
        <Box
          maw={480}
          w="100%"
          className="bgl-cat-empty"
          style={{
            border: '1px solid var(--mantine-color-default-border)',
            borderRadius: 12,
            padding: '48px 40px',
            textAlign: 'center',
          }}
        >
          <Stack align="center" gap="lg">
            <span className="bgl-cat-empty-icon">
              <Icon icon="mdi:archive-off-outline" width={glass ? 36 : 56} color="var(--mantine-color-gray-5)" />
            </span>
            <Title order={2} fw={700}>No catalog matches</Title>
            <Text size="md" c="dimmed">
              None of the ingested data collections matched a known catalog tool. Make sure the
              relevant files are ingested and their paths follow the expected patterns.
            </Text>
          </Stack>
        </Box>
      </Center>
    );
  }

  // ── Split panel ──────────────────────────────────────────────────────────
  return (
    <Group
      align="flex-start"
      gap={0}
      wrap="nowrap"
      className="bgl-cat"
      style={{
        height: '100%',
        minHeight: 520,
        border: '1px solid var(--mantine-color-default-border)',
        borderRadius: 12,
        overflow: 'hidden',
      }}
    >
      {/* ── Left panel (≈1/4) — search + facets + tool accordion ── */}
      <Box
        w="26%"
        miw={300}
        maw={420}
        h="100%"
        className="bgl-cat-side"
        style={{
          borderRight: '1px solid var(--mantine-color-default-border)',
          flexShrink: 0,
          display: 'flex',
          flexDirection: 'column',
        }}
      >
        {/* Search + facets */}
        <Box px="md" py="sm" className="bgl-cat-search" style={{ borderBottom: '1px solid var(--mantine-color-default-border)' }}>
          <TextInput
            data-testid="catalog-search"
            placeholder="Search tools, outputs, files…"
            value={search}
            onChange={(e) => setSearch(e.currentTarget.value)}
            leftSection={<Icon icon="mdi:magnify" width={16} />}
            rightSection={
              search ? (
                <UnstyledButton onClick={() => setSearch('')} style={{ display: 'flex' }}>
                  <Icon icon="mdi:close-circle" width={14} color="var(--mantine-color-dimmed)" />
                </UnstyledButton>
              ) : null
            }
            size="sm"
          />

          {/* Facets behind a disclosure: fully expanded they cost ~185px above
            * the list, which is most of what a narrow panel has to show results
            * in. The badge keeps a hidden filter from being a mystery. */}
          {(facetOptions.types.length > 1 || facetOptions.dcs.length > 1) && (
            <Group justify="space-between" mt={6} wrap="nowrap">
              <Popover position="bottom-start" withArrow shadow="md" width={300}>
                <Popover.Target>
                  <Button
                    size="compact-xs"
                    variant={activeFacetCount ? 'light' : 'subtle'}
                    color={activeFacetCount ? tone : 'gray'}
                    leftSection={<Icon icon="mdi:filter-variant" width={14} />}
                    rightSection={
                      activeFacetCount ? (
                        <Badge size="xs" circle variant="filled" color={tone}>
                          {activeFacetCount}
                        </Badge>
                      ) : null
                    }
                  >
                    Filters
                  </Button>
                </Popover.Target>
                <Popover.Dropdown p="sm">
                  <Stack gap="sm">
                    <Facet label="Component" options={facetOptions.types} selected={typeFilter} onChange={setTypeFilter} />
                    <Facet label="Data collection" options={facetOptions.dcs} selected={dcFilter} onChange={setDcFilter} />
                  </Stack>
                </Popover.Dropdown>
              </Popover>

              {anyFilterActive && (
                <UnstyledButton onClick={clearFilters}>
                  <Group gap={4}>
                    <Icon icon="mdi:filter-remove-outline" width={13} color={glass ? 'var(--gl-accent-fg)' : 'var(--mantine-color-violet-6)'} />
                    <Text size="xs" c={glass ? undefined : 'violet'} fw={600} style={glass ? { color: 'var(--gl-accent-fg)' } : undefined}>Clear</Text>
                  </Group>
                </UnstyledButton>
              )}
            </Group>
          )}
        </Box>

        {/* Accordion grouped by tool */}
        <ScrollArea style={{ flex: 1 }}>
          {filteredModules.length === 0 ? (
            <Center py="xl">
              <Text size="sm" c="dimmed">No results for the current filters</Text>
            </Center>
          ) : (
            <Accordion
              multiple
              value={openTools}
              onChange={setOpenTools}
              variant="default"
              chevronPosition="left"
              styles={{
                control: { paddingLeft: 8, paddingRight: 8, paddingTop: 6, paddingBottom: 6 },
                label: { padding: 0 },
                item: { borderBottom: '1px solid var(--mantine-color-default-border)' },
                panel: { padding: 0 },
              }}
            >
              {filteredModules.map((module) => (
                <Accordion.Item key={module.tool_id} value={module.tool_id}>
                  <Accordion.Control data-testid="catalog-tool" data-tool-id={module.tool_id}>
                    <ToolLabel module={module} count={module.matches.length} />
                  </Accordion.Control>
                  <Accordion.Panel>
                    <Stack gap={0}>
                      {module.matches.map((match) => {
                        const isSelected =
                          selectedMatch?.output_id === match.output_id &&
                          selectedMatch?.dc_id === match.dc_id;
                        return (
                          <MatchRow
                            key={`${match.dc_id}-${match.output_id}`}
                            match={match}
                            selected={isSelected}
                            vizKinds={vizKinds}
                            onClick={() => selectMatch(module, match)}
                          />
                        );
                      })}
                    </Stack>
                  </Accordion.Panel>
                </Accordion.Item>
              ))}
            </Accordion>
          )}
        </ScrollArea>
      </Box>

      {/* ── Right panel (≈3/4) — per-render preview cards ── */}
      <Box className="bgl-cat-main" style={{ flex: 1, minWidth: 0, overflow: 'hidden' }} h="100%">
        {selectedMatch ? (
          <CatalogPreviewPanel
            match={selectedMatch}
            toolId={selectedToolId}
            toolName={selectedToolName}
            vizKinds={vizKinds}
            onAdd={handleAdd(selectedMatch, selectedToolId, selectedToolName)}
            onDirectAdd={handleDirectAdd(selectedMatch, selectedToolId, selectedToolName)}
          />
        ) : (
          <Center h="100%" className="bgl-cat-hint">
            <Text c="dimmed">Select an output on the left to preview</Text>
          </Center>
        )}
      </Box>
    </Group>
  );
};

export default CatalogTab;
