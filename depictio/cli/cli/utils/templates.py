"""
Template resolver for depictio-cli.

Handles loading template project.yaml files, substituting {DATA_ROOT} variables,
and producing resolved config dicts ready for Project model validation.

Usage:
    resolved = resolve_template("nf-core/ampliseq/2.16.0", "/path/to/data")
    resolved = resolve_template("nf-core/ampliseq/2.16.0", "s3://bucket/run42")

The data root is a :class:`~depictio.cli.cli.utils.data_root.DataRoot`, not a
path: every question resolution asks of it (does this file exist, which files
match this glob, what are the run directories, give me these bytes) is answered
the same way by a local directory and by an ``s3://`` prefix. The listing of
objects under the prefix simply replaces the filesystem.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

from depictio.cli.cli.utils.data_root import DataRoot, as_data_root
from depictio.cli.cli.utils.record_sheets import RECORD_SHEET_SUFFIXES
from depictio.cli.cli_logging import logger
from depictio.models.models.nextflow import PARAMS_GLOBS
from depictio.models.models.templates import (
    DCOverride,
    ExpectedDataCollection,
    ProvenanceEntry,
    ProvenanceGroupRule,
    ProvenanceSource,
    ProvenanceSpec,
    TemplateConditional,
    TemplateMetadata,
    TemplateOrigin,
)
from depictio.models.models.templates import _truthy as _param_truthy

_TEMPLATE_VAR_RE = re.compile(r"\{([A-Z0-9_]+)\}")

# Recorded on the expected-DC manifest for a DC dropped by
# `_prune_missing_optional_single_file_dcs`, and read back by
# `template_preview` to tell that pruning apart from conditional gating.
OPTIONAL_SOURCE_MISSING_REASON = "optional source file not found"


# A template version directory: purely numeric dotted segments (e.g. "2.16.0").
_VERSION_DIR_RE = re.compile(r"^\d+(\.\d+)*$")

# Resolution notices already given in this process, by key. A backend or worker
# resolves templates once per data collection of a project, so the same notice
# came back 20+ times for one ingestion.
_LOGGED_ONCE: set[tuple] = set()


def _log_once(level: int, key: tuple, message: str) -> None:
    """Log ``message`` at ``level`` the first time ``key`` is seen in this process;
    later calls log it at DEBUG."""
    if key in _LOGGED_ONCE:
        logger.debug(message)
        return
    _LOGGED_ONCE.add(key)
    logger.log(level, message)


def _version_key(version: str) -> tuple[int, ...]:
    """Order version strings numerically, so 2.9.0 sorts below 2.16.0."""
    return tuple(int(part) for part in version.split("."))


def _template_versions(pipeline_dir: Path) -> list[str]:
    """Numeric version subdirectories of ``pipeline_dir`` that ship a template YAML."""
    if not pipeline_dir.is_dir():
        return []
    return [
        d.name
        for d in pipeline_dir.iterdir()
        if d.is_dir()
        and _VERSION_DIR_RE.match(d.name)
        and any((d / f).is_file() for f in ("template.yaml", "project.yaml"))
    ]


def latest_template_version(pipeline_dir: Path) -> str | None:
    """Highest numeric version subdirectory of ``pipeline_dir`` holding a template YAML.

    Returns e.g. ``"2.16.0"`` for ``depictio/projects/nf-core/ampliseq/``, or None
    when the directory has no versioned template subdirectories.
    """
    versions = _template_versions(pipeline_dir)
    return max(versions, key=_version_key) if versions else None


def _resolve_template_id_in(projects_dir: Path, template_id: str) -> str:
    """Resolve ``latest`` / version-less template ids against one projects root.

    ``nf-core/ampliseq/latest`` and ``nf-core/ampliseq`` both resolve to the
    highest version directory that ships a template YAML (e.g.
    ``nf-core/ampliseq/2.16.0``). Ids that already point at a concrete template
    directory pass through untouched.
    """
    parts = [p for p in template_id.split("/") if p]
    if parts and parts[-1] == "latest":
        version = latest_template_version(projects_dir / Path(*parts[:-1]))
        if version:
            return "/".join([*parts[:-1], version])
        return template_id
    template_dir = projects_dir / Path(*parts) if parts else projects_dir
    if not any((template_dir / f).is_file() for f in ("template.yaml", "project.yaml")):
        version = latest_template_version(template_dir)
        if version:
            return "/".join([*parts, version])
    return template_id


def _projects_roots() -> list[Path]:
    """Candidate ``projects/`` roots a bundled template may live under.

    The source checkout (``depictio/projects``) first, then the flattened layout
    an installed package gets (``depictio/cli/projects``). Both template lookup
    and version discovery go through here so they can never disagree about
    where templates live.
    """
    here = Path(__file__).resolve()
    return [
        here.parents[4] / "depictio" / "projects",  # cli/cli/utils/ -> repo root
        here.parents[3] / "projects",  # cli/cli/utils/ -> cli/
    ]


def _load_yaml(path: str) -> dict:
    """Load a YAML file and return its contents as a dict."""
    with open(path) as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid YAML file: expected a dictionary in {path}")
    return data


class TemplateNotFoundError(FileNotFoundError):
    """No template YAML for ``template_id``.

    Carries the catalogue separately from the message so API callers can be
    told what exists without being shown the server's filesystem layout.
    """

    def __init__(self, message: str, template_id: str, available_templates: list[str]):
        super().__init__(message)
        self.template_id = template_id
        self.available_templates = available_templates


def _is_cli_context() -> bool:
    """True inside the depictio CLI process (it sets ``DEPICTIO_CONTEXT=CLI``)."""
    from depictio.models.utils import get_depictio_context

    return get_depictio_context().lower() == "cli"


def _local_fallback_allowed(root: DataRoot | None, location: str) -> bool:
    """Whether ``location``, which the data root cannot see, may be looked up on this disk.

    The CLI always may: there ``--data-root s3://... --var
    METADATA_FILE=/local/meta.tsv`` is the user reading their own disk. A server
    resolving a template for a browser must never probe its own disk on a
    caller's behalf, whatever the root, local or remote or none. Even the bare
    existence answer is an oracle, since an optional collection pruned or kept
    says whether a path exists in the container. The one exception is a server
    that is the user's own computer (``depictio local``), and only for a
    location its local-data policy allows.

    ``root`` is not consulted: whatever it is, the location is outside it.
    """
    if _is_cli_context():
        return True
    from depictio.api.v1.configs.settings_models import local_data_policy

    policy = local_data_policy()
    return policy is not None and policy.allows(location)


def _locate_template_path(template_id: str) -> Path | None:
    """The path form: ``template_id`` names an existing directory or YAML file.

    Returns None when it names neither (the id form is tried next). A
    directory that exists but holds no template YAML is an error rather than
    a fall-through, since falling back to the catalogue would only confuse.
    """
    candidate_path = Path(template_id).expanduser()
    if candidate_path.is_file() and candidate_path.suffix in (".yaml", ".yml"):
        return candidate_path.resolve()
    if candidate_path.is_dir():
        for filename in ("template.yaml", "project.yaml"):
            candidate = candidate_path / filename
            if candidate.is_file():
                return candidate.resolve()
        raise FileNotFoundError(
            f"Directory '{template_id}' holds no template.yaml or project.yaml. "
            "Point --template at the directory produced by `depictio template export`."
        )
    return None


def _template_dir_within(projects_dir: Path, template_id: str) -> Path | None:
    """``projects_dir/<resolved id>``, or None when the id would leave ``projects_dir``.

    Ids reach here from API callers (``POST /projects/from_manifest``) as well
    as the CLI, so the candidate is resolved (symlinks included) and checked
    for containment instead of being trusted as a plain relative id. Dot
    segments are refused up front so nothing outside the directory is even
    stat'ed while resolving ``latest``.
    """
    parts = [p for p in template_id.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return None
    root = projects_dir.resolve()
    candidate = (root / _resolve_template_id_in(root, template_id)).resolve()
    if not candidate.is_relative_to(root):
        return None
    return candidate


def locate_template(template_id: str) -> Path:
    """Find template YAML by template_id (e.g., 'nf-core/ampliseq/2.16.0') or by path.

    Searches in the depictio/projects/ directory relative to the package installation.
    Looks for template.yaml first (dedicated template file), then falls back to
    project.yaml (for backwards compatibility).

    The version segment may be ``latest`` or omitted entirely
    (``nf-core/ampliseq/latest`` / ``nf-core/ampliseq``): both resolve to the
    highest version directory shipping a template, so callers never need to
    hardcode a pinned version.

    In the CLI a local directory or YAML file is also accepted. That is what
    makes an exported bundle usable by whoever receives it: ``depictio template
    export`` produces a directory, and without this the recipient would have to
    copy it into their own site-packages before it could be run. The server
    never accepts the path form: it resolves ids on behalf of remote callers,
    and a path there would let any request read an arbitrary YAML on the host.
    Ids are confined to the templates directory in both contexts.

    Args:
        template_id: Template identifier (e.g., 'nf-core/ampliseq/2.16.0'), or,
            on the CLI, a path to a template directory / YAML file.

    Returns:
        Path to the template YAML file.

    Raises:
        FileNotFoundError: If no template YAML exists (``TemplateNotFoundError``
            for an unknown or out-of-tree id).
    """
    located = _find_template(template_id)
    if located is not None:
        return located

    roots = _projects_roots()
    available = _list_available_templates(roots[0])
    available_str = ", ".join(available) if available else "none found"
    raise TemplateNotFoundError(
        f"Template '{template_id}' not found under {roots[0]}. "
        f"Available templates: {available_str}",
        template_id=template_id,
        available_templates=available,
    )


def _find_template(template_id: str) -> Path | None:
    """:func:`locate_template` without its error: the YAML, or None when there is none.

    A miss costs no more than a hit. Building ``locate_template``'s error
    parses every shipped template YAML to list the catalogue, which is right
    for a message shown once and far too slow for a question asked of each
    candidate id of each detected run. A directory given by path that holds
    no template YAML still raises ``FileNotFoundError``.
    """
    # Path form first: an existing directory or YAML file wins over id lookup, so
    # a local bundle is never shadowed by an installed template of the same name.
    if _is_cli_context():
        located = _locate_template_path(template_id)
        if located is not None:
            return located

    # Id form: every bundled projects root (source checkout, then installed
    # package layout), each confined so an id can never leave its root.
    # template.yaml (dedicated template file) is preferred over project.yaml
    # (fixture) in each.
    for root in _projects_roots():
        template_dir = _template_dir_within(root, template_id)
        if template_dir is None:
            continue
        for filename in ("template.yaml", "project.yaml"):
            candidate = template_dir / filename
            if candidate.is_file():
                return candidate
    return None


def detect_template_from_run_dir(run_dir: str | Path) -> tuple[str | None, Any]:
    """Identify the pipeline that produced ``run_dir`` and pick a bundled template.

    Powers ``depictio ingest <results dir>`` with no ``--template``: the
    results directory itself says which pipeline and release made it, so the
    user should not have to.

    Resolution, in order:

    1. Read the run's provenance (engine-agnostic; see
       ``depictio.models.models.run_info``). No engine recognised the directory,
       or it named no pipeline → nothing to select against.
    2. Exact match: each candidate template id the run suggests (normalised
       version first, then the raw version string) through ``locate_template``.
    3. Closest shipped version of the *same* pipeline: the highest available
       version that is **not newer** than the run. Only when the run predates
       every shipped template does the lowest one win — never the highest. A
       newer template describes outputs the older run does not have, so
       defaulting to "latest" produces a project whose data collections point at
       files that were never written.

    Returns:
        ``(template_id, run_info)``. ``template_id`` is None when no template
        can be selected; ``run_info`` is None only when no engine recognised the
        directory at all, and is returned either way so callers can report what
        was found.
    """
    from depictio.models.models.run_info import read_run_info

    info = read_run_info(run_dir)
    if info is None:
        logger.info(f"No workflow run provenance recognised in {run_dir}")
        return None, None
    return select_template_for_run(info), info


def select_template_for_run(info: Any) -> str | None:
    """Pick the bundled template that best fits an already-read ``WorkflowRunInfo``.

    Split out from ``detect_template_from_run_dir`` because the two halves are
    wanted independently: the Nextflow trigger resolves its template from the
    forwarded manifest, yet still needs the run's provenance, so ``run.py`` reads
    the info once and calls this only when no template was chosen for it.

    See ``detect_template_from_run_dir`` for the resolution order.
    """
    if not info.pipeline_name:
        logger.info(
            f"Run recognised as {info.engine or 'unknown engine'} but names no pipeline; "
            "cannot auto-select a template"
        )
        return None

    for template_id in info.template_ids():
        try:
            if _find_template(template_id) is None:
                continue
        except FileNotFoundError:
            continue
        logger.info(f"Detected template '{template_id}' from run provenance")
        return template_id

    # Fallback: any shipped version of this pipeline, compared as int tuples the
    # same way ``latest_template_version`` orders them.
    available: set[str] = set()
    for projects_dir in _projects_roots():
        available.update(_template_versions(projects_dir / info.pipeline_name))
    if not available:
        logger.warning(f"No bundled template ships for pipeline '{info.pipeline_name}'")
        return None

    ordered = sorted(available, key=_version_key)
    run_version = info.pipeline_version
    if run_version and _VERSION_DIR_RE.match(run_version):
        run_key = _version_key(run_version)
        not_newer = [v for v in ordered if _version_key(v) <= run_key]
        chosen = not_newer[-1] if not_newer else ordered[0]
    else:
        # No comparable version at all: latest is the only defensible guess.
        chosen = ordered[-1]
        run_version = run_version or "unknown"

    # A warning: the chosen version may not describe this run's outputs, and the
    # user can pin the template they want. Once per pipeline, run version and pick.
    _log_once(
        logging.WARNING,
        ("template-fallback", info.pipeline_name, run_version, chosen),
        f"No bundled template for {info.pipeline_name} {run_version}; "
        f"falling back to the closest shipped version {chosen} "
        f"(available: {', '.join(ordered)})",
    )
    return f"{info.pipeline_name}/{chosen}"


def template_pipeline_version(template_id: str) -> str | None:
    """The pipeline release a template id stands for, ``latest`` resolved.

    ``nf-core/atacseq/latest`` gives ``1.2.2`` while that is the highest version
    shipped; None when no projects root resolves the id to a version directory.
    """
    for projects_dir in _projects_roots():
        resolved = _resolve_template_id_in(projects_dir, template_id)
        for part in resolved.split("/"):
            if _VERSION_DIR_RE.match(part):
                return part
    return None


def major_release_gap(info: Any, template_id: str) -> str | None:
    """The template's pipeline release when the run is another major release.

    nf-core moves, renames and drops outputs between major releases, so a
    template built for one major describes files a run of another may not have.
    None when both share a major, when either version is unknown, or when the
    template is not one of the run's pipeline.
    """
    name = info.pipeline_name
    run_version = info.pipeline_version
    if not name or not run_version or not _VERSION_DIR_RE.match(run_version):
        return None
    if not template_id.startswith(f"{name}/"):
        return None
    template_version = template_pipeline_version(template_id)
    if template_version is None:
        return None
    if _version_key(template_version)[0] == _version_key(run_version)[0]:
        return None
    return template_version


def _list_available_templates(projects_dir: Path) -> list[str]:
    """List available template IDs by scanning a projects directory.

    Args:
        projects_dir: A ``projects/`` root (see ``_projects_roots``).

    Returns:
        List of template ID strings.
    """
    templates: list[str] = []

    if not projects_dir.is_dir():
        return templates

    for pattern in ("template.yaml", "project.yaml"):
        for yaml_path in projects_dir.rglob(pattern):
            try:
                config = _load_yaml(str(yaml_path))
                if "template" in config:
                    template_id = config["template"].get("template_id", "")
                    if template_id and template_id not in templates:
                        templates.append(template_id)
            except Exception:
                continue

    return sorted(templates)


def merge_colliding_entries(kept: Any, other: Any) -> Any:
    """One value for two keys that became the same once substituted.

    ``kept`` wins value by value: it is the entry whose key was written as is,
    over one whose key came from a variable. Two maps merge, a key of ``kept``
    over the same key of ``other``. A bare ``auto`` meets a map as
    ``{"*": "auto"}``, so ``category_colors`` keeps both the pins of one entry
    and the "every other value" of the other.
    """
    if isinstance(kept, dict) and other == "auto":
        other = {"*": "auto"}
    if isinstance(other, dict) and kept == "auto":
        kept = {"*": "auto"}
    if isinstance(kept, dict) and isinstance(other, dict):
        merged = dict(other)
        for key, value in kept.items():
            merged[key] = merge_colliding_entries(value, merged[key]) if key in merged else value
        return merged
    return kept


def substitute_template_variables(config: Any, variables: dict[str, str]) -> Any:
    """Recursively substitute {VAR_NAME} placeholders in config dict/list/str.

    Uses the same {VAR_NAME} pattern as WorkflowDataLocation env var expansion,
    but resolves from an explicit variables dict rather than os.environ.

    Dict keys are substituted too (``category_colors: {"{GROUP_COL}": auto}``).
    When a substituted key lands on a key already there, the two entries merge
    (see ``merge_colliding_entries``), the one written without a variable winning.

    Args:
        config: Configuration structure (dict, list, or string).
        variables: Mapping of variable names to values (e.g., {"DATA_ROOT": "/path"}).

    Returns:
        Config with all placeholders resolved.

    Raises:
        ValueError: If a required variable placeholder has no corresponding value.
    """
    if isinstance(config, dict):
        out: dict[Any, Any] = {}
        for key, value in config.items():
            new_key = substitute_template_variables(key, variables)
            new_value = substitute_template_variables(value, variables)
            if new_key not in out:
                out[new_key] = new_value
            elif new_key == key:
                # Written as is, so it wins over the entry a variable made.
                out[new_key] = merge_colliding_entries(new_value, out[new_key])
            else:
                out[new_key] = merge_colliding_entries(out[new_key], new_value)
        return out
    elif isinstance(config, list):
        return [substitute_template_variables(item, variables) for item in config]
    elif isinstance(config, str):
        matches = _TEMPLATE_VAR_RE.findall(config)
        result = config
        for match in matches:
            if match in variables:
                result = result.replace(f"{{{match}}}", variables[match])
            else:
                logger.warning(f"Variable '{match}' not provided for placeholder in: {config}")
        return result
    else:
        return config


def apply_variable_defaults(
    variables: dict[str, str], template_metadata: TemplateMetadata
) -> dict[str, str]:
    """Fill every declared variable that has a ``default`` and no value yet.

    Explicit values (``--var``, params.json introspection, metadata auto-detect)
    always win. Mutates and returns ``variables``. Shared by the CLI resolver and
    the boot-time reference resolver so a template variable such as ``GENOME``
    resolves to the same value on both paths.
    """
    for name, default in template_metadata.get_variable_defaults().items():
        variables.setdefault(name, default.replace("{DATA_ROOT}", variables.get("DATA_ROOT", "")))
    return variables


def _single_file_location_exists(location: str, root: DataRoot | None) -> bool:
    """Whether a single-file DC's (already-substituted) location is there.

    Resolved through the data root when the file lives under it, which is what
    lets the same check answer for an ``s3://`` key. A local absolute path
    outside the root - a ``--var METADATA_FILE=/elsewhere/meta.tsv`` - is still
    a legitimate single-file source, so the filesystem stays the fallback.
    """
    if root is not None:
        relative = root.relative_of(location)
        if relative is not None:
            return root.exists(relative)
    if "://" in location:
        # A URL outside the root: we cannot see it from here, so we must not
        # claim it is absent. Only locations we can actually check are pruned.
        return True
    if not _local_fallback_allowed(root, location):
        return False
    return Path(location).is_file()


def _prune_missing_optional_single_file_dcs(
    config: dict[str, Any],
    root: DataRoot | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Drop optional single-file DCs whose (already-substituted) file is absent.

    The Project model validates single-file (``scan.mode == "single"``) DCs by
    checking the file exists. Some pipeline outputs are produced only by certain
    sub-workflows (e.g. the QIIME2 phylogenetic tree is absent for ITS / IonTorrent
    / multi-region ampliseq runs). When such a DC is flagged ``optional: true`` and
    its file is missing, prune it (and any links referencing it) so the run ingests
    everything else instead of failing validation outright.

    Scoped deliberately: only DCs that are BOTH ``optional`` AND single-file scans
    are considered. Required DCs and recipe/glob DCs are left untouched so genuine
    gaps still raise.

    Against a remote root this runs *after* the single-mode DCs have been
    rewritten to ``url`` mode, so both modes are considered: the ``url`` DC is
    the same one file, checked against the root's listing rather than the disk.
    """
    removed: set[str] = set()
    for workflow in config.get("workflows", []):
        for dc in workflow.get("data_collections", []):
            if not dc.get("optional"):
                continue
            scan = dc.get("config", {}).get("scan", {})
            mode = str(scan.get("mode") or "").lower()
            if mode not in ("single", "url"):
                continue
            parameters = scan.get("scan_parameters", {})
            location = parameters.get("filename") if mode == "single" else parameters.get("url")
            if location and not _single_file_location_exists(location, root):
                removed.add(dc["data_collection_tag"])

    if removed:
        for workflow in config.get("workflows", []):
            workflow["data_collections"] = [
                dc
                for dc in workflow.get("data_collections", [])
                if dc.get("data_collection_tag") not in removed
            ]
        config["links"] = [
            link
            for link in config.get("links", [])
            if link.get("source_dc_tag") not in removed and link.get("target_dc_tag") not in removed
        ]
    return config, sorted(removed)


