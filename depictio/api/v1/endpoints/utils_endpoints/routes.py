import asyncio
from datetime import datetime
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Header,
    HTTPException,
    Response,
    UploadFile,
)
from pydantic import BaseModel

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.db import (
    dashboards_collection,
    data_collections_collection,
    deltatables_collection,
    files_collection,
    runs_collection,
    workflows_collection,
)
from depictio.api.v1.endpoints.user_endpoints.core_functions import (
    _async_fetch_user_from_token,
    _default_admin,
)
from depictio.api.v1.endpoints.user_endpoints.routes import (
    get_current_user,
    oauth2_scheme_optional,
)
from depictio.api.v1.endpoints.utils_endpoints.core_functions import (
    cleanup_orphaned_s3_files,
)
from depictio.api.v1.endpoints.utils_endpoints.infrastructure_diagnostics import (
    run_comprehensive_diagnostics,
)
from depictio.api.v1.endpoints.utils_endpoints.process_data_collections import (
    process_initial_data_collections,
)
from depictio.api.v1.s3 import instance_backend
from depictio.api.v1.services.lab_data.connections import available as lab_connections_available
from depictio.api.v1.services.lab_data.store import available as lab_data_available
from depictio.models.models.branding import BrandTheme, InstanceLook, resolve_brand_theme
from depictio.models.models.users import UserBeanie
from depictio.version import get_api_version, get_version

# Define the router
utils_endpoint_router = APIRouter()


# Destructive dev-only endpoint: drops the S3 bucket content. Gated behind
# settings.enable_dev_endpoints so it 404s in production even for admins.
@utils_endpoint_router.get("/drop_S3_content")
async def drop_S3_content(current_user=Depends(get_current_user)):
    if not settings.enable_dev_endpoints:
        raise HTTPException(status_code=404, detail="Not found")

    if not current_user:
        raise HTTPException(status_code=401, detail="Current user not found.")

    # Check if the user is an admin
    if not current_user.is_admin:
        logger.warning(
            f"Denied drop_S3_content: non-admin user {current_user.id} ({current_user.email})"
        )
        raise HTTPException(status_code=403, detail="User is not an admin.")

    # List and delete all objects in the bucket
    deleted = instance_backend.delete_prefix("")
    logger.info(f"Deleted {deleted} objects...")

    logger.info("All objects deleted from the bucket.")

    # FIXME: remove this - only for testing purposes
    # Delete directory content directly from the file system
    # shutil.rmtree(settings.s3.data_dir)

    return {"message": "S3 bucket content dropped"}


# Destructive dev-only endpoint: drops all MongoDB collections. Gated behind
# settings.enable_dev_endpoints so it 404s in production even for admins.
@utils_endpoint_router.get("/drop_all_collections")
async def drop_all_collections(current_user=Depends(get_current_user)):
    if not settings.enable_dev_endpoints:
        raise HTTPException(status_code=404, detail="Not found")

    if not current_user:
        raise HTTPException(status_code=401, detail="Current user not found.")

    # Check if the user is an admin
    if not current_user.is_admin:
        logger.warning(
            f"Denied drop_all_collections: non-admin user {current_user.id} ({current_user.email})"
        )
        raise HTTPException(status_code=403, detail="User is not an admin.")

    workflows_collection.drop()
    data_collections_collection.drop()
    runs_collection.drop()
    files_collection.drop()
    deltatables_collection.drop()
    dashboards_collection.drop()
    return {"message": "All collections dropped"}


@utils_endpoint_router.get("/status")
async def status():
    """
    Check if the server is online.
    This endpoint is public and does not require authentication.

    Also reports where the viewer lives. Clients that ingest data have no other
    way to build a link to what they just created: the CLI knows `api_base_url`
    and nothing else, and the two are routinely different hosts and ports. This
    is the deployment's public front door, the address people type into a
    browser, so publishing it here adds no exposure that browsing to it does not.
    """
    return {
        "status": "online",
        "version": get_version(),
        "viewer_url": settings.viewer.external_url,
    }


