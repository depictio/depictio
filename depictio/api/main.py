"""
Depictio FastAPI Application.

Main application entry point with middleware, routing, and error handling.
"""

import logging
import os
import re
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.security_headers import SECURITY_HEADERS
from depictio.api.v1.endpoints.routers import router
from depictio.api.v1.json_response import CustomJSONResponse
from depictio.api.v1.remote_fetch import RemoteFetchFailed, RemoteURLRejected
from depictio.api.v1.services.lifespan import lifespan
from depictio.base_path import StripBase, rebase_index
from depictio.models.s3_access import S3AccessError
from depictio.version import get_api_version, get_version


# Custom filter to mask tokens in Uvicorn access logs
class TokenMaskingFilter(logging.Filter):
    """Filter that masks sensitive tokens in log messages."""

    TOKEN_PATTERN = re.compile(r"(token|access_token|refresh_token)=([^&\s\"]+)")

    def filter(self, record: logging.LogRecord) -> bool:
        """Mask tokens in the log message."""
        if hasattr(record, "msg") and record.msg:
            record.msg = self.TOKEN_PATTERN.sub(r"\1=***", str(record.msg))
        if hasattr(record, "args") and record.args:
            masked_args = []
            for arg in record.args:
                if isinstance(arg, str):
                    masked_args.append(self.TOKEN_PATTERN.sub(r"\1=***", arg))
                else:
                    masked_args.append(arg)
            record.args = tuple(masked_args)
        return True


# Apply token masking filter to uvicorn access logger
uvicorn_access_logger = logging.getLogger("uvicorn.access")
uvicorn_access_logger.addFilter(TokenMaskingFilter())

# Check if in development mode
dev_mode = os.environ.get("DEPICTIO_DEV_MODE", "false").lower() == "true"


# OpenAPI tag metadata — clarifies which endpoint groups are operator/admin
# surfaces rather than part of the user-facing client API. These groups are not
# called by the React frontend or the CLI; they exist for monitoring, ops
# tooling, and feature-gated subsystems.
_OPENAPI_TAGS: list[dict[str, Any]] = [
    {
        "name": "Celery",
        "description": (
            "Admin/ops: Celery worker health and task stats. Not called by the "
            "frontend or CLI — intended for monitoring/diagnostics."
        ),
    },
    {
        "name": "Monitoring",
        "description": (
            "Admin-only 'Log & Task' monitoring: Celery task history, CLI ingestion "
            "runs, recent application logs, and worker health. Feature-gated by "
            "DEPICTIO_MONITORING_ENABLED; hidden in public/demo mode."
        ),
    },
    {
        "name": "Usage statistics",
        "description": (
            "Internal usage stats (logins, visitors, content) per week/month/year. "
            "GET /analytics/usage takes an admin token or X-Api-Key. "
            "DEPICTIO_USAGE_STATS_ENABLED (on by default)."
        ),
    },
    {
        "name": "Real-time Events",
        "description": (
            "WebSocket event stream plus an admin status endpoint. Feature-gated by "
            "DEPICTIO_EVENTS_ENABLED."
        ),
    },
    {
        "name": "Utils",
        "description": (
            "Mixed: public server status/health plus admin-only ops endpoints "
            "(orphaned-S3 cleanup, infrastructure diagnostics, screenshots). The "
            "destructive dev helpers require DEPICTIO_ENABLE_DEV_ENDPOINTS."
        ),
    },
]


# Create FastAPI application
app = FastAPI(
    title="Depictio API",
    version=get_version(),
    debug=dev_mode,
    lifespan=lifespan,
    default_response_class=CustomJSONResponse,
    openapi_tags=_OPENAPI_TAGS,
)

_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Security-headers middleware
#
# Applied before route handlers so every response (including streamed file
# responses and CORS preflights) carries the same set of conservative
# defaults. The viewer SPA also sets equivalents at the nginx edge — these
# are a defence-in-depth fallback for direct backend-port access.
# ---------------------------------------------------------------------------
# The policy itself lives in `depictio.api.v1.configs.security_headers` so a
# route can derive a nonce-bearing variant without importing this module (which
# imports every router). Re-exported here under its historical name.
_SECURITY_HEADERS = SECURITY_HEADERS


