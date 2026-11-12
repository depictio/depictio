# Catalog schema reference

Machine-readable contract: three generated JSON Schemas, one per file shape —
a folder splits an entry in two, so `module.yaml` and `<output>.yaml` each need
their own (the whole-entry schema requires `outputs` and forbids extras, so it
red-underlines both halves):

| File | Schema | Regenerate with |
|---|---|---|
| flat single-file entry | `catalog.schema.json` | `depictio dev catalog schema -o depictio/catalog/catalog.schema.json` |
| `module.yaml` | `module.schema.json` | `depictio dev catalog schema --model module -o depictio/catalog/module.schema.json` |
| `<output>.yaml` | `output.schema.json` | `depictio dev catalog schema --model output -o depictio/catalog/output.schema.json` |

Put the matching `# yaml-language-server: $schema=../<file>` header at the top
for live validation + autocomplete in the editor (Tool Studio writes it for
you). All three are pinned to the models by a test. This page is the human
companion.

Legend: **MUST** = required · **CAN** = optional (default shown). Unknown keys
are rejected (`extra="forbid"`).

---

## Layout: one folder per module (fixtures co-located)

Each tool is a folder: `module.yaml` (tool fields) + one YAML per output + each
output's fixture next to it (`<output>.tsv`). A single flat file (tool fields +
`outputs:` list) is also accepted by the loader, but the folder layout is the
convention.

### Legacy: a flat file (one output) or a folder (many)

- **Flat file** = tool fields at the root **+** an `outputs:` list.
- **Folder** = `module.yaml` (tool fields) **+** one `*.yaml` per output.

Both use the same fields; a folder just splits the outputs into files.

## Tool fields (root of a flat file, or `module.yaml`)

| Field | MUST/CAN | Type | Notes |
|---|---|---|---|
| `id` | **MUST** | str | e.g. `ivar`, `qiime2`. |
| `name` | **MUST** | str | Display name. |
| `description` | **MUST** | str | One or two sentences, shown on the catalog card. |
| `homepage` | **MUST** | str | Tool site or source repository. |
| `nf_core_url` | CAN | str | Full nf-core module URL (per-output for multi-module tools like QIIME 2). |
| `source_url` | CAN | str | Where a non-nf-core definition was read from (a Snakemake wrapper dir, a Galaxy tool XML). Format-checked as http(s) only — there is no registry to check it against. |
| `biotools_url` | **MUST** (may be `null`) | str \| null | Full `https://bio.tools/<id>` URL; `null` when bio.tools has no entry. |
| `edam_topics` | CAN | list[str] | Full EDAM URLs. |
| `stage` | CAN | one of `qc`, `alignment`, `quantification`, `peaks`, `variants`, `fusions`, `taxonomy`, `annotation`, `immune`, `differential`, `benchmarking`, `other` | Where the tool's outputs sit in a pipeline. A dashboard composed from the catalog (`depictio template compose`) opens one tab per stage present, in this order. Unset reads as `other`; an output can override it. |
| `outputs` | **MUST** (flat file) | list[Output] | In a folder, these are the sibling files. |

**Identity is declared, not derived.** The payload reads a tool's identity from
`module.yaml` alone; nothing fetches the nf-core `meta.yml`. Copy the fields from
it: `homepage` falls back to `tool_dev_url`, then `documentation`, when
`meta.yml` leaves it empty, and `biotools_url` comes from the `biotools:`
identifier (`null` when there is none). `catalog validate` rejects a module with
no `description` or `homepage`; the `nf_core_url` pointer is what
existence-checking validates against the vendored nf-core index.

## `outputs[]` — Output

