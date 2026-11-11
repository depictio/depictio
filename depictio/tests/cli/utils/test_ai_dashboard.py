"""`depictio ingest --ai` on a composed template: one AI tab per composed tab."""

from __future__ import annotations

import pytest
import yaml

from depictio.cli.cli.utils import ai_dashboard

COMPOSED = {
    "main_dashboard": {
        "title": "run (1.0)",
        "tab_icon": "mdi:view-dashboard-outline",
        "components": [{"component_type": "text", "tag": "intro"}],
    },
    "tabs": [
        {
            "title": "Quality control",
            "subtitle": "BUSCO, QUAST",
            "tab_icon": "mdi:check-decagram",
            "tab_icon_color": "teal",
            "components": [
                {"data_collection_tag": "busco"},
                {"data_collection_tag": "quast"},
                {"data_collection_tag": "busco"},
            ],
        },
        {"title": "Empty", "components": [{"component_type": "text"}]},
        {"title": "Annotation", "components": [{"data_collection_tag": "prokka"}]},
    ],
}

PROJECT = {
    "workflows": [
        {
            "data_collections": [
                {"data_collection_tag": "busco", "_id": "b1"},
                {"data_collection_tag": "quast", "id": "q1"},
            ]
        }
    ]
}


@pytest.fixture
def layout(tmp_path):
    path = tmp_path / "composed.yaml"
    path.write_text(yaml.safe_dump(COMPOSED))
    return ai_dashboard.tabs_layout(path)


def test_tabs_keep_their_look_and_collections(layout):
    assert layout.main.title == "run (1.0)"
    assert [t.title for t in layout.tabs] == ["Quality control", "Annotation"]
    qc = layout.tabs[0]
    assert qc.dc_tags == ["busco", "quast"]
    assert (qc.tab_icon, qc.tab_icon_color) == ("mdi:check-decagram", "teal")


def test_a_single_tab_yaml_is_refused(tmp_path):
    path = tmp_path / "flat.yaml"
    path.write_text(yaml.safe_dump({"title": "x", "components": []}))
    with pytest.raises(ValueError):
        ai_dashboard.tabs_layout(path)


def test_dc_ids_by_tag():
    assert ai_dashboard.dc_ids_by_tag(PROJECT) == {"busco": "b1", "quast": "q1"}


def test_main_tab_then_each_stage_under_it(layout, monkeypatch):
    calls = []

    def fake(config, project_id, prompt="", **fields):
        calls.append(fields)
        if fields.get("title") == "Annotation":
            raise AssertionError("a tab with no collection in the project is not generated")
        n = len(calls)
        return {"dashboard_id": f"d{n}", "title": fields["title"], "warnings": [f"w{n}"]}

    monkeypatch.setattr(ai_dashboard, "api_generate_ai_dashboard", fake)
    made = ai_dashboard.generate_ai_tabs(None, "p1", layout, {"busco": "b1", "quast": "q1"})

    assert made.main_id == "d1"
    assert "parent_dashboard_id" not in calls[0]
    assert calls[1]["parent_dashboard_id"] == "d1"
    assert calls[1]["data_collection_ids"] == ["b1", "q1"]
    assert calls[1]["tab_order"] == 1
    assert [r[1] for r in made.rows] == ["d1", "d2"]
    assert "Tab 'Annotation': none of its collections is in the project" in made.warnings
    assert "Quality control: w2" in made.warnings


def test_a_failed_stage_tab_is_a_warning(layout, monkeypatch):
    def fake(config, project_id, prompt="", **fields):
        if fields.get("parent_dashboard_id"):
            raise RuntimeError("budget")
        return {"dashboard_id": "m", "title": "run (1.0)", "warnings": []}

    monkeypatch.setattr(ai_dashboard, "api_generate_ai_dashboard", fake)
    made = ai_dashboard.generate_ai_tabs(None, "p1", layout, {"busco": "b1", "prokka": "k"})
    assert [r[1] for r in made.rows] == ["m"]
    assert any("not generated: budget" in w for w in made.warnings)


def test_a_failed_main_tab_raises(layout, monkeypatch):
    def fake(*a, **k):
        raise RuntimeError("off")

    monkeypatch.setattr(ai_dashboard, "api_generate_ai_dashboard", fake)
    with pytest.raises(RuntimeError):
        ai_dashboard.generate_ai_tabs(None, "p1", layout, {})
