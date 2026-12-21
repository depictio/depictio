"""The `strandseq` kind: role contract, config validation and the shipped example.

The view reads one row per cell and bin, with the two strands' counts in two
columns. The failure modes worth pinning are binding Watson and Crick to the
same column (a flat mirrored plot), a bin table whose counts are text, and the
showcase dashboard drifting from the data it names.
"""

from __future__ import annotations

import csv
import gzip
from pathlib import Path

import polars as pl
import pytest
import yaml
from pydantic import TypeAdapter, ValidationError

from depictio.models.components.advanced_viz.configs import StrandseqConfig, VizConfig
from depictio.models.components.advanced_viz.sampling import KIND_SAMPLING_POLICY
from depictio.models.components.advanced_viz.schemas import (
    CANONICAL_SCHEMAS,
    KIND_METADATA,
    suggest_viz_kinds,
    validate_binding,
)

EXAMPLE = Path(__file__).resolve().parents[2] / "projects" / "init" / "genome_tracks_examples"

SCHEMA = {
    "cell": "String",
    "chrom": "String",
    "start": "Int64",
    "end": "Int64",
    "watson": "Int64",
    "crick": "Int64",
    "state": "String",
    "sv_call": "String",
    "sv_color": "String",
}


def _config(**overrides) -> StrandseqConfig:
    return StrandseqConfig(**overrides)


def test_kind_is_registered_with_a_sampling_policy_and_metadata():
    assert set(CANONICAL_SCHEMAS["strandseq"]) == {
        "cell",
        "chr",
        "start",
        "end",
        "watson",
        "crick",
    }
    # Bins are the content: a uniform sample leaves holes read as deletions.
    assert KIND_SAMPLING_POLICY["strandseq"] == "none"
    assert KIND_METADATA["strandseq"]["label"]


def test_defaults_bind_the_example_schema_cleanly():
    config = _config(state_col="state", sv_col="sv_call", sv_color_col="sv_color")
    assert validate_binding(config, SCHEMA) == []


def test_missing_and_mistyped_columns_are_named():
    errors = validate_binding(_config(), {**SCHEMA, "watson": "String"})
    assert any(e.role == "watson" and "dtype" in e.reason for e in errors)
    errors = validate_binding(_config(crick_col="reverse"), SCHEMA)
    assert any(e.role == "crick" and "not in DC" in e.reason for e in errors)


def test_optional_columns_are_checked_only_when_bound():
    assert validate_binding(_config(), {k: v for k, v in SCHEMA.items() if k != "state"}) == []
    errors = validate_binding(
        _config(state_col="state"), {k: v for k, v in SCHEMA.items() if k != "state"}
    )
    assert [e.role for e in errors] == ["state"]


def test_watson_and_crick_cannot_share_a_column():
    with pytest.raises(ValidationError, match="both bind column 'counts'"):
        _config(watson_col="counts", crick_col="counts")


def test_sv_colour_needs_the_sv_call():
    with pytest.raises(ValidationError, match="sv_color_col needs sv_col"):
        _config(sv_color_col="sv_color")


@pytest.mark.parametrize(
    "bad",
    [
        {"max_cells": 0},
        {"max_cells": 25},
        {"lane_height": 10},
        {"state_threshold": 0.5},
        {"y_scale": "log"},
        {"default_region": "chr8:abc-def"},
        {"unknown_key": 1},
    ],
)
def test_out_of_range_settings_are_refused(bad):
    with pytest.raises(ValidationError):
        _config(**bad)


def test_initial_cells_are_unique_and_fit_the_cap():
    with pytest.raises(ValidationError, match="twice"):
        _config(initial_cells=["a", "a"])
    with pytest.raises(ValidationError, match="more than"):
        _config(max_cells=2, initial_cells=["a", "b", "c"])


def test_config_is_part_of_the_viz_config_union():
    parsed = TypeAdapter(VizConfig).validate_python(
        {"viz_kind": "strandseq", "default_region": "chr8:6,000,000-14,000,000"}
    )
    assert isinstance(parsed, StrandseqConfig)


def test_the_picker_recommends_the_kind_for_a_bin_table():
    ranked = suggest_viz_kinds(SCHEMA)
    assert "strandseq" in [s.viz_kind for s in ranked[:6]], [s.viz_kind for s in ranked[:8]]


def test_bins_dtype_roles_follow_polars_names():
    frame = pl.DataFrame({"cell": ["a"], "watson": [3.0], "crick": [4]})
    assert str(frame["watson"].dtype) in CANONICAL_SCHEMAS["strandseq"]["watson"]


class TestShippedExample:
    """`genome_tracks_examples` must stay consistent with its bins table."""

    def _rows(self):
        with gzip.open(EXAMPLE / "data" / "strandseq" / "bins.tsv.gz", "rt") as f:
            return list(csv.DictReader(f, delimiter="\t"))

    def test_bins_have_the_columns_the_dashboard_binds(self):
        rows = self._rows()
        assert set(rows[0]) == set(SCHEMA)
        assert len({r["cell"] for r in rows}) == 12
        assert {r["state"] for r in rows} == {"WW", "WC", "CC"}

    def test_cells_exist_in_the_cell_table(self):
        with open(EXAMPLE / "data" / "strandseq" / "cells.tsv") as f:
            cells = {r["cell"] for r in csv.DictReader(f, delimiter="\t")}
        assert {r["cell"] for r in self._rows()} <= cells

    def test_dashboard_component_validates_against_the_bins(self):
        doc = yaml.safe_load((EXAMPLE / "dashboards" / "strandseq.yaml").read_text())
        comp = next(c for c in doc["components"] if c.get("viz_kind") == "strandseq")
        config = TypeAdapter(VizConfig).validate_python(comp["config"])
        assert validate_binding(config, SCHEMA) == []
        assert comp["data_collection_tag"] == "strandseq_bins"
