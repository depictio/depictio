"""``POST /advanced_viz/data_arrow``: the Arrow IPC read for a GenomeSpy tile.

GenomeSpy 1.4 reads an uncompressed Arrow IPC stream with dictionary-encoded
strings and 32-bit numbers (``docs/design/genomespy-eval.md`` §8), so the
route's schema is part of its contract.
"""

from __future__ import annotations

import asyncio
from typing import Any

import polars as pl
import pyarrow as pa
import pytest
from fastapi import HTTPException

from depictio.api.v1.endpoints.advanced_viz_endpoints import routes
from depictio.api.v1.services.advanced_viz.arrow_ipc import (
    ARROW_STREAM_MEDIA_TYPE,
    to_genomespy_table,
    to_ipc_stream,
    with_hash_rank,
)

_WF = "0123456789abcdef01234567"
_DC = "0123456789abcdef01234568"


def _cells(n: int = 600) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "cellId": [f"c{i}" for i in range(n)],
            "x": [float(i) for i in range(n)],
            "y": [float(i % 17) for i in range(n)],
            "section": pl.Series([i % 3 for i in range(n)], dtype=pl.UInt8),
            "group": pl.Series([f"g{i % 4}" for i in range(n)], dtype=pl.Categorical),
            "big": pl.Series([2**40 + i for i in range(n)], dtype=pl.Int64),
            "drawRank": pl.Series(list(range(n)), dtype=pl.UInt32),
            "flag": [i % 2 == 0 for i in range(n)],
        }
    )


def _install(monkeypatch: pytest.MonkeyPatch, frame: pl.DataFrame, cap: int) -> list[dict]:
    seen: list[dict] = []

    def fake_open(**kwargs: Any) -> pl.LazyFrame:
        seen.append(kwargs)
        scan = frame.lazy()
        for f in kwargs.get("metadata") or []:
            scan = scan.filter(pl.col(f["column_name"]).is_in(f["value"]))
        return scan.select(kwargs["select_columns"])

    class _Deltatables:
        @staticmethod
        def find_one(_query: dict) -> dict:
            return {"delta_table_location": "s3://bucket/dc", "flexible_metadata": {}}

    from depictio.api.v1.configs.config import settings

    monkeypatch.setattr(settings.performance, "advanced_viz_arrow_max_rows", cap)
    monkeypatch.setattr("depictio.api.v1.deltatables_utils.open_deltatable_scan", fake_open)
    monkeypatch.setattr(
        "depictio.api.v1.deltatables_utils.get_cached_column_names",
        lambda _dc, _factory: list(frame.columns),
    )
    monkeypatch.setattr("depictio.api.v1.db.deltatables_collection", _Deltatables())
    monkeypatch.setattr(routes, "_assert_dc_access", lambda *_a, **_k: None)
    monkeypatch.setattr(routes, "_resolve_link_filters_for_dc", lambda filters, **_k: filters)
    return seen


@pytest.fixture(autouse=True)
def _fresh_cache():
    from depictio.api.v1.services.advanced_viz.frame_cache import arrow_frame_cache

    arrow_frame_cache.clear()
    yield
    arrow_frame_cache.clear()


def _invoke(payload: dict) -> Any:
    return asyncio.run(
        routes.fetch_advanced_viz_data_arrow(payload=payload, current_user=None, access_token=None)
    )


def _call(payload: dict) -> tuple[pa.Table, Any]:
    response = _invoke(payload)
    assert response.media_type == ARROW_STREAM_MEDIA_TYPE
    reader = pa.ipc.open_stream(pa.BufferReader(response.body))
    return reader.read_all(), response


def _payload(**extra: Any) -> dict:
    base = {
        "wf_id": _WF,
        "dc_id": _DC,
        "columns": ["cellId", "x", "y", "section", "group", "big", "drawRank", "flag"],
        "viz_kind": "spatial_cells",
    }
    base.update(extra)
    return base


def test_schema_is_what_genomespy_reads(monkeypatch) -> None:
    _install(monkeypatch, _cells(), cap=10_000)
    table, response = _call(_payload())
    types = {f.name: f.type for f in table.schema}
    # Indices and integers take the narrowest width that holds them.
    assert pa.types.is_dictionary(types["cellId"]) and types["cellId"].index_type == pa.int16()
    assert pa.types.is_dictionary(types["group"]) and types["group"].index_type == pa.int8()
    assert types["x"] == pa.float32() and types["y"] == pa.float32()
    assert types["section"] == pa.int8()
    assert types["drawRank"] == pa.int16()
    assert types["flag"] == pa.int8()
    # An int64 that does not fit int32 is text, not a rounded number.
    assert pa.types.is_dictionary(types["big"])
    assert table.num_rows == 600
    assert response.headers["X-Total-Rows"] == "600"
    assert response.headers["X-Sampled"] == "0"


