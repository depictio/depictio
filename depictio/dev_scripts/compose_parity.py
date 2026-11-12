"""Compose every local run blind and compare it with its hand-made template.

For each ``<data-root>/<pipeline>/<version>/<run>`` that has a matching template in
``<projects-dir>/<pipeline>/<version>/template.yaml``, the composer writes a template
from the run's files alone (no AI, no server), then both dashboards are profiled the
same way: tabs and how they are organised, component kinds, filters, record cards,
genome views, highlights, links, recipes, lint. The report lists, per pipeline, what
the hand-made template has that the composed one lacks, and ranks those gaps across
pipelines: a gap seen on many pipelines is a rule or a catalog entry to write.

    python depictio/dev_scripts/compose_parity.py --out /tmp/parity
    python depictio/dev_scripts/compose_parity.py --only rnaseq sarek --out /tmp/parity

Writes ``report.md`` (the tables) and ``report.json`` (every profile) under ``--out``,
and each composed template under ``--out/<pipeline>-<version>-<run>/``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any

import yaml

from depictio.models.dashboard_rules.figure_design import GENOME_KINDS

DEFAULT_DATA = Path.home() / "Data" / "depictio-nfcore.local-partial-20261101"
DEFAULT_PROJECTS = Path(__file__).resolve().parents[1] / "projects" / "nf-core"
RUN_PREFERENCE = ("megatest", "test_full", "test")

CHART_TYPES = {"figure", "advanced_viz", "multiqc", "jbrowse", "map", "image"}
#: Features a reader sees, and how to tell one from a profile. A gap is a feature
#: the hand-made dashboard has and the composed one does not.
FEATURES: dict[str, str] = {
    "record_card": "a record card (one entity's page)",
    "genome_view": "a genome view or JBrowse track",
    "highlights": "Overview highlights of other tabs",
    "links": "links between collections (one filter narrows several)",
    "sliders": "range sliders on measures",
    "linked_section": "a linked multi-view section",
    "filter_bar": "a filter bar above a section",
    "filter_groups": "grouped filters",
    "question_tabs": "tabs named by question rather than pipeline stage",
    "pipeline_recipes": "pipeline-specific recipes (sample sheet parsing, tracks, joins)",
}


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def find_runs(
    data_root: Path, projects: Path, only: Iterable[str], all_runs: bool
) -> list[tuple[str, str, str, Path, Path]]:
    """(pipeline, version, run, run dir, template dir) for every run with a template."""
    wanted = set(only)
    out = []
    for pipeline in sorted(p for p in data_root.iterdir() if p.is_dir()):
        if wanted and pipeline.name not in wanted:
            continue
        for version in sorted(v for v in pipeline.iterdir() if v.is_dir()):
            template = projects / pipeline.name / version.name
            if not (template / "template.yaml").exists():
                continue
            runs = sorted(r for r in version.iterdir() if r.is_dir())
            if not all_runs:
                ranked = sorted(
                    runs,
                    key=lambda r: (
                        RUN_PREFERENCE.index(r.name) if r.name in RUN_PREFERENCE else 99,
                        r.name,
                    ),
                )
                runs = ranked[:1]
            for run in runs:
                out.append((pipeline.name, version.name, run.name, run, template))
    return out


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------


def _members(doc: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    main = doc.get("main_dashboard") or {}
    return main, [t for t in doc.get("tabs") or [] if isinstance(t, dict)]


_USE_KINDS: dict[str, str] | None = None


def _use_kind(use: str) -> str | None:
    """The advanced viz kind a ``use: <tool>/<render id>`` handle draws."""
    global _USE_KINDS
    if _USE_KINDS is None:
        from depictio.models.components.advanced_viz.catalog import load_catalog_entries

        _USE_KINDS = {
            f"{entry.id}/{render.id}": str(render.kind)
            for entry in load_catalog_entries()
            for output in entry.outputs
            for render in output.renders_as
            if render.id and render.kind
        }
    return _USE_KINDS.get(use)


def _kind(c: dict[str, Any]) -> str:
    ctype = str(c.get("component_type") or "")
    sub = c.get("viz_kind") or c.get("visu_type") or c.get("interactive_component_type")
    if ctype == "advanced_viz" and not sub and c.get("use"):
        sub = _use_kind(str(c["use"])) or f"use:{c['use']}"
    return f"{ctype}:{sub}" if sub else ctype


def _recipes(node: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "recipe" and isinstance(v, str):
                found.add(v)
            else:
                found |= _recipes(v)
    elif isinstance(node, list):
        for v in node:
            found |= _recipes(v)
    return found


def _stage_words() -> set[str]:
    try:
        from depictio.cli.cli.utils.compose import STAGE_LABELS

        labels = set(STAGE_LABELS.values())
    except Exception:  # noqa: BLE001 - a profile without stage labels still works
        labels = set()
    return {w.lower() for w in labels} | {"multiqc", "other data", "other results"}


def profile_dashboard(doc: dict[str, Any], stage_words: set[str]) -> dict[str, Any]:
    main, tabs = _members(doc)
    comps = [c for t in [main, *tabs] for c in t.get("components") or []]
    kinds = Counter(_kind(c) for c in comps)
    sections = [s for t in [main, *tabs] for s in t.get("grid_sections") or []]
    child_titles = [str(t.get("title") or "") for t in tabs]
    by_stage = [t for t in child_titles if t.lower() in stage_words]
    intros = [
        len(str(c.get("body") or ""))
        for t in tabs
        for c in (t.get("components") or [])[:2]
        if c.get("component_type") == "text"
    ]
    per_tab = []
    for t in tabs:
        tc = t.get("components") or []
        per_tab.append(
            {
                "title": t.get("title"),
                "charts": sum(1 for c in tc if c.get("component_type") in CHART_TYPES),
                "cards": sum(1 for c in tc if c.get("component_type") == "card"),
                "filters": sum(1 for c in tc if c.get("component_type") == "interactive"),
                "tables": sum(1 for c in tc if c.get("component_type") == "table"),
            }
        )
    interactive = [c for c in comps if c.get("component_type") == "interactive"]
    return {
        "tabs": len(tabs),
        "tab_titles": child_titles,
        "stage_named_tabs": len(by_stage),
        "components": len(comps),
        "charts": sum(1 for c in comps if c.get("component_type") in CHART_TYPES),
        "cards": kinds.get("card", 0),
        "tables": kinds.get("table", 0),
        "filters": len(interactive),
        "sliders": sum(
            1 for c in interactive if "Slider" in str(c.get("interactive_component_type"))
        ),
        "filter_groups": len({c.get("group") for c in interactive if c.get("group")}),
        "highlights": kinds.get("highlight", 0),
        "record_card": kinds.get("advanced_viz:record_card", 0),
        "genome_view": sum(
            n
            for k, n in kinds.items()
            if k.startswith("jbrowse") or k.split(":")[-1] in GENOME_KINDS or "genome" in k
        ),
        "linked_section": sum(1 for s in sections if s.get("display") == "linked"),
        "filter_bar": sum(1 for s in sections if s.get("display") == "strip"),
        "sections": len(sections),
        "chart_kinds": sorted(
            k for k in kinds if k.split(":")[0] in ("figure", "advanced_viz") and ":" in k
        ),
        "uses": sorted({str(c["use"]) for c in comps if c.get("use")}),
        "intro_chars": round(sum(intros) / len(intros)) if intros else 0,
        "per_tab": per_tab,
    }


def profile_template(template_yaml: Path) -> dict[str, Any]:
    data = yaml.safe_load(template_yaml.read_text()) or {}
    dcs = [dc for wf in data.get("workflows") or [] for dc in wf.get("data_collections") or []]
    recipes = _recipes(dcs)
    return {
        "collections": len(dcs),
        "links": len(data.get("links") or []),
        "recipes": sorted(recipes),
        "pipeline_recipes": sorted(r for r in recipes if r.startswith("nf-core/")),
    }


def hand_dashboard(template_dir: Path) -> dict[str, Any]:
    data = yaml.safe_load((template_dir / "template.yaml").read_text()) or {}
    files = (data.get("template") or {}).get("dashboards") or ["dashboards/base.yaml"]
    return yaml.safe_load((template_dir / files[0]).read_text()) or {}


def lint_counts(doc: dict[str, Any]) -> dict[str, int]:
    from depictio.models.dashboard_rules.lint import lint_dashboard

    try:
        found = lint_dashboard(doc)
    except Exception:  # noqa: BLE001 - a lint crash is reported, not fatal
        return {"error": -1, "warn": -1}
    levels = Counter(v.severity for v in found)
    return {"error": levels.get("error", 0), "warn": levels.get("warn", 0)}


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------


def compare_run(args: tuple[str, str, str, str, str, str]) -> dict[str, Any]:
    pipeline, version, run, run_dir, template_dir, out_root = args
    from depictio.cli.cli.utils.compose import ComposedTemplate, compose_template

    out = Path(out_root) / f"{pipeline}-{version}-{run}"
    stage_words = _stage_words()
    result: dict[str, Any] = {"pipeline": pipeline, "version": version, "run": run}
    hand_doc = hand_dashboard(Path(template_dir))
    result["hand"] = profile_dashboard(hand_doc, stage_words) | profile_template(
        Path(template_dir) / "template.yaml"
    )
    result["hand"]["lint"] = lint_counts(hand_doc)
    started = time.monotonic()
    try:
        composed = compose_template(
            run_dir,
            out,
            project_name=f"{pipeline} {version} {run}",
            pipeline_name=f"nf-core/{pipeline}",
            pipeline_version=version,
            engine="nextflow",
        )
    except Exception as exc:  # noqa: BLE001 - one failing run must not stop the bench
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc(limit=6)
        return result
    result["seconds"] = round(time.monotonic() - started, 1)
    if not isinstance(composed, ComposedTemplate):
        result["error"] = "nothing recognised: no template written"
        return result
    doc = yaml.safe_load((out / "dashboards" / "composed.yaml").read_text()) or {}
    result["composed"] = profile_dashboard(doc, stage_words) | profile_template(
        out / "template.yaml"
    )
    result["composed"]["lint"] = lint_counts(doc)
    result["composed"]["left_out"] = [f"{s.what}: {s.why}" for s in composed.composition.skipped][
        :40
    ]
    result["gaps"] = gaps(result["hand"], result["composed"])
    return result


def compare_written(
    pipeline: str, version: str, template_dir: Path, written: Path
) -> dict[str, Any]:
    """An already written template (``depictio run --compose --ai``'s) against the hand one."""
    stage_words = _stage_words()
    result: dict[str, Any] = {"pipeline": pipeline, "version": version, "run": written.name}
    hand_doc = hand_dashboard(template_dir)
    result["hand"] = profile_dashboard(hand_doc, stage_words) | profile_template(
        template_dir / "template.yaml"
    )
    result["hand"]["lint"] = lint_counts(hand_doc)
    doc = yaml.safe_load((written / "dashboards" / "composed.yaml").read_text()) or {}
    result["composed"] = profile_dashboard(doc, stage_words) | profile_template(
        written / "template.yaml"
    )
    result["composed"]["lint"] = lint_counts(doc)
    result["gaps"] = gaps(result["hand"], result["composed"])
    return result


def _has(profile: dict[str, Any], feature: str) -> bool:
    if feature == "question_tabs":
        return profile["tabs"] - profile["stage_named_tabs"] > profile["tabs"] / 2
    if feature == "pipeline_recipes":
        return bool(profile["pipeline_recipes"])
    if feature == "highlights":
        return profile["highlights"] >= 2
    return bool(profile.get(feature))


def gaps(hand: dict[str, Any], composed: dict[str, Any]) -> dict[str, Any]:
    missing = [f for f in FEATURES if _has(hand, f) and not _has(composed, f)]
    hand_kinds, comp_kinds = set(hand["chart_kinds"]), set(composed["chart_kinds"])
    hand_uses, comp_uses = set(hand["uses"]), set(composed["uses"])
    return {
        "features": missing,
        "kinds_only_in_hand": sorted(hand_kinds - comp_kinds),
        "uses_only_in_hand": sorted(hand_uses - comp_uses),
        "recipes_only_in_hand": sorted(set(hand["recipes"]) - set(composed["recipes"])),
        "tabs": [hand["tabs"], composed["tabs"]],
        "charts": [hand["charts"], composed["charts"]],
        "filters": [hand["filters"], composed["filters"]],
    }


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _short_kind(k: str) -> str:
    return k.split(":", 1)[1] if ":" in k else k


def write_report(
    results: list[dict[str, Any]],
    out: Path,
    how: str = "Composed blind (no AI) from the run's files.",
) -> Path:
    ok = [r for r in results if "gaps" in r]
    failed = [r for r in results if "error" in r]
    feature_count = Counter(f for r in ok for f in r["gaps"]["features"])
    kind_count = Counter(k for r in ok for k in r["gaps"]["kinds_only_in_hand"])
    lines = [
        "# Composed vs hand-made templates",
        "",
        f"{len(ok)} runs composed, {len(failed)} failed. {how}",
        "",
        "## Gaps across pipelines (hand has it, composed does not)",
        "",
        "| Gap | Pipelines | Which |",
        "| --- | ---: | --- |",
    ]
    for feature, n in feature_count.most_common():
        which = ", ".join(r["pipeline"] for r in ok if feature in r["gaps"]["features"])
        lines.append(f"| {FEATURES[feature]} | {n} | {which} |")
    lines += [
        "",
        "## Chart kinds only the hand-made templates use",
        "",
        "| Kind | Pipelines |",
        "| --- | ---: |",
    ]
    for kind, n in kind_count.most_common(25):
        lines.append(f"| {_short_kind(kind)} | {n} |")
    lines += [
        "",
        "## Per pipeline",
        "",
        "| Pipeline | Tabs hand / composed | Charts | Filters | Kinds hand / composed | Lint errors composed | Missing |",
        "| --- | --- | --- | --- | --- | ---: | --- |",
    ]
    for r in sorted(ok, key=lambda r: -len(r["gaps"]["features"])):
        h, c = r["hand"], r["composed"]
        lines.append(
            f"| {r['pipeline']} {r['version']} ({r['run']}) | {h['tabs']} / {c['tabs']} "
            f"| {h['charts']} / {c['charts']} | {h['filters']} / {c['filters']} "
            f"| {len(h['chart_kinds'])} / {len(c['chart_kinds'])} | {c['lint']['error']} "
            f"| {', '.join(r['gaps']['features']) or '-'} |"
        )
    lines += ["", "## Tabs side by side", ""]
    for r in sorted(ok, key=lambda r: r["pipeline"]):
        lines.append(
            f"- **{r['pipeline']}**: hand {r['hand']['tab_titles']} | composed {r['composed']['tab_titles']}"
        )
    if failed:
        lines += ["", "## Failed", ""]
        lines += [f"- {r['pipeline']} {r['version']} ({r['run']}): {r['error']}" for r in failed]
    report = out / "report.md"
    report.write_text("\n".join(lines) + "\n")
    (out / "report.json").write_text(json.dumps(results, indent=1, default=str))
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--projects-dir", type=Path, default=DEFAULT_PROJECTS)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only", nargs="*", default=[], help="pipeline names")
    parser.add_argument("--all-runs", action="store_true", help="every run, not one per version")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--timeout", type=int, default=600, help="seconds per run")
    parser.add_argument(
        "--compare",
        nargs="*",
        default=[],
        metavar="PIPELINE:VERSION:DIR",
        help="compare templates already written (e.g. by `depictio run --compose --ai`) "
        "instead of composing the runs",
    )
    ns = parser.parse_args(argv)
    ns.out.mkdir(parents=True, exist_ok=True)
    if ns.compare:
        written = []
        for spec in ns.compare:
            pipeline, version, folder = spec.split(":", 2)
            written.append(
                compare_written(
                    pipeline, version, ns.projects_dir / pipeline / version, Path(folder)
                )
            )
        print(write_report(written, ns.out, how="Templates written beforehand (--compare)."))
        return 0
    runs = find_runs(ns.data_root, ns.projects_dir, ns.only, ns.all_runs)
    print(f"{len(runs)} runs with a template", file=sys.stderr)
    jobs = [(p, v, r, str(d), str(t), str(ns.out)) for p, v, r, d, t in runs]
    results: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=ns.workers) as pool:
        futures = {pool.submit(compare_run, job): job for job in jobs}
        for future, job in futures.items():
            try:
                res = future.result(timeout=ns.timeout)
            except FutureTimeout:
                res = {"pipeline": job[0], "version": job[1], "run": job[2], "error": "timeout"}
            except Exception as exc:  # noqa: BLE001
                res = {"pipeline": job[0], "version": job[1], "run": job[2], "error": repr(exc)}
            status = res.get("error") or f"{res.get('seconds')} s"
            print(f"  {job[0]} {job[1]} {job[2]}: {status}", file=sys.stderr)
            results.append(res)
    report = write_report(results, ns.out)
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
