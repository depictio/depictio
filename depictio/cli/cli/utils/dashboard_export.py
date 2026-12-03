"""Export a dashboard through the server's API: Quarto, rendered reports, offline HTML.

`depictio dashboard export <id> --format ...` drives the same endpoints the web UI
does, with the token of the CLI configuration:

- ``qmd``: preflight, then ``POST /dashboards/notebook_export/{id}`` (generated
  text, nothing runs on the server).
- ``html`` / ``pdf`` / ``combined``: preflight, ``POST .../render`` (a job on a
  worker), poll ``GET .../render/{job}``, download ``.../render/{job}/download``.
- ``static``: ``GET .../can-export``, ``POST /serverless/export-static/{id}``, poll
  ``/status/{job}``, download ``/download/{job}`` (the offline dashboard HTML).

Every failure the server can answer becomes an :class:`ExportError` carrying a
sentence for the terminal, not an HTTP status.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from rich.console import Console

API_PREFIX = "/depictio/api/v1"

NOTEBOOK_FLAG = "DEPICTIO_NOTEBOOK_EXPORT_ENABLED"
RENDER_FLAG = "DEPICTIO_NOTEBOOK_EXPORT_RENDER_ENABLED"
STATIC_FLAG = "DEPICTIO_STATIC_EXPORT_ENABLED"

DEFAULT_TIMEOUT_S = 600.0
DEFAULT_POLL_INTERVAL_S = 2.0

# A poll that fails this many times in a row (network, 5xx) ends the export. One
# blip in a ten-minute render is not worth losing the job over.
_MAX_POLL_FAILURES = 3

# Requests that build the document in the request itself (the qmd, the render's
# start) read Delta tables and Mongo first: more than an API call usually takes.
_START_TIMEOUT = httpx.Timeout(120.0, connect=15.0)
_POLL_TIMEOUT = httpx.Timeout(30.0, connect=15.0)
_DOWNLOAD_TIMEOUT = httpx.Timeout(600.0, connect=15.0)

# Injectable for tests.
_sleep: Callable[[float], None] = time.sleep
_monotonic: Callable[[], float] = time.monotonic


class ExportFormat(str, Enum):
    yaml = "yaml"
    qmd = "qmd"
    html = "html"
    pdf = "pdf"
    combined = "combined"
    static = "static"


class ReportTheme(str, Enum):
    """The report's look (the server's ``NotebookTheme``)."""

    paper = "paper"
    classic = "classic"


class PdfStyle(str, Enum):
    """The PDF's colours. ``color`` is the spelling of ``colour``, the server's."""

    color = "color"
    colour = "colour"
    mono = "mono"


# Formats the notebook endpoints produce: they take a theme.
NOTEBOOK_FORMATS = (ExportFormat.qmd, ExportFormat.html, ExportFormat.pdf, ExportFormat.combined)


class ExportError(Exception):
    """An export that cannot go on, with what to tell the user."""

    def __init__(self, message: str, *, connect_failed: bool = False, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        # The server did not answer: the caller may hint at starting the local one.
        self.connect_failed = connect_failed
        self.exit_code = exit_code


def new_client(headers: dict[str, str]) -> httpx.Client:
    """The HTTP client of an export (replaced in tests)."""
    return httpx.Client(headers=headers, timeout=_START_TIMEOUT)


def _detail(response: httpx.Response) -> str:
    """The server's own sentence for an error response."""
    try:
        body = response.json()
    except ValueError:
        body = None
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    if isinstance(detail, list) and detail:
        # FastAPI validation errors: [{"loc": [...], "msg": "..."}]
        parts = []
        for item in detail:
            if isinstance(item, dict):
                where = ".".join(str(p) for p in item.get("loc", ()) if p != "body")
                parts.append(f"{where}: {item.get('msg')}" if where else str(item.get("msg")))
            else:
                parts.append(str(item))
        return "; ".join(parts)
    text = response.text.strip()
    return text[:300] if text else f"HTTP {response.status_code}"


