from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from depictio.models.models.base import MongoModel, PyObjectId
from depictio.models.models.users import UserBase


class DeltaTableColumn(BaseModel):
    name: str
    type: str
    description: str | None = None  # Optional description
    specs: dict | None = None

    class Config:
        extra = "forbid"  # Reject unexpected fields

    @field_validator("type")
    def validate_column_type(cls, v):
        allowed_values = [
            "string",
            "utf8",
            "object",
            "int64",
            "float64",
            "bool",
            "date",
            "datetime",
            "time",
            "category",
        ]
        normalized = v.lower()
        # pandas 3.0 reports string columns with a dedicated dtype whose
        # str(dtype) == "str" (pandas <3 used "object"). Treat any string-like
        # dtype as "object" so type metadata stays consistent across the bump.
        if normalized == "str" or normalized.startswith("string") or normalized == "large_string":
            return "object"
        if normalized not in allowed_values:
            raise ValueError(f"column_type must be one of {allowed_values}")
        return v


class AggregationInput(BaseModel):
    """A collection a derived table was computed from, at the version read."""

    model_config = ConfigDict(extra="forbid")

    dc_id: str
    dc_tag: str | None = None
    delta_version: int | None = None

    @field_validator("dc_id", mode="before")
    @classmethod
    def _id_as_string(cls, v):
        # The API stores ids as ObjectIds; the next upsert reads them back.
        return str(v) if v is not None else v


#: How a recipe's output relates to the project's runs (epic #1399): ``run``
#: computed once per run and stacked, ``aggregate`` recomputed over every run
#: at once, ``pipeline`` a statistic the pipeline computed per run.
RunScope = Literal["run", "aggregate", "pipeline"]


#: How many of a glob source's files a commit records, over all its runs. A
#: per-sample glob can match thousands; ``total`` still counts them all.
MAX_SOURCE_FILES = 200


class RecipeSourceFiles(BaseModel):
    """The files one glob source of a recipe read from one run's folder.

    Unknown fields are ignored, not refused: a newer CLI may say more.
    """

    ref: str
    run_tag: str | None = None
    #: Full locations (a path or an ``s3://`` URL), capped.
    files: list[str] = []
    total: int = 0

    @field_validator("run_tag", mode="before")
    @classmethod
    def _tag_as_string(cls, v):
        # A tag of 24 hex characters is stored as an ObjectId (MongoModel.mongo).
        return str(v) if v is not None else v


def cap_source_files(entries: list[RecipeSourceFiles]) -> list[RecipeSourceFiles]:
    """``entries`` listing at most ``MAX_SOURCE_FILES`` files per source."""
    left: dict[str, int] = {}
    capped = []
    for entry in entries:
        room = left.get(entry.ref, MAX_SOURCE_FILES)
        files = entry.files[:room]
        left[entry.ref] = room - len(files)
        capped.append(entry.model_copy(update={"files": files}))
    return capped


class Aggregation(MongoModel):
    aggregation_time: datetime = Field(default_factory=datetime.now)
    aggregation_by: UserBase
    #: Depictio's own counter, and — importantly — the salt for the API's
    #: DataFrame cache keys. Distinct from ``delta_version`` below, which is the
    #: physical Delta commit number. Do not conflate them.
    aggregation_version: int = 1
    aggregation_hash: str
    aggregation_columns_specs: list[DeltaTableColumn] = []

    # Delta Lake provenance. Every field is optional with a default so documents
    # written before this existed still validate: Aggregation inherits
    # MongoModel, which is extra="forbid", and from_mongo runs over historical
    # documents on every read.
    delta_version: int | None = None
    delta_commit_timestamp: datetime | None = None
    write_mode: str | None = None
    rows_total: int | None = None
    rows_added: int | None = None
    files_added: int | None = None
    #: Order-insensitive digest of the whole table as written, so a reader can
    #: tell a commit that rewrote identical rows from a real change. None for a
    #: write that saw only part of the table, or from an older CLI.
    content_digest: str | None = None
    run_tags: list[str] = []
    ingestion_run_id: str | None = None
    #: How the write was initiated: manual CLI run, watcher cycle, UI upload.
    trigger: str | None = None
    #: A recipe output's relation to the runs; None for a file-backed table.
    run_scope: RunScope | None = None
    #: The runs a recomputation read. For ``aggregate`` every run, including
    #: the ones whose rows it rewrote; ``run_tags`` are the runs it wrote.
    computed_from_runs: list[str] = []
    #: The collections it was computed from, each at the Delta version read.
    inputs: list[AggregationInput] = []
    #: What the recipe's glob sources read. Kept on the newest commit that
    #: recorded it only (``record_source_files``); None when not recorded.
    source_files: list[RecipeSourceFiles] | None = None
    #: ``complete`` once ``aggregation_columns_specs`` describes the table.
    #: ``pending`` marks the window in which an offloaded job is still computing
    #: them, letting a reader tell "this table has no columns" apart from "the
    #: columns are not known yet". Defaults to ``complete``: every document the
    #: synchronous path ever wrote — i.e. all of them, before offloading
    #: existed — was complete by the time it was stored.
    aggregation_status: str = "complete"

    @field_validator("aggregation_version")
    def validate_version(cls, value):
        if not isinstance(value, int):
            raise ValueError("version must be an integer")
        return value


