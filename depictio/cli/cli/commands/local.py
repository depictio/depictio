import contextlib
import logging
import os
import shlex
import sys
import time
import webbrowser
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from rich.markup import escape
from rich.text import Text

from depictio.base_path import normalize_base_url
from depictio.cli.cli import local_homes
from depictio.cli.cli.local_clone import clone_home
from depictio.cli.cli.local_compose import export_compose
from depictio.cli.cli.local_stack import (
    EXAMPLES,
    HOME_MARKER,
    Interrupted,
    LocalStackError,
    Paths,
    State,
    StateUnreadable,
    api_healthy,
    api_responds,
    check_code_checkout,
    check_platform_supported,
    check_server_installed,
    claim_home,
    code_root,
    code_version_note,
    examples_status,
    is_local_home,
    load_secrets,
    local_data_roots,
    local_home,
    local_home_env_is_blank,
    lock_for_startup,
    mark_examples_loaded,
    parse_examples,
    rebuild_cli_config,
    reset,
    running_status,
    start_stack,
    stop_all,
    sync_cli_config,
    viewer_built,
    viewer_outdated,
    viewer_workspace,
    wait_for_examples,
)
from depictio.cli.cli.utils.renamed import note_if_called_as
from depictio.cli.cli.utils.rich_utils import console, rich_print_checked_statement
from depictio.cli.cli.utils.server_target import local_is_default_server
from depictio.cli.cli.viewer_cache import ensure_viewer

app = typer.Typer(
    help="Run a complete Depictio server on this machine, without Docker.",
    no_args_is_help=True,
)


# Messages are escaped: they quote install commands such as `depictio[local]` and
# paths, which Rich would otherwise read as style tags and drop.
def _info(msg: str) -> None:
    rich_print_checked_statement(escape(msg), "info")


def _warn(msg: str) -> None:
    rich_print_checked_statement(escape(msg), "warning")


def _fail(msg: str) -> NoReturn:
    rich_print_checked_statement(escape(msg), "error")
    raise typer.Exit(code=1)


def _join(names: list[str]) -> str:
    """'a', 'a and b', 'a, b and c'."""
    return f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else "".join(names)


def _print_rows(rows: list[tuple[str, str]], width: int = 0, value_style: str = "") -> None:
    """Label/value rows with the values aligned, past ``width`` or the longest label."""
    width = max(width, *(len(label) for label, _ in rows))
    for label, value in rows:
        # Text with soft_wrap rather than a Table: long paths and commands stay on one
        # line, so they copy-paste intact.
        row = Text.assemble("  ", (label.ljust(width), "dim"), "  ", (value, value_style))
        console.print(row, soft_wrap=True)


def _can_animate() -> bool:
    """Whether a spinner may draw: stdout is an interactive terminal, and no -v/-vv
    logs are on, which go to stderr through a plain logging handler and would tear
    through the live display."""
    return (
        sys.stdout.isatty()
        and not console.is_dumb_terminal
        and logging.getLogger("depictio-cli").getEffectiveLevel() >= logging.ERROR
    )


class _Elapsed:
    """``message`` and the seconds since it started, redrawn with each spinner frame."""

    def __init__(self, message: str):
        self.message = message
        self.start = time.monotonic()

    def __rich__(self) -> Text:
        return Text.assemble(self.message, (f"  {time.monotonic() - self.start:.0f}s", "dim"))


@contextlib.contextmanager
def _spinner(message: str, *, announce: bool = False) -> Iterator[None]:
    """A spinner with the elapsed time while `up` waits, where _can_animate allows.

    Lines printed meanwhile appear above it. Where it cannot draw, ``announce``
    prints ``message`` as an info line instead.
    """
    if not _can_animate():
        if announce:
            _info(message)
        yield
        return
    with console.status(_Elapsed(message)):
        yield


def _has_display() -> bool:
    """Whether a browser opened here shows up on the user's screen.

    Over SSH, or on Linux without a display server, webbrowser falls back to a text
    browser (lynx, w3m) that takes over the terminal.
    """
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return False
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return True


