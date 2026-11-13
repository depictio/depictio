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

Blind score
-----------
Each compared pair also gets a "blind score" from 0 to 100: how close a template composed
without the hand template's structure lands to the hand-made one. The pure functions are
``match_collections`` (hand to composed data collections: same tag, then same recipe, then
same source files, then similar columns), ``grouping_agreement`` (pair precision, recall,
F1 and adjusted Rand index of which collections share a tab), ``thin_tabs``,
``duplicate_readings``, ``kind_jaccard``, ``mechanical_titles`` and ``blind_score``, which
combines them with the weights in ``BLIND_WEIGHTS`` (they sum to 100):

* grouping F1 33: does the composer put together what a human put together
* chart kind Jaccard 15
* analysis ready 10: share of the data views the viewer's analysis mode can select from
  (``analysis_ready``), composed over hand, capped at 1
* coloured charts 5: share of charts that encode a category by colour or grouping
  (``coloured_charts``), composed over hand, capped at 1
* tab count closeness 5: ``1 - min(1, |log2(composed tabs / hand tabs)|)``
* thin tabs 10: share of composed tabs with at least 2 charts
* duplicate readings 10: full penalty at ``DUPLICATE_FULL_PENALTY`` of the charts
* mechanical card titles 10: share of cards not named like their column
* feature gaps 2: share of the hand template's features the composed one also has