# Component-embed HTML is the one response that must escape the baseline above:
# it is meant to be framed cross-origin, and `X-Frame-Options: SAMEORIGIN` has no
# "allow these origins" form, so it cannot be loosened — only omitted. `setdefault`
# lets a handler override a header but never remove one, so the exemption has to
# live here. The embed handler sets its own CSP (with explicit frame-ancestors and
# per-script hashes); see services/export/embed.py::build_embed_csp.
_EMBED_PATH_RE = re.compile(r"^/depictio/api/v\d+/export/")

_EMBED_OWNED_HEADERS = ("X-Frame-Options", "Content-Security-Policy")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach baseline security headers to every API response."""

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        # Scoped to HTML so the JSON export format keeps the strict defaults.
        embed_html = bool(_EMBED_PATH_RE.match(request.url.path)) and response.headers.get(
            "content-type", ""
        ).startswith("text/html")
        for header, value in _SECURITY_HEADERS.items():
            if embed_html and header in _EMBED_OWNED_HEADERS:
                continue
            response.headers.setdefault(header, value)
        # HSTS only meaningful behind TLS; relying on X-Forwarded-Proto from
        # the nginx viewer / ingress to avoid emitting it on plain-HTTP dev.
        if request.headers.get("x-forwarded-proto", "").lower() == "https":
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response


app.add_middleware(cast(Any, SecurityHeadersMiddleware))

# Compress large JSON payloads (figure/table data can be tens of MB before
# downsampling lands). compresslevel=5 balances CPU vs ratio; minimum_size skips
# tiny responses where framing overhead outweighs the gain.
app.add_middleware(cast(Any, GZipMiddleware), minimum_size=1024, compresslevel=5)


# ---------------------------------------------------------------------------
# CORS — strict allowlist, no wildcard credentials.
#
# Browsers reject ``Access-Control-Allow-Origin: *`` whenever the request is
# credentialed; the previous ``allow_origins=["*"], allow_credentials=True``
# combination was both browser-rejected today and a CSRF amplifier the moment
# anyone "fixed" it by reflecting the Origin header. The allowlist is loaded
# from DEPICTIO_FASTAPI_CORS_ALLOWED_ORIGINS — empty means no cross-origin
# browser traffic, which is the safe default when the viewer SPA is served
# same-origin via nginx.
# ---------------------------------------------------------------------------
_cors_origins: list[str] = list(settings.fastapi.cors_allowed_origins)  # type: ignore[arg-type]
if "*" in _cors_origins and settings.fastapi.cors_allow_credentials:
    raise RuntimeError(
        "DEPICTIO_FASTAPI_CORS_ALLOWED_ORIGINS contains '*' while "
        "DEPICTIO_FASTAPI_CORS_ALLOW_CREDENTIALS is true. Browsers reject this "
        "combination and reflecting Origin opens a CSRF hole — list explicit "
        "origins (e.g. https://app.example.com) instead."
    )

app.add_middleware(
    cast(Any, CORSMiddleware),
    allow_origins=_cors_origins,
    allow_credentials=settings.fastapi.cors_allow_credentials and bool(_cors_origins),
    allow_methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    # Range + the exposed headers let a genome browser on another origin (dev
    # server, split viewer/API hosts) read track files by byte range.
    allow_headers=["Authorization", "Content-Type", "X-Requested-With", "Range"],
    expose_headers=["Content-Range", "Accept-Ranges", "Content-Length"],
    max_age=600,
)
if not _cors_origins:
    _logger.info(
        "CORS allowlist is empty — cross-origin browser requests are disabled. "
        "Set DEPICTIO_FASTAPI_CORS_ALLOWED_ORIGINS to allow specific origins."
    )


class EmbedPreflightMiddleware(BaseHTTPMiddleware):
    """Answer CORS preflights for the export routes from the *embed* allowlist.

    ``CORSMiddleware`` above reads ``DEPICTIO_FASTAPI_CORS_ALLOWED_ORIGINS``, is
    credentialed, and is empty by default, so it answers 400 to a preflight from an
    origin that is allow-listed only for embedding. Embeds deliberately use a
    separate, uncredentialed allowlist
    (``DEPICTIO_FASTAPI_EMBED_ALLOWED_ORIGINS``), and preflights never reach a
    route handler, so this is the only place that grant can be applied.

    Concretely, it is what makes a conditional GET work: ``If-None-Match`` is not
    CORS-safelisted, so revalidating against the ETag every export already returns
    is preflighted. Without this the ETag is served, exposed, and unusable.

    Registered *after* ``CORSMiddleware`` because Starlette runs the most recently
    added middleware outermost — this must see OPTIONS first. Anything it does not
    recognise as an allow-listed embed preflight falls through to the global policy
    untouched.
    """

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        if _EMBED_PATH_RE.match(request.url.path):
            from depictio.api.v1.services.export.cors import preflight_response

            handled = preflight_response(request)
            if handled is not None:
                return handled
        return await call_next(request)


app.add_middleware(cast(Any, EmbedPreflightMiddleware))


# Single-user mode signs everyone in as the admin: say so in the log as soon
# as a request arrives for an address other than this machine.
if settings.auth.is_single_user_mode:
    from depictio.api.v1.single_user_exposure import SingleUserExposureWarning

    app.add_middleware(cast(Any, SingleUserExposureWarning))


# Behind a path-prefix proxy. Added last, so it is outermost: every other
# middleware and route sees the path without the prefix.
if settings.fastapi.base_path:
    app.add_middleware(cast(Any, StripBase), base=settings.fastapi.base_path)


# The failure limit still lets through thousands of guesses a day, so a short
# public access code can be found by trying. Say so (never the code itself).
# Logged as an error: the default log level (ERROR) would hide a warning.
from depictio.api.v1.configs.logging_init import logger as _depictio_logger  # noqa: E402

_PUBLIC_ACCESS_CODE_MIN_LENGTH = 12
if settings.auth.is_public_access_code_required:
    _code = settings.auth.public_access_code
    if _code is not None and len(_code.get_secret_value()) < _PUBLIC_ACCESS_CODE_MIN_LENGTH:
        _depictio_logger.error(
            f"Security: DEPICTIO_AUTH_PUBLIC_ACCESS_CODE is shorter than "
            f"{_PUBLIC_ACCESS_CODE_MIN_LENGTH} characters, which makes it guessable. "
            "Use a longer one, e.g. `openssl rand -base64 12`."
        )


# Local folders are a single-user feature: on a shared server, reading the
# server's own disk for whoever asks is never right, so the roots are ignored.
if settings.local_data.root_list and not settings.auth.is_single_user_mode:
    _logger.warning(
        "DEPICTIO_LOCAL_DATA_ROOTS is set but single-user mode is off, so local folders "
        "stay disabled. Set DEPICTIO_AUTH_SINGLE_USER_MODE=true (as `depictio local` "
        "does) or unset DEPICTIO_LOCAL_DATA_ROOTS."
    )

# Include API router with versioned prefix
api_version = get_api_version()
api_prefix = f"/depictio/api/{api_version}"
app.include_router(router, prefix=api_prefix)


# ---------------------------------------------------------------------------
# React viewer SPA — served at /dashboard/{id} alongside the API.
#
# Built artifact lives at depictio/viewer/dist/ (produced by `npm run build`
# in that directory). FastAPI serves the static bundle and falls back to
# index.html for unknown paths so client-side routing works.
#
# If the bundle isn't built yet, the mount is skipped and a friendly 404 is
# returned. Rebuild with `cd depictio/viewer && npm install && npm run build`.
# ---------------------------------------------------------------------------
_VIEWER_DIST = Path(__file__).resolve().parent.parent / "viewer" / "dist"
_VIEWER_ASSETS = _VIEWER_DIST / "assets"
_VIEWER_INDEX = _VIEWER_DIST / "index.html"

# Dashboard screenshots — written by the auto-screenshot job and served back
# as /static/screenshots/{id}_{light|dark}.png. The path is the canonical
# screenshot output for both the worker (Playwright writes here) and the
# React viewer (reads via this mount).
_SCREENSHOTS_DIR = settings.performance.screenshots_path
_SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
app.mount(
    "/static/screenshots",
    StaticFiles(directory=str(_SCREENSHOTS_DIR)),
    name="dashboard-screenshots",
)

# Dashboard logos — legacy mount. Uploads now go to MongoDB
# (services/branding.py) and are served by /dashboards/logo/{id}; this stays so
# that `logo_url`s written before that move still resolve on deployments where
# the files happen to have survived. Removable once no stored URL points here.
_DASHBOARD_LOGOS_DIR = Path(__file__).resolve().parent / "static" / "dashboard_logos"
_DASHBOARD_LOGOS_DIR.mkdir(parents=True, exist_ok=True)
app.mount(
    "/static/dashboard_logos",
    StaticFiles(directory=str(_DASHBOARD_LOGOS_DIR)),
    name="dashboard-logos",
)

# Instance branding logos — legacy mount, same story as the dashboard logos
# above: uploads live in MongoDB and are served by /utils/branding/logo/{variant}.
_BRANDING_DIR = Path(__file__).resolve().parent / "static" / "branding"
_BRANDING_DIR.mkdir(parents=True, exist_ok=True)
app.mount(
    "/static/branding",
    StaticFiles(directory=str(_BRANDING_DIR)),
    name="instance-branding",
)

# Workflow logos / icons referenced by the React viewer as ``/assets/images/...``.
# Relocated out of the deleted depictio/dash/assets/ tree.
_STATIC_ASSETS_DIR = Path(__file__).resolve().parent / "static_assets"
if _STATIC_ASSETS_DIR.is_dir():
    app.mount(
        "/assets",
        StaticFiles(directory=str(_STATIC_ASSETS_DIR)),
        name="static-assets",
    )
# Require both index.html and assets/ — `dist/` alone may exist as an empty
# leftover from an interrupted build and would crash StaticFiles at startup.
if _VIEWER_DIST.is_dir() and _VIEWER_ASSETS.is_dir() and _VIEWER_INDEX.is_file():
    # /dashboard/assets/... → static bundle assets
    app.mount(
        "/dashboard/assets",
        StaticFiles(directory=str(_VIEWER_ASSETS)),
        name="viewer-assets",
    )
    # /dashboard/logos/... → SPA public/ assets (logos, etc.). Mounted
    # only when the directory exists so the SPA still serves when public/ is
    # absent (e.g. older build).
    _viewer_logos = _VIEWER_DIST / "logos"
    if _viewer_logos.is_dir():
        app.mount(
            "/dashboard/logos",
            StaticFiles(directory=str(_viewer_logos)),
            name="viewer-logos",
        )

    # index.html must NEVER be cached: it embeds hashed asset filenames
    # (`index-XXX.js`) that change on every rebuild. A cached index.html points
    # at chunks that no longer exist, breaking dynamic imports like
    # `FigureCodeMode-*.js` with "Failed to fetch dynamically imported module".
    # The hashed assets themselves stay default-cacheable since they're
    # content-addressed — only the entry HTML needs to be revalidated.
    _SPA_INDEX_HEADERS = {"Cache-Control": "no-cache, no-store, must-revalidate"}

    def _spa_index() -> Response:
        index = _VIEWER_DIST / "index.html"
        base = settings.fastapi.base_path
        if not base:
            return FileResponse(index, headers=_SPA_INDEX_HEADERS)
        # Read each time: a rebuild of the viewer changes the hashed asset names.
        return HTMLResponse(rebase_index(index.read_text(), base), headers=_SPA_INDEX_HEADERS)

    # Favicon must be registered BEFORE the catch-all SPA route, otherwise
    # the path segment matches `{_dashboard_id:path}` and returns index.html.
    _viewer_favicon = _VIEWER_DIST / "favicon.svg"
    if _viewer_favicon.is_file():

        @app.get("/dashboard/favicon.svg")
        async def _serve_viewer_favicon() -> FileResponse:
            return FileResponse(_viewer_favicon, media_type="image/svg+xml")

    @app.get("/dashboard/{_dashboard_id:path}")
    async def _serve_viewer_spa(_dashboard_id: str) -> Response:
        """Serve the React viewer SPA. All sub-paths fall through to index.html
        so React's client-side router handles the dashboard ID segment."""
        return _spa_index()

    @app.get("/embed/{_rest:path}")
    async def _serve_embed_spa(_rest: str) -> Response:
        """Serve the SPA for the single-component embed route
        (`/embed/{dashboard_id}/{component_index}`), used by headless figure
        extraction and by `depictio.notebook`."""
        return _spa_index()

    @app.get("/dashboard-edit/{_dashboard_id:path}")
    async def _serve_editor_spa(_dashboard_id: str) -> Response:
        """Serve the React editor SPA. Same bundle as the viewer; the SPA's
        boot routing inspects window.location.pathname to render EditorApp.
        Asset paths in index.html still resolve via /dashboard/assets/."""
        return _spa_index()

    @app.get("/dashboard-report/{_dashboard_id:path}")
    async def _serve_report_spa(_dashboard_id: str) -> Response:
        """Serve the SPA for the report editor page (`/dashboard-report/{id}`).
        Same bundle as the viewer; the SPA's boot routing inspects
        window.location.pathname to render the report editor. Asset paths in
        index.html still resolve via /dashboard/assets/."""
        return _spa_index()

    # /auth and /auth/* (incl. the legacy /auth/google/callback) → same React bundle. The SPA's boot
    # routing detects /auth and renders <AuthApp/>. Replaces the Dash /auth
    # page; Dash now redirects users straight here for sign-in.
    @app.get("/auth")
    async def _serve_auth_spa_root() -> Response:
        return _spa_index()

    @app.get("/auth/{_auth_path:path}")
    async def _serve_auth_spa(_auth_path: str) -> Response:
        return _spa_index()

    # /dashboards → React management page (replaces the Dash /dashboards
    # listing). Same bundle as the viewer; main.tsx detects the path prefix
    # and renders <DashboardsApp/>. Asset paths in index.html still resolve
    # via /dashboard/assets/ because Vite stamps them with that base.
    @app.get("/dashboards")
    async def _serve_dashboards_spa_root() -> Response:
        return _spa_index()

    @app.get("/dashboards/{_path:path}")
    async def _serve_dashboards_spa(_path: str) -> Response:
        return _spa_index()

    # /about and /admin → same React bundle. main.tsx detects the
    # pathname prefix and renders <AboutApp/> or <AdminApp/>. Coexists with
    # the Dash /about and /admin pages until the sidebar is flipped.
    @app.get("/about")
    async def _serve_about_spa_root() -> Response:
        return _spa_index()

    @app.get("/about/{_path:path}")
    async def _serve_about_spa(_path: str) -> Response:
        return _spa_index()

    @app.get("/admin")
    async def _serve_admin_spa_root() -> Response:
        return _spa_index()

    @app.get("/admin/{_path:path}")
    async def _serve_admin_spa(_path: str) -> Response:
        return _spa_index()

    # /projects → React projects management page (replaces the Dash
    # /projects listing + multi-step create modal + project/{id}/data detail).
    # Same bundle as the viewer; main.tsx detects the path prefix and renders
    # <ProjectsApp/>. Sub-paths (/projects/{id}, /projects/{id}/permissions)
    # all fall through to index.html so the React app can route internally.
    @app.get("/projects")
    async def _serve_projects_spa_root() -> Response:
        return _spa_index()

    @app.get("/projects/{_path:path}")
    async def _serve_projects_spa(_path: str) -> Response:
        return _spa_index()

    # /profile and /cli-agents → React-based replacements for the
    # Dash /profile and /cli_configs management pages. Same SPA bundle;
    # main.tsx detects the path prefix and renders <ProfileApp/>. /cli-agents is
    # served the same way and redirects client-side to /profile#cli-agents.
    # Coexists with the Dash routes during rollout.
    @app.get("/profile")
    async def _serve_profile_spa_root() -> Response:
        return _spa_index()

    @app.get("/profile/{_path:path}")
    async def _serve_profile_spa(_path: str) -> Response:
        return _spa_index()

    # /activity → React Activity page (tasks, ingestion runs and sends of the
    # projects the reader can access). Same SPA bundle; main.tsx renders
    # <ActivityApp/>.
    @app.get("/activity")
    async def _serve_activity_spa_root() -> Response:
        return _spa_index()

    @app.get("/activity/{_path:path}")
    async def _serve_activity_spa(_path: str) -> Response:
        return _spa_index()

    # /groups → React groups page (my-groups list + group-admin management).
    # Same SPA bundle; main.tsx detects the path prefix and renders
    # <GroupsApp/>.
    @app.get("/groups")
    async def _serve_groups_spa_root() -> Response:
        return _spa_index()

    @app.get("/groups/{_path:path}")
    async def _serve_groups_spa(_path: str) -> Response:
        return _spa_index()

    @app.get("/cli-agents")
    async def _serve_cli_agents_spa_root() -> Response:
        return _spa_index()

    @app.get("/cli-agents/{_path:path}")
    async def _serve_cli_agents_spa(_path: str) -> Response:
        return _spa_index()
