import asyncio
import mimetypes
import posixpath
from typing import Any
from urllib.parse import quote, unquote, urlencode

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from pymongo import UpdateOne
from pymongo.errors import BulkWriteError

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.db import db
from depictio.api.v1.endpoints.projects_endpoints.publish_lock import assert_dc_project_unlocked
from depictio.api.v1.endpoints.user_endpoints.routes import (
    get_current_user,
    get_user_or_anonymous,
    oauth2_scheme_optional,
)
from depictio.api.v1.permissions import (
    ANONYMOUS_READ_FLAG,
    INTERNAL_READ_FLAG,
    build_access_query,
    get_user_group_ids,
    has_permission,
    is_internal_reader_id,
)
from depictio.api.v1.s3 import s3_client
from depictio.api.v1.services import signed_media
from depictio.api.v1.services.signed_media import SCOPE_SERVE_IMAGE
from depictio.models.models.base import convert_objectid_to_str
from depictio.models.models.data_collections_types.indexed_file import (
    DEFAULT_INDEX_SUFFIX,
    indexed_file_s3_key,
)
from depictio.models.models.files import File

files_endpoint_router = APIRouter()

files_collection = db[settings.mongodb.collections.files_collection]


#: Upper bound on one upsert batch. The CLI used to send every file of a data
#: collection in a single request, which on a large run produced a body big
#: enough to outlive its own 120 s timeout. The CLI now chunks; this makes the
#: limit explicit rather than emergent, and /utils/capabilities advertises it so
#: a client can size its chunks instead of discovering the ceiling by failing.
MAX_FILES_PER_BATCH = 5000

#: Upper bound on one delete_batch request, files and runs alike. The request
#: models enforce this constant and /utils/capabilities reports it, so the two
#: cannot disagree.
MAX_IDS_PER_DELETE_BATCH = MAX_FILES_PER_BATCH


class UpsertFilesBatchRequest(BaseModel):
    files: list[File] = Field(..., max_length=MAX_FILES_PER_BATCH)
    update: bool = False


@files_endpoint_router.post("/upsert_batch")
async def create_file(payload: UpsertFilesBatchRequest, current_user=Depends(get_current_user)):
    """
    Create one or more files in the database using bulk upsert.

    Args:
        files (List[dict]): List of file dictionaries to process.
        update (bool, optional): If True, update an existing file; otherwise, insert only if not present.
        current_user: The current user (dependency injected).

    Returns:
        A dict summarizing the operation (inserted/updated counts).
    """
    if not current_user:
        raise HTTPException(
            status_code=400,
            detail="Current user not found.",
        )

    # SECURITY: a File record is a claim on a data collection, so upserting
    # one is writing into the project that holds the collection. Without this
    # check any authenticated caller could drop file records into another
    # user's data collection (e.g. make a dashboard read their rows). The
    # same caller-keyed predicate as delete_batch: editors and owners of the
    # project, admins through build_access_query's empty predicate.
    group_ids = [] if current_user.is_admin else get_user_group_ids(current_user.id)
    for dc_id in {str(f.data_collection_id) for f in payload.files}:
        assert_dc_project_unlocked(dc_id)
        if not _can_edit_data_collection(ObjectId(dc_id), current_user, group_ids):
            raise HTTPException(
                status_code=403,
                detail="You may only register files in data collections you may edit.",
            )

    operations = []
    for file in payload.files:
        file_obj = file
        file_data = file.mongo()
        # convert data_collection_id to PyObjectId
        file_data["data_collection_id"] = ObjectId(file_data["data_collection_id"])

        # Use a different update operator based on the `update` flag.
        if payload.update:
            # $set will update the file if it exists; upsert=True means it will insert if not found.
            #
            # `registration_time` is deliberately moved out of the $set payload and
            # into $setOnInsert: it records when the file first entered depictio, so
            # it must survive every later re-scan. The CLI never sends a value for it
            # (File's default_factory stamps "now" on each scan) and `mongo()` uses
            # exclude_unset=False, so a blanket $set would rewrite the original
            # timestamp with the current scan's — and the watcher's default
            # incremental mode sends update=True every cycle, which would converge
            # every file's registration_time on "recently". Same discipline as
            # `scan_results` in runs_endpoints/routes.py and `created_at` in
            # monitoring/store.py.
            set_data = {k: v for k, v in file_data.items() if k != "registration_time"}
            update_doc: dict = {"$set": set_data}
            if "registration_time" in file_data:
                update_doc["$setOnInsert"] = {"registration_time": file_data["registration_time"]}
            op = UpdateOne({"_id": file_obj.id}, update_doc, upsert=True)
        else:
            # $setOnInsert will only insert the file if it doesn't already exist.
            op = UpdateOne({"_id": file_obj.id}, {"$setOnInsert": file_data}, upsert=True)
        operations.append(op)

    try:
        # Perform the bulk upsert. pymongo is synchronous, so running it inline
        # in an async handler blocks the whole worker's event loop for the
        # duration — and a scan sends every file of a data collection at once.
        result = await asyncio.to_thread(files_collection.bulk_write, operations, ordered=False)

        if payload.update:
            # When update=True, some files might be updated and some inserted.
            return {
                "matched_count": result.matched_count,
                "modified_count": result.modified_count,
                "upserted_count": result.upserted_count,
            }
        else:
            # When update=False, only new files are inserted. Existing ones are not modified.
            inserted_count = result.upserted_count  # Count of newly inserted files
            existing_count = len(payload.files) - inserted_count
            if existing_count > 0:
                logger.error(f"{existing_count} file(s) already exist and were not updated.")
            return {
                "inserted_count": inserted_count,
                "existing_count": existing_count,
            }
    except BulkWriteError as bwe:
        # SECURITY: do not leak BulkWriteError internals (which can include raw
        # documents / index details) to the client. Log internally, return a
        # generic message.
        logger.error(f"Bulk write error during batch upsert: {bwe.details}")
        raise HTTPException(status_code=500, detail="Internal error during batch upsert")


