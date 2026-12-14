"""
Dashboard CLI commands.

Provides simple commands for dashboard YAML management:
- validate: Validate a YAML file locally (and optionally against server schema)
- import: Import YAML to server (project from YAML or --project override)
- export: Export a dashboard from the server: YAML, Quarto, rendered report or offline HTML
- build-static: Build a backend-less static bundle from a spec + local Parquet
- combine-report: Turn a rendered report into the combined report + dashboard file
"""

import os
import re
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import quote

import httpx
import typer
from rich.console import Console

from depictio.cli.cli.utils.dashboard_export import (
    DEFAULT_POLL_INTERVAL_S,
    DEFAULT_TIMEOUT_S,
    NOTEBOOK_FORMATS,
    ExportError,
    ExportFormat,
    PdfStyle,
    ReportTheme,
    export_via_api,
)
from depictio.cli.cli.utils.server_target import (
    DEFAULT_CLI_CONFIG,
    DashboardServerOption,
    default_server,
    resolve_server,
)

if TYPE_CHECKING:
    from depictio.models.models.dashboards import DashboardDataLite

app = typer.Typer(help="Dashboard management commands")
console = Console()

# The option these commands took before --server. Still accepted, out of the help.
LegacyConfigOption = Annotated[str | None, typer.Option("--config", "-c", hidden=True)]
# Overrides the configuration's api_base_url when given.
ApiUrlOption = Annotated[str | None, typer.Option("--api", hidden=True)]

# Start of the error validate_schema_online returns when the server does not answer.
_UNREACHABLE = "Server unreachable"

# What --project takes: a MongoDB ObjectId, checked here so a typo is not a raw 422.
_PROJECT_ID = re.compile(r"[0-9a-fA-F]{24}")

# After a configuration that loaded but cannot authenticate a request.
_CONFIG_HINT = "[yellow]Hint: pass --server local or a CLI configuration file[/yellow]"

# Mapping from delta table column types to the canonical COLUMN_TYPES used in constants.py
_DELTA_TO_COLUMN_TYPE: dict[str, str] = {
    "string": "object",
    "utf8": "object",
    "object": "object",
    "int64": "int64",
    "int32": "int64",
    "float32": "float64",
    "float64": "float64",
    "bool": "bool",
    "boolean": "bool",
    "date": "datetime",
    "datetime": "datetime",
    "time": "timedelta",
    "timedelta": "timedelta",
    "category": "category",
}


def _resolve_dc_id_from_project(project_data: dict, workflow_tag: str, dc_tag: str) -> str | None:
    """Find DC ID from a project document given workflow_tag and dc_tag."""
    wf_name = workflow_tag.split("/", 1)[1] if "/" in workflow_tag else workflow_tag
    for wf in project_data.get("workflows", []):
        engine = wf.get("engine", {}).get("name", "")
        full_tag = f"{engine}/{wf.get('name', '')}" if engine else wf.get("name", "")
        if wf.get("name") != wf_name and full_tag != workflow_tag:
            continue
        for dc in wf.get("data_collections", []):
            if dc.get("data_collection_tag") == dc_tag:
                # API serialises ObjectId as "id" (not "_id")
                dc_id = dc.get("id") or dc.get("_id")
                return str(dc_id) if dc_id else None
    return None


