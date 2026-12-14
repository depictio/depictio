"""Dash-free payload computer for ``depictio catalog preview`` (React viewer).

Builds, for a catalog output's ``renders_as`` on its bundled ``fixture``, the
``window.__CATALOG_PREVIEW__`` blob the standalone viewer bundle consumes: a list
of ``StoredMetadata`` dicts + a ``data`` map of per-render payloads in the exact
shapes ``packages/depictio-react-core/src/api.ts`` returns. The standalone bundle
renders these through the viewer's real ``ComponentRenderer`` (see
``depictio/viewer/src/catalog-preview/``).

No Dash imports: figures use plotly-express / a trusted exec of the catalog's
code snippet; cards/tables use polars; advanced_viz and multiqc are computed from
the fixture. Components that need a server (image, map, jbrowse) are emitted as
metadata with a note, and the bundle shows that note beside the render's YAML.
"""

from __future__ import annotations

import json
import math
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml

from depictio.models import palettes
from depictio.models.components.advanced_viz.catalog import (
    CATALOG_DIR,
    _config_columns,
    display_kind,
    output_columns,
    role_config_key,
)

# Prebuilt single-file viewer bundle (`pnpm run build:catalog-preview`).
TEMPLATE_PATH = CATALOG_DIR.parent / "viewer" / "dist-catalog-preview" / "catalog-preview.html"

# Prebuilt multi-file catalog site (`pnpm run build:catalog-site`): the bundle
# `depictio catalog export-site` copies next to the per-output JSON it writes.
SITE_BUNDLE_DIR = CATALOG_DIR.parent / "viewer" / "dist-catalog-site"

_CARD_ACCENTS = palettes.categorical()
# Card fields that configure the secondary strip rather than the hero number.
# Copied verbatim onto the preview metadata — `SecondaryMetrics` reads them
# from there, exactly as it does for a saved card.
_CARD_STRIP_META = (
    "secondary_layout",
    "breakdown_col",
    "top_n_count",
    "coverage_max",
    "threshold_value",
    "threshold_direction",
    "threshold_warn",
    "attrition_cols",
    "trend_col",
    "caption",
)
_TABLE_PREVIEW_ROWS = 1000


class CatalogPayloadError(Exception):
    """Raised when a catalog output cannot be turned into a preview payload."""


def _load_fixture_df(output: Any):  # -> pl.DataFrame
    import polars as pl

    # Fixtures are co-located in catalog/<tool>/ and resolved by the model
    # (`_source_dir / fixture`), NOT under projects/.
    path = output.fixture_file()
    if path is None:
        raise CatalogPayloadError(
            f"output {output.id!r} has no 'fixture' to preview — add a bundled sample "
            "co-located in catalog/<tool>/"
        )
    if not path.exists():
        raise CatalogPayloadError(f"fixture not found: {path}")
    if path.suffix == ".parquet":
        return pl.read_parquet(path)
    sep = "\t" if path.suffix == ".tsv" else ","
    return pl.read_csv(path, separator=sep).head(_TABLE_PREVIEW_ROWS)


# ---------------------------------------------------------------------------
# Figure
# ---------------------------------------------------------------------------


def _apply_template(fig, theme: str = "light") -> None:
    """Plot chrome (template, font, text, grid) and default colourway from the shared palette."""
    mode = _normalise_theme(theme)
    chrome = palettes.chrome(mode)
    fig.update_layout(
        template="plotly_dark" if mode == "dark" else "plotly_white",
        colorway=palettes.categorical(None, mode),
        font={"family": palettes.font_family(), "color": chrome["text"]},
        margin={"l": 50, "r": 20, "t": 40, "b": 50},
        autosize=True,
    )
    fig.update_xaxes(
        gridcolor=chrome["grid"], linecolor=chrome["axis_line"], zerolinecolor=chrome["zero"]
    )
    fig.update_yaxes(
        gridcolor=chrome["grid"], linecolor=chrome["axis_line"], zerolinecolor=chrome["zero"]
    )


@contextmanager
def _palette_defaults(theme: str = "light"):
    """Shared palette as plotly-express' default colours while a figure is built.

    ``layout.colorway`` alone does nothing for a px figure: px assigns its colours
    at build time, from ``px.defaults`` when set, and only then from the template.
    Explicit ``color_discrete_sequence`` / ``color_continuous_scale`` in a render's
    kwargs or code still win; only the unset ones take the shared palette.
    """
    import plotly.express as px

    mode = _normalise_theme(theme)
    saved = (px.defaults.color_discrete_sequence, px.defaults.color_continuous_scale)
    px.defaults.color_discrete_sequence = palettes.categorical(None, mode)
    px.defaults.color_continuous_scale = palettes.sequential(None, mode)
    try:
        yield
    finally:
        px.defaults.color_discrete_sequence, px.defaults.color_continuous_scale = saved


def _aggregated_figure(df, render, theme: str):
    """The figure a dashboard tile draws for this render, when it reduces the rows.

    A dashboard reduces a bar, box, histogram or density before plotting (one bar
    per group, not one stacked segment per row), through ``plan_aggregation``. A
    preview that handed the raw fixture to px drew each bar as a stack of thin
    segments split by white lines, a chart no dashboard shows. ``None`` when the
    render is not one the dashboard reduces, as there.
    """
    from depictio.api.v1.services.figure.aggregate import (
        build_aggregated_figure,
        plan_aggregation,
    )

    plan = plan_aggregation(render.visu_type or "", render.dict_kwargs or {})
    if plan is None:
        return None
    return build_aggregated_figure(df.lazy(), plan, _normalise_theme(theme))


def _figure_payload(df, render, theme: str = "light") -> dict[str, Any]:
    import plotly.express as px
    import plotly.graph_objects as go  # noqa: F401 — exposed to catalog code

    if render.code:
        ns: dict[str, Any] = {"df": df, "px": px, "go": go}
        import numpy as np
        import pandas as pd
        import polars as pl

        from depictio.api.v1.services.figure.groups import code_group_globals

        ns.update(pd=pd, pl=pl, np=np)
        # The grouping names a dashboard render binds, at their ungrouped
        # values: a recipe that spreads them must preview exactly as it renders
        # before anyone has saved a group.
        ns.update(code_group_globals())
        try:
            with _palette_defaults(theme):
                exec(render.code, ns)  # noqa: S102 — trusted, repo-authored catalog snippet
        except Exception as exc:
            raise CatalogPayloadError(f"figure code failed: {exc}") from exc
        fig = ns.get("fig")
        if fig is None or not hasattr(fig, "to_plotly_json"):
            raise CatalogPayloadError("figure code did not define a Plotly 'fig'")
    else:
        fn = getattr(px, render.visu_type or "", None)
        if fn is None:
            raise CatalogPayloadError(f"unknown plotly-express visu_type {render.visu_type!r}")
        from depictio.api.v1.services.figure.figure_builder import (
            _prepare_hierarchy,
            add_secondary_axis,
            label_wide_series,
            normalize_series_kwargs,
            pop_secondary_axis,
        )

        # Several y columns and a secondary axis read as the dashboard reads
        # them: the y2 keys are not px's, the builder adds that series itself.
        # The aggregated figure already carries its secondary series.
        kwargs = normalize_series_kwargs(dict(render.dict_kwargs))
        secondary = pop_secondary_axis(kwargs)
        with _palette_defaults(theme):
            fig = _aggregated_figure(df, render, theme)
            if fig is None:
                plot_df = _prepare_hierarchy(df, kwargs)
                fig = fn(plot_df.to_pandas(), **kwargs)
                label_wide_series(fig, kwargs)
                if secondary:
                    add_secondary_axis(fig, plot_df, render.visu_type or "", kwargs, secondary)
        if render.reference_lines:
            # The server builder's own helpers: a `stat` line is placed on the
            # whole fixture, the preview's rows on show, and named as such.
            from depictio.api.v1.services.figure.reference_lines import (
                apply_reference_lines,
                normalise_reference_lines,
                resolve_reference_lines,
            )

            lines = normalise_reference_lines(render.reference_lines)
            apply_reference_lines(
                fig, resolve_reference_lines(lines, df), theme=_normalise_theme(theme)
            )

    _apply_template(fig, theme)
    # The preview draws like a dashboard tile does: the default (overview) style,
    # on the serialised figure, after the template.
    figure = json.loads(fig.to_json())
    try:
        from depictio.api.v1.services.figure.style_presets import apply_figure_style

        figure = apply_figure_style(figure, "default", theme=_normalise_theme(theme))
    except Exception:  # noqa: BLE001 -- a style never costs the preview its figure
        figure = fig.to_plotly_json()
    # The automatic marks (``annotations``), declared or by figure type, like a
    # dashboard tile draws them. A code render cannot declare them and gets
    # none, as in the API worker.
    marks_off = None
    if not render.code:
        from depictio.api.v1.services.figure.annotations import apply_annotations, marks_off_patch

        try:
            plain = figure
            figure = apply_annotations(
                plain, render.annotations, figure_style="default", theme=_normalise_theme(theme)
            )
            # What the preview's "Automatic marks" switch takes off again.
            marks_off = marks_off_patch(figure, plain)
        except Exception:  # noqa: BLE001 -- a mark never costs the preview its figure
            pass
    payload: dict[str, Any] = {
        "figure": figure,
        "metadata": {"visu_type": render.visu_type or "code", "filter_applied": False},
    }
    if marks_off is not None:
        payload["marks_off"] = marks_off
    return payload


