import json
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import yaml
from bson import ObjectId
from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from depictio.api.v1.celery_dispatch import offload_or_run, should_offload_render
from depictio.api.v1.celery_tasks import build_figure_preview as build_figure_preview_task
from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.db import dashboards_collection, projects_collection
from depictio.api.v1.endpoints.comments_endpoints.cascade import delete_threads_for_dashboards
from depictio.api.v1.endpoints.dashboards_endpoints import version_store, versioning
from depictio.api.v1.endpoints.dashboards_endpoints.annotation_cascade import (
    delete_annotations_for_dashboards,
)
from depictio.api.v1.endpoints.dashboards_endpoints.code_figures import (
    can_run_figure_code,
    refuse_figure_code_without_rights,
    refuse_new_figure_code,
)
from depictio.api.v1.endpoints.dashboards_endpoints.core_functions import (
    effective_category_colors,
    family_brand_theme,
    family_category_colors,
    get_child_tabs,
    get_parent_dashboard_title,
    load_dashboards_from_db,
    reorder_child_tabs,
)
from depictio.api.v1.endpoints.dashboards_endpoints.data_versions import (
    DataVersionPins,
    check_version_family,
    collection_statuses,
    referenced_dc_ids,
    resolve_data_versions,
)
from depictio.api.v1.endpoints.dashboards_endpoints.filter_state_cascade import (
    delete_filter_states_for_dashboards,
)
from depictio.api.v1.endpoints.files_endpoints.routes import optional_media_viewer
from depictio.api.v1.endpoints.projects_endpoints.publish_lock import (
    assert_dashboard_creation_allowed,
    assert_dashboard_unlocked,
    dashboard_lock,
)
from depictio.api.v1.endpoints.user_endpoints.routes import (
    get_current_user,
    get_user_or_anonymous,
    oauth2_scheme_optional,
)
from depictio.api.v1.filter_links import extend_filters_via_links
from depictio.api.v1.permissions import (
    get_user_group_ids,
    has_permission,
    resolve_effective_role,
)
from depictio.api.v1.services import signed_media
from depictio.api.v1.services.branding import (
    LOGO_CACHE_CONTROL,
    dashboard_logo_key,
    delete_logo_asset,
    logo_asset_url,
    read_logo_asset,
    store_logo_asset,
    validate_logo_upload,
)
from depictio.api.v1.services.card_breakdown import (
    BREAKDOWN_LAYOUTS,
    compute_breakdown,
    evenness,
)
from depictio.api.v1.services.card_metrics import (
    GROUP_COMPARABLE_LAYOUTS,
    NUMERIC_LAYOUTS,
    compute_box_plot_stats,
    compute_histogram,
    compute_trend_on_grid,
    trend_axis_grid,
)
from depictio.api.v1.services.card_metrics import (
    numeric_layout_payload as _numeric_layout_payload,
)
from depictio.api.v1.services.figure.figure_builder import (
    merge_category_colors,
    merge_dashboard_brand_theme,
)
from depictio.api.v1.services.figure.style_presets import figure_style_payload
from depictio.api.v1.services.multiqc.dc_lookup import report_set_digest
from depictio.api.v1.services.signed_media import SCOPE_DASHBOARD_LOGO
from depictio.models import palettes
from depictio.models.components.category_palette import CATEGORY_PALETTE, assign_category_colors
from depictio.models.components.constants import FLOATING_ADVANCED_VIZ_KINDS
from depictio.models.components.lite import (
    TEXT_ONLY_AGGREGATIONS,
    TEXT_PARAM_PLACEHOLDER,
    index_from_tag,
    text_placeholders,
)
from depictio.models.models.base import PyObjectId, convert_objectid_to_str
from depictio.models.models.branding import BrandTheme
from depictio.models.models.dashboard_versions import (
    TAB_IDENTITY_FIELDS,
    TAB_STRUCTURE_FIELDS,
    TabSnapshot,
)
from depictio.models.models.dashboards import (
    AUTO_CATEGORY_KEY,
    DashboardData,
    DashboardDataLite,
    parse_auto_category_spec,
)
from depictio.models.models.deltatables import latest_complete_aggregation
from depictio.models.models.multiqc_reports import general_stats_available
from depictio.models.models.templates import DashboardTemplateOrigin
from depictio.models.models.users import User
from depictio.models.timestamps import preserved_creation_time, utc_now_str

dashboards_endpoint_router = APIRouter()


# Screenshots PVC mount inside the backend container; bundled image ships
# default PNGs here for the seeded reference dashboards.
_SCREENSHOTS_DIR = str(settings.performance.screenshots_path)
# Mirrors the Dash auto-screenshot callback's 1h heuristic so the two
# trigger sites agree on "stale".
_SCREENSHOT_STALE_AFTER_S = 3600


def _data_pins(request: dict, dashboard_data: dict) -> DataVersionPins:
    """Time-travel pins for a render request, or empty pins for a live read.

    Every render endpoint takes an untyped ``request`` body, so this is the one
    place that reads the two time-travel keys. A malformed ``as_of_version``
    (a version that no longer exists, or one from another dashboard's family)
    is a 400 rather than a silent fallback to current data: the caller asked
    for a specific past state, and answering with today's numbers under that
    label is worse than an error.

    Takes the dashboard document, so it can only be called once the dashboard
    is loaded and the caller's permission on it checked — a version id is then
    never resolved, nor its existence confirmed, for someone who cannot open
    the dashboard.
    """
    try:
        return resolve_data_versions(request, dashboard=dashboard_data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


#: The body key renders once took client-supplied component definitions under.
#: Any viewer of a project (or visitor of a public one) could send a figure
#: ``mode: code`` with code of their own, and the server ran it. Refused rather
#: than ignored, so a client still sending it fails visibly instead of quietly
#: drawing today's definition under a past label.
_RETIRED_OVERRIDE_KEY = "component_overrides"

#: What a stored definition never replaces on a live component. ``index`` is
#: its identity; ``wf_id`` / ``dc_id`` / ``dc_config`` decide which collection
#: is read, and the live ones are what the dashboard's project was checked for.
_LIVE_IDENTITY_FIELDS: tuple[str, ...] = ("index", "wf_id", "dc_id", "dc_config")


def _definition_version_id(request: dict | None) -> str | None:
    """The ``definition_version`` a render request names, or None.

    400 for a request still carrying ``component_overrides``.
    """
    if not isinstance(request, dict):
        return None
    if _RETIRED_OVERRIDE_KEY in request:
        raise HTTPException(
            status_code=400,
            detail=(
                "component_overrides is no longer accepted. Send definition_version "
                "(the id of the version to draw the component from) instead."
            ),
        )
    value = request.get("definition_version")
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="definition_version must be a version id.")
    return value


def _definition_tab(dashboard_data: dict, version_id: str) -> dict | None:
    """The rendered tab as ``version_id`` holds it, or None if it held none.

    Loads that one tab only (see ``version_store.get_version_tab``). 400 for a
    version that no longer exists or belongs to another tab family, with the
    details ``as_of_version`` answers with, so a client handles both halves of
    a time-travelling render the same way.
    """
    tab_id = str(dashboard_data.get("dashboard_id") or dashboard_data.get("_id"))
    record = version_store.get_version_tab(version_id, tab_id)
    try:
        check_version_family(record, version_id, dashboard_data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    tabs = (record or {}).get("tabs") or []
    return tabs[0] if tabs else None


def _find_component(components: Any, component_id: str, component_type: str) -> dict | None:
    """The component of this id and type in a ``stored_metadata`` list."""
    return next(
        (
            m
            for m in components or []
            if str(m.get("index")) == component_id and m.get("component_type") == component_type
        ),
        None,
    )


def _component_dc(component: dict) -> tuple[str, str]:
    """``(wf_id, dc_id)`` as strings; MultiQC components may say ``data_collection_id``."""
    dc_id = component.get("dc_id") or component.get("data_collection_id")
    return str(component.get("wf_id") or ""), str(dc_id or "")


def _project_collections(project_id: Any) -> dict[str, dict[str, Any]]:
    """Every data collection of a project by id: its workflow, tags and type."""
    if not project_id or not ObjectId.is_valid(str(project_id)):
        return {}
    project = projects_collection.find_one(
        {"_id": ObjectId(str(project_id))},
        {
            "workflows._id": 1,
            "workflows.name": 1,
            "workflows.workflow_tag": 1,
            "workflows.data_collections._id": 1,
            "workflows.data_collections.data_collection_tag": 1,
            "workflows.data_collections.config.type": 1,
        },
    )
    collections: dict[str, dict[str, Any]] = {}
    for workflow in (project or {}).get("workflows") or []:
        for dc in workflow.get("data_collections") or []:
            collections[str(dc.get("_id"))] = {
                "workflow_id": workflow.get("_id"),
                "workflow_tag": workflow.get("workflow_tag") or workflow.get("name") or "",
                "data_collection_tag": dc.get("data_collection_tag") or "",
                "dc_type": str((dc.get("config") or {}).get("type") or ""),
            }
    return collections


def _collection_in_project(component: dict, project_id: Any) -> bool:
    """Whether the collection ``component`` reads belongs to the project."""
    wf_id, dc_id = _component_dc(component)
    found = _project_collections(project_id).get(dc_id) if dc_id else None
    return found is not None and (not wf_id or str(found["workflow_id"]) == wf_id)


def _component_from_version(
    tab: dict | None,
    live: dict | None,
    component_id: str,
    component_type: str,
    *,
    project_id: Any,
    version_id: str,
    label: str,
) -> dict:
    """A component as a stored version defines it, ready to render.

    The stored definition replaces the live one wholesale: a field the version
    did not hold is absent here too, rather than today's value showing through
    under the version's label. Only ``_LIVE_IDENTITY_FIELDS`` stay live, and
    only when the version read the same collection; a definition written for
    another collection would be drawn over data it never read, so that is a
    409.

    A component deleted since has no live fields to keep. It is drawn from the
    version alone once its collection is checked to belong to the dashboard's
    project (404 otherwise), and its Delta location is then looked up from that
    collection rather than taken from the snapshot.

    Stored definitions are editor-authored content from the ledger, so a code
    figure's ``code_content`` is drawn as written: no request can supply one.
    """
    from depictio.api.v1.endpoints.dashboards_endpoints.versions_routes import _rehydrate_ids

    stored = _find_component((tab or {}).get("stored_metadata"), component_id, component_type)
    if stored is None:
        raise HTTPException(
            status_code=404,
            detail=f"{label} component '{component_id}' did not exist in version {version_id}.",
        )
    # Snapshots hold ObjectIds as strings; the renderers expect them as a live
    # document holds them.
    definition = _rehydrate_ids(stored)

    if live is not None:
        if _component_dc(stored) != _component_dc(live):
            raise HTTPException(
                status_code=409,
                detail=(
                    "This component read a different data collection in that version, "
                    "so it cannot be drawn from that version's definition."
                ),
            )
        for key in _LIVE_IDENTITY_FIELDS:
            if key in live:
                definition[key] = live[key]
            else:
                definition.pop(key, None)
        return definition

    if not _collection_in_project(stored, project_id):
        raise HTTPException(
            status_code=404,
            detail=(
                f"{label} component '{component_id}' read a data collection this "
                "dashboard's project no longer holds."
            ),
        )
    dc_config = dict(definition.get("dc_config") or {})
    dc_config.pop("delta_location", None)
    definition["dc_config"] = dc_config
    return definition


def _render_component(
    dashboard_data: dict,
    component_id: str,
    component_type: str,
    request: dict | None,
    *,
    label: str | None = None,
) -> dict:
    """The component a render draws: the live one, or a version's definition of it.

    With ``definition_version`` in the body, the component as that version
    held it on this tab (see ``_component_from_version``); a cross-tab
    component is rendered under its owner tab's id, so it is found the same
    way. Without it, the live component, 404 when there is none.

    Call only once the caller's permission on the dashboard is checked, as
    with ``_data_pins``: a version id is never resolved for someone who cannot
    open the dashboard.
    """
    label = label or component_type.capitalize()
    live = _find_component(dashboard_data.get("stored_metadata"), component_id, component_type)
    version_id = _definition_version_id(request)
    if version_id is None:
        if live is None:
            raise HTTPException(
                status_code=404, detail=f"{label} component '{component_id}' not found."
            )
        return live
    return _component_from_version(
        _definition_tab(dashboard_data, version_id),
        live,
        component_id,
        component_type,
        project_id=dashboard_data.get("project_id"),
        version_id=version_id,
        label=label,
    )


DELTA_TABLE_UNAVAILABLE_CODE = "delta_table_unavailable"
DELTA_TABLE_UNAVAILABLE_MESSAGE = (
    "The data for this component is not available yet. It may still be loading."
)


def _delta_table_unavailable(exc: Exception) -> HTTPException:
    """404 for a collection whose Delta table the loader could not read.

    The loader's self-call answers 401 (no bearer on the fallback), 403 or 404
    when nothing is registered for the collection yet. Passing the 401 on would
    make the browser renew a perfectly good session; a 500 would blame the
    server. A 404 with a stable ``code`` says what is missing.
    """
    logger.warning(f"render: delta table unavailable ({exc.__class__.__name__}): {exc}")
    return HTTPException(
        status_code=404,
        detail={
            "code": DELTA_TABLE_UNAVAILABLE_CODE,
            "message": DELTA_TABLE_UNAVAILABLE_MESSAGE,
        },
    )


DATA_COLLECTION_DELETED_CODE = "data_collection_deleted"
DATA_COLLECTION_DELETED_MESSAGE = "The data collection this component reads was deleted."


def _require_live_data_collection(project_id: Any, dc_id: Any) -> None:
    """410 when the data collection a component reads is no longer in its project.

    Deleting a data collection (directly, or as a side effect such as removing the
    join that produced it) leaves the dashboards that read it untouched. A render
    then went on to look for the collection's Delta table and failed deep inside
    the loader, which surfaced as an opaque 500 on the tile. One indexed lookup
    on the project catches it up front and gives the tile a sentence to show,
    with a stable ``code`` the viewer maps on.

    A malformed id is left to the render's own handling, so behaviour for any
    collection that still exists is unchanged.
    """
    try:
        project_oid = ObjectId(str(project_id))
        dc_oid = ObjectId(str(dc_id))
    except Exception:  # noqa: BLE001 — not an ObjectId: not this check's call
        return
    if projects_collection.find_one(
        {"_id": project_oid, "workflows.data_collections._id": dc_oid}, {"_id": 1}
    ):
        return
    raise HTTPException(
        status_code=410,
        detail={
            "code": DATA_COLLECTION_DELETED_CODE,
            "message": DATA_COLLECTION_DELETED_MESSAGE,
        },
    )


#: Under ``secondary_values[<card>]``: why a card has no value, for the card to say.
CARD_UNAVAILABLE_KEY = "__unavailable__"


def _cards_reading_deleted_collections(project_id: Any, cards: list[dict]) -> set[str]:
    """Indexes of the cards whose data collection is no longer in the project.

    One project lookup for every card, like ``_require_live_data_collection``
    for one component. Empty when the project cannot be read: the cards are
    then computed as before and fail, or not, on their own.
    """
    try:
        project = projects_collection.find_one(
            {"_id": ObjectId(str(project_id))}, {"workflows.data_collections._id": 1}
        )
    except Exception:  # noqa: BLE001 - not an ObjectId: not this check's call
        return set()
    if not project:
        return set()
    live = {
        str(dc.get("_id"))
        for workflow in project.get("workflows") or []
        for dc in workflow.get("data_collections") or []
    }
    return {
        str(card.get("index"))
        for card in cards
        if card.get("dc_id") and str(card.get("dc_id")) not in live
    }


def _ensure_baseline_quietly(
    dashboard_id: PyObjectId | ObjectId | str,
    current_user: Any,
) -> None:
    """Seed the pre-write state on the first tracked change to a family.

    Every capture runs *after* a write, so it describes a state the user has
    already left. On a family with no history that makes the state being changed
    right now the one state no version can restore — a rename would record the
    new title and nothing would hold the old one.

    ``/save`` already does this. The bypass routes need it for the same reason,
    and more sharply: a rename or a tab delete is often the *first* thing that
    ever happens to a dashboard, so without it the very change most likely to
    need undoing is the one with nothing behind it.

    No-ops from the second write onwards, and never raises.
    """
    try:
        versioning.ensure_baseline_quietly(dashboard_id, author=current_user)  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001 — versioning must never break a write
        logger.warning(f"Baseline capture failed for {dashboard_id}: {exc}")


def _capture_version_quietly(
    dashboard_id: PyObjectId | ObjectId | str,
    current_user: Any,
    kind: str = "auto",
) -> None:
    """Record a version after a write that does not go through ``/save``.

    ``/save`` is not the only route that changes what a dashboard *is*. A
    rename, a tab edit, a reorder and a tab delete all mutate content, and
    without this none of them left a timeline entry — so the state before them
    was unrecoverable. A deleted tab is the change most worth undoing and was
    the least recoverable.

    Never allowed to raise: a missing version costs an undo step, a failed write
    costs work. Same posture as the screenshot dispatch.
    """
    try:
        versioning.capture_quietly(dashboard_id, kind=kind, author=current_user)  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001 — versioning must never break a write
        logger.warning(f"Version capture failed for {dashboard_id}: {exc}")


def _should_enqueue_screenshot(dashboard_id: str, now_s: float | None = None) -> bool:
    """Return True iff any dual-theme PNG is missing or older than 1h.

    Called by the dashboard save endpoint to avoid saturating the celery
    queue on every React viewer interaction. Without this guard, every
    tab-open / duplicate / rename / no-op edit triggers a fresh Playwright
    render — blocking advanced-viz `compute_*` tasks behind a wall of
    screenshot work at boot and after each user click.
    """
    import os
    import time

    # Both resolutions count: a dashboard captured before the `@2x` preview
    # existed has its base PNGs on disk and would otherwise never get the
    # sharp one, leaving the listing's hover preview on the low-res fallback
    # forever.
    shots = [
        os.path.join(_SCREENSHOTS_DIR, name)
        for theme in ("light", "dark")
        for name in (f"{dashboard_id}_{theme}.png", f"{dashboard_id}_{theme}@2x.png")
    ]
    if not all(os.path.exists(shot) for shot in shots):
        return True  # missing → must (re)generate
    now = now_s if now_s is not None else time.time()
    newest = max(os.path.getmtime(shot) for shot in shots)
    return (now - newest) >= _SCREENSHOT_STALE_AFTER_S


@dashboards_endpoint_router.post("/sync_with_projects")
async def sync_dashboard_permissions_with_projects(
    current_user: User = Depends(get_current_user),
):
    """
    Sync all dashboard permissions and visibility with their parent projects.
    This endpoint helps migrate from dashboard-specific permissions to project-based permissions.
    Only admins can perform this operation.
    """
    if not current_user.is_admin:
        raise HTTPException(
            status_code=403, detail="Only administrators can sync dashboard permissions."
        )

    dashboards = list(dashboards_collection.find({}))
    synced_count = 0
    failed_count = 0
    failed_dashboards = []

    for dashboard in dashboards:
        try:
            dashboard_id = dashboard.get("dashboard_id")
            project_id = dashboard.get("project_id")

            if not project_id:
                failed_count += 1
                failed_dashboards.append({"dashboard_id": dashboard_id, "reason": "No project_id"})
                continue

            project = projects_collection.find_one({"_id": ObjectId(project_id)})
            if not project:
                failed_count += 1
                failed_dashboards.append(
                    {"dashboard_id": dashboard_id, "reason": "Project not found"}
                )
                continue

            update_data = {
                "is_public": project.get("is_public", False),
            }

            dashboards_collection.update_one({"dashboard_id": dashboard_id}, {"$set": update_data})
            synced_count += 1

        except Exception as e:
            logger.error(
                f"Failed to sync dashboard {dashboard.get('dashboard_id', 'unknown')}: {e}"
            )
            failed_count += 1
            failed_dashboards.append(
                {"dashboard_id": dashboard.get("dashboard_id"), "reason": str(e)}
            )

    return {
        "success": True,
        "synced_count": synced_count,
        "failed_count": failed_count,
        "failed_dashboards": failed_dashboards,
        "message": f"Synced {synced_count} dashboards with their projects. {failed_count} failures.",
    }


# Utility functions for project-based permission inheritance
def get_project_permissions_for_dashboard(dashboard_id: PyObjectId) -> dict | None:
    """
    Get project permissions for a dashboard by looking up the project_id.

    Args:
        dashboard_id: The dashboard ID to get project permissions for

    Returns:
        dict: Project data with permissions, or None if not found
    """
    # First get the dashboard to find its project_id
    dashboard = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard:
        return None

    project_id = dashboard.get("project_id")
    if not project_id:
        return None

    # Get the project with its permissions
    project = projects_collection.find_one({"_id": ObjectId(project_id)})
    return project


def check_project_permission(
    project_id: PyObjectId | str, user: User, required_permission: str = "viewer"
) -> bool:
    """
    Check if user has required permission on project.

    Args:
        project_id: The project ID to check permissions for
        user: The user to check permissions for
        required_permission: "owner", "editor", or "viewer"

    Returns:
        bool: True if user has required permission, or the project is public
        and only viewer access is required
    """
    if user.is_admin:
        return True

    project = projects_collection.find_one({"_id": ObjectId(project_id)})
    if not project:
        return False

    # A public project grants READ access only (viewer floor in the chokepoint).
    # Editor/owner must come from explicit direct or group permissions —
    # otherwise any signed-in visitor of a public (e.g. demo) project could
    # edit or delete its dashboards.
    group_ids = get_user_group_ids(user.id)
    return has_permission(project, user, required_permission, group_ids)


def is_dashboard_owner(dashboard_doc: dict, user: User) -> bool:
    """
    Check whether the user is an owner of the dashboard *document* itself.

    Project permissions are the primary authorization model, but dashboards
    duplicated by visitors of a public project (the demo walkthrough flow)
    are owned by users who hold no role on the project. Document ownership
    lets them keep editing/deleting their own copies without granting
    project-wide editor rights to everyone on a public project.
    """
    if not user or getattr(user, "is_anonymous", False):
        return False
    user_id = str(user.id)
    owners = (dashboard_doc.get("permissions") or {}).get("owners") or []
    return any(str(owner.get("_id")) == user_id for owner in owners)


def check_dashboard_mutation_permission(
    dashboard_doc: dict, user: User, required_permission: str
) -> bool:
    """Project-level permission, with a bypass for the dashboard's own owners."""
    project_id = dashboard_doc.get("project_id")
    if project_id and check_project_permission(project_id, user, required_permission):
        return True
    return is_dashboard_owner(dashboard_doc, user)


def get_project_visibility(project_id: PyObjectId) -> bool:
    """
    Get project visibility status.

    Args:
        project_id: The project ID

    Returns:
        bool: True if project is public, False otherwise
    """
    project = projects_collection.find_one({"_id": ObjectId(project_id)})
    if not project:
        return False
    return project.get("is_public", False)


#: Snapshot fields overlaid when a past version is requested.
#:
#: Derived from the snapshot model like the restore path's list, so a field
#: added to TabSnapshot shows in a preview without anyone remembering to list
#: it here. Narrower than that list on purpose: restore also writes
#: ``tab_order``, ``is_main_tab`` and ``tab_group``, which are family
#: *structure*. Structure is meaningful when writing tabs back, but misleading
#: on a read: the sidebar builds the tab strip from the live family, so a stale
#: order here would disagree with the tabs actually on screen.
_PREVIEW_OVERLAY_FIELDS: tuple[str, ...] = tuple(
    name
    for name in TabSnapshot.model_fields
    if name not in TAB_IDENTITY_FIELDS and name not in TAB_STRUCTURE_FIELDS
)


def _capture_before_import(family_id: Any, current_user: Any) -> Callable[[], None]:
    """A callable that records a family's present state, once, before an import.

    An import overwrites a family wholesale, so the state it replaces must be
    restorable afterwards. That state is usually the newest version already,
    and then nothing is written: an unchanged capture writes nothing, whatever
    its kind. When it is not (a dashboard imported before versioning existed,
    or changed by a write that does not capture), the import would otherwise
    destroy the one state nobody recorded.

    Returned rather than run, so a path that learns only mid-way whether it
    writes at all (a kept family gaining the tabs it lacks) runs it at its
    first write, and an import that changes nothing records nothing.
    """
    done = False

    def capture() -> None:
        nonlocal done
        if not done:
            done = True
            _capture_version_quietly(family_id, current_user, kind="explicit")

    return capture


def _capture_import(family_id: Any, current_user: Any) -> None:
    """Record the state an import produced, as an ``import`` version.

    Anchored on the family's main tab and taken once per import, after every
    tab is written, so a multi-tab import is one entry rather than one per tab.
    """
    _capture_version_quietly(family_id, current_user, kind="import")


def _overlay_version(
    dashboard_dict: dict,
    live_doc: dict,
    dashboard_id: PyObjectId,
    version_id: str,
) -> tuple[dict, dict | None]:
    """Return ``dashboard_dict`` with a version's content laid over it.

    Also returns the version's main tab, for the settings a child tab inherits
    from it (None when it holds none, as in a record from before they were
    snapshotted).

    Raises 404 when the version is unknown, belongs to another dashboard
    family, or predates this tab — a caller must not be able to read another
    project's snapshot by pairing a dashboard they can see with a guessed
    ``version_id``.
    """
    record = version_store.get_version(version_id)
    if not record:
        raise HTTPException(status_code=404, detail="Version not found.")

    family_id = versioning.resolve_family_id(live_doc)
    if family_id is None or record.get("family_id") != str(family_id):
        raise HTTPException(
            status_code=404, detail="That version does not belong to this dashboard."
        )

    tab = next(
        (t for t in (record.get("tabs") or []) if t.get("dashboard_id") == str(dashboard_id)),
        None,
    )
    if tab is None:
        raise HTTPException(
            status_code=404,
            detail="This tab did not exist at that version.",
        )

    merged = dict(dashboard_dict)
    for field in _PREVIEW_OVERLAY_FIELDS:
        if field in tab:
            merged[field] = tab[field]
    # Shown as a restore would write it: with today's logo URLs, since the
    # logo bytes are not versioned.
    if "brand_theme" in tab:
        merged["brand_theme"] = versioning.restorable_brand_theme(
            tab["brand_theme"], live_doc.get("brand_theme")
        )

    main_tab = next((t for t in (record.get("tabs") or []) if t.get("is_main_tab")), None)

    # Everything the banner needs, so the client does not need a second call.
    merged["preview"] = {
        "version_id": record.get("version_id"),
        "seq": record.get("seq"),
        "label": record.get("label"),
        "kind": record.get("kind"),
        "pinned": bool(record.get("pinned", False)),
        "created_at": record.get("created_at"),
        "author_email": record.get("author_email"),
        # What the banner says about the data: how many collections this
        # version can show as they were, and how many only as they are now.
        "data_version_kinds": versioning.count_data_version_kinds(
            record.get("data_collections") or []
        ),
    }
    return merged, main_tab


def _public_lock(dashboard_doc: dict) -> dict | None:
    """The published lock freezing this dashboard, trimmed for the client, or None."""
    lock = dashboard_lock(dashboard_doc)
    if lock is None:
        return None
    return {
        "locked_at": lock.get("locked_at"),
        "reason": lock.get("reason"),
        "source": lock.get("source"),
    }


@dashboards_endpoint_router.get("/get/{dashboard_id}")
async def get_dashboard(
    dashboard_id: PyObjectId,
    version_id: str | None = None,
    current_user: User = Depends(get_user_or_anonymous),
):
    """
    Fetch dashboard data related to a dashboard ID.
    Now uses project-based permissions instead of dashboard-specific permissions.
    For child tabs, includes parent_dashboard_title for header display.

    ``version_id`` renders a past version instead of the live content. Only
    content is overlaid — ``permissions``, ``is_public``, ``project_id`` and
    the realtime config always come from the live document, so a stale
    snapshot can never widen access.
    """
    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(
            status_code=404, detail=f"Dashboard with ID '{dashboard_id}' not found."
        )

    project_id = dashboard_data.get("project_id")
    if not project_id:
        raise HTTPException(status_code=500, detail="Dashboard is not associated with a project.")

    if not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(
            status_code=403, detail="You don't have permission to access this dashboard."
        )

    dashboard = DashboardData.from_mongo(dashboard_data)
    dashboard_dict = dashboard.model_dump()

    # Overlay a past version's content, if one was asked for. Done here so
    # everything downstream — the MultiQC prewarm check, the ObjectId
    # normalisation — sees the state that will actually be rendered.
    previewing = bool(version_id)
    preview_main: dict | None = None
    if version_id:
        dashboard_dict, preview_main = _overlay_version(
            dashboard_dict, dashboard_data, dashboard_id, version_id
        )

    # For child tabs, fetch parent dashboard title for header display
    parent_title = get_parent_dashboard_title(dashboard_dict)
    if parent_title:
        dashboard_dict["parent_dashboard_title"] = parent_title

    # A child tab without its own brand is drawn in its main tab's. Sent apart
    # from `brand_theme` so the editor's next save doesn't write a copy of it
    # into this tab, which would then miss later changes to the main tab's.
    if not dashboard_dict.get("brand_theme"):
        dashboard_dict["inherited_brand_theme"] = family_brand_theme(dashboard_dict)
    # Same rule for category colours: the main tab's, sent apart from the tab's
    # own so a save never freezes a copy of them here.
    dashboard_dict["inherited_category_colors"] = family_category_colors(dashboard_dict)

    # A child tab previewed at a past version inherits from its main tab as it
    # was then, or the preview mixes that version's tiles with today's brand.
    # Only where the version recorded the setting; an older record says nothing
    # about it, so the live inheritance stands.
    if preview_main is not None and dashboard_dict.get("parent_dashboard_id"):
        if "brand_theme" in preview_main and not dashboard_dict.get("brand_theme"):
            # `inherited_brand_theme` was just read from the live main tab,
            # which holds the logo URLs to keep.
            dashboard_dict["inherited_brand_theme"] = versioning.restorable_brand_theme(
                preview_main["brand_theme"], dashboard_dict.get("inherited_brand_theme")
            )
        if "category_colors" in preview_main:
            dashboard_dict["inherited_category_colors"] = preview_main["category_colors"] or None

    # Surface the project's realtime config so the React viewer can decide
    # whether to mount the RealtimeIndicator. A project without
    # ``realtime.enabled = true`` should never show live-update UI.
    project_doc = projects_collection.find_one({"_id": ObjectId(project_id)})
    realtime_cfg = (project_doc or {}).get("realtime")
    if realtime_cfg:
        dashboard_dict["project_realtime"] = {
            "enabled": bool(realtime_cfg.get("enabled", False)),
            "debounce_ms": int(realtime_cfg.get("debounce_ms", 1000)),
        }
    else:
        dashboard_dict["project_realtime"] = {"enabled": False, "debounce_ms": 1000}

    # Fire-and-forget prewarm: if this dashboard has any MultiQC components,
    # dispatch a Celery task that pre-renders them all into Redis. The task
    # is idempotent (skips already-cached entries), so repeated GETs from
    # multiple users don't pile up real work — they each enqueue a task that
    # mostly no-ops. Cold viewer load drops from ~14 s to <1 s once warm.
    # Not while previewing: the task re-reads the live document, so it would
    # warm current data for a historical view — cost with no benefit.
    has_multiqc = not previewing and any(
        m.get("component_type") == "multiqc" for m in (dashboard_dict.get("stored_metadata") or [])
    )
    if has_multiqc:
        try:
            from depictio.api.celery_app import prewarm_multiqc_dashboard

            prewarm_multiqc_dashboard.delay(str(dashboard_id))
        except Exception as e:
            logger.warning(f"get_dashboard: prewarm dispatch failed for {dashboard_id}: {e}")

    dashboard_dict["published_lock"] = _public_lock(dashboard_data)
    # Told to the client so Code Mode is offered to exactly those the server lets in.
    dashboard_dict["can_run_code"] = can_run_figure_code(current_user, project_id, dashboard_data)

    return convert_objectid_to_str(dashboard_dict)


@dashboards_endpoint_router.get("/init/{dashboard_id}")
async def init_dashboard(
    dashboard_id: PyObjectId,
    current_user: User = Depends(get_user_or_anonymous),
):
    """
    Dashboard initialization endpoint - returns ONLY dashboard-specific data.

    Project-wide data (dc_configs, column_specs, delta_locations) should be
    fetched separately via /projects/get/from_id endpoint for better caching.

    Returns:
        dict: Dashboard-specific initialization data
            {
                "dashboard": DashboardData (layout, metadata, notes, title),
                "project_id": str,
                "user_permissions": {level, can_edit, can_delete, can_run_code}
            }
    """
    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(
            status_code=404, detail=f"Dashboard with ID '{dashboard_id}' not found."
        )

    project_id = dashboard_data.get("project_id")
    if not project_id:
        raise HTTPException(status_code=500, detail="Dashboard is not associated with a project.")

    if not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(
            status_code=403, detail="You don't have permission to access this dashboard."
        )

    dashboard = DashboardData.from_mongo(dashboard_data)

    from depictio.api.v1.endpoints.projects_endpoints.utils import (
        get_project_with_delta_locations,
    )

    project_data = await get_project_with_delta_locations(project_id, current_user)

    user_permission_level = "viewer"

    # In single user mode, always grant owner permissions
    if settings.auth.is_single_user_mode:
        user_permission_level = "owner"
        logger.info("✅ Single user mode: Granting owner permissions")
    else:
        # Multi-user mode: highest of the direct and group role on the project
        # (public / "*" only ever floor at viewer, which is the default).
        group_ids = get_user_group_ids(current_user.id)
        user_permission_level = (
            resolve_effective_role(project_data, current_user, group_ids) or "viewer"
        )

        # Fallback: check dashboard-level permissions (covers demo/public mode where
        # users own dashboards they created but are not project-level owners)
        if user_permission_level == "viewer":
            dashboard_role = resolve_effective_role(dashboard_data, current_user, group_ids)
            if dashboard_role in ("owner", "editor"):
                user_permission_level = dashboard_role
                logger.info(
                    f"✅ Granting {dashboard_role} via dashboard-level permissions "
                    f"for user {current_user.id}"
                )

    dashboard_dict = dashboard.model_dump()

    # For child tabs, fetch parent dashboard title for header display
    parent_title = get_parent_dashboard_title(dashboard_dict)
    if parent_title:
        dashboard_dict["parent_dashboard_title"] = parent_title

    # A child tab without its own brand is drawn in its main tab's. Sent apart
    # from `brand_theme` so the editor's next save doesn't write a copy of it
    # into this tab, which would then miss later changes to the main tab's.
    if not dashboard_dict.get("brand_theme"):
        dashboard_dict["inherited_brand_theme"] = family_brand_theme(dashboard_dict)
    # Same rule for category colours: the main tab's, sent apart from the tab's
    # own so a save never freezes a copy of them here.
    dashboard_dict["inherited_category_colors"] = family_category_colors(dashboard_dict)

    # A published dashboard is read-only for everyone: the role stays as it is,
    # but the client is told it can neither edit nor delete.
    published_lock = _public_lock(dashboard_data)
    is_frozen = published_lock is not None

    response = {
        "dashboard": dashboard_dict,
        "project_id": str(project_id),
        "published_lock": published_lock,
        "user_permissions": {
            "level": user_permission_level,
            "can_edit": user_permission_level in ["owner", "editor"] and not is_frozen,
            "can_delete": user_permission_level == "owner" and not is_frozen,
            "can_run_code": can_run_figure_code(current_user, project_id, dashboard_data),
        },
    }

    return convert_objectid_to_str(response)


@dashboards_endpoint_router.get("/list")
async def list_dashboards(
    include_child_tabs: bool = False,
    family_of: PyObjectId | None = None,
    current_user: User = Depends(get_user_or_anonymous),
):
    """
    Fetch a list of dashboards for the current user.

    Args:
        include_child_tabs: If True, includes child tabs in addition to main dashboards.
                           If False (default), returns only main dashboards.
        family_of: Any tab id: only that tab's family (main tab + child tabs) is
                   listed, under the same project access. Empty when the tab is
                   unknown or out of reach.
    """
    result = load_dashboards_from_db(
        owner=current_user.id,
        admin_mode=False,
        user=current_user,
        include_child_tabs=include_child_tabs,
        family_of=family_of,
    )

    if not result["success"]:
        raise HTTPException(status_code=404, detail=result["message"])

    return result["dashboards"]


@dashboards_endpoint_router.get("/list_all")
async def list_all_dashboards(
    include_child_tabs: bool = False,
    current_user: User = Depends(get_user_or_anonymous),
):
    """Fetch a list of all dashboards (admin only).

    Tolerates missing tokens (single-user / public mode) so the React admin
    "Dashboards" tab loads — the inline ``is_admin`` gate below still blocks
    non-admin users.

    By default returns only main-tab dashboards (so multi-tab projects show
    up once). Pass ``?include_child_tabs=true`` to also surface every child
    tab — used by the /admin project panel to list the full dashboard
    tree under each seed project.
    """
    if not current_user.is_admin:
        raise HTTPException(status_code=401, detail="Current user is not an admin.")

    result = load_dashboards_from_db(
        owner=current_user.id,
        admin_mode=True,
        include_child_tabs=include_child_tabs,
    )

    if not result["success"]:
        raise HTTPException(status_code=404, detail=result["message"])

    return result["dashboards"]


@dashboards_endpoint_router.post("/edit/{dashboard_id}")
async def edit_dashboard(
    dashboard_id: PyObjectId,
    data: dict,
    current_user: User = Depends(get_current_user),
):
    """
    Edit a dashboard's properties (title, subtitle, icon, icon_color, workflow_system).

    Does NOT allow changing project_id. Uses project-based permissions (editor level required).

    Args:
        dashboard_id: The dashboard ID to edit.
        data: Dictionary with fields to update. Allowed fields:
            - title: Dashboard title (required if provided)
            - subtitle: Dashboard subtitle (optional)
            - icon: Icon identifier (optional)
            - icon_color: Icon color (optional)
            - workflow_system: Workflow system (optional)
    """
    # Allowed fields to update (project_id is explicitly NOT allowed)
    allowed_fields = {"title", "subtitle", "icon", "icon_color", "workflow_system"}
    update_data = {k: v for k, v in data.items() if k in allowed_fields}

    if not update_data:
        raise HTTPException(status_code=400, detail="No valid fields provided for update.")

    # Validate title is not empty if provided
    if "title" in update_data and not update_data["title"]:
        raise HTTPException(status_code=400, detail="Dashboard title cannot be empty.")

    dashboard = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard:
        raise HTTPException(
            status_code=404, detail=f"Dashboard with ID '{dashboard_id}' not found."
        )

    project_id = dashboard.get("project_id")
    if not project_id:
        raise HTTPException(status_code=500, detail="Dashboard is not associated with a project.")

    if not check_dashboard_mutation_permission(dashboard, current_user, "editor"):
        raise HTTPException(
            status_code=403, detail="You don't have permission to edit this dashboard."
        )

    assert_dashboard_unlocked(dashboard)

    # Before the write, and only now that the caller is known to be an editor.
    _ensure_baseline_quietly(dashboard_id, current_user)

    result = dashboards_collection.find_one_and_update(
        {"dashboard_id": dashboard_id},
        {"$set": update_data},
        return_document=True,
    )

    if result:
        # A rename is content. Captured after the write, so the version holds
        # the new title and the entry before it holds the old one — which is
        # what makes the rename undoable from the timeline. `auto`, so a rename
        # burst coalesces like any other edit.
        _capture_version_quietly(dashboard_id, current_user)
        return {
            "message": "Dashboard updated successfully.",
            "updated_fields": list(update_data.keys()),
        }
    else:
        raise HTTPException(status_code=500, detail="Failed to update dashboard.")


def _resolve_copy_source(
    claimed: Any, project_id: Any, save_payload: dict[str, Any]
) -> dict[str, str] | None:
    """The `copied_from` a new dashboard may carry (#1584), or None.

    Only a main tab records a source, the source must be a main tab of the same
    project, and its title is read here, never taken from the client. A source
    that does not check out is dropped silently: a duplicate still saves.
    """
    if not isinstance(claimed, dict) or save_payload.get("parent_dashboard_id"):
        return None
    try:
        source_id = ObjectId(str(claimed.get("dashboard_id")))
    except Exception:
        return None
    source = dashboards_collection.find_one(
        {"dashboard_id": source_id, "project_id": ObjectId(str(project_id))},
        {"title": 1, "is_main_tab": 1},
    )
    if not source or source.get("is_main_tab") is False:
        return None
    return {"dashboard_id": str(source_id), "title": str(source.get("title") or "")}


@dashboards_endpoint_router.post("/save/{dashboard_id}")
async def save_dashboard(
    dashboard_id: PyObjectId,
    data: DashboardData,
    force_screenshot: bool = False,
    current_user: User = Depends(get_user_or_anonymous),
):
    """Check if an entry with the same dashboard_id exists, if not, insert, if yes, update."""
    # Allow anonymous users in single-user mode (they have admin privileges)
    if hasattr(current_user, "is_anonymous") and current_user.is_anonymous:
        if not settings.auth.is_single_user_mode:
            raise HTTPException(
                status_code=403,
                detail="Anonymous users cannot create or modify dashboards. Please login to continue.",
            )

    existing_dashboard = dashboards_collection.find_one({"dashboard_id": dashboard_id})

    # Bump server-side so the dashboard listing's `?v=last_saved_ts` cache-bust
    # actually advances on every save. The React client persists whatever it
    # last loaded, which leaves the timestamp frozen between editor sessions —
    # browsers then keep showing the stale thumbnail PNG. (The Dash save path
    # bumps the same field; see dashboards_endpoints/routes.py:3705 etc.)
    save_payload = data.mongo()
    refuse_new_figure_code(save_payload.get("stored_metadata"), current_user)
    save_payload["last_saved_ts"] = utc_now_str()

    # `_id` is immutable in MongoDB, and `MongoModel.ensure_id` mints a fresh
    # one whenever the payload omits it (the React `createDashboard` shape
    # does). `$set`-ting that regenerated value makes the update fail outright
    # with "the (immutable) field '_id' was found to have been altered", so it
    # must never appear in an update to an existing document. On insert we pin
    # it to `dashboard_id`, matching the `_id == dashboard_id` invariant the
    # import paths call out as CRITICAL (see the YAML/JSON import routes).
    save_payload.pop("_id", None)

    # Read-time only: a child tab's main-tab brand, resolved on every GET.
    # Stored, it would freeze a copy that later changes to the main tab miss.
    save_payload.pop("inherited_brand_theme", None)
    save_payload.pop("inherited_category_colors", None)
    # Read-time only too: the lock lives on the project, and a save must never
    # write one (or clear one) onto the dashboard.
    save_payload.pop("published_lock", None)
    # Read-time only too: whether the caller may run figure code here.
    save_payload.pop("can_run_code", None)
    # Written only by the shared-labels route: the editor round-trips the
    # whole document, so saving it here would undo labels shared since the
    # editor loaded the dashboard.
    save_payload.pop("shared_labels", None)
    # Written only by the report-layer route, and revision-stamped: a `/save`
    # of a document the editor loaded earlier would both undo a colleague's
    # report text and reset the layer to a stale revision.
    save_payload.pop("report_layer", None)

    # `creation_time` is write-once: the client round-trips the whole dashboard
    # document, so trusting its payload would let a save clobber (or invent) the
    # creation date and make both columns show the same value — issue #932.
    save_payload["creation_time"] = preserved_creation_time(
        existing_dashboard,
        (existing_dashboard or {}).get("dashboard_id") or dashboard_id,
        save_payload["last_saved_ts"],
    )

    # `screenshot_ts` is owned by the screenshot worker, but the client
    # round-trips the whole document and the model defaults the field to "".
    # Without this the save would blank the thumbnail cache-buster, so the
    # listing would re-cache stale PNG bytes under an unversioned URL.
    if existing_dashboard and not save_payload.get("screenshot_ts"):
        save_payload.pop("screenshot_ts", None)

    # `source_key` belongs to the YAML import. A client that never loaded it would
    # save None over it, and a duplicate round-trips its source's key, which would
    # make the next refresh of that source pick either copy.
    save_payload.pop("source_key", None)
    # `template_origin` is provenance the template import writes; a client that
    # never loaded it would blank it, and one that did could forge it.
    save_payload.pop("template_origin", None)
    # `copied_from` is provenance too (#1584): only a creation may name its
    # source, and the server checks it. A later save never changes it.
    claimed_source = save_payload.pop("copied_from", None)
    # Logo URLs round-trip signed (GET answers carry exp/sig for the <img>
    # tags); stored, the signature would expire. Keep the stable unsigned URL.
    if save_payload.get("brand_theme"):
        _strip_logo_signatures(save_payload["brand_theme"])

    if existing_dashboard:
        project_id = existing_dashboard.get("project_id")
        if not project_id:
            raise HTTPException(
                status_code=500, detail="Dashboard is not associated with a project."
            )

        if not check_dashboard_mutation_permission(existing_dashboard, current_user, "editor"):
            raise HTTPException(
                status_code=403, detail="You don't have permission to update this dashboard."
            )

        assert_dashboard_unlocked(existing_dashboard)

        # The dashboard's own owner may save it without being an editor of the
        # project (a copy a viewer made), but not bring in code to run.
        refuse_figure_code_without_rights(
            save_payload.get("stored_metadata"), current_user, project_id, existing_dashboard
        )

        # Visibility, permissions and project binding all have dedicated,
        # owner-gated paths (project visibility toggle, creation-time
        # stamping, no-move rule shared with /edit). The client round-trips
        # the whole document, so leaving them in the payload would let any
        # editor rewrite them — mass-assignment.
        save_payload.pop("is_public", None)
        save_payload.pop("permissions", None)
        save_payload.pop("project_id", None)

        # Seed the ledger with the pre-write state, once per family. Every
        # other capture runs *after* a write and so describes a state the user
        # has already moved to; without this, the state being edited right now
        # is the one state no version can ever restore. No-ops from the second
        # save onwards, and runs only once the caller is known to be an editor.
        versioning.ensure_baseline_quietly(dashboard_id, author=current_user)

        result = dashboards_collection.find_one_and_update(
            {"dashboard_id": dashboard_id},
            {"$set": save_payload},
            return_document=True,
        )
    else:
        project_id = save_payload.get("project_id")
        if not project_id:
            raise HTTPException(
                status_code=422, detail="Dashboard is not associated with a project."
            )
        # Creating (or duplicating) a dashboard requires at least read access
        # to the target project; without this, any caller could write into a
        # project it cannot even see.
        if not check_project_permission(project_id, current_user, "viewer"):
            raise HTTPException(
                status_code=403,
                detail="You don't have permission to create a dashboard in this project.",
            )
        # In a published project only a visitor's own copy may be created.
        assert_dashboard_creation_allowed(
            project_id, current_user, save_payload.get("parent_dashboard_id")
        )
        # Visibility is project-driven: dashboards are born with their
        # project's flag, whatever the client sent.
        save_payload["is_public"] = get_project_visibility(project_id)
        copied_from = _resolve_copy_source(claimed_source, project_id, save_payload)
        if copied_from:
            save_payload["copied_from"] = copied_from
        # Ownership is the server's too: a client could otherwise create a
        # dashboard owned by anyone it names (or by nobody), and owners are
        # who may change it.
        save_payload["permissions"] = _creation_permissions(
            current_user, save_payload.get("parent_dashboard_id"), project_id
        )
        # The creator owns the new dashboard (see `_creation_permissions`).
        refuse_figure_code_without_rights(
            save_payload.get("stored_metadata"),
            current_user,
            project_id,
            {"project_id": project_id, "permissions": save_payload["permissions"]},
        )

        result = dashboards_collection.find_one_and_update(
            {"dashboard_id": dashboard_id},
            # `$setOnInsert` applies only when this upsert actually inserts, so
            # the new document keeps the `_id == dashboard_id` invariant while
            # a concurrent save that finds an existing doc still never touches
            # the immutable field.
            {"$set": save_payload, "$setOnInsert": {"_id": dashboard_id}},
            upsert=True,
            return_document=True,
        )

    if result:
        message = (
            "Dashboard data updated successfully."
            if result.get("dashboard_id", None) == dashboard_id
            else "Dashboard data inserted successfully."
        )
        logger.info(message)

        # Convert dashboard_id to string to ensure proper JSON serialization
        dashboard_id_str = str(dashboard_id)

        # Snapshot the tab family into the version ledger. Runs *after* the
        # write and re-reads from Mongo, so the version holds exactly what a
        # subsequent GET would return rather than whatever the client sent.
        #
        # `force_screenshot` is only ever set by the editor's explicit Save
        # button — autosaves omit it — so it doubles as a free "the user meant
        # this one" signal, marking a version that never coalesces away. The
        # autosave has usually written the same content already; the click
        # then seals that version (see `seal` in capture_dashboard_version).
        #
        # A dashboard's creation is explicit too. As an autosave it would be
        # the window the creator's first edits fold into, overwriting the
        # created state (a seeded example, an import, a duplicate) for good.
        #
        # capture_quietly swallows everything: a missing version is a lost
        # undo step, a failed save is lost work.
        #
        # A new child tab is part of its family's creation when it comes right
        # after it: a copy saves its main tab, then each tab, one /save each,
        # and must be one version, not one per tab (`fold_creation`).
        created_tab = not existing_dashboard and bool(save_payload.get("parent_dashboard_id"))
        versioning.capture_quietly(
            dashboard_id,
            kind="explicit" if force_screenshot or not existing_dashboard else "auto",
            seal=force_screenshot,
            creation=not existing_dashboard and not created_tab,
            fold_creation=created_tab,
            author=current_user,
        )

        _queue_screenshot(dashboard_id_str, current_user, force=force_screenshot)

        return {"message": message, "dashboard_id": dashboard_id_str}
    else:
        raise HTTPException(status_code=404, detail="Failed to insert or update dashboard data.")


def _creation_permissions(
    current_user: User, parent_dashboard_id: Any, project_id: Any
) -> dict[str, Any]:
    """A new dashboard's permissions, set by the server rather than the client.

    A main tab (a new or duplicated dashboard) is owned by its creator alone,
    the shape the React client sends. A child tab belongs to its family and
    takes its main tab's permissions, which only someone who may edit that main
    tab can add to.
    """
    if parent_dashboard_id:
        parent = dashboards_collection.find_one(
            {"dashboard_id": ObjectId(str(parent_dashboard_id))},
            {"permissions": 1, "project_id": 1},
        )
        if parent is None or str(parent.get("project_id")) != str(project_id):
            raise HTTPException(
                status_code=422, detail="A tab's parent dashboard must exist in its project."
            )
        if not check_dashboard_mutation_permission(parent, current_user, "editor"):
            raise HTTPException(
                status_code=403, detail="You don't have permission to add a tab to this dashboard."
            )
        return parent.get("permissions") or {"owners": [], "editors": [], "viewers": []}
    return {
        "owners": [
            {
                "_id": ObjectId(str(current_user.id)),
                "email": current_user.email,
                "is_admin": bool(getattr(current_user, "is_admin", False)),
            }
        ],
        "editors": [],
        "viewers": [],
    }


def _queue_screenshot(dashboard_id_str: str, current_user: Any, *, force: bool) -> None:
    """Auto-queue screenshot regeneration after a write, never raising.

    Keeps /dashboards and any other listing surface on the latest dashboard
    state. The `_should_enqueue_screenshot` debounce throttles implicit
    auto-saves (drag/resize/rename produce a save burst each); an explicit
    Save click, and a version restore, pass `force` to bypass the 1h window
    and always regenerate.
    """
    try:
        if settings.performance.screenshots_enabled and (
            force or _should_enqueue_screenshot(dashboard_id_str)
        ):
            # Lazy import keeps API startup independent of the worker
            # module; broad except so a Celery/broker outage never
            # breaks the save response itself.
            from depictio.api.celery_app import generate_dashboard_screenshot_dual

            user_id = str(getattr(current_user, "id", "") or "")
            # `force=True` on explicit Save also bypasses the celery
            # task's own active-task dedup, so a Save mid-Playwright
            # doesn't silently drop the new state.
            generate_dashboard_screenshot_dual.delay(dashboard_id_str, user_id, force=force)
            logger.debug(
                "Queued screenshot regeneration for dashboard %s (force=%s)",
                dashboard_id_str,
                force,
            )
        else:
            logger.debug(f"Skipping screenshot enqueue for {dashboard_id_str}: recent PNG exists")
    except Exception as exc:  # noqa: BLE001 (non-fatal best-effort dispatch)
        logger.warning(f"Could not queue screenshot for {dashboard_id_str}: {exc}")


def _require_dashboard_editor(dashboard_id: PyObjectId, current_user: User) -> dict:
    """The dashboard document, or the right HTTP error. Editor rights required."""
    if hasattr(current_user, "is_anonymous") and current_user.is_anonymous:
        if not settings.auth.is_single_user_mode:
            raise HTTPException(
                status_code=403,
                detail="Anonymous users cannot modify dashboards. Please login to continue.",
            )

    dashboard = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard:
        raise HTTPException(status_code=404, detail="Dashboard not found.")
    project_id = dashboard.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "editor"):
        raise HTTPException(
            status_code=403, detail="You don't have permission to update this dashboard."
        )
    return dashboard


def _require_dashboard_content_editor(dashboard_id: PyObjectId, current_user: User) -> dict:
    """`_require_dashboard_editor`, plus a 409 when the dashboard is published.

    For routes that change what the dashboard shows. Comments reuse the plain
    editor check, since discussing a published dashboard stays allowed.
    """
    dashboard = _require_dashboard_editor(dashboard_id, current_user)
    assert_dashboard_unlocked(dashboard)
    return dashboard


def _strip_logo_signatures(brand_theme: dict | None) -> dict | None:
    """Drop the short-lived ``exp``/``sig`` params from a brand theme's logo URLs.

    GET answers carry a signed logo URL (an ``<img>`` tag cannot authenticate),
    and the editor round-trips what it loaded back through ``/save`` and
    ``/appearance``: storing it would freeze an expired signature into the
    document. The stored URL stays unsigned; every render mints a fresh
    signature client-side.
    """
    if not brand_theme:
        return brand_theme
    for field in ("logo_url", "logo_url_dark"):
        url = brand_theme.get(field)
        if url:
            brand_theme[field] = signed_media.strip_signature(url)
    return brand_theme


@dashboards_endpoint_router.patch("/appearance/{dashboard_id}")
async def update_dashboard_appearance(
    dashboard_id: PyObjectId,
    brand_theme: BrandTheme,
    current_user: User = Depends(get_user_or_anonymous),
):
    """Replace a dashboard's brand override with ``brand_theme``.

    Appearance edits used to ride the full-document `/save`, which is
    last-writer-wins: opening the settings drawer while a layout save was in
    flight could resurrect a stale grid. This touches one field, so the two
    can't fight. An empty theme clears the override (the dashboard inherits
    the instance branding again).
    """
    _require_dashboard_content_editor(dashboard_id, current_user)

    payload = brand_theme.model_dump(exclude_none=True)
    _strip_logo_signatures(payload)
    update = {"$set": {"brand_theme": payload}} if payload else {"$unset": {"brand_theme": ""}}
    # Before the write, as for every route that bypasses `/save`: on a family
    # with no history, the look being replaced would otherwise be the one state
    # no version holds.
    _ensure_baseline_quietly(dashboard_id, current_user)
    dashboards_collection.update_one({"dashboard_id": dashboard_id}, update)
    logger.info(f"Dashboard {dashboard_id} appearance updated ({len(payload)} field(s))")
    # The brand theme is part of a snapshot, so this is an edit the timeline
    # must be able to undo, like any other.
    _capture_version_quietly(dashboard_id, current_user)
    return {"brand_theme": payload or None}


@dashboards_endpoint_router.post("/upload_logo/{dashboard_id}")
async def upload_dashboard_logo(
    dashboard_id: PyObjectId,
    file: UploadFile = File(...),
    current_user: User = Depends(get_user_or_anonymous),
):
    """Store a dashboard logo image and stamp it on the document's brand theme.

    Asset write and field update happen in one ownership-checked call so the
    stored URL can never point at an image that was rejected. Removal goes
    through `/appearance` (`logo_mode: "inherit"` or `"none"`); the stored
    bytes are simply overwritten by the next upload for this dashboard.

    Validation is the shared one from `services/branding.py` — same PNG/JPEG/
    WebP + magic-byte + 2MB rules as the instance logo, deliberately not a
    second copy that can drift.
    """
    dashboard = _require_dashboard_content_editor(dashboard_id, current_user)

    content = await file.read()
    try:
        validate_logo_upload(file.content_type, content)
    except ValueError as exc:
        raise HTTPException(status_code=415, detail=str(exc))

    # One asset per dashboard, keyed by its id, so a replacement overwrites the
    # previous bytes.
    logo_url = store_logo_asset(dashboard_logo_key(dashboard_id), content, file.content_type)
    theme = BrandTheme(**(dashboard.get("brand_theme") or {}))
    theme.logo_url = logo_url
    # An upload is an unambiguous "use this logo", so it also lifts a prior
    # "inherit the instance logo" / "no logo" choice.
    theme.logo_mode = "custom"
    dashboards_collection.update_one(
        {"dashboard_id": dashboard_id},
        {"$set": {"brand_theme": theme.model_dump(exclude_none=True)}},
    )
    logger.info(f"Dashboard {dashboard_id} logo updated ({len(content)} bytes)")
    # No version capture: the bytes live in `branding_assets`, which no snapshot
    # holds, and the next capture of the family absorbs the URL change.
    # Signed for the <img> preview: the caller's session rides the fetch, not
    # the image tag. The document keeps the unsigned URL.
    return {
        "logo_url": signed_media.append_signature(logo_url, SCOPE_DASHBOARD_LOGO, str(dashboard_id))
    }


@dashboards_endpoint_router.get("/logo/{dashboard_id}")
async def get_dashboard_logo(
    dashboard_id: PyObjectId,
    exp: str | None = Query(None, description="Expiry of the URL signature (unix seconds)"),
    sig: str | None = Query(None, description="HMAC over the dashboard id and expiry"),
    current_user: User | None = Depends(optional_media_viewer),
):
    """Serve a dashboard's stored logo.

    Previously unauthenticated (matching `/static/dashboard_logos`): the image
    is one an editor deliberately put on a dashboard, so anyone could read it
    for any dashboard, private ones included. Now a caller needs viewer access
    to the dashboard's project, or a valid short-lived signature (minted by
    ``POST /dashboards/logo/sign``, since ``<img>`` tags cannot send an
    Authorization header). Anonymous callers are served only when the project
    is public, which keeps the public/demo viewer working.
    """
    if not signed_media.verify(SCOPE_DASHBOARD_LOGO, str(dashboard_id), exp, sig):
        if current_user is None:
            raise HTTPException(status_code=401, detail="Authentication required.")
        dashboard = dashboards_collection.find_one(
            {"dashboard_id": dashboard_id}, {"project_id": 1}
        )
        if not dashboard or not dashboard.get("project_id"):
            raise HTTPException(status_code=404, detail="No logo stored for this dashboard.")
        if not check_project_permission(dashboard["project_id"], current_user, "viewer"):
            raise HTTPException(status_code=403, detail="No access to this dashboard logo.")

    asset = read_logo_asset(dashboard_logo_key(dashboard_id))
    if asset is None:
        raise HTTPException(status_code=404, detail="No logo stored for this dashboard.")
    content, content_type = asset
    return Response(
        content=content,
        media_type=content_type,
        headers={"Cache-Control": LOGO_CACHE_CONTROL},
    )


@dashboards_endpoint_router.post("/logo/sign")
async def sign_dashboard_logos(
    payload: dict,
    current_user: User = Depends(get_user_or_anonymous),
):
    """Signed logo URLs for a batch of dashboards.

    ``<img>`` tags cannot carry the caller's Authorization header, so the
    viewer swaps the stored logo URLs for signed ones here. Each dashboard is
    authorized like reading it (viewer on its project); denied ids are omitted.
    """
    dashboard_ids = (payload or {}).get("dashboard_ids")
    if not isinstance(dashboard_ids, list) or len(dashboard_ids) > 100:
        raise HTTPException(status_code=400, detail="dashboard_ids list required (max 100).")
    urls: dict[str, str] = {}
    for raw in dict.fromkeys(str(d) for d in dashboard_ids if d):
        try:
            dashboard_oid = PyObjectId(raw)
        except Exception:
            continue
        dashboard = dashboards_collection.find_one(
            {"dashboard_id": dashboard_oid}, {"project_id": 1}
        )
        if not dashboard or not dashboard.get("project_id"):
            continue
        if not check_project_permission(dashboard["project_id"], current_user, "viewer"):
            continue
        key = dashboard_logo_key(dashboard_oid)
        query = signed_media.signed_query(SCOPE_DASHBOARD_LOGO, str(dashboard_oid))
        # Same version-aware prefix `logo_asset_url` builds the stored URLs with.
        base_url = logo_asset_url(key).split("?")[0]
        urls[raw] = f"{base_url}?{query}"
    return {"urls": urls, "expires_in": signed_media.MEDIA_URL_TTL_SECONDS}


@dashboards_endpoint_router.delete("/delete/{dashboard_id}")
async def delete_dashboard(
    dashboard_id: PyObjectId,
    current_user: User = Depends(get_current_user),
):
    """
    Delete a dashboard with the given dashboard ID.
    If the dashboard is a main tab, also delete all child tabs.
    """

    # First, check if the dashboard exists
    dashboard = dashboards_collection.find_one({"dashboard_id": dashboard_id})

    if not dashboard:
        raise HTTPException(
            status_code=404,
            detail=f"Dashboard with ID '{dashboard_id}' not found or access denied.",
        )

    # Authorize via the project-based permission model (owner level, with admin bypass)
    project_id = dashboard.get("project_id")
    if not project_id:
        raise HTTPException(status_code=500, detail="Dashboard is not associated with a project.")

    if not check_dashboard_mutation_permission(dashboard, current_user, "owner"):
        raise HTTPException(
            status_code=404,
            detail=f"Dashboard with ID '{dashboard_id}' not found or access denied.",
        )

    assert_dashboard_unlocked(dashboard)

    # A child tab deleted through this route is the same change as DELETE /tab,
    # so it seeds the family's baseline the same way: on the parent, and before
    # the delete, since a baseline seeded afterwards would not hold the tab.
    if not dashboard.get("is_main_tab", True) and dashboard.get("parent_dashboard_id"):
        _ensure_baseline_quietly(dashboard["parent_dashboard_id"], current_user)

    # Check if this is a main tab - if so, delete all child tabs first
    child_tabs_deleted = 0
    # Collected before the child tabs go, so their comment threads can follow.
    tab_ids_for_threads = [dashboard_id]
    if dashboard.get("is_main_tab", True):
        tab_ids_for_threads += [
            d["dashboard_id"]
            for d in dashboards_collection.find(
                {"parent_dashboard_id": dashboard_id}, {"dashboard_id": 1}
            )
        ]
        # Delete all child tabs
        child_result = dashboards_collection.delete_many({"parent_dashboard_id": dashboard_id})
        child_tabs_deleted = child_result.deleted_count
        logger.info(f"Deleted {child_tabs_deleted} child tabs for dashboard {dashboard_id}")

    # Delete the dashboard itself
    result = dashboards_collection.delete_one({"dashboard_id": dashboard_id})

    if result.deleted_count > 0:
        # The dashboard's uploaded logo has no other referent, so it goes with
        # it rather than sitting in `branding_assets` forever.
        delete_logo_asset(dashboard_logo_key(dashboard_id))
        delete_threads_for_dashboards(tab_ids_for_threads)
        delete_filter_states_for_dashboards(tab_ids_for_threads)
        delete_annotations_for_dashboards(tab_ids_for_threads)
        # Drop the version ledger with the dashboard. Versions are keyed on the
        # family id, so without this every deleted dashboard leaves its whole
        # history — and its sequence counter — behind with nothing able to
        # reach them again, and the retention policy, scoped per family, never
        # prunes it either. Only for a main tab: a child tab's versions belong
        # to the family timeline, which outlives it.
        #
        # Best-effort, and after the delete: leftover history is a storage leak,
        # while a failure here must not leave a deleted dashboard reported as
        # still present.
        if dashboard.get("is_main_tab", True):
            try:
                removed = version_store.delete_family(str(dashboard_id))
                if removed:
                    logger.info(f"Removed {removed} version(s) for dashboard {dashboard_id}")
            except Exception as exc:  # noqa: BLE001 — cleanup must not fail the delete
                logger.warning(f"Could not clear version ledger for {dashboard_id}: {exc}")
            # Its public offline bundle (#1480) goes with it.
            try:
                from depictio.serverless import public_bundle

                public_bundle.drop(str(dashboard_id))
            except Exception as exc:  # noqa: BLE001 — cleanup must not fail the delete
                logger.warning(f"Could not drop the public bundle of {dashboard_id}: {exc}")
        elif dashboard.get("parent_dashboard_id"):
            # A child tab deleted through this route is the same change as
            # DELETE /tab: anchored on the parent, since the deleted tab can no
            # longer resolve its own family, and `explicit` so it never
            # coalesces away.
            _capture_version_quietly(
                dashboard["parent_dashboard_id"], current_user, kind="explicit"
            )

        message = f"Dashboard with ID '{str(dashboard_id)}' deleted successfully."
        if child_tabs_deleted > 0:
            message += f" Also deleted {child_tabs_deleted} child tabs."
        return {"message": message, "child_tabs_deleted": child_tabs_deleted}
    else:
        raise HTTPException(status_code=500, detail="Failed to delete dashboard.")


# ============================================================================
# Tab CRUD Endpoints
# ============================================================================


@dashboards_endpoint_router.patch("/tab/{dashboard_id}")
async def update_tab(
    dashboard_id: PyObjectId,
    data: dict,
    current_user: User = Depends(get_user_or_anonymous),
):
    """
    Update tab properties (title, icon, icon_color, group, main_tab_name).

    For main tabs, you can also update main_tab_name.
    For child tabs, you can update title, tab_icon, tab_icon_color and tab_group.

    Args:
        dashboard_id: The dashboard/tab ID to update
        data: Dictionary with fields to update:
            - title: New tab title (for child tabs or dashboard title for main tabs)
            - tab_icon: Icon name (e.g., "mdi:chart-bar")
            - tab_icon_color: Color for the icon
            - tab_group: Sidebar category name; null or blank ungroups the tab
            - main_tab_name: Custom name for the main tab (main tabs only)
            - show_guide: Offer the Guide page for the whole dashboard (main tabs only)
            - guide_intro: Author note (markdown) atop the Guide (main tabs only)

    Returns:
        Updated dashboard information
    """
    # Allow anonymous users in single-user mode (they have admin privileges)
    if hasattr(current_user, "is_anonymous") and current_user.is_anonymous:
        if not settings.auth.is_single_user_mode:
            raise HTTPException(
                status_code=403,
                detail="Anonymous users cannot modify tabs. Please login to continue.",
            )

    dashboard = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard:
        raise HTTPException(
            status_code=404, detail=f"Dashboard/tab with ID '{dashboard_id}' not found."
        )

    project_id = dashboard.get("project_id")
    if not project_id:
        raise HTTPException(status_code=500, detail="Dashboard is not associated with a project.")

    if not check_dashboard_mutation_permission(dashboard, current_user, "editor"):
        raise HTTPException(status_code=403, detail="You don't have permission to edit this tab.")

    assert_dashboard_unlocked(dashboard)

    # Build update fields based on what was provided
    update_fields: dict[str, Any] = {}

    if "title" in data:
        update_fields["title"] = data["title"]
    if "tab_icon" in data:
        update_fields["tab_icon"] = data["tab_icon"]
    if "tab_icon_color" in data:
        update_fields["tab_icon_color"] = data["tab_icon_color"]
    if "tab_group" in data:
        # Stored as None rather than "" so an emptied field ungroups the tab
        # instead of opening a group with no name.
        update_fields["tab_group"] = str(data["tab_group"] or "").strip() or None

    # main_tab_name can only be set on main tabs
    if "main_tab_name" in data:
        if not dashboard.get("is_main_tab", True):
            raise HTTPException(
                status_code=400,
                detail="main_tab_name can only be set on main tabs, not child tabs.",
            )
        update_fields["main_tab_name"] = data["main_tab_name"]

    # The Guide is a property of the whole dashboard, and the viewer reads it
    # from the main tab — so that is the only document it is written to. A
    # targeted patch rather than the full-document save, because the editor can
    # change it from any tab, not only from the main one.
    guide_fields = {"show_guide", "guide_intro"} & data.keys()
    if guide_fields:
        if not dashboard.get("is_main_tab", True):
            raise HTTPException(
                status_code=400,
                detail="show_guide and guide_intro can only be set on main tabs.",
            )
        if "show_guide" in data:
            update_fields["show_guide"] = data["show_guide"] is not False
        if "guide_intro" in data:
            update_fields["guide_intro"] = str(data["guide_intro"] or "")

    if not update_fields:
        raise HTTPException(status_code=400, detail="No valid fields provided for update.")

    # Anchored on this tab: `resolve_family_id` walks to the parent, so a child
    # tab seeds the family's baseline correctly.
    _ensure_baseline_quietly(dashboard_id, current_user)

    result = dashboards_collection.find_one_and_update(
        {"dashboard_id": dashboard_id},
        {"$set": update_fields},
        return_document=True,
    )

    if result:
        # A version covers the whole tab family, so editing a child tab is
        # recorded against the family and shows up on the parent's timeline.
        _capture_version_quietly(dashboard_id, current_user)
        return {
            "success": True,
            "message": "Tab updated successfully.",
            "dashboard_id": str(dashboard_id),
            "updated_fields": list(update_fields.keys()),
        }
    else:
        raise HTTPException(status_code=500, detail="Failed to update tab.")


@dashboards_endpoint_router.delete("/tab/{dashboard_id}")
async def delete_tab(
    dashboard_id: PyObjectId,
    current_user: User = Depends(get_user_or_anonymous),
):
    """
    Delete a child tab.

    Main tabs cannot be deleted through this endpoint - use the regular
    /delete/{dashboard_id} endpoint which also deletes all child tabs.

    Args:
        dashboard_id: The child tab's dashboard ID to delete

    Returns:
        Success message with deleted tab info
    """
    # Allow anonymous users in single-user mode (they have admin privileges)
    if hasattr(current_user, "is_anonymous") and current_user.is_anonymous:
        if not settings.auth.is_single_user_mode:
            raise HTTPException(
                status_code=403,
                detail="Anonymous users cannot delete tabs. Please login to continue.",
            )

    dashboard = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard:
        raise HTTPException(status_code=404, detail=f"Tab with ID '{dashboard_id}' not found.")

    # Check if this is a main tab - if so, reject the delete
    if dashboard.get("is_main_tab", True):
        raise HTTPException(
            status_code=400,
            detail="Cannot delete main tab through this endpoint. "
            "Use /delete/{dashboard_id} to delete the entire dashboard including all tabs.",
        )

    project_id = dashboard.get("project_id")
    if not project_id:
        raise HTTPException(status_code=500, detail="Tab is not associated with a project.")

    if not check_dashboard_mutation_permission(dashboard, current_user, "editor"):
        raise HTTPException(status_code=403, detail="You don't have permission to delete this tab.")

    assert_dashboard_unlocked(dashboard)

    # Store parent dashboard ID for navigation after delete
    parent_dashboard_id = dashboard.get("parent_dashboard_id")
    tab_title = dashboard.get("title", "Untitled")

    # Must precede the delete: afterwards the tab is gone from the family, so a
    # baseline seeded then would not contain the tab being deleted — which is
    # the only thing anyone would restore this for.
    if parent_dashboard_id:
        _ensure_baseline_quietly(parent_dashboard_id, current_user)

    result = dashboards_collection.delete_one({"dashboard_id": dashboard_id})

    if result.deleted_count > 0:
        delete_threads_for_dashboards([dashboard_id])
        delete_filter_states_for_dashboards([dashboard_id])
        delete_annotations_for_dashboards([dashboard_id])
        # Anchored on the *parent*: the tab is gone, so it can no longer resolve
        # its own family, and a capture addressed to it would find nothing.
        #
        # `explicit` rather than `auto` because losing a tab is the change most
        # worth undoing and must not coalesce into a neighbouring autosave — the
        # entry has to stay steppable-back-to.
        if parent_dashboard_id:
            _capture_version_quietly(parent_dashboard_id, current_user, kind="explicit")
        return {
            "success": True,
            "message": f"Tab '{tab_title}' deleted successfully.",
            "deleted_dashboard_id": str(dashboard_id),
            "parent_dashboard_id": str(parent_dashboard_id) if parent_dashboard_id else None,
        }
    else:
        raise HTTPException(status_code=500, detail="Failed to delete tab.")


@dashboards_endpoint_router.post("/tabs/reorder")
async def reorder_tabs(
    data: dict,
    current_user: User = Depends(get_user_or_anonymous),
):
    """
    Reorder child tabs by updating their tab_order values.

    Main tab always stays at position 0 and cannot be reordered.
    Only child tabs can be reordered.

    Args:
        data: Dictionary with:
            - parent_dashboard_id: The main tab's dashboard ID
            - tab_orders: List of {dashboard_id, tab_order} dicts

    Returns:
        Success message with count of updated tabs
    """
    # Allow anonymous users in single-user mode (they have admin privileges)
    if hasattr(current_user, "is_anonymous") and current_user.is_anonymous:
        if not settings.auth.is_single_user_mode:
            raise HTTPException(
                status_code=403,
                detail="Anonymous users cannot reorder tabs. Please login to continue.",
            )

    parent_dashboard_id = data.get("parent_dashboard_id")
    tab_orders = data.get("tab_orders", [])

    if not parent_dashboard_id:
        raise HTTPException(status_code=400, detail="parent_dashboard_id is required.")

    if not tab_orders:
        raise HTTPException(status_code=400, detail="tab_orders list is required.")

    # Verify parent dashboard exists and is a main tab
    parent_dashboard = dashboards_collection.find_one(
        {"dashboard_id": ObjectId(parent_dashboard_id)}
    )
    if not parent_dashboard:
        raise HTTPException(
            status_code=404, detail=f"Parent dashboard '{parent_dashboard_id}' not found."
        )

    if not parent_dashboard.get("is_main_tab", True):
        raise HTTPException(
            status_code=400,
            detail="The specified dashboard is not a main tab.",
        )

    project_id = parent_dashboard.get("project_id")
    if not project_id:
        raise HTTPException(status_code=500, detail="Dashboard is not associated with a project.")

    if not check_dashboard_mutation_permission(parent_dashboard, current_user, "editor"):
        raise HTTPException(status_code=403, detail="You don't have permission to reorder tabs.")

    assert_dashboard_unlocked(parent_dashboard)

    _ensure_baseline_quietly(parent_dashboard_id, current_user)

    # Perform the reorder
    updated_count = reorder_child_tabs(PyObjectId(parent_dashboard_id), tab_orders)

    # Tab order is content — a snapshot records each tab's `tab_order`, and the
    # content hash covers it — so a reorder that recorded nothing would be
    # restored away silently by the next restore of an older version.
    _capture_version_quietly(ObjectId(parent_dashboard_id), current_user)

    return {
        "success": True,
        "message": f"Reordered {updated_count} tabs successfully.",
        "updated_count": updated_count,
    }


@dashboards_endpoint_router.get("/tabs/{parent_dashboard_id}")
async def get_tabs(
    parent_dashboard_id: PyObjectId,
    current_user: User = Depends(get_user_or_anonymous),
):
    """
    Get all tabs for a dashboard (main tab + child tabs).

    Returns the main tab and all child tabs sorted by tab_order.

    Args:
        parent_dashboard_id: The main tab's dashboard ID

    Returns:
        List of tabs with main tab first, then child tabs ordered by tab_order
    """
    # Get main tab
    main_tab = dashboards_collection.find_one({"dashboard_id": parent_dashboard_id})
    if not main_tab:
        raise HTTPException(status_code=404, detail=f"Dashboard '{parent_dashboard_id}' not found.")

    # Check if this is actually a main tab
    if not main_tab.get("is_main_tab", True):
        raise HTTPException(
            status_code=400,
            detail="The specified dashboard is not a main tab.",
        )

    project_id = main_tab.get("project_id")
    if not project_id:
        raise HTTPException(status_code=500, detail="Dashboard is not associated with a project.")

    if not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(
            status_code=403, detail="You don't have permission to view this dashboard's tabs."
        )

    # Get child tabs
    child_tabs = get_child_tabs(parent_dashboard_id)

    # Build main tab entry - include icon and icon_color for main tab display
    main_tab_entry = {
        "dashboard_id": str(main_tab["dashboard_id"]),
        "title": main_tab.get("title", "Untitled"),
        "tab_order": 0,
        "is_main_tab": True,
        "main_tab_name": main_tab.get("main_tab_name"),
        "tab_icon": main_tab.get("tab_icon"),
        "tab_icon_color": main_tab.get("tab_icon_color"),
        "tab_group": main_tab.get("tab_group"),
        # Dashboard's own icon and color (for main tab to inherit)
        "icon": main_tab.get("icon", "mdi:view-dashboard"),
        "icon_color": main_tab.get("icon_color", "orange"),
        # Workflow info for auto-color derivation
        "workflow_system": main_tab.get("workflow_system"),
        "workflow_catalog": main_tab.get("workflow_catalog"),
    }

    return {
        "success": True,
        "main_tab": main_tab_entry,
        "child_tabs": child_tabs,
        "total_count": 1 + len(child_tabs),
    }


@dashboards_endpoint_router.get("/get_component_data/{dashboard_id}/{component_id}")
async def get_component_data_endpoint(
    dashboard_id: PyObjectId,
    component_id: UUID,
    current_user: User = Depends(get_user_or_anonymous),
):
    """
    Fetch component data related to a component ID using optimized MongoDB aggregation.

    This endpoint uses MongoDB aggregation pipeline to:
    1. Filter by dashboard_id and user permissions
    2. Filter the stored_metadata array to find only the specific component
    3. Return only the component data without loading the full dashboard
    """

    user_id = current_user.id
    logger.debug(f"Current user ID: {user_id}, fetching component: {component_id}")

    # First check if dashboard exists and get project permissions
    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(
            status_code=404, detail=f"Dashboard with ID '{dashboard_id}' not found."
        )

    # Get project_id from dashboard and check project-based permissions
    project_id = dashboard_data.get("project_id")
    if not project_id:
        raise HTTPException(status_code=500, detail="Dashboard is not associated with a project.")

    # Check project-based permissions (viewer level required for reading components)
    if not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(
            status_code=403, detail="You don't have permission to access this dashboard component."
        )

    # Optimized aggregation pipeline to fetch only the specific component
    pipeline = [
        # Stage 1: Match dashboard (permissions already verified above)
        {
            "$match": {
                "dashboard_id": dashboard_id,
            }
        },
        # Stage 2: Project only the filtered component from stored_metadata
        {
            "$project": {
                "_id": 1,
                "dashboard_id": 1,
                "component_metadata": {
                    "$filter": {
                        "input": "$stored_metadata",
                        "as": "metadata",
                        "cond": {"$eq": ["$$metadata.index", str(component_id)]},
                    }
                },
            }
        },
        # Stage 3: Unwind the component_metadata array to get single object
        {
            "$unwind": {
                "path": "$component_metadata",
                "preserveNullAndEmptyArrays": False,  # Skip if no matching component found
            }
        },
        # Stage 4: Replace root with just the component metadata
        {"$replaceRoot": {"newRoot": "$component_metadata"}},
    ]

    # Execute aggregation pipeline
    result = list(dashboards_collection.aggregate(pipeline))

    logger.debug(f"Aggregation result: {result}")

    if not result:
        logger.error(f"Component with ID {component_id} not found in dashboard {dashboard_id}.")
        raise HTTPException(
            status_code=404,
            detail=f"Component with ID '{component_id}' not found in dashboard.",
        )

    # Get the component metadata
    component_metadata = result[0]

    logger.debug(f"Component metadata found for ID {component_id}")

    # Convert ObjectIds to strings for JSON serialization
    component_metadata = convert_objectid_to_str(component_metadata)

    return component_metadata


@dashboards_endpoint_router.post("/bulk_component_data/{dashboard_id}", deprecated=True)
def bulk_get_component_data_endpoint(
    dashboard_id: PyObjectId,
    request: dict,  # {"component_ids": [uuid1, uuid2, ...]}
    current_user: User = Depends(get_user_or_anonymous),
):
    """
    PERFORMANCE OPTIMIZATION: Fetch multiple component data in a single request.

    Deprecated: the React viewer uses bulk_compute_cards and the per-component
    get_component_data endpoint; this batch variant has no remaining callers
    and is scheduled for removal.

    Reduces HTTP overhead from N individual requests to 1 batch request.
    Expected performance improvement: ~70% for dashboard loading.

    Args:
        dashboard_id: Dashboard ID
        request: {"component_ids": [list of component UUIDs]}
        current_user: Current authenticated user

    Returns:
        Dict mapping component_id -> component_metadata
    """
    logger.warning(
        "DEPRECATED endpoint dashboards/bulk_component_data called; scheduled for removal."
    )
    component_ids = request.get("component_ids", [])

    if not component_ids:
        return {}

    logger.info(
        f"🚀 BULK FETCH: Getting {len(component_ids)} components for dashboard {dashboard_id}"
    )

    # Check dashboard exists and permissions (same as individual endpoint)
    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(
            status_code=404, detail=f"Dashboard with ID '{dashboard_id}' not found."
        )

    # Get project_id and check permissions
    project_id = dashboard_data.get("project_id")
    if not project_id:
        raise HTTPException(status_code=500, detail="Dashboard is not associated with a project.")

    # Check project permissions using existing function
    project_data = projects_collection.find_one({"_id": project_id})
    if not project_data:
        raise HTTPException(status_code=404, detail="Associated project not found.")

    # Verify user permissions for the project
    can_access = check_project_permission(project_id, current_user, "viewer")
    if not can_access:
        raise HTTPException(
            status_code=403, detail="Access denied: insufficient permissions for this project."
        )

    # Convert component_ids to strings for MongoDB query
    component_ids_str = [str(cid) for cid in component_ids]

    # Build optimized aggregation pipeline for bulk fetch
    pipeline = [
        # Stage 1: Match the dashboard
        {"$match": {"dashboard_id": dashboard_id}},
        # Stage 2: Filter stored_metadata for requested components
        {
            "$project": {
                "dashboard_id": 1,
                "bulk_components": {
                    "$filter": {
                        "input": "$stored_metadata",
                        "as": "metadata",
                        "cond": {"$in": ["$$metadata.index", component_ids_str]},
                    }
                },
            }
        },
        # Stage 3: Unwind to get individual components
        {
            "$unwind": {
                "path": "$bulk_components",
                "preserveNullAndEmptyArrays": False,
            }
        },
        # Stage 4: Group back by component index for easy lookup
        {
            "$group": {
                "_id": "$bulk_components.index",
                "component_data": {"$first": "$bulk_components"},
            }
        },
    ]

    # Execute aggregation pipeline
    results = list(dashboards_collection.aggregate(pipeline))

    # Convert to dict mapping component_id -> component_data
    bulk_data = {}
    for result in results:
        component_id = result["_id"]
        component_data = convert_objectid_to_str(result["component_data"])
        bulk_data[component_id] = component_data

    logger.info(f"✅ BULK SUCCESS: Retrieved {len(bulk_data)}/{len(component_ids)} components")

    # Log any missing components for debugging
    missing_ids = set(component_ids_str) - set(bulk_data.keys())
    if missing_ids:
        logger.warning(f"⚠️ Missing components: {missing_ids}")

    return bulk_data


# ============================================================================
# React viewer: bulk card value computation with filters
# ============================================================================

# Secondary layouts that need a server-computed ``__breakdown__`` payload, and
# the computation itself. Both live in ``card_breakdown`` because the builder
# preview endpoint computes the identical payload — the module docstring
# explains why sharing it is what keeps the preview honest. Re-exported here
# under the old private names so existing call sites and tests keep working.
_BREAKDOWN_LAYOUTS = BREAKDOWN_LAYOUTS
_evenness = evenness


def _card_payload_columns(card: dict) -> set[str]:
    """Columns a card's secondary layout reads *besides* its own ``column_name``.

    The projected Delta load has to carry all of them: a layout whose extra
    column is missing computes to ``None``, and the card then renders its hero
    value with no strip under it — a silent loss, since nothing in the response
    says a column was dropped.

    One accessor rather than a run of ``if``s at the call site, because that run
    is exactly how ``trend`` shipped without its axis: each new layout that
    reaches past its own column has to be added here, and this is the only place
    to add it.
    """
    cols: set[str] = set()
    for key in ("breakdown_col", "trend_col"):
        value = card.get(key)
        if value:
            cols.add(str(value))
    # ``attrition`` walks an ordered list of stage columns.
    for stage in card.get("attrition_cols") or []:
        if stage:
            cols.add(str(stage))
    return cols


def _needs_server_payload(card: dict) -> bool:
    """True when this card's layout needs a payload the precomputed specs can't
    supply, so neither the specs fast path nor the pushdown may short-circuit.

    Three separate gates ask this question (the specs fast path, the pushdown
    short-circuit and the compute block). They used to spell the condition out
    individually, which is how a newly added layout ends up rendering an empty
    strip — the gate nobody remembered to update wins.
    """
    layout = card.get("secondary_layout") or "vertical"
    if layout in _BREAKDOWN_LAYOUTS:
        return bool(card.get("breakdown_col"))
    return layout in NUMERIC_LAYOUTS


# Card aggregations whose reduction is defined by the precompute table rather
# than spelled out here. Mapping is card-method name -> the ``pandas`` method
# name ``_POLARS_AGG_EXPRS`` is keyed by. Reusing those factories is what keeps
# a filtered card's value identical to the precomputed spec it replaces: the
# bias-corrected skew/kurtosis estimators and the ``linear`` quantile
# interpolation are parity fixes measured against pandas, and re-deriving them
# here is exactly how the two paths would drift apart again.
_PRECOMPUTE_PARITY_AGGS = {
    "skewness": "skew",
    "kurtosis": "kurt",
    "percentile": "quantile",
}

# Aggregations naming a category (a text tile's live values only, see
# ``_top_category_expr``): computed over the frame, never from the specs.
_TOP_AGGREGATIONS = frozenset(TEXT_ONLY_AGGREGATIONS)

# Aggregation names that address the same precomputed spec entry. Specs are
# stored under the ``agg_functions`` card-method name (e.g. numeric columns
# record ``unique``), while the models and the compute path below speak the
# canonical name (``nunique``). Looking a card's aggregation up through this
# map lets either spelling hit the stored value instead of silently missing
# the fast path — and avoids renaming a key that every already-ingested
# collection carries.
_SPEC_ALIASES: dict[str, tuple[str, ...]] = {
    "nunique": ("nunique", "unique"),
    "unique": ("unique", "nunique"),
    "average": ("average", "mean"),
    "mean": ("mean", "average"),
    "std_dev": ("std_dev", "std"),
    "std": ("std", "std_dev"),
    "variance": ("variance", "var"),
    "var": ("var", "variance"),
}


def _precompute_parity_factory(aggregation: str) -> Any:
    """Return the shared precompute expression factory for ``aggregation``.

    ``None`` when the aggregation isn't one of the parity-defined ones, or when
    the precompute table has no entry for it.
    """
    pandas_name = _PRECOMPUTE_PARITY_AGGS.get((aggregation or "").lower())
    if pandas_name is None:
        return None
    from depictio.api.v1.endpoints.deltatables_endpoints.utils import _POLARS_AGG_EXPRS

    entry = _POLARS_AGG_EXPRS.get(pandas_name)
    return entry[1] if entry else None


def _spec_value(col_specs: dict, aggregation: str) -> Any:
    """Read ``aggregation`` out of a column's precomputed specs, alias-aware."""
    for name in _SPEC_ALIASES.get((aggregation or "").lower(), (aggregation,)):
        value = col_specs.get(name)
        if value is not None:
            return value
    return None


def _filter_expr_columns(filter_expr: str | None) -> set[str]:
    """Column names referenced by a card's ``filter_expr``.

    The projected Delta load only carries the columns the cards ask for, so a
    ``filter_expr`` over a column no card displays would otherwise be applied to
    a frame that doesn't contain it.
    """
    if not filter_expr:
        return set()
    return set(re.findall(r"col\(\s*['\"]([^'\"]+)['\"]\s*\)", filter_expr))


def _top_category_expr(column: str, weight: str | None, share: bool) -> Any:
    """``top`` / ``top_share``: the category of ``column`` holding the most weight.

    The weight of a category is the sum of ``weight`` over its rows (a missing
    weight counts as 0), or its row count without a ``weight``. Rows whose
    category is null never win; ties go to the alphabetically first category.
    ``top_share`` is that category's weight over the total weight of every row,
    null categories included, so "62% of reads are Firmicutes" stays true of
    all the reads. Null when no row has a category, or the total is 0.

    One expression, so it runs in the scan-level pushdown beside the card
    aggregations and gives the same answer on a collected frame.
    """
    import polars as _pl

    col = _pl.col(column)
    if weight:
        w = _pl.col(weight).cast(_pl.Float64, strict=False).fill_null(0.0)
        group_total, total = w.sum().over(column), w.sum()
    else:
        group_total = _pl.len().over(column).cast(_pl.Float64)
        total = _pl.len().cast(_pl.Float64)
    order = [col.is_null(), group_total, col.cast(_pl.Utf8)]
    descending = [False, True, False]
    if not share:
        return col.sort_by(order, descending=descending).first()
    top_total = group_total.sort_by(order, descending=descending).first()
    return _pl.when(col.is_not_null().any() & (total > 0)).then(top_total / total).otherwise(None)


def _agg_expr(column: str, aggregation: str, weight: str | None = None) -> Any:
    """Polars *expression* form of :func:`_agg_value`, or ``None`` if there isn't one.

    ``_agg_value`` reduces an already-materialised Series; this returns the same
    reduction as a lazy expression so it can be evaluated against a Delta scan —
    a card's ``mean`` then costs a column scan with parquet statistics pushdown
    instead of collecting every row into memory first.

    Returns ``None`` for aggregations that genuinely need the values in hand:
    ``box_plot_stats`` (its outlier list is per-row data) and anything unknown.
    The caller must fall back to the load + ``_agg_value`` path for those — this
    function never approximates.

    Keep in sync with ``_agg_value``: an aggregation present here but computing
    something different there would make a card's value depend on whether a
    sibling card happened to force a full load.

    ``top`` / ``top_share`` (a text tile's live values only; see
    :func:`_top_category_expr`) read a second column, ``weight``. They have no
    ``_agg_value`` form: the collected-frame path evaluates this same expression.
    """
    import polars as _pl

    agg = (aggregation or "").lower()
    col = _pl.col(column)
    if agg in _TOP_AGGREGATIONS:
        return _top_category_expr(column, weight, share=agg == "top_share")
    if agg == "count":
        return col.drop_nulls().len()
    if agg in ("average", "mean"):
        return col.mean()
    if agg == "sum":
        return col.sum()
    if agg == "median":
        return col.median()
    if agg == "min":
        return col.min()
    if agg == "max":
        return col.max()
    if agg in ("std", "std_dev"):
        return col.std()
    if agg in ("variance", "var"):
        return col.var()
    if agg in ("nunique", "unique"):
        return col.n_unique()
    if agg == "range":
        return col.max() - col.min()
    if agg in ("q1", "q3"):
        return col.quantile(0.25 if agg == "q1" else 0.75, interpolation="linear")
    # skewness / kurtosis / percentile come straight from the precompute table so
    # a filtered card reduces exactly like the spec it stands in for.
    factory = _precompute_parity_factory(agg)
    if factory is not None:
        return factory(col)
    # ``mode`` is deliberately absent even though an expression exists: Polars
    # doesn't guarantee an order among tied modes, so the two paths could pick
    # different winners. A card's value must not depend on whether a sibling
    # card happened to force a full load, so mode always goes through _agg_value.
    return None


def _coerce_agg_result(value: Any, aggregation: str) -> Any:
    """Match :func:`_agg_value`'s return types for a pushdown result.

    ``_agg_value`` returns ``int`` for count/nunique, ``float`` for the numeric
    reductions and ``str`` for non-numeric min/max/mode. The React card renderer
    formats on those types, so a pushdown that returned a raw Polars scalar would
    render differently from the same card computed via the fallback path.
    """
    if value is None:
        return None
    agg = (aggregation or "").lower()
    if agg == "top":
        return str(value)
    if agg in ("count", "nunique", "unique"):
        return int(value)
    if agg in ("min", "max", "mode"):
        return float(value) if isinstance(value, (int, float)) else str(value)
    if agg == "range":
        return float(value) if isinstance(value, (int, float)) else None
    return float(value) if isinstance(value, (int, float)) else None


def _agg_value(col: Any, aggregation: str) -> Any:
    """Compute a scalar aggregation over a Polars Series.

    Covers the aggregations used by Depictio card components. Matches the
    subset of ``depictio.dash.modules.card_component.utils.compute_value``
    but avoids pulling any Dash imports into the FastAPI process.
    """
    agg = (aggregation or "").lower()
    try:
        if agg == "count":
            return int(col.drop_nulls().len())
        if agg in ("average", "mean"):
            mean = col.mean()
            return float(mean) if mean is not None else None
        if agg == "sum":
            s = col.sum()
            return float(s) if s is not None else None
        if agg == "median":
            m = col.median()
            return float(m) if m is not None else None
        if agg == "min":
            mn = col.min()
            return (
                float(mn) if isinstance(mn, (int, float)) else (str(mn) if mn is not None else None)
            )
        if agg == "max":
            mx = col.max()
            return (
                float(mx) if isinstance(mx, (int, float)) else (str(mx) if mx is not None else None)
            )
        if agg in ("std", "std_dev"):
            return float(col.std()) if col.std() is not None else None
        if agg in ("variance", "var"):
            return float(col.var()) if col.var() is not None else None
        if agg in ("nunique", "unique"):
            return int(col.n_unique())
        if agg == "range":
            mn, mx = col.min(), col.max()
            if mn is None or mx is None:
                return None
            return float(mx) - float(mn) if isinstance(mn, (int, float)) else None
        if agg in ("q1", "q3"):
            q = 0.25 if agg == "q1" else 0.75
            v = col.quantile(q, interpolation="linear")
            return float(v) if v is not None else None
        factory = _precompute_parity_factory(agg)
        if factory is not None:
            # Evaluate the shared expression against this Series rather than
            # reimplementing it, so both card paths and the precomputed specs
            # agree to the last decimal (bias correction, interpolation, and
            # the small-sample guards that make skew/kurtosis return null).
            import polars as _pl

            frame = col.to_frame()
            v = frame.select(factory(_pl.col(frame.columns[0]))).item()
            return float(v) if v is not None else None
        if agg == "box_plot_stats":
            # Compound Tukey box-and-whisker payload — one dict flowing through
            # `secondary_values[idx]` as this aggregation's value. Centralised
            # in card_metrics so the per-group comparison path reduces
            # identically.
            return compute_box_plot_stats(col)
        if agg == "mode":
            m = col.mode()
            return (
                None
                if len(m) == 0
                else (float(m[0]) if isinstance(m[0], (int, float)) else str(m[0]))
            )
    except Exception as e:
        logger.warning(f"Aggregation {agg!r} failed on column: {e}")
        return None
    return None


def _resolve_link_filters(
    filters: list[dict],
    target_dc_id: str,
    project_id: Any,
    access_token: str | None,
    component_type: str,
) -> list[dict]:
    """Append synthetic filters resolved via DC links to the React-supplied list.

    Mirrors what ``_extract_filters_for_image`` (and the Dash figure/table
    callbacks) do. Each React-supplied filter exposes ``metadata.dc_id``; we
    group them by source DC, fetch project metadata, and ask
    ``extend_filters_via_links`` to derive any extra filters that should apply
    to the target DC. The returned list is the original filters plus any link-
    resolved synthetic filters, all in the same payload shape that the existing
    ``filter_metadata`` builders consume.
    """
    if not filters or not target_dc_id or not project_id or not access_token:
        return list(filters)

    filters_by_dc: dict[str, list[dict]] = {}
    for f in filters:
        meta = f.get("metadata") or {}
        dc_id = str(meta.get("dc_id") or f.get("dc_id") or "")
        if not dc_id:
            continue
        entry = {
            "index": f.get("index"),
            "value": f.get("value"),
            "source": f.get("source") or meta.get("source"),
            "metadata": {
                "dc_id": dc_id,
                "column_name": meta.get("column_name") or f.get("column_name"),
                "interactive_component_type": meta.get("interactive_component_type")
                or f.get("interactive_component_type"),
                "selection_column": meta.get("selection_column"),
                # TextInput options: the pattern is resolved on the origin
                # collection with the same rules the component filters by.
                "case_sensitive": meta.get("case_sensitive", f.get("case_sensitive")),
                "match_mode": meta.get("match_mode", f.get("match_mode")),
                # A split's "Other" panel: resolved like any value set, then
                # negated on the target.
                "exclude": bool(meta.get("exclude", f.get("exclude"))),
            },
        }
        filters_by_dc.setdefault(dc_id, []).append(entry)

    try:
        project_doc = projects_collection.find_one({"_id": ObjectId(str(project_id))})
    except Exception as e:
        logger.warning(f"link-resolve: project fetch failed for {project_id}: {e}")
        return list(filters)
    if not project_doc:
        return list(filters)

    project_metadata = {"project": convert_objectid_to_str(project_doc)}
    extra = extend_filters_via_links(
        target_dc_id=str(target_dc_id),
        filters_by_dc=filters_by_dc,
        project_metadata=project_metadata,
        access_token=access_token,
        component_type=component_type,
    )
    if not extra:
        return list(filters)

    flattened: list[dict] = []
    for ef in extra:
        meta = ef.get("metadata") or {}
        flattened.append(
            {
                "index": ef.get("index"),
                "value": ef.get("value"),
                "column_name": meta.get("column_name"),
                "interactive_component_type": meta.get("interactive_component_type")
                or "MultiSelect",
                "metadata": {
                    "dc_id": str(target_dc_id),
                    "column_name": meta.get("column_name"),
                    "interactive_component_type": meta.get("interactive_component_type")
                    or "MultiSelect",
                    **({"exclude": True} if meta.get("exclude") else {}),
                },
            }
        )
    return list(filters) + flattened


# Cross-DC link resolution is identical for every component that shares a target
# DC and a filter set — and a filter change asks all of them at once. Resolving
# it per component means N project lookups (and N link resolutions) for one
# answer, all issued concurrently, all missing any downstream cache because none
# has returned yet.
#
# The TTL is short on purpose. It exists to collapse ONE fan-out, not to cache
# across interactions: by the time the user moves the filter again the key has
# changed anyway, and a link edited in the meantime must not stay stale.
_LINK_FILTER_TTL_S = 5.0
_link_filter_cache: dict[tuple, tuple[float, list[dict]]] = {}
_link_filter_locks: dict[tuple, threading.Lock] = {}
_link_filter_locks_guard = threading.Lock()


def _link_filter_key(
    filters: list[dict], target_dc_id: str, project_id: Any, component_type: str
) -> tuple:
    """Stable key for one (target DC, filter set) resolution.

    Salted with the ``aggregation_hash`` of every DC the resolution reads — the
    target plus each DC a filter comes from. A link resolves *values* (which
    sample ids on the target correspond to the filtered source rows), so any
    update to either side changes the correct answer: new samples must start
    matching. Keying on the filter alone would keep serving the pre-update
    answer, and the affected rows would silently be missing from every linked
    component.

    The hash rather than ``aggregation_version``: the version is a counter the
    upsert increments, the hash is derived from the Delta log (table version +
    active files), so it tracks the state of the data rather than the number of
    writes. ``None`` (lookup failed) is folded in as itself, so an unreadable
    hash yields a distinct key rather than colliding with a real one.
    """
    from depictio.api.v1.deltatables_utils import _get_aggregation_hash

    dc_ids = {str(target_dc_id)}
    for f in filters:
        dc = str((f.get("metadata") or {}).get("dc_id") or f.get("dc_id") or "")
        if dc:
            dc_ids.add(dc)
    versions = tuple(sorted((dc, _get_aggregation_hash(dc)) for dc in dc_ids))

    sig = json.dumps(
        sorted(
            (
                str(f.get("index")),
                str(f.get("source") or ""),
                str((f.get("metadata") or {}).get("dc_id") or f.get("dc_id") or ""),
                str((f.get("metadata") or {}).get("column_name") or f.get("column_name") or ""),
                json.dumps(f.get("value"), sort_keys=True, default=str),
                # TextInput options change what a pattern resolves to.
                str((f.get("metadata") or {}).get("case_sensitive", f.get("case_sensitive"))),
                str((f.get("metadata") or {}).get("match_mode", f.get("match_mode"))),
                str(bool((f.get("metadata") or {}).get("exclude", f.get("exclude")))),
            )
            for f in filters
        ),
        default=str,
    )
    return (str(project_id), str(target_dc_id), component_type, sig, versions)


def _resolve_link_filters_cached(
    filters: list[dict],
    target_dc_id: str,
    project_id: Any,
    access_token: str | None,
    component_type: str,
) -> list[dict]:
    """``_resolve_link_filters`` with one resolution per fan-out instead of N.

    The per-key lock is what makes this useful: without it, N components firing
    together all miss the cache simultaneously and every one of them does the
    full lookup — the cache would only help the *next* fan-out, which never
    reuses the same key. With it, the first caller resolves and the rest wait on
    its result.
    """
    if not filters:
        return list(filters)

    key = _link_filter_key(filters, target_dc_id, project_id, component_type)
    now = time.monotonic()

    cached = _link_filter_cache.get(key)
    if cached and now - cached[0] < _LINK_FILTER_TTL_S:
        return list(cached[1])

    with _link_filter_locks_guard:
        lock = _link_filter_locks.setdefault(key, threading.Lock())

    with lock:
        # Re-check: whoever held the lock has just populated this key.
        cached = _link_filter_cache.get(key)
        if cached and time.monotonic() - cached[0] < _LINK_FILTER_TTL_S:
            return list(cached[1])

        resolved = _resolve_link_filters(
            filters=filters,
            target_dc_id=target_dc_id,
            project_id=project_id,
            access_token=access_token,
            component_type=component_type,
        )
        _link_filter_cache[key] = (time.monotonic(), list(resolved))

    # Drop expired entries so a long-lived process doesn't accumulate one per
    # filter value the user has ever picked.
    if len(_link_filter_cache) > 256:
        cutoff = time.monotonic() - _LINK_FILTER_TTL_S
        for stale in [k for k, (ts, _) in _link_filter_cache.items() if ts < cutoff]:
            _link_filter_cache.pop(stale, None)
            with _link_filter_locks_guard:
                _link_filter_locks.pop(stale, None)

    return list(resolved)


def _build_filter_metadata(filters: list[dict]) -> list[dict]:
    """Convert React filter payloads into the shape ``load_deltatable_lite`` expects.

    Skips entries that are missing a ``column_name`` or whose value is empty;
    those wouldn't survive ``process_metadata_and_filter`` anyway.

    Carries ``filter_expr`` through (top-level or under ``metadata``) so the
    server-side pipeline can AND the source's row-scoping expression alongside
    the user-supplied value.

    Delegates to the shared ``clean_filter_payload`` so the render endpoints
    and the builder-preview endpoints clean filters identically.
    """
    from depictio.api.v1.deltatables_utils import clean_filter_payload

    return clean_filter_payload(filters)


def _dc_column_names(dc_id: str) -> set[str] | None:
    """The column names a data collection carries, or ``None`` when unknown.

    Read off the deltatable's ``aggregation_columns_specs`` — the schema
    recorded at ingest — because this runs before any load and only needs
    names. ``None`` means "could not tell", and callers must not collapse that
    into "carries nothing": an unreadable document would then look exactly like
    a data collection that matches no group at all.
    """
    from depictio.api.v1.db import deltatables_collection

    try:
        dt = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
    except Exception as exc:
        logger.warning(f"group-resolve: deltatable lookup failed for {dc_id}: {exc}")
        return None
    aggregations = (dt or {}).get("aggregation") or []
    raw = (latest_complete_aggregation(aggregations) or {}).get("aggregation_columns_specs")
    if isinstance(raw, list):
        names = {e["name"] for e in raw if isinstance(e, dict) and e.get("name")}
        return names or None
    if isinstance(raw, dict):  # legacy shape
        return set(raw) or None
    return None


def _resolve_group_defs(
    group_defs: list[dict],
    target_dc_id: str,
    project_id: Any,
    access_token: str | None,
    component_type: str,
    target_columns: set[str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Selection groups pointed at one data collection, plus why each one did or didn't reach it.

    The group counterpart of ``_resolve_link_filters``: same link graph, same
    ``source_column`` rule for naming the target's column, different unit of
    work — a filter may be emitted once per declared route, a group annotates
    exactly one column and so takes the shortest route only.

    The project lookup is deferred into ``translate`` and happens at most once,
    on the first group that actually needs translating. A dashboard whose
    components all share the group's own data collection therefore pays nothing
    for this: the column is present, and no link is ever consulted.
    """
    from depictio.api.v1.filter_links import resolve_values_via_links
    from depictio.api.v1.services.figure.groups import resolve_group_defs_for_dc

    if not group_defs:
        return [], []
    if target_columns is None:
        target_columns = _dc_column_names(str(target_dc_id))

    metadata_cache: dict[str, dict | None] = {}

    def translate(origin_dc_id: str, origin_column: str, values: list[str]):
        if "project" not in metadata_cache:
            metadata_cache["project"] = _project_link_metadata(project_id)
        return resolve_values_via_links(
            project_metadata=metadata_cache["project"],
            origin_dc_id=origin_dc_id,
            origin_column=origin_column,
            values=values,
            target_dc_id=str(target_dc_id),
            access_token=access_token,
            component_type=component_type,
        )

    return resolve_group_defs_for_dc(
        group_defs,
        str(target_dc_id),
        target_columns,
        translate=translate if (project_id and access_token) else None,
    )


def _project_link_metadata(project_id: Any) -> dict | None:
    """The project document in the envelope shape the link resolver expects."""
    try:
        project_doc = projects_collection.find_one({"_id": ObjectId(str(project_id))})
    except Exception as exc:
        logger.warning(f"group-resolve: project fetch failed for {project_id}: {exc}")
        return None
    if not project_doc:
        return None
    return {"project": convert_objectid_to_str(project_doc)}


@dataclass(frozen=True)
class _ComponentContext:
    """A resolved, authorised component plus what the Delta loader needs for it."""

    component: dict
    dashboard_data: dict
    wf_oid: ObjectId
    dc_id: str
    init_data: dict[str, dict]
    filter_metadata: list[dict]
    # Link-resolved filters, for callers that echo them back via
    # ``_emit_link_headers``.
    merged_filters: list[dict]
    # The dashboard document the component was found on, for ``_data_pins``.
    dashboard: dict


def _component_context(
    dashboard_id: PyObjectId,
    component_id: str,
    *,
    component_type: str,
    filters: list[dict],
    current_user: User,
    access_token: str | None,
    request: dict | None = None,
) -> _ComponentContext:
    """Resolve and authorise a stored component, and prepare its data-load inputs.

    Every per-component render endpoint opens the same way: find the dashboard,
    check the project permission, find the component by (index, type), resolve
    cross-DC link filters against its DC, and work out where that DC's Delta
    table lives. Raises the same 404 / 403 / 400 those endpoints raised inline.

    Deliberately stops *before* loading the frame: callers disagree about how
    (``load_deltatable_lite`` vs the sorted/schema variants the table endpoint
    needs), so each does its own load with its own error message.

    ``request`` is the render body: its ``definition_version`` draws the
    component as a stored version defines it (see ``_render_component``).
    """
    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")

    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")

    component = _render_component(dashboard_data, component_id, component_type, request)

    wf_id = component.get("wf_id")
    dc_id = component.get("dc_id")
    if not wf_id or not dc_id:
        raise HTTPException(status_code=400, detail="Component missing wf_id/dc_id.")
    _require_live_data_collection(project_id, dc_id)

    merged_filters = _resolve_link_filters_cached(
        filters=filters,
        target_dc_id=str(dc_id),
        project_id=project_id,
        access_token=access_token,
        component_type=component_type,
    )

    dc_config = component.get("dc_config") or {}
    init_data: dict[str, dict] = {}
    delta_loc = dc_config.get("delta_location")
    if not delta_loc:
        from depictio.api.v1.db import deltatables_collection

        dt = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
        if dt:
            delta_loc = dt.get("delta_table_location")
    if delta_loc:
        init_data[str(dc_id)] = {
            "delta_location": delta_loc,
            "dc_type": dc_config.get("type") or "table",
            "size_bytes": dc_config.get("size_bytes", 0),
        }

    return _ComponentContext(
        component=component,
        dashboard_data=dashboard_data,
        wf_oid=wf_id if isinstance(wf_id, ObjectId) else ObjectId(str(wf_id)),
        dc_id=str(dc_id),
        init_data=init_data,
        filter_metadata=_build_filter_metadata(merged_filters),
        merged_filters=merged_filters,
        dashboard=dashboard_data,
    )


def _text_params(text: dict) -> list[str]:
    """The run-parameter keys a text tile prints (``{{param:KEY}}``), in order."""
    return [
        content.split(":", 1)[1]
        for content in text_placeholders(text.get("title"), text.get("body"))
        if TEXT_PARAM_PLACEHOLDER.match(content)
    ]


def _text_has_live_values(text: dict) -> bool:
    """Whether a text tile asks the server for anything: values, or run parameters."""
    return bool(text.get("values") or _text_params(text))


def _text_value_cards(text: dict) -> list[dict]:
    """A text tile's live values as cards, one per value, indexed ``<text index>::<name>``.

    Shaped like a stored card so ``bulk_compute_cards`` computes them on its
    card path: same filters, link resolution, ``filter_expr``, caches and
    pushdown. ``text_value`` keeps them out of what only a card draws (group
    comparison). An unresolved value (no ``dc_id``) computes to null.
    """
    text_idx = str(text.get("index"))
    cards: list[dict] = []
    for name, spec in (text.get("values") or {}).items():
        if not isinstance(spec, dict):
            continue
        cards.append(
            {
                "index": f"{text_idx}::{name}",
                "component_type": "card",
                "text_value": True,
                "wf_id": spec.get("wf_id"),
                "dc_id": spec.get("dc_id"),
                "column_name": spec.get("column"),
                "aggregation": spec.get("aggregation"),
                "weight": spec.get("weight"),
                "filter_expr": spec.get("filter_expr"),
            }
        )
    return cards


def _project_run_params(project_id: Any) -> dict[str, str | None]:
    """The run's parameters by key, from the project's recorded run provenance.

    Pipeline parameters (provenance source ``params``) come first; a key from
    another source (software versions, a user file) answers only when no
    parameter has that name. A parameter left unset (stored as ``"null"``)
    reads as None, which the viewer prints as a dash.
    """
    try:
        project = projects_collection.find_one(
            {"_id": ObjectId(str(project_id))}, {"template_origin.run_provenance": 1}
        )
    except Exception as exc:
        logger.warning(f"text values: run provenance lookup failed for {project_id}: {exc}")
        return {}
    entries = ((project or {}).get("template_origin") or {}).get("run_provenance") or []
    params: dict[str, str | None] = {}
    for entry in sorted(entries, key=lambda e: e.get("source") != "params"):
        key = entry.get("key")
        if not key or key in params:
            continue
        value = entry.get("value")
        params[str(key)] = None if value in (None, "", "null") else str(value)
    return params


def _frame_top_value(df: Any, column: str, aggregation: str, weight: str | None) -> Any:
    """``top`` / ``top_share`` over a collected frame: the pushdown's expression, run eagerly."""
    try:
        raw = df.select(_agg_expr(column, aggregation, weight).alias("v")).item()
    except Exception as e:
        logger.warning(f"bulk_compute_cards: {aggregation} on {column!r} failed: {e}")
        return None
    return _coerce_agg_result(raw, aggregation)


def _cards_to_compute(
    dashboard_data: dict, request: dict, requested_ids: list[str] | None
) -> tuple[list[dict], dict[str, dict]]:
    """The cards a bulk compute reads, and why any it was asked for cannot be drawn.

    The live cards, or with ``definition_version`` the cards as that version
    held them on this tab, each resolved as ``_render_component`` resolves one
    (from one load of the tab, for all of them). A card that cannot be drawn
    from the version is left out and reported as ``{status, detail}`` under its
    id, with the status the single-component renders answer: one card whose
    collection changed must not blank every other card of a preview.
    """
    live_cards = [
        m for m in dashboard_data.get("stored_metadata") or [] if m.get("component_type") == "card"
    ]
    version_id = _definition_version_id(request)
    if version_id is None:
        requested = set(requested_ids) if requested_ids else None
        return [m for m in live_cards if requested is None or str(m.get("index")) in requested], {}

    tab = _definition_tab(dashboard_data, version_id)
    wanted = list(
        dict.fromkeys(
            [str(i) for i in requested_ids]
            if requested_ids
            else [
                str(m.get("index"))
                for m in (tab or {}).get("stored_metadata") or []
                if m.get("component_type") == "card"
            ]
        )
    )
    live_by_id = {str(m.get("index")): m for m in live_cards}
    cards: list[dict] = []
    errors: dict[str, dict] = {}
    for idx in wanted:
        try:
            cards.append(
                _component_from_version(
                    tab,
                    live_by_id.get(idx),
                    idx,
                    "card",
                    project_id=dashboard_data.get("project_id"),
                    version_id=version_id,
                    label="Card",
                )
            )
        except HTTPException as exc:
            errors[idx] = {"status": exc.status_code, "detail": exc.detail}
    return cards, errors


def _texts_to_compute(
    dashboard_data: dict, request: dict, requested_ids: list[str] | None
) -> list[dict]:
    """The text tiles with live values a bulk compute reads.

    The live tiles, or with ``definition_version`` the tab's tiles as that
    version held them: a value's column and aggregation are part of the
    definition, as a card's are.
    """
    version_id = _definition_version_id(request)
    source = (
        (_definition_tab(dashboard_data, version_id) or {}).get("stored_metadata")
        if version_id is not None
        else dashboard_data.get("stored_metadata")
    )
    requested = set(requested_ids) if requested_ids else None
    return [
        m
        for m in source or []
        if m.get("component_type") == "text"
        and _text_has_live_values(m)
        and (requested is None or str(m.get("index")) in requested)
    ]


@dashboards_endpoint_router.post("/bulk_compute_cards/{dashboard_id}")
def bulk_compute_cards(
    dashboard_id: PyObjectId,
    request: dict,
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """Compute card values with interactive filters applied.

    Called by the React viewer whenever the filter state changes. Dedupes
    Delta-table loads: multiple cards referencing the same (wf_id, dc_id, filter
    fingerprint) share one load. Returns a map keyed by component index.

    Request body:
        {
            "filters": [
                {"index": "...", "value": ..., "column_name": "...",
                 "interactive_component_type": "MultiSelect"},
                ...
            ],
            "component_ids": ["...", ...],  # optional; defaults to all cards
            "as_of_version": "<version id>",   # optional, see ``_data_pins``
            "data_versions": {"<dc_id>": <int | null>},
            "definition_version": "<version id>",  # optional, see below
            "include_icons": bool           # default False; see below
        }

    ``definition_version`` computes the cards as that version defined them on
    this tab (its cards, when ``component_ids`` is absent). A card that version
    cannot draw is reported in ``definition_errors`` rather than failing the
    rest.

    Response:
        {
            "values": {"<component_index>": <scalar or null>, ...},
            "secondary_values": {
                "<component_index>": {"<aggregation>": <scalar or null>, ...},
                ...
            },
            "aggregations": {"<component_index>": ["<aggregation>", ...], ...},
            "group_status": {"<component_index>": [<group status>, ...], ...},
            "icons": {"<icon_id>": "<svg markup>", ...},  # only with include_icons
            "filter_applied": bool,
            "filter_count": int
        }

        ``icons`` is only present when ``include_icons`` is set — the React
        viewer draws icons itself and never needs this; ``depictio.notebook``
        sets it to get an inline SVG (resolved from Iconify, cached) it can
        bake into a self-contained notebook cell.

        ``secondary_values`` and ``aggregations`` are only populated for cards
        that declare ``aggregations`` in YAML (multi-metrics card).

        A text tile with live values (``values:``, or a ``{{param:KEY}}`` in its
        title or body) is computed too, and answers under its own index with
        one entry per value: ``values["<text index>"] = {"<name>": <number,
        string or null>, "param:<KEY>": <string or null>}``. Numbers are raw;
        the viewer formats them.

        ``definition_errors`` (only with ``definition_version``, only when some
        card failed): ``{"<component_index>": {"status": 404 | 409, "detail": str}}``,
        each such card's value being null. 409: the card read another data
        collection in that version. 404: it did not exist in that version, or
        it was deleted since and its collection is no longer in the project.

    Notes:
        - Uses load_deltatable_lite with the same metadata format as Dash so
          the filter semantics match the Dash viewer exactly.
        - The Dash callback render_card_value_background in
          card_component/callbacks/core.py remains the source of truth for the
          edit path; this endpoint mirrors its math.
    """
    import polars as pl

    from depictio.api.v1.deltatables_utils import load_deltatable_lite
    from depictio.api.v1.services.card_groups import compute_group_compare
    from depictio.api.v1.services.figure.groups import (
        group_source_columns,
        sanitize_group_defs,
    )

    filters = request.get("filters") or []
    requested_ids: list[str] | None = request.get("component_ids")
    # The React viewer draws icons itself (@iconify/react) and never sets
    # this, so the default path here does no icon work at all. Only
    # depictio.notebook's CardComponent sets it, to get an inline SVG it can
    # bake into a self-contained notebook cell.
    include_icons = bool(request.get("include_icons"))
    # "Compare groups in cards" (issue #89): sanitized at this trust boundary,
    # reduced per group on the frame path below. ``include_other`` mirrors the
    # figure toggle: False omits the "Other" bucket from the comparison strip.
    group_defs = sanitize_group_defs(request.get("groups"))
    compare_groups = bool(request.get("compare_groups")) and bool(group_defs)
    include_other = request.get("include_other") is not False
    # "Show overall (All)": an extra entry reduced over the whole frame, drawn
    # as the reference row above the per-group rows. On by default.
    include_overall = request.get("include_overall") is not False

    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")

    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")

    pins = _data_pins(request, dashboard_data)

    # A card's *config* (column, aggregation, breakdown, filter expression) is
    # versioned alongside its layout, so a past version's value is computed
    # with that version's definition: today's aggregation over yesterday's data
    # would answer a question nobody asked.
    cards, definition_errors = _cards_to_compute(dashboard_data, request, requested_ids)

    # A text tile's live values ride along as cards of their own (see
    # `_text_value_cards`), so they get the cards' filters, link resolution,
    # `filter_expr`, caches and pushdown without a path of their own. Folded
    # back under the tile's index at the end.
    texts = _texts_to_compute(dashboard_data, request, requested_ids)
    cards = cards + [vc for text in texts for vc in _text_value_cards(text)]

    # A card reading a deleted collection (its join or its table removed) is
    # not computed: it says why it has no value, as a figure does (410).
    gone = _cards_reading_deleted_collections(project_id, cards)
    if gone:
        cards = [m for m in cards if str(m.get("index")) not in gone]

    if not cards and not texts:
        empty: dict[str, Any] = {
            "values": {idx: None for idx in [*definition_errors, *gone]},
            "filter_applied": bool(filters),
            "filter_count": len(filters),
        }
        if gone:
            empty["secondary_values"] = {
                idx: {CARD_UNAVAILABLE_KEY: DATA_COLLECTION_DELETED_MESSAGE} for idx in gone
            }
        if definition_errors:
            empty["definition_errors"] = definition_errors
        return empty

    # Build init_data mapping for load_deltatable_lite to avoid per-card API calls
    init_data: dict[str, dict] = {}
    for m in cards:
        # An unresolved collection (a text value whose `dc` the import did not
        # find) has no table to locate; it computes to null below.
        if not m.get("dc_id"):
            continue
        dc_id = str(m.get("dc_id"))
        if dc_id in init_data:
            continue
        dc_config = m.get("dc_config") or {}
        delta_loc = dc_config.get("delta_location")
        if not delta_loc:
            # Fallback: look up via deltatables_collection
            from depictio.api.v1.db import deltatables_collection

            dt = deltatables_collection.find_one({"data_collection_id": ObjectId(dc_id)})
            if dt:
                delta_loc = dt.get("delta_table_location")
        if delta_loc:
            init_data[dc_id] = {
                "delta_location": delta_loc,
                "dc_type": dc_config.get("type") or "table",
                "size_bytes": dc_config.get("size_bytes", 0),
            }

    # Filters are global (applied to any card whose DC contains the filter column).
    # The base list is what the React viewer sent. Per card we additionally
    # apply DC-link resolution so cards on a target DC pick up filters from
    # source DCs they're linked to (mirrors the Dash callback path via
    # extend_filters_via_links).
    base_filter_metadata = _build_filter_metadata(filters)

    # A genome region (a locus navigator's brush or default_region) is a place
    # to look, not a subset to summarise: cards drop it unless they opt in with
    # ``follow_region_filter`` (see ``region_scope``). Two filter lists, then,
    # and every per-DC cache below is keyed on which one a card reads.
    from depictio.api.v1.region_scope import follows_region, scope_region_filters

    region_free_filters = scope_region_filters(filters, "card")
    has_region_free_filters = len(_build_filter_metadata(region_free_filters)) > 0

    # Dedupe Delta loads per (wf_id, dc_id). One load can serve N cards.
    df_cache: dict[tuple, Any] = {}
    # Per-DC precomputed aggregation specs cache (one DB hit per unique dc_id).
    # Mirrors `/deltatables/specs/{dc_id}` shape: {column: {aggregation: value}}.
    specs_cache: dict[str, dict] = {}
    values: dict[str, Any] = {}
    # Multi-metrics card: per-card map of secondary aggregation results.
    secondary_values: dict[str, dict[str, Any]] = {}
    aggregations_per_card: dict[str, list[str]] = {}
    # Per-card selection-group resolution report (only while comparing groups).
    group_status: dict[str, list[dict]] = {}

    has_filters = len(base_filter_metadata) > 0
    logger.debug(
        f"bulk_compute_cards: dashboard={dashboard_id} cards={len(cards)} "
        f"init_data_keys={list(init_data.keys())} filters={len(base_filter_metadata)}"
    )

    # Per-DC link-resolved filter cache so we only call the link API once per
    # target DC. The result already includes the original React-supplied
    # filters, so it can be passed straight to load_deltatable_lite.
    resolved_per_dc: dict[tuple[str, bool], list[dict]] = {}

    def _resolved_filters_for(dc_id_str: str, follow_region: bool = False) -> list[dict]:
        key = (dc_id_str, follow_region)
        if key in resolved_per_dc:
            return resolved_per_dc[key]
        merged = _resolve_link_filters_cached(
            filters=filters if follow_region else region_free_filters,
            target_dc_id=dc_id_str,
            project_id=project_id,
            access_token=access_token,
            component_type="card",
        )
        resolved_per_dc[key] = _build_filter_metadata(merged)
        return resolved_per_dc[key]

    def _get_specs(dc_id_str: str) -> dict[str, dict]:
        """Return precomputed column aggregations as ``{column_name: specs_dict}``.

        The Mongo schema stores ``aggregation_columns_specs`` as a list of
        ``{name, type, description, specs}`` entries — flatten to a name-keyed
        dict for O(1) lookup. Also handle the legacy dict shape for safety.
        """
        if dc_id_str in specs_cache:
            return specs_cache[dc_id_str]
        from depictio.api.v1.db import deltatables_collection as _dt_coll

        dt = _dt_coll.find_one({"data_collection_id": ObjectId(dc_id_str)})
        agg_list = (dt or {}).get("aggregation") or []
        raw = (latest_complete_aggregation(agg_list) or {}).get("aggregation_columns_specs")

        flat: dict[str, dict] = {}
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, dict) and entry.get("name"):
                    flat[entry["name"]] = entry.get("specs") or {}
        elif isinstance(raw, dict):
            flat = raw  # legacy

        specs_cache[dc_id_str] = flat
        return flat

    # Selection groups are dashboard-global but a card's frame is not: the same
    # group has to reach every data collection on the board, and only some of
    # them spell its column the same way. Resolve once per DC — translating
    # through a declared project link where one exists — and keep why each group
    # did or didn't make it, so a card that can't compare says so.
    groups_per_dc: dict[str, tuple[list[dict], list[dict]]] = {}

    def _groups_for(dc_id_str: str) -> tuple[list[dict], list[dict]]:
        if dc_id_str not in groups_per_dc:
            groups_per_dc[dc_id_str] = _resolve_group_defs(
                group_defs=group_defs,
                target_dc_id=dc_id_str,
                project_id=project_id,
                access_token=access_token,
                component_type="card",
                target_columns=set(_get_specs(dc_id_str)) or None,
            )
        return groups_per_dc[dc_id_str]

    def _card_cache_key(
        wf_id: Any, dc_id: Any, filter_expr: str | None = None, follow_region: bool = False
    ) -> tuple:
        """``(wf_id, dc_id, filter signature, filter_expr, pin, follow_region)`` —
        the dedupe key for a card's Delta load. Cards sharing it share one loaded frame (via
        ``df_cache``), so a projected load must carry the union of their columns.

        ``filter_expr`` is part of the key because the cached frame is stored
        *after* the expression has been applied: two cards on the same DC with
        different expressions must not read each other's rows."""
        card_filters = _resolved_filters_for(str(dc_id), follow_region)
        filter_sig = tuple(
            sorted(
                (
                    str(fm.get("column_name")),
                    str(fm.get("interactive_component_type")),
                    repr(fm.get("value")),
                    repr(fm.get("case_sensitive")),
                    repr(fm.get("match_mode")),
                )
                for fm in card_filters
            )
        )
        # The pinned Delta version is part of the identity of the frame, not a
        # property of how it is read: two cards on the same collection at
        # different commits hold genuinely different data and must not share a
        # cache entry. Constant per collection today, but keyed anyway so that
        # stays true if per-component pins ever land in one request.
        # ``follow_region`` stays last: the pushdown reads it back as ``key[-1]``.
        return (
            str(wf_id),
            str(dc_id),
            filter_sig,
            filter_expr or "",
            pins.for_dc(str(dc_id)),
            follow_region,
        )

    # Column projection (#7) pre-pass: the slow Delta load is shared across
    # every card with the same (wf_id, dc_id, filter) signature, so the
    # projected load must carry the union of all sibling cards' referenced
    # columns — otherwise a sibling reusing the cached frame would find its
    # column missing and report null. The loader folds in filter columns and
    # schema-guards the set; over-inclusion only costs a little extra I/O.
    needed_cols_by_key: dict[tuple, set[str]] = {}
    for card in cards:
        wf_id = card.get("wf_id")
        dc_id = card.get("dc_id")
        column = card.get("column_name")
        aggregation = card.get("aggregation")
        if not (wf_id and dc_id and column and aggregation):
            continue
        card_filter_expr = card.get("filter_expr")
        key_cols = needed_cols_by_key.setdefault(
            _card_cache_key(wf_id, dc_id, card_filter_expr, follows_region(card)), set()
        )
        key_cols.add(column)
        key_cols |= _card_payload_columns(card)
        # `top` / `top_share` sum a second column per category.
        if card.get("weight"):
            key_cols.add(str(card["weight"]))
        # The expression is applied to the projected frame, so its columns have
        # to survive the projection even when no card displays them.
        key_cols |= _filter_expr_columns(card_filter_expr)
        # Group comparison annotates the frame from the groups' real source
        # columns — project them in (the loader schema-guards absent ones).
        # The RESOLVED columns: a group that reaches this DC through a link
        # annotates on the link's column, and projecting the group's original
        # one would leave the annotation without its input.
        if compare_groups:
            key_cols |= group_source_columns(_groups_for(str(dc_id))[0])

    # Cards sharing a cache key share one Delta read; group them so the pushdown
    # below can answer all of their aggregations in a single query.
    cards_by_key: dict[tuple, list[dict]] = {}
    for card in cards:
        if not (card.get("wf_id") and card.get("dc_id") and card.get("column_name")):
            continue
        cards_by_key.setdefault(
            _card_cache_key(
                card["wf_id"], card["dc_id"], card.get("filter_expr"), follows_region(card)
            ),
            [],
        ).append(card)

    # ``(component_index, aggregation) -> value`` filled by the pushdown pass.
    pushdown_values: dict[tuple[str, str], Any] = {}
    pushdown_tried: set[tuple] = set()

    def _try_pushdown(
        cache_key: tuple, wf_id: Any, dc_id: Any, filter_expr: str | None = None
    ) -> None:
        """Answer every aggregation on ``cache_key``'s cards with one scan query.

        This is the path that used to force a full frame load: as soon as any
        interactive filter is set, the precomputed-specs fast path can't serve
        the cards, and each distinct (dc, filter) combination collected the whole
        Delta table into memory just to reduce one column to a scalar. Evaluating
        the same reductions as expressions over the lazy scan reads the column
        with parquet pushdown and materialises nothing.

        Cards needing an aggregation without an expression form (``box_plot_stats``)
        are simply left out of ``pushdown_values`` — the main loop then falls back
        to the load for those, exactly as before.
        """
        from depictio.api.v1.deltatables_utils import open_deltatable_scan

        key_cards = cards_by_key.get(cache_key) or []
        exprs = []
        aliases: list[tuple[str, str]] = []  # (component_index, aggregation)
        for card in key_cards:
            column = card.get("column_name")
            wanted = [card.get("aggregation")] + list(card.get("aggregations") or [])
            for agg in wanted:
                if not agg:
                    continue
                cidx = str(card.get("index"))
                if (cidx, agg) in dict.fromkeys(aliases):
                    continue
                expr = _agg_expr(str(column), str(agg), card.get("weight"))
                if expr is None:
                    continue
                alias = f"c{len(aliases)}"
                exprs.append(expr.alias(alias))
                aliases.append((cidx, str(agg)))
        if not exprs:
            return

        scan = open_deltatable_scan(
            workflow_id=ObjectId(str(wf_id)) if not isinstance(wf_id, ObjectId) else wf_id,
            data_collection_id=str(dc_id),
            # The key's last slot is whether its cards follow the region.
            metadata=_resolved_filters_for(str(dc_id), bool(cache_key[-1])) or None,
            init_data=init_data,
            select_columns=sorted(needed_cols_by_key.get(cache_key, set())) or None,
            # A reduction over the scan is still a read: unpinned, it would answer
            # a historical request with today's numbers.
            delta_version=pins.for_dc(str(dc_id)),
        )
        if scan is None:
            return
        try:
            # Every card on this key shares the same ``filter_expr`` (it is part
            # of the key), so narrowing the scan once serves all of them.
            if filter_expr:
                from depictio.models.components.filter_expr import build_filter_expr

                scan = scan.filter(build_filter_expr(filter_expr))
            row = scan.select(exprs).collect().row(0)
        except Exception as e:
            logger.warning(f"bulk_compute_cards: pushdown failed for {cache_key}: {e}")
            return
        for (cidx, agg), value in zip(aliases, row):
            pushdown_values[(cidx, agg)] = _coerce_agg_result(value, agg)
        logger.debug(
            f"bulk_compute_cards: pushdown answered {len(aliases)} aggregation(s) "
            f"for {cache_key} without loading a frame"
        )

    for card in cards:
        idx = str(card.get("index"))
        wf_id = card.get("wf_id")
        dc_id = card.get("dc_id")
        column = card.get("column_name")
        aggregation = card.get("aggregation")
        secondary_aggs_raw = card.get("aggregations") or []
        secondary_aggs = [a for a in secondary_aggs_raw if a and a != aggregation]
        card_filter_expr = card.get("filter_expr")
        if secondary_aggs:
            aggregations_per_card[idx] = secondary_aggs
        # A text tile's value prints one number: no group comparison strip.
        card_compare = compare_groups and not card.get("text_value")

        if not (wf_id and dc_id and column and aggregation):
            # A text value whose collection this run lacks is expected, not a fault.
            (logger.debug if card.get("text_value") else logger.warning)(
                f"bulk_compute_cards: skipping {idx}: wf_id={wf_id} dc_id={dc_id} "
                f"column={column} aggregation={aggregation}"
            )
            values[idx] = None
            continue

        # Fast path (no filters): read precomputed aggregation from
        # aggregation_columns_specs. Mirrors what the Dash callback does via
        # compute_value's `cols_json` short-circuit. Avoids touching raw Delta
        # data — necessary for DCs whose Delta file has corrupted columns.
        # A card-level ``filter_expr`` narrows the rows before aggregating, so the
        # precomputed specs — computed over the whole collection — are the wrong
        # answer for it. Skip straight to a path that can apply the expression.
        #
        # Skipped entirely too when this collection is pinned to an older commit:
        # the specs describe the *latest* aggregation, so using them for a
        # historical read would report today's mean under a past label — the
        # one failure mode this feature exists to prevent. The slow path reads
        # the pinned commit and is correct by construction.
        card_follows = follows_region(card)
        card_has_filters = has_filters if card_follows else has_region_free_filters
        # `top` / `top_share` are never in the specs: a spec that happens to be
        # called `top` (a describe()'s most frequent value) ignores the weight.
        if (
            not card_has_filters
            and not card_filter_expr
            and aggregation not in _TOP_AGGREGATIONS
            and pins.for_dc(str(dc_id)) is None
        ):
            specs = _get_specs(str(dc_id))
            col_specs = specs.get(column) or {}
            specs_value = _spec_value(col_specs, aggregation)
            if specs_value is not None:
                values[idx] = (
                    float(specs_value) if isinstance(specs_value, (int, float)) else specs_value
                )
                logger.debug(
                    f"bulk_compute_cards: {idx} ({aggregation}/{column}) = {values[idx]} (specs)"
                )
                # Decide whether the fast path can short-circuit. We can skip
                # the slow Delta load only if:
                #   (a) all requested ``secondary_aggs`` are present in the
                #       precomputed column specs, AND
                #   (b) the layout needs no server-computed payload (a grouped
                #       breakdown, a histogram, threshold counts…, none of which
                #       the per-column specs carry).
                needs_breakdown = _needs_server_payload(card)
                if secondary_aggs:
                    sec: dict[str, Any] = {}
                    all_specs_present = True
                    for sa in secondary_aggs:
                        sv = _spec_value(col_specs, sa)
                        if sv is None:
                            all_specs_present = False
                            break
                        sec[sa] = float(sv) if isinstance(sv, (int, float)) else sv
                    if all_specs_present and not needs_breakdown and not card_compare:
                        secondary_values[idx] = sec
                        continue
                    # Fall through to slow path to compute secondary values
                    # and/or the breakdown / group-compare payload.
                elif not needs_breakdown and not card_compare:
                    continue
                # else: fall through to slow path so the breakdown gets
                # computed even though the hero value came from specs.

        # Slow path: the precomputed specs couldn't serve this card (filters
        # changed the input set, or the aggregation isn't in the specs).
        # Cache key includes the filter signature so two cards on the same DC
        # with different (link-resolved) filter sets don't collide.
        card_filters = _resolved_filters_for(str(dc_id), card_follows)
        cache_key = _card_cache_key(wf_id, dc_id, card_filter_expr, card_follows)

        # Try the scan-level pushdown once per cache key before considering a
        # load. It answers every expressible aggregation for all cards sharing
        # the key in one query, so a dashboard of N filtered cards over one DC
        # costs one column scan rather than one full-frame collect.
        if cache_key not in pushdown_tried:
            pushdown_tried.add(cache_key)
            _try_pushdown(cache_key, wf_id, dc_id, card_filter_expr)

        needs_breakdown_payload = _needs_server_payload(card)
        wanted_aggs = [aggregation] + list(secondary_aggs)
        # Group comparison needs the frame in hand, so it disables the
        # scalar-only pushdown short-circuit like a breakdown payload does.
        fully_pushed = (
            not needs_breakdown_payload
            and not card_compare
            and all((idx, a) in pushdown_values for a in wanted_aggs)
        )
        if fully_pushed:
            values[idx] = pushdown_values[(idx, aggregation)]
            if secondary_aggs:
                secondary_values[idx] = {a: pushdown_values[(idx, a)] for a in secondary_aggs}
            logger.debug(
                f"bulk_compute_cards: {idx} ({aggregation}/{column}) = {values[idx]} (pushdown)"
            )
            continue

        df = df_cache.get(cache_key)
        if df is None:
            try:
                project_cols = sorted(needed_cols_by_key.get(cache_key, set())) or None
                df = load_deltatable_lite(
                    workflow_id=ObjectId(str(wf_id)) if not isinstance(wf_id, ObjectId) else wf_id,
                    data_collection_id=str(dc_id),
                    metadata=card_filters if card_filters else None,
                    select_columns=project_cols,
                    init_data=init_data,
                    delta_version=pins.for_dc(str(dc_id)),
                )
                # The card's own conditional-aggregation expression narrows the
                # rows before anything is reduced. Applied here rather than per
                # card because ``cache_key`` carries the expression, so every
                # card sharing this frame declared the same one.
                if df is not None and card_filter_expr:
                    from depictio.models.components.filter_expr import apply_filter_expr

                    df = apply_filter_expr(df, card_filter_expr)
                logger.debug(
                    f"bulk_compute_cards: loaded {cache_key}: shape={df.shape if df is not None else None}"
                )
            except Exception as e:
                logger.warning(
                    f"bulk_compute_cards: DC load failed for {cache_key}: {e}", exc_info=True
                )
                # Only null out cards the specs fast path didn't already serve:
                # compare mode routes specs-served cards through this load too,
                # and a comparison must never blank a good hero value (e.g. the
                # corrupted-Delta case the specs path exists for).
                values.setdefault(idx, None)
                continue
            df_cache[cache_key] = df

        if column not in df.columns:
            logger.warning(
                f"bulk_compute_cards: column {column!r} not in df for {idx}; "
                f"available cols (first 10): {df.columns[:10]}"
            )
            values.setdefault(idx, None)
            continue

        if aggregation in _TOP_AGGREGATIONS:
            values[idx] = _frame_top_value(df, str(column), aggregation, card.get("weight"))
        else:
            values[idx] = _agg_value(df[column], aggregation)
        logger.debug(f"bulk_compute_cards: {idx} ({aggregation}/{column}) = {values[idx]}")

        sec_results: dict[str, Any] = {}
        if secondary_aggs:
            for sa in secondary_aggs:
                sec_results[sa] = _agg_value(df[column], sa)

        # Categorical secondary layouts: compute a top-N breakdown over
        # ``breakdown_col``. The renderer reads this payload from
        # ``sec_results['__breakdown__']`` and chooses how to display it
        # (mini-bars / concentration line / composition bar / donut).
        # ``compute_breakdown`` is shared with the builder-preview endpoint, so
        # a card's preview and its saved self show the same numbers.
        breakdown_col = card.get("breakdown_col")
        sec_layout = card.get("secondary_layout") or "vertical"
        if breakdown_col and sec_layout in _BREAKDOWN_LAYOUTS and breakdown_col in df.columns:
            try:
                sec_results["__breakdown__"] = compute_breakdown(
                    df,
                    column=column,
                    breakdown_col=breakdown_col,
                    aggregation=card.get("aggregation") or "count",
                    top_n_count=int(card.get("top_n_count") or 3),
                )
            except Exception as e:
                logger.warning(
                    f"bulk_compute_cards: breakdown on {breakdown_col!r} failed for {idx}: {e}"
                )

        # Numeric / QC secondary layouts. Same contract as the breakdown above:
        # one synthetic key in ``sec_results`` the renderer reads, computed by
        # the shared helper the preview endpoint also calls.
        if sec_layout in NUMERIC_LAYOUTS:
            try:
                payload = _numeric_layout_payload(df, card, column, sec_layout)
                if payload is not None:
                    sec_results[f"__{sec_layout}__"] = payload
            except Exception as e:
                logger.warning(
                    f"bulk_compute_cards: {sec_layout} on {column!r} failed for {idx}: {e}"
                )

        # Per-group comparison of the card's hero aggregation. `None` when the
        # comparison can't be computed exactly for this card (group column not
        # in the frame) — the card then renders without a strip rather than
        # with wrong numbers. For layouts with a compact per-group form
        # (GROUP_COMPARABLE_LAYOUTS) each entry additionally carries the same
        # sub-payload shape the card's own secondary layout uses, computed over
        # that group's partition, so the client can draw one mini-rendering per
        # group in the group's color.
        if card_compare:
            # Recorded before the comparison is attempted, so a card whose
            # payload computation then fails still reports which groups could
            # reach its data collection and which could not.
            group_status[idx] = _groups_for(str(dc_id))[1]
            try:
                payload_fn = None
                gc_domain = None
                # The tuple is the single gate: a layout absent from it keeps
                # chips-only comparison no matter what the dispatch below could
                # compute for it.
                if sec_layout not in GROUP_COMPARABLE_LAYOUTS:
                    pass
                elif sec_layout in ("box_plot", "histogram"):
                    # Shared domain over the whole (filtered) frame: the client
                    # draws every group's slim box / sparkbars against one axis
                    # — self-scaled shapes would render four identical forms
                    # for four wildly different groups.
                    numeric = df[column].cast(pl.Float64, strict=False).drop_nulls()
                    if sec_layout == "box_plot":
                        # Per-group outlier cap far below the hero's 100: the
                        # payload is repeated once per group.
                        payload_fn = lambda part: compute_box_plot_stats(  # noqa: E731
                            part[column], max_outliers=20
                        )
                        if numeric.len() > 0:
                            gc_domain = {"min": float(numeric.min()), "max": float(numeric.max())}
                    elif numeric.len() > 1 and numeric.min() != numeric.max():
                        h_lo, h_hi = float(numeric.min()), float(numeric.max())
                        payload_fn = lambda part: compute_histogram(  # noqa: E731
                            part, column, domain=(h_lo, h_hi)
                        )
                        gc_domain = {"min": h_lo, "max": h_hi}
                elif (
                    sec_layout in _BREAKDOWN_LAYOUTS
                    and breakdown_col
                    and breakdown_col in df.columns
                ):
                    # One breakdown per group partition: donut draws a mini-ring
                    # per group, the other breakdown layouts a composition meter
                    # per group (each is read alone at this scale, so divergent
                    # category sets are acceptable).
                    payload_fn = lambda part: compute_breakdown(  # noqa: E731
                        part,
                        column=column,
                        breakdown_col=breakdown_col,
                        aggregation=card.get("aggregation") or "count",
                        top_n_count=int(card.get("top_n_count") or 3),
                    )
                elif sec_layout == "trend":
                    trend_axis = card.get("trend_col")
                    if trend_axis and str(trend_axis) in df.columns:
                        # Same shared-scale rule as the histogram, on x: one
                        # axis grid over the whole frame, every group's series
                        # aligned on it so the client can overlay them.
                        grid = trend_axis_grid(df, str(trend_axis))
                        if grid is not None:
                            trend_agg = str(card.get("aggregation") or "count")
                            payload_fn = lambda part: compute_trend_on_grid(  # noqa: E731
                                part, column, str(trend_axis), trend_agg, grid
                            )
                elif sec_layout in ("threshold", "completeness", "uniqueness"):
                    payload_fn = lambda part: _numeric_layout_payload(  # noqa: E731
                        part, card, column, sec_layout
                    )
                group_compare = compute_group_compare(
                    df,
                    _groups_for(str(dc_id))[0],
                    column,
                    aggregation,
                    _agg_expr,
                    _coerce_agg_result,
                    agg_value_fn=_agg_value,
                    payload_fn=payload_fn,
                    include_overall=include_overall,
                )
                if group_compare is not None:
                    # The layout discriminator tells the client which compact
                    # renderer the payloads belong to; coverage and gauge need
                    # no server payload (value + the authored coverage_max
                    # suffice) but still go through the tuple gate.
                    if payload_fn is not None or (
                        sec_layout in ("coverage", "gauge")
                        and sec_layout in GROUP_COMPARABLE_LAYOUTS
                    ):
                        group_compare["layout"] = sec_layout
                    if gc_domain is not None:
                        group_compare["domain"] = gc_domain
                    if not include_other:
                        group_compare["other"] = None
                    sec_results["__group_compare__"] = group_compare
            except Exception as e:
                logger.warning(f"bulk_compute_cards: group compare failed for {idx}: {e}")

        if sec_results:
            secondary_values[idx] = sec_results

    # Each text tile's values back under its own index, with the run
    # parameters its placeholders name.
    run_params = _project_run_params(project_id) if any(map(_text_params, texts)) else {}
    for text in texts:
        text_idx = str(text.get("index"))
        folded: dict[str, Any] = {
            name: values.pop(f"{text_idx}::{name}", None) for name in (text.get("values") or {})
        }
        for key in _text_params(text):
            folded[f"param:{key}"] = run_params.get(key)
        values[text_idx] = folded

    # A text tile's value (``<text>::<name>``) is folded above and stays null.
    for idx in gone:
        if "::" not in idx:
            values[idx] = None
            secondary_values[idx] = {CARD_UNAVAILABLE_KEY: DATA_COLLECTION_DELETED_MESSAGE}

    result: dict[str, Any] = {
        "values": values,
        "secondary_values": secondary_values,
        "aggregations": aggregations_per_card,
        "group_status": group_status,
        "filter_applied": len(base_filter_metadata) > 0,
        "filter_count": len(base_filter_metadata),
    }
    if include_icons:
        from depictio.api.v1.services.icons import resolve_icons

        result["icons"] = resolve_icons(m.get("icon_name") for m in cards)
    if definition_errors:
        for idx in definition_errors:
            values.setdefault(idx, None)
        result["definition_errors"] = definition_errors
    return result


# ============================================================================
# React viewer: figure rendering
# ============================================================================


def _emit_timing_headers(response, timings, t0, _time_mod) -> None:
    """Attach the per-render telemetry headers the benchmark harness reads.

    ``timings`` is the per-stage dict a render task/endpoint produced (may be
    ``None``); ``t0`` is a ``perf_counter()`` stamp taken when server-side
    handling began, so ``X-Total-Ms`` covers the whole endpoint, not just the
    compute. Purely additive telemetry — clients ignore unknown headers.

    Beyond timing, this reports *what the render had to touch*, which is what
    makes a latency number interpretable: ``X-Rows-Loaded`` is 0 when a
    scan-level aggregate served the request (nothing was materialised),
    ``X-Frame-Bytes`` is the honest in-memory footprint, and ``X-Peak-RSS-MB``
    is a process high-water mark — deliberately not a per-render figure, since
    RSS never comes back down.
    """
    timings = timings or {}
    if timings.get("load_ms") is not None:
        response.headers["X-Load-Ms"] = str(timings["load_ms"])
    if timings.get("build_ms") is not None:
        response.headers["X-Build-Ms"] = str(timings["build_ms"])
    for header, key in (
        ("X-Rows-Loaded", "rows_loaded"),
        ("X-Rows-Displayed", "rows_displayed"),
        ("X-Frame-Bytes", "frame_bytes"),
    ):
        if timings.get(key) is not None:
            response.headers[header] = str(int(timings[key]))
    if timings.get("aggregated") is not None:
        response.headers["X-Aggregated"] = "1" if timings["aggregated"] else "0"
    if timings.get("cache") is not None:
        response.headers["X-Cache"] = str(timings["cache"])
    try:
        import resource

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux reports KiB, macOS reports bytes.
        mb = rss / 1024 if sys.platform != "darwin" else rss / (1024 * 1024)
        response.headers["X-Peak-RSS-MB"] = f"{mb:.1f}"
    except Exception:
        pass
    response.headers["X-Total-Ms"] = f"{(_time_mod.perf_counter() - t0) * 1000:.1f}"


def _emit_link_headers(response, merged: list[dict]) -> None:
    """Report how much cross-DC translation this render carried.

    ``X-Link-Values`` is the number of values the link resolution injected and
    ``X-Link-Hops`` how many links the filter travelled. Without them a slow
    filtered render is indistinguishable from a fast one whose filter happened to
    translate into millions of values — the size of the translation is a
    property of the *topology*, and it belongs next to the latency it explains.

    Link-resolved filters are the ones ``extend_filters_via_links`` tags with a
    ``link_<id>[_<id>...]`` index, one link id per hop. Purely additive
    telemetry; unknown headers are ignored by clients.

    Counted per distinct ``(column, values)`` rather than per filter: when a
    project declares two routes to the same target — say a direct link and a
    chain through a third collection — both resolve to the same value set and
    both are injected, so summing the filters would report twice the number of
    values the translation actually produced.
    """
    injected = [f for f in merged if str(f.get("index", "")).startswith("link_")]
    if not injected:
        return
    distinct: dict[tuple, int] = {}
    for f in injected:
        values = f.get("value") or []
        key = (f.get("column_name"), tuple(sorted(str(v) for v in values)))
        distinct[key] = len(values)
    response.headers["X-Link-Values"] = str(sum(distinct.values()))
    response.headers["X-Link-Hops"] = str(
        max(len(str(f["index"]).removeprefix("link_").split("_")) for f in injected)
    )


def _cached_row_count(
    wf_oid, dc_id: str, filter_metadata, init_data, count_fn, delta_version: int | None = None
) -> int:
    """Row count for a (dc, filters) pair, memoised until the data version changes.

    AG Grid's infinite row model requests one block per scroll and each block
    needs the total to size the scrollbar. The count is a pushdown, but running
    it per block still re-reads parquet statistics for a number that cannot
    change while the user scrolls. The aggregation version salt is in the key, so
    an ingest invalidates it for free.

    ``delta_version`` counts a pinned commit and is part of the key. Without it
    in the key, whichever of a live and a pinned grid counted first would size
    the other's scrollbar — and under a filter the two totals genuinely differ.

    Falls back to counting directly if the cache is unavailable — this is an
    optimisation, and a wrong total would break the grid's paging.
    """
    from depictio.api.v1.deltatables_utils import _generate_filter_hash, _version_salt_for

    def _count() -> int:
        return count_fn(
            workflow_id=wf_oid,
            data_collection_id=dc_id,
            metadata=filter_metadata or None,
            init_data=init_data,
            delta_version=delta_version,
        )

    try:
        from depictio.api.cache import get_cache

        filter_hash = _generate_filter_hash(filter_metadata) if filter_metadata else "nofilter"
        key = f"rowcount_{dc_id}_{filter_hash}_{_version_salt_for(dc_id, delta_version)}"
        cache = get_cache()
        cached = cache.get(key)
        if cached is not None:
            return int(cached)
        total = _count()
        cache.set(key, int(total))
        return total
    except Exception as exc:
        logger.debug(f"_cached_row_count: cache unavailable ({exc}); counting directly")
        return _count()


#: Table-tile fields that make up its column formatting.
_TABLE_FORMAT_KEYS = ("columns_format", "format_rules", "summary_row")


def _table_format_columns(component: dict) -> list[str]:
    """Columns a table's formatting reads: its bars and scales and its rules'."""
    columns = [c for c in (component.get("columns_format") or {}) if isinstance(c, str)]
    for rule in component.get("format_rules") or []:
        if isinstance(rule, dict) and isinstance(rule.get("column"), str):
            columns.append(rule["column"])
    return list(dict.fromkeys(columns))


def _table_format_aggregates(
    wf_oid,
    dc_id: str,
    filter_metadata,
    init_data,
    schema: dict,
    component: dict,
    delta_version: int | None = None,
) -> tuple[dict | None, dict | None]:
    """``(column_stats, summary)`` for a table that asks for formatting, else ``(None, None)``.

    Bars and colour scales need each column's range and the pinned summary row
    one aggregate per column, both over the *filtered rows* (not the page).
    Every block of the infinite row model repeats the request, so the answer is
    memoised per (dc, filters, data version, pin, spec) like ``_cached_row_count``
    and only the first block pays for the scan. A failure costs the formatting,
    never the page.
    """
    import hashlib
    import json

    from depictio.api.v1.deltatables_utils import (
        _generate_filter_hash,
        _version_salt_for,
        load_deltatable_lite,
        open_deltatable_scan,
    )
    from depictio.api.v1.services.table_format import (
        aggregate_table_format,
        format_columns,
        histogram_columns,
    )

    columns_format = component.get("columns_format") or {}
    summary_row = component.get("summary_row") or {}
    if not columns_format and not summary_row:
        return None, None
    ranged, summary = format_columns(columns_format, summary_row, schema)
    hist = histogram_columns(columns_format, schema)
    if not ranged and not summary and not hist[1]:
        return ({} if columns_format else None), ({} if summary_row else None)

    def _compute() -> dict:
        needed = list(dict.fromkeys([*ranged, *summary, *hist[1]]))
        scan = open_deltatable_scan(
            workflow_id=wf_oid,
            data_collection_id=dc_id,
            metadata=filter_metadata or None,
            init_data=init_data,
            select_columns=needed,
            delta_version=delta_version,
        )
        if scan is None:
            scan = load_deltatable_lite(
                workflow_id=wf_oid,
                data_collection_id=dc_id,
                metadata=filter_metadata or None,
                select_columns=needed,
                init_data=init_data,
                delta_version=delta_version,
            ).lazy()
        stats, values = aggregate_table_format(scan, schema, ranged, summary, hist)
        return {"column_stats": stats, "summary": values}

    key: str | None = None
    cache = None
    result: dict | None = None
    try:
        from depictio.api.cache import get_cache

        spec = json.dumps([ranged, summary, hist], sort_keys=True)
        filter_hash = _generate_filter_hash(filter_metadata) if filter_metadata else "nofilter"
        key = (
            f"tablefmt_{dc_id}_{filter_hash}_{_version_salt_for(dc_id, delta_version)}_"
            f"{hashlib.sha1(spec.encode()).hexdigest()[:10]}"
        )
        cache = get_cache()
        result = cache.get(key)
    except Exception as exc:
        logger.debug(f"_table_format_aggregates: cache unavailable ({exc}); computing directly")
        cache = None
    if result is None:
        # Computed once: a scan that fails costs the formatting, not a second scan.
        try:
            result = _compute()
        except Exception as exc:
            logger.warning(f"render_table: formatting aggregates failed for {dc_id}: {exc}")
            return None, None
        if cache is not None and key is not None:
            try:
                cache.set(key, result)
            except Exception as exc:
                logger.debug(f"_table_format_aggregates: cache write failed ({exc})")
    return (
        result["column_stats"] if columns_format else None,
        result["summary"] if summary_row else None,
    )


def _table_distribution(
    wf_oid,
    dc_id: str,
    filter_metadata,
    init_data,
    schema: dict,
    wanted: dict,
    delta_version: int | None = None,
) -> dict | None:
    """Rows of the table's Distribution view: ``{"rows", "total", "sampled"}``, or ``None``.

    ``wanted`` is the request's ``{"columns": [...], "extra": [...]}``: the numeric
    columns to draw and the columns that colour or identify a point (a grouping
    column, the row key). Over the *filtered rows*, thinned to the sampling cap
    (``DISTRIBUTION_CAP``). A failure costs the view, never the page.
    """
    from depictio.api.v1.deltatables_utils import load_deltatable_lite, open_deltatable_scan
    from depictio.api.v1.services.table_format import DISTRIBUTION_CAP, sample_distribution

    if not isinstance(wanted, dict):
        return None
    columns = [c for c in (wanted.get("columns") or []) if isinstance(c, str)][:12]
    extra = [c for c in (wanted.get("extra") or []) if isinstance(c, str)][:6]
    needed = [c for c in dict.fromkeys([*columns, *extra]) if c in schema]
    if not needed:
        return None
    try:
        scan = open_deltatable_scan(
            workflow_id=wf_oid,
            data_collection_id=dc_id,
            metadata=filter_metadata or None,
            init_data=init_data,
            select_columns=needed,
            delta_version=delta_version,
        )
        if scan is None:
            scan = load_deltatable_lite(
                workflow_id=wf_oid,
                data_collection_id=dc_id,
                metadata=filter_metadata or None,
                select_columns=needed,
                init_data=init_data,
                delta_version=delta_version,
            ).lazy()
        return sample_distribution(scan, schema, columns, extra, DISTRIBUTION_CAP)
    except Exception as exc:
        logger.warning(f"render_table: distribution sample failed for {dc_id}: {exc}")
        return None


def _load_natural_page(
    wf_oid,
    dc_id: str,
    filter_metadata,
    init_data,
    select_columns,
    start: int,
    limit: int,
    delta_version: int | None = None,
):
    """One page of an unsorted table, with the offset pushed into the scan.

    ``open_deltatable_scan`` gives a filtered + projected lazy scan; slicing it
    before collecting keeps the cost flat in the page number, where loading
    ``start + limit`` rows and slicing afterwards is quadratic in it.

    Falls back to the row loader when the scan can't be built, matching every
    other ``open_deltatable_scan`` caller. That fallback keeps the old
    materialise-then-slice shape, which is correct — just costlier on deep pages.

    ``delta_version`` reaches both paths. The fallback is the one to watch: a
    pin that cannot be honoured makes the scan fail, and an unpinned fallback
    would then answer the historical request with current rows and a 200.
    Pinned, the fallback fails the same way and the endpoint reports it.
    """
    from depictio.api.v1.deltatables_utils import load_deltatable_lite, open_deltatable_scan

    try:
        scan = open_deltatable_scan(
            workflow_id=wf_oid,
            data_collection_id=dc_id,
            metadata=filter_metadata or None,
            init_data=init_data,
            select_columns=select_columns,
            delta_version=delta_version,
        )
        if scan is not None:
            page = scan.slice(start, limit).collect()
            if "depictio_aggregation_time" in page.columns:
                page = page.drop("depictio_aggregation_time")
            return page
    except Exception as exc:
        logger.warning(
            f"render_table: scan-level paging failed for {dc_id} ({exc}) — using the row loader"
        )

    df = load_deltatable_lite(
        workflow_id=wf_oid,
        data_collection_id=dc_id,
        metadata=filter_metadata or None,
        limit_rows=start + limit,
        init_data=init_data,
        select_columns=select_columns,
        delta_version=delta_version,
    )
    return df.slice(start, limit)


@dashboards_endpoint_router.post("/render_figure/{dashboard_id}/{component_id}")
async def render_figure_endpoint(
    dashboard_id: PyObjectId,
    component_id: str,
    request: dict,
    response: Response,
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """Render a Plotly figure component as JSON for the React viewer.

    Mirrors what `_process_single_figure` does in the Dash callback at
    ``depictio.dash.modules.figure_component.callbacks.core.py:676`` — loads
    the data collection, applies filters, calls `_create_figure_from_data`
    (UI mode) or `_process_code_mode_figure` (code mode), and returns the
    Plotly figure dict ready for ``react-plotly.js``.

    Heavy work (delta load + Plotly build) runs on Celery when the render is
    actually heavy — code mode, or a source frame at/above
    `offload_size_threshold_bytes` — or unconditionally if
    `offload_rendering` is forced on (see `should_offload_render`). Cheap
    interactive figures build inline to skip the broker round-trip. Reuses the
    `build_figure_preview` task — preview and render share the exact same
    code path on the worker.

    Request body:
        {"filters": [...], "theme": "light" | "dark", "full_load": bool,
         "groups": [{name, column_name, values, color}], "color_by_group": bool,
         "color_by_column": {"column_name": str, "color_map": {value: "#rrggbb"}},
         "grouping_display": "color" | "facet",
         "group_keep_color": bool,  # facet by group, keep the figure's colours
         "group_overall": bool,  # with it, an "All" panel of every row first
         "include_other": bool,
         "style": {"figure_style": "default" | "minimal",
                   "header_title": bool, "hide_legend": bool}}

    ``full_load`` (default False) bypasses the point-plot row cap so the client
    can explicitly render every point on demand (slow on large datasets).

    ``style`` (optional) overrides the figure's own look: a highlight drawing
    this figure on another tab sends its own style and header. Without it the
    figure's ``figure_style`` applies, else its grid section's (see
    ``figure_style_payload``).

    ``groups`` + ``color_by_group`` (optional) ask for the figure to be colored
    by the caller's selection groups (issue #89); ``color_by_column`` asks for
    the dashboard-global color-by-a-real-column override instead (groups win
    when both are present). All sanitized here at the trust boundary, applied
    in ``build_figure_preview``.

    Response:
        {"figure": <plotly fig dict>, "metadata": {visu_type, ...}}

    ``metadata.group_status`` (present whenever ``color_by_group`` was asked
    for) is one entry per submitted group saying whether it reached this
    figure's data collection — directly, through a declared project link, or
    not at all, with the reason. See ``resolve_group_defs_for_dc``.
    """
    from depictio.api.v1.services.figure.groups import (
        sanitize_color_by_column,
        sanitize_group_defs,
        sanitize_grouping_display,
    )

    filters = request.get("filters") or []
    theme = request.get("theme") or "light"
    full_load = bool(request.get("full_load", False))
    group_defs = sanitize_group_defs(request.get("groups"))
    color_by_group = bool(request.get("color_by_group", False)) and bool(group_defs)
    color_by_column = (
        None if color_by_group else sanitize_color_by_column(request.get("color_by_column"))
    )
    grouping_display = sanitize_grouping_display(request.get("grouping_display"))

    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")

    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")

    pins = _data_pins(request, dashboard_data)
    # A past version's definition when the body names one: without it, that
    # version's data would be drawn with today's chart, a histogram shown as the
    # box plot it later became.
    component = _render_component(dashboard_data, component_id, "figure", request)

    wf_id = component.get("wf_id")
    dc_id = component.get("dc_id")
    if not wf_id or not dc_id:
        raise HTTPException(status_code=400, detail="Component missing wf_id/dc_id.")
    _require_live_data_collection(project_id, dc_id)

    # Off the event loop. This endpoint is ``async def``, and link resolution is
    # fully synchronous — a pymongo ``find_one`` plus, when links apply, an HTTP
    # round-trip. Running it inline blocks the uvicorn worker's loop for its
    # whole duration, so a burst of filtered figure renders stalls not just each
    # other but every unrelated request that worker owns. (The other render
    # endpoints are plain ``def`` and already get a threadpool for free.)
    # A genome region reaches a figure only when its encodings name a region
    # column, or when it opts in (``region_scope``).
    from depictio.api.v1.region_scope import scope_region_filters

    filters = scope_region_filters(filters, "figure", component)
    merged_filters = await run_in_threadpool(
        _resolve_link_filters_cached,
        filters,
        str(dc_id),
        project_id,
        access_token,
        "figure",
    )
    _emit_link_headers(response, merged_filters)
    filter_metadata = _build_filter_metadata(merged_filters)

    # Build a JSON-safe payload for the task. ObjectIds in the component dict
    # are normalized to strings so the JSON serializer doesn't choke; the task
    # body re-coerces wf_id back to ObjectId for `load_deltatable_lite`.
    dc_config = component.get("dc_config") or {}
    mode = component.get("mode", "ui")
    category_colors = effective_category_colors(dashboard_data)
    metadata = {
        "wf_id": str(wf_id),
        "dc_id": str(dc_id),
        "dc_config": convert_objectid_to_str(dc_config),
        "visu_type": component.get("visu_type", "scatter"),
        "dict_kwargs": merge_category_colors(
            category_colors,
            merge_dashboard_brand_theme(
                family_brand_theme(dashboard_data), component.get("dict_kwargs") or {}
            ),
        ),
        "mode": mode,
        "code_content": component.get("code_content", ""),
        "selection_enabled": bool(component.get("selection_enabled", False)),
        "selection_column": component.get("selection_column"),
        "max_points": component.get("max_points"),
    }

    # Offload to Celery only when the render is actually heavy. A blanket
    # offload taxes cheap interactive figures with the broker + result-backend
    # round-trip and poll-loop latency for no benefit; see should_offload_render.
    try:
        size_bytes = int(dc_config.get("size_bytes") or 0)
    except (TypeError, ValueError):
        size_bytes = 0
    offload = should_offload_render(
        force=settings.celery.offload_rendering,
        code_mode=(mode == "code"),
        size_bytes=size_bytes,
        threshold_bytes=settings.celery.offload_size_threshold_bytes,
    )
    response.headers["X-Celery-Path"] = "offloaded" if offload else "inline"

    # A group captured on another data collection only ever reached this one if
    # it happened to spell the column the same way. Translate it through any
    # link the project declares, and keep the verdict per group so a group that
    # cannot reach this figure is reported rather than silently missing.
    group_status: list[dict] = []
    if color_by_group:
        group_defs, group_status = await run_in_threadpool(
            _resolve_group_defs,
            group_defs,
            str(dc_id),
            project_id,
            access_token,
            "figure",
        )

    payload = {
        "metadata": metadata,
        "filter_metadata": filter_metadata,
        "theme": theme,
        "delta_version": pins.for_dc(str(dc_id)),
        "full_load": full_load,
        # Whether the caller may see a code failure's detail: editors keep the
        # executor message; a viewer or anonymous visitor gets the generic
        # message, with no traceback lines or paths.
        "code_error_detail": check_project_permission(project_id, current_user, "editor"),
        # The figure's own style, else its section's; a highlight drawing this
        # figure on another tab asks for its own through `style`.
        "style": figure_style_payload(component, dashboard_data, request.get("style")),
    }
    if category_colors:
        payload["category_colors"] = category_colors
    if color_by_group:
        payload["groups"] = group_defs
        payload["color_by_group"] = True
        if request.get("include_other") is False:
            payload["include_other"] = False
    elif color_by_column:
        payload["color_by_column"] = color_by_column
    if (color_by_group or color_by_column) and grouping_display == "facet":
        payload["grouping_display"] = "facet"
        if color_by_group and request.get("group_keep_color") is True:
            payload["group_keep_color"] = True
            if request.get("group_overall") is True:
                payload["group_overall"] = True
    import time as _time

    from depictio.api.v1.deltatables_utils import DeltaTableUnavailable

    _t0 = _time.perf_counter()
    try:
        result = await offload_or_run(
            build_figure_preview_task,
            (payload,),
            offload=offload,
            label=f"render_figure cid={component_id} dc={dc_id}",
        )
    except HTTPException:
        raise
    except DeltaTableUnavailable as e:
        raise _delta_table_unavailable(e) from e
    except Exception as e:
        logger.error(f"render_figure: build failed for {component_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Figure render failed: {e}")
    _emit_timing_headers(response, (result or {}).get("metadata", {}).get("timings"), _t0, _time)
    if group_status and isinstance(result, dict):
        # Alongside ``group_colored``, which says whether the figure ended up
        # coloured; this says whether each group could reach the frame at all.
        # The two answer different questions — a visu type may decline the
        # override even when every group resolved.
        meta = result.get("metadata")
        if not isinstance(meta, dict):
            meta = {}
            result["metadata"] = meta
        meta["group_status"] = group_status
    return result


# ============================================================================
# React viewer: table data (lazy rows for AG Grid)
# ============================================================================


@dashboards_endpoint_router.post("/render_table/{dashboard_id}/{component_id}")
def render_table_endpoint(
    dashboard_id: PyObjectId,
    component_id: str,
    request: dict,
    response: Response,
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """Return table rows + column definitions for the React viewer's AG Grid.

    Request body:
        {"filters": [...], "start": 0, "limit": 100,
         "sort_by": <col|null>, "sort_dir": "asc"|"desc",
         "as_of_version": <version id>, "data_versions": {<dc_id>: <int>}}

    The two time-travel keys are optional (see ``_data_pins``); when they pin
    this table's collection, the schema, the total and the page are all read at
    that commit.

    Response:
        {"columns": [{"field", "headerName", "type"}, ...],
         "rows":    [{...}, ...],
         "total":   <int>,
         "sort_by": <col|null>, "sort_dir": "asc"|"desc",
         "column_stats": {<col>: {"min", "max", "hist"?, "top"?}},   # only with columns_format
         "distribution": {"rows", "total", "sampled"},  # only when asked ("distribution": {"columns", "extra"})
         "summary": {<col>: <value|null>},          # only with summary_row
         "format": {"columns_format", "format_rules", "summary_row"}}  # non-empty keys only, {} if none

    ``column_stats`` and ``summary`` are taken over the filtered rows (not
    the page) at the table's data pin. ``format`` is the formatting spec of
    the component as this render resolved it, so with ``definition_version``
    it is the version's, and the grid draws bars and rules from it rather than
    from the live dashboard. ``format`` is always present (``{}`` when the
    tile has no formatting, which clears the live one); ``column_stats`` and
    ``summary`` are left out unless the spec asks for them.

    Sort runs server-side because the React grid uses AG Grid's *infinite*
    row model — only the visible page is loaded, so client-side header sort
    can't reorder unloaded rows. When ``sort_by`` is null the server picks
    any ``acquisition*`` column (newest first) so realtime ingests land at
    the top of the visible table; users can override via header click.
    """
    import time as _time

    from depictio.api.v1.deltatables_utils import (
        _version_salt_for,
        count_deltatable_lite,
        load_sorted_deltatable_lite,
        schema_deltatable_lite,
    )

    _t0 = _time.perf_counter()
    filters = request.get("filters") or []
    start = int(request.get("start") or 0)
    limit = int(request.get("limit") or 100)
    limit = max(1, min(limit, 500))
    sort_by = request.get("sort_by")
    sort_dir = (request.get("sort_dir") or "desc").lower()
    if sort_dir not in {"asc", "desc"}:
        sort_dir = "desc"

    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")

    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")

    pins = _data_pins(request, dashboard_data)
    # As in render_figure: a past version's column selection, not today's.
    component = _render_component(dashboard_data, component_id, "table", request)

    wf_id = component.get("wf_id")
    dc_id = component.get("dc_id")
    if not wf_id or not dc_id:
        raise HTTPException(status_code=400, detail="Component missing wf_id/dc_id.")
    _require_live_data_collection(project_id, dc_id)

    # One pin for every read below — schema, total, sorted page, natural page.
    # Each of them used to be a separate way to answer a pinned request with
    # current rows: the schema alone honoured it, so a historical grid showed
    # today's rows under yesterday's headers, sized by today's total.
    delta_version = pins.for_dc(str(dc_id))

    merged_filters = _resolve_link_filters_cached(
        filters=filters,
        target_dc_id=str(dc_id),
        project_id=project_id,
        access_token=access_token,
        component_type="table",
    )
    _emit_link_headers(response, merged_filters)
    filter_metadata = _build_filter_metadata(merged_filters)

    dc_config = component.get("dc_config") or {}
    init_data: dict[str, dict] = {}
    delta_loc = dc_config.get("delta_location")
    if not delta_loc:
        from depictio.api.v1.db import deltatables_collection

        dt = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
        if dt:
            delta_loc = dt.get("delta_table_location")
    if delta_loc:
        init_data[str(dc_id)] = {
            "delta_location": delta_loc,
            "dc_type": dc_config.get("type") or "table",
            "size_bytes": dc_config.get("size_bytes", 0),
        }

    wf_oid = ObjectId(str(wf_id)) if not isinstance(wf_id, ObjectId) else wf_id

    _t_load = _time.perf_counter()
    try:
        # Read the column schema (names + dtypes) straight from the Delta log so
        # we can resolve the default sort column and build column defs without
        # materialising any rows. A ``limit_rows=1`` peek would instead share the
        # cached loader's key and could poison it for the real page load.
        schema = schema_deltatable_lite(
            workflow_id=wf_oid,
            data_collection_id=str(dc_id),
            init_data=init_data,
            delta_version=delta_version,
        )
        available_cols = list(schema.keys())

        # Pick a default sort if the client didn't ask for one — first column
        # whose name reads like an acquisition timestamp. Mirrors the image
        # endpoint's logic so both components show "newest first" out of the box
        # (realtime dashboards rely on this).
        chosen_sort = sort_by
        if not chosen_sort:
            for cand in available_cols:
                if "acquisition" in cand.lower() and (
                    "time" in cand.lower() or "date" in cand.lower() or "stamp" in cand.lower()
                ):
                    chosen_sort = cand
                    break
        if chosen_sort and chosen_sort not in available_cols:
            # Unknown column from a stale client cache — silently drop the sort
            # rather than 500ing for a UI race.
            chosen_sort = None

        # Project to the columns the grid will actually render — the builder's
        # per-column ``hide`` flags (cols_json) plus the sort column — so a wide
        # table only reads/materialises the visible slice. Stays ``None`` (full
        # frame, shared cache key) when nothing is hidden, preserving today's
        # behaviour for tables that show every column.
        cols_json = component.get("cols_json") or {}
        visible_cols = [c for c in available_cols if not (cols_json.get(c) or {}).get("hide")]
        select_columns: list[str] | None = None
        if 0 < len(visible_cols) < len(available_cols):
            select_columns = list(visible_cols)
            if chosen_sort and chosen_sort not in select_columns:
                select_columns.append(chosen_sort)
            # A rule reads its column from the row, shown or not, and a hidden
            # column still colours the cell or row that carries the verdict.
            for needed in _table_format_columns(component):
                if needed in schema and needed not in select_columns:
                    select_columns.append(needed)

        # Total is a cheap pushdown count in both branches (no full-frame
        # materialisation) — the sorted branch used to read it off the fully
        # loaded frame, which forced a whole-table load even for the first page.
        # Cheap is not free though: AG Grid's infinite row model asks for one
        # block per scroll and this ran on every single one, re-counting a table
        # whose size can't change between blocks. Memoise it per
        # (dc, filters, data version, pin) so only the first block pays.
        total = _cached_row_count(
            wf_oid,
            str(dc_id),
            filter_metadata,
            init_data,
            count_deltatable_lite,
            delta_version=delta_version,
        )

        # Above a threshold, sorting stops being worth what it costs. A sort has
        # to see every row, so it scales with the table while an unsorted page
        # does not: measured on a 7-column frame, one 100-row page costs 87 ms
        # sorted at 1 M rows, 957 ms at 5 M and 6 254 ms at 20 M, against a flat
        # ~6 ms unsorted at every size (the limit pushdown reads one row group).
        # A string key is worse still. So past ``table_sort_max_rows`` the rows
        # come back in natural order.
        #
        # Decided here rather than inside ``load_sorted_deltatable_lite`` so the
        # response can *say* the sort was refused: a client that thinks it sorted
        # and didn't shows unsorted rows under a sorted header, which is worse
        # than not offering the affordance.
        #
        # ``total <= 0`` counts as large deliberately: ``count_deltatable_lite``
        # returns 0 on any error, and a failed count must not read as "tiny
        # table, sort away".
        sort_max = int(settings.performance.table_sort_max_rows)
        sort_disabled = bool(sort_max) and (total <= 0 or total > sort_max)
        if sort_disabled and chosen_sort:
            logger.info(
                f"render_table: {total} rows exceeds table_sort_max_rows={sort_max} — "
                f"serving {dc_id} in natural order instead of sorting on {chosen_sort!r}"
            )
            chosen_sort = None

        if chosen_sort:
            # Server-side sort has to see every row. ``load_sorted_deltatable_lite``
            # memoises the sorted frame for small tables (later blocks are free
            # slices) and falls back to a lazy sort+slice for frames over the memo
            # cap, so a big table's first page doesn't materialise + sort the whole
            # thing. Kept for the realtime "newest first" default and header clicks.
            sliced = load_sorted_deltatable_lite(
                workflow_id=wf_oid,
                data_collection_id=str(dc_id),
                sort_by=chosen_sort,
                descending=(sort_dir == "desc"),
                metadata=filter_metadata or None,
                init_data=init_data,
                select_columns=select_columns,
                page=(start, limit),
                delta_version=delta_version,
            )
        else:
            # No sort → push the page window itself down to the Delta scan.
            #
            # This used to load ``start + limit`` rows and slice afterwards,
            # which is quadratic in the page number: page 200 of a 17 M-row table
            # materialised 2 M rows to return 100, and the "Show all" control
            # pages to 20 000 rows in 500-row blocks — ~410 000 row-loads for
            # 20 000 rows. ``slice`` on the lazy scan pushes the offset into the
            # reader instead, so cost is flat with depth.
            sliced = _load_natural_page(
                wf_oid,
                str(dc_id),
                filter_metadata,
                init_data,
                select_columns,
                start,
                limit,
                delta_version=delta_version,
            )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"render_table: DC load failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to load data: {e}")
    _load_ms = int((_time.perf_counter() - _t_load) * 1000)

    _t_build = _time.perf_counter()
    rows = sliced.to_dicts()

    columns = []
    for name, dtype in schema.items():
        type_str = str(dtype).lower()
        ag_type = (
            "numericColumn"
            if any(t in type_str for t in ("int", "float", "double"))
            else "textColumn"
        )
        columns.append({"field": name, "headerName": name, "type": ag_type})

    # Column formatting (bars, colour scale, summary row): only when the tile
    # asks, so a plain table's response is the one it always was.
    column_stats, summary_values = _table_format_aggregates(
        wf_oid, str(dc_id), filter_metadata, init_data, schema, component, delta_version
    )

    _build_ms = int((_time.perf_counter() - _t_build) * 1000)
    _emit_timing_headers(
        response,
        {
            "load_ms": _load_ms,
            "build_ms": _build_ms,
            # A table page is a bounded slice by construction, so rows_loaded ==
            # rows_displayed here; both are reported so the harness can compare
            # component types on the same axes.
            "rows_loaded": sliced.height,
            "rows_displayed": sliced.height,
            "frame_bytes": sliced.estimated_size(),
            "aggregated": False,
        },
        _t0,
        _time,
    )
    payload: dict[str, Any] = {
        "columns": columns,
        "rows": rows,
        "total": total,
        "sort_by": chosen_sort,
        "sort_dir": sort_dir,
        # Tells the grid to drop the sort affordance entirely. Without it the
        # header keeps its chevron, the click re-fetches, and the same unsorted
        # rows come back under a "sorted" header with nothing to detect it.
        "sort_disabled": sort_disabled,
        # Natural order is stable while files are only appended, but a Delta
        # OPTIMIZE/vacuum rewrites the active file list and reorders the scan —
        # pages would then shift mid-scroll, silently duplicating and dropping
        # rows in the grid's block cache. Echoing the data version lets the
        # client purge its cache when the underlying order can have changed.
        # Pin-salted like the cache keys: a grid moved between live and pinned
        # data has changed tables, not just order, and must not keep its blocks.
        "data_version": _version_salt_for(str(dc_id), delta_version),
    }
    # Over the filtered rows (all of them, not this page), at the same pin.
    if column_stats is not None:
        payload["column_stats"] = column_stats
    if summary_values is not None:
        payload["summary"] = summary_values
    # The Distribution view asks for a sample of the filtered rows with the
    # request; never part of an ordinary page.
    if request.get("distribution"):
        sample = _table_distribution(
            wf_oid,
            str(dc_id),
            filter_metadata,
            init_data,
            schema,
            request.get("distribution"),
            delta_version,
        )
        if sample is not None:
            payload["distribution"] = sample
    # The formatting spec the numbers above were computed from: the component
    # as this render resolved it, so a ``definition_version`` render gets the
    # version's bars and rules, not today's from the dashboard document.
    # Always present, ``{}`` for a tile without formatting: the grid takes a
    # present ``format`` as the answer, so a version that has none clears what
    # the live dashboard has.
    payload["format"] = {key: component[key] for key in _TABLE_FORMAT_KEYS if component.get(key)}
    return payload


@dashboards_endpoint_router.post("/render_image_paths/{dashboard_id}/{component_id}")
def render_image_paths_endpoint(
    dashboard_id: PyObjectId,
    component_id: str,
    request: dict | None = Body(default=None),
    max: int | None = None,
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """Return non-null values of an image component's ``image_column``.

    Request body (optional):
        {"filters": [...], "max": 50, "sort_by": <col|null>, "sort_dir": "asc"|"desc"}

    The ``?max=`` query string is still honored as a backwards-compatible alias
    when callers don't supply a body. ``filters`` follows the same payload
    shape used by ``bulk_compute_cards``/``render_figure``/``render_table`` and
    can include selection-source filters (``source: "scatter_selection"``,
    ``"table_selection"``, ``"map_selection"``). Cross-DC link filters are
    applied via ``extend_filters_via_links`` so an image grid narrows when a
    linked DC is filtered (mirrors Dash ``_extract_filters_for_image``).

    Response now carries one row per image (``rows: [{path, ...all columns}]``)
    so the React viewer can drive sort dropdowns / metadata popovers without a
    second round-trip. ``paths`` is preserved as a derived shortcut for
    older callers.
    """
    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    body = request or {}
    filters = body.get("filters") or []
    body_max = body.get("max")
    chosen_max = body_max if body_max is not None else max
    limit = int(chosen_max) if chosen_max and int(chosen_max) > 0 else 50
    if limit > 500:
        limit = 500
    sort_by = body.get("sort_by")
    sort_dir = (body.get("sort_dir") or "desc").lower()
    if sort_dir not in {"asc", "desc"}:
        sort_dir = "desc"

    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")

    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")

    pins = _data_pins(body, dashboard_data)
    # A past version's image column too, not only its manifest commit.
    component = _render_component(dashboard_data, component_id, "image", body)

    wf_id = component.get("wf_id")
    dc_id = component.get("dc_id")
    image_column = component.get("image_column")
    if not (wf_id and dc_id and image_column):
        raise HTTPException(status_code=400, detail="Component missing wf_id/dc_id/image_column.")
    _require_live_data_collection(project_id, dc_id)

    merged_filters = _resolve_link_filters_cached(
        filters=filters,
        target_dc_id=str(dc_id),
        project_id=project_id,
        access_token=access_token,
        component_type="image",
    )
    filter_metadata = _build_filter_metadata(merged_filters)

    dc_config = component.get("dc_config") or {}
    init_data: dict[str, dict] = {}
    delta_loc = dc_config.get("delta_location")
    if not delta_loc:
        from depictio.api.v1.db import deltatables_collection

        dt = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
        if dt:
            delta_loc = dt.get("delta_table_location")
    if delta_loc:
        init_data[str(dc_id)] = {
            "delta_location": delta_loc,
            "dc_type": dc_config.get("type") or "table",
            "size_bytes": dc_config.get("size_bytes", 0),
        }

    try:
        df = load_deltatable_lite(
            workflow_id=ObjectId(str(wf_id)) if not isinstance(wf_id, ObjectId) else wf_id,
            data_collection_id=str(dc_id),
            metadata=filter_metadata or None,
            init_data=init_data,
            delta_version=pins.for_dc(str(dc_id)),
        )
    except Exception as e:
        logger.error(f"render_image_paths: DC load failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to load data: {e}")

    if image_column not in df.columns:
        raise HTTPException(
            status_code=400, detail=f"Column '{image_column}' missing from Delta table."
        )

    # Pick a default sort column when the caller didn't ask for one. Prefer the
    # first column whose name contains "acquisition" (covers the Adaptive
    # Feedback Microscopy `acquisition_timestamp` column and similar) so that
    # newest images land first without per-project config.
    available = set(df.columns)
    chosen_sort = sort_by
    descending = sort_dir == "desc"
    if not chosen_sort:
        for cand in df.columns:
            if "acquisition" in cand.lower() and ("time" in cand.lower() or "date" in cand.lower()):
                chosen_sort = cand
                break
        # No acquisition-like column: fall back to newest-first on a stable,
        # NUMERIC id column (``index_index`` / ``*_id`` / ``*_index`` / ``index``).
        # A numeric ingest counter is monotonic, so descending surfaces the most
        # recently added images first — matching the detail table's default and,
        # crucially, keeping realtime new-image highlights inside the capped
        # gallery window (a batch always appends the highest ids; oldest-first
        # order strands them past ``max_images`` where they can never glow).
        # The numeric gate matters: a string id (``sample_id``, ``depictio_run_id``)
        # would sort lexicographically, which is not ingestion order — so we leave
        # such projects in their prior natural order rather than mis-sort them.
        if not chosen_sort:
            numeric_cols = {c for c, dt in zip(df.columns, df.dtypes) if dt.is_numeric()}
            if "index_index" in numeric_cols:
                chosen_sort = "index_index"
            else:
                for cand in df.columns:
                    lc = cand.lower()
                    if cand in numeric_cols and (lc.endswith(("_id", "_index")) or lc == "index"):
                        chosen_sort = cand
                        break
            if chosen_sort:
                descending = True
    if chosen_sort and chosen_sort not in available:
        # Caller asked to sort by an unknown column — silently skip (don't 500
        # for a UI-driven sort dropdown that may race a schema change).
        chosen_sort = None

    df_filtered = df.filter(df[image_column].is_not_null())
    if chosen_sort:
        sort_cols = [chosen_sort]
        sort_desc = [descending]
        # Tie-break by the numeric row id so a coarse/tied sort column — e.g. a
        # per-acquisition timestamp every row in a batch shares — still yields a
        # deterministic newest-first order instead of arbitrary within-tie order
        # (which would strand the batch's highest-id images outside the window).
        if "index_index" in available and chosen_sort != "index_index":
            sort_cols.append("index_index")
            sort_desc.append(descending)
        df_filtered = df_filtered.sort(sort_cols, descending=sort_desc, nulls_last=True)
    df_top = df_filtered.head(limit)

    # Serialize to JSON-safe dicts. Polars' default `to_dicts()` returns
    # native Python types but doesn't coerce datetimes / Decimal — convert
    # those to strings so the React side gets stable scalar values.
    def _to_jsonable(v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, (str, bool, int, float)):
            return v
        return str(v)

    rows = [{k: _to_jsonable(val) for k, val in row.items()} for row in df_top.to_dicts()]
    paths = [str(r.get(image_column)) for r in rows]
    return {
        "rows": rows,
        "image_column": image_column,
        "sort_by": chosen_sort,
        "sort_dir": "desc" if descending else "asc",
        "sortable_columns": list(df.columns),
        # Backwards-compatible: callers that haven't been updated still see
        # the bare path list. Drop after every front-end caller migrates.
        "paths": paths,
        "filter_applied": bool(filter_metadata),
        "filter_count": len(filter_metadata),
    }


# ============================================================================
# React viewer: map rendering (Plotly px.scatter_map / density_map / choropleth_map)
# ============================================================================


@dashboards_endpoint_router.post("/render_map/{dashboard_id}/{component_id}")
def render_map_endpoint(
    dashboard_id: PyObjectId,
    component_id: str,
    request: dict,
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """Render a Plotly map component as JSON for the React viewer.

    Mirrors `render_figure_endpoint` but delegates to
    `depictio.dash.modules.map_component.utils.render_map`. The full map
    `stored_metadata` already carries every trigger_data field (map_type,
    lat_column, lon_column, color_column, geojson_*, etc.) — the Dash callback
    just rebuilds it from kwargs at create time — so we pass `component`
    directly as `trigger_data`. `render_map` reads what it needs via `.get()`.
    """
    from depictio.api.v1.deltatables_utils import load_deltatable_lite
    from depictio.api.v1.services.map.render import render_map

    theme = request.get("theme") or "light"

    ctx = _component_context(
        dashboard_id,
        component_id,
        component_type="map",
        filters=request.get("filters") or [],
        current_user=current_user,
        access_token=access_token,
        request=request,
    )
    pins = _data_pins(request, ctx.dashboard)
    component = ctx.component
    # The family's category colours, so the map draws a category in the colour
    # every other tile gives it (as render_figure_endpoint does).
    category_colors = effective_category_colors(ctx.dashboard_data)

    try:
        df = load_deltatable_lite(
            workflow_id=ctx.wf_oid,
            data_collection_id=ctx.dc_id,
            metadata=ctx.filter_metadata or None,
            init_data=ctx.init_data,
            delta_version=pins.for_dc(ctx.dc_id),
        )
    except Exception as e:
        logger.error(f"render_map: DC load failed for {ctx.dc_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to load data: {e}")

    import plotly.io as pio

    if "mantine_light" not in pio.templates or "mantine_dark" not in pio.templates:
        from depictio.api.v1.services.figure.mantine_templates import ensure_mantine_templates

        ensure_mantine_templates()

    try:
        fig, data_info = render_map(
            df=df,
            trigger_data=component,
            theme=theme,
            existing_metadata=None,
            access_token=access_token,
            category_colors=category_colors,
        )

        if hasattr(fig, "to_json"):
            fig_dict = json.loads(fig.to_json())
        elif hasattr(fig, "to_plotly_json"):
            fig_dict = fig.to_plotly_json()
        else:
            fig_dict = fig

        if isinstance(fig_dict, dict) and "layout" in fig_dict:
            fig_dict["layout"].setdefault("uirevision", "persistent")

        return {
            "figure": fig_dict,
            "metadata": {
                "map_type": component.get("map_type", "scatter_map"),
                "filter_applied": bool(ctx.filter_metadata),
                "displayed_count": data_info.get("displayed_count"),
                "total_count": data_info.get("total_count"),
                # Bounding box of what was plotted. The zoom baked into the
                # figure was fitted to a guessed viewport, so a host whose real
                # box is a different shape (the docked side panel, which is
                # both narrower and much shorter) re-runs the fit itself. None
                # when the viewport was authored rather than derived, which is
                # the viewer's signal to leave it alone.
                "fit": data_info.get("fit"),
                # choropleth_country only: the distinct location values that
                # matched no country (capped list, exact total), so the tile
                # can say what the map left out instead of drawing less.
                "unmatched_locations": data_info.get("unmatched_locations"),
                "unmatched_total": data_info.get("unmatched_total"),
                # ... and those that matched a country too small to have a
                # shape on the world outline (Singapore, Malta...).
                "undrawn_locations": data_info.get("undrawn_locations"),
                "undrawn_total": data_info.get("undrawn_total"),
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"render_map: build failed for {component_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Map render failed: {e}")


# A peek at what is on the map, not a browsing surface — that is what a table
# component is for. Every column of the DC × 10k rows is already a several-MB
# response.
MAP_DATA_MAX_ROWS = 10_000


def _map_column_order(component: dict, columns: list[str]) -> list[str]:
    """Reorder ``columns`` so the ones the map is actually about come first.

    Pure ordering — nothing is dropped. Opening the table on ``lat``/``lon``/the
    hover fields beats opening it on whatever the DC happens to store first.
    """
    preferred: list[str] = []
    for key in (
        "selection_column",
        "lat_column",
        "lon_column",
        "locations_column",
        "color_column",
        "size_column",
        "z_column",
        "text_column",
    ):
        value = component.get(key)
        if isinstance(value, str) and value:
            preferred.append(value)
    hover = component.get("hover_columns")
    if isinstance(hover, list):
        preferred.extend(c for c in hover if isinstance(c, str))

    available = set(columns)
    lead = [c for c in dict.fromkeys(preferred) if c in available]
    leading = set(lead)
    return lead + [c for c in columns if c not in leading]


def _stringify_non_scalar_columns(df):
    """Render columns JSON can't carry as text, leaving true scalars alone.

    Numbers and booleans stay native — the grid's numeric filters need them —
    but everything else (dates, categoricals, durations, lists, structs) goes
    over the wire as text. ``cast(String)`` covers most of it and is by far the
    cheapest path; Polars refuses it outright for List, Array and Duration, so
    those fall back to per-element ``str()``. Neither branch may raise: one
    exotic column must not cost the user the whole table.
    """
    import polars as pl

    exprs = []
    for name, dtype in df.schema.items():
        if dtype.is_numeric() or dtype in (pl.Boolean, pl.String):
            continue
        try:
            df.head(1).select(pl.col(name).cast(pl.String))
            exprs.append(pl.col(name).cast(pl.String))
        except Exception:
            exprs.append(pl.col(name).map_elements(_scalar_str, return_dtype=pl.String))
    return df.with_columns(exprs) if exprs else df


def _scalar_str(value: Any) -> str | None:
    """One cell as text, for the dtypes Polars will not cast.

    A List or Array cell arrives as a ``pl.Series``, and ``str()`` on one of
    those is its multi-line debug repr (shape header, dtype, one line per
    element) — which is what the grid would then show in the cell. Its
    ``to_list()`` is the readable form.
    """
    if value is None:
        return None
    to_list = getattr(value, "to_list", None)
    return str(to_list()) if callable(to_list) else str(value)


@dashboards_endpoint_router.post("/map_data/{dashboard_id}/{component_id}")
def map_data_endpoint(
    dashboard_id: PyObjectId,
    component_id: str,
    request: dict,
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """Return the rows behind a map component, for the viewer's "show data" table.

    Nothing is rendered here, hence the name: this is the map's equivalent of
    ``POST /advanced_viz/data``, and it deliberately answers in the same
    column-oriented shape so the viewer can reuse that popover's grid verbatim.

    Every column of the data collection is returned, reordered so the map's own
    columns lead (see ``_map_column_order``). Callers are expected to send the
    dashboard's filters *minus* the map's own ``map_selection``, so the table
    matches the points currently drawn rather than only the lassoed ones.

    Takes the same optional ``as_of_version`` / ``data_versions`` keys as
    ``render_map`` (see ``_data_pins``), and reads the rows *and* the total at
    the pinned commit. A map drawn as of an old version whose "show data" table
    then listed today's rows would contradict the points it sits beside.

    Response:
        {
          "columns": [str],           # ordering, map columns first
          "rows": {col: [values]},    # column-oriented
          "row_count": int,           # rows actually returned
          "total_rows": int,          # rows matching the filters, before the cap
          "truncated": bool,          # row_count < total_rows because of the cap
          "filter_applied": bool,
        }
    """
    from depictio.api.v1.deltatables_utils import count_deltatable_lite, load_deltatable_lite

    ctx = _component_context(
        dashboard_id,
        component_id,
        component_type="map",
        filters=request.get("filters") or [],
        current_user=current_user,
        access_token=access_token,
        request=request,
    )
    # Resolved outside the ``try`` below: a stale or foreign version is the
    # caller's 400, not a 422 "could not read this data collection".
    delta_version = _data_pins(request, ctx.dashboard).for_dc(ctx.dc_id)

    try:
        df = load_deltatable_lite(
            workflow_id=ctx.wf_oid,
            data_collection_id=ctx.dc_id,
            metadata=ctx.filter_metadata or None,
            # +1 so a frame that exactly fills the cap is still recognisable as
            # truncated rather than silently reported as complete.
            limit_rows=MAP_DATA_MAX_ROWS + 1,
            init_data=ctx.init_data,
            delta_version=delta_version,
        )

        truncated = df.height > MAP_DATA_MAX_ROWS
        if truncated:
            df = df.head(MAP_DATA_MAX_ROWS)
            # `count_deltatable_lite` answers 0 rather than raising when the
            # pushdown fails, and "first 10,000 of 0" is a worse answer than
            # "first 10,000 of 10,000".
            total_rows = max(
                _cached_row_count(
                    ctx.wf_oid,
                    ctx.dc_id,
                    ctx.filter_metadata,
                    ctx.init_data,
                    count_deltatable_lite,
                    delta_version=delta_version,
                ),
                df.height,
            )
        else:
            total_rows = int(df.height)

        df = _stringify_non_scalar_columns(df)
    except Exception as e:
        # A data problem is not a server fault — the popover can say what broke.
        logger.warning(f"map_data: could not build rows for {ctx.dc_id}: {e}", exc_info=True)
        raise HTTPException(status_code=422, detail=f"Could not read this data collection: {e}")

    columns = _map_column_order(ctx.component, list(df.columns))
    return {
        "columns": columns,
        "rows": {c: df.get_column(c).to_list() for c in columns},
        "row_count": int(df.height),
        "total_rows": total_rows,
        "truncated": truncated,
        "filter_applied": bool(ctx.filter_metadata),
    }


def _resolve_tab_family(
    dashboard_id: PyObjectId,
    current_user: User,
    projection: dict[str, int],
) -> tuple[PyObjectId, list[dict[str, Any]]]:
    """Resolve a dashboard's whole tab family, permission-checked.

    The family is the parent plus all its children; a main tab is its own
    parent. Returns the family id and the tabs sorted by ``tab_order``.
    Raises 404 for an unknown dashboard and 403 when the caller lacks viewer
    permission on the owning project.
    """
    dashboard_data = dashboards_collection.find_one(
        {"dashboard_id": dashboard_id},
        {"project_id": 1, "parent_dashboard_id": 1},
    )
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")

    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")

    parent_id = dashboard_data.get("parent_dashboard_id") or dashboard_id
    family = dashboards_collection.find(
        {"$or": [{"dashboard_id": parent_id}, {"parent_dashboard_id": parent_id}]},
        projection,
    )
    tabs = sorted(family, key=lambda t: (t.get("tab_order") is None, t.get("tab_order") or 0))
    return parent_id, tabs


def _is_floating_component(meta: dict[str, Any]) -> bool:
    """Whether a stored component is lifted out of the grid into the floating panel.

    A map or a genome browser floats whenever it says so. An advanced viz does only when it is one
    of the kinds a panel can hold (`FLOATING_ADVANCED_VIZ_KINDS`): stored
    metadata never went through the lite model's own check, and the viewer takes
    whatever floats off the grid, so a tile of any other kind has to stay on it.
    """
    if meta.get("placement") != "floating":
        return False
    component_type = meta.get("component_type")
    if component_type in ("map", "jbrowse"):
        return True
    return component_type == "advanced_viz" and meta.get("viz_kind") in FLOATING_ADVANCED_VIZ_KINDS


def _floating_components_of(tabs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The family's floating components (maps, genome browsers and 3D structures), each paired with its owning tab."""
    components: list[dict[str, Any]] = []
    for tab in tabs:
        for meta in tab.get("stored_metadata") or []:
            if _is_floating_component(meta):
                components.append(
                    {
                        "dashboard_id": str(tab.get("dashboard_id")),
                        "tab_title": tab.get("title"),
                        "metadata": convert_objectid_to_str(meta),
                    }
                )
    return components


@dashboards_endpoint_router.get("/floating_components/{dashboard_id}")
def get_floating_components(
    dashboard_id: PyObjectId,
    current_user: User = Depends(get_user_or_anonymous),
):
    """Return the floating components of a dashboard's whole tab family.

    A floating map is authored on one tab but rendered on every tab, so the
    viewer needs the components of its *siblings*, not just its own. The
    `/dashboards/list` projection deliberately omits `stored_metadata` for
    non-admins, hence this narrow endpoint: one request per page load,
    returning only the components that actually float.

    Each entry carries its owning `dashboard_id`, which the viewer passes
    straight to `render_map` — that endpoint takes the dashboard id as a path
    parameter and gates on the same project-level permission, so rendering tab
    A's map while viewing tab B needs no special casing.
    """
    parent_id, tabs = _resolve_tab_family(
        dashboard_id,
        current_user,
        {"dashboard_id": 1, "title": 1, "tab_order": 1, "stored_metadata": 1},
    )

    # The viewer keys its per-dashboard panel state (and its cross-tab filter
    # persistence) on the family id, so hand it back rather than making the
    # client re-derive it from the dashboard list.
    return {"parent_dashboard_id": str(parent_id), "components": _floating_components_of(tabs)}


#: The tab fields the cross-tab payload is built from, live or from a version.
_CROSS_TAB_FIELDS: tuple[str, ...] = (
    "dashboard_id",
    "title",
    "tab_order",
    "stored_metadata",
    "grid_sections",
    "filter_sections",
    "right_panel_layout_data",
)


def _version_family_tabs(version_id: str, parent_id: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """The family's tabs as ``version_id`` holds them, for the cross-tab payload.

    404 for an unknown version or one of another family, as the ``?version=``
    preview answers (``_overlay_version``). Tabs deleted since are left out and
    their ids returned: their components render under the owner tab's id, and
    a tab that no longer exists has nothing to render them against.
    """
    record = version_store.get_version_tabs(version_id, _CROSS_TAB_FIELDS)
    if not record:
        raise HTTPException(status_code=404, detail="Version not found.")
    if record.get("family_id") != str(parent_id):
        raise HTTPException(
            status_code=404, detail="That version does not belong to this dashboard."
        )
    snapshot = record.get("tabs") or []
    ids = [
        ObjectId(str(t["dashboard_id"]))
        for t in snapshot
        if ObjectId.is_valid(str(t.get("dashboard_id")))
    ]
    alive = {
        str(doc.get("dashboard_id"))
        for doc in dashboards_collection.find({"dashboard_id": {"$in": ids}}, {"dashboard_id": 1})
    }
    tabs = [t for t in snapshot if str(t.get("dashboard_id")) in alive]
    omitted = [
        str(t.get("dashboard_id")) for t in snapshot if str(t.get("dashboard_id")) not in alive
    ]
    tabs.sort(key=lambda t: (t.get("tab_order") is None, t.get("tab_order") or 0))
    return tabs, omitted


@dashboards_endpoint_router.get("/cross_tab_components/{dashboard_id}")
def get_cross_tab_components(
    dashboard_id: PyObjectId,
    version_id: str | None = None,
    current_user: User = Depends(get_user_or_anonymous),
):
    """Return everything a tab renders on behalf of its siblings, in one request.

    Supersedes ``/floating_components`` for the React viewer (that endpoint
    stays for compatibility): alongside the family's floating maps, this
    returns every section marked ``persistent: true`` in a tab's
    ``grid_sections`` / ``filter_sections``, with its member components and —
    for grid sections — the owner tab's layout entries for those members. Each
    member carries its owning ``dashboard_id``, so render calls target the
    owner tab exactly like floating maps do.

    Sections are keyed ``(owner_dashboard_id, kind, name)``: two tabs each
    declaring a persistent section with the same name stay two sections.

    With ``version_id``, the sections and floating maps as that version held
    them, for a ``?version=`` preview: otherwise the preview of a child tab
    showed today's cross-tab content under the version's banner. The renders
    then name the same version as ``definition_version`` with the owner's id,
    which finds each component on its owner tab in that version.
    ``omitted_tab_ids`` lists the owner tabs deleted since, whose content
    cannot be drawn.
    """
    # A preview reads the tabs from the version, so the live ones are only
    # needed for the permission check and the family id.
    parent_id, tabs = _resolve_tab_family(
        dashboard_id,
        current_user,
        {"dashboard_id": 1} if version_id else {name: 1 for name in _CROSS_TAB_FIELDS},
    )
    omitted: list[str] = []
    if version_id:
        tabs, omitted = _version_family_tabs(version_id, parent_id)

    persistent_sections: list[dict[str, Any]] = []
    for tab in tabs:
        metas = tab.get("stored_metadata") or []
        # Grid sections with a filter bar -- drawn as one (`display: strip`) or
        # carrying their own (`filter_bar: true`) -- hold the interactive
        # components that name them, which therefore leave the filter panel's
        # namespace on this tab.
        bar_names = {
            spec.get("name")
            for spec in tab.get("grid_sections") or []
            if spec.get("display") == "strip" or spec.get("filter_bar")
        }
        for kind, spec_field in (("grid", "grid_sections"), ("filter", "filter_sections")):
            for spec in tab.get(spec_field) or []:
                if not spec.get("persistent"):
                    continue
                members = []
                for meta in metas:
                    if meta.get("section") != spec.get("name"):
                        continue
                    # Same membership rule as the viewer's `isFilterMember`:
                    # interactive components live in filter sections, everything
                    # else in grid sections -- except interactive components of
                    # a filter bar, which are grid members. Floating components
                    # (maps, 3D structures) are excluded: they already fan out
                    # through `floating`.
                    is_filter = (
                        meta.get("component_type") == "interactive"
                        and meta.get("section") not in bar_names
                    )
                    if is_filter != (kind == "filter"):
                        continue
                    if _is_floating_component(meta):
                        continue
                    members.append(
                        {
                            "dashboard_id": str(tab.get("dashboard_id")),
                            "tab_title": tab.get("title"),
                            "metadata": convert_objectid_to_str(meta),
                        }
                    )
                member_indices = {m["metadata"].get("index") for m in members}
                # Raw owner-tab layout entries, so the client reuses the exact
                # parsing it already applies to its own `right_panel_layout_data`
                # (`box-` prefixes and all). Only meaningful for grid sections.
                layouts = (
                    [
                        convert_objectid_to_str(item)
                        for item in tab.get("right_panel_layout_data") or []
                        if isinstance(item, dict)
                        and str(item.get("i", "")).removeprefix("box-") in member_indices
                    ]
                    if kind == "grid"
                    else []
                )
                persistent_sections.append(
                    {
                        "kind": kind,
                        "owner_dashboard_id": str(tab.get("dashboard_id")),
                        "owner_tab_title": tab.get("title"),
                        "spec": convert_objectid_to_str(spec),
                        "components": members,
                        "layouts": layouts,
                    }
                )

    payload: dict[str, Any] = {
        "parent_dashboard_id": str(parent_id),
        "floating": _floating_components_of(tabs),
        "persistent_sections": persistent_sections,
    }
    if version_id:
        payload["version_id"] = version_id
        payload["omitted_tab_ids"] = omitted
    return payload


# ============================================================================
# React viewer: JBrowse genome browser
# ============================================================================


# The collections a project creation has just queued for ingestion: an import
# running before the workers finds them empty, and must not read that as "this
# run has no such data".
_dc_tags_being_ingested: ContextVar[frozenset[str]] = ContextVar(
    "_dc_tags_being_ingested", default=frozenset()
)


@contextmanager
def dcs_being_ingested(tags: Collection[str]) -> Iterator[None]:
    """Import dashboards as if the collections tagged ``tags`` were already populated."""
    token = _dc_tags_being_ingested.set(frozenset(tags))
    try:
        yield
    finally:
        _dc_tags_being_ingested.reset(token)


# The DC types whose rows land in a delta table, so that a missing delta table means
# "the run lacked the inputs". A `genomic_tracks` DC is a manifest table (one row per
# track file); MultiQC and phylogeny DCs register none and are never judged on it.
_DELTA_BACKED_DC_TYPES = frozenset({"table", "genomic_tracks"})


def _is_unpopulated_optional_dc(dc: dict) -> bool:
    """An optional, delta-backed table that holds no data: the run lacked its inputs.

    The rule `_component_has_data` hides a card on. The project keeps such a DC
    (skipped at ingestion, not removed), so a reader that looks a DC up by tag
    must pass over it, or a `locus_from` naming it reads a table that is not there.
    """
    dc_type = str((dc.get("config") or {}).get("type") or "").lower()
    if not dc.get("optional") or dc_type not in _DELTA_BACKED_DC_TYPES:
        return False
    if dc.get("data_collection_tag") in _dc_tags_being_ingested.get():
        return False
    from depictio.api.v1.db import deltatables_collection

    return deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc["_id"]))}) is None


def _find_project_dc(
    project_id: Any, dc_tag: str, workflow_tag: str | None = None
) -> tuple[str, str] | None:
    """(wf_id, dc_id) of the DC tagged ``dc_tag`` in the project, if any.

    ``workflow_tag`` prefers the DC of the workflow with that tag (or name), for a
    project whose workflows share a collection tag; without a match the first
    workflow holding the tag answers. An optional DC no ingestion populated is
    not in the project for this purpose (see `_is_unpopulated_optional_dc`).
    """
    project = projects_collection.find_one(
        {"_id": ObjectId(str(project_id))},
        {
            "workflows._id": 1,
            "workflows.name": 1,
            "workflows.workflow_tag": 1,
            "workflows.data_collections": 1,
        },
    )
    first: tuple[str, str] | None = None
    for wf in (project or {}).get("workflows", []) or []:
        for dc in wf.get("data_collections", []) or []:
            if dc.get("data_collection_tag") != dc_tag or _is_unpopulated_optional_dc(dc):
                continue
            found = (str(wf.get("_id")), str(dc.get("_id")))
            if not workflow_tag or workflow_tag in (wf.get("workflow_tag"), wf.get("name")):
                return found
            first = first or found
    return first


def _jbrowse_find_dc(project_id: Any, spec: dict) -> tuple[str, str] | None:
    """(wf_id, dc_id) of the collection a ``locus_from`` source reads, if it is in the project."""
    tag = spec.get("data_collection_tag", "")
    if spec.get("workflow_tag"):
        return _find_project_dc(project_id, tag, workflow_tag=spec["workflow_tag"])
    return _find_project_dc(project_id, tag)


def _jbrowse_resolve_source(
    spec: dict,
    filters: list[dict],
    project_id: Any,
    access_token: str | None,
) -> tuple[dict, str, str, list[dict]] | None:
    """``(source, wf_id, dc_id, filter metadata)`` of one ``locus_from`` source, if readable.

    The filters are extended over DC links onto the source's collection, like the
    track manifest's; ``None`` when the collection is not in the project.
    """
    found = _jbrowse_find_dc(project_id, spec)
    if not found:
        return None
    wf_id, dc_id = found
    merged = _resolve_link_filters_cached(
        filters=filters,
        target_dc_id=dc_id,
        project_id=project_id,
        access_token=access_token,
        component_type="jbrowse",
    )
    return spec, wf_id, dc_id, _build_filter_metadata(merged)


def _jbrowse_calls_source(
    component: dict,
    filters: list[dict],
    project_id: Any,
    access_token: str | None,
) -> tuple[dict, str, str, list[dict]] | None:
    """``(locus_from, wf_id, dc_id, filter metadata)`` of the primary source's calls, if any.

    ``None`` when the component declares no ``locus_from`` or the primary
    source's collection is not in the project. It frames the view and carries the
    mate, so it is the primary source (the first of a list) alone.
    """
    from depictio.api.v1.services.jbrowse.render import primary_locus_source

    spec = primary_locus_source(component)
    if not spec:
        return None
    return _jbrowse_resolve_source(spec, filters, project_id, access_token)


def _jbrowse_calls_sources(
    component: dict,
    filters: list[dict],
    project_id: Any,
    access_token: str | None,
) -> list[tuple[dict, str, str, list[dict]]]:
    """Every readable ``locus_from`` source (see ``_jbrowse_resolve_source``), in declared order."""
    from depictio.api.v1.services.jbrowse.render import locus_sources

    resolved = (
        _jbrowse_resolve_source(spec, filters, project_id, access_token)
        for spec in locus_sources(component)
    )
    return [r for r in resolved if r is not None]


def _jbrowse_locus_source(component: dict, project_id: Any) -> dict[str, str | None] | None:
    """The primary ``locus_from`` collection and columns a region selection filters on, if any.

    ``None`` without ``locus_from`` or when its collection is not in the project.
    """
    from depictio.api.v1.services.jbrowse.render import primary_locus_source

    spec = primary_locus_source(component)
    if not spec:
        return None
    found = _jbrowse_find_dc(project_id, spec)
    if not found:
        return None
    return {
        "dc_id": found[1],
        "chrom_column": spec.get("chrom_column"),
        "start_column": spec.get("start_column"),
        "end_column": spec.get("end_column"),
    }


def _jbrowse_filter_rows(
    component: dict,
    filters: list[dict],
    project_id: Any,
    access_token: str | None,
    pins: DataVersionPins,
) -> tuple[dict, list[dict]] | None:
    """``(locus_from, rows)`` when the filters narrow ``locus_from`` to a few rows.

    Between 1 and ``max_rows`` rows (see ``locus_from_rows`` for how they are
    framed); above, the view does not jump. The ``locus_from`` collection is
    read at its pinned commit, like the tracks.
    """
    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    if not filters:
        return None
    source = _jbrowse_calls_source(component, filters, project_id, access_token)
    if source is None:
        return None
    spec, wf_id, dc_id, metadata = source
    if not metadata:
        return None
    try:
        df = load_deltatable_lite(
            workflow_id=ObjectId(wf_id),
            data_collection_id=dc_id,
            metadata=metadata,
            delta_version=pins.for_dc(dc_id),
        )
    except Exception as e:  # noqa: BLE001 - a missing locus must not fail the view
        logger.warning(f"render_jbrowse: locus lookup failed: {e}")
        return None
    if df.height == 0 or df.height > int(spec.get("max_rows", 20)):
        return None
    return spec, df.to_dicts()


def _jbrowse_call_columns(spec: dict) -> list[str]:
    """The ``locus_from`` columns a call reads, each once."""
    mate = spec.get("mate") or {}
    columns = [
        spec.get("chrom_column"),
        spec.get("start_column"),
        spec.get("end_column"),
        spec.get("sort_by"),
        spec.get("label_column"),
        spec.get("locate_column"),
        spec.get("rank_color_by"),
        spec.get("sample_column"),
        spec.get("run_column"),
        *(spec.get("columns") or []),
        *(spec.get("search_columns") or []),
        mate.get("chrom_column"),
        mate.get("start_column"),
        mate.get("end_column"),
    ]
    return list(dict.fromkeys(c for c in columns if c))


def _jbrowse_calls_page_frame(
    source: tuple[dict, str, str, list[dict]],
    pins: DataVersionPins,
    start: int,
    limit: int,
):
    """``limit`` rows of the calls from ``start``, ordered by ``sort_by`` (else natural order).

    A sorted read is the table's (memoised sorted frame, lazy page past the
    memo cap), an unsorted one pushes the window into the Delta scan.
    """
    from depictio.api.v1.deltatables_utils import load_sorted_deltatable_lite

    spec, wf_id, dc_id, metadata = source
    wf_oid = ObjectId(wf_id)
    columns = _jbrowse_call_columns(spec)
    delta_version = pins.for_dc(dc_id)
    if spec.get("sort_by"):
        return load_sorted_deltatable_lite(
            workflow_id=wf_oid,
            data_collection_id=dc_id,
            sort_by=spec["sort_by"],
            descending=bool(spec.get("descending", True)),
            metadata=metadata or None,
            select_columns=columns,
            page=(start, limit),
            delta_version=delta_version,
        )
    return _load_natural_page(
        wf_oid, dc_id, metadata, None, columns, start, limit, delta_version=delta_version
    )


def _jbrowse_calls_page(
    source: tuple[dict, str, str, list[dict]],
    pins: DataVersionPins,
    start: int,
    limit: int,
) -> list[dict]:
    """``_jbrowse_calls_page_frame`` as raw rows (the collection's own columns)."""
    return _jbrowse_calls_page_frame(source, pins, start, limit).to_dicts()


class _FrameLRU:
    """A few frames kept by key, built once even when several requests ask together.

    The region picker pages, sorts and searches the same (filtered) regions again
    and again; the per-key lock makes concurrent first requests (the picker and
    the density strip) share one read of the collections.
    """

    def __init__(self, size: int) -> None:
        self._size = size
        self._data: dict[tuple, Any] = {}
        self._locks: dict[tuple, threading.Lock] = {}
        self._guard = threading.Lock()

    def clear(self) -> None:
        with self._guard:
            self._data.clear()
            self._locks.clear()

    def get_or_build(self, key: tuple, build: Callable[[], Any]) -> Any:
        with self._guard:
            if key in self._data:
                self._data[key] = self._data.pop(key)
                return self._data[key]
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            with self._guard:
                if key in self._data:
                    return self._data[key]
            value = build()
            with self._guard:
                self._data[key] = value
                while len(self._data) > self._size:
                    self._data.pop(next(iter(self._data)))
                self._locks.pop(key, None)
            return value


# Region frames of the genome browser's picker and density: one per source, their
# union, and the union merged. Keys carry the filters, the pinned commit and the
# collection's aggregation version, so an ingest or a pin never reads a stale frame.
_JBROWSE_SOURCE_FRAMES = _FrameLRU(8)
_JBROWSE_UNION_FRAMES = _FrameLRU(4)
_JBROWSE_MERGED_FRAMES = _FrameLRU(4)


def _jbrowse_source_key(
    source: tuple[dict, str, str, list[dict]], pins: DataVersionPins, is_primary: bool
) -> tuple:
    from depictio.api.v1 import deltatables_utils

    spec, _wf_id, dc_id, metadata = source
    version = pins.for_dc(dc_id)
    try:
        salt = deltatables_utils._version_salt_for(dc_id, version)
    except Exception:  # noqa: BLE001 - a salt that cannot be read must not fail the listing
        salt = None
    return (
        dc_id,
        json.dumps(metadata, sort_keys=True, default=str),
        version,
        salt,
        json.dumps(spec, sort_keys=True, default=str),
        is_primary,
    )


def _jbrowse_union_frame(
    sources: list[tuple[dict, str, str, list[dict]]],
    pins: DataVersionPins,
    primary_name: str,
) -> tuple[Any, tuple]:
    """``(frame, key)``: the regions of ``sources`` in the common shape, one under the other.

    Each source is read once (filters and pinned commit applied, only the
    columns the calls need) and memoised, see ``_JBROWSE_SOURCE_FRAMES``.
    """
    from depictio.api.v1.deltatables_utils import load_deltatable_lite
    from depictio.api.v1.services.jbrowse import regions

    keys = tuple(
        _jbrowse_source_key(src, pins, src[0].get("name") == primary_name) for src in sources
    )

    def one(src: tuple[dict, str, str, list[dict]], key: tuple):
        spec, wf_id, dc_id, metadata = src

        def build():
            df = load_deltatable_lite(
                workflow_id=ObjectId(wf_id),
                data_collection_id=dc_id,
                metadata=metadata or None,
                select_columns=_jbrowse_call_columns(spec),
                delta_version=pins.for_dc(dc_id),
            )
            return regions.source_frame(df, spec, is_primary=key[-1])

        return _JBROWSE_SOURCE_FRAMES.get_or_build(key, build)

    frame = _JBROWSE_UNION_FRAMES.get_or_build(
        keys, lambda: regions.union_frames([one(src, k) for src, k in zip(sources, keys)])
    )
    return frame, keys


def _json_cell(value: Any) -> Any:
    """A frame cell as JSON: non-finite floats become null, dates text."""
    if isinstance(value, float) and value - value != 0:  # nan and inf
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _jbrowse_call_rows(rows: list[dict], declared: list[dict]) -> list[dict]:
    """The response rows for rows of the common shape (see ``regions.source_frame``).

    ``declared`` are the component's sources (the first one is the primary): a
    row's locus is padded as its own source says, and only a row of the primary
    source has a mate locus.
    """
    from depictio.api.v1.services.jbrowse import regions
    from depictio.api.v1.services.jbrowse.render import locus_from_rows

    by_name = {s["name"]: s for s in declared}
    primary = declared[0]
    out = []
    for row in rows:
        spec = by_name.get(row.get("source")) or primary
        cells = {"chrom_column": "chrom", "start_column": "start", "end_column": "end"}
        locus = locus_from_rows([row], {**cells, "padding": spec.get("padding", 5000)})
        mate_locus = None
        if spec is primary and row.get("_mchrom") is not None:
            mate_locus = locus_from_rows(
                [
                    {
                        "chrom": row.get("_mchrom"),
                        "start": row.get("_mstart"),
                        "end": row.get("_mend"),
                    }
                ],
                {**cells, "padding": primary.get("padding", 5000)},
            )
        start = row.get("start")
        item: dict[str, Any] = {
            "locus": locus,
            "mate_locus": mate_locus,
            "label": row.get("label"),
            "chrom": row.get("chrom"),
            "start": None if start is None else max(int(start), 1),
            "end": row.get("end"),
            "score": _json_cell(row.get("score")),
            "extra": {c: _json_cell(row.get(f"x:{c}")) for c in regions.extra_columns(spec)},
            "source": row.get("source"),
            "sample": row.get("sample"),
            "run": row.get("run"),
        }
        if "n_rows" in row:
            item.update(
                n_rows=row["n_rows"],
                n_samples=row["n_samples"],
                samples=row["samples"],
                sources=row["sources"],
            )
        out.append(item)
    return out


def _jbrowse_first_call(
    component: dict,
    filters: list[dict],
    project_id: Any,
    access_token: str | None,
    pins: DataVersionPins,
) -> dict[str, str | None] | None:
    """``{"locus", "mate_locus", "picked"}`` of the first call (best ``sort_by`` row), if any.

    With ``span_top`` it frames the first N calls together when they sit close
    (``opening_rows``). Among the rows left by the dashboard filters when there are some, so a
    filtered view still opens on a call. Any failure (a column the collection
    lacks, an unreadable table) is not the view's: it opens at the next level.
    """
    from depictio.api.v1.services.jbrowse.render import (
        OPENING_PICKED,
        centred_locus_from_rows,
        mate_locus_from_rows,
        opening_rows,
        picked_from_rows,
    )

    try:
        source = _jbrowse_calls_source(component, filters, project_id, access_token)
        if source is None:
            return None
        rows = opening_rows(
            _jbrowse_calls_page(source, pins, 0, int(source[0].get("span_top") or 1)), source[0]
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"render_jbrowse: first call lookup failed: {e}")
        return None
    # The best call sits in the middle of the frame, and is the one picked.
    locus = centred_locus_from_rows(rows, source[0]) if rows else None
    if not locus:
        return None
    picked = picked_from_rows(rows[:OPENING_PICKED], source[0])
    return {
        "locus": locus,
        "mate_locus": mate_locus_from_rows(rows, source[0]),
        # The best few of the calls it frames (``span_top``), the best alone
        # otherwise; best first, so the viewer gives each its medal.
        "picked": picked and {**picked, "medals": True},
    }


def _jbrowse_rank_rows(
    component: dict,
    filters: list[dict],
    project_id: Any,
    access_token: str | None,
    pins: DataVersionPins,
) -> list[dict] | None:
    """The first ``rank_track`` calls (``sort_by`` order) for the rank track, if asked for.

    Under the dashboard filters but not the picks made in a tile (a filter whose
    ``source`` ends in ``_selection``), so a call keeps its rank once clicked. Any failure leaves the track out.
    """
    from depictio.api.v1.services.jbrowse.render import primary_locus_source

    spec = primary_locus_source(component) or {}
    top = int(spec.get("rank_track") or 0)
    if top <= 0:
        return None
    kept = [f for f in filters if not str(f.get("source") or "").endswith("_selection")]
    try:
        source = _jbrowse_calls_source(component, kept, project_id, access_token)
        return _jbrowse_calls_page(source, pins, 0, top) if source else None
    except Exception as e:  # noqa: BLE001
        logger.warning(f"render_jbrowse: rank track lookup failed: {e}")
        return None


@dashboards_endpoint_router.post("/render_jbrowse/{dashboard_id}/{component_id}")
def render_jbrowse_endpoint(
    dashboard_id: PyObjectId,
    component_id: str,
    request: dict | None = Body(default=None),
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """JBrowse configuration of a ``jbrowse`` component under the dashboard filters.

    Request body: ``{"filters": [...]}`` (same payload as the other render
    endpoints; the component strips its own ``jbrowse_selection`` entry), plus
    the optional time-travel keys (``as_of_version`` / ``data_versions``, see
    ``_data_pins``; ``definition_version``, see ``_render_component``).
    Filters are extended over DC links, then applied to the component's
    ``genomic_tracks`` manifest: the matching tracks are the ones shown. A
    pinned manifest is read at its commit, and so is the ``locus_from``
    collection; the signed track URLs name the commit for the proxy.

    Returns the assembly and track configurations (file locations are signed
    proxy URLs), the track ids to show, the locus and view flags, plus a
    per-track summary the viewer uses to turn a click back into a filter.

    The view opens on (``opening`` says which): the filtered ``locus_from``
    rows, the component's ``location``, the first call of ``locus_from``, the
    first region holding data in the first tracks, the assembly's default.
    ``mate_location`` is the second side of the filtered or first call.
    ``region`` (optional, ``{chrom, start, end}``) is the genome selection in
    force; it never filters, but when the filters leave several ``locus_from``
    rows, the ones inside it frame the view (the latest of several picks).
    ``locus_source`` is the ``locus_from`` collection and columns (null without
    ``locus_from``), and ``display`` the YAML display defaults (null when unset).
    """
    from depictio.api.v1.services.jbrowse import ucsc
    from depictio.api.v1.services.jbrowse.render import (
        build_jbrowse_payload,
        filtered_track_rows,
        gene_fallback_locus,
        gene_symbols,
        locus_from_rows,
        mate_locus_from_rows,
        pad_locus,
        picked_from_rows,
        rows_in_region,
        union_locus,
    )
    from depictio.api.v1.services.jbrowse.tracks import TracksNotIngested, find_tracks_dc

    if not settings.jbrowse.enabled:
        raise HTTPException(status_code=404, detail="The genome browser is disabled.")

    filters = (request or {}).get("filters") or []
    region = (request or {}).get("region")
    if not isinstance(region, dict):
        region = None

    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")

    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")

    component = _render_component(dashboard_data, component_id, "jbrowse", request, label="JBrowse")
    pins = _data_pins(request or {}, dashboard_data)

    dc_id = component.get("dc_id")
    if not dc_id:
        raise HTTPException(status_code=400, detail="Component has no track data collection.")
    tdc = find_tracks_dc(str(dc_id))
    if tdc is None:
        raise HTTPException(
            status_code=400,
            detail="The component's data collection is not a genomic_tracks collection.",
        )

    merged_filters = _resolve_link_filters_cached(
        filters=filters,
        target_dc_id=str(dc_id),
        project_id=project_id,
        access_token=access_token,
        component_type="jbrowse",
    )
    try:
        delta_version = pins.for_dc(str(dc_id))
        filtered = filtered_track_rows(tdc, _build_filter_metadata(merged_filters), delta_version)
        locus = mate_locus = first_call = focus = picked = None
        narrowed = _jbrowse_filter_rows(component, filters, project_id, access_token, pins)
        if narrowed is not None:
            unpadded = {**narrowed[0], "padding": 0}
            # Several picks (a chord's accumulate): the genome region the latest
            # one published frames the view, every pick stays highlighted.
            framed = rows_in_region(narrowed[1], narrowed[0], region) or narrowed[1]
            focus = locus_from_rows(framed, unpadded)
            if focus is None and settings.jbrowse.ucsc_tracks_enabled:
                # Rows without coordinates (an isoform table built without the
                # extended annotation): the gene they name still places the view.
                focus = gene_fallback_locus(
                    framed,
                    unpadded,
                    ucsc.ucsc_genome(component.get("assembly") or tdc.props.assembly),
                )
            if (
                focus is not None
                and narrowed[0].get("frame_gene")
                and narrowed[0].get("label_column")
                and settings.jbrowse.ucsc_tracks_enabled
            ):
                # The whole gene the picked row sits in, not only its ORF or
                # transcript: the gene search on the label, never the locate id.
                focus = union_locus(
                    focus,
                    gene_fallback_locus(
                        framed,
                        {**unpadded, "locate_column": None},
                        ucsc.ucsc_genome(component.get("assembly") or tdc.props.assembly),
                    ),
                )
            locus = pad_locus(focus, int(narrowed[0].get("padding", 5000)))
            mate_locus = mate_locus_from_rows(framed, narrowed[0])
            picked = picked_from_rows(narrowed[1], narrowed[0])
            if picked and picked.get("genes") and settings.jbrowse.ucsc_tracks_enabled:
                # The annotation names a gene by its symbol, a row may by its id.
                picked["genes"] = gene_symbols(
                    picked["genes"],
                    ucsc.ucsc_genome(component.get("assembly") or tdc.props.assembly),
                )
        # The first call only matters when nothing nearer opens the view.
        if locus is None and not component.get("location"):
            first_call = _jbrowse_first_call(component, filters, project_id, access_token, pins)
        return build_jbrowse_payload(
            component,
            tdc,
            filtered,
            uid=str(getattr(current_user, "id", "")),
            locus=locus,
            mate_locus=mate_locus,
            first_call=first_call,
            locus_source=_jbrowse_locus_source(component, project_id),
            picked=picked,
            rank_rows=_jbrowse_rank_rows(component, filters, project_id, access_token, pins),
            # A picked row below the top is drawn on the rank track too.
            pick_rows=narrowed[1] if narrowed is not None else None,
            delta_version=delta_version,
            category_colors=effective_category_colors(dashboard_data),
            # The anonymous user is the owner in single-user mode, a stranger on a
            # public link otherwise.
            anonymous=bool(getattr(current_user, "is_anonymous", False))
            and not settings.auth.is_single_user_mode,
        )
    except TracksNotIngested as e:
        # A template's optional track collection the run had no files for: the
        # tile says so instead of failing.
        raise HTTPException(
            status_code=404,
            detail="No genome-browser tracks: this project's track collection holds no data.",
        ) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.error(f"render_jbrowse failed: {e}", exc_info=True)
        # The exception text can name storage paths: it stays in the log.
        raise HTTPException(status_code=500, detail="Failed to build the genome browser.") from e


def _jbrowse_calls_context(
    dashboard_id: PyObjectId,
    component_index: str,
    request: dict | None,
    current_user: User,
) -> tuple[dict, dict, Any, DataVersionPins]:
    """``(body, component, project_id, pins)`` of a request about a tile's regions.

    404 when the genome browser is disabled or the dashboard is unknown, 403
    without viewer access to its project.
    """
    if not settings.jbrowse.enabled:
        raise HTTPException(status_code=404, detail="The genome browser is disabled.")
    body = request or {}
    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")
    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")
    component = _render_component(
        dashboard_data, component_index, "jbrowse", request, label="JBrowse"
    )
    return body, component, project_id, _data_pins(body, dashboard_data)


def _jbrowse_enabled_sources(
    component: dict,
    body: dict,
    filters: list[dict],
    project_id: Any,
    access_token: str | None,
) -> tuple[list[dict], list[tuple[dict, str, str, list[dict]]]]:
    """``(declared sources, the readable ones the request's ``sources`` keeps)``.

    400 when no declared source has a collection in the project. Names the
    request lists that match no source are ignored, so the kept list may be
    empty (a total of 0).
    """
    from depictio.api.v1.services.jbrowse.render import locus_sources

    declared = locus_sources(component)
    resolved = _jbrowse_calls_sources(component, filters, project_id, access_token)
    if not resolved:
        raise HTTPException(
            status_code=400, detail="The component has no readable locus_from collection."
        )
    wanted = body.get("sources")
    if isinstance(wanted, list):
        names = {str(n) for n in wanted}
        resolved = [r for r in resolved if r[0].get("name") in names]
    return declared, resolved


def _jbrowse_listing(
    union: Any,
    union_key: tuple,
    declared: list[dict],
    enabled: list[dict],
    *,
    sort: dict | None,
    search: str | None,
    near: dict | None,
    merge: bool,
    start: int,
    limit: int,
    column_filters: list[dict] | None = None,
) -> tuple[int, list[dict]]:
    """``(total, rows)`` of the regions in ``union`` (the common shape of ``regions.source_frame``).

    Merge first (one row per overlapping region), then search, then either the
    single region ``near`` asks for or the sorted page. Unsorted, the rows keep the
    sources' own order (merged: genome order); when a source has a ``sort_by``
    they come best-first by it, in the direction of the first source that has one.
    """
    from depictio.api.v1.services.jbrowse import regions

    frame = union
    default_descending = next(
        (bool(s.get("descending", True)) for s in enabled if s.get("sort_by")), True
    )
    has_score = any(s.get("sort_by") for s in enabled)
    if merge:
        # The best row of a merged region is the one the order puts first.
        best_descending = default_descending
        if sort and (
            sort["column"] == "score"
            or any(regions.normalised_name(s, sort["column"]) == "score" for s in enabled)
        ):
            best_descending = sort["descending"]
        frame = _JBROWSE_MERGED_FRAMES.get_or_build(
            (union_key, best_descending), lambda: regions.merge_regions(union, best_descending)
        )
    if search and search.strip():
        frame = frame.filter(regions.search_mask(frame, enabled, search))
    if column_filters:
        frame = frame.filter(regions.column_filter_mask(frame, declared, column_filters, merge))
    total = frame.height
    if near:
        row = regions.near_region(
            frame, near["chrom"], near["pos"], near["direction"], near["chrom_order"]
        )
        return total, [row] if row else []

    keys: list | None = None
    descending = default_descending
    if sort:
        keys = regions.sort_keys(frame, declared, sort["column"], merged=merge)
        descending = sort["descending"]
    elif has_score:
        keys = regions.sort_keys(frame, declared, "score", merged=merge)
    if keys:
        frame = regions.sort_calls(frame, keys, descending)
    return total, frame.slice(start, limit).to_dicts()


def _jbrowse_parse_calls_body(body: dict, declared: list[dict], merge: bool) -> dict[str, Any]:
    """The ``sort`` / ``search`` / ``near`` of a calls request, validated (400 otherwise)."""
    from depictio.api.v1.services.jbrowse import regions

    out: dict[str, Any] = {"sort": None, "search": None, "near": None, "column_filters": []}
    sort = body.get("sort")
    if sort:
        column = sort.get("column") if isinstance(sort, dict) else None
        if not isinstance(column, str) or not column:
            raise HTTPException(status_code=400, detail="sort needs a column name.")
        allowed = regions.sortable_columns(declared, merged=merge)
        if column not in allowed:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot sort the calls by '{column}'. Sortable columns: "
                f"{', '.join(allowed)}.",
            )
        out["sort"] = {"column": column, "descending": bool(sort.get("descending", True))}
    search = body.get("search")
    if search is not None:
        if not isinstance(search, str):
            raise HTTPException(status_code=400, detail="search must be a string.")
        out["search"] = search
    raw_filters = body.get("column_filters") or []
    if not isinstance(raw_filters, list):
        raise HTTPException(status_code=400, detail="column_filters must be a list.")
    allowed_filter_columns = regions.sortable_columns(declared, merged=merge)
    for f in raw_filters:
        if not isinstance(f, dict):
            raise HTTPException(status_code=400, detail="Each column filter must be an object.")
        column, kind, op = f.get("column"), f.get("kind"), f.get("op")
        if column not in allowed_filter_columns:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot filter the calls by '{column}'. Filterable columns: "
                f"{', '.join(allowed_filter_columns)}.",
            )
        ops = regions.TEXT_FILTER_OPS if kind == "text" else regions.NUMBER_FILTER_OPS
        if kind not in ("text", "number") or op not in ops:
            raise HTTPException(
                status_code=400,
                detail=f"Column filter kind must be text or number, op one of {', '.join(ops)}.",
            )
        value, value_to = f.get("value"), f.get("value_to")
        if kind == "number":
            try:
                value = float(value)
                value_to = float(value_to) if op == "inRange" else None
            except (TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=400, detail="A number filter needs a numeric value."
                ) from exc
        elif not isinstance(value, str):
            raise HTTPException(status_code=400, detail="A text filter needs a string value.")
        out["column_filters"].append(
            {"column": column, "kind": kind, "op": op, "value": value, "value_to": value_to}
        )
    near = body.get("near")
    if near:
        try:
            order = near["chrom_order"]
            if not isinstance(order, list) or not isinstance(near["chrom"], str):
                raise TypeError
            direction = int(near["direction"])
            if direction not in (1, -1):
                raise ValueError
            out["near"] = {
                "chrom": near["chrom"],
                "pos": float(near["pos"]),
                "direction": direction,
                "chrom_order": [str(c) for c in order],
            }
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail="near needs chrom, pos, direction (1 or -1) and chrom_order (a list).",
            ) from exc
    return out


@dashboards_endpoint_router.post("/jbrowse_calls/{dashboard_id}/{component_index}")
def jbrowse_calls_endpoint(
    dashboard_id: PyObjectId,
    component_index: str,
    request: dict | None = Body(default=None),
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """One page of the regions ("calls") a ``jbrowse`` component lists, steps through and bins.

    Request body: ``{"filters": [...], "start": 0, "limit": 50}`` (``limit`` at
    most 200), plus the time-travel keys of the render endpoints and these
    optional keys (a body without them behaves as before):

    - ``sources``: names of the ``locus_from`` sources to read (unknown names are
      ignored; none left = ``total`` 0);
    - ``sort``: ``{"column", "descending"}``, overriding ``sort_by``. ``column`` is a
      common-shape name (``chrom``, ``start``, ``end``, ``score``, ``label``,
      ``sample``, ``run``, ``source``; merged: ``n_rows``, ``n_samples``) or a raw
      column of a source (``sort_by``, ``label_column``, ``sample_column``,
      ``run_column``, ``columns``); anything else is a 400;
    - ``search``: case-insensitive substring over the label and ``search_columns``;
    - ``column_filters``: ``[{"column", "kind": "text" | "number", "op", "value",
      "value_to"}]``, the picker's per-column filters (AG Grid's ops), all applied;
    - ``near``: ``{"chrom", "pos", "direction", "chrom_order"}``, at most one row (see
      ``regions.near_region``); ``total`` is still the full count;
    - ``merge``: overlapping regions of one source (across samples and runs) joined into
      one row each (``n_rows``, ``n_samples``, ``samples``, ``sources``); ``total``
      counts the merged regions and every other key applies to them.

    The regions are the rows of the sources' collections left by the filters
    (extended over DC links) at their pinned commit, read in memory and memoised
    for the modes above; the plain single-source page keeps its Delta page read.

    Returns ``{"total": N, "rows": [...]}``; a row is ``{"locus", "mate_locus",
    "label", "chrom", "start", "end", "score", "extra", "source", "sample", "run"}``
    (plus the merge keys). A row whose coordinates are unreadable has a null
    ``locus`` and still counts in ``total``; ``mate_locus`` is set for the primary
    source (the first) when it declares a ``mate``.
    """
    from depictio.api.v1.deltatables_utils import count_deltatable_lite
    from depictio.api.v1.services.jbrowse import regions

    body, component, project_id, pins = _jbrowse_calls_context(
        dashboard_id, component_index, request, current_user
    )
    filters = body.get("filters") or []
    try:
        start = max(int(body.get("start") or 0), 0)
        limit = min(max(int(body.get("limit") or 50), 1), 200)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="start and limit must be integers.") from exc
    declared, sources = _jbrowse_enabled_sources(component, body, filters, project_id, access_token)
    merge = bool(body.get("merge"))
    mode = _jbrowse_parse_calls_body(body, declared, merge)
    if not sources:
        return {"total": 0, "rows": []}
    primary_name = declared[0]["name"]

    try:
        simple = (
            len(declared) == 1
            and len(sources) == 1
            and not (
                merge
                or mode["sort"]
                or mode["near"]
                or mode["column_filters"]
                or (mode["search"] or "").strip()
            )
        )
        if simple:
            source = sources[0]
            spec, wf_id, dc_id, metadata = source
            total = _cached_row_count(
                ObjectId(wf_id),
                dc_id,
                metadata,
                None,
                count_deltatable_lite,
                delta_version=pins.for_dc(dc_id),
            )
            page = _jbrowse_calls_page_frame(source, pins, start, limit) if start < total else None
            rows = (
                []
                if page is None
                else regions.source_frame(
                    page, spec, is_primary=spec.get("name") == primary_name
                ).to_dicts()
            )
        else:
            union, union_key = _jbrowse_union_frame(sources, pins, primary_name)
            total, rows = _jbrowse_listing(
                union,
                union_key,
                declared,
                [src[0] for src in sources],
                sort=mode["sort"],
                search=mode["search"],
                near=mode["near"],
                merge=merge,
                start=start,
                limit=limit,
                column_filters=mode["column_filters"],
            )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"jbrowse_calls failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to read the calls.") from e
    return {"total": total, "rows": _jbrowse_call_rows(rows, declared)}


@dashboards_endpoint_router.post("/jbrowse_call_density/{dashboard_id}/{component_index}")
def jbrowse_call_density_endpoint(
    dashboard_id: PyObjectId,
    component_index: str,
    request: dict | None = Body(default=None),
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """How many regions of a ``jbrowse`` component start in each genome bin, per track.

    Request body: ``{"filters": [...], "regions": [{"refName", "length"}],
    "bins": 500, "sources": null, "group": "source"}`` plus the time-travel keys.
    ``bins`` (1 to 2000) is the total over the genome: every chromosome shares one
    bin size, ``ceil(sum(length) / bins)``. ``group`` is ``source`` (one track per
    source), ``sample`` or ``run`` (one per sample / run of each source that has
    the column; the others stay one track). The regions are read like
    ``jbrowse_calls`` reads them (filters, pinned commit, memoised).

    Returns ``{"bin_size", "max", "tracks", "truncated"}``, see ``regions.density``.
    """
    from depictio.api.v1.services.jbrowse import regions

    body, component, project_id, pins = _jbrowse_calls_context(
        dashboard_id, component_index, request, current_user
    )
    filters = body.get("filters") or []
    chroms = body.get("regions")
    if not isinstance(chroms, list) or not chroms:
        raise HTTPException(status_code=400, detail="regions must list the assembly's regions.")
    try:
        chroms = [{"refName": str(r["refName"]), "length": int(r["length"])} for r in chroms]
        bins = min(max(int(body.get("bins") or 500), 1), 2000)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail="regions are {refName, length} and bins an integer."
        ) from exc
    group = body.get("group") or "source"
    if group not in ("source", "sample", "run"):
        raise HTTPException(status_code=400, detail="group must be source, sample or run.")

    declared, sources = _jbrowse_enabled_sources(component, body, filters, project_id, access_token)
    names = [src[0]["name"] for src in sources]
    bin_size = regions.bin_size_for(chroms, bins)
    if not sources:
        return {"bin_size": bin_size, "max": 0, "tracks": [], "truncated": 0}
    try:
        union, _key = _jbrowse_union_frame(sources, pins, declared[0]["name"])
        return regions.density(union, chroms, bin_size, group, source_order=names)
    except Exception as e:
        logger.error(f"jbrowse_call_density failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to read the region density.") from e


# ============================================================================
# React viewer: MultiQC rendering
# ============================================================================


def _resolve_selected_keys(component: dict) -> tuple[str | None, str | None, str | None, bool]:
    """Read MultiQC cascade pick (`selected_*`) with legacy `multiqc_*` fallback.

    Components saved before the React builder rename
    (depictio/viewer/src/builder/buildMetadata.ts → buildMultiqc) still carry
    the old key names. ``is_general_stats`` is the canonical GS marker, but
    older components may have only the cascade pick — cover both.
    """
    module = component.get("selected_module") or component.get("multiqc_module")
    plot = component.get("selected_plot") or component.get("multiqc_plot")
    dataset = component.get("selected_dataset") or component.get("multiqc_dataset")
    is_gs = (
        module == "general_stats"
        or plot == "general_stats"
        or bool(component.get("is_general_stats"))
    )
    return module, plot, dataset, is_gs


def _check_reader_dataset(asked: object, dc_id: object, plot: str | None) -> str:
    """The dataset a render request asks for, when the plot has it; else a 400."""
    from depictio.api.v1.endpoints.multiqc_endpoints.utils import (
        fetch_multiqc_builder_options_sync,
    )

    offered: list[str] = []
    if isinstance(asked, str) and dc_id and plot:
        datasets = fetch_multiqc_builder_options_sync(str(dc_id)).get("datasets") or {}
        offered = [str(d) for d in datasets.get(plot) or []]
    if not isinstance(asked, str) or asked not in offered:
        raise HTTPException(status_code=400, detail="This plot has no such dataset.")
    return asked


def _empty_gs_stub_figure(
    selected_module: str | None,
    selected_plot: str | None,
    selected_dataset: str | None,
) -> dict:
    """Empty-figure stub returned when /render_multiqc is hit for a General
    Stats component. The FE dispatcher should route GS to
    /render_multiqc_general_stats, but a stale browser bundle can land here;
    this stub avoids 500'ing on the impossible
    ``multiqc.get_plot("general_stats", ...)`` call.
    """
    return {
        "figure": {
            "data": [],
            "layout": {
                "annotations": [
                    {
                        "text": (
                            "General Statistics view — please refresh the page "
                            "(Cmd/Ctrl+Shift+R) so the dashboard router picks up "
                            "the latest viewer bundle."
                        ),
                        "showarrow": False,
                        "x": 0.5,
                        "y": 0.5,
                        "xref": "paper",
                        "yref": "paper",
                        "font": {"size": 13},
                        "align": "center",
                    }
                ],
                "xaxis": {"visible": False},
                "yaxis": {"visible": False},
                "margin": {"l": 20, "r": 20, "t": 20, "b": 20},
            },
        },
        "metadata": {
            "module": selected_module,
            "plot": selected_plot,
            "dataset_id": selected_dataset,
            "filter_applied": False,
            "selected_sample_count": None,
            "is_general_stats_stub": True,
        },
    }


MULTIQC_SAMPLE_FILTER_COLUMNS = {
    "sample",
    "sample_id",
    "sample_name",
    "sampleid",
    "samplename",
    "sample-id",
    "sample-name",
}


def _filter_metadata_index(dashboard_data: dict, filters: list[dict]) -> dict[str, dict]:
    """Stored component metadata for every filter, keyed by component index.

    A persistent filter section is declared on one tab (the Overview) and
    rendered on every tab of the family, so on the MultiQC tab its components
    are absent from that tab's own ``stored_metadata``. Resolving a filter from
    this document alone dropped it without a trace, and the pinned sample
    filter then narrowed nothing there. The rendered tab wins a collision (its
    component is the one on screen); the rest of the family is read only when
    a filter needs it, so the common case stays free of an extra query.
    """
    index: dict[str, dict] = {}
    for m in dashboard_data.get("stored_metadata") or []:
        key = str(m.get("index") or "")
        if key:
            index[key] = m

    # Only an active filter needs resolving: a cleared control, or one whose
    # component no longer exists (a stale share link), must not cost every
    # panel render a read of the whole family.
    active = [f for f in filters if f.get("value") not in (None, [], "")]
    if all(str(f.get("index") or "") in index for f in active):
        return index

    parent_id = dashboard_data.get("parent_dashboard_id") or dashboard_data.get("dashboard_id")
    if not parent_id:
        return index
    query: dict = {"$or": [{"dashboard_id": parent_id}, {"parent_dashboard_id": parent_id}]}
    # Scoped to the rendered dashboard's project, like the family it belongs to.
    if dashboard_data.get("project_id"):
        query["project_id"] = dashboard_data["project_id"]
    try:
        family = dashboards_collection.find(query, {"stored_metadata": 1, "tab_order": 1})
        for tab in sorted(
            family, key=lambda t: (t.get("tab_order") is None, t.get("tab_order") or 0)
        ):
            for m in tab.get("stored_metadata") or []:
                key = str(m.get("index") or "")
                if key and key not in index:
                    index[key] = m
    except Exception as e:  # noqa: BLE001 - a lookup failure only costs the foreign filters
        logger.warning(f"_filter_metadata_index: tab family lookup failed: {e}")
    return index


def _sent_filter_metadata(f: dict) -> dict:
    """What the viewer itself says about a filter, for one whose component is unknown.

    The React viewer attaches ``metadata.dc_id`` to every filter, so a control
    that is stored nowhere we can read (a floating component, a tab added since)
    still names the collection it filters. The client chooses that id, so it is
    not trusted on its own: it only counts when the project has an enabled link
    from that collection to the MultiQC one (``links_by_source`` below).
    """
    sent = f.get("metadata") or {}
    return {
        "dc_id": sent.get("dc_id") or f.get("dc_id"),
        "column_name": sent.get("column_name"),
        "interactive_component_type": sent.get("interactive_component_type"),
    }


def _unique_ids(frame: Any, columns: list[str]) -> list[str]:
    """The distinct non-null values of ``columns`` in ``frame``, as strings, in order."""
    return list(
        dict.fromkeys(
            str(v) for column in columns for v in frame[column].unique().to_list() if v is not None
        )
    )


def _group_bridges(
    project_links: list[dict], leaf_dc: str, links_by_source: dict[str, list[str]]
) -> list[tuple[str, list[str], str]]:
    """The tables a group drawn on ``leaf_dc`` can be read back through.

    ``links_by_source`` holds the collections that link straight to the reports.
    One of them that also links to ``leaf_dc`` by a ``direct`` link (equal ids on
    both sides) is a bridge: ``(table, [its join column to the leaf], the leaf's
    name for that join)``. The same rule as a group's colouring, which may walk
    a ``direct`` link backwards (``filter_links._link_paths``); the other
    resolvers rename or expand ids one way and have no inverse.
    """
    bridges: list[tuple[str, list[str], str]] = []
    for lk in project_links:
        hub = str(lk.get("source_dc_id"))
        config = lk.get("link_config") or {}
        if (
            str(lk.get("target_dc_id")) != leaf_dc
            or not lk.get("enabled", True)
            or config.get("resolver", "direct") != "direct"
            or hub not in links_by_source
            or not lk.get("source_column")
        ):
            continue
        bridges.append(
            (
                hub,
                [str(lk["source_column"])],
                str(config.get("target_field") or lk["source_column"]),
            )
        )
    return bridges


def _resolve_multiqc_sample_filter(
    dashboard_data: dict,
    component: dict,
    filters: list[dict],
) -> list[str] | None:
    """Resolve dashboard interactive filters into the MultiQC sample-name set.

    Two kinds of filters contribute, and every active one is a *constraint*:
      - filters on the MultiQC DC's own sample column (any spelling in
        ``MULTIQC_SAMPLE_FILTER_COLUMNS``, matching the frontend allowlist)
        -> the selected values, expanded to variants;
      - filters on a linked metadata DC -> the metadata DC is loaded with that
        DC's own filters applied, the ``source_column`` values of its enabled
        links are pooled and expanded to variants. Every metadata DC with an
        enabled link contributes, not just the first one seen, and a DC linked
        twice (two join columns) contributes both.

    A filter flagged ``metadata.exclude`` (or a top-level ``exclude``) is the
    complement: the sample set is every sample of the MultiQC DC that its
    values do NOT resolve to. That is the "Other" panel of an analysis-group
    split (samples in none of the groups). Each exclude filter is its own
    constraint, never folded into the include filters of the same DC.

    The result is the INTERSECTION of all constraint sets — each active filter
    can only narrow the sample set further. (The previous implementation
    unioned them, so adding a second filter *widened* the result, and dropped
    filters from any metadata DC after the first, making the outcome depend on
    filter ordering.)

    Returns:
        ``None`` when no applicable sample filters are active (render
        unfiltered), or the sorted list of surviving sample names — possibly
        empty, which means "active filters matched no sample" and must render
        an empty figure rather than an unfiltered one.

    Logs but does not raise on metadata-DC load failures; a DC whose filters
    cannot be resolved is skipped (its constraint is dropped) rather than
    silently matching nothing.
    """
    if not filters:
        return None

    wf_id = component.get("wf_id")
    if not wf_id:
        return None

    multiqc_dc_id_str = str(component.get("dc_id") or component.get("data_collection_id") or "")
    stored_meta_index = _filter_metadata_index(dashboard_data, filters)

    # One entry per direct sample filter (each is its own AND constraint),
    # with whether it is an exclude (the complement of its values).
    direct_sample_filters: list[tuple[list[str], bool]] = []
    # Metadata DCs keyed by dc_id: each contributes one constraint computed
    # from ALL of its own filters applied together. An exclude filter gets a
    # key of its own, since its rows are complemented, not intersected.
    indirect_by_dc: dict[str, dict] = {}

    for f in filters:
        value = f.get("value")
        if value in (None, [], ""):
            continue
        fdx = str(f.get("index") or "")
        comp_meta = stored_meta_index.get(fdx) or _sent_filter_metadata(f)
        comp_dc = str(comp_meta.get("dc_id") or comp_meta.get("data_collection_id") or "")
        column_name = f.get("column_name") or comp_meta.get("column_name")
        exclude = bool((f.get("metadata") or {}).get("exclude") or f.get("exclude"))

        if (
            comp_dc == multiqc_dc_id_str
            and str(column_name or "").lower() in MULTIQC_SAMPLE_FILTER_COLUMNS
        ):
            if (
                f.get("interactive_component_type") or comp_meta.get("interactive_component_type")
            ) == "TextInput":
                # A pattern is not a sample name: reading it as one would match no
                # sample and empty the figure, so it leaves the sample set alone.
                continue
            values_list = value if isinstance(value, list) else [value]
            direct_sample_filters.append(([str(v) for v in values_list], exclude))
            continue

        if comp_dc and comp_dc != multiqc_dc_id_str:
            entry = indirect_by_dc.setdefault(
                f"{comp_dc}\0exclude{len(indirect_by_dc)}" if exclude else comp_dc,
                {
                    "dc_id": comp_dc,
                    "exclude": exclude,
                    "group": False,
                    "wf_id": comp_meta.get("wf_id") or comp_meta.get("workflow_id") or wf_id,
                    "comp_meta": comp_meta,
                    "filters": [],
                },
            )
            # A saved analysis group (one panel of a split): it may be read back
            # through a collection that links to both its own and the reports'.
            entry["group"] = entry["group"] or (
                (f.get("source") or (f.get("metadata") or {}).get("source")) == "group_filter"
            )
            entry["filters"].append(
                {
                    "interactive_component_type": f.get("interactive_component_type")
                    or comp_meta.get("interactive_component_type"),
                    "column_name": column_name,
                    "value": value,
                    # TextInput options (ignored by every other type).
                    "case_sensitive": (f.get("metadata") or {}).get(
                        "case_sensitive", f.get("case_sensitive")
                    ),
                    "match_mode": (f.get("metadata") or {}).get("match_mode", f.get("match_mode")),
                }
            )

    if not direct_sample_filters and not indirect_by_dc:
        return None

    # Pull live sample_mappings from the MultiQC reports so canonical IDs
    # (e.g. ``NA12878``) get expanded into the variant names that actually
    # appear in plot traces (``NA12878_R1``, ``NA12878_R2``).
    sample_mappings: dict[str, list[str]] = {}
    # Every sample name the reports hold (plot names and canonical ids): the
    # universe an exclude filter takes its complement in.
    all_samples: set[str] = set()
    try:
        from depictio.api.v1.db import multiqc_collection as _mc

        for rep in _mc.find(
            {"data_collection_id": multiqc_dc_id_str},
            {"metadata.sample_mappings": 1, "metadata.samples": 1},
        ):
            all_samples.update(str(s) for s in (rep.get("metadata") or {}).get("samples") or [])
            m = (rep.get("metadata") or {}).get("sample_mappings") or {}
            for k, vlist in m.items():
                bucket = sample_mappings.setdefault(str(k), [])
                for v in vlist:
                    sv = str(v)
                    if sv not in bucket:
                        bucket.append(sv)
    except Exception as e:
        logger.debug(f"_resolve_multiqc_sample_filter: sample_mappings fetch failed: {e}")

    from depictio.api.v1.services.multiqc.patching import (
        expand_canonical_samples_to_variants,
    )
    from depictio.cli.cli.utils.sample_mapping import remap_mappings_to_hub

    # Each constraint is expressed in variant space so intersection is
    # well-defined regardless of whether the filter emitted canonical IDs,
    # variant names, or a mix.
    constraint_sets: list[set[str]] = []

    def _add_constraint(samples: set[str], exclude: bool) -> None:
        """Add the samples a filter resolved to, or their complement."""
        if not exclude:
            constraint_sets.append(samples)
            return
        universe = (
            all_samples | set(sample_mappings) | {v for vs in sample_mappings.values() for v in vs}
        )
        if not universe:
            logger.info(
                f"_resolve_multiqc_sample_filter: exclude filter ignored, no sample "
                f"names known for DC {multiqc_dc_id_str}"
            )
            return
        constraint_sets.append(universe - samples)

    for values, exclude in direct_sample_filters:
        wanted = list(dict.fromkeys(values))
        expanded = expand_canonical_samples_to_variants(
            wanted, remap_mappings_to_hub(sample_mappings, wanted)
        )
        _add_constraint({str(s) for s in expanded}, exclude)

    if indirect_by_dc:
        from depictio.api.v1.db import projects_collection
        from depictio.api.v1.deltatables_utils import load_deltatable_lite
        from depictio.models.models.links import resolve_link_tag_refs

        # Cross-DC filtering requires an explicit DCLink (metadata_dc_id ->
        # multiqc_dc_id). Without one we don't guess at conventional join-
        # column names — silently auto-mapping `sample` / `sample_id` /
        # `sample_name` produced surprising filter behavior when the user
        # hadn't declared the relationship. Skip that DC with a clear log line
        # so the user can see why filtering didn't apply and create a link.
        # A source collection can carry several links to the MultiQC one (the
        # same table joined on its library id and on its sample name): every
        # source_column counts, and the ids they yield are pooled.
        links_by_source: dict[str, list[str]] = {}
        project_links: list[dict] = []
        try:
            project_id = dashboard_data.get("project_id")
            if project_id:
                project_doc = projects_collection.find_one({"_id": ObjectId(str(project_id))})
                if project_doc:
                    resolve_link_tag_refs(project_doc)
                project_links = list((project_doc or {}).get("links", []) or [])
                for lk in project_links:
                    if (
                        str(lk.get("target_dc_id")) == multiqc_dc_id_str
                        and lk.get("enabled", True)
                        and lk.get("source_column")
                    ):
                        columns = links_by_source.setdefault(str(lk.get("source_dc_id")), [])
                        if str(lk.get("source_column")) not in columns:
                            columns.append(str(lk.get("source_column")))
        except Exception as e:
            logger.debug(f"_resolve_multiqc_sample_filter: project link lookup failed: {e}")

        def _delta_init_data(dc_id: str, dc_config: dict) -> dict[str, dict]:
            """Where a collection's Delta table lives, so the loader reads it directly."""
            delta_loc = dc_config.get("delta_location")
            if not delta_loc:
                from depictio.api.v1.db import deltatables_collection as _dt_coll

                dt = _dt_coll.find_one({"data_collection_id": ObjectId(str(dc_id))})
                if dt:
                    delta_loc = dt.get("delta_table_location")
            if not delta_loc:
                return {}
            return {
                str(dc_id): {
                    "delta_location": delta_loc,
                    "dc_type": dc_config.get("type") or "table",
                    "size_bytes": dc_config.get("size_bytes", 0),
                }
            }

        for entry in indirect_by_dc.values():
            metadata_dc_id = entry["dc_id"]
            link_source_columns = links_by_source.get(str(metadata_dc_id))
            # A group drawn on a collection with no link of its own to the
            # reports (a leaf the metadata table links to) is read back through
            # that table: ``bridges`` is ``(table, its join column in the
            # reports' ids, the leaf's name for the same join)``.
            bridges: list[tuple[str, list[str], str]] = []
            if not link_source_columns and entry["group"]:
                bridges = _group_bridges(project_links, str(metadata_dc_id), links_by_source)
            if not link_source_columns and not bridges:
                logger.info(
                    f"_resolve_multiqc_sample_filter: no enabled DCLink from "
                    f"{metadata_dc_id} → {multiqc_dc_id_str}; cross-DC filter ignored. "
                    f"Create a link with the correct source_column to enable filtering."
                )
                continue

            metadata_comp_meta: dict = entry["comp_meta"]
            # Build init_data so load_deltatable_lite reads the metadata DC's
            # delta_location directly instead of falling back to an
            # unauthenticated internal API hop (which returns 404 on
            # non-public projects and silently drops the cross-DC filter).
            init_data = _delta_init_data(
                str(metadata_dc_id), metadata_comp_meta.get("dc_config") or {}
            )

            try:
                wfid = entry["wf_id"]
                meta_df = load_deltatable_lite(
                    workflow_id=ObjectId(str(wfid)) if not isinstance(wfid, ObjectId) else wfid,
                    data_collection_id=str(metadata_dc_id),
                    metadata=entry["filters"],
                    init_data=init_data or None,
                )
                if meta_df is None:
                    continue
                canonical: list[str] = []
                if link_source_columns:
                    present = [c for c in link_source_columns if c in meta_df.columns]
                    for missing in (c for c in link_source_columns if c not in meta_df.columns):
                        logger.warning(
                            f"_resolve_multiqc_sample_filter: link.source_column "
                            f"{missing!r} not in metadata DC {metadata_dc_id}; "
                            f"available columns={meta_df.columns}"
                        )
                    canonical = _unique_ids(meta_df, present)
                else:
                    present = []
                    # Leaf -> table: the table's rows that carry the leaf's ids,
                    # then the table's own link to the reports as above.
                    for hub_dc, hub_columns, leaf_column in bridges:
                        if leaf_column not in meta_df.columns:
                            continue
                        leaf_ids = _unique_ids(meta_df, [leaf_column])
                        if not leaf_ids:
                            # The group matched no leaf row: an answer (no sample),
                            # not a filter to drop, and an empty value list would
                            # read as "no filter" on the table.
                            present = links_by_source[hub_dc]
                            continue
                        hub_df = load_deltatable_lite(
                            workflow_id=ObjectId(str(wfid))
                            if not isinstance(wfid, ObjectId)
                            else wfid,
                            data_collection_id=hub_dc,
                            metadata=[
                                {
                                    "interactive_component_type": "MultiSelect",
                                    "column_name": hub_columns[0],
                                    "value": leaf_ids,
                                }
                            ],
                            init_data=_delta_init_data(hub_dc, {}) or None,
                        )
                        if hub_df is None:
                            continue
                        present = [c for c in links_by_source[hub_dc] if c in hub_df.columns]
                        canonical.extend(_unique_ids(hub_df, present))
                    canonical = list(dict.fromkeys(canonical))
                    if not present:
                        continue
                if not present:
                    continue
                # Always run the canonical→variants expansion. When no
                # mappings are available, this returns canonical unchanged.
                expanded = expand_canonical_samples_to_variants(
                    canonical, remap_mappings_to_hub(sample_mappings, canonical)
                )
                logger.debug(
                    f"_resolve_multiqc_sample_filter: dc={metadata_dc_id} "
                    f"join_cols={present!r} canonical={len(canonical)} "
                    f"expanded={len(expanded)} mappings_keys={len(sample_mappings)}"
                )
                # An empty set here is a real answer: the metadata filters
                # matched no row, so no sample survives this constraint.
                _add_constraint({str(s) for s in expanded}, bool(entry["exclude"]))
            except Exception as e:
                logger.warning(
                    f"_resolve_multiqc_sample_filter: filter resolution on DC {metadata_dc_id} "
                    f"failed: {e}",
                    exc_info=True,
                )

    if not constraint_sets:
        return None

    surviving = set.intersection(*constraint_sets)
    return sorted(surviving)


def _pinned_multiqc_locations(
    pins: DataVersionPins, dc_id: Any, project_id: Any
) -> tuple[list[str], list[str]] | None:
    """The reports a pinned MultiQC read draws from, or None for a live read.

    Returns ``(s3_locations, live_locations)``: the parquets of the pinned
    report ids that still exist, and every parquet the collection holds now
    (so a caller can tell a pin that equals the live set from a real subset).
    400 when none of the pinned reports exist any more: answering with today's
    data under a past label is the failure time travel exists to prevent.
    """
    if not dc_id:
        return None
    report_ids = pins.reports_for_dc(str(dc_id))
    if report_ids is None:
        return None
    from depictio.api.v1.services.multiqc.dc_lookup import (
        fetch_s3_locations_for_reports,
        fetch_s3_locations_from_dc,
    )

    locations = fetch_s3_locations_for_reports(str(dc_id), report_ids)
    if not locations:
        raise HTTPException(
            status_code=400,
            detail=(
                "None of the MultiQC reports of the selected data version exist any more "
                f"(dc_id={dc_id!s})."
            ),
        )
    return locations, fetch_s3_locations_from_dc(str(dc_id), str(project_id))


def _start_pinned_multiqc_build(
    cache: Any,
    dc_id: Any,
    bare_key: str,
    s3_locations: list[str],
    module: str,
    plot: str,
    dataset_id: Any,
    theme: str,
) -> None:
    """Build a pinned report subset's figure in the background, once.

    The Celery prerender only builds figures over every report a collection
    holds, so a read pinned to a different set would answer 202 forever. This
    parses the subset on a thread (``create_multiqc_plot`` caches the result
    under the key the next poll probes). The lock is left to expire on
    failure so a broken build is not retried on every poll.
    """
    lock_key = f"multiqc:pinned_build_lock:dc={dc_id}:{bare_key}"
    if not cache.set_nx(lock_key, "building", ttl=600):
        return

    def _run() -> None:
        try:
            from depictio.api.v1.services.multiqc.figures import create_multiqc_plot

            create_multiqc_plot(
                s3_locations, module, plot, dataset_id, theme=theme, dc_id=str(dc_id)
            )
        except Exception as exc:
            logger.warning(f"render_multiqc: pinned build failed for dc={dc_id}: {exc}")

    threading.Thread(target=_run, daemon=True, name=f"multiqc-pinned-{dc_id}").start()


@dashboards_endpoint_router.post("/render_multiqc/{dashboard_id}/{component_id}")
def render_multiqc_endpoint(
    dashboard_id: PyObjectId,
    component_id: str,
    request: dict,
    current_user: User = Depends(get_user_or_anonymous),
):
    """Render a MultiQC Plotly figure as JSON for the React viewer.

    Wraps the pure ``create_multiqc_plot()`` helper in
    ``depictio.dash.modules.figure_component.multiqc_vis`` — same function the
    Dash callback uses. Reads ``selected_module``, ``selected_plot``,
    ``selected_dataset`` and ``s3_locations`` from the component's
    stored_metadata (with a DC-config fallback for ``s3_locations`` if missing,
    matching the Dash restoration path).

    Filters: applied via ``patch_multiqc_figures()`` after sample resolution.
    Filters that target a metadata DC different from the MultiQC DC are
    resolved by loading the metadata DC with the filters applied, then
    pulling the unique values of the ``sample`` join column. Filters that
    target the MultiQC DC's own ``sample`` column are used directly.
    """
    filters = request.get("filters") or []
    theme = request.get("theme") or "light"

    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")

    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")

    # A past version's module and plot when the body names one, and the set of
    # reports it held (`manifest_pins`) when the body pins the data.
    component = _render_component(dashboard_data, component_id, "multiqc", request, label="MultiQC")
    pins = _data_pins(request, dashboard_data)

    selected_module, selected_plot, selected_dataset, is_gs = _resolve_selected_keys(component)

    dc_id = component.get("dc_id") or component.get("data_collection_id")

    # A reader may show another dataset of the same plot (the tile's view
    # menu); the stored one stays the default. Only a dataset the reports
    # list for this plot is accepted.
    asked_dataset = request.get("dataset")
    # Only the stored dataset is prerendered: another one a reader picks is
    # built on its own, like a pinned report set, or the poll never ends.
    reader_dataset = False
    if asked_dataset is not None and not is_gs:
        asked_dataset = _check_reader_dataset(asked_dataset, dc_id, selected_plot)
        reader_dataset = asked_dataset != selected_dataset
        selected_dataset = asked_dataset

    # Prefer live MongoDB resolution when dc_id is known so append/replace
    # mutations are picked up immediately (the component's stored snapshot
    # `s3_locations` goes stale otherwise — that's what made the figure
    # cache hash the wrong file set after a manage operation). Live lookup
    # covers:
    # (1) project_doc.workflows[].data_collections[].config.dc_specific_properties.s3_location
    # (2) multiqc_collection (deployed reports), queried by data_collection_id.
    # If live returns empty (e.g. YAML-imported example dashboards whose DC
    # has no per-report rows yet), fall back to the stored snapshot rather
    # than 400'ing the render — the snapshot is the only source then.
    s3_locations = component.get("s3_locations") or []
    if dc_id:
        from depictio.api.v1.services.multiqc.dc_lookup import fetch_s3_locations_from_dc

        live_locations = fetch_s3_locations_from_dc(str(dc_id), str(project_id))
        logger.info(
            f"render_multiqc: fetch_s3_locations_from_dc"
            f"(dc={dc_id!s}, project={project_id!s})"
            f" → {len(live_locations)} s3_location(s)"
        )
        if live_locations:
            s3_locations = live_locations

    # Pinned to the reports a past version held: read only those parquets.
    pinned = _pinned_multiqc_locations(pins, dc_id, project_id)
    pinned_differs = False
    if pinned is not None:
        s3_locations, all_live_locations = pinned
        pinned_differs = sorted(s3_locations) != sorted(all_live_locations)

    if not selected_module or not selected_plot or not s3_locations:
        missing = []
        if not selected_module:
            missing.append("selected_module")
        if not selected_plot:
            missing.append("selected_plot")
        if not s3_locations:
            missing.append(
                f"s3_locations (dc_id={dc_id!s}; tried project_doc.workflows[]"
                f".data_collections[].config.dc_specific_properties.s3_location AND "
                f"multiqc_collection.find({{data_collection_id: '{dc_id!s}'}}) — "
                f"both empty)"
            )
        raise HTTPException(
            status_code=400,
            detail=f"MultiQC component is missing: {', '.join(missing)}.",
        )

    if is_gs:
        return _empty_gs_stub_figure(selected_module, selected_plot, selected_dataset)

    import plotly.io as pio

    if "mantine_light" not in pio.templates or "mantine_dark" not in pio.templates:
        from depictio.api.v1.services.figure.mantine_templates import ensure_mantine_templates

        ensure_mantine_templates()

    # Per-stage timing instrumentation. Stripped to a single TIMING log line
    # so it's easy to grep `docker logs` for per-stage cost on warm vs cold
    # requests. Drop once perf is satisfactory.
    import time as _time

    from depictio.api.cache import get_cache
    from depictio.api.v1.services.multiqc.figures import (
        MULTIQC_CACHE_TTL_SECONDS,
        generate_figure_cache_key,
    )

    t0 = _time.perf_counter()
    timings: dict[str, float] = {}

    try:
        selected_samples = _resolve_multiqc_sample_filter(dashboard_data, component, filters)
        timings["resolve_filter_ms"] = (_time.perf_counter() - t0) * 1000
        # ``None`` = no sample filter; ``[]`` = filters matched no sample and
        # the figure must come back empty — a distinct cache signature keeps
        # the two from sharing an entry.
        filter_applied = selected_samples is not None
        filter_sig: str | None = None
        if selected_samples is not None:
            sorted_samples = sorted({str(s) for s in selected_samples})
            filter_sig = "|".join(sorted_samples) if sorted_samples else "__no_match__"

        # Salt the cache key with the latest aggregation_version for this DC
        # so realtime updates (which bump the version after the CLI rewrites
        # the delta) produce a fresh key. Without this, the cache returns the
        # pre-update figure even after invalidate_data_collection_cache fires
        # on the dataframe layer — the figure dict is keyed only on inputs
        # that don't change when the underlying data does.
        agg_version: str | None = None
        if dc_id:
            try:
                from depictio.api.v1.db import deltatables_collection as _dt_coll

                dt_doc = _dt_coll.find_one({"data_collection_id": ObjectId(str(dc_id))})
                agg_list = (dt_doc or {}).get("aggregation") or []
                if agg_list:
                    agg_version = str(agg_list[-1].get("aggregation_version") or "")
            except Exception as e:
                logger.debug(f"render_multiqc: aggregation_version lookup failed: {e}")
        version_filter_sig = f"v={agg_version or '0'}|{filter_sig or ''}"
        if pinned is not None:
            # A pinned read is its own entry, never the live one.
            version_filter_sig += f"|pin={report_set_digest(pins.reports_for_dc(str(dc_id)) or [])}"

        cache = get_cache()
        filter_aware_key = generate_figure_cache_key(
            s3_locations,
            selected_module,
            selected_plot,
            selected_dataset,
            theme,
            filter_sig=version_filter_sig,
            dc_id=str(dc_id) if dc_id else None,
        )

        t1 = _time.perf_counter()
        cached = cache.get(filter_aware_key)
        timings["cache_get_ms"] = (_time.perf_counter() - t1) * 1000
        cache_hit = cached is not None
        # Tracks which layer served this request for the TIMING log line.
        # Possible values: ``redis_filter`` (filter-aware Redis), ``redis_bare``
        # (Phase 1 bare key), ``disk`` (Phase 2 prerender file), ``build``
        # (slow fallback through ``create_multiqc_plot``).
        hit_kind = "redis_filter" if cache_hit else "miss"

        # Cold-start / lock-busy guard: figure cache miss is OK — we'll try
        # bare Redis and then disk below. But if neither layer holds this
        # DC's figures (true cold start), falling through to
        # ``create_multiqc_plot`` would block this request thread on
        # ``_multiqc_lock`` for the full 30-75s parse+build. Return 202
        # immediately so the React poll loop picks up each figure as the
        # build task writes it to disk.
        #
        # Phase 2: the "is this DC primed?" check is the prerender ledger.
        # status=="ready" means the build task has written this DC's figures
        # to disk — fall through and let the disk-read step below serve the
        # specific figure. Otherwise enqueue ``build_multiqc_prerender`` and
        # 202; the task's own ``set_nx`` lock dedups racing render requests.
        # Bare (filter-less, version-less) figure key — what ``create_multiqc_plot``
        # and the prewarm task write under, and the name the CLI's offline
        # prerender uploads to S3 under. Shared by the S3 probe below and the
        # Redis/disk fast path further down.
        bare_key = generate_figure_cache_key(
            s3_locations,
            selected_module,
            selected_plot,
            selected_dataset,
            theme,
            dc_id=str(dc_id) if dc_id else None,
        )

        # The prerender ledger and the Celery build cover the collection's
        # whole report set; a read pinned to a different set has neither.
        if cached is None and dc_id and not pinned_differs:
            # S3 prerender: the CLI may have shipped this figure at ingest
            # (``s3://{bucket}/{dc_id}/prerender/<sha>.json.gz``), keyed by the
            # same bare cache key. If so, warm the bare Redis key + disk store
            # from S3 now and fall through — the bare/disk read below then
            # serves it, skipping both the 202 and the 30-75s Celery build.
            bare_warm = cache.get(bare_key) is not None
            if not bare_warm:
                from depictio.api.v1.services import multiqc_s3_prerender

                t_s3 = _time.perf_counter()
                s3_fig = multiqc_s3_prerender.read_figure(str(dc_id), bare_key)
                timings["s3_prerender_get_ms"] = (_time.perf_counter() - t_s3) * 1000
                if s3_fig is not None:
                    hit_kind = "s3_prerender"
                    try:
                        cache.set(bare_key, s3_fig, ttl=MULTIQC_CACHE_TTL_SECONDS)
                        bare_warm = True
                    except Exception as cache_err:
                        logger.warning(f"render_multiqc: bare warm-from-S3 failed: {cache_err}")
                    try:
                        from depictio.api.v1.services import multiqc_prerender_store

                        multiqc_prerender_store.write_figure(str(dc_id), bare_key, s3_fig)
                    except Exception as disk_err:
                        logger.warning(f"render_multiqc: disk warm-from-S3 failed: {disk_err}")

            # If S3 just warmed the bare key, don't 202 — fall through to serve.
            if bare_warm:
                prerender_ready = True
                build_running = False
            else:
                from depictio.api.v1.db import multiqc_prerender_collection

                prerender_doc = multiqc_prerender_collection.find_one(
                    {"dc_id": str(dc_id)}, {"status": 1}
                )
                prerender_ready = bool(prerender_doc and prerender_doc.get("status") == "ready")

                build_lock_key = f"multiqc:prerender_build_lock:dc={dc_id}"
                build_running = cache.get(build_lock_key) is not None

            if not prerender_ready or build_running:
                if not build_running:
                    from depictio.api.celery_app import enqueue_multiqc_prerender_once

                    try:
                        # The viewer re-polls every 1.5 s while it gets 202: only
                        # the first poll enqueues (atomic marker, see celery_app).
                        if enqueue_multiqc_prerender_once(str(dc_id), cache=cache):
                            logger.info(
                                f"render_multiqc cid={component_id} dc={dc_id}: cold cache "
                                f"→ enqueued build_multiqc_prerender({dc_id})"
                            )
                    except Exception as exc:
                        logger.warning(
                            f"render_multiqc: failed to enqueue build task for dc={dc_id}: {exc}"
                        )
                return JSONResponse(
                    status_code=202,
                    content={
                        "status": "preparing",
                        "dc_id": str(dc_id),
                        "component_id": component_id,
                        "message": "MultiQC figures are being prepared.",
                    },
                )

        if cached is not None:
            fig_dict = cached
        else:
            # Fast-path: probe the bare (filter-less, version-less) cache
            # key written by ``create_multiqc_plot``. The prewarm task
            # already wrote there, so a hit lets us skip ``create_multiqc_plot``
            # entirely — which would otherwise reconstruct a ``go.Figure``
            # from the cached dict (~1.4s on big figures because Plotly's
            # constructor validates every trace) and then ``to_json`` it
            # right back. We just want the dict.
            t_bare = _time.perf_counter()
            bare_cached = cache.get(bare_key)
            timings["bare_get_ms"] = (_time.perf_counter() - t_bare) * 1000

            if bare_cached is not None:
                fig_dict = bare_cached
                timings["create_plot_ms"] = 0.0
                timings["to_json_ms"] = 0.0
                # Keep the "s3_prerender" label when this bare hit is the figure
                # the S3 probe above just warmed — don't relabel it "redis_bare".
                if hit_kind != "s3_prerender":
                    hit_kind = "redis_bare"
            else:
                # Phase 2: try the disk-persistent prerender store before
                # falling through to the slow build path. A hit here means
                # Redis was cold (FLUSHALL, eviction, container restart) but
                # the build task previously wrote this figure to disk — we
                # just read it, opportunistically warm the bare Redis key so
                # subsequent requests are even faster, and skip the 76s
                # parse+build entirely.
                disk_dict: dict | None = None
                if dc_id:
                    from depictio.api.v1.services import multiqc_prerender_store

                    t_disk = _time.perf_counter()
                    disk_dict = multiqc_prerender_store.read_figure(str(dc_id), bare_key)
                    timings["disk_get_ms"] = (_time.perf_counter() - t_disk) * 1000

                if disk_dict is not None:
                    fig_dict = disk_dict
                    timings["create_plot_ms"] = 0.0
                    timings["to_json_ms"] = 0.0
                    hit_kind = "disk"
                    try:
                        cache.set(bare_key, fig_dict, ttl=MULTIQC_CACHE_TTL_SECONDS)
                    except Exception as cache_err:
                        logger.warning(
                            f"render_multiqc: bare cache warm-from-disk failed: {cache_err}"
                        )
                else:
                    # True cold miss for a figure the prerender ledger marked
                    # "ready" (partial/stale prerender, a plot that failed during
                    # prewarm, or disk cleared without resetting the ledger).
                    # Never build inline here — ``create_multiqc_plot`` would
                    # block this API worker on ``_multiqc_lock`` for the full
                    # 30-75s parse+build. Re-enqueue the idempotent,
                    # ``set_nx``-locked prerender task and 202 so the React poll
                    # loop retries once the figure lands on disk/Redis.
                    rebuild_lock_key = f"multiqc:prerender_build_lock:dc={dc_id}"
                    if pinned_differs or reader_dataset:
                        _start_pinned_multiqc_build(
                            cache,
                            dc_id,
                            bare_key,
                            s3_locations,
                            selected_module,
                            selected_plot,
                            selected_dataset,
                            theme,
                        )
                        return JSONResponse(
                            status_code=202,
                            content={
                                "status": "preparing",
                                "dc_id": str(dc_id),
                                "component_id": component_id,
                                "message": "MultiQC figure of the selected version is being prepared."
                                if pinned_differs
                                else "MultiQC figure of the selected dataset is being prepared.",
                            },
                        )
                    if dc_id and cache.get(rebuild_lock_key) is None:
                        from depictio.api.celery_app import enqueue_multiqc_prerender_once
                        from depictio.api.v1.db import multiqc_prerender_collection

                        try:
                            # The task refuses to act on precisely the state
                            # this branch has just established. It returns
                            # ``already_ready`` when the ledger says ready and
                            # the report hash is unchanged, and binding a new
                            # component to an existing report does not move
                            # that hash — so enqueueing on its own does nothing
                            # at all, while the 202 below sends the viewer
                            # polling for the full five minutes against a build
                            # nobody started. Mark the ledger stale first, the
                            # same way an upload does, so the task rebuilds
                            # what we have just proved is missing.
                            if enqueue_multiqc_prerender_once(
                                str(dc_id),
                                cache=cache,
                                before_enqueue=lambda: multiqc_prerender_collection.update_one(
                                    {"dc_id": str(dc_id)}, {"$set": {"status": "pending"}}
                                ),
                            ):
                                logger.info(
                                    f"render_multiqc cid={component_id} dc={dc_id}: "
                                    f"ready-but-missing figure → re-enqueued "
                                    f"build_multiqc_prerender({dc_id})"
                                )
                        except Exception as exc:
                            logger.warning(
                                f"render_multiqc: failed to re-enqueue build task "
                                f"for dc={dc_id}: {exc}"
                            )
                    return JSONResponse(
                        status_code=202,
                        content={
                            "status": "preparing",
                            "dc_id": str(dc_id) if dc_id else None,
                            "component_id": component_id,
                            "message": "MultiQC figure is being prepared.",
                        },
                    )

            if isinstance(fig_dict, dict) and "layout" in fig_dict:
                fig_dict["layout"].setdefault("uirevision", "persistent")

            if filter_applied:
                from depictio.api.v1.services.multiqc.patching import (
                    patch_multiqc_figures,
                )

                t4 = _time.perf_counter()
                patched = patch_multiqc_figures([fig_dict], selected_samples)
                timings["patch_filter_ms"] = (_time.perf_counter() - t4) * 1000
                if patched:
                    fig_dict = patched[0]
                    if isinstance(fig_dict, dict):
                        fig_dict.setdefault("layout", {})
                        fig_dict["layout"]["_depictio_filter_applied"] = True

            try:
                t5 = _time.perf_counter()
                cache.set(filter_aware_key, fig_dict, ttl=MULTIQC_CACHE_TTL_SECONDS)
                timings["cache_set_ms"] = (_time.perf_counter() - t5) * 1000
            except Exception as cache_err:
                logger.warning(f"render_multiqc: cache.set failed: {cache_err}")

        timings["total_ms"] = (_time.perf_counter() - t0) * 1000
        timings_str = " ".join(f"{k}={v:.1f}" for k, v in timings.items())
        logger.info(
            f"TIMING render_multiqc cid={component_id} hit={hit_kind} "
            f"filter={'y' if filter_applied else 'n'} {timings_str}"
        )

        return {
            "figure": fig_dict,
            "metadata": {
                "module": selected_module,
                "plot": selected_plot,
                "dataset_id": selected_dataset,
                "filter_applied": filter_applied,
                "selected_sample_count": (
                    len(selected_samples) if selected_samples is not None else None
                ),
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"render_multiqc: build failed for {component_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"MultiQC render failed: {e}")


@dashboards_endpoint_router.post("/render_multiqc_general_stats/{dashboard_id}/{component_id}")
def render_multiqc_general_stats_endpoint(
    dashboard_id: PyObjectId,
    component_id: str,
    request: dict,
    current_user: User = Depends(get_user_or_anonymous),
):
    """JSON-safe payload for the React MultiQC General Statistics renderer.

    Wraps ``build_general_stats_payload()`` (the JSON-safe sibling of
    ``build_general_stats_content()``). Resolves ``s3_locations`` the same way
    the regular ``render_multiqc`` endpoint does, then converts the first
    location into a local parquet path via ``_get_local_path_for_s3`` (matching
    the Dash dispatcher in ``multiqc_component/callbacks/core.py``). Reuses the
    same Redis cache key shape so warm Dash sessions also warm the React route.
    """
    import hashlib

    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")

    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")

    # A past version's module and plot when the body names one, and the set of
    # reports it held when the body pins the data.
    component = _render_component(dashboard_data, component_id, "multiqc", request, label="MultiQC")
    pins = _data_pins(request, dashboard_data)

    s3_locations = component.get("s3_locations") or []
    dc_id = component.get("dc_id") or component.get("data_collection_id")

    # Prefer live MongoDB resolution (same fix as render_multiqc): the
    # component's stored snapshot goes stale after append/replace and would
    # otherwise feed a stale path into the GS payload cache key. Fall back
    # to the snapshot only if the live lookup returns empty (covers
    # YAML-imported example dashboards without per-report rows in
    # multiqc_collection).
    if dc_id:
        from depictio.api.v1.services.multiqc.dc_lookup import fetch_s3_locations_from_dc

        live_locations = fetch_s3_locations_from_dc(str(dc_id), str(project_id))
        if live_locations:
            s3_locations = live_locations

    pinned = _pinned_multiqc_locations(pins, dc_id, project_id)
    if pinned is not None:
        s3_locations = pinned[0]

    if not s3_locations:
        raise HTTPException(
            status_code=400,
            detail=(
                f"MultiQC component is missing s3_locations (dc_id={dc_id!s}); "
                f"both stored_metadata and DC config lookup returned empty."
            ),
        )

    show_hidden = bool(request.get("show_hidden", True))
    filters = request.get("filters") or []

    selected_samples = _resolve_multiqc_sample_filter(dashboard_data, component, filters)

    # The violin figure built by `_create_violin_plot` uses the `mantine_light`
    # / `mantine_dark` Plotly templates. Register them on cold workers — same
    # guard the regular `render_multiqc_endpoint` uses just above.
    import plotly.io as pio

    if "mantine_light" not in pio.templates or "mantine_dark" not in pio.templates:
        from depictio.api.v1.services.figure.mantine_templates import ensure_mantine_templates

        ensure_mantine_templates()

    import time as _time

    _t0 = _time.perf_counter()
    timings: dict[str, float] = {}

    try:
        from depictio.api.cache import get_cache
        from depictio.api.v1.services.multiqc.figures import (
            MULTIQC_CACHE_TTL_SECONDS,
            _get_local_path_for_s3,
        )
        from depictio.api.v1.services.multiqc.general_stats_payload import (
            build_general_stats_payload,
        )
        from depictio.api.v1.services.multiqc.paths import (
            normalize_multiqc_paths,
        )

        normalized = normalize_multiqc_paths(s3_locations)

        # React-side cache key — distinct from Dash's `multiqc:gs:` so the two
        # callers don't trample each other's payload shape. Filter signature is
        # part of the key so each filter combination caches independently.
        # Mtime stat removed — same rationale as the figure cache: it fired a
        # filesystem stat on every request (even cache hits) and any S3-cache
        # refresh cold-evicted the payload. TTL handles invalidation.
        # ``None`` = unfiltered; ``[]`` = filters matched no sample (empty
        # table) — distinct cache signatures so the two never share an entry.
        if selected_samples is None:
            filter_sig = "all"
        elif selected_samples:
            filter_sig = "|".join(sorted(selected_samples))
        else:
            filter_sig = "__no_match__"
        # Cover the FULL sorted s3_locations set in the key, not just
        # `raw_path` (= s3_locations[0]). Append-only mutations can leave
        # `[0]` pointing at the same parquet → key wouldn't change → stale
        # payload returned even after the figure cache (which keys on the
        # full sorted list) correctly invalidates. Same shape as
        # `_generate_figure_cache_key`.
        all_paths = "|".join(sorted(s3_locations))
        cache_key_str = f"{all_paths}::{filter_sig}::general_stats_payload"
        if pinned is not None:
            cache_key_str += f"::pin={report_set_digest(pins.reports_for_dc(str(dc_id)) or [])}"
        # Embed `dc=<id>` literally so the same `cache.delete_pattern(f"dc={dc_id}")`
        # invalidation that the figure cache uses also drops every GS payload
        # variant (theme/filter) for this DC after append/replace/clear.
        cache_key = (
            f"multiqc:gs_payload:dc={str(dc_id) if dc_id else 'none'}:"
            f"{hashlib.sha256(cache_key_str.encode()).hexdigest()[:16]}"
        )

        cache = get_cache()
        _t_get0 = _time.perf_counter()
        cached = cache.get(cache_key)
        timings["cache_get_ms"] = (_time.perf_counter() - _t_get0) * 1000
        cache_hit = cached is not None
        if cached is not None:
            timings["total_ms"] = (_time.perf_counter() - _t0) * 1000
            timings_str = " ".join(f"{k}={v:.1f}" for k, v in timings.items())
            logger.info(
                f"TIMING render_gs cid={component_id} hit=True "
                f"filter={'y' if selected_samples else 'n'} {timings_str}"
            )
            return cached

        _t_build0 = _time.perf_counter()
        # Pass every parquet, not just `raw_path`, so the GS table aggregates
        # samples across all reports in the DC. `_get_local_path_for_s3`
        # short-circuits on already-cached files, so the per-call cost is
        # cheap once the local cache is warm.
        parquet_paths = [_get_local_path_for_s3(p) for p in normalized]
        payload = build_general_stats_payload(
            parquet_path=parquet_paths,
            show_hidden=show_hidden,
            selected_samples=selected_samples,
        )
        timings["build_payload_ms"] = (_time.perf_counter() - _t_build0) * 1000
        if selected_samples is not None:
            payload["filter_applied"] = True
            payload["selected_sample_count"] = len(selected_samples)

        try:
            _t_set0 = _time.perf_counter()
            cache.set(cache_key, payload, ttl=MULTIQC_CACHE_TTL_SECONDS)
            timings["cache_set_ms"] = (_time.perf_counter() - _t_set0) * 1000
        except Exception as cache_err:
            logger.warning(f"render_multiqc_general_stats: cache.set failed: {cache_err}")

        timings["total_ms"] = (_time.perf_counter() - _t0) * 1000
        timings_str = " ".join(f"{k}={v:.1f}" for k, v in timings.items())
        logger.info(
            f"TIMING render_gs cid={component_id} hit={cache_hit} "
            f"filter={'y' if selected_samples else 'n'} {timings_str}"
        )

        return payload
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            f"render_multiqc_general_stats: build failed for {component_id}: {e}",
            exc_info=True,
        )
        raise HTTPException(status_code=500, detail=f"MultiQC general_stats render failed: {e}")


# ============================================================================
# YAML Import Endpoint (CLI support)
# ============================================================================


def _resolve_workflow_tags(component: dict, project_id: PyObjectId | None = None) -> None:
    """Resolve workflow and data collection tags to MongoDB IDs.

    Searches the target project (or all projects as fallback) for matching
    workflows and data collections, updating the component dict in place
    with wf_id, dc_id, and dc_config.

    Args:
        component: Component dict to update in place.
        project_id: Target project ID. When provided, only searches this project
            (prevents resolving to the wrong project's DC IDs).
    """
    wf_tag = component.get("workflow_tag")
    dc_tag = component.get("data_collection_tag")

    if not wf_tag or component.get("wf_id"):
        return

    # Parse engine/name format (e.g., "python/iris_workflow")
    wf_name = wf_tag.split("/", 1)[1] if "/" in wf_tag else wf_tag

    # Search target project first, fall back to all projects
    if project_id:
        projects = [projects_collection.find_one({"_id": ObjectId(project_id)})]
        projects = [p for p in projects if p]
    else:
        projects = list(projects_collection.find())

    for proj in projects:
        for wf in proj.get("workflows", []):
            if wf.get("name") != wf_name and wf.get("workflow_tag") != wf_name:
                continue

            component["wf_id"] = wf["_id"]
            engine = wf.get("engine", {}).get("name", "unknown")
            component["wf_tag"] = f"{engine}/{wf.get('name', wf_name)}"

            # Resolve data collection within this workflow
            if dc_tag and not component.get("dc_id"):
                for dc in wf.get("data_collections", []):
                    if dc.get("data_collection_tag") == dc_tag:
                        component["dc_id"] = dc["_id"]
                        component["dc_config"] = {
                            "_id": dc["_id"],
                            "type": dc.get("type"),
                            "metatype": dc.get("metatype"),
                            "description": dc.get("description"),
                            "data_collection_tag": dc.get("data_collection_tag"),
                            "dc_specific_properties": dc.get("dc_specific_properties"),
                        }
                        break

            # Resolve geojson_dc_tag to geojson_dc_id (for choropleth map components)
            geojson_dc_tag = component.get("geojson_dc_tag")
            if geojson_dc_tag and not component.get("geojson_dc_id"):
                for dc in wf.get("data_collections", []):
                    if dc.get("data_collection_tag") == geojson_dc_tag:
                        component["geojson_dc_id"] = str(dc["_id"])
                        logger.debug(
                            f"Resolved geojson_dc_tag '{geojson_dc_tag}' "
                            f"to geojson_dc_id {dc['_id']}"
                        )
                        break

            # Advanced-viz configs may bind EXTRA data collections by tag
            # (e.g. the phylogenetic viz's `tree_dc_tag` / `metadata_dc_tag`).
            # Template dashboards cannot know a fresh project's ObjectIds, so
            # any `<base>_dc_tag` in the config overwrites the corresponding
            # `<base>_dc_id` / `<base>_wf_id` with ids resolved in this
            # workflow — the ids shipped in the YAML are seed-era leftovers.
            config = component.get("config")
            if isinstance(config, dict):
                for key in [k for k in config if k.endswith("_dc_tag")]:
                    extra_tag = config.get(key)
                    if not extra_tag:
                        continue
                    base = key[: -len("_dc_tag")]
                    resolved = next(
                        (
                            dc
                            for dc in wf.get("data_collections", [])
                            if dc.get("data_collection_tag") == extra_tag
                        ),
                        None,
                    )
                    if resolved is not None:
                        config[f"{base}_dc_id"] = str(resolved["_id"])
                        config[f"{base}_wf_id"] = str(wf["_id"])
                        logger.debug(
                            f"Resolved config {key}='{extra_tag}' to {base}_dc_id {resolved['_id']}"
                        )
                    else:
                        # A named DC this project never materialised (an
                        # optional DC skipped at ingest). Stale seed ids would
                        # silently fetch ANOTHER project's data — an explicit
                        # missing binding is the honest failure mode.
                        config[f"{base}_dc_id"] = None
                        config[f"{base}_wf_id"] = None
                        logger.info(
                            f"Config {key}='{extra_tag}' not found in workflow "
                            f"'{wf.get('name')}' — cleared {base}_dc_id/{base}_wf_id"
                        )

            return


def _resolve_text_value_tags(component: dict, project_id: PyObjectId | None) -> None:
    """Resolve a text tile's live values' `dc` tags to `dc_id` / `wf_id`, in place.

    A value is looked for in the tile's own `workflow_tag` workflow first, if it
    names one, then in every workflow of the project. A tag found nowhere gets
    `dc_id: None`: the value computes to null, and `_prune_unresolved_text_values`
    takes out the lines that cite it.
    """
    values = component.get("values")
    if component.get("component_type") != "text" or not isinstance(values, dict) or not values:
        return
    project = (
        projects_collection.find_one({"_id": ObjectId(project_id)}, {"workflows": 1})
        if project_id
        else None
    )
    workflows = (project or {}).get("workflows") or []
    wf_tag = component.get("workflow_tag") or ""
    wf_name = wf_tag.split("/", 1)[1] if "/" in wf_tag else wf_tag
    own = [w for w in workflows if wf_name and wf_name in (w.get("name"), w.get("workflow_tag"))]
    ordered = own + [w for w in workflows if w not in own]
    for name, spec in values.items():
        if not isinstance(spec, dict) or spec.get("dc_id"):
            continue
        found = next(
            (
                (wf, dc)
                for wf in ordered
                for dc in wf.get("data_collections", [])
                if dc.get("data_collection_tag") == spec.get("dc")
            ),
            None,
        )
        spec["wf_id"] = str(found[0]["_id"]) if found else None
        spec["dc_id"] = str(found[1]["_id"]) if found else None
        if not found:
            logger.info(
                f"Text value '{name}' (index '{component.get('index')}'): data collection "
                f"'{spec.get('dc')}' not in this project"
            )


# A markdown list item, and the lines that only structure a body (a heading, a
# rule): what is left of a text tile once its cited values are gone.
_LIST_ITEM_LINE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_STRUCTURE_LINE = re.compile(r"^\s*(?:#{1,6}(?:\s|$)|(?:[-*_]\s*){3,}$)")


_FILTER_COLUMN = re.compile(r"""col\(\s*['"]([^'"]+)['"]\s*\)""")


def _text_value_lacks_column(spec: dict) -> bool:
    """Whether a text value reads a column its collection does not carry.

    The columns read are the value's own and those its `filter_expr` names with
    `col('...')`. Compared with the schema recorded at ingest; a collection whose
    schema is unknown never counts as lacking one (``None`` is "could not tell").
    """
    dc_id = spec.get("dc_id")
    if not dc_id:
        return False
    names = _dc_column_names(str(dc_id))
    if names is None:
        return False
    wanted = {spec.get("column")} | set(_FILTER_COLUMN.findall(spec.get("filter_expr") or ""))
    return any(c and c not in names for c in wanted)


def _prune_unresolved_text_values(component: dict, dc_meta: dict[str, dict]) -> bool:
    """Take out a text tile's list items citing a value this run cannot compute.

    A value cannot be computed when its `dc` did not resolve, names an
    optional collection left unpopulated (the rule `_component_has_data`
    applies to a card), or reads a column the collection does not carry (an
    optional sheet column the run left out). Each list item citing one, its continuation lines
    included, is removed; values no longer cited anywhere leave `values`, so an
    export stays valid. Lines that are not list items are kept, and print a
    dash for the value.

    Returns False when the tile has nothing left to say (only headings, rules
    or blank lines) after a removal, so the caller drops it.
    """
    values = component.get("values")
    if component.get("component_type") != "text" or not isinstance(values, dict) or not values:
        return True
    unresolved: set[str] = set()
    for name, spec in values.items():
        if not isinstance(spec, dict):
            continue
        probe = {"data_collection_tag": spec.get("dc"), "dc_id": spec.get("dc_id")}
        if not _component_has_data(probe, dc_meta) or _text_value_lacks_column(spec):
            spec["dc_id"] = spec["wf_id"] = None
            unresolved.add(name)
    if not unresolved:
        return True

    # Group the body into blocks: a list item with its indented continuation
    # lines, or a single other line.
    blocks: list[list[str]] = []
    for line in (component.get("body") or "").split("\n"):
        continuation = (
            blocks
            and _LIST_ITEM_LINE.match(blocks[-1][0])
            and line.strip()
            and line[:1].isspace()
            and not _LIST_ITEM_LINE.match(line)
        )
        if continuation:
            blocks[-1].append(line)
        else:
            blocks.append([line])
    kept_blocks = [
        block
        for block in blocks
        if not (_LIST_ITEM_LINE.match(block[0]) and unresolved & set(text_placeholders(*block)))
    ]
    if len(kept_blocks) == len(blocks):
        return True

    lines = [line for block in kept_blocks for line in block]
    component["body"] = "\n".join(lines)
    cited = set(text_placeholders(component.get("title"), component["body"]))
    component["values"] = {n: s for n, s in values.items() if n in cited} or None
    logger.info(
        f"Text tile '{component.get('index')}': removed {len(blocks) - len(kept_blocks)} "
        f"line(s) citing {sorted(unresolved)}, absent from this run"
    )
    return any(line.strip() and not _STRUCTURE_LINE.match(line) for line in lines)


def _project_dc_properties(dc_id: Any, project_id: PyObjectId | None) -> dict:
    """The `dc_specific_properties` a project stores for one of its data collections.

    They live under the DC's `config`, which `_resolve_workflow_tags` does not copy
    into the component's `dc_config`.
    """
    if not dc_id or not project_id:
        return {}
    project = projects_collection.find_one({"_id": ObjectId(project_id)})
    for wf in (project or {}).get("workflows", []):
        for dc in wf.get("data_collections", []):
            if str(dc.get("_id")) == str(dc_id):
                return (dc.get("config") or {}).get("dc_specific_properties") or {}
    return {}


def _regenerate_component_fields(component: dict, project_id: PyObjectId | None = None) -> None:
    """Regenerate component fields from dc_config after tag resolution.

    For Image components: Regenerate s3_base_folder from dc_config, else from the
    data collection in the project. An export leaves it out, so without this an
    exported image dashboard came back without a folder to load its images from.
    For MultiQC components: Additional regeneration handled in MultiQC models.
    """
    comp_type = component.get("component_type", "")

    # Image component: Regenerate s3_base_folder from DC config if not present
    if comp_type == "image" and not component.get("s3_base_folder"):
        # Either key can be present and None: `_resolve_workflow_tags` copies a
        # top-level `dc_specific_properties` that a project's DCs do not have.
        dc_config = component.get("dc_config") or {}
        dc_specific_props = dc_config.get("dc_specific_properties") or _project_dc_properties(
            component.get("dc_id"), project_id
        )
        s3_base_folder = dc_specific_props.get("s3_base_folder")
        if s3_base_folder:
            component["s3_base_folder"] = s3_base_folder
            logger.debug(
                f"Regenerated s3_base_folder for image component from DC config: {s3_base_folder}"
            )


def _tag_derived_indices(lite: Any) -> set[str]:
    """Ids on this dashboard that a re-import of the same YAML gives again.

    Every tagged component's: the id its tag derives within the tab's scope
    (``DashboardDataLite.tag_scope``), or the ``index`` the YAML states, which an
    export writes whenever the tag would not derive it. Read off the lite
    components rather than the built document, because ``tag`` is not
    persisted. Untagged components are left out; their ids are random anyway.
    """
    scope = getattr(lite, "tag_scope", None)
    keep: set[str] = set()
    for component in getattr(lite, "components", None) or []:
        data = component if isinstance(component, dict) else component.model_dump()
        tag = data.get("tag")
        if tag:
            keep.add(str(data.get("index") or index_from_tag(str(tag), scope)))
    return keep


def _regenerate_component_indices(
    dashboard_dict: dict, *, keep_indices: set[str] | None = None
) -> None:
    """Give imported components fresh ids, except where identity is meant to persist.

    Two kinds of index are deliberately left alone:

    * **Semantic** (e.g. ``multiqc-sampling-date``) — hand-written, referenced
      elsewhere, and never a UUID.
    * **Tag-derived** — listed in ``keep_indices`` by the caller, which still
      holds the lite components and so knows which ids came from a ``tag``.
      Regenerating these is what made a re-imported dashboard a set of
      brand-new components: every feature that follows one through time
      (version history, single-component restore, comparing a chart against its
      former self) matches on ``index`` across snapshots, so fresh ids leave
      all of them unable to match anything. The failure is silent — the
      component-history modal reports "did not exist in that version" for a
      component that plainly did.

      Passed in rather than recomputed here because ``tag`` is deliberately not
      persisted onto ``stored_metadata``; adding it just to re-derive the id
      would put the same fact in two places, free to disagree.

    Everything else is regenerated as before, so two imports of an untagged
    dashboard stay independent rather than colliding.
    """
    if "stored_metadata" not in dashboard_dict:
        return

    layout_keys = ["left_panel_layout_data", "right_panel_layout_data", "stored_layout_data"]
    renamed: dict[str, str] = {}

    for component in dashboard_dict["stored_metadata"]:
        old_index = component.get("index", "")
        # Keep semantic indexes (e.g. "multiqc-sampling-date"); only replace UUID-like ones
        is_uuid_like = isinstance(old_index, str) and (
            old_index.count("-") >= 4 or len(old_index) > 30
        )
        if not is_uuid_like:
            continue

        # The author asked for this id by naming the component. Honouring it is
        # the whole point of deriving it.
        if keep_indices and old_index in keep_indices:
            continue

        new_index = str(uuid.uuid4())
        component["index"] = new_index
        renamed[old_index] = new_index

        for layout_key in layout_keys:
            for layout_item in dashboard_dict.get(layout_key, []):
                if layout_item.get("i") == f"box-{old_index}":
                    layout_item["i"] = f"box-{new_index}"

    # A record card's `linked_component` holds its source's index (see
    # `DashboardDataLite.to_full`), so it has to follow the source's new one.
    for component in dashboard_dict["stored_metadata"]:
        config = component.get("config")
        if isinstance(config, dict) and config.get("linked_component") in renamed:
            config["linked_component"] = renamed[config["linked_component"]]


# Component types that carry a visualisation — a tab needs at least one of these
# to be worth showing. Interactive filters and text/headers don't count on their own.
_DATA_COMPONENT_TYPES = {"figure", "card", "table", "multiqc", "advanced_viz"}

# Main-grid width (matches the React viewer's react-grid-layout cols=8).
_GRID_COLS = 8

# MultiQC sections that are assembled by MultiQC rather than produced by a module,
# so they are NOT listed in a report's stored `modules` array. The module-presence
# check cannot speak for them; `metadata.has_general_stats` does (see
# `_parsed_multiqc_report`).
_MULTIQC_SYNTHETIC_MODULES = {"general_stats"}


def _parsed_multiqc_report(
    dc_id: PyObjectId | None,
) -> tuple[set[str] | None, dict[str, set[str]] | None, bool]:
    """Modules, per-module plot names and general-stats presence for a MultiQC DC.

    Returns ``(modules, plots, general_stats)`` where ``plots`` maps each module
    to the set of renderable plot/section names that ingestion recorded. The
    first two are ``None`` when no record exists, so callers keep module/plot
    -pinned components rather than hiding them on missing metadata (a genuine
    gap still surfaces). ``general_stats`` says whether a General Stats tile can
    render, and is True on an unknown or missing record for the same reason.
    """
    if not dc_id:
        return None, None, True
    from depictio.api.v1.db import multiqc_collection

    docs = list(
        multiqc_collection.find({"data_collection_id": {"$in": [ObjectId(str(dc_id)), str(dc_id)]}})
    )
    if not docs:
        return None, None, True
    md = docs[0].get("metadata") or {}
    modules = md.get("modules")
    plots: dict[str, set[str]] = {}
    for mod, items in (md.get("plots") or {}).items():
        names: set[str] = set()
        for item in items or []:
            if isinstance(item, str):
                names.add(item)
            elif isinstance(item, dict):
                names.update(item.keys())
        plots[mod] = names
    general_stats = general_stats_available(
        (doc.get("metadata") or {}).get("has_general_stats") for doc in docs
    )
    return (set(modules) if modules else None), (plots or None), general_stats


def _build_dc_meta(project_id: PyObjectId | None) -> dict[str, dict]:
    """Map data_collection_tag -> {type, optional[, mqc_modules]} for the project."""
    meta: dict[str, dict] = {}
    if not project_id:
        return meta
    proj = projects_collection.find_one({"_id": ObjectId(project_id)})
    if not proj:
        return meta
    for wf in proj.get("workflows", []):
        for dc in wf.get("data_collections", []):
            tag = dc.get("data_collection_tag")
            if not tag:
                continue
            entry = {
                "type": dc.get("config", {}).get("type"),
                "metatype": dc.get("config", {}).get("metatype"),
                "optional": dc.get("optional", False),
                "ingesting": tag in _dc_tags_being_ingested.get(),
            }
            # MultiQC DCs: record which modules + plots actually parsed at
            # ingestion so module/plot-pinned components for absent modules or
            # absent plots can be hidden below.
            if (entry["type"] or "").lower() == "multiqc":
                mods, plots, general_stats = _parsed_multiqc_report(dc.get("_id") or dc.get("id"))
                entry["mqc_modules"] = mods
                entry["mqc_plots"] = plots
                entry["mqc_general_stats"] = general_stats
            meta[tag] = entry
    # A join's result is a collection of the project too, tagged `joined_<name>`. It is
    # only registered once the join has run (after the reference dashboards are seeded,
    # or whenever the CLI runs it), yet the project already declares it: a tile reading
    # it is waiting for data, not bound to a collection that does not exist.
    from depictio.api.v1.endpoints.joins_endpoints.service import JOINED_TAG_PREFIX

    for join in proj.get("joins") or []:
        if join.get("name"):
            meta.setdefault(
                f"{JOINED_TAG_PREFIX}{join['name']}",
                {"type": "table", "metatype": "aggregate", "optional": False, "ingesting": False},
            )
    return meta


def _component_has_data(
    component: dict, dc_meta: dict[str, dict], *, require_dc_id: bool = True
) -> bool:
    """Whether a component's data collection is present in the project and populated.

    Self-adapting-dashboard gating (hide only *authorized* gaps):
      - No data_collection_tag (text/header) -> always kept.
      - DC tag did not resolve (dc_id unset) -> DC was removed by template
        conditionals / optional-file pruning -> absent -> DROP.
      - DC tag absent from the project's collections (while the project does list
        some) -> the collection was never created, e.g. a seed dashboard whose
        recipe collection was dropped for lack of data -> DROP. A DC the project
        does hold, non-optional, is never hidden here. An empty `dc_meta` (project
        unknown or without collections) says nothing, so nothing is dropped.
      - DC present but declared `optional` AND delta-backed (a Table, or the manifest
        of a genomic-tracks DC, which the genome-browser tile reads) AND has no
        deltatables record (processing skipped it, no data) AND not queued for
        ingestion (see `dcs_being_ingested`) -> DROP.
      - Otherwise KEEP. In particular a NON-optional DC is always kept so a genuine
        gap renders a visible error instead of being silently hidden, and
        MultiQC / phylogeny DCs (which don't register a delta table) are kept.
    """
    dc_tag = component.get("data_collection_tag")
    if not dc_tag:
        return True
    if require_dc_id and not component.get("dc_id"):
        return False
    if dc_meta and dc_tag not in dc_meta:
        return False

    info = dc_meta.get(dc_tag, {})

    # MultiQC module/plot-pinned components: hide when the pinned module is absent
    # from the run's actually-parsed report (e.g. `ivar_variants` on a run that
    # called no iVar variants), OR the module is present but the pinned plot/section
    # produced no renderable plot for this run (e.g. nanopore's `snpeff` module
    # exists but has no "Variant Effects by Impact" plot — it would otherwise error
    # at render). Mirrors DC/tab pruning. An unknown module/plot set (no ingestion
    # record) keeps the component so a genuine gap still shows.
    if component.get("component_type") == "multiqc":
        module = component.get("selected_module")
        # `general_stats` is assembled by MultiQC from every module that ran, so it
        # is in neither `mqc_modules` nor `mqc_plots` and the module check cannot
        # speak for it. Ingestion records whether the parquet carries the table
        # instead: a report written without it (a run whose `multiqc_config` drops
        # it) gets the tile pruned rather than a render-time error in its place.
        if module in _MULTIQC_SYNTHETIC_MODULES:
            return bool(info.get("mqc_general_stats", True))
        if not module:
            return True
        modules = info.get("mqc_modules")
        if modules is not None and module not in modules:
            return False
        plot = component.get("selected_plot")
        module_plots = (info.get("mqc_plots") or {}).get(module)
        if plot and module_plots is not None and plot not in module_plots:
            return False
        return True

    # Stored config.type is normalised lower-case (e.g. "table"); MultiQC/phylogeny
    # types don't register delta tables, so only delta-backed DCs (tables and
    # genomic-track manifests) are checked.
    if not info.get("optional") or (info.get("type") or "").lower() not in _DELTA_BACKED_DC_TYPES:
        return True
    if info.get("ingesting"):
        return True

    from depictio.api.v1.db import deltatables_collection

    return (
        deltatables_collection.find_one({"data_collection_id": ObjectId(component["dc_id"])})
        is not None
    )


def _recompact_main_grid(
    items: list[dict],
    sections_by_box: dict[str, str | None] | None = None,
    touched: set[str | None] | None = None,
) -> list[dict]:
    """Re-pack main-grid layout items after components were dropped.

    Dropping a component leaves a hole in the grid: react-grid-layout's vertical
    compaction closes *vertical* gaps but never widens a survivor or fills the
    *horizontal* gap, so a w:4 card whose row-mate was removed sits alone on a
    half-empty row. This re-flows the survivors deterministically:

      1. walk items in reading order (top-to-bottom, left-to-right),
      2. shelf-pack them left-to-right into the ``_GRID_COLS``-wide grid,
         preserving each item's width/height — so two survivors that no longer
         have a partner pack onto one row instead of each sitting alone,
      3. widen any row whose sole occupant is narrower than the full grid so no
         half-width card is ever left alone on a row.

    Only ``x``/``y``/``w``/``h`` are rewritten; every other key (``i``,
    ``static``, ``resizeHandles``, …) is preserved.

    ``sections_by_box`` maps ``box-<index>`` to the component's ``section``. When
    given, each section is packed on its own and the results are stacked in the
    order the sections first appear — the grid draws one sub-grid per section, so
    packing across a boundary would slide a component under the wrong header.
    Omitting it packs everything as one grid, which is what a dashboard with no
    sections gets.

    ``touched`` names the sections that lost a component. When given, only those
    are re-packed; every other section keeps its authored layout and only moves
    down or up to stay stacked. A section nothing was removed from has no hole to
    close, and re-packing it would undo its author's rows.

    Items on the exact same slot (same x, y, w and h) are route alternates: a
    template binds them to data collections of which one run keeps one. They are
    packed as one tile, so a slot whose alternates have not all been removed yet
    still takes one place in the row, not one row per alternate.
    """
    if not items:
        return items

    if sections_by_box:
        buckets: dict[str | None, list[dict]] = {}
        for item in sorted(items, key=lambda it: (it.get("y", 0), it.get("x", 0))):
            buckets.setdefault(sections_by_box.get(item.get("i", "")), []).append(item)
        out: list[dict] = []
        y_offset = 0
        for name, bucket in buckets.items():
            if touched is None or name in touched:
                packed = _recompact_main_grid(bucket)
            else:
                top = min(int(item.get("y", 0)) for item in bucket)
                packed = [{**item, "y": int(item.get("y", 0)) - top} for item in bucket]
            bottom = 0
            for item in packed:
                out.append({**item, "y": item["y"] + y_offset})
                bottom = max(bottom, item["y"] + int(item.get("h", 1)))
            y_offset += bottom
        return out

    # One entry per slot, in reading order; alternates ride with the first.
    slots: dict[tuple, list[dict]] = {}
    for item in sorted(items, key=lambda it: (it.get("y", 0), it.get("x", 0))):
        slot = (item.get("x", 0), item.get("y", 0), item.get("w", 1), item.get("h", 1))
        slots.setdefault(slot, []).append(item)

    rows: list[list[list[dict]]] = []
    current: list[list[dict]] = []
    current_w = 0
    for group in slots.values():
        w = max(1, min(int(group[0].get("w", 1)), _GRID_COLS))
        if current and current_w + w > _GRID_COLS:
            rows.append(current)
            current, current_w = [], 0
        current.append(group)
        current_w += w
    if current:
        rows.append(current)

    repacked: list[dict] = []
    y = 0
    for row in rows:
        # A lone sub-full-width occupant would leave a half-empty row — widen it.
        widen = len(row) == 1
        x = 0
        row_h = 0
        for group in row:
            w = _GRID_COLS if widen else max(1, min(int(group[0].get("w", 1)), _GRID_COLS))
            h = max(1, int(group[0].get("h", 1)))
            for item in group:
                repacked.append({**item, "x": x, "y": y, "w": w, "h": h})
            x += w
            row_h = max(row_h, h)
        y += row_h
    return repacked


def _section_key(component: dict) -> tuple[str, str] | None:
    """``(kind, name)`` identifying the section a component renders in, or None.

    Same membership rule as the viewer's `isFilterMember` (see
    `get_cross_tab_components`): interactive components live in the left panel's
    filter sections, everything else in the main grid's sections. A section name
    is only unique within its kind, so a "QC" filter section and a "QC" grid
    section are two different sections that happen to share a name.
    """
    name = component.get("section")
    if not name:
        return None
    return ("filter" if component.get("component_type") == "interactive" else "grid", name)


def _data_bound_sections(components: list[dict]) -> set[tuple[str, str]]:
    """Section keys holding at least one component bound to a data collection.

    A highlight counts too: it draws a figure of another tab, so it carries no
    collection of its own, but it is not a header either. Without it, a section
    whose one bound tile the run cannot back (a somatic genome view on a
    germline-only run) is dropped whole, and the highlights that could still
    draw go with it. `_prune_family_highlights` removes the ones whose source
    is gone.
    """
    keys: set[tuple[str, str]] = set()
    for component in components:
        if (
            not component.get("data_collection_tag")
            and component.get("component_type") != "highlight"
        ):
            continue
        key = _section_key(component)
        if key is not None:
            keys.add(key)
    return keys


def _filter_unresolved_components(
    dashboard_dict: dict, project_id: PyObjectId | None = None, *, require_dc_id: bool = True
) -> None:
    """Drop components whose DC is absent or (optional &) unpopulated; prune their layout.

    Implements self-adapting dashboards: a run that produced a subset of outputs
    renders only the components it can back with data. Gated by `_component_has_data`
    so it never hides a missing *non-optional* DC (that still surfaces loudly).

    A section that loses *every* data-bound member is then dropped whole, since
    what survives it is an empty shell: its text header (headers carry no
    `data_collection_tag`, so `_component_has_data` always keeps them) or, for a
    filter section, nothing at all.

    A text tile's live values follow the same rule: the list items citing one
    the run cannot compute go, and the tile with them when nothing else is left
    (see `_prune_unresolved_text_values`).

    After pruning, the main grid (`right_panel_layout_data`) is re-compacted so a
    dropped component never leaves a half-width card alone on a row.

    `require_dc_id=False` stops an unset `dc_id` from counting as an unresolved tag.
    A bundled seed carries tag-only tiles (the conformance project's text tiles) that
    nothing resolves before the viewer does; there the tag alone is judged.
    """
    components = dashboard_dict.get("stored_metadata")
    if not components:
        return
    dc_meta = _build_dc_meta(project_id)
    kept, dropped = [], []
    for component in components:
        if not _prune_unresolved_text_values(component, dc_meta):
            dropped.append(component.get("index"))
            logger.info(
                f"Hiding text tile (index='{component.get('index')}'): every line citing a "
                "live value was removed, nothing else is left"
            )
        elif _component_has_data(component, dc_meta, require_dc_id=require_dc_id):
            kept.append(component)
        else:
            dropped.append(component.get("index"))
            logger.info(
                f"Hiding dashboard component (dc_tag='{component.get('data_collection_tag')}', "
                f"index='{component.get('index')}'): data collection absent or unpopulated"
            )
    if not dropped:
        return

    # Sections orphaned by the pruning above: they *had* data-bound components and
    # now have none, so nothing is left to render under their header (an ampliseq
    # run without SINTAX otherwise ships a "SINTAX classifier" section reduced to
    # its title, plus an empty "SINTAX scope" block in the filter panel). Requiring
    # that a section held data before is what keeps sections that are textual by
    # design (the showcases' "About this showcase") — they never had a bound
    # member, so they are never orphaned.
    orphaned = _data_bound_sections(components) - _data_bound_sections(kept)
    if orphaned:
        survivors = []
        for component in kept:
            if _section_key(component) in orphaned:
                dropped.append(component.get("index"))
                logger.info(
                    f"Hiding dashboard component (section='{component.get('section')}', "
                    f"index='{component.get('index')}'): its section kept no data-bound component"
                )
            else:
                survivors.append(component)
        kept = survivors
        # Drop the section's presentation spec too, so the viewer doesn't render
        # a header for a section that no longer has members.
        for kind, spec_field in (("filter", "filter_sections"), ("grid", "grid_sections")):
            specs = dashboard_dict.get(spec_field)
            if not specs:
                continue
            dashboard_dict[spec_field] = [
                spec for spec in specs if (kind, spec.get("name")) not in orphaned
            ]

    _remove_components(dashboard_dict, kept, dropped)


def _remove_components(dashboard_dict: dict, kept: list[dict], dropped: list[Any]) -> None:
    """Keep only `kept` in a dashboard, drop the layout items of `dropped`, re-pack the grid.

    `dropped` holds the removed components' indices. Every key written is one
    `dashboard_dict` already had, so the dict can be used as a `$set` document.
    """
    dropped_indices = set(dropped)
    removed_sections = {
        c.get("section") or None
        for c in dashboard_dict.get("stored_metadata") or []
        if c.get("index") in dropped_indices
    }
    dashboard_dict["stored_metadata"] = kept
    drop_keys = {f"box-{idx}" for idx in dropped_indices}
    for layout_key in ("left_panel_layout_data", "right_panel_layout_data", "stored_layout_data"):
        if layout_key in dashboard_dict:
            dashboard_dict[layout_key] = [
                item for item in dashboard_dict[layout_key] if item.get("i") not in drop_keys
            ]
    # Re-flow the main grid only (the left rail is a vertical filter stack and the
    # legacy unified `stored_layout_data` mixes filters with content, so neither is
    # safe to horizontally re-pack). Section by section: the grid renders one
    # sub-grid per section, so packing across a section boundary would move a
    # component under a header it doesn't belong to.
    if dashboard_dict.get("right_panel_layout_data"):
        sections_by_box = {f"box-{c.get('index')}": c.get("section") or None for c in kept}
        dashboard_dict["right_panel_layout_data"] = _recompact_main_grid(
            dashboard_dict["right_panel_layout_data"], sections_by_box, removed_sections
        )


# What a highlight can show (mirrors `canHighlight` in highlightTile.ts).
_HIGHLIGHTABLE_TYPES = frozenset({"figure", "advanced_viz"})


def _tab_key(name: Any) -> str:
    """A tab or title as the viewer compares it (`tabLinkKey`): trimmed, lower case,
    runs of whitespace as one space."""
    return " ".join(str(name).split()).lower()


def _tab_keys(doc: dict) -> set[str]:
    """Every name a tab answers to: its sidebar label, its title and its id."""
    label = doc.get("title") if doc.get("parent_dashboard_id") else None
    label = label or doc.get("main_tab_name") or doc.get("title")
    return {_tab_key(n) for n in (label, doc.get("title"), doc.get("dashboard_id")) if n}


def _highlight_source(components: list[dict], ref: Any) -> dict | None:
    """The component a highlight's `source_component` names: by index, else by title
    (case and spacing ignored, a highlightable one first). Mirrors `findHighlightSource`."""
    wanted = str(ref or "").strip()
    if not wanted:
        return None
    by_index = next((c for c in components if str(c.get("index")) == wanted), None)
    if by_index is not None:
        return by_index
    titled = [c for c in components if c.get("title") and _tab_key(c["title"]) == _tab_key(wanted)]
    return next(
        (c for c in titled if c.get("component_type") in _HIGHLIGHTABLE_TYPES),
        titled[0] if titled else None,
    )


def _highlight_is_orphan(highlight: dict, family: list[dict], drop_missing_tabs: bool) -> bool:
    """Whether a highlight would draw nothing: its source tab or component is gone.

    The tab is looked up as the viewer does, by `source_dashboard_id`, else by
    `source_tab` against every name a family tab answers to. A tab found
    nowhere makes the highlight an orphan only under `drop_missing_tabs` (the
    whole family has been imported). A component bound to a data collection
    that did not resolve counts as gone.
    """
    by_id = {str(d.get("dashboard_id")): d for d in family}
    tab = by_id.get(str(highlight.get("source_dashboard_id") or "").strip())
    if tab is None and highlight.get("source_tab"):
        key = _tab_key(highlight["source_tab"])
        tab = next((d for d in family if key in _tab_keys(d)), None)
    if tab is None:
        return drop_missing_tabs
    source = _highlight_source(tab.get("stored_metadata") or [], highlight.get("source_component"))
    if source is None:
        return True
    return bool(source.get("data_collection_tag")) and not source.get("dc_id")


def _prune_family_highlights(
    main_dashboard_id: Any, written_ids: set[str], drop_missing_tabs: bool = True
) -> None:
    """Drop, from the tabs an import just wrote, the highlights whose source is gone.

    Runs once the family is in the database, so a highlight on the main tab can
    be checked against a child tab imported after it: a tab the import pruned
    (its data absent for this run), or a figure pruned on its tab, would
    otherwise leave a tile saying the figure is not found. A single-file import
    passes `drop_missing_tabs=False`, its sibling tabs possibly still to come.
    Each tab that lost a highlight is re-compacted and saved again.
    """
    family = list(
        dashboards_collection.find(
            {
                "$or": [
                    {"dashboard_id": main_dashboard_id},
                    {"parent_dashboard_id": main_dashboard_id},
                ]
            }
        )
    )
    for doc in family:
        if str(doc.get("dashboard_id")) not in written_ids:
            continue
        components = doc.get("stored_metadata") or []
        orphans = [
            c
            for c in components
            if c.get("component_type") == "highlight"
            and _highlight_is_orphan(c, family, drop_missing_tabs)
        ]
        if not orphans:
            continue
        for c in orphans:
            logger.info(
                f"Hiding highlight (index='{c.get('index')}', source_tab='{c.get('source_tab')}', "
                f"source_component='{c.get('source_component')}'): its source was not imported"
            )
        update = {
            key: doc[key]
            for key in (
                "stored_metadata",
                "left_panel_layout_data",
                "right_panel_layout_data",
                "stored_layout_data",
            )
            if key in doc
        }
        _remove_components(
            update, [c for c in components if c not in orphans], [c.get("index") for c in orphans]
        )
        dashboards_collection.update_one({"_id": doc["_id"]}, {"$set": update})
        doc.update(update)


def _category_column_dc(
    column: str, dashboard_dict: dict, project_id: Any, rank_by: str | None = None
) -> str | None:
    """The data collection whose values `category_colors.<column>: auto` colours.

    An interactive component of the dashboard filtering on the column names it
    first, since that is where a reader picks the values. Else the first table
    of the project holding the column, sample sheets and metadata tables before
    the others. With `rank_by` (`auto:<rank_by>`), only a table holding that
    column too will do.
    """

    def holds_rank(dc_id: str) -> bool:
        return rank_by is None or rank_by in (_dc_column_names(dc_id) or set())

    for comp in dashboard_dict.get("stored_metadata") or []:
        if (
            comp.get("component_type") == "interactive"
            and comp.get("column_name") == column
            and comp.get("dc_id")
            and holds_rank(str(comp["dc_id"]))
        ):
            return str(comp["dc_id"])
    if not project_id:
        return None
    project = projects_collection.find_one({"_id": ObjectId(project_id)}, {"workflows": 1})
    preferred_tables: list[str] = []
    other_tables: list[str] = []
    for wf in (project or {}).get("workflows") or []:
        for dc in wf.get("data_collections") or []:
            config = dc.get("config") or {}
            if (config.get("type") or "").lower() != "table" or not dc.get("_id"):
                continue
            tag = (dc.get("data_collection_tag") or "").lower()
            preferred = "metadata" in tag or "samplesheet" in tag
            preferred = preferred or (config.get("metatype") or "").lower() == "metadata"
            (preferred_tables if preferred else other_tables).append(str(dc["_id"]))
    for dc_id in preferred_tables + other_tables:
        if column in (_dc_column_names(dc_id) or set()) and holds_rank(dc_id):
            return dc_id
    return None


def _dc_scan(dc_id: str) -> Any | None:
    """A lazy scan of a data collection's Delta table, or None when none is stored."""
    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import _create_delta_scan

    dt = deltatables_collection.find_one(
        {"data_collection_id": ObjectId(dc_id)}, {"delta_table_location": 1}
    )
    location = (dt or {}).get("delta_table_location")
    return _create_delta_scan(location) if location else None


def _distinct_column_values(dc_id: str, column: str) -> list[str] | None:
    """The distinct non-null values of a table column, as strings; None when unreadable."""
    import polars as pl

    try:
        scan = _dc_scan(dc_id)
        if scan is None:
            return None
        frame = scan.select(pl.col(column).cast(pl.Utf8)).drop_nulls().unique().collect()
    except Exception as exc:
        logger.warning(f"category_colors: reading {column!r} of {dc_id} failed: {exc}")
        return None
    return frame[column].to_list()


def _ranked_column_values(dc_id: str, column: str, rank_by: str) -> list[str] | None:
    """A column's non-empty values, largest summed `rank_by` first; None when unreadable.

    Ties go to the name, so two imports of the same data rank it the same way.
    """
    import polars as pl

    try:
        scan = _dc_scan(dc_id)
        if scan is None:
            return None
        frame = (
            scan.select(pl.col(column).cast(pl.Utf8), pl.col(rank_by).cast(pl.Float64))
            .filter(pl.col(column).is_not_null() & (pl.col(column) != ""))
            .group_by(column)
            .agg(pl.col(rank_by).sum().alias("__weight__"))
            .sort(["__weight__", column], descending=[True, False], nulls_last=True)
            .collect()
        )
    except Exception as exc:
        logger.warning(
            f"category_colors: ranking {column!r} by {rank_by!r} of {dc_id} failed: {exc}"
        )
        return None
    return frame[column].to_list()


def _columns_named_in(node: Any, columns: set[str], found: set[str]) -> set[str]:
    """The `columns` a component's config names anywhere, as a whole string value."""
    if isinstance(node, str):
        if node in columns:
            found.add(node)
    elif isinstance(node, dict):
        for value in node.values():
            _columns_named_in(value, columns, found)
    elif isinstance(node, (list, tuple)):
        for value in node:
            _columns_named_in(value, columns, found)
    return found


def _codisplayed_columns(columns: Iterable[str], components: Iterable[Any]) -> dict[str, set[str]]:
    """For each column, the other columns some component draws beside it.

    A component that names two coloured columns (a composition bar split by
    habitat and stacked by phylum, a sunburst from kingdom to phylum, an UpSet
    with a kingdom strip) shows both palettes at once; two columns no component
    shares never meet, so they may reuse each other's colours.
    """
    wanted = set(columns)
    beside: dict[str, set[str]] = {column: set() for column in wanted}
    for component in components:
        named = _columns_named_in(component, wanted, set())
        for column in named:
            beside[column] |= named - {column}
    return beside


def _resolve_auto_category_colors(
    dashboard_dict: dict,
    project_id: Any,
    previous: dict | None = None,
    components: Iterable[Any] | None = None,
) -> None:
    """Replace `category_colors`' `"*": "auto"` by a colour per value of the data, in place.

    For each column so marked, the values are read from the collection
    `_category_column_dc` finds, and coloured by `assign_category_colors`:
    the template's pins first, `previous` (the column's colours on the dashboard
    this import replaces) next, palette slots for the rest. `auto:<column>`
    hands the slots out largest first, by that column's sum, and stops when they
    run out. Auto columns resolve in the order the dashboard declares them, and
    each avoids (`avoid`) the colours of the columns some component draws beside
    it (`components`, the family's; the dashboard's own by default): their pins,
    and what the earlier auto ones took. Two columns drawn side by side (Kingdom
    and Phylum in a sunburst, habitat and Phylum in a composition bar) then do not
    share a hue: the first declared gets the palette, later ones its darker twins.
    Columns that never meet keep the whole palette. A column
    no collection of the project holds is dropped, pins included: nothing on the
    dashboard can be drawn by it. The stored map never
    keeps a `"*"`.
    """
    colors = dashboard_dict.get("category_colors")
    if not isinstance(colors, dict):
        return
    explicit: dict[str, set[str]] = {
        column: {v for k, v in mapping.items() if k != AUTO_CATEGORY_KEY and isinstance(v, str)}
        for column, mapping in colors.items()
        if isinstance(mapping, dict)
    }
    beside = _codisplayed_columns(
        colors,
        dashboard_dict.get("stored_metadata") or [] if components is None else components,
    )
    resolved: dict[str, dict[str, str]] = {}
    claimed: dict[str, list[str]] = {}
    for column, mapping in colors.items():
        if parse_auto_category_spec(mapping)[0]:
            mapping = {AUTO_CATEGORY_KEY: mapping}
        if not isinstance(mapping, dict):
            continue
        pinned = {k: v for k, v in mapping.items() if k != AUTO_CATEGORY_KEY}
        is_auto, rank_by = parse_auto_category_spec(mapping.get(AUTO_CATEGORY_KEY))
        if not is_auto:
            if pinned:
                resolved[column] = pinned
            continue
        dc_id = _category_column_dc(column, dashboard_dict, project_id, rank_by)
        if dc_id is None:
            logger.info(f"category_colors.{column}: auto, but no table of the project has it")
            continue
        values = (
            _ranked_column_values(dc_id, column, rank_by)
            if rank_by
            else _distinct_column_values(dc_id, column)
        )
        before = (previous or {}).get(column)
        colours = assign_category_colors(
            values or [],
            pinned,
            before if isinstance(before, dict) else None,
            ranked=rank_by is not None,
            avoid=[
                c
                for other in beside.get(column, ())
                for c in (*explicit.get(other, ()), *claimed.get(other, ()))
            ],
        )
        if colours:
            resolved[column] = colours
            # What the column draws: a ranked column folds every value past the
            # palette's size into Other, so the colours its folded values keep
            # from earlier imports (a phylum of an earlier run) bind nothing.
            drawn = set(pinned)
            if rank_by:
                ranked_free = [v for v in values or [] if palettes.reserved_kind(v) is None]
                drawn |= set(ranked_free[: len(CATEGORY_PALETTE)])
            claimed[column] = [c for v, c in colours.items() if not rank_by or v in drawn]
    dashboard_dict["category_colors"] = resolved or None


def _layered_category_colors(*layers: dict | None) -> dict[str, dict[str, str]]:
    """Category colour maps merged value by value, a later layer over an earlier one."""
    merged: dict[str, dict[str, str]] = {}
    for layer in layers:
        for column, mapping in (layer or {}).items():
            if isinstance(mapping, dict):
                merged[column] = {**merged.get(column, {}), **mapping}
    return merged


def _tab_has_visualization_components(
    dashboard_dict: dict, dc_meta: dict[str, dict] | None = None
) -> bool:
    """True if the (already-filtered) tab still has a *non-metadata* visualisation component.

    A tab kept alive solely by metadata cards/tables (e.g. a taxonomy tab whose
    taxonomy DCs were all pruned for a skip_qiime run, leaving only the sample
    metadata table/card) is treated as empty — the surviving metadata viz is not
    the tab's purpose. DCs whose `metatype` is `Metadata` therefore don't count
    toward keeping the tab; everything else (MultiQC, taxonomy, phylogeny, …) does.
    """
    dc_meta = dc_meta or {}
    for c in dashboard_dict.get("stored_metadata", []):
        if c.get("component_type") not in _DATA_COMPONENT_TYPES:
            continue
        metatype = dc_meta.get(c.get("data_collection_tag"), {}).get("metatype") or ""
        if metatype.lower() != "metadata":
            return True
    return False


def _family_fans_out_a_filter(docs: list[dict]) -> bool:
    """True if some document in the family declares a persistent filter section
    that actually holds a control.

    A persistent filter section renders in *every* tab's panel (see
    `FilterSectionSpec.persistent`), so a tab can legitimately carry no filter of
    its own and still be sliceable. Without this, such a tab looks filter-less to
    `_tab_meets_minimum` and is dropped on import — which is what silently cost
    the iris family its petal tab once that tab started relying on the overview's
    shared variety picker.

    Reads the *lite* YAML documents, since this runs before the per-tab dicts
    exist. A section declared on a tab that is itself dropped is counted too:
    that tab necessarily has filters of its own (its section's members live
    there), so it only ever drops for want of visualisations, and the cost of the
    approximation is a surviving filter-less tab rather than a lost one.
    """
    for doc in docs:
        persistent = {
            spec.get("name")
            for spec in (doc.get("filter_sections") or [])
            if spec.get("persistent") and spec.get("name")
        }
        if not persistent:
            continue
        for component in doc.get("components") or []:
            if (
                component.get("component_type") == "interactive"
                and component.get("section") in persistent
            ):
                return True
    return False


def _tab_meets_minimum(
    dashboard_dict: dict,
    dc_meta: dict[str, dict] | None = None,
    family_fans_out_a_filter: bool = False,
) -> bool:
    """True if a (filtered) tab keeps at least one filter AND one standard component.

    Mandatory minimum for any surviving tab: a user can both *slice* (≥1 surviving
    interactive component, or one reaching it from a persistent filter section
    elsewhere in the family) and *see* (≥1 surviving non-metadata visualisation).
    Every tab's template is curated so at least one of its filters binds to a DC
    that survives the run's route (e.g. the MultiQC tab's sample filter binds to
    the always-present `multiqc_data` DC, Ordination carries a Phylum filter on
    the heatmap DC), so this gate only drops a tab whose purpose-built data is
    genuinely absent — never a tab that still has analysis to show.
    """
    dc_meta = dc_meta or {}
    has_filter = family_fans_out_a_filter or any(
        c.get("component_type") == "interactive" for c in dashboard_dict.get("stored_metadata", [])
    )
    return has_filter and _tab_has_visualization_components(dashboard_dict, dc_meta)


# The dashboards an imported main dashboard, or a child tab's parent, is looked up
# among: a tab of another family with the same title is not the one it refreshes.
_MAIN_DASHBOARDS: dict[str, Any] = {"is_main_tab": {"$ne": False}}


def _existing_import_target(
    project_id: PyObjectId,
    title: str,
    source_key: str | None,
    overwrite: bool,
    within: dict[str, Any] | None = None,
    key_within: dict[str, Any] | None = None,
) -> dict | None:
    """The dashboard an import replaces, or None when it inserts a new one.

    With overwrite, the dashboard imported from the same source (`source_key`)
    comes first, so a dashboard renamed since (in the viewer, or by
    `--dashboard-name`) is refreshed instead of joined by a second copy. The title
    is the fallback, which is also how a dashboard imported before keys existed
    gets one: with a `source_key`, only a dashboard without a key is taken by its
    title. One keyed to another source is that file's, and the two files would
    overwrite it in turn. Without overwrite, either match is a 409.

    `within` narrows the title lookup to the dashboards this one can be: the main
    dashboards for a main one, the tabs of its parent for a tab. `key_within`
    narrows the key lookup, for a family tab's `<key>#<tab>`, which is only its
    own under that family.
    """
    in_project: dict[str, Any] = {"project_id": ObjectId(project_id)}
    by_key = (
        dashboards_collection.find_one(
            {**in_project, **(key_within or {}), "source_key": source_key}
        )
        if source_key
        else None
    )
    title_query = {**in_project, **(within or {}), "title": title}

    if overwrite:
        if by_key:
            return by_key
        if source_key:
            title_query["source_key"] = None
        return dashboards_collection.find_one(title_query)
    by_title = dashboards_collection.find_one(title_query)
    if by_title:
        raise HTTPException(
            status_code=409,
            detail=f"Dashboard '{title}' already exists in this project. "
            "Use --overwrite to update it.",
        )
    if by_key:
        raise HTTPException(
            status_code=409,
            detail=f"Dashboard '{by_key.get('title')}' in this project was already imported "
            f"from {source_key}. Use --overwrite to update it.",
        )
    return None


def _import_title(
    yaml_title: str,
    existing: dict | None,
    keep_titles: bool,
    title: str | None = None,
) -> str:
    """The title an imported dashboard gets.

    `title` when given (`main_title`, for the main dashboard), else under
    `keep_titles` the current title of the dashboard it replaces, which may have
    been renamed in the viewer since, else the YAML's.
    """
    if title:
        return title
    if keep_titles and existing and existing.get("title"):
        return existing["title"]
    return yaml_title


def _stamp_template_origin(
    dashboard_dict: dict[str, Any], template_origin: DashboardTemplateOrigin | None
) -> None:
    """Record on an imported dashboard which template revision it came from.

    Written on every import that writes the dashboard, so a replace by a plain
    file clears a stamp it no longer deserves. A dashboard the import keeps as it
    is is not stamped: it was not imported from this revision.
    """
    dashboard_dict["template_origin"] = (
        template_origin.model_dump() if template_origin is not None else None
    )


def _family_main_id(doc: dict) -> Any:
    """The main tab's id of the family ``doc`` belongs to: its versions' subject."""
    if doc.get("is_main_tab", True) is False and doc.get("parent_dashboard_id"):
        return doc["parent_dashboard_id"]
    return doc["dashboard_id"]


def _gained_category_colors(
    colour_spec: Any, existing: dict, project_id: Any
) -> dict[str, dict[str, str]] | None:
    """A kept dashboard's colours, extended to the values its data gained.

    An --attach-run keeps the dashboard as edited, but a new run brings new
    values (a second locality) that its `auto` columns never coloured: the
    legend and the figures then name only the first run's (epic #1399). The
    template's spec is resolved again with the stored colours first, so every
    value already coloured keeps its colour (edited in the viewer or not) and
    only new ones take a palette slot. None when nothing was gained.
    """
    if not isinstance(colour_spec, dict) or not colour_spec:
        return None
    current = existing.get("category_colors") or {}
    probe = {
        "category_colors": json.loads(json.dumps(colour_spec)),
        "stored_metadata": existing.get("stored_metadata") or [],
    }
    family_id = _family_main_id(existing)
    family = dashboards_collection.find(
        {"$or": [{"dashboard_id": family_id}, {"parent_dashboard_id": family_id}]},
        {"stored_metadata": 1},
    )
    components = [c for doc in family for c in doc.get("stored_metadata") or []]
    _resolve_auto_category_colors(probe, project_id, current, components=components)
    # The stored map wins value by value: a resolve only ever adds.
    merged = _layered_category_colors(probe.get("category_colors"), current)
    return merged if merged != current else None


def colour_template_dashboards(project_id: Any, current_user: Any) -> int:
    """Colour the `auto` columns of a project's template dashboards from the data it holds now.

    `POST /projects/from_run` imports the template's dashboards before a worker
    has ingested a table, so an `auto` column finds nothing to read and the
    dashboard is stored with no colours for it (`depictio ingest` imports them
    after the data, and has no such gap). Run when that ingestion closes, this
    resolves the template's spec again, as an attached run does for a kept
    dashboard (`_gained_category_colors`): the colours already stored, edited in
    the viewer or not, hold, and only the values without one take a palette slot.

    The spec is read from the template file the dashboard was imported from
    (`template_origin` + `source_key`, `{VAR}`s from the project's resolved
    variables), the one place the `auto` markers survive. Main tabs only, like
    `_keep_existing_dashboard`. Returns how many dashboards gained colours.
    """
    import yaml

    from depictio.cli.cli.utils.templates import (
        _main_dashboard_of,
        locate_template,
        substitute_template_variables,
    )

    project_oid = ObjectId(str(project_id))
    project = projects_collection.find_one({"_id": project_oid}, {"template_origin": 1}) or {}
    variables = (project.get("template_origin") or {}).get("variables") or {}
    coloured = 0
    for existing in dashboards_collection.find(
        {
            "project_id": project_oid,
            "is_main_tab": {"$ne": False},
            "template_origin.template_id": {"$exists": True},
            "source_key": {"$exists": True},
        }
    ):
        try:
            # `<template family>:<path in the template>`; a tab's key adds `#<title>`.
            relative = str(existing["source_key"]).partition(":")[2]
            if not relative or "#" in relative:
                continue
            template_dir = locate_template(existing["template_origin"]["template_id"]).parent
            path = (template_dir / relative).resolve()
            if not path.is_relative_to(template_dir.resolve()) or not path.is_file():
                continue
            parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
            if variables:
                parsed = substitute_template_variables(parsed, variables)
            spec = (_main_dashboard_of(parsed) or {}).get("category_colors")
            gained = _gained_category_colors(spec, existing, project_oid)
            if gained is None:
                continue
            _keep_existing_dashboard(
                existing, project_oid, None, None, current_user=current_user, colour_spec=spec
            )
            coloured += 1
        except Exception as exc:  # noqa: BLE001 - one dashboard must not stop the others
            logger.warning(
                f"category_colors: colouring dashboard {existing.get('_id')} failed: {exc}"
            )
    return coloured


def _keep_existing_dashboard(
    existing: dict,
    project_id: PyObjectId,
    source_key: str | None,
    title: str | None,
    tabs_added: int | None = None,
    *,
    current_user: Any,
    before_write: Callable[[], None] | None = None,
    colour_spec: Any = None,
) -> dict[str, Any]:
    """The response of an import that leaves a dashboard the project has as it is.

    Its layout and components stay as edited in the viewer. Only `title`
    (`main_title`) renames it, and a dashboard imported before keys existed takes
    `source_key`, so that later imports still find it once renamed. `tabs_added`,
    for a multi-tab main: the tabs it gained, which the response lists with the
    ones it had.

    `colour_spec`, the YAML's `category_colors`, colours the values the data
    gained since (see `_gained_category_colors`).

    A version is recorded only when the family's content moved: a rename, new
    colours, or tabs gained. A `source_key` alone names the dashboard and
    changes nothing on screen. `before_write` is the caller's pre-import
    capture, already run if the caller wrote tabs, so the state before them is
    the one recorded.
    """
    family_id = _family_main_id(existing)
    before_write = before_write or _capture_before_import(family_id, current_user)
    changes: dict[str, Any] = {}
    if title and title != existing.get("title"):
        changes["title"] = title
    if source_key and not existing.get("source_key"):
        changes["source_key"] = source_key
    gained = _gained_category_colors(colour_spec, existing, project_id)
    if gained is not None:
        changes["category_colors"] = gained
    content_moved = "title" in changes or "category_colors" in changes
    if changes:
        if content_moved:
            before_write()
        dashboards_collection.update_one({"_id": existing["_id"]}, {"$set": changes})
    if content_moved or tabs_added:
        _capture_import(family_id, current_user)
    kept = {**existing, **changes}
    message = "Dashboard kept as it is" + (", renamed" if "title" in changes else "")
    if "category_colors" in changes:
        message += ", colours added for new values"
    if tabs_added:
        message += f", {tabs_added} tab{'s' if tabs_added > 1 else ''} added"
    response: dict[str, Any] = {
        "success": True,
        "updated": False,
        "status": "kept",
        "message": message,
        "dashboard_id": str(kept["dashboard_id"]),
        "title": kept.get("title"),
        "project_id": str(project_id),
        "dash_url": settings.viewer.external_url,
    }
    if tabs_added is not None:
        response["tabs_added"] = tabs_added
        tabs = dashboards_collection.find(
            {"parent_dashboard_id": kept["dashboard_id"]}, {"title": 1, "dashboard_id": 1}
        ).sort("tab_order", 1)
        response["tabs"] = [
            {"title": tab.get("title"), "dashboard_id": str(tab["dashboard_id"])} for tab in tabs
        ]
    return response


def _import_multi_tab_dashboard(
    yaml_data: dict,
    project_id: PyObjectId,
    overwrite: bool,
    current_user: User,
    source_key: str | None = None,
    keep_titles: bool = False,
    main_title: str | None = None,
    keep_existing: bool = False,
    template_origin: DashboardTemplateOrigin | None = None,
) -> dict[str, Any]:
    """
    Import a multi-tab dashboard from YAML data with main_dashboard and tabs structure.

    Args:
        yaml_data: Parsed YAML dictionary with main_dashboard and tabs keys
        project_id: Target project ID
        overwrite: Whether to update the dashboards this one replaces (same
            source_key, else same title)
        current_user: Current authenticated user
        source_key: Stable origin of the main dashboard. Each tab gets
            "<source_key>#<tab title as written in the YAML>".
        keep_titles: The main dashboard and the tabs an overwrite replaces keep
            their current titles instead of taking the YAML's
        main_title: Title of the main dashboard, over the YAML's and over
            keep_titles; the tabs are not affected
        keep_existing: A main dashboard the project has (same source_key, else
            same title) is left as it is, its tabs too, and gains the tabs of
            the YAML it lacks; main_title still renames it
        template_origin: The template revision the YAML comes from, stamped on
            the main dashboard and on every tab this import writes

    Returns:
        Import result with main dashboard ID and child tab IDs
    """
    main_dashboard_data = yaml_data.get("main_dashboard")
    tabs_data = yaml_data.get("tabs", [])

    if not main_dashboard_data:
        raise HTTPException(status_code=400, detail="Multi-tab YAML missing 'main_dashboard' key")

    # Import main dashboard first
    main_yaml = yaml.dump(
        main_dashboard_data, default_flow_style=False, allow_unicode=True, sort_keys=False
    )
    main_lite = DashboardDataLite.from_yaml(main_yaml)

    existing_main = _existing_import_target(
        project_id, main_lite.title, source_key, overwrite or keep_existing, _MAIN_DASHBOARDS
    )
    # Visibility is project-driven; `to_full()` defaults to private, which
    # would also reset an existing public dashboard on --overwrite.
    project_is_public = get_project_visibility(project_id)
    family_filter = _family_fans_out_a_filter([main_dashboard_data, *(tabs_data or [])])
    if keep_existing and existing_main is not None:
        # Run at the first tab actually added, if any: a kept family that gains
        # nothing records nothing.
        before_write = _capture_before_import(existing_main["dashboard_id"], current_user)
        added = _import_family_tabs(
            tabs_data,
            existing_main["dashboard_id"],
            project_id,
            current_user,
            source_key,
            project_is_public,
            family_filter,
            keep=True,
            before_write=before_write,
            template_origin=template_origin,
        )
        _prune_family_highlights(
            existing_main["dashboard_id"], {tab["dashboard_id"] for tab in added}
        )
        return _keep_existing_dashboard(
            existing_main,
            project_id,
            source_key,
            main_title,
            tabs_added=len(added),
            current_user=current_user,
            before_write=before_write,
            colour_spec=main_dashboard_data.get("category_colors"),
        )

    main_dashboard_dict = main_lite.to_full()
    main_dashboard_dict["title"] = _import_title(
        main_lite.title, existing_main, keep_titles, main_title
    )
    main_dashboard_dict["source_key"] = source_key or (existing_main or {}).get("source_key")
    _stamp_template_origin(main_dashboard_dict, template_origin)
    main_dashboard_dict["is_main_tab"] = True  # Ensure it's marked as main tab
    main_dashboard_dict["is_public"] = project_is_public

    # Set dashboard ID and project
    main_dashboard_id = existing_main["dashboard_id"] if existing_main else ObjectId()
    main_dashboard_dict["dashboard_id"] = main_dashboard_id
    main_dashboard_dict["_id"] = (
        main_dashboard_id  # CRITICAL: Ensure _id = dashboard_id for MongoDB
    )
    main_dashboard_dict["project_id"] = ObjectId(project_id)
    main_dashboard_dict["last_saved_ts"] = utc_now_str()
    main_dashboard_dict["creation_time"] = preserved_creation_time(
        existing_main, main_dashboard_id, main_dashboard_dict["last_saved_ts"]
    )

    # Set version and permissions
    if existing_main:
        main_dashboard_dict["version"] = existing_main.get("version", 1) + 1
        main_dashboard_dict["permissions"] = existing_main.get(
            "permissions",
            {"owners": [{"_id": ObjectId(current_user.id), "email": current_user.email}]},
        )
    else:
        main_dashboard_dict["version"] = 1
        main_dashboard_dict["permissions"] = {
            "owners": [{"_id": ObjectId(current_user.id), "email": current_user.email}],
            "editors": [],
            "viewers": [],
        }

    # Resolve tags and regenerate fields for main dashboard components
    for component in main_dashboard_dict.get("stored_metadata", []):
        _resolve_workflow_tags(component, project_id=project_id)
        _resolve_text_value_tags(component, project_id)
        _regenerate_component_fields(component, project_id=project_id)
    # Hide components whose DC is absent/unpopulated (self-adapting dashboard)
    _filter_unresolved_components(main_dashboard_dict, project_id=project_id)
    _regenerate_component_indices(main_dashboard_dict, keep_indices=_tag_derived_indices(main_lite))
    # Colours of the dashboard this one replaces carry over (the template's pins
    # win), so a refresh keeps every auto value's colour.
    _resolve_auto_category_colors(
        main_dashboard_dict,
        project_id,
        (existing_main or {}).get("category_colors"),
        components=[
            *(main_dashboard_dict.get("stored_metadata") or []),
            *(c for tab in tabs_data or [] for c in (tab or {}).get("components") or []),
        ],
    )

    # Validate and insert/update main dashboard
    try:
        main_dashboard = DashboardData.from_mongo(main_dashboard_dict)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Main dashboard validation failed: {e}") from e

    is_update = existing_main is not None
    if is_update and existing_main is not None:
        # The whole family is about to be replaced, the main tab first.
        _capture_before_import(main_dashboard_id, current_user)()
        update_doc = main_dashboard.mongo()
        update_doc["_id"] = existing_main["_id"]
        result = dashboards_collection.replace_one({"_id": existing_main["_id"]}, update_doc)
        if result.modified_count == 0 and result.matched_count == 0:
            raise HTTPException(status_code=500, detail="Failed to update main dashboard.")
    else:
        result = dashboards_collection.insert_one(main_dashboard.mongo())
        if not result.inserted_id:
            raise HTTPException(status_code=500, detail="Failed to import main dashboard.")

    imported_tabs = _import_family_tabs(
        tabs_data,
        main_dashboard_id,
        project_id,
        current_user,
        source_key,
        project_is_public,
        family_filter,
        overwrite=overwrite,
        keep_titles=keep_titles,
        template_origin=template_origin,
    )
    # Now that every tab is in: a highlight whose tab or figure did not make it.
    _prune_family_highlights(
        main_dashboard_id,
        {str(main_dashboard_id), *(tab["dashboard_id"] for tab in imported_tabs)},
    )
    _capture_import(main_dashboard_id, current_user)

    action = "Updated" if is_update else "Imported"
    logger.info(
        f"{action} multi-tab dashboard: {main_dashboard.title} (ID: {main_dashboard_id}) "
        f"with {len(imported_tabs)} tabs by user {current_user.email}"
    )

    return {
        "success": True,
        "updated": is_update,
        "status": "replaced" if is_update else "created",
        "message": f"Multi-tab dashboard {'updated' if is_update else 'imported'} successfully",
        "dashboard_id": str(main_dashboard_id),
        "title": main_dashboard.title,
        "project_id": str(project_id),
        "tabs": imported_tabs,
        "dash_url": settings.viewer.external_url,
    }


def _import_family_tabs(
    tabs_data: list,
    main_dashboard_id: Any,
    project_id: PyObjectId,
    current_user: User,
    source_key: str | None,
    project_is_public: bool,
    family_filter: bool,
    overwrite: bool = False,
    keep_titles: bool = False,
    keep: bool = False,
    before_write: Callable[[], None] | None = None,
    template_origin: DashboardTemplateOrigin | None = None,
) -> list[dict[str, str]]:
    """Import the tabs of a multi-tab YAML under its main dashboard.

    With `overwrite`, a tab replaces the one of this family imported from the same
    tab of the YAML (`<source_key>#<title>`), else the one with its title. With
    `keep`, for a main dashboard kept as it is, a tab the family has is kept too
    and one it lacks is added after its last tab: a tab pruned at an earlier
    import, its data absent then, comes in once a later run brings the data. A tab
    removed in the viewer comes back the same way, as a single-file tab does.

    With `overwrite` and a `source_key`, a tab this YAML once held and holds no
    more (renamed or removed in the template) is deleted: it would otherwise stay
    beside its replacement. Tabs added in the viewer carry no such key and stay.

    `before_write` runs before the first tab is written or deleted: the caller's
    pre-import version capture, for a kept family that learns only here whether
    it changes at all.

    Returns the tabs written, as {title, dashboard_id}.
    """
    imported_tabs = []
    yaml_tab_keys: set[str] = set()
    dc_meta = _build_dc_meta(project_id)
    family = {"parent_dashboard_id": main_dashboard_id}
    # A tab's `auto` colours start from the main tab's, so a value is the same
    # colour on every tab of the family.
    main_colors = (
        dashboards_collection.find_one({"dashboard_id": main_dashboard_id}, {"category_colors": 1})
        or {}
    ).get("category_colors")
    next_order = 1  # The main tab is 0.
    if keep:
        orders = dashboards_collection.find(family, {"tab_order": 1})
        next_order = max((tab.get("tab_order") or 0 for tab in orders), default=0) + 1
    for idx, tab_data in enumerate(tabs_data):
        # Every entry of `tabs:` is a child tab, written so or not. Its ids are
        # scoped by its title (see `DashboardDataLite.tag_scope`), so a tag the
        # main tab also uses names a different component here.
        tab_yaml = yaml.dump(
            {**tab_data, "is_main_tab": False},
            default_flow_style=False,
            allow_unicode=True,
            sort_keys=False,
        )
        tab_lite = DashboardDataLite.from_yaml(tab_yaml)

        # The tab's key comes from its title in the YAML, not in the database, so
        # a tab renamed in the viewer is still the one this tab refreshes.
        tab_source_key = f"{source_key}#{tab_lite.title}" if source_key else None
        if tab_source_key:
            yaml_tab_keys.add(tab_source_key)

        existing_tab = None
        if overwrite or keep:
            existing_tab = _existing_import_target(
                project_id, tab_lite.title, tab_source_key, True, family, family
            )
        if keep:
            if existing_tab is not None:
                # Left as it is; one imported before keys existed takes its key.
                if tab_source_key and not existing_tab.get("source_key"):
                    dashboards_collection.update_one(
                        {"_id": existing_tab["_id"]}, {"$set": {"source_key": tab_source_key}}
                    )
                continue
            tab_order = next_order
        else:
            tab_order = idx + 1

        tab_dashboard_dict = tab_lite.to_full()
        tab_dashboard_dict["title"] = _import_title(tab_lite.title, existing_tab, keep_titles)
        tab_dashboard_dict["source_key"] = tab_source_key or (existing_tab or {}).get("source_key")
        _stamp_template_origin(tab_dashboard_dict, template_origin)
        tab_dashboard_dict["is_public"] = project_is_public
        tab_dashboard_dict["is_main_tab"] = False
        tab_dashboard_dict["parent_dashboard_id"] = main_dashboard_id
        tab_dashboard_dict["tab_order"] = tab_order

        # Set dashboard ID and project
        tab_dashboard_id = existing_tab["dashboard_id"] if existing_tab else ObjectId()
        tab_dashboard_dict["dashboard_id"] = tab_dashboard_id
        tab_dashboard_dict["_id"] = tab_dashboard_id  # CRITICAL: Ensure _id = dashboard_id
        tab_dashboard_dict["project_id"] = ObjectId(project_id)
        tab_dashboard_dict["last_saved_ts"] = utc_now_str()
        tab_dashboard_dict["creation_time"] = preserved_creation_time(
            existing_tab, tab_dashboard_id, tab_dashboard_dict["last_saved_ts"]
        )

        # Set version and permissions
        if existing_tab:
            tab_dashboard_dict["version"] = existing_tab.get("version", 1) + 1
            tab_dashboard_dict["permissions"] = existing_tab.get(
                "permissions",
                {"owners": [{"_id": ObjectId(current_user.id), "email": current_user.email}]},
            )
        else:
            tab_dashboard_dict["version"] = 1
            tab_dashboard_dict["permissions"] = {
                "owners": [{"_id": ObjectId(current_user.id), "email": current_user.email}],
                "editors": [],
                "viewers": [],
            }

        # Resolve tags and regenerate fields for tab components
        for component in tab_dashboard_dict.get("stored_metadata", []):
            _resolve_workflow_tags(component, project_id=project_id)
            _resolve_text_value_tags(component, project_id)
            _regenerate_component_fields(component, project_id=project_id)
        before_filtering = len(tab_dashboard_dict.get("stored_metadata") or [])
        _filter_unresolved_components(tab_dashboard_dict, project_id=project_id)
        was_pruned = len(tab_dashboard_dict.get("stored_metadata") or []) < before_filtering
        _regenerate_component_indices(
            tab_dashboard_dict, keep_indices=_tag_derived_indices(tab_lite)
        )

        # Self-adapting dashboard: a tab *reduced* by filtering is only worth
        # showing if it kept at least one filter AND one non-metadata
        # visualisation (its minimum useful form). A tab reduced below that —
        # all its purpose-built DCs absent/unpopulated for this run (e.g. a
        # taxonomy tab on a skip_qiime run reduced to the sample metadata table,
        # or a QC tab left with one lonely plot and no filter) — is dropped.
        #
        # Only when filtering actually removed something. A tab authored against
        # a single `metatype: Metadata` collection (iris is one) is exactly what
        # its author wrote, not the residue of a pruned one, and the unconditional
        # gate dropped it on every import. Tabs are separate docs, so "hidden" =
        # "not inserted"; drop any stale existing copy on overwrite so re-imports
        # stay idempotent.
        if was_pruned and not _tab_meets_minimum(tab_dashboard_dict, dc_meta, family_filter):
            logger.info(
                f"Skipping tab '{tab_lite.title}': below minimum (needs ≥1 filter + ≥1 "
                "non-metadata component) after filtering — its data collections are "
                "absent/unpopulated for this run"
            )
            if existing_tab is not None:
                if before_write is not None:
                    before_write()
                dashboards_collection.delete_one({"_id": existing_tab["_id"]})
                delete_threads_for_dashboards([existing_tab["dashboard_id"]])
            continue

        _resolve_auto_category_colors(
            tab_dashboard_dict,
            project_id,
            _layered_category_colors(main_colors, (existing_tab or {}).get("category_colors")),
        )

        # Validate and insert/update tab
        try:
            tab_dashboard = DashboardData.from_mongo(tab_dashboard_dict)
        except Exception as e:
            logger.error(f"Tab validation failed for '{tab_lite.title}': {e}")
            continue

        if before_write is not None:
            before_write()
        tab_is_update = existing_tab is not None
        if tab_is_update and existing_tab is not None:
            update_doc = tab_dashboard.mongo()
            update_doc["_id"] = existing_tab["_id"]
            tab_result = dashboards_collection.replace_one({"_id": existing_tab["_id"]}, update_doc)
            if tab_result.modified_count == 0 and tab_result.matched_count == 0:
                logger.error(f"Failed to update tab '{tab_lite.title}'")
                continue
        else:
            tab_result = dashboards_collection.insert_one(tab_dashboard.mongo())
            if not tab_result.inserted_id:
                logger.error(f"Failed to import tab '{tab_lite.title}'")
                continue

        next_order = tab_order + 1
        imported_tabs.append({"title": tab_dashboard.title, "dashboard_id": str(tab_dashboard_id)})

    if overwrite and source_key:
        stale = list(
            dashboards_collection.find(
                {
                    **family,
                    "source_key": {
                        "$regex": f"^{re.escape(source_key)}#",
                        "$nin": sorted(yaml_tab_keys),
                    },
                },
                {"_id": 1, "dashboard_id": 1, "title": 1},
            )
        )
        if stale:
            if before_write is not None:
                before_write()
            logger.info(
                "Removing tabs no longer in the YAML: "
                + ", ".join(repr(tab.get("title")) for tab in stale)
            )
            dashboards_collection.delete_many({"_id": {"$in": [tab["_id"] for tab in stale]}})
            delete_threads_for_dashboards([tab["dashboard_id"] for tab in stale])

    return imported_tabs


def _import_parent(
    project_id: PyObjectId,
    parent_title: str,
    parent_source_key: str | None,
    source_key: str | None,
) -> dict:
    """The main dashboard a single-format child tab is imported under.

    By its key first: renamed in the viewer, it kept its key but not the title the
    YAML names it by. Last, the current parent of the tab imported from the same
    `source_key`, for a client that sends no parent key. A 400 without one.
    """
    in_project: dict[str, Any] = {"project_id": ObjectId(project_id)}
    current_tab = (
        dashboards_collection.find_one(
            {**in_project, "source_key": source_key}, {"parent_dashboard_id": 1}
        )
        if source_key
        else None
    )
    current_parent = (current_tab or {}).get("parent_dashboard_id")
    lookups = [
        {"source_key": parent_source_key} if parent_source_key else None,
        {"title": parent_title},
        {"dashboard_id": current_parent} if current_parent else None,
    ]
    for lookup in filter(None, lookups):
        parent = dashboards_collection.find_one({**in_project, **_MAIN_DASHBOARDS, **lookup})
        if parent:
            return parent
    raise HTTPException(
        status_code=400,
        detail=f"Parent dashboard '{parent_title}' not found in this project. "
        "Import the main dashboard first, then import child tabs.",
    )


def import_dashboard_yaml_content(
    yaml_content: str,
    project_id: PyObjectId | None,
    overwrite: bool,
    current_user: User,
    *,
    source_key: str | None = None,
    keep_titles: bool = False,
    main_title: str | None = None,
    parent_source_key: str | None = None,
    existing: Literal["keep", "replace"] | None = None,
    template_origin: DashboardTemplateOrigin | None = None,
) -> dict:
    """Parse and import dashboard YAML (single or multi-tab format).

    The full import pipeline behind ``POST /dashboards/import/yaml``, minus the
    route-level auth gates, shared so server-side orchestration (e.g.
    ``POST /projects/from_manifest``) imports dashboards in-process instead of
    HTTP-to-self. The keyword arguments mean what the route's query parameters
    of the same names mean. Synchronous throughout (pymongo collections); raises
    ``HTTPException`` on any failure.
    """
    # The permission check below answers True for an admin without looking the
    # project up, so an unknown id used to import an orphan dashboard.
    if project_id is not None and not projects_collection.find_one(
        {"_id": ObjectId(project_id)}, {"_id": 1}
    ):
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found.")

    # `existing` wins over `overwrite`, which clients from before it still send.
    if existing is not None:
        overwrite = existing == "replace"
    keep_existing = existing == "keep"

    # Parse YAML to detect format
    try:
        yaml_data = yaml.safe_load(yaml_content)
    except yaml.YAMLError as e:
        raise HTTPException(status_code=400, detail=f"Invalid YAML: {e}") from e

    # Detect multi-tab format
    if isinstance(yaml_data, dict) and "main_dashboard" in yaml_data:
        # Multi-tab format: {main_dashboard: {...}, tabs: [...]}

        # Resolve project_id from main_dashboard if not provided
        if project_id is None:
            main_data = yaml_data.get("main_dashboard", {})
            project_tag = main_data.get("project_tag")
            if not project_tag:
                raise HTTPException(
                    status_code=400,
                    detail="Either project_id parameter or project_tag in main_dashboard is required",
                )
            project = projects_collection.find_one({"name": project_tag})
            if not project:
                raise HTTPException(
                    status_code=404,
                    detail=f"Project '{project_tag}' not found. "
                    "Make sure the project_tag matches an existing project name.",
                )
            project_id = project["_id"]

        if not check_project_permission(project_id, current_user, "editor"):
            raise HTTPException(
                status_code=403,
                detail="You don't have permission to create dashboards in this project.",
            )
        # A published project takes no import from an editor, new dashboard or replacement.
        assert_dashboard_creation_allowed(project_id, current_user)

        return _import_multi_tab_dashboard(
            yaml_data,
            project_id,
            overwrite,
            current_user,
            source_key=source_key,
            keep_titles=keep_titles,
            main_title=main_title,
            keep_existing=keep_existing,
            template_origin=template_origin,
        )

    # Single dashboard format
    try:
        lite = DashboardDataLite.from_yaml(yaml_content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid YAML: {e}") from e
    if main_title and not lite.is_main_tab:
        raise HTTPException(
            status_code=400,
            detail=f"main_title titles a main dashboard; '{lite.title}' is a child tab.",
        )

    # Resolve project_id from YAML project_tag if not provided
    if project_id is None:
        if not lite.project_tag:
            raise HTTPException(
                status_code=400,
                detail="Either project_id parameter or project_tag in YAML is required",
            )
        project = projects_collection.find_one({"name": lite.project_tag})
        if not project:
            raise HTTPException(
                status_code=404,
                detail=f"Project '{lite.project_tag}' not found. "
                "Make sure the project_tag in your YAML matches an existing project name.",
            )
        project_id = project["_id"]

    if not check_project_permission(project_id, current_user, "editor"):
        raise HTTPException(
            status_code=403,
            detail="You don't have permission to create dashboards in this project.",
        )
    # A published project takes no import from an editor, new dashboard or replacement.
    assert_dashboard_creation_allowed(project_id, current_user)

    # A child tab's parent first: the dashboard this import replaces is then one
    # of the parent's tabs, as a main one is a main dashboard.
    parent_dashboard = None
    within: dict[str, Any] | None = _MAIN_DASHBOARDS if lite.is_main_tab else None
    if not lite.is_main_tab and lite.parent_dashboard_tag:
        parent_dashboard = _import_parent(
            project_id, lite.parent_dashboard_tag, parent_source_key, source_key
        )
        within = {"parent_dashboard_id": parent_dashboard["dashboard_id"]}

    existing_dashboard = _existing_import_target(
        project_id, lite.title, source_key, overwrite or keep_existing, within
    )
    if keep_existing and existing_dashboard is not None:
        return _keep_existing_dashboard(
            existing_dashboard,
            project_id,
            source_key,
            main_title,
            current_user=current_user,
            colour_spec=yaml_data.get("category_colors") if isinstance(yaml_data, dict) else None,
        )
    if existing_dashboard:
        logger.info(
            f"Found existing dashboard '{existing_dashboard.get('title')}' "
            f"(ID: {existing_dashboard['dashboard_id']}) - will update"
        )

    dashboard_dict = lite.to_full()
    dashboard_dict["title"] = _import_title(lite.title, existing_dashboard, keep_titles, main_title)
    dashboard_dict["source_key"] = source_key or (existing_dashboard or {}).get("source_key")
    _stamp_template_origin(dashboard_dict, template_origin)
    # Visibility is project-driven; `to_full()` defaults to private, which
    # would also reset an existing public dashboard on --overwrite.
    dashboard_dict["is_public"] = get_project_visibility(project_id)

    if parent_dashboard is not None:
        dashboard_dict["parent_dashboard_id"] = parent_dashboard["dashboard_id"]
        dashboard_dict["is_main_tab"] = False

    # Set dashboard ID and project
    new_dashboard_id = existing_dashboard["dashboard_id"] if existing_dashboard else ObjectId()
    dashboard_dict["dashboard_id"] = new_dashboard_id
    dashboard_dict["project_id"] = ObjectId(project_id)
    dashboard_dict["last_saved_ts"] = utc_now_str()
    dashboard_dict["creation_time"] = preserved_creation_time(
        existing_dashboard, new_dashboard_id, dashboard_dict["last_saved_ts"]
    )

    # Set version and permissions based on create vs update
    if existing_dashboard:
        dashboard_dict["version"] = existing_dashboard.get("version", 1) + 1
        dashboard_dict["permissions"] = existing_dashboard.get(
            "permissions",
            {"owners": [{"_id": ObjectId(current_user.id), "email": current_user.email}]},
        )
    else:
        dashboard_dict["version"] = 1
        dashboard_dict["permissions"] = {
            "owners": [{"_id": ObjectId(current_user.id), "email": current_user.email}],
            "editors": [],
            "viewers": [],
        }

    # Resolve tags to MongoDB IDs, regenerate fields from DC config, and regenerate component indices
    for component in dashboard_dict.get("stored_metadata", []):
        _resolve_workflow_tags(component, project_id=project_id)
        _resolve_text_value_tags(component, project_id)
        # Regenerate s3_base_folder, etc. after dc_config is populated
        _regenerate_component_fields(component, project_id=project_id)
    _filter_unresolved_components(dashboard_dict, project_id=project_id)
    _regenerate_component_indices(dashboard_dict, keep_indices=_tag_derived_indices(lite))
    _resolve_auto_category_colors(
        dashboard_dict,
        project_id,
        _layered_category_colors(
            (parent_dashboard or {}).get("category_colors"),
            (existing_dashboard or {}).get("category_colors"),
        ),
    )

    try:
        dashboard = DashboardData.from_mongo(dashboard_dict)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Dashboard validation failed: {e}") from e

    # A child tab joins its parent's family, so the parent's timeline records
    # it; a main dashboard is its own family.
    family_id = (
        parent_dashboard["dashboard_id"] if parent_dashboard is not None else new_dashboard_id
    )
    if existing_dashboard is not None or parent_dashboard is not None:
        _capture_before_import(family_id, current_user)()

    # Insert or update in database
    is_update = existing_dashboard is not None
    if is_update and existing_dashboard is not None:
        # Preserve the existing MongoDB _id to avoid immutable field error
        update_doc = dashboard.mongo()
        update_doc["_id"] = existing_dashboard["_id"]
        result = dashboards_collection.replace_one({"_id": existing_dashboard["_id"]}, update_doc)
        if result.modified_count == 0 and result.matched_count == 0:
            raise HTTPException(status_code=500, detail="Failed to update dashboard.")
    else:
        result = dashboards_collection.insert_one(dashboard.mongo())
        if not result.inserted_id:
            raise HTTPException(status_code=500, detail="Failed to import dashboard.")
    # Sibling tabs may still be on their way, so only a source gone from a tab
    # that is there drops a highlight.
    _prune_family_highlights(
        parent_dashboard["dashboard_id"] if parent_dashboard else new_dashboard_id,
        {str(new_dashboard_id)},
        drop_missing_tabs=False,
    )
    _capture_import(family_id, current_user)

    action = "Updated" if is_update else "Imported"
    logger.info(
        f"{action} dashboard from YAML: {dashboard.title} (ID: {new_dashboard_id}) "
        f"by user {current_user.email}"
    )

    return {
        "success": True,
        "updated": is_update,
        "status": "replaced" if is_update else "created",
        "message": f"Dashboard {'updated' if is_update else 'imported'} successfully",
        "dashboard_id": str(new_dashboard_id),
        "title": dashboard.title,
        "project_id": str(project_id),
        "dash_url": settings.viewer.external_url,
    }


def refuse_visitor_import(current_user: User) -> None:
    """403 for a visitor on the dashboard import routes (#1335).

    In public/demo mode every visitor is auto-minted as a temporary user that
    passes `get_current_user`, so "authenticated" does not tell a visitor from
    an admin. The thing to refuse is the visitor, not the mode: an admin (e.g.
    a long-lived CLI token) or an editor of the target project keeps importing
    on a public instance, through the usual project-permission check that
    `import_dashboard_yaml_content` and the JSON route run next.

    The anonymous user is refused too, except in single-user mode, where it is
    the admin.
    """
    if getattr(current_user, "is_temporary", False):
        raise HTTPException(
            status_code=403,
            detail="Dashboard import is disabled in public/demo mode",
        )
    if getattr(current_user, "is_anonymous", False) and not settings.auth.is_single_user_mode:
        detail = (
            "Dashboard import is disabled in public/demo mode"
            if settings.auth.is_public_mode
            else "Anonymous users cannot import dashboards. Please login to continue."
        )
        raise HTTPException(status_code=403, detail=detail)


@dashboards_endpoint_router.post("/import/yaml")
async def import_dashboard_from_yaml(
    yaml_content: str = Body(..., media_type="text/plain"),
    project_id: PyObjectId | None = None,
    overwrite: bool = False,
    source_key: str | None = None,
    keep_titles: bool = False,
    main_title: str | None = None,
    parent_source_key: str | None = None,
    existing: Literal["keep", "replace"] | None = None,
    template_id: str | None = None,
    template_version: str | None = None,
    current_user: User = Depends(get_current_user),
):
    """
    Import a dashboard from YAML content.

    Supports both single dashboard and multi-tab dashboard formats:
    - Single: Standard YAML with title, components, etc.
    - Multi-tab: YAML with main_dashboard and tabs keys

    A new dashboard_id will be generated, and the current user will be set as owner.

    If `overwrite=True`, the dashboard imported earlier from the same `source_key`
    is updated instead of creating a new one, whatever its title is now; without
    one, a dashboard with the same title is, if it has no `source_key` yet (one
    keyed to another source is left alone). A main dashboard is only matched
    with a main one, and a tab with the tabs of its parent. Either kind of match
    is a 409 without `overwrite`.

    `existing` says what becomes of a dashboard so matched, over `overwrite`:
    - `replace`: as `overwrite=True`;
    - `keep`: it is left as it is, its layout and components as edited in the
      viewer, and the response says `"status": "kept"` with its id. `main_title`
      still renames a kept main dashboard, which changes nothing else. A kept
      multi-tab main keeps the tabs it has as they are and gains those of the
      YAML it lacks, after its last one; `tabs_added` says how many. A tab
      removed in the viewer so comes back. A dashboard with no match is created
      as usual.
    Every response says what happened in `status`: `created`, `replaced` or `kept`.

    Titles: a dashboard takes the title in the YAML, unless
    - `keep_titles=True` and the import replaces an existing dashboard: that
      dashboard keeps its current title, so a refresh does not undo a rename made
      in the viewer. Applies to the main dashboard and to every tab;
    - `main_title` is given: the main dashboard (the multi-tab `main_dashboard`,
      or a single dashboard that is not a child tab) is titled that, over the YAML
      and over `keep_titles`. The tabs are not affected. A 400 on a child tab.

    A single-format child tab names its parent by title (`parent_dashboard_tag`).
    `parent_source_key`, the `source_key` the parent was imported under, finds
    the parent first, so a parent renamed in the viewer keeps its tabs. Without a
    match by key or by title, the tab imported from the same `source_key` stays
    under its current parent.

    `template_id` and `template_version` (both or neither, else a 400) say the YAML
    is a template's dashboard: every dashboard this import writes records them,
    with the import date, as its `template_origin`. A dashboard left as it is
    (`existing=keep`) keeps the stamp it had. The stamp is provenance, not content:
    it is not in the dashboard's versions, nor in its YAML export.

    Project identification:
    - If `project_id` is provided, uses that project directly (404 if it does not exist)
    - If `project_id` is not provided, extracts `project_tag` from YAML and
      looks up the project by name

    Args:
        yaml_content: The YAML content defining the dashboard(s)
        project_id: Optional project ID (if not provided, uses project_tag from YAML)
        overwrite: If True, update the dashboard this one replaces (default: False)
        source_key: Optional stable origin of the YAML (e.g.
            "nf-core/rnaseq:dashboards/base.yaml"), stored on the dashboard so a
            later import of the same source finds it after a rename
        keep_titles: If True, a dashboard this import replaces keeps its current
            title (default: False, the YAML's title)
        main_title: Optional title for the main dashboard, over the YAML's and
            over keep_titles
        parent_source_key: Optional source_key of a child tab's parent dashboard
        existing: Optional "keep" or "replace", for a dashboard the project
            already has; without it, `overwrite` decides
        template_id: Optional id of the template the YAML belongs to
        template_version: Optional revision (`template.version`) of that template
        current_user: The authenticated user (will be set as owner)

    Returns:
        Created/updated dashboard information including dashboard_id
    """
    refuse_visitor_import(current_user)

    try:
        parsed_for_code = yaml.safe_load(yaml_content)
    except yaml.YAMLError:
        parsed_for_code = None  # The import below answers with the parse error.
    refuse_new_figure_code(parsed_for_code, current_user)

    if bool(template_id) != bool(template_version):
        raise HTTPException(
            status_code=400,
            detail="template_id and template_version go together: send both or neither.",
        )

    return import_dashboard_yaml_content(
        yaml_content,
        project_id,
        overwrite,
        current_user,
        source_key=source_key,
        keep_titles=keep_titles,
        main_title=main_title,
        parent_source_key=parent_source_key,
        existing=existing,
        template_origin=(
            DashboardTemplateOrigin(template_id=template_id, template_version=template_version)
            if template_id and template_version
            else None
        ),
    )


# ============================================================================
# YAML Endpoints (Simple Pydantic-based validation)
# These endpoints use DashboardDataLite for lightweight YAML validation
# ============================================================================


@dashboards_endpoint_router.get("/{dashboard_id}/yaml")
async def export_dashboard_as_yaml(
    dashboard_id: PyObjectId,
    current_user: User = Depends(get_user_or_anonymous),
) -> Response:
    """Export dashboard as YAML.

    For main tabs with children: Returns a single YAML with nested structure.
    For standalone/child dashboards: Returns a single dashboard YAML.

    Multi-tab structure:
        main_dashboard:
            title: "Main Dashboard"
            components: [...]
        tabs:
            - title: "Tab 1"
              components: [...]

    Args:
        dashboard_id: The dashboard ID to export

    Returns:
        YAML content with application/x-yaml content type
    """
    # Find dashboard
    dashboard_doc = dashboards_collection.find_one({"dashboard_id": ObjectId(dashboard_id)})
    if not dashboard_doc:
        raise HTTPException(status_code=404, detail="Dashboard not found")

    # Check permissions (read access)
    project_id = dashboard_doc.get("project_id")
    if project_id:
        project = projects_collection.find_one({"_id": ObjectId(project_id)})
        is_public = project.get("is_public", False) if project else False
        project_name = project.get("name", "") if project else ""
        # Allow if the project is public, otherwise require at least viewer
        # access on the project (admin bypass handled inside the check).
        if not is_public and not check_project_permission(project_id, current_user, "viewer"):
            raise HTTPException(
                status_code=403,
                detail="You don't have permission to export this dashboard.",
            )
    else:
        # Legacy standalone dashboard without an associated project: fall back
        # to the dashboard-level public flag.
        is_public = dashboard_doc.get("is_public", False)
        project_name = ""
        if not is_public:
            raise HTTPException(
                status_code=403,
                detail="You don't have permission to export this dashboard.",
            )

    # Check if this is a main tab with child tabs
    is_main_tab = dashboard_doc.get("is_main_tab", True)
    child_tabs = []
    if is_main_tab:
        child_tabs_docs = list(
            dashboards_collection.find({"parent_dashboard_id": ObjectId(dashboard_id)}).sort(
                "tab_order", 1
            )
        )
        child_tabs = child_tabs_docs

    yaml_content = dashboard_yaml_content(dashboard_doc, project_name, child_tabs)
    return Response(
        content=yaml_content,
        media_type="application/x-yaml",
        headers={
            "Content-Disposition": f'attachment; filename="{dashboard_doc.get("title", "dashboard")}.yaml"'
        },
    )


def dashboard_yaml_content(dashboard_doc: dict, project_name: str, child_tabs: list[dict]) -> str:
    """Tag-based YAML export of a dashboard (single or multi-tab family).

    The shared core of ``GET /dashboards/{id}/yaml``, also used by the
    template exporter (``/projects/{id}/export_template``) so exported
    bundles and one-off dashboard exports can never drift apart. Enrichment
    converts wf/dc ObjectIds to portable tags, the exact inverse of what
    ``_resolve_workflow_tags`` re-binds at import time.
    """
    # Single dashboard export (no children or is a child tab itself)
    if not child_tabs and dashboard_doc.get("is_main_tab", True):
        # Enrich dashboard with workflow and data collection tags from MongoDB
        from depictio.models.yaml_serialization.utils import enrich_dashboard_with_tags

        enriched_dashboard = enrich_dashboard_with_tags(dashboard_doc)

        # Convert to DashboardDataLite for export
        lite = DashboardDataLite.from_full(enriched_dashboard)
        lite.project_tag = project_name
        return lite.to_yaml()

    # Multi-tab export: main dashboard + child tabs in single YAML
    multi_tab_dict: dict[str, Any] = {}

    # Enrich main dashboard with workflow and data collection tags
    from depictio.models.yaml_serialization.utils import enrich_dashboard_with_tags

    enriched_main_dashboard = enrich_dashboard_with_tags(dashboard_doc)

    # Export main dashboard — apply ordering, default stripping, and section sentinels
    main_lite = DashboardDataLite.from_full(enriched_main_dashboard)
    main_lite.project_tag = project_name
    main_dict = main_lite.model_dump(exclude_none=True, mode="json")
    DashboardDataLite._strip_dashboard_defaults(main_dict)
    for field in ["is_main_tab", "tab_order", "parent_dashboard_tag"]:
        main_dict.pop(field, None)
    if "components" in main_dict:
        main_dict["components"] = [
            DashboardDataLite._clean_component_for_yaml(c, main_lite.tag_scope)
            for c in main_dict["components"]
        ]
    multi_tab_dict["main_dashboard"] = DashboardDataLite._build_ordered_dashboard_dict(main_dict)

    # Export child tabs
    tabs_list = []
    for child_doc in child_tabs:
        # Enrich child tab with workflow and data collection tags
        enriched_child = enrich_dashboard_with_tags(child_doc)

        child_lite = DashboardDataLite.from_full(enriched_child)
        child_lite.project_tag = project_name
        child_dict = child_lite.model_dump(exclude_none=True, mode="json")
        DashboardDataLite._strip_dashboard_defaults(child_dict)
        for field in ["is_main_tab", "parent_dashboard_tag", "project_tag"]:
            child_dict.pop(field, None)
        if "components" in child_dict:
            child_dict["components"] = [
                DashboardDataLite._clean_component_for_yaml(c, child_lite.tag_scope)
                for c in child_dict["components"]
            ]
        tabs_list.append(DashboardDataLite._build_ordered_dashboard_dict(child_dict))

    if tabs_list:
        multi_tab_dict["tabs"] = tabs_list

    # Convert to YAML and inject section comment separators
    raw_yaml = yaml.dump(
        multi_tab_dict, default_flow_style=False, sort_keys=False, allow_unicode=True, indent=4
    )
    return DashboardDataLite._apply_section_comments(raw_yaml)


@dashboards_endpoint_router.get("/{dashboard_id}/yaml/family", deprecated=True)
async def export_dashboard_family_as_yaml(
    dashboard_id: PyObjectId,
    current_user: User = Depends(get_user_or_anonymous),
) -> Response:
    """Export dashboard family (main tab + all child tabs) as ZIP archive.

    Deprecated: no remaining callers (clients use the JSON export and the
    single-dashboard YAML export). Scheduled for removal.

    Returns a ZIP file containing YAML files for the main dashboard and
    all its child tabs, preserving the tab hierarchy for re-import.

    Args:
        dashboard_id: The main dashboard ID to export

    Returns:
        ZIP file containing YAML files
    """
    logger.warning("DEPRECATED endpoint dashboards/{id}/yaml/family called; scheduled for removal.")
    import io
    import zipfile

    # Find main dashboard
    main_dashboard = dashboards_collection.find_one({"dashboard_id": ObjectId(dashboard_id)})
    if not main_dashboard:
        raise HTTPException(status_code=404, detail="Dashboard not found")

    # Verify this is a main tab
    if not main_dashboard.get("is_main_tab", True):
        raise HTTPException(
            status_code=400,
            detail="The specified dashboard is a child tab. "
            "Use the parent dashboard ID for family export.",
        )

    # Check permissions (read access): same rule as export_dashboard_as_yaml
    project_id = main_dashboard.get("project_id")
    if project_id:
        project = projects_collection.find_one({"_id": ObjectId(project_id)})
        is_public = project.get("is_public", False) if project else False
        project_name = project.get("name", "") if project else ""
        if not is_public and not check_project_permission(project_id, current_user, "viewer"):
            raise HTTPException(
                status_code=403,
                detail="You don't have permission to export this dashboard.",
            )
    else:
        is_public = main_dashboard.get("is_public", False)
        project_name = ""
        if not is_public:
            raise HTTPException(
                status_code=403,
                detail="You don't have permission to export this dashboard.",
            )

    # Get all child tabs
    child_tabs = list(
        dashboards_collection.find({"parent_dashboard_id": ObjectId(dashboard_id)}).sort(
            "tab_order", 1
        )
    )

    # Create ZIP file in memory
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        # Export main dashboard
        main_lite = DashboardDataLite.from_full(main_dashboard)
        main_lite.project_tag = project_name
        main_yaml = main_lite.to_yaml()

        # Use sanitized filename
        main_title = main_dashboard.get("title", "dashboard").replace("/", "_").replace("\\", "_")
        zip_file.writestr(f"{main_title}.yaml", main_yaml)

        # Export each child tab
        for child in child_tabs:
            child_lite = DashboardDataLite.from_full(child)
            child_lite.project_tag = project_name
            child_lite.parent_dashboard_tag = main_dashboard.get("title", "")
            child_yaml = child_lite.to_yaml()

            child_title = child.get("title", "untitled").replace("/", "_").replace("\\", "_")
            zip_file.writestr(f"{child_title}.yaml", child_yaml)

    zip_buffer.seek(0)

    return Response(
        content=zip_buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{main_title}_family.zip"'},
    )


@dashboards_endpoint_router.post("/yaml/validate", deprecated=True)
async def validate_yaml_content(
    yaml_content: str = Body(..., media_type="text/plain"),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Validate YAML content against DashboardDataLite schema.

    Deprecated: no remaining callers (the React clients validate via the
    JSON endpoint). Scheduled for removal.

    Uses Pydantic validation to check if the YAML content is valid.

    Args:
        yaml_content: YAML string to validate

    Returns:
        Validation result with is_valid flag and any errors
    """
    logger.warning("DEPRECATED endpoint dashboards/yaml/validate called; scheduled for removal.")
    is_valid, errors = DashboardDataLite.validate_yaml(yaml_content)

    return {
        "valid": is_valid,
        "errors": errors,
    }


@dashboards_endpoint_router.get("/yaml/schema", deprecated=True)
async def get_yaml_schema() -> dict[str, Any]:
    """Get JSON Schema for YAML validation.

    Deprecated: no remaining callers. Scheduled for removal.

    Returns the JSON Schema that describes valid dashboard YAML structure.
    Can be used for IDE autocompletion and external validation tools.

    Returns:
        JSON Schema for DashboardDataLite
    """
    logger.warning("DEPRECATED endpoint dashboards/yaml/schema called; scheduled for removal.")
    return DashboardDataLite.model_json_schema()


# =============================================================================
# JSON Import/Export Endpoints (with Data Integrity Verification)
# =============================================================================


def _generate_schema_hash(columns: list[dict]) -> str:
    """Generate a hash from column specifications for integrity verification.

    Args:
        columns: List of column specs with 'name' and 'type' keys

    Returns:
        SHA-256 hash of the column schema
    """
    import hashlib

    # Sort columns by name for consistent hashing
    sorted_cols = sorted(columns, key=lambda x: x.get("name", ""))
    schema_str = "|".join(f"{c.get('name', '')}:{c.get('type', '')}" for c in sorted_cols)
    return f"sha256:{hashlib.sha256(schema_str.encode()).hexdigest()[:16]}"


def _extract_data_integrity_metadata(
    dashboard_doc: dict, project_doc: dict | None = None
) -> list[dict]:
    """Extract data integrity metadata from dashboard components.

    Collects schema information from data collections referenced by the dashboard.

    Args:
        dashboard_doc: The dashboard document from MongoDB
        project_doc: The project document (optional, fetched if not provided)

    Returns:
        List of data collection integrity entries
    """
    from depictio.api.v1.db import data_collections_collection

    data_integrity = []
    seen_collections = set()

    # Get stored_metadata which contains component configurations
    stored_metadata = dashboard_doc.get("stored_metadata", [])

    for component in stored_metadata:
        dc_id = component.get("data_collection_id")
        if not dc_id or dc_id in seen_collections:
            continue

        seen_collections.add(dc_id)

        # Fetch data collection details
        try:
            dc_doc = data_collections_collection.find_one({"_id": ObjectId(dc_id)})
            if not dc_doc:
                continue

            # Extract column specifications
            columns_specs = dc_doc.get("config", {}).get("columns_specs", [])
            columns = [{"name": col.get("name"), "type": col.get("dtype")} for col in columns_specs]

            integrity_entry = {
                "workflow_tag": dc_doc.get("workflow_tag", ""),
                "data_collection_tag": dc_doc.get("data_collection_tag", ""),
                "schema": {
                    "columns": columns,
                    "row_count": dc_doc.get("config", {}).get("row_count", 0),
                },
                "schema_hash": _generate_schema_hash(columns),
            }
            data_integrity.append(integrity_entry)

        except Exception as e:
            logger.warning(f"Failed to get integrity info for DC {dc_id}: {e}")
            continue

    return data_integrity


def _validate_data_collection_integrity(
    expected_collections: list[dict],
) -> tuple[list[dict], list[dict]]:
    """Validate data collection integrity against expected schemas.

    Args:
        expected_collections: List of expected data collection entries with
            workflow_tag, data_collection_tag, and schema_hash.

    Returns:
        Tuple of (warnings list, integrity_checks list).
        Warnings include both errors (missing collections) and warnings (schema mismatch).
    """
    from depictio.api.v1.db import data_collections_collection

    warnings = []
    integrity_checks = []

    for expected_dc in expected_collections:
        workflow_tag = expected_dc.get("workflow_tag", "")
        dc_tag = expected_dc.get("data_collection_tag", "")
        expected_hash = expected_dc.get("schema_hash", "")

        dc_doc = data_collections_collection.find_one(
            {"workflow_tag": workflow_tag, "data_collection_tag": dc_tag}
        )

        check_result = {
            "workflow_tag": workflow_tag,
            "data_collection_tag": dc_tag,
            "found": dc_doc is not None,
            "schema_match": False,
        }

        if not dc_doc:
            warnings.append(
                {
                    "type": "missing_collection",
                    "message": f"Data collection '{workflow_tag}/{dc_tag}' not found",
                    "severity": "error",
                }
            )
        else:
            columns_specs = dc_doc.get("config", {}).get("columns_specs", [])
            columns = [{"name": col.get("name"), "type": col.get("dtype")} for col in columns_specs]
            current_hash = _generate_schema_hash(columns)
            check_result["schema_match"] = current_hash == expected_hash
            check_result["current_hash"] = current_hash
            check_result["expected_hash"] = expected_hash

            if current_hash != expected_hash:
                warnings.append(
                    {
                        "type": "schema_mismatch",
                        "message": f"Schema mismatch for '{workflow_tag}/{dc_tag}': expected {expected_hash}, found {current_hash}",
                        "severity": "warning",
                        "details": {
                            "expected_columns": expected_dc.get("schema", {}).get("columns", []),
                            "current_columns": columns,
                        },
                    }
                )

        integrity_checks.append(check_result)

    return warnings, integrity_checks


@dashboards_endpoint_router.get("/{dashboard_id}/json")
async def export_dashboard_as_json(
    dashboard_id: str,
    current_user: User = Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Export dashboard as JSON with data integrity metadata.

    Returns a JSON representation of the dashboard including:
    - Export metadata (version, timestamp, source)
    - Dashboard configuration (title, components, layout)
    - Data integrity information (collection schemas and hashes)

    Args:
        dashboard_id: The dashboard ID to export
        current_user: Current authenticated user

    Returns:
        JSON object with dashboard data and integrity metadata
    """
    dashboard_doc = dashboards_collection.find_one({"dashboard_id": ObjectId(dashboard_id)})
    if not dashboard_doc:
        raise HTTPException(status_code=404, detail="Dashboard not found")

    # Same gate as GET /get/{id}: the export holds every component and the data
    # collections it reads. Single-user mode resolves to the admin and public
    # mode passes a public project at viewer level, so both keep working.
    project_id = dashboard_doc.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(
            status_code=403, detail="You don't have permission to access this dashboard."
        )

    project_doc = projects_collection.find_one({"_id": ObjectId(project_id)})
    project_tag = project_doc.get("name", "") if project_doc else ""

    # Extract data integrity metadata
    data_integrity = _extract_data_integrity_metadata(dashboard_doc, project_doc)

    # Build export JSON structure
    export_data = {
        "_depictio_export_version": "1.0",
        "_export_timestamp": datetime.utcnow().isoformat() + "Z",
        "_export_source": {
            "dashboard_id": dashboard_id,
            "project_tag": project_tag,
        },
        "dashboard": {
            "title": dashboard_doc.get("title", ""),
            "subtitle": dashboard_doc.get("subtitle", ""),
            "is_main_tab": dashboard_doc.get("is_main_tab", True),
            "tab_order": dashboard_doc.get("tab_order", 0),
            "main_tab_name": dashboard_doc.get("main_tab_name"),
            "tab_icon": dashboard_doc.get("tab_icon"),
            "tab_icon_color": dashboard_doc.get("tab_icon_color"),
            "tab_group": dashboard_doc.get("tab_group"),
            "stored_metadata": dashboard_doc.get("stored_metadata", []),
            "stored_layout_data": dashboard_doc.get("stored_layout_data", []),
        },
        "_data_integrity": {
            "data_collections": data_integrity,
        },
    }

    # Convert all ObjectIds to strings for JSON serialization
    from depictio.models.models.base import convert_objectid_to_str

    return convert_objectid_to_str(export_data)


@dashboards_endpoint_router.post("/import/json")
async def import_dashboard_from_json(
    json_content: dict[str, Any],
    project_id: str | None = None,
    validate_integrity: bool = True,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Import a dashboard from JSON content with optional integrity validation.

    Creates a new dashboard from the provided JSON configuration.
    Optionally validates that data collection schemas match the export.

    Visitors (temporary and anonymous users) are refused, see
    `refuse_visitor_import`; anyone else needs editor rights on the project.

    Args:
        json_content: The JSON content defining the dashboard
        project_id: Target project ID (required if not in JSON)
        validate_integrity: Whether to validate data collection schemas (default: True)
        current_user: Current authenticated user

    Returns:
        Import result with dashboard ID and any validation warnings
    """
    refuse_visitor_import(current_user)

    refuse_new_figure_code(json_content, current_user)

    # Validate export version
    export_version = json_content.get("_depictio_export_version")
    if not export_version:
        raise HTTPException(
            status_code=400, detail="Invalid JSON format: missing _depictio_export_version"
        )

    if export_version != "1.0":
        raise HTTPException(
            status_code=400, detail=f"Unsupported export version: {export_version}. Expected 1.0"
        )

    # Get dashboard data
    dashboard_data = json_content.get("dashboard")
    if not dashboard_data:
        raise HTTPException(status_code=400, detail="Invalid JSON format: missing dashboard data")

    # Resolve project ID
    if not project_id:
        # Try to get from export source
        export_source = json_content.get("_export_source", {})
        project_tag = export_source.get("project_tag")

        if project_tag:
            project_doc = projects_collection.find_one({"name": project_tag})
            if project_doc:
                project_id = str(project_doc["_id"])

    if not project_id:
        raise HTTPException(
            status_code=400,
            detail="project_id is required. Either provide it as a parameter or ensure project_tag in JSON matches an existing project.",
        )

    # Validate project exists and user has editor access. `project_id` is a plain
    # string here, so a malformed one is "not found" too, not a 500 from ObjectId().
    project_doc = (
        projects_collection.find_one({"_id": ObjectId(project_id)})
        if ObjectId.is_valid(project_id)
        else None
    )
    if not project_doc:
        raise HTTPException(status_code=404, detail=f"Project {project_id} not found.")

    if not check_project_permission(project_id, current_user, "editor"):
        raise HTTPException(
            status_code=403, detail="You don't have permission to import dashboards to this project"
        )

    # Always a new dashboard; a published project takes none from an editor.
    assert_dashboard_creation_allowed(project_id, current_user)

    # Validate data integrity if requested
    validation_warnings: list[dict] = []
    if validate_integrity:
        integrity_data = json_content.get("_data_integrity", {})
        expected_collections = integrity_data.get("data_collections", [])
        validation_warnings, _ = _validate_data_collection_integrity(expected_collections)

        # Check for critical errors
        critical_errors = [w for w in validation_warnings if w.get("severity") == "error"]
        if critical_errors:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "Import failed due to missing data collections",
                    "errors": critical_errors,
                },
            )

    # Generate new dashboard ID (using ObjectId like other dashboard creation endpoints)
    new_dashboard_id = ObjectId()

    # Build new dashboard document with all required fields
    new_dashboard = {
        "dashboard_id": new_dashboard_id,
        "project_id": ObjectId(project_id),
        "title": dashboard_data.get("title", "Imported Dashboard"),
        "subtitle": dashboard_data.get("subtitle", ""),
        "version": 1,
        "icon": dashboard_data.get("icon", "mdi:view-dashboard"),
        "icon_color": dashboard_data.get("icon_color", "orange"),
        "icon_variant": dashboard_data.get("icon_variant", "filled"),
        "workflow_system": dashboard_data.get("workflow_system", "none"),
        "notes_content": dashboard_data.get("notes_content", ""),
        "is_main_tab": dashboard_data.get("is_main_tab", True),
        "tab_order": dashboard_data.get("tab_order", 0),
        "main_tab_name": dashboard_data.get("main_tab_name"),
        "tab_icon": dashboard_data.get("tab_icon"),
        "tab_icon_color": dashboard_data.get("tab_icon_color"),
        "tab_group": dashboard_data.get("tab_group"),
        "stored_metadata": dashboard_data.get("stored_metadata", []),
        "stored_layout_data": dashboard_data.get("stored_layout_data", []),
        "stored_children_data": dashboard_data.get("stored_children_data", []),
        "tmp_children_data": [],
        "stored_edit_dashboard_mode_button": [],
        "left_panel_layout_data": dashboard_data.get("left_panel_layout_data", []),
        "right_panel_layout_data": dashboard_data.get("right_panel_layout_data", []),
        "buttons_data": dashboard_data.get(
            "buttons_data",
            {
                "unified_edit_mode": True,
                "add_components_button": {"count": 0},
            },
        ),
        "stored_add_button": {"count": 0},
        "permissions": {
            "owners": [{"_id": ObjectId(str(current_user.id)), "email": current_user.email}],
            "viewers": [],
        },
        "is_public": project_doc.get("is_public", False),
        "last_saved_ts": utc_now_str(),
        "creation_time": utc_now_str(),
    }

    # Insert dashboard
    try:
        dashboards_collection.insert_one(new_dashboard)
        logger.info(f"Imported dashboard: {new_dashboard['title']} (ID: {new_dashboard_id})")
    except Exception as e:
        logger.error(f"Failed to import dashboard: {e}")
        raise HTTPException(status_code=500, detail="Failed to import dashboard")

    # Always a new document, so there is no earlier state to keep: only the
    # import itself is recorded, as the family's first version.
    _capture_import(new_dashboard_id, current_user)

    return {
        "success": True,
        "message": "Dashboard imported successfully",
        "dashboard_id": str(new_dashboard_id),
        "title": new_dashboard["title"],
        "warnings": validation_warnings if validation_warnings else None,
    }


@dashboards_endpoint_router.post("/json/validate")
async def validate_json_import(
    json_content: dict[str, Any],
    project_id: str | None = None,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Validate JSON import content without actually importing.

    Performs all validation checks and returns detailed results including:
    - Format validation
    - Project resolution
    - Data integrity checks

    Args:
        json_content: The JSON content to validate
        project_id: Target project ID (optional)
        current_user: Current authenticated user

    Returns:
        Validation result with is_valid flag and detailed warnings/errors
    """
    validation_result = {
        "valid": True,
        "errors": [],
        "warnings": [],
        "project_resolved": None,
        "integrity_checks": [],
    }

    # Check export version
    export_version = json_content.get("_depictio_export_version")
    if not export_version:
        validation_result["valid"] = False
        validation_result["errors"].append(
            {"field": "_depictio_export_version", "message": "Missing export version field"}
        )
    elif export_version != "1.0":
        validation_result["valid"] = False
        validation_result["errors"].append(
            {
                "field": "_depictio_export_version",
                "message": f"Unsupported version: {export_version}",
            }
        )

    # Check dashboard data
    dashboard_data = json_content.get("dashboard")
    if not dashboard_data:
        validation_result["valid"] = False
        validation_result["errors"].append(
            {"field": "dashboard", "message": "Missing dashboard data"}
        )
    elif not dashboard_data.get("title"):
        validation_result["warnings"].append(
            {"field": "dashboard.title", "message": "Dashboard title is empty"}
        )

    # Resolve project
    resolved_project = None
    if project_id:
        project_doc = projects_collection.find_one({"_id": ObjectId(project_id)})
        if project_doc:
            resolved_project = {"id": str(project_doc["_id"]), "name": project_doc.get("name")}
    else:
        export_source = json_content.get("_export_source", {})
        project_tag = export_source.get("project_tag")
        if project_tag:
            project_doc = projects_collection.find_one({"name": project_tag})
            if project_doc:
                resolved_project = {"id": str(project_doc["_id"]), "name": project_doc.get("name")}

    validation_result["project_resolved"] = resolved_project

    if not resolved_project:
        validation_result["valid"] = False
        validation_result["errors"].append(
            {"field": "project_id", "message": "Could not resolve target project"}
        )

    # Check data integrity using shared helper
    integrity_data = json_content.get("_data_integrity", {})
    expected_collections = integrity_data.get("data_collections", [])
    dc_warnings, integrity_checks = _validate_data_collection_integrity(expected_collections)

    validation_result["integrity_checks"] = integrity_checks

    # Convert warnings to validation result format
    for warning in dc_warnings:
        workflow_tag = (
            warning.get("message", "").split("'")[1] if "'" in warning.get("message", "") else ""
        )
        if warning.get("severity") == "error":
            validation_result["errors"].append(
                {"field": f"data_collection.{workflow_tag}", "message": "Data collection not found"}
            )
            validation_result["valid"] = False
        else:
            validation_result["warnings"].append(
                {
                    "field": f"data_collection.{workflow_tag}",
                    "message": "Schema has changed since export",
                }
            )

    return validation_result


# ============================================================================
# Funnel filtering (issue #939)
# ============================================================================

# Bounds for the funnel endpoint: it recomputes one distinct-values query per
# interactive component and one count per (stage x DC), so both axes are
# capped to keep a pathological dashboard from turning the toggle into a DoS.
FUNNEL_MAX_TARGETS = 32
FUNNEL_MAX_VALUES = 1000
FUNNEL_MAX_STAGES = 12


def _funnel_filter_is_active(f: dict) -> bool:
    """Mirrors the frontend's ``isFilterActive``: only values that narrow data count.

    Membership in a tuple of empties cannot express this: ``0 in (None, [], "",
    False)`` is True in Python, so a slider parked at 0 would be dropped here
    while ``clean_filter_payload`` still applies it downstream. The stage list
    is zipped positionally against the client's own active list, so the two
    must agree exactly or every reorder row past a divergence mislabels.
    """
    value = f.get("value")
    if value is None or value == "":
        return False
    if isinstance(value, list):
        # A range control that was reset emits [None, None].
        return any(v is not None for v in value)
    return True


def _funnel_init_data(dashboard_data: dict, dc_id: str) -> dict[str, dict] | None:
    """init_data for ``load_deltatable_lite`` — stored dc_config first, DB fallback."""
    for m in dashboard_data.get("stored_metadata") or []:
        if str(m.get("dc_id")) != str(dc_id):
            continue
        dc_config = m.get("dc_config") or {}
        delta_loc = dc_config.get("delta_location")
        if delta_loc:
            return {
                str(dc_id): {
                    "delta_location": delta_loc,
                    "dc_type": dc_config.get("type") or "table",
                    "size_bytes": dc_config.get("size_bytes", 0),
                }
            }
    from depictio.api.v1.db import deltatables_collection as _dt_coll

    try:
        dt = _dt_coll.find_one({"data_collection_id": ObjectId(str(dc_id))})
    except Exception:
        dt = None
    if dt and dt.get("delta_table_location"):
        return {
            str(dc_id): {
                "delta_location": dt["delta_table_location"],
                "dc_type": "table",
                "size_bytes": 0,
            }
        }
    return None


def _funnel_is_multiqc_dc(dashboard_data: dict, dc_id: str) -> bool:
    """Whether a DC is a MultiQC report — it has no Delta table to query.

    The tab's own metadata answers this for a component the tab draws. It does
    NOT answer it for a persistent filter fanned out from another tab: that
    component's DC appears nowhere in this document, the check fell through to
    False, and the funnel then tried to load a Delta table that does not exist
    ("Error loading deltatable") — so the filter reported every value as still
    available. Fall back to the MultiQC registry, which is what actually
    decides the question.
    """
    for m in dashboard_data.get("stored_metadata") or []:
        if str(m.get("dc_id")) == str(dc_id):
            dc_type = ((m.get("dc_config") or {}).get("type") or "").lower()
            if dc_type:
                return dc_type == "multiqc"
            if m.get("component_type") == "multiqc":
                return True

    from depictio.api.v1.db import multiqc_collection as _mc

    try:
        return (
            _mc.count_documents(
                {"data_collection_id": {"$in": [str(dc_id), ObjectId(str(dc_id))]}}, limit=1
            )
            > 0
        )
    except Exception as exc:  # a registry hiccup must not blank the funnel
        logger.debug(f"funnel: multiqc lookup failed for {dc_id}: {exc}")
        return False


def _funnel_multiqc_canonical_universe(dc_id: str) -> tuple[list[str], dict[str, list[str]]]:
    """Canonical sample list + mappings for a MultiQC DC (option universe)."""
    from depictio.api.v1.db import multiqc_collection as _mc

    mappings: dict[str, list[str]] = {}
    canonical: list[str] = []
    seen: set[str] = set()
    try:
        for rep in _mc.find(
            {"data_collection_id": {"$in": [str(dc_id), ObjectId(str(dc_id))]}},
            {"metadata.sample_mappings": 1, "metadata.canonical_samples": 1},
        ):
            md = rep.get("metadata") or {}
            for k, vlist in (md.get("sample_mappings") or {}).items():
                bucket = mappings.setdefault(str(k), [])
                for v in vlist or []:
                    sv = str(v)
                    if sv not in bucket:
                        bucket.append(sv)
                if str(k) not in seen:
                    seen.add(str(k))
                    canonical.append(str(k))
            for s in md.get("canonical_samples") or []:
                if str(s) not in seen:
                    seen.add(str(s))
                    canonical.append(str(s))
    except Exception as e:
        logger.debug(f"funnel: multiqc universe fetch failed for {dc_id}: {e}")
    return canonical, mappings


def _funnel_target_values(
    dashboard_data: dict,
    project_id: Any,
    access_token: str | None,
    target_meta: dict,
    remaining_filters: list[dict],
) -> dict:
    """Available values of one interactive component's column under the
    current filter state MINUS that component's own selection.

    Returns a dict with ``status`` one of:
      - ``unrestricted``: no other active filter reaches this DC — every value
        is available, no query was run;
      - ``ok``: ``values`` holds the surviving values (may be empty);
      - ``unsupported`` / ``error``: no funnel information for this component.
    """
    dc_id = str(target_meta.get("dc_id") or "")
    column = str(target_meta.get("column_name") or "")
    if not dc_id or not column:
        return {"status": "unsupported"}

    if _funnel_is_multiqc_dc(dashboard_data, dc_id):
        # MultiQC DCs have no Delta table; their sample filter options are the
        # canonical sample IDs. Reuse the sample-filter resolution (which
        # already intersects every other constraint) and map the surviving
        # variants back onto the canonical option list.
        pseudo_component = {
            "index": target_meta.get("index"),
            "dc_id": dc_id,
            "wf_id": target_meta.get("wf_id"),
        }
        resolved = _resolve_multiqc_sample_filter(
            dashboard_data, pseudo_component, remaining_filters
        )
        if resolved is None:
            return {"status": "unrestricted"}
        resolved_set = {str(s) for s in resolved}
        canonical, mappings = _funnel_multiqc_canonical_universe(dc_id)
        available = [c for c in canonical if ({c, *(mappings.get(c) or [])} & resolved_set)]
        return {
            "status": "ok",
            "values": available[:FUNNEL_MAX_VALUES],
            "truncated": len(available) > FUNNEL_MAX_VALUES,
        }

    # Link resolution can raise LinkResolutionError (timeout, upstream HTTP
    # error). This endpoint answers every registered component in one batch, so
    # letting it escape would 500 the whole batch over one slow link and blank
    # a decorative feature dashboard-wide.
    try:
        merged = _resolve_link_filters_cached(
            filters=remaining_filters,
            target_dc_id=dc_id,
            project_id=project_id,
            access_token=access_token,
            component_type="funnel",
        )
    except Exception as e:
        logger.warning(f"funnel: link resolution failed for {dc_id}:{column}: {e}")
        return {"status": "error"}

    filter_metadata = _build_filter_metadata(
        [f for f in merged if str((f.get("metadata") or {}).get("dc_id") or "") == dc_id]
    )
    if not filter_metadata:
        return {"status": "unrestricted"}

    wf_id = target_meta.get("wf_id")
    if not wf_id:
        return {"status": "unsupported"}

    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    try:
        df = load_deltatable_lite(
            workflow_id=wf_id if isinstance(wf_id, ObjectId) else ObjectId(str(wf_id)),
            data_collection_id=dc_id,
            metadata=filter_metadata,
            init_data=_funnel_init_data(dashboard_data, dc_id),
            select_columns=[column],
        )
    except Exception as e:
        logger.warning(f"funnel: value computation failed for {dc_id}:{column}: {e}")
        return {"status": "error"}

    if column not in df.columns:
        return {"status": "unsupported"}
    distinct = _funnel_distinct_values(df, column)
    return {"status": "ok", "values": distinct["values"], "truncated": distinct["truncated"]}


def _funnel_distinct_values(df: Any, column: str) -> dict:
    """Distinct non-null values of ``column`` in ``df``, as sorted strings.

    ``count`` is the full distinct count; ``values`` is capped at
    ``FUNNEL_MAX_VALUES`` and ``truncated`` says whether the cap cut it.
    """
    values = sorted({str(v) for v in df[column].drop_nulls().unique().to_list()})
    return {
        "count": len(values),
        "values": values[:FUNNEL_MAX_VALUES],
        "truncated": len(values) > FUNNEL_MAX_VALUES,
    }


def _funnel_stage_counts(
    dashboard_data: dict,
    project_id: Any,
    access_token: str | None,
    active_filters: list[dict],
    stage_dcs: list[str],
    stage_column: str | None = None,
) -> tuple[dict[str, int | None], list[dict], dict | None] | None:
    """Cumulative row counts per DC as each active filter is applied in turn.

    Returns ``(initial_rows_by_dc, stages, initial_values)`` where each stage
    carries the filter it added and the per-DC row counts after applying
    filters[0..k]. ``None`` counts mark DCs whose load failed at that stage.

    ``stage_column`` is column mode, with ``stage_dcs`` narrowed to the one DC
    that carries it: every load is projected onto that column, and each stage
    also carries ``values``, the column's distinct values after that stage
    (``_funnel_distinct_values``). ``initial_values`` is the same for the
    unfiltered state, and ``None`` outside column mode. Returns ``None`` when
    the unfiltered frame loads without that column, so the caller can report it
    unsupported.
    """
    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    stored_meta_index = {
        str(m.get("index")): m for m in (dashboard_data.get("stored_metadata") or [])
    }

    def load_stage(dc_id: str, cumulative: list[dict]) -> Any:
        # As in _funnel_target_values: a raised LinkResolutionError here would
        # abort the whole batch, so a failed stage degrades to an unknown count.
        try:
            merged = _resolve_link_filters_cached(
                filters=cumulative,
                target_dc_id=dc_id,
                project_id=project_id,
                access_token=access_token,
                component_type="funnel",
            )
        except Exception as e:
            logger.warning(f"funnel: link resolution failed for stage on {dc_id}: {e}")
            return None

        filter_metadata = _build_filter_metadata(
            [f for f in merged if str((f.get("metadata") or {}).get("dc_id") or "") == dc_id]
        )
        wf_id = None
        for m in dashboard_data.get("stored_metadata") or []:
            if str(m.get("dc_id")) == dc_id and m.get("wf_id"):
                wf_id = m.get("wf_id")
                break
        if not wf_id:
            return None
        try:
            return load_deltatable_lite(
                workflow_id=wf_id if isinstance(wf_id, ObjectId) else ObjectId(str(wf_id)),
                data_collection_id=dc_id,
                metadata=filter_metadata,
                init_data=_funnel_init_data(dashboard_data, dc_id),
                select_columns=[stage_column] if stage_column else None,
            )
        except Exception as e:
            logger.debug(f"funnel: stage count failed for {dc_id}: {e}")
            return None

    initial: dict[str, int | None] = {}
    initial_values: dict | None = None
    for dc in stage_dcs:
        df = load_stage(dc, [])
        if df is None:
            initial[dc] = None
            continue
        if stage_column:
            # The loader drops projected columns the schema lacks rather than
            # raising, so a missing column shows up here as an absent one.
            if stage_column not in df.columns:
                return None
            initial_values = _funnel_distinct_values(df, stage_column)
        initial[dc] = int(df.height)

    stages: list[dict] = []
    for k, f in enumerate(active_filters[:FUNNEL_MAX_STAGES]):
        cumulative = active_filters[: k + 1]
        meta = stored_meta_index.get(str(f.get("index") or "")) or {}
        rows_by_dc: dict[str, int | None] = {}
        stage_values: dict | None = None
        for dc in stage_dcs:
            df = load_stage(dc, cumulative)
            rows_by_dc[dc] = None if df is None else int(df.height)
            if stage_column and df is not None and stage_column in df.columns:
                stage_values = _funnel_distinct_values(df, stage_column)
        stage = {
            "index": f.get("index"),
            "label": meta.get("title") or meta.get("column_name") or f.get("column_name"),
            "column_name": f.get("column_name") or meta.get("column_name"),
            "dc_id": str(meta.get("dc_id") or (f.get("metadata") or {}).get("dc_id") or ""),
            "value": f.get("value"),
            "rows_by_dc": rows_by_dc,
        }
        if stage_column:
            stage["values"] = stage_values
        stages.append(stage)
    return initial, stages, initial_values


def _funnel_stage_column(raw: Any, stage_dcs: list[str]) -> tuple[str, str] | None:
    """The request's ``stage_column`` as ``(dc_id, column_name)``, or ``None``.

    Only a DC the overview already charts qualifies: anything else (a MultiQC
    DC, a DC no component on this tab reads, a malformed body) is refused
    rather than loaded.
    """
    if not isinstance(raw, dict):
        return None
    dc_id = str(raw.get("dc_id") or "")
    column = raw.get("column_name")
    if dc_id not in stage_dcs or not isinstance(column, str) or not column.strip():
        return None
    return dc_id, column


@dashboards_endpoint_router.post("/funnel_values/{dashboard_id}")
def funnel_values_endpoint(
    dashboard_id: PyObjectId,
    request: dict,
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """Compute funnel-filtering data for the React viewer (issue #939).

    For each requested interactive component, answers: given every OTHER
    active filter (the component's own selection excluded — a value you
    already picked must never grey itself out), which of this component's
    values still lead to a non-empty result set? Cross-DC filters are
    translated through the project's DC links exactly like figure/table
    renders do (``_resolve_link_filters_cached``), so the funnel works across
    linked data collections.

    Request body:
        {
            "filters": [...],                # current filter list (viewer shape)
            "target_indexes": ["...", ...],  # interactive components to compute
            "include_stages": bool,          # also compute the funnel overview
            "stage_column": {"dc_id": str, "column_name": str}  # optional, column mode
        }

    Response:
        {
            "targets": {"<index>": {"status": "ok"|"unrestricted"|"unsupported"|"error",
                                     "column": str, "dc_id": str,
                                     "values": [...], "truncated": bool}},
            "stages": [...] | None,          # cumulative per-DC row counts
            "initial_rows_by_dc": {...} | None,
            "dc_labels": {"<dc_id>": str},
            "filter_count": int
        }

    Column mode: when the request sends ``stage_column``, the response also
    carries ``stage_column_status`` ("ok"|"unsupported"), ``stage_column``
    (the column charted, or None), ``initial_values`` and ``stage_dcs`` (every
    DC the overview can chart). On "ok", stages cover that one DC and each
    carries ``values: {"count", "values", "truncated"}``; on "unsupported",
    the stages are the plain per-DC counts. Without ``stage_column`` the
    response is unchanged.
    """
    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")

    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")

    filters = request.get("filters") or []
    target_indexes = [str(i) for i in (request.get("target_indexes") or [])][:FUNNEL_MAX_TARGETS]
    include_stages = bool(request.get("include_stages", False))

    active_filters = [f for f in filters if _funnel_filter_is_active(f)]
    from depictio.api.v1.region_scope import scope_region_filters

    # Indexed over the whole tab FAMILY, not this document alone. A persistent
    # filter section is declared on one tab and rendered on every tab of the
    # family, so on any other tab its components are absent from this
    # dashboard's `stored_metadata`: they were answered "unsupported", which
    # the viewer reads as "no constraint" and shows every value as still
    # available — on precisely the filters a reader is most likely to be
    # narrowing. Floating components (the map panel) have the same shape and
    # the same problem. `_funnel_init_data` already falls back to the Delta
    # registry, so a foreign component's DC still resolves.
    stored_meta_index: dict[str, dict] = {}
    try:
        _, family_tabs = _resolve_tab_family(
            dashboard_id, current_user, {"stored_metadata": 1, "tab_order": 1}
        )
    except HTTPException:
        family_tabs = []
    for tab in family_tabs:
        for m in tab.get("stored_metadata") or []:
            index = str(m.get("index") or "")
            if index and index not in stored_meta_index:
                stored_meta_index[index] = m
    # This tab wins any collision: the component it owns is the one on screen.
    for m in dashboard_data.get("stored_metadata") or []:
        index = str(m.get("index") or "")
        if index:
            stored_meta_index[index] = m

    targets: dict[str, dict] = {}
    for index in target_indexes:
        meta = stored_meta_index.get(index)
        if not meta or meta.get("component_type") != "interactive":
            targets[index] = {"status": "unsupported"}
            continue
        remaining = [f for f in active_filters if str(f.get("index") or "") != index]
        # A locus navigator's region does not narrow a sidebar selector (a
        # contig picker would offer one contig) unless it opts in, same rule
        # as cards (``region_scope``).
        remaining = scope_region_filters(remaining, "interactive", meta)
        result = _funnel_target_values(dashboard_data, project_id, access_token, meta, remaining)
        result.setdefault("column", meta.get("column_name"))
        result.setdefault("dc_id", str(meta.get("dc_id") or ""))
        targets[index] = result

    stages = None
    initial_rows_by_dc = None
    dc_labels: dict[str, str] = {}
    raw_stage_column = request.get("stage_column")
    # Column-mode keys, added only for callers that asked for column mode.
    stage_column_fields: dict[str, Any] = {}
    if raw_stage_column is not None:
        stage_column_fields = {
            "stage_column_status": "unsupported",
            "stage_column": None,
            "initial_values": None,
            "stage_dcs": [],
        }
    if include_stages:
        # The DCs worth charting: every delta-backed DC referenced by data
        # components or active filters. MultiQC DCs are skipped — they have no
        # row-level Delta table to count.
        stage_dcs: list[str] = []
        seen_dcs: set[str] = set()
        data_types = {"figure", "table", "map", "image", "card", "interactive"}
        for m in dashboard_data.get("stored_metadata") or []:
            dc = str(m.get("dc_id") or "")
            if not dc or dc in seen_dcs or m.get("component_type") not in data_types:
                continue
            if _funnel_is_multiqc_dc(dashboard_data, dc):
                continue
            seen_dcs.add(dc)
            stage_dcs.append(dc)

        column_counts = None
        if raw_stage_column is not None:
            stage_column_fields["stage_dcs"] = stage_dcs
            column = _funnel_stage_column(raw_stage_column, stage_dcs)
            if column is not None:
                column_dc, column_name = column
                column_counts = _funnel_stage_counts(
                    dashboard_data,
                    project_id,
                    access_token,
                    active_filters,
                    [column_dc],
                    stage_column=column_name,
                )
                if column_counts is not None:
                    stage_column_fields.update(
                        stage_column_status="ok",
                        stage_column={"dc_id": column_dc, "column_name": column_name},
                        initial_values=column_counts[2],
                    )

        # A refused column still gets the plain overview, so the client can
        # keep drawing something while it tells the reader why.
        counts = column_counts or _funnel_stage_counts(
            dashboard_data, project_id, access_token, active_filters, stage_dcs
        )
        if counts is not None:  # the rows overview always returns counts
            initial_rows_by_dc, stages, _ = counts

        # Human-readable DC names for the funnel view.
        try:
            project_doc = projects_collection.find_one({"_id": ObjectId(str(project_id))})
            for wf in (project_doc or {}).get("workflows", []) or []:
                for dc in wf.get("data_collections", []) or []:
                    dc_labels[str(dc.get("_id"))] = str(
                        dc.get("data_collection_tag") or dc.get("tag") or dc.get("_id")
                    )
        except Exception as e:
            logger.debug(f"funnel: dc label lookup failed: {e}")

    return {
        "targets": targets,
        "stages": stages,
        "initial_rows_by_dc": initial_rows_by_dc,
        "dc_labels": dc_labels,
        "filter_count": len(active_filters),
        **stage_column_fields,
    }


# ============================================================================
# Data time travel: filter options and what each collection shows
# ============================================================================

#: Most distinct values one option list returns, as ``/deltatables/unique_values``.
_FILTER_OPTIONS_LIMIT = 1000


def _viewable_dashboard(dashboard_id: PyObjectId, current_user: User) -> dict:
    """The dashboard document, 404 when unknown and 403 without viewer access."""
    dashboard_data = dashboards_collection.find_one({"dashboard_id": dashboard_id})
    if not dashboard_data:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found.")
    project_id = dashboard_data.get("project_id")
    if not project_id or not check_project_permission(project_id, current_user, "viewer"):
        raise HTTPException(status_code=403, detail="Permission denied.")
    return dashboard_data


def _latest_column_spec(dc_id: str, column: str) -> dict[str, Any] | None:
    """The newest complete aggregation's spec entry for one column, as
    ``{type, specs}``. A finalize still pending has no specs yet."""
    from depictio.api.v1.db import deltatables_collection

    doc = deltatables_collection.find_one(
        {"data_collection_id": ObjectId(dc_id)}, {"aggregation": 1}
    )
    aggregations = (doc or {}).get("aggregation") or []
    raw = (latest_complete_aggregation(aggregations) or {}).get("aggregation_columns_specs")
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict) and entry.get("name") == column:
                return {"type": entry.get("type"), "specs": entry.get("specs") or {}}
        return None
    if isinstance(raw, dict) and isinstance(raw.get(column), dict):
        # Legacy dict shape: the column's specs, its type among them.
        specs = raw[column]
        return {"type": specs.get("type"), "specs": specs}
    return None


def _range_from_spec(entry: dict[str, Any] | None) -> dict[str, Any]:
    """``{min, max, dtype, unique}`` from a column's spec entry, as the viewer reads it."""
    specs = (entry or {}).get("specs") or {}

    def _number(value: Any) -> Any:
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    return {
        "min": _number(specs.get("min")),
        "max": _number(specs.get("max")),
        "dtype": (entry or {}).get("type"),
        "unique": _number(specs.get("unique")),
    }


def _computed_filter_options(
    *,
    dc_id: str,
    dc_info: dict[str, Any],
    column: str,
    kind: str,
    filter_expr: str | None,
    limit: int,
    delta_version: int | None,
    order_by: str | None = None,
    search: str | None = None,
) -> dict[str, Any]:
    """Filter options read from the collection itself, at ``delta_version``.

    The path for a pinned read, and for a range narrowed by ``filter_expr``
    (the precomputed specs describe the whole latest commit only). Cached
    under a key salted with the pin, so a historical option list is never
    filed under, nor served from, the live one. ``search`` narrows the unique
    list like ``GET /deltatables/unique_values`` does, and is part of the key.
    """
    import polars as pl

    from depictio.api.cache import get_cache
    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import _version_salt_for, open_deltatable_scan
    from depictio.api.v1.endpoints.deltatables_endpoints.utils import (
        _legacy_type_name,
        _polars_type_name,
    )
    from depictio.models.components.filter_expr import build_filter_expr, validate_filter_expr

    salt = _version_salt_for(dc_id, delta_version)
    # The search is part of the key, length-prefixed so no search string can
    # read as another segment of the key: one query's answer is never served
    # for another's.
    cache_key = (
        # v2: a unique list now carries `truncated`; an entry cached before
        # it must not be served as a complete list.
        f"filter_options_v2_{kind}_{dc_id}_{column}_{limit}_{filter_expr or 'nofilter'}_{salt}"
        + (f"_by{len(order_by)}_{order_by}" if order_by else "")
        + (f"_search{len(search)}_{search}" if search else "")
    )
    try:
        cached = get_cache().get(cache_key)
        if cached is not None:
            return cached
    except Exception as exc:  # the cache is an optimisation, never a dependency
        logger.debug(f"filter_options: cache read failed for {cache_key}: {exc}")

    dc_type = dc_info.get("dc_type") or "table"
    if delta_version is not None and versioning._classify_dc(dc_type) != "delta":
        # Checked here because the scan builder swallows the ValueError a pin on
        # a collection with no commit log raises, which would surface as a 500.
        raise HTTPException(
            status_code=400,
            detail=f"Time travel is not available for '{dc_type}' collections: they have "
            "no commit log.",
        )

    deltatable = deltatables_collection.find_one(
        {"data_collection_id": ObjectId(dc_id)}, {"delta_table_location": 1}
    )
    location = (deltatable or {}).get("delta_table_location")
    if not location:
        raise HTTPException(status_code=404, detail=f"No Delta table for data collection {dc_id}.")

    scan = open_deltatable_scan(
        workflow_id=str(dc_info.get("workflow_id")),
        data_collection_id=dc_id,
        init_data={dc_id: {"delta_location": location, "dc_type": dc_type, "size_bytes": 0}},
        delta_version=delta_version,
    )
    if scan is None:
        raise HTTPException(status_code=500, detail=f"Could not read data collection {dc_id}.")

    try:
        schema = scan.collect_schema()
        if column not in schema.names():
            raise HTTPException(
                status_code=404,
                detail=f"Column '{column}' not found in data collection {dc_id}.",
            )
        if filter_expr:
            try:
                validate_filter_expr(filter_expr)
                scan = scan.filter(build_filter_expr(filter_expr))
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Invalid filter_expr: {exc}")

        if kind == "unique":
            from depictio.api.v1.endpoints.deltatables_endpoints.routes import (
                closest_matches_first,
            )
            from depictio.models.components.value_order import order_values

            if search:
                # Applied before the unique so the limit caps the matches, not
                # the whole column: a value past where an unsearched list was
                # cut can still be found. Nulls never match, which the reads
                # drop anyway.
                scan = scan.filter(
                    pl.col(column)
                    .cast(pl.Utf8)
                    .str.to_lowercase()
                    .str.contains(search.lower(), literal=True)
                )
            keys: dict[str, Any] | None = None
            if order_by and order_by != column:
                if order_by not in schema.names():
                    raise HTTPException(
                        status_code=404,
                        detail=f"Column '{order_by}' not found in data collection {dc_id}.",
                    )
                pairs = (
                    closest_matches_first(
                        scan.select(column, order_by)
                        # A null is not a value: it must not eat a slot the
                        # limit counts.
                        .filter(pl.col(column).is_not_null())
                        .group_by(column)
                        .agg(pl.col(order_by).min().alias("_order_key")),
                        column,
                        search,
                    )
                    .limit(limit + 1)
                    .collect()
                )
                keys = {
                    str(v): k
                    for v, k in zip(pairs[column].to_list(), pairs["_order_key"].to_list())
                    if v is not None
                }
                unique_values = list(keys)
            else:
                # Nulls go before the limit: one must not take a counted slot.
                unique_values = (
                    closest_matches_first(scan.select(column).drop_nulls().unique(), column, search)
                    .limit(limit + 1)
                    .collect()[column]
                    .to_list()
                )
            # One value past ``limit`` was read to tell exactly ``limit``
            # matches from more, the same contract as unique_values.
            truncated = len(unique_values) > limit
            unique_values = unique_values[:limit]
            result: dict[str, Any] = {
                "column": column,
                "values": order_values(unique_values, keys),
                "truncated": truncated,
            }
        else:
            dtype = schema[column]
            base = pl.col(column)
            if dtype in (pl.Float32, pl.Float64):
                base = base.fill_nan(None)  # as the precomputed specs count NaN
            row = (
                scan.select(
                    base.min().alias("min"),
                    base.max().alias("max"),
                    base.drop_nulls().n_unique().alias("unique"),
                    pl.col(column).null_count().alias("nulls"),
                )
                .collect()
                .row(0, named=True)
            )
            numeric = dtype.is_numeric()
            # The type name the latest specs recorded wins when it still fits
            # this commit's dtype, so the slider reads the column as it does
            # live; otherwise the commit's own.
            names = {_polars_type_name(dtype), _legacy_type_name(dtype, bool(row["nulls"]))}
            recorded = (_latest_column_spec(dc_id, column) or {}).get("type")
            result = {
                "min": row["min"] if numeric else None,
                "max": row["max"] if numeric else None,
                "dtype": recorded if recorded in names else _polars_type_name(dtype),
                "unique": int(row["unique"]),
            }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"filter_options: reading {column} of {dc_id} failed: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to read filter options: {exc}")

    try:
        get_cache().set(cache_key, result)
    except Exception as exc:
        logger.debug(f"filter_options: cache write failed for {cache_key}: {exc}")
    return result


@dashboards_endpoint_router.post("/filter_options/{dashboard_id}")
async def filter_options_endpoint(
    dashboard_id: PyObjectId,
    request: dict,
    current_user: User = Depends(get_user_or_anonymous),
):
    """The options an interactive filter offers, at the data version in effect.

    A filter's option list read today's data while the tiles beside it showed a
    pinned version: a variety select offered values the pinned data does not
    hold, and picking one emptied every chart.

    Request body:
        {"dc_id": str, "column": str, "kind": "unique" | "range",
         "filter_expr": str (optional), "order_by": str (optional, unique only),
         "search": str (optional, unique only: a literal, case-insensitive
                       substring match, at most 200 characters, empty = none),
         "as_of_version": str, "data_versions": {"<dc_id>": int | null}}

    Response, the shapes ``GET /deltatables/unique_values/{dc}`` and a column's
    ``/deltatables/specs/{dc}`` entry give:
        unique: {"column": str, "values": [str, ...], "truncated": bool}
        range:  {"min": number | null, "max": number | null,
                 "dtype": str | null, "unique": int | null}

    Viewer permission on the dashboard; ``dc_id`` must belong to its project
    (404 otherwise). The pins resolve exactly as a render's do (``_data_pins``,
    with the same 400s). Unpinned, the answer comes from the paths the viewer
    used before, cache included.
    """
    dc_id = request.get("dc_id")
    column = request.get("column")
    kind = request.get("kind")
    filter_expr = request.get("filter_expr") or None
    order_by = request.get("order_by") or None
    search = request.get("search")
    if not isinstance(dc_id, str) or not dc_id or not isinstance(column, str) or not column:
        raise HTTPException(status_code=400, detail="dc_id and column are required.")
    if kind not in ("unique", "range"):
        raise HTTPException(status_code=400, detail="kind must be 'unique' or 'range'.")
    if filter_expr is not None and not isinstance(filter_expr, str):
        raise HTTPException(status_code=400, detail="filter_expr must be a string.")
    if order_by is not None and not isinstance(order_by, str):
        raise HTTPException(status_code=400, detail="order_by must be a string.")
    if search is not None:
        if not isinstance(search, str):
            raise HTTPException(status_code=400, detail="search must be a string.")
        search = search.strip()
        if len(search) > 200:
            raise HTTPException(status_code=400, detail="search must be at most 200 characters.")
        # Empty or whitespace-only means no search, like on unique_values.
        search = search or None

    def _resolve() -> tuple[dict[str, Any], int | None]:
        dashboard_data = _viewable_dashboard(dashboard_id, current_user)
        dc_info = _project_collections(dashboard_data.get("project_id")).get(dc_id)
        if dc_info is None:
            raise HTTPException(
                status_code=404,
                detail=f"Data collection {dc_id} is not part of this dashboard's project.",
            )
        return dc_info, _data_pins(request, dashboard_data).for_dc(dc_id)

    dc_info, delta_version = await run_in_threadpool(_resolve)

    if delta_version is None and kind == "unique":
        from depictio.api.v1.endpoints.deltatables_endpoints.routes import get_unique_values

        return await run_in_threadpool(
            get_unique_values,
            PyObjectId(dc_id),
            column=column,
            limit=_FILTER_OPTIONS_LIMIT,
            filter_expr=filter_expr,
            order_by=order_by,
            search=search,
            current_user=current_user,
        )
    if delta_version is None and not filter_expr:
        return _range_from_spec(await run_in_threadpool(_latest_column_spec, dc_id, column))

    return await run_in_threadpool(
        lambda: _computed_filter_options(
            dc_id=dc_id,
            dc_info=dc_info,
            column=column,
            kind=kind,
            filter_expr=filter_expr,
            limit=_FILTER_OPTIONS_LIMIT,
            delta_version=delta_version,
            order_by=order_by if kind == "unique" else None,
            search=search if kind == "unique" else None,
        )
    )


_TEXT_MATCHES_LIMIT = 100


def _text_filter_matches(
    *,
    dc_id: str,
    dc_info: dict[str, Any],
    column: str,
    value: Any,
    case_sensitive: Any,
    match_mode: Any,
    filter_expr: str | None,
    limit: int,
    delta_version: int | None,
) -> dict[str, Any]:
    """The distinct values of ``column`` a TextInput ``value`` keeps.

    Counted with the predicate the filter itself applies
    (``text_filter_predicate``), so the list is what the dashboard will show and
    not a second regex dialect's idea of it. A value that is empty or does not
    compile filters nothing: every value is returned as matching, as the
    dashboard would show them.
    """
    import polars as pl

    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import (
        is_valid_text_pattern,
        open_deltatable_scan,
        text_filter_predicate,
    )
    from depictio.models.components.filter_expr import build_filter_expr, validate_filter_expr

    dc_type = dc_info.get("dc_type") or "table"
    if delta_version is not None and versioning._classify_dc(dc_type) != "delta":
        raise HTTPException(
            status_code=400,
            detail=f"Time travel is not available for '{dc_type}' collections: they have "
            "no commit log.",
        )
    deltatable = deltatables_collection.find_one(
        {"data_collection_id": ObjectId(dc_id)}, {"delta_table_location": 1}
    )
    location = (deltatable or {}).get("delta_table_location")
    if not location:
        raise HTTPException(status_code=404, detail=f"No Delta table for data collection {dc_id}.")
    scan = open_deltatable_scan(
        workflow_id=str(dc_info.get("workflow_id")),
        data_collection_id=dc_id,
        init_data={dc_id: {"delta_location": location, "dc_type": dc_type, "size_bytes": 0}},
        delta_version=delta_version,
    )
    if scan is None:
        raise HTTPException(status_code=500, detail=f"Could not read data collection {dc_id}.")

    schema = scan.collect_schema()
    if column not in schema.names():
        raise HTTPException(
            status_code=404, detail=f"Column '{column}' not found in data collection {dc_id}."
        )
    if filter_expr:
        try:
            validate_filter_expr(filter_expr)
            scan = scan.filter(build_filter_expr(filter_expr))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid filter_expr: {exc}")

    # Collected once: the count, the total and the listed values all come from
    # the same distinct set, so the column is scanned a single time.
    distinct = (
        scan.select(pl.col(column).cast(pl.Utf8, strict=False).alias("v"))
        .drop_nulls()
        .unique()
        .collect()
    )
    total = distinct.height
    predicate = text_filter_predicate("v", value, case_sensitive, match_mode, dtype=pl.String)
    matching = distinct if predicate is None else distinct.filter(predicate)
    count = matching.height
    values = matching.sort("v").head(limit)["v"].to_list()
    return {
        "column": column,
        "total": total,
        "matching": count,
        "values": values,
        "truncated": count > len(values),
        "invalid": not is_valid_text_pattern(value, match_mode),
    }


@dashboards_endpoint_router.post("/text_filter_matches/{dashboard_id}")
async def text_filter_matches_endpoint(
    dashboard_id: PyObjectId,
    request: dict,
    current_user: User = Depends(get_user_or_anonymous),
):
    """How many distinct values a TextInput pattern keeps, and which.

    Request body:
        {"dc_id": str, "column": str, "value": str, "case_sensitive": bool,
         "match_mode": "regex" | "contains", "filter_expr": str (optional),
         "limit": int (optional, default 100, at most 1000),
         "as_of_version": str, "data_versions": {"<dc_id>": int | null}}

    Response:
        {"column": str, "total": int, "matching": int, "values": [str, ...],
         "truncated": bool, "invalid": bool}

    ``total`` is the column's distinct values in the whole collection (the
    component's own ``filter_expr`` applied, the dashboard's other filters not):
    the question it answers is "what does this pattern catch", not "what is left
    on screen". Viewer permission on the dashboard; ``dc_id`` must belong to its
    project. Pins resolve as for ``filter_options``.
    """
    dc_id = request.get("dc_id")
    column = request.get("column")
    filter_expr = request.get("filter_expr") or None
    if not isinstance(dc_id, str) or not dc_id or not isinstance(column, str) or not column:
        raise HTTPException(status_code=400, detail="dc_id and column are required.")
    if filter_expr is not None and not isinstance(filter_expr, str):
        raise HTTPException(status_code=400, detail="filter_expr must be a string.")
    raw_limit = request.get("limit")
    limit = (
        min(max(int(raw_limit), 1), _FILTER_OPTIONS_LIMIT)
        if isinstance(raw_limit, int) and not isinstance(raw_limit, bool)
        else _TEXT_MATCHES_LIMIT
    )

    def _run() -> dict[str, Any]:
        dashboard_data = _viewable_dashboard(dashboard_id, current_user)
        dc_info = _project_collections(dashboard_data.get("project_id")).get(dc_id)
        if dc_info is None:
            raise HTTPException(
                status_code=404,
                detail=f"Data collection {dc_id} is not part of this dashboard's project.",
            )
        return _text_filter_matches(
            dc_id=dc_id,
            dc_info=dc_info,
            column=column,
            value=request.get("value"),
            case_sensitive=request.get("case_sensitive"),
            match_mode=request.get("match_mode"),
            filter_expr=filter_expr,
            limit=limit,
            delta_version=_data_pins(request, dashboard_data).for_dc(dc_id),
        )

    return await run_in_threadpool(_run)


def _compare_frame(
    *,
    dc_id: str,
    dc_info: dict[str, Any],
    y_column: str | None,
    groups: list[dict],
    delta_version: int | None,
) -> Any:
    """The rows a comparison reads: the measure and the columns the groups name."""
    import polars as pl

    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import open_deltatable_scan
    from depictio.api.v1.services.figure.groups import group_source_columns

    dc_type = dc_info.get("dc_type") or "table"
    if versioning._classify_dc(dc_type) != "delta":
        raise HTTPException(
            status_code=400,
            detail=f"A comparison needs a table; '{dc_type or 'unknown'}' collections are not.",
        )
    deltatable = deltatables_collection.find_one(
        {"data_collection_id": ObjectId(dc_id)}, {"delta_table_location": 1}
    )
    location = (deltatable or {}).get("delta_table_location")
    if not location:
        raise HTTPException(status_code=404, detail=f"No Delta table for data collection {dc_id}.")
    scan = open_deltatable_scan(
        workflow_id=str(dc_info.get("workflow_id")),
        data_collection_id=dc_id,
        init_data={dc_id: {"delta_location": location, "dc_type": dc_type, "size_bytes": 0}},
        delta_version=delta_version,
    )
    if scan is None:
        raise HTTPException(status_code=500, detail=f"Could not read data collection {dc_id}.")
    schema = scan.collect_schema()
    if y_column is not None:
        if y_column not in schema.names():
            raise HTTPException(
                status_code=404, detail=f"Column '{y_column}' not found in data collection {dc_id}."
            )
        if not schema[y_column].is_numeric():
            raise HTTPException(status_code=400, detail=f"Column '{y_column}' is not numeric.")
    wanted = [
        c
        for c in (group_source_columns(groups) | ({y_column} if y_column else set()))
        if c in schema.names()
    ]
    return scan.select([pl.col(c) for c in wanted]).collect()


@dashboards_endpoint_router.post("/compare_figure/{dashboard_id}")
async def compare_figure_endpoint(
    dashboard_id: PyObjectId,
    request: dict,
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """A temporary figure comparing one measure across a reader's label (#1376).

    Request body (nothing else is accepted; see
    ``services.figure.compare.sanitize_compare_request``):
        {"type": "box" | "violin" | "bar" | "count", "dc_id": str,
         "y_column": str (a numeric column; unused by "count"),
         "groups": [{"name", "column_name", "values", "color", "dc_id"}, ...],
         "theme": "light" | "dark",
         "as_of_version": str, "data_versions": {"<dc_id>": int | null}}

    Response: ``{"figure": <plotly dict>, "metadata": {type, rows, group_status}}``.

    Read-only and session-bound: nothing is stored and the dashboard definition
    never changes. The body never carries a figure, a component definition or
    code; the server draws the figure itself. Viewer permission on the dashboard;
    ``dc_id`` must belong to its project. The groups are pointed at ``dc_id``
    through the project's declared links, like any figure's, and the pins resolve
    as for ``filter_options``.
    """
    from depictio.api.v1.services.figure.compare import (
        CompareRequestError,
        build_compare_figure,
        sanitize_compare_request,
    )

    try:
        params = sanitize_compare_request(request)
    except CompareRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    dc_id = params["dc_id"]

    def _run() -> dict[str, Any]:
        dashboard_data = _viewable_dashboard(dashboard_id, current_user)
        project_id = dashboard_data.get("project_id")
        dc_info = _project_collections(project_id).get(dc_id)
        if dc_info is None:
            raise HTTPException(
                status_code=404,
                detail=f"Data collection {dc_id} is not part of this dashboard's project.",
            )
        groups, status = _resolve_group_defs(
            params["groups"], dc_id, project_id, access_token, "figure"
        )
        frame = _compare_frame(
            dc_id=dc_id,
            dc_info=dc_info,
            y_column=params["y_column"],
            groups=groups,
            delta_version=_data_pins(request, dashboard_data).for_dc(dc_id),
        )
        figure = build_compare_figure(
            frame, params["type"], params["y_column"], groups, params["theme"]
        )
        return {
            "figure": figure,
            "metadata": {"type": params["type"], "rows": frame.height, "group_status": status},
        }

    return await run_in_threadpool(_run)


@dashboards_endpoint_router.post("/resolve_groups/{dashboard_id}")
async def resolve_groups_endpoint(
    dashboard_id: PyObjectId,
    request: dict,
    current_user: User = Depends(get_user_or_anonymous),
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """Selection groups translated onto one data collection, for a client-side recolour.

    Figures, cards and tables get their groups translated server side as part
    of their render. An advanced viz recolours its points in the browser by
    matching the group's values against its own point keys, so a group captured
    on another collection (guide sequences, on a tab whose points are
    libraries) matched nothing and the tile read "not grouped". This runs the
    same translation (``_resolve_group_defs``, through the project's declared
    links) and hands the rewritten groups back.

    Request body:
        {"dc_id": str, "groups": [{"name", "column_name", "values", "color",
                                    "dc_id"}, ...]}

    Response:
        {"groups": [<group rewritten to dc_id's column and values>, ...],
         "status": [<one verdict per input group, see resolve_group_defs_for_dc>]}

    A group that cannot reach ``dc_id`` is absent from ``groups`` and says why
    in ``status``. Viewer permission on the dashboard; ``dc_id`` must belong to
    its project.

    With ``"component_id"``, groups of runs (on ``depictio_run_id``, the
    Overlay of "What's new") are rewritten to the ids the component matches
    its marks by: its id role (``sample_id_col``, ``feature_id_col``, ...),
    the ids whose rows came from those runs. A component whose ids each carry
    rows of several runs gets none of them back (``runs_ambiguous``).
    """
    from depictio.api.v1.deltatables_utils import RUN_ID_COLUMN
    from depictio.api.v1.services.figure.groups import sanitize_group_defs

    dc_id = request.get("dc_id")
    if not isinstance(dc_id, str) or not dc_id:
        raise HTTPException(status_code=400, detail="dc_id is required.")
    group_defs = sanitize_group_defs(request.get("groups"))
    component_id = request.get("component_id")

    def _run() -> dict[str, Any]:
        dashboard_data = _viewable_dashboard(dashboard_id, current_user)
        project_id = dashboard_data.get("project_id")
        if dc_id not in _project_collections(project_id):
            raise HTTPException(
                status_code=404,
                detail=f"Data collection {dc_id} is not part of this dashboard's project.",
            )

        # Groups of runs, as the Overlay builds them: on the run column and
        # captured on no collection (the client's `isRunGroup`). A group taken
        # on another collection's run column goes through the links instead.
        def is_run_group(g: dict) -> bool:
            return g["column_name"] == RUN_ID_COLUMN and not g.get("dc_id")

        run_defs = [g for g in group_defs if is_run_group(g)]
        by_runs = (
            _run_groups_for_component(dashboard_data, component_id, dc_id, run_defs)
            if run_defs and isinstance(component_id, str) and component_id
            else None
        )
        if by_runs is None:
            # No answer for the runs: they resolve as any other group.
            resolved, status = _resolve_group_defs(
                group_defs, dc_id, project_id, access_token, "advanced_viz"
            )
            return {"groups": resolved, "status": status}
        run_groups, run_status = by_runs
        others = [g for g in group_defs if not is_run_group(g)]
        resolved, status = _resolve_group_defs(
            others, dc_id, project_id, access_token, "advanced_viz"
        )
        # Back in the order the groups were asked in: the first wins a mark.
        kept = {g["name"]: g for g in [*resolved, *run_groups]}
        verdicts = {v["name"]: v for v in [*status, *run_status]}
        return {
            "groups": [kept[g["name"]] for g in group_defs if g["name"] in kept],
            "status": [verdicts[g["name"]] for g in group_defs if g["name"] in verdicts],
        }

    return await run_in_threadpool(_run)


def _component_by_index(components: Any, component_id: str) -> dict | None:
    return next((c for c in components or [] if str(c.get("index")) == component_id), None)


def _family_component(dashboard_data: dict, component_id: str) -> dict | None:
    """A component of this tab, else of another tab of its family (a highlight
    draws a component of the tab it points at)."""
    component = _component_by_index(dashboard_data.get("stored_metadata"), component_id)
    if component:
        return component
    family_id = versioning.resolve_family_id(dashboard_data) or dashboard_data.get("dashboard_id")
    for tab in dashboards_collection.find(
        {"$or": [{"dashboard_id": family_id}, {"parent_dashboard_id": family_id}]},
        {"stored_metadata": 1},
    ):
        component = _component_by_index(tab.get("stored_metadata"), component_id)
        if component:
            return component
    return None


def _run_groups_for_component(
    dashboard_data: dict, component_id: str, dc_id: str, run_defs: list[dict]
) -> tuple[list[dict], list[dict]] | None:
    """Groups of runs as groups of the component's mark ids, or None when that
    cannot be said (no id role, no run column): the caller then resolves them
    as any other group."""
    from depictio.api.v1.deltatables_utils import RUN_ID_COLUMN, load_deltatable_lite
    from depictio.api.v1.services.changes.advanced_diff import key_role
    from depictio.api.v1.services.figure.groups import run_groups_to_identities

    component = _family_component(dashboard_data, component_id)
    if component is None or str(component.get("dc_id")) != dc_id or not component.get("wf_id"):
        return None
    config = component.get("config") or {}
    _role, identity = key_role(config)
    if not identity and component.get("viz_kind") == "complex_heatmap":
        # A heatmap names its rows by its index, and a matrix of samples by
        # samples names its columns by the same ids: its group strip reads them.
        identity = config.get("index_column")
    if not identity:
        return None
    try:
        frame = load_deltatable_lite(
            ObjectId(str(component["wf_id"])), dc_id, select_columns=[identity, RUN_ID_COLUMN]
        )
    except Exception as exc:
        logger.warning(f"run groups on {dc_id}: could not read {identity!r} ({exc})")
        return None
    if identity not in frame.columns or RUN_ID_COLUMN not in frame.columns:
        return None
    return run_groups_to_identities(run_defs, frame, identity, RUN_ID_COLUMN)


@dashboards_endpoint_router.post("/data_version_status/{dashboard_id}")
def data_version_status_endpoint(
    dashboard_id: PyObjectId,
    request: dict | None = Body(default=None),
    current_user: User = Depends(get_user_or_anonymous),
):
    """What each data collection of a tab family shows under a time-travel request.

    A banner saying "every value is from v3" was wrong for anything v3 could
    not pin: a collection added since, one kept live, MultiQC reports. The
    client asks this once per selection and badges what still shows live data.

    Request body: ``{"as_of_version": str, "data_versions": {"<dc_id>": int | null},
    "report_sets": {"<dc_id>": [report_id, ...] | null}}``, all optional, resolved
    exactly as a render resolves them (same 400s).

    Response:
        {"collections": [{"dc_id", "workflow_tag", "data_collection_tag",
                          "dc_type", "status": "pinned" | "live" | "not_versioned",
                          "delta_version": int | null, "reason": str | null}]}
    A pinned MultiQC collection also carries ``"report_count"``.

    One entry per collection the family's live components read, then per
    collection the version stamped that none of them reads any more. See
    ``data_versions.collection_statuses`` for the statuses and reasons.
    """
    dashboard_data = _viewable_dashboard(dashboard_id, current_user)
    family_id = versioning.resolve_family_id(dashboard_data) or dashboard_data["dashboard_id"]
    family = sorted(
        dashboards_collection.find(
            {"$or": [{"dashboard_id": family_id}, {"parent_dashboard_id": family_id}]},
            {"is_main_tab": 1, "tab_order": 1, "stored_metadata": 1},
        ),
        # Main tab first, then tab order, so the list reads as the tabs do.
        key=lambda tab: (tab.get("is_main_tab") is False, tab.get("tab_order") or 0),
    )
    referenced = referenced_dc_ids(
        [component for tab in family for component in tab.get("stored_metadata") or []]
    )
    try:
        pins = resolve_data_versions(request or {}, dashboard=dashboard_data, referenced=referenced)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    identities = _project_collections(dashboard_data.get("project_id"))
    return {"collections": collection_statuses(pins, referenced, identities)}


# Notebook export and component embeds live in their own modules but register
# on this router; the imports must come last so the helpers they borrow from
# here already exist.
import depictio.api.v1.endpoints.dashboards_endpoints.embed  # noqa: E402, F401
import depictio.api.v1.endpoints.dashboards_endpoints.notebook_export  # noqa: E402, F401
