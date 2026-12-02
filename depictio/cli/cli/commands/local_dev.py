"""`depictio local dev [WORKTREE]` (#1502): a worktree's own local stack in one command.

The home is named after the worktree's branch (``<homes root>/local-<slug>``). A new
home starts as a clone of a reference home, an ingested one kept stopped for the
purpose, so a PR's stack has data without ingesting again; without one it starts
fresh, seeded by `up` as usual. Then it runs `up` for that home with ``--code
<worktree>`` and, by default, ``--reload``.

Registered on the `depictio local` app at the bottom of commands/local.py.
"""

from __future__ import annotations

import contextlib
import os
import re
import shlex
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape

from depictio.cli.cli import local_clone
from depictio.cli.cli.commands import local as local_cmd
from depictio.cli.cli.local_stack import (
    LocalStackError,
    Paths,
    State,
    check_code_checkout,
    is_local_home,
)
from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement

REFERENCE_ENV = "DEPICTIO_LOCAL_REFERENCE_HOME"
REFERENCE_NAME = "local-ref"
SLUG_MAX = 40


def slugify(name: str, max_len: int = SLUG_MAX) -> str:
    """``name`` as ``[a-z0-9-]``, runs of anything else one dash, at most ``max_len``."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:max_len].strip("-")


def _git(worktree: Path, *args: str) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(worktree), *args],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip()


def default_worktree() -> Path:
    """The git toplevel of the current folder."""
    top = _git(Path.cwd(), "rev-parse", "--show-toplevel")
    if not top:
        local_cmd._fail(f"{Path.cwd()} is not in a git checkout: pass the worktree to run")
    return Path(top)


def home_name(worktree: Path) -> str:
    """``local-<slug>`` of the worktree's branch, else of its folder name."""
    branch = _git(worktree, "rev-parse", "--abbrev-ref", "HEAD")
    slug = slugify(branch) if branch and branch != "HEAD" else ""
    slug = slug or slugify(worktree.name) or "dev"
    return f"local-{slug}"


def _is_empty(home: Path) -> bool:
    if not home.exists():
        return True
    if not home.is_dir():
        return False
    return not any(p.name != ".DS_Store" for p in home.iterdir())


def reference_home(root: Path, given: Path | None) -> Path | None:
    """--from, else DEPICTIO_LOCAL_REFERENCE_HOME, else ``<root>/local-ref`` when it is
    a home. A named reference that is no home is an error, never silently skipped."""
    named = given
    source = "--from"
    if named is None and os.environ.get(REFERENCE_ENV, "").strip():
        named, source = Path(os.environ[REFERENCE_ENV].strip()), REFERENCE_ENV
    if named is not None:
        named = named.expanduser().resolve()
        if not named.is_dir() or not is_local_home(named):
            local_cmd._fail(f"{named} ({source}) is not a Depictio local home")
        return named
    default = root / REFERENCE_NAME
    return default if default.is_dir() and is_local_home(default) else None


def _running_services(home: Path) -> list[str]:
    """What still runs from ``home``; unknown counts as nothing, clone_home checks again."""
    try:
        return local_clone._running_services(home)
    except LocalStackError:
        return []


@contextlib.contextmanager
def _home_env(home: Path) -> Iterator[None]:
    """DEPICTIO_LOCAL_HOME set to ``home`` for `up`, which resolves its home from it."""
    previous = os.environ.get("DEPICTIO_LOCAL_HOME")
    os.environ["DEPICTIO_LOCAL_HOME"] = str(home)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("DEPICTIO_LOCAL_HOME", None)
        else:
            os.environ["DEPICTIO_LOCAL_HOME"] = previous


def _reload_available() -> bool:
    from depictio.cli.cli.local_reload import watchfiles_available

    return watchfiles_available()


def dev(
    worktree: Annotated[
        Path | None,
        typer.Argument(help="The clone or worktree to run (default: the current git checkout)"),
    ] = None,
    home: Annotated[
        Path | None,
        typer.Option("--home", help="The local home to use (default: local-<branch slug>)"),
    ] = None,
    from_home: Annotated[
        Path | None,
        typer.Option(
            "--from",
            metavar="HOME",
            help=f"Clone a new home from this stopped home (default: ${REFERENCE_ENV}, "
            f"else {REFERENCE_NAME} when it exists)",
        ),
    ] = None,
    fresh: Annotated[
        bool,
        typer.Option("--fresh", help="Start a new home empty, without a reference home"),
    ] = False,
    reload: Annotated[
        bool,
        typer.Option(
            "--reload/--no-reload",
            help="Restart the API and the worker when a .py file changes (on by default)",
        ),
    ] = True,
    port: Annotated[
        int | None,
        typer.Option("--port", min=1, max=65535, help="API/viewer port (as for up)"),
    ] = None,
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help="Open the dashboards page in a browser")
    ] = True,
    root: local_cmd._RootOption = None,
):
    """Start a worktree's own local server: one home per branch, cloned from a
    reference home when there is one, running the worktree's code with --reload.

    Stop it with the DEPICTIO_LOCAL_HOME=<home> depictio local down line it prints.
    """
    try:
        code = check_code_checkout(worktree if worktree is not None else default_worktree())
    except LocalStackError as exc:
        raise typer.BadParameter(str(exc), param_hint="WORKTREE") from exc
    base = local_cmd._homes_root(root)
    target = home.expanduser().resolve() if home is not None else base / home_name(code)

    if _is_empty(target):
        reference = None if fresh else reference_home(base, from_home)
        if reference is not None and reference != target:
            if running := _running_services(reference):
                local_cmd._fail(
                    f"The reference home {reference} is running ({', '.join(running)}), and "
                    "cloning needs it stopped: stop it with "
                    f"DEPICTIO_LOCAL_HOME={shlex.quote(str(reference))} depictio local down, "
                    "or pass --fresh to start this home empty"
                )
            try:
                result = local_clone.clone_home(reference, target, log=local_cmd._info)
            except (LocalStackError, OSError) as exc:
                local_cmd._fail(str(exc))
            how = "copy-on-write" if result.copy_on_write else "full copy"
            local_cmd._info(f"Cloned {reference} to {target} ({how})")
        elif not fresh:
            local_cmd._info(
                f"No reference home: {target} starts fresh. To start the next ones with "
                f"data, keep an ingested home stopped as {base / REFERENCE_NAME} "
                f"(depictio local clone <ingested home> {base / REFERENCE_NAME})"
            )

    if reload and not _reload_available():
        local_cmd._warn(
            "watchfiles is missing, so the server starts without --reload: restart it "
            "after a change (install depictio[local] to get reload)"
        )
        reload = False

    with _home_env(target):
        local_cmd.up(
            examples=None,
            port=port,
            open_browser=open_browser,
            screenshots=None,
            data_root_allow=None,
            code=code,
            reload=reload,
            template=None,
            data_root=None,
            project_name=None,
            variables=None,
        )

    try:
        state = State.load(Paths(target))
    except LocalStackError:
        state = None
    url = f"{state.url}/dashboards" if state is not None else "-"
    rich_print_checked_statement(f"Dev server of {escape(str(code))}", "success")
    local_cmd._print_rows(
        [
            ("Home", str(target)),
            ("URL", url),
            ("Stop", f"DEPICTIO_LOCAL_HOME={shlex.quote(str(target))} depictio local down"),
        ],
        value_style="cyan",
    )
