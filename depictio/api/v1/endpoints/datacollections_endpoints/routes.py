import asyncio

from bson import ObjectId
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.db import db, projects_collection
from depictio.api.v1.endpoints.datacollections_endpoints.excel_sheets import (
    MAX_WORKBOOK_BYTES,
    list_excel_sheets,
)
from depictio.api.v1.endpoints.datacollections_endpoints.table_edit import (
    CellEditsRequest,
    CoordinatesRequest,
    RestoreVersionRequest,
    apply_cell_edits,
    read_table_for_edit,
    restore_table_version,
    set_edit_lock,
    set_table_coordinates,
    table_edit_status,
)
from depictio.api.v1.endpoints.datacollections_endpoints.url_preview import (
    URLPreviewRequest,
    preview_remote_url,
)
from depictio.api.v1.endpoints.datacollections_endpoints.utils import (
    _check_multiqc_uniformity_from_uploads,
    _create_asset_dc_from_uploads,
    _create_dc_from_upload,
    _create_dc_from_url,
    _create_multiqc_dc_from_uploads,
    _delete_data_collection_by_id,
    _delete_orphan_links_for_dc,
    _ensure_user_cli_token,
    _get_data_collection_polars_schema,
    _get_data_collection_specs,
    _update_data_collection_name,
    _update_dc_specific_properties,
    generate_join_dict,
)
from depictio.api.v1.endpoints.projects_endpoints.local_dirs import CodedHTTPException
from depictio.api.v1.endpoints.projects_endpoints.publish_lock import (
    assert_dc_project_unlocked,
    assert_workflow_project_unlocked,
)
from depictio.api.v1.endpoints.user_endpoints.routes import get_current_user, get_user_or_anonymous
from depictio.api.v1.endpoints.validators import validate_workflow_and_collection
from depictio.api.v1.endpoints.workflow_endpoints.routes import get_workflow_from_id
from depictio.api.v1.permissions import build_access_query, get_user_group_ids
from depictio.models.models.base import PyObjectId

datacollections_endpoint_router = APIRouter()

workflows_collection = db[settings.mongodb.collections.workflow_collection]


@datacollections_endpoint_router.get("/specs/{data_collection_id}")
async def specs(
    data_collection_id: PyObjectId,
    current_user: str = Depends(get_user_or_anonymous),
):
    return await _get_data_collection_specs(data_collection_id, current_user)


@datacollections_endpoint_router.get("/polars_schema/{data_collection_id}")
async def polars_schema(
    data_collection_id: PyObjectId,
    current_user: str = Depends(get_user_or_anonymous),
) -> dict[str, str]:
    """Return the Delta-table schema as ``{column: polars-dtype-name}``.

    Used by the advanced-viz builder UI for editor-time validation of column
    bindings (see depictio/models/components/advanced_viz/schemas.py).
    """
    return await _get_data_collection_polars_schema(data_collection_id, current_user)


