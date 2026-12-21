"""What a picked file probably is, and the scan rule that would pick it and its kin.

The builder's first guess, which the user then edits: a tag, a data collection
type, single vs recursive, a glob and the scan regex it stands for, the table
format, and any catalog tool that already knows the file.

The glob → regex translation is the composer's (``compose.glob_regex``): a
pattern without ``/`` becomes a basename regex, and ``**/x`` matches ``x`` at
any depth, which is exactly how the recursive scan reads a regex (basename
first, then the run-relative path when the regex spells one).
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable, Sequence
from pathlib import PurePosixPath
from typing import Any

from depictio.cli.cli.utils.compose import TABULAR, glob_regex, match_files, slug
from depictio.cli.cli.utils.data_root import DataRoot
from depictio.cli.cli.utils.file_preview import preview_root_file, sniff_table_separator
from depictio.models.local_access import LocalPathRefused, is_hidden_name, is_multiqc_output
from depictio.project_builder import reader_proposal, siblings, tree
from depictio.project_builder.errors import BuilderRefused
from depictio.project_builder.ignore import ignored_reason, is_large
from depictio.project_builder.roots import confine_rel
from depictio.project_builder.stores import describe_store, is_ome_tiff, is_store_name

# Data collection types the builder authors (the last two when this Depictio has them).
DC_TYPES = (
    "table",
    "multiqc",
    "image",
    "indexed_file",
    "geojson",
    "phylogeny",
    "genomic_tracks",
    "bioimage",
)
# Stands where the varying segment of a generalised glob was, until it is the wildcard.
_WILDCARD_MARK = "DEPICTIOWILDCARDMARK"
# What a search for the same file elsewhere (or for a file name that varies by
# run) reads at most: folder listings, files it names, runs it probes.
MAX_SEARCH_LISTINGS = 400
MAX_SEARCH_HITS = 200
MAX_RUNS_PROBED = 8
_TOKEN_SEPARATORS = re.compile(r"[_.-]")
_SEPARATOR_FORMAT = {",": "csv", "\t": "tsv"}

PHYLOGENY_SUFFIXES = {
    ".nwk": "newick",
    ".newick": "newick",
    ".tree": "newick",
    ".nex": "nexus",
    ".nexus": "nexus",
}
GEOJSON_SUFFIXES = frozenset({".geojson"})
# Longest suffix first: ".vcf.gz" before ".gz".
INDEXED_SUFFIXES: dict[str, str] = {
    ".vcf.gz": "vcf",
    ".bam": "bam",
    ".bw": "bigwig",
    ".bigwig": "bigwig",
    ".bb": "bigbed",
    ".bigbed": "bigbed",
    ".hic": "hic",
    ".gff3.gz": "gff3",
    ".gff.gz": "gff3",
    ".fa": "fasta",
    ".fasta": "fasta",
    ".fna": "fasta",
    ".bed.gz": "tabix",
    ".bedgraph.gz": "tabix",
}


def _suffixes(name: str) -> tuple[str, str]:
    """``(suffix, inner)``: the last suffix, and the one under a ``.gz``."""
    path = PurePosixPath(name.lower())
    suffix = path.suffix
    inner = PurePosixPath(path.stem).suffix if suffix == ".gz" else suffix
    return suffix, inner


def table_format(name: str) -> tuple[str | None, str | None]:
    """``(format, separator)`` of a tabular file by its name; ``(None, None)`` otherwise."""
    _suffix, inner = _suffixes(name)
    found = TABULAR.get(inner)
    return (found[0], found[1]) if found else (None, None)


def indexed_format(name: str) -> str | None:
    lowered = name.lower()
    for suffix in sorted(INDEXED_SUFFIXES, key=len, reverse=True):
        if lowered.endswith(suffix):
            return INDEXED_SUFFIXES[suffix]
    return None


def guess_type(name: str) -> str:
    """The data collection type a file named ``name`` most likely feeds."""
    if is_multiqc_output(name, is_dir=False) and name.endswith(".parquet"):
        return "multiqc"
    if is_ome_tiff(name) or is_store_name(name):
        return "bioimage"
    suffix, _inner = _suffixes(name)
    if suffix in PHYLOGENY_SUFFIXES:
        return "phylogeny"
    if suffix in GEOJSON_SUFFIXES:
        return "geojson"
    if indexed_format(name):
        return "indexed_file"
    return "table"


# Files that are no table, by their (inner) suffix: the label says what they are.
NON_TABLE_SUFFIXES: dict[str, str] = {
    ".json": "json",
    ".html": "html",
    ".htm": "html",
    ".zip": "zip",
    ".pdf": "pdf",
    ".gff": "gff",
    ".gff3": "gff",
    ".gtf": "gtf",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".log": "log",
    ".bai": "bai",
    ".crai": "crai",
    ".cram": "cram",
    ".bam": "bam",
    ".fastq": "fastq",
    ".fq": "fastq",
    ".fa": "fasta",
    ".fasta": "fasta",
    ".fna": "fasta",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".svg": "image",
    ".tif": "image",
    ".tiff": "image",
    ".qza": "qiime2 artifact",
    ".qzv": "qiime2 visualisation",
    ".tar": "archive",
    ".tgz": "archive",
    ".tbi": "index",
    ".csi": "index",
    ".fai": "index",
    ".tex": "latex",
    ".stderr": "log",
    ".stdout": "log",
}
# Suffixes that may be a table of either separator, or none: read, not trusted.
_SNIFFED_NAMES = frozenset({".txt", ""})


def non_table_reason(name: str) -> str | None:
    """``"not a table (pdf)"`` for a file no table collection reads, else None.

    By its name only; a ``.txt`` or a name with no known suffix is sniffed
    where the file can be read (``suggest``). The types that read such files
    (``indexed_file``, ``genomic_tracks``, a phylogeny) are decided before
    this is asked.
    """
    suffix, inner = _suffixes(name)
    label = NON_TABLE_SUFFIXES.get(inner) or NON_TABLE_SUFFIXES.get(suffix)
    return f"not a table ({label})" if label else None


def _wildcard_token(names: list[str]) -> str:
    """Sibling path segments as one glob token: the literal name when they agree,
    else their common prefix, ``*`` and common suffix (``S1.tsv``/``S2.tsv`` → ``S*.tsv``)."""
    unique = list(dict.fromkeys(names))
    if len(unique) == 1:
        return unique[0]

    def common_prefix(items: list[str]) -> str:
        first = items[0]
        for index, char in enumerate(first):
            if any(len(item) <= index or item[index] != char for item in items):
                return first[:index]
        return first

    prefix = common_prefix(unique)
    suffix = common_prefix([item[::-1] for item in unique])[::-1]
    # Where the two overlap (S1.tsv, S11.tsv), the suffix keeps what the prefix
    # leaves of the shortest name, so the extension survives: S1*.tsv.
    room = min(len(item) for item in unique) - len(prefix)
    if len(suffix) > room:
        suffix = suffix[len(suffix) - room :] if room > 0 else ""
    # Where what differs spans a token boundary (SAMPLE1_PE, SAMPLE3_SE: "1_P",
    # "3_S"), the shared start and end cut tokens in two (SAMPLE, E.csv): the
    # wildcard takes the whole tokens instead, so it reads *.csv, not SAMPLE*E.csv.
    middles = [item[len(prefix) : len(item) - len(suffix)] for item in unique]
    if any(_TOKEN_SEPARATORS.search(middle) for middle in middles):
        cut = max(prefix.rfind(sep) for sep in "_.-")
        prefix = prefix[: cut + 1]
        found = _TOKEN_SEPARATORS.search(suffix)
        suffix = suffix[found.start() :] if found else ""
    return f"{prefix}*{suffix}"


def anti_unify(paths: list[str]) -> str:
    """The glob that generalises example paths (config by example).

    One example cannot say what varies, so it becomes ``**/<name>``. Examples
    at one depth are generalised segment by segment (``star/S1/quant.tsv`` and
    ``star/S2/quant.tsv`` → ``star/*/quant.tsv``); at mixed depths only the
    file name is kept, at any depth.
    """
    if not paths:
        raise ValueError("anti_unify needs at least one path")
    parts = [PurePosixPath(path).parts for path in paths]
    if len(paths) == 1:
        return f"**/{parts[0][-1]}"
    if len({len(p) for p in parts}) == 1:
        return "/".join(_wildcard_token(list(column)) for column in zip(*parts))
    return f"**/{_wildcard_token([p[-1] for p in parts])}"


# A folder that names a run (``run_1``, ``batch-07``, ``2020-01-05-a1``): it says nothing of the file.
_RUN_LIKE = re.compile(r"^(run|batch|seqrun|flowcell|\d{4}-?\d{2})[_\-.\w]*\d", re.IGNORECASE)


# Tags that name nothing: a tool the catalog recognises says more.
GENERIC_TAGS = frozenset(
    {
        "report",
        "reports",
        "results",
        "result",
        "summary",
        "output",
        "outputs",
        "table",
        "data",
        "stats",
        "metrics",
        "x",
    }
)

# A part of a file name that is a sample's (S1, SAMPLE12_PE, SRR123) or the aggregate over them.
_ID_PART = re.compile(r"^[A-Za-z]{1,8}\d+[A-Za-z0-9]*(?:_[A-Za-z0-9]{1,3})?$")
_AGGREGATE_PART = re.compile(
    r"^(all[_\-]samples|all|combined|merged|aggregate[d]?|overall)$", re.IGNORECASE
)


def _is_sample_part(part: str) -> bool:
    return bool(_ID_PART.match(part) or _AGGREGATE_PART.match(part))


def _tag_for(rel: str, *, runs: bool = False) -> str:
    """A tag from a path: the file stem, prefixed by its top folder when it has one.

    ``runs``: the top folder is a run (``sequencing-runs``), which says nothing
    of the file: the tag is the stem alone.
    """
    path = PurePosixPath(rel)
    stem = path.name
    for suffix in sorted({".gz", *TABULAR, *PHYLOGENY_SUFFIXES, *GEOJSON_SUFFIXES}, key=len):
        if stem.lower().endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    top = path.parts[0] if len(path.parts) > 1 and not runs else ""
    if _RUN_LIKE.match(top):
        top = ""
    if stem.count("."):
        # ``all_samples.mosdepth.coverage``, ``S1_PE.pangolin``: what names the
        # file is what the samples have in common, not the id or the aggregate.
        every = [p for p in stem.split(".") if p]
        parts = [p for p in every if not _is_sample_part(p)]
        if parts and len(parts) < len(every):
            return slug("_".join(parts))
        stem = stem.split(".", 1)[0]
    if _is_sample_part(stem) and len(path.parts) > 1:
        # The file is named by its sample: the folder says what it holds.
        folder = next(
            (
                part
                for part in reversed(path.parts[:-1])
                if not _RUN_LIKE.match(part) and not _is_sample_part(part)
            ),
            None,
        )
        if folder:
            return slug(folder)
    if top and top.lower() not in stem.lower():
        return slug(f"{top}_{stem}")
    return slug(stem)


def _tag_for_glob(glob: str, rel: str, *, runs: bool = False) -> str:
    """A tag for a collection of several files, from the pattern, never from
    the one example's folders: those vary (a run, a sample), so ``S1/counts.tsv``
    scanned as ``*/counts.tsv`` is ``counts``, not ``s1_counts``.

    The stem when every file shares it, prefixed by the nearest folder of the
    pattern that does not vary (``star/*/quant.sf`` is ``star_quant``; not in a
    ``sequencing-runs`` workflow, where the stem is enough); else that folder
    alone; else the extension (``*/counts/*.tsv`` is ``counts``).
    """
    name = PurePosixPath(glob).name
    folders = [part for part in PurePosixPath(glob).parts[:-1] if "*" not in part and part != "."]
    if "*" not in name:
        return _tag_for(name if runs or not folders else f"{folders[-1]}/{name}", runs=runs)
    # ``*.mosdepth.summary.txt``: what follows the sample names the file
    # (``mosdepth_summary``) better than its folder, which may be a variant of it.
    if name.startswith("*."):
        stem = name[2:]
        for ext in sorted({".gz", *TABULAR, ".txt"}, key=len):
            if stem.lower().endswith(ext):
                stem = stem[: -len(ext)]
                break
        words = [w for w in stem.split(".") if w]
        if len(words) >= 2:
            return slug("_".join(words))
    if folders:
        return slug(folders[-1])
    suffix = name.lstrip("*").lstrip(".")
    return slug(suffix) if suffix else _tag_for(rel, runs=runs)


# Values that read as sample ids: letters and digits together (SAMPLE1_PE, S1, SRR123),
# or a long run of digits (001); a bare small number is a level, a replicate.
_SAMPLE_VALUE = re.compile(
    r"^(?:[A-Za-z][A-Za-z_\-]*\d[A-Za-z0-9_\-]*|\d{3,}[A-Za-z0-9_\-]*|(?:sample|srr|err|drr)[_\-]?\w*)$",
    re.IGNORECASE,
)
# Where the file starts a name apart from the varying part, a word of the pattern names it.
_NAME_WORD = re.compile(r"[A-Za-z]{2,}")
# A name the file sits beside that is no sample: the aggregate over all of them.
AGGREGATE_STEM = re.compile(
    r"^(all[_\-]samples|all|combined|merged|aggregate[d]?|overall)", re.IGNORECASE
)


def _looks_like_sample(value: str, known: set[str]) -> bool:
    return value in known or bool(_SAMPLE_VALUE.match(value))


def wildcard_name(
    values: list[str],
    *,
    prefix: str = "",
    parent: str = "",
    in_folder: bool = False,
    known: set[str] = frozenset(),
) -> str:
    """What a ``{wildcard}`` is called, from what it captures.

    Sample ids (known ones, or SAMPLE/SRR/ERR-like) are ``sample``. Else the
    word of the pattern in front of it (``level-*.csv`` gives ``level``); else,
    for a folder that varies (``genome``/``amplicon``), the folder it sits in
    (``mosdepth``) or ``group``; else ``part``.
    """
    # An id carries no dot: what follows the first one is the shared name.
    values = [v.split(".", 1)[0] for v in values if v]
    if not values:
        # Nothing to read it from: the name a sample-per-file layout has.
        return "sample"
    if all(_looks_like_sample(v, known) for v in values):
        return "sample"
    if any(v in known for v in values):
        return "sample"
    words = _NAME_WORD.findall(prefix)
    if words:
        return slug(words[-1])
    if in_folder:
        word = slug(parent) if parent and not _SAMPLE_VALUE.match(parent) else ""
        return word if word and word != "x" else "group"
    return "part"


def path_wildcard(
    glob: str,
    *,
    examples: list[str] | None = None,
    known: Iterable[str] = (),
    exclude: Iterable[str] = (),
) -> dict[str, Any] | None:
    """The one varying segment of a generalised glob as a wildcard.

    ``star/*/quant.tsv`` (examples differing in one folder) becomes the scan
    regex ``^star/{sample}/quant\\.tsv$`` with ``sample`` matching that folder,
    so each file's rows carry the folder they came from. None when the glob
    varies in more than one place, or at mixed depths (``**``).

    What stands before the ``*`` in its segment stays out of the captured value
    when it ends a token (``all_alignments_*-consensus.tsv`` captures the
    sample, ``all_alignments_`` stays literal); a start that is part of the
    value (``S*.tsv``, ``S1``) is captured with it. The wildcard is named by
    what it captures (``wildcard_name``), checked against the ``examples``
    (paths as the glob sees them) and the ``known`` sample ids. ``exclude``:
    names (the captured part) of files that match the glob and are no sample,
    such as ``all_samples``: the wildcard refuses them.
    """
    parts = glob.split("/")
    varying = [i for i, part in enumerate(parts) if "*" in part]
    if "**" in parts or len(varying) != 1 or parts[varying[0]].count("*") != 1:
        return None
    index = varying[0]
    head, suffix = parts[index].split("*", 1)
    kept = head if head and head[-1] in "_.-" else ""
    parts[index] = kept + _WILDCARD_MARK + suffix
    captured = []
    for example in examples or []:
        pieces = example.split("/")
        if len(pieces) != len(parts):
            continue
        value = pieces[index]
        if kept and value.startswith(kept):
            value = value[len(kept) :]
        if suffix and value.endswith(suffix):
            value = value[: -len(suffix)]
        captured.append(value)
    name = wildcard_name(
        captured,
        prefix=head,
        parent=parts[index - 1] if index > 0 else "",
        in_folder=index < len(parts) - 1,
        known=set(known),
    )
    pattern = glob_regex("/".join(parts)).replace(_WILDCARD_MARK, f"{{{name}}}")
    regex = "[^/]+?" if suffix else "[^/]+"
    refused = [re.escape(stem) for stem in dict.fromkeys(exclude) if stem]
    if refused:
        regex = f"(?!(?:{'|'.join(refused)})(?:[./]|$)){regex}"
    return {"pattern": pattern, "wildcards": [{"name": name, "regex": regex}]}


def _entry(root: DataRoot, rel: str):
    """The listing entry of ``rel`` in its folder, or None."""
    parent, _sep, name = rel.rpartition("/")
    return next((entry for entry in root.children(parent) if entry.name == name), None)


def _unavailable(dc_type: str) -> list[str]:
    from depictio.project_builder.capabilities import UNAVAILABLE, available_types

    return [] if dc_type in available_types() else [UNAVAILABLE[dc_type]]


def _suggested_format(name: str, dc_type: str, table: str | None) -> str | None:
    if dc_type in ("table", "image"):
        return table
    if dc_type == "phylogeny":
        return PHYLOGENY_SUFFIXES.get(_suffixes(name)[0])
    if dc_type == "indexed_file":
        return indexed_format(name)
    return None


def _under_run(rel: str, runs_regex: str | None) -> str | None:
    """``rel`` seen from inside its run: the path without its first folder, or
    None when it is not under a run (a file at the root, or in a folder the
    runs regex does not take)."""
    parts = PurePosixPath(rel).parts
    if len(parts) < 2:
        return None
    if runs_regex:
        try:
            if not re.match(runs_regex, parts[0]):
                return None
        except (re.error, OverflowError, RecursionError):
            return None
    return "/".join(parts[1:])


def _is_sample_folder(root: DataRoot, run: str, parts: tuple[str, ...], index: int) -> bool:
    """Whether the folder ``parts[index]`` of a run's file is a sample (one per
    sample, named in the file) rather than a fixed part of the layout.

    A file named after its folder is ambiguous: ``<sample>/<sample>.tsv`` repeats
    per sample, ``counts/counts.tsv`` does not, and ``variants/variants_long_table.csv``
    only repeats the folder's name. The siblings of the folder say which: a
    sample's siblings hold the same file under their own name.
    """
    folder, name = parts[index], parts[-1]
    # Without siblings to compare, a file named after its folder is a fixed
    # part (``counts/counts.tsv``) and any other name holding it is a sample.
    default = PurePosixPath(name).name.split(".", 1)[0] != folder
    parent = "/".join((run, *parts[:index]))
    try:
        siblings = [e["name"] for e in tree.list_folder(root, parent)["entries"] if e["is_dir"]]
    except BuilderRefused:
        return default
    siblings = [sibling for sibling in siblings if sibling != folder][:5]
    if not siblings:
        return default
    for sibling in siblings:
        twin = "/".join((parent, sibling, *parts[index + 1 : -1], name.replace(folder, sibling, 1)))
        if root.exists(twin):
            return True
    return False


def _names_the_sample(folder: str, name: str) -> bool:
    """Whether the file name holds ``folder`` as a sample id of its own: a whole
    token, and either id-like (it has a digit) or what the name starts with.

    A fixed folder whose name merely appears in the file name stays fixed
    (``mosdepth/genome/all_samples.mosdepth.coverage.tsv``,
    ``snpeff/bcftools_stats/S1.snpeff.bcftools_stats.txt``)."""
    if not re.search(rf"(?<![A-Za-z0-9]){re.escape(folder)}(?![A-Za-z0-9])", name):
        return False
    return any(ch.isdigit() for ch in folder) or name.startswith(folder)


def _sample_glob(root: DataRoot, run: str, inside: str) -> str:
    """The glob for one file of a run, a sample's name read as the part that varies.

    A folder of the path whose name is part of the file's name (a sample:
    ``<sample>/counts/<sample>.tsv``) becomes ``*`` in both places; without such
    a folder the file is looked for by name anywhere in the run.
    """
    path = PurePosixPath(inside)
    name = path.name
    for index, folder in enumerate(path.parts[:-1]):
        if (
            len(folder) >= 3
            and _names_the_sample(folder, name)
            and _is_sample_folder(root, run, path.parts, index)
        ):
            parts = list(path.parts)
            parts[index] = "*"
            parts[-1] = name.replace(folder, "*")
            return "/".join(parts)
    return f"**/{name}"


def _flags(rel: str, entry) -> dict[str, Any]:
    """Whether ``rel`` is on the default ignore list (with the rule), and whether it is large."""
    return {
        "ignored": ignored_reason(rel, is_dir=entry.is_dir),
        "large": not entry.is_dir and is_large(entry.size),
    }


def _catalog_for(
    rel: str, is_dir: bool, columns: Sequence[str] | None = None
) -> list[dict[str, Any]]:
    """The catalog outputs that recognise the file ``rel``.

    An output a recipe makes needs the file's ``columns`` to hold what its
    renders bind to, as the catalog endpoint asks of a collection declared by hand.
    """
    catalog: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for match in match_files([] if is_dir else [rel], strict=True, columns_of=lambda _p: columns):
        key = (match.tool_id, match.output_id)
        if key in seen:
            continue
        seen.add(key)
        catalog.append(
            {"tool_id": match.tool_id, "output_id": match.output_id, "renders": match.renders}
        )
    return catalog


def _file_columns(root: DataRoot, rel: str, separator: str | None) -> list[str] | None:
    """The column names of a table file as it reads (None when it does not read)."""
    try:
        preview = preview_root_file(root, rel, max_rows=1, separator=separator)
    except (FileNotFoundError, LocalPathRefused, OSError, ValueError):
        return None
    return list(preview.columns) if preview.format == "table" else None


def _siblings_of(root: DataRoot, rel: str, samples: list[str] | None = None) -> list[str]:
    """The per-sample siblings of the file ``rel``: files of its own folder with its
    extension and the same kind of name (``S1_PE.csv`` with ``S2_PE.csv``), itself
    included; ``[]`` when it is a file of its own. Ignored files are no sibling."""
    parent, _sep, name = rel.rpartition("/")
    try:
        names = [
            e.name
            for e in root.children(parent)
            if not e.is_dir
            and not is_hidden_name(e.name)
            and not ignored_reason(f"{parent}/{e.name}" if parent else e.name)
        ]
    except (OSError, ValueError):
        return []
    group = siblings.sibling_group(name, names, samples or ())
    return [f"{parent}/{n}" if parent else n for n in group]


def _non_samples(root: DataRoot, rel: str, glob: str) -> list[str]:
    """What a ``*`` over the file name of ``glob`` would capture from files of
    ``rel``'s folder that are no sample (a name of words alone: ``all_samples``)."""
    last = PurePosixPath(glob).name
    if "*" not in last or "**" in glob:
        return []
    head, suffix = last.split("*", 1)
    kept = head if head and head[-1] in "_.-" else ""
    parent = rel.rpartition("/")[0]
    try:
        names = [e.name for e in root.children(parent) if not e.is_dir]
    except (OSError, ValueError):
        return []
    out = []
    for name in names:
        if not fnmatch.fnmatchcase(name, last):
            continue
        if any(ch.isdigit() for ch in siblings.split_name(name)[0]):
            continue
        value = name[len(kept) :] if kept and name.startswith(kept) else name
        out.append(value[: -len(suffix)] if suffix and value.endswith(suffix) else value)
    return out[:10]


def _folder_alternatives(root: DataRoot, rel: str, runs_regex: str | None) -> list[str]:
    """``rel`` and the files named like it in sibling folders, inside their run,
    when those differ by a folder; ``[]`` when they are all the same path."""
    inside = {
        i
        for other in [rel, *_same_name_elsewhere(root, rel)]
        if (i := _under_run(other, runs_regex))
    }
    return sorted(inside) if len(inside) > 1 else []


def _same_name_elsewhere(root: DataRoot, rel: str) -> list[str]:
    """The other files named like ``rel`` at its depth, under any folders.

    ``a/x/report.csv`` finds ``b/x/report.csv`` and ``c/y/report.csv``. The
    search is bounded (:data:`MAX_SEARCH_LISTINGS` folder listings): a root too
    wide to read that cheaply gives nothing, as does a file at the root, which
    has no sibling folder to be repeated in.
    """
    *folders, name = PurePosixPath(rel).parts
    if not folders:
        return []
    frontier = [""]
    listings = 0
    hits: list[str] = []
    for level in range(len(folders) + 1):
        nxt: list[str] = []
        for parent in frontier:
            listings += 1
            if listings > MAX_SEARCH_LISTINGS:
                return []
            try:
                entries = root.children(parent)
            except (OSError, ValueError):
                continue
            if level == len(folders):
                found = f"{parent}/{name}"
                if found != rel and any(e.name == name and not e.is_dir for e in entries):
                    hits.append(found)
                continue
            nxt.extend(
                f"{parent}/{e.name}" if parent else e.name
                for e in entries
                if e.is_dir
                and not is_hidden_name(e.name)
                and not is_store_name(e.name)
                and not ignored_reason(f"{parent}/{e.name}" if parent else e.name, is_dir=True)
            )
        if len(hits) >= MAX_SEARCH_HITS:
            break
        frontier = nxt
    return sorted(hits)[:MAX_SEARCH_HITS]


def _name_extension(name: str) -> str:
    """The extension a name ends with, ``.gz`` and the one under it kept
    (``S1.csv`` → ``.csv``, ``S1.tsv.gz`` → ``.tsv.gz``); empty for none."""
    suffixes = PurePosixPath(name).suffixes
    keep = 2 if suffixes[-1:] == [".gz"] and len(suffixes) > 1 else 1
    return "".join(suffixes[-keep:])


def _varying_name_glob(root: DataRoot, run: str, inside: str, runs_regex: str | None) -> str | None:
    """The glob of a file whose name belongs to its run (a sample's, a batch's), or None.

    ``variants/nextclade/S1.csv`` of ``run_1`` is a different file name in each
    run: the others hold ``variants/nextclade/S2.csv``, never ``S1.csv``. The
    glob is then the folder and the extension, ``variants/nextclade/*.csv``,
    read inside each run. A name any probed run also has is the layout's own.
    """
    path = PurePosixPath(inside)
    extension = _name_extension(path.name)
    if not extension or path.name == extension:
        return None
    folder = path.parent.as_posix()
    probed = 0
    varies = False
    try:
        others = (
            [r for r in root.runs(runs_regex) if r != run]
            if runs_regex
            else [e.name for e in root.children("") if e.is_dir and e.name != run]
        )
    except (OSError, ValueError, re.error):
        return None
    for other in others:
        if probed >= MAX_RUNS_PROBED:
            break
        probed += 1
        where = other if folder == "." else f"{other}/{folder}"
        names = [e.name for e in root.children(where) if not e.is_dir]
        if path.name in names:
            return None
        varies = varies or any(n.endswith(extension) for n in names)
    if not varies:
        return None
    return f"*{extension}" if folder == "." else f"{folder}/*{extension}"


def suggest(
    root: DataRoot,
    rel: str,
    examples: list[str] | None = None,
    *,
    runs: bool = False,
    runs_regex: str | None = None,
    samples: list[str] | None = None,
) -> dict[str, Any]:
    """The builder's first guess for a data collection reading ``rel``.

    ``examples``: other files the user says belong to the same collection;
    with them the guess is a recursive scan over the glob that generalises all
    of them. Without, a single-file scan, with a ``**/<name>`` glob ready for
    when the user switches to recursive. A ``*.zarr`` store is picked like a
    file and suggested as a bioimage, with what its top level shows.

    ``runs``: the workflow is ``sequencing-runs``. A file under a run (its first
    folder, which ``runs_regex`` takes when given) is suggested as a scan read
    inside each run, so its glob leaves the run out; the run is not part of what
    the collection is called. A file elsewhere (at the root) stays one file.

    A file with per-sample siblings in its folder (``S1_PE.csv``, ``S2_PE.csv``)
    is suggested as the scan over all of them (``*.csv``, a ``{sample}``
    wildcard); ``samples``: sample ids known already (a samplesheet's), which
    settle what counts as a sibling.
    """
    from depictio.project_builder.capabilities import available_types
    from depictio.project_builder.tracks import infer_index_uri, infer_track_format

    rel = confine_rel(rel)
    others = [confine_rel(example) for example in examples or [] if example]
    entry = _entry(root, rel) if rel else None
    if entry is None or not root.exists(rel):
        raise BuilderRefused(404, f"'{rel}' is not a file of the data root.", "file_missing")
    name = PurePosixPath(rel).name
    if entry.is_dir and not is_store_name(name):
        raise BuilderRefused(
            400, f"'{rel}' is a folder: pick a file, or a .zarr store.", "folder_picked"
        )
    inside = _under_run(rel, runs_regex) if runs else None
    scan_rel = inside if inside is not None else rel
    scan_others = (
        [rel_in for other in others if (rel_in := _under_run(other, runs_regex)) is not None]
        if inside is not None
        else others
    )
    dc_type = guess_type(name)
    fmt, separator = table_format(name)
    _suffix, inner = _suffixes(name)
    sniffed: str | None = None
    if dc_type == "table" and not entry.is_dir:
        reason = non_table_reason(name)
        if reason is None and fmt != "parquet":
            # What the file says beats what its name promises (a ';' .csv); a
            # name that does not say what the file is (.txt, none) leaves it to the file.
            sniffed = sniff_table_separator(root, rel)
            if sniffed is None and (inner == ".txt" or fmt is None):
                reason = f"not a table ({inner.lstrip('.') or 'no extension'})"
        if reason:
            return {
                "path": rel,
                "tag": _tag_for(rel, runs=inside is not None),
                "type": None,
                "reason": reason,
                "mode": "single",
                "glob": None,
                "regex": None,
                "format": None,
                "separator": None,
                "catalog": _catalog_for(rel, False),
                "multiqc": False,
                "store": None,
                "tracks": None,
                "path_wildcard": None,
                "reader": None,
                "hints": [],
                "in_run": inside is not None,
                "warnings": [],
                **_flags(rel, entry),
            }
    if sniffed and sniffed != separator:
        separator = sniffed
        fmt = _SEPARATOR_FORMAT.get(sniffed, fmt or "csv")
    warnings: list[str] = []
    store = None
    tracks = None
    if dc_type == "bioimage":
        if entry.is_dir:
            store = describe_store(root, rel)
            fmt = store["format"]
        else:
            fmt = "ome-tiff"
        warnings += _unavailable("bioimage")
    elif dc_type == "indexed_file" and "genomic_tracks" in available_types():
        track_format = infer_track_format(name)
        if track_format:
            dc_type = "genomic_tracks"
            index = infer_index_uri(rel, track_format)
            tracks = {
                "format": track_format,
                "index": index if index and root.exists(index) else None,
            }

    # Flat: the same file under sibling folders (a/x/report.csv, b/x/report.csv)
    # is one collection, as if the reader had ticked them.
    if (
        not scan_others
        and not runs
        and not entry.is_dir
        and dc_type in ("table", "multiqc", "phylogeny", "geojson")
    ):
        scan_others = _same_name_elsewhere(root, rel)
        if not scan_others:
            scan_others = [other for other in _siblings_of(root, rel, samples) if other != rel]

    name_varies = False
    grouped_inside: list[str] = []
    if dc_type in ("indexed_file", "genomic_tracks") and not scan_others:
        # One file per sample is the norm: every file of that kind, anywhere.
        glob = "**/*" + name[len(name.split(".", 1)[0]) :]
    elif dc_type == "multiqc" and not scan_others:
        glob = scan_rel
    elif inside is not None and not scan_others:
        run = PurePosixPath(rel).parts[0]
        glob = _sample_glob(root, run, inside)
        if glob == f"**/{PurePosixPath(inside).name}":
            varying = _varying_name_glob(root, run, inside, runs_regex)
            if varying:
                glob, name_varies = varying, True
            elif (alternatives := _folder_alternatives(root, rel, runs_regex)) and "*" in (
                unified := anti_unify(alternatives)
            ):
                # The same file in sibling folders of a run (mosdepth/genome,
                # mosdepth/amplicon): one scan with the folder as a wildcard.
                glob, scan_others = unified, alternatives
            else:
                grouped = _siblings_of(root, rel, samples)
                if grouped:
                    inside_names = [i for r in grouped if (i := _under_run(r, runs_regex))]
                    glob, name_varies = anti_unify(inside_names), True
                    grouped_inside = inside_names
    else:
        glob = anti_unify([scan_rel, *scan_others])
    recursive = bool(scan_others) or inside is not None or dc_type in ("indexed_file", "multiqc")
    proposal: dict[str, Any] = {"reader": None, "hints": []}
    if dc_type == "table" and not entry.is_dir and fmt in ("csv", "tsv", "txt"):
        proposal = reader_proposal.propose(root, rel, separator, fmt)

    catalog = _catalog_for(
        rel,
        entry.is_dir,
        _file_columns(root, rel, separator) if dc_type == "table" and not entry.is_dir else None,
    )

    in_run = inside is not None
    glob_varies = bool(scan_others) or (in_run and "*" in PurePosixPath(glob).name)
    tag = _tag_for_glob(glob, rel, runs=in_run) if glob_varies else _tag_for(rel, runs=in_run)
    if dc_type == "multiqc":
        # Every MultiQC output is "multiqc", whatever folders it sits in.
        tag = _tag_for(name, runs=True)
    elif tag in GENERIC_TAGS:
        # A name that says nothing (report, results): the tool the catalog
        # recognises the file as, when it is one tool.
        # By the path alone: the file names its tool whatever its columns hold.
        tools = {
            c.tool_id
            for c in match_files([] if entry.is_dir else [rel], strict=True)
            if c.tool_id != "multiqc"
        }
        if len(tools) == 1:
            tag = slug(next(iter(tools)))

    return {
        "path": rel,
        "tag": tag,
        "type": dc_type,
        "reason": None,
        "mode": "recursive" if recursive else "single",
        "glob": glob,
        "regex": glob_regex(glob),
        "format": fmt if dc_type == "bioimage" else _suggested_format(name, dc_type, fmt),
        "separator": separator if dc_type in ("table", "image") else None,
        "catalog": catalog,
        "multiqc": dc_type == "multiqc",
        "store": store,
        "tracks": tracks,
        "path_wildcard": (
            path_wildcard(
                glob,
                examples=[scan_rel, *scan_others, *grouped_inside],
                known=samples or (),
                exclude=_non_samples(root, rel, glob),
            )
            if scan_others or name_varies
            else None
        ),
        "reader": proposal["reader"],
        "hints": proposal["hints"],
        "in_run": in_run,
        "warnings": warnings,
        **_flags(rel, entry),
    }
