"""Pydantic models for the recipe/transform system."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, field_serializer, field_validator, model_validator


class RawScan(BaseModel):
    """How the raw files behind a ``dc_ref`` source are scanned into a table.

    A recipe reading another collection (``dc_ref``) expects that collection to be a
    scan of the tool's own output files. When those files carry no header (a BED,
    a GTF, ``key: value`` text) or lead with comment lines, the columns the recipe
    reads exist only as the names a scan gives them, so the recipe declares the scan
    here and a composer can build the collection (and check that a file fits it)
    instead of dropping the recipe. The fields mirror the Polars CSV scan options a
    data collection's ``polars_kwargs`` take; each one left at its default is not
    written.
    """

    format: str = "tsv"  # csv or tsv: the format the data collection declares
    separator: str | None = None  # None: a comma for csv, a tab for tsv
    has_header: bool = True
    # Names for the columns, in file order. They replace the header's when there is one.
    new_columns: list[str] | None = None
    # Lines starting with this are skipped (``#`` for a GFF or a MultiQC custom table).
    comment_prefix: str | None = None
    skip_rows: int = 0
    # False: no quote character, for text a ``"`` can occur in (GFF attributes).
    quoting: bool = True
    # Rows with more fields than columns are cut instead of failing the scan.
    truncate_ragged_lines: bool = False
    # Read every column as text, for numbers written in scientific notation or mixed
    # with ``nan``/``X`` that per-file inference would type differently.
    as_text: bool = False
    # Rows read from each file; 1 for a scan that only indexes the files (the recipe
    # then opens them itself) instead of loading them.
    n_rows: int | None = None

    model_config = ConfigDict(extra="forbid")

    @field_validator("format")
    @classmethod
    def _format(cls, v: str) -> str:
        if v.lower() not in {"csv", "tsv"}:
            raise ValueError(f"raw scan format must be csv or tsv, got {v!r}")
        return v.lower()

    @field_validator("separator")
    @classmethod
    def _separator(cls, v: str | None) -> str | None:
        if v is not None and len(v) != 1:
            raise ValueError(f"separator must be one character, got {v!r}")
        return v

    @field_validator("skip_rows")
    @classmethod
    def _skip(cls, v: int) -> int:
        if v < 0:
            raise ValueError("skip_rows cannot be negative")
        return v

    @field_validator("n_rows")
    @classmethod
    def _rows(cls, v: int | None) -> int | None:
        if v is not None and v < 1:
            raise ValueError("n_rows must be at least 1")
        return v

    @property
    def sep(self) -> str:
        """The separator the scan reads with."""
        return self.separator or ("," if self.format == "csv" else "\t")

    def polars_kwargs(self, path_column: str | None = None) -> dict[str, Any]:
        """The ``polars_kwargs`` of the data collection that scans these files.

        ``path_column`` adds the column holding each row's source file
        (``include_file_paths``).
        """
        kwargs: dict[str, Any] = {"separator": self.sep}
        if not self.has_header:
            kwargs["has_header"] = False
        if self.comment_prefix:
            kwargs["comment_prefix"] = self.comment_prefix
        if self.skip_rows:
            kwargs["skip_rows"] = self.skip_rows
        if not self.quoting:
            kwargs["quote_char"] = None
        if self.truncate_ragged_lines:
            kwargs["truncate_ragged_lines"] = True
        if self.n_rows:
            kwargs["n_rows"] = self.n_rows
        if self.new_columns:
            kwargs["new_columns"] = list(self.new_columns)
        if path_column:
            kwargs["include_file_paths"] = path_column
        if self.as_text:
            kwargs["infer_schema_length"] = 0
        return kwargs


class RecipeSource(BaseModel):
    """Declares one input source for a recipe."""

    ref: str  # Name used as key in sources dict passed to transform()
    path: str | None = None  # Relative path under data_dir (for file-based sources)
    glob_pattern: str | None = None  # Glob pattern for multi-file sources (e.g. "dir/*.csv")
    dc_ref: str | None = None  # Reference another DC by tag (for joined sources)
    format: str = "CSV"  # CSV, TSV, Parquet
    read_kwargs: dict | None = None  # Extra kwargs passed to polars read function
    # If True and the source cannot be resolved (a dc_ref that is absent, a file that
    # does not exist, a glob that matches nothing), passes None to transform()
    optional: bool = False
    # Columns transform() reads from this source, as column -> polars dtype. Checked
    # after the source is read and before transform() runs.
    input_schema: dict[str, Any] | None = None
    # Name of a column to add to every row, holding the path (relative to the data
    # root, POSIX separators) of the file the row was read from. Lets a recipe
    # derive a key the file content lacks, e.g. the sample of a per-sample fusion
    # table: `pl.col("source_path").map_elements(...)` or a `str.extract`.
    source_path: str | None = None
    # For a ``dc_ref`` source: how its raw files are scanned, when they are not a
    # headed csv/tsv (a headerless BED or GTF, a table under comment lines).
    raw_scan: RawScan | None = None

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _raw_scan_needs_a_collection(self) -> RecipeSource:
        if self.raw_scan is not None and self.dc_ref is None:
            raise ValueError("raw_scan describes the files behind a dc_ref source")
        return self

    @field_serializer("input_schema", when_used="json")
    def _dtype_names(self, schema: dict[str, Any] | None) -> dict[str, str] | None:
        # Polars dtypes are not JSON types; their names are.
        return None if schema is None else {col: str(dtype) for col, dtype in schema.items()}

    @field_validator("format")
    @classmethod
    def validate_format(cls, v: str) -> str:
        allowed = {"csv", "tsv", "parquet"}
        if v.lower() not in allowed:
            raise ValueError(f"format must be one of {sorted(allowed)}, got {v!r}")
        return v.lower()

    @field_validator("ref")
    @classmethod
    def validate_ref(cls, v: str) -> str:
        if not v:
            raise ValueError("ref cannot be empty")
        return v


class SourceOverride(BaseModel):
    """Override a recipe source binding in project.yaml.

    Repoints a recipe source at a different file without editing the recipe — used
    by route conditionals (e.g. nanopore) to point the same recipe at a divergent
    sub-workflow's output layout. Set ``path`` for single-file sources or
    ``glob_pattern`` for multi-file (glob) sources; exactly one is required.
    """

    path: str | None = None
    glob_pattern: str | None = None

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _exactly_one(self) -> SourceOverride:
        # Match the `is not None` selection the consumers use (deltatables.py,
        # recipes.resolve_sources) so an empty-string path can't disagree.
        if (self.path is None) == (self.glob_pattern is None):
            raise ValueError("SourceOverride requires exactly one of 'path' or 'glob_pattern'")
        return self


class TransformConfig(BaseModel):
    """Config for a transformed data collection in project.yaml."""

    recipe: str  # Recipe name, e.g. "nf-core/ampliseq/alpha_diversity.py"
    source_overrides: dict[str, SourceOverride] | None = None
    # Output already computed and shipped as a seed file: keep the lineage, never
    # re-run the recipe. Set by the init resolver, never declared in a YAML.
    materialized: bool = False
    # Template-substituted parameters passed to recipes whose transform() accepts
    # a ``params`` keyword (e.g. ``marker_panel: "{MARKER_PANEL}"``). Values still
    # holding an unresolved ``{VAR}`` placeholder are dropped before the call.
    params: dict[str, str] | None = None

    model_config = ConfigDict(extra="forbid")

    @field_validator("recipe")
    @classmethod
    def validate_recipe(cls, v: str) -> str:
        if not v:
            raise ValueError("recipe path cannot be empty")
        if not v.endswith(".py"):
            raise ValueError("recipe must be a .py file")
        return v