def validate_schema_online(
    lite: "DashboardDataLite",
    api_url: str,
    headers: dict[str, str],
    project_id: str | None = None,
) -> list[dict[str, str]]:
    """Online validation: resolve DC schema and check column names / aggregation / interactive types.

    The project is ``project_id`` when given (import's --project, which the import
    itself uses too), else the YAML's project_tag. Without either there is nothing
    to check against: callers say so before calling.

    For each component with workflow_tag + data_collection_tag + column_name:
    - Checks column_name exists in the server delta table schema.
    - When column_type is not provided, infers it from the server schema and
      validates aggregation × inferred_type (cards) or
      interactive_component_type × inferred_type (interactives).

    Returns a list of error dicts (empty = all pass).
    """
    from depictio.models.components.constants import (
        AGGREGATION_COMPATIBILITY,
        INTERACTIVE_COMPATIBILITY,
    )
    from depictio.models.components.lite import CardLiteComponent, InteractiveLiteComponent

    errors: list[dict[str, str]] = []

    if not project_id and not lite.project_tag:
        return errors

    # Fetch project document
    project_label = project_id or lite.project_tag
    if project_id:
        project_url = f"{api_url}/depictio/api/v1/projects/get/from_id"
        params = {"project_id": project_id}
    else:
        # Quoted: a '#' or '?' in the name would otherwise end the path.
        project_url = (
            f"{api_url}/depictio/api/v1/projects/get/from_name/"
            f"{quote(str(lite.project_tag), safe='')}"
        )
        params = None
    try:
        resp = httpx.get(project_url, params=params, headers=headers, timeout=15)
        if resp.status_code != 200:
            return [
                {
                    "component_id": "-",
                    "field": "-",
                    "message": f"Cannot resolve project '{project_label}': HTTP {resp.status_code}",
                }
            ]
        project_data = resp.json()
    except httpx.RequestError as exc:
        return [{"component_id": "-", "field": "-", "message": f"{_UNREACHABLE}: {exc}"}]

    # Cache: (workflow_tag, dc_tag) → {column_name: delta_type} or None (unresolvable)
    schema_cache: dict[tuple[str, str], dict[str, str] | None] = {}

    for comp in lite.components:
        if isinstance(comp, dict):
            continue  # Pydantic already caught these

        comp_tag = getattr(comp, "tag", None) or comp.__class__.__name__
        wf_tag = getattr(comp, "workflow_tag", "") or ""
        dc_tag = getattr(comp, "data_collection_tag", "") or ""

        if not wf_tag or not dc_tag:
            continue

        cache_key = (wf_tag, dc_tag)

        if cache_key not in schema_cache:
            dc_id = _resolve_dc_id_from_project(project_data, wf_tag, dc_tag)
            if dc_id is None:
                errors.append(
                    {
                        "component_id": comp_tag,
                        "field": "wf/dc_tag",
                        "message": f"workflow='{wf_tag}' dc='{dc_tag}' not found in project '{project_label}'",
                    }
                )
                schema_cache[cache_key] = None
                continue

            try:
                spec_resp = httpx.get(
                    f"{api_url}/depictio/api/v1/deltatables/specs/{dc_id}",
                    headers=headers,
                    timeout=15,
                )
                if spec_resp.status_code != 200:
                    schema_cache[cache_key] = None
                    continue
                schema_cache[cache_key] = {
                    col["name"]: col["type"] for col in spec_resp.json() if "name" in col
                }
            except httpx.RequestError:
                schema_cache[cache_key] = None
                continue

        schema = schema_cache[cache_key]
        if not schema:
            continue

        column_name: str | None = getattr(comp, "column_name", None)
        if not column_name:
            continue

        if column_name not in schema:
            errors.append(
                {
                    "component_id": comp_tag,
                    "field": "column_name",
                    "message": (
                        f"Column '{column_name}' not found in '{wf_tag}/{dc_tag}'. "
                        f"Available: {', '.join(sorted(schema.keys()))}"
                    ),
                }
            )
            continue

        # Only infer type when user did not supply column_type
        user_column_type: str | None = getattr(comp, "column_type", None)
        if user_column_type:
            continue  # Already validated offline by Pydantic

        inferred_type = _DELTA_TO_COLUMN_TYPE.get(schema[column_name])
        if not inferred_type:
            continue

        if isinstance(comp, CardLiteComponent):
            valid_aggs = AGGREGATION_COMPATIBILITY.get(inferred_type, [])
            if valid_aggs and comp.aggregation not in valid_aggs:
                errors.append(
                    {
                        "component_id": comp_tag,
                        "field": "aggregation",
                        "message": (
                            f"aggregation='{comp.aggregation}' is not valid for column '{column_name}' "
                            f"(server type: '{inferred_type}'). Valid: {', '.join(valid_aggs)}"
                        ),
                    }
                )
        elif isinstance(comp, InteractiveLiteComponent):
            valid_types = INTERACTIVE_COMPATIBILITY.get(inferred_type, [])
            if not valid_types:
                errors.append(
                    {
                        "component_id": comp_tag,
                        "field": "interactive_type",
                        "message": (
                            f"No interactive component supports column '{column_name}' "
                            f"(server type: '{inferred_type}')"
                        ),
                    }
                )
            elif comp.interactive_component_type not in valid_types:
                errors.append(
                    {
                        "component_id": comp_tag,
                        "field": "interactive_type",
                        "message": (
                            f"'{comp.interactive_component_type}' not valid "
                            f"for column '{column_name}' (type: '{inferred_type}'). "
                            f"Valid: {', '.join(valid_types)}"
                        ),
                    }
                )

    return errors


def _format_validation_error(error: Any) -> dict[str, str]:
    """Format a single validation error for display."""
    if isinstance(error, dict):
        if error.get("type") == "component_error":
            # Structured error from validate_components_domain (one per component)
            return {
                "component_id": error.get("tag") or "-",
                "field": error.get("loc") or "-",
                "message": error.get("msg") or str(error),
            }
        loc = error.get("loc", ())
        msg = error.get("msg", str(error))
        field = ".".join(str(x) for x in loc) if loc else "-"
        return {"component_id": "-", "field": field, "message": msg}
    # Fallback for unexpected types
    return {"component_id": "-", "field": "-", "message": str(error)}


def _make_error_result(message: str) -> dict[str, Any]:
    """Create a validation result for a single error."""
    return {
        "valid": False,
        "errors": [{"component_id": "-", "field": "-", "message": message}],
        "warnings": [],
    }


def _connect(config_path: str, api_url: str | None) -> tuple[str, dict[str, str]]:
    """The API URL and auth headers of the server ``config_path`` names; ``api_url`` wins.

    With ``api_url`` the configuration only lends its token, so the line naming the
    server the command talks to names ``api_url``, not the configuration's URL.
    """
    from depictio.cli.cli.utils.common import (
        cli_config_file,
        display_path,
        generate_api_headers,
        load_depictio_config,
    )
    from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement

    cli_config = load_depictio_config(yaml_config_path=config_path, quiet=bool(api_url))
    if api_url:
        # On stderr: a note about a hidden option, like the notes on renamed ones.
        rich_print_checked_statement(
            f"Server: {api_url} (from --api, instead of {cli_config.api_base_url} in "
            f"{display_path(cli_config_file(config_path))})",
            "info",
            stderr=True,
        )
    return api_url or str(cli_config.api_base_url), generate_api_headers(cli_config)


