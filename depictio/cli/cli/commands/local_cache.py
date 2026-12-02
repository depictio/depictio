"""`depictio local cache list` / `prune`: the shared services envs and viewer bundles."""

import time
from typing import Annotated

import typer
from rich.markup import escape

from depictio.cli.cli import local_cache
from depictio.cli.cli.local_homes import human_size, parse_age
from depictio.cli.cli.local_stack import LocalStackError, cache_root, shared_env_dir
from depictio.cli.cli.utils.rich_utils import console, rich_print_checked_statement

app = typer.Typer(
    help="List and prune the cache local homes share: services envs and viewer bundles.",
    no_args_is_help=True,
)


def _info(msg: str) -> None:
    rich_print_checked_statement(escape(msg), "info")


def _warn(msg: str) -> None:
    rich_print_checked_statement(escape(msg), "warning")


def _when(timestamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp))


def _status(item: local_cache.CacheItem) -> str:
    if item.kind != local_cache.ENV:
        return "-"
    labels = []
    if item.current:
        labels.append("current")
    if item.in_use:
        labels.append("in use")
    elif item.in_use is None:
        labels.append("use unknown")
    if item.locked:
        labels.append("installing")
    if not item.complete:
        labels.append("unfinished")
    return ", ".join(labels) or "-"


@app.command("list")
def list_cmd(
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False,
):
    """List the cache entries: kind, hash, size, last used, current / in use."""
    from rich.table import Table

    root = cache_root()
    items = local_cache.list_cache(root, shared_env_dir())
    if as_json:
        typer.echo(local_cache.as_json(items))
        return
    if not items:
        _info(f"Nothing cached in {root}")
        return
    table = Table("Kind", "Hash", "Size", "Last used", "Status")
    for i in items:
        table.add_row(
            i.kind, escape(i.name), human_size(i.size_bytes), _when(i.last_used), _status(i)
        )
    console.print(table)
    _info(f"{len(items)} entries in {root}, {human_size(sum(i.size_bytes for i in items))}")


@app.command()
def prune(
    older_than: Annotated[
        str,
        typer.Option("--older-than", help="Viewer bundles unused for longer than this: 14d, 12h"),
    ] = "14d",
    keep: Annotated[
        int, typer.Option("--keep", min=0, help="Always keep this many most recent bundles")
    ] = 3,
    yes: Annotated[bool, typer.Option("--yes", help="Delete (default: dry run)")] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Also delete old services envs whose use cannot be checked (no psutil)",
        ),
    ] = False,
):
    """Delete old viewer bundles, services envs no home uses, and leftovers.

    A dry run unless --yes. The current services env, one a running process uses and
    one being installed are kept. A deleted viewer bundle stays served by the
    checkouts that hardlinked it.
    """
    try:
        age = parse_age(older_than)
    except ValueError as exc:
        rich_print_checked_statement(escape(str(exc)), "error")
        raise typer.Exit(code=1) from None
    root, current = cache_root(), shared_env_dir()
    items = local_cache.list_cache(root, current)
    candidates = local_cache.prune_candidates(items, age, keep=keep, force=force)
    unknown = [] if force else local_cache.skipped_unknown_envs(items)
    if unknown:
        _warn(
            f"Kept {len(unknown)} old services envs: without psutil nothing tells whether a "
            "running home uses them. Stop your local homes and pass --yes --force to delete them"
        )
    if not candidates:
        _info(f"Nothing to prune in {root}")
        return
    removed = 0
    for c in candidates:
        _info(
            f"{'Deleting' if yes else 'Would delete'} {c.item.kind} {c.item.path} "
            f"({human_size(c.item.size_bytes)}, {c.reason})"
        )
        if yes:
            try:
                local_cache.remove(root, c, current, force=force)
                removed += 1
            except (LocalStackError, OSError) as exc:
                _warn(str(exc))
    total = human_size(sum(c.item.size_bytes for c in candidates))
    if yes:
        rich_print_checked_statement(f"Pruned {removed} cache entries", "success")
    else:
        _info(f"{len(candidates)} cache entries, {total}. Run again with --yes to delete them")
