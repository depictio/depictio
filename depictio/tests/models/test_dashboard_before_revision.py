"""A revised tile keeps its earlier state, off the grid, next to the live tile.

`DashboardDataLite.before_revision` holds the tile as it was before the composer
revised it (tag `<live tag>--before`), mirroring `set_aside`: no layout, the tab's
id namespace, carried as `before_revision_metadata` in the full document.
"""

from __future__ import annotations

import pytest

from depictio.models.components.lite import index_from_tag
from depictio.models.models.dashboards import DashboardData, DashboardDataLite

_YAML = """
title: "Fixture"
project_tag: "demo"
components:
  - tag: cov-bar
    component_type: figure
    workflow_tag: python/wf
    data_collection_tag: dc
    visu_type: bar
    figure_params: {x: a, y: b, color: arm}
    title: "Coverage by arm"
    layout: {x: 0, y: 0, w: 6, h: 4}
before_revision:
  - tag: cov-bar--before
    component_type: figure
    workflow_tag: python/wf
    data_collection_tag: dc
    visu_type: bar
    figure_params: {x: a, y: b}
    title: "Coverage"
"""

_NO_BEFORE = _YAML.split("before_revision:")[0]


def _child(text: str, title: str = "Petal") -> str:
    return f"is_main_tab: false\nparent_dashboard_tag: Fixture\n{text.replace('Fixture', title, 1)}"


def test_to_full_carries_the_before_copy_with_a_distinct_id_and_no_layout() -> None:
    full = DashboardDataLite.from_yaml(_YAML).to_full()

    (live,) = full["stored_metadata"]
    (before,) = full["before_revision_metadata"]
    assert before["title"] == "Coverage" and before["dict_kwargs"] == {"x": "a", "y": "b"}
    assert before["index"] == index_from_tag("cov-bar--before")
    assert before["index"] != live["index"]
    assert full["set_aside_metadata"] == []
    placed = {
        item["i"]
        for key in ("left_panel_layout_data", "right_panel_layout_data")
        for item in full[key]
    }
    assert placed == {f"box-{live['index']}"}


def test_a_child_tab_scopes_the_before_ids_by_its_title() -> None:
    full = DashboardDataLite.from_yaml(_child(_YAML)).to_full()

    assert full["before_revision_metadata"][0]["index"] == index_from_tag(
        "cov-bar--before", "Petal"
    )
    ids = [c["index"] for c in [*full["stored_metadata"], *full["before_revision_metadata"]]]
    assert len(set(ids)) == len(ids)


def test_the_before_tag_may_not_repeat_a_placed_tag() -> None:
    text = _YAML.replace("tag: cov-bar--before", "tag: cov-bar")

    with pytest.raises(ValueError, match="tags must be unique within a tab.*'cov-bar'"):
        DashboardDataLite.from_yaml(text)


def test_a_before_copy_is_validated_like_a_placed_one() -> None:
    text = _YAML.replace(
        'visu_type: bar\n    figure_params: {x: a, y: b}\n    title: "Coverage"',
        'visu_type: not-a-chart\n    figure_params: {x: a, y: b}\n    title: "Coverage"',
    )

    with pytest.raises(ValueError, match="cov-bar--before"):
        DashboardDataLite.from_yaml(text)


def test_an_empty_before_revision_is_not_exported() -> None:
    lite = DashboardDataLite.from_yaml(_NO_BEFORE)

    assert lite.before_revision == []
    assert "before_revision" not in lite.to_yaml()
    assert DashboardDataLite.from_yaml(_YAML).to_yaml().count("before_revision:") == 1


def test_export_writes_the_before_copy_back_and_the_round_trip_is_stable() -> None:
    full = DashboardDataLite.from_yaml(_YAML).to_full()

    lite = DashboardDataLite.from_full(full)
    assert len(lite.components) == 1 and len(lite.before_revision) == 1 and not lite.set_aside
    (before,) = lite.before_revision
    before = before if isinstance(before, dict) else before.model_dump()
    # A stored component keeps no tag, so the export writes a generated one.
    assert before["title"] == "Coverage" and not before.get("layout")

    again = DashboardDataLite.from_yaml(lite.to_yaml()).to_full()
    assert [c["index"] for c in again["before_revision_metadata"]] == [
        c["index"] for c in full["before_revision_metadata"]
    ]
    assert [c["index"] for c in again["stored_metadata"]] == [
        c["index"] for c in full["stored_metadata"]
    ]


def test_the_full_model_serialises_before_object_ids_to_strings() -> None:
    from bson import ObjectId

    dc_id = ObjectId()
    data = DashboardData.model_construct(
        before_revision_metadata=[{"index": "x", "dc_id": dc_id}], stored_metadata=[]
    )

    dumped = data.model_dump(include={"before_revision_metadata"})
    assert dumped["before_revision_metadata"][0]["dc_id"] == str(dc_id)
    assert "before_revision_metadata" in DashboardData.model_fields


def test_the_import_keeps_a_before_copy_tag_derived_id() -> None:
    pytest.importorskip("fastapi")
    from depictio.api.v1.endpoints.dashboards_endpoints.routes import (
        _regenerate_component_indices,
        _tag_derived_indices,
    )

    lite = DashboardDataLite.from_yaml(_YAML)
    full = lite.to_full()
    expected = full["before_revision_metadata"][0]["index"]
    assert expected in _tag_derived_indices(lite)

    _regenerate_component_indices(full, keep_indices=_tag_derived_indices(lite))
    assert full["before_revision_metadata"][0]["index"] == expected
