"""Update a template from a new run: diff, then add what is new and leave the rest alone.

``depictio template update <template> <run>`` composes the run offline (the same
composition ``template create`` writes), compares it with the existing template and
applies only the differences:

* a data collection the run has and the template lacks is added to ``template.yaml``,
  with the catalog tiles of its composed tab (appended to the tab of its stage, or a
  new tab when the template has none for that stage);
* a data collection the template has and the run lacks is kept, marked optional;
* a collection whose columns changed is reported;
* tabular files nothing recognised that the template has not seen are listed.

Existing dashboards and human edits are not touched: changes go in as text insertions,
so comments and formatting survive (a file the insertion cannot be done in is rewritten
whole, and the report says so). The version is bumped by the template semver rules
(``depictio/projects/nf-core/RULES.md``).

The functions here are pure (files in, files out): no server is involved.
"""

from __future__ import annotations

import copy
import re
import shutil
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

import yaml

from depictio.models.dashboard_rules.slots import SlotSet
from depictio.models.models.decisions import DecisionLog

if TYPE_CHECKING:
    from depictio.cli.cli.utils.compose import ComposedTemplate

COLUMNS_FILE = "columns.yaml"
UPDATE_REPORT = "UPDATE_REPORT.md"
# Derived from the samples of the run they were composed for: refreshed by `template
# create`, never by an update.
AUX_COLLECTIONS = frozenset({"general_stats", "samples"})
# dict_kwargs / config keys whose string values name columns.
_COLUMN_KEYS = frozenset(
    {
        "x",
        "y",
        "z",
        "color",
        "hover_name",
        "facet_col",
        "facet_row",
        "size",
        "symbol",
        "text",
        "names",
        "values",
        "line_group",
        "animation_frame",
        "column_name",
    }
)
_VERSION_RE = re.compile(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")


# ---------------------------------------------------------------------------
# Diff
# ---------------------------------------------------------------------------


@dataclass
class ColumnChange:
    tag: str
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


@dataclass
class TemplateDiff:
    """What a new run has that a template does not, and the other way round."""

    added: list[str] = field(default_factory=list)  # in the run, not in the template
    removed: list[str] = field(default_factory=list)  # in the template, absent from the run
    changed: list[ColumnChange] = field(default_factory=list)
    new_unrecognised: list[str] = field(default_factory=list)  # tabular files new since
    unchecked: list[str] = field(default_factory=list)  # derived tags the run cannot confirm
    stages: dict[str, str] = field(default_factory=dict)  # added tag -> stage

    @property
    def breaking(self) -> bool:
        """A collection or a column changed: the project must be ingested again (major)."""
        return bool(self.added or self.removed or self.changed)

    @property
    def is_empty(self) -> bool:
        return not (self.breaking or self.new_unrecognised)


def parse_version(version: Any) -> tuple[int, int, int]:
    """``'1'`` -> (1, 0, 0), ``'1.2'`` -> (1, 2, 0), ``'1.2.3-b1'`` -> (1, 2, 3); else (0, 0, 0)."""
    match = _VERSION_RE.match(str(version))
    if not match:
        return (0, 0, 0)
    major, minor, patch = (int(g) if g else 0 for g in match.groups())
    return (major, minor, patch)


def bump_version(version: Any, diff: TemplateDiff) -> str:
    """The version after ``diff``, by the template semver rules.

    Major when a data collection or a column changed (added, removed, retyped): the
    project must be ingested again. An update never edits the dashboards of an existing
    collection and only adds tiles for collections it adds, so it has no minor or patch
    case: with no collection or column change the version is returned as it was.
    """
    major, minor, patch = parse_version(version)
    if diff.breaking:
        return f"{major + 1}.0.0"
    return f"{major}.{minor}.{patch}"


def _tags_of(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Data collection entries by tag, over every workflow of a template document."""
    out: dict[str, dict[str, Any]] = {}
    for workflow in doc.get("workflows") or []:
        for dc in workflow.get("data_collections") or []:
            if isinstance(dc, dict) and dc.get("data_collection_tag"):
                out.setdefault(dc["data_collection_tag"], dc)
    return out


def _load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text()) or {}


def _dashboard_docs(template_dir: Path, doc: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """(relative path, parsed document) of the dashboards a template lists."""
    out = []
    for rel in (doc.get("template") or {}).get("dashboards") or []:
        path = template_dir / rel
        if path.is_file():
            parsed = _load_yaml(path)
            if isinstance(parsed, dict):
                out.append((str(rel), parsed))
    return out


def tabs_of(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """The tabs of a dashboard document, the main tab first."""
    main = doc.get("main_dashboard")
    if isinstance(main, dict):
        return [main, *[t for t in doc.get("tabs") or [] if isinstance(t, dict)]]
    return [doc]


def referenced_columns(docs: Sequence[dict[str, Any]]) -> dict[str, set[str]]:
    """Per data collection tag, the columns its dashboard components name."""
    out: dict[str, set[str]] = {}

    def collect(value: Any, into: set[str]) -> None:
        if isinstance(value, str):
            if value and "{" not in value:
                into.add(value)
        elif isinstance(value, list):
            for item in value:
                collect(item, into)

    for doc in docs:
        for tab in tabs_of(doc):
            for component in tab.get("components") or []:
                if not isinstance(component, dict):
                    continue
                tag = component.get("data_collection_tag")
                if not tag:
                    continue
                into = out.setdefault(tag, set())
                collect(component.get("column_name"), into)
                for holder in ("dict_kwargs", "config"):
                    block = component.get(holder)
                    if isinstance(block, dict):
                        for key, value in block.items():
                            if key in _COLUMN_KEYS:
                                collect(value, into)
    return out


def _declared_columns(entry: dict[str, Any]) -> set[str]:
    properties = (entry.get("config") or {}).get("dc_specific_properties") or {}
    described = properties.get("columns_description")
    return {str(k) for k in described} if isinstance(described, dict) else set()


def read_columns_sidecar(template_dir: Path) -> dict[str, dict[str, str]]:
    path = template_dir / COLUMNS_FILE
    if not path.is_file():
        return {}
    data = _load_yaml(path)
    return {
        str(tag): {str(c): str(t) for c, t in cols.items()}
        for tag, cols in (data.get("collections") or {}).items()
        if isinstance(cols, dict)
    }


def write_columns_sidecar(template_dir: Path, columns: dict[str, dict[str, str]]) -> None:
    """Record each collection's columns, so a later update can tell what changed."""
    path = template_dir / COLUMNS_FILE
    path.write_text(
        "# Columns of each data collection when the template was composed or last updated,\n"
        "# read by `depictio template update` to tell which columns changed.\n"
        + yaml.safe_dump({"collections": columns}, sort_keys=True, allow_unicode=True)
    )


def _scan_matcher(entry: dict[str, Any]):
    """A predicate over run-relative paths for what a collection scans; None if unknowable.

    A single-file scan names its path under ``{DATA_ROOT}``. A recursive scan matches
    the file name, and the path too when the pattern spells one (``re.match``, as the
    scan does).
    """
    params = ((entry.get("config") or {}).get("scan") or {}).get("scan_parameters") or {}
    filename = params.get("filename")
    if isinstance(filename, str):
        prefix = "{DATA_ROOT}/"
        if not filename.startswith(prefix) or "{" in filename[len(prefix) :]:
            return None
        target = filename[len(prefix) :]
        return lambda path: path == target
    pattern = (params.get("regex_config") or {}).get("pattern")
    if isinstance(pattern, str) and "{" not in pattern:
        try:
            regex = re.compile(pattern)
        except re.error:
            return None
        spells_path = "/" in pattern
        return lambda path: bool(
            regex.match(path.rsplit("/", 1)[-1]) or (spells_path and regex.match(path))
        )
    return None


def _scan_present(entry: dict[str, Any], files: Sequence[str]) -> bool | None:
    """Whether the files a collection scans exist in the run; None when it cannot be told."""
    matcher = _scan_matcher(entry)
    return None if matcher is None else any(matcher(f) for f in files)


def diff_template(template_dir: str | Path, composed: ComposedTemplate) -> TemplateDiff:
    """Compare a template with the composition of a new run.

    Added and removed are by data collection tag (the auxiliary ``general_stats`` and
    ``samples`` collections are left out). A template collection absent from the
    composition counts as removed only when the files it scans are missing from the
    run, or when it is a plain table read nowhere in it: a collection derived by a
    recipe the catalog does not know cannot be confirmed either way (``unchecked``).
    A column change needs the columns the template was composed with
    (``columns.yaml``); without it, the columns the template's dashboards name are
    checked against the run's, which finds removed columns only.
    """
    from depictio.cli.cli.utils.compose import walk

    template_dir = Path(template_dir)
    template_doc = _load_yaml(template_dir / "template.yaml")
    template_tags = _tags_of(template_doc)
    composed_doc = _load_yaml(composed.template_dir / "template.yaml")
    composed_tags = _tags_of(composed_doc)
    by_tag = {c.tag: c for c in composed.composition.collections}
    files = walk(composed.composition.data_root)

    diff = TemplateDiff()
    for tag in composed_tags:
        if tag not in AUX_COLLECTIONS and tag not in template_tags:
            diff.added.append(tag)
            diff.stages[tag] = by_tag[tag].stage if tag in by_tag else "other"
    for tag, entry in template_tags.items():
        if tag in AUX_COLLECTIONS or tag in composed_tags:
            continue
        if (entry.get("config") or {}).get("source") == "transformed":
            diff.unchecked.append(tag)
            continue
        present = _scan_present(entry, files)
        if present is False:
            diff.removed.append(tag)
        elif present is None:
            diff.unchecked.append(tag)

    # Columns.
    sidecar = read_columns_sidecar(template_dir)
    referenced = referenced_columns([d for _, d in _dashboard_docs(template_dir, template_doc)])
    for tag, entry in template_tags.items():
        collection = by_tag.get(tag)
        if tag in AUX_COLLECTIONS or collection is None or not collection.columns:
            continue
        now = set(collection.columns)
        if tag in sidecar:
            before = set(sidecar[tag])
            change = ColumnChange(tag, sorted(now - before), sorted(before - now))
        else:
            named = (referenced.get(tag, set()) | _declared_columns(entry)) - {
                "sample",
                "samples",
            }
            change = ColumnChange(tag, [], sorted(named - now))
        if change.added or change.removed:
            diff.changed.append(change)

    known = {
        f.get("path") for f in (template_doc.get("template") or {}).get("unrecognised_files") or []
    }
    included = {f for c in composed.composition.collections for f in c.files}
    matchers = [m for m in map(_scan_matcher, template_tags.values()) if m is not None]
    for proposal in composed.composition.unrecognised:
        path = proposal.get("path")
        group = proposal.get("_group")
        group_files = list(getattr(group, "files", None) or [path])
        if (
            path
            and path not in known
            and not proposal.get("_include")
            and path not in included
            and not any(m(f) for m in matchers for f in group_files)
        ):
            diff.new_unrecognised.append(path)
    return diff


# ---------------------------------------------------------------------------
# Editing YAML files without losing their comments
# ---------------------------------------------------------------------------

Op = tuple[str, list[Any], Any]  # ("append", path-to-sequence, items) | ("set", path, value)


class _Unsupported(Exception):
    """The text of a file cannot take this edit by insertion."""


def _child(node: yaml.Node | None, key: Any) -> tuple[yaml.Node | None, yaml.Node | None]:
    """(key node, value node) of ``key`` in a mapping, or (None, item) of an index."""
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            if getattr(k, "value", None) == key:
                return k, v
        return None, None
    if isinstance(node, yaml.SequenceNode) and isinstance(key, int) and key < len(node.value):
        return None, node.value[key]
    return None, None


def _dump_block(data: Any) -> str:
    from depictio.cli.cli.utils.compose import _dump

    return _dump(data)


def _insert_after_content(text: str, end_line: int, block: str) -> str:
    """Insert ``block`` after the last content line before ``end_line`` (0-based)."""
    lines = text.splitlines(keepends=True)
    i = min(end_line, len(lines)) - 1
    while i >= 0 and (not lines[i].strip() or lines[i].lstrip().startswith("#")):
        i -= 1
    if i >= 0 and not lines[i].endswith("\n"):
        lines[i] += "\n"
    lines[i + 1 : i + 1] = [block if block.endswith("\n") else block + "\n"]
    return "".join(lines)


def _indent(block: str, col: int) -> str:
    pad = " " * col
    return "".join(pad + line if line.strip() else line for line in block.splitlines(keepends=True))


def _scalar_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def _walk_path(root: yaml.Node, path: Sequence[Any]) -> yaml.Node:
    node: yaml.Node | None = root
    for key in path:
        _, node = _child(node, key)
        if node is None:
            raise _Unsupported(f"no {key!r} in the document")
    return node


def _text_op(text: str, op: Op) -> str:
    kind, path, payload = op
    root = yaml.compose(text)
    if not isinstance(root, yaml.MappingNode) or root.flow_style:
        raise _Unsupported("not a block mapping")
    parent = _walk_path(root, path[:-1])
    if not isinstance(parent, yaml.MappingNode) or parent.flow_style or not parent.value:
        raise _Unsupported("parent is not a block mapping")
    key = path[-1]
    key_node, node = _child(parent, key)
    col = parent.value[0][0].start_mark.column
    if kind == "set":
        if node is None:
            block = _indent(f"{key}: {_scalar_text(payload)}\n", col)
            return _insert_after_content(text, parent.end_mark.line, block)
        if not isinstance(node, yaml.ScalarNode):
            raise _Unsupported("not a scalar")
        return text[: node.start_mark.index] + _scalar_text(payload) + text[node.end_mark.index :]
    # append
    items = list(payload)
    if node is None:
        block = _indent(f"{key}:\n" + _dump_block(items), col)
        return _insert_after_content(text, parent.end_mark.line, block)
    if not isinstance(node, yaml.SequenceNode) or node.flow_style or not node.value:
        raise _Unsupported("not a block sequence")
    block = _indent(_dump_block(items), node.start_mark.column)
    return _insert_after_content(text, node.end_mark.line, block)


def _data_op(doc: dict[str, Any], op: Op) -> None:
    kind, path, payload = op
    node: Any = doc
    for key in path[:-1]:
        node = node[key]
    last = path[-1]
    if kind == "set":
        node[last] = payload
        return
    if not isinstance(node.get(last), list):
        node[last] = []
    node[last].extend(copy.deepcopy(list(payload)))


def apply_ops(path: Path, ops: Sequence[Op]) -> bool:
    """Apply ``ops`` to a YAML file; True when its comments and formatting were kept.

    Each op is a text insertion; when one cannot be done that way the whole file is
    parsed, edited and written again (comments lost) and False is returned.
    """
    if not ops:
        return True
    text = path.read_text()
    try:
        for op in ops:
            text = _text_op(text, op)
        yaml.safe_load(text)  # what was inserted must still parse
        path.write_text(text)
        return True
    except (_Unsupported, yaml.YAMLError):
        pass
    doc = yaml.safe_load(path.read_text()) or {}
    for op in ops:
        _data_op(doc, op)
    path.write_text(_dump_block(doc))
    return False


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------


@dataclass
class UpdateResult:
    template_dir: Path
    old_version: str
    new_version: str
    diff: TemplateDiff
    tiles: dict[str, list[str]] = field(default_factory=dict)  # tab title -> component tags
    placed: dict[str, str] = field(default_factory=dict)  # added collection tag -> tab title
    new_tabs: list[str] = field(default_factory=list)
    slot_ids: list[str] = field(default_factory=list)  # new slots, for an AI filler
    rewritten: list[str] = field(default_factory=list)  # files whose comments were lost
    notes: list[str] = field(default_factory=list)
    decisions: DecisionLog = field(default_factory=DecisionLog)
    report: Path | None = None


def _stage_of_tabs(tab: dict[str, Any], tag_stage: dict[str, str]) -> Counter[str]:
    return Counter(
        tag_stage[c["data_collection_tag"]]
        for c in tab.get("components") or []
        if isinstance(c, dict) and c.get("data_collection_tag") in tag_stage
    )


def _pick_tab(
    title: str,
    stage: str | None,
    candidates: list[tuple[int, int, dict[str, Any]]],
    tag_stage: dict[str, str],
) -> tuple[int, int, dict[str, Any]] | None:
    """The template tab that takes a composed tab's tiles: same title, else same stage."""
    for cand in candidates:
        if str(cand[2].get("title", "")).strip().lower() == title.strip().lower():
            return cand
    if stage:
        best = max(candidates, key=lambda c: _stage_of_tabs(c[2], tag_stage)[stage], default=None)
        if best is not None and _stage_of_tabs(best[2], tag_stage)[stage] > 0:
            return best
    return None


def _section_names(components: Sequence[dict[str, Any]]) -> tuple[set[str], set[str]]:
    grid, filt = set(), set()
    for c in components:
        section = c.get("section")
        if section:
            (filt if c.get("component_type") == "interactive" else grid).add(section)
    return grid, filt


def _missing_sections(
    composed_tab: dict[str, Any], target: dict[str, Any] | None, names: set[str], key: str
) -> list[dict[str, Any]]:
    have = {s.get("name") for s in (target or {}).get(key) or [] if isinstance(s, dict)}
    return [
        copy.deepcopy(s)
        for s in composed_tab.get(key) or []
        if isinstance(s, dict) and s.get("name") in names and s.get("name") not in have
    ]


def _plan_dashboards(
    template_dir: Path,
    template_doc: dict[str, Any],
    composed: ComposedTemplate,
    diff: TemplateDiff,
    workflow_name: str | None,
    result: UpdateResult,
) -> tuple[dict[str, list[Op]], list[tuple[str, str | None, dict[str, Any]]]]:
    """Dashboard ops per file, and the (composed tab, target tab) of each tile move."""
    composed_doc = _load_yaml(composed.template_dir / "template.yaml")
    composed_docs = _dashboard_docs(composed.template_dir, composed_doc)
    template_docs = _dashboard_docs(template_dir, template_doc)
    tag_stage = {c.tag: c.stage for c in composed.composition.collections}
    added = set(diff.added)
    existing_tags = {
        c.get("tag")
        for _, d in template_docs
        for tab in tabs_of(d)
        for c in tab.get("components") or []
        if isinstance(c, dict)
    }

    ops: dict[str, list[Op]] = {}
    moves: list[tuple[str, str | None, dict[str, Any]]] = []
    if not template_docs:
        result.notes.append("The template lists no dashboard: no tile was added.")
        return ops, moves

    # Non-main tabs of the template: (file index, tab index in doc["tabs"], tab).
    candidates = [
        (fi, ti, tab)
        for fi, (_, doc) in enumerate(template_docs)
        for ti, tab in enumerate(doc.get("tabs") or [])
        if isinstance(tab, dict) and isinstance(doc.get("main_dashboard"), dict)
    ]
    tab_orders = [
        int(t["tab_order"])
        for _, _, t in candidates
        if str(t.get("tab_order", "")).strip().isdigit()
    ]
    multi_tab_file = next(
        (
            fi
            for fi, (_, d) in enumerate(template_docs)
            if isinstance(d.get("main_dashboard"), dict)
        ),
        None,
    )

    new_tab_count = 0
    for _, cdoc in composed_docs:
        for ctab in tabs_of(cdoc)[1:] if isinstance(cdoc.get("main_dashboard"), dict) else []:
            fresh = [
                copy.deepcopy(c)
                for c in ctab.get("components") or []
                if isinstance(c, dict)
                and c.get("data_collection_tag") in added
                and c.get("tag") not in existing_tags
            ]
            if not fresh:
                continue
            for c in fresh:
                if workflow_name and "workflow_tag" in c:
                    c["workflow_tag"] = workflow_name
            title = str(ctab.get("title", ""))
            stage = Counter(tag_stage.get(c["data_collection_tag"]) for c in fresh).most_common(1)[
                0
            ][0]
            grid_names, filter_names = _section_names(fresh)
            target = _pick_tab(title, stage, candidates, tag_stage)
            if target is not None:
                fi, ti, tab = target
                file = template_docs[fi][0]
                base = ["tabs", ti]
                ops.setdefault(file, []).append(("append", [*base, "components"], fresh))
                for key, names in (
                    ("grid_sections", grid_names),
                    ("filter_sections", filter_names),
                ):
                    missing = _missing_sections(ctab, tab, names, key)
                    if missing:
                        ops[file].append(("append", [*base, key], missing))
                result.tiles.setdefault(str(tab.get("title", title)), []).extend(
                    c["tag"] for c in fresh
                )
                result.placed.update(
                    {c["data_collection_tag"]: str(tab.get("title", title)) for c in fresh}
                )
                moves.append((title, str(tab.get("title", title)), {"components": fresh}))
            elif multi_tab_file is not None:
                file = template_docs[multi_tab_file][0]
                new_tab = {k: copy.deepcopy(v) for k, v in ctab.items() if k != "components"}
                new_tab["components"] = fresh
                for key, names in (
                    ("grid_sections", grid_names),
                    ("filter_sections", filter_names),
                ):
                    new_tab[key] = _missing_sections(ctab, None, names, key)
                    if not new_tab[key]:
                        del new_tab[key]
                if tab_orders:
                    new_tab_count += 1
                    new_tab["tab_order"] = str(max(tab_orders) + new_tab_count)
                ops.setdefault(file, []).append(("append", ["tabs"], [new_tab]))
                result.new_tabs.append(title)
                result.tiles.setdefault(title, []).extend(c["tag"] for c in fresh)
                result.placed.update({c["data_collection_tag"]: title for c in fresh})
                moves.append((title, None, new_tab))
            else:
                result.notes.append(
                    f"No multi-tab dashboard in the template to hold the tab '{title}': "
                    "its tiles were not added."
                )
            existing_tags.update(c["tag"] for c in fresh)
    return ops, moves


def _merge_slots(
    template_dir: Path,
    composed: ComposedTemplate,
    moves: list[tuple[str, str | None, dict[str, Any]]],
    result: UpdateResult,
) -> None:
    """Add the composed slots of the tiles and tabs just added to the template's slots.yaml."""
    source = composed.template_dir / "slots.yaml"
    if not source.is_file() or not moves:
        return
    try:
        incoming = SlotSet.from_yaml(source.read_text())
        mine_path = template_dir / "slots.yaml"
        mine = SlotSet.from_yaml(mine_path.read_text()) if mine_path.is_file() else SlotSet()
    except Exception as e:  # a slots file this version cannot read: leave AI out of it
        result.notes.append(f"slots.yaml was not read ({e}): no slot was added.")
        return
    tags_by_tab: dict[str, tuple[str, set[str], bool]] = {}
    for composed_title, target_title, payload in moves:
        tags = {c["tag"] for c in payload["components"]}
        tags_by_tab[composed_title] = (target_title or composed_title, tags, target_title is None)
    for slot in incoming.slots:
        entry = tags_by_tab.get(slot.tab)
        if entry is None or mine.get(slot.id) is not None:
            continue
        target_title, tags, new_tab = entry
        if slot.tag is None and not new_tab:
            continue  # a tab-level slot of a tab the template already has
        if slot.tag is not None and slot.tag not in tags:
            continue
        mine.slots.append(slot.model_copy(update={"tab": target_title}))
        result.slot_ids.append(slot.id)
    if result.slot_ids:
        mine_path.write_text(mine.to_yaml())


def _update_decisions(diff: TemplateDiff, result: UpdateResult) -> None:
    log = result.decisions
    for tag in diff.added:
        tab = result.placed.get(tag)
        where = f"tiles in tab '{tab}'" if tab else "no tile composed"
        log.add(
            "update",
            tag,
            f"'{tag}' is in the new run but not in the template: add it?",
            f"added to the template; {where}",
            by="rule",
            reason="A data collection the run has and the template lacks is added with its "
            "catalog tiles (major version: the project must be ingested again).",
        )
    for tag in diff.removed:
        log.add(
            "update",
            tag,
            f"'{tag}' is in the template but its files are absent from the new run: drop it?",
            "kept, marked optional",
            by="rule",
            reason="Dashboards that use it stay as they are; an optional collection absent "
            "from a run is skipped at ingest.",
        )
    for change in diff.changed:
        parts = []
        if change.added:
            parts.append("added " + ", ".join(change.added))
        if change.removed:
            parts.append("removed " + ", ".join(change.removed))
        log.add(
            "update",
            change.tag,
            f"Do the columns of '{change.tag}' differ in the new run?",
            "; ".join(parts),
            by="rule",
            reason="Dashboards are not edited on a column change: check the tiles that read "
            "the removed columns.",
        )
    if diff.new_unrecognised:
        shown = ", ".join(diff.new_unrecognised[:8])
        more = len(diff.new_unrecognised) - 8
        log.add(
            "update",
            "unrecognised files",
            "Tabular files nothing recognises are new since the template: include them?",
            f"{len(diff.new_unrecognised)} left out",
            by="rule",
            reason=f"{shown}{f' and {more} more' if more > 0 else ''}. "
            "`depictio template create --include '<glob>'` composes them in.",
        )


def render_report(result: UpdateResult) -> str:
    diff = result.diff
    lines = [
        f"# Template update: {result.old_version} to {result.new_version}",
        "",
    ]
    if result.new_version == result.old_version:
        lines.append("No data collection or column changed: the version is unchanged.")
    else:
        lines.append(
            "A data collection or a column changed, so this is a major version by the "
            "template semver rules: projects built from the earlier version must be "
            "ingested again."
        )
    lines.append("")

    def block(title: str, rows: Sequence[str]) -> None:
        if rows:
            lines.extend([f"## {title}", "", *rows, ""])

    block(
        "Data collections added",
        [f"- `{t}` (stage: {diff.stages.get(t, 'other')})" for t in diff.added],
    )
    block(
        "Data collections absent from the run (kept, marked optional)",
        [f"- `{t}`" for t in diff.removed],
    )
    block(
        "Columns changed (review the tiles that read them)",
        [
            f"- `{c.tag}`"
            + (f": added {', '.join(f'`{x}`' for x in c.added)}" if c.added else "")
            + (f"; removed {', '.join(f'`{x}`' for x in c.removed)}" if c.removed else "")
            for c in diff.changed
        ],
    )
    block(
        "Tiles added",
        [
            f"- tab '{title}'{' (new)' if title in result.new_tabs else ''}: "
            + ", ".join(f"`{t}`" for t in tags)
            for title, tags in result.tiles.items()
        ],
    )
    block(
        "New tabular files nothing recognises",
        [f"- `{p}`" for p in diff.new_unrecognised],
    )
    block(
        "Not confirmed by this run",
        [f"- `{t}`: derived or parameterised, left as it is" for t in diff.unchecked],
    )
    block("Notes", [f"- {n}" for n in result.notes])
    block(
        "Files rewritten (comments lost)",
        [f"- `{f}`" for f in result.rewritten],
    )
    lines.extend(
        [
            "## Left as it was",
            "",
            "The existing dashboards, their tiles and any edit made by hand, the Overview tab, "
            "`general_stats` and the `samples` filter (they describe the samples of the run the "
            "template was composed for: `depictio template create` refreshes them).",
            "",
        ]
    )
    return "\n".join(lines)


def apply_update(
    template_dir: str | Path,
    composed: ComposedTemplate,
    diff: TemplateDiff,
    out_dir: str | Path | None = None,
    *,
    in_place: bool = False,
) -> UpdateResult:
    """Write the updated template: a copy of ``template_dir`` (or in place) with ``diff`` applied.

    Raises ``FileExistsError`` when ``out_dir`` exists and is not empty.
    """
    template_dir = Path(template_dir).resolve()
    if in_place:
        out = template_dir
    else:
        out = (
            Path(out_dir).resolve()
            if out_dir
            else template_dir.with_name(template_dir.name + "-updated")
        )
        if out.exists() and any(out.iterdir()):
            raise FileExistsError(f"{out} exists and is not empty")
        if out == template_dir:
            raise FileExistsError("the output directory is the template itself (use --in-place)")
        shutil.copytree(template_dir, out, dirs_exist_ok=True)
    template_path = out / "template.yaml"

    if out != template_dir:
        # A composed template points at its own general_stats.tsv / samples.tsv by absolute path.
        text = template_path.read_text()
        for old in {str(template_dir), str(template_dir.resolve())}:
            text = text.replace(old, str(out))
        template_path.write_text(text)

    template_doc = _load_yaml(template_path)
    template_info = template_doc.get("template") or {}
    old_version = str(template_info.get("version", "1"))
    new_version = bump_version(old_version, diff)
    result = UpdateResult(out, old_version, new_version, diff)

    composed_doc = _load_yaml(composed.template_dir / "template.yaml")
    composed_entries = _tags_of(composed_doc)
    workflows = template_doc.get("workflows") or [{}]
    composed_workflow = (composed_doc.get("workflows") or [{}])[0].get("name")
    wi = next((i for i, w in enumerate(workflows) if w.get("name") == composed_workflow), 0)
    workflow_name = workflows[wi].get("name")

    ops: list[Op] = []
    new_entries = [copy.deepcopy(composed_entries[t]) for t in diff.added if t in composed_entries]
    if new_entries:
        ops.append(("append", ["workflows", wi, "data_collections"], new_entries))
    for wj, workflow in enumerate(workflows):
        for di, dc in enumerate(workflow.get("data_collections") or []):
            if dc.get("data_collection_tag") in diff.removed and dc.get("optional") is not True:
                ops.append(("set", ["workflows", wj, "data_collections", di, "optional"], True))
    have_pairs = {
        (link.get("source_dc_tag"), link.get("target_dc_tag"))
        for link in template_doc.get("links") or []
        if isinstance(link, dict)
    }
    tags_after = set(_tags_of(template_doc)) | set(diff.added)
    new_links = [
        copy.deepcopy(link)
        for link in composed_doc.get("links") or []
        if isinstance(link, dict)
        and link.get("target_dc_tag") in diff.added
        and link.get("source_dc_tag") in tags_after
        and (link.get("source_dc_tag"), link.get("target_dc_tag")) not in have_pairs
    ]
    if new_links:
        ops.append(("append", ["links"], new_links))
    if new_version != old_version:
        ops.append(("set", ["template", "version"], new_version))

    dashboard_ops, moves = _plan_dashboards(
        out, template_doc, composed, diff, workflow_name, result
    )
    for rel, file_ops in dashboard_ops.items():
        if not apply_ops(out / rel, file_ops):
            result.rewritten.append(rel)
    if not apply_ops(template_path, ops):
        result.rewritten.append("template.yaml")

    # Columns the update now describes, then slots and decisions.
    sidecar = read_columns_sidecar(out)
    by_tag = {c.tag: c for c in composed.composition.collections}
    for tag in [*diff.added, *[c.tag for c in diff.changed]]:
        if tag in by_tag and by_tag[tag].columns:
            sidecar[tag] = dict(by_tag[tag].columns)
    if sidecar:
        write_columns_sidecar(out, sidecar)
    _merge_slots(out, composed, moves, result)

    _update_decisions(diff, result)
    decisions_path = out / "decisions.yaml"
    try:
        log = (
            DecisionLog.from_yaml(decisions_path.read_text())
            if decisions_path.is_file()
            else DecisionLog()
        )
        log.extend(result.decisions)
        decisions_path.write_text(log.to_yaml())
    except Exception as e:  # keep an unreadable file as it is rather than replace it
        result.notes.append(f"decisions.yaml was not read ({e}): the update was not logged there.")

    result.report = out / UPDATE_REPORT
    result.report.write_text(render_report(result))
    return result
