"""Invariants on bundled reference-dataset seed dashboards.

Every `dc_id` baked into a `.db_seeds/dashboard_*.json` must resolve to a
static ID declared in
`depictio.api.v1.db_init_reference_datasets.STATIC_IDS[project][data_collections]`
— otherwise the dashboard 404s at render time on every fresh deploy (the
auto-generated IDs from the source-of-truth instance don't reproduce).

This test fired because viralrecon's seeds shipped with 46 auto-generated
ObjectIds (prefix `6a0e2739...`) instead of the static `746b0f...` IDs. See
`depictio/projects/nf-core/viralrecon/3.0.0/remap_seeds_to_static_ids.py`
for the one-shot remap.

The same invariant covers ampliseq (already compliant) and any future
reference project bundled under `depictio/projects/nf-core/`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from depictio.api.v1.db_init_reference_datasets import (
    STATIC_IDS,
    ReferenceDatasetRegistry,
)

REPO_ROOT = Path(__file__).resolve().parents[4]


def _seed_files() -> list[tuple[str, Path]]:
    """Discover the `.db_seeds/dashboard_*.json` that init actually loads.

    Only walks the directory `resolve_dataset_rel_path(project)` points at (the
    highest template version for versioned projects) — legacy template versions
    sitting next to the active one (e.g. ampliseq/2.14.0/) are intentionally
    skipped because db_init never reads them.
    """
    out: list[tuple[str, Path]] = []
    for project_key in ReferenceDatasetRegistry.DATASET_PATHS:
        if project_key not in STATIC_IDS:
            continue
        rel_path = ReferenceDatasetRegistry.resolve_dataset_rel_path(project_key)
        seeds_dir = REPO_ROOT / "depictio" / "projects" / rel_path / ".db_seeds"
        if not seeds_dir.is_dir():
            continue
        for seed in sorted(seeds_dir.glob("dashboard_*.json")):
            out.append((project_key, seed))
    return out


@pytest.mark.parametrize(
    "project_key,seed_path",
    _seed_files(),
    ids=lambda v: v.name if isinstance(v, Path) else str(v),
)
def test_seed_dc_ids_are_static(project_key: str, seed_path: Path) -> None:
    """Every dc_id in a seed dashboard must be a known static DC ID for that project."""
    dc_tag_to_id = STATIC_IDS[project_key].get("data_collections", {})
    valid_ids = set(dc_tag_to_id.values())

    doc = json.loads(seed_path.read_text())
    offenders: list[str] = []

    for component in doc.get("stored_metadata", []) or []:
        label = component.get("title") or component.get("index") or "<no label>"
        # A text tile's live values each bind a DC of their own.
        bindings = [(component.get("dc_id"), component.get("data_collection_tag"), label)]
        bindings += [
            (spec.get("dc_id"), spec.get("dc"), f"{label} values.{name}")
            for name, spec in (component.get("values") or {}).items()
            if isinstance(spec, dict)
        ]
        for dc_id, tag, where in bindings:
            if dc_id is None:
                # Text tiles + similar UI-only components don't bind to a DC.
                continue
            # dc_id can serialise as either a bare string or `{"$oid": "..."}`.
            oid = dc_id.get("$oid") if isinstance(dc_id, dict) else str(dc_id)
            if oid not in valid_ids:
                offenders.append(f"dc_id={oid} tag={tag or '<no tag>'} component={where!r}")

    assert not offenders, (
        f"{seed_path.relative_to(REPO_ROOT)} references DC IDs that aren't in "
        f"STATIC_IDS[{project_key!r}].data_collections — fresh deploys will 404 "
        f"on these components.\n  " + "\n  ".join(offenders)
    )


def _shipped_versions(pipeline_dir: Path) -> list[str]:
    return sorted(
        (
            d.name
            for d in pipeline_dir.iterdir()
            if d.is_dir() and d.name[0].isdigit() and (d / "template.yaml").is_file()
        ),
        key=lambda v: tuple(int(p) for p in v.split(".")),
    )


def test_versioned_dataset_paths_resolve_to_latest_template() -> None:
    """Unpinned nf-core dataset paths are version-less; seeding must resolve the
    highest shipped template version so a new template drop is picked up
    automatically (viralrecon stands for them: ampliseq is pinned, see below)."""
    viralrecon = ReferenceDatasetRegistry.resolve_dataset_rel_path("viralrecon")
    assert viralrecon.startswith(str(Path("nf-core") / "viralrecon"))
    assert "viralrecon" not in ReferenceDatasetRegistry.SEED_TEMPLATE_VERSION_PINS
    template_dir = REPO_ROOT / "depictio" / "projects" / viralrecon
    assert (template_dir / "template.yaml").is_file()
    # Highest version wins: no shipped sibling version may sort above it.
    assert template_dir.name == _shipped_versions(template_dir.parent)[-1]
    # A version drop is only complete with its seeds: since seeding follows the
    # newest version automatically, a template.yaml landing without .db_seeds
    # would silently seed zero dashboards on fresh deployments.
    assert list((template_dir / ".db_seeds").glob("dashboard_*.json")), (
        f"{viralrecon} has no .db_seeds/dashboard_*.json — regenerate seeds before "
        "shipping a new template version (see CLAUDE.md: Dashboard YAML ↔ JSON Seeds)"
    )
    # Unversioned datasets pass through untouched.
    assert ReferenceDatasetRegistry.resolve_dataset_rel_path("iris") == str(Path("init") / "iris")
    assert ReferenceDatasetRegistry.resolve_dataset_rel_path("penguins") == str(
        Path("init") / "penguins"
    )


def test_ampliseq_seed_is_pinned_below_the_latest_template() -> None:
    """The ampliseq seed stays on 2.18.0 (the version of the workshop and
    showcase run data) although a higher template version is shipped. Drop the
    pin once the 3.1.0 seeds are regenerated and a real 3.1.0 run is ingested."""
    assert ReferenceDatasetRegistry.SEED_TEMPLATE_VERSION_PINS == {"ampliseq": "2.18.0"}
    ampliseq_dir = REPO_ROOT / "depictio" / "projects" / "nf-core" / "ampliseq"
    assert _shipped_versions(ampliseq_dir)[-1] != "2.18.0", (
        "no template version above the pin is shipped any more: the pin is moot"
    )
    assert ReferenceDatasetRegistry.resolve_dataset_rel_path("ampliseq") == str(
        Path("nf-core") / "ampliseq" / "2.18.0"
    )


def test_seed_pin_does_not_change_template_resolution_for_users() -> None:
    """The pin is read by `resolve_dataset_rel_path` only. The CLI/API/UI template
    resolution (`latest` and the catalog) still sees every shipped version, and an
    explicit `nf-core/ampliseq/2.18.0` stays resolvable."""
    from depictio.api.v1.endpoints.projects_endpoints.templates_catalog import (
        list_templates_catalog,
    )
    from depictio.cli.cli.utils.templates import (
        _resolve_template_id_in,
        latest_template_version,
        locate_template,
    )

    ampliseq_dir = REPO_ROOT / "depictio" / "projects" / "nf-core" / "ampliseq"
    highest = _shipped_versions(ampliseq_dir)[-1]
    assert latest_template_version(ampliseq_dir) == highest
    root = REPO_ROOT / "depictio" / "projects"
    assert _resolve_template_id_in(root, "nf-core/ampliseq/latest") == f"nf-core/ampliseq/{highest}"
    assert _resolve_template_id_in(root, "nf-core/ampliseq/2.18.0") == "nf-core/ampliseq/2.18.0"
    assert locate_template("nf-core/ampliseq/2.18.0").parent.name == "2.18.0"
    ids = {t.template_id for t in list_templates_catalog().templates}
    assert {f"nf-core/ampliseq/{v}" for v in _shipped_versions(ampliseq_dir)} <= ids


def test_ampliseq_seed_dc_ids_match_the_seeded_template() -> None:
    """Each `dc_id` of the seeded `.db_seeds` is a data collection the seeded
    template.yaml declares (by tag, through STATIC_IDS), and the overview seed
    carries the static dashboard id of the ampliseq project."""
    import yaml

    rel_path = ReferenceDatasetRegistry.resolve_dataset_rel_path("ampliseq")
    version_dir = REPO_ROOT / "depictio" / "projects" / rel_path
    template = yaml.safe_load((version_dir / "template.yaml").read_text())
    template_tags = {
        dc["data_collection_tag"]
        for workflow in template["workflows"]
        for dc in workflow["data_collections"]
    }
    id_to_tag = {oid: tag for tag, oid in STATIC_IDS["ampliseq"]["data_collections"].items()}

    def dc_ids(node: object) -> set[str]:
        found: set[str] = set()
        if isinstance(node, dict):
            raw = node.get("dc_id")
            if raw:
                found.add(raw.get("$oid") if isinstance(raw, dict) else str(raw))
            for value in node.values():
                found |= dc_ids(value)
        elif isinstance(node, list):
            for value in node:
                found |= dc_ids(value)
        return found

    seeds = sorted((version_dir / ".db_seeds").glob("dashboard_*.json"))
    assert seeds
    offenders: list[str] = []
    for seed in seeds:
        for oid in dc_ids(json.loads(seed.read_text())):
            tag = id_to_tag.get(oid)
            if tag not in template_tags:
                offenders.append(f"{seed.name}: dc_id={oid} tag={tag}")
    assert not offenders, "\n".join(offenders)

    overview = json.loads((version_dir / ".db_seeds" / "dashboard_overview.json").read_text())
    assert (
        overview["dashboard_id"]["$oid"]
        == STATIC_IDS["ampliseq"]["dashboards"]["ampliseq_overview"]
    )
    assert (
        STATIC_IDS["ampliseq"]["dashboards"]["ampliseq_overview"]
        == STATIC_IDS["ampliseq"]["project"]
    )