else:
    logger = logging.getLogger(__name__)
    logger.warning(
        "⚠️  React viewer bundle not built at %s (missing index.html or "
        "assets/) — /dashboard/ and /dashboard-edit/ routes will "
        "404 until it is built: `pnpm install` at the repository root, then "
        "`pnpm run build` in depictio/viewer (`depictio local up` does both).",
        _VIEWER_DIST,
    )


@app.get("/", include_in_schema=False)
async def _redirect_root() -> RedirectResponse:
    """Bare root → React management landing page. The SPA's useCurrentUser
    hook handles the anonymous case by routing to /auth, so this single
    server-side redirect serves both signed-in and signed-out visitors and
    makes the sidebar logo's `href="/"` work as a "go home" affordance."""
    return RedirectResponse(f"{settings.fastapi.base_path}/dashboards", status_code=307)


@app.get("/health")
async def health_check() -> dict[str, str]:
    """Health check endpoint for monitoring and readiness probes."""
    return {"status": "healthy", "version": get_version()}


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    _request: object, exc: RequestValidationError
) -> JSONResponse:
    """Handle request validation errors with formatted error details.

    The rejected input is left out of each error: for a missing field it is
    the whole body, storage secrets included, and the caller sent it anyway.
    """
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                str({key: value for key, value in error.items() if key != "input"})
                for error in exc.errors()
            ]
        },
    )


