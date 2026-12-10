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
