"""CLI for the bio-catalog: the tool→recipe→component linking table.

Discovery (`list`/`info`), recognition (`match`), recipe-output lookup
(`columns`), JSON-Schema export (`schema`), and a full CI-friendly `validate`
that grounds every `renders_as` role against the recipe's real output columns.
"""

from __future__ import annotations

import contextlib
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer()


@contextlib.contextmanager
def _stdout_off_the_wire() -> Iterator[None]:
    """Keep incidental library output off stdout while building a `--json` payload.

    depictio's logger writes to stdout, so a single DEBUG line in front of the
    payload makes the output unparseable. `genKinds.ts` only checks that stdout
    starts with `{`, so a polluted stream is not an error there — it silently
    falls back to the stale committed snapshot. Redirect during collection; the
    payload itself is written after the block.
    """
    with contextlib.redirect_stdout(sys.stderr):
        yield


# Maintainer / CI commands (catalog authoring, index maintenance, schema export).
# Mounted under the hidden top-level `dev` group — kept out of the user-facing
# `catalog` help, but still callable as `depictio dev catalog <cmd>`.
dev_app = typer.Typer()


def _short(text: str, limit: int) -> str:
    """The first sentence of ``text``, cut to ``limit`` characters."""
    text = " ".join(text.split())
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return first if len(first) <= limit else first[: limit - 1].rstrip() + "…"


@app.command("list")
def catalog_list() -> None:
    """List every tool with its output and render counts."""
    from rich import box
    from rich.table import Table

    from depictio.cli.cli.utils.rich_utils import console
    from depictio.models.components.advanced_viz.catalog import load_catalog_entries

    entries = load_catalog_entries()
    if not entries:
        console.print("[yellow]No catalog entries found.[/yellow]")
        return
    # "Tool" is the id you pass to `catalog info <Tool>` (the display name adds
    # nothing: id and name are near-identical, so it is dropped).
    table = Table(
        title=f"Catalog tools ({len(entries)})",
        box=box.SIMPLE_HEAD,
        header_style="bold magenta",
        title_justify="left",
    )
    table.add_column("Tool", style="cyan", no_wrap=True)
    table.add_column("Outputs", justify="right", no_wrap=True, min_width=7)
    table.add_column("Renders", justify="right", no_wrap=True)
    table.add_column("Description", overflow="ellipsis", no_wrap=True)
    # What the description may take: the width left by the other three columns.
    room = max(30, console.width - max(len(e.id) for e in entries) - 26)
    for entry in entries:
        renders = sum(len(o.renders_as) for o in entry.outputs)
        table.add_row(
            entry.id, str(len(entry.outputs)), str(renders), _short(entry.description, room) or "—"
        )
    console.print(table)
    example = entries[0].id
    console.print(
        f"[dim]One tool, with its files, columns and renders:[/dim] "
        f"[cyan]depictio catalog info <Tool>[/cyan]  [dim](e.g. depictio catalog info {example})[/dim]"
    )


GITHUB_BLOB = "https://github.com/depictio/depictio/blob"

CATALOG_SITE_URL = "https://depictio.github.io/depictio-catalog/"
CATALOG_SITE_ENV = "DEPICTIO_CATALOG_SITE_URL"


def catalog_site_url(*, tool_id: str | None = None, output_id: str | None = None) -> str:
    """The published catalog site, deep-linked to a tool or an output when given.

    A release build points at its own copy (``v1.24.6/``), a development build at
    the site root, which forwards to the latest published release. The site reads
    ``#output=<id>`` and ``#tool=<id>`` on load. ``DEPICTIO_CATALOG_SITE_URL``
    replaces the base, as given (no version added). Nothing is fetched here: the
    URL is only built.
    """
    import os
    from urllib.parse import quote

    from depictio.version import get_version

    base = os.environ.get(CATALOG_SITE_ENV, "").strip()
    if not base:
        release = get_version()
        slot = f"v{release}/" if re.fullmatch(r"\d+\.\d+\.\d+", release) else ""
        base = CATALOG_SITE_URL + slot
    if not base.endswith("/"):
        base += "/"
    if output_id:
        return f"{base}#output={quote(output_id, safe='')}"
    if tool_id:
        return f"{base}#tool={quote(tool_id, safe='')}"
    return base


def _open_published_catalog(url: str, no_open: bool, what: str) -> None:
    """Fallback when the prebuilt bundle is not in this install (a PyPI wheel does
    not ship it): send the reader to the published catalog. The URL is always
    printed, as a browser launched from JupyterHub or a remote VS Code may open
    nothing."""
    import webbrowser

    if no_open:
        typer.echo(f"The {what} bundle is not in this install: the published catalog is at {url}")
    else:
        typer.echo(
            f"The {what} bundle is not in this install: opening the published catalog, {url}"
        )
    if not no_open:
        webbrowser.open(url)


def recipe_source_url(
    recipe: str, search_dir: Path | None = None, version: str | None = None
) -> str | None:
    """The recipe's source on GitHub, at the installed release's tag (``main``
    for a development build), or None when the recipe does not resolve.

    The path is the file's place in the package, which is its place in the
    repository: a PyPI install and a clone give the same link.
    """
    import depictio.recipes
    from depictio.recipes import resolve_recipe_path
    from depictio.version import get_version

    try:
        path = resolve_recipe_path(recipe, search_dir=search_dir).resolve()
    except Exception:  # noqa: BLE001 - a recipe that does not resolve has no link
        return None
    if not path.is_file():
        return None
    # The package folder, found from a module inside it: in a clone run from
    # its root, ``depictio`` itself can resolve to the repository root (it
    # holds an ``__init__.py``), which would double the folder in the link.
    package = Path(depictio.recipes.__file__).resolve().parent.parent
    try:
        relative = f"depictio/{path.relative_to(package).as_posix()}"
    except ValueError:
        return None
    release = version or get_version()
    ref = f"v{release}" if re.fullmatch(r"\d+\.\d+\.\d+", release) else "main"
    return f"{GITHUB_BLOB}/{ref}/{relative}"


_ROLE_LIST_MAX = 3


def _join_cols(cols: list[str]) -> str:
    """``a+b+c``, with the tail folded once a list runs past a few columns."""
    shown = cols[:_ROLE_LIST_MAX]
    more = f"+{len(cols) - _ROLE_LIST_MAX}" if len(cols) > _ROLE_LIST_MAX else ""
    return "+".join(shown) + more


