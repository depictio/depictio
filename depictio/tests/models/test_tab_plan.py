"""Tab plan rules: what ``check_plan`` accepts and what ``apply_placements`` moves."""

from __future__ import annotations

import pytest

from depictio.models.dashboard_rules.tab_plan import (
    PlanAmbiguity,
    PlanCollection,
    PlannedTab,
    StageTab,
    TabPlan,
    TabPlanRequest,
    apply_placements,
    check_plan,
    plan_summary,
)


def collection(tag: str, figures: int = 2) -> PlanCollection:
    return PlanCollection(
        tag=tag, tool="tool", stage="other", figures=[f"fig {i} (bar)" for i in range(figures)]
    )


def tab(title: str, tags: list[str], group: str = "Genome", **changes) -> PlannedTab:
    fields = {
        "title": title,
        "question": f"What does {title.lower()} show?",
        "icon": "mdi:dna",
        "group": group,
        "collections": tags,
    }
    return PlannedTab(**{**fields, **changes})


REQUEST = TabPlanRequest(
    collections=[collection(t) for t in ("fastqc", "purple", "linx", "sage")],
    stage_layout=[StageTab(title="Variants", collections=["purple", "linx", "sage"])],
)


def valid() -> TabPlan:
    return TabPlan(
        tabs=[
            tab("Sequencing QC", ["fastqc"], group="Data & QC", icon="mdi:quality-high"),
            tab("Copy number", ["purple"]),
            tab("Structural variants", ["linx"]),
            tab("Small variants", ["sage"], group="Variants"),
        ]
    )


def errors_of(plan: TabPlan) -> str:
    return " | ".join(check_plan(plan, REQUEST))


def test_a_valid_plan_has_no_errors():
    assert check_plan(valid(), REQUEST) == []


def test_a_stage_word_title_is_refused():
    plan = valid()
    plan.tabs[1].title = "Variants"
    assert "names a pipeline stage" in errors_of(plan)


def test_a_collection_placed_twice_is_refused():
    plan = valid()
    plan.tabs[2].collections.append("purple")
    assert "'purple' is placed in both" in errors_of(plan)


def test_a_missing_collection_is_refused():
    plan = valid()
    plan.tabs[3].collections = []
    plan.tabs.pop(3)
    assert "not placed: sage" in errors_of(plan)


def test_an_unknown_collection_is_refused():
    plan = valid()
    plan.tabs[1].collections.append("ghost")
    assert "'ghost' is not a collection" in errors_of(plan)


def test_an_unknown_icon_is_refused():
    plan = valid()
    plan.tabs[1].icon = "mdi:not-an-icon"
    assert "icon 'mdi:not-an-icon' is not in the list" in errors_of(plan)


def test_a_one_figure_tab_is_refused():
    request = TabPlanRequest(
        collections=[collection("fastqc"), collection("purple"), collection("linx", figures=1)]
    )
    plan = TabPlan(
        tabs=[
            tab("Sequencing QC", ["fastqc"], group="Data & QC"),
            tab("Copy number", ["purple"]),
            tab("Structural variants", ["linx"]),
        ]
    )
    assert any("draws 1 figure(s), at least 2" in e for e in check_plan(plan, request))


def test_a_tab_without_figures_is_refused():
    request = TabPlanRequest(
        collections=[collection("fastqc"), collection("purple"), collection("linx", figures=0)]
    )
    plan = TabPlan(
        tabs=[
            tab("Sequencing QC", ["fastqc"], group="Data & QC"),
            tab("Copy number", ["purple"]),
            tab("Structural variants", ["linx"]),
        ]
    )
    assert any("draws 0 figure(s)" in e for e in check_plan(plan, request))


def test_a_question_must_end_with_a_mark_and_stay_short():
    plan = valid()
    plan.tabs[1].question = "This is a statement"
    plan.tabs[2].question = " ".join(["word"] * 13) + "?"
    out = errors_of(plan)
    assert "must end with '?'" in out and "at most 12" in out


def test_a_long_title_and_a_dash_are_refused():
    plan = valid()
    plan.tabs[1].title = "A very long tab title indeed"
    plan.tabs[2].question = "What is this \u2014 really?"
    out = errors_of(plan)
    assert "too long" in out and "no em or en dashes" in out