@datacollections_endpoint_router.get("/viz-suggestions/{data_collection_id}")
async def viz_suggestions(
    data_collection_id: PyObjectId,
    min_confidence: float = 0.0,
    selection_columns: list[str] | None = Query(default=None),
    existing_kinds: list[str] | None = Query(default=None),
    current_user: str = Depends(get_user_or_anonymous),
) -> dict:
    """Rank advanced-viz kinds by how well they fit this DC.

    Drives the React builder's "suggest but tolerate" picker (Recommended vs.
    the rest) and the DC card's suggestion chips via the graded scoring engine
    in `depictio/models/components/advanced_viz/schemas.py`. Every viz kind is
    scored and returned (ranked) — nothing is filtered out by default — so the
    builder can still let the user pick a low-scoring kind and bind columns
    manually. Each entry carries:

      - `score`: 0.0-1.0, for ranking only (>= 0.8 is "Recommended"). Not a
        quality measure: the UI shows `match` and `reasons` instead.
      - `match`: the evidence behind the score: "named" (every distinctive
        role has a column named like it), "shape" (the table has the shape
        the kind reads, e.g. a numeric pair or many numeric axes), "context"
        (the dashboard tab makes it right, e.g. a record card following a
        selection) or "weak".
      - `reasons`: short strings behind the match, e.g.
        "x/y: numeric pair dim_1, dim_2".
      - `role_candidates`: per required role, dtype-compatible columns ranked
        best-first — the UI uses these to pre-fill bindings.
      - `unmet_roles` / `weak_roles`: required roles with no candidate, or
        satisfied only by dtype/cast — drive the builder's inline guidance.

    Query params:
        min_confidence: optional score floor (0.0-1.0). Default 0.0 returns
            every kind ranked; raise it to keep only confident matches.
        selection_columns: repeatable. Columns emitted by the selection-capable
            tiles of the dashboard tab the new tile lands on. A record card is
            recommended only when the DC holds one of them.
        existing_kinds: repeatable. Advanced-viz kinds already on that tab;
            flagged in `reasons`, the score is unchanged.
    """
    from depictio.models.components.advanced_viz.schemas import (
        SuggestionContext,
        suggest_viz_kinds,
    )

    specs = await _get_data_collection_specs(data_collection_id, current_user)
    dc_type = (specs.get("config") or {}).get("type")
    schema = await _get_data_collection_polars_schema(data_collection_id, current_user)

    context = None
    if selection_columns or existing_kinds:
        context = SuggestionContext(
            selection_columns=frozenset(c for c in selection_columns or [] if c),
            existing_kinds=frozenset(k for k in existing_kinds or [] if k),
        )
    viz = suggest_viz_kinds(schema, min_confidence=min_confidence, dc_type=dc_type, context=context)

    return {
        "data_collection_id": str(data_collection_id),
        "schema": schema,
        "viz_kinds": [
            {
                "viz_kind": s.viz_kind,
                "score": s.score,
                "role_candidates": s.role_candidates,
                "unmet_roles": s.unmet_roles,
                "weak_roles": s.weak_roles,
                "match": s.match,
                "reasons": list(s.reasons),
            }
            for s in viz
        ],
    }


@datacollections_endpoint_router.delete("/delete/{workflow_id}/{data_collection_id}")
async def delete_datacollection(
    workflow_id: str,
    data_collection_id: str,
    current_user: str = Depends(get_current_user),
):
    # Deletion cannot be undone, so require owner level (direct or via a
    # group), like utils._delete_data_collection_by_id. build_access_query
    # returns {} for admins — an empty filter, not "no filter supplied".
    group_ids = [] if current_user.is_admin else get_user_group_ids(current_user.id)  # type: ignore[union-attr]
    permissions = build_access_query(current_user, "owner", group_ids)
    (
        workflow_oid,
        data_collection_oid,
        workflow,
        data_collection,
        user_oid,
    ) = validate_workflow_and_collection(
        workflows_collection,
        current_user.id,  # type: ignore[possibly-unbound-attribute]
        workflow_id,
        data_collection_id,
        permissions=permissions,
    )
    assert_dc_project_unlocked(data_collection_id)
    assert_workflow_project_unlocked(workflow_id)

    # delete the data collection from the workflow
    workflows_collection.update_one(
        {"_id": workflow_oid},
        {"$pull": {"data_collections": data_collection}},
    )

    links_pulled = _delete_orphan_links_for_dc(data_collection_id)
    if links_pulled:
        logger.info(
            f"Removed orphan cross-DC links from {links_pulled} project(s) after deleting DC {data_collection_id} (workflow {workflow_id})"
        )

    return {"message": "Data collection deleted successfully."}


@datacollections_endpoint_router.get("/get_dc_joined/{workflow_id}")
async def get_dc_joined(workflow_id: str, current_user: str = Depends(get_user_or_anonymous)):
    """
    Retrieve join details for data collections in a workflow.

    Now reads from project-level joins (project.joins[]) instead of
    DC-level join configs (dc.config.join).
    """
    # Retrieve workflow
    workflow = await get_workflow_from_id(workflow_id, current_user=current_user)

    # Get project containing this workflow
    project = None
    if workflow:
        project_id = workflow.get("project_id")
        if project_id:
            try:
                from depictio.api.v1.endpoints.projects_endpoints.routes import get_project_from_id

                # Use skip_enrichment=True for faster query (we only need joins[])
                project_response = await get_project_from_id(
                    project_id=str(project_id),
                    skip_enrichment=True,
                    current_user=current_user,
                )
                # Handle both dict and object responses
                project = (
                    project_response
                    if isinstance(project_response, dict)
                    else project_response.model_dump()
                )
            except Exception as e:
                logger.warning(f"Failed to fetch project for workflow {workflow_id}: {e}")

    # Generate join dict from project-level joins
    join_details_map = generate_join_dict(workflow, project=project)

    return join_details_map


