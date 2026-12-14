import csv
import json
import os
import shutil
import tempfile
import time
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from bson import ObjectId
from fastapi import HTTPException

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.db import deltatables_collection, projects_collection, tokens_collection
from depictio.api.v1.endpoints.projects_endpoints.publish_lock import assert_project_unlocked
from depictio.api.v1.permissions import build_access_query, get_user_group_ids, has_permission
from depictio.models.models.base import PyObjectId, convert_objectid_to_str
from depictio.models.models.data_collections import DataOrigin
from depictio.models.s3_access import ProjectS3Config
from depictio.models.s3_utils import delete_keys
from depictio.models.timestamps import utc_now_naive


def generate_join_dict(workflow: dict, project: dict | None = None) -> dict[str, dict[str, dict]]:
    """
    Generate join dictionary from project-level joins (new approach).

    Args:
        workflow: Workflow dict with data_collections
        project: Project dict with joins[] array (optional for backward compatibility)

    Returns:
        {
            "workflow_id": {
                "result_dc_id": {
                    "how": "inner",
                    "on_columns": ["col1", "col2"],
                    "dc_tags": ["left_dc_tag", "right_dc_tag"],
                    "join_name": "penguins_complete",
                    "description": "Complete penguin dataset"
                }
            }
        }
    """
    workflow_id = str(workflow.get("_id", workflow.get("id", "")))
    workflow_name = workflow.get("name", "")
    join_details_map: dict[str, dict[str, dict]] = {workflow_id: {}}

    # If no project provided or no joins defined, return empty
    if not project or "joins" not in project:
        return join_details_map

    project_joins = project.get("joins", [])

    for join_def in project_joins:
        join_name = join_def.get("name", "unnamed")
        join_workflow_name = join_def.get("workflow_name", "")
        result_dc_id = join_def.get("result_dc_id")

        # Skip if join is for a different workflow
        if join_workflow_name and join_workflow_name != workflow_name:
            continue

        # Skip if join hasn't been executed yet (no result_dc_id)
        if not result_dc_id:
            logger.warning(f"Join '{join_name}' skipped: no result_dc_id (join not executed)")
            continue

        # Create join entry with result_dc_id as the key
        join_details_map[workflow_id][str(result_dc_id)] = {
            "how": join_def.get("how", "inner"),
            "on_columns": join_def.get("on_columns", []),
            "dc_tags": [join_def.get("left_dc", ""), join_def.get("right_dc", "")],
            "join_name": join_name,
            "description": join_def.get("description", ""),
        }
        logger.info(f"Added join '{join_name}' to result dict")

    return join_details_map


async def _get_data_collection_specs(data_collection_id: PyObjectId, current_user) -> dict:
    """Core function to retrieve data collection specifications.

    Args:
        data_collection_id: ObjectId of the data collection
        current_user: User object with permissions

    Returns:
        dict: Data collection specifications

    Raises:
        HTTPException: If data collection not found or access denied
    """
    try:
        data_collection_oid = ObjectId(data_collection_id)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

    group_ids = [] if current_user.is_admin else get_user_group_ids(current_user.id)

    # Use MongoDB aggregation to directly retrieve the specific data collection
    pipeline = [
        # Match projects containing this collection and with appropriate permissions
        {
            "$match": {
                "workflows.data_collections._id": data_collection_oid,
                **build_access_query(current_user, "viewer", group_ids),
            }
        },
        # Unwind the workflows array
        {"$unwind": "$workflows"},
        # Unwind the data_collections array
        {"$unwind": "$workflows.data_collections"},
        # Match the specific data collection ID
        {"$match": {"workflows.data_collections._id": data_collection_oid}},
        # Return only the data collection
        {"$replaceRoot": {"newRoot": "$workflows.data_collections"}},
    ]

    result = list(projects_collection.aggregate(pipeline))

    if not result:
        raise HTTPException(status_code=404, detail="Data collection not found or access denied.")

    return convert_objectid_to_str(result[0])


def _delete_orphan_links_for_dc(data_collection_id: str) -> int:
    """Remove any project.links[] entry referencing this DC as source/target.

    Returns the number of projects whose links array was modified.
    """
    orphan_query = {
        "$or": [
            {"source_dc_id": data_collection_id},
            {"target_dc_id": data_collection_id},
        ]
    }
    result = projects_collection.update_many(
        {"links": {"$elemMatch": orphan_query}},
        {"$pull": {"links": orphan_query}},
    )
    return result.modified_count


