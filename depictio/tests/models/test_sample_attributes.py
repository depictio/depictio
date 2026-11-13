"""Which attribute of a run's samples colours its charts."""

from __future__ import annotations

from depictio.models.dashboard_rules.sample_attributes import pick_attribute

SAMPLES = [f"S{i}" for i in range(12)]


def col(*values: str | None) -> dict[str, str | None]:
    return dict(zip(SAMPLES, values))


def test_a_name_that_says_group_beats_a_more_complete_categorical_column():
    columns = {
        "habitat": col(*["a", "b", "c"] * 4),
        "condition": col(*["ctrl", "treated"] * 5, None, None),
    }
    choice = pick_attribute(columns, SAMPLES)
    assert choice is not None and choice.column == "condition" and choice.named_group
    assert "name says it groups samples" in choice.reason(len(SAMPLES))


def test_without_a_group_word_the_most_complete_categorical_column_wins():
    columns = {
        "tissue": col(*["liver", "gut"] * 5, None, None),  # 10 of 12
        "habitat": col(*["a", "b", "c", "d"] * 3),  # 12 of 12
    }
    choice = pick_attribute(columns, SAMPLES)
    assert choice is not None and choice.column == "habitat" and not choice.named_group
    assert choice.n_values == 4 and choice.coverage == 1.0
    assert "most complete categorical column" in choice.reason(len(SAMPLES))


def test_what_cannot_colour_is_never_chosen():
    columns = {
        "name": col(*SAMPLES),  # one value per sample
        "single": col(*["x"] * 12),  # one value in all
        "wide": col(*[f"v{i % 11}" for i in range(12)]),  # 11 hues
        "replicate": col(*["1", "2"] * 6),  # a counter of the run
        "reads": col(*[f"run/{i % 3}.fastq.gz" for i in range(12)]),  # a path
        "partial": col(*["a", "b", None, None, None, None, None, None, None, None, None, None]),
    }
    assert pick_attribute(columns, SAMPLES) is None


def test_a_column_of_other_samples_only_is_ignored():
    stranger = {"ghost": "x"} | {"other": "y"}
    assert pick_attribute({"group": stranger}, SAMPLES) is None


def test_group_words_rank_in_their_order_and_ties_keep_the_sheet_order():
    columns = {
        "status": col(*["a", "b"] * 6),
        "group": col(*["a", "b"] * 6),
    }
    assert pick_attribute(columns, SAMPLES).column == "group"
    plain = {"x1": col(*["a", "b"] * 6), "x2": col(*["c", "d"] * 6)}
    assert pick_attribute(plain, SAMPLES).column == "x1"
