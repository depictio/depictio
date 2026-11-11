"""Show a run trace in the terminal: one row per step, with its checks and agents.

The full trace (each step's purpose, who decided, every agent call with its
prompt and answer, the fiche of every tile) is read in Depictio, on the
project's Construction tab.
"""

from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.table import Table

from depictio.cli.cli.utils.compose_trace import RUN_TRACE_FILE
from depictio.models.models.run_trace import RunTrace

_ICON = {"ok": "[green]✓[/green]", "warn": "[yellow]⚠[/yellow]", "fail": "[red]✗[/red]"}
_ICON.update({"skipped": "[dim]·[/dim]"})


def read_trace(source: str | Path) -> RunTrace | None:
    path = Path(source)
    if path.is_dir():
        path = path / RUN_TRACE_FILE
    if not path.exists():
        return None
    return RunTrace.from_yaml(path.read_text())


def steps_table(trace: RunTrace) -> Table:
    table = Table(title="How the dashboard was built", show_lines=False, title_justify="left")
    for name, kw in (
        ("", {"width": 2}),
        ("Step", {}),
        ("What happened", {"overflow": "fold"}),
        ("Checks", {"justify": "right"}),
        ("Agents", {"justify": "right"}),
        ("Cost", {"justify": "right"}),
    ):
        table.add_column(name, **kw)
    for s in trace.steps:
        passed = sum(c.passed for c in s.checks)
        failed = [c.name for c in s.checks if not c.passed]
        calls = len(s.calls)
        kept = sum(c.outcome in ("kept", "partly_kept") for c in s.calls)
        summary = s.summary + (f"\n[yellow]{'; '.join(failed)}[/yellow]" if failed else "")
        table.add_row(
            _ICON.get(s.status, "?"),
            s.step.replace("_", " "),
            summary,
            f"{passed}/{len(s.checks)}" if s.checks else "",
            f"{kept}/{calls} kept" if calls else "",
            f"{s.cost_usd():.3f} $" if s.cost_usd() else "",
        )
    return table


def print_trace(
    trace: RunTrace, report: Path | None = None, console: Console | None = None
) -> None:
    out = console or Console()
    out.print(steps_table(trace))
    if report is not None:
        out.print(f"Report: [link=file://{report}]{report}[/link]")