def _paths() -> Paths:
    """The local home. A set but empty DEPICTIO_LOCAL_HOME is refused rather than
    taken for the current folder, which `wipe` would then empty."""
    if local_home_env_is_blank():
        _fail(
            "DEPICTIO_LOCAL_HOME is set but empty: unset it to use ~/.depictio/local, "
            "or point it at a folder"
        )
    return Paths(local_home())


def _load_state(paths: Paths) -> State | None:
    try:
        return State.load(paths)
    except LocalStackError as exc:
        _fail(str(exc))


def _up_flags(
    examples: str | None,
    template: str | None,
    port: int | None,
    screenshots: bool | None,
    open_browser: bool,
    data_root_allow: list[Path] | None = None,
) -> list[str]:
    """The `up` flags given, minus the data ones. In 1.12.0b1, --template without
    --examples seeded no example."""
    flags: list[str] = []
    if examples is not None:
        flags += ["--examples", examples]
    elif template is not None:
        flags += ["--examples", "none"]
    if port is not None:
        flags += ["--port", str(port)]
    if screenshots is not None:
        flags.append("--screenshots" if screenshots else "--no-screenshots")
    for path in data_root_allow or []:
        flags += ["--data-root-allow", str(path)]
    if not open_browser:
        flags.append("--no-open")
    return flags


def _moved_to_ingest(
    template: str | None,
    data_root: str | None,
    project_name: str | None,
    variables: list[str] | None,
    up_flags: list[str],
) -> NoReturn:
    """Exit 2 with the `depictio local up` and `depictio ingest` commands that do what
    these `up` flags did.

    1.12.0b1 ingested with `up --template --data-root`, so the flags are still
    parsed, to point there rather than fail as unknown options.
    """
    # A placeholder for a missing data root; given values quoted as typed. Without
    # --template, ingest detects the template from the results.
    data_dir = shlex.quote(data_root) if data_root is not None else "<results dir>"
    args = [("--template", shlex.quote(template))] if template is not None else []
    if project_name is not None:
        args.append(("--project", shlex.quote(project_name)))
    args += [("--var", shlex.quote(var)) for var in variables or []]
    command = " ".join(
        [f"depictio ingest {data_dir} --server local", *(f"{f} {v}" for f, v in args)]
    )
    rich_print_checked_statement(
        "depictio local up starts the server only: add data with depictio ingest", "error"
    )
    _print_rows(
        [
            ("Start the server", shlex.join(["depictio", "local", "up", *up_flags])),
            ("Add the data", command),
        ],
        value_style="cyan",
    )
    raise typer.Exit(code=2)


def _check_examples(value: str | None) -> str | None:
    """--examples, rejected before anything starts, as a usage error (exit 2)."""
    if value is not None:
        try:
            parse_examples(value)
        except LocalStackError as exc:
            raise typer.BadParameter(
                f"use iris, penguins, iris,penguins or none, not {value!r}"
            ) from exc
    return value


def _prepare_home(paths: Paths) -> None:
    """Make the local home ready for `up`: claimed, with its data directories."""
    try:
        claim_home(paths)
        paths.ensure_dirs()
    except LocalStackError as exc:
        _fail(str(exc))
    except OSError as exc:
        _fail(
            f"Cannot set up the local home {paths.home} ({exc.strerror or exc}): point "
            "DEPICTIO_LOCAL_HOME at a folder you can write to"
        )


def _warn_ignored_flags(
    state: State,
    port: int | None,
    screenshots: bool | None,
    data_roots: list[str],
    reload: bool = False,
    base_url: str | None = None,
) -> None:
    """Name the flags that differ from what the running server was started with:
    they apply at startup only. --examples is covered by _wait_for_examples."""
    ignored = []
    if port is not None and port != state.api_port:
        ignored.append("--port")
    if screenshots is not None and screenshots != state.screenshots:
        ignored.append("--screenshots" if screenshots else "--no-screenshots")
    if reload and not state.reload:
        ignored.append("--reload")
    if base_url is not None and normalize_base_url(base_url) != state.base_path:
        ignored.append("--base-url")
    for flag in ignored:
        _warn(f"{flag} is ignored: the server is already running (depictio local down first)")
    # Unknown for a server started before they were recorded.
    if state.data_roots is not None and set(state.data_roots) != set(data_roots):
        _warn(
            "The running server lets the web UI read run folders under "
            f"{_join(state.data_roots) or 'no folder'}, not {_join(data_roots) or 'no folder'}: "
            "restart it to change that (depictio local down first)"
        )