def _say_local_server_hint(config_path: str) -> None:
    """After a connection error: for a stopped local server, how to start it."""
    from depictio.cli.cli.utils.common import local_server_hint

    hint = local_server_hint(config_path)
    if hint:
        console.print(f"[yellow]Hint: {hint}[/yellow]")


def validate_yaml_with_pydantic(yaml_file: Path) -> dict[str, Any]:
    """Validate a YAML file using DashboardDataLite Pydantic model.

    Domain constraints (visu_type, column_type, aggregation×column_type,
    interactive_type×column_type, mode/code_content, selection fields) are
    enforced by model validators — they run automatically here.

    Args:
        yaml_file: Path to YAML file

    Returns:
        Dict with 'valid', 'errors', 'warnings' keys
    """
    from depictio.models.models.dashboards import DashboardDataLite

    try:
        content = yaml_file.read_text(encoding="utf-8")
        is_valid, errors = DashboardDataLite.validate_yaml(content)
        formatted_errors = [_format_validation_error(e) for e in errors]
        return {"valid": is_valid, "errors": formatted_errors, "warnings": []}
    except FileNotFoundError:
        return _make_error_result(f"File not found: {yaml_file}")
    except Exception as e:
        return _make_error_result(str(e))


def validate_yaml_string_with_pydantic(yaml_content: str) -> dict[str, Any]:
    """Validate a YAML string using DashboardDataLite Pydantic model."""
    from depictio.models.models.dashboards import DashboardDataLite

    try:
        is_valid, errors = DashboardDataLite.validate_yaml(yaml_content)
        formatted_errors = [_format_validation_error(e) for e in errors]
        return {"valid": is_valid, "errors": formatted_errors, "warnings": []}
    except Exception as e:
        return _make_error_result(str(e))


@app.command()
def validate(
    yaml_file: Annotated[Path, typer.Argument(help="Path to YAML dashboard file")],
    server: DashboardServerOption = None,
    config_path: LegacyConfigOption = None,
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose",
            "-v",
            help="No effect, kept for the scripts that pass it. For detailed logs, put -v "
            "before the command: depictio -v dashboard validate ...",
        ),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline",
            help="Skip server schema validation (column names, inferred types, aggregation compatibility)",
        ),
    ] = False,
    api_url: ApiUrlOption = None,
) -> None:
    """Validate a dashboard YAML file.

    Runs two levels of validation:

    1. Schema + domain (always): required fields, enum values, cross-field rules
       (visu_type, mode/code_content, aggregation×column_type, etc.)

    2. Server schema (when a server is configured): resolves each component's
       workflow_tag + data_collection_tag against the server delta table schema, checks
       that column_name exists, and validates aggregation/interactive_component_type
       against the inferred column type. Without --server it uses the default server
       ($DEPICTIO_CLI_CONFIG_PATH, else ~/.depictio/CLI.yaml, else the local server),
       is skipped when that has no configuration, and what it reports is shown as
       warnings only. Use --offline to skip it.

    Example:
        depictio dashboard validate dashboard.yaml --server local
        depictio dashboard validate dashboard.yaml --server admin_config.yaml --offline
        depictio dashboard validate dashboard.yaml  # offline unless a default server is set up
    """

    from depictio.cli.cli.utils.common import (
        CLIConfigError,
        display_path,
        read_depictio_config,
    )
    from depictio.models.models.dashboards import DashboardDataLite

    # Only a server the user named must answer: the default one is checked when
    # present, and nothing it reports fails an offline-valid file.
    explicit = bool(server or config_path)
    config_file = resolve_server(server, config_path, legacy_option="--config")

    if not yaml_file.exists():
        console.print(f"[red]Error: File not found: {yaml_file}[/red]")
        raise typer.Exit(1)

    console.print(f"Validating: {yaml_file}")

    # --- Pass 1: offline schema + domain ---
    console.print("  [dim]Pass 1: schema + domain constraints[/dim]")
    result = validate_yaml_with_pydantic(yaml_file)

    all_errors: list[dict[str, str]] = list(result["errors"])

    if not result["valid"]:
        console.print("[red]✗ Schema/domain validation failed[/red]")
        _print_error_table(all_errors)
        raise typer.Exit(1)

    console.print("  [green]✓ Schema + domain OK[/green]")

    # --- Pass 2: server schema validation ---
    # Without --server, the file the default resolves to when read: see default_server.
    default = None if explicit else default_server()
    if offline:
        console.print("  [dim]Pass 2: skipped (--offline)[/dim]")
    elif default and not os.path.isfile(default.path):
        missing = (
            f"no {DEFAULT_CLI_CONFIG}, and no local server from `depictio local up`"
            if default.local_fallback
            else f"and no configuration at {display_path(default.path)}"
        )
        console.print(f"  [dim]Pass 2: skipped (no --server, {missing})[/dim]")
    else:
        console.print("  [dim]Pass 2: server schema validation[/dim]")
        try:
            if not explicit:
                # Read silently first: a default configuration that cannot be used
                # skips this pass instead of failing the command.
                read_depictio_config(config_file)
            server_url, headers = _connect(config_file, api_url)

            yaml_content = yaml_file.read_text(encoding="utf-8")
            lite = DashboardDataLite.from_yaml(yaml_content)
            online_errors = (
                validate_schema_online(lite, server_url, headers) if lite.project_tag else None
            )

            if online_errors is None:
                console.print(
                    "  [yellow]⚠ Server schema check skipped: the YAML has no project_tag "
                    "to look its data collections up in[/yellow]"
                )
            elif not online_errors:
                console.print("  [green]✓ Server schema OK[/green]")
            elif _is_unreachable(online_errors):
                if explicit:
                    all_errors.extend(online_errors)
                    console.print(f"  [red]✗ Server schema: {server_url} is unreachable[/red]")
                else:
                    console.print(
                        f"  [yellow]⚠ Server schema check skipped: {server_url} is "
                        "unreachable[/yellow]"
                    )
                _say_local_server_hint(config_file)
            elif explicit:
                all_errors.extend(online_errors)
                console.print(f"  [red]✗ Server schema: {len(online_errors)} error(s)[/red]")
            else:
                # Nobody named this server: a project it lacks or a token it refuses
                # says nothing about the file, so what it reports does not fail it.
                console.print(
                    f"  [yellow]⚠ Server schema: {len(online_errors)} warning(s) from the "
                    f"default server {server_url}, not counted as errors: name it with "
                    "--server to make them count[/yellow]"
                )
                _print_error_table(online_errors, title="Server schema warnings")
        except typer.Exit:
            # The configuration --server named cannot be used: load_depictio_config said so.
            raise
        except CLIConfigError as e:
            console.print(f"  [yellow]⚠ Server schema check skipped: {e}[/yellow]")
        except Exception as e:
            if explicit:
                # A server the user named must answer, whatever stopped it.
                console.print(f"  [red]✗ Server schema check failed: {e}[/red]")
                raise typer.Exit(1) from e
            console.print(f"  [yellow]⚠ Server schema check skipped: {e}[/yellow]")

    if all_errors:
        console.print(f"\n[red]✗ Validation failed ({len(all_errors)} error(s))[/red]")
        _print_error_table(all_errors)
        raise typer.Exit(1)

    console.print("\n[green]✓ Validation passed[/green]")
    raise typer.Exit(0)


