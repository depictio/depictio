"""The optional figure designer of the composer: its brief, and its answer checked locally.

A fake designer stands in for ``POST /ai/design-figures``; no model and no server is
called. The run is the catalog conformance run: its "Alignment & coverage" tab reads
mosdepth's amplicon coverage (``start``, ``end``, ``coverage``...).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import polars as pl
import pytest
import yaml

from depictio.cli.cli.utils import api_calls, compose_trace
from depictio.cli.cli.utils.compose import ComposedTemplate, compose_template
from depictio.models.models.run_trace import STEP_ORDER, RunTrace

REPO = Path(__file__).resolve().parents[4]
CONFORMANCE = REPO / "depictio" / "projects" / "init" / "catalog_conformance" / "run_1"
TAB = "Alignment & coverage"
DC = "mosdepth_amplicon_coverage"


def _scatter(tag: str = "start-vs-coverage", **config: Any) -> dict[str, Any]:
    return {
        "component_type": "advanced_viz",
        "tag": tag,
        "title": "Coverage along the amplicons",
        "workflow_tag": "whatever",
        "data_collection_tag": DC,
        "viz_kind": "scatter_xy",
        "config": {"x_col": "start", "y_col": "coverage", **config},
    }


def _proposal(component: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "component": component,
        "form": "relation",
        "interest": "Coverage against position shows which amplicons dropped out.",
        "annotations": [],
        "decided_by": "llm",
        "confidence": 0.82,
        **extra,
    }


def _answer(*proposals: dict[str, Any], preferred=(), rejected=()) -> dict[str, Any]:
    return {
        "tabs": [
            {
                "tab": TAB,
                "proposals": list(proposals),
                "rejected": list(rejected),
                "preferred": list(preferred),
            }
        ],
        "trace_step": {
            "step": "figure_design",
            "summary": "1 figure proposed",
            "calls": [
                {
                    "agent": "llm",
                    "model": "claude-sonnet",
                    "role": "figure proposals",
                    "components": ["start-vs-coverage"],
                }
            ],
        },
    }


class Designer:
    """Records the request, answers with what it was given."""

    def __init__(self, answer: dict[str, Any] | Exception | None):
        self.answer = answer
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: dict[str, Any]) -> dict[str, Any] | None:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _compose(tmp_path: Path, designer) -> ComposedTemplate:
    result = compose_template(CONFORMANCE, out_dir=tmp_path, designer=designer)
    assert isinstance(result, ComposedTemplate)
    return result


def _dashboard(result: ComposedTemplate) -> dict:
    return yaml.safe_load((result.template_dir / "dashboards/composed.yaml").read_text())


def _tab(dashboard: dict, title: str = TAB) -> dict:
    return next(t for t in dashboard["tabs"] if t["title"] == title)


def _private_keys(node: Any) -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and key.startswith("_"):
                found.append(key)
            found += _private_keys(value)
    elif isinstance(node, list):
        for item in node:
            found += _private_keys(item)
    return found


@pytest.fixture(scope="module")
def baseline(tmp_path_factory) -> ComposedTemplate:
    return _compose(tmp_path_factory.mktemp("baseline"), None)


@pytest.fixture(scope="module")
def designed(tmp_path_factory):
    designer = Designer(
        _answer(
            _proposal(_scatter()),
            _proposal(
                _scatter("ghost", y_col="not_a_column"), interest="a column that is not there"
            ),
            preferred=["start-vs-coverage"],
            rejected=[{"title": "A pie of coverage", "reason": "a pie says nothing here"}],
        )
    )
    return _compose(tmp_path_factory.mktemp("designed"), designer), designer


# ---------------------------------------------------------------------------
# Without a designer
# ---------------------------------------------------------------------------


def test_without_a_designer_there_is_no_figure_design_step(baseline):
    assert baseline.trace.get("figure_design") is None
    assert all(not f.tag.startswith("start-vs") for f in baseline.trace.fiches)
    assert _private_keys(_dashboard(baseline)) == []


# ---------------------------------------------------------------------------
# The brief
# ---------------------------------------------------------------------------


def test_the_designer_is_asked_once_for_the_whole_run(designed):
    _, designer = designed
    assert len(designer.requests) == 1
    request = designer.requests[0]
    assert request["run"] == {
        "title": "run_1 (catalog_conformance)",
        "pipeline": None,
        "version": None,
    }
    assert request["max_per_tab"] == 3
    tabs = {t["tab"]: t for t in request["tabs"]}
    assert TAB in tabs and "Other data" not in tabs and "MultiQC" not in tabs
    tab = tabs[TAB]
    assert tab["stage"] == "alignment" and tab["tools"] == ["mosdepth"]
    assert tab["question"].endswith("?")
    assert {c["kind"] for c in tab["catalog"]} == {"coverage_track"}
    (entry,) = tab["catalog"]
    assert set(entry) == {"tag", "title", "component_type", "kind", "form", "collection", "binds"}
    assert entry["binds"]  # the columns the tile draws, for the agent to place a mark on
    assert entry["form"] == "depth" and entry["collection"] == DC


def test_the_brief_profiles_columns_with_range_examples_and_suggestions(designed):
    _, designer = designed
    tab = next(t for t in designer.requests[0]["tabs"] if t["tab"] == TAB)
    (collection,) = tab["collections"]
    assert collection["tag"] == DC and collection["tool"] == "mosdepth"
    assert collection["description"] and collection["n_rows"] == 4508
    assert collection["sample_column"] == "sample" and collection["group_column"] is None
    columns = collection["columns"]
    assert len(columns) <= 40
    coverage = columns["coverage"]
    assert coverage["dtype"] == "Int64" and coverage["n_unique"] > 1 and coverage["n_null"] == 0
    assert coverage["min"] == 0.0 and coverage["max"] > coverage["median"] > coverage["min"]
    assert coverage["examples"] == []
    region = columns["region"]
    assert region["min"] is None and 0 < len(region["examples"]) <= 5
    assert all(len(v) <= 40 for v in region["examples"])
    kinds = {s["viz_kind"]: s for s in collection["suggested_kinds"]}
    assert "coverage_track" in kinds and len(kinds) <= 3
    suggestion = kinds["coverage_track"]
    assert set(suggestion) == {"viz_kind", "score", "role_candidates"}
    assert suggestion["score"] >= 0.8 and "position" in suggestion["role_candidates"]


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------


def test_a_valid_proposal_lands_in_the_dashboard_and_a_missing_column_is_dropped(designed):
    result, _ = designed
    dashboard = _dashboard(result)
    tab = _tab(dashboard)
    tiles = {c["tag"]: c for c in tab["components"]}
    tile = tiles["start-vs-coverage"]
    assert tile["workflow_tag"] == "results" and tile["section"] == "Relationships"
    assert {"Relationships"} <= {s["name"] for s in tab["grid_sections"]}
    assert "How to read:" in tile["description"] and "Lines and annotations:" in tile["description"]
    assert tile["index"] and "ghost" not in tiles
    assert _private_keys(dashboard) == []

    step = result.trace.get("figure_design")
    assert step is not None and step.status == "warn"
    check = next(c for c in step.checks if c.name == "every proposal passes the local data check")
    assert not check.passed and "not_a_column" in check.detail
    (dropped,) = step.outputs["dropped_locally"]
    assert dropped["tab"] == TAB and "not_a_column" in dropped["reason"]
    assert step.outputs["kept"] == {TAB: ["start-vs-coverage"]}
    assert step.outputs["rejected_by_server"][0]["figure"] == "A pie of coverage"
    # The server's record is kept, with its calls.
    assert step.calls and step.calls[0].model == "claude-sonnet"
    steps = [s.step for s in result.trace.steps]
    assert steps.index("figures") < steps.index("figure_design") < steps.index("render_check")
    assert steps == sorted(steps, key=STEP_ORDER.index)
    reloaded = RunTrace.from_yaml((result.template_dir / "run_trace.yaml").read_text())
    assert reloaded.get("figure_design") is not None


def test_a_preferred_proposal_leads_its_tab(designed):
    result, _ = designed
    design_choices = {f.tag: f for f in result.trace.fiches}
    fiche = design_choices["start-vs-coverage"]
    assert fiche.status == "lead" and fiche.form == "relation"
    assert fiche.interest.startswith("Coverage against position")
    assert fiche.question and fiche.section == "Relationships"
    assert any(c.name == "passes the local data check" and c.passed for c in fiche.checks)
    sections = [
        s["name"]
        for s in _tab(_dashboard(result))["grid_sections"]
        if not s["name"].endswith("at a glance")
    ]
    assert sections[0] == "Relationships"
    # The dropped proposal is a dropped fiche with its reason.
    ghost = next(f for f in result.trace.fiches if f.status == "dropped" and "ghost" in f.tag)
    assert "not_a_column" in ghost.interest


def test_who_decided_a_designed_figure_is_in_the_decisions(designed):
    result, _ = designed
    decisions = [d for d in result.decisions.by_step("figure") if d.subject == "start-vs-coverage"]
    (decision,) = decisions
    assert decision.by == "llm" and decision.confidence == 0.82
    assert decision.model == "claude-sonnet" and decision.answer.startswith("lead in")
    dropped = [
        d for d in result.decisions.by_step("figure") if d.answer == "dropped" and d.by == "llm"
    ]
    assert dropped and "not_a_column" in dropped[0].reason
    assert {
        d.by for d in result.decisions.by_step("figure") if d.subject != "start-vs-coverage"
    } <= {
        "rule",
        "llm",
    }


def test_without_preferred_a_proposal_competes_by_the_rules(tmp_path):
    result = _compose(tmp_path, Designer(_answer(_proposal(_scatter()))))
    fiche = result.trace.fiche("start-vs-coverage")
    assert fiche is not None and fiche.status != "lead"
    lead = next(f for f in result.trace.fiches if f.tab == TAB and f.status == "lead")
    assert lead.tag == "mosdepth-amplicon-coverage-advanced-viz"


def test_annotations_with_a_source_become_the_marks_of_the_tile(tmp_path):
    median = 3216
    scatter = _scatter(reference_line="horizontal", reference_value=median)
    proposal = _proposal(
        scatter,
        annotations=[{"kind": "line", "value": "the median coverage", "source": "data"}],
    )
    result = _compose(tmp_path, Designer(_answer(proposal, preferred=["start-vs-coverage"])))
    tile = next(
        c for c in _tab(_dashboard(result))["components"] if c["tag"] == "start-vs-coverage"
    )
    assert "The line is the median coverage (the run defines it" in tile["description"]
    fiche = result.trace.fiche("start-vs-coverage")
    assert fiche is not None
    assert [(m.kind, m.source) for m in fiche.marks] == [("line", "data")]


def test_a_line_with_no_source_is_refused(tmp_path):
    proposal = _proposal(_scatter(reference_line="horizontal", reference_value=3216))
    result = _compose(tmp_path, Designer(_answer(proposal)))
    step = result.trace.get("figure_design")
    assert step is not None
    (dropped,) = step.outputs["dropped_locally"]
    assert "RULES 17" in dropped["reason"]
    assert result.trace.fiche("start-vs-coverage") is None


def test_a_cut_off_outside_the_data_is_refused(tmp_path):
    proposal = _proposal(
        _scatter(reference_line="horizontal", reference_value=10**9),
        annotations=[{"kind": "line", "value": "far above", "source": "data"}],
    )
    result = _compose(tmp_path, Designer(_answer(proposal)))
    step = result.trace.get("figure_design")
    assert step is not None
    (dropped,) = step.outputs["dropped_locally"]
    assert "reference_value" in dropped["reason"] and "outside coverage" in dropped["reason"]


def test_only_max_per_tab_proposals_are_kept(tmp_path):
    proposals = [
        _proposal(_scatter(f"s{i}", x_col="start", y_col="end") | {"title": f"Scatter {i}"})
        for i in range(5)
    ]
    result = _compose(tmp_path, Designer(_answer(*proposals)))
    step = result.trace.get("figure_design")
    assert step is not None and len(step.outputs["kept"][TAB]) == 3
    assert len(step.outputs["dropped_locally"]) == 2
    assert "at most 3" in step.outputs["dropped_locally"][0]["reason"]


# ---------------------------------------------------------------------------
# The designer fails
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("answer", [RuntimeError("server unreachable"), None])
def test_a_designer_that_fails_leaves_the_catalog_figures(tmp_path, baseline, answer):
    result = _compose(tmp_path, Designer(answer))
    step = result.trace.get("figure_design")
    assert step is not None and step.status == "warn"
    assert step.summary == "the figure designer did not answer; the catalog's figures stand"
    assert _dashboard(result) == _dashboard(baseline)
    assert [d.model_dump() for d in result.decisions.by_step("figure")] == [
        d.model_dump() for d in baseline.decisions.by_step("figure")
    ]


def test_an_answer_that_is_not_ours_changes_nothing(tmp_path, baseline):
    junk = {
        "tabs": ["x", {"tab": "No such tab", "proposals": [_proposal(_scatter())]}],
        "trace_step": 3,
    }
    result = _compose(tmp_path, Designer(junk))
    assert _dashboard(result) == _dashboard(baseline)
    step = result.trace.get("figure_design")
    assert step is not None and step.status == "ok" and step.outputs["kept"] == {}


# ---------------------------------------------------------------------------
# The local data check
# ---------------------------------------------------------------------------

FRAME = pl.DataFrame(
    {
        "id": ["a", "b", "c", "d"],
        "x": [1.0, 2.0, 3.0, 4.0],
        "y": [10.0, 20.0, 15.0, 5.0],
        "flat": [1.0, 1.0, 1.0, 1.0],
        "empty": [None, None, None, None],
        "p": [0.001, 0.02, 0.2, 0.9],
        "lfc": [-2.0, -0.5, 0.5, 3.0],
    },
    schema_overrides={"empty": pl.Float64},
)


def _viz(kind: str, **config: Any) -> dict[str, Any]:
    return {
        "component_type": "advanced_viz",
        "tag": "t",
        "title": "T",
        "workflow_tag": "w",
        "data_collection_tag": "dc",
        "viz_kind": kind,
        "config": {"viz_kind": kind, **config},
    }


@pytest.mark.parametrize(
    ("component", "expected"),
    [
        (_viz("scatter_xy", x_col="x", y_col="y"), None),
        (_viz("scatter_xy", x_col="x", y_col="nope"), "nope"),
        (_viz("scatter_xy", x_col="x", y_col="empty"), "empty"),
        (_viz("scatter_xy", x_col="x", y_col="flat"), "single value"),
        (_viz("scatter_xy", x_col="x", y_col="y", color_col="id", size_col="flat"), None),
        (_viz("scatter_xy", x_col="x", y_col="y", hover_cols=["id", "missing"]), "missing"),
        (
            _viz("scatter_xy", x_col="x", y_col="y", reference_line="vertical", reference_value=9),
            "reference_value",
        ),
        (
            _viz(
                "scatter_xy", x_col="x", y_col="y", reference_line="vertical", reference_value=2.5
            ),
            None,
        ),
        (_viz("profile", x_col="x", y_col="y", series_col="id", shaded_bands=[[1, 2, "a"]]), None),
        (
            _viz("profile", x_col="x", y_col="y", series_col="id", shaded_bands=[[0, 50, "a"]]),
            "outside x",
        ),
        (_viz("volcano", feature_id_col="id", effect_size_col="lfc", significance_col="p"), None),
        (
            _viz(
                "volcano",
                feature_id_col="id",
                effect_size_col="lfc",
                significance_col="p",
                effect_threshold=9,
            ),
            None,  # nothing passes it: a finding, not a reason to drop the figure
        ),
        (
            _viz(
                "volcano",
                feature_id_col="id",
                effect_size_col="lfc",
                significance_col="p",
                effect_threshold=-1,
            ),
            "effect_threshold",
        ),
        (
            _viz(
                "volcano",
                feature_id_col="id",
                effect_size_col="lfc",
                significance_col="p",
                significance_threshold=0.95,
            ),
            None,  # above every p: every row passes, which the figure shows
        ),
        (
            _viz(
                "volcano",
                feature_id_col="id",
                effect_size_col="lfc",
                significance_col="p",
                significance_threshold=5,
            ),
            "not a p-value",
        ),
        (
            _viz(
                "volcano",
                feature_id_col="id",
                effect_size_col="lfc",
                significance_col="p",
                significance_threshold=0.05,
            ),
            None,
        ),
        (_viz("complex_heatmap", index_column="id", value_columns=["x", "y"]), None),
        (_viz("complex_heatmap", index_column="id", value_columns=["x", "empty"]), "empty"),
        (
            _viz("complex_heatmap", index_column="id", value_columns_pattern="^zz"),
            "matches no column",
        ),
    ],
)
def test_the_data_check(component, expected):
    problem = compose_trace.data_problem(component, FRAME)
    if expected is None:
        assert problem is None, problem
    else:
        assert problem is not None and expected in problem


def test_an_upset_plot_of_non_binary_columns_is_refused():
    problem = compose_trace.data_problem(_viz("upset_plot", set_columns=["x", "y"]), FRAME)
    assert problem is not None  # the binding check or the build says so


# ---------------------------------------------------------------------------
# The API call and the fill step
# ---------------------------------------------------------------------------


def test_api_design_figures_posts_the_brief(monkeypatch):
    seen: dict[str, Any] = {}

    def post(url, headers=None, json=None, timeout=None):
        seen.update(url=url, json=json, timeout=timeout)
        return SimpleNamespace(status_code=200, text="", json=lambda: {"tabs": []})

    monkeypatch.setattr(api_calls, "get_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(api_calls, "generate_api_headers", lambda _c: {})
    out = api_calls.api_design_figures(SimpleNamespace(api_base_url="http://server"), {"tabs": []})
    assert out == {"tabs": []}
    assert seen["url"] == "http://server/depictio/api/v1/ai/design-figures"
    assert seen["json"] == {"tabs": []} and seen["timeout"] == 600.0


@pytest.mark.parametrize("status", [404, 500])
def test_api_design_figures_raises_when_the_server_refuses(monkeypatch, status):
    monkeypatch.setattr(
        api_calls,
        "get_http_client",
        lambda: SimpleNamespace(
            post=lambda *a, **k: SimpleNamespace(status_code=status, text="no")
        ),
    )
    monkeypatch.setattr(api_calls, "generate_api_headers", lambda _c: {})
    with pytest.raises(RuntimeError):
        api_calls.api_design_figures(SimpleNamespace(api_base_url="http://server"), {})


def test_the_fill_refreshes_each_fiches_question(designed):
    result, _ = designed
    path = result.template_dir / "run_trace.yaml"
    filled = _dashboard(result)
    _tab(filled)["subtitle"] = "Which amplicons lost their reads?"
    api_calls._merge_fill_step(
        result.template_dir,
        {"step": "fill", "summary": "texts written"},
        yaml.safe_dump(filled),
    )
    trace = RunTrace.from_yaml(path.read_text())
    assert trace.get("fill") is not None
    in_tab = [f for f in trace.fiches if f.tab == TAB]
    assert in_tab and {f.question for f in in_tab} == {"Which amplicons lost their reads?"}
    others = [f for f in trace.fiches if f.tab != TAB and f.question]
    assert others and all(f.question != "Which amplicons lost their reads?" for f in others)


def test_the_trace_names_a_retagged_proposal_by_the_tag_it_was_written_under(tmp_path):
    """The composer slugs the server's tag; the call and its decision must follow it."""
    server_tag = "ai-alignment-coverage-scatter_xy-1"
    answer = _answer(_proposal(_scatter(server_tag)), preferred=[server_tag])
    answer["trace_step"]["calls"][0]["components"] = [server_tag]
    answer["trace_step"]["decisions"] = [
        {"step": "figure", "subject": server_tag, "question": "q", "answer": "a", "by": "llm"}
    ]
    result = _compose(tmp_path, Designer(answer))
    written = [t for tags in _kept(result).values() for t in tags]
    assert written and written[0] != server_tag
    step = next(s for s in result.trace.steps if s.step == "figure_design")
    assert step.calls[0].components == written
    assert step.decisions[0].subject == written[0]
    tags = {c.get("tag") for c in _tab(_dashboard(result))["components"]}
    assert written[0] in tags