def _restore_cli_config(paths: Paths, state: State) -> None:
    """Write a deleted CLI configuration again: the API writes it on the first run only."""
    if paths.cli_config.exists():
        return
    try:
        rebuild_cli_config(paths, state.api_port, load_secrets(paths, create=False), warn=_warn)
        sync_cli_config(paths, state.ports)
    except LocalStackError as exc:
        _warn(str(exc))
        return
    _info(f"Wrote {paths.cli_config} again")


def _prepare_viewer(paths: Paths, running: bool, code: Path | None = None) -> None:
    """Build the viewer bundle when a source checkout's is missing or older than its
    sources; a wheel carries it built. ``code``: the checkout `up --code` runs, whose
    bundle the API serves (its depictio/viewer/dist, next to the depictio/api it
    imports), reused from the viewer cache when another checkout built the same sources.

    The API loads the bundle when it starts, so for a server already ``running`` this
    only says how to pick up a newer one. A failed build does not stop the start.
    """
    workspace = viewer_workspace(code)
    if workspace is None:
        if code is not None:
            if not viewer_built(code):
                _warn(
                    f"{code} has no viewer sources (depictio/viewer/src, pnpm-workspace.yaml) "
                    "nor a built bundle, so dashboards will not render"
                )
            return
        if not viewer_built():
            _warn(
                "This installation has no viewer bundle, so dashboards will not render: "
                "install depictio[local] from PyPI, whose wheel carries it"
            )
        return
    reason = viewer_outdated(workspace)
    if reason is None:
        return
    if running:
        _warn(
            f"The viewer bundle is out of date ({reason}): depictio local down, then "
            "depictio local up, rebuilds it"
        )
        return
    log_path = paths.logs / "viewer-build.log"
    try:
        with _spinner(f"Building the viewer bundle ({reason})", announce=True):
            how = ensure_viewer(workspace, log_path)
    except LocalStackError as exc:
        left = (
            "with the previous bundle"
            if viewer_built(code)
            else "without a viewer, so dashboards will not render"
        )
        _warn(
            f"{exc}. The server starts {left}; once that is fixed, depictio local down, "
            "then depictio local up, builds it"
        )
        return
    if how == "cache":
        _info("Reused the viewer bundle another checkout built from the same sources")
    else:
        _info(f"Built the viewer bundle (output in {log_path})")


