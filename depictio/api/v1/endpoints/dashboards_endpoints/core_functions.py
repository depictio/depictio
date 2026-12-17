from types import SimpleNamespace
from typing import Any

from bson import ObjectId

from depictio.api.v1.db import dashboards_collection, projects_collection
from depictio.api.v1.permissions import (
    build_access_query,
    get_user_group_ids,
    is_internal_reader,
    is_internal_reader_id,
)
from depictio.models.models.base import PyObjectId, convert_objectid_to_str
from depictio.models.timestamps import objectid_creation_str


def sync_tab_family_permissions(
    parent_dashboard_id: PyObjectId,
    new_permissions: dict[str, Any] | None = None,
    new_is_public: bool | None = None,
) -> int:
    """Update all child tabs with parent's permissions.

    This function ensures that all child tabs of a main dashboard
    inherit the same permissions and visibility settings.

    Args:
        parent_dashboard_id: The ID of the parent (main tab) dashboard
        new_permissions: New permissions dict to apply (optional)
        new_is_public: New visibility status to apply (optional)

    Returns:
        int: Number of child tabs updated
    """
    update_fields: dict[str, Any] = {}

    if new_permissions is not None:
        update_fields["permissions"] = new_permissions
    if new_is_public is not None:
        update_fields["is_public"] = new_is_public

    if not update_fields:
        return 0

    result = dashboards_collection.update_many(
        {"parent_dashboard_id": ObjectId(parent_dashboard_id)},
        {"$set": update_fields},
    )
    return result.modified_count


def cascade_project_visibility(project_id: PyObjectId | str, is_public: bool) -> dict[str, int]:
    """Propagate a project's visibility to every dashboard it contains.

    Visibility is project-driven: `dashboard.is_public` is a derived flag kept
    in sync so listings and badges can keep reading it. Child tabs are swept
    both by the project-wide update and per tab family, because legacy child
    tabs may lack a `project_id`.

    Returns:
        dict: counts of updated dashboards and child tabs
    """
    dashboards_result = dashboards_collection.update_many(
        {"project_id": ObjectId(project_id)},
        {"$set": {"is_public": is_public}},
    )

    child_tabs_updated = 0
    main_tabs = dashboards_collection.find(
        {"project_id": ObjectId(project_id), "is_main_tab": {"$ne": False}},
        {"dashboard_id": 1},
    )
    for main_tab in main_tabs:
        child_tabs_updated += sync_tab_family_permissions(
            main_tab["dashboard_id"], new_is_public=is_public
        )

    return {
        "dashboards_updated": dashboards_result.modified_count,
        "child_tabs_updated": child_tabs_updated,
    }


def reconcile_dashboard_visibility() -> int:
    """One-shot sync of every dashboard's `is_public` flag with its project.

    Run at startup so deployments created before visibility became
    project-driven converge without operator action (dashboards were
    historically created private regardless of their project). Idempotent.

    Returns:
        int: Number of dashboards whose flag was corrected
    """
    corrected = 0
    for project in projects_collection.find({}, {"_id": 1, "is_public": 1}):
        result = dashboards_collection.update_many(
            {
                "project_id": project["_id"],
                "is_public": {"$ne": project.get("is_public", False)},
            },
            {"$set": {"is_public": project.get("is_public", False)}},
        )
        corrected += result.modified_count
    return corrected


def get_child_tabs(parent_dashboard_id: PyObjectId) -> list[dict[str, Any]]:
    """Get all child tabs for a parent dashboard, sorted by tab_order.

    Args:
        parent_dashboard_id: The ID of the parent (main tab) dashboard

    Returns:
        list: List of child tab documents sorted by tab_order
    """
    projection = {
        "_id": 1,
        "dashboard_id": 1,
        "title": 1,
        "tab_order": 1,
        "tab_icon": 1,
        "tab_icon_color": 1,
        "tab_group": 1,
        "is_main_tab": 1,
        "parent_dashboard_id": 1,
        # Include icon fields for fallback inheritance
        "icon": 1,
        "icon_color": 1,
    }

    children = list(
        dashboards_collection.find(
            {"parent_dashboard_id": ObjectId(parent_dashboard_id)},
            projection,
        ).sort("tab_order", 1)
    )

    return [convert_objectid_to_str(child) for child in children]


