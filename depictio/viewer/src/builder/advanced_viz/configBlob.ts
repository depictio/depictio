/**
 * Shared role-mapping → per-kind Pydantic config-blob translator.
 *
 * Both the live preview (AdvancedVizPreview) and the persisted save path
 * (buildMetadata.buildAdvancedViz) build the exact same shape from the
 * builder's `column_mapping`. Keeping a single helper avoids drift where
 * one path serialises a new role differently from the other.
 *
 * Mirrors depictio/models/components/advanced_viz/configs.py: most roles
 * serialise as `<role>_col`, and the exceptions are listed in one table below.
 */
/** Bindings whose config key is not the generic `<role>_col`.
 *
 *  One table, read by all three directions below: building a blob, inverting a
 *  blob, and deciding whether a preset key is a binding or a viz control. They
 *  were three parallel lists, and two of them had already drifted apart, which
 *  is most of what this module now exists to prevent.
 *
 *  `kind` scopes a rule to one viz kind where the same role name means
 *  different things elsewhere. */
const IRREGULAR_BINDINGS: readonly { kind?: string; role: string; key: string }[] = [
  { kind: 'sunburst', role: 'ranks', key: 'rank_cols' },
  { kind: 'sankey', role: 'steps', key: 'step_cols' },
  // ComplexHeatmapConfig's row-id field is `index_column`, NOT the generic
  // `<role>_col` — emitting `index_col` would be dropped and the compute task
  // would fall back to its "sample_id" default and fail the select.
  { kind: 'complex_heatmap', role: 'index', key: 'index_column' },
  // The heatmap's long-format input (one line per row/column pair). Roles of
  // the builder's "Table shape" step; the aggregation is a plain viz-control
  // extra (`long_aggregation`), not a column.
  { kind: 'complex_heatmap', role: 'long_row', key: 'long_row_column' },
  { kind: 'complex_heatmap', role: 'long_col', key: 'long_col_column' },
  { kind: 'complex_heatmap', role: 'long_value', key: 'long_value_column' },
  // List-typed config fields whose key already matches the model field.
  { role: 'value_columns', key: 'value_columns' },
  { role: 'row_annotation_cols', key: 'row_annotation_cols' },
  // Not a column reference at all: a scalar pick (pca/umap/tsne/pcoa).
  { role: 'compute_method', key: 'compute_method' },
];

const scoped = (b: { kind?: string }, vizKind: string | undefined) => !b.kind || b.kind === vizKind;

/** The config key a role is saved under: its irregular key, else `<role>_col`. */
export function bindingKey(vizKind: string | undefined, role: string): string {
  const irregular = IRREGULAR_BINDINGS.find((b) => b.role === role && scoped(b, vizKind));
  return irregular ? irregular.key : `${role}_col`;
}

/** Column keys a kind's settings panel writes (`ProteinBindingSettings.tsx` and
 *  `protein/*.tsx`), as opposed to the role table.
 *
 *  Every key has one source of truth. For these it is the config layer (the
 *  saved or catalog blob, then the author's overrides), never `column_mapping`:
 *   - a companion table's columns (an HMM logo's hits, a sequence track's
 *     domains and variants) are not roles of the kind, so they are never
 *     turned into one;
 *   - the secondary-structure panel's column pickers re-point or unbind roles
 *     the role table also lists. The builder's role table reads and writes
 *     those rows through the same overrides (AdvancedVizBuilder.tsx), so both
 *     show the one value that is saved.
 *  They travel with the viz-control extras, so a panel's pick beats a binding
 *  derived from the mapping. Treating them as bindings was the bug: an edited
 *  component's saved `hits_model_col` came back as a `hits_model` role, and
 *  that role's copy silently replaced the column picked in the panel.
 *
 *  Roles of the kind's descriptor that a panel merely displays or writes
 *  through `column_mapping` (a PAE tile's pLDDT and chain) are not listed: the
 *  mapping owns them. */
const PANEL_COLUMNS: ReadonlyMap<string, ReadonlySet<string>> = new Map([
  [
    'hmm_logo',
    new Set([
      'hits_model_col',
      'hits_entity_col',
      'hits_from_col',
      'hits_to_col',
      'hits_ali_from_col',
      'hits_ali_to_col',
      'hits_evalue_col',
      'hits_score_col',
      'hits_length_col',
    ]),
  ],
  [
    'sequence_track',
    new Set([
      'domain_start_col',
      'domain_end_col',
      'domain_label_col',
      'variant_position_col',
      'variant_label_col',
      'variant_category_col',
    ]),
  ],
  [
    'secondary_structure',
    new Set(['source_col', 'p_helix_col', 'p_strand_col', 'p_coil_col', 'confidence_col']),
  ],
]);

