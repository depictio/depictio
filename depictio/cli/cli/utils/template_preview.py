"""What a template would yield against a data root, before anything is created.

Answers the question a user actually has in front of ``depictio run --dry-run``:
given this directory or this ``s3://`` prefix, which data collections will find
their data, which will come up empty, and which variables did the run's own
parameters decide.

Reporting only: resolution itself lives in :mod:`depictio.cli.cli.utils.templates`
and this module reads it, never the other way round. Every question is asked of
one :class:`DataRoot`, so previewing a remote prefix costs a single listing.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from fnmatch import translate
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from depictio.cli.cli.utils.data_root import (
    DataRoot,
    LocalDataRoot,
    as_data_root,
    relative_to_root,
)
from depictio.cli.cli.utils.scan_utils import construct_full_regex, describe_unmatched_run_scan
from depictio.cli.cli.utils.templates import (
    OPTIONAL_SOURCE_MISSING_REASON,
    UNBOUND_VAR_SENTINEL,
    _local_fallback_allowed,
    resolve_template,
)
from depictio.cli.cli_logging import logger
from depictio.models.models.data_collections import Regex

PreviewStatus = Literal["ok", "empty", "missing", "pruned"]
"""How a data collection fared under the previewed root.

``ok`` it will ingest, ``empty`` the scan matched nothing, ``missing`` a source
it needs is not there, ``pruned`` it was dropped because an optional source was
absent. The renderer in ``commands/run.py`` colours and counts these, so the
vocabulary is defined once here.
"""

# The variables worth showing before a run: the ones resolution *derived* rather
# than the ones the user typed. The SKIP_*/IS_* flags matter most, because they
# are what the conditionals gate on, so they decide which DCs exist at all.
# Flags a run's params.json sets (``from_params``): shown even when a template
# sets them without declaring them, since they decide which collections exist.
_PREVIEW_FLAG_PREFIXES = ("SKIP_", "IS_")
# The value resolution gives GROUP_COL when no column can group: no column has
# that name, so for the reader the variable is not set.
_NO_GROUP = "__no_group__"


def preview_variables(
    resolved: dict[str, str], metadata: Any, given: dict[str, str] | None = None
) -> tuple[dict[str, str], list[str], list[str]]:
    """The variables a run preview shows: ``(values, unset, defaulted)``.

    Only what the template declares (in its order), plus the ``SKIP_``/``IS_``
    flags the run set: resolution also fills generic fallbacks (``GROUP_COL``,
    ``METADATA_ID_COL``...) for every template, and listing them for one that
    never reads them (viralrecon) suggests the run was read with a grouping
    setting. ``DATA_ROOT`` has a line of its own. A declared variable without
    a value is ``unset``; a value the reader did not give, taken from the
    template's declared default or a generic fallback, is ``defaulted``.
    """
    given = given or {}
    declared = [v.name for v in metadata.variables if v.name != "DATA_ROOT"]
    flags = sorted(
        name
        for name in resolved
        if name.startswith(_PREVIEW_FLAG_PREFIXES) and name not in declared
    )
    defaults = metadata.get_variable_defaults()
    group_unset = resolved.get("GROUP_COL") in (None, _NO_GROUP)
    values: dict[str, str] = {}
    unset: list[str] = []
    defaulted: list[str] = []
    for name in [*declared, *flags]:
        value = resolved.get(name)
        if value is None or value == _NO_GROUP or value == UNBOUND_VAR_SENTINEL.format(name=name):
            unset.append(name)
            continue
        values[name] = str(value)
        if name in given:
            continue
        fallback = (
            name == "METADATA_ID_COL" and value == "sample" and "METADATA_FILE" not in resolved
        ) or (name == "GROUP_COL_DISPLAY" and value == "Group" and group_unset)
        if fallback or defaults.get(name) == value:
            defaulted.append(name)
    return values, unset, defaulted


# How many of the files a collection or a recipe source matched a row names.
# The counts always cover every match; only the names are capped.
PREVIEW_SAMPLES = 5


@dataclass
class RecipeSourcePreview:
    """What one entry of a recipe's ``SOURCES`` found under the data root.

    ``kind`` is ``collection`` for a ``dc_ref`` source (found when that
    collection settled), ``file`` for a glob or a path, and ``url`` for a URL
    outside the root, which is read at ingest and cannot be counted from here
    (``found`` is None). ``pattern`` is the glob or path the source is looked
    up with once the template's ``source_overrides`` apply, ``samples`` the
    first :data:`PREVIEW_SAMPLES` locations it found, and ``found_in`` the
    deepest folder holding all of them (see :func:`_common_folder`).
    """

    ref: str
    kind: Literal["file", "collection", "url"]
    pattern: str | None = None
    dc_ref: str | None = None
    optional: bool = False
    matched: int = 0
    samples: list[str] = field(default_factory=list)
    found: bool | None = None
    found_in: str | None = None


@dataclass
class RecipePreview:
    """The recipe a ``source: transformed`` collection is built with.

    ``name`` is the recipe as the template names it, ``summary`` the first
    line of its module docstring. ``sources`` is empty when the recipe names
    no module or its module fails to load.
    """

    name: str
    summary: str | None = None
    sources: list[RecipeSourcePreview] = field(default_factory=list)


@dataclass
class DataCollectionPreview:
    """What one data collection would find under a given data root.

    ``matched`` is a count taken with the rule the scan itself will use, so an
    ``empty`` row means the scan will genuinely find nothing, not that the
    preview looked somewhere else. Where nothing can be counted from the root -
    a manifest that is fetched at ingest, a URL on another host - the row is
    ``ok`` with ``matched`` 0 and ``location`` says where it points.

    ``rule`` is what a scanning collection looks for, as the template wrote it,
    ``samples`` the first :data:`PREVIEW_SAMPLES` locations it matched, and
    ``found_in`` the deepest folder holding every one it matched, not only
    the samples (see :func:`_common_folder`). A recipe collection has no rule:
    ``recipe`` says what it is built from.
    """

    tag: str
    kind: Literal["scan", "recipe"]
    mode: str | None  # scan mode, None for recipe DCs
    location: str  # what it looked at, human readable
    matched: int  # files found
    missing_sources: list[str] = field(default_factory=list)  # unresolvable recipe sources
    # The tags of the other collections among ``missing_sources`` (a required
    # dc_ref that did not settle), so a caller never reads them back from text.
    missing_collections: list[str] = field(default_factory=list)
    optional: bool = False
    status: PreviewStatus = "ok"
    rule: str | None = None
    samples: list[str] = field(default_factory=list)
    found_in: str | None = None
    recipe: RecipePreview | None = None
    # The collection's type as the template declares it (``config.type``,
    # lower-cased: table, multiqc, phylogeny, image...), so a plan can show a
    # tree as a tree whichever way its file is found.
    dc_type: str | None = None


def _common_folder(relatives: list[str]) -> str | None:
    """The deepest folder holding every one of ``relatives``, paths relative to
    the root: ``""`` when one of them sits at its top, None for no path.

    Said of every match, not of the first few shown, so a search across the
    whole run folder can say where its files are (``hicpro/stats/``) without
    naming the folder of the first sample alone.
    """
    common: list[str] | None = None
    for relative in relatives:
        folder = relative.strip("/").split("/")[:-1]
        if common is None:
            common = folder
            continue
        depth = 0
        while depth < min(len(common), len(folder)) and common[depth] == folder[depth]:
            depth += 1
        common = common[:depth]
    return None if common is None else "/".join(common)


@dataclass
class RunPreview:
    """What DATA_DIR would actually yield, before anything is created."""

    template_id: str
    data_root: str
    project_name: str
    resolved_variables: dict[str, str]
    detected_runs: list[str]
    data_collections: list[DataCollectionPreview]
    pruned_optional_dcs: list[str] = field(default_factory=list)
    dashboards: list[str] = field(default_factory=list)
    truncated: bool = False  # the listing hit its key cap, so the view is partial
    # A sequencing-runs workflow whose root holds no run folder: what the scan
    # will say at ingest (``describe_unmatched_run_scan``), said here first.
    unmatched_run_layout: str | None = None
    # Declared variables the run left without a value, and those whose value
    # is a default rather than the run's or the reader's (see preview_variables).
    unset_variables: list[str] = field(default_factory=list)
    default_variables: list[str] = field(default_factory=list)


def _scan_match_regex(mode: str, parameters: dict) -> str:
    """The regex a pattern-based scan will match files with.

    ``recursive`` carries a regex already (with the template's wildcards
    expanded exactly as the walk expands them); ``s3_prefix`` carries a glob
    unless it says otherwise, so translate it to the one dialect the data root's
    matcher speaks.
    """
    if mode == "recursive":
        regex_config = parameters.get("regex_config") or {}
        return construct_full_regex(
            Regex(
                pattern=regex_config.get("pattern") or ".*",
                wildcards=regex_config.get("wildcards"),
            )
        )
    pattern = parameters.get("pattern") or "*"
    if str(parameters.get("pattern_syntax") or "glob").lower() == "regex":
        return pattern
    return translate(pattern)


def scan_dc_hits(dc_config: dict, root: DataRoot, runs: list[str]) -> list[str] | None:
    """Every root-relative file a ``recursive`` or ``s3_prefix`` collection scans.

    One pass per run directory when the workflow has them, the way the scan
    scopes its walk; otherwise a single pass over the root. A recursive scan's
    ``max_depth``/``ignore`` apply, counted from each pass's folder as the scan
    counts them. None for another mode, or for an ``s3_prefix`` on a prefix this
    root did not list (another bucket).
    """
    scan = dc_config.get("scan") or {}
    mode = str(scan.get("mode") or "").lower()
    parameters = scan.get("scan_parameters") or {}
    if mode not in ("recursive", "s3_prefix"):
        return None
    regex = _scan_match_regex(mode, parameters)
    within = ""
    bounds: dict[str, Any] = {}
    if mode == "s3_prefix":
        relative = root.relative_of(parameters.get("prefix") or "")
        if relative is None:
            return None
        within = relative
    else:
        bounds = {
            "max_depth": parameters.get("max_depth"),
            "ignore": list(parameters.get("ignore") or []) or None,
        }
    scopes = [f"{run}/{within}".strip("/") for run in runs] if runs else [within]
    hits: list[str] = []
    for scope in scopes:
        hits.extend(root.match(regex, within=scope, **bounds))
    return hits


def _preview_scan_dc(
    tag: str,
    dc_config: dict,
    root: DataRoot,
    runs: list[str],
    optional: bool,
) -> DataCollectionPreview:
    """One row for a DC that acquires its data by scanning."""
    scan = dc_config.get("scan") or {}
    mode = str(scan.get("mode") or "").lower()
    parameters = scan.get("scan_parameters") or {}

    if mode in ("single", "url"):
        location = parameters.get("filename") or parameters.get("url") or ""
        relative = root.relative_of(location) if location else None
        if relative is None:
            # Not under this root (a foreign https:// URL, or a path elsewhere
            # on disk). We cannot count it, and must not report it missing.
            return DataCollectionPreview(
                tag=tag,
                kind="scan",
                mode=mode,
                location=location,
                matched=0,
                optional=optional,
                rule=location or None,
            )
        found = root.exists(relative)
        return DataCollectionPreview(
            tag=tag,
            kind="scan",
            mode=mode,
            location=root.url(relative),
            matched=1 if found else 0,
            optional=optional,
            status="ok" if found else "missing",
            rule=location,
            samples=[root.url(relative)] if found else [],
        )

    if mode == "manifest":
        # The manifest is fetched at ingest, not here: its entries are not
        # visible from the data root's listing.
        manifest_url = parameters.get("manifest_url") or ""
        return DataCollectionPreview(
            tag=tag,
            kind="scan",
            mode=mode,
            location=manifest_url,
            matched=0,
            optional=optional,
            rule=manifest_url or None,
        )

    if mode in ("recursive", "s3_prefix"):
        if mode == "recursive":
            rule = (parameters.get("regex_config") or {}).get("pattern")
            location = root.url("")
        else:
            rule = parameters.get("pattern")
            location = parameters.get("prefix") or ""
        every_hit = scan_dc_hits(dc_config, root, runs)
        if every_hit is None:
            # A prefix on another bucket: outside what this root listed.
            return DataCollectionPreview(
                tag=tag,
                kind="scan",
                mode=mode,
                location=location,
                matched=0,
                optional=optional,
                rule=rule,
            )
        matched = len(every_hit)
        return DataCollectionPreview(
            tag=tag,
            kind="scan",
            mode=mode,
            location=location,
            matched=matched,
            optional=optional,
            status="ok" if matched else "empty",
            rule=rule,
            samples=[root.url(rel) for rel in every_hit[:PREVIEW_SAMPLES]],
            found_in=_common_folder(every_hit),
        )

    return DataCollectionPreview(
        tag=tag, kind="scan", mode=mode or None, location=root.url(""), matched=0, optional=optional
    )


# ── wire shapes ──────────────────────────────────────────────────────────────
# The rows above as POST /projects/from_run reports them, here rather than with
# the route so a server without Mongo (the Project Builder's standalone mode)
# reports a plan in the very same shape.


class FromRunRecipeSource(BaseModel):
    """What one source of a recipe found under the data root.

    The wire shape of ``template_preview.RecipeSourcePreview``: ``kind`` is
    ``collection`` for a source read from another data collection, ``file``
    for a glob or a path, and ``url`` for a URL outside the data root, which
    is read at ingest and so is neither found nor missing here (``found`` is
    None).
    """

    ref: str
    kind: Literal["file", "collection", "url"]
    pattern: str | None = None
    dc_ref: str | None = None
    optional: bool = False
    matched: int = 0
    samples: list[str] = Field(default_factory=list)
    found: bool | None = None
    found_in: str | None = None


class FromRunRecipePreview(BaseModel):
    """The recipe a data collection is built with, and what each of its sources found."""

    name: str
    summary: str | None = None
    sources: list[FromRunRecipeSource] = Field(default_factory=list)


class FromRunDCPreview(BaseModel):
    """What one data collection would find under the data root.

    The wire shape of ``template_preview.DataCollectionPreview``: ``status`` is
    one of ``ok`` / ``empty`` / ``missing`` / ``pruned`` and ``kind`` is
    ``scan`` or ``recipe``. ``rule`` is what a scanning collection looks for,
    as the template wrote it, ``samples`` the first few locations it matched,
    ``found_in`` the deepest folder (relative to the data root) holding every
    location it matched, and ``recipe`` is set for a recipe collection.
    """

    data_collection_tag: str
    kind: str
    mode: str | None = None
    location: str = ""
    matched: int = 0
    missing_sources: list[str] = Field(default_factory=list)
    optional: bool = False
    status: str = "ok"
    rule: str | None = None
    samples: list[str] = Field(default_factory=list)
    found_in: str | None = None
    recipe: FromRunRecipePreview | None = None
    dc_type: str | None = None


def report_recipe(recipe) -> FromRunRecipePreview | None:
    """A ``template_preview.RecipePreview`` in the report's shape, None for none."""
    if recipe is None:
        return None
    return FromRunRecipePreview(
        name=recipe.name,
        summary=recipe.summary,
        sources=[
            FromRunRecipeSource(
                ref=source.ref,
                kind=source.kind,
                pattern=source.pattern,
                dc_ref=source.dc_ref,
                optional=source.optional,
                matched=source.matched,
                samples=list(source.samples),
                found=source.found,
                found_in=source.found_in,
            )
            for source in recipe.sources
        ],
    )