| Field | MUST/CAN | Type | Notes |
|---|---|---|---|
| `id` | **MUST** | str | Globally-unique. |
| `name` | **MUST** | str | Short display label, e.g. `Amplicon coverage`. What a picker or gallery lists — `description` is the full sentence behind it and is too long to scan. Optional on the model so a third-party catalog can omit it; every bundled output declares one, and must be unique within its tool. |
| `find` | **MUST** | Find | How to recognise the raw file. |
| `origin_tool` | CAN | str | The tool that actually produced the numbers, when the catalog tool aggregates other tools' output. Set on MultiQC sections (`Cutadapt`, `FastQC`, …) so a picker can show "Adapter trimming (Cutadapt)"; left unset when the tool is the producer, and when the section is pipeline-generated custom content. Declared rather than derived: MultiQC persists anchors, and the report's own module names are decorated by the pipeline. |
| `mode` | CAN | str | Running mode / subcommand. |
| `stage` | CAN | same vocabulary as the tool's `stage` | Overrides the tool's stage for this output, e.g. a MultiQC section carrying STAR's numbers is `alignment`, not MultiQC's `qc`. |
| `description` | CAN | str | |
| `reading` | CAN | `{text, url}` | How to read this output's figures, from the tool's own documentation (`url`). Feeds the figure description's `How to read:` and `Source:` lines (RULES.md 14). |
| `recipe` | CAN | str | Reshape that **owns the output columns**. Module-owned (preferred): `<module>/<name>.py`, co-located in this catalog folder, e.g. `qiime2/ancombc.py`. Pipeline-keyed legacy still resolves (`nf-core/<pipeline>/<name>.py`) for pipeline-version-specific reshapes. |
| `columns` | CAN* | dict[str,str] | Bindable columns (polars dtype names). **MUST be set iff there is no recipe and a render binds columns; MUST be absent if `recipe` is set.** |
| `fixture` | CAN | str | A **co-located** sample filename, resolved next to the output's YAML in the module folder (e.g. `alpha_diversity.tsv`) — a small, committed, pipeline-agnostic sample of the bindable shape. Grounds renders in CI (Level-3) and feeds `preview` later. |
| `renders_as` | CAN | list[Render] | Dashboard render target(s) + binding. |
| `nf_core_url` / `biotools_url` / `edam_*` | CAN | str / list | Per-output identity overrides. |

### Find — recognise the raw file (MUST set ≥ 1)

