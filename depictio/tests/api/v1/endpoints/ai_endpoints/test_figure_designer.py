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
    """Jev answers with ``answer['pick']`` (an option substring) at ``answer['confidence']``."""
    monkeypatch.setattr(decide, "jev_enabled", lambda: True)
    answer = {"pick": "Top genes", "confidence": 0.93}
    asked = []

    def ask(state, question):
        asked.append((state, question))
        choice = next(c["value"] for c in question["choices"] if answer["pick"] in c["value"])
        return {"answers": [{"choice": choice, "confidence": answer["confidence"]}]}

    monkeypatch.setattr(decide, "_ask_jev", ask)
    answer["asked"] = asked
    return answer


def test_a_sure_jev_pick_goes_first_and_the_proposal_it_picks_is_marked(jev):
    jev["pick"] = "volcano"
    out = run(FakeLLM(proposals(VOLCANO)))
    (proposal,) = out.tabs[0]["proposals"]
    assert proposal["decided_by"] == "jev" and proposal["confidence"] == pytest.approx(0.93)
    assert out.tabs[0]["preferred"][0] == proposal["component"]["tag"]
    state, question = jev["asked"][0]
    assert "Which genes change" in state and "deseq2" in state
    assert all("description" in c for c in question["choices"])
    jev_call = next(c for c in out.step.calls if c.agent == "jev")
    assert jev_call.components == [proposal["component"]["tag"]]
    assert jev_call.confidence == pytest.approx(0.93)
    decision = next(d for d in out.step.decisions if d.by == "jev")
    assert decision.step == "figure" and decision.subject == proposal["component"]["tag"]


def test_a_sure_jev_pick_of_a_catalog_tile_goes_first(jev):
    jev["pick"] = "Top genes"
    out = run(FakeLLM(proposals(VOLCANO)))
    (proposal,) = out.tabs[0]["proposals"]
    assert out.tabs[0]["preferred"] == ["deseq2-bar", proposal["component"]["tag"]]
    assert proposal["decided_by"] == "llm"
    jev_call = next(c for c in out.step.calls if c.agent == "jev")
    assert jev_call.components == ["deseq2-bar"]


def test_an_unsure_jev_leaves_the_llms_order(jev):
    jev["pick"], jev["confidence"] = "Top genes", 0.4
    out = run(FakeLLM(proposals(VOLCANO)))
    (proposal,) = out.tabs[0]["proposals"]
    assert out.tabs[0]["preferred"] == [proposal["component"]["tag"], "deseq2-bar"]
    assert proposal["decided_by"] == "llm" and proposal["confidence"] is None
    jev_call = next(c for c in out.step.calls if c.agent == "jev")
    assert jev_call.outcome == "unsure" and jev_call.components == []
    decided = [d for d in out.step.decisions if d.reason.startswith("the decision model")]
    assert [d.by for d in decided] == ["llm"]
    assert "unsure (0.40, below the 0.70 floor)" in decided[0].reason


def test_forms_that_nobody_competes_for_are_not_put_to_jev(jev):
    request = json.loads(json.dumps(REQUEST))
    request["tabs"][0]["catalog"] = []
    out = run(FakeLLM(proposals(VOLCANO)), request)
    assert jev["asked"] == [] and not [c for c in out.step.calls if c.agent == "jev"]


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


def _annotating(*entries):
    request = json.loads(json.dumps(REQUEST))
    request["tabs"][0]["catalog"] = [CATALOG_BAR, CATALOG_VOLCANO]
    return run(FakeLLM({"proposals": [], "annotate": list(entries)}), request)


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
    assert '\\"annotate\\"' in prompt


def test_an_existing_tile_takes_a_sourced_mark():
    out = _annotating(
        {
            "tag": "deseq2-volcano",
            "set": {"significance_threshold": 0.1},
            "annotations": [
                {"kind": "threshold", "value": "padj = 0.1", "source": "DESeq2 default alpha"}
            ],
        },
        {
            "tag": "deseq2-bar",
            "axis": "y",
            "at": 1.0,
            "annotations": [
                {"kind": "line", "value": "log2FC = 1", "source": "data: cohort median"}
            ],
        },
    )
    volcano, bar = out.tabs[0]["annotated"]
    assert volcano["set"] == {"significance_threshold": 0.1} and volcano["axis"] is None
    assert bar["axis"] == "y" and bar["at"] == 1.0 and bar["set"] == {}
    answers = [
        d.answer for d in out.step.decisions if d.subject in ("deseq2-volcano", "deseq2-bar")
    ]
    assert answers == ["annotated", "annotated"]
    assert out.step.outputs["annotated"] == {
        "Differential expression": ["deseq2-volcano", "deseq2-bar"]
    }


@pytest.mark.parametrize(
    ("entry", "why"),
    [
        ({"tag": "nope", "set": {"significance_threshold": 0.1}}, "not a tile"),
        ({"tag": "deseq2-volcano", "set": {"feature_id_col": "padj"}}, "not a mark field"),
        ({"tag": "deseq2-volcano", "set": {"fold_change_threshold": -1}}, "fold_change_threshold"),
        ({"tag": "deseq2-bar", "axis": "z", "at": 1}, "axis"),
        ({"tag": "deseq2-bar", "set": {"x": 1}, "axis": "y", "at": 1}, "not 'set'"),
    ],
)
def test_a_mark_off_the_schema_is_refused(entry, why):
    entry["annotations"] = [{"kind": "line", "value": "v", "source": "data"}]
    out = _annotating(entry)
    assert out.tabs[0]["annotated"] == []
    (refused,) = [d for d in out.step.decisions if d.answer == "annotation refused"]
    assert why in refused.reason


def test_a_mark_without_a_source_is_refused_and_counted():
    out = _annotating(
        {
            "tag": "deseq2-volcano",
            "set": {"significance_threshold": 0.1},
            "annotations": [
                {"kind": "threshold", "value": "padj = 0.1", "source": "common practice"}
            ],
        }
    )
    assert out.tabs[0]["annotated"] == []
    check = next(c for c in out.step.checks if c.name == "every mark has a source")
    assert not check.passed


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
