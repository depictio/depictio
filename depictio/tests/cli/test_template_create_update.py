"""`depictio template create | update | decisions`: templates from real runs, offline.

Runs on copies of the catalog conformance run (a few small tool outputs plus a MultiQC
report); nothing is ingested and no server is involved.
"""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest
import yaml
from rich.console import Console
from typer.testing import CliRunner

from depictio.cli.cli.commands.template import app
from depictio.cli.cli.utils.compose import ComposedTemplate, compose_template
from depictio.cli.cli.utils.decisions_report import (
    decisions_by,
    print_decisions,
    read_decisions,
)
from depictio.cli.cli.utils.template_update import (
    ColumnChange,
    TemplateDiff,
    apply_ops,
    apply_update,
    bump_version,
    diff_template,
    parse_version,
)
from depictio.models.dashboard_rules.slots import Slot, SlotSet
from depictio.models.models.decisions import DecisionLog

REPO = Path(__file__).resolve().parents[3]
CONFORMANCE = REPO / "depictio" / "projects" / "init" / "catalog_conformance" / "run_1"
runner = CliRunner()


def _copy_run(tmp_path: Path, name: str, without: tuple[str, ...] = ()) -> Path:
    run = tmp_path / name
    shutil.copytree(CONFORMANCE, run)
    for directory in without:
        shutil.rmtree(run / directory)
    return run


def _create(run: Path, out: Path, *extra: str):
    result = runner.invoke(app, ["create", str(run), "-o", str(out), *extra])
    assert result.exit_code == 0, result.output
    return result


def _tags(template_dir: Path) -> list[str]:
    doc = yaml.safe_load((template_dir / "template.yaml").read_text())
    return [d["data_collection_tag"] for d in doc["workflows"][0]["data_collections"]]


def _tab(template_dir: Path, title: str) -> dict | None:
    doc = yaml.safe_load((template_dir / "dashboards/composed.yaml").read_text())
    return next((t for t in doc["tabs"] if t["title"] == title), None)


def _composed(run: Path, out: Path) -> ComposedTemplate:
    result = compose_template(run, out_dir=out)
    assert isinstance(result, ComposedTemplate)
    return result


def _is_subsequence(small: list[str], big: list[str]) -> bool:
    it = iter(big)
    return all(line in it for line in small)


# ---------------------------------------------------------------------------
# create
# ---------------------------------------------------------------------------


def test_create_writes_a_named_versioned_template(tmp_path):
    out = tmp_path / "tpl"
    _create(CONFORMANCE, out, "--id", "my-lab/conformance")
    doc = yaml.safe_load((out / "template.yaml").read_text())
    assert doc["template"]["template_id"] == "my-lab/conformance"
    assert doc["template"]["version"] == "1.0.0"
    assert (out / "dashboards/composed.yaml").is_file()
    log = read_decisions(out)
    (decision,) = log.by_step("template")
    assert decision.subject == "my-lab/conformance" and decision.by == "user"
    # What a later update compares against.
    columns = yaml.safe_load((out / "columns.yaml").read_text())["collections"]
    assert "p_hrd" in columns["chord_prediction"]


def test_create_names_the_template_after_the_folder_by_default(tmp_path):
    out = tmp_path / "tpl"
    _create(_copy_run(tmp_path, "My Run"), out)
    doc = yaml.safe_load((out / "template.yaml").read_text())
    assert doc["template"]["template_id"] == "custom/my_run"
    (decision,) = read_decisions(out).by_step("template")
    assert decision.by == "default"


def test_create_rejects_a_malformed_id(tmp_path):
    result = runner.invoke(
        app, ["create", str(CONFORMANCE), "-o", str(tmp_path / "t"), "--id", "no spaces/please"]
    )
    assert result.exit_code == 1
    assert not (tmp_path / "t").exists()


def test_create_on_nothing_recognised_exits_without_writing(tmp_path):
    (tmp_path / "notes.md").write_text("hello")
    result = runner.invoke(app, ["create", str(tmp_path), "-o", str(tmp_path / "out")])
    assert result.exit_code == 1
    assert not (tmp_path / "out").exists()


def test_create_keeps_the_template_when_the_ai_fails(tmp_path, monkeypatch):
    from depictio.cli.cli.utils import api_calls, common

    def boom(*args, **kwargs):
        raise RuntimeError("server unreachable")

    monkeypatch.setattr(api_calls, "api_author_template", boom, raising=False)
    monkeypatch.setattr(common, "load_depictio_config", lambda **kw: object())
    out = tmp_path / "tpl"
    result = runner.invoke(app, ["create", str(CONFORMANCE), "-o", str(out), "--ai"])
    assert result.exit_code == 0, result.output
    assert "deterministic template is kept" in " ".join(result.output.split())
    assert (out / "template.yaml").is_file()


