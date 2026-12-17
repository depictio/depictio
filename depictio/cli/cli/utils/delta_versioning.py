"""Delta Lake commit metadata, history and write strategies.

Delta already creates a new version on every write, so `s3://bucket/{dc_id}`
has had a v0, v1, v2… history all along that nothing ever read. Half of dataset
versioning is therefore surfacing what exists; this module does that, and adds
the write strategies that make re-ingestion incremental.

Two consequences of never reading that history are worth stating plainly:

* Nothing has ever called ``vacuum``, so every re-ingest leaves the previous
  version's files behind. The physical footprint under a data collection's
  prefix grows without bound, and a watcher accelerates that. Hence
  :func:`vacuum_delta_table`.
* ``mode="overwrite"`` rewrites the whole table even when one run changed. That
  is what :func:`write_delta_table_versioned` with ``replace-runs`` fixes, by
  partitioning on ``depictio_run_id`` and scoping the overwrite with a
  predicate so untouched runs keep their files.

**Version compatibility.** The CLI pins deltalake 1.6 but development
environments lag to 0.24, and the two disagree on ``operationMetrics`` key
spelling (``num_added_rows`` vs ``numOutputRows``). Everything read back from
``DeltaTable.history()`` is therefore parsed defensively — see
:func:`_metric` — and only iterated, never indexed: 1.7 returns a generator
where 1.6 returned a list. Custom commit metadata is *flattened* into the history entry
at the top level rather than nested, which is why :func:`_custom_metadata`
filters by prefix.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

import polars as pl
from deltalake import DeltaTable
from deltalake.exceptions import TableNotFoundError

from depictio.cli.cli.utils.abort import raise_if_aborted
from depictio.cli.cli_logging import logger
from depictio.models.models.s3 import PolarsStorageOptions

WriteMode = Literal["overwrite", "replace-runs"]

#: Prefix for depictio's own commit metadata keys, so they cannot collide with
#: anything delta-rs or another writer puts in the same namespace.
METADATA_PREFIX = "depictio."

#: The column every aggregated frame carries, identifying its source run.
RUN_ID_COLUMN = "depictio_run_id"

#: Run tags become hive path segments when partitioning. Anything outside this
#: set gets percent-encoded into an unreadable directory name, and a "/" would
#: silently nest partitions.
SAFE_RUN_TAG = re.compile(r"^[A-Za-z0-9._-]+$")

#: Commit metadata is inlined into every _delta_log entry, forever. A project
#: with thousands of runs would otherwise write hundreds of KB of run tags into
#: each commit — and a watcher commits far more often than a human does.
MAX_RUN_TAGS_IN_METADATA = 50
MAX_METADATA_BYTES = 16 * 1024

#: Above this, hive partitioning produces more small files than it saves work.
MAX_PARTITIONS = 5000


@dataclass
class DeltaCommitInfo:
    """One entry of a Delta table's commit history."""

    version: int
    timestamp: datetime | None = None
    operation: str | None = None
    rows_added: int | None = None
    files_added: int | None = None
    files_removed: int | None = None
    custom_metadata: dict[str, str] = field(default_factory=dict)


@dataclass
class DeltaWriteResult:
    """Outcome of a versioned write."""

    result: Literal["success", "error"]
    message: str
    write_mode: str
    rows_written: int = 0
    delta_version: int | None = None
    delta_timestamp: datetime | None = None
    partitioned: bool = False
    content_digest: str | None = None
    #: The runs the written rows carry (``depictio_run_id``), sorted.
    run_tags: list[str] = field(default_factory=list)


def _delta_options(storage_options: PolarsStorageOptions) -> dict:
    """The options deltalake gets for Depictio's S3, with the same session-token guard
    as every other Delta read and write (see ``deltatables.delta_storage_options``)."""
    # Imported here: deltatables imports this module.
    from depictio.cli.cli.utils.deltatables import delta_storage_options

    return delta_storage_options(storage_options)


def commit_write_options(commit_metadata: dict[str, str] | None) -> dict[str, Any]:
    """The ``delta_write_options`` entry that stamps ``commit_metadata`` into the
    commit, or nothing when there is no metadata to stamp."""
    if not commit_metadata:
        return {}
    # Imported here so a deltalake without CommitProperties degrades to a
    # metadata-less write rather than failing at import time.
    try:
        from deltalake import CommitProperties
    except ImportError:
        logger.warning("deltalake has no CommitProperties; writing without commit metadata.")
        return {}
    return {"commit_properties": CommitProperties(custom_metadata=commit_metadata)}


def frame_run_tags(frame: pl.DataFrame) -> list[str]:
    """The distinct run tags in ``frame``; none when it has no run column."""
    if RUN_ID_COLUMN not in frame.columns:
        return []
    # Through an expression rather than ``Series.unique()``: on Python 3.15 polars
    # 1.43 leaves its docstring-only Series methods undispatched, and they return None.
    tags = frame.select(pl.col(RUN_ID_COLUMN).unique()).to_series().to_list()
    return [str(tag) for tag in tags if tag is not None]


