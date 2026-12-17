"""
Cross-DC filter link resolution.

Originally part of ``depictio.dash.utils``; relocated here so the React-facing
API endpoints (``bulk_compute_cards``, ``render_figure``, ``render_table``,
``render_map``, ``render_image_paths``) can call it without importing from the
Dash package. The Dash module re-exports these names so existing Dash callbacks
keep working unchanged.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

import httpx

from depictio.api.v1.configs.config import API_BASE_URL
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.deltatables_utils import LINK_NO_MATCH
from depictio.models.models.links import resolve_link_tag_refs

# Cache for link resolution results
_link_resolution_cache: Dict[str, Dict[str, Any]] = {}
LINK_RESOLUTION_CACHE_TTL_SECONDS = 300  # 5 minutes

# Resolution now scans lazily with the two needed columns projected, so it is far
# cheaper than the previous eager full-table read — but a translation whose join
# column is near-unique still returns millions of values, and that is a design
# limit, not a slow network. Keep the ceiling low enough that it surfaces as an
# error the user can act on instead of a request nobody ever answers.
LINK_RESOLUTION_TIMEOUT_S = 30.0


# How many links a filter may travel before we stop looking. A chain costs one
# resolution per hop and each hop's output is the next hop's input, so depth is
# multiplicative in both latency and value-list size — this is a safety rail, not
# a modelling limit. Three covers metadata -> samples -> features, which is the
# deepest real topology we ship.
MAX_LINK_HOPS = 3

# The ``source`` of a filter that is a saved analysis group (or one panel of a
# split): the projection ``selectionGroups.ts`` builds, whose `GROUP_FILTER_SOURCE`
# is the same string.
GROUP_FILTER_SOURCE = "group_filter"


class LinkResolutionError(RuntimeError):
    """A link could not be resolved — as opposed to resolving to nothing.

    The two must never be conflated. "Resolved to no values" is an answer: the
    filter matches nothing on the target, and the component should show an empty
    result. "Failed to resolve" is the absence of an answer, and the only honest
    responses are to raise or to show nothing — never to drop the filter, which
    renders every row and is indistinguishable from a filter the user didn't set.

    This used to be swallowed: a timeout returned ``None``, the caller read that
    as "no link filters", and the component came back unfiltered with no error
    anywhere.
    """


def _link_target_column(link: dict, resolved: dict | None = None) -> str | None:
    """The column a link's resolved values name on the *target* DC.

    Preference order (each falls through on ``None``, so an explicit ``or``
    chain rather than ``dict.get(key, default)``):

      1. ``resolved.target_column`` — explicit, if the resolver ever returns it.
      2. ``link_config.target_field`` — for resolvers that rename across DCs
         (e.g. MultiQC ``sample_mapping``). Often null for ``direct``.
      3. ``link.source_column`` — the link's join column. For a direct
         table->table link the join column has the same name on both sides.

    Never the user's filter column: that names something the target DC may not
    have, and ``apply_runtime_filters`` drops an unknown column silently — every
    row comes back and the component looks like it never filtered.
    """
    link_config = link.get("link_config") or {}
    return (
        (resolved or {}).get("target_column")
        or link_config.get("target_field")
        or link.get("source_column")
    )


# Marks a path hop that walks its link against the declared direction. A private
# key on a copy of the link dict: it never reaches the API or the database.
_REVERSED = "_depictio_reversed"

# The filter source a genome region travels under, written by the genome_view
# brush and by any sidebar control bound to the same two columns. Mirrors
# ``genomeRegionFilters`` in packages/depictio-react-core/src/selection.ts.
GENOME_SELECTION_SOURCE = "genome_selection"

# Which half of the region pair a filter is, by its component type. The pair is
# emitted as a unit, so the component type identifies the role without the link
# having to name the source-side coordinate column.
_REGION_ROLE_BY_COMPONENT = {
    "MultiSelect": "chrom",
    "Select": "chrom",
    "RangeSlider": "pos",
    "Slider": "pos",
}


# Interactive components whose value is a [low, high] pair, not a value set.
_RANGE_COMPONENTS = frozenset({"RangeSlider", "DateRangePicker"})


def _is_range_filter(source_filter: dict) -> bool:
    """True for a slider filter: its two values are a span, not two members."""
    meta = source_filter.get("metadata") or {}
    component = str(
        meta.get("interactive_component_type")
        or source_filter.get("interactive_component_type")
        or ""
    )
    value = source_filter.get("value")
    return component in _RANGE_COMPONENTS and isinstance(value, list) and len(value) == 2


def _is_text_filter(source_filter: dict) -> bool:
    """True for a TextInput filter."""
    meta = source_filter.get("metadata") or {}
    return (
        meta.get("interactive_component_type") or source_filter.get("interactive_component_type")
    ) == "TextInput"


def _text_match_spec(source_filter: dict) -> dict | None:
    """``{case_sensitive, match_mode}`` for a TextInput filter worth resolving, else ``None``.

    A text pattern cannot be translated like a list of ids, so it is resolved the
    way a range is: the origin collection keeps the rows whose column matches, and
    the link's join values of those rows are what the target is filtered on. An
    empty pattern, or one the regex engine rejects, filters nothing on the origin
    either, so it contributes nothing here.
    """
    from depictio.api.v1.deltatables_utils import (
        is_valid_text_pattern,
        normalize_text_filter_options,
    )

    if not _is_text_filter(source_filter):
        return None
    meta = source_filter.get("metadata") or {}
    value = source_filter.get("value")
    if not isinstance(value, str) or not value.strip():
        return None
    case_sensitive, match_mode = normalize_text_filter_options(
        meta.get("case_sensitive", source_filter.get("case_sensitive")),
        meta.get("match_mode", source_filter.get("match_mode")),
    )
    if not is_valid_text_pattern(value, match_mode):
        return None
    return {"case_sensitive": case_sensitive, "match_mode": match_mode}


def _is_region_link(link: dict) -> bool:
    """True for a link that renames a genomic region rather than resolving values."""
    return (link.get("link_config") or {}).get("resolver") == "region"


# The position half of a region pair carries the chromosome half's index with
# this suffix (``genomePosFilterIndex``), which is how the two are paired back
# up when one collection publishes more than one region.
_GENOME_POS_INDEX_SUFFIX = "::pos"


def _region_halves(source_filters: list, source_column: str) -> tuple[dict | None, dict | None]:
    """The (chromosome, position) filters of one region pair on one DC.

    ``source_column`` names the chromosome column the link follows, so a
    collection carrying two coordinate bindings (a junction table and its
    coverage, say) can be linked once per binding. Left empty, the first
    region pair found wins.

    The position half is matched by index rather than by column, because that
    is what ties it to *its* chromosome: the brush writes it as the chromosome
    filter's index plus ``::pos``.
    """
    chrom_half: dict | None = None
    positions: dict[str, dict] = {}
    for f in source_filters:
        if not isinstance(f, dict) or f.get("source") != GENOME_SELECTION_SOURCE:
            continue
        if f.get("value") in (None, [], "", False):
            continue
        meta = f.get("metadata") or {}
        component = str(
            meta.get("interactive_component_type") or f.get("interactive_component_type") or ""
        )
        role = _REGION_ROLE_BY_COMPONENT.get(component)
        if role == "pos":
            positions[str(f.get("index", ""))] = f
        elif role == "chrom" and chrom_half is None:
            column = str(meta.get("column_name") or f.get("column_name") or "")
            if not source_column or column == source_column:
                chrom_half = f
    if chrom_half is None:
        return None, None
    chrom_index = str(chrom_half.get("index", ""))
    pos_half = positions.get(f"{chrom_index}{_GENOME_POS_INDEX_SUFFIX}")
    if pos_half is None and len(positions) == 1:
        # A sidebar RangeSlider is not indexed off the chromosome control, so
        # an unambiguous single range still pairs with the chromosome.
        pos_half = next(iter(positions.values()))
    return chrom_half, pos_half


def _is_reversed(hop: dict) -> bool:
    return bool(hop.get(_REVERSED))


def _hop_ends(hop: dict) -> tuple[str, str]:
    """``(from_dc, to_dc)`` for a path hop, in the direction it is walked."""
    source = str(hop.get("source_dc_id", ""))
    target = str(hop.get("target_dc_id", ""))
    return (target, source) if _is_reversed(hop) else (source, target)


def _hop_target_column(hop: dict, resolved: dict | None = None) -> str | None:
    """The column a hop's resolved values name on the DC the hop arrives at.

    Walked forwards, that is ``_link_target_column``. Walked backwards, the
    values arrive on the link's *source*, whose join column is ``source_column``
    by definition; ``target_field`` names the other end and must not be used.
    """
    if _is_reversed(hop):
        return hop.get("source_column")
    return _link_target_column(hop, resolved)


def _link_paths(
    project_links: list[dict],
    origin_dc: str,
    target_dc_id: str,
    max_hops: int = MAX_LINK_HOPS,
    allow_reverse: bool = False,
) -> list[list[dict]]:
    """Every enabled link path from ``origin_dc`` to ``target_dc_id``.

    Filters do not only travel one hop. With A -> B -> C, a filter on A must
    still narrow a component reading C even though no A -> C link exists; the
    original implementation only matched links whose target *was* the component's
    DC, so anything beyond a direct neighbour silently went unfiltered.

    Breadth-first so the shortest path to a target is found first, and a DC is
    never revisited within a path (cycles in the link graph are legal to declare
    and would otherwise loop forever).

    ``allow_reverse`` also lets a path walk a ``direct`` link from its target
    back to its source, as a hop marked reversed (see ``_hop_ends``). A direct
    link joins equal values, so it answers the question in both directions; the
    other resolvers rename or expand values one way and have no inverse. Only
    selection groups ask for this: in a star-shaped project a group drawn on one
    leaf otherwise reaches none of its siblings. Dashboard filters keep the
    declared direction.

    Returned shortest first; at equal length, paths with fewer reversed hops
    come first, so a declared route always wins over an inferred one.
    """
    if origin_dc == target_dc_id:
        return []

    edges: dict[str, list[dict]] = {}
    # Region links are not value routes: they rename a chromosome and a
    # coordinate column and resolve nothing, so walking one through
    # ``resolve_link_values`` would scan a coordinate column for values that
    # need no translation. ``region_link_filters`` handles them instead.
    enabled = [
        link for link in project_links if link.get("enabled", True) and not _is_region_link(link)
    ]
    for link in enabled:
        edges.setdefault(str(link.get("source_dc_id", "")), []).append(link)
    if allow_reverse:
        for link in enabled:
            if (link.get("link_config") or {}).get("resolver", "direct") != "direct":
                continue
            reversed_hop = {**link, _REVERSED: True}
            edges.setdefault(str(link.get("target_dc_id", "")), []).append(reversed_hop)

    paths: list[list[dict]] = []
    # (current DC, path taken, DCs already on that path)
    queue: list[tuple[str, list[dict], set[str]]] = [(origin_dc, [], {origin_dc})]
    while queue:
        dc, path, seen = queue.pop(0)
        if len(path) >= max_hops:
            continue
        for hop in edges.get(dc, []):
            _, nxt = _hop_ends(hop)
            if not nxt or nxt in seen:
                continue
            if nxt == target_dc_id:
                paths.append(path + [hop])
            else:
                queue.append((nxt, path + [hop], seen | {nxt}))
    # Stable, so a forward-only graph keeps its breadth-first order exactly.
    paths.sort(key=lambda p: (len(p), sum(_is_reversed(hop) for hop in p)))
    return paths


def _walk_link_path(
    path: list[dict],
    project_id: str,
    origin_column: str,
    origin_values: list,
    access_token: str,
    component_type: str,
    range_filter: bool = False,
    text_match: dict | None = None,
) -> tuple[str | None, list]:
    """Resolve a filter along a chain of links, hop by hop.

    ``range_filter`` applies to the first hop only: the origin values are the
    slider's ``[low, high]``, every later hop receives the discrete join values
    the previous one resolved. ``text_match`` is the same for a TextInput: the
    origin value is ``[pattern]``, matched against the origin column on the first
    hop.

    Each hop translates the values it receives into the next DC's join column;
    that output becomes the next hop's input.

    Returns ``(target_column, values)``. Three outcomes, and keeping them apart
    is the whole point:

    * **values** — the filter translated successfully.
    * **empty list** — it translated to nothing: the filter is satisfiable on
      the source but matches no row here, so the component must show no rows.
      The caller turns this into a ``LINK_NO_MATCH`` filter, because an empty
      value list would be read downstream as "no filter" and render everything.
    * **``(None, [])``** — the chain is unusable (no target column). Distinct
      from the above; the caller drops it rather than claiming a result.

    A failed resolution does not return at all — ``resolve_link_values`` raises
    ``LinkResolutionError`` so a timeout can never masquerade as "no filter".

    A hop marked reversed (see ``_link_paths``) walks its link from target to
    source: the resolver is asked with ``reverse=True``, and the values it
    returns name the link's ``source_column`` (see ``_hop_target_column``).
    """
    column, values = origin_column, origin_values
    for hop, link in enumerate(path):
        source_dc, next_dc = _hop_ends(link)
        resolved = resolve_link_values(
            project_id=project_id,
            source_dc_id=source_dc,
            source_column=column,
            filter_values=values,
            target_dc_id=next_dc,
            token=access_token,
            reverse=_is_reversed(link),
            range_filter=range_filter and hop == 0,
            text_match=text_match if hop == 0 else None,
        )
        final_column = _hop_target_column(path[-1])
        if resolved is None:
            # No link declared for this hop (404). Nothing to translate through.
            logger.info(
                f"[{component_type}] Link chain stopped at hop {hop + 1}/{len(path)} "
                f"({source_dc[:8]} -> {next_dc[:8]}): no link"
            )
            return None, []
        if not resolved.get("resolved_values"):
            # Resolved, to nothing. Every later hop would also be empty, so stop
            # here and report the empty match on the FINAL target column.
            logger.info(
                f"[{component_type}] Link chain matched nothing at hop "
                f"{hop + 1}/{len(path)} ({source_dc[:8]} -> {next_dc[:8]})"
            )
            return final_column, []
        values = resolved["resolved_values"]
        column = _hop_target_column(link, resolved)
        if not column:
            logger.warning(
                f"[{component_type}] Skipping link {link.get('id')!r} at hop {hop + 1}: "
                f"could not resolve a target column "
                f"(link.source_column={link.get('source_column')!r}, "
                f"link_config.target_field={(link.get('link_config') or {}).get('target_field')!r})"
            )
            return None, []
    return column, values


def _agg_hash(dc_id: str) -> str:
    """A DC's ``aggregation_hash``, for use as a cache-key salt.

    The hash is derived from the Delta log (table version + active files), so
    it changes whenever the data behind the DC changes — which is what lets a
    cache key expire on *data* change rather than only on elapsed time. The
    ``aggregation_version`` counter would also move on a re-ingest, but it only
    counts writes; the hash describes the state they produced.

    Returns ``"?"`` when it can't be read, so a failed lookup produces a key
    that never collides with a real hash — stale data is the failure mode worth
    avoiding here, an extra resolution is not.
    """
    try:
        from depictio.api.v1.deltatables_utils import _get_aggregation_hash

        return str(_get_aggregation_hash(str(dc_id)) or "none")
    except Exception:
        return "?"


def resolve_link_values(
    project_id: str,
    source_dc_id: str,
    source_column: str,
    filter_values: list,
    target_dc_id: str,
    token: str | None,
    use_cache: bool = True,
    reverse: bool = False,
    range_filter: bool = False,
    text_match: dict | None = None,
) -> Optional[Dict[str, Any]]:
    """Resolve filtered values from source DC to target DC via link.

    ``reverse`` asks for a ``direct`` link declared ``target_dc_id ->
    source_dc_id`` to be walked backwards (see ``_link_paths``). The endpoint
    answers 404 for any other resolver, which reads here as "no link".

    ``range_filter`` says ``filter_values`` is a ``[low, high]`` pair to read as
    a span on ``source_column`` (see ``LinkResolutionRequest.range_filter``).
    ``text_match`` says ``filter_values`` is ``[pattern]``, matched against
    ``source_column`` (see ``LinkResolutionRequest.text_match``).
    """
    if not token:
        logger.warning("No token provided for link resolution")
        return None

    if not filter_values:
        return None

    # Salted with both DCs' aggregation_hash: a link resolves which target rows
    # correspond to the filtered source rows, so any update to either side
    # changes the correct answer. Without the salt this cache kept serving the
    # pre-update resolution for its full 5-minute TTL and the affected rows were
    # simply absent from every linked component — with nothing to indicate it.
    versions = f"{_agg_hash(source_dc_id)}_{_agg_hash(target_dc_id)}"
    direction = "rev" if reverse else "fwd"
    shape = "range" if range_filter else "set"
    if text_match:
        shape = f"text{int(bool(text_match.get('case_sensitive')))}{text_match.get('match_mode')}"
    cache_key = (
        f"link_{project_id}_{source_dc_id}_{target_dc_id}_{direction}_{shape}_{versions}_"
        f"{hash(tuple(sorted(str(v) for v in filter_values)))}"
    )

    if use_cache and cache_key in _link_resolution_cache:
        cached = _link_resolution_cache[cache_key]
        if time.time() - cached.get("timestamp", 0) < LINK_RESOLUTION_CACHE_TTL_SECONDS:
            return cached.get("data")
        else:
            del _link_resolution_cache[cache_key]

    payload = {
        "source_dc_id": source_dc_id,
        "source_column": source_column,
        "filter_values": filter_values,
        "target_dc_id": target_dc_id,
        "reverse": reverse,
        "range_filter": range_filter,
        **({"text_match": text_match} if text_match else {}),
    }

    try:
        response = httpx.post(
            f"{API_BASE_URL}/depictio/api/v1/links/{project_id}/resolve",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            timeout=LINK_RESOLUTION_TIMEOUT_S,
        )

        if response.status_code == 200:
            result = response.json()
            if use_cache:
                _link_resolution_cache[cache_key] = {
                    "data": result,
                    "timestamp": time.time(),
                }
            return result

        elif response.status_code == 404:
            # No such link. That is a real answer — there is nothing to resolve
            # — so it stays a quiet ``None``.
            return None

        else:
            raise LinkResolutionError(
                f"Link resolution failed for {source_dc_id} -> {target_dc_id}: "
                f"HTTP {response.status_code} {response.text[:200]}"
            )

    except httpx.TimeoutException as e:
        # Loud. Previously this returned None, the caller read it as "no link
        # filters to add", and the component rendered EVERY row — a wrong answer
        # presented as a normal one. An error the user can see is strictly
        # better than silently unfiltered data.
        raise LinkResolutionError(
            f"Link resolution timed out after {LINK_RESOLUTION_TIMEOUT_S:.0f}s for "
            f"{source_dc_id} -> {target_dc_id}. The source data collection is too "
            f"large to translate this filter through."
        ) from e
    except LinkResolutionError:
        raise
    except Exception as e:
        raise LinkResolutionError(
            f"Link resolution error for {source_dc_id} -> {target_dc_id}: {e}"
        ) from e


def get_multiqc_sample_mappings(
    project_id: str,
    dc_id: str,
    token: str | None,
) -> dict[str, list[str]]:
    """Fetch aggregated sample mappings for a MultiQC data collection."""
    if not token:
        logger.warning("No token provided for fetching sample mappings")
        return {}

    try:
        response = httpx.get(
            f"{API_BASE_URL}/depictio/api/v1/links/{project_id}/multiqc/{dc_id}/sample-mappings",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5.0,
        )

        if response.status_code == 200:
            return response.json()
        else:
            logger.warning(
                f"Failed to fetch sample mappings for {dc_id}: "
                f"{response.status_code} - {response.text[:100]}"
            )
            return {}

    except httpx.TimeoutException:
        logger.warning(f"Sample mappings fetch timed out for {dc_id}")
        return {}
    except Exception as e:
        logger.error(f"Sample mappings fetch error: {e}")
        return {}


def get_links_for_target_dc(
    project_id: str,
    target_dc_id: str,
    token: str | None,
) -> list[Dict[str, Any]]:
    """Get all links where the specified DC is the target."""
    if not token:
        logger.warning("No token provided for fetching links")
        return []

    try:
        response = httpx.get(
            f"{API_BASE_URL}/depictio/api/v1/links/{project_id}/target/{target_dc_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5.0,
        )

        if response.status_code == 200:
            return response.json()
        else:
            return []

    except Exception as e:
        logger.warning(f"Failed to fetch links for target DC {target_dc_id}: {e}")
        return []


def get_links_for_source_dc(
    project_id: str,
    source_dc_id: str,
    token: str | None,
) -> list[Dict[str, Any]]:
    """Get all links where the specified DC is the source."""
    if not token:
        logger.warning("No token provided for fetching links")
        return []

    try:
        response = httpx.get(
            f"{API_BASE_URL}/depictio/api/v1/links/{project_id}/source/{source_dc_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5.0,
        )

        if response.status_code == 200:
            return response.json()
        else:
            return []

    except Exception as e:
        logger.warning(f"Failed to fetch links for source DC {source_dc_id}: {e}")
        return []


def clear_link_resolution_cache():
    """Clear the link resolution cache."""
    _link_resolution_cache.clear()


def _project_links(project_metadata: dict | None) -> tuple[str, list[dict]]:
    """``(project_id, declared links)`` out of a project-metadata envelope.

    Resolves template-time ``tag:`` link placeholders on the way out (see
    ``resolve_link_tag_refs``) so every caller walks a graph of real ids.
    """
    project_data = (project_metadata or {}).get("project", {}) or {}
    resolve_link_tag_refs(project_data)
    return str(project_data.get("_id", "")), list(project_data.get("links") or [])


def resolve_values_via_links(
    project_metadata: dict | None,
    origin_dc_id: str,
    origin_column: str,
    values: list,
    target_dc_id: str,
    access_token: str | None,
    component_type: str = "unknown",
) -> tuple[str, list] | None:
    """Translate one value set from one data collection onto another.

    The single-translation entry point shared by the two cross-DC features.
    Dashboard filters go through ``extend_filters_via_links``, which emits one
    synthetic filter per declared route because a component can carry several
    filters at once. A *selection group* needs exactly one answer — it annotates
    one column — so here the SHORTEST declared route wins and the rest are not
    walked: a second route naming a different target column has nothing to add,
    and walking it would only cost another resolution.

    Returns ``(target_column, target_values)``, or ``None`` when no usable route
    exists. The two are not the same and must not be conflated (same rule as
    ``_walk_link_path``): an empty ``target_values`` means the route resolved,
    to nothing — the values are satisfiable on the origin but name no row here.

    ``target_column`` is whatever ``_hop_target_column`` decides for the last
    hop: forwards, the resolver's explicit column, else the link's
    ``target_field``, else its ``source_column`` (the join column); backwards,
    the link's ``source_column``. Never ``origin_column``: that names something
    the target DC may not have, and a caller that used it would match nothing
    or, worse, everything.

    Raises ``LinkResolutionError`` when a hop could not be resolved at all.
    """
    if not (origin_dc_id and origin_column and values and target_dc_id and access_token):
        return None
    if origin_dc_id == target_dc_id:
        return None

    project_id, project_links = _project_links(project_metadata)
    if not project_id or not project_links:
        return None

    # Unlike dashboard filters, groups may walk ``direct`` links backwards (see
    # ``_link_paths``): projected that way, a group becomes the rows of the link's
    # source that carry its values.
    for path in _link_paths(project_links, origin_dc_id, target_dc_id, allow_reverse=True):
        target_column, resolved_values = _walk_link_path(
            path=path,
            project_id=project_id,
            origin_column=origin_column,
            origin_values=list(values),
            access_token=access_token,
            component_type=component_type,
        )
        if target_column:
            return target_column, resolved_values
    return None


def region_link_filters(
    target_dc_id: str,
    filters_by_dc: dict,
    project_links: list[dict],
    component_type: str = "unknown",
) -> list:
    """Rewrite genome-region filters onto a target DC's own coordinate columns.

    A region is not a value set, it is a chromosome name and a base-pair
    interval, and both mean the same thing in every collection of the same
    assembly. So a ``region`` link needs no resolution and no data read: it
    only says which columns carry the chromosome and the coordinate on the
    target, and the two filters are re-emitted under those names.

    This is what the hic Genome-architecture tab asks for in its own comment:
    one brush on a genome_view narrowing the matrix, the insulation track and
    the boundary calls, each of which is a separate collection with its own
    column names.

    One hop only, deliberately. A chain of renames is still the same region,
    so a second hop would add nothing but a way for two links to disagree.

    Returns the synthetic filters to apply, in the shape ``add_filter``
    already understands (``MultiSelect`` on the chromosome, ``RangeSlider`` on
    the coordinate).
    """
    out: list = []
    region_links = [
        link
        for link in project_links
        if link.get("enabled", True)
        and _is_region_link(link)
        and str(link.get("target_dc_id", "")) == str(target_dc_id)
    ]
    if not region_links:
        return out

    for link in region_links:
        origin_dc = str(link.get("source_dc_id", ""))
        if not origin_dc or origin_dc == str(target_dc_id):
            continue
        columns = (link.get("link_config") or {}).get("columns") or {}
        chrom_col = columns.get("chrom")
        pos_col = columns.get("pos")
        if not chrom_col or not pos_col:
            logger.warning(
                f"[{component_type}] region link {link.get('id')} names no "
                "chrom/pos columns on its target; skipped"
            )
            continue

        source_column = str(link.get("source_column") or "")
        chrom_half, pos_half = _region_halves(filters_by_dc.get(origin_dc, []) or [], source_column)
        # The chromosome half is what makes a coordinate range mean anything:
        # 12 000 000 to 13 000 000 on no named contig would narrow every contig
        # of the target at once. So the pair travels together or not at all.
        if not chrom_half:
            continue
        for role, source_filter, target_column in (
            ("chrom", chrom_half, chrom_col),
            ("pos", pos_half, pos_col),
        ):
            if not source_filter:
                continue
            meta = source_filter.get("metadata") or {}
            component = str(
                meta.get("interactive_component_type")
                or source_filter.get("interactive_component_type")
                or ""
            )
            out.append(
                {
                    "index": f"region_link_{link.get('id', '?')}_{role}",
                    "value": source_filter.get("value"),
                    "source": GENOME_SELECTION_SOURCE,
                    "metadata": {
                        "dc_id": str(target_dc_id),
                        "column_name": target_column,
                        "interactive_component_type": component,
                    },
                }
            )
    if out:
        logger.debug(
            f"[{component_type}] region links rewrote {len(out)} filter(s) onto "
            f"{str(target_dc_id)[:8]}"
        )
    return out


def extend_filters_via_links(
    target_dc_id: str,
    filters_by_dc: dict,
    project_metadata: dict | None,
    access_token: str | None,
    component_type: str = "unknown",
) -> list:
    """
    Extend filters using DC links for cross-DC filtering.

    When a filter is on a source DC that has a link to the target DC,
    resolve the filter values through the link. This enables components
    to be filtered by interactive components from linked data collections.

    Args:
        target_dc_id: The target component's data collection ID
        filters_by_dc: Dictionary mapping DC IDs to their filters
        project_metadata: Project metadata containing link definitions
        access_token: Authentication token for API calls
        component_type: Component type for logging (e.g., "figure", "image")

    Returns:
        List of filters to apply (resolved via links)
    """
    link_filters: list = []

    if not project_metadata:
        logger.info(f"[{component_type}] Link resolution skipped: no project metadata")
        return link_filters

    # Region links first, and without the access-token guard: they rename two
    # columns and read nothing, so there is no API call to authenticate.
    _, all_links = _project_links(project_metadata)
    link_filters.extend(
        region_link_filters(
            target_dc_id=target_dc_id,
            filters_by_dc=filters_by_dc,
            project_links=all_links,
            component_type=component_type,
        )
    )

    if not access_token:
        logger.info(f"[{component_type}] Link resolution skipped: no access token")
        return link_filters

    project_id, project_links = _project_links(project_metadata)

    if not project_id or not project_links:
        return link_filters

    # Walk the link GRAPH, not just direct neighbours: a filter on A must still
    # reach a component on C when the project declares A -> B -> C. Only links
    # whose target was the component's own DC used to be considered, so anything
    # further than one hop was silently ignored — the component rendered
    # unfiltered with nothing to indicate it.
    for origin_dc, source_filters in filters_by_dc.items():
        if origin_dc == target_dc_id:
            continue  # same DC: the filter already applies natively

        active_source_filters = [
            f for f in source_filters if f.get("value") not in [None, [], "", False]
        ]
        if not active_source_filters:
            continue

        paths = _link_paths(project_links, origin_dc, target_dc_id)
        # A saved group (a split's panel, its "Other") is the filter form of a
        # selection group, and a selection group may walk a ``direct`` link
        # backwards (see ``_link_paths``): drawn on one leaf of a star-shaped
        # project it must still narrow the leaf's siblings, as its colouring
        # does. Only when no declared route exists, and then one route only,
        # exactly as ``resolve_values_via_links`` answers for a group.
        group_paths: list[list[dict]] = []
        if not paths and any(f.get("source") == GROUP_FILTER_SOURCE for f in active_source_filters):
            group_paths = _link_paths(project_links, origin_dc, target_dc_id, allow_reverse=True)
        if not paths and not group_paths:
            continue

        logger.info(
            f"[{component_type}] {origin_dc[:8]} -> {target_dc_id[:8]}: "
            f"{len(paths or group_paths)} link path(s), depths "
            f"{sorted({len(p) for p in paths or group_paths})}"
        )

        def _resolve_over(path: list[dict], source_filter: dict) -> tuple[bool, dict | None]:
            """``(usable, filter)``: whether the route answered, and what it adds."""
            filter_value = source_filter.get("value", [])
            if not filter_value:
                return False, None
            filter_values = filter_value if isinstance(filter_value, list) else [filter_value]
            origin_column = source_filter.get("metadata", {}).get("column_name", "")
            text_match = _text_match_spec(source_filter)
            if text_match is None and _is_text_filter(source_filter):
                # An unusable pattern filters nothing on its own collection, so it
                # must not narrow this one (resolved as a value set it would
                # match no id at all and empty the target).
                return False, None

            target_column, resolved_values = _walk_link_path(
                path=path,
                project_id=project_id,
                origin_column=origin_column,
                origin_values=filter_values,
                access_token=access_token,
                component_type=component_type,
                range_filter=_is_range_filter(source_filter),
                text_match=text_match,
            )
            if not target_column:
                return False, None  # unusable chain — not a result, so claim nothing

            # One synthetic filter per (path, source filter). The path id
            # keeps two routes to the same target from colliding on index.
            path_id = "_".join(str(link.get("id", "?")) for link in path)
            # A split's "Other" panel ("in none of these") resolves its values
            # like any set, then excludes them on the target. Excluding
            # nothing keeps every row, so a link that matched nothing adds
            # no filter at all rather than LINK_NO_MATCH.
            excludes = bool((source_filter.get("metadata") or {}).get("exclude"))
            if excludes and not resolved_values:
                return True, None
            logger.debug(
                f"[{component_type}] Link chain resolved over {len(path)} hop(s): "
                f"{len(filter_values)} values -> {len(resolved_values)} on "
                f"column '{target_column}'"
            )
            return True, {
                "index": f"link_{path_id}",
                # Empty means "matched nothing", which must survive as a
                # filter. Tagging it keeps it from being read downstream
                # as an unset filter and rendering every row.
                "value": resolved_values,
                "metadata": {
                    "dc_id": target_dc_id,
                    "column_name": target_column,
                    "interactive_component_type": (
                        "MultiSelect" if resolved_values else LINK_NO_MATCH
                    ),
                    **({"exclude": True} if excludes else {}),
                },
            }

        for path in paths:
            for source_filter in active_source_filters:
                _, resolved_filter = _resolve_over(path, source_filter)
                if resolved_filter is not None:
                    link_filters.append(resolved_filter)

        if group_paths:
            for source_filter in active_source_filters:
                if source_filter.get("source") != GROUP_FILTER_SOURCE:
                    continue
                for path in group_paths:
                    usable, resolved_filter = _resolve_over(path, source_filter)
                    if resolved_filter is not None:
                        link_filters.append(resolved_filter)
                    if usable:
                        break

    return link_filters