/** Whether `key` is a column `vizKind`'s settings panel owns (PANEL_COLUMNS). */
export function isPanelColumn(vizKind: string | null | undefined, key: string): boolean {
  return Boolean(vizKind && PANEL_COLUMNS.get(vizKind)?.has(key));
}

/** The panel-owned config key behind a role of the binding table, or null when
 *  the role is bound through `column_mapping` like any other. */
export function panelColumnOfRole(vizKind: string | null | undefined, role: string): string | null {
  const key = `${role}_col`;
  return isPanelColumn(vizKind, key) ? key : null;
}

/** List fields and the pattern field each one excludes in configs.py. */
const COLUMN_PATTERN_KEYS: readonly [string, string][] = [
  ['value_columns', 'value_columns_pattern'],
  ['set_columns', 'set_columns_pattern'],
];

export function buildAdvancedVizConfigBlob(
  vizKind: string | undefined,
  columnMapping: Record<string, string | string[]>,
  presetConfig?: Record<string, unknown> | null,
): Record<string, unknown> {
  const blob: Record<string, unknown> = { viz_kind: vizKind };
  for (const [role, value] of Object.entries(columnMapping)) {
    blob[bindingKey(vizKind, role)] = value;
  }
  // Persist a sensible default view_mode so the renderer never has to
  // auto-detect from live data (which may differ from the catalog fixture).
  // Multi-sample (sample role bound) → aggregate; single-sample → overlay.
  //
  // Only a *default*: a preset that already carries a view_mode is a choice
  // someone made, so leave the key unset here and let the fallback layer below
  // supply theirs instead of recomputing over the top of it.
  if (vizKind === 'coverage_track' && !(presetConfig && 'view_mode' in presetConfig)) {
    blob.view_mode = columnMapping.sample ? 'aggregate' : 'overlay';
  }
  // Three layers, lowest first:
  //  - role-derived keys the preset carries that this mapping cannot produce
  //    (see extractRoleDerivedFallbacks),
  //  - the bindings just derived from `column_mapping`, which reflect any edits
  //    made in the builder and therefore win,
  //  - the viz-control extras (manhattan score_threshold, top_n_labels, marker
  //    sizes...) the preview rendered with, and the columns a settings panel
  //    owns (PANEL_COLUMNS), so the panel's pick is what is saved.
  const merged: Record<string, unknown> = {
    ...extractRoleDerivedFallbacks(presetConfig, blob, vizKind),
    ...blob,
    ...extractVizControlExtras(presetConfig, vizKind),
  };
  // A template names its columns by pattern, and the pattern rides along as an
  // extra. Once the author picks a list the model rejects both, so the pick,
  // the newer intent, drops the pattern.
  for (const [list, pattern] of COLUMN_PATTERN_KEYS) {
    if (merged[list] != null) delete merged[pattern];
  }
  // A tree's summary sized by reads, with the reads table since unbound in the
  // builder, is drawn sized by tips (the renderer needs the table to do
  // otherwise), and PhylogeneticConfig refuses the pair outright. Save what is
  // drawn. Dropped rather than set to `tips` so the preview's own Reads/ASVs
  // control, which may still say Reads, is the only thing that ever writes it.
  if (
    vizKind === 'phylogenetic' &&
    merged.size_by === 'abundance' &&
    !merged.abundance_dc_id &&
    !merged.abundance_dc_tag
  ) {
    delete merged.size_by;
  }
  // Likewise a summary whose tip metadata was since cleared: the preview falls
  // back to the full tree (the summary reads its ranks from that table, and
  // PhylogeneticConfig refuses the pair), so that is what is saved. The tip
  // metadata is optional; picking none should never block the save.
  if (
    vizKind === 'phylogenetic' &&
    merged.collapse_rank &&
    !merged.metadata_dc_id &&
    !merged.metadata_dc_tag
  ) {
    delete merged.collapse_rank;
  }
  // The reference source names a value of the source column. With that column
  // since unbound (in the role table or the panel) the tile draws one source,
  // and SecondaryStructureConfig refuses the pair, so save what is drawn.
  if (vizKind === 'secondary_structure' && merged.reference_source != null && !merged.source_col) {
    delete merged.reference_source;
  }
  // A structure tile bound to an accession, a gene or a sequence and to no
  // structure collection fetches its structure. The model's default, `file`,
  // would look for a collection nobody bound (mirrors `with_inferred_structure_source`).
  if (
    (vizKind === 'molecule_3d' || vizKind === 'ramachandran') &&
    merged.structure_source == null &&
    !merged.structure_dc_id &&
    !merged.structure_dc_tag &&
    (merged.uniprot_col || merged.gene_col || merged.sequence_col)
  ) {
    merged.structure_source = 'resolve';
  }
  return merged;
}