def _metric(metrics: dict[str, Any], *names: str) -> int | None:
    """Read a metric under any of its known spellings.

    deltalake 0.24 emits snake_case (``num_added_rows``) and 1.x emits
    camelCase (``numOutputRows``); some versions also stringify the values.
    """
    for name in names:
        if name in metrics:
            value = metrics[name]
            try:
                return int(value)
            except (TypeError, ValueError):
                return None
    return None


def _custom_metadata(entry: dict[str, Any]) -> dict[str, str]:
    """Depictio's own keys from a history entry.

    delta-rs flattens custom commit metadata into the entry rather than nesting
    it, so the keys sit alongside ``operation`` and ``timestamp``.
    """
    return {key: str(value) for key, value in entry.items() if key.startswith(METADATA_PREFIX)}


def _parse_commit(entry: dict[str, Any]) -> DeltaCommitInfo:
    raw_timestamp = entry.get("timestamp")
    timestamp = None
    if isinstance(raw_timestamp, (int, float)):
        # Epoch milliseconds, not seconds. Naive UTC, as the server stores every
        # timestamp: it is sent as the commit time of each registered version,
        # and a local time is hours off on a host that is not on UTC.
        timestamp = datetime.fromtimestamp(raw_timestamp / 1000, tz=timezone.utc).replace(
            tzinfo=None
        )

    metrics = entry.get("operationMetrics") or {}
    return DeltaCommitInfo(
        version=int(entry.get("version", -1)),
        timestamp=timestamp,
        operation=entry.get("operation"),
        rows_added=_metric(metrics, "num_added_rows", "numOutputRows"),
        files_added=_metric(metrics, "num_added_files", "numAddedFiles", "numFiles"),
        files_removed=_metric(metrics, "num_removed_files", "numRemovedFiles"),
        custom_metadata=_custom_metadata(entry),
    )


def _capped_tag_list(tags: list[str]) -> str:
    """The sorted tags, comma-joined, past the cap summarised as ``+N more``."""
    joined = ",".join(sorted(tags)[:MAX_RUN_TAGS_IN_METADATA])
    if len(tags) > MAX_RUN_TAGS_IN_METADATA:
        joined += f",+{len(tags) - MAX_RUN_TAGS_IN_METADATA} more"
    return joined


def build_commit_metadata(
    *,
    data_collection_id: str,
    data_collection_tag: str,
    write_mode: str,
    run_tags: list[str] | None = None,
    file_count: int | None = None,
    row_count: int | None = None,
    ingestion_run_id: str | None = None,
    project_id: str | None = None,
    trigger: str | None = None,
    cli_version: str | None = None,
    user_email: str | None = None,
    run_scope: str | None = None,
    computed_from_runs: list[str] | None = None,
    inputs: list[dict] | None = None,
) -> dict[str, str]:
    """Assemble depictio's commit metadata, truncated to a sane size.

    A recipe's commit also says how it relates to the runs (``run_scope``),
    which runs it read (``computed_from``) and which collections, at which
    version (``inputs``, ``tag@version``): its lineage, readable from the
    table's own history (epic #1399).

    Every value is coerced to ``str`` because delta-rs requires
    ``dict[str, str]``, and the run-tag list is capped: this blob is inlined
    into each ``_delta_log`` entry permanently.
    """
    metadata: dict[str, str] = {
        f"{METADATA_PREFIX}data_collection_id": str(data_collection_id),
        f"{METADATA_PREFIX}data_collection_tag": str(data_collection_tag),
        f"{METADATA_PREFIX}write_mode": str(write_mode),
    }

    optional = {
        "ingestion_run_id": ingestion_run_id,
        "project_id": project_id,
        "trigger": trigger,
        "cli_version": cli_version,
        "user_email": user_email,
        "file_count": file_count,
        "row_count": row_count,
        "run_scope": run_scope,
    }
    for key, value in optional.items():
        if value is not None:
            metadata[f"{METADATA_PREFIX}{key}"] = str(value)

    if run_tags:
        metadata[f"{METADATA_PREFIX}run_count"] = str(len(run_tags))
        metadata[f"{METADATA_PREFIX}run_tags"] = _capped_tag_list(run_tags)

    if computed_from_runs:
        metadata[f"{METADATA_PREFIX}computed_from"] = _capped_tag_list(computed_from_runs)
    if inputs:
        metadata[f"{METADATA_PREFIX}inputs"] = ",".join(
            f"{i.get('dc_tag') or i.get('dc_id')}@{i.get('delta_version')}"
            for i in inputs[:MAX_RUN_TAGS_IN_METADATA]
        )

    # Hard cap regardless of how the pieces added up.
    total = sum(len(k) + len(v) for k, v in metadata.items())
    if total > MAX_METADATA_BYTES:
        metadata.pop(f"{METADATA_PREFIX}run_tags", None)
        metadata.pop(f"{METADATA_PREFIX}computed_from", None)
        logger.warning(
            f"Commit metadata exceeded {MAX_METADATA_BYTES} bytes; dropped the run-tag list."
        )
    return metadata


