"""Components the composer sets aside travel with the dashboard but are never placed.

`DashboardDataLite.set_aside` holds valid definitions with no grid slot. They share
the tab's id namespace with `components`, so an id derived from a tag stays unique
across both, and `to_full` / `from_full` carry them as `set_aside_metadata`.
"""

from __future__ import annotations

import pytest

from depictio.models.components.lite import index_from_tag
from depictio.models.models.dashboards import DashboardData, DashboardDataLite

_YAML = """
title: "Fixture"
project_tag: "demo"
components:
  - tag: count-card
    component_type: card
    workflow_tag: python/wf
    data_collection_tag: dc
    aggregation: count
    column_name: variety
    column_type: object
    title: "Count"
    layout: {x: 0, y: 0, w: 4, h: 2}
set_aside:
  - tag: spare-scatter
    component_type: figure
    workflow_tag: python/wf
    data_collection_tag: dc
    visu_type: scatter
    figure_params: {x: a, y: b}
    title: "Spare scatter"
"""

_NO_SET_ASIDE = _YAML.split("set_aside:")[0]


def _child(text: str, title: str = "Petal") -> str:
    return f"is_main_tab: false\nparent_dashboard_tag: Fixture\n{text.replace('Fixture', title, 1)}"


def test_to_full_carries_set_aside_with_derived_ids_and_no_layout() -> None:
    full = DashboardDataLite.from_yaml(_YAML).to_full()

    assert [c["title"] for c in full["stored_metadata"]] == ["Count"]
    (aside,) = full["set_aside_metadata"]
    assert aside["title"] == "Spare scatter" and aside["visu_type"] == "scatter"
    assert aside["dict_kwargs"] == {"x": "a", "y": "b"}
    assert aside["index"] == index_from_tag("spare-scatter")
    placed = {
        item["i"]
        for key in ("left_panel_layout_data", "right_panel_layout_data")
        for item in full[key]
    }
    assert placed == {f"box-{full['stored_metadata'][0]['index']}"}


def test_a_child_tab_scopes_its_set_aside_ids_by_its_title() -> None:
    full = DashboardDataLite.from_yaml(_child(_YAML)).to_full()

    assert full["set_aside_metadata"][0]["index"] == index_from_tag("spare-scatter", "Petal")
    ids = [c["index"] for c in [*full["stored_metadata"], *full["set_aside_metadata"]]]
    assert len(set(ids)) == len(ids)


def test_a_tag_may_not_repeat_across_components_and_set_aside() -> None:
    text = _YAML.replace("tag: spare-scatter", "tag: count-card")

    with pytest.raises(ValueError, match="tags must be unique within a tab.*'count-card'"):
        DashboardDataLite.from_yaml(text)


def test_a_set_aside_component_is_validated_like_a_placed_one() -> None:
    text = _YAML.replace("visu_type: scatter", "visu_type: not-a-chart")

    with pytest.raises(ValueError, match="spare-scatter"):
        DashboardDataLite.from_yaml(text)


def test_an_empty_set_aside_is_not_exported() -> None:
    lite = DashboardDataLite.from_yaml(_NO_SET_ASIDE)

    assert lite.set_aside == []
    assert "set_aside" not in lite.to_yaml()
    assert DashboardDataLite.from_yaml(_YAML).to_yaml().count("set_aside:") == 1


def test_from_full_reads_set_aside_metadata_back_and_the_round_trip_is_stable() -> None:
    full = DashboardDataLite.from_yaml(_YAML).to_full()

    lite = DashboardDataLite.from_full(full)
    assert [c["tag"] if isinstance(c, dict) else c.tag for c in lite.set_aside]
    assert len(lite.components) == 1 and len(lite.set_aside) == 1

    again = DashboardDataLite.from_yaml(lite.to_yaml()).to_full()
    assert [c["index"] for c in again["set_aside_metadata"]] == [
        c["index"] for c in full["set_aside_metadata"]
    ]
    assert [c["index"] for c in again["stored_metadata"]] == [
        c["index"] for c in full["stored_metadata"]
    ]
    # A set-aside entry exports no layout: it has no slot.
    (aside_yaml,) = DashboardDataLite.from_yaml(lite.to_yaml()).set_aside
    aside = aside_yaml if isinstance(aside_yaml, dict) else aside_yaml.model_dump()
    assert not aside.get("layout")


def test_the_full_model_serialises_set_aside_object_ids_to_strings() -> None:
    from bson import ObjectId

    dc_id = ObjectId()
    data = DashboardData.model_construct(
        set_aside_metadata=[{"index": "x", "dc_id": dc_id}], stored_metadata=[]
    )

    dumped = data.model_dump(include={"set_aside_metadata"})
    assert dumped["set_aside_metadata"][0]["dc_id"] == str(dc_id)
    assert "set_aside_metadata" in DashboardData.model_fields


def test_the_import_keeps_a_set_aside_tag_derived_id() -> None:
    """`_regenerate_component_indices` must leave a tag-derived set-aside id alone."""
    pytest.importorskip("fastapi")
    from depictio.api.v1.endpoints.dashboards_endpoints.routes import (
        _regenerate_component_indices,
        _tag_derived_indices,
    )

    lite = DashboardDataLite.from_yaml(_YAML)
    full = lite.to_full()
    expected = full["set_aside_metadata"][0]["index"]
    assert expected in _tag_derived_indices(lite)

    _regenerate_component_indices(full, keep_indices=_tag_derived_indices(lite))
    assert full["set_aside_metadata"][0]["index"] == expected

    # Without the keep list a UUID-like set-aside id is regenerated, as a placed one is.
    _regenerate_component_indices(full)
    assert full["set_aside_metadata"][0]["index"] != expected
