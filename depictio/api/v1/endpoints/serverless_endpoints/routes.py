"""HTTP surface for the serverless static-bundle exporter (producer A).

Five thin endpoints around ``depictio.serverless.producer_a.export_static``:

* ``GET  /export-static/{dashboard_id}/preflight`` — the ``--check`` tier table,
  per component and per tab of the dashboard's family, plus the bundle's
  estimated size against the two ceilings (writes nothing). For a caller who
  may export it *does* read data: deciding a figure's tier means running the
  bind-and-refill builder over the frame the bundle would carry, so this is a
  seconds-long call, bounded by the same hard size ceiling the build is (413)
  and by a per-process concurrency cap (429). Any other viewer gets the
  data-free plan.
* ``GET  /export-static/{dashboard_id}/can-export`` — whether the dispatch would
  accept this caller (the UI's button state); the same rule, no data read.
* ``POST /export-static/{dashboard_id}`` — owner-gated; enqueues the build as a
  Celery task and returns a ``job_id``. The bundle carries the whole tab family,
  entered on the requested tab. An optional ``{"state": AnalysisState}`` body
  freezes the tiles on that view and opens the bundle on it (a state the runtime
  cannot reproduce is a 409, nothing enqueued).
* ``GET  /export-static/status/{job_id}`` — poll; settles pending jobs against
  their Celery result.
* ``GET  /export-static/download/{job_id}`` — proxies the finished bundle out of
  S3 so the browser never needs to reach MinIO directly.

And the routes a Quarto report uses to host the same runtime when its reader
renders it (``depictio/serverless/report.py``): ``GET /report-runtime`` (the
runtime's script and stylesheet), and ``POST /report-manifest/{id}`` + ``GET
/report-manifest/job/{job_id}`` (producer A's manifest, owner-gated like the
build, opening on a state: built by a worker, polled like a build).

Job docs live in the ``static_exports`` collection (plain dicts + pymongo, no
Beanie) and are readable only by their owner or an admin — a leaked job_id must
not expose someone else's dashboard.
"""

from __future__ import annotations

import functools
import json
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import uuid4

import anyio.to_thread
import boto3
from celery.result import AsyncResult
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from depictio.api.celery_app import celery_app
from depictio.api.v1.celery_tasks import export_static_bundle as export_static_bundle_task
from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.db import static_exports_collection
from depictio.api.v1.endpoints.user_endpoints.rate_limit import enforce_rate_limit
from depictio.api.v1.endpoints.user_endpoints.routes import get_user_or_anonymous
from depictio.api.v1.permissions import INTERNAL_READ_FLAG, is_internal_reader
from depictio.api.v1.s3 import s3_client
from depictio.models.models.analysis_state import ExportStaticRequest, NotebookExportRequest
from depictio.serverless.preflight import rows_for_tab, tier_counts
from depictio.serverless.producer_a import (
    BYTES_PER_MB,
    BundleSize,
    BundleTooLargeError,
    ExportUser,
    ProducerAError,
    export_denial,
    export_static,
)


def _require_static_export_enabled() -> None:
    """404 on every route here while the static export is switched off.

    One router-wide gate rather than one per route, so a route added later
    cannot escape it. The report runtime and manifest are behind it too: they
    are what a rendered report embeds, and a deployment without the static
    export offers no live tiles and no combined file.
    """
    if not settings.static_export.enabled:
        raise HTTPException(status_code=404, detail="Static export is disabled.")


serverless_endpoint_router = APIRouter(dependencies=[Depends(_require_static_export_enabled)])

_PRESIGN_EXPIRY_SECONDS = 24 * 3600
_TIER_COUNT_KEYS = ("live", "partial", "frozen", "omitted")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _enum_value(value: Any) -> Any:
    """Enum → its ``.value``; anything else (incl. ``None``) unchanged."""
    return getattr(value, "value", value)


