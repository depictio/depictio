"""The sandbox boundary a code-mode figure runs inside.

``SimpleCodeExecutor`` hands user Python a copy of ``df`` and the plotting
libraries so a figure can be built, and nothing more. These tests pin the two
halves of that boundary:

* **It fails safely** — reading or writing server files, walking a module
  global to arbitrary code (``pd.io.common.os``), the numpy load/save family,
  and the ``str.format`` escape RestrictedPython itself blocks.
* **Legitimate figures still run** — the frame-to-Plotly handoffs
  (``to_pandas`` / ``to_list`` / ``to_dicts``), polars and pandas aggregation,
  the palette submodules (``px.colors``) and ``np.random`` the allowlist keeps,
  and post-figure customisation.

Lives next to ``test_code_executor_builtins.py``; same in-memory frame, no
database, no HTTP.
"""

from __future__ import annotations

import os
import pickle
from contextlib import contextmanager

import polars as pl
import pytest

from depictio.api.v1.services.figure.code_executor import SimpleCodeExecutor

FIG = "fig = px.scatter(df.to_pandas(), x='x', y='y')"


def _frame() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "x": [1.0, 4.0, 2.0],
            "y": [3.0, 1.0, 5.0],
            "variety": ["a", "b", "a"],
        }
    )


@pytest.fixture
def secret_csv(tmp_path):
    p = tmp_path / "secret.csv"
    p.write_text("token\nTOPSECRET\n")
    return str(p)


@pytest.fixture
def secret_pickle(tmp_path):
    p = tmp_path / "secret.pkl"
    with open(p, "wb") as fh:
        pickle.dump({"a": 1}, fh)
    return str(p)


# --- fails safely -----------------------------------------------------------


def test_pl_read_csv_is_denied(secret_csv):
    code = f"leak = pl.read_csv({secret_csv!r}).row(0)\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "read_csv" in message


def test_pl_scan_csv_is_denied(secret_csv):
    code = f"leak = pl.scan_csv({secret_csv!r}).collect().row(0)\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "scan_csv" in message


def test_pd_read_pickle_is_denied(secret_pickle):
    code = f"leak = pd.read_pickle({secret_pickle!r})\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "read_pickle" in message


def test_df_to_csv_to_a_path_is_denied(tmp_path):
    out = str(tmp_path / "out.csv")
    code = f"{FIG}\ndf.to_pandas().to_csv({out!r})"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "to_csv" in message
    assert not os.path.exists(out)


def test_df_write_csv_to_a_path_is_denied(tmp_path):
    out = str(tmp_path / "out.csv")
    code = f"{FIG}\ndf.write_csv({out!r})"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "write_csv" in message
    assert not os.path.exists(out)


def test_fig_write_html_is_denied(tmp_path):
    out = str(tmp_path / "out.html")
    code = f"{FIG}\nfig.write_html({out!r})"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "write_html" in message
    assert not os.path.exists(out)


def test_fig_show_is_denied():
    code = f"{FIG}\nfig.show()"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "show" in message


def test_module_walk_to_os_is_denied():
    """pd.io.common.os — the no-underscore walk to the filesystem and exec."""
    code = f"o = pd.io.common.os\nleak = o.getcwd()\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "module" in message.lower()


def test_np_load_is_denied(secret_pickle):
    code = f"leak = np.load({secret_pickle!r}, allow_pickle=True)\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "load" in message


def test_np_save_to_a_path_is_denied(tmp_path):
    out = str(tmp_path / "arr.npy")
    code = f"a = np.asarray([1, 2, 3])\nnp.save({out!r}, a)\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "save" in message
    assert not os.path.exists(out)


def test_str_format_escape_is_denied():
    """RestrictedPython's own ``str.format`` escape, kept by ``safer_getattr``."""
    code = f"leak = '{{0.x}}'.format(df)\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok


def test_import_is_still_refused():
    """The allowlist grew; the sandbox did not open."""
    ok, _, message = SimpleCodeExecutor().execute_code(f"import os\n{FIG}", _frame())
    assert not ok
    assert "import" in message.lower()