def _start_or_reuse(
    paths: Paths,
    port: int | None,
    seed: str,
    screenshots: bool | None,
    data_roots: list[str],
    code: Path | None = None,
    reload: bool = False,
    base_url: str | None = None,
) -> State:
    """The server already running, else a new one; exits 1 on failure, and 130 on
    Ctrl-C (128 + the signal for SIGTERM and SIGHUP).

    A failed check never takes down a server that was already running: only
    start_stack stops services (an earlier run's leftovers, then on error what
    it started).
    """
    starting = False
    try:
        check_server_installed()
        try:
            state = State.load(paths)
        except StateUnreadable:
            # start_stack stops what still runs from this home without it, and says so.
            state = None
        running = running_status(paths, state) if state is not None else {}
        if state is not None and all(running.values()):
            if not api_responds(state.api_port):
                _fail(
                    f"Depictio is running but its API at {state.url} is not responding (see "
                    f"{paths.logs / 'api.log'}). Restart it: depictio local down, then "
                    "depictio local up"
                )
            if code is not None and state.code_path != str(code):
                _fail(
                    f"The server of {paths.home} already runs "
                    f"{state.code_path or 'another installation'}, not {code}: run "
                    "depictio local down first, or use another DEPICTIO_LOCAL_HOME"
                )
            _info(f"Depictio is already running at {state.url}")
            _warn_ignored_flags(state, port, screenshots, data_roots, reload, base_url)
            _prepare_viewer(paths, running=True, code=code)
            _restore_cli_config(paths, state)
            return state
        stopped = [name for name, alive in running.items() if not alive]
        if any(running.values()):
            verb = "is" if len(stopped) == 1 else "are"
            _info(f"{_join(stopped)} {verb} not running: restarting the server")
        _prepare_viewer(paths, running=False, code=code)
        starting = True
        # No spinner with --screenshots: the Chromium installer draws its own progress.
        spinner = contextlib.nullcontext() if screenshots else _spinner("Starting the local server")
        with spinner:
            return start_stack(
                paths,
                port,
                seed,
                bool(screenshots),
                log=_info,
                warn=_warn,
                data_roots=data_roots,
                code=code,
                reload=reload,
                base_url=base_url,
            )
    except LocalStackError as exc:
        _fail(str(exc))
    except KeyboardInterrupt as exc:
        message = "Interrupted"
        if starting:
            # Said only once true: start_stack stops them before the interrupt reaches
            # here, unless it came before that cleanup could start.
            message += (
                ": services started by this run are stopped"
                if _nothing_running(paths)
                else ": services started by this run may still be running "
                "(depictio local down stops them)"
            )
        # After SIGHUP the terminal may be gone: the exit code still tells.
        with contextlib.suppress(OSError):
            _warn(message)
        raise typer.Exit(code=128 + exc.signum if isinstance(exc, Interrupted) else 130)


def _nothing_running(paths: Paths) -> bool:
    """Whether no process recorded in state.json still runs."""
    try:
        return not any(running_status(paths).values())
    except LocalStackError:
        return False


def _wait_for_examples(paths: Paths, state: State, asked: list[str]) -> list[str]:
    """Hold `ready` until the examples are loaded, so their dashboards show data.

    The API loads them in the background, and on a first run stopping it in the
    meantime would leave them half loaded. ``asked`` are the examples --examples
    named. Returns the examples this home has ready, asked for or not.
    """
    try:
        status = examples_status(paths, state)
        if any(s in ("loading", "unreachable") for s in status.values()):
            with _spinner("Loading the examples", announce=True):
                status = wait_for_examples(paths, state)
        if state.first_run and status and all(s == "ready" for s in status.values()):
            mark_examples_loaded(paths, state)
        # The others too: a home keeps the examples of its first run, whatever this
        # run asked for.
        status.update(examples_status(paths, state, [n for n in EXAMPLES if n not in status]))
    except KeyboardInterrupt:
        _warn(
            "Interrupted: the server keeps running and finishes loading the examples "
            "(depictio local down to stop)"
        )
        raise typer.Exit(code=130)

    def named(state_name: str) -> list[str]:
        return [name for name, s in status.items() if s == state_name]

    if unseeded := [name for name in asked if status.get(name) == "absent"]:
        _warn(
            f"This local home has no {' or '.join(unseeded)} example: examples are added "
            "on its first run only"
        )
    if unreachable := named("unreachable"):
        _warn(
            f"The API at {state.url} did not answer while checking the {_join(unreachable)} "
            f"example{'s' if len(unreachable) > 1 else ''} (see {paths.logs / 'api.log'})"
        )
    if missing := named("loading"):
        plural = len(missing) > 1
        _warn(
            f"The {' and '.join(missing)} example{'s' if plural else ''} did not finish "
            "loading, so the dashboards show no data. depictio local wipe, then depictio "
            f"local up, reloads {'them' if plural else 'it'} (details in {paths.logs / 'api.log'})"
        )
    return [name for name in EXAMPLES if status.get(name) == "ready"]