@files_endpoint_router.get("/list/{data_collection_id}")
async def list_registered_files(data_collection_id: str, current_user=Depends(get_current_user)):
    """
    Fetch all files registered from a Data Collection registered into a workflow.
    """

    if not current_user:
        raise HTTPException(
            status_code=400,
            detail="Current user not found.",
        )

    if not data_collection_id:
        raise HTTPException(
            status_code=400,
            detail="Data collection id must be provided.",
        )

    target_data_collection_id = ObjectId(data_collection_id)
    # SECURITY: same predicate shape as delete_file below — admin status is
    # a property of the *caller*, not of the file's owners. Keying off
    # ``permissions.owners.is_admin`` previously let any caller list every
    # file whose owner happened to be admin.
    group_ids = [] if current_user.is_admin else get_user_group_ids(current_user.id)
    if current_user.is_admin or _can_read_data_collection(
        target_data_collection_id, current_user, group_ids
    ):
        permission_match: dict = {}
    else:
        permission_match = build_access_query(current_user, "owner", group_ids)
    pipeline = [
        {"$match": {**permission_match, "data_collection_id": target_data_collection_id}},
    ]

    result = files_collection.aggregate(pipeline)
    files = list(result)
    if not current_user.is_admin:
        # A reader sees which files feed the project, not who registered them:
        # the owners' entries carry their emails.
        for file in files:
            if not has_permission(file, current_user, "owner", group_ids):
                file.pop("permissions", None)
    return convert_objectid_to_str(files)


def _can_read_data_collection(
    data_collection_id: ObjectId, user: Any, group_ids: list[ObjectId] | None = None
) -> bool:
    """Whether the user may read the project holding ``data_collection_id``.

    Mirrors ``deltatables_endpoints._build_permission_pipeline``: any viewer-level
    access (direct or through a group, ``"*"`` wildcard, or a public project).
    Those users can already read the data itself, so they may also list the
    files it was built from.
    """
    from depictio.api.v1.db import projects_collection

    return (
        projects_collection.find_one(
            {
                "workflows.data_collections._id": data_collection_id,
                **build_access_query(user, "viewer", group_ids),
            },
            {"_id": 1},
        )
        is not None
    )


def _can_edit_data_collection(
    data_collection_id: ObjectId, user: Any, group_ids: list[ObjectId] | None = None
) -> bool:
    """Whether the user may edit the project holding ``data_collection_id``.

    Editor level (so owners too), direct or through a group; admins pass
    through ``build_access_query``'s empty predicate. Upserting a file record
    writes into the collection's project, so viewer-level access is not
    enough. A collection no project holds answers False: fail closed.
    """
    from depictio.api.v1.db import projects_collection

    return (
        projects_collection.find_one(
            {
                "workflows.data_collections._id": data_collection_id,
                **build_access_query(user, "editor", group_ids),
            },
            {"_id": 1},
        )
        is not None
    )


