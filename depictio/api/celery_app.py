"""
Celery application for background task processing.
Integrated with FastAPI backend for dashboard component generation.
"""

from typing import Any

from celery import Celery
from celery.signals import task_failure, worker_process_init

from depictio.api.v1.configs.config import settings

# Create Celery app with configuration from settings

celery_app = Celery(
    __name__,
    broker=settings.celery.broker_url,
    # Results go to their own Redis DB (default 2), not the broker's (default
    # 1). Sharing one DB meant result keys and broker queues lived in the same
    # keyspace, so a `FLUSHDB` aimed at either one took out both. The two URLs
    # were already configured separately; only this line disagreed.
    #
    # Deploy the API and the workers together: for the duration of a mixed
    # rollout, a task enqueued by one and executed by the other writes its
    # result where the poller is not looking.
    backend=settings.celery.result_backend_url,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    # Celery's own default is 86400. CeleryConfig.result_expires is 3600, and
    # applying that verbatim would be a regression: Celery reports PENDING both
    # for an unknown task id and for an expired result, so any poller that
    # looks away for an hour (`poll_compute_embedding`) would hang forever on a
    # task that actually finished. Take the larger of the two.
    result_expires=max(settings.celery.result_expires, 86400),
    broker_connection_retry_on_startup=True,
    # Must stay "celery". `CeleryConfig.default_queue` says "dashboard_tasks",
    # but it was never applied — so every existing task is on "celery", and
    # run_celery_worker.sh starts without -Q, i.e. consuming "celery". Setting
    # the declared value here would route all new work to a queue nothing
    # consumes: every existing task silently stops running. The ingestion queue
    # is opted into per-task via task_routes instead.
    task_default_queue="celery",
    task_routes={
        "depictio.deltatable.finalize_upsert": {"queue": settings.celery.ingestion_queue},
        "depictio.ingestion.run_project": {"queue": settings.celery.ingestion_queue},
        # The notebook export's browser passes and reports: a pass dispatches the
        # renderer's own compute task (default queue) and waits on it, and a
        # report waits on its passes, so sharing one pool lets them starve each
        # other. run_celery_worker.sh consumes all three by default; a
        # deployment can give these two a worker of their own.
        "depictio.embed.extract_figure": {"queue": settings.celery.export_queue},
        "render_notebook_report": {"queue": settings.celery.report_queue},
    },
)

# Deliberately NOT set here: worker_concurrency, worker_prefetch_multiplier and
# worker_max_tasks_per_child. They would silently re-tune the existing
# interactive worker, which is sized for short dashboard callbacks. The
# ingestion worker passes them as CLI flags instead, so the two pools stay
# independently tunable.


@worker_process_init.connect
def _enable_code_mode_memory_cap(**_kwargs: Any) -> None:
    """A prefork child runs one task at a time: the per-run memory cap of
    figure code is safe there (it is per process), and only there."""
    from depictio.api.v1.services.figure.code_executor import enable_memory_cap

    enable_memory_cap()


# Health check task for monitoring
@celery_app.task(bind=True, name="health_check")
def health_check(self):
    """Simple health check task for monitoring."""
    import time

    return {
        "status": "healthy",
        "worker_id": self.request.id,
        "timestamp": time.time(),
        "queue": settings.celery.default_queue,
        "concurrency": settings.celery.worker_concurrency,
    }


@celery_app.task(
    bind=True, name="generate_dashboard_screenshot", soft_time_limit=600, time_limit=900
)
def generate_dashboard_screenshot(self, dashboard_id: str) -> dict:
    """
    Generate dashboard screenshot in background (legacy single-theme task).

    DEPRECATED: kept for emergency rollback. The active path is
    `generate_dashboard_screenshot_dual` (dual-theme, React SPA driven).
    This task previously hit `/screenshot-dash-fixed` directly; it now logs
    a deprecation warning and returns immediately without producing a
    screenshot. No internal caller routes through this task.
    """
    from depictio.api.v1.configs.logging_init import logger

    logger.warning(
        "generate_dashboard_screenshot (single-theme, Dash-targeted) is deprecated "
        "and is a no-op — use generate_dashboard_screenshot_dual instead."
    )
    return {"status": "deprecated", "dashboard_id": dashboard_id}


@celery_app.task(
    bind=True, name="generate_dashboard_screenshot_dual", soft_time_limit=600, time_limit=900
)
def generate_dashboard_screenshot_dual(
    self,
    dashboard_id: str,
    user_id: str = "",
    force: bool = False,
    open_settings: bool = False,
    filename_prefix: str = "",
) -> dict:
    """
    Generate dual-theme dashboard screenshots asynchronously with deduplication
    and permission validation.

    Captures both light and dark mode shots in a single browser session.
    Now drives the **React SPA** at `{fastapi.url}/dashboard/{id}`; the
    output filenames stay `{id}_light.png` / `{id}_dark.png` so existing
    dashboard-card consumers keep working unchanged.

    Task signature is preserved for the original (id, user_id) positional
    pair. The optional `force` flag was added so explicit Save clicks can
    bypass the active-task dedup — otherwise a second Save during the ~10s
    Playwright render is silently dropped and the PNG reflects only the
    first save's state.

    Args:
        dashboard_id: The dashboard ID to screenshot.
        user_id: The user ID requesting the screenshot (for permission validation).
        force: When True, skip the active-task dedup check. Set by explicit
            Save clicks (see `dashboards_endpoints/routes.py:save_dashboard`)
            so the latest state always wins. Auto-save callers omit it to
            preserve the dedup behaviour that protects against rapid bursts.

    Returns:
        dict with status and screenshot paths, or forbidden status if user is not owner.
    """
    import asyncio

    from beanie import init_beanie
    from celery.exceptions import Ignore
    from pymongo import AsyncMongoClient

    from depictio.api.v1.configs.logging_init import logger
    from depictio.api.v1.services.screenshot_service import (
        generate_react_dual_theme_screenshots,
    )
    from depictio.models.models.users import TokenBeanie, UserBeanie

    # Skip dedup on forced runs — explicit Save needs the just-saved state
    # captured, even if a previous render is still mid-Playwright.
    if not force:
        try:
            inspect = celery_app.control.inspect()
            active_tasks = inspect.active()

            if active_tasks:
                for _worker, tasks in active_tasks.items():
                    for task in tasks:
                        args = task.get("args")
                        args_match = str(args).startswith(f"('{dashboard_id}'") or (
                            isinstance(args, list) and args and args[0] == dashboard_id
                        )
                        if (
                            task["name"] == "generate_dashboard_screenshot_dual"
                            and args_match
                            and task["id"] != self.request.id
                        ):
                            raise Ignore()
        except Ignore:
            raise
        except Exception as e:
            logger.warning(f"Failed to check for duplicate tasks: {e}, proceeding with screenshot")

    # Validate user owns dashboard before generating screenshot
    # In single-user mode skip the ownership check entirely (mirrors the HTTP
    # endpoint). Otherwise validate the user owns the dashboard.
    if not settings.auth.is_single_user_mode:
        from depictio.api.v1.services.screenshot_service import (
            check_dashboard_owner_permission_sync,
        )

        if not check_dashboard_owner_permission_sync(dashboard_id, user_id):
            logger.warning(
                f"Screenshot denied: user {user_id} is not owner of dashboard {dashboard_id}"
            )
            return {
                "status": "forbidden",
                "dashboard_id": dashboard_id,
                "message": "User is not dashboard owner",
            }

    async def async_screenshot_task():
        """Async wrapper: initializes MongoDB and runs Playwright screenshot generation."""
        from depictio.api.v1.configs.config import MONGODB_URL

        client: AsyncMongoClient = AsyncMongoClient(MONGODB_URL)
        try:
            await init_beanie(
                database=client[settings.mongodb.db_name],
                document_models=[TokenBeanie, UserBeanie],
            )
            return await generate_react_dual_theme_screenshots(
                dashboard_id,
                user_id=user_id,
                open_settings=open_settings,
                filename_prefix=filename_prefix,
            )
        finally:
            await client.close()

    try:
        result = asyncio.run(async_screenshot_task())

        if result["status"] == "success":
            logger.info(f"✅ Screenshots generated for dashboard {dashboard_id}")
            # Bump `screenshot_ts` once the PNGs are on disk so the React
            # listing's `screenshotUrl(..., screenshot_ts)` cache-buster
            # advances. Without this, a viewer that loaded the listing while
            # the Playwright job was still running has cached the OLD bytes
            # against the URL the save endpoint just minted — and would never
            # refetch until the next save bumped the timestamp again.
            # NB: this deliberately does NOT touch `last_saved_ts` — that field
            # is the user-visible "modified" time, and a background screenshot
            # is not a user modification (issue #932).
            try:
                from bson import ObjectId

                from depictio.api.v1.db import dashboards_collection
                from depictio.models.timestamps import utc_now_str

                # `dashboard_id` is an ObjectId in the stored document while the
                # task takes it as a string, and a string never matches an
                # ObjectId field. Passing it through raw made this a silent
                # no-op: 0 documents matched, nothing written, nothing raised —
                # so `screenshot_ts` stayed "" forever and the listing's
                # cache-buster never advanced, which is the very staleness this
                # bump exists to prevent.
                bumped = dashboards_collection.update_one(
                    {"dashboard_id": ObjectId(dashboard_id)},
                    {
                        "$set": {
                            "screenshot_ts": utc_now_str(),
                        }
                    },
                )
                if bumped.matched_count == 0:
                    logger.warning(
                        "screenshot_ts bump matched no dashboard for %s — the "
                        "listing will keep serving the cached thumbnail.",
                        dashboard_id,
                    )
            except Exception as exc:  # noqa: BLE001 — non-fatal best-effort bump
                logger.warning(
                    "Could not bump screenshot_ts after screenshot for %s: %s",
                    dashboard_id,
                    exc,
                )
            return {
                "status": "success",
                "dashboard_id": dashboard_id,
                "light_screenshot": result.get("light_screenshot"),
                "dark_screenshot": result.get("dark_screenshot"),
            }

        logger.warning(f"Dual-screenshot failed for {dashboard_id}: {result.get('error')}")
        return {
            "status": "failed",
            "dashboard_id": dashboard_id,
            "error": result.get("error"),
        }

    except Exception as e:
        logger.error(f"Dual-screenshot error for {dashboard_id}: {e}")
        return {"status": "error", "dashboard_id": dashboard_id, "error": str(e)}