@dataclass
class DeltaTableProbe:
    """Everything knowable about an existing table without reading a row.

    All of it comes from the ``_delta_log``. This exists because the question
    "does this table already exist?" used to be answered with a full eager
    ``pl.read_delta`` whose result was logged and discarded — on a watched
    project, re-downloading the entire table every cycle to branch on a boolean.
    """

    version: int
    partition_columns: list[str]
    #: Column name -> polars dtype. ``None`` when the schema could not be read,
    #: which callers must treat as "unknown" rather than "empty".
    schema: dict[str, pl.DataType] | None
    #: Sum of the sizes of the files the current version references. Lets a
    #: partial write report the table's real size instead of the subset's.
    size_bytes: int | None

    @property
    def partitioned_by_run(self) -> bool:
        return self.partition_columns == [RUN_ID_COLUMN]


def probe_delta_table(
    destination: str, storage_options: PolarsStorageOptions, *, with_schema: bool = False
) -> DeltaTableProbe | None:
    """Metadata-only view of an existing table, or None when there is none.

    ``with_schema`` is opt-in because it is the one part that goes through
    polars rather than the delta-rs metadata API, and only scoped writes need
    it. A schema that cannot be read comes back as ``None`` rather than raising:
    the caller's correct response is to fall back to a full rebuild, not to
    fail the ingestion.

    One behaviour change worth stating: a table that exists but is *unreadable*
    used to look absent (the full read failed, so the caller carried on and
    overwrote it). It now reports as existing, so a ``process`` without
    ``--overwrite`` refuses rather than silently replacing a broken table.
    """
    options = _delta_options(storage_options)
    try:
        table = DeltaTable(destination, storage_options=options)
        metadata = table.metadata()
    except TableNotFoundError:
        return None
    except Exception as exc:  # noqa: BLE001 - never let a probe abort a write
        logger.debug(f"Could not probe {destination}: {exc}")
        return None

    schema: dict[str, pl.DataType] | None = None
    if with_schema:
        try:
            schema = dict(pl.scan_delta(destination, storage_options=options).collect_schema())
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Could not read the schema of {destination}: {exc}")

    size_bytes: int | None = None
    try:
        actions = table.get_add_actions(flatten=True)
        size_bytes = int(sum(actions["size_bytes"].to_pylist()))
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"Could not size {destination} from its add actions: {exc}")

    return DeltaTableProbe(
        version=table.version(),
        partition_columns=list(metadata.partition_columns),
        schema=schema,
        size_bytes=size_bytes,
    )


def plan_partitioning(
    frame: pl.DataFrame,
    destination: str,
    storage_options: PolarsStorageOptions,
    write_mode: WriteMode,
    repartition: bool = False,
    probe: DeltaTableProbe | None = None,
) -> tuple[bool, str | None]:
    """Decide whether to partition by run, and why not when we cannot.

    Returns ``(partition, reason_to_fall_back)``. The fall-back cases are all
    ones where partitioning would either fail outright or make things worse:

    * the frame has no run column (recipes, joins, single-file collections);
    * only one distinct run, so partitioning buys nothing;
    * a run tag that is not filesystem-safe, which would become an unreadable
      percent-encoded hive segment;
    * too many runs, where hive partitioning trades one big file for thousands
      of small ones;
    * an existing table with different partitioning — delta-rs rejects a
      partition-column change outright, so adopting one means rewriting every
      row. ``repartition=True`` is the caller saying they accept that cost;
      without it we fall back rather than silently rewrite the whole table.

    This is the *full-frame* planner: falling back to a full overwrite is safe
    here precisely because ``frame`` holds every row the table should end up
    with. A frame restricted to the runs that changed must go through
    :func:`plan_scoped_write` instead, where a fall-back means "rebuild
    everything", never "overwrite the table with a subset".
    """
    if write_mode != "replace-runs":
        return False, None

    if RUN_ID_COLUMN not in frame.columns:
        return False, f"no {RUN_ID_COLUMN} column (recipe, join or single-file collection)"

    run_tags = frame_run_tags(frame)
    if len(run_tags) <= 1:
        return False, "only one run in this data collection"

    unsafe = [tag for tag in run_tags if not SAFE_RUN_TAG.match(tag)]
    if unsafe:
        return False, f"run tags are not path-safe (e.g. {unsafe[0]!r})"

    if len(run_tags) > MAX_PARTITIONS:
        return False, f"{len(run_tags)} runs exceeds the {MAX_PARTITIONS}-partition guard"

    if probe is None:
        probe = probe_delta_table(destination, storage_options)
    existing = probe.partition_columns if probe else None
    if existing is not None and existing != [RUN_ID_COLUMN] and not repartition:
        return False, (
            f"existing table is partitioned by {existing or 'nothing'}; "
            "adopting run partitioning rewrites every row — pass --repartition "
            "to allow it"
        )

    return True, None


