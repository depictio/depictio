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
    is_large_run,
    plan_limits,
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


# ---------------------------------------------------------------------------
# Limits by the size of the run
# ---------------------------------------------------------------------------


def big_request(n: int = 30) -> TabPlanRequest:
    return TabPlanRequest(collections=[collection(f"c{i}") for i in range(n)])


def big_plan(request: TabPlanRequest, per_group: list[int]) -> TabPlan:
    """A plan over every collection of ``request``: Data & QC, then groups of the given sizes."""
    tags = [c.tag for c in request.collections]
    tabs = [tab("Sequencing QC", [tags[0]], group="Data & QC", icon="mdi:quality-high")]
    rest = tags[1:]
    n_tabs = sum(per_group)
    chunk = [rest[i::n_tabs] for i in range(n_tabs)]
    k = 0
    for g, size in enumerate(per_group):
        for _ in range(size):
            tabs.append(tab(f"Question {chr(65 + k)}", chunk[k], group=f"Group {chr(65 + g)}"))
            k += 1
    return TabPlan(tabs=tabs)


def test_a_small_run_keeps_the_small_limits():
    limits = plan_limits(REQUEST.collections)
    assert (limits.max_tabs, limits.max_analysis_groups, limits.max_tabs_per_group) == (12, 2, 5)


def test_a_run_is_large_above_20_collections_or_60_figures():
    assert not is_large_run([collection(f"c{i}") for i in range(20)])
    assert is_large_run([collection(f"c{i}") for i in range(21)])
    assert not is_large_run([collection(f"c{i}", figures=0) for i in range(40)])
    assert not is_large_run([collection(f"c{i}", figures=6) for i in range(10)])
    assert is_large_run([collection(f"c{i}", figures=7) for i in range(10)])


def test_a_large_run_allows_three_groups_of_six():
    request = big_request()
    assert plan_limits(request.collections).max_tabs_per_group == 6
    plan = big_plan(request, [6, 6, 4])
    assert check_plan(plan, request) == []


def test_a_large_run_still_refuses_four_groups_and_seven_tabs_a_group():
    request = big_request()
    four = " | ".join(check_plan(big_plan(request, [3, 3, 3, 3]), request))
    assert "4 analysis groups" in four and "at most 3" in four
    seven = " | ".join(check_plan(big_plan(request, [7, 3]), request))
    assert "has 7 tabs, at most 6" in seven


def test_a_large_run_is_capped_at_twenty_tabs():
    request = big_request(80)
    plan = big_plan(request, [6, 6, 6])
    qc = [plan.tabs[0].model_copy(update={"title": f"Quality {i}"}) for i in range(2)]
    plan = TabPlan(tabs=[*qc, *plan.tabs])
    # 2 + 19 = 21 tabs; the QC copies duplicate collections, so only the count matters
    errors = " | ".join(check_plan(plan, request))
    assert "plan 2 to 20 tabs, not 21" in errors


def test_a_small_run_refuses_a_third_group_and_a_sixth_tab():
    request = TabPlanRequest(collections=[collection(f"c{i}") for i in range(20)])
    three = " | ".join(check_plan(big_plan(request, [2, 2, 2]), request))
    assert "3 analysis groups" in three and "at most 2" in three
    six = " | ".join(check_plan(big_plan(request, [6, 2]), request))
    assert "has 6 tabs, at most 5" in six