# MultiQC build/prewarm locks hold the owning task id so they can be released
# on behalf of a task whose worker process died (see _release_lock_of_lost_task).
_MULTIQC_LOCK_KEYS = {
    "prewarm_multiqc_dashboard": "multiqc:prewarm_lock:dashboard={}",
    "build_multiqc_prerender": "multiqc:prerender_build_lock:dc={}",
    "prewarm_multiqc_dc_all_plots": "multiqc:prerender_build_lock:dc={}",
}


def _release_lock(cache, lock_key: str, owner: str | None) -> None:
    """Delete ``lock_key`` only while ``owner`` still holds it."""
    if cache.get(lock_key) == owner:
        cache.delete(lock_key)


# --- build_multiqc_prerender enqueue dedup -----------------------------------
# The viewer re-polls ``POST /dashboards/render_multiqc`` every 1.5 s while it
# gets 202, and every 202 used to ``.delay`` a new build task: a burst of 20
# participants queued ~800 duplicates that each exited on the in-task lock but
# flooded the Redis queue in front of the real tasks. The marker below is set
# atomically (SET NX EX) at enqueue time, so only the first poll enqueues.
#
# Lifecycle: set at enqueue -> deleted by the task as soon as it holds the build
# lock (from then on the lock itself says "build running") -> on build failure
# re-set for a short cooldown (no retry storm, but not blocked for long).
# TTL 300 s = the viewer's give-up delay (it stops polling after 300 s): a lost
# message or a worker that died with the task still queued blocks the enqueue
# for at most 5 min, then one new task is enqueued (the in-task lock still
# dedups if the original finally runs). It is deliberately shorter than the 1200 s
# build lock, which covers the *running* build.
MULTIQC_PRERENDER_ENQUEUED_TTL_SECONDS = 300
MULTIQC_PRERENDER_FAILURE_COOLDOWN_SECONDS = 60
MULTIQC_PRERENDER_LOCK_TTL_SECONDS = 1200


def _prerender_build_lock_key(dc_id) -> str:
    return f"multiqc:prerender_build_lock:dc={dc_id}"


def _prerender_enqueued_key(dc_id) -> str:
    return f"multiqc:prerender_enqueued:dc={dc_id}"


def enqueue_multiqc_prerender_once(dc_id: str, *, cache=None, before_enqueue=None) -> bool:
    """Enqueue ``build_multiqc_prerender(dc_id)`` unless one is running or queued.

    Returns True when this call enqueued the task, False when it was skipped
    (build lock held, or another caller already claimed the enqueue marker).
    ``before_enqueue`` runs only for the winning caller, just before ``.delay``.
    If it or ``.delay`` raises, the marker is released and the error re-raised.
    """
    if cache is None:
        from depictio.api.cache import get_cache

        cache = get_cache()
    dc_id = str(dc_id)
    if cache.get(_prerender_build_lock_key(dc_id)) is not None:
        return False
    marker = _prerender_enqueued_key(dc_id)
    if not cache.set_nx(marker, "enqueued", ttl=MULTIQC_PRERENDER_ENQUEUED_TTL_SECONDS):
        return False
    try:
        if before_enqueue is not None:
            before_enqueue()
        build_multiqc_prerender.delay(dc_id)
    except Exception:
        try:
            cache.delete(marker)
        except Exception:  # noqa: BLE001 — TTL will expire it
            pass
        raise
    return True


def _warm_from_s3_prerender(
    cache,
    dc_id: str,
    s3_locations: list,
    module,
    plot,
    dataset,
    *,
    disk_persist: bool,
) -> bool:
    """Copy a figure's two themes from the CLI S3 prerender into Redis (+ disk).

    True only when BOTH themes are on S3 (the keys embed the report set, so a
    hit means the prerender matches the current reports). Any error -> False,
    the caller then parses as before.
    """
    from depictio.api.v1.configs.logging_init import logger
    from depictio.api.v1.services import multiqc_s3_prerender
    from depictio.api.v1.services.multiqc.figures import (
        MULTIQC_CACHE_TTL_SECONDS,
        _generate_figure_cache_key,
    )

    try:
        figures: dict[str, dict] = {}
        for theme in ("light", "dark"):
            key = _generate_figure_cache_key(
                s3_locations, module, plot, dataset, theme, dc_id=dc_id
            )
            fig = multiqc_s3_prerender.read_figure(dc_id, key)
            if fig is None:
                return False
            figures[key] = fig
        for key, fig in figures.items():
            cache.set(key, fig, ttl=MULTIQC_CACHE_TTL_SECONDS)
            if disk_persist:
                from depictio.api.v1.services import multiqc_prerender_store

                multiqc_prerender_store.write_figure(dc_id, key, fig)
        return True
    except Exception as exc:  # noqa: BLE001 — fall back to the parse path
        logger.warning(f"prewarm: S3 prerender probe failed for dc={dc_id}: {exc}")
        return False


