"""The files a recipe's glob sources read, recorded with its commit.

The lineage card lists them, so they are taken from what the engine opened, on
every execution path: whole, per run, a batch at a time, and recomputed over
every run. These tests drive ``process_recipe_data_collection`` end to end,
with the Delta write redirected to a local folder and the API stubbed.
"""

from __future__ import annotations

from types import ModuleType, SimpleNamespace

import polars as pl
import pytest

import depictio.recipes as recipes
from depictio.cli.cli.utils import deltatables, run_roots
from depictio.cli.cli.utils.data_root import data_root_for
from depictio.cli.cli.utils.run_roots import RunRoot
from depictio.models.models.s3 import PolarsStorageOptions
from depictio.models.models.transforms import RecipeSource


def _recipe(*, streams: bool = False) -> ModuleType:
    module = ModuleType("fake_recipe")
    module.SOURCES = [  # type: ignore[attr-defined]
        RecipeSource(ref="slices", glob_pattern="lfc/slice*.csv", format="csv"),
        RecipeSource(ref="extra", glob_pattern="extra/*.csv", format="csv", optional=True),
        RecipeSource(ref="sheet", path="sheet.csv", format="csv"),
    ]
    module.OUTPUT_SCHEMA = {"v": pl.Int64}  # type: ignore[attr-defined]
    module.transform = lambda sources: sources["slices"].select("v")  # type: ignore[attr-defined]
    if streams:

        def transform_batches(sources):
            yield sources["slices"].select("v")

        module.transform_batches = transform_batches  # type: ignore[attr-defined]
    return module


def _write_run(folder) -> None:
    """Two files with rows, one of no bytes and one holding its header only."""
    (folder / "lfc").mkdir(parents=True)
    (folder / "lfc" / "slice1.csv").write_text("v\n1\n")
    (folder / "lfc" / "slice2.csv").write_text("v\n2\n")
    (folder / "lfc" / "slice3.csv").touch()
    (folder / "lfc" / "slice4.csv").write_text("v\n")
    (folder / "sheet.csv").write_text("v\n1\n")


def _run_root(folder) -> RunRoot:
    location = str(folder)
    return RunRoot(tag=folder.name, root=data_root_for(location, None), location=location)


@pytest.fixture
def env(tmp_path, monkeypatch):
    for tag in ("run_a", "run_b"):
        _write_run(tmp_path / tag)
    state = SimpleNamespace(
        tmp=tmp_path,
        runs=[_run_root(tmp_path / tag) for tag in ("run_a", "run_b")],
        upserts=[],
        module=_recipe(),
        scope=None,
    )
    table = str(tmp_path / "table")

    monkeypatch.setattr(recipes, "load_recipe", lambda name, version=None: state.module)
    monkeypatch.setattr(run_roots, "iter_run_roots", lambda location, config=None: state.runs)
    monkeypatch.setattr(run_roots, "attach_scope", lambda *a, **k: None)
    monkeypatch.setattr(
        deltatables,
        "turn_S3_config_into_polars_storage_options",
        lambda s3: PolarsStorageOptions(
            endpoint_url="http://localhost:9000", aws_access_key_id="k", aws_secret_access_key="s"
        ),
    )
    monkeypatch.setattr(deltatables, "delta_table_stats", lambda *a, **k: (123, None))

    for name in ("write_delta_frames", "write_delta_table"):
        original = getattr(deltatables, name)

        def local(*args, _original=original, **kwargs):
            kwargs["destination_file"] = table
            return _original(*args, **kwargs)

        monkeypatch.setattr(deltatables, name, local)

    def upsert(**kwargs):
        state.upserts.append(kwargs)
        return SimpleNamespace(status_code=200, json=lambda: {"result": "success"})

    monkeypatch.setattr(deltatables, "api_upsert_deltatable", upsert)
    return state


def _recorded(env) -> list[tuple]:
    """Process the collection and return what its upsert recorded."""
    data_collection = SimpleNamespace(
        id="64b000000000000000000001",
        data_collection_tag="profile",
        config=SimpleNamespace(
            type="table",
            transform=SimpleNamespace(
                recipe="fake/recipe.py",
                source_overrides=None,
                params=None,
                scope=env.scope,
                run_params=None,
            ),
            dc_specific_properties={},
        ),
    )
    workflow = SimpleNamespace(data_location=object(), data_collections=[], version=None)
    config = SimpleNamespace(s3_storage=SimpleNamespace(bucket="bucket"), user=None)
    result = deltatables.process_recipe_data_collection(
        data_collection,  # type: ignore[arg-type]
        config,  # type: ignore[arg-type]
        workflow=workflow,
        command_parameters={},
    )
    assert result["result"] == "success", result
    (upsert,) = env.upserts
    return [
        (e["ref"], e["run_tag"], e["files"], e["total"])
        for e in upsert["delta_provenance"]["source_files"]
    ]


def _slices(env, tag: str) -> tuple:
    folder = env.tmp / tag / "lfc"
    return ("slices", tag, [str(folder / "slice1.csv"), str(folder / "slice2.csv")], 2)


def _expected(env, *tags: str) -> list[tuple]:
    # The optional glob matched nothing: recorded as such, not left unknown.
    return [e for tag in tags for e in (_slices(env, tag), ("extra", tag, [], 0))]


@pytest.mark.parametrize("streams", [False, True])
def test_each_runs_files_are_recorded(env, streams):
    env.module = _recipe(streams=streams)
    assert _recorded(env) == _expected(env, "run_a", "run_b")


def test_a_recipe_over_every_run_records_the_runs_it_read(env):
    env.scope = "aggregate"
    assert _recorded(env) == _expected(env, "run_a", "run_b")


@pytest.mark.parametrize("scope", [None, "aggregate"])
def test_a_skipped_run_records_no_file(env, scope):
    """Its glob was read before the missing file was found: it fed no row."""
    env.scope = scope
    (env.tmp / "run_b" / "sheet.csv").unlink()
    assert _recorded(env) == _expected(env, "run_a")


def test_a_capped_list_keeps_the_true_total(env, monkeypatch):
    monkeypatch.setattr("depictio.models.models.deltatables.MAX_SOURCE_FILES", 3)
    recorded = [e for e in _recorded(env) if e[0] == "slices"]
    assert [(tag, len(files), total) for _, tag, files, total in recorded] == [
        ("run_a", 2, 2),
        ("run_b", 1, 2),
    ]


@pytest.mark.parametrize("streams", [False, True])
def test_without_a_run_the_files_belong_to_none(env, monkeypatch, streams):
    env.module = _recipe(streams=streams)
    env.runs = []
    monkeypatch.chdir(env.tmp / "run_a")
    assert _recorded(env) == [
        (ref, None, files, total) for ref, _, files, total in _expected(env, "run_a")
    ]