def prune_links_for_tags(config: dict[str, Any], tags: set[str]) -> None:
    """Drop every link whose source or target is one of ``tags``. In place.

    Removing a DC without removing the links that name it leaves the config
    referencing a collection that no longer exists, so the two always move
    together.
    """
    if not tags:
        return
    config["links"] = [
        link
        for link in config.get("links", [])
        if link.get("source_dc_tag") not in tags and link.get("target_dc_tag") not in tags
    ]


def materialize_recipe_seeds(
    config: dict[str, Any],
    data_root: str | Path | DataRoot,
    *,
    drop_missing: bool,
) -> tuple[list[str], list[str]]:
    """Rewrite ``source: transformed`` DCs into file scans over pre-computed seeds.

    A reference template ships the output of each of its recipes as a committed
    ``{data_root}/{dc_tag}.tsv``. When that seed is present the recipe is
    short-circuited entirely: the ``transform`` block is flagged ``materialized``
    and the DC gains a single-file scan of the seed. This is what makes a bundled
    project ingestible from its own directory even though it does not ship the
    recipes' raw inputs.

    Shared by the boot-time reference seeding (``resolve_template_for_init``) and
    the CLI's ``--template`` path so the two cannot drift. The seed always wins
    over the recipe, which keeps both producers byte-identical.

    Args:
        config: Resolved project config dict. Modified in place.
        data_root: The data root the seed convention is resolved against: a
            path, or a ``DataRoot`` (which is how a remote root reaches here -
            an ``s3://`` prefix can ship its seeds too).
        drop_missing: What to do with a recipe DC that has no seed. ``True``
            removes it (and its links) — the init behaviour, where one missing
            seed would otherwise abort the whole workflow scan. ``False`` leaves
            it untouched so its recipe runs normally — the CLI behaviour.

    Returns:
        ``(materialized_tags, missing_seed_tags)``, both sorted.
    """
    materialized: list[str] = []
    missing: set[str] = set()
    root = as_data_root(data_root)

    for workflow in config.get("workflows", []):
        surviving = []
        for dc in workflow.get("data_collections", []):
            dc_config = dc.get("config", {})
            if dc_config.get("source") != "transformed" or not isinstance(
                dc_config.get("transform"), dict
            ):
                surviving.append(dc)
                continue

            dc_tag = dc["data_collection_tag"]
            # Convention: pre-computed files are named {dc_tag}.tsv
            seed_rel = f"{dc_tag}.tsv"
            seed_path = root.url(seed_rel)
            if not root.exists(seed_rel):
                if drop_missing:
                    missing.add(dc_tag)
                    logger.warning(
                        f"Seed resolver: skipping recipe DC '{dc_tag}' — "
                        f"pre-computed seed not found at {seed_path}"
                    )
                    continue
                # No seed and the caller wants the recipe: leave the DC exactly
                # as the template declared it.
                surviving.append(dc)
                continue

            # Keep ``source: transformed`` AND the ``transform`` block on the DC so
            # the React viewer (data-source info card, admin panel, builder
            # dropdown) surfaces the lineage — the data IS the output of a recipe,
            # just materialised as a seed file rather than computed at scan time.
            # ``materialized`` marks it as already computed: consumers must not
            # re-run the recipe (see deltatables.process_data_collection) and must
            # not try to resolve its raw SOURCES, which are absent from a seed.
            # The catalog compose endpoint matches a collection to a catalog
            # output on ``transform.recipe``, so dropping the block here would
            # make every seeded recipe DC invisible to the catalog picker.
            dc_config["transform"]["materialized"] = True
            # A seed under a remote root is one known object, so it takes the
            # remote spelling of "one known file": ScanSingle would reject an
            # s3:// filename outright (it stats the path in CLI context).
            dc_config["scan"] = (
                {"mode": "url", "scan_parameters": {"url": seed_path}}
                if root.is_remote
                else {"mode": "single", "scan_parameters": {"filename": seed_path}}
            )
            # Bundled recipe seeds are tab-separated by convention
            # ({data_root}/{dc_tag}.tsv). The template's original
            # `dc_specific_properties.format` describes the recipe's *input*
            # source (e.g. summary_metrics consumes a real CSV from multiqc),
            # which is irrelevant once we've replaced the recipe with a file
            # scan. Force the seed format to TSV so polars uses the right
            # separator — otherwise a CSV-declared, TSV-bundled DC parses the
            # whole tab-row as one column.
            dc_specific = dc_config.get("dc_specific_properties") or {}
            dc_specific["format"] = "tsv"
            dc_config["dc_specific_properties"] = dc_specific
            materialized.append(dc_tag)
            logger.debug(f"Seed resolver: converted recipe DC '{dc_tag}' → file scan: {seed_path}")
            surviving.append(dc)

        workflow["data_collections"] = surviving

    prune_links_for_tags(config, missing)
    return sorted(materialized), sorted(missing)


