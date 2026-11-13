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
3. Jev, for every accepted proposal, on whether it adds to the tab's catalog
   tiles (keep or set aside; a sure "set aside" keeps the component in the
   rejected list for the dashboard to offer back);
4. Jev, when a proposal and another candidate (a second proposal, a catalog
   tile) answer the same *form* of question, for the closed choice of which
   goes first; below its confidence floor the LLM's order stands.

The LLM may also revise catalog tiles already on the tab (``revise``): a figure's
colour or title, sourced marks, an advanced visualisation's mark fields, colour
roles and display options. Never what is plotted.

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
import types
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
from depictio.models.dashboard_rules import colouring, figure_text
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
    #: One entry per requested tab: ``{tab, proposals, rejected, preferred, revised}``.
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
    rejected: list[dict[str, Any]] = field(default_factory=list)
    #: Titles refused for the shape of the proposal, its columns or the data.
    schema_failed: list[str] = field(default_factory=list)
    unsourced: int = 0
    proposed: int = 0
    #: The refusals that a corrected resend could settle (not duplicates, not the cap).
    refused: list[dict[str, Any]] = field(default_factory=list)
    #: Keys of the accepted figures, to spot the same figure proposed twice.
    keys: set[str] = field(default_factory=set)

    def errors(self) -> str:
        return "\n".join(f"- {r['title']}: {r['reason']}" for r in self.refused)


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
    #: Jev's usefulness verdicts the floor let through.
    jev_kept: int = 0
    jev_set_aside: int = 0
    #: Card titles the rules let through.
    card_titles: int = 0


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


_SINGLE_COLOUR_HINT = "(single colour: revise if a column with 2-20 values would split the reading)"


def _colour_line(tile: dict[str, Any], tab: dict[str, Any]) -> str:
    """The column a tile is coloured by now and how many values it holds, or ``color: none``."""
    column = tile.get("color")
    if not column:
        return f"color: none {_SINGLE_COLOUR_HINT}"
    collection = next(
        (c for c in tab.get("collections") or [] if c.get("tag") == tile.get("collection")), {}
    )
    n_unique = ((collection.get("columns") or {}).get(column) or {}).get("n_unique")
    return f"color: {column} ({n_unique} values)" if n_unique is not None else f"color: {column}"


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
        if t.get("component_type") in ("figure", "advanced_viz"):
            line += "; " + _colour_line(t, tab)
        lines.append(line)
    return "\n".join(lines) or "(none)"


def _docs_lines(tab: dict[str, Any]) -> str:
    seen: dict[str, str] = {}
    for c in tab.get("collections") or []:
        if c.get("docs_url") and c.get("tool"):
            seen.setdefault(str(c["tool"]), str(c["docs_url"]))
    return "\n".join(f"- {tool}: {url}" for tool, url in seen.items()) or "(none listed)"