class DeleteFilesBatchRequest(BaseModel):
    file_ids: list[str] = Field(..., min_length=1, max_length=MAX_IDS_PER_DELETE_BATCH)


@files_endpoint_router.post("/delete_batch")
async def delete_files_batch(
    payload: DeleteFilesBatchRequest, current_user=Depends(get_current_user)
):
    """
    Delete many files in one request.

    Scan cleanup used to issue one blocking round-trip per file, so removing a
    stale run meant thousands of sequential requests.

    Unknown or malformed ids are counted as ``not_found`` rather than rejected:
    the caller is reconciling its own view of the registry against the server's,
    and a partially stale list must not fail the whole cleanup.
    """
    if not current_user:
        raise HTTPException(status_code=401, detail="User not found.")

    requested = len(payload.file_ids)
    oids = [ObjectId(raw_id) for raw_id in payload.file_ids if ObjectId.is_valid(raw_id)]

    deleted = 0
    if oids:
        for dc_id in files_collection.distinct("data_collection_id", {"_id": {"$in": oids}}):
            assert_dc_project_unlocked(dc_id)
        # Same predicate as delete_file: admin bypass keyed on the caller, never
        # on a document field.
        group_ids = [] if current_user.is_admin else get_user_group_ids(current_user.id)
        query: dict = {
            "_id": {"$in": oids},
            **build_access_query(current_user, "owner", group_ids),
        }
        result = await asyncio.to_thread(files_collection.delete_many, query)
        deleted = result.deleted_count

    return {"requested": requested, "deleted": deleted, "not_found": requested - deleted}


@files_endpoint_router.delete("/delete/{file_id}")
async def delete_file(file_id: str, current_user=Depends(get_current_user)):
    """
    Delete a file from the database.
    """

    if not current_user:
        raise HTTPException(
            status_code=400,
            detail="Current user not found.",
        )

    if not file_id:
        raise HTTPException(
            status_code=400,
            detail="File id must be provided.",
        )

    target_file_id = ObjectId(file_id)
    stored_file = files_collection.find_one({"_id": target_file_id}, {"data_collection_id": 1})
    if stored_file and stored_file.get("data_collection_id") is not None:
        assert_dc_project_unlocked(stored_file["data_collection_id"])
    # SECURITY: the previous predicate ``{"permissions.owners.is_admin": True}``
    # matched any file whose owner happens to be an admin — meaning a
    # non-admin user could delete *another* admin's files. The correct check
    # is on the caller (``current_user.is_admin``), not on the file's owners.
    group_ids = [] if current_user.is_admin else get_user_group_ids(current_user.id)
    query = {
        "_id": target_file_id,
        **build_access_query(current_user, "owner", group_ids),
    }

    result = files_collection.delete_one(query)
    if result.deleted_count == 0:
        raise HTTPException(
            status_code=404,
            detail=f"No file with id {file_id} found for the current user.",
        )

    return {"message": f"Deleted file with id {file_id} successfully"}


# Supported image extensions for serving
SUPPORTED_IMAGE_EXTENSIONS = frozenset(
    [".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tiff"]
)


def _parse_s3_path(s3_path: str) -> tuple[str, str]:
    """Parse an S3 path into bucket and key components."""
    path = s3_path[5:] if s3_path.startswith("s3://") else s3_path
    parts = path.split("/", 1)
    if len(parts) < 2:
        raise ValueError(f"Invalid S3 path format: {s3_path}")
    return parts[0], parts[1]


def _get_mime_type(file_path: str) -> str:
    """Get MIME type for a file based on its extension."""
    # Explicit mapping for image types that may not be in system mimetypes
    ext_lower = file_path.lower()
    if ext_lower.endswith(".webp"):
        return "image/webp"
    if ext_lower.endswith(".avif"):
        return "image/avif"

    mime_type, _ = mimetypes.guess_type(file_path)
    return mime_type or "application/octet-stream"