def _is_unreachable(errors: list[dict[str, str]]) -> bool:
    """Whether validate_schema_online stopped because the server did not answer."""
    return len(errors) == 1 and errors[0]["message"].startswith(_UNREACHABLE)


def _print_error_table(errors: list[dict[str, str]], title: str = "Validation Errors") -> None:
    """Print validation errors as a Rich table."""
    from rich.table import Table

    table = Table(title=title)
    table.add_column("Component", style="cyan")
    table.add_column("Field", style="magenta")
    table.add_column("Message", style="red")
    for error in errors:
        table.add_row(
            error.get("component_id") or "-",
            error.get("field") or "-",
            error.get("message") or "-",
        )
    console.print(table)


@app.command("import")
def import_yaml(
    yaml_file: Annotated[Path, typer.Argument(help="Path to YAML dashboard file")],
    server: DashboardServerOption = None,
    config_path: LegacyConfigOption = None,
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Project ID (overrides project_tag in YAML)"),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="Overwrite existing dashboard with same title in project"),
    ] = False,
    api_url: ApiUrlOption = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Validate only, don't import")] = False,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline",
            help="Skip online checks (column name validation against server DC schema)",
        ),
    ] = False,
) -> None:
    """Import a dashboard YAML file to the server.

    The project is determined in this order:
    1. --project option (if provided)
    2. project_tag field in the YAML file

    Imports into the server --server names, else the one $DEPICTIO_CLI_CONFIG_PATH
    or ~/.depictio/CLI.yaml describes, else the local server (none needed for
    --dry-run validation).

    Example:
        # Validate without a server
        depictio dashboard import dashboard.yaml --dry-run

        # Import into the server `depictio local up` runs
        depictio dashboard import dashboard.yaml --server local

        # Overwrite existing dashboard with same title
        depictio dashboard import dashboard.yaml --server admin_config.yaml --overwrite

        # Override with explicit project ID
        depictio dashboard import dashboard.yaml --server admin_config.yaml --project 646b0f3c1e4a2d7f8e5b8c9a

        # Skip online column validation
        depictio dashboard import dashboard.yaml --server admin_config.yaml --offline
    """
    from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement
    from depictio.models.models.dashboards import DashboardDataLite

    config_file = resolve_server(server, config_path, legacy_option="--config")

    if project is not None and not _PROJECT_ID.fullmatch(project):
        rich_print_checked_statement(
            f"--project takes a project ID, 24 hexadecimal characters: '{project}' is not one. "
            "To name the project, set project_tag in the YAML instead.",
            "error",
        )
        raise typer.Exit(1)

    if not yaml_file.exists():
        console.print(f"[red]Error: File not found: {yaml_file}[/red]")
        raise typer.Exit(1)

    # Step 1: Validate locally (schema + domain)
    console.print(f"[cyan]Validating:[/cyan] {yaml_file}")
    console.print("  [dim]Checks: schema + domain constraints[/dim]")
    if offline:
        console.print("  [dim]Mode: offline (column name check skipped)[/dim]")

    result = validate_yaml_with_pydantic(yaml_file)

    if not result["valid"]:
        console.print("[red]✗ Validation failed[/red]")
        for error in result["errors"]:
            console.print(f"  [red]- {error['message']}[/red]")
        raise typer.Exit(1)

    console.print("[green]✓ Validation passed[/green]")

    # Load YAML content
    yaml_content = yaml_file.read_text(encoding="utf-8")
    lite = DashboardDataLite.from_yaml(yaml_content)

    console.print(f"  Title: {lite.title}")
    console.print(f"  Components: {len(lite.components)}")

    # Show project source
    if project:
        console.print(f"  Project: {project} (from --project)")
    elif lite.project_tag:
        console.print(f"  Project: {lite.project_tag} (from YAML project_tag)")
    else:
        console.print(
            "[yellow]  Warning: No project specified. "
            "Use --project or add project_tag to YAML.[/yellow]"
        )

    if dry_run:
        console.print("\n[yellow]Dry run mode - skipping import[/yellow]")
        raise typer.Exit(0)

    # Step 2: Load CLI config for authentication. It names its server itself.
    console.print()
    try:
        api_url, headers = _connect(config_file, api_url)
    except typer.Exit:
        # A configuration it cannot use: load_depictio_config said which, and why.
        console.print("[yellow]Hint: Use --dry-run for local validation without a server[/yellow]")
        raise
    except Exception as e:
        console.print(f"[red]Error loading CLI config: {e}[/red]")
        console.print(_CONFIG_HINT)
        raise typer.Exit(1)

    # Step 2b: Server schema validation (default, skip with --offline)
    if offline:
        pass
    elif not (project or lite.project_tag):
        console.print(
            "\n[yellow]⚠ Server schema check skipped: no --project, and no project_tag "
            "in the YAML to look its data collections up in[/yellow]"
        )
    else:
        console.print("\n[cyan]Validating column names against server schema...[/cyan]")
        # The project the import goes to: --project when given, as for the import itself.
        online_errors = validate_schema_online(lite, api_url, headers, project_id=project)
        if online_errors:
            console.print(
                f"[red]✗ Server schema validation failed ({len(online_errors)} error(s))[/red]"
            )
            _print_error_table(online_errors)
            if _is_unreachable(online_errors):
                _say_local_server_hint(config_file)
            raise typer.Exit(1)
        console.print("[green]✓ Server schema OK[/green]")

    # Step 3: Import to API
    project_display = project or lite.project_tag or "server lookup"
    action = "Updating" if overwrite else "Importing"
    console.print(f"\n[cyan]{action} dashboard (project: {project_display})...[/cyan]")

    url = f"{api_url}/depictio/api/v1/dashboards/import/yaml"

    try:
        # Build query params (small values only)
        params: dict[str, str | bool] = {}
        if project:
            params["project_id"] = project
        if overwrite:
            params["overwrite"] = True

        with httpx.Client(timeout=60) as client:
            response = client.post(
                url,
                params=params,
                content=yaml_content,
                headers={**headers, "Content-Type": "text/plain"},
            )

            if response.status_code != 200:
                console.print(f"[red]✗ Import failed: HTTP {response.status_code}[/red]")
                try:
                    error_detail = response.json().get("detail", response.text)
                except Exception:
                    error_detail = response.text
                console.print(f"  {error_detail}")
                raise typer.Exit(1)

            data = response.json()
            action_done = "updated" if data.get("updated") else "imported"
            console.print(f"[green]✓ Dashboard {action_done} successfully![/green]")
            console.print(f"  Dashboard ID: {data.get('dashboard_id')}")
            console.print(f"  Title: {data.get('title')}")
            console.print(f"  Project ID: {data.get('project_id')}")
            dash_url = data.get("dash_url") or api_url.replace("/depictio/api/v1", "")
            console.print(
                f"\n[cyan]View at:[/cyan] {dash_url}/dashboard/{data.get('dashboard_id')}"
            )

    except httpx.ConnectError:
        console.print(f"[red]Error: Cannot connect to API at {api_url}[/red]")
        from depictio.cli.cli.utils.common import local_server_hint

        hint = local_server_hint(config_file) or "Make sure the Depictio API server is running"
        console.print(f"[yellow]Hint: {hint}[/yellow]")
        raise typer.Exit(1)
    except httpx.RequestError as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)