def _card_lines(tab: dict[str, Any]) -> str:
    """The tab's cards, numbered, with the mechanical title each carries now."""
    lines = []
    for i, card in enumerate(tab.get("cards") or [], start=1):
        what = " of ".join(part for part in (card.get("aggregation"), card.get("column")) if part)
        lines.append(
            f"{i}. [{card.get('tag')}] '{card.get('title') or card.get('tag')}'"
            + (
                f" ({what}"
                + (f", collection {card['collection']}" if card.get("collection") else "")
                + ")"
                if what
                else ""
            )
        )
    return "\n".join(lines) or "(none)"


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
        "- Revise the catalog tiles already on the tab when one reads badly: no colour where a "
        "column with 2 to 20 distinct values would split the reading (a tile listed as 'single "
        "colour' is the first to check), a colour that says "
        "nothing, a missing sourced reference line. List each under 'revise' with the tile's "
        "[tag] and a 'reason' (one sentence: why it reads better so). A figure may take a "
        "'color' (a column of its collection with 2 to 20 distinct values, never one value per "
        "row), a 'title' (at most 90 characters), and a mark: 'axis' ('x' or 'y') and 'at' "
        "(and 'to' for a band) on the column of that axis. An advanced visualisation takes "
        "'set' with only its listed mark fields, its colour fields (with a column of 2 to 20 "
        "distinct values) and its display options (flags and closed choices). Never change "
        "what is plotted: no x, y, value or other data column. A mark needs a source as above. "
        "Values in the column's units and within reach of its range. Propose nothing when the "
        "tile reads well.\n"
        "- Prefer the kinds that answer the question; each form of question has its figures:\n"
        f"{FORMS_TABLE}\n"
        "- Count the samples first. Below 10 samples, a scatter, an embedding or parallel "
        "coordinates of samples says little unless a sample-group column colours it "
        "(condition, treatment...), or zones, a sourced cut-off or a gradient carry the "
        "verdict; a PCA coloured by the experimental group is the standard check of whether "
        "replicates cluster. Otherwise prefer sorted bars with a sourced reference, or "
        "propose nothing.\n"
        "- A chart that compares samples or entities (an embedding, a scatter of samples, "
        "rarefaction curves) is coloured or grouped, never drawn in one flat colour: bind the "
        "kind's colour field to the run's group column (the collection's 'groups in' column, "
        f"{colouring.COLOUR_MIN} to {colouring.GROUP_MAX} values), else to a categorical role of "
        "the collection (caller, tool, class, type, category: "
        f"{colouring.COLOUR_MIN} to {colouring.ROLE_MAX} values). A proposal that draws one "
        "flat colour while such a column exists is refused.\n"
        "- A figure that needs many rows (a heatmap, a distribution) needs enough of them.\n"
        "- Plain English titles, descriptions and 'interest' (one sentence: what the reader "
        "learns), no em or en dashes. A title or description carries no number from the data "
        "(no count, share or value read off the rows): a title is a fixed label, true for any "
        "run. Digits are accepted only in a name (chrX, TP53, GRCh38, SBS96, N50, log2) or an "
        "explicit cut such as 'Top 20'; anything else is refused and sent back.\n"
        "- Cards (the small number tiles listed under 'Cards on the tab') carry a mechanical "
        "title built from the column name and its aggregation ('Sample id count', 'Median "
        "ts tv'). Retitle every card whose title names a column rather than what it tells a "
        "biologist ('Samples', 'Transition to transversion ratio'): give "
        f'\'card_titles\' as {{"<card tag or its number>": "<title>"}} with at most '
        f"{figure_text.CARD_TITLE_MAX} characters, plain words a reader of the run knows, no "
        "digits, no dashes, and no two cards with the same title. Keep a title that already "
        "says what the number is.\n"
        f"Propose at most {max_per_tab} figures, fewer when fewer earn their place, none when "
        "the catalog tiles already answer the question. Always reply with JSON only, never "
        'prose; when no figure earns its place say why in "why". The shape: '
        '{"proposals":[{"viz_kind":"...","title":"...","data_collection_tag":"...",'
        '"config":{"viz_kind":"...", ...},"form":"<one of the forms above>",'
        '"interest":"...","annotations":[{"kind":"line|band|diagonal|threshold",'
        '"value":"...","source":"..."}]}],'
        '"revise":[{"tag":"<tile tag>","color":"<column>","title":"...","reason":"..."},'
        '{"tag":"<tile tag>","axis":"y","at":0.0,"reason":"...",'
        '"annotations":[{"kind":"line","value":"...","source":"..."}]},'
        '{"tag":"<tile tag>","set":{"<mark, colour or display field>":0.0},"reason":"...",'
        '"annotations":[...]}],'
        '"card_titles":{"<card tag>":"<title>"},'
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
        + "\n\nCards on the tab:\n"
        + _card_lines(tab)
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


