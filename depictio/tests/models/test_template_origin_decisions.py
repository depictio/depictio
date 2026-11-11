"""``TemplateOrigin.decisions``: stored on the project, read from ``decisions.yaml``."""

from depictio.cli.cli.utils.templates import load_template_decisions
from depictio.models.models.decisions import Decision, DecisionLog
from depictio.models.models.templates import TemplateOrigin


def _log() -> DecisionLog:
    log = DecisionLog()
    log.add("detect", "run", "Which pipeline?", "nf-core/rnaseq 3.14.0", by="rule")
    log.add(
        "slot",
        "overview.title",
        "What title?",
        "RNA-seq overview",
        by="llm",
        model="some-model",
        confidence=0.55,
        probabilities={"a": 0.55, "b": 0.45},
        reason="two plausible titles",
        cost_usd=0.002,
    )
    return log


def _origin(**extra) -> TemplateOrigin:
    return TemplateOrigin(template_id="composed/x", template_version="1", **extra)


def test_decisions_default_to_empty():
    assert _origin().decisions == []


def test_origin_round_trips_decisions():
    decisions = _log().decisions
    origin = _origin(decisions=decisions)

    dumped = origin.model_dump()
    assert dumped["decisions"][1]["confidence"] == 0.55
    restored = TemplateOrigin(**dumped)
    assert restored.decisions == decisions
    assert all(isinstance(d, Decision) for d in restored.decisions)
    assert [d.needs_review for d in restored.decisions] == [False, True]


def test_load_template_decisions_reads_the_yaml(tmp_path):
    (tmp_path / "decisions.yaml").write_text(_log().to_yaml())
    assert load_template_decisions(tmp_path) == _log().decisions


def test_load_template_decisions_is_empty_without_a_file(tmp_path):
    assert load_template_decisions(tmp_path) == []


def test_load_template_decisions_skips_a_broken_file(tmp_path):
    (tmp_path / "decisions.yaml").write_text("decisions:\n  - step: not-a-step\n")
    assert load_template_decisions(tmp_path) == []
