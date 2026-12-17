#!/usr/bin/env python3
"""Capture documentation screenshots via Playwright against the React (Beta) viewer.

Prerequisites, either:
    - `depictio local up` (no Docker): pass --local-home <its DEPICTIO_LOCAL_HOME>, which
      points the run at http://127.0.0.1:<api port in ports.json> (API and built viewer on one
      port) and seeds the token of <home>/cli/admin_config.yaml. Install depictio[local] in a
      venv outside ~/.depictio, or the bundled examples load no data. Full steps: CLAUDE.md,
      "Screenshot System".
    - or the Docker dev stack: `docker compose -f docker-compose.dev.yaml --env-file docker-compose/.env up`,
      the Vite dev server on http://localhost:5173 (`pnpm -C depictio/viewer dev`) and
      depictio/.depictio/admin_config.yaml present (created on first stack boot)

Usage:
    # against `depictio local up`: the join shots, on the bundled penguins project
    DEPICTIO_LOCAL_HOME=~/.depictio/local-shots depictio local up --port 8341 --no-open
    python dev/playwright_debug/docs_screenshots.py run \\
        --local-home ~/.depictio/local-shots --project-id <id> --scale 2 \\
        --viewport-height 1300 --theme dark --shot join_create_modal

    python dev/playwright_debug/docs_screenshots.py list
    python dev/playwright_debug/docs_screenshots.py run \\
        --project-id 646b0f3c1e4a2d7f8e5b8c9a \\
        --shot link_create_modal --shot manage_dc_modal --shot create_dc_modal_table

    # realtime shots need a dashboard in a `realtime.enabled` project, and a
    # journal export to populate the event log (see --journal)
    python dev/playwright_debug/docs_screenshots.py run \\
        --viewer-url http://localhost:5600 --no-seed-auth \\
        --project-id 750a1b2c3d4e5f6a7b8c9d0e --dashboard-id 6a5e584b269ea7d0acdc7ffa \\
        --journal /tmp/journal.json --theme dark --shot realtime_live_menu

Shots register themselves in REGISTRY; future releases add new shots in this file
and select them via repeated --shot flags. Output lands in <output-root>/react/,
which is what the docs site reads; --version inserts an extra subdirectory for
one-off captures that shouldn't overwrite the published set.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

import typer
import yaml
from playwright.async_api import Locator, Page, async_playwright

# Repo-rooted import so the script runs from anywhere (e.g. via `python
# dev/playwright_debug/docs_screenshots.py ...`) without a packaged install.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
# A client of the server, not the server: without this, importing the settings
# below demands the server's S3/admin secrets (set in the Docker stack's .env,
# absent next to `depictio local up`).
os.environ.setdefault("DEPICTIO_CONTEXT", "cli")

from depictio.api.v1.services.screenshot_helpers import (  # noqa: E402
    build_localstorage_init_script,
    dismiss_notifications,
    wait_for_theme_applied,
)

app = typer.Typer(add_completion=False, no_args_is_help=True)

REPO_ROOT = Path(__file__).resolve().parents[2]
ADMIN_CONFIG_PATH = REPO_ROOT / "depictio" / ".depictio" / "admin_config.yaml"
DEFAULT_DOCS_IMAGE_ROOT = REPO_ROOT.parent / "depictio-docs" / "docs" / "images"


@dataclass(frozen=True)
class ShotContext:
    page: Page
    viewer_url: str
    project_id: str
    dashboard_id: str
    output_dir: Path
    theme: str = "light"
    #: Project name used to pick the ingestion row of a watcher-driven cycle.
    watch_project_name: str = "Watcher Demo"


ShotFn = Callable[[ShotContext], Awaitable[None]]
REGISTRY: dict[str, ShotFn] = {}


def register(name: str) -> Callable[[ShotFn], ShotFn]:
    def deco(fn: ShotFn) -> ShotFn:
        REGISTRY[name] = fn
        return fn

    return deco


def _load_token_payload(admin_config: Path = ADMIN_CONFIG_PATH) -> str:
    """Read admin_config.yaml and emit the JSON string the SPA expects in
    localStorage['local-store']. Mirrors the structure produced by
    `_get_admin_token_localstorage_payload()` in the API codebase.
    """
    if not admin_config.exists():
        raise FileNotFoundError(
            f"admin_config.yaml not found at {admin_config}. "
            "Boot the dev stack at least once to generate it."
        )
    with open(admin_config) as fh:
        config = yaml.safe_load(fh)
    token_info = config.get("user", {}).get("token", {})
    payload = {
        "_id": str(token_info.get("id")),
        "user_id": str(token_info.get("user_id")),
        "logged_in": True,
        "expire_datetime": token_info.get("expire_datetime"),
        "created_at": token_info.get("created_at"),
        "refresh_expire_datetime": token_info.get("refresh_expire_datetime"),
        "access_token": token_info.get("access_token"),
        "refresh_token": token_info.get("refresh_token"),
        "name": token_info.get("name"),
        "token_lifetime": token_info.get("token_lifetime"),
        "token_type": token_info.get("token_type"),
    }
    return json.dumps({k: v for k, v in payload.items() if v is not None})


def _rel(path: Path) -> str:
    """Workspace-relative path for logging, falling back to the absolute path
    when the output root sits outside the workspace (e.g. a scratch dir)."""
    try:
        return str(path.relative_to(REPO_ROOT.parent))
    except ValueError:
        return str(path)


async def _shot(ctx: ShotContext, selector: str, name: str) -> None:
    locator = ctx.page.locator(selector).first
    await locator.wait_for(state="visible", timeout=15_000)
    # Brief settle for fonts / icons rendering inside the modal.
    await ctx.page.wait_for_timeout(400)
    target = ctx.output_dir / f"{name}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    await locator.screenshot(path=str(target))
    typer.echo(f"  → {_rel(target)}")


async def _page_shot_current(ctx: ShotContext, name: str) -> None:
    """Full-viewport capture of the page as it currently stands (no navigation).

    For shots that first click through in-page UI (tabs, segmented controls,
    accordions) — the caller has already navigated and settled.
    """
    target = ctx.output_dir / f"{name}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    await ctx.page.screenshot(path=str(target), full_page=False)
    typer.echo(f"  → {_rel(target)}")


async def _page_shot(ctx: ShotContext, route: str, name: str, wait_ms: int = 1200) -> None:
    """Full-viewport capture of a React Beta page after navigation + settle.

    Uses `domcontentloaded` (not `networkidle`) because dashboard pages keep a
    realtime websocket open — networkidle never resolves there. wait_ms covers
    the time between DOMContentLoaded and grid/chart settle.
    """
    await ctx.page.goto(f"{ctx.viewer_url}{route}", wait_until="domcontentloaded")
    await ctx.page.wait_for_timeout(wait_ms)
    # Strip toasts — some endpoints (e.g. /links/{project_id}) reject the
    # single-user-mode anonymous token and surface red error toasts that
    # would otherwise sit on top of the shot.
    await dismiss_notifications(ctx.page)
    await _page_shot_current(ctx, name)


# ---- Shot registry --------------------------------------------------------


@register("link_create_modal")
async def _link_create(ctx: ShotContext) -> None:
    """Cross-DC link Create/Edit modal with resolver picker."""
    await ctx.page.goto(f"{ctx.viewer_url}/projects/{ctx.project_id}")
    await ctx.page.get_by_test_id("add-link-btn").click()
    await _shot(ctx, '[data-testid="link-edit-modal"]', "link_create_modal")


@register("manage_dc_modal")
async def _manage_dc(ctx: ShotContext) -> None:
    """Manage Data Collection modal (Modify / Clear tabs)."""
    await ctx.page.goto(f"{ctx.viewer_url}/projects/{ctx.project_id}")
    await ctx.page.get_by_test_id("manage-dc-btn").first.click()
    await _shot(ctx, '[data-testid="manage-dc-modal"]', "manage_dc_modal")


@register("create_dc_modal_table")
async def _create_dc_table(ctx: ShotContext) -> None:
    """Create DC modal on the Table tab (where coordinates lat/lon detection lives)."""
    await ctx.page.goto(f"{ctx.viewer_url}/projects/{ctx.project_id}")
    await ctx.page.get_by_test_id("create-dc-btn").click()
    # Tab is selected by default; click is a no-op safety in case order shifts.
    await ctx.page.get_by_role("tab", name="Table (CSV / TSV / Parquet)").click()
    await _shot(ctx, '[data-testid="create-dc-modal"]', "create_dc_modal_table")


# ---- Full-page React (Beta) page shots ------------------------------------
# Output to <version>/react/ so they don't clash with legacy Dash images
# until the prose is rewritten to reference them.


def _rb(name: str) -> str:
    """Place page-level shots under a react/ subdir within --version."""
    return f"react/{name}"


@register("page_dashboards")
async def _page_dashboards(ctx: ShotContext) -> None:
    """React Beta /dashboards landing — dashboard list."""
    await _page_shot(ctx, "/dashboards", _rb("page_dashboards"))


@register("page_projects")
async def _page_projects(ctx: ShotContext) -> None:
    """React Beta /projects — projects list."""
    await _page_shot(ctx, "/projects", _rb("page_projects"))


@register("page_project_detail")
async def _page_project_detail(ctx: ShotContext) -> None:
    """React Beta /projects/{id} — DC list + cross-DC links + joins graph."""
    await _page_shot(ctx, f"/projects/{ctx.project_id}", _rb("page_project_detail"))


@register("page_profile")
async def _page_profile(ctx: ShotContext) -> None:
    """React Beta /profile — user profile."""
    await _page_shot(ctx, "/profile", _rb("page_profile"))


@register("page_about")
async def _page_about(ctx: ShotContext) -> None:
    """React Beta /about — about page."""
    await _page_shot(ctx, "/about", _rb("page_about"))


@register("page_admin")
async def _page_admin(ctx: ShotContext) -> None:
    """React Beta /admin — admin users page (admin role required)."""
    await _page_shot(ctx, "/admin", _rb("page_admin"))


@register("page_cli_agents")
async def _page_cli_agents(ctx: ShotContext) -> None:
    """React Beta /cli-agents — CLI tokens / agents."""
    await _page_shot(ctx, "/cli-agents", _rb("page_cli_agents"))


@register("page_dashboard_viewer")
async def _page_dashboard_viewer(ctx: ShotContext) -> None:
    """React Beta /dashboard/{id} — read-only dashboard view, settles after grid render."""
    await _page_shot(
        ctx, f"/dashboard/{ctx.dashboard_id}", _rb("page_dashboard_viewer"), wait_ms=9_000
    )


@register("page_dashboard_editor")
async def _page_dashboard_editor(ctx: ShotContext) -> None:
    """React Beta /dashboard-edit/{id} — design-mode editor."""
    await _page_shot(
        ctx,
        f"/dashboard-edit/{ctx.dashboard_id}",
        _rb("page_dashboard_editor"),
        wait_ms=4_000,
    )


# ---- Workflow shots (click a trigger, screenshot the resulting modal) -----


@register("cli_config_create_modal")
async def _cli_config_create(ctx: ShotContext) -> None:
    """Add New CLI Configuration modal opened on /cli-agents."""
    await ctx.page.goto(f"{ctx.viewer_url}/cli-agents", wait_until="domcontentloaded")
    await ctx.page.wait_for_timeout(800)
    await ctx.page.get_by_test_id("add-cli-config-btn").click()
    await _shot(ctx, '[data-testid="create-cli-token-modal"]', _rb("cli_config_create_modal"))


@register("new_dashboard_modal")
async def _new_dashboard(ctx: ShotContext) -> None:
    """+ New Dashboard modal opened on /dashboards (project picker)."""
    await ctx.page.goto(f"{ctx.viewer_url}/dashboards", wait_until="domcontentloaded")
    await ctx.page.wait_for_timeout(800)
    await ctx.page.get_by_test_id("new-dashboard-btn").click()
    await _shot(ctx, '[data-testid="create-dashboard-modal"]', _rb("new_dashboard_modal"))


# ---- Admin "Log & Task" monitoring shots ----------------------------------
# Navigate to /admin, open the "Log & Task" tab, select a pane, and capture the
# full viewport (tab bar + segmented control give docs context). Filenames carry
# a _<theme> suffix so a light and a dark run produce the #only-light/#only-dark
# pair the docs site expects.


async def _open_monitoring(ctx: ShotContext, pane_label: str | None) -> None:
    """Open Admin → Log & Task and select `pane_label` (None keeps the default
    Tasks pane). Waits for the colour scheme + a pane row/empty-state to settle."""
    await ctx.page.goto(f"{ctx.viewer_url}/admin", wait_until="domcontentloaded")
    await ctx.page.wait_for_timeout(800)
    await wait_for_theme_applied(ctx.page, ctx.theme)
    # The admin page is a Mantine Tabs; the monitoring tab is labelled "Log & Task".
    await ctx.page.get_by_role("tab", name="Log & Task").click()
    await ctx.page.wait_for_timeout(600)
    if pane_label:
        # SegmentedControl labels are plain text buttons inside the panel.
        await ctx.page.get_by_text(pane_label, exact=True).click()
    # Give the pane's first poll time to resolve so the shot isn't a bare loader.
    await ctx.page.wait_for_timeout(1500)
    await dismiss_notifications(ctx.page)


@register("admin_monitoring_tasks")
async def _mon_tasks(ctx: ShotContext) -> None:
    """Log & Task → Tasks pane (Celery task ledger)."""
    await _open_monitoring(ctx, None)
    await _page_shot_current(ctx, _rb(f"admin_monitoring_tasks_{ctx.theme}"))


@register("admin_monitoring_ingestion")
async def _mon_ingestion(ctx: ShotContext) -> None:
    """Log & Task → Ingestion pane (CLI/UI ingestion runs)."""
    await _open_monitoring(ctx, "Ingestion")
    await _page_shot_current(ctx, _rb(f"admin_monitoring_ingestion_{ctx.theme}"))


@register("admin_monitoring_logs")
async def _mon_logs(ctx: ShotContext) -> None:
    """Log & Task → Logs pane (capped application-log collection)."""
    await _open_monitoring(ctx, "Logs")
    await _page_shot_current(ctx, _rb(f"admin_monitoring_logs_{ctx.theme}"))


@register("admin_monitoring_health")
async def _mon_health(ctx: ShotContext) -> None:
    """Log & Task → Health pane (Celery worker/broker health)."""
    await _open_monitoring(ctx, "Health")
    # Worker-inspect (Celery ping) lags the generic pane settle; wait for the
    # metric cards so the shot isn't a bare loader.
    try:
        await ctx.page.get_by_text("Workers", exact=True).wait_for(state="visible", timeout=10_000)
        await ctx.page.wait_for_timeout(600)
    except Exception:
        pass
    await _page_shot_current(ctx, _rb(f"admin_monitoring_health_{ctx.theme}"))


@register("admin_monitoring_task_detail")
async def _mon_task_detail(ctx: ShotContext) -> None:
    """Log & Task → Tasks pane with the first row expanded (id/worker/args/logs)."""
    await _open_monitoring(ctx, None)
    control = ctx.page.locator("button.mantine-Accordion-control").first
    await control.wait_for(state="visible", timeout=10_000)
    await control.click()
    await ctx.page.wait_for_timeout(600)
    await _page_shot_current(ctx, _rb(f"admin_monitoring_task_detail_{ctx.theme}"))


async def _mon_expand_shot(ctx: ShotContext, has_text: str | None, out_name: str) -> None:
    """Open Ingestion, expand the row matching `has_text` (or the first), and
    element-screenshot the whole expanded item so a tall detail isn't clipped."""
    await _open_monitoring(ctx, "Ingestion")
    controls = ctx.page.locator("button.mantine-Accordion-control")
    control = controls.filter(has_text=has_text).first if has_text else controls.first
    await control.wait_for(state="visible", timeout=10_000)
    await control.click()
    await ctx.page.wait_for_timeout(700)
    item = control.locator("xpath=ancestor::*[contains(@class,'mantine-Accordion-item')]").first
    target = ctx.output_dir / f"{out_name}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    await item.screenshot(path=str(target))
    typer.echo(f"  → {_rel(target)}")