def _warm_multiqc_components(
    components: list[dict],
    project_id,
    *,
    dedupe: bool = False,
    disk_persist: bool = False,
    skip_if_build_locked: bool = False,
) -> dict:
    """Warm Redis caches for every MultiQC component in ``components``.

    Shared body for the dashboard-scoped Celery task and the DC-scoped sync
    helper called from the upload endpoints. Each component dict must carry
    ``dc_id`` (or ``data_collection_id``), ``selected_module``,
    ``selected_plot`` and optionally ``selected_dataset``/``s3_locations``.

    ``dedupe=True`` collapses identical (dc_id, module, plot, dataset) tuples
    so several dashboards referencing the same DC don't redundantly rebuild
    the same figure — used by the DC-scoped path which fans across dashboards.

    ``disk_persist=True`` (Phase 2) additionally writes each rendered figure
    dict to ``multiqc_prerender_store`` so the next render survives a Redis
    flush. Disk writes are purely additive on top of Redis caching — failures
    don't stop the loop.

    A figure whose CLI prerender is on S3 (``{dc_id}/prerender/``, same bare
    cache key as the render endpoint's probe) is not re-parsed: both themes are
    copied from S3 into Redis (and to disk when ``disk_persist``) and counted as
    ``skipped``.

    ``skip_if_build_locked=True`` (dashboard prewarm) leaves a DC alone while
    ``build_multiqc_prerender`` holds its build lock — that task parses the same
    DC, doing it twice in parallel only doubles the CPU/RAM.
    """
    import hashlib

    from depictio.api.cache import get_cache
    from depictio.api.v1.configs.logging_init import logger

    cache = get_cache()

    # Lazy imports — these modules pull in MultiQC + Plotly which is heavy.
    from depictio.api.v1.services.multiqc.dc_lookup import fetch_s3_locations_from_dc
    from depictio.api.v1.services.multiqc.figures import (
        MULTIQC_CACHE_TTL_SECONDS,
        _generate_figure_cache_key,
        _get_local_path_for_s3,
        create_multiqc_plot,
    )
    from depictio.api.v1.services.multiqc.general_stats_payload import (
        build_general_stats_payload,
    )
    from depictio.api.v1.services.multiqc.paths import normalize_multiqc_paths
    from depictio.api.v1.services.multiqc.themes import get_theme_template

    seen: set[tuple] = set()
    warmed = 0
    skipped = 0
    failed = 0

    for comp in components:
        dc_id = comp.get("dc_id") or comp.get("data_collection_id")
        comp_project_id = comp.get("project_id") or project_id
        s3_locations = comp.get("s3_locations") or []
        if skip_if_build_locked and dc_id:
            try:
                build_locked = cache.get(_prerender_build_lock_key(dc_id)) is not None
            except Exception:  # noqa: BLE001 — cache trouble: behave as before
                build_locked = False
            if build_locked:
                logger.info(
                    f"prewarm: build_multiqc_prerender holds the lock for dc={dc_id}; "
                    f"skipping component {comp.get('index')} (no double parse)"
                )
                skipped += 1
                continue
        if dc_id and comp_project_id:
            try:
                live_locations = fetch_s3_locations_from_dc(str(dc_id), str(comp_project_id))
                if live_locations:
                    s3_locations = live_locations
            except Exception as e:
                logger.warning(f"prewarm: fetch_s3_locations_from_dc failed for {dc_id}: {e}")
        if not s3_locations:
            failed += 1
            continue

        # Match the render endpoint's resolver — it falls back to legacy
        # multiqc_* keys when selected_* are absent. Without this fallback,
        # legacy components silently skip the prewarm (warmed=0 for them)
        # and pay full parse cost on first render.
        module = comp.get("selected_module") or comp.get("multiqc_module")
        plot = comp.get("selected_plot") or comp.get("multiqc_plot")
        dataset = comp.get("selected_dataset") or comp.get("multiqc_dataset")
        is_general_stats = (
            module == "general_stats"
            or plot == "general_stats"
            or bool(comp.get("is_general_stats"))
        )

        if dedupe:
            tuple_key = (
                str(dc_id) if dc_id else None,
                module,
                plot,
                dataset,
                "gs" if is_general_stats else "fig",
            )
            if tuple_key in seen:
                skipped += 1
                continue
            seen.add(tuple_key)

        if is_general_stats:
            try:
                normalized = normalize_multiqc_paths(s3_locations)
                filter_sig = "all"
                all_paths_str = "|".join(sorted(s3_locations))
                cache_key_str = f"{all_paths_str}::{filter_sig}::general_stats_payload"
                cache_key = (
                    f"multiqc:gs_payload:dc={str(dc_id) if dc_id else 'none'}:"
                    f"{hashlib.sha256(cache_key_str.encode()).hexdigest()[:16]}"
                )
                if cache.get(cache_key) is not None:
                    skipped += 1
                    continue
                parquet_paths = [_get_local_path_for_s3(p) for p in normalized]
                payload = build_general_stats_payload(
                    parquet_path=parquet_paths,
                    show_hidden=True,
                    selected_samples=None,
                )
                cache.set(cache_key, payload, ttl=MULTIQC_CACHE_TTL_SECONDS)
                warmed += 1
            except Exception as e:
                logger.warning(f"prewarm: GS build failed for {comp.get('index')}: {e}")
                failed += 1
            continue

        if not module or not plot:
            continue

        # CLI-shipped prerender on S3 (same probe as the render endpoint): the
        # figures already exist, copy them instead of re-parsing the DC.
        if dc_id and _warm_from_s3_prerender(
            cache,
            str(dc_id),
            s3_locations,
            module,
            plot,
            dataset,
            disk_persist=disk_persist,
        ):
            logger.info(
                f"prewarm: S3 prerender present for dc={dc_id} {module}/{plot}; "
                f"skipping parse (index={comp.get('index')})"
            )
            skipped += 1
            continue

        # Build the figure for the light theme. ``create_multiqc_plot`` is
        # the slow path: parse + multiqc.get_plot() + Plotly figure
        # construction (~10-20s per figure on big modules). It writes the
        # light-theme dict to its bare cache key.
        try:
            fig = create_multiqc_plot(
                s3_locations=s3_locations,
                module=module,
                plot=plot,
                dataset_id=dataset,
                theme="light",
                dc_id=str(dc_id) if dc_id else None,
            )
            warmed += 1
        except Exception as e:
            logger.warning(
                f"prewarm: figure build failed for {comp.get('index')} "
                f"({module}/{plot}, light): {e}"
            )
            failed += 1
            continue

        if disk_persist and dc_id:
            try:
                from depictio.api.v1.services import multiqc_prerender_store

                light_key = _generate_figure_cache_key(
                    s3_locations, module, plot, dataset, "light", dc_id=str(dc_id)
                )
                multiqc_prerender_store.write_figure(str(dc_id), light_key, fig.to_dict())
            except Exception as e:
                logger.warning(
                    f"prewarm: light disk persist failed for {comp.get('index')} "
                    f"({module}/{plot}): {e}"
                )

        # For the dark theme, swap only the layout template and cache the
        # resulting dict directly. Avoids a second multiqc.get_plot() +
        # get_figure() round-trip (the dominant cost) — figures are
        # structurally identical between themes; only the template differs.
        try:
            fig.update_layout(template=get_theme_template("dark"))
            dark_dict = fig.to_dict()
            dark_key = _generate_figure_cache_key(
                s3_locations,
                module,
                plot,
                dataset,
                "dark",
                dc_id=str(dc_id) if dc_id else None,
            )
            cache.set(dark_key, dark_dict, ttl=MULTIQC_CACHE_TTL_SECONDS)
            if disk_persist and dc_id:
                try:
                    from depictio.api.v1.services import multiqc_prerender_store

                    multiqc_prerender_store.write_figure(str(dc_id), dark_key, dark_dict)
                except Exception as e:
                    logger.warning(
                        f"prewarm: dark disk persist failed for {comp.get('index')} "
                        f"({module}/{plot}): {e}"
                    )
            warmed += 1
        except Exception as e:
            logger.warning(
                f"prewarm: dark re-template failed for {comp.get('index')} ({module}/{plot}): {e}"
            )
            failed += 1

    return {"warmed": warmed, "skipped": skipped, "failed": failed}