def reorder_child_tabs(
    parent_dashboard_id: PyObjectId,
    tab_orders: list[dict[str, Any]],
) -> int:
    """Reorder child tabs by updating their tab_order values.

    Args:
        parent_dashboard_id: The ID of the parent (main tab) dashboard
        tab_orders: List of {dashboard_id, tab_order} dicts

    Returns:
        int: Number of tabs updated
    """
    updated_count = 0

    for tab_order in tab_orders:
        dashboard_id = tab_order.get("dashboard_id")
        new_order = tab_order.get("tab_order")

        if dashboard_id is None or new_order is None:
            continue

        # Verify the tab belongs to this parent
        result = dashboards_collection.update_one(
            {
                "dashboard_id": ObjectId(dashboard_id),
                "parent_dashboard_id": ObjectId(parent_dashboard_id),
            },
            {"$set": {"tab_order": new_order}},
        )
        updated_count += result.modified_count

    return updated_count


def get_parent_dashboard_title(dashboard_dict: dict) -> str | None:
    """Get the parent dashboard title for a child tab.

    Args:
        dashboard_dict: Dashboard data dictionary (must be a child tab)

    Returns:
        Parent dashboard title, or None if not found or not a child tab
    """
    if dashboard_dict.get("is_main_tab", True):
        return None

    parent_id = dashboard_dict.get("parent_dashboard_id")
    if not parent_id:
        return None

    parent_dashboard = dashboards_collection.find_one(
        {"dashboard_id": ObjectId(str(parent_id))},
        {"title": 1},
    )
    if not parent_dashboard:
        return None

    return parent_dashboard.get("title", "Dashboard")


def family_brand_theme(dashboard_dict: dict) -> dict | None:
    """The brand a tab is drawn in: its own override, else its main tab's.

    A brand is set once for a dashboard, on its main tab, and its child tabs
    have none of their own. Without this a child tab drew in the instance
    defaults while its main tab showed the dashboard's brand. Resolved at read
    time rather than copied into each tab, so a later change on the main tab
    reaches every tab; a child's own override still wins.
    """
    own = dashboard_dict.get("brand_theme")
    if own:
        return own
    parent_id = dashboard_dict.get("parent_dashboard_id")
    if not parent_id:
        return None
    parent = dashboards_collection.find_one(
        {"dashboard_id": ObjectId(str(parent_id))},
        {"brand_theme": 1},
    )
    return (parent or {}).get("brand_theme") or None


def family_category_colors(dashboard_dict: dict) -> dict | None:
    """A child tab's main-tab ``category_colors``, for read-time inheritance.

    Category colours are declared once, on the main tab, and have to hold on
    every tab: a filter bar fanned out to a sibling tab, or a figure there,
    must draw "Athens" in the colour the main tab gave it. Returned apart from
    the tab's own map (the client lays its own over it, per column and value)
    so a save never writes a copy into the child that would miss later edits.
    """
    parent_id = dashboard_dict.get("parent_dashboard_id")
    if not parent_id:
        return None
    parent = dashboards_collection.find_one(
        {"dashboard_id": ObjectId(str(parent_id))},
        {"category_colors": 1},
    )
    return (parent or {}).get("category_colors") or None


def effective_category_colors(dashboard_dict: dict) -> dict[str, dict[str, str]] | None:
    """The colour per category a tab draws in: the main tab's, with the tab's own
    laid over it per column and value.

    ``category_colors`` maps a column to its values' colours
    (``{"locality": {"Athens": "#1a4f8f", …}}``), so a category keeps one
    colour on every tile of every tab. Figures are rendered server side, so
    they need the merged map the client builds from ``category_colors`` and
    ``inherited_category_colors``. Read with ``.get``: the field is optional
    on the stored document.
    """
    merged: dict[str, dict[str, str]] = {}
    for layer in (family_category_colors(dashboard_dict), dashboard_dict.get("category_colors")):
        if not isinstance(layer, dict):
            continue
        for column, values in layer.items():
            if isinstance(values, dict) and values:
                merged.setdefault(column, {}).update(values)
    return merged or None


def _family_root_id(tab_id) -> ObjectId | None:
    """The main tab of the family `tab_id` belongs to, or None when it does not exist."""
    doc = dashboards_collection.find_one({"dashboard_id": tab_id}, {"parent_dashboard_id": 1})
    if not doc:
        return None
    return doc.get("parent_dashboard_id") or tab_id