def _validate_image_path(key: str) -> bool:
    """Validate an S3 key for traversal safety and supported image format.

    S3 keys are POSIX-style, so normalization is done with ``posixpath``. The
    raw key is rejected up front for any ``..`` segment or leading slash, then
    the same assertions are re-run on the normalized form to catch sequences
    that collapse into an escape (e.g. ``a/../../b``) or that resolve to an
    absolute path after normalization.
    """
    # Reject empty keys and obvious traversal markers on the raw input.
    if not key or ".." in key or key.startswith("/"):
        return False

    # Re-assert on the normalized form. normpath collapses ``.``/``..``
    # segments and duplicate slashes; if the result escapes upward, becomes
    # absolute, or differs from the (trailing-slash-stripped) original, reject.
    normalized = posixpath.normpath(key)
    if (
        normalized.startswith("/")
        or normalized == ".."
        or normalized.startswith("../")
        or "/../" in normalized
        or normalized != key.rstrip("/")
    ):
        return False

    lower_key = normalized.lower()
    return any(lower_key.endswith(ext) for ext in SUPPORTED_IMAGE_EXTENSIONS)


# ---------------------------------------------------------------------------
# serve/image access control
# ---------------------------------------------------------------------------


async def optional_media_viewer(
    token: str | None = Depends(oauth2_scheme_optional),
    request: Request = None,  # type: ignore[assignment]
) -> Any | None:
    """The caller as a User, or None when unauthenticated.

    Unlike ``get_user_or_anonymous`` this never raises for a missing or invalid
    token: the media routes resolve callers from a signed URL first, and a
    request without one is treated as unauthenticated (denied unless the image
    belongs to a public project).
    """
    try:
        return await get_user_or_anonymous(token, request)
    except HTTPException:
        return None


def _image_dc_project_candidates() -> list[tuple[list[tuple[str, str]], dict]]:
    """Projects whose data collections name an S3 base folder, with prefixes.

    Returns one ``(prefixes, project)`` per project: ``prefixes`` is the list of
    ``(bucket, key-prefix)`` pairs every image-like DC of that project covers.
    Data collections live embedded under ``workflows``, so the image key is
    tied to a project by prefix rather than by an exact document lookup.
    """
    from depictio.api.v1.db import projects_collection

    out: list[tuple[list[tuple[str, str]], dict]] = []
    for project in projects_collection.find(
        {
            "workflows.data_collections.config.dc_specific_properties.s3_base_folder": {
                "$exists": True
            }
        },
        # Every field the permission helper reads: without the internal
        # read-only flag (#1526) an internal reader is refused every image.
        {
            "is_public": 1,
            "permissions": 1,
            "workflows": 1,
            INTERNAL_READ_FLAG: 1,
            ANONYMOUS_READ_FLAG: 1,
        },
    ):
        prefixes: list[tuple[str, str]] = []
        for wf in project.get("workflows") or []:
            for dc in wf.get("data_collections") or []:
                base = ((dc.get("config") or {}).get("dc_specific_properties") or {}).get(
                    "s3_base_folder"
                )
                if not base:
                    continue
                try:
                    dc_bucket, dc_key = _parse_s3_path(str(base))
                except ValueError:
                    continue
                prefixes.append((dc_bucket, dc_key.rstrip("/") + "/"))
        if prefixes:
            out.append((prefixes, project))
    return out


def _covering_image_projects(bucket: str, key: str, candidates: list[tuple]) -> list[dict]:
    """Candidate projects whose base folder covers the requested key."""
    return [
        project
        for prefixes, project in candidates
        if any(dc_bucket == bucket and key.startswith(prefix) for dc_bucket, prefix in prefixes)
    ]


def _caller_can_read_image_projects(projects: list[dict], current_user: Any | None) -> bool:
    """Viewer access on any covering project (public floor included)."""
    if not projects or current_user is None:
        return False
    if current_user.is_admin:
        return True
    group_ids = get_user_group_ids(current_user.id)
    return any(has_permission(p, current_user, "viewer", group_ids) for p in projects)


def signed_serve_image_url(s3_path: str) -> str:
    """A serve/image URL for ``s3_path``, signed instead of session-gated.

    ``s3_path`` must already have passed the bucket lock and path validation.
    """
    bucket, key = _parse_s3_path(s3_path)
    query = signed_media.signed_query(SCOPE_SERVE_IMAGE, key)
    return f"{API_PREFIX}/files/serve/image?s3_path={quote(s3_path, safe='')}&{query}"


