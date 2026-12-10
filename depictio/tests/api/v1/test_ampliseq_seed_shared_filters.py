"""The ampliseq seeds carry the filter panel the Day 1 lesson describes.

The Overview (main tab, 646b0f3c1e4a2d7f8e5b8ca2) declares three persistent filter
sections, so the left panel of every tab of the family reads: "Sample filters"
(Habitat, Sample ID), "Campaign design" (date, site) and "Environment" (collapsed,
the CTD probes). A persistent section fans out to the sibling tabs at read time
(`/cross_tab_components`), so the child tabs carry no interactive component of their
own for it. Dropping the sections or the components from the Overview, or pointing
them at a column the sample metadata lacks, would silently empty the panel.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

AMPLISEQ = Path(__file__).resolve().parents[4] / "depictio" / "projects" / "nf-core" / "ampliseq"
VERSIONS = ("2.18.0", "3.1.0")
MAIN_TAB_ID = "646b0f3c1e4a2d7f8e5b8ca2"
METADATA_DC_ID = "646b0f3c1e4a2d7f8e5b8ca5"
TABS = (
    "overview",
    "sampling_campaign",
    "environment",
    "multiqc",
    "alpha_diversity",
    "ordination",
    "community",
    "differential",
    "phylogeny",
)

# section -> (collapsed, {component index: (column, interactive type)})
EXPECTED = {
    "Sample filters": (
        False,
        {
            "sample-filters-group": ("habitat", "MultiSelect"),
            "sample-filters-sample": ("sample", "MultiSelect"),
        },
    ),
    "Campaign design": (
        False,
        {
            "ref-sampling-date": ("sampling_date", "DateRangePicker"),
            "ref-city": ("city", "MultiSelect"),
        },
    ),
    "Environment": (
        True,
        {
            "ref-ctd-temperature": ("ctd_temperature_c", "RangeSlider"),
            "ref-ctd-conductivity": ("ctd_conductivity_us_cm", "RangeSlider"),
            "ref-ctd-do": ("ctd_do_mg_l", "RangeSlider"),
            "ref-ctd-nitrate": ("ctd_nitrate_mg_l", "RangeSlider"),
        },
    ),
}


def _seed(version: str, tab: str) -> dict:
    return json.loads(
        (AMPLISEQ / version / ".db_seeds" / f"dashboard_{tab}.json").read_text(encoding="utf-8")
    )


def _oid(value) -> str:
    return value["$oid"] if isinstance(value, dict) else str(value)


@pytest.mark.parametrize("version", VERSIONS)
def test_nine_tabs_in_one_family(version: str) -> None:
    docs = {tab: _seed(version, tab) for tab in TABS}
    assert _oid(docs["overview"]["dashboard_id"]) == MAIN_TAB_ID
    assert docs["overview"]["is_main_tab"] is True
    ids = [_oid(d["dashboard_id"]) for d in docs.values()]
    assert len(set(ids)) == len(TABS)
    for tab, doc in docs.items():
        if tab != "overview":
            assert _oid(doc["parent_dashboard_id"]) == MAIN_TAB_ID, tab


@pytest.mark.parametrize("version", VERSIONS)
def test_overview_declares_the_three_persistent_filter_sections(version: str) -> None:
    doc = _seed(version, "overview")
    specs = {s["name"]: s for s in doc["filter_sections"]}
    assert {"Sample filters", "Campaign design", "Environment"} <= set(specs)
    for name, (collapsed, _) in EXPECTED.items():
        assert specs[name]["persistent"] is True, f"{name} must show on every tab"
        assert specs[name]["collapsed"] is collapsed, name

    interactive = {
        m["index"]: m for m in doc["stored_metadata"] if m.get("component_type") == "interactive"
    }
    for name, (_, members) in EXPECTED.items():
        in_section = {i for i, m in interactive.items() if m.get("section") == name}
        assert in_section == set(members), f"members of {name!r}"
        for index, (column, kind) in members.items():
            component = interactive[index]
            assert component["column_name"] == column, index
            assert component["interactive_component_type"] == kind, index
            assert component["data_collection_tag"] == "metadata", index
            assert _oid(component["dc_id"]) == METADATA_DC_ID, index


@pytest.mark.parametrize("version", VERSIONS)
def test_filter_columns_exist_in_the_sample_metadata(version: str) -> None:
    with (AMPLISEQ / version / "input" / "Metadata_full.tsv").open(encoding="utf-8") as fh:
        columns = set(next(csv.reader(fh, delimiter="\t")))
    for _, members in EXPECTED.values():
        for column, _ in members.values():
            assert column in columns


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize("tab", [t for t in TABS if t != "overview"])
def test_child_tabs_do_not_exclude_or_shadow_the_persistent_sections(
    version: str, tab: str
) -> None:
    """A child tab shows the panel through the fan-out: it must not rename or hide it."""
    doc = _seed(version, tab)
    own = {s["name"] for s in doc.get("filter_sections") or []}
    assert not own & set(EXPECTED), f"{tab} redeclares a persistent section"
    for spec in _seed(version, "overview")["filter_sections"]:
        if spec["name"] in EXPECTED:
            assert tab not in (spec.get("exclude_tabs") or [])
            assert doc["title"] not in (spec.get("exclude_tabs") or [])
