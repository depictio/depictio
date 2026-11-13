"""Compose a Depictio template from a results directory, the way MultiQC builds its report.

When no bundled template fits a run, ``depictio ingest <dir>`` (and
``depictio template compose``) asks the catalog which files it recognises and
writes an ordinary template for them: a ``template.yaml`` (one workflow, one
data collection per recognised output) and ``dashboards/composed.yaml`` (an
Overview tab, one tab per pipeline stage present, a MultiQC tab). Everything
downstream is the template path every bundled pipeline already takes:
``resolve_template``, ingestion, dashboard import.

What the composer decides, deterministically:

- **Files.** One walk of the directory; each catalog ``find`` is matched against
  it. Every ``multiqc.parquet`` becomes a MultiQC collection whatever its
  folder, and its plots are read off the report itself.
- **Collections.** A raw output is scanned as is. A recipe output becomes a
  transformed collection whose sources are pointed at the files actually there
  (``source_overrides``), and whose ``dc_ref`` dependencies are tagged the way
  the recipe expects. Every composed collection is ``optional``: one that fails
  to ingest is skipped, and the import drops its tiles, instead of the run
  failing.
- **Tiles.** Each output's ``renders_as`` entries, checked against the columns
  the collection will have. Headline cards also go to the Overview, beside the
  MultiQC General Statistics and a per-sample table joined across tools.
- **Order.** Tabs follow the catalog's ``stage`` vocabulary; sections follow
  tools; the layout is ``compose_layout``.
- **The rest.** Tabular files no output recognises are reported with a
  proposal, and only added (to an "Other data" tab) when asked for.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from depictio.cli.cli.utils import compose_design, compose_tabs, compose_trace
from depictio.cli.cli.utils.compose_layout import (
    layout_dashboard,
    table_height,
)
from depictio.cli.cli.utils.compose_style import style_document
from depictio.cli.cli.utils.multiqc_parquet import (
    MultiQCPlot,
    parquet_has_general_stats,
    parquet_plots,
)
from depictio.cli.cli_logging import logger
from depictio.models.components.advanced_viz.catalog import (
    STAGE_LABELS,
    STAGE_ORDER,
    CatalogEntry,
    CatalogMatch,
    CatalogOutput,
    Render,
    load_catalog_entries,
)
from depictio.models.dashboard_rules.analysis_ready import (
    ENTITY_WORDS,
    Enabled,
    make_analysis_ready,
    ready_count,
)
from depictio.models.dashboard_rules.analysis_ready import describe as describe_analysis
from depictio.models.dashboard_rules.colouring import (
    GROUP_WORDS,
    Carrier,
    Coloured,
    colour_flat_charts,
)
from depictio.models.dashboard_rules.figure_design import (
    CATALOG_MARKS_KEY,
    DESIGNED_KEY,
    FORM_SECTIONS,
    GENOME_KINDS,
    READING_KEY,
    SUBJECT_TABS,
    TabDesign,
    apply_catalog_marks,
    attach_reading,
    design_sections,
    design_tab,
    form_of,
)
from depictio.models.dashboard_rules.lint import lint_dashboard
from depictio.models.dashboard_rules.sample_attributes import (
    NOT_SET,
    AttributeChoice,
    pick_attribute,
)
from depictio.models.dashboard_rules.skeleton import (
    STAGE_QUESTIONS,
    CollectionInfo,
    HeadlineCard,
    RunInfo,
    SampleInfo,
    TabInfo,
    ToolInfo,
    apply_child_chrome,
    assign_groups,
    assign_hues,
    build_overview,
    group_colour,
    is_scatter,
    is_thin_scatter,
    short_text,
)
from depictio.models.dashboard_rules.slots import Slot, SlotSet
from depictio.models.dashboard_rules.tab_plan import MIN_TAB_FIGURES
from depictio.models.models.decisions import DecisionLog
from depictio.models.models.run_trace import RunTrace, StepRecord
from depictio.models.models.transforms import RawScan

DASHBOARD_FILE = "dashboards/composed.yaml"
SLOTS_FILE = "slots.yaml"
DECISIONS_FILE = "decisions.yaml"
GENERAL_STATS_FILE = "general_stats.tsv"
MULTIQC_REPORT = "multiqc.parquet"
# Above this many files, a collection scans a glob regex instead of listing them.
MAX_LISTED_FILES = 20
MAX_UNRECOGNISED = 50
SAMPLE_COLUMNS = ("sample", "sample_id", "sampleid", "sample_name", "samplename", "id")
MAX_FILTER_VALUES = 50

TABULAR = {
    ".csv": ("csv", ","),
    ".tsv": ("tsv", "\t"),
    ".tab": ("tsv", "\t"),
    ".txt": ("tsv", "\t"),
    ".parquet": ("parquet", None),
}
STAGE_STYLE: dict[str, tuple[str, str]] = {
    "qc": ("mdi:check-decagram", "teal"),
    "alignment": ("mdi:dna", "blue"),
    "quantification": ("mdi:chart-bar", "cyan"),
    "peaks": ("mdi:chart-bell-curve", "grape"),
    "variants": ("mdi:dna", "red"),
    "fusions": ("mdi:set-merge", "pink"),
    "taxonomy": ("mdi:bacteria-outline", "green"),
    "annotation": ("mdi:file-document-outline", "violet"),
    "immune": ("mdi:account-group-outline", "indigo"),
    "differential": ("mdi:scale-balance", "orange"),
    "benchmarking": ("mdi:shield-check-outline", "yellow"),
    "other": ("mdi:folder-outline", "gray"),
}
# Directories never walked: hidden ones, and Nextflow's scratch area.
_SKIPPED_TOP_DIRS = {"work"}
# Where tabular files are bookkeeping, not results.
_NOT_RESULTS = {"pipeline_info"}


# ---------------------------------------------------------------------------
# Walking and matching
# ---------------------------------------------------------------------------


def walk(data_root: Path) -> list[str]:
    """Every file under ``data_root`` as a sorted POSIX path relative to it."""
    found: list[str] = []
    root = data_root.resolve()
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        parts = rel.parts
        if any(p.startswith(".") for p in parts) or (parts and parts[0] in _SKIPPED_TOP_DIRS):
            continue
        if path.is_file():
            found.append(rel.as_posix())
    return sorted(found)


def _segment_regex(segment: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(segment):
        ch = segment[i]
        if ch == "*":
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        elif ch == "[" and "]" in segment[i + 2 :]:
            end = segment.index("]", i + 2)
            body = segment[i + 1 : end]
            if body.startswith("!"):
                body = "^" + body[1:]
            out.append("[" + body.replace("\\", "\\\\") + "]")
            i = end
        else:
            out.append(re.escape(ch))
        i += 1
    return "".join(out)


def glob_regex(pattern: str) -> str:
    """A regex matching relative POSIX paths the way ``Path.glob(pattern)`` does."""
    parts = [p for p in pattern.split("/") if p]
    out: list[str] = []
    for i, part in enumerate(parts):
        if part == "**":
            out.append("(?:[^/]+/)*")
        else:
            out.append(_segment_regex(part) + ("/" if i < len(parts) - 1 else ""))
    return "^" + "".join(out) + "$"


def filename_regex(pattern: str) -> str:
    """A regex matching relative paths whose basename matches ``pattern`` (``rglob``)."""
    return "^(?:.*/)?" + _segment_regex(pattern) + "$"


def include_regex(pattern: str) -> str:
    """A regex for an ``--include`` glob, read the way a person means it.

    A pattern with no ``/`` matches a file name at any depth (``'*.tsv'``), and a
    trailing ``**`` takes every file below (``'amp/**'``); otherwise it is
    ``Path.glob``'s pattern, relative to the results directory.
    """
    if "/" not in pattern:
        return filename_regex(pattern)
    if pattern.rstrip("/").endswith("**"):
        return glob_regex(pattern.rstrip("/") + "/*")
    return glob_regex(pattern)


def find_regexes(output: CatalogOutput) -> list[str]:
    find = output.find
    if find.path_glob:
        return [glob_regex(g) for g in find.path_globs()]
    if find.filename:
        return [filename_regex(find.filename)]
    return []


def _literal_suffixes(output: CatalogOutput) -> set[str] | None:
    """The file extensions an output's patterns can match, or None when one
    pattern's extension is a wildcard (then every file is tried)."""
    globs = [*output.find.path_globs()]
    if output.find.filename:
        globs.append(output.find.filename)
    suffixes: set[str] = set()
    for glob in globs:
        name = PurePosixPath(glob).name
        suffix = PurePosixPath(name).suffix.lower()
        if not suffix or any(ch in suffix for ch in "*?[]{}"):
            return None
        suffixes.add(suffix)
    return suffixes or None


def match_files(
    files: Sequence[str], entries: Iterable[CatalogEntry] | None = None
) -> list[CatalogMatch]:
    """``match_run_dir`` over an already-walked file list: one walk, not one per output."""
    matches: list[CatalogMatch] = []
    # A run can hold tens of thousands of files (crisprseq: 43 000): an output is
    # only tried on the files whose extension its patterns end in.
    by_suffix: dict[str, list[str]] = {}
    for path in files:
        by_suffix.setdefault(PurePosixPath(path).suffix.lower(), []).append(path)
    present: dict[str, bool] = {}

    def holds(glob: str) -> bool:
        if glob not in present:
            regex = re.compile(glob_regex(glob))
            present[glob] = any(regex.match(path) for path in files)
        return present[glob]

    for entry in entries if entries is not None else load_catalog_entries():
        for output in entry.outputs:
            patterns = find_regexes(output)
            if not patterns:
                continue
            if output.find.requires and not any(holds(g) for g in output.find.requires):
                continue  # a file of the family, without this tool's own outputs
            regex = re.compile("|".join(f"(?:{r})" for r in patterns))
            renders = [
                f"{r.component}:{r.kind}" if r.kind else str(r.component) for r in output.renders_as
            ]
            suffixes = _literal_suffixes(output)
            pool = (
                [p for sfx in suffixes for p in by_suffix.get(sfx, [])]
                if suffixes is not None
                else files
            )
            for path in pool:
                if regex.match(path):
                    matches.append(
                        CatalogMatch(
                            tool_id=entry.id,
                            output_id=output.id,
                            path=path,
                            mode=output.mode,
                            renders=renders,
                        )
                    )
    return matches


# ---------------------------------------------------------------------------
# Reading tables
# ---------------------------------------------------------------------------


def _dtype_name(dtype: Any) -> str:
    return str(dtype).split("(", 1)[0]


def table_format(path: str, declared: str | None = None) -> tuple[str, str | None] | None:
    """The format (and separator) a file is scanned with, or None when it is not a table.

    A format the file's source declares (``csv``, ``tsv``, ``parquet``) wins over the
    extension, which only decides when nothing is declared: ``.summary``, ``.qual`` or
    ``.count`` say nothing about what is inside.
    """
    if declared:
        fmt = TABULAR.get("." + declared.lower())
        if fmt is not None:
            return fmt
    return TABULAR.get(PurePosixPath(path).suffix.lower())


def read_sample(
    path: Path,
    rows: int = 1000,
    has_header: bool = True,
    declared: str | None = None,
    as_text: bool = False,
    scan: RawScan | None = None,
):  # -> pl.DataFrame | None
    """The first ``rows`` rows of a tabular file, or None when it cannot be read as one.

    ``as_text`` reads every column as text (no type inference), for a header check; else
    the types are inferred from the rows read, falling back to text when a column opens
    with numbers and holds text later (``1``, ``2``, then ``X``).

    ``scan``: how a recipe source declares its files are read (separator, header, comment
    lines, column names); the extension then decides nothing. A file whose width is not
    that of the declared ``new_columns`` is not that source's: None.
    """
    import polars as pl

    extra: dict[str, Any] = {}
    if scan is not None:
        fmt: tuple[str, str | None] | None = (scan.format, scan.sep)
        has_header = scan.has_header
        extra = {"comment_prefix": scan.comment_prefix, "skip_rows": scan.skip_rows}
        if not scan.quoting:
            extra["quote_char"] = None
    else:
        fmt = table_format(path.name, declared)
    if fmt is None:
        return None

    def read_csv(infer: int):
        frame = pl.read_csv(
            path,
            separator=fmt[1] or ",",
            n_rows=rows,
            infer_schema_length=infer,
            truncate_ragged_lines=True,
            has_header=has_header,
            **extra,
        )
        if scan is not None and scan.new_columns:
            if frame.width != len(scan.new_columns):
                raise ValueError(f"{frame.width} columns, the scan names {len(scan.new_columns)}")
            frame = frame.rename(dict(zip(frame.columns, scan.new_columns, strict=True)))
        return frame

    try:
        if fmt[0] == "parquet":
            return pl.read_parquet(path, n_rows=rows)
        if as_text:
            frame = read_csv(0)
        else:
            try:
                frame = read_csv(rows)
            except pl.exceptions.PolarsError:
                frame = read_csv(0)
    except Exception as exc:
        logger.debug(f"Could not read {path} as a table: {exc}")
        return None
    # A `.txt` that is not tab-separated reads as one wide column: not a table. A
    # declared scan is the author's word that it is one.
    return frame if scan is not None or frame.width >= 2 else None


def column_types(frame) -> dict[str, str]:
    return {name: _dtype_name(dtype) for name, dtype in frame.schema.items()}


_COLUMN_TYPE = {
    "String": "object",
    "Utf8": "object",
    "Categorical": "category",
    "Enum": "category",
    "Boolean": "bool",
    "Date": "datetime",
    "Datetime": "datetime",
    "Duration": "timedelta",
}


def column_type(dtype: str | None) -> str | None:
    """A polars dtype name as a component's ``column_type``; None when it has no equivalent."""
    if not dtype:
        return None
    if dtype.startswith(("Int", "UInt")):
        return "int64"
    if dtype.startswith("Float") or dtype.startswith("Decimal"):
        return "float64"
    return _COLUMN_TYPE.get(dtype)


def _sample_column(columns: Iterable[str]) -> str | None:
    lowered = {c.lower(): c for c in columns}
    return next((lowered[name] for name in SAMPLE_COLUMNS if name in lowered), None)


def slug(text: str, length: int = 48) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:length] or "x"


def pretty(column: str) -> str:
    """``mean_read_length`` → "Mean read length"; ``COVERAGE_MAP`` → "Coverage map".

    A name shouted in capitals is set in lower case, but for its two-letter
    words (``GC_CONTENT`` → "GC content"); a lone acronym (``GC``, ``ANI``,
    ``TPM``) keeps its capitals, and so does one inside a mixed-case name.
    """
    words = column.replace("_", " ").replace(".", " ").split()
    shouted = column.isupper() and not (len(words) == 1 and len(words[0]) <= 4)
    words = [
        w.lower() if (shouted and len(w) > 2) or (w.isupper() and len(w) > 4) else w for w in words
    ]
    text = " ".join(words)
    return text[:1].upper() + text[1:] if text else column


_AGG_TITLE = {
    "average": "Mean {}",
    "median": "Median {}",
    "sum": "Total {}",
    "min": "Min {}",
    "max": "Max {}",
    "count": "{} count",
    "nunique": "Distinct {}",
    "range": "{} range",
}


def _short(label: str, length: int = 28) -> str:
    return label if len(label) <= length else label[: length - 1].rstrip() + "…"


def _lower_first(label: str) -> str:
    """``Reads`` → ``reads``, but ``LR``, ``modelR`` and ``GC content`` stay as they are."""
    word = label.split(" ", 1)[0]
    if word[:2].isupper() or any(c.isupper() for c in word[1:]):
        return label
    return label[:1].lower() + label[1:]


def card_title(column: str, aggregation: str) -> str:
    label = pretty(column)
    template = _AGG_TITLE.get(aggregation, "{} (" + aggregation + ")")
    title = template.format(label if template.startswith("{}") else _lower_first(label))
    return title[:1].upper() + title[1:]


# ---------------------------------------------------------------------------
# Collections
# ---------------------------------------------------------------------------


@dataclass
class Collection:
    """One data collection of the composed template and what it can show."""

    tag: str
    kind: str  # multiqc | raw | recipe | provider | unknown | general_stats
    config: dict[str, Any]
    description: str
    stage: str = "other"
    tool: CatalogEntry | None = None
    outputs: list[CatalogOutput] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    columns: dict[str, str] = field(default_factory=dict)
    aliases: set[str] = field(default_factory=set)
    needs: list[str] = field(default_factory=list)
    # The columns the recipe reads off each ``needs`` collection.
    need_columns: dict[str, list[str]] = field(default_factory=dict)
    renamed: bool = False
    plots: list[MultiQCPlot] = field(default_factory=list)
    general_stats: bool = False
    recipe: str | None = None
    overrides: dict[str, dict[str, str]] = field(default_factory=dict)
    sample_values: list[str] = field(default_factory=list)  # read off its paths
    # Per ``needs`` collection: the column a recipe reads the file path of each row from
    # (the source's ``source_path`` name, else ``source_path`` when its input schema lists
    # it), which the raw scan adds rather than the file holding it.
    path_columns: dict[str, str] = field(default_factory=dict)
    # Per ``needs`` collection: the format the recipe source declares for it (csv, tsv,
    # parquet), which wins over what a file's extension says.
    need_formats: dict[str, str] = field(default_factory=dict)
    # Per ``needs`` collection: how the recipe source declares its raw files are scanned
    # (``raw_scan``), for files that are not a headed csv/tsv (headerless BED, GTF, ...).
    need_scans: dict[str, RawScan] = field(default_factory=dict)

    def to_template(self) -> dict[str, Any]:
        return {
            "data_collection_tag": self.tag,
            "description": self.description,
            "optional": True,
            "config": self.config,
        }


def _scan(files: Sequence[str]) -> dict[str, Any]:
    """Scan exactly these files: a single scan for one, an anchored regex for several."""
    if len(files) == 1:
        return {"mode": "single", "scan_parameters": {"filename": "{DATA_ROOT}/" + files[0]}}
    if len(files) <= MAX_LISTED_FILES:
        pattern = "^(?:" + "|".join(re.escape(f) for f in files) + ")$"
    else:
        pattern = _common_glob_regex(files)
    return {"mode": "recursive", "scan_parameters": {"regex_config": {"pattern": pattern}}}


def _common_glob_regex(files: Sequence[str]) -> str:
    """A regex for many files: their common directory and suffix, anything in between."""
    parents = {str(PurePosixPath(f).parent) for f in files}
    suffix = PurePosixPath(files[0]).suffix
    if len(parents) == 1:
        parent = next(iter(parents))
        prefix = "" if parent == "." else re.escape(parent) + "/"
        return "^" + prefix + "[^/]+" + re.escape(suffix) + "$"
    return "^(?:.*/)?[^/]+" + re.escape(suffix) + "$"


def _table_config(
    files: Sequence[str],
    path_column: str | None = None,
    declared: str | None = None,
    scan: RawScan | None = None,
) -> dict[str, Any]:
    """A scan of ``files`` as one table; with ``path_column``, each row also carries the
    path of the file it was read from (``include_file_paths``) under that name.

    ``scan``: the scan the recipe source declares (``raw_scan``), which gives the format
    and every Polars option; the files' extension says nothing then."""
    properties: dict[str, Any]
    if scan is not None:
        properties = {"format": scan.format, "polars_kwargs": scan.polars_kwargs(path_column)}
    else:
        fmt, separator = table_format(files[0], declared) or ("tsv", "\t")
        properties = {"format": fmt}
        kwargs: dict[str, Any] = {}
        if separator:
            kwargs["separator"] = separator
        if path_column:
            kwargs["include_file_paths"] = path_column
        if kwargs:
            properties["polars_kwargs"] = kwargs
    config: dict[str, Any] = {
        "type": "Table",
        "scan": _scan(files),
        "dc_specific_properties": properties,
    }
    if len(files) > 1:
        config["metatype"] = "Aggregate"
    return config


def _line_column(columns: Sequence[str]) -> str | None:
    """The one text column a recipe parsing whole reports reads (``line``,
    ``raw``…), next to ``source_path`` for the file a line came from."""
    text = [c for c in columns if c != "source_path"]
    return text[0] if len(text) == 1 else None


def _lines_config(
    files: Sequence[str], column: str, with_path: bool, path_column: str = "source_path"
) -> dict[str, Any]:
    """Text reports read one whole line per row into ``column``, as a recipe that
    parses them expects: the bundled templates' raw report scans."""
    kwargs: dict[str, Any] = {
        # A separator no report holds: the whole line is the one column.
        "separator": "\x1f",
        "has_header": False,
        "new_columns": [column],
        "quote_char": None,
        "infer_schema_length": 0,
        "truncate_ragged_lines": True,
    }
    if with_path:
        kwargs["include_file_paths"] = path_column
    config: dict[str, Any] = {
        "type": "Table",
        "scan": _scan(files),
        "dc_specific_properties": {"format": "TSV", "polars_kwargs": kwargs},
    }
    if len(files) > 1:
        config["metatype"] = "Aggregate"
    return config


def _output_label(output: CatalogOutput) -> str:
    return output.name or pretty(output.id)


@dataclass
class Skipped:
    what: str
    why: str


@dataclass
class Composition:
    """What the composer recognised and decided, before anything is written."""

    data_root: Path
    files: list[str]
    collections: list[Collection]
    skipped: list[Skipped]
    unrecognised: list[dict[str, Any]]  # UnrecognisedFile dumps + private keys
    unrecognised_total: int

    @property
    def recognised(self) -> list[Collection]:
        return [c for c in self.collections if c.kind in ("raw", "recipe", "multiqc")]


def _multiqc_collections(files: Sequence[str], data_root: Path) -> list[Collection]:
    reports = [f for f in files if PurePosixPath(f).name == MULTIQC_REPORT]
    collections: list[Collection] = []
    for i, report in enumerate(reports):
        path = data_root / report
        plots = parquet_plots(path)
        general = parquet_has_general_stats(path)
        if not plots and not general:
            continue
        tag = "multiqc_data" if not collections else f"multiqc_data_{i + 1}"
        collections.append(
            Collection(
                tag=tag,
                kind="multiqc",
                description=f"MultiQC report ({report})",
                config={
                    "type": "MultiQC",
                    "scan": {
                        "mode": "recursive",
                        "scan_parameters": {
                            "regex_config": {"pattern": "^" + re.escape(report) + "$"}
                        },
                    },
                    "dc_specific_properties": {},
                },
                stage="qc",
                files=[report],
                plots=plots,
                general_stats=general,
            )
        )
    return collections


def _raw_collection(
    entry: CatalogEntry, output: CatalogOutput, files: list[str], data_root: Path
) -> Collection | Skipped:
    if table_format(files[0]) is None:
        return Skipped(output.id, f"{files[0]}: not a format the scan reads (csv, tsv, parquet)")
    frame = read_sample(data_root / files[0], rows=200)
    if frame is None:
        return Skipped(output.id, f"{files[0]} could not be read as a table")
    declared = set(getattr(output, "columns", None) or {})
    missing = sorted(declared - set(frame.columns))
    if declared and 2 * len(missing) >= len(declared):
        # A broad glob (``**/samplesheet*.csv``) reaches every pipeline's sheet: the
        # columns the output declares tell its own file from another tool's. A file
        # holding most of them is its own, a column renamed (``template update``
        # reports it as a change).
        return Skipped(output.id, f"{files[0]}: not its file, no {', '.join(missing[:4])} column")
    return Collection(
        tag=output.id,
        kind="raw",
        description=f"{_output_label(output)} ({entry.name}), recognised by the catalog",
        config=_table_config(files),
        stage=entry.stage_of(output),
        tool=entry,
        outputs=[output],
        files=files,
        columns=column_types(frame),
        aliases={output.id, output.id.removeprefix(f"{entry.id}_")},
    )