@datacollections_endpoint_router.get("/get_tag_from_id/{data_collection_id}")
async def get_tag_from_id(
    data_collection_id: str,
    current_user: str = Depends(get_user_or_anonymous),
):
    try:
        data_collection_oid = ObjectId(data_collection_id)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

    group_ids = [] if current_user.is_admin else get_user_group_ids(current_user.id)  # type: ignore[possibly-unbound-attribute]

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

    if len(result) > 1:
        raise HTTPException(
            status_code=500, detail="Multiple data collections found for the same ID."
        )

    dc_tag = result[0]["data_collection_tag"]

    return dc_tag


@datacollections_endpoint_router.put("/{data_collection_id}/name")
async def update_data_collection_name(
    data_collection_id: str,
    request_data: dict,
    current_user: str = Depends(get_current_user),
):
    """Update the name of a data collection."""
    new_name = request_data.get("new_name")
    if new_name is None:
        raise HTTPException(status_code=400, detail="new_name is required")
    return await _update_data_collection_name(data_collection_id, new_name, current_user)


@datacollections_endpoint_router.patch("/{data_collection_id}/dc_specific_properties")
async def update_dc_specific_properties(
    data_collection_id: str,
    properties: dict,
    current_user: str = Depends(get_current_user),
):
    """Partially update dc_specific_properties for a data collection."""
    return await _update_dc_specific_properties(data_collection_id, properties, current_user)


@datacollections_endpoint_router.delete("/{data_collection_id}")
async def delete_data_collection_by_id(
    data_collection_id: str,
    current_user: str = Depends(get_current_user),
):
    """Delete a data collection by its ID."""
    return await _delete_data_collection_by_id(data_collection_id, current_user)


@datacollections_endpoint_router.post("/{data_collection_id}/append")
async def append_table_dc(
    data_collection_id: str,
    files: list[UploadFile] = File(...),
    current_user=Depends(get_current_user),
):
    """Append uploaded files to an existing Table DC (preserves rows).

    Mirrors the MultiQC `/append` semantics. Each file is read into memory
    under per-file 50MB / total 500MB caps before being concatenated with
    the existing delta-backed rows.
    """
    from depictio.api.v1.endpoints.datacollections_endpoints.table_manage import (
        append_table_uploads,
    )
    from depictio.api.v1.endpoints.multiqc_endpoints.routes import (
        _read_multiqc_uploads_with_caps,
    )

    decoded_files = await _read_multiqc_uploads_with_caps(files)
    return await asyncio.to_thread(
        append_table_uploads,
        data_collection_id=data_collection_id,
        decoded_files=decoded_files,
        current_user=current_user,
    )


@datacollections_endpoint_router.post("/{data_collection_id}/replace")
async def replace_table_dc(
    data_collection_id: str,
    files: list[UploadFile] = File(...),
    current_user=Depends(get_current_user),
):
    """Replace all rows of a Table DC with the uploaded files."""
    from depictio.api.v1.endpoints.datacollections_endpoints.table_manage import (
        replace_table_uploads,
    )
    from depictio.api.v1.endpoints.multiqc_endpoints.routes import (
        _read_multiqc_uploads_with_caps,
    )

    decoded_files = await _read_multiqc_uploads_with_caps(files)
    return await asyncio.to_thread(
        replace_table_uploads,
        data_collection_id=data_collection_id,
        decoded_files=decoded_files,
        current_user=current_user,
    )


@datacollections_endpoint_router.delete("/{data_collection_id}/data")
async def clear_table_dc(
    data_collection_id: str,
    current_user=Depends(get_current_user),
):
    """Wipe a Table DC's rows on S3 + Mongo, keeping the DC config intact."""
    from depictio.api.v1.endpoints.datacollections_endpoints.table_manage import (
        clear_table_data,
    )

    return await asyncio.to_thread(
        clear_table_data,
        data_collection_id=data_collection_id,
        current_user=current_user,
    )


@datacollections_endpoint_router.get("/{data_collection_id}/edit_status")
async def table_edit_status_route(
    data_collection_id: str,
    current_user=Depends(get_user_or_anonymous),
):
    """Whether this Table DC is one a user added (editable) and whether the caller may edit it.

    Reads Mongo only. ``code``/``reason`` say why a table is read-only (a pipeline
    table, a URL table, ...), for the disabled state of the edit control.
    """
    return await asyncio.to_thread(table_edit_status, data_collection_id, current_user)


