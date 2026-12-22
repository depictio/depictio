"""
API router configuration for Depictio API.

Aggregates all endpoint routers into a single router instance.
"""

from fastapi import APIRouter

from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.advanced_viz_endpoints.routes import (
    advanced_viz_endpoint_router,
)
from depictio.api.v1.endpoints.analytics_endpoints.routes import router as analytics_router
from depictio.api.v1.endpoints.auth_endpoints.oidc_routes import oidc_router
from depictio.api.v1.endpoints.backup_endpoints.routes import backup_endpoint_router
from depictio.api.v1.endpoints.catalog_endpoints.routes import catalog_endpoint_router
from depictio.api.v1.endpoints.celery_endpoints.routes import celery_endpoint_router
from depictio.api.v1.endpoints.changes_endpoints.routes import changes_router
from depictio.api.v1.endpoints.cli_endpoints.routes import cli_endpoint_router
from depictio.api.v1.endpoints.comments_endpoints.routes import comments_endpoint_router
from depictio.api.v1.endpoints.dashboards_endpoints.annotation_routes import annotation_router
from depictio.api.v1.endpoints.dashboards_endpoints.filter_state_routes import filter_state_router
from depictio.api.v1.endpoints.dashboards_endpoints.report_layer_routes import report_layer_router
from depictio.api.v1.endpoints.dashboards_endpoints.routes import dashboards_endpoint_router
from depictio.api.v1.endpoints.dashboards_endpoints.shared_labels_routes import (
    shared_labels_router,
)
from depictio.api.v1.endpoints.dashboards_endpoints.versions_routes import (
    dashboard_versions_endpoint_router,
)
from depictio.api.v1.endpoints.datacollections_endpoints.routes import (
    datacollections_endpoint_router,
)
from depictio.api.v1.endpoints.deltatables_endpoints.routes import deltatables_endpoint_router
from depictio.api.v1.endpoints.events_endpoints.routes import events_router
from depictio.api.v1.endpoints.export_endpoints.routes import export_endpoint_router
from depictio.api.v1.endpoints.figure_endpoints.routes import figure_endpoint_router
from depictio.api.v1.endpoints.files_endpoints.routes import files_endpoint_router
from depictio.api.v1.endpoints.groups_endpoints.routes import groups_endpoint_router
from depictio.api.v1.endpoints.jbrowse_endpoints.routes import jbrowse_endpoints_router
from depictio.api.v1.endpoints.jobs_endpoints.routes import jobs_endpoint_router
from depictio.api.v1.endpoints.joins_endpoints.routes import joins_endpoint_router
from depictio.api.v1.endpoints.lab_data_endpoints.routes import lab_data_router
from depictio.api.v1.endpoints.links_endpoints.routes import links_endpoint_router
from depictio.api.v1.endpoints.migrate_endpoints.inbound_routes import inbound_router
from depictio.api.v1.endpoints.migrate_endpoints.invites_routes import invites_router
from depictio.api.v1.endpoints.migrate_endpoints.push_routes import push_router
from depictio.api.v1.endpoints.migrate_endpoints.requests_routes import requests_router
from depictio.api.v1.endpoints.migrate_endpoints.routes import migrate_endpoint_router
from depictio.api.v1.endpoints.migrate_endpoints.targets_routes import targets_router
from depictio.api.v1.endpoints.monitoring_endpoints.routes import monitoring_endpoint_router
from depictio.api.v1.endpoints.multiqc_endpoints.routes import router as multiqc_router
from depictio.api.v1.endpoints.projects_endpoints.builder import builder_endpoint_router
from depictio.api.v1.endpoints.projects_endpoints.routes import projects_endpoint_router
from depictio.api.v1.endpoints.runs_endpoints.routes import runs_endpoint_router
from depictio.api.v1.endpoints.serverless_endpoints.public_bundle_routes import (
    public_bundle_router,
)
from depictio.api.v1.endpoints.serverless_endpoints.routes import serverless_endpoint_router
from depictio.api.v1.endpoints.user_endpoints.routes import auth_endpoint_router
from depictio.api.v1.endpoints.utils_endpoints.routes import utils_endpoint_router
from depictio.api.v1.endpoints.workflow_endpoints.routes import workflows_endpoint_router

router = APIRouter()

# Before the projects router, whose `/{project_id}/...` routes would otherwise
# be tried first for `/projects/builder/...`.
router.include_router(
    builder_endpoint_router,
    prefix="/projects/builder",
    tags=["Project Builder"],
)
router.include_router(
    projects_endpoint_router,
    prefix="/projects",
    tags=["Projects"],
)
router.include_router(
    workflows_endpoint_router,
    prefix="/workflows",
    tags=["Workflows"],
)
router.include_router(
    runs_endpoint_router,
    prefix="/runs",
    tags=["Workflows runs"],
)
router.include_router(
    datacollections_endpoint_router,
    prefix="/datacollections",
    tags=["Data Collections"],
)
router.include_router(
    multiqc_router,
    prefix="/multiqc",
    tags=["MultiQC"],
)
router.include_router(
    links_endpoint_router,
    prefix="/links",
    tags=["DC Links"],
)
router.include_router(
    joins_endpoint_router,
    prefix="/joins",
    tags=["Joins"],
)
router.include_router(
    files_endpoint_router,
    prefix="/files",
    tags=["Files"],
)
router.include_router(
    deltatables_endpoint_router,
    prefix="/deltatables",
    tags=["DeltaTables"],
)
# Always mounted: the genome browser's track proxy and assembly catalogue. The
# signed URLs it serves are only minted when ``settings.jbrowse.enabled``.
router.include_router(
    jbrowse_endpoints_router,
    prefix="/jbrowse",
    tags=["JBrowse"],
)

