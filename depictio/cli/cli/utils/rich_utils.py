from __future__ import annotations

import json
import logging
import sys
from collections import defaultdict
from io import StringIO
from typing import TYPE_CHECKING, Optional

from pydantic import validate_call
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

# Every command imports this module for its status lines, so it imports neither
# polars nor the models (beanie, pymongo) itself: they are named here in annotations
# only, and imported where they are used.
if TYPE_CHECKING:
    import polars as pl

    from depictio.models.models.workflows import Workflow, WorkflowRun

# Single shared console for the whole CLI. Everything routes through this so
# styling/width stays consistent and we never shadow the builtin ``print``.
# No ``force_terminal``: the console auto-detects a TTY, so interactive runs are
# coloured while piped/redirected output (CI greps, ``| jq``, scripts) stays
# plain — forcing ANSI here would inject escape codes into machine-parsed JSON.
console = Console()
# Stable reference for helpers whose ``console`` parameter shadows the global.
_DEFAULT_CONSOLE = console
# For notices about the CLI itself, kept out of the output a script reads.
err_console = Console(stderr=True)


# Symbol, symbol style and message style of each status line. One-cell glyphs rather
# than emoji: emoji widths vary between terminals, which misaligned consecutive lines.
_STATUS_STYLES = {
    "success": ("✓", "bold green", ""),
    "error": ("✗", "bold red", "red"),
    "warning": ("!", "bold yellow", "yellow"),
    "info": ("•", "bold blue", ""),
    "loading": ("…", "bold yellow", ""),
}
# The symbols where the console's encoding has no room for the glyphs above
# (PYTHONIOENCODING=ascii, a Latin-1 locale): writing those would raise.
_ASCII_SYMBOLS = {"success": "v", "error": "x", "warning": "!", "info": "*", "loading": "..."}


def _encodable(text: str, encoding: str) -> bool:
    try:
        text.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


# Modes that report progress rather than a problem.
_PROGRESS_MODES = frozenset({"success", "info", "loading"})


def _redirected_logger(target: Console) -> logging.Logger | None:
    """The logger a Celery worker has put behind stdout, else None.

    A worker replaces ``sys.stdout`` with a ``LoggingProxy`` that logs every write
    at WARNING (``worker_redirect_stdouts_level``), so a progress line printed
    there lands in the worker's log as a warning. Duck-typed on the proxy's
    ``logger`` attribute: this module does not import celery.
    """
    candidate = getattr(target.file, "logger", None)
    return candidate if isinstance(candidate, logging.Logger) else None


def _print_status(statement: str, mode: str, target: Optional[Console] = None) -> None:
    # Looked up at each call, as tests swap the module's console for their own.
    target = target or console
    symbol, symbol_style, text_style = _STATUS_STYLES[mode]
    if not _encodable(symbol, target.encoding):
        symbol = _ASCII_SYMBOLS[mode]
    # Not highlighted: the highlighter returns a new Text without the message's style,
    # so an error would lose its red, and it would bold every bracket in it.
    text = target.render_str(statement, style=text_style, highlight=False)
    if not _encodable(text.plain, target.encoding):
        # One '?' per character the encoding lacks, so the styles still line up.
        text.plain = text.plain.encode(target.encoding, "replace").decode(target.encoding)
    # Never wrapped here, so a path or a command in the message copies and greps
    # intact, as in _print_rows: the terminal wraps a long line. A line the message
    # breaks itself continues under its text rather than under the symbol.
    if mode in _PROGRESS_MODES and (redirected := _redirected_logger(target)) is not None:
        # In a worker: the same line, logged at INFO instead of WARNING. Terminal
        # output of the CLI is not affected (stdout is not a LoggingProxy there).
        for line in text.split("\n", allow_blank=True):
            redirected.info(f"{symbol} {line.plain}".rstrip())
        return
    for i, line in enumerate(text.split("\n", allow_blank=True)):
        prefix = Text(symbol, style=symbol_style) if i == 0 else Text(" " * len(symbol))
        row = Text.assemble(prefix, " ", line)
        row.rstrip()
        target.print(row, soft_wrap=True)