def _flat_colour_problem(
    kind: str, config: dict[str, Any], collection: dict[str, Any]
) -> str | None:
    """Why a proposal that compares samples in one flat colour is refused, or ``None``.

    Refused only when its collection holds a column that would split it (the run's group
    column, else a categorical role): then the corrected resend names it.
    """
    role = colouring.COLOUR_ROLES.get(kind)
    if role is None or config.get(role):
        return None
    columns = {
        str(name): rules.ColumnProfile(
            _dtype(col.get("dtype")),
            col.get("n_unique"),
            int(col.get("n_null") or 0),
            examples=tuple(str(e) for e in col.get("examples") or ()),
        )
        for name, col in (collection.get("columns") or {}).items()
    }
    profile = rules.CollectionProfile(
        str(collection.get("tag")), collection.get("n_rows"), columns=columns
    )
    group = collection.get("group_column")
    found = colouring.candidates(profile, [group] if group else [], exclude=_bound_columns(config))
    if not found:
        return None
    options = ", ".join(f"{name} ({columns[name].n_unique} values)" for name, _ in found[:3])
    return (
        f"a {kind} compares samples and draws one flat colour, but '{collection.get('tag')}' has "
        f"{options}: set config.{role} to one (the run's group column first, else a "
        "categorical role)"
    )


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
    description = raw.get("description")
    for what, text in (("title", title), ("description", description)):
        if (
            isinstance(text, str)
            and text.strip()
            and (problem := figure_text.text_problem(text, what))
        ):
            return _Verdict(title, reason=problem, dropped=dropped)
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
    if flat := _flat_colour_problem(kind, config, collection):
        return _Verdict(title, reason=flat, dropped=dropped)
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
    prior: _Outcome | None = None,
) -> _Outcome:
    """Run the answer's proposals through the rules; ``prior``: figures already kept for the tab."""
    outcome = _Outcome()
    seen = outcome.keys
    held = len(prior.accepted) if prior is not None else 0
    if prior is not None:
        seen.update(prior.keys)
    raws = answers.get("proposals")
    for raw in raws if isinstance(raws, list) else []:
        outcome.proposed += 1
        verdict = _check(raw, tab, run, counts)
        outcome.unsourced += verdict.dropped
        proposal = verdict.proposal
        if proposal is None:
            refusal = {"title": verdict.title, "reason": verdict.reason, "by": "rule"}
            outcome.rejected.append(refusal)
            outcome.refused.append(refusal)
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
        if key in seen or held + len(outcome.accepted) >= max_per_tab:
            run.used_tags.discard(proposal.tag)
            reason = (
                "the same figure is proposed twice"
                if key in seen
                else f"beyond the {max_per_tab} figures a tab keeps"
            )
            outcome.rejected.append({"title": verdict.title, "reason": reason, "by": "rule"})
        else:
            seen.add(key)
            outcome.accepted.append(proposal)
    return outcome


def _number_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


#: Longest title a revision may give a tile, in characters.
_TITLE_MAX = 90
#: Longest reason kept with a revision, in characters.
_REASON_MAX = 200
#: A colour splits the reading only with a few groups: not one, not a legend as long as the data.
_COLOUR_MIN, _COLOUR_MAX = 2, 20
#: A config field that colours or groups the rows (besides ``color_col`` itself).
_COLOUR_ROLE = re.compile(r"colou?r|group")


def _colour_problem(column: Any, collection: dict[str, Any]) -> str | None:
    """Why ``column`` cannot colour a tile of ``collection``, or ``None`` (2 to 20 values, not one per row)."""
    tag = collection.get("tag") or "the collection"
    columns = collection.get("columns") or {}
    if not isinstance(column, str) or column not in columns:
        return f"colour '{column}' is not a column of {tag} ({', '.join(list(columns)[:12])})"
    n_unique = int(columns[column].get("n_unique") or 0)
    n_rows = int(collection.get("n_rows") or 0)
    if not _COLOUR_MIN <= n_unique <= _COLOUR_MAX:
        return (
            f"colour '{column}' has {n_unique} distinct values; a colour needs "
            f"{_COLOUR_MIN} to {_COLOUR_MAX}"
        )
    if n_rows and n_unique >= n_rows:
        return f"colour '{column}' holds one value per row, so it groups nothing"
    return None


def _is_colour_role(name: str) -> bool:
    """A config field that picks the column a visualisation colours or groups by."""
    return name.endswith("_col") and (name == "category_col" or bool(_COLOUR_ROLE.search(name)))