def _print_summary(paths: Paths, state: State, examples: list[str]) -> None:
    """Where things are, then what to run next, as two blocks of aligned rows."""
    rich_print_checked_statement(f"Depictio is ready: {escape(state.dashboards_url)}", "success")
    where = [("Examples", ", ".join(examples))] if examples else []
    where += [("Data", str(paths.home)), ("Logs", str(paths.logs))]
    # --server local reads the CLI configuration this home holds, admin token included.
    # Left out where a command reaches this server without it: no ~/.depictio/CLI.yaml.
    server = "" if local_is_default_server() else " --server local"
    next_steps = [
        ("Add data", f"depictio ingest <results dir>{server}"),
        ("Use the CLI", f"depictio <command>{server}"),
        (
            "Stop",
            "depictio local down"
            if local_home_env_is_blank()
            else f"DEPICTIO_LOCAL_HOME={shlex.quote(str(paths.home))} depictio local down",
        ),
    ]
    width = max(len(label) for label, _ in where + next_steps)
    console.print()
    _print_rows(where, width)
    console.print()
    console.print("  Next steps", style="bold")
    _print_rows(next_steps, width, value_style="cyan")


def _open_dashboards(state: State, announce: bool = False) -> None:
    """Open the dashboards page in a browser, or say how to reach it without a display."""
    url = state.dashboards_url
    if state.base_path and not state.public_url:
        # A proxy whose host this machine does not know.
        _info(
            f"Behind this JupyterHub, open https://<your hub>{url} in your browser "
            "(it needs jupyter-server-proxy)"
        )
        return
    # code-server sets $BROWSER to open tabs on the reader's machine.
    if _has_display() or (state.public_url and os.environ.get("BROWSER")):
        if announce:
            _info(f"Opening {url}")
        webbrowser.open(url)
        return
    if state.public_url:
        _info(f"Open {url}")
        return
    api_port = state.api_port
    _info(
        f"No browser here: from your machine, run ssh -L {api_port}:127.0.0.1:{api_port} "
        f"<host>, then open {url}"
    )


@app.command()
def up(
    examples: Annotated[
        str | None,
        typer.Option(
            "--examples",
            help="Example projects to seed on the first run: iris,penguins (the default), "
            "iris, penguins or none",
            callback=_check_examples,
        ),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option(
            "--port",
            min=1,
            max=65535,
            help="API/viewer port, kept for later runs (default: the previous one, "
            "else 8058 or a free one)",
        ),
    ] = None,
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help="Open the dashboards page in a browser")
    ] = True,
    screenshots: Annotated[
        bool | None,
        typer.Option(
            "--screenshots/--no-screenshots",
            help="Dashboard thumbnails via Playwright; installs Chromium (~150 MB) if "
            "needed. Off by default.",
        ),
    ] = None,
    data_root_allow: Annotated[
        list[Path] | None,
        typer.Option(
            "--data-root-allow",
            metavar="PATH",
            help="Also let the web UI read run folders under PATH. Your home folder is "
            "always allowed.",
        ),
    ] = None,
    code: Annotated[
        Path | None,
        typer.Option(
            "--code",
            metavar="CHECKOUT",
            help="Run the depictio code of this clone or worktree (first on the API's and "
            "worker's PYTHONPATH, with its own viewer bundle), on the dependencies of the "
            "running installation",
        ),
    ] = None,
    reload: Annotated[
        bool,
        typer.Option(
            "--reload",
            help="Restart the API and the worker when a .py file of the code changes "
            "(native file events, needs watchfiles). Off by default.",
        ),
    ] = False,
    base_url: Annotated[
        str | None,
        typer.Option(
            "--base-url",
            help="URL path the app is served under, behind a proxy. Detected on "
            "JupyterHub, code-server and Codespaces; '' for none.",
        ),
    ] = None,
    # Moved to `depictio ingest --server local`: parsed only to say so.
    template: Annotated[str | None, typer.Option("--template", hidden=True)] = None,
    data_root: Annotated[str | None, typer.Option("--data-root", hidden=True)] = None,
    project_name: Annotated[str | None, typer.Option("--project-name", hidden=True)] = None,
    variables: Annotated[list[str] | None, typer.Option("--var", hidden=True)] = None,
):
    """Start MongoDB, Redis, SeaweedFS, the API and the worker on this machine.

    Run from a source checkout, it first builds the viewer when its sources changed
    since the last build (this needs pnpm).

    Then add data with: depictio ingest <results dir> --server local
    """
    if template is not None or data_root is not None or project_name is not None or variables:
        flags = _up_flags(examples, template, port, screenshots, open_browser, data_root_allow)
        _moved_to_ingest(template, data_root, project_name, variables, flags)
    seed = parse_examples(examples)
    # Before the home is created and locked: the lock needs POSIX too.
    try:
        check_platform_supported()
    except LocalStackError as exc:
        _fail(str(exc))
    paths = _paths()
    try:
        data_roots = local_data_roots(paths, data_root_allow or [])
    except LocalStackError as exc:
        raise typer.BadParameter(str(exc), param_hint="--data-root-allow") from exc
    code = _check_code(code, reload)
    _prepare_home(paths)
    try:
        lock = lock_for_startup(paths)
    except LocalStackError as exc:
        _fail(str(exc))
    with lock:
        state = _start_or_reuse(paths, port, seed, screenshots, data_roots, code, reload, base_url)
    present = _wait_for_examples(paths, state, seed.split(",") if examples else [])
    _print_summary(paths, state, present)
    if open_browser:
        _open_dashboards(state)