Analysis ready and coloured charts are relative: a composed template that does better than the hand
one on them scores the full points, it is not punished for it. Both read a dashboard the
way the importer does (``normalise_component``): a ``use:`` handle of the catalog is
expanded, and fields a hand template spells at the top level or under ``config`` meet.
"""

from __future__ import annotations

import argparse
import json
import math
import re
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

#: Points of the blind score, summing to 100. See the module docstring.
BLIND_WEIGHTS: dict[str, float] = {
    "grouping_f1": 33,
    "kind_jaccard": 15,
    "analysis_ready": 10,
    "coloured_charts": 5,
    "tab_ratio": 5,
    "thin_tabs": 10,
    "duplicates": 10,
    "mechanical_titles": 10,
    "feature_gaps": 2,
}
#: Share of duplicated charts at which the duplicate points are all lost.
DUPLICATE_FULL_PENALTY = 0.25
#: Column Jaccard from which two collections count as the same one.
COLUMN_JACCARD_MIN = 0.6
#: A tab with fewer charts than this is thin.
THIN_TAB_CHARTS = 2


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
    add_blind_score(
        result,
        _load_yaml(Path(template_dir) / "template.yaml"),
        hand_doc,
        _load_yaml(out / "template.yaml"),
        doc,
    )
    return result


def _load_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text()) or {}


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
    add_blind_score(
        result,
        _load_yaml(template_dir / "template.yaml"),
        hand_doc,
        _load_yaml(written / "template.yaml"),
        doc,
    )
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
# Blind score
# ---------------------------------------------------------------------------


def _dcs(template: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        dc
        for wf in template.get("workflows") or []
        for dc in wf.get("data_collections") or []
        if isinstance(dc, dict) and dc.get("data_collection_tag")
    ]


def _recipe_of(dc: dict[str, Any]) -> str | None:
    recipe = ((dc.get("config") or {}).get("transform") or {}).get("recipe")
    return str(recipe) if recipe else None


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text)


def _dc_source(dc: dict[str, Any]) -> tuple[str | None, list[str]]:
    """The regex a collection scans with, and the literal relative paths it names.

    A hand template writes one regex; the composer writes an alternation of the exact
    files (``^(?:a|b)$``) or a single file name. Paths outside ``{DATA_ROOT}`` (files the
    composer generated itself) name nothing in the run and are left out.
    """
    scan = (dc.get("config") or {}).get("scan") or {}
    params = scan.get("scan_parameters") or {}
    paths: list[str] = []
    pattern = (params.get("regex_config") or {}).get("pattern")
    if pattern:
        alt = re.fullmatch(r"\^\(\?:(.*)\)\$", str(pattern))
        if alt:
            paths = [_unescape(p) for p in alt.group(1).split("|")]
        return str(pattern), paths
    filename = params.get("filename")
    if filename:
        text = str(filename)
        if text.startswith("{DATA_ROOT}/"):
            paths = [text[len("{DATA_ROOT}/") :]]
    return None, paths


def _files_match(hand: dict[str, Any], comp: dict[str, Any]) -> bool:
    """True when the two collections read the same files."""
    h_regex, h_paths = _dc_source(hand)
    c_regex, c_paths = _dc_source(comp)
    if h_regex and c_regex and h_regex == c_regex:
        return True
    if h_paths and c_paths:
        return bool(set(h_paths) & set(c_paths))
    if h_regex and c_paths:
        try:
            hits = sum(1 for p in c_paths if re.search(h_regex, p))
        except re.error:
            return False
        return hits * 2 >= len(c_paths)
    if h_paths and c_regex and not c_paths:
        try:
            return any(re.search(c_regex, p) for p in h_paths)
        except re.error:
            return False
    return False


_COL_KEYS = ("x", "y", "color", "names", "values", "z", "size", "path", "lat", "lon")


def _component_columns(c: dict[str, Any]) -> set[str]:
    cols: set[str] = set()
    if c.get("column_name"):
        cols.add(str(c["column_name"]))
    cols |= {str(x) for x in c.get("columns") or [] if isinstance(x, str)}
    kwargs = c.get("dict_kwargs") or {}
    cols |= {str(kwargs[k]) for k in _COL_KEYS if isinstance(kwargs.get(k), str)}
    cols |= {str(v) for k, v in (c.get("config") or {}).items() if k.endswith("_col") and v}
    return cols


def _referenced_columns(doc: dict[str, Any]) -> dict[str, set[str]]:
    """Columns the dashboard components read, per data collection tag."""
    out: dict[str, set[str]] = {}
    for _, comps in _tabs(doc):
        for c in comps:
            tag = c.get("data_collection_tag")
            if tag:
                out.setdefault(str(tag), set()).update(_component_columns(c))
    return out


def _declared_columns(dc: dict[str, Any]) -> set[str]:
    props = (dc.get("config") or {}).get("dc_specific_properties") or {}
    return {str(k) for k in props.get("columns_description") or {}}


def _jaccard(a: set[Any], b: set[Any]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def match_collections(
    hand_template: dict[str, Any],
    comp_template: dict[str, Any],
    hand_doc: dict[str, Any] | None = None,
    comp_doc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pair hand and composed data collections, each used once.

    Tiers, in order: identical tag; identical transform recipe; the same source files
    (see ``_files_match``); column sets with Jaccard >= ``COLUMN_JACCARD_MIN``. Columns
    are the declared ``columns_description`` when both sides have one, else the columns
    the two dashboards read from the collection (at least three on each side).
    """
    hand, comp = _dcs(hand_template), _dcs(comp_template)
    h_ref = _referenced_columns(hand_doc or {})
    c_ref = _referenced_columns(comp_doc or {})
    pairs: list[dict[str, Any]] = []
    left_h = {str(d["data_collection_tag"]): d for d in hand}
    left_c = {str(d["data_collection_tag"]): d for d in comp}

    def take(how: str, found: list[tuple[float, str, str]]) -> None:
        # strongest first; the stable sort keeps template order on ties
        for score, h, c in sorted(found, key=lambda t: -t[0]):
            if h in left_h and c in left_c:
                pairs.append({"hand": h, "composed": c, "how": how, "score": round(score, 2)})
                del left_h[h], left_c[c]

    take("tag", [(1.0, h, c) for h in left_h for c in left_c if h == c])
    take(
        "recipe",
        [
            (1.0, h, c)
            for h, hd in left_h.items()
            for c, cd in left_c.items()
            if _recipe_of(hd) and _recipe_of(hd) == _recipe_of(cd)
        ],
    )
    take(
        "files",
        [
            (1.0, h, c)
            for h, hd in left_h.items()
            for c, cd in left_c.items()
            if _files_match(hd, cd)
        ],
    )
    cols: list[tuple[float, str, str]] = []
    for h, hd in left_h.items():
        for c, cd in left_c.items():
            hc, cc = _declared_columns(hd), _declared_columns(cd)
            if not (hc and cc):
                hc, cc = h_ref.get(h, set()), c_ref.get(c, set())
            if len(hc) >= 3 and len(cc) >= 3:
                j = _jaccard(hc, cc)
                if j >= COLUMN_JACCARD_MIN:
                    cols.append((j, h, c))
    take("columns", cols)
    return {
        "pairs": pairs,
        "unmatched_hand": sorted(left_h),
        "unmatched_composed": sorted(left_c),
        "n_hand": len(hand),
        "n_composed": len(comp),
    }