class EditLockRequest(BaseModel):
    unlocked: bool


@datacollections_endpoint_router.patch("/{data_collection_id}/edit_lock")
async def patch_table_edit_lock(
    data_collection_id: str,
    body: EditLockRequest,
    current_user=Depends(get_current_user),
):
    """Lock or unlock cell edits on a table a user added (locked by default).

    Unlocking marks it as metadata the project maintains by hand. Owners and
    editors only (403), 409 on a published project. Answers the new edit status.
    """
    return await asyncio.to_thread(set_edit_lock, data_collection_id, body.unlocked, current_user)


@datacollections_endpoint_router.patch("/{data_collection_id}/coordinates")
async def set_table_coordinates_route(
    data_collection_id: str,
    body: CoordinatesRequest,
    current_user=Depends(get_current_user),
):
    """Mark the latitude/longitude columns of a table, or clear them (both null).

    A marked table is offered as a Map source. Owners and editors only (403),
    409 on a published project, 422 when a column is missing, not numeric or
    out of range.
    """
    return await asyncio.to_thread(set_table_coordinates, data_collection_id, body, current_user)


@datacollections_endpoint_router.get("/{data_collection_id}/edit_data")
async def table_edit_data_route(
    data_collection_id: str,
    current_user=Depends(get_current_user),
):
    """The whole table plus the Delta version it was read at (owners/editors only)."""
    return await asyncio.to_thread(read_table_for_edit, data_collection_id, current_user)


@datacollections_endpoint_router.patch("/{data_collection_id}/cells")
async def patch_table_cells(
    data_collection_id: str,
    body: CellEditsRequest,
    current_user=Depends(get_current_user),
):
    """Edit cells of a table a user added, writing one new Delta version.

    Body: ``{"base_version": <delta_version read>, "edits": [{"row", "column",
    "value"}]}``. 403 for a viewer or a pipeline table, 409 when the project is
    published or the table moved past ``base_version``, 422 (naming row and
    column) when a value does not fit its column, 413 above the row limit.
    """
    return await asyncio.to_thread(apply_cell_edits, data_collection_id, body, current_user)


@datacollections_endpoint_router.post("/{data_collection_id}/restore_version")
async def restore_table_version_route(
    data_collection_id: str,
    body: RestoreVersionRequest,
    current_user=Depends(get_current_user),
):
    """Bring a past Delta version of a table a user added back, as a new version.

    Body: ``{"version": <past version>, "base_version": <delta_version read>}``.
    Same rules as a cell edit: 403 for a viewer, a pipeline or a locked table,
    409 when published or past ``base_version``; 422 when ``version`` is not a
    past one, 404 when it can no longer be read.
    """
    return await asyncio.to_thread(restore_table_version, data_collection_id, body, current_user)


@datacollections_endpoint_router.post("/{data_collection_id}/merge_file")
async def merge_table_file_route(
    data_collection_id: str,
    file: UploadFile = File(...),
    mode: str = Form("auto"),
    key: str | None = Form(None),
    base_version: int | None = Form(None),
    dry_run: bool = Form(True),
    sheet_name: str | None = Form(None),
    current_user=Depends(get_current_user),
):
    """Preview or apply a file on a table a user added.

    ``sheet_name`` picks the sheet of an Excel workbook (the first one by default).

    ``mode``: ``replace``, ``fill_missing``, ``add_columns`` or ``auto``. Rows are
    matched on ``key``, or the best shared column when omitted. ``dry_run`` writes
    nothing and answers with the resulting rows. 403 for a viewer or a pipeline
    table, 409 when published or past ``base_version``, 422 (with a ``code``) for
    a file or key that cannot be used, 413 above the row limit.
    """
    from depictio.api.v1.endpoints.datacollections_endpoints import table_edit, table_manage
    from depictio.api.v1.endpoints.datacollections_endpoints.table_merge import merge_table_file

    # Before the bytes come into memory: anyone signed in can reach this route.
    await asyncio.to_thread(table_edit._require_editable, data_collection_id, current_user)
    if file.size is not None and file.size > table_manage._MAX_PER_FILE_BYTES:
        raise HTTPException(
            status_code=413,
            detail={
                "code": "file_too_large",
                "message": f"{file.filename}: this file is too large to update a table from.",
            },
        )
    content = await file.read()
    return await asyncio.to_thread(
        merge_table_file,
        data_collection_id=data_collection_id,
        content=content,
        filename=file.filename or "upload.csv",
        mode=mode,
        key=key,
        base_version=base_version,
        dry_run=dry_run,
        current_user=current_user,
        sheet_name=sheet_name,
    )


