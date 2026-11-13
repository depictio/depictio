"""Figure design: the LLM proposes, the rules validate, Jev arbitrates (all fakes, no network)."""

from __future__ import annotations

import json

import pytest

from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.ai_endpoints import decide, figure_designer, llm_client
from depictio.api.v1.endpoints.ai_endpoints.schemas import DesignFiguresRequest

DESEQ2 = {
    "tag": "deseq2",
    "workflow_tag": "nf-core/rnaseq",
    "tool": "DESeq2",
    "description": "Differential expression, one row per gene",
    "n_rows": 5000,
    "sample_column": None,
    "group_column": None,
    "columns": {
        "gene_id": {"dtype": "String", "n_unique": 5000, "n_null": 0, "examples": ["g1", "g2"]},
        "log2FoldChange": {
            "dtype": "Float64",
            "n_unique": 4900,
            "n_null": 0,
            "min": -6.1,
            "max": 7.2,
            "median": 0.01,
        },
        "padj": {
            "dtype": "Float64",
            "n_unique": 4000,
            "n_null": 20,
            "min": 0.0,
            "max": 1.0,
            "median": 0.4,
        },
    },
    "suggested_kinds": [
        {
            "viz_kind": "volcano",
            "score": 0.9,
            "role_candidates": {
                "feature_id": ["gene_id"],
                "effect_size": ["log2FoldChange"],
                "significance": ["padj"],
            },
        }
    ],
}

VOLCANO = {
    "viz_kind": "volcano",
    "title": "Which genes change between conditions?",
    "data_collection_tag": "deseq2",
    "config": {
        "viz_kind": "volcano",
        "feature_id_col": "gene_id",
        "effect_size_col": "log2FoldChange",
        "significance_col": "padj",
    },
    "form": "differential",
    "interest": "Shows which genes change most and how reliably.",
    "annotations": [],
}

CATALOG_BAR = {
    "tag": "deseq2-bar",
    "title": "Top genes",
    "component_type": "figure",
    "kind": "bar",
    "form": "differential",
    "collection": "deseq2",
}

REQUEST = {
    "run": {"title": "rnaseq run", "pipeline": "nf-core/rnaseq", "version": "3.14"},
    "max_per_tab": 3,
    "tabs": [
        {
            "tab": "Differential expression",
            "stage": "differential",
            "question": "Which genes change between the conditions?",
            "tools": ["DESeq2"],
            "collections": [DESEQ2],
            "catalog": [CATALOG_BAR],
        }
    ],
}


class FakeLLM:
    """Answers each call with the next payload (the last one repeats); keeps the prompts."""

    def __init__(self, *payloads):
        self.payloads, self.calls = list(payloads), []

    def __call__(self, messages, model):
        self.calls.append(messages)
        payload = self.payloads[min(len(self.calls), len(self.payloads)) - 1]
        usage = llm_client.CompletionUsage(10, 10, 20, 0.001)
        return llm_client.Completion(content=json.dumps(payload), usage=usage, cached=False)


def proposals(*items):
    return {"proposals": list(items)}


def with_(base, **changes):
    return {**base, **changes}


def run(fake, request=None):
    return figure_designer.design_figures(request or REQUEST, complete=fake)


@pytest.fixture(autouse=True)
def jev_off(monkeypatch):
    monkeypatch.setattr(settings.ai, "jev_enabled", False)


def test_a_valid_volcano_is_kept_with_a_validated_component():
    out = run(FakeLLM(proposals(VOLCANO)))
    (tab,) = out.tabs
    (proposal,) = tab["proposals"]
    component = proposal["component"]
    assert component["component_type"] == "advanced_viz"
    assert component["tag"] == "ai-differential-expression-volcano-1"
    assert component["workflow_tag"] == "nf-core/rnaseq"
    assert component["data_collection_tag"] == "deseq2"
    assert component["viz_kind"] == "volcano" and component["config"]["viz_kind"] == "volcano"
    assert component["config"]["effect_size_col"] == "log2FoldChange"
    assert proposal["form"] == "differential" and proposal["decided_by"] == "llm"
    assert proposal["confidence"] is None
    assert tab["rejected"] == []
    # The proposal and the catalog bar answer one form: both are listed, the LLM's first.
    assert tab["preferred"] == [component["tag"], "deseq2-bar"]
    assert out.cost_usd == pytest.approx(0.001)


def test_the_prompt_carries_the_question_the_columns_and_the_schema():
    fake = FakeLLM(proposals(VOLCANO))
    run(fake)
    system, user = (m["content"] for m in fake.calls[0])
    assert "at most 3" in system and "Never invent a cut-off" in system
    assert "Which genes change between the conditions?" in user
    assert "log2FoldChange (Float64" in user and "Top genes (bar" in user
    assert "### volcano" in user and "effect_size_col" in user


def test_a_proposal_binding_a_missing_column_is_rejected_and_the_llm_is_asked_once_more():
    bad = with_(VOLCANO, config={**VOLCANO["config"], "effect_size_col": "lfc"})
    fake = FakeLLM(proposals(bad), proposals(VOLCANO))
    out = run(fake)
    assert len(fake.calls) == 2
    retry = fake.calls[1][-1]["content"]
    assert "lfc" in retry and "refused" in retry
    (tab,) = out.tabs
    assert len(tab["proposals"]) == 1 and tab["rejected"] == []
    first, second = out.step.calls
    assert first.outcome == "rejected" and "lfc" in first.reason and first.components == []
    assert second.outcome == "kept" and second.components == [
        tab["proposals"][0]["component"]["tag"]
    ]