def _tabs(doc: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    """(title, components) for the main tab then each child tab."""
    main, tabs = _members(doc)
    out = [(str(main.get("main_tab_name") or main.get("title") or "Overview"), main)]
    out += [(str(t.get("title") or f"Tab {i + 1}"), t) for i, t in enumerate(tabs)]
    return [
        (title, [c for c in t.get("components") or [] if isinstance(c, dict)]) for title, t in out
    ]


def collection_tabs(doc: dict[str, Any]) -> dict[str, int]:
    """Data collection tag to the index of the tab holding most of its components.

    Filters are left out (a filter bar sits where its tab is, not where its data is read)
    and so are highlights, which point at components of other tabs. A tie goes to a child
    tab over the main tab, then to the earlier tab.
    """
    counts: dict[str, Counter[int]] = {}
    for i, (_, comps) in enumerate(_tabs(doc)):
        for c in comps:
            tag = c.get("data_collection_tag")
            if tag and c.get("component_type") not in ("interactive", "highlight"):
                counts.setdefault(str(tag), Counter())[i] += 1
    return {tag: min(n, key=lambda i: (-n[i], i == 0, i)) for tag, n in counts.items()}


def adjusted_rand_index(a: list[Any], b: list[Any]) -> float:
    """Adjusted Rand index of two labelings of the same items (1.0 = same partition)."""
    n = len(a)
    if n < 2:
        return 0.0

    def comb2(x: int) -> float:
        return x * (x - 1) / 2

    table = Counter(zip(a, b, strict=True))
    sum_cells = sum(comb2(v) for v in table.values())
    sum_a = sum(comb2(v) for v in Counter(a).values())
    sum_b = sum(comb2(v) for v in Counter(b).values())
    expected = sum_a * sum_b / comb2(n)
    top = (sum_a + sum_b) / 2
    if top == expected:
        return 1.0 if sum_cells == expected else 0.0
    return (sum_cells - expected) / (top - expected)


def grouping_agreement(
    hand_tabs: dict[str, int], comp_tabs: dict[str, int], pairs: list[dict[str, Any]]
) -> dict[str, Any]:
    """Do matched collections share tabs in the composed dashboard as in the hand one.

    Looks at the matched collections present in both dashboards. Precision is the share
    of composed same-tab pairs that are also same-tab in the hand template, recall the
    reverse; the adjusted Rand index compares the two tab assignments as partitions.
    """
    both = [p for p in pairs if p["hand"] in hand_tabs and p["composed"] in comp_tabs]
    h_labels = [hand_tabs[p["hand"]] for p in both]
    c_labels = [comp_tabs[p["composed"]] for p in both]
    same_h = same_c = same_both = 0
    for i in range(len(both)):
        for j in range(i + 1, len(both)):
            h_same = h_labels[i] == h_labels[j]
            c_same = c_labels[i] == c_labels[j]
            same_h += h_same
            same_c += c_same
            same_both += h_same and c_same
    precision = same_both / same_c if same_c else (1.0 if not same_h else 0.0)
    recall = same_both / same_h if same_h else (1.0 if not same_c else 0.0)
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "collections": len(both),
        "precision": round(precision, 3),
        "recall": round(recall, 3),
        "f1": round(f1, 3),
        "ari": round(adjusted_rand_index(h_labels, c_labels), 3) if len(both) > 1 else 0.0,
    }


