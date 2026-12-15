"""Log levels of the ingestion progress lines, and the once-per-key warnings.

Celery redirects a worker's stdout into the ``celery.redirected`` logger at
WARNING. The CLI's status lines go to stdout, so every "Running recipe" or
"Recipe data dir" line of an ingestion reached the worker's log as a warning.
The two resolution warnings of the template layer fired once per call, 20+ times
for one project.
"""

import logging
import sys
from types import SimpleNamespace

import pytest

from depictio.cli.cli.utils import rich_utils, templates
from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement


class _FakeLoggingProxy:
    """What celery installs as sys.stdout in a worker: writes become log records
    at ``loglevel`` on ``logger``."""

    encoding = "utf-8"

    def __init__(self, logger, loglevel=logging.WARNING):
        self.logger = logger
        self.loglevel = loglevel

    def write(self, data):
        data = data.rstrip("\n")
        if data:
            self.logger.log(self.loglevel, data)
        return len(data)

    def flush(self):
        pass

    def isatty(self):
        return False


@pytest.fixture
def worker_stdout(monkeypatch):
    redirected = logging.getLogger("celery.redirected")
    monkeypatch.setattr(sys, "stdout", _FakeLoggingProxy(redirected))
    return redirected


@pytest.fixture(autouse=True)
def _fresh_once_state():
    templates._LOGGED_ONCE.clear()
    yield
    templates._LOGGED_ONCE.clear()


class TestProgressLinesInAWorker:
    @pytest.mark.parametrize("mode", ["info", "success", "loading"])
    def test_progress_modes_are_logged_at_info(self, worker_stdout, caplog, mode):
        with caplog.at_level(logging.DEBUG, logger="celery.redirected"):
            rich_print_checked_statement("Running recipe: qiime2/ancombc.py", mode)
        records = [r for r in caplog.records if r.name == "celery.redirected"]
        assert len(records) == 1
        assert records[0].levelno == logging.INFO
        assert "Running recipe: qiime2/ancombc.py" in records[0].getMessage()

    @pytest.mark.parametrize(("mode", "level"), [("warning", logging.WARNING)])
    def test_warnings_keep_their_level(self, worker_stdout, caplog, mode, level):
        with caplog.at_level(logging.DEBUG, logger="celery.redirected"):
            rich_print_checked_statement("something to act on", mode)
        records = [r for r in caplog.records if r.name == "celery.redirected"]
        assert [r.levelno for r in records] == [level]

    def test_the_terminal_output_is_unchanged(self, capsys, monkeypatch):
        # Not in a worker: stdout is the real stream, the line still prints there.
        monkeypatch.setattr(rich_utils, "console", rich_utils.Console())
        rich_utils._print_status("Running recipe: x", "info", rich_utils.console)
        assert "Running recipe: x" in capsys.readouterr().out


def _info(version="2.11.0"):
    return SimpleNamespace(
        pipeline_name="nf-core/ampliseq",
        pipeline_version=version,
        engine="nextflow",
        template_ids=lambda: [],
    )


class TestResolutionWarningsOnce:
    def test_template_fallback_warns_once_per_pipeline_version(self, caplog):
        with caplog.at_level(logging.DEBUG, logger="depictio-cli"):
            first = templates.select_template_for_run(_info())
            for _ in range(5):
                assert templates.select_template_for_run(_info()) == first
        fallbacks = [r for r in caplog.records if "No bundled template for" in r.getMessage()]
        assert [r.levelno for r in fallbacks].count(logging.WARNING) == 1

    def test_template_fallback_warns_again_for_another_version(self, caplog):
        with caplog.at_level(logging.DEBUG, logger="depictio-cli"):
            templates.select_template_for_run(_info("2.11.0"))
            templates.select_template_for_run(_info("2.12.0"))
        warned = [
            r
            for r in caplog.records
            if "No bundled template for" in r.getMessage() and r.levelno == logging.WARNING
        ]
        assert len(warned) == 2

    def test_run_subdir_params_notice_is_one_info_line_per_run(self, tmp_path, caplog):
        info = tmp_path / "results-abc" / "pipeline_info"
        info.mkdir(parents=True)
        (info / "params_2026.json").write_text('{"input": "s.csv"}')
        with caplog.at_level(logging.DEBUG, logger="depictio-cli"):
            for _ in range(6):
                assert _params(tmp_path) == {"input": "s.csv"}
        notices = [r for r in caplog.records if "params.json not found" in r.getMessage()]
        assert [r.levelno for r in notices].count(logging.INFO) == 1
        assert not [r for r in notices if r.levelno >= logging.WARNING]


def _params(root):
    return templates._read_run_params(root)
