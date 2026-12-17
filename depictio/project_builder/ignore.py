"""What a pipeline output folder holds that is not data: the builder's default ignore list.

A Nextflow results folder carries its bookkeeping (``pipeline_info/``,
``work/``, logs, HTML reports, BAMs, downloaded databases) next to the tables a
dashboard reads. The tree greys these out, ``suggest`` says so, and the runs
overview (so "Add all") leaves them aside. Nothing is hidden for good: the tree
shows them again on request and a file picked by hand is still suggested.
"""

from __future__ import annotations

import fnmatch
from pathlib import PurePosixPath

# A file larger than this is shown with a "large" badge and never added on its own.
LARGE_BYTES = 50 * 1024 * 1024

IGNORED_DIRS = frozenset({"pipeline_info", "work"})
IGNORED_DIR_PATTERNS = ("*_db", ".nextflow*")
IGNORED_FILE_PATTERNS = (
    ".nextflow*",
    "*.log",
    "*.html",
    "*.htm",
    "*.pdf",
    "*.zip",
    "*.bam",
    "*.bai",
)
# MultiQC's data folder holds one file worth reading: the parquet.
MULTIQC_KEEP = "multiqc.parquet"


def _is_multiqc_data(name: str) -> bool:
    return name == "multiqc_data" or name.endswith("multiqc_report_data")


def _dir_reason(name: str) -> str | None:
    if name in IGNORED_DIRS:
        return name
    for pattern in IGNORED_DIR_PATTERNS:
        if fnmatch.fnmatchcase(name, pattern):
            return pattern if pattern.startswith("*") else name
    return None


def ignored_reason(rel: str, *, is_dir: bool = False) -> str | None:
    """Why the root-relative path ``rel`` is on the ignore list, else None.

    A path under an ignored folder is ignored whatever its name; a MultiQC
    data folder is ignored except for its parquet.
    """
    parts = PurePosixPath(rel.strip("/")).parts
    if not parts:
        return None
    folders = parts if is_dir else parts[:-1]
    for folder in folders:
        reason = _dir_reason(folder)
        if reason:
            return f"{reason}/"
    if not is_dir:
        name = parts[-1]
        if any(_is_multiqc_data(folder) for folder in folders) and name != MULTIQC_KEEP:
            return "multiqc_data/"
        lowered = name.lower()
        for pattern in IGNORED_FILE_PATTERNS:
            if fnmatch.fnmatchcase(lowered, pattern):
                return pattern
    elif _is_multiqc_data(parts[-1]):
        # The folder itself stays open: its parquet is the one file kept.
        return None
    return None


def is_large(size: int | None) -> bool:
    return size is not None and size > LARGE_BYTES
