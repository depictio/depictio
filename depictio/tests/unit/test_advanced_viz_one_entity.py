"""``molecule_3d`` draws one structure: a table too big to ship is served its lead entity.

A residue table spans thousands of entities; without a family filter the panel
asked for all of them and the JSON outgrew what a browser can parse (#1491).
A table small enough to ship is served whole: the renderer builds its entity
picker (and its opening entity) from the rows it is handed.
"""

import polars as pl
import pytest

from depictio.api.v1.endpoints.advanced_viz_endpoints import routes

PROJECTION = ["entity", "position", "value"]
# fam1 has the most rows, fam2 and fam3 tie (3 rows each): name breaks the tie.
SIZES = {"fam3": 3, "fam1": 5, "fam2": 3}


def _residues(sizes: dict[str, int], null_rows: int = 0) -> pl.DataFrame:
    entity = [e for e, n in sizes.items() for _ in range(n)] + [None] * null_rows
    return pl.DataFrame(
        {
            "entity": entity,
            "position": [i + 1 for i in range(len(entity))],
            "value": [float(i) for i in range(len(entity))],
        },
        schema_overrides={"entity": pl.String},
    )


@pytest.fixture
def serve(monkeypatch):
    """Point the scan at ``frame``; a filter-bearing request reaches it narrowed."""
    monkeypatch.setattr(routes, "_ONE_ENTITY_MAX_ROWS", 5)

    def _serve(frame: pl.DataFrame, narrowed_to: list[str] | None = None):
        def fake_open(**kwargs):
            lf = frame.lazy()
            if kwargs.get("metadata") and narrowed_to is not None:
                lf = lf.filter(pl.col("entity").is_in(narrowed_to))
            return lf.select(kwargs["select_columns"])

        monkeypatch.setattr("depictio.api.v1.deltatables_utils.open_deltatable_scan", fake_open)

    return _serve


def _load(viz_kind="molecule_3d", roles=None, metadata=None):
    return routes._load_reduced(
        wf_oid="wf", dc_oid="dc", filter_metadata=metadata, projection=PROJECTION,
        init_data={}, cap=10_000, policy="none", viz_kind=viz_kind,
        roles={"position": "position", "entity": "entity"} if roles is None else roles,
    )  # fmt: skip


def test_big_unfiltered_table_gets_its_largest_entity_only(serve):
    serve(_residues(SIZES))
    frame, total, _ = _load()
    assert frame["entity"].unique().to_list() == ["fam1"]
    assert frame.height == total == 5


def test_lead_does_not_depend_on_row_order(serve):
    ties = {"fam3": 4, "fam2": 4, "fam1": 1}
    forward = _residues(ties)
    serve(forward)
    first = _load()[0]["entity"].unique().to_list()
    serve(forward.reverse())
    second = _load()[0]["entity"].unique().to_list()
    serve(forward.sample(fraction=1.0, shuffle=True, seed=7))
    third = _load()[0]["entity"].unique().to_list()
    # A tie goes to the first name, as every time.
    assert first == second == third == ["fam2"]


def test_null_entity_is_never_the_lead(serve):
    frame = _residues(SIZES, null_rows=0)
    # The first row of the table has no entity, and nulls are the largest group.
    frame = pl.concat([_residues({}, null_rows=9), frame])
    serve(frame)
    served, _, _ = _load()
    assert served.height == 5
    assert served["entity"].unique().to_list() == ["fam1"]


def test_all_null_entity_is_untouched(serve):
    serve(_residues({}, null_rows=8))
    frame, _, _ = _load()
    assert frame.height == 8


def test_table_small_enough_to_ship_keeps_every_entity_for_the_picker(serve):
    serve(_residues({"fam1": 2, "fam2": 2, "fam3": 1}))
    frame, _, _ = _load()
    assert sorted(frame["entity"].unique().to_list()) == ["fam1", "fam2", "fam3"]
    assert frame.height == 5


def test_filter_leaving_several_small_entities_is_not_truncated(serve):
    serve(_residues({"fam1": 9, "fam2": 2, "fam3": 2}), narrowed_to=["fam2", "fam3"])
    frame, _, _ = _load(metadata=[{"column_name": "entity"}])
    assert sorted(frame["entity"].unique().to_list()) == ["fam2", "fam3"]
    assert frame.height == 4


def test_filter_naming_one_entity_is_untouched(serve):
    serve(_residues({"fam1": 9, "fam2": 9}), narrowed_to=["fam2"])
    frame, _, _ = _load(metadata=[{"column_name": "entity"}])
    assert frame["entity"].unique().to_list() == ["fam2"]
    assert frame.height == 9


def test_other_kinds_keep_every_entity(serve):
    serve(_residues(SIZES))
    frame, _, _ = _load(viz_kind="ramachandran")
    assert frame.height == 11


def test_without_an_entity_role_nothing_changes(serve):
    serve(_residues(SIZES))
    frame, _, _ = _load(roles={"position": "position"})
    assert frame.height == 11
