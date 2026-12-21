/**
 * The Project Builder's draft: the project a reader assembles from a folder
 * (workflows, each holding data collections, and the links between those
 * collections), the reducer every edit goes through, and the rules `POST
 * /projects/builder/template` enforces, checked here first so the page can
 * say what is wrong before asking the server.
 *
 * The shapes mirror the HTTP contract of `/depictio/api/v1/projects/builder/*`
 * (`BuilderDcDraft`, `BuilderWorkflowDraft`, `BuilderProjectDraft`, contract
 * v2). The reducer's state adds what only the page needs (a stable id per
 * workflow, the repository metadata last fetched, the files and the schema
 * each collection matched), and `toProjectDraft` strips it before anything is
 * sent.
 *
 * What the server can build is not fixed: `GET /builder/capabilities` lists
 * the collection types, table formats, reader options and link targets it
 * takes. A type it does not have is offered disabled and never sent; until
 * the capabilities are read, the page assumes the v1 builder
 * (`fallbackBuilderCapabilities`).
 *
 * A draft is kept in localStorage per data root, so a refresh does not lose
 * the work. The private bucket's connection details never enter the draft:
 * they stay in the page's state.
 */

import type {
  BuilderBaseCollection,
  BuilderCapabilities,
  BuilderRepoMetadata,
  BuilderRunsRegex,
  BuilderScanEdit,
  BuilderSourceEdit,
  BuilderWorkflowEdit,
  BuilderTemplateBaseEdits,
  BuilderTemplateDescription,
  RunStorageIn,
} from './api';
import { groupRunCollections } from './runFolderReport';
import type { RunCollectionEntry } from './runFolderReport';

// ── Contract shapes ─────────────────────────────────────────────────────────

export type BuilderDcType =
  | 'table'
  | 'multiqc'
  | 'image'
  | 'indexed_file'
  | 'geojson'
  | 'phylogeny'
  | 'genomic_tracks'
  | 'bioimage';

/** Every type, in the order the type picker lists them. */
export const BUILDER_DC_TYPES: readonly BuilderDcType[] = [
  'table',
  'multiqc',
  'image',
  'indexed_file',
  'genomic_tracks',
  'bioimage',
  'geojson',
  'phylogeny',
];

/** The types every server builds: what the picker offers until the server's
 *  capabilities say more. */
const CORE_DC_TYPES: readonly BuilderDcType[] = [
  'table',
  'multiqc',
  'image',
  'indexed_file',
  'geojson',
  'phylogeny',
];

/** Types that read exactly one file (the server refuses a scan for them). */
export const SINGLE_FILE_DC_TYPES: ReadonlySet<BuilderDcType> = new Set<BuilderDcType>([
  'geojson',
  'phylogeny',
]);

/** Types whose metatype can be set by hand (automatic otherwise). */
export const METATYPE_DC_TYPES: ReadonlySet<BuilderDcType> = new Set<BuilderDcType>([
  'table',
  'image',
  'genomic_tracks',
]);

/** Null/absent is automatic: one file is Metadata, a scan Aggregate. */
export type BuilderMetatype = 'Metadata' | 'Aggregate';

export type BuilderScanMode = 'single' | 'recursive';

/** A `{name}` placeholder of a scan regex and the regex its value matches:
 *  each becomes a column of the collection (e.g. the sample, from its
 *  folder). */
export interface BuilderWildcard {
  name: string;
  regex: string;
}

/** Reader options of a table: polars `read_csv` arguments for csv/tsv, and
 *  `sheet_name` (the one sheet read) for an Excel workbook. */
export interface BuilderReaderOptions {
  has_header?: boolean;
  skip_rows?: number;
  comment_prefix?: string;
  null_values?: string[];
  quote_char?: string;
  decimal_comma?: boolean;
  sheet_name?: string;
  /** Rows after the header that are not data (qiime2's `#q2:types`). */
  skip_rows_after_header?: number;
  /** Names for the columns: a header that is missing or one name short. */
  new_columns?: string[];
  truncate_ragged_lines?: boolean;
}

/** The table formats the text reader options apply to. */
export const READER_FORMATS: ReadonlySet<string> = new Set(['csv', 'tsv']);

/** The table formats read from a workbook: `sheet_name` is their only option. */
export const EXCEL_FORMATS: ReadonlySet<string> = new Set(['xls', 'xlsx']);

/** A table read from a SpatialData store (a capability-gated table format). */
export const SPATIALDATA_FORMAT = 'spatialdata';

/** The coordinate system every map defaults to. */
export const DEFAULT_CRS = 'EPSG:4326';

export type BuilderSpatialCoordinates = 'auto' | 'obsm' | 'region';

/** Which parts of a SpatialData store a table collection reads. */
export interface BuilderSpatialDataTableSource {
  /** `tables/<name>`; the server defaults to `tables/table`. */
  table?: string;
  /** `images/<name>`. */
  image?: string | null;
  coordinates?: BuilderSpatialCoordinates;
  genes?: string[];
  layer?: string | null;
}

export interface BuilderTableProps {
  kind: 'table';
  format: string;
  separator?: string | null;
  columns_description?: Record<string, string>;
  /** csv/tsv only. */
  reader?: BuilderReaderOptions | null;
  /** Map coordinates: both or none. */
  lat_column?: string | null;
  lon_column?: string | null;
  crs?: string | null;
  /** Required iff `format` is `spatialdata`. */
  spatialdata?: BuilderSpatialDataTableSource | null;
}

export interface BuilderMultiQCProps {
  kind: 'multiqc';
}

export interface BuilderImageProps {
  kind: 'image';
  /** The table listing the images: csv, tsv, parquet, ..., or `mixed`. */
  format: string;
  separator?: string | null;
  image_column: string;
  /** Folder of the images, relative to the data root. */
  local_images_path?: string | null;
  /** `s3://...`: where `depictio ingest` uploads the images. */
  s3_base_folder?: string | null;
  /** csv/tsv only. */
  reader?: BuilderReaderOptions | null;
  columns_description?: Record<string, string>;
  /** Pixels, 50 to 1000. */
  thumbnail_size?: number | null;
  /** Image extensions to accept (`.png`...). */
  supported_formats?: string[] | null;
}

export interface BuilderIndexedFileProps {
  kind: 'indexed_file';
  format: string;
  index_suffix?: string | null;
  sample_regex?: string | null;
  sample_col?: string;
  assembly?: string | null;
  max_file_size_mb?: number;
}

export interface BuilderGeoJSONProps {
  kind: 'geojson';
  feature_id_key: string;
}

export interface BuilderPhylogenyProps {
  kind: 'phylogeny';
  format: 'newick' | 'nexus';
  ladderize?: boolean;
  metadata_dc_tag?: string | null;
  metadata_taxon_column?: string | null;
  tip_label_strategy?: 'taxon' | 'first_token';
}

/** A reference genome the server has no preset for. Each `*_uri` is a path
 *  relative to the data root, or an `https://` or `s3://` location. */
export interface BuilderCustomAssembly {
  name: string;
  display_name?: string | null;
  aliases?: string[];
  twobit_uri?: string | null;
  chrom_sizes_uri?: string | null;
  fasta_uri?: string | null;
  fai_uri?: string | null;
  gzi_uri?: string | null;
  refname_aliases_uri?: string | null;
}

/** The manifest-table columns a genomic tracks collection can map. */
export const TRACK_COLUMN_FIELDS = [
  'uri_column',
  'sample_column',
  'format_column',
  'index_column',
  'name_column',
  'color_column',
  'category_column',
  'order_column',
  'track_id_column',
] as const;

export type BuilderTrackColumnField = (typeof TRACK_COLUMN_FIELDS)[number];

/** Genomic tracks: a manifest table, one row per track file. */
export interface BuilderGenomicTracksProps {
  kind: 'genomic_tracks';
  /** The MANIFEST's format (csv, tsv, parquet...). */
  format: string;
  separator?: string | null;
  uri_column?: string;
  sample_column?: string | null;
  format_column?: string | null;
  index_column?: string | null;
  name_column?: string | null;
  color_column?: string | null;
  category_column?: string | null;
  order_column?: string | null;
  track_id_column?: string | null;
  default_format?: string | null;
  /** A preset of the server (`capabilities.genomic_tracks.assemblies`), or a
   *  custom one. */
  assembly: string | BuilderCustomAssembly;
  /** The folder relative URIs resolve against, relative to the data root:
   *  absent for the manifest's own folder, `''` for the data root. */
  tracks_base_path?: string | null;
}

export type BuilderBioimageFormat = 'ome-zarr' | 'ome-tiff' | 'spatialdata';

export const BUILDER_BIOIMAGE_FORMATS: readonly BuilderBioimageFormat[] = [
  'ome-zarr',
  'ome-tiff',
  'spatialdata',
];

export interface BuilderBioimageProps {
  kind: 'bioimage';
  format: BuilderBioimageFormat;
  /** Null: any version. */
  ngff_version?: '0.4' | '0.5' | null;
  /** Default true; false only references the files (the server must see the
   *  same path). */
  upload?: boolean;
  /** `images/<name>` of a store; required for `spatialdata`. */
  image_path?: string | null;
}

export type BuilderDcProps =
  | BuilderTableProps
  | BuilderMultiQCProps
  | BuilderImageProps
  | BuilderIndexedFileProps
  | BuilderGeoJSONProps
  | BuilderPhylogenyProps
  | BuilderGenomicTracksProps
  | BuilderBioimageProps;

export interface BuilderDcDraft {
  /** Unique across the whole project. */
  tag: string;
  description?: string;
  type: BuilderDcType;
  mode: BuilderScanMode;
  /** Single mode: the file, relative to the data root (POSIX). */
  path?: string | null;
  /** Recursive mode: matched against each file's name first, against its
   *  path relative to the data root when it contains a `/`. */
  regex?: string | null;
  /** What the reader typed, kept in step with `regex`; never read by the
   *  server. */
  glob?: string | null;
  /** Recursive, local roots only. */
  max_depth?: number | null;
  /** fnmatch globs; recursive, local roots only. */
  ignore?: string[];
  optional?: boolean;
  /** Null/absent: automatic. Table, image and genomic tracks only. */
  metatype?: BuilderMetatype | null;
  /** Recursive only: the `{name}` placeholders of `regex`. */
  wildcards?: BuilderWildcard[];
  props: BuilderDcProps;
}

export type BuilderCatalogName = 'nf-core' | 'workflowhub' | 'smk-wf-catalog';

export const BUILDER_CATALOGS: readonly BuilderCatalogName[] = [
  'nf-core',
  'workflowhub',
  'smk-wf-catalog',
];

export interface BuilderWorkflowCatalog {
  name: BuilderCatalogName;
  url: string;
}

export type BuilderWorkflowStructure = 'flat' | 'sequencing-runs';

export interface BuilderWorkflowDraft {
  /** Unique within the project. */
  name: string;
  /** Lowercase: python, r, nextflow, snakemake, galaxy, ... */
  engine: string;
  engine_version?: string | null;
  version?: string | null;
  repository_url?: string | null;
  catalog?: BuilderWorkflowCatalog | null;
  structure: BuilderWorkflowStructure;
  /** Required for `sequencing-runs`: which sub-folders are runs. */
  runs_regex?: string | null;
  data_collections: BuilderDcDraft[];
}

export type BuilderLinkResolver = 'direct' | 'sample_mapping' | 'pattern' | 'regex' | 'wildcard';

export const BUILDER_LINK_RESOLVERS: readonly BuilderLinkResolver[] = [
  'direct',
  'sample_mapping',
  'pattern',
  'regex',
  'wildcard',
];

/** A dashboard filter on one collection that follows another. The target's
 *  type is derived server-side from the target collection. */
export interface BuilderLinkDraft {
  source_tag: string;
  source_column: string;
  target_tag: string;
  resolver?: BuilderLinkResolver;
  /** The target column (table, image), `sample_name` (MultiQC), the sample
   *  column (genomic tracks). */
  target_field?: string | null;
  /** Resolver `pattern` only; holds `{sample}`. */
  pattern?: string | null;
  description?: string | null;
}

/** The types a link may read from. */
export const LINK_SOURCE_TYPES: ReadonlySet<BuilderDcType> = new Set<BuilderDcType>([
  'table',
  'image',
  'genomic_tracks',
]);

export interface BuilderProjectDraft {
  name: string;
  description?: string;
  is_public?: boolean;
  realtime?: boolean;
  data_management_platform_project_url?: string | null;
  workflows: BuilderWorkflowDraft[];
  links?: BuilderLinkDraft[];
}

/** Where the files are: an absolute local path or an `s3://` location, with
 *  the private bucket's connection details when it needs them. */
export interface BuilderRootSpec {
  data_root: string;
  storage?: RunStorageIn | null;
}

// ── Page state ──────────────────────────────────────────────────────────────

export interface BuilderWorkflowState extends BuilderWorkflowDraft {
  /** Stable across renames; never sent. */
  id: string;
  /** The repository metadata last fetched, for display; never sent. */
  meta?: BuilderRepoMetadata | null;
  /** A workflow of the shipped template the draft edits: its settings are
   *  the template's, and `data_collections` holds only what the reader adds
   *  to it (the server adds them to the template's workflow of that name). */
  fromTemplate?: boolean;
}

/** The shipped template a draft edits, and what the reader changed of it.
 *  The template itself is never rewritten: the server re-reads it and applies
 *  these edits (`project_builder.overlay`), so what is not edited stays as it
 *  ships, recipes, conditionals and dashboards included. */