@register("admin_monitoring_ingestion_detail")
async def _mon_ingestion_detail(ctx: ShotContext) -> None:
    """Ingestion detail: CLI command, local paths, per-DC breakdown + step list."""
    await _mon_expand_shot(ctx, None, _rb(f"admin_monitoring_ingestion_detail_{ctx.theme}"))


@register("admin_monitoring_ingestion_live")
async def _mon_ingestion_live(ctx: ShotContext) -> None:
    """Ingestion detail for an in-flight run (running status + current-step highlight)."""
    await _mon_expand_shot(ctx, "Viralrecon", _rb(f"admin_monitoring_ingestion_live_{ctx.theme}"))


@register("admin_monitoring_agents")
async def _mon_agents(ctx: ShotContext) -> None:
    """Watchers pane with the first watcher expanded: fields, "Run now", watched paths.

    Needs a live `depictio watch` registered against the stack — an empty
    registry produces an empty-state shot rather than a failure.
    """
    await _open_monitoring(ctx, "Watchers")
    control = ctx.page.locator("button.mantine-Accordion-control").first
    await control.wait_for(state="visible", timeout=10_000)
    await control.click()
    await ctx.page.wait_for_timeout(600)
    await _page_shot_current(ctx, _rb(f"admin_monitoring_agents_{ctx.theme}"))