@app.exception_handler(S3AccessError)
async def s3_access_exception_handler(_request: object, exc: S3AccessError) -> JSONResponse:
    """S3 reads refused by the configuration, or failed at the store.

    ``detail`` is the sanitized message (kind, bucket and prefix, never the
    instance endpoint, keys or request ids) and ``code`` lets the viewer tell
    a refusal from a denial or an outage: ``s3_refused`` and the access
    errors are 422, a wrong region or an unreachable store 502.
    """
    return JSONResponse(
        status_code=exc.status_code, content={"detail": exc.detail, "code": exc.code}
    )


@app.exception_handler(RemoteURLRejected)
async def remote_url_exception_handler(_request: object, exc: RemoteURLRejected) -> JSONResponse:
    """User-supplied URLs the fetch gateway refused, or could not fetch.

    What reaches here is raised past a route by the remote reads the API runs
    in-process (``create_from_url``, the scan and process helpers). ``detail``
    is the gateway's message, written to be shown to clients. ``code`` is
    ``remote_url_rejected`` (400) for a refusal by scheme, host, address range
    or allow/deny list, and ``remote_fetch_failed`` (502) for a URL that passed
    the checks but answered with an error or not at all.
    """
    if isinstance(exc, RemoteFetchFailed):
        status_code, code = 502, "remote_fetch_failed"
    else:
        status_code, code = 400, "remote_url_rejected"
    return JSONResponse(status_code=status_code, content={"detail": str(exc), "code": code})
