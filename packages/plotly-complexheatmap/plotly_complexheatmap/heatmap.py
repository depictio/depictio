"""Main ``ComplexHeatmap`` class — the public entry-point."""

from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np
import plotly.graph_objects as go
from numpy.typing import NDArray

from plotly_complexheatmap.annotations import HeatmapAnnotation, brick_gap
from plotly_complexheatmap.clustering import DendrogramResult, compute_dendrogram, dendrogram_traces
from plotly_complexheatmap.layout import GridLayout, compute_grid_layout, create_figure
from plotly_complexheatmap.legends import collect_legend_items
from plotly_complexheatmap.utils import COMPLEXHEATMAP_COLORSCALE, FONT_FAMILY, normalize_data, validate_data

# Plotly 6+ merged Heatmapgl into Heatmap; detect availability
_HAS_HEATMAPGL = hasattr(go, "Heatmapgl")

# WebGL auto-switch threshold (rows * cols) — only used on Plotly <6
_WEBGL_THRESHOLD = 100_000

# Vertical pixels a 9pt row tick label needs to itself before it overprints its
# neighbour. Plotly draws every label it is handed whatever the row pitch, so
# past this density the labels stop being labels and become a solid dark band
# down the side of the map.
_MIN_ROW_LABEL_PITCH_PX = 11

# A cell with no value (a pair a long list never names, a hole in a distance
# matrix) is NaN in ``z``, which Plotly leaves unpainted: on a white paper it
# reads as the scale's white middle, i.e. as a value. It is drawn instead by a
# second, single-colour heatmap holding only those cells, marked with this
# ``meta`` so a consumer restyling the value heatmap can tell it apart.
MISSING_CELLS_META = {"complexheatmap": "missing"}
MISSING_CELL_HOVER = "row: %{customdata[0]}<br>col: %{customdata[1]}<br>no data<extra></extra>"
_DEFAULT_MISSING_COLOR = "#DEE2E6"


def _no_gap_hover(trace_cls: type) -> dict[str, bool]:
    """``hoverongaps=False`` where the trace type has it (Plotly <6 Heatmapgl does not)."""
    return {"hoverongaps": False} if trace_cls is go.Heatmap else {}


# Column tick labels: their font size, the average advance of one character of
# the Arial/Helvetica stack in em (digits are 0.556em, lowercase a little less),
# and the gap between the axis line and the label.
COL_LABEL_FONT_PX = 10
_CHAR_WIDTH_EM = 0.55
_COL_LABEL_GAP_PX = 6


