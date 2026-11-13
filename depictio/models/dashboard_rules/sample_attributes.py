"""The attribute of a run's samples that colours its charts.

A sample sheet (or a metadata table) says what the samples are: a condition, a habitat, an
antibody, a tissue. Charts of samples are split by one of those, never drawn in a single
colour, so the composer picks **one** per run, the best, and says why:

1. a column whose values are between 2 and ``GROUP_MAX`` over the samples, so it colours
   (a different value per sample, or one value for all, groups nothing);
2. covering at least half of the samples (a column set for three samples of twelve is not
   their grouping); the others, a ChIP-seq control with no antibody, read ``NOT_SET``;
3. neither a path nor a file, nor a counter of the run's own (the replicate, the lane);
4. among those, a name that says it groups samples (``GROUP_WORDS``) first, then the
   most complete column, then the one with fewer values (a legend that reads at a glance).

A pure function of ``{column: {sample: value}}``; the composer carries the choice onto
every collection that names the samples (``compose.py``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from depictio.models.dashboard_rules.colouring import GROUP_MAX, GROUP_WORDS

#: Share of the samples a column must cover to describe them.
MIN_COVERAGE = 0.5
#: What a sample the column does not cover reads on a chart (a control without an antibody).
NOT_SET = "(not set)"
#: Words in a column's name that mean a counter or an address of the run, never a group.
NOT_A_GROUP = frozenset(
    "replicate replicates rep repeat lane lanes barcode index id name filename file path".split()
)
_FILE_VALUE = re.compile(r"[/\\]|\.(?:fastq|fq|bam|cram|vcf|bed|gz|csv|tsv|txt|fasta|fa)\b", re.I)


@dataclass(frozen=True)
class AttributeChoice:
    """The sample attribute chosen for colour, and why."""

    column: str
    values: Mapping[str, str]  # sample -> value, for the samples the column covers
    n_values: int  # the values a chart shows: the column's, and ``NOT_SET`` when it is partial
    coverage: float
    named_group: bool  # the column's name carries a group word

    def reason(self, n_samples: int) -> str:
        why = (
            "its name says it groups samples"
            if self.named_group
            else "no column of the sheet is named like a group, so the most complete "
            "categorical column colours"
        )
        partial = (
            f" (the other {n_samples - len(self.values)} read '{NOT_SET}')"
            if len(self.values) < n_samples
            else ""
        )
        return (
            f"{self.column} has {self.n_values} values over {len(self.values)} of "
            f"{n_samples} samples{partial}: {why}; charts of samples are split by it instead "
            "of one flat colour"
        )


def _words(name: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", name.lower()) if w}


def _group_rank(name: str) -> int | None:
    """Index of the first group word the name carries, or ``None``."""
    lowered = name.lower()
    return next((i for i, w in enumerate(GROUP_WORDS) if w in lowered), None)


def pick_attribute(
    columns: Mapping[str, Mapping[str, str]], samples: Sequence[str]
) -> AttributeChoice | None:
    """The best colour attribute among ``columns`` (``{column: {sample: value}}``), or ``None``."""
    known = set(samples)
    best: tuple[tuple[int, int, float, int, int], AttributeChoice] | None = None
    for order, (column, by_sample) in enumerate(columns.items()):
        if _words(column) & NOT_A_GROUP:
            continue
        values = {
            s: str(v).strip()
            for s, v in by_sample.items()
            if s in known and v is not None and str(v).strip()
        }
        if not values or len(values) < MIN_COVERAGE * len(known):
            continue
        distinct = set(values.values())
        shown = len(distinct) + (1 if len(values) < len(known) else 0)
        if len(distinct) < 2 or shown > GROUP_MAX or len(distinct) >= len(values):
            continue  # nothing to split by, too many hues, or a value per sample
        if any(_FILE_VALUE.search(v) for v in list(distinct)[:10]):
            continue
        rank = _group_rank(column)
        choice = AttributeChoice(
            column,
            values,
            shown,
            len(values) / len(known),
            named_group=rank is not None,
        )
        key = (
            0 if rank is not None else 1,
            rank if rank is not None else 0,
            -choice.coverage,
            shown,
            order,
        )
        if best is None or key < best[0]:
            best = (key, choice)
    return best[1] if best else None
