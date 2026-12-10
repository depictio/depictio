import json
import os
import secrets
from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from fastapi import HTTPException

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import format_pydantic, logger
from depictio.api.v1.endpoints.dashboards_endpoints.routes import (
    _filter_unresolved_components,
    dcs_being_ingested,
    save_dashboard,
)
from depictio.api.v1.endpoints.projects_endpoints.utils import _helper_create_project_beanie
from depictio.api.v1.endpoints.user_endpoints.agent_config_utils import (
    _generate_agent_config,
    export_agent_config,
)
from depictio.api.v1.endpoints.user_endpoints.core_functions import (
    _create_user_in_db,
    _default_admin,
)
from depictio.api.v1.endpoints.user_endpoints.token_utils import create_default_token
from depictio.api.v1.endpoints.user_endpoints.utils import (
    _ensure_mongodb_connection,
    create_group_helper_beanie,
)
from depictio.models.models.base import PyObjectId
from depictio.models.models.dashboards import DashboardData
from depictio.models.models.projects import ProjectBeanie
from depictio.models.models.users import GroupBeanie, Permission, TokenBeanie, UserBase, UserBeanie
from depictio.models.utils import get_config

# Static ObjectIds preserved from the legacy initial_users.yaml. ~30 reference
# dashboard seed JSONs hard-code the admin user id as the permissions owner, so
# we keep these stable across deployments. The IDs are non-secret stable
# identifiers; the credentials they used to ship with are no longer stored on
# disk and now come from DEPICTIO_BOOTSTRAP_* env vars (see AuthBootstrapConfig).
_ADMIN_USER_STATIC_ID = "67658ba033c8b59ad489d7c7"
_TEST_USER_STATIC_ID = "67658ba033c8b59ad489d7c8"
_ADMIN_GROUP_STATIC_ID = "67658ba033c8b59ad489d7c9"
_USERS_GROUP_STATIC_ID = "67658ba033c8b59ad489d7d0"


async def create_initial_project_legacy(
    admin_user: UserBeanie, token_payload: dict | None
) -> dict | None:
    """Create initial demo project with static IDs for K8s consistency."""
    project_yaml_path = os.path.join(
        os.path.dirname(__file__), "..", "..", "projects", "init", "iris", "project.yaml"
    )
    project_config = get_config(project_yaml_path)
    project_config["yaml_config_path"] = project_yaml_path

    # CRITICAL: Force static IDs to ensure consistency across K8s instances
    # The YAML may be modified by init containers, so we hardcode the expected IDs
    STATIC_PROJECT_ID = "646b0f3c1e4a2d7f8e5b8c9a"
    STATIC_WORKFLOW_ID = "646b0f3c1e4a2d7f8e5b8c9b"
    STATIC_DC_ID = "646b0f3c1e4a2d7f8e5b8c9c"

    logger.info(
        f"Forcing static IDs for iris demo project: Project={STATIC_PROJECT_ID}, "
        f"Workflow={STATIC_WORKFLOW_ID}, DataCollection={STATIC_DC_ID}"
    )

    project_config["id"] = STATIC_PROJECT_ID
    if project_config.get("workflows") and len(project_config["workflows"]) > 0:
        project_config["workflows"][0]["id"] = STATIC_WORKFLOW_ID
        if (
            project_config["workflows"][0].get("data_collections")
            and len(project_config["workflows"][0]["data_collections"]) > 0
        ):
            project_config["workflows"][0]["data_collections"][0]["id"] = STATIC_DC_ID

    project_config["permissions"] = {
        "owners": [
            UserBase(
                id=admin_user.id,  # type: ignore[invalid-argument-type]
                email=admin_user.email,
                is_admin=True,
            )
        ],
        "editors": [],
        "viewers": [],
    }

    # IMPORTANT: Save the original IDs from YAML before Pydantic processing
    # This ensures static IDs are preserved across multiple K8s instances
    original_project_id = project_config.get("id")
    original_workflow_ids = {}
    original_dc_ids = {}

    for wf_idx, workflow in enumerate(project_config.get("workflows", [])):
        wf_id = workflow.get("id")
        if wf_id:
            original_workflow_ids[wf_idx] = wf_id

        for dc_idx, dc in enumerate(workflow.get("data_collections", [])):
            dc_id = dc.get("id")
            if dc_id:
                original_dc_ids[(wf_idx, dc_idx)] = dc_id

    logger.debug(
        f"Original IDs from YAML - Project: {original_project_id}, "
        f"Workflows: {original_workflow_ids}, DataCollections: {original_dc_ids}"
    )

    # Package original IDs in a structured format for passing to helper function
    workflows_dict: dict[int, dict[str, Any]] = {}
    for wf_idx, wf_id in original_workflow_ids.items():
        workflows_dict[wf_idx] = {
            "id": wf_id,
            "data_collections": {},
        }
    for (wf_idx, dc_idx), dc_id in original_dc_ids.items():
        if wf_idx not in workflows_dict:
            workflows_dict[wf_idx] = {"id": None, "data_collections": {}}
        workflows_dict[wf_idx]["data_collections"][dc_idx] = dc_id
    original_ids: dict[str, Any] = {
        "project": original_project_id,
        "workflows": workflows_dict,
    }
    logger.debug(f"Project config: {project_config}")
    project = ProjectBeanie(**project_config)  # type: ignore[missing-argument]

    # DEFENSIVE: Restore original IDs if they were lost during Pydantic instantiation
    if original_project_id and str(project.id) != original_project_id:
        logger.warning(
            f"Project ID changed from {original_project_id} to {project.id}, restoring original"
        )
        project.id = PyObjectId(original_project_id)

    for wf_idx, workflow in enumerate(project.workflows):
        if wf_idx in original_workflow_ids:
            original_wf_id = original_workflow_ids[wf_idx]
            if str(workflow.id) != original_wf_id:
                logger.warning(
                    f"Workflow[{wf_idx}] ID changed from {original_wf_id} to {workflow.id}, "
                    f"restoring original"
                )
                workflow.id = PyObjectId(original_wf_id)

        for dc_idx, dc in enumerate(workflow.data_collections):
            key = (wf_idx, dc_idx)
            if key in original_dc_ids:
                original_dc_id = original_dc_ids[key]
                if str(dc.id) != original_dc_id:
                    logger.warning(
                        f"DataCollection[{wf_idx},{dc_idx}] ID changed from {original_dc_id} "
                        f"to {dc.id}, restoring original"
                    )
                    dc.id = PyObjectId(original_dc_id)

    logger.debug(f"Project object after ID restoration: {format_pydantic(project)}")
    token = TokenBeanie(**token_payload["token"])  # type: ignore[missing-argument]
    # SECURITY: log only token metadata — the token document holds secrets.
    logger.debug(f"Token id: {token.id}, name: {token.name}")

    try:
        payload = await _helper_create_project_beanie(project, original_ids=original_ids)

        logger.debug(f"Project creation payload: {payload}")
        if payload["success"]:
            project_name = (
                payload["project"].name if hasattr(payload["project"], "name") else "unknown"
            )
            logger.info(f"Project created successfully: {project_name}")
            return {
                "success": True,
                "project": payload["project"],
                "message": "Project created successfully",
            }
    except HTTPException as e:
        logger.error(f"Error creating project: {e}")
        return {
            "success": False,
            "message": f"Error creating project: {e}",
        }