# ---------------------------------------------------------------------------
# Card
# ---------------------------------------------------------------------------


def _aggregate(df, column: str, aggregation: str):
    if column not in df.columns:
        raise CatalogPayloadError(f"card column {column!r} absent from fixture {list(df.columns)}")
    col = df[column]
    fn = {
        "count": col.len,
        "sum": col.sum,
        "average": col.mean,
        "median": col.median,
        "min": col.min,
        "max": col.max,
        "variance": col.var,
        "std_dev": col.std,
        "nunique": col.n_unique,
    }.get(aggregation)
    if fn is not None:
        value = fn()
    elif aggregation == "range":
        value = col.max() - col.min()
    elif aggregation in ("q1", "q3"):
        value = col.quantile(0.25 if aggregation == "q1" else 0.75, interpolation="linear")
    elif aggregation == "mode":
        # Polars returns tied modes in hash order, which changes between runs;
        # the server's pandas `mode()` sorts them and takes the first. Same here,
        # so a tie gives the dashboard's value and the export stays reproducible.
        modes = col.drop_nulls().mode().sort()
        value = modes[0] if len(modes) else None
    else:
        raise CatalogPayloadError(f"unsupported card aggregation {aggregation!r}")
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def _box_plot_stats(df, column: str) -> dict[str, Any]:
    """Tukey box-plot stats for the DepictioCard `box_plot` secondary layout.

    Matches the server's ``box_plot_stats`` aggregation shape consumed by
    ``card/SecondaryMetrics.tsx`` (min/max/q1/q3/median/mean + 1.5×IQR whiskers
    + outliers).
    """
    if column not in df.columns:
        raise CatalogPayloadError(f"card column {column!r} absent from fixture {list(df.columns)}")
    col = df[column].drop_nulls()
    if len(col) == 0:
        raise CatalogPayloadError(f"box_plot card column {column!r} has no values")
    q1 = float(col.quantile(0.25, interpolation="linear"))
    q3 = float(col.quantile(0.75, interpolation="linear"))
    iqr = q3 - q1
    lo_fence, hi_fence = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    inside = col.filter((col >= lo_fence) & (col <= hi_fence))
    outliers = col.filter((col < lo_fence) | (col > hi_fence)).to_list()
    return {
        "min": float(col.min()),
        "max": float(col.max()),
        "q1": q1,
        "q3": q3,
        "median": float(col.median()),
        "mean": float(col.mean()),
        "lower_whisker": float(inside.min()) if len(inside) else float(col.min()),
        "upper_whisker": float(inside.max()) if len(inside) else float(col.max()),
        "outliers": [float(x) for x in outliers],
        "outlier_count": len(outliers),
    }


# ---------------------------------------------------------------------------
# Table
# ---------------------------------------------------------------------------


def _table_payload(df) -> dict[str, Any]:
    import polars as pl

    columns = []
    for name in df.columns:
        numeric = df[name].dtype in (
            pl.Int8,
            pl.Int16,
            pl.Int32,
            pl.Int64,
            pl.UInt8,
            pl.UInt16,
            pl.UInt32,
            pl.UInt64,
            pl.Float32,
            pl.Float64,
        )
        columns.append(
            {
                "field": name,
                "headerName": name.replace("_", " ").title(),
                "type": "numericColumn" if numeric else "text",
            }
        )
    return {"columns": columns, "rows": df.to_dicts(), "total": df.height}


# ---------------------------------------------------------------------------
# Advanced viz (client-side `fetchAdvancedVizData` kinds)
# ---------------------------------------------------------------------------

# The two spellings the catalog and the renderer use for the same plot.
_UPSET_KINDS = frozenset({"upset_plot", "upset"})

# Kinds whose renderer offers a column menu at render time — colour-by and
# hover extras on an embedding, the grouping on a rarefaction. On a dashboard
# those menus are filled from ``GET /datacollections/polars_schema`` and the
# column the user picks is fetched on demand; offline the preview can do
# neither, so for these kinds it ships the unbound fixture columns alongside the
# bound roles and advertises them as the DC's schema. Every other kind stays on
# its roles, which is all its renderer ever asks for.
_COLUMN_MENU_KINDS = frozenset({"embedding", "rarefaction"})

# Cell budget for those extra columns, per render. `_load_fixture_df` already
# caps rows, so this only bites on a *wide* fixture — a matrix-shaped output
# would otherwise inline every one of its columns into the bundle for the sake
# of a menu nobody would scroll that far down.
_COLUMN_MENU_CELL_BUDGET = 20_000


def _menu_columns(df, bound: list[str]) -> list[str]:
    """Unbound fixture columns worth shipping for a ``_COLUMN_MENU_KINDS`` render."""
    budget = _COLUMN_MENU_CELL_BUDGET
    extra: list[str] = []
    for col in df.columns:
        if col in bound or df.height > budget:
            continue
        budget -= df.height
        extra.append(col)
    return extra


def _column_menu_support(df, dc_id: str, data: dict[str, Any], columns: list[str]) -> None:
    """Answer the per-DC endpoints a render-time column menu reads.

    ``fetchPolarsSchema`` names what can be picked and ``fetchUniqueValues``
    orders a categorical legend. Only the columns the payload actually carries
    are advertised, so the menu can never offer one whose values the offline
    bundle left out.
    """
    data["schemas"][dc_id] = {name: str(df.schema[name]) for name in columns}
    for name in columns:
        col = df[name]
        if col.dtype.is_numeric() or col.n_unique() > _UNIQUE_VALUES_CAP:
            continue
        data["unique"][f"{dc_id}::{name}"] = [
            str(v) for v in col.drop_nulls().unique().sort().to_list()
        ]


def _render_viz_config(render) -> dict[str, Any]:
    """The render's role bindings as config keys, then its declared `config`.

    The declared options (labels, top-N, thresholds, reference lines) come last
    so they win over anything derived; the data-derived defaults in
    ``_advanced_viz_defaults`` only fill keys still unset.
    """
    config: dict[str, Any] = {"viz_kind": render.kind}
    for role, col in (render.roles or {}).items():
        config[role_config_key(render.kind, role)] = col
    config.update(getattr(render, "config", None) or {})
    return config


