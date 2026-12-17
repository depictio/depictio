"""Do the values of two collections meet? What a link needs to work, checked before it is made.

A link filters one collection (the target) from a column of another (the source):
it works when the source column's values are found in the target, directly or
through a resolver. The builder shows that as it goes: the links worth making
(``suggest``, from the values collections share) and, for each link of the
draft, how many of its source values reach the target (``check_link``).

The values come from a bounded sample of each collection's matched files
(:data:`MAX_FILES` files, :data:`MAX_ROWS` rows each, :data:`MAX_KEPT` distinct
values kept per column): a text or integer column of a table (a decimal or a
long text is no identifier), and, for a MultiQC report, the sample names its
plots are keyed by. A scan wildcard (``{sample}`` in the path is a column of the
table, as ingestion makes it) is read from the file names, so from every matched
path (up to :data:`MAX_PATHS`), without opening the files: its values are all
there. A column read from a sample only is marked ``partial``: what it lacks may
be in a file not read, so a link's check counts "at least" and does not call the
values it did not see missing. Matching a MultiQC report is the link's
own (``sample_matching.match_samples`` over ``sample_mapping.build_sample_mapping``).

The comparisons are pure functions of already-read values (:class:`ColumnValues`,
:class:`Collected`), so they are tested without a folder; :func:`check_links`
reads the folder and runs them.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from depictio.api.v1.services.multiqc.sample_matching import match_samples
from depictio.cli.cli.utils.data_root import DataRoot
from depictio.cli.cli.utils.file_preview import read_table_head
from depictio.cli.cli.utils.multiqc_parquet import parquet_sample_names
from depictio.cli.cli.utils.sample_mapping import build_sample_mapping, remap_mappings_to_hub
from depictio.cli.cli.utils.scan_utils import wildcard_values
from depictio.models.logging import logger
from depictio.project_builder.assemble import DcDraft, TableProps, dc_config
from depictio.project_builder.errors import BuilderRefused
from depictio.project_builder.roots import confine_rel

# What is read of a collection.
MAX_FILES = 20
# File names a wildcard column is read from (no file is opened for it).
MAX_PATHS = 5000
MAX_ROWS = 5000
# Distinct values kept per column, and sample names per MultiQC collection.
MAX_KEPT = 2000
MAX_NAMES = 2000
# A value longer than this is text, not an identifier.
MAX_VALUE_CHARS = 120
# Examples shown per side, and per column of the columns view.
EXAMPLES = 3
EXAMPLE_VALUES = 5
# Values per column sent for the columns view to search in.
SEARCH_VALUES = 100
# A link is worth suggesting when it reaches this many source values, at least
# this share of them (a metadata table may list more samples than were run).
MIN_MATCHED = 2
MIN_SHARE = 0.5
MAX_SUGGESTIONS = 12
MAX_PAIRS = 30
# Source values x target values a regex or glob resolver is compared over, and
# source values x MultiQC names re-keyed by the source ids.
PAIR_BUDGET = 400_000

TABLE_TYPES = frozenset({"table", "image", "genomic_tracks"})
RESOLVERS = ("direct", "sample_mapping", "pattern", "regex", "wildcard")

_INT = re.compile(r"^[+-]?\d+$")
_FLOAT = re.compile(r"^[+-]?(\d+\.\d*|\.\d+)([eE][+-]?\d+)?$")
# A MultiQC table of over-represented sequences is keyed by the sequence itself.
_SEQUENCE = re.compile(r"^[ACGTUN]{20,}$", re.IGNORECASE)


# ── values ───────────────────────────────────────────────────────────────────


@dataclass
class ColumnValues:
    """The values of one column: distinct (capped), how many cells held one, a few examples
    and what kind of values they are (an identifier column is text or integers)."""

    values: set[str] = field(default_factory=set)
    rows: int = 0
    # More distinct values than are kept.
    capped: bool = False
    # A decimal or a long text was seen: not an identifier column.
    rejected: bool = False
    # The first distinct values seen, for showing.
    examples: list[str] = field(default_factory=list)
    floats: bool = False
    texts: bool = False
    # Read from a sample of the files or rows: more values may be in what was not read.
    partial: bool = False

    @property
    def incomplete(self) -> bool:
        """Its values may not be all of the collection's (sampled files or rows, or capped)."""
        return self.partial or self.capped

    @property
    def unique(self) -> bool:
        """Every row has its own value: a key of its table."""
        return not self.capped and bool(self.values) and len(self.values) == self.rows

    @property
    def dtype(self) -> str:
        """``Int64``, ``Float64`` or ``String``, as the values read."""
        if self.texts or not (self.values or self.examples):
            return "String"
        return "Float64" if self.floats else "Int64"

    def add(self, values: Iterable[str], rows: int) -> None:
        """Take the distinct ``values`` of ``rows`` cells."""
        for raw in values:
            value = raw.strip()
            if not value:
                continue
            if len(value) > MAX_VALUE_CHARS:
                self.rejected = self.texts = True
                if len(self.examples) < SEARCH_VALUES:
                    self.examples.append(value[:MAX_VALUE_CHARS])
                continue
            if _FLOAT.match(value):
                self.rejected = self.floats = True
            elif not _INT.match(value):
                self.texts = True
            if value in self.values:
                continue
            if len(self.values) >= MAX_KEPT:
                self.capped = True
                continue
            self.values.add(value)
            if len(self.examples) < SEARCH_VALUES:
                self.examples.append(value)
        self.rows += rows