@validate_call
def handle_error(message: str, exit: bool = False):
    """Print an error message and raise a ValueError."""
    _print_status(message, "error")
    if exit:
        sys.exit()


@validate_call
def rich_print_command_usage(command: str):
    """
    Print the command usage in a styled panel.
    """
    console.print(
        Panel.fit(
            f"[bold magenta]{command}[/]",
            title="[cyan]Command Used[/]",
            border_style="bright_blue",
            title_align="center",
        )
    )


@validate_call
def rich_print_section_separator(title: str):
    """
    Print a section separator.
    """
    # get number of characters in title to determine length of separator
    console.print(
        Panel.fit(
            f"[bold magenta]{title}[/]",
            # title="[cyan]Section Separator[/]",
            border_style="bright_blue",
            title_align="center",
        )
    )


@validate_call
# json can be a dict or a list of dicts
def rich_print_json(statement: str, json_obj: dict | list[dict]):
    """
    Pretty print JSON object.
    """
    console.print(f"• [bold magenta]{statement}[/]")
    console.print_json(json.dumps(json_obj, indent=4))


@validate_call
def rich_print_checked_statement(
    statement: str, mode: str, exit: bool = False, stderr: bool = False
):
    """
    Print a status line: a symbol for ``mode`` (loading, success, error, info,
    warning), then ``statement``, which may hold Rich markup. On stderr with
    ``stderr``.
    """
    if mode not in _STATUS_STYLES:
        handle_error(f"Invalid mode: {mode}", exit=exit)
        return
    _print_status(statement, mode, err_console if stderr else None)


def render_records_table(
    records: list[dict],
    columns: Optional[list[str]] = None,
    title: Optional[str] = None,
    column_styles: Optional[dict[str, str]] = None,
) -> None:
    """Render a list of uniform dict records as a styled Rich table.

    A single reusable replacement for the hand-rolled ``Table`` construction
    duplicated across commands. ``columns`` selects/orders the fields to show
    (defaults to the keys of the first record); missing keys render empty.
    """
    if not records:
        console.print("[dim]No records to display.[/dim]")
        return
    cols = columns or list(records[0].keys())
    styles = column_styles or {}
    table = Table(title=title, box=box.ROUNDED, show_header=True, header_style="bold magenta")
    for col in cols:
        table.add_column(col, style=styles.get(col, "cyan"))
    for record in records:
        table.add_row(*[str(record.get(col, "")) for col in cols])
    console.print(table)


def print_polars_with_rich(
    df: pl.DataFrame,
    title: Optional[str] = None,
    max_rows: int = 20,
    max_cols: int = 10,
    show_dtypes: bool = True,
    console: Optional[Console] = None,
) -> None:
    """
    Pretty print a Polars DataFrame using Rich.

    Args:
        df: Polars DataFrame to display
        title: Optional title for the table
        max_rows: Maximum number of rows to display
        max_cols: Maximum number of columns to display
        show_dtypes: Whether to show data types in column headers
        console: Rich Console instance (creates new one if None)
    """
    if console is None:
        console = _DEFAULT_CONSOLE

    console.print("\n")

    # Limit rows and columns for display
    display_df = df.head(max_rows)
    if len(df.columns) > max_cols:
        display_df = display_df.select(df.columns[:max_cols])
        truncated_cols = True
    else:
        truncated_cols = False

    # Create Rich table
    table = Table(
        title=title or f"Polars DataFrame ({df.shape[0]} rows × {df.shape[1]} columns)",
        box=box.ROUNDED,
        show_header=True,
        header_style="bold magenta",
        show_lines=True,
    )

    # Add columns with optional dtype information
    for col_name in display_df.columns:
        dtype = str(df[col_name].dtype)
        if show_dtypes:
            header = f"{col_name}\n[dim]({dtype})[/dim]"
        else:
            header = col_name
        table.add_column(header, justify="left", style="cyan", no_wrap=False)

    # Add truncated columns indicator
    if truncated_cols:
        table.add_column("...", style="dim", justify="center")

    # Add rows
    for row in display_df.iter_rows():
        # Convert each value to string, handling None values
        str_row = []
        for val in row:
            if val is None:
                str_row.append("[dim]null[/dim]")
            elif isinstance(val, float):
                str_row.append(f"{val:.4f}" if not (val != val) else "[dim]NaN[/dim]")  # Handle NaN
            else:
                str_row.append(str(val))

        if truncated_cols:
            str_row.append("...")

        table.add_row(*str_row)

    # Add truncated rows indicator
    if len(df) > max_rows:
        truncated_row = ["..." for _ in range(len(display_df.columns))]
        if truncated_cols:
            truncated_row.append("...")
        table.add_row(*truncated_row, style="dim")

    console.print(table)

    # Print summary info
    if len(df) > max_rows or truncated_cols:
        summary = f"Showing {min(max_rows, len(df))} of {len(df)} rows"
        if truncated_cols:
            summary += f", {max_cols} of {len(df.columns)} columns"
        console.print(f"\n[dim]{summary}[/dim]\n")


