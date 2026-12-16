"""``molecule_3d`` draws one structure, so an unfiltered request is served one entity.

A residue table spans thousands of entities; without a family filter the panel
asked for all of them and the JSON outgrew what a browser can parse (#1491).
"""

import polars as pl
import pytest

from depictio.api.v1.endpoints.advanced_viz_endpoints import routes

PROJECTION = ["entity", "position", "value"]


@pytest.fixture
def table(monkeypatch):
    frame = pl.DataFrame(
        {
            "entity": [e for e in ("fam1", "fam2", "fam3") for _ in range(50)],
            "position": [p for _ in range(3) for p in range(1, 51)],
            "value": [float(i) for i in range(150)],
        }
    )

    def fake_open(**kwargs):
        lf = frame.lazy()
        # A filtered request reaches the scan already narrowed.
        if kwargs.get("metadata"):
            lf = lf.filter(pl.col("entity") == "fam2")
        return lf.select(kwargs["select_columns"])

    monkeypatch.setattr("depictio.api.v1.deltatables_utils.open_deltatable_scan", fake_open)


def _load(viz_kind="molecule_3d", roles=None, metadata=None):
    return routes._load_reduced(
        wf_oid="wf", dc_oid="dc", filter_metadata=metadata, projection=PROJECTION,
        init_data={}, cap=10_000, policy="none", viz_kind=viz_kind,
        roles={"position": "position", "entity": "entity"} if roles is None else roles,
    )  # fmt: skip


def test_unfiltered_request_gets_the_first_entity_only(table):
    frame, total, _ = _load()
    assert frame["entity"].unique().to_list() == ["fam1"]
    assert frame.height == 50
    assert total == 50


def test_filtered_request_is_untouched(table):
    frame, _, _ = _load(metadata=[{"column_name": "entity"}])
    assert frame["entity"].unique().to_list() == ["fam2"]
    assert frame.height == 50


def test_other_kinds_keep_every_entity(table):
    frame, _, _ = _load(viz_kind="ramachandran")
    assert frame.height == 150


def test_without_an_entity_role_nothing_changes(table):
    frame, _, _ = _load(roles={"position": "position"})
    assert frame.height == 150