def column_values(cells: Iterable[str | None]) -> ColumnValues:
    """The values of one column given as its cells (None and blanks skipped)."""
    kept = [c.strip() for c in cells if c is not None and c.strip()]
    column = ColumnValues()
    column.add(dict.fromkeys(kept), len(kept))
    return column


@dataclass
class Collected:
    """What was read of one collection: its columns, or its MultiQC sample names."""

    tag: str
    type: str
    # A metadata table (one file by default): the preferred end a link reads from.
    metadata: bool = False
    columns: dict[str, ColumnValues] = field(default_factory=dict)
    # The columns that are scan wildcards (their values come from the file names).
    wildcards: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    # Not all of it was read (files, rows or values past the bounds).
    sampled: bool = False
    # Files matched, and files whose content was read (the first MAX_FILES).
    files_total: int = 0
    files_read: int = 0
    # The sample names of a MultiQC collection come from some of its reports only.
    names_partial: bool = False
    # Why nothing could be read of it.
    problem: str | None = None

    def usable_columns(self) -> dict[str, ColumnValues]:
        return {
            name: column
            for name, column in self.columns.items()
            if column.values and not column.rejected
        }


# ── comparing ────────────────────────────────────────────────────────────────


@dataclass
class Overlap:
    """How many of the source values a link reaches in the target, with examples of each side."""

    matched: int
    total: int
    # Source values reached, and not reached.
    found: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    # Target values: the ones no source value reaches, else the ones reached.
    target_unreached: list[str] = field(default_factory=list)
    target_reached: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.total == 0 or self.matched == 0:
            return "none"
        return "full" if self.matched == self.total else "partial"

    @property
    def share(self) -> float:
        return self.matched / self.total if self.total else 0.0


def _overlap(source: set[str], hits: dict[str, list[str]], target_values: Iterable[str]) -> Overlap:
    """``hits``: for each reached source value, the target values it reaches."""
    ordered = sorted(source)
    reached_targets = {t for found in hits.values() for t in found}
    return Overlap(
        matched=len(hits),
        total=len(source),
        found=[v for v in ordered if v in hits][:EXAMPLES],
        missing=[v for v in ordered if v not in hits][:EXAMPLES],
        target_unreached=sorted(t for t in set(target_values) if t not in reached_targets)[
            :EXAMPLES
        ],
        target_reached=sorted(reached_targets)[:EXAMPLES],
    )


def direct_overlap(source: set[str], target: set[str]) -> Overlap:
    """The source values the target holds as they are."""
    return _overlap(source, {v: [v] for v in source & target}, target)