@datacollections_endpoint_router.post("/create_from_upload")
async def create_data_collection_from_upload(
    project_id: str = Form(...),
    name: str = Form(...),
    data_type: str = Form("table"),
    file_format: str = Form("csv"),
    separator: str = Form(","),
    custom_separator: str | None = Form(None),
    compression: str = Form("none"),
    has_header: bool = Form(True),
    description: str = Form(""),
    lat_column: str | None = Form(None),
    lon_column: str | None = Form(None),
    sheet_name: str | None = Form(None),
    file: UploadFile = File(...),
    current_user=Depends(get_user_or_anonymous),
):
    """Create a data collection from an uploaded file (basic projects).

    Wraps the same scan + process pipeline used by depictio-cli, exposing
    it directly to the React UI so we don't need to round-trip through
    Dash anymore. Tolerates missing tokens (single-user / public mode); the
    project-permission check inside ``_create_dc_from_upload`` still gates
    write access.

    When ``lat_column`` and ``lon_column`` are provided, the resulting DC
    config is a ``DCTableCoordinatesConfig`` (still ``dc_type='table'``) —
    consumed by Map components for geographic data.

    ``sheet_name`` (Excel workbooks only) names the one sheet the collection reads;
    ``/excel_sheets`` lists them. One collection per sheet means one call per sheet.
    """
    file_bytes = await file.read()
    await _ensure_user_cli_token(current_user)
    return await asyncio.to_thread(
        _create_dc_from_upload,
        project_id=project_id,
        name=name,
        description=description,
        data_type=data_type,
        file_format=file_format,
        separator=separator,
        custom_separator=custom_separator,
        compression=compression,
        has_header=has_header,
        file_bytes=file_bytes,
        filename=file.filename or "upload.dat",
        current_user=current_user,
        lat_column=lat_column,
        lon_column=lon_column,
        sheet_name=sheet_name,
    )


@datacollections_endpoint_router.post("/excel_sheets")
async def post_excel_sheets(
    file: UploadFile = File(...),
    current_user=Depends(get_user_or_anonymous),
):
    """List the sheets of an uploaded workbook, each with a bounded column preview.

    For the sheet picker of Add data and New project: nothing is stored. Answers
    ``{filename, file_format, sheets: [{name, hidden, empty, row_count,
    column_count, columns, rows}]}``. 413 above 50MB, 422 for a file that is not
    ``.xlsx``/``.xls``, 400 for one that cannot be opened.
    """
    if not current_user:
        raise HTTPException(status_code=401, detail="User not found.")
    # Before the bytes come into memory.
    if file.size is not None and file.size > MAX_WORKBOOK_BYTES:
        raise HTTPException(status_code=413, detail="This workbook is over the 50MB limit.")
    content = await file.read()
    return await asyncio.to_thread(list_excel_sheets, content, file.filename or "upload.xlsx")


class CreateDCFromURLRequest(BaseModel):
    """Body of POST /create_from_url: the remote-URL twin of the upload form."""

    project_id: str
    name: str
    url: str
    data_type: str = "table"
    file_format: str = "csv"
    separator: str = ","
    custom_separator: str | None = None
    compression: str = "none"
    has_header: bool = True
    description: str = ""
    lat_column: str | None = None
    lon_column: str | None = None


@datacollections_endpoint_router.post("/create_from_url")
async def create_data_collection_from_url(
    payload: CreateDCFromURLRequest,
    current_user=Depends(get_user_or_anonymous),
):
    """Create a data collection from a remote s3:// or https:// URL.

    Mirrors the ``/create_from_upload`` pipeline (scan + process via the CLI
    helpers) for a remote URL instead of an uploaded file, no CLI needed on
    the client side. The URL is validated by the SSRF gateway
    (depictio/api/v1/remote_fetch.py) before anything is fetched; column
    validation for lat/lon happens at process time.
    """
    await _ensure_user_cli_token(current_user)
    return await asyncio.to_thread(
        _create_dc_from_url,
        project_id=payload.project_id,
        name=payload.name,
        description=payload.description,
        data_type=payload.data_type,
        file_format=payload.file_format,
        separator=payload.separator,
        custom_separator=payload.custom_separator,
        compression=payload.compression,
        has_header=payload.has_header,
        url=payload.url,
        current_user=current_user,
        lat_column=payload.lat_column,
        lon_column=payload.lon_column,
    )