def _colour_fields(model: type[BaseModel] | None) -> list[str]:
    """The config fields of a visualisation that colour or group its rows."""
    return [name for name in model.model_fields if _is_colour_role(name)] if model else []


def _simple_types(annotation: Any) -> list[Any]:
    """The members of an optional or union annotation, without ``None``."""
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        out: list[Any] = []
        for arg in typing.get_args(annotation):
            if arg is not type(None):
                out.extend(_simple_types(arg))
        return out
    return [annotation]


def _is_display(name: str, annotation: Any) -> bool:
    """A display option: a flag or a closed choice that does not bind a column."""
    if name == "viz_kind" or name.endswith(("_col", "_cols")):
        return False
    members = _simple_types(annotation)
    return bool(members) and all(
        m is bool or typing.get_origin(m) is typing.Literal for m in members
    )


def _field_problem(model: type[BaseModel] | None, key: str, value: Any) -> str | None:
    """Why ``value`` does not fit the config field ``key``, or ``None``."""
    info = model.model_fields.get(key) if model is not None else None
    if info is None:
        return f"'{key}' is not a field of this visualisation"
    try:
        hint = Annotated[info.annotation, *info.metadata] if info.metadata else info.annotation
        TypeAdapter(hint).validate_python(value)
    except ValidationError as exc:
        return f"{key}: {' '.join(str(exc).split())[:200]}"
    return None


def _revise_advanced(
    raw: dict[str, Any],
    tile: dict[str, Any],
    collection: dict[str, Any],
    entry: dict[str, Any],
    annotations: list[dict[str, str]],
) -> tuple[str, int]:
    """Fill ``entry`` from an advanced visualisation's ``set``; ``(refusal, unsourced)``."""
    kind = str(tile.get("kind"))
    updates = raw.get("set")
    if updates is not None and not isinstance(updates, dict):
        return "'set' must be an object of config fields", 0
    model = _kind_models().get(kind)
    if raw.get("color") is not None:
        # A figure's 'color' means the kind's colour role field here.
        roles = _colour_fields(model)
        role = next((r for r in ("color_col", "category_col") if r in roles), None) or (
            roles[0] if len(roles) == 1 else None
        )
        if role is None:
            accepted = ", ".join(roles) or "none: this visualisation has no colour field"
            return (
                f"{kind} takes no 'color'; its colour fields are {accepted} (give them in 'set')",
                0,
            )
        updates = {role: raw["color"], **(updates or {})}
    marks = _mark_fields(kind)
    binds = tile.get("binds") or {}
    kept: dict[str, Any] = {}
    for key, value in (updates or {}).items():
        info = model.model_fields.get(key) if model is not None else None
        if info is None:
            return f"'{key}' is not a field of {kind}", 0
        if key in marks:
            pass
        elif _is_colour_role(key):
            problem = _colour_problem(value, collection)
            if problem:
                return problem, 0
        elif not _is_display(key, info.annotation):
            return (
                f"'{key}' is a data role of {kind}: only its mark fields "
                f"({', '.join(marks) or 'none'}), colour roles and display options can be revised",
                0,
            )
        if problem := _field_problem(model, key, value):
            return problem, 0
        if binds.get(key) != value:
            kept[key] = value
    unsourced = 0
    if any(key in marks for key in kept):
        if annotations:
            entry["annotations"] = annotations
        else:
            # Unsourced marks go; the colour and display options stay.
            kept = {k: v for k, v in kept.items() if k not in marks}
            unsourced = 1
    entry["set"] = kept
    return "", unsourced