def tab_flows(
    hand_doc: dict[str, Any],
    comp_doc: dict[str, Any],
    hand_tabs: dict[str, int],
    comp_tabs: dict[str, int],
    pairs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """For each hand tab, the composed tabs its matched collections landed in."""
    h_titles = [t for t, _ in _tabs(hand_doc)]
    c_titles = [t for t, _ in _tabs(comp_doc)]
    flows: dict[int, Counter[str]] = {}
    for p in pairs:
        if p["hand"] in hand_tabs and p["composed"] in comp_tabs:
            flows.setdefault(hand_tabs[p["hand"]], Counter())[
                c_titles[comp_tabs[p["composed"]]]
            ] += 1
    return [
        {
            "hand_tab": h_titles[i],
            "collections": sum(land.values()),
            "composed_tabs": dict(land.most_common()),
        }
        for i, land in sorted(flows.items())
    ]


def thin_tabs(doc: dict[str, Any]) -> list[str]:
    """Titles of child tabs with fewer than ``THIN_TAB_CHARTS`` charts (cards, tables and
    text do not count; MultiQC, genome and map views do, as in the profile)."""
    return [
        title
        for title, comps in _tabs(doc)[1:]
        if sum(1 for c in comps if c.get("component_type") in CHART_TYPES) < THIN_TAB_CHARTS
    ]


def _norm_title(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _chart_title(c: dict[str, Any]) -> str:
    return str(c.get("title") or (c.get("dict_kwargs") or {}).get("title") or "")


def _chart_signature(c: dict[str, Any]) -> tuple[Any, ...] | None:
    """Kind, collection and the columns a chart reads, or None when it names none."""
    cols = sorted(_component_columns(c))
    if not cols:
        return None
    return (_kind(c), c.get("data_collection_tag"), tuple(cols))


def duplicate_readings(doc: dict[str, Any]) -> dict[str, Any]:
    """Charts of one tab that show the same reading twice.

    Two charts duplicate each other when they share kind, collection and the columns they
    read (x, y, color, ``*_col``), or when their titles match once normalised. ``count`` is
    the number of redundant charts (a group of three counts two).
    """
    examples: list[dict[str, Any]] = []
    count = 0
    for title, comps in _tabs(doc):
        charts = [c for c in comps if c.get("component_type") in ("figure", "advanced_viz")]
        parent = list(range(len(charts)))

        def find(i: int, parent: list[int] = parent) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        seen_sig: dict[Any, int] = {}
        seen_title: dict[str, int] = {}
        for i, c in enumerate(charts):
            sig, norm = _chart_signature(c), _norm_title(_chart_title(c))
            for key, seen in ((sig, seen_sig), (norm or None, seen_title)):
                if key is None:
                    continue
                if key in seen:
                    parent[find(i)] = find(seen[key])
                else:
                    seen[key] = i
        groups: dict[int, list[int]] = {}
        for i in range(len(charts)):
            groups.setdefault(find(i), []).append(i)
        for members in groups.values():
            if len(members) > 1:
                count += len(members) - 1
                examples.append(
                    {
                        "tab": title,
                        "kind": _kind(charts[members[0]]),
                        "titles": [_chart_title(charts[i]) or "(untitled)" for i in members],
                    }
                )
    return {"count": count, "examples": examples}


def kind_jaccard(hand_doc: dict[str, Any], comp_doc: dict[str, Any]) -> float:
    def kinds(doc: dict[str, Any]) -> set[str]:
        return {
            _kind(c)
            for _, comps in _tabs(doc)
            for c in comps
            if c.get("component_type") in ("figure", "advanced_viz") and ":" in _kind(c)
        }

    return round(_jaccard(kinds(hand_doc), kinds(comp_doc)), 3)


_AGG_WORDS = {
    "count", "mean", "average", "avg", "sum", "total", "median", "min", "max", "minimum",
    "maximum", "unique", "distinct", "number", "of", "nunique", "std", "top",
}  # fmt: skip


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text).lower())


def is_mechanical_title(title: str, column: str) -> bool:
    """A card title that is the column name, humanised, with or without an aggregation
    word: ``Mean depth`` for ``mean_depth``, ``Depth sum`` for ``depth``."""
    t_words, c_words = _words(title), _words(column)
    if not t_words or not c_words:
        return False
    if t_words == c_words:
        return True
    t_core = [w for w in t_words if w not in _AGG_WORDS]
    c_core = [w for w in c_words if w not in _AGG_WORDS]
    return bool(t_core) and t_core == c_core


def mechanical_titles(doc: dict[str, Any]) -> dict[str, Any]:
    """Share of titled cards whose title just restates their column."""
    cards = [
        c
        for _, comps in _tabs(doc)
        for c in comps
        if c.get("component_type") == "card" and c.get("title") and c.get("column_name")
    ]
    hits = [
        str(c["title"])
        for c in cards
        if is_mechanical_title(str(c["title"]), str(c["column_name"]))
    ]
    return {
        "cards": len(cards),
        "mechanical": len(hits),
        "fraction": round(len(hits) / len(cards), 3) if cards else 0.0,
        "examples": hits[:6],
    }


def multiqc_count(doc: dict[str, Any]) -> int:
    """MultiQC plots shown open: a plot in a collapsed section is one click away, not read."""
    main, tabs = _members(doc)
    total = 0
    for tab in [main, *tabs]:
        folded = {s.get("name") for s in tab.get("grid_sections") or [] if s.get("collapsed")}
        total += sum(
            1
            for c in tab.get("components") or []
            if isinstance(c, dict)
            and c.get("component_type") == "multiqc"
            and c.get("section") not in folded
        )
    return total


# ---------------------------------------------------------------------------
# Analysis readiness and colour (read the way the importer and the viewer do)
# ---------------------------------------------------------------------------

_USE_RENDERS: dict[str, tuple[str, dict[str, Any]]] | None = None


def _use_render(use: str) -> tuple[str, dict[str, Any]] | None:
    """(kind, inherited config) of the catalog render a ``use: <tool>/<render id>`` names."""
    global _USE_RENDERS
    if _USE_RENDERS is None:
        from depictio.models.components.advanced_viz.catalog import (
            load_catalog_entries,
            role_config_key,
        )

        _USE_RENDERS = {
            f"{entry.id}/{render.id}": (
                str(render.kind),
                {role_config_key(render.kind, role): col for role, col in render.roles.items()},
            )
            for entry in load_catalog_entries()
            for output in entry.outputs
            for render in output.renders_as
            if render.id and render.kind
        }
    return _USE_RENDERS.get(use)


