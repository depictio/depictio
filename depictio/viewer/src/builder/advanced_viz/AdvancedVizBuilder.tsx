/**
 * Builder for the advanced_viz component family.
 *
 * Two-step inside the per-type panel:
 *   1) Pick viz_kind. The backend's suggestion engine ranks every kind for
 *      the bound DC (and the dashboard tab it lands on); the picker surfaces
 *      the strong matches under "Recommended" and the rest under "Other
 *      visualisations". Each tile shows what the ranking rests on (a named,
 *      shape or selection match, or weak) with the reasons in a tooltip; the
 *      numeric score only orders the tiles. Nothing is hidden or disabled:
 *      the user can pick any kind and bind columns manually ("suggest but
 *      tolerate").
 *   2) Bind each required role to a column from the chosen DC. Accepted dtypes
 *      and the candidate pre-fill both come from the backend (single source of
 *      truth — see /advanced_viz/kinds and /datacollections/viz-suggestions),
 *      so the TS side never duplicates the schema. A castable-but-inexact dtype
 *      (e.g. Int for a Float role) is a tolerant warning, not a blocker.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Badge,
  Collapse,
  Group,
  MultiSelect,
  Paper,
  SegmentedControl,
  Select,
  SimpleGrid,
  Stack,
  Table,
  Text,
  TextInput,
  Tooltip,
  UnstyledButton,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import {
  AdvancedVizKind,
  AdvancedVizKindDescriptor,
  VizKindSuggestion,
  VizSuggestionContext,
  fetchAdvancedVizKinds,
  fetchDashboard,
  fetchPolarsSchema,
  fetchVizSuggestions,
} from 'depictio-react-core';
import { useBuilderStore } from '../store/useBuilderStore';
import DesignShell from '../shared/DesignShell';
import PreviewPanel from '../shared/PreviewPanel';
import AdvancedVizPreview from './AdvancedVizPreview';
import { BuilderSection, BuilderSections } from '../shared/BuilderSections';
import DescriptionSection from '../shared/DescriptionSection';
import PlacementSection from '../shared/PlacementSection';
import {
  bindingSchemaDcId,
  buildAdvancedVizConfigBlob,
  mergedPresetConfig,
  panelColumnOfRole,
  bindingKey,
  heatmapShapeOverrides,
  patchOverrides,
  rolesFromConfigBlob,
} from './configBlob';
import { roleModeOf, splitRoles } from './kindModes';
import {
  RankedKind,
  matchBadge,
  partitionKinds,
  suggestionContextFor,
  suggestionTooltip,
  whyNotLines,
} from './kindPicker';
import {
  PhyloMetadataSection,
  PhyloReadsSection,
  PhyloTreeSection,
  PhyloViewSection,
  usePhyloPrefill,
  usePhyloProjectDcs,
} from './PhylogeneticSections';
import ExpectedShapeHelp from './ExpectedShapeHelp';
import RecordCardLinkSettings from './RecordCardLinkSettings';
import ProteinBindingSettings, { isProteinKind } from './ProteinBindingSettings';
import SpatialCellsSettings from './SpatialCellsSettings';

/** Acceptable polars dtype names per canonical role (mirrors
 *  depictio/models/components/advanced_viz/schemas.py). */
const NUMERIC_FLOAT = ['Float32', 'Float64'];
const NUMERIC_INT = [
  'Int8',
  'Int16',
  'Int32',
  'Int64',
  'UInt8',
  'UInt16',
  'UInt32',
  'UInt64',
];
const NUMERIC_ANY = [...NUMERIC_INT, ...NUMERIC_FLOAT];
const STRING_LIKE = ['String', 'Utf8'];

/** Optional bindings whose key a saved component carries in its own config, so
 *  clearing the role must clear that key too (see `setRole`). */
const isSavedOptionalBinding = (vizKind: string | null | undefined, role: string): boolean =>
  (vizKind === 'sankey' && role === 'value') ||
  (vizKind === 'complex_heatmap' && role.startsWith('long_'));

/** A titled block that starts collapsed.
 *
 *  Both places this is used are reference material rather than the next thing
 *  to do: the long tail of visualisation kinds once the recommended ones are
 *  on screen, and the binding table once every required role already has a
 *  column (which is always the case when the component came from the
 *  catalog). Collapsed they cost one line each; the header keeps them
 *  discoverable, and the count says what is inside.
 *
 *  Module scope on purpose: declared inside the builder it would be a fresh
 *  component type on every render, so React would remount it and snap it shut
 *  the moment anything else changed - picking a kind, typing a filter, binding
 *  a column.
 *
 *  `forceOpen` overrides the collapsed state without consuming it: a filter
 *  that leaves its own matches hidden behind a closed section reads as a broken
 *  filter, and the section returns to whatever the user left it on once the
 *  filter clears. */
const Disclosure: React.FC<{
  title: string;
  count?: number;
  defaultOpen?: boolean;
  forceOpen?: boolean;
  children: React.ReactNode;
}> = ({ title, count, defaultOpen = false, forceOpen = false, children }) => {
  const [open, setOpen] = useState(defaultOpen);
  const shown = open || forceOpen;
  return (
    <Stack gap={6}>
      <UnstyledButton onClick={() => setOpen(!shown)} aria-expanded={shown}>
        <Group gap={6} wrap="nowrap">
          <Icon
            icon={shown ? 'mdi:chevron-down' : 'mdi:chevron-right'}
            width={16}
            color="var(--mantine-color-dimmed)"
          />
          <Text fw={600} size="sm">{title}</Text>
          {count != null && (
            <Badge size="xs" variant="light" color="gray" radius="sm">{count}</Badge>
          )}
        </Group>
      </UnstyledButton>
      <Collapse in={shown}>{children}</Collapse>
    </Stack>
  );
};


// Dtype compatibility for a chosen column, mirroring the cast tiers in the
// backend scoring engine (schemas.py `_dtype_score`): an Int column feeds a
// Float role and Categorical feeds a String role — both as tolerant
// "castable" matches that surface a warning rather than blocking save.
const _FLOAT_SET = new Set(NUMERIC_FLOAT);
const _INT_SET = new Set(NUMERIC_INT);
const _STRING_SET = new Set(STRING_LIKE);
type DtypeMatch = 'exact' | 'castable' | 'none';
function dtypeMatch(actual: string, accepted: string[]): DtypeMatch {
  if (accepted.includes(actual)) return 'exact';
  if (accepted.length > 0 && accepted.every((d) => _FLOAT_SET.has(d)) && _INT_SET.has(actual))
    return 'castable';
  if (actual === 'Categorical' && accepted.some((d) => _STRING_SET.has(d))) return 'castable';
  return 'none';
}

// Colour scheme shared by the bindings table + tooltip so required/optional
// reads consistently. Required uses a warm accent, optional stays muted.
const REQUIRED_COLOR = 'red';
const OPTIONAL_COLOR = 'gray';

/** Friendly one-word category for a role's accepted polars dtypes, so the
 *  bindings overview reads "text"/"number" instead of "String / Utf8". */
function simplifyDtypes(dtypes: string[]): string {
  if (dtypes.length === 0) return 'any';
  const allIn = (arr: string[]) => dtypes.every((d) => arr.includes(d));
  const some = (arr: string[]) => dtypes.some((d) => arr.includes(d));
  if (allIn(STRING_LIKE)) return 'text';
  if (allIn(NUMERIC_FLOAT)) return 'decimal';
  if (allIn(NUMERIC_INT)) return 'integer';
  if (allIn(NUMERIC_ANY)) return 'number';
  if (some(STRING_LIKE) && some(NUMERIC_ANY)) return 'text / number';
  return dtypes.join(' / ');
}

/** Live-compute embedding gate — wide feature-matrix DCs (sample_id + many
 *  numeric features) should make Embedding available so the renderer can
 *  dispatch a Celery PCA/UMAP/t-SNE/PCoA task. Without this, embedding_features
 *  (80 numeric cols, no precomputed dim_1/dim_2) was rejected by every kind. */
const EMBEDDING_LIVE_MIN_NUMERIC = 10;