def _kept(result: ComposedTemplate) -> dict:
    step = next(s for s in result.trace.steps if s.step == "figure_design")
    return step.outputs["kept"]


# ---------------------------------------------------------------------------
# Display options the rows cannot support (tidy_display)
# ---------------------------------------------------------------------------


def _embedding(**config: Any) -> dict[str, Any]:
    base = {
        "viz_kind": "embedding",
        "sample_id_col": "sample",
        "dim_1_col": "pc1",
        "dim_2_col": "pc2",
        "color_col": "group",
        "show_centroids": True,
    }
    return {"component_type": "advanced_viz", "viz_kind": "embedding", "config": {**base, **config}}


def _pca_rows(groups: list[str]) -> pl.DataFrame:
    n = len(groups)
    return pl.DataFrame(
        {
            "sample": [f"s{i}" for i in range(n)],
            "pc1": [float(i) for i in range(n)],
            "pc2": [float(-i) for i in range(n)],
            "group": groups,
        }
    )


def test_centroids_of_one_sample_groups_are_turned_off():
    component = _embedding()
    fixes = compose_trace.tidy_display(component, _pca_rows(["a", "b", "c", "d"]))
    assert component["config"]["show_centroids"] is False
    assert fixes and "centroids off" in fixes[0]


def test_centroids_of_real_groups_stay():
    component = _embedding()
    fixes = compose_trace.tidy_display(component, _pca_rows(["a", "a", "a", "b", "b", "b"]))
    assert component["config"]["show_centroids"] is True
    assert fixes == []


