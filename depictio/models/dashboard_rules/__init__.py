"""The dashboard authoring rules (``nf-core/RULES.md``) as a library.

``lint_dashboard`` finds what breaks them, ``repair_dashboard`` fixes what has one
right answer, ``prompt_spec`` is the digest to hand an LLM generator.
"""

from depictio.models.dashboard_rules.guidelines import prompt_spec
from depictio.models.dashboard_rules.lint import RULE_IDS, Violation, lint_dashboard
from depictio.models.dashboard_rules.repair import repair_dashboard

__all__ = ["RULE_IDS", "Violation", "lint_dashboard", "prompt_spec", "repair_dashboard"]
