"""Show the start of one file of a data root, without a server.

The decoding half of ``POST /projects/run_file_preview``, kept free of FastAPI
and Mongo so the Project Builder's standalone server (``depictio
project-builder``) previews files exactly as the run-folder dialog does.

Every read is bounded: the first :data:`MAX_HEAD_BYTES` of the file (a gzip
file decompressed up to :data:`MAX_GZ_BYTES`), or, for a parquet file of at
most :data:`MAX_PARQUET_BYTES`, its schema, its row count and its first rows,
which polars reads without the rest. Nothing is ever read whole.
"""

from __future__ import annotations

import codecs
import io
import zlib
from typing import Literal

import polars as pl
from pydantic import BaseModel, Field

from depictio.cli.cli.utils.data_root import DataRoot
from depictio.models.logging import logger

# How much of a file is read, and how much a gzip one may decompress to.
MAX_HEAD_BYTES = 64 * 1024
MAX_GZ_BYTES = 256 * 1024
# A parquet file larger than this is not opened at all.
MAX_PARQUET_BYTES = 512 * 1024 * 1024
# What a preview shows at most: columns of a table, characters of a cell, and
# lines and characters of a text.
MAX_PREVIEW_COLUMNS = 30
MAX_CELL_CHARS = 200
MAX_TEXT_LINES = 200
MAX_TEXT_CHARS = 64 * 1024

# The separators a plain text file is tried with, in order, and on how many of
# its first lines (comment lines left out).
SNIFFED_SEPARATORS = ("\t", ",", ";", "|")
SNIFFED_LINES = 20
# Rows polars infers column types from when they are asked for.
INFER_SCHEMA_ROWS = 1000

TABLE_SEPARATORS = {".csv": ",", ".tsv": "\t", ".tab": "\t"}
SNIFFED_SUFFIXES = frozenset({".txt", ".mqc"})
TEXT_SUFFIXES = frozenset({".json", ".yml", ".yaml", ".nwk", ".newick", ".log", ".md"})

_HTML = "An HTML report, open it in a browser."
_IMAGE = "An image, open it in an image viewer."
_ALIGNMENT = "An alignment file in a binary format."
NOT_PREVIEWED = {
    ".html": _HTML,
    ".htm": _HTML,
    ".pdf": "A PDF document, open it in a PDF viewer.",
    ".png": _IMAGE,
    ".jpg": _IMAGE,
    ".jpeg": _IMAGE,
    ".svg": _IMAGE,
    ".zip": "A zip archive, its files are not previewed.",
    ".tar": "An archive, its files are not previewed.",
    ".qza": "A QIIME 2 artifact (a zip archive), open it with QIIME 2.",
    ".qzv": "A QIIME 2 visualization, open it with QIIME 2 View.",
    ".bam": _ALIGNMENT,
    ".cram": _ALIGNMENT,
    ".bai": "An alignment index in a binary format.",
}
BINARY = "A binary file, it is not previewed."


class RunFilePreview(BaseModel):
    """What one file of a run folder holds, as much of it as the preview shows.

    ``format`` is ``table`` (``columns`` and ``rows``, every cell as text),
    ``text`` (``text``, its first lines) or ``none`` (``reason`` says why, in
    plain words). ``columns_total`` counts every column; ``rows_total`` every
    row, known for a parquet file and for a table read whole, None otherwise.
    ``truncated``: rows, columns, cells or text were cut.
    """

    location: str
    name: str
    size: int | None = None
    format: Literal["table", "text", "none"]
    columns: list[str] = Field(default_factory=list)
    rows: list[list[str | None]] = Field(default_factory=list)
    columns_total: int = 0
    rows_total: int | None = None
    text: str | None = None
    truncated: bool = False
    reason: str | None = None
    # Each column's polars dtype name, read with type inference; only when
    # asked for (``infer_types``) and only for a table.
    dtypes: dict[str, str] | None = None
    # Lines before the table that were not read as part of it: the leading ``#``
    # lines a default read drops, or the ``skip_rows`` of the reader options
    # given. ``skipped_text`` holds the first of them.
    skipped_lines: int = 0
    skipped_text: list[str] = Field(default_factory=list)
    # With reader options: why ingestion would refuse the file, when it would.
    read_error: str | None = None