def test_centroids_with_no_colour_column_are_turned_off():
    component = _embedding(color_col=None)
    assert compose_trace.tidy_display(component, _pca_rows(["a", "a", "a"]))
    assert component["config"]["show_centroids"] is False


def test_adjusted_options_are_recorded_on_the_figure_design_step():
    step = compose_trace.figure_design_step(
        server_step=None,
        accepted={"Quantification": ["pca"]},
        dropped=[],
        adjusted=[("Quantification", "pca", "centroids off: one sample per group")],
    )
    assert step.outputs["adjusted_locally"] == [
        {"tab": "Quantification", "figure": "pca", "change": "centroids off: one sample per group"}
    ]
    assert "1 display option(s) adjusted" in step.summary
    assert any(c.name == "display options fit the rows" and c.passed for c in step.checks)


def test_a_colour_per_row_is_dropped_and_the_tab_hue_takes_over():
    component = {
        "component_type": "advanced_viz",
        "viz_kind": "scatter_xy",
        "config": {"viz_kind": "scatter_xy", "x_col": "pc1", "y_col": "pc2", "color_col": "sample"},
    }
    fixes = compose_trace.tidy_display(component, _pca_rows(["a", "b", "c", "d"]))
    assert "color_col" not in component["config"]
    assert fixes == ["colour by sample off: every row had its own colour"]


