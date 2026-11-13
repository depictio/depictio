"""The MultiQC tab shows the headline plot of each module open, the rest folded."""

from __future__ import annotations

from depictio.models.dashboard_rules.multiqc_curation import MORE, OVERVIEW, Plot, curate

RANK = {"qc": 0, "alignment": 1, "quantification": 2}


def _curate(plots, **kw):
    return curate(plots, stage_rank=lambda s: RANK.get(s, 9), stage_label=str.title, **kw)


def _report():
    plots = [
        Plot("fastqc_raw", name, "qc")
        for name in ("Sequence Counts", "Sequence Quality Histograms", "Per Base N Content")
    ]
    plots += [
        Plot("fastqc_trimmed", name, "qc")
        for name in ("Sequence Counts", "Sequence Quality Histograms", "Status Checks")
    ]
    plots += [
        Plot("star", "Summary Statistics", "alignment"),
        Plot("star", "Alignment Scores", "alignment"),
    ]
    plots += [Plot("salmon", "Fragment length", "quantification")]
    return plots


def test_each_module_leads_with_its_first_plot_in_the_overview():
    placed = _curate(_report())
    overview = [(p.plot.module, p.plot.plot) for p in placed if p.section == OVERVIEW]
    assert overview == [
        ("fastqc_raw", "Sequence Counts"),
        ("fastqc_trimmed", "Sequence Quality Histograms"),
        ("star", "Summary Statistics"),
        ("salmon", "Fragment length"),
    ]


def test_minor_plots_and_a_second_run_of_the_same_plot_are_folded():
    placed = _curate(_report())
    folded = {(p.plot.module, p.plot.plot) for p in placed if p.section == MORE}
    assert ("fastqc_raw", "Per Base N Content") in folded
    assert ("star", "Alignment Scores") in folded
    assert ("fastqc_trimmed", "Sequence Counts") in folded
    # Every plot is placed once.
    assert len(placed) == len(_report())


def test_no_more_than_the_cap_is_open():
    plots = [Plot(f"m{i}", f"p{j}", "qc") for i in range(10) for j in range(4)]
    placed = _curate(plots, max_open=16)
    assert sum(1 for p in placed if p.section != MORE) == 16
    assert [p.section for p in placed][-1] == MORE


def test_every_module_keeps_one_plot_open_past_the_overview():
    plots = [
        Plot(f"m{i}", f"p{j}", "qc" if i < 11 else "alignment") for i in range(13) for j in range(3)
    ]
    placed = _curate(plots)
    open_modules = {p.plot.module for p in placed if p.section != MORE}
    assert open_modules == {f"m{i}" for i in range(13)}
    assert sum(1 for p in placed if p.section == OVERVIEW) == 10