# ── decoding ─────────────────────────────────────────────────────────────────


def _suffix(name: str) -> str:
    """The last suffix of ``name``, lowercased, ``""`` for none (a dot-name has none)."""
    stem, dot, suffix = name.rpartition(".")
    return f".{suffix.lower()}" if dot and stem else ""


def _gunzip(head: bytes, limit: int = MAX_GZ_BYTES) -> tuple[bytes, bool]:
    """Up to ``limit`` (:data:`MAX_GZ_BYTES`) of the gzip data ``head`` decompresses to,
    and whether that is all of it.

    Member after member, since a block-gzipped file (``bgzip``) is a series of
    them. A head cut mid-member yields what it holds. ``zlib.error`` when the
    head is not gzip at all; past the first member, unreadable bytes only end
    the output.
    """
    out = bytearray()
    data = head
    while data and len(out) < limit:
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            out += decompressor.decompress(data, limit - len(out))
        except zlib.error:
            if not out:
                raise
            return bytes(out), False
        if not decompressor.eof:
            return bytes(out), False
        data = decompressor.unused_data
    return bytes(out), not data


def _as_text(data: bytes, complete: bool) -> str | None:
    """``data`` as UTF-8 text, None when it is not text (a NUL byte, an invalid sequence).

    A head that stops short of the file may cut a character in two, which is
    left out rather than taken for binary.
    """
    if b"\x00" in data:
        return None
    try:
        return codecs.getincrementaldecoder("utf-8")().decode(data, final=complete)
    except UnicodeDecodeError:
        return None


def _whole_lines(text: str, complete: bool) -> str:
    """``text`` without the line a cut read left incomplete (all of it when complete,
    or when it holds a single line)."""
    if complete or "\n" not in text:
        return text
    return text[: text.rfind("\n") + 1]


def _cell(value: object) -> tuple[str | None, bool]:
    """One cell as text, cut at :data:`MAX_CELL_CHARS`, and whether it was cut."""
    if value is None:
        return None, False
    text = value if isinstance(value, str) else str(value)
    if len(text) <= MAX_CELL_CHARS:
        return text, False
    return f"{text[:MAX_CELL_CHARS]}...", True


# ── the formats ──────────────────────────────────────────────────────────────


def _sniffed_separator(text: str) -> str | None:
    """The separator of a plain text table, or None when it is not one.

    The first of :data:`SNIFFED_SEPARATORS` that splits each of the first
    :data:`SNIFFED_LINES` lines that are not comments (``#``) into the same
    number of fields, at least two.
    """
    lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
    lines = lines[:SNIFFED_LINES]
    if not lines:
        return None
    for separator in SNIFFED_SEPARATORS:
        widths = {len(line.split(separator)) for line in lines}
        if len(widths) == 1 and widths.pop() >= 2:
            return separator
    return None


def _separator_for(suffix: str, text: str) -> str | None:
    """The separator to read ``text`` with: the one the suffix declares, unless
    that leaves the header as a single column while the text is plainly
    another table (a ``;``-separated ``.csv``, as spreadsheets in some locales
    write them); the sniffed one then. Sniffed alone for other suffixes."""
    declared = TABLE_SEPARATORS.get(suffix)
    sniffed = _sniffed_separator(text)
    if declared is None:
        return sniffed
    if sniffed is not None and sniffed != declared:
        header = next(
            (line for line in text.splitlines() if line.strip() and not line.startswith("#")), ""
        )
        if declared not in header:
            return sniffed
    return declared