def test_a_proposal_that_keeps_failing_is_rejected_with_its_reason():
    bad = with_(VOLCANO, config={**VOLCANO["config"], "significance_col": "q_value"})
    fake = FakeLLM(proposals(bad))
    out = run(fake)
    assert len(fake.calls) == 2  # asked once more, not more
    (tab,) = out.tabs
    assert tab["proposals"] == []
    (rejected,) = tab["rejected"]
    assert rejected["title"] == VOLCANO["title"] and "q_value" in rejected["reason"]
    assert tab["preferred"] == ["deseq2-bar"]
    step = out.step
    assert step.status == "warn"
    assert not next(c for c in step.checks if c.name == "every proposal fits its schema").passed
    assert step.outputs == {"proposed": 1, "kept": 0, "rejected": 1}


def test_a_column_of_the_wrong_dtype_is_rejected():
    bad = with_(VOLCANO, config={**VOLCANO["config"], "effect_size_col": "gene_id"})
    out = run(FakeLLM(proposals(bad)))
    (rejected,) = out.tabs[0]["rejected"]
    assert "effect_size" in rejected["reason"] and "gene_id" in rejected["reason"]


def test_an_unknown_kind_or_collection_is_rejected():
    kind = with_(VOLCANO, viz_kind="piechart")
    elsewhere = with_(VOLCANO, data_collection_tag="nowhere")
    out = run(FakeLLM(proposals(kind, elsewhere)))
    reasons = " | ".join(r["reason"] for r in out.tabs[0]["rejected"])
    assert "unknown viz_kind 'piechart'" in reasons and "nowhere" in reasons


def test_an_annotation_without_a_source_is_dropped():
    marked = with_(
        VOLCANO,
        annotations=[
            {"kind": "line", "value": "padj = 0.05", "source": "DESeq2 default alpha"},
            {"kind": "line", "value": "log2FC = 1", "source": ""},
            {"kind": "band", "value": "middle 50%", "source": "  "},
        ],
    )
    out = run(FakeLLM(proposals(marked)))
    (proposal,) = out.tabs[0]["proposals"]
    assert proposal["annotations"] == [
        {"kind": "line", "value": "padj = 0.05", "source": "DESeq2 default alpha"}
    ]
    check = next(c for c in out.step.checks if c.name == "every mark has a source")
    assert not check.passed and "2 mark" in check.detail


def test_a_cutoff_in_the_config_needs_a_sourced_annotation():
    drawn = with_(
        VOLCANO,
        config={**VOLCANO["config"], "significance_threshold": 0.01},
        annotations=[{"kind": "line", "value": "padj = 0.01", "source": ""}],
    )
    out = run(FakeLLM(proposals(drawn)))
    (rejected,) = out.tabs[0]["rejected"]
    assert "significance_threshold" in rejected["reason"] and "source" in rejected["reason"]
    sourced = with_(drawn, annotations=[{"kind": "line", "value": "padj = 0.01", "source": "data"}])
    (proposal,) = run(FakeLLM(proposals(sourced))).tabs[0]["proposals"]
    assert proposal["annotations"][0]["source"] == "data"


def test_no_more_than_max_per_tab_are_kept_and_a_duplicate_is_set_aside():
    request = {**REQUEST, "max_per_tab": 1}
    other = with_(VOLCANO, title="Same again?")
    out = run(FakeLLM(proposals(VOLCANO, other)), request)
    (tab,) = out.tabs
    assert len(tab["proposals"]) == 1
    assert "the same figure" in tab["rejected"][0]["reason"]
    # Set aside for being a duplicate is not a failure of the proposal's shape.
    assert out.step.status == "ok"


@pytest.fixture
def jev(monkeypatch):
    """Jev answers a pick among figures with ``answer['pick']`` (an option substring) at
    ``answer['confidence']``, and the usefulness of a proposal with ``answer['usefulness']``
    ("keep" or "set aside") at ``answer['usefulness_confidence']``."""
    monkeypatch.setattr(decide, "jev_enabled", lambda: True)
    answer = {
        "pick": "Top genes",
        "confidence": 0.93,
        "usefulness": "keep",
        "usefulness_confidence": 0.93,
    }
    asked = []

    def ask(state, question):
        asked.append((state, question))
        values = [c["value"] for c in question["choices"]]
        if values == ["keep", "set aside"]:
            choice, confidence = answer["usefulness"], answer["usefulness_confidence"]
        else:
            choice = next(v for v in values if answer["pick"] in v)
            confidence = answer["confidence"]
        return {"answers": [{"choice": choice, "confidence": confidence}]}

    monkeypatch.setattr(decide, "_ask_jev", ask)
    answer["asked"] = asked
    return answer


def test_a_sure_jev_pick_goes_first_and_the_proposal_it_picks_is_marked(jev):
    jev["pick"] = "volcano"
    out = run(FakeLLM(proposals(VOLCANO)))
    (proposal,) = out.tabs[0]["proposals"]
    assert proposal["decided_by"] == "jev" and proposal["confidence"] == pytest.approx(0.93)
    assert out.tabs[0]["preferred"][0] == proposal["component"]["tag"]
    state, question = next(a for a in jev["asked"] if a[1]["instructions"].startswith("Which"))
    assert "Which genes change" in state and "deseq2" in state
    assert all("description" in c for c in question["choices"])
    jev_call = next(c for c in out.step.calls if c.role.startswith("differential figure"))
    assert jev_call.components == [proposal["component"]["tag"]]
    assert jev_call.confidence == pytest.approx(0.93)
    decision = next(
        d for d in out.step.decisions if d.by == "jev" and d.options != ["keep", "set aside"]
    )
    assert decision.step == "figure" and decision.subject == proposal["component"]["tag"]