def _check_code(code: Path | None, reload: bool) -> Path | None:
    """--code resolved and checked (a usage error otherwise), and --reload refused
    without watchfiles or without a source checkout to watch."""
    if code is not None:
        try:
            code = check_code_checkout(code)
        except LocalStackError as exc:
            raise typer.BadParameter(str(exc), param_hint="--code") from exc
        if note := code_version_note(code):
            _warn(note)
    if reload:
        from depictio.cli.cli.local_reload import INSTALL_HINT, watchfiles_available

        if not watchfiles_available():
            _fail(INSTALL_HINT)
        # Without --code, the running package is watched: only a checkout has a
        # pyproject.toml next to it (a wheel's sits in site-packages).
        running = code_root()
        if code is None and not (running and (Path(running) / "pyproject.toml").is_file()):
            _fail(
                "--reload watches a source checkout, and depictio runs from an installed "
                "package: pass the checkout with --code <clone or worktree>"
            )
    return code


@app.command("open")
def open_cmd():
    """Open the dashboards page of the running local server in a browser."""
    paths = _paths()
    state = _load_state(paths)
    running = running_status(paths, state) if state is not None else {}
    if state is None or not any(running.values()):
        _fail("Depictio local is not running. Start it with: depictio local up")
    stopped = [name for name, alive in running.items() if not alive]
    partly = f"Depictio local is partly running ({_join(stopped)} stopped): run depictio local up"
    if not api_healthy(state.api_port):
        _fail(
            partly
            if stopped
            else f"The Depictio API at {state.url} is not responding (see "
            f"{paths.logs / 'api.log'}): run depictio local down, then depictio local up"
        )
    if stopped:
        _warn(partly)
    _open_dashboards(state, announce=True)


@app.command()
def down():
    """Stop every process started by `depictio local up`."""
    paths = _paths()
    try:
        stopped = stop_all(paths, log=_info)
    except LocalStackError as exc:
        _fail(str(exc))
    if stopped:
        rich_print_checked_statement("Depictio local server stopped", "success")
    else:
        _info("Depictio local is not running.")


@app.command()
def status():
    """Show which local processes are running and whether the API answers.

    Exits with 0 when every process runs and the API answers, 1 otherwise.
    """
    paths = _paths()
    state = _load_state(paths)
    if state is None:
        _info("Depictio local is not running. Start it with: depictio local up")
        raise typer.Exit(code=1)
    processes = running_status(paths, state)
    # One line per process, its name, state and port in aligned columns.
    width = max(len(name) for name in processes)
    for name, alive in processes.items():
        port = f"port {state.ports[name]}" if name in state.ports else ""
        rich_print_checked_statement(
            f"{name.ljust(width)}  {'running' if alive else 'stopped'}  {port}".rstrip(),
            "success" if alive else "error",
        )
    healthy = api_healthy(state.api_port)
    rich_print_checked_statement(
        f"API at {escape(state.url)} {'is reachable' if healthy else 'is not reachable'}",
        "success" if healthy else "error",
    )
    rows = [("Dashboards", state.dashboards_url), ("Logs", str(Path(state.home) / "logs"))]
    if state.code_path:
        rows.append(("Code", state.code_path + (" (reload on change)" if state.reload else "")))
    _print_rows(rows)
    if not (healthy and all(processes.values())):
        raise typer.Exit(code=1)


