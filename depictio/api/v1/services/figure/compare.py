"""Temporary comparison figures: "Compare by this label" (#1376).

A reader's session label becomes a set of selection groups (see ``groups.py``).
This builds a figure *from those groups alone*, from a closed list of types,
so a reader can compare a measure across the label without editing the
dashboard. Nothing here is stored.

The trust boundary is ``sanitize_compare_request``: the body names a type from
``COMPARE_TYPES``, a data collection, one measure column and the groups, and
nothing else. A body carrying a figure, a component definition or code is
refused, the same rule that retired ``component_overrides``. The server builds
the Plotly figure itself, so no author-supplied figure or code ever runs.
"""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go
import polars as pl

from depictio.api.v1.services.figure.groups import (
    GROUP_COLUMN,
    OTHER_LABEL,
    group_annotation_expr,
    sanitize_group_defs,
)

#: The figure types a comparison may draw, in the order the picker lists them.
COMPARE_TYPES: tuple[str, ...] = ("box", "violin", "bar", "count")

#: Keys the request may carry. Anything else is a 400, so a client cannot hand
#: the server a figure, a definition or code to draw.
_ALLOWED_KEYS = frozenset(
    {"type", "dc_id", "y_column", "groups", "theme", "as_of_version", "data_versions"}
)

_MAX_COLUMN_LENGTH = 200


class CompareRequestError(ValueError):
    """A comparison request that is not one the route draws."""


def sanitize_compare_request(body: Any) -> dict[str, Any]:
    """Validate an untrusted body into ``{type, dc_id, y_column, groups, theme}``."""
    if not isinstance(body, dict):
        raise CompareRequestError("The request body must be an object.")
    extra = sorted(set(body) - _ALLOWED_KEYS)
    if extra:
        raise CompareRequestError(f"Unsupported field(s): {', '.join(extra)}.")
    kind = body.get("type")
    if kind not in COMPARE_TYPES:
        raise CompareRequestError(f"type must be one of: {', '.join(COMPARE_TYPES)}.")
    dc_id = body.get("dc_id")
    if not isinstance(dc_id, str) or not dc_id.strip():
        raise CompareRequestError("dc_id is required.")
    y_column = body.get("y_column")
    if kind == "count":
        # A count draws rows per group; a measure would be ignored.
        y_column = None
    elif not isinstance(y_column, str) or not y_column.strip():
        raise CompareRequestError("y_column is required for this type.")
    else:
        y_column = y_column.strip()
        if len(y_column) > _MAX_COLUMN_LENGTH:
            raise CompareRequestError("y_column is too long.")
    groups = sanitize_group_defs(body.get("groups"))
    if not groups:
        raise CompareRequestError("At least one group is required.")
    theme = "dark" if body.get("theme") == "dark" else "light"
    return {
        "type": kind,
        "dc_id": dc_id.strip(),
        "y_column": y_column,
        "groups": groups,
        "theme": theme,
    }


def _grouped(frame: pl.DataFrame, groups: list[dict]) -> pl.DataFrame:
    """The rows that fall in a group, labelled with its name (first match wins)."""
    expr = group_annotation_expr(groups, frame.columns, dict(frame.schema))
    if expr is None:
        return frame.head(0).with_columns(pl.lit(None, dtype=pl.Utf8).alias(GROUP_COLUMN))
    return frame.with_columns(expr).filter(pl.col(GROUP_COLUMN) != OTHER_LABEL)


def build_compare_figure(
    frame: pl.DataFrame,
    kind: str,
    y_column: str | None,
    groups: list[dict],
    theme: str = "light",
) -> dict[str, Any]:
    """The Plotly figure (JSON-safe dict) comparing ``y_column`` across ``groups``."""
    if kind not in COMPARE_TYPES:
        raise CompareRequestError(f"type must be one of: {', '.join(COMPARE_TYPES)}.")
    rows = _grouped(frame, groups)
    fig = go.Figure()
    if kind == "count":
        counts = rows.group_by(GROUP_COLUMN).len()
        by_name = dict(zip(counts[GROUP_COLUMN].to_list(), counts["len"].to_list(), strict=True))
        fig.add_bar(
            x=[g["name"] for g in groups],
            y=[int(by_name.get(g["name"], 0)) for g in groups],
            marker={"color": [g["color"] for g in groups]},
        )
        fig.update_yaxes(title_text="Rows")
    else:
        assert y_column is not None
        measure = rows.with_columns(pl.col(y_column).cast(pl.Float64, strict=False)).drop_nulls(
            y_column
        )
        if kind in ("box", "violin"):
            trace = go.Box if kind == "box" else go.Violin
            for g in groups:
                values = measure.filter(pl.col(GROUP_COLUMN) == g["name"])[y_column].to_list()
                if not values:
                    continue
                fig.add_trace(
                    trace(y=values, name=g["name"], marker={"color": g["color"]}, showlegend=False)
                )
        else:
            stats = measure.group_by(GROUP_COLUMN).agg(
                pl.col(y_column).mean().alias("mean"), pl.col(y_column).std().alias("sd")
            )
            by_name = {r[GROUP_COLUMN]: r for r in stats.iter_rows(named=True)}
            present = [g for g in groups if g["name"] in by_name]
            fig.add_bar(
                x=[g["name"] for g in present],
                y=[by_name[g["name"]]["mean"] for g in present],
                error_y={
                    "type": "data",
                    "array": [by_name[g["name"]]["sd"] or 0.0 for g in present],
                },
                marker={"color": [g["color"] for g in present]},
            )
        fig.update_yaxes(title_text=y_column)
    fig.update_layout(
        template="plotly_dark" if theme == "dark" else "plotly_white",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin={"l": 56, "r": 16, "t": 16, "b": 48},
        showlegend=False,
    )
    import json

    return json.loads(fig.to_json())
