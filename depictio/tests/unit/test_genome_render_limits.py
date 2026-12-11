"""Server-side limits of the genome and flow kinds.

- ``region_scope``: a genome region reaches coordinate-bound components only.
- ``_bin_coverage_frame``: a coverage track wider than its pixel budget is
  binned per sample instead of shipping every row.
- ``_sankey_result_from_frame``: the flow aggregates every row, and the step
  pickers are listed from the same frame rather than from a capped fetch.
"""

import polars as pl
import pytest

from depictio.api.v1.celery_tasks import (
    SANKEY_PAD_FRACTION,
    _bin_coverage_frame,
    _sankey_node_positions,
    _sankey_result_from_frame,
)
from depictio.api.v1.region_scope import follows_region, scope_region_filters


def _region_pair(dc_id: str = "dc-cov") -> list[dict]:
    return [
        {
            "index": "nav",
            "value": ["chr2"],
            "source": "genome_selection",
            "metadata": {
                "dc_id": dc_id,
                "column_name": "chrom",
                "interactive_component_type": "MultiSelect",
            },
        },
        {
            "index": "nav::pos",
            "value": [100, 200],
            "source": "genome_selection",
            "metadata": {
                "dc_id": dc_id,
                "column_name": "start",
                "interactive_component_type": "RangeSlider",
            },
        },
    ]


SAMPLE_FILTER = {
    "index": "sidebar-sample",
    "value": ["S1"],
    "metadata": {
        "dc_id": "dc-cov",
        "column_name": "sample",
        "interactive_component_type": "MultiSelect",
    },
}


class TestRegionScope:
    def test_card_drops_the_region_and_keeps_other_filters(self):
        out = scope_region_filters([SAMPLE_FILTER, *_region_pair()], "card", {"index": "c"})
        assert out == [SAMPLE_FILTER]

    def test_card_opting_in_keeps_the_region(self):
        filters = [SAMPLE_FILTER, *_region_pair()]
        card = {"index": "c", "follow_region_filter": True}
        assert follows_region(card)
        assert scope_region_filters(filters, "card", card) == filters

    def test_figure_without_a_region_column_drops_it(self):
        figure = {"dict_kwargs": {"x": "sample", "y": "depth"}}
        assert scope_region_filters(_region_pair(), "figure", figure) == []

    def test_figure_encoding_the_position_keeps_it(self):
        figure = {"dict_kwargs": {"x": "start", "y": "depth", "color": "sample"}}
        assert scope_region_filters(_region_pair(), "figure", figure) == _region_pair()

    def test_interactive_options_ignore_the_region(self):
        # The funnel narrows a sidebar selector under every other filter; a
        # contig picker must not collapse to the navigator's contig.
        contig_picker = {"index": "f", "component_type": "interactive"}
        out = scope_region_filters([SAMPLE_FILTER, *_region_pair()], "interactive", contig_picker)
        assert out == [SAMPLE_FILTER]
        opted_in = {**contig_picker, "follow_region_filter": True}
        assert scope_region_filters(_region_pair(), "interactive", opted_in) == _region_pair()

    def test_other_types_are_untouched(self):
        filters = _region_pair()
        for kind in ("table", "advanced_viz", "multiqc", "map"):
            assert scope_region_filters(filters, kind, {}) == filters

    def test_no_region_is_a_copy(self):
        filters = [SAMPLE_FILTER]
        out = scope_region_filters(filters, "card")
        assert out == filters and out is not filters


def _coverage(n_per_sample: int, samples=("S1", "S2")) -> pl.DataFrame:
    rows = []
    for s in samples:
        for i in range(n_per_sample):
            rows.append(
                {
                    "chrom": "chr1",
                    "pos": i * 10,
                    "end": i * 10 + 10,
                    "depth": float(i % 7),
                    "sample": s,
                }
            )
    return pl.DataFrame(rows)