def print_polars_info_with_rich(
    df: pl.DataFrame, extended: bool = False, console: Optional[Console] = None
) -> None:
    """
    Print DataFrame info (like df.describe()) using Rich.
    """
    if console is None:
        console = _DEFAULT_CONSOLE

    # Create info table
    info_table = Table(box=box.SIMPLE, show_header=True, header_style="bold blue")

    info_table.add_column("Property", style="cyan")
    info_table.add_column("Value", style="green")

    info_table.add_row("Shape", f"{df.shape[0]} rows × {df.shape[1]} columns")
    info_table.add_row("Memory Usage", f"{df.estimated_size('mb'):.2f} MB")
    max_cols_display = 15
    if len(df.columns) > max_cols_display:
        cols_str = (
            "\t".join(df.columns[:max_cols_display])
            + f",\n... and {len(df.columns) - max_cols_display} more columns"
        )
    else:
        cols_str = "\t".join(df.columns)
    info_table.add_row("Columns", cols_str)

    console.print(info_table)

    if extended:
        # Create dtypes table
        dtype_table = Table(
            title="Column Data Types", box=box.SIMPLE, show_header=True, header_style="bold blue"
        )

        dtype_table.add_column("Column", style="cyan")
        dtype_table.add_column("Data Type", style="green")
        dtype_table.add_column("Null Count", style="yellow")

        for col in df.columns:
            null_count = df[col].null_count()
            dtype_table.add_row(col, str(df[col].dtype), str(null_count))

        console.print(dtype_table)


def print_polars_describe_with_rich(df: pl.DataFrame, console: Optional[Console] = None) -> None:
    """
    Print DataFrame description statistics using Rich.
    """
    if console is None:
        console = _DEFAULT_CONSOLE

    try:
        console.print("\n")
        desc_df = df.describe()
        print_polars_with_rich(
            desc_df, title="Descriptive Statistics", max_rows=50, show_dtypes=False, console=console
        )
    except Exception as e:
        console.print(f"[red]Error generating describe: {e}[/red]")


def print_polars_head_tail_with_rich(
    df: pl.DataFrame, n: int = 5, console: Optional[Console] = None
) -> None:
    """
    Print head and tail of DataFrame side by side using Rich.
    """
    if console is None:
        console = _DEFAULT_CONSOLE

    # Create layout with panels
    head_df = df.head(n)
    tail_df = df.tail(n)

    # Capture head table
    head_console = Console(file=StringIO(), width=60)
    print_polars_with_rich(
        head_df, title=f"Head ({n} rows)", console=head_console, show_dtypes=False
    )
    head_output = head_console.file.getvalue()  # type: ignore[unresolved-attribute]

    # Capture tail table
    tail_console = Console(file=StringIO(), width=60)
    print_polars_with_rich(
        tail_df, title=f"Tail ({n} rows)", console=tail_console, show_dtypes=False
    )
    tail_output = tail_console.file.getvalue()  # type: ignore[unresolved-attribute]

    # Print side by side using columns
    from rich.columns import Columns

    console.print(Columns([Panel(head_output, title="Head"), Panel(tail_output, title="Tail")]))