@app.command("build-static")
def build_static(
    spec: Annotated[
        Path, typer.Option("--spec", help="Dashboard spec (DashboardDataLite YAML or JSON)")
    ],
    data: Annotated[
        Path,
        typer.Option(
            "--data",
            help=(
                "Data directory: {data}/{workflow_tag}/{data_collection_tag}.parquet, "
                "or an explicit tag→path map in {data}/data.yaml"
            ),
        ),
    ],
    out: Annotated[
        Path, typer.Option("--out", "-o", help="Output HTML path (single-file bundle)")
    ] = Path("dashboard-static.html"),
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Preflight only: print the per-component live/frozen/omitted table, write nothing",
        ),
    ] = False,
    mode: Annotated[
        str, typer.Option("--mode", help="Bundle delivery mode (phase 1: single-file only)")
    ] = "single-file",
    open_browser: Annotated[
        bool, typer.Option("--open", help="Open the built bundle in a browser tab")
    ] = False,
    python_runtime: Annotated[
        str,
        typer.Option(
            "--python-runtime",
            help=(
                "Embed the optional Python runtime (Pyodide): 'off' (default), 'auto' when a "
                "tile it can make live exists (a code figure the transpiler refused, a group "
                "comparison, a PCA/PCoA/t-SNE embedding), or 'on'. Adds ~50 MB; the files "
                "are fetched once and verified against a pin."
            ),
        ),
    ] = "off",
) -> None:
    """Build a backend-less static dashboard bundle (serverless producer B).

    Reads a DashboardDataLite spec plus local Parquet files and emits one
    self-contained HTML file — no running Depictio instance, no Mongo, no S3.
    Components the producer cannot serve live are frozen at the default filter
    state or omitted with a reason; use --check to see the tier table first.

    Example:
        depictio dashboard build-static --spec dashboard.yaml --data ./parquet/ --out bundle.html
        depictio dashboard build-static --spec dashboard.yaml --data ./parquet/ --check
    """
    from depictio.models.models.serverless import BundleMode
    from depictio.serverless.preflight import classify_spec, print_links_summary, print_tier_table
    from depictio.serverless.producer_b import (
        ProducerBError,
        build_link_configs,
        build_manifest,
        load_spec,
        render_bundle_html,
    )

    try:
        bundle_mode = BundleMode(mode)
    except ValueError:
        console.print(f"[red]Error: unknown mode {mode!r} (phase 1 supports 'single-file')[/red]")
        raise typer.Exit(1)

    try:
        lite = load_spec(spec)
    except (ProducerBError, ValueError) as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)

    console.print(f"[cyan]Spec:[/cyan] {spec}  ({lite.title!r}, {len(lite.components)} components)")

    if check:
        print_tier_table(classify_spec(lite), console)
        print_links_summary(build_link_configs(lite)[1], console)
        console.print("[dim]Preflight only (--check): nothing written.[/dim]")
        raise typer.Exit(0)

    try:
        result = build_manifest(lite, data, mode=bundle_mode, python_runtime=python_runtime)
        html = render_bundle_html(result.manifest)
    except ProducerBError as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)

    print_tier_table(result.tier_rows, console)
    print_links_summary(result.link_rows, console)

    manifest = result.manifest
    for dc_id, ref in manifest.data_refs.items():
        console.print(
            f"  [dim]dc {dc_id}[/dim]: {ref.rows} rows × {len(ref.columns)} cols, "
            f"{ref.size_bytes / 1024:.1f} KiB parquet"
        )

    from depictio.cli.cli.commands.catalog import _emit_html

    size_mb = len(html.encode("utf-8")) / 1_048_576
    out.parent.mkdir(parents=True, exist_ok=True)
    _emit_html(
        html,
        out,
        f"✓ Static bundle written: {out} ({size_mb:.2f} MB)",
        no_open=not open_browser,
    )