def _find_patterns(output: CatalogOutput) -> list[str]:
    if output.find.path_glob:
        return output.find.path_globs()
    if output.find.filename:
        return ["**/" + output.find.filename]
    return []


#: Files a recipe source's glob reaches that are opened to check their columns,
#: before the rest are taken as the same shape.
FIT_SAMPLE = 25


def _carries_input_columns(path: Path, source: Any) -> bool:
    """Whether a file a recipe's glob reaches has the columns the recipe reads.

    A broad glob (``*.tsv``) reaches any table of the run; the input columns the
    recipe declares tell its own files from another tool's, which the recipe
    would reject at ingestion anyway. A file that cannot be read here keeps the
    benefit of the doubt: the recipe reads it its own way.
    """
    import polars as pl

    wanted = [c for c in (source.input_schema or {}) if c != source.source_path]
    if not wanted:
        return True
    try:
        if source.format == "parquet":
            columns = pl.read_parquet_schema(path).keys()
        else:
            kwargs = {**(source.read_kwargs or {}), "n_rows": 1}
            if source.format == "tsv":
                kwargs.setdefault("separator", "\t")
            columns = pl.read_csv(path, **kwargs).columns
    except Exception:
        return True
    return all(c in columns for c in wanted)


def _has_columns(
    root: Path | None,
    path: str,
    columns: list[str] | None,
    declared: str | None = None,
    scan: RawScan | None = None,
) -> bool:
    """Whether ``path`` reads as a table with ``columns`` (true when none are asked).

    Only the header is looked at, so every column is read as text: one that opens with
    numbers and holds ``X`` later is still the table. With a declared ``scan`` the
    columns are the ones it names: a headerless file has no header to look at, so what
    is checked is that its first row has as many fields as the scan names columns.
    """
    if not columns:
        return True
    if scan is not None and scan.new_columns and not all(c in scan.new_columns for c in columns):
        return False  # a column the scan does not name is not in the file whatever it holds
    if root is None:
        return True
    frame = read_sample(root / path, rows=1, declared=declared, as_text=True, scan=scan)
    return frame is not None and all(c in frame.columns for c in columns)