def test_a_colour_by_group_stays():
    component = {
        "component_type": "figure",
        "dict_kwargs": {"x": "sample", "y": "pc1", "color": "group"},
    }
    assert compose_trace.tidy_display(component, _pca_rows(["a", "a", "b", "b"])) == []
    assert component["dict_kwargs"]["color"] == "group"


# ---------------------------------------------------------------------------
# The designer marks tiles the catalog placed
# ---------------------------------------------------------------------------


def _marked(component: dict[str, Any], *entries: dict[str, Any]):
    from depictio.cli.cli.utils import compose_design
    from depictio.models.dashboard_rules.figure_design import CollectionProfile, ColumnProfile

    frame = pl.DataFrame({"start": [1, 50, 100, 200], "coverage": [10.0, 300.0, 3216.0, 5000.0]})
    profile = CollectionProfile(
        DC,
        n_rows=4,
        columns={
            "start": ColumnProfile("Int64", 4, min=1, max=200),
            "coverage": ColumnProfile("Float64", 4, min=10.0, max=5000.0, median=1758.0),
        },
    )
    components = [component]
    outcome = compose_design.apply_answer(
        TAB,
        components,
        {"proposals": [], "annotated": list(entries)},
        profiles={DC: profile},
        frame_of_tag=lambda tag: frame,
        validate=lambda c: None,
        new_tag=lambda base: base,
        workflow="whatever",
    )
    return outcome, components[0]


