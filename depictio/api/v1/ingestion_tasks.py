"""Celery tasks for offloaded ingestion work.

Separate module from ``celery_tasks.py`` so the ingestion worker's task set is
legible at a glance and can be routed to its own queue without pattern-matching
task names.

Two tasks live here:

``finalize_upsert`` finishes what ``POST /deltatables/upsert`` deliberately
left undone: scanning the freshly written Delta table to compute its column
specs. That scan is the whole reason the endpoint used to time out.

``run_project`` runs a whole project ingestion — scan, process, joins — on the
server, for the browser-triggered path. It only works where the API can see the
same filesystem the data sits on, which the endpoint checks before dispatching,
and it reads nothing outside ``DEPICTIO_INGESTION_ALLOWED_DATA_ROOTS``, which
both the endpoint and the task check (see ``ingestion_roots``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from bson import ObjectId
from celery.exceptions import SoftTimeLimitExceeded

from depictio.api.celery_app import celery_app
from depictio.api.v1.configs.logging_init import logger
from depictio.models.storage import cli_storage_fields


@celery_app.task(
    bind=True,
    name="depictio.deltatable.finalize_upsert",
    soft_time_limit=1800,
    time_limit=2100,
    # acks_late + reject_on_worker_lost means a task whose worker dies is
    # redelivered rather than silently lost. Safe here *only* because every
    # write below is an idempotent patch of one identified aggregation entry —
    # see the array_filters update. Anything that appended instead of patching
    # would corrupt the aggregation history on redelivery.
    acks_late=True,
    reject_on_worker_lost=True,
)
def finalize_deltatable_upsert(self, payload: dict[str, Any]) -> dict[str, Any]:
    """Compute column specs for an already-recorded aggregation.

    Expects::

        {"job_id", "data_collection_id", "delta_table_location",
         "aggregation_version", "ingestion_run_id"}

    The aggregation entry already exists in Mongo with empty specs and
    ``aggregation_status="pending"``; this fills it in and flips it to
    ``complete``. It never appends — the entry is located by
    ``aggregation_version``, which the endpoint assigned synchronously. The
    entry's ``aggregation_hash`` is left alone: the endpoint recorded the final
    value from the Delta log, and replacing it here would read as a second data
    change to anything comparing hashes.
    """
    import polars as pl

    from depictio.api.v1.db import deltatables_collection, projects_collection
    from depictio.api.v1.endpoints.deltatables_endpoints.utils import (
        precompute_columns_specs,
        previous_column_types,
    )
    from depictio.api.v1.jobs import store as jobs_store
    from depictio.api.v1.s3 import polars_s3_config
    from depictio.api.v1.services.events.publish import publish_dc_update
    from depictio.api.v1.utils import agg_functions

    job_id = payload["job_id"]
    dc_id = payload["data_collection_id"]
    location = payload["delta_table_location"]
    version = payload["aggregation_version"]
    dc_oid = ObjectId(dc_id)

    try:
        if not jobs_store.mark_job_running(job_id, step="read_delta", detail=f"Reading {location}"):
            # Cancelled while still queued: the revoke missed this worker.
            logger.info(f"finalize_upsert: job {job_id} is already terminal, not running it")
            return {"job_id": job_id, "skipped": "job already terminal"}

        project = projects_collection.find_one({"workflows.data_collections._id": dc_oid}) or {}
        dc_data = next(
            (
                dc
                for workflow in project.get("workflows", [])
                for dc in workflow.get("data_collections", [])
                if str(dc["_id"]) == dc_id
            ),
            None,
        )
        if dc_data is None:
            raise ValueError(f"Data collection {dc_id} no longer exists")

        # Lazy: the whole point of offloading is to survive tables that do not
        # fit in memory, so this path must not be the one that materialises
        # them. A read_delta here is what OOM-kills the worker on a multi-GB
        # collection.
        lf = pl.scan_delta(location, storage_options=polars_s3_config)
        rows = lf.select(pl.len()).collect().item()

        jobs_store.update_job_progress(job_id, step="column_specs", detail="Profiling columns")
        # Types an earlier aggregation recorded, so a re-ingest cannot silently
        # change the type a saved dashboard component was built against.
        # ``before_version`` skips the specless entry this job is filling.
        specs = precompute_columns_specs(
            lf,
            agg_functions,
            dc_data,
            previous_types=previous_column_types(
                deltatables_collection.find_one({"data_collection_id": dc_oid}),
                before_version=version,
            ),
        )

        # Patch exactly the entry this job owns. Not a whole-array rewrite: a
        # concurrent upsert on the same DC may have appended version+1 while we
        # were reading, and rewriting the array would erase it.
        result = deltatables_collection.update_one(
            {"data_collection_id": dc_oid},
            {
                "$set": {
                    "aggregation.$[a].aggregation_columns_specs": [
                        spec.mongo() if hasattr(spec, "mongo") else spec for spec in specs
                    ],
                    "aggregation.$[a].aggregation_status": "complete",
                }
            },
            array_filters=[{"a.aggregation_version": version}],
        )
        if not result.matched_count:
            raise ValueError(
                f"Aggregation v{version} for dc {dc_id} vanished before it could be finalized"
            )

        # Re-invalidate: the endpoint already invalidated once, but anything
        # rendered in the window between then and now cached a DataFrame built
        # against an aggregation with no column specs.
        try:
            from depictio.api.v1.deltatables_utils import invalidate_data_collection_cache

            invalidate_data_collection_cache(dc_id)
        except Exception as exc:
            logger.warning(f"finalize_upsert: cache invalidation failed for {dc_id}: {exc}")

        # Published to a DC-scoped Redis channel rather than looped over locally
        # known dashboards: the subscription registry is per-process, and this
        # worker holds no WebSockets at all, so every API worker fans out to its
        # own connections. Never raises: a missed refresh is a stale panel until
        # the next poll, not a failed ingestion.
        publish_dc_update(dc_id, {"reason": "aggregation_finalized"})

        outcome = {
            "data_collection_id": dc_id,
            "aggregation_version": version,
            "columns": len(specs),
            "rows": rows,
        }
        jobs_store.finish_job(job_id, status="success", result=outcome)
        logger.info(
            f"finalize_upsert: dc={dc_id} v{version} finalized ({len(specs)} columns, {rows} rows)"
        )
        return outcome

    except Exception as exc:
        # The Job document is authoritative, so the failure is recorded here
        # rather than left to the task_failure signal — a signal that fires
        # after a worker crash may never run at all.
        logger.exception(f"finalize_upsert failed for job {job_id}: {exc}")
        try:
            jobs_store.finish_job(job_id, status="failed", error=str(exc))
        except Exception as inner:  # pragma: no cover - defensive
            logger.error(f"finalize_upsert: could not record failure for {job_id}: {inner}")
        raise


def build_server_cli_config(user_id: str):
    """Assemble a CLIConfig that acts as ``user_id`` against this same API.

    Server-side ingestion reuses the CLI's scan/process code unchanged, and that
    code talks to the API over HTTP — so it needs a token. The token is looked
    up here, at execution time, rather than carried in the Celery payload:
    broker messages are persisted and visible to anything with Redis access,
    and a bearer token has no business sitting in a queue.

    Raises when the user has no unexpired token, which is the honest outcome —
    running the ingestion as somebody else (an admin, say) would silently
    escalate whatever the requester could do.
    """
    from depictio.api.v1.configs.config import settings
    from depictio.api.v1.db import tokens_collection, users_collection
    from depictio.models.models.cli import CLIConfig

    user = users_collection.find_one({"_id": ObjectId(user_id)})
    if not user:
        raise ValueError(f"User {user_id} no longer exists")

    token = tokens_collection.find_one(
        {"user_id": ObjectId(user_id), "expire_datetime": {"$gt": datetime.now()}},
        sort=[("expire_datetime", -1)],
    )
    if not token:
        raise ValueError(
            "No unexpired token for the requesting user — sign in again and retry the ingestion"
        )

    return CLIConfig.model_validate(
        {
            "user": {
                "id": str(user["_id"]),
                "email": user["email"],
                "is_admin": user.get("is_admin", False),
                "token": {
                    "user_id": token["user_id"],
                    "access_token": token["access_token"],
                    "refresh_token": token["refresh_token"],
                    "token_type": token.get("token_type", "bearer"),
                    "token_lifetime": token.get("token_lifetime", "short-lived"),
                    "expire_datetime": token["expire_datetime"],
                    "refresh_expire_datetime": token["refresh_expire_datetime"],
                    "name": token.get("name"),
                    "created_at": token.get("created_at"),
                },
            },
            "api_base_url": settings.fastapi.url,
            "s3_storage": settings.s3.model_dump(),
            **cli_storage_fields(settings, dump=True),
        }
    )


@celery_app.task(
    bind=True,
    name="depictio.ingestion.run_project",
    soft_time_limit=7200,
    time_limit=7500,
    # Deliberately NOT acks_late, unlike finalize_upsert. A redelivered project
    # ingestion would re-walk the filesystem and rewrite every Delta table —
    # expensive, and it would fabricate commits that no user asked for. A worker
    # that dies mid-ingestion instead leaves the job in `running` until its TTL
    # expires, which is visible and harmless.
    acks_late=False,
)
def run_project_ingestion(self, payload: dict[str, Any]) -> dict[str, Any]:
    """Scan, process and join a whole project, server-side.

    Expects::

        {"job_id", "run_id", "project_id", "user_id", "overwrite"}

    This is the same pipeline ``depictio ingest`` executes, driven from the API
    instead of a workstation: the CLI's scan, process, image-upload and join
    helpers are called directly rather than reimplemented, so the two paths
    cannot drift.

    Records an ``IngestionRun`` with ``trigger="ui"`` as it goes, so a
    browser-triggered ingestion appears in the same ledger and the same panes
    as every other run.
    """
    from depictio.api.v1.db import projects_collection
    from depictio.api.v1.ingestion_roots import allowed_roots, roots_refusal
    from depictio.api.v1.jobs import store as jobs_store
    from depictio.api.v1.monitoring import store as monitoring_store
    from depictio.models.models.monitoring import IngestionRun
    from depictio.models.models.projects import Project, ProjectBeanie

    job_id = payload["job_id"]
    run_id = payload["run_id"]
    project_id = payload["project_id"]
    user_id = payload["user_id"]
    overwrite = bool(payload.get("overwrite", False))

    def cancelled() -> bool:
        try:
            return (jobs_store.get_job(job_id) or {}).get("status") == "cancelled"
        except Exception:  # noqa: BLE001 - a lookup hiccup is not a cancel
            return False

    run_opened = False
    try:
        if not jobs_store.mark_job_running(job_id, step="prepare", detail="Loading project"):
            # Cancelled while still queued: the revoke missed this worker.
            logger.info(f"run_project: job {job_id} is already terminal, not running it")
            return {"job_id": job_id, "skipped": "job already terminal"}

        project_doc = projects_collection.find_one({"_id": ObjectId(project_id)})
        if not project_doc:
            raise ValueError(f"Project {project_id} no longer exists")
        # Checked again here, not only at trigger time: the project or the
        # setting may have changed while the job sat in the queue, and this is
        # the last point before anything is read.
        refusal, outside = roots_refusal(project_doc)
        if refusal:
            if outside:
                logger.warning(
                    f"run_project: {project_id} names paths outside the roots: {outside}"
                )
            raise PermissionError(refusal)
        roots = allowed_roots()
        project = Project.model_validate(ProjectBeanie.from_mongo(project_doc).model_dump())

        cli_config = build_server_cli_config(user_id)

        monitoring_store.create_ingestion_run(
            IngestionRun(
                run_id=run_id,
                source="ui",
                cli_instance_label="Web UI",
                user_id=user_id,
                email=cli_config.user.email,
                project_id=project_id,
                project_name=project.name,
                command="ingest",
                trigger="ui",
                trigger_reason="Triggered from the project page",
            )
        )
        run_opened = True

        from depictio.cli.cli.utils.helpers import process_project_helper
        from depictio.cli.cli.utils.image_upload import (
            image_collections_to_upload,
            upload_collection_images,
        )

        # Scan every workflow's data collections in one pass. Scanning DC by DC
        # would skip already-seen runs for every DC after the first — the same
        # trap the reference-dataset processor documents.
        scan_signal: dict = {}
        for workflow in project.workflows:
            _step(run_id, "scan", "running", f"Scanning {workflow.name}")
            # The CLI helpers filter workflows by ``workflow_tag`` (e.g.
            # "python/iris"), never by bare name: a name matches nothing and
            # the helper raises "not found in project".
            result = _run_step(
                run_id,
                "scan",
                lambda workflow=workflow: process_project_helper(
                    CLI_config=cli_config,
                    project_config=project,
                    mode="scan",
                    workflow_name=workflow.workflow_tag,
                    data_collection_tag=None,
                ),
                detail=workflow.name,
                is_cancelled=cancelled,
            )
            scan_signal = _merge_scan_signals(scan_signal, result)
        _step(run_id, "scan", "success", f"{len(project.workflows)} workflow(s) scanned")

        processed = 0
        failed: list[str] = []
        refused: list[dict[str, Any]] = []
        total_dcs = sum(len(wf.data_collections) for wf in project.workflows)
        for workflow in project.workflows:
            for dc in workflow.data_collections:
                tag = dc.data_collection_tag
                _step(run_id, "process", "running", f"Processing {tag}")
                jobs_store.update_job_progress(
                    job_id,
                    step="process",
                    detail=tag,
                    progress={"current": processed + len(failed), "total": total_dcs},
                )
                try:
                    # After the scan, before the first read of any content: a
                    # symlink inside an allowed root can still point out of it,
                    # and so can a file registered by an earlier CLI run.
                    escaped = _registered_files_outside_roots(getattr(dc, "id", None), roots)
                    if escaped:
                        raise _OutsideRoots(
                            f"{escaped} registered file(s) resolve outside the "
                            "directories this server may ingest from"
                        )
                    process_result = _run_step(
                        run_id,
                        "process",
                        lambda workflow=workflow, tag=tag: process_project_helper(
                            CLI_config=cli_config,
                            project_config=project,
                            mode="process",
                            workflow_name=workflow.workflow_tag,
                            data_collection_tag=tag,
                            command_parameters={
                                "overwrite": overwrite,
                                # Without these the Delta commits this task writes
                                # carry no provenance at all, so the commit history
                                # cannot be joined back to the run ledger — for the
                                # one trigger that has a run ledger entry by
                                # construction.
                                "ingestion_run_id": run_id,
                                "project_id": project_id,
                                "trigger": "ui",
                                "scan_signal": scan_signal,
                            },
                        ),
                        detail=tag,
                        is_cancelled=cancelled,
                    )
                    # A DC that fails inside the helper is reported, not raised.
                    if isinstance(process_result, dict) and process_result.get("total_failed"):
                        raise RuntimeError(f"{tag} failed to process")
                    # After the table, which says which images it references:
                    # the same order `depictio ingest` follows. The images must
                    # sit on a filesystem this worker can read, like the data.
                    for image_dc in image_collections_to_upload(
                        project,
                        workflow_name=workflow.workflow_tag,
                        data_collection_tag=tag,
                    ):
                        _refuse_images_outside_roots(image_dc, roots)
                        upload_collection_images(image_dc, cli_config, overwrite=overwrite)
                    processed += 1
                except (SoftTimeLimitExceeded, StepDeadlineExceeded):
                    # A cancel (SIGUSR1 on prefork, the watchdog elsewhere), the
                    # soft time limit, or a step past its deadline (a hung one
                    # may hold MultiQC's lock, so the next collection would
                    # hang too): stop the run here rather than count one
                    # failed collection and go on to the next.
                    raise
                except _OutsideRoots as exc:
                    logger.error(f"run_project: DC {tag} refused: {exc}")
                    failed.append(tag)
                    refused.append(
                        {
                            "stage": "process",
                            "kind": "outside_data_roots",
                            "message": str(exc),
                            "dc_tag": tag,
                        }
                    )
                except Exception as exc:  # noqa: BLE001 - one bad DC must not sink the run
                    logger.error(f"run_project: DC {tag} failed: {exc}")
                    failed.append(tag)
        if not failed:
            status = "success"
        elif processed:
            status = "partial"
        else:
            status = "failed"
        _step(
            run_id,
            "process",
            status,
            f"{processed} processed / {len(failed)} failed",
            counters={"data_collections": processed},
        )

        joins_detail = "no joins defined"
        failed_joins: list[str] = []
        if getattr(project, "joins", None):
            _step(run_id, "joins", "running", "Executing joins")
            from depictio.cli.cli.utils.joins import process_project_joins

            join_result = _run_step(
                run_id,
                "joins",
                lambda: process_project_joins(
                    project=project,
                    CLI_config=cli_config,
                    join_name=None,
                    preview_only=False,
                    overwrite=overwrite,
                    auto_process_dependencies=True,
                ),
                is_cancelled=cancelled,
            )
            n_ok = len(join_result.get("processed") or [])
            failed_joins = [
                str(err.get("join")) if isinstance(err, dict) else str(err)
                for err in join_result.get("errors") or []
            ]
            joins_detail = f"{n_ok} processed / {len(failed_joins)} failed"
            _step(run_id, "joins", "partial" if failed_joins else "success", joins_detail)
        else:
            _step(run_id, "joins", "skipped", joins_detail)

        # A failed join leaves its joined table stale, so a run whose every
        # collection succeeded is still only partial when a join did not.
        if failed_joins and status == "success":
            status = "partial"
        problems = []
        if failed:
            problems.append(f"{len(failed)} data collection(s) failed: {', '.join(failed)}")
        if failed_joins:
            problems.append(f"{len(failed_joins)} join(s) failed: {', '.join(failed_joins)}")
        summary = "; ".join(problems) or None

        outcome = {
            "project_id": project_id,
            "run_id": run_id,
            "data_collections_processed": processed,
            "data_collections_failed": failed,
            "joins": joins_detail,
            "joins_failed": failed_joins,
        }
        run_fields: dict[str, Any] = {"status": status, "error": summary}
        if refused:
            run_fields["errors"] = refused
        monitoring_store.finish_ingestion_run(run_id, **run_fields)
        # A partial run is a successful job: the job tracks whether the work ran,
        # the run ledger above carries the per-DC outcome. The job's error still
        # says what went wrong, so the caller polling it is not told only
        # "success".
        all_failed = status == "failed"
        jobs_store.finish_job(
            job_id,
            status="failed" if all_failed else "success",
            result=outcome,
            error=summary,
        )
        logger.info(f"run_project: {project_id} finished {status} ({processed} DCs)")
        return outcome

    except Exception as exc:
        logger.exception(f"run_project failed for job {job_id}: {exc}")
        if run_opened:
            # A cancel reaches a prefork worker as SoftTimeLimitExceeded, which
            # lands here: record it as the interruption it is, not a failure.
            try:
                cancelled = (jobs_store.get_job(job_id) or {}).get("status") == "cancelled"
                monitoring_store.finish_ingestion_run(
                    run_id,
                    status="interrupted" if cancelled else "failed",
                    error="Cancelled" if cancelled else str(exc),
                )
            except Exception as inner:  # pragma: no cover - defensive
                logger.error(f"run_project: could not close run {run_id}: {inner}")
        try:
            jobs_store.finish_job(job_id, status="failed", error=str(exc))
        except Exception as inner:  # pragma: no cover - defensive
            logger.error(f"run_project: could not record failure for {job_id}: {inner}")
        raise


class _OutsideRoots(Exception):
    """A data collection reads a file outside the allowed data roots."""


def _registered_files_outside_roots(dc_id: Any, roots: list[str]) -> int:
    """How many of a data collection's registered files resolve outside ``roots``.

    Read from the files collection, which is what the process step reads from,
    so it covers whatever the scan just registered and whatever an earlier run
    left there.
    """
    from depictio.api.v1.db import files_collection
    from depictio.api.v1.ingestion_roots import is_within_roots

    if dc_id is None:
        return 0
    cursor = files_collection.find(
        {"data_collection_id": ObjectId(str(dc_id))}, {"file_location": 1, "_id": 0}
    )
    return sum(
        1
        for doc in cursor
        if doc.get("file_location") and not is_within_roots(str(doc["file_location"]), roots)
    )


def _refuse_images_outside_roots(image_dc: Any, roots: list[str]) -> None:
    """Raise when an image the upload would read resolves outside ``roots``.

    The image directory itself was checked before the run started; this
    catches a symlinked image file inside it.
    """
    from depictio.api.v1.ingestion_roots import is_within_roots
    from depictio.cli.cli.utils.image_upload import (
        resolve_local_images_path,
        scan_directory_for_images,
    )

    props = image_dc.config.dc_specific_properties
    source = resolve_local_images_path(props.local_images_path)
    if not source.is_dir():
        return  # the upload reports a missing directory itself
    escaped = sum(
        1 for img in scan_directory_for_images(source) if not is_within_roots(str(img), roots)
    )
    if escaped:
        raise _OutsideRoots(
            f"{escaped} image file(s) resolve outside the directories this server may ingest from"
        )


def _merge_scan_signals(accumulated: dict, result: Any) -> dict:
    """Fold one workflow's scan result into the project-wide change signal.

    ``complete`` is an AND across workflows: a signal that cannot speak for one
    workflow cannot authorise skipping anything in the project.
    """
    if not isinstance(result, dict):
        return {**accumulated, "complete": False}

    changed = dict(accumulated.get("changed_dcs") or {})
    for dc_id, run_tags in (result.get("changed_dcs") or {}).items():
        changed[dc_id] = sorted(set(changed.get(dc_id, [])) | set(run_tags))

    return {
        "changed_dcs": changed,
        "covered_dcs": sorted(
            set(accumulated.get("covered_dcs") or []) | set(result.get("covered_dcs") or [])
        ),
        "removed_runs": sorted(
            set(accumulated.get("removed_runs") or []) | set(result.get("removed_runs") or [])
        ),
        "complete": bool(accumulated.get("complete", True)) and bool(result.get("complete")),
    }


class StepDeadlineExceeded(TimeoutError):
    """An ingestion step ran past ``ingestion.step_deadline_seconds``."""


#: How often the watchdog looks at the step's thread, the job's cancel flag, and
#: how often it tells the run ledger the task is alive.
_WATCHDOG_POLL_S = 2.0
_WATCHDOG_HEARTBEAT_S = 60.0


def _celery_enforces_time_limit() -> bool:
    """Whether Celery can interrupt this task: a prefork child, on its main thread.

    Prefork installs a SIGUSR1 handler that raises ``SoftTimeLimitExceeded`` in
    the task, which is how both the soft time limit and a cancel stop it. The
    threads pool (``depictio local up`` on macOS) and the solo pool install
    none, so there nothing can interrupt a task and it needs its own watchdog.
    """
    import signal
    import threading

    if threading.current_thread() is not threading.main_thread():
        return False
    try:
        from billiard.pool import soft_timeout_sighandler

        return signal.getsignal(signal.SIGUSR1) is soft_timeout_sighandler
    except Exception:  # noqa: BLE001 - no billiard / no SIGUSR1: no limit either
        return False


def _run_step(
    run_id: str,
    name: str,
    func: Any,
    *,
    deadline_s: float | None = None,
    detail: str | None = None,
    is_cancelled: Any = None,
    inline: bool | None = None,
    poll_s: float | None = None,
    heartbeat_s: float | None = None,
) -> Any:
    """Run one long step so that a hung one cannot hold the worker (#1402).

    Where Celery can interrupt the task (prefork) the step runs right here, in
    the task's thread: the soft time limit and a cancel (SIGUSR1) raise inside
    the work itself, as they always did, and stop it.

    Where it cannot (the threads pool) the step runs in a daemon thread and the
    task watches it, every ``poll_s``: past ``deadline_s`` the step is recorded
    ``failed`` and :class:`StepDeadlineExceeded` is raised; a cancelled job
    raises ``SoftTimeLimitExceeded``, the exception a prefork cancel would have
    raised; the run's ``updated_at`` is bumped every ``heartbeat_s`` so the stale
    sweep can tell a waiting task from a lost one. A thread cannot be killed, so
    on any of these the step's abort event is set: the thread stops at its next
    Delta commit or mutating API call (``cli.utils.abort``) instead of writing
    into a table the next run is rebuilding. A step's own error is raised as is.
    """
    if deadline_s is None:
        from depictio.api.v1.configs.config import settings

        deadline_s = settings.ingestion.step_deadline_seconds
    if inline is None:
        inline = _celery_enforces_time_limit()
    if inline or not deadline_s or deadline_s <= 0:
        return func()

    import contextvars
    import threading
    import time

    from depictio.api.v1.monitoring import store as monitoring_store
    from depictio.cli.cli.utils.abort import abort_scope

    poll_s = _WATCHDOG_POLL_S if poll_s is None else poll_s
    heartbeat_s = _WATCHDOG_HEARTBEAT_S if heartbeat_s is None else heartbeat_s
    abort = threading.Event()
    outcome: dict[str, Any] = {}

    def target() -> None:
        with abort_scope(abort):
            try:
                outcome["value"] = func()
            except BaseException as exc:  # noqa: BLE001 - handed to the waiting task
                outcome["error"] = exc

    thread = threading.Thread(
        target=contextvars.copy_context().run, args=(target,), name=f"ingest-{name}", daemon=True
    )
    started = last_beat = time.monotonic()
    thread.start()
    try:
        while True:
            thread.join(max(0.0, min(poll_s, started + deadline_s - time.monotonic())))
            if not thread.is_alive():
                break
            now = time.monotonic()
            if now - started >= deadline_s:
                message = f"No result after the {deadline_s:g} s step deadline"
                _step(run_id, name, "failed", f"{detail}: {message}" if detail else message)
                raise StepDeadlineExceeded(f"{name}: {message}")
            if is_cancelled is not None and is_cancelled():
                _step(run_id, name, "failed", "Cancelled")
                raise SoftTimeLimitExceeded("Cancelled")
            if now - last_beat >= heartbeat_s:
                monitoring_store.touch_ingestion_run(run_id)
                last_beat = now
    finally:
        if thread.is_alive():
            # The deadline, a cancel, or an exception in the task itself: the
            # thread is no longer wanted and may not change anything more.
            abort.set()
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def _step(run_id: str, name: str, status: str, detail: str | None = None, **extra: Any) -> None:
    """Record one ingestion step, best-effort.

    Monitoring must never be able to fail an ingestion — the same rule the CLI's
    StepReporter follows.
    """
    from depictio.api.v1.monitoring import store as monitoring_store

    try:
        monitoring_store.upsert_ingestion_step(
            run_id,
            step={"name": name, "status": status, "detail": detail, **extra},
            current_step=name if status == "running" else None,
            # A terminal step must blank current_step explicitly, or the UI keeps
            # a spinner on a phase that already ended.
            clear_current_step=status != "running",
        )
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug(f"run_project: step {name} not recorded: {exc}")