def _dataset_of_dashboard(name: str) -> str:
    """Map a reference dashboard name to its parent dataset (for seed filtering).

    Dashboard names are consistently prefixed by their dataset, e.g.
    ``ampliseq_multiqc`` → ``ampliseq``, ``advanced_viz_volcano`` →
    ``advanced_viz_showcase``, ``viralrecon_variants`` → ``viralrecon``.

    Every arm is a prefix match, including iris/penguins: their child tabs
    (``iris_petal``, ``penguins_island_season``) are dashboards in their own
    right, and an equality test mapped them to themselves — so
    ``DEPICTIO_SEED_PROJECTS=iris`` silently dropped the tab it was asked for.
    """
    if name.startswith("iris"):
        return "iris"
    if name.startswith("penguins"):
        return "penguins"
    if name.startswith("ampliseq"):
        return "ampliseq"
    if name.startswith("advanced_viz"):
        return "advanced_viz_showcase"
    if name.startswith("viralrecon"):
        return "viralrecon"
    if name.startswith("catalog_conformance"):
        return "catalog_conformance"
    if name.startswith("genome_tracks"):
        return "genome_tracks_examples"
    return name


async def create_initial_dashboards(
    admin_user: UserBeanie, only: set[str] | None = None, extra: set[str] | None = None
) -> list[dict | None]:
    """Create all initial demo dashboards for reference datasets.

    Args:
        admin_user: Admin user to set as dashboard owner
        only: Optional allowlist of dataset names (from DEPICTIO_SEED_PROJECTS).
            ``None`` creates dashboards for all datasets.
        extra: Optional dataset names to include on top of the allowlist (from
            DEPICTIO_SEED_EXTRA_PROJECTS).

    Returns:
        List of dashboard creation responses
    """
    from depictio.api.v1.db_init_reference_datasets import STATIC_IDS, ReferenceDatasetRegistry

    projects_base = os.path.join(os.path.dirname(__file__), "..", "..", "projects")

    def rel_path(name: str) -> str:
        try:
            return ReferenceDatasetRegistry.resolve_dataset_rel_path(name)
        except FileNotFoundError:
            # Left out of the installed package (the published wheel ships iris
            # and penguins only). Its dashboard JSONs are missing too, and
            # create_dashboard_from_json skips a JSON that does not exist.
            return ReferenceDatasetRegistry.DATASET_PATHS[name]

    # Resolve each dataset's (possibly versioned) path once — dashboards_config
    # below references the same dataset up to 23 times (advanced_viz_showcase).
    rel_paths = {
        name: rel_path(name)
        for name in (
            "iris",
            "penguins",
            "ampliseq",
            "advanced_viz_showcase",
            "viralrecon",
            "catalog_conformance",
            "genome_tracks_examples",
        )
    }

    dashboards_config = [
        {
            "name": "iris",
            "json_path": os.path.join(
                projects_base,
                rel_paths["iris"],
                ".db_seeds",
                "dashboard.json",
            ),
            "static_dc_id": STATIC_IDS["iris"]["data_collections"]["iris_table"],
        },
        {
            # Child tab of the iris overview (parent_dashboard_id is pinned in
            # the JSON). Showcases persistent cross-tab sections: the overview
            # marks its "Variety" filter section and "Raw Data" grid section
            # persistent, and this tab receives both through the fan-out.
            "name": "iris_petal",
            "json_path": os.path.join(
                projects_base,
                ReferenceDatasetRegistry.DATASET_PATHS["iris"],
                ".db_seeds",
                "dashboard_petal.json",
            ),
            "static_dc_id": STATIC_IDS["iris"]["data_collections"]["iris_table"],
        },
        {
            "name": "penguins",
            "json_path": os.path.join(
                projects_base,
                rel_paths["penguins"],
                ".db_seeds",
                "dashboard.json",
            ),
            "static_dc_id": STATIC_IDS["penguins"]["data_collections"]["penguins_complete"],
        },
        {
            # Child tab of the penguins overview. It is what makes that
            # dashboard's persistent sections observable at all: `persistent`
            # is a documented no-op while a family has only one tab.
            "name": "penguins_island_season",
            "json_path": os.path.join(
                projects_base,
                ReferenceDatasetRegistry.DATASET_PATHS["penguins"],
                ".db_seeds",
                "dashboard_island_season.json",
            ),
            "static_dc_id": STATIC_IDS["penguins"]["data_collections"]["penguins_complete"],
        },
        {
            # The family's main tab: the synthetic Overview. Listed first so the
            # child tabs below find their parent already imported.
            "name": "ampliseq_overview",
            "json_path": os.path.join(
                projects_base,
                rel_paths["ampliseq"],
                ".db_seeds",
                "dashboard_overview.json",
            ),
            # Use None for multi-DC dashboards to preserve DC IDs from JSON file
            "static_dc_id": None,
        },
        {
            "name": "ampliseq_multiqc",
            "json_path": os.path.join(
                projects_base,
                rel_paths["ampliseq"],
                ".db_seeds",
                "dashboard_multiqc.json",
            ),
            "static_dc_id": None,
        },
        {
            "name": "ampliseq_alpha_diversity",
            "json_path": os.path.join(
                projects_base,
                rel_paths["ampliseq"],
                ".db_seeds",
                "dashboard_alpha_diversity.json",
            ),
            "static_dc_id": None,
        },
        {
            "name": "ampliseq_community",
            "json_path": os.path.join(
                projects_base,
                rel_paths["ampliseq"],
                ".db_seeds",
                "dashboard_community.json",
            ),
            # Child tab dashboard - preserve DC IDs from JSON file
            "static_dc_id": None,
        },
        {
            "name": "ampliseq_differential",
            "json_path": os.path.join(
                projects_base,
                rel_paths["ampliseq"],
                ".db_seeds",
                "dashboard_differential.json",
            ),
            "static_dc_id": None,
        },
        {
            "name": "ampliseq_ordination",
            "json_path": os.path.join(
                projects_base,
                rel_paths["ampliseq"],
                ".db_seeds",
                "dashboard_ordination.json",
            ),
            # Funnel tab 2: Ordination & Clustering. Embedding PCoA +
            # Complex Heatmap (clustered taxonomy) sit here. The legacy
            # "Advanced viz (MVP)" tab has been dissolved — volcano +
            # stacked_taxonomy tiles moved to differential / community.
            "static_dc_id": None,
        },
        {
            "name": "ampliseq_phylogeny",
            "json_path": os.path.join(
                projects_base,
                rel_paths["ampliseq"],
                ".db_seeds",
                "dashboard_phylogeny.json",
            ),
            "static_dc_id": None,
        },
        # The two demo tabs the reference project adds on top of the nf-core
        # template (build_reference_dashboard.py). They bind the coordinates,
        # sampling date and CTD readings only this dataset's metadata carries,
        # so a real `depictio ingest --template` never receives them.
        {
            "name": "ampliseq_sampling_campaign",
            "json_path": os.path.join(
                projects_base,
                rel_paths["ampliseq"],
                ".db_seeds",
                "dashboard_sampling_campaign.json",
            ),
            "static_dc_id": None,
        },
        {
            "name": "ampliseq_environment",
            "json_path": os.path.join(
                projects_base,
                rel_paths["ampliseq"],
                ".db_seeds",
                "dashboard_environment.json",
            ),
            "static_dc_id": None,
        },
        # Standalone advanced-viz showcase project: five tabs (overview +
        # one per viz_kind) backed by synthetic TSV fixtures. Decoupled from
        # any real pipeline so the demo never breaks if upstream data shifts.
        *(
            {
                "name": f"advanced_viz_{slug}",
                "json_path": os.path.join(
                    projects_base,
                    rel_paths["advanced_viz_showcase"],
                    ".db_seeds",
                    f"dashboard_{slug}.json",
                ),
                "static_dc_id": None,
            }
            for slug in (
                "volcano",
                "manhattan",
                "stacked_taxonomy",
                "clustering_pca",
                "clustering_umap",
                "clustering_tsne",
                "clustering_pcoa",
                "phylogeny",
                "clustering_live",
                "rarefaction",
                "ancombc",
                "da_barplot",
                "complex_heatmap",
                "upset",
                "dotplot",
                "lollipop",
                "sunburst",
                "oncoplot",
                "coverage_track",
                "categorical_flow",
                "profile",
                "signal_matrix",
                "fusion_structure",
                "gene_arrow_track",
                "gsea_running_score",
                "sashimi",
                "scatter_xy",
                "genome_view",
                "contact_map",
                "knee_plot",
                "damage_profile",
                "group_compare",
                "transcript_structure",
                "cnv_profile",
                "genome_chord",
                "ideogram",
                "record_card",
                "parallel_coordinates",
                "ranked_distribution",
                "locus_section",
                "protein_structure",
                "protein_families",
                "protein_quality",
                "spatial_cells",
                "allele_grid",
                "pedigree",
                "ranked_table",
                "benchmark_pr",
                "benchmark_confusion",
                "benchmark_ci",
            )
        ),
        # Genome tracks showcase: Strand-seq (main tab) + SARS-CoV-2.
        *(
            {
                "name": f"genome_tracks_{slug}",
                "json_path": os.path.join(
                    projects_base,
                    rel_paths["genome_tracks_examples"],
                    ".db_seeds",
                    f"dashboard_{slug}.json",
                ),
                "static_dc_id": None,
            }
            for slug in ("strandseq", "sarscov2")
        ),
        # nf-core/viralrecon multi-tab dashboard. Seed JSONs are snapshotted
        # from a local CLI ingest of viralrecon test_illumina output — see
        # depictio/projects/nf-core/viralrecon/3.0.0/CLAUDE.md +
        # generate_seeds.sh. The recipe canonical DCs are required for these
        # to render; without local data files, scan-time DCs end up empty but
        # the dashboards still load (just with missing tiles).
        *(
            {
                "name": f"viralrecon_{slug}",
                "json_path": os.path.join(
                    projects_base,
                    rel_paths["viralrecon"],
                    ".db_seeds",
                    f"dashboard_{slug}.json",
                ),
                "static_dc_id": None,
            }
            # The Overview is the family's main tab: listed first so the child
            # tabs find their parent already imported.
            for slug in (
                "overview",
                "multiqc",
                "coverage_depth",
                "lineage_clustering",
                "variants",
                "gene",
                "sample",
                "sample_qc",
            )
        ),
        # Optional (DEPICTIO_SEED_EXTRA_PROJECTS) — filtered out below unless the
        # conformance project itself was seeded. Multi-DC, so DC ids come from
        # the JSON rather than being forced to one collection.
        {
            "name": "catalog_conformance_overview",
            "json_path": os.path.join(
                projects_base,
                rel_paths["catalog_conformance"],
                ".db_seeds",
                "dashboard.json",
            ),
            "static_dc_id": None,
        },
    ]

    # Optional datasets are opt-in in both directions: their dashboards are
    # skipped unless the project itself was seeded, or they would be created
    # pointing at a project that does not exist.
    from depictio.api.v1.db_init_reference_datasets import OPTIONAL_DATASETS

    dashboards_config = [
        cfg
        for cfg in dashboards_config
        if _dataset_of_dashboard(str(cfg["name"])) not in OPTIONAL_DATASETS
        or _dataset_of_dashboard(str(cfg["name"])) in (extra or set())
    ]

    if only is not None:
        allowed = only | (extra or set())
        dashboards_config = [
            cfg for cfg in dashboards_config if _dataset_of_dashboard(str(cfg["name"])) in allowed
        ]

    results = []
    for dashboard_config in dashboards_config:
        logger.info(f"Creating dashboard: {dashboard_config['name']}")
        result = await create_dashboard_from_json(
            admin_user=admin_user,
            dashboard_json_path=dashboard_config["json_path"],
            static_dc_id=dashboard_config["static_dc_id"],
        )
        results.append(result)

    return results