def _bar() -> dict[str, Any]:
    return {
        "component_type": "figure",
        "tag": "coverage-bar",
        "data_collection_tag": DC,
        "visu_type": "bar",
        "dict_kwargs": {"x": "start", "y": "coverage"},
    }


def _line(**extra: Any) -> dict[str, Any]:
    return {
        "annotations": [{"kind": "line", "value": "median coverage", "source": "data"}],
        **extra,
    }


def test_the_brief_says_where_a_catalog_tile_draws_and_where_its_tool_is_documented():
    from depictio.cli.cli.utils import compose_design

    bindings = compose_design._tile_bindings(
        {**_scatter(), "_catalog_marks": [{"value": "median coverage"}]}
    )
    assert bindings == {
        "binds": {"x_col": "start", "y_col": "coverage"},
        "marks": ["median coverage"],
    }
    assert compose_design._tile_bindings(_bar()) == {"axes": {"x": "start", "y": "coverage"}}
    reading = SimpleNamespace(url="https://tool.example/docs#reading")
    collection = SimpleNamespace(outputs=[SimpleNamespace(reading=reading)], tool=None)
    assert compose_design.docs_url(collection) == "https://tool.example/docs#reading"
    tool = SimpleNamespace(homepage="https://tool.example")
    assert compose_design.docs_url(SimpleNamespace(outputs=[], tool=tool)) == "https://tool.example"