def _leading_comment_count(text: str, separator: str) -> int:
    """How many leading lines :func:`_without_leading_comments` drops."""
    lines = text.splitlines(keepends=True)
    return len(lines) - len(_without_leading_comments(text, separator).splitlines(keepends=True))


def _without_leading_comments(text: str, separator: str) -> str:
    """``text`` from its header on: the leading ``#`` lines narrower than its first
    data line are comments (a MultiQC custom-content header, a QIIME 2 feature
    table's ``# Constructed from biom file``), and a ``#`` line as wide is the
    header itself (``#OTU ID``, a VCF's ``#CHROM``)."""
    lines = text.splitlines(keepends=True)
    first = next((line for line in lines if line.strip() and not line.startswith("#")), "")
    width = max(len(first.split(separator)), 2)
    start = 0
    while (
        start < len(lines)
        and lines[start].startswith("#")
        and len(lines[start].split(separator)) < width
    ):
        start += 1
    return "".join(lines[start:])


# The reader options a preview applies as they are (polars read_csv keywords).
READER_KEYWORDS = (
    "has_header",
    "skip_rows",
    "comment_prefix",
    "null_values",
    "quote_char",
    "decimal_comma",
    "skip_rows_after_header",
    "new_columns",
    "truncate_ragged_lines",
)


def _reader_keywords(reader: dict | None) -> dict:
    return {key: value for key, value in (reader or {}).items() if key in READER_KEYWORDS}


def _inferred_dtypes(
    data: bytes, separator: str, reader: dict | None = None
) -> dict[str, str] | None:
    """Each column's dtype as polars infers it from the head ``data``, or None.

    The preview itself reads every cell as text, so a cell polars cannot type
    never hides the table; this second, typed read only names the types.
    """
    try:
        if reader is None:
            frame = pl.read_csv(
                io.BytesIO(data),
                separator=separator,
                has_header=True,
                infer_schema_length=INFER_SCHEMA_ROWS,
                truncate_ragged_lines=True,
            )
        else:
            frame = pl.read_csv(
                io.BytesIO(data),
                separator=separator,
                infer_schema_length=INFER_SCHEMA_ROWS,
                **_reader_keywords(reader),
            )
    except (pl.exceptions.PolarsError, ValueError):
        return None
    return dtype_names(frame.schema)


def dtype_names(schema) -> dict[str, str]:
    """``{column: dtype name}``, the name without its parameters (``Datetime``, not
    ``Datetime(time_unit='us')``), as ``compose.column_types`` names them."""
    return {name: str(dtype).split("(", 1)[0] for name, dtype in schema.items()}


def _table(
    text: str,
    separator: str,
    *,
    complete: bool,
    max_rows: int,
    base: dict,
    infer_types: bool = False,
    max_columns: int = MAX_PREVIEW_COLUMNS,
    reader: dict | None = None,
) -> RunFilePreview | None:
    """``text`` read as a table with a header, None when polars cannot parse it.

    ``reader``: the collection's reader options, applied as ingestion applies
    them and nothing else (no comment stripping, no ragged-line cut); a file
    ingestion would refuse comes back as ``format: none`` with ``read_error``.
    Without it, the leading ``#`` lines narrower than the table are dropped, and
    counted in ``skipped_lines``.
    """
    if reader is None:
        body = _without_leading_comments(text, separator)
        skipped = _leading_comment_count(text, separator)
        keywords: dict = {"has_header": True, "truncate_ragged_lines": True}
    else:
        body = text
        keywords = _reader_keywords(reader)
        skipped = int(keywords.get("skip_rows") or 0)
    data = body.encode()
    skipped_text = [line[:MAX_CELL_CHARS] for line in text.splitlines()[:skipped][:3]]
    try:
        frame = pl.read_csv(
            io.BytesIO(data),
            separator=separator,
            infer_schema_length=0,
            **keywords,
        )
    except (pl.exceptions.PolarsError, ValueError) as exc:
        logger.debug(f"run_file_preview: {base['location']} is not a table: {exc}")
        if reader is None:
            return None
        error = " ".join(str(exc).split("Consider setting")[0].split())[:240]
        return RunFilePreview(
            **base,
            format="none",
            reason=f"Ingestion would refuse this file: {error}",
            read_error=error,
            skipped_lines=skipped,
            skipped_text=skipped_text,
        )
    if infer_types:
        base = {**base, "dtypes": _inferred_dtypes(data, separator, reader)}
    preview = _frame_preview(
        frame,
        columns_total=frame.width,
        rows_total=frame.height if complete else None,
        cut=not complete,
        max_rows=max_rows,
        max_columns=max_columns,
        base=base,
    )
    preview.skipped_lines = skipped
    preview.skipped_text = skipped_text
    return preview


