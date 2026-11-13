"""Template authoring commands.

``depictio template export`` freezes an existing project + its dashboards into
a reusable template bundle (the inverse of ``depictio ingest --template``). The
server does the heavy lifting (sanitization, re-parameterization, tag-based
dashboard export, round-trip check); the CLI unpacks the returned archive into
a ``<template_id>/`` directory ready to drop into ``depictio/projects/``.

``depictio template compose`` writes one offline from what the catalog
recognises in a results directory: what ``depictio ingest`` composes by itself
when no bundled template fits a run.

``create`` makes that a named, versioned template for a pipeline that has none
(optionally with an AI pass over its slots); ``update`` brings a template along
with a newer run (new collections and their tiles, absent ones kept, version
bumped); ``decisions`` shows how a template was built and what to review.
"""

import io
import re
import zipfile
from pathlib import Path
from typing import Annotated, Optional

import httpx
import typer
from rich.console import Console

from depictio.cli.cli.utils.renamed import pick_renamed
from depictio.cli.cli.utils.server_target import ServerOption, resolve_server

app = typer.Typer()
console = Console()

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _members_within(archive: zipfile.ZipFile, target: Path) -> list[str]:
    """Names in ``archive`` once every one is confirmed to land inside ``target``.

    Raises ``ValueError`` naming the first member that would not: an absolute
    name, a ``..`` segment, or a resolved path that leaves the directory
    (zip-slip). Checked before any byte is written, so a hostile bundle
    leaves nothing behind.
    """
    root = target.resolve()
    names = archive.namelist()
    for name in names:
        parts = [p for p in re.split(r"[\\/]+", name) if p]
        if (
            not parts
            or name.startswith(("/", "\\"))
            or _DRIVE_PREFIX_RE.match(name)
            or ".." in parts
            or not (root / Path(*parts)).resolve().is_relative_to(root)
        ):
            raise ValueError(f"member '{name}' would be written outside {target}")
    return names


TEMPLATE_PANEL = "Template"
OUTPUT_PANEL = "Output"

# The options these commands took before --server and --data-dir. Still accepted, out of the help.
LegacyConfigOption = Annotated[str | None, typer.Option("--config", "-c", hidden=True)]
ApiUrlOption = Annotated[str | None, typer.Option("--api", hidden=True)]
LegacyDataRootOption = Annotated[str | None, typer.Option("--data-root", hidden=True)]