def test_a_figure_takes_a_sourced_line_on_its_axis():
    outcome, bar = _marked(_bar(), _line(tag="coverage-bar", axis="y", at=1758.0))
    assert outcome.annotated == ["coverage-bar"] and outcome.unmarked == []
    (mark,) = bar["_catalog_marks"]
    assert mark["axis"] == "y" and mark["at"] == 1758.0
    assert mark["source"] == {"type": "data", "cite": "data"}


def test_an_advanced_viz_takes_its_mark_fields_into_the_config():
    scatter = _scatter()
    outcome, tile = _marked(
        scatter,
        _line(
            tag="start-vs-coverage",
            set={"reference_line": "horizontal", "reference_value": 3216},
        ),
    )
    assert outcome.annotated == ["start-vs-coverage"]
    assert tile["config"]["reference_value"] == 3216
    assert tile["_catalog_marks"][0]["set"]["reference_value"] == 3216


def test_a_tool_default_cites_the_tools_doc():
    entry = {
        "tag": "coverage-bar",
        "axis": "y",
        "at": 30.0,
        "annotations": [{"kind": "line", "value": "30x", "source": "Tool default minimum depth"}],
        "docs_url": "https://tool.example/docs",
    }
    _, bar = _marked(_bar(), entry)
    assert bar["_catalog_marks"][0]["source"] == {
        "type": "tool_default",
        "cite": "Tool default minimum depth",
        "url": "https://tool.example/docs",
    }
    outcome, bar = _marked(_bar(), {**entry, "docs_url": None})
    assert "url" in outcome.unmarked[0][1] and "_catalog_marks" not in bar