def report_rows(preview_rows) -> list[FromRunDCPreview]:
    """``template_preview.DataCollectionPreview`` rows in the report's shape, one per tag."""
    rows = {
        row.tag: FromRunDCPreview(
            data_collection_tag=row.tag,
            kind=row.kind,
            mode=row.mode,
            location=row.location,
            matched=row.matched,
            missing_sources=list(row.missing_sources),
            optional=row.optional,
            status=row.status,
            rule=row.rule,
            samples=list(row.samples),
            found_in=row.found_in,
            recipe=report_recipe(row.recipe),
            dc_type=row.dc_type,
        )
        for row in preview_rows
    }
    return list(rows.values())


def _override_binding(override: Any, attribute: str) -> str | None:
    """One field of a source override, whether it arrived as a dict or a model.

    ``None`` (no override for this source) answers ``None`` for every field.
    """
    if isinstance(override, dict):
        return override.get(attribute)
    return getattr(override, attribute, None)


def _docstring_summary(module: Any) -> str | None:
    """The first non-empty line of ``module``'s docstring, or None without one."""
    doc = getattr(module, "__doc__", None)
    if not isinstance(doc, str):
        return None
    return next((line.strip() for line in doc.splitlines() if line.strip()), None)


def _preview_recipe_dc(
    tag: str,
    dc_config: dict,
    root: DataRoot,
    optional: bool,
    settled_tags: frozenset[str] = frozenset(),
    pipeline_version: str | None = None,
    runs: Sequence[str] = (),
) -> DataCollectionPreview:
    """One row for a ``source: transformed`` DC, resolved through its recipe's SOURCES.

    ``runs`` are the run folders of a ``sequencing-runs`` workflow. Ingestion
    runs the recipe once per run, against that run's folder
    (``run_roots.iter_run_roots``), so a file source is looked up in each run
    folder and its matches are summed. Without runs, the root is the one run.

    The recipe is loaded the way ingestion loads it, with the version of the
    pipeline its workflow names (``pipeline_version``), so a recipe kept in a
    version folder (``<pipeline>/<version>/recipes/``) is found here too.

    ``matched`` counts inputs found, not files: a ``dc_ref`` source is satisfied
    by another collection's table, so it counts when that collection is in
    ``settled_tags``, the ones already known to find their own inputs. Without
    this every canonical that only reads other tables previewed as "0 files",
    indistinguishable from a collection whose inputs are genuinely absent; and
    counting a mere presence in the project would make a prefix at the wrong
    level look partly matched through collections that will never be written.
    A required ``dc_ref`` that is not settled is reported missing by name.

    ``recipe`` describes each source as it was looked up (see
    :class:`RecipeSourcePreview`).
    """
    transform = dc_config.get("transform") or {}
    recipe_name = transform.get("recipe") or ""
    # "empty" until proven otherwise: a recipe that names no module, or whose
    # module fails to load, has found nothing and must not settle a dc_ref.
    row = DataCollectionPreview(
        tag=tag,
        kind="recipe",
        mode=None,
        location=root.url(""),
        matched=0,
        optional=optional,
        status="empty",
        recipe=RecipePreview(name=recipe_name),
    )
    if not recipe_name:
        return row

    try:
        from depictio.recipes import load_recipe

        module = load_recipe(recipe_name, pipeline_version)
    except Exception as exc:  # noqa: BLE001 - a preview never fails the run
        logger.warning(f"Preview: could not load recipe '{recipe_name}' for '{tag}': {exc}")
        return row

    recipe = RecipePreview(name=recipe_name, summary=_docstring_summary(module))
    row.recipe = recipe
    # Where ingestion runs the recipe: each run folder, or the root as one run.
    run_roots = [root.scoped(run) for run in runs] or [root]
    overrides = transform.get("source_overrides") or {}
    # A URL outside the root is read as it is at ingest, so it cannot be
    # counted from here, and must not be reported missing either.
    uncounted = False
    for source in module.SOURCES:
        if source.dc_ref is not None:
            settled = source.dc_ref in settled_tags
            if settled:
                row.matched += 1
            elif not source.optional:
                row.missing_sources.append(f"collection '{source.dc_ref}'")
                row.missing_collections.append(source.dc_ref)
            recipe.sources.append(
                RecipeSourcePreview(
                    ref=source.ref,
                    kind="collection",
                    dc_ref=source.dc_ref,
                    optional=source.optional,
                    matched=1 if settled else 0,
                    found=settled,
                )
            )
            continue
        override = overrides.get(source.ref)
        glob_pattern = _override_binding(override, "glob_pattern")
        path = _override_binding(override, "path")
        if glob_pattern is None and path is None:
            glob_pattern, path = source.glob_pattern, source.path

        samples: list[str] = []
        found_in: str | None = None
        if glob_pattern:
            hits = 0
            found_rels: list[str] = []
            for run_root in run_roots:
                globbed = run_root.glob(glob_pattern)
                hits += len(globbed)
                found_rels.extend(globbed)
                samples.extend(run_root.url(rel) for rel in globbed)
            samples = samples[:PREVIEW_SAMPLES]
            found_in = _common_folder(found_rels)
        elif path:
            # The recipe layer's own rule (``resolve_sources``): a location
            # under the root is looked up in it, one outside it as it is.
            relative = relative_to_root(root, path)
            if relative is not None:
                hits = 0
                for run_root in run_roots:
                    run_relative = relative_to_root(run_root, path)
                    if run_relative is not None and run_root.exists(run_relative):
                        hits += 1
                        samples.append(run_root.url(run_relative))
                samples = samples[:PREVIEW_SAMPLES]
                found_in = _common_folder([relative]) if hits else None
            elif "://" in path:
                uncounted = True
                recipe.sources.append(
                    RecipeSourcePreview(
                        ref=source.ref, kind="url", pattern=path, optional=source.optional
                    )
                )
                continue
            else:
                found = _local_fallback_allowed(root, path) and Path(path).is_file()
                hits = 1 if found else 0
                samples = [path] if found else []
        else:
            continue
        row.matched += hits
        if not hits and not source.optional:
            row.missing_sources.append(glob_pattern or path or source.ref)
        recipe.sources.append(
            RecipeSourcePreview(
                ref=source.ref,
                kind="file",
                pattern=glob_pattern or path,
                optional=source.optional,
                matched=hits,
                samples=samples,
                found=hits > 0,
                found_in=found_in,
            )
        )

    if row.missing_sources:
        row.status = "missing"
    elif row.matched or uncounted:
        row.status = "ok"
    else:
        row.status = "empty"
    return row