@dataclass
class ScopedWritePlan:
    """Whether this write may cover only the runs that changed."""

    scoped: bool
    run_tags: list[str] = field(default_factory=list)
    #: Why a scoped write was refused. Never an error — it means "rebuild the
    #: whole table instead", which is always correct, only slower.
    declined: str | None = None


def stored_dtype(dtype: pl.DataType) -> pl.DataType:
    """The type a column is stored as. A frame may hold a String column as
    Categorical or Enum to save memory (#1418): it is written, hashed and
    compared as String, so the table and its readers never see the difference."""
    return pl.String() if isinstance(dtype, pl.Categorical | pl.Enum) else dtype


def as_stored(df: pl.DataFrame) -> pl.DataFrame:
    """``df`` with its Categorical and Enum columns as String (see ``stored_dtype``)."""
    encoded = [c for c, t in df.schema.items() if isinstance(t, pl.Categorical | pl.Enum)]
    return df.with_columns(pl.col(encoded).cast(pl.String)) if encoded else df


def scoped_frame_conflicts(
    frame_schema: dict[str, pl.DataType], table_schema: dict[str, pl.DataType]
) -> list[str]:
    """Columns whose type in a scoped frame differs from the table's.

    A scoped write merges into the table's schema, and delta-rs casts into it
    silently: a Float64 written into an Int64 column reads back truncated. A
    column new to the table, or null in every row here, is no conflict, and
    neither is a String column the frame holds as Categorical.
    """
    return [
        f"{col} is {dtype} here but {table_schema[col]} in the table"
        for col, dtype in frame_schema.items()
        if col in table_schema and dtype != pl.Null and stored_dtype(dtype) != table_schema[col]
    ]


def plan_scoped_write(
    *,
    probe: DeltaTableProbe | None,
    changed_runs: list[str],
    removed_runs: list[str],
    write_mode: str,
    incremental_write: bool,
    signal_complete: bool,
    covered: bool,
) -> ScopedWritePlan:
    """Decide whether to rewrite only the runs that changed.

    Called *before* any file is fetched, and that ordering is the safety
    property. A frame restricted to a subset of runs must never reach the
    full-frame write path, where a declined partitioning falls back to
    ``mode="overwrite"`` — with a subset in hand that overwrite would delete
    every run not in it. Deciding first means a partial frame is only ever built
    once a partitioned, predicate-scoped write is guaranteed.

    Every refusal here means "rebuild the whole table", never "write less".

    Note what is deliberately *not* checked: the single-run case.
    :func:`plan_partitioning` declines it because partitioning a one-run table
    buys nothing, but one changed run out of forty is the nominal case for this
    function — and the one where scoping pays most.
    """
    if not incremental_write:
        return ScopedWritePlan(scoped=False)
    if write_mode != "replace-runs":
        return ScopedWritePlan(scoped=False, declined="--incremental-write needs replace-runs")
    if not signal_complete:
        return ScopedWritePlan(
            scoped=False, declined="the scan could not vouch for every run on disk"
        )
    if not covered:
        return ScopedWritePlan(
            scoped=False,
            declined=(
                "this collection was not covered by a run-based scan, or an earlier "
                "write of it failed after its files were registered"
            ),
        )
    if removed_runs:
        return ScopedWritePlan(
            scoped=False,
            declined=(
                f"{len(removed_runs)} run(s) disappeared — a scoped write cannot express "
                "a removal, so the table is rebuilt"
            ),
        )
    if not changed_runs:
        return ScopedWritePlan(scoped=False, declined="no run changed")
    if probe is None:
        return ScopedWritePlan(scoped=False, declined="there is no table to write into yet")
    if not probe.partitioned_by_run:
        return ScopedWritePlan(
            scoped=False,
            declined=(
                f"the table is partitioned by {probe.partition_columns or 'nothing'}; "
                "adopting run partitioning rewrites every row (--repartition)"
            ),
        )
    if probe.schema is None:
        return ScopedWritePlan(
            scoped=False, declined="the table's schema could not be read to align against"
        )

    unsafe = [tag for tag in changed_runs if not SAFE_RUN_TAG.match(tag)]
    if unsafe:
        return ScopedWritePlan(scoped=False, declined=f"run tag {unsafe[0]!r} is not path-safe")
    if len(changed_runs) > MAX_PARTITIONS:
        return ScopedWritePlan(
            scoped=False,
            declined=f"{len(changed_runs)} runs exceeds the {MAX_PARTITIONS}-partition guard",
        )

    return ScopedWritePlan(scoped=True, run_tags=sorted(set(changed_runs)))