def explain_error(response: httpx.Response) -> str:
    """One sentence for a non-2xx answer: what it means for this command."""
    status = response.status_code
    detail = _detail(response)
    low = detail.lower()
    if status == 401:
        return (
            f"The server rejected the CLI token (401): {detail} "
            "Refresh the token of your CLI configuration."
        )
    if status == 403:
        return f"Permission denied (403): {detail}"
    if status == 404 and "disabled" in low:
        if "static" in low:
            return f"Static export is turned off on this server ({STATIC_FLAG})."
        if "notebook" in low:
            return f"Notebook export is turned off on this server ({NOTEBOOK_FLAG})."
    if status == 404:
        return f"Not found (404): {detail}"
    if status == 501:
        return (
            f"Rendered reports are turned off on this server ({RENDER_FLAG}). "
            "`--format qmd` still gives the Quarto document to render yourself."
        )
    if status == 429:
        retry = response.headers.get("Retry-After")
        wait = f" Retry in about {retry} s." if retry else ""
        return f"Too many exports (429): {detail}{wait}"
    if status == 409:
        return f"The server cannot do this export (409): {detail}"
    if status == 413:
        return f"The export is too large (413): {detail}"
    if status >= 500:
        return f"The server failed (HTTP {status}): {detail}"
    return f"The server refused the request (HTTP {status}): {detail}"


class _Api:
    """The few calls an export makes, each turning an error answer into ExportError."""

    def __init__(self, client: httpx.Client, api_url: str) -> None:
        self.client = client
        self.base = api_url.rstrip("/") + API_PREFIX

    def request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        timeout: httpx.Timeout = _START_TIMEOUT,
    ) -> httpx.Response:
        try:
            response = self.client.request(
                method, self.base + path, json=json, params=params, timeout=timeout
            )
        except httpx.ConnectError as exc:
            raise ExportError(f"Cannot reach the server: {exc}", connect_failed=True) from exc
        except httpx.TimeoutException as exc:
            raise ExportError(f"The server did not answer in time: {exc!r}") from exc
        except httpx.RequestError as exc:
            raise ExportError(f"Request failed: {exc}") from exc
        if response.status_code >= 400:
            raise ExportError(explain_error(response))
        return response

    def json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        body = self.request(method, path, **kwargs).json()
        if not isinstance(body, dict):
            raise ExportError(f"Unexpected answer from the server: {str(body)[:200]}")
        return body


class _Progress:
    """A spinner line on a terminal, a line per change when the output is a log."""

    def __init__(self, console: Console, label: str, start: float) -> None:
        self.console = console
        self.label = label
        self.start = start
        self._last = ""
        self._status = console.status(label, spinner="dots") if console.is_terminal else None

    def __enter__(self) -> _Progress:
        if self._status is not None:
            self._status.start()
        else:
            self.console.print(f"[cyan]{self.label}[/cyan]")
        return self

    def __exit__(self, *exc: object) -> None:
        if self._status is not None:
            self._status.stop()

    def update(self, phase: str) -> None:
        elapsed = int(_monotonic() - self.start)
        text = f"{self.label}: {phase}" if phase else self.label
        if self._status is not None:
            self._status.update(f"{text} ({elapsed}s)")
        elif phase != self._last:
            self.console.print(f"  {text} ({elapsed}s)")
        self._last = phase


def _poll(
    fetch: Callable[[], dict[str, Any]],
    verdict: Callable[[dict[str, Any]], tuple[bool, str]],
    *,
    console: Console,
    label: str,
    timeout: float,
    interval: float,
    job_id: str,
) -> dict[str, Any]:
    """Ask ``fetch`` until ``verdict(answer)`` says done, an ExportError, or the timeout.

    ``verdict`` returns ``(done, phase)`` and raises ExportError for a failed job.
    """
    start = _monotonic()
    failures = 0
    with _Progress(console, label, start) as progress:
        while True:
            try:
                answer = fetch()
                failures = 0
            except ExportError as exc:
                failures += 1
                if failures >= _MAX_POLL_FAILURES:
                    raise ExportError(
                        f"{exc.message} (job {job_id}, {failures} polls in a row failed)",
                        connect_failed=exc.connect_failed,
                    ) from exc
                answer = None
            if answer is not None:
                done, phase = verdict(answer)
                if done:
                    return answer
                progress.update(phase)
            if _monotonic() - start >= timeout:
                raise ExportError(
                    f"Timed out after {int(timeout)} s waiting for job {job_id}. It may still "
                    "finish on the server; raise --timeout to wait longer."
                )
            try:
                _sleep(interval)
            except KeyboardInterrupt:
                raise ExportError(
                    f"Interrupted. Job {job_id} keeps running on the server.", exit_code=130
                ) from None