def test_a_sure_jev_pick_of_a_catalog_tile_goes_first(jev):
    jev["pick"] = "Top genes"
    out = run(FakeLLM(proposals(VOLCANO)))
    (proposal,) = out.tabs[0]["proposals"]
    assert out.tabs[0]["preferred"] == ["deseq2-bar", proposal["component"]["tag"]]
    assert proposal["decided_by"] == "llm"
    jev_call = next(c for c in out.step.calls if c.role.startswith("differential figure"))
    assert jev_call.components == ["deseq2-bar"]


def test_an_unsure_jev_leaves_the_llms_order(jev):
    jev["pick"], jev["confidence"] = "Top genes", 0.4
    out = run(FakeLLM(proposals(VOLCANO)))
    (proposal,) = out.tabs[0]["proposals"]
    assert out.tabs[0]["preferred"] == [proposal["component"]["tag"], "deseq2-bar"]
    assert proposal["decided_by"] == "llm" and proposal["confidence"] is None
    jev_call = next(c for c in out.step.calls if c.role.startswith("differential figure"))
    assert jev_call.outcome == "unsure" and jev_call.components == []
    decided = [
        d
        for d in out.step.decisions
        if d.reason.startswith("the decision model") and d.question.startswith("Which")
    ]
    assert [d.by for d in decided] == ["llm"]
    assert "unsure (0.40, below the 0.70 floor)" in decided[0].reason


def test_forms_that_nobody_competes_for_are_not_put_to_jev(jev):
    request = json.loads(json.dumps(REQUEST))
    request["tabs"][0]["catalog"] = []
    out = run(FakeLLM(proposals(VOLCANO)), request)
    assert jev["asked"] == [] and not [c for c in out.step.calls if c.agent == "jev"]
    assert "judged" not in out.step.outputs


def test_the_trace_step_records_the_calls_the_checks_and_the_decisions():
    out = run(FakeLLM(proposals(VOLCANO)))
    step = out.step
    assert step.step == "figure_design" and step.status == "ok"
    assert step.summary == "1 proposed, 1 kept, 0 rejected over 1 tab"
    (call,) = step.calls
    tag = out.tabs[0]["proposals"][0]["component"]["tag"]
    assert call.agent == "llm" and call.role == "figures of Differential expression"
    assert call.components == [tag] and call.outcome == "kept"
    assert call.tokens_in == 10 and call.cost_usd == 0.001
    assert {c.name for c in step.checks} == {
        "every proposal fits its schema",
        "every mark has a source",
        "every agent call answered",
    }
    assert all(c.passed for c in step.checks)
    kept = next(d for d in step.decisions if d.answer == "kept")
    assert kept.step == "figure" and kept.subject == tag and kept.by == "llm"
    dumped = step.model_dump(mode="json", exclude_defaults=True)
    assert dumped["step"] == "figure_design"


def test_a_failed_call_is_traced_and_the_tab_has_no_proposal():
    def broken(messages, model):
        raise RuntimeError("gateway down")

    out = run(broken)
    (tab,) = out.tabs
    assert tab["proposals"] == [] and tab["preferred"] == ["deseq2-bar"]
    assert [c.outcome for c in out.step.calls] == ["failed", "failed"]
    assert not next(c for c in out.step.checks if c.name == "every agent call answered").passed
    assert out.step.status == "warn"


def test_each_tab_gets_its_own_prompt_and_unique_tags():
    request = json.loads(json.dumps(REQUEST))
    request["tabs"].append({**request["tabs"][0], "tab": "Other", "catalog": []})
    out = run(FakeLLM(proposals(VOLCANO)), request)
    tags = [p["component"]["tag"] for t in out.tabs for p in t["proposals"]]
    assert tags == ["ai-differential-expression-volcano-1", "ai-other-volcano-1"]
    assert [c.role for c in out.step.calls] == [
        "figures of Differential expression",
        "figures of Other",
    ]


def test_the_request_model_accepts_the_contract_and_refuses_nonsense():
    parsed = DesignFiguresRequest.model_validate(REQUEST)
    assert parsed.tabs[0].collections[0].columns["padj"].n_null == 20
    assert parsed.model_dump()["tabs"][0]["catalog"][0]["tag"] == "deseq2-bar"
    with pytest.raises(ValueError):
        DesignFiguresRequest.model_validate({"max_per_tab": 0})
    # The dumped model is what the route hands the designer.
    out = figure_designer.design_figures(parsed.model_dump(), complete=FakeLLM(proposals(VOLCANO)))
    assert len(out.tabs[0]["proposals"]) == 1


CATALOG_VOLCANO = {
    "tag": "deseq2-volcano",
    "title": "Volcano",
    "component_type": "advanced_viz",
    "kind": "volcano",
    "form": "differential",
    "collection": "deseq2",
}


def _revising(*entries, key="revise", catalog=None, collection=None):
    request = json.loads(json.dumps(REQUEST))
    request["tabs"][0]["catalog"] = catalog or [CATALOG_BAR, CATALOG_VOLCANO]
    if collection:
        request["tabs"][0]["collections"][0]["columns"].update(collection)
    return run(FakeLLM({"proposals": [], key: list(entries)}), request)


def test_a_source_names_data_a_link_or_a_tools_default():
    sourced = figure_designer._sourced
    assert sourced("data") and sourced("data: cohort median")
    assert sourced("https://bioconductor.org/packages/DESeq2") and sourced(
        "doi:10.1186/s13059-014-0550-8"
    )
    assert sourced("DESeq2 default alpha")
    assert not sourced("common practice") and not sourced("DESeq2") and not sourced("default")


def test_the_prompt_lists_tool_docs_and_the_tiles_mark_fields():
    request = json.loads(json.dumps(REQUEST))
    request["tabs"][0]["collections"][0]["docs_url"] = "https://bioconductor.org/packages/DESeq2"
    request["tabs"][0]["catalog"] = [CATALOG_VOLCANO]
    fake = FakeLLM(proposals())
    run(fake, request)
    prompt = json.dumps(fake.calls[0])
    assert "DESeq2: https://bioconductor.org/packages/DESeq2" in prompt
    assert "[deseq2-volcano]" in prompt and "significance_threshold" in prompt
    assert '\\"revise\\"' in prompt and "Revise the catalog tiles" in prompt


