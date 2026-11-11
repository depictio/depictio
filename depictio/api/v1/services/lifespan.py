"""
FastAPI application lifespan management.

Coordinates startup and shutdown tasks including initialization,
background processing, and cleanup.
"""

import asyncio
import os
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime, timezone

import pymongo
from beanie import init_beanie
from fastapi import FastAPI
from pymongo import AsyncMongoClient

from depictio.api.v1.configs.config import MONGODB_URL, settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.db_init import wipe_database
from depictio.api.v1.endpoints.auth_endpoints.oidc import check_legacy_sso_env
from depictio.api.v1.initialization import run_initialization
from depictio.api.v1.services.background_tasks import delayed_process_data_collections
from depictio.api.v1.services.branding import migrate_legacy_logo_files
from depictio.api.v1.services.events import event_service
from depictio.api.v1.services.initialization import (
    check_and_set_initialization,
    cleanup_failed_initialization,
    mark_initialization_complete,
    wait_for_initialization_complete,
)
from depictio.api.v1.services.yaml_sync import (
    initialize_yaml_directory,
    start_yaml_sync_services,
    stop_yaml_sync_services,
)
from depictio.api.v1.tasks.backup_tasks import start_backup_tasks
from depictio.api.v1.tasks.cleanup_tasks import start_cleanup_tasks
from depictio.api.v1.utils import clean_screenshots
from depictio.models.models.analytics import UserActivity, UserSession
from depictio.models.models.dashboard_annotations import DashboardAnnotationsBeanie
from depictio.models.models.dashboard_filter_state import DashboardFilterStateBeanie
from depictio.models.models.oauth_state import OAuthStateBeanie
from depictio.models.models.projects import ProjectBeanie
from depictio.models.models.users import (
    GroupBeanie,
    MagicLinkTicketBeanie,
    TokenBeanie,
    UserBeanie,
)

WORKER_ID = os.getpid()


async def init_pymongo_beanie() -> AsyncMongoClient:
    """Initialize the async MongoDB client (pymongo) and Beanie ODM.

    Returns the client so the caller closes it on shutdown: an unclosed
    AsyncMongoClient leaves its monitor tasks on the event loop.

    Connection pool sizing:
    - maxPoolSize: 25 per worker (4 workers = ~100 total connections)
    - minPoolSize: 5 per worker (maintains 20 baseline connections)
    - Prevents connection exhaustion under load in K8s environment
    """
    client: AsyncMongoClient = AsyncMongoClient(
        MONGODB_URL,
        maxPoolSize=25,  # Limit per worker to prevent exhaustion
        minPoolSize=5,  # Maintain baseline connections
        maxIdleTimeMS=45000,  # Close idle connections after 45s
        waitQueueTimeoutMS=5000,  # Fail fast if pool exhausted
    )
    await init_beanie(
        database=client[settings.mongodb.db_name],
        document_models=[
            TokenBeanie,
            GroupBeanie,
            UserBeanie,
            MagicLinkTicketBeanie,
            OAuthStateBeanie,
            ProjectBeanie,
            UserSession,
            UserActivity,
            DashboardFilterStateBeanie,
            DashboardAnnotationsBeanie,
        ],
    )
    return client


async def handle_initialization() -> tuple[bool, AsyncMongoClient]:
    """
    Handle application initialization with worker coordination.

    The init lock is taken before Beanie starts, because Beanie creates its
    indexes as it initialises and the lock winner empties the database under a
    wipe. An index created before that is lost with it, and a worker still
    creating one fails with DatabaseDropPending (seen on EMBL dev, where that
    worker then hung instead of exiting). So the winner wipes before its own
    Beanie start, and every other worker waits for the whole initialization
    before it starts Beanie.

    Returns:
        Whether this worker performed initialization, and the client to close on
        shutdown
    """
    # Check if this worker should perform initialization
    should_initialize = await check_and_set_initialization()

    if not should_initialize:
        await wait_for_initialization_complete()
        return False, await init_pymongo_beanie()

    logger.info(f"Worker {WORKER_ID}: Running initialization...")
    try:
        if settings.mongodb.wipe:
            await wipe_database()

        mongo_client = await init_pymongo_beanie()
        await run_initialization()
        await mark_initialization_complete()
        await clean_screenshots()
        logger.info(f"Worker {WORKER_ID}: Initialization completed successfully")
    except Exception as e:
        logger.error(f"Worker {WORKER_ID}: Initialization failed: {e}")
        await cleanup_failed_initialization()
        raise

    return True, mongo_client