@pytest.mark.parametrize(
    ("entry", "why"),
    [
        (_line(tag="coverage-bar", axis="y", at=10**9), "outside coverage"),
        (_line(tag="coverage-bar", axis="z", at=1), "bound axis"),
        (_line(tag="nope", axis="y", at=1), "not a tile"),
        ({"tag": "coverage-bar", "axis": "y", "at": 1, "annotations": []}, "RULES 17"),
    ],
)
def test_a_mark_off_the_data_or_without_source_leaves_the_tile_as_it_was(entry, why):
    outcome, bar = _marked(_bar(), entry)
    assert outcome.annotated == [] and why in outcome.unmarked[0][1]
    assert "_catalog_marks" not in bar


def test_a_p_threshold_must_be_a_probability():
    volcano = {
        "component_type": "advanced_viz",
        "tag": "v",
        "data_collection_tag": DC,
        "viz_kind": "volcano",
        "config": {"viz_kind": "volcano"},
    }
    outcome, tile = _marked(volcano, _line(tag="v", set={"significance_threshold": 5}))
    assert "probability" in outcome.unmarked[0][1]
    assert "significance_threshold" not in tile["config"]


def test_a_designer_mark_on_a_catalog_tile_is_traced(tmp_path, designed):
    _, first = designed
    (track,) = next(t for t in first.requests[0]["tabs"] if t["tab"] == TAB)["catalog"]
    answer = _answer(_proposal(_scatter()), preferred=["start-vs-coverage"])
    answer["tabs"][0]["annotated"] = [
        {
            "tag": track["tag"],
            "set": {"no_such_field": 1},
            "annotations": [{"kind": "line", "value": "v", "source": "data"}],
        }
    ]
    result = _compose(tmp_path, Designer(answer))
    step = result.trace.get("figure_design")
    assert step is not None
    (refused,) = step.outputs["marks_refused_locally"]
    assert refused["figure"] == track["tag"] and refused["tab"] == TAB
    assert not next(c for c in step.checks if c.name == "every designer mark fits the data").passed
    assert "annotated" not in step.outputs