export interface BuilderBaseState {
  /** The template as `POST /builder/from_template` described it. */
  template: BuilderTemplateDescription;
  /** Collections the reader removed; what is built from them follows
   *  (`baseRemoved`). */
  remove: string[];
  scans: Record<string, BuilderScanEdit>;
  sources: Record<string, Record<string, BuilderSourceEdit>>;
  /** What a fork changed of the template's workflows, by name. */
  workflows: Record<string, BuilderWorkflowEdit>;
  /** Values of the template's variables (`METADATA_FILE`...), sent as the
   *  run's variables. */
  variables: Record<string, string>;
}

export interface BuilderProjectFields {
  name: string;
  description: string;
  is_public: boolean;
  realtime: boolean;
  /** Optional: the project's page on a data management platform. */
  data_management_platform_project_url: string;
}

export interface BuilderState {
  version: 1;
  project: BuilderProjectFields;
  workflows: BuilderWorkflowState[];
  activeWorkflowId: string;
  /** Between collections of any workflow, by tag. */
  links: BuilderLinkDraft[];
  /** The files each collection matched when it was saved, by tag: the file
   *  tree tags them. Never sent. */
  claimed: Record<string, string[]>;
  /** column → dtype of each collection's first file when it was saved, by
   *  tag: the link editor's column pickers. Never sent. */
  schemas: Record<string, Record<string, string>>;
  /** Next workflow id number. */
  nextId: number;
  /** The shipped template this draft edits; absent for a draft of its own. */
  base?: BuilderBaseState | null;
}

/** The workflow every draft starts with, so a single-workflow project never
 *  has to think about workflows at all. */
export const DEFAULT_WORKFLOW_NAME = 'main';
export const DEFAULT_ENGINE = 'python';
/** Sub-folders treated as runs when a workflow switches to sequencing runs. */
const DEFAULT_RUNS_REGEX = 'run_.*';

/** Whether what the first-level folders of a data root look like says "these are
 *  sequencing runs", enough to start the first workflow as one. Stricter than the
 *  regex alone, which any two look-alike folders give (``fastqc``, ``multiqc``
 *  share ``^[a-z]+$``): at least two runs, every run name numbered or dated
 *  (``run_2026-11-03``, ``batch07``), and the runs are at least half of the
 *  folders (a ``notes`` folder beside them is fine). The reader can still switch
 *  to flat, and ``Detect`` stays as before. */
export function acceptsRunsDefault(found: BuilderRunsRegex | null | undefined): boolean {
  if (!found?.regex || found.runs.length < 2) return false;
  if (!found.runs.every((name) => /\d/.test(name))) return false;
  return found.runs.length * 2 >= found.folders;
}

function newWorkflow(id: string, name: string): BuilderWorkflowState {
  return {
    id,
    name,
    engine: DEFAULT_ENGINE,
    structure: 'flat',
    data_collections: [],
  };
}

export const EMPTY_PROJECT_FIELDS: BuilderProjectFields = {
  name: '',
  description: '',
  is_public: false,
  realtime: false,
  data_management_platform_project_url: '',
};

export function initialBuilderState(): BuilderState {
  return {
    version: 1,
    project: { ...EMPTY_PROJECT_FIELDS },
    workflows: [newWorkflow('wf-0', DEFAULT_WORKFLOW_NAME)],
    activeWorkflowId: 'wf-0',
    links: [],
    claimed: {},
    schemas: {},
    nextId: 1,
  };
}

// ── Capabilities ────────────────────────────────────────────────────────────

/** The table formats every server reads. */
const CORE_TABLE_FORMATS: readonly string[] = ['csv', 'tsv', 'parquet', 'feather', 'xls', 'xlsx'];

/** What the page assumes until the server says what it builds, or when it
 *  cannot: the v1 builder (the six core types, the core table formats, no
 *  reader options nor links, realtime status unknown). */
export function fallbackBuilderCapabilities(
  mode: 'server' | 'standalone' = 'server',
): BuilderCapabilities {
  return {
    mode,
    dc_types: CORE_DC_TYPES.map((type) => ({ type, available: true, reason: null })),
    table_formats: [...CORE_TABLE_FORMATS],
    reader_options: [],
    link_target_types: [],
    realtime: { events_enabled: null, reason: null },
    genomic_tracks: null,
    bioimage: null,
  };
}

export interface DcTypeAvailability {
  type: BuilderDcType;
  available: boolean;
  /** Why not; null when available. */
  reason: string | null;
}

/** Whether the server builds `type`, and why not. A type it does not list
 *  is unavailable. */
export function dcTypeAvailability(
  type: BuilderDcType,
  capabilities: BuilderCapabilities,
): DcTypeAvailability {
  const listed = capabilities.dc_types.find((t) => t.type === type);
  if (!listed) {
    return { type, available: false, reason: 'This server does not build this kind of collection.' };
  }
  if (listed.available) return { type, available: true, reason: null };
  return { type, available: false, reason: listed.reason || 'Not available on this server.' };
}

/** The types the picker lists (available or not, as the server reports
 *  them), in the picker's order. */
export function offeredDcTypes(capabilities: BuilderCapabilities): BuilderDcType[] {
  const listed = new Set(capabilities.dc_types.map((t) => t.type));
  return BUILDER_DC_TYPES.filter((type) => listed.has(type));
}

/** True when a link may target a collection of `type`. */
function linkTargetAllowed(type: BuilderDcType, capabilities: BuilderCapabilities): boolean {
  return capabilities.link_target_types.includes(type);
}

// ── Lookups ─────────────────────────────────────────────────────────────────

export interface LocatedDc {
  workflowId: string;
  dc: BuilderDcDraft;
}

/** Every collection of the project, with the workflow holding it. */
export function allBuilderDcs(state: BuilderState): LocatedDc[] {
  return state.workflows.flatMap((w) =>
    w.data_collections.map((dc) => ({ workflowId: w.id, dc })),
  );
}

export function findBuilderDc(state: BuilderState, tag: string): LocatedDc | null {
  return allBuilderDcs(state).find((l) => l.dc.tag === tag) ?? null;
}

// ── The shipped template a draft edits ──────────────────────────────────────

export interface LocatedBaseCollection {
  /** The workflow of the template that holds it. */
  workflow: string;
  collection: BuilderBaseCollection;
}

/** Every collection of the template, removed or not. */
export function baseCollections(base: BuilderBaseState | null | undefined): LocatedBaseCollection[] {
  if (!base) return [];
  return base.template.workflows.flatMap((w) =>
    w.collections.map((collection) => ({ workflow: w.name, collection })),
  );
}

/** `tag -> why` of the template collections taken out: those the reader
 *  removed, and each one built from a removed one (the server's closure). */
export function baseRemoved(base: BuilderBaseState | null | undefined): Map<string, string> {
  const removed = new Map<string, string>();
  if (!base) return removed;
  const all = baseCollections(base);
  for (const tag of base.remove) removed.set(tag, 'Removed');
  let changed = true;
  while (changed) {
    changed = false;
    for (const { collection } of all) {
      if (removed.has(collection.tag)) continue;
      const gone = collection.needs.filter((t) => removed.has(t));
      if (gone.length) {
        removed.set(collection.tag, `Built from ${gone.join(', ')}`);
        changed = true;
      }
    }
  }
  return removed;
}

/** The template collections that stay. */
export function baseKept(base: BuilderBaseState | null | undefined): LocatedBaseCollection[] {
  const removed = baseRemoved(base);
  return baseCollections(base).filter(({ collection }) => !removed.has(collection.tag));
}

/** What a data folder holds for a template collection, from its plan:
 *  `found` (files there), `empty` (required, none yet: created empty),
 *  `absent` (optional, or left out by the template for this run). */
export type CollectionFolderStatus = 'found' | 'empty' | 'absent';

/** Each collection the plan names, with what the folder holds for it. */
export function collectionFolderStatus(
  collections: ReadonlyArray<RunCollectionEntry>,
): Map<string, CollectionFolderStatus> {
  const status = new Map<string, CollectionFolderStatus>();
  const groups = groupRunCollections(collections);
  for (const dc of groups.optional) status.set(dc.data_collection_tag, 'absent');
  for (const dc of groups.missing) status.set(dc.data_collection_tag, 'empty');
  for (const dc of groups.ready) status.set(dc.data_collection_tag, 'found');
  return status;
}

/** The slice of a plan row (`FromRunDCPreview`) the match summary reads. */
export interface CollectionPlanRow {
  kind: 'scan' | 'recipe';
  matched: number;
  status: string;
  recipe?: { sources: ReadonlyArray<{ kind: 'file' | 'collection' | 'url'; matched: number }> } | null;
}

/** One line on what a template collection reads, from its plan row: the
 *  files it matched, or why there are none to list. Null when there is
 *  nothing to say (no plan row for a plain scan). A table built from other
 *  collections says so rather than showing an empty file list. */
export function collectionMatchSummary(
  collection: Pick<BuilderBaseCollection, 'kind' | 'needs'>,
  row: CollectionPlanRow | null | undefined,
): string | null {
  const noun = (n: number) => `${n} file${n === 1 ? '' : 's'}`;
  if (!row) {
    return collection.kind === 'recipe' || collection.kind === 'derived'
      ? 'Built from other collections, no file of its own'
      : null;
  }
  if (row.status === 'pruned') return 'Left out: not in this run';
  if (row.kind === 'recipe') {
    const sources = row.recipe?.sources ?? [];
    const fromFiles = sources.filter((s) => s.kind === 'file');
    if (sources.length > 0 && fromFiles.length === 0 && sources.every((s) => s.kind === 'collection')) {
      return 'Built from other collections, no file of its own';
    }
    const files = fromFiles.reduce((sum, s) => sum + s.matched, 0);
    if (files > 0) return `Built from ${noun(files)}`;
    if (sources.some((s) => s.kind === 'url')) return 'Reads an address at ingestion';
    return row.status === 'ok' ? 'Built from other collections, no file of its own' : 'No file found yet';
  }
  if (row.matched > 0) return noun(row.matched);
  return row.status === 'ok' ? 'Files are listed at ingestion' : 'No file found yet';
}

const TEMPLATE_VARIABLE = /\{([A-Za-z_][A-Za-z0-9_]*)\}/g;

/** The collection as `/match` reads it, for a file or scan the reader
 *  repointed: its edited location, the template's wildcards. Null when it
 *  cannot be matched here: not read from files, or the location still names a
 *  template variable the server resolves only when it creates the project. */
export function baseCollectionDraft(
  collection: BuilderBaseCollection,
  location: string,
): BuilderDcDraft | null {
  const text = location.trim();
  if (!text || (collection.kind !== 'file' && collection.kind !== 'scan')) return null;
  const wildcards = collection.wildcard_defs ?? [];
  const known = new Set(collection.wildcards);
  const unresolved = [...text.matchAll(TEMPLATE_VARIABLE)].some((m) => !known.has(m[1]));
  if (unresolved) return null;
  // Matching lists files only: a MultiQC draft reads no schema and no store.
  const draft: BuilderDcDraft = {
    tag: collection.tag,
    type: 'multiqc',
    mode: collection.kind === 'file' ? 'single' : 'recursive',
    props: { kind: 'multiqc' },
  };
  if (collection.kind === 'file') draft.path = text;
  else {
    draft.regex = text;
    if (wildcards.length) draft.wildcards = wildcards.map((w) => ({ name: w.name, regex: w.regex }));
  }
  return draft;
}

/** "Only the found": the template collections to take out so the project
 *  keeps those the folder has files for. The one rule the New project dialog
 *  (its Create and its hand-off) and the builder's selector both apply, so
 *  they never disagree:
 *  - a collection the plan does not name is one the template leaves out for
 *    this folder (a route this run did not take, a variable left unset): it
 *    goes too, as one not in this run;
 *  - a collection a found one is built from stays, even without files of its
 *    own: removing it would take the found one out with it. */
export function scopeRemovals(
  template: BuilderTemplateDescription,
  status: ReadonlyMap<string, CollectionFolderStatus>,
): string[] {
  const all = template.workflows.flatMap((w) => w.collections);
  const byTag = new Map(all.map((c) => [c.tag, c]));
  const needed = new Set<string>();
  const visit = (tag: string) => {
    for (const need of byTag.get(tag)?.needs ?? []) {
      if (needed.has(need)) continue;
      needed.add(need);
      visit(need);
    }
  };
  for (const c of all) if (status.get(c.tag) === 'found') visit(c.tag);
  if (status.size === 0) return [];
  return all.filter((c) => status.get(c.tag) !== 'found' && !needed.has(c.tag)).map((c) => c.tag);
}

/** What the folder holds for one template collection, given its plan's
 *  statuses: one the plan does not name is left out for this folder. Null
 *  while there is no plan. */
export function folderStatusOf(
  status: ReadonlyMap<string, CollectionFolderStatus>,
  tag: string,
): CollectionFolderStatus | null {
  if (status.size === 0) return null;
  return status.get(tag) ?? 'absent';
}

/** The template collections built from `tag`, directly or not. */
export function baseDependants(base: BuilderBaseState | null | undefined, tag: string): string[] {
  if (!base) return [];
  const probe: BuilderBaseState = { ...base, remove: [...base.remove, tag] };
  const before = baseRemoved(base);
  return [...baseRemoved(probe).keys()].filter((t) => t !== tag && !before.has(t));
}

/** One collection of the project, the reader's or the template's. */
export interface ProjectCollection {
  tag: string;
  type: string;
  /** Null for a template collection whose workflow the draft does not hold. */
  workflowId: string | null;
  template: boolean;
}

/** Every collection the project will have: the reader's, then the template's
 *  that stay. What links and tags are checked against. */