def start_background_services(should_initialize: bool):
    """
    Start background services and tasks.

    Args:
        should_initialize: Whether this worker performed initialization

    Returns:
        Background task that can be cancelled during shutdown (or None)
    """
    background_task = None

    # Only start background data processing on the initializing worker
    if should_initialize:
        logger.info(f"Worker {WORKER_ID}: Starting background data collection processing")
        background_task = delayed_process_data_collections()

    # Start cleanup tasks on every worker
    logger.info(f"Worker {WORKER_ID}: Starting cleanup tasks")
    start_cleanup_tasks()

    # Scheduled backups. Started on every worker even when the schedule is off,
    # so enabling it from the admin UI takes effect without a restart; the due
    # time is claimed in MongoDB, so only one worker takes each backup.
    start_backup_tasks()

    return background_task


def _cleanup_yaml_watcher_lock() -> bool:
    """
    Clean up the YAML watcher lock from MongoDB.

    Returns:
        True if a lock was removed, False otherwise
    """
    from depictio.api.v1.db import initialization_collection

    try:
        result = initialization_collection.delete_one({"_id": "yaml_watcher_lock"})
        return result.deleted_count > 0
    except Exception as e:
        logger.warning(f"Worker {WORKER_ID}: Failed to clean up YAML watcher lock: {e}")
        return False


def start_yaml_services(should_initialize: bool) -> None:
    """
    Initialize and start YAML dashboard services if enabled.

    Args:
        should_initialize: Whether this worker performed initialization
    """
    if not settings.dashboard_yaml.enabled:
        return

    # All workers can initialize the directory
    initialize_yaml_directory()

    from depictio.api.v1.db import initialization_collection

    # Clean up stale locks from previous runs (important for reload mode)
    if _cleanup_yaml_watcher_lock():
        logger.info(f"Worker {WORKER_ID}: Cleaned up stale YAML watcher lock from previous run")

    # Only ONE worker runs sync and starts the watcher via atomic lock acquisition
    try:
        initialization_collection.insert_one(
            {
                "_id": "yaml_watcher_lock",
                "worker_id": WORKER_ID,
                "started_at": datetime.now(timezone.utc),
            }
        )
        logger.info(f"Worker {WORKER_ID}: Acquired YAML watcher start lock")
        start_yaml_sync_services()
    except pymongo.errors.DuplicateKeyError:  # type: ignore[unresolved-attribute]
        logger.info(f"Worker {WORKER_ID}: Another worker is starting YAML watcher")
    except Exception as e:
        logger.error(f"Worker {WORKER_ID}: Failed to start YAML sync services: {e}", exc_info=True)


async def start_event_services(should_initialize: bool) -> None:
    """
    Start real-time event services if enabled.

    Only starts on the initializing worker to avoid duplicate MongoDB watchers.

    Args:
        should_initialize: Whether this worker performed initialization
    """
    if not settings.events.enabled:
        return

    # Only start on the initializing worker (similar to YAML watcher pattern)
    if should_initialize:
        logger.info(f"Worker {WORKER_ID}: Starting real-time event service")
        await event_service.start()


async def stop_event_services() -> None:
    """Stop real-time event services."""
    if settings.events.enabled:
        logger.info(f"Worker {WORKER_ID}: Stopping real-time event service")
        await event_service.stop()


def start_core_indexes(should_initialize: bool) -> None:
    """Create indexes on the always-in-use collections. Never fails boot.

    Kept out of ``start_monitoring_storage`` on purpose: that one returns early
    when monitoring is disabled, and these indexes are not tied to any feature
    flag — their absence just means collection scans.
    """
    if not should_initialize:
        return
    try:
        from depictio.api.v1.core_indexes import ensure_core_indexes

        ensure_core_indexes()
        logger.info(f"Worker {WORKER_ID}: Core indexes ready")
    except Exception as exc:
        logger.warning(f"Worker {WORKER_ID}: Core index setup failed: {exc}")


def start_migration_recovery(should_initialize: bool) -> None:
    """Fail pushes and imports a restart cut short (#1303). Never fails boot.

    Their background job lived in the process that died, so their status would
    otherwise say "in progress" forever (and an in-flight push would block the
    next push of its project).
    """
    if not should_initialize:
        return
    try:
        from depictio.api.v1.services.migration_import import recover_interrupted_requests
        from depictio.api.v1.services.migration_push import recover_interrupted_pushes

        recover_interrupted_pushes()
        recover_interrupted_requests()
    except Exception as exc:
        logger.warning(f"Worker {WORKER_ID}: migration recovery failed: {exc}")


