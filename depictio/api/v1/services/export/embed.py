"""Build a self-contained HTML page rendering one dashboard component offline.

This is the format with near-total coverage. It injects a precomputed payload into
a prebuilt single-file React bundle that runs the viewer's *real*
``ComponentRenderer`` — so component types with no server-side figure (tables,
cards, images, and the advanced-viz kinds whose Plotly spec is built in
TypeScript) render correctly without any Python port.

The payload shape and its keying rules come from
``depictio/viewer/src/offline/mockApi.ts``, the offline API shim the bundle is
built against. Two keying rules matter:

* figure / table / map / image / multiqc are keyed by component ``index``
* interactive / advanced_viz are keyed by ``dc_id``

The second rule is a collision risk on a real dashboard, where two advanced-viz
components can share a data collection. We do what the catalog preview does and
rewrite ``dc_id`` in the *embedded copy* of the metadata to a synthetic
per-component value, so payload keys are unique. Nothing inside the offline bundle
needs the real id.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.services.export.bundle import (
    OfflineBundleError,
    inject,
    svg_data_uris,
)

# Shared with the serverless bundle, in a module with no FastAPI import.
from depictio.api.v1.services.export.companions import (
    _FIXED_COMPANION_COLUMNS,  # noqa: F401 - re-exported for callers and tests
    _NOT_TABLE_COMPANION_KEYS,  # noqa: F401
    _companion_dc_ids,
)
from depictio.models.models.base import PyObjectId, convert_objectid_to_str

#: Placeholder the embed bundle emits for its payload.
EMBED_SENTINEL = "__DEPICTIO_EMBED_PAYLOAD__"

#: Prebuilt single-file bundle (`pnpm --filter depictio-viewer run build:embed`).
_VIEWER_DIR = Path(__file__).resolve().parents[4] / "viewer"
EMBED_TEMPLATE_PATH = _VIEWER_DIR / "dist-embed" / "embed.html"

_BUILD_HINT = "cd depictio/viewer && pnpm run build:embed"


def _synthetic_dc_id(index: str, suffix: str = "") -> str:
    """Per-component data key, replacing the real ``dc_id`` in the embedded copy."""
    return f"embed::{index}{f'::{suffix}' if suffix else ''}"


def _empty_data() -> dict[str, Any]:
    """The ``OfflineData`` shape mockApi.ts expects, with every bucket present."""
    return {
        "figures": {},
        "tables": {},
        "maps": {},
        "images": {},
        "multiqc": {},
        "multiqcGeneralStats": {},
        "cards": {"values": {}, "secondary": {}, "aggregations": {}},
        "unique": {},
        "ranges": {},
        "specs": {},
        # `{dcId -> {column -> dtype}}`. Advanced-viz renderers read the DC schema
        # to widen the column set their stored config names; without it here they
        # fall back to fetching, which the embed's own CSP blocks.
        "schemas": {},
        "advancedVizData": {},
        "compute": {},
    }


def _logo_data_uris() -> dict[str, str]:
    """Inline the MultiQC logos so they survive going offline."""
    return svg_data_uris(
        _VIEWER_DIR / "public" / "logos",
        {
            f"/dashboard-beta/logos/{name}": name
            for name in ("multiqc_icon_dark.svg", "multiqc_icon_white.svg")
        },
    )


def _script_hashes(html: str) -> list[str]:
    """SHA-256 hashes of every inline ``<script>`` body, for the CSP.

    Preferable to ``'unsafe-inline'``: the bundle's scripts are known at the moment
    we serve them, so they can be pinned exactly.
    """
    import base64
    import re

    hashes: list[str] = []
    for match in re.finditer(
        r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.DOTALL | re.IGNORECASE
    ):
        digest = hashlib.sha256(match.group(1).encode()).digest()
        hashes.append(base64.b64encode(digest).decode())
    return hashes


def build_embed_csp(*, basemaps: bool = False) -> str:
    """CSP for an embed response.

    ``connect-src 'none'`` is the interesting one: the bundle makes no network
    calls at all, so declaring that both hardens the page and proves the claim.
    A map is the one exception (``basemaps``): maplibre fetches its style, glyphs
    and vector tiles from the basemap CDNs, so a map embed may reach those and
    nothing else, or it draws its legend over grey.

    The rest follows the viewer's own policy (``configs/security_headers.py``),
    for the same renderers: ``'unsafe-eval'`` because Plotly's WebGL traces
    compile their draw commands at runtime (every volcano, Manhattan, dot plot,
    QQ, lollipop and embedding), and ``worker-src blob:`` because maplibre parses
    tiles in workers it starts from blob: URLs.
    """
    from depictio.api.v1.configs.security_headers import BASEMAP_CONNECT_SRC

    origins = list(settings.fastapi.embed_allowed_origins)
    frame_ancestors = " ".join(origins) if origins else "'none'"
    if not origins:
        logger.info(
            "export: DEPICTIO_FASTAPI_EMBED_ALLOWED_ORIGINS is empty — embeds render "
            "standalone but cannot be framed by any site."
        )
    connect_src = BASEMAP_CONNECT_SRC if basemaps else "'none'"
    img_src = f"data: blob: {BASEMAP_CONNECT_SRC}" if basemaps else "data: blob:"
    return (
        "default-src 'none'; "
        "script-src {script_src} 'unsafe-eval'; "
        "worker-src blob:; "
        "style-src 'unsafe-inline'; "
        f"img-src {img_src}; "
        "font-src data:; "
        f"connect-src {connect_src}; "
        f"frame-ancestors {frame_ancestors}; "
        "base-uri 'none'; "
        "form-action 'none'"
    )


def _finalise_csp(html: str, *, basemaps: bool = False) -> str:
    """Resolve the ``script-src`` placeholder against the served HTML."""
    template = build_embed_csp(basemaps=basemaps)
    if settings.fastapi.embed_csp_unsafe_inline:
        return template.format(script_src="'unsafe-inline'")
    hashes = _script_hashes(html)
    if not hashes:
        # No inline script found — either the bundle changed shape or it loads
        # externally. 'self' is the safe interpretation; the escape hatch exists
        # for when it isn't.
        return template.format(script_src="'self'")
    return template.format(script_src=" ".join(f"'sha256-{h}'" for h in hashes))


# --- per-type payload builders ---------------------------------------------
#
# Each returns nothing and mutates `data` in place, mirroring how mockApi.ts reads
# it. They call the same render handlers the live viewer uses, so an embed and the
# dashboard cannot diverge.


async def _add_figure(data, dashboard_id, component_id, filters, theme, user, token) -> None:
    from fastapi import Response

    from depictio.api.v1.endpoints.dashboards_endpoints.routes import render_figure_endpoint

    data["figures"][component_id] = await render_figure_endpoint(
        dashboard_id=dashboard_id,
        component_id=component_id,
        request={"filters": filters, "theme": theme},
        # The handler only uses this to set an X-Celery-Path diagnostic header,
        # which is meaningless for an embed; a throwaway Response absorbs it.
        response=Response(),
        current_user=user,
        access_token=token,
    )


def _add_map(data, dashboard_id, component_id, filters, theme, user, token) -> None:
    from depictio.api.v1.endpoints.dashboards_endpoints.routes import render_map_endpoint

    data["maps"][component_id] = render_map_endpoint(
        dashboard_id=dashboard_id,
        component_id=component_id,
        request={"filters": filters, "theme": theme},
        current_user=user,
        access_token=token,
    )


def _add_table(data, dashboard_id, component_id, filters, user, token) -> None:
    from fastapi import Response

    from depictio.api.v1.endpoints.dashboards_endpoints.routes import render_table_endpoint

    # The offline shim slices client-side from one block, so fetch the page the
    # viewer would show rather than the whole table.
    result = render_table_endpoint(
        dashboard_id=dashboard_id,
        component_id=component_id,
        request={"filters": filters, "start": 0, "limit": 1000},
        # Absorbs the render's diagnostic headers, as in _add_figure.
        response=Response(),
        current_user=user,
        access_token=token,
    )
    data["tables"][component_id] = {
        "columns": result.get("columns") or [],
        "rows": result.get("rows") or [],
        "total": result.get("total") or 0,
    }


def _add_image(data, dashboard_id, component_id, filters, user, token) -> None:
    from depictio.api.v1.endpoints.dashboards_endpoints.routes import (
        render_image_paths_endpoint,
    )

    data["images"][component_id] = render_image_paths_endpoint(
        dashboard_id=dashboard_id,
        component_id=component_id,
        request={"filters": filters},
        current_user=user,
        access_token=token,
    )


def _add_card(data, dashboard_id, component_id, filters, user, token) -> None:
    from depictio.api.v1.endpoints.dashboards_endpoints.routes import bulk_compute_cards

    result = bulk_compute_cards(
        dashboard_id=dashboard_id,
        request={"filters": filters, "component_ids": [component_id]},
        current_user=user,
        access_token=token,
    )
    cards = data["cards"]
    for key, bucket in (
        ("values", "values"),
        ("secondary_values", "secondary"),
        ("aggregations", "aggregations"),
    ):
        value = (result.get(key) or {}).get(component_id)
        if value is not None:
            cards[bucket][component_id] = value


def _add_multiqc(data, dashboard_id, component_id, component, filters, theme, user) -> None:
    from fastapi.responses import JSONResponse

    from depictio.api.v1.endpoints.dashboards_endpoints.routes import (
        _resolve_selected_keys,
        render_multiqc_endpoint,
        render_multiqc_general_stats_endpoint,
    )

    *_, is_general_stats = _resolve_selected_keys(component)
    handler = render_multiqc_general_stats_endpoint if is_general_stats else render_multiqc_endpoint
    result = handler(
        dashboard_id=dashboard_id,
        component_id=component_id,
        request={"filters": filters, "theme": theme},
        current_user=user,
    )
    if isinstance(result, JSONResponse):
        raise HTTPException(
            status_code=503,
            detail={
                "code": "multiqc_cache_warming",
                "message": (
                    "MultiQC figures for this data collection are still being prepared. "
                    "Retry shortly."
                ),
            },
        )
    bucket = "multiqcGeneralStats" if is_general_stats else "multiqc"
    data[bucket][component_id] = result


async def _dc_specs(real_dc_id: Any, user: Any) -> Any:
    """Column specs (types, min/max) of a data collection, ``{}`` when unreadable."""
    from depictio.api.v1.endpoints.deltatables_endpoints.routes import specs as fetch_specs

    try:
        return await fetch_specs(data_collection_id=real_dc_id, current_user=user)
    except Exception as exc:
        logger.warning("export: specs lookup failed for dc=%s: %s", real_dc_id, exc)
        return {}


async def _add_interactive(data, component, synthetic_dc_id, user) -> None:
    """Populate the value universe an interactive control needs to render.

    Keyed by the synthetic dc_id so a dashboard with several controls over the
    same data collection does not collide.
    """
    column = component.get("column_name")
    real_dc_id = component.get("dc_id")

    specs = await _dc_specs(real_dc_id, user)
    data["specs"][synthetic_dc_id] = specs

    if not column:
        return

    # Derive min/max from the specs the same way fetchColumnRange does in api.ts,
    # rather than issuing a second query.
    entry: dict[str, Any] = {}
    if isinstance(specs, list):
        entry = next((e for e in specs if e.get("name") == column), {}) or {}
        entry = entry.get("specs") or {}
    elif isinstance(specs, dict):
        entry = (specs.get(column) or {}) if isinstance(specs.get(column), dict) else {}
    data["ranges"][f"{synthetic_dc_id}::{column}"] = {
        "min": entry.get("min"),
        "max": entry.get("max"),
    }

    try:
        from bson import ObjectId

        from depictio.api.v1.deltatables_utils import load_deltatable_lite
        from depictio.api.v1.services.export.delta_location import init_data_for

        # Without init_data the loader falls back to an authenticated HTTP call it
        # cannot make from here, and the control renders with an empty option list
        # while the response still looks healthy. See delta_location.py.
        init_data = init_data_for(real_dc_id, component.get("dc_config") or {})
        if not init_data:
            raise LookupError(f"data collection {real_dc_id} has no materialised Delta table")

        df = load_deltatable_lite(
            workflow_id=ObjectId(str(component.get("wf_id"))),
            data_collection_id=str(real_dc_id),
            select_columns=[column],
            load_for_options=True,
            init_data=init_data,
        )
        values = [v for v in df.get_column(column).unique().to_list() if v is not None]
        data["unique"][f"{synthetic_dc_id}::{column}"] = sorted(str(v) for v in values)
    except Exception as exc:
        logger.warning(
            "export: unique-values lookup failed for dc=%s col=%s: %s", real_dc_id, column, exc
        )
        data["unique"][f"{synthetic_dc_id}::{column}"] = []


async def _add_dc_schema(data, component, synthetic_dc_id, user) -> None:
    """Precompute the DC schema several advanced-viz renderers ask for.

    ``ComplexHeatmap``, ``Upset``, ``Embedding`` and ``Rarefaction`` all call
    ``fetchPolarsSchema`` to discover columns their stored config under-specifies.
    They catch failures, so omitting this does not break a render — it just means
    the request escapes the bundle and is refused by the embed's own
    ``connect-src 'none'``, leaving a CSP violation in the host page's console.

    Best-effort: a DC with no materialised Delta table simply has no schema, and
    the renderers' fallback path handles that.
    """
    from depictio.api.v1.endpoints.datacollections_endpoints.utils import (
        _get_data_collection_polars_schema,
    )

    real_dc_id = component.get("dc_id")
    if not real_dc_id:
        return
    try:
        data["schemas"][synthetic_dc_id] = await _get_data_collection_polars_schema(
            PyObjectId(str(real_dc_id)), user
        )
    except Exception as exc:
        logger.warning("export: schema lookup failed for dc=%s: %s", real_dc_id, exc)


def _add_advanced_viz(
    data, component, synthetic_dc_id, filters, viz_kind, user, access_token
) -> None:
    """Precompute whatever the advanced-viz renderer would have fetched.

    Three shapes, matching the three fetch paths in mockApi.ts: ``compute`` for the
    Celery-backed kinds, ``advancedVizData`` for the tidy-data kinds, and a
    ``::newick`` entry for the phylogenetic tree.
    """
    from depictio.api.v1.endpoints.dashboards_endpoints.routes import _build_filter_metadata
    from depictio.api.v1.services.advanced_viz.data import load_tidy_columns
    from depictio.api.v1.services.export.compute import needs_compute, run_compute

    config = component.get("config") or {}
    filter_metadata = _build_filter_metadata(filters)
    wf_id = str(component.get("wf_id"))
    real_dc_id = str(component.get("dc_id"))

    if needs_compute(viz_kind, config):
        data["compute"][synthetic_dc_id] = run_compute(
            str(viz_kind), component, filter_metadata, access_token
        )
        return

    if viz_kind == "phylogenetic":
        # The tree lives in a *different* DC named inside config, so it needs its
        # own synthetic key — see PhylogeneticRenderer.tsx:134.
        from depictio.api.v1.endpoints.advanced_viz_endpoints.routes import (
            get_phylogeny_newick,
        )

        tree_dc_id = PyObjectId(str(config.get("tree_dc_id") or real_dc_id))
        tree_key = _synthetic_dc_id(str(component.get("index")), "tree")
        try:
            data["advancedVizData"][f"{tree_key}::newick"] = get_phylogeny_newick(
                data_collection_id=tree_dc_id, current_user=user
            )
        except Exception as exc:
            logger.warning("export: newick load failed for dc=%s: %s", tree_dc_id, exc)
        # The tip metadata is read from its own collection, by its real id
        # (the renderer asks for `metadata_dc_id`); the component's own
        # collection may be the tree itself, which has no rows to read.
        metadata_dc_id = config.get("metadata_dc_id")
        if metadata_dc_id:
            columns = _advanced_viz_columns(config)
            if columns:
                data["advancedVizData"][str(metadata_dc_id)] = load_tidy_columns(
                    wf_id=str(config.get("metadata_wf_id") or wf_id),
                    dc_id=str(metadata_dc_id),
                    columns=columns,
                    filter_metadata=filter_metadata,
                    current_user=user,
                    access_token=access_token,
                    viz_kind=viz_kind,
                )
        return

    # A volcano opening on its MA view may read an MA table of its own. The
    # renderer asks for it by its real id, which the embedded config keeps.
    from depictio.api.v1.services.advanced_viz.figure_registry import required_columns
    from depictio.api.v1.services.advanced_viz.views import plan_for

    plan = plan_for(component)
    if plan is not None and plan.source is not None:
        ma_wf_id, ma_dc_id = plan.source
        data["advancedVizData"][ma_dc_id] = load_tidy_columns(
            wf_id=ma_wf_id,
            dc_id=ma_dc_id,
            columns=required_columns("ma", plan.config),
            filter_metadata=filter_metadata,
            current_user=user,
            access_token=access_token,
            viz_kind=plan.kind,
        )

    columns = _advanced_viz_columns(config)
    if columns:
        data["advancedVizData"][synthetic_dc_id] = trim_ranked_rows(
            load_tidy_columns(
                wf_id=wf_id,
                dc_id=real_dc_id,
                columns=columns,
                filter_metadata=filter_metadata,
                current_user=user,
                access_token=access_token,
                viz_kind=viz_kind,
            ),
            config,
        )
        _add_table_companions(
            data,
            config,
            columns=columns,
            wf_id=wf_id,
            filter_metadata=filter_metadata,
            viz_kind=viz_kind,
            user=user,
            access_token=access_token,
        )


def _is_table_dc(dc_id: str) -> bool:
    """Whether the collection is a ``table`` (rows in a Delta table the data route reads).

    An ``indexed_file`` collection (a structure, a PAE matrix) has objects, not
    rows, and the route answers 404 for it.
    """
    from bson import ObjectId

    from depictio.api.v1.deltatables_utils import _get_dc_type_from_db

    try:
        dc_type = _get_dc_type_from_db(ObjectId(dc_id))
    except Exception:  # not an ObjectId
        return False
    return str(dc_type or "").lower() == "table"


def _add_table_companions(
    data: dict[str, Any],
    config: dict[str, Any],
    *,
    columns: list[str],
    wf_id: str,
    filter_metadata: list[dict],
    viz_kind: str | None,
    user: Any,
    access_token: str | None,
) -> None:
    """Embed the table collections a tile reads beside its own, under their real ids.

    An HMM logo draws the hits that matched its model from ``hits_dc_id``, a
    sequence track its domains and variants from ``domains_dc_id`` and
    ``variants_dc_id``. The offline shim answers a request by ``dc_id`` alone, so
    a companion left out of the payload makes the tile report it unavailable.
    ``indexed_file`` companions (structures, PAE matrices) are skipped: their
    objects are fetched from storage at render time, which no offline page can
    do (``HTML_UNAVAILABLE_KINDS`` says so for those kinds). A companion that
    cannot be read costs the tile that lane, not the export.
    """
    from depictio.api.v1.services.advanced_viz.data import load_tidy_columns

    for dc_id, (companion_wf_id, fixed) in _companion_dc_ids(config).items():
        if dc_id in data["advancedVizData"]:
            continue
        if not _is_table_dc(dc_id):
            logger.info("export: companion dc=%s is not a table; left out of the payload", dc_id)
            continue
        try:
            data["advancedVizData"][dc_id] = load_tidy_columns(
                wf_id=companion_wf_id or wf_id,
                dc_id=dc_id,
                columns=list(dict.fromkeys([*columns, *fixed])),
                filter_metadata=filter_metadata,
                current_user=user,
                access_token=access_token,
                viz_kind=viz_kind,
            )
        except Exception as exc:
            logger.warning("export: companion table dc=%s not embedded: %s", dc_id, exc)


def _advanced_viz_columns(config: dict[str, Any]) -> list[str]:
    """Every column the config binds, without needing a per-kind resolver.

    Advanced-viz configs name their bindings with ``*_col`` / ``*_cols`` keys, so
    collecting those covers any kind — including ones with no Python builder.
    """
    columns: list[str] = []
    for key, value in config.items():
        if not (key.endswith("_col") or key.endswith("_cols")):
            continue
        if isinstance(value, str) and value:
            columns.append(value)
        elif isinstance(value, list):
            columns.extend(v for v in value if isinstance(v, str) and v)
    columns.extend(_nested_binding_columns(config))
    return list(dict.fromkeys(columns))


def _nested_binding_columns(config: dict[str, Any]) -> list[str]:
    """Columns a config binds outside ``*_col`` / ``*_cols`` keys.

    A ranked table draws ``columns[].column`` (with the ``max_from`` / ``min_from``
    columns its bars scale on) and lists ``popover_columns`` and
    ``popover_grid_columns`` on hover; none of those end in ``_col(s)``.
    """
    found: list[str] = []
    cells = config.get("columns")
    if isinstance(cells, list):
        for cell in cells:
            if isinstance(cell, dict):
                found.extend(
                    v for v in (cell.get("column"), cell.get("max_from"), cell.get("min_from")) if v
                )
    for key in ("popover_columns", "popover_grid_columns"):
        value = config.get(key)
        if isinstance(value, list):
            found.extend(v for v in value if isinstance(v, str) and v)
    return [c for c in found if isinstance(c, str)]


#: Rows a ranked table ships beyond its ``top_n``: its own ordering is stable, so
#: the margin only absorbs ties at the cut.
RANKED_TABLE_MARGIN = 50


def trim_ranked_rows(loaded: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Keep the best rows of a ranked table's data: ``top_n`` plus a margin.

    The tile draws its ``top_n`` after ordering by ``sort_col`` (else
    ``score_col``), so the rest of a large table is never drawn. Left alone when
    the tile filters rows itself (``filter_col`` / ``min_score``): which rows
    survive then depends on the filter, not on the order.
    """
    if config.get("viz_kind") != "ranked_table":
        return loaded
    if config.get("min_score") is not None or config.get("filter_values"):
        return loaded
    rows = loaded.get("rows")
    key = config.get("sort_col") or config.get("score_col") or "score"
    if not isinstance(rows, dict) or key not in rows:
        return loaded
    keep = int(config.get("top_n") or 50) + RANKED_TABLE_MARGIN
    values = rows[key]
    if len(values) <= keep:
        return loaded
    descending = config.get("descending", True) is not False
    present = [i for i, v in enumerate(values) if v is not None]
    present.sort(key=lambda i: values[i], reverse=descending)
    chosen = sorted(present[:keep])
    trimmed = {c: [v[i] for i in chosen] for c, v in rows.items()}
    return {**loaded, "rows": trimmed, "row_count": len(chosen)}


