"""A frame as an Arrow IPC stream a GenomeSpy 1.4 embed can read.

GenomeSpy's Arrow reader (``@genome-spy/core/data/formats/arrow.js``) is
stricter than the format: it cannot read compressed IPC buffers (LZ4 / Zstd),
and an int64 column arrives as a mix of numbers and BigInts. A table of
millions of cells is also far lighter as dictionary-encoded strings and 32-bit
numbers than as the 64-bit / large-string columns Polars writes by default.
So the frame is narrowed on the way out:

* strings, categoricals, enums, anything else non-numeric: dictionary encoded
  (``int8`` / ``int16`` / ``int32`` indices, the narrowest the dictionary
  fits, over a ``string`` dictionary);
* integers: the narrowest of ``int8`` / ``int16`` / ``int32`` that holds every
  value; a column that does not fit ``int32`` (a hash, a 64-bit identifier) is
  shipped as dictionary-encoded strings rather than rounded;
* floats: ``float32``; booleans: ``int8`` 0 / 1;
* no IPC compression, always a stream (one schema message, then batches).

``rank_col`` names the column the semantic-zoom view orders cells by. When the
table has none, a deterministic hash rank is added under that name: the same
rows always rank the same, and the ranks are a permutation of ``0..n-1``, so
"the first k% of ranks" is a uniform subset of the cells shown.

With a rank column the rows leave in rank order, so a client that asks for the
first ``head`` rows gets the cells a semantic-zoom overview draws first (a
uniform subset for a hash rank) and can show them while the rest streams in.

Pure Polars / PyArrow, no FastAPI.
"""

from __future__ import annotations

import io
from typing import Any

import polars as pl
import pyarrow as pa
import pyarrow.compute as pc

#: The media type the route answers with.
ARROW_STREAM_MEDIA_TYPE = "application/vnd.apache.arrow.stream"

_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1


def with_hash_rank(frame: pl.DataFrame, name: str) -> pl.DataFrame:
    """Add ``name``: a deterministic pseudo-random permutation of ``0..n-1``."""
    if frame.height == 0:
        return frame.with_columns(pl.Series(name, [], dtype=pl.Int32))
    rank = (
        pl.int_range(pl.len(), dtype=pl.UInt32)
        .hash(seed=1540)
        .rank(method="ordinal")
        .sub(1)
        .cast(pl.Int32)
        .alias(name)
    )
    return frame.with_columns(rank)


def _signed_width(low: int, high: int) -> pa.DataType:
    """The narrowest signed integer type that holds ``low..high``."""
    if low >= -(2**7) and high <= 2**7 - 1:
        return pa.int8()
    if low >= -(2**15) and high <= 2**15 - 1:
        return pa.int16()
    return pa.int32()


def _dictionary(column: pa.ChunkedArray | pa.Array) -> pa.Array:
    text = column.cast(pa.string())
    if isinstance(text, pa.ChunkedArray):
        text = text.combine_chunks()
    encoded = pc.dictionary_encode(text)
    # A signed index type (the JS reader expects one), as narrow as the
    # dictionary allows: a 60-value category costs one byte a row, not four.
    index = _signed_width(0, max(len(encoded.dictionary) - 1, 0))
    return encoded.cast(pa.dictionary(index, pa.string()))


def _narrow(column: pa.ChunkedArray) -> pa.Array:
    kind = column.type
    if pa.types.is_dictionary(kind) or pa.types.is_string(kind) or pa.types.is_large_string(kind):
        return _dictionary(column)
    if pa.types.is_boolean(kind):
        return column.cast(pa.int8()).combine_chunks()
    if pa.types.is_floating(kind):
        return column.cast(pa.float32()).combine_chunks()
    if pa.types.is_integer(kind):
        if column.null_count == len(column):
            return column.cast(pa.int32()).combine_chunks()
        low = pc.min(column).as_py()
        high = pc.max(column).as_py()
        if low is not None and low >= _INT32_MIN and high <= _INT32_MAX:
            return column.cast(_signed_width(low, high)).combine_chunks()
        return _dictionary(column)
    # Dates, lists, structs, decimals: shown as text, never dropped silently.
    return _dictionary(column)


def rank_and_sort(frame: pl.DataFrame, rank_col: str) -> pl.DataFrame:
    """``frame`` ordered by ``rank_col`` (a hash rank is added when it has none)."""
    if rank_col not in frame.columns:
        frame = with_hash_rank(frame, rank_col)
    return frame.sort(rank_col, nulls_last=True, maintain_order=True)


def to_genomespy_table(
    frame: pl.DataFrame,
    columns: list[str],
    rank_col: str | None = None,
    head: int | None = None,
    max_rows: int | None = None,
    presorted: bool = False,
) -> pa.Table:
    """The requested ``columns`` of ``frame``, narrowed for the GenomeSpy reader.

    With ``rank_col`` the rows are ordered by it (ascending, stable), and
    ``head`` keeps the first that many: the cells a semantic-zoom overview
    draws first. ``max_rows`` is a hard ceiling on what leaves, whatever the
    reduction policy of the frame's kind did upstream. ``presorted`` says the
    frame already went through :func:`rank_and_sort` (the route caches it so).
    """
    wanted = list(dict.fromkeys(columns))
    if rank_col:
        if not presorted:
            frame = rank_and_sort(frame, rank_col)
        if rank_col not in wanted:
            wanted.append(rank_col)
    limit = head if head is not None and head >= 0 else None
    if max_rows is not None and max_rows >= 0:
        limit = max_rows if limit is None else min(limit, max_rows)
    if limit is not None:
        frame = frame.head(limit)
    present = [c for c in wanted if c in frame.columns]
    table = frame.select(present).to_arrow()
    arrays = [_narrow(table.column(name)) for name in present]
    return pa.Table.from_arrays(arrays, names=present)


def to_ipc_stream(table: pa.Table) -> bytes:
    """The table as an uncompressed Arrow IPC stream."""
    sink = io.BytesIO()
    options = pa.ipc.IpcWriteOptions(compression=None)
    with pa.ipc.new_stream(sink, table.schema, options=options) as writer:
        writer.write_table(table)
    return sink.getvalue()


def describe(table: pa.Table) -> dict[str, Any]:
    """Column name -> Arrow type, for the response headers and the tests."""
    return {field.name: str(field.type) for field in table.schema}