def describe_render(render, columns: dict[str, str] | None = None) -> tuple[str, str, str, str]:
    """A render as ``(component, kind, title, binding)``, each a short plain string.

    The kind is the advanced_viz kind or what the figure draws (see `figure_shape`;
    ``columns`` are the output's ``name -> dtype``); the binding says which columns
    it reads and how: ``x=sample color=lineage`` for a plot, ``count by lineage,
    color=qc_status`` for a counted bar, ``nunique(lineage) +count`` for a card.
    """
    from depictio.models.components.advanced_viz.catalog import figure_shape

    c = str(render.component)
    kind = str(render.kind or render.visu_type or ("code" if render.code else ""))
    title = render.title or render.id or ""
    binding: list[str] = []
    if c == "advanced_viz":
        for role, value in render.roles.items():
            binding.append(f"{role}={_join_cols(value) if isinstance(value, list) else value}")
    elif c == "figure":
        kind, shape = figure_shape(render, columns)
        binding = [shape]
    elif c == "card":
        hero = f"{render.aggregation}({render.column})"
        extras = "".join(f" +{a}" for a in render.aggregations)
        layout = ""
        if render.secondary_layout:
            layout = f" · {render.secondary_layout}"
            if render.breakdown_col:
                layout += f" by {render.breakdown_col}"
        binding = [f"{hero}{extras}{layout}"]
    elif c == "table":
        binding = (
            [f"{len(render.columns)} columns: {_join_cols(render.columns)}"]
            if (render.columns)
            else ["all columns"]
        )
    elif c == "interactive":
        binding = [f"{render.interactive_type} on {render.column_name}"]
    elif c == "multiqc" and render.section:
        binding = [f"section={render.section}"]
    return c, kind, title, " ".join(binding)


def _find_words(find) -> list[str]:
    """The find rule as lines a reader can follow, not a dict."""
    if find.filename and find.path_glob:
        lines = [f"files named {find.filename}, under {find.path_glob}"]
    elif find.filename:
        lines = [f"files named {find.filename}"]
    else:
        lines = [f"path matching {find.path_glob}"]
    lines += [f"or under {g}" for g in find.path_globs()[1:]]
    return lines


def _close_matches(ref: str, entries) -> list[tuple[str, str]]:
    """``(kind, id)`` of the tools and outputs nearest to ``ref``, tools first on a tie."""
    import difflib

    names: dict[str, str] = {}
    for entry in entries:
        names.setdefault(entry.id, "tool")
        for out in entry.outputs:
            names.setdefault(out.id, "output")
    close = difflib.get_close_matches(ref, list(names), n=5, cutoff=0.5)
    close += [n for n in names if ref.lower() in n.lower() and n not in close][:5]
    return [(names[n], n) for n in close[:6]]


def resolve_ref(ref: str, entries=None):
    """A tool or an output by the one name a reader types: ``(entry, output | None)``.

    Order: an output id, a tool id, then the output's short form (its id without
    the ``<tool>_`` prefix, or ``<tool>/<short>``). A short form shared by several
    tools, or a name that is none of these, prints the candidates (tools and
    outputs both) and exits 1.
    """
    from depictio.cli.cli.utils.rich_utils import console
    from depictio.models.components.advanced_viz.catalog import load_catalog_entries

    if entries is None:
        with _stdout_off_the_wire():
            entries = load_catalog_entries()
    for entry in entries:
        for out in entry.outputs:
            if out.id == ref:
                return entry, out
    for entry in entries:
        if entry.id == ref:
            return entry, None
    tool_part, _, short = ref.partition("/")
    shorts = [
        (entry, out)
        for entry in entries
        for out in entry.outputs
        if (not short and out.id.removeprefix(f"{entry.id}_") == ref)
        or (short and entry.id == tool_part and out.id.removeprefix(f"{entry.id}_") == short)
    ]
    if len(shorts) == 1:
        return shorts[0]
    from rich.markup import escape as e

    if shorts:
        console.print(f"[red]'{e(ref)}' is ambiguous.[/red] It matches:")
        for entry, out in shorts:
            console.print(f"  output {e(out.id)}")
    else:
        console.print(f"[red]No tool or output '{e(ref)}'.[/red]")
        close = _close_matches(ref, entries)
        if close:
            console.print("Close matches:")
            for kind, name in close:
                console.print(f"  {kind} {e(name)}")
        console.print("Try [bold]depictio catalog list[/bold].")
    raise typer.Exit(code=1)


def _find_output(entry, ref: str):
    """An output by its full id, or by the short one without the tool's prefix."""
    for out in entry.outputs:
        if ref in (out.id, out.id.removeprefix(f"{entry.id}_")):
            return out
    return None


def _entry_json(entry, outputs) -> dict:
    """The entry as plain JSON for scripts: every field, plus the links this CLI builds."""
    from depictio.models.components.advanced_viz.catalog import display_kind, output_columns

    data = entry.model_dump(mode="json", exclude_none=True)
    data["catalog_url"] = catalog_site_url(tool_id=entry.id)
    by_id = {o.id: o for o in outputs}
    data["outputs"] = [o for o in data["outputs"] if o["id"] in by_id]
    for item in data["outputs"]:
        out = by_id[item["id"]]
        item["catalog_url"] = catalog_site_url(output_id=out.id)
        columns, _ = output_columns(out)
        for raw, render in zip(item.get("renders_as", []), out.renders_as, strict=True):
            raw["display_kind"] = display_kind(render, columns)
        if out.recipe:
            item["recipe_source_url"] = recipe_source_url(out.recipe, search_dir=out._source_dir)
    return data


def _print_header(entry, console) -> None:
    from rich.markup import escape as e

    version = f"  [dim]v{entry.version}[/dim]"
    console.print(
        f"[bold magenta]{e(entry.name)}[/bold magenta] ([cyan]{e(entry.id)}[/cyan]){version}"
    )
    if entry.description:
        console.print(e(" ".join(entry.description.split())))
    links = [
        ("homepage", entry.homepage),
        ("bio.tools", entry.biotools_url),
        ("nf-core module", entry.nf_core_url),
    ]
    links = [(label, url) for label, url in links if url]
    if links:
        if console.is_terminal:
            # Clickable labels where the terminal can follow them.
            console.print(" · ".join(f"[link={url}]{label}[/link]" for label, url in links))
        else:
            # Piped or captured: the labels would lose their targets, so give the URLs.
            for label, url in links:
                console.print(f"[dim]{label}:[/dim] {e(url)}", soft_wrap=True)
    console.print(f"[dim]catalog:[/dim] {catalog_site_url(tool_id=entry.id)}", soft_wrap=True)