def test_stream_is_uncompressed(monkeypatch) -> None:
    _install(monkeypatch, _cells(), cap=10_000)
    response = _invoke(_payload())
    reader = pa.ipc.open_stream(pa.BufferReader(response.body))
    # An IPC stream is a plain message sequence; no codec marker is set and the
    # uncompressed re-encoding of the same table is the same size.
    table = reader.read_all()
    assert len(response.body) == len(to_ipc_stream(table))


def test_filters_reach_the_scan(monkeypatch) -> None:
    _install(monkeypatch, _cells(), cap=10_000)
    table, response = _call(
        _payload(
            filter_metadata=[{"column_name": "section", "value": [1]}],
            columns=["cellId", "section"],
        )
    )
    assert table.num_rows == 200
    assert set(table.column("section").to_pylist()) == {1}
    assert response.headers["X-Total-Rows"] == "200"


def test_row_cap_samples_the_whole_table(monkeypatch) -> None:
    _install(monkeypatch, _cells(), cap=150)
    table, response = _call(
        _payload(columns=["cellId", "x"], limit_rows=10_000_000, full_load=True)
    )
    # A caller's own cap or Load-All never raises the server's ceiling.
    assert 0 < table.num_rows <= 300
    assert table.num_rows < 600
    assert response.headers["X-Sampled"] == "1"
    assert response.headers["X-Total-Rows"] == "600"
    xs = table.column("x").to_pylist()
    # A hash sample reaches across the table, not its first rows.
    assert max(xs) > 450


def test_missing_rank_column_is_a_deterministic_permutation(monkeypatch) -> None:
    frame = _cells().drop("drawRank")
    _install(monkeypatch, frame, cap=10_000)
    first, _ = _call(_payload(columns=["cellId", "x"], rank_col="rank"))
    second, _ = _call(_payload(columns=["cellId", "x"], rank_col="rank"))
    ranks = first.column("rank").to_pylist()
    assert pa.types.is_integer(first.schema.field("rank").type)
    # Rows leave in rank order, and the order is the same every time.
    assert ranks == list(range(600))
    assert first.column("cellId").to_pylist() == second.column("cellId").to_pylist()
    assert first.column("cellId").to_pylist() != [f"c{i}" for i in range(600)]


def test_existing_rank_column_is_kept(monkeypatch) -> None:
    _install(monkeypatch, _cells(), cap=10_000)
    table, _ = _call(_payload(columns=["cellId"], rank_col="drawRank"))
    assert table.column("drawRank").to_pylist() == list(range(600))


def test_rows_leave_in_rank_order_and_head_keeps_the_first(monkeypatch) -> None:
    frame = _cells().sort("x", descending=True)
    _install(monkeypatch, frame, cap=10_000)
    table, response = _call(_payload(columns=["x"], rank_col="drawRank", head_rows=100))
    assert table.num_rows == 100
    assert table.column("drawRank").to_pylist() == list(range(100))
    assert response.headers["X-Rows-Displayed"] == "100"
    assert response.headers["X-Total-Rows"] == "600"
    assert response.headers["Content-Encoding"] == "identity"


def test_head_rows_must_be_a_count(monkeypatch) -> None:
    _install(monkeypatch, _cells(), cap=10_000)
    for bad in (-1, "10", True, 1.5):
        with pytest.raises(HTTPException) as err:
            _invoke(_payload(head_rows=bad))
        assert err.value.status_code == 400


def test_route_is_off_with_a_zero_cap(monkeypatch) -> None:
    _install(monkeypatch, _cells(), cap=0)
    with pytest.raises(HTTPException) as err:
        _invoke(_payload())
    assert err.value.status_code == 404


def test_requires_dc_access(monkeypatch) -> None:
    _install(monkeypatch, _cells(), cap=10_000)

    def deny(*_a: Any, **_k: Any) -> None:
        raise HTTPException(status_code=404, detail="Data collection not found")

    monkeypatch.setattr(routes, "_assert_dc_access", deny)
    with pytest.raises(HTTPException) as err:
        _invoke(_payload())
    assert err.value.status_code == 404


