"""FastAPI-side Celery tasks.

Each task wraps the heavy body of a preview / render endpoint so it executes
on the Celery worker process instead of pinning a FastAPI worker.

Tasks intentionally take and return JSON-serializable dicts only — Celery is
configured for the JSON serializer by default. Endpoints stay thin: they
validate input cheaply, then `await offload_or_run(...)` to dispatch the task
and unwrap its result.

Tasks are auto-discovered when this module is imported by the Celery worker
(see `depictio.api.celery_worker`).
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter, OrderedDict
from typing import Any, Iterable, Sequence

from bson import ObjectId
from celery.exceptions import SoftTimeLimitExceeded

from depictio.api.celery_app import celery_app
from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.models import palettes
from depictio.models.palette_tracks import (
    pins_for_column,
    rank_by_frequency,
    track_palette,
    track_pins,
)

# For point plots we random-sample down to the plotted-point target, but we only
# need to *load* a modest multiple of it for that sample to be representative —
# scanning the whole table just to discard most rows is the dominant render cost.
_POINT_LOAD_OVERSAMPLE = 4


def _load_uniform_sample(
    wf_oid,
    dc_id: str,
    filter_metadata: list | None,
    init_data: dict,
    cap: int,
    render_stats: dict,
    delta_version: int | None = None,
):
    """Load at most ``cap`` rows drawn uniformly from the whole (filtered) table.

    Used for code-mode figures, where we can't know which columns the user's code
    reads (so no projection) or whether it aggregates (so no reduction) — but we
    still must bound how much lands in the worker. The one thing we *can* fix is
    which rows: a uniform sample instead of the leading N.

    ``delta_version`` pins the sample to a past commit, so a code-mode figure
    opened at a dashboard version samples the rows that version recorded rather
    than today's.

    Returns ``None`` if the scan can't be opened, so the caller falls back to the
    ordinary loader. Records the pre-sample total in ``render_stats`` so the
    viewer's badge can say "N of M" instead of silently showing a slice.
    """
    import polars as _pl

    from depictio.api.v1.deltatables_utils import open_deltatable_scan

    scan = open_deltatable_scan(
        workflow_id=wf_oid,
        data_collection_id=dc_id,
        metadata=filter_metadata or None,
        init_data=init_data,
        delta_version=delta_version,
    )
    if scan is None:
        return None
    try:
        total = int(scan.select(_pl.len()).collect().item())
        if total <= cap:
            return scan.collect()
        # Hash the whole row rather than one column: hashing a single column
        # would keep or drop every row sharing a value, which biases exactly the
        # grouped comparisons code-mode figures usually make.
        stride = -(-total // cap)  # ceil
        sampled = scan.filter(_pl.struct(_pl.all()).hash(seed=0) % stride == 0).collect()
        render_stats["sampled"] = True
        render_stats["total_rows"] = total
        logger.info(
            f"_load_uniform_sample: dc={dc_id} sampled {sampled.height} of {total} rows "
            f"(cap {cap}) — uniform, not a prefix"
        )
        return sampled
    except Exception as e:
        logger.warning(f"_load_uniform_sample: failed for dc={dc_id}: {e} — using the plain loader")
        return None


def _ensure_mantine_templates() -> None:
    """Worker-side Plotly template registration. Mirrors the helper in
    `figure_endpoints.routes`. Without this, plotly express raises
    ``KeyError: 'mantine_light'`` when Depictio's theme template lookup runs."""
    from depictio.api.v1.services.figure.mantine_templates import ensure_mantine_templates

    ensure_mantine_templates()


@celery_app.task(name="depictio.figure.build_preview", soft_time_limit=120, time_limit=180)
def build_figure_preview(payload: dict) -> dict:
    """Heavy body of figure preview AND figure render — same code path.

    Input shape (validated by caller):
        {
          "metadata": {                 # full figure stored_metadata or component dict
            "wf_id", "dc_id",
            "dc_config",                # optional, with delta_location fallback
            "visu_type", "dict_kwargs",
            "mode" ("ui" | "code"), "code_content",
            "selection_enabled" (optional, render only),
            "selection_column"  (optional, render only),
          },
          "filter_metadata": [...],     # cleaned filters list
          "theme": "light" | "dark",
          "style": {                    # optional, see `figure_style_payload`
            "figure_style": "default" | "minimal",
            "header_title": bool,       # the card header shows the title
            "hide_legend": bool,
          },
          "category_colors": {column: {value: colour}},  # optional
          "code_error_detail": bool,   # optional; editor may see the failure
                                        # detail, viewer gets the generic message
          "delta_version": <int|None>   # optional; pin the read to a past
                                        # Delta commit (data time travel)
        }

    Returns:
        {"figure": <plotly fig dict>, "metadata": {"visu_type": str, "filter_applied": bool}}
    """
    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import count_deltatable_lite, load_deltatable_lite

    metadata = payload.get("metadata") or {}
    filter_metadata = payload.get("filter_metadata") or []
    theme = payload.get("theme") or "light"
    full_load = bool(payload.get("full_load", False))

    wf_id = metadata.get("wf_id")
    dc_id = metadata.get("dc_id")
    wf_oid = ObjectId(str(wf_id)) if not isinstance(wf_id, ObjectId) else wf_id

    dc_config = metadata.get("dc_config") or {}
    init_data: dict[str, dict] = {}
    delta_loc = dc_config.get("delta_location")
    if not delta_loc:
        dt = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
        if dt:
            delta_loc = dt.get("delta_table_location")
    if delta_loc:
        init_data[str(dc_id)] = {
            "delta_location": delta_loc,
            "dc_type": dc_config.get("type") or "table",
            "size_bytes": dc_config.get("size_bytes", 0),
        }

    visu_type = metadata.get("visu_type", "scatter")
    dict_kwargs = metadata.get("dict_kwargs") or {}
    mode = metadata.get("mode", "ui")
    code_content = metadata.get("code_content", "")
    # Whether the caller may see a code failure's detail (executor message,
    # traceback tail). Set by the endpoints from the caller's project role;
    # defaults to True so legacy/internal payload builders keep their behaviour.
    code_error_detail = bool(payload.get("code_error_detail", True))
    selection_enabled = bool(metadata.get("selection_enabled", False))
    selection_column = metadata.get("selection_column")

    # Color-by-selection-groups (issue #89): the viewer may ask for the figure
    # to be colored by the user's saved selection groups. Sanitized at the
    # endpoint; re-checked here because preview callers build payloads too.
    # Code mode is excluded (arbitrary user code owns its own figure) and so
    # are whole-frame visus, whose column sets we can't reason about.
    import polars as pl

    from depictio.api.v1.services.figure.figure_builder import (
        _WHOLE_FRAME_VISU,
        draws_series_per_column,
    )
    from depictio.api.v1.services.figure.groups import (
        CODE_GROUP_BY,
        CODE_GROUP_KWARGS,
        GROUP_COLUMN,
        MAX_FACET_CATEGORIES,
        OTHER_LABEL,
        apply_column_coloring_kwargs,
        apply_facet_kwargs,
        apply_group_coloring_kwargs,
        apply_group_split_kwargs,
        code_group_globals,
        group_annotation_expr,
        group_source_columns,
        sanitize_color_by_column,
        sanitize_group_defs,
        sanitize_grouping_display,
        split_took,
        tidy_facet_layout,
        with_overall_rows,
    )

    # Several Y columns draw one series per column and drop any colour column
    # (#1522): a "Colour by" override would be silently ignored, and the
    # response would still say it was applied.
    coloring_allowed = (
        mode != "code"
        and (visu_type or "").lower() not in _WHOLE_FRAME_VISU
        and not draws_series_per_column(dict_kwargs)
    )
    # Code mode owns the figure it builds, so the server must never rewrite its
    # kwargs. What it can do is hand over the very kwargs UI mode gets and let
    # the author spread them: `**depictio_group_kwargs`. Those come out of
    # `_grouped_kwargs` below, the single place that turns the saved groups plus
    # the Colour/Split toggle into px arguments, so a code figure and a UI figure
    # cannot end up disagreeing about what "Split" means.
    #
    # Opt-in by naming it: a code figure that ignores groups pays no annotation
    # pass over its frame and keeps reporting no override, exactly as before.
    code_group_optin = mode == "code" and (
        CODE_GROUP_KWARGS in code_content
        or CODE_GROUP_BY in code_content
        or GROUP_COLUMN in code_content
    )
    group_defs = sanitize_group_defs(payload.get("groups"))
    color_by_group = (
        bool(payload.get("color_by_group"))
        and bool(group_defs)
        and (coloring_allowed or code_group_optin)
    )
    group_colored = False
    # What code mode is handed. Empty whenever grouping is off, or the frame
    # turned out not to carry any group's source column, so a figure that always
    # spreads it simply renders ungrouped instead of failing.
    code_group_kwargs: dict = {}
    # The grouping keys an aggregating code figure spreads into its `group_by`.
    # Empty for the same reasons `code_group_kwargs` is.
    code_group_by: list[str] = []
    # False drops rows outside every group instead of drawing them gray. Since
    # "Other" is its own category, dropping it never changes the group traces —
    # it only removes the gray context (and its facet panel in Split mode).
    include_other = payload.get("include_other") is not False

    # Global "color by <real column>" override (issue #89): same gates and the
    # same revert-if-absent contract as group coloring, but the column is real
    # so no synthetic annotation is needed. Groups win when both are requested
    # (the endpoint enforces the same precedence).
    color_by_column = None
    if (coloring_allowed or code_group_optin) and not color_by_group:
        # Code mode reaches this too, by the same handover as groups: "Colour by
        # Phylum, split" is the same request whether the figure was authored in
        # the UI or in Python, and answering it only on one path would make the
        # dashboard-wide control lie about half its tiles.
        color_by_column = sanitize_color_by_column(payload.get("color_by_column"))
    column_colored: str | None = None

    # Display mode for either override: "color" overlays series in one panel,
    # "facet" splits into small multiples (px facet_col on the same column the
    # coloring uses). Faceting stays color-aware — each panel keeps its
    # category color — and degrades to color-only when there would be too many
    # panels to read. Applied via ``_apply_display`` wherever the coloring
    # kwargs land so revert/re-apply paths can't disagree with it.
    grouping_display = sanitize_grouping_display(payload.get("grouping_display"))

    def _apply_display(kwargs: dict, facet_column: str, n_categories: int | None) -> dict:
        if grouping_display != "facet":
            return kwargs
        # Unknown cardinality (column mode before the client's palette
        # resolved, or a mapless request) degrades to overlay rather than
        # faceting an unbounded category set — refuse rather than guess.
        if n_categories is None or n_categories > MAX_FACET_CATEGORIES:
            return kwargs
        return apply_facet_kwargs(kwargs, facet_column)

    # "Split, colours kept" (#1397's what's new): one panel per group with the
    # figure's own colours, instead of recolouring by group.
    group_keep_color = bool(payload.get("group_keep_color")) and grouping_display == "facet"
    # With it, an "All" panel first: every row, the groups' together.
    group_overall = group_keep_color and bool(payload.get("group_overall"))

    def _grouped_kwargs(base: dict) -> dict:
        n_panels = len(group_defs) + (1 if include_other else 0) + (1 if group_overall else 0)
        if group_keep_color and n_panels <= MAX_FACET_CATEGORIES:
            return apply_group_split_kwargs(base, group_defs, include_other, group_overall)
        # +1 when "Other" is shown: the synthetic column then carries the
        # fallback label as its own category (and facet panel in Split mode).
        return _apply_display(
            apply_group_coloring_kwargs(base, group_defs, include_other=include_other),
            GROUP_COLUMN,
            len(group_defs) + (1 if include_other else 0),
        )

    def _column_kwargs(base: dict) -> dict:
        assert color_by_column is not None
        column = color_by_column["column_name"]
        color_map = color_by_column["color_map"]
        return _apply_display(
            apply_column_coloring_kwargs(base, column, color_map),
            column,
            len(color_map) if color_map else None,
        )

    # Column projection (#7): in UI mode the figure spec tells us exactly which
    # columns Plotly Express will read, so load only those — the loader folds in
    # filter columns and schema-guards the set. Code mode can reference any
    # column via arbitrary user code, so it always loads the full frame.
    select_columns: list[str] | None = None
    from depictio.api.v1.services.figure.figure_builder import (
        _SAMPLABLE_PLOT_TYPES,
        referenced_columns,
    )

    if mode != "code":
        cols = referenced_columns(visu_type, dict_kwargs)
        if cols is not None:
            if selection_enabled and selection_column:
                cols = cols | {selection_column}
            # The group annotation reads real source columns, so project them
            # in. The synthetic GROUP_COLUMN itself must never enter the
            # projection — `_project_scan` intersects with the Delta schema and
            # would silently drop it.
            if color_by_group:
                cols = cols | group_source_columns(group_defs)
            if color_by_column:
                cols = cols | {color_by_column["column_name"]}
            select_columns = sorted(cols)

    # Only after the projection is computed from the ORIGINAL kwargs may the
    # color override land: `referenced_columns` on the grouped kwargs would
    # collect the synthetic column (dropped by the schema guard) and miss the
    # real source column. Keep the originals so the paths below can revert if
    # the group column turns out not to exist in this frame.
    original_dict_kwargs = dict_kwargs
    if color_by_group:
        dict_kwargs = _grouped_kwargs(dict_kwargs)
    elif color_by_column:
        dict_kwargs = _column_kwargs(dict_kwargs)

    # Plot-level point cap: component override or global default, unless the
    # client explicitly asked for a full load (-1 disables sampling entirely).
    if full_load:
        effective_max_points = -1
    else:
        effective_max_points = metadata.get("max_points") or settings.performance.figure_max_points

    # Row ceiling: for mark-per-row plots (scatter family, line/area/ecdf) and
    # code-mode figures, bound how many rows we pull from Delta so a 10 GB table
    # doesn't fully materialise just to be downsampled/plotted. We only need a
    # modest multiple of the plotted-point target for the sample to stay
    # representative — loading the whole table just to throw ~95% away is the
    # main render-latency cost, so cap the scan near the sample size.
    # Reducing plots (box/histogram/density/bar) don't reach here at all: they're
    # served by the scan-level aggregation below, which reads every row without
    # materialising any. ``full_load`` bypasses the cap entirely.
    limit_rows: int | None = None
    is_samplable = visu_type in _SAMPLABLE_PLOT_TYPES
    if not full_load:
        if is_samplable and effective_max_points > 0:
            limit_rows = min(
                effective_max_points * _POINT_LOAD_OVERSAMPLE,
                settings.performance.figure_max_load_rows,
            )
        elif is_samplable:
            limit_rows = settings.performance.figure_max_load_rows

    # Code mode: cap the rows the user's code receives, but draw them uniformly.
    # This used to ride on ``limit_rows``, i.e. a prefix — and since parquet row
    # order follows ingest order, "the first 500k rows" is typically just the
    # first few files/samples. That is a biased view presented as if it were the
    # data. A uniform sample of the same size is strictly better at the same
    # cost; it is still approximate, which is why it's surfaced as sampled below.
    # The cap is per-component (``max_points``) so a user whose code aggregates
    # can raise it, or take Load-All for the exact frame.
    code_sample_cap: int | None = None
    if mode == "code" and not full_load:
        code_sample_cap = int(
            metadata.get("max_points") or settings.performance.figure_max_load_rows
        )

    render_stats: dict[str, Any] = {}

    # Scan-level aggregation fast path. Reducing visualisations (box, histogram,
    # density_*, bar) are a handful of numbers per group, which Polars computes
    # as a pushdown over parquet — no frame is ever materialised. Without this a
    # 1 GB box plot collects ~28 M rows and then ships every raw value inside the
    # trace. `plan_aggregation` returns None for anything it can't reproduce
    # exactly, and `build_aggregated_figure` returns None if the reduction turns
    # out not to be viable, so both fall through to the load below.
    #
    # Code mode is excluded (arbitrary user code can reference any column) and so
    # is `full_load`, which is the user explicitly asking for the exact px render.
    agg_fig = None
    started = time.monotonic()
    # A pinned read (dashboard version time travel) has to reach every one of the
    # three load paths below, not just the row loader: the aggregation fast path
    # and the code-mode sample would otherwise answer a historical request with
    # today's rows, and both return 200 with a plausible-looking chart.
    delta_version = payload.get("delta_version")

    if mode != "code" and not full_load:
        from depictio.api.v1.deltatables_utils import open_deltatable_scan
        from depictio.api.v1.services.figure.aggregate import (
            build_aggregated_figure,
            plan_aggregation,
        )

        agg_plan = plan_aggregation(visu_type, dict_kwargs)
        if agg_plan is not None:
            scan = open_deltatable_scan(
                workflow_id=wf_oid,
                data_collection_id=str(dc_id),
                metadata=filter_metadata or None,
                init_data=init_data,
                select_columns=select_columns,
                delta_version=delta_version,
            )
            if scan is not None:
                from depictio.api.v1.services.figure.figure_builder import (
                    resolve_template_override,
                )

                if color_by_group:
                    # Annotate on the LazyFrame so "split box/histogram by
                    # group" stays a scan-level pushdown — no rows materialise.
                    scan_schema = scan.collect_schema()
                    group_expr = group_annotation_expr(
                        group_defs, scan_schema.names(), dict(scan_schema)
                    )
                    if group_expr is not None:
                        annotated_scan = scan.with_columns(group_expr)
                        scan = annotated_scan
                        if not include_other:
                            scan = scan.filter(pl.col(GROUP_COLUMN) != OTHER_LABEL)
                        if group_overall:
                            scan = with_overall_rows(scan, annotated_scan)
                        group_colored = True
                    else:
                        # No group column in this frame: render ungrouped, and
                        # replan without the color override (the grouped plan
                        # groups by a column the scan doesn't have).
                        dict_kwargs = original_dict_kwargs
                        agg_plan = plan_aggregation(visu_type, dict_kwargs)
                elif color_by_column:
                    # The color-by column is a real column, so the scan needs no
                    # annotation — just a schema check with the same
                    # revert-and-replan contract as groups.
                    if color_by_column["column_name"] in scan.collect_schema().names():
                        column_colored = color_by_column["column_name"]
                    else:
                        dict_kwargs = original_dict_kwargs
                        agg_plan = plan_aggregation(visu_type, dict_kwargs)
                if agg_plan is not None:
                    agg_fig = build_aggregated_figure(
                        scan,
                        agg_plan,
                        theme,
                        render_stats,
                        template_override=resolve_template_override(dict_kwargs.get("template")),
                    )
                if agg_fig is None:
                    # The reduction fell through to the row loader below, which
                    # re-checks/re-applies the override itself — reset so it does.
                    group_colored = False
                    column_colored = None

    df = None
    if agg_fig is None and code_sample_cap:
        df = _load_uniform_sample(
            wf_oid,
            str(dc_id),
            filter_metadata,
            init_data,
            code_sample_cap,
            render_stats,
            delta_version=delta_version,
        )
    if agg_fig is None and df is None:
        df = load_deltatable_lite(
            workflow_id=wf_oid,
            data_collection_id=str(dc_id),
            metadata=filter_metadata or None,
            select_columns=select_columns,
            limit_rows=limit_rows,
            init_data=init_data,
            delta_version=delta_version,
        )
    # Row-loader path: the overrides are (re-)applied here when the scan-level
    # aggregation didn't run or didn't take them. The two modes are mutually
    # exclusive by construction (``color_by_column`` is only sanitized when
    # ``color_by_group`` is off), so one elif covers both.
    if agg_fig is None and df is not None:
        if color_by_group and not group_colored:
            # Annotate AFTER the load, never inside it — the frame caches key on
            # filter metadata only, and this keeps grouped/ungrouped requests
            # sharing one cached frame (see services/figure/groups.py). Sampling
            # happens later inside `create_figure_from_data`, so the sampled
            # subset keeps its labels.
            group_expr = group_annotation_expr(group_defs, df.columns, dict(df.schema))
            if group_expr is not None:
                annotated_df = df.with_columns(group_expr)
                df = annotated_df
                if not include_other:
                    df = df.filter(pl.col(GROUP_COLUMN) != OTHER_LABEL)
                if group_overall:
                    df = with_overall_rows(df, annotated_df)
                if code_group_optin:
                    # Same kwargs, handed over rather than applied: the author's
                    # code decides which px call they land in.
                    code_group_kwargs = _grouped_kwargs({})
                    code_group_by = [GROUP_COLUMN]
                else:
                    # The agg path may have reverted dict_kwargs (scan lacked the
                    # group column) before falling through to this loader; re-apply
                    # so the kwargs and the flag can't disagree.
                    dict_kwargs = _grouped_kwargs(original_dict_kwargs)
                group_colored = True
            else:
                dict_kwargs = original_dict_kwargs
        elif color_by_column and column_colored is None:
            # Same contract as groups on the row path: apply only when the
            # loaded frame really carries the column, re-applying from the
            # originals in case the agg path reverted (kwargs and flag must
            # agree).
            if color_by_column["column_name"] in df.columns:
                if code_group_optin:
                    # Handed over, not applied. Same two names the group path
                    # uses, so an author writes one idiom and it answers both
                    # halves of the "Colour by" control.
                    code_group_kwargs = _column_kwargs({})
                    code_group_by = [color_by_column["column_name"]]
                else:
                    dict_kwargs = _column_kwargs(original_dict_kwargs)
                column_colored = color_by_column["column_name"]
            else:
                dict_kwargs = original_dict_kwargs
    load_ms = int((time.monotonic() - started) * 1000)

    _ensure_mantine_templates()

    from depictio.api.v1.services.figure.figure_builder import (
        create_figure_from_data,
        process_code_mode_figure,
    )

    build_started = time.monotonic()
    code_error: str | None = None
    if agg_fig is not None:
        # Already built by the aggregation path above; nothing left to do.
        fig = agg_fig
    elif mode == "code":
        ok, fig, detected = process_code_mode_figure(
            code_content,
            df,
            theme,
            "viewer",
            # The dashboard's colour per category rides along, for code that
            # wants the colours every other tile uses: `color_discrete_map=
            # depictio_category_colors.get("locality")`.
            extra_globals=code_group_globals(
                code_group_kwargs, code_group_by, payload.get("category_colors")
            ),
            # Editors keep the executor message; viewers/anonymous get the
            # generic figure, with no traceback lines or paths.
            error_detail=code_error_detail,
        )
        if not ok:
            # `process_code_mode_figure` returns `(False, error_fig, None)` when
            # the user code raises (e.g. unknown column name). The error_fig
            # carries a user-facing annotation with the actual Plotly error.
            # Surface that to the preview rather than masking it as a generic
            # 500 — the React side will render the annotation just like a
            # normal figure, so the user sees what went wrong.
            if fig is None:
                raise RuntimeError("Code-mode figure failed: no code provided.")
            if not code_error_detail:
                # No detail for this caller: the figure annotation already
                # carries the generic message; the alert must not differ.
                from depictio.api.v1.services.figure.figure_builder import (
                    CODE_ERROR_GENERIC_MESSAGE,
                )

                code_error = CODE_ERROR_GENERIC_MESSAGE
            else:
                # Pull the human-readable error out of the annotation the helper
                # embedded so the React Code-mode Status alert can flip to red
                # with the actual message instead of falsely claiming success.
                try:
                    annotations = fig.layout.annotations or ()
                    for ann in annotations:
                        text = getattr(ann, "text", "") or ""
                        if "Code execution error" in text:
                            code_error = text.split("Code execution error:", 1)[-1].strip()
                            break
                    if not code_error and annotations:
                        code_error = str(annotations[0].text)
                except Exception:
                    code_error = "Code execution failed."
            logger.info(
                f"celery_tasks.build_figure_preview: code-mode execution failed: {code_error}"
            )
        if detected:
            visu_type = detected
        if ok:
            from depictio.api.v1.services.figure.figure_builder import recolor_code_figure

            # Code that names no colours still draws each category the way
            # every other tile does.
            recolor_code_figure(
                fig,
                payload.get("category_colors"),
                code_content,
                grouped=bool(code_group_kwargs.get("color_discrete_map")),
            )
    else:
        # Render path uses `selection_*`; preview path doesn't pass them. The
        # underlying helper takes both as kwargs with safe defaults, so always
        # forwarding is fine and keeps the call site type-checkable.
        fig = create_figure_from_data(
            df=df,
            visu_type=visu_type,
            dict_kwargs=dict_kwargs,
            theme=theme,
            selection_enabled=selection_enabled,
            selection_column=selection_column,
            max_points=effective_max_points,
            render_stats=render_stats,
        )
    build_ms = int((time.monotonic() - build_started) * 1000)

    # Both build paths converge here, which is where a faceted figure is made
    # readable at tile size — see `tidy_facet_layout`. Unconditional: whether a
    # figure has facets is a property of the figure, not of the request, and a
    # code figure may lay its own out with grouping switched off entirely. The
    # helper reads the axes and returns untouched when there is one panel.
    # Whether a Split asked of this figure really cut it (#1476). None when no
    # split was asked or nothing was grouped; False tells the viewer to draw the
    # figure once per group instead (a chart type Plotly cannot facet).
    group_split: bool | None = None
    if grouping_display == "facet" and (group_colored or column_colored):
        try:
            group_split = split_took(fig, GROUP_COLUMN if group_colored else str(column_colored))
        except Exception as exc:
            logger.warning(f"celery_tasks.build_figure_preview: split check skipped: {exc}")
    try:
        tidy_facet_layout(fig)
    except Exception as exc:  # never lose a figure to its own tidying
        logger.warning(f"celery_tasks.build_figure_preview: facet tidy skipped: {exc}")

    # Guide lines (``reference_lines``): fixed, or at a statistic of a column
    # over the filtered rows. The statistic is read off its own scan, never off
    # ``df``, which is capped or sampled for point plots and absent when the
    # aggregation path drew the figure.
    if mode != "code" and metadata.get("reference_lines"):
        from depictio.api.v1.services.figure.reference_lines import (
            apply_reference_lines,
            normalise_reference_lines,
            resolve_reference_lines,
            stat_requests,
        )

        try:
            lines = normalise_reference_lines(metadata.get("reference_lines"))
            stats_frame = None
            requests = stat_requests(lines)
            if requests:
                from depictio.api.v1.deltatables_utils import open_deltatable_scan

                stats_frame = open_deltatable_scan(
                    workflow_id=wf_oid,
                    data_collection_id=str(dc_id),
                    metadata=filter_metadata or None,
                    init_data=init_data,
                    select_columns=sorted({column for column, _ in requests.values()}),
                    delta_version=payload.get("delta_version"),
                )
                if stats_frame is None and df is not None and not render_stats.get("sampled"):
                    stats_frame = df
            fig = apply_reference_lines(fig, resolve_reference_lines(lines, stats_frame), theme)
        except Exception as exc:  # a guide line never costs the figure
            logger.warning(f"celery_tasks.build_figure_preview: reference lines skipped: {exc}")

    if hasattr(fig, "to_json"):
        fig_dict = json.loads(fig.to_json())
    else:
        fig_dict = fig

    # The figure's style preset, last: it restyles whatever the build produced
    # (UI, code or aggregation path) on top of the theme and brand templates.
    style = payload.get("style") or {}
    if isinstance(style, dict) and isinstance(fig_dict, dict) and not code_error:
        from depictio.api.v1.services.figure.style_presets import apply_figure_style

        try:
            fig_dict = apply_figure_style(
                fig_dict,
                style.get("figure_style"),
                theme=theme,
                header_title=bool(style.get("header_title")),
                hide_legend=bool(style.get("hide_legend")),
                category_colors=payload.get("category_colors") or None,
            )
        except Exception as exc:  # a style never costs the figure
            logger.warning(f"celery_tasks.build_figure_preview: figure style skipped: {exc}")

        # The automatic marks (``annotations``), declared or by figure type, on
        # the styled figure: the hidden note reads what the style folded. Code
        # figures carry no annotations (validated away) and get none.
        if mode != "code":
            from depictio.api.v1.services.figure.annotations import apply_annotations

            try:
                fig_dict = apply_annotations(
                    fig_dict,
                    metadata.get("annotations"),
                    figure_style=style.get("figure_style"),
                    theme=theme,
                )
            except Exception as exc:  # a mark never costs the figure
                logger.warning(f"celery_tasks.build_figure_preview: annotations skipped: {exc}")

    if isinstance(fig_dict, dict) and "layout" in fig_dict:
        fig_dict["layout"].setdefault("uirevision", "persistent")

    logger.info(
        f"celery_tasks.build_figure_preview wf={wf_id} dc={dc_id} mode={mode} "
        f"visu={visu_type} load_ms={load_ms} build_ms={build_ms} "
        f"aggregated={bool(render_stats.get('aggregated'))}"
    )

    # Sampling accounting for the "showing N of M points" indicator. A figure is
    # "sampled" when either the UI-mode point-plot downsample fired, or the
    # scan-level load cap truncated the source (code mode / very large point
    # plot). Only run the extra count query when something was actually capped —
    # a full load or an uncapped small frame needs no total lookup.
    loaded_height = df.height if df is not None and hasattr(df, "height") else 0
    displayed_count = int(
        render_stats.get("displayed", render_stats.get("rows_displayed", loaded_height))
    )
    # An aggregation never truncates: it reads every row, it just doesn't keep
    # them. Only the row-returning loader can hit its cap.
    load_truncated = df is not None and bool(limit_rows) and loaded_height >= limit_rows
    was_sampled = bool(render_stats.get("sampled", False)) or load_truncated
    if render_stats.get("total_rows") is not None:
        # The aggregation path already knows the pre-sample total (it needed the
        # row count to size the subsample), so skip the extra count query.
        total_data_count = max(int(render_stats["total_rows"]), displayed_count)
    elif was_sampled and not full_load:
        total_data_count = max(
            count_deltatable_lite(
                workflow_id=wf_oid,
                data_collection_id=str(dc_id),
                metadata=filter_metadata or None,
                init_data=init_data,
                # Same commit as the rows, or "N of M" pairs a past sample
                # with today's total.
                delta_version=delta_version,
            ),
            displayed_count,
        )
    else:
        total_data_count = displayed_count

    response_metadata: dict[str, Any] = {
        "visu_type": visu_type,
        "filter_applied": bool(filter_metadata),
        # Sampling indicator fields consumed by the React viewer badge.
        "was_sampled": was_sampled,
        "displayed_data_count": displayed_count,
        "total_data_count": total_data_count,
        "full_data_loaded": full_load or not was_sampled,
        # True when the figure was colored by the caller's selection groups —
        # the client surfaces it because group coloring overrides `color`.
        "group_colored": group_colored,
        # Column the global "Color by" override actually applied to this frame
        # (None when the frame doesn't carry the column or the mode is off).
        "column_colored": column_colored,
        # Whether the asked Split cut the figure (see above).
        "group_split": group_split,
        # Per-stage timings ride back through both the inline and the Celery
        # result-backend paths; the render endpoint lifts them into X-* headers
        # for the benchmark harness. Unknown key — the React client ignores it.
        "timings": {
            "load_ms": load_ms,
            "build_ms": build_ms,
            # Benchmark attribution: how many rows the render actually had to
            # read, and whether a scan-level aggregate served it. ``rows_loaded``
            # is 0 on the aggregate path precisely because that's the win.
            "rows_loaded": loaded_height,
            "rows_displayed": displayed_count,
            "aggregated": bool(render_stats.get("aggregated")),
            "frame_bytes": df.estimated_size() if df is not None else 0,
        },
    }
    # Grid rows this figure's content needs, for a tile whose `fit` is `auto`.
    # Counted here because a Plotly figure fills whatever box it is given: the
    # client can measure the box, never the two bars inside it. Absent for the
    # visu types where the count says nothing about the height a reader wants.
    try:
        from depictio.api.v1.services.figure.aggregate import figure_content_demand

        demand = figure_content_demand(visu_type, fig_dict)
    except Exception as exc:  # a sizing hint is never worth losing a figure over
        logger.warning(f"celery_tasks.build_figure_preview: content demand skipped: {exc}")
        demand = None
    if demand:
        response_metadata["content_demand"] = demand

    if code_error:
        # Surface the underlying Plotly error to the React Code-mode Status
        # alert so it flips to red. The error figure is still in `figure` so
        # the preview pane shows the in-figure annotation as well.
        response_metadata["error"] = code_error
    return {"figure": fig_dict, "metadata": response_metadata}