def _size_estimate_payload(size: BundleSize | None) -> dict[str, Any] | None:
    """The preflight's size block, or ``None`` when nothing was sized.

    Every number is bytes so the caller never has to guess a unit; the two
    ceilings are echoed in MB because that is how they are configured, and a
    ceiling of 0 means that check is disabled. ``verdict`` is the thresholds
    already applied, so a modal does not re-derive them and cannot disagree with
    the producer that will run the build.

    ``estimated_data_bytes`` really is an estimate: the preflight prunes every
    frame but never serialises one, so its data figure is ``rows × columns × 2
    bytes × 4/3`` (RFC §8.1) rather than a measurement. ``runtime_bytes`` — the
    static runtime every bundle carries whatever its data — is exact, and on a
    small dashboard it is most of the total.

    ``verdict`` is therefore an advance warning, not a decision: it applies the
    same thresholds the build applies, to a number of a different kind. The
    density runs ~2x high on compressible frames, and neither figure counts the
    frozen payloads. A preflight whose *running* total crosses the hard ceiling
    does not return a verdict at all — it is refused outright (413), the same
    way the build is.
    """
    if size is None:
        return None
    return {
        "estimated_total_bytes": size.total_bytes,
        "estimated_data_bytes": size.data_bytes,
        "runtime_bytes": size.runtime_bytes,
        "soft_limit_mb": size.soft_limit_bytes // BYTES_PER_MB,
        "hard_limit_mb": size.hard_limit_bytes // BYTES_PER_MB,
        "verdict": size.verdict,
    }


def _external_s3_endpoint() -> str | None:
    """A browser-reachable S3 endpoint, or ``None`` when only the internal one exists.

    In server context ``settings.minio.endpoint_url`` resolves to the
    compose-internal ``http://minio:9000`` (``ServiceConfig.url``). A URL signed
    against that host is unreachable from a browser *and* looks like a working
    link, so we only presign when the deployment declares a public endpoint —
    ``public_url``, or a MinIO/S3 living outside the compose network.
    """
    minio = settings.minio
    if minio.public_url:
        return minio.public_url
    if minio.external_service:
        return minio.external_url
    return None


def _presigned_download_url(
    bucket: str | None,
    key: str | None,
    expires_in: int = _PRESIGN_EXPIRY_SECONDS,
    filename: str | None = None,
) -> str | None:
    """Best-effort presigned GET for an exported bundle (24h by default), else ``None``.

    Callers fall back to proxying the object through the API, which always
    works: the presigned URL is only an optimisation that lets the browser pull
    the artifact straight from object storage. ``filename`` makes the storage
    answer with an attachment of that name.
    """
    endpoint = _external_s3_endpoint()
    if not endpoint or not bucket or not key:
        return None
    try:
        client = boto3.client(
            "s3",
            aws_access_key_id=settings.minio.aws_access_key_id,
            aws_secret_access_key=settings.minio.aws_secret_access_key,
            endpoint_url=endpoint,
            verify=settings.minio.verify_tls,
        )
        params: dict[str, Any] = {"Bucket": bucket, "Key": key}
        if filename:
            params["ResponseContentDisposition"] = f'attachment; filename="{filename}"'
        return client.generate_presigned_url("get_object", Params=params, ExpiresIn=expires_in)
    except Exception as exc:
        logger.warning(f"Could not presign static export {bucket}/{key}: {exc}")
        return None


def _error_text(async_result: Any) -> str:
    """Best-effort failure message for a task the poll found in FAILURE state.

    ``AsyncResult.result`` is the exception instance when the API process can
    reconstruct it, but a worker-side exception class it cannot import arrives as
    a bare string or ``None``; fall back to the traceback's last line, then to the
    Celery state, so the poll never surfaces an empty error.
    """
    raw = getattr(async_result, "result", None)
    text = str(raw) if raw is not None else ""
    if not text.strip():
        traceback = (getattr(async_result, "traceback", None) or "").strip()
        if traceback:
            text = traceback.splitlines()[-1]
        else:
            text = f"task {str(getattr(async_result, 'state', 'failed')).lower()}"
    return text[:500]


def _assert_job_owner(doc: dict, current_user) -> None:
    """Raise 404 unless ``current_user`` owns the export job (admins bypass)."""
    if getattr(current_user, "is_admin", False):
        return
    if doc.get("user_id") != str(current_user.id):
        raise HTTPException(status_code=404, detail="Job not found")


