"""The recipe inputs an ingestion report lists for a transformed collection."""

from unittest.mock import patch

import pytest

from depictio.api.v1.endpoints.projects_endpoints.ingestion_report import (
    _dc_source_inputs,
    _recipe_doc,
    _recipe_inputs,
)
from depictio.models.models.transforms import RecipeSource


class _Source:
    def __init__(self, ref: str, path: str):
        self.ref, self.path, self.dc_ref = ref, path, None


class _Recipe:
    """Taxa per group.

    One row per taxon, one
    column per group.

    Details nobody reads."""

    SOURCES = [_Source("samplesheet", "input/samplesheet.csv")]


class _CollectionSource:
    def __init__(self, dc_ref: str):
        self.ref, self.path, self.dc_ref = dc_ref, None, dc_ref


class _DerivedRecipe:
    SOURCES = [_CollectionSource("taxonomy"), _Source("samplesheet", "input/samplesheet.csv")]


def _inputs(override, data_root):
    config = {
        "source": "transformed",
        "transform": {"recipe": "nf-core/test/samples.py", "source_overrides": override},
    }
    with patch("depictio.recipes.load_recipe", return_value=_Recipe):
        return _dc_source_inputs(config, data_root)


def test_a_relative_source_is_joined_onto_the_data_root_unprobed(tmp_path, monkeypatch):
    """A shared server does not look at its disk for it: the data root is the
    project's word too, so ``../etc/hosts`` would be an oracle."""
    monkeypatch.delenv("DEPICTIO_LOCAL_DATA_ROOTS", raising=False)
    (tmp_path / "real").mkdir()
    (tmp_path / "run").symlink_to(tmp_path / "real")
    assert _inputs({}, str(tmp_path / "run")) == [str(tmp_path / "run" / "input/samplesheet.csv")]
    assert _inputs({"samplesheet": "../etc/hosts"}, "/usr") == ["/etc/hosts"]


def test_under_depictio_local_a_source_below_a_root_is_resolved(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPICTIO_CONTEXT", "server")
    monkeypatch.setenv("DEPICTIO_AUTH_SINGLE_USER_MODE", "true")
    monkeypatch.setenv("DEPICTIO_LOCAL_DATA_ROOTS", str(tmp_path))
    (tmp_path / "run" / "input").mkdir(parents=True)
    (tmp_path / "run" / "input" / "samplesheet.csv").write_text("sample\n")
    assert _inputs({}, str(tmp_path / "run")) == [
        str((tmp_path / "run" / "input" / "samplesheet.csv").resolve())
    ]
    assert _inputs({}, "s3://bucket/run") == ["s3://bucket/run/input/samplesheet.csv"]


def test_an_override_outside_the_root_is_shown_as_stored(tmp_path):
    """Not joined onto the root, and not probed on this server's disk: a
    symlink's target or a file's existence is not the reader's to learn."""
    target = tmp_path / "real.csv"
    target.write_text("sample\n")
    link = tmp_path / "link.csv"
    link.symlink_to(target)
    root = str(tmp_path / "run")
    assert _inputs({"samplesheet": str(link)}, root) == [str(link)]
    assert _inputs({"samplesheet": "https://example.org/sheet.csv"}, root) == [
        "https://example.org/sheet.csv"
    ]


def test_a_recipe_is_described_by_its_docstring_title_and_first_paragraph():
    with patch("depictio.recipes.load_recipe", return_value=_Recipe):
        assert _recipe_doc("nf-core/test/samples.py") == (
            "Taxa per group.",
            "One row per taxon, one column per group.",
        )
    assert _recipe_doc(None) == (None, None)


def test_recipe_inputs_name_collections_and_files_apart():
    config = {"source": "transformed", "transform": {"recipe": "r.py"}}
    with patch("depictio.recipes.load_recipe", return_value=_DerivedRecipe):
        inputs = _recipe_inputs(config, "/usr")
    assert [(i.kind, i.name, i.path) for i in inputs] == [
        ("collection", "taxonomy", None),
        ("file", "samplesheet.csv", "/usr/input/samplesheet.csv"),
    ]


class _GlobRecipe:
    SOURCES = [
        RecipeSource(ref="lfc", glob_pattern="qiime2/ancombc/lfc_slice*.csv"),
        RecipeSource(ref="adonis", glob_pattern="qiime2/adonis/*/adonis.tsv"),
        RecipeSource(ref="peptides", glob_pattern="*.tsv"),
    ]


def _glob_inputs(data_root, **transform):
    config = {"source": "transformed", "transform": {"recipe": "r.py", **transform}}
    with patch("depictio.recipes.load_recipe", return_value=_GlobRecipe):
        return (
            [(i.kind, i.name, i.path) for i in _recipe_inputs(config, data_root)],
            _dc_source_inputs(config, data_root),
        )


@pytest.mark.parametrize("data_root", ["/data/run", "s3://bucket/run"])
def test_a_glob_source_is_listed_as_its_pattern_under_the_data_root(data_root, monkeypatch):
    """Never expanded. The name keeps enough folders to say which files: a bare
    ``adonis.tsv`` or ``*.tsv`` would not."""
    monkeypatch.delenv("DEPICTIO_LOCAL_DATA_ROOTS", raising=False)
    paths = [
        f"{data_root}/qiime2/ancombc/lfc_slice*.csv",
        f"{data_root}/qiime2/adonis/*/adonis.tsv",
        f"{data_root}/*.tsv",
    ]
    names = ["lfc_slice*.csv", "adonis/*/adonis.tsv", "run/*.tsv"]
    inputs, source_inputs = _glob_inputs(data_root)
    assert inputs == [("pattern", name, path) for name, path in zip(names, paths)]
    assert source_inputs == paths


def test_a_glob_override_replaces_the_recipe_pattern(monkeypatch):
    """As stored: a ``SourceOverride`` dump holds both keys, one of them None."""
    monkeypatch.delenv("DEPICTIO_LOCAL_DATA_ROOTS", raising=False)
    overrides = {"lfc": {"path": None, "glob_pattern": "artic/lfc_*.csv"}}
    inputs, source_inputs = _glob_inputs("/data/run", source_overrides=overrides)
    assert inputs[0] == ("pattern", "lfc_*.csv", "/data/run/artic/lfc_*.csv")
    assert source_inputs[0] == "/data/run/artic/lfc_*.csv"


def test_a_materialized_collection_lists_no_pattern():
    assert _glob_inputs("/data/run", materialized=True) == ([], [])


def test_two_sources_reading_the_same_files_are_one_input(monkeypatch):
    """``bambu/counts_gene.py`` reads its header and its rows from one glob."""
    monkeypatch.delenv("DEPICTIO_LOCAL_DATA_ROOTS", raising=False)
    overrides = {"adonis": {"glob_pattern": "qiime2/ancombc/lfc_slice*.csv"}}
    inputs, source_inputs = _glob_inputs("/data/run", source_overrides=overrides)
    assert [name for _, name, _ in inputs] == ["lfc_slice*.csv", "run/*.tsv"]
    assert len(source_inputs) == 2