class ComplexHeatmap:
    """Clustered heatmap with dendrograms, annotation tracks, and split support.

    Parameters
    ----------
    data:
        2-D data — ``pandas.DataFrame`` or array-like.
    cluster_rows / cluster_cols:
        Whether to perform hierarchical clustering on rows / columns.
    top_annotation / bottom_annotation:
        ``HeatmapAnnotation`` objects for column annotations (top/bottom).
    left_annotation / right_annotation:
        ``HeatmapAnnotation`` objects for row annotations (left/right).
    colorscale:
        Any Plotly-compatible colorscale name or list.  Defaults to
        a ComplexHeatmap-style blue–white–red diverging scale.
    normalize:
        ``"none"``, ``"row"``, ``"column"``, or ``"global"`` z-score normalisation.
    use_webgl:
        ``None`` (auto — use WebGL above threshold), ``True``, or ``False``.
    split_rows_by:
        Split the heatmap into horizontal groups.  Either a list of group
        labels (one per row), or a string naming an annotation track.
    cluster_method / cluster_metric:
        Parameters forwarded to ``scipy.cluster.hierarchy``. They apply to both
        axes unless an axis-specific override below is set.
    row_cluster_method / row_cluster_metric / col_cluster_method / col_cluster_metric:
        Optional per-axis overrides of ``cluster_method`` / ``cluster_metric``.
        ``None`` (the default) keeps the shared value, so a heatmap built
        without them clusters exactly as before.
    dendro_ratio:
        Fraction of figure allocated to each dendrogram axis.
    name:
        Name for the heatmap colourbar title.
    title:
        Figure title displayed at the top-centre of the figure.
    description:
        Subtitle text displayed below the title.
    width / height:
        Figure size in pixels.
    show_row_labels:
        ``None`` (auto — draw them only where the row pitch leaves room),
        ``True`` or ``False`` to force it either way.
    missing_color:
        Fill of a cell with no value (NaN). Such a cell is never coloured as a
        value, never clustered as one, and its hover says "no data".
    """

    def __init__(
        self,
        data: Any,
        *,
        cluster_rows: bool = True,
        cluster_cols: bool = True,
        top_annotation: HeatmapAnnotation | None = None,
        bottom_annotation: HeatmapAnnotation | None = None,
        left_annotation: HeatmapAnnotation | None = None,
        right_annotation: HeatmapAnnotation | None = None,
        colorscale: str | list[list[Any]] | None = None,
        normalize: str = "none",
        use_webgl: bool | None = None,
        split_rows_by: Sequence[str] | str | None = None,
        cluster_method: str = "ward",
        cluster_metric: str = "euclidean",
        row_cluster_method: str | None = None,
        row_cluster_metric: str | None = None,
        col_cluster_method: str | None = None,
        col_cluster_metric: str | None = None,
        dendro_ratio: float = 0.08,
        name: str = "",
        title: str = "",
        description: str = "",
        width: int = 900,
        height: int = 700,
        show_row_labels: bool | None = None,
        missing_color: str | None = None,
    ) -> None:
        arr, row_labels, col_labels = validate_data(data)
        self._raw = arr
        self._data = normalize_data(arr, method=normalize)
        self._row_labels = row_labels
        self._col_labels = col_labels

        self.cluster_rows = cluster_rows
        self.cluster_cols = cluster_cols
        self.top_annotation = top_annotation
        self.bottom_annotation = bottom_annotation
        self.left_annotation = left_annotation
        self.right_annotation = right_annotation
        self.colorscale = colorscale if colorscale is not None else COMPLEXHEATMAP_COLORSCALE
        self.use_webgl = use_webgl
        self.split_rows_by = split_rows_by
        self.cluster_method = cluster_method
        self.cluster_metric = cluster_metric
        self.row_cluster_method = row_cluster_method or cluster_method
        self.row_cluster_metric = row_cluster_metric or cluster_metric
        self.col_cluster_method = col_cluster_method or cluster_method
        self.col_cluster_metric = col_cluster_metric or cluster_metric
        self.dendro_ratio = dendro_ratio
        self.name = name
        self.title = title
        self.description = description
        self.width = width
        self.height = height
        self.show_row_labels = show_row_labels
        self.missing_color = missing_color or _DEFAULT_MISSING_COLOR

        # Computed during to_plotly()
        self._row_labels_visible: bool = True
        self._row_dendro: DendrogramResult | None = None
        self._col_dendro: DendrogramResult | None = None
        self._row_order: NDArray[np.intp] | None = None
        self._col_order: NDArray[np.intp] | None = None
        self._split_groups: list[str] | None = None
        self._group_indices: dict[str, NDArray[np.intp]] | None = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @classmethod
    def from_dataframe(
        cls,
        df: Any,
        *,
        index_column: str | None = None,
        value_columns: list[str] | None = None,
        row_annotations: list[str] | dict[str, dict[str, Any]] | None = None,
        col_annotations: dict[str, Any] | None = None,
        row_annotation_side: str = "right",
        col_annotation_side: str = "top",
        **kwargs: Any,
    ) -> ComplexHeatmap:
        """Build a ``ComplexHeatmap`` from a single pandas or polars DataFrame.

        This is the recommended entry-point for Depictio integration: pass one
        DataFrame and specify which columns hold heatmap values vs. annotations.

        Parameters
        ----------
        df:
            A ``pandas.DataFrame`` or ``polars.DataFrame``.
        index_column:
            Column to use as row labels.  For pandas, defaults to the
            existing index; for polars (which has no index), defaults to
            integer row numbers.
        value_columns:
            Columns whose values form the heatmap matrix.  When *None*,
            all numeric columns **not** listed in *row_annotations* are
            used automatically.
        row_annotations:
            Per-row metadata extracted from the DataFrame.

            - ``list[str]``: column names — track type is auto-detected
              (string → categorical, numeric → bar chart).
            - ``dict[str, dict]``: column names mapped to config dicts
              accepted by :class:`HeatmapAnnotation` (e.g.
              ``{"score": {"type": "bar", "color": "#4C78A8"}}``).
        col_annotations:
            Per-column metadata — **not** in the DataFrame (because each
            column is a heatmap variable, not a row).  Passed as keyword
            arguments to :class:`HeatmapAnnotation`, e.g.
            ``{"group": ["A", "A", "B", "B"]}``.
        row_annotation_side:
            ``"left"`` or ``"right"`` (default).
        col_annotation_side:
            ``"top"`` (default) or ``"bottom"``.
        **kwargs:
            Forwarded to :meth:`ComplexHeatmap.__init__`
            (``colorscale``, ``normalize``, ``cluster_rows``, etc.).

        Examples
        --------
        >>> import pandas as pd
        >>> df = pd.DataFrame({
        ...     "gene": ["TP53", "BRCA1", "EGFR"],
        ...     "pathway": ["apoptosis", "repair", "signaling"],
        ...     "sample_A": [1.2, 0.5, 3.1],
        ...     "sample_B": [0.8, 2.1, 1.0],
        ...     "sample_C": [2.0, 1.3, 0.4],
        ... })
        >>> hm = ComplexHeatmap.from_dataframe(
        ...     df,
        ...     index_column="gene",
        ...     row_annotations=["pathway"],
        ...     col_annotations={"group": ["ctrl", "ctrl", "treat"]},
        ... )
        """
        pdf = _to_pandas(df, index_column=index_column)

        # Determine which columns are annotations vs. heatmap values
        anno_cols: set[str] = set()
        if row_annotations is not None:
            if isinstance(row_annotations, list):
                anno_cols = set(row_annotations)
            else:
                for col, cfg in row_annotations.items():
                    if isinstance(cfg, dict) and "columns" in cfg:
                        anno_cols.update(cfg["columns"])  # multi-column source
                    else:
                        anno_cols.add(col)

        if value_columns is None:
            value_columns = [c for c in pdf.columns if c not in anno_cols and pdf[c].dtype.kind in ("f", "i", "u")]
        if not value_columns:
            raise ValueError("No numeric value columns found. Specify value_columns explicitly.")

        data_df = pdf[value_columns]

        # Build row annotations
        if row_annotations is not None:
            ha_kw: dict[str, Any] = {}
            if isinstance(row_annotations, list):
                for col in row_annotations:
                    ha_kw[col] = pdf[col].tolist()
            else:
                for col, cfg in row_annotations.items():
                    if isinstance(cfg, dict):
                        if "columns" in cfg:
                            # Multi-column stacked bar: combine into 2D array
                            multi_cols = cfg["columns"]
                            values_2d = pdf[multi_cols].values.tolist()
                            ha_kw[col] = {"values": values_2d, **{k: v for k, v in cfg.items() if k != "columns"}}
                        else:
                            ha_kw[col] = {"values": pdf[col].tolist(), **cfg}
                    else:
                        ha_kw[col] = pdf[col].tolist()

            row_ha = HeatmapAnnotation(which="row", **ha_kw)
            side_key = "left_annotation" if row_annotation_side == "left" else "right_annotation"
            kwargs.setdefault(side_key, row_ha)

        # Build column annotations
        if col_annotations is not None:
            col_ha = HeatmapAnnotation(which="column", **col_annotations)
            side_key = "top_annotation" if col_annotation_side == "top" else "bottom_annotation"
            kwargs.setdefault(side_key, col_ha)

        return cls(data_df, **kwargs)

    def to_plotly(self) -> go.Figure:
        """Build and return the complete Plotly ``Figure``."""
        self._resolve_split()
        self._cluster()
        self._reorder()

        layout = self._build_layout()
        fig: go.Figure = create_figure(layout)  # type: ignore[assignment]

        self._add_heatmap(fig, layout)
        self._add_dendrograms(fig, layout)
        self._add_top_annotations(fig, layout)
        self._add_bottom_annotations(fig, layout)
        self._add_left_annotations(fig, layout)
        self._add_right_annotations(fig, layout)
        self._add_legends(fig)
        self._style_axes(fig, layout)
        self._style_figure(fig, layout)

        return fig

    # ------------------------------------------------------------------
    # Split resolution
    # ------------------------------------------------------------------

    def _resolve_split(self) -> None:
        if self.split_rows_by is None:
            self._split_groups = None
            self._group_indices = None
            return

        labels: list[str]
        if isinstance(self.split_rows_by, str):
            labels = self._find_split_labels(self.split_rows_by)
        else:
            labels = [str(v) for v in self.split_rows_by]

        if len(labels) != self._data.shape[0]:
            raise ValueError(f"split_rows_by length ({len(labels)}) != data rows ({self._data.shape[0]})")

        unique = sorted(set(labels))
        self._split_groups = unique
        self._group_indices = {}
        for g in unique:
            self._group_indices[g] = np.array([i for i, v in enumerate(labels) if v == g])

    def _find_split_labels(self, track_name: str) -> list[str]:
        for ha in (self.right_annotation, self.left_annotation, self.top_annotation):
            if ha is None:
                continue
            for track in ha.tracks:
                if track.name == track_name:
                    return [str(v) for v in track.values]
        raise ValueError(f"Annotation track {track_name!r} not found for split_rows_by")

    # ------------------------------------------------------------------
    # Clustering
    # ------------------------------------------------------------------

    def _cluster(self) -> None:
        if self.cluster_cols:
            self._col_dendro = compute_dendrogram(
                self._data.T,
                method=self.col_cluster_method,
                metric=self.col_cluster_metric,
            )
            self._col_order = self._col_dendro.leaf_order
        else:
            self._col_order = np.arange(self._data.shape[1])

        if self._split_groups is not None:
            self._cluster_split_rows()
        elif self.cluster_rows:
            self._row_dendro = compute_dendrogram(
                self._data,
                method=self.row_cluster_method,
                metric=self.row_cluster_metric,
            )
            self._row_order = self._row_dendro.leaf_order
        else:
            self._row_order = np.arange(self._data.shape[0])

    def _cluster_split_rows(self) -> None:
        """Cluster within each row-split group independently."""
        assert self._group_indices is not None
        assert self._split_groups is not None

        self._group_dendros: dict[str, DendrogramResult | None] = {}
        ordered_per_group: dict[str, NDArray[np.intp]] = {}

        for g in self._split_groups:
            idx = self._group_indices[g]
            if self.cluster_rows and len(idx) > 1:
                dn = compute_dendrogram(
                    self._data[idx],
                    method=self.row_cluster_method,
                    metric=self.row_cluster_metric,
                )
                ordered_per_group[g] = idx[dn.leaf_order]
                self._group_dendros[g] = dn
            else:
                ordered_per_group[g] = idx
                self._group_dendros[g] = None

        self._row_order = np.concatenate([ordered_per_group[g] for g in self._split_groups])
        self._group_indices = ordered_per_group

    # ------------------------------------------------------------------
    # Reordering
    # ------------------------------------------------------------------

    def _reorder(self) -> None:
        assert self._row_order is not None
        assert self._col_order is not None

        self._data = self._data[np.ix_(self._row_order, self._col_order)]
        self._row_labels = [self._row_labels[i] for i in self._row_order]
        self._col_labels = [self._col_labels[i] for i in self._col_order]

        if self.top_annotation is not None:
            self.top_annotation = self.top_annotation.reorder(self._col_order)
        if self.bottom_annotation is not None:
            self.bottom_annotation = self.bottom_annotation.reorder(self._col_order)
        if self.left_annotation is not None:
            self.left_annotation = self.left_annotation.reorder(self._row_order)
        if self.right_annotation is not None:
            self.right_annotation = self.right_annotation.reorder(self._row_order)

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def _build_layout(self) -> GridLayout:
        if self._split_groups is not None:
            assert self._group_indices is not None
            group_sizes = [len(self._group_indices[g]) for g in self._split_groups]
        else:
            group_sizes = [self._data.shape[0]]

        return compute_grid_layout(
            has_col_dendro=self.cluster_cols,
            has_row_dendro=self.cluster_rows,
            top_annotation=self.top_annotation,
            bottom_annotation=self.bottom_annotation,
            left_annotation=self.left_annotation,
            right_annotation=self.right_annotation,
            n_row_groups=len(group_sizes),
            group_sizes=group_sizes,
            dendro_ratio=self.dendro_ratio,
            total_rows=self._data.shape[0],
        )

    # ------------------------------------------------------------------
    # Density
    # ------------------------------------------------------------------

    def _row_pitch_px(self, layout: GridLayout, cell: tuple[int, int], n_items: int) -> float:
        """Plot-area pixels one data row gets in the grid cell *cell*.

        The figure size and the grid fractions both live here, so this is the
        only place that can answer the question — the tracks are handed the
        answer rather than a reference back to the heatmap.

        The grid fractions divide the PLOT AREA, not the figure, so the margins
        come off first: counting them in overstates the room every row has by
        whatever the title and the rotated column labels took.
        """
        if n_items <= 0:
            return 0.0
        top, bottom = self._vertical_margins()
        row_idx = cell[0] - 1
        fraction = layout.row_heights[row_idx] if row_idx < len(layout.row_heights) else 1.0
        return (max(0.0, self.height - top - bottom) * fraction) / n_items

    def _col_pitch_px(self, layout: GridLayout, cell: tuple[int, int], n_items: int) -> float:
        """Plot-area pixels one data column gets in the grid cell *cell*."""
        if n_items <= 0:
            return 0.0
        left, right = self._horizontal_margins(layout)
        col_idx = cell[1] - 1
        fraction = layout.column_widths[col_idx] if col_idx < len(layout.column_widths) else 1.0
        return (max(0.0, self.width - left - right) * fraction) / n_items

    # ------------------------------------------------------------------
    # Heatmap traces
    # ------------------------------------------------------------------

    def _should_use_webgl(self) -> bool:
        if self.use_webgl is not None:
            return self.use_webgl
        return self._data.shape[0] * self._data.shape[1] > _WEBGL_THRESHOLD

    def _colorbar_props(self) -> dict[str, object]:
        """Colorbar pinned to the figure's right edge, bottom-aligned.

        The previous placement was ``x = 1.0 + row_label_width / self.width`` in
        *paper* units, which is a fraction of the plotting area rather than of
        the figure. The two only agree while the figure is genuinely rendered at
        ``self.width``; any consumer that drops width/height to make the figure
        responsive (Depictio's React tile does exactly that) shrinks the plotting
        area, and the same fraction then resolves to a smaller pixel offset, so
        the colorbar slid left on top of the row labels as the tile narrowed.
        Anchoring to the container's right edge takes the rendered width out of
        the equation: ``_style_figure`` reserves a right margin wide enough for
        the row labels plus this band, so the band the colorbar lands in is empty
        at every figure size. Bottom-aligning it keeps it clear of the legend,
        which occupies the same band at the top.
        """
        title_cfg: dict[str, object] | None = None
        if self.name:
            title_cfg = {"text": self.name, "font": {"size": 10, "family": FONT_FAMILY}}

        return {
            "title": title_cfg,
            "len": 0.35,
            "thickness": 12,
            "outlinewidth": 0,
            "xpad": 4,
            "xref": "container",
            "x": 1.0,
            "xanchor": "right",
            "yref": "paper",
            "y": 0.0,
            "yanchor": "bottom",
            "tickfont": {"size": 9, "family": FONT_FAMILY},
        }

    def _heatmap_class(self) -> type:
        webgl = self._should_use_webgl()
        if webgl and _HAS_HEATMAPGL:
            return go.Heatmapgl
        return go.Heatmap

    def _add_heatmap(self, fig: go.Figure, layout: GridLayout) -> None:
        HeatmapTrace = self._heatmap_class()

        if self._split_groups is not None:
            self._add_split_heatmaps(fig, layout, HeatmapTrace)
        else:
            r, c = layout.heatmap_cells[0]
            col_pos = np.arange(self._data.shape[1], dtype=float)
            row_pos = np.arange(self._data.shape[0], dtype=float)

            trace = HeatmapTrace(
                z=self._data,
                x=col_pos,
                y=row_pos,
                colorscale=self.colorscale,
                colorbar=self._colorbar_props(),
                hovertemplate="row: %{customdata[0]}<br>col: %{customdata[1]}<br>value: %{z:.3f}<extra></extra>",
                customdata=self._hover_custom(self._row_labels, self._col_labels),
                # A cell with no value is the missing-cell trace's to hover.
                **_no_gap_hover(HeatmapTrace),
                # Same density guard as the annotation strips: a half-pixel gap
                # on a one-pixel cell washes the map out to a faint band.
                xgap=brick_gap(self._col_pitch_px(layout, (r, c), self._data.shape[1]), 0.5),
                ygap=brick_gap(self._row_pitch_px(layout, (r, c), self._data.shape[0]), 0.5),
            )
            fig.add_trace(trace, row=r, col=c)
            self._add_missing_cells(fig, trace, HeatmapTrace, r, c)

    def _add_split_heatmaps(self, fig: go.Figure, layout: GridLayout, HeatmapTrace: type) -> None:
        assert self._split_groups is not None
        assert self._group_indices is not None

        offset = 0
        for gi, g in enumerate(self._split_groups):
            gs = len(self._group_indices[g])
            z = self._data[offset : offset + gs]
            rl = self._row_labels[offset : offset + gs]
            col_pos = np.arange(self._data.shape[1], dtype=float)
            row_pos = np.arange(gs, dtype=float)

            r, c = layout.heatmap_cells[gi]
            show_colorbar = gi == 0

            trace = HeatmapTrace(
                z=z,
                x=col_pos,
                y=row_pos,
                colorscale=self.colorscale,
                showscale=show_colorbar,
                colorbar=self._colorbar_props() if show_colorbar else None,
                hovertemplate="row: %{customdata[0]}<br>col: %{customdata[1]}<br>value: %{z:.3f}<extra></extra>",
                customdata=self._hover_custom(rl, self._col_labels),
                **_no_gap_hover(HeatmapTrace),
                xgap=brick_gap(self._col_pitch_px(layout, (r, c), self._data.shape[1]), 0.5),
                ygap=brick_gap(self._row_pitch_px(layout, (r, c), gs), 0.5),
            )
            fig.add_trace(trace, row=r, col=c)
            self._add_missing_cells(fig, trace, HeatmapTrace, r, c)
            offset += gs

    def _add_missing_cells(self, fig: go.Figure, trace: Any, HeatmapTrace: type, r: int, c: int) -> None:
        """Paint the cells of *trace* that hold no value in ``missing_color``.

        Nothing is added when every cell has a value. The value trace keeps its
        NaN (no colour, no text); this one holds 1 where it is NaN and NaN
        elsewhere, on the same positions and gaps, so it covers exactly those.
        """
        z = np.asarray(trace.z, dtype=float)
        missing = ~np.isfinite(z)
        if not missing.any():
            return
        fig.add_trace(
            HeatmapTrace(
                z=np.where(missing, 1.0, np.nan),
                x=trace.x,
                y=trace.y,
                colorscale=[[0.0, self.missing_color], [1.0, self.missing_color]],
                showscale=False,
                hovertemplate=MISSING_CELL_HOVER,
                **_no_gap_hover(HeatmapTrace),
                customdata=trace.customdata,
                xgap=trace.xgap,
                ygap=trace.ygap,
                name="no data",
                meta=MISSING_CELLS_META,
            ),
            row=r,
            col=c,
        )

    @staticmethod
    def _hover_custom(row_labels: list[str], col_labels: list[str]) -> NDArray[np.object_]:
        """Build a (n_rows, n_cols, 2) customdata array for hover templates."""
        nr, nc = len(row_labels), len(col_labels)
        cd = np.empty((nr, nc, 2), dtype=object)
        for i, rl in enumerate(row_labels):
            for j, cl in enumerate(col_labels):
                cd[i, j, 0] = rl
                cd[i, j, 1] = cl
        return cd

    # ------------------------------------------------------------------
    # Dendrogram traces
    # ------------------------------------------------------------------

    def _add_dendrograms(self, fig: go.Figure, layout: GridLayout) -> None:
        if self._col_dendro is not None and layout.col_dendro_cell is not None:
            r, c = layout.col_dendro_cell
            for tr in dendrogram_traces(self._col_dendro, orientation="top"):
                fig.add_trace(tr, row=r, col=c)

        if self._split_groups is not None:
            self._add_split_row_dendrograms(fig, layout)
        elif self._row_dendro is not None and layout.row_dendro_cells:
            r, c = layout.row_dendro_cells[0]
            for tr in dendrogram_traces(self._row_dendro, orientation="left"):
                fig.add_trace(tr, row=r, col=c)

    def _add_split_row_dendrograms(self, fig: go.Figure, layout: GridLayout) -> None:
        assert self._split_groups is not None
        if not hasattr(self, "_group_dendros"):
            return

        for gi, g in enumerate(self._split_groups):
            dn = self._group_dendros.get(g)
            if dn is None or gi >= len(layout.row_dendro_cells):
                continue
            r, c = layout.row_dendro_cells[gi]
            for tr in dendrogram_traces(dn, orientation="left"):
                fig.add_trace(tr, row=r, col=c)

    # ------------------------------------------------------------------
    # Annotation traces
    # ------------------------------------------------------------------

    def _add_top_annotations(self, fig: go.Figure, layout: GridLayout) -> None:
        if self.top_annotation is None:
            return
        col_pos = np.arange(self._data.shape[1], dtype=float)

        for ti, track in enumerate(self.top_annotation.tracks):
            if ti >= len(layout.top_anno_cells):
                break
            cells = layout.top_anno_cells[ti]
            if not cells:
                continue
            r, c = cells[0]
            pitch = self._col_pitch_px(layout, (r, c), self._data.shape[1])
            for tr in track.to_traces("x", col_pos, pitch):
                fig.add_trace(tr, row=r, col=c)

    def _add_bottom_annotations(self, fig: go.Figure, layout: GridLayout) -> None:
        if self.bottom_annotation is None:
            return
        col_pos = np.arange(self._data.shape[1], dtype=float)

        for ti, track in enumerate(self.bottom_annotation.tracks):
            if ti >= len(layout.bottom_anno_cells):
                break
            cells = layout.bottom_anno_cells[ti]
            if not cells:
                continue
            r, c = cells[0]
            pitch = self._col_pitch_px(layout, (r, c), self._data.shape[1])
            for tr in track.to_traces("x", col_pos, pitch):
                fig.add_trace(tr, row=r, col=c)

    def _add_left_annotations(self, fig: go.Figure, layout: GridLayout) -> None:
        if self.left_annotation is None:
            return

        if self._split_groups is not None:
            self._add_split_side_annotations(fig, layout, self.left_annotation, layout.left_anno_cells)
            return

        row_pos = np.arange(self._data.shape[0], dtype=float)
        if layout.left_anno_cells and layout.left_anno_cells[0]:
            for ti, track in enumerate(self.left_annotation.tracks):
                if ti >= len(layout.left_anno_cells[0]):
                    break
                r, c = layout.left_anno_cells[0][ti]
                pitch = self._row_pitch_px(layout, (r, c), self._data.shape[0])
                for tr in track.to_traces("y", row_pos, pitch):
                    fig.add_trace(tr, row=r, col=c)

    def _add_right_annotations(self, fig: go.Figure, layout: GridLayout) -> None:
        if self.right_annotation is None:
            return

        if self._split_groups is not None:
            self._add_split_side_annotations(fig, layout, self.right_annotation, layout.right_anno_cells)
            return

        row_pos = np.arange(self._data.shape[0], dtype=float)
        if layout.right_anno_cells and layout.right_anno_cells[0]:
            for ti, track in enumerate(self.right_annotation.tracks):
                if ti >= len(layout.right_anno_cells[0]):
                    break
                r, c = layout.right_anno_cells[0][ti]
                pitch = self._row_pitch_px(layout, (r, c), self._data.shape[0])
                for tr in track.to_traces("y", row_pos, pitch):
                    fig.add_trace(tr, row=r, col=c)

    def _add_split_side_annotations(
        self,
        fig: go.Figure,
        layout: GridLayout,
        annotation: HeatmapAnnotation,
        anno_cells: list[list[tuple[int, int]]],
    ) -> None:
        """Add left or right annotations for split heatmaps."""
        assert self._split_groups is not None
        assert self._group_indices is not None

        offset = 0
        for gi, g in enumerate(self._split_groups):
            gs = len(self._group_indices[g])
            row_pos = np.arange(gs, dtype=float)

            if gi >= len(anno_cells):
                break
            cells = anno_cells[gi]

            for ti, track in enumerate(annotation.tracks):
                if ti >= len(cells):
                    break
                r, c = cells[ti]
                sliced_vals = np.asarray(track.values)[offset : offset + gs]
                tmp = _slice_track(track, sliced_vals.tolist())
                if tmp is None:
                    continue

                pitch = self._row_pitch_px(layout, (r, c), gs)
                for tr in tmp.to_traces("y", row_pos, pitch):
                    if gi > 0 and hasattr(tr, "showlegend"):
                        tr.showlegend = False
                    fig.add_trace(tr, row=r, col=c)

            offset += gs

    # ------------------------------------------------------------------
    # Legends
    # ------------------------------------------------------------------

    def _add_legends(self, fig: go.Figure) -> None:
        for item in collect_legend_items(
            self.top_annotation, self.bottom_annotation, self.left_annotation, self.right_annotation
        ):
            fig.add_trace(item)

    # ------------------------------------------------------------------
    # Axis styling
    # ------------------------------------------------------------------

    def _style_axes(self, fig: go.Figure, layout: GridLayout) -> None:
        """Configure tick labels, grid lines, and axis visibility."""
        has_right_anno = bool(self.right_annotation and layout.right_anno_cells and layout.right_anno_cells[0])
        has_left_anno = bool(self.left_annotation and layout.left_anno_cells and layout.left_anno_cells[0])

        # Hide all axes by default
        for ax_name in list(fig.layout):
            ax_str = str(ax_name)
            if ax_str.startswith("xaxis") or ax_str.startswith("yaxis"):
                fig.layout[ax_name].update(  # type: ignore[index]
                    showgrid=False,
                    zeroline=False,
                    showticklabels=False,
                    showline=False,
                )

        # Column labels on the bottom-most heatmap (or bottom annotation)
        if layout.bottom_anno_cells:
            last_cell = layout.bottom_anno_cells[-1][0]
        else:
            last_cell = layout.heatmap_cells[-1]
        hm_xaxis = self._axis_name(fig, last_cell, "x")
        fig.layout[hm_xaxis].update(
            tickvals=list(range(len(self._col_labels))),
            ticktext=self._col_labels,
            showticklabels=True,
            tickangle=-self._col_tickangle_deg(),
            side="bottom",
            tickfont={"size": COL_LABEL_FONT_PX, "family": FONT_FAMILY},
        )

        # Explicitly suppress x-ticks on non-bottom heatmap cells (split case)
        if len(layout.heatmap_cells) > 1:
            for cell in layout.heatmap_cells[:-1]:
                xax = self._axis_name(fig, cell, "x")
                fig.layout[xax].update(showticklabels=False, tickvals=[])

        # Row labels — place on the RIGHTMOST element
        self._place_row_labels(fig, layout, has_right_anno)

        # Explicit y-range on ALL cells in each heatmap row (prevents
        # padding from box/violin/scatter traces and keeps annotation
        # heights exactly matching the heatmap)
        self._constrain_y_ranges(fig, layout)

        # Top/bottom annotation x-axes — hide (shared with heatmap columns)
        for cells_list in (layout.top_anno_cells, layout.bottom_anno_cells):
            for cells in cells_list:
                for cell in cells:
                    xax = self._axis_name(fig, cell, "x")
                    fig.layout[xax].update(showticklabels=False)

        # Left annotation axes — show track name as axis title
        if has_left_anno:
            assert self.left_annotation is not None
            self._label_side_annotation_axes(fig, self.left_annotation, layout.left_anno_cells)

        # Right annotation axes — show track name as axis title
        if has_right_anno:
            assert self.right_annotation is not None
            self._label_side_annotation_axes(fig, self.right_annotation, layout.right_anno_cells)

        # Column dendrogram — no ticks
        if layout.col_dendro_cell is not None:
            xax = self._axis_name(fig, layout.col_dendro_cell, "x")
            yax = self._axis_name(fig, layout.col_dendro_cell, "y")
            fig.layout[xax].update(showticklabels=False)
            fig.layout[yax].update(showticklabels=False)

        # Top annotation axes — show track name as y-axis title for numeric tracks
        if self.top_annotation:
            self._label_col_annotation_axes(fig, self.top_annotation, layout.top_anno_cells)
        if self.bottom_annotation:
            self._label_col_annotation_axes(fig, self.bottom_annotation, layout.bottom_anno_cells)

        # Add borders + value axes on numeric annotation subplots
        self._add_annotation_borders(fig, layout)

        # Ensure barmode is stacked for StackedBarTrack support
        fig.update_layout(barmode="stack")

    def _label_side_annotation_axes(
        self,
        fig: go.Figure,
        ha: HeatmapAnnotation,
        cells_per_group: list[list[tuple[int, int]]],
    ) -> None:
        """Label left/right annotation x-axes: categorical gets track name as tick,
        numeric gets track name as axis title (axis ticks show values)."""
        from plotly_complexheatmap.annotations import CategoricalTrack

        last_group = cells_per_group[-1] if cells_per_group else []
        for ti, track in enumerate(ha.tracks):
            if ti >= len(last_group):
                break
            cell = last_group[ti]
            xax = self._axis_name(fig, cell, "x")
            if isinstance(track, CategoricalTrack):
                fig.layout[xax].update(
                    showticklabels=True,
                    tickvals=[track.name],
                    ticktext=[track.name],
                    tickangle=-90,
                    tickfont={"size": 9, "family": FONT_FAMILY},
                )
            else:
                fig.layout[xax].update(
                    title={"text": track.name, "font": {"size": 9, "family": FONT_FAMILY}},
                )

    def _label_col_annotation_axes(
        self,
        fig: go.Figure,
        ha: HeatmapAnnotation,
        cells_list: list[list[tuple[int, int]]],
    ) -> None:
        """Label top/bottom annotation y-axes: numeric gets track name as axis title."""
        from plotly_complexheatmap.annotations import CategoricalTrack

        for ti, track in enumerate(ha.tracks):
            if ti >= len(cells_list):
                break
            cell = cells_list[ti][0]
            if isinstance(track, CategoricalTrack):
                continue
            yax = self._axis_name(fig, cell, "y")
            fig.layout[yax].update(
                title={"text": track.name, "font": {"size": 9, "family": FONT_FAMILY}},
            )

    def _add_annotation_borders(self, fig: go.Figure, layout: GridLayout) -> None:
        """Add border + axis ticks on numeric annotation subplots only."""
        from plotly_complexheatmap.annotations import CategoricalTrack

        _BORDER = {"showline": True, "linewidth": 1.2, "linecolor": "#666666", "mirror": True}
        _TICK = {
            "showticklabels": True,
            "ticks": "outside",
            "ticklen": 3,
            "tickfont": {"size": 7, "family": FONT_FAMILY},
        }

        def _apply_numeric_border(
            ha: HeatmapAnnotation | None,
            cells_per_group: list[list[tuple[int, int]]],
            orientation: str,
        ) -> None:
            """Apply borders and axis ticks to numeric track cells.

            *orientation*: ``"col"`` for top/bottom annotations (value axis = y),
            ``"row"`` for left/right annotations (value axis = x).

            Borders are drawn on every group; value-axis tick labels are
            shown only on the **bottom-most** group so they don't repeat
            across split-heatmap panels.
            """
            if ha is None:
                return
            n_groups = len(cells_per_group)
            for gi, group_cells in enumerate(cells_per_group):
                is_bottom = gi == n_groups - 1
                for ti, cell in enumerate(group_cells):
                    if ti >= len(ha.tracks):
                        break
                    track = ha.tracks[ti]
                    if isinstance(track, CategoricalTrack):
                        continue
                    xax = self._axis_name(fig, cell, "x")
                    yax = self._axis_name(fig, cell, "y")
                    fig.layout[xax].update(**_BORDER)
                    fig.layout[yax].update(**_BORDER)
                    # Value-axis ticks only on the bottom group
                    if is_bottom:
                        if orientation == "col":
                            fig.layout[yax].update(**_TICK)
                        else:
                            fig.layout[xax].update(**_TICK)

        # Top annotations: flatten into a single group so ti maps to track index
        if self.top_annotation:
            _apply_numeric_border(self.top_annotation, [[c[0] for c in layout.top_anno_cells]], "col")

        # Bottom annotations
        if self.bottom_annotation:
            _apply_numeric_border(self.bottom_annotation, [[c[0] for c in layout.bottom_anno_cells]], "col")

        # Left annotations: cells_per_group[gi] has one cell per track
        if self.left_annotation:
            _apply_numeric_border(self.left_annotation, layout.left_anno_cells, "row")

        # Right annotations
        if self.right_annotation:
            _apply_numeric_border(self.right_annotation, layout.right_anno_cells, "row")

    def _resolve_row_label_visibility(self, layout: GridLayout) -> bool:
        """Whether the row labels have the vertical room to be read.

        Decided once for the whole figure, on the tallest group: labels shown
        on one split panel and dropped from the next would read as a rendering
        fault rather than as a density decision.
        """
        if self.show_row_labels is not None:
            self._row_labels_visible = self.show_row_labels
            return self._row_labels_visible

        cells = layout.heatmap_cells or [(1, 1)]
        if self._split_groups is not None and self._group_indices is not None:
            sizes = [len(self._group_indices[g]) for g in self._split_groups]
        else:
            sizes = [len(self._row_labels)]

        worst = 0.0
        for cell, size in zip(cells, sizes):
            if size <= 0:
                continue
            pitch = self._row_pitch_px(layout, cell, size)
            worst = pitch if worst == 0.0 else min(worst, pitch)
        self._row_labels_visible = worst >= _MIN_ROW_LABEL_PITCH_PX
        return self._row_labels_visible

    def _place_row_labels(self, fig: go.Figure, layout: GridLayout, has_right_anno: bool) -> None:
        """Put row tick labels on the rightmost subplot column."""
        visible = self._resolve_row_label_visibility(layout)
        if self._split_groups is not None:
            self._place_row_labels_split(fig, layout, has_right_anno)
            return

        if has_right_anno:
            label_cell = layout.right_anno_cells[0][-1]
        else:
            label_cell = layout.heatmap_cells[0]

        n = len(self._row_labels)
        y_range = [n - 0.5, -0.5]  # reversed: row 0 at top

        yax = self._axis_name(fig, label_cell, "y")
        fig.layout[yax].update(
            tickvals=list(range(n)) if visible else [],
            ticktext=self._row_labels if visible else [],
            showticklabels=visible,
            side="right",
            range=y_range,
            autorange=False,
            tickfont={"size": 9, "family": FONT_FAMILY},
        )

        hm_yax = self._axis_name(fig, layout.heatmap_cells[0], "y")
        fig.layout[hm_yax].update(range=y_range, autorange=False)

    def _place_row_labels_split(self, fig: go.Figure, layout: GridLayout, has_right_anno: bool) -> None:
        assert self._split_groups is not None
        assert self._group_indices is not None

        offset = 0
        for gi, g in enumerate(self._split_groups):
            gs = len(self._group_indices[g])
            rl = self._row_labels[offset : offset + gs]

            if has_right_anno and gi < len(layout.right_anno_cells) and layout.right_anno_cells[gi]:
                label_cell = layout.right_anno_cells[gi][-1]
            else:
                label_cell = layout.heatmap_cells[gi]

            y_range = [gs - 0.5, -0.5]  # reversed: row 0 at top

            yax = self._axis_name(fig, label_cell, "y")
            fig.layout[yax].update(
                tickvals=list(range(gs)) if self._row_labels_visible else [],
                ticktext=rl if self._row_labels_visible else [],
                showticklabels=self._row_labels_visible,
                side="right",
                range=y_range,
                autorange=False,
                tickfont={"size": 9, "family": FONT_FAMILY},
            )

            hm_yax = self._axis_name(fig, layout.heatmap_cells[gi], "y")
            fig.layout[hm_yax].update(range=y_range, autorange=False)

            offset += gs

    def _constrain_y_ranges(self, fig: go.Figure, layout: GridLayout) -> None:
        """Set explicit y-range on every subplot in each heatmap row.

        This ensures dendrograms, annotations, and the heatmap itself share
        an identical y-extent with no extra padding — critical for box,
        violin, and scatter annotation tracks whose data might otherwise
        cause Plotly to expand the axis.
        """

        def _set_range(cells: list[tuple[int, int]], y_range: list[float]) -> None:
            for cell in cells:
                yax = self._axis_name(fig, cell, "y")
                fig.layout[yax].update(range=y_range, autorange=False)

        if self._split_groups is not None:
            assert self._group_indices is not None
            for gi, g in enumerate(self._split_groups):
                gs = len(self._group_indices[g])
                y_range = [gs - 0.5, -0.5]
                cells: list[tuple[int, int]] = []
                if gi < len(layout.heatmap_cells):
                    cells.append(layout.heatmap_cells[gi])
                if gi < len(layout.row_dendro_cells):
                    cells.append(layout.row_dendro_cells[gi])
                if gi < len(layout.left_anno_cells):
                    cells.extend(layout.left_anno_cells[gi])
                if gi < len(layout.right_anno_cells):
                    cells.extend(layout.right_anno_cells[gi])
                _set_range(cells, y_range)
        else:
            n = self._data.shape[0]
            y_range = [n - 0.5, -0.5]
            cells = list(layout.heatmap_cells) + list(layout.row_dendro_cells)
            for group_cells in layout.left_anno_cells:
                cells.extend(group_cells)
            for group_cells in layout.right_anno_cells:
                cells.extend(group_cells)
            _set_range(cells, y_range)

    def _col_tickangle_deg(self) -> int:
        """How far the column labels turn: upright past 20 columns, else 45 degrees."""
        return 90 if len(self._col_labels) > 20 else 45

    def _vertical_margins(self) -> tuple[float, float]:
        """Top and bottom margin in pixels.

        Split out of ``_style_figure`` because the density guards need it
        before any trace is added: the grid fractions are fractions of what is
        left once these are taken off. Depends on the title and the column
        labels only, both settled by ``_reorder``, so there is no cycle with
        the row-label decision that ``_horizontal_margins`` waits on.
        """
        # Dynamic top margin based on title / description presence
        top_margin = 30.0
        if self.title and self.description:
            top_margin = 65.0
        elif self.title:
            top_margin = 50.0

        # Bottom margin: the vertical extent of the rotated column labels and
        # no more. A label of n characters is a box n * char-width long and
        # one font size tall; turned by the tick angle it reaches
        # sin(angle) * length + cos(angle) * font-size below the axis. The
        # earlier estimate (6px per char plus a flat 14px) left a band of
        # empty figure under every map.
        max_col_label_len = max((len(lbl) for lbl in self._col_labels), default=0)
        angle = math.radians(self._col_tickangle_deg())
        length_px = max_col_label_len * COL_LABEL_FONT_PX * _CHAR_WIDTH_EM
        extent_px = math.sin(angle) * length_px + math.cos(angle) * COL_LABEL_FONT_PX
        bottom_margin = float(max(16, math.ceil(extent_px + _COL_LABEL_GAP_PX)))

        return top_margin, bottom_margin

    def _horizontal_margins(self, layout: GridLayout, legend_texts: list[str] | None = None) -> tuple[float, float]:
        """Left and right margin in pixels.

        *legend_texts* is the measured legend content when the traces already
        exist; before that the widest annotation legend entry is unknown and the
        colorbar sets the floor, which is what the column-density guard needs.
        """
        has_legend = bool(legend_texts and any(legend_texts))

        # The right margin holds two bands side by side: the row labels next to
        # the heatmap, then an outer band shared by the legend (top) and the
        # colorbar (bottom). Both of those are anchored to the container's right
        # edge, so the outer band has to be wide enough for whichever is wider or
        # they would spill inwards over the row labels.
        #
        # Char-pixel approximation at 10pt: ~6px per char is an upper bound for
        # the sans-serif stack; the constant covers the swatch, the gap after it
        # and the legend box's own padding + border.
        max_label_len = max((len(lbl) for lbl in self._row_labels), default=0)
        # Zero when the labels were dropped for density: the band would
        # otherwise still be reserved and the map drawn narrow to make room
        # for nothing.
        label_px = (max_label_len * 7 + 10) if self._resolve_row_label_visibility(layout) else 0
        # Bar thickness 12 + xpad on both sides + room for the value tick labels.
        colorbar_px = 58
        legend_px = (max((len(t) for t in legend_texts or []), default=0) * 6 + 46) if has_legend else 0
        right_margin = float(label_px + max(colorbar_px, legend_px) + 8)

        # Left margin for left annotations or dendrogram
        left_margin = 5.0

        return left_margin, right_margin

    def _style_figure(self, fig: go.Figure, layout: GridLayout) -> None:
        """Apply global figure styling: margins, legend, font, background."""
        # Measure the legend off the traces that will actually draw one rather
        # than off "an annotation exists": a purely numeric annotation track
        # contributes no legend entry, and reserving a band for it would waste
        # right margin the heatmap could have used.
        legend_texts: list[str] = []
        for trace in fig.data:
            if not getattr(trace, "showlegend", False):
                continue
            legend_texts.append(str(getattr(trace, "name", "") or ""))
            group_title = getattr(trace, "legendgrouptitle", None)
            legend_texts.append(str(getattr(group_title, "text", "") or ""))

        left_margin, right_margin = self._horizontal_margins(layout, legend_texts)
        top_margin, bottom_margin = self._vertical_margins()

        fig.update_layout(
            width=self.width,
            height=self.height,
            plot_bgcolor="rgba(0,0,0,0)",
            paper_bgcolor="white",
            margin={"l": left_margin, "r": right_margin, "t": top_margin, "b": bottom_margin},
            font={"family": FONT_FAMILY, "size": 11},
            legend={
                # Container-referenced so the entry never depends on the figure
                # width: paper x=1 is the right edge of the *plotting area*, and
                # a pixel offset past it can only be expressed as a fraction of a
                # width this figure does not control once a responsive consumer
                # strips it. Pinned to the container's right edge instead, the
                # legend always lands in the outer band reserved above.
                "xref": "container",
                "x": 1.0,
                "xanchor": "right",
                "yref": "paper",
                "y": 1.0,
                "yanchor": "top",
                "font": {"size": 10, "family": FONT_FAMILY},
                "tracegroupgap": 8,
                "itemsizing": "constant",
                "bgcolor": "rgba(255,255,255,0.8)",
                "bordercolor": "#cccccc",
                "borderwidth": 1,
            },
        )

        # Title (and optional subtitle via Plotly's native title.subtitle)
        if self.title:
            title_cfg: dict[str, object] = {
                "text": self.title,
                "x": 0.5,
                "xanchor": "center",
                "font": {"size": 16, "family": FONT_FAMILY},
            }
            if self.description:
                title_cfg["subtitle"] = {
                    "text": self.description,
                    "font": {"size": 12, "family": FONT_FAMILY, "color": "#666666"},
                }
            fig.update_layout(title=title_cfg)

    @staticmethod
    def _axis_name(fig: go.Figure, cell: tuple[int, int], axis: str) -> str:
        """Resolve the Plotly axis property name for a subplot cell.

        ``cell`` is 1-indexed ``(row, col)``.
        """
        ref = fig.get_subplot(cell[0], cell[1])
        if ref is None:
            return f"{axis}axis"
        attr = ref.xaxis if axis == "x" else ref.yaxis
        name = attr.plotly_name
        return name