# Convenience function - monkey patch Polars DataFrame
def add_rich_display_to_polars():
    """
    Add rich display methods to Polars DataFrame.
    Call this once to enable df.rich_print() methods.
    """
    import polars as pl

    def rich_print(self, title=None, max_rows=20, max_cols=10, show_dtypes=True, console=None):
        print_polars_with_rich(
            self,
            title=title,
            max_rows=max_rows,
            max_cols=max_cols,
            show_dtypes=show_dtypes,
            console=console,
        )

    def rich_info(self, extended=False, console=None):
        print_polars_info_with_rich(self, extended=extended, console=console)

    def rich_describe(self, console=None):
        print_polars_describe_with_rich(self, console=console)

    def rich_head_tail(self, n=5, console=None):
        print_polars_head_tail_with_rich(self, n=n, console=console)

    # Add methods to Polars DataFrame
    pl.DataFrame.rich_print = rich_print  # type: ignore[unresolved-attribute]
    pl.DataFrame.rich_info = rich_info  # type: ignore[unresolved-attribute]
    pl.DataFrame.rich_describe = rich_describe  # type: ignore[unresolved-attribute]
    pl.DataFrame.rich_head_tail = rich_head_tail  # type: ignore[unresolved-attribute]


# # Example usage
# if __name__ == "__main__":
#     # Create sample data
#     df = pl.DataFrame({
#         "name": ["Alice", "Bob", "Charlie", "Diana", "Eve"],
#         "age": [25, 30, 35, 28, 32],
#         "salary": [50000.0, 60000.0, 70000.0, 55000.0, 65000.0],
#         "department": ["Engineering", "Marketing", "Engineering", "HR", "Marketing"],
#         "is_remote": [True, False, True, False, True]
#     })

#     console = Console()

#     # Method 1: Direct function calls
#     console.print("\n[bold blue]Method 1: Direct function calls[/bold blue]")
#     print_polars_with_rich(df, title="Employee Data")

#     console.print("\n" + "="*50 + "\n")
#     print_polars_info_with_rich(df)

#     console.print("\n" + "="*50 + "\n")
#     print_polars_describe_with_rich(df)

#     # Method 2: Monkey patched methods
#     console.print("\n[bold blue]Method 2: Monkey patched methods[/bold blue]")
#     add_rich_display_to_polars()

#     df.rich_print(title="Using Monkey Patch", max_rows=3)

#     console.print("\n" + "="*50 + "\n")
#     df.rich_info()

#     # Create larger dataset for demonstration
#     large_df = pl.DataFrame({
#         f"col_{i}": range(i, i + 100) for i in range(15)
#     })

#     console.print("\n[bold blue]Large DataFrame (truncated display)[/bold blue]")
#     large_df.rich_print(title="Large Dataset", max_rows=5, max_cols=5)


#: Numeric columns of the scan summary tables, as (header, stat key).
#:
#: Declared once because the same set is rendered five times per table (header,
#: per-DC row, run total, grand total, separator width) and across two tables.
#: Adding a counter is now a single edit here.
#:
#: ``New``/``Changed``/``Unchanged`` are grouped: they are the detection
#: outcomes. ``Skipped`` is retained because it is what pre-hash-detection scan
#: results recorded, and equals Unchanged + un-pushed Changed.
SCAN_SUMMARY_COLUMNS: tuple[tuple[str, str], ...] = (
    ("Total", "total_files"),
    ("New", "new_files"),
    ("Changed", "changed_files"),
    ("Unchanged", "unchanged_files"),
    ("Updated", "updated_files"),
    ("Missing", "missing_files"),
    ("Deleted", "deleted_files"),
    ("Skipped", "skipped_files"),
    ("Other", "other_failure_files"),
)

SCAN_SUMMARY_STAT_KEYS: tuple[str, ...] = tuple(key for _, key in SCAN_SUMMARY_COLUMNS)