SOURCED = [{"kind": "line", "value": "log2FC = 1", "source": "data: cohort median"}]

#: Columns for the colour tests: a 3-group one, a constant, a one-per-row one, a long one.
COLOUR_COLUMNS = {
    "condition": {"dtype": "String", "n_unique": 3, "n_null": 0, "examples": ["a", "b"]},
    "constant": {"dtype": "String", "n_unique": 1, "n_null": 0},
    "batch_id": {"dtype": "String", "n_unique": 5000, "n_null": 0},
    "lane": {"dtype": "String", "n_unique": 25, "n_null": 0},
}


def test_an_existing_tile_takes_a_sourced_mark():
    out = _revising(
        {
            "tag": "deseq2-volcano",
            "set": {"significance_threshold": 0.1},
            "reason": "The tool's own alpha marks which genes pass.",
            "annotations": [
                {"kind": "threshold", "value": "padj = 0.1", "source": "DESeq2 default alpha"}
            ],
        },
        {
            "tag": "deseq2-bar",
            "axis": "y",
            "at": 1.0,
            "reason": "A fold change of 1 is the usual reading line.",
            "annotations": SOURCED,
        },
    )
    volcano, bar = out.tabs[0]["revised"]
    assert volcano["set"] == {"significance_threshold": 0.1} and volcano["axis"] is None
    assert volcano["reason"].startswith("The tool's own alpha")
    assert bar["axis"] == "y" and bar["at"] == 1.0 and bar["set"] == {}
    answers = [
        d.answer for d in out.step.decisions if d.subject in ("deseq2-volcano", "deseq2-bar")
    ]
    assert answers == ["revised", "revised"]
    assert out.step.outputs["revised"] == {
        "Differential expression": ["deseq2-volcano", "deseq2-bar"]
    }
    assert "annotated" not in out.tabs[0]


def test_the_annotate_key_still_works_as_a_fallback():
    out = _revising(
        {"tag": "deseq2-bar", "axis": "y", "at": 1.0, "annotations": SOURCED},
        key="annotate",
    )
    (bar,) = out.tabs[0]["revised"]
    # No reason given: the marks' own values stand in for one.
    assert bar["tag"] == "deseq2-bar" and "log2FC = 1" in bar["reason"]


def test_a_figure_takes_a_colour_and_a_title():
    out = _revising(
        {
            "tag": "deseq2-bar",
            "color": "condition",
            "title": "Top genes by condition",
            "reason": "Splitting by condition shows which arm drives each gene.",
        },
        collection=COLOUR_COLUMNS,
    )
    (bar,) = out.tabs[0]["revised"]
    assert bar["color"] == "condition" and bar["title"] == "Top genes by condition"
    assert bar["axis"] is None and bar["annotations"] == []
    decision = next(d for d in out.step.decisions if d.answer == "revised")
    assert "colour condition" in decision.reason and decision.by == "llm"


@pytest.mark.parametrize(
    ("color", "why"),
    [
        ("nope", "not a column"),
        ("constant", "1 distinct values"),
        ("lane", "25 distinct values"),
        ("batch_id", "5000 distinct values"),
    ],
)
def test_a_colour_that_splits_nothing_is_refused(color, why):
    out = _revising({"tag": "deseq2-bar", "color": color, "reason": "x"}, collection=COLOUR_COLUMNS)
    assert out.tabs[0]["revised"] == []
    (refused,) = [d for d in out.step.decisions if d.answer == "revision refused"]
    assert why in refused.reason


def test_a_colour_with_one_value_per_row_is_refused_even_within_the_range():
    request = json.loads(json.dumps(REQUEST))
    request["tabs"][0]["catalog"] = [CATALOG_BAR]
    request["tabs"][0]["collections"][0]["n_rows"] = 12
    request["tabs"][0]["collections"][0]["columns"]["sample"] = {
        "dtype": "String",
        "n_unique": 12,
        "n_null": 0,
    }
    fake = FakeLLM({"proposals": [], "revise": [{"tag": "deseq2-bar", "color": "sample"}]})
    out = run(fake, request)
    (refused,) = [d for d in out.step.decisions if d.answer == "revision refused"]
    assert "one value per row" in refused.reason


def test_a_title_must_be_short_and_not_empty():
    long = _revising({"tag": "deseq2-bar", "title": "x" * 91, "reason": "r"})
    empty = _revising({"tag": "deseq2-bar", "title": "  ", "reason": "r"})
    for out in (long, empty):
        assert out.tabs[0]["revised"] == []
        assert (
            "title" in next(d for d in out.step.decisions if d.answer == "revision refused").reason
        )


def test_a_revision_needs_a_change_and_a_reason():
    nothing = _revising({"tag": "deseq2-bar", "reason": "r"})
    assert "changes nothing" in nothing.step.decisions[-1].reason
    no_reason = _revising({"tag": "deseq2-bar", "title": "Top genes now"})
    assert no_reason.tabs[0]["revised"] == []
    assert "reason" in no_reason.step.decisions[-1].reason


def test_a_data_role_cannot_be_revised():
    out = _revising(
        {"tag": "deseq2-volcano", "set": {"effect_size_col": "padj"}, "reason": "swap the axes"}
    )
    assert out.tabs[0]["revised"] == []
    (refused,) = [d for d in out.step.decisions if d.answer == "revision refused"]
    assert "data role" in refused.reason and "effect_size_col" in refused.reason