def table_run_tags(destination: str, storage_options: PolarsStorageOptions) -> set[str] | None:
    """The runs a table holds rows of, or None when it has no run column.

    Reads the one column. None when it cannot be read either: the caller then
    rewrites the table in full, which is always correct.
    """
    try:
        lf = pl.scan_delta(destination, storage_options=_delta_options(storage_options))
        if RUN_ID_COLUMN not in lf.collect_schema().names():
            return None
        values = lf.select(pl.col(RUN_ID_COLUMN).cast(pl.String).unique()).collect()
    except Exception as exc:  # noqa: BLE001 - a full rewrite is the safe answer
        logger.debug(f"Could not read the runs of {destination}: {exc}")
        return None
    return {v for v in values[RUN_ID_COLUMN].to_list() if v is not None}


def table_written_by_aggregate(destination: str, storage_options: PolarsStorageOptions) -> bool:
    """Whether a recipe recomputed over every run wrote this table.

    Its last commit says so (``run_scope``), or, for a commit that does not,
    rows of several samples left with no run. Either way its values were
    computed across runs, and adding one run's rows next to them would mix
    two computations. False when nothing can be read: ``table_run_tags`` then
    already sends the write back to a full rebuild.
    """
    info = read_delta_commit_info(destination, storage_options)
    if info and info.custom_metadata.get(f"{METADATA_PREFIX}run_scope") == "aggregate":
        return True
    try:
        lf = pl.scan_delta(destination, storage_options=_delta_options(storage_options))
        if RUN_ID_COLUMN not in lf.collect_schema().names():
            return False
        return bool(lf.select(pl.col(RUN_ID_COLUMN).null_count()).collect().item())
    except Exception as exc:  # noqa: BLE001 - see the docstring
        logger.debug(f"Could not read the runs of {destination}: {exc}")
        return False


def plan_attach_write(
    *,
    probe: DeltaTableProbe | None,
    attach_run_tags: list[str],
    table_runs: set[str] | None,
    project_runs: set[str],
    aggregate_table: bool = False,
) -> ScopedWritePlan:
    """Whether attaching ``attach_run_tags`` may write their rows alone (epic #1399).

    Everything already in the table stays as it is, so the attach is one
    commit holding the new runs only, whether or not the table is
    partitioned. A table that also holds rows no run of the project claims
    (written before single files and recipes were tagged per run, under a
    synthetic tag or no run column at all) is rewritten once in full instead:
    a scoped write would keep those rows forever.
    """
    if not attach_run_tags:
        return ScopedWritePlan(scoped=False)
    if probe is None:
        return ScopedWritePlan(scoped=False, declined="there is no table to write into yet")
    if probe.schema is None:
        return ScopedWritePlan(
            scoped=False, declined="the table's schema could not be read to align against"
        )
    if probe.partition_columns and not probe.partitioned_by_run:
        return ScopedWritePlan(
            scoped=False, declined=f"the table is partitioned by {probe.partition_columns}"
        )
    if table_runs is None:
        return ScopedWritePlan(
            scoped=False, declined="the table has no run column yet, so it is rewritten once"
        )
    if aggregate_table:
        return ScopedWritePlan(
            scoped=False,
            declined=(
                "an aggregate recipe computed the table over every run, so it is rewritten "
                "once per run"
            ),
        )
    strangers = sorted(table_runs - project_runs)
    if strangers:
        return ScopedWritePlan(
            scoped=False,
            declined=(
                f"the table holds rows of {', '.join(strangers[:3])}, which is no run of the "
                "project, so it is rewritten once with every row tagged by its run"
            ),
        )
    unsafe = [tag for tag in attach_run_tags if not SAFE_RUN_TAG.match(tag)]
    if unsafe:
        return ScopedWritePlan(scoped=False, declined=f"run tag {unsafe[0]!r} is not path-safe")
    return ScopedWritePlan(scoped=True, run_tags=sorted(set(attach_run_tags)))


#: Written by the CLI on every row at each write (``aggregate_lazy_dataframes``).
DIGEST_VOLATILE_COLUMNS = frozenset({"aggregation_time"})
#: Enough for any figure, short of the float noise of a numerical method.
DIGEST_SIG_FIGS = 10


#: Rows hashed for the digest at a time, so the rounded copy of the floats
#: never exists whole.
WRITE_SLICE_ROWS = 1_000_000


