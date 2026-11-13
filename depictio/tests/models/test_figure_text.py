"""The text an AI writes for a figure or a card carries no number from the data."""

from __future__ import annotations

import pytest

from depictio.models.dashboard_rules.figure_text import (
    CARD_TITLE_MAX,
    card_title_problem,
    text_problem,
)


@pytest.mark.parametrize(
    "text",
    [
        "Variants per sample",
        "Top 20 genes by mutation count",
        "Coverage of chrX",
        "chr7 amplification",
        "MSI and TMB per sample",
        "Mappability on T2T",
        "Alignment against GRCh38",
        "COSMIC SBS signatures",
        "SBS96 spectrum per sample",
        "TP53 and BRCA1 status",
        "N50 per assembly",
        "log2 fold change",
        "Per-sample reads",
    ],
)
def test_names_with_digits_pass(text):
    assert text_problem(text, "title") is None


@pytest.mark.parametrize(
    "text",
    ["Variants in 42 samples", "Share above 30x", "Sample12 depth", "95% of reads", "2024 run"],
)
def test_a_number_from_the_data_is_refused_with_the_number_named(text):
    problem = text_problem(text, "title")
    assert problem and "title" in problem and "number" in problem


@pytest.mark.parametrize(
    "text",
    [f"Reads {chr(0x2013)} per sample", f"Reads {chr(0x2014)} per sample", "A - B", "A -- B"],
)
def test_a_dash_is_refused(text):
    assert "dash" in (text_problem(text) or "")


def test_a_card_title_is_short_and_plain():
    assert card_title_problem("Driver genes") is None
    assert card_title_problem("x" * (CARD_TITLE_MAX + 1))
    assert card_title_problem("   ")
    assert card_title_problem(None)
    assert "card title" in (card_title_problem("12 drivers") or "")