def _advanced_viz_config_and_data(df, render) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the advanced-viz ``config`` blob + the projected role columns.

    Role → config field comes from ``role_config_key``, the shared twin of
    ``buildAdvancedVizConfigBlob``. The renderer
    fetches the role columns via ``fetchAdvancedVizData`` and plots client-side,
    so the payload is just those columns projected from the fixture — plus, for
    a kind with a column menu, whatever else the menu may be pointed at.
    """
    config = _render_viz_config(render)
    columns: list[str] = []
    for role, col in (render.roles or {}).items():
        if role == "compute_method":
            continue  # a setting (pca/umap/…), not a column to project
        columns.extend(col if isinstance(col, list) else [col])
    columns.extend(sorted(_config_columns(getattr(render, "config", None) or {})))

    # Sunburst needs ≥2 hierarchical rank columns. Catalog cards bind only
    # `abundance` and let the runtime auto-bind the taxonomy ranks by name;
    # mirror that here so the offline preview has its hierarchy.
    if render.kind == "sunburst" and "rank_cols" not in config:
        _TAXO_RANKS = (
            "Domain",
            "Kingdom",
            "Phylum",
            "Class",
            "Order",
            "Family",
            "Genus",
            "Species",
        )
        inferred = [c for c in _TAXO_RANKS if c in df.columns]
        if len(inferred) >= 2:
            config["rank_cols"] = inferred
            columns.extend(inferred)

    present = [c for c in dict.fromkeys(columns) if c in df.columns]
    missing = [c for c in dict.fromkeys(columns) if c not in df.columns]
    if missing:
        raise CatalogPayloadError(
            f"advanced_viz {render.kind}: column(s) {missing} absent from fixture {list(df.columns)}"
        )
    if render.kind in _COLUMN_MENU_KINDS:
        present += _menu_columns(df, present)
    rows = {c: df[c].to_list() for c in present}
    return config, {
        "columns": present,
        "rows": rows,
        "row_count": df.height,
        "filter_applied": False,
    }


def _coverage_track_payload(df, render) -> tuple[dict[str, Any], dict[str, Any]]:
    """coverage_track: the renderer plots client-side from projected columns, so
    the dispatch 'result' is just the role columns + a summary (no Celery)."""
    roles = render.roles or {}
    chrom, pos, val = roles.get("chromosome"), roles.get("position"), roles.get("value")
    for name, col in (("chromosome", chrom), ("position", pos), ("value", val)):
        if not col or col not in df.columns:
            raise CatalogPayloadError(
                f"coverage_track: role '{name}' column {col!r} absent from fixture {list(df.columns)}"
            )
    sample_col = "sample" if "sample" in df.columns else None
    end_col = "end" if "end" in df.columns else None
    # The region class a track colours by (`color_by: category`): A/B
    # compartments, a CNV call. Dropping it drew every track in one hue.
    category_col = roles.get("category") if roles.get("category") in df.columns else None

    config: dict[str, Any] = {
        "viz_kind": "coverage_track",
        "chromosome_col": chrom,
        "position_col": pos,
        "value_col": val,
    }
    if sample_col:
        config["sample_col"] = sample_col
    if end_col:
        config["end_col"] = end_col
    if category_col:
        config["category_col"] = category_col
    config.update(getattr(render, "config", None) or {})

    proj = [c for c in dict.fromkeys([chrom, pos, val, end_col, sample_col, category_col]) if c]
    result = {
        "rows": {c: df[c].to_list() for c in proj},
        "columns": {
            "chromosome": chrom,
            "position": pos,
            "value": val,
            "end": end_col,
            "sample": sample_col,
            "category": category_col,
        },
        "summary": {
            "row_count": df.height,
            # First-seen order: a hash-ordered unique() reshuffles between runs,
            # which makes every export of the same catalog look changed.
            "chromosomes": df[chrom].unique(maintain_order=True).to_list(),
            "samples": df[sample_col].unique(maintain_order=True).to_list() if sample_col else [],
            "n_samples": df[sample_col].n_unique() if sample_col else 0,
            "mean_value": float(df[val].mean()),
            "max_value": float(df[val].max()),
        },
        "row_count": df.height,
    }
    return config, result


# ---------------------------------------------------------------------------
# MultiQC (pre-compute Plotly figures from the parquet plot_input_data column)
# ---------------------------------------------------------------------------

_MULTIQC_MAX_PLOTS = 3


# Plot anchors whose leading token is not the name of the module that draws
# them: AdapterRemoval abbreviates (``ar_retained_plot``) and DamageProfiler
# names its plots after what they show (``fiveprime_misinc_plot``,
# ``length-distribution-Forward``). Matched on the start of the anchor, so a
# module whose own anchors merely begin with ``length`` is not swept in.
_MULTIQC_ANCHOR_MODULES: tuple[tuple[str, str], ...] = (
    ("ar_", "adapterremoval"),
    ("fiveprime_misinc", "damageprofiler"),
    ("threeprime_misinc", "damageprofiler"),
    ("length-distribution-", "damageprofiler"),
)


def multiqc_module(anchor: str) -> str:
    """MultiQC module that owns a plot anchor — usually its leading token.

    Anchors are prefixed by the producing module: ``fastqc_*``, ``samtools-*``,
    ``bcftools_stats_*``, ``mosdepth-*``, … One catalog output per module keys
    off this so each ``section: <module>`` card surfaces only that tool's plots.
    The few modules whose anchors do not carry their name are listed in
    ``_MULTIQC_ANCHOR_MODULES``.

    Public because the compose endpoint normalises an ingested report's anchor
    list with the same rule before deciding which sections a project offers.
    """
    import re

    anchor = anchor or ""
    for prefix, module in _MULTIQC_ANCHOR_MODULES:
        if anchor.lower().startswith(prefix):
            return module
    return re.split(r"[-_]", anchor)[0]


def _multiqc_section_rows(df, render) -> list[dict[str, Any]]:
    """The fixture's plot rows that belong to a multiqc render's section.

    Rows with renderable plot data; for a per-module card keep only the plots
    whose anchor belongs to that module ("report" = the whole parquet).
    """
    section = render.section or "report"
    if "plot_input_data" not in df.columns:
        return []
    plot_rows = df.filter(df["plot_input_data"].is_not_null())
    return [
        r
        for r in plot_rows.iter_rows(named=True)
        # Lowercased on both sides. The compose endpoint already normalises this
        # way (`multiqc_module(str(m).lower())`), and a recipe names the module
        # in lower case, so a camelCase anchor like `featureCounts_assignment_plot`
        # matched there and not here — the one module in the catalog whose
        # preview was a placeholder for no reason but casing.
        if section == "report" or multiqc_module(r["anchor"]).lower() == section.lower()
    ]


# What a multiqc render says when it has no plot to draw. The fixture is a whole
# pipeline report shared by many modules, so "no rows for this module" is a gap
# in the bundled sample, not a feature the preview lacks.
MULTIQC_NO_FIXTURE = "No MultiQC fixture for this module yet"
MULTIQC_NOT_DRAWN = (
    "The bundled MultiQC fixture has plot data for this module, but none of it "
    "could be drawn as a figure"
)


def _multiqc_payload(df, render, theme: str = "light") -> list[dict[str, Any]]:
    """Pre-compute Plotly figures for a multiqc render from the parquet fixture.

    Returns a list of ``{"figure": <plotly_json>, "anchor": str}`` dicts —
    one per successfully rendered plot.  The caller stores them in
    ``data["figures"]`` keyed by ``<index>-<i>``.
    """
    import json as _json

    from multiqc.core.special_case_modules.load_multiqc_data import load_plot_input

    rows_sorted = _multiqc_section_rows(df, render)

    results = []
    for row in rows_sorted:
        if len(results) >= _MULTIQC_MAX_PLOTS:
            break
        try:
            pid = _json.loads(row["plot_input_data"])
            _, plot = load_plot_input(pid)
            if plot is None or isinstance(plot, str) or not hasattr(plot, "get_figure"):
                continue  # not a renderable Plot (table/raw section)
            fig = plot.get_figure(0)
            _apply_template(fig, theme)
            fig.update_layout(margin={"l": 50, "r": 20, "t": 50, "b": 50})
            results.append({"figure": fig.to_plotly_json(), "anchor": row["anchor"]})
        except Exception:  # noqa: BLE001 — skip unrenderable plots gracefully
            continue
    return results


# ---------------------------------------------------------------------------
# ComplexHeatmap (pre-computed offline via plotly-complexheatmap)
# ---------------------------------------------------------------------------


def _complex_heatmap_payload(df, render, theme: str = "light") -> dict[str, Any]:
    """Pre-compute a ComplexHeatmap figure from the fixture.

    Returns a ``ComplexHeatmapResult``-shaped dict that the mockApi's
    ``dispatchComplexHeatmap`` / ``finishedJob`` exposes via ``DATA().compute[dc_id]``.

    Roles:
      - ``index``: row-label column (required).
      - ``column`` + ``value``: present iff the fixture is in long format and
        needs pivoting (long → wide) before clustering.
    """
    import numpy as np
    import polars as pl
    from plotly_complexheatmap import ComplexHeatmap

    _NUMERIC = (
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
    )

    roles = render.roles or {}
    index_col = roles.get("index")
    pivot_col = roles.get("column")
    value_col = roles.get("value")
    # The value columns a render names, as the live tile draws them: without
    # them every numeric column is drawn and a count column washes the rest out.
    named_values = list(roles.get("value_columns") or [])

    # Main's catalog binds complex_heatmap with `roles: {}` and lets the live
    # backend infer structure from the DC. Replicate that inference so the
    # offline preview renders: index = first string column; if the rest is a
    # single numeric value + extra category columns it's long-format (pivot
    # index×highest-cardinality-category → value), else it's a wide numeric matrix.
    if not index_col:
        str_cols = [c for c in df.columns if df[c].dtype in (pl.Utf8, pl.Categorical)]
        num_cols = [c for c in df.columns if df[c].dtype in _NUMERIC]
        if not str_cols:
            raise CatalogPayloadError(
                f"complex_heatmap: cannot infer index — no string column in {list(df.columns)}"
            )
        index_col = str_cols[0]
        other_str = [c for c in str_cols if c != index_col]
        if len(num_cols) == 1 and other_str:
            pivot_col = max(other_str, key=lambda c: df[c].n_unique())
            value_col = num_cols[0]

    if index_col not in df.columns:
        raise CatalogPayloadError(
            f"complex_heatmap: index column {index_col!r} absent from fixture {list(df.columns)}"
        )

    if pivot_col and value_col:
        for c in (pivot_col, value_col):
            if c not in df.columns:
                raise CatalogPayloadError(
                    f"complex_heatmap: pivot column {c!r} absent from fixture {list(df.columns)}"
                )
        wide = df.pivot(values=value_col, index=index_col, on=pivot_col, aggregate_function="mean")
        pdf = wide.fill_null(0.0).to_pandas().set_index(index_col)
    else:
        numeric_cols = named_values or [
            c
            for c in df.columns
            if c != index_col
            and df[c].dtype
            in (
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
            )
        ]
        if not numeric_cols:
            raise CatalogPayloadError(
                f"complex_heatmap: no numeric value columns found (index={index_col!r})"
            )
        pdf = df.select([index_col] + numeric_cols).to_pandas().set_index(index_col)

    # The render's own normalisation, as the live tile applies it
    # (celery_tasks: row_z / col_z map to the library's row / column; log1p is
    # applied to the values first), so a tile described as scaled per gene
    # previews scaled per gene.
    cfg = getattr(render, "config", None) or {}
    normalize = cfg.get("normalize", "none")
    if normalize == "log1p":
        pdf = pdf.astype(float).apply(np.log1p)
    hm = ComplexHeatmap(
        pdf,
        cluster_rows=cfg.get("cluster_rows", True),
        cluster_cols=cfg.get("cluster_cols", True),
        normalize={"row_z": "row", "col_z": "column"}.get(normalize, "none"),
    )
    fig = hm.to_plotly()
    _apply_template(fig, theme)
    # Shape mirrors ComplexHeatmapResult (row_count/col_count/compute_ms expected by renderer)
    return {
        "figure": fig.to_plotly_json(),
        "row_count": len(pdf),
        "col_count": len(pdf.columns),
        "compute_ms": 0,
        "load_ms": 0,
    }


# ---------------------------------------------------------------------------
# Single-output payload
# ---------------------------------------------------------------------------


def _card_secondary_payload(df, render) -> tuple[dict[str, Any], list[str]]:
    """A card's secondary strip, computed on the fixture.

    Returns ``(secondary_values, aggregations)`` in the shape
    ``bulkComputeCards`` returns for a saved card, so the picker's preview and
    the component the picker adds render the same strip.

    The categorical and QC/progress layouts delegate to the two services the
    saved card's compute path uses, rather than re-deriving them here — the same
    "preview and saved self cannot disagree" rule those modules were factored
    out for. Imported at call time: this module is otherwise free of API-layer
    imports and the CLI reaches it too (``depictio catalog preview``).
    """
    layout = render.secondary_layout
    aggregations = list(render.aggregations or [])
    # The declared scalar aggregations, computed under every layout like the
    # server does: the card lists them below whatever strip it draws.
    scalar_aggs = [a for a in aggregations if a != "box_plot_stats"]
    scalars = {a: _aggregate(df, render.column, a) for a in scalar_aggs}
    # Tukey: one synthetic aggregation, computed locally (the server's own
    # box_plot_stats path is not a frame-level service).
    if layout == "box_plot" or "box_plot_stats" in aggregations:
        return (
            {"box_plot_stats": _box_plot_stats(df, render.column), **scalars},
            ["box_plot_stats", *scalar_aggs],
        )
    if not layout or layout in ("coverage", "gauge"):
        # coverage/gauge draw from the hero value + `coverage_max` alone.
        return scalars, scalar_aggs

    from depictio.api.v1.services.card_breakdown import BREAKDOWN_LAYOUTS, compute_breakdown
    from depictio.api.v1.services.card_metrics import NUMERIC_LAYOUTS, numeric_layout_payload

    if layout in BREAKDOWN_LAYOUTS:
        if not render.breakdown_col:
            return scalars, scalar_aggs
        breakdown = compute_breakdown(
            df,
            render.column,
            render.breakdown_col,
            render.aggregation or "count",
            render.top_n_count or 3,
        )
        return {"__breakdown__": breakdown, **scalars}, scalar_aggs
    if layout in NUMERIC_LAYOUTS:
        payload = numeric_layout_payload(df, render.model_dump(), render.column, layout)
        strip = {f"__{layout}__": payload} if payload is not None else {}
        return {**strip, **scalars}, scalar_aggs
    # vertical / compact / grid — the declared scalar aggregations.
    return scalars, scalar_aggs


def _empty_data() -> dict[str, Any]:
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
        "schemas": {},
        "advancedVizData": {},
        "compute": {},
    }


# ---------------------------------------------------------------------------
# interactive + card secondary strips
# ---------------------------------------------------------------------------

# The interactive renderers read a column's bounds and distinct values from the
# same endpoints the dashboard uses, which the offline shim keys as
# ``"<dc_id>::<column>"``. `mockApi.fetchUniqueValues` / `fetchColumnRange` /
# `fetchSpecs` have always looked here; until interactive renders existed there
# was simply nothing to put in.
_UNIQUE_VALUES_CAP = 200


def _interactive_meta(df, render) -> dict[str, Any]:
    """StoredMetadata fields the interactive renderers dispatch on."""
    import polars as pl

    column = render.column_name
    if column not in df.columns:
        raise CatalogPayloadError(
            f"interactive column {column!r} absent from fixture {list(df.columns)}"
        )
    dtype = df.schema[column]
    if dtype.is_numeric():
        column_type = "int64" if dtype.is_integer() else "float64"
    elif dtype in (pl.Date, pl.Datetime):
        column_type = "datetime"
    elif dtype == pl.Boolean:
        column_type = "bool"
    else:
        column_type = "object"
    return {
        "interactive_component_type": render.interactive_type,
        "column_name": column,
        "column_type": column_type,
        "_preview_height": 120,
    }


def _interactive_data(df, render, dc_id: str, data: dict[str, Any]) -> None:
    """The distinct values / bounds / specs a filter control needs to draw."""
    column = render.column_name
    col = df[column]
    key = f"{dc_id}::{column}"
    # Capped: a Select over a key column is a mistake the author should see as
    # a long list, not a reason to inline every row into the bundle.
    data["unique"][key] = [str(v) for v in col.drop_nulls().unique().sort().to_list()][
        :_UNIQUE_VALUES_CAP
    ]
    if col.dtype.is_numeric():
        low, high = col.min(), col.max()
        data["ranges"][key] = {
            "min": float(low) if low is not None else None,
            "max": float(high) if high is not None else None,
        }
    # `buildNumericScale` reads the dtype and the distinct count to decide
    # whether a slider stops on whole values, so the specs carry both.
    specs = data["specs"].setdefault(dc_id, {})
    specs[column] = {
        "type": _interactive_meta(df, render)["column_type"],
        "unique": int(col.n_unique()),
        "min": float(col.min()) if col.dtype.is_numeric() and col.min() is not None else None,
        "max": float(col.max()) if col.dtype.is_numeric() and col.max() is not None else None,
    }


# Per-kind preview heights (advanced-viz plots vary a lot in vertical density).
_AV_PREVIEW_HEIGHT = {
    "oncoplot": 700,
    "complex_heatmap": 680,
    "upset_plot": 560,
    "upset": 560,
    "sankey": 560,
    "manhattan": 460,
    "lollipop": 420,
}
_FIGURE_PREVIEW_HEIGHT = 540
_FIXTURE_PREVIEW_ROWS = 50


def _advanced_viz_defaults(df, render, config: dict[str, Any]) -> None:
    """Set sensible default viz params so the plot isn't bare on first open."""
    if render.kind == "manhattan":
        # The line a Manhattan opens with is the 95th percentile of its own
        # score, named as such and recomputed on the rows on show: a fixed
        # number taken off the fixture would neither follow the filters nor say
        # where it came from (RULES §17).
        if config.get("score_threshold") is None and not config.get("score_threshold_stat"):
            config["score_threshold_stat"] = "p95"
        config.setdefault("top_n_labels", 8)