@files_endpoint_router.get("/serve/image")
async def serve_image(
    s3_path: str = Query(
        ..., description="Full S3 path to the image (e.g., s3://bucket/path/image.png)"
    ),
    exp: str | None = Query(None, description="Expiry of the URL signature (unix seconds)"),
    sig: str | None = Query(None, description="HMAC over the object key and expiry"),
    current_user: Any | None = Depends(optional_media_viewer),
):
    """
    Serve images from S3 via streaming.

    Access is bucket-locked to the configured S3 bucket and the key is
    traversal-hardened, so this endpoint can only stream objects from
    Depictio's own bucket. A caller must either present a valid short-lived
    signature (minted by ``POST /files/serve/image/sign``, since ``<img>`` tags
    cannot send an Authorization header) or hold viewer access to a project
    whose image data collection covers the key. Anonymous callers are served
    only when that project is public.
    """
    decoded_path = unquote(s3_path)

    try:
        bucket, key = _parse_s3_path(decoded_path)
    except ValueError as e:
        logger.error(f"Invalid S3 path: {decoded_path} - {e}")
        raise HTTPException(status_code=400, detail=f"Invalid S3 path format: {str(e)}")

    # SECURITY: lock serving to Depictio's configured bucket. Without this an
    # attacker could point s3_path at any bucket the S3 credentials can read.
    if bucket != settings.s3.bucket:
        logger.warning(f"Image request for disallowed bucket rejected: {bucket}")
        raise HTTPException(status_code=403, detail="Access to the requested bucket is forbidden")

    if not _validate_image_path(key):
        logger.warning(f"Invalid image path rejected: {key}")
        raise HTTPException(status_code=400, detail="Invalid image path or unsupported format")

    # SECURITY: private projects' images are no longer served to anyone who
    # asks. A signature minted for this exact key replaces the session check;
    # otherwise the caller needs viewer access (or a public project).
    authorized = signed_media.verify(SCOPE_SERVE_IMAGE, key, exp, sig)
    if not authorized:
        covering = _covering_image_projects(bucket, key, _image_dc_project_candidates())
        if not _caller_can_read_image_projects(covering, current_user):
            logger.warning(f"Denied image request for {bucket}/{key}")
            raise HTTPException(status_code=403, detail="No access to this image")

    try:
        response = s3_client.get_object(Bucket=bucket, Key=key)
        content_type = _get_mime_type(key)
        filename = key.split("/")[-1]

        def iterfile():
            for chunk in response["Body"].iter_chunks(chunk_size=8192):
                yield chunk

        return StreamingResponse(
            iterfile(),
            media_type=content_type,
            headers={
                "Cache-Control": "public, max-age=3600",
                "Content-Disposition": f'inline; filename="{filename}"',
            },
        )
    except s3_client.exceptions.NoSuchKey:
        logger.warning(f"Image not found: {bucket}/{key}")
        raise HTTPException(status_code=404, detail="Image not found")
    except s3_client.exceptions.NoSuchBucket:
        logger.error(f"Bucket not found: {bucket}")
        raise HTTPException(status_code=404, detail="Storage bucket not found")
    except Exception as e:
        # SECURITY: log the underlying error internally, but do not leak
        # exception details (which may include S3 internals) to the client.
        logger.error(f"Error serving image {bucket}/{key}: {e}")
        raise HTTPException(status_code=500, detail="Error retrieving image")


class SignServeImagesRequest(BaseModel):
    s3_paths: list[str] = Field(..., max_length=500)


@files_endpoint_router.post("/serve/image/sign")
async def sign_serve_images(
    payload: SignServeImagesRequest,
    current_user: Any = Depends(get_user_or_anonymous),
):
    """Exchange S3 image paths for short-lived signed serve/image URLs.

    ``<img>`` tags cannot carry the caller's Authorization header, so the
    viewer swaps the paths it got from the listing endpoints for signed URLs
    here, one request for a whole gallery. Every path is authorized like a
    direct serve/image read; paths the caller may not read are omitted from the
    answer, so the client falls back to its placeholder instead of a 403 per
    thumbnail.
    """
    candidates: list[tuple] | None = None
    urls: dict[str, str] = {}
    for raw in dict.fromkeys(payload.s3_paths):
        try:
            bucket, key = _parse_s3_path(raw)
        except ValueError:
            continue
        if bucket != settings.s3.bucket or not _validate_image_path(key):
            continue
        if candidates is None:
            candidates = _image_dc_project_candidates()
        covering = _covering_image_projects(bucket, key, candidates)
        if not _caller_can_read_image_projects(covering, current_user):
            continue
        urls[raw] = signed_serve_image_url(raw)
    return {"urls": urls, "expires_in": signed_media.MEDIA_URL_TTL_SECONDS}


