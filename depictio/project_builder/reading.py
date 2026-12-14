"""Read a table file the way ingestion reads it, to say whether ingestion will cope.

Ingestion scans a text table with ``pl.scan_csv(path, **kwargs)``, the kwargs
being the collection's ``polars_kwargs`` plus the separator its extension
implies (``deltatables._delimited_kwargs``). The builder used to read files
with its own tolerant reader (ragged lines cut, leading ``#`` lines dropped,
every column text), so a collection that ingestion refuses (``found more fields
than defined in 'Schema'``) looked fine. Here the same call is made, over a
bounded read: a small file whole, a larger one its first rows.
"""

from __future__ import annotations

import io
import re
from typing import Any

import polars as pl

from depictio.cli.cli.utils.data_root import DataRoot
from depictio.cli.cli.utils.file_preview import _gunzip, _whole_lines, dtype_names
from depictio.models.local_access import LocalPathRefused
from depictio.models.logging import logger

# A file up to this size is read whole (the error that stops ingestion may be
# on any line); a larger one is read for its first rows only.
MAX_FULL_BYTES = 2 * 1024 * 1024
HEAD_ROWS = 2000
# Files of a collection read, and errors named back.
MAX_ERRORS_SHOWN = 5
_HINT = re.compile(r"\s*Consider setting.*$", re.DOTALL)
_TEXT_FORMATS = frozenset({"csv", "tsv", "txt"})


def clean_error(exc: BaseException) -> str:
    """The reason a read failed, on one line: polars' advice about options left out."""
    text = _HINT.sub("", str(exc)).strip()
    text = " ".join(text.split())
    return text[:240] or type(exc).__name__


def table_read(properties: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """``(format, polars_kwargs)`` of a collection's ``dc_specific_properties``."""
    return str(properties.get("format") or "csv").lower(), dict(
        properties.get("polars_kwargs") or {}
    )


def read_for_ingest(
    root: DataRoot, rel: str, file_format: str, polars_kwargs: dict[str, Any]
) -> dict[str, Any]:
    """What ingestion makes of ``rel``: ``{ok, error, schema, columns, rows}``.

    ``schema`` is each column's dtype name as ingestion reads it (a polars
    inference over the first rows, not every column as text). ``ok`` False with
    the error polars gives when ingestion would refuse the file.
    """
    from depictio.cli.cli.utils.deltatables import _delimited_kwargs, _reads_as_records

    if file_format not in _TEXT_FORMATS:
        return {"ok": None, "error": None, "schema": None, "columns": [], "rows": None}
    url = root.url(rel)
    if _reads_as_records(url, polars_kwargs):
        # A YAML/JSON sheet is read as records, not by the CSV scanner.
        return {"ok": None, "error": None, "schema": None, "columns": [], "rows": None}
    size = root.size(rel)
    try:
        if root.is_remote:
            frame = _read_remote(root, rel, size, file_format, polars_kwargs, _delimited_kwargs)
        else:
            scan = pl.scan_csv(url, **_delimited_kwargs(url, file_format, polars_kwargs))
            if size is None or size > MAX_FULL_BYTES:
                scan = scan.head(HEAD_ROWS)
            frame = scan.collect()
    except (LocalPathRefused, FileNotFoundError):
        raise
    except OSError as exc:
        # The store could not be read: nothing is known of the file.
        logger.debug(f"builder read: cannot read {rel}: {exc}")
        return {"ok": None, "error": None, "schema": None, "columns": [], "rows": None}
    except Exception as exc:  # noqa: BLE001 - whatever polars refuses is the answer
        logger.debug(f"builder read: ingestion would refuse {rel}: {exc}")
        return {"ok": False, "error": clean_error(exc), "schema": None, "columns": [], "rows": None}
    return {
        "ok": True,
        "error": None,
        "schema": dtype_names(frame.schema),
        "columns": frame.columns,
        "rows": frame.height,
    }


def _read_remote(root, rel, size, file_format, polars_kwargs, delimited) -> pl.DataFrame:
    """The start of an s3:// table read through the root (a ranged GET), with the
    keywords ingestion scans it with; the cut line is left out."""
    head, total = root.read_head(rel, MAX_FULL_BYTES)
    complete = len(head) >= total if total is not None else len(head) < MAX_FULL_BYTES
    if rel.lower().endswith(".gz"):
        head, ended = _gunzip(head)
        complete = complete and ended
    text = _whole_lines(head.decode("utf-8", errors="replace"), complete)
    kwargs = delimited(rel, file_format, polars_kwargs)
    return pl.scan_csv(io.BytesIO(text.encode()), **kwargs).collect()


def check_files(
    root: DataRoot, files: list[str], properties: dict[str, Any]
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Each file read for ingestion, and the verdict over them.

    ``({file: read}, {ingest_ok, ingest_failed, ingest_errors})``: ``ingest_ok``
    is None when nothing was read (no files, or a collection that is no text
    table), False when any file read is refused.
    """
    file_format, kwargs = table_read(properties)
    reads: dict[str, dict[str, Any]] = {}
    for rel in files:
        try:
            reads[rel] = read_for_ingest(root, rel, file_format, kwargs)
        except (FileNotFoundError, LocalPathRefused) as exc:
            logger.debug(f"builder read: cannot read {rel}: {exc}")
            reads[rel] = {"ok": None, "error": None, "schema": None, "columns": [], "rows": None}
    return reads, verdict(reads)


def verdict(reads: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """``ingest_ok`` / ``ingest_failed`` / ``ingest_errors`` over per-file reads."""
    judged = [(rel, read) for rel, read in reads.items() if read["ok"] is not None]
    failed = [(rel, read) for rel, read in judged if not read["ok"]]
    return {
        "ingest_ok": (not failed) if judged else None,
        "ingest_failed": len(failed),
        "ingest_errors": [
            {"file": rel, "error": read["error"]} for rel, read in failed[:MAX_ERRORS_SHOWN]
        ],
    }