def test_an_advanced_viz_takes_a_colour_role_and_a_display_option():
    out = _revising(
        {
            "tag": "deseq2-volcano",
            "set": {"category_col": "condition", "show_labels": False},
            "reason": "Colouring by condition shows which arm the genes belong to.",
        },
        collection=COLOUR_COLUMNS,
    )
    (volcano,) = out.tabs[0]["revised"]
    assert volcano["set"] == {"category_col": "condition", "show_labels": False}


def test_a_display_option_of_an_embedding_is_accepted():
    embedding = {
        "tag": "pca",
        "title": "PCA",
        "component_type": "advanced_viz",
        "kind": "embedding",
        "form": "similarity",
        "collection": "deseq2",
    }
    out = _revising(
        {
            "tag": "pca",
            "set": {"color_col": "condition", "show_centroids": True},
            "reason": "Centroids and colour show the groups.",
        },
        catalog=[embedding],
        collection=COLOUR_COLUMNS,
    )
    (pca,) = out.tabs[0]["revised"]
    assert pca["set"] == {"color_col": "condition", "show_centroids": True}
    bad = _revising(
        {"tag": "pca", "set": {"color_col": "batch_id"}, "reason": "r"},
        catalog=[embedding],
        collection=COLOUR_COLUMNS,
    )
    assert bad.tabs[0]["revised"] == []
    assert "5000 distinct values" in bad.step.decisions[-1].reason


def test_an_unsourced_mark_is_dropped_but_the_colour_stays():
    out = _revising(
        {
            "tag": "deseq2-bar",
            "color": "condition",
            "axis": "y",
            "at": 1.0,
            "reason": "Colour splits the reading.",
            "annotations": [{"kind": "line", "value": "v", "source": "common practice"}],
        },
        collection=COLOUR_COLUMNS,
    )
    (bar,) = out.tabs[0]["revised"]
    assert bar["color"] == "condition" and bar["axis"] is None and bar["annotations"] == []
    check = next(c for c in out.step.checks if c.name == "every mark has a source")
    assert not check.passed
    # The same on an advanced visualisation: the mark field goes, the display option stays.
    out = _revising(
        {
            "tag": "deseq2-volcano",
            "set": {"significance_threshold": 0.1, "show_labels": True},
            "reason": "Labels help.",
        }
    )
    (volcano,) = out.tabs[0]["revised"]
    assert volcano["set"] == {"show_labels": True} and volcano["annotations"] == []


@pytest.mark.parametrize(
    ("entry", "why"),
    [
        ({"tag": "nope", "set": {"significance_threshold": 0.1}}, "not a tile"),
        ({"tag": "deseq2-volcano", "set": {"feature_id_col": "padj"}}, "data role"),
        ({"tag": "deseq2-volcano", "set": {"fold_change_threshold": -1}}, "fold_change_threshold"),
        ({"tag": "deseq2-bar", "axis": "z", "at": 1}, "axis"),
        ({"tag": "deseq2-bar", "set": {"x": 1}, "axis": "y", "at": 1}, "not 'set'"),
    ],
)
def test_a_mark_off_the_schema_is_refused(entry, why):
    entry["annotations"] = [{"kind": "line", "value": "v", "source": "data"}]
    entry["reason"] = "r"
    out = _revising(entry)
    assert out.tabs[0]["revised"] == []
    (refused,) = [d for d in out.step.decisions if d.answer == "revision refused"]
    assert why in refused.reason


def test_a_mark_without_a_source_is_refused_and_counted():
    out = _revising(
        {
            "tag": "deseq2-volcano",
            "set": {"significance_threshold": 0.1},
            "reason": "r",
            "annotations": [
                {"kind": "threshold", "value": "padj = 0.1", "source": "common practice"}
            ],
        }
    )
    assert out.tabs[0]["revised"] == []
    check = next(c for c in out.step.checks if c.name == "every mark has a source")
    assert not check.passed


def test_the_prompt_tells_each_tiles_colour():
    request = json.loads(json.dumps(REQUEST))
    request["tabs"][0]["collections"][0]["columns"].update(COLOUR_COLUMNS)
    request["tabs"][0]["catalog"] = [CATALOG_BAR, {**CATALOG_VOLCANO, "color": "condition"}]
    fake = FakeLLM(proposals())
    run(fake, request)
    prompt = fake.calls[0][1]["content"]
    assert "color: none" in prompt and "color: condition (3 values)" in prompt


# ---------------------------------------------------------------------------
# Jev judges whether a kept proposal is useful
# ---------------------------------------------------------------------------


def test_a_sure_set_aside_removes_the_proposal_but_keeps_its_component(jev):
    jev["usefulness"] = "set aside"
    out = run(FakeLLM(proposals(VOLCANO)))
    (tab,) = out.tabs
    assert tab["proposals"] == [] and tab["preferred"] == ["deseq2-bar"]
    (rejected,) = tab["rejected"]
    assert rejected["by"] == "jev" and rejected["confidence"] == pytest.approx(0.93)
    assert rejected["tag"] == "ai-differential-expression-volcano-1"
    assert rejected["component"]["viz_kind"] == "volcano"
    assert "Jev: set aside (0.93)" in rejected["reason"]
    decision = next(d for d in out.step.decisions if d.answer == "set aside")
    assert decision.by == "jev" and decision.options == ["keep", "set aside"]
    assert decision.subject == rejected["tag"] and decision.confidence == pytest.approx(0.93)
    call = next(c for c in out.step.calls if c.role.startswith("usefulness of"))
    assert call.components == [rejected["tag"]]
    assert out.step.outputs["judged"] == {"kept": 0, "set_aside": 1}
    assert "Jev set 1 aside" in out.step.summary
    # The tag is free again for a later tab.
    assert rejected["tag"] not in {p["component"]["tag"] for p in tab["proposals"]}