_DISPOSITION_NAME = re.compile(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', re.IGNORECASE)


def _server_filename(response: httpx.Response, fallback: str) -> str:
    """The file name the server gave, reduced to a bare name (never a path)."""
    match = _DISPOSITION_NAME.search(response.headers.get("content-disposition", ""))
    name = Path(match.group(1).strip()).name if match else ""
    return name if name not in ("", ".", "..") else fallback


def _target(output: Path | None, server_name: str) -> Path:
    """Where the file goes: ``-o`` (a directory takes the server's name), else the server's name."""
    if output is None:
        return Path(server_name)
    if output.is_dir():
        return output / server_name
    return output


def _write(target: Path, content: bytes) -> None:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    except OSError as exc:
        raise ExportError(f"Cannot write the export to {target}: {exc}") from exc


def _body(theme: ReportTheme | None, fmt: ExportFormat, pdf_style: PdfStyle | None) -> dict:
    body: dict[str, Any] = {"theme": (theme or ReportTheme.paper).value}
    if fmt is ExportFormat.pdf:
        body["pdf"] = True
        style = pdf_style or PdfStyle.color
        body["pdf_style"] = "mono" if style is PdfStyle.mono else "colour"
    return body


def _preflight(
    api: _Api, dashboard_id: str, body: dict, fmt: ExportFormat, console: Console
) -> None:
    """What the UI shows before it exports: the tiles' verdicts and the warnings.

    Stops a render the server would refuse, with the server's reason, before a job
    is queued.
    """
    path = f"/dashboards/notebook_export/{quote(dashboard_id, safe='')}/preflight"
    pre = api.json("POST", path, json=body)
    counts = pre.get("counts") or {}
    shown = [
        f"{counts[key]} {label}"
        for key, label in (
            ("code", "as code"),
            ("api", "through the API"),
            ("omitted", "omitted"),
        )
        if counts.get(key)
    ]
    if shown:
        console.print(f"[dim]Preflight: {', '.join(shown)}[/dim]")
    warnings = [str(w) for w in pre.get("warnings") or []]
    for warning in warnings[:5]:
        console.print(f"[yellow]  ! {warning}[/yellow]")
    if len(warnings) > 5:
        console.print(f"[yellow]  ... and {len(warnings) - 5} more warning(s)[/yellow]")

    if fmt is ExportFormat.qmd:
        return
    if not pre.get("render_available"):
        raise ExportError(
            f"Rendered reports are turned off on this server ({RENDER_FLAG}). "
            "`--format qmd` still gives the Quarto document to render yourself."
        )
    if pre.get("render_reason"):
        raise ExportError(f"The server will not render this report: {pre['render_reason']}")
    if fmt is ExportFormat.combined and not pre.get("combined_available"):
        reason = pre.get("combined_reason") or "not available for this dashboard or caller"
        raise ExportError(f"The report + dashboard file is unavailable: {reason}")


def _export_qmd(api: _Api, dashboard_id: str, body: dict, output: Path | None, console: Console):
    console.print(f"[cyan]Exporting dashboard {dashboard_id} to a Quarto document...[/cyan]")
    response = api.request(
        "POST", f"/dashboards/notebook_export/{quote(dashboard_id, safe='')}", json=body
    )
    target = _target(output, _server_filename(response, f"dashboard_{dashboard_id}.qmd"))
    _write(target, response.content)
    return target


def _export_rendered(
    api: _Api,
    fmt: ExportFormat,
    dashboard_id: str,
    body: dict,
    output: Path | None,
    console: Console,
    timeout: float,
    interval: float,
):
    start_body = dict(body)
    if fmt is ExportFormat.combined:
        start_body["output"] = "combined"
    base = f"/dashboards/notebook_export/{quote(dashboard_id, safe='')}"
    started = api.json("POST", f"{base}/render", json=start_body)
    job_id = str(started.get("job_id") or "")
    if not job_id:
        raise ExportError("The server did not return a render job.")
    status_path = f"/dashboards/notebook_export/render/{quote(job_id, safe='')}"

    def verdict(answer: dict[str, Any]) -> tuple[bool, str]:
        state = answer.get("status")
        if state == "ready":
            return True, ""
        if state == "error":
            raise ExportError(f"The render failed: {answer.get('reason') or 'no reason given'}")
        return False, str(answer.get("phase") or state or "queued")

    kind = {"html": "report", "pdf": "PDF", "combined": "report + dashboard"}[fmt.value]
    done = _poll(
        lambda: api.json("GET", status_path, timeout=_POLL_TIMEOUT),
        verdict,
        console=console,
        label=f"Rendering the {kind} (job {job_id[:8]})",
        timeout=timeout,
        interval=interval,
        job_id=job_id,
    )

    if fmt is ExportFormat.pdf and (done.get("pdf_error") or not done.get("pdf_filename")):
        raise ExportError(
            f"The report rendered but its PDF failed: {done.get('pdf_error') or 'no PDF produced'}"
        )
    extension = "pdf" if fmt is ExportFormat.pdf else "html"
    response = api.request(
        "GET", f"{status_path}/download", params={"format": extension}, timeout=_DOWNLOAD_TIMEOUT
    )
    fallback = (done.get("pdf_filename") if fmt is ExportFormat.pdf else done.get("filename")) or (
        f"dashboard_{dashboard_id}.{extension}"
    )
    target = _target(output, _server_filename(response, str(fallback)))
    _write(target, response.content)
    return target


def _export_static(
    api: _Api,
    dashboard_id: str,
    output: Path | None,
    console: Console,
    timeout: float,
    interval: float,
):
    quoted = quote(dashboard_id, safe="")
    access = api.json(
        "GET", f"/serverless/export-static/{quoted}/can-export", timeout=_POLL_TIMEOUT
    )
    if not access.get("can_export"):
        raise ExportError(
            "You cannot export this dashboard as offline HTML: it is limited to the owners of "
            "its project (the server also says so for a dashboard that does not exist)."
        )
    started = api.json("POST", f"/serverless/export-static/{quoted}")
    job_id = str(started.get("job_id") or "")
    if not job_id:
        raise ExportError("The server did not return an export job.")

    def verdict(answer: dict[str, Any]) -> tuple[bool, str]:
        state = answer.get("status")
        if state == "done":
            return True, ""
        if state == "failed":
            raise ExportError(f"The export failed: {answer.get('error') or 'no reason given'}")
        return False, "building"

    _poll(
        lambda: api.json(
            "GET",
            f"/serverless/export-static/status/{quote(job_id, safe='')}",
            timeout=_POLL_TIMEOUT,
        ),
        verdict,
        console=console,
        label=f"Building the offline dashboard (job {job_id[:8]})",
        timeout=timeout,
        interval=interval,
        job_id=job_id,
    )
    response = api.request(
        "GET",
        f"/serverless/export-static/download/{quote(job_id, safe='')}",
        timeout=_DOWNLOAD_TIMEOUT,
    )
    target = _target(output, _server_filename(response, f"dashboard-{dashboard_id}-static.html"))
    _write(target, response.content)
    return target


def export_via_api(
    fmt: ExportFormat,
    dashboard_id: str,
    api_url: str,
    headers: dict[str, str],
    *,
    output: Path | None,
    theme: ReportTheme | None,
    pdf_style: PdfStyle | None,
    timeout: float,
    interval: float,
    console: Console,
) -> Path:
    """Export ``dashboard_id`` in ``fmt`` (anything but yaml) and return the file written."""
    if fmt is ExportFormat.yaml:
        raise ValueError("the YAML export is not an API export flow")
    with new_client(headers) as client:
        api = _Api(client, api_url)
        if fmt is ExportFormat.static:
            return _export_static(api, dashboard_id, output, console, timeout, interval)
        body = _body(theme, fmt, pdf_style)
        _preflight(api, dashboard_id, body, fmt, console)
        if fmt is ExportFormat.qmd:
            return _export_qmd(api, dashboard_id, body, output, console)
        return _export_rendered(api, fmt, dashboard_id, body, output, console, timeout, interval)
