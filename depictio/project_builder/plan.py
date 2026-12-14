"""Resolve an ad-hoc template against a data root, and report what it would ingest.

Shared by the standalone server's ``/plan`` and by ``from_run``'s handling of
an inline template: the same ``resolve_template_config`` a template file goes
through, then the from_run dry-run preview, in the ``FromRunReport`` shape the
run-folder dialog already renders.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from pydantic import ValidationError

from depictio.cli.cli.utils.data_root import DataRoot
from depictio.cli.cli.utils.template_preview import preview_data_root, report_rows, scan_dc_hits
from depictio.cli.cli.utils.templates import resolve_template_config
from depictio.models.logging import logger
from depictio.project_builder import reading
from depictio.project_builder.errors import BuilderRefused
from depictio.project_builder.validate import INVALID


def resolve_inline(
    template: dict[str, Any], root: DataRoot, *, project_name: str | None = None, CLI_config=None
) -> tuple:
    """``resolve_template_config`` over a copy of ``template`` (it is consumed)."""
    try:
        return resolve_template_config(
            copy.deepcopy(template),
            template_dir=None,
            data_root=root,
            project_name=project_name,
            CLI_config=CLI_config,
        )
    except ValueError as exc:
        raise BuilderRefused(422, f"Template resolution failed: {exc}", INVALID) from exc


def check_project(config: dict[str, Any]) -> None:
    """Validate a resolved config against the ``Project`` model, as creation will.

    Permissions are the server's to set at creation, so a stub stands in.
    """
    from depictio.models.models.projects import Project

    candidate = copy.deepcopy(config)
    candidate.pop("template_origin", None)
    candidate.setdefault("permissions", {"owners": [], "editors": [], "viewers": []})
    try:
        Project.model_validate(candidate)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first.get("loc", ()))
        raise BuilderRefused(422, f"{where}: {first.get('msg')}", INVALID) from exc


def declared_variables(resolved: dict[str, str], metadata) -> dict[str, str]:
    """The resolved variables an ad-hoc template declares (``DATA_ROOT``).

    Resolution also fills generic defaults (``GROUP_COL``, ``METADATA_ID_COL``)
    that only a catalogue template's dashboards read; reporting them would
    offer settings the builder's template has no use for.
    """
    names = {variable.name for variable in metadata.variables}
    return {name: value for name, value in resolved.items() if name in names}


# Files of a collection read for the ingestion check (a plan is asked for often).
PLAN_FILES_CHECKED = 20


def _collection_files(dc_config: dict[str, Any], root: DataRoot, runs: list[str]) -> list[str]:
    """The root-relative files a resolved collection reads."""
    scan = dc_config.get("scan") or {}
    mode = str(scan.get("mode") or "").lower()
    if mode in ("single", "url"):
        location = (scan.get("scan_parameters") or {}).get("filename") or ""
        relative = root.relative_of(location) if location else None
        return [relative] if relative and root.exists(relative) else []
    return sorted(scan_dc_hits(dc_config, root, runs) or [])


def ingest_checks(config: dict[str, Any], root: DataRoot) -> dict[str, dict[str, Any]]:
    """``{tag: ingest_ok / ingest_failed / ingest_errors}`` for each text table of ``config``.

    The files are read the way ingestion reads them (``reading``), so a
    collection ingestion would refuse is named before anything is created.
    """
    checks: dict[str, dict[str, Any]] = {}
    for workflow in config.get("workflows") or []:
        location = workflow.get("data_location") or {}
        runs: list[str] = []
        if location.get("structure") == "sequencing-runs" and location.get("runs_regex"):
            try:
                runs = root.runs(location["runs_regex"])
            except (re.error, OSError, ValueError):
                runs = []
        for entry in workflow.get("data_collections") or []:
            dc_config = entry.get("config") or {}
            if str(dc_config.get("type") or "").lower() not in ("table", "image"):
                continue
            properties = dc_config.get("dc_specific_properties") or {}
            if str(properties.get("format") or "").lower() not in ("csv", "tsv", "txt"):
                continue
            try:
                files = _collection_files(dc_config, root, runs)[:PLAN_FILES_CHECKED]
                checks[entry["data_collection_tag"]] = reading.check_files(root, files, properties)[
                    1
                ]
            except (OSError, ValueError, re.error) as exc:
                logger.debug(
                    f"builder plan: cannot check {entry.get('data_collection_tag')}: {exc}"
                )
    return checks


def plan_inline(
    template: dict[str, Any], root: DataRoot, *, project_name: str | None = None
) -> dict[str, Any]:
    """A dry-run ``FromRunReport`` (as a dict) for ``template`` under ``root``."""
    resolution = resolve_inline(template, root, project_name=project_name)
    config, metadata, _origin, _dashboards, _variables = resolution
    check_project(config)
    preview = preview_data_root(
        template_id=metadata.template_id, data_root=root, resolution=resolution
    )
    checks = ingest_checks(config, root)
    rows = [row.model_dump() for row in report_rows(preview.data_collections)]
    for row in rows:
        row.update(
            checks.get(
                row["data_collection_tag"],
                {"ingest_ok": None, "ingest_failed": 0, "ingest_errors": []},
            )
        )
    return {
        "project_id": None,
        "project_name": config.get("name") or "",
        "template_id": metadata.template_id,
        "detected_template": None,
        "data_root": root.location,
        "detected_runs": list(preview.detected_runs),
        "runs": None,
        "shared_samples": [],
        "samples_check_gaps": [],
        "resolved_variables": declared_variables(preview.resolved_variables, metadata),
        "data_collections": rows,
        "dashboards": [],
        "pruned_optional_dcs": list(preview.pruned_optional_dcs),
        "truncated": preview.truncated,
        "run_info": None,
        "input_files": [],
        "run_id": None,
        "storage_saved": False,
        "dry_run": True,
        "success": True,
    }