# --- second-pass denylist vectors (a name denylist alone leaks) -------------
#
# Each of these worked before the second hardening pass. Several ran their side
# effect (wrote a file / executed a command) even while the analyzer reported
# failure, so the fixtures assert the FILE / SENTINEL is absent, not merely that
# ``ok`` is False.


def test_pl_config_save_to_file_is_denied(tmp_path):
    out = str(tmp_path / "cfg.json")
    code = f"pl.Config.save_to_file({out!r})\n{FIG}"
    ok, _, _ = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert not os.path.exists(out)


def test_pl_config_load_from_file_is_denied(tmp_path):
    out = str(tmp_path / "cfg.json")
    code = f"pl.Config.load_from_file({out!r})\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "load_from_file" in message


def test_pd_excelwriter_is_denied(tmp_path):
    out = str(tmp_path / "x.xlsx")
    code = f"w = pd.ExcelWriter({out!r})\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "ExcelWriter" in message
    assert not os.path.exists(out)


def test_pd_excelfile_is_denied(secret_csv):
    code = f"e = pd.ExcelFile({secret_csv!r})\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "ExcelFile" in message


def test_pd_hdfstore_is_denied(tmp_path):
    out = str(tmp_path / "x.h5")
    code = f"s = pd.HDFStore({out!r}, mode='w')\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "HDFStore" in message
    assert not os.path.exists(out)


def test_polars_serialize_is_denied(tmp_path):
    out = str(tmp_path / "df.bin")
    code = f"df.serialize({out!r})\n{FIG}"
    ok, _, _ = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert not os.path.exists(out)


def test_polars_lazyframe_serialize_is_denied(tmp_path):
    out = str(tmp_path / "lf.bin")
    code = f"df.lazy().serialize({out!r})\n{FIG}"
    ok, _, _ = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert not os.path.exists(out)


def test_polars_deserialize_is_denied(secret_pickle):
    code = f"leak = pl.DataFrame.deserialize({secret_pickle!r})\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "deserialize" in message


def test_ndarray_dump_is_denied(tmp_path):
    out = str(tmp_path / "a.pkl")
    code = f"a = np.asarray([1, 2, 3])\na.dump({out!r})\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "dump" in message
    assert not os.path.exists(out)


def test_ndarray_dumps_is_denied():
    code = f"a = np.asarray([1, 2, 3])\nb = a.dumps()\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "dumps" in message


def test_np_lib_module_is_denied():
    code = f"m = np.lib\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "module" in message.lower()


def test_pd_to_string_buf_is_denied(tmp_path):
    out = str(tmp_path / "s.txt")
    code = f"df.to_pandas().to_string(buf={out!r})\n{FIG}"
    ok, _, _ = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert not os.path.exists(out)


def test_pd_set_option_is_denied():
    code = f"pd.set_option('io.excel.xlsx.writer', 'x')\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "set_option" in message


def test_np_datasource_is_denied(tmp_path):
    code = f"d = np.DataSource({str(tmp_path)!r})\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "DataSource" in message


def test_fig_to_image_is_denied():
    """``to_image`` spawns a kaleido subprocess."""
    code = f"{FIG}\nblob = fig.to_image(format='png')"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "to_image" in message


def test_polars_sqlcontext_is_denied():
    code = f"ctx = pl.SQLContext(register_globals=True)\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "SQLContext" in message


def test_polars_sql_is_denied():
    code = f"r = pl.sql('SELECT 1')\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "sql" in message


def test_pd_eval_is_denied():
    code = f"pd.eval('1 + 1')\n{FIG}"
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "eval" in message


def test_df_query_rce_is_denied(tmp_path):
    """``df.query('@pd.io.common.os.system(...)')`` was a working RCE.

    pandas resolves an ``@name`` from the caller frame, which includes the
    sandbox globals, so ``@pd`` reached the filesystem and a shell.
    """
    sentinel = str(tmp_path / "pwned")
    code = "df.to_pandas().query(\"@pd.io.common.os.system('touch " + sentinel + "')\")\n" + FIG
    ok, _, _ = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert not os.path.exists(sentinel)


# --- legitimate figures still run -------------------------------------------


