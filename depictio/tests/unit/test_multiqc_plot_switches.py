"""A MultiQC figure says which view switches its plot config declares (#1501).

The viewer draws Counts/Percentages and Log10 toggles only from this stamp, in
``layout.meta``, written by ``build_multiqc_figure`` from the plot's own config.
"""

import pytest

multiqc = pytest.importorskip("multiqc")

from multiqc.plots import bargraph, linegraph  # noqa: E402

from depictio.cli.cli.utils.multiqc_figures import (  # noqa: E402
    SWITCHES_META_KEY,
    build_multiqc_figure,
)


@pytest.fixture(autouse=True)
def _fresh_report():
    multiqc.reset()
    yield
    multiqc.reset()


def _switches(fig):
    meta = fig.layout.meta
    return (meta or {}).get(SWITCHES_META_KEY)


def test_bar_plot_declares_counts_percent_switch(monkeypatch):
    plot = bargraph.plot(
        {"s1": {"a": 1, "b": 3}, "s2": {"a": 2, "b": 2}},
        pconfig={"id": "bar1", "title": "t", "cpswitch": True, "cpswitch_c_active": False},
    )
    monkeypatch.setattr(multiqc, "get_plot", lambda m, p: plot)
    fig = build_multiqc_figure("mod", "bar1")
    sw = _switches(fig)
    assert sw["cp"] is True
    assert sw["pct_active"] is True
    assert sw["log"] is False
    assert sw["axes"] == ["xaxis"]


def test_line_plot_declares_log_switch_only(monkeypatch):
    plot = linegraph.plot(
        {"s1": {1: 1, 2: 10}, "s2": {1: 2, 2: 20}},
        pconfig={"id": "line1", "title": "t", "logswitch": True, "logswitch_active": True},
    )
    monkeypatch.setattr(multiqc, "get_plot", lambda m, p: plot)
    sw = _switches(build_multiqc_figure("mod", "line1"))
    assert sw["cp"] is False
    assert sw["log"] is True
    assert sw["log_active"] is True
    assert sw["axes"] == ["yaxis"]


def test_bar_plot_without_cpswitch_has_no_stamp(monkeypatch):
    plot = bargraph.plot(
        {"s1": {"a": 1, "b": 3}},
        pconfig={"id": "bar2", "title": "t", "cpswitch": False},
    )
    monkeypatch.setattr(multiqc, "get_plot", lambda m, p: plot)
    assert _switches(build_multiqc_figure("mod", "bar2")) is None