@register("admin_monitoring_ingestion_watch")
async def _mon_ingestion_watch(ctx: ShotContext) -> None:
    """Ingestion detail for a watcher cycle: trigger badge/reason + per-phase steps.

    Matches on the project name of the watched project, so a stack where that
    project has never been watched will pick the wrong row — pass
    `--watch-project-name` to point it at whichever project has watch runs.
    """
    await _mon_expand_shot(
        ctx, ctx.watch_project_name, _rb(f"admin_monitoring_ingestion_watch_{ctx.theme}")
    )


# ---- Dashboard / dataset version shots ------------------------------------
# All of these live in the **editor** (`/dashboard-edit/{id}`), because every
# affordance here either writes or re-points the dashboard at data it was not
# saved with. The one exception is the read-only `?version=` preview, which is
# a viewer route by design.
#
# They need a dashboard with real version history and, for the dataset shots, a
# Delta-backed data collection with several commits. `depictio/projects/init/
# iris_versioned/rebuild_demo.py` produces exactly that; against a dashboard
# with no versions these shots capture empty states rather than failing.


async def _open_editor(ctx: ShotContext, wait_ms: int = 5_000) -> None:
    """Load the editor and let the grid settle before touching any control."""
    await ctx.page.goto(
        f"{ctx.viewer_url}/dashboard-edit/{ctx.dashboard_id}", wait_until="domcontentloaded"
    )
    await wait_for_theme_applied(ctx.page, ctx.theme)
    await ctx.page.wait_for_timeout(wait_ms)
    await dismiss_notifications(ctx.page)


async def _open_settings_section(ctx: ShotContext, section: str, panel_test_id: str) -> None:
    """Editor → Settings → one section of the settings rail.

    Version history and data time travel are sections of the editor's settings
    rather than header buttons, so a shot that jumped straight to them would
    document a path that does not exist. `section` is the section key: the rail
    item is `settings-nav-{section}`.
    """
    await _open_editor(ctx)
    await ctx.page.get_by_role("button", name="Settings").click()
    await ctx.page.get_by_test_id(f"settings-nav-{section}").click()
    # Wait on the section's own body, not the modal: Mantine puts `data-testid`
    # on the Modal root, which stays `visibility: hidden` for the whole
    # transition and never satisfies `state="visible"`.
    await ctx.page.get_by_test_id(panel_test_id).wait_for(state="visible", timeout=15_000)


async def _open_version_history(ctx: ShotContext) -> None:
    """Editor → Settings → History, with the timeline loaded."""
    await _open_settings_section(ctx, "history", "version-history-panel")
    # The list is loaded with the editor, but a fresh stack may still be
    # answering; without this the shot can be a section with a loader in it.
    try:
        await ctx.page.get_by_test_id("version-row").first.wait_for(state="visible", timeout=10_000)
    except Exception:
        typer.echo("  ! no version rows — dashboard has no recorded versions", err=True)
    await ctx.page.wait_for_timeout(600)


@register("version_timeline")
async def _version_timeline(ctx: ShotContext) -> None:
    """Settings → History: date-grouped versions, bookmarks, per-row actions."""
    await _open_version_history(ctx)
    await _page_shot_current(ctx, _rb(f"version_timeline_{ctx.theme}"))


@register("version_row_actions")
async def _version_row_actions(ctx: ShotContext) -> None:
    """A version row's actions (preview, restore, bookmark, delete), Restore's tooltip up."""
    await _open_version_history(ctx)
    # Deliberately not the first row. The newest entry *is* the current state,
    # so Restore is unavailable there and the shot would document a dead action.
    rows = ctx.page.get_by_test_id("version-row")
    row = rows.nth(1 if await rows.count() > 1 else 0)
    await row.get_by_test_id("version-restore").hover()
    await ctx.page.locator(".mantine-Tooltip-tooltip").first.wait_for(
        state="visible", timeout=10_000
    )
    await ctx.page.wait_for_timeout(300)
    await _page_shot_current(ctx, _rb(f"version_row_actions_{ctx.theme}"))


@register("version_dataset_picker")
async def _version_dataset_picker(ctx: ShotContext) -> None:
    """Settings → Data version: as-of-a-version select and per-collection commits.

    The section mounts its picker on open, and mounting is what triggers the
    Delta history fetches, hence the settle after opening it.
    """
    await _open_settings_section(ctx, "data-version", "data-version-panel")
    await ctx.page.wait_for_timeout(2_200)
    # Open the commit list. Closed, the picker reads as a single inert field and
    # says nothing about what time travel offers; open, it shows the actual
    # commits with their row counts.
    try:
        # The picker labels each Select "Data version for <collection tag>", so
        # match the prefix rather than guessing at DOM order.
        select = ctx.page.locator('input[aria-label^="Data version for"]').first
        await select.click(timeout=5_000)
        await ctx.page.wait_for_timeout(700)
    except Exception:
        typer.echo("  ! no commit dropdown — collection may not be Delta-backed", err=True)
    await _page_shot_current(ctx, _rb(f"version_dataset_picker_{ctx.theme}"))


async def _open_component_history(ctx: ShotContext) -> None:
    """Open the per-component History modal from a grid item's action menu.

    The menu icon only exists on hover, and the History item only when the
    dashboard has recorded versions, so both are waited for rather than assumed.
    """
    await _open_editor(ctx)
    # A figure, not whatever happens to be first. The first grid item is usually
    # a card, whose history is two numbers side by side — true but uninformative.
    # A chart that changed kind between versions is what the modal is for.
    item = (
        ctx.page.locator(".react-grid-item").filter(has=ctx.page.locator(".js-plotly-plot")).first
    )
    if not await item.count():
        item = ctx.page.locator(".react-grid-item").first
    await item.wait_for(state="visible", timeout=20_000)
    await item.scroll_into_view_if_needed()
    await item.hover()
    await ctx.page.wait_for_timeout(400)
    # `force`: the chrome cluster fades in on hover and Playwright's own
    # stability check can catch it mid-transition and give up.
    await item.get_by_label("Component actions").first.click(force=True)
    await ctx.page.get_by_test_id("component-history-action").click()
    # Same Mantine trap as the drawer: `data-testid` sits on the Modal root,
    # which stays `visibility: hidden`. Wait on the content instead.
    await ctx.page.locator(".mantine-Modal-content").last.wait_for(state="visible", timeout=15_000)
    # The modal renders the component at the selected version through the same
    # render endpoint the grid uses, so it needs a real settle.
    await ctx.page.wait_for_timeout(4_000)
    # Step back to a genuinely past version. The modal opens on the newest
    # entry, which *is* the current state — a shot of that documents nothing,
    # because the whole point is seeing what the component used to be.
    for _ in range(3):
        older = ctx.page.get_by_test_id("component-version-older")
        if await older.is_disabled():
            break
        await older.click()
        await ctx.page.wait_for_timeout(2_500)
    # Park the cursor off the figure: hovering a Plotly plot pops its modebar
    # into the corner of every shot.
    await _park_cursor(ctx)


@register("component_history")
async def _component_history(ctx: ShotContext) -> None:
    """Component history modal: one component at a past version, with its stamp."""
    await _open_component_history(ctx)
    await _page_shot_current(ctx, _rb(f"component_history_{ctx.theme}"))


async def _enable_compare(ctx: ShotContext) -> None:
    """Turn on the modal's side-by-side comparison.

    Mantine's Switch puts the test id on a visually-hidden `<input>` parked
    outside the viewport, so clicking it directly fails however much force is
    applied. Drive the label the user actually clicks, which is what forwards to
    the input.
    """
    await ctx.page.locator(
        "label", has=ctx.page.get_by_test_id("component-version-compare-toggle")
    ).first.click()
    await ctx.page.wait_for_timeout(4_500)