const IRREGULAR_BINDING_KEYS: readonly string[] = IRREGULAR_BINDINGS.map((b) => b.key);

/** Role-derived / structural keys that `buildAdvancedVizConfigBlob` owns from
 *  the column_mapping. Everything else in a preset config is a viz-control
 *  extra (threshold, top-N, marker size…) worth carrying through verbatim.
 *
 *  The irregular keys must be consulted, not just `endsWith('_col')`: they all
 *  fail that test, so treating it as the whole rule filed them as viz-control
 *  extras, and extras are overlaid *last*. A preset's copy of a binding then
 *  won over the one the user had just edited, inverting the layer order above.
 *
 *  A column a settings panel owns is a `_col` key that is not a binding: it is
 *  an extra, overlaid last, so the panel's pick wins (PANEL_COLUMNS). */
function isRoleDerivedKey(key: string, vizKind?: string): boolean {
  if (isPanelColumn(vizKind, key)) return false;
  return (
    key.endsWith('_col') ||
    key === 'viz_kind' ||
    key === 'view_mode' ||
    IRREGULAR_BINDING_KEYS.includes(key)
  );
}

/** The inverse of `buildAdvancedVizConfigBlob`'s binding mapping: a grounded
 *  config blob back to the builder's flat `role → column` map.
 *
 *  Needed because a catalog render's `roles` is only what the YAML declared,
 *  while the blob the backend ships alongside it is fully grounded against the
 *  data. A sunburst declares `roles: {abundance: …}` and nothing else; its
 *  hierarchy is inferred server-side and arrives *only* as `rank_cols`. Without
 *  this inverse the builder's binding form never learns the hierarchy exists,
 *  so an offer that previews correctly reports "needs at least 2 rank columns"
 *  the moment you open it for editing.
 *
 *  A column a settings panel owns (PANEL_COLUMNS) is left out: it lives in the
 *  config layer, and a copy in the mapping would be a second, stale source of
 *  truth for it. */
export function rolesFromConfigBlob(
  vizKind: string | undefined,
  blob: Record<string, unknown> | null | undefined,
): Record<string, string | string[]> {
  if (!blob) return {};
  const roles: Record<string, string | string[]> = {};
  for (const [key, value] of Object.entries(blob)) {
    if (value == null) continue;
    // Structural, not a binding: viz_kind names the kind and view_mode is a
    // display choice that happens to be classified role-derived above.
    if (key === 'viz_kind' || key === 'view_mode') continue;

    const irregular = IRREGULAR_BINDINGS.find((b) => b.key === key && scoped(b, vizKind));
    if (irregular) {
      roles[irregular.role] = value as string | string[];
    } else if (key.endsWith('_col') && !isPanelColumn(vizKind, key)) {
      roles[key.slice(0, -'_col'.length)] = value as string | string[];
    }
    // Anything else is a viz-control extra, not a binding.
  }
  return roles;
}

/** Pick the non-role viz-control keys out of a catalog/live preset config so
 *  they can be overlaid on a freshly-built blob without clobbering bindings.
 *  With `vizKind`, the columns its settings panel owns come along. */
export function extractVizControlExtras(
  presetConfig?: Record<string, unknown> | null,
  vizKind?: string,
): Record<string, unknown> {
  if (!presetConfig) return {};
  const extras: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(presetConfig)) {
    if (!isRoleDerivedKey(k, vizKind)) extras[k] = v;
  }
  return extras;
}

/** Role-derived keys a preset config carries that the current `column_mapping`
 *  has no way to produce.
 *
 *  The catalog's `roles` is a flat role→column map, so a list-typed binding has
 *  no role to travel in: a sunburst's `rank_cols` is derived from the data by
 *  the catalog and arrives *only* in the preset. Dropping it — which is what
 *  treating every role-derived key as "the mapping owns this" used to do — left
 *  the added component with an abundance column and no hierarchy, and it
 *  rendered "missing data binding".
 *
 *  Only keys absent from `blob` are filled in, so an actual binding from the
 *  mapping is never overridden. */