async def _get_data_collection_polars_schema(
    data_collection_id: PyObjectId, current_user
) -> dict[str, str]:
    """Return the polars/Delta schema of a data collection as ``{column: dtype_name}``.

    Reads the schema directly from the Delta-table metadata without scanning
    rows (cheap, suitable for editor-time binding validation in
    depictio/models/components/advanced_viz/schemas.py).
    """
    # Auth + existence: reuse the existing specs path to enforce permissions.
    await _get_data_collection_specs(data_collection_id, current_user)

    try:
        dc_oid = ObjectId(data_collection_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # The Mongo lookup and the Delta log read block for ~170 ms against S3; on
    # the event loop they stall every other request, and a dashboard asks for
    # one schema per collection when a view on runs is on.
    import asyncio

    return await asyncio.to_thread(_read_polars_schema, dc_oid)


def _read_polars_schema(dc_oid: ObjectId) -> dict[str, str]:
    from depictio.api.v1.db import deltatables_collection

    dt_doc = deltatables_collection.find_one({"data_collection_id": dc_oid})
    if not dt_doc:
        raise HTTPException(
            status_code=404,
            detail="Data collection has no materialised Delta table yet.",
        )
    delta_location = dt_doc.get("delta_table_location")
    if not delta_location:
        raise HTTPException(status_code=404, detail="Delta-table location is missing.")

    import pyarrow as pa
    from deltalake import DeltaTable

    from depictio.api.v1.s3 import polars_s3_config

    try:
        dt = DeltaTable(delta_location, storage_options=polars_s3_config)
        # deltalake 1.x renamed ``Schema.to_pyarrow()`` to ``Schema.to_arrow()``.
        # The pinned/deployed runtime is 1.6.0 (uses ``to_arrow``) but a dev venv
        # may still be on 0.24.x (only ``to_pyarrow``), so accept either. Keep the
        # read inside the guard so any future API drift surfaces as a clean 500
        # instead of a raw AttributeError traceback.
        schema = dt.schema()
        to_arrow = getattr(schema, "to_arrow", None) or getattr(schema, "to_pyarrow")
        arrow_schema = to_arrow()
        # deltalake 1.x's ``to_arrow()`` returns arro3 Arrow types, whose DataType
        # objects lack the ``.id`` attribute that ``pyarrow.types.is_*`` introspection
        # relies on (below). Coerce to a real ``pyarrow.Schema`` via the Arrow
        # PyCapsule protocol so the dtype mapping works on both deltalake 0.24
        # (already pyarrow) and 1.6 (arro3).
        if not isinstance(arrow_schema, pa.Schema):
            arrow_schema = pa.schema(arrow_schema)
    except Exception as exc:
        logger.warning(
            f"polars_schema: cannot read delta schema at {delta_location}: "
            f"{type(exc).__name__}: {exc}"
        )
        raise HTTPException(
            status_code=500,
            detail=f"Unable to read Delta schema ({type(exc).__name__}).",
        ) from exc

    # Stringify pyarrow dtypes into the polars naming convention expected by
    # validate_binding(): polars uses CamelCase ("Float64", "Int64", "Utf8"/"String").
    return {field.name: _pyarrow_to_polars_dtype_name(field.type) for field in arrow_schema}


def _pyarrow_to_polars_dtype_name(pa_type) -> str:
    """Map a pyarrow DataType to the polars dtype string."""
    import pyarrow as pa

    if pa.types.is_string(pa_type) or pa.types.is_large_string(pa_type):
        return "String"
    if pa.types.is_int8(pa_type):
        return "Int8"
    if pa.types.is_int16(pa_type):
        return "Int16"
    if pa.types.is_int32(pa_type):
        return "Int32"
    if pa.types.is_int64(pa_type):
        return "Int64"
    if pa.types.is_uint8(pa_type):
        return "UInt8"
    if pa.types.is_uint16(pa_type):
        return "UInt16"
    if pa.types.is_uint32(pa_type):
        return "UInt32"
    if pa.types.is_uint64(pa_type):
        return "UInt64"
    if pa.types.is_float32(pa_type):
        return "Float32"
    if pa.types.is_float64(pa_type):
        return "Float64"
    if pa.types.is_boolean(pa_type):
        return "Boolean"
    if pa.types.is_date(pa_type):
        return "Date"
    if pa.types.is_timestamp(pa_type):
        return "Datetime"
    return str(pa_type)


def _project_with_dc_access(dc_oid: ObjectId, current_user, required: str) -> dict:
    """The project holding this data collection, if the user holds ``required`` on it.

    Goes through the permissions chokepoint, so a group role counts and a sysadmin
    passes. A missing data collection and a forbidden one answer the same 404, as
    the three write endpoints below always have, so the response does not tell a
    caller which data collections exist.

    The previous predicate was owners-or-direct-viewers: an editor was refused
    while a viewer could rename or delete.
    """
    project = projects_collection.find_one({"workflows.data_collections._id": dc_oid})
    group_ids = (
        [] if getattr(current_user, "is_admin", False) else get_user_group_ids(current_user.id)
    )
    if not project or not has_permission(project, current_user, required, group_ids):
        raise HTTPException(status_code=404, detail="Data collection not found or access denied")
    if required != "viewer":
        assert_project_unlocked(project)
    return project


async def _delete_data_collection_by_id(data_collection_id: str, current_user) -> dict:
    """Core function to delete a data collection by its ID.

    Args:
        data_collection_id: String ID of the data collection
        current_user: User object with permissions

    Returns:
        dict: Success message

    Raises:
        HTTPException: If data collection not found or access denied
    """
    try:
        data_collection_oid = ObjectId(data_collection_id)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Irreversible (the data under the collection's S3 prefix goes with it), so
    # owner level, like deleting a dashboard or a project.
    project = _project_with_dc_access(data_collection_oid, current_user, "owner")

    from depictio.api.v1.endpoints.joins_endpoints.service import join_producing, joins_reading

    readers = joins_reading(project, data_collection_id)
    if readers:
        raise HTTPException(
            status_code=409,
            detail=f"Join(s) {', '.join(readers)} read this table: delete them first.",
        )

    # Remove the data collection from the project
    result = projects_collection.update_one(
        {"_id": project["_id"]},
        {"$pull": {"workflows.$[].data_collections": {"_id": data_collection_oid}}},
    )

    if result.modified_count == 0:
        raise HTTPException(status_code=404, detail="Data collection not found")

    # A joined table deleted on its own takes its join along, or the next
    # change of a source would write it back.
    produced_by = join_producing(project, data_collection_id)
    if produced_by:
        projects_collection.update_one(
            {"_id": project["_id"]}, {"$pull": {"joins": {"name": produced_by}}}
        )

    links_pulled = _delete_orphan_links_for_dc(data_collection_id)
    if links_pulled:
        logger.info(
            f"Removed orphan cross-DC links from {links_pulled} project(s) after deleting DC {data_collection_id}"
        )

    # Its aggregation record goes with it: a table created again under this id
    # (a joined table, whose id follows the join's name) starts a history of
    # its own instead of continuing the deleted one's.
    deltatables_collection.delete_many({"data_collection_id": data_collection_oid})

    # Cleanup associated S3 data and Delta tables
    await _cleanup_s3_delta_table(data_collection_id)

    return {"message": "Data collection deleted successfully"}


async def _update_data_collection_name(
    data_collection_id: str, new_name: str, current_user
) -> dict:
    """Core function to update data collection name.

    Args:
        data_collection_id: String ID of the data collection
        new_name: New name for the data collection
        current_user: User object with permissions

    Returns:
        dict: Success message

    Raises:
        HTTPException: If data collection not found or access denied
    """
    if not new_name:
        raise HTTPException(status_code=400, detail="new_name is required")

    try:
        data_collection_oid = ObjectId(data_collection_id)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Metadata only and undone by renaming back: editor level, like creating a
    # data collection or editing a dashboard.
    project = _project_with_dc_access(data_collection_oid, current_user, "editor")

    from depictio.api.v1.endpoints.joins_endpoints.service import retarget_joins, sides_reading

    join_sides = sides_reading(project, data_collection_id)

    # Update the data collection name in the project
    result = projects_collection.update_one(
        {"_id": project["_id"], "workflows.data_collections._id": data_collection_oid},
        {"$set": {"workflows.$[].data_collections.$[dc].data_collection_tag": new_name}},
        array_filters=[{"dc._id": data_collection_oid}],
    )

    if result.modified_count == 0:
        raise HTTPException(status_code=404, detail="Data collection not found")
    retarget_joins(project["_id"], data_collection_id, join_sides)

    return {"message": f"Data collection name updated to '{new_name}' successfully"}


async def _update_dc_specific_properties(
    data_collection_id: str, properties: dict, current_user
) -> dict:
    """Update dc_specific_properties fields for a data collection.

    Performs a partial update: only the keys present in *properties* are
    modified; existing keys that are not mentioned are left untouched.

    Args:
        data_collection_id: String ID of the data collection.
        properties: Dict of field-name → value to set inside dc_specific_properties.
        current_user: Authenticated user object.

    Returns:
        dict with a success message.

    Raises:
        HTTPException: 400/404 on bad input or missing DC.
    """
    if not properties:
        raise HTTPException(status_code=400, detail="properties dict must not be empty")

    try:
        dc_oid = ObjectId(data_collection_id)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Keys become path segments of the $set below: a dot or a dollar sign would
    # reach outside the property being named.
    bad_keys = [k for k in properties if not isinstance(k, str) or not k or "." in k or "$" in k]
    if bad_keys:
        raise HTTPException(status_code=400, detail=f"Invalid property name(s): {bad_keys}")

    # Editor level: the MultiQC creation flow runs this with the editor's own
    # token, and the CLI calls it while processing a collection.
    project = _project_with_dc_access(dc_oid, current_user, "editor")

    # Build $set paths for each property key
    set_fields = {
        f"workflows.$[].data_collections.$[dc].config.dc_specific_properties.{key}": value
        for key, value in properties.items()
    }

    result = projects_collection.update_one(
        {"_id": project["_id"], "workflows.data_collections._id": dc_oid},
        {"$set": set_fields},
        array_filters=[{"dc._id": dc_oid}],
    )

    # Not modified_count: a refresh stores the values already there, and that succeeds.
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Data collection not found")

    logger.info(
        f"Updated dc_specific_properties for DC {data_collection_id}: {list(properties.keys())}"
    )
    return {"message": "dc_specific_properties updated successfully"}


async def _cleanup_s3_delta_table(data_collection_id: str) -> None:
    """Core function to cleanup S3 Delta table objects.

    Args:
        data_collection_id: String ID of the data collection
    """
    try:
        import boto3
        from botocore.exceptions import ClientError

        # Initialize S3 client for the configured store
        s3_client = boto3.client(
            "s3",
            endpoint_url=settings.s3.endpoint_url,
            aws_access_key_id=settings.s3.aws_access_key_id,
            aws_secret_access_key=settings.s3.aws_secret_access_key,
            region_name="us-east-1",
        )

        # Delta table is stored with data_collection_id as the key
        delta_table_prefix = data_collection_id
        bucket_name = settings.s3.bucket

        # Delete all objects in the Delta table directory
        logger.info(f"Deleting Delta table for data collection: {data_collection_id}")
        response = s3_client.list_objects_v2(Bucket=bucket_name, Prefix=delta_table_prefix)

        if "Contents" in response:
            objects_to_delete = [{"Key": obj["Key"]} for obj in response["Contents"]]
            if objects_to_delete:
                delete_keys(s3_client, bucket_name, (o["Key"] for o in objects_to_delete))
                logger.info(
                    f"Deleted {len(objects_to_delete)} Delta table objects for data collection {data_collection_id}"
                )
            else:
                logger.info(
                    f"No Delta table objects found for data collection {data_collection_id}"
                )
        else:
            logger.info(f"No Delta table found for data collection {data_collection_id}")

    except ClientError as e:
        logger.error(
            f"Failed to delete S3 Delta table objects for data collection {data_collection_id}: {e}"
        )
        # Don't fail the entire operation if S3 cleanup fails, just log the error
    except Exception as e:
        logger.error(
            f"Unexpected error during S3 cleanup for data collection {data_collection_id}: {e}"
        )
        # Don't fail the entire operation if S3 cleanup fails, just log the error
    _forget_cached_reads(data_collection_id)


def _forget_cached_reads(data_collection_id: str) -> None:
    """Drop every cache of a deleted table: frames, option lists, open scans, schemas.

    After its files are gone, so no read in between caches them again. A table
    created later under the same id must not be answered from these.
    """
    try:
        from depictio.api.v1.deltatables_utils import invalidate_data_collection_cache

        invalidate_data_collection_cache(data_collection_id)
    except Exception as exc:  # noqa: BLE001 - the cache keys also change with the record
        logger.warning(f"Caches of deleted collection {data_collection_id} not dropped: {exc}")


_MAX_UPLOAD_BYTES = 50 * 1024 * 1024


def _build_polars_kwargs(
    file_format: str,
    separator: str,
    custom_separator: str | None,
    compression: str,
    has_header: bool,
    sheet_name: str | None = None,
) -> dict[str, Any]:
    """Mirror dash/api_calls._build_polars_kwargs — kept here so the API
    side has no Dash dependency.

    ``sheet_name`` picks the one sheet of an Excel workbook a collection reads
    (``pl.read_excel`` takes the first sheet without it).
    """
    polars_kwargs: dict[str, Any] = {}
    if file_format in ("xls", "xlsx") and sheet_name and sheet_name.strip():
        polars_kwargs["sheet_name"] = sheet_name
    if file_format in ("csv", "tsv"):
        if separator == "custom" and custom_separator:
            polars_kwargs["separator"] = custom_separator
        elif separator == "\t":
            polars_kwargs["separator"] = "\t"
        elif separator in (",", ";", "|"):
            polars_kwargs["separator"] = separator
        else:
            polars_kwargs["separator"] = "," if file_format == "csv" else "\t"
        polars_kwargs["has_header"] = has_header
        # R-emitted CSVs (DESeq2, edgeR, limma, ANCOM-BC, ...) write `NA` for
        # missing values. Without this, polars infers numeric columns like
        # padj / log2FoldChange as String and dtype-strict viz validators
        # (volcano, ma, qq) silently reject every row.
        polars_kwargs["null_values"] = ["NA", "NaN", ""]
    if compression and compression != "none":
        polars_kwargs["compression"] = compression
    return polars_kwargs


def _validate_coord_columns_in_file(
    file_path: str,
    file_format: str,
    polars_kwargs: dict[str, Any],
    lat_column: str,
    lon_column: str,
) -> None:
    """Raise HTTPException(400) if `lat_column` / `lon_column` aren't in the file header.

    Reads only the schema (no full table load) — cheap even on large uploads.
    """
    import polars as pl

    fmt = file_format.lower()
    try:
        if fmt in ("csv", "tsv"):
            # `pl.scan_csv` doesn't accept `compression`; filter to the kwargs
            # it understands so a gzipped CSV upload still validates.
            csv_kwargs = {
                k: v for k, v in polars_kwargs.items() if k in ("separator", "has_header")
            }
            columns = pl.scan_csv(file_path, **csv_kwargs).collect_schema().names()
        elif fmt == "parquet":
            columns = list(pl.read_parquet_schema(file_path).keys())
        elif fmt == "feather":
            columns = pl.scan_ipc(file_path).collect_schema().names()
        else:
            # xls/xlsx — fall back to a header read; rare path. The sheet the
            # collection reads, not the workbook's first.
            excel_kwargs = {k: v for k, v in polars_kwargs.items() if k == "sheet_name"}
            columns = list(pl.read_excel(file_path, **excel_kwargs).columns)
    except Exception as exc:
        # Log full context server-side, return a sanitized message to the client
        # so we don't leak temp filesystem paths.
        logger.warning(f"Coord column read failed for {file_path}: {exc}")
        raise HTTPException(
            status_code=400,
            detail="Could not read column names from the uploaded file.",
        )

    missing = [c for c in (lat_column, lon_column) if c not in columns]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Column(s) {missing} not found in uploaded file. Available columns: {columns}"
            ),
        )