@register("component_history_compare")
async def _component_history_compare(ctx: ShotContext) -> None:
    """Compare mode: the stored version beside current, each with its own data axis."""
    await _open_component_history(ctx)
    await _enable_compare(ctx)
    await _park_cursor(ctx)
    await _page_shot_current(ctx, _rb(f"component_history_compare_{ctx.theme}"))


@register("component_history_compare_menu")
async def _component_history_compare_menu(ctx: ShotContext) -> None:
    """The past pane's dataset selector, open, while comparing.

    The two panes carry independent data axes, which is the part of compare mode
    that a static shot cannot show: with the selector closed, the two dropdowns
    look like one duplicated control rather than two questions. Open, the commits
    are visible and "hold the data constant to isolate the config change" becomes
    a thing you can see rather than a claim in the prose.
    """
    await _open_component_history(ctx)
    await _enable_compare(ctx)
    await ctx.page.get_by_test_id("component-version-data-select-past").click()
    # Wait on the *visible* popover. A bare `[role=listbox]` also matches the
    # dashboard's own MultiSelect filters, which keep a permanently hidden
    # options node — first() lands on one of those and never resolves.
    await ctx.page.locator(
        ".mantine-Combobox-dropdown:visible, .mantine-Select-dropdown:visible"
    ).first.wait_for(state="visible", timeout=10_000)
    await ctx.page.wait_for_timeout(700)
    await _page_shot_current(ctx, _rb(f"component_history_compare_menu_{ctx.theme}"))


@register("version_preview")
async def _version_preview(ctx: ShotContext) -> None:
    """Read-only `?version=` preview in the viewer, behind its banner.

    Resolves the oldest version through the API rather than hard-coding an id,
    so the shot shows a layout that visibly differs from the current one.
    """
    await _open_editor(ctx, wait_ms=1_500)
    version_id = await ctx.page.evaluate(
        """async (dashboardId) => {
            const store = JSON.parse(localStorage.getItem('local-store') || '{}');
            const res = await fetch(
                `/depictio/api/v1/dashboards/${dashboardId}/versions`,
                { headers: { Authorization: `Bearer ${store.access_token}` } },
            );
            if (!res.ok) return null;
            const body = await res.json();
            const versions = body.versions || [];
            return versions.length ? versions[versions.length - 1].version_id : null;
        }""",
        ctx.dashboard_id,
    )
    if not version_id:
        raise RuntimeError("dashboard has no recorded versions — nothing to preview")
    await _page_shot(
        ctx,
        f"/dashboard/{ctx.dashboard_id}?version={version_id}",
        _rb(f"version_preview_{ctx.theme}"),
        wait_ms=9_000,
    )


# ---- Real-time events shots -----------------------------------------------
# Driven against a dashboard in a project with `realtime.enabled: true`. The
# event log lives in localStorage (`depictio.realtime.journal`), so a fresh
# browser context starts empty — pass `--journal <file.json>` with a journal
# exported from a browser that watched a real stream to capture the log,
# hover-card and highlight states without re-running the acquisition.

REALTIME_JOURNAL_KEY = "depictio.realtime.journal"

# The footer Box carries no test id, so find it structurally: walk up from the
# last component chrome to the ancestor that owns the 1px top border — that Box
# *is* the pinned footer. Returns the element, or null before it mounts.
_FOOTER_JS = """() => {
    const chrome = [...document.querySelectorAll('.depictio-component-chrome')].pop();
    if (!chrome) return null;
    let n = chrome;
    while (n && n !== document.body) {
        const bw = parseFloat(getComputedStyle(n).borderTopWidth || '0');
        if (bw > 0 && n.getBoundingClientRect().width > window.innerWidth * 0.7) return n;
        n = n.parentElement;
    }
    return null;
}"""


async def _open_realtime_dashboard(ctx: ShotContext) -> None:
    """Navigate to the dashboard and wait until the timeline footer has settled.

    The footer mounts well after the grid and then renders "Loading timeline…"
    until its data collection resolves. Both stages have to pass — polling only
    the text would succeed instantly, before the footer even exists.
    """
    await ctx.page.goto(
        f"{ctx.viewer_url}/dashboard/{ctx.dashboard_id}", wait_until="domcontentloaded"
    )
    await wait_for_theme_applied(ctx.page, ctx.theme)
    try:
        await ctx.page.wait_for_function(
            f"() => {{ const f = ({_FOOTER_JS})();"
            f" return !!f && !f.innerText.includes('Loading timeline'); }}",
            timeout=30_000,
        )
    except Exception:
        typer.echo("  ! no settled timeline footer — capturing anyway", err=True)
    await ctx.page.wait_for_timeout(2_000)
    await dismiss_notifications(ctx.page)


async def _clip_shot(ctx: ShotContext, box: dict, name: str) -> None:
    """Viewport screenshot cropped to `box` ({x, y, width, height})."""
    target = ctx.output_dir / f"{name}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    await ctx.page.screenshot(path=str(target), clip=box)
    typer.echo(f"  → {_rel(target)}")


async def _open_realtime_menu(ctx: ShotContext) -> None:
    await ctx.page.locator('[aria-label="Real-time updates"]').click()
    await ctx.page.locator(".mantine-Menu-dropdown").first.wait_for(state="visible", timeout=10_000)
    await ctx.page.wait_for_timeout(500)


@register("realtime_dashboard")
async def _realtime_dashboard(ctx: ShotContext) -> None:
    """Live dashboard: status pill top-right, pinned acquisition-window footer."""
    await _open_realtime_dashboard(ctx)
    await _page_shot_current(ctx, _rb(f"realtime_dashboard_{ctx.theme}"))


@register("realtime_indicator")
async def _realtime_indicator(ctx: ShotContext) -> None:
    """Header strip cropped to the real-time status pill."""
    await _open_realtime_dashboard(ctx)
    box = await ctx.page.locator('[aria-label="Real-time updates"]').bounding_box()
    if not box:
        raise RuntimeError("real-time indicator not found — is `realtime` enabled?")
    # Widen leftwards so the neighbouring header controls give the pill context,
    # and run to the viewport edge so the pill itself isn't shaved.
    left = max(0.0, box["x"] - 380)
    width = await ctx.page.evaluate("() => window.innerWidth")
    await _clip_shot(
        ctx,
        {"x": left, "y": 0, "width": width - left, "height": 50},
        _rb(f"realtime_indicator_{ctx.theme}"),
    )


@register("realtime_timeline_footer")
async def _realtime_timeline_footer(ctx: ShotContext) -> None:
    """The full-width acquisition-window scrubber pinned below the columns."""
    await _open_realtime_dashboard(ctx)
    box = await ctx.page.evaluate(
        f"() => {{ const f = ({_FOOTER_JS})(); if (!f) return null;"
        f" const r = f.getBoundingClientRect();"
        f" return {{ x: r.x, y: r.y, width: r.width, height: r.height }}; }}"
    )
    if not box:
        raise RuntimeError("timeline footer not found — no top-placement component?")
    await _clip_shot(ctx, box, _rb(f"realtime_timeline_footer_{ctx.theme}"))


@register("realtime_live_menu")
async def _realtime_live_menu(ctx: ShotContext) -> None:
    """Live updates dropdown: mode/pause switches over the captured event log."""
    await _open_realtime_dashboard(ctx)
    await _open_realtime_menu(ctx)
    await _shot(ctx, ".mantine-Menu-dropdown", _rb(f"realtime_live_menu_{ctx.theme}"))


@register("realtime_event_detail")
async def _realtime_event_detail(ctx: ShotContext) -> None:
    """Hover-card on an event-log row — row delta, versions, new ids, payload."""
    await _open_realtime_dashboard(ctx)
    await _open_realtime_menu(ctx)
    await ctx.page.locator(".mantine-Menu-dropdown [style*='border-left']").first.hover()
    await ctx.page.locator(".mantine-HoverCard-dropdown").first.wait_for(
        state="visible", timeout=10_000
    )
    await ctx.page.wait_for_timeout(600)
    await _page_shot_current(ctx, _rb(f"realtime_event_detail_{ctx.theme}"))