def multiqc_overlap(source: set[str], names: list[str]) -> Overlap:
    """The source values a MultiQC report's sample names answer to: the ``sample_mapping``
    resolver's own matching, over the mapping ingestion builds from the names.

    The mapping is re-keyed by the source ids (what a link does at run time) when
    that stays cheap, else used as ingested.
    """
    mappings = build_sample_mapping(names)
    if len(source) * len(names) <= PAIR_BUDGET:
        mappings = remap_mappings_to_hub(mappings, source)
    results = match_samples(sorted(source), mappings, case_sensitive=True)
    hits = {r.source: r.targets for r in results if r.matched}
    return _overlap(source, hits, names)


def resolved_overlap(
    source: set[str], target: set[str], resolver: str, pattern: str | None = None
) -> Overlap | None:
    """The overlap through ``resolver`` onto a column's values; None when it is too big to compare.

    ``sample_mapping`` here keys a table column by its own values (a MultiQC
    target goes through :func:`multiqc_overlap`); ``pattern``, ``regex`` and
    ``wildcard`` are the link resolvers' own substitutions.
    """
    if resolver == "direct":
        return direct_overlap(source, target)
    if resolver == "sample_mapping":
        results = match_samples(sorted(source), {t: [] for t in target}, case_sensitive=True)
        return _overlap(source, {r.source: r.targets for r in results if r.matched}, target)
    if len(source) * len(target) > PAIR_BUDGET:
        return None
    hits: dict[str, list[str]] = {}
    ordered_targets = sorted(target)
    for value in sorted(source):
        if resolver == "pattern":
            if not pattern:
                continue
            found = fnmatch.filter(ordered_targets, pattern.replace("{sample}", value))
        elif resolver == "wildcard":
            found = fnmatch.filter(ordered_targets, f"{value}*")
        else:  # regex: the value, escaped, as a prefix
            compiled = re.compile(f"^{re.escape(value)}.*$")
            found = [t for t in ordered_targets if compiled.match(t)]
        if found:
            hits[value] = found
    return _overlap(source, hits, target)


# ── suggesting ───────────────────────────────────────────────────────────────


@dataclass
class Suggestion:
    source_tag: str
    source_column: str
    target_tag: str
    target_field: str
    resolver: str
    overlap: Overlap
    # The source is a metadata table, the end a link is meant to read from.
    metadata: bool
    unique: bool
    # The target's values were read from a sample: the count is a lower bound.
    partial: bool = False

    def key(self) -> tuple[Any, ...]:
        """Strongest first: metadata sources, then the share reached, the count, a key column."""
        return (
            not self.metadata,
            -self.overlap.share,
            -self.overlap.matched,
            not self.unique,
            self.source_tag,
            self.target_tag,
        )


def _candidates(
    values: ColumnValues, target: Collected, *, at_least: int = MIN_MATCHED
) -> Iterable[tuple[str, str, Overlap, bool]]:
    """What ``values`` could be linked to in ``target``: (target field, resolver, overlap,
    the field is a key of the target)."""
    if target.type == "multiqc":
        if target.names:
            overlap = multiqc_overlap(values.values, target.names)
            if overlap.matched >= at_least:
                yield "sample_name", "sample_mapping", overlap, True
        return
    for field_name, tvalues in target.usable_columns().items():
        if len(values.values & tvalues.values) >= at_least:
            yield (
                field_name,
                "direct",
                direct_overlap(values.values, tvalues.values),
                tvalues.unique,
            )


def _target_incomplete(target: Collected, field_name: str) -> bool:
    """The target's values for ``field_name`` may be more than were read: a value of the
    source not found there is not known to be missing."""
    if target.type == "multiqc":
        return target.names_partial
    column = target.columns.get(field_name)
    return column.incomplete if column is not None else False


def _sample_of(target: Collected, source: Collected, target_partial: bool, source_partial: bool):
    """``{"read", "total"}`` files of the end that was only partly read, when files are the
    reason (the target first: it is the one a missing value is judged against)."""
    for end, partial in ((target, target_partial), (source, source_partial)):
        if partial and end.files_total > end.files_read > 0:
            return {"read": end.files_read, "total": end.files_total}
    return None


def _same_name(a: str, b: str) -> bool:
    def squash(name: str) -> str:
        return re.sub(r"[^a-z0-9]", "", name.lower())

    return squash(a) == squash(b)