@app.command()
def export(
    project_id: Annotated[str, typer.Argument(help="Project ID to export")],
    template_id: Annotated[
        str,
        typer.Option(
            "--template-id",
            "-t",
            help="Template id, e.g. 'my-lab/rnaseq-qc/1'",
            rich_help_panel=TEMPLATE_PANEL,
        ),
    ],
    server: ServerOption = None,
    config_path: LegacyConfigOption = None,
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            help="Directory to unpack the bundle into",
            rich_help_panel=OUTPUT_PANEL,
        ),
    ] = Path("."),
    version: Annotated[
        str,
        typer.Option("--version", help="Template version", rich_help_panel=TEMPLATE_PANEL),
    ] = "1.0.0",
    description: Annotated[
        Optional[str],
        typer.Option("--description", help="Template description", rich_help_panel=TEMPLATE_PANEL),
    ] = None,
    data_dir: Annotated[
        Optional[str],
        typer.Option(
            "--data-dir",
            help="Local path prefix to re-parameterize as {DATA_ROOT} in the template",
            rich_help_panel=TEMPLATE_PANEL,
        ),
    ] = None,
    data_root: LegacyDataRootOption = None,
    api_url: ApiUrlOption = None,
) -> None:
    """Export a project + its dashboards as a template bundle.

    The inverse of `depictio ingest --template`: the bundle can be ingested on
    another dataset.

    Example:
        depictio template export 6824cb3b89d2b72169309737 \\
          --template-id my-lab/rnaseq-qc/1 --server admin_config.yaml -o depictio/projects
    """
    data_dir = pick_renamed(data_dir, data_root, "--data-dir", "--data-root")
    console.print("[cyan]Loading CLI configuration...[/cyan]")
    config_file = resolve_server(server, config_path, legacy_option="--config")
    try:
        from depictio.cli.cli.utils.common import generate_api_headers, load_depictio_config

        cli_config = load_depictio_config(yaml_config_path=config_file)
        headers = generate_api_headers(cli_config)
        if api_url is None:
            api_url = str(cli_config.api_base_url)
    except Exception as e:
        console.print(f"[red]Error loading CLI config: {e}[/red]")
        console.print("[yellow]Hint: pass --server local or a CLI configuration file[/yellow]")
        raise typer.Exit(1)

    url = f"{api_url}/depictio/api/v1/projects/{project_id}/export_template"
    payload = {
        "template_id": template_id,
        "version": version,
        "description": description,
        "data_root": data_dir,
    }
    console.print(f"[cyan]Exporting project {project_id} as template '{template_id}'...[/cyan]")

    try:
        with httpx.Client(timeout=60) as client:
            response = client.post(url, headers=headers, json=payload)
            response.raise_for_status()
    except httpx.HTTPStatusError as e:
        console.print(f"[red]Error: HTTP {e.response.status_code}[/red]")
        console.print(f"  {e.response.text}")
        raise typer.Exit(1)
    except httpx.RequestError as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)

    target = output_dir / template_id
    try:
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            # Validate every member before creating anything: a bundle that
            # tries to escape the target directory must leave no trace.
            names = _members_within(archive, target)
            target.mkdir(parents=True, exist_ok=True)
            archive.extractall(target)
    except zipfile.BadZipFile:
        console.print("[red]Error: the server response is not a valid zip bundle[/red]")
        raise typer.Exit(1)
    except ValueError as e:
        console.print(f"[red]Refusing to unpack the bundle: {e}[/red]")
        raise typer.Exit(1)
    console.print(f"[green]✓ Template bundle written to: {target}[/green]")
    for name in sorted(names):
        console.print(f"  - {name}")
    console.print(
        "[cyan]Drop the directory into depictio/projects/ (or a template search path) "
        "and it is auto-discovered.[/cyan]"
    )


@app.command("compose")
def compose(
    data_root: Annotated[Path, typer.Argument(help="Results directory to compose a dashboard for")],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Write the template here, to edit it and ingest with it: `depictio ingest "
            "<dir> --template <out>`. Default: where `depictio ingest` keeps composed templates",
        ),
    ] = None,
    include_unknown: Annotated[
        bool,
        typer.Option(
            "--include-unknown",
            help="Also include the tabular files the catalog does not recognise",
        ),
    ] = False,
    include: Annotated[
        list[str] | None,
        typer.Option(
            "--include",
            help="Include the unrecognised files matching this glob (relative to the "
            "directory); repeatable",
        ),
    ] = None,
    project_name: Annotated[
        str | None, typer.Option("--project", help="Name of the project to create")
    ] = None,
    verbose: Annotated[
        bool, typer.Option("--verbose", help="List everything left out, with the reason")
    ] = False,
):
    """Compose a template from the files the catalog recognises in a results directory.

    Offline: nothing is ingested. Prints what was recognised, the tabs and key
    metrics of the dashboard, what was left out and why, and the tabular files
    nothing recognised with what each could show. This is what `depictio ingest
    <dir>` does by itself when no bundled template fits the run.
    """
    from depictio.cli.cli.utils.compose import ComposedTemplate, compose_template, print_report
    from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement
    from depictio.models.models.run_info import read_run_info

    if not data_root.is_dir():
        rich_print_checked_statement(f"{data_root} is not a directory", "error")
        raise typer.Exit(code=1)
    info = read_run_info(data_root)
    result = compose_template(
        data_root,
        out_dir=output,
        include_unknown=include_unknown,
        include=include or (),
        project_name=project_name,
        pipeline_name=info.pipeline_name if info else None,
        pipeline_version=info.pipeline_version if info else None,
        engine=info.engine if info else None,
    )
    print_report(result, verbose=verbose)
    if not isinstance(result, ComposedTemplate):
        rich_print_checked_statement(
            f"Nothing in {data_root} is recognised by the catalog: no template written.",
            "warning",
        )
        raise typer.Exit(code=1)
    rich_print_checked_statement(f"Template written to {result.template_dir}", "success")
    rich_print_checked_statement(
        f"Ingest it: depictio ingest {data_root} --template {result.template_dir}",
        "info",
    )