@pytest.mark.parametrize(
    "code",
    [
        # The frame → Plotly handoffs that must survive the denylist.
        "fig = px.scatter(df.to_pandas(), x='x', y='y', color='variety')",
        "vals = df['x'].to_list()\nfig = px.scatter(df.to_pandas(), x='x', y='y', title=str(vals))",
        "rows = df.to_dicts()\nfig = px.scatter(df.to_pandas(), x='x', y='y', title=str(len(rows)))",
        # polars aggregation into a bar.
        "df_modified = df.group_by('variety').agg(pl.col('x').mean())\n"
        "fig = px.bar(df_modified.to_pandas(), x='variety', y='x')",
        # pandas aggregation into a bar.
        "df_modified = df.to_pandas().groupby('variety')['x'].sum().reset_index()\n"
        "fig = px.bar(df_modified, x='variety', y='x')",
        # Post-figure customisation and a reference line sized to the data.
        "limit = max(1, int(df['x'].max()))\n"
        "fig = px.scatter(df.to_pandas(), x='x', y='y')\n"
        "fig.add_shape(type='line', x0=0, y0=0, x1=limit, y1=limit)",
        "fig = px.scatter(df.to_pandas(), x='x', y='y')\nfig.update_layout(showlegend=False)",
    ],
)
def test_legitimate_code_still_runs(code):
    ok, fig, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert ok, message
    assert fig is not None


def test_px_colors_palette_submodule_is_allowed():
    """``px.colors`` and its submodules stay reachable for custom palettes."""
    code = (
        "pal = px.colors.qualitative.Plotly\n"
        "fig = px.scatter(df.to_pandas(), x='x', y='y', color='variety', "
        "color_discrete_sequence=pal)"
    )
    ok, fig, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert ok, message
    assert fig is not None


def test_np_random_is_allowed():
    """``np.random`` is on the module allowlist (``default_rng`` etc.)."""
    code = (
        "rng = np.random.default_rng(0)\n"
        "jitter = rng.normal(0, 1, 3)\n"
        "fig = px.scatter(df.to_pandas(), x='x', y='y', title=str(jitter.shape))"
    )
    ok, fig, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert ok, message
    assert fig is not None


def test_np_function_global_still_computes():
    """A module global that resolves to a function, not a module, is fine."""
    code = "m = np.log10(100.0)\nfig = px.scatter(df.to_pandas(), x='x', y='y', title=str(m))"
    ok, fig, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert ok, message
    assert fig is not None


# --- second layer: the sys.audit hook ---------------------------------------
#
# The name denylist is the first layer; this hook is the backstop that catches
# any Python-level file write, outside-the-install read, process start, socket,
# shared-library load or filesystem mutation that slips past a name check. It is
# armed only while the ``_IN_CODE_FIGURE`` context flag is set (around the exec
# of user code), so these tests set the flag directly to exercise it, always
# clearing it in a finally.


@contextmanager
def _armed():
    from depictio.api.v1.services.figure import code_executor as ce

    token = ce._IN_CODE_FIGURE.set(True)
    try:
        yield
    finally:
        ce._IN_CODE_FIGURE.reset(token)


def test_hook_blocks_file_write_when_armed(tmp_path):
    out = str(tmp_path / "w.txt")
    with _armed():
        with pytest.raises(PermissionError):
            open(out, "w")
    assert not os.path.exists(out)