@app.command("export-static")
def export_static_cmd(
    dashboard_id: Annotated[str, typer.Argument(help="Dashboard ID (Mongo ObjectId) to export")],
    out: Annotated[
        Path, typer.Option("--out", "-o", help="Output HTML path (single-file bundle)")
    ] = Path("dashboard-static.html"),
    mode: Annotated[
        str, typer.Option("--mode", help="Bundle delivery mode (phase 2: single-file only)")
    ] = "single-file",
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help=(
                "Preflight only: print the per-component live/frozen/omitted table, write "
                "nothing. Reads the data collections and runs the binder, so the tiers are "
                "the real ones — a few seconds, not instant."
            ),
        ),
    ] = False,
    single_tab: Annotated[
        bool,
        typer.Option(
            "--single-tab",
            help=(
                "Export only this tab. Default: the whole tab family it belongs to, "
                "entered on this tab."
            ),
        ),
    ] = False,
    open_browser: Annotated[
        bool, typer.Option("--open", help="Open the built bundle in a browser tab")
    ] = False,
    user_email: Annotated[
        str | None,
        typer.Option(
            "--user",
            help=(
                "Email of the acting user (permission checks: viewer for --check, "
                "owner for the build). Defaults to the instance's admin account."
            ),
        ),
    ] = None,
    python_runtime: Annotated[
        str,
        typer.Option(
            "--python-runtime",
            help=(
                "Embed the optional Python runtime (Pyodide): 'off' (default), 'auto' when a "
                "tile it can make live exists — a code figure the transpiler refused, a group "
                "comparison, a PCA/PCoA/t-SNE embedding — or 'on'. Adds ~50 MB; "
                "--check prints the exact figure."
            ),
        ),
    ] = "off",
) -> None:
    """Export a static bundle from a RUNNING instance (serverless producer A).

    `depictio dashboard export <id> --format static` builds the same file through
    the server's API instead, with the CLI token and no access to its services.

    Runs fully local against the instance's backing services — MongoDB and
    S3/MinIO must be reachable from this process (configure via the standard
    DEPICTIO_MONGODB_* / DEPICTIO_MINIO_* environment variables, exactly as the
    API reads them). There is intentionally no HTTP path: the export calls the
    server render pipeline in-process (the API-endpoint flavour is producer C,
    RFC §3.3). Run it on the instance host, inside the backend container, or
    anywhere with port-forwards to Mongo + S3.

    Components the static runtime can serve live (cards, filters, text) ship
    their data; everything else is frozen at the default filter state or
    omitted with a reason — use --check to see the tier table first.

    The bundle carries the dashboard's whole TAB FAMILY (one copy of each data
    collection, however many tabs read it), entered on the tab you named. Pass
    --single-tab for just that tab.

    Example:
        depictio dashboard export-static 6824cb3b89d2b72169309737 --check
        depictio dashboard export-static 6824cb3b89d2b72169309737 --out bundle.html
        depictio dashboard export-static 6824cb3b89d2b72169309737 --single-tab
    """
    from depictio.models.models.serverless import BundleMode

    try:
        bundle_mode = BundleMode(mode)
    except ValueError:
        console.print(f"[red]Error: unknown mode {mode!r} (phase 2 supports 'single-file')[/red]")
        raise typer.Exit(1)

    # Importing producer A pulls in the API's Mongo/S3 modules; DEPICTIO_CONTEXT
    # is already "CLI" (set by the depictio entrypoint), which skips the
    # server-only Settings secret validation.
    from depictio.serverless.preflight import print_links_summary, print_tier_table
    from depictio.serverless.producer_a import ProducerAError, export_static
    from depictio.serverless.producer_b import ProducerBError

    try:
        result = export_static(
            dashboard_id,
            out_path=None if check else out,
            mode=bundle_mode,
            check=check,
            user=user_email,
            single_tab=single_tab,
            python_runtime=python_runtime,
        )
    except (ProducerAError, ProducerBError) as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)
    except Exception as e:  # Mongo/S3 unreachable, auth, ...
        console.print(f"[red]Error: {e}[/red]")
        console.print(
            "[yellow]Hint: export-static needs the instance's MongoDB and S3 reachable "
            "from this process (DEPICTIO_MONGODB_* / DEPICTIO_MINIO_* env vars).[/yellow]"
        )
        raise typer.Exit(1)

    # A family export gets the per-tab breakdown; a single-tab one keeps the
    # flat table it always had.
    print_tier_table(result.tier_rows, console, tabs=result.tabs if len(result.tabs) > 1 else None)
    print_links_summary(result.link_rows, console)
    py = result.python or {}
    if py.get("candidates"):
        state = "embedded" if py.get("embedded") else "not embedded"
        console.print(
            f"Python runtime (Pyodide {py.get('version')}): {state} — "
            f"{len(py['candidates'])} tile(s) it makes live, "
            f"+{(py.get('bytes') or py.get('bytes_if_embedded') or 0) / 1e6:.1f} MB "
            f"(--python-runtime {python_runtime})"
        )

    if check:
        console.print("[dim]Preflight only (--check): nothing written.[/dim]")
        raise typer.Exit(0)

    manifest = result.manifest
    assert manifest is not None
    for dc_id, ref in manifest.data_refs.items():
        console.print(
            f"  [dim]dc {dc_id}[/dim]: {ref.rows} rows × {len(ref.columns)} cols, "
            f"{ref.size_bytes / 1024:.1f} KiB parquet"
        )

    size_mb = out.stat().st_size / 1_048_576
    console.print(f"[green]✓ Static bundle written: {out} ({size_mb:.2f} MB)[/green]")
    if open_browser:
        import webbrowser

        webbrowser.open(out.resolve().as_uri())