@datacollections_endpoint_router.post("/url_preview")
async def post_url_preview(
    payload: URLPreviewRequest,
    request: Request,
    current_user=Depends(get_user_or_anonymous),
):
    """Show the start of the file at a remote URL, before a table is made from it.

    For the "One file URL" source of Add data and New project: the
    first rows of a table, or in plain words why it is not shown. Read-only and bounded; the
    URL passes the same gateway ``/create_from_url`` uses. Refusals answer
    ``{detail, code}``.
    """
    if not current_user:
        raise HTTPException(status_code=401, detail="User not found.")
    try:
        return await asyncio.to_thread(
            preview_remote_url, payload, request=request, current_user=current_user
        )
    except CodedHTTPException as exc:
        return exc.response()


@datacollections_endpoint_router.post("/multiqc_uniformity_check")
async def multiqc_uniformity_check(
    files: list[UploadFile] = File(...),
    current_user=Depends(get_user_or_anonymous),
):
    """Dry-run MultiQC uniformity check (no DC created, no S3 writes).

    Lets the React Create DC modal preview the same checks the create flow
    runs (modules, plots, version, samples) before the user commits to Create.
    """
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    decoded_files: list[tuple[bytes, str]] = []
    running_total = 0
    for upload in files:
        body = await upload.read()
        running_total += len(body)
        if running_total > 500 * 1024 * 1024:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"Total upload size {running_total / (1024 * 1024):.1f}MB exceeds 500MB limit."
                ),
            )
        decoded_files.append((body, upload.filename or "upload.parquet"))

    return await asyncio.to_thread(_check_multiqc_uniformity_from_uploads, decoded_files)


@datacollections_endpoint_router.post("/create_asset_from_upload")
async def create_asset_data_collection_from_upload(
    project_id: str = Form(...),
    name: str = Form(...),
    kind: str = Form(...),
    description: str = Form(""),
    files: list[UploadFile] = File(...),
    current_user=Depends(get_user_or_anonymous),
):
    """Create a GeoJSON, phylogeny or image data collection from uploaded files.

    ``kind`` is ``geojson`` or ``phylogeny`` (one file) or ``image`` (one
    collection holding every file). Per-file cap 50MB, total 500MB. Write access
    and the publish lock are checked in ``_create_asset_dc_from_uploads``.
    """
    decoded: list[tuple[bytes, str]] = []
    total = 0
    for upload in files:
        body = await upload.read()
        total += len(body)
        if total > 500 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Total upload size exceeds 500MB.")
        decoded.append((body, upload.filename or "upload.dat"))

    await _ensure_user_cli_token(current_user)
    return await asyncio.to_thread(
        _create_asset_dc_from_uploads,
        project_id=project_id,
        name=name,
        description=description,
        kind=kind,
        files=decoded,
        current_user=current_user,
    )


@datacollections_endpoint_router.post("/create_multiqc_from_upload")
async def create_multiqc_data_collection_from_upload(
    project_id: str = Form(...),
    name: str = Form(...),
    description: str = Form(""),
    files: list[UploadFile] = File(...),
    current_user=Depends(get_user_or_anonymous),
):
    """Create a MultiQC data collection from one or more uploaded multiqc.parquet files.

    Each file's effective name is the browser-provided ``webkitRelativePath``
    (``run_01/multiqc_data/multiqc.parquet``) so the helper can group reports
    by parent folder. Per-file cap 50MB, total cap 500MB; per-file cap is
    enforced inside the helper, total is enforced here against the headers
    so we can fail fast before reading bodies.
    """
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    decoded_files: list[tuple[bytes, str]] = []
    running_total = 0
    for upload in files:
        body = await upload.read()
        running_total += len(body)
        if running_total > 500 * 1024 * 1024:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"Total upload size {running_total / (1024 * 1024):.1f}MB exceeds 500MB limit."
                ),
            )
        decoded_files.append((body, upload.filename or "upload.parquet"))

    await _ensure_user_cli_token(current_user)
    return await asyncio.to_thread(
        _create_multiqc_dc_from_uploads,
        project_id=project_id,
        name=name,
        description=description,
        decoded_files=decoded_files,
        current_user=current_user,
    )