@celery_app.task(bind=True, name="prewarm_multiqc_dashboard", soft_time_limit=300, time_limit=600)
def prewarm_multiqc_dashboard(self, dashboard_id: str) -> dict:
    """Pre-render every MultiQC figure + general-stats payload in a dashboard so
    subsequent user requests hit the warm Redis cache.

    Triggered fire-and-forget by the GET /dashboards/get/{id} endpoint.
    Idempotent: each rendered figure is checked against Redis and skipped if
    already cached. Both light and dark themes are warmed for figures because
    the React viewer follows the user's system preference. General-stats
    payloads are theme-agnostic so they're warmed once.
    """
    from bson import ObjectId

    from depictio.api.cache import get_cache
    from depictio.api.v1.configs.logging_init import logger
    from depictio.api.v1.db import dashboards_collection

    cache = get_cache()
    # Render endpoints check this lock to decide whether to return 202.
    # Cleared on completion (success or failure) so a future cold-start
    # doesn't wait for the 10 min TTL to expire.
    #
    # ALSO used as task-dedup: ``set_nx`` only succeeds for the first task
    # that races to claim it. Subsequent parallel tasks (queued by
    # dashboard GET + render endpoint + startup prewarm racing) bail out
    # immediately. Without this, N tasks each redo the same parse/build
    # in separate worker processes, adding CPU contention and ~20s of
    # wallclock overhead.
    lock_key = f"multiqc:prewarm_lock:dashboard={dashboard_id}"
    owner = self.request.id or "direct-call"

    if not cache.set_nx(lock_key, owner, ttl=600):
        logger.info(
            f"prewarm_multiqc_dashboard {dashboard_id}: another worker holds the "
            f"lock; skipping duplicate run"
        )
        return {"status": "skipped_locked", "dashboard_id": dashboard_id}

    try:
        try:
            dashboard = dashboards_collection.find_one(
                {"dashboard_id": ObjectId(str(dashboard_id))}
            )
        except Exception:
            dashboard = dashboards_collection.find_one({"dashboard_id": dashboard_id})
        if not dashboard:
            return {"status": "not_found", "dashboard_id": dashboard_id}

        project_id = dashboard.get("project_id")
        components = [
            m
            for m in (dashboard.get("stored_metadata") or [])
            if m.get("component_type") == "multiqc"
        ]
        if not components:
            return {"status": "no_multiqc", "dashboard_id": dashboard_id}

        counts = _warm_multiqc_components(
            components, project_id, dedupe=False, skip_if_build_locked=True
        )

        logger.info(
            f"prewarm_multiqc_dashboard {dashboard_id}: "
            f"warmed={counts['warmed']} skipped={counts['skipped']} failed={counts['failed']}"
        )
        return {"status": "ok", "dashboard_id": dashboard_id, **counts}
    finally:
        try:
            _release_lock(cache, lock_key, owner)
        except Exception as exc:
            logger.warning(f"prewarm_multiqc_dashboard: failed to clear lock {lock_key}: {exc}")


def _collect_dc_components(dc_id: str) -> tuple[list[dict], object | None, int, int]:
    """Find every multiqc component across all dashboards that targets ``dc_id``.

    Returns ``(components, project_id, dashboards_scanned, matched_dashboards)``
    where ``components`` is the flat list of stored_metadata entries (with
    ``project_id`` injected) ready to feed into ``_warm_multiqc_components``.
    Centralises the fan-out so both the legacy sync prewarm and the new
    Phase-2 ``build_multiqc_prerender`` task share one implementation.
    """
    from depictio.api.v1.db import dashboards_collection

    # Server-side filter to "any dashboard with a multiqc component"; the
    # per-component dc_id match runs in Python because stored_metadata.dc_id
    # is an ObjectId in some docs and a string in others (depending on which
    # write path created the dashboard). Comparing via str() handles both.
    cursor = dashboards_collection.find(
        {"stored_metadata.component_type": "multiqc"},
        {"stored_metadata": 1, "project_id": 1},
    )

    dc_id_str = str(dc_id)
    aggregated: list[dict] = []
    project_id = None
    dashboard_count = 0
    matched_dashboards = 0
    for dashboard in cursor:
        dashboard_count += 1
        matched = False
        for comp in dashboard.get("stored_metadata") or []:
            if comp.get("component_type") != "multiqc":
                continue
            comp_dc_id = comp.get("dc_id") or comp.get("data_collection_id")
            if comp_dc_id is None or str(comp_dc_id) != dc_id_str:
                continue
            matched = True
            project_id = project_id or dashboard.get("project_id")
            aggregated.append({**comp, "project_id": dashboard.get("project_id")})
        if matched:
            matched_dashboards += 1

    return aggregated, project_id, dashboard_count, matched_dashboards


def prewarm_multiqc_for_dc(dc_id: str) -> dict:
    """Synchronous DC-scoped prewarm — called from the manage-DC upload
    endpoint right after invalidation, so the user's next dashboard render
    hits a warm cache.

    Walks every dashboard whose stored_metadata references this DC, collapses
    identical (module, plot, dataset) tuples across them (multiple dashboards
    can bind the same figure), and warms the figure cache for each.
    """
    from depictio.api.v1.configs.logging_init import logger

    aggregated, project_id, dashboard_count, matched_dashboards = _collect_dc_components(dc_id)

    if not aggregated:
        logger.info(
            f"prewarm_multiqc_for_dc dc={dc_id}: no components match (scanned "
            f"{dashboard_count} dashboards with multiqc components)"
        )
        return {"status": "no_components", "dc_id": str(dc_id), "warmed": 0}

    counts = _warm_multiqc_components(aggregated, project_id, dedupe=True)
    logger.info(
        f"prewarm_multiqc_for_dc dc={dc_id}: dashboards={matched_dashboards} "
        f"components={len(aggregated)} warmed={counts['warmed']} "
        f"skipped={counts['skipped']} failed={counts['failed']}"
    )
    return {"status": "ok", "dc_id": str(dc_id), **counts}


@celery_app.task(bind=True, name="prewarm_multiqc_dc", soft_time_limit=600, time_limit=900)
def prewarm_multiqc_dc_task(self, dc_id: str) -> dict:
    """Async wrapper around ``prewarm_multiqc_for_dc`` — used by the render
    endpoint's 202 fallback when a request arrives with a fully-cold cache.
    """
    return prewarm_multiqc_for_dc(dc_id)


def _compute_s3_locations_hash(dc_id: str) -> str:
    """Hash the sorted set of s3 locations for every MultiQC report in this DC.

    Used as the staleness signal on the ``multiqc_prerender_collection`` doc:
    an upload/append/replace mutates the report set, the hash flips, the next
    build task notices and rebuilds. Returns empty string when no reports
    exist for the DC (a freshly-invalidated state).
    """
    import hashlib

    from bson import ObjectId

    from depictio.api.v1.db import multiqc_collection

    # The reports collection stores ``data_collection_id`` as a string in some
    # write paths and ObjectId in others (matches the dashboards quirk handled
    # in _collect_dc_components). Query both shapes.
    queries: list[dict] = [{"data_collection_id": str(dc_id)}]
    if ObjectId.is_valid(str(dc_id)):
        queries.append({"data_collection_id": ObjectId(str(dc_id))})

    locations: set[str] = set()
    for q in queries:
        for doc in multiqc_collection.find(q, {"s3_location": 1}):
            loc = doc.get("s3_location")
            if loc:
                locations.add(str(loc))

    if not locations:
        return ""
    joined = "|".join(sorted(locations))
    return hashlib.sha256(joined.encode()).hexdigest()