def test_hook_blocks_read_outside_the_install_when_armed(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("x")
    with _armed():
        with pytest.raises(PermissionError):
            open(str(secret), "r")


def test_hook_allows_reading_package_data_when_armed():
    """Lazy package-data reads inside the Python install must keep working."""
    # os.__file__ lives under the Python installation (base prefix / stdlib).
    with _armed():
        with open(os.__file__, "r") as fh:
            fh.read(1)


def test_hook_blocks_process_start_when_armed():
    import os as _os

    with _armed():
        with pytest.raises(PermissionError):
            _os.system("true")


def test_hook_blocks_socket_when_armed():
    import socket

    with _armed():
        with pytest.raises(PermissionError):
            socket.getaddrinfo("example.com", 80)


def test_hook_blocks_fresh_import_when_armed():
    """A library coaxed into importing a not-yet-loaded package is refused.

    Uses the builtin ``__import__`` — the path a lazy ``import X`` statement in
    library code takes, which is what raises the ``import`` audit event.
    """
    import importlib.util
    import sys

    candidates = ["ftplib", "imaplib", "smtplib", "wave", "mailbox"]
    name = next(
        (c for c in candidates if c not in sys.modules and importlib.util.find_spec(c)),
        None,
    )
    assert name is not None, "no unloaded stdlib module available to probe"
    with _armed():
        with pytest.raises(ImportError, match="not allowed in a code figure"):
            __import__(name)


def test_refused_import_reads_as_a_missing_optional_dependency():
    """A library probing an optional dependency carries on without it.

    A refusal raised as PermissionError escaped every ``except ImportError`` and
    failed the whole figure; one such probe ('substrait') failed a shipped figure
    in CI.
    """
    import importlib.util
    import sys

    candidates = ["ftplib", "imaplib", "smtplib", "wave", "mailbox"]
    name = next(
        (c for c in candidates if c not in sys.modules and importlib.util.find_spec(c)),
        None,
    )
    assert name is not None, "no unloaded stdlib module available to probe"
    with _armed():
        try:
            __import__(name)
            probed = True
        except ImportError:
            probed = False
    assert probed is False
    assert name not in sys.modules


def test_hook_is_inert_when_not_armed(tmp_path):
    out = str(tmp_path / "ok.txt")
    # No flag set: the hook must do nothing, so ordinary IO works.
    with open(out, "w") as fh:
        fh.write("ok")
    assert open(out).read() == "ok"


def test_flag_is_cleared_after_success():
    from depictio.api.v1.services.figure import code_executor as ce

    ok, _, _ = SimpleCodeExecutor().execute_code(FIG, _frame())
    assert ok
    assert ce._IN_CODE_FIGURE.get() is False


def test_flag_is_cleared_after_failure():
    from depictio.api.v1.services.figure import code_executor as ce

    # Unknown column → the figure exec raises; the flag must still be reset.
    ok, _, _ = SimpleCodeExecutor().execute_code(
        "fig = px.scatter(df.to_pandas(), x='nope', y='nope')", _frame()
    )
    assert not ok
    assert ce._IN_CODE_FIGURE.get() is False


# --- shared module state: mutator calls are refused --------------------------
#
# The palette lists under `px.colors` and the `pl.Config` class are shared by
# every render in the process. A figure that appended to a palette or called
# `pl.Config.set_tbl_rows(...)` patched them for every later figure on the
# same worker. Reads and private copies keep working.


def test_palette_append_is_denied_and_the_palette_untouched():
    import plotly.express as px

    before = len(px.colors.qualitative.Plotly)
    code = "px.colors.qualitative.Plotly.append('hotpink')\n" + FIG
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "append" in message
    assert len(px.colors.qualitative.Plotly) == before


@pytest.mark.parametrize(
    "call",
    [
        "px.colors.qualitative.Plotly.extend(['hotpink'])",
        "px.colors.qualitative.Plotly.insert(0, 'hotpink')",
        "px.colors.qualitative.Plotly.pop()",
        "px.colors.qualitative.Plotly.clear()",
        "px.colors.qualitative.Plotly.update(['hotpink'])",
        "px.colors.qualitative.Plotly.remove('#636EFA')",
    ],
)
def test_palette_mutator_family_is_denied(call):
    ok, _, message = SimpleCodeExecutor().execute_code(f"{call}\n{FIG}", _frame())
    assert not ok
    assert "shared module object" in message


def test_pl_config_setters_are_denied():
    code = "pl.Config.set_tbl_rows(99)\n" + FIG
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "set_tbl_rows" in message
    assert "shared module object" in message


def test_a_copied_palette_stays_writable():
    """`list(...)` makes a private palette: mutating it is the figure's business."""
    code = (
        "pal = list(px.colors.qualitative.Plotly)\n"
        "pal.append('hotpink')\n"
        "fig = px.scatter(df.to_pandas(), x='x', y='y', color_discrete_sequence=pal)"
    )
    ok, fig, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert ok, message
    assert fig is not None


def test_a_rebound_palette_stays_writable():
    """`scale = palette + [...]` rebinding (the += path) keeps its copy private."""
    code = (
        "scale = px.colors.qualitative.Plotly\n"
        "scale = scale + ['hotpink']\n"
        "fig = px.scatter(df.to_pandas(), x='x', y='y', color_discrete_sequence=scale)"
    )
    ok, fig, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert ok, message
    assert fig is not None


# --- memory cap --------------------------------------------------------------
#
# User code runs with RLIMIT_AS lowered to current usage + the configured
# budget (default from the cgroup limit, else 8 GiB, env DEPICTIO_CODE_MODE_MAX_MEMORY_MB), restored after.
# Only in a Celery prefork child (enable_memory_cap); the tests act as one.


@pytest.fixture
def prefork_child(monkeypatch):
    from depictio.api.v1.services.figure import code_executor as ce

    monkeypatch.setattr(ce, "_memory_cap_enabled", True)
    # The default budget is far above what these tests allocate (#1483).
    monkeypatch.setenv("DEPICTIO_CODE_MODE_MAX_MEMORY_MB", "1024")


def test_no_cap_outside_a_prefork_child(monkeypatch):
    """The API process and a threads pool run several figures at once: no cap."""
    import resource

    from depictio.api.v1.services.figure import code_executor as ce

    monkeypatch.setattr(ce, "_memory_cap_enabled", False)
    before = resource.getrlimit(resource.RLIMIT_AS)
    with ce._MemoryCap():
        assert resource.getrlimit(resource.RLIMIT_AS) == before


def test_no_resource_module_runs_code_uncapped(monkeypatch):
    """Pyodide and Windows have no ``resource`` module: figures still run."""
    import sys

    from depictio.api.v1.services.figure import code_executor as ce

    monkeypatch.setattr(ce, "_memory_cap_enabled", True)
    monkeypatch.setitem(sys.modules, "resource", None)
    with ce._MemoryCap() as cap:
        assert cap._capped is False


def test_no_cap_outside_a_prefork_child_needs_no_resource_module(monkeypatch):
    """Outside a prefork child the ``resource`` module is never imported."""
    import sys

    from depictio.api.v1.services.figure import code_executor as ce

    monkeypatch.setattr(ce, "_memory_cap_enabled", False)
    monkeypatch.setitem(sys.modules, "resource", None)
    with ce._MemoryCap() as cap:
        assert cap._capped is False


def test_linux_address_space_is_read_in_bytes(monkeypatch):
    """/proc/self/stat's vsize is already in bytes (no kB conversion)."""
    from depictio.api.v1.services.figure import code_executor as ce

    stat = b"1 (python) S " + b" ".join(b"0" for _ in range(19)) + b" 123456789 0 0"
    monkeypatch.setattr("builtins.open", lambda *a, **k: __import__("io").BytesIO(stat))
    assert ce._current_address_space_bytes() == 123456789


@pytest.mark.usefixtures("prefork_child")
def test_runaway_allocation_is_stopped():
    """A multi-GB list blows the budget and fails the figure, not the process."""
    code = "big = [0.0] * 400_000_000\n" + FIG
    ok, _, message = SimpleCodeExecutor().execute_code(code, _frame())
    assert not ok
    assert "MemoryError" in message


def test_rlimit_is_restored_after_a_run():
    import resource

    before = resource.getrlimit(resource.RLIMIT_AS)
    ok, _, _ = SimpleCodeExecutor().execute_code(FIG, _frame())
    assert ok
    assert resource.getrlimit(resource.RLIMIT_AS) == before


@pytest.mark.usefixtures("prefork_child")
def test_rlimit_is_restored_after_a_failure():
    import resource

    before = resource.getrlimit(resource.RLIMIT_AS)
    ok, _, _ = SimpleCodeExecutor().execute_code("big = [0.0] * 400_000_000\n" + FIG, _frame())
    assert not ok
    assert resource.getrlimit(resource.RLIMIT_AS) == before


def _cgroup_file(tmp_path, monkeypatch, content):
    from depictio.api.v1.services.figure import code_executor as ce

    path = tmp_path / "memory.max"
    if content is not None:
        path.write_text(content)
    monkeypatch.setattr(ce, "_CGROUP_MEMORY_FILES", (str(path),))
    monkeypatch.delenv("DEPICTIO_CODE_MODE_MAX_MEMORY_MB", raising=False)
    return ce


def test_default_cap_without_a_cgroup_limit(tmp_path, monkeypatch):
    for content in (None, "max\n", str(1 << 62)):
        ce = _cgroup_file(tmp_path, monkeypatch, content)
        assert ce._code_mode_max_memory_mb() == 8192


def test_default_cap_follows_the_cgroup_limit(tmp_path, monkeypatch):
    ce = _cgroup_file(tmp_path, monkeypatch, str(16 * 1024**3))
    assert ce._code_mode_max_memory_mb() == 16384
    # a tiny container still gets room for the allocators' reservations
    ce = _cgroup_file(tmp_path, monkeypatch, str(256 * 1024**2))
    assert ce._code_mode_max_memory_mb() == 1024


def test_env_override_wins_over_the_cgroup_limit(tmp_path, monkeypatch):
    ce = _cgroup_file(tmp_path, monkeypatch, str(16 * 1024**3))
    monkeypatch.setenv("DEPICTIO_CODE_MODE_MAX_MEMORY_MB", "2048")
    assert ce._code_mode_max_memory_mb() == 2048


def test_invalid_cap_setting_falls_back_to_the_default(tmp_path, monkeypatch):
    ce = _cgroup_file(tmp_path, monkeypatch, None)
    monkeypatch.setenv("DEPICTIO_CODE_MODE_MAX_MEMORY_MB", "not-a-number")
    assert ce._code_mode_max_memory_mb() == 8192
    monkeypatch.setenv("DEPICTIO_CODE_MODE_MAX_MEMORY_MB", "0")
    assert ce._code_mode_max_memory_mb() == 8192


# --- malloc arenas under the cap ---------------------------------------------
#
# RLIMIT_AS counts reserved address space. On glibc each new thread reserves a
# 64 MiB malloc arena (+ an 8 MiB stack), and pyarrow/polars size their thread
# pools by the host's cores, so on a big node ``to_pandas`` alone overruns the
# 1 GiB growth budget: ``ArrowMemoryError: malloc of size N failed`` or a
# SIGABRT of the child (``std::system_error``). ``enable_memory_cap`` therefore
# caps the number of arenas.

_THREADS_UNDER_CAP = """
import resource, sys, threading
from depictio.api.v1.services.figure import code_executor as ce

if sys.argv[1] == "capped":
    ce.enable_memory_cap()
now = ce._current_address_space_bytes()
resource.setrlimit(resource.RLIMIT_AS, (now + 512 * 1024 * 1024, resource.RLIM_INFINITY))
n = 24
barrier = threading.Barrier(n)
def work():
    buf = bytearray(100_000)  # > pymalloc's limit: goes through glibc malloc
    barrier.wait(timeout=30)
    del buf
threads = [threading.Thread(target=work, daemon=True) for _ in range(n)]
for t in threads:
    t.start()
for t in threads:
    t.join(timeout=60)
print("ok")
"""


def _run_threads_under_cap(mode: str, env_extra: dict[str, str] | None = None):
    import subprocess
    import sys

    env = {k: v for k, v in os.environ.items() if k != "MALLOC_ARENA_MAX"}
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, "-c", _THREADS_UNDER_CAP, mode],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )


@pytest.mark.skipif(
    not __import__("sys").platform.startswith("linux"), reason="glibc malloc arenas are Linux-only"
)
def test_many_threads_fit_in_the_budget_once_arenas_are_capped():
    """24 threads each allocating (a 48-core node's pools) stay within +512 MiB."""
    result = _run_threads_under_cap("capped")
    assert result.returncode == 0, result.stderr[-500:]
    assert "ok" in result.stdout


def test_arena_cap_defers_to_malloc_arena_max_and_rejects_nonsense(monkeypatch):
    from depictio.api.v1.services.figure import code_executor as ce

    monkeypatch.setenv("MALLOC_ARENA_MAX", "8")
    assert ce._limit_malloc_arenas() is False  # an explicit setting wins
    monkeypatch.delenv("MALLOC_ARENA_MAX")
    monkeypatch.setenv("DEPICTIO_CODE_MODE_MALLOC_ARENAS", "0")
    assert ce._limit_malloc_arenas() is False  # 0 switches it off