def start_dashboard_version_storage(should_initialize: bool) -> None:
    """Create the dashboard version-ledger indexes. Never fails boot."""
    if not (settings.dashboard_versions.enabled and should_initialize):
        return
    try:
        from depictio.api.v1.endpoints.dashboards_endpoints.version_store import (
            ensure_dashboard_version_storage,
        )

        ensure_dashboard_version_storage()
        logger.info(f"Worker {WORKER_ID}: Dashboard version storage ready")
    except Exception as exc:
        logger.warning(f"Worker {WORKER_ID}: Dashboard version storage setup failed: {exc}")


def start_monitoring_storage(should_initialize: bool) -> None:
    """Set up the monitoring ledger and the job store.

    Index + capped-collection creation runs only on the initializing worker (no
    need for N workers to race), but the app-log handler attaches in every API
    worker so each process's logs are captured. Never fails boot.

    Monitoring and jobs share this hook but not their enable flags — a
    deployment can reasonably want job offloading without the admin ledger, or
    the reverse — so each is guarded separately.
    """
    if settings.monitoring.enabled:
        try:
            from depictio.api.v1.monitoring.log_handler import install_app_log_handler
            from depictio.api.v1.monitoring.store import ensure_monitoring_storage

            if should_initialize:
                ensure_monitoring_storage()
            install_app_log_handler(source="api")
            logger.info(f"Worker {WORKER_ID}: Monitoring storage ready")
        except Exception as exc:
            logger.warning(f"Worker {WORKER_ID}: Monitoring storage setup failed: {exc}")

    if settings.jobs.enabled:
        try:
            from depictio.api.v1.jobs.store import ensure_jobs_storage

            if should_initialize:
                ensure_jobs_storage()
            logger.info(f"Worker {WORKER_ID}: Jobs storage ready")
        except Exception as exc:
            logger.warning(f"Worker {WORKER_ID}: Jobs storage setup failed: {exc}")


def start_comment_indexes(should_initialize: bool) -> None:
    """Create the comment-thread indexes on the initializing worker. Never fails boot."""
    if not should_initialize:
        return
    try:
        from depictio.api.v1.endpoints.comments_endpoints.indexes import ensure_comment_indexes

        ensure_comment_indexes()
    except Exception as exc:
        logger.warning(f"Worker {WORKER_ID}: Comment index setup failed: {exc}")


def start_agent_audit_indexes(should_initialize: bool) -> None:
    """Create the agent tool-call audit indexes (90-day TTL). Never fails boot."""
    if not should_initialize:
        return
    try:
        from depictio.api.v1.agents.audit import ensure_agent_audit_indexes
        from depictio.api.v1.agents.quotas import ensure_quota_indexes

        ensure_agent_audit_indexes()
        ensure_quota_indexes()
    except Exception as exc:
        logger.warning(f"Worker {WORKER_ID}: Agent audit index setup failed: {exc}")


def sweep_orphan_agent_runs(should_initialize: bool) -> None:
    """Mark agent-team runs a previous process left ``running`` as failed. Never fails boot."""
    if not should_initialize:
        return
    try:
        from depictio.api.v1.agents.runs import sweep_orphans

        swept = sweep_orphans()
        if swept:
            logger.warning(f"Worker {WORKER_ID}: marked {swept} interrupted agent run(s) failed")
    except Exception as exc:
        logger.warning(f"Worker {WORKER_ID}: Agent run sweep failed: {exc}")


async def start_mcp_server(app: FastAPI, stack: AsyncExitStack) -> None:
    """Run the MCP session manager when ``main.py`` mounted the endpoint."""
    mcp_app = getattr(app.state, "mcp", None)
    if mcp_app is None:
        return
    await stack.enter_async_context(mcp_app.session_manager.run())
    logger.info(f"Worker {WORKER_ID}: MCP session manager started")


def start_installation_telemetry() -> None:
    """Start the anonymous installation-telemetry heartbeat. Never fails boot.

    Note the missing ``should_initialize`` argument, unlike every other service
    here. That flag is true only on a deployment's first-ever boot, so gating the
    heartbeat on it would report an installation once and then never again. The
    task therefore runs in every worker and deduplicates through a MongoDB guard —
    see ``depictio/api/v1/telemetry/guard.py``.
    """
    try:
        from depictio.api.v1.telemetry.tasks import start_telemetry

        start_telemetry()
    except Exception as exc:
        logger.warning(f"Worker {WORKER_ID}: Telemetry startup failed: {exc}")