@celery_app.task(bind=True, name="build_multiqc_prerender", soft_time_limit=900, time_limit=1200)
def build_multiqc_prerender(self, dc_id: str) -> dict:
    """Phase 2: write every dashboard-bound MultiQC figure for ``dc_id`` to disk.

    Triggered from the upload (append/replace) invalidator and from the render
    endpoint's cold-fallback path. ``set_nx`` lock dedups concurrent enqueues
    so racing render requests don't fan out into N workers all rebuilding the
    same figures.

    The doc + s3_locations_hash short-circuits a no-op when nothing has
    changed: if the persisted hash matches the current MultiQC reports and
    status is already ``ready``, we return without doing any work — disk is
    already current.
    """
    from datetime import datetime

    from depictio.api.cache import get_cache
    from depictio.api.v1.configs.logging_init import logger
    from depictio.api.v1.db import multiqc_prerender_collection

    cache = get_cache()
    lock_key = f"multiqc:prerender_build_lock:dc={dc_id}"
    owner = self.request.id or "direct-call"

    # TTL matches time_limit: a slow build must not lose its lock mid-run.
    if not cache.set_nx(lock_key, owner, ttl=MULTIQC_PRERENDER_LOCK_TTL_SECONDS):
        logger.info(
            f"build_multiqc_prerender {dc_id}: another worker holds the "
            f"lock; skipping duplicate run"
        )
        return {"status": "skipped_locked", "dc_id": str(dc_id)}

    # The build lock now says "build running"; drop the queued-task marker so
    # it does not outlive the build (see enqueue_multiqc_prerender_once).
    try:
        cache.delete(_prerender_enqueued_key(dc_id))
    except Exception as exc:  # noqa: BLE001 — TTL will expire it
        logger.warning(f"build_multiqc_prerender {dc_id}: failed to clear enqueue marker: {exc}")

    try:
        current_hash = _compute_s3_locations_hash(dc_id)

        existing = multiqc_prerender_collection.find_one({"dc_id": str(dc_id)})
        if (
            existing
            and existing.get("status") == "ready"
            and existing.get("s3_locations_hash") == current_hash
            and current_hash
        ):
            logger.info(
                f"build_multiqc_prerender {dc_id}: doc already ready for hash "
                f"{current_hash[:8]}…; no-op"
            )
            return {
                "status": "already_ready",
                "dc_id": str(dc_id),
                "figure_count": existing.get("figure_count", 0),
            }

        now = datetime.now()
        multiqc_prerender_collection.update_one(
            {"dc_id": str(dc_id)},
            {
                "$set": {
                    "dc_id": str(dc_id),
                    "status": "building",
                    "s3_locations_hash": current_hash,
                    "last_error": None,
                    "updated_at": now,
                },
                "$setOnInsert": {"created_at": now, "figure_count": 0},
            },
            upsert=True,
        )

        aggregated, project_id, dashboard_count, matched_dashboards = _collect_dc_components(dc_id)
        if not aggregated:
            multiqc_prerender_collection.update_one(
                {"dc_id": str(dc_id)},
                {
                    "$set": {
                        "status": "ready",
                        "figure_count": 0,
                        "updated_at": datetime.now(),
                    }
                },
            )
            logger.info(
                f"build_multiqc_prerender {dc_id}: no dashboard components "
                f"reference this DC (scanned {dashboard_count} dashboards)"
            )
            return {"status": "no_components", "dc_id": str(dc_id), "warmed": 0}

        counts = _warm_multiqc_components(aggregated, project_id, dedupe=True, disk_persist=True)

        # ``warmed`` counts every successful figure write (light + dark
        # separately). Disk file count is roughly warmed/2 — but using
        # ``warmed`` here as the visible build metric is fine; the disk
        # ledger doesn't need to be byte-exact.
        multiqc_prerender_collection.update_one(
            {"dc_id": str(dc_id)},
            {
                "$set": {
                    "status": "ready",
                    "figure_count": counts.get("warmed", 0),
                    "updated_at": datetime.now(),
                }
            },
        )
        logger.info(
            f"build_multiqc_prerender {dc_id}: dashboards={matched_dashboards} "
            f"components={len(aggregated)} warmed={counts['warmed']} "
            f"skipped={counts['skipped']} failed={counts['failed']}"
        )
        return {"status": "ok", "dc_id": str(dc_id), **counts}
    except Exception as exc:
        from depictio.api.v1.configs.logging_init import logger as _logger

        _logger.error(f"build_multiqc_prerender {dc_id}: build failed: {exc}", exc_info=True)
        try:
            multiqc_prerender_collection.update_one(
                {"dc_id": str(dc_id)},
                {
                    "$set": {
                        "status": "failed",
                        "last_error": str(exc)[:1000],
                        "updated_at": datetime.now(),
                    }
                },
            )
        except Exception as doc_exc:
            _logger.warning(
                f"build_multiqc_prerender {dc_id}: failed to mark doc as failed: {doc_exc}"
            )
        # Short cooldown: renders keep answering 202 for a minute instead of
        # re-enqueueing a failing build on every 1.5 s poll.
        try:
            cache.set_nx(
                _prerender_enqueued_key(dc_id),
                "failed",
                ttl=MULTIQC_PRERENDER_FAILURE_COOLDOWN_SECONDS,
            )
        except Exception:  # noqa: BLE001
            pass
        return {"status": "failed", "dc_id": str(dc_id), "error": str(exc)}
    finally:
        try:
            _release_lock(cache, lock_key, owner)
        except Exception as exc:
            logger.warning(f"build_multiqc_prerender: failed to clear lock {lock_key}: {exc}")


