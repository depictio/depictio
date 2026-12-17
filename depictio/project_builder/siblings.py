"""Per-sample files that sit side by side in one folder, read as one collection.

``nextclade/SAMPLE1_PE.csv``, ``SAMPLE2_PE.csv``, ``SAMPLE3_SE.csv`` are one
file per sample, not three tables: they share an extension and the shape of the
name before it (a sample id of the same kind of tokens), and differ in the
sample. ``variants_long_table.csv`` next to them shares the extension but not
that shape: it is a table of its own.

The group is found from the names alone; when sample ids are already known
(from a samplesheet, a MultiQC collection) they settle it better: a name that
holds a known id belongs with the others that do, however it is spelt.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_SEPARATORS = re.compile(r"[_.\-]")
# A sample id is never a whole word of letters: at least this many files, and
# at least one token that varies, make a group.
MIN_GROUP = 2


def split_name(name: str) -> tuple[str, str]:
    """``(stem, tail)``: the name up to its first ``.`` and the rest
    (``SAMPLE1_PE.pangolin.csv`` -> ``SAMPLE1_PE``, ``.pangolin.csv``). A
    sample id carries no dot, so the tail is the part every sample shares."""
    stem, dot, rest = name.partition(".")
    return stem, f"{dot}{rest}"


def _token_class(token: str) -> str:
    if token.isdigit():
        return "d"
    if token.isalpha():
        return "a"
    return "x"


def signature(name: str) -> tuple[str, tuple[str, ...]] | None:
    """The tail and the shape of the stem's tokens (letters, digits or both), or
    None for a name with no extension."""
    stem, tail = split_name(name)
    if not tail or not stem:
        return None
    return tail, tuple(_token_class(t) for t in _SEPARATORS.split(stem) if t)


def _known_key(name: str, samples: Iterable[str]) -> tuple[str, str] | None:
    """``(name with its known sample id replaced by *, the id)``, the longest id first."""
    for sample in sorted(samples, key=len, reverse=True):
        if sample and sample in name:
            return name.replace(sample, "*", 1), sample
    return None


def sibling_group(name: str, names: list[str], samples: Iterable[str] = ()) -> list[str]:
    """The files of ``names`` (one folder) that are ``name``'s per-sample siblings,
    ``name`` included, in order; ``[]`` when it has none (a file of its own).
    """
    pool = [n for n in dict.fromkeys(names)]
    known = _known_key(name, samples)
    if known is not None:
        template = known[0]
        same = [n for n in pool if (k := _known_key(n, samples)) is not None and k[0] == template]
        if len(same) >= MIN_GROUP:
            return same
    mine = signature(name)
    if mine is None:
        return []
    same = [n for n in pool if signature(n) == mine]
    # What tells one sample's file from another's carries a digit (S1, SAMPLE12,
    # 001): two names made of words alone (samplesheet.csv, images.csv) are two
    # tables, and an aggregate (all_samples.*) is none of the samples.
    same = [n for n in same if any(ch.isdigit() for ch in split_name(n)[0])]
    return same if len(same) >= MIN_GROUP and name in same else []


def group_names(names: list[str], samples: Iterable[str] = ()) -> dict[str, list[str]]:
    """``{first member: members}`` for every group of per-sample siblings of one
    folder's file names; a file of its own is not in the answer."""
    seen: set[str] = set()
    groups: dict[str, list[str]] = {}
    for name in sorted(names):
        if name in seen:
            continue
        group = sibling_group(name, names, samples)
        if group:
            seen.update(group)
            groups[group[0]] = group
    return groups