function projectCollections(state: BuilderState): ProjectCollection[] {
  const own = allBuilderDcs(state).map(({ workflowId, dc }) => ({
    tag: dc.tag,
    type: dc.type as string,
    workflowId,
    template: false,
  }));
  const byName = new Map(state.workflows.map((w) => [w.name, w.id]));
  const template = baseKept(state.base).map(({ workflow, collection }) => ({
    tag: collection.tag,
    type: collection.type,
    workflowId: byName.get(workflow) ?? null,
    template: true,
  }));
  return [...own, ...template];
}

export function findProjectCollection(state: BuilderState, tag: string): ProjectCollection | null {
  return projectCollections(state).find((c) => c.tag === tag) ?? null;
}

/** What is sent as `base` with the draft; null for a draft of its own. */
export function toBaseEdits(state: BuilderState): BuilderTemplateBaseEdits | null {
  const { base } = state;
  if (!base) return null;
  const removed = baseRemoved(base);
  const scans: Record<string, BuilderScanEdit> = {};
  for (const [tag, edit] of Object.entries(base.scans)) {
    if (!removed.has(tag)) scans[tag] = edit;
  }
  const sources: Record<string, Record<string, BuilderSourceEdit>> = {};
  for (const [tag, refs] of Object.entries(base.sources)) {
    if (!removed.has(tag) && Object.keys(refs).length) sources[tag] = refs;
  }
  return {
    template_id: base.template.template_id,
    remove: [...base.remove],
    scans,
    sources,
    workflows: { ...(base.workflows ?? {}) },
  };
}

/** The template variables the reader set, blanks left out. */
export function baseVariables(state: BuilderState): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [name, value] of Object.entries(state.base?.variables ?? {})) {
    if (value.trim()) out[name] = value.trim();
  }
  return out;
}

/** How much of the template the reader changed. */
export function baseEditCounts(state: BuilderState): {
  removed: number;
  repointed: number;
  added: number;
  workflows: number;
} {
  const removed = baseRemoved(state.base).size;
  const repointed = new Set([
    ...Object.keys(state.base?.scans ?? {}),
    ...Object.entries(state.base?.sources ?? {})
      .filter(([, refs]) => Object.keys(refs).length)
      .map(([tag]) => tag),
  ]).size;
  const workflows = Object.keys(state.base?.workflows ?? {}).length;
  return { removed, repointed, added: allBuilderDcs(state).length, workflows };
}

/** True when another collection than `exceptTag` already uses `tag`. */
export function isTagTaken(
  state: BuilderState,
  tag: string,
  exceptTag?: string | null,
): boolean {
  const wanted = tag.trim();
  if (!wanted) return false;
  if (baseCollections(state.base).some(({ collection }) => collection.tag === wanted)) return true;
  return allBuilderDcs(state).some(({ dc }) => dc.tag !== exceptTag && dc.tag.trim() === wanted);
}

/** True when another workflow than `exceptId` already uses `name`. */
export function isWorkflowNameTaken(
  state: BuilderState,
  name: string,
  exceptId?: string | null,
): boolean {
  const wanted = name.trim();
  if (!wanted) return false;
  return state.workflows.some((w) => w.id !== exceptId && w.name.trim() === wanted);
}

/** `base`, else `base_2`, `base_3`... whichever no other collection uses. */
export function uniqueTag(state: BuilderState, base: string, exceptTag?: string | null): string {
  const stem = base.trim() || 'data_collection';
  if (!isTagTaken(state, stem, exceptTag)) return stem;
  let n = 2;
  while (isTagTaken(state, `${stem}_${n}`, exceptTag)) n += 1;
  return `${stem}_${n}`;
}

/** `base`, else `base_2`, `base_3`... whichever no workflow uses. */
function uniqueWorkflowName(state: BuilderState, base: string): string {
  const stem = base.trim() || 'workflow';
  if (!isWorkflowNameTaken(state, stem)) return stem;
  let n = 2;
  while (isWorkflowNameTaken(state, `${stem}_${n}`)) n += 1;
  return `${stem}_${n}`;
}

function isHttpUrl(value: string): boolean {
  return /^https?:\/\//.test(value);
}

/** A file's stem as a snake_case tag: `results/Sample-Counts.tsv` gives
 *  `sample_counts`. */
export function tagFromPath(path: string): string {
  const base = path.split('/').filter(Boolean).pop() ?? path;
  const stem = base
    .replace(/\.(gz|bz2|zst|xz)$/i, '')
    .replace(/\.ome\.(tiff?|zarr)$/i, '')
    .replace(/\.[^.]+$/, '');
  return (
    stem
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '_')
      .replace(/^_+|_+$/g, '') || 'data_collection'
  );
}

/** A tag for a scanned collection, from its pattern rather than from one of
 *  its files: a folder that varies (a run, a sample) never names it. The
 *  file stem, prefixed by the nearest fixed folder; a name that varies takes
 *  that folder alone, else its extension. Examples: "counts" for the pattern
 *  that finds counts.tsv at any depth, "star_quant" for quant.sf under
 *  star/<sample>/. Mirrors `_tag_for_glob` on the server. */
export function tagFromGlob(glob: string): string {
  const parts = glob.split('/').filter((p) => p && p !== '.');
  const name = parts.pop() ?? '';
  const fixed = parts.filter((p) => !p.includes('*'));
  const folder = fixed.length ? tagFromPath(fixed[fixed.length - 1]) : '';
  if (name.includes('*')) {
    if (folder) return folder;
    // `*.tsv` is "tsv", `*_counts.tsv` is "counts".
    return tagFromPath(name.replace(/\*/g, '').replace(/^\./, ''));
  }
  const stem = tagFromPath(name);
  return folder && !stem.includes(folder) ? `${folder}_${stem}` : stem;
}

/** Tags of the table collections, for a phylogeny's metadata table. */
export function tableTags(state: BuilderState, exceptTag?: string | null): string[] {
  return allBuilderDcs(state)
    .filter(({ dc }) => dc.type === 'table' && dc.tag !== exceptTag)
    .map(({ dc }) => dc.tag);
}

/** A `*.zarr` folder: read as one store, never opened. */
export function isStorePath(path: string): boolean {
  return /\.zarr$/i.test(path.trim().replace(/\/+$/, ''));
}

const TRACK_FILE = /\.(bw|bigwig|bb|bigbed|bam|cram|bedgraph|narrowpeak|broadpeak|gff3|gtf|bed|vcf)(\.gz)?$/i;

/** A genomic track file (bigWig, BAM, VCF, BED...), as opposed to a table
 *  listing tracks. */
export function isTrackFilePath(path: string): boolean {
  return TRACK_FILE.test(path.trim());
}

/** Whether a genomic tracks collection points at track files instead of a
 *  manifest: the file it was picked from (its one file, or the example a scan
 *  was generalised from) is a track. Ticking more tracks turns the collection
 *  into a scan of them, which needs a manifest just the same. */
export function readsTrackFiles(dc: Pick<BuilderDcDraft, 'path'>): boolean {
  return Boolean(dc.path && isTrackFilePath(dc.path));
}

/** The table format a file name suggests, and its separator. */
function formatFromPath(path: string): { format: string; separator: string | null } {
  const name = path.toLowerCase().replace(/\/+$/, '').replace(/\.(gz|bz2|zst|xz)$/, '');
  if (name.endsWith('.tsv') || name.endsWith('.tab') || name.endsWith('.txt')) {
    return { format: 'tsv', separator: '\t' };
  }
  if (name.endsWith('.csv')) return { format: 'csv', separator: ',' };
  if (name.endsWith('.parquet')) return { format: 'parquet', separator: null };
  if (name.endsWith('.feather') || name.endsWith('.arrow')) {
    return { format: 'feather', separator: null };
  }
  if (name.endsWith('.xlsx')) return { format: 'xlsx', separator: null };
  if (name.endsWith('.xls')) return { format: 'xls', separator: null };
  if (name.endsWith('.zarr')) return { format: SPATIALDATA_FORMAT, separator: null };
  const ext = name.match(/\.([a-z0-9]+)$/)?.[1];
  return { format: ext ?? 'csv', separator: ext ? null : ',' };
}

/** The server's indexed-file format for a file name (IndexedFileFormat): VCF
 *  unless the extension says otherwise; any other bgzipped table is tabix. */
function indexedFormatOf(path: string): string {
  const name = path.toLowerCase();
  const byExtension: [RegExp, string][] = [
    [/\.vcf(\.gz)?$/, 'vcf'],
    [/\.bam$/, 'bam'],
    [/\.(bw|bigwig)$/, 'bigwig'],
    [/\.(bb|bigbed)$/, 'bigbed'],
    [/\.hic$/, 'hic'],
    [/\.gff3?(\.gz)?$/, 'gff3'],
    [/\.(fa|fasta|fna)$/, 'fasta'],
    [/\.gz$/, 'tabix'],
  ];
  return byExtension.find(([pattern]) => pattern.test(name))?.[1] ?? 'vcf';
}

/** The assembly a genomic tracks collection starts with when the server
 *  lists no presets (standalone: the presets live in the API). */
export const DEFAULT_FREE_ASSEMBLY = 'hg38';

/** Properties seeded with what the server offers: a genomic tracks
 *  collection's assembly starts as `hg38` when there are no presets to pick
 *  from. */
export function seedPropsForCapabilities(
  props: BuilderDcProps,
  capabilities: BuilderCapabilities,
): BuilderDcProps {
  if (
    props.kind === 'genomic_tracks' &&
    props.assembly === '' &&
    (capabilities.genomic_tracks?.assemblies ?? []).length === 0
  ) {
    return { ...props, assembly: DEFAULT_FREE_ASSEMBLY };
  }
  return props;
}

/** The bioimage format of a path: OME-TIFF for `*.ome.tif(f)`, else the
 *  format given when it is one, else OME-Zarr. */
export function bioimageFormatOf(path: string | null | undefined, format?: string | null): BuilderBioimageFormat {
  if (/\.ome\.tiff?$/i.test(path ?? '')) return 'ome-tiff';
  if (format && (BUILDER_BIOIMAGE_FORMATS as readonly string[]).includes(format)) {
    return format as BuilderBioimageFormat;
  }
  return 'ome-zarr';
}

/** Fresh properties for `type`, seeded from what is known of the file. */
export function defaultDcProps(
  type: BuilderDcType,
  hint: { format?: string | null; separator?: string | null; path?: string | null } = {},
): BuilderDcProps {
  const guessed = hint.path ? formatFromPath(hint.path) : null;
  const format = hint.format ?? guessed?.format ?? 'csv';
  const separator = hint.separator ?? guessed?.separator ?? null;
  switch (type) {
    case 'table':
      return format === SPATIALDATA_FORMAT
        ? { kind: 'table', format, spatialdata: {} }
        : { kind: 'table', format, separator };
    case 'multiqc':
      return { kind: 'multiqc' };
    case 'image':
      return { kind: 'image', format, separator, image_column: '' };
    case 'indexed_file':
      return { kind: 'indexed_file', format: indexedFormatOf(hint.path ?? '') };
    case 'geojson':
      return { kind: 'geojson', feature_id_key: '' };
    case 'phylogeny': {
      const nexus = /\.(nex|nexus)$/i.test(hint.path ?? '');
      return { kind: 'phylogeny', format: nexus ? 'nexus' : 'newick', ladderize: true };
    }
    case 'genomic_tracks': {
      // The manifest's format: the path's when it is a table, else TSV (a
      // track file was picked; its manifest is still to come).
      const path = hint.path ?? '';
      const manifest =
        path && !isTrackFilePath(path) && !isStorePath(path)
          ? formatFromPath(path)
          : { format: 'tsv', separator: '\t' };
      return {
        kind: 'genomic_tracks',
        format: manifest.format,
        separator: manifest.separator,
        uri_column: 'uri',
        assembly: '',
      };
    }
    case 'bioimage':
      return { kind: 'bioimage', format: bioimageFormatOf(hint.path, hint.format), upload: true };
    default:
      return { kind: 'table', format, separator };
  }
}

// ── Links ───────────────────────────────────────────────────────────────────

/** The resolver a link to a collection of `targetType` starts with. */
export function defaultLinkResolver(targetType: BuilderDcType | null | undefined): BuilderLinkResolver {
  return targetType === 'multiqc' ? 'sample_mapping' : 'direct';
}

/** The columns a collection's rows will have: its files' schema, then one
 *  column per scan wildcard, which ingestion fills from each file's path. */
export function builderDcColumns(
  dc: BuilderDcDraft | null | undefined,
  schema: Record<string, string> | null | undefined,
): string[] {
  const columns = Object.keys(schema ?? {});
  if (dc?.mode === 'recursive') {
    for (const wildcard of dc.wildcards ?? []) {
      const name = wildcard.name.trim();
      if (name && !columns.includes(name)) columns.push(name);
    }
  }
  return columns;
}

/** What each declared wildcard of a scan captures in `location` (the file's
 *  path below the data root): the pattern is tried against the name, then
 *  against ever longer trailing parts of the path, as ingestion does. A
 *  wildcard the pattern does not use, or a pattern that does not match, gives
 *  nothing. */
export function builderWildcardValues(
  pattern: string,
  wildcards: ReadonlyArray<{ name: string; regex: string }>,
  location: string,
): Record<string, string> {
  if (!pattern || wildcards.length === 0) return {};
  let named = pattern;
  const names: string[] = [];
  for (const wildcard of wildcards) {
    const name = wildcard.name.trim();
    const regex = wildcard.regex.trim();
    const placeholder = `{${name}}`;
    const first = named.indexOf(placeholder);
    if (first < 0 || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(name) || !regex) continue;
    const rest = named.slice(first + placeholder.length).split(placeholder).join(`(?:${regex})`);
    named = `${named.slice(0, first)}(?<${name}>${regex})${rest}`;
    names.push(name);
  }
  if (names.length === 0) return {};
  let compiled: RegExp;
  try {
    // Python's `re.match`: anchored at the start only.
    compiled = new RegExp(`^(?:${named})`);
  } catch {
    return {};
  }
  const parts = location.replace(/\\/g, '/').split('/');
  for (let start = parts.length - 1; start >= 0; start -= 1) {
    const match = compiled.exec(parts.slice(start).join('/'));
    if (match?.groups) {
      const out: Record<string, string> = {};
      for (const name of names) out[name] = match.groups[name] ?? '';
      return out;
    }
  }
  return {};
}