def _resolve_recipe_sources(
    recipe: str,
    outputs: list[CatalogOutput],
    matched: list[str],
    file_set: set[str],
    root: Path | None = None,
) -> tuple[dict[str, dict[str, str]], set[str], list[str], set[str]]:
    """Point a recipe's sources at the files present.

    Returns ``(source_overrides, files_read, required_dc_refs, rejected)``;
    raises ``ValueError`` naming the source that cannot be satisfied. A source
    whose default path or glob is there needs nothing. Otherwise the matched file
    says where the tool's outputs live: its path minus a source's default path is
    a prefix every sibling path source is re-rooted under, and a glob source falls
    back to the catalog's own ``find`` pattern. With ``root``, a glob source only
    takes the files that carry its input columns; the others are ``rejected``.
    """
    from depictio.recipes import load_recipe

    module = load_recipe(recipe)
    sources = list(module.SOURCES)
    overrides: dict[str, dict[str, str]] = {}
    used: set[str] = set()
    rejected: set[str] = set()

    def fitting(source: Any, hits: list[str]) -> list[str]:
        if root is None:
            return hits
        # One tool writes one shape: when a sample of the files all carry the
        # columns, the rest are taken without opening each (a run of 40 000).
        sample = hits[:: max(1, len(hits) // FIT_SAMPLE)][:FIT_SAMPLE]
        if len(hits) > FIT_SAMPLE and all(_carries_input_columns(root / f, source) for f in sample):
            return hits
        kept = [f for f in hits if _carries_input_columns(root / f, source)]
        rejected.update(set(hits) - set(kept))
        return kept

    for source in sources:
        if not source.glob_pattern:
            continue
        regex = re.compile(glob_regex(source.glob_pattern))
        hits = fitting(source, [f for f in sorted(file_set) if regex.match(f)])
        if hits:
            used.update(hits)
            continue
        for pattern in (p for o in outputs for p in _find_patterns(o)):
            alt = re.compile(glob_regex(pattern))
            hits = fitting(source, [f for f in sorted(file_set) if alt.match(f)])
            if hits:
                overrides[source.ref] = {"glob_pattern": pattern}
                used.update(hits)
                break
        else:
            if not source.optional:
                raise ValueError(f"no file for its '{source.ref}' source ({source.glob_pattern})")

    path_sources = [s for s in sources if s.path]
    required = [s for s in path_sources if not s.optional]
    if all(s.path in file_set for s in required):
        used.update(s.path for s in path_sources if s.path in file_set)
    else:
        resolved: dict[str, str] | None = None
        for found in matched:
            for source in path_sources:
                assert source.path is not None
                if found == source.path or found.endswith("/" + source.path):
                    prefix = found[: len(found) - len(source.path)]
                    candidate = {s.ref: prefix + str(s.path) for s in path_sources}
                    if all(candidate[s.ref] in file_set for s in required):
                        resolved = candidate
                        break
            if resolved:
                break
        if resolved is None and len(required) == 1:
            only = required[0]
            name = PurePosixPath(str(only.path)).name
            same = [f for f in matched if PurePosixPath(f).name == name]
            if same:
                resolved = {only.ref: same[0]}
        if resolved is None:
            missing = next(s for s in required if s.path not in file_set)
            raise ValueError(f"its '{missing.ref}' file ({missing.path}) is not in this directory")
        for source in path_sources:
            target = resolved.get(source.ref)
            if target and target in file_set:
                if target != source.path:
                    overrides[source.ref] = {"path": target}
                used.add(target)
            elif source.path in file_set:
                used.add(str(source.path))

    needs = [s.dc_ref for s in sources if s.dc_ref and not s.optional]
    return overrides, used - rejected, needs, rejected - used


def _recipe_columns(recipe: str) -> dict[str, str]:
    from depictio.recipes import load_recipe

    module = load_recipe(recipe)
    columns = {name: _dtype_name(dtype) for name, dtype in module.OUTPUT_SCHEMA.items()}
    for name, dtype in (getattr(module, "OPTIONAL_OUTPUT_SCHEMA", None) or {}).items():
        columns.setdefault(name, _dtype_name(dtype))
    return columns


def _path_column(source: Any) -> str | None:
    """The column a recipe source reads the file path of each row from, when it names one:
    its ``source_path`` attribute, else ``source_path`` when the input schema lists it."""
    if source.source_path:
        return source.source_path
    return "source_path" if "source_path" in (source.input_schema or {}) else None


def _recipe_collection(
    recipe: str,
    members: list[tuple[CatalogEntry, CatalogOutput, list[str]]],
    file_set: set[str],
    root: Path | None = None,
) -> tuple[Collection | Skipped, set[str]]:
    entry, first, _ = members[0]
    outputs = [o for _, o, _ in members]
    matched = sorted({f for _, _, files in members for f in files})
    try:
        overrides, used, needs, rejected = _resolve_recipe_sources(
            recipe, outputs, matched, file_set, root
        )
        columns = _recipe_columns(recipe)
    except Exception as exc:
        return Skipped(first.id, f"recipe {recipe}: {exc}"), set()
    # A file the find reached but whose columns are another tool's is not this one.
    matched = [f for f in matched if f not in rejected]
    from depictio.recipes import load_recipe

    required = [s for s in load_recipe(recipe).SOURCES if s.dc_ref and not s.optional]
    need_columns = {s.dc_ref: list(s.input_schema) for s in required if s.input_schema}
    path_columns = {s.dc_ref: _path_column(s) for s in required if _path_column(s)}
    need_formats = {s.dc_ref: s.format for s in required if "format" in s.model_fields_set}
    need_scans = {s.dc_ref: s.raw_scan for s in required if s.raw_scan}
    if not matched:
        return Skipped(first.id, f"recipe {recipe}: no matched file has its input columns"), set()
    transform: dict[str, Any] = {"recipe": recipe}
    if overrides:
        transform["source_overrides"] = overrides
    aliases = {Path(recipe).stem}
    for e, o, _ in members:
        aliases |= {o.id, o.id.removeprefix(f"{e.id}_")}
    collection = Collection(
        tag=first.id,
        kind="recipe",
        description=", ".join(_output_label(o) for o in outputs) + f" ({entry.name}, {recipe})",
        config={
            "type": "Table",
            "source": "transformed",
            "transform": transform,
            "dc_specific_properties": {"format": "tsv"},
        },
        stage=entry.stage_of(first),
        tool=entry,
        outputs=outputs,
        files=matched,
        columns=columns,
        aliases=aliases,
        needs=needs,
        need_columns=need_columns,
        path_columns=path_columns,
        need_formats=need_formats,
        need_scans=need_scans,
        recipe=recipe,
        overrides=overrides,
    )
    return collection, used


def _raw_input(
    collection: Collection, ref: str, root: Path | None, also: Sequence[str] = ()
) -> tuple[list[str], str | None, str | None, str | None]:
    """The files of ``collection`` a raw scan under ``ref`` can serve it from.

    Returns ``(files, line_column, path_column, declared_format)``. ``path_column`` is
    the column the scan adds for the file path, so it is not looked for in the files;
    the other columns the recipe reads must be there. Files that are not tables with
    those columns are, for a recipe reading one text column, all taken as lines
    (``line_column``). ``also``: columns the files must carry besides, those another
    recipe sharing the scan reads.
    """
    needed = collection.need_columns.get(ref) or []
    path_column = collection.path_columns.get(ref) or (
        "source_path" if "source_path" in needed else None
    )
    needed = [c for c in dict.fromkeys([*needed, *also]) if c != path_column]
    declared = collection.need_formats.get(ref)
    scan = collection.need_scans.get(ref)
    raw = [
        f
        for f in collection.files
        if (scan is not None or table_format(f, declared))
        and _has_columns(root, f, needed, declared, scan)
    ]
    # Not tables with those columns: a recipe reading one text column
    # parses the reports themselves, one line per row. A declared scan names its
    # columns, so a file that does not fit it is not that source's.
    line_column = None if raw or scan is not None else _line_column(needed)
    if line_column:
        raw = list(collection.files)
    return raw, line_column, path_column, declared


def _resolve_dependencies(
    collections: list[Collection], skipped: list[Skipped], root: Path | None = None
) -> list[Collection]:
    """Tag each recipe's required ``dc_ref`` provider as it expects, then order providers first.

    A provider is another composed collection known under that name (its recipe
    stem or output id); failing that, the recipe's own matched files scanned as
    is (the ``<output>_raw`` pattern), those that carry the columns the recipe
    reads off it. A recipe whose dependency cannot be met is dropped, and so is
    anything that depended on it.
    """
    pool = list(collections)
    changed = True
    while changed:
        changed = False
        for collection in list(pool):
            for ref in collection.needs:
                provider = next((c for c in pool if c is not collection and c.tag == ref), None)
                if provider is None:
                    provider = next(
                        (
                            c
                            for c in pool
                            if c is not collection and ref in c.aliases and not c.renamed
                        ),
                        None,
                    )
                    if provider is not None:
                        provider.tag = ref
                        provider.renamed = True
                raw, line_column, path_column, declared = _raw_input(collection, ref, root)
                if provider is None and raw:
                    # One provider for every recipe reading it: the files of all of them.
                    for other in pool:
                        if other is collection or ref not in other.needs:
                            continue
                        # Files of the same shape only: they are scanned together.
                        shape = [
                            c for c in collection.need_columns.get(ref) or [] if c != path_column
                        ]
                        other_raw, other_line, _, _ = _raw_input(other, ref, root, shape)
                        if other_line == line_column:
                            raw = sorted({*raw, *other_raw})
                    if collection.tag == ref:
                        # The recipe reads a collection named like its own output
                        # (mosdepth's): the raw scan takes the name, the recipe moves.
                        collection.tag = f"{ref}_view"
                    provider = Collection(
                        tag=ref,
                        kind="provider",
                        description=f"Raw input of {collection.tag}",
                        config=(
                            _lines_config(
                                raw,
                                line_column,
                                path_column is not None,
                                path_column or "source_path",
                            )
                            if line_column
                            else _table_config(
                                raw, path_column, declared, collection.need_scans.get(ref)
                            )
                        ),
                        stage=collection.stage,
                        tool=collection.tool,
                        files=raw,
                        aliases={ref},
                        renamed=True,
                    )
                    pool.append(provider)
                    changed = True
                if provider is None:
                    pool.remove(collection)
                    skipped.append(
                        Skipped(collection.tag, f"needs the '{ref}' collection, not found")
                    )
                    changed = True
                    break
            if changed:
                break

    ordered: list[Collection] = []
    remaining = list(pool)
    while remaining:
        ready = [c for c in remaining if all(any(o.tag == ref for o in ordered) for ref in c.needs)]
        if not ready:  # a cycle: keep declaration order rather than loop forever
            ready = remaining[:1]
        for c in ready:
            ordered.append(c)
            remaining.remove(c)
    return ordered


def _without_orphan_providers(collections: list[Collection]) -> list[Collection]:
    """``collections`` without the raw providers no remaining recipe reads: a recipe
    dropped for lack of rows takes the scan built for it along."""
    return [
        c
        for c in collections
        if c.kind != "provider" or any(c.tag in other.needs for other in collections)
    ]


def _unique_tags(collections: list[Collection]) -> None:
    seen: set[str] = set()
    for collection in collections:
        tag, n = collection.tag, 2
        while tag in seen:
            tag, n = f"{collection.tag}_{n}", n + 1
        collection.tag = tag
        seen.add(tag)


def _is_results_file(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return not any(p in _NOT_RESULTS for p in parts)


def compose_run(
    data_root: str | Path,
    include_unknown: bool = False,
    include: Sequence[str] = (),
    entries: Sequence[CatalogEntry] | None = None,
) -> Composition:
    """Decide the composed project for ``data_root`` (nothing is written)."""
    root = Path(data_root).resolve()
    files = walk(root)
    file_set = set(files)
    entries = list(entries if entries is not None else load_catalog_entries())
    skipped: list[Skipped] = []

    collections = _multiqc_collections(files, root)
    used: set[str] = {f for c in collections for f in c.files}
    # Everything next to a MultiQC report is the report's own data dump.
    report_dirs = {str(PurePosixPath(f).parent) for f in used}

    by_output: dict[tuple[str, str], list[str]] = {}
    for match in match_files(files, entries):
        by_output.setdefault((match.tool_id, match.output_id), []).append(match.path)

    recipes: dict[str, list[tuple[CatalogEntry, CatalogOutput, list[str]]]] = {}
    for entry in entries:
        for output in entry.outputs:
            matched = by_output.get((entry.id, output.id))
            if not matched:
                continue
            if output.recipe:
                recipes.setdefault(output.recipe, []).append((entry, output, matched))
                continue
            if all(PurePosixPath(f).name == MULTIQC_REPORT for f in matched):
                continue  # a MultiQC section: read off the report above
            built = _raw_collection(entry, output, sorted(matched), root)
            if isinstance(built, Skipped):
                skipped.append(built)
                continue
            collections.append(built)
            used.update(built.files)

    reads: list[tuple[Collection, set[str]]] = []
    for recipe, members in sorted(recipes.items()):
        built, read = _recipe_collection(recipe, members, file_set, root)
        if isinstance(built, Skipped):
            skipped.append(built)
            continue
        collections.append(built)
        reads.append((built, read))

    collections = _resolve_dependencies(collections, skipped, root)
    # What a recipe dropped for want of its dependency read is left for the proposals.
    kept = {id(c) for c in collections}
    used.update(f for c in collections for f in c.files)
    used.update(f for c, read in reads if id(c) in kept for f in read)
    _unique_tags(collections)

    candidates = [
        f
        for f in files
        if f not in used
        and table_format(f) is not None
        and _is_results_file(f)
        and str(PurePosixPath(f).parent) not in report_dirs
    ]
    include_regexes = [re.compile(include_regex(g)) for g in include]
    shapes = {
        path: shape
        for path in candidates[:MAX_SCANNED]
        if (shape := file_shape(root, path)) is not None
    }
    unrecognised: list[dict[str, Any]] = []
    groups = group_files(shapes, files)
    for twin, kept in drop_format_twins(groups):
        skipped.append(Skipped(twin.glob, f"the same table as {kept.glob}"))
    place_groups(groups, catalog_homes(entries))
    name_kinds(groups)
    for group in groups:
        # The listing is capped; a file asked for by name is not.
        named = any(r.match(f) for f in group.files for r in include_regexes)
        if len(unrecognised) >= MAX_UNRECOGNISED and not named:
            if not include_regexes:
                break
            continue
        proposal = propose_group(root, group)
        if proposal is None:
            continue
        wanted = include_unknown or named
        proposal["_include"] = wanted
        unrecognised.append(proposal)
        if wanted:
            collections.append(_unknown_collection(proposal))
    _unique_tags(collections)
    return Composition(
        data_root=root,
        files=files,
        collections=collections,
        skipped=skipped,
        unrecognised=unrecognised,
        unrecognised_total=len(candidates),
    )


# ---------------------------------------------------------------------------
# Unrecognised files
# ---------------------------------------------------------------------------


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def distinct_labels(paths: Sequence[str]) -> list[str]:
    """The part of each path that tells it apart from the others.

    ``test_aws/multiqc/multiqc_data/multiqc.parquet`` and
    ``test_full_aws/multiqc/multiqc_data/multiqc.parquet`` give ``test_aws`` and
    ``test_full_aws``: the directories every path shares, at the start or the
    end, are dropped. A path left with nothing keeps its parent directory.
    """
    parts = [PurePosixPath(p).parts for p in paths]
    if len(parts) < 2:
        return [str(PurePosixPath(p).parent) for p in paths]
    shortest = min(len(p) for p in parts)
    head = 0
    while head < shortest and len({p[head] for p in parts}) == 1:
        head += 1
    tail = 0
    while tail < shortest - head and len({p[len(p) - 1 - tail] for p in parts}) == 1:
        tail += 1
    labels = []
    for path, p in zip(paths, parts):
        middle = p[head : len(p) - tail]
        labels.append("/".join(middle) if middle else str(PurePosixPath(path).parent))
    return labels


def looks_headerless(columns: Sequence[str]) -> bool:
    """Whether a table's "header" is really its first data row.

    Kraken-style reports and per-read outputs have no header row: read with one,
    their column names are numbers (``100.00``, ``438151``) or duplicates that
    polars renames ``<name>_duplicated_<n>``.
    """
    suspicious = [c for c in columns if _is_number(c) or "_duplicated_" in c]
    return len(suspicious) * 2 >= len(columns)


def _is_identifier(column: str) -> bool:
    """`taxonomy_id`, `taxID`, `gene_id`: numeric labels, not quantities to average."""
    return bool(re.search(r"(?:^|[_\-\s.])id$", column, re.IGNORECASE)) or bool(
        re.search(r"[a-z]I[dD]$", column)
    )


# Files of one shape, one per sample, are one collection with the sample read
# off their paths. Nothing here knows a tool: only where paths differ, what the
# files share, and their columns.

_SEPARATORS = "._-"
MAX_SCANNED = 2000
MAX_WILDCARD_VALUES = 500
MAX_GROUP_READ = 20
MAX_GROUP_FILTERS = 2
MAX_TOOL_CARDS = 8
MAX_GROUP_FILTER_VALUES = 12


@dataclass
class FileGroup:
    """Unrecognised files of one shape: a single file, or one file per sample.

    ``pattern`` is the scan regex, ``{wildcard}`` standing where the paths
    differ; ``values`` is what stands there for each file.
    """

    files: list[str]
    wildcard: str | None = None
    pattern: str | None = None
    values: list[str] = field(default_factory=list)
    glob: str = ""
    label: str = ""
    home: Home | None = None
    kind: str = ""
    headerless: bool | None = None  # None: decided from the first file's header

    @property
    def wildcard_regex(self) -> str:
        if len(self.values) > MAX_WILDCARD_VALUES:
            return "[^/]+?"
        return "|".join(re.escape(v) for v in sorted(set(self.values), key=len, reverse=True))


def _common_suffix(texts: Sequence[str]) -> str:
    """The longest end every text shares, started at a separator.

    ``s10.tsv`` and ``s20.tsv`` share ``.tsv``, not ``0.tsv``: a shared end
    that starts mid-word belongs to what differs.
    """
    suffix = texts[0]
    for text in texts[1:]:
        n = 0
        while n < min(len(suffix), len(text)) and suffix[-1 - n] == text[-1 - n]:
            n += 1
        suffix = suffix[len(suffix) - n :] if n else ""
    i = 0
    while i < len(suffix) and suffix[i] not in _SEPARATORS:
        i += 1
    return suffix[i:]


def _common_prefix(texts: Sequence[str]) -> str:
    """The longest start every text shares, ended at a separator (``MOCK_`` of ``MOCK_001``)."""
    prefix = texts[0]
    for text in texts[1:]:
        n = 0
        while n < min(len(prefix), len(text)) and prefix[n] == text[n]:
            n += 1
        prefix = prefix[:n]
    end = max((prefix.rfind(c) for c in _SEPARATORS), default=-1)
    return prefix[: end + 1]


def _as_group(paths: Sequence[str], wildcard: str) -> FileGroup | None:
    """``paths`` as one group, when one value per file is all that tells them apart.

    The value may appear in several places of a path (``ERZ01/ERZ01.txt``),
    each followed by an end the files share; anything else differing between
    them (two values, an empty one, two files with the same one) is not a group.
    """
    split = [PurePosixPath(p).parts for p in paths]
    varying = [i for i in range(len(split[0])) if len({parts[i] for parts in split}) > 1]
    if not varying:
        return None
    ends = {i: _common_suffix([parts[i] for parts in split]) for i in varying}
    values: list[str] = []
    for parts in split:
        cores = {parts[i][: len(parts[i]) - len(ends[i])] for i in varying}
        if len(cores) != 1:
            return None
        value = cores.pop()
        if not value or "/" in value:
            return None
        values.append(value)
    if len(set(values)) != len(values):
        return None
    start = _common_prefix(values)
    pattern, glob = [], []
    for i, segment in enumerate(split[0]):
        if i in ends:
            pattern.append(f"{{{wildcard}}}" + re.escape(ends[i]))
            glob.append(start + "*" + ends[i])
        else:
            pattern.append(re.escape(segment))
            glob.append(segment)
    return FileGroup(
        files=list(paths),
        wildcard=wildcard,
        pattern="^" + "/".join(pattern) + "$",
        values=values,
        glob="/".join(glob),
    )


def _pattern_regex(group: FileGroup) -> re.Pattern[str]:
    """The group's pattern as a regex: one value, the same wherever it appears."""
    placeholder = f"{{{group.wildcard}}}"
    regex = (group.pattern or "").replace(placeholder, "(?P<v>[^/]+?)", 1)
    return re.compile(regex.replace(placeholder, "(?P=v)"))


def _split_bucket(members: list[str], wildcard: str) -> list[FileGroup]:
    """Files of one shape, split into groups by the patterns that cover most of them.

    Candidate patterns come from pairs of files: each file with the next one,
    and with the first file of the next directory. The pattern covering the
    most files is taken first; on a tie, the one whose value appears in more
    places (``{sample}/{sample}.txt`` over ``ERZ01/{sample}.txt``).
    """
    ordered = sorted(members)
    parents = [str(PurePosixPath(p).parent) for p in ordered]
    next_dir = [len(ordered)] * len(ordered)
    for i in range(len(ordered) - 2, -1, -1):
        next_dir[i] = i + 1 if parents[i + 1] != parents[i] else next_dir[i + 1]
    candidates: dict[str, FileGroup] = {}
    for i, path in enumerate(ordered):
        for j in {i + 1, next_dir[i]}:
            if j < len(ordered):
                pair = _as_group([path, ordered[j]], wildcard)
                if pair and pair.pattern:
                    candidates.setdefault(pair.pattern, pair)
    regexes = {pattern: _pattern_regex(pair) for pattern, pair in candidates.items()}
    remaining = list(ordered)
    groups: list[FileGroup] = []
    while candidates and len(remaining) > 1:
        best: tuple[tuple[int, int], str, list[str]] | None = None
        for pattern in candidates:
            covered = [p for p in remaining if regexes[pattern].match(p)]
            key = (len(covered), pattern.count("{"))
            if len(covered) > 1 and (best is None or key > best[0]):
                best = (key, pattern, covered)
        if best is None:
            break
        _, pattern, covered = best
        del candidates[pattern]
        group = _as_group(covered, wildcard)
        if group is None:
            continue
        groups.append(group)
        taken = set(covered)
        remaining = [p for p in remaining if p not in taken]
    return groups + [FileGroup(files=[p], glob=p) for p in remaining]


def _contexts(value: str, path: str) -> set[str]:
    """The path segments ``value`` stands in, as whole words, each with it blanked out."""
    found = set()
    for segment in PurePosixPath(path).parts:
        for match in re.finditer(re.escape(value), segment):
            before = segment[match.start() - 1] if match.start() else ""
            after = segment[match.end()] if match.end() < len(segment) else ""
            if (not before or before in _SEPARATORS) and (not after or after in _SEPARATORS):
                found.add(segment[: match.start()] + "{}" + segment[match.end() :])
    return found


def _names_samples(group: FileGroup, all_files: Sequence[str]) -> bool:
    """Whether what tells the group's files apart is a sample.

    A sample's name turns up elsewhere in the run under another kind of name
    (``ERZ01.txt`` here, ``ERZ01.normalized.tsv`` there); variants of one
    output (``salmon.merged.gene_counts.tsv``, ``…gene_tpm.tsv``) only ever
    appear as themselves. Most of the values must turn up so.
    """
    own = set(group.files)
    checked = group.values[:20]
    found = 0
    for value in checked:
        mine = set().union(*(_contexts(value, p) for p in group.files))
        if any(
            _contexts(value, path) - mine for path in all_files if path not in own and value in path
        ):
            found += 1
    return found * 2 > len(checked)


def _name_wildcard(group: FileGroup, columns: Sequence[str], all_files: Sequence[str]) -> None:
    """``sample`` when the paths name samples the rows do not, else ``file``."""
    if not group.wildcard or not group.pattern:
        return
    samples = not _sample_column(columns) and _names_samples(group, all_files)
    name = "sample" if samples else "file"
    group.pattern = group.pattern.replace(f"{{{group.wildcard}}}", f"{{{name}}}")
    group.wildcard = name


def group_files(
    shapes: dict[str, tuple[Any, ...]], all_files: Sequence[str] = ()
) -> list[FileGroup]:
    """Unrecognised tabular files, grouped by shape.

    ``shapes`` maps each path to what its contents look like (its columns).
    Files of the same depth, extension and columns are one group when a single
    value tells them apart (``{sample}/{sample}.txt``); failing that, they are
    split by the patterns that cover most of them, and a file no pattern
    covers stands alone.
    """
    buckets: dict[tuple[Any, ...], list[str]] = {}
    for path, shape in shapes.items():
        posix = PurePosixPath(path)
        buckets.setdefault((len(posix.parts), posix.suffix.lower(), shape), []).append(path)
    groups: list[FileGroup] = []
    for (_, _, shape), members in buckets.items():
        members = sorted(members)
        columns = shape[1] if shape and shape[0] == "named" else ()
        whole = _as_group(members, "value") if len(members) > 1 else None
        found = [whole] if whole else []
        if not whole and len(members) > 1:
            found = _split_bucket(members, "value")
        elif not whole:
            found = [FileGroup(files=members, glob=members[0])]
        for group in found:
            _name_wildcard(group, columns, all_files or list(shapes))
        groups.extend(found)
    groups = _headerless_groups(groups, shapes, all_files or list(shapes))
    groups.sort(key=lambda g: g.files[0])
    _label_groups(groups)
    return groups


def _headerless_groups(
    groups: list[FileGroup], shapes: dict[str, tuple[Any, ...]], all_files: Sequence[str]
) -> list[FileGroup]:
    """Group files whose "header" is their first row of data.

    Files of one directory and one name pattern, as wide as each other, whose
    first rows share no name at all (``bowtie2out`` mappings) have no header:
    one row of data each, read as names. Files that share a column (``gene_id``
    and a sample's name) have one, and stay apart.
    """
    singles = [g for g in groups if len(g.files) == 1 and shapes[g.files[0]][0] == "named"]
    buckets: dict[tuple[Any, ...], list[str]] = {}
    for group in singles:
        path = group.files[0]
        posix = PurePosixPath(path)
        width = len(shapes[path][1])
        buckets.setdefault((str(posix.parent), posix.suffix.lower(), width), []).append(path)
    merged: set[str] = set()
    found: list[FileGroup] = []
    for members in buckets.values():
        if len(members) < 2:
            continue
        names = [set(shapes[p][1]) for p in members]
        if set.intersection(*names):
            continue
        group = _as_group(sorted(members), "value")
        if group is None:
            continue
        group.headerless = True
        _name_wildcard(group, (), all_files)
        found.append(group)
        merged.update(members)
    return [g for g in groups if g.files[0] not in merged or len(g.files) > 1] + found


def _group_label(group: FileGroup) -> str:
    """A short name: the file's name, or for a group its directory and kind.

    ``arg/abricate/*/*.txt`` is ``abricate``; ``bracken-db/*.bracken.tsv`` is
    ``bracken-db · bracken``: the last literal directory, then the last word of
    the name the files share, before its extension.
    """
    if len(group.files) == 1:
        return PurePosixPath(group.files[0]).name
    parts = PurePosixPath(group.glob).parts
    directories = [p for p in parts[:-1] if "*" not in p]
    directory = directories[-1] if directories else ""
    name = parts[-1]
    if "*" in name:
        tokens = [t.strip(_SEPARATORS) for t in name.split("*")[-1].split(".")[:-1]]
        kind = next((t for t in reversed(tokens) if t), "")
    else:
        kind = PurePosixPath(name).stem
    words = [directory] if directory else []
    if kind and kind != directory:
        words.append(kind)
    return " · ".join(words) or "files"


def _label_groups(groups: list[FileGroup]) -> None:
    for group in groups:
        group.label = _group_label(group)
    by_label: dict[str, list[FileGroup]] = {}
    for group in groups:
        by_label.setdefault(group.label, []).append(group)
    for same in by_label.values():
        if len(same) < 2:
            continue
        for group, where in zip(same, distinct_labels([g.glob for g in same])):
            group.label = f"{group.label} ({where})"


# Where a group goes: the section of the tool that wrote it. A directory the
# catalog names (a tool, or a MultiQC module) gives the tool's name and stage;
# any other gives a section in Other data, named after the directory.


@dataclass
class Home:
    """The section a group of unrecognised files goes to: the tool that wrote it."""

    key: str  # the directory it is named after
    name: str  # what the section says
    stage: str  # the stage tab it goes to; "other" is Other data
    catalog: bool = False


_WORDS = re.compile(r"[._\-\s]+")
_FORMAT_RANK = {".parquet": 0, ".tsv": 1, ".tab": 2, ".csv": 3, ".txt": 4}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _words(text: str) -> list[str]:
    return [w for w in _WORDS.split(text) if w]


def catalog_homes(entries: Iterable[CatalogEntry]) -> dict[str, tuple[str, str]]:
    """Every tool the catalog knows, by normalised id and name: its name and stage.

    MultiQC modules count (``kraken`` / "Kraken 2" is MultiQC's), and a tool's
    own entry wins over its module.
    """
    entries = list(entries)
    homes: dict[str, tuple[str, str]] = {}
    for entry in entries:
        if entry.id != "multiqc":
            continue
        for output in entry.outputs:
            origin = getattr(output, "origin_tool", None)
            if not origin:
                continue
            for key in (getattr(output, "mode", None), origin):
                if key and _norm(key):
                    homes.setdefault(_norm(key), (origin, entry.stage_of(output) or "other"))
    for entry in entries:
        if entry.id == "multiqc":
            continue
        for key in (entry.id, entry.name):
            if _norm(key):
                homes[_norm(key)] = (entry.name, entry.stage or "other")
    return homes


def _literal_dirs(group: FileGroup) -> list[str]:
    return [p for p in PurePosixPath(group.glob).parts[:-1] if "*" not in p]


def _name_part(group: FileGroup) -> str:
    """The group's file name without its extension or the value that varies."""
    name = PurePosixPath(group.glob).name
    stem = name.rsplit(".", 1)[0] if "." in name.lstrip("*") else name
    return stem.replace("*", " ")


def _display(key: str) -> str:
    text = key.replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text.islower() else text


def _catalog_key(directory: str, homes: dict[str, tuple[str, str]]) -> str | None:
    """The catalog tool a directory names: all of it, or exactly one of its words.

    ``deseq2_qc`` is DESeq2's; ``star_salmon`` names two tools, so neither.
    """
    if _norm(directory) in homes:
        return _norm(directory)
    hits = {_norm(w) for w in _words(directory)} & homes.keys()
    return hits.pop() if len(hits) == 1 else None


def place_groups(groups: Sequence[FileGroup], homes: dict[str, tuple[str, str]]) -> None:
    """Give each group a home: the tool directory it sits in.

    The deepest directory the catalog names is the tool (a tool's directory
    sits under its pipeline route: ``star_salmon/dupradar``).
    Otherwise it is the first directory below what every such group shares; a
    top directory that only holds tool directories (``arg/abricate``,
    ``arg/deeparg``) is looked through once.
    """
    rest: list[FileGroup] = []
    for group in groups:
        hit = next(
            (
                (d, key)
                for d in reversed(_literal_dirs(group))
                if (key := _catalog_key(d, homes)) is not None
            ),
            None,
        )
        if hit:
            name, stage = homes[hit[1]]
            group.home = Home(hit[0], name, stage, catalog=True)
        else:
            rest.append(group)
    if not rest:
        return
    lists = [_literal_dirs(g) for g in rest]
    root = 0
    while all(len(dirs) > root + 1 for dirs in lists) and len({dirs[root] for dirs in lists}) == 1:
        root += 1
    for group, dirs in zip(rest, lists):
        below = dirs[root:]
        if not below:
            key = " ".join(_words(_name_part(group))) or "files"
        else:
            key = below[0]
            if root == 0:
                # Looked through when no file sits in it and its directories are
                # not its own parts (``bracken/bracken-db`` stays Bracken's).
                under = [d[root:] for d in lists if d[root:][:1] == [key]]
                children = {u[1] for u in under if len(u) > 1}
                if all(len(u) > 1 for u in under) and not all(
                    _norm(child).startswith(_norm(key)) for child in children
                ):
                    key = below[1]
        group.home = Home(key, _display(key), "other")


def name_kinds(groups: Sequence[FileGroup]) -> None:
    """``group.kind``: what a group holds, in the words its section does not already say.

    Words of the tool's directory, words every group of files shares across the
    run (``Illumina_Hiseq_3000``, ``db``), numbers and repeats are dropped:
    ``bracken/bracken-db/{sample}_Illumina_Hiseq_3000_bracken-db.bracken.kraken2.report_bracken.txt``
    is a "Kraken2 report" of Bracken.
    """

    def name_words(group: FileGroup) -> set[str]:
        return {_norm(w) for w in _words(_name_part(group))}

    # Words every group of files of the run shares, and every group of a section.
    named = [g for g in groups if len(g.files) > 1]
    common: set[str] = set()
    if len(named) > 1:
        common = set.intersection(*(name_words(g) for g in named))
    by_home: dict[str, list[FileGroup]] = {}
    for group in groups:
        by_home.setdefault(group.home.name if group.home else "", []).append(group)
    shared = {
        home: set.intersection(*(name_words(g) for g in members)) if len(members) > 1 else set()
        for home, members in by_home.items()
    }
    for group in groups:
        dirs = _literal_dirs(group)
        home = group.home
        at = dirs.index(home.key) + 1 if home and home.key in dirs else 0
        drop = {_norm(w) for d in dirs[:at] for w in _words(d)} | common
        drop |= shared[home.name if home else ""]
        if home:
            drop |= {_norm(w) for w in _words(home.key) + _words(home.name)}
        parts: list[str] = []
        for segment in [*dirs[at:], _name_part(group)]:
            words = [w for w in _words(segment) if _norm(w) not in drop and not w.isdigit()]
            words = [
                w for i, w in enumerate(words) if _norm(w) not in {_norm(x) for x in words[:i]}
            ]
            drop |= {_norm(w) for w in words}
            if words:
                parts.append(" ".join(words))
        kind = " · ".join(parts)
        group.kind = kind[:1].upper() + kind[1:]
    # Two groups of one section saying the same: tell them apart by their paths.
    same: dict[tuple[str, str], list[FileGroup]] = {}
    for group in groups:
        same.setdefault((group.home.name if group.home else "", group.kind), []).append(group)
    for twins in same.values():
        if len(twins) > 1:
            for group, where in zip(twins, distinct_labels([g.glob for g in twins])):
                group.kind = f"{group.kind} ({where})" if group.kind else where
    for group in groups:
        name = group.home.name if group.home else group.label
        group.label = f"{name} · {group.kind}" if group.kind else name


def drop_format_twins(groups: list[FileGroup]) -> list[tuple[FileGroup, FileGroup]]:
    """Keep one of a table written in two formats (``x.csv`` and ``x.tsv``).

    Returns the (dropped, kept) pairs; the kept one is the more typed format.
    """
    best: dict[str, FileGroup] = {}
    dropped: list[tuple[FileGroup, FileGroup]] = []
    for group in groups:
        posix = PurePosixPath(group.glob)
        key = str(posix.with_suffix(""))
        rank = _FORMAT_RANK.get(posix.suffix.lower(), 9)
        kept = best.get(key)
        if kept is None:
            best[key] = group
        elif rank < _FORMAT_RANK.get(PurePosixPath(kept.glob).suffix.lower(), 9):
            dropped.append((kept, group))
            best[key] = group
        else:
            dropped.append((group, kept))
    gone = {id(d) for d, _ in dropped}
    groups[:] = [g for g in groups if id(g) not in gone]
    return dropped


def file_shape(data_root: Path, path: str) -> tuple[Any, ...] | None:
    """What a file's contents look like, to group it: its columns, or how many."""
    head = read_sample(data_root / path, rows=20)
    if head is None:
        return None
    if looks_headerless(head.columns):
        return ("headerless", head.width)
    return ("named", tuple(head.columns))


def propose_unrecognised(data_root: Path, path: str) -> dict[str, Any] | None:
    """What a single tabular file nothing recognised could show."""
    return propose_group(
        data_root, FileGroup(files=[path], glob=path, label=PurePosixPath(path).name)
    )


def _read_group(data_root: Path, group: FileGroup, has_header: bool):  # -> pl.DataFrame | None
    """A sample of the group's rows, each file's wildcard value in its own column."""
    import polars as pl

    files = group.files[:MAX_GROUP_READ]
    rows = max(50, 1000 // len(files))
    frames = []
    for path, value in zip(files, group.values or [None] * len(files)):
        frame = read_sample(data_root / path, rows=rows, has_header=has_header)
        if frame is None:
            continue
        if group.wildcard and value is not None and group.wildcard not in frame.columns:
            frame = frame.with_columns(pl.lit(value).alias(group.wildcard))
        frames.append(frame)
    if not frames:
        return None
    return pl.concat(frames, how="diagonal_relaxed") if len(frames) > 1 else frames[0]


def propose_group(data_root: Path, group: FileGroup) -> dict[str, Any] | None:
    """What a file, or a group of files of one shape, could show: a deterministic first guess.

    A sample column (the group's wildcard, else by name), up to four numeric
    columns as cards, up to three low-cardinality text columns as filters, one
    figure (a scatter of the first two numeric columns, else a box of the first
    numeric by the first category) and the table itself.
    """
    first = read_sample(data_root / group.files[0], rows=20)
    if first is None:
        return None
    headerless = (
        group.headerless if group.headerless is not None else looks_headerless(first.columns)
    )
    frame = _read_group(data_root, group, has_header=not headerless)
    if frame is None:
        return None
    path = group.files[0]
    fmt = (table_format(path) or ("tsv", None))[0]
    types = column_types(frame)
    if group.wildcard and group.wildcard in types:
        sample = group.wildcard
    else:
        sample = None if headerless else _sample_column(types)
    numeric = [
        c
        for c, t in types.items()
        if column_type(t) in ("int64", "float64")
        and c != sample
        and not _is_identifier(c)
        and frame[c].n_unique() > 1
    ][:4]
    categorical = [
        c
        for c, t in types.items()
        if column_type(t) in ("object", "category") and 1 < frame[c].n_unique() <= MAX_FILTER_VALUES
    ]
    if sample and sample in categorical:
        categorical.remove(sample)
        categorical.insert(0, sample)
    categorical = categorical[:3]
    # Colour and group by a real category, not by the sample (one colour per row).
    groups = [c for c in categorical if c != sample] or categorical
    # The sample has its own filter, on every tab; a group's filters are what
    # else narrows it: which file (variants of one output), a few-valued category.
    # Numbered columns (no header) mean nothing to filter by.
    filters = [group.wildcard] if group.wildcard == "file" else []
    filters += [
        c
        for c, t in types.items()
        if not headerless
        and column_type(t) in ("object", "category")
        and c not in (sample, group.wildcard)
        and not _is_identifier(c)
        and 1 < frame[c].n_unique() <= MAX_GROUP_FILTER_VALUES
    ]
    filters = filters[:MAX_GROUP_FILTERS]
    figure: dict[str, Any] | None = None
    if len(numeric) >= 2:
        kwargs = {"x": numeric[0], "y": numeric[1]}
        if groups:
            kwargs["color"] = groups[0]
        figure = {"visu_type": "scatter", "dict_kwargs": kwargs}
    elif numeric and groups:
        figure = {"visu_type": "box", "dict_kwargs": {"x": groups[0], "y": numeric[0]}}
    proposal = []
    if len(group.files) > 1:
        proposal.append(f"{len(group.files)} files, one per {group.wildcard}")
    if headerless:
        proposal.append("no header row: columns numbered")
    proposal += [f"card: mean of {c}" for c in numeric]
    proposal += [f"filter: {c}" for c in filters]
    if figure:
        kw = figure["dict_kwargs"]
        proposal.append(f"figure: {figure['visu_type']} of {kw['y']} against {kw['x']}")
    proposal.append("table")
    return {
        "path": group.glob if len(group.files) > 1 else path,
        "title": group.label,
        "n_files": len(group.files),
        "format": fmt,
        "n_columns": len(types),
        "columns": list(types)[:30],
        "sample_column": sample,
        "proposal": proposal,
        "_group": group,
        "_types": types,
        "_headerless": headerless,
        "_numeric": numeric,
        "_categorical": categorical,
        "_filters": filters,
        "_figure": figure,
    }


def _unknown_collection(proposal: dict[str, Any]) -> Collection:
    group: FileGroup = proposal["_group"]
    config = _table_config(group.files)
    if group.wildcard and group.pattern:
        config["scan"] = {
            "mode": "recursive",
            "scan_parameters": {
                "regex_config": {
                    "pattern": group.pattern,
                    "wildcards": [{"name": group.wildcard, "wildcard_regex": group.wildcard_regex}],
                }
            },
        }
    # Read as the proposal read it: ragged lines cut to the header's width, and
    # a first line of data kept as data.
    properties = config["dc_specific_properties"]
    if properties.get("format") != "parquet":
        kwargs = {**properties.get("polars_kwargs", {}), "truncate_ragged_lines": True}
        if proposal.get("_headerless"):
            kwargs["has_header"] = False
        properties["polars_kwargs"] = kwargs
    what = proposal["path"] if len(group.files) == 1 else f"{group.glob} ({len(group.files)} files)"
    tag = (
        PurePosixPath(group.files[0]).with_suffix("").as_posix()
        if len(group.files) == 1
        else group.label
    )
    return Collection(
        tag=slug(tag),
        kind="unknown",
        description=f"{what}, not recognised by the catalog, included on request",
        config=config,
        files=list(group.files),
        columns=proposal["_types"],
        sample_values=list(group.values) if group.wildcard == "sample" else [],
    )


# ---------------------------------------------------------------------------
# Tiles
# ---------------------------------------------------------------------------


def _lite_models() -> dict[str, Any]:
    from depictio.models.components.advanced_viz.component import AdvancedVizLiteComponent
    from depictio.models.components.lite import (
        CardLiteComponent,
        FigureLiteComponent,
        InteractiveLiteComponent,
        MultiQCLiteComponent,
        TableLiteComponent,
        TextLiteComponent,
    )

    return {
        "card": CardLiteComponent,
        "figure": FigureLiteComponent,
        "interactive": InteractiveLiteComponent,
        "table": TableLiteComponent,
        "text": TextLiteComponent,
        "multiqc": MultiQCLiteComponent,
        "advanced_viz": AdvancedVizLiteComponent,
    }


_CARD_FIELDS = (
    "aggregations",
    "secondary_layout",
    "breakdown_col",
    "top_n_count",
    "coverage_max",
    "threshold_value",
    "threshold_direction",
    "threshold_warn",
    "attrition_cols",
    "trend_col",
    "filter_expr",
)
_TABLE_FIELDS = (
    "columns",
    "page_size",
    "sortable",
    "filterable",
    "row_selection_enabled",
    "row_selection_column",
)


@dataclass
class Tile:
    component: dict[str, Any]
    headline: bool = False
    output_label: str = ""


class _Tagger:
    def __init__(self) -> None:
        self.seen: set[str] = set()

    def __call__(self, base: str) -> str:
        tag, n = slug(base, 60).replace("_", "-"), 2
        root = tag
        while tag in self.seen:
            tag, n = f"{root}-{n}", n + 1
        self.seen.add(tag)
        return tag


def _component(tagger: _Tagger, base: str, ctype: str, **fields: Any) -> dict[str, Any]:
    tag = tagger(base)
    return {
        "component_type": ctype,
        "tag": tag,
        # Deterministic, short and dash-free: the importer keeps it as is.
        "index": hashlib.sha1(tag.encode()).hexdigest()[:16],
        **fields,
    }


def _with_catalog_context(
    component: dict[str, Any], render: Render, output: CatalogOutput, entry: CatalogEntry
) -> dict[str, Any]:
    """Draw the render's marks on its chart tile and carry what its description cites.

    The marks (with their sources) and the output's reading guide travel under private keys
    for ``design_tab``'s ``describe``; both are removed before the dashboard is written.
    """
    apply_catalog_marks(component, render.marks)
    reading = output.reading
    attach_reading(
        component, reading.text if reading else None, reading.url if reading else entry.homepage
    )
    return component


def _render_tile(
    render: Render,
    output: CatalogOutput,
    entry: CatalogEntry,
    collection: Collection,
    workflow: str,
    tagger: _Tagger,
) -> dict[str, Any] | str:
    """One catalog render as a component dict, or the reason it was left out."""
    from depictio.catalog.payload import advanced_viz_persist_config
    from depictio.models.components.advanced_viz.catalog import (
        role_config_key,
        with_inferred_structure_source,
    )

    missing = render.bound_columns() - set(collection.columns)
    if collection.columns and missing:
        return f"binds {sorted(missing)}, which {collection.tag} does not have"
    base = {
        "workflow_tag": workflow,
        "data_collection_tag": collection.tag,
        "section": entry.name,
    }
    stem = f"{collection.tag}-{render.component}"
    kind = render.component
    if kind == "card":
        assert render.column and render.aggregation
        fields: dict[str, Any] = {
            "title": render.title or card_title(render.column, render.aggregation),
            "column_name": render.column,
            "aggregation": render.aggregation,
        }
        ctype = column_type(collection.columns.get(render.column))
        if ctype:
            fields["column_type"] = ctype
        for name in _CARD_FIELDS:
            value = getattr(render, name)
            if value not in (None, [], ""):
                fields[name] = value
        return _component(tagger, stem, "card", **base, **fields)
    if kind == "figure":
        fields = {"title": _output_label(output)}
        if render.code:
            fields |= {"mode": "code", "code_content": render.code}
        else:
            fields |= {"visu_type": render.visu_type, "dict_kwargs": dict(render.dict_kwargs)}
        return _with_catalog_context(
            _component(tagger, stem, "figure", **base, **fields), render, output, entry
        )
    if kind == "interactive":
        assert render.column_name and render.interactive_type
        fields = {
            "title": pretty(render.column_name),
            "interactive_component_type": render.interactive_type,
            "column_name": render.column_name,
        }
        ctype = column_type(collection.columns.get(render.column_name))
        if ctype in ("bool", "timedelta"):
            return f"filter on {render.column_name}: no control fits a {ctype} column"
        if ctype:
            fields["column_type"] = ctype
        return _component(tagger, stem, "interactive", **base, **fields)
    if kind == "table":
        fields = {"title": _output_label(output)}
        for name in _TABLE_FIELDS:
            value = getattr(render, name)
            if value not in (None, [], ""):
                fields[name] = value
        return _component(tagger, stem, "table", **base, **fields)
    if kind == "advanced_viz":
        assert render.kind
        config = advanced_viz_persist_config(output, render) or {
            role_config_key(render.kind, role): col for role, col in render.roles.items()
        }
        config = with_inferred_structure_source(render.kind, {**config, "viz_kind": render.kind})
        fields = {
            "title": f"{_output_label(output)}: {render.kind.replace('_', ' ')}",
            "viz_kind": render.kind,
            "config": config,
        }
        if render.id:
            fields["use"] = f"{entry.id}/{render.id}"
        return _with_catalog_context(
            _component(tagger, stem, "advanced_viz", **base, **fields), render, output, entry
        )
    return f"{kind} tiles are not composed"


def _ordered_renders(output: CatalogOutput) -> list[Render]:
    indexed = list(enumerate(output.renders_as))
    indexed.sort(key=lambda ir: (ir[1].priority is None, ir[1].priority or 0, ir[0]))
    return [r for _, r in indexed]


def _validate(component: dict[str, Any], models: dict[str, Any]) -> str | None:
    model = models.get(component["component_type"])
    if model is None:
        return f"unknown component type {component['component_type']}"
    try:
        model.model_validate(component)
    except Exception as exc:
        return str(exc).splitlines()[0][:200]
    return None


def _collection_tiles(
    collection: Collection,
    workflow: str,
    tagger: _Tagger,
    models: dict[str, Any],
    skipped: list[Skipped],
) -> list[Tile]:
    tiles: list[Tile] = []
    assert collection.tool is not None
    for output in collection.outputs:
        for render in _ordered_renders(output):
            built = _render_tile(render, output, collection.tool, collection, workflow, tagger)
            if isinstance(built, str):
                skipped.append(Skipped(f"{output.id} {render.component}", built))
                continue
            problem = _validate(built, models)
            if problem:
                skipped.append(Skipped(f"{output.id} {render.component}", problem))
                continue
            tiles.append(Tile(built, bool(render.headline), _output_label(output)))
    if not any(t.component.get("viz_kind") in GENOME_KINDS for t in tiles):
        genome = _genome_tile(collection, workflow, tagger)
        if genome is not None and _validate(genome, models) is None:
            label = _output_label(collection.outputs[0]) if collection.outputs else collection.tag
            tiles.append(Tile(genome, False, label))
    return tiles


_CHR_COL = re.compile(r"^#?(chr|chrom|chromosome|seqname|seqnames|seqid|contig)$", re.I)
_POS_COL = re.compile(r"^(pos|position|start|begin|chromstart|start_pos)$", re.I)
_END_COL = re.compile(r"^(end|stop|chromend|end_pos)$", re.I)
_SCORE_WORDS = frozenset(
    "log10 score signal fold fc af vaf depth coverage count counts pvalue qvalue padj fdr "
    "tpm reads psi dpsi enrichment".split()
)


def _genome_tile(collection: Collection, workflow: str, tagger: _Tagger) -> dict[str, Any] | None:
    """A genome view of a collection whose rows sit on the genome (a chromosome and
    a position column, a measure to place them by) when the catalog draws none:
    peaks, splicing events, variants, binned signal. Their reference templates
    open a Locus tab on such rows."""
    columns = collection.columns
    chr_col = next((c for c in columns if _CHR_COL.match(c)), None)
    pos_col = next((c for c in columns if _POS_COL.match(c)), None)
    if chr_col is None or pos_col is None or collection.tool is None:
        return None
    end_col = next((c for c in columns if _END_COL.match(c)), None)
    numeric = [
        c
        for c, dtype in columns.items()
        if str(dtype).startswith(("Int", "UInt", "Float")) and c not in (pos_col, end_col)
    ]
    if not numeric:
        return None
    score = next(
        (c for c in numeric if set(re.split(r"[^a-z0-9]+", c.lower())) & _SCORE_WORDS),
        numeric[0],
    )
    config: dict[str, Any] = {
        "viz_kind": "genome_view",
        "chr_col": chr_col,
        "pos_col": pos_col,
        "score_col": score,
        "score_title": pretty(score),
        "mark": "rect" if end_col else "point",
    }
    if end_col:
        config["end_col"] = end_col
    sample = _sample_column(columns)
    if sample:
        config["sample_col"] = sample
    label = _output_label(collection.outputs[0]) if collection.outputs else collection.tag
    return _component(
        tagger,
        f"{collection.tag}-genome-view",
        "advanced_viz",
        workflow_tag=workflow,
        data_collection_tag=collection.tag,
        section=collection.tool.name,
        title=f"{label}: along the genome",
        viz_kind="genome_view",
        config=config,
    )


# How a group's numeric columns are shown, in turn, so a row of cards reads
# like the reference dashboards': each card the summary its shape calls for.
_NUMERIC_LAYOUTS = (
    ("median", "box_plot", "{} (distribution)"),
    ("median", "histogram", "{} (histogram)"),
    ("median", "grid", "{} (quartiles)"),
)


def _glance_cards(
    proposal: dict[str, Any], samples: set[str] | frozenset[str] = frozenset()
) -> list[dict[str, str]]:
    """At most four cards for a group, none like its neighbour.

    The samples it covers (when its paths name them), its numeric columns as a
    box plot, a histogram and quartiles in turn, and a few-valued category as
    a donut. A column named after a sample (a matrix's) is a value per sample,
    not a measure: it gets no card.
    """
    group: FileGroup = proposal["_group"]
    numeric = [c for c in proposal["_numeric"] if c not in samples]
    cards: list[dict[str, str]] = []
    if group.wildcard == "sample" and "sample" in proposal["_types"]:
        cards.append(
            {"column": "sample", "aggregation": "nunique", "layout": "top_n", "title": "Samples"}
        )
    category = next((c for c in proposal["_filters"] if c != "file"), None)
    room = 4 - len(cards) - (1 if category else 0)
    for i, column in enumerate(numeric[:room]):
        aggregation, layout, title = _NUMERIC_LAYOUTS[i % len(_NUMERIC_LAYOUTS)]
        cards.append(
            {
                "column": column,
                "aggregation": aggregation,
                "layout": layout,
                "title": title.format(pretty(column)),
            }
        )
    if category:
        cards.append(
            {
                "column": category,
                "aggregation": "nunique",
                "layout": "donut",
                "title": pretty(category),
            }
        )
    return cards


def _glance_row(per_group: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """One row of cards for a section: four at most, the samples once, then a
    card from each group in turn, so no group fills the row alone."""
    queues = [[c for c in tiles if c["component_type"] == "card"] for tiles in per_group]
    row: list[dict[str, Any]] = []
    seen_samples = False
    while len(row) < 4 and any(queues):
        for queue in queues:
            while queue:
                card = queue.pop(0)
                if card.get("column_name") == "sample" and card.get("secondary_layout") == "top_n":
                    if seen_samples:
                        continue
                    seen_samples = True
                row.append(card)
                break
            if len(row) == 4:
                break
    return row


def _unknown_tiles(
    collection: Collection,
    proposal: dict[str, Any],
    workflow: str,
    tagger: _Tagger,
    models: dict[str, Any],
    skipped: list[Skipped],
    shared: bool = False,
    samples: set[str] | frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """A group's tiles, in its tool's section, titled by what the group holds.

    ``shared``: the section holds other groups too, so cards and filters say
    which group they read.
    """
    group: FileGroup = proposal["_group"]
    section = group.home.name if group.home else proposal["title"]
    kind = group.kind
    tell = f"{kind} · " if shared and kind else ""
    base = {
        "workflow_tag": workflow,
        "data_collection_tag": collection.tag,
        "section": section,
    }
    types = proposal["_types"]
    built: list[dict[str, Any]] = []
    for spec in _glance_cards(proposal, samples):
        column, aggregation, layout = spec["column"], spec["aggregation"], spec["layout"]
        extra: dict[str, Any] = {}
        if layout == "box_plot":
            extra["aggregations"] = ["box_plot_stats"]
        elif layout == "grid":
            extra["aggregations"] = ["min", "q1", "q3", "max"]
        elif layout in ("top_n", "donut"):
            extra |= {"breakdown_col": column, "top_n_count": 3}
        built.append(
            _component(
                tagger,
                f"{collection.tag}-card",
                "card",
                **base,
                title=tell + spec["title"],
                column_name=column,
                aggregation=aggregation,
                column_type=column_type(types[column]),
                secondary_layout=layout,
                **extra,
            )
        )
    for column in proposal["_filters"]:
        built.append(
            _component(
                tagger,
                f"{collection.tag}-filter",
                "interactive",
                **base,
                title=pretty(column) + (f" ({kind})" if shared and kind else ""),
                interactive_component_type="MultiSelect",
                column_name=column,
                column_type=column_type(types[column]),
            )
        )
    figure = proposal["_figure"]
    # Numbered columns, or one sample against another (a matrix's), plot
    # nothing anyone asked about.
    if figure and (
        proposal.get("_headerless")
        or {figure["dict_kwargs"]["x"], figure["dict_kwargs"]["y"]} & set(samples)
    ):
        figure = None
    if figure:
        kw = figure["dict_kwargs"]
        built.append(
            _component(
                tagger,
                f"{collection.tag}-figure",
                "figure",
                **base,
                title=tell
                + f"{_short(pretty(kw['y']))} against {_lower_first(_short(pretty(kw['x'])))}",
                **figure,
            )
        )
    # The file's own columns, the sample first: not ingestion's bookkeeping.
    columns = list(types)
    if group.wildcard in columns:
        columns.remove(group.wildcard)
        columns.insert(0, group.wildcard)
    built.append(
        _component(
            tagger,
            f"{collection.tag}-table",
            "table",
            **base,
            title=kind or "Table",
            columns=columns,
        )
    )
    kept: list[dict[str, Any]] = []
    for component in built:
        problem = _validate(component, models)
        if problem:
            skipped.append(Skipped(f"{proposal['path']} {component['component_type']}", problem))
        else:
            kept.append(component)
    return kept


# ---------------------------------------------------------------------------
# General statistics across tools
# ---------------------------------------------------------------------------

_POLARS_AGG = {
    "average": "mean",
    "median": "median",
    "sum": "sum",
    "min": "min",
    "max": "max",
    "nunique": "n_unique",
    "count": "len",
}


CHART_TYPES = frozenset({"figure", "advanced_viz", "multiqc", "jbrowse", "map", "image"})


def _has_chart(tab: dict[str, Any]) -> bool:
    """A figure of some kind; a record card reads one row, it charts nothing."""
    return any(
        c.get("component_type") in CHART_TYPES and c.get("viz_kind") != "record_card"
        for c in tab.get("components") or []
    )


def _collection_frame(
    collection: Collection,
    data_root: Path,
    frame_of_tag=None,
    failures: dict[str, str] | None = None,
):  # -> pl.DataFrame | None
    """A collection's rows as ingestion would read them, or None when they cannot be read here.

    A recipe that reads other collections (``needs``) is run on their rows when
    ``frame_of_tag`` gives them, else left out.

    ``failures``: filled with why a recipe failed on this run's files (by tag and
    alias). Ingestion runs the same recipe on the same files, so it fails there
    too, and a recipe that needs one fails with it.
    """
    import polars as pl

    try:
        if collection.kind == "recipe" and collection.recipe:
            from depictio.recipes import execute_recipe, load_recipe

            extra: dict[str, Any] = {}
            if collection.needs:
                if frame_of_tag is None:
                    return None  # its inputs are other collections, only joined at ingestion
                for source in load_recipe(collection.recipe).SOURCES:
                    if source.dc_ref is None:
                        continue
                    frame = frame_of_tag(source.dc_ref)
                    if frame is None and not source.optional:
                        if failures is not None and source.dc_ref in failures:
                            _record_failure(
                                failures,
                                collection,
                                f"it reads {source.dc_ref}: {failures[source.dc_ref]}",
                            )
                        return None
                    extra[source.ref] = frame
            overrides = {
                ref: o.get("path") or o.get("glob_pattern") or ""
                for ref, o in collection.overrides.items()
            }
            return execute_recipe(
                collection.recipe,
                data_root,
                overrides=overrides or None,
                extra_sources=extra or None,
            )
        kwargs = (collection.config.get("dc_specific_properties") or {}).get("polars_kwargs")
        if (
            collection.kind == "provider"
            and kwargs
            and (
                kwargs.get("new_columns") or kwargs.get("comment_prefix") or kwargs.get("skip_rows")
            )
        ):
            # Text reports (one whole line per row) and declared raw scans (headerless,
            # under comment lines): read with the scan options ingestion uses, or a
            # recipe that parses them sees no rows here.
            frames = [
                pl.scan_csv(data_root / f, **kwargs).head(1_000_000).collect()
                for f in collection.files[:200]
            ]
        elif collection.kind == "provider" and kwargs and kwargs.get("include_file_paths"):
            # A table scan adding the path of each row's file, as ingestion does.
            path_column = kwargs["include_file_paths"]
            declared = (collection.config.get("dc_specific_properties") or {}).get("format")
            frames = []
            for f in collection.files[:200]:
                frame = read_sample(data_root / f, rows=1_000_000, declared=declared)
                if frame is not None:
                    frames.append(frame.with_columns(pl.lit(str(data_root / f)).alias(path_column)))
        else:
            frames = [read_sample(data_root / f, rows=1_000_000) for f in collection.files[:200]]
        frames = [f for f in frames if f is not None]
        return pl.concat(frames, how="diagonal_relaxed") if frames else None
    except Exception as exc:
        if failures is not None and collection.kind == "recipe":
            _record_failure(failures, collection, str(exc))
        logger.info(f"Compose: cannot read {collection.tag} here ({exc})")
        return None


def _record_failure(failures: dict[str, str], collection: Collection, why: str) -> None:
    for key in (collection.tag, *collection.aliases):
        failures.setdefault(key, why)


def general_statistics(
    collections: Sequence[Collection],
    tiles: dict[str, list[Tile]],
    data_root: Path,
    frame_of=None,
):  # -> pl.DataFrame | None
    """One row per sample, one column per headline card, joined across tools.

    MultiQC's General Statistics for the outputs the catalog knows: each
    collection with headline cards and a sample column is aggregated per sample
    the way each card aggregates the whole table, sample names are normalised
    (`strip_stage_suffixes`), and the per-tool tables are joined on them.
    """
    import polars as pl

    from depictio.recipes.lib.sample_ids import strip_stage_suffixes

    joined = None
    names: set[str] = set()  # one column per name: two cards titled alike are one measure
    for collection in collections:
        cards = [
            t.component
            for t in tiles.get(collection.tag, [])
            if t.headline
            and t.component["component_type"] == "card"
            and t.component["aggregation"] in _POLARS_AGG
        ]
        if not cards or collection.tool is None:
            continue
        sample = _sample_column(collection.columns)
        if sample is None:
            continue
        frame = frame_of(collection) if frame_of else _collection_frame(collection, data_root)
        if frame is None or sample not in frame.columns:
            continue
        exprs = []
        for card in cards:
            column, agg = card["column_name"], card["aggregation"]
            if column not in frame.columns or column == sample:
                continue
            name = f"{collection.tool.name}: {card['title']}"
            if name in names:
                continue
            names.add(name)
            expr = pl.len() if agg == "count" else getattr(pl.col(column), _POLARS_AGG[agg])()
            exprs.append(expr.alias(name))
        if not exprs:
            continue
        per_sample = (
            frame.with_columns(
                pl.col(sample)
                .cast(pl.String)
                .map_elements(strip_stage_suffixes, return_dtype=pl.String)
                .alias("sample")
            )
            .group_by("sample")
            .agg(exprs)
        )
        joined = (
            per_sample
            if joined is None
            else joined.join(per_sample, on="sample", how="full", coalesce=True)
        )
    if joined is None or joined.height == 0:
        return None
    return joined.sort("sample")


# ---------------------------------------------------------------------------
# One Samples filter for every collection
# ---------------------------------------------------------------------------

SAMPLES_FILE = "samples.tsv"
#: A CRISPR screen names thousands of samples; past this, a column holds something else.
MAX_SAMPLE_VALUES = 20000
MAX_SAMPLE_NAME = 80
HUB_SAMPLE_COLUMNS = tuple(c for c in SAMPLE_COLUMNS if c != "id")


@dataclass
class SampleHub:
    """Every sample of the run, one row each, and the links that let it filter everything."""

    collection: Collection
    links: list[dict[str, Any]]
    samples: list[str]
    # The column grouping the samples (a condition, a status), when the run says one.
    group_column: str | None = None
    # The one attribute of the samples that colours charts (``pick_attribute``), the value
    # of each sample, and why it was chosen; ``None`` when no column of the sheet can colour.
    attribute: AttributeChoice | None = None
    # How each collection names its samples: its sample column, and each of its values'
    # sample (``canonical_samples``), so an attribute can be copied onto its rows.
    sample_columns: dict[str, str] = field(default_factory=dict)
    canon: dict[str, str] = field(default_factory=dict)


def canonical_samples(values: Iterable[str]) -> dict[str, str]:
    """Each value's sample: the shortest value it extends at a separator.

    ``MOCK_001_Illumina_Hiseq_3000_1`` (a MultiQC name) is ``MOCK_001`` when the
    run also names ``MOCK_001`` (a path); ``S1`` and ``S10`` stay two samples.
    Stage suffixes go first (``.sorted.bam``).
    """
    from depictio.recipes.lib.sample_ids import strip_stage_suffixes

    base = {v: strip_stage_suffixes(v) for v in values}
    keys = sorted(set(base.values()), key=lambda k: (len(k), k))
    canon: dict[str, str] = {}
    for key in keys:
        canon[key] = key
        # The shortest value this one extends at a separator: its prefixes there.
        for i, char in enumerate(key):
            if char in "_-. " and 0 < i and key[:i] in canon:
                canon[key] = canon[key[:i]]
                break
    return {v: canon[b] for v, b in base.items()}


def _sample_values(
    collection: Collection, data_root: Path, frame_of
) -> tuple[str, list[str]] | None:
    """A collection's sample column and the values in it, or None."""
    import polars as pl

    try:
        if collection.kind == "multiqc":
            # The General Statistics rows: other tables key their rows by other
            # things (FastQC's overrepresented sequences, by sequence).
            frame = (
                pl.scan_parquet(data_root / collection.files[0])
                .select("anchor", "sample")
                .filter(pl.col("anchor").str.contains("general_stats"))
                .select("sample")
                .drop_nulls()
                .unique()
                .collect()
            )
            return "sample", frame["sample"].cast(pl.String).to_list()
        if collection.sample_values:
            return "sample", list(collection.sample_values)
        if collection.kind not in ("raw", "recipe", "unknown", "general_stats"):
            return None
        # Named for samples, not merely ``id``: an id column names genes or reads too.
        column = next((c for c in collection.columns if c.lower() in HUB_SAMPLE_COLUMNS), None)
        if column is None or column_type(collection.columns[column]) not in ("object", "category"):
            return None
        frame = frame_of(collection)
        if frame is None or column not in frame.columns:
            return None
        values = frame[column].cast(pl.String).drop_nulls().unique().to_list()
        if any(len(v) > MAX_SAMPLE_NAME for v in values):
            return None  # sequences, paths or free text, not sample names
        return column, values
    except Exception as exc:
        logger.info(f"Samples: skipped {collection.tag} ({exc})")
        return None


#: Where a run keeps the sheet it was started from: nf-core copies it to
#: ``pipeline_info/`` (``samplesheet.valid.csv``), most runs also ship ``input/``, with the
#: metadata table that describes the samples (ampliseq's ``Metadata.tsv``) beside it.
_SHEET_FILE = re.compile(
    r"(?:^|/)(?:input|inputs|pipeline_info)/[^/]*(?:samplesheet|sample_sheet|design|metadata)[^/]*\.(?:csv|tsv)$",
    re.IGNORECASE,
)
_SHEET_ID_COLUMNS = ("sample", "sample_id", "sampleid", "id", "sample_name")
#: Columns of a sheet that say where the reads are or how to run, never a group.
_SHEET_RUN_WORDS = frozenset(
    "fastq fastq_1 fastq_2 bam bai cram fasta gtf gff input_file filepath path file "
    "single_end is_transcripts nanopolish_fast5 barcode lane control control_id is_control "
    "strandedness".split()
)
MAX_SHEET_GROUPS = 4
MAX_GROUP_VALUES = 12
_NAME_GROUP = re.compile(r"^(?P<condition>.+?)[_.-](?:rep|r|replicate)(?P<replicate>\d+)$", re.I)


def _sheet_sample(value: str, samples: Sequence[str]) -> str | None:
    """The hub sample a sheet's id names: itself, or the sample it extends at a
    separator (``SRR536350_T1`` is ``SRR536350``, a technical repeat)."""
    if value in samples:
        return value
    found = [s for s in samples if value.startswith(s) and value[len(s) : len(s) + 1] in "_-. "]
    return max(found, key=len) if found else None


def sample_groups(data_root: Path, samples: Sequence[str]) -> dict[str, dict[str, str]]:
    """Group columns of the run's samples: ``{column: {sample: value}}``.

    Read from the sheet the run was started from (a condition, a treatment, a
    tumour/normal status, a time point, a replicate), the columns that hold one
    value per sample and 2 to 12 values in all. Without a sheet, from the names
    when every one reads ``<condition>_REP<n>`` (``GM12878_REP1``, ``A549_R2``)
    and at least two conditions come out.
    """
    import polars as pl

    groups: dict[str, dict[str, str]] = {}
    sheets = sorted(
        (
            f
            for f in data_root.rglob("*")
            if f.is_file()
            and _SHEET_FILE.search(f.relative_to(data_root).as_posix())
            and "_mqc" not in f.name
        ),
        key=lambda f: (".valid" not in f.name, len(f.parts), f.name),
    )[:6]
    for sheet in sheets:
        try:
            frame = pl.read_csv(
                sheet, separator="\t" if sheet.suffix == ".tsv" else ",", infer_schema_length=0
            )
        except Exception:  # noqa: BLE001 - a sheet the reader cannot parse adds nothing
            continue
        id_col = next(
            (c for c in frame.columns if c.lower() in _SHEET_ID_COLUMNS),
            None,
        )
        if id_col is None:
            continue
        frame = frame.with_columns(
            pl.col(id_col)
            .map_elements(lambda v: _sheet_sample(str(v), samples), return_dtype=pl.String)
            .alias("_hub")
        ).filter(pl.col("_hub").is_not_null())
        if frame["_hub"].n_unique() < 2:
            continue
        for column in frame.columns:
            if (
                column in (id_col, "_hub")
                or column in groups
                or column.lower() in _SHEET_RUN_WORDS
                or len(groups) >= MAX_SHEET_GROUPS
            ):
                continue
            pairs = frame.select("_hub", column).drop_nulls().unique()
            if pairs.is_empty() or pairs["_hub"].n_unique() != pairs.height:
                continue  # not one value per sample
            n_values = pairs[column].n_unique()
            named_group = any(w in column.lower() for w in _GROUP_WORDS)
            if not 2 <= n_values <= MAX_GROUP_VALUES or (
                n_values >= pairs.height and not named_group
            ):
                continue  # one group, or a name per sample (a tumour and its normal: two)
            if any(_FILE_VALUE.search(str(v)) for v in pairs[column].head(10).to_list()):
                continue
            groups[column] = dict(zip(pairs["_hub"].to_list(), pairs[column].to_list()))
        if groups:
            return groups
    named = {s: m for s in samples if (m := _NAME_GROUP.match(s))}
    # Most names, not all: a stray row (a tool's run-wide total) stays without a group.
    if len(named) >= 4 and 3 * len(named) >= 2 * len(samples):
        condition = {s: m.group("condition") for s, m in named.items()}
        if 2 <= len(set(condition.values())) < len(named):
            replicate = {s: m.group("replicate") for s, m in named.items() if m}
            return {"condition": condition, "replicate": replicate}
    return {}


#: Rows a tool adds for the whole run beside its samples' (``all``, ``total``).
AGGREGATE_ROWS = frozenset(
    "all total totals summary combined merged overall average mean none na nan null".split()
)


def sample_hub(
    collections: Sequence[Collection], data_root: Path, out: Path, frame_of
) -> SampleHub | None:
    """The run's samples as one table, linked to every collection that names them.

    Samples are read from each collection's sample column (or its paths), and
    from MultiQC's report; a value extending another at a separator is the
    same sample. Each link says how the collection names each sample: as is
    (``direct``), or through explicit variants (``sample_mapping``).
    """
    import polars as pl

    sources: list[tuple[Collection, str, list[str]]] = []
    for collection in collections:
        found = _sample_values(collection, data_root, frame_of)
        if found and found[1]:
            sources.append((collection, found[0], sorted({str(v) for v in found[1]})))
        elif collection.kind == "multiqc":
            # No General Statistics to read names from: the server maps them live.
            sources.append((collection, "sample", []))
    values = {
        v for _, _, vs in sources for v in vs if v.strip() and v.lower() not in AGGREGATE_ROWS
    }
    if not sources or len(values) > MAX_SAMPLE_VALUES:
        return None
    canon = canonical_samples(values)
    samples = sorted(set(canon.values()))
    if len(samples) < 2:
        return None
    path = out / SAMPLES_FILE
    groups = sample_groups(data_root, samples)
    pl.DataFrame(
        {"sample": samples, **{c: [g.get(s) for s in samples] for c, g in groups.items()}}
    ).write_csv(path, separator="\t")
    taken = {c.tag for c in collections}
    tag = next(t for t in ("samples", "run_samples", "all_samples_of_the_run") if t not in taken)
    hub = Collection(
        tag=tag,
        kind="samples",
        description="Every sample of the run, one row each: the Samples filter, linked to "
        "every collection that names samples",
        config={
            "type": "Table",
            "scan": {"mode": "single", "scan_parameters": {"filename": str(path)}},
            "dc_specific_properties": {"format": "tsv", "polars_kwargs": {"separator": "\t"}},
        },
        stage="qc",
        columns={"sample": "object", **{c: "object" for c in groups}},
    )
    links = []
    for collection, column, names in sources:
        mapping: dict[str, list[str]] = {}
        for name in names:
            if name in canon:
                mapping.setdefault(canon[name], []).append(name)
        same = all(variants == [sample] for sample, variants in mapping.items())
        if collection.kind == "multiqc":
            target_type = "multiqc"
            config = {"resolver": "sample_mapping", **({"mappings": mapping} if mapping else {})}
        elif same:
            target_type, config = "table", {"resolver": "direct", "target_field": column}
        else:
            target_type = "table"
            config = {"resolver": "sample_mapping", "mappings": mapping, "target_field": column}
        links.append(
            {
                "source_dc_tag": tag,
                "source_column": "sample",
                "target_dc_tag": collection.tag,
                "target_type": target_type,
                "link_config": config,
                "description": f"The Samples filter narrows {collection.tag}",
                "enabled": True,
            }
        )
    ranked = sorted(
        (c for c in groups if "replicate" not in c.lower()),
        key=lambda c: next(
            (i for i, w in enumerate(_GROUP_WORDS) if w in c.lower()), len(_GROUP_WORDS)
        ),
    )
    attribute = pick_attribute(groups, samples)
    group = attribute.column if attribute else (ranked[0] if ranked else None)
    return SampleHub(
        collection=hub,
        links=links,
        samples=samples,
        group_column=group,
        attribute=attribute,
        sample_columns={collection.tag: column for collection, column, _ in sources},
        canon=canon,
    )


# ---------------------------------------------------------------------------
# The samples' attribute on the rows that plot
# ---------------------------------------------------------------------------

#: Rows a collection may have to be copied with the attribute: a per-sample table, not a
#: table of reads or variants.
CARRIER_MAX_ROWS = 100_000
#: Share of a collection's rows whose sample the sheet describes, for the copy to be worth it.
CARRIER_MIN_COVERAGE = 0.5
CARRIER_DIR = "annotated"
CARRIER_KIND = "annotated"


def _attribute_column(frame, column: str, hub: SampleHub):
    """``frame`` with the sample attribute added, read off its ``column`` of sample names.

    A row whose sample the sheet does not describe reads ``NOT_SET``. ``None`` when the
    sheet describes fewer than ``CARRIER_MIN_COVERAGE`` of the rows.
    """
    import polars as pl

    attribute = hub.attribute
    if attribute is None or frame.is_empty():
        return None
    names = frame[column].cast(pl.String).drop_nulls().unique().to_list()
    mapping = {
        n: attribute.values[hub.canon[n]]
        for n in names
        if n in hub.canon and hub.canon[n] in attribute.values
    }
    if not mapping:
        return None
    carried = frame.with_columns(
        pl.col(column)
        .cast(pl.String)
        .replace_strict(mapping, default=None, return_dtype=pl.String)
        .alias(attribute.column)
    )
    if carried[attribute.column].null_count() > (1 - CARRIER_MIN_COVERAGE) * carried.height:
        return None
    return carried.with_columns(pl.col(attribute.column).fill_null(NOT_SET))


class AttributeCarriers:
    """Copies of collections whose rows name samples, with the run's sample attribute added.

    The sample sheet's attribute (a condition, a habitat) lives on the samples collection
    only, and a figure draws one collection, so a chart of samples had nothing to colour by.
    The platform has no render-time join, so the attribute is carried onto the rows at
    compose time, like ``samples.tsv`` and ``general_stats.tsv``: a copy of the collection
    written next to the template, scanned as a table, linked to the Samples hub through the
    same link as the collection it copies (same sample column, same name mapping). Made on
    demand, for a chart that would otherwise stay flat; ``drop_unused`` removes the copies
    no chart ended up reading.
    """

    def __init__(
        self,
        hub: SampleHub,
        out: Path,
        collections: list[Collection],
        by_tag: dict[str, Collection],
        frames: dict[str, Any],
        frame_of,
    ) -> None:
        self.hub = hub
        self.out = out
        self.collections = collections
        self.by_tag = by_tag
        self.frames = frames
        self.frame_of = frame_of
        self.made: dict[str, Carrier | None] = {}  # by the collection copied
        self.copies: dict[str, str] = {}  # copy tag -> collection tag

    def carrier_of(self, tag: str) -> Carrier | None:
        if tag not in self.made:
            try:
                self.made[tag] = self._make(tag)
            except Exception as exc:  # noqa: BLE001, a collection that cannot be copied stays as is
                logger.info(f"Samples attribute: {tag} not copied ({exc})")
                self.made[tag] = None
        return self.made[tag]

    def _make(self, tag: str) -> Carrier | None:
        import polars as pl

        attribute = self.hub.attribute
        source = self.by_tag.get(tag)
        column = self.hub.sample_columns.get(tag)
        if attribute is None or source is None or column is None:
            return None
        if source.kind not in ("raw", "recipe", "unknown"):
            return None
        frame = self.frame_of(source)
        if (
            frame is None
            or column not in frame.columns
            or attribute.column in frame.columns
            or not 0 < frame.height <= CARRIER_MAX_ROWS
        ):
            return None
        carried = _attribute_column(frame, column, self.hub)
        if carried is None:
            return None
        new_tag = f"{tag}_by_{slug(attribute.column)}"
        while new_tag in self.by_tag:
            new_tag += "_"
        path = self.out / CARRIER_DIR / f"{new_tag}.tsv"
        path.parent.mkdir(parents=True, exist_ok=True)
        carried.write_csv(path, separator="\t")
        # What ingestion will read back, so the checks run on the rows the viewer gets.
        read = pl.read_csv(path, separator="\t", infer_schema_length=10000)
        copy = Collection(
            tag=new_tag,
            kind=CARRIER_KIND,
            description=f"{tag} with the run's {attribute.column} added to each row, so its "
            f"charts of samples can be coloured by it (copied by depictio at compose time)",
            config={
                "type": "Table",
                "scan": {"mode": "single", "scan_parameters": {"filename": str(path)}},
                "dc_specific_properties": {"format": "tsv", "polars_kwargs": {"separator": "\t"}},
            },
            stage=source.stage,
            tool=source.tool,
            columns={k: _dtype_name(v) for k, v in read.schema.items()},
        )
        self.collections.append(copy)
        self.by_tag[new_tag] = copy
        self.frames[new_tag] = read
        self.copies[new_tag] = tag
        for link in [lk for lk in self.hub.links if lk["target_dc_tag"] == tag]:
            self.hub.links.append(
                {
                    **link,
                    "target_dc_tag": new_tag,
                    "description": f"The Samples filter narrows {new_tag}",
                }
            )
        profile = _profile(copy, self.frame_of, prefer=attribute.column)
        return Carrier(new_tag, profile, attribute.column, column)

    def drop_unused(self, used: set[str]) -> list[str]:
        """Remove the copies no component reads; the tags kept."""
        kept: list[str] = []
        for new_tag, tag in list(self.copies.items()):
            if new_tag in used:
                kept.append(new_tag)
                continue
            copy = self.by_tag.pop(new_tag)
            self.collections.remove(copy)
            self.frames.pop(new_tag, None)
            self.hub.links[:] = [lk for lk in self.hub.links if lk["target_dc_tag"] != new_tag]
            Path(copy.config["scan"]["scan_parameters"]["filename"]).unlink(missing_ok=True)
            del self.copies[new_tag]
            self.made[tag] = None
        directory = self.out / CARRIER_DIR
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
        return kept


def _repoint_to_copies(
    documents: list[dict[str, Any]], copies: Mapping[str, str], used: set[str]
) -> None:
    """Every component of a copied collection reads the copy, in place.

    A chart moved to the copy (to be coloured by the sample attribute) no longer
    answered the filters, cards and tables left on the collection it copies: a filter
    on the original narrowed nothing the chart drew. The copy holds every column of the
    original plus the attribute, so the whole collection moves with its chart.
    """
    moved = {original: copy for copy, original in copies.items() if copy in used}
    if not moved:
        return
    for document in documents:
        for component in document.get("components", []):
            tag = component.get("data_collection_tag")
            if tag in moved:
                component["data_collection_tag"] = moved[tag]


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


def _home_description(members: Sequence[tuple[dict[str, Any], Collection]]) -> str:
    """Where a tool section's files are, and how many samples they cover."""
    globs = [proposal["_group"].glob for proposal, _ in members]
    parts = [PurePosixPath(g).parts[:-1] for g in globs]
    common: list[str] = []
    for level in zip(*parts):
        if len(set(level)) > 1 or "*" in level[0]:
            break
        common.append(level[0])
    where = "/".join(common) + "/" if common else "the results directory"
    samples = max(
        (len(p["_group"].values) for p, _ in members if p["_group"].wildcard == "sample"), default=0
    )
    files = sum(p.get("n_files", 1) for p, _ in members)
    count = f"{samples} samples" if samples else f"{files} file{'s' if files != 1 else ''}"
    return short_text(f"{count}, in {where}")


def _where(proposal: dict[str, Any]) -> str:
    """Where an included collection's rows come from, for its section header."""
    n = proposal.get("n_files", 1)
    return proposal["path"] if n == 1 else f"{proposal['path']}: {n} files"


def _section(name: str, stage: str, **extra: Any) -> dict[str, Any]:
    icon, color = STAGE_STYLE.get(stage, STAGE_STYLE["other"])
    return {"name": name, "icon": icon, "color": color, **extra}


def _chart_count(tab: Mapping[str, Any], section: Mapping[str, Any]) -> int:
    """How many figures and advanced viz a tab places in ``section``."""
    return sum(
        1
        for c in tab.get("components", [])
        if c.get("section") == section.get("name")
        and c.get("component_type") in ("figure", "advanced_viz")
    )


#: A record card needs a row worth reading as a page: an id and enough fields.
EXPLORER_MIN_COLUMNS = 6
EXPLORER_MAX_FIELDS = 40
_ENTITY_WORDS = ENTITY_WORDS


def _entity_column(frame: Any) -> str | None:
    """The column naming each row once (a text column unique per row), entity words first."""
    import polars as pl

    if frame is None or frame.height < 2:
        return None
    best: tuple[tuple[int, int], str] | None = None
    for i, (name, dtype) in enumerate(frame.schema.items()):
        if dtype not in (pl.String, pl.Categorical):
            continue
        column = frame[name]
        if column.null_count() or column.n_unique() != frame.height:
            continue
        if _FILE_VALUE.search(str(column[0])):
            continue  # a path names a file, not the record
        words = set(re.split(r"[^a-z0-9]+", name.lower()))
        rank = (0 if words & _ENTITY_WORDS else 1, i)
        if best is None or rank < best[0]:
            best = (rank, name)
    return best[1] if best else None


def _record_sections(frame: Any, id_col: str) -> dict[str, list[str]]:
    """The record's fields: its text first, then measures grouped by the word they
    share (three columns or more), then the yes/no flags."""
    import polars as pl

    text, numbers, flags = [], [], []
    for name, dtype in frame.schema.items():
        if name.startswith("_"):
            continue  # a recipe's own plumbing (`_col_annotations_json`), not a field
        if dtype == pl.Boolean:
            flags.append(name)
        elif dtype.is_numeric():
            numbers.append(name)
        else:
            text.append(name)
    first = Counter(n.split("_")[0].lower() for n in numbers)
    sections: dict[str, list[str]] = {"Record": [id_col, *[t for t in text if t != id_col]]}
    for name in numbers:
        word = name.split("_")[0].lower()
        key = pretty(word) if first[word] >= 3 else "Measures"
        sections.setdefault(key, []).append(name)
    if flags:
        sections["Flags"] = flags
    budget, out = EXPLORER_MAX_FIELDS, {}
    for key, names in sections.items():
        if budget <= 0:
            break
        out[key] = names[:budget]
        budget -= len(out[key])
    return out


def _explorer(
    tab: dict[str, Any],
    by_tag: Mapping[str, Collection],
    frame_of: Callable[[Collection], Any],
    tagger: Any,
    models: dict[str, Any],
    hue: str,
) -> dict[str, Any] | None:
    """One master/detail section per tab, as the reference templates hold: the
    table of the tab's widest collection that names each row once, and beside it
    a record card of the row the reader picks. Folded, like the tables."""
    best: tuple[int, dict[str, Any], str, Any] | None = None
    for table in [c for c in tab.get("components") or [] if c.get("component_type") == "table"]:
        collection = by_tag.get(str(table.get("data_collection_tag")))
        if collection is None or collection.kind in ("general_stats", "multiqc"):
            continue
        frame = frame_of(collection)
        if frame is None or frame.width < EXPLORER_MIN_COLUMNS:
            continue
        id_col = _entity_column(frame)
        if id_col is not None and (best is None or frame.width > best[0]):
            best = (frame.width, table, id_col, frame)
    if best is None:
        return None
    _, table, id_col, frame = best
    label = _output_label_of(table)
    owner = by_tag.get(str(table.get("data_collection_tag")))
    tool = owner.tool.name if owner is not None and owner.tool is not None else "the run's files"
    name = f"{label} detail"
    card = _component(
        tagger,
        f"{table['tag']}-record",
        "advanced_viz",
        workflow_tag=table.get("workflow_tag"),
        data_collection_tag=table.get("data_collection_tag"),
        section=name,
        title=f"{label}: the picked row",
        viz_kind="record_card",
        config={
            "viz_kind": "record_card",
            "id_col": id_col,
            "linked_component": table["tag"],
            "selection_source": "table_selection",
            "sections": _record_sections(frame, id_col),
        },
        description=(
            f"One row of {label.lower()}, read field by field.\n\n"
            f"How to read: pick a row in the table beside it; the card shows that row, "
            f"its fields grouped. Rows are named by {id_col}.\n\n"
            f"Source: {tool}."
        ),
    )
    if _validate(card, models) is not None:
        return None
    table |= {
        "section": name,
        "row_selection_enabled": True,
        "row_selection_column": id_col,
        "layout": {"x": 0, "y": 0, "w": 5, "h": 6},
    }
    card["layout"] = {"x": 5, "y": 0, "w": 3, "h": 6}
    tab["components"].append(card)
    return {
        "name": name,
        "icon": "mdi:card-account-details-outline",
        "color": hue,
        "description": "Pick a row to read its record",
        "collapsed": True,
    }


def _output_label_of(table: Mapping[str, Any]) -> str:
    title = str(table.get("title") or table.get("data_collection_tag") or "Records")
    return title.split(":")[0].strip() or "Records"


def _chart_kind(component: Mapping[str, Any]) -> str:
    return str(component.get("viz_kind") or component.get("visu_type") or "")


def _vary_linked(
    tab: dict[str, Any], section: Mapping[str, Any], opened: Sequence[Mapping[str, Any]]
) -> None:
    """A linked view of bars only reads one way: bring the tab's relationship
    scatter into it, so each sample is also placed against the others."""
    comps = tab.get("components", [])
    charts = [
        c
        for c in comps
        if c.get("section") == section.get("name")
        and c.get("component_type") in ("figure", "advanced_viz")
    ]
    if len({_chart_kind(c) for c in charts}) > 1:
        return
    relation = FORM_SECTIONS["relation"]
    if not any(s.get("name") == relation for s in opened):
        return
    scatter = next(
        (
            c
            for c in comps
            if c.get("section") == relation
            and _chart_kind(c) in ("scatter", "scatter_xy")
            and _chart_kind(c) != _chart_kind(charts[0])
        ),
        None,
    )
    if scatter is not None:
        scatter["section"] = section["name"]


def _stage_rank(stage: str) -> int:
    return STAGE_ORDER.index(stage) if stage in STAGE_ORDER else len(STAGE_ORDER)


def _multiqc_tab(
    collection: Collection, workflow: str, tagger: _Tagger, models: dict[str, Any], title: str
) -> dict[str, Any] | None:
    from depictio.catalog.payload import multiqc_module

    multiqc = next((e for e in load_catalog_entries() if e.id == "multiqc"), None)
    section_stage: dict[str, str] = {}
    if multiqc is not None:
        for output in multiqc.outputs:
            for render in output.renders_as:
                if render.component == "multiqc" and render.section:
                    section_stage[render.section] = multiqc.stage_of(output)
    from depictio.models.dashboard_rules import multiqc_curation as mqc

    refs = {}
    for plot in collection.plots:
        ref = mqc.Plot(plot.module, plot.plot, section_stage.get(multiqc_module(plot.module), "qc"))
        refs[ref] = plot
    placed = mqc.curate(
        list(refs),
        stage_rank=_stage_rank,
        stage_label=lambda s: STAGE_LABELS.get(s, "Other results"),
    )
    sections: dict[str, dict[str, Any]] = {}
    components: list[dict[str, Any]] = []
    for item in placed:
        plot = refs[item.plot]
        component = _component(
            tagger,
            f"mqc-{plot.module}",
            "multiqc",
            workflow_tag=workflow,
            data_collection_tag=collection.tag,
            section=item.section,
            title=f"{plot.module_name}: {plot.plot}",
            selected_module=plot.module,
            selected_plot=plot.plot,
        )
        if _validate(component, models) is None:
            components.append(component)
            if item.section not in sections:
                extra = {"collapsed": True} if item.section == mqc.MORE else {}
                sections[item.section] = _section(item.section, item.stage, **extra)
    if not components:
        return None
    return {
        "title": title,
        "tab_icon": "/assets/images/logos/multiqc_icon_color.svg",
        "tab_icon_color": "orange",
        "grid_sections": list(sections.values()),
        "components": components,
    }


def _sample_filter(collections: Sequence[Collection], workflow: str, tagger: _Tagger, section: str):
    """A MultiSelect on the first collection with a text sample column, if any."""
    for collection in collections:
        sample = _sample_column(collection.columns)
        if sample and column_type(collection.columns[sample]) in ("object", "category"):
            return _component(
                tagger,
                f"{collection.tag}-sample-filter",
                "interactive",
                workflow_tag=workflow,
                data_collection_tag=collection.tag,
                section=section,
                title="Sample",
                interactive_component_type="MultiSelect",
                column_name=sample,
                column_type=column_type(collection.columns[sample]),
            )
    return None


def _collection_info(collection: Collection, frames: dict[str, Any]) -> CollectionInfo:
    """What a filler needs to know of a collection; the row count when its table was read."""
    frame = frames.get(collection.tag)
    return CollectionInfo(
        tag=collection.tag,
        columns=dict(collection.columns),
        description=collection.description,
        n_rows=frame.height if frame is not None else None,
        tool=collection.tool.name if collection.tool else "",
    )


def _row_count(
    collection: Collection,
    frame_of,
    by_tag: dict[str, Collection],
    _seen: frozenset[str] = frozenset(),
) -> int | None:
    """Rows a collection will hold: its table's, else its inputs' (a recipe reduces them)."""
    frame = frame_of(collection)
    if frame is not None:
        return frame.height
    if not collection.needs or collection.tag in _seen:
        return None
    counts = [
        _row_count(by_tag[n], frame_of, by_tag, _seen | {collection.tag})
        for n in collection.needs
        if n in by_tag
    ]
    return max(counts) if counts and all(c is not None for c in counts) else None


#: Range sliders a tab gets on the measures its key figures show.
MAX_TAB_SLIDERS = 3
#: A tab with this many filters also gets a filter bar on the dashboard.
FILTER_BAR_FROM = 5
#: Filters the bar takes from the panel: the ones with the fewest values.
FILTER_BAR_SIZE = 2


#: A tab gets one search filter on a shared entity (a gene, a fusion, a target).
MAX_ENTITY_FILTERS = 1
_ENTITY_KEY_WORDS = frozenset(
    "gene transcript isoform fusion protein target entity dataset guide sgrna contig "
    "scaffold peptide allele orf cluster family accession label caller".split()
)


@dataclass
class EntityKey:
    """A text column several collections share, naming the same things in each."""

    column: str
    holders: dict[str, int]  # collection tag -> distinct values


def entity_keys(collections: Sequence[Collection], frame_of) -> list[EntityKey]:
    """Columns that name one kind of thing across collections, like the reference
    templates' links on ``gene_id``, ``fusion`` or ``target``: an entity word in the
    name, text values (not paths), and values the collections actually share. A
    filter on one then narrows the others. Samples are the hub's."""
    import polars as pl

    found: dict[str, dict[str, set[str]]] = {}
    for collection in collections:
        if collection.kind not in ("raw", "recipe"):
            continue
        frame = None
        for column, dtype in collection.columns.items():
            words = set(re.split(r"[^a-z0-9]+", column.lower()))
            if (
                column.lower() in HUB_SAMPLE_COLUMNS
                or column_type(dtype) not in ("object", "category")
                or not words & _ENTITY_KEY_WORDS
            ):
                continue
            frame = frame if frame is not None else frame_of(collection)
            if frame is None or column not in frame.columns:
                continue
            values = set(frame[column].drop_nulls().cast(pl.String).unique().head(5000).to_list())
            if len(values) < 2 or any(_FILE_VALUE.search(v) for v in list(values)[:20]):
                continue
            found.setdefault(column, {})[collection.tag] = values
    keys = []
    for column, holders in found.items():
        if len(holders) < 2:
            continue
        master = max(holders, key=lambda t: len(holders[t]))
        shared = {
            tag: len(vals)
            for tag, vals in holders.items()
            if tag == master or vals & holders[master]
        }
        if len(shared) >= 2:
            keys.append(EntityKey(column, shared))
    keys.sort(key=lambda k: (-len(k.holders), k.column))
    return keys


def _unique_links(links: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str]] = set()
    out = []
    for link in links:
        key = (link["source_dc_tag"], link["source_column"], link["target_dc_tag"])
        if key not in seen:
            seen.add(key)
            out.append(link)
    return out


def _entity_filters(
    members: Sequence[Collection],
    keys: Sequence[EntityKey],
    existing: Sequence[Mapping[str, Any]],
    workflow: str,
    tagger: _Tagger,
    section: str,
    models: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A tab's search filter on a shared entity, and the links that carry it (or a
    filter the tab already has on such a column) to the other collections naming it."""
    tags = {c.tag: c for c in members}
    filters: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []

    def carry(source: str, key: EntityKey) -> None:
        links.extend(
            {
                "source_dc_tag": source,
                "source_column": key.column,
                "target_dc_tag": target,
                "target_type": "table",
                "link_config": {"resolver": "direct", "target_field": key.column},
                "description": f"The {pretty(key.column)} filter narrows {target}",
                "enabled": True,
            }
            for target in key.holders
            if target != source
        )

    on = {str(f.get("column_name")): str(f.get("data_collection_tag")) for f in existing}
    for key in keys:
        if key.column in on:
            if on[key.column] in key.holders:
                carry(on[key.column], key)
            continue
        here = [t for t in key.holders if t in tags]
        if not here or len(filters) >= MAX_ENTITY_FILTERS:
            continue
        source = max(here, key=lambda t: key.holders[t])
        component = _component(
            tagger,
            f"{source}-{slug(key.column)}-filter",
            "interactive",
            workflow_tag=workflow,
            data_collection_tag=source,
            section=section,
            title=pretty(key.column),
            interactive_component_type="MultiSelect",
            column_name=key.column,
            column_type=column_type(tags[source].columns[key.column]),
        )
        if _validate(component, models) is not None:
            continue
        filters.append(component)
        on[key.column] = source
        carry(source, key)
    return filters, links


def _tab_filters(
    found: list[dict[str, Any]],
    collections: Sequence[Collection],
    cards: Sequence[Mapping[str, Any]],
    workflow: str,
    tagger: _Tagger,
    section: str,
    frame_of,
    models: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Every filter a tab's data supports (RULES 6), and how many values each one offers.

    Beside the catalog's own: a MultiSelect on every text column with a few values,
    one filter per column name (a name narrows every collection that has it), and
    a range slider on each measure the tab's key figures show. The samples are the
    fallback when nothing else is there.
    """
    out = list(found)
    seen = {str(c.get("column_name")) for c in out}
    n_values: dict[str, int] = {}
    frames = {c.tag: frame_of(c) for c in collections}
    for collection in collections:
        frame = frames[collection.tag]
        if frame is None:
            continue
        sample = _sample_column(collection.columns)
        for column, dtype in collection.columns.items():
            if (
                column in seen
                or column == sample
                or column not in frame.columns
                or column_type(dtype) not in ("object", "category")
                or _is_identifier(column)
            ):
                continue
            n_unique = frame[column].n_unique()
            if not 2 <= n_unique <= MAX_GROUP_FILTER_VALUES or _names_items(column, frame):
                continue
            component = _component(
                tagger,
                f"{collection.tag}-{slug(column)}-filter",
                "interactive",
                workflow_tag=workflow,
                data_collection_tag=collection.tag,
                section=section,
                title=pretty(column),
                interactive_component_type="MultiSelect",
                column_name=column,
                column_type=column_type(dtype),
            )
            if _validate(component, models) is None:
                out.append(component)
                seen.add(column)
                n_values[component["tag"]] = n_unique
    by_tag = {c.tag: c for c in collections}
    sliders = 0
    for card in cards:
        column, dc = card.get("column_name"), card.get("data_collection_tag")
        collection = by_tag.get(str(dc))
        if (
            sliders >= MAX_TAB_SLIDERS
            or not isinstance(column, str)
            or column in seen
            or collection is None
            or card.get("filter_expr")  # a card on a slice: a slider would read all rows
        ):
            continue
        frame = frames.get(collection.tag)
        kind = column_type(collection.columns.get(column))
        if frame is None or column not in frame.columns or kind not in ("int64", "float64"):
            continue
        if frame[column].drop_nulls().n_unique() < 3:
            continue
        component = _component(
            tagger,
            f"{collection.tag}-{slug(column)}-range",
            "interactive",
            workflow_tag=workflow,
            data_collection_tag=collection.tag,
            section=section,
            title=pretty(column),
            interactive_component_type="RangeSlider",
            column_name=column,
            column_type=kind,
        )
        if _validate(component, models) is None:
            out.append(component)
            seen.add(column)
            sliders += 1
    if not out:
        found_sample = _sample_filter(collections, workflow, tagger, section)
        if found_sample and _validate(found_sample, models) is None:
            out.append(found_sample)
    return out, n_values


_ITEM_NAME = re.compile(r"^(gene|transcript|protein|feature|peptide)[_ ]?(name|symbol)?$", re.I)
_FILE_VALUE = re.compile(r"/|\.(fastq|fq|bam|cram|sam|vcf|bed|gz|txt|tsv|csv)$", re.I)


def _names_items(column: str, frame) -> bool:
    """A column of file paths or of gene names: few values on a small run, no group.

    ``fastq_1`` holds one path per sample and ``gene_name`` one name per gene; on a
    test run both have a handful of values and pass for a grouping column.
    """
    if _ITEM_NAME.match(column):
        return True
    values = frame[column].drop_nulls().cast(str).head(20).to_list()
    return any(_FILE_VALUE.search(v) for v in values)


def _group_filters(filters: list[dict[str, Any]], tool_of: Mapping[str, str]) -> None:
    """Gather a tool's filters in one card of the panel (``group:``), in place.

    A tool with a single filter needs no card; a group holds at most
    ``MAX_INTERACTIVE_GROUP_SIZE`` members, the rest stay loose.
    """
    from depictio.models.components.constants import MAX_INTERACTIVE_GROUP_SIZE

    by_tool: dict[str, list[dict[str, Any]]] = {}
    for component in filters:
        tool = tool_of.get(str(component.get("data_collection_tag")))
        if tool:
            by_tool.setdefault(tool, []).append(component)
    for tool, members in by_tool.items():
        if len(members) < 2:
            continue
        for component in members[:MAX_INTERACTIVE_GROUP_SIZE]:
            component["group"] = tool


def _filter_bar(
    filters: list[dict[str, Any]], n_values: Mapping[str, int], name: str, stage: str
) -> dict[str, Any] | None:
    """A filter bar on the dashboard for a tab with many filters, else None.

    The bar takes the few-valued choices (a condition, a contig class) out of
    the panel, where a reader sees them at once; they leave their group, as a
    group sits in one section.
    """
    if len(filters) < FILTER_BAR_FROM:
        return None
    picks = sorted(
        (c for c in filters if c.get("tag") in n_values),
        key=lambda c: n_values[str(c["tag"])],
    )[:FILTER_BAR_SIZE]
    if not picks:
        return None
    for component in picks:
        component["section"] = name
        component.pop("group", None)
    return _section(name, stage, icon="mdi:filter-variant", display="strip")


@dataclass
class ComposedTemplate:
    """A composed template written to disk, and what went into it."""

    template_dir: Path
    project_name: str
    composition: Composition
    tabs: list[str]
    headline: list[str]
    general_stats: bool
    slots: SlotSet = field(default_factory=SlotSet)
    decisions: DecisionLog = field(default_factory=DecisionLog)
    trace: RunTrace = field(default_factory=RunTrace)


#: A stage tab is split by subject only when it has this many figures, and keeps
#: at least SUBJECT_KEEP of them; a subject tab needs SUBJECT_MIN figures.
SUBJECT_SPLIT_MIN = 6
SUBJECT_KEEP = 3
SUBJECT_MIN = 2


#: The parts of a stage tab's grid sections, in the order they are laid out.
_SECTION_PARTS = ("bar", "open", "tools", "folded", "explorer", "tables")


def _arrange(parts: Mapping[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """A tab's grid sections: its filter bar, the open sections by form, the tools'
    sections, the folded one, the record explorer, the tables."""
    return [section for part in _SECTION_PARTS for section in parts.get(part, [])]


@dataclass
class TabMerge:
    """A tab folded into its neighbour, and why (for the decisions)."""

    tab: str
    into: str
    group: str
    charts: int


#: Components that are views of their own (a genome browser, a map, an image, a MultiQC
#: plot): a tab holding one is not thin, however few figures it draws beside it.
_OWN_VIEW_TYPES = frozenset({"jbrowse", "map", "image", "multiqc"})


def _figure_count(tab: Mapping[str, Any]) -> int:
    """How many figures and advanced viz a tab draws; a record card reads one row, it charts nothing."""
    return sum(
        1
        for c in tab.get("components") or []
        if c.get("component_type") in ("figure", "advanced_viz")
        and c.get("viz_kind") != "record_card"
    )


def _is_thin(tab: Mapping[str, Any], info: TabInfo) -> bool:
    """A stage tab with fewer than ``MIN_TAB_FIGURES`` figures and no view of its own."""
    if info.kind != "stage":
        return False
    if any(c.get("component_type") in _OWN_VIEW_TYPES for c in tab.get("components") or []):
        return False
    return _figure_count(tab) < MIN_TAB_FIGURES


def _drop_loose_record_cards(tab: dict[str, Any]) -> set[str]:
    """Drop a record card that follows no table when the explorer's card reads the same rows.

    The catalog draws a record card of a collection on its own; the explorer then adds
    one linked to the table, so the tab showed the same record twice. Returns the
    sections the drop left empty.
    """
    linked = {
        c.get("data_collection_tag")
        for c in tab["components"]
        if c.get("viz_kind") == "record_card" and (c.get("config") or {}).get("linked_component")
    }
    loose = [
        c
        for c in tab["components"]
        if c.get("viz_kind") == "record_card"
        and not (c.get("config") or {}).get("linked_component")
        and c.get("data_collection_tag") in linked
    ]
    if not loose:
        return set()
    before = {c.get("section") for c in tab["components"]}
    tab["components"] = [c for c in tab["components"] if c not in loose]
    after = {c.get("section") for c in tab["components"]}
    return {str(name) for name in before - after if name}


def _undo_explorer(tab: dict[str, Any], parts: dict[str, list[dict[str, Any]]]) -> None:
    """Take a tab's record explorer apart: its table returns to the tables, its card goes."""
    names = {section["name"] for section in parts.get("explorer", [])}
    kept = []
    for c in tab.get("components") or []:
        if c.get("section") in names and c.get("viz_kind") == "record_card":
            continue
        if c.get("section") in names and c.get("component_type") == "table":
            c["section"] = "Tables"
            for key in ("row_selection_enabled", "row_selection_column", "layout"):
                c.pop(key, None)
        kept.append(c)
    tab["components"] = kept
    parts["explorer"] = []


def _absorb(
    tab: dict[str, Any],
    info: TabInfo,
    parts: dict[str, list[dict[str, Any]]],
    design: TabDesign | None,
    other: dict[str, Any],
    other_info: TabInfo,
    other_parts: dict[str, list[dict[str, Any]]],
    other_design: TabDesign | None,
) -> None:
    """Fold the tab ``other`` into ``tab``: components, sections, tools, collections, design."""
    # One record explorer (a table and the card of its picked row) per tab: when both have
    # one, the absorbed tab's table goes back among the tables and its card is dropped.
    if parts.get("explorer") and other_parts.get("explorer"):
        _undo_explorer(other, other_parts)
    filtered = {
        (c.get("interactive_component_type"), c.get("column_name"))
        for c in tab.get("components") or []
        if c.get("component_type") == "interactive"
    }
    # A filter group (a tool's filters, shown together) must sit in one section: the
    # absorbed tab's members of a group the tab already has move to that section.
    group_section = {
        c["group"]: c.get("section")
        for c in tab.get("components") or []
        if c.get("component_type") == "interactive" and c.get("group")
    }
    from depictio.models.components.constants import MAX_INTERACTIVE_GROUP_SIZE

    group_size = Counter(
        c["group"]
        for c in tab.get("components") or []
        if c.get("component_type") == "interactive" and c.get("group")
    )
    for c in other.get("components") or []:
        interactive = c.get("component_type") == "interactive"
        if interactive and (c.get("interactive_component_type"), c.get("column_name")) in filtered:
            continue  # the same column narrows every collection of the tab already
        if interactive and c.get("group"):
            if group_size[c["group"]] >= MAX_INTERACTIVE_GROUP_SIZE:
                c.pop("group")  # the group is full: the filter stays loose, like in _group_filters
            else:
                group_size[c["group"]] += 1
                if c["group"] in group_section:
                    c["section"] = group_section[c["group"]]
        tab.setdefault("components", []).append(c)
    for part in _SECTION_PARTS:
        names = {s["name"] for p in parts.values() for s in p}
        parts.setdefault(part, []).extend(
            s for s in other_parts.get(part, []) if s["name"] not in names
        )
    for key in ("set_aside", "before_revision"):
        if other.get(key):
            tab[key] = [*tab.get(key, []), *other[key]]
    used = {c.get("section") for c in tab.get("components") or []}
    tab_filters = {s["name"]: s for s in tab.get("filter_sections") or []}
    for s in other.get("filter_sections") or []:
        tab_filters.setdefault(s["name"], s)
    filter_sections = [s for name, s in tab_filters.items() if name in used]
    if filter_sections:
        tab["filter_sections"] = filter_sections
    else:
        tab.pop("filter_sections", None)
    tab["grid_sections"] = _arrange(parts)
    info.tools += [t for t in other_info.tools if t.name not in {x.name for x in info.tools}]
    info.collections += other_info.collections
    if design is not None and other_design is not None:
        for choice in other_design.choices:
            if choice.status == "lead":
                choice.status = "kept"  # one lead per tab
        design.choices += other_design.choices
        design.set_aside += other_design.set_aside


def _merge_thin_tabs(
    tabs: list[dict[str, Any]],
    infos: dict[str, TabInfo],
    designs: dict[str, TabDesign],
    layout_of: dict[str, dict[str, list[dict[str, Any]]]],
    headline_tags: dict[str, set[str]],
) -> list[TabMerge]:
    """Merge each planned tab that draws fewer than two charts into its neighbour, in place.

    Only tabs of a tab plan merge: the plan named them by question, and a question
    answered by one chart belongs with its neighbour's. The stage layout (no plan) keeps
    a thin stage tab, since merging two unrelated stages would leave a title that no
    longer says what the tab holds.

    The neighbour is the previous tab of the same group (``assign_groups`` decides the
    groups, with or without a tab plan), else the next one. A tab with no stage
    neighbour in its group stays: the only analysis tab of a run, the stage tab beside the
    MultiQC report. The MultiQC tab and a tab holding a view of its own (a genome
    browser, a map) are never merged. Repeats until every tab stands, since a merged
    tab may still be thin.
    """
    merges: list[TabMerge] = []
    while True:
        ordered = assign_groups(list(infos.values()))
        by_title = {t["title"]: t for t in tabs}
        pick: tuple[TabInfo, TabInfo] | None = None
        for i, info in enumerate(ordered):
            if not info.planned_group or not _is_thin(by_title[info.title], info):
                continue
            same = [
                o
                for o in ordered
                if o.kind == "stage" and o.planned_group and o.group == info.group
            ]
            before = [o for o in same if ordered.index(o) < i]
            after = [o for o in same if ordered.index(o) > i]
            target = before[-1] if before else (after[0] if after else None)
            if target is not None:
                pick = (info, target)
                break
        if pick is None:
            return merges
        thin, into = pick
        thin_tab, tab = by_title[thin.title], by_title[into.title]
        merges.append(TabMerge(thin.title, into.title, into.group, _figure_count(thin_tab)))
        _absorb(
            tab,
            into,
            layout_of[into.title],
            designs.get(into.title),
            thin_tab,
            thin,
            layout_of.pop(thin.title),
            designs.pop(thin.title, None),
        )
        headline_tags.setdefault(into.title, set()).update(headline_tags.pop(thin.title, set()))
        tabs.remove(thin_tab)
        del infos[thin.title]


def _figure_tiles(tiles: Iterable[Tile]) -> list[dict[str, Any]]:
    return [
        t.component
        for t in tiles
        if t.component.get("component_type") in ("figure", "advanced_viz")
        and t.component.get("viz_kind") != "record_card"
    ]


def _subject_split(
    members: list[Collection], tiles: Mapping[str, list[Tile]]
) -> list[tuple[str | None, list[Collection]]]:
    """A crowded stage tab split by subject, like the reference templates: the
    collections most of whose figures compare samples, tools or genome positions
    get a tab of that subject (Sample space, Agreement, Genome) when there are
    enough of them, and the stage keeps the rest. ``None`` is the stage's own tab."""
    figures = {c.tag: _figure_tiles(tiles.get(c.tag, [])) for c in members}
    total = sum(len(f) for f in figures.values())
    if total < SUBJECT_SPLIT_MIN:
        return [(None, members)]
    by_form: dict[str, list[Collection]] = {}
    for collection in members:
        forms = Counter(form_of(c) for c in figures[collection.tag])
        if not forms:
            continue
        form, n = forms.most_common(1)[0]
        if form in SUBJECT_TABS and 2 * n >= sum(forms.values()):
            by_form.setdefault(form, []).append(collection)
    count = {form: sum(len(figures[c.tag]) for c in group) for form, group in by_form.items()}
    rest, taken = total, []
    for form in sorted(by_form, key=lambda f: -count[f]):
        if count[form] >= SUBJECT_MIN and rest - count[form] >= SUBJECT_KEEP:
            taken.append(form)
            rest -= count[form]
    moved = {c.tag for form in taken for c in by_form[form]}
    return [
        (None, [c for c in members if c.tag not in moved]),
        *((form, by_form[form]) for form in taken),
    ]


@dataclass
class _StageDraft:
    """A stage tab laid out up to its figures: the design waits for the designer's answer."""

    stage: str
    title: str
    tab: dict[str, Any]
    members: list[Collection]
    tools: list[str]
    tool_infos: list[ToolInfo]
    sections: list[dict[str, Any]]
    filters: list[dict[str, Any]]
    filter_section: str
    extra_filters: list[dict[str, Any]]
    question: str = ""
    icon: str = ""
    subject: str | None = None


_GROUP_WORDS = GROUP_WORDS


def _profile(
    collection: Collection,
    frame_of,
    sample_column: str = "sample",
    detail: bool = False,
    prefer: str | None = None,
):
    """A collection's rows and columns, for the figure design (RULES 21).

    ``detail``: also the range of each numeric column and a few values of each text one,
    which a figure designer (an agent) reads to place a cut-off or choose an axis.
    ``prefer``: the run's sample attribute; a collection holding it takes it as its group
    column, whatever its name.
    """
    from depictio.models.dashboard_rules.figure_design import CollectionProfile, ColumnProfile

    frame = frame_of(collection)
    if frame is None:
        return CollectionProfile(collection.tag, columns={})
    columns = {}
    for name, dtype in frame.schema.items():
        series = frame.get_column(name)
        if detail:
            columns[name] = compose_design.column_profile(series)
            continue
        try:
            n_unique = series.n_unique()
        except Exception:  # unhashable (lists, structs)
            n_unique = None
        columns[name] = ColumnProfile(str(dtype), n_unique, series.null_count())

    def groups_samples(name: str) -> bool:
        col = columns[name]
        return (
            col.n_unique is not None
            and 2 <= col.n_unique <= 12
            and col.dtype in ("String", "Categorical", "Utf8")
        )

    group = (
        prefer
        if prefer in columns and groups_samples(prefer)
        else next(
            (
                name
                for name in columns
                if any(w in name.lower() for w in _GROUP_WORDS) and groups_samples(name)
            ),
            None,
        )
    )
    return CollectionProfile(
        collection.tag,
        n_rows=frame.height,
        columns=columns,
        group_column=group,
        sample_column=sample_column if sample_column in columns else None,
    )


def write_template(
    composition: Composition,
    out_dir: str | Path,
    project_name: str | None = None,
    pipeline_name: str | None = None,
    pipeline_version: str | None = None,
    engine: str | None = None,
    designer: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    planner: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
) -> ComposedTemplate:
    """Write ``template.yaml`` and ``dashboards/composed.yaml`` for a composition.

    ``planner``: an optional agent asked, once for the run, to plan the tabs by the
    question each answers (``POST /ai/plan-tabs``); a plan the server validated
    replaces the stage layout (:mod:`compose_tabs`), else the stage layout stands.

    ``designer``: an optional agent asked, once for the run, to propose richer figures
    for each stage tab (``POST /ai/design-figures``'s request in, its answer out). Its
    proposals are checked on the run's rows and join the catalog's candidates in
    ``design_tab``; without it, or when it fails, the catalog's figures stand.
    """
    from depictio.models.models.templates import UnrecognisedFile

    out = Path(out_dir).resolve()
    (out / "dashboards").mkdir(parents=True, exist_ok=True)
    root = composition.data_root
    workflow = slug(pipeline_name.rsplit("/", 1)[-1]) if pipeline_name else "results"
    # No "/" in a project name: the API looks projects up by name in the URL path.
    name = project_name or (f"{root.name} ({root.parent.name})" if root.parent.name else root.name)
    models = _lite_models()
    tagger = _Tagger()
    skipped = composition.skipped

    collections = list(composition.collections)
    tiles: dict[str, list[Tile]] = {}
    for collection in collections:
        if collection.kind in ("raw", "recipe"):
            tiles[collection.tag] = _collection_tiles(collection, workflow, tagger, models, skipped)

    frames: dict[str, Any] = {}
    failures: dict[str, str] = {}  # recipe tag or alias -> why it fails on this run

    def frame_of(collection: Collection):  # -> pl.DataFrame | None
        if collection.tag not in frames:
            frames[collection.tag] = None  # a recipe that reads itself stops here
            frames[collection.tag] = _collection_frame(collection, root, frame_of_tag, failures)
        return frames[collection.tag]

    def frame_of_tag(tag: str):  # -> pl.DataFrame | None
        found = next((c for c in collections if c.tag == tag or tag in c.aliases), None)
        return frame_of(found) if found is not None else None

    # A recipe that fails on this run's files (a MultiQC report without the
    # tool's plot) fails at ingestion too, where an optional collection is
    # skipped. Left in, its tab was composed, its texts written and its
    # highlights placed, then the import dropped it and left holes behind.
    for collection in [c for c in collections if c.kind == "recipe"]:
        frame_of(collection)
    failed = [c for c in collections if c.kind == "recipe" and c.tag in failures]
    for collection in failed:
        skipped.append(Skipped(collection.tag, f"no rows in this run: {failures[collection.tag]}"))
        tiles.pop(collection.tag, None)
    if failed:
        collections = _without_orphan_providers([c for c in collections if c not in failed])
        composition.collections[:] = [c for c in composition.collections if c in collections]

    # General statistics across tools, written next to the template.
    stats = general_statistics(collections, tiles, root, frame_of)
    general_path = out / GENERAL_STATS_FILE
    general_path.unlink(missing_ok=True)
    stats_collection: Collection | None = None
    if stats is not None:
        stats.write_csv(general_path, separator="\t")
        stats_collection = Collection(
            tag="general_stats",
            kind="general_stats",
            description="One row per sample: the headline metrics of every recognised tool",
            config={
                "type": "Table",
                "scan": {"mode": "single", "scan_parameters": {"filename": str(general_path)}},
                "dc_specific_properties": {"format": "tsv", "polars_kwargs": {"separator": "\t"}},
            },
            stage="qc",
            columns={k: _dtype_name(v) for k, v in stats.schema.items()},
        )
        collections.append(stats_collection)
        _unique_tags(collections)
        frames[stats_collection.tag] = stats

    # One Samples filter for the whole dashboard, linked to every collection.
    (out / SAMPLES_FILE).unlink(missing_ok=True)
    hub = sample_hub(collections, root, out, frame_of)
    if hub is not None:
        collections.append(hub.collection)
    # The sample attribute that colours charts of samples: the headline table of the run is
    # one row per sample, so it simply gains the column.
    attribute_name = hub.attribute.column if hub is not None and hub.attribute else None
    if hub is not None and stats is not None and stats_collection is not None:
        carried = _attribute_column(stats, "sample", hub) if attribute_name else None
        if carried is not None and attribute_name not in stats.columns:
            stats = carried
            stats.write_csv(general_path, separator="\t")
            frames[stats_collection.tag] = stats
            stats_collection.columns = {k: _dtype_name(v) for k, v in stats.schema.items()}
    keys = entity_keys(collections, frame_of)
    entity_links: list[dict[str, Any]] = []

    multiqc = [c for c in collections if c.kind == "multiqc"]
    # The samples every tab can be filtered by: the hub's table, else the MultiQC
    # report's own sample list (it exists on every run, so its persistent section
    # counts as every tab's filter).
    sample_info: SampleInfo | None = None
    if hub is not None:
        sample_info = SampleInfo(
            collection=hub.collection.tag,
            column="sample",
            group_column=hub.group_column,
            columns=dict(hub.collection.columns),
        )
    elif multiqc:
        sample_info = SampleInfo(collection=multiqc[0].tag, column="sample", table=False)

    # Stage tabs.
    by_stage: dict[str, list[Collection]] = {}
    for collection in collections:
        if collection.kind in ("raw", "recipe") and tiles.get(collection.tag):
            by_stage.setdefault(collection.stage, []).append(collection)
    # Included files the catalog does not recognise, in the section of the tool
    # that wrote them: its stage's tab when the catalog knows the tool, else
    # Other data.
    unknown_by_path = {c.files[0]: c for c in collections if c.kind == "unknown"}
    placed: dict[str, dict[str, list[tuple[dict[str, Any], Collection]]]] = {}
    for proposal in composition.unrecognised:
        group = proposal["_group"]
        collection = unknown_by_path.get(group.files[0])
        if proposal.get("_include") and collection is not None and group.home is not None:
            homes = placed.setdefault(group.home.stage, {})
            homes.setdefault(group.home.name, []).append((proposal, collection))
    by_tag = {c.tag: c for c in collections}
    carriers = (
        AttributeCarriers(hub, out, collections, by_tag, frames, frame_of)
        if hub is not None and hub.attribute is not None
        else None
    )
    tabs: list[dict[str, Any]] = []
    designs: dict[str, TabDesign] = {}  # by tab title: how its figures were chosen
    layout_of: dict[str, dict[str, list[dict[str, Any]]]] = {}  # tab title -> its sections by part
    infos: dict[str, TabInfo] = {}  # by tab title
    headline_tags: dict[str, set[str]] = {}  # tab title -> tags of its catalog headline cards
    card_meta: dict[str, tuple[str, str]] = {}  # card tag -> (tool, output label)

    sample_names = set(hub.samples) if hub is not None else set()

    def _thin_scatter(component: dict[str, Any], collection: Collection) -> bool:
        """A scatter of fewer than 10 rows is left out (RULES 14); the table shows the rows."""
        if not is_scatter(component):
            return False
        n_rows = _row_count(collection, frame_of, by_tag)
        info = CollectionInfo(collection.tag, n_rows=n_rows)
        frame = frame_of(collection)
        if frame is not None:
            # A grouping colour (condition...) keeps a few points readable.
            info.n_unique = {
                name: frame.get_column(name).n_unique()
                for name in (group_colour(component),)
                if name and name in frame.columns
            }
        if not is_thin_scatter(component, info):
            return False
        skipped.append(
            Skipped(
                component["tag"],
                f"a scatter of {n_rows} rows draws fewer than 10 points; the table shows them",
            )
        )
        return True

    def home_sections(
        stage: str, recognised: Iterable[str] = ()
    ) -> tuple[list[dict], list[dict], list[dict]]:
        """Components, grid sections and filter sections of a stage's placed groups.

        A section shows one row of cards at most, like the reference
        dashboards' "at a glance" rows; a tool whose recognised outputs
        already have cards (``recognised``) gets none from its other files.
        """
        components: list[dict[str, Any]] = []
        sections: list[dict[str, Any]] = []
        filter_sections: list[dict[str, Any]] = []
        for name, members in placed.get(stage, {}).items():
            per_group = [
                [
                    t
                    for t in _unknown_tiles(
                        collection,
                        proposal,
                        workflow,
                        tagger,
                        models,
                        skipped,
                        shared=len(members) > 1,
                        samples=sample_names,
                    )
                    if not _thin_scatter(t, collection)
                ]
                for proposal, collection in members
            ]
            cards = [] if name in set(recognised) else _glance_row(per_group)
            built = [c for tiles in per_group for c in tiles if c["component_type"] != "card"]
            built = cards + built
            if not built:
                continue
            components += built
            sections.append(_section(name, stage, description=_home_description(members)))
            if any(c["component_type"] == "interactive" for c in built):
                filter_sections.append(_section(name, stage, icon="mdi:filter-variant"))
        return components, sections, filter_sections

    stages = set(by_stage) | (set(placed) - {"other"})
    drafts: list[_StageDraft] = []
    units: list[compose_tabs.Unit] = [
        (stage, subject, group, None)
        for stage in sorted(stages, key=_stage_rank)
        for subject, group in _subject_split(by_stage.get(stage, []), tiles)
    ]
    # With --ai, an agent may plan the tabs by question instead of by stage.
    plan = compose_tabs.PlanOutcome(units)
    if planner is not None:
        plan_error = ""
        reply: Mapping[str, Any] | None = None
        try:
            request = compose_tabs.plan_request(
                units,
                tiles,
                run={"title": name, "pipeline": pipeline_name, "version": pipeline_version},
                n_samples=len(hub.samples) if hub is not None else None,
                group_columns=[hub.group_column] if hub is not None and hub.group_column else [],
                row_count=lambda c: _row_count(c, frame_of, by_tag),
            )
            reply = planner(request.model_dump(mode="json"))
        except Exception as exc:  # noqa: BLE001, the stage layout stands
            plan_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            logger.warning(f"Tab planner: {plan_error}")
        plan = compose_tabs.plan_units(reply, units, tiles, by_tag, error=plan_error)
        units = plan.units
    homed: set[str] = set()  # stages whose files of unknown tools found a tab
    used_titles: set[str] = set()
    for stage, subject, members, planned in units:
        if planned is not None:
            title, question, icon = planned.title, planned.question, planned.icon
        elif subject is None:
            title, question, icon = (
                STAGE_LABELS[stage],
                STAGE_QUESTIONS.get(stage, STAGE_QUESTIONS["other"]),
                STAGE_STYLE[stage][0],
            )
        else:
            title, question, icon = SUBJECT_TABS[subject]
            if title in used_titles:
                title = f"{title}: {STAGE_LABELS[stage]}"
        used_titles.add(title)
        components: list[dict[str, Any]] = []
        sections: list[dict[str, Any]] = []
        tables: list[dict[str, Any]] = []
        filters: list[dict[str, Any]] = []
        filter_section = f"{title} filters"
        cards_by_section: dict[str, list[str]] = {}
        tools: list[str] = []
        tool_infos: list[ToolInfo] = []
        described: dict[str, list[str]] = {}
        tab_headline = headline_tags.setdefault(title, set())
        for collection in members:
            assert collection.tool is not None
            if collection.tool.name not in tools:
                tools.append(collection.tool.name)
                tool_infos.append(
                    ToolInfo(
                        collection.tool.name,
                        collection.tool.description,
                        collection.tool.homepage or "",
                    )
                )
            described.setdefault(collection.tool.name, []).extend(
                _output_label(o) for o in collection.outputs
            )
            for tile in tiles[collection.tag]:
                component = tile.component
                if _thin_scatter(component, collection):
                    continue
                if component["component_type"] == "table":
                    component["section"] = "Tables"
                    tables.append(component)
                elif component["component_type"] == "interactive":
                    if hub is not None and str(component.get("column_name", "")).lower() in (
                        HUB_SAMPLE_COLUMNS
                    ):
                        continue  # the dashboard's own Samples filter covers it
                    component["section"] = filter_section
                    filters.append(component)
                elif component["component_type"] == "card":
                    # Two rows of cards per tool at most, none said twice (a
                    # tool's outputs often count the same samples).
                    shown_cards = cards_by_section.setdefault(component["section"], [])
                    if component["title"] in shown_cards or len(shown_cards) >= MAX_TOOL_CARDS:
                        continue
                    shown_cards.append(component["title"])
                    components.append(component)
                    card_meta[component["tag"]] = (collection.tool.name, tile.output_label)
                    if tile.headline:
                        tab_headline.add(component["tag"])
                else:
                    components.append(component)
        filters, filter_values = _tab_filters(
            filters,
            members,
            [c for c in components if c.get("component_type") == "card"],
            workflow,
            tagger,
            filter_section,
            frame_of,
            models,
        )
        _group_filters(filters, {c.tag: c.tool.name for c in members if c.tool is not None})
        bar = _filter_bar(filters, filter_values, f"{title} quick filters", stage)
        # The things this tab's collections share with others (a gene, a fusion): a
        # search filter each, first in the panel, linked to every collection naming them.
        found, linked = _entity_filters(
            members,
            keys,
            filters,
            workflow,
            tagger,
            filter_section,
            models,
        )
        filters = found + filters
        entity_links += linked
        # A section per tool that has something to show besides its tables.
        shown = {c["section"] for c in components}
        sections = [
            _section(tool, stage, description=short_text(", ".join(dict.fromkeys(described[tool]))))
            for tool in tools
            if tool in shown
        ]
        # Files of unknown tools placed in a stage go to the stage's own tab.
        extra, extra_sections, extra_filters = (
            home_sections(stage, recognised=tools)
            if subject is None and stage not in homed
            else ([], [], [])
        )
        homed.add(stage)
        named = {section["name"] for section in sections}
        sections += [section for section in extra_sections if section["name"] not in named]
        tools += [section["name"] for section in extra_sections if section["name"] not in tools]
        if tables:
            # Folded away under the charts; open when the tables are all there is.
            sections.append(
                _section("Tables", "other", collapsed=bool(components or extra), icon="mdi:table")
            )
        tab: dict[str, Any] = {
            "title": title,
            "tab_icon": icon,
            "tab_icon_color": STAGE_STYLE[stage][1],
            "grid_sections": sections,
            "components": components + extra + tables + filters,
        }
        if bar is not None:
            tab["_filter_bar"] = bar  # placed first once the sections are designed
        drafts.append(
            _StageDraft(
                stage,
                title,
                tab,
                members,
                tools,
                tool_infos,
                sections,
                filters,
                filter_section,
                extra_filters,
                question=question,
                icon=icon,
                subject=subject,
            )
        )

    # An agent may propose richer figures than the catalog's, one call for the whole run.
    designer_step: StepRecord | None = None
    answers: dict[str, Mapping[str, Any]] = {}
    profile_of: dict[str, dict[str, Any]] = {}  # tab title -> its collections' profiles
    models_by_tag: dict[str, str] = {}  # figure tag -> the model that proposed it
    designer_trace: dict[str, Any] = {
        "server": None,
        "accepted": {},
        "dropped": [],
        "rejected": [],
        "renamed": {},
        "annotated": {},
        "unmarked": [],
        "revised": {},
    }
    briefs: list[dict[str, Any]] = []
    if designer is not None:
        for draft in drafts:
            profile_of[draft.title] = {
                c.tag: _profile(c, frame_of, detail=True, prefer=attribute_name)
                for c in draft.members
            }
            if draft.members:
                briefs.append(
                    compose_design.tab_brief(
                        tab=draft.title,
                        stage=draft.stage,
                        question=draft.question,
                        tools=draft.tools,
                        collections=[(c, profile_of[draft.title][c.tag]) for c in draft.members],
                        components=draft.tab["components"],
                        workflow=workflow,
                    )
                )
        designer_error = ""
        response: Mapping[str, Any] = {}
        if briefs:
            try:
                reply = designer(
                    compose_design.build_request(
                        {"title": name, "pipeline": pipeline_name, "version": pipeline_version},
                        briefs,
                    )
                )
                if not isinstance(reply, Mapping):
                    raise RuntimeError("no answer")
                response = reply
            except Exception as exc:  # noqa: BLE001, the catalog's figures stand
                designer_error = f"{type(exc).__name__}: {str(exc)[:300]}"
                logger.warning(f"Figure designer: {designer_error}")
        answers = {
            str(t.get("tab")): t for t in response.get("tabs") or [] if isinstance(t, Mapping)
        }
        server_step = response.get("trace_step")
        if isinstance(server_step, Mapping):
            for call in server_step.get("calls") or []:
                if isinstance(call, Mapping) and call.get("model"):
                    for tag in call.get("components") or []:
                        models_by_tag[str(tag)] = str(call["model"])
        designer_step = (
            compose_trace.figure_design_step(
                server_step=None, accepted={}, dropped=[], error=designer_error
            )
            if designer_error
            else None
        )
        designer_trace["server"] = server_step if isinstance(server_step, Mapping) else None

    profile_cache: dict[
        str, Any
    ] = {}  # collection tag -> its profile, for tiles outside a tab's members

    def profile_for(tag: str, known: Mapping[str, Any] | None = None):
        if known and tag in known:
            return known[tag]
        if tag not in profile_cache and tag in by_tag:
            profile_cache[tag] = _profile(by_tag[tag], frame_of, prefer=attribute_name)
        return profile_cache.get(tag)

    def veto(component: dict[str, Any], draws: bool = True) -> str | None:
        """Why a changed copy of a tile cannot stand: it fails its model or does not draw."""
        clean = {k: v for k, v in component.items() if not str(k).startswith("_")}
        if problem := _validate(clean, models):
            return problem
        frame = frame_of_tag(str(clean.get("data_collection_tag")))
        if (
            draws
            and frame is not None
            and clean.get("component_type") in ("figure", "advanced_viz")
        ):
            return compose_trace.data_problem(clean, frame)
        return None

    group_columns = [hub.group_column] if hub is not None and hub.group_column else []
    coloured_log: list[tuple[str, Coloured]] = []  # (tab title, a chart the colour rule split)

    for draft in drafts:
        stage, title, tab, members = draft.stage, draft.title, draft.tab, draft.members
        tools, tool_infos, sections = draft.tools, draft.tool_infos, draft.sections
        filters, filter_section, extra_filters = (
            draft.filters,
            draft.filter_section,
            draft.extra_filters,
        )
        question = draft.question
        profiles = profile_of.get(title) or {
            c.tag: _profile(c, frame_of, prefer=attribute_name) for c in members
        }
        outcome = compose_design.TabOutcome()
        if designer is not None and title in answers:
            outcome = compose_design.apply_answer(
                title,
                tab["components"],
                answers[title],
                profiles=profiles,
                frame_of_tag=frame_of_tag,
                validate=lambda component: _validate(component, models),
                new_tag=tagger,
                workflow=workflow,
            )
            designer_trace["accepted"][title] = list(outcome.accepted)
            designer_trace["renamed"].update(outcome.renamed)
            for server_tag, written in outcome.renamed.items():
                if server_tag in models_by_tag:
                    models_by_tag[written] = models_by_tag[server_tag]
            designer_trace["dropped"] += [(title, d.title, d.reason) for d in outcome.dropped]
            designer_trace["rejected"] += [(title, t, r) for t, r in outcome.rejected]
            designer_trace["annotated"][title] = list(outcome.annotated)
            designer_trace["unmarked"] += [(title, t, r) for t, r in outcome.unmarked]
            if outcome.revised:
                designer_trace["revised"][title] = list(outcome.revised)
        # Display options the rows cannot support go off, whoever chose them.
        for component in tab["components"]:
            dc = component.get("data_collection_tag")
            frame = frame_of_tag(str(dc)) if dc else None
            for fix in compose_trace.tidy_display(component, frame):
                designer_trace.setdefault("adjusted", []).append(
                    (title, str(component.get("tag")), fix)
                )
        # A chart that compares samples or entities is split by a category, never one flat
        # colour (before the design, which draws the marks over the final kwargs).
        tab_profiles = {
            str(c.get("data_collection_tag")): profile_for(
                str(c.get("data_collection_tag")), profiles
            )
            for c in tab["components"]
        }
        held_tiles = {str(c.get("tag")): c for c in tab["components"]}

        def colour_veto(trial: dict[str, Any], held_tiles=held_tiles) -> str | None:
            """The problem a colour introduces: one the tile already had is not the colour's."""
            problem = veto(trial)
            current = held_tiles.get(str(trial.get("tag")))
            if problem is not None and current is not None and veto(current) == problem:
                return None
            return problem

        coloured_log += [
            (title, found)
            for found in colour_flat_charts(
                tab["components"],
                {t: p for t, p in tab_profiles.items() if p is not None},
                group_columns,
                check=colour_veto,
                carrier_of=carriers.carrier_of if carriers is not None else None,
            )
        ]
        if carriers is not None:  # a chart that moved to a copy is designed on the copy's rows
            for component in tab["components"]:
                moved = str(component.get("data_collection_tag"))
                if moved in carriers.copies and moved not in profiles:
                    profiles[moved] = profile_for(moved) or profiles[carriers.copies[moved]]
        # The figures answer the tab's question (RULES 21): pick, annotate, describe.
        design = design_tab(
            tab["components"],
            stage=stage,
            question=question,
            profiles=profiles,
            tools=tools,
            preferred=outcome.preferred,
            subject=draft.subject,
        )
        design.choices += outcome.dropped
        # Valid figures the placement or Jev left out keep their definition, so
        # the dashboard can show them set aside and the editor can add one back.
        set_aside = [*design.set_aside, *outcome.set_aside]
        if set_aside:
            tab["set_aside"] = set_aside
        # A revised tile's earlier state, only while the tile itself is on the tab.
        # Rebuilt from the final tile, so the marks and code the placement added
        # afterwards are on both and the pair differs only by the revision; the
        # copy kept before the revision stands in when that cannot be done.
        live = {str(c.get("tag")): c for c in tab["components"]}
        before_revision = []
        for kept in outcome.before_revision:
            tag = str(kept.get("tag")).removesuffix(compose_trace.BEFORE_SUFFIX)
            if tag not in live:
                continue
            rebuilt = compose_trace.revert_revision(
                live[tag], compose_trace.first_changes(outcome.revised, tag)
            )
            if rebuilt is not None:
                rebuilt.update(tag=kept["tag"], index=kept["index"])
            before_revision.append(rebuilt if rebuilt is not None else kept)
        if before_revision:
            tab["before_revision"] = before_revision
        for component in [*tab["components"], *set_aside, *before_revision]:
            for private in (DESIGNED_KEY, CATALOG_MARKS_KEY, READING_KEY):
                component.pop(private, None)  # private marks, never written
        designs[title] = design
        held = {c.get("section") for c in tab["components"]}
        # Every section opens but Tables: what a tab holds is read, not hunted for.
        tool_sections = [s for s in sections if s["name"] in held]
        designed = design_sections(design, STAGE_STYLE[stage][1])
        opened = [s for s in designed if not s.get("collapsed")]
        folded_sections = [
            {k: v for k, v in s.items() if k != "collapsed"} for s in designed if s.get("collapsed")
        ]
        for section in opened:
            if section["name"] == FORM_SECTIONS["qc_pass"] and _chart_count(tab, section) >= 2:
                # Each sample against the cohort, read across its charts side by side.
                section["display"] = "linked"
                _vary_linked(tab, section, opened)
        bar = tab.pop("_filter_bar", None)
        explorer = _explorer(tab, by_tag, frame_of, tagger, models, STAGE_STYLE[stage][1])
        if explorer:
            emptied = _drop_loose_record_cards(tab)
            opened = [s for s in opened if s["name"] not in emptied]
            tool_sections = [s for s in tool_sections if s["name"] not in emptied]
        layout_of[title] = {
            "bar": [bar] if bar else [],
            "open": opened,
            "tools": [s for s in tool_sections if s["name"] != "Tables"],
            "folded": folded_sections,
            "explorer": [explorer] if explorer else [],
            "tables": [s for s in tool_sections if s["name"] == "Tables"],
        }
        tab["grid_sections"] = _arrange(layout_of[title])
        infos[title] = TabInfo(
            title=title,
            stage=stage,
            icon=draft.icon or STAGE_STYLE[stage][0],
            tools=tool_infos,
            collections=[_collection_info(c, frames) for c in members],
            question=question,
            planned_group=plan.groups.get(title, next(reversed(plan.groups.values()), "")),
        )
        filter_sections = extra_filters
        if filters:
            filter_sections = [
                _section(filter_section, stage, icon="mdi:filter-variant"),
                *extra_filters,
            ]
        if filter_sections:
            tab["filter_sections"] = filter_sections
        tabs.append(tab)

    if designer is not None and designer_step is None:
        designer_step = (
            compose_trace.figure_design_step(
                server_step=designer_trace["server"],
                accepted=designer_trace["accepted"],
                dropped=designer_trace["dropped"],
                rejected=designer_trace["rejected"],
                renamed=designer_trace["renamed"],
                adjusted=designer_trace.get("adjusted", []),
                annotated=designer_trace["annotated"],
                unmarked=designer_trace["unmarked"],
                revised=designer_trace["revised"],
            )
            if briefs
            else StepRecord(
                step="figure_design",
                status="skipped",
                summary="no stage tab with a collection to design figures for",
            )
        )

    labels = distinct_labels([c.files[0] for c in multiqc])
    for collection, label in zip(multiqc, labels):
        title = "MultiQC" if len(multiqc) == 1 else f"MultiQC ({label})"
        tab = _multiqc_tab(collection, workflow, tagger, models, title)
        if tab:
            tabs.append(tab)
            infos[title] = TabInfo(
                title=title,
                stage="qc",
                kind="multiqc",
                icon="mdi:chart-box-outline",
                tools=[
                    ToolInfo(
                        "MultiQC",
                        "Aggregates the reports of the tools of a run",
                        "https://multiqc.info/",
                    )
                ],
                collections=[_collection_info(collection, frames)],
            )

    # Other data: included files of tools the catalog does not know.
    components, sections, filter_sections = home_sections("other")
    if components:
        tab = {
            "title": "Other data",
            "tab_icon": "mdi:folder-outline",
            "tab_icon_color": "gray",
            "grid_sections": sections,
            "components": components,
        }
        if filter_sections:
            tab["filter_sections"] = filter_sections
        tabs.append(tab)
        infos["Other data"] = TabInfo(
            title="Other data",
            stage="other",
            kind="other",
            icon="mdi:folder-outline",
            collections=[_collection_info(c, frames) for c in collections if c.kind == "unknown"],
        )

    # A stage tab without a chart (a sample sheet and its count) opens on one
    # card over a table: it answers nothing. Its tables stay in the template.
    for tab in [t for t in tabs if infos[t["title"]].kind == "stage" and not _has_chart(t)]:
        skipped.append(Skipped(tab["title"], "a tab without a figure: only tables and counts"))
        tabs.remove(tab)
        del infos[tab["title"]]

    # A tab that draws fewer than two charts joins its neighbour of the same group.
    merges = _merge_thin_tabs(tabs, infos, designs, layout_of, headline_tags)

    # The family: Data & QC first, a unique hue per tab, then the chrome of each.
    ordered = assign_groups(list(infos.values()))
    assign_hues(ordered, {stage: color for stage, (_, color) in STAGE_STYLE.items()})
    by_title = {tab["title"]: tab for tab in tabs}
    tabs = [by_title[info.title] for info in ordered]
    slots: list[Slot] = []
    for tab, info in zip(tabs, ordered, strict=True):
        slots += apply_child_chrome(tab, info, tagger, headline_tags.get(info.title, ()))

    for tab, info in zip(tabs, ordered, strict=True):
        # A MultiQC tab's sections are stages: they keep the stages' icons.
        keep = (
            [s["name"] for s in tab.get("grid_sections", [])]
            if info.kind == "multiqc"
            else [f"{info.title} at a glance"]
        )
        style_document(tab, info.hue, keep_icons=keep)
    # Overview.
    general: list[dict[str, Any]] = []
    for collection in multiqc:
        if collection.general_stats:
            general.append(
                _component(
                    tagger,
                    "overview-multiqc-general-stats",
                    "multiqc",
                    workflow_tag=workflow,
                    data_collection_tag=collection.tag,
                    section="General statistics",
                    title="MultiQC general statistics",
                    selected_module="general_stats",
                    selected_plot="general_stats",
                )
            )
    if stats_collection is not None:
        general.append(
            _component(
                tagger,
                "overview-general-stats-table",
                "table",
                workflow_tag=workflow,
                data_collection_tag=stats_collection.tag,
                section="General statistics",
                title="Headline metrics per sample, across tools",
                columns=list(stats_collection.columns),
            )
        )
    general = [c for c in general if _validate(c, models) is None]

    candidates: list[HeadlineCard] = []
    for tab, info in zip(tabs, ordered, strict=True):
        if info.kind == "multiqc":
            continue
        for card in tab["components"]:
            if card["component_type"] == "card":
                tool, output = card_meta.get(card["tag"], ("", ""))
                candidates.append(
                    HeadlineCard(
                        card,
                        info.title,
                        tool,
                        output,
                        headline=card["tag"] in headline_tags.get(info.title, ()),
                    )
                )
    run = RunInfo(
        title=name,
        pipeline=pipeline_name,
        version=pipeline_version,
        engine=engine,
        source=str(root),
    )
    overview = build_overview(
        run,
        ordered,
        tabs,
        workflow=workflow,
        tagger=tagger,
        sample=sample_info,
        headlines=candidates,
        general=general,
    )
    main = overview.main
    slots += overview.slots
    key_metrics = overview.key_figures
    if pipeline_name and pipeline_name.startswith("nf-core/"):
        main |= {
            "icon": "/assets/images/workflows/nf-core.png",
            "icon_color": "green",
            "workflow_system": "nf-core",
        }

    # The Overview's per-sample tables are as tall as their samples, no taller.
    heights: dict[str, int] = {}
    for component in general:
        if component["component_type"] == "table" and stats is not None:
            heights[component["tag"]] = table_height(stats.height)
        elif component["component_type"] == "multiqc":
            found = _sample_values(
                next(c for c in multiqc if c.tag == component["data_collection_tag"]),
                root,
                frame_of,
            )
            if found and found[1]:
                heights[component["tag"]] = table_height(len(found[1]), paginated=False)
    for document in (main, *tabs):
        layout_dashboard(document, heights)

    # Analysis mode: a selection saved as a group colours the other figures. Switched on
    # wherever a column names the sample or the entity a mark stands for.
    analysis_log: list[tuple[str, list[Enabled], int]] = []
    for document in (main, *tabs):
        held = document.get("components") or []
        already = ready_count(held)
        found = make_analysis_ready(
            held,
            {
                t: p
                for c in held
                if (t := str(c.get("data_collection_tag"))) and (p := profile_for(t)) is not None
            },
            check=lambda trial: veto(trial, draws=False),
        )
        analysis_log.append((str(document.get("title")), found, already))
    if carriers is not None:
        _repoint_to_copies([main, *tabs], carriers.copies, _collections_read([main, *tabs]))
    _check_dashboard(main, tabs)

    for document in (main, *tabs):  # a tile no design placed carries no private mark either
        for component in document.get("components", []):
            for private in (DESIGNED_KEY, CATALOG_MARKS_KEY, READING_KEY):
                component.pop(private, None)

    dashboard = {"main_dashboard": main, "tabs": tabs}
    # Copies of collections that carry the sample attribute: only the ones a chart reads stay.
    copies: dict[str, str] = {}
    if carriers is not None:
        used = _collections_read([main, *tabs])
        carriers.drop_unused(used)
        copies = dict(carriers.copies)

    unrecognised = [
        UnrecognisedFile.model_validate({k: v for k, v in p.items() if not k.startswith("_")})
        for p in composition.unrecognised
        if not p.get("_include")
    ]
    template = {
        "template": {
            "template_id": f"composed/{slug(root.name)}",
            "description": f"Composed by depictio from the catalog for {root}",
            "version": "1",
            "variables": [
                {"name": "DATA_ROOT", "description": "The results directory", "required": True}
            ],
            "dashboards": [DASHBOARD_FILE],
            "unrecognised_files": [u.model_dump() for u in unrecognised],
        },
        "name": name,
        "project_type": "advanced",
        **(
            {"links": [*(hub.links if hub is not None else []), *_unique_links(entity_links)]}
            if hub is not None or entity_links
            else {}
        ),
        "workflows": [
            {
                "name": workflow,
                **({"version": pipeline_version} if pipeline_version else {}),
                "engine": {"name": engine or "unknown"},
                "data_location": {"structure": "flat", "locations": ["{DATA_ROOT}"]},
                "data_collections": [c.to_template() for c in collections],
            }
        ],
    }
    (out / "template.yaml").write_text(
        "# Composed by `depictio template compose` from the catalog: edit freely, then\n"
        f"#   depictio ingest {root} --template {out}\n" + _dump(template)
    )
    slot_set = SlotSet(slots=slots)
    decisions = _decisions(
        composition,
        ordered,
        slot_set,
        designs,
        models_by_tag,
        plan,
        merges,
        coloured=coloured_log,
        analysis=analysis_log,
        attribute=(hub.attribute, len(hub.samples)) if hub is not None and hub.attribute else None,
        copies=copies,
    )
    trace = compose_trace.build_trace(
        run={
            k: v
            for k, v in {
                "pipeline": pipeline_name,
                "version": pipeline_version,
                "engine": engine,
                "folder": str(root),
                "template_id": template["template"]["template_id"],
            }.items()
            if v
        },
        collections=collections,
        unrecognised=composition.unrecognised,
        documents=[main, *tabs],
        designs=designs,
        n_slots=len(slot_set.slots),
        log=decisions,
        lint=lint_dashboard(dashboard),
    )
    trace.fiches = compose_trace.build_fiches([main, *tabs], designs, by_tag, decisions)
    if plan.step is not None:
        trace.add_step(plan.step)
    if designer_step is not None:
        trace.add_step(designer_step)
    trace.add_step(
        compose_trace.render_check(
            [main, *tabs],
            lambda tag: frame_of(by_tag[tag]) if tag in by_tag else None,
            trace.fiches,
            designed={tag for tags in designer_trace["accepted"].values() for tag in tags},
        )
    )
    compose_trace.attach_fiches([main, *tabs], trace.fiches, trace.steps)
    (out / DASHBOARD_FILE).write_text(_dump(dashboard))
    (out / SLOTS_FILE).write_text(slot_set.to_yaml())
    (out / DECISIONS_FILE).write_text(decisions.to_yaml())
    (out / compose_trace.RUN_TRACE_FILE).write_text(trace.to_yaml())
    return ComposedTemplate(
        template_dir=out,
        project_name=name,
        composition=composition,
        tabs=["Overview", *[t["title"] for t in tabs]],
        headline=[c["title"] for c in key_metrics],
        general_stats=stats_collection is not None,
        slots=slot_set,
        decisions=decisions,
        trace=trace,
    )


_STAGE_LAYOUT = (
    "One tab per catalog stage in stage order, the MultiQC report first in Data & QC; "
    "included tables of unknown tools last"
)


def _tabs_decision(plan: compose_tabs.PlanOutcome | None) -> dict[str, Any]:
    """Who split the collections into tabs, and why: the planner or the stage rule."""
    if plan is None or plan.step is None and not plan.groups:
        return {"by": "rule", "reason": _STAGE_LAYOUT}
    if not plan.groups:  # a planner was asked, the stage layout stayed
        return {
            "by": plan.by if plan.by in ("jev", "rule") else "rule",
            "confidence": plan.confidence,
            "reason": f"{_STAGE_LAYOUT}: {plan.reason}",
        }
    return {"by": plan.by, "confidence": plan.confidence, "reason": plan.reason}


def _decisions(
    composition: Composition,
    tabs: Sequence[TabInfo],
    slots: SlotSet,
    designs: Mapping[str, TabDesign] | None = None,
    models: Mapping[str, str] | None = None,
    plan: compose_tabs.PlanOutcome | None = None,
    merges: Sequence[TabMerge] = (),
    coloured: Sequence[tuple[str, Coloured]] = (),
    analysis: Sequence[tuple[str, Sequence[Enabled], int]] = (),
    attribute: tuple[AttributeChoice, int] | None = None,
    copies: Mapping[str, str] | None = None,
) -> DecisionLog:
    """Every choice the composer took, each by a rule or a default, in the order taken."""
    log = DecisionLog()
    for c in composition.collections:
        if c.kind not in ("raw", "recipe", "multiqc"):
            continue
        tool = c.tool.name if c.tool else "MultiQC"
        stage = "Data & QC" if c.kind == "multiqc" else STAGE_LABELS.get(c.stage, c.stage)
        log.add(
            "recognise",
            c.tag,
            f"Which tool wrote {c.files[0] if c.files else c.tag}, and where does it belong?",
            f"{tool} / {stage}",
            by="rule",
            reason=f"The catalog matched {len(c.files)} file(s) to {tool}'s outputs"
            if c.files
            else f"The catalog matched {tool}'s outputs",
        )
    for sk in composition.skipped:
        log.add(
            "left_out",
            sk.what,
            f"Is {sk.what} composed into the dashboard?",
            "left out",
            by="rule",
            reason=sk.why,
        )
    for proposal in composition.unrecognised:
        included = bool(proposal.get("_include"))
        log.add(
            "unknown_file",
            str(proposal.get("path")),
            "Is this tabular file, which the catalog does not know, included?",
            "included" if included else "not included",
            by="rule",
            reason="; ".join(proposal.get("proposal") or [])
            if included
            else "Not asked for (--include-unknown or --include adds it): "
            + "; ".join(proposal.get("proposal") or []),
        )
    log.add(
        "tabs",
        "tabs",
        "How do the collections split into tabs?",
        ", ".join(t.title for t in tabs),
        **_tabs_decision(plan),
    )
    for merge in merges:
        log.add(
            "tabs",
            merge.tab,
            f"Does '{merge.tab}' stand as a tab of its own?",
            f"no, merged into '{merge.into}'",
            by="rule",
            reason=(
                f"it drew {merge.charts} chart(s) and a tab needs at least {MIN_TAB_FIGURES}; "
                f"its figures, cards and tables joined the neighbouring tab of the group "
                f"'{merge.group}'"
            ),
        )
    for fd in compose_trace.figure_decisions(designs or {}):
        agent = {"by": fd.by, "confidence": fd.confidence}
        if fd.by != "rule" and models and fd.subject in models:
            agent["model"] = models[fd.subject]
        log.add("figure", fd.subject, fd.question, fd.answer, reason=fd.reason, **agent)
    if attribute is not None:
        choice, n_samples = attribute
        carried = (
            f"copied onto the rows of {', '.join(sorted(set((copies or {}).values())))} "
            f"(the copies are {', '.join(sorted(copies or {}))}, linked to the Samples filter "
            "like the collections they copy)"
            if copies
            else "no chart needed a copy of a collection"
        )
        log.add(
            "colour",
            "samples",
            "Which attribute of the samples colours the charts of samples?",
            choice.column,
            by="rule",
            reason=f"{choice.reason(n_samples)}. The platform joins no collection when it "
            f"draws a figure, so the column is {carried}",
        )
    for tab_title, found in coloured:
        log.add(
            "colour",
            found.tag,
            f"What splits the colours of '{found.title}' in '{tab_title}'?",
            f"coloured by {found.column}",
            by="rule",
            reason=found.reason(),
        )
    for tab_title, enabled, already in analysis:
        answer, reason = describe_analysis(enabled, already)
        log.add(
            "analysis",
            tab_title,
            f"Which components of '{tab_title}' can start a selection group (analysis mode)?",
            answer,
            by="rule",
            reason=reason,
        )
    for slot in slots.slots:
        log.add(
            "slot",
            slot.id,
            slot.purpose or f"What fills {slot.id}?",
            short_text(str(slot.default).replace("\n", " "), 200),
            by="default",
            reason="Deterministic default of the skeleton; an AI filler may replace it",
        )
    return log


def _collections_read(documents: Sequence[Any]) -> set[str]:
    """The collection tags any component of ``documents`` names, set-aside tiles included."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "data_collection_tag" and isinstance(value, str):
                    found.add(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(list(documents))
    return found


def _check_dashboard(main: dict[str, Any], tabs: list[dict[str, Any]]) -> None:
    """Validate what the importer will: each document, and every section a tile names."""
    from depictio.models.models.dashboards import DashboardDataLite

    for document in (main, *tabs):
        DashboardDataLite.model_validate(document)
        declared = {s["name"] for s in document.get("grid_sections", [])} | {
            s["name"] for s in document.get("filter_sections", [])
        }
        for component in document["components"]:
            if component.get("section") is None and component["component_type"] == "text":
                continue  # an unsectioned text: the hero, the cards of the Overview, a tab's intro
            if component.get("section") not in declared:
                raise ValueError(
                    f"{document['title']}: tile {component['tag']} names an undeclared "
                    f"section {component.get('section')!r}"
                )


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data: Any) -> bool:  # an Overview copy shares its tile's lists
        return True


def _str_representer(dumper: yaml.SafeDumper, data: str):
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_Dumper.add_representer(str, _str_representer)


def _dump(data: Any) -> str:
    return yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=100)


def default_compose_dir(data_root: str | Path) -> Path:
    """Where `depictio ingest` keeps the template it composes for ``data_root``."""
    import os

    root = Path(data_root).resolve()
    home = Path(os.environ.get("DEPICTIO_COMPOSE_HOME", "~/.depictio/composed")).expanduser()
    digest = hashlib.sha1(str(root).encode()).hexdigest()[:12]
    return home / f"{slug(root.name, 32)}-{digest}"


def compose_template(
    data_root: str | Path,
    out_dir: str | Path | None = None,
    include_unknown: bool = False,
    include: Sequence[str] = (),
    project_name: str | None = None,
    pipeline_name: str | None = None,
    pipeline_version: str | None = None,
    engine: str | None = None,
    designer: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    planner: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
) -> ComposedTemplate | Composition:
    """Compose and write a template for ``data_root``.

    Returns the written template, or the bare composition when nothing in the
    directory was recognised (nothing is written then). ``designer``: see
    :func:`write_template`.
    """
    composition = compose_run(data_root, include_unknown=include_unknown, include=include)
    if not composition.recognised and not any(c.kind == "unknown" for c in composition.collections):
        return composition
    return write_template(
        composition,
        out_dir or default_compose_dir(data_root),
        project_name=project_name,
        pipeline_name=pipeline_name,
        pipeline_version=pipeline_version,
        engine=engine,
        designer=designer,
        planner=planner,
    )


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def print_report(result: ComposedTemplate | Composition, verbose: bool = False) -> None:
    """What was recognised, what was left out and why, what else is there."""
    from rich.table import Table

    from depictio.cli.cli.utils.rich_utils import console

    composition = result.composition if isinstance(result, ComposedTemplate) else result
    table = Table(title="Recognised", show_lines=False)
    table.add_column("Collection")
    table.add_column("Tool")
    table.add_column("Stage")
    table.add_column("Files")
    for c in composition.collections:
        if c.kind == "general_stats":
            continue
        tool = c.tool.name if c.tool else ("MultiQC" if c.kind == "multiqc" else "-")
        files = c.files[0] + (f" (+{len(c.files) - 1})" if len(c.files) > 1 else "")
        table.add_row(c.tag, tool, STAGE_LABELS.get(c.stage, c.stage), files)
    console.print(table)
    if isinstance(result, ComposedTemplate):
        console.print(f"Tabs: {', '.join(result.tabs)}", highlight=False)
        if result.headline:
            console.print(f"Key metrics: {', '.join(result.headline)}", highlight=False)
        if result.general_stats:
            console.print("General statistics: joined across tools per sample", highlight=False)
        if result.slots.slots:
            console.print(
                f"Slots: {len(result.slots.slots)} parts an AI may fill ({SLOTS_FILE}), "
                f"{len(result.decisions.decisions)} decisions ({DECISIONS_FILE})",
                highlight=False,
            )
    if composition.skipped:
        shown = composition.skipped if verbose else composition.skipped[:15]
        console.print(f"Left out ({len(composition.skipped)}):", highlight=False)
        for s in shown:
            console.print(f"  - {s.what}: {s.why}", highlight=False, soft_wrap=True)
        if len(shown) < len(composition.skipped):
            console.print("  … (--verbose lists them all)", highlight=False)
    left = [p for p in composition.unrecognised if not p.get("_include")]
    if left:
        console.print(
            f"Not recognised ({composition.unrecognised_total} tabular file(s); "
            "--include-unknown or --include '<glob>' adds them):",
            highlight=False,
        )
        for p in left[: (len(left) if verbose else 10)]:
            console.print(
                f"  - {p['path']}: {', '.join(p['proposal'])}", highlight=False, soft_wrap=True
            )
        if not verbose and len(left) > 10:
            console.print("  …", highlight=False)