function extractRoleDerivedFallbacks(
  presetConfig: Record<string, unknown> | null | undefined,
  blob: Record<string, unknown>,
  vizKind: string | undefined,
): Record<string, unknown> {
  if (!presetConfig) return {};
  const fallbacks: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(presetConfig)) {
    if (!isRoleDerivedKey(k, vizKind)) continue; // already carried by the extras layer
    if (k in blob) continue; // the mapping produced it — that one wins
    fallbacks[k] = v;
  }
  return fallbacks;
}


/** The data collection whose columns a viz kind's roles bind to.
 *
 *  Usually the component's own DC. A phylogenetic viz is the exception: it is
 *  bound to its tree, a Newick DC that has no table and so no schema (asking
 *  for one is a 404), while its roles (`taxon`, `color`, `label`) name columns
 *  of the tip-metadata table (PhylogeneticConfig in configs.py). A tree with no
 *  metadata table has no columns to bind, which `null` says here.
 *
 *  `preset` is the merged preset, overrides included, so the table picked in
 *  the builder's "Tip metadata" step (PhylogeneticSections.tsx) is
 *  the one bound against the moment it is picked. */
export function bindingSchemaDcId(
  vizKind: string | null | undefined,
  dcId: string | null,
  preset: Record<string, unknown> | null,
): string | null {
  if (vizKind !== 'phylogenetic') return dcId;
  const metadataDcId = preset?.metadata_dc_id;
  return typeof metadataDcId === 'string' && metadataDcId ? metadataDcId : null;
}

/** The author's overrides after a settings write (`patch`).
 *
 *  `undefined` means "unset": the key is dropped when the inherited config
 *  (saved or catalog) never had it, and nulled when it did, so clearing a field
 *  neither leaves the old value in place nor writes a key the saved component
 *  did not carry. A null is only valid on a nullable field, so a panel clearing
 *  a field that takes no null writes the field's default instead. */
export function patchOverrides(
  inherited: Record<string, unknown> | null | undefined,
  overrides: Record<string, unknown> | null | undefined,
  patch: Record<string, unknown>,
): Record<string, unknown> {
  const next: Record<string, unknown> = { ...(overrides ?? {}) };
  for (const [key, value] of Object.entries(patch)) {
    if (value !== undefined) next[key] = value;
    else if (inherited?.[key] != null) next[key] = null;
    else delete next[key];
  }
  return next;
}

/** The author's overrides after the heatmap's "Table shape" switch.
 *
 *  The long-format keys are unset either way (the mapping re-binds them in long
 *  mode; `long_aggregation` is not nullable, so its default stands for unset).
 *  The matrix's value list and pattern belong to the shape being left:
 *   - to the long list they are unset too. A saved matrix's sample columns, or
 *     a template's pattern, are not columns of the pivot (its columns are the
 *     values of the column column), and the save path refills a role-derived
 *     key the mapping no longer produces from the saved config, so leaving
 *     them failed the tile on its first render;
 *   - back to the matrix the overrides on them are dropped, which restores
 *     whatever the saved or catalog config had. */
export function heatmapShapeOverrides(
  inherited: Record<string, unknown> | null | undefined,
  overrides: Record<string, unknown> | null | undefined,
  shape: 'matrix' | 'long',
): Record<string, unknown> {
  const next = patchOverrides(inherited, overrides, {
    long_row_column: undefined,
    long_col_column: undefined,
    long_value_column: undefined,
    long_aggregation: 'mean',
  });
  if (shape === 'long') {
    return patchOverrides(inherited, next, {
      value_columns: undefined,
      value_columns_pattern: undefined,
    });
  }
  delete next.value_columns;
  delete next.value_columns_pattern;
  return next;
}

/** The config a component actually renders with: the catalog or previously
 *  saved preset underneath, the author's own Tier-2 edits on top.
 *
 *  The live preview and the save path have to layer these identically or the
 *  component lands on the dashboard looking unlike the preview that sold it, so
 *  both call this rather than each spelling the merge out. */
export function mergedPresetConfig(c: {
  preset_config?: Record<string, unknown> | null;
  config?: Record<string, unknown> | null;
  viz_overrides?: Record<string, unknown> | null;
}): Record<string, unknown> | null {
  const inherited = c.preset_config ?? c.config ?? null;
  const overrides = c.viz_overrides ?? null;
  if (!inherited && !overrides) return null;
  return { ...(inherited ?? {}), ...(overrides ?? {}) };
}
