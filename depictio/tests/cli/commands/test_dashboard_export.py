"""`depictio dashboard export --format ...`: the export API flows, against a mocked server."""

import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from depictio.cli.cli.commands.dashboard import app
from depictio.cli.cli.utils import dashboard_export as de
from depictio.tests.cli.commands.test_dashboard import _write_cli_config

runner = CliRunner()

API = "/depictio/api/v1"
NB = f"{API}/dashboards/notebook_export"
SERVERLESS = f"{API}/serverless/export-static"
DASH = "6824cb3b89d2b72169309737"
JOB = "abcdef0123456789abcdef0123456789"

PREFLIGHT_OK = {
    "counts": {"code": 6, "api": 2, "omitted": 1},
    "warnings": ["Figure 'umap' is omitted: no data"],
    "render_available": True,
    "combined_available": True,
}


def _json(data, status: int = 200, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json=data, headers=headers)


class FakeServer:
    """A handler by (method, path); records the requests and the bodies sent."""

    def __init__(self, routes: dict):
        self.routes = routes
        self.requests: list[tuple[str, str, dict | None, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body, dict(request.url.params)))
        route = self.routes.get((request.method, request.url.path))
        if route is None:
            return httpx.Response(599, text=f"unrouted {request.method} {request.url.path}")
        if callable(route):
            return route(request)
        if isinstance(route, list):
            # Successive answers; the last one repeats.
            return route.pop(0) if len(route) > 1 else route[0]
        return route

    def paths(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p, _, _ in self.requests]


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for var in (
        "DEPICTIO_CLI_CONFIG_PATH",
        "DEPICTIO_CLI_API_BASE_URL",
        "DEPICTIO_CLI_TOKEN",
        "DEPICTIO_LOCAL_HOME",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def clock(monkeypatch):
    """A clock that only moves when the command sleeps: polls take no real time."""
    now = [0.0]
    monkeypatch.setattr(de, "_monotonic", lambda: now[0])
    monkeypatch.setattr(de, "_sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    return now


@pytest.fixture
def config(tmp_path: Path) -> Path:
    return _write_cli_config(tmp_path / "cli.yaml", "http://api.test")


@pytest.fixture
def serve(monkeypatch):
    """Install a FakeServer as the server every export talks to."""

    def install(routes: dict) -> FakeServer:
        server = FakeServer(routes)
        seen_headers: list[dict] = []

        def client(headers):
            seen_headers.append(headers)
            return httpx.Client(headers=headers, transport=httpx.MockTransport(server))

        monkeypatch.setattr(de, "new_client", client)
        server.headers = seen_headers  # type: ignore[attr-defined]
        return server

    return install


def _run(config: Path, *args: str):
    # A wide terminal: Rich wraps paths and error panels at the runner's width.
    return runner.invoke(
        app,
        ["export", DASH, "--server", str(config), "--poll-interval", "1", *args],
        env={"COLUMNS": "200"},
    )


def _flat(result) -> str:
    return " ".join(result.output.split())


class TestQmd:
    def routes(self, over: dict | None = None):
        routes = {
            ("POST", f"{NB}/{DASH}/preflight"): _json(PREFLIGHT_OK),
            ("POST", f"{NB}/{DASH}"): httpx.Response(
                200,
                content=b"---\ntitle: Iris\n---\n",
                headers={"content-disposition": 'attachment; filename="iris-dashboard.qmd"'},
            ),
        }
        routes.update(over or {})
        return routes

    def test_writes_the_file_under_the_servers_name(self, config, serve, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        server = serve(self.routes())

        result = _run(config, "--format", "qmd")

        assert result.exit_code == 0, result.output
        assert (tmp_path / "iris-dashboard.qmd").read_bytes() == b"---\ntitle: Iris\n---\n"
        out = _flat(result)
        assert "Preflight: 6 as code, 2 through the API, 1 omitted" in out
        assert "Figure 'umap' is omitted" in out
        assert "iris-dashboard.qmd" in out and "MB" in out
        # The token of the CLI configuration goes out as a bearer.
        assert server.headers[0]["Authorization"] == "Bearer test-access-token"
        # The export is the one the UI asks for: default look, no PDF.
        assert server.requests[-1][2] == {"theme": "paper"}

    def test_output_and_theme(self, config, serve, tmp_path):
        server = serve(self.routes())
        out = tmp_path / "sub" / "x.qmd"

        result = _run(config, "-f", "qmd", "--theme", "classic", "-o", str(out))

        assert result.exit_code == 0, result.output
        assert out.exists()
        assert server.requests[-1][2] == {"theme": "classic"}

    def test_output_directory_takes_the_servers_name(self, config, serve, tmp_path):
        serve(self.routes())
        target = tmp_path / "reports"
        target.mkdir()

        result = _run(config, "--format", "qmd", "-o", str(target))

        assert result.exit_code == 0, result.output
        assert (target / "iris-dashboard.qmd").exists()

    def test_the_servers_name_never_leaves_the_directory(
        self, config, serve, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        serve(
            self.routes(
                {
                    ("POST", f"{NB}/{DASH}"): httpx.Response(
                        200,
                        content=b"x",
                        headers={"content-disposition": 'attachment; filename="../../evil.qmd"'},
                    )
                }
            )
        )

        result = _run(config, "--format", "qmd")

        assert result.exit_code == 0, result.output
        assert (tmp_path / "evil.qmd").exists()

    def test_flag_off(self, config, serve, tmp_path):
        serve(
            {
                ("POST", f"{NB}/{DASH}/preflight"): _json(
                    {"detail": "Notebook export is disabled."}, 404
                )
            }
        )

        result = _run(config, "--format", "qmd", "-o", str(tmp_path / "x.qmd"))

        assert result.exit_code == 1
        assert (
            "Notebook export is turned off on this server (DEPICTIO_NOTEBOOK_EXPORT_ENABLED)"
            in _flat(result)
        )
        assert not (tmp_path / "x.qmd").exists()

    def test_permission_denied(self, config, serve, tmp_path):
        serve(self.routes({("POST", f"{NB}/{DASH}"): _json({"detail": "No access."}, 403)}))

        result = _run(config, "--format", "qmd", "-o", str(tmp_path / "x.qmd"))

        assert result.exit_code == 1
        assert "Permission denied (403): No access." in _flat(result)

    def test_unwritable_target(self, config, serve, tmp_path):
        serve(self.routes())
        # A file where a directory must go.
        blocker = tmp_path / "file"
        blocker.write_text("x")

        result = _run(config, "--format", "qmd", "-o", str(blocker / "x.qmd"))

        assert result.exit_code == 1
        assert "Cannot write the export" in _flat(result)

    def test_unreachable_server(self, config, tmp_path, monkeypatch):
        def refuse(request):
            raise httpx.ConnectError("connection refused")

        monkeypatch.setattr(
            de,
            "new_client",
            lambda headers: httpx.Client(headers=headers, transport=httpx.MockTransport(refuse)),
        )

        result = _run(config, "--format", "qmd", "-o", str(tmp_path / "x.qmd"))

        assert result.exit_code == 1
        assert "Cannot reach the server" in _flat(result)


class TestRendered:
    def render_routes(self, statuses: list, *, preflight=None, download=None, pdf=False):
        return {
            ("POST", f"{NB}/{DASH}/preflight"): _json(preflight or PREFLIGHT_OK),
            ("POST", f"{NB}/{DASH}/render"): _json(
                {"job_id": JOB, "status": "queued", "filename": "iris.html"}, 202
            ),
            ("GET", f"{NB}/render/{JOB}"): [_json(s) for s in statuses],
            ("GET", f"{NB}/render/{JOB}/download"): download
            or httpx.Response(
                200,
                content=b"%PDF-1.7 fake" if pdf else b"<html>report</html>",
                headers={
                    "content-disposition": 'attachment; filename="iris.pdf"'
                    if pdf
                    else 'attachment; filename="iris.html"'
                },
            ),
        }

    def test_html_polls_until_ready_then_downloads(self, config, serve, clock, tmp_path):
        server = serve(
            self.render_routes(
                [
                    {"job_id": JOB, "status": "queued"},
                    {"job_id": JOB, "status": "running", "phase": "rendering figures"},
                    {"job_id": JOB, "status": "ready", "filename": "iris.html", "size": 19},
                ]
            )
        )
        out = tmp_path / "iris.html"

        result = _run(config, "--format", "html", "-o", str(out))

        assert result.exit_code == 0, result.output
        assert out.read_bytes() == b"<html>report</html>"
        assert server.paths().count(("GET", f"{NB}/render/{JOB}")) == 3
        start = next(r for r in server.requests if r[1].endswith("/render") and r[0] == "POST")
        assert start[2] == {"theme": "paper"}
        download = server.requests[-1]
        assert download[3] == {"format": "html"}
        out_text = _flat(result)
        assert "rendering figures" in out_text  # the progress, printed per phase off a terminal
        # The module console wraps long paths at the terminal width, even mid-name.
        assert out.name in "".join(result.output.split())

    def test_pdf_asks_for_the_pdf_and_downloads_it(self, config, serve, clock, tmp_path):
        server = serve(
            self.render_routes(
                [
                    {
                        "job_id": JOB,
                        "status": "ready",
                        "filename": "iris.html",
                        "pdf_filename": "iris.pdf",
                    }
                ],
                pdf=True,
            )
        )
        out = tmp_path / "iris.pdf"

        result = _run(config, "--format", "pdf", "--pdf-style", "mono", "-o", str(out))

        assert result.exit_code == 0, result.output
        assert out.read_bytes().startswith(b"%PDF")
        start = next(r for r in server.requests if r[1].endswith("/render") and r[0] == "POST")
        assert start[2] == {"theme": "paper", "pdf": True, "pdf_style": "mono"}
        assert server.requests[-1][3] == {"format": "pdf"}

    def test_pdf_color_is_the_servers_colour(self, config, serve, clock, tmp_path):
        server = serve(
            self.render_routes(
                [{"job_id": JOB, "status": "ready", "pdf_filename": "iris.pdf"}], pdf=True
            )
        )

        result = _run(
            config, "--format", "pdf", "--pdf-style", "color", "-o", str(tmp_path / "a.pdf")
        )

        assert result.exit_code == 0, result.output
        start = next(r for r in server.requests if r[1].endswith("/render") and r[0] == "POST")
        assert start[2]["pdf_style"] == "colour"

    def test_pdf_failure_says_why(self, config, serve, clock, tmp_path):
        server = serve(
            self.render_routes(
                [
                    {
                        "job_id": JOB,
                        "status": "ready",
                        "filename": "iris.html",
                        "pdf_error": "typst failed: missing font",
                    }
                ]
            )
        )

        result = _run(config, "--format", "pdf", "-o", str(tmp_path / "a.pdf"))

        assert result.exit_code == 1
        assert "its PDF failed: typst failed: missing font" in _flat(result)
        assert ("GET", f"{NB}/render/{JOB}/download") not in server.paths()
        assert not (tmp_path / "a.pdf").exists()

    def test_combined_asks_for_the_combined_output(
        self, config, serve, clock, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        server = serve(
            self.render_routes(
                [{"job_id": JOB, "status": "ready", "filename": "iris-report-dashboard.html"}],
                download=httpx.Response(
                    200,
                    content=b"<html>both</html>",
                    headers={
                        "content-disposition": 'attachment; filename="iris-report-dashboard.html"'
                    },
                ),
            )
        )

        result = _run(config, "--format", "combined")

        assert result.exit_code == 0, result.output
        assert (tmp_path / "iris-report-dashboard.html").read_bytes() == b"<html>both</html>"
        start = next(r for r in server.requests if r[1].endswith("/render") and r[0] == "POST")
        assert start[2] == {"theme": "paper", "output": "combined"}

    def test_job_failure_shows_the_servers_reason(self, config, serve, clock, tmp_path):
        serve(
            self.render_routes(
                [
                    {"job_id": JOB, "status": "running", "phase": "rendering"},
                    {"job_id": JOB, "status": "error", "reason": "Quarto exited with code 1"},
                ]
            )
        )

        result = _run(config, "--format", "html", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        assert "The render failed: Quarto exited with code 1" in _flat(result)
        assert not (tmp_path / "a.html").exists()

    def test_timeout_names_the_job(self, config, serve, clock, tmp_path):
        server = serve(self.render_routes([{"job_id": JOB, "status": "running", "phase": "x"}]))

        result = _run(config, "--format", "html", "--timeout", "5", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        out = _flat(result)
        assert "Timed out after 5 s" in out and JOB in out and "--timeout" in out
        # One poll per second, the last one at the deadline, and no download.
        assert server.paths().count(("GET", f"{NB}/render/{JOB}")) == 6
        assert ("GET", f"{NB}/render/{JOB}/download") not in server.paths()

    def test_one_failed_poll_does_not_end_the_export(self, config, serve, clock, tmp_path):
        routes = self.render_routes([])
        answers = [
            httpx.Response(502, text="bad gateway"),
            _json({"job_id": JOB, "status": "ready", "filename": "iris.html"}),
        ]
        routes[("GET", f"{NB}/render/{JOB}")] = answers
        serve(routes)

        result = _run(config, "--format", "html", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 0, result.output

    def test_polls_that_keep_failing_end_the_export(self, config, serve, clock, tmp_path):
        routes = self.render_routes([])
        routes[("GET", f"{NB}/render/{JOB}")] = [httpx.Response(500, text="boom")]
        serve(routes)

        result = _run(config, "--format", "html", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        assert "polls in a row failed" in _flat(result)

    def test_render_flag_off_is_known_from_the_preflight(self, config, serve, clock, tmp_path):
        server = serve(
            self.render_routes([], preflight={**PREFLIGHT_OK, "render_available": False})
        )

        result = _run(config, "--format", "html", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        out = _flat(result)
        assert "DEPICTIO_NOTEBOOK_EXPORT_RENDER_ENABLED" in out and "--format qmd" in out
        assert ("POST", f"{NB}/{DASH}/render") not in server.paths()

    def test_render_501_from_the_start(self, config, serve, clock, tmp_path):
        routes = self.render_routes([])
        routes[("POST", f"{NB}/{DASH}/render")] = _json({"detail": "not enabled"}, 501)
        serve(routes)

        result = _run(config, "--format", "html", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        assert "DEPICTIO_NOTEBOOK_EXPORT_RENDER_ENABLED" in _flat(result)

    def test_a_refusal_of_the_render_is_given_before_a_job_starts(self, config, serve, tmp_path):
        server = serve(
            self.render_routes(
                [],
                preflight={
                    **PREFLIGHT_OK,
                    "render_reason": "Rendering a report needs a signed-in user.",
                },
            )
        )

        result = _run(config, "--format", "html", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        assert "needs a signed-in user" in _flat(result)
        assert ("POST", f"{NB}/{DASH}/render") not in server.paths()

    def test_combined_unavailable(self, config, serve, tmp_path):
        serve(
            self.render_routes(
                [],
                preflight={
                    **PREFLIGHT_OK,
                    "combined_available": False,
                    "combined_reason": "embedding the dashboard's data is limited to its owners",
                },
            )
        )

        result = _run(config, "--format", "combined", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        assert "report + dashboard file is unavailable: embedding" in _flat(result)

    def test_403_on_start(self, config, serve, tmp_path):
        routes = self.render_routes([])
        routes[("POST", f"{NB}/{DASH}/render")] = _json(
            {"detail": "This copy has 1 code-mode figure(s)..."}, 403
        )
        serve(routes)

        result = _run(config, "--format", "html", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        assert "Permission denied (403): This copy has 1 code-mode" in _flat(result)

    def test_429_on_start(self, config, serve, tmp_path):
        routes = self.render_routes([])
        routes[("POST", f"{NB}/{DASH}/render")] = _json(
            {"detail": "Too many reports rendered from this address; try again later."},
            429,
            {"Retry-After": "60"},
        )
        serve(routes)

        result = _run(config, "--format", "html", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        out = _flat(result)
        assert "Too many exports (429)" in out and "Retry in about 60 s" in out

    def test_401(self, config, serve, tmp_path):
        serve({("POST", f"{NB}/{DASH}/preflight"): _json({"detail": "Could not validate."}, 401)})

        result = _run(config, "--format", "html", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        assert "rejected the CLI token" in _flat(result)


class TestStatic:
    def routes(self, statuses: list, over: dict | None = None):
        routes = {
            ("GET", f"{SERVERLESS}/{DASH}/can-export"): _json({"can_export": True}),
            ("POST", f"{SERVERLESS}/{DASH}"): _json({"job_id": JOB, "status": "pending"}),
            ("GET", f"{SERVERLESS}/status/{JOB}"): [_json(s) for s in statuses],
            ("GET", f"{SERVERLESS}/download/{JOB}"): httpx.Response(
                200,
                content=b"<html>offline</html>",
                headers={
                    "content-disposition": f'attachment; filename="depictio-dashboard-{DASH}-20260101T000000Z.html"'
                },
            ),
        }
        routes.update(over or {})
        return routes

    def test_happy_path_and_default_name(self, config, serve, clock, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        server = serve(
            self.routes(
                [
                    {"job_id": JOB, "status": "pending"},
                    {"job_id": JOB, "status": "pending"},
                    {"job_id": JOB, "status": "done", "result": {"size_bytes": 20}},
                ]
            )
        )

        result = _run(config, "--format", "static")

        assert result.exit_code == 0, result.output
        name = f"depictio-dashboard-{DASH}-20260101T000000Z.html"
        assert (tmp_path / name).read_bytes() == b"<html>offline</html>"
        assert server.paths().count(("GET", f"{SERVERLESS}/status/{JOB}")) == 3
        # Owner check first, no theme in the request.
        assert server.paths()[0] == ("GET", f"{SERVERLESS}/{DASH}/can-export")
        assert next(r for r in server.requests if r[0] == "POST")[2] is None

    def test_not_the_owner(self, config, serve, tmp_path):
        server = serve(
            self.routes(
                [], {("GET", f"{SERVERLESS}/{DASH}/can-export"): _json({"can_export": False})}
            )
        )

        result = _run(config, "--format", "static", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        assert "limited to the owners of its project" in _flat(result)
        assert ("POST", f"{SERVERLESS}/{DASH}") not in server.paths()

    def test_flag_off(self, config, serve, tmp_path):
        serve(
            {
                ("GET", f"{SERVERLESS}/{DASH}/can-export"): _json(
                    {"detail": "Static export is disabled."}, 404
                )
            }
        )

        result = _run(config, "--format", "static", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        assert (
            "Static export is turned off on this server (DEPICTIO_STATIC_EXPORT_ENABLED)"
            in _flat(result)
        )

    def test_job_failure(self, config, serve, clock, tmp_path):
        serve(
            self.routes(
                [{"job_id": JOB, "status": "failed", "error": "Bundle over the size ceiling"}]
            )
        )

        result = _run(config, "--format", "static", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        assert "The export failed: Bundle over the size ceiling" in _flat(result)

    def test_timeout(self, config, serve, clock, tmp_path):
        serve(self.routes([{"job_id": JOB, "status": "pending"}]))

        result = _run(
            config, "--format", "static", "--timeout", "3", "-o", str(tmp_path / "a.html")
        )

        assert result.exit_code == 1
        assert "Timed out after 3 s" in _flat(result)

    def test_queue_full(self, config, serve, tmp_path):
        serve(
            self.routes(
                [],
                {
                    ("POST", f"{SERVERLESS}/{DASH}"): _json(
                        {"detail": "The export queue is full; try again in a few minutes."},
                        429,
                        {"Retry-After": "60"},
                    )
                },
            )
        )

        result = _run(config, "--format", "static", "-o", str(tmp_path / "a.html"))

        assert result.exit_code == 1
        assert "queue is full" in _flat(result)


class TestOptions:
    def test_yaml_stays_the_default(self, config, tmp_path, monkeypatch):
        """No --format: the YAML route, to dashboard.yaml, as before."""
        monkeypatch.chdir(tmp_path)
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(200, text="title: exported\n")

        real = httpx.Client
        monkeypatch.setattr(
            "depictio.cli.cli.commands.dashboard.httpx.Client",
            lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
        )

        result = runner.invoke(app, ["export", DASH, "--server", str(config)])

        assert result.exit_code == 0, result.output
        assert seen == [f"{API}/dashboards/{DASH}/yaml"]
        assert (tmp_path / "dashboard.yaml").read_text() == "title: exported\n"

    @pytest.mark.parametrize("fmt", ["yaml", "static"])
    def test_theme_needs_a_report_format(self, config, fmt):
        result = _run(config, "--format", fmt, "--theme", "classic")

        assert result.exit_code == 2
        assert "has no effect" in _flat(result)

    @pytest.mark.parametrize("fmt", ["yaml", "qmd", "html", "combined", "static"])
    def test_pdf_style_is_for_pdf(self, config, fmt):
        result = _run(config, "--format", fmt, "--pdf-style", "mono")

        assert result.exit_code == 2
        assert "only applies to --format pdf" in _flat(result)

    def test_unknown_format(self, config):
        result = _run(config, "--format", "docx")

        assert result.exit_code == 2

    def test_a_missing_configuration_is_named(self):
        result = runner.invoke(app, ["export", DASH, "--format", "qmd"])

        assert result.exit_code == 1
        assert "No server configured" in _flat(result)

    def test_help_lists_the_formats_and_the_flags(self):
        result = runner.invoke(app, ["export", "--help"], terminal_width=200)

        out = _flat(result)
        for expected in ("--format", "--theme", "--pdf-style", "--timeout", "--poll-interval"):
            assert expected in out
        assert "DEPICTIO_NOTEBOOK_EXPORT_ENABLED" in out

    def test_export_static_help_points_to_the_api_route(self):
        result = runner.invoke(app, ["export-static", "--help"], terminal_width=200)

        assert "export <id> --format static" in _flat(result)