/** The target field a link to `target` starts with: `sample_name` for
 *  MultiQC, the sample column of genomic tracks, else the source column when
 *  the target has it. */
export function defaultLinkTargetField(
  target: BuilderDcDraft | { type: string; props?: undefined } | null | undefined,
  sourceColumn: string,
  targetColumns: string[] = [],
): string | null {
  if (!target) return null;
  if (target.type === 'multiqc') return 'sample_name';
  if (target.props?.kind === 'genomic_tracks') return target.props.sample_column?.trim() || null;
  if (sourceColumn && targetColumns.includes(sourceColumn)) return sourceColumn;
  return null;
}

/** Collections a link may read from: tables, images and genomic tracks. */
export function linkSourceTags(state: BuilderState): string[] {
  return projectCollections(state)
    .filter((c) => LINK_SOURCE_TYPES.has(c.type as BuilderDcType))
    .map((c) => c.tag);
}

/** Collections a link from `sourceTag` may target: any other whose type the
 *  server takes as a link target. */
export function linkTargetTags(
  state: BuilderState,
  capabilities: BuilderCapabilities,
  sourceTag: string | null,
): string[] {
  return projectCollections(state)
    .filter((c) => c.tag !== sourceTag && linkTargetAllowed(c.type as BuilderDcType, capabilities))
    .map((c) => c.tag);
}

/** A fresh link: the first source and target that fit. */
export function newLinkDraft(state: BuilderState, capabilities: BuilderCapabilities): BuilderLinkDraft {
  const source = linkSourceTags(state)[0] ?? '';
  const targetTag = linkTargetTags(state, capabilities, source || null)[0] ?? '';
  const targetType = targetTag ? findProjectCollection(state, targetTag)?.type : undefined;
  // The reader's own collection knows its properties; a template one only its type.
  const own = targetTag ? findBuilderDc(state, targetTag)?.dc : undefined;
  const target = own ?? (targetType ? { type: targetType } : null);
  return {
    source_tag: source,
    source_column: '',
    target_tag: targetTag,
    resolver: defaultLinkResolver(targetType as BuilderDcType | undefined),
    target_field: defaultLinkTargetField(target, ''),
  };
}

// ── Reducer ─────────────────────────────────────────────────────────────────

export type BuilderWorkflowPatch = Partial<
  Omit<BuilderWorkflowState, 'id' | 'data_collections'>
>;

export type BuilderAction =
  | { type: 'project/patch'; patch: Partial<BuilderProjectFields> }
  | { type: 'workflow/add'; name?: string }
  | { type: 'workflow/patch'; id: string; patch: BuilderWorkflowPatch }
  | { type: 'workflow/remove'; id: string }
  | { type: 'workflow/select'; id: string }
  | {
      type: 'dc/save';
      workflowId: string;
      dc: BuilderDcDraft;
      /** The tag of the collection being edited; absent for a new one. */
      originalTag?: string | null;
      /** The files the collection matched, for the file tree. */
      files?: string[];
      /** column → dtype of its first file, for the link editor. */
      schema?: Record<string, string> | null;
    }
  | { type: 'dc/remove'; tag: string }
  | { type: 'dc/move'; tag: string; workflowId: string }
  | { type: 'dc/schema'; tag: string; schema: Record<string, string> }
  | { type: 'link/add'; link: BuilderLinkDraft }
  | { type: 'link/patch'; index: number; patch: Partial<BuilderLinkDraft> }
  | { type: 'link/remove'; index: number }
  | { type: 'base/remove'; tag: string }
  | { type: 'base/restore'; tag: string }
  /** `edit` null: back to the template's location. */
  | { type: 'base/scan'; tag: string; edit: BuilderScanEdit | null }
  | { type: 'base/source'; tag: string; ref: string; edit: BuilderSourceEdit | null }
  | { type: 'base/variable'; name: string; value: string }
  /** A field null: back to the template's. */
  | { type: 'base/workflow'; name: string; patch: Partial<Record<WorkflowEditKey, string | null>> }
  | { type: 'state/replace'; state: BuilderState };

function mapDcs(
  state: BuilderState,
  fn: (dc: BuilderDcDraft) => BuilderDcDraft,
): BuilderWorkflowState[] {
  return state.workflows.map((w) => ({ ...w, data_collections: w.data_collections.map(fn) }));
}

/** Every edit of the draft. An edit the rules refuse (a tag another
 *  collection uses, removing the last workflow, an unknown id) returns the
 *  state unchanged. */
export function builderReducer(state: BuilderState, action: BuilderAction): BuilderState {
  switch (action.type) {
    case 'project/patch':
      return { ...state, project: { ...state.project, ...action.patch } };

    case 'workflow/add': {
      const id = `wf-${state.nextId}`;
      const name = uniqueWorkflowName(state, action.name ?? `workflow_${state.workflows.length + 1}`);
      return {
        ...state,
        workflows: [...state.workflows, newWorkflow(id, name)],
        activeWorkflowId: id,
        nextId: state.nextId + 1,
      };
    }

    case 'workflow/patch': {
      // A template workflow's settings are the template's.
      if (!state.workflows.some((w) => w.id === action.id && !w.fromTemplate)) return state;
      return {
        ...state,
        workflows: state.workflows.map((w) => {
          if (w.id !== action.id) return w;
          const next: BuilderWorkflowState = { ...w, ...action.patch };
          if (action.patch.structure === 'flat') next.runs_regex = null;
          if (action.patch.structure === 'sequencing-runs' && !next.runs_regex) {
            next.runs_regex = DEFAULT_RUNS_REGEX;
          }
          return next;
        }),
      };
    }

    case 'workflow/remove': {
      if (state.workflows.length <= 1) return state;
      const doomed = state.workflows.find((w) => w.id === action.id);
      if (!doomed || doomed.fromTemplate) return state;
      const workflows = state.workflows.filter((w) => w.id !== action.id);
      const claimed = { ...state.claimed };
      const schemas = { ...state.schemas };
      for (const dc of doomed.data_collections) {
        delete claimed[dc.tag];
        delete schemas[dc.tag];
      }
      return {
        ...state,
        workflows,
        claimed,
        schemas,
        activeWorkflowId:
          state.activeWorkflowId === action.id ? workflows[0].id : state.activeWorkflowId,
      };
    }

    case 'workflow/select':
      if (!state.workflows.some((w) => w.id === action.id)) return state;
      return { ...state, activeWorkflowId: action.id };

    case 'dc/save': {
      const tag = action.dc.tag.trim();
      const original = action.originalTag ?? null;
      if (!tag) return state;
      if (!state.workflows.some((w) => w.id === action.workflowId)) return state;
      if (isTagTaken(state, tag, original)) return state;
      const dc: BuilderDcDraft = { ...action.dc, tag };
      const holder = original ? findBuilderDc(state, original) : null;
      const renamed = Boolean(original && holder && original !== tag);

      let workflows = state.workflows.map((w) => {
        if (holder && w.id === holder.workflowId && w.id === action.workflowId) {
          // Edited in place: keep its position.
          return {
            ...w,
            data_collections: w.data_collections.map((d) => (d.tag === original ? dc : d)),
          };
        }
        if (holder && w.id === holder.workflowId) {
          return { ...w, data_collections: w.data_collections.filter((d) => d.tag !== original) };
        }
        if (w.id === action.workflowId) {
          return { ...w, data_collections: [...w.data_collections, dc] };
        }
        return w;
      });

      let { links } = state;
      if (renamed) {
        // A phylogeny reading the renamed table follows it, and so do links.
        workflows = mapDcs({ ...state, workflows }, (d) =>
          d.props.kind === 'phylogeny' && d.props.metadata_dc_tag === original
            ? { ...d, props: { ...d.props, metadata_dc_tag: tag } }
            : d,
        );
        links = links.map((l) => ({
          ...l,
          source_tag: l.source_tag === original ? tag : l.source_tag,
          target_tag: l.target_tag === original ? tag : l.target_tag,
        }));
      }

      const claimed = { ...state.claimed };
      const previous = original ? claimed[original] : undefined;
      if (original) delete claimed[original];
      claimed[tag] = action.files ?? previous ?? (dc.mode === 'single' && dc.path ? [dc.path] : []);

      const schemas = { ...state.schemas };
      const previousSchema = original ? schemas[original] : undefined;
      if (original) delete schemas[original];
      const schema = action.schema ?? previousSchema;
      if (schema) schemas[tag] = schema;
      return { ...state, workflows, links, claimed, schemas };
    }

    case 'dc/remove': {
      // Links reading it stay, flagged, for the reader to repoint or drop.
      if (!findBuilderDc(state, action.tag)) return state;
      const claimed = { ...state.claimed };
      const schemas = { ...state.schemas };
      delete claimed[action.tag];
      delete schemas[action.tag];
      return {
        ...state,
        claimed,
        schemas,
        workflows: state.workflows.map((w) => ({
          ...w,
          data_collections: w.data_collections.filter((d) => d.tag !== action.tag),
        })),
      };
    }

    case 'dc/move': {
      const located = findBuilderDc(state, action.tag);
      if (!located || located.workflowId === action.workflowId) return state;
      if (!state.workflows.some((w) => w.id === action.workflowId)) return state;
      return {
        ...state,
        workflows: state.workflows.map((w) => {
          if (w.id === located.workflowId) {
            return {
              ...w,
              data_collections: w.data_collections.filter((d) => d.tag !== action.tag),
            };
          }
          if (w.id === action.workflowId) {
            return { ...w, data_collections: [...w.data_collections, located.dc] };
          }
          return w;
        }),
      };
    }

    case 'dc/schema':
      if (!findBuilderDc(state, action.tag)) return state;
      return { ...state, schemas: { ...state.schemas, [action.tag]: action.schema } };

    case 'link/add':
      return { ...state, links: [...state.links, action.link] };

    case 'link/patch':
      if (!state.links[action.index]) return state;
      return {
        ...state,
        links: state.links.map((l, i) => (i === action.index ? { ...l, ...action.patch } : l)),
      };

    case 'link/remove':
      if (!state.links[action.index]) return state;
      return { ...state, links: state.links.filter((_, i) => i !== action.index) };

    case 'base/remove': {
      const { base } = state;
      if (!base || base.remove.includes(action.tag)) return state;
      if (!baseCollections(base).some(({ collection }) => collection.tag === action.tag)) return state;
      return { ...state, base: { ...base, remove: [...base.remove, action.tag] } };
    }

    case 'base/restore': {
      const { base } = state;
      if (!base || !base.remove.includes(action.tag)) return state;
      return { ...state, base: { ...base, remove: base.remove.filter((t) => t !== action.tag) } };
    }

    case 'base/scan': {
      const { base } = state;
      if (!base) return state;
      const scans = { ...base.scans };
      if (action.edit) scans[action.tag] = action.edit;
      else delete scans[action.tag];
      return { ...state, base: { ...base, scans } };
    }

    case 'base/source': {
      const { base } = state;
      if (!base) return state;
      const refs = { ...(base.sources[action.tag] ?? {}) };
      if (action.edit) refs[action.ref] = action.edit;
      else delete refs[action.ref];
      const sources = { ...base.sources, [action.tag]: refs };
      if (!Object.keys(refs).length) delete sources[action.tag];
      return { ...state, base: { ...base, sources } };
    }

    case 'base/workflow': {
      const { base } = state;
      if (!base || !base.template.workflows.some((w) => w.name === action.name)) return state;
      const next: BuilderWorkflowEdit = { ...(base.workflows?.[action.name] ?? {}) };
      for (const key of WORKFLOW_EDIT_KEYS) {
        if (!(key in action.patch)) continue;
        const value = action.patch[key];
        if (value === null || value === undefined) delete next[key];
        else next[key] = value;
      }
      const workflows = { ...(base.workflows ?? {}), [action.name]: next };
      if (!Object.keys(next).length) delete workflows[action.name];
      return { ...state, base: { ...base, workflows } };
    }

    case 'base/variable': {
      const { base } = state;
      if (!base) return state;
      return { ...state, base: { ...base, variables: { ...base.variables, [action.name]: action.value } } };
    }

    case 'state/replace':
      return action.state;

    default:
      return state;
  }
}

// ── What is sent ────────────────────────────────────────────────────────────

/** Options of the functions that write what is sent. */
export interface BuilderSendOptions {
  /** The data root is an `s3://` location. */
  remote?: boolean;
  /** What the server builds: when given, nothing it does not take is sent
   *  (a collection of an unavailable type, a reader option it does not
   *  allow, a link to a target type it refuses, realtime it cannot honour). */
  capabilities?: BuilderCapabilities | null;
}

const blankToNull = (value: string | null | undefined): string | null => {
  const trimmed = value?.trim();
  return trimmed ? trimmed : null;
};

const nonBlankList = (values: string[] | null | undefined): string[] =>
  (values ?? []).map((v) => v.trim()).filter(Boolean);

function describedColumns(
  described: Record<string, string> | null | undefined,
): Record<string, string> | null {
  const kept = Object.entries(described ?? {}).filter(([column, text]) => column.trim() && text.trim());
  return kept.length ? Object.fromEntries(kept.map(([column, text]) => [column, text.trim()])) : null;
}