def _print_output(out, console) -> None:
    from rich.markup import escape as e
    from rich.padding import Padding
    from rich.table import Table

    from depictio.models.components.advanced_viz.catalog import output_columns

    headline = _short(out.description or out.name or "", 110)
    sep = f" — {e(headline)}" if headline else ""
    console.print(f"\n[bold]{e(out.id)}[/bold]{sep}")

    info = Table.grid(padding=(0, 2))
    info.add_column(style="dim", no_wrap=True)
    info.add_column(overflow="fold")

    words = _find_words(out.find)
    info.add_row("Files", e(words[0]) + "".join(f"\n{e(w)}" for w in words[1:]))

    recipe_url = None
    if out.recipe:
        recipe_url = recipe_source_url(out.recipe, search_dir=out._source_dir)
        built = f"recipe [cyan]{e(out.recipe)}[/cyan]"
    else:
        built = "read as is (no recipe)"
    info.add_row("Built by", built)

    columns, origin = output_columns(out)
    if columns:
        cols = "  ".join(f"{e(n)}[dim]:{e(t)}[/dim]" for n, t in columns.items())
        info.add_row(
            f"Columns ({len(columns)})", cols + (f"\n[dim]{origin}[/dim]" if origin else "")
        )

    console.print(info)

    renders = Table(box=None, show_header=False, padding=(0, 1), pad_edge=False)
    renders.add_column(style="cyan", no_wrap=True)
    renders.add_column(style="green", no_wrap=True)
    renders.add_column(overflow="fold")
    renders.add_column(style="dim", overflow="fold")
    for render in out.renders_as:
        comp, kind, title, binding = describe_render(render, columns)
        renders.add_row(comp, kind or "·", f'"{e(title)}"' if title else "·", e(binding))
    console.print(f"[dim]Renders ({len(out.renders_as)})[/dim]")
    console.print(Padding(renders, (0, 0, 0, 2)))

    if recipe_url:
        console.print(f"[dim]Source[/dim]   {e(recipe_url)}", soft_wrap=True)
    console.print(f"[dim]Preview[/dim]  depictio catalog preview {e(out.id)}")
    console.print(f"         {catalog_site_url(output_id=out.id)}", soft_wrap=True)


def _print_brief(entry, outputs, console) -> None:
    from rich import box
    from rich.markup import escape as e
    from rich.table import Table

    # The mode is left out when it only repeats the output's own name (every MultiQC
    # section does): a column that says nothing new costs the files their room.
    def redundant(out) -> bool:
        return not out.mode or out.mode == out.id.removeprefix(f"{entry.id}_")

    show_mode = not all(redundant(o) for o in outputs)
    table = Table(
        box=box.SIMPLE_HEAD, header_style="bold magenta", pad_edge=False, collapse_padding=True
    )
    table.add_column("Output", style="cyan", no_wrap=True)
    if show_mode:
        table.add_column("Mode", style="yellow", overflow="ellipsis", no_wrap=True, max_width=14)
    table.add_column("Files", overflow="fold")
    table.add_column("Renders", justify="right")
    for out in outputs:
        files = out.find.filename or out.find.path_glob or ""
        if out.find.filename and out.find.path_glob:
            files = f"{out.find.filename} in {out.find.path_glob}"
        row = [e(out.id)]
        if show_mode:
            row.append("·" if redundant(out) else e(out.mode))
        table.add_row(*row, e(files), str(len(out.renders_as)))
    console.print(table)


@app.command("info")
def catalog_info(
    tool_id: Annotated[
        str,
        typer.Argument(
            metavar="TOOL_OR_OUTPUT",
            help="A tool id (pangolin) or an output id (pangolin_report): "
            "an output shows its tool and that output only",
        ),
    ],
    output: Annotated[
        str | None,
        typer.Option(
            "--output", "-o", help="Show only this output (full id, or without the tool prefix)"
        ),
    ] = None,
    brief: Annotated[
        bool, typer.Option("--brief", help="One line per output: id, mode, files, renders")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="The entry as JSON, for scripts")] = False,
) -> None:
    """Show a tool and its outputs: the files it reads, its columns and what each one renders.

    Takes a tool id or an output id, the same names `catalog preview` takes.
    """
    import json

    from depictio.cli.cli.utils.rich_utils import console

    entry, picked = resolve_ref(tool_id)
    if picked is not None:
        if output and _find_output(entry, output) is not picked:
            console.print(
                f"[red]'{tool_id}' is an output; --output '{output}' names another.[/red]"
            )
            raise typer.Exit(code=1)
        output = picked.id
    outputs = list(entry.outputs)
    if output:
        chosen = _find_output(entry, output)
        if chosen is None:
            ids = ", ".join(o.id for o in entry.outputs)
            console.print(f"[red]No output '{output}' in {entry.id}.[/red] Outputs: {ids}")
            raise typer.Exit(code=1)
        outputs = [chosen]
    if as_json:
        with _stdout_off_the_wire():
            data = _entry_json(entry, outputs)
        typer.echo(json.dumps(data, indent=2, ensure_ascii=False))
        return
    _print_header(entry, console)
    if brief:
        console.print()
        _print_brief(entry, outputs, console)
        console.print(f"[dim]Detail:[/dim] depictio catalog info {entry.id} --output <id>")
        return
    for out in outputs:
        _print_output(out, console)


def _bundle_missing() -> bool:
    from depictio.catalog.payload import TEMPLATE_PATH

    return not TEMPLATE_PATH.exists()


def _require_bundle(remote_url: str) -> None:
    """Stop now when the prebuilt bundle the page goes into is missing, rather than
    after building every output for it: some 20 seconds for the gallery."""
    from rich.markup import escape

    from depictio.catalog.payload import TEMPLATE_PATH
    from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement

    if not TEMPLATE_PATH.exists():
        rich_print_checked_statement(
            f"The catalog-preview bundle is not built: {escape(str(TEMPLATE_PATH))} is "
            "missing. Build it with `cd depictio/viewer && pnpm run build:catalog-preview`. "
            f"The published catalog is at {escape(remote_url)}.",
            "error",
        )
        raise typer.Exit(code=1)


def _quiet_multiqc() -> contextlib.AbstractContextManager[None]:
    """MultiQC's warnings off too while the outputs build, unless -v asked for logs:
    its fixtures log one per colour it cannot convert, some 200 for the gallery."""
    import logging

    from depictio.cli.cli_logging import multiqc_logging

    return multiqc_logging(quiet_level=logging.ERROR)


def _emit_html(html: str, out_path: Path, message: str, no_open: bool) -> None:
    """Write a self-contained HTML file, report it, and open it in a browser tab."""
    import webbrowser

    out_path.write_text(html)
    typer.echo(message)
    if not no_open:
        webbrowser.open(out_path.resolve().as_uri())


def _serve_html(html: str, label: str, no_open: bool, port: int) -> None:
    """Serve the page from an ephemeral localhost server, open it, and tear down
    on Ctrl-C. Nothing is written to disk — use `--out` to export a file instead."""
    import http.server
    import socketserver
    import webbrowser

    body = html.encode("utf-8")

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 — http.server API
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None:  # silence per-request logging
            return

    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("127.0.0.1", port), _Handler) as httpd:
        url = f"http://127.0.0.1:{httpd.server_address[1]}/"
        typer.echo(f"  {label}\n  Serving at {url} — Ctrl-C to stop (use --out to export a file).")
        if not no_open:
            webbrowser.open(url)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            typer.echo("\n  stopped.")