# ---------------------------------------------------------------------------
# indexed_file DCs: presigned, range-capable URLs
# ---------------------------------------------------------------------------
#
# GenomeSpy's lazy data sources (vcf, bam, bigwig, bigbed, gff3, tabix,
# indexedFasta) read their objects straight from storage with HTTP range
# requests, so the bytes must never pass through this API. What the API hands
# out is a short-lived presigned URL and the manifest saying which samples
# exist. Two consequences shape the code below:
#
# 1. The URL is signed against the *browser-reachable* endpoint
#    (``settings.minio.external_url``), not the in-cluster one. SigV4 signs the
#    host, so a URL signed for ``http://minio:9000`` fails from a browser even
#    when the bytes are reachable another way.
# 2. The storage must send CORS headers for Range, and expose
#    Content-Range / Accept-Ranges. See the MinIO service in
#    docker-compose.dev.yaml and docs/indexed-files.md.
#
# Where browsers cannot reach S3 at all (IP-only installs, Serve apps),
# ``DEPICTIO_S3_BROWSER_ACCESS=proxy`` hands out URLs of
# ``/files/indexed/{dc}/object/{sample}/{name}`` instead (#1420): the API
# streams the object by byte range, behind the same access check. They are
# signed like the genome browser's (``jbrowse.signing``): GenomeSpy and the 3D
# viewer fetch them without an Authorization header.

#: Lifetime of a presigned indexed-file URL. Long enough for a reader to pan a
#: track, short enough that a leaked link dies on its own.
INDEXED_FILE_URL_TTL_SECONDS = 15 * 60

_presign_client = None


def _presigning_s3_client():
    """boto3 client whose signatures are valid for the browser's endpoint.

    Built lazily and once: instantiating a boto3 client costs a session load,
    and this one is only needed by deployments that expose indexed files.
    """
    global _presign_client
    if _presign_client is None:
        import boto3
        from botocore.client import Config

        _presign_client = boto3.client(
            "s3",
            aws_access_key_id=settings.minio.aws_access_key_id,
            aws_secret_access_key=settings.minio.aws_secret_access_key,
            endpoint_url=settings.minio.external_url,
            verify=settings.minio.verify_tls,
            config=Config(signature_version="s3v4"),
        )
    return _presign_client


def presign_indexed_file(key: str, ttl_seconds: int = INDEXED_FILE_URL_TTL_SECONDS) -> str:
    """Presigned GET URL for one bucket object, valid for ``ttl_seconds``."""
    return _presigning_s3_client().generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.minio.bucket, "Key": key},
        ExpiresIn=ttl_seconds,
    )


API_PREFIX = "/depictio/api/v1"
#: What the indexed-file proxy URLs are signed for (``jbrowse.signing``).
_PROXY_SCOPE = "indexed"
_PROXY_ROLE = "object"


def _proxied_indexed_file_url(dc_oid: ObjectId, key: str, uid: str) -> str | None:
    """Signed URL of ``key`` on the proxy route, valid as long as a presigned one.

    The path ends with the object's own name, which the 3D viewer reads the
    format from. None when ``key`` is not one ``indexed_file_s3_key`` builds.
    """
    import time

    from depictio.api.v1.services.jbrowse import signing

    rest, name = posixpath.split(key)
    sample = posixpath.basename(rest)
    try:
        if indexed_file_s3_key(str(dc_oid), sample, name) != key:
            return None
    except ValueError:
        return None
    exp = int(time.time()) + INDEXED_FILE_URL_TTL_SECONDS
    sig = signing.sign(_PROXY_SCOPE, str(dc_oid), key, _PROXY_ROLE, uid, exp)
    query = urlencode({"uid": uid, "exp": exp, "sig": sig})
    return (
        f"{API_PREFIX}/files/indexed/{dc_oid}/object/"
        f"{quote(sample, safe='')}/{quote(name, safe='')}?{query}"
    )