@app.command()
def wipe(
    yes: Annotated[bool, typer.Option("--yes", help="Do not ask for confirmation")] = False,
):
    """Stop the server and delete all local data (downloaded binaries are kept)."""
    paths = _paths()
    if not paths.has_data():
        _info(f"Nothing to delete under {paths.home}")
        return
    if not is_local_home(paths.home):
        _fail(
            f"{paths.home} is not a Depictio local home (it has no {HOME_MARKER}): "
            "nothing deleted. Check DEPICTIO_LOCAL_HOME"
        )
    if not yes and not typer.confirm(f"Delete all Depictio data under {paths.home}?"):
        # Piped answers are not echoed: end the prompt's line.
        typer.echo("Cancelled.")
        return
    # Locked after the prompt, so an `up` is not refused while it waits for an answer.
    try:
        with lock_for_startup(paths, "wipe"):
            stop_all(paths, log=_info)
            reset(paths)
    except LocalStackError as exc:
        _fail(str(exc))
    rich_print_checked_statement("Local data deleted", "success")


_RootOption = Annotated[
    Path | None,
    typer.Option("--root", help="Folder holding the homes (default: ~/.depictio)"),
]


def _homes_root(root: Path | None) -> Path:
    return root.expanduser().resolve() if root else local_homes.default_homes_root()


def _when(timestamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp))


def _tilde(path: str) -> str:
    home = str(Path.home())
    return "~" + path[len(home) :] if path == home or path.startswith(home + os.sep) else path


def _running_label(running: bool | None) -> str:
    return {True: "yes", False: "no", None: "unknown"}[running]


@app.command("list")
def list_cmd(
    root: _RootOption = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON")] = False,
):
    """List the local homes (~/.depictio/local*): port, running, size, last used."""
    from rich.table import Table

    homes = local_homes.list_homes(_homes_root(root))
    if as_json:
        typer.echo(local_homes.as_json(homes))
        return
    if not homes:
        _info(f"No local homes under {_homes_root(root)}")
        return
    table = Table("Home", "API port", "Running", "Size", "Last used", "Code", "Reload")
    for h in homes:
        table.add_row(
            escape(h.path),
            str(h.api_port or "-"),
            _running_label(h.running),
            local_homes.human_size(h.size_bytes),
            _when(h.last_used),
            escape(_tilde(h.code_path)) if h.code_path else "-",
            "yes" if h.reload else "no",
        )
    console.print(table)
    total = sum(h.size_bytes for h in homes)
    _info(f"{len(homes)} homes, {local_homes.human_size(total)}")


@app.command()
def prune(
    older_than: Annotated[
        str, typer.Option("--older-than", help="Unused for longer than this: 14d, 12h")
    ] = "14d",
    root: _RootOption = None,
    yes: Annotated[bool, typer.Option("--yes", help="Delete (default: dry run)")] = False,
    legacy_env: Annotated[
        bool,
        typer.Option(
            "--legacy-env",
            help="Instead, delete the per-home env/ folders of stopped homes: "
            "every home now shares one services env",
        ),
    ] = False,
):
    """Delete stopped local homes unused for longer than --older-than.

    A dry run unless --yes. A running home, or one whose state cannot be read, is kept.
    """
    if legacy_env:
        _prune_legacy_envs(_homes_root(root), yes)
        return
    try:
        age = local_homes.parse_age(older_than)
    except ValueError as exc:
        _fail(str(exc))
    base = _homes_root(root)
    candidates = local_homes.prune_candidates(base, age)
    if not candidates:
        _info(f"No stopped home under {base} unused for more than {older_than}")
        return
    for h in candidates:
        _info(
            f"{'Deleting' if yes else 'Would delete'} {h.path} "
            f"({local_homes.human_size(h.size_bytes)}, last used {_when(h.last_used)})"
        )
        if yes:
            try:
                local_homes.remove_home(base, h)
            except (LocalStackError, OSError) as exc:
                _warn(str(exc))
    total = local_homes.human_size(sum(h.size_bytes for h in candidates))
    if yes:
        rich_print_checked_statement(f"Pruned {len(candidates)} homes ({total})", "success")
    else:
        _info(f"{len(candidates)} homes, {total}. Run again with --yes to delete them")