def start_version_check() -> asyncio.Task | None:
    """Start the release-check loop. Never fails boot.

    Like telemetry it ignores ``should_initialize`` and runs in every worker, with
    a MongoDB claim deciding which one asks GitHub (see
    ``services/version_check.py``). Returns the task so the lifespan can keep a
    reference (the event loop holds tasks weakly) and cancel it on shutdown.

    Not started at all when the operator forced the check off, which is also how
    the test suite keeps real network checks out (see ``tests/conftest.py``). With
    the variable unset the loop starts and re-reads the admin's choice each tick.
    """
    if settings.version_check.enabled is False:
        return None
    try:
        from depictio.api.v1.services.version_check import periodic_version_check

        return asyncio.create_task(periodic_version_check())
    except Exception as exc:
        logger.warning(f"Worker {WORKER_ID}: Version check startup failed: {exc}")
        return None


def start_multiqc_prewarm(should_initialize: bool) -> None:
    """Fire-and-forget MultiQC prewarm for every dashboard at startup.

    Without this, the FIRST user to navigate to each dashboard pays the full
    parse + figure-build cost (~75s for 10 reports × 4 figures). After this
    runs at boot, the Celery worker chews through every MultiQC dashboard
    in the background; by the time real users navigate, caches are warm.

    Only runs on the initializing worker so we don't dispatch N copies of
    every task across multiple FastAPI workers. The prewarm task itself is
    idempotent (cache.get probe per figure, skipped if already warm) — so a
    second dispatch by mistake would be a near-zero cost no-op.

    Tasks dispatched here land in the Redis broker. They are picked up as
    soon as the Celery worker is ready, regardless of API worker readiness.
    """
    if not should_initialize:
        return

    try:
        from depictio.api.celery_app import prewarm_multiqc_dashboard
        from depictio.api.v1.db import dashboards_collection

        cursor = dashboards_collection.find(
            {"stored_metadata.component_type": "multiqc"},
            {"_id": 0, "dashboard_id": 1},
        )
        dispatched = 0
        skipped = 0
        for doc in cursor:
            dashboard_id = doc.get("dashboard_id")
            if dashboard_id is None:
                skipped += 1
                continue
            try:
                prewarm_multiqc_dashboard.delay(str(dashboard_id))
                dispatched += 1
            except Exception as exc:
                logger.warning(
                    f"Worker {WORKER_ID}: prewarm dispatch failed for "
                    f"dashboard {dashboard_id}: {exc}"
                )
                skipped += 1
        if dispatched or skipped:
            logger.info(
                f"Worker {WORKER_ID}: MultiQC startup prewarm — "
                f"dispatched={dispatched} skipped={skipped}"
            )
    except Exception as exc:
        # Never fail boot because of prewarm — caches will simply be cold
        # for the first request, exactly the pre-fix behaviour.
        logger.warning(f"Worker {WORKER_ID}: MultiQC startup prewarm dispatch failed: {exc}")


def stop_background_services(background_task, should_initialize: bool) -> None:
    """
    Stop background services and tasks.

    Args:
        background_task: Background task to cancel (if any)
        should_initialize: Whether this worker performed initialization
    """
    if background_task and not background_task.done():
        logger.info(f"Worker {WORKER_ID}: Cancelling background task")
        background_task.cancel()

    if settings.dashboard_yaml.enabled and should_initialize:
        stop_yaml_sync_services()
        if _cleanup_yaml_watcher_lock():
            logger.info(f"Worker {WORKER_ID}: Cleaned up YAML watcher lock on shutdown")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """
    FastAPI lifespan context manager.

    Handles startup and shutdown tasks including:
    - Database initialization
    - Worker coordination
    - Background task management
    - YAML synchronization services
    - Real-time event services
    """
    # Startup
    # Removed SAML / deprecated Google OAuth variables must not fail silently.
    check_legacy_sso_env()
    should_initialize, mongo_client = await handle_initialization()
    # Deliberately outside the `should_initialize` branch: an already-initialised
    # deployment never re-runs initialization, and it is exactly the deployment
    # whose logos are still on the filesystem. No-op once they have moved.
    migrate_legacy_logo_files()
    background_task = start_background_services(should_initialize)
    start_yaml_services(should_initialize)
    await start_event_services(should_initialize)
    start_core_indexes(should_initialize)
    start_migration_recovery(should_initialize)
    start_dashboard_version_storage(should_initialize)
    start_monitoring_storage(should_initialize)
    start_comment_indexes(should_initialize)
    start_agent_audit_indexes(should_initialize)
    sweep_orphan_agent_runs(should_initialize)
    start_multiqc_prewarm(should_initialize)
    start_installation_telemetry()
    version_check_task = start_version_check()
    mcp_stack = AsyncExitStack()
    await start_mcp_server(_app, mcp_stack)

    yield

    # Shutdown
    if version_check_task:
        version_check_task.cancel()
    await mcp_stack.aclose()
    await stop_event_services()
    stop_background_services(background_task, should_initialize)
    await mongo_client.close()