@register("realtime_highlight")
async def _realtime_highlight(ctx: ShotContext) -> None:
    """A past batch pinned via the highlight button — row stays marked, and a
    Clear highlight link appears in the log header."""
    await _open_realtime_dashboard(ctx)
    await _open_realtime_menu(ctx)
    await ctx.page.locator('[aria-label="Highlight this batch"]').first.click()
    # Park the cursor off the dropdown: leaving it on the button keeps both the
    # "Highlighted" tooltip and the row hover-card up, hiding the Clear
    # highlight link and the highlighted points behind them. Aim for the filter
    # panel — parking over the grid pops a Plotly modebar into the shot.
    await ctx.page.mouse.move(150, 620)
    await ctx.page.wait_for_timeout(1_200)
    await _page_shot_current(ctx, _rb(f"realtime_highlight_{ctx.theme}"))


# ---- Catalog picker shots -------------------------------------------------
# The picker lives inside the Add-component route, and none of its surfaces
# change the URL, so every shot re-enters through the same door: navigate to
# /component/add/<fresh uuid>, then click through. A fresh uuid per entry keeps
# shots independent — reusing one would let a component added by an earlier
# shot be overwritten by a later one.

# Generous: a cold dev server compiles the builder's module graph on first entry.
_NAV_TIMEOUT_MS = 120_000

# An output that offers four renders across two component types, so one row
# demonstrates the render switcher, the `use:` snippet and the details popover.
CATALOG_DEMO_OUTPUT = "ivar_variants_long"
# Index of the `manhattan` render inside that output's renders_as.
CATALOG_DEMO_RENDER = 2

# Component added by _add_catalog_component, reused by the provenance shots so
# they don't each append another tile to the dashboard.
_added_component_id: str | None = None


def _cat(name: str) -> str:
    """Place catalog shots under a catalog/ subdir within --version."""
    return f"catalog/{name}"


async def _open_add_component(ctx: ShotContext) -> str:
    """Navigate to a fresh Add-component route and return the component id."""
    component_id = str(uuid.uuid4())
    # `commit`, not `domcontentloaded`: a dev server compiles the builder's
    # module graph on demand, and DOMContentLoaded waits on every deferred
    # module of it. Waiting on the first rendered element instead keeps the
    # navigation only as slow as the thing being shot.
    await ctx.page.goto(
        f"{ctx.viewer_url}/dashboard-edit/{ctx.dashboard_id}/component/add/{component_id}",
        wait_until="commit",
        timeout=_NAV_TIMEOUT_MS,
    )
    await ctx.page.get_by_test_id("component-source-catalog").wait_for(
        state="visible", timeout=_NAV_TIMEOUT_MS
    )
    await ctx.page.wait_for_timeout(600)
    await dismiss_notifications(ctx.page)
    return component_id


async def _open_catalog_browser(ctx: ShotContext) -> str:
    """Enter the catalog browser and wait until compose has resolved."""
    component_id = await _open_add_component(ctx)
    await ctx.page.get_by_test_id("component-source-catalog").click()
    # The preview panel only mounts once /catalog/project/{id}/compose has
    # answered and a first row has been auto-selected.
    await ctx.page.get_by_test_id("catalog-preview-panel").wait_for(
        state="visible", timeout=_NAV_TIMEOUT_MS
    )
    await ctx.page.wait_for_timeout(2_500)
    return component_id


async def _park_cursor(ctx: ShotContext) -> None:
    """Move the pointer off every interactive surface before a shot.

    Rows, render tabs and the Filters button all carry tooltips, and leaving the
    cursor over the preview iframe pops Plotly's modebar into the frame. The
    bottom-left gutter sits outside both panels.
    """
    await ctx.page.mouse.move(16, 870)
    await ctx.page.wait_for_timeout(600)


async def _select_output(ctx: ShotContext, output_id: str, render_index: int | None = None) -> None:
    """Click one offer, optionally switching to one of its render tabs."""
    await ctx.page.locator(
        f'[data-testid="catalog-match"][data-output-id="{output_id}"]'
    ).first.click()
    panel = ctx.page.locator(f'[data-testid="catalog-preview-panel"][data-output-id="{output_id}"]')
    await panel.wait_for(state="visible", timeout=20_000)
    if render_index is not None:
        # Two levels: the kind holding the render, then its pill when the kind has several.
        await ctx.page.locator(
            f'[data-testid="catalog-render-kind"][data-render-indices~="{render_index}"]'
        ).click()
        if await panel.get_attribute("data-selected-index") != str(render_index):
            await ctx.page.locator(
                f'[data-testid="catalog-render-tab"][data-render-index="{render_index}"]'
            ).click()
        await panel.and_(ctx.page.locator(f'[data-selected-index="{render_index}"]')).wait_for(
            state="visible", timeout=20_000
        )
    # The preview is an iframe loading its own bundle; give it time to paint.
    await ctx.page.wait_for_timeout(4_000)
    await _park_cursor(ctx)


@register("catalog_choice")
async def _catalog_choice(ctx: ShotContext) -> None:
    """Step 0 of Add component: build manually, or pick from the tools catalog."""
    await _open_add_component(ctx)
    await _page_shot_current(ctx, _cat("catalog_choice"))


@register("catalog_browser")
async def _catalog_browser(ctx: ShotContext) -> None:
    """The catalog browser: offers grouped by tool on the left, live preview on the right."""
    await _open_catalog_browser(ctx)
    await _select_output(ctx, CATALOG_DEMO_OUTPUT)
    await _page_shot_current(ctx, _cat("catalog_browser"))


@register("catalog_search")
async def _catalog_search(ctx: ShotContext) -> None:
    """Search narrows the offer list across tool, output, description and collection."""
    await _open_catalog_browser(ctx)
    await ctx.page.get_by_test_id("catalog-search").fill("coverage")
    await ctx.page.wait_for_timeout(1_200)
    await _select_output(ctx, "mosdepth_genome_coverage")
    await _page_shot_current(ctx, _cat("catalog_search"))


@register("catalog_filters")
async def _catalog_filters(ctx: ShotContext) -> None:
    """The Filters popover: facets for component type and data collection, with counts."""
    await _open_catalog_browser(ctx)
    # Both facet groups together are taller than the default viewport, and a
    # popover clipped at the fold reads as a broken list rather than a long one.
    viewport = ctx.page.viewport_size or {"width": 1440, "height": 900}
    await ctx.page.set_viewport_size({**viewport, "height": 1180})
    await ctx.page.get_by_role("button", name="Filters").click()
    await ctx.page.locator(".mantine-Popover-dropdown").first.wait_for(
        state="visible", timeout=10_000
    )
    await _park_cursor(ctx)
    await _page_shot_current(ctx, _cat("catalog_filters"))
    await ctx.page.set_viewport_size(viewport)


@register("catalog_render_tabs")
async def _catalog_render_tabs(ctx: ShotContext) -> None:
    """One output, several renders: the switcher reframes the preview at the target size."""
    await _open_catalog_browser(ctx)
    await _select_output(ctx, CATALOG_DEMO_OUTPUT, CATALOG_DEMO_RENDER)
    await _shot(ctx, '[data-testid="catalog-preview-panel"]', _cat("catalog_render_tabs"))


@register("catalog_details")
async def _catalog_details(ctx: ShotContext) -> None:
    """The details popover: which file matched, through which recipe, and where it is defined."""
    await _open_catalog_browser(ctx)
    await _select_output(ctx, CATALOG_DEMO_OUTPUT)
    await ctx.page.locator('[aria-label="Output details"]').click()
    dropdown = ctx.page.locator(".mantine-Popover-dropdown").first
    await dropdown.wait_for(state="visible", timeout=10_000)
    await ctx.page.wait_for_timeout(600)
    await _shot(ctx, ".mantine-Popover-dropdown", _cat("catalog_details"))


@register("catalog_use_snippet")
async def _catalog_use_snippet(ctx: ShotContext) -> None:
    """The copyable `use:` reference that addresses the same render from a dashboard YAML."""
    await _open_catalog_browser(ctx)
    await _select_output(ctx, CATALOG_DEMO_OUTPUT, CATALOG_DEMO_RENDER)
    await ctx.page.locator('[aria-label="Show use snippet"]').click()
    dropdown = ctx.page.locator(".mantine-Popover-dropdown").first
    await dropdown.wait_for(state="visible", timeout=10_000)
    await ctx.page.wait_for_timeout(600)
    await _shot(ctx, ".mantine-Popover-dropdown", _cat("catalog_use_snippet"))