def _reference_stats(df, config: dict[str, Any]) -> dict[str, Any] | None:
    """The ``reference_stats`` the data route would answer for this config.

    Computed on the whole fixture with the server's own helper, so the preview
    draws the line where a dashboard over the same rows would. The requests
    travel too (``reference_stat_requests``), so the offline ``mockApi`` only
    answers a field when the renderer asks the same column and statistic (a
    reader who flips a scatter's line to vertical asks for x, not y).
    """
    from depictio.api.v1.services.advanced_viz.reference_stats import (
        compute_requests,
        config_reference_requests,
    )

    requests = config_reference_requests(config.get("viz_kind"), config)
    if not requests:
        return None
    values = {
        field: (float(f"{value:.6g}") if value is not None else None)
        for field, value in compute_requests(df, requests).items()
    }
    return {
        "reference_stats": values,
        "reference_stat_requests": {
            field: {"column": column, "stat": stat} for field, (column, stat) in requests.items()
        },
    }


def advanced_viz_persist_config(output: Any, render, df: Any = None) -> dict[str, Any] | None:
    """The ``config`` blob to persist for an advanced_viz render.

    Returns *exactly* the config the offline preview renders with — role bindings
    (``<role>_col`` + the ``rank_cols`` / ``compute_method`` special cases) plus
    the same viz-control defaults (e.g. manhattan ``score_threshold_stat: p95``,
    ``top_n_labels``). Mirrors ``buildAdvancedVizConfigBlob`` on the JS side, so a
    component added from the catalog renders identically to the catalog preview
    instead of re-deriving a bare config from roles alone.

    Returns ``None`` (caller falls back to the role-only blob) when the render is
    not advanced_viz or can't be grounded against the fixture (missing file /
    missing columns) — never raises, so it can be called inline from compose.
    """
    if render.component != "advanced_viz":
        return None
    try:
        if df is None:
            df = _load_fixture_df(output)
    except CatalogPayloadError:
        return None
    if df is None:
        return None
    try:
        if render.kind == "coverage_track":
            config, _ = _coverage_track_payload(df, render)
            return config
        config, _ = _advanced_viz_config_and_data(df, render)
        _advanced_viz_defaults(df, render, config)
        return config
    except CatalogPayloadError:
        return None


