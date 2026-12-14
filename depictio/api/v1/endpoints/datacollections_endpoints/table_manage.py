"""Append / replace / clear handlers for Table data collections.

Direct delta-lake operations: the original source files are gone after the
DC is first created (the upload temp dir is wiped), so we can't re-run the
CLI scan+process pipeline. Instead we read the existing delta back into a
DataFrame, mix it with the new uploads, and overwrite the delta — bumping
the deltatables_collection aggregation version and dropping cached
DataFrames so subsequent renders see fresh data.
"""

from __future__ import annotations

import os
import tempfile
from datetime import datetime
from typing import Any

import polars as pl
from bson import ObjectId
from fastapi import HTTPException

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.db import deltatables_collection, projects_collection, users_collection
from depictio.api.v1.endpoints.datacollections_endpoints.utils import _user_can_edit_project
from depictio.api.v1.endpoints.deltatables_endpoints.utils import (
    delta_identity_hash,
    new_aggregation_hash,
)
from depictio.api.v1.endpoints.projects_endpoints.publish_lock import assert_project_unlocked
from depictio.api.v1.s3 import polars_s3_config, s3_client
from depictio.models.models.base import PyObjectId
from depictio.models.models.deltatables import Aggregation, DeltaTableAggregated
from depictio.models.models.users import User
from depictio.models.s3_utils import delete_keys

_MAX_PER_FILE_BYTES = 50 * 1024 * 1024
_MAX_TOTAL_BYTES = 500 * 1024 * 1024

# Columns the CLI aggregator adds — strip from existing-delta reads so they
# don't get duplicated when we re-aggregate and re-add them on write.
_CLI_AUGMENTED_COLUMNS = {"aggregation_time", "depictio_run_id"}


def _delta_location_for(dc_id: str) -> str:
    """The conventional S3 location for a Table DC's delta lake.

    Mirrors `client_aggregate_data` (cli/utils/deltatables.py): one delta per
    DC at ``s3://{bucket}/{dc_id}``.
    """
    return f"s3://{settings.s3.bucket}/{dc_id}"


def _load_table_dc(data_collection_id: str, current_user) -> tuple[dict, dict]:
    """Resolve (project_doc, dc_dict) for a Table DC, enforcing edit perms.

    404 (not 403) on permission failure to match the MultiQC convention.
    """
    try:
        dc_oid = ObjectId(data_collection_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid data collection id: {exc}")

    project_doc = projects_collection.find_one({"workflows.data_collections._id": dc_oid})
    if not project_doc:
        raise HTTPException(
            status_code=404, detail=f"Data collection {data_collection_id} not found."
        )
    if not _user_can_edit_project(
        project_doc, current_user.id, getattr(current_user, "is_admin", False)
    ):
        raise HTTPException(
            status_code=404, detail=f"Data collection {data_collection_id} not found."
        )
    assert_project_unlocked(project_doc)

    dc_dict: dict | None = None
    for wf_dict in project_doc.get("workflows", []) or []:
        for d in wf_dict.get("data_collections", []) or []:
            if str(d.get("_id") or d.get("id")) == data_collection_id:
                dc_dict = d
                break
        if dc_dict:
            break
    if not dc_dict:
        raise HTTPException(
            status_code=404, detail=f"Data collection {data_collection_id} not found."
        )

    dc_type = ((dc_dict.get("config") or {}).get("type") or "").lower()
    if dc_type != "table":
        raise HTTPException(
            status_code=400,
            detail=f"Data collection {data_collection_id} is type {dc_type!r}, expected 'table'.",
        )
    if (dc_dict.get("config") or {}).get("source") == "joined":
        # Rewritten from its sources on their next change: an upload here would
        # be overwritten without a trace.
        raise HTTPException(
            status_code=409,
            detail="This table is a join of two other tables: update those instead.",
        )
    return project_doc, dc_dict


def _read_uploaded_table(
    file_bytes: bytes,
    filename: str,
    file_format: str,
    polars_kwargs: dict,
) -> pl.DataFrame:
    """Parse one uploaded file into a polars DataFrame using the DC's format.

    Materialises through a temp file because polars scanners want a path —
    matches the file-format dispatch in cli/utils/deltatables.py:read_single_file_lazy.
    """
    if not file_bytes:
        raise HTTPException(status_code=400, detail=f"Empty upload: {filename}")
    if len(file_bytes) > _MAX_PER_FILE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"{filename}: file too large "
                f"({len(file_bytes) / (1024 * 1024):.1f}MB > "
                f"{_MAX_PER_FILE_BYTES / (1024 * 1024):.0f}MB)."
            ),
        )

    suffix = f".{file_format}" if file_format else ".dat"
    fd, temp_path = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(file_bytes)

        if file_format in ("csv", "tsv", "txt"):
            kwargs = dict(polars_kwargs)
            if file_format == "tsv" and "separator" not in kwargs:
                kwargs["separator"] = "\t"
            # Backfill the NA defaults for DCs created before this default
            # landed. R-emitted CSVs (DESeq2/edgeR/limma/ANCOM-BC) write `NA`
            # for missing values; without this, padj/log2FoldChange are
            # inferred as String and dtype-strict viz validators reject them.
            kwargs.setdefault("null_values", ["NA", "NaN", ""])
            return pl.read_csv(temp_path, **kwargs)
        if file_format == "parquet":
            return pl.read_parquet(temp_path, **polars_kwargs)
        if file_format == "feather":
            return pl.read_ipc(temp_path, **polars_kwargs)
        if file_format in ("xls", "xlsx"):
            return pl.read_excel(temp_path, **polars_kwargs)
        raise HTTPException(status_code=400, detail=f"Unsupported table file format: {file_format}")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Failed to parse {filename} as {file_format}: {exc}",
        )
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass


def _align_and_concat(frames: list[pl.DataFrame]) -> pl.DataFrame:
    """Schema-align (Utf8 on conflict, null-fill missing) and vertical-concat.

    Mirrors the behavior of cli/utils/deltatables.py:align_lazy_schemas so the
    resulting delta has the same shape it would if the CLI had reaggregated.
    """
    unified: dict[str, Any] = {}
    schemas: list[dict[str, Any]] = []
    for df in frames:
        schema = dict(df.schema)
        schemas.append(schema)
        for col, dtype in schema.items():
            if col not in unified:
                unified[col] = dtype
            elif unified[col] != dtype:
                unified[col] = pl.Utf8

    aligned: list[pl.DataFrame] = []
    for df, schema in zip(frames, schemas):
        exprs = []
        for col, dtype in unified.items():
            if col in schema:
                exprs.append(pl.col(col).cast(dtype).alias(col))
            else:
                exprs.append(pl.lit(None).cast(dtype).alias(col))
        aligned.append(df.select(exprs))

    combined = pl.concat(aligned)
    return combined.with_columns(
        pl.lit(datetime.now().strftime("%Y-%m-%d %H:%M:%S")).alias("aggregation_time")
    )


def _bump_table_dc_aggregation(
    data_collection_id: str,
    current_user,
    delta_location: str,
    combined_df: pl.DataFrame,
    *,
    write_mode: str | None = None,
    trigger: str | None = None,
    delta_version: int | None = None,
    columns_specs: list | None = None,
    provenance: dict | None = None,
) -> int:
    """Append a new Aggregation row + return the new aggregation_version.

    Mirrors the upsert path in deltatables_endpoints/routes.py:upsert_deltatable
    so render_multiqc / render_table cache keys (which salt with the latest
    aggregation_version) bump correctly. ``columns_specs`` is empty unless the
    caller changed the columns: readers then keep the latest entry that has some.
    ``provenance`` is what a CLI writer observed about its commit
    (``commit_provenance``): its digest, rows added and run tags are kept, as
    the upsert route keeps them.
    """
    dc_oid = ObjectId(data_collection_id)
    query_dt = deltatables_collection.find_one({"data_collection_id": dc_oid})
    if query_dt:
        deltatable = DeltaTableAggregated.from_mongo(query_dt)
        version = (
            1 if not deltatable.aggregation else deltatable.aggregation[-1].aggregation_version + 1
        )
    else:
        deltatable = DeltaTableAggregated(
            data_collection_id=PyObjectId(str(dc_oid)),
            delta_table_location=delta_location,
        )
        version = 1

    user_doc = users_collection.find_one({"_id": ObjectId(current_user.id)})
    if not user_doc:
        raise HTTPException(status_code=404, detail="Current user not found.")
    user = User.from_mongo(user_doc)
    userbase = user.turn_to_userbase()

    final_hash = new_aggregation_hash(
        delta_location, delta_identity_hash(delta_location, polars_s3_config)
    )

    deltatable.aggregation.append(
        Aggregation(
            aggregation_time=datetime.now(),
            aggregation_by=userbase,
            aggregation_version=version,
            aggregation_hash=final_hash,
            aggregation_columns_specs=columns_specs or [],
            write_mode=write_mode,
            trigger=trigger,
            delta_version=delta_version,
            rows_total=combined_df.height,
            **_provenance_fields(provenance),
        )
    )

    deltatables_collection.update_one(
        {"data_collection_id": dc_oid},
        {
            "$set": {
                "delta_table_location": delta_location,
                "aggregation": [a.mongo() for a in deltatable.aggregation],
            }
        },
        upsert=True,
    )
    return version