@app.command("preview")
def catalog_preview(
    output_id: Annotated[
        str,
        typer.Argument(
            metavar="TOOL_OR_OUTPUT",
            help="An output id (qiime2_alpha_diversity) or a tool id (qiime2: all its outputs)",
        ),
    ],
    theme: Annotated[str, typer.Option("--theme", "-t", help="Theme: light or dark")] = "light",
    out: Annotated[
        str | None,
        typer.Option(
            "--out", "-o", help="Export the self-contained HTML here instead of serving it"
        ),
    ] = None,
    port: Annotated[
        int, typer.Option("--port", help="Port for the ephemeral server (0 = auto)")
    ] = 0,
    no_open: Annotated[bool, typer.Option("--no-open", help="Do not open a browser tab")] = False,
) -> None:
    """Preview an output's components in the browser, on its bundled fixture.

    Takes an output id, or a tool id to preview all of that tool's outputs on one
    page (the gallery, filtered to the tool; a tool with one output opens it).

    Served on an ephemeral localhost server (Ctrl-C to stop); --out FILE exports a
    portable, self-contained HTML instead.

    Renders every renders_as target through the depictio React viewer's real
    ComponentRenderer (figure/card/table today). The data is computed Dash-free from
    the output's bundled fixture. Needs the prebuilt bundle
    (cd depictio/viewer && pnpm run build:catalog-preview); without it (a PyPI
    install), opens the output in the published catalog instead.
    """
    from depictio.catalog.payload import CatalogPayloadError, render_gallery_html, render_html

    entry, output = resolve_ref(output_id)
    if output is None and len(entry.outputs) == 1:
        output = entry.outputs[0]
    whole_tool = output is None

    if _bundle_missing():
        remote = (
            catalog_site_url(tool_id=entry.id)
            if whole_tool
            else catalog_site_url(output_id=output.id)
        )
        if out:
            _require_bundle(remote)
        _open_published_catalog(remote, no_open, "preview")
        return

    label = f"catalog preview: {entry.id} ({len(entry.outputs)} outputs)" if whole_tool else None
    try:
        with _quiet_multiqc():
            html = (
                render_gallery_html([entry], theme)
                if whole_tool
                else render_html(output, theme, tool=entry)
            )
    except CatalogPayloadError as exc:
        typer.echo(f"  could not preview {output_id!r}: {exc}")
        raise typer.Exit(code=1)

    label = label or f"catalog preview: {output.id}"
    if out:
        _emit_html(html, Path(out), f"  Wrote preview to {out}", no_open)
    else:
        _serve_html(html, label, no_open, port)


@app.command("gallery")
def catalog_gallery(
    theme: Annotated[str, typer.Option("--theme", "-t", help="Theme: light or dark")] = "light",
    out: Annotated[
        str | None,
        typer.Option(
            "--out", "-o", help="Export the self-contained HTML here instead of serving it"
        ),
    ] = None,
    port: Annotated[
        int, typer.Option("--port", help="Port for the ephemeral server (0 = auto)")
    ] = 0,
    no_open: Annotated[bool, typer.Option("--no-open", help="Do not open a browser tab")] = False,
) -> None:
    """Browse the whole catalog on one page in the browser.

    Every tool's outputs, grouped, with component-type badges, fixture chips,
    search/filter and copyable renders_as, served on an ephemeral localhost server
    (Ctrl-C to stop).

    Clicking an output opens its full live preview (same renderer as
    catalog preview). Pass --out FILE to export a portable, self-contained HTML
    instead.

    Served or exported, the page needs the prebuilt bundle
    (cd depictio/viewer && pnpm run build:catalog-preview); without it (a PyPI
    install), opens the published catalog instead (--out then fails).
    """
    from depictio.catalog.payload import CatalogPayloadError, render_gallery_html
    from depictio.models.components.advanced_viz.catalog import load_catalog_entries

    if _bundle_missing():
        remote = catalog_site_url()
        if out:
            _require_bundle(remote)
        _open_published_catalog(remote, no_open, "gallery")
        return
    entries = load_catalog_entries()
    if not entries:
        typer.echo("No catalog entries found.")
        raise typer.Exit(code=1)

    try:
        with _quiet_multiqc():
            html = render_gallery_html(entries, theme)
    except CatalogPayloadError as exc:
        typer.echo(f"  could not build catalog gallery: {exc}")
        raise typer.Exit(code=1)

    n_out = sum(len(e.outputs) for e in entries)
    label = f"catalog gallery ({len(entries)} tools, {n_out} outputs)"
    if out:
        _emit_html(html, Path(out), f"  Wrote {label} to {out}", no_open)
    else:
        _serve_html(html, label, no_open, port)