/** The reader options as sent: csv/tsv (and the sheet of a workbook), defaults
 *  and blanks dropped, and only the options the server allows when it says which. */
export function normalizeReaderOptions(
  reader: BuilderReaderOptions | null | undefined,
  format: string,
  allowed?: readonly string[] | null,
): BuilderReaderOptions | null {
  const fmt = format.trim().toLowerCase();
  const ok = (key: keyof BuilderReaderOptions) => !allowed || allowed.includes(key);
  if (reader && EXCEL_FORMATS.has(fmt)) {
    const sheet = blankToNull(reader.sheet_name);
    return sheet && ok('sheet_name') ? { sheet_name: sheet } : null;
  }
  if (!reader || !READER_FORMATS.has(fmt)) return null;
  const out: BuilderReaderOptions = {};
  if (reader.has_header === false && ok('has_header')) out.has_header = false;
  if (
    typeof reader.skip_rows === 'number' &&
    Number.isInteger(reader.skip_rows) &&
    reader.skip_rows > 0 &&
    ok('skip_rows')
  ) {
    out.skip_rows = reader.skip_rows;
  }
  const comment = blankToNull(reader.comment_prefix);
  if (comment && ok('comment_prefix')) out.comment_prefix = comment;
  const nulls = nonBlankList(reader.null_values);
  if (nulls.length && ok('null_values')) out.null_values = nulls;
  if (reader.quote_char && ok('quote_char')) out.quote_char = reader.quote_char;
  if (reader.decimal_comma === true && ok('decimal_comma')) out.decimal_comma = true;
  if (
    typeof reader.skip_rows_after_header === 'number' &&
    Number.isInteger(reader.skip_rows_after_header) &&
    reader.skip_rows_after_header > 0 &&
    ok('skip_rows_after_header')
  ) {
    out.skip_rows_after_header = reader.skip_rows_after_header;
  }
  const names = nonBlankList(reader.new_columns);
  if (names.length && ok('new_columns')) out.new_columns = names;
  if (reader.truncate_ragged_lines === true && ok('truncate_ragged_lines')) {
    out.truncate_ragged_lines = true;
  }
  return Object.keys(out).length ? out : null;
}

function normalizeAssembly(
  assembly: string | BuilderCustomAssembly | null | undefined,
): string | BuilderCustomAssembly {
  if (!assembly || typeof assembly === 'string') return (assembly ?? '').trim();
  const out: BuilderCustomAssembly = { name: assembly.name.trim() };
  const display = blankToNull(assembly.display_name);
  if (display) out.display_name = display;
  const aliases = nonBlankList(assembly.aliases);
  if (aliases.length) out.aliases = aliases;
  for (const key of [
    'twobit_uri',
    'chrom_sizes_uri',
    'fasta_uri',
    'fai_uri',
    'gzi_uri',
    'refname_aliases_uri',
  ] as const) {
    const value = blankToNull(assembly[key]);
    if (value) out[key] = value;
  }
  return out;
}

function normalizeProps(dc: BuilderDcDraft, options: BuilderSendOptions): BuilderDcProps {
  const props =
    dc.props && dc.props.kind === dc.type ? dc.props : defaultDcProps(dc.type, { path: dc.path });
  const allowedReader = options.capabilities ? options.capabilities.reader_options : null;
  switch (props.kind) {
    case 'table': {
      const format = props.format.trim() || 'csv';
      const out: BuilderTableProps = { kind: 'table', format };
      const spatial = format === SPATIALDATA_FORMAT;
      const sep = props.separator ?? null;
      if (sep && !spatial) out.separator = sep;
      const described = describedColumns(props.columns_description);
      if (described) out.columns_description = described;
      const reader = normalizeReaderOptions(props.reader, format, allowedReader);
      if (reader) out.reader = reader;
      const lat = blankToNull(props.lat_column);
      const lon = blankToNull(props.lon_column);
      if (lat && lon && !spatial) {
        out.lat_column = lat;
        out.lon_column = lon;
        const crs = blankToNull(props.crs);
        if (crs) out.crs = crs;
      }
      if (spatial) {
        const source = props.spatialdata ?? {};
        const sd: BuilderSpatialDataTableSource = {};
        const table = blankToNull(source.table);
        const image = blankToNull(source.image);
        const layer = blankToNull(source.layer);
        const genes = nonBlankList(source.genes);
        if (table) sd.table = table;
        if (image) sd.image = image;
        if (source.coordinates && source.coordinates !== 'auto') sd.coordinates = source.coordinates;
        if (genes.length) sd.genes = genes;
        if (layer) sd.layer = layer;
        out.spatialdata = sd;
      }
      return out;
    }
    case 'multiqc':
      return { kind: 'multiqc' };
    case 'image': {
      const format = props.format.trim() || 'csv';
      const out: BuilderImageProps = {
        kind: 'image',
        format,
        image_column: props.image_column.trim(),
      };
      if (props.separator) out.separator = props.separator;
      const local = blankToNull(props.local_images_path);
      const s3 = blankToNull(props.s3_base_folder);
      if (local) out.local_images_path = local;
      if (s3) out.s3_base_folder = s3;
      const reader = normalizeReaderOptions(props.reader, format, allowedReader);
      if (reader) out.reader = reader;
      const described = describedColumns(props.columns_description);
      if (described) out.columns_description = described;
      if (typeof props.thumbnail_size === 'number') out.thumbnail_size = props.thumbnail_size;
      const extensions = nonBlankList(props.supported_formats);
      if (extensions.length) out.supported_formats = extensions;
      return out;
    }
    case 'indexed_file': {
      const out: BuilderIndexedFileProps = {
        kind: 'indexed_file',
        format: props.format.trim() || 'vcf',
      };
      const suffix = blankToNull(props.index_suffix);
      const sampleRegex = blankToNull(props.sample_regex);
      const assembly = blankToNull(props.assembly);
      if (suffix) out.index_suffix = suffix;
      if (sampleRegex) out.sample_regex = sampleRegex;
      if (props.sample_col?.trim()) out.sample_col = props.sample_col.trim();
      if (assembly) out.assembly = assembly;
      if (typeof props.max_file_size_mb === 'number' && props.max_file_size_mb > 0) {
        out.max_file_size_mb = props.max_file_size_mb;
      }
      return out;
    }
    case 'geojson':
      return { kind: 'geojson', feature_id_key: props.feature_id_key.trim() };
    case 'phylogeny': {
      const out: BuilderPhylogenyProps = { kind: 'phylogeny', format: props.format };
      if (props.ladderize !== undefined) out.ladderize = props.ladderize;
      const meta = blankToNull(props.metadata_dc_tag);
      if (meta) {
        out.metadata_dc_tag = meta;
        const column = blankToNull(props.metadata_taxon_column);
        if (column) out.metadata_taxon_column = column;
      }
      if (props.tip_label_strategy) out.tip_label_strategy = props.tip_label_strategy;
      return out;
    }
    case 'genomic_tracks': {
      const format = props.format.trim() || 'tsv';
      const out: BuilderGenomicTracksProps = {
        kind: 'genomic_tracks',
        format,
        assembly: normalizeAssembly(props.assembly),
      };
      if (props.separator && READER_FORMATS.has(format)) out.separator = props.separator;
      for (const field of TRACK_COLUMN_FIELDS) {
        const value = blankToNull(props[field]);
        if (value) out[field] = value;
      }
      const defaultFormat = blankToNull(props.default_format);
      if (defaultFormat) out.default_format = defaultFormat;
      // `''` is meaningful (the data root); absent is the manifest's folder.
      if (typeof props.tracks_base_path === 'string') {
        out.tracks_base_path = props.tracks_base_path.trim().replace(/^\/+|\/+$/g, '');
      }
      return out;
    }
    case 'bioimage': {
      const out: BuilderBioimageProps = { kind: 'bioimage', format: props.format };
      const zarr = props.format !== 'ome-tiff';
      if (zarr && (props.ngff_version === '0.4' || props.ngff_version === '0.5')) {
        out.ngff_version = props.ngff_version;
      }
      if (props.upload === false) out.upload = false;
      const imagePath = blankToNull(props.image_path);
      if (zarr && imagePath) out.image_path = imagePath;
      return out;
    }
    default:
      return props;
  }
}

/** One collection as the server reads it: trimmed, empty optional fields
 *  dropped, and only the fields its mode uses. On an `s3://` root the local
 *  walk bounds (`max_depth`, `ignore`) are dropped: S3 scans list the whole
 *  prefix. */
export function normalizeDcDraft(dc: BuilderDcDraft, options: BuilderSendOptions = {}): BuilderDcDraft {
  const out: BuilderDcDraft = {
    tag: dc.tag.trim(),
    type: dc.type,
    mode: dc.mode,
    props: normalizeProps(dc, options),
  };
  const description = dc.description?.trim();
  if (description) out.description = description;
  if (dc.optional) out.optional = true;
  if (dc.metatype && METATYPE_DC_TYPES.has(dc.type)) out.metatype = dc.metatype;
  if (dc.mode === 'single') {
    out.path = blankToNull(dc.path);
  } else {
    out.regex = blankToNull(dc.regex);
    const glob = blankToNull(dc.glob);
    if (glob) out.glob = glob;
    if (!options.remote) {
      if (typeof dc.max_depth === 'number' && dc.max_depth >= 0) out.max_depth = dc.max_depth;
      const ignore = nonBlankList(dc.ignore);
      if (ignore.length) out.ignore = ignore;
    }
    const wildcards = (dc.wildcards ?? [])
      .map((w) => ({ name: w.name.trim(), regex: w.regex.trim() }))
      .filter((w) => w.name || w.regex);
    if (wildcards.length) out.wildcards = wildcards;
  }
  return out;
}

/** One workflow as the server reads it (no page-only fields). */
function normalizeWorkflowDraft(
  workflow: BuilderWorkflowDraft,
  options: BuilderSendOptions = {},
): BuilderWorkflowDraft {
  const capabilities = options.capabilities;
  const out: BuilderWorkflowDraft = {
    name: workflow.name.trim(),
    engine: (workflow.engine || DEFAULT_ENGINE).trim().toLowerCase(),
    structure: workflow.structure,
    data_collections: workflow.data_collections
      .filter((dc) => !capabilities || dcTypeAvailability(dc.type, capabilities).available)
      .map((dc) => normalizeDcDraft(dc, options)),
  };
  const engineVersion = blankToNull(workflow.engine_version);
  const version = blankToNull(workflow.version);
  const repo = blankToNull(workflow.repository_url);
  if (engineVersion) out.engine_version = engineVersion;
  if (version) out.version = version;
  if (repo) out.repository_url = repo;
  if (workflow.catalog && workflow.catalog.url.trim()) {
    out.catalog = { name: workflow.catalog.name, url: workflow.catalog.url.trim() };
  }
  if (workflow.structure === 'sequencing-runs') out.runs_regex = blankToNull(workflow.runs_regex);
  return out;
}

/** One link as the server reads it. */
function normalizeLinkDraft(link: BuilderLinkDraft): BuilderLinkDraft {
  const out: BuilderLinkDraft = {
    source_tag: link.source_tag.trim(),
    source_column: link.source_column.trim(),
    target_tag: link.target_tag.trim(),
  };
  if (link.resolver) out.resolver = link.resolver;
  const field = blankToNull(link.target_field);
  if (field) out.target_field = field;
  if (link.resolver === 'pattern') {
    const pattern = blankToNull(link.pattern);
    if (pattern) out.pattern = pattern;
  }
  const description = blankToNull(link.description);
  if (description) out.description = description;
  return out;
}

/** The draft as `POST /projects/builder/template` takes it. */
export function toProjectDraft(state: BuilderState, options: BuilderSendOptions = {}): BuilderProjectDraft {
  const capabilities = options.capabilities;
  const draft: BuilderProjectDraft = {
    name: state.project.name.trim(),
    workflows: state.workflows.map((w) => normalizeWorkflowDraft(w, options)),
  };
  const description = state.project.description.trim();
  if (description) draft.description = description;
  if (state.project.is_public) draft.is_public = true;
  if (state.project.realtime && capabilities?.realtime.events_enabled !== false) draft.realtime = true;
  const dmp = blankToNull(state.project.data_management_platform_project_url);
  if (dmp && isHttpUrl(dmp)) draft.data_management_platform_project_url = dmp;

  // The template's collections that stay are the project's too: a link may
  // read from or filter one.
  const sent = new Map<string, string>([
    ...baseKept(state.base).map(({ collection }) => [collection.tag, collection.type] as const),
    ...draft.workflows.flatMap((w) => w.data_collections.map((dc) => [dc.tag, dc.type] as const)),
  ]);
  const links = state.links
    .map(normalizeLinkDraft)
    .filter((l) => {
      const targetType = sent.get(l.target_tag);
      if (!sent.has(l.source_tag) || !targetType) return false;
      return !capabilities || linkTargetAllowed(targetType as BuilderDcType, capabilities);
    });
  if (links.length) draft.links = links;
  return draft;
}

// ── Rules ───────────────────────────────────────────────────────────────────

export interface BuilderIssue {
  /** Errors block the template; warnings only inform. */
  level: 'error' | 'warning';
  code: string;
  message: string;
  workflowId?: string;
  tag?: string;
  /** The link it is about, by position. */
  linkIndex?: number;
}

const WILDCARD_NAME = /^[A-Za-z_]\w*$/;
const TEMPLATE_VARIABLE_NAME = /^[A-Z0-9_]+$/;

/** What is wrong with a scan's wildcards: valid, unique names, each used as
 *  `{name}` in the regex, none read as a template variable. Empty for a
 *  single file (its wildcards are not sent). */