def _provenance_fields(provenance: dict | None) -> dict[str, Any]:
    """The commit facts of ``provenance`` an ``Aggregation`` records beyond the basics."""
    if not provenance:
        return {}
    fields: dict[str, Any] = {
        key: provenance[key]
        for key in ("rows_added", "files_added", "content_digest", "ingestion_run_id")
        if provenance.get(key) is not None
    }
    if provenance.get("run_tags"):
        fields["run_tags"] = list(provenance["run_tags"])
    timestamp = provenance.get("delta_commit_timestamp")
    if timestamp:
        fields["delta_commit_timestamp"] = (
            datetime.fromisoformat(timestamp) if isinstance(timestamp, str) else timestamp
        )
    return fields


def _invalidate_table_caches_for_dc(dc_id: str) -> None:
    """Drop cached DataFrames + figure variants for a Table DC after mutation."""
    try:
        from depictio.api.v1.deltatables_utils import invalidate_data_collection_cache

        dropped_dfs = invalidate_data_collection_cache(dc_id)
        logger.info(f"Table DC invalidate dc={dc_id}: dropped {dropped_dfs} dataframe key(s)")
    except Exception as exc:
        logger.warning(f"Dataframe cache invalidation failed for dc={dc_id}: {exc}")

    # Belt-and-braces: tables don't currently use the multiqc figure cache,
    # but joined / derived components keyed by `dc=<id>` would benefit. The
    # delete_pattern is a substring match and a no-op when no keys exist.
    try:
        from depictio.api.cache import get_cache

        get_cache().delete_pattern(f"dc={dc_id}")
    except Exception as exc:
        logger.warning(f"Figure cache invalidation failed for dc={dc_id}: {exc}")