router.include_router(
    utils_endpoint_router,
    prefix="/utils",
    tags=["Utils"],
)

router.include_router(
    backup_endpoint_router,
    prefix="/backup",
    tags=["Backup"],
)

router.include_router(
    migrate_endpoint_router,
    prefix="/migrate",
    tags=["Migrate"],
)

# Server-to-server push (#1303).
router.include_router(inbound_router, prefix="/migrate/inbound", tags=["Migrate"])
router.include_router(requests_router, prefix="/migrate/requests", tags=["Migrate"])
router.include_router(invites_router, prefix="/migrate/invites", tags=["Migrate"])
router.include_router(targets_router, prefix="/migrate/targets", tags=["Migrate"])
router.include_router(push_router, prefix="/migrate/push", tags=["Migrate"])

router.include_router(
    cli_endpoint_router,
    prefix="/cli",
    tags=["CLI"],
)

# Registered BEFORE the main dashboards router: that one declares
# `GET /{dashboard_id}/yaml` and `GET /{dashboard_id}/json`, whose greedy path
# parameter would otherwise match `/versions/{version_id}` first.
router.include_router(
    dashboard_versions_endpoint_router,
    prefix="/dashboards",
    tags=["Dashboard Versions"],
)

router.include_router(
    dashboards_endpoint_router,
    prefix="/dashboards",
    tags=["Dashboards"],
)

# Registered before nothing in particular — its own prefix keeps it clear of the
# dashboards router's parameterized routes (/get/{id}, /{id}/yaml, ...).
router.include_router(
    filter_state_router,
    prefix="/dashboards/filter_state",
    tags=["Dashboards"],
)

router.include_router(lab_data_router, prefix="/lab_data", tags=["Lab data"])

# What changed since a reader's last visit (#1397). Own prefix, no overlap.
router.include_router(changes_router, prefix="/changes", tags=["Changes"])

# Same reasoning: no dashboards route has a literal `annotations` segment.
router.include_router(
    annotation_router,
    prefix="/dashboards/annotations",
    tags=["Dashboards"],
)

# Shares the prefix; its only route, `PUT /{id}/shared`, has a literal segment
# the per-viewer routes never use.
router.include_router(
    shared_labels_router,
    prefix="/dashboards/annotations",
    tags=["Dashboards"],
)

# The report layer (#1457): own prefix, `/{id}` only, which no dashboards
# route collides with.
router.include_router(
    report_layer_router,
    prefix="/dashboards/report_layer",
    tags=["Dashboards"],
)

router.include_router(
    comments_endpoint_router,
    prefix="/comments",
    tags=["Comments"],
)

router.include_router(
    figure_endpoint_router,
    prefix="/figure",
    tags=["Figure Builder"],
)

router.include_router(
    advanced_viz_endpoint_router,
    prefix="/advanced_viz",
    tags=["Advanced Viz"],
)

# Always mounted so the routes self-report why they are unavailable; each handler
# checks settings.fastapi.embed_enabled and 404s with an actionable message when
# embedding is off.
router.include_router(
    export_endpoint_router,
    prefix="/export",
    tags=["Export"],
)

router.include_router(
    catalog_endpoint_router,
    prefix="/catalog",
    tags=["Catalog"],
)

router.include_router(
    celery_endpoint_router,
    prefix="/celery",
    tags=["Celery"],
)

router.include_router(
    serverless_endpoint_router,
    prefix="/serverless",
    tags=["Serverless"],
)

# The visitors' pre-built offline bundle (#1480): its own router, gated by both
# static export switches.
router.include_router(
    public_bundle_router,
    prefix="/serverless",
    tags=["Serverless"],
)

# Include admin "Log & Task" monitoring routes
if settings.monitoring.enabled:
    router.include_router(
        monitoring_endpoint_router,
        prefix="/monitoring",
        tags=["Monitoring"],
    )

# Polling API for offloaded work. Absent unless jobs are enabled, so a client
# probing /jobs on a server without them gets a 404 it can read as "this
# deployment does not offload" — the same signal /utils/capabilities gives.
if settings.jobs.enabled:
    router.include_router(
        jobs_endpoint_router,
        prefix="/jobs",
        tags=["Jobs"],
    )


router.include_router(
    groups_endpoint_router,
    prefix="/groups",
    tags=["groups"],
)

router.include_router(
    auth_endpoint_router,
    prefix="/auth",
    tags=["Authentication"],
)

# OpenID Connect SSO (every provider, Google included, goes through these)
router.include_router(
    oidc_router,
    prefix="/auth/oidc",
    tags=["OIDC SSO"],
)

# Internal usage statistics (hit beacon + report). Each route checks
# `settings.usage_stats.enabled` itself, so the switch needs no restart-time branch.
router.include_router(
    analytics_router,
    prefix="/analytics",
    tags=["Usage statistics"],
)

# Include Real-time Events routes (WebSocket)
if settings.events.enabled:
    router.include_router(
        events_router,
        prefix="/events",
        tags=["Real-time Events"],
    )