def test_a_text_the_fill_wrote_reads_as_written_by_its_model(tmp_path):
    result = _compose(tmp_path, None)
    path = result.template_dir / "dashboards/composed.yaml"
    filled = _dashboard(result)
    text = next(
        c
        for t in [filled["main_dashboard"], *filled["tabs"]]
        for c in t.get("components") or []
        if c.get("component_type") == "text" and (c.get("ai_source") or {}).get("fiche")
    )
    assert text["ai_source"]["fiche"]["decided"]["by"] == "rule"
    step = {
        "step": "fill",
        "summary": "texts written",
        "calls": [
            {"agent": "llm", "model": "claude-sonnet", "role": "texts", "components": [text["tag"]]}
        ],
    }
    api_calls._merge_fill_step(result.template_dir, step, yaml.safe_dump(filled), path)
    written = _dashboard(result)
    again = next(
        c
        for t in [written["main_dashboard"], *written["tabs"]]
        for c in t.get("components") or []
        if c.get("tag") == text["tag"]
    )
    assert again["ai_source"]["fiche"]["decided"]["by"] == "llm"
    fiche = RunTrace.from_yaml((result.template_dir / "run_trace.yaml").read_text()).fiche(
        text["tag"]
    )
    assert fiche is not None and fiche.decided is not None and fiche.decided.by == "llm"


def test_a_bare_link_as_source_is_cited_by_its_site():
    from depictio.cli.cli.utils import compose_design

    url = "https://gatk.broadinstitute.org/hc/en-us/articles/360035531572"
    assert compose_design.mark_source(url) == {
        "type": "literature",
        "cite": "gatk.broadinstitute.org",
        "url": url,
    }