def _user_can_edit_project(project_dict: dict, user_id: ObjectId, is_admin: bool) -> bool:
    if is_admin:
        return True
    user = SimpleNamespace(id=user_id, is_admin=False, is_anonymous=False)
    return has_permission(project_dict, user, "editor", get_user_group_ids(user_id))


def _editable_project_and_token(project_id: str, current_user) -> tuple[ObjectId, dict]:
    """The project's id and the user's full token document, for a create-DC flow.

    400 for a malformed id, 404 for an unknown project, 403 without edit
    permission, 401 when the user has no stored token: the CLI helpers call
    back into the API with it.
    """
    try:
        project_oid = ObjectId(project_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid project_id: {exc}")

    project_dict = projects_collection.find_one({"_id": project_oid})
    if not project_dict:
        raise HTTPException(status_code=404, detail="Project not found.")

    if not _user_can_edit_project(
        project_dict, current_user.id, getattr(current_user, "is_admin", False)
    ):
        raise HTTPException(
            status_code=403,
            detail="You don't have edit permission on this project.",
        )
    assert_project_unlocked(project_dict)

    full_token = _usable_user_token(current_user.id)
    if not full_token:
        raise HTTPException(status_code=401, detail="No API token on file for this user.")
    return project_oid, full_token


def origin_now(kind: str, location: str | None = None) -> DataOrigin:
    """Build a ``DataOrigin`` stamped with the current naive-UTC time.

    Shared by every route that creates a data collection, so ``added_at`` is
    always set the same way. ``kind`` is one of ``upload``, ``url``,
    ``folder``, ``run`` or ``manifest`` (validated by the model).
    """
    return DataOrigin(
        kind=kind,  # type: ignore[arg-type]
        location=location,
        added_at=utc_now_naive(),
    )


def _build_table_workflow(
    *,
    name: str,
    description: str,
    data_type: str,
    file_format: str,
    polars_kwargs: dict,
    lat_column: str | None,
    lon_column: str | None,
    scan,
    location: str,
    origin: DataOrigin | None = None,
):
    """Construct a single-DC Workflow wrapping a table DC read through ``scan``.

    ``origin`` records where the data came from (see ``origin_now``).

    ``lat_column`` and ``lon_column`` together make it a coordinates table.
    Returns ``(workflow, data_collection)``.
    """
    from depictio.models.models.data_collections import DataCollection, DataCollectionConfig
    from depictio.models.models.data_collections_types.table import DCTableConfig
    from depictio.models.models.data_collections_types.table_coordinates import (
        DCTableCoordinatesConfig,
    )

    if lat_column and lon_column:
        dc_table_config: DCTableConfig = DCTableCoordinatesConfig(
            format=file_format,
            polars_kwargs=polars_kwargs,
            keep_columns=[],
            columns_description={},
            lat_column=lat_column,
            lon_column=lon_column,
        )
    else:
        dc_table_config = DCTableConfig(
            format=file_format,
            polars_kwargs=polars_kwargs,
            keep_columns=[],
            columns_description={},
        )
    dc_config = DataCollectionConfig(
        type=data_type,
        metatype="metadata",
        scan=scan,
        dc_specific_properties=dc_table_config,
        origin=origin,
    )
    data_collection = DataCollection(
        data_collection_tag=name.strip(),
        description=description or "",
        config=dc_config,
    )

    return _wrap_in_workflow(name, location, data_collection), data_collection


def _wrap_in_workflow(name: str, location: str, data_collection):
    """A workflow holding ``data_collection`` alone.

    Basic projects can have many DCs in unique workflows; advanced projects
    have a real upstream pipeline so we still wrap in one workflow per DC.
    """
    from depictio.models.models.workflows import (
        Workflow,
        WorkflowConfig,
        WorkflowDataLocation,
        WorkflowEngine,
    )

    timestamp_ms = int(time.time() * 1000)
    workflow_tag = f"{name.strip()}_workflow_{timestamp_ms}"
    return Workflow(
        name=workflow_tag,
        workflow_tag=workflow_tag,
        engine=WorkflowEngine(name="python", version="3.12"),
        config=WorkflowConfig(),
        data_location=WorkflowDataLocation(structure="flat", locations=[location]),
        data_collections=[data_collection],
    )


def _push_workflow_and_ingest(
    *,
    project_oid: ObjectId,
    workflow,
    data_collection,
    name: str,
    current_user,
    full_token: dict,
    remote_storage_options: ProjectS3Config | None = None,
) -> dict:
    """Shared tail of the create-DC flows: atomically $push the workflow onto
    the project, then run scan + process via the CLI helpers, rolling the
    $push back on any failure.

    ``remote_storage_options`` carries the project's own storage settings
    for remote s3:// sources; None means the project has none, and such a
    source is then read only if it is public or on the instance's
    ``credentialed_s3_buckets`` list (never with the instance credentials).
    Uploads never set it: their source is a local temp file.

    Synchronous on purpose (see `_create_dc_from_upload`): the CLI helpers use
    a sync httpx client back into this same FastAPI process. Callers must
    dispatch via `asyncio.to_thread`.
    """
    from depictio.cli.cli.utils.helpers import process_data_collection_helper

    # Atomically append the new workflow onto the project document.
    push_result = projects_collection.update_one(
        {"_id": project_oid},
        {"$push": {"workflows": workflow.mongo()}},
    )
    if push_result.modified_count == 0:
        raise HTTPException(
            status_code=500,
            detail="Failed to attach workflow to project (no document modified).",
        )

    # From here on, any error must roll back the $push: otherwise a
    # failed scan/process leaves a ghost workflow in the project doc
    # with no delta table behind it.
    try:
        cli_config = _cli_config_with_token(current_user, full_token, remote_storage_options)

        scan_result = process_data_collection_helper(
            CLI_config=cli_config,
            wf=workflow,
            dc_id=str(data_collection.id),
            mode="scan",
        )
        if (scan_result or {}).get("result") != "success":
            raise HTTPException(
                status_code=500,
                detail=f"Scan failed: {(scan_result or {}).get('message', 'unknown error')}",
            )

        process_result = process_data_collection_helper(
            CLI_config=cli_config,
            wf=workflow,
            dc_id=str(data_collection.id),
            mode="process",
            command_parameters={"overwrite": True},
        )
        if (process_result or {}).get("result") != "success":
            raise HTTPException(
                status_code=500,
                detail=f"Processing failed: {(process_result or {}).get('message', 'unknown error')}",
            )
    except Exception:
        projects_collection.update_one(
            {"_id": project_oid},
            {"$pull": {"workflows": {"_id": ObjectId(str(workflow.id))}}},
        )
        # Re-raised as is: a refused or failed remote read (RemoteURLRejected,
        # RemoteFetchFailed, S3AccessError) reaches its handler in
        # depictio/api/main.py, which answers 400, 422 or 502 with a code.
        raise

    return {
        "success": True,
        "message": f"Data collection '{name.strip()}' created.",
        "data_collection_id": str(data_collection.id),
        "workflow_id": str(workflow.id),
    }


def _upload_basename(filename: str | None, fallback: str = "upload.dat") -> str:
    """The last segment of an upload's name, safe to join under a temp folder.

    A dropped folder sends ``run_1/table.csv`` as the file name, and the name is
    whatever the client says, so it is never used as a path.
    """
    name = os.path.basename((filename or "").replace("\\", "/"))
    return name if name not in ("", ".", "..") and "\x00" not in name else fallback


def _create_dc_from_upload(
    *,
    project_id: str,
    name: str,
    description: str,
    data_type: str,
    file_format: str,
    separator: str,
    custom_separator: str | None,
    compression: str,
    has_header: bool,
    file_bytes: bytes,
    filename: str,
    current_user,
    lat_column: str | None = None,
    lon_column: str | None = None,
    sheet_name: str | None = None,
) -> dict:
    """Create a basic-project data collection from an uploaded file.

    Synchronous on purpose: the CLI helpers it calls (process_data_collection_helper)
    use a sync httpx client to talk back to this same FastAPI process. Running this
    on the event loop would deadlock — the loop would be parked awaiting its own
    response. Callers must dispatch via `asyncio.to_thread`.
    """
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Empty file upload.")
    if len(file_bytes) > _MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"File too large ({len(file_bytes) / (1024 * 1024):.1f}MB > 50MB limit).",
        )
    if not name or not name.strip():
        raise HTTPException(status_code=400, detail="Data collection name is required.")

    # Localised imports: keep API import-time cheap and avoid pulling the
    # model graph until someone actually uploads.
    from depictio.models.models.data_collections import Scan, ScanSingle

    project_oid, full_token = _editable_project_and_token(project_id, current_user)

    temp_dir = tempfile.mkdtemp(prefix="depictio_upload_")
    try:
        temp_file_path = os.path.join(temp_dir, _upload_basename(filename))
        with open(temp_file_path, "wb") as fh:
            fh.write(file_bytes)
        logger.debug(f"Wrote {len(file_bytes)} bytes to {temp_file_path}")

        polars_kwargs = _build_polars_kwargs(
            file_format, separator, custom_separator, compression, has_header, sheet_name
        )
        if lat_column and lon_column:
            _validate_coord_columns_in_file(
                temp_file_path, file_format, polars_kwargs, lat_column, lon_column
            )

        workflow, data_collection = _build_table_workflow(
            name=name,
            description=description,
            data_type=data_type,
            file_format=file_format,
            polars_kwargs=polars_kwargs,
            lat_column=lat_column,
            lon_column=lon_column,
            scan=Scan(mode="single", scan_parameters=ScanSingle(filename=temp_file_path)),
            location=temp_dir,
            # The original name, never the temp path the bytes were written to.
            origin=origin_now("upload", _upload_basename(filename, "") or None),
        )

        return _push_workflow_and_ingest(
            project_oid=project_oid,
            workflow=workflow,
            data_collection=data_collection,
            name=name,
            current_user=current_user,
            full_token=full_token,
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


ASSET_KINDS = ("geojson", "phylogeny", "image")
_ASSET_MAX_PER_FILE_BYTES = 50 * 1024 * 1024
_IMAGE_COLUMN = "image_path"


def _phylogeny_format(text: str) -> str | None:
    """``"newick"`` or ``"nexus"`` from a tree file's text, None for anything else."""
    head = text.lstrip()
    if head[:6].upper() == "#NEXUS":
        return "nexus"
    return "newick" if head.startswith("(") and head.rstrip().endswith(";") else None


def _validate_geojson_bytes(body: bytes) -> None:
    try:
        document = json.loads(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Not valid JSON: {exc}") from exc
    if not isinstance(document, dict) or document.get("type") != "FeatureCollection":
        raise HTTPException(status_code=400, detail="A GeoJSON file must be a FeatureCollection.")


def _unique_image_names(files: list[tuple[bytes, str]], extensions: list[str]) -> list[str]:
    """Each image's file name, made unique; 400 for a file that is not an image."""
    used: set[str] = set()
    names: list[str] = []
    for _, filename in files:
        base = _upload_basename(filename)
        stem, ext = os.path.splitext(base)
        if ext.lower() not in extensions:
            raise HTTPException(status_code=400, detail=f"'{base}' is not a supported image.")
        candidate, n = base, 1
        while candidate.lower() in used:
            n += 1
            candidate = f"{stem}_{n}{ext}"
        used.add(candidate.lower())
        names.append(candidate)
    return names


def _create_asset_dc_from_uploads(
    *,
    project_id: str,
    name: str,
    description: str,
    kind: str,
    files: list[tuple[bytes, str]],
    current_user,
) -> dict:
    """Create a GeoJSON, phylogeny or image collection from uploaded files.

    The file-backed types the CLI ingests, for a browser that has only the bytes.
    One file for a map or a tree; for images, any number in one collection, with
    a generated manifest of one row per image.

    Synchronous, like the other create-DC flows: callers use ``asyncio.to_thread``.
    """
    from depictio.cli.cli.utils.deltatables import _s3_client
    from depictio.models.models.data_collections import (
        DataCollection,
        DataCollectionConfig,
        Scan,
        ScanSingle,
    )
    from depictio.models.models.data_collections_types.geojson import DCGeoJSONConfig
    from depictio.models.models.data_collections_types.image import (
        DEFAULT_IMAGE_EXTENSIONS,
        DCImageConfig,
    )
    from depictio.models.models.data_collections_types.phylogeny import (
        DCPhylogenyConfig,
        phylogeny_s3_key,
    )

    if kind not in ASSET_KINDS:
        raise HTTPException(status_code=400, detail=f"Unknown kind '{kind}'.")
    if not name or not name.strip():
        raise HTTPException(status_code=400, detail="Data collection name is required.")
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")
    if kind != "image" and len(files) != 1:
        raise HTTPException(status_code=400, detail=f"A {kind} collection takes one file.")
    for body, filename in files:
        if not body:
            raise HTTPException(status_code=400, detail=f"File '{filename}' is empty.")
        if len(body) > _ASSET_MAX_PER_FILE_BYTES:
            raise HTTPException(status_code=413, detail=f"File '{filename}' is over 50 MB.")

    properties: Any
    tree_format: str | None = None
    if kind == "geojson":
        _validate_geojson_bytes(files[0][0])
        properties = DCGeoJSONConfig()
    elif kind == "phylogeny":
        tree_format = _phylogeny_format(files[0][0].decode("utf-8", errors="replace"))
        if tree_format is None:
            raise HTTPException(status_code=400, detail="Not a Newick or Nexus tree.")
        properties = DCPhylogenyConfig(format=tree_format)  # type: ignore[arg-type]

    project_oid, full_token = _editable_project_and_token(project_id, current_user)
    cli_config = _cli_config_with_token(current_user, full_token, None)
    bucket = cli_config.s3_storage.bucket
    origin_name = _upload_basename(files[0][1]) if len(files) == 1 else f"{len(files)} files"

    temp_dir = tempfile.mkdtemp(prefix="depictio_asset_upload_")
    written_keys: list[str] = []
    client = None
    try:
        if kind == "image":
            extensions = [*DEFAULT_IMAGE_EXTENSIONS, ".tif"]
            image_names = _unique_image_names(files, extensions)
            prefix = f"images/{uuid4().hex}"
            client = _s3_client(cli_config)
            for (body, _), image_name in zip(files, image_names, strict=True):
                key = f"{prefix}/{image_name}"
                client.put_object(Bucket=bucket, Key=key, Body=body)
                written_keys.append(key)
            local_path = os.path.join(temp_dir, "images.csv")
            with open(local_path, "w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow([_IMAGE_COLUMN, "name"])
                writer.writerows((n, os.path.splitext(n)[0]) for n in image_names)
            properties = DCImageConfig(
                format="csv",
                polars_kwargs={"separator": ","},
                image_column=_IMAGE_COLUMN,
                s3_base_folder=f"s3://{bucket}/{prefix}/",
                supported_formats=extensions,
            )
        else:
            local_path = os.path.join(temp_dir, _upload_basename(files[0][1]))
            with open(local_path, "wb") as fh:
                fh.write(files[0][0])

        data_collection = DataCollection(
            data_collection_tag=name.strip(),
            description=description or "",
            config=DataCollectionConfig(
                type=kind,
                metatype="metadata",
                scan=Scan(mode="single", scan_parameters=ScanSingle(filename=local_path)),
                dc_specific_properties=properties,
                origin=origin_now("upload", origin_name),
            ),
        )
        workflow = _wrap_in_workflow(name, temp_dir, data_collection)

        if kind == "phylogeny":
            # The processor refuses a server path outside the data policy, and
            # a temp folder is one: the bytes go straight to the key the Newick
            # endpoint reads.
            key = phylogeny_s3_key(str(data_collection.id))
            client = _s3_client(cli_config)
            client.put_object(Bucket=bucket, Key=key, Body=files[0][0])
            written_keys.append(key)
            pushed = projects_collection.update_one(
                {"_id": project_oid}, {"$push": {"workflows": workflow.mongo()}}
            )
            if pushed.modified_count == 0:
                raise HTTPException(status_code=500, detail="Failed to attach workflow to project.")
            return {
                "success": True,
                "message": f"Data collection '{name.strip()}' created.",
                "data_collection_id": str(data_collection.id),
                "workflow_id": str(workflow.id),
            }

        return _push_workflow_and_ingest(
            project_oid=project_oid,
            workflow=workflow,
            data_collection=data_collection,
            name=name,
            current_user=current_user,
            full_token=full_token,
        )
    except Exception:
        if client is not None and written_keys:
            delete_keys(client, bucket, written_keys)
        raise
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _create_dc_from_url(
    *,
    project_id: str,
    name: str,
    description: str,
    data_type: str,
    file_format: str,
    separator: str,
    custom_separator: str | None,
    compression: str,
    has_header: bool,
    url: str,
    current_user,
    lat_column: str | None = None,
    lon_column: str | None = None,
) -> dict:
    """Create a data collection whose source is a single remote s3:// or https:// URL.

    Mirrors `_create_dc_from_upload` but with no temp file and no size cap:
    the scan stage registers the URL as the file location and the process
    stage reads it remotely (RFC remote-data-manifests, phase 1).

    Synchronous on purpose: the CLI helpers called downstream use a sync httpx
    client back into this same FastAPI process, so running this on the event
    loop would deadlock. Callers must dispatch via `asyncio.to_thread`.
    """
    from depictio.api.v1.remote_fetch import RemoteURLRejected, validate_remote_url

    if not name or not name.strip():
        raise HTTPException(status_code=400, detail="Data collection name is required.")
    try:
        validate_remote_url(url)
    except RemoteURLRejected as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # Localised imports: keep API import-time cheap and avoid pulling the
    # model graph until someone actually creates a URL-backed DC.
    from depictio.models.models.data_collections import Scan, ScanURL

    project_oid, full_token = _editable_project_and_token(project_id, current_user)

    # The project's own storage settings, the only credentials a private
    # s3:// URL is read with on the server. Resolved before the workflow $push
    # so an unusable config fails cleanly with nothing to roll back.
    from depictio.api.v1.endpoints.projects_endpoints.storage_config import (
        ProjectStorageUnusable,
        project_storage_for,
    )

    try:
        remote_storage_options = project_storage_for(project_oid)
    except ProjectStorageUnusable as exc:
        logger.error(f"Project storage unusable for create_from_url: {exc}")
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)

    # Lat/lon column validation needs a local path; phase 1 defers it to
    # process time.
    workflow, data_collection = _build_table_workflow(
        name=name,
        description=description,
        data_type=data_type,
        file_format=file_format,
        polars_kwargs=_build_polars_kwargs(
            file_format, separator, custom_separator, compression, has_header
        ),
        lat_column=lat_column,
        lon_column=lon_column,
        scan=Scan(mode="url", scan_parameters=ScanURL(url=url)),
        location=url,
        origin=origin_now("url", url),
    )

    return _push_workflow_and_ingest(
        project_oid=project_oid,
        workflow=workflow,
        data_collection=data_collection,
        name=name,
        current_user=current_user,
        full_token=full_token,
        remote_storage_options=remote_storage_options,
    )


# =============================================================================
# MultiQC DC creation helpers (in-process, used by both Dash and the React API)
# =============================================================================

_MULTIQC_MAX_PER_FILE_BYTES = 50 * 1024 * 1024
_MULTIQC_MAX_TOTAL_BYTES = 500 * 1024 * 1024


def _extract_multiqc_folder_name(filename: str, fallback_idx: int) -> str:
    """Derive a folder identifier from a multiqc.parquet relative path.

    Browsers preserve the directory structure under ``webkitRelativePath`` for
    folder-mode uploads. The frontend forwards that as the file's effective
    name so paths like ``run_01/multiqc_data/multiqc.parquet`` reach Python
    here. The MultiQC processor's discovery glob is
    ``*/multiqc_data/multiqc.parquet`` — keying each report by the parent of
    ``multiqc_data/`` (else the immediate parent, else an ordinal) gives each
    report a stable, unique folder slot under the temp dir.
    """
    parts = [p for p in filename.replace("\\", "/").split("/") if p]
    if len(parts) >= 3 and parts[-2] == "multiqc_data":
        return parts[-3]
    if len(parts) >= 2:
        return parts[-2]
    return f"report_{fallback_idx}"


def _save_multiqc_uploads_to_temp_dir(
    decoded_files: list[tuple[bytes, str]],
    temp_dir: str,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Filter, validate, and save multiqc.parquet uploads under per-folder subdirs.

    ``decoded_files`` is a list of (raw_bytes, original_filename). Returns
    (folder_assignments, skipped_names). Raises HTTPException on validation
    failure so callers don't have to thread error envelopes manually.
    """
    kept: list[tuple[int, str, bytes]] = []
    skipped_names: list[str] = []
    for i, (decoded, fname) in enumerate(decoded_files):
        basename = os.path.basename(fname.replace("\\", "/"))
        if basename != "multiqc.parquet":
            skipped_names.append(fname)
            continue
        if not decoded:
            raise HTTPException(status_code=400, detail=f"File '{fname}' is empty.")
        if len(decoded) > _MULTIQC_MAX_PER_FILE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"File '{fname}' is {len(decoded) / (1024 * 1024):.1f}MB; per-file cap is 50MB."
                ),
            )
        kept.append((i, fname, decoded))

    if not kept:
        raise HTTPException(
            status_code=400,
            detail=(
                "No files named 'multiqc.parquet' found in the upload. "
                "Drop one or more folders that each contain a multiqc.parquet file."
            ),
        )

    total_size = sum(len(decoded) for _, _, decoded in kept)
    if total_size > _MULTIQC_MAX_TOTAL_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(f"Total upload size {total_size / (1024 * 1024):.1f}MB exceeds 500MB limit."),
        )

    used_folders: set[str] = set()
    folder_assignments: list[tuple[str, str]] = []
    for i, fname, decoded in kept:
        base_folder = _extract_multiqc_folder_name(fname, i)
        folder = base_folder
        suffix = 1
        while folder in used_folders:
            folder = f"{base_folder}_{suffix}"
            suffix += 1
        used_folders.add(folder)
        subdir = os.path.join(temp_dir, folder, "multiqc_data")
        os.makedirs(subdir, exist_ok=True)
        target = os.path.join(subdir, "multiqc.parquet")
        with open(target, "wb") as fh:
            fh.write(decoded)
        folder_assignments.append((folder, fname))

    logger.info(
        f"Ingested {len(folder_assignments)} multiqc.parquet across folders: "
        f"{sorted(used_folders)}; skipped {len(skipped_names)} non-multiqc files"
    )
    return folder_assignments, skipped_names


def _build_multiqc_workflow(
    name: str, description: str, temp_dir: str, origin: DataOrigin | None = None
):
    """Construct a single-DC Workflow wrapping a MultiQC DC pointed at temp_dir."""
    from depictio.models.models.data_collections import (
        DataCollection,
        DataCollectionConfig,
    )
    from depictio.models.models.data_collections_types.multiqc import DCMultiQC
    from depictio.models.models.workflows import (
        Workflow,
        WorkflowConfig,
        WorkflowDataLocation,
        WorkflowEngine,
    )

    dc_config = DataCollectionConfig(
        type="multiqc",
        metatype="metadata",
        dc_specific_properties=DCMultiQC(),
        origin=origin,
    )
    data_collection = DataCollection(
        data_collection_tag=name.strip(),
        description=description or "",
        config=dc_config,
    )
    timestamp_ms = int(time.time() * 1000)
    workflow_tag = f"{name.strip()}_workflow_{timestamp_ms}"
    workflow = Workflow(
        name=workflow_tag,
        workflow_tag=workflow_tag,
        engine=WorkflowEngine(name="python", version="3.12"),
        config=WorkflowConfig(),
        data_location=WorkflowDataLocation(structure="flat", locations=[temp_dir]),
        data_collections=[data_collection],
    )
    return workflow, data_collection


def _usable_user_token(user_id) -> dict | None:
    """The user's stored token that in-process CLI calls should sign with.

    Only an unexpired one: the oldest token on file is usually a one-hour
    login token, long expired, and signing with it fails with 401 "Invalid
    token". The one that expires last wins, so a long-lived token is
    preferred over a login token, and the newest among equals.
    """
    return tokens_collection.find_one(
        {"user_id": user_id, "expire_datetime": {"$gt": datetime.now()}},
        sort=[("expire_datetime", -1)],
    )


async def _ensure_user_cli_token(current_user) -> None:
    """Ensure an unexpired CLI token exists for the current user.

    The viewer's DC-create flow needs to drive the same CLI helpers as the
    `depictio data process` command, which authenticate back to FastAPI with
    a stored bearer token from the ``tokens`` collection. Browser-only users
    (signed in via session JWT) won't have one yet, so we mint one on demand
    here — matching the behavior the React `/profile` UI offers via
    `POST /auth/me/tokens`, just transparent so first-time DC creation
    doesn't 401 before the user knows they need to click a button.

    Public/anonymous mode is left alone: the anonymous user has its own
    pre-provisioned token in db_init, so this code path only fires for real
    authenticated users who have no unexpired token on file (expired login
    tokens stay in the collection until their refresh expires).
    """
    user_id = getattr(current_user, "id", None)
    if user_id is None:
        return
    if _usable_user_token(user_id) is not None:
        return

    from depictio.api.v1.endpoints.user_endpoints.core_functions import _add_token
    from depictio.models.models.users import TokenData

    token_data = TokenData(
        name="viewer-auto",
        token_lifetime="long-lived",
        token_type="bearer",
        sub=user_id,  # type: ignore[invalid-argument-type]
    )
    await _add_token(token_data)


def _cli_config_with_token(
    current_user, full_token: dict, remote_storage_options: ProjectS3Config | None = None
):
    """A CLIConfig for in-process processor calls, signed with ``full_token``.

    ``remote_storage_options`` carries a project's own storage settings for
    remote s3:// sources (see ``project_storage_for``); the instance S3
    config stays the Delta write target either way, and is never used to
    read a user-supplied location on the server.
    """
    from depictio.models.models.cli import CLIConfig, UserBaseCLIConfig

    return CLIConfig(
        user=UserBaseCLIConfig(
            id=current_user.id,
            email=current_user.email,
            is_admin=getattr(current_user, "is_admin", False),
            token=full_token,
        ),
        api_base_url=settings.fastapi.url,
        s3_storage=settings.s3,
        remote_storage_options=remote_storage_options,
    )


def _build_cli_config_for_user(current_user, remote_storage_options: ProjectS3Config | None = None):
    """Build a CLIConfig for in-process processor calls, with the user's stored token.

    The CLI helpers expect a stored token doc (they call back into the API
    over httpx); 401 when the user has none. See ``_cli_config_with_token``
    for ``remote_storage_options``.
    """
    full_token = _usable_user_token(current_user.id)
    if not full_token:
        raise HTTPException(status_code=401, detail="No API token on file for this user.")
    return _cli_config_with_token(current_user, full_token, remote_storage_options)


def _check_multiqc_uniformity_from_uploads(
    decoded_files: list[tuple[bytes, str]],
) -> dict:
    """Dry-run uniformity check: extract metadata from each parquet and validate.

    Mirrors the validation half of :func:`_create_multiqc_dc_from_uploads` but
    does **no** mongo writes and **no** S3 uploads. Lets the modal preview
    `Check now` without creating (and rolling back) a DC. Raises the same
    ``HTTPException(422, code="multiqc_report_mismatch")`` on failure so the
    React parser handles it uniformly with the create path.
    """
    if not decoded_files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    from depictio.api.v1.endpoints.multiqc_endpoints.uniformity import (
        validate_multiqc_reports_uniform,
    )
    from depictio.cli.cli.utils.multiqc_processor import extract_multiqc_metadata

    temp_dir = tempfile.mkdtemp(prefix="depictio_multiqc_check_")
    try:
        folder_assignments, skipped_names = _save_multiqc_uploads_to_temp_dir(
            decoded_files, temp_dir
        )

        # Build report-like dicts the validator can normalize. Each report's
        # metadata is what ``extract_multiqc_metadata`` returns (modules / plots
        # / samples / multiqc_version). We give each a ``report_name`` so
        # mismatch payloads can reference the folder.
        reports: list[dict[str, Any]] = []
        for folder, _orig in folder_assignments:
            parquet_path = os.path.join(temp_dir, folder, "multiqc_data", "multiqc.parquet")
            metadata = extract_multiqc_metadata(parquet_path)
            reports.append(
                {
                    "report_name": folder,
                    "multiqc_version": metadata.get("multiqc_version"),
                    "metadata": metadata,
                }
            )

        validate_multiqc_reports_uniform(reports)

        return {
            "success": True,
            "message": (
                f"Uniformity check passed across {len(reports)} report(s)."
                + (f" Skipped {len(skipped_names)} non-multiqc file(s)." if skipped_names else "")
            ),
            "report_count": len(reports),
            "skipped_count": len(skipped_names),
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _create_multiqc_dc_from_uploads(
    *,
    project_id: str,
    name: str,
    description: str,
    decoded_files: list[tuple[bytes, str]],
    current_user,
) -> dict:
    """Create a MultiQC data collection from a list of (bytes, filename) uploads.

    Synchronous on purpose — ``process_data_collection_helper`` uses a sync
    httpx client back to this same FastAPI process. Callers MUST dispatch
    via ``asyncio.to_thread``.
    """
    if not name or not name.strip():
        raise HTTPException(status_code=400, detail="Data collection name is required.")
    if not decoded_files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    from depictio.cli.cli.utils.helpers import process_data_collection_helper

    try:
        project_oid = ObjectId(project_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid project_id: {exc}")

    project_dict = projects_collection.find_one({"_id": project_oid})
    if not project_dict:
        raise HTTPException(status_code=404, detail="Project not found.")

    if not _user_can_edit_project(
        project_dict, current_user.id, getattr(current_user, "is_admin", False)
    ):
        raise HTTPException(
            status_code=403,
            detail="You don't have edit permission on this project.",
        )
    assert_project_unlocked(project_dict)

    cli_config = _build_cli_config_for_user(current_user)

    temp_dir = tempfile.mkdtemp(prefix="depictio_multiqc_upload_")
    try:
        folder_assignments, skipped_names = _save_multiqc_uploads_to_temp_dir(
            decoded_files, temp_dir
        )
        # One upload: its file name; several: a short count, since the
        # per-report names are folder paths of no use as a single location.
        upload_names = [fname for _, fname in decoded_files]
        multiqc_location = (
            upload_names[0] if len(upload_names) == 1 else f"{len(upload_names)} files"
        )
        workflow, data_collection = _build_multiqc_workflow(
            name, description, temp_dir, origin=origin_now("upload", multiqc_location)
        )

        # Atomically attach the new workflow before processing so the API can
        # locate the DC via its $push'd entry. Roll back on processor failure.
        push_result = projects_collection.update_one(
            {"_id": project_oid},
            {"$push": {"workflows": workflow.mongo()}},
        )
        if push_result.modified_count == 0:
            raise HTTPException(
                status_code=500,
                detail="Failed to attach workflow to project (no document modified).",
            )

        try:
            # MultiQC has no scan step — process discovers parquets via the
            # workflow's data_location glob.
            process_result = process_data_collection_helper(
                CLI_config=cli_config,
                wf=workflow,
                dc_id=str(data_collection.id),
                mode="process",
                command_parameters={"overwrite": True},
            )
            if (process_result or {}).get("result") != "success":
                raise HTTPException(
                    status_code=500,
                    detail=f"MultiQC processing failed: "
                    f"{(process_result or {}).get('message', 'unknown error')}",
                )

            # Same uniformity check the replace/append flows run — without it,
            # the processor's union-merge silently produces half-populated
            # figures when modules / plots / versions disagree across reports.
            from depictio.api.v1.endpoints.multiqc_endpoints.uniformity import (
                validate_multiqc_reports_uniform,
            )
            from depictio.api.v1.endpoints.multiqc_endpoints.utils import (
                _fetch_dc_reports_raw,
            )

            new_reports = _fetch_dc_reports_raw(str(data_collection.id))
            logger.info(
                f"MultiQC create: running uniformity checks on {len(new_reports)} report(s) "
                f"(DC '{name.strip()}')"
            )
            validate_multiqc_reports_uniform(new_reports)
            if len(new_reports) > 1:
                logger.info(
                    f"MultiQC create: uniformity checks passed — modules, plots, "
                    f"version, samples consistent across {len(new_reports)} reports"
                )
        except Exception:
            projects_collection.update_one(
                {"_id": project_oid},
                {"$pull": {"workflows": {"_id": ObjectId(str(workflow.id))}}},
            )
            raise

        return {
            "success": True,
            "message": (
                f"MultiQC data collection '{name.strip()}' created "
                f"({len(folder_assignments)} folder(s) ingested"
                + (f", {len(skipped_names)} non-multiqc file(s) ignored" if skipped_names else "")
                + ")."
            ),
            "data_collection_id": str(data_collection.id),
            "workflow_id": str(workflow.id),
            "ingested_folders": sorted({folder for folder, _ in folder_assignments}),
            "skipped_count": len(skipped_names),
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
