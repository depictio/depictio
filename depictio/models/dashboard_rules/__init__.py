"""The dashboard authoring rules (``nf-core/RULES.md``) as a library.

``lint_dashboard`` finds what breaks them, ``repair_dashboard`` fixes what has one
right answer, ``prompt_spec`` is the digest to hand an LLM generator, and the
skeleton (``build_overview``, ``apply_child_chrome``) lays a composed dashboard out by
them, listing the parts an AI may fill as slots.
"""

from depictio.models.dashboard_rules.guidelines import prompt_spec
from depictio.models.dashboard_rules.lint import RULE_IDS, Violation, lint_dashboard
from depictio.models.dashboard_rules.repair import repair_dashboard
from depictio.models.dashboard_rules.skeleton import (
    CollectionInfo,
    HeadlineCard,
    Overview,
    RunInfo,
    SampleInfo,
    TabInfo,
    ToolInfo,
    apply_child_chrome,
    assign_groups,
    assign_hues,
    build_overview,
)

__all__ = [
    "RULE_IDS",
    "CollectionInfo",
    "HeadlineCard",
    "Overview",
    "RunInfo",
    "SampleInfo",
    "TabInfo",
    "ToolInfo",
    "Violation",
    "apply_child_chrome",
    "assign_groups",
    "assign_hues",
    "build_overview",
    "lint_dashboard",
    "prompt_spec",
    "repair_dashboard",
]