def _best_pair(source: Collected, target: Collected, *, strict: bool) -> Suggestion | None:
    """The source column and target field that reach the most, for one (source, target).

    ``strict``: a metadata table is in the draft, so a table that is not one only
    reads from a column named as the target's (a shared lineage is no sample link).
    """
    best: tuple[tuple[Any, ...], Suggestion] | None = None
    for column, values in source.usable_columns().items():
        if len(values.values) < MIN_MATCHED:
            continue
        for field_name, resolver, overlap, target_key in _candidates(values, target):
            if overlap.matched < MIN_MATCHED:
                continue
            # A metadata table may list more samples than were run.
            if overlap.share < MIN_SHARE and not source.metadata:
                continue
            if strict and not source.metadata and not _same_name(column, field_name):
                if resolver == "direct":
                    continue
            rank = (overlap.matched, field_name == column, values.unique, target_key)
            if best is None or rank > best[0]:
                suggestion = Suggestion(
                    source_tag=source.tag,
                    source_column=column,
                    target_tag=target.tag,
                    target_field=field_name,
                    resolver=resolver,
                    overlap=overlap,
                    metadata=source.metadata,
                    unique=values.unique,
                    partial=_target_incomplete(target, field_name),
                )
                best = (rank, suggestion)
    return best[1] if best else None


def suggest_links(
    collected: dict[str, Collected], *, linked: Iterable[tuple[str, str]] = ()
) -> list[Suggestion]:
    """The links worth making between the collections, strongest first.

    One per (source, target), at most one direction per pair of tables (the one
    from the metadata table, else the one that reaches the larger share) and one
    source per target, the strongest. ``linked``: the (source tag, target tag) of
    the draft's links: a pair already linked (either way) and a target already
    filtered by a link are left out. A MultiQC report is a target only; a
    collection nothing could be read of takes no part.
    """
    linked = list(linked)
    skipped = {frozenset(pair) for pair in linked}
    taken = {target for _source, target in linked}
    readable = {
        tag: c
        for tag, c in collected.items()
        if c.problem is None and (c.type == "multiqc" and c.names or c.usable_columns())
    }
    strict = any(c.metadata and c.type in TABLE_TYPES for c in readable.values())
    found: dict[tuple[str, str], Suggestion] = {}
    for source in readable.values():
        if source.type not in TABLE_TYPES:
            continue
        for target in readable.values():
            if target.tag == source.tag:
                continue
            suggestion = _best_pair(source, target, strict=strict)
            if suggestion is not None:
                found[(source.tag, target.tag)] = suggestion
    # One direction between two tables, and none for a pair already linked.
    kept: list[Suggestion] = []
    for (source_tag, target_tag), suggestion in found.items():
        if frozenset((source_tag, target_tag)) in skipped or target_tag in taken:
            continue
        reverse = found.get((target_tag, source_tag))
        if reverse is None or suggestion.key() < reverse.key():
            kept.append(suggestion)
    # Each target is filtered from one place.
    strongest: dict[str, Suggestion] = {}
    for suggestion in kept:
        current = strongest.get(suggestion.target_tag)
        if current is None or suggestion.key() < current.key():
            strongest[suggestion.target_tag] = suggestion
    kept = list(strongest.values())
    kept.sort(key=lambda s: s.key())
    return kept[:MAX_SUGGESTIONS]


# ── checking a link ──────────────────────────────────────────────────────────


@dataclass
class LinkRef:
    """A link of the draft, as far as the check needs it."""

    source_tag: str
    source_column: str
    target_tag: str
    resolver: str | None = None
    target_field: str | None = None
    pattern: str | None = None