class DefaultView(str, Enum):
    report = "report"
    dashboard = "dashboard"


@app.command("combine-report")
def combine_report_cmd(
    report: Annotated[
        Path,
        typer.Argument(
            help=(
                "A rendered report that embeds the dashboard's runtime (the server's "
                "'Report only' download, or `quarto render` of an export made by an owner)"
            ),
            exists=True,
            dir_okay=False,
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out", "-o", help="Output HTML path (default: <report>-report-dashboard.html)"
        ),
    ] = None,
    default_view: Annotated[
        DefaultView,
        typer.Option("--default-view", help="The view the file opens on"),
    ] = DefaultView.report,
    open_browser: Annotated[
        bool, typer.Option("--open", help="Open the combined file in a browser tab")
    ] = False,
) -> None:
    """Turn a rendered report into the combined report + dashboard file.

    Offline, from the file alone: a report that embeds the dashboard's runtime
    already holds the whole interactive dashboard (one runtime serves both);
    this turns its "Report | Dashboard" switch on — one filter state across
    both views. The server's default export produces the same file directly.

    Example:
        depictio dashboard combine-report penguins.html --out penguins-all.html
    """
    from depictio.serverless import combined

    html = report.read_text(encoding="utf-8")
    try:
        html = combined.set_output(html, "combined", default_view.value)
    except ValueError:
        console.print(
            "[red]Error: this report does not embed the dashboard's runtime. Render it with "
            "the runtime embedded (the server's report, or an export made by an owner).[/red]"
        )
        raise typer.Exit(1)
    target = out or report.with_name(combined.combined_filename(report.stem))
    target.write_text(html, encoding="utf-8")
    size_mb = target.stat().st_size / 1_048_576
    console.print(f"[green]✓ Report + dashboard written: {target} ({size_mb:.2f} MB)[/green]")
    if open_browser:
        import webbrowser

        webbrowser.open(target.resolve().as_uri())


def _export_through_api(
    export_format: ExportFormat,
    dashboard_id: str,
    server: str | None,
    config_path: str | None,
    api_url: str | None,
    **options: Any,
) -> None:
    """`export` for every format but yaml: the server's export API, then the file."""
    config_file = resolve_server(server, config_path, legacy_option="--config")
    try:
        api_url, headers = _connect(config_file, api_url)
    except typer.Exit:
        raise
    except Exception as e:
        console.print(f"[red]Error loading CLI config: {e}[/red]")
        console.print(_CONFIG_HINT)
        raise typer.Exit(1)

    try:
        target = export_via_api(
            export_format, dashboard_id, api_url, headers, console=console, **options
        )
    except ExportError as e:
        console.print(f"[red]Error: {e.message}[/red]")
        if e.connect_failed:
            _say_local_server_hint(config_file)
        raise typer.Exit(e.exit_code)
    size_mb = target.stat().st_size / 1_048_576
    console.print(f"[green]✓ Dashboard exported to: {target} ({size_mb:.2f} MB)[/green]")


