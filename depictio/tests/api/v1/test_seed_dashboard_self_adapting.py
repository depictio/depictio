"""Seeded dashboards drop tiles bound to a collection their project does not hold.

The viralrecon seed has no `tracks` collection (the recipe drops it when there is
no data), yet `dashboard_variants.json` keeps its genome-browser tile with a static
dc_id, so the viewer asked for a collection that does not exist (HTTP 400).
`create_dashboard_from_json` now runs the same pruning as the YAML import.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from depictio.models.models.base import PyObjectId

REPO_ROOT = Path(__file__).resolve().parents[4]
SEEDS = REPO_ROOT / "depictio" / "projects" / "nf-core" / "viralrecon" / "3.0.0" / ".db_seeds"
VARIANTS_SEED = SEEDS / "dashboard_variants.json"
OVERVIEW_SEED = SEEDS / "dashboard_overview.json"
BROWSER = "var-browser"


def _project_without_tracks(seed_path: Path = VARIANTS_SEED) -> dict:
    """The viralrecon project as seeded: every collection of the variants tab but `tracks`.

    Its collections are optional (template-derived) and nothing is ingested yet when
    the seed runs: they must stay, whatever the delta tables say.
    """
    seed = json.loads(seed_path.read_text())
    tags = {
        tag
        for c in seed["stored_metadata"]
        for tag in (
            c.get("data_collection_tag"),
            *(v.get("dc") for v in (c.get("values") or {}).values()),
        )
        if tag and tag != "tracks"
    }
    return {
        "workflows": [
            {
                "data_collections": [
                    {
                        "data_collection_tag": tag,
                        "optional": True,
                        "config": {"type": "table"},
                    }
                    for tag in sorted(tags)
                ]
            }
        ]
    }


async def _seed(project: dict | None, seed_path: Path = VARIANTS_SEED) -> dict:
    from depictio.api.v1 import db_init

    admin_user = MagicMock()
    admin_user.id = PyObjectId()
    admin_user.email = "admin@example.com"

    dashboards = MagicMock()
    dashboards.find_one.return_value = None  # force the create branch
    projects = MagicMock()
    projects.find_one.return_value = project
    captured: dict = {}

    async def fake_save_dashboard(dashboard_id, data, current_user):  # noqa: ANN001
        captured["data"] = data
        return {"success": True}

    with (
        patch("depictio.api.v1.db.dashboards_collection", dashboards),
        patch(
            "depictio.api.v1.endpoints.dashboards_endpoints.routes.projects_collection", projects
        ),
        # Seeding runs before any ingestion: no delta table exists yet.
        patch(
            "depictio.api.v1.db.deltatables_collection",
            MagicMock(find_one=MagicMock(return_value=None)),
        ),
        # Nor has any MultiQC report been parsed: an unknown record keeps the tile.
        patch(
            "depictio.api.v1.endpoints.dashboards_endpoints.routes._parsed_multiqc_report",
            return_value=(None, None, True),
        ),
        patch.object(db_init, "save_dashboard", side_effect=fake_save_dashboard),
    ):
        await db_init.create_dashboard_from_json(admin_user, str(seed_path), static_dc_id="")
    return captured["data"].model_dump()


@pytest.mark.asyncio
async def test_seed_drops_the_genome_browser_when_the_project_has_no_tracks() -> None:
    seeded = json.loads(VARIANTS_SEED.read_text())
    assert any(c["index"] == BROWSER for c in seeded["stored_metadata"])

    data = await _seed(_project_without_tracks())

    indices = [c["index"] for c in data["stored_metadata"]]
    assert BROWSER not in indices
    assert [i["i"] for i in data["right_panel_layout_data"] if i["i"] == f"box-{BROWSER}"] == []
    # Everything else the project backs is still there.
    assert len(indices) == len(seeded["stored_metadata"]) - 1
    assert "var-table" in indices and "var-oncoplot" in indices


@pytest.mark.asyncio
async def test_seed_keeps_every_tile_when_the_project_is_unknown() -> None:
    # No project document (empty dc_meta): nothing may be pruned on its account.
    data = await _seed(None)

    assert BROWSER in [c["index"] for c in data["stored_metadata"]]


@pytest.mark.asyncio
async def test_seed_keeps_a_text_tile_whose_values_name_collections_of_the_project() -> None:
    # The Overview's "findings" tile cites collections no card of the tab uses. Nothing
    # is ingested at seed time, so they must not read as empty and drop the tile.
    seeded = json.loads(OVERVIEW_SEED.read_text())

    data = await _seed(_project_without_tracks(OVERVIEW_SEED), OVERVIEW_SEED)

    assert len(data["stored_metadata"]) == len(seeded["stored_metadata"])
    findings = next(c for c in data["stored_metadata"] if c["index"] == "ov-findings")
    assert findings["values"]["n_mis"]["dc_id"] is not None


# ---------------------------------------------------------------------------
# Every bundled seed keeps its tiles, bar the ones the project cannot back
# ---------------------------------------------------------------------------


def _reference_project_doc(dataset: str) -> dict:
    """The project document `create_reference_project` stores, minus the database.

    Same resolution as the seeding path: the template (or project.yaml), then the
    static ids. Joins stay as declared: their result collections only appear once
    the background processor has run them, after the dashboards are seeded.
    """
    from depictio.api.v1 import db_init_reference_datasets as ref

    rel_path = ref.ReferenceDatasetRegistry.resolve_dataset_rel_path(dataset)
    project_dir = REPO_ROOT / "depictio" / "projects" / rel_path
    template_path, project_yaml = project_dir / "template.yaml", project_dir / "project.yaml"
    if template_path.exists():
        config = ref.ReferenceDatasetRegistry.resolve_template_for_init(
            ref.get_config(str(template_path)), str(project_dir)
        )
    else:
        config = ref._relocate_container_paths(ref.get_config(str(project_yaml)))
    config = ref.ReferenceDatasetRegistry.inject_static_ids(config, dataset)
    return {"_id": config["id"], **config}


def _bundled_seeds() -> list[tuple[str, Path]]:
    from depictio.api.v1.db_init_reference_datasets import STATIC_IDS, ReferenceDatasetRegistry

    out = []
    for dataset in ReferenceDatasetRegistry.DATASET_PATHS:
        if dataset not in STATIC_IDS:
            continue
        rel_path = ReferenceDatasetRegistry.resolve_dataset_rel_path(dataset)
        seeds = REPO_ROOT / "depictio" / "projects" / rel_path / ".db_seeds"
        out += [(dataset, p) for p in sorted(seeds.glob("dashboard*.json"))]
    return out


# The one tile a bundled project cannot back: viralrecon's genome browser, whose
# `tracks` collection the recipe drops when there is no data.
EXPECTED_DROPS = {("viralrecon", "dashboard_variants.json"): {BROWSER}}


@pytest.mark.asyncio
@pytest.mark.parametrize("dataset,seed_path", _bundled_seeds(), ids=lambda v: getattr(v, "name", v))
async def test_bundled_seed_keeps_every_tile_the_project_backs(
    dataset: str, seed_path: Path
) -> None:
    seeded = json.loads(seed_path.read_text())
    project = _reference_project_doc(dataset)
    assert seeded["project_id"]["$oid"] == str(project["_id"])

    data = await _seed(project, seed_path)

    kept = {c["index"] for c in data["stored_metadata"]}
    expected_drops = EXPECTED_DROPS.get((dataset, seed_path.name), set())
    assert {c["index"] for c in seeded["stored_metadata"]} - kept == expected_drops


@pytest.mark.asyncio
async def test_penguins_seed_reads_its_join_result_before_the_join_has_run() -> None:
    # Every penguins tile reads `joined_penguins_complete`, a collection the join
    # creates after the dashboards are seeded. It is declared by the project's join.
    seed_path = SEEDS.parents[3] / "init" / "penguins" / ".db_seeds" / "dashboard.json"
    seeded = json.loads(seed_path.read_text())
    project = _reference_project_doc("penguins")
    assert "joined_penguins_complete" not in {
        dc["data_collection_tag"] for wf in project["workflows"] for dc in wf["data_collections"]
    }

    data = await _seed(project, seed_path)

    assert len(data["stored_metadata"]) == len(seeded["stored_metadata"]) > 10