export function wildcardIssues(dc: Pick<BuilderDcDraft, 'mode' | 'regex' | 'wildcards'>): string[] {
  if (dc.mode !== 'recursive') return [];
  const messages: string[] = [];
  const regex = dc.regex ?? '';
  const seen = new Set<string>();
  for (const w of dc.wildcards ?? []) {
    const name = w.name.trim();
    if (!name && !w.regex.trim()) continue;
    if (!name) {
      messages.push('A wildcard has no name.');
      continue;
    }
    if (!WILDCARD_NAME.test(name)) {
      messages.push(`“${name}” is not a wildcard name: letters, digits and _, not starting with a digit.`);
    } else if (TEMPLATE_VARIABLE_NAME.test(name)) {
      messages.push(`Use a lowercase name: {${name}} reads as a template variable.`);
    }
    if (seen.has(name)) messages.push(`Two wildcards are named “${name}”.`);
    seen.add(name);
    if (!w.regex.trim()) messages.push(`Wildcard “${name}” has no regex.`);
    if (!regex.includes(`{${name}}`)) {
      messages.push(`The regex does not use {${name}}: write it where its value sits in the path.`);
    }
  }
  return messages;
}

/** What is wrong with a table's map coordinates: both or none, and two
 *  different columns. */
export function coordinatesIssue(props: BuilderTableProps): string | null {
  const lat = props.lat_column?.trim();
  const lon = props.lon_column?.trim();
  if (props.format === SPATIALDATA_FORMAT) return null;
  if (Boolean(lat) !== Boolean(lon)) return 'Map coordinates need both a latitude and a longitude column.';
  if (lat && lat === lon) return 'Latitude and longitude must be two different columns.';
  return null;
}

/** What is wrong with a genomic tracks collection's assembly. */
export function assemblyIssue(props: BuilderGenomicTracksProps): string | null {
  const { assembly } = props;
  if (typeof assembly === 'string') return assembly.trim() ? null : 'Pick the assembly the tracks are on.';
  if (!assembly.name.trim()) return 'Give the custom assembly a name.';
  return null;
}

export interface BuilderValidateOptions {
  /** The data root is an `s3://` location. */
  remote?: boolean;
  /** What the server builds; without it, nothing is checked against it. */
  capabilities?: BuilderCapabilities | null;
  /** Standalone: images are uploaded by `depictio ingest`, which needs their
   *  S3 folder. */
  mode?: 'server' | 'standalone';
}

/** What the template endpoint would refuse, and what deserves a look. On an
 *  `s3://` root (`remote`) indexed files, images and stores cannot be read. */
export function validateBuilderState(
  state: BuilderState,
  options: BuilderValidateOptions = {},
): BuilderIssue[] {
  const issues: BuilderIssue[] = [];
  const { capabilities } = options;
  const error = (code: string, message: string, extra: Partial<BuilderIssue> = {}) =>
    issues.push({ level: 'error', code, message, ...extra });
  const warn = (code: string, message: string, extra: Partial<BuilderIssue> = {}) =>
    issues.push({ level: 'warning', code, message, ...extra });

  if (!state.project.name.trim()) error('project_name', 'Give the project a name.');
  // Not asked in the builder (nothing reads it yet), only carried from an
  // imported template or draft: a bad one is left out, never a blocker the
  // page offers no field to fix.
  const dmp = state.project.data_management_platform_project_url.trim();
  if (dmp && !isHttpUrl(dmp)) {
    warn('project_dmp_url', 'The data management platform URL is left out: it does not start with http:// or https://.');
  }

  const dcs = allBuilderDcs(state);
  if (dcs.length === 0 && baseKept(state.base).length === 0) {
    error(
      'no_collections',
      state.base
        ? 'Every collection of the template was removed: keep or add at least one.'
        : 'Add at least one data collection.',
    );
  }
  issues.push(...baseIssues(state));

  const names = new Map<string, number>();
  for (const w of state.workflows) {
    const name = w.name.trim();
    if (name) names.set(name, (names.get(name) ?? 0) + 1);
  }
  for (const w of state.workflows) {
    const name = w.name.trim();
    const extra = { workflowId: w.id };
    if (!name) error('workflow_name_empty', 'A workflow has no name.', extra);
    else if ((names.get(name) ?? 0) > 1) {
      error('workflow_name_duplicate', `Two workflows are named “${name}”.`, extra);
    }
    if (w.data_collections.length === 0 && !w.fromTemplate) {
      error(
        'workflow_empty',
        `Workflow “${name || '(unnamed)'}” has no data collection: add one or remove it.`,
        extra,
      );
    }
    if (w.structure === 'sequencing-runs' && !w.runs_regex?.trim()) {
      error(
        'runs_regex_missing',
        `Workflow “${name || '(unnamed)'}” reads sequencing runs: say which folders are runs.`,
        extra,
      );
    }
  }

  const tags = new Map<string, number>();
  for (const { dc } of dcs) {
    const tag = dc.tag.trim();
    if (tag) tags.set(tag, (tags.get(tag) ?? 0) + 1);
  }
  const tables = new Set(dcs.filter(({ dc }) => dc.type === 'table').map(({ dc }) => dc.tag.trim()));
  const reported = new Set<string>();

  const templateTags = new Set(baseCollections(state.base).map(({ collection }) => collection.tag));
  for (const { workflowId, dc } of dcs) {
    const tag = dc.tag.trim();
    const label = tag || '(untagged)';
    const extra = { workflowId, tag: dc.tag };
    if (!tag) error('dc_tag_empty', 'A data collection has no tag.', extra);
    else if (templateTags.has(tag)) {
      error('dc_tag_template', `“${tag}” is a collection of the template: give yours another tag.`, extra);
    } else if ((tags.get(tag) ?? 0) > 1 && !reported.has(tag)) {
      reported.add(tag);
      error('dc_tag_duplicate', `Two data collections are tagged “${tag}”.`, extra);
    }
    if (capabilities) {
      const availability = dcTypeAvailability(dc.type, capabilities);
      if (!availability.available) {
        error('dc_type_unavailable', `“${label}”: ${availability.reason}`, extra);
        continue;
      }
    }
    if (dc.mode === 'single' && !dc.path?.trim()) {
      error('dc_path_missing', `“${label}” has no file.`, extra);
    }
    if (dc.mode === 'recursive' && !dc.regex?.trim()) {
      error('dc_regex_missing', `“${label}” has no scan pattern.`, extra);
    }
    for (const message of wildcardIssues(dc)) {
      error('dc_wildcard_invalid', `“${label}”: ${message}`, extra);
    }
    const props = dc.props;
    if (!props || props.kind !== dc.type) {
      warn('dc_props_reset', `“${label}” will use the default ${dc.type} settings.`, extra);
      continue;
    }
    if (dc.mode === 'recursive' && SINGLE_FILE_DC_TYPES.has(dc.type)) {
      error('single_file_type_scanned', `“${label}” reads one file: a ${dc.type} collection cannot scan.`, extra);
    }
    if (props.kind === 'image' && options.remote) {
      error(
        'image_remote',
        `“${label}” is an image collection: its images are uploaded from a folder on this computer, not an S3 prefix.`,
        extra,
      );
    }
    if (props.kind === 'indexed_file' && options.remote) {
      error(
        'indexed_file_remote',
        `“${label}” is an indexed file: those cannot be read from S3 yet. Use a local folder.`,
        extra,
      );
    }
    if (props.kind === 'table') {
      const coordinates = coordinatesIssue(props);
      if (coordinates) error('table_coordinates', `“${label}”: ${coordinates}`, extra);
      if (props.format === SPATIALDATA_FORMAT) {
        if (capabilities && !capabilities.table_formats.includes(SPATIALDATA_FORMAT)) {
          error('table_format_unavailable', `“${label}”: this server does not read SpatialData tables.`, extra);
        } else if (options.remote) {
          error(
            'spatialdata_remote',
            `“${label}” reads a SpatialData store: stores are read from local folders, not S3.`,
            extra,
          );
        }
      }
    }
    if (props.kind === 'image') {
      if (!props.image_column.trim()) {
        error('image_column_missing', `“${label}”: name the column holding the image paths.`, extra);
      }
      const size = props.thumbnail_size;
      if (typeof size === 'number' && (size < 50 || size > 1000)) {
        error('image_thumbnail_size', `“${label}”: thumbnails are 50 to 1000 pixels.`, extra);
      }
      const s3 = props.s3_base_folder?.trim();
      if (s3 && !s3.startsWith('s3://')) {
        error('image_s3_base_folder', `“${label}”: the S3 folder of the images starts with s3://.`, extra);
      }
      if (!s3 && options.mode === 'standalone' && !options.remote) {
        warn(
          'image_s3_base_folder_missing',
          `“${label}”: depictio ingest uploads the images to an S3 folder; name it, or ingestion stops there.`,
          extra,
        );
      }
    }
    if (props.kind === 'geojson' && !props.feature_id_key.trim()) {
      error('feature_id_key_missing', `“${label}”: name the feature property that identifies each shape.`, extra);
    }
    if (props.kind === 'phylogeny' && props.metadata_dc_tag?.trim()) {
      const meta = props.metadata_dc_tag.trim();
      if (!tables.has(meta)) {
        error(
          'phylogeny_metadata_missing',
          `“${label}” reads its metadata from “${meta}”, which is not a table collection of this project.`,
          extra,
        );
      }
    }
    if (props.kind === 'genomic_tracks') {
      const assembly = assemblyIssue(props);
      if (assembly) error('genomic_tracks_assembly', `“${label}”: ${assembly}`, extra);
      if (!props.uri_column?.trim()) {
        error('genomic_tracks_uri_column', `“${label}”: name the manifest column holding each track's file.`, extra);
      }
      if (readsTrackFiles(dc)) {
        error(
          'genomic_tracks_manifest_is_track',
          `“${label}” reads a track file as its manifest: pick a table listing the tracks, or generate one.`,
          extra,
        );
      }
    }
    if (props.kind === 'bioimage') {
      if (options.remote) {
        error(
          'bioimage_remote',
          `“${label}” is a bioimage collection: stores are read from local folders at ingest, not S3.`,
          extra,
        );
      }
      if (props.format === 'spatialdata' && !props.image_path?.trim()) {
        error('bioimage_image_path', `“${label}”: pick the store's image (images/<name>).`, extra);
      }
    }
  }

  issues.push(...linkIssues(state, capabilities ?? null));
  return issues;
}

/** What is wrong with each link: tags that exist, a source that is a table,
 *  an image or genomic tracks, a target the server takes, a source column, and a pattern
 *  holding `{sample}` for the pattern resolver. */
export function linkIssues(state: BuilderState, capabilities: BuilderCapabilities | null): BuilderIssue[] {
  const issues: BuilderIssue[] = [];
  state.links.forEach((link, linkIndex) => {
    const label = `Link ${linkIndex + 1}`;
    const error = (code: string, message: string) =>
      issues.push({ level: 'error', code, message: `${label}: ${message}`, linkIndex });
    const source = link.source_tag.trim() ? findProjectCollection(state, link.source_tag.trim()) : null;
    const target = link.target_tag.trim() ? findProjectCollection(state, link.target_tag.trim()) : null;
    if (!link.source_tag.trim()) error('link_source_missing', 'pick the collection it filters from.');
    else if (!source) error('link_source_missing', `“${link.source_tag}” is not a collection of this project.`);
    else if (!LINK_SOURCE_TYPES.has(source.type as BuilderDcType)) {
      error('link_source_type', `“${source.tag}” is not a table, image or genomic tracks collection.`);
    }
    if (!link.source_column.trim()) error('link_source_column', 'pick the column it filters on.');
    if (!link.target_tag.trim()) error('link_target_missing', 'pick the collection it filters.');
    else if (!target) error('link_target_missing', `“${link.target_tag}” is not a collection of this project.`);
    else if (source && target.tag === source.tag) error('link_target_same', 'a collection cannot filter itself.');
    else if (capabilities && !linkTargetAllowed(target.type as BuilderDcType, capabilities)) {
      error('link_target_type', `this server cannot filter a ${target.type} collection from a link.`);
    }
    if (link.resolver === 'pattern') {
      const pattern = link.pattern?.trim() ?? '';
      if (!pattern) error('link_pattern', 'the pattern resolver needs a pattern.');
      else if (!pattern.includes('{sample}')) error('link_pattern', 'the pattern must hold {sample}.');
    }
  });
  return issues;
}

/** What is wrong with the edits of the template: a location left blank, a
 *  scan pattern that lost a wildcard a column is read from. */