def _to_pandas(df: Any, *, index_column: str | None = None) -> Any:
    """Normalise a pandas or polars DataFrame to a pandas DataFrame.

    If *index_column* is given the corresponding column is set as the index
    (works for both pandas and polars inputs).
    """
    import pandas as pd

    # Polars — import separately so conversion errors propagate clearly
    try:
        import polars as pl
    except ImportError:
        pl = None  # type: ignore[assignment]

    if pl is not None and isinstance(df, pl.DataFrame):
        pdf = df.to_pandas()
        if index_column is not None:
            pdf = pdf.set_index(index_column)
        return pdf

    if not isinstance(df, pd.DataFrame):
        raise TypeError(f"Expected a pandas or polars DataFrame, got {type(df).__name__}")

    if index_column is not None:
        df = df.set_index(index_column)
    return df


def _slice_track(track: Any, sliced_vals: list[Any]) -> Any:
    """Create a temporary track slice for split annotations."""
    from plotly_complexheatmap.annotations import (
        BoxTrack,
        CategoricalTrack,
        NumericBarTrack,
        NumericScatterTrack,
        StackedBarTrack,
        ViolinTrack,
    )

    if isinstance(track, CategoricalTrack):
        tmp = CategoricalTrack(name=track.name, values=sliced_vals, which=track.which, size=track.size)
        tmp.colors = track.colors
        tmp._categories = track._categories
        tmp._cat_to_int = track._cat_to_int
        return tmp
    if isinstance(track, NumericBarTrack):
        return NumericBarTrack(name=track.name, values=sliced_vals, color=track.color, size=track.size)
    if isinstance(track, NumericScatterTrack):
        return NumericScatterTrack(
            name=track.name,
            values=sliced_vals,
            color=track.color,
            marker_size=track.marker_size,
            size=track.size,
        )
    if isinstance(track, StackedBarTrack):
        return StackedBarTrack(
            name=track.name,
            values=sliced_vals,
            stack_names=track.stack_names,
            colors=track.colors,
            size=track.size,
        )
    if isinstance(track, BoxTrack):
        return BoxTrack(name=track.name, values=sliced_vals, color=track.color, size=track.size)
    if isinstance(track, ViolinTrack):
        return ViolinTrack(name=track.name, values=sliced_vals, color=track.color, size=track.size)
    return None