def normalise_component(c: dict[str, Any]) -> dict[str, Any]:
    """A component as the viewer's metadata holds it, whatever layout the YAML used.

    An ``advanced_viz`` is expanded as the importer does: a ``use:`` handle gives the kind
    and the role bindings (``<role>_col``), the component's own ``config`` wins, and the
    kind is read from the tile, its config or the handle. A ``selection_enabled`` or
    ``selection_column`` written at the top level of a viz joins its config. Every other
    component is returned as it is.
    """
    if c.get("component_type") != "advanced_viz":
        return c
    config: dict[str, Any] = {}
    kind = c.get("viz_kind")
    rendered = _use_render(str(c["use"])) if c.get("use") else None
    if rendered:
        kind = kind or rendered[0]
        config.update(rendered[1])
    config.update(c.get("config") or {})
    kind = kind or config.get("viz_kind")
    for key in ("selection_enabled", "selection_column"):
        if key in c and key not in config:
            config[key] = c[key]
    return {**c, "viz_kind": kind or "", "config": config}


#: Kinds whose config model defaults ``selection_enabled`` to true
#: (``SELECTION_ON_BY_DEFAULT`` in packages/depictio-react-core/src/selection.ts).
SELECTION_ON_BY_DEFAULT = frozenset(
    {
        "molecule_3d",
        "msa",
        "sequence_track",
        "hmm_logo",
        "secondary_structure",
        "domain_architecture",
        "pae_matrix",
        "ramachandran",
    }
)

#: Per advanced viz kind: the config keys the selection column falls back to, in order,
#: then a literal default (None when the kind has no defensible fallback), after
#: ``selection_column`` (``named``). Kinds in ``_NO_NAMED`` ignore ``selection_column``.
_SELECTION_FALLBACKS: dict[str, tuple[tuple[str, ...], str | None]] = {
    "embedding": (("sample_id_col",), None),
    "stacked_bar": (("sample_id_col",), None),
    "manhattan": ((), None),
    "genome_view": ((), None),
    "profile": (("series_col",), None),
    "spatial_cells": (("cell_id_col",), "cell_id"),
    "scatter_xy": (("label_col",), None),
    "upset_plot": ((), None),
    "genome_chord": (("label_col",), None),
    "molecule_3d": (("position_col",), "position"),
    "sequence_track": (("position_col",), "position"),
    "hmm_logo": (("position_col",), "position"),
    "secondary_structure": (("position_col",), "position"),
    "pae_matrix": (("position_col",), "position"),
    "ramachandran": (("position_col",), "position"),
    "domain_architecture": (("label_col",), "label"),
    "allele_grid": (("allele_col",), "allele"),
    "pedigree": (("individual_col",), "individual"),
    "ranked_table": (("title_col",), "title"),
    "msa": (("seq_id_col",), "seq_id"),
    "lollipop": (("label_col", "position_col"), "position"),
    "ranked_distribution": (("feature_id_col",), "feature_id"),
}
#: Kinds that read no ``selection_column``: the protein kinds pick a position, the
#: alignment a sequence.
_NO_NAMED = frozenset(
    {
        "molecule_3d",
        "sequence_track",
        "hmm_logo",
        "secondary_structure",
        "pae_matrix",
        "ramachandran",
        "msa",
    }
)


def advanced_viz_selection_column(c: dict[str, Any]) -> str | None:
    """Python twin of ``advancedVizSelectionColumn`` (selection.ts): the column a viz emits
    its selection on, or None when it cannot emit one."""
    c = normalise_component(c)
    config = c.get("config") or {}
    kind = str(c.get("viz_kind") or "")
    enabled = config.get("selection_enabled")
    if not isinstance(enabled, bool):
        enabled = kind in SELECTION_ON_BY_DEFAULT
    if not enabled or kind not in _SELECTION_FALLBACKS:
        return None

    def column(key: str) -> str | None:
        value = config.get(key)
        return value if isinstance(value, str) and value else None

    named = None if kind in _NO_NAMED else column("selection_column")
    keys, default = _SELECTION_FALLBACKS[kind]
    return named or next((v for v in map(column, keys) if v), None) or default


def supports_selection_grouping(c: dict[str, Any]) -> bool:
    """Python twin of ``supportsSelectionGrouping`` (selection.ts) with a handler present."""
    c = normalise_component(c)
    ctype = c.get("component_type")
    if ctype == "figure":
        return bool(c.get("selection_enabled")) and c.get("visu_type") in ("scatter", "scatter_3d")
    if ctype == "table":
        return bool(c.get("row_selection_enabled"))
    if ctype == "map":
        return bool(c.get("selection_enabled")) and c.get("map_type") != "choropleth_map"
    if ctype == "image":
        return bool(c.get("image_column"))
    if ctype == "advanced_viz":
        return advanced_viz_selection_column(c) is not None
    if ctype == "jbrowse":
        return bool(c.get("selection_enabled"))
    return False