export function baseIssues(state: BuilderState): BuilderIssue[] {
  const issues: BuilderIssue[] = [];
  const error = (code: string, message: string, tag?: string) =>
    issues.push({ level: 'error', code, message, ...(tag === undefined ? {} : { tag }) });
  const removed = baseRemoved(state.base);
  const byTag = new Map(baseCollections(state.base).map(({ collection }) => [collection.tag, collection]));
  for (const [tag, edit] of Object.entries(state.base?.scans ?? {})) {
    const collection = byTag.get(tag);
    if (!collection || removed.has(tag)) continue;
    const value = (edit.path ?? edit.regex ?? '').trim();
    if (!value) {
      error('base_location_empty', `“${tag}”: give it a location, or reset it to the template's.`, tag);
      continue;
    }
    if (edit.path !== undefined && (/^[/~]/.test(value) || value.includes('://') || value.split('/').includes('..'))) {
      error('base_location_outside', `“${tag}”: a path relative to the folder, without “..”.`, tag);
    }
    if (edit.regex !== undefined) {
      const lost = collection.wildcards.filter((w) => !value.includes(`{${w}}`));
      if (lost.length) {
        error(
          'base_wildcard_lost',
          `“${tag}”: the pattern must keep ${lost.map((w) => `{${w}}`).join(', ')}, which a column is read from.`,
          tag,
        );
      }
    }
  }
  const shippedNames = (state.base?.template.workflows ?? []).map((w) => w.name);
  const finalNames = shippedNames.map((n) => state.base?.workflows?.[n]?.name?.trim() || n);
  for (const [name, edit] of Object.entries(state.base?.workflows ?? {})) {
    const url = edit.repository_url?.trim();
    if (url && !/^https?:\/\/\S+$/.test(url)) {
      error('base_repository_invalid', `Workflow “${name}”: the repository must be an http(s) URL.`);
    }
    const catalogUrl = edit.catalog_url?.trim();
    if (catalogUrl && !/^https?:\/\/\S+$/.test(catalogUrl)) {
      error('base_catalog_invalid', `Workflow “${name}”: the catalog URL must be an http(s) URL.`);
    }
    if (edit.name !== undefined && !WORKFLOW_NAME_PATTERN.test(edit.name.trim())) {
      error('base_workflow_name_invalid', `Workflow “${name}”: the name takes letters, digits, '.', '_' and '-'.`);
    }
    if (edit.version !== undefined && !edit.version.trim()) {
      error('base_workflow_version_empty', `Workflow “${name}”: the version cannot be empty.`);
    }
  }
  if (new Set(finalNames).size !== finalNames.length) {
    error('base_workflow_name_taken', 'Two workflows would have the same name.');
  }
  for (const [tag, refs] of Object.entries(state.base?.sources ?? {})) {
    if (!byTag.has(tag) || removed.has(tag)) continue;
    for (const [ref, edit] of Object.entries(refs)) {
      if (!(edit.path ?? edit.glob_pattern ?? '').trim()) {
        error('base_source_empty', `“${tag}” input “${ref}”: give it a location, or reset it.`, tag);
      }
    }
  }
  return issues;
}

/** The errors among `issues`. */
export function blockingIssues(issues: BuilderIssue[]): BuilderIssue[] {
  return issues.filter((i) => i.level === 'error');
}

// ── Glob ↔ regex ────────────────────────────────────────────────────────────

const REGEX_SPECIAL = new Set(['.', '*', '+', '?', '^', '$', '{', '}', '(', ')', '|', '[', ']', '\\']);

const escapeLiteral = (text: string): string =>
  [...text].map((c) => (REGEX_SPECIAL.has(c) ? `\\${c}` : c)).join('');

/**
 * The scan regex a glob stands for, written for Python's `re.match` (anchored
 * at the start, so only the end gets a `$`). A glob without a `/` matches file
 * names, like the regex it becomes; with one, it matches paths relative to
 * the data root and `*` stops at `/`. A leading `**\/` is dropped: a file-name
 * pattern already reaches every depth.
 */
export function globToRegex(glob: string, wildcards: readonly string[] = []): string {
  let g = glob.trim();
  while (g.startsWith('**/')) g = g.slice(3);
  if (!g) return '';
  const pathLike = g.includes('/');
  let out = '';
  for (let i = 0; i < g.length; i += 1) {
    const c = g[i];
    if (c === '*') {
      if (g[i + 1] === '*') {
        if (g[i + 2] === '/') {
          out += '(?:.*/)?';
          i += 2;
        } else {
          out += '.*';
          i += 1;
        }
      } else {
        out += pathLike ? '[^/]*' : '.*';
      }
    } else if (c === '?') {
      out += pathLike ? '[^/]' : '.';
    } else if (c === '[') {
      const end = g.indexOf(']', i + 2);
      if (end === -1) {
        out += '\\[';
      } else {
        let body = g.slice(i + 1, end);
        if (body.startsWith('!')) body = `^${body.slice(1)}`;
        out += `[${body.replace(/\\/g, '\\\\')}]`;
        i = end;
      }
    } else if (c === '{') {
      const end = g.indexOf('}', i);
      if (end === -1) {
        out += '\\{';
      } else if (wildcards.includes(g.slice(i + 1, end))) {
        // A declared wildcard's placeholder stays one, as the regex spells it.
        out += g.slice(i, end + 1);
        i = end;
      } else {
        const alternatives = g.slice(i + 1, end).split(',').map(escapeLiteral);
        out += `(?:${alternatives.join('|')})`;
        i = end;
      }
    } else {
      out += escapeLiteral(c);
    }
  }
  return `${out}$`;
}

/** A `{name}` wildcard placeholder, as a regex spells it. */
const PLACEHOLDER_ANYWHERE = /\{[A-Za-z_]\w*\}/g;
const PLACEHOLDER_MARK = '\u0000';

/**
 * What is wrong with text typed in the Glob field, or null. A glob says `*`,
 * `?`, `[abc]` and `{a,b}`; regex syntax (`\d`, `(...)`, `[\d.]+` in braces) or
 * a `{name}` that is no declared wildcard would be turned into literals that
 * match nothing, so the page says so and leaves the regex as it is.
 */
export function globIssue(glob: string, wildcards: readonly string[] = []): string | null {
  const g = glob.trim();
  if (!g) return null;
  if (/[\\()|^$]/.test(g) || /\{[^}]*[[\]+?][^}]*\}/.test(g) || /\]\+/.test(g)) {
    return 'This looks like a regex: write it in the Regex field. A glob takes *, ?, [abc] and {a,b}.';
  }
  for (const match of g.matchAll(/\{([A-Za-z_]\w*)\}/g)) {
    if (!wildcards.includes(match[1])) {
      return `{${match[1]}} is a wildcard placeholder: declare the wildcard below and write it in the Regex field, or use * here.`;
    }
  }
  return null;
}

const QUANTIFIERS = new Set(['*', '+', '?', '{']);
const GLOB_SPECIAL = new Set(['*', '?', '[', ']', '{', '}', ',']);

/**
 * The glob a scan regex reads as, when it is that simple: wildcards, literal
 * characters, character classes and plain alternatives. Null for anything a
 * glob cannot say (quantified atoms, nested groups, look-arounds...), which
 * the page shows as a hand-written regex.
 */