async def create_dashboard_from_json(
    admin_user: UserBeanie,
    dashboard_json_path: str,
    static_dc_id: str,
) -> dict | None:
    """Create dashboard from JSON file with static dc_ids for K8s consistency.

    Args:
        admin_user: Admin user to set as dashboard owner
        dashboard_json_path: Path to dashboard JSON file
        static_dc_id: Static data collection ID to use for all components

    Returns:
        Dashboard creation response or None
    """
    # Load the dashboard configuration from the JSON file
    from bson import json_util

    from depictio.api.v1.db import dashboards_collection

    if not os.path.exists(dashboard_json_path):
        logger.warning(f"Dashboard JSON not found: {dashboard_json_path}")
        return None

    dashboard_data = json.load(open(dashboard_json_path, "r"), object_hook=json_util.object_hook)
    logger.debug(f"Dashboard data: {dashboard_data}")
    _check = dashboards_collection.find_one({"_id": ObjectId(dashboard_data["_id"])})

    if static_dc_id:
        logger.info(f"Forcing static data collection ID in dashboard: {static_dc_id}")
    else:
        logger.info("Multi-DC dashboard: preserving DC IDs from JSON file")

    # If dashboard already exists, verify and fix dc_ids in existing dashboard
    if _check:
        logger.info("Dashboard already exists, verifying/fixing dc_ids...")

        needs_update = False
        update_fields: dict = {}

        # Visibility is project-driven and converged by
        # reconcile_dashboard_visibility() at the end of initialize_db, so no
        # per-dashboard is_public fix-up is needed here.

        # Only force static DC ID if specified (for single-DC dashboards like Iris)
        if static_dc_id:
            if "stored_metadata" in _check:
                for component in _check["stored_metadata"]:
                    # Check and fix top-level dc_id
                    if "dc_id" in component:
                        current_dc_id = str(component["dc_id"])
                        if current_dc_id != static_dc_id:
                            logger.warning(
                                f"Component {component.get('index', 'unknown')} has wrong dc_id: "
                                f"{current_dc_id}, fixing to {static_dc_id}"
                            )
                            component["dc_id"] = ObjectId(static_dc_id)
                            update_fields["stored_metadata"] = _check["stored_metadata"]
                            needs_update = True

                    # Check and fix nested dc_config._id
                    if "dc_config" in component and isinstance(component["dc_config"], dict):
                        if "_id" in component["dc_config"]:
                            current_config_id = str(component["dc_config"]["_id"])
                            if current_config_id != static_dc_id:
                                logger.warning(
                                    f"Component {component.get('index', 'unknown')} has wrong dc_config._id: "
                                    f"{current_config_id}, fixing to {static_dc_id}"
                                )
                                component["dc_config"]["_id"] = ObjectId(static_dc_id)
                                update_fields["stored_metadata"] = _check["stored_metadata"]
                                needs_update = True
        else:
            logger.info("Multi-DC dashboard: using DC IDs from JSON file")

        if needs_update:
            # Update dashboard in database
            result = dashboards_collection.update_one(
                {"_id": ObjectId(dashboard_data["_id"])},
                {"$set": update_fields},
            )
            logger.info(
                f"Updated existing dashboard "
                f"(matched: {result.matched_count}, modified: {result.modified_count})"
            )
        else:
            logger.info("Dashboard is already correct")

        return {
            "success": True,
            "message": "Dashboard verified/updated",
        }

    # Only force static DC ID if specified (for single-DC dashboards like Iris)
    if static_dc_id and "stored_metadata" in dashboard_data:
        for component in dashboard_data["stored_metadata"]:
            # Force top-level dc_id
            # Note: json_util.object_hook converts {"$oid": "..."} to ObjectId objects
            if "dc_id" in component:
                current_dc_id = str(component.get("dc_id", ""))
                if current_dc_id != static_dc_id:
                    logger.debug(
                        f"Updating component {component.get('index', 'unknown')} dc_id "
                        f"from {current_dc_id} to {static_dc_id}"
                    )
                    component["dc_id"] = ObjectId(static_dc_id)

            # Force nested dc_config._id
            if "dc_config" in component and isinstance(component["dc_config"], dict):
                if "_id" in component["dc_config"]:
                    current_config_id = str(component["dc_config"].get("_id", ""))
                    if current_config_id != static_dc_id:
                        logger.debug(
                            f"Updating component {component.get('index', 'unknown')} dc_config._id "
                            f"from {current_config_id} to {static_dc_id}"
                        )
                        component["dc_config"]["_id"] = ObjectId(static_dc_id)

        logger.info(
            f"Updated {len(dashboard_data.get('stored_metadata', []))} dashboard components with static dc_id"
        )
    elif not static_dc_id:
        logger.info(
            f"Multi-DC dashboard: preserving {len(dashboard_data.get('stored_metadata', []))} "
            f"component DC IDs from JSON file"
        )

    # Self-adapting: a seed may reference a collection its project never got (e.g.
    # viralrecon's `tracks`, dropped when the recipe finds no data). Drop those tiles
    # so the viewer never asks for a collection that does not exist. The project is
    # already created at this point, which `_build_dc_meta` needs. Nothing is
    # ingested yet either: the collections the project does hold count as being
    # ingested, so an optional one is not read as "empty" for lack of a delta table.
    seed_tags: set[str] = set()
    for c in dashboard_data.get("stored_metadata", []):
        seed_tags.add(c.get("data_collection_tag") or "")
        # A text tile's live values name their own collections.
        for spec in (c.get("values") or {}).values():
            if isinstance(spec, dict):
                seed_tags.add(spec.get("dc") or "")
    seed_tags.discard("")
    with dcs_being_ingested(seed_tags):
        _filter_unresolved_components(
            dashboard_data, dashboard_data.get("project_id"), require_dc_id=False
        )

    # Convert dashboard data to the correct format
    dashboard_data = DashboardData.from_mongo(dashboard_data)
    dashboard_data.permissions = Permission(
        owners=[
            UserBase(
                id=admin_user.id,  # type: ignore[invalid-argument-type]
                email=admin_user.email,
                is_admin=True,
            )
        ],
        editors=[],
        viewers=[],
    )

    # Visibility is project-driven: save_dashboard stamps `is_public` from the
    # parent project on insert, so reference dashboards follow their (public)
    # reference project. On standard deployments "public" only reaches
    # authenticated users — anonymous access still requires public mode, so the
    # #779 concern (anonymous internet browsing of stored_metadata) is handled
    # by the auth mode, not by hiding the flag.

    # Create the dashboard object into the database
    response = await save_dashboard(
        dashboard_id=dashboard_data.id,
        data=dashboard_data,
        current_user=admin_user,
    )
    logger.debug(f"Dashboard response: {response}")
    return response


