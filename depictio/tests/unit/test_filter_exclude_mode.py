"""Include / Exclude mode of a categorical filter (#1396).

A filter reads ``exclude`` (top-level, or ``metadata.exclude`` for a split's
"Other" panel): the selected values are removed and every other row is kept,
whatever values arrive later. Absent means include, so nothing stored changes.
"""

import polars as pl
import pytest

from depictio.api.v1 import filter_links
from depictio.api.v1.deltatables_utils import (
    _generate_filter_hash,
    clean_filter_payload,
    filter_excludes,
    process_metadata_and_filter,
)
from depictio.models.components.lite import InteractiveLiteComponent
from depictio.models.models.dashboards import DashboardDataLite

pytestmark = pytest.mark.no_db

SRC = "6a1954189fa2f2d1ffc39c76"
TGT = "6a19541e70f089f587c39c99"
FRAME = pl.DataFrame({"sample": ["S1", "S2", "S3", "S4", None]})


def _filter(kind="MultiSelect", value=("S1", "S2"), exclude=True):
    return {
        "index": "f1",
        "value": list(value) if kind != "SegmentedControl" else value[0],
        "column_name": "sample",
        "interactive_component_type": kind,
        **({"exclude": True} if exclude else {}),
    }


def _kept(filters):
    df = FRAME
    for expr in process_metadata_and_filter(filters):
        df = df.filter(expr)
    return df.get_column("sample").to_list()


@pytest.mark.parametrize("kind", ["MultiSelect", "Select", "SegmentedControl"])
def test_exclude_removes_the_selected_values_and_keeps_the_rest(kind):
    assert _kept([_filter(kind, ("S1",))]) == ["S2", "S3", "S4", None]


def test_include_is_unchanged_when_the_flag_is_absent():
    assert _kept([_filter(exclude=False)]) == ["S1", "S2"]


def test_a_value_ingested_later_stays_visible():
    later = pl.DataFrame({"sample": ["S1", "S2", "S9"]})
    df = later
    for expr in process_metadata_and_filter([_filter()]):
        df = df.filter(expr)
    assert df.get_column("sample").to_list() == ["S9"]


def test_exclude_is_part_of_the_cache_key_and_survives_cleaning():
    assert _generate_filter_hash([_filter(exclude=False)]) != _generate_filter_hash([_filter()])
    (kept,) = clean_filter_payload([_filter()])
    assert filter_excludes(kept)


def _link_project():
    return {
        "project": {
            "_id": "p1",
            "links": [
                {
                    "id": "l1",
                    "source_dc_id": SRC,
                    "target_dc_id": TGT,
                    "source_column": "sample",
                    "enabled": True,
                    "link_config": {"resolver": "direct", "target_field": "sample_id"},
                }
            ],
        }
    }


def test_a_linked_target_applies_the_exclusion_too(monkeypatch):
    monkeypatch.setattr(filter_links, "_walk_link_path", lambda **_kw: ("sample_id", ["S1", "S2"]))
    extra = filter_links.extend_filters_via_links(
        target_dc_id=TGT,
        filters_by_dc={SRC: [{**_filter(), "metadata": {"dc_id": SRC, "column_name": "sample"}}]},
        project_metadata=_link_project(),
        access_token="t",
    )
    assert len(extra) == 1
    assert extra[0]["metadata"]["exclude"] is True


COMP = {
    "tag": "f",
    "workflow_tag": "wf",
    "data_collection_tag": "dc",
    "column_name": "sample",
    "component_type": "interactive",
    "interactive_component_type": "MultiSelect",
}


def test_yaml_exclude_defaults_to_include_and_stays_out_of_the_stored_component():
    assert InteractiveLiteComponent(**COMP).exclude is False
    dash = DashboardDataLite(title="t", components=[COMP])
    assert "exclude" not in dash.to_full()["stored_metadata"][0]
    back = DashboardDataLite.from_full(dash.to_full()).components[0]
    back = back if isinstance(back, dict) else back.model_dump(exclude_defaults=True)
    assert "exclude" not in back


def test_yaml_exclude_round_trips_through_the_stored_component_and_yaml():
    dash = DashboardDataLite(title="t", components=[{**COMP, "exclude": True}])
    assert dash.to_full()["stored_metadata"][0]["exclude"] is True
    back = DashboardDataLite.from_full(dash.to_full())
    comp = back.components[0]
    comp = comp if isinstance(comp, dict) else comp.model_dump()
    assert comp["exclude"] is True
    assert "exclude: true" in back.to_yaml()


def test_exclude_only_applies_to_a_categorical_filter():
    with pytest.raises(ValueError, match="exclude"):
        InteractiveLiteComponent(
            **{**COMP, "interactive_component_type": "RangeSlider", "exclude": True}
        )


def test_a_declared_exclude_seeds_the_initial_filter():
    from depictio.serverless.interactive_defaults import default_filters

    comp = {
        "index": "i1",
        "component_type": "interactive",
        "interactive_component_type": "MultiSelect",
        "column_name": "sample",
        "exclude": True,
        "default_state": {"default_value": ["S1"]},
    }
    (entry,) = default_filters([comp])
    assert entry["exclude"] is True


def test_the_notebook_emits_the_same_exclusion_as_the_server():
    """What an exported report filters by is what the dashboard showed."""
    from depictio.notebook.predicates import emit_predicate

    src = emit_predicate("MultiSelect", "sample", ["S1", "S2"], pl.String, exclude=True)
    assert src is not None
    kept = FRAME.filter(eval(src.expr, {"pl": pl}))  # noqa: S307 - emitted by the line above
    assert kept.get_column("sample").to_list() == _kept([_filter()]) == ["S3", "S4", None]
    included = emit_predicate("MultiSelect", "sample", ["S1", "S2"], pl.String)
    assert included is not None and "fill_null" not in included.expr