@app.command("export-site")
def catalog_export_site(
    out_dir: Annotated[
        Path, typer.Option("--out-dir", "-o", help="Directory to write the site into")
    ],
    version: Annotated[
        str | None,
        typer.Option(
            "--version", help="Version recorded in the site's index (default: this depictio's)"
        ),
    ] = None,
    strict: Annotated[
        bool,
        typer.Option("--strict", help="Fail when an output's previews cannot be built (for CI)"),
    ] = False,
) -> None:
    """Export the catalog as a static site: the gallery, one output at a time.

    Writes the prebuilt site bundle plus data/index.json (every tool, output and
    render, without their data) and data/outputs/<output_id>.json (each output's
    fixture and render data, fetched when it is opened). Same content as
    `catalog gallery`, which puts all of it in one page; serve the directory
    from any static host. The theme comes from the URL (?theme=dark).

    Needs the prebuilt site bundle
    (cd depictio/viewer && pnpm run build:catalog-site).
    """
    import shutil

    from rich.markup import escape

    from depictio.catalog.payload import (
        SITE_BUNDLE_DIR,
        CatalogPayloadError,
        export_site_data,
        inline_logos,
    )
    from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement
    from depictio.models.components.advanced_viz.catalog import load_catalog_entries
    from depictio.version import get_version

    if not (SITE_BUNDLE_DIR / "index.html").exists():
        rich_print_checked_statement(
            f"The catalog site bundle is not built: {escape(str(SITE_BUNDLE_DIR))} has no "
            "index.html. Build it with `cd depictio/viewer && pnpm run build:catalog-site`.",
            "error",
        )
        raise typer.Exit(code=1)

    entries = load_catalog_entries()
    if not entries:
        typer.echo("No catalog entries found.")
        raise typer.Exit(code=1)

    # A previous export's per-output files and hashed chunks would linger next
    # to the new ones.
    data_dir = out_dir / "data"
    for stale in (data_dir, out_dir / "assets"):
        if stale.exists():
            shutil.rmtree(stale)
    shutil.copytree(SITE_BUNDLE_DIR, out_dir, dirs_exist_ok=True)
    # The MultiQC logo paths point at the depictio server; a static host has none.
    for chunk in (out_dir / "assets").glob("*.js"):
        text = chunk.read_text()
        inlined = inline_logos(text)
        if inlined != text:
            chunk.write_text(inlined)
    try:
        with _quiet_multiqc():
            stats = export_site_data(entries, data_dir, version or get_version())
    except CatalogPayloadError as exc:
        typer.echo(f"  could not export the catalog site: {exc}")
        raise typer.Exit(code=1)

    failed = f", {stats['failed']} without a preview" if stats["failed"] else ""
    render_errors = stats.get("render_errors", 0)
    if render_errors:
        failed += f", {render_errors} render(s) in error"
    if strict and (stats["failed"] or render_errors):
        if stats["failed"]:
            typer.echo(
                f"  {stats['failed']} output(s) could not be previewed; their entries in "
                f"{data_dir / 'index.json'} carry the error"
            )
        if render_errors:
            ids = stats.get("render_error_ids") or []
            more = f" (first {len(ids)})" if render_errors > len(ids) else ""
            typer.echo(
                f"  {render_errors} render(s) failed inside outputs that are otherwise fine"
                f"{more}: {', '.join(ids)}"
            )
        raise typer.Exit(code=1)
    typer.echo(
        f"  Wrote catalog site ({stats['tools']} tools, {stats['outputs']} outputs{failed}) "
        f"to {out_dir}: index {stats['index_bytes'] / 1e6:.1f} MB, "
        f"outputs {stats['outputs_bytes'] / 1e6:.1f} MB"
    )


@dev_app.command("columns")
def catalog_columns(
    recipe: Annotated[str, typer.Argument(help="Recipe ref, e.g. qiime2/ancombc.py")],
) -> None:
    """Print the output columns a recipe produces (to help write `roles`)."""
    from depictio.cli.cli.utils.rich_utils import console, render_records_table
    from depictio.models.components.advanced_viz.catalog import recipe_output_columns

    try:
        cols = recipe_output_columns(recipe)
    except Exception as exc:
        console.print(f"[red]:x: could not read recipe {recipe!r}: {exc}[/red]")
        raise typer.Exit(code=1)
    render_records_table([{"Column": c} for c in cols], title=f"Output columns of {recipe}")


def _check_fixture_sanity(entries) -> list[str]:
    """Catch fixtures that ground the bindings but say nothing about the tool.

    Both cases have shipped: a fixture with a header and no data (grounds every
    column name, proves nothing), and a demo table pasted in from somewhere else
    — the same file under two different tools. Column-level relevance is a human
    judgement, but "empty" and "this is literally another tool's fixture" are not.
    """
    import hashlib

    problems: list[str] = []
    # digest -> (tool id, output id) of the first output that used it.
    by_digest: dict[str, tuple[str, str]] = {}
    for entry in entries:
        for out in entry.outputs:
            path = out.fixture_file()
            if not path:
                continue
            try:
                data = path.read_bytes()
            except OSError as exc:
                problems.append(f"{out.id}: fixture {out.fixture} → {exc}")
                continue
            # Header + at least one data row. Parquet is binary; leave it alone.
            if path.suffix in (".tsv", ".csv"):
                rows = [line for line in data.splitlines() if line.strip()]
                if len(rows) < 2:
                    problems.append(
                        f"{out.id}: fixture {out.fixture} has no data rows — it grounds every "
                        "binding while showing nothing about the output"
                    )
            digest = hashlib.sha256(data).hexdigest()
            twin = by_digest.get(digest)
            # Sharing a fixture between two outputs of the SAME tool is normal
            # (one file, two views of it); sharing across tools is a copy-paste.
            if twin is not None and twin[0] != entry.id:
                problems.append(
                    f"{out.id}: fixture {out.fixture} is byte-identical to {twin[1]}'s — a "
                    "fixture must be a sample of THIS output"
                )
            by_digest.setdefault(digest, (entry.id, out.id))
    return problems


@dev_app.command("validate")
def catalog_validate(
    path: Annotated[
        str | None,
        typer.Option("--path", "-p", help="Validate a single tool folder/file instead"),
    ] = None,
) -> None:
    """Validate the catalog (CI-friendly: non-zero on error).

    Beyond schema validation, grounds every recipe output's `renders_as` roles
    against the recipe's real output columns, and checks recipes resolve.
    """
    import yaml

    from depictio.models.components.advanced_viz.catalog import (
        CATALOG_DIR,
        CatalogEntry,
        check_existence,
        check_identity,
        ground_render_dtypes,
        load_entries_from_dir,
        read_fixture_schema,
        recipe_output_columns,
    )
    from depictio.models.components.advanced_viz.catalog import (
        _load_tool_dir as load_tool_dir,
    )

    target = Path(path) if path else CATALOG_DIR
    try:
        if target.is_dir() and (target / "module.yaml").exists():
            entries = [load_tool_dir(target)]
        elif target.is_dir():
            entries = load_entries_from_dir(target)
        else:
            entries = [CatalogEntry.model_validate(yaml.safe_load(target.read_text()))]
    except Exception as exc:
        typer.echo(f"  INVALID ({target}): {exc}")
        raise typer.Exit(code=1)

    # nf-core module + EDAM term existence (against the vendored indices).
    problems: list[str] = check_existence(entries)
    # The catalog card shows description + homepage straight from module.yaml.
    problems.extend(check_identity(entries))
    # A fixture is what every binding is grounded against, so a placeholder one
    # makes the whole entry meaningless while still passing every other check.
    problems.extend(_check_fixture_sanity(entries))
    # Ground each render's bound columns against the real data shape:
    # the fixture (most complete) > the recipe's OUTPUT_SCHEMA > declared columns.
    # Beyond name existence, dtypes are checked too (advanced_viz roles + numeric
    # card aggregations) via `ground_render_dtypes`.
    for entry in entries:
        for out in entry.outputs:
            source = ""
            col_dtypes: dict[str, str] = {}
            fx = out.fixture_file()
            if fx:
                try:
                    col_dtypes = read_fixture_schema(fx)
                    available = set(col_dtypes)
                    source = f"fixture {out.fixture}"
                except Exception as exc:
                    problems.append(f"{out.id}: fixture {out.fixture} → {exc}")
                    continue
                # Author-declared dtypes are authoritative over CSV inference.
                col_dtypes.update(out.columns)
                # A fixture outranks the recipe for grounding, but the recipe must
                # still load, and the fixture must be a sample of what it returns:
                # otherwise a missing or broken recipe passes CI unnoticed.
                if out.recipe:
                    try:
                        produced = recipe_output_columns(out.recipe, search_dir=out._source_dir)
                    except Exception as exc:
                        problems.append(f"{out.id}: recipe {out.recipe} → {exc}")
                        continue
                    absent = [c for c in produced if c not in available]
                    if absent:
                        problems.append(
                            f"{out.id}: fixture {out.fixture} lacks {absent} from recipe "
                            f"{out.recipe}'s OUTPUT_SCHEMA; the fixture must be a sample of "
                            "the recipe's output"
                        )
            elif out.recipe:
                try:
                    available = set(recipe_output_columns(out.recipe, search_dir=out._source_dir))
                    source = f"recipe {out.recipe}"
                except Exception as exc:
                    problems.append(f"{out.id}: recipe {out.recipe} → {exc}")
                    continue
            elif out.columns:
                col_dtypes = dict(out.columns)
                available = set(col_dtypes)
                source = "declared columns"
            else:
                continue  # nothing to ground against (non-tabular / binding-less)
            for r in out.renders_as:
                missing = r.bound_columns() - available
                if missing:
                    problems.append(
                        f"{out.id} render {r.kind or r.component}: binds "
                        f"{sorted(missing)} absent from {source} {sorted(available)}"
                    )
                    continue
                problems.extend(ground_render_dtypes(out.id, r, col_dtypes))
    if problems:
        typer.echo(f"  INVALID ({target}):")
        for p in problems:
            typer.echo(f"    - {p}")
        raise typer.Exit(code=1)

    typer.echo(f"  OK: {len(entries)} catalog tool(s) valid in {target}")