def commit_table_frame(
    *,
    data_collection_id: str,
    frame: pl.DataFrame,
    current_user,
    write_mode: str,
    trigger: str | None = None,
    dc_for_specs: dict | None = None,
    join_reports: list | None = None,
) -> tuple[int, int | None]:
    """Overwrite a Table DC's Delta table with ``frame`` and publish the change.

    The one write path of the table-management routes (append, replace, cell
    edits, file merges, restored versions): write a new Delta commit, record an
    aggregation entry (which salts every DataFrame cache key with the new
    ``aggregation_version``), drop the cached frames, and rebuild the joins
    that read this table. Returns ``(aggregation_version, delta_version)``.

    ``dc_for_specs``, the data collection document, also records the columns of
    the new table: without it the entry holds no specs and readers of the schema
    (the dashboard builder) keep the previous columns. ``join_reports``, when
    given, receives the rebuild report of each join that read the table, for
    the caller to return (a join that could not follow is the reader's to know).
    """
    from deltalake import DeltaTable

    delta_loc = _delta_location_for(data_collection_id)
    frame.write_delta(
        delta_loc,
        storage_options=polars_s3_config,
        delta_write_options={"schema_mode": "overwrite"},
        mode="overwrite",
    )
    try:
        delta_version: int | None = DeltaTable(
            delta_loc, storage_options=polars_s3_config
        ).version()
    except Exception as exc:
        logger.debug(f"Delta version of {delta_loc} unreadable after write: {exc}")
        delta_version = None

    new_version = _bump_table_dc_aggregation(
        data_collection_id,
        current_user,
        delta_loc,
        frame,
        write_mode=write_mode,
        trigger=trigger,
        delta_version=delta_version,
        columns_specs=_columns_specs(data_collection_id, frame, dc_for_specs),
    )
    _invalidate_table_caches_for_dc(data_collection_id)
    reports = _rebuild_joins_reading(data_collection_id, current_user)
    if join_reports is not None:
        join_reports.extend(reports)
    return new_version, delta_version


def _rebuild_joins_reading(data_collection_id: str, current_user) -> list[dict]:
    """Re-run the joins reading this table, so a joined table follows its sources.

    Never raises: the table's own write already went through, and a join that
    could not follow says so on the project (``last_error``) and in the
    returned reports (``{join, status, error?, rows?}``), which the write
    routes answer as ``joins``.
    """
    from depictio.api.v1.endpoints.joins_endpoints.service import rebuild_after_write

    return rebuild_after_write(data_collection_id, current_user)


def _columns_specs(data_collection_id: str, frame: pl.DataFrame, dc: dict | None) -> list | None:
    """The specs of ``frame``, or None: a table written without them stays readable."""
    if dc is None:
        return None
    from depictio.api.v1.endpoints.deltatables_endpoints.utils import (
        precompute_columns_specs,
        previous_column_types,
    )
    from depictio.api.v1.utils import agg_functions

    try:
        properties = (dc.get("config") or {}).get("dc_specific_properties") or {}
        return precompute_columns_specs(
            frame.lazy(),
            agg_functions,
            {"config": {"dc_specific_properties": properties}},
            previous_types=previous_column_types(
                deltatables_collection.find_one(
                    {"data_collection_id": ObjectId(data_collection_id)}
                )
            ),
        )
    except Exception as exc:
        logger.warning(f"Column specs not recorded for dc={data_collection_id}: {exc}")
        return None


def _process_table_uploads(
    *,
    data_collection_id: str,
    decoded_files: list[tuple[bytes, str]],
    current_user,
    mode: str,
) -> dict:
    """Common path for append (mode='append') and replace (mode='replace').

    Append reads the existing delta first and concats with the uploads;
    replace skips the read and writes only the uploads. Both paths overwrite
    the delta and bump the aggregation version.
    """
    if mode not in ("append", "replace"):
        raise ValueError(f"Unsupported mode: {mode!r}")
    if not decoded_files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    total_bytes = sum(len(b) for b, _ in decoded_files)
    if total_bytes > _MAX_TOTAL_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"Total upload size {total_bytes / (1024 * 1024):.1f}MB exceeds "
                f"{_MAX_TOTAL_BYTES / (1024 * 1024):.0f}MB limit."
            ),
        )

    project_doc, dc_dict = _load_table_dc(data_collection_id, current_user)

    # Best-effort ingestion-run ledger so UI uploads show in the admin
    # "Ingestion" pane next to CLI runs. Monitoring failures never block upload.
    run_id = _begin_ui_ingestion_run(
        mode=mode,
        data_collection_id=data_collection_id,
        current_user=current_user,
        project_id=str(project_doc["_id"]) if project_doc.get("_id") else None,
        project_name=project_doc.get("name"),
    )
    try:
        result = _write_table_upload(
            data_collection_id=data_collection_id,
            decoded_files=decoded_files,
            current_user=current_user,
            mode=mode,
            dc_dict=dc_dict,
        )
    except Exception as exc:
        _finish_ui_ingestion_run(run_id, "failed", error=str(exc))
        raise
    _finish_ui_ingestion_run(
        run_id,
        "success",
        detail=(
            f"DC {data_collection_id}: {result['rows_added']} row(s) added, "
            f"{result['rows_total']} total"
        ),
    )
    return result