async def create_initial_dashboard(admin_user: UserBeanie) -> dict | None:
    """Legacy wrapper for backward compatibility - creates only Iris dashboard.

    For creating multiple dashboards, use create_initial_dashboards() instead.
    """
    from depictio.api.v1.db_init_reference_datasets import STATIC_IDS

    dashboard_json_path = os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "projects",
        "init",
        "iris",
        ".db_seeds",
        "dashboard.json",
    )
    static_dc_id = STATIC_IDS["iris"]["data_collections"]["iris_table"]

    return await create_dashboard_from_json(
        admin_user=admin_user,
        dashboard_json_path=dashboard_json_path,
        static_dc_id=static_dc_id,
    )


def _ensure_ampliseq_base_project(admin_user: UserBeanie) -> None:
    """Create a minimal shell project for the ampliseq-base dashboard variant.

    This project shares all data collections (delta tables) with the main ampliseq
    project but appears as a separate entry in the management page, presenting only
    the base (no-metadata) dashboard variant.  Idempotent — safe to call on every init.
    """
    from bson import ObjectId

    from depictio.api.v1.db import projects_collection
    from depictio.api.v1.db_init_reference_datasets import STATIC_IDS

    base_project_id = ObjectId(STATIC_IDS["ampliseq_base"]["project"])
    if projects_collection.find_one({"_id": base_project_id}):
        logger.info("ampliseq-base shell project already exists, skipping")
        return

    owner = {
        "_id": admin_user.id,
        "email": admin_user.email,
        "is_admin": admin_user.is_admin,
        "description": None,
        "flexible_metadata": None,
        "hash": None,
        "is_anonymous": False,
        "is_temporary": False,
        "expiration_time": None,
    }
    doc = {
        "_id": base_project_id,
        "name": "nf-core/ampliseq (Base)",
        "description": "Base ampliseq dashboard — no metadata annotations",
        "flexible_metadata": None,
        "hash": None,
        "workflows": [],
        "data_collections": [],
        "joins": [],
        "links": [],
        "permissions": {"owners": [owner], "editors": [], "viewers": []},
        "is_public": True,
        "project_type": "basic",
        "registration_time": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
    }
    from depictio.api.v1.endpoints.projects_endpoints.provenance import stamp_new_project

    projects_collection.insert_one(stamp_new_project(doc))
    logger.info(f"Created ampliseq-base shell project with id {base_project_id}")