class TestCoverageBinning:
    kwargs = dict(
        chromosome_col="chrom",
        position_col="pos",
        value_col="depth",
        end_col="end",
        sample_col="sample",
        category_col=None,
    )

    def test_within_budget_is_untouched(self):
        df = _coverage(100)
        out, width = _bin_coverage_frame(df, max_bins=4000, **self.kwargs)
        assert width is None
        assert out.equals(df)

    def test_wide_track_is_binned_per_sample(self):
        df = _coverage(10_000)
        out, width = _bin_coverage_frame(df, max_bins=1000, **self.kwargs)
        assert width == 100  # 100,000 bp over 1,000 bins
        per_sample = out.group_by("sample").len().get_column("len").to_list()
        assert all(n <= 1000 for n in per_sample)
        assert set(out.get_column("sample").to_list()) == {"S1", "S2"}
        # Bins keep their extent and a mean value.
        first = out.filter(pl.col("sample") == "S1").row(0, named=True)
        assert first["pos"] == 0 and first["end"] == 100
        assert abs(first["depth"] - df.head(10).get_column("depth").mean()) < 1e-9

    def test_zero_budget_disables_binning(self):
        df = _coverage(5000)
        out, width = _bin_coverage_frame(df, max_bins=0, **self.kwargs)
        assert width is None and out.height == df.height


class TestSankeyAggregation:
    def _frame(self) -> pl.DataFrame:
        # 5,652 rows, more than the 5,000-row cap the renderer's option fetch
        # used to apply: the flow and the options must both see every row.
        n = 5652
        return pl.DataFrame(
            {
                "kingdom": ["Bacteria" if i % 3 else "Archaea" for i in range(n)],
                "phylum": [f"P{i % 5}" if i < 5600 else "Rare" for i in range(n)],
            }
        )

    def test_flow_aggregates_every_row(self):
        out = _sankey_result_from_frame(
            self._frame(),
            step_cols=["kingdom", "phylum"],
            value_col=None,
            sort_mode="total_flow",
            min_link_value=0,
            step_filters={},
        )
        assert out["total_flow"] == 5652
        assert out["input_rows"] == 5652
        assert "Rare" in out["step_options"]["phylum"]

    def test_options_ignore_the_step_filters(self):
        out = _sankey_result_from_frame(
            self._frame(),
            step_cols=["kingdom", "phylum"],
            value_col=None,
            sort_mode="total_flow",
            min_link_value=0,
            step_filters={"kingdom": ["Archaea"]},
            option_cols=["kingdom", "phylum"],
        )
        assert out["step_options"]["kingdom"] == ["Archaea", "Bacteria"]
        assert out["row_count"] < out["input_rows"]

    def test_total_flow_order_is_pinned_on_the_canvas(self):
        """Plotly ignores the node array's order: positions carry the sort."""
        out = _sankey_result_from_frame(
            self._frame(),
            step_cols=["kingdom", "phylum"],
            value_col=None,
            sort_mode="total_flow",
            min_link_value=0,
            step_filters={},
        )
        trace = out["figure"]["data"][0]
        assert trace["arrangement"] == "snap"
        node = trace["node"]
        assert len(node["x"]) == len(node["y"]) == out["node_count"]
        assert all(0.001 <= v <= 0.999 for v in node["x"] + node["y"])
        for step_index in (0, 1):
            members = [i for i, n in enumerate(out["nodes"]) if n["step_index"] == step_index]
            # One column per step.
            assert len({node["x"][i] for i in members}) == 1
            # The nodes run top to bottom in sort order (largest first).
            ys = [node["y"][i] for i in members]
            assert ys == sorted(ys)
        assert node["x"][0] < node["x"][-1]
        kingdoms = [n["label"] for n in out["nodes"] if n["step_index"] == 0]
        assert kingdoms == ["Bacteria", "Archaea"]

    @pytest.mark.parametrize("sort_mode", ["total_flow", "alphabetical", "input"])
    def test_a_category_without_flow_has_no_node(self, sort_mode):
        """Plotly drops a node whose links all carry 0, then reads ``node.x`` /
        ``node.y`` by the nodes it kept: left in, it shifted every later pinned
        position by one and ran a column off the plot."""
        df = pl.DataFrame(
            {
                "continent": ["Europe", "Asia", "Unknown", "Europe", "Asia"],
                "scheme": ["Advanced", "Synergy", "Synergy", "Synergy", "Advanced"],
                "budget": [5.0, 2.0, 0.0, 3.0, 1.0],
            }
        )
        out = _sankey_result_from_frame(
            df,
            step_cols=["continent", "scheme"],
            value_col="budget",
            sort_mode=sort_mode,
            min_link_value=0,
            step_filters={},
        )
        labels = [n["label"] for n in out["nodes"]]
        assert "Unknown" not in labels
        trace = out["figure"]["data"][0]
        assert len(trace["node"]["label"]) == len(trace["node"]["y"]) == out["node_count"] == 4
        assert all(v > 0 for v in trace["link"]["value"])
        assert max(trace["link"]["source"] + trace["link"]["target"]) == 3
        # The step pickers still offer it.
        assert "Unknown" in out["step_options"]["continent"]


