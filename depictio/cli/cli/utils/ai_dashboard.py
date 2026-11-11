"""An AI-written dashboard with the shape of a template: a main tab, then one tab per stage.

When no bundled template fits a run, `depictio ingest` composes one from the
catalog. With ``--ai`` the composed template still decides what is ingested and
how the tabs split (one per pipeline stage, in pipeline order), but the AI
writes each tab: the main tab is the run's overview (key figures, findings),
each child tab covers the collections of its stage. The result hangs together
like a bundled nf-core template's dashboard, and is a draft to review.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from depictio.cli.cli.utils.api_calls import api_generate_ai_dashboard
from depictio.models.models.cli import CLIConfig


@dataclass
class TabSpec:
    """One tab of the composed dashboard: its look and the collections it reads."""

    title: str
    subtitle: str = ""
    tab_icon: str | None = None
    tab_icon_color: str | None = None
    dc_tags: list[str] = field(default_factory=list)


@dataclass
class TabsLayout:
    main: TabSpec
    tabs: list[TabSpec]


@dataclass
class GeneratedTabs:
    main_id: str
    rows: list[tuple[str, str, str]]
    warnings: list[str]


def _dc_tags(components: Any) -> list[str]:
    tags: list[str] = []
    for component in components or []:
        tag = component.get("data_collection_tag") if isinstance(component, dict) else None
        if isinstance(tag, str) and tag not in tags:
            tags.append(tag)
    return tags


def _tab(doc: dict[str, Any]) -> TabSpec:
    return TabSpec(
        title=str(doc.get("title") or "Overview"),
        subtitle=str(doc.get("subtitle") or ""),
        tab_icon=doc.get("tab_icon"),
        tab_icon_color=doc.get("tab_icon_color"),
        dc_tags=_dc_tags(doc.get("components")),
    )


def tabs_layout(dashboard_yaml: Path) -> TabsLayout:
    """The tabs of a composed (multi-tab) dashboard YAML."""
    doc = yaml.safe_load(dashboard_yaml.read_text()) or {}
    if not isinstance(doc, dict) or not isinstance(doc.get("main_dashboard"), dict):
        raise ValueError(f"{dashboard_yaml.name} is not a multi-tab dashboard")
    tabs = [_tab(t) for t in doc.get("tabs") or [] if isinstance(t, dict)]
    return TabsLayout(main=_tab(doc["main_dashboard"]), tabs=[t for t in tabs if t.dc_tags])


def dc_ids_by_tag(project: dict[str, Any]) -> dict[str, str]:
    """``data_collection_tag -> id`` for every collection of a project document."""
    ids: dict[str, str] = {}
    for workflow in project.get("workflows") or []:
        for dc in workflow.get("data_collections") or []:
            tag = dc.get("data_collection_tag")
            dc_id = dc.get("_id") or dc.get("id")
            if tag and dc_id:
                ids[str(tag)] = str(dc_id)
    return ids


def main_prompt(layout: TabsLayout) -> str:
    stages = ", ".join(t.title for t in layout.tabs) or "none"
    return (
        "The main tab of this run's dashboard, like the first tab of an nf-core template: "
        "what the run produced and whether it worked. Key figures first (one card per "
        "headline number, across all samples), then the findings, then the few figures "
        f"that back them. The other tabs go deeper, one per stage: {stages}; do not repeat them."
    )


def tab_prompt(tab: TabSpec) -> str:
    tools = f" ({tab.subtitle})" if tab.subtitle else ""
    return (
        f"The '{tab.title}' tab{tools} of this run's dashboard: what these results say per "
        "sample. A band of key figures, then one section per tool with the figures that "
        "explain them, the detail tables last and collapsed."
    )


def generate_ai_tabs(
    CLI_config: CLIConfig,
    project_id: str,
    layout: TabsLayout,
    ids_by_tag: dict[str, str],
) -> GeneratedTabs:
    """Generate the main tab, then each stage tab under it.

    The main tab failing raises (the caller falls back to the composed
    dashboard); a stage tab failing is a warning, the others still run.
    """
    main = api_generate_ai_dashboard(
        CLI_config,
        project_id,
        main_prompt(layout),
        title=layout.main.title,
        overwrite=True,
    )
    main_id = str(main["dashboard_id"])
    rows = [(main.get("title") or layout.main.title, main_id, "drafted by AI (main tab)")]
    warnings = list(main["warnings"])
    for order, tab in enumerate(layout.tabs, start=1):
        dc_ids = [ids_by_tag[t] for t in tab.dc_tags if t in ids_by_tag]
        if not dc_ids:
            warnings.append(f"Tab '{tab.title}': none of its collections is in the project")
            continue
        try:
            made = api_generate_ai_dashboard(
                CLI_config,
                project_id,
                tab_prompt(tab),
                title=tab.title,
                data_collection_ids=dc_ids,
                parent_dashboard_id=main_id,
                tab_icon=tab.tab_icon,
                tab_icon_color=tab.tab_icon_color,
                tab_order=order,
                overwrite=True,
            )
        except RuntimeError as e:
            warnings.append(f"Tab '{tab.title}' not generated: {e}")
            continue
        rows.append((f"  {made.get('title') or tab.title}", str(made["dashboard_id"]), "tab"))
        warnings += [f"{tab.title}: {w}" for w in made["warnings"]]
    return GeneratedTabs(main_id=main_id, rows=rows, warnings=warnings)