def check_link(link: LinkRef, collected: dict[str, Collected]) -> dict[str, Any]:
    """How many of the link's source values reach its target.

    ``status``: ``full``, ``partial``, ``none``, or ``unchecked`` (with ``reason``)
    when the values could not be compared.
    """
    source = collected.get(link.source_tag)
    target = collected.get(link.target_tag)

    def unchecked(reason: str) -> dict[str, Any]:
        return {"status": "unchecked", "reason": reason}

    if source is None or target is None:
        return unchecked("A collection of this link has no file read yet.")
    for end in (source, target):
        if end.problem:
            return unchecked(f"{end.tag}: {end.problem}")
    column = source.columns.get(link.source_column)
    if column is None or not column.values or column.rejected:
        return unchecked(
            f"{link.source_tag} has no text or integer column “{link.source_column}” in the "
            "files read."
        )
    resolver = link.resolver or ("sample_mapping" if target.type == "multiqc" else "direct")
    field_name = ""
    if target.type == "multiqc":
        if not target.names:
            return unchecked(f"{target.tag}: no sample name could be read from its report.")
        overlap: Overlap | None = (
            multiqc_overlap(column.values, target.names)
            if resolver == "sample_mapping"
            else resolved_overlap(column.values, set(target.names), resolver, link.pattern)
        )
    else:
        field_name = (link.target_field or "").strip() or (
            link.source_column if link.source_column in target.columns else ""
        )
        if not field_name:
            return unchecked("Pick the target column to compare with.")
        values = target.columns.get(field_name)
        if values is None or not values.values or values.rejected:
            return unchecked(
                f"{link.target_tag} has no text or integer column “{field_name}” in the files read."
            )
        overlap = resolved_overlap(column.values, values.values, resolver, link.pattern)
    if overlap is None:
        return unchecked("Too many values to compare through this resolver.")
    target_field = "sample_name" if target.type == "multiqc" else field_name
    target_partial = _target_incomplete(target, target_field)
    source_partial = column.incomplete
    # A source value not found in a target read from a sample may be in a file not read:
    # it is not verified, not missing, and the count is "at least".
    unverified = target_partial and overlap.status != "full"
    return {
        "status": overlap.status,
        "matched": overlap.matched,
        "total": overlap.total,
        "source_examples": overlap.missing if overlap.status != "full" else overlap.found,
        "target_examples": (overlap.target_unreached or overlap.target_reached)
        if overlap.status != "full"
        else overlap.target_reached,
        "sampled": target_partial or source_partial,
        "unverified": unverified,
        "sample": _sample_of(target, source, target_partial, source_partial),
    }


# ── reading the folder ───────────────────────────────────────────────────────


def _wildcards(dc: DcDraft, remote: bool) -> tuple[str, list[dict[str, str]]]:
    """The scan's path pattern and its wildcards (none for a single file)."""
    try:
        scan = dc_config(dc, remote=remote)["scan"]
    except Exception as exc:  # noqa: BLE001 - a draft that cannot be built has no wildcards to read
        logger.debug(f"link check: no scan block for {dc.tag}: {exc}")
        return "", []
    regex_config = (scan.get("scan_parameters") or {}).get("regex_config") or {}
    return regex_config.get("pattern") or "", list(regex_config.get("wildcards") or [])


def _separator(dc: DcDraft) -> str | None:
    separator = getattr(dc.props, "separator", None)
    return separator if isinstance(separator, str) and len(separator) == 1 else None


def collect(root: DataRoot, dc: DcDraft, files: list[str]) -> Collected:
    """The values of ``dc`` read from a bounded sample of its ``files`` (root-relative)."""
    out = Collected(
        tag=dc.tag,
        type=dc.type,
        metadata=dc.metatype == "Metadata" or (dc.metatype is None and dc.mode == "single"),
    )
    paths = list(dict.fromkeys(confine_rel(f) for f in files if f))
    if not paths:
        out.problem = "no file matched yet."
        return out
    out.files_total = len(paths)
    out.files_read = min(len(paths), MAX_FILES)
    out.sampled = len(paths) > MAX_FILES
    # The content is read from the first files only; the file names, all of them.
    names_of = paths[:MAX_PATHS]
    paths = paths[:MAX_FILES]
    if dc.type == "multiqc":
        return _collect_names(root, out, paths)
    if dc.type not in TABLE_TYPES or (
        isinstance(dc.props, TableProps) and dc.props.format == "spatialdata"
    ):
        out.problem = "this kind of collection has no column to link."
        return out
    pattern, wildcards = _wildcards(dc, root.is_remote)
    separator = _separator(dc)
    read = 0
    failed: set[str] = set()
    frames: dict[str, tuple[set[str], int]] = {}
    for rel in paths:
        try:
            frame = read_table_head(root, rel, max_rows=MAX_ROWS, separator=separator)
        except Exception as exc:  # noqa: BLE001 - one unreadable file must not cost the others
            logger.debug(f"link check: cannot read {rel}: {exc}")
            failed.add(rel)
            continue
        if frame is None:
            failed.add(rel)
            continue
        read += 1
        truncated = frame.height >= MAX_ROWS
        if truncated:
            out.sampled = True
        frames[rel] = (set(frame.columns), frame.height)
        for name in frame.columns:
            cells = frame[name].drop_nulls()
            column = out.columns.setdefault(name, ColumnValues())
            column.add(cells.unique(maintain_order=True).to_list(), cells.len())
            column.partial = column.partial or truncated
    if read == 0:
        out.problem = "none of its files could be read as a table."
        return out
    # More files than were read: what their content holds is a sample.
    if out.files_total > len(paths):
        for column in out.columns.values():
            column.partial = True
    if wildcards:
        _add_wildcards(out, pattern, wildcards, names_of, frames, failed, total=out.files_total)
    return out