#: Components a reader can select from or compare in the analysis mode. MultiQC plots,
#: cards, filters and text are not data views a selection could come from, and a record
#: card only consumes a selection.
ANALYSIS_TYPES = ("figure", "advanced_viz", "table", "map", "image", "jbrowse")


def _is_analysis_view(c: dict[str, Any]) -> bool:
    if c.get("component_type") not in ANALYSIS_TYPES:
        return False
    return normalise_component(c).get("viz_kind") != "record_card"


def analysis_ready(doc: dict[str, Any]) -> dict[str, Any]:
    """Share of the data views (figures, advanced viz, tables, maps, images, genome
    browsers; not record cards) that the analysis mode can select from."""
    views = [c for _, comps in _tabs(doc) for c in comps if _is_analysis_view(c)]
    ready = sum(1 for c in views if supports_selection_grouping(c))
    return {
        "ready": ready,
        "total": len(views),
        "fraction": round(ready / len(views), 3) if views else 0.0,
    }


#: Advanced viz kinds that encode a category by colour or grouping whatever their config:
#: stacked bars, matrices, set intersections, mutation grids, categorical dots, flows,
#: chord links and chromosome-coloured positions.
CATEGORICAL_KINDS = frozenset(
    {
        "stacked_bar",
        "stacked_taxonomy",
        "sunburst",
        "sankey",
        "complex_heatmap",
        "upset_plot",
        "oncoplot",
        "dot_plot",
        "confusion_matrix",
        "da_barplot",
        "manhattan",
        "genome_chord",
        "allele_grid",
    }
)
#: Config keys that name the column (or switch) colouring or grouping an advanced viz.
COLOUR_ROLE_KEYS = frozenset(
    {
        "color_col",
        "colour_col",
        "color_by",
        "colour_by",
        "default_color_by",
        "default_colour_by",
        "colour_by_col",
        "color_by_columns",
        "color_intersections_by",
        "colour_by_rank",
        "extra_color_cols",
        "category_col",
        "group_col",
        "series_col",
        "set_category_column",
        "allele_group_col",
    }
)
_FIGURE_COLOUR_KWARGS = ("color", "facet_col", "facet_row", "pattern_shape")
_CODE_COLOUR = re.compile(
    r"(?<![\w.])(?:color|facet_col|facet_row|pattern_shape)\s*=\s*(?!None\b|['\"]#|['\"]rgb)"
    r"|color_discrete_map|depictio_category_colors"
)


def _truthy(value: Any) -> bool:
    return bool(value) and str(value).lower() not in ("none", "false")


def is_coloured_chart(c: dict[str, Any]) -> bool:
    """Whether a figure or advanced viz encodes a category by colour or grouping.

    A figure does when its plotly-express kwargs set ``color`` or a facet, or its code
    passes ``color=`` (not a literal colour), a facet, a colour map or the dashboard's
    category colours. An advanced viz does when its kind is in ``CATEGORICAL_KINDS`` or
    its config sets one of ``COLOUR_ROLE_KEYS``.
    """
    c = normalise_component(c)
    if c.get("component_type") == "figure":
        kwargs = c.get("dict_kwargs") or {}
        if any(_truthy(kwargs.get(k)) for k in _FIGURE_COLOUR_KWARGS):
            return True
        return bool(_CODE_COLOUR.search(str(c.get("code_content") or "")))
    kind = str(c.get("viz_kind") or "")
    if kind in CATEGORICAL_KINDS:
        return True
    config = c.get("config") or {}
    return any(_truthy(config.get(k)) for k in COLOUR_ROLE_KEYS)


def coloured_charts(doc: dict[str, Any]) -> dict[str, Any]:
    """Share of charts (figures and advanced viz, not record cards) that encode a
    category by colour or grouping."""
    charts = [
        c
        for _, comps in _tabs(doc)
        for c in comps
        if c.get("component_type") in ("figure", "advanced_viz")
        and normalise_component(c).get("viz_kind") != "record_card"
    ]
    hits = sum(1 for c in charts if is_coloured_chart(c))
    return {
        "coloured": hits,
        "total": len(charts),
        "fraction": round(hits / len(charts), 3) if charts else 0.0,
    }


def relative_share(composed: float, hand: float) -> float:
    """``composed`` over ``hand``, capped at 1; 1 when the hand template has none to match."""
    return min(1.0, composed / hand) if hand > 0 else 1.0