def test_a_sure_keep_leaves_the_proposal_and_is_recorded(jev):
    out = run(FakeLLM(proposals(VOLCANO)))
    assert len(out.tabs[0]["proposals"]) == 1 and out.tabs[0]["rejected"] == []
    decision = next(d for d in out.step.decisions if d.answer == "keep")
    assert decision.by == "jev"
    assert out.step.outputs["judged"] == {"kept": 1, "set_aside": 0}
    asked = next(
        q for _, q in jev["asked"] if [c["value"] for c in q["choices"]] == ["keep", "set aside"]
    )
    assert "beyond the tiles already on the tab" in asked["instructions"]
    assert "Top genes" in asked["choices"][1]["description"]


def test_an_unsure_set_aside_keeps_the_proposal(jev):
    jev["usefulness"], jev["usefulness_confidence"] = "set aside", 0.3
    out = run(FakeLLM(proposals(VOLCANO)))
    assert len(out.tabs[0]["proposals"]) == 1 and out.tabs[0]["rejected"] == []
    unsure = next(d for d in out.step.decisions if "unsure (0.30" in d.reason)
    assert unsure.by == "llm" and unsure.answer == "keep"
    assert "judged" not in out.step.outputs


def test_rule_rejections_say_they_are_the_rules():
    out = run(FakeLLM(proposals(with_(VOLCANO, viz_kind="no_such_kind"))))
    assert out.tabs[0]["rejected"][0]["by"] == "rule"


def test_a_coverage_track_of_called_records_is_refused():
    request = json.loads(json.dumps(REQUEST))
    track = {
        "viz_kind": "coverage_track",
        "title": "Read depth behind each variant along the genome",
        "data_collection_tag": "deseq2",
        "config": {
            "viz_kind": "coverage_track",
            "chromosome_col": "gene_id",
            "position_col": "padj",
            "value_col": "log2FoldChange",
        },
        "form": "depth",
        "interest": "Shows where calls rest on thin read support.",
    }
    out = run(FakeLLM(proposals(track)), request)
    (rejected,) = out.tabs[0]["rejected"]
    assert "one row per called record" in rejected["reason"] and "'gene_id'" in rejected["reason"]


def test_a_single_colour_tile_is_flagged_for_revision():
    request = json.loads(json.dumps(REQUEST))
    request["tabs"][0]["catalog"] = [CATALOG_VOLCANO]
    fake = FakeLLM(proposals())
    run(fake, request)
    prompt = json.dumps(fake.calls[0])
    hint = "single colour: revise if a column with 2-20 values would split the reading"
    assert f"color: none ({hint})" in prompt


EMBEDDING = {
    "tag": "pca",
    "title": "PCA",
    "component_type": "advanced_viz",
    "kind": "embedding",
    "form": "similarity",
    "collection": "deseq2",
}


def test_a_colour_on_an_advanced_viz_becomes_its_colour_role_field():
    volcano = _revising(
        {"tag": "deseq2-volcano", "color": "condition", "reason": "Condition splits the genes."},
        collection=COLOUR_COLUMNS,
    )
    assert volcano.tabs[0]["revised"][0]["set"] == {"category_col": "condition"}
    pca = _revising(
        {"tag": "pca", "color": "condition", "reason": "Replicates should cluster by condition."},
        catalog=[EMBEDDING],
        collection=COLOUR_COLUMNS,
    )
    (entry,) = pca.tabs[0]["revised"]
    assert entry["set"] == {"color_col": "condition"} and entry["color"] is None
    bad = _revising(
        {"tag": "pca", "color": "batch_id", "reason": "r"},
        catalog=[EMBEDDING],
        collection=COLOUR_COLUMNS,
    )
    assert bad.tabs[0]["revised"] == []


def _repairable_request():
    request = json.loads(json.dumps(REQUEST))
    request["tabs"][0]["catalog"] = [CATALOG_BAR, CATALOG_VOLCANO]
    request["tabs"][0]["collections"][0]["columns"].update(COLOUR_COLUMNS)
    return request


def test_one_repair_turn_replays_a_refused_proposal_and_a_refused_revision_and_merges():
    good_bar = {"tag": "deseq2-bar", "color": "condition", "reason": "Condition splits the bars."}
    bad_volcano = {
        "tag": "deseq2-volcano",
        "set": {"category_col": "batch_id"},
        "reason": "Colour the genes.",
    }
    other = with_(
        VOLCANO,
        title="Another volcano",
        config={**VOLCANO["config"], "show_labels": False},
    )
    bad = with_(VOLCANO, config={**VOLCANO["config"], "effect_size_col": "lfc"})
    first = {"proposals": [other, bad], "revise": [good_bar, bad_volcano]}
    fixed_volcano = {**bad_volcano, "set": {"category_col": "condition"}}
    second = {"proposals": [VOLCANO], "revise": [fixed_volcano]}
    fake = FakeLLM(first, second)
    out = run(fake, _repairable_request())
    assert len(fake.calls) == 2  # one repair turn, not more
    repair = fake.calls[1][-1]["content"]
    assert "lfc" in repair and "[deseq2-volcano]" in repair and "5000 distinct values" in repair
    assert "Another volcano" not in repair.split("Proposals refused:")[1]
    (tab,) = out.tabs
    assert [p["component"]["title"] for p in tab["proposals"]] == [
        "Another volcano",
        VOLCANO["title"],
    ]
    assert tab["rejected"] == []
    assert [e["tag"] for e in tab["revised"]] == ["deseq2-bar", "deseq2-volcano"]
    assert tab["revised"][1]["set"] == {"category_col": "condition"}
    assert not [d for d in out.step.decisions if d.answer == "revision refused"]
    assert len(out.step.calls) == 2