def test_titles_are_unique():
    plan = valid()
    plan.tabs[2].title = "copy number"
    assert "appears twice" in errors_of(plan)


def test_data_and_qc_after_an_analysis_tab_is_refused():
    plan = valid()
    plan.tabs[1], plan.tabs[0] = plan.tabs[0], plan.tabs[1]
    assert "'Data & QC' tabs come first" in errors_of(plan)


def test_three_analysis_groups_are_refused():
    plan = valid()
    plan.tabs[1].group, plan.tabs[2].group, plan.tabs[3].group = "Genome", "Variants", "Immune"
    assert "3 analysis groups" in errors_of(plan)


def test_a_group_of_six_tabs_is_refused():
    tags = [f"c{i}" for i in range(6)]
    request = TabPlanRequest(collections=[collection(t) for t in ["qc", *tags]])
    plan = TabPlan(
        tabs=[
            tab("Sequencing QC", ["qc"], group="Data & QC"),
            *(tab(f"Topic {chr(65 + i)}", [t]) for i, t in enumerate(tags)),
        ]
    )
    assert any("has 6 tabs, at most 5" in e for e in check_plan(plan, request))


def test_a_split_group_is_refused():
    plan = valid()
    plan.tabs[2].group = "Variants"
    plan.tabs[3].group = "Genome"
    assert "is split" in errors_of(plan)


def test_a_long_group_name_is_refused():
    plan = valid()
    plan.tabs[3].group = "Small variant calls"
    assert "longer than 2 words" in errors_of(plan)


def test_a_plan_of_only_qc_is_refused():
    plan = TabPlan(
        tabs=[
            tab("Sequencing QC", ["fastqc", "purple"], group="Data & QC"),
            tab("Library QC", ["linx", "sage"], group="Data & QC"),
        ]
    )
    assert "every tab is in 'Data & QC'" in errors_of(plan)


def test_ambiguity_options_must_be_tabs_including_the_collections_own():
    plan = valid()
    plan.ambiguous = [PlanAmbiguity(collection="purple", options=["Copy number", "Nowhere"])]
    assert "name two or more of the plan's tab titles" in errors_of(plan)
    plan.ambiguous = [
        PlanAmbiguity(collection="purple", options=["Structural variants", "Small variants"])
    ]
    assert "must include the tab it is placed in" in errors_of(plan)
    plan.ambiguous = [PlanAmbiguity(collection="ghost", options=["Copy number", "Drivers"])]
    assert "'ghost' is not a collection" in errors_of(plan)


def test_a_valid_ambiguity_passes():
    plan = valid()
    plan.ambiguous = [
        PlanAmbiguity(collection="purple", options=["Copy number", "Structural variants"])
    ]
    assert check_plan(plan, REQUEST) == []


def test_too_few_tabs_are_refused():
    plan = TabPlan(tabs=[tab("Copy number", ["fastqc", "purple", "linx", "sage"])])
    assert "plan 2 to 12 tabs" in errors_of(plan)


def test_apply_placements_moves_a_collection_and_clears_ambiguities():
    plan = valid()
    plan.tabs[1].collections.append("sage")
    plan.tabs[3].collections = ["linx"]
    plan.tabs[2].collections = ["extra"]
    moved = apply_placements(plan, {"sage": "Small variants"})
    assert "sage" not in moved.tabs[1].collections
    assert "sage" in moved.tabs[3].collections
    assert moved.ambiguous == []
    # the input is untouched
    assert "sage" in plan.tabs[1].collections


def test_apply_placements_keeps_a_tab_from_emptying_and_skips_unknown_titles():
    plan = valid()
    same = apply_placements(plan, {"purple": "Structural variants", "linx": "Nowhere"})
    assert same.tabs[1].collections == ["purple"]
    assert same.tabs[2].collections == ["linx"]


def test_plan_summary_lists_each_tab():
    text = plan_summary(valid().tabs)
    assert text.splitlines()[1].startswith("- Copy number: ")
    assert "[purple]" in text


@pytest.mark.parametrize("title", ["Other results", "MultiQC", "other data"])
def test_other_stage_words_are_refused(title):
    plan = valid()
    plan.tabs[1].title = title
    assert "names a pipeline stage" in errors_of(plan)