# ---------------------------------------------------------------------------
# create / update / decisions
# ---------------------------------------------------------------------------

_TEMPLATE_ID_RE = re.compile(r"^[A-Za-z0-9][\w.\-]*(/[\w.\-]+)+$")
IncludeUnknownOption = Annotated[
    bool,
    typer.Option(
        "--include-unknown", help="Also include the tabular files the catalog does not recognise"
    ),
]
IncludeOption = Annotated[
    list[str] | None,
    typer.Option(
        "--include",
        help="Include the unrecognised files matching this glob (relative to the run "
        "directory); repeatable",
    ),
]
AiOption = Annotated[
    bool,
    typer.Option(
        "--ai",
        help="Have the server's AI fill the template's slots (captions, intros, key figures); "
        "the deterministic template is kept when it fails",
    ),
]


def _default_template_id(run_dir: Path, pipeline_name: str | None) -> str:
    from depictio.cli.cli.utils.compose import slug

    name = pipeline_name.rsplit("/", 1)[-1] if pipeline_name else run_dir.resolve().name
    return f"custom/{slug(name)}"


def _figure_designer(server: str | None):
    """The agent that proposes figures for a composed run: one call to the server.

    The config is read when the call is made, so a failure there (no config, server
    off) keeps the catalog's figures like any other failure of the call.
    """

    def designer(request: dict) -> dict | None:
        from depictio.cli.cli.utils.api_calls import api_design_figures
        from depictio.cli.cli.utils.common import load_depictio_config

        cli_config = load_depictio_config(yaml_config_path=resolve_server(server))
        return api_design_figures(cli_config, request)

    return designer


def _tab_planner(server: str | None):
    """The agent that plans a composed run's tabs by question: one call to the server."""

    def planner(request: dict) -> dict | None:
        from depictio.cli.cli.utils.api_calls import api_plan_tabs
        from depictio.cli.cli.utils.common import load_depictio_config

        cli_config = load_depictio_config(yaml_config_path=resolve_server(server))
        return api_plan_tabs(cli_config, request)

    return planner


def _compose_run_dir(
    run_dir: Path,
    out_dir: Path,
    include_unknown: bool = False,
    include: list[str] | None = None,
    designer=None,
    planner=None,
):
    """Compose ``run_dir`` into ``out_dir``: the written template, or None when nothing is recognised."""
    from depictio.cli.cli.utils.compose import ComposedTemplate, compose_template
    from depictio.models.models.run_info import read_run_info

    info = read_run_info(run_dir)
    result = compose_template(
        run_dir,
        out_dir=out_dir,
        include_unknown=include_unknown,
        include=include or (),
        pipeline_name=info.pipeline_name if info else None,
        pipeline_version=info.pipeline_version if info else None,
        engine=info.engine if info else None,
        designer=designer,
        planner=planner,
    )
    return (result if isinstance(result, ComposedTemplate) else None), result, info


def _run_ai(server: str | None, template_dir: Path, only: list[str] | None = None) -> None:
    """Let the server's AI fill the slots of ``template_dir``; a failure keeps the template."""
    import inspect

    from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement

    try:
        from depictio.cli.cli.utils.api_calls import api_author_template
        from depictio.cli.cli.utils.common import load_depictio_config

        cli_config = load_depictio_config(yaml_config_path=resolve_server(server))
        kwargs = {}
        if only is not None:
            if "only" in inspect.signature(api_author_template).parameters:
                kwargs["only"] = only
            else:
                rich_print_checked_statement(
                    "This server's AI helper fills the whole template, not only the new slots: "
                    "skipping the AI pass.",
                    "warning",
                )
                return
        api_author_template(cli_config, template_dir, **kwargs)
        rich_print_checked_statement("AI pass done: slots filled where it could.", "success")
    except (Exception, SystemExit) as e:
        rich_print_checked_statement(
            f"AI pass failed ({e}): the deterministic template is kept.", "warning"
        )