def _scan_cells(stats: dict, template: str = "{}") -> list[str]:
    """Render one row's numeric cells in column order."""
    return [template.format(stats.get(key, 0)) for key in SCAN_SUMMARY_STAT_KEYS]


def _accumulate_scan_stats(totals: dict[str, int], stats: dict) -> None:
    for key in SCAN_SUMMARY_STAT_KEYS:
        totals[key] += stats.get(key, 0)


def rich_print_summary_scan_table_enhanced(
    runs: list[WorkflowRun], workflow: Workflow, show_totals: bool = True
) -> None:
    console.print("\n")

    # Debug: Check what we received
    # console.print(f"[dim]Debug: Processing {len(runs)} runs[/dim]")

    # for run in runs:
    #     # console.print(
    #     #     f"[dim]Debug: Run {run.run_tag} has {len(run.scan_results)} scan results[/dim]"
    #     # )
    #     if run.scan_results:
    #         latest_scan = run.scan_results[-1]
    #         if hasattr(latest_scan, "dc_stats") and latest_scan.dc_stats:
    #             # console.print(
    #             #     f"[dim]Debug: Run {run.run_tag} has dc_stats: {list(latest_scan.dc_stats.keys())}[/dim]"
    #             # )
    #         else:
    #             console.print(f"[dim]Debug: Run {run.run_tag} has NO dc_stats or it's empty[/dim]")

    # Create the table
    table = Table(
        title="Workflow Runs Files Scan Results Stats Summary (by Data Collection)",
        box=box.ROUNDED,
        show_lines=True,
    )

    # Define columns
    table.add_column("Run Tag", style="cyan", justify="left", min_width=15)
    table.add_column("Data Collection", style="yellow", justify="left", min_width=18)
    for header, _ in SCAN_SUMMARY_COLUMNS:
        table.add_column(header, justify="center", min_width=7)

    # Track totals
    grand_totals = dict.fromkeys(SCAN_SUMMARY_STAT_KEYS, 0)

    # Check if any runs have dc_stats data
    has_dc_stats = any(
        run.scan_results
        and hasattr(run.scan_results[-1], "dc_stats")
        and run.scan_results[-1].dc_stats
        and len(run.scan_results[-1].dc_stats) > 0
        for run in runs
    )

    # If no dc_stats found, create empty data for all data collections in workflow
    if not has_dc_stats and workflow and hasattr(workflow, "data_collections"):
        for dc in workflow.data_collections:
            table.add_row(
                "[dim]No scan data[/dim]",
                f"[yellow]{dc.data_collection_tag}[/yellow]",
                *_scan_cells({}),
            )

        console.print(table)
        console.print(
            "[dim]No scan results found. Showing data collections with zero counts.[/dim]"
        )
        return

    # Populate table
    for run_idx, run in enumerate(runs):
        if not run.scan_results:
            continue

        scan_results = run.scan_results[-1]

        # Check if we have per-data-collection stats
        if (
            hasattr(scan_results, "dc_stats")
            and scan_results.dc_stats
            and len(scan_results.dc_stats) > 0
        ):
            # console.print(f"[dim]Debug: Displaying dc_stats for run {run.run_tag}[/dim]")

            # Show breakdown by data collection
            first_row = True
            run_totals = {key: 0 for key in grand_totals.keys()}

            for dc_tag, stats in scan_results.dc_stats.items():
                # Only show run tag in the first row for this run
                run_tag_display = f"[bold]{run.run_tag}[/bold]" if first_row else ""
                first_row = False

                table.add_row(
                    run_tag_display,
                    f"[yellow]{dc_tag}[/yellow]",
                    *_scan_cells(stats),
                )

                # Update totals
                _accumulate_scan_stats(run_totals, stats)
                _accumulate_scan_stats(grand_totals, stats)

            # Add run total if multiple data collections
            if show_totals and len(scan_results.dc_stats) > 1:
                table.add_row(
                    "",
                    "[dim italic]Run Total[/dim italic]",
                    *_scan_cells(run_totals, "[bold]{}[/bold]"),
                    style="dim",
                )
        else:
            console.print(
                f"[dim]Debug: Using fallback aggregated stats for run {run.run_tag}[/dim]"
            )

            # Fallback to aggregated stats
            stats = scan_results.stats
            table.add_row(
                f"[bold]{run.run_tag}[/bold]",
                "[dim]aggregated[/dim]",
                *_scan_cells(stats),
            )

            # Update grand totals
            _accumulate_scan_stats(grand_totals, stats)

        # Add separator between runs
        if run_idx < len(runs) - 1:
            table.add_row(*([""] * (2 + len(SCAN_SUMMARY_COLUMNS))), style="dim", end_section=True)

    # Add grand total row
    if show_totals and len(runs) > 1:
        table.add_section()
        table.add_row(
            "[bold blue]TOTAL[/bold blue]",
            "[bold blue]All Collections[/bold blue]",
            *_scan_cells(grand_totals, "[bold blue]{}[/bold blue]"),
        )

    console.print(table)