def _add_wildcards(
    out: Collected,
    pattern: str,
    wildcards: list[dict[str, str]],
    paths: list[str],
    frames: dict[str, tuple[set[str], int]],
    failed: set[str],
    *,
    total: int,
) -> None:
    """The scan wildcards as columns, from the file names of every path (no file is opened
    for those not read): a table that holds the column itself keeps its own values."""
    in_content = {name for names, _height in frames.values() for name in names}
    for rel in paths:
        if rel in failed:
            continue
        read_columns, height = frames.get(rel, (None, 1))
        for name, value in wildcard_values(pattern, wildcards, rel).items():
            # A file read that holds the column keeps its own values; a file not read
            # stands for a row, unless the files read hold the column.
            if (read_columns is not None and name in read_columns) or (
                read_columns is None and name in in_content
            ):
                continue
            out.columns.setdefault(name, ColumnValues()).add([value], height)
            if name not in out.wildcards:
                out.wildcards.append(name)
    # The file names past the bound are not read either.
    if total > len(paths):
        out.sampled = True
        for name in out.wildcards:
            out.columns[name].partial = True


def _collect_names(root: DataRoot, out: Collected, paths: list[str]) -> Collected:
    names: set[str] = set()
    read = 0
    for rel in paths:
        try:
            root.read_head(rel, 0)  # the root's confinement, and that the file is there
            found = parquet_sample_names(root.url(rel), root.storage_options(), limit=MAX_NAMES)
        except Exception as exc:  # noqa: BLE001 - one unreadable report must not cost the others
            logger.debug(f"link check: cannot read {rel}: {exc}")
            continue
        if found:
            read += 1
        names.update(n.strip() for n in found if not _SEQUENCE.match(n.strip()))
    if len(names) > MAX_NAMES or out.files_total > len(paths):
        out.sampled = out.names_partial = True
    out.names = sorted(names)[:MAX_NAMES]
    if read == 0:
        out.problem = "no sample name could be read from its report."
    return out


def profile_columns(collected: dict[str, Collected], tag: str) -> list[dict[str, Any]]:
    """Each column of collection ``tag``: dtype, distinct values, examples, whether it comes
    from the file name (a scan wildcard, first) and the other collections that hold its
    values (``matches``, the best field of each, most values first)."""
    focus = collected.get(tag)
    if focus is None:
        return []
    others = [c for t, c in collected.items() if t != tag and c.problem is None]
    out: list[dict[str, Any]] = []
    for name, column in focus.columns.items():
        matches: list[dict[str, Any]] = []
        if column.values and not column.rejected:
            for other in others:
                best = None
                for field_name, resolver, overlap, is_key in _candidates(column, other, at_least=1):
                    same_name = field_name.lower() == name.lower()
                    # A shared count or a shared lineage is not a sample: the values of
                    # a column that is not named alike must be one per row, and meet a key in two values at least.
                    if not same_name and not (column.unique and is_key and overlap.matched >= 2):
                        continue
                    rank = (overlap.matched, same_name)
                    if best is None or rank > best[0]:
                        best = (rank, field_name, resolver, overlap)
                if best is not None:
                    _rank, field_name, resolver, overlap = best
                    matches.append(
                        {
                            "tag": other.tag,
                            "field": field_name,
                            "resolver": resolver,
                            "matched": overlap.matched,
                            "total": overlap.total,
                        }
                    )
        matches.sort(key=lambda m: (-m["matched"] / m["total"], -m["matched"], m["tag"]))
        out.append(
            {
                "name": name,
                # Ingestion writes a wildcard as text, whatever its values look like.
                "dtype": "String" if name in focus.wildcards else column.dtype,
                "distinct": len(column.values),
                "capped": column.capped,
                "examples": column.examples[:EXAMPLE_VALUES],
                "values": column.examples,
                "from_file_name": name in focus.wildcards,
                "matches": matches,
            }
        )
    # The columns taken from the file name come first, as the table shows them.
    out.sort(key=lambda c: not c["from_file_name"])
    return out