@dev_app.command("match")
def catalog_match(
    run_dir: Annotated[str, typer.Argument(help="A pipeline run directory to scan")],
) -> None:
    """Recognise which catalog outputs are present in a run directory."""
    from depictio.cli.cli.utils.rich_utils import console, render_records_table
    from depictio.models.components.advanced_viz.catalog import match_run_dir

    matches = match_run_dir(run_dir)
    if not matches:
        console.print(f"[yellow]No catalogued tool outputs found under {run_dir}[/yellow]")
        return
    render_records_table(
        [{"File": str(hit.path), "Tool": hit.tool_id, "Output": hit.output_id} for hit in matches],
        title=f"Recognised {len(matches)} file(s) in {run_dir}",
    )


@dev_app.command("compose")
def catalog_compose(
    run_dir: Annotated[str, typer.Argument(help="A run directory to compose a dashboard from")],
    confirm_versions: Annotated[
        bool,
        typer.Option(
            "--confirm-versions",
            help="Restrict to tools listed in the run's software_versions.yml",
        ),
    ] = False,
) -> None:
    """Preview the guided dashboard a run would compose (module → viz).

    Pipeline-agnostic: works for an nf-core pipeline run or a custom workflow
    that reuses nf-core modules. Groups recognised module outputs by tool and
    shows the viz building blocks — a proposal, not a built dashboard.
    """
    from depictio.cli.cli.utils.rich_utils import console
    from depictio.models.components.advanced_viz.catalog import compose_run_dir

    by_tool = compose_run_dir(run_dir, confirm_with_versions=confirm_versions)
    if not by_tool:
        console.print(f"[yellow]No catalogued module outputs found under {run_dir}[/yellow]")
        return
    n_viz = sum(len(m.renders) for ms in by_tool.values() for m in ms)
    console.print(
        f"[bold]Proposed dashboard from {run_dir}:[/bold] {len(by_tool)} module(s), {n_viz} viz block(s)"
    )
    for tool_id, matches in sorted(by_tool.items()):
        console.print(f"\n  [cyan]{tool_id}[/cyan]")
        for m in matches:
            renders = ", ".join(m.renders) if m.renders else "—"
            console.print(f"      {m.output_id}  ([dim]{m.path}[/dim])  → {renders}")


@dev_app.command("refresh-index")
def catalog_refresh_index() -> None:
    """Regenerate the vendored existence indices from authoritative sources.

    Needs network (run by a maintainer, not in offline CI): fetches the
    nf-core/modules list, the EDAM term list and the MultiQC module list, and
    rewrites `depictio/catalog/_index/{nf_core_modules,edam_terms,multiqc_modules}.txt`.
    """
    import csv
    import io
    import json
    import urllib.request

    from depictio.models.components.advanced_viz.catalog import INDEX_DIR

    def _get(url: str) -> bytes:
        with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310
            return resp.read()

    # Modules referenced by bundled catalog entries but absent from
    # nf-core/modules master (e.g. ampliseq-local qiime2) live below this marker
    # and are preserved across refreshes so a refresh doesn't invalidate them.
    local_marker = "# --- catalog-local (preserved across refresh) ---"

    def _preserved_local(path: Path) -> list[str]:
        if not path.exists():
            return []
        after = False
        kept: list[str] = []
        for line in path.read_text().splitlines():
            if line.startswith(local_marker):
                after = True
                continue
            s = line.strip()
            if after and s and not s.startswith("#"):
                kept.append(s)
        return kept

    # nf-core modules: paths like modules/nf-core/<module>/main.nf
    try:
        nf_path = INDEX_DIR / "nf_core_modules.txt"
        local = _preserved_local(nf_path)
        tree = json.loads(
            _get("https://api.github.com/repos/nf-core/modules/git/trees/master?recursive=1")
        )
        modules = sorted(
            {
                e["path"][len("modules/nf-core/") : -len("/main.nf")]
                for e in tree.get("tree", [])
                if e["path"].startswith("modules/nf-core/") and e["path"].endswith("/main.nf")
            }
        )
        extras = sorted(m for m in local if m not in set(modules))
        text = (
            "# Authoritative nf-core module paths (generated by `catalog refresh-index`).\n"
            + "\n".join(modules)
            + "\n"
        )
        if extras:
            text += "\n" + local_marker + "\n" + "\n".join(extras) + "\n"
        nf_path.write_text(text)
        typer.echo(f"  nf_core_modules.txt: {len(modules)} modules (+{len(extras)} catalog-local)")
    except Exception as exc:
        typer.echo(f"  FAILED nf-core: {exc}")
        raise typer.Exit(code=1)

    # EDAM terms: Class ID column of EDAM.csv (operation_/format_/topic_)
    try:
        reader = csv.DictReader(io.StringIO(_get("https://edamontology.org/EDAM.csv").decode()))
        terms = sorted(
            {
                tid
                for row in reader
                if (tid := str(row.get("Class ID", "")).rstrip("/").rsplit("/", 1)[-1]).split("_")[
                    0
                ]
                in {"topic", "operation", "format"}
            }
        )
        (INDEX_DIR / "edam_terms.txt").write_text(
            "# Authoritative EDAM term ids (generated by `catalog refresh-index`).\n"
            + "\n".join(terms)
            + "\n"
        )
        typer.echo(f"  edam_terms.txt: {len(terms)} terms")
    except Exception as exc:
        typer.echo(f"  FAILED EDAM: {exc}")
        raise typer.Exit(code=1)

    # MultiQC modules: one directory per supported tool under multiqc/modules/.
    # A tool MultiQC already parses usually reaches depictio through the MultiQC
    # integration, so Tool Studio warns before someone hand-authors a second,
    # parallel entry for it. Advisory only: it never blocks authoring.
    try:
        tree = json.loads(
            _get("https://api.github.com/repos/MultiQC/MultiQC/git/trees/main?recursive=1")
        )
        prefix = "multiqc/modules/"
        mqc = sorted(
            {
                name
                for e in tree.get("tree", [])
                if e.get("type") == "tree"
                and e["path"].startswith(prefix)
                and "/" not in (name := e["path"][len(prefix) :])
                and not name.startswith("__")
            }
        )
        (INDEX_DIR / "multiqc_modules.txt").write_text(
            "# MultiQC modules (generated by `catalog refresh-index`).\n"
            "# Advisory index: a tool listed here is already parsed by MultiQC.\n"
            + "\n".join(mqc)
            + "\n"
        )
        typer.echo(f"  multiqc_modules.txt: {len(mqc)} modules")
    except Exception as exc:
        typer.echo(f"  FAILED MultiQC: {exc}")
        raise typer.Exit(code=1)