def rich_print_summary_scan_table_by_dc(runs: list[WorkflowRun]) -> None:
    console.print("\n")

    # Collect all data collections and their stats across runs
    dc_data: dict[str, list[tuple[str, dict]]] = defaultdict(list)

    for run in runs:
        if not run.scan_results:
            continue

        scan_results = run.scan_results[-1]

        if hasattr(scan_results, "dc_stats") and scan_results.dc_stats:
            for dc_tag, stats in scan_results.dc_stats.items():
                if dc_tag not in dc_data:
                    dc_data[dc_tag] = []
                dc_data[dc_tag].append((run.run_tag, stats))

    # Create table grouped by data collection
    table = Table(
        title="Workflow Runs Files Scan Results (Grouped by Data Collection)",
        box=box.ROUNDED,
        show_lines=True,
    )

    table.add_column("Data Collection", style="yellow", justify="left", min_width=18)
    table.add_column("Run Tag", style="cyan", justify="left", min_width=15)
    for header, _ in SCAN_SUMMARY_COLUMNS:
        table.add_column(header, justify="center")

    for dc_idx, (dc_tag, run_data) in enumerate(dc_data.items()):
        first_row = True
        dc_totals = dict.fromkeys(SCAN_SUMMARY_STAT_KEYS, 0)

        for run_tag, stats in run_data:
            # Only show DC tag in first row
            dc_display = f"[bold yellow]{dc_tag}[/bold yellow]" if first_row else ""
            first_row = False

            table.add_row(dc_display, run_tag, *_scan_cells(stats))

            # Update DC totals
            _accumulate_scan_stats(dc_totals, stats)

        # Add DC summary row
        if len(run_data) > 1:
            table.add_row(
                "",
                "[dim italic]DC Total[/dim italic]",
                *_scan_cells(dc_totals, "[bold]{}[/bold]"),
                style="dim",
            )

        # Add separator between data collections
        if dc_idx < len(dc_data) - 1:
            table.add_section()

    console.print(table)


def rich_print_data_collection_light(runs: list[WorkflowRun], workflow: Workflow) -> None:
    """
    Print both simple and detailed data collection summaries.

    Args:
        runs: List of WorkflowRun objects with dc_stats
    """

    # Aggregate all stats by data collection
    dc_detailed: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "total_files": 0,
            "new_files": 0,
            "updated_files": 0,
            "skipped_files": 0,
            "other_failure_files": 0,
        }
    )

    for run in runs:
        if hasattr(run, "_dc_stats_for_display") and run._dc_stats_for_display:
            for dc_tag, stats in run._dc_stats_for_display.items():
                for key in dc_detailed[dc_tag].keys():
                    dc_detailed[dc_tag][key] += stats.get(key, 0)

    if not dc_detailed:
        # console.print("[yellow]No data collection statistics found[/yellow]")
        # return
        # Set a default empty state
        dc_detailed = {
            dc.data_collection_tag: {
                "total_files": 0,
                "new_files": 0,
                "updated_files": 0,
                "skipped_files": 0,
                "other_failure_files": 0,
            }
            for dc in workflow.data_collections
        }

    console.print("\n")

    # ============= SIMPLE SUMMARY TABLE =============
    simple_table = Table(
        title="Data Collection Files Summary",
        show_header=True,
        header_style="bold blue",
        border_style="blue",
    )

    simple_table.add_column("Data Collection", style="cyan", justify="left", min_width=20)
    simple_table.add_column("Total Files", style="green", justify="center", min_width=12)

    # Add data collection rows (sorted alphabetically)
    total_files = 0
    for dc_tag in sorted(dc_detailed.keys()):
        file_count = dc_detailed[dc_tag]["total_files"]
        total_files += file_count
        simple_table.add_row(dc_tag, str(file_count))

    # Add separator and total row
    if len(dc_detailed) > 1:
        simple_table.add_section()
        simple_table.add_row("[bold]TOTAL[/bold]", f"[bold]{total_files}[/bold]")

    console.print(simple_table)
    console.print(
        f"[dim]Summary: {len(dc_detailed)} data collections, {total_files} total files processed[/dim]"
    )

    console.print("\n")