def _begin_ui_ingestion_run(
    *,
    mode: str,
    data_collection_id: str,
    current_user,
    project_id: str | None = None,
    project_name: str | None = None,
) -> str | None:
    """Best-effort: open an ingestion-run ledger record for a UI table upload.

    ``project_id`` is the project owning the collection: without it the run
    never shows in that project's ingestion history.

    Mirrors the CLI ``/monitoring/ingestion/start`` write so UI uploads appear in
    the admin "Ingestion" pane alongside CLI runs. Never raises — monitoring must
    not be able to break a real upload.
    """
    monitoring = getattr(settings, "monitoring", None)
    if monitoring is None or not getattr(monitoring, "enabled", False):
        return None
    try:
        import socket
        import uuid

        from depictio.api.v1.monitoring import store
        from depictio.models.models.monitoring import IngestionRun

        run_id = str(uuid.uuid4())
        store.create_ingestion_run(
            IngestionRun(
                run_id=run_id,
                source="ui",
                command=f"ui-{mode}",
                cli_instance_label="Web UI",
                cli_hostname=socket.gethostname(),
                user_id=str(getattr(current_user, "id", "") or "") or None,
                email=getattr(current_user, "email", None),
                project_id=project_id,
                project_name=project_name,
                trigger="ui",
                status="running",
            )
        )
        return run_id
    except Exception as exc:
        logger.debug(f"UI ingestion-run start not recorded: {exc}")
        return None


def _finish_ui_ingestion_run(
    run_id: str | None,
    status: str,
    *,
    detail: str | None = None,
    error: str | None = None,
) -> None:
    """Best-effort close of a UI ingestion-run record. Never raises."""
    if not run_id:
        return
    try:
        from depictio.api.v1.monitoring import store
        from depictio.models.models.monitoring import IngestionStep

        steps = [IngestionStep(name="upload", status=status, detail=detail).model_dump()]
        store.finish_ingestion_run(
            run_id, status=status, steps=steps, error=error, finished_at=datetime.now()
        )
    except Exception as exc:
        logger.debug(f"UI ingestion-run finish not recorded: {exc}")


def _write_table_upload(
    *,
    data_collection_id: str,
    decoded_files: list[tuple[bytes, str]],
    current_user,
    mode: str,
    dc_dict: dict,
) -> dict:
    """Read the uploaded files, optionally merge with the existing delta, write it
    back, and bump the aggregation version. Pure ingestion work — the caller owns
    validation and ingestion-run bookkeeping."""
    dc_props = (dc_dict.get("config") or {}).get("dc_specific_properties") or {}
    file_format = (dc_props.get("format") or "csv").lower()
    polars_kwargs = dict(dc_props.get("polars_kwargs") or {})

    new_dfs = [
        _read_uploaded_table(fb, fn or "upload.dat", file_format, polars_kwargs)
        for fb, fn in decoded_files
    ]

    delta_loc = _delta_location_for(data_collection_id)

    rows_before = 0
    frames: list[pl.DataFrame] = []
    if mode == "append":
        try:
            existing_df = pl.read_delta(delta_loc, storage_options=polars_s3_config)
            rows_before = existing_df.height
            cols_to_drop = [c for c in _CLI_AUGMENTED_COLUMNS if c in existing_df.columns]
            if cols_to_drop:
                existing_df = existing_df.drop(cols_to_drop)
            frames.append(existing_df)
        except Exception as exc:
            # No existing delta yet (first ingest never ran, or table was
            # cleared) — proceed as if replace.
            logger.info(
                f"Append: no readable existing delta at {delta_loc} "
                f"({type(exc).__name__}: {exc}); treating as initial write."
            )

    frames.extend(new_dfs)
    combined_df = _align_and_concat(frames)

    joins: list[dict] = []
    new_version, _ = commit_table_frame(
        data_collection_id=data_collection_id,
        frame=combined_df,
        current_user=current_user,
        write_mode="append" if mode == "append" else "overwrite",
        trigger="ui",
        dc_for_specs=dc_dict,
        join_reports=joins,
    )

    rows_added = combined_df.height - rows_before
    return {
        "success": True,
        # Shown as is in the web UI: plain words, the counts that matter.
        "message": (
            f"Data replaced ({_rows(combined_df.height)})."
            if mode == "replace"
            else f"{_rows(rows_added)} added ({combined_df.height} in all)."
        ),
        "data_collection_id": data_collection_id,
        "rows_total": combined_df.height,
        "rows_added": rows_added,
        "aggregation_version": new_version,
        "joins": joins,
    }


