# CLAUDE.md

## Commands

### Docker Setup
```bash
docker compose -f docker-compose.dev.yaml --env-file docker-compose/.env up
```
Services: `mongo` (27018), `redis` (6379), `s3` (SeaweedFS S3, 9000; `minio` network alias), `depictio-backend` (8058),
`depictio-viewer-dev` (Vite HMR, default viewer), `depictio-celery-worker`.
Profile-gated: `depictio-viewer` (nginx + built bundle, `ci`), `flower` (`monitoring`).

### Python Environment
Managed with **uv** (`uv.lock`). No venv is checked in — CI does
`uv venv --python 3.12.9 venv && uv pip install -e ".[dev]"`. Prefix commands with
`uv run --extra dev`: a fresh env from a plain `uv run` holds only the base install (the
CLI alone), and a plain `uv sync` removes the extras.
Extras: `[multiqc]`, `[server]` (API + worker), `[local]` (`depictio local up`),
`[builder]` (`depictio project-builder`), `[dev]` (server + test tools). `depictio/cli/pyproject.toml` is only the `depictio-cli` alias.
`pixi.toml` offers an alternative Docker-free stack (`pixi run start-infra`, `pixi run api`).

### Testing
```bash
uv run --extra dev pytest -xvs -n auto     # testpaths (pyproject.toml) = tests/{api,models,cli,unit}

# E2E (Playwright — the suite CI runs)
cd depictio/tests/e2e-playwright && npx playwright test
# targets depictio-viewer-dev; override with PLAYWRIGHT_BASE_URL / PLAYWRIGHT_API_URL
```
Playwright is the only e2e suite; the legacy Cypress suite has been removed.

### Code Quality
```bash
ruff format depictio && ruff check depictio
uv run --extra dev ty check depictio/models/   # only gated dir; must pass with zero errors
pre-commit run --all-files         # mandatory after all code changes
```

## Entry Points & Key Dependencies

- **API**: `depictio/api/main.py` (FastAPI + Beanie ODM); also serves the built SPA
- **Worker**: `depictio/api/celery_app.py` (Celery + Redis)
- **Frontend**: `depictio/viewer/` — React 18 + Vite + Mantine 7 SPA (`src/main.tsx`)
- **CLI**: `depictio/cli/depictio_cli.py` (Typer)
- **Models**: `depictio/models/` (Pydantic, shared across all components)
- **Catalog**: `depictio/catalog/` (tool-specific dashboard/DC definitions + `payload.py`)
- Shared JS packages (pnpm workspace): `packages/depictio-components`,
  `packages/depictio-react-core`, `packages/plotly-complexheatmap`, `packages/plotly-upset`
- Key deps: FastAPI, Beanie, Celery, Polars, Delta Lake, Pydantic, Plotly, Playwright
- Config: `pyproject.toml`, `pixi.toml`, `docker-compose.dev.yaml`

## Conventions & Rules

### Frontend
- **Mantine 7** for all new components; the Dash/DMC frontend is fully removed
- Never hardcode colors — prefer Mantine native theming, CSS variables as last resort
- The app can be served under a path prefix (JupyterHub `/user/<u>/proxy/<port>/`): root paths
  go through `appUrl` where they leave the app (navigation, `href`, `src`, `fetch`, WebSocket) and
  `window.location.pathname` is read with `appPathname` (`depictio-react-core/src/basePath.ts`;
  `basePathSinks.test.ts` guards the literal forms, not a variable `href`/`src`). Server side:
  `depictio/base_path.py`, `DEPICTIO_FASTAPI_BASE_PATH`, set by `depictio local up` (`--base-url`)

### Environment & Config
- Config source of truth: `depictio/api/v1/configs/settings_models.py`
- `DEPICTIO_CONTEXT`: `server` (default) or `cli`
- Environment files:
  - Not in worktree: read `.env` and `docker-compose/.env`
  - In worktree: read `.env.instance`
- Default MongoDB URL (unless overridden by `.env` / `.env.instance`): `localhost:27018/depictioDB`

### Docker
- Don't run docker commands except `docker logs`

### Code Quality
- **Mandatory**: run `pre-commit run --all-files` after every code change
- `ty` gate is narrowed to `depictio/models/`, with per-file excludes in
  `[tool.ty.src]`. `depictio/api/` and `depictio/cli/` carry known type-debt and are
  off the gate — don't widen the gate casually, don't add new debt

### Documentation
- After significant PRs, update depictio-docs and Obsidian notes

### Autopilot
- `/autopilot` (skill, `.claude/skills/autopilot/SKILL.md`) is one tick of an orchestrator: triage
  the open issues (S/M/L/split/reserved), solve S and M issues through the `issue-lean.js` workflow,
  review PRs, drive PRs back to green; up to 4 tasks in parallel, under a usage budget
  (`tools/autopilot/budget.py`). Never merges. `/goal` or `/loop` runs it tick after tick; a
  scheduled task runs the weekly sprint. Questions go to the issue with `needs-thomas`
- State and journal live on the orphan branch `autopilot/state` (worktree `.autopilot/`); task
  branches are `autopilot/<N>-<slug>`. Pushing `autopilot/*` branches is authorised; `main` never
- **Detail**: `docs/autopilot.md`. Ported from spectio-org/spectio

## Architecture Pointers