class _Digest:
    """``content_digest``, a frame at a time: see that function for what is hashed."""

    def __init__(self, schema: pl.Schema) -> None:
        self.cols = sorted(c for c in schema if c not in DIGEST_VOLATILE_COLUMNS)
        self.stored = {c: stored_dtype(schema[c]) for c in self.cols}
        # Hashed as stored: a String column held as Categorical hashes as the
        # String column it is written as.
        self.exprs = [
            pl.col(c).round_sig_figs(DIGEST_SIG_FIGS)
            if schema[c].is_float()
            else pl.col(c).cast(pl.String)
            if self.stored[c] != schema[c]
            else pl.col(c)
            for c in self.cols
        ]
        self.hashes: list[pl.Series] = []
        self.failed = False

    def add(self, part: pl.DataFrame) -> None:
        # A row's hash does not depend on its neighbours, so the parts hash
        # as the whole would, and the rounded copy of the floats never exists whole.
        if self.failed:
            return
        try:
            self.hashes.append(part.select(self.exprs).hash_rows())
        except Exception as exc:  # unhashable dtype (Object, ...)
            logger.debug(f"content digest skipped: {exc}")
            self.failed = True

    def hexdigest(self) -> str | None:
        if self.failed:
            return None
        rows = pl.concat(self.hashes).sort().to_numpy().tobytes() if self.hashes else b""
        schema = "|".join(f"{c}:{self.stored[c]}" for c in self.cols)
        return hashlib.sha256(schema.encode() + rows).hexdigest()


@dataclass
class _Tally:
    """What a stream wrote, counted as it goes: no frame of it exists whole."""

    digest: _Digest | None
    rows: int = 0
    run_tags: set[str] = field(default_factory=set)
    #: What the frame source raised: deltalake reports it as a bare DeltaError.
    source_error: BaseException | None = None

    def add(self, part: pl.DataFrame) -> None:
        self.rows += part.height
        if RUN_ID_COLUMN in part.columns:
            self.run_tags.update(
                str(t) for t in part.select(pl.col(RUN_ID_COLUMN).unique()).to_series() if t
            )
        if self.digest is not None:
            self.digest.add(part)


def _arrow_stream(frames: Iterable[pl.DataFrame], schema: pl.Schema, tally: _Tally | None = None):
    """``frames`` as one Arrow stream for deltalake, each held to ``schema``.

    Each frame is **one** Arrow batch. deltalake (measured on 1.6.2) writes the
    batches of a stream concurrently and puts them in the file in whatever order
    they finish: rows keep their order inside a batch, never across batches.
    A frame of many chunks (a scan of thousands of files) handed over chunk by
    chunk came back shuffled, file lines included (#1418). So a frame's rows
    keep their order, and the frames themselves may not. Each frame goes
    through polars' own export, one batch that shares the text of its string
    views. Categorical and Enum columns are written as String (``as_stored``),
    so the table holds plain strings and no polars metadata. ``tally`` counts
    what went through.
    """
    import pyarrow as pa

    columns = list(schema)
    arrow_schema = pa.RecordBatchReader.from_stream(as_stored(pl.DataFrame(schema=schema))).schema

    def batches():
        try:
            for part in frames:
                if part.columns != columns or part.schema != schema:
                    part = part.select(columns).cast(dict(schema))  # type: ignore[arg-type]
                if tally is not None:
                    tally.add(part)
                yield from pa.RecordBatchReader.from_stream(as_stored(part))
        except BaseException as exc:
            if tally is not None:
                tally.source_error = exc
            raise

    return pa.RecordBatchReader.from_batches(arrow_schema, batches())


def _refuse_unwritable_types(schema: pl.Schema) -> None:
    """Refuse what ``DataFrame.write_delta`` refuses: a ``Null`` or ``Time``
    column, nested or not. deltalake itself would write a ``Null`` column, and
    a table that carried one could not be read back by every reader."""

    def inner(dtype: pl.DataType):
        yield dtype
        if isinstance(dtype, pl.List | pl.Array):
            yield from inner(dtype.inner)
        elif isinstance(dtype, pl.Struct):
            for field in dtype.fields:
                yield from inner(field.dtype)

    found = {d.base_type() for dtype in schema.values() for d in inner(dtype)} & {pl.Null, pl.Time}
    if found:
        raise TypeError(f"dataframe contains unsupported data types: {found!r}")


def _delta_uri(destination: str) -> str:
    """A local destination as an absolute path, as ``DataFrame.write_delta`` resolves it."""
    import os

    if "://" in destination:
        return destination
    return os.path.abspath(os.path.expanduser(destination))


def content_digest(df: pl.DataFrame) -> str | None:
    """Digest of a frame's content, blind to row and column order.

    Lets a reader tell a commit that rewrote identical rows (a re-ingest, a
    recipe re-run on unchanged sources) from one that changed data. Rows are
    hashed with polars' fixed default seed and sorted, so the same rows in any
    order give the same digest; the schema is part of it. Only ever compared
    for equality between two writes, so a polars upgrade that changes row
    hashing shows one spurious change, never a missed one. None when a dtype
    cannot be hashed.

    Two things vary between writes of the same data and are left out: the
    ``aggregation_time`` column the CLI stamps on every row, and the last bits
    of floats (an eigendecomposition, as in a PCoA recipe, differs around the
    15th digit from one run to the next), which are rounded to
    ``DIGEST_SIG_FIGS`` significant digits.
    """
    digest = _Digest(df.schema)
    for part in df.iter_slices(WRITE_SLICE_ROWS):
        digest.add(part)
    return digest.hexdigest()