def record_source_files(
    aggregations: list[Aggregation],
    written: list[RecipeSourceFiles] | None,
    *,
    write_mode: str | None,
    replaced_runs: set[str],
) -> list[RecipeSourceFiles] | None:
    """What a new commit after ``aggregations`` records as the files read.

    The list moves to the new commit, so the document holds one of them however
    often it is written. A ``replace-runs`` write reports ``replaced_runs``
    alone: the other runs' files come from the previous list, and without one
    nothing is recorded, rather than a part that would read as the whole. None
    ``written`` (an older CLI, a table that is not a recipe's) records nothing.
    """
    previous = next(
        (a.source_files for a in reversed(aggregations) if a.source_files is not None), None
    )
    for aggregation in aggregations:
        aggregation.source_files = None
    if written is None:
        return None
    if write_mode == "replace-runs":
        if previous is None:
            return None
        written = [e for e in previous if e.run_tag not in replaced_runs] + written
    return cap_source_files(written)


def latest_complete_aggregation(aggregations: list[dict] | None) -> dict | None:
    """The newest stored aggregation whose column specs describe the table.

    ``aggregation[-1]`` is the wrong answer for anything reading the schema: an
    offloaded upsert appends its entry as ``pending`` with no specs while a job
    computes them, and a row edit from the table-management endpoints records
    none at all. Read naively, either one makes every column look removed.
    Returns None when no entry qualifies (MultiQC never records specs).

    Works on raw Mongo documents, since every reader holds one.
    """
    for aggregation in reversed(aggregations or []):
        if not isinstance(aggregation, dict):
            continue
        if aggregation.get("aggregation_status", "complete") != "complete":
            continue
        if aggregation.get("aggregation_columns_specs"):
            return aggregation
    return None


class FilterCondition(BaseModel):
    class Config:
        extra = "forbid"  # Reject unexpected fields

    above: int | float | str | None = None
    equal: int | float | str | None = None
    under: int | float | str | None = None


class DeltaTableQuery(MongoModel):
    columns: list[str]
    filters: dict[str, FilterCondition]
    sort: list[str] | None = []
    limit: int | None = None
    offset: int | None = None


class Test(BaseModel):
    test: str


class DeltaTableAggregated(MongoModel):
    data_collection_id: PyObjectId
    delta_table_location: str
    aggregation: list[Aggregation] = []


class UpsertDeltaTableAggregated(BaseModel):
    data_collection_id: PyObjectId
    delta_table_location: str
    update: bool = False
    deltatable_size_bytes: int | None = None

    # Delta provenance reported by the writer. All optional: an older CLI sends
    # none of it, and pydantic's default extra="ignore" means a newer CLI
    # talking to an older server simply has these dropped.
    delta_version: int | None = None
    delta_commit_timestamp: datetime | None = None
    write_mode: str | None = None
    rows_total: int | None = None
    rows_added: int | None = None
    files_added: int | None = None
    #: Order-insensitive digest of the whole table as written, so a reader can
    #: tell a commit that rewrote identical rows from a real change. None for a
    #: write that saw only part of the table, or from an older CLI.
    content_digest: str | None = None
    run_tags: list[str] = []
    ingestion_run_id: str | None = None
    trigger: str | None = None
    run_scope: RunScope | None = None
    computed_from_runs: list[str] = []
    inputs: list[AggregationInput] = []
    source_files: list[RecipeSourceFiles] | None = None

    #: Ask the server to offload the expensive half of the upsert and return a
    #: ``job_id`` to poll. A *request*, not an instruction: the server also has
    #: to have offloading enabled, and MultiQC collections always run inline
    #: (there is no Delta table to read). An older server drops this field via
    #: extra="ignore" and answers synchronously — which is why the client
    #: contract is "no job_id means the work is already done" rather than a
    #: version check.
    async_mode: bool = False