async def _resolve_existing_admin_token(
    admin_user: UserBeanie,
) -> dict | None:
    """Return the cached default-token payload for an existing admin, or None."""
    token_beanie = await TokenBeanie.find_one({"user_id": admin_user.id, "name": "default_token"})
    if not token_beanie:
        return None
    return {
        "token": token_beanie.model_dump(),
        "config_path": None,
        "new_token_created": False,
    }


async def _backfill_credentials_claimed(admin_user: UserBeanie) -> None:
    """Give an admin stored before ``credentials_claimed`` existed its real value.

    A missing field reads as ``False`` (claimable without a password), which is
    right only for the zero-config admin: ``admin@example.com`` with a random
    password nobody knows (or the old public ``changeme``). Any other admin, or
    one an operator still declares through ``DEPICTIO_BOOTSTRAP_ADMIN_*``, has a
    password somebody chose, and a free claim would let anyone replace it.
    """
    if await UserBeanie.find_one({"_id": admin_user.id, "credentials_claimed": {"$exists": True}}):
        return
    declared = bool(
        settings.bootstrap.admin_email.strip()
        and settings.bootstrap.admin_password.get_secret_value()
        and not settings.bootstrap.admin_password_generated
    )
    admin_user.credentials_claimed = declared or admin_user.email != "admin@example.com"
    await admin_user.save()
    logger.info(
        "Admin stored before credentials_claimed existed: set to %s.",
        admin_user.credentials_claimed,
    )


