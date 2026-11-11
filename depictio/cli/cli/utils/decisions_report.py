"""Print the decisions an automatic run took: who answered, how sure, which to review.

Shared by ``depictio template create|update|decisions`` and ``depictio ingest``.
"""

from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.table import Table

from depictio.models.models.decisions import DecisionLog

ANSWER_WIDTH = 60
BY_ORDER = ("rule", "jev", "llm", "default", "user")


def decisions_by(log: DecisionLog) -> dict[str, int]:
    """How many decisions each source took, in a stable order (sources with none left out)."""
    counts: dict[str, int] = {}
    for source in BY_ORDER:
        n = sum(1 for d in log.decisions if d.by == source)
        if n:
            counts[source] = n
    return counts


def _short(text: str, width: int = ANSWER_WIDTH) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"


def decisions_table(log_rows, title: str) -> Table:
    table = Table(title=title, show_lines=False)
    for name in ("Step", "Subject", "Answer", "By", "Confidence"):
        table.add_column(name, overflow="fold")
    for d in log_rows:
        confidence = "-" if d.confidence is None else f"{d.confidence:.2f}"
        table.add_row(d.step, _short(d.subject, 40), _short(d.answer), d.by, confidence)
    return table


def print_decisions(
    log: DecisionLog, *, all_decisions: bool = False, console: Console | None = None
) -> None:
    """The counts by source, then the decisions: only those to review, or all of them.

    "To review" are the uncertain model answers and the fallbacks
    (``Decision.needs_review``).
    """
    if console is None:
        from depictio.cli.cli.utils.rich_utils import console as default_console

        console = default_console
    if not log.decisions:
        console.print("No decisions recorded.", highlight=False)
        return
    counts = ", ".join(f"{n} by {source}" for source, n in decisions_by(log).items())
    cost = log.cost_usd()
    cost_text = f", ${cost:.4f}" if cost else ""
    console.print(f"Decisions: {len(log.decisions)} ({counts}{cost_text})", highlight=False)
    review = log.to_review()
    if all_decisions:
        console.print(decisions_table(log.decisions, "Decisions"))
        if review:
            console.print(f"{len(review)} to review (a fallback or an uncertain answer).")
        return
    if review:
        console.print(decisions_table(review, f"To review ({len(review)})"))
    else:
        console.print("Nothing to review.", highlight=False)


def read_decisions(path: str | Path) -> DecisionLog:
    """The log in ``decisions.yaml``, or in the template directory holding it.

    An empty log when the file does not exist. Raises ``ValueError`` on a file
    that is not a decision log.
    """
    target = Path(path)
    if target.is_dir():
        target = target / "decisions.yaml"
    if not target.is_file():
        return DecisionLog()
    try:
        return DecisionLog.from_yaml(target.read_text())
    except Exception as e:  # yaml or pydantic validation
        raise ValueError(f"{target} is not a decision log: {e}") from e


def write_decisions(template_dir: str | Path, log: DecisionLog) -> Path:
    path = Path(template_dir) / "decisions.yaml"
    path.write_text(log.to_yaml())
    return path