def rich_print_multiqc_processing_summary(
    processed_files: int,
    total_samples: int,
    total_modules: int,
    plots_info: dict,
    file_paths: list[str],
    data_collection_tag: str,
) -> None:
    """
    Print a rich table summarizing MultiQC processing results.

    Args:
        processed_files: Number of MultiQC files processed
        total_samples: Total number of samples found across all files
        total_modules: Total number of modules found
        plots_info: Dictionary of plot information by module
        file_paths: List of processed file paths
        data_collection_tag: Name of the data collection
    """
    # Create summary table
    summary_table = Table(
        title=f"MultiQC Processing Summary - {data_collection_tag}",
        show_header=True,
        header_style="bold blue",
        border_style="blue",
        box=box.ROUNDED,
        show_lines=True,
    )

    summary_table.add_column("Metric", style="cyan", justify="left", min_width=20)
    summary_table.add_column("Value", style="green", justify="center", min_width=15)
    summary_table.add_column("Details", style="yellow", justify="left", min_width=30)

    # Add summary rows
    summary_table.add_row(
        "Files Processed",
        str(processed_files),
        f"{processed_files} MultiQC parquet file{'s' if processed_files != 1 else ''}",
    )

    summary_table.add_row("Total Samples", str(total_samples), "Unique samples across all files")

    summary_table.add_row("Total Modules", str(total_modules), "QC modules detected")

    # Count total plots
    total_plots = 0
    module_details = []
    if plots_info:
        for module, plots in plots_info.items():
            if isinstance(plots, list):
                plot_count = len(plots)
                total_plots += plot_count
                module_details.append(f"{module}: {plot_count} plots")
            elif isinstance(plots, dict):
                # Handle nested plot structures
                plot_count = sum(len(v) if isinstance(v, list) else 1 for v in plots.values())
                total_plots += plot_count
                module_details.append(f"{module}: {plot_count} plots")

    summary_table.add_row(
        "Total Plots",
        str(total_plots),
        "; ".join(module_details) if module_details else "No plot details available",
    )

    console.print(summary_table)

    # Create files table if there are multiple files
    if processed_files > 1:
        console.print("\n")
        files_table = Table(
            title="Processed Files Details",
            show_header=True,
            header_style="bold magenta",
            border_style="magenta",
            box=box.SIMPLE,
        )

        files_table.add_column("#", style="dim", justify="center", min_width=3)
        files_table.add_column("File Path", style="cyan", justify="left")
        files_table.add_column("Size", style="green", justify="right", min_width=10)

        for i, file_path in enumerate(file_paths, 1):
            try:
                from pathlib import Path

                file_size = Path(file_path).stat().st_size
                size_str = (
                    f"{file_size:,} B"
                    if file_size < 1024 * 1024
                    else f"{file_size / (1024 * 1024):.1f} MB"
                )
            except Exception:
                size_str = "Unknown"

            # Truncate long paths for display
            display_path = file_path
            if len(display_path) > 80:
                display_path = "..." + display_path[-77:]

            files_table.add_row(str(i), display_path, size_str)

        console.print(files_table)

    console.print("\n")