def _revise_figure(
    raw: dict[str, Any],
    tile: dict[str, Any],
    collection: dict[str, Any],
    entry: dict[str, Any],
    annotations: list[dict[str, str]],
) -> tuple[str, int]:
    """Fill ``entry`` from a figure's colour and line or band; ``(refusal, unsourced)``."""
    if raw.get("set"):
        return "a figure takes 'axis' and 'at', not 'set'", 0
    colour = raw.get("color")
    if colour is not None:
        if problem := _colour_problem(colour, collection):
            return problem, 0
        if colour != tile.get("color"):
            entry["color"] = colour
    axis, at, to = raw.get("axis"), _number_or_none(raw.get("at")), raw.get("to")
    asked = (
        axis is not None
        or raw.get("at") is not None
        or to is not None
        or (bool(raw.get("annotations")) and colour is None and raw.get("title") is None)
    )
    if not asked:
        return "", 0
    if axis not in ("x", "y") or at is None:
        return "a figure is marked with 'axis' ('x' or 'y') and a numeric 'at'", 0
    if to is not None and _number_or_none(to) is None:
        return "'to' must be a number", 0
    if not annotations:
        return "", 1
    entry.update(axis=axis, at=at, to=_number_or_none(to), annotations=annotations)
    return "", 0


def _check_revise(raw: Any, tab: dict[str, Any]) -> tuple[dict[str, Any] | None, str, int]:
    """One revision of a tile already on the tab: kept with what it changes, or refused with why.

    A revision changes display and marks only, never what is plotted: a figure's
    colour, a title, a sourced line or band; an advanced visualisation's mark
    fields, colour roles and display options. Returns ``(entry, reason,
    unsourced)``: ``unsourced`` counts the annotations dropped for lack of a
    source, plus one when a whole mark is dropped or refused for it.
    """
    if not isinstance(raw, dict):
        return None, "a revise entry must be a JSON object", 0
    catalog = {str(t["tag"]): t for t in tab.get("catalog") or [] if t.get("tag")}
    tag = str(raw.get("tag") or "").strip()
    tile = catalog.get(tag)
    if tile is None:
        return None, f"'{tag}' is not a tile of this tab", 0
    ctype = tile.get("component_type")
    if ctype not in ("figure", "advanced_viz"):
        return None, f"a {ctype} tile cannot be revised", 0
    collections = {str(c.get("tag")): c for c in tab.get("collections") or []}
    collection = collections.get(str(tile.get("collection")), {})
    annotations, dropped = _annotations(raw.get("annotations"))
    entry: dict[str, Any] = {
        "tag": tag,
        "set": {},
        "color": None,
        "title": None,
        "axis": None,
        "at": None,
        "to": None,
        "annotations": [],
        "reason": " ".join(str(raw.get("reason") or "").split())[:_REASON_MAX],
        # Where a "<Tool> default" is stated, for a reader to follow.
        "docs_url": collection.get("docs_url"),
    }
    title = raw.get("title")
    if title is not None:
        text = " ".join(title.split()) if isinstance(title, str) else ""
        if not text or len(text) > _TITLE_MAX:
            return None, f"a title is 1 to {_TITLE_MAX} characters", dropped
        if problem := figure_text.text_problem(text, "title"):
            return None, problem, dropped
        if text != str(tile.get("title") or ""):
            entry["title"] = text
    revise = _revise_figure if ctype == "figure" else _revise_advanced
    refusal, unsourced = revise(raw, tile, collection, entry, annotations)
    if refusal:
        return None, refusal, dropped
    unsourced += dropped
    changed = any(entry[k] for k in ("set", "color", "title")) or entry["axis"] is not None
    if not changed:
        why = (
            "no annotation names its source ('data', a URL or doi, or '<Tool> default')"
            if unsourced > dropped
            else "it changes nothing: name a colour, a title or a sourced mark that differs"
        )
        return None, why, unsourced
    if not entry["reason"]:
        if not entry["annotations"]:
            return None, "give a short reason: why the tile reads better so", unsourced
        entry["reason"] = "; ".join(f"{a['value']} ({a['source']})" for a in entry["annotations"])[
            :_REASON_MAX
        ]
    return entry, "", unsourced


def _change_summary(entry: dict[str, Any]) -> str:
    parts = []
    if entry.get("color"):
        parts.append(f"colour {entry['color']}")
    if entry.get("title"):
        parts.append(f"title '{entry['title']}'")
    parts.extend(f"{k} = {v}" for k, v in (entry.get("set") or {}).items())
    if entry.get("axis") is not None:
        parts.append(f"line on {entry['axis']} at {entry['at']}")
    return ", ".join(parts)