@celery_app.task(
    bind=True,
    name="prewarm_multiqc_dc_all_plots",
    soft_time_limit=1800,
    time_limit=2400,
)
def prewarm_multiqc_dc_all_plots(self, dc_id: str) -> dict:
    """Warm every plot in a MultiQC DC, irrespective of dashboard usage.

    Companion to ``build_multiqc_prerender`` for the DC Viewer Preview path
    (depictio/viewer/src/projects/detail/MultiQCViewerPreview.tsx). That
    component pings ``POST /multiqc/preview`` for plots the user might not
    have bound to a dashboard yet — ``build_multiqc_prerender`` skips those
    DCs because it only walks dashboards via ``_collect_dc_components``.

    Triggered from ``_invalidate_and_prewarm_for_dc`` (create/append/replace)
    and as a safety-net enqueue from the preview endpoint on cache miss.
    Shares the ``multiqc:prerender_build_lock:dc={dc_id}`` lock with
    ``build_multiqc_prerender`` so the two can't fight over the same DC.
    """
    import json
    from datetime import datetime

    from celery.exceptions import SoftTimeLimitExceeded

    from depictio.api.cache import get_cache
    from depictio.api.v1.configs.logging_init import logger
    from depictio.api.v1.db import multiqc_prerender_collection
    from depictio.api.v1.endpoints.multiqc_endpoints.utils import (
        fetch_multiqc_builder_options_sync,
    )
    from depictio.api.v1.services import multiqc_prerender_store
    from depictio.api.v1.services.multiqc.figures import (
        MULTIQC_CACHE_TTL_SECONDS,
        _generate_figure_cache_key,
        create_multiqc_plot,
    )

    cache = get_cache()
    lock_key = f"multiqc:prerender_build_lock:dc={dc_id}"
    owner = self.request.id or "direct-call"

    if not cache.set_nx(lock_key, owner, ttl=1800):
        logger.info(
            f"prewarm_multiqc_dc_all_plots {dc_id}: lock held by another "
            "worker; skipping duplicate run"
        )
        return {"status": "skipped_locked", "dc_id": str(dc_id)}

    warmed = 0
    skipped = 0
    failed = 0
    try:
        current_hash = _compute_s3_locations_hash(dc_id)
        existing = multiqc_prerender_collection.find_one({"dc_id": str(dc_id)})
        if (
            existing
            and existing.get("status") == "ready"
            and existing.get("s3_locations_hash") == current_hash
            and current_hash
        ):
            logger.info(
                f"prewarm_multiqc_dc_all_plots {dc_id}: doc already ready for "
                f"hash {current_hash[:8]}…; no-op"
            )
            return {
                "status": "already_ready",
                "dc_id": str(dc_id),
                "figure_count": existing.get("figure_count", 0),
            }

        now = datetime.now()
        multiqc_prerender_collection.update_one(
            {"dc_id": str(dc_id)},
            {
                "$set": {
                    "dc_id": str(dc_id),
                    "status": "building",
                    "s3_locations_hash": current_hash,
                    "last_error": None,
                    "updated_at": now,
                },
                "$setOnInsert": {"created_at": now, "figure_count": 0},
            },
            upsert=True,
        )

        opts = fetch_multiqc_builder_options_sync(dc_id)
        if not opts["s3_locations"]:
            multiqc_prerender_collection.update_one(
                {"dc_id": str(dc_id)},
                {
                    "$set": {
                        "status": "ready",
                        "figure_count": 0,
                        "updated_at": datetime.now(),
                    }
                },
            )
            logger.info(
                f"prewarm_multiqc_dc_all_plots {dc_id}: no s3_locations resolved "
                "(DC has no MultiQC reports yet)"
            )
            return {"status": "no_reports", "dc_id": str(dc_id), "warmed": 0}

        for module in opts["modules"]:
            # general_stats has its own renderer (not create_multiqc_plot)
            # and the DC viewer preview special-cases it inline. Skip here.
            if module == "general_stats":
                continue
            for plot in opts["plots"].get(module, []):
                # Some plots don't carry a dataset — represent that as a
                # single-element [None] iteration so the loop still runs.
                dataset_list = opts["datasets"].get(plot) or [None]
                for ds in dataset_list:
                    for theme in ("light", "dark"):
                        bare_key = _generate_figure_cache_key(
                            opts["s3_locations"],
                            module,
                            plot,
                            str(ds) if ds else None,
                            theme,
                            dc_id=str(dc_id),
                        )
                        # Skip if already persisted — makes retries cheap if
                        # this task crashes mid-warm and gets re-enqueued.
                        if multiqc_prerender_store.figure_path(str(dc_id), bare_key).exists():
                            skipped += 1
                            continue
                        try:
                            fig = create_multiqc_plot(
                                s3_locations=opts["s3_locations"],
                                module=module,
                                plot=plot,
                                dataset_id=str(ds) if ds else None,
                                theme=theme,
                                dc_id=str(dc_id),
                            )
                            fig_dict = json.loads(fig.to_json()) if hasattr(fig, "to_json") else fig
                            multiqc_prerender_store.write_figure(str(dc_id), bare_key, fig_dict)
                            try:
                                cache.set(bare_key, fig_dict, ttl=MULTIQC_CACHE_TTL_SECONDS)
                            except Exception as exc:
                                logger.warning(
                                    f"prewarm_multiqc_dc_all_plots {dc_id}: redis "
                                    f"set failed key={bare_key}: {exc}"
                                )
                            warmed += 1
                        except SoftTimeLimitExceeded:
                            raise
                        except Exception as exc:
                            logger.warning(
                                f"prewarm_multiqc_dc_all_plots {dc_id}: plot warm "
                                f"failed module={module} plot={plot} dataset={ds} "
                                f"theme={theme}: {exc}"
                            )
                            failed += 1

        multiqc_prerender_collection.update_one(
            {"dc_id": str(dc_id)},
            {
                "$set": {
                    "status": "ready",
                    "figure_count": warmed,
                    "updated_at": datetime.now(),
                }
            },
        )
        logger.info(
            f"prewarm_multiqc_dc_all_plots {dc_id}: warmed={warmed} "
            f"skipped={skipped} failed={failed}"
        )
        return {
            "status": "ok",
            "dc_id": str(dc_id),
            "warmed": warmed,
            "skipped": skipped,
            "failed": failed,
        }
    except Exception as exc:
        logger.error(
            f"prewarm_multiqc_dc_all_plots {dc_id}: build failed: {exc}",
            exc_info=True,
        )
        try:
            multiqc_prerender_collection.update_one(
                {"dc_id": str(dc_id)},
                {
                    "$set": {
                        "status": "failed",
                        "last_error": str(exc)[:1000],
                        "updated_at": datetime.now(),
                    }
                },
            )
        except Exception as doc_exc:
            logger.warning(
                f"prewarm_multiqc_dc_all_plots {dc_id}: failed to mark doc as failed: {doc_exc}"
            )
        return {"status": "failed", "dc_id": str(dc_id), "error": str(exc)}
    finally:
        try:
            _release_lock(cache, lock_key, owner)
        except Exception as exc:
            logger.warning(f"prewarm_multiqc_dc_all_plots: failed to clear lock {lock_key}: {exc}")


def _runtime_args(runtime: dict) -> tuple[str, Any, Any]:
    """``(dashboard_id, ExportUser, AnalysisState)`` from a task's ``runtime``
    argument (``{dashboard_id, state, user}``, as the endpoints send it)."""
    from depictio.models.models.analysis_state import AnalysisState
    from depictio.serverless.producer_a import ExportUser

    return (
        str(runtime["dashboard_id"]),
        ExportUser(**runtime["user"]),
        AnalysisState.model_validate(runtime["state"]),
    )


#: Seconds producer A may take to build a manifest: its compute budget, its
#: MultiQC wait and the data reads, as the static export task allows it
#: (``depictio.serverless.export_static``, soft limit 600 s).
MANIFEST_BUILD_S = 600


def _report_manifest(runtime: dict) -> Any:
    """Producer A's manifest for a report, with the requester's rights."""
    from depictio.serverless import report

    dashboard_id, user, state = _runtime_args(runtime)
    return report.build_report_manifest(
        dashboard_id, user, state, public=bool(runtime.get("public"))
    )


def _runtime_manifest(job_id: str, runtime: dict, *, required: bool) -> Any:
    """The manifest a rendered report embeds, or ``None`` when it cannot have
    one and the report keeps every tile's own output (``required`` raises
    instead). A time limit always goes through: it is the task's, not the
    manifest's."""
    from celery.exceptions import SoftTimeLimitExceeded, TimeLimitExceeded

    from depictio.api.v1.configs.logging_init import logger
    from depictio.serverless import combined

    try:
        if not combined.runtime_available():
            raise combined.RuntimeUnavailable("the static runtime is not built on this worker")
        manifest = _report_manifest(runtime)
    except (SoftTimeLimitExceeded, TimeLimitExceeded):
        raise
    except Exception as exc:  # noqa: BLE001 - the fallbacks stand in
        if required:
            raise
        logger.warning(f"📄 Report {job_id}: tiles keep the export's own output ({exc})")
        return None
    logger.info(f"📄 Report {job_id}: manifest built for the runtime")
    return manifest


