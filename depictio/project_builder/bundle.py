"""Write what the builder defined: a project file (``depictio ingest --project-config-path``),
or an ad-hoc template (``--template``), and the track manifests that go with them."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
from pathlib import Path
from typing import Any

from depictio.cli.cli.utils.compose import slug
from depictio.project_builder.assemble import build_project, project_yaml, template_yaml
from depictio.project_builder.errors import BuilderRefused

BUNDLE_FILE = "template.yaml"
PROJECT_FILE = "project.yaml"


def nearest_existing(path: Path) -> Path:
    """``path``, or its closest ancestor that exists: where a write to it would land."""
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def default_out_dir(data_root: Path, name: str) -> Path:
    """The data root itself, or a folder under ``~/.depictio/builder`` when the
    data root is not writable (a shared, read-only results folder)."""
    if os.access(data_root, os.W_OK):
        return data_root
    digest = hashlib.sha256(str(data_root.resolve()).encode()).hexdigest()[:8]
    return Path.home() / ".depictio" / "builder" / f"{slug(name, 40)}-{digest}"


def ingest_command(data_root: str, bundle: Path) -> str:
    """The command to copy and run: quoted, so a folder name never splits or runs."""
    return f"depictio ingest {shlex.quote(data_root)} --template {shlex.quote(str(bundle))}"


def watch_command(data_root: str, bundle: Path) -> str:
    """The command that keeps a project fed as files land: re-ingests on change."""
    return f"depictio watch {shlex.quote(data_root)} --template {shlex.quote(str(bundle))}"


def _shown_path(project_file: Path, relative_to: Path | None) -> str:
    """The project file as a command shows it: relative to ``relative_to`` (the
    folder the builder was started from) when it lies under it, else absolute;
    quoted either way."""
    if relative_to is not None:
        try:
            return shlex.quote(str(project_file.resolve().relative_to(relative_to.resolve())))
        except (ValueError, OSError):
            pass
    return shlex.quote(str(project_file))


def project_ingest_command(project_file: Path, relative_to: Path | None = None) -> str:
    """Ingest a project file (its locations are real, no data root to name)."""
    return f"depictio ingest --project-config-path {_shown_path(project_file, relative_to)}"


def project_watch_command(project_file: Path, relative_to: Path | None = None) -> str:
    """Keep the project of a project file fed as files land."""
    return f"depictio watch --project-config-path {_shown_path(project_file, relative_to)}"


def write_text_file(out_dir: Path, filename: str, text: str, *, overwrite: bool = False) -> Path:
    """Write ``text`` to ``<out_dir>/<filename>``, creating the folder.

    An existing file is a 409 ``bundle_exists`` unless ``overwrite``, which
    keeps the previous one next to it as ``<filename>.bak``.
    """
    path = out_dir / filename
    if path.exists() and not overwrite:
        raise BuilderRefused(
            409, f"{path} already exists. Overwrite it to replace it.", "bundle_exists"
        )
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        if path.exists():
            shutil.copyfile(path, path.with_name(filename + ".bak"))
        path.write_text(text)
    except OSError as exc:
        raise BuilderRefused(
            500, f"Could not write {path}: {exc.strerror or exc}", "bundle_unwritable"
        ) from exc
    return path


def write_bundle(
    template: dict[str, Any], out_dir: Path, *, data_root: str, overwrite: bool = False
) -> dict[str, Any]:
    """Write ``template`` to ``<out_dir>/template.yaml`` (``--template`` reads it)."""
    text = template_yaml(template)
    path = write_text_file(out_dir, BUNDLE_FILE, text, overwrite=overwrite)
    return {
        "path": str(path),
        "yaml": text,
        "ingest_command": ingest_command(data_root, path),
        "watch_command": watch_command(data_root, path),
    }


def write_project(
    template: dict[str, Any],
    out_dir: Path,
    *,
    data_root: str,
    overwrite: bool = False,
    relative_to: Path | None = None,
) -> dict[str, Any]:
    """Write the project ``template`` stands for on ``data_root`` to ``<out_dir>/project.yaml``.

    Real locations, no ``template`` block: ``depictio ingest --project-config-path`` reads it.
    ``path`` is absolute; the commands name it relative to ``relative_to`` when it is under it.
    """
    text = project_yaml(build_project(template, data_root))
    path = write_text_file(out_dir, PROJECT_FILE, text, overwrite=overwrite)
    return {
        "path": str(path),
        "yaml": text,
        "ingest_command": project_ingest_command(path, relative_to),
        "watch_command": project_watch_command(path, relative_to),
    }


MAX_MANIFEST_BYTES = 2 * 1024 * 1024


def write_manifest(
    name: str, tsv: str, out_dir: Path, *, data_root: Path, overwrite: bool = False
) -> dict[str, Any]:
    """Write a generated track manifest as ``<out_dir>/<name>.tsv``.

    Only when ``out_dir`` lies inside the data root: the manifest is then a
    file of the root, and its uris (relative to the root) resolve as written.
    """
    if not re.search(r"[A-Za-z0-9]", name):
        raise BuilderRefused(422, "The manifest needs a name.", "manifest_name_invalid")
    stem = slug(name.removesuffix(".tsv"), 64)
    if len(tsv.encode()) > MAX_MANIFEST_BYTES:
        raise BuilderRefused(422, "The manifest is larger than 2 MB.", "manifest_too_large")
    root = data_root.resolve()
    try:
        relative_dir = out_dir.resolve().relative_to(root)
    except ValueError:
        raise BuilderRefused(
            409,
            f"The output folder {out_dir} is outside {root}: download the manifest and "
            "place it in the folder instead.",
            "manifest_outside_root",
        ) from None
    path = out_dir / f"{stem}.tsv"
    if path.exists() and not overwrite:
        raise BuilderRefused(
            409, f"{path} already exists. Overwrite it to replace it.", "manifest_exists"
        )
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(tsv)
    except OSError as exc:
        raise BuilderRefused(
            500, f"Could not write {path}: {exc.strerror or exc}", "manifest_unwritable"
        ) from exc
    return {"path": (relative_dir / path.name).as_posix()}