def _multiqc_finds_it_anyway(dc_config: dict, root: DataRoot) -> bool:
    """Whether ingestion reads this MultiQC collection without a run folder.

    When its scan finds nothing, ``multiqc_processor.process_multiqc_data_collection``
    globs ``<location>/*/multiqc_data/multiqc.parquet`` (and two variants) on
    the local disk, run layout or not. A local root keeps its count for that
    reason; an s3:// root has no such fallback.
    """
    return str(dc_config.get("type") or "").lower() == "multiqc" and isinstance(root, LocalDataRoot)


def _unmatched_run_layout(config: dict, root: DataRoot) -> str | None:
    """The ingest scan's message for a run layout this root does not have.

    For the first ``sequencing-runs`` workflow whose root holds no folder
    matching ``runs_regex``: the data root is then usually one level too deep
    (a run folder itself) or too high. None when every such workflow has runs.
    """
    for workflow in config.get("workflows") or []:
        data_location = workflow.get("data_location") or {}
        runs_regex = data_location.get("runs_regex")
        if data_location.get("structure") != "sequencing-runs" or not runs_regex:
            continue
        workflow_root = _workflow_root(workflow, root)
        if workflow_root.runs(runs_regex):
            continue
        subdirectories = sorted(entry.name for entry in workflow_root.children("") if entry.is_dir)
        return describe_unmatched_run_scan(workflow_root.location, runs_regex, subdirectories)
    return None