| Field | Type | Notes |
|---|---|---|
| `filename` | str | Glob on the basename, e.g. `*.pangolin.csv`. |
| `path_glob` | str | Glob on the path under the run root, `**`-aware. |
| `path_glob_alt` | list[str] | Extra path globs tried after `path_glob` (which it requires) for layouts the canonical glob cannot reach. The path matcher reads `**` as a single segment, so a nested report dir such as `multiqc/star_salmon/multiqc_report_data/` needs its own literal-depth entry. |
| `requires` | list[str] | Path globs of which at least one must match a file of the run for this output to be recognised. For a file every pipeline of a family writes (nf-core's `pipeline_info/software_versions.yml`): it is the tool's only beside the tool's own outputs. |

### Render — one render target

| Field | MUST/CAN | Type | Notes |
|---|---|---|---|
| `component` | **MUST** | real `ComponentType` (`advanced_viz`/`figure`/`card`/`table`/`interactive`/`text`/`jbrowse`/`image`/`map`) + `multiqc` | The dashboard component. |
| `kind` | cond. | AdvancedVizKind | **Required iff** `component=advanced_viz`; forbidden otherwise. Role names MUST be valid for the kind. |
| `roles` | cond. | dict[role, column \| column list] | `advanced_viz` binding. One column per role, except the ordered lists a few kinds bind: `sankey.steps` (≥2, required — nothing downstream can infer them), `sunburst.ranks`, and ComplexHeatmap's `value_columns` / `row_annotation_cols`. `embedding.compute_method` names a reduction (`pca`/`umap`/…), not a column, so it is not grounded. Every role a kind declares is accepted, required and optional alike. |
| `visu_type` | cond. | `box`/`scatter`/`bar`/`histogram`/`line`/`heatmap` | `figure` **UI mode** (plotly express). |
| `dict_kwargs` | CAN | dict[str,str] | `figure` UI mode: plotly-express kwargs (`x`,`y`,`color`,`facet_col`…); column-valued ones are grounded. |
| `code` | cond. | str | `figure` **code mode**: inline Python that sets `fig` (depictio `code_content`). A figure needs `visu_type` **or** `code`. |
| `column` + `aggregation` | cond. | str / `AggregationFunction` | `card`: the metric column + **hero** aggregation. |
| `aggregations` | CAN | list[`AggregationFunction`] | `card`: **secondary** aggregations → a **multi-metric** card (e.g. `[median, min, max, std_dev]`). |
| `secondary_layout` | CAN | one of `vertical`, `compact`, `grid`, `box_plot`, `histogram`, `threshold`, `completeness`, `uniqueness`, `attrition`, `trend`, `coverage`, `gauge`, `top_n`, `concentration`, `composition`, `donut` | `card`: how the secondary strip renders. Set on **every** bundled card — a bare hero number says nothing about spread or composition. The list is taken from `CardLiteComponent`, not respelled, so the two cannot drift. `vertical`/`compact`/`grid` and `box_plot` are driven by `aggregations` (a `box_plot` card **must** declare `aggregations: [box_plot_stats]` — the server keys the computation off that list); `top_n`/`concentration`/`composition`/`donut` need `breakdown_col` (+`top_n_count`); `coverage`/`gauge` need `coverage_max`; `threshold` needs `threshold_value`; `trend` needs `trend_col`; `attrition` needs `attrition_cols`; `histogram`/`completeness`/`uniqueness` need nothing further. |
| `breakdown_col` / `top_n_count` / `coverage_max` | CAN | str / int(1-5) / float | `card`: params for the categorical and progress layouts (see above). |
| `threshold_value` / `threshold_direction` / `threshold_warn` | CAN | float / `min`\|`max` / float | `card`: the QC cut-off for `secondary_layout: threshold`. `min` = at-least (higher is better). |
| `threshold_source` | CAN | Source | `card`: where `threshold_value` comes from (RULES.md 17); requires `threshold_value`. |
| `attrition_cols` / `trend_col` | CAN | list[str] / str | `card`: the ordered stages for `attrition`, the ordered axis for `trend`. |
| `filter_expr` | CAN | str | `card`: optional polars pre-filter before aggregation. |
| `headline` | CAN | bool | `card`: one of the run's key metrics. A composed dashboard puts headline cards in its Overview, the way MultiQC's General Statistics picks a few columns per tool. One or two per tool. |
| `interactive_type` + `column_name` | cond. | `InteractiveType` / str | `interactive`: the widget (`Select`, `MultiSelect`, `SegmentedControl`, `Slider`, `RangeSlider`, `DateRangePicker`, `Timeline`, `Switch`) and the column it filters on. Both required — they are what depictio's interactive component needs to exist. |
| `columns` | CAN | list[str] | `table`: the columns to display. Omit for all of them. |
| `page_size` / `sortable` / `filterable` | CAN | int(1-500) / bool / bool | `table`: display options. |
| `row_selection_enabled` / `row_selection_column` | CAN | bool / str | `table`: let row selection filter the rest of the dashboard, and which column it emits. |
| `section` | CAN | str | e.g. the MultiQC section name. |
| `priority` | CAN | int ≥ 0 | Any component: ordering when a dashboard is composed from the catalog, lower first within its output. Renders without one keep their declared order, after those with one. |
| `marks` | CAN | list[Mark] | `figure`/`advanced_viz`: references the render draws, each with its source (RULES.md 14, 17). See below. |

### Mark — a sourced reference a figure draws

| Field | MUST/CAN | Type | Notes |
|---|---|---|---|
| `kind` | **MUST** | `line`/`band`/`threshold`/`diagonal` | |
| `value` | **MUST** | str | The mark in words (what and how much), repeated in the figure's description. |
| `source` | **MUST** | Source | `{type: tool_default\|literature\|data, cite, url}`. `url` is required unless `type: data` (a median, a quantile of the run's rows). No source, no mark. |
| `reading` | CAN | str | How to read the figure against the mark, one sentence. |
| `set` | cond. | dict | `advanced_viz`: the kind's own config fields the mark fills (`score_threshold`, `reference_value`, `shaded_bands`, `gain_threshold`...); checked against the kind's config. |
| `axis` + `at` (+ `to`) | cond. | `x`\|`y` / float | `figure`: where the line (or the band, up to `to`) sits; the composer draws it in code mode. |