@app.command()
def export(
    dashboard_id: Annotated[str, typer.Argument(help="Dashboard ID to export")],
    server: DashboardServerOption = None,
    config_path: LegacyConfigOption = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help=(
                "Output file, or a directory to put it in. Default: dashboard.yaml for yaml, "
                "else the name the server gives (from the dashboard's title) in the current "
                "directory."
            ),
        ),
    ] = None,
    export_format: Annotated[
        ExportFormat,
        typer.Option(
            "--format",
            "-f",
            help=(
                "yaml: the dashboard definition, for version control and re-import. "
                "qmd: a Quarto document. html / pdf: the rendered report. combined: the "
                "report and the interactive dashboard in one HTML file. static: the "
                "offline dashboard HTML."
            ),
        ),
    ] = ExportFormat.yaml,
    theme: Annotated[
        ReportTheme | None,
        typer.Option(
            "--theme",
            help="Look of the report (qmd, html, pdf, combined): paper (default) or classic.",
            show_default=False,
        ),
    ] = None,
    pdf_style: Annotated[
        PdfStyle | None,
        typer.Option(
            "--pdf-style",
            help="Colours of the PDF (--format pdf): color (default) or mono (for printing).",
            show_default=False,
        ),
    ] = None,
    timeout: Annotated[
        float,
        typer.Option(
            "--timeout",
            min=1,
            help="Seconds to wait for a rendered export (html, pdf, combined, static).",
        ),
    ] = DEFAULT_TIMEOUT_S,
    poll_interval: Annotated[
        float,
        typer.Option(
            "--poll-interval",
            min=0.1,
            help="Seconds between two checks of a rendered export's progress.",
        ),
    ] = DEFAULT_POLL_INTERVAL_S,
    api_url: ApiUrlOption = None,
) -> None:
    """Export a dashboard from the server: YAML, Quarto, a rendered report, or offline HTML.

    The default, --format yaml, saves the dashboard configuration as a minimal YAML
    file for version control and re-import. The other formats go through the server's
    export API, as the web UI does, with the CLI token: the CLI starts the export,
    follows its progress and downloads the file.

    The reports need the server's export switched on (DEPICTIO_NOTEBOOK_EXPORT_ENABLED,
    and DEPICTIO_NOTEBOOK_EXPORT_RENDER_ENABLED for html, pdf and combined). Static
    export (DEPICTIO_STATIC_EXPORT_ENABLED) is limited to the owners of the project,
    as in the UI. To build a static bundle on the server's own host without the API,
    see `depictio dashboard export-static`.

    Example:
        depictio dashboard export 6824cb3b89d2b72169309737 --server local
        depictio dashboard export 6824cb3b89d2b72169309737 --server admin_config.yaml -o my-dashboard.yaml
        depictio dashboard export 6824cb3b89d2b72169309737 --format qmd
        depictio dashboard export 6824cb3b89d2b72169309737 --format pdf --pdf-style mono -o reports/
        depictio dashboard export 6824cb3b89d2b72169309737 --format combined --timeout 1800
        depictio dashboard export 6824cb3b89d2b72169309737 --format static -o offline.html
    """
    if export_format not in NOTEBOOK_FORMATS and theme is not None:
        raise typer.BadParameter(
            f"has no effect with --format {export_format.value}", param_hint="--theme"
        )
    if export_format is not ExportFormat.pdf and pdf_style is not None:
        raise typer.BadParameter("only applies to --format pdf", param_hint="--pdf-style")
    if export_format is not ExportFormat.yaml:
        _export_through_api(
            export_format,
            dashboard_id,
            server,
            config_path,
            api_url,
            output=output,
            theme=theme,
            pdf_style=pdf_style,
            timeout=timeout,
            interval=poll_interval,
        )
        return
    output = output or Path("dashboard.yaml")

    config_file = resolve_server(server, config_path, legacy_option="--config")

    # Load CLI config for authentication. It names its server itself.
    try:
        api_url, headers = _connect(config_file, api_url)
    except typer.Exit:
        # No configuration file: load_depictio_config named the one it looked for.
        raise
    except Exception as e:
        console.print(f"[red]Error loading CLI config: {e}[/red]")
        console.print(_CONFIG_HINT)
        raise typer.Exit(1)

    # Quoted like any value in a path: a '/' or '?' in it would reach another route.
    url = f"{api_url}/depictio/api/v1/dashboards/{quote(dashboard_id, safe='')}/yaml"
    console.print(f"[cyan]Exporting dashboard {dashboard_id}...[/cyan]")

    try:
        with httpx.Client(timeout=30) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
    except httpx.HTTPStatusError as e:
        console.print(f"[red]Error: HTTP {e.response.status_code}[/red]")
        console.print(f"  {e.response.text}")
        raise typer.Exit(1)
    except httpx.RequestError as e:
        console.print(f"[red]Error: {e}[/red]")
        if isinstance(e, httpx.ConnectError):
            _say_local_server_hint(config_file)
        raise typer.Exit(1)

    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(response.text, encoding="utf-8")
    except OSError as e:
        # A directory, a read-only location: the export is lost either way, so say
        # where it could not go rather than end on a traceback.
        from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement

        rich_print_checked_statement(f"Cannot write the dashboard to {output}: {e}", "error")
        raise typer.Exit(1) from e
    console.print(f"[green]✓ Dashboard exported to: {output}[/green]")