def _tab_family(dashboard_id: Any, current_user: Any) -> list[dict[str, Any]]:
    """The tabs a text tile's `tab:` links name, as the dashboard's sidebar lists them.

    A link wears its tab's icon and colour; the embed has no tab family to read
    them from, so the payload carries one. A caller who may not read the family
    gets none, and the links render as plain text.
    """
    from depictio.api.v1.endpoints.dashboards_endpoints.routes import _resolve_tab_family

    projection = {
        "_id": 0,
        "dashboard_id": 1,
        "parent_dashboard_id": 1,
        "title": 1,
        "subtitle": 1,
        "main_tab_name": 1,
        "icon": 1,
        "icon_color": 1,
        "tab_icon": 1,
        "tab_icon_color": 1,
    }
    try:
        _, tabs = _resolve_tab_family(dashboard_id, current_user, projection)
    except HTTPException:
        return []
    return [convert_objectid_to_str(tab) for tab in tabs]


async def build_component_embed_payload(
    *,
    dashboard_doc: dict,
    component: dict,
    theme: str,
    filters: list[dict],
    access_token: str | None,
    current_user: Any,
) -> dict[str, Any]:
    """Compute the ``window.__DEPICTIO_EMBED__`` blob for one component."""
    component_id = str(component.get("index"))
    component_type = component.get("component_type") or ""
    dashboard_id = dashboard_doc.get("dashboard_id")

    from depictio.api.v1.services.export.capabilities import resolve_viz_kind

    viz_kind = resolve_viz_kind(component.get("viz_kind"))
    data = _empty_data()
    tabs: list[dict[str, Any]] = []

    # The embedded metadata is a copy: dc_id is rewritten to a per-component value
    # so the dc-keyed payload buckets cannot collide.
    embedded = convert_objectid_to_str(dict(component))
    synthetic = _synthetic_dc_id(component_id)
    if component_type in ("interactive", "advanced_viz"):
        embedded["dc_id"] = synthetic
        if component_type == "advanced_viz" and (component.get("config") or {}).get("tree_dc_id"):
            embedded.setdefault("config", {})
            embedded["config"] = {
                **embedded["config"],
                "tree_dc_id": _synthetic_dc_id(component_id, "tree"),
            }

    if component_type == "figure":
        await _add_figure(
            data, dashboard_id, component_id, filters, theme, current_user, access_token
        )
    elif component_type == "map":
        _add_map(data, dashboard_id, component_id, filters, theme, current_user, access_token)
    elif component_type == "table":
        _add_table(data, dashboard_id, component_id, filters, current_user, access_token)
    elif component_type == "image":
        _add_image(data, dashboard_id, component_id, filters, current_user, access_token)
    elif component_type == "card":
        _add_card(data, dashboard_id, component_id, filters, current_user, access_token)
    elif component_type == "multiqc":
        _add_multiqc(data, dashboard_id, component_id, component, filters, theme, current_user)
    elif component_type == "interactive":
        await _add_interactive(data, component, synthetic, current_user)
    elif component_type == "advanced_viz":
        _add_advanced_viz(data, component, synthetic, filters, viz_kind, current_user, access_token)
        # Several kinds read the DC schema on top of their tidy data. Fetched here
        # rather than inside _add_advanced_viz because it applies across kinds and
        # is independent of which of the three data shapes the kind uses.
        await _add_dc_schema(data, component, synthetic, current_user)
        # Record cards, parallel coordinates and the phylogenetic summary read
        # column types from the specs; the shim throws on a missing entry.
        if component.get("dc_id"):
            data["specs"][synthetic] = await _dc_specs(component.get("dc_id"), current_user)
    elif component_type == "text":
        # Prose renders from metadata; live values (`{{name}}`, `{{param:KEY}}`)
        # are computed with the cards, and the embed hands a text tile its entry
        # from the same bucket a card reads. Without this the placeholders render
        # empty.
        from depictio.api.v1.endpoints.dashboards_endpoints.routes import (
            _text_has_live_values,
        )

        if _text_has_live_values(component):
            _add_card(data, dashboard_id, component_id, filters, current_user, access_token)
        if "](tab:" in (component.get("body") or ""):
            tabs = _tab_family(dashboard_id, current_user)
    else:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "unsupported_export",
                "message": f"{component_type!r} cannot be embedded.",
                "component_type": component_type,
                "supported_formats": [],
            },
        )

    payload: dict[str, Any] = {
        "theme": "dark" if theme == "dark" else "light",
        "component": embedded,
        "title": component.get("title") or "",
        "data": data,
    }
    if tabs:
        payload["tabs"] = tabs
    return payload


async def render_component_embed(
    *,
    dashboard_doc: dict,
    component: dict,
    theme: str,
    filters: list[dict],
    access_token: str | None,
    current_user: Any,
) -> tuple[str, str]:
    """Render the offline HTML page and the CSP header that should accompany it.

    Returns:
        ``(html, content_security_policy)``

    Raises:
        HTTPException: 503 when the embed bundle has not been built.
    """
    payload = await build_component_embed_payload(
        dashboard_doc=dashboard_doc,
        component=component,
        theme=theme,
        filters=filters,
        access_token=access_token,
        current_user=current_user,
    )
    try:
        html = inject(
            EMBED_TEMPLATE_PATH,
            EMBED_SENTINEL,
            payload,
            asset_replacements=_logo_data_uris(),
            build_hint=_BUILD_HINT,
        )
    except OfflineBundleError as exc:
        logger.error("export: embed bundle unavailable: %s", exc)
        raise HTTPException(
            status_code=503,
            detail={"code": "bundle_unavailable", "message": str(exc)},
        ) from exc

    return html, _finalise_csp(html, basemaps=component.get("component_type") == "map")
