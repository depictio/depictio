"""The rules RULES.md draws from the shipped templates, checked on every one of them.

RULES.md sections 18 to 21 and the corpus patterns of sections 3 to 5 were measured
on the latest version of each shipped nf-core template. Each rule here is one test,
parametrized over those templates. A template that does not follow a rule yet is an
expected failure, named in ``EXCEPTIONS`` with the rule: a fix needs a template version
bump (RULES 1), so it lands with that template's next change, and the ``xfail`` is
strict, so a fixed template must leave the list.

Capture rules (``template.yaml``) live here; the dashboard rules are the lint's
(``depictio.models.dashboard_rules.lint``), run over the shipped dashboards.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from depictio.models.dashboard_rules import lint_dashboard

NF_CORE_DIR = Path(__file__).resolve().parents[2] / "projects" / "nf-core"


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def _latest_template_ids() -> list[str]:
    best: dict[str, Path] = {}
    for path in NF_CORE_DIR.glob("*/*/template.yaml"):
        pipeline, version = path.parts[-3], path.parts[-2]
        if pipeline not in best or _version_key(version) > _version_key(best[pipeline].name):
            best[pipeline] = path.parent
    return sorted(f"{p.parent.name}/{p.name}" for p in best.values())


LATEST = _latest_template_ids()


def _template(template_id: str) -> dict[str, Any]:
    return yaml.safe_load((NF_CORE_DIR / template_id / "template.yaml").read_text()) or {}


def _collections(template_id: str) -> list[dict[str, Any]]:
    workflows = _template(template_id).get("workflows") or [{}]
    return list(workflows[0].get("data_collections") or [])


def _dashboards(template_id: str) -> list[dict[str, Any]]:
    folder = NF_CORE_DIR / template_id / "dashboards"
    return [yaml.safe_load(p.read_text()) or {} for p in sorted(folder.glob("base.yaml"))]


# ---------------------------------------------------------------------------
# Capture (RULES 18 to 20)
# ---------------------------------------------------------------------------


def capture_descriptions(template_id: str) -> list[str]:
    """Every collection says what it holds (RULES 18)."""
    return [
        dc["data_collection_tag"] for dc in _collections(template_id) if not dc.get("description")
    ]


def capture_columns_description(template_id: str) -> list[str]:
    """Every table collection describes its columns (RULES 18)."""
    out = []
    for dc in _collections(template_id):
        config = dc.get("config") or {}
        props = config.get("dc_specific_properties") or {}
        if config.get("type") == "Table" and not props.get("columns_description"):
            out.append(dc["data_collection_tag"])
    return out


def capture_regex_anchored(template_id: str) -> list[str]:
    """A scan regex matches the end of the path, so a sibling file does not match (RULES 18)."""
    out = []
    for dc in _collections(template_id):
        scan = (dc.get("config") or {}).get("scan") or {}
        pattern = ((scan.get("scan_parameters") or {}).get("regex_config") or {}).get("pattern")
        if pattern and not str(pattern).endswith("$"):
            out.append(f"{dc['data_collection_tag']}: {pattern}")
    return out


METATYPES = frozenset({"Metadata", "Aggregate", "Images"})


def capture_metatype_vocabulary(template_id: str) -> list[str]:
    """``metatype`` is one of a few spellings, for readers, not for behaviour (RULES 18)."""
    out = []
    for dc in _collections(template_id):
        metatype = (dc.get("config") or {}).get("metatype")
        if metatype is not None and metatype not in METATYPES:
            out.append(f"{dc['data_collection_tag']}: {metatype}")
    return out


def capture_multiqc_lists_modules(template_id: str) -> list[str]:
    """A MultiQC collection names the modules and plots its tab shows (RULES 18)."""
    out = []
    for dc in _collections(template_id):
        config = dc.get("config") or {}
        props = config.get("dc_specific_properties") or {}
        if config.get("type") == "MultiQC" and not props.get("modules"):
            out.append(dc["data_collection_tag"])
    return out


def capture_has_metadata(template_id: str) -> list[str]:
    """A template holds a ``Metadata`` collection, the sample sheet the links start from (RULES 19)."""
    metas = [
        dc
        for dc in _collections(template_id)
        if (dc.get("config") or {}).get("metatype") == "Metadata"
    ]
    return [] if metas else ["no Metadata collection"]


def capture_metadata_links_out(template_id: str) -> list[str]:
    """The sample sheet links to the collections it describes (RULES 19)."""
    metas = {
        dc["data_collection_tag"]
        for dc in _collections(template_id)
        if (dc.get("config") or {}).get("metatype") == "Metadata"
    }
    if not metas:
        return []
    sources = {link.get("source_dc_tag") for link in _template(template_id).get("links") or []}
    return [] if metas & sources else [f"no link from {sorted(metas)}"]


def capture_link_descriptions(template_id: str) -> list[str]:
    """Every link says what it joins (RULES 19)."""
    return [
        f"{link.get('source_dc_tag')} -> {link.get('target_dc_tag')}"
        for link in _template(template_id).get("links") or []
        if not link.get("description")
    ]


# ---------------------------------------------------------------------------
# Dashboard patterns of the corpus (RULES 3 to 5, 14), through the lint
# ---------------------------------------------------------------------------

CORPUS_LINT_RULES = (
    "overview.how_to_read_bare",
    "tab.strip_name",
    "tables.collapsed",
    "cards.description",
    "cards.threshold_caption_value",
    "figures.code_comment",
)


def _lint_rule(rule_id: str) -> Callable[[str], list[str]]:
    def check(template_id: str) -> list[str]:
        out: list[str] = []
        for doc in _dashboards(template_id):
            out += [str(v) for v in lint_dashboard(doc, rules={rule_id})]
        return out

    check.__name__ = f"lint_{rule_id.replace('.', '_')}"
    return check


RULES: dict[str, Callable[[str], list[str]]] = {
    "capture_descriptions": capture_descriptions,
    "capture_columns_description": capture_columns_description,
    "capture_regex_anchored": capture_regex_anchored,
    "capture_metatype_vocabulary": capture_metatype_vocabulary,
    "capture_multiqc_lists_modules": capture_multiqc_lists_modules,
    "capture_has_metadata": capture_has_metadata,
    "capture_metadata_links_out": capture_metadata_links_out,
    "capture_link_descriptions": capture_link_descriptions,
    **{rule_id: _lint_rule(rule_id) for rule_id in CORPUS_LINT_RULES},
}

#: ``rule -> {pipeline: reason}``: shipped templates that break the rule today.
EXCEPTIONS: dict[str, dict[str, str]] = {
    "capture_columns_description": {"viralmetagenome": "one table collection without columns"},
    "capture_has_metadata": {"taxprofiler": "the samplesheet collection sets no metatype"},
    "capture_metadata_links_out": {
        "funcscan": "only software_versions is Metadata; links start from screening_summary"
    },
    "capture_metatype_vocabulary": {
        "ampliseq": "spells metatype 'Aggregated'",
        "variantbenchmarking": "spells metatype 'Aggregated'",
        "viralrecon": "spells metatype 'Aggregated'",
    },
    "capture_multiqc_lists_modules": {"funcscan": "the MultiQC collection lists no modules"},
    "capture_regex_anchored": {
        "ampliseq": "a scan regex not anchored with $",
        "viralrecon": "a scan regex not anchored with $",
    },
    "cards.threshold_caption_value": {
        "differentialabundance": "a threshold caption without its cut-off",
        "proteinannotator": "a threshold caption without its cut-off",
        "quantms": "a threshold caption without its cut-off",
    },
    "figures.code_comment": {
        "ampliseq": "a code figure without its encoding comment",
        "drop": "a code figure without its encoding comment",
        "quantms": "a code figure without its encoding comment",
        "rnasplice": "a code figure without its encoding comment",
    },
    "tab.strip_name": {
        "rnavar": "a tab opens on another section than its strip",
        "scrnaseq": "'Cells in play' names the strip of Compare Selections",
    },
    "tables.collapsed": {
        "nanoseq": "a table in an open section",
        "proteinfold": "a table in an open section",
        "raredisease": "a table in an open section",
        "riboseq": "a table in an open section",
        "sarek": "the Study design table opens",
        "viralrecon": "a table in an open section",
    },
}


def _cases() -> list[Any]:
    cases = []
    for rule in RULES:
        for template_id in LATEST:
            pipeline = template_id.split("/")[0]
            reason = EXCEPTIONS.get(rule, {}).get(pipeline)
            marks = [pytest.mark.xfail(reason=reason, strict=True)] if reason else []
            cases.append(pytest.param(rule, template_id, marks=marks, id=f"{rule}-{template_id}"))
    return cases


@pytest.mark.parametrize(("rule", "template_id"), _cases())
def test_shipped_template_follows_corpus_rule(rule: str, template_id: str) -> None:
    problems = RULES[rule](template_id)
    assert problems == [], problems


def test_every_exception_names_a_shipped_template() -> None:
    pipelines = {t.split("/")[0] for t in LATEST}
    for rule, names in EXCEPTIONS.items():
        assert rule in RULES, rule
        assert set(names) <= pipelines, (rule, set(names) - pipelines)