@register("catalog_multiqc")
async def _catalog_multiqc(ctx: ShotContext) -> None:
    """MultiQC offers: one report, one row per section, each naming the tool it came from."""
    await _open_catalog_browser(ctx)
    await ctx.page.get_by_test_id("catalog-search").fill("multiqc")
    await ctx.page.wait_for_timeout(1_200)
    await _select_output(ctx, "multiqc_ivar")
    await _page_shot_current(ctx, _cat("catalog_multiqc"))


@register("catalog_design_step")
async def _catalog_design_step(ctx: ShotContext) -> None:
    """Edit drops the offer into the Design step, with Back to catalog preserving the browse."""
    await _open_catalog_browser(ctx)
    await _select_output(ctx, CATALOG_DEMO_OUTPUT, CATALOG_DEMO_RENDER)
    await ctx.page.get_by_test_id("catalog-edit-add").click()
    # "Back to catalog" only exists in the Design step, so it is the signal that
    # the step has mounted; the settle after it covers the preview render.
    await ctx.page.get_by_role("button", name="Back to catalog").wait_for(
        state="visible", timeout=_NAV_TIMEOUT_MS
    )
    await ctx.page.wait_for_timeout(6_000)
    await dismiss_notifications(ctx.page)
    await _page_shot_current(ctx, _cat("catalog_design_step"))


async def _add_catalog_component(ctx: ShotContext) -> str:
    """Add one catalog offer to the dashboard and return to the editor.

    Cached: the two provenance shots want the same tile, and running the picker
    twice would leave two copies of it on the dashboard.
    """
    global _added_component_id
    if _added_component_id:
        return _added_component_id
    component_id = await _open_catalog_browser(ctx)
    await _select_output(ctx, CATALOG_DEMO_OUTPUT, CATALOG_DEMO_RENDER)
    await ctx.page.get_by_test_id("catalog-add").click()
    await ctx.page.wait_for_url(f"**/dashboard-edit/{ctx.dashboard_id}", timeout=30_000)
    _added_component_id = component_id
    return component_id


async def _open_added_tile_action(ctx: ShotContext, aria_label: str) -> Locator:
    """Scroll the freshly added tile into view, open one of its chrome actions,
    and return the tile so a caller can frame it together with what it opened."""
    component_id = await _add_catalog_component(ctx)
    await ctx.page.goto(
        f"{ctx.viewer_url}/dashboard-edit/{ctx.dashboard_id}",
        wait_until="commit",
        timeout=_NAV_TIMEOUT_MS,
    )
    tile = ctx.page.locator(f'[data-component-id="{component_id}"]')
    await tile.wait_for(state="visible", timeout=_NAV_TIMEOUT_MS)
    await tile.scroll_into_view_if_needed()
    await ctx.page.wait_for_timeout(4_000)
    await dismiss_notifications(ctx.page)
    # The action row is hover-revealed, so the tile has to be under the cursor
    # before its buttons are clickable.
    await tile.hover()
    await ctx.page.wait_for_timeout(400)
    await tile.locator(f'[aria-label="{aria_label}"]').click()
    await ctx.page.locator(".mantine-Popover-dropdown").first.wait_for(
        state="visible", timeout=10_000
    )
    await ctx.page.wait_for_timeout(800)
    return tile


async def _union_clip(ctx: ShotContext, tile: Locator, dropdown: Locator) -> dict:
    """Bounding box covering tile and dropdown, padded, clamped to the viewport.

    Popovers render in a body-level portal, so an element screenshot of the tile
    would drop the dropdown it just opened. A clip over both keeps the flag and
    what it opens in one frame.
    """
    boxes = [box for box in (await tile.bounding_box(), await dropdown.bounding_box()) if box]
    pad = 12
    left = max(0, min(b["x"] for b in boxes) - pad)
    top = max(0, min(b["y"] for b in boxes) - pad)
    right = max(b["x"] + b["width"] for b in boxes) + pad
    bottom = max(b["y"] + b["height"] for b in boxes) + pad
    size = ctx.page.viewport_size or {"width": 1440, "height": 900}
    return {
        "x": left,
        "y": top,
        "width": min(right, size["width"]) - left,
        "height": min(bottom, size["height"]) - top,
    }


@register("catalog_tile_flag")
async def _catalog_tile_flag(ctx: ShotContext) -> None:
    """A catalog-sourced tile keeps its origin: tool, output, `use:` reference, definition link."""
    tile = await _open_added_tile_action(ctx, "Catalog origin")
    dropdown = ctx.page.locator(".mantine-Popover-dropdown").first
    await _clip_shot(ctx, await _union_clip(ctx, tile, dropdown), _cat("catalog_tile_flag"))


@register("catalog_inspector")
async def _catalog_inspector(ctx: ShotContext) -> None:
    """The metadata inspector: identity, resolved configuration, data source, catalog origin."""
    await _open_added_tile_action(ctx, "Component metadata")
    await _shot(ctx, ".mantine-Popover-dropdown", _cat("catalog_inspector"))


# ---- Cross-DC link inspection shots ---------------------------------------
# Driven against a project that owns at least one MultiQC `sample_mapping`
# link (the nf-core reference projects do). The links section is collapsed by
# default, so every shot here expands it first.


async def _open_links_section(ctx: ShotContext) -> None:
    """Open the project page and expand the Cross-DC links section."""
    await ctx.page.goto(
        f"{ctx.viewer_url}/projects/{ctx.project_id}", wait_until="domcontentloaded"
    )
    await ctx.page.wait_for_timeout(1_500)
    await dismiss_notifications(ctx.page)
    toggle = ctx.page.get_by_test_id("links-section-toggle")
    await toggle.wait_for(state="visible", timeout=15_000)
    await toggle.click()
    # Wait for a row rather than a fixed delay: the list is fetched on mount.
    await ctx.page.locator('[data-testid="inspect-link-btn"]').first.wait_for(
        state="visible", timeout=15_000
    )
    await ctx.page.wait_for_timeout(400)


@register("link_inspect_action")
async def _link_inspect_action(ctx: ShotContext) -> None:
    """Cross-DC links table with the per-row inspect (magnifier) action."""
    await _open_links_section(ctx)
    await _shot(ctx, '[data-testid="links-section"]', _rb("link_inspect_action"))


@register("link_mapping_modal")
async def _link_mapping_modal(ctx: ShotContext) -> None:
    """Standalone mapping inspector, opened from a sample_mapping link's magnifier."""
    await _open_links_section(ctx)
    row = ctx.page.locator("tr", has_text="sample_mapping").first
    await row.get_by_test_id("inspect-link-btn").click()
    # The preview resolves every distinct source value server-side; wait for
    # the grid to hold rows so the shot isn't the loading state.
    await ctx.page.locator('[data-testid="mapping-inspector-grid"] .ag-row').first.wait_for(
        state="visible", timeout=60_000
    )
    await ctx.page.wait_for_timeout(600)
    await _shot(ctx, '[data-testid="link-mapping-modal"]', _rb("link_mapping_modal"))


# ---- Funnel filtering shots ------------------------------------------------
# Driven against a dashboard with categorical (MultiSelect) filters. Funnel
# filtering is an author-level dashboard flag; these shots flip it with the
# panel's own toggle, which is per-page-view and writes nothing.

FUNNEL_PICKS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("species", ("Adelie",)),
    ("island", ("Torgersen", "Biscoe")),
    ("sex", ("male",)),
)


async def _filter_panel(ctx: ShotContext):
    """The filter panel Paper — located from the funnel toggle it contains."""
    return ctx.page.get_by_test_id("funnel-toggle").locator(
        "xpath=ancestor::*[contains(@class,'mantine-Paper-root')][1]"
    )


async def _open_funnel_panel(ctx: ShotContext) -> None:
    """Open the dashboard, reveal the filter panel and switch funnelling on."""
    await ctx.page.goto(
        f"{ctx.viewer_url}/dashboard/{ctx.dashboard_id}", wait_until="domcontentloaded"
    )
    await ctx.page.wait_for_timeout(6_000)
    await dismiss_notifications(ctx.page)
    rail = ctx.page.locator('[aria-label="Show filters"]')
    if await rail.count() and await rail.first.is_visible():
        await rail.first.click()
        await ctx.page.wait_for_timeout(800)
    toggle = ctx.page.get_by_test_id("funnel-toggle")
    await toggle.wait_for(state="visible", timeout=20_000)
    # The overview button is mounted-but-disabled while funnelling is off —
    # that is the state check, since the toggle itself only varies by variant.
    overview = ctx.page.get_by_test_id("funnel-view-button")
    if await overview.is_disabled():
        await toggle.click()
        await ctx.page.wait_for_timeout(1_500)


