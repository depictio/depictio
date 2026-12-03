"""``depictio project-builder <dir>``: the builder on one folder, without a server.

A fresh FastAPI app, never ``depictio.api.main`` (which needs MongoDB, Redis
and S3). It serves the main viewer bundle (``viewer/dist``, shipped in the
wheel) with a ``depictio-mode`` meta tag that tells the SPA to boot straight
into the Project Builder with no sign-in, and the builder routes at the same
paths as the main API, so the SPA's client is the same in both. On top:

- ``GET  /context``: the folder served, where ``project.yaml`` will be written, and the
  folder the builder was launched from (paths are shown relative to it);
- ``POST /plan``: what the template would ingest (a dry-run ``FromRunReport``);
- ``POST /write``: write the project file (real locations) for
  ``depictio ingest --project-config-path``; ``{"kind": "template"}`` writes the
  ad-hoc ``template.yaml`` for ``--template`` instead;
- ``POST /write_manifest``: write a generated track manifest next to it;
- ``POST /depictio/api/v1/projects/run_file_preview``: the run-folder dialog's
  file preview, for that folder only.

Every request names the folder it reads, and anything but the served one is
refused. The server binds 127.0.0.1 by default and refuses a request whose
``Host`` is not a loopback name (DNS rebinding), unless started on another host
or behind a proxy (``base_url``): the check guards against a browser on the same
machine, and behind a remote proxy the browser is elsewhere and the server is
reachable only through the proxy, which authenticates.

Behind a sub-path reverse proxy (JupyterHub's ``/user/<u>/proxy/<port>/``),
``base_url`` prefixes the absolute paths of the bundle (``/dashboard/...``,
``/depictio/api...``) in ``index.html`` and in the JS/CSS it serves, and is
stripped from incoming paths when the proxy did not do it.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.types import ASGIApp, Receive, Scope, Send

from depictio.cli.cli.utils.data_root import LocalDataRoot
from depictio.cli.cli.utils.file_preview import (
    MAX_PREVIEW_COLUMNS,
    RunFilePreview,
    preview_root_file,
)
from depictio.models.local_access import LocalPathRefused
from depictio.project_builder.bundle import (
    PROJECT_FILE,
    default_out_dir,
    nearest_existing,
    project_ingest_command,
    project_watch_command,
    write_bundle,
    write_manifest,
    write_project,
)
from depictio.project_builder.errors import BuilderRefused
from depictio.project_builder.plan import plan_inline
from depictio.project_builder.roots import standalone_root
from depictio.project_builder.routes import (
    BUILDER_PREFIX,
    RootSpec,
    build_builder_router,
    run_refusable,
)
from depictio.project_builder.validate import validate_inline_template

MODE_META = '<meta name="depictio-mode" content="project-builder">'
NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate"}
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_PORT = 8129


class PlanBody(BaseModel):
    template: dict[str, Any]
    project_name: str | None = None


class WriteBody(BaseModel):
    template: dict[str, Any]
    overwrite: bool = False
    kind: Literal["project", "template"] = "project"


class WriteManifestBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    tsv: str
    overwrite: bool = False


class FilePreviewBody(BaseModel):
    data_root: str
    location: str
    storage: dict[str, Any] | None = None
    max_rows: int = Field(default=20, ge=1, le=50)
    infer_types: bool = False
    separator: str | None = Field(default=None, min_length=1, max_length=1)
    max_columns: int = Field(default=MAX_PREVIEW_COLUMNS, ge=1, le=1000)
    # The collection's reader options: the file is then read as ingestion reads it.
    reader: dict[str, Any] | None = None


def normalize_base_url(base_url: str) -> str:
    """``""`` for no base, else ``/a/b``: leading slash, no trailing one."""
    stripped = base_url.strip().strip("/")
    return f"/{stripped}" if stripped else ""


def prefix_paths(text: str, base: str) -> str:
    """``text`` with the bundle's quoted absolute paths under ``base``."""
    for quote in ('"', "'", "`"):
        for root in ("/dashboard/", "/depictio/api"):
            text = text.replace(f"{quote}{root}", f"{quote}{base}{root}")
    return text


class _StripBase:
    """Drop ``base`` from the request path, for proxies that forward it as is."""

    def __init__(self, app: ASGIApp, base: str) -> None:
        self.app = app
        self.base = base

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            path = scope["path"]
            if path == self.base or path.startswith(f"{self.base}/"):
                scope = {**scope, "path": path[len(self.base) :] or "/"}
                if "raw_path" in scope:
                    scope["raw_path"] = scope["path"].encode()
        await self.app(scope, receive, send)