def test_pin_is_forwarded(monkeypatch) -> None:
    seen = _install(monkeypatch, _cells(), cap=10_000)
    _call(_payload(delta_version=2))
    assert seen and seen[-1]["delta_version"] == 2


def test_hash_rank_of_empty_frame() -> None:
    out = with_hash_rank(pl.DataFrame({"a": pl.Series([], dtype=pl.Int32)}), "r")
    assert out.columns == ["a", "r"] and out.height == 0


def test_nulls_survive_narrowing() -> None:
    frame = pl.DataFrame(
        {"a": [1.5, None], "b": ["u", None], "c": pl.Series([1, None], dtype=pl.Int64)}
    )
    table = to_genomespy_table(frame, ["a", "b", "c"])
    assert table.column("a").to_pylist() == [1.5, None]
    assert table.column("b").to_pylist() == ["u", None]
    assert table.column("c").to_pylist() == [1, None]


def test_row_loader_fallback_is_bounded_by_the_arrow_cap(monkeypatch) -> None:
    """A reduction that bails out must not land on an unbounded full read."""
    _install(monkeypatch, _cells(), cap=250)
    monkeypatch.setattr(routes, "_load_reduced", lambda *_a, **_k: (None, None, None))
    asked: list[Any] = []

    def fake_lite(**kwargs: Any) -> pl.DataFrame:
        asked.append(kwargs["limit_rows"])
        return _cells().head(kwargs["limit_rows"])

    monkeypatch.setattr("depictio.api.v1.deltatables_utils.load_deltatable_lite", fake_lite)
    table, response = _call(_payload(columns=["cellId", "x"]))
    assert asked == [250]
    assert table.num_rows == 250
    assert response.headers["X-Sampled"] == "1"
    assert response.headers["X-Sampling-Policy"] == "head"


def test_table_is_clamped_to_the_cap_whatever_the_frame() -> None:
    table = to_genomespy_table(_cells(), ["cellId", "x"], "drawRank", head=None, max_rows=100)
    assert table.num_rows == 100
    table = to_genomespy_table(_cells(), ["cellId"], None, head=500, max_rows=100)
    assert table.num_rows == 100


def test_columns_are_capped(monkeypatch) -> None:
    _install(monkeypatch, _cells(), cap=10_000)
    for bad in ([f"c{i}" for i in range(routes._ARROW_MAX_COLUMNS + 1)], ["x", 3]):
        with pytest.raises(HTTPException) as err:
            _invoke(_payload(columns=bad))
        assert err.value.status_code == 400


def test_head_and_full_requests_share_one_read(monkeypatch) -> None:
    seen = _install(monkeypatch, _cells(), cap=10_000)
    head, _ = _call(_payload(columns=["x"], rank_col="drawRank", head_rows=100))
    full, _ = _call(_payload(columns=["x"], rank_col="drawRank"))
    assert len(seen) == 1
    assert head.num_rows == 100 and full.num_rows == 600
    assert head.column("drawRank").to_pylist() == list(range(100))
    # A different filter is a different frame.
    _call(
        _payload(
            columns=["x"],
            rank_col="drawRank",
            filter_metadata=[{"column_name": "section", "value": [1]}],
        )
    )
    assert len(seen) == 2


def test_cache_can_be_turned_off(monkeypatch) -> None:
    seen = _install(monkeypatch, _cells(), cap=10_000)
    from depictio.api.v1.configs.config import settings

    monkeypatch.setattr(settings.performance, "advanced_viz_arrow_cache_ttl_s", 0)
    _call(_payload(columns=["x"]))
    _call(_payload(columns=["x"]))
    assert len(seen) == 2


def test_saturated_route_answers_503_after_the_queue_timeout(monkeypatch) -> None:
    _install(monkeypatch, _cells(), cap=10_000)
    from depictio.api.v1.configs.config import settings

    monkeypatch.setattr(settings.performance, "advanced_viz_arrow_max_concurrency", 1)
    monkeypatch.setattr(settings.performance, "advanced_viz_arrow_queue_timeout_s", 0.05)

    async def scenario() -> int:
        gate = routes._arrow_semaphore()
        await gate.acquire()  # a read already holds the only slot
        try:
            with pytest.raises(HTTPException) as err:
                await routes.fetch_advanced_viz_data_arrow(
                    payload=_payload(), current_user=None, access_token=None
                )
        finally:
            gate.release()
        assert err.value.headers == {"Retry-After": "5"}
        return err.value.status_code

    assert asyncio.run(scenario()) == 503