def _plotly_boxes(columns, node_value, ys, pad):
    """Plotly's sizing of pinned nodes, then its push-down of overlaps."""
    k = min((1 - pad * (len(c) - 1)) / sum(node_value[i] for i in c) for c in columns)
    boxes = {}
    for c in columns:
        floor = 0.0
        for i in sorted(c, key=lambda i: ys[i]):
            h = node_value[i] * k
            top = max(ys[i] - h / 2, floor)
            boxes[i] = (top, top + h)
            floor = top + h + pad
    return boxes


class TestSankeyNodeFit:
    """Six continents into four types: with the renderer's pad at 26px the
    bottom continents of the old stack were pushed below a 420px tile."""

    CONTINENTS = [120, 90, 60, 45, 25, 10]
    SHARE = [0.4, 0.3, 0.2, 0.1]

    def _flow(self):
        rows = [{"step_index": 0}] * 6 + [{"step_index": 1}] * 4
        sources, targets, values = [], [], []
        for c, total in enumerate(self.CONTINENTS):
            for t, share in enumerate(self.SHARE):
                sources.append(c)
                targets.append(6 + t)
                values.append(total * share)
        return rows, sources, targets, values

    @pytest.mark.parametrize("pad", [SANKEY_PAD_FRACTION, 14 / 400, 26 / 376, 30 / 300])
    def test_every_node_stays_on_the_plot(self, pad):
        rows, sources, targets, values = self._flow()
        xs, ys = _sankey_node_positions(rows, 2, sources, targets, values, pad)
        node_value = self.CONTINENTS + [sum(self.CONTINENTS) * s for s in self.SHARE]
        boxes = _plotly_boxes([list(range(6)), list(range(6, 10))], node_value, ys, pad)
        for top, bottom in boxes.values():
            assert top >= -1e-9
            assert bottom <= 1 + 1e-9
        # The busiest column runs top to bottom, one pad between its nodes.
        assert boxes[0][0] == pytest.approx(0, abs=1e-9)
        assert boxes[5][1] == pytest.approx(1, abs=1e-9)
        assert boxes[1][0] - boxes[0][1] == pytest.approx(pad)
        assert xs[:6] == [0.001] * 6 and xs[6:] == [0.999] * 4

    def test_the_old_fixed_gap_overflowed(self):
        """The regression this guards: a 0.02 gap left a 26px pad on a 376px
        plot pushing the last continent below the bottom edge."""
        rows, sources, targets, values = self._flow()
        node_value = self.CONTINENTS + [sum(self.CONTINENTS) * s for s in self.SHARE]
        total = sum(self.CONTINENTS)
        room = 1 - 0.02 * 5
        old, cursor = [], 0.0
        for v in self.CONTINENTS:
            share = v / total * room
            old.append(0.001 + 0.998 * (cursor + share / 2))
            cursor += share + 0.02
        _, ys = _sankey_node_positions(rows, 2, sources, targets, values, 26 / 376)
        ys = old + ys[6:]
        boxes = _plotly_boxes([list(range(6)), list(range(6, 10))], node_value, ys, 26 / 376)
        assert boxes[5][1] > 1.05