@utils_endpoint_router.get("/server-info")
async def server_info(
    token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """Version and links for the account menu, plus the release check for admins.

    Never 401s: the menu is rendered for anonymous and single-user visitors too.
    The user is resolved from an optional bearer token exactly as
    ``/auth/me/optional`` does (including its single-user-mode admin), and only
    to decide whether to include ``version_check``. That block says whether a
    newer release exists, which is operator information, so everyone else gets
    ``null``.
    """
    from depictio.api.v1.internal_access import internal_access_active
    from depictio.api.v1.permissions import anonymous_public_projects_active
    from depictio.api.v1.services.version_check import public_block

    user = None
    if token:
        try:
            user = await _async_fetch_user_from_token(token)
        except Exception as exc:  # noqa: BLE001 - any auth failure means anonymous here
            logger.debug(f"/server-info: token resolution failed ({exc}); treating as anonymous")
    if user is None and settings.auth.is_single_user_mode:
        # Same fallback as `/auth/me/optional`: with no login in single-user mode
        # (`depictio local up`) the visitor acts as the admin everywhere else, so
        # they are the one who should hear about an update.
        user = await _default_admin()

    repository_url = f"https://github.com/{settings.version_check.repository}"
    version = get_version()
    return {
        "status": "online",
        "version": version,
        "api_version": get_api_version(),
        "repository_url": repository_url,
        "release_notes_url": f"{repository_url}/releases/tag/v{version}",
        "docs_url": "https://depictio.github.io/depictio-docs/",
        "version_check": public_block() if getattr(user, "is_admin", False) else None,
        # UI switches only: each feature's API keeps its own settings.
        "features": {
            "migration": settings.migration.ui_enabled,
            # Import from a lab data platform: on, and a platform to import from.
            "lab_data": lab_data_available(),
            # Keeping one's platform token in the profile.
            "lab_connections": lab_connections_available(),
            "changes_since": settings.dashboard_versions.changes_since_enabled,
            "static_export": settings.static_export.enabled,
            # Visitors' download of a pre-built bundle (#1480): both switches.
            "static_export_public_download": (
                settings.static_export.enabled and settings.static_export.public_download_enabled
            ),
            # What a public project offers until its owner decides.
            "static_export_public_download_default": (
                settings.static_export.public_download_default
            ),
            "notebook_export": settings.notebook_export.enabled,
            # The report layer's editor, which only exists when export does.
            "report_editor": (
                settings.notebook_export.enabled and settings.notebook_export.report_editor
            ),
            "usage_stats": settings.usage_stats.enabled,
            # Internal read-only access (#1526): owners may open a project to
            # it. Whether *this* client qualifies is /auth/me/optional's answer.
            "internal_readonly": internal_access_active(),
            # Owners may choose the "Public" visibility (anyone, without an
            # account) on this instance behind sign-in. A public-mode instance
            # needs no switch: its public projects are everyone's already.
            "anonymous_public_projects": anonymous_public_projects_active(),
            # Where the instance keeps its data (#1358): the backend's name and
            # the scheme its stored locations carry. No bucket name.
            "storage": {"backend": instance_backend.name, "scheme": instance_backend.scheme},
        },
    }


@utils_endpoint_router.get("/public-config")
async def public_config():
    """Runtime configuration the frontend needs before a user is known.

    The viewer is a static nginx-served Vite build, so it has no access to the
    deployment's environment at runtime — per-deployment settings like the Google
    Analytics measurement ID cannot be baked in at image build time and have to be
    fetched. This endpoint is that channel.

    Public and unauthenticated, like ``/status``, because it is read before login.
    Only values that are safe for anyone who can reach the frontend belong here: a
    GA measurement ID is already visible in the page's network traffic once
    injected, so exposing it changes nothing.
    """
    from depictio.api.v1.services.branding import (
        get_default_chrome,
        resolve_effective_brand_theme,
    )

    ga = settings.google_analytics
    return {
        "google_analytics": {
            "enabled": ga.is_configured,
            # Withheld unless actually enabled, so a half-configured deployment
            # does not leak a property ID it is not using.
            "tracking_id": ga.tracking_id if ga.is_configured else None,
        },
        # Instance brand theme (#397): logo / name / palette / surfaces /
        # figure colors for e.g. a core facility deployment. Env defaults
        # overridden by the admin panel's live settings, with the derived
        # values (figure colorway, sequential scale) already materialised so
        # the SPA never re-derives them. Always emitted (an unbranded
        # instance sends the resolved defaults) so the contract is shape-stable.
        #
        # Read past the cache. That cache is a per-process global with a 30s
        # TTL, and `set_brand_theme_overrides` can only invalidate the worker
        # that served the write — with the default 4 Gunicorn workers, three
        # of them keep serving the previous theme for up to 30s, so an admin's
        # save appeared to apply or not depending on which worker answered.
        # This endpoint runs once per page load, not per render, so the
        # find_one it costs is noise next to the rest of a page load; the
        # cache still shields the figure render path, which is what it was
        # added for. A store that is down still degrades to env defaults
        # inside get_effective_brand_theme rather than failing the request.
        "branding": resolve_effective_brand_theme(use_cache=False).model_dump(exclude_none=True),
        # Instance default chrome style (Glass / Classic), set from the admin
        # Branding panel; null means Glass. A reader's own pick overrides it.
        "default_chrome": get_default_chrome(),
        # Opt-in "give feedback" link (off unless a deployment points it
        # somewhere). The URL is a template the SPA fills with what the reader
        # is looking at; it is already public config, since anyone who can open
        # the dashboard can read the link off the button.
        "feedback": {
            "enabled": settings.feedback.is_configured,
            "url": settings.feedback.url if settings.feedback.is_configured else None,
            "label": settings.feedback.label,
        },
    }


# ── Admin branding (issue #397, admin UI) ────────────────────────────────────
# Live overrides of the DEPICTIO_BRANDING_* env defaults, persisted in the
# `instance_settings` collection and served to every visitor through
# /utils/public-config above. Admin only.
#
# The request body IS the shared BrandTheme model, so every colour/URL/radius
# rule is enforced by the model's own validators (FastAPI turns their
# ValueErrors into 422s) rather than by a hand-written mirror that can drift.


def _require_admin(current_user) -> None:
    if not getattr(current_user, "is_admin", False):
        raise HTTPException(status_code=403, detail="User is not an admin.")


def _branding_admin_view() -> dict:
    """The three layers the panel needs: what env sets, what the admin
    overrode, and the resolved result the rest of the app sees."""
    from depictio.api.v1.services.branding import (
        env_brand_theme,
        get_brand_theme_overrides,
        get_default_chrome,
        resolve_effective_brand_theme,
    )

    return {
        "overrides": get_brand_theme_overrides().model_dump(exclude_none=True),
        "default_chrome": get_default_chrome(),
        "env_defaults": env_brand_theme().model_dump(exclude_none=True),
        "effective": resolve_effective_brand_theme(use_cache=False).model_dump(exclude_none=True),
    }


@utils_endpoint_router.get("/branding/presets")
async def list_branding_presets():
    """Named starting palettes offered by the /admin Branding panel.

    Public: these are static design constants, and the login page is already
    branded before a user is known.
    """
    from depictio.models.models.branding import BRAND_PRESETS, BrandTheme, resolve_brand_theme

    return {
        "presets": [
            {
                "id": preset_id,
                "label": preset["label"],
                "theme": preset["theme"],
                # Resolved alongside so the picker can show real swatches
                # without re-implementing the derivation in TypeScript.
                "preview": resolve_brand_theme(BrandTheme(**preset["theme"])).model_dump(
                    exclude_none=True
                ),
            }
            for preset_id, preset in BRAND_PRESETS.items()
        ]
    }


@utils_endpoint_router.post("/branding/resolve")
async def resolve_branding(theme: BrandTheme, current_user=Depends(get_current_user)):
    """Resolve a brand theme without saving it — the live-preview channel.

    The derived figure colors are deliberately computed in one place
    (``models/branding.py``) so the server and the SPA can't drift. That means
    an unsaved draft in the Branding panel has to come here to be resolved
    rather than re-deriving client-side. Pure computation on the supplied
    input: no instance state is read or written, so any signed-in user may
    call it (the dashboard appearance panel is used by editors, not admins).
    """
    del current_user  # authentication only — nothing user-specific is returned
    return resolve_brand_theme(theme).model_dump(exclude_none=True)


@utils_endpoint_router.get("/branding")
async def get_branding_admin(current_user=Depends(get_current_user)):
    """Current branding state for the admin panel: overrides, env, effective."""
    _require_admin(current_user)
    return _branding_admin_view()


@utils_endpoint_router.put("/branding")
async def put_branding_admin(theme: BrandTheme, current_user=Depends(get_current_user)):
    """Replace the admin brand-theme overrides. Null/omitted fields fall back to env."""
    _require_admin(current_user)
    from depictio.api.v1.services.branding import set_brand_theme_overrides

    set_brand_theme_overrides(theme)
    logger.info(f"Branding overrides updated by {getattr(current_user, 'email', '?')}")
    return _branding_admin_view()


@utils_endpoint_router.put("/branding/look")
async def put_branding_look(look: InstanceLook, current_user=Depends(get_current_user)):
    """Set the instance's default chrome style (``null`` = Glass)."""
    _require_admin(current_user)
    from depictio.api.v1.services.branding import set_default_chrome

    set_default_chrome(look.default_chrome)
    logger.info(
        f"Default look set to {look.default_chrome!r} by {getattr(current_user, 'email', '?')}"
    )
    return _branding_admin_view()


@utils_endpoint_router.delete("/branding")
async def delete_branding_admin(current_user=Depends(get_current_user)):
    """Clear every override — the deployment's env defaults apply again."""
    _require_admin(current_user)
    from depictio.api.v1.services.branding import set_brand_theme_overrides, set_default_chrome

    set_default_chrome(None)
    set_brand_theme_overrides(None)
    logger.info(f"Branding overrides reset by {getattr(current_user, 'email', '?')}")
    return _branding_admin_view()


@utils_endpoint_router.post("/branding/logo/{variant}")
async def upload_branding_logo(
    variant: Literal["light", "dark"],
    file: UploadFile = File(...),
    current_user=Depends(get_current_user),
):
    """Store an instance logo (light or dark variant) and point the override at it.

    The bytes go to MongoDB, not to the container's filesystem: the theme
    document survives a rebuild and its logo has to survive with it.
    """
    _require_admin(current_user)
    from depictio.api.v1.services.branding import (
        instance_logo_key,
        patch_brand_theme_overrides,
        store_logo_asset,
        validate_logo_upload,
    )

    content = await file.read()
    try:
        validate_logo_upload(file.content_type, content)
    except ValueError as exc:
        raise HTTPException(status_code=415, detail=str(exc))

    logo_url = store_logo_asset(instance_logo_key(variant), content, file.content_type)
    patch = {"logo_url" if variant == "light" else "logo_url_dark": logo_url}
    # An upload is an unambiguous "use this logo", so it also lifts a prior
    # "no logo" choice rather than silently storing an unused URL.
    if variant == "light":
        patch["logo_mode"] = "custom"
    patch_brand_theme_overrides(patch)
    logger.info(f"Branding logo ({variant}) updated by {getattr(current_user, 'email', '?')}")
    return _branding_admin_view()


@utils_endpoint_router.get("/branding/logo/{variant}")
async def get_branding_logo(variant: Literal["light", "dark"]):
    """Serve a stored instance logo.

    Deliberately unauthenticated: the login card renders the deployment's logo
    before anyone has signed in, and this is the same image `/static/branding`
    served to everyone before the bytes moved into MongoDB.
    """
    from depictio.api.v1.services.branding import (
        LOGO_CACHE_CONTROL,
        instance_logo_key,
        read_logo_asset,
    )

    asset = read_logo_asset(instance_logo_key(variant))
    if asset is None:
        raise HTTPException(status_code=404, detail="No logo stored for this variant.")
    content, content_type = asset
    return Response(
        content=content,
        media_type=content_type,
        headers={"Cache-Control": LOGO_CACHE_CONTROL},
    )


@utils_endpoint_router.get("/telemetry/preview")
async def telemetry_preview(current_user=Depends(get_current_user)):
    """Show exactly what anonymous installation telemetry would send. Admin only.

    Telemetry defaults to on, so operators are owed a way to verify the claim that
    it carries nothing identifying — on their own deployment, with their own data,
    rather than by trusting the documentation. This returns the real payload built
    by the real builder.

    Reads the send guard rather than claiming it, so inspecting the payload never
    consumes the day's slot and suppresses the actual heartbeat.
    """
    if not getattr(current_user, "is_admin", False):
        raise HTTPException(status_code=403, detail="User is not an admin.")

    from depictio.api.v1.telemetry.guard import has_sent
    from depictio.api.v1.telemetry.payload import build_heartbeat_properties
    from depictio.api.v1.telemetry.tasks import suppression_reason
    from depictio.telemetry.schema import EVENT_HEARTBEAT, EVENT_INSTALL

    suppressed_because = suppression_reason()

    try:
        instance_id, properties = build_heartbeat_properties()
        payload = properties.model_dump(mode="json", exclude_none=True)
    except Exception as exc:
        logger.warning(f"Telemetry preview could not build a payload: {exc}")
        raise HTTPException(status_code=500, detail="Could not build telemetry payload.")

    return {
        "enabled": suppressed_because is None,
        "suppressed_because": suppressed_because,
        "endpoint": settings.telemetry.endpoint,
        "debug_mode": settings.telemetry.debug,
        "interval_hours": settings.telemetry.interval_hours,
        "instance_id": instance_id,
        "install_event_already_sent": has_sent(EVENT_INSTALL, daily=False),
        "heartbeat_already_sent_today": has_sent(EVENT_HEARTBEAT, daily=True),
        "payload": payload,
        "how_to_disable": "Set DEPICTIO_TELEMETRY_ENABLED=false or DO_NOT_TRACK=1.",
    }


@utils_endpoint_router.get("/capabilities")
async def capabilities(current_user=Depends(get_current_user)):
    """
    What this server supports, so a client can adapt instead of guessing.

    Feature strings are emitted only when the corresponding capability is
    actually usable, so this reflects runtime configuration rather than build
    version. Clients treat a 404 as "empty feature set" — which is exactly what
    a server predating this endpoint returns — and read ``limits`` to size their
    requests rather than discovering a ceiling by being rejected.

    Authenticated rather than public: the limits and feature set are
    operational detail, and /status already covers liveness.
    """
    from depictio.api.v1.endpoints.files_endpoints.routes import (
        MAX_FILES_PER_BATCH,
        MAX_IDS_PER_DELETE_BATCH,
    )

    features = [
        "files.delete_batch",
        "runs.delete_batch",
        "deltatables.history",
        "deltatables.provenance",
        "deltatables.preview_time_travel",
    ]
    # Runtime state, not build state: advertised only when the flag is actually
    # on, so a client can trust the list instead of inferring capability from a
    # version number.
    if settings.jobs.enabled:
        features.append("jobs")
        if settings.ingestion.async_deltatable_upsert:
            features.append("deltatables.async_upsert")
        # Needs somewhere to record the job, so it is only usable with jobs on.
        if settings.ingestion.browser_trigger:
            features.append("ingestion.browser_trigger")

    return {
        "api_version": get_version(),
        "features": features,
        # The constants the request models enforce, never a setting: a limit
        # reported here that the endpoint does not apply sizes clients wrong.
        "limits": {
            "max_files_per_batch": MAX_FILES_PER_BATCH,
            "max_ids_per_delete_batch": MAX_IDS_PER_DELETE_BATCH,
        },
    }


@utils_endpoint_router.get("/health/initialization")
async def check_initialization_health():
    """Check if initialization completed successfully including data registration."""
    from bson import ObjectId

    from depictio.api.v1.db import deltatables_collection, initialization_collection

    # Check basic initialization
    init_doc = initialization_collection.find_one({"initialization_complete": True})
    if not init_doc:
        return {"status": "unhealthy", "reason": "Initialization not complete"}

    # Check metadata exists
    metadata_doc = initialization_collection.find_one({"_id": "reference_datasets_metadata"})
    if not metadata_doc:
        return {"status": "unhealthy", "reason": "Reference datasets metadata not found"}

    # Check data collections are registered
    expected_dcs = []
    for project in metadata_doc.get("projects", []):
        for dc in project.get("data_collections", []):
            expected_dcs.append({"id": dc["id"], "tag": dc["tag"], "project": project["name"]})

    registered_dcs = []
    pending_dcs = []

    for dc_info in expected_dcs:
        dc_id = dc_info["id"]
        if deltatables_collection.find_one({"data_collection_id": ObjectId(dc_id)}):
            registered_dcs.append(dc_info)
        else:
            pending_dcs.append(dc_info)

    status_value = "healthy" if len(pending_dcs) == 0 else "degraded"

    return {
        "status": status_value,
        "initialization": {"complete": True, "metadata_found": True},
        "data_collections": {
            "expected": len(expected_dcs),
            "registered": len(registered_dcs),
            "pending": pending_dcs,
        },
    }


@utils_endpoint_router.post("/cleanup-orphaned-s3-files")
async def cleanup_orphaned_s3_files_endpoint(
    dry_run: bool = True,
    force: bool = False,
    current_user: UserBeanie = Depends(get_current_user),
):
    """
    Clean up S3 files from data collections that no longer exist in MongoDB.

    This endpoint requires admin privileges.

    Args:
        dry_run: If True, only report what would be deleted without actually deleting (default: True)
        force: If True, bypass safety check when all prefixes appear orphaned (default: False)
        current_user: Authenticated user (must be admin)

    Returns:
        Cleanup results with statistics
    """
    # Validate user is an admin
    if not current_user.is_admin:
        logger.warning(f"Unauthorized S3 cleanup attempt by user: {current_user.email}")
        raise HTTPException(status_code=403, detail="Admin privileges required")

    logger.info(
        f"S3 cleanup requested by admin {current_user.email} (dry_run={dry_run}, force={force})"
    )

    results = await cleanup_orphaned_s3_files(dry_run=dry_run, force=force)

    return results


@utils_endpoint_router.post("/process_initial_data_collections")
async def process_initial_data_collections_endpoint(
    background_tasks: BackgroundTasks, current_user=Depends(get_current_user)
):
    """
    Process the initial data collections for the first project.
    This endpoint should be called after the API is fully started.

    The processing is done in the background to avoid blocking the request.
    """
    if not current_user:
        raise HTTPException(status_code=401, detail="Current user not found.")

    # Check if the user is an admin
    if not current_user.is_admin:
        raise HTTPException(status_code=401, detail="User is not an admin.")

    # Add the task to the background tasks
    background_tasks.add_task(process_initial_data_collections)

    return {
        "message": "Processing initial data collections in the background. Check the logs for progress."
    }


async def check_service_readiness(
    url: str, max_retries: int | None = None, delay: int | None = None, timeout: int | None = None
) -> bool:
    """
    Check if a service is ready to serve requests with retry logic.
    Similar to the init container pattern used in deployments.
    Uses environment-specific performance settings.
    """
    import httpx

    # Use environment-specific settings or fallback to defaults
    max_retries = max_retries or settings.performance.service_readiness_retries
    delay = delay or settings.performance.service_readiness_delay
    timeout_val = timeout or settings.performance.service_readiness_timeout

    timeout_obj = httpx.Timeout(float(timeout_val))  # type: ignore[invalid-assignment]

    logger.info(
        f"🔍 Service readiness check starting for {url} (retries: {max_retries}, delay: {delay}s, timeout: {timeout_val}s)"
    )

    for attempt in range(max_retries):
        try:
            async with httpx.AsyncClient(timeout=timeout_obj) as client:
                response = await client.get(url)
                logger.info(
                    f"🔍 Service readiness check attempt {attempt + 1}: {url} -> {response.status_code}"
                )
                if response.status_code < 500:  # Accept any non-server error status
                    logger.info(f"✅ Service is ready: {url}")
                    return True
        except Exception as e:
            logger.warning(f"⚠️ Service readiness check attempt {attempt + 1} failed: {e}")

        if attempt < max_retries - 1:
            logger.info(f"⏳ Waiting {delay}s before retry...")
            await asyncio.sleep(delay)

    logger.error(f"❌ Service readiness check failed after {max_retries} attempts: {url}")
    return False


def _strip_query_string(url: str) -> str:
    """Drop the query string from a URL: it can carry credentials."""
    return url.split("?", 1)[0]


async def capture_network_activity(page, duration_ms: int = 5000):
    """
    Capture network activity for debugging slow page loads.

    URLs are stored without their query string — request parameters can
    carry tokens, and these entries end up in the logs below.
    """
    network_logs = []

    def log_request(request):
        network_logs.append(
            {
                "type": "request",
                "url": _strip_query_string(request.url),
                "method": request.method,
                "timestamp": datetime.now().isoformat(),
            }
        )

    def log_response(response):
        network_logs.append(
            {
                "type": "response",
                "url": _strip_query_string(response.url),
                "status": response.status,
                "timestamp": datetime.now().isoformat(),
            }
        )

    page.on("request", log_request)
    page.on("response", log_response)

    # Wait and capture network activity
    await asyncio.sleep(duration_ms / 1000)

    # Log summary
    requests = [log for log in network_logs if log["type"] == "request"]
    responses = [log for log in network_logs if log["type"] == "response"]

    logger.info(
        f"📊 Network activity captured: {len(requests)} requests, {len(responses)} responses"
    )
    for req in requests[:5]:  # Log first 5 requests
        logger.info(f"🌐 Request: {req['method']} {req['url']}")

    return network_logs


async def wait_for_network_idle(page, timeout: int = 30000) -> bool:
    """
    Wait for network to be idle (no ongoing requests) to ensure content is fully loaded.
    Based on the ERR_CONNECTION_TIMED_OUT error in logs.
    """
    try:
        logger.info("⏳ Waiting for network to be idle...")
        await page.wait_for_load_state("networkidle", timeout=timeout)
        logger.info("✅ Network is idle - all requests completed")
        return True
    except Exception as e:
        logger.warning(f"⚠️ Network idle wait failed: {e}")
        return False


async def check_dashboard_health(page, url: str) -> tuple[bool, str]:
    """
    Check if dashboard is actually healthy and rendering properly.
    Based on log analysis showing dashboard content not loading.
    """
    try:
        # Check page title
        page_title = await page.title()
        current_url = page.url

        logger.info(f"🔍 Dashboard health check - Title: '{page_title}', URL: {current_url}")

        # Check for error indicators
        error_indicators = [
            ("title", "error", page_title.lower()),
            ("title", "404", page_title.lower()),
            ("title", "not found", page_title.lower()),
            # ("url", "auth", current_url.lower()),
            # ("url", "login", current_url.lower()),
            # ("url", "error", current_url.lower()),
        ]

        for check_type, error_text, content in error_indicators:
            if error_text in content:
                logger.error(
                    f"❌ Dashboard health check failed: {error_text} found in {check_type}"
                )
                return False, f"error_detected_{error_text}_in_{check_type}"

        # Check for loading spinners that might be stuck
        stuck_loading_selectors = [
            ".loading-spinner:not([style*='display: none'])",
            ".dash-loading:not([style*='display: none'])",
            "[data-dash-loading='true']",
        ]

        for selector in stuck_loading_selectors:
            try:
                element = await page.query_selector(selector)
                if element and await element.is_visible():
                    logger.warning(f"⚠️ Found stuck loading indicator: {selector}")
                    return (
                        False,
                        f"stuck_loading_{selector.replace('[', '').replace(']', '').replace(':', '_')}",
                    )
            except Exception:
                continue

        # Check for JavaScript errors in console
        console_errors = []

        def log_js_error(msg):
            if msg.type in ["error", "warning"]:
                console_errors.append(f"{msg.type}: {msg.text}")

        page.on("console", log_js_error)
        await asyncio.sleep(2)  # Give time for console errors to appear
        page.remove_listener("console", log_js_error)

        if console_errors:
            logger.warning(
                f"⚠️ JavaScript errors detected: {console_errors[:3]}"
            )  # Log first 3 errors

        logger.info("✅ Dashboard health check passed")
        return True, "healthy"

    except Exception as e:
        logger.error(f"❌ Dashboard health check error: {e}")
        return False, f"health_check_failed_{str(e)[:50]}"


async def navigate_for_screenshot(page, url: str) -> tuple[bool, str]:
    """
    Navigate specifically optimized for screenshot generation.
    Uses environment-specific performance settings for production optimization.

    Strategy: Skip complex wait strategies and use a content-based approach:
    1. Navigate with minimal wait
    2. Wait for specific DOM elements that indicate page is ready for screenshot
    3. Much faster than waiting for full resource loading
    """
    logger.info(f"📸 Using screenshot-optimized navigation for: {url}")

    # Use environment-specific timeouts
    nav_timeout = settings.performance.screenshot_navigation_timeout
    content_timeout = settings.performance.screenshot_content_wait
    stabilization_wait = (
        settings.performance.screenshot_stabilization_wait / 1000
    )  # Convert ms to seconds

    logger.info(
        f"🎯 Performance settings - Nav: {nav_timeout}ms, Content: {content_timeout}ms, Stabilization: {stabilization_wait}s"
    )

    try:
        # Phase 1: Quick navigation without waiting for full load
        logger.info("⚡ Phase 1: Quick navigation with 'commit' wait strategy...")
        start_time = datetime.now()

        await page.goto(
            url, timeout=nav_timeout, wait_until="commit"
        )  # Just wait for navigation to commit
        navigation_time = (datetime.now() - start_time).total_seconds()
        logger.info(f"⏱️ Navigation committed in {navigation_time:.2f} seconds")

        # Phase 2: Wait for essential content to appear (much faster than full page load)
        logger.info("⏳ Phase 2: Waiting for essential dashboard content...")

        # Wait for basic page structure with environment-specific timeout
        await page.wait_for_selector("body", timeout=content_timeout)
        logger.info("✅ Page body loaded")

        # For dashboard pages, wait for main content with better error handling
        if "/dashboard/" in url:
            selectors_to_try = [
                ("div#page-content", "Main dashboard content"),
                ("div[data-dash-app]", "Dash app container"),
                ("div#app", "App container"),
                (".dash-renderer", "Dash renderer"),
                ("main", "Main content"),
                ("[data-testid='dashboard']", "Dashboard test ID"),
            ]

            dashboard_ready = False
            for selector, description in selectors_to_try:
                try:
                    # Wait for selector to be present and visible
                    await page.wait_for_selector(selector, state="visible", timeout=content_timeout)
                    logger.info(f"✅ Found dashboard content: {description} ({selector})")
                    dashboard_ready = True
                    break
                except Exception as e:
                    logger.info(f"⏳ {description} ({selector}) not found: {str(e)[:100]}")
                    continue

            if not dashboard_ready:
                logger.warning("⚠️ No dashboard content found, checking for loading states...")

                # Check if we're stuck in loading state
                loading_selectors = [
                    ".loading-spinner",
                    ".dash-loading",
                    "[data-dash-loading]",
                    ".spinner",
                ]

                for loading_selector in loading_selectors:
                    try:
                        loading_element = await page.query_selector(loading_selector)
                        if loading_element:
                            logger.warning(
                                f"⏳ Found loading indicator: {loading_selector}, waiting longer..."
                            )
                            await asyncio.sleep(
                                stabilization_wait * 2
                            )  # Wait longer for loading to complete
                            break
                    except Exception:
                        continue
                else:
                    # Check page source for debugging
                    page_title = await page.title()
                    current_url = page.url
                    logger.warning(
                        f"⚠️ Dashboard not loading properly. Title: '{page_title}', URL: {current_url}"
                    )

                    # Check if we're redirected to auth or error page
                    if "auth" in current_url.lower() or "login" in current_url.lower():
                        logger.error("❌ Redirected to auth page - authentication failed")
                        return False, "auth_redirect_detected"

                    # Fallback wait with longer duration for slow loading
                    logger.info("⏳ Using extended fallback wait for slow dashboard loading...")
                    await asyncio.sleep(stabilization_wait * 3)
        else:
            # For root pages, shorter wait
            await asyncio.sleep(
                stabilization_wait / 2
            )  # Half the stabilization wait for root pages

        # Phase 3: Wait for network to be idle (addresses ERR_CONNECTION_TIMED_OUT)
        logger.info("⏳ Phase 3: Waiting for network requests to complete...")
        network_idle = await wait_for_network_idle(page, content_timeout)

        if not network_idle:
            logger.warning("⚠️ Network not idle, but continuing with screenshot...")

        # Phase 4: Health check for dashboard (addresses content loading issues from logs)
        logger.info("⏳ Phase 4: Performing dashboard health check...")
        dashboard_healthy, health_status = await check_dashboard_health(page, url)

        if not dashboard_healthy:
            logger.error(f"❌ Dashboard health check failed: {health_status}")
            return False, f"health_check_failed_{health_status}"

        # Phase 5: Brief final wait for dynamic content (environment-specific)
        logger.info("⏳ Phase 5: Final wait for dynamic content...")
        await asyncio.sleep(stabilization_wait)

        total_time = (datetime.now() - start_time).total_seconds()
        success_method = f"screenshot_optimized_total_{total_time:.1f}s"
        logger.info(f"✅ Screenshot-optimized navigation completed in {total_time:.2f}s")

        return True, success_method

    except Exception as e:
        logger.error(f"❌ Screenshot-optimized navigation failed: {e}")
        return False, f"screenshot_navigation_failed_{str(e)[:50]}"


async def navigate_with_hybrid_strategy(page, url: str, max_retries: int = 2) -> tuple[bool, str]:
    """
    Navigate to URL with hybrid approach: optimized strategies first, proven fallbacks second.
    Returns (success, method_used)
    Uses environment-specific performance settings for production optimization.

    Strategy:
    1. Try optimized page-specific strategies (fast)
    2. If all fail, fall back to proven working methods (slower but reliable)
    3. Capture network activity to debug slow loads
    """
    # Use environment-specific timeouts
    nav_timeout = settings.performance.browser_navigation_timeout
    page_load_timeout = settings.performance.browser_page_load_timeout

    # Phase 1: Optimized strategies based on URL pattern (environment-aware)
    if "/dashboard/" in url:
        optimized_strategies = [
            ("domcontentloaded", nav_timeout),  # Fast for dashboard pages
            ("load", nav_timeout + 15000),  # Quick fallback with buffer
        ]
        page_type = "dashboard"
    else:
        optimized_strategies = [
            ("load", nav_timeout),  # Primary for root pages
            ("domcontentloaded", nav_timeout - 15000),  # Quick fallback
        ]
        page_type = "root"

    # Phase 2: Proven fallback strategies (environment-aware for production)
    proven_strategies = [
        ("load", page_load_timeout),  # Use environment-specific page load timeout
        ("domcontentloaded", page_load_timeout - 30000),  # Shorter fallback
    ]

    logger.info(f"🎯 Using hybrid navigation for {page_type} page: {url}")

    # Phase 1: Try optimized strategies
    logger.info("⚡ Phase 1: Trying optimized strategies...")
    for retry in range(max_retries):
        for i, (wait_until, timeout) in enumerate(optimized_strategies):
            try:
                logger.info(
                    f"🌐 Optimized attempt {retry + 1}, strategy {i + 1}: {wait_until} (timeout: {timeout}ms)"
                )

                # Capture timing information
                start_time = datetime.now()
                await page.goto(url, timeout=timeout, wait_until=wait_until)
                navigation_time = (datetime.now() - start_time).total_seconds()

                logger.info(
                    f"⏱️ Navigation took {navigation_time:.2f} seconds to reach {wait_until} state"
                )
                success_method = f"{page_type}_optimized_retry_{retry + 1}_strategy_{wait_until}_timeout_{timeout}ms"
                logger.info(f"✅ Successfully navigated with optimized strategy: {success_method}")

                # Capture post-navigation network activity to debug slow loads
                logger.info("🔍 Capturing post-navigation network activity...")
                await capture_network_activity(page, duration_ms=10000)

                return True, success_method
            except Exception as e:
                logger.warning(f"⚠️ Optimized navigation failed with {wait_until}: {e}")
                if "timeout" in str(e).lower():
                    logger.info("⏳ Timeout detected, trying next optimized strategy...")
                    continue
                else:
                    logger.warning(f"❌ Non-timeout error in optimized strategy: {e}")
                    break

        if retry < max_retries - 1:
            logger.info(f"🔄 Retrying optimized strategies {retry + 2}/{max_retries}...")
            await asyncio.sleep(2)

    # Phase 2: Fall back to proven strategies
    logger.warning("🛡️ Phase 2: Optimized strategies failed, trying proven fallback strategies...")
    for i, (wait_until, timeout) in enumerate(proven_strategies):
        try:
            logger.info(f"🌐 Proven fallback strategy {i + 1}: {wait_until} (timeout: {timeout}ms)")
            await page.goto(url, timeout=timeout, wait_until=wait_until)
            success_method = (
                f"{page_type}_proven_fallback_strategy_{wait_until}_timeout_{timeout}ms"
            )
            logger.info(f"✅ Successfully navigated with proven fallback: {success_method}")

            # Capture post-navigation network activity to debug slow loads
            logger.info("🔍 Capturing post-navigation network activity...")
            await capture_network_activity(page, duration_ms=10000)
            return True, success_method
        except Exception as e:
            logger.warning(f"⚠️ Proven strategy failed with {wait_until}: {e}")
            continue

    logger.error(f"❌ All navigation strategies (optimized + proven) failed for {url}")
    return False, "all_strategies_failed"


@utils_endpoint_router.get("/screenshot-react-dual/{dashboard_id}")
async def screenshot_react_dual(
    dashboard_id: str,
    open_settings: bool = False,
    filename_prefix: str = "",
    authorization: str | None = Header(None),
):
    """Generate light + dark screenshots of the React beta viewer.

    Sibling of `/screenshot-dash-dual` but drives the SPA bundle at
    `{settings.fastapi.url}/dashboard/{dashboard_id}` (the React/Vite
    build that FastAPI itself serves) instead of the Dash app on port 5080.

    Single-user mode skips auth; otherwise the caller must be a dashboard owner.

    Query params:
        open_settings: click the first `aria-label="Viz settings"` ActionIcon
            before capturing so the popover shows in the shot (best-effort —
            silently disabled when no settings cog is present). When the
            popover opens, we switch to a viewport capture because Mantine
            portals dropdowns outside AppShell.Main.
        filename_prefix: PNG filename prefix (default `""` → writes the
            canonical `{id}_{theme}.png` filenames that dashboard cards
            already consume). Pass a non-empty prefix (e.g. `docs`) to keep
            parallel batches in the same folder from clobbering each other:
            `{prefix}_{id}_{theme}.png`.

    Returns:
        ScreenshotResult dict with `light_screenshot` / `dark_screenshot`
        paths (host-visible via the bind-mounted screenshots dir).
    """
    if not settings.performance.screenshots_enabled:
        raise HTTPException(status_code=503, detail="Screenshots are disabled on this instance")

    import asyncio

    from depictio.api.celery_app import generate_dashboard_screenshot_dual
    from depictio.api.v1.services.screenshot_service import check_dashboard_owner_permission

    user_id: str | None = None
    if not settings.auth.is_single_user_mode:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(
                status_code=401, detail="Authentication required for screenshot generation"
            )
        token = authorization.replace("Bearer ", "")
        try:
            current_user = await get_current_user(token)
        except HTTPException:
            raise HTTPException(status_code=401, detail="Invalid authentication token")
        is_owner = await check_dashboard_owner_permission(
            dashboard_id=dashboard_id, user_id=str(current_user.id)
        )
        if not is_owner:
            raise HTTPException(
                status_code=403, detail="Only dashboard owners can generate screenshots"
            )
        user_id = str(current_user.id)

    # The API container has no chromium — Playwright lives only in the Celery
    # worker image. Enqueue the screenshot task and await its result on a
    # threadpool so the event loop isn't blocked.
    # Keyword arguments, not positional: the task signature carries a `force`
    # flag between `user_id` and `open_settings`, so the positional form was
    # passing `open_settings` as `force` and `filename_prefix` as
    # `open_settings` — both query parameters of this endpoint went nowhere
    # near the argument they name.
    task = generate_dashboard_screenshot_dual.delay(
        dashboard_id,
        user_id=user_id or "",
        open_settings=open_settings,
        filename_prefix=filename_prefix,
    )
    try:
        result = await asyncio.to_thread(task.get, timeout=180)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Screenshot task failed: {exc}")

    if result["status"] in ("success", "skipped"):
        return result
    raise HTTPException(
        status_code=500,
        detail=result.get("error") or result.get("message") or "Screenshot failed",
    )


@utils_endpoint_router.get("/infrastructure-diagnostics")
async def infrastructure_diagnostics(current_user=Depends(get_current_user)):
    """
    Run comprehensive infrastructure diagnostics to identify performance bottlenecks.

    This endpoint helps identify the root cause of screenshot performance issues by testing:
    - DNS resolution performance
    - Network latency between services
    - Browser performance in container environment
    - System resource constraints
    - Storage I/O performance

    Use this to compare performance between working (laptop/minikube) and problematic
    (production K8s) environments.
    """
    if not current_user:
        logger.error("Current user not found.")
        raise HTTPException(status_code=401, detail="Current user not found.")

    # Only allow admin users to run diagnostics
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required for diagnostics.")

    try:
        logger.info("🔍 Starting infrastructure diagnostics requested by admin...")
        diagnostics = await run_comprehensive_diagnostics()

        # Log summary for immediate visibility
        summary = diagnostics.get("summary", {})
        if summary.get("issues_found"):
            logger.warning(f"⚠️ Infrastructure issues detected: {summary['issues_found']}")
        else:
            logger.info("✅ No infrastructure issues detected")

        return {
            "success": True,
            "message": "Infrastructure diagnostics completed",
            "diagnostics": diagnostics,
            "timestamp": datetime.now().isoformat(),
        }

    except Exception as e:
        logger.error(f"❌ Infrastructure diagnostics failed: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Diagnostics failed: {str(e)}")


# ── Release check (admin) ─────────────────────────────────────────────────────
# Whether to look for newer Depictio releases, and what the last look found.
# DEPICTIO_VERSION_CHECK_ENABLED, when set, wins and locks the toggle (409).
# See services/version_check.py.


class VersionCheckToggle(BaseModel):
    enabled: bool


_VERSION_CHECK_LOCKED = "Version check is set by DEPICTIO_VERSION_CHECK_ENABLED."


@utils_endpoint_router.get("/version-check")
async def get_version_check(current_user=Depends(get_current_user)):
    """Release-check state for the admin panel."""
    _require_admin(current_user)
    from depictio.api.v1.services.version_check import admin_view

    return admin_view()


@utils_endpoint_router.put("/version-check")
async def put_version_check(body: VersionCheckToggle, current_user=Depends(get_current_user)):
    """Switch the release check on or off at runtime. 409 when the env sets it."""
    _require_admin(current_user)
    from depictio.api.v1.services.version_check import admin_view, locked_by_env, set_override

    if locked_by_env():
        raise HTTPException(status_code=409, detail=_VERSION_CHECK_LOCKED)
    set_override(body.enabled)
    logger.info(
        f"Version check {'enabled' if body.enabled else 'disabled'} "
        f"by {getattr(current_user, 'email', '?')}"
    )
    return admin_view()


@utils_endpoint_router.delete("/version-check")
async def delete_version_check(current_user=Depends(get_current_user)):
    """Drop the admin's choice so the default (on) applies again. 409 when env-locked."""
    _require_admin(current_user)
    from depictio.api.v1.services.version_check import admin_view, locked_by_env, set_override

    if locked_by_env():
        raise HTTPException(status_code=409, detail=_VERSION_CHECK_LOCKED)
    set_override(None)
    return admin_view()


@utils_endpoint_router.post("/version-check/run")
async def run_version_check_now(current_user=Depends(get_current_user)):
    """Check GitHub now ("Check now"), ignoring the interval. 409 when disabled."""
    _require_admin(current_user)
    from depictio.api.v1.services.version_check import is_enabled, run_version_check

    if not is_enabled():
        raise HTTPException(status_code=409, detail="Version check is disabled.")
    return await run_version_check(force=True)