export function regexToGlob(regex: string): string | null {
  let r = regex.trim();
  if (!r) return null;
  if (r.startsWith('^')) r = r.slice(1);
  let anchored = false;
  if (r.endsWith('$') && !r.endsWith('\\$')) {
    anchored = true;
    r = r.slice(0, -1);
  }
  // A wildcard placeholder stands for whatever it matches: `*` in the glob.
  r = r.replace(PLACEHOLDER_ANYWHERE, PLACEHOLDER_MARK);
  let out = '';
  let i = 0;
  const next = (n = 0) => r[i + n];
  while (i < r.length) {
    if (r[i] === PLACEHOLDER_MARK) {
      out += '*';
      i += 1;
      continue;
    }
    if (r.startsWith('(?:.*/)?', i)) {
      out += '**/';
      i += 8;
      continue;
    }
    if (r.startsWith('[^/]*', i)) {
      out += '*';
      i += 5;
      continue;
    }
    if (r.startsWith('[^/]', i) && !QUANTIFIERS.has(r[i + 4] ?? '')) {
      out += '?';
      i += 4;
      continue;
    }
    const c = next();
    if (c === '.') {
      const q = next(1);
      if (q === '*') {
        out += '*';
        i += next(2) === '?' ? 3 : 2;
        continue;
      }
      if (q === '+') {
        out += '?*';
        i += next(2) === '?' ? 3 : 2;
        continue;
      }
      if (q && QUANTIFIERS.has(q)) return null;
      out += '?';
      i += 1;
      continue;
    }
    if (c === '\\') {
      const escaped = next(1);
      if (escaped === undefined) return null;
      if (QUANTIFIERS.has(next(2) ?? '')) return null;
      if (escaped === 'd') out += '[0-9]';
      else if (/[A-Za-z0-9]/.test(escaped)) return null;
      else if (GLOB_SPECIAL.has(escaped)) return null;
      else out += escaped;
      i += 2;
      continue;
    }
    if (c === '[') {
      const end = r.indexOf(']', i + 2);
      if (end === -1) return null;
      if (QUANTIFIERS.has(r[end + 1] ?? '')) return null;
      let body = r.slice(i + 1, end);
      if (body.includes('\\')) return null;
      if (body.startsWith('^')) body = `!${body.slice(1)}`;
      out += `[${body}]`;
      i = end + 1;
      continue;
    }
    if (c === '(') {
      const start = r.startsWith('(?:', i) ? i + 3 : r.startsWith('(?', i) ? -1 : i + 1;
      if (start === -1) return null;
      const end = r.indexOf(')', start);
      if (end === -1) return null;
      if (QUANTIFIERS.has(r[end + 1] ?? '')) return null;
      const alternatives = r.slice(start, end).split('|');
      const literals: string[] = [];
      for (const alt of alternatives) {
        const glob = regexToGlob(`${alt}$`);
        if (glob === null || /[*?[{]/.test(glob)) return null;
        literals.push(glob);
      }
      out += literals.length === 1 ? literals[0] : `{${literals.join(',')}}`;
      i = end + 1;
      continue;
    }
    if (c === ')' || c === '|' || c === '^' || c === '$' || c === ']' || c === '{' || c === '}') {
      return null;
    }
    if (QUANTIFIERS.has(c)) return null;
    if (QUANTIFIERS.has(next(1) ?? '')) return null;
    if (GLOB_SPECIAL.has(c)) return null;
    out += c;
    i += 1;
  }
  if (!anchored && !out.endsWith('*')) out += '*';
  return out;
}

// ── Draft persistence ───────────────────────────────────────────────────────

/** What persistence needs of `Storage`; tests hand in a plain object. */
export type BuilderStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

/** Drafts written before the links and the v2 collection fields load as
 *  they are (every new field is optional), so the key keeps its version. */
const BUILDER_DRAFT_KEY_PREFIX = 'depictio:project-builder:draft:v1:';

export function builderDraftKey(dataRoot: string): string {
  return `${BUILDER_DRAFT_KEY_PREFIX}${dataRoot.trim()}`;
}

function defaultStorage(kind: 'localStorage' | 'sessionStorage'): BuilderStorage | null {
  try {
    const storage = (globalThis as Record<string, unknown>)[kind] as BuilderStorage | undefined;
    return storage ?? null;
  } catch {
    // Blocked storage (privacy settings, sandboxed frame) throws on access.
    return null;
  }
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  Boolean(value) && typeof value === 'object' && !Array.isArray(value);

const text = (value: unknown): string => (typeof value === 'string' ? value : '');

/** A non-empty string, else null. */
const textOrNull = (value: unknown): string | null => (typeof value === 'string' && value ? value : null);

function parseDc(raw: unknown): BuilderDcDraft | null {
  if (!isRecord(raw)) return null;
  if (typeof raw.tag !== 'string') return null;
  if (!BUILDER_DC_TYPES.includes(raw.type as BuilderDcType)) return null;
  if (raw.mode !== 'single' && raw.mode !== 'recursive') return null;
  const dc = raw as unknown as BuilderDcDraft;
  const props = isRecord(raw.props) && raw.props.kind === raw.type
    ? (raw.props as unknown as BuilderDcProps)
    : defaultDcProps(dc.type, { path: typeof raw.path === 'string' ? raw.path : null });
  const out: BuilderDcDraft = { ...dc, props };
  if (raw.metatype !== 'Metadata' && raw.metatype !== 'Aggregate') delete out.metatype;
  if (Array.isArray(raw.wildcards)) {
    out.wildcards = raw.wildcards
      .filter(isRecord)
      .map((w) => ({ name: text(w.name), regex: text(w.regex) }));
  } else {
    delete out.wildcards;
  }
  return out;
}

function parseWorkflow(raw: unknown): BuilderWorkflowState | null {
  if (!isRecord(raw)) return null;
  if (typeof raw.id !== 'string' || typeof raw.name !== 'string') return null;
  if (!Array.isArray(raw.data_collections)) return null;
  const dcs = raw.data_collections.map(parseDc);
  if (dcs.some((d) => d === null)) return null;
  return {
    ...(raw as unknown as BuilderWorkflowState),
    engine: typeof raw.engine === 'string' && raw.engine ? raw.engine : DEFAULT_ENGINE,
    structure: raw.structure === 'sequencing-runs' ? 'sequencing-runs' : 'flat',
    data_collections: dcs as BuilderDcDraft[],
  };
}

function parseLink(raw: unknown): BuilderLinkDraft | null {
  if (!isRecord(raw)) return null;
  const link: BuilderLinkDraft = {
    source_tag: text(raw.source_tag),
    source_column: text(raw.source_column),
    target_tag: text(raw.target_tag),
  };
  if (BUILDER_LINK_RESOLVERS.includes(raw.resolver as BuilderLinkResolver)) {
    link.resolver = raw.resolver as BuilderLinkResolver;
  }
  if (typeof raw.target_field === 'string') link.target_field = raw.target_field;
  if (typeof raw.pattern === 'string') link.pattern = raw.pattern;
  if (typeof raw.description === 'string') link.description = raw.description;
  return link;
}

/** A stored draft, checked; null for anything that does not hold together.
 *  Fields a draft predates (links, schemas, the platform URL) start empty. */
export function parseBuilderState(raw: unknown): BuilderState | null {
  if (!isRecord(raw) || raw.version !== 1) return null;
  if (!Array.isArray(raw.workflows) || raw.workflows.length === 0) return null;
  const workflows = raw.workflows.map(parseWorkflow);
  if (workflows.some((w) => w === null)) return null;
  const project = isRecord(raw.project) ? raw.project : {};
  const typed = workflows as BuilderWorkflowState[];
  const ids = typed.map((w) => Number(/^wf-(\d+)$/.exec(w.id)?.[1] ?? -1));
  const claimed: Record<string, string[]> = {};
  if (isRecord(raw.claimed)) {
    for (const [tag, files] of Object.entries(raw.claimed)) {
      if (Array.isArray(files)) claimed[tag] = files.filter((f): f is string => typeof f === 'string');
    }
  }
  const schemas: Record<string, Record<string, string>> = {};
  if (isRecord(raw.schemas)) {
    for (const [tag, schema] of Object.entries(raw.schemas)) {
      if (!isRecord(schema)) continue;
      schemas[tag] = Object.fromEntries(
        Object.entries(schema).filter((e): e is [string, string] => typeof e[1] === 'string'),
      );
    }
  }
  const links = Array.isArray(raw.links)
    ? raw.links.map(parseLink).filter((l): l is BuilderLinkDraft => l !== null)
    : [];
  const active =
    typeof raw.activeWorkflowId === 'string' && typed.some((w) => w.id === raw.activeWorkflowId)
      ? raw.activeWorkflowId
      : typed[0].id;
  const base = parseBase(raw.base);
  return {
    version: 1,
    project: {
      name: text(project.name),
      description: text(project.description),
      is_public: project.is_public === true,
      realtime: project.realtime === true,
      data_management_platform_project_url: text(project.data_management_platform_project_url),
    },
    workflows: typed,
    activeWorkflowId: active,
    links,
    claimed,
    schemas,
    nextId: Math.max(typeof raw.nextId === 'number' ? raw.nextId : 0, Math.max(...ids) + 1),
    ...(base ? { base } : {}),
  };
}

function stringRecord(raw: unknown): Record<string, string> {
  if (!isRecord(raw)) return {};
  return Object.fromEntries(Object.entries(raw).filter((e): e is [string, string] => typeof e[1] === 'string'));
}

function parseLocationEdit<T extends BuilderScanEdit | BuilderSourceEdit>(raw: unknown, keys: string[]): T | null {
  if (!isRecord(raw)) return null;
  const key = keys.find((k) => typeof raw[k] === 'string');
  return key ? ({ [key]: raw[key] } as unknown as T) : null;
}

function parseBase(raw: unknown): BuilderBaseState | null {
  if (!isRecord(raw) || !isRecord(raw.template)) return null;
  const template = raw.template as unknown as BuilderTemplateDescription;
  if (typeof template.template_id !== 'string' || !Array.isArray(template.workflows)) return null;
  if (!template.workflows.every((w) => isRecord(w) && Array.isArray((w as { collections?: unknown }).collections))) {
    return null;
  }
  const scans: Record<string, BuilderScanEdit> = {};
  if (isRecord(raw.scans)) {
    for (const [tag, edit] of Object.entries(raw.scans)) {
      const parsed = parseLocationEdit<BuilderScanEdit>(edit, ['path', 'regex']);
      if (parsed) scans[tag] = parsed;
    }
  }
  const sources: Record<string, Record<string, BuilderSourceEdit>> = {};
  if (isRecord(raw.sources)) {
    for (const [tag, refs] of Object.entries(raw.sources)) {
      if (!isRecord(refs)) continue;
      const parsed: Record<string, BuilderSourceEdit> = {};
      for (const [ref, edit] of Object.entries(refs)) {
        const one = parseLocationEdit<BuilderSourceEdit>(edit, ['path', 'glob_pattern']);
        if (one) parsed[ref] = one;
      }
      if (Object.keys(parsed).length) sources[tag] = parsed;
    }
  }
  return {
    template,
    remove: Array.isArray(raw.remove) ? raw.remove.filter((t): t is string => typeof t === 'string') : [],
    scans,
    sources,
    workflows: parseWorkflowEdits(raw.workflows),
    variables: stringRecord(raw.variables),
  };
}

/** The fields of a template workflow the builder may change. */
export const WORKFLOW_EDIT_KEYS = [
  'name',
  'version',
  'catalog_name',
  'catalog_url',
  'repository_url',
  'engine_version',
] as const;
export type WorkflowEditKey = (typeof WORKFLOW_EDIT_KEYS)[number];

/** A workflow name: what a dashboard's `workflow_tag` can name. */
const WORKFLOW_NAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;

function parseWorkflowEdits(raw: unknown): Record<string, BuilderWorkflowEdit> {
  const out: Record<string, BuilderWorkflowEdit> = {};
  if (!isRecord(raw)) return out;
  for (const [name, edit] of Object.entries(raw)) {
    if (!isRecord(edit)) continue;
    const one: BuilderWorkflowEdit = {};
    for (const key of WORKFLOW_EDIT_KEYS) {
      const value = edit[key];
      if (typeof value === 'string') one[key] = value;
    }
    if (Object.keys(one).length) out[name] = one;
  }
  return out;
}

/** The draft saved for `dataRoot`, or null (none, unreadable, storage off). */
export function loadBuilderDraft(
  dataRoot: string,
  storage: BuilderStorage | null = defaultStorage('localStorage'),
): BuilderState | null {
  if (!storage || !dataRoot.trim()) return null;
  try {
    const raw = storage.getItem(builderDraftKey(dataRoot));
    return raw ? parseBuilderState(JSON.parse(raw)) : null;
  } catch {
    return null;
  }
}

/** Save the draft for `dataRoot`; best effort (quota, storage off). */
export function saveBuilderDraft(
  dataRoot: string,
  state: BuilderState,
  storage: BuilderStorage | null = defaultStorage('localStorage'),
): void {
  if (!storage || !dataRoot.trim()) return;
  try {
    storage.setItem(builderDraftKey(dataRoot), JSON.stringify(state));
  } catch {
    // Quota exceeded or storage disabled: the draft just is not kept.
  }
}

export function clearBuilderDraft(
  dataRoot: string,
  storage: BuilderStorage | null = defaultStorage('localStorage'),
): void {
  if (!storage || !dataRoot.trim()) return;
  try {
    storage.removeItem(builderDraftKey(dataRoot));
  } catch {
    // Nothing to do.
  }
}

// ── A shipped template as a draft ──────────────────────────────────────────

/** A draft that edits `template`: one workflow per workflow of the template
 *  (ids `wf-0`, `wf-1`...), holding nothing yet, and the template untouched.
 *  `project` keeps what the reader already said of the project. */
export function stateFromTemplateBase(
  template: BuilderTemplateDescription,
  project: Partial<BuilderProjectFields> = {},
): BuilderState {
  const workflows: BuilderWorkflowState[] = template.workflows.map((w, index) => ({
    id: `wf-${index}`,
    name: w.name,
    engine: (w.engine ?? DEFAULT_ENGINE).toLowerCase(),
    engine_version: w.engine_version,
    version: w.version,
    repository_url: w.repository_url,
    catalog: w.catalog && BUILDER_CATALOGS.includes(w.catalog.name as BuilderCatalogName)
      ? { name: w.catalog.name as BuilderCatalogName, url: w.catalog.url }
      : null,
    structure: w.structure,
    runs_regex: w.runs_regex,
    data_collections: [],
    fromTemplate: true,
  }));
  if (workflows.length === 0) workflows.push(newWorkflow('wf-0', DEFAULT_WORKFLOW_NAME));
  return {
    version: 1,
    project: {
      ...EMPTY_PROJECT_FIELDS,
      name: template.title ?? '',
      description: template.description ?? '',
      ...project,
    },
    workflows,
    activeWorkflowId: workflows[0].id,
    links: [],
    claimed: {},
    schemas: {},
    nextId: workflows.length,
    base: { template, remove: [], scans: {}, sources: {}, workflows: {}, variables: {} },
  };
}

// ── Hand-off from the run-folder wizard ────────────────────────────────────

/** Where the run-folder wizard leaves the folder it hands to the builder, for
 *  the builder page to pick up once (sessionStorage). */
export const BUILDER_HANDOFF_KEY = 'depictio:project-builder:handoff';

/** What the reader chose to do with the folder: open the recognised template
 *  as a draft to edit, or define the collections from scratch. */
export type BuilderHandoffIntent = 'edit-template' | 'scratch';

/** What the wizard recognised in the folder, so the builder can say so and
 *  start from the right engine instead of its default. */
export interface BuilderHandoffDetection {
  /** e.g. `nf-core/ampliseq`. */
  pipeline: string | null;
  version: string | null;
  /** Workflow engine, e.g. `nextflow`. */
  engine: string | null;
  /** The shipped template that fits, when there is one. */
  templateId: string | null;
  templateTitle: string | null;
}

/** What "New project" already asked: the builder starts from it. */
export interface BuilderHandoffProject {
  name: string;
  description: string | null;
  isPublic: boolean;
}

export interface BuilderHandoff {
  /** Empty when the builder is opened before a folder is chosen. */
  dataRoot: string;
  storage: RunStorageIn | null;
  /** Absent: the folder only. */
  intent?: BuilderHandoffIntent;
  /** The template to open as a draft (`intent` `edit-template`). */
  templateId?: string | null;
  /** "Only the found", as the dialog chose it: the template collections to
   *  take out as it opens (`scopeRemovals`), exactly what its Create would
   *  have removed. Absent: the whole template. */
  remove?: string[];
  /** Values the dialog set for the template's variables. */
  variables?: Record<string, string>;
  detected?: BuilderHandoffDetection | null;
  project?: BuilderHandoffProject | null;
}

export function writeBuilderHandoff(
  handoff: BuilderHandoff,
  storage: BuilderStorage | null = defaultStorage('sessionStorage'),
): boolean {
  if (!storage || (!handoff.dataRoot.trim() && !handoff.project?.name.trim())) return false;
  try {
    storage.setItem(BUILDER_HANDOFF_KEY, JSON.stringify(handoff));
    return true;
  } catch {
    return false;
  }
}

function parseDetection(raw: unknown): BuilderHandoffDetection | null {
  if (!isRecord(raw)) return null;
  return {
    pipeline: textOrNull(raw.pipeline),
    version: textOrNull(raw.version),
    engine: textOrNull(raw.engine),
    templateId: textOrNull(raw.templateId),
    templateTitle: textOrNull(raw.templateTitle),
  };
}

/** The hand-off left for the builder, removed as it is read: it is used
 *  once, and the connection details it may carry do not linger. */
export function takeBuilderHandoff(
  storage: BuilderStorage | null = defaultStorage('sessionStorage'),
): BuilderHandoff | null {
  if (!storage) return null;
  try {
    const raw = storage.getItem(BUILDER_HANDOFF_KEY);
    storage.removeItem(BUILDER_HANDOFF_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!isRecord(parsed) || typeof parsed.dataRoot !== 'string') return null;
    const p = isRecord(parsed.project) ? parsed.project : null;
    const project: BuilderHandoffProject | null =
      p && textOrNull(p.name)?.trim()
        ? {
            name: String(p.name).trim(),
            description: textOrNull(p.description),
            isPublic: p.isPublic === true,
          }
        : null;
    if (!parsed.dataRoot.trim() && !project) return null;
    const s = isRecord(parsed.storage) ? parsed.storage : null;
    const detected = parseDetection(parsed.detected);
    const intent: BuilderHandoffIntent | undefined =
      parsed.intent === 'edit-template' || parsed.intent === 'scratch' ? parsed.intent : undefined;
    return {
      dataRoot: parsed.dataRoot.trim(),
      storage: s
        ? {
            endpoint_url: textOrNull(s.endpoint_url),
            region: textOrNull(s.region),
            access_key_id: textOrNull(s.access_key_id),
            secret_access_key: textOrNull(s.secret_access_key),
          }
        : null,
      ...(intent ? { intent } : {}),
      ...(textOrNull(parsed.templateId) ? { templateId: textOrNull(parsed.templateId) } : {}),
      ...(Array.isArray(parsed.remove)
        ? {
            remove: parsed.remove
              .filter((t: unknown): t is string => typeof t === 'string' && t.length > 0)
              .slice(0, 500),
          }
        : {}),
      ...(isRecord(parsed.variables)
        ? {
            variables: Object.fromEntries(
              Object.entries(parsed.variables)
                .filter((e): e is [string, string] => typeof e[1] === 'string' && e[0].length > 0)
                .slice(0, 100),
            ),
          }
        : {}),
      ...(detected ? { detected } : {}),
      ...(project ? { project } : {}),
    };
  } catch {
    return null;
  }
}

/** The slice of a plan row the file tree reads: the files a collection, or
 *  each file input of its recipe, matched. */
export interface PlanRowFiles {
  data_collection_tag: string;
  samples?: string[];
  recipe?: { sources: ReadonlyArray<{ kind: string; samples?: string[] }> } | null;
}

/** File (relative to the tree's root) → tag of the template collection that
 *  reads it, from the plan's rows, so the builder's file tree marks a
 *  template's files as it marks the reader's own collections'. A recipe
 *  claims the files its inputs read. A file under no part of `treeRoot` is
 *  left out (the tree cannot show it); the first collection to name a file
 *  keeps it. The plan lists a collection's first files only, so a collection
 *  of many files is marked by its first ones. */
export function templateFileClaims(
  rows: ReadonlyArray<PlanRowFiles>,
  treeRoot: string,
): Map<string, string> {
  const prefix = treeRoot.replace(/\/+$/, '') + '/';
  const claims = new Map<string, string>();
  const claim = (file: string, tag: string) => {
    if (!file.startsWith(prefix)) return;
    const rel = file.slice(prefix.length);
    if (rel && !claims.has(rel)) claims.set(rel, tag);
  };
  for (const row of rows) {
    for (const f of row.samples ?? []) claim(f, row.data_collection_tag);
    for (const source of row.recipe?.sources ?? []) {
      if (source.kind !== 'file') continue;
      for (const f of source.samples ?? []) claim(f, row.data_collection_tag);
    }
  }
  return claims;
}