def indexed_file_url(dc_oid: ObjectId, key: str, current_user) -> str:
    """The URL a browser reads one indexed-file object from (``s3.browser_access``)."""
    if settings.s3.browser_access == "proxy":
        proxied = _proxied_indexed_file_url(dc_oid, key, str(current_user.id))
        if proxied is not None:
            return proxied
    return presign_indexed_file(key)


def _indexed_file_dc_properties(dc_oid: ObjectId) -> dict:
    """``dc_specific_properties`` of an indexed_file DC, from the project doc.

    Data collections live embedded under ``workflows[].data_collections[]``;
    there is no top-level document to look up. Returns an empty dict when the
    DC is not an indexed_file one, which the callers turn into a 404.
    """
    from depictio.api.v1.db import projects_collection

    project_doc = projects_collection.find_one(
        {"workflows.data_collections._id": dc_oid},
        {"workflows.data_collections": 1},
    )
    if not project_doc:
        return {}
    for wf in project_doc.get("workflows", []) or []:
        for dc in wf.get("data_collections", []) or []:
            if (dc.get("_id") or dc.get("id")) != dc_oid:
                continue
            config = dc.get("config") or {}
            if str(config.get("type", "")).lower() != "indexed_file":
                return {}
            return config.get("dc_specific_properties") or {}
    return {}


def _effective_index_suffix(properties: dict) -> str:
    """Index suffix for a DC's properties dict, falling back to the format default."""
    explicit = properties.get("index_suffix")
    if explicit is not None:
        return str(explicit)
    return DEFAULT_INDEX_SUFFIX.get(str(properties.get("format", "")).lower(), "")


@files_endpoint_router.get("/indexed/{data_collection_id}")
async def list_indexed_files(
    data_collection_id: str,
    current_user=Depends(get_user_or_anonymous),
):
    """Manifest of an indexed_file DC: one entry per sample, with presigned URLs.

    This is what a file-backed track fetches before it builds its GenomeSpy
    spec: it needs the format (which lazy source to declare), the assembly and,
    per sample, a URL for the object and one for its index.
    """
    try:
        dc_oid = ObjectId(str(data_collection_id))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid dc_id: {exc}") from exc

    _assert_indexed_file_access(dc_oid, current_user)

    properties = _indexed_file_dc_properties(dc_oid)
    if not properties:
        raise HTTPException(
            status_code=404, detail="Data collection not found or not an indexed_file collection."
        )

    index_suffix = _effective_index_suffix(properties)
    docs = files_collection.find(
        {"data_collection_id": dc_oid, "s3_key": {"$ne": None}},
        {"sample": 1, "filename": 1, "filesize": 1, "s3_key": 1, "index_s3_key": 1},
    )

    entries = []
    for doc in docs:
        key = doc.get("s3_key")
        if not key:
            continue
        index_key = doc.get("index_s3_key")
        entries.append(
            {
                "sample": doc.get("sample") or "",
                "name": doc.get("filename") or posixpath.basename(str(key)),
                "size_bytes": doc.get("filesize"),
                "url": indexed_file_url(dc_oid, str(key), current_user),
                "index_url": (
                    indexed_file_url(dc_oid, str(index_key), current_user) if index_key else None
                ),
            }
        )
    entries.sort(key=lambda e: (e["sample"], e["name"]))

    return {
        "data_collection_id": str(dc_oid),
        "format": str(properties.get("format", "")).lower(),
        "index_suffix": index_suffix,
        "assembly": properties.get("assembly"),
        "sample_col": properties.get("sample_col", "sample"),
        "expires_in": INDEXED_FILE_URL_TTL_SECONDS,
        "files": entries,
    }


@files_endpoint_router.get("/{data_collection_id}/{sample}/{name}")
async def get_indexed_file_url(
    data_collection_id: str,
    sample: str,
    name: str,
    current_user=Depends(get_user_or_anonymous),
):
    """Presigned URL for one object of an indexed_file DC, valid 15 minutes.

    The key is rebuilt from the path parameters through ``indexed_file_s3_key``
    rather than read from the request, so a caller-supplied ``sample`` or
    ``name`` cannot reach outside the DC's own prefix. The object must also be
    registered for this DC, which is what stops a reader with access to one DC
    from guessing keys in another.
    """
    try:
        dc_oid = ObjectId(str(data_collection_id))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid dc_id: {exc}") from exc

    _assert_indexed_file_access(dc_oid, current_user)

    try:
        key = indexed_file_s3_key(str(dc_oid), unquote(sample), unquote(name))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    doc = files_collection.find_one(
        {"data_collection_id": dc_oid, "$or": [{"s3_key": key}, {"index_s3_key": key}]},
        {"filesize": 1, "index_filesize": 1, "s3_key": 1},
    )
    if not doc:
        raise HTTPException(status_code=404, detail="File not found for this data collection.")

    is_index = doc.get("s3_key") != key
    return {
        "url": indexed_file_url(dc_oid, key, current_user),
        "expires_in": INDEXED_FILE_URL_TTL_SECONDS,
        "size_bytes": doc.get("index_filesize") if is_index else doc.get("filesize"),
    }