def _frame_preview(
    frame: pl.DataFrame,
    *,
    columns_total: int,
    rows_total: int | None,
    cut: bool,
    max_rows: int,
    base: dict,
    max_columns: int = MAX_PREVIEW_COLUMNS,
) -> RunFilePreview:
    """A table preview of the first ``max_rows`` rows and ``max_columns``
    (:data:`MAX_PREVIEW_COLUMNS`) columns of ``frame``, every cell as text.

    ``columns_total`` and ``rows_total`` are those of the file, which ``frame``
    may hold only the start of; ``cut``: some of the file was left unread.
    """
    shown = frame.columns[:max_columns]
    rows: list[list[str | None]] = []
    cells_cut = False
    for values in frame.select(shown).head(max_rows).rows():
        row: list[str | None] = []
        for value in values:
            text, was_cut = _cell(value)
            row.append(text)
            cells_cut = cells_cut or was_cut
        rows.append(row)
    return RunFilePreview(
        **base,
        format="table",
        columns=shown,
        rows=rows,
        columns_total=columns_total,
        rows_total=rows_total,
        truncated=(
            cut
            or cells_cut
            or columns_total > len(shown)
            or frame.height > max_rows
            or (rows_total is not None and rows_total > max_rows)
        ),
    )


def _text(text: str, *, complete: bool, base: dict) -> RunFilePreview:
    """The first :data:`MAX_TEXT_LINES` lines of ``text``, at most :data:`MAX_TEXT_CHARS`."""
    lines = text.splitlines(keepends=True)
    shown = "".join(lines[:MAX_TEXT_LINES])
    cut = not complete or len(lines) > MAX_TEXT_LINES or len(shown) > MAX_TEXT_CHARS
    return RunFilePreview(**base, format="text", text=shown[:MAX_TEXT_CHARS], truncated=cut)


def _not_shown(reason: str, *, base: dict) -> RunFilePreview:
    return RunFilePreview(**base, format="none", reason=reason)


def _parquet(
    root,
    *,
    max_rows: int,
    base: dict,
    infer_types: bool = False,
    max_columns: int = MAX_PREVIEW_COLUMNS,
) -> RunFilePreview:
    """The schema, the row count and the first rows of a parquet file.

    Through polars, which reads the footer and the row groups the first rows
    are in, never the rest: from the path below a local root, or from the
    ``s3://`` URL with the root's own storage options, so it is read with the
    target the root was listed with. The file was opened through the root
    first, which checks it is there and readable and gives its size.
    """
    if base["size"] is not None and base["size"] > MAX_PARQUET_BYTES:
        return _not_shown(
            f"A parquet file of {base['size']:,} bytes, larger than the "
            f"{MAX_PARQUET_BYTES // (1024 * 1024)} MB this preview opens.",
            base=base,
        )
    try:
        scan = pl.scan_parquet(base["location"], storage_options=root.storage_options())
        schema = scan.collect_schema()
        names = schema.names()
        rows_total = int(scan.select(pl.len()).collect().item())
        frame = scan.select(names[:max_columns]).head(max_rows).collect()
    except Exception as exc:  # noqa: BLE001 - a preview never fails on a file it cannot parse
        logger.info(f"run_file_preview: cannot read parquet {base['location']}: {exc}")
        return _not_shown("This parquet file could not be read.", base=base)
    if infer_types:
        base = {**base, "dtypes": dtype_names(schema)}
    return _frame_preview(
        frame,
        columns_total=len(names),
        rows_total=rows_total,
        cut=False,
        max_rows=max_rows,
        max_columns=max_columns,
        base=base,
    )