# The three shapes a catalog YAML can take, and the model that describes each.
# A folder splits an entry across files, so `module.yaml` and `<output>.yaml`
# each need their OWN schema: pointing them at the whole-entry schema (which
# requires `outputs` and forbids extras) makes every editor flag them as invalid.
_SCHEMA_MODELS = {
    "entry": ("CatalogEntry", "a flat single-file entry (tool fields + `outputs`)"),
    "module": ("CatalogTool", "a folder's `module.yaml` (tool identity only)"),
    "output": ("CatalogOutput", "a folder's `<output>.yaml` (find/recipe/renders_as)"),
}


@dev_app.command("schema")
def catalog_schema(
    model: Annotated[
        str,
        typer.Option(
            "--model",
            "-m",
            help=f"Which shape to describe: {', '.join(_SCHEMA_MODELS)} (default: entry).",
        ),
    ] = "entry",
    output: Annotated[
        str | None,
        typer.Option("--output", "-o", help="Write the JSON Schema here (default: stdout)"),
    ] = None,
) -> None:
    """Emit the JSON Schema for a catalog file (regenerate the committed copy)."""
    import json

    import depictio.models.components.advanced_viz.catalog as catalog_models

    if model not in _SCHEMA_MODELS:
        typer.echo(f"  Unknown --model {model!r}; expected one of {', '.join(_SCHEMA_MODELS)}")
        raise typer.Exit(code=1)
    class_name, _description = _SCHEMA_MODELS[model]
    text = json.dumps(getattr(catalog_models, class_name).model_json_schema(), indent=2) + "\n"
    if output:
        Path(output).write_text(text)
        typer.echo(f"  Wrote {model} JSON Schema to {output}")
    else:
        typer.echo(text)


# advanced_viz kinds whose renderer computes server-side (Celery / heavy libs),
# so a purely client-side tool (e.g. tool-studio) cannot preview them — it
# must show a "verify in depictio" badge instead of a live plot.
_HEAVY_KINDS = frozenset({"embedding", "complex_heatmap", "upset_plot", "sankey", "oncoplot"})


@dev_app.command("kinds")
def catalog_kinds(
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit a machine-readable JSON map (for tool-studio)."),
    ] = False,
    output: Annotated[
        str | None,
        typer.Option("--output", "-o", help="Write the JSON here (default: stdout)"),
    ] = None,
) -> None:
    """Emit the advanced_viz kind descriptors (source for tool-studio's kinds.json).

    Shape: ``{"kinds": [ {viz_kind, label, description, icon, category,
    required_roles, roles: {role: {required, dtypes, description}}, heavy} ]}``
    — byte for byte what ``GET /advanced_viz/kinds`` returns, plus ``heavy``.

    That equality is the point: Tool Studio has no backend, so its viz-kind
    picker reads this snapshot where the app reads the endpoint. It used to
    read a narrower map (roles flattened to a dtype list, a title-cased label,
    no description or icon), which is why its picker could not be depictio's.
    ``heavy`` and ``role_names`` are the studio's two additions: those kinds
    are computed by a Celery worker and cannot be previewed client-side at all,
    and the role-name aliases let a backend-less picker rank kinds the way
    ``suggest_viz_kinds`` does server-side.
    """
    import json

    from depictio.models.components.advanced_viz.catalog import _LIST_ROLES, _NON_COLUMN_ROLES
    from depictio.models.components.advanced_viz.schemas import ROLE_NAMES, kind_descriptors

    kinds = [
        {
            **descriptor,
            "heavy": descriptor["viz_kind"] in _HEAVY_KINDS,
            # Column names each role commonly goes by. The server ranks kinds
            # against a DC with `suggest_viz_kinds`; a backend-less consumer has
            # to rank them itself, and dtype alone puts every kind at 100%.
            "role_names": {
                role: sorted(names)
                for role, names in ROLE_NAMES.get(descriptor["viz_kind"], {}).items()
            },
            # Roles bound to a column LIST, and roles that pick a setting rather
            # than a column: the catalog model accepts both, the role/dtype
            # table above does not describe them, and a hand-copied list in the
            # studio had already fallen behind (spatial_cells).
            "list_roles": sorted(_LIST_ROLES.get(descriptor["viz_kind"], ())),
            "setting_roles": sorted(_NON_COLUMN_ROLES.get(descriptor["viz_kind"], ())),
        }
        for descriptor in kind_descriptors()
    ]
    kinds.sort(key=lambda k: k["viz_kind"])

    if not as_json:
        # Human-readable summary.
        for kind in kinds:
            flag = " (heavy — no client preview)" if kind["heavy"] else ""
            typer.echo(f"{kind['viz_kind']}{flag}: {', '.join(kind['roles'])}")
        return

    text = json.dumps({"kinds": kinds}, indent=2, sort_keys=True) + "\n"
    if output:
        Path(output).write_text(text)
        typer.echo(f"  Wrote kinds JSON to {output}")
    else:
        typer.echo(text)