@celery_app.task(name="depictio.figure.analyze_code", soft_time_limit=10, time_limit=20)
def analyze_figure_code(code: str) -> dict:
    """Heavy body of `POST /figure/analyze_code` — wraps `analyze_constrained_code`."""
    from depictio.api.v1.services.figure.code_mode import analyze_constrained_code

    code = (code or "").strip()
    if not code:
        return {"is_valid": False, "error": "Empty code."}

    try:
        result = analyze_constrained_code(code)
    except Exception as e:
        return {"is_valid": False, "error": f"Analysis failed: {e}"}

    if isinstance(result, dict):
        return {
            "is_valid": bool(result.get("is_valid", True)),
            "error": result.get("error"),
            "visu_type": result.get("visu_type"),
            "dict_kwargs": result.get("dict_kwargs") or {},
            "warnings": result.get("warnings") or [],
        }
    if isinstance(result, tuple):
        is_valid = bool(result[0])
        return {
            "is_valid": is_valid,
            "error": None if is_valid else "Code structure failed validation.",
            "visu_type": result[1] if len(result) > 1 else None,
            "dict_kwargs": (result[2] if len(result) > 2 else {}) or {},
            "warnings": result[3] if len(result) > 3 else [],
        }
    return {"is_valid": True, "dict_kwargs": {}, "visu_type": None, "warnings": []}


@celery_app.task(name="depictio.multiqc.build_preview", soft_time_limit=120, time_limit=180)
def build_multiqc_preview(payload: dict) -> dict:
    """Heavy body of `POST /multiqc/preview`.

    Input shape:
        {
          "s3_locations": [...],
          "module": str, "plot": str,
          "dataset": str | None,
          "theme": "light" | "dark",
          "dc_id": str | None
        }
    """
    from depictio.api.cache import get_cache
    from depictio.api.v1.services import multiqc_prerender_store
    from depictio.api.v1.services.multiqc.figures import (
        MULTIQC_CACHE_TTL_SECONDS,
        _generate_figure_cache_key,
        create_multiqc_plot,
    )

    s3_locations = payload.get("s3_locations") or []
    module = str(payload.get("module"))
    plot = str(payload.get("plot"))
    dataset = payload.get("dataset")
    theme = payload.get("theme") or "light"
    dc_id = payload.get("dc_id")

    started = time.monotonic()

    # Compute the bare cache key once for non-general_stats DC requests — used
    # by the Redis/disk read paths AND the cold-build writeback below so the
    # next click on the same plot hits the warm cache instead of rebuilding.
    cache = get_cache()
    bare_key: str | None = None
    if dc_id and module != "general_stats" and plot != "general_stats":
        bare_key = _generate_figure_cache_key(
            s3_locations,
            module,
            plot,
            str(dataset) if dataset else None,
            theme,
            dc_id=str(dc_id),
        )

        # Short-circuit if the prerender pipeline has already produced this
        # exact (dc, module, plot, dataset, theme) figure. The dashboard render
        # endpoint does the same Redis-then-disk lookup.
        cached_fig = cache.get(bare_key)
        if cached_fig is not None:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            logger.info(
                f"celery_tasks.build_multiqc_preview cache_hit=redis dc={dc_id} "
                f"module={module} plot={plot} elapsed_ms={elapsed_ms}"
            )
            if isinstance(cached_fig, dict) and "layout" in cached_fig:
                cached_fig["layout"].setdefault("uirevision", "persistent")
            return {
                "figure": cached_fig,
                "metadata": {"module": module, "plot": plot, "dataset_id": dataset},
            }
        disk_fig = multiqc_prerender_store.read_figure(str(dc_id), bare_key)
        if disk_fig is not None:
            try:
                cache.set(bare_key, disk_fig, ttl=MULTIQC_CACHE_TTL_SECONDS)
            except Exception:
                pass
            elapsed_ms = int((time.monotonic() - started) * 1000)
            logger.info(
                f"celery_tasks.build_multiqc_preview cache_hit=disk dc={dc_id} "
                f"module={module} plot={plot} elapsed_ms={elapsed_ms}"
            )
            if isinstance(disk_fig, dict) and "layout" in disk_fig:
                disk_fig["layout"].setdefault("uirevision", "persistent")
            return {
                "figure": disk_fig,
                "metadata": {"module": module, "plot": plot, "dataset_id": dataset},
            }

    # General Stats Table preview branch — ``general_stats`` is not a real
    # MultiQC module so ``create_multiqc_plot`` would raise. Mirror the Dash
    # design callback (multiqc_component/callbacks/design.py:299): build the
    # JSON payload and return its violin figure so the React preview renders
    # the same Plotly trace the runtime ``MultiQCGeneralStats`` shows.
    if module == "general_stats" or plot == "general_stats":
        from depictio.api.v1.services.multiqc.figures import _get_local_path_for_s3
        from depictio.api.v1.services.multiqc.general_stats_payload import (
            build_general_stats_payload,
        )

        if not s3_locations:
            raise ValueError("No s3_locations resolved for general_stats preview.")
        # The violin figure is built with `template="mantine_light"`
        # (services/multiqc/general_stats_payload.py). Those templates are
        # registered per-process, so without this the worker raises "Invalid
        # value of type 'builtins.str' ... for the 'template' property".
        _ensure_mantine_templates()
        parquet_path = _get_local_path_for_s3(s3_locations[0])
        gs_payload = build_general_stats_payload(parquet_path=parquet_path, show_hidden=True)
        violin = gs_payload.get("modes", {}).get("mean", {}).get("violin_figure") or {
            "data": [],
            "layout": {},
        }
        if isinstance(violin, dict) and "layout" in violin:
            violin["layout"].setdefault("uirevision", "persistent")
        build_ms = int((time.monotonic() - started) * 1000)
        logger.info(
            f"celery_tasks.build_multiqc_preview general_stats "
            f"samples={len(gs_payload.get('all_samples', []))} build_ms={build_ms}"
        )
        return {
            "figure": violin,
            "metadata": {
                "module": module,
                "plot": plot,
                "dataset_id": dataset,
                "is_general_stats": True,
                "sample_count": len(gs_payload.get("all_samples", [])),
            },
        }

    fig = create_multiqc_plot(
        s3_locations=s3_locations,
        module=module,
        plot=plot,
        dataset_id=str(dataset) if dataset else None,
        theme=theme,
        dc_id=str(dc_id) if dc_id else None,
    )
    build_ms = int((time.monotonic() - started) * 1000)

    fig_dict = json.loads(fig.to_json()) if hasattr(fig, "to_json") else fig
    if isinstance(fig_dict, dict) and "layout" in fig_dict:
        fig_dict["layout"].setdefault("uirevision", "persistent")

    # Writeback after a cold build so the next click for the same plot hits
    # disk/Redis instead of paying 60s again. Same bare_key used by the read
    # paths above, so the next call's cache_hit=disk lookup finds it.
    if bare_key is not None:
        try:
            multiqc_prerender_store.write_figure(str(dc_id), bare_key, fig_dict)
        except Exception as exc:
            logger.warning(
                f"build_multiqc_preview: disk writeback failed dc={dc_id} key={bare_key}: {exc}"
            )
        try:
            cache.set(bare_key, fig_dict, ttl=MULTIQC_CACHE_TTL_SECONDS)
        except Exception as exc:
            logger.warning(
                f"build_multiqc_preview: redis writeback failed dc={dc_id} key={bare_key}: {exc}"
            )

    logger.info(
        f"celery_tasks.build_multiqc_preview module={module} plot={plot} "
        f"dataset={dataset} build_ms={build_ms}"
    )

    return {
        "figure": fig_dict,
        "metadata": {"module": module, "plot": plot, "dataset_id": dataset},
    }


# The most rows one preview returns. The annotation panel reads a whole sample
# table (up to this many keys) in one call; every other caller asks for 500 or fewer.
MAX_PREVIEW_ROWS = 10_000


@celery_app.task(name="depictio.deltatables.preview", soft_time_limit=60, time_limit=120)
def preview_deltatable(payload: dict) -> dict:
    """Heavy body of `GET`/`POST /deltatables/preview/{id}`.

    Input shape:
        {"delta_table_location": str, "limit": int,
         "filter_metadata": [...],    # optional, cleaned InteractiveFilter list
         "version": int | None}       # optional, a historical Delta commit

    With ``filter_metadata``, both the returned rows and ``total_rows`` are
    computed on the filtered frame, so the builder's "Showing X of N rows"
    reflects the dashboard's active filters.

    ``version`` reads a historical Delta commit. The result is returned straight
    to the caller and never cached, so a historical read cannot later be served
    as if it were current data.
    """
    import polars as pl

    from depictio.api.v1.deltatables_utils import apply_filters_to_scan
    from depictio.api.v1.endpoints.deltatables_endpoints.routes import sanitize_for_json
    from depictio.api.v1.s3 import polars_s3_config

    delta_loc = payload["delta_table_location"]
    limit = max(1, min(int(payload.get("limit", 100)), MAX_PREVIEW_ROWS))
    filter_metadata = payload.get("filter_metadata") or []
    raw_version = payload.get("version")
    version = int(raw_version) if raw_version is not None else None

    started = time.monotonic()
    # `version=None` is polars' own default: the latest commit.
    scan = apply_filters_to_scan(
        pl.scan_delta(delta_loc, storage_options=polars_s3_config, version=version),
        filter_metadata,
    )
    df = scan.head(limit).collect()
    # Count on the same filtered scan, at the same version as the rows: reading
    # the current table here would report a total that disagrees with what is
    # being displayed. select(pl.len()) never materialises the frame.
    total_rows = int(scan.select(pl.len()).collect().item())
    total_cols = len(df.columns)
    rows = sanitize_for_json(df.to_dicts())
    elapsed_ms = int((time.monotonic() - started) * 1000)
    logger.info(
        f"celery_tasks.preview_deltatable rows={limit}/{total_rows} cols={total_cols} "
        f"filters={len(filter_metadata)} "
        f"version={'current' if version is None else version} elapsed_ms={elapsed_ms}"
    )

    return {
        "columns": df.columns,
        "rows": rows,
        "total_rows": total_rows,
        "total_columns": total_cols,
        "filter_applied": bool(filter_metadata),
        "version": version,
    }