type EmbeddingMode = 'precomputed' | 'live';
function detectEmbeddingMode(
  schema: Record<string, string>,
): EmbeddingMode | null {
  const lower = Object.entries(schema).reduce<Record<string, string>>(
    (acc, [name, dtype]) => {
      acc[name.toLowerCase()] = dtype;
      return acc;
    },
    {},
  );
  const hasNamedDtype = (aliases: string[], accepted: string[]): boolean =>
    aliases.some((a) => lower[a] != null && accepted.includes(lower[a]));
  // Embedding-specific name hints — the only inline aliases the builder still
  // keeps, used to tell precomputed (dim_1/dim_2 columns) from live-compute
  // mode (wide numeric matrix). Generic role/dtype tables live backend-side.
  const hasSample = hasNamedDtype(['sample_id', 'sample', 'sampleid', 'sample_name'], STRING_LIKE);
  if (!hasSample) return null;
  const hasDim1 = hasNamedDtype(['dim_1', 'pc1', 'umap1', 'tsne1', 'x'], NUMERIC_FLOAT);
  const hasDim2 = hasNamedDtype(['dim_2', 'pc2', 'umap2', 'tsne2', 'y'], NUMERIC_FLOAT);
  if (hasDim1 && hasDim2) return 'precomputed';
  const numericCount = Object.values(schema).filter((d) =>
    NUMERIC_ANY.includes(d),
  ).length;
  return numericCount >= EMBEDDING_LIVE_MIN_NUMERIC ? 'live' : null;
}

/** What a role is called in the builder where its key says little: a tree's
 *  `taxon` is the column naming its tips. Absent kinds and roles show the key. */
const ROLE_DISPLAY_NAMES: Record<string, Record<string, string>> = {
  // Sankey's optional numeric weight; without it every line counts as 1.
  sankey: { value: 'Flow weight column' },
  phylogenetic: { taxon: 'Tip name column', color: 'Colour by', label: 'Label by' },
  // A profile HMM's long table: one row per match state and letter. The last
  // four are the alignment mode's roles (`profile_source: msa`).
  hmm_logo: {
    state: 'HMM state',
    letter: 'Residue letter',
    emission: 'Emission probability',
    model: 'Model name',
    insert_prob: 'Insert probability',
    insert_length: 'Expected insert length',
    occupancy: 'Match occupancy',
    consensus: 'Consensus residue',
    rf: 'Reference annotation (RF)',
    cs: 'Consensus structure (CS)',
    msa_id: 'Alignment id',
    seq_id: 'Sequence id',
    sequence: 'Aligned sequence',
    rank: 'Row order',
  },
  secondary_structure: {
    state: 'Secondary structure state',
    residue: 'Residue letter',
    source: 'Prediction source',
    p_helix: 'P(helix)',
    p_strand: 'P(strand)',
    p_coil: 'P(coil)',
    confidence: 'Confidence',
  },
  // One row per domain hit (a hmmsearch domain table or a plain domain list).
  domain_architecture: {
    start: 'Domain start',
    end: 'Domain end',
    label: 'Domain label',
    protein_length: 'Protein length',
    hmm_from: 'HMM match start',
    hmm_to: 'HMM match end',
    hmm_length: 'HMM length',
    hmm_coverage: 'HMM coverage',
    evalue: 'E-value',
    source: 'Annotation source',
    description: 'Description',
    accession: 'Accession',
  },
  pae_matrix: { value: 'pLDDT (axis strips)' },
  // One row per allele call (OptiType melted long, LILAC as written).
  allele_grid: {
    sample_id: 'Sample',
    locus: 'Locus (HLA gene)',
    allele: 'Allele call',
    haplotype: 'Haplotype (1 / 2)',
    category: 'Locus class',
    value: 'Per-sample score',
    reads: 'Read support',
  },
  // One row per individual of a PED-like table.
  pedigree: {
    individual: 'Individual',
    father: 'Father',
    mother: 'Mother',
    sex: 'Sex',
    status: 'Affected status',
    family: 'Family',
    label: 'Label',
    deceased: 'Deceased flag',
    proband: 'Proband flag',
  },
  // Bins of single cells: the two strands' counts are two columns.
  strandseq: {
    cell: 'Cell (one lane each)',
    chr: 'Chromosome',
    start: 'Bin start',
    end: 'Bin end',
    watson: 'Watson reads (above)',
    crick: 'Crick reads (below)',
    state: 'Strand state (WW / WC / CC)',
    sv: 'SV call covering the bin',
    sv_color: 'SV call colour',
  },
  // One row per candidate; the other columns are set under `columns` in YAML.
  ranked_table: {
    title: 'Name (bold)',
    score: 'Score (orders the rows)',
    subtitle: 'Subtitle (monospace)',
    rank: 'Precomputed rank',
  },
  ramachandran: {
    value: 'Colour value',
    category: 'Colour category',
    uniprot: 'UniProt accession',
    gene: 'Gene symbol',
    sequence: 'Protein sequence',
  },
};

/** Compact binding label: the role name, a red asterisk or a grey "optional",
 *  and an info icon whose rich tooltip carries accepted dtypes and the role
 *  description. Keeps each binding row scannable instead of a verbose label. */
function roleBindingLabel(
  role: string,
  dtypes: string[],
  description: string,
  required: boolean,
): React.ReactNode {
  return (
    <Text
      span
      size="sm"
      fw={500}
      style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}
    >
      {role}
      {required ? (
        <Text span size="xs" c={REQUIRED_COLOR}>
          *
        </Text>
      ) : (
        // Said, not only implied by a missing asterisk: a row of bare names
        // left authors guessing which ones they could skip.
        <Text span size="xs" fw={400} c="dimmed">
          optional
        </Text>
      )}
      <Tooltip
        withinPortal
        multiline
        w={260}
        label={
          <Stack gap={2}>
            <Text size="xs" fw={600} c={required ? REQUIRED_COLOR : OPTIONAL_COLOR}>
              {required ? 'Required' : 'Optional'}
            </Text>
            {description ? <Text size="xs">{description}</Text> : null}
            <Text size="xs" c="dimmed">
              {dtypes.length ? `Accepts: ${dtypes.join(', ')}` : 'Accepts: any column'}
            </Text>
          </Stack>
        }
      >
        <Text span c="dimmed" style={{ display: 'inline-flex', cursor: 'help' }}>
          <Icon icon="mdi:information-outline" width={14} height={14} />
        </Text>
      </Tooltip>
    </Text>
  );
}

/** One row of the "Bindings overview" table: role name, a simplified type, a
 *  colour-coded required/optional column, and the role description. */
function exampleInputRow(
  role: string,
  typeLabel: string,
  description: string,
  required: boolean,
): React.ReactNode {
  return (
    <Table.Tr key={`${required ? 'req' : 'opt'}-${role}`}>
      {/* Role, Type + Required never wrap, so they always fit their content;
          Description is the only wrapping column and absorbs the remaining width. */}
      <Table.Td style={{ whiteSpace: 'nowrap', width: '1%' }}>
        <Text size="xs" fw={500}>
          {role}
        </Text>
      </Table.Td>
      <Table.Td style={{ whiteSpace: 'nowrap', width: '1%' }}>{typeLabel}</Table.Td>
      <Table.Td style={{ whiteSpace: 'nowrap', width: '96px' }}>
        <Badge size="xs" variant="light" color={required ? REQUIRED_COLOR : OPTIONAL_COLOR}>
          {required ? 'required' : 'optional'}
        </Badge>
      </Table.Td>
      <Table.Td>
        <Text size="xs" c="dimmed">
          {description || '—'}
        </Text>
      </Table.Td>
    </Table.Tr>
  );
}