def _workflow_root(workflow: dict, root: DataRoot) -> DataRoot:
    """The root a workflow's walk and its recipes read: ``root``, unless the
    workflow's ``data_location`` names another local folder.

    A local ``--bind`` moves the walk of its whole workflow to the folder it
    names (``bindings.apply_bindings``), and ingestion then walks that folder
    and runs the workflow's recipes against it, so the preview counts there
    too. A folder below ``root`` is a view of it; one outside it is looked at
    only where any location outside the root may be (``_local_fallback_allowed``).
    No location, several, a URL or a placeholder: ``root``.
    """
    locations = (workflow.get("data_location") or {}).get("locations") or []
    if len(locations) != 1:
        return root
    location = str(locations[0])
    if "://" in location or not os.path.isabs(location):
        return root
    relative = root.relative_of(location)
    if relative is not None:
        return root.scoped(relative)
    if not _local_fallback_allowed(root, location):
        return root
    return LocalDataRoot(location, root.CLI_config)


def _scan_root(dc_config: dict, workflow_root: DataRoot, root: DataRoot) -> DataRoot:
    """The root a scanning collection's location is judged against.

    A ``single`` or ``url`` collection names its own location: a bind that
    moved its workflow's walk did not move it, so a location the workflow
    root does not hold is judged against the data root, where a file that is
    gone is still reported missing. Every other scan walks the workflow root.
    """
    scan = dc_config.get("scan") or {}
    if workflow_root is root or str(scan.get("mode") or "").lower() not in ("single", "url"):
        return workflow_root
    parameters = scan.get("scan_parameters") or {}
    location = parameters.get("filename") or parameters.get("url") or ""
    if location and workflow_root.relative_of(location) is None:
        return root
    return workflow_root