def _embedding_result_from_frame(
    df,
    *,
    feature_id_col: str,
    method: str,
    params: dict,
    extra_cols: list[str],
) -> dict:
    """Project an already-loaded sample x feature matrix, and shape the result.

    Split out of :func:`compute_embedding` so the same projection runs off a
    Delta table in the worker and off a catalog fixture in
    ``depictio.catalog.payload`` — the catalog gallery has no workflow to load
    from, and a second implementation there would be a second thing to keep
    correct. The caller owns loading and adds its own ``load_ms``.
    """
    # Stash any pass-through columns the renderer asked for (e.g. cluster /
    # group labels for colour-coding the embedding) before reducing to the
    # numeric feature matrix.
    import polars as pl

    from depictio.recipes.lib.dimreduction import run_pca, run_pcoa, run_tsne, run_umap

    passthrough: dict[str, list] = {}
    if extra_cols:
        present_extras = [c for c in extra_cols if c in df.columns]
        for col in present_extras:
            passthrough[col] = df.get_column(col).to_list()

    # Reduce to sample_id + numeric features. Polars dtype check filters
    # out string/bool columns so the dim-reduction helpers don't crash on
    # non-numeric input.
    numeric_dtypes = {
        pl.Float32,
        pl.Float64,
        pl.Int8,
        pl.Int16,
        pl.Int32,
        pl.Int64,
        pl.UInt8,
        pl.UInt16,
        pl.UInt32,
        pl.UInt64,
    }
    # Annotation columns are overlays, never features. `extra_cols` is exactly
    # the renderer's colour-by / cluster / hover picks, and a numeric one lands
    # in the feature matrix unless excluded here — on the clustering showcase
    # the annotation column `color` is a Float64 derived from feat_0, so PCA /
    # UMAP were being fed the very annotation the plot exists to illustrate and
    # the projection ended up "explaining" its own colouring. They still reach
    # the renderer through `passthrough` above; they are just not projected on.
    annotation_cols = set(extra_cols)
    feature_cols = [
        c
        for c in df.columns
        if c != feature_id_col and c not in annotation_cols and df[c].dtype in numeric_dtypes
    ]
    if not feature_cols:
        raise ValueError("compute_embedding: no numeric feature columns found in the matrix")
    excluded = [c for c in extra_cols if c in df.columns and df[c].dtype in numeric_dtypes]
    if excluded:
        logger.info(
            "compute_embedding[%s]: excluded annotation column(s) %s from the feature matrix",
            method,
            excluded,
        )
    df = df.select([feature_id_col] + feature_cols)

    # Renderer requests `n_components` (2 or 3) via the params dict; clamped
    # to [2, 3] because that's what the renderer can plot.
    n_components = int(params.get("n_components", 2))
    if n_components not in (2, 3):
        n_components = 2

    runners = {
        "pca": (run_pca, {"n_components": n_components, "scale": True}),
        "umap": (
            run_umap,
            {
                "n_components": n_components,
                "n_neighbors": int(params.get("n_neighbors", 15)),
                "min_dist": float(params.get("min_dist", 0.1)),
                "metric": str(params.get("metric", "euclidean")),
            },
        ),
        "tsne": (
            run_tsne,
            {
                "n_components": n_components,
                "perplexity": float(params.get("perplexity", 30.0)),
                "n_iter": int(params.get("n_iter", 1000)),
                "metric": str(params.get("metric", "euclidean")),
            },
        ),
        "pcoa": (
            run_pcoa,
            {"n_components": n_components, "distance": str(params.get("distance", "bray_curtis"))},
        ),
    }
    runner, kwargs = runners[method]

    compute_started = time.monotonic()
    if method == "pcoa":
        # PCoA's Bray-Curtis distance requires non-negative values; shift
        # the matrix into the positive orthant if any negatives are present.
        import polars as pl

        mins = [df.get_column(c).min() for c in feature_cols]
        global_min = min(float(m if m is not None else 0.0) for m in mins)
        if global_min < 0:
            df = df.with_columns([(pl.col(c) - global_min).alias(c) for c in feature_cols])
    coords = runner(df, **kwargs)
    compute_ms = int((time.monotonic() - compute_started) * 1000)
    logger.info(
        "compute_embedding[%s]: produced %d coords in %dms (params=%s)",
        method,
        coords.height,
        compute_ms,
        params,
    )

    result = {
        "sample_ids": coords["sample_id"].to_list(),
        "dim_1": coords["dim_1"].to_list(),
        "dim_2": coords["dim_2"].to_list(),
        "extras": passthrough,  # {col: [values]} aligned with sample_ids
        "method": method,
        "params": params,
        "row_count": int(coords.height),
        "compute_ms": compute_ms,
    }
    if n_components == 3 and "dim_3" in coords.columns:
        result["dim_3"] = coords["dim_3"].to_list()
    return result


@celery_app.task(
    name="depictio.advanced_viz.compute_embedding",
    soft_time_limit=600,
    time_limit=900,
)
def compute_embedding(payload: dict) -> dict:
    """Live dim-reduction for the Embedding advanced viz.

    Loads a wide sample×feature matrix DC, projects it via run_pca /
    run_umap / run_tsne / run_pcoa from depictio.recipes.lib.dimreduction,
    and returns the 2D coords in the canonical embedding shape (column-
    oriented dict).

    Input payload (JSON-serialisable):
        {
          "wf_id": str,
          "dc_id": str,                # the feature-matrix DC
          "feature_id_col": str,       # sample-id column in the matrix
          "method": "pca" | "umap" | "tsne" | "pcoa",
          "params": dict,              # per-method tunables
          "filter_metadata": [...],    # sidebar filters (optional)
        }

    Output:
        {
          "sample_ids": [str],
          "dim_1": [float],
          "dim_2": [float],
          "dim_3": [float],  # only when params.n_components == 3
        }
    """
    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    wf_id = payload.get("wf_id")
    dc_id = payload.get("dc_id")
    feature_id_col = payload.get("feature_id_col") or "sample_id"
    method = (payload.get("method") or "pca").lower()
    params = payload.get("params") or {}
    filter_metadata = payload.get("filter_metadata") or []
    # Columns to pass through unchanged from the feature DC alongside the
    # computed (dim_1, dim_2). Used by the renderer to overlay cluster /
    # colour annotations on the live embedding without an extra round-trip.
    extra_cols: list[str] = list(payload.get("extra_cols") or [])

    if not wf_id or not dc_id:
        raise ValueError("compute_embedding: wf_id and dc_id are required")
    if method not in {"pca", "umap", "tsne", "pcoa"}:
        raise ValueError(f"compute_embedding: unsupported method {method!r}")

    # Resolve delta location via Mongo (same pattern as build_figure_preview
    # — keeps the Celery worker self-contained, no HTTP fallbacks).
    dt_doc = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
    if not dt_doc or not dt_doc.get("delta_table_location"):
        raise ValueError("compute_embedding: feature DC has no materialised Delta table")
    init_data = {
        str(dc_id): {
            "delta_location": dt_doc["delta_table_location"],
            "dc_type": "table",
            "size_bytes": 0,
        }
    }

    started = time.monotonic()
    df = load_deltatable_lite(
        workflow_id=ObjectId(str(wf_id)),
        data_collection_id=str(dc_id),
        metadata=filter_metadata or None,
        init_data=init_data,
    )
    load_ms = int((time.monotonic() - started) * 1000)
    logger.info("compute_embedding[%s]: loaded %d rows in %dms", method, df.height, load_ms)

    return {
        **_embedding_result_from_frame(
            df,
            feature_id_col=feature_id_col,
            method=method,
            params=params,
            extra_cols=extra_cols,
        ),
        "load_ms": load_ms,
    }


def _stable_palette_map(
    universes: dict[str, list[str]],
    palette: Sequence[str],
    *,
    mode: str = "light",
    counts: dict[str, dict[str, int]] | None = None,
    pinned: dict[str, dict[str, str]] | None = None,
) -> dict[str, dict[str, str]]:
    """Map each annotation column's value universe onto *palette*.

    Colours come from the shared ``palettes.assign_colors`` rule, ranked over the
    UNION of every column's universe: a value gets one colour wherever it shows
    (every strip, the legend, the viewer's group-by), reserved values (Other,
    Unclassified, NA) take their grey, and two strips only share a colour when
    they share a value. That is what the old running offset was for (chipseq
    ``consensus_set`` and ``support`` painted in the same hues), without making a
    value's colour depend on the order of the columns.

    *palette* is the slot list to draw from, normally ``track_palette(...)``.

    *counts* (``{column: {value: rows}}``) ranks the values by frequency, summed
    over the columns, so the commonest values take the first slots and a long
    tail lands on the Other grey; without it values are taken in name order.
    *pinned* (``{column: {value: colour}}``, already screened against the scale's
    reserved colours, see ``track_pins``) always wins for its column's values, and
    every colour any column pins — not just the one pin a shared value carries
    into the union — is kept out of the slots the other values draw from, so an
    unpinned value never takes a colour some column pins.
    """
    if not universes:
        return {}
    pinned = pinned or {}
    union = {v for universe in universes.values() for v in universe}
    ranked = bool(counts)
    ordered: Iterable[str] = union
    if counts:
        totals = dict.fromkeys(union, 0)
        for col, universe in universes.items():
            col_counts = counts.get(col) or {}
            for v in universe:
                totals[v] += int(col_counts.get(v, 0))
        ordered = rank_by_frequency(totals)
    union_pins: dict[str, str] = {}
    for col, universe in universes.items():
        for v, colour in (pinned.get(col) or {}).items():
            if v in union:
                union_pins.setdefault(v, colour)
    # A value pinned in two columns keeps one union colour, but both pins are
    # taken: a free value that drew the other column's pin would share a hue
    # with a different value on the same tile.
    pinned_colours = {c.lower() for pins in pinned.values() for c in pins.values()}
    free_slots = [c for c in palette if c.lower() not in pinned_colours]
    if not free_slots:
        # Every slot pinned: an empty palette would make assign_colors fall back
        # to the default palette, so the free values land on the Other grey.
        free_slots = [palettes.semantic("other", mode)]
    colour_of = palettes.assign_colors(
        ordered, pinned=union_pins, palette=free_slots, mode=mode, ranked=ranked
    )
    return {
        col: {v: (pinned.get(col) or {}).get(v) or colour_of[str(v)] for v in universe}
        for col, universe in universes.items()
    }


def _fold_tail_categories(
    values: list[str],
    pins: dict[str, str],
    slots: int,
    *,
    other: str = "Other",
) -> tuple[list[str], set[str]]:
    """Keep the ``slots`` most frequent free categories; the rest fold into Other.

    *values* is ranked, most frequent first. Pinned and reserved values (Other,
    Unclassified, NA) are never folded and take no slot. Returns the categories to
    draw (ranked, with ``other`` appended when something was folded) and the set
    of values folded away.
    """
    keep: list[str] = []
    free = 0
    folded: set[str] = set()
    for v in values:
        if v in pins or palettes.reserved_kind(v) is not None:
            keep.append(v)
        elif free < slots:
            keep.append(v)
            free += 1
        else:
            folded.add(v)
    if folded and other not in keep:
        keep.append(other)
    return keep, folded


def _heatmap_scale_kind(colorscale: Any, normalize: str | None = None) -> str:
    """``diverging`` or ``sequential``: which ends the heatmap's colour scale uses.

    No scale named means the shared default: the sequential ramp for cells on
    their own scale (``normalize`` of ``none`` or ``log1p``: a success rate has
    no midpoint to diverge from), the diverging ramp for z-scores, which do.
    """
    if not colorscale or not isinstance(colorscale, str):
        return "sequential" if normalize in ("none", "log1p") else "diverging"
    import plotly.colors as _pc

    diverging = {n.lower() for n in dir(_pc.diverging) if not n.startswith("_")}
    return "diverging" if colorscale.lower().removesuffix("_r") in diverging else "sequential"


_BAKED_ANNOTATIONS_COL = "_col_annotations_json"

# Placeholder the column-annotation aligner paints where a sample has no value.
_COL_ANNOTATION_GAP = "—"