const AdvancedVizBuilder: React.FC = () => {
  const dcId = useBuilderStore((s) => s.dcId);
  const wfId = useBuilderStore((s) => s.wfId);
  const dashboardId = useBuilderStore((s) => s.dashboardId);
  const dcConfigType = useBuilderStore((s) => s.dcConfigType);
  const config = useBuilderStore((s) => s.config) as {
    viz_kind?: AdvancedVizKind;
    column_mapping?: Record<string, string | string[]>;
    preset_config?: Record<string, unknown> | null;
    config?: Record<string, unknown> | null;
    viz_overrides?: Record<string, unknown> | null;
    controls_placement?: 'auto' | 'right' | 'top' | 'popover' | null;
  };
  const patchConfig = useBuilderStore((s) => s.patchConfig);
  const mode = useBuilderStore((s) => s.mode);
  const componentId = useBuilderStore((s) => s.componentId);
  const setPreviewReady = useBuilderStore((s) => s.setPreviewReady);

  // Tier-2 edits made in the preview's own settings popover.
  //
  // Read through getState() rather than the subscribed `config` so this keeps a
  // single identity for the life of the builder: it ends up as a context value
  // in the preview, and an unstable one would re-render the whole preview
  // subtree on every keystroke in a binding Select.
  //
  // Written synchronously, never debounced: handleDirectAdd in CatalogTab reads
  // the store immediately after seeding it, so a deferred write would be a race
  // that loses the author's last edit on a fast Save.
  const setVizOverride = useCallback(
    (patch: Record<string, unknown>) => {
      const current = (useBuilderStore.getState().config as { viz_overrides?: Record<string, unknown> | null })
        .viz_overrides ?? {};
      patchConfig({ viz_overrides: { ...current, ...patch } });
    },
    [patchConfig],
  );

  // Record-card link and protein settings fields. Same override layer as
  // above, except that `undefined` means "unset" (see `patchOverrides`): the
  // key is dropped when the saved config never had it, and nulled when it did.
  const setOverrideFields = useCallback(
    (patch: Record<string, unknown>) => {
      const c = useBuilderStore.getState().config as {
        preset_config?: Record<string, unknown> | null;
        config?: Record<string, unknown> | null;
        viz_overrides?: Record<string, unknown> | null;
      };
      patchConfig({
        viz_overrides: patchOverrides(c.preset_config ?? c.config, c.viz_overrides, patch),
      });
    },
    [patchConfig],
  );

  const [kinds, setKinds] = useState<AdvancedVizKindDescriptor[] | null>(null);
  const [schema, setSchema] = useState<Record<string, string> | null>(null);
  // Which DC `schema` was read from. The schema lags its DC by a render when
  // the tree's metadata table is swapped, and the tree's pre-fill must not
  // pick a tip-label column of the table it just left.
  const [schemaOf, setSchemaOf] = useState<string | null>(null);
  const [schemaError, setSchemaError] = useState<string | null>(null);
  const [kindsError, setKindsError] = useState<string | null>(null);
  // Graded fit scores for every viz kind against the bound DC, from the backend
  // suggestion engine. Drives the ranked picker + the binding pre-fill.
  const [suggestions, setSuggestions] = useState<VizKindSuggestion[] | null>(null);
  // The dashboard tab the tile lands on, as the suggestion engine reads it
  // (selection columns, kinds already there). `undefined` while it loads, so
  // the picker is ranked once with the context rather than twice.
  const [tabContext, setTabContext] = useState<VizSuggestionContext | null | undefined>(
    dashboardId ? undefined : null,
  );

  const [search, setSearch] = useState<string>('');

  useEffect(() => {
    let cancelled = false;
    fetchAdvancedVizKinds()
      .then((res) => {
        if (!cancelled) setKinds(res);
      })
      .catch((err: unknown) => {
        if (!cancelled) setKindsError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const selectedKind = config.viz_kind || null;

  // Bindings validate against the table the roles read, which for a tree is its
  // metadata table, not the bound DC. With no such table there is nothing to
  // bind, so the schema is empty rather than missing and Save stays open.
  const schemaDcId = bindingSchemaDcId(selectedKind, dcId, mergedPresetConfig(config));
  const nothingToBind = Boolean(dcId) && !schemaDcId;

  useEffect(() => {
    if (!schemaDcId) {
      setSchema(nothingToBind ? {} : null);
      setSchemaError(null);
      return;
    }
    let cancelled = false;
    setSchemaError(null);
    setSchema(null);
    fetchPolarsSchema(schemaDcId)
      .then((res) => {
        if (cancelled) return;
        setSchema(res);
        setSchemaOf(schemaDcId);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setSchemaError(err instanceof Error ? err.message : String(err));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [schemaDcId, nothingToBind]);

  useEffect(() => {
    if (!dashboardId) {
      setTabContext(null);
      return;
    }
    let cancelled = false;
    setTabContext(undefined);
    fetchDashboard(dashboardId)
      .then((dash) => {
        if (!cancelled) {
          setTabContext(suggestionContextFor(dash.stored_metadata ?? [], componentId));
        }
      })
      .catch(() => {
        if (!cancelled) setTabContext(null);
      });
    return () => {
      cancelled = true;
    };
  }, [dashboardId, componentId]);

  // Fetch the backend's suggestions for the bound DC. Every kind is scored;
  // the picker ranks them and the binding step pre-fills from each kind's
  // ranked role_candidates. Failures are silent: the picker still works,
  // just without ranking/pre-fill.
  useEffect(() => {
    if (!dcId) {
      setSuggestions(null);
      return;
    }
    if (tabContext === undefined) return;
    let cancelled = false;
    fetchVizSuggestions(dcId, tabContext ?? undefined)
      .then((res) => {
        if (!cancelled) setSuggestions(res.viz_kinds);
      })
      .catch(() => {
        if (!cancelled) setSuggestions(null);
      });
    return () => {
      cancelled = true;
    };
  }, [dcId, tabContext]);

  // Backend is the single source of truth for per-role accepted dtypes — read
  // them off the kind descriptor instead of a duplicated TS table.
  const kindMap = useMemo(
    () => new Map((kinds ?? []).map((k) => [k.viz_kind, k] as const)),
    [kinds],
  );
  const scoreMap = useMemo(
    () => new Map((suggestions ?? []).map((s) => [s.viz_kind, s] as const)),
    [suggestions],
  );
  const descriptor = selectedKind ? (kindMap.get(selectedKind) ?? null) : null;
  // The preview must render exactly what Save will persist, so both go through
  // the one merge helper rather than each spelling the layering out.
  const mergedPreset = useMemo(
    () => mergedPresetConfig(config),
    [config.preset_config, config.config, config.viz_overrides],
  );
  // [role, acceptedDtypes, description][] for the selected kind, split required
  // vs optional. Description feeds each binding's rich tooltip. A few kinds ask
  // for other columns depending on a config field (an HMM logo computed from an
  // alignment instead of a profile); that field selects the role mode, see
  // kindModes.ts.
  const roleMode = roleModeOf(selectedKind, mergedPreset);
  const msaDescriptor = kindMap.get('msa') ?? null;
  const { required: kindRequiredRoles, optional: optionalRoles } = useMemo(
    () => splitRoles(descriptor, roleMode, msaDescriptor),
    [descriptor, roleMode, msaDescriptor],
  );

  const columnMapping = useMemo(
    () => (config.column_mapping || {}) as Record<string, string | string[]>,
    [config.column_mapping],
  );

  // A heatmap reads either a matrix (one column per sample, with a row-id
  // column) or a long list with one line per row/column pair, which the worker
  // pivots. The mode is whether the long row column is bound; in it the row-id
  // role has nothing to bind, so it stops being required.
  const longHeatmap = selectedKind === 'complex_heatmap' && Boolean(columnMapping.long_row);
  const requiredRoles = useMemo(
    () =>
      longHeatmap ? kindRequiredRoles.filter(([role]) => role !== 'index') : kindRequiredRoles,
    [longHeatmap, kindRequiredRoles],
  );

  // What Save will write: the bindings, the saved or catalog blob and the
  // author's overrides, layered by the save path's own helper. The settings
  // panels read this rather than `mergedPreset`, which has no bindings, so a
  // column bound in the role table counts there as soon as it is bound (the
  // secondary-structure reference source, the Ramachandran colour modes), and a
  // panel shows the value the tile will be saved with.
  const effectiveConfig = useMemo(
    () => buildAdvancedVizConfigBlob(selectedKind ?? undefined, columnMapping, mergedPreset),
    [selectedKind, columnMapping, mergedPreset],
  );

  // A role whose column a settings panel owns (configBlob.ts PANEL_COLUMNS) is
  // read from and written to the config layer, the panel's store, instead of
  // `column_mapping`: the row and the panel's picker are two views of one key.
  // Clearing it here unbinds it (null), as the panel's own picker does; every
  // such column is nullable on its model.
  const roleValue = useCallback(
    (role: string): string | string[] | undefined => {
      const key = panelColumnOfRole(selectedKind, role);
      if (!key) return columnMapping[role];
      const value = effectiveConfig[key];
      return typeof value === 'string' && value ? value : undefined;
    },
    [selectedKind, columnMapping, effectiveConfig],
  );

  // Unpack a config blob back into the role map: a saved component being edited
  // (`config.config`) or a catalog offer's grounded preset (`preset_config`).
  // `rolesFromConfigBlob` is the inverse of the mapping the save path applies,
  // so the two directions live together and cannot drift.
  //
  // Fills in only the roles the mapping is *missing*, rather than bailing as
  // soon as it holds anything. A catalog offer arrives with its declared roles
  // already set, while the binding it had no way to declare lives only in the
  // preset: a sunburst declares `abundance` and has its rank hierarchy inferred
  // server-side. Bailing on the non-empty mapping is what made an offer that
  // previews correctly report "needs at least 2 rank columns" once opened.
  //
  // Seeded once per blob, tracked by identity rather than by diffing against
  // the current mapping on every render. The blob never changes, so a re-diff
  // would treat a role the user had just cleared as "missing" and put it
  // straight back, making an optional binding impossible to unbind.
  const seededBlob = useRef<object | null>(null);
  useEffect(() => {
    const blob = config.preset_config ?? config.config;
    if (!blob || typeof blob !== 'object') return;
    if (seededBlob.current === blob) return;
    seededBlob.current = blob;
    const recovered = rolesFromConfigBlob(selectedKind ?? undefined, blob);
    const missing = Object.fromEntries(
      Object.entries(recovered).filter(([role]) => !(role in columnMapping)),
    );
    if (Object.keys(missing).length > 0) {
      patchConfig({ column_mapping: { ...columnMapping, ...missing } });
    }
  }, [config, columnMapping, patchConfig, selectedKind]);

  // Embedding live vs precomputed: when the picked DC has no precomputed
  // dim_1/dim_2 columns but has a wide feature matrix, the renderer needs to
  // run dim-reduction live. The builder hides the dim_1/dim_2 pickers in that
  // case and exposes a compute_method Select instead.
  const embeddingMode: EmbeddingMode | null = useMemo(() => {
    if (selectedKind !== 'embedding' || !schema) return null;
    return detectEmbeddingMode(schema);
  }, [selectedKind, schema]);

  // Auto-suggest mappings on kind change, pre-filling each required role with
  // its best-named candidate from the backend's ranked role_candidates. For
  // embedding live-compute mode, sample_id is the only required column binding;
  // compute_method is a scalar config field that defaults to "pca".
  useEffect(() => {
    if (!selectedKind || !schema) return;
    if (Object.keys(columnMapping).length > 0) return;

    // An HMM logo built from an alignment binds the msa kind's roles, which the
    // suggester ranks under that kind.
    const candidates = {
      ...(roleMode === 'msa' ? scoreMap.get('msa')?.role_candidates : undefined),
      ...scoreMap.get(selectedKind)?.role_candidates,
    };
    const liveEmbeddingSuggest =
      selectedKind === 'embedding' && embeddingMode === 'live';
    // A table the engine reads as a long list (two categorical columns and a
    // number, too few floats for a matrix) starts in the heatmap's long mode.
    const longDefault =
      selectedKind === 'complex_heatmap' && (candidates.long_row?.length ?? 0) > 0;
    const rolesToSuggest = liveEmbeddingSuggest
      ? requiredRoles.filter(([role]) => role === 'sample_id')
      : longDefault
        ? requiredRoles.filter(([role]) => role !== 'index')
        : requiredRoles;

    // Each role takes its best candidate not already taken, so an x/y pair
    // never pre-fills with the same column twice.
    const suggest: Record<string, string> = {};
    const taken = new Set<string>();
    for (const [role] of rolesToSuggest) {
      const ranked = candidates[role] ?? [];
      const best = ranked.find((c) => !taken.has(c)) ?? ranked[0];
      if (best) {
        suggest[role] = best;
        taken.add(best);
      }
    }
    if (liveEmbeddingSuggest) {
      // Default the compute method to PCA; user can change in the dropdown.
      suggest.compute_method = 'pca';
    }
    if (longDefault) {
      for (const role of ['long_row', 'long_col', 'long_value']) {
        const best = candidates[role]?.[0];
        if (best) suggest[role] = best;
      }
    }
    if (Object.keys(suggest).length > 0) {
      patchConfig({ column_mapping: { ...columnMapping, ...suggest } });
    }
  }, [selectedKind, schema, columnMapping, patchConfig, embeddingMode, requiredRoles, roleMode, scoreMap]);

  const setKind = (kind: AdvancedVizKind | null) => {
    // Re-picking a kind invalidates the catalog/saved preset (its control
    // extras belonged to the previous kind), so drop it.
    // The overrides go with it: `top_n` means something on a taxonomy bar and
    // nothing on a volcano, and a foreign key would be rejected outright by the
    // new kind's config model.
    //
    // `config` is the blob of the component being edited, and it goes too. The
    // role-recovery effect below falls back to it, and its `<role>_col` keys
    // carry no record of which kind they came from, so a Manhattan edited into
    // a Volcano would otherwise inherit chromosome/position/score bindings and
    // save a config the Volcano model rejects outright.
    patchConfig({
      viz_kind: kind || undefined,
      column_mapping: {},
      preset_config: null,
      viz_overrides: null,
      config: null,
    });
  };

  const setRole = (role: string, value: string | string[] | null) => {
    const panelKey = panelColumnOfRole(selectedKind, role);
    if (panelKey) {
      setOverrideFields({ [panelKey]: typeof value === 'string' && value ? value : null });
      return;
    }
    const next: Record<string, string | string[]> = { ...columnMapping };
    const cleared = value == null || (Array.isArray(value) && value.length === 0);
    if (cleared) {
      delete next[role];
    } else {
      next[role] = value;
    }
    patchConfig({ column_mapping: next });
    // A saved component carries these keys in its own config, and the save path
    // fills a key the mapping no longer produces back in from there: without
    // this the cleared column would come back on the next save.
    if (cleared && isSavedOptionalBinding(selectedKind, role)) {
      setOverrideFields({ [bindingKey(selectedKind ?? undefined, role)]: undefined });
    }
  };

  // The heatmap's "Table shape" switch. Moving to the long list re-uses the row
  // column already bound (the row-id) and starts the other two from the
  // suggestion engine's candidates; moving back hands the row column to the
  // row-id role and unbinds the long-format ones, saved keys included.
  const setHeatmapShape = (shape: 'matrix' | 'long') => {
    const next: Record<string, string | string[]> = { ...columnMapping };
    const longRoles = ['long_row', 'long_col', 'long_value'];
    const candidates = scoreMap.get('complex_heatmap')?.role_candidates ?? {};
    if (shape === 'long') {
      const row = (columnMapping.index as string | undefined) ?? candidates.long_row?.[0];
      delete next.index;
      delete next.value_columns;
      const strings = Object.entries(schema ?? {})
        .filter(([, dtype]) => STRING_LIKE.includes(dtype))
        .map(([name]) => name);
      const numbers = Object.entries(schema ?? {})
        .filter(([, dtype]) => NUMERIC_ANY.includes(dtype))
        .map(([name]) => name);
      const col = (candidates.long_col ?? strings).find((c) => c !== row);
      const value = candidates.long_value?.[0] ?? numbers[0];
      if (row) next.long_row = row;
      if (col) next.long_col = col;
      if (value) next.long_value = value;
    } else {
      const row = columnMapping.long_row as string | undefined;
      for (const role of longRoles) delete next[role];
      if (row && !next.index) next.index = row;
    }
    // The overrides of the shape being left go with it, the matrix's value
    // list and pattern included (see `heatmapShapeOverrides`).
    const c = useBuilderStore.getState().config as {
      preset_config?: Record<string, unknown> | null;
      config?: Record<string, unknown> | null;
      viz_overrides?: Record<string, unknown> | null;
    };
    patchConfig({
      column_mapping: next,
      viz_overrides: heatmapShapeOverrides(c.preset_config ?? c.config, c.viz_overrides, shape),
    });
  };

  // Several roles in one write, read through getState() like setVizOverride:
  // the phylogenetic pre-fill calls it from an effect, where the subscribed
  // mapping can be a render behind a write made in the same commit.
  const patchRoles = useCallback(
    (patch: Record<string, string | null>) => {
      const next = {
        ...((useBuilderStore.getState().config as { column_mapping?: Record<string, string | string[]> })
          .column_mapping ?? {}),
      };
      for (const [role, value] of Object.entries(patch)) {
        if (value == null) delete next[role];
        else next[role] = value;
      }
      patchConfig({ column_mapping: next });
    },
    [patchConfig],
  );
  const bindTaxon = useCallback((column: string) => patchRoles({ taxon: column }), [patchRoles]);

  // A tree reads up to three data collections, none of them a column binding;
  // see PhylogeneticSections.tsx for how they are bound and pre-filled.
  const isTree = selectedKind === 'phylogenetic';
  const phyloProject = usePhyloProjectDcs(dashboardId, isTree);
  usePhyloPrefill({
    enabled: isTree,
    project: phyloProject,
    dcId,
    wfId,
    merged: mergedPreset,
    setVizOverride,
    metadataSchema: isTree && schemaDcId && schemaOf === schemaDcId ? schema : null,
    taxonBound: Boolean(columnMapping.taxon),
    bindTaxon,
  });
  // What a tree cannot be saved without, beyond its column bindings: the tree
  // itself, which gates the preview too (there is nothing to draw). Everything
  // else is optional; a summary left without its tip metadata is saved as the
  // full tree the preview falls back to (configBlob.ts).
  const treeMissing = isTree && !mergedPreset?.tree_dc_id;
  const phyloErrors = treeMissing ? ['Pick the tree (a phylogeny data collection)'] : [];

  // In embedding live-compute mode the renderer ignores dim_1/dim_2 (the
  // Celery task derives them), so only sample_id is required from the DC.
  const liveEmbedding = selectedKind === 'embedding' && embeddingMode === 'live';

  // Tolerant validation. A missing required role or a wholly-incompatible
  // dtype is a blocking error; a castable-but-inexact dtype (e.g. Int for a
  // Float role) is a non-blocking warning the renderer can coerce. Save is
  // gated on errors only — warnings let the user proceed.
  const validation = useMemo(() => {
    if (!selectedKind || !schema) return { errors: [], warnings: [], ok: false };
    if (nothingToBind) return { errors: [], warnings: [], ok: true };
    const errors: string[] = [];
    const warnings: string[] = [];
    const checkBinding = (role: string, accepted: string[], optional: boolean) => {
      const val = roleValue(role);
      const prefix = optional ? 'Optional column' : 'Column';
      if (!val) {
        if (!optional) errors.push(`Required role "${role}" is not bound`);
        return;
      }
      const cols = Array.isArray(val) ? val : [val];
      for (const col of cols) {
        const dtype = schema[col];
        if (!dtype) {
          errors.push(`${prefix} "${col}" (role "${role}") is not in the DC`);
          continue;
        }
        const match = dtypeMatch(dtype, accepted);
        if (match === 'none') {
          errors.push(
            `${prefix} "${col}" (role "${role}") has dtype ${dtype}; expected one of ${accepted.join(', ')}`,
          );
        } else if (match === 'castable') {
          warnings.push(
            `${prefix} "${col}" (role "${role}") is ${dtype}; it will be coerced to ${accepted.join('/')}.`,
          );
        }
      }
    };
    for (const [role, accepted] of requiredRoles) {
      // In embedding live-compute mode the renderer derives dim_1/dim_2.
      if (liveEmbedding && (role === 'dim_1' || role === 'dim_2')) continue;
      checkBinding(role, accepted, false);
    }
    // Sunburst: rank_cols must have at least 2 columns.
    if (selectedKind === 'sunburst') {
      const ranks = columnMapping.ranks;
      if (!Array.isArray(ranks) || ranks.length < 2) {
        errors.push('Sunburst needs at least 2 rank columns');
      }
    }
    // Sankey: step_cols must have at least 2 ordered categorical columns.
    if (selectedKind === 'sankey') {
      const steps = columnMapping.steps;
      if (!Array.isArray(steps) || steps.length < 2) {
        errors.push('Sankey needs at least 2 step columns');
      }
    }
    // Heatmap long list: both axes, and a numeric value unless it counts lines.
    if (longHeatmap) {
      const counting = effectiveConfig.long_aggregation === 'count';
      for (const [role, what] of [
        ['long_row', 'row'],
        ['long_col', 'column'],
      ] as const) {
        const col = columnMapping[role];
        if (!col) errors.push(`Pick the ${what} column (the long list needs both axes)`);
        else if (typeof col === 'string' && !schema[col]) {
          errors.push(`Column "${col}" (the ${what} column) is not in the DC`);
        }
      }
      if (columnMapping.long_row && columnMapping.long_row === columnMapping.long_col) {
        errors.push('The row column and the column column must be different columns');
      }
      checkBinding('long_value', NUMERIC_ANY, counting);
    }
    for (const [role, accepted] of optionalRoles) {
      checkBinding(role, accepted, true);
    }
    if (liveEmbedding && !columnMapping.compute_method) {
      errors.push('Pick a compute method (PCA / UMAP / t-SNE / PCoA)');
    }
    return { errors, warnings, ok: errors.length === 0 };
  }, [
    selectedKind,
    schema,
    nothingToBind,
    columnMapping,
    roleValue,
    liveEmbedding,
    requiredRoles,
    optionalRoles,
    longHeatmap,
    effectiveConfig,
  ]);

  const setSaveError = useBuilderStore((s) => s.setSaveError);
  useEffect(() => {
    if (!selectedKind) {
      setSaveError('Pick a viz kind to continue.');
      return;
    }
    if (!schema) {
      setSaveError(schemaError || 'Loading DC schema…');
      return;
    }
    const errors = [...validation.errors, ...phyloErrors];
    setSaveError(errors.length === 0 ? null : errors.join(' • '));
    // `phyloErrors` is a fresh array each render; its content is the dependency.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedKind, schema, schemaError, validation, setSaveError, phyloErrors.join('|')]);

  // Dropdown options for a role: dtype-exact columns first, then castable ones
  // (flagged), so the tolerant binding can still offer an Int column for a
  // Float role without hiding it.
  const columnOptions = (accepted: string[]): { value: string; label: string }[] => {
    if (!schema) return [];
    const exact: { value: string; label: string }[] = [];
    const castable: { value: string; label: string }[] = [];
    for (const [name, dtype] of Object.entries(schema)) {
      const match = dtypeMatch(dtype, accepted);
      if (match === 'exact') exact.push({ value: name, label: `${name} : ${dtype}` });
      else if (match === 'castable')
        castable.push({ value: name, label: `${name} : ${dtype} (castable)` });
    }
    return [...exact, ...castable];
  };

  const allColumnOptions = (): { value: string; label: string }[] => {
    if (!schema) return [];
    return Object.entries(schema).map(([name, dtype]) => ({
      value: name,
      label: `${name} : ${dtype}`,
    }));
  };

  // The component's own kind is pinned on its own; everything else is ranked
  // by the backend fit score. Nothing is hidden or disabled: strong matches
  // surface under "Recommended", the rest under "Other visualisations", all
  // fully selectable ("suggest but tolerate"). See `partitionKinds` for why
  // the current kind is kept out of the ranking.
  const {
    current: currentKind,
    recommended: recommendedKinds,
    other: otherKinds,
  } = useMemo(() => {
    const sections = partitionKinds(kinds, suggestions, selectedKind, search);
    // A tree has no table, so the suggestion engine has no schema to score and
    // answers nothing; but only one kind draws a Newick DC, and it is the one
    // to recommend.
    if (dcConfigType !== 'phylogeny') return sections;
    const ranked = [...sections.recommended, ...sections.other];
    return {
      ...sections,
      recommended: ranked.filter((d) => d.k.viz_kind === 'phylogenetic'),
      other: ranked.filter((d) => d.k.viz_kind !== 'phylogenetic'),
    };
  }, [kinds, suggestions, selectedKind, search, dcConfigType]);

  // Every required role already has a column — which is the state a component
  // arrives in when it came from the catalog, and the state a manual build ends
  // in. Nothing left to do here, so the bindings block starts collapsed.
  const allRequiredBound = useMemo(
    () =>
      nothingToBind ||
      (requiredRoles.length > 0 &&
      requiredRoles.every(([role]) => {
        const v = roleValue(role);
        return Array.isArray(v) ? v.length > 0 : Boolean(v);
      })),
    [nothingToBind, requiredRoles, roleValue],
  );

  /** Render a titled grid of kind tiles with a match badge (named, shape,
   *  selection, weak). Tiles are always selectable; a tooltip lists the
   *  reasons behind the match and any role the collection cannot fill. */
  const renderKindSection = (
    title: string | null,
    items: RankedKind[],
  ): React.ReactNode => {
    if (items.length === 0) return null;
    return (
      <Stack gap={6}>
        {title ? <Text fw={600} size="sm">{title}</Text> : null}
        {/* Viewport breakpoints, left-column widths: full width below md (the
            shell stacks), a ~10/24 column above it, so two tiles is the most
            that stays readable and md, the narrowest column, takes one. */}
        <SimpleGrid cols={{ base: 1, sm: 2, md: 1, lg: 2 }} spacing="sm">
          {items.map(({ k, suggestion }) => {
            const isSelected = selectedKind === k.viz_kind;
            const badge = matchBadge(suggestion);
            const tooltipLines = suggestionTooltip(suggestion);
            const whyNot = whyNotLines(suggestion);
            const tooltip = tooltipLines.length ? (
              <Stack gap={2}>
                {tooltipLines.map((line) => (
                  <div key={line}>{line}</div>
                ))}
              </Stack>
            ) : null;
            const tile = (
              <Paper
                withBorder
                p="sm"
                radius="md"
                className="bgl-kind-tile"
                data-selected={isSelected || undefined}
                // Re-picking the kind already bound would run setKind's reset
                // and wipe the saved bindings for nothing.
                onClick={() => {
                  if (!isSelected) setKind(k.viz_kind);
                }}
                style={{
                  cursor: 'pointer',
                  borderColor: isSelected ? 'var(--mantine-color-pink-6)' : undefined,
                  // pink-light is theme-aware; pink-0 stayed pastel in dark mode and hid the title.
                  background: isSelected ? 'var(--mantine-color-pink-light)' : undefined,
                  transition: 'transform 120ms ease, box-shadow 120ms ease',
                  transform: isSelected ? 'translateY(-1px)' : undefined,
                }}
              >
                <Stack gap={6}>
                  <Group gap={6} wrap="nowrap" justify="space-between">
                    <Group gap={6} wrap="nowrap" style={{ minWidth: 0 }}>
                      <Icon icon={k.icon} width={18} height={18} />
                      <Text fw={600} size="sm" lineClamp={1}>{k.label}</Text>
                    </Group>
                    {badge ? (
                      <Badge size="xs" variant="light" color={badge.color} style={{ flexShrink: 0 }}>
                        {badge.label}
                      </Badge>
                    ) : null}
                  </Group>
                  <Text size="xs" c="dimmed" lineClamp={3}>{k.description}</Text>
                  {/* Why this table does not fit, in the open: a tooltip is
                      invisible to touch and to anyone who does not hover. */}
                  {whyNot.length > 0 ? (
                    <Text size="xs" c="orange" lineClamp={2} data-testid="kind-why-not">
                      {whyNot.join(' · ')}
                    </Text>
                  ) : null}
                  {isSelected ? <Badge size="xs" color="pink">selected</Badge> : null}
                </Stack>
              </Paper>
            );
            return (
              <div key={k.viz_kind}>
                {tooltip ? (
                  <Tooltip label={tooltip} multiline w={260} withinPortal>
                    {tile}
                  </Tooltip>
                ) : (
                  tile
                )}
              </div>
            );
          })}
        </SimpleGrid>
      </Stack>
    );
  };

  // The role Selects of the selected kind and their validation. Shared by the
  // generic "Column bindings" section and, for a tree, its "Tip metadata"
  // step, whose table these columns belong to.
  const roleFields = (
    <>
      {/* Sunburst has a multi-column "ranks" binding alongside its
          single-column abundance role; render the MultiSelect when
          the kind supports a list binding. */}
      {selectedKind === 'sunburst' ? (
        <MultiSelect
          label={roleBindingLabel(
            'ranks',
            [],
            'Hierarchy columns from root to leaf, pick at least 2, in order.',
            true,
          )}
          placeholder="Pick rank columns in order"
          value={
            Array.isArray(columnMapping.ranks)
              ? (columnMapping.ranks as string[])
              : []
          }
          onChange={(v) => setRole('ranks', v)}
          data={allColumnOptions()}
          searchable
          clearable
        />
      ) : null}
      {/* Sankey has no single <role>_col schema: it binds an ordered
          list of categorical columns (step_cols). Without this block
          the kind was selectable but unbindable, so the renderer
          failed with "≥2 step columns required". */}
      {selectedKind === 'sankey' ? (
        <MultiSelect
          label={roleBindingLabel(
            'step columns',
            [],
            'Ordered categorical levels the flow passes through (e.g. sample → lineage → clade). Pick at least 2, in order.',
            true,
          )}
          placeholder="Pick step columns in order"
          value={
            Array.isArray(columnMapping.steps)
              ? (columnMapping.steps as string[])
              : []
          }
          onChange={(v) => setRole('steps', v)}
          data={allColumnOptions()}
          searchable
          clearable
        />
      ) : null}
      {/* ComplexHeatmap: beyond the index row-id, let the user choose
          which numeric columns form the matrix (excluding the rest)
          and which categorical columns annotate the rows. */}
      {selectedKind === 'complex_heatmap' ? (
        <>
          <Stack gap={4}>
            <Text size="xs" fw={500}>
              Table shape
            </Text>
            <SegmentedControl
              size="xs"
              fullWidth
              value={longHeatmap ? 'long' : 'matrix'}
              onChange={(v) => setHeatmapShape(v as 'matrix' | 'long')}
              data={[
                { value: 'matrix', label: 'Matrix (one column per sample)' },
                { value: 'long', label: 'Long list (row, column, value)' },
              ]}
              data-testid="heatmap-table-shape"
            />
            {longHeatmap ? (
              <Text size="xs" c="dimmed">
                One line per row/column pair, e.g. funder, country, success rate. The table
                is pivoted to a matrix before clustering; a pair with no line is drawn as no data.
              </Text>
            ) : null}
          </Stack>
          {longHeatmap ? (
            <>
              <Select
                label={roleBindingLabel(
                  'row column',
                  [],
                  'Its values become the heatmap rows (e.g. funder).',
                  true,
                )}
                placeholder="Pick the row column"
                value={typeof columnMapping.long_row === 'string' ? columnMapping.long_row : null}
                onChange={(v) => v && setRole('long_row', v)}
                data={allColumnOptions()}
                allowDeselect={false}
                searchable
              />
              <Select
                label={roleBindingLabel(
                  'column column',
                  [],
                  'Its distinct values become the heatmap columns (e.g. country).',
                  true,
                )}
                placeholder="Pick the column column"
                value={typeof columnMapping.long_col === 'string' ? columnMapping.long_col : null}
                onChange={(v) => setRole('long_col', v)}
                data={allColumnOptions()}
                searchable
                clearable
              />
              <Select
                label={roleBindingLabel(
                  'value column',
                  NUMERIC_ANY,
                  'Numeric column that fills the cells (e.g. success rate). Optional when counting lines.',
                  effectiveConfig.long_aggregation !== 'count',
                )}
                placeholder="Pick the value column"
                value={
                  typeof columnMapping.long_value === 'string' ? columnMapping.long_value : null
                }
                onChange={(v) => setRole('long_value', v)}
                data={columnOptions(NUMERIC_ANY)}
                searchable
                clearable
              />
              <Select
                label="Lines sharing a row and column"
                value={
                  typeof effectiveConfig.long_aggregation === 'string'
                    ? effectiveConfig.long_aggregation
                    : 'mean'
                }
                onChange={(v) => v && setOverrideFields({ long_aggregation: v })}
                data={[
                  { value: 'mean', label: 'Average the values' },
                  { value: 'sum', label: 'Add the values' },
                  { value: 'count', label: 'Count the lines' },
                  { value: 'first', label: 'Keep the first value' },
                ]}
                allowDeselect={false}
              />
            </>
          ) : (
          <MultiSelect
            label={roleBindingLabel(
              'value columns',
              NUMERIC_ANY,
              'Numeric columns that form the heatmap matrix. Leave empty to use every numeric column; pick a subset to exclude the rest.',
              false,
            )}
            placeholder="All numeric columns (pick to restrict / exclude)"
            value={
              Array.isArray(columnMapping.value_columns)
                ? (columnMapping.value_columns as string[])
                : []
            }
            onChange={(v) => setRole('value_columns', v)}
            data={columnOptions(NUMERIC_ANY)}
            searchable
            clearable
          />
          )}
          <MultiSelect
            label={roleBindingLabel(
              'row annotation columns',
              STRING_LIKE,
              'Categorical columns drawn as a colour strip beside the rows (e.g. Kingdom / taxonomy level). Excluded from the matrix.',
              false,
            )}
            placeholder="Pick categorical columns to annotate rows"
            value={
              Array.isArray(columnMapping.row_annotation_cols)
                ? (columnMapping.row_annotation_cols as string[])
                : []
            }
            onChange={(v) => setRole('row_annotation_cols', v)}
            // The axes of a long list vary along a row: not a row category
            // (the worker drops them).
            data={columnOptions(STRING_LIKE).filter(
              (o) => !longHeatmap || (o.value !== columnMapping.long_row && o.value !== columnMapping.long_col),
            )}
            searchable
            clearable
          />
        </>
      ) : null}
      {/* Spatial cells: an mcquant / Xenium table is wide, one column per
          marker. The markers listed here are what the tile's colour picker
          offers, so a reader switches marker without rebinding. */}
      {selectedKind === 'spatial_cells' ? (
        <MultiSelect
          label={roleBindingLabel(
            'marker columns',
            NUMERIC_ANY,
            'Numeric columns the tile offers in its Marker picker (one per channel). Leave empty to offer the value column alone, or name them by pattern in the YAML (value_columns_pattern).',
            false,
          )}
          placeholder="Pick the marker intensity columns"
          value={
            Array.isArray(columnMapping.value_columns)
              ? (columnMapping.value_columns as string[])
              : []
          }
          onChange={(v) => setRole('value_columns', v)}
          data={columnOptions(NUMERIC_ANY)}
          searchable
          clearable
        />
      ) : null}
      {/* Embedding live-compute mode: surface compute_method Select
          in place of dim_1/dim_2 pickers. Renderer dispatches the
          chosen reduction as a Celery task. */}
      {liveEmbedding ? (
        <>
          <Alert color="teal" variant="light">
            <Text size="xs">
              Live-compute mode: the renderer will run the chosen
              dim-reduction on this DC's feature columns via Celery.
            </Text>
          </Alert>
          <Select
            label="compute method (required)"
            placeholder="Pick a dim-reduction"
            value={
              typeof columnMapping.compute_method === 'string'
                ? (columnMapping.compute_method as string)
                : null
            }
            onChange={(v) => setRole('compute_method', v)}
            data={[
              { value: 'pca', label: 'PCA' },
              { value: 'umap', label: 'UMAP' },
              { value: 'tsne', label: 't-SNE' },
              { value: 'pcoa', label: 'PCoA (Bray–Curtis)' },
            ]}
          />
        </>
      ) : null}
      {requiredRoles
        .filter(
          // Skip dim_1/dim_2 when running embedding live, the
          // Celery task derives them.
          ([role]) =>
            !liveEmbedding || (role !== 'dim_1' && role !== 'dim_2'),
        )
        .map(([role, accepted, description]) => (
        <Select
          key={role}
          label={roleBindingLabel(
            (selectedKind && ROLE_DISPLAY_NAMES[selectedKind]?.[role]) || role,
            accepted,
            description,
            true,
          )}
          placeholder="Pick a column"
          value={
            typeof roleValue(role) === 'string'
              ? (roleValue(role) as string)
              : null
          }
          onChange={(v) => setRole(role, v)}
          data={columnOptions(accepted)}
          searchable
          clearable
          nothingFoundMessage="No column with a compatible dtype"
        />
      ))}
      {optionalRoles.map(([role, accepted, description]) => (
        <Select
          key={role}
          label={roleBindingLabel(
            (selectedKind && ROLE_DISPLAY_NAMES[selectedKind]?.[role]) || role,
            accepted,
            description,
            false,
          )}
          placeholder="Pick a column"
          value={
            typeof roleValue(role) === 'string'
              ? (roleValue(role) as string)
              : null
          }
          onChange={(v) => setRole(role, v)}
          data={columnOptions(accepted)}
          searchable
          clearable
          nothingFoundMessage="No column with a compatible dtype"
        />
      ))}
      {!validation.ok ? (
        <Alert color="orange" title="Bindings incomplete or invalid">
          <ul style={{ margin: 0, paddingLeft: 16 }}>
            {validation.errors.map((e) => (
              <li key={e}>
                <Text size="xs">{e}</Text>
              </li>
            ))}
          </ul>
        </Alert>
      ) : null}
      {validation.warnings.length > 0 ? (
        <Alert color="yellow" variant="light" title="Heads up: dtype coercion">
          <ul style={{ margin: 0, paddingLeft: 16 }}>
            {validation.warnings.map((w) => (
              <li key={w}>
                <Text size="xs">{w}</Text>
              </li>
            ))}
          </ul>
        </Alert>
      ) : null}
    </>
  );

  const kindPicker = (
    <Stack gap="md">
      <TextInput
        size="xs"
        placeholder="Filter by name / description…"
        value={search}
        onChange={(e) => setSearch(e.currentTarget.value)}
        style={{ maxWidth: 320 }}
      />

      {renderKindSection(
        recommendedKinds.length ? 'Recommended for this data collection' : null,
        recommendedKinds,
      )}
      {recommendedKinds.length ? (
        otherKinds.length > 0 && (
          <Disclosure
            title="Other visualisations"
            count={otherKinds.length}
            forceOpen={Boolean(search.trim())}
          >
            {renderKindSection(null, otherKinds)}
          </Disclosure>
        )
      ) : (
        renderKindSection(currentKind ? 'Other visualisations' : 'Visualisations', otherKinds)
      )}
    </Stack>
  );

  const form = (
    <Stack gap="md">
      <BuilderSections builder="advanced_viz-kind" required={['kind']}>
        <BuilderSection
          value="kind"
          icon="mdi:chart-box-multiple-outline"
          title="Visualisation kind"
          subtitle="Ranked by how well each kind fits this data collection"
        >
          <Stack gap="md">
            <Text size="xs" c="dimmed">
              {currentKind
                ? 'The visualisation this component uses comes first. The others are ranked by how well they fit this data collection, and picking one rebinds the component from scratch.'
                : 'The recommended ones are the strongest matches, but you can pick any kind and bind the columns yourself.'}
            </Text>

            {kindsError ? (
              <Alert color="red" title="Failed to load viz kinds">
                {kindsError}
              </Alert>
            ) : null}

            {currentKind ? renderKindSection('Current visualisation', [currentKind]) : null}
            {selectedKind && !currentKind && kinds ? (
              <Alert color="yellow" variant="light">
                <Text size="xs">
                  This component uses "{selectedKind}", which is not a known visualisation
                  kind. Pick one below to rebind it.
                </Text>
              </Alert>
            ) : null}

            {/* Editing an existing component: the kind is already chosen, so the
                catalogue of alternatives is reference material and starts collapsed.
                Creating one: the picker is the next thing to do and stays open. */}
            {mode === 'edit' && currentKind ? (
              <Disclosure
                title="Change visualisation"
                count={recommendedKinds.length + otherKinds.length}
                forceOpen={Boolean(search.trim())}
              >
                {kindPicker}
              </Disclosure>
            ) : (
              kindPicker
            )}

            {/* The shape this kind reads, with a downloadable example, for the
                kinds whose input a spreadsheet user cannot guess. */}
            {descriptor?.expected_shape ? (
              <ExpectedShapeHelp
                label={descriptor.label}
                shape={descriptor.expected_shape}
                whyNot={whyNotLines(scoreMap.get(descriptor.viz_kind))}
              />
            ) : null}
          </Stack>
        </BuilderSection>
      </BuilderSections>

      {/* Bindings start folded once every required role has a column:
          the state a component arrives in from the catalog, with
          nothing left to do here. */}
      {selectedKind ? (
        <BuilderSections
          builder="advanced_viz"
          required={
            isTree
              ? // A tree's steps open: the one it needs, and the ones that
                // say what else it can do.
                ['phylo-tree', 'phylo-metadata', 'phylo-view']
              : allRequiredBound
                ? []
                : ['bindings']
          }
        >
          {isTree ? (
            <>
              <PhyloTreeSection
                project={phyloProject}
                merged={mergedPreset}
                wfId={wfId}
                setVizOverride={setVizOverride}
              />
              <PhyloMetadataSection
                project={phyloProject}
                merged={mergedPreset}
                dcId={dcId}
                wfId={wfId}
                setVizOverride={setVizOverride}
                bindings={
                  schemaError ? (
                    <Alert color="red" title="Failed to load the table's schema">
                      {schemaError}
                    </Alert>
                  ) : schemaDcId && schemaOf === schemaDcId && schema ? (
                    roleFields
                  ) : (
                    <Text size="sm" c="dimmed">
                      Loading the table’s columns…
                    </Text>
                  )
                }
              />
              <PhyloViewSection
                merged={mergedPreset}
                setVizOverride={setVizOverride}
                metadataSchema={schemaDcId && schemaOf === schemaDcId ? schema : null}
                taxonCol={typeof columnMapping.taxon === 'string' ? columnMapping.taxon : null}
              />
            </>
          ) : null}
          {/* A tree's bindings are columns of its tip metadata, shown in
              that step; every other kind binds its own table here. */}
          {!isTree ? (
            <BuilderSection
              value="bindings"
              icon="mdi:link-variant"
              title="Column bindings"
              subtitle="The column each role of the visualization reads"
            >
              <Stack gap="xs">
                {schemaError ? (
                  <Alert color="red" title="Failed to load DC schema">
                    {schemaError}
                  </Alert>
                ) : !dcId ? (
                  <Alert color="yellow">Pick a data collection in step 1 first.</Alert>
                ) : !schema ? (
                  <Text size="sm" c="dimmed">Loading DC schema…</Text>
                ) : (
                  roleFields
                )}
              </Stack>
            </BuilderSection>
          ) : null}

          {isTree ? (
            <PhyloReadsSection
              project={phyloProject}
              merged={mergedPreset}
              wfId={wfId}
              setVizOverride={setVizOverride}
              columnMapping={columnMapping}
              patchRoles={patchRoles}
            />
          ) : null}

          <BuilderSection
            value="viz-controls"
            icon="tabler:adjustments-horizontal"
            title="Viz controls"
            subtitle="Where viewers find this visualization's settings"
          >
            <Stack gap={6}>
              <SegmentedControl
                fullWidth
                value={config.controls_placement || 'auto'}
                onChange={(v: string) =>
                  patchConfig({ controls_placement: v === 'auto' ? null : v })
                }
                data={[
                  { value: 'auto', label: 'Auto' },
                  { value: 'right', label: 'Right' },
                  { value: 'top', label: 'Top' },
                  { value: 'popover', label: 'Behind icon' },
                ]}
                data-testid="advanced-viz-controls-placement"
              />
              <Text size="xs" c="dimmed">
                Auto: beside the plot when the tile spans its row, above it when it is
                narrower, behind the settings icon on a minimal card or a small tile.
                The icon folds a docked panel away.
              </Text>
            </Stack>
          </BuilderSection>

          <BuilderSection
            value="roles"
            icon="mdi:information-outline"
            title="Roles reference"
            subtitle="What each role means and the column types it accepts"
          >
            <Table withTableBorder withColumnBorders striped fz="xs" layout="auto">
              <Table.Thead>
                <Table.Tr>
                  <Table.Th style={{ whiteSpace: 'nowrap', width: '1%' }}>Role</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap', width: '1%' }}>Type</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap', width: '96px' }}>Required</Table.Th>
                  <Table.Th>Description</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {requiredRoles
                  .filter(
                    ([role]) =>
                      !liveEmbedding || (role !== 'dim_1' && role !== 'dim_2'),
                  )
                  .map(([role, accepted, description]) =>
                    exampleInputRow(role, simplifyDtypes(accepted), description, true),
                  )}
                {selectedKind === 'sunburst'
                  ? exampleInputRow(
                      'ranks',
                      'any (≥2, ordered)',
                      'Hierarchy columns from root to leaf.',
                      true,
                    )
                  : null}
                {selectedKind === 'sankey'
                  ? exampleInputRow(
                      'step columns',
                      'any (≥2, ordered)',
                      'Ordered categorical levels the flow passes through.',
                      true,
                    )
                  : null}
                {liveEmbedding
                  ? exampleInputRow(
                      'compute_method',
                      'choice',
                      'Dimensionality reduction: pca / umap / tsne / pcoa.',
                      true,
                    )
                  : null}
                {optionalRoles.map(([role, accepted, description]) =>
                  exampleInputRow(role, simplifyDtypes(accepted), description, false),
                )}
              </Table.Tbody>
            </Table>
          </BuilderSection>

          <DescriptionSection />
          <PlacementSection />
        </BuilderSections>
      ) : null}

      {selectedKind === 'record_card' ? (
        <RecordCardLinkSettings
          config={effectiveConfig}
          idCol={typeof columnMapping.id === 'string' ? columnMapping.id : null}
          onChange={setOverrideFields}
        />
      ) : null}

      {selectedKind === 'spatial_cells' ? (
        <SpatialCellsSettings config={effectiveConfig} onChange={setOverrideFields} />
      ) : null}

      {selectedKind && isProteinKind(selectedKind) ? (
        <ProteinBindingSettings
          vizKind={selectedKind}
          config={effectiveConfig}
          onChange={setOverrideFields}
        />
      ) : null}
    </Stack>
  );

  // Same two-panel shell as the other builders: every control on the left, the
  // live preview sticky on the right. Until a kind is picked (and a collection
  // bound) the right panel holds the shared empty state instead of nothing, so
  // the layout does not jump when the preview arrives.
  const preview =
    selectedKind && wfId && dcId ? (
      <AdvancedVizPreview
        vizKind={selectedKind}
        columnMapping={columnMapping}
        wfId={wfId}
        dcId={dcId}
        bindingsValid={validation.ok && !treeMissing}
        onReady={setPreviewReady}
        presetConfig={mergedPreset}
        onVizControlChange={setVizOverride}
      />
    ) : (
      <PreviewPanel
        minHeight={520}
        empty
        emptyMessage={
          selectedKind
            ? 'Pick a data collection to see a live preview.'
            : 'Pick a visualisation on the left to see a live preview.'
        }
      />
    );

  return <DesignShell formSlot={form} previewSlot={preview} />;
};

export default AdvancedVizBuilder;