def blind_score(
    hand_template: dict[str, Any],
    hand_doc: dict[str, Any],
    comp_template: dict[str, Any],
    comp_doc: dict[str, Any],
    missing_features: list[str] | None = None,
    hand_feature_count: int | None = None,
) -> dict[str, Any]:
    """How close a blind composed template is to the hand-made one, 0 to 100.

    ``missing_features`` are the ``gaps`` features the hand template has and the composed
    one lacks; ``hand_feature_count`` is how many features the hand template has.
    """
    match = match_collections(hand_template, comp_template, hand_doc, comp_doc)
    h_tabs, c_tabs = collection_tabs(hand_doc), collection_tabs(comp_doc)
    group = grouping_agreement(h_tabs, c_tabs, match["pairs"])
    n_hand, n_comp = len(_tabs(hand_doc)), len(_tabs(comp_doc))
    ratio = n_comp / n_hand if n_hand else 0.0
    closeness = 1 - min(1.0, abs(math.log2(ratio))) if ratio > 0 else 0.0
    thin = thin_tabs(comp_doc)
    dups = duplicate_readings(comp_doc)
    mech = mechanical_titles(comp_doc)
    kinds = kind_jaccard(hand_doc, comp_doc)
    charts = sum(
        1
        for _, comps in _tabs(comp_doc)
        for c in comps
        if c.get("component_type") in ("figure", "advanced_viz")
    )
    child = max(1, n_comp - 1)
    dup_frac = dups["count"] / charts if charts else 0.0
    if missing_features is None or not hand_feature_count:
        feature_share = 1.0
    else:
        feature_share = 1 - len(missing_features) / hand_feature_count
    ready = {"hand": analysis_ready(hand_doc), "composed": analysis_ready(comp_doc)}
    colour = {"hand": coloured_charts(hand_doc), "composed": coloured_charts(comp_doc)}
    parts = {
        "grouping_f1": group["f1"],
        "kind_jaccard": kinds,
        "analysis_ready": relative_share(ready["composed"]["fraction"], ready["hand"]["fraction"]),
        "coloured_charts": relative_share(
            colour["composed"]["fraction"], colour["hand"]["fraction"]
        ),
        "tab_ratio": closeness,
        "thin_tabs": 1 - len(thin) / child,
        "duplicates": 1 - min(1.0, dup_frac / DUPLICATE_FULL_PENALTY),
        "mechanical_titles": 1 - mech["fraction"],
        "feature_gaps": feature_share,
    }
    score = sum(BLIND_WEIGHTS[k] * max(0.0, min(1.0, v)) for k, v in parts.items())
    return {
        "score": round(score, 1),
        "parts": {k: round(v, 3) for k, v in parts.items()},
        "matching": match
        | {
            "matched": len(match["pairs"]),
            "by_tier": dict(Counter(p["how"] for p in match["pairs"])),
        },
        "grouping": group,
        "tab_flows": tab_flows(hand_doc, comp_doc, h_tabs, c_tabs, match["pairs"]),
        "tabs": [n_hand - 1, n_comp - 1],
        "tab_ratio": round(ratio, 2),
        "thin_tabs": thin,
        "hand_thin_tabs": thin_tabs(hand_doc),
        "duplicates": dups,
        "hand_duplicates": duplicate_readings(hand_doc)["count"],
        "kind_jaccard": kinds,
        "analysis_ready": ready,
        "coloured_charts": colour,
        "mechanical_titles": mech,
        "hand_mechanical_titles": mechanical_titles(hand_doc)["fraction"],
        "multiqc": [multiqc_count(hand_doc), multiqc_count(comp_doc)],
    }


def _feature_count(profile: dict[str, Any]) -> int:
    return sum(1 for f in FEATURES if _has(profile, f))


def add_blind_score(
    result: dict[str, Any],
    hand_template: dict[str, Any],
    hand_doc: dict[str, Any],
    comp_template: dict[str, Any],
    comp_doc: dict[str, Any],
) -> None:
    result["blind"] = blind_score(
        hand_template,
        hand_doc,
        comp_template,
        comp_doc,
        result["gaps"]["features"],
        _feature_count(result["hand"]),
    )


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _short_kind(k: str) -> str:
    return k.split(":", 1)[1] if ":" in k else k


def _pct(x: float) -> str:
    return f"{round(100 * x)}%"