class _RewrittenAssets(StaticFiles):
    """Viewer assets; the JS and CSS get their absolute paths under ``base`` (cached)."""

    MEDIA = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css"}

    def __init__(self, directory: Path, base: str) -> None:
        super().__init__(directory=str(directory))
        self.directory_path = directory.resolve()
        self.base = base
        self.cache: dict[Path, bytes] = {}

    async def get_response(self, path: str, scope: Scope) -> Response:
        media = self.MEDIA.get(Path(path).suffix)
        if media is None:
            return await super().get_response(path, scope)
        file = (self.directory_path / path).resolve()
        if not file.is_relative_to(self.directory_path) or not file.is_file():
            return Response("Not Found", status_code=404)
        if file not in self.cache:
            text = file.read_text(encoding="utf-8")
            self.cache[file] = prefix_paths(text, self.base).encode()
        return Response(self.cache[file], media_type=media)


def viewer_index(viewer_dist: Path) -> str:
    """The viewer's ``index.html`` with the builder's mode tag, read once at start."""
    html = (viewer_dist / "index.html").read_text()
    if MODE_META in html:
        return html
    return html.replace("<head>", f"<head>\n    {MODE_META}", 1)


def create_app(
    folder: str | Path,
    *,
    viewer_dist: Path,
    out_dir: Path | None = None,
    allowed_hosts: frozenset[str] | None = LOOPBACK_HOSTS,
    base_url: str = "",
    behind_proxy: bool = False,
    launch_dir: Path | None = None,
) -> FastAPI:
    """The standalone app serving ``folder``. ``allowed_hosts=None`` turns the Host check off.

    ``base_url`` is the sub-path a reverse proxy serves it under (``/user/x/proxy/8129``);
    behind one the Host check is off too (the proxy forwards its own public ``Host``), as it
    is with ``behind_proxy`` alone (a subdomain proxy: public ``Host``, empty base).

    ``launch_dir``: the folder the builder was started from (the current one at serve
    time by default); the commands it prints name the project file relative to it.
    """
    launch = (launch_dir or Path.cwd()).resolve()
    base = normalize_base_url(base_url)
    root = standalone_root(folder)
    root_path = Path(root.location)
    write_dir = out_dir or default_out_dir(root_path, root_path.name)
    index_html = viewer_index(viewer_dist)
    if base:
        index_html = prefix_paths(index_html, base)

    app = FastAPI(
        title="Depictio Project Builder",
        docs_url=f"{BUILDER_PREFIX}/docs",
        openapi_url=f"{BUILDER_PREFIX}/openapi.json",
    )
    app.state.root = root
    app.state.out_dir = write_dir
    if base:
        app.add_middleware(_StripBase, base=base)

    if allowed_hosts is not None and not (base or behind_proxy):

        @app.middleware("http")
        async def _loopback_only(request: Request, call_next):
            # Parsed from the Host header, brackets of an IPv6 address stripped.
            if (request.url.hostname or "") not in allowed_hosts:
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": "The Project Builder answers on localhost only.",
                        "code": "non_loopback_host",
                    },
                )
            return await call_next(request)

    def _same_folder(data_root: str) -> LocalDataRoot:
        try:
            asked = Path(data_root).expanduser().resolve()
        except (OSError, RuntimeError):
            asked = None
        if asked != root_path:
            raise BuilderRefused(
                400, f"This Project Builder serves {root_path} only.", "builder_root_other"
            )
        return root

    def standalone_opener():
        def open_root(spec: RootSpec, *, count_files: bool) -> LocalDataRoot:
            return _same_folder(spec.data_root)

        return open_root

    app.include_router(
        build_builder_router(standalone_opener, mode="standalone"), prefix=BUILDER_PREFIX
    )

    extra = APIRouter()

    @extra.get("/context")
    async def get_context() -> dict[str, Any]:
        """The folder this builder serves, and where it writes the project file."""
        project_file = write_dir / PROJECT_FILE
        return {
            "mode": "standalone",
            "data_root": str(root_path),
            "out_dir": str(write_dir),
            "project_file": str(project_file),
            # Where the builder was started and the home folder: the page writes paths
            # relative to the first, else under ``~``.
            "launch_dir": str(launch),
            "home": str(Path.home()),
            "writable": os.access(nearest_existing(write_dir), os.W_OK),
            "ingest_command": project_ingest_command(project_file, launch),
            "watch_command": project_watch_command(project_file, launch),
        }

    @extra.post("/plan")
    async def post_plan(body: PlanBody):
        """What the template would ingest from the folder, as the server's from_run dry run."""

        def run():
            validate_inline_template(body.template, remote=False)
            return plan_inline(body.template, root, project_name=body.project_name)

        return await run_refusable(run)

    @extra.post("/write")
    async def post_write(body: WriteBody):
        """Write ``project.yaml`` (or ``template.yaml`` for ``kind: template``);
        409 ``bundle_exists`` unless ``overwrite``."""

        def run():
            validate_inline_template(body.template, remote=False)
            plan_inline(body.template, root)
            write = write_project if body.kind == "project" else write_bundle
            extra_args = {"relative_to": launch} if body.kind == "project" else {}
            return write(
                body.template,
                write_dir,
                data_root=str(root_path),
                overwrite=body.overwrite,
                **extra_args,
            )

        return await run_refusable(run)

    @extra.post("/write_manifest")
    async def post_write_manifest(body: WriteManifestBody):
        """Write a track manifest into the output folder, when it is inside the served one."""

        def run():
            return write_manifest(
                body.name, body.tsv, write_dir, data_root=root_path, overwrite=body.overwrite
            )

        return await run_refusable(run)

    app.include_router(extra, prefix=BUILDER_PREFIX)

    @app.post("/depictio/api/v1/projects/run_file_preview", response_model=RunFilePreview)
    async def post_run_file_preview(body: FilePreviewBody):
        """The run-folder dialog's file preview, for a file of the served folder."""

        def run():
            served = _same_folder(body.data_root)
            relative = served.relative_of(body.location)
            if relative is None:
                raise BuilderRefused(
                    422, f"'{body.location}' is outside {root_path}.", "location_outside_run"
                )
            try:
                return preview_root_file(
                    served,
                    relative,
                    max_rows=body.max_rows,
                    infer_types=body.infer_types,
                    separator=body.separator,
                    max_columns=body.max_columns,
                    reader=body.reader,
                )
            except FileNotFoundError as exc:
                raise BuilderRefused(
                    404, f"'{body.location}' is not a file of the folder.", "run_file_missing"
                ) from exc
            except LocalPathRefused as exc:
                raise BuilderRefused(422, exc.detail, exc.code) from exc

        return await run_refusable(run)

    assets = viewer_dist / "assets"
    if assets.is_dir():
        files = _RewrittenAssets(assets, base) if base else StaticFiles(directory=str(assets))
        app.mount("/dashboard/assets", files, name="viewer-assets")
    logos = viewer_dist / "logos"
    if logos.is_dir():
        app.mount("/dashboard/logos", StaticFiles(directory=str(logos)), name="viewer-logos")
    favicon = viewer_dist / "favicon.svg"

    @app.get("/dashboard/favicon.svg", include_in_schema=False)
    async def get_favicon() -> Response:
        if not favicon.is_file():
            return Response(status_code=404)
        return Response(favicon.read_bytes(), media_type="image/svg+xml")

    @app.get("/", include_in_schema=False)
    async def get_root() -> RedirectResponse:
        return RedirectResponse(f"{base}/projects/build")

    @app.get("/{_path:path}", include_in_schema=False)
    async def get_spa(_path: str) -> Response:
        if _path.startswith("depictio/api/"):
            return JSONResponse(status_code=404, content={"detail": "Not found."})
        return HTMLResponse(index_html, headers=NO_CACHE)

    return app


def serve(
    folder: str | Path,
    *,
    viewer_dist: Path,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    out_dir: Path | None = None,
    open_browser: bool = True,
    base_url: str = "",
    open_url: str | None = None,
    behind_proxy: bool = False,
) -> None:
    """Run the standalone builder until interrupted.

    ``open_url`` is opened in the browser instead of the local address (the public
    URL behind a proxy); ``open_browser`` opens the local address when it is not set.
    """
    import uvicorn

    base = normalize_base_url(base_url)
    # Behind a proxy the Host is the proxy's public one: no loopback check (see module doc).
    behind_proxy = behind_proxy or bool(base)
    allowed = LOOPBACK_HOSTS if host in LOOPBACK_HOSTS and not behind_proxy else None
    app = create_app(
        folder,
        viewer_dist=viewer_dist,
        out_dir=out_dir,
        allowed_hosts=allowed,
        base_url=base,
        behind_proxy=behind_proxy,
    )
    url = open_url
    if url is None and open_browser:
        url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}{base}/projects/build"
    if url:
        import threading
        import webbrowser

        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")