def _embed_runtime(
    job_id: str, html: bytes, manifest: Any, runtime: dict, combined: dict | None
) -> bytes:
    """The rendered report with the runtime and ``manifest`` embedded: the
    combined file when ``combined`` is set (whose failure fails the job), else
    the report alone (which keeps every tile's own output on a failure)."""
    from celery.exceptions import SoftTimeLimitExceeded, TimeLimitExceeded

    from depictio.api.v1.configs.logging_init import logger
    from depictio.serverless.combined import embed_runtime
    from depictio.serverless.report import manifest_json

    try:
        result = embed_runtime(
            html.decode("utf-8"),
            manifest_json(manifest),
            list(manifest.addons),
            config=runtime.get("config"),
            output="combined" if combined else "report",
            default_view=(combined or {}).get("default_view") or "report",
        )
    except (SoftTimeLimitExceeded, TimeLimitExceeded):
        raise
    except Exception as exc:  # noqa: BLE001 - the fallbacks stand in
        if combined:
            raise
        logger.warning(f"📄 Report {job_id}: tiles keep the export's own output ({exc})")
        return html
    out = result.html.encode("utf-8")
    logger.info(
        f"📄 Report {job_id}: runtime embedded ({len(out) / 1e6:.1f} MB; "
        f"report's plotly.js dropped: {result.plotly_dropped / 1e6:.1f} MB)"
    )
    return out


@celery_app.task(
    bind=True,
    name="build_report_manifest",
    soft_time_limit=MANIFEST_BUILD_S,
    time_limit=MANIFEST_BUILD_S + 300,
)
def build_report_manifest_job(self, job_id: str, runtime: dict) -> dict:
    """A report's manifest for a reader rendering the ``.qmd`` themselves
    (``POST /serverless/report-manifest``): built here rather than in the API
    request, as long as a static export's build. Stored as JSON under the
    requester's prefix; producer A's refusals fail the task, and the poll
    answers them as the route would have."""
    from depictio.api.v1.services.notebook_export import store
    from depictio.serverless import report

    user_id = str(runtime["user"]["id"])
    self.update_state(state="PROGRESS", meta={"user_id": user_id, "job_id": job_id})
    key = store.job_key(user_id, job_id, "manifest.json")
    body = report.manifest_json(_report_manifest(runtime)).encode("utf-8")
    store.put(key, body, "application/json")
    return {"user_id": user_id, "job_id": job_id, "key": key, "size": len(body)}


_REPORT_SLOT = "report"
# A report that finds every report slot taken waits this long before asking
# again, without holding a worker meanwhile.
_REPORT_SLOT_RETRY_S = 30


def _preview_workdir(preview_cache: str) -> str:
    """The persistent workdir of one user's preview of one dashboard.

    Quarto's jupyter-cache keeps the executed cells of the last preview there
    across jobs, so the next preview of the same dashboard re-executes only
    what changed. The root is ``preview_cache_dir`` when configured, the
    system temporary directory's ``depictio-preview`` otherwise.
    """
    import shutil
    import tempfile
    import time
    from pathlib import Path

    root = settings.notebook_export.preview_cache_dir or str(
        Path(tempfile.gettempdir()) / "depictio-preview"
    )
    workdir = Path(root) / preview_cache
    # The workdirs of this dashboard's older data (``<user>/<dashboard>/
    # <data identity>``) are never read again: one left untouched for a day
    # goes, so a dashboard keeps about one cache, not one per ingestion.
    parent = workdir.parent
    if parent.is_dir():
        for sibling in parent.iterdir():
            try:
                if (
                    sibling != workdir
                    and sibling.is_dir()
                    and time.time() - sibling.stat().st_mtime > 86400
                ):
                    shutil.rmtree(sibling, ignore_errors=True)
            except OSError:
                continue
    return str(workdir)


