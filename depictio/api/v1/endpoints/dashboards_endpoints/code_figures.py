"""Stop the non-admin users of an instance from writing new figure code.

A code figure runs its Python on a worker of the server. With
``DEPICTIO_VIEWER_CODE_FIGURES_LOCKED`` set, a deployment open to people it does
not know (a workshop, say) keeps the code figures its templates bring and refuses
new code from anyone but an administrator.

The code a request carries is compared to what is already trusted, so everything
that merely round-trips a figure keeps working: saving a dashboard, moving a tile,
duplicating a dashboard, adding a catalogue figure. Only code nobody trusted before
is refused. Templates reach the database through the in-process import, which does
not come through here.

Whatever the lock says, figure code runs on a server worker only for the people
who may edit the project (and administrators): ``can_run_figure_code``. Saving a
dashboard is not enough, because a viewer of a project can own a copy of one of
its dashboards and save it. An instance may extend that to the owner of the
dashboard (``DEPICTIO_VIEWER_CODE_FIGURES_FOR_DASHBOARD_OWNERS``), unless it is locked,
and only for a real account: never in public / demo mode, where visitors are
temporary users who own their copies, nor for a temporary or anonymous reader.
"""

from collections.abc import Iterator
from functools import lru_cache
from typing import Any

from bson import ObjectId
from fastapi import HTTPException

from depictio.api.v1.configs.config import settings
from depictio.api.v1.db import dashboards_collection
from depictio.models.components.advanced_viz.catalog import load_catalog_entries

CODE_FIGURES_LOCKED = (
    "Writing figure code is turned off on this server. Existing code figures keep "
    "working, and UI mode is available for new figures."
)

NO_FIGURE_CODE_RIGHTS = "Running figure code requires editor rights on this project."


def _figure_code_in(value: Any) -> Iterator[str]:
    """Every code a document would run, at any depth: a dashboard, a YAML import, a preview."""
    if isinstance(value, dict):
        code = value.get("code_content")
        if value.get("mode") == "code" and isinstance(code, str) and code.strip():
            yield code
        for item in value.values():
            yield from _figure_code_in(item)
    elif isinstance(value, list):
        for item in value:
            yield from _figure_code_in(item)


@lru_cache(maxsize=1)
def _catalog_code() -> frozenset[str]:
    return frozenset(
        render.code
        for entry in load_catalog_entries()
        for output in entry.outputs
        for render in output.renders_as
        if render.code
    )


def _is_trusted(code: str) -> bool:
    """Whether this exact code ships in the catalogue or is already on a dashboard."""
    if code in _catalog_code():
        return True
    stored = {"stored_metadata": {"$elemMatch": {"mode": "code", "code_content": code}}}
    return dashboards_collection.find_one(stored, {"_id": 1}) is not None


def refuse_new_figure_code(document: Any, current_user: Any) -> None:
    """Answer 403 when the lock is on and ``document`` carries code not trusted yet."""
    if not settings.viewer.code_figures_locked or getattr(current_user, "is_admin", False):
        return
    if not all(_is_trusted(code) for code in set(_figure_code_in(document))):
        raise HTTPException(status_code=403, detail=CODE_FIGURES_LOCKED)


def _may_own_code_rights(user: Any) -> bool:
    """Whether ``user`` is an account the owner exception may apply to.

    Not a temporary (guest) user, not an anonymous or internal reader (#1526),
    and not on an instance in public / demo mode: there anyone can become a
    dashboard owner by duplicating one, so owning proves nothing.
    """
    from depictio.api.v1.permissions import is_internal_reader

    if settings.auth.is_public_mode or settings.auth.is_demo_mode:
        return False
    if getattr(user, "is_temporary", False) or getattr(user, "is_anonymous", False):
        return False
    return not is_internal_reader(user)


def can_run_figure_code(user: Any, project_id: Any, dashboard: dict | None = None) -> bool:
    """Whether ``user`` may write figure code that runs on this project's data.

    The one rule behind the preview, the save and the viewer's Code Mode toggle:
    an administrator, an editor of the project, or the owner of ``dashboard`` (a
    document of this project) when the instance allows it and the owner is a
    registered account on a non-public instance (``_may_own_code_rights``). The
    lock is separate (``refuse_new_figure_code``), but it wins over the exception.
    """
    if getattr(user, "is_admin", False):
        return True
    # Imported here: the dashboards routes import this module.
    from depictio.api.v1.endpoints.dashboards_endpoints.routes import (
        check_project_permission,
        is_dashboard_owner,
    )

    if project_id and check_project_permission(project_id, user, "editor"):
        return True
    return bool(
        dashboard
        and settings.viewer.code_figures_for_dashboard_owners
        and not settings.viewer.code_figures_locked
        and project_id
        and str(dashboard.get("project_id")) == str(project_id)
        and _may_own_code_rights(user)
        and is_dashboard_owner(dashboard, user)
    )


def _is_in_project(code: str, project_id: Any) -> bool:
    """Whether a dashboard of the project already holds exactly this code."""
    ids: list[Any] = [project_id, str(project_id)]
    if ObjectId.is_valid(str(project_id)):
        ids.append(ObjectId(str(project_id)))
    stored = {
        "project_id": {"$in": ids},
        "stored_metadata": {"$elemMatch": {"mode": "code", "code_content": code}},
    }
    return dashboards_collection.find_one(stored, {"_id": 1}) is not None


def refuse_figure_code_without_rights(
    document: Any, current_user: Any, project_id: Any, dashboard: dict | None = None
) -> None:
    """Answer 403 when ``document`` carries code its author may not add to this project.

    Saving a dashboard needs less than running code does (a viewer owns the copy
    it duplicates), so a figure's code is compared to what the project already
    holds: the catalogue's, or a dashboard of the project's. A copy keeps saving
    with the code it came with; code nobody who could run it wrote is refused.
    """
    if can_run_figure_code(current_user, project_id, dashboard):
        return
    for code in set(_figure_code_in(document)):
        if code in _catalog_code() or _is_in_project(code, project_id):
            continue
        raise HTTPException(status_code=403, detail=NO_FIGURE_CODE_RIGHTS)
