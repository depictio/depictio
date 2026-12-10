"""Every ``{{param:KEY}}`` a template dashboard prints names a key its run records.

A text tile's ``{{param:KEY}}`` reads the run's recorded provenance
(``template_origin.run_provenance``). A key the run does not hold prints a dash,
silently: ampliseq 3.1.0 shipped ``{{param:FW_primer}}`` for months after the
pipeline renamed it ``primer_fwd``, and nothing failed.

For each ``<pipeline>/<version>`` that ships a ``pipeline_info/params.json``,
this collects the provenance the way the ingest does (``collect_run_provenance``
with the template's own ``provenance:`` spec, so ``exclude_keys`` and the
dotted flattening of nested keys apply) and checks each placeholder against it.

What it deliberately does not check:

* a template without ``pipeline_info/params.json``: there is nothing to compare
  with (its placeholders are listed by the skip reason, one test per template);
* the literal ``{{param:...}}``, prose in a docstring or an example, not a key;
* software versions: ``collect_run_provenance`` also reads them
  (``software_versions.yml``) and the viewer falls back to them when no
  parameter has the key, so such a key passes. It is not required either way;
* ``KNOWN_UNSET_PARAMS``: keys that are real pipeline parameters with no
  default, left out of ``params.json`` when the run did not set them.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from depictio.cli.cli.utils.templates import collect_run_provenance
from depictio.models.components.lite import TEXT_PARAM_PLACEHOLDER, text_placeholders
from depictio.models.models.templates import ProvenanceSpec

NF_CORE_DIR = Path(__file__).resolve().parents[2] / "projects" / "nf-core"

# Prose, not a key: the literal ellipsis some templates carry in a doc comment.
PROSE_PLACEHOLDERS = frozenset({"..."})

# Real pipeline parameters (checked against the pipeline's nextflow_schema.json)
# that default to null, so a run that does not set them has no entry in
# params.json. The tile that prints one only exists on the route that sets it.
# Each entry must stay absent from the template's params.json: the test below
# fails when it appears, so the exemption cannot outlive its reason.
KNOWN_UNSET_PARAMS: dict[str, dict[str, str]] = {
    "ampliseq/3.1.0": {
        "sintax_ref_taxonomy": (
            "schema param (default null); the shipped run took the QIIME2 route and "
            "set dada_ref_taxonomy only. The SINTAX line of the overview steps prints "
            "it, and goes with sintax_rel_abundance (skip_qiime route)."
        ),
    },
}


def _template_ids() -> list[str]:
    return sorted(
        f"{p.parents[1].name}/{p.parent.name}" for p in NF_CORE_DIR.glob("*/*/template.yaml")
    )


def _strings(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


def _placeholder_keys(template_dir: Path) -> dict[str, list[str]]:
    """``{{param:KEY}}`` keys by the dashboard file(s) that print them."""
    found: dict[str, list[str]] = {}
    for path in sorted((template_dir / "dashboards").glob("**/*.yaml")):
        for text in _strings(yaml.safe_load(path.read_text())):
            for content in text_placeholders(text):
                if not TEXT_PARAM_PLACEHOLDER.match(content):
                    continue
                key = content.split(":", 1)[1]
                if key in PROSE_PLACEHOLDERS:
                    continue
                files = found.setdefault(key, [])
                if path.name not in files:
                    files.append(path.name)
    return found


def _run_keys(template_dir: Path) -> set[str]:
    """The keys the ingest records for the shipped run, as the viewer reads them."""
    template = yaml.safe_load((template_dir / "template.yaml").read_text())
    provenance = (template.get("template") or {}).get("provenance")
    spec = ProvenanceSpec.model_validate(provenance) if provenance else None
    entries, _files = collect_run_provenance(template_dir, spec)
    return {entry.key for entry in entries}


@pytest.mark.parametrize("template_id", _template_ids())
def test_param_placeholders_exist_in_run_params(template_id: str) -> None:
    template_dir = NF_CORE_DIR / template_id
    if not list((template_dir / "pipeline_info").glob("params*.json")):
        pytest.skip(f"{template_id} ships no pipeline_info/params.json: nothing to check against")

    used = _placeholder_keys(template_dir)
    available = _run_keys(template_dir)
    known_unset = KNOWN_UNSET_PARAMS.get(template_id, {})

    stale = sorted(key for key in known_unset if key in available)
    assert not stale, (
        f"{template_id}: {stale} now appear in params.json, drop them from KNOWN_UNSET_PARAMS"
    )

    missing = {k: files for k, files in used.items() if k not in available and k not in known_unset}
    assert not missing, (
        f"{template_id}: {{{{param:KEY}}}} names a key the run's params.json does not hold "
        f"(the viewer prints a dash): {missing}. Use a key of pipeline_info/params.json; if it is "
        "a real parameter the shipped run left unset, add it to KNOWN_UNSET_PARAMS with the reason."
    )