def _trace_refused_revision(run: _Run, tab: dict[str, Any], subject: str, reason: str) -> None:
    run.decisions.append(
        Decision(
            step="figure",
            subject=subject,
            question=f"Does '{subject}' read better revised on tab '{tab['tab']}'?",
            answer="revision refused",
            by="rule",
            reason=reason,
        )
    )


def _revise(
    answers: dict[str, Any],
    tab: dict[str, Any],
    run: _Run,
    model: str,
    kept: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """The revisions the LLM made to existing tiles that pass the rules; the rest are traced.

    Returns ``(kept, refused)``: ``kept`` grows from the revisions already held (a
    repaired answer adds to the first one); ``refused`` pairs each refused tile
    with the reason, for the repair turn.
    """
    kept = [] if kept is None else kept
    refused: list[tuple[str, str]] = []
    raws = answers.get("revise") if isinstance(answers, dict) else None
    if not isinstance(raws, list):
        # The former key, while an older prompt or model still answers with it.
        raws = answers.get("annotate") if isinstance(answers, dict) else None
    for raw in raws if isinstance(raws, list) else []:
        entry, reason, unsourced = _check_revise(raw, tab)
        run.unsourced += unsourced
        subject = (
            entry["tag"] if entry else str((raw or {}).get("tag") if isinstance(raw, dict) else "?")
        )
        question = f"Does '{subject}' read better revised on tab '{tab['tab']}'?"
        if entry is None:
            # Traced once the repair turn has had its say.
            refused.append((subject, reason))
            continue
        if any(e["tag"] == entry["tag"] for e in kept):
            _trace_refused_revision(run, tab, subject, "the tile is revised twice")
            continue
        kept.append(entry)
        run.decisions.append(
            Decision(
                step="figure",
                subject=entry["tag"],
                question=question,
                answer="revised",
                by="llm",
                model=model,
                reason=f"{entry['reason']} ({_change_summary(entry)})"[:500],
            )
        )
    return kept, refused


def _card_of(key: Any, cards: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A card named by its tag, or by its 1-based number in the prompt's list."""
    text = str(key).strip()
    found = next((c for c in cards if str(c.get("tag")) == text), None)
    if found is None and text.isdigit() and 1 <= int(text) <= len(cards):
        found = cards[int(text) - 1]
    return found


def _check_card_titles(
    raw: Any, tab: dict[str, Any], kept: dict[str, str] | None = None
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """The card titles the LLM wrote that pass the rules, and the ones that do not, with why.

    A title is 1 to ``CARD_TITLE_MAX`` characters with no digit (but in a name) and no
    dash (:mod:`figure_text`), and no two cards of the tab share one. ``kept`` holds the
    titles a first answer already settled; the result is ``(kept + new, refused)``,
    ``refused`` pairing each card key with the reason, for the repair turn.
    """
    kept = dict(kept or {})
    refused: list[tuple[str, str]] = []
    if not isinstance(raw, dict):
        return kept, refused
    cards = [c for c in tab.get("cards") or [] if c.get("tag")]
    now = {str(c["tag"]): kept.get(str(c["tag"]), str(c.get("title") or "")) for c in cards}
    for key, value in raw.items():
        card = _card_of(key, cards)
        if card is None:
            refused.append((str(key), f"'{key}' is not a card of this tab"))
            continue
        tag = str(card["tag"])
        problem = figure_text.card_title_problem(value)
        if problem:
            refused.append((tag, problem))
            continue
        title = " ".join(str(value).split())
        if title == now[tag]:
            continue
        taken = {t.casefold() for other, t in now.items() if other != tag}
        if title.casefold() in taken:
            refused.append((tag, f"another card of the tab is already titled '{title}'"))
            continue
        now[tag] = title
        kept[tag] = title
    return kept, refused


def _card_titles(
    answers: dict[str, Any],
    tab: dict[str, Any],
    run: _Run,
    model: str,
    kept: dict[str, str] | None = None,
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Check the answer's ``card_titles``; record each kept one as a revision of its card."""
    raw = answers.get("card_titles") if isinstance(answers, dict) else None
    before = dict(kept or {})
    titles, refused = _check_card_titles(raw, tab, kept)
    current = {str(c.get("tag")): str(c.get("title") or "") for c in tab.get("cards") or []}
    for tag, title in titles.items():
        if tag in before:
            continue
        run.card_titles += 1
        run.decisions.append(
            Decision(
                step="figure",
                subject=tag,
                question=f"Does card '{tag}' read better as '{title}' on tab '{tab['tab']}'?",
                answer="revised",
                by="llm",
                model=model,
                reason=f"card title: '{current.get(tag, '')}' to '{title}'"[:500],
            )
        )
    return titles, refused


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


_KEEP, _SET_ASIDE = "keep", "set aside"


def _judge_usefulness(tab: dict[str, Any], outcome: _Outcome, run: _Run, model: str) -> None:
    """Jev's verdict on each accepted proposal: does it add to the tab's catalog tiles?

    Only a sure "set aside" removes a proposal; it stays in ``outcome.rejected``
    with its component, so the dashboard can list it and add it back. Below the
    floor, or with Jev off, the LLM's proposal stands.
    """
    tiles = [str(t.get("title") or t.get("tag")) for t in tab.get("catalog") or []]
    if not tiles or not decide.jev_enabled():
        return
    floor = settings.ai.jev_min_confidence
    already = "The tab already shows: " + "; ".join(tiles) + "."
    for proposal in list(outcome.accepted):
        title = str(proposal.component.get("title") or proposal.tag)
        criteria = (
            f"Does '{title}' help answer '{tab.get('question') or tab['tab']}' "
            "beyond the tiles already on the tab?"
        )
        before = agent_trace.last()
        decision = decide.decide_choice(
            _state(tab),
            criteria,
            [_KEEP, _SET_ASIDE],
            keep_unsure=True,
            descriptions=[
                f"It adds a reading. {_describe(proposal)}",
                f"It adds nothing. {already}",
            ],
        )
        jev = agent_trace.last()
        if jev is None or jev is before or jev.agent != "jev":
            jev = None
        else:
            jev.role = f"usefulness of {title}"
            jev.components = [proposal.tag]
        if decision is None or str(decision.value) not in (_KEEP, _SET_ASIDE):
            run.decisions.append(
                Decision(
                    step="figure",
                    subject=proposal.tag,
                    question=criteria,
                    answer=_KEEP,
                    by="llm",
                    model=model,
                    reason="the decision model was off; the LLM's proposal stands",
                )
            )
            continue
        if decision.confidence < floor:
            run.decisions.append(
                Decision(
                    step="figure",
                    subject=proposal.tag,
                    question=criteria,
                    answer=_KEEP,
                    by="llm",
                    model=model,
                    reason=(
                        f"the decision model was unsure ({decision.confidence:.2f}, below the "
                        f"{floor:.2f} floor), so its answer was not used; the LLM's proposal stands"
                    ),
                )
            )
            continue
        verdict = str(decision.value)
        aside = verdict == _SET_ASIDE
        reason = (
            f"Jev: set aside ({decision.confidence:.2f}), it adds nothing the tab does not "
            "already answer"
            if aside
            else f"Jev: kept ({decision.confidence:.2f}), it adds a reading the tab lacks"
        )
        run.decisions.append(
            Decision(
                step="figure",
                subject=proposal.tag,
                question=criteria,
                answer=verdict,
                by="jev",
                options=[_KEEP, _SET_ASIDE],
                model=str(settings.ai.jev_model),
                confidence=decision.confidence,
                probabilities=decision.probabilities,
                reason=reason,
            )
        )
        if not aside:
            run.jev_kept += 1
            continue
        run.jev_set_aside += 1
        outcome.accepted.remove(proposal)
        run.used_tags.discard(proposal.tag)
        outcome.rejected.append(
            {
                "title": title,
                "reason": reason,
                "by": "jev",
                "confidence": decision.confidence,
                "component": proposal.component,
                "tag": proposal.tag,
            }
        )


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


def _repair_messages(
    messages: list[dict[str, Any]],
    answers: dict[str, Any],
    outcome: _Outcome,
    refused_revisions: list[tuple[str, str]],
    refused_cards: list[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """The first answer replayed, then every refused item with its reason."""
    lines = []
    if outcome.refused:
        lines.append("Proposals refused:\n" + outcome.errors())
    if refused_revisions:
        lines.append(
            "Revisions refused:\n"
            + "\n".join(f"- [{tag}]: {why}" for tag, why in refused_revisions)
        )
    if refused_cards:
        lines.append(
            "Card titles refused:\n" + "\n".join(f"- [{tag}]: {why}" for tag, why in refused_cards)
        )
    return [
        *messages,
        {"role": "assistant", "content": json.dumps(answers, ensure_ascii=False)[:6000]},
        {
            "role": "user",
            "content": (
                "\n\n".join(lines) + "\n\nThe other items of your answer are kept. Answer with "
                "the same JSON shape and resend only the corrected items (proposals under "
                "'proposals', revisions under 'revise', card titles under 'card_titles'): fix the "
                "bindings using only the columns listed for the collection, write titles without "
                "numbers from the data, or drop what cannot be fixed. Return "
                '{"proposals": [], "revise": [], "card_titles": {}} when nothing can be corrected.'
            ),
        },
    ]


def _merge(first: _Outcome, second: _Outcome) -> _Outcome:
    """The first answer's kept figures plus the repaired ones; resent refusals stand in for the first."""
    return _Outcome(
        accepted=[*first.accepted, *second.accepted],
        rejected=[
            *(r for r in first.rejected if r not in first.refused),
            *second.rejected,
        ],
        schema_failed=second.schema_failed,
        unsourced=first.unsourced + second.unsourced,
        proposed=first.proposed - len(first.refused) + second.proposed,
        refused=second.refused,
        keys=first.keys | second.keys,
    )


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
    revised, refused_revisions = _revise(answers, tab, run, model)
    card_titles, refused_cards = _card_titles(answers, tab, run, model)
    if outcome.refused or refused_revisions or refused_cards:
        # Something was refused: one repair turn with every reason, not more than one.
        repaired = author._ask(
            complete,
            _repair_messages(messages, answers, outcome, refused_revisions, refused_cards),
            model,
            out,
            what,
        )
        if repaired:
            call = agent_trace.last()
            again = _judge(repaired, tab, max_per_tab, run, counts, prior=outcome)
            _settle_call(call, again)
            outcome = _merge(outcome, again)
            revised, still = _revise(repaired, tab, run, model, revised)
            # Refused in the first answer, not resent and not repaired: still refused.
            held = {e["tag"] for e in revised} | {tag for tag, _ in still}
            refused_revisions = [r for r in refused_revisions if r[0] not in held] + still
            card_titles, still_cards = _card_titles(repaired, tab, run, model, card_titles)
            held_cards = set(card_titles) | {tag for tag, _ in still_cards}
            refused_cards = [r for r in refused_cards if r[0] not in held_cards] + still_cards
    for tag, why in [*refused_revisions, *refused_cards]:
        _trace_refused_revision(run, tab, tag, why)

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
    _judge_usefulness(tab, outcome, run, model)
    preferred = _arbitrate(tab, outcome.accepted, run, model)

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
        "revised": revised,
        "card_titles": card_titles,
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
    revised = {t["tab"]: [e["tag"] for e in t["revised"]] for t in out.tabs if t.get("revised")}
    if revised:
        step.outputs["revised"] = revised
    retitled = {t["tab"]: sorted(t["card_titles"]) for t in out.tabs if t.get("card_titles")}
    if retitled:
        step.outputs["card_titles"] = retitled
    if run.jev_kept or run.jev_set_aside:
        step.outputs["judged"] = {"kept": run.jev_kept, "set_aside": run.jev_set_aside}
        if run.jev_set_aside:
            step.summary += f"; Jev set {run.jev_set_aside} aside"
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