def _decoded_preview(
    data: bytes,
    suffix: str,
    *,
    complete: bool,
    max_rows: int,
    base: dict,
    infer_types: bool = False,
    separator: str | None = None,
    max_columns: int = MAX_PREVIEW_COLUMNS,
    reader: dict | None = None,
) -> RunFilePreview:
    """The preview of ``data``, the start of a file whose (inner) suffix is ``suffix``:
    a table when it is one, a text when it is text, nothing shown otherwise.

    ``separator``: the one the reader chose, read with in place of the one the
    suffix declares or the text shows."""
    if suffix in TABLE_SEPARATORS or suffix in TEXT_SUFFIXES or suffix in SNIFFED_SUFFIXES:
        # Declared text: an invalid byte is replaced rather than refused.
        text = data.decode("utf-8", errors="replace")
    else:
        decoded = _as_text(data, complete)
        if decoded is None:
            return _not_shown(BINARY, base=base)
        text = decoded
    text = _whole_lines(text, complete)
    if suffix in TEXT_SUFFIXES:
        return _text(text, complete=complete, base=base)
    chosen = separator or _separator_for(suffix, text)
    if chosen is not None:
        table = _table(
            text,
            chosen,
            complete=complete,
            max_rows=max_rows,
            base=base,
            infer_types=infer_types,
            max_columns=max_columns,
            reader=reader,
        )
        if table is not None:
            return table
    return _text(text, complete=complete, base=base)


def sniff_table_separator(root: DataRoot, relative: str) -> str | None:
    """The separator the start of the table file ``relative`` really uses, or None
    when it cannot be read or is no table.

    The read is the preview's own (:data:`MAX_HEAD_BYTES`, a gzip file
    decompressed up to :data:`MAX_GZ_BYTES`); it never fails, since a guess made
    from a file's name does not need the file to be readable.
    """
    name = relative.rsplit("/", 1)[-1]
    suffix = _suffix(name)
    inner = _suffix(name[: -len(suffix)]) if suffix == ".gz" else suffix
    if inner in NOT_PREVIEWED or suffix == ".parquet" or inner in TEXT_SUFFIXES:
        return None
    try:
        head, size = root.read_head(relative, MAX_HEAD_BYTES)
        complete = len(head) >= size if size is not None else len(head) < MAX_HEAD_BYTES
        if suffix == ".gz":
            head, ended = _gunzip(head)
            complete = complete and ended
    except Exception as exc:  # noqa: BLE001 - a guess never fails on a file it cannot read
        logger.debug(f"sniff_table_separator: cannot read {relative}: {exc}")
        return None
    text = _whole_lines(head.decode("utf-8", errors="replace"), complete)
    return _separator_for(inner, text)


# ── one file of a root ───────────────────────────────────────────────────────