def _drawable_col_annotations(
    col_annotations_map: dict[str, Any], value_columns: list[str]
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Column annotations worth painting, as ``(ordered values, value universe)``.

    Aligns each ``{sample: value}`` map to the matrix's current column order and
    drops the annotations that would say nothing.

    An annotation whose universe has a single level is a band of one colour: it
    separates no sample from any other, and costs a lane plus a legend entry to
    do it. That matters because a template is written for a pipeline, not for one
    run, so a column well worth naming in general (``read_type``,
    ``strandedness``) is routinely constant in a particular cohort. Declining to
    paint it is what lets one YAML stay honest across runs. Note this does not
    pick the columns, the dashboard still does; it only declines to draw what
    carries no contrast.
    """
    ordered: dict[str, list[str]] = {}
    universes: dict[str, list[str]] = {}
    for ann_name, value_map in col_annotations_map.items():
        if not isinstance(value_map, dict):
            continue
        ordered_values = [str(value_map.get(c, _COL_ANNOTATION_GAP)) for c in value_columns]
        universe = sorted({v for v in ordered_values if v not in ("", _COL_ANNOTATION_GAP)})
        if len(universe) < 2:
            logger.info(
                "complex_heatmap: annotation '%s' has %d distinct value(s) across "
                "%d columns, not drawn",
                ann_name,
                len(universe),
                len(value_columns),
            )
            continue
        ordered[ann_name] = ordered_values
        universes[ann_name] = universe
    return ordered, universes


def _annotation_join_sources(
    join: dict | None, sample_columns: list[str]
) -> tuple[dict[str, dict[str, str]] | None, list[str], list[str]]:
    """``(requested maps, pickable columns, single-value columns)`` from the metadata DC.

    ``join`` is what the dispatcher resolved out of the project's declared links
    (see ``_resolve_annotation_join``): a metadata DC, the column it joins on and
    the columns the component asked for. Reading it here rather than at dispatch
    keeps the Delta load in the worker, where the rest of the heavy work lives.

    All three come out of one load because the viz-controls picker has to describe
    what the heatmap could draw, not what the metadata sheet happens to contain.
    A column is pickable only if it resolves to at least two distinct values
    *across this matrix's samples*, the same bar ``_drawable_col_annotations``
    applies, so the picker never offers an option that would then refuse to paint.
    The single-value ones are reported separately rather than dropped, because a
    column silently missing from the list reads as a bug: the picker shows them
    greyed out, which answers "why can I not pick read_type" on the spot.

    That is also why the requested list may be empty: the component draws nothing
    until something is picked, but the options still have to be discoverable.

    The metadata frame is loaded unfiltered on purpose. It is a lookup, not a
    data source: the aligner only ever asks it about samples that survived into
    ``value_columns``, so rows for filtered-out samples cost a little memory and
    change nothing, while filtering it would mean applying the matrix's filters
    to a different DC's schema.
    """
    if not isinstance(join, dict):
        return None, [], []
    cols = [str(c) for c in (join.get("cols") or []) if c]
    source_column = str(join.get("source_column") or "")
    dc_id, wf_id = join.get("source_dc_id"), join.get("source_wf_id")
    if not source_column or not dc_id or not wf_id:
        return None, [], []

    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    try:
        dt_doc = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
        if not dt_doc or not dt_doc.get("delta_table_location"):
            logger.warning("annotation join: metadata dc_id=%s has no Delta table", dc_id)
            return None, [], []
        mdf = load_deltatable_lite(
            workflow_id=ObjectId(str(wf_id)),
            data_collection_id=str(dc_id),
            init_data={
                str(dc_id): {
                    "delta_location": dt_doc["delta_table_location"],
                    "dc_type": "table",
                    "size_bytes": 0,
                }
            },
        )
    except Exception as exc:
        logger.warning("annotation join: failed to load metadata dc_id=%s: %s", dc_id, exc)
        return None, [], []

    if source_column not in mdf.columns:
        logger.warning(
            "annotation join: metadata dc_id=%s has no join column '%s' (has %s)",
            dc_id,
            source_column,
            list(mdf.columns),
        )
        return None, [], []

    import polars as pl

    candidates = [c for c in mdf.columns if c != source_column]
    lookup = mdf.select([source_column, *candidates]).unique(subset=[source_column])
    ids = [str(v) for v in lookup[source_column].cast(pl.Utf8).to_list()]

    per_column: dict[str, dict[str, str]] = {}
    available: list[str] = []
    constant: list[str] = []
    for col in candidates:
        values = lookup[col].cast(pl.Utf8).fill_null("").to_list()
        mapping = {k: str(v) for k, v in zip(ids, values)}
        per_column[col] = mapping
        universe = {mapping.get(s, "") for s in sample_columns}
        levels = {v for v in universe if v not in ("", _COL_ANNOTATION_GAP)}
        (available if len(levels) >= 2 else constant).append(col)

    missing = [c for c in cols if c not in per_column]
    if missing:
        logger.warning(
            "annotation join: metadata dc_id=%s is missing requested %s (has %s)",
            dc_id,
            missing,
            list(mdf.columns),
        )
    requested = {c: per_column[c] for c in cols if c in per_column}
    return (requested or None), available, constant


def _annotation_map_from_baked_column(
    df: Any, sample_columns: list[str]
) -> dict[str, dict[str, str]] | None:
    """``{annotation: {sample: value}}`` out of a recipe-baked annotations column.

    Several ingest recipes (``salmon/top_variable_genes``, ``deseq2/vst_*``,
    ``taxpasta/matrix``) join the samplesheet at ingest and serialise the result
    into a constant ``_col_annotations_json`` column. Only the figure path ever
    read it, so on the advanced-viz path the strip those recipes advertise was
    computed, stored and then dropped. This is that fallback, for matrices whose
    dashboards have not moved to the declarative join yet.

    Its ``values`` are positional against the matrix's sample columns as they
    stood at ingest, so a length mismatch means the frame has changed shape
    since and every label would name the wrong sample: skip rather than mislabel.

    Recipe-supplied ``colors`` are deliberately dropped. The caller assigns the
    column track its palette (shared ``palettes``, minus the scale's end hues) so the four templates that reach this path
    agree with each other and stay visually distinct from the row track, which
    a per-recipe palette would not.
    """
    if _BAKED_ANNOTATIONS_COL not in getattr(df, "columns", []) or df.height == 0:
        return None
    raw = df[_BAKED_ANNOTATIONS_COL][0]
    if not raw:
        return None
    try:
        spec = json.loads(raw)
    except (TypeError, ValueError) as exc:
        logger.warning("baked annotations: %s is not valid JSON: %s", _BAKED_ANNOTATIONS_COL, exc)
        return None
    if not isinstance(spec, dict):
        return None

    out: dict[str, dict[str, str]] = {}
    for name, body in spec.items():
        values = body.get("values") if isinstance(body, dict) else None
        if not isinstance(values, list):
            continue
        if len(values) != len(sample_columns):
            logger.warning(
                "baked annotations: '%s' has %d values for %d sample columns, skipping",
                name,
                len(values),
                len(sample_columns),
            )
            continue
        out[str(name)] = {c: str(v) for c, v in zip(sample_columns, values)}
    return out or None


@celery_app.task(
    name="depictio.advanced_viz.compute_complex_heatmap",
    soft_time_limit=300,
    time_limit=600,
)
def compute_complex_heatmap(payload: dict) -> dict:
    """Build a ComplexHeatmap figure server-side via plotly-complexheatmap.

    Input payload:
        {
          "wf_id": str,
          "dc_id": str,                # the matrix DC
          "index_column": str,         # row-label column
          "value_columns": [str] | null,
          "value_columns_pattern": str | null,  # exclusive with value_columns
          "row_annotation_cols": [str],
          "cluster_rows": bool,
          "cluster_cols": bool,
          "cluster_method": str,       # ward / single / complete / average
          "cluster_metric": str,       # euclidean / correlation / cosine
          "row_cluster_method" / "row_cluster_metric" /
          "col_cluster_method" / "col_cluster_metric": str | absent,
                                       # per-axis overrides of the shared pair
          "long_row_column" / "long_col_column" / "long_value_column": str | absent,
          "long_aggregation": str,     # mean / sum / count / first; a long-format
                                       # table is pivoted to the matrix first
          "normalize": str,            # none / row_z / col_z / log1p
          "colorscale": str | null,
          "filter_metadata": [...],
          "shared_from_filters": [...] | absent,  # split panel: the filters
                                       # WITHOUT the panel's own constraints
        }

    A payload carrying ``shared_from_filters`` is one panel of a split. Its
    columns are its own (``filter_metadata``), but its rows and colours are the
    whole view's: the rows come in the order clustered once over every sample
    in ``shared_from_filters``, the colour range is that matrix's, and the
    values are normalised against it, so panels read side by side.

    Output:
        {
          "figure": <plotly figure dict>,   # straight to react-plotly.js
          "row_count": int,
          "col_count": int,
          "columns": [str],                 # the value columns drawn
          "load_ms": int,
          "compute_ms": int,
        }
    """
    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    wf_id = payload.get("wf_id")
    dc_id = payload.get("dc_id")
    index_column = payload.get("index_column") or "sample_id"
    value_columns = payload.get("value_columns")
    row_annotation_cols = list(payload.get("row_annotation_cols") or [])
    # Column annotations: pre-built per-column category map shipped by the
    # dashboard config. Shape: {annotation_name: {col_label: category_value}}.
    # Aligned to value_columns order below and forwarded as a top strip.
    col_annotations_map = payload.get("col_annotations") or None
    # Clustering of an axis the author never touched is automatic: on, except for
    # an ordered axis of a long list (years, dates), which keeps its own order.
    cluster_rows_asked = payload.get("cluster_rows")
    cluster_cols_asked = payload.get("cluster_cols")
    cluster_rows = True if cluster_rows_asked is None else bool(cluster_rows_asked)
    cluster_cols = True if cluster_cols_asked is None else bool(cluster_cols_asked)
    cluster_method = str(payload.get("cluster_method") or "ward")
    cluster_metric = str(payload.get("cluster_metric") or "euclidean")
    # Per-axis overrides; an absent one is the shared value.
    row_cluster_method = str(payload.get("row_cluster_method") or cluster_method)
    row_cluster_metric = str(payload.get("row_cluster_metric") or cluster_metric)
    col_cluster_method = str(payload.get("col_cluster_method") or cluster_method)
    col_cluster_metric = str(payload.get("col_cluster_metric") or cluster_metric)
    normalize = str(payload.get("normalize") or "none")
    colorscale = payload.get("colorscale")
    filter_metadata = payload.get("filter_metadata") or []

    if not wf_id or not dc_id:
        raise ValueError("compute_complex_heatmap: wf_id and dc_id are required")

    dt_doc = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
    if not dt_doc or not dt_doc.get("delta_table_location"):
        raise ValueError("compute_complex_heatmap: DC has no materialised Delta table")
    init_data = {
        str(dc_id): {
            "delta_location": dt_doc["delta_table_location"],
            "dc_type": "table",
            "size_bytes": 0,
        }
    }

    logger.info(
        "compute_complex_heatmap: dispatch dc_id=%s filter_count=%d filter_summary=%s",
        dc_id,
        len(filter_metadata),
        [
            {
                "col": (f.get("metadata") or {}).get("column_name") or f.get("column_name"),
                "type": (f.get("metadata") or {}).get("interactive_component_type")
                or f.get("interactive_component_type"),
                "value": f.get("value"),
            }
            for f in filter_metadata
        ],
    )
    started = time.monotonic()
    df = load_deltatable_lite(
        workflow_id=ObjectId(str(wf_id)),
        data_collection_id=str(dc_id),
        metadata=filter_metadata or None,
        init_data=init_data,
    )
    load_ms = int((time.monotonic() - started) * 1000)
    logger.info("compute_complex_heatmap: loaded %d rows in %dms", df.height, load_ms)

    # Convert polars → pandas for plotly-complexheatmap (it accepts both but
    # pandas is its primary input).
    import polars as pl

    # A long-format table (one line per row/column pair) becomes the matrix here,
    # after the filters have narrowed its lines and before anything reads columns.
    df, index_column, row_annotation_cols = _pivot_long_heatmap_frame(
        df, payload, index_column, row_annotation_cols
    )

    value_columns = _resolve_heatmap_value_columns(
        df,
        value_columns,
        payload.get("value_columns_pattern") or None,
        excluded={index_column, *row_annotation_cols},
        long_format=_is_long_heatmap(payload),
    )
    if not value_columns:
        raise ValueError("compute_complex_heatmap: no numeric value columns found")
    if _is_long_heatmap(payload):
        cluster_rows, cluster_cols = _auto_cluster_flags(
            cluster_rows,
            cluster_cols,
            rows_asked=cluster_rows_asked is not None,
            cols_asked=cluster_cols_asked is not None,
            row_labels=[str(v) for v in df[index_column].to_list()],
            col_labels=[str(c) for c in value_columns],
        )

    # Wide-matrix sample subsetting: sample IDs are MATRIX COLUMNS, not rows,
    # so the row-filter skipped them silently. Mirror the subset by matching
    # filter VALUES against the column names — the previous version only
    # honoured filters literally named `sample`/`sample_id`, which is not what
    # a metadata pick (`ID`) or a map lasso sends.
    # The full sample universe in Delta column order, captured BEFORE the filter
    # narrowing below. ``_col_annotations_json`` stores its values positionally
    # against exactly this list (the recipe wrote it at ingest, when no filter
    # existed), so zipping against the narrowed list would slide every label one
    # sample to the left as soon as a filter is active.
    all_sample_columns = list(value_columns)

    # Wide-matrix sample subsetting: sample IDs are MATRIX COLUMNS, not rows,
    # so the row-filter skipped them silently. Mirror the subset by matching
    # filter VALUES against the column names — the previous version only
    # honoured filters literally named `sample`/`sample_id`, which is not what
    # a metadata pick (`ID`) or a map lasso sends.
    narrowed_columns = _narrow_wide_matrix_columns(
        value_columns, filter_metadata, what="heatmap columns"
    )
    if narrowed_columns is not None:
        value_columns = narrowed_columns
    if filter_metadata:
        value_columns = _square_matrix_columns(df, index_column, value_columns)
    if not value_columns:
        # The filters name samples, and none of them is in this matrix (a split
        # panel whose group has no sample in view).
        import json as _json

        import plotly.io as _pio

        return {
            # A dict like every other result: the task result travels as JSON.
            "figure": _json.loads(
                _pio.to_json(
                    _empty_heatmap_figure("No samples in scope: the filters leave nothing to draw")
                )
            ),
            "row_count": 0,
            "col_count": 0,
            "columns": [],
            "load_ms": load_ms,
            "compute_ms": 0,
            "available_col_annotations": [],
            "constant_col_annotations": [],
        }

    # Column annotations, in priority order. Both branches produce the same
    # ``{annotation_name: {sample_column: value}}`` shape the aligner below
    # consumes, so only the *source* differs:
    #   1. an explicit payload map (dashboard-authored, oldest path),
    #   2. a link-resolved join against the metadata DC (declarative, follows
    #      filters because it is read per request),
    #   3. the ``_col_annotations_json`` column several ingest recipes bake into
    #      the matrix (frozen at ingest, but already shipped in every seed).
    joined_map, available_col_annotations, constant_col_annotations = _annotation_join_sources(
        payload.get("annotation_join"), all_sample_columns
    )
    if not col_annotations_map:
        col_annotations_map = joined_map or _annotation_map_from_baked_column(
            df, all_sample_columns
        )

    pdf = df.select([index_column] + value_columns + row_annotation_cols).to_pandas()

    # Empty/null categorical annotation values (e.g. an unclassified taxon with a
    # blank Kingdom) would otherwise reach the library as a "" category that has
    # no entry in our colour map → hard ``KeyError('')`` in CategoricalTrack. Fold
    # them into a single explicit "Unclassified" label here so the category set
    # and the colour universe (built below) always agree.
    _ANNO_PLACEHOLDER = "Unclassified"
    for _ann_col in row_annotation_cols:
        if _ann_col in pdf.columns and pdf[_ann_col].dtype.kind in ("O", "U", "S"):
            pdf[_ann_col] = pdf[_ann_col].fillna(_ANNO_PLACEHOLDER).replace("", _ANNO_PLACEHOLDER)

    # Translate depictio normalize vocab → plotly-complexheatmap normalize_data
    # vocab. The renderer/config offers row_z / col_z / log1p / none; the
    # library only knows row / column / global / none. log1p has no library
    # equivalent — apply it to the value matrix here and pass "none" through.
    import math

    normalize_for_lib = {"none": "none", "row_z": "row", "col_z": "column"}.get(normalize, "none")
    if normalize == "log1p":
        for _col in value_columns:
            pdf[_col] = pdf[_col].astype(float).apply(math.log1p)

    compute_started = time.monotonic()
    # Import here so the worker startup doesn't pay the cost unless this
    # task is actually invoked.
    from plotly_complexheatmap import ComplexHeatmap

    # A split panel reads against the whole view: one row order, one value
    # scale. Failing to build that reference must not blank the tile, so the
    # panel then draws as it would unsplit.
    shared_ref: dict | None = None
    if payload.get("shared_from_filters") is not None and not pdf.empty:
        try:
            shared_ref = _shared_heatmap_reference(
                payload,
                init_data=init_data,
                index_column=index_column,
                row_annotation_cols=row_annotation_cols,
                cluster_rows=cluster_rows,
                cluster_method=row_cluster_method,
                cluster_metric=row_cluster_metric,
                normalize=normalize,
            )
        except Exception as exc:
            logger.warning(
                "compute_complex_heatmap: shared split reference failed (%s); "
                "drawing the panel on its own",
                exc,
            )
    if shared_ref is not None:
        pdf, normalize_for_lib = _apply_shared_heatmap_reference(
            pdf, index_column, value_columns, shared_ref, normalize_for_lib
        )

    # A dendrogram needs at least two leaves. Both axes can be narrowed to one
    # by an ordinary filter — pick a single sample and the wide-matrix column
    # subset leaves one column; pick a single Phylum and the row filter leaves
    # one row — so this is a click away, not an edge case. Clustering is a
    # presentation choice, so drop it rather than failing the tile.
    cluster_rows, cluster_cols = _heatmap_clustering_flags(
        len(pdf),
        len(value_columns),
        cluster_rows,
        cluster_cols,
        cluster_metric,
        row_metric=row_cluster_metric,
        col_metric=col_cluster_metric,
    )
    if shared_ref is not None:
        # The rows are already in the view's clustered order: the library keeps
        # input order when it is not asked to cluster them.
        cluster_rows = False

    hm_kwargs: dict = {
        "index_column": index_column,
        "value_columns": value_columns,
        "cluster_rows": cluster_rows,
        "cluster_cols": cluster_cols,
        "cluster_method": cluster_method,
        "cluster_metric": cluster_metric,
        "row_cluster_method": row_cluster_method,
        "row_cluster_metric": row_cluster_metric,
        "col_cluster_method": col_cluster_method,
        "col_cluster_metric": col_cluster_metric,
        "normalize": normalize_for_lib,
        # A cell with no value (a pair a long list never names) is drawn in the
        # chrome's neutral border grey, on the theme in view, so it reads as
        # empty rather than as a value at the scale's middle.
        "missing_color": palettes.chrome(payload.get("theme") or "light")["hover_border"],
    }
    if row_annotation_cols:
        # Stable categorical colour map per annotation column — keyed on the
        # FULL distinct-value universe (unfiltered) so a sidebar filter that
        # narrows the heatmap to a single cluster doesn't reshuffle the
        # annotation track's colour for that cluster. Matches the frontend
        # ``stableColorMap`` behaviour used by the scatter / rarefaction /
        # taxonomy renderers.
        # Shared palette (palettes.assign_colors) minus the hues at the ends of
        # the heatmap's own scale; numeric columns are left untouched (library
        # auto-picks bars).
        _theme = payload.get("theme") or "light"
        _STABLE_PALETTE = track_palette(_heatmap_scale_kind(colorscale, normalize), _theme)
        # Load the UNFILTERED annotation columns once via a lazy scan so the
        # universe stays invariant under sidebar filtering. Cheap — single
        # column read, no materialisation beyond unique().
        try:
            from depictio.api.v1.s3 import polars_s3_config

            unfiltered_lazy = pl.scan_delta(
                dt_doc["delta_table_location"], storage_options=polars_s3_config
            )
            anno_universes: dict[str, list[str]] = {}
            anno_counts: dict[str, dict[str, int]] = {}
            for ann_col in row_annotation_cols:
                if ann_col not in pdf.columns:
                    continue
                series = pdf[ann_col]
                if series.dtype.kind not in ("U", "S", "O"):
                    continue
                # Rows per value over the UNFILTERED table: the frequency rank
                # that hands out the slots stays put under sidebar filtering.
                tally = unfiltered_lazy.group_by(ann_col).agg(pl.len().alias("_n")).collect().rows()
                # Fold empty/null into the same "Unclassified" label used on the
                # data column above so every rendered category has a colour.
                col_counts: dict[str, int] = {}
                for v, n in tally:
                    key = str(v) if v not in ("", None) else _ANNO_PLACEHOLDER
                    col_counts[key] = col_counts.get(key, 0) + int(n)
                anno_counts[ann_col] = col_counts
                anno_universes[ann_col] = sorted(col_counts)
        except Exception as exc:  # pragma: no cover - logged + falls back
            logger.warning(
                "compute_complex_heatmap: unique-value lookup for annotations failed (%s); "
                "colours may shift under filtering",
                exc,
            )
            anno_universes = {}
            anno_counts = {}

        # Ranked across the annotation columns — see ``_stable_palette_map``.
        # Two strips that both started at index 0 gave e.g. consensus_set=EZH2_IP
        # and support=2 the same colour. The dashboard's own pins (the same
        # ``category_colors`` every other tile reads) win, except a pin on a
        # colour of the scale's ends, which would make a group read as "low".
        anno_colors = _stable_palette_map(
            anno_universes,
            _STABLE_PALETTE,
            mode=_theme,
            counts=anno_counts,
            pinned=track_pins(
                payload.get("category_colors"),
                anno_universes,
                _heatmap_scale_kind(colorscale, normalize),
                _theme,
            ),
        )

        annotations_spec: dict[str, dict[str, Any]] = {}
        for ann_col in row_annotation_cols:
            if ann_col in anno_colors:
                # Library silently drops ``colors`` when ``type`` is omitted
                # (the dict path falls through to ``_infer`` which doesn't pass
                # colors). Force ``type="categorical"`` so our stable palette
                # actually reaches CategoricalTrack.
                annotations_spec[ann_col] = {
                    "type": "categorical",
                    "colors": anno_colors[ann_col],
                }
            else:
                # Numeric / unknown — let the library auto-pick the track type.
                annotations_spec[ann_col] = {}
        hm_kwargs["row_annotations"] = annotations_spec
    # Column annotations — align dashboard-supplied {col: category} maps to the
    # current value_columns order, then forward as a top strip.
    #
    # Palette: the shared one (``palettes.assign_colors``), minus the hues at the
    # ends of the heatmap's scale, so a value keeps its colour in the strip, the
    # legend and the viewer's group-by.
    #
    # Dashboards can override per-annotation via the `col_annotation_colors`
    # payload field (shape: {annotation_name: {value: hex}}), e.g. to pin
    # habitat → Set1 across PCoA + UpSet + heatmap.
    if col_annotations_map and isinstance(col_annotations_map, dict):
        _theme = payload.get("theme") or "light"
        _COL_PALETTE = track_palette(_heatmap_scale_kind(colorscale, normalize), _theme)
        col_annotation_colors = payload.get("col_annotation_colors") or {}
        # Universes first, palette second: values are ranked over every
        # annotation together (same reason as the row strips above), so no
        # colour can be assigned before every universe is known.
        col_ordered, col_universes = _drawable_col_annotations(col_annotations_map, value_columns)
        col_counts_map = {
            name: dict(Counter(x for x in values if x not in ("", _COL_ANNOTATION_GAP)))
            for name, values in col_ordered.items()
        }
        # Pins: the per-annotation `col_annotation_colors` and the dashboard's
        # `category_colors` (the former wins); both are screened against the
        # scale's ends.
        _scale_kind = _heatmap_scale_kind(colorscale, normalize)
        col_pins = track_pins(payload.get("category_colors"), col_universes, _scale_kind, _theme)
        col_override_pins = track_pins(col_annotation_colors, col_universes, _scale_kind, _theme)
        for name, pins in col_override_pins.items():
            col_pins[name] = {**col_pins.get(name, {}), **pins}
        col_palette_map = _stable_palette_map(
            col_universes, _COL_PALETTE, mode=_theme, counts=col_counts_map, pinned=col_pins
        )

        col_ann_kwargs: dict[str, Any] = {}
        for ann_name, ordered_values in col_ordered.items():
            # Pins (override, then category_colors) are already in the map.
            colors = dict(col_palette_map[ann_name])
            colors.setdefault("—", "rgba(150,150,150,0.4)")
            col_ann_kwargs[ann_name] = {
                "values": ordered_values,
                "type": "categorical",
                "colors": colors,
            }
        if col_ann_kwargs:
            hm_kwargs["col_annotations"] = col_ann_kwargs
    if colorscale:
        hm_kwargs["colorscale"] = colorscale

    if pdf.empty:
        # Filters can leave no row at all (a pick on a time point no feature
        # peaks at); the library divides by the row count, so say so instead.
        fig = _empty_heatmap_figure("No rows in scope: the filters leave nothing to draw")
    else:
        try:
            fig = ComplexHeatmap.from_dataframe(pdf, **hm_kwargs).to_plotly()
        except (ValueError, ZeroDivisionError) as exc:
            if not (hm_kwargs["cluster_rows"] or hm_kwargs["cluster_cols"]):
                raise
            # A constant row or column has no correlation, and a matrix with
            # one such axis has no finite distances to link: draw it unordered.
            logger.warning(
                "compute_complex_heatmap: clustering failed (%s); drawing unclustered", exc
            )
            hm_kwargs["cluster_rows"] = False
            hm_kwargs["cluster_cols"] = False
            fig = ComplexHeatmap.from_dataframe(pdf, **hm_kwargs).to_plotly()
    if shared_ref is not None and not pdf.empty:
        _pin_heatmap_colour_range(fig, shared_ref["zmin"], shared_ref["zmax"])
    # Margin tweak for the React viewer: b=110 so the x-tick labels, which the
    # library sizes from a 6px-per-char approximation, aren't clipped when a
    # rotated sample id runs longer than that estimate (~14 chars @10pt).
    #
    # The right margin is left exactly as the library computed it. It sizes that
    # side from the widest row label plus the widest of the legend / colorbar,
    # and it now anchors both of those to the figure's right edge, so the reserved
    # band holds regardless of the tile width we render into. Forcing a floor here
    # would only pad the figure with empty space.
    try:
        existing_margin = fig.layout.margin
        new_margin = dict(
            l=getattr(existing_margin, "l", None) or 60,
            r=getattr(existing_margin, "r", None) or 200,
            t=getattr(existing_margin, "t", None) or 60,
            b=max(getattr(existing_margin, "b", 50) or 50, 110),
        )
        fig.update_layout(margin=new_margin)
    except Exception:  # pragma: no cover — defensive against library-shape changes
        fig.update_layout(margin=dict(l=60, r=200, t=60, b=110))
    # Round-trip through plotly's JSON serializer so numpy ndarrays in trace
    # arrays / shape coords become plain lists/numbers. Without this, Celery's
    # JSON result backend chokes with "Object of type ndarray is not JSON
    # serializable" and the task can't store its result.
    import json as _json

    import plotly.io as _pio

    fig_dict = _json.loads(_pio.to_json(fig))
    compute_ms = int((time.monotonic() - compute_started) * 1000)
    logger.info(
        "compute_complex_heatmap: %d×%d in %dms",
        len(value_columns),
        len(pdf),
        compute_ms,
    )

    return {
        "figure": fig_dict,
        "row_count": len(pdf),
        "col_count": len(value_columns),
        # Which axes were clustered in the end (automatic off for an ordered
        # axis, or dropped for lack of leaves), so the toggles show what is drawn.
        "cluster_rows": bool(hm_kwargs["cluster_rows"]),
        "cluster_cols": bool(hm_kwargs["cluster_cols"]),
        # The columns this tile drew, so a split can tell its panels apart by
        # what they hold rather than by the rows (a sample group never narrows
        # the rows of a feature-by-sample matrix).
        "columns": list(value_columns),
        "load_ms": load_ms,
        "compute_ms": compute_ms,
        # What the viz-controls picker may offer for the column strips, and the
        # metadata columns it must show greyed out because they hold one value
        # across these samples. Both empty when the matrix has no metadata link,
        # which is what hides the control entirely.
        "available_col_annotations": available_col_annotations,
        "constant_col_annotations": constant_col_annotations,
    }


def _heatmap_clustering_flags(
    n_rows: int,
    n_cols: int,
    cluster_rows: bool,
    cluster_cols: bool,
    metric: str,
    *,
    row_metric: str | None = None,
    col_metric: str | None = None,
) -> tuple[bool, bool]:
    """Which axes of an ``n_rows`` x ``n_cols`` matrix can still carry a dendrogram.

    A dendrogram needs two leaves on its own axis. A correlation distance also
    needs two values per leaf, so with a single column the rows have no
    distance to each other (and a single row leaves the columns none): that
    axis is left unclustered rather than failing the tile. Both axes can be
    narrowed this far by an ordinary filter, so this is a click away, not an
    edge case. Clustering is a presentation choice.

    ``row_metric`` / ``col_metric`` are the per-axis distances; each defaults to
    ``metric``, so a caller with one shared distance is unchanged.
    """
    row_metric = row_metric or metric
    col_metric = col_metric or metric
    if n_cols < 2 and cluster_cols:
        logger.info("not clustering heatmap columns: %d column(s) left", n_cols)
        cluster_cols = False
    if n_rows < 2 and cluster_rows:
        logger.info("not clustering heatmap rows: %d row(s) left", n_rows)
        cluster_rows = False
    if row_metric == "correlation" and n_cols < 2 and cluster_rows:
        logger.info("not clustering heatmap rows by correlation: %d column(s) left", n_cols)
        cluster_rows = False
    if col_metric == "correlation" and n_rows < 2 and cluster_cols:
        logger.info("not clustering heatmap columns by correlation: %d row(s) left", n_rows)
        cluster_cols = False
    return cluster_rows, cluster_cols


def _auto_cluster_flags(
    cluster_rows: bool,
    cluster_cols: bool,
    *,
    rows_asked: bool,
    cols_asked: bool,
    row_labels: list[str],
    col_labels: list[str],
) -> tuple[bool, bool]:
    """Clustering of a long list's axes: an ordered axis stays ordered unless asked.

    A year, a date or any numeric axis has a natural order; clustering it draws
    2019, 2018, 2021... An axis the author did set (``cluster_*`` in the config or
    the toggle) is honoured as given.
    """
    from depictio.api.v1.services.advanced_viz.heatmap_long import ordered_axis_keys

    if not rows_asked and ordered_axis_keys(row_labels) is not None:
        cluster_rows = False
    if not cols_asked and ordered_axis_keys(col_labels) is not None:
        cluster_cols = False
    return cluster_rows, cluster_cols


def _is_long_heatmap(payload: dict) -> bool:
    """Whether the payload reads a long-format table (both axes named)."""
    return bool(payload.get("long_row_column") and payload.get("long_col_column"))


def _pivot_long_heatmap_frame(
    df: Any,
    payload: dict,
    index_column: str,
    row_annotation_cols: list[str],
) -> tuple[Any, str, list[str]]:
    """The heatmap's matrix frame: the table itself, or its long-format pivot.

    Returns ``(frame, index_column, row_annotation_cols)``.

    With ``long_row_column`` and ``long_col_column`` in the payload the table is
    one line per (row, column) pair and is pivoted to one row per row value;
    the row column becomes the index and the row annotations ride along (first
    value per row). Without them all three come back as is.

    An axis of the long list picked as a row annotation (the builder offers
    every categorical column, those included) is dropped: the column axis and
    the value vary along a row, so the pivot has no such column, and the row
    axis already is the index. Kept, each failed the tile's select.
    """
    if not _is_long_heatmap(payload):
        return df, index_column, row_annotation_cols
    row_col = payload["long_row_column"]
    col_col = payload["long_col_column"]
    from depictio.api.v1.services.advanced_viz.heatmap_long import pivot_long_to_wide

    value_col = payload.get("long_value_column") or None
    axes = {str(row_col), str(col_col), *([str(value_col)] if value_col else [])}
    annotations = [c for c in row_annotation_cols if c not in axes]
    if len(annotations) != len(row_annotation_cols):
        logger.info(
            "long-format heatmap: not annotating rows by %s (an axis of the long list)",
            [c for c in row_annotation_cols if c in axes],
        )
    wide, _ = pivot_long_to_wide(
        df,
        row_column=str(row_col),
        col_column=str(col_col),
        value_column=value_col,
        aggregation=str(payload.get("long_aggregation") or "mean"),
        carry_columns=annotations,
    )
    return wide, str(row_col), annotations


def _empty_heatmap_figure(message: str) -> Any:
    """A figure that says why nothing is drawn (the library divides by the row count)."""
    import plotly.graph_objects as _go

    fig = _go.Figure()
    fig.update_layout(
        xaxis={"visible": False},
        yaxis={"visible": False},
        annotations=[
            {
                "text": message,
                "showarrow": False,
                "xref": "paper",
                "yref": "paper",
                "x": 0.5,
                "y": 0.5,
            }
        ],
    )
    return fig


# Split panels of one tile ask for the same reference (the view's row order and
# value range) at the same moment; a small per-process LRU with a short life
# lets the panels a worker handles share one load + clustering. Short, because
# a re-ingest rewrites the table under the same key.
_SHARED_HEATMAP_CACHE: "OrderedDict[str, tuple[float, dict | None]]" = OrderedDict()
_SHARED_HEATMAP_CACHE_LOCK = threading.Lock()
_SHARED_HEATMAP_CACHE_SIZE = 4
_SHARED_HEATMAP_CACHE_TTL_S = 120.0
# Above this many cells the normalised matrix is not kept (order and range are).
_SHARED_HEATMAP_MAX_CELLS = 4_000_000


def _build_shared_heatmap_reference(
    df: Any,
    *,
    index_column: str,
    value_columns: list[str],
    cluster_rows: bool,
    cluster_method: str,
    cluster_metric: str,
    normalize: str,
) -> dict | None:
    """What every panel of a split shares, from the matrix of ALL samples in view.

    ``order``: the row labels clustered once over every sample (the input order
    when rows do not cluster). ``zmin`` / ``zmax``: the colour range after the
    same normalisation the panels apply. ``norm``: that normalised matrix by
    row label, so a panel's cells are the whole view's cells (a row z-score
    over a panel's few samples would be a different number). None when the
    matrix is empty or holds no finite value.
    """
    import math

    import numpy as np
    from plotly_complexheatmap.clustering import compute_dendrogram
    from plotly_complexheatmap.utils import normalize_data

    if df.height == 0 or not value_columns:
        return None
    pdf = df.select([index_column] + value_columns).to_pandas()
    if normalize == "log1p":
        for col in value_columns:
            pdf[col] = pdf[col].astype(float).apply(math.log1p)
    lib_normalize = {"none": "none", "row_z": "row", "col_z": "column"}.get(normalize, "none")
    normalized = normalize_data(pdf[value_columns].to_numpy(dtype=float), method=lib_normalize)
    finite = normalized[np.isfinite(normalized)]
    if finite.size == 0:
        return None

    order = np.arange(len(pdf))
    rows_cluster, _ = _heatmap_clustering_flags(
        len(pdf), len(value_columns), cluster_rows, False, cluster_metric
    )
    if rows_cluster:
        try:
            order = compute_dendrogram(
                normalized, method=cluster_method, metric=cluster_metric
            ).leaf_order
        except (ValueError, ZeroDivisionError) as exc:
            logger.warning("shared heatmap row order: clustering failed (%s); input order", exc)

    labels = [str(v) for v in pdf[index_column]]
    rank: dict[str, int] = {}
    for position, i in enumerate(order):
        rank.setdefault(labels[int(i)], position)

    norm = None
    if len(set(labels)) == len(labels) and normalized.size <= _SHARED_HEATMAP_MAX_CELLS:
        import pandas as pd

        norm = pd.DataFrame(normalized, index=labels, columns=value_columns)
    return {
        "rank": rank,
        "order": [labels[int(i)] for i in order],
        "zmin": float(finite.min()),
        "zmax": float(finite.max()),
        "norm": norm,
    }


def _shared_heatmap_reference(
    payload: dict,
    *,
    init_data: dict,
    index_column: str,
    row_annotation_cols: list[str],
    cluster_rows: bool,
    cluster_method: str,
    cluster_metric: str,
    normalize: str,
) -> dict | None:
    """``_build_shared_heatmap_reference`` over ``payload["shared_from_filters"]``, cached.

    The matrix is loaded and narrowed exactly as a heatmap with those filters
    would be (same loader, same sample narrowing), so the order and range are
    those of the unsplit tile.
    """
    import hashlib

    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    shared_filters = list(payload.get("shared_from_filters") or [])
    key = hashlib.sha256(
        json.dumps(
            [
                str(payload.get("wf_id")),
                str(payload.get("dc_id")),
                index_column,
                payload.get("value_columns"),
                payload.get("value_columns_pattern"),
                [
                    payload.get(k)
                    for k in (
                        "long_row_column",
                        "long_col_column",
                        "long_value_column",
                        "long_aggregation",
                    )
                ],
                row_annotation_cols,
                bool(cluster_rows),
                cluster_method,
                cluster_metric,
                normalize,
                shared_filters,
            ],
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()
    now = time.monotonic()
    with _SHARED_HEATMAP_CACHE_LOCK:
        hit = _SHARED_HEATMAP_CACHE.get(key)
        if hit and now - hit[0] < _SHARED_HEATMAP_CACHE_TTL_S:
            _SHARED_HEATMAP_CACHE.move_to_end(key)
            return hit[1]

    df = load_deltatable_lite(
        workflow_id=ObjectId(str(payload["wf_id"])),
        data_collection_id=str(payload["dc_id"]),
        metadata=shared_filters or None,
        init_data=init_data,
    )
    df, index_column, row_annotation_cols = _pivot_long_heatmap_frame(
        df, payload, index_column, row_annotation_cols
    )
    value_columns = _resolve_heatmap_value_columns(
        df,
        payload.get("value_columns"),
        payload.get("value_columns_pattern") or None,
        excluded={index_column, *row_annotation_cols},
        long_format=_is_long_heatmap(payload),
    )
    narrowed = _narrow_wide_matrix_columns(
        value_columns, shared_filters, what="shared heatmap columns"
    )
    if narrowed is not None:
        value_columns = narrowed
    if shared_filters:
        value_columns = _square_matrix_columns(df, index_column, value_columns)
    ref = _build_shared_heatmap_reference(
        df,
        index_column=index_column,
        value_columns=value_columns,
        cluster_rows=cluster_rows,
        cluster_method=cluster_method,
        cluster_metric=cluster_metric,
        normalize=normalize,
    )
    with _SHARED_HEATMAP_CACHE_LOCK:
        _SHARED_HEATMAP_CACHE[key] = (time.monotonic(), ref)
        _SHARED_HEATMAP_CACHE.move_to_end(key)
        while len(_SHARED_HEATMAP_CACHE) > _SHARED_HEATMAP_CACHE_SIZE:
            _SHARED_HEATMAP_CACHE.popitem(last=False)
    return ref


def _apply_shared_heatmap_reference(
    pdf: Any,
    index_column: str,
    value_columns: list[str],
    ref: dict,
    normalize_for_lib: str,
) -> tuple[Any, str]:
    """A panel's frame, rows in the view's order and cells on the view's scale.

    Returns the frame and the normalisation the library should still apply:
    ``"none"`` once the cells were taken from the view's normalised matrix.
    A row the view does not know (it cannot happen unless the data moved
    between the two loads) goes last.
    """
    labels = [str(v) for v in pdf[index_column]]
    rank = ref["rank"]
    last = len(rank)
    order = sorted(range(len(labels)), key=lambda i: rank.get(labels[i], last))
    pdf = pdf.iloc[order].reset_index(drop=True)
    labels = [labels[i] for i in order]
    norm = ref.get("norm")
    if (
        normalize_for_lib != "none"
        and norm is not None
        and set(value_columns) <= set(norm.columns)
        and all(label in norm.index for label in labels)
    ):
        pdf = pdf.copy()
        pdf[value_columns] = norm.loc[labels, value_columns].to_numpy()
        normalize_for_lib = "none"
    return pdf, normalize_for_lib


def _pin_heatmap_colour_range(fig: Any, zmin: float, zmax: float) -> None:
    """Fix the matrix trace's colour range (not the annotation strips', which are heatmaps too)."""
    for trace in fig.data:
        if trace.type not in ("heatmap", "heatmapgl"):
            continue
        if str(getattr(trace, "hovertemplate", None) or "").startswith("row: "):
            trace.zmin = zmin
            trace.zmax = zmax


def _square_matrix_columns(df: Any, index_column: str, value_columns: list[str]) -> list[str]:
    """The columns of a matrix whose rows name them, cut to the rows a filter kept.

    A sample-by-sample matrix (a distance, a correlation) names each column by
    a row's index. A filter that removed rows (a run, a group of a split)
    leaves their columns standing, so the matrix would read the kept samples
    against every sample. When every kept row names a column, the columns
    follow the rows. A matrix of anything else by samples (taxa, genes) never
    names a column by a row and is left alone.
    """
    if index_column not in df.columns or df.height == 0:
        return value_columns
    kept = {str(v) for v in df.get_column(index_column).drop_nulls().to_list()}
    if not kept or len(kept) >= len(value_columns):
        return value_columns
    if not kept <= {str(c) for c in value_columns}:
        return value_columns
    return [c for c in value_columns if str(c) in kept]


def _filter_excludes(f: dict) -> bool:
    """Whether a filter keeps what its values do NOT name (the split's "Other")."""
    nested = f.get("metadata")
    return bool(f.get("exclude") or (isinstance(nested, dict) and nested.get("exclude")))


def _narrow_wide_matrix_columns(
    candidates: list[str], filter_metadata: list | None, *, what: str = "sets"
) -> list[str] | None:
    """Matrix columns left standing once a filter over their NAMES is applied.

    A wide matrix spends one axis on values that are rows everywhere else —
    samples across a heatmap, groups across an UpSet — so a filter on that
    dimension has no row to match and `load_deltatable_lite` skips it. The
    mirror is a column subset, matched by VALUE: a filter whose values are
    column names is that filter, whatever the filter's own column is called.
    That is what makes it survive link translation, where the column name that
    reaches us is the source DC's (`ID`, `sample`, `sample_id`, …) and no list
    of names could be complete.

    Every filter that names columns narrows, so a sample pick and a split
    panel's group constraint compose (their intersection stays). A filter
    flagged ``exclude`` keeps the columns its values do NOT name (a split's
    "Other" panel: the samples in none of the groups).

    Returns None when no filter names columns — leave the caller's choice
    alone. Returns an empty list when filters name columns but their
    combination leaves none (a group with no sample in view): the caller says
    so rather than drawing everything.
    """
    if not candidates:
        return None
    column_names = {str(c) for c in candidates}
    kept = set(column_names)
    applied = False
    for f in filter_metadata or []:
        if not isinstance(f, dict):
            continue
        val = f.get("value")
        if val in (None, [], ""):
            continue
        values = {str(v) for v in val} if isinstance(val, (list, tuple, set)) else {str(val)}
        hit = column_names & values
        # An empty hit is an unrelated filter; a full hit is a no-op that would
        # only reorder the sets (but it empties an exclusion).
        if not hit or (hit == column_names and not _filter_excludes(f)):
            continue
        nested = f.get("metadata") or {}
        col = f.get("column_name") or (
            nested.get("column_name") if isinstance(nested, dict) else None
        )
        kept = kept - hit if _filter_excludes(f) else kept & hit
        applied = True
        logger.info(
            "narrowing %s to %d of %d via the %s filter%s",
            what,
            len(kept),
            len(candidates),
            col or "unnamed",
            " (excluding)" if _filter_excludes(f) else "",
        )
    if not applied:
        return None
    return [c for c in candidates if str(c) in kept]


def _resolve_heatmap_value_columns(
    df,
    value_columns: list[str] | None,
    value_columns_pattern: str | None,
    *,
    excluded: set[str],
    long_format: bool = False,
) -> list[str]:
    """The matrix columns a heatmap draws: the listed ones, else the numeric ones.

    The numeric candidates are the frame's integer and float columns outside
    `excluded` (the row labels and row annotations), in frame order. A template
    whose columns are one per sample of the run cannot list them, so it names
    them by pattern, matched with `re.search` against those candidates.

    With ``long_format`` the frame is the pivot of a long list, whose columns
    are the values of ``long_col_column``: a listed column outside it (sample
    columns picked while the heatmap read a matrix) is named in the error.
    """
    import re

    import polars as pl

    if value_columns_pattern and value_columns:
        raise ValueError(
            "compute_complex_heatmap: value_columns and value_columns_pattern are mutually exclusive"
        )
    numeric_dtypes = {
        pl.Float32,
        pl.Float64,
        pl.Int8,
        pl.Int16,
        pl.Int32,
        pl.Int64,
        pl.UInt8,
        pl.UInt16,
        pl.UInt32,
        pl.UInt64,
    }
    numeric = [c for c in df.columns if c not in excluded and df[c].dtype in numeric_dtypes]
    if not value_columns_pattern:
        if value_columns is None:
            return numeric
        if long_format:
            absent = [c for c in value_columns if c not in df.columns]
            if absent:
                raise ValueError(
                    f"compute_complex_heatmap: value_columns {absent[:20]} are not columns of "
                    "the long-format pivot (its columns are the values of long_col_column: "
                    f"{numeric[:20]}); clear value_columns or name values of that column"
                )
        return list(value_columns)
    matcher = re.compile(value_columns_pattern)
    matched = [c for c in numeric if matcher.search(c)]
    if not matched:
        raise ValueError(
            f"compute_complex_heatmap: value_columns_pattern {value_columns_pattern!r} matches "
            f"none of the {len(numeric)} numeric column(s) of the data collection: {numeric[:20]}"
        )
    return matched


def _detect_upset_set_columns(df) -> list[str]:
    """Binary (0/1) columns of an UpSet matrix, in frame order.

    Mirrors what plotly-upset does when `set_columns` is left to auto-detect,
    so a set narrowed here is a set the library would also have drawn. Nulls
    count as absent, and an all-zero column is still a set (an empty one).
    """
    import polars as pl

    detected: list[str] = []
    for name, dtype in zip(df.columns, df.dtypes):
        if not (dtype.is_integer() or dtype == pl.Boolean):
            continue
        uniques = df.get_column(name).drop_nulls().unique().to_list()
        if all(int(v) in (0, 1) for v in uniques):
            detected.append(name)
    return detected


def _resolve_upset_set_columns(
    df, set_columns: list[str] | None, set_columns_pattern: str | None
) -> list[str] | None:
    """The set columns to draw, with a name pattern resolved against the frame.

    A template whose sets are one column per sample of the run cannot list
    them, so it names them by pattern. The pattern is matched with `re.search`
    against the frame's binary columns only, in frame order, so a count or
    coordinate column whose name happens to match never becomes a set. Without
    a pattern `set_columns` passes through unchanged (None still auto-detects).
    """
    import re

    if not set_columns_pattern:
        return set_columns
    if set_columns:
        raise ValueError(
            "compute_upset: set_columns and set_columns_pattern are mutually exclusive"
        )
    matcher = re.compile(set_columns_pattern)
    binary = _detect_upset_set_columns(df)
    matched = [c for c in binary if matcher.search(c)]
    if not matched:
        raise ValueError(
            f"compute_upset: set_columns_pattern {set_columns_pattern!r} matches none of "
            f"the {len(binary)} binary column(s) of the data collection: {binary[:20]}"
        )
    return matched


# Categories an UpSet track draws in colour before the tail folds into "Other".
_UPSET_MAX_FREE_CATEGORIES = 8


def _upset_result_from_frame(
    df,
    *,
    set_columns: list[str] | None,
    sort_by: str,
    sort_order: str,
    min_size: int,
    max_degree: int | None,
    show_set_sizes: bool,
    show_values: bool,
    color_intersections_by: str,
    set_colors: dict | None,
    annotation_cols: list[str],
    unfiltered_universes: dict[str, list] | None = None,
    unfiltered_counts: dict[str, dict[str, int]] | None = None,
    category_colors: dict | None = None,
) -> dict:
    """Build the UpSet figure from an already-loaded frame.

    Split out of :func:`compute_upset` so the catalog gallery can draw the same
    plot off a bundled fixture, where there is no Delta table to dispatch
    against. The caller owns loading, set narrowing and its own ``load_ms``.
    """
    # A row in none of the drawn sets is the all-zero pattern, and plotly-upset
    # draws it as a degree-0 bar: `exclude_empty` only drops patterns with no
    # rows. It happens whenever the sets are a subset of the matrix, such as a
    # pattern picking one of two consensus sets or a filter narrowing the sets.
    # Missing columns are left for the library to report by name.
    present_sets = [c for c in set_columns or [] if c in df.columns]
    if present_sets:
        import polars as pl

        df = df.filter(
            pl.any_horizontal([pl.col(c).cast(pl.Int64, strict=False) == 1 for c in present_sets])
        )
    pdf = df.to_pandas()
    compute_started = time.monotonic()
    from plotly_upset import UpSetPlot

    kwargs: dict = {
        "sort_by": sort_by,
        "sort_order": sort_order,
        "min_size": min_size,
        "show_set_sizes": show_set_sizes,
        "show_values": show_values,
    }
    if max_degree is not None:
        kwargs["max_degree"] = int(max_degree)
    if color_intersections_by in ("set", "degree"):
        kwargs["color_intersections_by"] = color_intersections_by
    if set_colors:
        kwargs["set_colors"] = set_colors

    # Annotation tracks draw from the shared palette minus the first slots, which
    # the library's default set + intersection colours (also the shared palette)
    # take. Without this, the first feature_group category and the first set
    # (contrastA) share a colour and the two legends look like one partition.
    _ANNOTATION_PALETTE = track_palette("sets")

    # Route through from_dataframe when set_columns and/or annotation_cols
    # are specified — that path resolves annotation specs and wires them
    # into an UpSetAnnotation container. Falls back to the bare constructor
    # for the legacy "binary-only DataFrame" case.
    if annotation_cols or set_columns:
        annotations_spec: dict | list | None
        if annotation_cols:
            # Build {col: {"column": col, "type": ..., "colors": {value: hex}}}
            # for categorical columns so the library uses our pastel palette
            # instead of the default UPSET_PALETTE. Numeric columns get an
            # empty spec — the library auto-picks "box" or "bar" type.
            #
            # The category list is keyed on the UNFILTERED distinct-value
            # universe, not on `pdf`. Derived from the filtered frame, a sidebar
            # filter down to a single category re-derived a one-entry palette
            # and that category jumped to the palette's first colour — which is
            # the "colour scale resets when I filter by annotation" report.
            # Same lazy single-column scan, and the same reason, as the
            # row-annotation universe in `compute_complex_heatmap` above.
            # Falls back to this frame's own distinct values. That is the
            # right universe for a catalog fixture (the fixture is all there
            # is) and the honest degradation for a filtered worker frame,
            # which is what the old inline scan did when it failed.
            anno_universes = dict(unfiltered_universes or {})
            for col in annotation_cols:
                if col in anno_universes or col not in pdf.columns:
                    continue
                anno_universes[col] = [
                    v for v in pdf[col].dropna().unique().tolist() if v not in ("", None)
                ]

            annotations_spec = {}
            # Every strip's pins, and the sets' colours: a strip's free values
            # draw from what is left, so the Phylum strip's tail never wears
            # the Kingdom strip's violet or a set's colour on the same tile.
            tile_held = {
                c.lower()
                for other in annotation_cols
                for c in pins_for_column(category_colors, other).values()
            } | {c.lower() for c in (set_colors or {}).values() if isinstance(c, str)}
            for col in annotation_cols:
                if col not in pdf.columns:
                    continue
                series = pdf[col]
                spec: dict = {"column": col}
                # Treat object/string columns and small-cardinality ints as
                # categorical — matches the library's _infer_type heuristic.
                # Cardinality is counted on the universe too, so a filter that
                # narrows an int column can't flip its track from box to
                # categorical halfway through a session.
                universe = anno_universes.get(col)
                distinct = len(universe) if universe is not None else int(series.nunique())
                is_string = series.dtype.kind in ("U", "S", "O")
                is_small_int = series.dtype.kind == "i" and distinct <= 10
                if is_string or is_small_int:
                    values = (
                        universe
                        if universe is not None
                        else [v for v in series.dropna().unique() if v not in ("", None)]
                    )
                    # Rank by frequency (unfiltered when known, so a filter cannot
                    # reshuffle the slots): the commonest categories take the first
                    # slots, ties by name.
                    counts = dict(
                        (unfiltered_counts or {}).get(col)
                        or pdf[col].dropna().astype(str).value_counts().to_dict()
                    )
                    cats = rank_by_frequency({str(v): int(counts.get(str(v), 0)) for v in values})
                    pins = pins_for_column(category_colors, col)
                    # Past the free slots a legend of near-identical greys says
                    # nothing: fold the tail into one "Other" before the library
                    # builds the track, so the strip and legend show the same set.
                    free_palette = [c for c in _ANNOTATION_PALETTE if c.lower() not in tile_held]
                    slots = min(_UPSET_MAX_FREE_CATEGORIES, len(free_palette))
                    cats, folded = _fold_tail_categories(cats, pins, slots)
                    if folded:
                        pdf[col] = pdf[col].map(
                            lambda v, _f=folded: "Other" if v is not None and str(v) in _f else v
                        )
                    # Pin the track type instead of leaving it to the library.
                    # Left out, the type is re-inferred by the library's own
                    # `_infer_type` — a second heuristic, run on the FILTERED
                    # frame, where the test above ran on the universe. The two
                    # can disagree (an int column with 12 distinct values in the
                    # universe reads as numeric here, but filtered down to 5 the
                    # library calls it categorical and mints its own palette
                    # from UPSET_PALETTE, ignoring the map below). Pinning it
                    # makes the branch that computes `colors` and the branch
                    # that consumes them agree by construction, so the track
                    # can't change shape or palette as filters narrow the data.
                    spec["type"] = "categorical"
                    spec["colors"] = palettes.assign_colors(
                        cats,
                        pinned=pins,
                        palette=free_palette or [palettes.semantic("other")],
                        ranked=True,
                    )
                annotations_spec[col] = spec
        else:
            # Empty, never None: `from_dataframe` reads None as "auto-detect",
            # which turns EVERY non-set column into an annotation track. On a
            # consensus peak table that means a categorical track keyed on
            # `peak_id` — one category per row — and the task walks into its
            # own soft time limit (measured: 0.2s against 69s on a 20k-row
            # frame, and it degrades worse than linearly from there).
            annotations_spec = {}

        upset = UpSetPlot.from_dataframe(
            pdf,
            set_columns=list(set_columns) if set_columns else None,
            annotations=annotations_spec,
            **kwargs,
        )
    else:
        upset = UpSetPlot(pdf, **kwargs)
    # Same ndarray-safety dance as compute_complex_heatmap: round-trip
    # through plotly.io.to_json so numpy arrays serialise for the Celery
    # JSON result backend.
    import json as _json

    import plotly.io as _pio

    fig_dict = _json.loads(_pio.to_json(upset.to_plotly()))
    compute_ms = int((time.monotonic() - compute_started) * 1000)
    logger.info("compute_upset: built figure in %dms", compute_ms)

    return {
        "figure": fig_dict,
        "row_count": len(pdf),
        "set_count": len(set_columns) if set_columns else None,
        "compute_ms": compute_ms,
    }


@celery_app.task(
    name="depictio.advanced_viz.compute_upset",
    soft_time_limit=300,
    time_limit=600,
)
def compute_upset(payload: dict) -> dict:
    """Build an UpSet plot figure server-side via plotly-upset.

    Input payload:
        {
          "wf_id": str, "dc_id": str,
          "set_columns": [str] | null,
          "set_columns_pattern": str | null,
          "sort_by": "cardinality" | "degree" | "degree-cardinality" | "input",
          "sort_order": "descending" | "ascending",
          "min_size": int, "max_degree": int | null,
          "show_set_sizes": bool,
          "color_intersections_by": "none" | "set" | "degree",
          "filter_metadata": [...],
        }
    """
    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    wf_id = payload.get("wf_id")
    dc_id = payload.get("dc_id")
    set_columns = payload.get("set_columns")
    set_columns_pattern = payload.get("set_columns_pattern") or None
    sort_by = str(payload.get("sort_by") or "cardinality")
    sort_order = str(payload.get("sort_order") or "descending")
    min_size = int(payload.get("min_size", 1))
    max_degree = payload.get("max_degree")
    show_set_sizes = bool(payload.get("show_set_sizes", True))
    show_values = bool(payload.get("show_values", False))
    color_intersections_by = payload.get("color_intersections_by") or "none"
    # Optional per-set colour map ({set_name: hex}). Forwarded to UpSetPlot
    # so set-size bars + matrix dots + intersection bars (when
    # color_intersections_by="set") use project-specific palettes — e.g.
    # nf-core/ampliseq habitats: Riverwater #377EB8 / Groundwater #4DAF4A /
    # Sediment #E41A1C / Soil #FF7F00.
    set_colors = payload.get("set_colors") or None
    # Extra annotation tracks (per-intersection summaries). User-selected
    # non-set columns from the DC schema; library auto-detects numeric vs
    # categorical and renders a track per column above the intersection bars.
    annotation_cols = payload.get("annotation_cols") or []
    filter_metadata = payload.get("filter_metadata") or []

    if not wf_id or not dc_id:
        raise ValueError("compute_upset: wf_id and dc_id are required")

    dt_doc = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
    if not dt_doc or not dt_doc.get("delta_table_location"):
        raise ValueError("compute_upset: DC has no materialised Delta table")
    init_data = {
        str(dc_id): {
            "delta_location": dt_doc["delta_table_location"],
            "dc_type": "table",
            "size_bytes": 0,
        }
    }

    started = time.monotonic()
    df = load_deltatable_lite(
        workflow_id=ObjectId(str(wf_id)),
        data_collection_id=str(dc_id),
        metadata=filter_metadata or None,
        init_data=init_data,
    )
    load_ms = int((time.monotonic() - started) * 1000)
    logger.info("compute_upset: loaded %d rows in %dms", df.height, load_ms)

    # Wide-matrix set subsetting: the sets are MATRIX COLUMNS, not rows. The
    # grouping values the recipe pivoted on (habitat / locality / treatment —
    # whatever the project's GROUP_COL is) became column NAMES here, so a
    # filter on that column cannot filter rows: the DC has no such column and
    # `load_deltatable_lite` skipped it. Mirror it as a COLUMN filter instead,
    # by intersecting the set columns with the filter's values.
    #
    # Matched by VALUE, not by column name. Nothing in this payload names the
    # recipe's grouping column, and hardcoding one ("habitat") only ever
    # worked for the seed. A filter whose values ARE set names is that filter,
    # whatever it is called; any other filter has an empty intersection and is
    # left alone.
    #
    # `candidate_sets` falls back to the frame's own binary columns because
    # `set_columns` is usually null (the library auto-detects). Gating the
    # narrowing on an explicit `set_columns` made it a no-op for every
    # dashboard that didn't spell the sets out.
    #
    # A pattern names the sets without knowing the run's samples. It resolves
    # first, so a filter over set names narrows the columns the pattern matched.
    set_columns = _resolve_upset_set_columns(df, set_columns, set_columns_pattern)
    candidate_sets = list(set_columns) if set_columns else _detect_upset_set_columns(df)
    set_columns = _narrow_wide_matrix_columns(candidate_sets, filter_metadata) or set_columns

    # Unfiltered distinct values per annotation column, read straight off the
    # Delta table: keyed on the filtered frame instead, a sidebar filter down to
    # one category re-derives a one-entry palette and that category jumps to the
    # palette's first colour.
    unfiltered_universes: dict[str, list] = {}
    unfiltered_counts: dict[str, dict[str, int]] = {}
    if annotation_cols:
        try:
            import polars as pl

            from depictio.api.v1.s3 import polars_s3_config

            unfiltered_lazy = pl.scan_delta(
                dt_doc["delta_table_location"], storage_options=polars_s3_config
            )
            for col in annotation_cols:
                tally = unfiltered_lazy.group_by(col).agg(pl.len().alias("_n")).collect().rows()
                unfiltered_universes[col] = [v for v, _ in tally if v not in ("", None)]
                unfiltered_counts[col] = {str(v): int(n) for v, n in tally if v not in ("", None)}
        except Exception as exc:  # pragma: no cover - logged + falls back
            logger.warning(
                "compute_upset: unique-value lookup for annotations failed (%s); "
                "colours may shift under filtering",
                exc,
            )
            unfiltered_universes = {}
            unfiltered_counts = {}

    return {
        **_upset_result_from_frame(
            df,
            unfiltered_universes=unfiltered_universes,
            unfiltered_counts=unfiltered_counts,
            category_colors=payload.get("category_colors"),
            set_columns=set_columns,
            sort_by=sort_by,
            sort_order=sort_order,
            min_size=min_size,
            max_degree=max_degree,
            show_set_sizes=show_set_sizes,
            show_values=show_values,
            color_intersections_by=color_intersections_by,
            set_colors=set_colors,
            annotation_cols=annotation_cols,
        ),
        "load_ms": load_ms,
    }


# Rows per sample track above which a coverage track is binned server-side. A
# track is at most a few thousand pixels wide, so a denser series adds transfer
# and Plotly layout time (one SVG path per bar for rect marks) and nothing a
# reader can see. The renderer sends its own budget; this is the fallback.
COVERAGE_MAX_BINS_PER_TRACK = 4_000


def _bin_coverage_frame(
    df,
    *,
    chromosome_col: str,
    position_col: str,
    value_col: str,
    end_col: str | None,
    sample_col: str | None,
    category_col: str | None,
    max_bins: int,
):
    """Reduce each sample track to at most about ``max_bins`` bins.

    Returns ``(frame, bin_width)``; ``bin_width`` is ``None`` when the frame
    was already within budget and is returned untouched.

    One bin width serves every chromosome, sized so the summed span of the
    chromosomes in the frame splits into ``max_bins`` bins, so a narrow region
    keeps base-level detail and a whole genome gets one bin per few pixels.
    Per bin: the first position, the last end, the mean value (the zoom-level
    summary bigWig uses) and the first category. Bins with no row stay absent,
    so sparse intervals (peaks) stay sparse.
    """
    import math

    import polars as pl

    if max_bins <= 0 or df.height == 0:
        return df, None
    track_keys = [sample_col] if sample_col else []
    per_track = (
        int(df.group_by(track_keys).len().get_column("len").max()) if track_keys else df.height
    )
    if per_track <= max_bins:
        return df, None

    stop_col = end_col or position_col
    spans = df.group_by(chromosome_col).agg(
        pl.col(position_col).min().alias("__lo"), pl.col(stop_col).max().alias("__hi")
    )
    total_span = 0
    for lo, hi in spans.select("__lo", "__hi").iter_rows():
        if lo is None or hi is None:
            continue
        total_span += max(1, int(hi) - int(lo))
    bin_width = max(1, math.ceil(total_span / max_bins))

    keys = [*track_keys, chromosome_col, "__bin"]
    aggs = [
        pl.col(position_col).min(),
        pl.col(value_col).cast(pl.Float64).mean(),
    ]
    taken = {*keys, position_col, value_col}
    if end_col and end_col not in taken:
        aggs.append(pl.col(end_col).max())
        taken.add(end_col)
    if category_col and category_col not in taken:
        aggs.append(pl.col(category_col).first())

    binned = (
        df.join(spans.select(chromosome_col, "__lo"), on=chromosome_col, how="left")
        .with_columns(((pl.col(position_col) - pl.col("__lo")) // bin_width).alias("__bin"))
        .group_by(keys)
        .agg(aggs)
        .sort([*track_keys, chromosome_col, position_col])
        .drop("__bin")
    )
    return binned, bin_width


@celery_app.task(
    name="depictio.advanced_viz.compute_coverage_track",
    soft_time_limit=180,
    time_limit=300,
)
def compute_coverage_track(payload: dict) -> dict:
    """Aggregate coverage values along a coordinate axis.

    Input payload:
        {
          "wf_id": str, "dc_id": str,
          "chromosome_col": str, "position_col": str, "value_col": str,
          "end_col": str | null,
          "sample_col": str | null, "category_col": str | null,
          "chromosomes_filter": [str] | null,
          "samples_filter": [str] | null,
          "smoothing_window": int (0 disables),
          "max_rows": int | null,
          "max_bins_per_track": int | null (0 disables binning),
          "filter_metadata": [...],
        }

    Returns column-oriented arrays plus summary stats. The renderer builds
    the Plotly figure client-side so settings like y-scale / colour-by
    don't round-trip.
    """
    import polars as pl

    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    wf_id = payload.get("wf_id")
    dc_id = payload.get("dc_id")
    chromosome_col = payload.get("chromosome_col")
    position_col = payload.get("position_col")
    value_col = payload.get("value_col")
    end_col = payload.get("end_col")
    sample_col = payload.get("sample_col")
    category_col = payload.get("category_col")
    chromosomes_filter = payload.get("chromosomes_filter")
    samples_filter = payload.get("samples_filter")
    # Mirror the Pydantic CoverageTrackConfig bounds (0..200). The Celery task
    # is reachable from any caller — not just the validated React payload — so
    # clamp defensively rather than trust the input.
    smoothing_window = max(0, min(200, int(payload.get("smoothing_window") or 0)))
    max_rows = int(payload.get("max_rows") or 200_000)
    raw_bins = payload.get("max_bins_per_track")
    max_bins = COVERAGE_MAX_BINS_PER_TRACK if raw_bins is None else max(0, int(raw_bins))
    filter_metadata = payload.get("filter_metadata") or []

    if not wf_id or not dc_id:
        raise ValueError("compute_coverage_track: wf_id and dc_id are required")
    if not (chromosome_col and position_col and value_col):
        raise ValueError(
            "compute_coverage_track: chromosome_col, position_col, value_col are required"
        )

    dt_doc = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
    if not dt_doc or not dt_doc.get("delta_table_location"):
        raise ValueError("compute_coverage_track: DC has no materialised Delta table")
    init_data = {
        str(dc_id): {
            "delta_location": dt_doc["delta_table_location"],
            "dc_type": "table",
            "size_bytes": 0,
        }
    }

    project_cols = [
        c for c in (chromosome_col, position_col, value_col, end_col, sample_col, category_col) if c
    ]

    started = time.monotonic()
    df = load_deltatable_lite(
        workflow_id=ObjectId(str(wf_id)),
        data_collection_id=str(dc_id),
        metadata=filter_metadata or None,
        select_columns=project_cols,
        init_data=init_data,
    )
    load_ms = int((time.monotonic() - started) * 1000)
    logger.info("compute_coverage_track: loaded %d rows in %dms", df.height, load_ms)

    compute_started = time.monotonic()

    # Per-setting filtering happens after the global filter_metadata pass.
    if chromosomes_filter:
        df = df.filter(pl.col(chromosome_col).is_in(chromosomes_filter))
    if samples_filter and sample_col:
        df = df.filter(pl.col(sample_col).is_in(samples_filter))

    # Universe summaries are computed from the post-filter frame so the UI
    # MultiSelects reflect what's actually showing.
    chromosomes = sorted(df.get_column(chromosome_col).unique().to_list()) if df.height else []
    samples: list[str] = (
        sorted(df.get_column(sample_col).unique().to_list()) if sample_col and df.height else []
    )

    sort_keys = (
        [sample_col, chromosome_col, position_col] if sample_col else [chromosome_col, position_col]
    )
    df = df.sort(sort_keys)

    if smoothing_window > 1:
        group_keys = [chromosome_col, sample_col] if sample_col else [chromosome_col]
        df = df.with_columns(
            pl.col(value_col)
            .rolling_mean(window_size=smoothing_window, min_periods=1)
            .over(group_keys)
            .alias(value_col)
        )

    # Bin to the pixel budget before the row cap: binning keeps every region
    # of the track represented, where the cap below drops rows blindly.
    input_rows = int(df.height)
    # Cast the value series to Float64 before reducing so Series.mean()/max()
    # always return float | None, keeping the JSON summary single-typed. Read
    # before binning, so the summary max is a real value and not a bin mean.
    if df.height:
        values_f64 = df.get_column(value_col).cast(pl.Float64)
        mean_value = values_f64.mean()
        max_value = values_f64.max()
    else:
        mean_value = None
        max_value = None
    df, bin_width = _bin_coverage_frame(
        df,
        chromosome_col=chromosome_col,
        position_col=position_col,
        value_col=value_col,
        end_col=end_col,
        sample_col=sample_col,
        category_col=category_col,
        max_bins=max_bins,
    )

    if df.height > max_rows:
        # Last-ditch decimation for runaway DCs — pick every Nth row inside
        # each (sample, chrom) group so each track stays continuous.
        keep_every = max(1, df.height // max_rows)
        df = df.with_row_index("__row").filter(pl.col("__row") % keep_every == 0).drop("__row")

    rows: dict[str, list] = {}
    for col in (chromosome_col, position_col, value_col, end_col, sample_col, category_col):
        if col and col not in rows:
            rows[col] = df.get_column(col).to_list()

    summary = {
        "row_count": int(df.height),
        "chromosomes": chromosomes,
        "samples": samples,
        "n_samples": len(samples),
        "mean_value": mean_value,
        "max_value": max_value,
        # Set when the track was binned: the bin width in bp and the rows it
        # was binned from, so the renderer can say the track is a summary.
        "bin_width": bin_width,
        "input_rows": input_rows,
    }
    compute_ms = int((time.monotonic() - compute_started) * 1000)
    logger.info(
        "compute_coverage_track: %d rows / %d samples / %d chroms in %dms",
        df.height,
        len(samples),
        len(chromosomes),
        compute_ms,
    )

    return {
        "rows": rows,
        "columns": {
            "chromosome": chromosome_col,
            "position": position_col,
            "value": value_col,
            "end": end_col,
            "sample": sample_col,
            "category": category_col,
        },
        "summary": summary,
        "row_count": int(df.height),
        "load_ms": load_ms,
        "compute_ms": compute_ms,
    }


# The renderer's node padding as a fraction of the plot height, assumed when
# the positions are computed without one: 26px on a plot ~370px tall. Plotly
# scales the nodes to fill the busiest column less its pads, so a stack laid
# out for one pad only fits a plot whose pad is close to it. The live renderer
# re-fits ``y`` once it knows its own height (``fitSankeyNodeY`` in
# packages/depictio-react-core).
SANKEY_PAD_FRACTION = 0.07

# d3-sankey's cap: the pads of the longest column take at most this share of
# the height, whatever ``node.pad`` asks for.
_SANKEY_MAX_PADDED_SPACE = 2 / 3


def _sankey_node_positions(
    node_rows: list[dict],
    n_steps: int,
    sources: list[int],
    targets: list[int],
    values: list[float],
    pad_fraction: float = SANKEY_PAD_FRACTION,
) -> tuple[list[float], list[float]]:
    """Explicit ``node.x`` / ``node.y`` that pin the sort order on the canvas.

    Plotly lays a Sankey out itself and pays no attention to the order of the
    node array, so ordering the nodes alone left ``sort_mode`` without effect.
    Each step gets a column, evenly spaced; within a step the nodes stack top
    to bottom in sort order. ``x`` stays inside (0.001, 0.999): Plotly ignores
    a position of exactly 0. ``arrangement: "snap"`` still lets a reader drag
    them.

    ``y`` is the node's centre, and the stack follows Plotly's own sizing, or
    a pinned column runs off the plot: a node's height is ``value * k`` with
    ``k = min over columns of (1 - (n - 1) * pad) / column total`` (the
    busiest column fills the height less its pads), and Plotly only ever
    pushes an overlapping pinned node *down*. So every column stacks its
    nodes at that height and spreads what is left of the height evenly
    between them: the busiest column then runs exactly from 0 to 1 with
    ``pad_fraction`` between its nodes, the others with at least that.

    Mirrored by ``sankeyNodePositions`` in packages/depictio-static-core/src/
    sankey.ts (fixture parity) and, from the trace alone, by ``fitSankeyNodeY``
    in packages/depictio-react-core.
    """
    n = len(node_rows)
    incoming = [0.0] * n
    outgoing = [0.0] * n
    for s_i, t_i, v in zip(sources, targets, values):
        outgoing[s_i] += v
        incoming[t_i] += v
    node_value = [max(incoming[i], outgoing[i]) for i in range(n)]

    by_step: dict[int, list[int]] = {}
    for i, row in enumerate(node_rows):
        by_step.setdefault(int(row["step_index"]), []).append(i)

    lo, span = 0.001, 0.998
    xs = [0.0] * n
    for step_index, members in by_step.items():
        x = lo + span * step_index / (n_steps - 1) if n_steps > 1 else 0.5
        for i in members:
            xs[i] = x
    ys = _sankey_stack_y(list(by_step.values()), node_value, pad_fraction)
    return xs, ys


def _sankey_stack_y(
    columns: list[list[int]], node_value: list[float], pad_fraction: float
) -> list[float]:
    """Node centres, column by column, for a pad of ``pad_fraction`` of the height."""
    ys = [0.5] * len(node_value)
    longest = max((len(c) for c in columns), default=0)
    pad = pad_fraction
    if longest > 1:
        pad = min(pad, _SANKEY_MAX_PADDED_SPACE / (longest - 1))
    scales = [
        (1.0 - pad * (len(c) - 1)) / total
        for c in columns
        if (total := sum(node_value[i] for i in c)) > 0
    ]
    scale = min(scales) if scales else 0.0
    for members in columns:
        heights = [node_value[i] * scale for i in members]
        count = len(members)
        slack = 1.0 - sum(heights)
        gap = slack / (count - 1) if count > 1 else 0.0
        cursor = 0.0 if count > 1 else slack / 2
        for i, h in zip(members, heights):
            ys[i] = min(0.999, max(0.001, cursor + h / 2))
            cursor += h + gap
    return ys


def _sankey_drop_unlinked(
    node_rows: list[dict],
    sources: list[int],
    targets: list[int],
    values: list[float],
    link_labels: list[str],
) -> tuple[list[dict], list[int], list[int], list[float], list[str]]:
    """Drop the links Plotly drops (value not > 0) and the nodes no link is left on.

    Plotly removes such a node before it reads ``node.x`` / ``node.y``, and
    indexes those arrays by the nodes it kept: one unlinked node (a category
    whose flow sums to 0, a value every link of which ``min_link_value``
    removed) hands every later node the position of the one after it, so a
    pinned column runs off the plot. Without them, the arrays line up.
    """
    keep_links = [k for k, v in enumerate(values) if v > 0]
    linked = sorted({sources[k] for k in keep_links} | {targets[k] for k in keep_links})
    remap = {old: new for new, old in enumerate(linked)}
    return (
        [node_rows[i] for i in linked],
        [remap[sources[k]] for k in keep_links],
        [remap[targets[k]] for k in keep_links],
        [values[k] for k in keep_links],
        [link_labels[k] for k in keep_links],
    )


def _sankey_result_from_frame(
    df,
    *,
    step_cols: list[str],
    value_col: str | None,
    sort_mode: str,
    min_link_value: float,
    step_filters: dict,
    option_cols: list[str] | None = None,
) -> dict:
    """Aggregate an already-loaded frame into a Plotly Sankey and its metadata.

    Split out of :func:`compute_sankey` so the catalog gallery can draw the same
    flow off a bundled fixture. The caller owns loading and its own ``load_ms``.

    ``option_cols`` (default: ``step_cols``) are the columns whose distinct
    values come back as ``step_options``, read before the step filters so a
    picked value never hides the others. They are what the renderer's step
    pickers list, so it needs no capped row fetch of its own.
    """
    import polars as pl

    compute_started = time.monotonic()
    input_rows = int(df.height)

    step_options: dict[str, list[str]] = {}
    for col in option_cols or step_cols:
        if col not in df.columns or col in step_options:
            continue
        values = df.get_column(col).cast(pl.Utf8).fill_null("").unique().to_list()
        step_options[col] = sorted(str(v) for v in values)

    # Per-step filters applied AFTER global filter_metadata.
    for col, allowed in step_filters.items():
        if col in step_cols and allowed:
            df = df.filter(pl.col(col).cast(pl.Utf8).is_in(allowed))
    # Coerce NULL and empty-string categorical values to a literal "(missing)"
    # so they remain visible in the flow — Plotly Sankey can't render NaN node
    # labels. Pure polars expressions; no Python-row UDFs.
    df = df.with_columns(
        [
            pl.when(pl.col(c).cast(pl.Utf8).fill_null("") == "")
            .then(pl.lit("(missing)"))
            .otherwise(pl.col(c).cast(pl.Utf8))
            .alias(c)
            for c in step_cols
        ]
    )

    # Materialise the weight column up-front so polars can aggregate it
    # directly — `pl.lit(1.0).sum()` errors with "cannot aggregate a literal".
    # Drop rows with a null weight before summing so a single bad row can't
    # poison the aggregate into NaN (which would JSON-serialise as null and
    # break Plotly's Sankey value array).
    if value_col:
        df = df.with_columns(pl.col(value_col).cast(pl.Float64).alias("__sk_weight")).filter(
            pl.col("__sk_weight").is_not_null()
        )
    else:
        df = df.with_columns(pl.lit(1.0).alias("__sk_weight"))

    # Build per-adjacent-pair link aggregates: (src_col, src_value, tgt_value,
    # weight). Sankey doesn't care which step a node lives in, but Plotly
    # picks deterministic positions when nodes appear in a single ordered
    # list, so we keep that order below.
    link_frames: list[pl.DataFrame] = []
    for src_col, tgt_col in zip(step_cols[:-1], step_cols[1:]):
        link_frames.append(
            df.group_by([src_col, tgt_col], maintain_order=True)
            .agg(pl.col("__sk_weight").sum().alias("value"))
            .rename({src_col: "source_value", tgt_col: "target_value"})
            .with_columns(
                [pl.lit(src_col).alias("source_col"), pl.lit(tgt_col).alias("target_col")]
            )
        )

    if link_frames:
        links_df = pl.concat(link_frames, how="vertical_relaxed")
    else:
        links_df = pl.DataFrame(
            schema={
                "source_value": pl.Utf8,
                "target_value": pl.Utf8,
                "value": pl.Float64,
                "source_col": pl.Utf8,
                "target_col": pl.Utf8,
            }
        )

    if min_link_value > 0:
        links_df = links_df.filter(pl.col("value") >= min_link_value)

    # Node universe: one node per (step, value) pair, in step order. Sort
    # values within a step by chosen mode; total_flow falls back to
    # alphabetical when there are no links to rank from.
    def _step_values(step_col: str) -> list:
        if sort_mode == "input":
            return df.get_column(step_col).unique(maintain_order=True).to_list()
        if sort_mode == "total_flow" and links_df.height > 0:
            outgoing = (
                links_df.filter(pl.col("source_col") == step_col)
                .group_by("source_value", maintain_order=True)
                .agg(pl.col("value").sum().alias("total"))
                .rename({"source_value": "label"})
            )
            incoming = (
                links_df.filter(pl.col("target_col") == step_col)
                .group_by("target_value", maintain_order=True)
                .agg(pl.col("value").sum().alias("total"))
                .rename({"target_value": "label"})
            )
            totals = (
                pl.concat([outgoing, incoming], how="vertical_relaxed")
                .group_by("label", maintain_order=True)
                .agg(pl.col("total").sum())
                .sort(["total", "label"], descending=[True, False])
            )
            return totals.get_column("label").to_list()
        return sorted(df.get_column(step_col).unique().to_list())

    node_rows: list[dict] = []
    seen: dict[tuple[str, str], int] = {}
    for step_index, step_col in enumerate(step_cols):
        for v in _step_values(step_col):
            key = (step_col, str(v))
            if key in seen:
                continue
            seen[key] = len(node_rows)
            node_rows.append({"label": str(v), "step": step_col, "step_index": step_index})

    # Resolve link source/target to node indices.
    sources: list[int] = []
    targets: list[int] = []
    values: list[float] = []
    link_labels: list[str] = []
    for row in links_df.iter_rows(named=True):
        sk = (row["source_col"], str(row["source_value"]))
        tk = (row["target_col"], str(row["target_value"]))
        if sk not in seen or tk not in seen:
            continue
        sources.append(seen[sk])
        targets.append(seen[tk])
        values.append(float(row["value"]))
        link_labels.append(f"{row['source_value']} → {row['target_value']}")

    node_rows, sources, targets, values, link_labels = _sankey_drop_unlinked(
        node_rows, sources, targets, values, link_labels
    )

    # Plotly ignores the order of the node array, so the sort order is pinned
    # with explicit positions (see `_sankey_node_positions`).
    node_x, node_y = _sankey_node_positions(node_rows, len(step_cols), sources, targets, values)

    # Plotly figure — minimal layout, renderer adds template / dark mode.
    fig_dict = {
        "data": [
            {
                "type": "sankey",
                "arrangement": "snap",
                "node": {
                    "label": [n["label"] for n in node_rows],
                    "x": node_x,
                    "y": node_y,
                    "pad": 14,
                    "thickness": 18,
                },
                "link": {
                    "source": sources,
                    "target": targets,
                    "value": values,
                    "label": link_labels,
                },
            }
        ],
        "layout": {"font": {"size": 12}, "margin": {"l": 8, "r": 8, "t": 24, "b": 8}},
    }

    compute_ms = int((time.monotonic() - compute_started) * 1000)
    total_flow = float(sum(values)) if values else 0.0
    logger.info(
        "compute_sankey: %d nodes / %d links / total flow %.1f in %dms",
        len(node_rows),
        len(values),
        total_flow,
        compute_ms,
    )

    return {
        "figure": fig_dict,
        "nodes": node_rows,
        "step_cols": step_cols,
        "node_count": len(node_rows),
        "link_count": len(values),
        "total_flow": total_flow,
        "row_count": int(df.height),
        # Rows before the step filters; the flow above aggregates all of them.
        "input_rows": input_rows,
        "step_options": step_options,
        "compute_ms": compute_ms,
    }


@celery_app.task(
    name="depictio.advanced_viz.compute_sankey",
    soft_time_limit=120,
    time_limit=240,
)
def compute_sankey(payload: dict) -> dict:
    """Aggregate flow across N ordered categorical levels into a Plotly Sankey.

    Input payload:
        {
          "wf_id": str, "dc_id": str,
          "step_cols": [str] (≥2),
          "value_col": str | null  (null → row count),
          "sort_mode": "alphabetical" | "total_flow" | "input",
          "min_link_value": float,
          "step_filters": {col: [value, ...]} | null,
          "option_cols": [str] | null  (columns to list distinct values for),
          "filter_metadata": [...],
        }

    Every row of the filtered frame is aggregated into the flow: there is no
    row cap here. Returns a Plotly figure JSON ready for react-plotly.js plus node/link
    metadata so the renderer can recolour client-side without re-dispatching.
    """

    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    wf_id = payload.get("wf_id")
    dc_id = payload.get("dc_id")
    step_cols = list(payload.get("step_cols") or [])
    value_col = payload.get("value_col")
    sort_mode = str(payload.get("sort_mode") or "total_flow")
    min_link_value = max(0.0, float(payload.get("min_link_value") or 0.0))
    step_filters = payload.get("step_filters") or {}
    option_cols = [str(c) for c in (payload.get("option_cols") or []) if c]
    filter_metadata = payload.get("filter_metadata") or []

    if not wf_id or not dc_id:
        raise ValueError("compute_sankey: wf_id and dc_id are required")
    if len(step_cols) < 2:
        raise ValueError("compute_sankey: step_cols must have ≥2 columns")
    if len(set(step_cols)) != len(step_cols):
        # Duplicate step columns would land in group_by(...).rename({col: ..., col: ...})
        # where the dict literal silently drops one key and polars then raises on
        # ambiguous output names. Reject up front with a clearer message.
        raise ValueError("compute_sankey: step_cols must not contain duplicates")

    dt_doc = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
    if not dt_doc or not dt_doc.get("delta_table_location"):
        raise ValueError("compute_sankey: DC has no materialised Delta table")
    init_data = {
        str(dc_id): {
            "delta_location": dt_doc["delta_table_location"],
            "dc_type": "table",
            "size_bytes": 0,
        }
    }

    project_cols = list(dict.fromkeys([*step_cols, *option_cols]))
    if value_col and value_col not in project_cols:
        project_cols.append(value_col)

    started = time.monotonic()
    df = load_deltatable_lite(
        workflow_id=ObjectId(str(wf_id)),
        data_collection_id=str(dc_id),
        metadata=filter_metadata or None,
        select_columns=project_cols,
        init_data=init_data,
    )
    load_ms = int((time.monotonic() - started) * 1000)
    logger.info("compute_sankey: loaded %d rows in %dms", df.height, load_ms)

    return {
        **_sankey_result_from_frame(
            df,
            step_cols=step_cols,
            value_col=value_col,
            sort_mode=sort_mode,
            min_link_value=min_link_value,
            step_filters=step_filters,
            option_cols=option_cols or None,
        ),
        "load_ms": load_ms,
    }


def _given(payload: dict, key: str, default: float | int) -> float | int:
    """A value the caller sent, or the service default when the key is absent.

    ``payload.get(key) or default`` would turn an explicit 0 (no fold-change
    threshold, no labels) into the fallback; only a missing or null key does.
    """
    value = payload.get(key)
    return default if value is None else value


@celery_app.task(
    name="depictio.advanced_viz.compute_group_compare",
    soft_time_limit=300,
    time_limit=600,
)
def compute_group_compare(payload: dict) -> dict:
    """Test every feature of a wide matrix between two groups of its rows.

    Input payload:
        {
          "wf_id": str, "dc_id": str,
          "index_col": str,
          "group_a": {"label": str, "column": str, "values": [str]},
          "group_b": {"label": str, "column": str, "values": [str]},
          "test": "wilcoxon" | "t_test",
          "log_transform": bool,
          "max_features": int,
          "min_observations": int,
          "fdr_threshold": float,
          "log2fc_threshold": float,
          "top_n_labels": int,
          "filter_metadata": [...],
        }

    The whole frame is loaded rather than a column projection: the features
    are inferred from the schema, the way ``complex_heatmap`` infers its
    matrix, so there is no column list to push down. ``filter_metadata`` is
    applied exactly as the ``/data`` endpoint applies it, which is what makes
    the comparison respect the dashboard's filters.

    Returns the ranked per-feature rows plus the group sizes; the volcano and
    the marker table are both drawn client-side from them.
    """
    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import load_deltatable_lite
    from depictio.api.v1.services.group_compare import group_compare_from_frame

    wf_id = payload.get("wf_id")
    dc_id = payload.get("dc_id")
    group_a = payload.get("group_a") or {}
    group_b = payload.get("group_b") or {}
    filter_metadata = payload.get("filter_metadata") or []

    if not wf_id or not dc_id:
        raise ValueError("compute_group_compare: wf_id and dc_id are required")
    if not group_a or not group_b:
        raise ValueError("compute_group_compare: two groups are required")

    dt_doc = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
    if not dt_doc or not dt_doc.get("delta_table_location"):
        raise ValueError("compute_group_compare: DC has no materialised Delta table")
    init_data = {
        str(dc_id): {
            "delta_location": dt_doc["delta_table_location"],
            "dc_type": "table",
            "size_bytes": 0,
        }
    }

    started = time.monotonic()
    df = load_deltatable_lite(
        workflow_id=ObjectId(str(wf_id)),
        data_collection_id=str(dc_id),
        metadata=filter_metadata or None,
        init_data=init_data,
    )
    load_ms = int((time.monotonic() - started) * 1000)
    logger.info("compute_group_compare: loaded %d rows in %dms", df.height, load_ms)

    return {
        **group_compare_from_frame(
            df,
            index_col=str(payload.get("index_col") or "index"),
            group_a=group_a,
            group_b=group_b,
            test=str(payload.get("test") or "wilcoxon"),
            log_transform=bool(payload.get("log_transform", True)),
            max_features=int(_given(payload, "max_features", 2000)),
            min_observations=int(_given(payload, "min_observations", 3)),
            fdr_threshold=float(_given(payload, "fdr_threshold", 0.05)),
            log2fc_threshold=float(_given(payload, "log2fc_threshold", 1.0)),
            top_n_labels=int(_given(payload, "top_n_labels", 20)),
        ),
        "load_ms": load_ms,
    }


@celery_app.task(
    name="depictio.advanced_viz.compute_contact_map",
    soft_time_limit=180,
    time_limit=300,
)
def compute_contact_map(payload: dict) -> dict:
    """One region of a Hi-C matrix at one resolution.

    Input payload:
        {
          "wf_id": str, "dc_id": str,
          "chrom1_col": str, "start1_col": str,
          "chrom2_col": str, "start2_col": str, "count_col": str,
          "end1_col": str | null, "end2_col": str | null,
          "sample_col": str | null, "resolution_col": str | null,
          "chrom": str | null, "start": number | null, "end": number | null,
          "resolution": int | null,   # null = the server picks one
          "pixels": int | null,       # tile width, drives the pick
          "target_bins_per_pixel": number | null,
          "sample": str | null,
          "max_cells": int | null,
          "filter_metadata": [...],
        }

    The resolution is a partition of the DC (``cooler/contact_matrix.py``
    writes one row set per bin size), so choosing it is a filter, not a
    computation: the cost of a zoomed-out view is paid by reading fewer, wider
    bins rather than by coarsening millions of fine ones after the fact.

    A DC with no resolution column is not multi-resolution. Then this returns
    the requested region of the whole frame, which is what the renderer got
    before the column existed.
    """

    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import load_deltatable_lite
    from depictio.api.v1.services.contact_map import (
        contact_map_window,
        resolve_resolution_column,
    )

    wf_id = payload.get("wf_id")
    dc_id = payload.get("dc_id")
    chrom1_col = payload.get("chrom1_col")
    start1_col = payload.get("start1_col")
    chrom2_col = payload.get("chrom2_col")
    start2_col = payload.get("start2_col")
    count_col = payload.get("count_col")
    end1_col = payload.get("end1_col")
    end2_col = payload.get("end2_col")
    sample_col = payload.get("sample_col")
    filter_metadata = payload.get("filter_metadata") or []

    if not wf_id or not dc_id:
        raise ValueError("compute_contact_map: wf_id and dc_id are required")
    if not (chrom1_col and start1_col and chrom2_col and start2_col and count_col):
        raise ValueError(
            "compute_contact_map: chrom1_col, start1_col, chrom2_col, start2_col "
            "and count_col are required"
        )

    dt_doc = deltatables_collection.find_one({"data_collection_id": ObjectId(str(dc_id))})
    if not dt_doc or not dt_doc.get("delta_table_location"):
        raise ValueError("compute_contact_map: DC has no materialised Delta table")
    init_data = {
        str(dc_id): {
            "delta_location": dt_doc["delta_table_location"],
            "dc_type": "table",
            "size_bytes": 0,
        }
    }

    # Whether this DC is multi-resolution is a property of the table, not of
    # the dashboard: ask the scan rather than trust the component config, so a
    # YAML written before the column existed still zooms.
    resolution_col: str | None = None
    try:
        from depictio.api.v1.deltatables_utils import _create_delta_scan

        scan = _create_delta_scan(dt_doc["delta_table_location"], "table")
        resolution_col = resolve_resolution_column(
            list(scan.collect_schema().names()), payload.get("resolution_col")
        )
    except Exception as exc:  # pragma: no cover - introspection is best effort
        logger.warning("compute_contact_map: schema introspection failed: %s", exc)

    project_cols = [
        c
        for c in (
            chrom1_col,
            start1_col,
            end1_col,
            chrom2_col,
            start2_col,
            end2_col,
            count_col,
            sample_col,
            resolution_col,
        )
        if c
    ]

    started = time.monotonic()
    df = load_deltatable_lite(
        workflow_id=ObjectId(str(wf_id)),
        data_collection_id=str(dc_id),
        metadata=filter_metadata or None,
        select_columns=list(dict.fromkeys(project_cols)),
        init_data=init_data,
    )
    load_ms = int((time.monotonic() - started) * 1000)

    # Everything after the load is a pure function of the loaded frame, shared
    # with the serverless bundle's in-browser port (static-core contactMap.ts,
    # pinned against it by fixtures/contact-map-expected.json).
    out = contact_map_window(df, payload, resolution_col)
    logger.info(
        "compute_contact_map: %d cells, resolution=%s, chrom=%s in %dms (load %dms)",
        out["row_count"],
        out["summary"]["resolution"],
        payload.get("chrom") or None,
        out["compute_ms"],
        load_ms,
    )
    return {**out, "load_ms": load_ms}


# A step in any of these statuses will never change again on its own, so the
# finalizer can close the run around it and a dependent DC can stop waiting on
# it: "skipped" joined "success"/"failed" once an optional pre-flight miss
# started seeding steps that way (see ``_dispatch_refresh_tasks``).
_TERMINAL_STEP_STATUSES = frozenset({"success", "failed", "skipped"})

# How long a dependent DC's task waits between checks on its dc_ref(s), and how
# many times before it gives up: 180 * 10s = 30 minutes, the same order of
# magnitude as this task's own ``soft_time_limit`` below.
_DEPENDENCY_WAIT_SECONDS = 10
_DEPENDENCY_MAX_WAITS = 180


def _leader_scanned(steps: list[dict], scan_leader: str, dc_id: str) -> bool:
    """Whether the step of ``scan_leader`` records the scan of collection ``dc_id``."""
    leader = next((s for s in steps if s.get("name") == scan_leader), {})
    return dc_id in (leader.get("scans") or {})


def _unfinished_dependencies(steps: list[dict], depends_on: list[str]) -> list[str]:
    """The names in ``depends_on`` whose step hasn't reached a terminal status.

    A name in ``depends_on`` with no step in ``steps`` at all (pruned at
    resolution, or simply not part of this run) is not waited for: only a
    step actually seeded here can ever go terminal.
    """
    by_name = {s.get("name"): s.get("status") for s in steps}
    return [
        dep for dep in depends_on if dep in by_name and by_name[dep] not in _TERMINAL_STEP_STATUSES
    ]


def _finalize_manifest_refresh_run(run_id: str) -> None:
    """Close the run once every seeded step is terminal. Idempotent:
    concurrent finalizers both compute the same $set."""
    from depictio.api.v1.monitoring import store

    doc = store.get_ingestion_run(run_id)
    if not doc or doc.get("status") != "running":
        return
    steps = doc.get("steps") or []
    if not steps or any(s.get("status") not in _TERMINAL_STEP_STATUSES for s in steps):
        return
    failed = [s for s in steps if s.get("status") == "failed"]
    if not failed:
        status = "success"
    else:
        # A skipped step is a nominal absence, not a failure: it must never
        # make an otherwise-clean run read as "failed", so it drops out of
        # both sides of the "every step failed" comparison.
        non_skipped = [s for s in steps if s.get("status") != "skipped"]
        status = "failed" if non_skipped and len(failed) == len(non_skipped) else "partial"
    store.finish_ingestion_run(
        run_id,
        status=status,
        current_step=None,
        error=(failed[0].get("detail") if failed else None),
    )
    if doc.get("command") == "from_run" and status != "failed":
        _colour_dashboards_after_run(doc)


def _colour_dashboards_after_run(run: dict) -> None:
    """Give the `auto` category colours of a from_run project's dashboards their values.

    `POST /projects/from_run` imports the dashboards before any table exists,
    so a column marked `auto` (the habitat of ampliseq) had nothing to read and
    was stored uncoloured. The data is there now. Best effort, never raised: the
    run is already closed, and a dashboard without colours still renders.
    """
    try:
        from depictio.api.v1.db import users_collection
        from depictio.api.v1.endpoints.dashboards_endpoints.routes import (
            colour_template_dashboards,
        )
        from depictio.models.models.users import UserBase

        user_doc = users_collection.find_one({"_id": ObjectId(str(run.get("user_id")))}) or {}
        user = UserBase(
            id=ObjectId(str(run["user_id"])),
            email=user_doc.get("email") or run.get("email") or "",
            is_admin=bool(user_doc.get("is_admin", False)),
        )
        coloured = colour_template_dashboards(run["project_id"], user)
        if coloured:
            logger.info(f"from_run {run.get('run_id')}: coloured {coloured} dashboard(s)")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"from_run {run.get('run_id')}: colouring the dashboards failed: {exc}")


@celery_app.task(
    bind=True,
    name="depictio.manifest.refresh_dc",
    soft_time_limit=1800,
    time_limit=2100,
    max_retries=_DEPENDENCY_MAX_WAITS,
)
def manifest_refresh_dc_task(self, payload: dict) -> dict:
    """Re-ingest one data collection: the async unit of a refresh.

    Despite the task and command names, any refreshable scan mode lands here
    (see ``_refreshable_dc_index``), not only manifest mode.

    Input shape (built by ``_refresh_manifest_in_project`` / ``_dispatch_refresh_tasks``):
        {
          "run_id":     ingestion-run id (steps pre-seeded, one per DC tag),
          "project_id", "wf_index", "dc_id", "dc_tag",
          "sync_files": bool (read every file again; otherwise only what moved),
          "user": {"id", "email", "is_admin"},
          "depends_on": [dc_tag, ...] (optional; recipe DCs, see
                         ``manifest_ingest._recipe_dependencies``, and scan
                         followers),
          "scan_dc_ids": [dc_id, ...] (optional; the scan leader of the DCs
                         of a workflow that register its runs, see
                         ``manifest_ingest._scan_leaders``),
          "scan_leader": dc_tag (optional; a DC another task scans for,
                         which it waits for and then only processes),
        }

    A scan leader records the outcome of each scan it runs on its own step,
    under ``scans`` (``{dc_id: None, or the failure message}``), apart from
    its processing outcome, which is the step's status. A follower is failed
    by its own entry there only: a leader whose processing failed after its
    scans succeeded leaves its followers to be processed.

    The project document is re-read here (nothing rich crosses the broker) and
    is never written: refresh has no scan-config changes to persist or revert,
    which is what makes per-DC parallelism safe.

    An ingestion failure is never retried: every failure, an S3 read the
    configuration refuses included, is written as the DC's failed step and
    ends the task. A refusal would only be refused again.

    ``depends_on`` is checked before the step is even marked "running", and
    outside the ``try/except`` below: ``self.retry()`` raises Celery's own
    ``Retry`` exception to unwind out of this call, and a blanket
    ``except Exception`` would catch that as if it were an ingestion failure.
    An unfinished dependency reschedules this same task after a short wait
    rather than occupying a worker slot for up to 30 minutes; giving up after
    ``_DEPENDENCY_MAX_WAITS`` retries fails the step by name instead of
    retrying forever against a dependency that will never finish.
    """
    from depictio.api.v1.db import projects_collection
    from depictio.api.v1.endpoints.projects_endpoints.manifest_ingest import (
        _run_dc_ingest,
        last_ingested_signature,
    )
    from depictio.api.v1.endpoints.projects_endpoints.storage_config import (
        ProjectStorageUnusable,
        project_storage_for,
    )
    from depictio.api.v1.monitoring import store
    from depictio.models.models.users import UserBase
    from depictio.models.s3_access import S3AccessError

    run_id = payload["run_id"]
    tag = payload["dc_tag"]
    # A scan leader's scan outcomes, kept on every write of its step.
    scans: dict[str, str | None] = {}
    # What the collection was built from, recorded on success so the next
    # refresh can leave it alone if nothing moved (see ``_run_dc_ingest``).
    outcome: dict = {}

    def _step(status: str, detail: str | None = None) -> dict:
        step: dict = {"name": tag, "status": status, "detail": detail}
        if scans:
            step["scans"] = dict(scans)
        if status == "success" and outcome.get("inputs_signature"):
            step["inputs_signature"] = outcome["inputs_signature"]
        return step

    def _close_step(ok: bool, message: str | None) -> dict:
        """Write this DC's terminal step, close the run if it was the last one,
        and answer the task's result."""
        store.set_ingestion_step(
            run_id, step=_step("success" if ok else "failed", message), current_step=None
        )
        _finalize_manifest_refresh_run(run_id)
        return {"tag": tag, "ok": ok, "message": message}

    def _record_scan(dc_id: str, error: str | None) -> None:
        """Write one scan outcome as soon as it is known, before any processing."""
        scans[dc_id] = error
        store.set_ingestion_step(run_id, step=_step("running"), current_step=tag)

    depends_on = payload.get("depends_on") or []
    scan_leader = payload.get("scan_leader")
    if depends_on:
        doc = store.get_ingestion_run(run_id) or {}
        steps = doc.get("steps") or []
        waiting_on = depends_on
        if scan_leader and _leader_scanned(steps, scan_leader, payload["dc_id"]):
            # The leader is depended on for its scan alone (a run-registering
            # collection reads no other collection's table): once this DC's
            # scan is recorded, its processing does not wait for the leader's
            # own, nor for the leader's scans of the others.
            waiting_on = [dep for dep in depends_on if dep != scan_leader]
        unfinished = _unfinished_dependencies(steps, waiting_on)
        if unfinished:
            names = ", ".join(unfinished)
            if self.request.retries >= _DEPENDENCY_MAX_WAITS:
                return _close_step(False, f"Gave up waiting for {names} to finish.")
            if self.request.retries == 0:
                # Stays "pending": this DC hasn't started, it's queued behind
                # another one, but the detail tells a polling UI why.
                store.set_ingestion_step(
                    run_id,
                    step={"name": tag, "status": "pending", "detail": f"Waiting for {names}."},
                    current_step=None,
                )
            raise self.retry(countdown=_DEPENDENCY_WAIT_SECONDS)

    if scan_leader:
        # The leader's scan registered this DC's files too. If that scan failed
        # there is nothing to process, and saying so beats an empty-table
        # error. Its own processing failing says nothing about this DC.
        doc = store.get_ingestion_run(run_id) or {}
        leader = next((s for s in doc.get("steps") or [] if s.get("name") == scan_leader), {})
        leader_scans = leader.get("scans") or {}
        if payload["dc_id"] in leader_scans:
            scan_error = leader_scans[payload["dc_id"]]
            if scan_error is not None:
                return _close_step(False, f"{scan_error} (scanned by '{scan_leader}')")
        elif leader.get("status") == "failed":
            # Failed before it got to this DC's scan (or before recording it).
            return _close_step(
                False,
                f"Not ingested: the scan of the run folder, done with '{scan_leader}', failed.",
            )
    # Only a run-registering DC carries either key; the others keep the default scan.
    scan_kwargs: dict = {}
    if scan_leader:
        scan_kwargs["scan"] = False
    if payload.get("scan_dc_ids"):
        scan_kwargs["scan_dc_ids"] = list(payload["scan_dc_ids"])
        scan_kwargs["on_scanned"] = _record_scan

    store.set_ingestion_step(run_id, step={"name": tag, "status": "running"}, current_step=tag)
    try:
        project = projects_collection.find_one({"_id": ObjectId(payload["project_id"])})
        if not project:
            raise ValueError("Project no longer exists.")
        workflow_dict = project["workflows"][payload["wf_index"]]
        user = UserBase(
            id=ObjectId(payload["user"]["id"]),
            email=payload["user"]["email"],
            is_admin=bool(payload["user"].get("is_admin", False)),
        )
        sync_files = bool(payload.get("sync_files", False))
        ok, message = _run_dc_ingest(
            workflow_dict,
            payload["dc_id"],
            user,
            sync_files=sync_files,
            # Resolved worker-side so credentials never cross the broker.
            remote_storage_options=project_storage_for(payload["project_id"]),
            previous_signature=(
                None if sync_files else last_ingested_signature(payload["project_id"], tag, run_id)
            ),
            outcome=outcome,
            # The run ledger entry this task belongs to, so what it writes can
            # be joined back to the ingestion that produced it.
            ingestion_run_id=run_id,
            project_id=payload["project_id"],
            trigger="ui",
            **scan_kwargs,
        )
    except ProjectStorageUnusable as exc:
        # The project's stored storage config cannot be used from this worker
        # (secret encrypted with a key this worker does not have, or endpoint
        # no longer allowed). Reading with the instance credentials instead
        # would be silent misbehaviour, so the DC step fails with the reason;
        # the operator context (key path) goes to the worker log only.
        logger.error(f"Manifest refresh for DC '{tag}' cannot use project storage: {exc}")
        ok, message = False, exc.detail
    except S3AccessError as exc:
        # Refused by the configuration or failed at the store: the sanitized
        # detail is the step's message, the code goes to the worker log.
        logger.error(f"Manifest refresh for DC '{tag}' failed on S3 ({exc.code}): {exc.detail}")
        ok, message = False, exc.detail
    except SoftTimeLimitExceeded:
        # Closed while there is time left, rather than cut off by the hard
        # limit with the step still "running".
        logger.error(f"Manifest refresh for DC '{tag}' ran past its time limit.")
        ok, message = False, "Stopped: this collection's refresh ran past its time limit."
    except Exception as exc:  # noqa: BLE001 - any crash is a per-DC failure
        logger.error(f"Manifest refresh task crashed for DC '{tag}': {exc}")
        ok, message = False, str(exc)

    return _close_step(ok, message)


#: Where finished static bundles are parked in S3, one prefix per dashboard.
STATIC_EXPORT_PREFIX = "serverless-exports/"


def static_export_key(dashboard_id: str, built_at: Any, job_id: str) -> str:
    """The S3 key of one export's bundle.

    The job id is part of it: two exports of one dashboard in the same second
    (a double click, or two owners with different options) must not overwrite
    each other's bundle.
    """
    return (
        f"{STATIC_EXPORT_PREFIX}{dashboard_id}/{built_at.strftime('%Y%m%dT%H%M%SZ')}-{job_id}.html"
    )


def prune_static_exports(
    client: Any,
    bucket: str,
    retention_days: int,
    now: Any = None,
) -> int:
    """Delete the bundles under ``serverless-exports/`` older than the retention.

    Run by every export before it builds, so the prefix stays bounded without a
    scheduler; the job documents expire on their own (the ``static_exports``
    TTL index, :func:`core_indexes.ensure_static_exports_ttl`). ``0`` keeps
    everything. Returns how many objects were deleted.
    """
    from datetime import datetime, timedelta, timezone

    if retention_days <= 0:
        return 0
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=retention_days)
    stale: list[dict[str, str]] = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=STATIC_EXPORT_PREFIX):
        for obj in page.get("Contents") or []:
            modified = obj.get("LastModified")
            if modified is not None and modified < cutoff:
                stale.append({"Key": obj["Key"]})
    for start in range(0, len(stale), 1000):  # DeleteObjects takes 1000 keys
        client.delete_objects(
            Bucket=bucket, Delete={"Objects": stale[start : start + 1000], "Quiet": True}
        )
    return len(stale)


@celery_app.task(
    name="depictio.serverless.export_static",
    soft_time_limit=600,
    time_limit=900,
)
def export_static_bundle(payload: dict) -> dict:
    """Build a dashboard's static HTML bundle and park it in S3.

    Producer A writes to a filesystem path, so the bundle is rendered into a
    temp dir and uploaded from there — the worker keeps nothing on disk.

    One bundle carries the dashboard's whole tab family, and the Celery-computed
    advanced_viz kinds are computed in-process while it builds. Both are bounded
    by producer A's own compute budget (DEPICTIO_SERVERLESS_COMPUTE_BUDGET_S /
    _TOTAL_BUDGET_S, defaulting to 120 s per component and 300 s overall) so a
    large family cannot run this task into its 900 s hard limit.

    ProducerAError / ProducerBError are deliberately NOT caught: Celery marks the
    task failed and the poll endpoint surfaces the message. That is the path a
    deployment without the prebuilt static-runtime template takes (see
    ``DEPICTIO_SERVERLESS_TEMPLATE_PATH``).

    Args:
        payload: ``{"job_id", "dashboard_id", "user": {"id", "email", "is_admin",
            "is_anonymous", "is_temporary"?}, "single_tab"?, "python_runtime"?, "state"?}``,
            JSON-serializable throughout. The job id is part of the S3 key.
            ``state`` is the exported analysis state, when the dispatch was
            sent one: the tiles freeze on it and the bundle opens on it.
            ``public`` (a visitor's export, #1480) makes it a public build.

    Returns:
        ``{"s3_key", "bucket", "size_bytes", "built_at", "tab_count"}``.
    """
    import tempfile
    from datetime import datetime, timezone
    from pathlib import Path
    from uuid import uuid4

    # Deferred: producer A pulls in polars / the endpoint bodies, and importing
    # it lazily keeps the module-attribute monkeypatch seam that tests use.
    from depictio.api.v1.s3 import s3_client
    from depictio.serverless import producer_a

    dashboard_id = str(payload["dashboard_id"])
    export_user = producer_a.ExportUser(**payload["user"])
    built_at = datetime.now(timezone.utc)
    key = static_export_key(dashboard_id, built_at, str(payload.get("job_id") or uuid4().hex))

    # Retention: the bundles past their age go before a new one is added.
    try:
        pruned = prune_static_exports(
            s3_client, settings.s3.bucket, settings.performance.static_export_retention_days
        )
        if pruned:
            logger.info("static export retention: pruned %d expired bundle(s)", pruned)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 - a failed prune must not fail the export
        logger.warning(f"static export retention: prune failed: {exc}")

    started = time.monotonic()
    analysis_state = None
    if payload.get("state"):
        from depictio.models.models.analysis_state import AnalysisState

        analysis_state = AnalysisState.model_validate(payload["state"])
    with tempfile.TemporaryDirectory() as tmpdir:
        out = Path(tmpdir) / "bundle.html"
        result = producer_a.export_static(
            dashboard_id,
            out_path=out,
            user=export_user,
            single_tab=bool(payload.get("single_tab", False)),
            python_runtime=str(payload.get("python_runtime") or "off"),
            state=analysis_state,
            # A visitor's export (#1480): no figure source, no email, no Python.
            **({"public": True} if payload.get("public") else {}),
        )
        html_bytes = out.read_bytes()

    s3_client.put_object(
        Bucket=settings.s3.bucket,
        Key=key,
        Body=html_bytes,
        ContentType="text/html; charset=utf-8",
    )
    logger.info(
        "static export built: dashboard=%s tabs=%d components=%d key=%s bytes=%d (%.1fs)",
        dashboard_id,
        len(result.tabs),
        len(result.tier_rows),
        key,
        len(html_bytes),
        time.monotonic() - started,
    )
    return {
        "s3_key": key,
        "bucket": settings.s3.bucket,
        "size_bytes": len(html_bytes),
        "built_at": built_at.isoformat(),
        "tab_count": len(result.tabs),
    }


# The public builds are acknowledged when they end: a worker killed mid-build
# (out of memory, a rollout) hands the task back instead of leaving its copy
# "building" for good. Both builds are idempotent, `public_bundle` gives up
# one that keeps killing its worker, and both time limits stay under the
# Redis broker's visibility timeout (one hour), past which a task still
# running would be delivered twice.
@celery_app.task(
    name="depictio.serverless.build_public_bundle",
    soft_time_limit=600,
    time_limit=900,
    acks_late=True,
    reject_on_worker_lost=True,
)
def build_public_bundle(main_id: str) -> dict:
    """Build the offline bundle a public project's visitors download (#1480).

    Queued by ``public_bundle.schedule`` after a save, an ingestion, or the
    owner turning the download on; never by a visitor. Rebuilds only when the
    family's content key moved, and keeps the bundle served until the new one
    is stored. Same limits as an owner export.
    """
    from depictio.serverless import public_bundle

    return public_bundle.build(str(main_id))


#: A visitor's report waits this long for a free report slot before asking again.
_PUBLIC_REPORT_SLOT_RETRY_S = 60


@celery_app.task(
    bind=True,
    name="depictio.serverless.build_public_report",
    soft_time_limit=600 + 2 * settings.notebook_export.render_timeout_s + 60,
    time_limit=600 + 2 * settings.notebook_export.render_timeout_s + 120,
    max_retries=None,
    acks_late=True,
    reject_on_worker_lost=True,
)
def build_public_report(self, main_id: str) -> dict:
    """Render the report + dashboard file and the PDF of a public project's
    visitors' copy (#1480), once its bundle is built.

    Queued by ``public_bundle.schedule_report``; never by a visitor. It takes
    one of the deployment's report slots (``report_concurrency``), as an
    owner's report does, and waits for one without holding a worker.
    """
    from depictio.api.v1.services.notebook_export import jobs
    from depictio.serverless import public_bundle

    holder = f"public:{main_id}"
    hold_s = 600 + 2 * settings.notebook_export.render_timeout_s + 120
    if not jobs.acquire_slot(
        "report", holder, capacity=settings.notebook_export.report_concurrency, hold_s=hold_s
    ):
        raise self.retry(countdown=_PUBLIC_REPORT_SLOT_RETRY_S)
    try:
        return public_bundle.build_report(str(main_id))
    finally:
        jobs.release_slot("report", holder)


__all__: list[str] = [
    "build_figure_preview",
    "analyze_figure_code",
    "build_multiqc_preview",
    "preview_deltatable",
    "compute_embedding",
    "compute_complex_heatmap",
    "compute_upset",
    "compute_coverage_track",
    "compute_contact_map",
    "compute_sankey",
    "compute_group_compare",
    "manifest_refresh_dc_task",
    "export_static_bundle",
    "build_public_bundle",
    "build_public_report",
]


_EXTRACT_TIME_LIMIT_S = 200


@celery_app.task(
    name="depictio.embed.extract_figure", soft_time_limit=150, time_limit=_EXTRACT_TIME_LIMIT_S
)
def extract_component_figure_task(payload: dict) -> dict:
    """Read a component's Plotly figure off the viewer's embed page (headless).

    ``payload``: ``{dashboard_id, component_id, state, theme, expect, user_id,
    job_id}``, where ``expect`` is ``"image"`` for a renderer that is not
    Plotly (a PNG of the tile comes back instead of a figure). The page is
    loaded as ``user_id``, the user who asked, through a token minted here for
    this one pass and revoked after it: never with the admin's session.
    Returns a ``ComponentFigureResponse``-shaped dict; failures are reported in
    it rather than raised so the poll endpoint can hand the reason to the
    notebook.
    """
    import asyncio

    from beanie import init_beanie
    from celery.exceptions import SoftTimeLimitExceeded
    from pymongo import AsyncMongoClient

    from depictio.api.v1.configs.config import MONGODB_URL, settings
    from depictio.api.v1.services.embed.extract import extract_component_figure
    from depictio.api.v1.services.notebook_export import jobs
    from depictio.api.v1.services.task_tokens import (
        browser_token_payload,
        mint_task_token,
        revoke,
    )
    from depictio.models.models.users import TokenBeanie, UserBeanie

    user_id = str(payload.get("user_id") or "")
    job_id = str(payload.get("job_id") or "")
    if not user_id:
        # A pass queued before passes ran as their requester: there is nobody
        # to run it as, and the admin is not an option.
        return {"status": "error", "figure": None, "reason": "no requester for this extraction"}

    async def run() -> dict:
        client: AsyncMongoClient = AsyncMongoClient(MONGODB_URL)
        token = None
        try:
            await init_beanie(
                database=client[settings.mongodb.db_name],
                document_models=[TokenBeanie, UserBeanie],
            )
            token = await mint_task_token(
                user_id, f"embed-extract-{job_id or 'pass'}", _EXTRACT_TIME_LIMIT_S + 300
            )
            return await extract_component_figure(
                dashboard_id=str(payload.get("dashboard_id")),
                component_id=str(payload.get("component_id")),
                state=dict(payload.get("state") or {}),
                theme=str(payload.get("theme") or "light"),
                expect="image" if payload.get("expect") == "image" else "plotly",
                token_payload=browser_token_payload(token),
            )
        finally:
            try:
                await revoke(token)
            finally:
                await client.close()

    status = "failed"
    try:
        result = asyncio.run(run())
        status = "success" if result.get("status") == "ready" else "failed"
        return result
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        # str(exc) is empty for several Playwright/asyncio exceptions (bare
        # TimeoutError, CancelledError); repr always carries the exception
        # type, so the log line is never silently blank. The notebook gets a
        # sentence: the exception can carry worker paths.
        reason = str(exc) or repr(exc)
        logger.warning(f"embed extract failed for {payload.get('component_id')}: {reason}")
        return {
            "status": "error",
            "figure": None,
            "reason": "the component could not be extracted (the server log has the details)",
        }
    finally:
        if job_id:
            jobs.finish(job_id, status)