@celery_app.task(
    bind=True,
    name="render_notebook_report",
    # Room for the manifest the runtime embeds (producer A's build) and the
    # optional PDF, a second render of the same document.
    soft_time_limit=MANIFEST_BUILD_S + 2 * settings.notebook_export.render_timeout_s + 60,
    time_limit=MANIFEST_BUILD_S + 2 * settings.notebook_export.render_timeout_s + 120,
    # Waiting for a report slot: retried until the job's own record expires.
    max_retries=None,
)
def render_notebook_report(
    self,
    job_id: str,
    user_id: str,
    notebook_key: str,
    stem: str,
    api_url: str,
    runtime: dict | None = None,
    combined: dict | None = None,
    filename: str | None = None,
    pdf: bool = False,
    preview: bool = False,
    preview_cache: str | None = None,
    preview_force: bool = False,
    run_as: str | None = None,
    **_legacy: Any,
) -> dict:
    """Execute an exported notebook and keep the report Quarto renders from it.

    ``run_as`` (an internal reader's report, #1526) mints the render's token for
    that user (the project's owner) instead of ``user_id``, who is never stored;
    the job and its files stay ``user_id``'s.

    The notebook itself is staged in S3 by the endpoint rather than sent here:
    an export runs to ~10 MB, which is not what a broker message is for.

    The render executes the notebook against this deployment's own API with the
    caller's rights, through a token minted here, when the work starts (a job
    can wait in the queue), for at least the task's time limit, and revoked as
    soon as the render is over, whichever way it ends. Every tile that is
    rendered rather than computed costs a browser pass, which is why this is a
    worker task and not a request.

    ``runtime`` (``{dashboard_id, state, user, config}``, set when the endpoint
    cleared the report to embed the static runtime) has this worker build the
    dashboard's manifest in-process before the render — producer A, as the
    static export task does — and embed the runtime and the manifest once the
    report is rendered (``serverless/combined.py``), in place of Quarto's own
    plotly.js. The document's last cell prints nothing meanwhile
    (``DEPICTIO_REPORT_RUNTIME_DEFERRED``). A failed manifest leaves the report
    with every tile's own output, and the render goes on.

    ``combined`` (``{default_view}``, with ``runtime``) makes the job produce
    the combined report + dashboard file instead: the same embedding, with the
    "Report | Dashboard" switch on. A failed manifest then fails the job: a
    combined file without its dashboard is not what was asked for.

    ``preview_cache`` (``"<user_id>/<dashboard_id>"``, set by the report
    editor's preview) renders into a persistent workdir of that name, where
    Quarto's jupyter-cache keeps the executed cells across previews: a
    text-only edit reuses the last run's outputs. ``preview_force`` maps to
    ``--cache-refresh`` — re-execute every cell and refresh the cache with the
    results. ``preview`` (the same editor's request) serves the report from
    the API rather than as one download: the document was built with
    ``embed-resources: false``, so Quarto writes it beside a
    ``report_files/`` directory, and both are uploaded under a token minted
    for this one job (``secrets.token_urlsafe``) — the capability URL the
    editor's iframe opens, carried back in the result's ``preview_url``. No
    downloadable report is kept: the preview is served, not downloaded.

    At most ``report_concurrency`` reports run at once on the deployment: a
    report holds its worker while the passes it waits on need workers too.
    A report finding no free slot is retried later rather than holding one.

    A failure is reported to the user as a sentence; Quarto's log, which can
    carry worker paths and whatever the document printed, stays in the
    worker's log.
    """
    import asyncio
    import secrets

    from beanie import init_beanie
    from celery.exceptions import SoftTimeLimitExceeded
    from pymongo import AsyncMongoClient

    from depictio.api.v1.configs.config import MONGODB_URL
    from depictio.api.v1.configs.logging_init import logger
    from depictio.api.v1.services.notebook_export import jobs, store
    from depictio.api.v1.services.notebook_export.render import (
        RenderUnavailable,
        render_quarto_html_files,
        render_quarto_pdf,
    )
    from depictio.api.v1.services.task_tokens import mint_task_token, revoke
    from depictio.models.models.users import TokenBeanie, UserBeanie
    from depictio.notebook.report_runtime import RUNTIME_DEFERRED_ENV

    extra_env: dict[str, str] = {}

    limit_s = MANIFEST_BUILD_S + 2 * settings.notebook_export.render_timeout_s + 120
    if not jobs.acquire_slot(
        _REPORT_SLOT,
        job_id,
        capacity=settings.notebook_export.report_concurrency,
        hold_s=limit_s,
    ):
        raise self.retry(countdown=_REPORT_SLOT_RETRY_S)

    async def _with_beanie(action):
        client: AsyncMongoClient = AsyncMongoClient(MONGODB_URL)
        try:
            await init_beanie(
                database=client[settings.mongodb.db_name],
                document_models=[TokenBeanie, UserBeanie],
            )
            return await action()
        finally:
            await client.close()

    token: TokenBeanie | None = None
    out_name = filename or f"{stem}.html"
    html_key = store.job_key(user_id, job_id, out_name)
    manifest = None
    status = "failed"
    try:
        token = asyncio.run(
            _with_beanie(
                lambda: mint_task_token(
                    run_as or user_id, f"notebook-report-{job_id}", limit_s + 300
                )
            )
        )
        if combined and not runtime:
            raise RuntimeError("a combined file needs the dashboard's runtime settings")
        if runtime:
            self.update_state(state="PROGRESS", meta={"phase": "embedding", "job_id": job_id})
            extra_env[RUNTIME_DEFERRED_ENV] = "1"
            manifest = _runtime_manifest(job_id, runtime, required=bool(combined))
        self.update_state(state="PROGRESS", meta={"phase": "rendering", "job_id": job_id})
        notebook = store.get(notebook_key)
        # The preview's persistent workdir: one per user and dashboard, so its
        # Quarto cache (the executed cells) survives the job and serves the
        # next preview of the same dashboard.
        preview_render: dict[str, Any] = (
            {
                "workdir": _preview_workdir(preview_cache),
                "cache": True,
                "force": bool(preview_force),
            }
            if preview_cache
            else {}
        )
        try:
            html, report_files = render_quarto_html_files(
                notebook,
                stem=stem,
                api_url=api_url,
                api_token=token.access_token,
                timeout_s=settings.notebook_export.render_timeout_s,
                extra_env=extra_env,
                **preview_render,
            )
        except RenderUnavailable as exc:
            if exc.log:
                logger.warning(f"render_notebook_report {job_id}: quarto log:\n{exc.log}")
            raise
        if manifest is not None and runtime:
            self.update_state(state="PROGRESS", meta={"phase": "combining", "job_id": job_id})
            html = _embed_runtime(job_id, html, manifest, runtime, combined)
        self.update_state(state="PROGRESS", meta={"phase": "storing", "job_id": job_id})
        if preview:
            # The preview's report and its files, served by capability URL:
            # a token minted for this one job names them in the store, and a
            # new render is a new token, so a stale frame cannot keep serving
            # a report the next preview replaced. (An embedded report's file
            # set is empty — the report then carries everything itself.)
            preview_token = secrets.token_urlsafe(32)
            store.put(store.preview_key(preview_token, "report.html"), html, store.HTML_MEDIA_TYPE)
            for rel, body in report_files.items():
                store.put(
                    store.preview_key(preview_token, rel),
                    body,
                    store.preview_content_type(rel),
                )
        else:
            store.put(html_key, html, store.HTML_MEDIA_TYPE)
            logger.info(f"📄 Rendered notebook report {html_key} ({len(html) / 1e6:.1f} MB)")
        out = {
            "status": "success",
            "job_id": job_id,
            "user_id": user_id,
            "key": html_key if not preview else None,
            "filename": out_name,
            "size": len(html),
        }
        if preview:
            out["preview_url"] = store.preview_url(preview_token)
        if pdf:
            # The PDF is a second render (static figures); its failure never
            # costs the HTML report, it is reported beside it.
            self.update_state(state="PROGRESS", meta={"phase": "pdf", "job_id": job_id})
            try:
                pdf_bytes = render_quarto_pdf(
                    notebook,
                    stem=stem,
                    api_url=api_url,
                    api_token=token.access_token,
                    timeout_s=settings.notebook_export.render_timeout_s,
                    # The runtime a PDF drops anyway: its cell asks for none.
                    extra_env=extra_env,
                )
                pdf_key = store.job_key(user_id, job_id, f"{stem}.pdf")
                store.put(pdf_key, pdf_bytes, store.PDF_MEDIA_TYPE)
                out.update(pdf_key=pdf_key, pdf_filename=f"{stem}.pdf")
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:  # noqa: BLE001 — the HTML report stands on its own
                log = getattr(exc, "log", "")
                logger.warning(f"render_notebook_report: PDF failed for {job_id}: {exc}\n{log}")
                out["pdf_error"] = (
                    str(exc) if isinstance(exc, RenderUnavailable) else "The PDF could not be made."
                )
        status = "success"
        return out
    except BaseException as exc:
        # What the user is told: a sentence of ours, never the exception's
        # text (a Quarto log, a worker path, what the document printed).
        reason = (
            str(exc)
            if isinstance(exc, RenderUnavailable)
            else "the report ran past its time limit"
            if isinstance(exc, SoftTimeLimitExceeded)
            else "the report could not be rendered (the server log has the details)"
        )
        logger.warning(f"render_notebook_report {job_id} failed: {exc!r}")
        jobs.finish(job_id, "failed", reason=reason)
        raise
    finally:
        # The staged notebook has served its purpose either way, and a token
        # minted for one render outlives its usefulness the moment it ends.
        store.delete(notebook_key)
        jobs.release_slot(_REPORT_SLOT, job_id)
        if status == "success":
            jobs.finish(job_id, status)
        try:
            asyncio.run(_with_beanie(lambda: revoke(token)))
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 — never mask the render's own error
            logger.warning(f"render_notebook_report: failed to revoke the token of {job_id}: {exc}")
        try:
            jobs.prune_reports()
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 — retention is best effort
            logger.warning(f"render_notebook_report: pruning old reports failed: {exc}")


# NOTE: Dash apps will import celery_app when they're created in flask_dispatcher.py
# Background callbacks are registered automatically when apps are initialized
# No need to import apps here - that would create a circular dependency:
#   1. flask_dispatcher.py imports celery_app (to create background_callback_manager)
#   2. If celery_app.py imported flask_dispatcher, it would fail (flask_dispatcher not fully loaded)
#
# The multi-app architecture in flask_dispatcher.py handles callback registration:
#   - Line 379: Apps are created with background_callback_manager
#   - Background callbacks are registered when app modules wire up their callbacks
#   - Celery workers discover tasks through the apps, not through this module

# Background callbacks are registered by flask_dispatcher.py when apps are created
# Management, Viewer, and Editor apps each have their own callback registry


@task_failure.connect
def _release_lock_of_lost_task(sender=None, task_id=None, args=None, **_kwargs) -> None:
    """Free the MultiQC lock of a task whose worker died (SIGSEGV, SIGKILL, OOM).

    Such a task never reaches its ``finally``; Celery still reports the failure
    from the main process, and without this the lock blocks every rebuild and
    keeps the render endpoints answering 202 until its TTL runs out.
    """
    template = _MULTIQC_LOCK_KEYS.get(getattr(sender, "name", ""))
    if template is None or not args:
        return
    from depictio.api.cache import get_cache

    try:
        _release_lock(get_cache(), template.format(args[0]), task_id)
    except Exception as exc:
        from depictio.api.v1.configs.logging_init import logger

        logger.warning(f"failed to release the lock of lost task {task_id}: {exc}")


# Register monitoring signal handlers (task lifecycle → MongoDB ledger) and the
# per-task log capture handler. Imported for side effects; gated by the
# monitoring feature flag. Never let a monitoring import error break the worker.
if settings.monitoring.enabled:
    try:
        from depictio.api.v1.monitoring import task_signals  # noqa: F401
    except Exception as _exc:  # pragma: no cover - defensive
        import logging as _logging

        _logging.getLogger(__name__).warning(
            "monitoring: failed to register task signal handlers: %s", _exc
        )


# Auto-discovery of tasks on app start
if __name__ == "__main__":
    celery_app.start()