def _is_live_embedding(render) -> bool:
    """True when an ``embedding`` render re-projects rather than plots columns.

    Mirrors ``EmbeddingRenderer``'s ``liveMode = Boolean(config.compute_method)``.
    Every embedding the catalog ships today is the other case: the recipe already
    emitted the coordinates, so the render binds ``dim_1``/``dim_2`` and goes
    through the ordinary role-projection path.
    """
    return bool((render.roles or {}).get("compute_method"))


def _without_timing(result: dict[str, Any]) -> dict[str, Any]:
    """Zero the measured duration: a catalog export must be reproducible byte for byte."""
    return {**result, "compute_ms": 0}


def _upset_payload(df, render) -> dict[str, Any]:
    """Pre-compute the UpSet figure from the fixture.

    plotly-upset builds the figure in Python, so unlike a role-projecting kind
    there is nothing the browser could draw on its own — without this the tile
    could only ever show a placeholder. Runs the worker's own kernel so the
    gallery and a live dashboard cannot drift apart.
    """
    from depictio.api.v1.celery_tasks import _upset_result_from_frame

    # A catalog `Render` is `extra="forbid"` and carries only `roles`, so every
    # tunable here is the renderer's own default. That is the contract the user
    # asked for: a preview for every render, tuning only where a dashboard can
    # actually carry the setting.
    roles = render.roles or {}
    set_columns = roles.get("sets")
    result = _upset_result_from_frame(
        df,
        set_columns=list(set_columns) if isinstance(set_columns, list) else None,
        sort_by="cardinality",
        sort_order="descending",
        min_size=1,
        max_degree=None,
        show_set_sizes=True,
        show_values=False,
        color_intersections_by="none",
        set_colors=None,
        annotation_cols=[],
    )
    return _without_timing(result)


def _sankey_payload(df, render) -> dict[str, Any]:
    """Pre-compute the Sankey figure and node metadata from the fixture."""
    from depictio.api.v1.celery_tasks import _sankey_result_from_frame

    roles = render.roles or {}
    step_cols = list(roles.get("steps") or [])
    if len(step_cols) < 2:
        raise CatalogPayloadError(f"sankey: needs >=2 step columns, got {step_cols!r}")
    missing = [c for c in step_cols if c not in df.columns]
    if missing:
        raise CatalogPayloadError(
            f"sankey: step column(s) {missing} absent from fixture {list(df.columns)}"
        )
    return _without_timing(
        _sankey_result_from_frame(
            df,
            value_col=roles.get("value"),
            step_cols=step_cols,
            sort_mode=(render.config or {}).get("sort_mode", "total_flow"),
            min_link_value=float((render.config or {}).get("min_link_value", 0.0)),
            step_filters={},
        )
    )


def _embedding_payload(df, render) -> dict[str, Any]:
    """Project the fixture for a *live* embedding (one that names a method).

    Only reached when the render declares ``compute_method``. An embedding whose
    coordinates the recipe already emitted binds ``dim_1``/``dim_2`` like any
    other kind and never comes through here.
    """
    from depictio.api.v1.celery_tasks import _embedding_result_from_frame

    roles = render.roles or {}
    feature_id_col = roles.get("sample_id") or "sample_id"
    if feature_id_col not in df.columns:
        raise CatalogPayloadError(
            f"embedding: sample id column {feature_id_col!r} absent from fixture {list(df.columns)}"
        )
    return _without_timing(
        _embedding_result_from_frame(
            df,
            feature_id_col=feature_id_col,
            method=str(roles.get("compute_method") or "pca"),
            params={},
            extra_cols=[],
        )
    )


def _render_variant(render, output: Any = None) -> str:
    """Sub-label qualifying a component (the type itself is shown as a badge).

    e.g. figure → ``code``/``box``/``bar (count)``; advanced_viz → ``manhattan``;
    card → ``mean``. A figure is named for what it draws (a histogram over a
    category is a bar of counts), which needs the output's column types; without
    them it keeps the declared chart type. A label only: the figure is built from
    ``visu_type``.
    """
    if render.component == "figure":
        if render.code:
            return "code"
        columns = output_columns(output)[0] if output is not None else None
        return display_kind(render, columns)
    if render.component == "card":
        return str(render.aggregation or "")
    if render.component == "advanced_viz":
        return str(render.kind or "")
    return ""


class _LiteralStr(str):
    """Marker so multi-line strings (figure code) dump as a YAML ``|`` block."""


def _literal_representer(dumper: yaml.Dumper, data: _LiteralStr):
    return dumper.represent_scalar("tag:yaml.org,2002:str", str(data), style="|")


yaml.add_representer(_LiteralStr, _literal_representer)


def _render_yaml(render) -> str:
    """The render's own ``renders_as`` declaration, as a copy-pasteable YAML item.

    Replaces per-channel binding chips: the raw YAML *is* the parameters (roles,
    plotly kwargs, code…), so a contributor sees — and can lift — the exact
    catalog spec that produced the component below it.
    """
    spec = render.model_dump(exclude_none=True, exclude_defaults=True)
    # keep `component` first, then the rest in declaration order
    ordered = {"component": spec.pop("component")}
    ordered.update(spec)
    for k, v in ordered.items():
        if isinstance(v, str) and "\n" in v:
            ordered[k] = _LiteralStr(v.rstrip("\n"))
    body = yaml.dump(
        ordered, sort_keys=False, default_flow_style=False, allow_unicode=True, width=100
    )
    lines = body.rstrip("\n").splitlines()
    # render as a single YAML list item ("- component: …")
    return "\n".join(["- " + lines[0]] + ["  " + ln for ln in lines[1:]])