def preview_data_collections(
    config: dict, root: DataRoot
) -> tuple[list[DataCollectionPreview], list[str]]:
    """One row per data collection of ``config`` under ``root``, and the run directories found.

    ``config`` is anything with the project shape (``workflows``, each with
    its ``data_collections``): a template ``resolve_template`` just resolved,
    or a project stored from one, whose collections are the resolved ones.
    So the same folder gets the same rows whichever of the two is asked, which
    is what lets a refresh decide exactly as the creation did.

    A workflow whose ``data_location`` a local ``--bind`` moved is counted in
    the folder it now walks (see :func:`_workflow_root`).

    Pruned collections are not in ``config`` at all, so they have no row here.
    """
    rows: list[DataCollectionPreview] = []
    detected_runs: list[str] = []
    recipe_slots: list[tuple[int, str, dict, bool, DataRoot, str | None, list[str]]] = []
    dc_types: dict[str, str] = {}
    for workflow in config.get("workflows") or []:
        workflow_root = _workflow_root(workflow, root)
        # Ingestion loads a recipe with its workflow's version: so does the preview.
        version = workflow.get("version") or None
        data_location = workflow.get("data_location") or {}
        runs: list[str] = []
        expects_runs = bool(
            data_location.get("structure") == "sequencing-runs" and data_location.get("runs_regex")
        )
        if expects_runs:
            # One run directory per scan pass, the same way the walk scopes it.
            runs = workflow_root.runs(data_location["runs_regex"])
            detected_runs.extend(run for run in runs if run not in detected_runs)

        for dc in workflow.get("data_collections") or []:
            tag = dc.get("data_collection_tag") or ""
            dc_config = dc.get("config") or {}
            optional = bool(dc.get("optional"))
            if isinstance(dc_config.get("type"), str):
                dc_types[tag] = dc_config["type"].lower()
            # A materialized recipe DC has a scan block over its seed, so it is
            # previewed as what it now is: a file scan.
            if dc_config.get("source") == "transformed" and not dc_config.get("scan"):
                recipe_slots.append(
                    (len(rows), tag, dc_config, optional, workflow_root, version, runs)
                )
                rows.append(
                    _preview_recipe_dc(
                        tag,
                        dc_config,
                        workflow_root,
                        optional,
                        pipeline_version=version,
                        runs=runs,
                    )
                )
            else:
                scan_root = _scan_root(dc_config, workflow_root, root)
                row = _preview_scan_dc(tag, dc_config, scan_root, runs, optional)
                if (
                    expects_runs
                    and not runs
                    and row.mode in ("recursive", "s3_prefix")
                    and not _multiqc_finds_it_anyway(dc_config, scan_root)
                ):
                    # Ingestion walks run folders only, and finds none here
                    # (``scan.describe_unmatched_run_scan``): the root's own
                    # files are not read. Recipes still read the root as one
                    # run (``run_roots.iter_run_roots``), so only scans change.
                    row = replace(row, matched=0, samples=[], status="empty")
                rows.append(row)

    # Recipes chain through dc_ref (a canonical reads the table another recipe
    # writes), so recipe rows are re-evaluated until no further collection
    # settles. Settling is monotone and the references form a DAG, so this
    # ends within the depth of the longest chain.
    settled = frozenset(row.tag for row in rows if row.status == "ok")
    while True:
        for index, tag, dc_config, optional, workflow_root, version, runs in recipe_slots:
            rows[index] = _preview_recipe_dc(
                tag,
                dc_config,
                workflow_root,
                optional,
                settled,
                pipeline_version=version,
                runs=runs,
            )
        now_settled = frozenset(row.tag for row in rows if row.status == "ok")
        if now_settled == settled:
            break
        settled = now_settled
    rows = [replace(row, dc_type=dc_types.get(row.tag)) for row in rows]
    return rows, detected_runs