async def _bootstrap_admin_and_test_user() -> tuple[UserBeanie | None, dict | None]:
    """Seed the admin (and optional CI test user) from env-driven bootstrap.

    Idempotent: if an admin already exists, the existing user is returned and
    nothing is overwritten. The bootstrap fails fast only when no admin exists
    AND no DEPICTIO_BOOTSTRAP_ADMIN_* env vars are set — i.e. the operator has
    not declared who the first admin should be. This replaces the legacy
    initial_users.yaml file that shipped admin@example.com / changeme.
    """
    # Look up any non-anonymous admin; if one is in the DB we never touch
    # their password, so operator-set rotations survive container restarts.
    admin_user = await _default_admin()

    if admin_user is None:
        admin_email = settings.bootstrap.admin_email.strip()
        admin_password = settings.bootstrap.admin_password.get_secret_value()
        # An operator who set both env vars chose these credentials; every
        # fallback below makes up a password nobody knows, which the owner
        # claims later (POST /auth/me/admin_credentials, single-user mode).
        credentials_claimed = bool(
            admin_email and admin_password and not settings.bootstrap.admin_password_generated
        )
        if not admin_email or not admin_password:
            if settings.auth.is_single_user_mode or settings.auth.is_public_mode:
                # Single-user mode has no login UI — the anonymous auto-login
                # session maps to this admin (see _get_anonymous_user_session).
                # Public mode serves anonymous read-only visitors and needs an
                # owner for the seeded content: a SciLifeLab Serve app created
                # public starts on an empty database with no values to declare
                # an admin, and an app switched from private (single-user) to
                # public keeps exactly this seeded admin. Seed a default local
                # admin so neither needs secrets. The password is random (never
                # used to log in) and is never logged. Private multi-user mode
                # still fails fast below.
                admin_email = admin_email or "admin@example.com"
                admin_password = admin_password or secrets.token_urlsafe(32)
                logger.info(
                    "%s mode: seeding default local admin '%s' (no DEPICTIO_BOOTSTRAP_ADMIN_* set)",
                    "Single-user" if settings.auth.is_single_user_mode else "Public",
                    admin_email,
                )
            elif settings.auth.is_password_login_disabled and admin_email:
                # SSO (an OIDC provider) is the only door in, so this admin's password
                # can never be used to reach it: /auth/login refuses every
                # attempt. Requiring one anyway would make an operator invent a
                # secret whose only job is to be unusable. The email is still
                # required — it is what the SSO login matches the admin on
                # (`create_or_get_sso_user` looks the account up by email), so
                # setting it to your own SSO address is what makes you the
                # admin without any seeded local account.
                admin_password = secrets.token_urlsafe(32)
                logger.info(
                    "Password sign-in disabled: seeding admin '%s' with an unusable "
                    "random password; sign in to it with SSO",
                    admin_email,
                )
            else:
                raise RuntimeError(
                    "No admin user exists in MongoDB and DEPICTIO_BOOTSTRAP_ADMIN_EMAIL / "
                    "DEPICTIO_BOOTSTRAP_ADMIN_PASSWORD are not set. Set both env vars (via a "
                    "Kubernetes Secret in production) so the first-boot admin can be created. "
                    "With DEPICTIO_AUTH_PASSWORD_LOGIN_DISABLED=true, the email alone is "
                    "enough: set it to the SSO email address that should own the instance."
                )

        logger.info(
            "No admin user found in MongoDB — seeding bootstrap admin %s from "
            "DEPICTIO_BOOTSTRAP_ADMIN_* env vars",
            admin_email,
        )
        payload = await _create_user_in_db(
            id=_ADMIN_USER_STATIC_ID,  # type: ignore[invalid-argument-type]
            email=admin_email,
            password=admin_password,
            is_admin=True,
            credentials_claimed=credentials_claimed,
        )
        if not payload or not payload.get("success"):
            # Race: another worker won the create_user. Fall back to the
            # already-stored admin and continue.
            admin_user = await _default_admin()
            if admin_user is None:
                raise RuntimeError(
                    f"Failed to seed bootstrap admin: {payload.get('message') if payload else 'unknown'}"
                )
        else:
            admin_user = payload["user"]
        logger.info("Bootstrap admin ready: %s", admin_user.email)
    else:
        logger.info(
            "Existing admin user found in MongoDB — skipping bootstrap seed: %s",
            admin_user.email,
        )
        await _backfill_credentials_claimed(admin_user)

    # Optional: seed the CI / Cypress fixture user. Off by default; production
    # values files leave seed_test_user=false so no known-credentials account
    # ever ships to a public deployment.
    if settings.bootstrap.seed_test_user:
        test_email = settings.bootstrap.test_user_email.strip()
        test_password = settings.bootstrap.test_user_password.get_secret_value()
        if test_email and test_password:
            existing = await UserBeanie.find_one({"email": test_email})
            if existing is None:
                test_payload = await _create_user_in_db(
                    id=_TEST_USER_STATIC_ID,  # type: ignore[invalid-argument-type]
                    email=test_email,
                    password=test_password,
                    is_admin=False,
                )
                if test_payload and test_payload.get("success"):
                    logger.info("Seeded CI test user: %s", test_email)
                else:
                    logger.warning(
                        "Failed to seed CI test user (%s): %s",
                        test_email,
                        test_payload.get("message") if test_payload else "unknown",
                    )
            else:
                logger.info("CI test user already present, skipping seed: %s", test_email)

    # Default token for the admin — create if missing so downstream
    # reference-dataset seeding can authenticate as the admin.
    token_payload = await _resolve_existing_admin_token(admin_user)
    if token_payload is None:
        token_payload = await create_default_token(admin_user)
        if token_payload:
            logger.info("Created default admin token")
    elif os.environ.get("DEPICTIO_DEV_MODE", "false").lower() == "true":
        # In dev mode the DB persists across restarts (wipe=false), so the admin
        # token already exists and create_default_token() would skip the export.
        # Re-export the on-disk agent config anyway so local debugging always has
        # up-to-date CLI credentials at `cli_config_dir/<user>_config.yaml`.
        existing_token = await TokenBeanie.find_one(
            {"user_id": admin_user.id, "name": "default_token"}
        )
        if existing_token:
            cli_config = await _generate_agent_config(admin_user, existing_token)
            await export_agent_config(cli_config=cli_config, email=admin_user.email, wipe=True)
            logger.info("Dev mode: refreshed admin agent config on disk")

    return admin_user, token_payload