def blind_report_lines(ok: list[dict[str, Any]]) -> list[str]:
    """The "Blind score" section: one table, then the detail per pipeline."""
    scored = [r for r in ok if "blind" in r]
    if not scored:
        return []
    weights = ", ".join(f"{k.replace('_', ' ')} {int(v)}" for k, v in BLIND_WEIGHTS.items())
    lines = [
        "## Blind score",
        "",
        "How close the composed dashboard is to the hand-made one for the same pipeline, "
        f"0 to 100. Points: {weights}. Pair F1 and ARI measure whether collections that "
        "share a tab in the hand template share one in the composed template "
        "(matched collections only). Tabs ratio is composed over hand, main tab included. "
        "Thin is the composed tabs with fewer than 2 charts, dupes the redundant charts "
        "within a tab, mechanical the cards titled after their column. Analysis ready is the "
        "share of data views (figures, advanced viz, tables, maps, images, genome browsers) "
        "the viewer's analysis mode can select from, coloured the share of charts that "
        "encode a category by colour or grouping; both are shown hand / composed and "
        "scored as composed over hand, capped at 1.",
        "",
        "| Pipeline | Matched DCs | Pair F1 | ARI | Tabs ratio | Thin | Dupes | Kind Jaccard "
        "| Mechanical titles | Analysis ready hand / composed | Coloured hand / composed "
        "| MultiQC hand / composed | Score |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | ---: |",
    ]
    for r in sorted(scored, key=lambda r: r["pipeline"]):
        b = r["blind"]
        m, g = b["matching"], b["grouping"]
        lines.append(
            f"| {r['pipeline']} {r['version']} | {m['matched']} / {m['n_hand']} / {m['n_composed']} "
            f"| {g['f1']:.2f} | {g['ari']:.2f} | {b['tab_ratio']:.2f} | {len(b['thin_tabs'])} "
            f"| {b['duplicates']['count']} | {b['kind_jaccard']:.2f} "
            f"| {_pct(b['mechanical_titles']['fraction'])} "
            f"| {_pct(b['analysis_ready']['hand']['fraction'])} / "
            f"{_pct(b['analysis_ready']['composed']['fraction'])} "
            f"| {_pct(b['coloured_charts']['hand']['fraction'])} / "
            f"{_pct(b['coloured_charts']['composed']['fraction'])} "
            f"| {b['multiqc'][0]} / {b['multiqc'][1]} "
            f"| {b['score']:.1f} |"
        )
    lines += ["", "Matched DCs reads matched / hand / composed collections.", ""]
    for r in sorted(scored, key=lambda r: r["pipeline"]):
        b = r["blind"]
        m = b["matching"]
        lines += [
            f"### {r['pipeline']} {r['version']}",
            "",
            f"- Matching by tier: {m['by_tier'] or 'none'}. Grouping over {b['grouping']['collections']} "
            f"matched collections present in both dashboards: precision {b['grouping']['precision']:.2f}, "
            f"recall {b['grouping']['recall']:.2f}.",
            f"- Hand collections with no composed match ({len(m['unmatched_hand'])}): "
            f"{', '.join(m['unmatched_hand']) or '-'}",
            f"- Composed collections with no hand match ({len(m['unmatched_composed'])}): "
            f"{', '.join(m['unmatched_composed']) or '-'}",
            f"- Thin composed tabs: {', '.join(b['thin_tabs']) or '-'} "
            f"(hand: {', '.join(b['hand_thin_tabs']) or '-'})",
            f"- Duplicate readings in composed ({b['duplicates']['count']}, hand "
            f"{b['hand_duplicates']}):",
        ]
        for ex in b["duplicates"]["examples"][:8]:
            lines.append(
                f"  - {ex['tab']} ({_short_kind(ex['kind'])}): " + " | ".join(ex["titles"])
            )
        if not b["duplicates"]["examples"]:
            lines.append("  - none")
        mt = b["mechanical_titles"]
        lines.append(
            f"- Mechanical card titles: {mt['mechanical']} of {mt['cards']} "
            f"(hand {_pct(b['hand_mechanical_titles'])}): {', '.join(mt['examples']) or '-'}"
        )
        ar, cc = b["analysis_ready"], b["coloured_charts"]
        lines.append(
            f"- Analysis ready: hand {ar['hand']['ready']} of {ar['hand']['total']}, composed "
            f"{ar['composed']['ready']} of {ar['composed']['total']}. Coloured charts: hand "
            f"{cc['hand']['coloured']} of {cc['hand']['total']}, composed "
            f"{cc['composed']['coloured']} of {cc['composed']['total']}."
        )
        lines.append("- Hand tab to composed tabs (matched collections):")
        for flow in b["tab_flows"]:
            land = ", ".join(f"{t} x{n}" for t, n in flow["composed_tabs"].items())
            lines.append(f"  - {flow['hand_tab']} ({flow['collections']}): {land}")
        lines.append("")
    return lines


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
        *blind_report_lines(ok),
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