def _collect_dc_superset(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Snapshot every DC across all workflows as {tag, type, optional}.

    Captured before any conditional/missing-file pruning so the expected-DC manifest
    records the full template superset (substitution does not add/remove DCs, so the
    timing within resolution is not sensitive).
    """
    superset: list[dict[str, Any]] = []
    seen: set[str] = set()
    for workflow in config.get("workflows", []):
        for dc in workflow.get("data_collections", []):
            tag = dc.get("data_collection_tag")
            if not tag or tag in seen:
                continue
            seen.add(tag)
            superset.append(
                {
                    "data_collection_tag": tag,
                    "type": dc.get("config", {}).get("type"),
                    "optional": bool(dc.get("optional", False)),
                }
            )
    return superset


def _build_expected_dcs(
    superset: list[dict[str, Any]],
    final_config: dict[str, Any],
    removal_reasons: dict[str, str],
) -> list[ExpectedDataCollection]:
    """Combine the pre-pruning DC superset with what survived into the final config.

    Each entry is marked ``included`` (still present after all pruning) with a
    ``removal_reason`` for excluded DCs. Used to populate
    ``TemplateOrigin.expected_data_collections``.
    """
    surviving: set[str] = {
        dc.get("data_collection_tag")
        for workflow in final_config.get("workflows", [])
        for dc in workflow.get("data_collections", [])
    }
    expected: list[ExpectedDataCollection] = []
    for entry in superset:
        tag = entry["data_collection_tag"]
        included = tag in surviving
        expected.append(
            ExpectedDataCollection(
                data_collection_tag=tag,
                type=entry["type"],
                optional=entry["optional"],
                included=included,
                removal_reason=None if included else removal_reasons.get(tag),
            )
        )
    return expected


def _strip_ids(config: Any) -> Any:
    """Remove hardcoded 'id' fields from config so fresh IDs are generated.

    Template project.yaml may contain example IDs that should not be reused
    when a new project is instantiated from the template.

    Args:
        config: Project config dict.

    Returns:
        Config with 'id' fields removed at all levels.
    """
    if isinstance(config, dict):
        return {k: _strip_ids(v) for k, v in config.items() if k != "id"}
    elif isinstance(config, list):
        return [_strip_ids(item) for item in config]
    else:
        return config


def _apply_conditionals(
    config: dict[str, Any],
    conditionals: list[TemplateConditional],
    provided_vars: set[str],
    template_dir: Path,
    variables: dict[str, str] | None = None,
) -> tuple[dict[str, Any], list[str], dict[str, str]]:
    """Apply conditional rules based on which optional variables were provided.

    For each conditional that fires:
    - Removes DCs listed in remove_dc_tags from all workflows
    - Prunes links whose source_dc_tag or target_dc_tag references a removed DC
    - Repoints surviving DCs listed in override_dcs at the route's file layout
    - Overrides the active dashboard list

    Args:
        config: Resolved project config dict (modified in place).
        conditionals: List of conditional rules from template metadata.
        provided_vars: Set of variable names actually provided by the user.
        template_dir: Template directory for resolving dashboard paths.
        variables: Variable map, for the placeholders an override may carry.
            Conditionals run *after* the config-wide substitution pass, so an
            override written as `scan_filename: "{TREE_FILE}"` would otherwise
            reach the DC verbatim and read as a path that does not exist.

    Returns:
        Tuple of (modified_config, active_dashboard_rel_paths, removal_reasons),
        where removal_reasons maps each removed DC tag to a human-readable reason
        (used to build the project's expected-DC manifest).
    """
    removed_dc_tags: set[str] = set()
    removal_reasons: dict[str, str] = {}
    active_dashboards: list[str] = []
    overrides_by_tag: dict[str, Any] = {}

    for rule in conditionals:
        fires = False
        reason = ""
        if rule.if_var_absent and rule.if_var_absent not in provided_vars:
            fires = True
            reason = f"gated: {rule.if_var_absent} absent (if_var_absent)"
        elif rule.if_var_present and rule.if_var_present in provided_vars:
            fires = True
            reason = f"gated: {rule.if_var_present} present (if_var_present)"

        if not fires:
            continue

        # Collect DC tags to remove
        for tag in rule.remove_dc_tags:
            removed_dc_tags.add(tag)
            removal_reasons.setdefault(tag, reason)
            logger.info(f"Conditional rule: removing DC tag '{tag}'")

        # Collect DC source-binding overrides (last-write-wins per tag).
        # Resolved through the variable map first: the rule fires on a variable
        # being present, so pointing the DC at that variable's value is the
        # natural thing to write, and every override field can hold a path.
        for ov in rule.override_dcs:
            if variables:
                ov = DCOverride(**substitute_template_variables(ov.model_dump(), variables))
            overrides_by_tag[ov.data_collection_tag] = ov
            logger.info(f"Conditional rule: overriding DC source '{ov.data_collection_tag}'")

        # Override active dashboards. Multiple firing rules are last-write-wins;
        # warn if a later rule replaces a *different* selection so a future
        # multi-dashboard template (e.g. per-protocol variants) can't silently
        # pick the wrong one based on rule order.
        if rule.dashboards:
            if active_dashboards and active_dashboards != rule.dashboards:
                logger.warning(
                    f"Conditional dashboards override: {active_dashboards} → {rule.dashboards} "
                    f"(rule {rule.if_var_present or rule.if_var_absent})"
                )
            active_dashboards = rule.dashboards
            logger.info(f"Conditional rule: using dashboards {rule.dashboards}")

    # Remove DCs from all workflows
    if removed_dc_tags:
        for workflow in config.get("workflows", []):
            dcs = workflow.get("data_collections", [])
            original_count = len(dcs)
            workflow["data_collections"] = [
                dc for dc in dcs if dc.get("data_collection_tag") not in removed_dc_tags
            ]
            removed_count = original_count - len(workflow["data_collections"])
            if removed_count:
                logger.info(
                    f"Workflow '{workflow.get('name')}': removed {removed_count} DC(s) "
                    f"({', '.join(removed_dc_tags)})"
                )

        # Prune links referencing removed DCs
        surviving_links = []
        for link in config.get("links", []):
            src = link.get("source_dc_tag", "")
            tgt = link.get("target_dc_tag", "")
            if src in removed_dc_tags or tgt in removed_dc_tags:
                logger.info(f"Pruning link {src} → {tgt} (references removed DC)")
            else:
                surviving_links.append(link)
        config["links"] = surviving_links

    # Repoint surviving DCs at the route's file layout. Applied after removal so a
    # removed DC is never overridden; mutates the DC config in place so downstream
    # consumers (canonicals, dashboards) keep referencing the same tag.
    if overrides_by_tag:
        for workflow in config.get("workflows", []):
            for dc in workflow.get("data_collections", []):
                ov = overrides_by_tag.get(dc.get("data_collection_tag"))
                if ov is None:
                    continue
                cfg = dc.setdefault("config", {})
                if ov.scan_pattern is not None or ov.scan_filename is not None:
                    params = cfg.setdefault("scan", {}).setdefault("scan_parameters", {})
                    if ov.scan_pattern is not None:
                        params.setdefault("regex_config", {})["pattern"] = ov.scan_pattern
                    if ov.scan_filename is not None:
                        params["filename"] = ov.scan_filename
                if ov.format is not None:
                    cfg.setdefault("dc_specific_properties", {})["format"] = ov.format
                if ov.recipe is not None:
                    cfg.setdefault("transform", {})["recipe"] = ov.recipe
                if ov.source_overrides is not None:
                    so = cfg.setdefault("transform", {}).setdefault("source_overrides", {})
                    so.update(ov.source_overrides)
                if ov.dc_properties:
                    cfg.setdefault("dc_specific_properties", {}).update(ov.dc_properties)
                logger.info(f"Repointed DC '{dc.get('data_collection_tag')}' for route")

    return config, active_dashboards, removal_reasons


def _placeholders_in(node: Any) -> set[str]:
    """The ``{NAME}`` placeholders anywhere in a YAML node, keys and values alike."""
    if isinstance(node, str):
        return set(_TEMPLATE_VAR_RE.findall(node))
    if isinstance(node, dict):
        return set().union(*(_placeholders_in(k) | _placeholders_in(v) for k, v in node.items()))
    if isinstance(node, list):
        return set().union(*(_placeholders_in(item) for item in node))
    return set()


def variable_users(template_id: str | dict[str, Any], names: list[str]) -> dict[str, list[str]]:
    """The data collections of template ``template_id`` each variable of ``names`` reaches.

    ``template_id`` may also be an already-loaded template (a dict with its
    ``template:`` section), as an inline template is: it is never on disk.

    A collection reaches ``NAME`` when its definition holds the placeholder
    ``{NAME}`` (a file it scans, a path a recipe source is pointed at), or when
    a conditional on ``NAME`` (``if_var_present`` / ``if_var_absent``) removes
    or repoints it. Read from the template as written, before any
    substitution: a resolved configuration holds no placeholder any more, nor
    a collection a conditional removed, so it could not say either.

    Tags in the order the template declares its collections; one that only a
    conditional names, and the template does not declare, comes after them.
    """
    if isinstance(template_id, dict):
        raw_config = copy.deepcopy(template_id)
    else:
        raw_config = _load_yaml(str(locate_template(template_id)))
    section = raw_config.pop("template", None) or {}
    switched: dict[str, list[str]] = {name: [] for name in names}
    for rule in section.get("conditional") or []:
        conditional = TemplateConditional(**rule)
        for name in {conditional.if_var_present, conditional.if_var_absent} & set(names):
            switched[name] += conditional.remove_dc_tags
            switched[name] += [
                override.data_collection_tag for override in conditional.override_dcs
            ]

    users: dict[str, list[str]] = {name: [] for name in names}
    for workflow in raw_config.get("workflows") or []:
        for dc in workflow.get("data_collections") or []:
            tag = dc.get("data_collection_tag")
            if not tag:
                continue
            mentioned = _placeholders_in(dc)
            for name in names:
                if (name in mentioned or tag in switched[name]) and tag not in users[name]:
                    users[name].append(tag)
    for name in names:
        users[name] += [tag for tag in dict.fromkeys(switched[name]) if tag not in users[name]]
    return users


# ---------------------------------------------------------------------------
# Run provenance collection
# ---------------------------------------------------------------------------

# Fallback when a template declares no `provenance:` block: nf-core pipelines
# all write pipeline_info/params*.json, so at minimum the run's parameters are
# captured, ungrouped. Templates refine this with their own sources/groups.
# The three shapes the Nextflow connector already recognises (PARAMS_GLOBS).
# Listing only `params*.json` here meant a pipeline writing `nf-params.json`
# got a correct identity and template from the connector, then an ingestion
# report with an empty Parameters section, with nothing saying why.
_DEFAULT_PROVENANCE_SPEC = ProvenanceSpec(
    sources=[
        ProvenanceSource(
            name="params",
            glob=f"pipeline_info/{pattern}",
            format="json",
            pick="latest",
        )
        for pattern in PARAMS_GLOBS
    ],
    groups=[ProvenanceGroupRule(group="Parameters", key_patterns=["*"])],
)

# Truncation guard for pathological values (a value is a scalar in practice;
# a nested structure that survives exclude_keys is compact-serialised).
_PROVENANCE_VALUE_MAX = 500


def _provenance_format_for(path: Path, declared: str) -> str:
    if declared != "auto":
        return declared
    suffix = path.suffix.lower()
    if suffix == ".json":
        return "json"
    if suffix in (".yml", ".yaml"):
        return "yaml"
    return "tsv"


def _flatten_provenance(obj: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested mappings with dotted keys; everything else is a leaf."""
    if not isinstance(obj, dict):
        return {prefix or "value": obj}
    flat: dict[str, Any] = {}
    for k, v in obj.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            flat.update(_flatten_provenance(v, key))
        else:
            flat[key] = v
    return flat


def _parse_provenance_bytes(raw: bytes, fmt: str) -> dict[str, Any]:
    """Parse one provenance file's contents. Bytes, so it reads the same
    whether they came off a disk or out of an S3 object."""
    if fmt == "json":
        return _flatten_provenance(json.loads(raw))
    if fmt == "yaml":
        return _flatten_provenance(yaml.safe_load(raw) or {})
    # tsv: two-column key<TAB>value (extra columns ignored); '#' comments skipped
    flat: dict[str, Any] = {}
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t") if "\t" in line else line.split(",")
        if len(parts) >= 2:
            flat[parts[0].strip()] = parts[1].strip()
    return flat


def _parse_provenance_file(path: Path, fmt: str) -> dict[str, Any]:
    return _parse_provenance_bytes(path.read_bytes(), fmt)


def _stringify_provenance_value(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        try:
            out = json.dumps(v, separators=(",", ":"))
        except (TypeError, ValueError):
            out = str(v)
    else:
        out = str(v)
    return out if len(out) <= _PROVENANCE_VALUE_MAX else out[: _PROVENANCE_VALUE_MAX - 1] + "…"


def collect_run_provenance(
    data_root: str | Path | DataRoot | None,
    spec: ProvenanceSpec | None,
    extra_files: list[str] | None = None,
) -> tuple[list[ProvenanceEntry], list[str]]:
    """Collect the run's parameters / thresholds / tool versions.

    Generic across pipelines: the template's ``ProvenanceSpec`` names the files
    (globs under DATA_ROOT) and how keys map to display groups; ``extra_files``
    (the ``--provenance-file`` CLI flag) lets a user add an arbitrary recap
    file. Completeness is the contract: every key of every parsed file becomes
    an entry unless an explicit ``exclude_keys`` glob drops it — keys no group
    rule matches land in 'Other', never on the floor.

    ``data_root`` may be a path (the boot-time reference seeding passes one) or
    an already-built ``DataRoot``, which is how a remote run's ``pipeline_info/``
    is read out of the prefix listing rather than off a disk.

    Returns (entries ordered by group appearance, list of files read, relative
    to the data root). Best-effort: unreadable files are logged and skipped.
    """
    from fnmatch import fnmatch

    spec = spec or _DEFAULT_PROVENANCE_SPEC
    # Manifest-driven templates have no run directory at all: only the explicit
    # --provenance-file entries can be collected, the spec's globs have no root.
    root = as_data_root(data_root)

    def assign_group(key: str, source: ProvenanceSource | None) -> str:
        if source is not None and source.group:
            return source.group
        for rule in spec.groups:
            if any(fnmatch(key, pat) for pat in rule.key_patterns):
                return rule.group
        return "Other"

    highlight = set(spec.highlight)
    collected: list[tuple[str, str, str, Any]] = []  # (source, group, key, value)
    files_read: list[str] = []

    for source in spec.sources if root is not None else []:
        matches = root.glob(source.glob)
        if not matches:
            # sequencing-runs layouts keep pipeline_info one level down. Keep to
            # ONE run directory: globbing across all of them sorts the run name
            # before the timestamp, so `pick: latest` returned the last run
            # alphabetically while the run-info reader reads its identity from
            # the FIRST. The report then married one run's pipeline version to
            # another run's parameters. Same run for both, and the reader
            # records which one in extra["identity_from_run"].
            nested = root.glob(f"*/{source.glob}")
            if nested:
                first_run = nested[0].split("/", 1)[0]
                matches = [m for m in nested if m.split("/", 1)[0] == first_run]
        if not matches:
            logger.info(f"Provenance source '{source.name}': no file matches {source.glob!r}")
            continue
        if source.pick == "latest":
            matches = matches[-1:]
        elif source.pick == "first":
            matches = matches[:1]
        merged: dict[str, Any] = {}
        for relative in matches:
            try:
                merged.update(
                    _parse_provenance_bytes(
                        root.read_bytes(relative),
                        _provenance_format_for(Path(relative), source.format),
                    )
                )
                files_read.append(relative)
            except (OSError, ValueError, yaml.YAMLError) as e:
                logger.warning(
                    f"Provenance source '{source.name}': failed to parse {root.url(relative)}: {e}"
                )
        for key, value in merged.items():
            if any(fnmatch(key, pat) for pat in source.exclude_keys):
                continue
            collected.append((source.name, assign_group(key, source), key, value))

    for extra in extra_files or []:
        path = Path(extra).expanduser()
        if not path.is_file():
            logger.warning(f"--provenance-file: {path} not found, skipped")
            continue
        try:
            flat = _parse_provenance_file(path, _provenance_format_for(path, "auto"))
        except (OSError, ValueError, yaml.YAMLError) as e:
            logger.warning(f"--provenance-file: failed to parse {path}: {e}")
            continue
        files_read.append(str(path))
        for key, value in flat.items():
            collected.append(("user", "User provided", key, value))

    # Stable presentation order: groups in spec order (Other, then User provided,
    # last), keys alphabetical inside a group.
    group_order = {rule.group: i for i, rule in enumerate(spec.groups)}
    for source in spec.sources:
        if source.group is not None:
            group_order.setdefault(source.group, len(group_order))
    group_order.setdefault("Other", len(group_order))
    group_order.setdefault("User provided", len(group_order))

    collected.sort(key=lambda t: (group_order.get(t[1], len(group_order)), t[2]))
    entries = [
        ProvenanceEntry(
            source=src,
            group=group,
            key=key,
            value=_stringify_provenance_value(value),
            highlight=key in highlight,
        )
        for src, group, key, value in collected
    ]
    if entries:
        logger.info(
            f"Collected {len(entries)} run-provenance entries from "
            f"{len(files_read)} file(s): {', '.join(files_read)}"
        )
    return entries, files_read


def _params_newest_first(root: DataRoot, directory: str) -> list[str]:
    """``params_files_newest_first`` over a data root: root-relative paths, newest first."""
    from depictio.models.models.nextflow import PARAMS_GLOBS

    for pattern in PARAMS_GLOBS:
        matches = root.glob(f"{directory}/{pattern}")
        if matches:
            return list(reversed(matches))
    return []


def _ampliseq_dada2_label(params: dict) -> str | None:
    """The database label ampliseq >= 3.0 writes into the name of the DADA2
    taxonomy its single-taxonomy steps read (``rel-table-ASV_with-DADA2-<label>-tax.tsv``),
    spelt as workflows/ampliseq.nf does: the first listed ``--dada_ref_taxonomy``
    database with ``=`` and ``.`` turned to ``_``, or ``consolidated_<mode>`` when
    several databases are consolidated by another rule than ``first``."""
    databases = [db.strip() for db in str(params.get("dada_ref_taxonomy") or "").split(",")]
    databases = [db for db in databases if db]
    if not databases:
        return None
    mode = params.get("consolidate_taxonomies") or "first"
    if len(databases) > 1 and mode != "first":
        return f"consolidated_{mode}"
    return databases[0].replace("=", "_").replace(".", "_")


def _infer_phylum_level(root: DataRoot, params: dict) -> int | None:
    """Depth at which an ampliseq run's QIIME2 collapsed taxonomy ends in the Phylum.

    QIIME2 names ``barplot/level-N.csv`` and ``rel-table-N.tsv`` by depth, and a
    rank's depth depends on the reference database: ``sbdi-gtdb`` leads with a
    Domain, so its Phylum sits at 3 where a 7-rank database's sits at 2. Evidence,
    in order: rank-prefixed lineages in the barplot (``k__Bacteria;p__Firmicutes``);
    the rank columns of the DADA2 taxonomy table; the DADA2 database's taxlevels
    from params. Capped at ``tax_agglom_max``. None when nothing names a Phylum.
    """

    def header(relative: str, sep: str) -> list[str]:
        try:
            first = root.read_bytes(relative).split(b"\n", 1)[0].decode("utf-8", errors="replace")
        except (OSError, ValueError):
            return []
        return [cell.strip().strip('"') for cell in first.split(sep)]

    level: int | None = None
    for depth in range(1, 16):
        barplot = f"qiime2/barplot/level-{depth}.csv"
        if not root.exists(barplot):
            break
        if any(cell.rsplit(";", 1)[-1].strip().startswith("p__") for cell in header(barplot, ",")):
            level = depth
            break

    # DADA2 lineages carry no rank prefix, so the ranks come from its taxonomy
    # table (column 0 is the ASV ID, so a rank's column index is its depth), and
    # only when DADA2 is what QIIME2 collapsed: ampliseq prefers SIDLE and
    # phylogenetic placement over it.
    dada2_collapsed = not params or (
        bool(params.get("dada_ref_taxonomy"))
        and not params.get("skip_dada_taxonomy")
        and not params.get("skip_taxonomy")
        and not params.get("multiregion")
        and not (params.get("pplace_tree") and params.get("pplace_taxonomy"))
    )
    if level is None and dada2_collapsed:
        # ampliseq >= 3.0 takes a comma-separated list of databases, the first
        # feeding every single-taxonomy step, and names the table after the
        # classifier and database (`rel-table-ASV_with-DADA2-<db>-tax.tsv`).
        first_db = str(params.get("dada_ref_taxonomy") or "").split(",")[0].strip()
        ranks: list[str] = []
        for tax_table in (
            f"qiime2/rel_abundance_tables/rel-table-ASV_with-DADA2-{_ampliseq_dada2_label(params)}-tax.tsv",
            "qiime2/rel_abundance_tables/rel-table-ASV_with-DADA2-tax.tsv",
        ):
            ranks = header(tax_table, "\t")[1:]
            if ranks:
                break
        if not ranks and params:
            # ampliseq's precedence: --dada_assign_taxlevels, the database's
            # taxlevels, then DADA2's 7-rank default.
            databases = params.get("dada_ref_databases") or {}
            database = databases.get(first_db) or {}
            taxlevels = params.get("dada_assign_taxlevels") or database.get("taxlevels")
            ranks = (taxlevels or "Kingdom,Phylum,Class,Order,Family,Genus,Species").split(",")
        if "Phylum" in ranks:
            level = ranks.index("Phylum") + 1

    # The pipeline collapses no deeper than tax_agglom_max, so a deeper table
    # was never written.
    agglom_max = params.get("tax_agglom_max")
    if level is not None and type(agglom_max) is int and 0 < agglom_max < level:
        level = agglom_max
    return level


def _pick_input_file(root: DataRoot, keyword: str, suffixes: tuple[str, ...]) -> str | None:
    """The run's ``input/*<keyword>*`` file of one of ``suffixes``, as a location.

    nf-core pipelines copy the samplesheet and the metadata into ``<run>/input/``
    under a pipeline- or user-dependent name ("Samplesheet.tsv",
    "samplesheet.csv", "Metadata_full.tsv"), so they are located
    case-insensitively rather than by an exact name.

    The listing of ``input/`` is what stands in for ``iterdir`` here, and a
    listing has no file/directory distinction of its own, so the suffix is what
    separates a data file from a sub-prefix.
    """
    candidates = sorted(
        relative
        for relative in root.glob("input/*")
        if keyword in relative.rsplit("/", 1)[-1].lower()
        and Path(relative).suffix.lower() in suffixes
    )
    return root.url(candidates[0]) if candidates else None


def _pick_input_samplesheet(root: DataRoot) -> str | None:
    """The run's ``input/*samplesheet*`` sheet: CSV/TSV first, else a YAML/JSON one.

    A record sheet is only the fallback, so a run that ships both keeps the
    CSV/TSV sheet it has always been detected with.
    """
    return _pick_input_file(
        root, "samplesheet", (".csv", ".tsv", ".tab", ".txt")
    ) or _pick_input_file(root, "samplesheet", RECORD_SHEET_SUFFIXES)


def _read_run_params(root: DataRoot | str, *, full_dump_only: bool = False) -> dict:
    """The run's nf-core ``pipeline_info/params*.json``, parsed; ``{}`` when there
    is none (or none parses). Best effort: a run without one simply gets no
    params-derived variables.
    """
    # Locate the run's params.json. For "flat" projects (e.g. ampliseq, one run =
    # one DATA_ROOT) it sits directly under DATA_ROOT. For "sequencing-runs" projects
    # (e.g. viralrecon, DATA_ROOT aggregates run_*/ subdirs — incl. the per-run
    # symlink-parent validation convention) it sits one level down in a run subdir;
    # all runs of a project share a platform/protocol, so the first run's params is
    # representative for these route flags.
    #
    # Newest first: a resumed run leaves one params file per attempt, and only the
    # last describes the run that produced the outputs. Reading the first one meant
    # a pipeline re-run with a different --skip_* flag kept routing on the
    # abandoned attempt's value. Same ordering as the run-info connector
    # (params_files_newest_first), expressed through the data root so it holds
    # for a remote prefix too.
    root = as_data_root(root)
    candidates = _params_newest_first(root, "pipeline_info")
    if not candidates:
        for run in sorted({m.split("/", 1)[0] for m in root.glob("*/pipeline_info/*.json")}):
            candidates = _params_newest_first(root, f"{run}/pipeline_info")
            if candidates:
                # Info: aggregating run folders under one DATA_ROOT is the normal
                # sequencing-runs layout and nothing needs doing unless it mixes
                # platforms. Once per root and run folder.
                _log_once(
                    logging.INFO,
                    ("params-in-run-subdir", str(getattr(root, "location", root)), run),
                    f"params.json not found at DATA_ROOT; using a run subdir's params "
                    f"({run}) for route flags. If this DATA_ROOT "
                    f"mixes platforms (e.g. nanopore + illumina runs), pass the route flag "
                    f"explicitly via --var.",
                )
                break
    # full_dump_only, for from_params rules: only the dump nf-core writes
    # (params_<timestamp>.json). nf-params.json holds just the params the user
    # overrode, and a rule reads an absent param as off, so a default left out
    # of it would route the run wrongly.
    if full_dump_only:
        candidates = [c for c in candidates if c.rsplit("/", 1)[-1].startswith("params")]
    for candidate in candidates:
        try:
            params = json.loads(root.read_bytes(candidate))
        except (OSError, ValueError):
            continue
        # Best effort: a file that is not a JSON object sets nothing.
        return params if isinstance(params, dict) else {}
    return {}


def apply_params_rules(
    template_metadata: TemplateMetadata, params: dict, variables: dict[str, str]
) -> list[str]:
    """Set the variables the template's ``from_params`` rules derive from the
    run's params (``params`` as ``_read_run_params`` returns it). An explicit
    ``--var`` (already in ``variables``) always wins. Returns the names set."""
    added = []
    for name, value in template_metadata.variables_from_params(params).items():
        if name not in variables:
            variables[name] = value
            added.append(name)
    # Conditionals test presence, so `--var X=false` on a from_params variable
    # would still fire `if_var_present: X`: an explicit off unsets it instead,
    # the way to overrule a rule that misfires.
    for var in template_metadata.variables:
        if var.from_params is not None and var.name in variables:
            if not _param_truthy(variables[var.name]):
                del variables[var.name]
                logger.info(f"{var.name} set off explicitly: unset, its conditionals do not fire")
    if added:
        logger.info(f"Set from the run's params.json: {', '.join(sorted(added))}")
    return added


def _introspect_pipeline_params(
    root: DataRoot | str, variables: dict[str, str], params: dict | None = None
) -> None:
    """What the run's params and outputs say that a template's ``from_params``
    rules cannot: values found in the outputs rather than flags.

    The flags themselves (``--skip_*``, platform, route parameters) are declared
    per template, on each variable's ``from_params`` (``ParamRule``), and applied
    by ``resolve_template_config``. Here, never overriding an explicit ``--var``:
      - ``PPLACE_TREE_FILE``: ampliseq phylogenetic-placement runs (``pplace_tree``
        set); the path of the grafted tree under ``pplace/``, the route's only Newick
      - ``PHYLUM_LEVEL``: ampliseq's QIIME2 collapse depth of the Phylum (see
        ``_infer_phylum_level``), with ``CLASS_LEVEL``, ``ORDER_LEVEL``,
        ``FAMILY_LEVEL`` and ``GENUS_LEVEL`` one depth deeper each; the ranks also
        follow an explicit ``--var PHYLUM_LEVEL``
      - ``METADATA_FILE``: the run's metadata copy under ``input/`` when the run
        used one
      - ``DADA2_REF_DB``: the database label ampliseq 3.x writes into the name
        of the DADA2 taxonomy its single-taxonomy steps read
    """
    root = as_data_root(root)
    if params is None:
        params = _read_run_params(root)

    # Ahead of the no-params return: the outputs alone can name the Phylum depth.
    # The deeper ranks follow whichever value wins, an explicit --var included.
    phylum_level = str(variables.get("PHYLUM_LEVEL") or _infer_phylum_level(root, params))
    if phylum_level.isdigit():
        variables.setdefault("PHYLUM_LEVEL", phylum_level)
        for offset, name in enumerate(
            ("CLASS_LEVEL", "ORDER_LEVEL", "FAMILY_LEVEL", "GENUS_LEVEL"), start=1
        ):
            variables.setdefault(name, str(int(phylum_level) + offset))

    if not params:
        return

    dada2_label = _ampliseq_dada2_label(params)
    if dada2_label:
        variables.setdefault("DADA2_REF_DB", dada2_label)

    # ampliseq phylogenetic placement never writes qiime2/phylogenetic_tree/tree.nwk;
    # the tree is the EPA-ng graft under pplace/. Keyed on the reference tree input
    # because run_pplace stays false on runs that pass the pplace_* inputs directly.
    # Top level of pplace/ only: gappa/ keeps a copy that must not be picked.
    if params.get("pplace_tree"):
        grafts = root.glob("pplace/*.graft.*.epa_result.newick")
        if grafts:
            variables.setdefault("PPLACE_TREE_FILE", root.url(grafts[0]))

    # Auto-fill METADATA_FILE from the run's input/ when the run used metadata
    # (params 'metadata' is the source URL; the copy lands in input/).
    if "METADATA_FILE" not in variables and params.get("metadata"):
        metadata_file = _pick_input_file(root, "metadata", (".tsv", ".csv", ".txt"))
        if metadata_file:
            variables["METADATA_FILE"] = metadata_file
            logger.info(f"METADATA_FILE auto-detected from params + input/: {metadata_file}")


# Rows read to judge whether a metadata column can group samples. A metadata
# sheet is one row per sample; past this many the first rows are a fair sample.
_METADATA_SNIFF_ROWS = 5000


def _read_head_lines(location: str, root: DataRoot | None, max_lines: int) -> list[str] | None:
    """The first ``max_lines`` lines of ``location``, read through the data root when it lives there.

    A METADATA_FILE may legitimately sit outside the root (an absolute path
    passed with ``--var``), and a manifest-driven template has no root at all,
    so the local filesystem stays the fallback. Only a remote root's own objects
    are read remotely.
    """
    if root is not None:
        relative = root.relative_of(location)
        if relative is not None and root.exists(relative):
            try:
                raw = root.read_bytes(relative)
            except (OSError, ValueError) as exc:
                logger.warning(f"Could not read metadata file for column detection: {exc}")
                return None
            text = raw.decode("utf-8", errors="replace")
            return [line.rstrip("\r") for line in text.split("\n", max_lines)[:max_lines]]

    if location.lower().startswith("https://"):
        return _read_https_head_lines(location, max_lines)
    if "://" in location:
        # A URL outside the root: we cannot read it from here. Falling through
        # to the filesystem would only mis-report it as absent.
        return None
    if not _local_fallback_allowed(root, location):
        return None

    path = Path(location)
    if not path.is_file():
        return None
    try:
        lines: list[str] = []
        with open(path) as fh:
            for line in fh:
                lines.append(line.rstrip("\r\n"))
                if len(lines) >= max_lines:
                    break
        return lines
    except OSError as exc:
        logger.warning(f"Could not read metadata file for column detection: {exc}")
        return None


def _read_https_head_lines(url: str, max_lines: int) -> list[str] | None:
    """The first ``max_lines`` lines of a public https file, or None when it cannot be read.

    Through the remote-fetch gateway in server context (scheme, private
    addresses, size cap), directly in the CLI, the same split the url-mode
    scan makes.
    """
    from depictio.api.v1.remote_fetch import (
        direct_fetch_text,
        fetch_validated_text,
        is_server_context,
    )

    try:
        text = fetch_validated_text(url) if is_server_context() else direct_fetch_text(url)
    except Exception as exc:
        logger.warning(f"Could not read metadata file for column detection: {exc}")
        return None
    return [line.rstrip("\r") for line in text.split("\n", max_lines)[:max_lines]]


def _pick_group_column(cols: list[str], rows: list[list[str]], default: str | None) -> str | None:
    """The metadata column ``GROUP_COL`` should name (see ``pick_group_column``).

    The recipes that name a group column fall back to the same rule, so they
    carry the column the dashboard asks for.
    """
    from depictio.recipes.lib.group_column import pick_group_column

    return pick_group_column(cols, rows, default)


def _auto_detect_metadata_columns(
    metadata_location: str,
    variables: dict[str, str],
    root: DataRoot | None = None,
    defaults: dict[str, str] | None = None,
) -> None:
    """Read the metadata file and auto-populate GROUP_COL and ANNOTATION_COLS.

    The first column is assumed to be the sample ID.  All subsequent columns are
    treated as annotation columns.  When GROUP_COL was not provided (``--var``,
    params rules), it becomes the template's declared default if the metadata
    has that column, else the first annotation column that groups samples
    (``_pick_group_column``).

    Args:
        metadata_location: Path or URL of the metadata file (TSV or CSV).
        variables: Variables dict to update in place.
        root: Data root the location is read through when it lives under it.
        defaults: The template's declared variable defaults.
    """
    lines = _read_head_lines(metadata_location, root, _METADATA_SNIFF_ROWS + 1)
    header_line = lines[0].strip() if lines else ""
    if not header_line:
        return
    sep = "\t" if "\t" in header_line else ","
    cols = [c.strip() for c in header_line.split(sep)]
    if len(cols) < 2:
        return
    rows = [line.split(sep) for line in (lines or [])[1:] if line.strip()]
    # First column is always the sample ID; the rest are annotations.
    # The ID column name is pipeline/user dependent (nf-core test data uses
    # "ID", the megatest metadata uses "sample"), so expose it as a variable
    # that the metadata→* link source columns substitute against.
    variables.setdefault("METADATA_ID_COL", cols[0])
    annotation_cols = [c for c in cols[1:] if c]
    if annotation_cols:
        if "GROUP_COL" not in variables:
            group_col = _pick_group_column(cols, rows, (defaults or {}).get("GROUP_COL"))
            if group_col:
                variables["GROUP_COL"] = group_col
        variables.setdefault("GROUP_COL_DISPLAY", variables["GROUP_COL"].replace("_", " ").title())
        variables["ANNOTATION_COLS"] = ",".join(annotation_cols)
        logger.info(
            f"Metadata auto-detect: {len(annotation_cols)} annotation columns "
            f"({', '.join(annotation_cols)}), GROUP_COL={variables['GROUP_COL']}"
        )


UNBOUND_VAR_SENTINEL = "__DEPICTIO_UNBOUND_{name}__"


def resolve_template(
    template_id: str,
    data_root: str | Path | DataRoot | None,
    project_name: str | None = None,
    extra_vars: dict[str, str] | None = None,
    provenance_files: list[str] | None = None,
    allow_missing_vars: bool = False,
    CLI_config=None,
) -> tuple[dict[str, Any], TemplateMetadata, TemplateOrigin, list[Path], dict[str, str]]:
    """Load template YAML, substitute variables, apply conditionals, return resolved config.

    This is the main entry point for the template system. It:
    1. Locates the template YAML
    2. Extracts and validates template metadata
    3. Builds variables dict (DATA_ROOT + extra_vars from --var flags)
    4. Validates required variables; skips optional vars gracefully if absent
    5. Substitutes template variables in all paths
    6. Applies conditional rules (remove DCs, prune links, select dashboards)
    6a. Repoints every DC at a remote root, when the root is one
    6b. Prunes optional single-file DCs whose source is absent
    6c. Materializes recipe DCs that ship a pre-computed seed
    7. Strips hardcoded IDs
    8. Sets project name
    9. Builds TemplateOrigin for DB tracking
    10. Resolves dashboard YAML paths

    Args:
        template_id: Template identifier (e.g., 'nf-core/ampliseq/2.16.0').
        data_root: The user's data root: a directory path, an ``s3://`` prefix,
            an already-built ``DataRoot``, or None for manifest-driven templates
            whose sources are named by the manifest instead (every root-derived
            step, i.e. params introspection, samplesheet/metadata
            auto-detection, is skipped in that case).
        project_name: Custom project name. If None, auto-generated from template.
        extra_vars: Additional variables from --var KEY=VALUE flags (e.g., METADATA_FILE).
        provenance_files: Extra recap files from --provenance-file, collected
            on top of the template's provenance spec.
        allow_missing_vars: Fill missing required variables with
            ``UNBOUND_VAR_SENTINEL`` instead of raising (for --bind); the
            caller must then check none survives (``assert_no_unbound_vars``).
        CLI_config: Used to build a remote root's S3 client (credentials and
            endpoint). Ignored for a local root or an already-built one.

    Returns:
        Tuple of (resolved_config_dict, template_metadata, template_origin,
        dashboard_paths, resolved_variables).

    Raises:
        FileNotFoundError: If template not found.
        ValueError: If template metadata is invalid or required variables missing.
    """
    # 1. Locate and load template YAML
    template_path = locate_template(template_id)
    logger.info(f"Loading template from: {template_path}")
    raw_config = _load_yaml(str(template_path))
    return resolve_template_config(
        raw_config,
        template_dir=template_path.parent,
        data_root=data_root,
        project_name=project_name,
        extra_vars=extra_vars,
        provenance_files=provenance_files,
        allow_missing_vars=allow_missing_vars,
        CLI_config=CLI_config,
        source=str(template_path),
    )


def resolve_template_config(
    raw_config: dict[str, Any],
    *,
    template_dir: Path | None,
    data_root: str | Path | DataRoot | None,
    project_name: str | None = None,
    extra_vars: dict[str, str] | None = None,
    provenance_files: list[str] | None = None,
    allow_missing_vars: bool = False,
    CLI_config=None,
    source: str = "<inline template>",
) -> tuple[dict[str, Any], TemplateMetadata, TemplateOrigin, list[Path], dict[str, str]]:
    """:func:`resolve_template` for a template already loaded: steps 2 to 11.

    For a template that is not a file, such as the one the Project Builder
    assembles and hands to ``POST /projects/from_run``. ``raw_config`` is
    consumed (its ``template:`` section is popped), so pass a copy to keep it.
    ``template_dir`` is where the template's dashboards are; None for a
    template without a directory, which then may not declare any dashboard.
    ``source`` names the template in errors.
    """
    # 2. Extract and validate template metadata
    template_section = raw_config.pop("template", None)
    if template_section is None:
        raise ValueError(
            f"YAML at {source} does not contain a 'template' section. "
            "This file is not a valid template."
        )

    template_metadata = TemplateMetadata(**template_section)
    logger.info(f"Template: {template_metadata.template_id} v{template_metadata.version}")

    # 3. Build variables dict: DATA_ROOT when a data root is given (None for
    # manifest-driven templates); extra_vars adds --var values.
    # The root is built once here and threaded through every step below, so a
    # remote root costs one listing rather than one per question. DATA_ROOT is
    # the root's own location: absolute for a directory, verbatim for a URL
    # (`Path("s3://b/k").absolute()` would yield `<cwd>/s3:/b/k`).
    root = as_data_root(data_root, CLI_config)
    data_root_abs: str | None = root.location if root is not None else None
    variables: dict[str, str] = {}
    if data_root_abs is not None:
        # Without its trailing slash: `{DATA_ROOT}/input` on `s3://b/run/` would
        # read `s3://b/run//input`, an empty segment object stores refuse.
        variables["DATA_ROOT"] = data_root_abs.rstrip("/") or data_root_abs
    if extra_vars:
        variables.update(extra_vars)

    # 3a. The run's own params.json: the template's ``from_params`` rules set its
    # route variables (--skip_*, platform...), then what only the outputs tell
    # (introspection). Neither overrides an explicit --var.
    if root is not None:
        run_params = _read_run_params(root)
        apply_params_rules(
            template_metadata, _read_run_params(root, full_dump_only=True), variables
        )
        _introspect_pipeline_params(root, variables, run_params)

    # 3b. Collect the run's provenance (parameters, thresholds, tool versions)
    # per the template's spec — persisted on TemplateOrigin for the ingestion
    # report and the dashboard Settings drawer.
    run_provenance, run_provenance_files = collect_run_provenance(
        root, template_metadata.provenance, provenance_files
    )

    # 3b. Auto-detect metadata annotation columns when METADATA_FILE is provided.
    # A relative METADATA_FILE resolves against the root first, then the CWD;
    # an absolute one outside the root is read where it is (CLI only, see
    # ``_read_head_lines``).
    if "METADATA_FILE" in variables:
        _auto_detect_metadata_columns(
            variables["METADATA_FILE"],
            variables,
            root,
            defaults=template_metadata.get_variable_defaults(),
        )

    # 3c. Auto-resolve SAMPLESHEET_FILE from the run's input/ directory when not
    # supplied, so the caller does not have to pass an explicit path.
    if "SAMPLESHEET_FILE" not in variables and root is not None:
        samplesheet = _pick_input_samplesheet(root)
        if samplesheet:
            variables["SAMPLESHEET_FILE"] = samplesheet
            logger.info(f"Samplesheet auto-detected: {samplesheet}")

    # 3d. Declared defaults (e.g. GENOME: hg38, GROUP_COL: Condition) fill whatever
    # the run left unset. They run BEFORE the generic sentinels below so a template's
    # own default wins over them, and they are excluded from `provided_vars`: a
    # default must not fire an `if_var_present` conditional, it only resolves
    # `{NAME}` placeholders in template.yaml and the dashboard YAMLs.
    _before_defaults = set(variables)
    apply_variable_defaults(variables, template_metadata)
    defaulted_vars = set(variables) - _before_defaults

    # Metadata ID column defaults to "sample" (megatest convention) when no
    # metadata file is present; the metadata→* links are pruned in that case, so
    # the placeholder simply resolves harmlessly.
    variables.setdefault("METADATA_ID_COL", "sample")

    # GROUP_COL drives per-group faceting/colouring in dashboards. When no
    # metadata (or no annotation column) is available it cannot resolve to a real
    # data column, so default it to a sentinel that no column matches: group-aware
    # figures test `'{GROUP_COL}' in df.columns` and fall back to an ungrouped
    # view, and the display label keeps titles readable instead of leaking the
    # raw `{GROUP_COL_DISPLAY}` placeholder.
    variables.setdefault("GROUP_COL", "__no_group__")
    variables.setdefault("GROUP_COL_DISPLAY", "Group")

    provided_vars: set[str] = set(variables.keys()) - defaulted_vars

    # 4. Validate required variables; warn about unknown extras
    required_vars = template_metadata.get_required_variable_names()
    missing_vars = [v for v in required_vars if v not in variables]
    if missing_vars and allow_missing_vars:
        # --bind replaces whole scan blocks after resolution, which can make a
        # required variable irrelevant (e.g. MANIFEST_URL once every manifest DC
        # is bound elsewhere). Substitute a sentinel now; the caller must verify
        # none survives binding, so a genuinely-needed variable still fails loudly.
        for name in missing_vars:
            variables[name] = UNBOUND_VAR_SENTINEL.format(name=name)
        logger.info(
            f"Deferred template variables (expected to be replaced by --bind): "
            f"{', '.join(missing_vars)}"
        )
        missing_vars = []
    if missing_vars:
        raise ValueError(
            f"Missing required template variables: {', '.join(missing_vars)}. "
            f"Provided: {', '.join(variables.keys())}"
        )

    # Only what --var passed: the defaults filled in above (GROUP_COL,
    # METADATA_ID_COL, the params.json flags) are not the user's to explain.
    declared_var_names = {var.name for var in template_metadata.variables}
    for v in extra_vars or {}:
        if v not in declared_var_names and v != "DATA_ROOT":
            logger.warning(f"Variable '{v}' provided via --var but not declared in template")

    # 5. Substitute template variables in all paths
    resolved_config = substitute_template_variables(raw_config, variables)

    # 5b. Snapshot the full DC superset before any pruning, so the expected-DC
    # manifest can record what the template expected (incl. gated-out optionals).
    dc_superset = _collect_dc_superset(resolved_config)
    removal_reasons: dict[str, str] = {}

    # 6. Apply conditional rules based on which optional vars were provided
    if template_dir is None and (template_metadata.dashboards or template_metadata.conditional):
        raise ValueError(
            f"{source} has no directory, so it cannot declare dashboards or conditionals."
        )
    resolved_config, conditional_dashboards, conditional_reasons = _apply_conditionals(
        resolved_config,
        template_metadata.conditional,
        provided_vars,
        template_dir or Path("."),
        variables,
    )
    removal_reasons.update(conditional_reasons)

    # 6a. A remote data root is a --bind for every data collection: the paths the
    # template declares are now s3:// URLs, so each DC's scan mode is rewritten to
    # its remote counterpart (single -> url, recursive -> s3_prefix). Placed after
    # substitution and the conditionals - a gated-out DC is never rewritten - and
    # before the prune below, so the prune sees `url` DCs rather than `single` ones
    # holding a filename ScanSingle would reject outright.
    # An explicit --bind still runs after resolution (in run.py) and still wins.
    if root is not None and root.is_remote:
        from depictio.cli.cli.utils.bindings import apply_remote_data_root

        for note in apply_remote_data_root(resolved_config, root):
            logger.info(f"Remote data root: {note}")

    # 6b. Prune optional single-file DCs whose file is absent. Scoped strictly to
    # DCs flagged optional with a single-file scan (e.g. the phylogenetic tree,
    # only produced by some ampliseq sub-workflows) so a legitimate run that simply
    # lacks that output ingests the rest instead of failing the Project model's
    # ScanSingle existence check. Required DCs and recipe/glob DCs are untouched —
    # their absence still surfaces as a loud error.
    resolved_config, pruned_optional = _prune_missing_optional_single_file_dcs(
        resolved_config, root
    )
    if pruned_optional:
        logger.info(
            f"Pruned {len(pruned_optional)} optional DC(s) with missing source files: "
            f"{', '.join(pruned_optional)}"
        )
        for tag in pruned_optional:
            removal_reasons.setdefault(tag, OPTIONAL_SOURCE_MISSING_REASON)

    # 6c. Materialize recipe DCs that ship a pre-computed seed
    #     ({data_root}/{dc_tag}.tsv). Parity with the boot-time reference
    #     resolver: the seed short-circuits the recipe, so a bundled template is
    #     ingestible from its own directory even though it does not ship the
    #     recipes' raw inputs. A DC with no seed is left untouched and its recipe
    #     runs exactly as before.
    #
    #     Placement is constrained on both sides: after `_apply_conditionals` so a
    #     gated-out DC stays gated out even when a seed sits next to it, and
    #     before `_strip_ids` / `_build_expected_dcs` so tags and links are still
    #     intact and the manifest reflects the final config.
    #     Seeds live under DATA_ROOT, so manifest-driven templates (no root at
    #     all) have nothing to materialize.
    materialized_seeds: list[str] = []
    if root is not None:
        materialized_seeds, _ = materialize_recipe_seeds(resolved_config, root, drop_missing=False)
    if materialized_seeds:
        logger.info(
            f"Materialized {len(materialized_seeds)} recipe DC(s) from pre-computed seeds: "
            f"{', '.join(materialized_seeds)}"
        )

    # 7. Strip hardcoded IDs (fresh project gets new ones)
    resolved_config = _strip_ids(resolved_config)

    # 8. Set project name
    if project_name:
        resolved_config["name"] = project_name
    elif "name" not in resolved_config or not resolved_config.get("name"):
        # template_metadata.template_id (resolved), not the raw template_id param —
        # otherwise "nf-core/ampliseq/latest" runs all name-collide under one
        # generic project name instead of the concrete version actually ingested.
        if root is not None:
            suffix = root.name
        else:
            # Manifest-driven: derive the suffix from the manifest filename.
            manifest_url = variables.get("MANIFEST_URL", "")
            suffix = Path(manifest_url.split("?", 1)[0]).stem or "manifest"
        resolved_config["name"] = f"{template_metadata.template_id} - {suffix}"

    # 9. Build TemplateOrigin for DB tracking
    expected_dcs = _build_expected_dcs(dc_superset, resolved_config, removal_reasons)
    template_origin = TemplateOrigin(
        template_id=template_metadata.template_id,
        template_version=template_metadata.version,
        data_root=data_root_abs,
        variables=dict(variables),
        applied_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        config_snapshot=copy.deepcopy(resolved_config),
        expected_data_collections=expected_dcs,
        run_provenance=run_provenance,
        run_provenance_files=run_provenance_files,
        unrecognised_files=template_metadata.unrecognised_files,
    )

    # 10. Inject template_origin into config
    resolved_config["template_origin"] = template_origin.model_dump()

    # 11. Resolve dashboard YAML paths — conditional overrides template defaults
    active_dashboard_rels = conditional_dashboards or template_metadata.dashboards
    dashboard_paths: list[Path] = []
    for rel_path in active_dashboard_rels if template_dir is not None else ():
        abs_path = (template_dir / rel_path).resolve()
        if abs_path.is_file():
            dashboard_paths.append(abs_path)
            logger.info(f"Dashboard found: {abs_path}")
        else:
            logger.warning(f"Dashboard YAML not found: {abs_path}")

    logger.info(f"Template resolved successfully. Project name: {resolved_config['name']}")
    return resolved_config, template_metadata, template_origin, dashboard_paths, variables


def template_family(template_id: str) -> str:
    """A template id without its version: ``nf-core/rnaseq`` for ``nf-core/rnaseq/3.26.0``."""
    return "/".join(
        part
        for part in template_id.split("/")
        if part and part != "latest" and not _VERSION_DIR_RE.match(part)
    )


def dashboard_source_key(
    path: Path,
    template_id: str | None = None,
    template_dir: Path | None = None,
    base_dir: Path | None = None,
) -> str:
    """The stable origin the server files an imported dashboard under.

    A re-import with overwrite updates the dashboard with the same key, so the
    key must not change when the dashboard is renamed, and should not change
    when nothing about where it came from did:

    - a template's own dashboard: ``<template id without version>:<path in the
      template>``, e.g. ``nf-core/rnaseq:dashboards/base.yaml``. Without the
      version, moving a project to a newer template refreshes the same dashboards;
    - another file under ``base_dir`` (the directory of --project-config-path):
      ``file:<path relative to it>``, e.g. ``file:dashboards/main.yaml``, so two
      files with the same name in different folders stay apart;
    - anything else, a --dashboard file next to --template say: ``file:<absolute
      path>``, e.g. ``file:/data/qc/dashboard.yaml``. Its name alone would file
      ``qc/dashboard.yaml`` and ``expr/dashboard.yaml`` as one dashboard.
    """
    resolved = path.resolve()
    if template_id and template_dir is not None:
        root = template_dir.resolve()
        if resolved.is_relative_to(root):
            return f"{template_family(template_id)}:{resolved.relative_to(root).as_posix()}"
    if base_dir is not None:
        root = base_dir.resolve()
        if resolved.is_relative_to(root):
            return f"file:{resolved.relative_to(root).as_posix()}"
    return f"file:{resolved.as_posix()}"


def dashboard_outcome(result: dict[str, Any]) -> str:
    """What an import did to a dashboard, as printed: ``created``, ``replaced``,
    ``kept``, or ``kept (2 tabs added)`` for a kept family that gained tabs."""
    added = result.get("tabs_added") or 0
    if not added:
        return str(result["status"])
    return f"{result['status']} ({added} tab{'s' if added > 1 else ''} added)"


def _main_dashboard_of(document: Any) -> dict | None:
    """The main dashboard a dashboard file holds: a multi-tab file's
    ``main_dashboard``, or the file itself unless it is a child tab."""
    if not isinstance(document, dict):
        return None
    if isinstance(document.get("main_dashboard"), dict):
        return document["main_dashboard"]
    if document.get("parent_dashboard_tag") or document.get("is_main_tab") is False:
        return None
    return document


def _rename_main_dashboard(documents: list[Any], dashboard_name: str) -> Any:
    """Title the first main dashboard ``dashboard_name`` and keep its tabs attached.

    A child-tab file names its parent by title (``parent_dashboard_tag``), so the
    files that named the old title follow the rename; they keep their own titles.
    Returns the document that holds the renamed main dashboard, None without one.
    """
    renamed = next((doc for doc in documents if _main_dashboard_of(doc) is not None), None)
    main = _main_dashboard_of(renamed)
    if main is None:
        return None
    old_title = main.get("title")
    main["title"] = dashboard_name
    if old_title is not None:
        for doc in documents:
            if isinstance(doc, dict) and doc.get("parent_dashboard_tag") == old_title:
                doc["parent_dashboard_tag"] = dashboard_name
    return renamed


def import_dashboards_from_template(
    dashboard_paths: list[Path],
    api_url: str,
    headers: dict[str, str],
    project_id: str | None = None,
    reset: bool = False,
    variables: dict[str, str] | None = None,
    dashboard_name: str | None = None,
    template_id: str | None = None,
    base_dir: Path | None = None,
    template_version: str | None = None,
) -> list[dict[str, Any]]:
    """Import dashboard YAML files from a template into the server.

    Called after project sync during ``depictio ingest`` to create the template's
    default dashboards, or the ``--dashboard`` files.

    A dashboard the project already has (imported from the same file, found by
    ``dashboard_source_key``, else by title) is kept as it is, edits made in the
    viewer included; only ``dashboard_name`` renames the main one, and a kept
    multi-tab dashboard gains the tabs of the file it lacks. With ``reset`` it is
    replaced by the file's, keeping its current title.

    Args:
        dashboard_paths: Absolute paths to dashboard YAML files.
        api_url: Base API URL (e.g., ``http://localhost:8058``).
        headers: Auth headers (from ``generate_api_headers``).
        project_id: Project ObjectId string. When provided, overrides
            ``project_tag`` inside the YAML.
        reset: Replace the dashboards the project already has, instead of
            keeping them.
        variables: Template variables to substitute in dashboard YAML
            (e.g., ``{GROUP_COL}`` placeholders).
        dashboard_name: When provided, titles the main dashboard, on a refresh
            too (child tabs keep their own titles and stay attached to it).
        template_id: The resolved template's id, for the source keys of the
            template's own dashboards.
        base_dir: Directory of the --project-config-path file, for the source
            keys of the dashboards under it.
        template_version: The template's own revision (``template.version``).
            With ``template_id``, each dashboard the server writes records both
            as its ``template_origin``. Only the template's own dashboards are
            stamped: a ``--dashboard`` file next to ``--template`` is not part
            of the template, so it claims no revision of it.

    Returns:
        List of result dicts, one per dashboard file.  Each contains
        ``path``, ``success``, and either ``dashboard_id``/``title``/``status``
        (``created``, ``kept`` or ``replaced``) or ``error``, and
        ``tabs_added`` for a kept multi-tab dashboard that gained tabs.
    """
    results: list[dict[str, Any]] = []
    url = f"{api_url}/depictio/api/v1/dashboards/import/yaml"

    template_dir = None
    if template_id:
        try:
            template_dir = locate_template(template_id).parent
        except FileNotFoundError:
            logger.debug(f"Template {template_id} not found: dashboards keyed by file path")

    # Read every file first: --dashboard-name has to know which file holds the
    # main dashboard before it can re-point the child-tab files that name it, and
    # a child tab is sent with the key of the file that holds its parent.
    edited = bool(variables or dashboard_name)
    keys = [
        dashboard_source_key(path, template_id, template_dir, base_dir) for path in dashboard_paths
    ]
    loaded: list[tuple[str, Any] | Exception] = []
    for path in dashboard_paths:
        try:
            text = path.read_text(encoding="utf-8")
            parsed = yaml.safe_load(text)
            if variables:
                parsed = substitute_template_variables(parsed, variables)
            loaded.append((text, parsed))
        except Exception as exc:
            loaded.append(exc)
    renamed = None
    if dashboard_name:
        renamed = _rename_main_dashboard(
            [item[1] for item in loaded if isinstance(item, tuple)], dashboard_name
        )
    main_keys: dict[str, str] = {}
    for key, item in zip(keys, loaded, strict=True):
        main = _main_dashboard_of(item[1]) if isinstance(item, tuple) else None
        if main is not None and isinstance(main.get("title"), str):
            main_keys.setdefault(main["title"], key)

    for path, key, item in zip(dashboard_paths, keys, loaded, strict=True):
        entry: dict[str, Any] = {"path": str(path), "success": False}
        try:
            if isinstance(item, Exception):
                raise item
            text, parsed = item
            # Substituted and/or renamed: send the edited document, else the file as is.
            # sort_keys=False: PyYAML sorts mapping keys by default, which re-ordered
            # every dict-shaped config on import (record_card sections came out
            # alphabetical).
            yaml_content = (
                yaml.dump(parsed, default_flow_style=False, allow_unicode=True, sort_keys=False)
                if edited
                else text
            )

            # A dashboard the project has is kept, or replaced under its current
            # title (renamed in the viewer, say); --dashboard-name still titles the
            # main one. The parent is found by its key, as its title may be one
            # the YAML does not know. A server from before `existing` reads
            # overwrite instead, so it is sent only to replace: without it, that
            # server answers 409 for a dashboard the project has, which is kept.
            params: dict[str, str | bool] = {
                "source_key": key,
                "keep_titles": True,
                "existing": "replace" if reset else "keep",
            }
            if reset:
                params["overwrite"] = True
            if dashboard_name and renamed is not None and parsed is renamed:
                params["main_title"] = dashboard_name
            parent_tag = parsed.get("parent_dashboard_tag") if isinstance(parsed, dict) else None
            if parent_tag in main_keys:
                params["parent_source_key"] = main_keys[parent_tag]
            if project_id:
                params["project_id"] = project_id
            if template_id and template_version and template_dir is not None:
                if path.resolve().is_relative_to(template_dir.resolve()):
                    params["template_id"] = template_id
                    params["template_version"] = template_version

            response = httpx.post(
                url,
                params=params,
                content=yaml_content,
                headers={**headers, "Content-Type": "text/plain"},
                timeout=60,
            )

            if response.status_code == 200:
                data = response.json()
                updated = data.get("updated", False)
                entry.update(
                    success=True,
                    dashboard_id=data.get("dashboard_id"),
                    title=data.get("title"),
                    updated=updated,
                    # A server from before `existing` reports `updated` only.
                    status=data.get("status") or ("replaced" if updated else "created"),
                    dash_url=data.get("dash_url"),
                )
                if data.get("tabs_added"):
                    entry["tabs_added"] = data["tabs_added"]
                logger.info(
                    f"Dashboard {dashboard_outcome(entry)}: {data.get('title')} ({path.name})"
                )
            elif response.status_code == 409 and not reset:
                # A server from before `existing`: the project has this dashboard.
                entry.update(success=True, updated=False, status="kept")
                doc = _main_dashboard_of(parsed) or parsed
                if isinstance(doc, dict) and doc.get("title"):
                    entry["title"] = doc["title"]
                logger.info(f"Dashboard kept: {entry.get('title')} ({path.name})")
            else:
                detail = response.text
                try:
                    detail = response.json().get("detail", detail)
                except Exception:
                    pass
                entry["error"] = f"HTTP {response.status_code}: {detail}"
                # Debug, not error: the caller prints this as its ✗ line.
                logger.debug(f"Dashboard import failed for {path.name}: {entry['error']}")

        except Exception as exc:
            entry["error"] = str(exc)
            logger.debug(f"Dashboard import failed for {path.name}: {exc}")

        results.append(entry)

    return results