### SPA Routes (served by FastAPI from `depictio/viewer` build)
| Route | App |
| --- | --- |
| `/dashboards` | management |
| `/dashboard/{id}` | viewer |
| `/dashboard-edit/{id}` | editor (`+ /component/add/{id}`, `/component/edit/{id}`) |
| `/groups` | my-groups list + group-admin management |
| `/projects/build` | Project Builder (also the whole SPA under `depictio project-builder`) |
| `/about`, `/admin`, `/profile`, `/cli-agents` | supporting pages |

Route dispatch is plain regex in `depictio/viewer/src/main.tsx` +
`src/builder/routeMatch.ts` — no router lib.

### Dashboard Versioning
- Every save snapshots the whole tab family into `dashboard_versions` (`dashboards_endpoints/versioning.py`)
- **`/save` is not the only route that captures.** `POST /edit`, `PATCH /tab`,
  `DELETE /tab`, `/tabs/reorder`, `PATCH /appearance`, a child-tab `DELETE /delete` and
  `PUT /dashboards/annotations/{id}/shared` all change content, so each seeds a baseline *before* its write and captures *after*
  it. A tab delete anchors on the parent (the deleted tab can no longer resolve its own
  family) and is `explicit`, so it never coalesces into a neighbouring autosave. Every
  import records the state it replaces, then an `import` version. `/upload_logo` is not
  captured: the bytes live in `branding_assets`, which no snapshot holds. Adding a new
  content-mutating route without both calls silently makes that change unrecoverable