def _signed_url_reader(dc_oid: ObjectId, key: str, request: Request):
    """The user a signed proxy URL was minted for, or None when it does not verify."""
    from types import SimpleNamespace

    from depictio.api.v1.db import users_collection
    from depictio.api.v1.services.jbrowse import signing

    q = request.query_params
    uid = q.get("uid")
    if not uid or not ObjectId.is_valid(uid):
        return None
    if not signing.verify(
        _PROXY_SCOPE, str(dc_oid), key, _PROXY_ROLE, uid, q.get("exp"), q.get("sig")
    ):
        return None
    if is_internal_reader_id(uid):
        # An internal reader (#1526) is never stored: the signature is its
        # proof, and its id alone limits it to the opted-in projects.
        return SimpleNamespace(id=ObjectId(uid), is_admin=False, is_anonymous=True)
    doc = users_collection.find_one({"_id": ObjectId(uid)}, {"is_admin": 1, "is_anonymous": 1})
    if doc is None:
        return None
    return SimpleNamespace(
        id=doc["_id"],
        is_admin=bool(doc.get("is_admin")),
        is_anonymous=bool(doc.get("is_anonymous")),
    )


async def _optional_reader(request: Request):
    """The caller when a bearer token (or public/single-user mode) identifies one."""
    from depictio.api.v1.endpoints.user_endpoints.routes import oauth2_scheme_optional

    try:
        return await get_user_or_anonymous(await oauth2_scheme_optional(request))
    except HTTPException:
        return None


@files_endpoint_router.api_route(
    "/indexed/{data_collection_id}/object/{sample}/{name}", methods=["GET", "HEAD"]
)
async def proxy_indexed_file(
    data_collection_id: str,
    sample: str,
    name: str,
    request: Request,
    bearer=Depends(_optional_reader),
) -> Response:
    """Serve (a byte range of) one object of an indexed_file DC through the API.

    For instances whose S3 browsers cannot reach (``DEPICTIO_S3_BROWSER_ACCESS=proxy``,
    #1420). The URL is signed for one object and one user (``indexed_file_url``);
    a bearer token works too. The reader's access to the DC is checked on every
    request, as for a presigned URL, and the key is rebuilt server side and must
    be registered for the DC.
    """
    try:
        dc_oid = ObjectId(str(data_collection_id))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid dc_id: {exc}") from exc
    try:
        key = indexed_file_s3_key(str(dc_oid), unquote(sample), unquote(name))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    reader = _signed_url_reader(dc_oid, key, request) or bearer
    if reader is None:
        raise HTTPException(status_code=401, detail="Missing or expired file URL signature")
    _assert_indexed_file_access(dc_oid, reader)

    registered = files_collection.find_one(
        {"data_collection_id": dc_oid, "$or": [{"s3_key": key}, {"index_s3_key": key}]},
        {"_id": 1},
    )
    if not registered:
        raise HTTPException(status_code=404, detail="File not found for this data collection.")

    from depictio.api.v1.endpoints.jbrowse_endpoints.routes import serve_source
    from depictio.api.v1.services import remote_read

    src = remote_read.ByteSource("depictio_s3", bucket=settings.s3.bucket, key=key)
    return await asyncio.to_thread(serve_source, request, src, key)


def _assert_indexed_file_access(dc_oid: ObjectId, current_user) -> None:
    """Project-level read check, shared with the advanced-viz DC routes.

    Imported lazily: ``advanced_viz_endpoints`` and this module are both pulled
    in by ``routers.py``, and a module-level import would tie their import
    order together for no gain.
    """
    from depictio.api.v1.endpoints.advanced_viz_endpoints.routes import _assert_dc_access

    _assert_dc_access(dc_oid, current_user)