def _output_info(output: Any, tool: Any = None, df: Any = None) -> dict[str, Any]:
    """Identity + provenance shown in the preview header (so it's not 'blind').

    Identity is per-output overridable but defaults to the parent tool's — so a
    flat single-output tool (e.g. iVar) still shows its nf-core / bio.tools / EDAM
    links even though they're declared at the tool level. ``df`` is optional: the
    gallery lists outputs whose fixture couldn't load, so the data-shape fields
    are only added when a fixture was read.
    """
    out_edam = list(output.edam_operations) + list(output.edam_formats)
    edam = out_edam or (list(tool.edam_topics) if tool else [])
    info: dict[str, Any] = {
        "id": output.id,
        # The catalog's own short label ("ARG hits"). The compose endpoint has
        # always sent it and the picker titles its panel with it; without it here
        # the docs gallery had to fall back to the raw id, so the two surfaces
        # named the same output differently.
        "name": output.name or output.id,
        "description": output.description or "",
        "mode": output.mode,
        "find": output.find.model_dump(exclude_none=True),
        "recipe": output.recipe,
        "fixture": output.fixture,
        "nf_core_url": output.nf_core_url or (tool.nf_core_url if tool else None),
        "biotools_url": output.biotools_url or (tool.biotools_url if tool else None),
        "edam": edam,
        # The module revision this output's definition comes from
        # (`module.yaml` `version`, held by catalog_versions.lock.json): the
        # catalog keeps one revision of each module, so this says which one.
        "tool_id": tool.id if tool else None,
        "tool_name": tool.name if tool else None,
        "module_version": getattr(tool, "version", None) if tool else None,
        # Since which module revision this output is as it is (optional).
        "output_version": getattr(output, "version", None),
        "changelog": [
            e.model_dump(exclude_none=True) for e in (getattr(tool, "changelog", None) or [])
        ],
    }
    if df is not None:
        info["n_rows"] = df.height
        info["n_cols"] = df.width
        info["columns"] = list(df.columns)
    return info


def _render_meta(render, output: Any, i: int) -> dict[str, Any]:
    """The data-free part of a render's metadata (badge type, variant, YAML, ids).

    Shared by the live preview (which then adds computed data) and the gallery's
    metadata-only path (which lists badges + copyable YAML without a fixture).
    """
    index = f"{output.id}-{i}"
    meta: dict[str, Any] = {
        "index": index,
        "component_type": render.component,
        "wf_id": "catalog::wf",
        "dc_id": f"catalog::{index}",
        "_variant": _render_variant(render, output),
        "_yaml": _render_yaml(render),
        # The `renders_as` entry itself, so the panel can build the dashboard
        # tile that reproduces this render without reconstructing it from the
        # preview metadata (which is a lossy, differently-shaped view of it).
        # Without `version`: that is catalog bookkeeping, not part of the tile.
        "_render": render.model_dump(exclude_none=True, exclude_defaults=True, exclude={"version"}),
    }
    if render.version:
        meta["_version"] = render.version
    if render.title:
        meta["title"] = render.title
    if render.description:
        meta["description"] = render.description
    binds = _render_binds(render)
    if binds:
        meta["_binds"] = binds
    return meta


def _render_binds(render) -> dict[str, str]:
    """Flat ``label → column/value`` map of what a render binds — the answer to
    "what columns does this need?". advanced_viz roles, a figure's plotly-express
    kwargs, or a card's column+aggregation. Surfaced as a "Binds" table on the
    detail page and folded into the gallery search haystack."""
    binds: dict[str, str] = {}
    for role, col in (render.roles or {}).items():
        binds[role] = ", ".join(col) if isinstance(col, list) else str(col)
    for arg, col in (getattr(render, "dict_kwargs", None) or {}).items():
        binds[arg] = str(col)
    if getattr(render, "column", None):
        binds["column"] = str(render.column)
    if getattr(render, "aggregation", None):
        binds["aggregation"] = str(render.aggregation)
    return binds


def _fixture_preview(df) -> dict[str, Any]:
    head = df.head(_FIXTURE_PREVIEW_ROWS)
    return {"columns": list(df.columns), "rows": head.to_dicts(), "total": df.height}


def _normalise_theme(theme: str) -> str:
    return "dark" if theme == "dark" else "light"


# Components with no tabular preview path. ``interactive`` used to be here:
# it had no catalog spelling, so there was nothing to render. Now that a render
# names its widget and column, the real interactive renderers draw it from the
# unique values / ranges / specs computed below.
_NON_TABULAR_COMPONENTS = frozenset({"image", "text", "map"})

# What a component the offline preview cannot draw says: they read data from a
# Depictio server (images from object storage, map layers, a genome browser's
# tracks), which a static page does not have. The render's YAML still shows.
_SERVER_ONLY_NOTE = "Rendered on a Depictio server; not in the offline preview"


def build_payload(output: Any, theme: str = "light", tool: Any = None) -> dict[str, Any]:
    """Compute the full ``window.__CATALOG_PREVIEW__`` blob for an output."""
    # Outputs whose renders are all non-tabular (multiqc, image, …) don't need a
    # fixture — they show metadata + copyable YAML with a friendly placeholder.
    all_non_tabular = all(r.component in _NON_TABULAR_COMPONENTS for r in output.renders_as)
    df = None if all_non_tabular else _load_fixture_df(output)
    data = _empty_data()
    renders: list[dict[str, Any]] = []

    for i, render in enumerate(output.renders_as):
        meta = _render_meta(render, output, i)
        index = meta["index"]
        dc_id = meta["dc_id"]
        comp = render.component
        try:
            if comp == "multiqc":
                plots = _multiqc_payload(df, render, theme) if df is not None else []
                if plots:
                    meta["_preview_height"] = 460
                    # mockApi.renderMultiQC looks up DATA().multiqc[metadata.index]
                    # and expects {figure: <plotly_json>} — one figure per render.
                    data["multiqc"][index] = {"figure": plots[0]["figure"]}
                    meta["_multiqc_anchor"] = plots[0]["anchor"]
                else:
                    # A fixture with no rows for this module is a gap in the
                    # bundled sample; rows that would not draw are a failure.
                    has_rows = df is not None and bool(_multiqc_section_rows(df, render))
                    if has_rows:
                        meta["_error"] = MULTIQC_NOT_DRAWN
                    else:
                        meta["_unsupported"] = MULTIQC_NO_FIXTURE
                renders.append(meta)
                continue
            if comp == "text" and (render.title or render.description):
                # `TextRenderer` draws a heading and a markdown body: the
                # render's own title and description are exactly those.
                meta["body"] = render.description or ""
                meta["_preview_height"] = 160
                renders.append(meta)
                continue
            if comp in _NON_TABULAR_COMPONENTS:
                meta["_unsupported"] = _SERVER_ONLY_NOTE
                renders.append(meta)
                continue
            if df is None:
                meta["_error"] = "no fixture — cannot preview"
                renders.append(meta)
                continue
            if comp == "figure":
                meta["visu_type"] = render.visu_type or "scatter"
                if render.code:
                    meta["mode"] = "code"  # code shown via the _yaml block
                meta["_preview_height"] = _FIGURE_PREVIEW_HEIGHT
                data["figures"][index] = _figure_payload(df, render, theme)
            elif comp == "interactive":
                meta.update(_interactive_meta(df, render))
                _interactive_data(df, render, dc_id, data)
            elif comp == "card":
                meta["column_name"] = render.column
                meta["icon_color"] = _CARD_ACCENTS[i % len(_CARD_ACCENTS)]
                secondary, aggregations = _card_secondary_payload(df, render)
                is_box_plot = "box_plot_stats" in aggregations
                # A box_plot render need not name an aggregation — the strip is
                # the point — but `_aggregate` has no default, so the hero falls
                # back to the median the strip already computed.
                if is_box_plot:
                    meta["title"] = render.title or render.column
                    meta["aggregation"] = render.aggregation or "median"
                    meta["icon_name"] = "mdi:chart-box-outline"
                    hero = (
                        _aggregate(df, render.column, render.aggregation)
                        if render.aggregation
                        else secondary["box_plot_stats"]["median"]
                    )
                else:
                    meta["aggregation"] = render.aggregation
                    meta["icon_name"] = "mdi:chart-line"
                    hero = _aggregate(df, render.column, render.aggregation)
                # The renderer reads the strip's config off the metadata, so the
                # layout and its parameters travel with it — the payload alone
                # would draw a `vertical` list of whatever keys it found.
                for key in _CARD_STRIP_META:
                    value = getattr(render, key, None)
                    if value not in (None, [], {}):
                        meta[key] = value
                if aggregations:
                    meta["aggregations"] = aggregations
                data["cards"]["values"][index] = hero
                if secondary:
                    data["cards"]["secondary"][index] = secondary
                if aggregations:
                    data["cards"]["aggregations"][index] = aggregations
            elif comp == "table":
                data["tables"][index] = _table_payload(df)
            elif comp == "advanced_viz" and render.kind == "coverage_track":
                config, result = _coverage_track_payload(df, render)
                meta["viz_kind"] = render.kind
                meta["config"] = config
                meta["_preview_height"] = _AV_PREVIEW_HEIGHT.get("coverage_track", 460)
                data["compute"][dc_id] = result
            elif comp == "advanced_viz" and render.kind == "complex_heatmap":
                # mockApi.dispatchComplexHeatmap → finishedJob(dc_id) → DATA().compute[dc_id]
                # Store ComplexHeatmapResult so ComplexHeatmapRenderer gets its figure immediately.
                meta["viz_kind"] = "complex_heatmap"
                meta["config"] = _render_viz_config(render)
                meta["_preview_height"] = _AV_PREVIEW_HEIGHT.get("complex_heatmap", 680)
                data["compute"][dc_id] = _complex_heatmap_payload(df, render, theme)
            elif comp == "advanced_viz" and render.kind in _UPSET_KINDS:
                # mockApi.dispatchUpset → finishedJob(dc_id) → DATA().compute[dc_id]
                meta["viz_kind"] = render.kind
                meta["config"] = _render_viz_config(render)
                meta["_preview_height"] = _AV_PREVIEW_HEIGHT.get(render.kind, 520)
                data["compute"][dc_id] = _upset_payload(df, render)
            elif comp == "advanced_viz" and render.kind == "sankey":
                meta["viz_kind"] = "sankey"
                meta["config"] = _render_viz_config(render)
                meta["_preview_height"] = _AV_PREVIEW_HEIGHT.get("sankey", 520)
                data["compute"][dc_id] = _sankey_payload(df, render)
            elif (
                comp == "advanced_viz" and render.kind == "embedding" and _is_live_embedding(render)
            ):
                # Live mode re-projects the matrix; the renderer keys the result
                # under the literal dim_1/dim_2, so no column bindings travel.
                meta["viz_kind"] = "embedding"
                meta["config"] = {
                    "viz_kind": "embedding",
                    "compute_method": render.roles["compute_method"],
                    **(render.config or {}),
                }
                meta["_preview_height"] = _AV_PREVIEW_HEIGHT.get("embedding", 480)
                data["compute"][dc_id] = _embedding_payload(df, render)
            elif comp == "advanced_viz":
                config, av = _advanced_viz_config_and_data(df, render)
                _advanced_viz_defaults(df, render, config)
                stats = _reference_stats(df, config)
                if stats is not None:
                    av.update(stats)
                meta["viz_kind"] = render.kind
                meta["config"] = config
                meta["_preview_height"] = _AV_PREVIEW_HEIGHT.get(render.kind, 480)
                data["advancedVizData"][dc_id] = av
                if render.kind in _COLUMN_MENU_KINDS:
                    _column_menu_support(df, dc_id, data, av["columns"])
            else:
                meta["_unsupported"] = _SERVER_ONLY_NOTE
        except Exception as exc:  # noqa: BLE001 — one bad render degrades to a per-card error, never blanks the page
            meta["_error"] = str(exc)
        renders.append(meta)

    _share_figure_colours(output, renders, data)
    return {
        "output": _output_info(output, tool, df),
        "fixturePreview": _fixture_preview(df) if df is not None else None,
        "theme": _normalise_theme(theme),
        "renders": renders,
        "data": data,
    }