def _start_write(
    schema: pl.Schema,
    write_mode: WriteMode,
    replace_run_tags: list[str] | None,
    scoped: bool,
) -> _Tally:
    """Refuse a write that cannot be made, before any row is read; else the
    tally that counts it. See ``write_delta_frames_versioned`` for the modes."""
    predicated = write_mode == "replace-runs" and bool(replace_run_tags)
    if scoped and not predicated:
        # Invariant, deliberately an exception rather than a fall-back: with a
        # subset frame, "overwrite the whole table" is data loss.
        raise ValueError(
            "a scoped write must be predicate-scoped to its runs; "
            "refusing to overwrite the whole table with a subset of its runs"
        )
    if replace_run_tags and write_mode != "replace-runs":
        raise ValueError("replace_run_tags needs replace-runs")
    _refuse_unwritable_types(schema)
    # A scoped write holds only some runs: its digest would not be the table's.
    return _Tally(digest=None if scoped else _Digest(schema))


def write_delta_table_versioned(
    aggregated_df: pl.DataFrame,
    destination_file: str,
    storage_options: PolarsStorageOptions,
    *,
    write_mode: WriteMode = "overwrite",
    commit_metadata: dict[str, str] | None = None,
    partition: bool = False,
    replace_run_tags: list[str] | None = None,
    scoped: bool = False,
) -> DeltaWriteResult:
    """Write the aggregated frame as one table, in its row order.

    The frame goes to deltalake whole, as one batch of polars' own export
    (``DataFrame.write_delta`` did the same), so the table keeps its row
    order: see ``_arrow_stream``. A one-line-per-row scan is only readable in
    that order (#1418). The export copies the frame's string views, not their
    text, but a Categorical or Enum column becomes a String column for the
    whole frame. See ``write_delta_frames_versioned`` for the modes and
    ``scoped``.
    """
    tally = _start_write(aggregated_df.schema, write_mode, replace_run_tags, scoped)
    for part in aggregated_df.iter_slices(WRITE_SLICE_ROWS):
        tally.add(part)
    return _write_versioned(
        as_stored(aggregated_df),
        tally,
        destination_file,
        storage_options,
        write_mode=write_mode,
        commit_metadata=commit_metadata,
        partition=partition,
        replace_run_tags=replace_run_tags,
        scoped=scoped,
    )


def write_delta_frames_versioned(
    frames: Iterable[pl.DataFrame],
    schema: pl.Schema,
    destination_file: str,
    storage_options: PolarsStorageOptions,
    *,
    write_mode: WriteMode = "overwrite",
    commit_metadata: dict[str, str] | None = None,
    partition: bool = False,
    replace_run_tags: list[str] | None = None,
    scoped: bool = False,
) -> DeltaWriteResult:
    """Write ``frames`` (each of ``schema``) as one table, recording what the commit was.

    The frames are the batches a recipe yields (``transform_batches``, #1418):
    only the frame being written is held. The rows, their runs and the digest
    are counted as they go, and it is one commit. A frame source that raises
    stops the write before anything is committed: the table stays at its last
    version. Each frame keeps its row order, the frames may land in any order
    (``_arrow_stream``).

    ``overwrite`` reproduces the historical behaviour exactly. ``replace-runs``
    scopes the overwrite to the runs present in ``aggregated_df`` so untouched
    runs keep their existing files — one atomic commit, and duplicates are
    structurally impossible.

    There is deliberately no append mode. A run's frame is rebuilt by re-parsing
    every file registered for it, so it always holds *all* of that run's rows,
    never just the new ones: appending it would duplicate a run whose file was
    edited, and could not remove the rows of a file that has since disappeared.
    Replacing the run's partition expresses "upsert this run" exactly, and for a
    run that is genuinely new the predicate matches nothing to remove, so it
    costs no more than an append would.

    ``scoped`` says ``aggregated_df`` holds only *some* of the table's runs. It
    changes two things, both required for correctness rather than performance:

    * the write must be predicated on its runs, so a subset write without
      ``replace_run_tags`` is refused outright rather than silently overwriting
      the table with a fraction of its rows. The table need not be partitioned:
      a one-run first ingest never is, and the predicate scopes the overwrite
      to the rows of those runs either way (epic #1399, measured on deltalake
      1.6.2), partitioning only making it cheaper;
    * ``schema_mode`` becomes ``"merge"``. Measured against deltalake 0.24 and
      1.6.1: a subset written with ``schema_mode="overwrite"`` and one column
      missing drops that column for *every* run on 1.6.1 and leaves the table
      unreadable on 0.24. ``merge`` keeps the column, and turns a genuine type
      conflict into a loud failure instead of a corrupt table.
    """
    tally = _start_write(schema, write_mode, replace_run_tags, scoped)
    return _write_versioned(
        _arrow_stream(frames, schema, tally),
        tally,
        destination_file,
        storage_options,
        write_mode=write_mode,
        commit_metadata=commit_metadata,
        partition=partition,
        replace_run_tags=replace_run_tags,
        scoped=scoped,
    )


