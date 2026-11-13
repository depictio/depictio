"""Which MultiQC plots a composed MultiQC tab shows open, and in which section.

A run's MultiQC report holds every plot of every module (48 on an nf-core/rnaseq
megatest). Laid out flat, the tab is a wall a reader scrolls past. The reference
templates keep 13 to 16 plots open, in a few named sections, the headline plot of
each module first. The rule here does the same from the report alone, without
knowing the pipeline:

1. ``Overview``: the first plot of each module (MultiQC lists a module's summary
   plot first: FastQC sequence counts, STAR summary, samtools percent mapped),
   modules in pipeline-stage order; past :data:`MAX_OVERVIEW`, a module's first
   plot goes to its stage section.
2. One section per stage for the modules' next plots, until :data:`MAX_OPEN`.
3. ``More MultiQC plots``, collapsed: everything else, one click away.

Plots that rarely carry a verdict on their own (:data:`MINOR_PLOTS`) stay in the
folded section. A module run twice (``fastqc_raw``
and ``fastqc_trimmed``) shows the same plot once open, the first run's.

Pure function: the composer passes the report's plots and lays the result out.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

#: Open plots at most. The reference nf-core templates keep 13 (sarek) to 16
#: (rnaseq) MultiQC plots open; above that the tab reads as the raw report.
MAX_OPEN = 16
#: Headline plots at most in the overview section, so it stays one screen.
MAX_OVERVIEW = 10

OVERVIEW = "Overview"
MORE = "More MultiQC plots"

#: Plots that refine another plot of their module rather than answer a question:
#: they go to the folded section first.
MINOR_PLOTS: tuple[str, ...] = (
    "per base n content",
    "top overrepresented sequences",
    "overrepresented sequences",
    "sequence length distribution",
    "per sequence gc content",
    "percentage of total",
    "mapped reads per contig",
    "xy counts",
    "alignment scores",
    "junction saturation",
)

_VARIANT = re.compile(r"[_\- ](raw|trimmed|untrimmed|filtered|pre|post|before|after)$")


@dataclass(frozen=True)
class Plot:
    module: str
    plot: str
    stage: str


@dataclass(frozen=True)
class Placed:
    plot: Plot
    section: str
    #: The stage the section is styled after.
    stage: str


def _base(module: str) -> str:
    """``fastqc_raw`` and ``fastqc_trimmed`` are one tool run twice."""
    return _VARIANT.sub("", module.lower())


def _minor(plot: Plot) -> bool:
    name = plot.plot.lower()
    return any(m in name for m in MINOR_PLOTS)


def curate(
    plots: Sequence[Plot],
    *,
    stage_rank: Callable[[str], int],
    stage_label: Callable[[str], str],
    max_open: int = MAX_OPEN,
) -> list[Placed]:
    """Every plot placed in a section; the folded section last.

    ``plots`` come in report order. Sections come out in this order: overview,
    stage sections by ``stage_rank``, then the folded one.
    """
    modules: dict[str, list[Plot]] = {}
    for plot in plots:
        modules.setdefault(plot.module, []).append(plot)
    order = sorted(modules, key=lambda m: (stage_rank(modules[m][0].stage), list(modules).index(m)))

    open_: list[Placed] = []
    shown: set[tuple[str, str]] = set()  # (tool, plot name) already open
    queue = {m: [p for p in modules[m] if not _minor(p)] for m in order}

    def take(module: str) -> Plot | None:
        """The module's next plot not already open under another run of its tool."""
        while queue[module]:
            plot = queue[module].pop(0)
            key = (_base(plot.module), plot.plot.lower())
            if key not in shown:
                shown.add(key)
                return plot
        return None

    # 1. The headline plot of every module: the first ones in the overview, the
    # others under their stage, so no module is left without a plot open.
    for module in order:
        if len(open_) >= max_open:
            break
        plot = take(module)
        if plot is None:
            continue
        if sum(1 for p in open_ if p.section == OVERVIEW) < MAX_OVERVIEW:
            open_.append(Placed(plot, OVERVIEW, "qc"))
        else:
            open_.append(Placed(plot, stage_label(plot.stage), plot.stage))
    # 2. Then the next plot of each module, round by round, under its stage.
    progress = True
    while len(open_) < max_open and progress:
        progress = False
        for module in order:
            if len(open_) >= max_open:
                break
            plot = take(module)
            if plot is not None:
                open_.append(Placed(plot, stage_label(plot.stage), plot.stage))
                progress = True
    placed = {id(p.plot) for p in open_}
    folded = [p for p in plots if id(p) not in placed]

    staged = [p for p in open_ if p.section != OVERVIEW]
    staged.sort(key=lambda p: stage_rank(p.stage))
    overview = [p for p in open_ if p.section == OVERVIEW]
    rest = [Placed(p, MORE, "other") for p in folded]
    return overview + staged + rest