def _share_figure_colours(output: Any, renders: list[dict[str, Any]], data: dict[str, Any]) -> None:
    """Give a card's breakdown the colours the output's figures draw its values in.

    A dashboard pins a column's colours once (``category_colors``) and every
    tile reads them, so a sample is one colour on the histogram and on the
    card's top-N strip. A catalog output has no dashboard: its card would draw
    every row in its own accent beside a figure that colours them. The colours
    a UI figure gave its traces, by the column it colours by, travel on the
    card's metadata (``_category_colors``) instead.
    """
    by_column: dict[str, dict[str, str]] = {}
    for render, meta in zip(output.renders_as, renders, strict=False):
        column = (getattr(render, "dict_kwargs", None) or {}).get("color")
        figure = (data.get("figures") or {}).get(meta.get("index"), {}).get("figure")
        if render.component != "figure" or not isinstance(column, str) or not figure:
            continue
        colours = by_column.setdefault(column, {})
        for trace in figure.get("data") or []:
            name = trace.get("name")
            colour = (trace.get("marker") or {}).get("color")
            legendgroup = str(trace.get("legendgroup") or "")
            # Folded traces share the "Other" grey: a colour of the fold, not of the value.
            if (
                isinstance(name, str)
                and isinstance(colour, str)
                and not legendgroup.startswith("__")
            ):
                colours.setdefault(name, colour)
    for meta in renders:
        column = meta.get("breakdown_col")
        if meta.get("component_type") == "card" and by_column.get(column):
            meta["_category_colors"] = {column: by_column[column]}


# ---------------------------------------------------------------------------
# Gallery (all outputs on one page; one bundle, two CLI entry points)
# ---------------------------------------------------------------------------


def _merge_data(dst: dict[str, Any], src: dict[str, Any]) -> None:
    """Fold one output's ``data`` map into the gallery-wide map.

    Keys are globally unique (``<output.id>-<i>`` / ``catalog::<index>``), so a
    flat ``dict.update`` never collides — including the nested ``cards`` sub-maps.
    """
    for key, value in src.items():
        if key == "cards":
            for sub in ("values", "secondary", "aggregations"):
                dst["cards"][sub].update(value[sub])
        else:
            dst[key].update(value)


def _entry_from_blob(blob: dict[str, Any]) -> dict[str, Any]:
    """The successful gallery entry (output meta + renders + fixture) from a built blob."""
    return {
        "output": blob["output"],
        "fixturePreview": blob["fixturePreview"],
        "renders": blob["renders"],
        "ok": True,
    }