# ---------------------------------------------------------------------------
# Version bump
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, parsed",
    [("1", (1, 0, 0)), ("1.2", (1, 2, 0)), ("2.0.1", (2, 0, 1)), ("v3.1.4-b2", (3, 1, 4))],
)
def test_parse_version(raw, parsed):
    assert parse_version(raw) == parsed


@pytest.mark.parametrize(
    "diff, expected",
    [
        (TemplateDiff(added=["x"]), "2.0.0"),
        (TemplateDiff(removed=["x"]), "2.0.0"),
        (TemplateDiff(changed=[ColumnChange("x", ["c"], [])]), "2.0.0"),
        (TemplateDiff(new_unrecognised=["a.tsv"]), "1.4.2"),
        (TemplateDiff(), "1.4.2"),
    ],
)
def test_bump_version(diff, expected):
    assert bump_version("1.4.2", diff) == expected


def test_bump_version_reads_a_bare_major():
    assert bump_version("1", TemplateDiff(added=["x"])) == "2.0.0"


# ---------------------------------------------------------------------------
# update
# ---------------------------------------------------------------------------


def test_update_adds_a_collection_with_its_tiles_and_keeps_the_rest(tmp_path):
    older = _copy_run(tmp_path, "older", without=("teal",))
    tpl = tmp_path / "tpl"
    _create(older, tpl, "--id", "my-lab/conformance")
    # A human edit: a comment in each file the update touches.
    template_path = tpl / "template.yaml"
    template_path.write_text("# my edit\n" + template_path.read_text())
    dash_path = tpl / "dashboards/composed.yaml"
    text = dash_path.read_text()
    marker = "\n- title: Taxonomy & diversity"
    assert marker in text or "title: Taxonomy & diversity" in text
    dash_path.write_text(text.replace("tabs:\n", "tabs:\n# keep me\n", 1))
    before_dash = dash_path.read_text().splitlines()
    before_template = template_path.read_text().splitlines()

    out = tmp_path / "updated"
    result = runner.invoke(app, ["update", str(tpl), str(CONFORMANCE), "-o", str(out)])
    assert result.exit_code == 0, result.output

    # The input template is not touched; the output keeps every original line, in order.
    assert dash_path.read_text().splitlines() == before_dash
    assert _is_subsequence(before_dash, (out / "dashboards/composed.yaml").read_text().splitlines())
    new_template = (out / "template.yaml").read_text().splitlines()
    assert new_template[0] == "# my edit"
    assert "teal_telomere_length" in _tags(out) and "teal_telomere_length" not in _tags(tpl)
    # Only the version line changed among the original lines (the template's own path
    # moved to the new directory).
    moved = [line.replace(str(tpl.resolve()), str(out.resolve())) for line in before_template]
    assert [line.strip() for line in moved if line not in new_template] == ["version: '1.0.0'"]

    doc = yaml.safe_load((out / "template.yaml").read_text())
    assert doc["template"]["version"] == "2.0.0"
    # The TEAL tiles landed in an "Other results" tab: the older template had none, its
    # CHORD rows alone drew no figure (a tab without one is left out).
    assert _tab(tpl, "Other results") is None
    tab = _tab(out, "Other results")
    assert {c["tag"] for c in tab["components"]} >= {
        "teal-telomere-length-figure",
        "teal-telomere-length-card",
    }
    # Each new tile sits in a section the tab declares (named by the reading it
    # gives, RULES 21, or by its tool when it is a key figure).
    declared = {s["name"] for s in [*tab["grid_sections"], *tab.get("filter_sections", [])]}
    for c in tab["components"]:
        if c["tag"].startswith("teal-") and c.get("section"):
            assert c["section"] in declared, c["tag"]
    assert len({c["tag"] for c in tab["components"]}) == len(tab["components"])
    # The link of the Samples filter to the new collection came with it.
    assert any(link["target_dc_tag"] == "teal_telomere_length" for link in doc["links"])

    report = (out / "UPDATE_REPORT.md").read_text()
    assert "1.0.0 to 2.0.0" in report and "teal_telomere_length" in report
    log = read_decisions(out)
    updates = log.by_step("update")
    assert [d.subject for d in updates] == ["teal_telomere_length"]
    assert updates[0].by == "rule" and "Other results" in updates[0].answer
    assert log.by_step("template")  # the earlier log is kept