async def wipe_database() -> None:
    """Empty the database but for the init lock and telemetry, then the S3 tables it registered.

    Must run before any worker initialises Beanie (see ``handle_initialization``
    in ``services/lifespan.py``): Beanie creates its indexes then, and a drop
    afterwards either takes them with it or fails a sibling worker that is still
    creating them.

    Drops collection by collection rather than the whole database, so the init
    lock this worker holds never disappears. Dropping the database and restoring
    the lock left a gap in which a sibling worker took the lock too, and the
    restore then failed on a duplicate key.

    ``telemetry`` holds the anonymous installation identity (and the send guards):
    dropped, the next boot would mint a new identity and count the same
    installation again (see ``telemetry/identity.py``).
    """
    _ensure_mongodb_connection()

    logger.info("Wipe is enabled. Deleting the database...")
    from depictio.api.v1.db import db, initialization_collection, telemetry_collection

    kept = {initialization_collection.name, telemetry_collection.name}
    for name in db.list_collection_names():
        if name not in kept and not name.startswith("system."):
            db.drop_collection(name)
    initialization_collection.delete_many({"_id": {"$ne": "init_lock"}})
    logger.info("Database deleted successfully.")

    # Wipe orphaned S3 files after MongoDB wipe
    from depictio.api.v1.endpoints.utils_endpoints.core_functions import (
        cleanup_orphaned_s3_files,
    )

    logger.info("Cleaning up S3 after MongoDB wipe")
    try:
        # Whatever its age: nothing writes yet, since this worker holds the
        # init lock and seeding only starts once initialization is done.
        result = await cleanup_orphaned_s3_files(dry_run=False, force=True, min_age_seconds=0)
        logger.info(f"S3 cleanup: {result['deleted_count']} objects deleted")
    except Exception as e:
        logger.error(f"S3 cleanup failed: {e}")
        # Don't fail initialization if S3 cleanup fails
        logger.warning("Continuing with initialization despite S3 cleanup failure")