def _write_versioned(
    data: Any,
    tally: _Tally,
    destination_file: str,
    storage_options: PolarsStorageOptions,
    *,
    write_mode: WriteMode,
    commit_metadata: dict[str, str] | None,
    partition: bool,
    replace_run_tags: list[str] | None,
    scoped: bool,
) -> DeltaWriteResult:
    """The commit both writers make: ``data`` (an Arrow stream or a polars frame)
    with the options ``write_mode`` and ``scoped`` call for, ``tally`` saying
    what it held."""
    predicated = write_mode == "replace-runs" and bool(replace_run_tags)
    # Replacing the schema is only correct when the frame *is* the table; a
    # subset has to merge into the schema it finds. See
    # ``write_delta_frames_versioned``.
    delta_write_options: dict[str, Any] = {
        "schema_mode": "merge" if scoped else "overwrite",
        **commit_write_options(commit_metadata),
    }

    if partition:
        delta_write_options["partition_by"] = [RUN_ID_COLUMN]
    if predicated:
        quoted = ", ".join("'" + tag.replace("'", "''") + "'" for tag in sorted(replace_run_tags))
        delta_write_options["predicate"] = f"{RUN_ID_COLUMN} IN ({quoted})"

    logger.debug(
        f"Writing Delta table to {destination_file} "
        f"(write_mode={write_mode}, partition={partition}, scoped={scoped})"
    )
    from deltalake import write_deltalake

    # The commit point: a step the server gave up on (#1402) must not write.
    raise_if_aborted(f"Delta write to {destination_file}")
    try:
        write_deltalake(
            _delta_uri(destination_file),
            data,
            mode="overwrite",
            storage_options=_delta_options(storage_options),
            **delta_write_options,
        )
    except Exception as exc:
        # Nothing was committed. A failure of the frames themselves (a recipe
        # batch that raised) surfaces as what it was, not as deltalake's wrapper.
        if tally.source_error is not None and tally.source_error is not exc:
            raise tally.source_error from exc
        raise

    commit = read_delta_commit_info(destination_file, storage_options)
    logger.info(
        f"Delta table written to {destination_file} "
        f"(version {commit.version if commit else '?'}, mode {write_mode})"
    )
    return DeltaWriteResult(
        result="success",
        message=f"Aggregated Delta table written to {destination_file}.",
        write_mode=write_mode,
        rows_written=tally.rows,
        delta_version=commit.version if commit else None,
        delta_timestamp=commit.timestamp if commit else None,
        partitioned=partition,
        content_digest=tally.digest.hexdigest() if tally.digest is not None else None,
        run_tags=sorted(tally.run_tags),
    )


def read_delta_commit_info(
    destination_file: str, storage_options: PolarsStorageOptions, version: int | None = None
) -> DeltaCommitInfo | None:
    """The most recent commit (or a specific version), or None if unreadable.

    Returns None rather than raising: commit info is metadata *about* a write
    that already succeeded, so failing to read it must not turn a good write
    into a reported failure.
    """
    try:
        table = DeltaTable(destination_file, storage_options=_delta_options(storage_options))
        if version is not None:
            entries = [entry for entry in table.history(50) if entry.get("version") == version]
            return _parse_commit(entries[0]) if entries else None
        # A list up to deltalake 1.6, a generator from 1.7: never index it.
        latest = next(iter(table.history(1)), None)
        return _parse_commit(latest) if latest is not None else None
    except TableNotFoundError:
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Could not read commit info for {destination_file}: {exc}")
        return None


def list_delta_versions(
    destination_file: str, storage_options: PolarsStorageOptions, limit: int = 20
) -> list[DeltaCommitInfo]:
    """Commit history, newest first. Empty when the table does not exist."""
    try:
        table = DeltaTable(destination_file, storage_options=_delta_options(storage_options))
        return [_parse_commit(entry) for entry in table.history(limit)]
    except TableNotFoundError:
        return []
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Could not read history for {destination_file}: {exc}")
        return []


def vacuum_delta_table(
    destination_file: str,
    storage_options: PolarsStorageOptions,
    *,
    retention_hours: int = 168,
    dry_run: bool = True,
) -> list[str]:
    """Remove files no longer referenced by any retained version.

    Dry-run by default, and never wired into an ingestion path. Vacuuming below
    the 168 h default breaks concurrent readers — an API worker part-way through
    a ``scan_delta`` loses the files under it — which is exactly what
    ``enforce_retention_duration`` exists to prevent.
    """
    table = DeltaTable(destination_file, storage_options=_delta_options(storage_options))
    return table.vacuum(
        retention_hours=retention_hours,
        dry_run=dry_run,
        enforce_retention_duration=True,
    )