def test_update_adds_a_tab_when_the_template_has_none_for_the_stage(tmp_path):
    older = _copy_run(tmp_path, "older", without=("teal", "chord"))
    tpl = tmp_path / "tpl"
    _create(older, tpl)
    assert _tab(tpl, "Other results") is None
    out = tmp_path / "updated"
    result = runner.invoke(app, ["update", str(tpl), str(CONFORMANCE), "-o", str(out)])
    assert result.exit_code == 0, result.output
    tab = _tab(out, "Other results")
    assert tab is not None
    assert {c["data_collection_tag"] for c in tab["components"]} == {
        "chord_prediction",
        "teal_telomere_length",
    }
    # Sections the new tab's tiles name come with it.
    grid = {s["name"] for s in tab["grid_sections"]}
    assert {c["section"] for c in tab["components"] if c["component_type"] != "interactive"} <= grid
    assert "chord_prediction" in _tags(out)


def test_update_with_default_output_writes_next_to_the_template(tmp_path):
    older = _copy_run(tmp_path, "older", without=("teal",))
    tpl = tmp_path / "tpl"
    _create(older, tpl)
    result = runner.invoke(app, ["update", str(tpl), str(CONFORMANCE)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "tpl-updated" / "UPDATE_REPORT.md").is_file()
    again = runner.invoke(app, ["update", str(tpl), str(CONFORMANCE)])
    assert again.exit_code == 1  # the output exists and is not empty


def test_update_in_place(tmp_path):
    older = _copy_run(tmp_path, "older", without=("teal",))
    tpl = tmp_path / "tpl"
    _create(older, tpl)
    result = runner.invoke(app, ["update", str(tpl), str(CONFORMANCE), "--in-place"])
    assert result.exit_code == 0, result.output
    assert "teal_telomere_length" in _tags(tpl)
    assert (tpl / "UPDATE_REPORT.md").is_file()
    both = runner.invoke(
        app, ["update", str(tpl), str(CONFORMANCE), "--in-place", "-o", str(tmp_path / "x")]
    )
    assert both.exit_code == 1


def test_a_collection_the_run_lacks_is_kept_and_reported(tmp_path):
    tpl = tmp_path / "tpl"
    _create(CONFORMANCE, tpl)
    newer = _copy_run(tmp_path, "newer", without=("teal",))
    composed = _composed(newer, tmp_path / "composed")
    diff = diff_template(tpl, composed)
    assert diff.removed == ["teal_telomere_length"]
    assert diff.added == []
    out = tmp_path / "updated"
    result = apply_update(tpl, composed, diff, out)
    assert "teal_telomere_length" in _tags(out)  # kept
    assert result.new_version == "2.0.0"
    assert "absent from the run" in (out / "UPDATE_REPORT.md").read_text()


def test_a_collection_that_is_not_optional_is_marked_optional(tmp_path):
    tpl = tmp_path / "tpl"
    _create(CONFORMANCE, tpl)
    text = (tpl / "template.yaml").read_text()
    lines = text.splitlines()
    i = next(
        n for n, line in enumerate(lines) if "data_collection_tag: teal_telomere_length" in line
    )
    assert lines[i + 2].strip() == "optional: true"
    lines[i + 2] = lines[i + 2].replace("true", "false")
    (tpl / "template.yaml").write_text("\n".join(lines) + "\n")
    newer = _copy_run(tmp_path, "newer", without=("teal",))
    composed = _composed(newer, tmp_path / "composed")
    apply_update(tpl, composed, diff_template(tpl, composed), tmp_path / "updated")
    doc = yaml.safe_load((tmp_path / "updated/template.yaml").read_text())
    teal = next(
        d
        for d in doc["workflows"][0]["data_collections"]
        if d["data_collection_tag"] == "teal_telomere_length"
    )
    assert teal["optional"] is True


def _rename_column(run: Path) -> None:
    path = run / "mosdepth/amplicon/all_samples.mosdepth.coverage.tsv"
    head, _, rest = path.read_text().partition("\n")
    path.write_text(head.replace("coverage", "depth") + "\n" + rest)


def test_a_column_change_is_reported_and_is_a_major_bump(tmp_path):
    tpl = tmp_path / "tpl"
    _create(CONFORMANCE, tpl)
    newer = _copy_run(tmp_path, "newer")
    _rename_column(newer)
    composed = _composed(newer, tmp_path / "composed")
    diff = diff_template(tpl, composed)
    (change,) = diff.changed
    assert change.tag == "mosdepth_amplicon_coverage"
    assert change.added == ["depth"] and change.removed == ["coverage"]
    assert diff.breaking and bump_version("1.0.0", diff) == "2.0.0"
    result = apply_update(tpl, composed, diff, tmp_path / "updated")
    assert result.new_version == "2.0.0"
    (decision,) = [d for d in result.decisions.decisions if d.subject == change.tag]
    assert "removed coverage" in decision.answer
    # The recorded columns now describe the new run.
    sidecar = yaml.safe_load((tmp_path / "updated/columns.yaml").read_text())["collections"]
    assert "depth" in sidecar[change.tag] and "coverage" not in sidecar[change.tag]


def test_a_removed_column_is_found_without_recorded_columns(tmp_path):
    """A template not made by `create` has no columns.yaml: the columns its tiles name are checked."""
    tpl = tmp_path / "tpl"
    _create(CONFORMANCE, tpl)
    (tpl / "columns.yaml").unlink()
    newer = _copy_run(tmp_path, "newer")
    _rename_column(newer)
    diff = diff_template(tpl, _composed(newer, tmp_path / "composed"))
    (change,) = diff.changed
    assert change.removed == ["coverage"] and change.added == []


def test_a_run_matching_the_template_changes_nothing(tmp_path):
    tpl = tmp_path / "tpl"
    _create(CONFORMANCE, tpl)
    diff = diff_template(tpl, _composed(CONFORMANCE, tmp_path / "composed"))
    assert diff.is_empty and not diff.breaking
    result = runner.invoke(app, ["update", str(tpl), str(CONFORMANCE), "-o", str(tmp_path / "o")])
    assert result.exit_code == 0 and "matches the template" in " ".join(result.output.split())
    assert not (tmp_path / "o").exists()


def test_new_unrecognised_files_are_reported_without_a_bump(tmp_path):
    tpl = tmp_path / "tpl"
    _create(CONFORMANCE, tpl)
    newer = _copy_run(tmp_path, "newer")
    (newer / "stats").mkdir()
    (newer / "stats" / "per_sample.tsv").write_text(
        "sample\treads\tgc\n" + "".join(f"S{i}\t{1000 + i}\t{40 + i}\n" for i in range(8))
    )
    composed = _composed(newer, tmp_path / "composed")
    diff = diff_template(tpl, composed)
    assert diff.new_unrecognised == ["stats/per_sample.tsv"]
    assert not diff.breaking and bump_version("1.0.0", diff) == "1.0.0"
    result = apply_update(tpl, composed, diff, tmp_path / "updated")
    assert result.new_version == "1.0.0"
    assert "stats/per_sample.tsv" in (tmp_path / "updated/UPDATE_REPORT.md").read_text()


def test_new_slots_are_merged_for_the_tiles_added(tmp_path):
    older = _copy_run(tmp_path, "older", without=("teal",))
    tpl = tmp_path / "tpl"
    _create(older, tpl)
    composed = _composed(CONFORMANCE, tmp_path / "composed")
    # The slots file the composer writes beside the dashboard (when it does).
    slots = SlotSet(
        slots=[
            Slot(
                id="other.teal.caption",
                kind="short_text",
                tab="Other results",
                tag="teal-telomere-length-figure",
                field="display.caption",
                default="x",
            ),
            Slot(
                id="other.chord.caption",
                kind="short_text",
                tab="Other results",
                tag="chord-prediction-card",
                field="display.caption",
                default="x",
            ),
        ]
    )
    (composed.template_dir / "slots.yaml").write_text(slots.to_yaml())
    result = apply_update(tpl, composed, diff_template(tpl, composed), tmp_path / "updated")
    # Only the slot of a tile that is new; the chord tile was in the template already.
    assert result.slot_ids == ["other.teal.caption"]
    merged = SlotSet.from_yaml((tmp_path / "updated/slots.yaml").read_text())
    # The template's own slots (written by the composer) stay, the new one is appended.
    ids = [s.id for s in merged.slots]
    assert ids[-1] == "other.teal.caption"
    assert "other.chord.caption" not in ids


def test_update_ai_is_skipped_when_there_is_no_new_slot(tmp_path, monkeypatch):
    from depictio.cli.cli.utils import api_calls

    called = []
    monkeypatch.setattr(
        api_calls, "api_author_template", lambda *a, **k: called.append(k), raising=False
    )
    older = _copy_run(tmp_path, "older", without=("teal",))
    tpl = tmp_path / "tpl"
    _create(older, tpl)
    result = runner.invoke(
        app, ["update", str(tpl), str(CONFORMANCE), "-o", str(tmp_path / "o"), "--ai"]
    )
    assert result.exit_code == 0, result.output
    assert not called


# ---------------------------------------------------------------------------
# Editing YAML without losing comments
# ---------------------------------------------------------------------------

SAMPLE = """\
# header
template:
  version: "1"   # revision
items:
- name: a   # first
  tags:
  - x
  - y   # last

# about links
links:
- id: 1
"""


def test_apply_ops_inserts_text_and_keeps_comments(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text(SAMPLE)
    kept = apply_ops(
        path,
        [
            ("append", ["items", 0, "tags"], ["z"]),
            ("append", ["items"], [{"name": "b"}]),
            ("append", ["links"], [{"id": 2}]),
            ("set", ["template", "version"], "2.0.0"),
            ("set", ["items", 0, "optional"], True),
        ],
    )
    assert kept
    text = path.read_text()
    assert "# header" in text and "# first" in text and "# last" in text and "# about links" in text
    data = yaml.safe_load(text)
    assert data["items"][0]["tags"] == ["x", "y", "z"]
    assert data["items"][0]["optional"] is True
    assert [i["name"] for i in data["items"]] == ["a", "b"]
    assert [link["id"] for link in data["links"]] == [1, 2]
    assert data["template"]["version"] == "2.0.0"


def test_apply_ops_creates_a_missing_sequence(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text("name: x\n")
    assert apply_ops(path, [("append", ["links"], [{"id": 1}])])
    assert yaml.safe_load(path.read_text()) == {"name": "x", "links": [{"id": 1}]}


def test_apply_ops_rewrites_the_file_when_a_text_edit_is_impossible(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text("# gone\nitems: [a, b]\n")
    assert apply_ops(path, [("append", ["items"], ["c"])]) is False
    assert yaml.safe_load(path.read_text()) == {"items": ["a", "b", "c"]}


# ---------------------------------------------------------------------------
# Decisions report
# ---------------------------------------------------------------------------


def _log() -> DecisionLog:
    log = DecisionLog()
    log.add("detect", "bacass", "Which pipeline?", "nf-core/bacass", by="rule")
    log.add("tabs", "qc", "Where?", "Quality control", by="jev", confidence=0.95)
    log.add("slot", "tab.qc.intro", "Intro?", "A short intro", by="llm", confidence=0.4)
    log.add("slot", "overview.kf.1", "Which card?", "median", by="default", reason="LLM failed")
    return log


def _render(log: DecisionLog, **kwargs) -> str:
    buffer = io.StringIO()
    print_decisions(log, console=Console(file=buffer, width=140), **kwargs)
    return buffer.getvalue()


def test_decisions_by_counts_each_source():
    assert decisions_by(_log()) == {"rule": 1, "jev": 1, "llm": 1, "default": 1}


def test_print_decisions_lists_the_ones_to_review():
    text = _render(_log())
    assert "4 (1 by rule, 1 by jev, 1 by llm, 1 by default)" in text
    assert "tab.qc.intro" in text and "overview.kf.1" in text and "0.40" in text
    assert "bacass" not in text  # a sure rule decision is not a review item


def test_print_decisions_all():
    text = _render(_log(), all_decisions=True)
    assert "bacass" in text and "nf-core/bacass" in text and "2 to review" in text


def test_print_decisions_empty_and_nothing_to_review():
    assert "No decisions recorded" in _render(DecisionLog())
    sure = DecisionLog()
    sure.add("detect", "x", "q", "a", by="rule")
    assert "Nothing to review" in _render(sure)


def test_decisions_command_reads_a_directory_or_a_file(tmp_path):
    (tmp_path / "decisions.yaml").write_text(_log().to_yaml())
    for source in (tmp_path, tmp_path / "decisions.yaml"):
        everything = runner.invoke(app, ["decisions", str(source)])
        assert everything.exit_code == 0, everything.output
        assert "nf-core/bacass" in everything.output
        review = runner.invoke(app, ["decisions", str(source), "--review"])
        assert review.exit_code == 0
        assert "overview.kf.1" in review.output and "nf-core/bacass" not in review.output


def test_decisions_command_on_a_missing_path_or_a_bad_file(tmp_path):
    assert runner.invoke(app, ["decisions", str(tmp_path / "nope")]).exit_code == 1
    bad = tmp_path / "decisions.yaml"
    bad.write_text("decisions: [{step: nonsense}]\n")
    assert runner.invoke(app, ["decisions", str(bad)]).exit_code == 1