def _print_log(template_dir: Path) -> None:
    """The run's steps (with the report beside the template), else its decisions."""
    from depictio.cli.cli.utils.decisions_report import print_decisions, read_decisions
    from depictio.cli.cli.utils.trace_report import print_trace, read_trace

    trace = read_trace(template_dir)
    if trace is not None:
        print_trace(trace, console=console)
        return
    try:
        print_decisions(read_decisions(template_dir))
    except ValueError as e:
        console.print(f"[yellow]{e}[/yellow]")


@app.command("create")
def create(
    run_dir: Annotated[
        Path, typer.Argument(help="Results directory of a run to make a template from")
    ],
    output: Annotated[
        Path,
        typer.Option("--output", "-o", help="Directory to write the template into"),
    ],
    template_id: Annotated[
        str | None,
        typer.Option(
            "--id",
            help="Template id, e.g. 'my-lab/bacass'. Default: custom/<pipeline or folder name>",
        ),
    ] = None,
    ai: AiOption = False,
    server: ServerOption = None,
    include_unknown: IncludeUnknownOption = False,
    include: IncludeOption = None,
):
    """Create a template from a real run, for a pipeline that has none.

    Composes the run from what the catalog recognises (like `template compose`),
    names it (version 1.0.0), and writes `template.yaml`, `dashboards/`, the slots
    an AI may fill and the `decisions.yaml` that says how each choice was made.
    Edit it, then `depictio ingest <run> --template <dir>`. When the same pipeline
    produces a new run later, `depictio template update` brings the template along.

    Example:
        depictio template create results/ -o templates/bacass --id my-lab/bacass
    """
    from depictio.cli.cli.utils.compose import print_report
    from depictio.cli.cli.utils.decisions_report import read_decisions, write_decisions
    from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement
    from depictio.cli.cli.utils.template_update import (
        apply_ops,
        read_columns_sidecar,
        write_columns_sidecar,
    )

    if not run_dir.is_dir():
        rich_print_checked_statement(f"{run_dir} is not a directory", "error")
        raise typer.Exit(code=1)
    if template_id is not None and not _TEMPLATE_ID_RE.match(template_id):
        rich_print_checked_statement(
            f"'{template_id}' is not a template id: use 'owner/name', e.g. my-lab/bacass", "error"
        )
        raise typer.Exit(code=1)
    composed, result, info = _compose_run_dir(
        run_dir,
        output,
        include_unknown,
        include,
        designer=_figure_designer(server) if ai else None,
        planner=_tab_planner(server) if ai else None,
    )
    if composed is None:
        print_report(result)
        rich_print_checked_statement(
            f"Nothing in {run_dir} is recognised by the catalog: no template written.", "warning"
        )
        raise typer.Exit(code=1)
    print_report(composed)

    chosen = template_id or _default_template_id(run_dir, info.pipeline_name if info else None)
    apply_ops(
        composed.template_dir / "template.yaml",
        [
            ("set", ["template", "template_id"], chosen),
            ("set", ["template", "version"], "1.0.0"),
        ],
    )
    columns = {
        c.tag: dict(c.columns) for c in composed.composition.collections if c.columns
    } | read_columns_sidecar(composed.template_dir)
    if columns:
        write_columns_sidecar(composed.template_dir, columns)
    log = read_decisions(composed.template_dir)
    log.add(
        "template",
        chosen,
        "Which id and version does the new template take?",
        f"{chosen} 1.0.0",
        by="user" if template_id else "default",
        reason="Given with --id." if template_id else "Named after the pipeline or the folder.",
    )
    write_decisions(composed.template_dir, log)
    rich_print_checked_statement(
        f"Template '{chosen}' 1.0.0 written to {composed.template_dir}", "success"
    )
    if ai:
        _run_ai(server, composed.template_dir)
    _print_log(composed.template_dir)
    rich_print_checked_statement(
        f"Ingest it: depictio ingest {run_dir} --template {composed.template_dir}", "info"
    )