def compare_columns(
    collected: dict[str, Collected], source_tag: str, target_tag: str
) -> list[dict[str, Any]]:
    """Every pair of a ``source_tag`` column and a ``target_tag`` field that share at
    least one value, most values reached first (then the same name, then a key)."""
    source = collected.get(source_tag)
    target = collected.get(target_tag)
    if source is None or target is None or source.problem or target.problem:
        return []
    pairs: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    for column, values in source.usable_columns().items():
        for field_name, resolver, overlap, _key in _candidates(values, target, at_least=1):
            rank = (
                -overlap.share,
                -overlap.matched,
                not _same_name(column, field_name),
                not values.unique,
                column,
                field_name,
            )
            pairs.append(
                (
                    rank,
                    {
                        "source_column": column,
                        "target_field": field_name,
                        "resolver": resolver,
                        "matched": overlap.matched,
                        "total": overlap.total,
                        "source_examples": overlap.found,
                        "target_examples": overlap.target_reached,
                        "partial": _target_incomplete(target, field_name),
                    },
                )
            )
    pairs.sort(key=lambda pair: pair[0])
    return [pair for _rank, pair in pairs][:MAX_PAIRS]


def _collection_json(collected: Collected) -> dict[str, Any]:
    return {"problem": collected.problem, "sampled": collected.sampled}


def check_links(
    root: DataRoot,
    collections: list[tuple[DcDraft, list[str]]],
    links: list[LinkRef],
    *,
    suggest: bool = True,
    columns_of: str | None = None,
    compare: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Read the collections and answer: ``suggestions`` (when asked for), one ``checks``
    entry per link (in order), the ``columns`` of collection ``columns_of`` (when named:
    each with the collections that hold its values), the ``pairs`` of columns two
    collections share values in (``compare``: source tag, target tag) and what was read
    of each collection.

    Only the collections a link names are read when none of these is asked for.
    """
    tags = [dc.tag for dc, _files in collections]
    if len(set(tags)) != len(tags):
        raise BuilderRefused(400, "Two collections share a tag.", "link_check_duplicate_tag")
    wanted = (
        None
        if suggest or columns_of or compare
        else {t for link in links for t in (link.source_tag, link.target_tag)}
    )
    collected = {
        dc.tag: collect(root, dc, files)
        for dc, files in collections
        if wanted is None or dc.tag in wanted
    }
    suggestions = (
        suggest_links(collected, linked=[(link.source_tag, link.target_tag) for link in links])
        if suggest
        else []
    )
    return {
        "suggestions": [
            {
                "source_tag": s.source_tag,
                "source_column": s.source_column,
                "target_tag": s.target_tag,
                "target_field": s.target_field,
                "resolver": s.resolver,
                "matched": s.overlap.matched,
                "total": s.overlap.total,
                "source_examples": s.overlap.found,
                "target_examples": s.overlap.target_reached,
                "metadata": s.metadata,
                "partial": s.partial,
            }
            for s in suggestions
        ],
        "checks": [check_link(link, collected) for link in links],
        "columns": profile_columns(collected, columns_of) if columns_of else [],
        "pairs": compare_columns(collected, *compare) if compare else [],
        "collections": {tag: _collection_json(c) for tag, c in collected.items()},
    }