@dev_app.command("manifest")
def catalog_manifest(
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the machine-readable JSON (for tool-studio)."),
    ] = False,
    output: Annotated[
        str | None,
        typer.Option("--output", "-o", help="Write the JSON here (default: stdout)"),
    ] = None,
) -> None:
    """Emit a JSON snapshot of the existing catalog (source for tool-studio's
    catalog.json). Powers duplicate detection ("this tool already exists") and
    "add a visualization to an existing tool" — so the web app can compare the
    wizard against what is already in `depictio/catalog/` offline.

    Per tool: identity + outputs; per output: id/slug/path_glob, declared
    columns, existing `renders_as`, the repo-relative YAML path and its raw text
    (so the app can append a render and open an update PR), and — when the
    fixture is a small co-located CSV/TSV — its content, so new renders ground
    and preview client-side exactly like an upload.
    """
    import json

    import yaml as _yaml

    from depictio.models.components.advanced_viz.catalog import (
        CATALOG_DIR,
        load_entries_from_dir,
    )

    repo_root = CATALOG_DIR.parents[1]

    def _rel(path: Path | None) -> str | None:
        if path is None:
            return None
        try:
            return str(path.relative_to(repo_root))
        except ValueError:
            return str(path)

    def _output_file(src_dir: Path | None, out_id: str) -> tuple[Path | None, str | None]:
        """The output's own YAML file in a folder-based tool (matched by id)."""
        if src_dir is None or not src_dir.is_dir():
            return None, None
        for path in sorted(src_dir.glob("*.yaml")):
            if path.name == "module.yaml":
                continue
            try:
                raw = path.read_text()
                if isinstance(data := _yaml.safe_load(raw), dict) and data.get("id") == out_id:
                    return path, raw
            except Exception:
                continue
        return None, None

    def _fixture_text(path: Path | None) -> str | None:
        """Embed a representative sample of a co-located CSV/TSV fixture (header +
        up to 200 rows) so new renders ground + preview client-side without
        bloating the bundle. Parquet / non-text fixtures stay null."""
        try:
            if not (path and path.exists() and path.suffix.lower() in {".csv", ".tsv"}):
                return None
            lines = path.read_text().splitlines()
            return "\n".join(lines[:201]) + "\n" if lines else None
        except Exception:
            return None

    def _fixture_sha256(path: Path | None) -> str | None:
        """sha256 of the whole fixture file, the digest `validate` compares."""
        import hashlib

        try:
            return hashlib.sha256(path.read_bytes()).hexdigest() if path and path.exists() else None
        except OSError:
            return None

    tools: list[dict[str, object]] = []
    for entry in load_entries_from_dir(CATALOG_DIR):
        outs: list[dict[str, object]] = []
        tool_dir: Path | None = None
        for o in entry.outputs:
            tool_dir = o._source_dir or tool_dir
            yaml_path, raw = _output_file(o._source_dir, o.id)
            dump = o.model_dump(mode="json", exclude_none=True)
            outs.append(
                {
                    **dump,
                    "slug": o.id.removeprefix(f"{entry.id}_"),
                    "path_glob": o.find.path_glob,
                    "yamlPath": _rel(yaml_path),
                    "rawYaml": raw,
                    "fixtureContent": _fixture_text(o.fixture_file()),
                    # Lets Tool Studio flag a fixture byte-identical to another
                    # tool's before CI does (`_check_fixture_sanity`).
                    "fixtureSha256": _fixture_sha256(o.fixture_file()),
                }
            )
        tools.append(
            {
                "id": entry.id,
                "name": entry.name,
                "description": entry.description,
                "homepage": entry.homepage,
                "nf_core_url": entry.nf_core_url,
                "biotools_url": entry.biotools_url,
                "stage": entry.stage,
                "dir": _rel(tool_dir),
                "outputs": outs,
            }
        )

    payload = {"tools": tools}
    if not as_json:
        for t in tools:
            n = sum(
                len(o["renders_as"]) for o in t["outputs"] if isinstance(o.get("renders_as"), list)
            )  # type: ignore[arg-type]
            typer.echo(f"{t['id']}: {len(t['outputs'])} output(s), {n} render(s)")
        return

    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if output:
        Path(output).write_text(text)
        typer.echo(f"  Wrote catalog manifest to {output}")
    else:
        typer.echo(text)


@dev_app.command("figure-params")
def catalog_figure_params(
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the machine-readable JSON (for tool-studio)."),
    ] = False,
    output: Annotated[
        str | None,
        typer.Option("--output", "-o", help="Write the JSON here (default: stdout)"),
    ] = None,
) -> None:
    """Emit the figure builder's visualization list + per-viz parameter specs.

    This is the exact payload the React figure builder fetches from
    ``/figure/visualizations`` and ``/figure/parameter-discovery/{viz_type}``.
    Tool Studio seeds its builder store with this snapshot so depictio's real
    figure UI renders offline (no backend). Shape::

        { "visualizations": [ {name, label, description, icon, group}, ... ],
          "params": { "<viz_type>": <VisualizationDefinition JSON>, ... } }

    Derived from the pure Plotly-Express introspection in
    ``depictio/api/v1/services/figure/{definitions,parameter_discovery}.py`` —
    the drift-free source the web app snapshots at build time.
    """
    import json

    visualizations: list[dict[str, object]] = []
    params: dict[str, object] = {}
    failed: list[str] = []
    # Parameter discovery logs to stdout on import; keep it off the JSON stream.
    with _stdout_off_the_wire():
        from depictio.api.v1.services.figure.definitions import (
            get_available_visualizations,
            get_visualization_definition,
        )

        for v in get_available_visualizations():
            group = v.group.value if hasattr(v.group, "value") else str(v.group)
            visualizations.append(
                {
                    "name": v.name,
                    "label": v.label,
                    "description": v.description,
                    "icon": v.icon,
                    "group": group,
                }
            )
            try:
                viz_def = get_visualization_definition(v.name.lower())
                params[v.name.lower()] = viz_def.model_dump(mode="json")
            except Exception as exc:  # a single bad viz shouldn't sink the snapshot
                failed.append(v.name)
                typer.echo(f"  WARN: parameter discovery failed for {v.name!r}: {exc}", err=True)
    # A partial snapshot silently degrades the offline figure builder, so make it
    # a hard failure rather than a warning nobody reads.
    if failed:
        typer.echo(f"  INVALID: parameter discovery failed for {sorted(failed)}", err=True)
        raise typer.Exit(code=1)

    payload = {"visualizations": visualizations, "params": params}

    if not as_json:
        for item in visualizations:
            n = len(params.get(str(item["name"]).lower(), {}).get("parameters", []))  # type: ignore[union-attr]
            typer.echo(f"{item['name']}: {n} parameters")
        return

    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if output:
        Path(output).write_text(text)
        typer.echo(f"  Wrote figure-params JSON to {output}")
    else:
        typer.echo(text)