async def _apply_funnel_filters(ctx: ShotContext) -> None:
    """Select the categorical values the funnel captions describe."""
    for column, values in FUNNEL_PICKS:
        field = ctx.page.get_by_placeholder(f"Select {column}…")
        await field.wait_for(state="visible", timeout=15_000)
        await field.click()
        for value in values:
            await ctx.page.get_by_role("option", name=value, exact=True).first.click()
        await ctx.page.keyboard.press("Escape")
        # Each change debounces, refetches the availability sets and re-renders.
        await ctx.page.wait_for_timeout(2_500)


@register("funnel_panel_header")
async def _funnel_panel_header(ctx: ShotContext) -> None:
    """Panel header: title, attached funnel pair, overflow menu, Reset."""
    await _open_funnel_panel(ctx)
    await _apply_funnel_filters(ctx)
    box = await (await _filter_panel(ctx)).bounding_box()
    if not box:
        raise RuntimeError("filter panel not found")
    await _clip_shot(
        ctx,
        {"x": box["x"], "y": box["y"], "width": box["width"], "height": min(box["height"], 150)},
        _rb("funnel_panel_header"),
    )


@register("funnel_panel_highlighting")
async def _funnel_panel_highlighting(ctx: ShotContext) -> None:
    """Whole panel with funnelling on: per-value markers and n/N badges."""
    await _open_funnel_panel(ctx)
    await _apply_funnel_filters(ctx)
    panel = await _filter_panel(ctx)
    target = ctx.output_dir / f"{_rb('funnel_panel_highlighting')}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    await panel.screenshot(path=str(target))
    typer.echo(f"  → {_rel(target)}")


async def _open_funnel_overview(ctx: ShotContext):
    await ctx.page.get_by_test_id("funnel-view-button").click()
    modal = ctx.page.locator(".mantine-Modal-content").first
    await modal.wait_for(state="visible", timeout=20_000)
    # Plotly draws after the funnel counts land; wait for the trace itself.
    await ctx.page.locator(".mantine-Modal-content .js-plotly-plot").first.wait_for(
        state="visible", timeout=60_000
    )
    await ctx.page.wait_for_timeout(1_500)
    return modal


@register("funnel_overview")
async def _funnel_overview(ctx: ShotContext) -> None:
    """Funnel overview modal: cascading row counts + the stage list."""
    await _open_funnel_panel(ctx)
    await _apply_funnel_filters(ctx)
    await _open_funnel_overview(ctx)
    await _shot(ctx, ".mantine-Modal-content", _rb("funnel_overview"))


@register("funnel_overview_reordered")
async def _funnel_overview_reordered(ctx: ShotContext) -> None:
    """Same funnel with the last stage moved up — intermediate counts change,
    the final count does not."""
    await _open_funnel_panel(ctx)
    await _apply_funnel_filters(ctx)
    await _open_funnel_overview(ctx)
    await ctx.page.locator('[aria-label^="Move "][aria-label$=" earlier"]').last.click()
    await ctx.page.wait_for_timeout(3_000)
    await _shot(ctx, ".mantine-Modal-content", _rb("funnel_overview_reordered"))


# ---- Table joins (v1.23.0+) -------------------------------------------------
# Drive the bundled penguins example, which `depictio local up` seeds: two tables
# sharing `individual_id`. It already declares penguins_complete (inner); the
# shots add a second join of the same tables under another name.

JOIN_DEMO = {
    "name": "penguins_measured",
    "left": "physical_features",
    "right": "demographic_data",
    "how": "Left",
}


async def _pick_select(page: Page, test_id: str, value: str) -> None:
    """Choose `value` in the Mantine Select carrying data-testid `test_id`."""
    field = page.get_by_test_id(test_id)
    if await field.input_value() == value:
        return
    await field.click()
    await page.get_by_role("option", name=value, exact=True).first.click()


async def _open_join_modal(ctx: ShotContext, pause_ms: int = 0) -> Locator:
    """Open Add join on the project page and fill it with JOIN_DEMO; returns the
    modal once the preview for those inputs has landed. `pause_ms` slows each
    step down for the recording."""
    page = ctx.page
    await page.goto(f"{ctx.viewer_url}/projects/{ctx.project_id}")
    await wait_for_theme_applied(page, ctx.theme)
    button = page.get_by_test_id("add-join-btn")
    await button.wait_for(state="visible", timeout=20_000)
    await button.scroll_into_view_if_needed()
    await page.wait_for_timeout(pause_ms)
    await button.click()
    modal = page.locator(".mantine-Modal-content").filter(
        has=page.get_by_test_id("join-create-modal")
    )
    await modal.wait_for(state="visible", timeout=10_000)
    await page.wait_for_timeout(pause_ms)
    await _pick_select(page, "join-left", JOIN_DEMO["left"])
    await page.wait_for_timeout(pause_ms)
    await _pick_select(page, "join-right", JOIN_DEMO["right"])
    await page.wait_for_timeout(pause_ms)
    name = page.get_by_test_id("join-name")
    await name.fill("")
    await name.press_sequentially(JOIN_DEMO["name"], delay=60 if pause_ms else 0)
    await page.wait_for_timeout(pause_ms)
    await page.get_by_test_id("join-type").get_by_text(JOIN_DEMO["how"], exact=True).click()
    # The preview is debounced and recomputed on every change: wait for the
    # summary, then for the loader to go.
    await page.get_by_test_id("join-preview-summary").wait_for(state="visible", timeout=30_000)
    await page.locator('[data-testid="join-preview"] .mantine-Loader').wait_for(
        state="detached", timeout=30_000
    )
    await page.wait_for_timeout(600 + pause_ms)
    return modal


async def _join_rows(page: Page) -> Locator:
    await page.get_by_test_id("add-join-btn").wait_for(state="visible", timeout=20_000)
    # The joins arrive with the project's links, after the section renders.
    await page.wait_for_timeout(1_500)
    return page.get_by_test_id("join-row").filter(has_text=JOIN_DEMO["name"])


async def _delete_demo_join(ctx: ShotContext) -> None:
    """Delete the JOIN_DEMO join if the project has it, so its name is free."""
    await ctx.page.goto(f"{ctx.viewer_url}/projects/{ctx.project_id}")
    rows = await _join_rows(ctx.page)
    if await rows.count():
        await rows.first.get_by_test_id("delete-join-btn").click()
        await (
            ctx.page.get_by_test_id("delete-join-modal")
            .get_by_role("button", name="Delete join")
            .click()
        )
        await rows.first.wait_for(state="detached", timeout=30_000)


@register("join_create_modal")
async def _join_create_modal(ctx: ShotContext) -> None:
    """Create table join modal, filled in, with its preview (counts, unmatched
    rows, sample rows). Needs a viewport tall enough for the whole modal
    (--viewport-height 1300). Deletes the JOIN_DEMO join first, if any."""
    await _delete_demo_join(ctx)
    await _open_join_modal(ctx)
    # Hide the page behind the modal (everything but Mantine's portal), so its
    # teal header buttons do not show through the rounded corners or a
    # sub-pixel edge of the shot.
    await ctx.page.add_style_tag(
        content="body > *:not([data-portal]) { visibility: hidden !important; }"
        " .mantine-Modal-overlay { display: none !important; }"
    )
    await _shot(ctx, ".mantine-Modal-content", f"join_create_modal_{ctx.theme}")


@register("join_list")
async def _join_list(ctx: ShotContext) -> None:
    """Cross-DC links section with the Joins table (creates the JOIN_DEMO join
    first when missing)."""
    await ctx.page.goto(f"{ctx.viewer_url}/projects/{ctx.project_id}")
    rows = await _join_rows(ctx.page)
    if not await rows.count():
        await _open_join_modal(ctx)
        await ctx.page.get_by_test_id("join-create-btn").click()
        await rows.first.wait_for(state="visible", timeout=60_000)
        await ctx.page.reload()
    await wait_for_theme_applied(ctx.page, ctx.theme)
    section = ctx.page.get_by_test_id("links-section")
    await section.get_by_test_id("joins-list").wait_for(state="visible", timeout=20_000)
    await section.scroll_into_view_if_needed()
    await dismiss_notifications(ctx.page)
    await _shot(ctx, '[data-testid="links-section"]', f"join_list_{ctx.theme}")


