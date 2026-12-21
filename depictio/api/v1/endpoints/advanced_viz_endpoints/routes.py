"""Backend endpoints for the advanced visualisation component family.

Thin endpoints:

* ``POST /advanced_viz/data`` — project a small column subset from a DC,
  apply the dashboard's filter metadata, return rows in a column-oriented
  dict shape the React renderers can consume directly. Heavy filtering /
  scanning re-uses ``load_deltatable_lite``; clustering/dim-reduction is
  handled at ingest by recipes (see depictio/recipes/lib/dimreduction.py),
  not here.

* ``GET /advanced_viz/kinds`` — small metadata payload the React builder
  uses to render the viz-kind picker (label + description + required
  roles), so the TS side never falls out of sync with the Pydantic schema.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass
from typing import Any

from bson import ObjectId
from fastapi import APIRouter, Body, Depends, HTTPException, Response
from fastapi.responses import PlainTextResponse

from depictio.api.v1.endpoints.user_endpoints.routes import (
    get_user_or_anonymous,
    oauth2_scheme_optional,
)
from depictio.models.components.advanced_viz.sampling import SamplingPolicy
from depictio.models.components.advanced_viz.schemas import kind_descriptors
from depictio.models.models.base import PyObjectId

logger = logging.getLogger(__name__)

advanced_viz_endpoint_router = APIRouter()


def _assert_dc_access(data_collection_id: ObjectId, current_user) -> None:
    """Raise 404 unless ``current_user`` may read ``data_collection_id``.

    Mirrors ``deltatables_endpoints._build_permission_pipeline``: a project is
    visible if the caller owns it, is a viewer (explicitly or via ``"*"``), the
    project is public, or the caller is an admin (admins — including the
    anonymous-admin used in single-user mode — skip the membership filter as
    they wouldn't appear in the project's permissions list).

    Uses 404 (not 403) to avoid leaking existence of inaccessible DCs, matching
    the ``GET /deltatables/get/{dc_id}`` convention.
    """
    from depictio.api.v1.db import projects_collection
    from depictio.api.v1.permissions import build_access_query, get_user_group_ids

    is_admin = getattr(current_user, "is_admin", False)
    group_ids = [] if is_admin else get_user_group_ids(current_user.id)
    match_clause: dict = {
        "workflows.data_collections._id": data_collection_id,
        **build_access_query(current_user, "viewer", group_ids),
    }
    if not projects_collection.find_one(match_clause, {"_id": 1}):
        raise HTTPException(
            status_code=404,
            detail="Data collection not found or access denied.",
        )


def _assert_payload_dc_access(payload: dict, current_user) -> None:
    """Viewer-level access gate on the caller-supplied ``payload["dc_id"]``.

    Same contract as ``POST /advanced_viz/data``: the dc id is untrusted, so
    every ``compute_*`` dispatcher checks it before any cache read or task
    dispatch. Raises the same 400 as the dispatchers for missing ids, so it
    can run first without changing error precedence for legitimate callers.
    """
    if not payload.get("wf_id") or not payload.get("dc_id"):
        raise HTTPException(status_code=400, detail="wf_id and dc_id are required")
    try:
        dc_oid = ObjectId(str(payload["dc_id"]))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid dc_id: {exc}")
    _assert_dc_access(dc_oid, current_user)


def _resolve_link_filters_for_dc(
    filters: list[dict],
    wf_id: str,
    target_dc_id: str,
    access_token: str | None,
    component_type: str,
) -> list[dict]:
    """Extend React-supplied filters via DC links, looking up project by wf_id.

    Mirrors ``dashboards_endpoints._resolve_link_filters`` but resolves the
    owning project from the workflow id (advanced-viz endpoints don't receive
    a dashboard id in their payload, so we can't fetch project_id off the
    dashboard doc).
    """
    if not filters or not target_dc_id or not access_token:
        return list(filters)

    from depictio.api.v1.db import projects_collection
    from depictio.api.v1.endpoints.dashboards_endpoints.routes import (
        _resolve_link_filters,
    )

    try:
        wf_oid = ObjectId(str(wf_id))
    except Exception:
        return list(filters)

    project_doc = projects_collection.find_one({"workflows._id": wf_oid}, {"_id": 1})
    if not project_doc:
        return list(filters)

    return _resolve_link_filters(
        filters=filters,
        target_dc_id=str(target_dc_id),
        project_id=project_doc["_id"],
        access_token=access_token,
        component_type=component_type,
    )


def _apply_link_filters_to_payload(
    payload: dict,
    access_token: str | None,
    component_type: str,
) -> None:
    """Mutate ``payload["filter_metadata"]`` in place with link-resolved filters.

    Called by every advanced-viz compute dispatcher *before* the cache key is
    computed so that link-derived filters participate in the cache namespace
    (different filter state ⇒ different cache entry).
    """
    wf_id = payload.get("wf_id")
    dc_id = payload.get("dc_id")
    filters = payload.get("filter_metadata") or []
    if not wf_id or not dc_id or not filters:
        return

    # The heatmap and the UpSet summarise the whole collection: a residue pick
    # made on a protein tile must not narrow them (see ``region_scope``).
    from depictio.api.v1.region_scope import scope_residue_filters

    scoped = scope_residue_filters(filters, component_type)
    if len(scoped) != len(filters):
        filters = scoped
        payload["filter_metadata"] = filters
        if not filters:
            return

    resolved = _resolve_link_filters_for_dc(
        filters=filters,
        wf_id=str(wf_id),
        target_dc_id=str(dc_id),
        access_token=access_token,
        component_type=component_type,
    )
    if resolved is not filters:
        payload["filter_metadata"] = resolved


def _resolve_annotation_join(payload: dict) -> None:
    """Turn ``col_annotation_cols`` into a resolved ``annotation_join`` payload entry.

    The component names columns, not a data collection: the source is whichever
    enabled link *targets* this matrix and whose source DC is declared
    ``metatype: Metadata``. That gate is the whole safety story. An rnaseq
    expression matrix is the target of two links, one from the samplesheet and
    one from a derived per-sample stats table; only the first is metadata, so
    the join resolves without the dashboard naming anything.

    Ambiguity is never guessed. Zero or several surviving candidates leave the
    payload untouched (no strip, a log line saying which), and
    ``annotation_source_dc_tag`` is how a dashboard settles it.

    Resolution runs even when no column has been picked yet, because the
    viz-controls picker cannot offer what was never resolved. An empty ``cols``
    therefore still yields a join: the worker reads it to list the options and
    draws nothing. The cost of that is one Mongo read here and, in the worker, a
    load of a samplesheet-sized table.

    Called before ``_compute_cache_key`` so the resolved source and column list
    land in the cache namespace: changing the annotation columns has to miss the
    cache the same way changing ``normalize`` does.
    """
    cols = [str(c) for c in (payload.get("col_annotation_cols") or []) if c]
    wf_id, dc_id = payload.get("wf_id"), payload.get("dc_id")
    if not wf_id or not dc_id:
        return

    from depictio.api.v1.db import projects_collection

    try:
        wf_oid = ObjectId(str(wf_id))
    except Exception:
        return
    project = projects_collection.find_one({"workflows._id": wf_oid}, {"links": 1, "workflows": 1})
    if not project:
        return

    # DC id -> (tag, metatype, owning workflow id). The worker needs the owning
    # workflow to load the Delta table, and it is not on the link itself.
    dcs: dict[str, tuple[str, str | None, str]] = {}
    for wf in project.get("workflows") or []:
        for dc in wf.get("data_collections") or []:
            dcs[str(dc.get("_id"))] = (
                str(dc.get("data_collection_tag") or ""),
                (dc.get("config") or {}).get("metatype"),
                str(wf.get("_id")),
            )

    wanted_tag = payload.get("annotation_source_dc_tag")
    candidates = []
    for link in project.get("links") or []:
        if not link.get("enabled", True) or str(link.get("target_dc_id")) != str(dc_id):
            continue
        src = dcs.get(str(link.get("source_dc_id")))
        if not src or str(src[1] or "").lower() != "metadata":
            continue
        if wanted_tag and src[0] != str(wanted_tag):
            continue
        candidates.append((link, src))

    if len(candidates) != 1:
        logger.info(
            "complex_heatmap annotation join skipped: %d metadata-linked candidates "
            "for dc_id=%s (requested cols=%s, source_tag=%s)",
            len(candidates),
            dc_id,
            cols,
            wanted_tag,
        )
        return

    link, (src_tag, _metatype, src_wf_id) = candidates[0]
    payload["annotation_join"] = {
        "source_dc_id": str(link["source_dc_id"]),
        "source_wf_id": src_wf_id,
        "source_column": str(link.get("source_column") or ""),
        "cols": cols,
    }
    logger.info(
        "complex_heatmap annotation join resolved: %s.%s -> dc_id=%s cols=%s",
        src_tag,
        link.get("source_column"),
        dc_id,
        cols,
    )


@advanced_viz_endpoint_router.get("/kinds")
def list_kinds(current_user=Depends(get_user_or_anonymous)) -> list[dict[str, Any]]:
    """The metadata payload the React builder populates its viz_kind picker from.

    Composed in ``models.components.advanced_viz.schemas`` so the offline
    snapshot Tool Studio ships (``depictio dev catalog kinds --json``) is the
    same payload this endpoint returns — its picker would otherwise be a
    lookalike built from a narrower map.
    """
    return kind_descriptors()


def _hash_sample(scan: Any, projection: list[str], total: int, cap: int) -> Any | None:
    """~``cap`` rows drawn uniformly from ``scan``, or None if the hash collapsed.

    The keep/drop decision hashes a struct of *all* projected columns rather than
    a single column: hashing one column would keep or drop every row sharing a
    value, which takes whole categories in or out (the same reasoning documented
    in ``services/figure/aggregate.py::_build_subsample``).

    That per-value behaviour also means the sample size is only *approximately*
    the cap, and on a coarse projection it degenerates badly. With few distinct
    value tuples the modulus is effectively all-or-nothing per tuple: the result
    is either near-empty or a large fraction of the table, and neither is a
    sample. Both are rejected here — an outcome outside a generous band around
    the cap means the hash did not split the frame, so the caller falls back to
    an ordinary load, the same bail-out ``_build_box`` makes.
    """
    import polars as pl

    stride = -(-total // cap)  # ceil
    frame = scan.filter(pl.struct(projection).hash(seed=0) % stride == 0).collect()
    # Integer strides undershoot, and hashing is only approximately uniform,
    # so the band is deliberately wide — it is here to catch a degenerate
    # split, not to police the sample size.
    if not (cap // 4 <= frame.height <= cap * 4):
        logger.info(
            "advanced_viz/data: hash sample returned %d rows against a target of %d "
            "— the projection's value tuples are too coarse to split on, "
            "loading without sampling",
            frame.height,
            cap,
        )
        return None
    return frame


def _tail_predicate(column: str, direction: str, threshold: float) -> Any:
    """Rows a ``tail`` kind must keep whole: the significant end of ``column``."""
    import polars as pl

    col = pl.col(column)
    if direction == "low":
        return col <= threshold
    if direction == "high":
        return col >= threshold
    # "both" and "top" both keep the large |x| end; they differ in where the
    # threshold comes from (a convention, or the k-th largest value).
    return col.abs() >= threshold


def _resolve_tail(
    scan: Any,
    viz_kind: str | None,
    roles: dict[str, str],
    tail: dict | None,
    available: set[str],
    cap: int = 10_000,
) -> tuple[str, str, float] | None:
    """Settle ``(column, direction, threshold)`` for a ``tail`` reduction.

    The renderer knows all three — it draws the threshold lines — so a payload
    that carries ``tail`` is taken at its word, and the plot then keeps exactly
    the rows it would mark as hits. The fallback path exists for callers that
    send only ``viz_kind``: the role table says which column carries the tail
    and the settings supply a conventional cutoff.

    Returns None when the column can't be resolved or isn't on this DC, which
    drops the caller back to a uniform sample.
    """
    from depictio.api.v1.configs.config import settings
    from depictio.models.components.advanced_viz.sampling import (
        resolve_tail_direction,
        tail_role_for_kind,
    )

    if tail:
        column = tail.get("column")
        direction = tail.get("direction") or "both"
        try:
            # A malformed threshold must not raise here: the caller's handler
            # treats any exception as "reduction unavailable" and falls back to
            # an unbounded load, which is a worse answer than a uniform sample.
            threshold = float(tail.get("threshold"))
        except (TypeError, ValueError):
            threshold = None
        if column in available and threshold is not None and direction in ("low", "high", "both"):
            return str(column), str(direction), threshold
        logger.info("advanced_viz/data: ignoring unusable tail spec %s for kind %s", tail, viz_kind)

    spec = tail_role_for_kind(viz_kind)
    if spec is None:
        return None
    role, declared = spec
    column = roles.get(role)
    if not column or column not in available:
        logger.info(
            "advanced_viz/data: kind %s has no column bound to its %r role — sampling uniformly",
            viz_kind,
            role,
        )
        return None

    if declared == "top":
        # The cut-off is the k-th largest |score|, k being half the row budget:
        # the strongest rows stay whole and the other half of the budget goes to
        # a uniform sample of the rest. No convention is involved, so a score in
        # [0, 1] (a change in usage) is kept at its large end like any other.
        import polars as pl

        k = max(1, cap // 2)
        cutoff = scan.select(pl.col(column).abs().top_k(k).min().alias("cut")).collect()["cut"][0]
        if cutoff is None:
            return None
        return column, "top", float(cutoff)

    direction: str = declared
    if declared == "auto":
        # One extra reduction over a single column, and one Polars pushes into
        # the parquet statistics. See resolve_tail_direction for why the range
        # is enough to tell a p-value from its -log10.
        import polars as pl

        bounds = scan.select(
            pl.col(column).min().alias("lo"), pl.col(column).max().alias("hi")
        ).collect()
        direction = resolve_tail_direction(declared, bounds["lo"][0], bounds["hi"][0])

    threshold = (
        settings.performance.advanced_viz_tail_effect_threshold
        if direction == "both"
        else settings.performance.advanced_viz_tail_p_threshold
    )
    if direction == "high":
        # A -log10 column compares against the transformed cutoff, not the raw p.
        import math

        threshold = -math.log10(threshold) if threshold > 0 else 0.0
    return column, direction, float(threshold)


def _tail_with_stat_threshold(
    frame: Any,
    tail: dict | None,
    reference_requests: dict[str, tuple[str, str]] | None = None,
    reference_out: dict[str, float | None] | None = None,
) -> dict | None:
    """Settle a ``tail`` whose cut is a statistic (``threshold_stat``).

    A Manhattan or genome view whose line sits at the p95 of its score sends
    the statistic, not a number, because the number depends on the filters.
    The cut is computed here on the filtered, unreduced frame (reusing the
    value already computed for the line when it is the same column and
    statistic), so the tail kept whole is the side of the line the plot marks.
    A ``tail`` with an explicit ``threshold`` is returned as is; one whose
    statistic cannot be computed loses its threshold and falls back to the
    role table in ``_resolve_tail``.
    """
    if not tail or tail.get("threshold") is not None or not tail.get("threshold_stat"):
        return tail
    column, stat = tail.get("column"), tail.get("threshold_stat")
    value: float | None = None
    for field, (req_column, req_stat) in (reference_requests or {}).items():
        if req_column == column and req_stat == stat and reference_out is not None:
            value = reference_out.get(field)
            break
    if value is None and isinstance(column, str):
        from depictio.api.v1.services.advanced_viz.reference_stats import compute_requests

        try:
            value = compute_requests(frame, {"t": (column, str(stat))}).get("t")
        except ValueError:
            value = None
    resolved = {k: v for k, v in tail.items() if k != "threshold_stat"}
    if value is not None:
        resolved["threshold"] = value
    return resolved


def _tail_sample(
    scan: Any, projection: list[str], total: int, cap: int, spec: tuple[str, str, float]
) -> Any | None:
    """Every row in the tail, plus a uniform sample of the dense middle.

    A volcano's content is its tail. Uniformly sampling 10 000 of 17 M rows keeps
    about six ten-thousandths of the significant features, so the plot that exists
    to show hits shows none of them — the reduction is not coarse, it answers a
    different question. Keeping the tail whole and striding only the undifferentiated
    blob in the middle costs the same single scan and preserves what is being looked at.

    The tail itself is sampled when it alone exceeds the cap: a filter matching
    millions of rows is a threshold that isn't selecting, and truncating it would
    silently drop whichever hits sorted last.
    """
    import polars as pl

    column, direction, threshold = spec
    # Nulls are not tail members and must not be dropped by the negation either:
    # `~(null <= t)` is null, which would filter them out of both branches.
    keep = _tail_predicate(column, direction, threshold).fill_null(False)
    middle = ~keep

    # One reduction, not a second count: the caller already knows ``total``, and
    # the strides below need only how much of it the tail claims.
    n_tail = int(scan.select(keep.sum().alias("n_tail")).collect()["n_tail"][0] or 0)

    hashed = pl.struct(projection).hash(seed=0)
    if n_tail >= cap:
        stride = -(-n_tail // cap)
        predicate = keep & (hashed % stride == 0)
    else:
        budget = max(1, cap - n_tail)
        stride = max(1, -(-(total - n_tail) // budget))
        predicate = keep | (middle & (hashed % stride == 0))

    frame = scan.filter(predicate).collect()
    if frame.height > cap * 4:
        # Same degenerate-hash failure the uniform path guards against, except
        # here the tail is a floor on the result, so only the upper bound means
        # anything.
        logger.info(
            "advanced_viz/data: tail reduction returned %d rows against a target of %d "
            "— falling back to a uniform sample",
            frame.height,
            cap,
        )
        return None
    logger.debug(
        "advanced_viz/data: tail on %s %s %g kept %d of %d rows (%d in the tail)",
        column,
        direction,
        threshold,
        frame.height,
        total,
        n_tail,
    )
    return frame


def _log_rank_sample(scan: Any, roles: dict[str, str], available: set[str], cap: int) -> Any | None:
    """Keep the log-spaced ranks of a rank-ordered curve (the ``log_rank`` policy).

    Rows are kept by rank value, not position, so every sample's curve keeps the
    same ranks and the budget is split across samples. Returns None when the rank
    column is unbound or absent, which drops the caller back to a uniform sample.
    """
    import polars as pl

    from depictio.models.components.advanced_viz.sampling import log_spaced_rank_thin

    rank_col = roles.get("rank")
    if not rank_col or rank_col not in available:
        return None
    sample_col = roles.get("sample")
    n_curves = 1
    if sample_col and sample_col in available:
        n_curves = max(1, int(scan.select(pl.col(sample_col).n_unique()).collect().item()))
    max_rank = scan.select(pl.col(rank_col).max()).collect().item()
    if max_rank is None:
        return None
    keep = [pos + 1 for pos in log_spaced_rank_thin(int(max_rank), max(2, cap // n_curves))]
    return scan.filter(pl.col(rank_col).is_in(keep)).collect()


def _match_spelling(available_cols, column: str) -> str | None:
    """The one column of ``available_cols`` that is ``column`` spelled differently.

    Case first (`habitat` / `Habitat`), then ignoring separators as well
    (`sampleID` / `sample_id`). None unless exactly one column matches, so an
    ambiguous name never picks a column for the user.
    """
    import re

    def squash(name: str) -> str:
        return re.sub(r"[^0-9a-z]", "", str(name).lower())

    for key in (lambda n: str(n).lower(), squash):
        matches = [c for c in available_cols if key(c) == key(column)]
        if len(matches) == 1:
            return matches[0]
        if matches:
            return None
    return None


def _with_column(filter_dict: dict, column: str) -> dict:
    """A copy of ``filter_dict`` pointing at ``column``, top level and nested."""
    out = dict(filter_dict)
    if "column_name" in out:
        out["column_name"] = column
    nested = out.get("metadata")
    if isinstance(nested, dict):
        out["metadata"] = {**nested, "column_name": column}
    return out


def _aggregate_frame(df, aggregate: Any):
    """Sum ``aggregate["sum"]`` per distinct ``aggregate["group_by"]`` combination.

    For a renderer that only ever adds up the rows it is handed (the sunburst
    walks each row's lineage and accumulates its abundance into every prefix),
    this is lossless and ships one row per lineage instead of one per lineage
    and sample. Null keys stay a group of their own: a row whose lineage stops
    early is still a leaf at that depth.
    """
    import polars as pl

    group_by = aggregate.get("group_by") if isinstance(aggregate, dict) else None
    sum_col = aggregate.get("sum") if isinstance(aggregate, dict) else None
    if (
        not isinstance(group_by, list)
        or not group_by
        or not all(isinstance(c, str) for c in group_by)
        or not isinstance(sum_col, str)
    ):
        raise HTTPException(
            status_code=400,
            detail="aggregate must be {group_by: [column, ...], sum: column}",
        )
    missing = [c for c in [*group_by, sum_col] if c not in df.columns]
    if missing:
        raise HTTPException(
            status_code=400, detail=f"aggregate names columns not in the frame: {missing}"
        )
    return df.group_by(group_by, maintain_order=True).agg(pl.col(sum_col).sum())


# Kinds that draw one entity's residues as an ordered whole. Their renderer lists
# the entities of the rows it is handed (a picker, the opening entity), so a table
# that is small enough to ship is served whole. One no filter narrowed, a residue
# table of thousands of entities, is not (#1491: 684 MB of JSON, past what a
# browser can parse): past this many rows with several entities, only the lead
# entity is served, which is what a filter naming one entity would have done.
_ONE_ENTITY_KINDS = {"molecule_3d"}
_ONE_ENTITY_MAX_ROWS = 100_000


def _lead_entity(scan, entity_col: str):
    """The entity to serve alone, or ``None`` when the scan may be served whole.

    The lead is the entity with the most rows, ties broken by name, so the same
    table always yields the same one whatever order Delta hands its rows back in
    (the renderer opens on that same entity, ``entitiesByRowCount``). A null
    entity is no entity: it is never the lead, and ``col == None`` would match
    nothing.
    """
    import polars as pl

    counts = (
        scan.filter(pl.col(entity_col).is_not_null())
        .group_by(entity_col)
        .agg(pl.len().alias("_rows"))
        .collect()
    )
    if counts.height < 2 or int(counts["_rows"].sum()) <= _ONE_ENTITY_MAX_ROWS:
        return None
    return counts.sort(["_rows", entity_col], descending=[True, False]).row(0)[0]


def _load_reduced(
    wf_oid,
    dc_oid,
    filter_metadata: list[dict] | None,
    projection: list[str],
    init_data: dict[str, dict],
    cap: int,
    policy: SamplingPolicy = "hash",
    viz_kind: str | None = None,
    roles: dict[str, str] | None = None,
    tail: dict | None = None,
    delta_version: int | None = None,
    reference_requests: dict[str, tuple[str, str]] | None = None,
    reference_out: dict[str, float | None] | None = None,
) -> tuple[Any | None, int | None, dict | None]:
    """Read the filtered frame, reduced the way ``policy`` allows.

    Returns ``(frame, total_rows, sampling)``, or ``(None, None, None)`` when the
    scan can't be built or a reduction degenerated — the caller then falls back to
    the row loader, exactly like every other ``open_deltatable_scan`` caller.
    ``sampling`` reports the policy that actually ran and whether the frame is the
    whole filtered set (``exact``).

    ``total_rows`` is always the count *before* reduction: it is the "of M" half
    of the renderer's badge, and measuring it after would make the badge agree
    with itself while disagreeing with the table.

    ``reference_requests`` (``{field: (column, stat)}``) are computed on the
    filtered scan *before* any reduction and written into ``reference_out``: a
    median of a sample, or of a frame that kept one tail whole, is not the
    median of the table. A ``tail`` naming ``threshold_stat`` instead of a
    ``threshold`` has its cut resolved the same way, so the rows kept whole are
    the ones the line computed from the full table marks.
    """
    import polars as pl

    from depictio.api.v1.configs.config import settings
    from depictio.api.v1.deltatables_utils import open_deltatable_scan

    # Set when a kind that must not be sampled was sampled anyway, i.e. its
    # renderer's sums and rankings are now estimates. Distinct from `exact`,
    # which is merely "you did not get every row" — true of every volcano and
    # not something the volcano needs to warn about.
    degraded = False

    def _exact(frame, total, name):
        return frame, total, {"policy": name, "exact": True, "sampled": False, "degraded": False}

    def _reduced(frame, total, name, degraded=False):
        return frame, total, {"policy": name, "exact": False, "sampled": True, "degraded": degraded}

    try:
        scan = open_deltatable_scan(
            workflow_id=wf_oid,
            data_collection_id=str(dc_oid),
            metadata=filter_metadata or None,
            init_data=init_data,
            select_columns=projection,
            delta_version=delta_version,
        )
        if scan is None:
            return None, None, None

        entity_col = (roles or {}).get("entity")
        if viz_kind in _ONE_ENTITY_KINDS and entity_col and entity_col in projection:
            lead = _lead_entity(scan, entity_col)
            if lead is not None:
                scan = scan.filter(pl.col(entity_col) == lead)

        total = int(scan.select(pl.len()).collect().item())

        if reference_requests and reference_out is not None:
            from depictio.api.v1.services.advanced_viz.reference_stats import compute_requests

            reference_out.update(compute_requests(scan, reference_requests))
        tail = _tail_with_stat_threshold(scan, tail, reference_requests, reference_out)

        if policy == "none":
            ceiling = settings.performance.advanced_viz_no_sample_max_rows
            if ceiling <= 0 or total <= ceiling:
                return _exact(scan.collect(), total, "none")
            # Serving it whole is what this kind needs and what this process
            # cannot afford. Sample, and say the aggregate is approximate rather
            # than let the renderer present an estimate as a total.
            logger.warning(
                "advanced_viz/data: %s rows exceeds advanced_viz_no_sample_max_rows=%s for "
                "kind %s, whose renderer aggregates client-side — sampling, so its values "
                "are estimates",
                total,
                ceiling,
                viz_kind,
            )
            degraded = True

        if total <= cap:
            # Nothing to reduce; collect the projected frame as-is.
            return _exact(scan.collect(), total, policy)

        if policy == "tail":
            spec = _resolve_tail(scan, viz_kind, roles or {}, tail, set(projection), cap)
            frame = _tail_sample(scan, projection, total, cap, spec) if spec else None
            if frame is not None:
                return _reduced(frame, total, "tail")

        if policy == "log_rank":
            frame = _log_rank_sample(scan, roles or {}, set(projection), cap)
            if frame is not None:
                return _reduced(frame, total, "log_rank")

        if policy == "head":
            # The kind asked for a prefix rather than a sample: its renderer
            # draws one mark per row and stops being legible well before the
            # cap, so "the first N rows" is as faithful as a uniform subset and
            # is a sentence a reader can act on. Not `degraded`: nothing the
            # renderer reports is an estimate, there are simply fewer lines.
            return _reduced(scan.head(cap).collect(), total, "head")

        frame = _hash_sample(scan, projection, total, cap)
        if frame is None:
            if not degraded:
                return None, None, None
            # Every bail-out above lands the caller on an unbounded
            # ``load_deltatable_lite``, which is fine when the frame was merely
            # too big to draw and fatal when it was too big to hold — this
            # branch is only reached past the no-sample ceiling. A prefix is a
            # poor sample, but it is bounded and already flagged as an estimate,
            # which an OOM is not.
            logger.warning(
                "advanced_viz/data: no usable sample past the no-sample ceiling — "
                "returning the first %s rows for kind %s",
                cap,
                viz_kind,
            )
            return _reduced(scan.head(cap).collect(), total, "head", degraded=True)
        return _reduced(frame, total, "hash", degraded)
    except Exception as exc:
        logger.warning(
            "advanced_viz/data: scan-level reduction failed (%s) — falling back to the row loader",
            exc,
        )
        return None, None, None


@dataclass
class _VizFrame:
    """What ``_read_viz_frame`` hands both data routes."""

    df: Any
    total_rows: int
    sampling: dict
    filter_metadata: list
    columns: list
    aggregate: Any
    reference_requests: dict
    reference_values: dict
    limit_rows: int | None
    load_ms: int
    started: float


def _read_viz_frame(
    payload: dict,
    current_user,
    access_token: str | None,
    max_rows: int | None = None,
    rank_col: str | None = None,
) -> _VizFrame:
    """Auth, link filters, version pin, projection and the scan-level reduction.

    Shared by ``POST /advanced_viz/data`` (JSON) and ``POST /advanced_viz/data_arrow``
    (Arrow IPC): one read path, so both honour the same permission gate, link
    filters and ``delta_version`` pin. ``max_rows`` replaces the display cap
    with the Arrow route's ceiling and ignores ``full_load``; it also bounds the
    row-loader fallback, so no path reads the table unbounded. Only that route
    caches the read (``frame_cache``), and with ``rank_col`` it caches the frame
    already ordered by that column.
    """
    import time as _time

    _t0 = _time.perf_counter()
    wf_id = payload.get("wf_id")
    dc_id = payload.get("dc_id")
    columns = payload.get("columns") or []
    filter_metadata = payload.get("filter_metadata") or []
    limit_rows = payload.get("limit_rows")
    full_load = bool(payload.get("full_load", False))
    viz_kind = payload.get("viz_kind")
    roles = payload.get("roles") or {}
    tail = payload.get("tail") or None
    aggregate = payload.get("aggregate") or None
    # References computed from the data on show (median, p95, ...), as
    # ``{config field: {"column", "stat"}}``; answered in ``reference_stats``.
    from depictio.api.v1.services.advanced_viz.reference_stats import (
        compute_requests,
        parse_requests,
    )

    reference_requests = parse_requests(payload.get("reference_stats"))
    reference_values: dict[str, float | None] = {}
    # A past commit of the collection, for a before/after comparison (#1397).
    # Read through the same pinned path as every other render: the frame cache
    # is salted with it and the local mirror is skipped.
    delta_version = payload.get("delta_version")
    if delta_version is not None and (
        isinstance(delta_version, bool) or not isinstance(delta_version, int) or delta_version < 0
    ):
        raise HTTPException(status_code=400, detail="delta_version must be an integer >= 0")

    if not wf_id or not dc_id:
        raise HTTPException(status_code=400, detail="wf_id and dc_id are required")
    if not columns or not isinstance(columns, list):
        raise HTTPException(status_code=400, detail="columns must be a non-empty list")

    # Extend the React-supplied filters with any link-resolved filters that
    # target this DC. Without this, a filter set on `metadata` (column `ID`)
    # would silently no-op against a canonical advanced-viz DC keyed on
    # `sample_id`, leaving the plot unfiltered.
    filter_metadata = _resolve_link_filters_for_dc(
        filters=filter_metadata,
        wf_id=str(wf_id),
        target_dc_id=str(dc_id),
        access_token=access_token,
        component_type="advanced_viz/data",
    )

    # Row handling — three cases:
    #   * explicit ``limit_rows`` in the payload → honour it, no sampling (callers
    #     like the ComplexHeatmap preview ask for a specific bound).
    #   * ``full_load`` → raise the scan cap to the figure full-load ceiling and
    #     skip sampling (the user opted into the whole frame via Load-All).
    #   * default → a scan-level reduction down to ``figure_max_points`` so
    #     plotly isn't handed a huge client-side frame, of whichever shape the
    #     kind's renderer can survive (uniform / tail-preserving / none).
    #
    # The default path used to set ``limit_rows = 100_000`` and then
    # ``df.sample()`` the result. That is a *prefix*, not a sample: Polars pushes
    # the limit into the scan, and Delta scan order is ingest order, so "the
    # first 100k rows" is the first few samples (or, on a variant table sorted by
    # position, chromosome 1 alone). Sampling that prefix afterwards dressed a
    # biased subset up as a random one. The scan-level hash sample below is drawn
    # across the whole filtered frame instead — the same mechanism the box and
    # violin figure paths use (``services/figure/aggregate.py``).
    from depictio.api.v1.configs.config import settings
    from depictio.models.components.advanced_viz.sampling import policy_for_kind

    display_cap = settings.performance.figure_max_points
    if max_rows is not None:
        # The Arrow route: a larger, fixed ceiling, never a Load-All opt-in.
        display_cap = max_rows
        full_load = False
    # None = no scan-level reduction attempted (explicit cap / full load).
    policy: SamplingPolicy | None = None
    if limit_rows is not None:
        limit_rows = int(limit_rows)
    elif full_load:
        limit_rows = settings.performance.figure_max_load_rows
    else:
        limit_rows = None
        if display_cap > 0:
            policy = policy_for_kind(viz_kind)

    try:
        wf_oid = ObjectId(str(wf_id))
        dc_oid = ObjectId(str(dc_id))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid wf_id/dc_id: {exc}")

    # Permission gate: get_user_or_anonymous yields an anonymous (possibly
    # admin-in-public-mode) user, so without this any caller could load any
    # DC's data by supplying its IDs. Mirror the deltatables access check.
    _assert_dc_access(dc_oid, current_user)

    from depictio.api.v1.db import deltatables_collection
    from depictio.api.v1.deltatables_utils import load_deltatable_lite

    # Resolve delta-table location directly from MongoDB and hand it to
    # load_deltatable_lite via init_data so it does NOT take the legacy
    # HTTP fallback (`GET /deltatables/get/{dc_id}`) — that path needs an
    # auth token we don't carry across worker boundaries and 401s here.
    # Mirrors the pattern used by celery_tasks.build_figure_preview.
    init_data: dict[str, dict] = {}
    dt_doc = deltatables_collection.find_one({"data_collection_id": dc_oid})
    if dt_doc and dt_doc.get("delta_table_location"):
        init_data[str(dc_id)] = {
            "delta_location": dt_doc["delta_table_location"],
            "dc_type": "table",
            "size_bytes": (dt_doc.get("flexible_metadata") or {}).get("deltatable_size_bytes", 0),
        }
    else:
        logger.warning("advanced_viz/data: no materialised delta table for dc_id=%s", dc_id)
        raise HTTPException(
            status_code=404,
            detail="Data collection has no materialised Delta table yet.",
        )

    # Merge filter columns into the projection so the scan-level column
    # projection doesn't prune the columns the filters need. Without this,
    # `select_columns=[feature_id, position, category]` would drop `GENE`
    # before `apply_runtime_filters` runs, then the filter on `GENE` would
    # silently no-op because the column isn't present on the projected df.
    #
    # Schema-guarded: filters from link-resolved cross-DC filtering may name
    # columns that don't exist on this DC (e.g. a `habitat` filter coming via
    # metadata applied to sankey_canonical, which only has `Habitat` row+col).
    # Reading the lazy schema once lets us (a) drop the unusable filter from
    # the metadata list and (b) avoid passing missing columns to .select(),
    # which would otherwise fail at collect() with ColumnNotFoundError.
    try:
        from depictio.api.v1.deltatables_utils import _create_delta_scan, get_cached_column_names

        # Cached per (collection, aggregation version): building the scan reads
        # the Delta log from S3, which cost ~200 ms on every request, and the
        # load below opens the table again.
        _cols = get_cached_column_names(
            str(dc_id),
            lambda: _create_delta_scan(
                init_data[str(dc_id)]["delta_location"],
                init_data[str(dc_id)].get("dc_type"),
            ),
        )
        available_cols = set(_cols) if _cols is not None else None
    except Exception as _exc:
        logger.warning("advanced_viz/data: schema introspection failed: %s", _exc)
        available_cols = None

    filter_cols: set[str] = set()
    if filter_metadata:
        kept_filters: list[dict] = []
        for f in filter_metadata:
            nested = f.get("metadata") if isinstance(f, dict) else None
            col = (f.get("column_name") if isinstance(f, dict) else None) or (
                (nested or {}).get("column_name") if nested else None
            )
            # Drop filters that don't carry a column at all — link resolution
            # can synthesise filter dicts where target_column resolves to None
            # (source_filter has no column_name and the link has no target_field
            # override), which would later crash _generate_filter_hash's sort
            # with `'<' not supported between NoneType and str`.
            if not col:
                # Always a resolver bug upstream (filter_links can produce a
                # link_filter with target_column=None when both the resolved
                # value and link_config.target_field are absent). Log at
                # WARNING so it shows up in ops aggregators.
                logger.warning(
                    "advanced_viz/data: dropping filter with no column_name (dc_id=%s)",
                    dc_id,
                )
                continue
            if available_cols is not None and col not in available_cols and isinstance(f, dict):
                # A Split/Colour-by group names the dashboard's column as the
                # first collection spells it (`habitat`); a canonical recipe
                # often capitalises it (`Habitat`). The user picked the concept,
                # not the spelling, so a single match ignoring case and
                # separators (`sampleID` / `sample_id`) is the same column. Scoped to group filters: a hand-set filter that
                # misses the column still drops, as before.
                match = (
                    _match_spelling(available_cols, col)
                    if f.get("source") == "group_filter"
                    else None
                )
                if match:
                    f = _with_column(f, match)
                    col = match
            if available_cols is not None and col not in available_cols:
                logger.info(
                    "advanced_viz/data: dropping cross-DC filter on column %r — not in DC %s",
                    col,
                    dc_id,
                )
                continue
            filter_cols.add(col)
            kept_filters.append(f)
        filter_metadata = kept_filters

    projection = list(dict.fromkeys([*columns, *filter_cols]))
    if available_cols is not None:
        projection = [c for c in projection if c in available_cols]

    # With an Arrow ceiling the row loader is bounded by it too: when the scan-level
    # reduction bails out (None, None, None) the fallback must not read the whole
    # table. An explicit caller cap is honoured as before.
    load_cap = limit_rows if limit_rows is not None else max_rows

    def _read() -> tuple[Any, int, dict, dict]:
        total_rows: int | None = None
        sampling: dict | None = None
        df = None
        reference_values: dict[str, float | None] = {}
        if policy is not None:
            df, total_rows, sampling = _load_reduced(
                wf_oid,
                dc_oid,
                filter_metadata,
                projection,
                init_data,
                display_cap,
                policy=policy,
                viz_kind=viz_kind,
                roles=roles,
                tail=tail,
                delta_version=delta_version,
                reference_requests=reference_requests,
                reference_out=reference_values,
            )
        if df is None:
            try:
                df = load_deltatable_lite(
                    workflow_id=wf_oid,
                    data_collection_id=str(dc_oid),
                    metadata=filter_metadata or None,
                    limit_rows=load_cap,
                    select_columns=projection,
                    init_data=init_data,
                    delta_version=delta_version,
                )
            except Exception as exc:
                logger.warning(
                    "advanced_viz/data: load_deltatable_lite failed for dc_id=%s: %s",
                    dc_id,
                    exc,
                    exc_info=True,
                )
                # A data problem is not a server fault. The missing-Delta-table case
                # above already answers 502-style failures with a typed 404; do the
                # same here so the renderer can say what went wrong instead of
                # surfacing a bare 500.
                raise HTTPException(
                    status_code=422,
                    detail=f"Could not read this data collection: {exc}",
                ) from exc

        # ``total_rows`` must be the count *before* any reduction — it is what the
        # renderer's badge reports as the "of M" half. The sampling path measures it
        # with a `pl.len()` pushdown; the other paths have the whole frame in hand.
        if total_rows is None:
            total_rows = int(df.height)
        if sampling is None:
            # The row-loader path: either an explicit cap, a full load, or a
            # reduction that bailed out. A cap the frame actually reached is a
            # truncation, and the renderer is entitled to know it isn't looking at
            # everything.
            truncated = load_cap is not None and df.height >= load_cap
            sampling = {
                "policy": "explicit" if limit_rows is not None else "full",
                "exact": not truncated,
                "sampled": False,
                "degraded": False,
            }
            if truncated and limit_rows is None:
                # The Arrow ceiling cut the frame: a prefix, said as such.
                sampling = {"policy": "head", "exact": False, "sampled": True, "degraded": False}

        # The row-loader path read the filtered frame unreduced (or to a cap), so its
        # references are taken on it here. Before ``aggregate``, which sums rows away.
        if reference_requests and not reference_values:
            reference_values = compute_requests(df, reference_requests)
        if rank_col:
            from depictio.api.v1.services.advanced_viz.arrow_ipc import rank_and_sort

            df = rank_and_sort(df, rank_col)
        return df, int(total_rows), sampling, reference_values

    _t_load = _time.perf_counter()
    if max_rows is not None:
        from depictio.api.v1.services.advanced_viz.frame_cache import arrow_frame_cache

        try:
            from depictio.api.v1.deltatables_utils import _version_salt_for

            data_salt = _version_salt_for(str(dc_id), delta_version)
        except Exception:
            data_salt = None
        cache_key = json.dumps(
            [
                str(dc_id),
                str(wf_id),
                data_salt,
                delta_version,
                projection,
                filter_metadata,
                viz_kind,
                roles,
                tail,
                reference_requests,
                display_cap,
                rank_col,
            ],
            sort_keys=True,
            default=str,
        )
        df, total_rows, sampling, reference_values = arrow_frame_cache.get_or_build(
            cache_key, float(settings.performance.advanced_viz_arrow_cache_ttl_s), _read
        )
    else:
        df, total_rows, sampling, reference_values = _read()
    _load_ms = int((_time.perf_counter() - _t_load) * 1000)

    # Requested columns that didn't survive projection (an optional column the
    # recipe didn't emit) are dropped by the callers; the renderer decides what to
    # do with them.
    return _VizFrame(
        df=df,
        total_rows=int(total_rows),
        sampling=sampling,
        filter_metadata=filter_metadata,
        columns=columns,
        aggregate=aggregate,
        reference_requests=reference_requests,
        reference_values=reference_values,
        limit_rows=limit_rows,
        load_ms=_load_ms,
        started=_t0,
    )


@advanced_viz_endpoint_router.post("/data")
def fetch_advanced_viz_data(
    response: Response,
    payload: dict = Body(...),
    current_user=Depends(get_user_or_anonymous),
    access_token: str | None = Depends(oauth2_scheme_optional),
) -> dict[str, Any]:
    """Project requested columns from a DC, apply filter metadata, return rows.

    Input shape:
        {
          "wf_id": str,
          "dc_id": str,
          "columns": [str],          # column names to project
          "filter_metadata": [...],  # optional global filters
          "limit_rows": int | None,  # optional explicit cap (no sampling)
          "full_load": bool,         # optional; bypass sampling, raise scan cap
          "viz_kind": str | None,    # optional; selects the reduction policy
          "roles": {role: column},   # optional; role -> bound column name
          "tail": {                  # optional; the rows a tail kind must keep
            "column": str, "direction": "low"|"high"|"both", "threshold": float,
            "threshold_stat": str,   # instead of threshold: median|mean|p75..p99
          },
          "reference_stats": {       # optional; references computed on the data
            field: {"column": str, "stat": "median"|"mean"|"p75"|"p90"|"p95"|"p99"}
          },
        }

    Output shape:
        {
          "columns": [str],          # echoed back for ordering
          "rows": {col: [values]},   # column-oriented (post-sampling)
          "row_count": int,          # returned rows (== len after sampling)
          "total_rows": int,         # rows before sampling (for the badge)
          "sampled": bool,           # True when the frame was downsampled
          "sampling": {              # `degraded`: a kind that must not be
            "policy": str,           # sampled was, so the renderer's own
            "exact": bool,           # aggregates are estimates
            "degraded": bool,
          },
          "filter_applied": bool,
          "reference_stats": {field: float | None},  # only when requested;
        }                            # computed on the filtered rows before sampling

    How much of the frame a caller gets back depends on its ``viz_kind``: a
    marker cloud can be sampled uniformly, a renderer that sums or ranks the
    rows it is handed cannot be sampled at all, and a volcano needs its tail
    kept whole. The table lives in ``models/components/advanced_viz/sampling.py``.
    A payload with no ``viz_kind`` samples uniformly, which is what every caller
    got before that table existed.
    """
    import time as _time

    frame = _read_viz_frame(payload, current_user, access_token)
    df = frame.df
    total_rows = frame.total_rows
    sampling = frame.sampling
    filter_metadata = frame.filter_metadata
    columns = frame.columns
    aggregate = frame.aggregate
    reference_requests = frame.reference_requests
    reference_values = frame.reference_values
    _load_ms = frame.load_ms
    _t0 = frame.started

    if aggregate:
        df = _aggregate_frame(df, aggregate)

    _t_build = _time.perf_counter()
    present = [c for c in columns if c in df.columns]

    # Round float columns before serialising. This endpoint's cost is dominated
    # by transport, not compute — the benchmark shows ~50 ms of server time
    # against ~500 ms of wall — and full float64 repr is a large share of that
    # JSON: "0.30000000000000004" is 19 bytes to say 0.3. Six significant digits
    # is far below what any plot can resolve, and the reduction compounds with
    # gzip because the shortened values repeat.
    import polars as pl

    float_cols = [c for c in present if df.schema[c] in (pl.Float32, pl.Float64)]
    if float_cols:
        df = df.with_columns([pl.col(c).round_sig_figs(6) for c in float_cols])

    result = {
        "columns": present,
        "rows": {c: df.get_column(c).to_list() for c in present},
        "row_count": int(df.height),
        "total_rows": total_rows,
        "sampled": bool(sampling["sampled"]),
        "sampling": {
            "policy": sampling["policy"],
            "exact": bool(sampling["exact"]),
            "degraded": bool(sampling["degraded"]),
        },
        "filter_applied": bool(filter_metadata),
    }
    if reference_requests:
        # Six significant digits, like the rows: a line drawn at 12.300000000001
        # reads the same and labels worse.
        result["reference_stats"] = {
            field: (float(f"{value:.6g}") if value is not None else None)
            for field, value in reference_values.items()
        }
    # Additive telemetry for the benchmark harness (clients ignore unknown
    # headers). load = Delta read; build = column materialisation.
    response.headers["X-Load-Ms"] = str(_load_ms)
    response.headers["X-Build-Ms"] = str(int((_time.perf_counter() - _t_build) * 1000))
    response.headers["X-Rows-Loaded"] = str(total_rows)
    response.headers["X-Rows-Displayed"] = str(int(df.height))
    response.headers["X-Frame-Bytes"] = str(int(df.estimated_size()))
    response.headers["X-Aggregated"] = "1" if aggregate else "0"
    response.headers["X-Sampling-Policy"] = str(sampling["policy"])
    response.headers["X-Total-Ms"] = f"{(_time.perf_counter() - _t0) * 1000:.1f}"
    return result


#: Most columns one Arrow request may name (a tile binds a handful).
_ARROW_MAX_COLUMNS = 64

# One semaphore per event loop (an asyncio primitive binds to the loop that first
# uses it): the heavy read of ``data_arrow`` runs a few at a time per process.
_arrow_gate: tuple[Any, int, asyncio.Semaphore] | None = None


def _arrow_semaphore() -> asyncio.Semaphore:
    global _arrow_gate
    from depictio.api.v1.configs.config import settings

    loop = asyncio.get_running_loop()
    size = int(settings.performance.advanced_viz_arrow_max_concurrency)
    if _arrow_gate is None or _arrow_gate[0] is not loop or _arrow_gate[1] != size:
        _arrow_gate = (loop, size, asyncio.Semaphore(max(1, size)))
    return _arrow_gate[2]


@advanced_viz_endpoint_router.post("/data_arrow")
async def fetch_advanced_viz_data_arrow(
    payload: dict = Body(...),
    current_user=Depends(get_user_or_anonymous),
    access_token: str | None = Depends(oauth2_scheme_optional),
) -> Response:
    """The same read as ``POST /advanced_viz/data``, as an Arrow IPC stream.

    For a GenomeSpy-rendered tile that must hold millions of cells (a MERFISH
    section table): the JSON route would sample to ``figure_max_points`` and
    serialise every value as text. Same payload (``wf_id``, ``dc_id``,
    ``columns``, ``filter_metadata``, ``delta_version``, ``viz_kind``, ``roles``),
    same permission gate, link filters and version pin; ``limit_rows``,
    ``full_load`` and ``aggregate`` are not honoured. The ceiling is
    ``performance.advanced_viz_arrow_max_rows``; past it the frame is
    hash-sampled across the filtered table.

    ``rank_col`` (optional) names the semantic-zoom rank column. A table that
    has it ships it as is; one that has not gets a deterministic hash rank
    under that name (a permutation of ``0..n-1``). The rows leave in rank order,
    and ``head_rows`` (optional) keeps only the first that many: the cells an
    overview draws first, which a client shows while it fetches the rest.

    The body is ``application/vnd.apache.arrow.stream``, uncompressed (GenomeSpy
    cannot read compressed IPC), strings dictionary encoded, numbers
    ``int32`` / ``float32`` (see ``services/advanced_viz/arrow_ipc.py``).
    ``X-Total-Rows`` / ``X-Rows-Displayed`` / ``X-Sampling-Policy`` mirror the
    JSON route's badge.

    The read is memory-heavy, so it runs at most
    ``performance.advanced_viz_arrow_max_concurrency`` at a time per process;
    a request that cannot get a slot within
    ``advanced_viz_arrow_queue_timeout_s`` answers 503 (``Retry-After``). The
    sorted frame is cached briefly (``advanced_viz_arrow_cache_ttl_s``) so an
    overview (``head_rows``) request and the full request share one read.
    """
    from fastapi.concurrency import run_in_threadpool

    from depictio.api.v1.configs.config import settings

    if int(settings.performance.advanced_viz_arrow_max_rows) <= 0:
        raise HTTPException(status_code=404, detail="The Arrow data route is turned off.")
    timeout = float(settings.performance.advanced_viz_arrow_queue_timeout_s)
    gate = _arrow_semaphore()
    try:
        await asyncio.wait_for(gate.acquire(), timeout=timeout)
    except asyncio.TimeoutError:
        raise HTTPException(
            status_code=503,
            detail=(
                "Too many large table reads are running; this one waited "
                f"{timeout:g} s for a slot. Try again shortly."
            ),
            headers={"Retry-After": "5"},
        ) from None
    try:
        return await run_in_threadpool(_arrow_response, payload, current_user, access_token)
    finally:
        gate.release()


def _arrow_response(payload: dict, current_user, access_token: str | None) -> Response:
    """The synchronous body of ``data_arrow`` (permission gate, read, encode)."""
    from depictio.api.v1.configs.config import settings
    from depictio.api.v1.services.advanced_viz.arrow_ipc import (
        ARROW_STREAM_MEDIA_TYPE,
        to_genomespy_table,
        to_ipc_stream,
    )

    cap = int(settings.performance.advanced_viz_arrow_max_rows)
    if cap <= 0:
        raise HTTPException(status_code=404, detail="The Arrow data route is turned off.")
    requested = payload.get("columns")
    if isinstance(requested, list) and (
        len(requested) > _ARROW_MAX_COLUMNS or not all(isinstance(c, str) for c in requested)
    ):
        raise HTTPException(
            status_code=400,
            detail=f"columns must be at most {_ARROW_MAX_COLUMNS} column names",
        )
    rank_col = payload.get("rank_col")
    if rank_col is not None and (not isinstance(rank_col, str) or not rank_col):
        raise HTTPException(status_code=400, detail="rank_col must be a column name")

    head_rows = payload.get("head_rows")
    if head_rows is not None and (
        isinstance(head_rows, bool) or not isinstance(head_rows, int) or head_rows < 0
    ):
        raise HTTPException(status_code=400, detail="head_rows must be a non-negative integer")

    # The ceiling is the server's: a caller's own row cap or Load-All never raises it.
    bounded = {
        k: v
        for k, v in payload.items()
        if k not in ("limit_rows", "full_load", "aggregate", "head_rows")
    }
    if rank_col and isinstance(bounded.get("columns"), list) and rank_col not in bounded["columns"]:
        # Read it when the table has it (the projection drops a name it lacks).
        bounded["columns"] = [*bounded["columns"], rank_col]
    frame = _read_viz_frame(bounded, current_user, access_token, max_rows=cap, rank_col=rank_col)
    table = to_genomespy_table(
        frame.df, frame.columns, rank_col, head_rows, max_rows=cap, presorted=True
    )
    body = to_ipc_stream(table)
    return Response(
        content=body,
        media_type=ARROW_STREAM_MEDIA_TYPE,
        headers={
            # Naming an encoding keeps the app-wide GZip middleware off this body: float
            # columns barely compress (about 25% for 98 MB of MERFISH cells) and level 1
            # costs two seconds of CPU a request, which a local or same-network reader
            # pays for in full. A reverse proxy in front may still compress.
            "Content-Encoding": "identity",
            "X-Total-Rows": str(frame.total_rows),
            "X-Rows-Displayed": str(int(table.num_rows)),
            "X-Sampling-Policy": str(frame.sampling["policy"]),
            "X-Sampled": "1" if frame.sampling["sampled"] else "0",
            "X-Load-Ms": str(frame.load_ms),
            "Access-Control-Expose-Headers": "X-Total-Rows, X-Rows-Displayed, X-Sampling-Policy, X-Sampled",
        },
    )


_CACHE_KEY_VERSION = "v3"

# A failed computation is retried once its entry is older than this. The short
# backoff stops a tile that re-dispatches on every render from hot-looping on a
# persistent error, while a fixed cause (data re-ingested, code fixed) no longer
# replays the stale error forever.
_FAILED_RETRY_AFTER_S = 60


def _entry_age_s(doc: dict, *fields: str) -> float | None:
    """Seconds since the first of ``fields`` the doc carries, or None."""
    from datetime import datetime, timezone

    stamp = next((doc.get(f) for f in fields if doc.get(f)), None)
    if not isinstance(stamp, datetime):
        return None
    if stamp.tzinfo is None:  # pymongo returns naive UTC by default
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - stamp).total_seconds()


def _find_reusable_cache_entry(
    cache, cache_key: str, stale_after_s: float | None = None
) -> dict | None:
    """Return the cached compute doc for ``cache_key``, or None on a miss.

    ``done`` and ``pending`` entries are reused as-is. A ``failed`` entry is
    never treated as a permanent answer: once it is older than
    ``_FAILED_RETRY_AFTER_S`` it is deleted and the caller re-enqueues the
    computation. A younger failed entry is still returned so rapid re-renders
    see the error instead of spawning a task per render.

    A ``pending`` entry older than twice ``stale_after_s`` (the task's hard
    time limit) is gone the same way: its result was lost (a Redis restarted
    without persistence, as under ``depictio local up``, keeps no result) and
    the tile would poll forever. The limit counts from when a worker starts
    the task and the entry is stamped at enqueue, so the second limit leaves
    the task as long again to wait in the queue.
    """
    existing = cache.find_one({"_id": cache_key})
    if existing and existing.get("status") == "pending" and stale_after_s:
        age_s = _entry_age_s(existing, "created_at")
        if age_s is not None and age_s > 2 * stale_after_s:
            # Only the entry read: a concurrent request may already have
            # replaced it with a fresh pending one.
            cache.delete_one(
                {"_id": cache_key, "status": "pending", "created_at": existing.get("created_at")}
            )
            return None
    if not existing or existing.get("status") != "failed":
        return existing
    age_s = _entry_age_s(existing, "completed_at", "created_at")
    if age_s is not None and age_s < _FAILED_RETRY_AFTER_S:
        return existing
    # Only drop it if it is still the failed doc we read (a concurrent retry may
    # already have replaced it with a fresh pending entry).
    cache.delete_one({"_id": cache_key, "status": "failed"})
    return None


def _compute_cache_key(payload: dict, user_id) -> str:
    """Stable key for the compute_results cache.

    Hashes the full payload sort-stably so every tunable (embedding params,
    UpSet sort_by/min_size/colour_by, ComplexHeatmap normalize/cluster_*,
    filter_metadata) participates in the key. Bump ``_CACHE_KEY_VERSION``
    when the task contract changes in a way that invalidates prior entries
    (e.g. fixing a bug that produced stuck "pending" docs).

    ``user_id`` is bound into the hashed blob so that one user can never read
    (or pending-collide with) another user's cached result by guessing the
    job_id — the key is derived purely from server-side inputs, so the job_id
    returned to user A is not reproducible by user B even with an identical
    payload. (Anonymous users sharing one account still share entries among
    themselves, which is acceptable; real users are isolated.)
    """
    import hashlib
    import json as _json

    blob = _json.dumps(
        {"_v": _CACHE_KEY_VERSION, "u": str(user_id), "p": payload},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


def _assert_job_owner(doc: dict, current_user) -> None:
    """Raise 404 unless ``current_user`` owns the cached compute ``doc``.

    Defence-in-depth companion to the user-bound cache key: even if a job_id
    leaks (logs, network capture), only its owner — or an admin — can poll it.
    The cache key already binds ``user_id`` so keys are not cross-derivable;
    this additionally blocks reads of a *known* foreign job_id. Docs written
    before user binding lack ``user_id`` and are treated as non-owned for
    non-admins (their keys are no longer regenerable anyway).
    """
    if getattr(current_user, "is_admin", False):
        return
    if doc.get("user_id") != str(current_user.id):
        raise HTTPException(status_code=404, detail="Job not found")


@advanced_viz_endpoint_router.post("/compute_embedding")
def dispatch_compute_embedding(
    payload: dict = Body(...),
    current_user=Depends(get_user_or_anonymous),
    access_token: str | None = Depends(oauth2_scheme_optional),
) -> dict[str, Any]:
    """Dispatch a clustering / dim-reduction Celery task.

    Cache lookup first — if an identical computation already finished we
    return its result immediately. Otherwise enqueue the task and return a
    ``job_id`` the frontend can poll via ``GET /compute_embedding/{job_id}``.
    """
    _assert_payload_dc_access(payload, current_user)

    import time
    from datetime import datetime, timezone

    from depictio.api.v1.celery_tasks import compute_embedding as compute_task
    from depictio.api.v1.db import db

    method = (payload.get("method") or "").lower()
    if method not in {"pca", "umap", "tsne", "pcoa"}:
        raise HTTPException(status_code=400, detail=f"Unsupported method: {method!r}")
    if not payload.get("wf_id") or not payload.get("dc_id"):
        raise HTTPException(status_code=400, detail="wf_id and dc_id are required")

    _apply_link_filters_to_payload(payload, access_token, "embedding")

    cache = db["compute_results"]
    cache_key = _compute_cache_key(payload, current_user.id)
    existing = _find_reusable_cache_entry(
        cache, cache_key, getattr(compute_task, "time_limit", None)
    )

    # Cache hit (done or pending).
    if existing:
        return {
            "job_id": cache_key,
            "status": existing.get("status", "pending"),
            "result": existing.get("result"),
            "error": existing.get("error"),
            "from_cache": True,
        }

    # Miss → mark pending, dispatch task, return job_id.
    # Race-safe: handle a concurrent dispatch with the same cache_key by
    # falling through to the cache-hit return path.
    from pymongo.errors import DuplicateKeyError

    try:
        cache.insert_one(
            {
                "_id": cache_key,
                "status": "pending",
                "method": method,
                "user_id": str(current_user.id),
                "created_at": datetime.now(timezone.utc),
                "payload": {
                    "wf_id": str(payload["wf_id"]),
                    "dc_id": str(payload["dc_id"]),
                    "method": method,
                    "params": payload.get("params") or {},
                },
            }
        )
    except DuplicateKeyError:
        existing = cache.find_one({"_id": cache_key}) or {}
        return {
            "job_id": cache_key,
            "status": existing.get("status", "pending"),
            "result": existing.get("result"),
            "error": existing.get("error"),
            "from_cache": True,
        }

    # Dispatch via apply_async with a callback that updates the cache doc.
    # We use a lightweight inline wrapper so Celery's success / failure
    # handlers don't need a separate task.
    started = time.monotonic()
    async_result = compute_task.apply_async(args=[payload])
    cache.update_one({"_id": cache_key}, {"$set": {"celery_task_id": async_result.id}})
    logger.info(
        "compute_embedding dispatched: method=%s cache_key=%s task_id=%s (%.2fs to enqueue)",
        method,
        cache_key,
        async_result.id,
        time.monotonic() - started,
    )
    return {"job_id": cache_key, "status": "pending", "from_cache": False}


@advanced_viz_endpoint_router.get("/compute_embedding/{job_id}")
def poll_compute_embedding(
    job_id: str,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Poll cache for a previously-dispatched embedding compute.

    Returns ``{status: 'done', result: {...}}`` when ready,
    ``{status: 'pending'}`` while running, or
    ``{status: 'failed', error: '...'}`` on error.
    """
    from datetime import datetime, timezone

    from celery.result import AsyncResult

    from depictio.api.celery_app import celery_app
    from depictio.api.v1.db import db

    cache = db["compute_results"]
    doc = cache.find_one({"_id": job_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Job not found")
    _assert_job_owner(doc, current_user)

    # If already terminal (done/failed), short-circuit.
    if doc.get("status") in ("done", "failed"):
        return {
            "job_id": job_id,
            "status": doc["status"],
            "result": doc.get("result"),
            "error": doc.get("error"),
        }

    # Otherwise check Celery's status for the underlying task and update
    # the cache doc if it has completed (Celery's backend isn't necessarily
    # the same Mongo collection so we mirror status here for the frontend).
    task_id = doc.get("celery_task_id")
    if not task_id:
        return {"job_id": job_id, "status": doc.get("status", "pending")}

    async_result = AsyncResult(task_id, app=celery_app)
    if async_result.ready():
        if async_result.successful():
            result = async_result.result
            cache.update_one(
                {"_id": job_id},
                {
                    "$set": {
                        "status": "done",
                        "result": result,
                        "completed_at": datetime.now(timezone.utc),
                    }
                },
            )
            return {"job_id": job_id, "status": "done", "result": result}
        # Failed.
        err = str(async_result.result)[:500]
        cache.update_one(
            {"_id": job_id},
            {
                "$set": {
                    "status": "failed",
                    "error": err,
                    "completed_at": datetime.now(timezone.utc),
                }
            },
        )
        return {"job_id": job_id, "status": "failed", "error": err}

    return {"job_id": job_id, "status": "pending"}


def _apply_link_filters_to_shared_filters(
    payload: dict, access_token: str | None, component_type: str
) -> None:
    """Translate ``payload["shared_from_filters"]`` the way ``filter_metadata`` is.

    A split panel sends the filters without its own constraints so the worker
    can build the row order and colour range of the whole view. Those filters
    cross the same links as the panel's, or the two matrices would be scoped
    differently. Runs the shared helper on a stand-in payload and copies the
    result back, so it reaches the cache key like every other key.
    """
    shared = payload.get("shared_from_filters")
    if not isinstance(shared, list):
        payload.pop("shared_from_filters", None)
        return
    stand_in = {
        "wf_id": payload.get("wf_id"),
        "dc_id": payload.get("dc_id"),
        "filter_metadata": shared,
    }
    _apply_link_filters_to_payload(stand_in, access_token, component_type)
    payload["shared_from_filters"] = stand_in["filter_metadata"]


@advanced_viz_endpoint_router.post("/compute_complex_heatmap")
def dispatch_compute_complex_heatmap(
    payload: dict = Body(...),
    current_user=Depends(get_user_or_anonymous),
    access_token: str | None = Depends(oauth2_scheme_optional),
) -> dict[str, Any]:
    """Dispatch a ComplexHeatmap Celery task. Same dispatch + poll +
    cache contract as ``compute_embedding`` — different task name and
    namespace under the same ``compute_results`` collection."""
    _assert_payload_dc_access(payload, current_user)

    import time
    from datetime import datetime, timezone

    _apply_link_filters_to_payload(payload, access_token, "complex_heatmap")
    _apply_link_filters_to_shared_filters(payload, access_token, "complex_heatmap")
    _resolve_annotation_join(payload)

    from depictio.api.v1.celery_tasks import compute_complex_heatmap as compute_task
    from depictio.api.v1.db import db

    if not payload.get("wf_id") or not payload.get("dc_id"):
        raise HTTPException(status_code=400, detail="wf_id and dc_id are required")

    cache = db["compute_results"]
    # Reuse the same cache_key helper — its blob already includes a
    # `method`-style discriminator via the viz-specific payload keys
    # (value_columns, normalize, cluster_method...). We add a fixed
    # method marker to namespace these from embedding entries.
    payload_for_key = dict(payload)
    payload_for_key.setdefault("method", "complex_heatmap")
    cache_key = _compute_cache_key(payload_for_key, current_user.id)
    existing = _find_reusable_cache_entry(
        cache, cache_key, getattr(compute_task, "time_limit", None)
    )
    if existing:
        return {
            "job_id": cache_key,
            "status": existing.get("status", "pending"),
            "result": existing.get("result"),
            "error": existing.get("error"),
            "from_cache": True,
        }

    # Race-safe insert: two concurrent dispatches with the same key (e.g.
    # React StrictMode double-mount in dev) both pass the find_one check.
    # Use upsert + insert-only path to dedupe — second caller falls into
    # the find_one branch.
    from pymongo.errors import DuplicateKeyError

    try:
        cache.insert_one(
            {
                "_id": cache_key,
                "status": "pending",
                "method": "complex_heatmap",
                "user_id": str(current_user.id),
                "created_at": datetime.now(timezone.utc),
                "payload": {
                    "wf_id": str(payload["wf_id"]),
                    "dc_id": str(payload["dc_id"]),
                    "method": "complex_heatmap",
                },
            }
        )
    except DuplicateKeyError:
        existing = cache.find_one({"_id": cache_key}) or {}
        return {
            "job_id": cache_key,
            "status": existing.get("status", "pending"),
            "result": existing.get("result"),
            "error": existing.get("error"),
            "from_cache": True,
        }
    started = time.monotonic()
    async_result = compute_task.apply_async(args=[payload])
    cache.update_one({"_id": cache_key}, {"$set": {"celery_task_id": async_result.id}})
    logger.info(
        "compute_complex_heatmap dispatched: cache_key=%s task_id=%s (%.2fs to enqueue)",
        cache_key,
        async_result.id,
        time.monotonic() - started,
    )
    return {"job_id": cache_key, "status": "pending", "from_cache": False}


@advanced_viz_endpoint_router.get("/compute_complex_heatmap/{job_id}")
def poll_compute_complex_heatmap(
    job_id: str,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Poll a previously-dispatched ComplexHeatmap compute. Returns
    {status: 'done', result: {figure, row_count, col_count, ...}} or
    {status: 'pending'} / {status: 'failed', error: '...'}."""
    from datetime import datetime, timezone

    from celery.result import AsyncResult

    from depictio.api.celery_app import celery_app
    from depictio.api.v1.db import db

    cache = db["compute_results"]
    doc = cache.find_one({"_id": job_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Job not found")
    _assert_job_owner(doc, current_user)
    if doc.get("status") in ("done", "failed"):
        return {
            "job_id": job_id,
            "status": doc["status"],
            "result": doc.get("result"),
            "error": doc.get("error"),
        }
    task_id = doc.get("celery_task_id")
    if not task_id:
        return {"job_id": job_id, "status": doc.get("status", "pending")}
    async_result = AsyncResult(task_id, app=celery_app)
    if async_result.ready():
        if async_result.successful():
            result = async_result.result
            cache.update_one(
                {"_id": job_id},
                {
                    "$set": {
                        "status": "done",
                        "result": result,
                        "completed_at": datetime.now(timezone.utc),
                    }
                },
            )
            return {"job_id": job_id, "status": "done", "result": result}
        err = str(async_result.result)[:500]
        cache.update_one(
            {"_id": job_id},
            {
                "$set": {
                    "status": "failed",
                    "error": err,
                    "completed_at": datetime.now(timezone.utc),
                }
            },
        )
        return {"job_id": job_id, "status": "failed", "error": err}
    return {"job_id": job_id, "status": "pending"}


@advanced_viz_endpoint_router.post("/compute_upset")
def dispatch_compute_upset(
    payload: dict = Body(...),
    current_user=Depends(get_user_or_anonymous),
    access_token: str | None = Depends(oauth2_scheme_optional),
) -> dict[str, Any]:
    """Dispatch an UpSet-plot Celery task. Same dispatch + poll + cache
    contract as ``compute_complex_heatmap`` (cache namespace = upset_plot)."""
    _assert_payload_dc_access(payload, current_user)

    import time
    from datetime import datetime, timezone

    _apply_link_filters_to_payload(payload, access_token, "upset")

    from depictio.api.v1.celery_tasks import compute_upset as compute_task
    from depictio.api.v1.db import db

    if not payload.get("wf_id") or not payload.get("dc_id"):
        raise HTTPException(status_code=400, detail="wf_id and dc_id are required")

    cache = db["compute_results"]
    payload_for_key = dict(payload)
    payload_for_key.setdefault("method", "upset_plot")
    cache_key = _compute_cache_key(payload_for_key, current_user.id)
    existing = _find_reusable_cache_entry(
        cache, cache_key, getattr(compute_task, "time_limit", None)
    )
    if existing:
        return {
            "job_id": cache_key,
            "status": existing.get("status", "pending"),
            "result": existing.get("result"),
            "error": existing.get("error"),
            "from_cache": True,
        }

    from pymongo.errors import DuplicateKeyError

    try:
        cache.insert_one(
            {
                "_id": cache_key,
                "status": "pending",
                "method": "upset_plot",
                "user_id": str(current_user.id),
                "created_at": datetime.now(timezone.utc),
                "payload": {
                    "wf_id": str(payload["wf_id"]),
                    "dc_id": str(payload["dc_id"]),
                    "method": "upset_plot",
                },
            }
        )
    except DuplicateKeyError:
        existing = cache.find_one({"_id": cache_key}) or {}
        return {
            "job_id": cache_key,
            "status": existing.get("status", "pending"),
            "result": existing.get("result"),
            "error": existing.get("error"),
            "from_cache": True,
        }
    started = time.monotonic()
    async_result = compute_task.apply_async(args=[payload])
    cache.update_one({"_id": cache_key}, {"$set": {"celery_task_id": async_result.id}})
    logger.info(
        "compute_upset dispatched: cache_key=%s task_id=%s (%.2fs)",
        cache_key,
        async_result.id,
        time.monotonic() - started,
    )
    return {"job_id": cache_key, "status": "pending", "from_cache": False}


@advanced_viz_endpoint_router.get("/compute_upset/{job_id}")
def poll_compute_upset(
    job_id: str,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Poll a previously-dispatched UpSet compute."""
    from datetime import datetime, timezone

    from celery.result import AsyncResult

    from depictio.api.celery_app import celery_app
    from depictio.api.v1.db import db

    cache = db["compute_results"]
    doc = cache.find_one({"_id": job_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Job not found")
    _assert_job_owner(doc, current_user)
    if doc.get("status") in ("done", "failed"):
        return {
            "job_id": job_id,
            "status": doc["status"],
            "result": doc.get("result"),
            "error": doc.get("error"),
        }
    task_id = doc.get("celery_task_id")
    if not task_id:
        return {"job_id": job_id, "status": doc.get("status", "pending")}
    async_result = AsyncResult(task_id, app=celery_app)
    if async_result.ready():
        if async_result.successful():
            result = async_result.result
            cache.update_one(
                {"_id": job_id},
                {
                    "$set": {
                        "status": "done",
                        "result": result,
                        "completed_at": datetime.now(timezone.utc),
                    }
                },
            )
            return {"job_id": job_id, "status": "done", "result": result}
        err = str(async_result.result)[:500]
        cache.update_one(
            {"_id": job_id},
            {
                "$set": {
                    "status": "failed",
                    "error": err,
                    "completed_at": datetime.now(timezone.utc),
                }
            },
        )
        return {"job_id": job_id, "status": "failed", "error": err}
    return {"job_id": job_id, "status": "pending"}


def _dispatch_compute(
    payload: dict,
    method_name: str,
    compute_task,
    current_user,
) -> dict[str, Any]:
    """Shared dispatch helper for Celery-backed advanced viz endpoints.

    Encapsulates the cache-key lookup + race-safe insert + apply_async +
    cache-id mirror pattern used by every compute_*  endpoint here. Kept
    private to this module — the endpoints themselves stay thin wrappers
    so they remain discoverable via FastAPI's normal route registration.
    """
    import time
    from datetime import datetime, timezone

    from pymongo.errors import DuplicateKeyError

    from depictio.api.v1.db import db

    if not payload.get("wf_id") or not payload.get("dc_id"):
        raise HTTPException(status_code=400, detail="wf_id and dc_id are required")

    cache = db["compute_results"]
    cache_key = _compute_cache_key(
        {**payload, "method": payload.get("method", method_name)}, current_user.id
    )

    def _from_cache(existing: dict) -> dict[str, Any]:
        return {
            "job_id": cache_key,
            "status": existing.get("status", "pending"),
            "result": existing.get("result"),
            "error": existing.get("error"),
            "from_cache": True,
        }

    existing = _find_reusable_cache_entry(
        cache, cache_key, getattr(compute_task, "time_limit", None)
    )
    if existing:
        return _from_cache(existing)

    try:
        cache.insert_one(
            {
                "_id": cache_key,
                "status": "pending",
                "method": method_name,
                "user_id": str(current_user.id),
                "created_at": datetime.now(timezone.utc),
                "payload": {
                    "wf_id": str(payload["wf_id"]),
                    "dc_id": str(payload["dc_id"]),
                    "method": method_name,
                },
            }
        )
    except DuplicateKeyError:
        return _from_cache(cache.find_one({"_id": cache_key}) or {})

    started = time.monotonic()
    async_result = compute_task.apply_async(args=[payload])
    cache.update_one({"_id": cache_key}, {"$set": {"celery_task_id": async_result.id}})
    logger.info(
        "%s dispatched: cache_key=%s task_id=%s (%.2fs)",
        method_name,
        cache_key,
        async_result.id,
        time.monotonic() - started,
    )
    return {"job_id": cache_key, "status": "pending", "from_cache": False}


def _poll_compute(job_id: str, current_user) -> dict[str, Any]:
    """Shared poll helper — mirror of the per-endpoint poll body."""
    from datetime import datetime, timezone

    from celery.result import AsyncResult

    from depictio.api.celery_app import celery_app
    from depictio.api.v1.db import db

    cache = db["compute_results"]
    doc = cache.find_one({"_id": job_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Job not found")
    _assert_job_owner(doc, current_user)
    if doc.get("status") in ("done", "failed"):
        return {
            "job_id": job_id,
            "status": doc["status"],
            "result": doc.get("result"),
            "error": doc.get("error"),
        }
    task_id = doc.get("celery_task_id")
    if not task_id:
        return {"job_id": job_id, "status": doc.get("status", "pending")}
    async_result = AsyncResult(task_id, app=celery_app)
    if async_result.ready():
        if async_result.successful():
            result = async_result.result
            cache.update_one(
                {"_id": job_id},
                {
                    "$set": {
                        "status": "done",
                        "result": result,
                        "completed_at": datetime.now(timezone.utc),
                    }
                },
            )
            return {"job_id": job_id, "status": "done", "result": result}
        err = str(async_result.result)[:500]
        cache.update_one(
            {"_id": job_id},
            {
                "$set": {
                    "status": "failed",
                    "error": err,
                    "completed_at": datetime.now(timezone.utc),
                }
            },
        )
        return {"job_id": job_id, "status": "failed", "error": err}
    return {"job_id": job_id, "status": "pending"}


@advanced_viz_endpoint_router.post("/compute_coverage_track")
def dispatch_compute_coverage_track(
    payload: dict = Body(...),
    current_user=Depends(get_user_or_anonymous),
    access_token: str | None = Depends(oauth2_scheme_optional),
) -> dict[str, Any]:
    """Dispatch a coverage-track aggregation Celery task."""
    _assert_payload_dc_access(payload, current_user)

    from depictio.api.v1.celery_tasks import compute_coverage_track as compute_task

    _apply_link_filters_to_payload(payload, access_token, "coverage_track")
    return _dispatch_compute(payload, "coverage_track", compute_task, current_user)


@advanced_viz_endpoint_router.get("/compute_coverage_track/{job_id}")
def poll_compute_coverage_track(
    job_id: str,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Poll a previously-dispatched coverage-track compute."""
    return _poll_compute(job_id, current_user)


@advanced_viz_endpoint_router.post("/compute_contact_map")
def dispatch_compute_contact_map(
    payload: dict = Body(...),
    current_user=Depends(get_user_or_anonymous),
    access_token: str | None = Depends(oauth2_scheme_optional),
) -> dict[str, Any]:
    """Dispatch one region of a contact matrix, at one resolution.

    Region and resolution are part of the payload, so they are part of the
    cache key: zooming in dispatches a new job and zooming back out lands on
    the one already computed. `resolution: null` lets the server pick the level
    whose bins-per-pixel is closest to the target for the span the client says
    it is showing.
    """
    _assert_payload_dc_access(payload, current_user)

    from depictio.api.v1.celery_tasks import compute_contact_map as compute_task

    _apply_link_filters_to_payload(payload, access_token, "contact_map")
    return _dispatch_compute(payload, "contact_map", compute_task, current_user)


@advanced_viz_endpoint_router.get("/compute_contact_map/{job_id}")
def poll_compute_contact_map(
    job_id: str,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Poll a previously-dispatched contact-map window."""
    return _poll_compute(job_id, current_user)


@advanced_viz_endpoint_router.post("/compute_sankey")
def dispatch_compute_sankey(
    payload: dict = Body(...),
    current_user=Depends(get_user_or_anonymous),
    access_token: str | None = Depends(oauth2_scheme_optional),
) -> dict[str, Any]:
    """Dispatch a Sankey / categorical-flow Celery task."""
    _assert_payload_dc_access(payload, current_user)

    from depictio.api.v1.celery_tasks import compute_sankey as compute_task

    _apply_link_filters_to_payload(payload, access_token, "sankey")
    return _dispatch_compute(payload, "sankey", compute_task, current_user)


@advanced_viz_endpoint_router.get("/compute_sankey/{job_id}")
def poll_compute_sankey(
    job_id: str,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Poll a previously-dispatched Sankey compute."""
    return _poll_compute(job_id, current_user)


def _group_selector(raw: Any, side: str) -> dict[str, Any]:
    """Validate one arm of a group comparison, or raise 400.

    A selector is a column plus the values it captured, which is exactly what
    a saved selection group is (``GroupRenderDef``) and what a single value of
    the config's ``group_col`` collapses to. Normalising both into one shape
    here is what lets the worker treat "two lassos" and "two labels" the same.
    """
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail=f"group_{side} must be an object")
    column = str(raw.get("column") or "").strip()
    values = [str(v) for v in (raw.get("values") or []) if v is not None]
    if not column or not values:
        raise HTTPException(
            status_code=400,
            detail=f"group_{side} needs a column and at least one value",
        )
    return {
        "label": str(raw.get("label") or f"Group {side.upper()}"),
        "column": column,
        "values": values,
    }


@advanced_viz_endpoint_router.post("/compute_group_compare")
def dispatch_compute_group_compare(
    payload: dict = Body(...),
    current_user=Depends(get_user_or_anonymous),
    access_token: str | None = Depends(oauth2_scheme_optional),
) -> dict[str, Any]:
    """Dispatch a two-group differential test as a Celery task.

    Same dispatch + poll + cache contract as ``compute_upset``: the cache key
    hashes the whole payload, so the two group definitions and every statistic
    tunable pick their own cache entry, and re-running the identical
    comparison is free.
    """
    _assert_payload_dc_access(payload, current_user)

    from depictio.api.v1.celery_tasks import compute_group_compare as compute_task

    payload["group_a"] = _group_selector(payload.get("group_a"), "a")
    payload["group_b"] = _group_selector(payload.get("group_b"), "b")
    _apply_link_filters_to_payload(payload, access_token, "group_compare")
    return _dispatch_compute(payload, "group_compare", compute_task, current_user)


@advanced_viz_endpoint_router.get("/compute_group_compare/{job_id}")
def poll_compute_group_compare(
    job_id: str,
    current_user=Depends(get_user_or_anonymous),
) -> dict[str, Any]:
    """Poll a previously-dispatched group comparison."""
    return _poll_compute(job_id, current_user)


# The repo is bind-mounted at /app in the backend container, so any path holding
# a `/depictio/projects/` segment has a container twin at the same suffix.
_CONTAINER_REPO_ROOT = "/app"
_REPO_PROJECTS_MARKER = "/depictio/projects/"


def _container_repo_path(path: str) -> str | None:
    """Map a host repo path onto its in-container twin, or None if not applicable.

    Returns None when the path carries no ``/depictio/projects/`` segment or is
    already the container path, so the caller only ever gets a genuinely new
    candidate to try. Splits on the *last* occurrence, so a checkout that itself
    sits under a directory of that name still resolves.
    """
    idx = path.rfind(_REPO_PROJECTS_MARKER)
    if idx == -1:
        return None
    rewritten = f"{_CONTAINER_REPO_ROOT}{path[idx:]}"
    return rewritten if rewritten != path else None


def _read_phylogeny_s3_location(url: str, project_id: ObjectId | None) -> str:
    """Read a stored ``s3://`` Newick location the way any remote data source is read.

    The location is user-supplied, so it never gets the instance credentials:
    the instance bucket is refused (the DC's own copy there is the fixed key,
    already tried), and any other bucket needs the project's storage keys or an
    administrator's allowlist entry. Raises
    :class:`~depictio.models.s3_access.S3AccessError` when refused.
    """
    from depictio.api.v1.configs.config import settings
    from depictio.api.v1.endpoints.projects_endpoints.storage_config import project_storage_for
    from depictio.api.v1.remote_fetch import remote_policy
    from depictio.models.s3_access import ensure_region, resolve_s3_target

    target = resolve_s3_target(
        url,
        context="server",
        project_storage=project_storage_for(project_id) if project_id is not None else None,
        instance_s3=settings.s3,
        policy=remote_policy(),
    )
    target = ensure_region(target)
    obj = target.client().get_object(Bucket=target.bucket, Key=target.key)
    return obj["Body"].read().decode("utf-8")


def _phylogeny_storage():
    """The instance bucket, shared by the GeoJSON and Newick reads below.

    Every Newick request tries the bucket first, so an unreachable store must
    fail fast and fall through to the stored paths instead of waiting on retries.
    """
    from depictio.api.v1.configs.config import settings
    from depictio.models.storage import instance_storage

    return instance_storage(settings, fail_fast=True)


@advanced_viz_endpoint_router.get("/geojson/{data_collection_id}")
def get_geojson(
    data_collection_id: PyObjectId,
    current_user=Depends(get_user_or_anonymous),
) -> Response:
    """Return the file of a GeoJSON DC, for its preview on the project page.

    Reads only the fixed key ingest writes in the instance bucket, never a
    stored location, so no project content can steer what is read.
    """
    from depictio.models.models.data_collections_types.geojson import geojson_s3_key

    try:
        dc_oid = ObjectId(str(data_collection_id))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid dc_id: {exc}") from exc

    _assert_dc_access(dc_oid, current_user)

    key = geojson_s3_key(str(dc_oid))
    storage = _phylogeny_storage()
    try:
        body = storage.read_bytes(key)
    except Exception as exc:
        logger.warning("geojson not read from %s (%s)", storage.url(key), exc)
        raise HTTPException(status_code=404, detail="GeoJSON file not found.") from exc
    return Response(content=body, media_type="application/geo+json")


@advanced_viz_endpoint_router.get(
    "/phylogeny/{data_collection_id}/newick", response_class=PlainTextResponse
)
def get_phylogeny_newick(
    data_collection_id: PyObjectId,
    current_user=Depends(get_user_or_anonymous),
) -> str:
    """Return the raw Newick string for a phylogeny DC.

    First tries the copy the CLI uploads at ingest, at
    ``s3://<bucket>/phylogeny/<dc_id>/tree.nwk``: it is readable by any backend,
    whichever machine ran the CLI. Any miss there falls through to the stored
    paths below, which is what reference seeds and older ingests rely on.

    Those stored paths are tried in three ways: (1) prefer the file registered
    by the CLI scan in ``files_collection``; (2) for reference datasets
    (seeded via db_init, never CLI-scanned), traverse the project document
    to find the matching DC under ``workflows[].data_collections[]`` and
    read its ``config.scan.scan_parameters.filename``. DCs are stored
    embedded in the project — there is no top-level ``data_collections``
    document for them — so we can't ``find_one({"_id": dc_oid})`` directly.
    (3) as a last resort, each stored path rewritten onto the container's
    ``/app`` bind mount, which is what makes a host-run CLI ingest readable
    from the backend container.

    The stored paths are user-supplied, so neither kind is read as is: an
    ``s3://`` one goes through the remote-data resolution (never the instance
    credentials, never the instance bucket), a local one only from the bundled
    reference projects or the local-data policy's folders. A refused candidate
    is skipped, and the response never names a path.
    """
    from depictio.api.v1.db import files_collection, projects_collection

    try:
        dc_oid = ObjectId(str(data_collection_id))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid dc_id: {exc}") from exc

    # Same vulnerability class as /advanced_viz/data: caller-supplied dc_id
    # returning raw data — gate on project-level access before any file read.
    _assert_dc_access(dc_oid, current_user)

    # Ingest-time copy (CLI `process_phylogeny_data_collection`); a miss falls through.
    from depictio.models.models.data_collections_types.phylogeny import phylogeny_s3_key

    s3_key = phylogeny_s3_key(str(dc_oid))
    storage = _phylogeny_storage()
    try:
        return storage.read_bytes(s3_key).decode("utf-8")
    except Exception as exc:
        logger.debug(
            "phylogeny newick not read from %s (%s); trying stored paths",
            storage.url(s3_key),
            exc,
        )

    # Build a list of candidate paths and try each. The CLI scan records the
    # *host* path it saw when the user ran depictio-cli on their laptop
    # (``/Users/.../depictio/...``); the backend in Docker can't read that.
    # The project's scan_parameters.filename is the canonical container path
    # (``/app/depictio/...``), so we prefer files_collection when its path is
    # readable and fall through to the project doc otherwise.
    candidates: list[str] = []

    file_doc = files_collection.find_one({"data_collection_id": dc_oid})
    if file_doc and file_doc.get("file_location"):
        candidates.append(str(file_doc["file_location"]))

    project_doc = projects_collection.find_one(
        {"workflows.data_collections._id": dc_oid},
    )
    if project_doc:
        for wf in project_doc.get("workflows", []) or []:
            for dc in wf.get("data_collections", []) or []:
                dc_id_in_doc = dc.get("_id") or dc.get("id")
                if dc_id_in_doc != dc_oid:
                    continue
                scan_cfg = ((dc.get("config") or {}).get("scan") or {}).get("scan_parameters") or {}
                fname = scan_cfg.get("filename")
                if fname and fname not in candidates:
                    candidates.append(str(fname))

    # Dev-loop fallback: the CLI run on the host stores an absolute host path
    # (``/Users/<me>/Gits/.../depictio/projects/...``) that doesn't exist in the
    # container, and the project doc holds that same host path because the same
    # host CLI wrote it. The repo is bind-mounted at ``/app``, so the identical
    # ``depictio/projects/...`` suffix is readable there. Appended last, after
    # every stored path, so a deploy whose paths resolve normally never sees it.
    rewritten = [_container_repo_path(c) for c in candidates if not c.startswith("s3://")]
    host_rewrites = {c for c in rewritten if c and c not in candidates}
    candidates.extend(sorted(host_rewrites))

    if not candidates:
        raise HTTPException(
            status_code=404,
            detail="Phylogeny file not registered (no entry in files_collection and no scan_parameters.filename in the project's DC config).",
        )

    # First readable candidate wins. A refused one is skipped rather than fatal,
    # so a later candidate (a seed path after a stale scan record) still serves.
    from depictio.api.v1.configs.settings_models import server_may_read_local_file
    from depictio.models.s3_access import S3AccessRefused

    project_id = project_doc.get("_id") if project_doc else None
    refused = failed = False
    for c in candidates:
        try:
            if c.startswith("s3://"):
                return _read_phylogeny_s3_location(c, project_id)
            if not server_may_read_local_file(c):
                # A rewrite outside them only means the repo is not mounted at
                # /app here: not applicable, rather than refused.
                if c not in host_rewrites:
                    refused = True
                    logger.warning(
                        "phylogeny newick: %s is outside the folders this server reads", c
                    )
                continue
            if not os.path.isfile(c):
                continue
            with open(c) as fh:
                text = fh.read()
        except S3AccessRefused as exc:
            refused = True
            logger.warning("phylogeny newick: %s refused: %s", c, exc)
            continue
        except Exception as exc:
            failed = True
            logger.warning("phylogeny newick: reading %s failed: %s", c, exc, exc_info=True)
            continue
        if c in host_rewrites:
            logger.info(
                "phylogeny newick resolved through the %s fallback: the stored path(s) %s are "
                "not readable by the backend (host CLI ingest against a containerised backend), "
                "reading %s instead",
                _CONTAINER_REPO_ROOT,
                [p for p in candidates if p not in host_rewrites],
                c,
            )
        return text

    # Server paths go to the log only, never into the response.
    logger.warning("phylogeny newick: no readable location among %s", candidates)
    if failed:
        raise HTTPException(status_code=500, detail="Failed to read phylogeny")
    if refused:
        raise HTTPException(
            status_code=403,
            detail="The phylogeny file's stored location is not one this server may read.",
        )
    raise HTTPException(status_code=404, detail="Phylogeny file not found")


# POST /structure/resolve (molecule_3d): lives in its own module, see its docstring.
from depictio.api.v1.endpoints.advanced_viz_endpoints.structure_resolver import (  # noqa: E402
    resolve_structure,
)

advanced_viz_endpoint_router.add_api_route(
    "/structure/resolve", resolve_structure, methods=["POST"]
)