async def initialize_db() -> UserBeanie | None:
    """Initialize the database with default users and groups."""

    _ensure_mongodb_connection()

    logger.info("Running initial database setup...")

    # Indexes come after the (optional) wipe: dropping the database drops them.
    from depictio.api.v1.db import ensure_migration_indexes, ensure_project_storage_indexes

    ensure_project_storage_indexes()
    ensure_migration_indexes()

    # ── Groups (idempotent; non-credential bootstrap) ────────────────────────
    for group_config in (
        {
            "id": _ADMIN_GROUP_STATIC_ID,
            "name": "admin",
            "description": "Admin group",
            "users_ids": [_ADMIN_USER_STATIC_ID],
            "admin_ids": [_ADMIN_USER_STATIC_ID],
            "sso_managed": False,
        },
        {
            "id": _USERS_GROUP_STATIC_ID,
            "name": "users",
            "description": "Users group",
            "users_ids": [_TEST_USER_STATIC_ID, _ADMIN_USER_STATIC_ID],
            "admin_ids": [_ADMIN_USER_STATIC_ID],
            "sso_managed": False,
        },
    ):
        group = GroupBeanie(**group_config)  # type: ignore[missing-argument]
        payload = await create_group_helper_beanie(group)
        logger.debug(f"Ensured group: {format_pydantic(payload['group'])}")

    admin_user, token_payload = await _bootstrap_admin_and_test_user()

    if admin_user is None or token_payload is None:
        logger.error("Cannot proceed with project creation: admin_user or token_payload is None")
        raise RuntimeError("Admin user and token are required for initialization")

    if settings.disable_example_dashboards:
        logger.info("Skipping example dashboard seeding (DEPICTIO_DISABLE_EXAMPLE_DASHBOARDS=true)")
    else:
        # Create all reference datasets (replaces hardcoded iris logic).
        # DEPICTIO_SEED_PROJECTS optionally narrows this to an allowlist
        # (e.g. "iris"); None seeds everything.
        from depictio.api.v1.db_init_reference_datasets import create_reference_datasets

        seed_filter = settings.seed_projects_filter
        # Additive, and separate from the allowlist above: an optional project is
        # a test fixture, so asking for one must not drop the default set.
        seed_extra = settings.seed_extra_projects_filter

        created_projects = await create_reference_datasets(
            admin_user=admin_user,
            token_payload=token_payload,
            only=seed_filter,
            extra=seed_extra,
        )

        # Note: ampliseq-base shell project removed — only the extended (full) variant is loaded

        # Store metadata for background processing (use replace_one for idempotency)
        from depictio.api.v1.db import initialization_collection

        initialization_collection.replace_one(
            {"_id": "reference_datasets_metadata"},
            {
                "_id": "reference_datasets_metadata",
                "projects": created_projects,
                "created_at": datetime.now(timezone.utc),
            },
            upsert=True,
        )

        logger.info(f"Created {len(created_projects)} reference datasets")

        # Create dashboards for all reference datasets (same allowlist filter)
        dashboard_payloads = await create_initial_dashboards(
            admin_user=admin_user, only=seed_filter, extra=seed_extra
        )
        logger.info(f"Created {len([p for p in dashboard_payloads if p])} dashboards")

    # Visibility is project-driven: converge any dashboard whose `is_public`
    # flag drifted from its project (pre-existing deployments, older seeds).
    from depictio.api.v1.endpoints.dashboards_endpoints.core_functions import (
        reconcile_dashboard_visibility,
    )

    corrected = reconcile_dashboard_visibility()
    if corrected:
        logger.info(f"Synced is_public with parent project for {corrected} dashboards")

    logger.info("Database initialization completed successfully.")

    return admin_user
