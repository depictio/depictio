"""A revised tile's 'before' copy: the final tile with only the revision undone."""

from depictio.cli.cli.utils.compose_trace import first_changes, revert_revision
from depictio.models.dashboard_rules.figure_design import figure_code

CHANGES = {
    "title": {"before": "Somatic small variants", "after": "Allele fraction by tier"},
    "color": {"before": "variant_type", "after": "tier"},
}


def _code_figure(kw: dict) -> dict:
    return {
        "component_type": "figure",
        "title": "Allele fraction by tier",
        "visu_type": "histogram",
        "mode": "code",
        "dict_kwargs": kw,
        "code_content": figure_code("histogram", kw, [], "header"),
    }


def test_code_figure_gets_its_colour_back_in_the_code() -> None:
    live = _code_figure({"x": "purple_af", "color": "tier"})
    before = revert_revision(live, CHANGES)
    assert before is not None
    assert before["title"] == "Somatic small variants"
    assert before["dict_kwargs"] == {"x": "purple_af", "color": "variant_type"}
    assert "'color': 'variant_type'" in before["code_content"]
    assert "'tier'" not in before["code_content"]
    assert live["dict_kwargs"]["color"] == "tier"  # the live tile is untouched


def test_colour_added_by_the_revision_goes_away() -> None:
    live = {"component_type": "figure", "dict_kwargs": {"x": "a", "color": "b"}, "title": "t"}
    before = revert_revision(live, {"color": {"before": None, "after": "b"}})
    assert before is not None and "color" not in before["dict_kwargs"]


def test_advanced_viz_config_is_put_back() -> None:
    live = {"component_type": "advanced_viz", "config": {"color_col": "tier", "p_threshold": 0.01}}
    before = revert_revision(
        live,
        {
            "color_col": {"before": None, "after": "tier"},
            "p_threshold": {"before": 0.05, "after": 0.01},
            "marks": {"before": [], "after": ["0.01"]},
        },
    )
    assert before is not None and before["config"] == {"p_threshold": 0.05}


def test_a_line_drawn_into_a_figure_cannot_be_undone() -> None:
    live = _code_figure({"x": "a"})
    assert revert_revision(live, {"marks": {"before": [], "after": ["5"]}}) is None


def test_hand_written_code_is_not_rewritten() -> None:
    live = {**_code_figure({"x": "a", "color": "b"}), "code_content": "fig = px.histogram(df)"}
    assert revert_revision(live, {"color": {"before": "c", "after": "b"}}) is None


def test_first_changes_keep_the_first_value() -> None:
    rows = [
        {"tag": "t", "changes": {"color": {"before": "a", "after": "b"}}},
        {"tag": "t", "changes": {"color": {"before": "b", "after": "c"}, "title": {"before": "x"}}},
        {"tag": "u", "changes": {"color": {"before": "z"}}},
    ]
    assert first_changes(rows, "t") == {
        "color": {"before": "a", "after": "b"},
        "title": {"before": "x"},
    }
