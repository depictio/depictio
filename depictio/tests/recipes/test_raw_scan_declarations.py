"""The raw scans recipes declare (``RecipeSource.raw_scan``) are the ones the templates use.

A recipe reading another collection (``dc_ref``) over headerless or commented text files
declares the scan the composer builds that collection with. The hand-made templates
declare the same scans by hand and are the validated ones, so the two must agree.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from depictio.models.components.advanced_viz.catalog import load_catalog_entries
from depictio.models.models.transforms import RawScan, RecipeSource
from depictio.recipes import load_recipe

PROJECTS = Path(__file__).resolve().parents[2] / "projects" / "nf-core"
PATH_COLUMN_KEYS = {"include_file_paths"}


def _declared() -> dict[str, tuple[str, str, RawScan]]:
    """``dc_ref`` tag -> (recipe, source ref, scan) for every catalog recipe declaring one."""
    found: dict[str, tuple[str, str, RawScan]] = {}
    for entry in load_catalog_entries():
        for output in entry.outputs:
            if not output.recipe:
                continue
            for source in load_recipe(output.recipe).SOURCES:
                if source.raw_scan is not None and source.dc_ref:
                    found.setdefault(source.dc_ref, (output.recipe, source.ref, source.raw_scan))
    return found


DECLARED = _declared()


def test_the_recipes_that_need_a_scan_declare_one() -> None:
    assert {
        "seacr_peaks_raw",
        "seacr_fragment_lengths_raw",
        "seacr_frags_raw",
        "gtf_transcripts_raw",
        "tama_merge_bed_raw",
        "bedgraph_strand_index",
        "proteinfamilies_cluster_distribution_raw",
        "proteinfamilies_family_meta_raw",
        "prokka_summary_raw",
        "prokka_gff_raw",
    } <= set(DECLARED)


@pytest.mark.parametrize("tag", sorted(DECLARED))
def test_a_declared_scan_names_every_column_its_recipe_reads(tag: str) -> None:
    recipe, ref, scan = DECLARED[tag]
    source = next(s for s in load_recipe(recipe).SOURCES if s.ref == ref)
    path_column = source.source_path or "source_path"
    wanted = [c for c in (source.input_schema or {}) if c != path_column]
    if scan.new_columns:
        assert set(wanted) <= set(scan.new_columns), (recipe, set(wanted) - set(scan.new_columns))


def _template_scans() -> dict[str, dict[str, Any]]:
    """data collection tag -> polars_kwargs, over the hand-made nf-core templates."""
    out: dict[str, dict[str, Any]] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            tag = node.get("data_collection_tag")
            props = (node.get("config") or {}).get("dc_specific_properties") or {}
            if tag in DECLARED and props.get("polars_kwargs"):
                out.setdefault(tag, props["polars_kwargs"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for template in sorted(PROJECTS.glob("*/*/template.yaml")):
        walk(yaml.safe_load(template.read_text()))
    return out


TEMPLATE_SCANS = _template_scans()


@pytest.mark.parametrize("tag", sorted(TEMPLATE_SCANS))
def test_a_declared_scan_is_the_scan_the_hand_made_template_uses(tag: str) -> None:
    _, _, scan = DECLARED[tag]
    assert scan.polars_kwargs("source_path") == TEMPLATE_SCANS[tag]


def test_raw_scan_belongs_to_a_dc_ref_source() -> None:
    with pytest.raises(ValueError, match="dc_ref"):
        RecipeSource(ref="x", path="a.tsv", raw_scan=RawScan())
    assert RecipeSource(ref="x", dc_ref="y", raw_scan=RawScan()).raw_scan == RawScan()