- Autosaves coalesce within an anchored window; an unchanged save writes nothing, **whatever its kind**.
  One exception: a Save click (`seal=True`) on content an autosave already holds turns that
  autosave `explicit` and closes its window, or the click would leave no trace. A reader's
  mark (#1397) closes the window of the version it points at too (`close_window`), without
  sealing it: folding into a version a reader saw would erase what changed since. A dashboard's
  creation is `explicit` too, so the creator's first edits cannot fold into and erase it
- Version timestamps are naive UTC (`utc_now_naive`), like every other API timestamp: a local
  clock is invisible in Docker but hours off under `depictio local up`
- The editor must not write before a user action. react-grid-layout reports a normalised
  layout on mount (compacted, `box-` ids bared) and TipTap's `setEditable` emits an update;
  saving either recorded a version on every open of an imported or restored dashboard.
  `userActedRef` in `EditorApp.tsx` gates layout reports, `applyServerDashboard` resets it
- The first save on a family seeds a baseline first (`ensure_baseline_quietly`), so the
  pre-edit state is restorable; capture otherwise only ever records states already left
- `tab_count`/`component_count` are **stored**, not derived: the list endpoint projects
  `tabs` away, so a timeline row has nothing left to count
- Shared session labels (`shared_labels`, main tab only) are written only by
  `PUT /dashboards/annotations/{id}/shared`; `/save` pops the field so the editor never
  overwrites them. Sharing or unsharing a column is an `explicit` version, a label edit an autosave
- Snapshots are content-only: `permissions`/`is_public`/`project_id` always come from the live doc
- `TabSnapshot` is `extra="forbid"` and must cover every content field of `DashboardData`.
  A new dashboard field goes into `TabSnapshot` or one of the `SNAPSHOT_*_FIELDS` sets in
  `versioning.py`; the field-coverage test fails otherwise. Fields added after record
  schema 1 are hashed only when they differ from their default, so existing families keep
  their hashes. Restore writes only the keys a stored tab holds, and logo URLs always come
  from the live document
- Snapshots stringify ObjectIds to hash deterministically; restore calls `_rehydrate_ids`
  to undo that, or components come back with string `dc_id`s that match no lookup
- Retention is `version_store.prune_family()`, not a TTL index (a TTL cannot exempt pins)
- UI: entry point is the editor's Settings modal (History and Data version sections), not
  the header. `/dashboard/{id}?version={vid}` renders a snapshot read-only in the viewer
- Preview **merges** the snapshot onto the live document server-side (`_overlay_version`
  in `routes.py`, 404 for a version of another family): a `TabSnapshot` has no
  `project_id`/`permissions` by design, so rendering it alone breaks data resolution.
  `src/versions/preview.ts` only adds `as_of_version` and `definition_version` to render
  requests. Guarded by `pnpm run check:preview` (no JS test runner in this tree).
  Cross-tab sections and floating maps come from
  `GET /cross_tab_components/{id}?version_id=` (same family check, 404)
- Version history covers **layout, components and data**. `DataCollectionStamp` is read
  back: `as_of_version` expands a version's stamps into per-collection pins, and
  `data_versions: {dc_id: N}` (a non-bool int >= 0, or null for live) overrides one. A
  stale version id is a **400** with the fixed detail `"Version <id> no longer exists."`
  (the editor matches it), never a silent fall back to current data
- A time-travelling render needs **both halves** in the request body: `as_of_version` /
  `data_versions` for the data, and `definition_version` for the definition. Sending
  only the pins renders a past version's data through today's chart config and labels it
  as the past. Both halves were missing once, and neither failure raised
- `definition_version` names a stored version; the **server** reads the component from
  it (`_component_from_version` in `routes.py`, tab by the rendered dashboard id, then
  component by index) and replaces the live definition wholesale, except `index`, `wf_id`,
  `dc_id` and `dc_config`, which stay live. 409 when that version read another
  collection; a component deleted since renders from the version only if its collection
  is still in the project. Renders take **no definition from the request body**: the old
  `component_overrides` let any viewer hand the server a figure in code mode, and is now
  a 400
- Anything else a pinned view reads must honour the pins too: filter option lists come
  from `POST /filter_options/{id}`, and `POST /data_version_status/{id}` says per
  collection whether it is `pinned`, `live` (with a reason, e.g. `not_in_version` for a
  collection added since) or `not_versioned`. A render never carries that list
- Cache keys are salted with the pin, so a historical read is its own entry rather than
  colliding with the live one. A pinned read never comes from the `USE_LOCAL_FILES`
  mirror, which only holds the newest commit
- Component ids come from a UUID5 of the YAML tag, **not** regenerated on import. A child
  tab's ids are scoped by its title (`DashboardDataLite.tag_scope`), so two tabs sharing
  a tag never share an id; tags must be unique within a tab. Three places must agree
  (`index_from_tag`, `to_full`, `_tag_derived_indices`); `_regenerate_component_indices`
  runs on import and will silently undo it. Export writes an id its tag does not derive,
  so a round trip keeps it. `restore_component` takes `tab_id` with the index. Without
  stable ids no component-level history can match anything
- Time-travel UI is **edit mode only** (timeline, dataset picker, component history):
  all of it writes or re-points data. The viewer keeps the `?version=` preview and the
  read-only "changed since" compare (overlay + Before | Now modal), which renders through
  the preview contract and never writes or re-pins the page.
  `check_served_bundle.py` asserts that split in the *served bundle*, in both directions
- MultiQC time travel is by **report set**: `DataCollectionStamp.report_ids` at save,
  `report_sets: {dc_id: [report ids]}` in a render request. An in-place overwrite keeps
  its S3 key, so its past is not recoverable
- Deleting a main tab drops its ledger + seq counter; a child tab's versions belong to
  the family and must survive. Deleting a project drops its families' ledgers
- `depictio/projects/init/iris_versioned/` is the fixture for exercising any of this:
  4 data versions at 50/100/100/150 rows and 4 dashboard versions. Batch 2 vs 3 have the
  **same row count** and differ only in values, which is what makes a read that silently
  serves current data visible rather than merely plausible. Build it with
  `rebuild_demo.py`; not auto-seeded, see its README
- Batch N must be ingested *before* dashboard version N is saved. Ingest everything first
  and all four versions stamp the newest commit: labels, counts and stamps all look
  right, and "restore v1's data" quietly shows the complete survey. `rebuild_demo.py`
  asserts the stamps ascend

### Changed Since Last Visit (#1397)
- Per-reader mark per dashboard family / project (`reader_marks`, routes under `/changes`),
  off by default (`DEPICTIO_DASHBOARD_VERSIONS_CHANGES_SINCE_ENABLED`, `features.changes_since`).
  Anonymous readers keep it in localStorage and send it back. **Detail**:
  `docs/changes-since-last-visit.md`
- A mark is a **snapshot** (version id, Delta commit per DC, MultiQC report set by S3
  location, cursors), not a timestamp: ingestion records no dashboard version and several
  ingestion clocks are local. Writing one records no dashboard version
- Never written by the editor, a `?version=` preview, `?since=` or `?before_run=`. The
  reader's own versions and comments never count as news; ingestions always do (a run is
  asynchronous, and on a single-user instance every ingestion is the reader's)
- MultiQC append recreates every report document: identify reports by `s3_location`, never
  by `_id`
- A new ingestion path must set `ingestion_run_id` (and `run_tags`, `trigger`) on what it
  writes, or the project Runs tab cannot tell which run produced it

### Usage statistics
- Self-hosted, on by default (`DEPICTIO_USAGE_STATS_*`): daily upsert rollups `usage_visits` /
  `usage_logins` / `usage_dashboard_views` (TTL on `day`), no per-request middleware.
  `services/usage_stats.py`; report `GET /analytics/usage` (admin or `X-Api-Key`, json/csv),
  beacon `POST /analytics/hit`; UI Admin › Activity › Usage. **Detail**: `docs/usage-stats.md`
- A new token-issuing path must call `record_login(user, method, request)`. IPs/UAs are never
  stored raw; a temporary guest is never a "user"
- GDPR: daily rows 13 months (TTL, max 25), closed months/years archived as identifier-free
  totals (`usage_archive`, kept); browser id renewed at 13 months; DNT/GPC + About opt-out
  honoured; account deletion calls `erase_user_usage`. Keep new fields out of the archive
  if they identify anyone

### Migration & Publishing (#1303)
- One instance pushes a project to another (`/migrate/push` → target `/migrate/inbound/requests`,
  pairing key header); an admin approves it in Admin > Migrations; the import runs in a
  FastAPI background task, not Celery. All off by default (`DEPICTIO_MIGRATION_*`); the UI
  is hidden unless `DEPICTIO_MIGRATION_UI_ENABLED=true` (`features.migration` in `/utils/server-info`).
  **Detail**: `docs/project-migration.md`
- `project.published_lock` makes a project read-only: guards in
  `projects_endpoints/publish_lock.py` return 409. An approved migration is the only
  writer past it; `POST /projects/{id}/unlock` (admin) lifts it
- **Every new POST/PUT/PATCH/DELETE route** must be classified in
  `tests/api/v1/test_publish_lock_routes.py`: `GUARDED` if it changes project content
  (and calls a lock guard), else `EXEMPT` with a reason. An unclassified route fails the test
- A lock covers dashboards whose id or `parent_dashboard_id` is in
  `published_lock.dashboard_ids`, so a viewer's copy of a published dashboard stays editable
- Import records the state it replaces, then an `import` version; a re-push from the same
  source lineage is a new version. Provenance (`project.provenance`) is server-owned:
  create/update strip it from payloads, as they strip `public_offline_download` (an imported
  project follows the instance default until its owner decides)
- `published_lock` is returned by `/dashboards/get` but is runtime-only on `DashboardData`
  (popped in `/save`, in `SNAPSHOT_DERIVED_FIELDS`)
- **Invite codes** (`migration_invites`, `services/migration_invites.py`): a target admin
  issues a code (shown once, only its sha256 stored; one kind: the first project it brings,
  then that project's updates, until it expires); a source owner publishes with
  URL + code (`DEPICTIO_MIGRATION_DESTINATION_DOMAINS`, https, SSRF guard per call). An
  accepted invite push imports at once (no queue), as source `invite:<id>`; status is read
  back with a per-request token, never the code. The chart turns `INBOUND_ENABLED` and
  `UI_ENABLED` on; code defaults stay off. Startup marks stuck pushes/imports failed
  (`interrupted by a restart`, retryable). An admin may toggle visibility of a locked project

### Lab data import (LabID)
- Off by default (`DEPICTIO_LAB_DATA_*`, `features.lab_data`): copies files a user can read on LabID to
  `lab-imports/<id>/files/` in the instance bucket, then the Project Builder opens on them. GET only
  towards the platform. **Detail**: `docs/lab-data-import.md`
- The user's token lives in the request and the copying API process only: never a log or Celery, and Mongo
  only encrypted (`lab_connections`) when `REMEMBER_TOKENS` is on and the user asks. LabID tokens can write.
  A route takes it through `_token` (an empty token means the kept one), never from the body directly
  On the browser side one tab keeps it (`labToken.ts`, `sessionStorage`, 8 h; `clearSession` forgets it)
- That prefix is the only part of the instance's bucket a server reads as a source, through
  `s3_read_target` + `store.may_read_import` (owner, admin, editor of a project made from it)

### Project Builder (`depictio/project_builder/`)
- For a folder no template fits: pick files, group data collections under workflows, get an
  ad-hoc **template** (`custom/<name>`, every location under `{DATA_ROOT}`), not a project.yaml
- Two doors, one core: the SPA page `/projects/build` on a server (creates the project via
  `POST /projects/from_run {template}`), and `depictio project-builder <dir>`, a thin no-Mongo
  FastAPI app serving the same `viewer/dist` with a `depictio-mode` meta tag; it writes
  `<dir>/project.yaml` (real locations, `build_project`) for
  `depictio ingest --project-config-path <file>` (`{"kind": "template"}` on `/write` still
  writes the `template.yaml` bundle)
- The core asks everything of a `DataRoot` (local or `s3://`) and imports no FastAPI outside
  `routes.py`/`standalone.py`: it must run on the CLI-only install (`cli-base-install.yaml`)
- The match panel is `template_preview.scan_dc_hits`, the scan's own rule
  (`iter_run_files` + `select_run_files`). A preview with its own walk drifts from ingestion;
  `test_scan_parity.py` asks both sides the same questions
- An inline template is browser input: `validate.validate_inline_template` holds it to what the
  builder produces (native single/recursive scans, no dashboards/conditionals/recipes/joins,
  `DATA_ROOT` only, indexed files and images refused on S3) before `from_run` resolves it.
  A new draft option needs its key in `validate.py` too, or every template using it is a 422
- `GET /projects/builder/capabilities` is what the SPA offers: kinds are detected from the
  models (`capabilities.py`, `find_spec`), never from a version. `genomic_tracks`, `bioimage`
  and `format: spatialdata` tables come from unmerged work: listed unavailable with a reason
  and refused until their model modules exist. Bioimage stores and SpatialData tables are
  refused on S3 roots; genomic tracks under S3 get `remote_base_uri: {DATA_ROOT}/<dir>/`
- A project's `realtime` flag only acts when the instance has `DEPICTIO_EVENTS_ENABLED`
  (off by default; `depictio local up` passes it through when set), and only on re-ingestion
  (`depictio watch`, `depictio ingest`, Data refresh): nothing watches folders or S3 itself
- Wildcard names are lowercase-capable identifiers: `{SAMPLE}` would be read as a template
  variable. A `*.zarr` folder is one store (tree leaf, matched by name, never descended)

### Screenshot System
- Playwright drives the React SPA; composite targeting via `.react-grid-item`
- **Detail**: see `depictio/api/v1/endpoints/utils_endpoints/CLAUDE.md`
- **Docs shots without Docker** (`dev/playwright_debug/docs_screenshots.py` against `depictio local up`):
  1. Install the release in a venv **outside `~/.depictio`** (the local data policy denies that
     folder, so the bundled iris/penguins seeds scan 0 files and stay empty):
     `uv venv ~/.venvs/depictio-X.Y.Z && VIRTUAL_ENV=~/.venvs/depictio-X.Y.Z uv pip install "depictio[local]==X.Y.Z"`
     (PyPI ships the built viewer; a clone needs pnpm to build it)
  2. Own home and port, so other local servers are untouched:
     `DEPICTIO_LOCAL_HOME=~/.depictio/local-<name> depictio local up --port <free port> --no-open`
  3. Data: the bundled examples `local up` seeds (iris, penguins: the join shots use penguins) cover most
     shots; no fixture in the repo. Anything else: `depictio ingest <dir> --server local` with the same
     `DEPICTIO_LOCAL_HOME` (`--server local` is needed when `~/.depictio/CLI.yaml` exists)
  4. Shots, run with the venv's python from the repo root:
     `python dev/playwright_debug/docs_screenshots.py run --local-home ~/.depictio/local-<name> --project-id <id> --theme light|dark --scale 2 --output-root <dir> --shot <name>`.
     `--local-home` sets the viewer URL to `http://127.0.0.1:<api port in ports.json>` (API and viewer
     share it, no Vite) and seeds `<home>/cli/admin_config.yaml`. The server is single-user, so
     `--no-seed-auth` works too. The script sets `DEPICTIO_CONTEXT=cli` itself (else the settings import
     demands server secrets) and writes JWT keys to the gitignored `depictio/keys/`
  5. PNG to docs: `cwebp -q 82`; a `*_video` shot writes a `.webm`: `ffmpeg -ss 0.9 -i x.webm -an -c:v libx264
     -crf 26 -pix_fmt yuv420p -vf scale=1280:-2 -movflags +faststart x.mp4` (docs hook: under 30 s, 1.5 MB)
  6. `depictio local down` (same `DEPICTIO_LOCAL_HOME`) when done

### Dashboard YAML ↔ JSON Seeds
- Fresh deployments load from `.db_seeds/*.json` (via `db_init.py`), **not** from YAML
- **After modifying dashboard YAML**: regenerate the matching `.db_seeds/*.json` or new
  components won't appear in fresh deployments
- Project dir `depictio/projects/{group}/{project}[/{version}]/` holds both
  `dashboards/*.yaml` and `.db_seeds/*.json`
- Multi-tab dashboards: one JSON per tab (e.g. nf-core `dashboard_overview.json` for the main tab,
  `dashboard_multiqc.json` for the MultiQC child)
- Reseed a running instance in place: `depictio/dev_scripts/reseed_project.py` (`/reseed`)
- nf-core template versions: seeding/CLI/CI/docs auto-resolve the **highest** version dir
  (`nf-core/<pipeline>/latest` works as a template id). New version = run
  `scripts/bump_template_version.py` + follow the checklist it prints

### Data Flow
CLI ingests data → Delta/S3/MongoDB → API serves → React viewer renders
- A one-line-per-row raw scan (`separator: "\x1f"`) numbers its lines: `row_index_name:
  source_line`, `row_index_offset: 1` next to `include_file_paths: source_path`. A Delta table
  does not promise row order, so the recipe engine puts each file's lines back in that order
  (`recipes.in_file_order`) and drops the column before a recipe reads the source. A new raw
  scan without it fails `test_every_raw_scan_numbers_its_lines`

### Multi-run templates (#1399)
- `depictio ingest <dir> --attach-run` adds a run to an existing project. A single-run
  project must come out identical apart from `depictio_run_id`; `multirun_harness.py
  compare` checks that, `multirun` drives athens -> barcelona -> naples
- An attach writes **only the new run**: `plan_attach_write` gives a predicate write
  (`depictio_run_id IN (...)`, works unpartitioned). It falls back to a full rewrite when
  the table holds tags that are not project runs (`*-single-file-scan`, old recipe
  outputs). A scoped write without a predicate raises, never overwrites the table
- `single` files bind to their real run (`File.run_id` = stored `WorkflowRun`), so the
  Runs tab counts them; a file shared by every run keeps the synthetic tag
- Recipe scopes live in `cli/cli/utils/recipe_scopes.py` (`TransformConfig.scope`
  overrides): `run` (default, per run, stacked), `aggregate` (mixes samples: recomputed
  over all runs, `combine` = rows/wide/unique per source, rows get the run of their
  `sample_column`), `pipeline` (pipeline statistic, per run). `--per-run` forces `run`.
  A new recipe that mixes samples must be registered, or it is silently wrong once stacked
- Lineage: `Aggregation.run_scope / computed_from_runs / inputs` and commit metadata
  `depictio.run_scope / computed_from / inputs` (`tag@version`). `Aggregation.source_files` holds
  the files each glob source read (capped at 200 per source, kept on the newest commit only;
  `record_source_files`): the lineage card lists them, never a listing made at display time. Read by
  `ProjectRun.dc_outputs`, `_delta_change.recomputed_run_tags` and the viewer history

### Data Collection Storage Families
Six types (`table`, `jbrowse2`, `multiqc`, `image`, `geojson`, `phylogeny`) with three storage shapes:
- **Delta** — `table`, `image` (manifest only), joined/transformed: Delta table at `s3://{bucket}/{dc_id}`
- **Content-addressed objects** — `multiqc`: `s3://{bucket}/{dc_id}/{sha256}/multiqc.parquet`, immutable per ingest
- **Opaque blobs** — `geojson` (fixed S3 key), `phylogeny` (bare filesystem path, never uploaded)

`metatype` is a free-form unvalidated string — never key behaviour on it.
- Delta writes keep row order **within one Arrow batch only**: deltalake 1.6.2 writes a stream's
  batches concurrently. `write_delta_table_versioned` hands a whole frame over as one batch
  (one-line-per-row scans are only readable in order, #1418); a recipe's `transform_batches`
  frames each keep their rows in order but may land in any order. Never feed deltalake a
  multi-batch stream of a table whose order is data

### Notebook export & Python import
- **Off by default** while it is finalised: `DEPICTIO_NOTEBOOK_EXPORT_ENABLED` (`features.notebook_export`
  in `/utils/server-info`) gates the export, the render, `/embed` extraction and the Parquet endpoint
  (404), and the viewer hides the Export section without it. The suite's conftest turns it on
- Dashboard → one Quarto document (`.qmd`), nothing else: `depictio/api/v1/services/notebook_export/` (generator),
  `dashboards_endpoints/notebook_export.py` (endpoints), `AnalysisState` contract in
  `depictio/models/models/analysis_state.py` (+ committed `analysis_state.schema.json`)
- Any component in a notebook: `depictio/notebook/` (`DepictioClient`), headless figure
  extraction via the viewer's `/embed/{dashboard}/{component}` route (`services/embed/`)
- The rendered HTML report is that same `.qmd` run by `quarto render` on a worker, behind
  `DEPICTIO_NOTEBOOK_EXPORT_RENDER_ENABLED` (on, once the export is). The server render never runs an author's Python:
  code-mode figures come from the API's sandbox (`ExportPlan.author_code=False`). A dashboard
  carrying them renders for project editors, and for any signed-in reader when its code is the
  project's own: every owner of each code tab's document is a project editor
  (`_code_written_by_project`). A viewer's duplicated copy stays theirs to download as `.qmd` only.
  Readers who are not editors are also limited per address (`render_per_ip_max`, fail closed);
  anonymous visitors cannot render
- **Nothing dynamic reaches the `.qmd` raw**: Quarto runs inline `` `{python}` ``, chunk fences and
  `{{< shortcodes >}}` (in prose, raw HTML/typst, code-cell strings and cell *output*). Every site
  writes through `depictio/notebook/qmd_safe.py` (`esc`, `defuse`, `comment`, `typst_str`,
  `meta_text`), `cells.render_cell` defuses every cell again, and the kernel's outputs are
  shortcode-free (`inert_outputs`). `test_injection.py` renders a poisoned export through Quarto
- Quarto runs with an allow-listed environment (`render.render_environment`: no S3/Mongo/`DEPICTIO_*`
  secrets, only the API URL and a token the worker mints at task start and revokes), in its own
  process group (killed whole on timeout). Jobs (`notebook_export/jobs.py`) are bound to their
  requester in every state, limited per user (429), reports bounded deployment-wide
  (`report_concurrency`, below the report worker's pool), kept `report_retention_hours`. Headless
  extraction runs as the requester, never with the admin token
- **Report layer** (#1457, `models/models/report_layer.py`): intro/conclusion (TipTap JSON), cover,
  the state the report is drawn at, per-tile caption / in report / in PDF / order / section /
  page break / orientation, per-tab body or appendix. Main tab only, like `shared_labels`: written
  only by `PUT /dashboards/report_layer/{id}` (baseline + autosave capture, `revision` vs
  `base_revision` = 409 with the stored layer), popped by `/save`, in `TabSnapshot`. Off by default:
  `DEPICTIO_REPORT_EDITOR_ENABLED` (`features.report_editor`, needs the export on); owners and
  editors, 404 for everyone else. An export request without a state uses `layer.state`. The PDF
  orientation reaches the kernel through `set_page_orientation()`, written at the top of the
  tile's cell, reset after it (IPython `post_run_cell`)
- Design: `docs/design/rfc-notebook-export.md`

### Offline outputs: one manifest, one runtime, two hosts
- **Off by default** while it is finalised: `DEPICTIO_STATIC_EXPORT_ENABLED` (`features.static_export`)
  is one router-wide dependency on every `/serverless` route (404), and `_runtime_refusal` refuses
  the runtime to reports without it, so the combined file needs both switches. The viewer hides
  what is off. The offline CLI commands (`export-static`, `combine-report`) do not read it
- The serverless bundle (`/serverless/export-static`: a page composed from the runtime by
  `serverless/bundle_html.py`, no `static.html`) and the rendered notebook report
  embed the same `BundleManifest` from producer A (`depictio/serverless/producer_a.py`) and the same
  static runtime. Module swaps live once in `viewer/vite-plugins/static-runtime.ts`;
  `check:static-shim` walks the entry (`static-runtime/combined/main.tsx`)
- Report host: ONE runtime, `dist-static/combined-runtime.{js,css}` (built by `build:static`). A
  report-only file and a combined report+dashboard file differ only in the report config's
  `combined` section: without it `combined/main.tsx` boots the report host alone (no Dashboard
  switch, no iframe). `depictio dashboard combine-report` adds that section offline. The worker
  builds the manifest before the render and `combined.embed_runtime` places the runtime where
  Quarto's plotly.js was; `report_runtime.runtime_parts` is the one composer (worker + `DepictioClient`),
  `combined-runtime.mjs` its JS twin (byte parity: `test_runtime_compose_parity.py`). The
  generator wraps each tile in `data-depictio-tile="<tab>:<index>"` with its own output as
  `.depictio-fallback`; `depictio/serverless/report.py` builds the block (owner-only, like a static
  export; a visitor of an offering project gets the public build, `runtime.public`);
  `POST /serverless/report-manifest/{id}` is a Celery job
  (202, then `GET .../job/{job_id}`)
- Which tile mounts: `static-core/src/reportMount.ts` (live always, frozen only at the exported state)
- Exported state: `/export-static` takes the `AnalysisState` shown at click time; every freeze is
  computed there (`interactive_defaults.filters_for_state`) and `initial_filters` carries it. A
  state with pins ships only that version (Delta at the pinned commits, definitions from
  `definition_version`); `manifest.pinned_version` drives the bundle's banner and lists the
  collections it could not pin. Selection groups ship as `initial_grouping` and the reader can
  edit them locally (`selectionGroupsShim.ts`, never saved)
- Server computes ported to static-core (`sankey.ts`, `grouping.ts`, `contactMap.ts`, ...) keep
  parity through fixtures a Python script writes (`scripts/generate_*_fixture.py` → `fixtures/*.json`,
  vitest). Change the Python side, regenerate the fixture
- `BundleManifest.initial_filters` is the report's exported state; a contract change means
  regenerating `serverless.schema.json` and `manifest-basic.json`
- **Public offline download** (#1480): the data of a public project are public, so its visitors get
  pre-built files. Off by default on the instance: needs `DEPICTIO_STATIC_EXPORT_ENABLED` and
  `DEPICTIO_STATIC_EXPORT_PUBLIC_DOWNLOAD_ENABLED` (`features.static_export_public_download`). Then
  on for every public project (`..._PUBLIC_DOWNLOAD_DEFAULT`, true) unless its owner says otherwise:
  the server-owned `Project.public_offline_download` (`None` = the default; `public_bundle.offered`),
  written only by `PUT /projects/{id}/public_offline_download` (owner, `acknowledged` to enable, 409
  on a private project, GUARDED). Startup queues the missing copies (`schedule_missing`), as does
  making a project public. `depictio/serverless/public_bundle.py`: one `public_bundles` doc per family
  (`_id` = main tab, no index), `serverless-public/<main>/<key>.html`, current + previous kept. The
  key hashes the family snapshot (not the version id: an autosave folds into it), each collection's
  newest aggregation, the MultiQC report set and the runtime build
- A public build runs as the owner with `email=""` and `public=True` (`export_static` refuses an
  email). Code-mode figures keep their transpiled prologue (a closed JSON op list, never code) and
  lose `code_content`. A signed-in viewer of an offering project (a guest too, never an anonymous
  caller) may `POST /export-static` their view: the same public build at their state (pins: 400),
  per-IP limit on top of the per-user one, the job row theirs; `can-export` answers `public: true`.
  Their preflight is the public build's binding one, counted in the same per-IP window. They may
  ask for the Python runtime (the modal checks it when some tile needs it): the figures it serves
  carry their code in their job, code any visitor already reads from `/dashboards/get`. The ready
  copies are built with `python_runtime="off"`.
  Rebuilds are queued, coalesced (`public_rebuild_delay_s`), from `capture_dashboard_version`,
  `invalidate_data_collection_cache` and MultiQC report writes; the previous file is served with
  `rebuilding` meanwhile. A new content or data path that skips those funnels serves a stale copy
- Where reports render (`DEPICTIO_NOTEBOOK_EXPORT_ENABLED` + its render), each built bundle queues
  its report under the same key (`build_public_report`, one report slot): the combined report +
  dashboard file and its PDF (`public_report.py`: owner token minted and revoked, `exported_by`
  None, default state, `author_code=False` and `code_content` stripped, public manifest), served
  by `/download?file=report|pdf`. A failed PDF keeps the report; the previous report is served
  while the next renders, and a report never runs ahead of its bundle. A render on request stays
  owners' and editors' when code-mode figures are present: `NotebookPreflight.render_reason`
  says so before the click
- `GET /serverless/public-bundle/{id}[/download]` (own router, 404 alike for every refusal) reads only:
  per-IP Redis limit, fail closed (503), presigned 5-min 302 else streamed, counted in
  `usage_dashboard_views.downloads`. Private, deleted project or dashboard drop the copies.
  `POST /export-static` has its own per-user limit and a queue cap (owner jobs + public rebuilds)
- Design: `docs/design/rfc-serverless-deployment.md` §14, `rfc-notebook-export.md` §3.9

### Startup (`services/lifespan.py`)
- Seeding (users, groups, example projects) is first boot only (`should_initialize`). Indexes, storage
  setup and migration recovery run on **every** boot of every worker (#1482), or a release's new indexes
  never reach an upgraded instance. A new `ensure_*` index function goes in one of those steps, and
  creates through `db.safe_create_index` (an index with other options is logged and skipped, never a crash).
  Recovery needs no lock: it only touches records older than `migration.interrupted_after_minutes`

The instance's own bucket is a `StorageBackend` (`depictio/models/storage/`, #1358): get it with
`instance_storage(settings | CLI_config)` and build locations with `backend.url(key)`, never an
`f"s3://{bucket}/…"`. Backends register by name and scheme; code outside that package never names a
backend class (guard test in `tests/unit/test_storage_backend.py`). Backends: `s3` (boto3,
`DEPICTIO_S3_*`) and `gcs` (`obstore`, `gs://`, ADC / Workload Identity, `DEPICTIO_GCS_*`), picked
by `DEPICTIO_STORAGE_BACKEND`. A server-built `CLIConfig` takes `**cli_storage_fields(settings)`; CLI
Delta options come from `instance_polars_options(CLI_config)`. Migration bundles and S3-to-S3
backups stay S3-only (`require_s3_instance`). Real-store suites: `depictio/tests/storage`
(emulator `tustvold/fake-gcs-server`, CI job `storage-gcs`). **Detail**: `docs/google-cloud-storage.md`

### Auth & Storage
- JWT tokens, role-based access (users, groups, projects); single-user mode via
  `DEPICTIO_AUTH_SINGLE_USER_MODE`
- SSO is generic OpenID Connect: providers are a JSON list in `DEPICTIO_AUTH_OIDC_PROVIDERS`
  (secrets via `DEPICTIO_AUTH_OIDC_<ID>_CLIENT_ID/_SECRET`); routes in
  `auth_endpoints/oidc_routes.py`; verification in `oidc.py` (PKCE S256, state in
  `oauth_states` consumed atomically, nonce, JWKS rotation). One provisioning path:
  `sso_sync.provision_sso_login` → `create_or_get_sso_user` → `sync_sso_user`. SAML is
  removed; `DEPICTIO_AUTH_GOOGLE_OAUTH_*` maps to provider `google` (deprecated)
- Default admin: single-user and public mode seed `admin@example.com` with a random password
  when no `DEPICTIO_BOOTSTRAP_ADMIN_*` is set. `_default_admin()` (oldest admin by `_id`) is the
  only resolver of "the admin" (sync pymongo code repeats its query and sort); never an unsorted `find_one`. `credentials_claimed` says whether
  someone chose its credentials (env-seeded, unless `DEPICTIO_BOOTSTRAP_ADMIN_PASSWORD_GENERATED`,
  which `local up` sets). In single-user mode the owner names them in place
  (`POST /auth/me/admin_credentials`, Account settings, `depictio config set-admin-credentials`);
  current password required once claimed. That is how an app made private, then public, gets in
- Public mode password sign-in (`/auth/login`): admins only (same 401 as a wrong password),
  rate limiter fails closed (503), per-account lockout (5 wrong in 15 min). The viewer's
  "Admin sign-in" link (no SSO) follows `DEPICTIO_AUTH_PUBLIC_ADMIN_SIGN_IN`, on by default;
  the flag hides the link only, never the door
- **Client address for per-address limits** (login failures, access code, guest sessions, usage
  stats): `rate_limit._client_ip` = `internal_access.resolve_client_ip`. Forwarded headers are
  believed only from a peer in `DEPICTIO_AUTH_TRUSTED_PROXIES` (+ the read-only access's list),
  walked from the right past trusted hops; no list = the peer. Never trust "private" as such (any
  internal client can send `X-Forwarded-For`), and the viewer nginx does no `realip`. `/login`
  takes its place in the failure budget (INCR) *before* the password check and gives it back on a
  correct one (`reserve_failure_slot`), so concurrent guesses are bounded
- **Internal read-only access** (#1526, off by default, `DEPICTIO_AUTH_INTERNAL_ANONYMOUS_*`): a
  token-less request from `ALLOWED_NETWORKS` (forwarded headers only from `TRUSTED_PROXIES`) becomes
  a non-stored reader (`internal_access.py`, id prefix `ffffff1526`) that reads only projects with
  the owner's `internal_anonymous_read` (server-owned, `PUT /projects/{id}/internal_anonymous_read`),
  never `is_public`/`"*"`. Default-deny: it exists only on routes in `READ_ROUTES` (+ `EXPORT_ROUTES`
  with `..._EXPORTS_ENABLED`). A helper that skips `permissions.py` must call
  `is_internal_reader[_id]` too, and a projection feeding `has_permission` must keep the flag.
  Refused: an untrusted peer sending a forwarding header, `Sec-Fetch-Site` cross/same-site.
  **Detail**: `docs/internal-readonly-access.md`
- **Visibility in three positions**: Private (`is_public` off) / Instance (`is_public`) / Public
  (`is_public` + server-owned `anonymous_read`), written together only by `PUT /projects/{id}/visibility`.
  Behind sign-in, Public needs `DEPICTIO_AUTH_ANONYMOUS_PUBLIC_PROJECTS_ENABLED` (off): a token-less
  request is then the #1526 reader with a *public* scope (id byte after the prefix,
  `permissions.reader_scope`), Public projects only, never exports; an internal reader reads its own +
  Public. Public mode: Public = `is_public` as before, Instance refused (409). Don't rename `is_public`;
  the #1480 download stays keyed on it. **Detail**: `docs/project-visibility.md`
- S3-compatible storage (bundled SeaweedFS `weed mini` locally, compose service `s3` with a
  `minio` network alias; any S3 endpoint in prod), Delta Lake format. Config prefix
  `DEPICTIO_S3_*` (`settings.s3`); legacy `DEPICTIO_MINIO_*` / `settings.minio` still accepted.
  Helm values key `s3:` (legacy `minio:` merged in); k8s object names keep `-minio`
- API endpoints at `/depictio/api/v1/`

## Agent skills

### Issue tracker

GitHub Issues on `depictio/depictio`, via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-role vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one root `CONTEXT.md` and `docs/adr/`, both created on demand. See `docs/agents/domain.md`.