def preview_data_root(
    template_id: str,
    data_root: str | DataRoot,
    variables: dict[str, str] | None = None,
    CLI_config=None,
    resolution: tuple | None = None,
) -> RunPreview:
    """What a template would resolve to against a data root, without creating anything.

    Answers the question a user actually has before running an ingestion: given
    this directory or this ``s3://`` prefix, which data collections will find
    their data, which will come up empty, and which variables did the run's own
    parameters decide. It resolves the template exactly as ``depictio run``
    would - same auto-detection, same conditionals, same pruning - and then
    counts each surviving DC's matches with the rule its scan will use.

    Every question is asked of the same :class:`DataRoot`, so a remote prefix
    costs one listing for the whole preview.

    Args:
        template_id: Template identifier, or a path to a template bundle.
        data_root: The directory or ``s3://`` prefix to preview.
        variables: ``--var`` values, exactly as ``resolve_template`` takes them.
        CLI_config: Used to build a remote root's S3 client.
        resolution: What a ``resolve_template`` call already returned, possibly
            changed since (``depictio ingest --bind`` rebinds collections in
            it). Previewed as it is instead of resolving the template again,
            so the preview shows the configuration the run will use.
    """
    root = as_data_root(data_root, CLI_config)
    if root is None:
        raise ValueError("preview_data_root needs a data root; got None")

    if resolution is None:
        resolution = resolve_template(
            template_id=template_id,
            data_root=root,
            extra_vars=dict(variables) if variables else None,
            CLI_config=CLI_config,
        )
    config, template_metadata, template_origin, dashboard_paths, resolved = resolution

    rows, detected_runs = preview_data_collections(config, root)
    unmatched_run_layout = _unmatched_run_layout(config, root)

    pruned = [
        entry.data_collection_tag
        for entry in template_origin.expected_data_collections
        if not entry.included and entry.removal_reason == OPTIONAL_SOURCE_MISSING_REASON
    ]
    rows.extend(
        DataCollectionPreview(
            tag=tag, kind="scan", mode=None, location="", matched=0, optional=True, status="pruned"
        )
        for tag in pruned
    )

    shown, unset, defaulted = preview_variables(resolved, template_metadata, variables)
    return RunPreview(
        template_id=template_metadata.template_id,
        data_root=root.location,
        project_name=config.get("name") or "",
        resolved_variables=shown,
        unset_variables=unset,
        default_variables=defaulted,
        detected_runs=detected_runs,
        data_collections=rows,
        pruned_optional_dcs=pruned,
        dashboards=[path.name for path in dashboard_paths],
        truncated=root.truncated,
        unmatched_run_layout=unmatched_run_layout,
    )