@app.command("clone")
def clone_cmd(
    source: Annotated[Path, typer.Argument(help="The local home to copy; it must be stopped")],
    target: Annotated[Path, typer.Argument(help="A new or empty folder for the copy")],
):
    """Fork an ingested local home without ingesting again.

    Copies the database, object store, keys, secrets and CLI configuration,
    copy-on-write where the filesystem can (APFS, btrfs, XFS), else as a plain copy.
    Logs, caches, the downloaded binaries and the recorded ports are left out: the
    first `up` of the copy picks its own ports and rewrites its CLI configuration.

    The copy shares the source's admin password, S3 password, token signing keys and
    tokens: a token works on both, and revoking it on one leaves it valid on the other.
    """
    try:
        result = clone_home(source, target, log=_info)
    except (LocalStackError, OSError) as exc:
        _fail(str(exc))
    how = "copy-on-write" if result.copy_on_write else "full copy"
    rich_print_checked_statement(
        f"Cloned {escape(str(result.source))} to {escape(str(result.target))} ({how})",
        "success",
    )
    _print_rows(
        [("Start it", f"DEPICTIO_LOCAL_HOME={shlex.quote(str(result.target))} depictio local up")],
        value_style="cyan",
    )


def _prune_legacy_envs(base: Path, yes: bool) -> None:
    candidates = local_homes.legacy_env_candidates(base)
    if not candidates:
        _info(f"No stopped home under {base} has its own env/")
        return
    for env, size in candidates:
        _info(f"{'Deleting' if yes else 'Would delete'} {env} ({local_homes.human_size(size)})")
        if yes:
            try:
                local_homes.remove_legacy_env(base, env)
            except (LocalStackError, OSError) as exc:
                _warn(str(exc))
    total = local_homes.human_size(sum(size for _env, size in candidates))
    if yes:
        rich_print_checked_statement(f"Removed {len(candidates)} legacy envs ({total})", "success")
    else:
        _info(f"{len(candidates)} legacy envs, {total}. Run again with --yes to delete them")


@app.command("export")
def export_cmd(
    ctx: typer.Context,
    out: Annotated[
        Path,
        typer.Option("--out", help="Directory to create for the Docker Compose stack"),
    ] = Path("depictio-docker"),
):
    """Copy the local server's data into a directory Docker Compose runs as is.

    A running local server is stopped first, so the copy is consistent. Formerly
    `export-compose`.
    """
    note_if_called_as(ctx, "local export-compose", "local export")
    paths = _paths()
    out = out.resolve()
    try:
        export_compose(paths, out, log=_info)
    except LocalStackError as exc:
        _fail(str(exc))
    rich_print_checked_statement(f"Exported to {escape(str(out))}", "success")
    _print_rows(
        [
            ("Start it", f"cd {shlex.quote(str(out))} && docker compose up -d"),
            ("Then open", "http://localhost:5080"),
        ],
        value_style="cyan",
    )


# The 1.12.0b1 name, still accepted.
app.command("export-compose", hidden=True)(export_cmd)


# `depictio local cache list|prune` (#1502), in its own module.
from depictio.cli.cli.commands.local_cache import app as _cache_app  # noqa: E402

app.add_typer(_cache_app, name="cache")

# `depictio local dev [WORKTREE]` (#1502): a worktree's own home, cloned and started.
from depictio.cli.cli.commands.local_dev import dev as _dev  # noqa: E402

app.command("dev")(_dev)
