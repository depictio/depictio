"""Propose richer figures for each tab's question: the LLM proposes, rules validate, Jev arbitrates.

The composer lays a tab out with the catalog's renders (bars, histograms...).
They rarely answer the tab's question the way a volcano, an embedding or a
heatmap on the run's own columns would. This step asks, per tab:

1. the LLM, given the tab's question, the profile of its collections' columns,
   the tiles the catalog already put there and the schema of the visualisations
   that fit, for at most ``max_per_tab`` figures, each with the marks it draws
   and where every mark's value comes from (RULES 17);
2. the rules, for every proposal: the component validates like a CLI import,
   every bound column exists in its collection with a fitting dtype, a
   cut-off or reference line has a source. A proposal that fails is set aside
   with its reason; when all of a tab's fail, the LLM is asked once more with
   the errors;
3. Jev, when a proposal and another candidate (a second proposal, a catalog
   tile) answer the same *form* of question, for the closed choice of which
   goes first; below its confidence floor the LLM's order stands.

Nothing is saved: the answer is the proposals, the rejections and the order
the CLI keeps from. Synchronous (call it from a thread), and every agent call
is recorded for the run trace's ``figure_design`` step.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import logging
import re
import time
import typing
from dataclasses import dataclass, field
from typing import Annotated, Any

from pydantic import BaseModel, TypeAdapter, ValidationError

from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.ai_endpoints import (
    agent_trace,
    author,
    dashboard_gen,
    decide,
    llm_client,
)
from depictio.api.v1.endpoints.ai_endpoints.context import ColumnSummary, DataContext
from depictio.api.v1.endpoints.ai_endpoints.dashboard_validate import schema_error
from depictio.models.components.advanced_viz.catalog import role_config_key
from depictio.models.components.advanced_viz.configs import _VizConfigUnion
from depictio.models.components.advanced_viz.schemas import kind_descriptors
from depictio.models.dashboard_rules import figure_design as rules
from depictio.models.models.decisions import Decision
from depictio.models.models.run_trace import StepRecord

logger = logging.getLogger(__name__)

Complete = author.Complete

#: Visualisation kinds whose schema goes into one tab's prompt.
MAX_SCHEMA_KINDS = 8
#: Columns listed per collection in the prompt.
MAX_PROFILE_COLUMNS = 60
#: Longest JSON schema of one kind, in characters, before its descriptions shrink.
_SCHEMA_BUDGET = 6000

#: Config fields that draw a cut-off, a reference line or a band: a mark.
_MARK_KEY = re.compile(
    r"threshold|cutoff|cut_off|reference_(line|value|x|position|highlight)|shaded_bands"
)

#: A source a reader can follow: the run's data, a link or doi, or a tool's named default.
_LINK = re.compile(r"https?://|\bdoi\.org/|\b10\.\d{4,9}/\S+", re.IGNORECASE)


def _sourced(source: str) -> bool:
    """Whether a mark's source says where its value comes from (RULES 17).

    ``data`` (a reference the run's rows define), a URL or doi of the tool's doc
    or the paper, or a tool's documented default named as such. "Common
    practice", "typical" or a bare tool name is no source.
    """
    text = source.strip()
    low = text.lower()
    if low == "data" or low.startswith(("data:", "data ", "data-")):
        return True
    if _LINK.search(text):
        return True
    return "default" in low and len(text) >= 12


#: Each form of question and the visualisations that answer it (RULES 21).
FORMS_TABLE = """\
- qc_pass: parallel_coordinates, or sorted bars with a cut-off
- distribution: box, violin, histogram, profile
- composition: stacked_bar, sunburst, class_composition
- similarity: embedding + complex_heatmap
- differential: volcano (views volcano, qq), da_barplot, enrichment
- concordance: upset_plot, scatter_xy with a diagonal reference_line, sankey
- ranking: ranked_table, ranked_distribution
- relation: scatter_xy (at least 10 points) with record_card
- attrition: sankey
- group_compare: group_compare
- genome: genome_view, manhattan, lollipop
- depth: coverage_track, profile"""

_DTYPES: dict[str, str] = {
    **{n.lower(): n for n in ("Float32", "Float64", "Boolean", "Categorical", "String", "Date")},
    **{
        f"{p}{b}": f"{P}{b}" for p, P in (("int", "Int"), ("uint", "UInt")) for b in (8, 16, 32, 64)
    },
    "float": "Float64",
    "double": "Float64",
    "integer": "Int64",
    "int": "Int64",
    "str": "String",
    "utf8": "String",
    "text": "String",
    "object": "String",
    "bool": "Boolean",
    "category": "Categorical",
    "enum": "Categorical",
    "datetime": "Datetime",
}


@dataclass
class Designed:
    #: One entry per requested tab: ``{tab, proposals, rejected, preferred, annotated}``.
    tabs: list[dict[str, Any]]
    cost_usd: float = 0.0
    #: The run trace's ``figure_design`` step: every agent call, the decisions, the checks.
    step: StepRecord = field(default_factory=lambda: StepRecord(step="figure_design"))


@dataclass
class _Proposal:
    component: dict[str, Any]
    form: str
    interest: str
    annotations: list[dict[str, str]]
    label: str
    decided_by: str = "llm"
    confidence: float | None = None

    @property
    def tag(self) -> str:
        return str(self.component["tag"])


@dataclass
class _Verdict:
    """What the rules made of one raw proposal."""

    title: str
    proposal: _Proposal | None = None
    reason: str = ""
    #: Marks dropped for lack of a source.
    dropped: int = 0
    #: Why it was refused: "schema" (shape, columns, data) or "source" (a mark with none).
    kind: str = "schema"


@dataclass
class _Outcome:
    """What the rules made of one LLM answer."""

    accepted: list[_Proposal] = field(default_factory=list)
    rejected: list[dict[str, str]] = field(default_factory=list)
    #: Titles refused for the shape of the proposal, its columns or the data.
    schema_failed: list[str] = field(default_factory=list)
    unsourced: int = 0
    proposed: int = 0

    def errors(self) -> str:
        return "\n".join(f"- {r['title']}: {r['reason']}" for r in self.rejected)


@dataclass
class _Run:
    """What the whole call accumulates, for the step's checks and summary."""

    cost_usd: float = 0.0
    decisions: list[Decision] = field(default_factory=list)
    proposed: int = 0
    kept: int = 0
    rejected: int = 0
    schema_failed: list[str] = field(default_factory=list)
    unsourced: int = 0  # marks dropped, or proposals refused, for lack of a source
    used_tags: set[str] = field(default_factory=set)


# ---------------------------------------------------------------------------
# The prompt: question, data, what is already there, the schemas that fit
# ---------------------------------------------------------------------------


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "tab"


def _dtype(raw: Any) -> str:
    text = re.sub(r"[\[(<].*$", "", str(raw or "").strip())
    return _DTYPES.get(text.lower(), text)


@functools.lru_cache(maxsize=1)
def _kind_models() -> dict[str, type[BaseModel]]:
    """``viz_kind`` -> the pydantic model of its config, from the discriminated union."""
    union = typing.get_args(_VizConfigUnion)[0]
    models: dict[str, type[BaseModel]] = {}
    for model in typing.get_args(union):
        field_info = model.model_fields.get("viz_kind")
        values = typing.get_args(field_info.annotation) if field_info is not None else ()
        if values:
            models[str(values[0])] = model
    return models


_DROP = frozenset({"title", "additionalProperties", "examples", "$schema"})


def _trim_schema(schema: Any, desc_len: int) -> Any:
    """A JSON schema without titles and null defaults, descriptions clipped to ``desc_len``."""
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _DROP or (key == "default" and value is None):
            continue
        if key == "description":
            if desc_len and isinstance(value, str):
                out[key] = value[:desc_len]
        elif key in ("properties", "$defs"):
            out[key] = {name: _trim_schema(sub, desc_len) for name, sub in value.items()}
        elif key in ("anyOf", "oneOf", "allOf"):
            items = [_trim_schema(item, desc_len) for item in value]
            real = [item for item in items if item != {"type": "null"}]
            if len(real) == 1 and key == "anyOf":
                out.update(real[0])
            else:
                out[key] = real or items
        elif key == "items":
            out[key] = _trim_schema(value, desc_len)
        else:
            out[key] = value
    return out


@functools.lru_cache(maxsize=128)
def _kind_schema(kind: str) -> str:
    """The config model's JSON schema, small enough to sit beside seven others."""
    model = _kind_models().get(kind)
    if model is None:
        return "{}"
    raw = model.model_json_schema()
    text = ""
    for desc_len in (160, 60, 0):
        text = json.dumps(_trim_schema(raw, desc_len), separators=(",", ":"))
        if len(text) <= _SCHEMA_BUDGET:
            break
    return text


def _descriptors() -> dict[str, dict[str, Any]]:
    return {d["viz_kind"]: d for d in kind_descriptors() if not d.get("legacy")}


def _kinds_for(tab: dict[str, Any]) -> list[str]:
    """The kinds worth a schema in the prompt: the ranker's fits first, then the stage's forms."""
    known = _kind_models()
    descriptors = _descriptors()
    ranked: list[tuple[float, str]] = []
    for collection in tab.get("collections") or []:
        for hint in collection.get("suggested_kinds") or []:
            ranked.append((float(hint.get("score") or 0), str(hint.get("viz_kind"))))
    kinds = [k for _, k in sorted(ranked, key=lambda r: -r[0])]
    forms = rules.STAGE_FORMS.get(str(tab.get("stage")), rules.STAGE_FORMS["other"])
    by_form: dict[str, list[str]] = {}
    for kind, form in getattr(rules, "_VIZ_FORMS", {}).items():
        by_form.setdefault(form, []).append(kind)
    for form in forms:
        kinds.extend(by_form.get(form, []))
    out: list[str] = []
    for kind in kinds:
        if kind in known and kind in descriptors and kind not in out:
            out.append(kind)
    return out[:MAX_SCHEMA_KINDS]


def _kind_card(kind: str) -> str:
    desc = _descriptors()[kind]
    roles = {
        role: {
            "config_key": role_config_key(kind, role),
            "required": spec.get("required", False),
            "dtypes": spec.get("dtypes", []),
        }
        for role, spec in (desc.get("roles") or {}).items()
    }
    head = {"viz_kind": kind, "label": desc.get("label"), "does": desc.get("description")}
    return (
        f"### {kind}\n{json.dumps(head)}\nroles: {json.dumps(roles, separators=(',', ':'))}\n"
        f"config schema: {_kind_schema(kind)}"
    )


def _number(value: float | None) -> str:
    return "" if value is None else f"{value:.4g}"


def _profile(collection: dict[str, Any]) -> str:
    lines = [
        f"### {collection['tag']}"
        + (f" ({collection['tool']})" if collection.get("tool") else "")
        + f": {collection.get('n_rows', '?')} rows"
        + (
            f", one row per {collection['sample_column']}"
            + (
                f" ({n} samples)"
                if (
                    n := (
                        (collection.get("columns") or {}).get(collection["sample_column"]) or {}
                    ).get("n_unique")
                )
                else ""
            )
            if collection.get("sample_column")
            else ""
        )
        + (f", groups in {collection['group_column']}" if collection.get("group_column") else "")
    ]
    if collection.get("description"):
        lines.append(str(collection["description"])[:300])
    columns = collection.get("columns") or {}
    for name, col in list(columns.items())[:MAX_PROFILE_COLUMNS]:
        extras = []
        if col.get("min") is not None or col.get("max") is not None:
            extras.append(f"range {_number(col.get('min'))}..{_number(col.get('max'))}")
        if col.get("median") is not None:
            extras.append(f"median {_number(col['median'])}")
        if col.get("examples"):
            extras.append("e.g. " + ", ".join(str(e) for e in col["examples"][:3]))
        lines.append(
            f"- {name} ({_dtype(col.get('dtype'))}, {col.get('n_unique', '?')} distinct, "
            f"{col.get('n_null') or 0} null" + (f"; {'; '.join(extras)}" if extras else "") + ")"
        )
    if len(columns) > MAX_PROFILE_COLUMNS:
        lines.append(f"(+{len(columns) - MAX_PROFILE_COLUMNS} more columns not listed)")
    for hint in (collection.get("suggested_kinds") or [])[:6]:
        roles = ", ".join(
            f"{r}={'/'.join(c[:3])}" for r, c in (hint.get("role_candidates") or {}).items()
        )
        lines.append(
            f"fits {hint.get('viz_kind')} (score {float(hint.get('score') or 0):.2f}): {roles}"
        )
    return "\n".join(lines)


def _mark_fields(kind: str | None) -> list[str]:
    """An advanced visualisation's own fields that draw a line, a cut-off or a band."""
    model = _kind_models().get(str(kind))
    return [name for name in model.model_fields if _MARK_KEY.search(name)] if model else []


def _catalog_lines(tab: dict[str, Any]) -> str:
    lines = []
    for t in tab.get("catalog") or []:
        line = (
            f"- [{t.get('tag')}] {t.get('title') or t.get('tag')} "
            f"({t.get('kind') or t.get('component_type')}, form {t.get('form') or 'none'}, "
            f"collection {t.get('collection') or '?'})"
        )
        if t.get("axes"):
            line += "; axes " + ", ".join(f"{a}={c}" for a, c in t["axes"].items())
        if t.get("binds"):
            line += "; binds " + ", ".join(f"{k}={c}" for k, c in t["binds"].items())
        if t.get("component_type") == "advanced_viz" and (fields := _mark_fields(t.get("kind"))):
            line += "; mark fields " + ", ".join(fields)
        if t.get("marks"):
            line += "; already draws " + "; ".join(t["marks"])
        lines.append(line)
    return "\n".join(lines) or "(none)"


def _docs_lines(tab: dict[str, Any]) -> str:
    seen: dict[str, str] = {}
    for c in tab.get("collections") or []:
        if c.get("docs_url") and c.get("tool"):
            seen.setdefault(str(c["tool"]), str(c["docs_url"]))
    return "\n".join(f"- {tool}: {url}" for tool, url in seen.items()) or "(none listed)"


def _messages(
    run: dict[str, Any], tab: dict[str, Any], max_per_tab: int, kinds: list[str]
) -> list[dict[str, Any]]:
    system = (
        "You design the figures of one tab of a scientific dashboard built from a pipeline run. "
        "The tab answers one question; the composer already placed some tiles. Propose figures "
        "that answer the question with a reading those tiles do not already give, using the "
        "visualisations listed below on the columns the collections have.\n"
        "Rules:\n"
        "- Bind only columns that exist in the collection you name, with a fitting dtype; use "
        "the exact config keys of the kind's schema and bind every required role. Nothing else "
        "is accepted.\n"
        "- A reference line, threshold, cut-off or band is a mark and needs a source: 'data' for "
        "a data-defined reference (a median, the diagonal), or the URL or doi of the tool's "
        "documentation or of the paper that states the value, or '<Tool> default' when it is the "
        "tool's documented default. 'Common practice', 'typical' or a bare tool name is no "
        "source and the mark is dropped. Never invent a cut-off. List every mark in "
        "'annotations'; leave a threshold field null or unset when you cannot source it.\n"
        "- A figure earns its place only when it changes what the reader concludes about the "
        "tab's question; 'interest' names that conclusion. Re-plotting a per-record quality "
        "value (depth, QUAL, read support) along positions shows where records are, not "
        "whether they hold: propose nothing rather than that.\n"
        "- Annotate the tiles already on the tab too: when a tile reads better against a sourced "
        "reference (the tool's documented cut-off, a published expected value, the cohort "
        "median), add it under 'annotate' with the tile's [tag]. A figure takes 'axis' ('x' or "
        "'y') and 'at' (and 'to' for a band), on the column of that axis; an advanced "
        "visualisation takes 'set' with only its listed mark fields. Values in the column's "
        "units and within reach of its range. Annotate as many tiles as have a sourced "
        "reference; none when none has.\n"
        "- Prefer the kinds that answer the question; each form of question has its figures:\n"
        f"{FORMS_TABLE}\n"
        "- Count the samples first. Below 10 samples, a scatter, an embedding or parallel "
        "coordinates of samples says little: propose one only when zones, a sourced cut-off or "
        "a gradient carry the verdict; otherwise prefer sorted bars with a sourced reference, "
        "or propose nothing.\n"
        "- A figure that needs many rows (a heatmap, a distribution) needs enough of them.\n"
        "- Plain English titles and 'interest' (one sentence: what the reader learns), no em "
        "or en dashes, no numbers from the data.\n"
        f"Propose at most {max_per_tab} figures, fewer when fewer earn their place, none when "
        "the catalog tiles already answer the question. Always reply with JSON only, never "
        'prose; when no figure earns its place say why in "why". The shape: '
        '{"proposals":[{"viz_kind":"...","title":"...","data_collection_tag":"...",'
        '"config":{"viz_kind":"...", ...},"form":"<one of the forms above>",'
        '"interest":"...","annotations":[{"kind":"line|band|diagonal|threshold",'
        '"value":"...","source":"..."}]}],'
        '"annotate":[{"tag":"<tile tag>","axis":"y","at":0.0,'
        '"annotations":[{"kind":"line","value":"...","source":"..."}]},'
        '{"tag":"<tile tag>","set":{"<mark field>":0.0},"annotations":[...]}],'
        '"why":"<one sentence when proposals is empty>"}.'
    )
    run_line = ", ".join(f"{k}: {v}" for k in ("title", "pipeline", "version") if (v := run.get(k)))
    user = (
        f"Run: {run_line or 'unknown'}\n"
        f"Tab: {tab['tab']} (stage: {tab.get('stage') or 'other'})\n"
        f"Question: {tab.get('question') or '(none given)'}\n"
        f"Tools: {', '.join(tab.get('tools') or []) or 'unknown'}\n"
        "Tool documentation (cite these for a tool's default):\n" + _docs_lines(tab) + "\n\n"
        "Already on the tab:\n"
        + _catalog_lines(tab)
        + "\n\nCollections:\n"
        + "\n\n".join(_profile(c) for c in tab.get("collections") or [])
        + "\n\nVisualisations you may use:\n\n"
        + "\n\n".join(_kind_card(k) for k in kinds)
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


# ---------------------------------------------------------------------------
# The rules: what a proposal must satisfy
# ---------------------------------------------------------------------------


def _context(collection: dict[str, Any]) -> DataContext:
    columns = [
        ColumnSummary(
            name=name,
            dtype=_dtype(col.get("dtype")),
            null_pct=(
                (col.get("n_null") or 0) / collection["n_rows"] if collection.get("n_rows") else 0.0
            ),
            nunique=int(col.get("n_unique") or 0),
        )
        for name, col in (collection.get("columns") or {}).items()
    ]
    return DataContext(
        data_collection_id=collection["tag"],
        workflow_id="",
        project_name=None,
        project_description=None,
        dc_name=collection["tag"],
        dc_description=None,
        columns=columns,
        sample_rows=[],
        row_count=int(collection.get("n_rows") or 0),
        workflow_tag=collection.get("workflow_tag") or None,
        data_collection_tag=collection["tag"],
    )


def _bound_columns(config: dict[str, Any]) -> list[str]:
    """Column names a config binds, by the ``*_col`` / ``*_column`` naming every kind follows."""
    names: list[str] = []
    for key, value in config.items():
        if not key.endswith(("_col", "_cols", "_column", "_columns")):
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str) and item:
                names.append(item)
    return names


def _truthy(value: Any) -> bool:
    return value not in (None, False, 0, 0.0, "", [], {})


def _marks(config: dict[str, Any]) -> list[str]:
    return [k for k, v in config.items() if _MARK_KEY.search(k) and _truthy(v)]


def _annotations(raw: Any) -> tuple[list[dict[str, str]], int]:
    """The marks that name a source; how many had none (or no kind or value)."""
    kept: list[dict[str, str]] = []
    dropped = 0
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            dropped += 1
            continue
        mark = {
            k: str(item.get(k) if item.get(k) is not None else "").strip()
            for k in ("kind", "value", "source")
        }
        if all(mark.values()) and _sourced(mark["source"]):
            kept.append(mark)
        else:
            dropped += 1
    return kept, dropped


#: Kinds that draw a signal sampled along a coordinate: bins or per-base values, not records.
_SIGNAL_KINDS = frozenset({"coverage_track"})
_TEXT_TYPES = frozenset({"String", "Categorical", "Utf8", "Enum"})


def _record_key(collection: dict[str, Any]) -> str | None:
    """A text column unique on every row: the collection lists called records, not a signal."""
    n_rows = int(collection.get("n_rows") or 0)
    if n_rows < 20:
        return None
    for name, col in (collection.get("columns") or {}).items():
        if (
            str(col.get("dtype")) in _TEXT_TYPES
            and not col.get("n_null")
            and int(col.get("n_unique") or 0) >= n_rows
        ):
            return str(name)
    return None


def _label(title: str, kind: str, collection: str) -> str:
    return f"{title} ({kind}, {collection})"


def _check(raw: Any, tab: dict[str, Any], run: _Run, counts: dict[str, int]) -> _Verdict:
    """One raw proposal through the rules: accepted with its component, or refused with why."""
    if not isinstance(raw, dict):
        return _Verdict("(not an object)", reason="a proposal must be a JSON object")
    kind = str(raw.get("viz_kind") or "").strip()
    title = str(raw.get("title") or "").strip() or kind.replace("_", " ") or "(untitled)"
    if kind not in _kind_models():
        return _Verdict(title, reason=f"unknown viz_kind '{kind}'")
    collections = {c["tag"]: c for c in tab.get("collections") or []}
    tag = str(raw.get("data_collection_tag") or "").strip()
    if not tag and len(collections) == 1:
        tag = next(iter(collections))
    collection = collections.get(tag)
    if collection is None:
        return _Verdict(
            title,
            reason=(
                f"data_collection_tag '{tag}' is not one of the tab's collections "
                f"({', '.join(collections) or 'none'})"
            ),
        )
    config = raw.get("config")
    if not isinstance(config, dict) or not config:
        return _Verdict(title, reason="config is missing: bind the kind's roles under 'config'")
    config = {**config, "viz_kind": kind}
    annotations, dropped = _annotations(raw.get("annotations"))
    marks = _marks(config)
    if marks and not annotations:
        return _Verdict(
            title,
            reason=(
                f"config draws {', '.join(marks)} without an annotation that names its source "
                "(a cited consensus, the tool's documented default, or 'data')"
            ),
            dropped=dropped,
            kind="source",
        )
    available = collection.get("columns") or {}
    missing = sorted({c for c in _bound_columns(config) if c not in available})
    if missing:
        return _Verdict(
            title,
            reason=(
                f"binds {missing}, which '{tag}' does not have; its columns are "
                f"{', '.join(list(available)[:MAX_PROFILE_COLUMNS])}"
            ),
            dropped=dropped,
        )
    if kind in _SIGNAL_KINDS and (key := _record_key(collection)):
        return _Verdict(
            title,
            reason=(
                f"a {kind} draws a signal sampled along the genome (bins, per-base depth); "
                f"'{tag}' holds one row per called record ('{key}' is unique per row), so a "
                "track of it averages unrelated loci and shows where records are, not how "
                "reliable they are. Records go on a genome_view, manhattan or lollipop."
            ),
            dropped=dropped,
        )
    slug = _slug(str(tab["tab"]))
    n = counts.get(f"{slug}-{kind}", 0) + 1
    while f"ai-{slug}-{kind}-{n}" in run.used_tags:
        n += 1
    ctag = f"ai-{slug}-{kind}-{n}"
    component: dict[str, Any] = {
        "component_type": "advanced_viz",
        "tag": ctag,
        # Deterministic and short, like the composer's: the importer keeps it as is.
        "index": hashlib.sha1(ctag.encode()).hexdigest()[:16],
        "title": title,
        "workflow_tag": collection.get("workflow_tag") or "",
        "data_collection_tag": tag,
        "viz_kind": kind,
        "config": config,
    }
    description = raw.get("description")
    if isinstance(description, str) and description.strip():
        component["description"] = description.strip()
    _, problem = dashboard_gen.validate_component(component)
    if problem is None:
        try:
            problem = schema_error(component, _context(collection))
        except (ValidationError, ValueError) as exc:
            problem = str(exc)[:300]
    if problem is not None:
        return _Verdict(title, reason=" ".join(problem.split())[:400], dropped=dropped)
    form = str(raw.get("form") or "")
    if form not in rules.FORM_SECTIONS:
        form = getattr(rules, "_VIZ_FORMS", {}).get(kind, "detail")
    run.used_tags.add(ctag)
    counts[f"{slug}-{kind}"] = n
    proposal = _Proposal(
        component=component,
        form=form,
        interest=str(raw.get("interest") or "").strip(),
        annotations=annotations,
        label=_label(title, kind, tag),
    )
    return _Verdict(title, proposal=proposal, dropped=dropped)


def _judge(
    answers: dict[str, Any],
    tab: dict[str, Any],
    max_per_tab: int,
    run: _Run,
    counts: dict[str, int],
) -> _Outcome:
    outcome = _Outcome()
    seen: set[str] = set()
    raws = answers.get("proposals")
    for raw in raws if isinstance(raws, list) else []:
        outcome.proposed += 1
        verdict = _check(raw, tab, run, counts)
        outcome.unsourced += verdict.dropped
        proposal = verdict.proposal
        if proposal is None:
            outcome.rejected.append({"title": verdict.title, "reason": verdict.reason})
            if verdict.kind == "source":
                outcome.unsourced += 1
            else:
                outcome.schema_failed.append(verdict.title)
            continue
        key = json.dumps(
            [
                proposal.component["viz_kind"],
                proposal.component["data_collection_tag"],
                proposal.component["config"],
            ],
            sort_keys=True,
            default=str,
        )
        if key in seen or len(outcome.accepted) >= max_per_tab:
            run.used_tags.discard(proposal.tag)
            reason = (
                "the same figure is proposed twice"
                if key in seen
                else f"beyond the {max_per_tab} figures a tab keeps"
            )
            outcome.rejected.append({"title": verdict.title, "reason": reason})
        else:
            seen.add(key)
            outcome.accepted.append(proposal)
    return outcome


def _number_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _check_annotate(raw: Any, tab: dict[str, Any]) -> tuple[dict[str, Any] | None, str, int]:
    """One mark on a tile already on the tab: kept with its marks, or refused with why.

    Returns ``(entry, reason, unsourced)``: ``unsourced`` counts the annotations
    dropped for lack of a source, plus one when the entry is refused for it.
    """
    if not isinstance(raw, dict):
        return None, "an annotate entry must be a JSON object", 0
    catalog = {str(t["tag"]): t for t in tab.get("catalog") or [] if t.get("tag")}
    tag = str(raw.get("tag") or "").strip()
    tile = catalog.get(tag)
    if tile is None:
        return None, f"'{tag}' is not a tile of this tab", 0
    annotations, dropped = _annotations(raw.get("annotations"))
    if not annotations:
        return (
            None,
            "no annotation names its source ('data', a URL or doi, or '<Tool> default')",
            dropped + 1,
        )
    docs = {str(c.get("tag")): c.get("docs_url") for c in tab.get("collections") or []}
    entry: dict[str, Any] = {"tag": tag, "set": {}, "axis": None, "at": None, "to": None}
    # Where a "<Tool> default" is stated, for a reader to follow.
    entry["docs_url"] = docs.get(str(tile.get("collection")))
    entry["annotations"] = annotations
    if tile.get("component_type") == "advanced_viz":
        updates = raw.get("set")
        if not isinstance(updates, dict) or not updates:
            return None, "an advanced visualisation is annotated through 'set'", dropped
        model = _kind_models().get(str(tile.get("kind")))
        allowed = _mark_fields(tile.get("kind"))
        for key, value in updates.items():
            if key not in allowed or model is None:
                return (
                    None,
                    f"'{key}' is not a mark field of {tile.get('kind')} ({', '.join(allowed) or 'none'})",
                    dropped,
                )
            info = model.model_fields[key]
            try:
                hint = (
                    Annotated[info.annotation, *info.metadata] if info.metadata else info.annotation
                )
                TypeAdapter(hint).validate_python(value)
            except ValidationError as exc:
                return None, f"{key}: {' '.join(str(exc).split())[:200]}", dropped
        entry["set"] = dict(updates)
        return entry, "", dropped
    if tile.get("component_type") != "figure":
        return None, f"a {tile.get('component_type')} carries no mark", dropped
    axis, at, to = raw.get("axis"), _number_or_none(raw.get("at")), raw.get("to")
    if axis not in ("x", "y") or at is None:
        return None, "a figure is annotated with 'axis' ('x' or 'y') and a numeric 'at'", dropped
    if to is not None and _number_or_none(to) is None:
        return None, "'to' must be a number", dropped
    if raw.get("set"):
        return None, "a figure takes 'axis' and 'at', not 'set'", dropped
    entry.update(axis=axis, at=at, to=_number_or_none(to))
    return entry, "", dropped


def _annotate(
    answers: dict[str, Any], tab: dict[str, Any], run: _Run, model: str
) -> list[dict[str, Any]]:
    """The marks the LLM put on existing tiles that pass the rules; the rest are traced."""
    kept: list[dict[str, Any]] = []
    raws = answers.get("annotate") if isinstance(answers, dict) else None
    for raw in raws if isinstance(raws, list) else []:
        entry, reason, unsourced = _check_annotate(raw, tab)
        run.unsourced += unsourced
        subject = (
            entry["tag"] if entry else str((raw or {}).get("tag") if isinstance(raw, dict) else "?")
        )
        question = f"Does a sourced mark help read '{subject}' on tab '{tab['tab']}'?"
        if entry is None or any(e["tag"] == entry["tag"] for e in kept):
            run.decisions.append(
                Decision(
                    step="figure",
                    subject=subject,
                    question=question,
                    answer="annotation refused",
                    by="rule",
                    reason=reason or "the tile is annotated twice",
                )
            )
            continue
        kept.append(entry)
        run.decisions.append(
            Decision(
                step="figure",
                subject=entry["tag"],
                question=question,
                answer="annotated",
                by="llm",
                model=model,
                reason="; ".join(f"{a['value']} ({a['source']})" for a in entry["annotations"])[
                    :500
                ],
            )
        )
    return kept


def _settle_call(call: Any, outcome: _Outcome) -> None:
    """Say on the LLM call how many of its proposals the rules kept."""
    if call is None:
        return
    call.components = [p.tag for p in outcome.accepted]
    if outcome.accepted:
        call.outcome = "kept" if not outcome.rejected else "partly_kept"
    elif outcome.proposed:
        call.outcome = "rejected"
    if outcome.rejected:
        call.reason = "; ".join(f"{r['title']}: {r['reason']}" for r in outcome.rejected)[:1000]


# ---------------------------------------------------------------------------
# Arbitration: Jev picks among candidates that answer the same form
# ---------------------------------------------------------------------------


def _state(tab: dict[str, Any]) -> str:
    collections = "; ".join(
        f"{c['tag']} ({c.get('n_rows', '?')} rows: "
        + ", ".join(list((c.get("columns") or {}))[:12])
        + ")"
        for c in tab.get("collections") or []
    )
    return (
        f"Tab '{tab['tab']}' (stage {tab.get('stage') or 'other'}) answers: "
        f"{tab.get('question') or '(no question given)'}\nCollections: {collections}"
    )


def _describe(proposal: _Proposal) -> str:
    marks = "; ".join(f"{a['kind']} {a['value']} ({a['source']})" for a in proposal.annotations)
    return " ".join(
        part
        for part in (
            proposal.interest,
            f"Marks: {marks}." if marks else "",
            "Proposed on the run's columns.",
        )
        if part
    )


def _arbitrate(tab: dict[str, Any], proposals: list[_Proposal], run: _Run, model: str) -> list[str]:
    """The tab's component tags, most preferred first; Jev settles a form's order when sure."""
    groups: dict[str, list[tuple[str, str, str, _Proposal | None]]] = {}
    labels: set[str] = set()

    def unique(label: str) -> str:
        n, out = 1, label
        while out in labels:
            n += 1
            out = f"{label} #{n}"
        labels.add(out)
        return out

    for p in proposals:
        p.label = unique(p.label)
        groups.setdefault(p.form, []).append((p.tag, p.label, _describe(p), p))
    for tile in tab.get("catalog") or []:
        form = tile.get("form")
        if not form or not tile.get("tag"):
            continue
        what = tile.get("kind") or tile.get("component_type") or "tile"
        label = unique(
            _label(
                str(tile.get("title") or tile["tag"]), str(what), str(tile.get("collection") or "?")
            )
        )
        groups.setdefault(str(form), []).append(
            (str(tile["tag"]), label, f"Already on the tab: a {what} of the catalog.", None)
        )

    ordered: dict[str, list[str]] = {}
    for form, candidates in groups.items():
        if not any(c[3] is not None for c in candidates):
            ordered[form] = [c[0] for c in candidates]
            continue
        if len(candidates) >= 2:
            candidates = _jev_first(tab, form, candidates, run, model)
        ordered[form] = [c[0] for c in candidates]

    stage_forms = list(rules.STAGE_FORMS.get(str(tab.get("stage")), rules.STAGE_FORMS["other"]))
    forms = [f for f in stage_forms if f in ordered] + [f for f in ordered if f not in stage_forms]
    # The best of every form first, then the second of each: one form does not crowd the rest out.
    preferred: list[str] = []
    for rank in range(max((len(v) for v in ordered.values()), default=0)):
        preferred.extend(ordered[f][rank] for f in forms if rank < len(ordered[f]))
    return preferred


def _log_llm(
    run: _Run,
    candidates: list[tuple[str, str, str, _Proposal | None]],
    form: str,
    model: str,
    reason: str,
    *,
    confidence: float | None = None,
) -> None:
    first = candidates[0]
    run.decisions.append(
        Decision(
            step="figure",
            subject=first[0],
            question=f"Which {form} figure goes first?",
            answer=first[1],
            by="llm",
            options=[c[1] for c in candidates],
            model=model,
            confidence=confidence,
            reason=reason,
        )
    )


def _jev_first(
    tab: dict[str, Any],
    form: str,
    candidates: list[tuple[str, str, str, _Proposal | None]],
    run: _Run,
    model: str,
) -> list[tuple[str, str, str, _Proposal | None]]:
    options = [c[1] for c in candidates]
    criteria = (
        f"Which {form} figure answers the tab's question best: {tab.get('question') or tab['tab']}"
    )
    before = agent_trace.last()
    decision = decide.decide_choice(
        _state(tab), criteria, options, keep_unsure=True, descriptions=[c[2] for c in candidates]
    )
    jev = agent_trace.last()
    if jev is None or jev is before or jev.agent != "jev":
        jev = None
    else:
        jev.role = f"{form} figure of {tab['tab']}"
    if decision is None or str(decision.value) not in options:
        _log_llm(run, candidates, form, model, "the decision model was off; the LLM's order stands")
        return candidates
    if decision.confidence < settings.ai.jev_min_confidence:
        # Below the floor the answer is not used, so it is no decision: the call
        # keeps it (outcome "unsure") and the LLM's decision says why.
        floor = settings.ai.jev_min_confidence
        _log_llm(
            run,
            candidates,
            form,
            model,
            f"the decision model was unsure ({decision.confidence:.2f}, below the "
            f"{floor:.2f} floor), so its answer was not used; the LLM's order stands",
        )
        return candidates
    picked = candidates[options.index(str(decision.value))]
    run.decisions.append(
        Decision(
            step="figure",
            subject=picked[0],
            question=criteria,
            answer=picked[1],
            by="jev",
            options=options,
            model=str(settings.ai.jev_model),
            confidence=decision.confidence,
            probabilities=decision.probabilities,
            reason="closed choice settled by the decision model",
        )
    )
    if jev is not None:
        jev.components = [picked[0]]
    if picked[3] is not None:
        picked[3].decided_by, picked[3].confidence = "jev", decision.confidence
    return [picked, *[c for c in candidates if c is not picked]]


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _retry_messages(
    messages: list[dict[str, Any]], answers: dict[str, Any], outcome: _Outcome
) -> list[dict[str, Any]]:
    return [
        *messages,
        {"role": "assistant", "content": json.dumps(answers, ensure_ascii=False)[:6000]},
        {
            "role": "user",
            "content": (
                "Every proposal was refused:\n" + outcome.errors() + "\nAnswer again with the "
                "same JSON shape: fix the bindings using only the columns listed for the "
                'collection, or return {"proposals": []} when no figure fits.'
            ),
        },
    ]


def _design_tab(
    run_info: dict[str, Any],
    tab: dict[str, Any],
    max_per_tab: int,
    complete: Complete,
    run: _Run,
    out: Designed,
    counts: dict[str, int],
) -> dict[str, Any]:
    model = llm_client.model_for("prose")
    what = f"figures of {tab['tab']}"
    messages = _messages(run_info, tab, max_per_tab, _kinds_for(tab))
    answers = author._ask(complete, messages, model, out, what)
    call = agent_trace.last() if answers else None
    outcome = _judge(answers, tab, max_per_tab, run, counts)
    _settle_call(call, outcome)
    if outcome.proposed and not outcome.accepted:
        # Every proposal failed the rules: one more go, with the reasons.
        answers = author._ask(
            complete, _retry_messages(messages, answers, outcome), model, out, what
        )
        call = agent_trace.last() if answers else None
        outcome = _judge(answers, tab, max_per_tab, run, counts)
        _settle_call(call, outcome)

    for p in outcome.accepted:
        run.decisions.append(
            Decision(
                step="figure",
                subject=p.tag,
                question=f"Does '{p.component['title']}' answer the question of tab '{tab['tab']}'?",
                answer="kept",
                by="llm",
                model=model,
                reason=p.interest or "validated against the run's columns",
            )
        )
    for r in outcome.rejected:
        run.decisions.append(
            Decision(
                step="figure",
                subject=r["title"],
                question=f"Does the proposal fit the data of tab '{tab['tab']}'?",
                answer="rejected",
                by="rule",
                reason=r["reason"],
            )
        )
    preferred = _arbitrate(tab, outcome.accepted, run, model)
    annotated = _annotate(answers, tab, run, model)

    run.proposed += outcome.proposed
    run.kept += len(outcome.accepted)
    run.rejected += len(outcome.rejected)
    run.schema_failed.extend(outcome.schema_failed)
    run.unsourced += outcome.unsourced
    return {
        "tab": tab["tab"],
        "proposals": [
            {
                "component": p.component,
                "form": p.form,
                "interest": p.interest,
                "annotations": p.annotations,
                "decided_by": p.decided_by,
                "confidence": p.confidence,
            }
            for p in outcome.accepted
        ],
        "rejected": outcome.rejected,
        "preferred": preferred,
        "annotated": annotated,
    }


def design_figures(
    request: dict[str, Any],
    *,
    complete: Complete | None = None,
    user_api_key: str | None = None,
) -> Designed:
    """Propose, validate and order figures for every tab of ``request``; synchronous (use a thread)."""
    tabs_in = [t for t in request.get("tabs") or [] if isinstance(t, dict) and t.get("tab")]
    max_per_tab = int(request.get("max_per_tab") or 3)
    run_info = dict(request.get("run") or {})
    call: Complete = complete or (
        lambda messages, model: author._complete(messages, model, user_api_key)
    )
    out = Designed(tabs=[])
    run = _Run()
    counts: dict[str, int] = {}
    start = time.perf_counter()
    with agent_trace.recording() as calls:
        for tab in tabs_in:
            out.tabs.append(
                _design_tab(run_info, copy.deepcopy(tab), max_per_tab, call, run, out, counts)
            )
    out.step = _figure_step(out, run, calls, len(tabs_in), max_per_tab, time.perf_counter() - start)
    return out


def _figure_step(
    out: Designed, run: _Run, calls: list[Any], n_tabs: int, max_per_tab: int, seconds: float
) -> StepRecord:
    step = StepRecord(
        step="figure_design",
        summary=(
            f"{run.proposed} proposed, {run.kept} kept, {run.rejected} rejected "
            f"over {n_tabs} tab{'s' if n_tabs != 1 else ''}"
        ),
        duration_ms=int(seconds * 1000),
        inputs={
            "tabs": n_tabs,
            "max_per_tab": max_per_tab,
            "config": agent_trace.run_config(llm_client.model_for("prose")),
        },
        outputs={"proposed": run.proposed, "kept": run.kept, "rejected": run.rejected},
        decisions=list(run.decisions),
        calls=list(calls),
    )
    annotated = {
        t["tab"]: [e["tag"] for e in t["annotated"]] for t in out.tabs if t.get("annotated")
    }
    if annotated:
        step.outputs["annotated"] = annotated
    step.check(
        "every proposal fits its schema",
        not run.schema_failed,
        detail="; ".join(run.schema_failed[:5]),
    )
    step.check(
        "every mark has a source",
        run.unsourced == 0,
        detail=f"{run.unsourced} mark(s) dropped or refused for lack of a source"
        if run.unsourced
        else "",
    )
    step.check(
        "every agent call answered",
        all(c.outcome != "failed" for c in calls),
        detail=", ".join(c.role for c in calls if c.outcome == "failed"),
    )
    step.settle()
    return step