def preview_root_file(
    root: DataRoot,
    relative: str,
    *,
    max_rows: int = 20,
    infer_types: bool = False,
    separator: str | None = None,
    max_columns: int = MAX_PREVIEW_COLUMNS,
    reader: dict | None = None,
) -> RunFilePreview:
    """The preview of the file ``relative`` (root-relative) of ``root``.

    Read through the root alone, so its confinement applies:
    ``FileNotFoundError`` when it is not a file there, ``LocalPathRefused``
    when the server's policy does not let it be read, an S3 error as the root
    raises it. ``infer_types`` adds each column's dtype to a table preview.
    """
    name = relative.rsplit("/", 1)[-1]
    suffix = _suffix(name)
    inner = _suffix(name[: -len(suffix)]) if suffix == ".gz" else suffix
    # Nothing is read of a file that is not shown: the root checks it, and sizes it.
    wanted = 0 if inner in NOT_PREVIEWED or suffix == ".parquet" else MAX_HEAD_BYTES
    head, size = root.read_head(relative, wanted)

    base = {"location": root.url(relative), "name": name, "size": size}
    if suffix == ".parquet":
        return _parquet(
            root, max_rows=max_rows, base=base, infer_types=infer_types, max_columns=max_columns
        )
    if inner in NOT_PREVIEWED:
        return _not_shown(NOT_PREVIEWED[inner], base=base)

    complete = len(head) >= size if size is not None else len(head) < MAX_HEAD_BYTES
    data = head
    if suffix == ".gz":
        try:
            data, ended = _gunzip(head)
        except zlib.error:
            return _not_shown("This file could not be decompressed.", base=base)
        complete = complete and ended
    return _decoded_preview(
        data,
        inner,
        complete=complete,
        max_rows=max_rows,
        base=base,
        infer_types=infer_types,
        separator=separator if separator and len(separator) == 1 else None,
        max_columns=max_columns,
        reader=reader,
    )


# ── the start of a table, for its values ─────────────────────────────────────

# What the Project Builder's link check reads of one file: more than a preview
# shows, still never the file whole.
VALUES_HEAD_BYTES = 2 * 1024 * 1024
VALUES_GZ_BYTES = 8 * 1024 * 1024


def read_table_head(
    root: DataRoot,
    relative: str,
    *,
    max_rows: int,
    separator: str | None = None,
) -> pl.DataFrame | None:
    """The first ``max_rows`` rows of the table file ``relative`` of ``root``, as text.

    Every column of a text table is read as text (the caller decides which look
    like identifiers); of a parquet file only the text, categorical and integer
    columns come back, as text. None when the file is no table or cannot be read.
    Read through the root alone, so its confinement applies (``FileNotFoundError``,
    ``LocalPathRefused``).
    """
    name = relative.rsplit("/", 1)[-1]
    suffix = _suffix(name)
    inner = _suffix(name[: -len(suffix)]) if suffix == ".gz" else suffix
    if suffix == ".parquet":
        root.read_head(relative, 0)
        try:
            scan = pl.scan_parquet(root.url(relative), storage_options=root.storage_options())
            schema = scan.collect_schema()
            wanted = [
                column
                for column, dtype in schema.items()
                if dtype in (pl.String, pl.Categorical) or dtype.is_integer()
            ]
            if not wanted:
                return None
            frame = scan.select(wanted).head(max_rows).collect()
        except Exception as exc:  # noqa: BLE001 - a file that cannot be parsed is no table here
            logger.debug(f"read_table_head: cannot read parquet {relative}: {exc}")
            return None
        return frame.cast(dict.fromkeys(frame.columns, pl.String))
    if inner in NOT_PREVIEWED or inner in TEXT_SUFFIXES:
        return None
    head, size = root.read_head(relative, VALUES_HEAD_BYTES)
    complete = len(head) >= size if size is not None else len(head) < VALUES_HEAD_BYTES
    data = head
    if suffix == ".gz":
        try:
            data, ended = _gunzip(head, VALUES_GZ_BYTES)
        except zlib.error:
            return None
        complete = complete and ended
    text = _whole_lines(data.decode("utf-8", errors="replace"), complete)
    chosen = separator if separator and len(separator) == 1 else _separator_for(inner, text)
    if chosen is None:
        return None
    try:
        return pl.read_csv(
            io.BytesIO(_without_leading_comments(text, chosen).encode()),
            separator=chosen,
            has_header=True,
            infer_schema_length=0,
            truncate_ragged_lines=True,
            n_rows=max_rows,
        )
    except (pl.exceptions.PolarsError, ValueError) as exc:
        logger.debug(f"read_table_head: {relative} is not a table: {exc}")
        return None