def load_dashboards_from_db(
    owner, admin_mode=False, user=None, include_child_tabs=False, family_of=None
):
    """Load dashboards from MongoDB with project-based permissions.

    ``family_of`` (any tab id) narrows the result to that tab's family: its
    main tab and every child tab, still under the caller's project access. The
    viewer's tab list needs only that, and the whole listing grows with the
    instance rather than with the dashboard.
    """
    projection = {
        "_id": 1,
        "dashboard_id": 1,
        "version": 1,
        "title": 1,
        "subtitle": 1,
        "icon": 1,
        "icon_color": 1,
        "icon_variant": 1,
        "permissions": 1,
        "last_saved_ts": 1,
        "creation_time": 1,
        "screenshot_ts": 1,
        "workflow_system": 1,
        "notes_content": 1,
        "project_id": 1,
        "is_public": 1,
        # Source of a duplicate (#1584), so lists can mark and filter copies.
        "copied_from": 1,
        # Tab-specific fields (needed for sidebar tab navigation)
        "is_main_tab": 1,
        "parent_dashboard_id": 1,
        "tab_order": 1,
        "main_tab_name": 1,
        "tab_icon": 1,
        "tab_icon_color": 1,
        "tab_group": 1,
        # The Guide's settings live on the main tab; a child tab reads them
        # from the main tab's entry in this list.
        "show_guide": 1,
        "guide_intro": 1,
    }
    if admin_mode:
        projection["stored_metadata"] = 1

    if admin_mode:
        # List all dashboards for all users
        query = {}
        if not include_child_tabs:
            # Show only main tabs (backward compatible - default behavior)
            query["is_main_tab"] = {"$ne": False}

        dashboards = list(dashboards_collection.find(query, projection))
        # Sort dashboards by title
        dashboards = sorted(dashboards, key=lambda x: x["title"])
    else:
        # Check if user is anonymous - if so, only show public projects
        # Exception: in single-user mode, anonymous users have admin access to all projects
        from depictio.api.v1.configs.config import settings

        user_id = ObjectId(owner)
        is_admin_user = bool(user and getattr(user, "is_admin", False))
        is_anonymous_user = bool(user and getattr(user, "is_anonymous", False))
        # Admins bypass filtering and anonymous users never hold group grants,
        # so skip the groups lookup for both.
        group_ids = [] if (is_admin_user or is_anonymous_user) else get_user_group_ids(user_id)
        # `user` may be None here (legacy callers pass only `owner`), so build
        # the query against a shim carrying the resolved user_id.
        access_user = SimpleNamespace(id=user_id, is_admin=False, is_anonymous=False)

        if is_internal_reader(user) or is_internal_reader_id(user_id):
            # Internal read-only access (#1526): the opted-in projects only,
            # never the public ones. Checked before the anonymous branch below,
            # since the reader is anonymous too.
            accessible_projects = list(
                projects_collection.find(build_access_query(access_user, "viewer"), {"_id": 1})
            )
        elif user and hasattr(user, "is_anonymous") and user.is_anonymous:
            if settings.auth.is_single_user_mode:
                # Single-user mode: anonymous user has admin access to all projects
                accessible_projects = list(
                    projects_collection.find(
                        {},
                        {"_id": 1},
                    )
                )
            else:
                # Anonymous users can access dashboards in any public project,
                # consistent with how projects are listed (_async_get_all_projects).
                accessible_projects = list(
                    projects_collection.find(
                        {"is_public": True},
                        {"_id": 1},
                    )
                )
        else:
            # Regular authenticated users can access projects based on permissions
            accessible_projects = list(
                projects_collection.find(
                    build_access_query(access_user, "viewer", group_ids),
                    {"_id": 1},
                )
            )

        accessible_project_ids = [project["_id"] for project in accessible_projects]

        # Visibility is project-driven: being able to access a project means
        # seeing all of its dashboards, exactly like GET /dashboards/get/{id}
        # (which authorizes purely at the project level). The old extra
        # dashboard-level `$or [owner, is_public]` filter made the listing
        # diverge from fetch — project viewers/editors got an empty list for
        # dashboards they could open by URL.
        query: dict = {"project_id": {"$in": accessible_project_ids}}
        if family_of is not None:
            root = _family_root_id(ObjectId(family_of))
            if root is None:
                return {"dashboards": [], "success": True}
            query["$or"] = [{"dashboard_id": root}, {"parent_dashboard_id": root}]
        if not include_child_tabs:
            # Show only main tabs (backward compatible - default behavior)
            query["is_main_tab"] = {"$ne": False}

        dashboards = list(dashboards_collection.find(query, projection))

    dashboards = [convert_objectid_to_str(dashboard) for dashboard in dashboards]

    # Backfill `creation_time` for documents written before it was stored:
    # every ObjectId embeds its generation time, so the listing can show a real
    # creation date instead of an empty cell. Seed data uses hand-written ids
    # whose prefix decodes to a future date — `objectid_creation_str` rejects
    # those, and we fall back to the save time so the column never shows a
    # creation date that is somehow *after* the modification date.
    for dashboard in dashboards:
        if not dashboard.get("creation_time"):
            dashboard["creation_time"] = objectid_creation_str(
                dashboard.get("dashboard_id") or dashboard.get("_id")
            ) or dashboard.get("last_saved_ts", "")

    return {"dashboards": dashboards, "success": True}
