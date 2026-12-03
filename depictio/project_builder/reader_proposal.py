"""Reader options a table needs, proposed from the start of the file.

A table that ingestion cannot read as-is (comment lines before the header, no
header, a second row of types, a header one name short of its rows) is read with
options; the builder proposes them so the collection works when added, and the
preview, the match and the plan read with the same options.

Proposed from the first lines only (never the whole file), and only when the
file shows it plainly; a table that reads as-is gets none.
"""

from __future__ import annotations

import csv
import re
from typing import Any

from depictio.cli.cli.utils.data_root import DataRoot
from depictio.cli.cli.utils.file_preview import (
    MAX_HEAD_BYTES,
    _gunzip,
    _whole_lines,
)
from depictio.models.logging import logger

# Lines looked at: enough for a comment block and a handful of rows.
SAMPLE_LINES = 60
MIN_ROWS = 2
_NUMBER = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
_THOUSANDS = re.compile(r"^[+-]?\d{1,3}(,\d{3})+(\.\d+)?$")
_PERCENT = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)\s?%$")
Q2_TYPES = "#q2:types"
# Share of a column's values that read as one pattern for a hint.
HINT_SHARE = 0.8


def _head_text(root: DataRoot, rel: str) -> str | None:
    try:
        head, size = root.read_head(rel, MAX_HEAD_BYTES)
        complete = len(head) >= size if size is not None else len(head) < MAX_HEAD_BYTES
        if rel.lower().endswith(".gz"):
            head, ended = _gunzip(head)
            complete = complete and ended
    except Exception as exc:  # noqa: BLE001 - a proposal never fails on a file it cannot read
        logger.debug(f"reader proposal: cannot read {rel}: {exc}")
        return None
    return _whole_lines(head.decode("utf-8", errors="replace"), complete)


def _split(line: str, separator: str) -> list[str]:
    try:
        return next(csv.reader([line], delimiter=separator, quotechar='"'))
    except (csv.Error, StopIteration):
        return line.split(separator)


def _is_number(value: str) -> bool:
    return bool(_NUMBER.match(value.strip()))


def _dtype_pattern(row: list[str]) -> list[bool]:
    return [_is_number(cell) for cell in row]


def propose(
    root: DataRoot, rel: str, separator: str | None, file_format: str | None = None
) -> dict[str, Any]:
    """``{"reader": {...} | None, "hints": [...]}`` for the table file ``rel``.

    ``reader`` uses the keys of ``ReaderOptions`` (``skip_rows``,
    ``has_header``, ``skip_rows_after_header``, ``new_columns``,
    ``comment_prefix``); ``hints`` are columns holding numbers written as text
    (``1,234``, ``45%``) that ingestion will read as text.
    """
    empty: dict[str, Any] = {"reader": None, "hints": []}
    name = rel.rsplit("/", 1)[-1].lower()
    if name.endswith(".gz"):
        name = name[:-3]
    if not name.endswith((".csv", ".tsv", ".txt", ".tab")) or separator is None:
        return empty
    text = _head_text(root, rel)
    if not text:
        return empty
    lines = [line for line in text.splitlines()[:SAMPLE_LINES] if line.strip()]
    if len(lines) < MIN_ROWS:
        return empty
    return _analyse(lines, separator)


def _analyse(lines: list[str], separator: str) -> dict[str, Any]:
    reader: dict[str, Any] = {}
    start = 0
    while (
        start < len(lines)
        and lines[start].startswith("#")
        and not lines[start].startswith(Q2_TYPES)
        # A '#' header followed by qiime2's types row is the header, not a comment.
        and not (start + 1 < len(lines) and lines[start + 1].startswith(Q2_TYPES))
    ):
        start += 1
    body = lines[start:]
    skipped = start
    if skipped and body:
        # The last '#' line is the header itself when it splits like the rows
        # (``#OTU ID`` of a feature table); the lines before it are comments.
        width = len(_split(body[0], separator))
        last = _split(lines[start - 1], separator)
        if width > 1 and len(last) == width:
            skipped -= 1
            body = lines[skipped:]
    if skipped:
        reader["skip_rows"] = skipped
    if len(body) < MIN_ROWS:
        return {"reader": reader or None, "hints": []}
    rows = [_split(line, separator) for line in body]
    header, first = rows[0], rows[1]
    width = len(first)
    if width < 2:
        return {"reader": reader or None, "hints": []}

    if first and first[0].startswith(Q2_TYPES):
        # qiime2's second row declares the column types: not data.
        reader["skip_rows_after_header"] = 1
        data = rows[2:]
    elif len(header) == width - 1 and all(len(r) == width for r in rows[1:6]):
        # R's write.table: row names with no header cell, the header one name short.
        reader["has_header"] = False
        reader["skip_rows"] = reader.get("skip_rows", 0) + 1
        reader["new_columns"] = ["index", *[h or f"column_{i + 1}" for i, h in enumerate(header)]]
        data = rows[1:]
    elif (
        len(header) == width
        and any(_dtype_pattern(header))
        and _dtype_pattern(header) == _dtype_pattern(first)
    ):
        # The first row is as numeric as the next: it is data, not names.
        reader["has_header"] = False
        data = rows
    else:
        data = rows[1:]
    return {
        "reader": reader or None,
        "hints": _hints(header, data, bool(reader.get("has_header") is False)),
    }


def _hints(header: list[str], data: list[list[str]], no_header: bool) -> list[dict[str, str]]:
    """Columns whose values are numbers written as text."""
    hints: list[dict[str, str]] = []
    if not data:
        return hints
    for index in range(len(data[0])):
        values = [row[index].strip() for row in data if index < len(row) and row[index].strip()]
        if len(values) < MIN_ROWS:
            continue
        for kind, pattern in (("thousands", _THOUSANDS), ("percent", _PERCENT)):
            if sum(bool(pattern.match(v)) for v in values) / len(values) >= HINT_SHARE:
                column = (
                    f"column_{index + 1}" if no_header or index >= len(header) else header[index]
                )
                hints.append({"column": column or f"column_{index + 1}", "kind": kind})
                break
    return hints


def reader_options(reader: dict[str, Any] | None) -> dict[str, Any] | None:
    """The proposal as ``ReaderOptions`` takes it (drops what is empty)."""
    return {k: v for k, v in (reader or {}).items() if v is not None} or None