def test_the_repair_turn_is_limited_to_max_per_tab_and_does_not_repeat_a_figure():
    request = _repairable_request()
    request["max_per_tab"] = 1
    bad = with_(VOLCANO, config={**VOLCANO["config"], "effect_size_col": "lfc"})
    other = with_(VOLCANO, title="Other", config={**VOLCANO["config"], "show_labels": False})
    out = run(FakeLLM(proposals(other, bad), proposals(VOLCANO)), request)
    (tab,) = out.tabs
    assert len(tab["proposals"]) == 1 and tab["proposals"][0]["component"]["title"] == "Other"
    assert any("beyond the 1 figures" in r["reason"] for r in tab["rejected"])


def test_revisions_of_the_first_answer_survive_a_repair_that_returns_none():
    good = {"tag": "deseq2-bar", "color": "condition", "reason": "Condition splits the bars."}
    bad = with_(VOLCANO, config={**VOLCANO["config"], "effect_size_col": "lfc"})
    fake = FakeLLM({"proposals": [bad], "revise": [good]}, {"proposals": []})
    out = run(fake, _repairable_request())
    assert len(fake.calls) == 2
    (tab,) = out.tabs
    assert [e["tag"] for e in tab["revised"]] == ["deseq2-bar"]
    assert tab["proposals"] == []


def test_a_refused_revision_alone_triggers_the_repair_turn_and_is_traced_when_unfixed():
    bad = {"tag": "deseq2-volcano", "set": {"effect_size_col": "padj"}, "reason": "swap"}
    fake = FakeLLM({"proposals": [], "revise": [bad]}, {"proposals": [], "revise": []})
    out = run(fake, _repairable_request())
    assert len(fake.calls) == 2 and "data role" in fake.calls[1][-1]["content"]
    (refused,) = [d for d in out.step.decisions if d.answer == "revision refused"]
    assert refused.subject == "deseq2-volcano" and "data role" in refused.reason


def test_the_prompt_lets_a_few_samples_through_when_a_group_colours_them():
    fake = FakeLLM(proposals())
    run(fake)
    system = fake.calls[0][0]["content"]
    assert "unless a sample-group column colours it" in system and "PCA coloured" in system


# ---------------------------------------------------------------------------
# No data numbers in titles; card titles written by the designer
# ---------------------------------------------------------------------------

CARDS = [
    {
        "tag": "deseq2-card-genes",
        "title": "Gene id count",
        "column": "gene_id",
        "aggregation": "count",
        "collection": "deseq2",
    },
    {
        "tag": "deseq2-card-padj",
        "title": "Median padj",
        "column": "padj",
        "aggregation": "median",
        "collection": "deseq2",
    },
]


def _with_cards():
    request = json.loads(json.dumps(REQUEST))
    request["tabs"][0]["cards"] = CARDS
    return request


def test_a_proposal_title_with_a_number_from_the_data_is_refused_and_repaired():
    numbered = with_(VOLCANO, title="Which of the 5000 genes change?")
    fake = FakeLLM(proposals(numbered), proposals(VOLCANO))
    out = run(fake)
    assert len(fake.calls) == 2
    assert "the title contains the number '5000'" in fake.calls[1][-1]["content"]
    assert [p["component"]["title"] for p in out.tabs[0]["proposals"]] == [VOLCANO["title"]]


def test_a_proposal_description_with_a_number_or_a_dash_is_refused():
    for text in ("Shows 12 genes at the top", f"Genes {chr(0x2013)} their change"):
        out = run(FakeLLM(proposals(with_(VOLCANO, description=text))))
        assert out.tabs[0]["proposals"] == []
        assert out.tabs[0]["rejected"][0]["by"] == "rule"


def test_names_with_digits_and_an_explicit_cut_pass_in_a_title():
    ok = with_(VOLCANO, title="Top 20 genes on chrX with TP53 marked")
    out = run(FakeLLM(proposals(ok)))
    assert len(out.tabs[0]["proposals"]) == 1


def test_a_revision_title_with_a_number_is_refused():
    out = _revising({"tag": "deseq2-bar", "title": "Top genes of 3 conditions", "reason": "r"})
    assert out.tabs[0]["revised"] == []
    refused = next(d for d in out.step.decisions if d.answer == "revision refused")
    assert "number '3'" in refused.reason


def test_the_prompt_forbids_numbers_in_titles_and_lists_the_cards():
    fake = FakeLLM(proposals())
    run(fake, _with_cards())
    system, user = fake.calls[0][0]["content"], fake.calls[0][1]["content"]
    assert "no number from the data" in system and "card_titles" in system
    assert "Cards on the tab" in user and "1. [deseq2-card-genes] 'Gene id count'" in user


def test_a_card_title_is_kept_checked_and_recorded_like_a_revision():
    answer = {"proposals": [], "card_titles": {"deseq2-card-genes": "Genes tested"}}
    out = run(FakeLLM(answer), _with_cards())
    assert out.tabs[0]["card_titles"] == {"deseq2-card-genes": "Genes tested"}
    decision = next(d for d in out.step.decisions if d.subject == "deseq2-card-genes")
    assert decision.answer == "revised" and decision.by == "llm"
    assert "Gene id count" in decision.reason and "Genes tested" in decision.reason
    assert out.step.outputs["card_titles"] == {"Differential expression": ["deseq2-card-genes"]}


def test_a_card_may_be_named_by_its_number():
    out = run(FakeLLM({"card_titles": {"2": "Typical adjusted p"}}), _with_cards())
    assert out.tabs[0]["card_titles"] == {"deseq2-card-padj": "Typical adjusted p"}