def _output_entry(output: Any, tool: Any, theme: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """One gallery entry + the data to merge. Resilient: an output whose fixture
    can't load (or has none) is still listed with badges + copyable YAML."""
    try:
        blob = build_payload(output, theme, tool)
        return _entry_from_blob(blob), blob["data"]
    except Exception as exc:  # noqa: BLE001 — one unbuildable output must not sink the whole gallery
        entry = {
            "output": _output_info(output, tool),
            "fixturePreview": None,
            "renders": [_render_meta(r, output, i) for i, r in enumerate(output.renders_as)],
            "ok": False,
            "error": str(exc),
        }
        return entry, {}


def _tool_dict(tool: Any, outputs: list[dict[str, Any]]) -> dict[str, Any]:
    """A tool group (identity + its output entries) in the gallery payload."""
    return {
        "id": tool.id,
        "name": tool.name,
        "version": getattr(tool, "version", None),
        "changelog": [e.model_dump(exclude_none=True) for e in (tool.changelog or [])],
        "description": tool.description or "",
        "homepage": tool.homepage,
        "nf_core_url": tool.nf_core_url,
        "biotools_url": tool.biotools_url,
        "edam_topics": list(tool.edam_topics),
        "stage": getattr(tool, "stage", None) or "other",
        "outputs": outputs,
    }


def _claim_output_id(output_id: str, seen_ids: set[str]) -> None:
    """Record an output id, refusing one another tool already used.

    Every output's data lands in one map keyed by output id (the gallery merges
    them, the site names a file after each), so an id reused across tools would
    silently overwrite. IDs are unique within a tool (validated); this enforces
    it across tools too.
    """
    if output_id in seen_ids:
        raise CatalogPayloadError(
            f"output id {output_id!r} appears in more than one tool — "
            "catalog output ids must be globally unique for the gallery"
        )
    seen_ids.add(output_id)


def build_gallery_payload(entries: Any, theme: str = "light") -> dict[str, Any]:
    """Compute the full multi-output ``window.__CATALOG_PREVIEW__`` blob.

    Same schema as a single preview but with every tool/output embedded and
    ``initialOutputId`` left null so the bundle opens on the gallery grid.
    """
    data = _empty_data()
    tools: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for entry in entries:
        outputs = []
        for output in entry.outputs:
            _claim_output_id(output.id, seen_ids)
            out_entry, out_data = _output_entry(output, entry, theme)
            _merge_data(data, out_data)
            outputs.append(out_entry)
        tools.append(_tool_dict(entry, outputs))
    return {
        "theme": _normalise_theme(theme),
        "initialOutputId": None,
        "tools": tools,
        "data": data,
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _logo_data_uris() -> dict[str, str]:
    """Return base64 data-URIs for the MultiQC logo SVGs (offline-safe)."""
    import base64

    logos_dir = TEMPLATE_PATH.parent.parent / "public" / "logos"
    result: dict[str, str] = {}
    for name in ("multiqc_icon_dark.svg", "multiqc_icon_white.svg"):
        path = logos_dir / name
        if path.exists():
            b64 = base64.b64encode(path.read_bytes()).decode()
            # The viewer serves them under /dashboard/logos/ (earlier under
            # /dashboard-beta/); a static page has neither.
            for prefix in ("/dashboard/logos/", "/dashboard-beta/logos/"):
                result[f"{prefix}{name}"] = f"data:image/svg+xml;base64,{b64}"
    return result


def inline_logos(text: str) -> str:
    """Swap the server-relative MultiQC logo paths in a bundle for data URIs."""
    for server_path, data_uri in _logo_data_uris().items():
        text = text.replace(server_path, data_uri)
    return text


def json_safe(o: Any) -> Any:
    """Make a computed payload serialisable: no non-finite floats, no numpy.

    Plotly figures and computed stats can carry NaN/Inf; Python's ``json`` emits
    them as bare ``NaN``/``Infinity`` tokens, which are valid for ``json.loads``
    but make the browser's ``JSON.parse`` throw — blanking the embedded bundle.

    Public because the same payload is also served as JSON by the preview
    endpoint, where FastAPI's serialiser raises outright on a numpy array
    instead of blanking anything.
    """
    if isinstance(o, dict):
        return {k: json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [json_safe(v) for v in o]
    # numpy arrays / scalars — Plotly UI-mode figures (px.* on a pandas frame)
    # keep numpy in their traces; json.dumps(default=str) would stringify an
    # ndarray into a useless "['a' 'b']" blob. Convert to plain Python first.
    if hasattr(o, "dtype") and hasattr(o, "tolist"):
        return json_safe(o.tolist())
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    return o


def _inject(payload: dict[str, Any], nonce: str | None = None) -> str:
    """Embed a computed payload into the prebuilt single-file bundle.

    ``nonce`` stamps the bundle's module script so a caller serving this over
    HTTP can admit exactly that script through a `script-src` policy. Opening
    the file from disk needs no nonce, which is why it is optional.
    """
    if not TEMPLATE_PATH.exists():
        raise CatalogPayloadError(
            f"catalog-preview bundle not built: {TEMPLATE_PATH} is missing. Run "
            f"`cd depictio/viewer && pnpm run build:catalog-preview`"
        )
    blob = json.dumps(json_safe(payload), default=str).replace("</", "<\\/")
    # Exactly one replacement: the sentinel is the payload <script>'s body. Any
    # other occurrence (a comment quoting it, say) would get the whole payload
    # too: the template once named it in a comment and every gallery shipped
    # its ~26 MB JSON twice.
    html = TEMPLATE_PATH.read_text().replace("__CATALOG_PAYLOAD__", blob, 1)
    if nonce is not None:
        # Only the module tag: it is the bundle's sole executable script, and
        # matching bare "<script" would also rewrite the tag strings that appear
        # inside its own inlined JS. The payload <script> is application/json,
        # which never executes, so it needs no nonce.
        marker = '<script type="module"'
        if marker not in html:
            raise CatalogPayloadError(
                f"catalog-preview bundle at {TEMPLATE_PATH} has no {marker!r} tag to "
                "nonce. Rebuild it with `cd depictio/viewer && pnpm run build:catalog-preview`"
            )
        html = html.replace(marker, f'<script nonce="{nonce}" type="module"', 1)
    # Patch server-relative logo paths → inline data URIs so they render offline.
    return inline_logos(html)


def render_html(
    output: Any,
    theme: str = "light",
    tool: Any = None,
    render_id: str | None = None,
    nonce: str | None = None,
) -> str:
    """Inject a single output (wrapped as a one-item gallery) into the bundle.

    Opens straight into the output's detail view via ``initialOutputId``.
    When ``render_id`` is given only the matching render is included, so the
    iframe shows a single component rather than the full output page.
    """
    blob = build_payload(output, theme, tool)
    if render_id is not None:
        blob = {
            **blob,
            "renders": [r for r in blob["renders"] if r.get("index") == render_id],
        }
    outputs = [_entry_from_blob(blob)]
    # No parent tool (e.g. a bare output id): fabricate a one-tool group from the output.
    if tool is not None:
        tool_group = _tool_dict(tool, outputs)
    else:
        tool_group = {
            "id": output.id,
            "name": output.id,
            "description": "",
            "homepage": None,
            "nf_core_url": None,
            "biotools_url": None,
            "edam_topics": [],
            "outputs": outputs,
        }
    payload = {
        "theme": blob["theme"],
        "initialOutputId": output.id,
        "initialRenderId": render_id,
        "tools": [tool_group],
        "data": blob["data"],
    }
    return _inject(payload, nonce)


def render_gallery_html(entries: Any, theme: str = "light", nonce: str | None = None) -> str:
    """Inject the whole catalog (gallery + every output's live payload)."""
    return _inject(build_gallery_payload(entries, theme), nonce)


# ---------------------------------------------------------------------------
# Static catalog site (`depictio catalog export-site`)
# ---------------------------------------------------------------------------

# Output ids name files on a static host, so keep them to a plain filename.
_SITE_OUTPUT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _write_json(path: Path, payload: Any) -> int:
    """Write compact JSON (NaN-free, numpy-free) and return its size in bytes."""
    body = json.dumps(json_safe(payload), default=str, separators=(",", ":"))
    path.write_text(body)
    return len(body.encode("utf-8"))


# How many ``output_id:index`` of failed renders the export stats name.
RENDER_ERROR_LIST_LIMIT = 20


def export_site_data(entries: Any, out_dir: Path, version: str) -> dict[str, Any]:
    """Write the catalog as an index plus one JSON file per output.

    The gallery puts every output's payload in one page, ~26 MB of JSON before
    the bundle. The site (``build:catalog-site``) opens on ``index.json`` alone,
    the gallery payload minus every output's fixture and data, and fetches
    ``outputs/<output_id>.json`` (``{fixturePreview, data}``) when that output
    is shown. Same entries, same renders, same data as the gallery: only when
    it is downloaded changes.

    The payload does not depend on the theme (the bundle applies it), so one
    export serves both; the site takes the theme from its URL.

    An output whose payload cannot be built is still listed, with ``ok: false``
    and its error, as in the gallery; it gets no file.

    A render that failed inside an output that is otherwise fine carries ``_error``
    and shows as an error card; it does not fail the output, so ``failed`` misses it.
    ``render_errors`` counts them and ``render_error_ids`` names the first
    ``RENDER_ERROR_LIST_LIMIT`` as ``output_id:index``.

    Returns counts and sizes: ``tools``, ``outputs``, ``failed``, ``render_errors``,
    ``render_error_ids``, ``index_bytes``, ``outputs_bytes``.
    """
    out_dir = Path(out_dir)
    outputs_dir = out_dir / "outputs"
    outputs_dir.mkdir(parents=True, exist_ok=True)

    tools: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    render_error_ids: list[str] = []
    stats: dict[str, Any] = {
        "tools": 0,
        "outputs": 0,
        "failed": 0,
        "render_errors": 0,
        "render_error_ids": render_error_ids,
        "index_bytes": 0,
        "outputs_bytes": 0,
    }
    for entry in entries:
        listed = []
        for output in entry.outputs:
            _claim_output_id(output.id, seen_ids)
            if not _SITE_OUTPUT_ID.fullmatch(output.id):
                raise CatalogPayloadError(
                    f"output id {output.id!r} cannot name a file of the catalog site"
                )
            out_entry, out_data = _output_entry(output, entry, "light")
            if out_entry["ok"]:
                stats["outputs_bytes"] += _write_json(
                    outputs_dir / f"{output.id}.json",
                    {"fixturePreview": out_entry["fixturePreview"], "data": out_data},
                )
            else:
                stats["failed"] += 1
            for render in out_entry["renders"]:
                if render.get("_error"):
                    stats["render_errors"] += 1
                    if len(render_error_ids) < RENDER_ERROR_LIST_LIMIT:
                        render_error_ids.append(f"{output.id}:{render.get('index')}")
            listed.append({**out_entry, "fixturePreview": None})
            stats["outputs"] += 1
        tools.append(_tool_dict(entry, listed))
        stats["tools"] += 1

    index = {
        "version": version,
        "theme": "light",
        "initialOutputId": None,
        "tools": tools,
        "data": _empty_data(),
    }
    stats["index_bytes"] = _write_json(out_dir / "index.json", index)
    return stats