def _rows(n: int) -> str:
    return f"{n} row" if n == 1 else f"{n} rows"


def append_table_uploads(
    *,
    data_collection_id: str,
    decoded_files: list[tuple[bytes, str]],
    current_user,
) -> dict:
    """Append uploads to an existing Table DC (preserves existing rows)."""
    return _process_table_uploads(
        data_collection_id=data_collection_id,
        decoded_files=decoded_files,
        current_user=current_user,
        mode="append",
    )


def replace_table_uploads(
    *,
    data_collection_id: str,
    decoded_files: list[tuple[bytes, str]],
    current_user,
) -> dict:
    """Replace all data in a Table DC with the new uploads."""
    return _process_table_uploads(
        data_collection_id=data_collection_id,
        decoded_files=decoded_files,
        current_user=current_user,
        mode="replace",
    )


def clear_table_data(*, data_collection_id: str, current_user) -> dict:
    """Wipe a Table DC's delta on S3 + Mongo aggregation, keeping the DC config.

    Mirrors the MultiQC clear semantics: the data collection definition stays
    so existing dashboard components keep their dc_id reference, but every
    row is gone until the next append/replace.
    """
    _load_table_dc(data_collection_id, current_user)

    delta_loc = _delta_location_for(data_collection_id)
    bucket = settings.s3.bucket
    s3_prefix = data_collection_id  # delta_loc is s3://{bucket}/{dc_id}/...
    deleted_s3_count = 0
    try:
        paginator = s3_client.get_paginator("list_objects_v2")
        pages = paginator.paginate(Bucket=bucket, Prefix=s3_prefix + "/")
        objects_to_delete = [
            {"Key": obj["Key"]} for page in pages for obj in page.get("Contents", []) or []
        ]
        if objects_to_delete:
            delete_keys(s3_client, bucket, (o["Key"] for o in objects_to_delete))
            deleted_s3_count = len(objects_to_delete)
            logger.info(f"Cleared {deleted_s3_count} S3 object(s) under {delta_loc}")
        else:
            logger.info(f"Clear: no S3 objects found under {delta_loc}")
    except Exception as exc:
        logger.warning(f"Clear: S3 cleanup at {delta_loc} failed: {exc}")

    dc_oid = ObjectId(data_collection_id)
    delete_result = deltatables_collection.delete_many({"data_collection_id": dc_oid})
    deleted_mongo = int(getattr(delete_result, "deleted_count", 0) or 0)
    _invalidate_table_caches_for_dc(data_collection_id)
    joins = _rebuild_joins_reading(data_collection_id, current_user)

    return {
        "success": True,
        "message": "All rows deleted.",
        "data_collection_id": data_collection_id,
        "deleted_s3_count": deleted_s3_count,
        "deleted_mongo_count": deleted_mongo,
        "joins": joins,
    }