@pytest.mark.parametrize(
    ("title", "why"),
    [
        ("x" * 41, "at most 40 characters"),
        ("12 genes", "number '12'"),
        (f"Genes {chr(0x2013)} tested", "dash"),
        ("Median padj", None),  # unchanged: nothing to apply, nothing to refuse
    ],
)
def test_a_bad_card_title_is_refused_with_its_reason_and_sent_back(title, why):
    fake = FakeLLM({"card_titles": {"deseq2-card-genes": title}}, {"card_titles": {}})
    out = run(fake, _with_cards())
    assert out.tabs[0]["card_titles"] == {}
    if why is None:
        return
    assert len(fake.calls) == 2 and why in fake.calls[1][-1]["content"]
    refused = next(d for d in out.step.decisions if d.answer == "revision refused")
    assert refused.subject == "deseq2-card-genes" and why in refused.reason


def test_two_cards_never_share_a_title_and_an_unknown_card_is_refused():
    answer = {"card_titles": {"deseq2-card-genes": "Median padj", "nope": "Anything"}}
    fake = FakeLLM(answer, {"card_titles": {}})
    out = run(fake, _with_cards())
    assert out.tabs[0]["card_titles"] == {}
    repair = fake.calls[1][-1]["content"]
    assert "already titled" in repair and "is not a card of this tab" in repair


def test_a_repaired_card_title_joins_the_first_answers_kept_ones():
    first = {"card_titles": {"deseq2-card-genes": "Genes tested", "deseq2-card-padj": "5 values"}}
    second = {"card_titles": {"deseq2-card-padj": "Typical adjusted p"}}
    fake = FakeLLM(first, second)
    out = run(fake, _with_cards())
    assert out.tabs[0]["card_titles"] == {
        "deseq2-card-genes": "Genes tested",
        "deseq2-card-padj": "Typical adjusted p",
    }


def test_the_contract_stays_backward_compatible_without_cards():
    request = DesignFiguresRequest.model_validate(REQUEST)
    assert request.tabs[0].cards == []
    out = run(FakeLLM(proposals()))
    assert out.tabs[0]["card_titles"] == {}


# ---------------------------------------------------------------------------
# A chart that compares samples is coloured, never one flat colour
# ---------------------------------------------------------------------------

SAMPLES = {
    "tag": "pca",
    "workflow_tag": "nf-core/rnaseq",
    "tool": "Salmon",
    "description": "Sample coordinates, one row per sample",
    "n_rows": 12,
    "sample_column": "sample_id",
    "group_column": "condition",
    "columns": {
        "sample_id": {"dtype": "String", "n_unique": 12, "n_null": 0},
        "condition": {"dtype": "String", "n_unique": 3, "n_null": 0},
        "dim_1": {"dtype": "Float64", "n_unique": 12, "n_null": 0, "min": -3.0, "max": 3.0},
        "dim_2": {"dtype": "Float64", "n_unique": 12, "n_null": 0, "min": -2.0, "max": 2.0},
    },
}
PCA_CONFIG = {
    "viz_kind": "embedding",
    "sample_id_col": "sample_id",
    "dim_1_col": "dim_1",
    "dim_2_col": "dim_2",
}
FLAT_PCA = {
    "viz_kind": "embedding",
    "title": "Do the replicates cluster?",
    "data_collection_tag": "pca",
    "config": PCA_CONFIG,
    "form": "similarity",
    "interest": "Shows whether samples of one condition sit together.",
    "annotations": [],
}


def _embedding_request(collection):
    tab = {**REQUEST["tabs"][0], "collections": [collection], "catalog": []}
    return {**REQUEST, "tabs": [tab]}


def test_the_prompt_tells_the_designer_to_colour_charts_that_compare_samples():
    fake = FakeLLM(proposals())
    run(fake, _embedding_request(SAMPLES))
    system = fake.calls[0][0]["content"]
    assert "never drawn in one flat colour" in system and "group column" in system


def test_a_flat_embedding_is_sent_back_naming_the_group_column_and_kept_once_coloured():
    coloured = with_(FLAT_PCA, config={**PCA_CONFIG, "color_col": "condition"})
    fake = FakeLLM(proposals(FLAT_PCA), proposals(coloured))
    out = run(fake, _embedding_request(SAMPLES))
    assert len(fake.calls) == 2
    repair = fake.calls[1][-1]["content"]
    assert "flat colour" in repair and "condition (3 values)" in repair
    assert "config.color_col" in repair
    (tab,) = out.tabs
    (proposal,) = tab["proposals"]
    assert proposal["component"]["config"]["color_col"] == "condition"
    assert tab["rejected"] == []


def test_a_flat_embedding_that_stays_flat_is_refused():
    out = run(FakeLLM(proposals(FLAT_PCA)), _embedding_request(SAMPLES))
    (tab,) = out.tabs
    assert tab["proposals"] == []
    (rejected,) = tab["rejected"]
    assert "flat colour" in rejected["reason"]


def test_a_categorical_role_is_offered_when_the_collection_has_no_group_column():
    roles = {
        **SAMPLES,
        "group_column": None,
        "columns": {
            **{k: v for k, v in SAMPLES["columns"].items() if k != "condition"},
            "caller": {"dtype": "String", "n_unique": 4, "n_null": 0},
        },
    }
    out = run(FakeLLM(proposals(FLAT_PCA)), _embedding_request(roles))
    (rejected,) = out.tabs[0]["rejected"]
    assert "caller (4 values)" in rejected["reason"]


def test_a_flat_embedding_is_kept_when_no_column_could_split_it():
    bare = {
        **SAMPLES,
        "group_column": None,
        "columns": {k: v for k, v in SAMPLES["columns"].items() if k != "condition"},
    }
    out = run(FakeLLM(proposals(FLAT_PCA)), _embedding_request(bare))
    (tab,) = out.tabs
    assert len(tab["proposals"]) == 1 and tab["rejected"] == []