def _load_job(job_id: str, current_user) -> dict:
    doc = static_exports_collection.find_one({"_id": job_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Job not found")
    _assert_job_owner(doc, current_user)
    return doc


def _resolve_job(doc: dict) -> dict:
    """Settle a pending job against its Celery result, persisting the verdict.

    Shared by the status and download routes so a job that finished between two
    polls is downloadable straight away.
    """
    if doc.get("status") in ("done", "failed"):
        return doc
    task_id = doc.get("celery_task_id")
    if not task_id:
        return doc

    async_result = AsyncResult(task_id, app=celery_app)
    if not async_result.ready():
        return doc

    completed_at = datetime.now(timezone.utc)
    if async_result.successful():
        update: dict[str, Any] = {
            "status": "done",
            "result": async_result.result,
            "completed_at": completed_at,
        }
    else:
        update = {
            "status": "failed",
            "error": _error_text(async_result),
            "completed_at": completed_at,
        }
    static_exports_collection.update_one({"_id": doc["_id"]}, {"$set": update})
    return {**doc, **update}


def _status_payload(doc: dict) -> dict[str, Any]:
    status = doc.get("status", "pending")
    if status not in ("done", "failed"):
        return {"job_id": doc["_id"], "status": "pending"}
    result = doc.get("result")
    if result:
        result = {
            **result,
            "download_url": _presigned_download_url(result.get("bucket"), result.get("s3_key")),
        }
    return {
        "job_id": doc["_id"],
        "status": status,
        "result": result,
        "error": doc.get("error"),
    }


def _compact_timestamp(built_at: Any) -> str:
    """``built_at`` (ISO) → ``YYYYMMDDTHHMMSSZ`` for the download filename."""
    try:
        parsed = datetime.fromisoformat(str(built_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.strftime("%Y%m%dT%H%M%SZ")


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


#: The Python runtime mode a build gets when the caller names none. The
#: preflight defaults to the SAME mode: a preflight run under ``auto`` reports
#: the tiles the runtime would serve as live, so a caller that preflights and
#: then builds with both defaults was promised live tiles the build froze
#: (code-mode figures the transpiler refuses, group comparisons). A caller that
#: wants the runtime's offer (the export modal) asks for ``auto`` explicitly.
DEFAULT_PYTHON_RUNTIME: Literal["auto", "on", "off"] = "off"

#: Data-reading preflights one API process runs at once. Each loads and prunes
#: every collection the bundle would carry (up to the size ceiling) and runs the
#: figure builder in an API thread, so they are counted; one past the limit is
#: a 429 the modal can retry, not a queue that holds memory.
PREFLIGHT_CONCURRENCY = 2
_preflight_slots = threading.BoundedSemaphore(PREFLIGHT_CONCURRENCY)


class _PreflightBusy(Exception):
    """Every data-reading preflight slot of this process is taken."""


def _run_preflight(
    dashboard_id: str, user: Any, python_runtime: str, request: Any = None
) -> tuple[Any, bool]:
    """``(ExportResult, bound)``: the binding preflight for whoever may export,
    the data-free plan for everyone else.

    The binding preflight reads data (see :func:`preflight_export_static`), and
    its only reader is the export modal, opened by whoever may export: a
    project owner, or a visitor of a project that offers its copies (#1480),
    who reads the preflight of the public build they would get (the owner's
    rights, no email), counted against their address like their exports.
    Anyone else (anonymous in public mode) gets the instant plan instead: the
    same rows, figures still ``provisional``, no size and no data read.
    """
    extra: dict[str, Any] = {}
    if export_denial(dashboard_id, user, "owner") is not None:
        visitor_owner = _visitor_export_owner(dashboard_id, user)
        if visitor_owner is None:
            result = export_static(
                dashboard_id, check=True, bind=False, user=user, python_runtime=python_runtime
            )
            return result, False
        if request is not None:
            _limit_visitor_exports(request, user)
        if is_internal_reader(user):
            # What its build ships (``dispatch_export_static``): no runtime.
            python_runtime = "off"
        user = ExportUser(id=visitor_owner, email="", is_admin=False, is_anonymous=False)
        extra["public"] = True
    if not _preflight_slots.acquire(blocking=False):
        raise _PreflightBusy()
    try:
        result = export_static(
            dashboard_id, check=True, user=user, python_runtime=python_runtime, **extra
        )
    finally:
        _preflight_slots.release()
    return result, True


def _limit_visitor_exports(request: Any, user: Any = None) -> None:
    """A visitor's exports and their previews, per address (guest accounts are
    made at will). Fail closed.

    An internal reader (#1526) is counted by the address it was admitted from
    (``internal_access.reader_rate_scope``), in a bucket of its own.
    """
    from depictio.api.v1.internal_access import reader_rate_scope

    reader_scope = reader_rate_scope(user)
    enforce_rate_limit(
        request,
        "internal_static_export" if reader_scope else "public_static_export",
        scope=reader_scope,
        max_calls=settings.static_export.public_export_per_ip_max,
        window_s=settings.static_export.public_export_window_s,
        fail_closed=True,
        detail="Too many exports from this address; try again in a few minutes.",
        unavailable_detail="Exports are temporarily unavailable; please retry in a moment.",
    )


@serverless_endpoint_router.get("/export-static/{dashboard_id}/preflight")
async def preflight_export_static(
    dashboard_id: str,
    request: Request,
    python_runtime: Literal["auto", "on", "off"] = DEFAULT_PYTHON_RUNTIME,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Per-component (and per-tab, per-link) tier table for a would-be static export.

    Covers the whole tab family the dashboard belongs to, because that is what a
    bundle carries: every tier row names its ``tab_id`` and ``tabs`` repeats the
    per-tab counts. The top-level ``counts`` stay family-wide.

    ``python_runtime`` defaults to what a build defaults to (``off``), so the
    tiers are the ones a build with the same defaults ships. Under ``auto`` the
    tiles the optional Python runtime would serve read ``live``, and
    ``python_runtime.without`` keeps what each of them ships without it.

    The FIGURE tiers are the real ones, not a plan: ``export_static``'s default
    preflight runs the export's own body — it loads and prunes the data
    collections and puts every figure through the bind-and-refill builder — and
    stops before it builds anything, so no figure row comes back
    ``provisional``. That costs data reads and a server-side figure build per
    unbound figure. A full export of the reference dashboards takes 5-15 s wall
    clock, most of it in the Celery computes this skips entirely (no compute, no
    frozen payload, no Parquet, no HTML), so expect a few seconds rather than a
    few milliseconds.

    Everything that is not a figure keeps its planned tier, and the build can
    still move one: a frozen payload that fails to compute drops to ``omitted``,
    and so does a Celery compute the build's wall-clock budget cannot cover —
    that one by policy, not by failure, so a dashboard with many computes can
    report ``frozen`` here and ship ``omitted``.

    ``size_estimate`` predicts how big the bundle would be and which side of the
    two ceilings it lands on (``ok`` / ``over_soft_limit`` / ``would_be_refused``
    — see :func:`_size_estimate_payload`), so the size can be shown before the
    build is paid for. It is an advance warning rather than the build's own
    decision: same ceilings, but applied to an estimate that runs high on
    compressible data. Crossing the hard ceiling *while loading* is a 413 here
    exactly as it is a refusal there — the ceiling bounds this path's memory
    too.

    Only a caller who may export (``owner`` on the project, the dispatch's own
    rule) gets that binding preflight, and at most ``PREFLIGHT_CONCURRENCY`` run
    at once per API process (429 past that). Any other *viewer* — anonymous in
    public mode — gets the data-free plan: the same rows, figures left
    ``provisional``, no ``size_estimate``, and nothing read but the documents.
    ``bound`` says which one answered. Writes nothing. ``export_static`` is
    synchronous and blocks on Mongo, S3 and plotly, so it runs in a worker
    thread rather than on the event loop.
    """
    try:
        result, bound = await anyio.to_thread.run_sync(
            functools.partial(_run_preflight, dashboard_id, current_user, python_runtime, request)
        )
    except _PreflightBusy:
        raise HTTPException(
            status_code=429,
            detail="Too many export previews are running; try again in a few seconds.",
            headers={"Retry-After": "5"},
        )
    except BundleTooLargeError as exc:
        # Not a 404: the dashboard exists and this caller may read it. Answering
        # "not found" for a dashboard whose data is simply too big to bundle
        # sends the reader looking for the wrong problem, and the message here
        # names the ceiling and the data collections that crossed it.
        logger.info(f"Static export preflight over the size ceiling for {dashboard_id}: {exc}")
        raise HTTPException(status_code=413, detail=str(exc))
    except ProducerAError as exc:
        logger.info(f"Static export preflight refused for {dashboard_id}: {exc}")
        raise HTTPException(status_code=404, detail="Dashboard not found or access denied")

    counts = dict.fromkeys(_TIER_COUNT_KEYS, 0)
    tiers = []
    for row in result.tier_rows:
        tier = _enum_value(row.tier)
        if tier in counts:
            counts[tier] += 1
        tiers.append(
            {
                "component_id": row.component_id,
                "title": row.title,
                "component_type": row.component_type,
                "tier": tier,
                "reason": _enum_value(row.reason),
                "detail": row.detail,
                "tab_id": row.tab_id,
                "provisional": row.provisional,
            }
        )

    tabs = [
        {
            "id": tab.id,
            "title": tab.title,
            "tab_order": tab.tab_order,
            "is_main_tab": tab.is_main_tab,
            "counts": {
                key: value
                for key, value in tier_counts(rows_for_tab(result.tier_rows, tab.id)).items()
                if key in _TIER_COUNT_KEYS
            },
        }
        for tab in result.tabs
    ]

    links = [
        {
            "link_id": row.link_id,
            "source": row.source,
            "target": row.target,
            "resolver": row.resolver,
            "tier": _enum_value(row.tier),
            "enabled": row.enabled,
            "entries": row.entries,
            "note": row.note,
        }
        for row in result.link_rows
    ]

    return {
        "dashboard_id": dashboard_id,
        "bound": bound,
        "tiers": tiers,
        "tabs": tabs,
        "links": links,
        "counts": counts,
        "size_estimate": _size_estimate_payload(result.size),
        # The optional Python runtime (Pyodide): which tiles it would make live
        # and what it adds to the file, so the modal can offer it with its size.
        "python_runtime": result.python,
        # Which collections, columns and rows the file would hold (#1480): what an
        # owner reviews before letting visitors download it. Empty when unbound.
        "collections": result.collections,
    }


@serverless_endpoint_router.get("/export-static/{dashboard_id}/can-export")
def can_export_static(
    dashboard_id: str,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, bool]:
    """Whether the dispatch below would accept this caller, for the UI's button.

    The same :func:`producer_a.export_denial` the dispatch and the build ask, so
    the button is enabled exactly when the export would be accepted (project
    owner), whoever owns the dashboard document. Reads two documents, no data.
    """
    if export_denial(dashboard_id, current_user, "owner") is None:
        return {"can_export": True}
    if _visitor_export_owner(dashboard_id, current_user) is not None:
        # A visitor of a project that offers its copies exports their view as
        # a public build.
        return {"can_export": True, "public": True}
    return {"can_export": False}


def _visitor_export_owner(dashboard_id: str, user: Any) -> Any:
    """The project owner a visitor's export is built as, or ``None`` when this
    caller may not export (#1480).

    A visitor of a public project whose copies are offered (the owner's choice,
    else the instance default) may export the view they have: the data are the
    project's public data, and the build is the public one (no email, no
    figure source beyond the Python runtime's, when they ask for it). An anonymous caller is everyone at once and keeps the
    ready copies; a guest account is a caller like any other.
    """
    if user is None:
        return None
    if is_internal_reader(user):
        return _internal_reader_export_owner(dashboard_id, user)
    if getattr(user, "is_anonymous", False):
        return None
    from depictio.serverless import public_bundle

    if not public_bundle.enabled():
        return None
    if export_denial(dashboard_id, user, "viewer") is not None:
        return None
    main_id = public_bundle.main_tab_id(dashboard_id)
    project = public_bundle.project_of(main_id) if main_id else None
    if not public_bundle.eligible(project):
        return None
    assert project is not None
    return public_bundle._owner_id(project)


def _internal_reader_export_owner(dashboard_id: str, user: Any) -> Any:
    """The project owner an internal reader's export is built as (#1526), or
    ``None`` when it may not export.

    Only where the instance lets internal readers take copies, and only of a
    project opted in to internal reading (``export_denial`` at viewer level
    already says so: the reader reads nothing else). The build is the public
    one, as a public visitor's: the owner's rights without their email, no
    figure source.
    """
    from depictio.api.v1.internal_access import exports_enabled
    from depictio.serverless import public_bundle

    if not exports_enabled():
        return None
    if export_denial(dashboard_id, user, "viewer") is not None:
        return None
    main_id = public_bundle.main_tab_id(dashboard_id)
    project = public_bundle.project_of(main_id) if main_id else None
    if not project or project.get(INTERNAL_READ_FLAG) is not True:
        return None
    return public_bundle._owner_id(project)


#: Only recent pending jobs count towards the queue cap. A build stuck long
#: past this is a worker problem, not queue pressure, and a TTL index (or a
#: retention prune) is expected to have settled the document by then.
_PENDING_GRACE = timedelta(minutes=15)


def _pending_builds() -> int:
    """Builds waiting or running on the whole instance, owner jobs and public
    bundle rebuilds alike.

    Both compete for the same Celery workers, so one cap covers both. Pending
    job documents older than the grace window are ignored: a document that old
    describes a lost or wedged build, not a queue the caller is competing with.
    The public-bundle counter lives behind a lazy import because that module is
    younger than this route; without it there are simply no rebuilds to count.
    """
    cutoff = datetime.now(timezone.utc) - _PENDING_GRACE
    pending = static_exports_collection.count_documents(
        {"status": "pending", "created_at": {"$gte": cutoff}}
    )
    try:
        from depictio.serverless.public_bundle import pending_count
    except ImportError:
        return pending
    return pending + pending_count()


@serverless_endpoint_router.post("/export-static/{dashboard_id}")
def dispatch_export_static(
    dashboard_id: str,
    request: Request,
    python_runtime: Literal["auto", "on", "off"] = DEFAULT_PYTHON_RUNTIME,
    body: ExportStaticRequest | None = None,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Enqueue a static-bundle build; poll ``/export-static/status/{job_id}``.

    Owner-gated (RFC §8 — a bundle is bulk data exfiltration), with one door for
    visitors: on a public project that offers its copies (#1480), a signed-in
    viewer (a guest account too) exports their view as a public build, limited
    per address as well, and never of pinned data. Denials return 404 rather
    than 403 so the endpoint cannot be used to enumerate dashboards.

    Two guards run before anything is enqueued. A per-user limit
    (``static_export.build_per_user_max`` per ``build_per_user_window_s``)
    bounds how many builds one owner can start in a burst; it is fail-closed,
    because a Redis outage is no reason to let builds through uncounted. An
    instance-wide cap (``static_export.queue_max_pending``) keeps the queue from
    growing past what its workers drain.

    An optional ``{"state": AnalysisState}`` body freezes the bundle's tiles on
    the exported view and makes it open on it; a state the runtime cannot
    reproduce is a 409 with the reason, before anything is enqueued. No body
    (or a ``null`` state) keeps the dashboard's own interactive defaults.
    """
    denial = export_denial(dashboard_id, current_user, "owner")
    visitor_owner = None
    if denial is not None:
        visitor_owner = _visitor_export_owner(dashboard_id, current_user)
        if visitor_owner is None:
            logger.info(f"Static export refused for {dashboard_id}: {denial}")
            raise HTTPException(status_code=404, detail="Dashboard not found or access denied")

    if is_internal_reader(current_user):
        # Its jobs are bound to its address *and* its browser session: without
        # one, two visitors behind one address would share their jobs.
        if not getattr(current_user, "has_session", False):
            raise HTTPException(
                status_code=400, detail="An internal export needs the viewer's session header."
            )
        # The public build carries no figure source; the Python runtime would.
        python_runtime = "off"

    state = body.state if body is not None else None
    if visitor_owner is not None and state is not None and state.pins.body():
        raise HTTPException(
            status_code=400,
            detail="A visitor's export is drawn from the live data: leave the version first.",
        )
    if state is not None:
        from depictio.serverless import report

        reason = report.ineligibility(state)
        if reason:
            logger.info(f"Static export refused for {dashboard_id}: {reason}")
            raise HTTPException(status_code=409, detail=reason)

    enforce_rate_limit(
        request,
        "static_export_build",
        max_calls=settings.static_export.build_per_user_max,
        window_s=settings.static_export.build_per_user_window_s,
        scope=f"user:{current_user.id}",
        fail_closed=True,
        detail="Too many exports started; try again in a few minutes.",
        unavailable_detail="Exports are temporarily unavailable; please retry in a moment.",
    )
    if visitor_owner is not None:
        # Guest accounts are made at will: an address gets its own limit too.
        _limit_visitor_exports(request, current_user)
    pending_builds = _pending_builds()
    if pending_builds >= settings.static_export.queue_max_pending:
        logger.warning(
            "Static export refused: queue full "
            f"({pending_builds} pending, cap {settings.static_export.queue_max_pending})."
        )
        raise HTTPException(
            status_code=429,
            detail="The export queue is full; try again in a few minutes.",
            headers={"Retry-After": "60"},
        )

    job_id = uuid4().hex
    static_exports_collection.insert_one(
        {
            "_id": job_id,
            "dashboard_id": str(dashboard_id),
            "user_id": str(current_user.id),
            "status": "pending",
            "created_at": datetime.now(timezone.utc),
            "celery_task_id": None,
        }
    )

    payload: dict[str, Any] = {
        "job_id": job_id,
        "dashboard_id": str(dashboard_id),
        "user": {
            "id": str(current_user.id),
            "email": getattr(current_user, "email", "") or "",
            "is_admin": bool(getattr(current_user, "is_admin", False)),
            "is_anonymous": bool(getattr(current_user, "is_anonymous", False)),
            "is_temporary": bool(getattr(current_user, "is_temporary", False)),
        },
        "python_runtime": python_runtime,
    }
    if visitor_owner is not None:
        # The public build: the owner's identity without their email, and no
        # figure source beyond what the Python runtime, if asked for, serves.
        payload["user"] = {
            "id": str(visitor_owner),
            "email": "",
            "is_admin": False,
            "is_anonymous": False,
        }
        payload["public"] = True
    if state is not None:
        payload["state"] = state.model_dump(mode="json")
    async_result = export_static_bundle_task.apply_async(args=[payload])
    static_exports_collection.update_one(
        {"_id": job_id}, {"$set": {"celery_task_id": async_result.id}}
    )
    logger.info(
        f"Static export dispatched: job_id={job_id} dashboard={dashboard_id} "
        f"task_id={async_result.id}"
    )
    return {"job_id": job_id, "status": "pending"}


@serverless_endpoint_router.get("/export-static/status/{job_id}")
def poll_export_static(
    job_id: str,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Status of one export job — ``pending``, ``done`` (with result) or ``failed``."""
    return _status_payload(_resolve_job(_load_job(job_id, current_user)))


@serverless_endpoint_router.get("/export-static/download/{job_id}")
def download_export_static(
    job_id: str,
    current_user=Depends(get_user_or_anonymous),
):
    """Stream the finished bundle through the API.

    The proxy (rather than a redirect) is what makes downloads work on the common
    deployment where MinIO is only reachable inside the compose network.
    """
    doc = _resolve_job(_load_job(job_id, current_user))
    result = doc.get("result") or {}
    if doc.get("status") != "done" or not result.get("s3_key"):
        raise HTTPException(status_code=409, detail="Export not ready")

    bucket = result.get("bucket") or settings.minio.bucket
    key = result["s3_key"]
    try:
        response = s3_client.get_object(Bucket=bucket, Key=key)
    except Exception as exc:
        logger.error(f"Static export artifact unreadable ({bucket}/{key}): {exc}")
        raise HTTPException(status_code=404, detail="Export artifact not found")

    def iterfile():
        for chunk in response["Body"].iter_chunks(chunk_size=8192):
            yield chunk

    filename = (
        f"depictio-dashboard-{doc.get('dashboard_id')}-"
        f"{_compact_timestamp(result.get('built_at'))}.html"
    )
    return StreamingResponse(
        iterfile(),
        media_type="text/html",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# The report host of the static runtime (depictio/serverless/report.py)
# ---------------------------------------------------------------------------


@serverless_endpoint_router.get("/report-runtime")
def get_report_runtime(
    addons: str = "",
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """The static runtime, for a reader rendering an exported ``.qmd`` themselves.

    ``{"js", "css", "addons": {name: markup}}``: the runtime's script and
    stylesheet (``dist-static/combined-runtime.{js,css}``) and the add-ons a
    manifest names (``addons=3dmol``). Code, not data — but served to signed-in
    callers only, like every other route here. 503 when this deployment has not
    built it.
    """
    from depictio.serverless import combined
    from depictio.serverless.addons import addon_markup

    if not current_user or not getattr(current_user, "id", None):
        raise HTTPException(status_code=401, detail="Sign in to fetch the report runtime.")
    try:
        assets = combined.runtime_assets()
    except combined.RuntimeUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    # Pyodide is assembled from the manifest's package list at export time; a
    # reader's render does not get it from here.
    names = [n.strip() for n in addons.split(",") if n.strip() and n.strip() != "pyodide"]
    markup = addon_markup([{"name": n} for n in names], skip_missing=True)
    return {"js": assets.js, "css": assets.css, "addons": markup}


#: What a failed manifest job answers, by the exception the worker raised.
#: ``VersionPinsError`` (a stale or foreign version id in the state's pins)
#: must sit before its parent class: the match is by exact name, and a pinned
#: read that cannot be honoured is a caller error (400, the same detail the
#: render endpoints answer), not a "dashboard not found".
_MANIFEST_REFUSALS: tuple[tuple[str, int], ...] = (
    ("ReportRuntimeRefused", 409),
    ("BundleTooLargeError", 413),
    ("VersionPinsError", 400),
    ("ProducerAError", 404),
)


@serverless_endpoint_router.post("/report-manifest/{dashboard_id}", status_code=202)
def post_report_manifest(
    dashboard_id: str,
    request: NotebookExportRequest,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Start building producer A's manifest of the dashboard's family, opening on
    ``request.state``; poll ``/report-manifest/job/{job_id}``.

    The manifest a static export would bundle — same producer, same owner gate
    (404 on a denial, as ``/export-static``), same size ceilings (413) — with
    ``initial_filters`` set to the state's filters. A pinned state ships the
    pinned version's data and definitions, named in the manifest's
    ``pinned_version``. 409 for a state the in-page runtime cannot reproduce
    (selection groups): the report then keeps every tile's own output. As long
    as a static export's build (it runs the same computes), so it runs on a
    worker, like the build.
    """
    from depictio.api.celery_app import build_report_manifest_job
    from depictio.serverless import report

    if not current_user or not getattr(current_user, "id", None):
        raise HTTPException(status_code=401, detail="Sign in to build a report's manifest.")
    if request.state is None:
        # The export falls back to the report layer's state; the runtime's
        # manifest has no such fallback — it opens on exactly one state.
        raise HTTPException(status_code=422, detail="The state to open the runtime on is required.")
    reason = report.ineligibility(request.state)
    if reason:
        raise HTTPException(status_code=409, detail=reason)
    if export_denial(dashboard_id, current_user, required="owner"):
        raise HTTPException(status_code=404, detail="Dashboard not found or access denied")

    job_id = uuid4().hex
    build_report_manifest_job.apply_async(
        kwargs={
            "job_id": job_id,
            "runtime": {
                "dashboard_id": str(dashboard_id),
                "state": request.state.model_dump(mode="json"),
                "user": report.user_payload(current_user),
            },
        },
        task_id=job_id,
    )
    return {"job_id": job_id, "status": "queued"}


@serverless_endpoint_router.get("/report-manifest/job/{job_id}")
def poll_report_manifest(
    job_id: str,
    current_user=Depends(get_user_or_anonymous),
):
    """A manifest job: ``{"status": "queued"|"running"}`` while it builds, then
    ``{"status": "ready", "manifest": {...}}``. A refusal is the status the
    synchronous route would have answered (404, 409, 413). Only the caller
    who started the job reads it."""
    from depictio.api.v1.services.notebook_export import store

    result = AsyncResult(job_id, app=celery_app)
    payload = result.result if isinstance(result.result, dict) else {}
    owner = str(payload.get("user_id") or "")
    if owner and owner != str(getattr(current_user, "id", "")):
        raise HTTPException(status_code=404, detail="Job not found")
    if result.failed():
        error = result.result
        name = type(error).__name__
        for refused, status in _MANIFEST_REFUSALS:
            if name == refused:
                detail = (
                    "Dashboard not found or access denied" if status == 404 else str(error)[:500]
                )
                raise HTTPException(status_code=status, detail=detail)
        raise HTTPException(status_code=500, detail=_error_text(result))
    if not result.successful():
        return {"job_id": job_id, "status": "running" if result.state == "PROGRESS" else "queued"}
    if not owner:
        raise HTTPException(status_code=404, detail="Job not found")
    try:
        manifest = store.get(str(payload["key"]))
    except Exception as exc:  # noqa: BLE001 - a missing object is a gone manifest
        raise HTTPException(status_code=404, detail="The manifest is no longer stored.") from exc
    # The stored JSON goes out as it is: a manifest runs to tens of MB.
    head = {"job_id": job_id, "status": "ready"}
    return Response(
        content=json.dumps(head)[:-1].encode() + b',"manifest":' + manifest + b"}",
        media_type="application/json",
    )