@register("join_create_video")
async def _join_create_video(ctx: ShotContext) -> None:
    """Recording of creating the JOIN_DEMO join, ending on the Joins table.
    Deletes an existing join of that name first. Writes join_create_<theme>.webm;
    convert it to an H.264 mp4 for the docs (see CLAUDE.md, Screenshot System)."""
    await _delete_demo_join(ctx)
    browser = ctx.page.context.browser
    assert browser is not None
    size = ctx.page.viewport_size or {"width": 1440, "height": 900}
    context = await browser.new_context(
        viewport=size,
        record_video_dir=str(ctx.output_dir / "_video_tmp"),
        record_video_size=size,
    )
    await context.add_init_script(
        f"localStorage.setItem('theme-store', {json.dumps(json.dumps({'colorScheme': ctx.theme}))});"
    )
    page = await context.new_page()
    rec = ShotContext(
        page=page,
        viewer_url=ctx.viewer_url,
        project_id=ctx.project_id,
        dashboard_id=ctx.dashboard_id,
        output_dir=ctx.output_dir,
        theme=ctx.theme,
    )
    await _open_join_modal(rec, pause_ms=700)
    await page.wait_for_timeout(1_500)
    await page.get_by_test_id("join-create-btn").click()
    joined = page.get_by_test_id("join-row").filter(has_text=JOIN_DEMO["name"])
    await joined.first.wait_for(state="visible", timeout=60_000)
    await page.get_by_test_id("joins-list").scroll_into_view_if_needed()
    await page.wait_for_timeout(2_500)
    video = page.video
    await context.close()
    if video is None:
        raise RuntimeError("Playwright recorded no video")
    target = ctx.output_dir / f"join_create_{ctx.theme}.webm"
    target.parent.mkdir(parents=True, exist_ok=True)
    await video.save_as(str(target))
    typer.echo(f"  → {_rel(target)}")


# ---- CLI ------------------------------------------------------------------


@app.command(name="list")
def list_shots() -> None:
    """List available shot names."""
    for name in sorted(REGISTRY):
        typer.echo(name)


@app.command()
def run(
    version: str = typer.Option(
        "",
        "--version",
        help="Optional release tag used as an output subdirectory. Omit to write "
        "straight into <output-root>/react/, which is where the docs site now "
        "reads its images from.",
    ),
    shot: list[str] = typer.Option(
        None,
        "--shot",
        help="Shot name(s) to capture; omit to run all.",
    ),
    viewer_url: str = typer.Option(
        "http://localhost:5173", "--viewer-url", help="React (Beta) Vite dev URL."
    ),
    project_id: str = typer.Option(
        ..., "--project-id", help="Project to drive (must contain MultiQC + table DCs)."
    ),
    dashboard_id: str = typer.Option(
        "6824cb3b89d2b72169309737",
        "--dashboard-id",
        help="Dashboard ID used by future dashboard-page shots.",
    ),
    output_root: Path = typer.Option(
        DEFAULT_DOCS_IMAGE_ROOT,
        "--output-root",
        help="Parent dir for <version>/ subfolders.",
    ),
    watch_project_name: str = typer.Option(
        "Watcher Demo",
        "--watch-project-name",
        help="Project name whose watcher-driven ingestion run should be captured.",
    ),
    theme: str = typer.Option(
        "light",
        "--theme",
        help="Colour scheme to seed (light|dark). Theme-aware shots suffix the "
        "filename with _<theme>; run once per theme for the docs light/dark pair.",
    ),
    journal: Path = typer.Option(
        None,
        "--journal",
        help="JSON file seeded into localStorage as the realtime event log "
        "(depictio.realtime.journal). Needed by the realtime_* shots, whose log, "
        "hover-card and highlight states only exist once events have been seen.",
    ),
    seed_auth: bool = typer.Option(
        True,
        "--seed-auth/--no-seed-auth",
        help="Seed the local admin token into localStorage. Disable when driving "
        "an instance in unauthenticated mode that the local token doesn't belong to.",
    ),
    local_home: Path = typer.Option(
        None,
        "--local-home",
        help="Drive a `depictio local up` server instead of the Docker dev stack: "
        "its home (DEPICTIO_LOCAL_HOME, default ~/.depictio/local). The viewer URL "
        "becomes http://127.0.0.1:<api port of ports.json> and the token is read "
        "from <home>/cli/admin_config.yaml.",
    ),
    scale: float = typer.Option(
        1.0,
        "--scale",
        help="Device scale factor; 2 gives the retina-sized element shots the docs use.",
    ),
    viewport_width: int = typer.Option(1440, "--viewport-width"),
    viewport_height: int = typer.Option(900, "--viewport-height"),
    headless: bool = typer.Option(True, "--headless/--headed"),
) -> None:
    """Capture one or more named shots into <output-root>/<version>/."""
    admin_config = ADMIN_CONFIG_PATH
    if local_home is not None:
        local_home = local_home.expanduser()
        ports_file = local_home / "ports.json"
        if not ports_file.exists():
            raise typer.BadParameter(f"{ports_file} not found: run `depictio local up` first.")
        viewer_url = f"http://127.0.0.1:{json.loads(ports_file.read_text())['api']}"
        admin_config = local_home / "cli" / "admin_config.yaml"
    if theme not in ("light", "dark"):
        raise typer.BadParameter(f"--theme must be 'light' or 'dark', got {theme!r}.")
    if journal is not None and not journal.exists():
        raise typer.BadParameter(f"--journal file not found: {journal}")
    output_dir = output_root / version
    output_dir.mkdir(parents=True, exist_ok=True)
    names = shot or sorted(REGISTRY)
    unknown = [n for n in names if n not in REGISTRY]
    if unknown:
        raise typer.BadParameter(f"Unknown shot(s): {unknown}. Run `list` to see available names.")
    typer.echo(f"📸 Capturing {len(names)} shot(s) [{theme}] into {output_dir}")
    asyncio.run(
        _run(
            names,
            viewer_url,
            project_id,
            dashboard_id,
            output_dir,
            viewport_width,
            viewport_height,
            headless,
            theme,
            journal,
            seed_auth,
            watch_project_name,
            admin_config,
            scale,
        )
    )


async def _run(
    names: list[str],
    viewer_url: str,
    project_id: str,
    dashboard_id: str,
    output_dir: Path,
    vw: int,
    vh: int,
    headless: bool,
    theme: str,
    journal: Path | None = None,
    seed_auth: bool = True,
    watch_project_name: str = "Watcher Demo",
    admin_config: Path = ADMIN_CONFIG_PATH,
    scale: float = 1.0,
) -> None:
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        context = await browser.new_context(
            viewport={"width": vw, "height": vh}, device_scale_factor=scale
        )
        # Seed auth + theme in localStorage via init script so they are present
        # BEFORE any page script runs — early API calls (listProjectLinks,
        # listChildTabs) and the SPA's readInitialColorScheme both fire on first
        # paint, so a post-navigation setItem is too late.
        if seed_auth:
            init_script = build_localstorage_init_script(_load_token_payload(admin_config), theme)
        else:
            # Theme only — writing an empty `local-store` would look like a
            # broken session rather than no session at all.
            init_script = (
                f"localStorage.setItem('theme-store',"
                f" {json.dumps(json.dumps({'colorScheme': theme}))});"
            )
        await context.add_init_script(init_script)
        if journal is not None:
            # Same reasoning: the RealtimeIndicator reads the journal in a
            # useState initialiser, i.e. on first render.
            await context.add_init_script(
                f"localStorage.setItem({json.dumps(REALTIME_JOURNAL_KEY)},"
                f" {json.dumps(journal.read_text())});"
            )
        page = await context.new_page()
        ctx = ShotContext(
            page=page,
            viewer_url=viewer_url,
            project_id=project_id,
            dashboard_id=dashboard_id,
            output_dir=output_dir,
            theme=theme,
            watch_project_name=watch_project_name,
        )
        for name in names:
            typer.echo(f"• {name}")
            try:
                await REGISTRY[name](ctx)
            except Exception as exc:
                typer.echo(f"  ✗ {exc}", err=True)
        await browser.close()


if __name__ == "__main__":
    app()