@app.command("update")
def update(
    template_dir: Annotated[Path, typer.Argument(help="Template directory to update")],
    run_dir: Annotated[Path, typer.Argument(help="Results directory of the newer run")],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Write the updated template here. Default: <template>-updated, next to it",
        ),
    ] = None,
    in_place: Annotated[
        bool, typer.Option("--in-place", help="Update the template directory itself")
    ] = False,
    ai: AiOption = False,
    server: ServerOption = None,
):
    """Update a template from a newer run: add what is new, keep what you edited.

    Composes the run and compares it with the template: data collections the run
    adds are added with their tiles (in the tab of their stage), collections the
    run lacks are kept and marked optional, changed columns and new unrecognised
    files are reported. Existing dashboards and your edits are left as they are.
    The version is bumped by the template semver rules (major when a collection or
    a column changed) and `UPDATE_REPORT.md` lists everything.

    Example:
        depictio template update templates/bacass results-2.6.1/ -o templates/bacass-2.6.1
    """
    import tempfile

    from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement
    from depictio.cli.cli.utils.template_update import apply_update, diff_template

    if not (template_dir / "template.yaml").is_file():
        rich_print_checked_statement(f"{template_dir} holds no template.yaml", "error")
        raise typer.Exit(code=1)
    if not run_dir.is_dir():
        rich_print_checked_statement(f"{run_dir} is not a directory", "error")
        raise typer.Exit(code=1)
    if in_place and output is not None:
        rich_print_checked_statement("--in-place and --output exclude each other", "error")
        raise typer.Exit(code=1)

    with tempfile.TemporaryDirectory(prefix="depictio-update-") as scratch:
        composed, _, _ = _compose_run_dir(run_dir, Path(scratch) / "composed")
        if composed is None:
            rich_print_checked_statement(
                f"Nothing in {run_dir} is recognised by the catalog: nothing to update from.",
                "warning",
            )
            raise typer.Exit(code=1)
        diff = diff_template(template_dir, composed)
        if diff.is_empty:
            rich_print_checked_statement(
                "The run matches the template: no collection, column or file differs.", "success"
            )
            raise typer.Exit(code=0)
        try:
            result = apply_update(template_dir, composed, diff, output, in_place=in_place)
        except FileExistsError as e:
            rich_print_checked_statement(f"{e}: give another --output", "error")
            raise typer.Exit(code=1)

    console.print(
        f"Added {len(diff.added)}, absent {len(diff.removed)}, columns changed "
        f"{len(diff.changed)}, new unrecognised {len(diff.new_unrecognised)}.",
        highlight=False,
    )
    for note in result.notes:
        rich_print_checked_statement(note, "warning")
    rich_print_checked_statement(
        f"Template {result.old_version} -> {result.new_version} written to {result.template_dir} "
        f"(report: {result.report})",
        "success",
    )
    if ai:
        if result.slot_ids:
            _run_ai(server, result.template_dir, only=result.slot_ids)
        else:
            rich_print_checked_statement("No new slot to fill: the AI pass is skipped.", "info")
    _print_log(result.template_dir)


@app.command("decisions")
def decisions(
    source: Annotated[Path, typer.Argument(help="A template directory, or its decisions.yaml")],
    review: Annotated[
        bool,
        typer.Option("--review", help="Only the decisions to review: uncertain or fallback"),
    ] = False,
):
    """Show how a template was built: its steps, then each decision, who took it and how sure.

    A rule settles most choices; the ones a model answered with low confidence,
    or that fell back to a default, are the ones to look at (`--review`).
    """
    from depictio.cli.cli.utils.decisions_report import print_decisions, read_decisions
    from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement
    from depictio.cli.cli.utils.trace_report import print_trace, read_trace

    if not source.exists():
        rich_print_checked_statement(f"{source} does not exist", "error")
        raise typer.Exit(code=1)
    trace = read_trace(source if source.is_dir() else source.parent)
    if trace is not None:
        print_trace(trace, console=console)
    try:
        log = read_decisions(source)
    except ValueError as e:
        rich_print_checked_statement(str(e), "error")
        raise typer.Exit(code=1)
    print_decisions(log, all_decisions=not review)
