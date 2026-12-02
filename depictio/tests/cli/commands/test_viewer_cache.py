"""Viewer bundles shared across checkouts by the hash of their sources (#1486)."""

import os
import time

import pytest

from depictio.cli.cli import local_stack, viewer_cache
from depictio.cli.cli.local_stack import LocalStackError, viewer_outdated
from depictio.cli.cli.viewer_cache import (
    BUILD_HASH_FILE,
    cache_root,
    ensure_viewer,
    list_viewer_cache,
    viewer_sources_hash,
)

SOURCES = {
    "pnpm-lock.yaml": "lock",
    "depictio/viewer/package.json": "{}",
    "depictio/viewer/src/main.tsx": "render()",
    "packages/depictio-react-core/src/index.ts": "export {}",
    "depictio/models/components/advanced_viz/schemas.py": "X = 1",
    "depictio/projects/init/iris/dashboards/iris.yaml": "title: iris",
}


def _write(path, text="x", mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _age(root, mtime):
    for folder, _dirs, files in os.walk(root):
        os.utime(folder, (mtime, mtime))
        for f in files:
            os.utime(os.path.join(folder, f), (mtime, mtime))


def _checkout(root):
    _write(root / "pnpm-workspace.yaml")
    for name, text in SOURCES.items():
        _write(root / name, text)
    _age(root, time.time() - 3600)
    return root


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPICTIO_CACHE_DIR", str(tmp_path / "cache"))
    return tmp_path / "cache"


@pytest.fixture
def builds(monkeypatch):
    """A build_viewer that writes a bundle and records each call."""
    calls = []

    def build(workspace, log_path):
        calls.append(workspace)
        dist = workspace / "depictio" / "viewer" / "dist"
        _write(dist / "index.html", "<html>")
        _write(dist / "assets" / "main.js", "main()")

    monkeypatch.setattr(local_stack, "build_viewer", build)
    return calls


def _dist(root):
    return root / "depictio" / "viewer" / "dist"


def test_the_hash_is_the_sources_not_the_checkout_path(tmp_path):
    a, b = _checkout(tmp_path / "a"), _checkout(tmp_path / "b")

    assert viewer_sources_hash(a) == viewer_sources_hash(a) == viewer_sources_hash(b)


@pytest.mark.parametrize(
    "change",
    [
        lambda r: (r / "depictio/viewer/src/main.tsx").write_text("render(2)"),
        lambda r: _write(r / "depictio/viewer/src/new.ts", "y"),
        lambda r: (r / "depictio/viewer/src/main.tsx").unlink(),
        lambda r: (r / "depictio/viewer/src/main.tsx").rename(r / "depictio/viewer/src/m.tsx"),
    ],
    ids=["edit", "add", "delete", "rename"],
)
def test_the_hash_changes_with_the_sources(tmp_path, change):
    root = _checkout(tmp_path / "repo")
    before = viewer_sources_hash(root)

    change(root)

    assert viewer_sources_hash(root) != before


def test_files_the_build_does_not_read_leave_the_hash(tmp_path):
    root = _checkout(tmp_path / "repo")
    before = viewer_sources_hash(root)

    _write(root / "depictio/viewer/node_modules/react/index.js")
    _write(root / "depictio/viewer/dist/index.html")
    _write(root / "depictio/projects/init/iris/iris.csv")

    assert viewer_sources_hash(root) == before


def test_cache_root_resolution(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPICTIO_CACHE_DIR", str(tmp_path / "explicit"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert cache_root() == tmp_path / "explicit"
    monkeypatch.delenv("DEPICTIO_CACHE_DIR")
    assert cache_root() == tmp_path / "xdg" / "depictio"
    monkeypatch.delenv("XDG_CACHE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert cache_root() == tmp_path / "home" / ".cache" / "depictio"


def test_a_build_is_cached_and_stamped(tmp_path, cache, builds):
    root = _checkout(tmp_path / "repo")
    sources_hash = viewer_sources_hash(root)

    assert ensure_viewer(root, tmp_path / "log") == "built"

    assert builds == [root]
    assert (cache / "viewer" / sources_hash / "index.html").read_text() == "<html>"
    assert not (cache / "viewer" / sources_hash / BUILD_HASH_FILE).exists()
    assert (_dist(root) / BUILD_HASH_FILE).read_text().strip() == sources_hash
    assert viewer_outdated(root) is None
    [entry] = list_viewer_cache()
    assert entry.sources_hash == sources_hash and entry.size_bytes > 0


def test_another_checkout_of_the_same_sources_reuses_the_build(
    tmp_path, cache, builds, monkeypatch
):
    first, second = _checkout(tmp_path / "a"), _checkout(tmp_path / "b")
    # An earlier bundle of other sources, to be replaced whole.
    _write(_dist(second) / "assets" / "stale.js")
    ensure_viewer(first, tmp_path / "log")

    def no_build(*_args):
        raise AssertionError("built although the cache holds these sources")

    monkeypatch.setattr(local_stack, "build_viewer", no_build)
    assert ensure_viewer(second, tmp_path / "log") == "cache"

    dist = _dist(second)
    assert (dist / "assets" / "main.js").read_text() == "main()"
    assert not (dist / "assets" / "stale.js").exists()
    cached = cache / "viewer" / viewer_sources_hash(second) / "index.html"
    assert os.stat(dist / "index.html").st_ino == os.stat(cached).st_ino
    assert not [p for p in dist.parent.iterdir() if p.name.startswith(".dist-")]
    # The linked files carry the first checkout's mtimes: the stamp dates the bundle.
    assert viewer_outdated(second) is None


def test_a_hardlink_failure_falls_back_to_a_copy(tmp_path, cache, builds, monkeypatch):
    first, second = _checkout(tmp_path / "a"), _checkout(tmp_path / "b")
    ensure_viewer(first, tmp_path / "log")

    def cross_device(*_args):
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(viewer_cache.os, "link", cross_device)
    assert ensure_viewer(second, tmp_path / "log") == "cache"
    assert (_dist(second) / "index.html").read_text() == "<html>"


def test_a_touched_but_unchanged_source_is_up_to_date(tmp_path, cache, builds):
    root = _checkout(tmp_path / "repo")
    ensure_viewer(root, tmp_path / "log")
    future = time.time() + 60

    os.utime(root / "depictio/viewer/src/main.tsx", (future, future))
    assert viewer_outdated(root) is None

    (root / "depictio/viewer/src/main.tsx").write_text("render(2)")
    os.utime(root / "depictio/viewer/src/main.tsx", (future, future))
    assert viewer_outdated(root) == "depictio/viewer/src/main.tsx changed since the last build"


def test_a_failed_build_caches_nothing(tmp_path, cache, monkeypatch):
    root = _checkout(tmp_path / "repo")

    def fails(*_args):
        raise LocalStackError("pnpm run build failed")

    monkeypatch.setattr(local_stack, "build_viewer", fails)
    with pytest.raises(LocalStackError):
        ensure_viewer(root, tmp_path / "log")
    assert list_viewer_cache() == []
    assert not (_dist(root) / BUILD_HASH_FILE).exists()


def test_a_source_edited_during_the_build_is_not_cached(tmp_path, cache, monkeypatch):
    root = _checkout(tmp_path / "repo")

    def build_while_editing(workspace, _log):
        _write(_dist(workspace) / "index.html", "<html>")
        (workspace / "depictio/viewer/src/main.tsx").write_text("edited")

    monkeypatch.setattr(local_stack, "build_viewer", build_while_editing)
    assert ensure_viewer(root, tmp_path / "log") == "built"
    assert list_viewer_cache() == []
    assert not (_dist(root) / BUILD_HASH_FILE).exists()
