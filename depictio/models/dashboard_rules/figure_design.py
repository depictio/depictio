"""Design a tab's figures from the question it answers (RULES.md 14, 17 and 21).

The composer finds every render the catalog offers for a tab's collections, often
a dozen bars and histograms. Shown as they come, they answer no question. This
step picks, per tab:

1. the *form* of each candidate (what kind of question it answers: a per-sample
   QC verdict, a distribution, a composition, agreement between tools...), from
   its component type and kind, and drops the ones whose data cannot draw them;
2. the forms the tab's stage asks for, in order (``STAGE_FORMS``), and the best
   candidate of each, at most ``MAX_OPEN_SECTIONS`` open sections of at most two
   tiles, the rest in one collapsed section or left out, each with its reason;
3. how each kept figure reads: a per-sample bar becomes a sorted code figure
   coloured by the group with the cohort median dashed (a reference the data
   defines, RULES 17), a scatter of two readings of one measure gets its
   diagonal, a volcano draws only the cut-off that has a source;
4. the description, in the order RULES 14 asks: a question, what each mark is,
   ``How to read:``, ``Lines and annotations:`` (saying when nothing is drawn),
   ``Source:``.

Pure functions over the lite component dicts and a profile of each collection's
columns (``CollectionProfile``), so the CLI composer and the API can both call it.
Every choice comes back as a :class:`FigureChoice`, the stuff a component's
provenance sheet (fiche) and the run trace are made of.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

MAX_OPEN_SECTIONS = 3
MAX_TILES_PER_SECTION = 2
MAX_FOLDED = 4

#: Private keys of a tile the composer built from a catalog render. Set while the tab is
#: composed, read here, and removed before the dashboard is written: neither is a field of
#: any component. ``_catalog_marks``: the marks the render draws, as ``{kind, value, source,
#: reading, fields, axis, number}`` (``source``: ``"<cite> (<url>)"`` or ``"data"``; ``fields``:
#: the config fields a mark filled; ``axis``: ``x`` / ``y`` or None; ``number``: the mark's own
#: value as text, or None). ``_reading``: ``{text, url}``, the output's reading guide and the
#: tool's documentation page.
CATALOG_MARKS_KEY = "_catalog_marks"
READING_KEY = "_reading"

#: The source of a cut-off the viewer draws by default and nobody published.
VIEWER_DEFAULT = "the viewer's default display cut-off, not a published one"

_BH_SOURCE = (
    "a 5% false discovery rate (Benjamini and Hochberg, doi:10.1111/j.2517-6161.1995.tb02031.x)"
)

#: Forms, in the words of RULES 21, with the section a tab shows them in.
FORM_SECTIONS: dict[str, str] = {
    "qc_pass": "Per-sample QC",
    "distribution": "Distributions",
    "composition": "Composition",
    "similarity": "Sample similarity",
    "differential": "Differential results",
    "concordance": "Agreement",
    "ranking": "Top items",
    "relation": "Relationships",
    "record": "Records",
    "attrition": "What survives each step",
    "group_compare": "Groups",
    "genome": "Along the genome",
    "depth": "Coverage",
    "profile": "Profiles",
    "detail": "Details",
}

FORM_ICONS: dict[str, str] = {
    "qc_pass": "mdi:check-decagram",
    "distribution": "mdi:chart-bell-curve",
    "composition": "mdi:chart-bar-stacked",
    "similarity": "mdi:chart-scatter-plot",
    "differential": "mdi:chart-scatter-plot",
    "concordance": "mdi:set-merge",
    "ranking": "mdi:chart-bar",
    "relation": "mdi:chart-scatter-plot",
    "record": "mdi:file-document-outline",
    "attrition": "mdi:relation-many-to-many",
    "group_compare": "mdi:scale-balance",
    "genome": "mdi:dna",
    "depth": "mdi:chart-areaspline",
    "profile": "mdi:chart-line",
    "detail": "mdi:chart-box-outline",
}

_VIZ_FORMS: dict[str, str] = {
    "embedding": "similarity",
    "complex_heatmap": "similarity",
    "volcano": "differential",
    "ma": "differential",
    "qq": "differential",
    "da_barplot": "differential",
    "enrichment": "differential",
    "upset_plot": "concordance",
    "dot_plot": "concordance",
    "confusion_matrix": "concordance",
    "ranked_table": "ranking",
    "ranked_distribution": "ranking",
    "scatter_xy": "relation",
    "pr_benchmark": "relation",
    "record_card": "record",
    "sankey": "attrition",
    "group_compare": "group_compare",
    "genome_view": "genome",
    "manhattan": "genome",
    "lollipop": "genome",
    "ideogram": "genome",
    "cnv_profile": "genome",
    "genome_chord": "genome",
    "oncoplot": "genome",
    "coverage_track": "depth",
    "stacked_bar": "composition",
    "stacked_taxonomy": "composition",
    "sunburst": "composition",
    "class_composition": "composition",
    "profile": "profile",
    "rarefaction": "profile",
    "damage_profile": "profile",
    "knee_plot": "profile",
    "parallel_coordinates": "qc_pass",
    # The kinds below the first group were drawn by the generic "detail" fallback;
    # naming them keeps a designer's proposal of one of them in a section that says
    # what it answers (the test lists every kind of the schemas).
    "allele_grid": "genome",
    "contact_map": "genome",
    "domain_architecture": "detail",
    "fusion_structure": "genome",
    "gene_arrow_track": "genome",
    "gsea_running_score": "differential",
    "hmm_logo": "detail",
    "metric_ci_bars": "ranking",
    "molecule_3d": "detail",
    "msa": "detail",
    "pae_matrix": "detail",
    "pedigree": "detail",
    "phylogenetic": "similarity",
    "ramachandran": "detail",
    "roc_pr_curve": "relation",
    "sashimi": "genome",
    "secondary_structure": "detail",
    "sequence_track": "detail",
    "signal_matrix": "profile",
    "spatial_cells": "detail",
    "transcript_structure": "genome",
}

#: Forms that make a subject of their own: in the reference templates they get a
#: tab (Sample space, Caller agreement, Locus) rather than a section of a stage.
#: Form -> (tab title, the question it answers, icon).
SUBJECT_TABS: dict[str, tuple[str, str, str]] = {
    "similarity": ("Sample space", "Which samples are alike?", "mdi:chart-scatter-plot"),
    "concordance": ("Agreement", "Do the tools agree on the calls?", "mdi:set-merge"),
    "genome": ("Genome", "Where on the genome do the calls fall?", "mdi:dna"),
}

#: Kinds that place rows along the genome: the "genome" form, and coverage tracks.
GENOME_KINDS: frozenset[str] = frozenset(
    {kind for kind, form in _VIZ_FORMS.items() if form == "genome"} | {"coverage_track"}
)

#: The forms a tab of each stage answers with, most telling first (RULES 21).
STAGE_FORMS: dict[str, tuple[str, ...]] = {
    "qc": ("qc_pass", "distribution", "composition", "relation", "profile"),
    "alignment": ("qc_pass", "depth", "distribution", "composition", "profile"),
    "quantification": ("similarity", "distribution", "ranking", "composition"),
    "peaks": ("genome", "distribution", "concordance", "composition", "profile"),
    "variants": ("composition", "genome", "concordance", "ranking", "distribution"),
    "fusions": ("ranking", "concordance", "genome", "record"),
    "taxonomy": ("composition", "similarity", "ranking", "concordance"),
    "annotation": ("composition", "ranking", "distribution"),
    "immune": ("composition", "distribution", "profile", "ranking"),
    "differential": ("differential", "ranking", "similarity"),
    "benchmarking": ("relation", "ranking", "qc_pass"),
    "other": ("distribution", "composition", "relation", "ranking", "qc_pass"),
}

#: Tiles that need the whole row (RULES 8, 10).
WIDE_KINDS = frozenset(
    {
        "complex_heatmap",
        "genome_view",
        "upset_plot",
        "coverage_track",
        "manhattan",
        "oncoplot",
        # Drawn along a coordinate axis, a lane or a row per feature: they need the width.
        "sashimi",
        "transcript_structure",
        "gene_arrow_track",
        "fusion_structure",
        "allele_grid",
        "signal_matrix",
        "msa",
        "sequence_track",
        "domain_architecture",
        "secondary_structure",
    }
)

_SAMPLE_WORDS = frozenset({"sample", "samples", "sample_id", "library", "run", "id", "name"})

#: The questions a figure of each form answers, lead of its description (RULES 14).
_FORM_QUESTIONS: dict[str, str] = {
    "qc_pass": "Does every sample reach the level of the others on {y}?",
    "distribution": "How does {y} spread across the samples?",
    "composition": "What is each sample made of?",
    "similarity": "Which samples are alike?",
    "differential": "What changes between the conditions?",
    "concordance": "Do the tools agree?",
    "ranking": "Which items lead on {y}?",
    "relation": "How do {x} and {y} go together?",
    "record": "What does one record hold?",
    "attrition": "How much survives each step?",
    "group_compare": "Do the groups differ on {y}?",
    "genome": "Where on the genome do the calls fall?",
    "depth": "How deep is the coverage along the genome?",
    "profile": "How does each sample's curve run?",
    "detail": "What does {title} show?",
}

_FORM_HOW_TO_READ: dict[str, str] = {
    "qc_pass": "bars well below the dashed median are the samples to check first; "
    "click one to filter the tab to it.",
    "distribution": "a long tail or a second peak marks samples that behave apart; "
    "compare the spread before trusting a median.",
    "composition": "parts that change size from one sample to the next are the ones to "
    "explain; switch to shares to compare samples of different depth.",
    "similarity": "replicates should sit together and groups apart; a sample far from its "
    "group is the one to check.",
    "differential": "points far from the centre and high up are the strong, significant "
    "changes; hover one for its name.",
    "concordance": "a large shared intersection means the tools agree; a large set of one "
    "tool alone is where they differ.",
    "ranking": "the first bars carry most of the total; a long flat tail means no item dominates.",
    "relation": "points off the trend of the others are the entities to open; click one "
    "for its record.",
    "record": "pick a row or a point to fill the card.",
    "attrition": "the widest drop is the step that removes most; compare it with the "
    "pipeline's expected loss.",
    "group_compare": "boxes that do not overlap differ; the test result says how sure.",
    "genome": "clusters of calls mark regions worth opening in the browser.",
    "depth": "dips mark regions too thin to call; compare samples at the same position.",
    "profile": "curves that leave the bundle are the samples that behave apart.",
    "detail": "hover a mark for its values.",
}


@dataclass(frozen=True)
class ColumnProfile:
    dtype: str
    n_unique: int | None = None
    n_null: int = 0
    # What a figure designer reads to place a cut-off or choose an axis (the composer
    # fills them only when an agent asks): the range of a numeric column, a few
    # values of a text one.
    min: float | None = None
    max: float | None = None
    median: float | None = None
    examples: tuple[str, ...] = ()


@dataclass(frozen=True)
class CollectionProfile:
    """What the design needs of a collection: its rows, its columns, its group column."""

    tag: str
    n_rows: int | None = None
    columns: Mapping[str, ColumnProfile] = field(default_factory=dict)
    group_column: str | None = None
    sample_column: str | None = None


@dataclass(frozen=True)
class Annotation:
    """A mark drawn on a figure, with its value and where the value comes from."""

    kind: str  # "line", "band", "diagonal", "threshold"
    value: str
    source: str  # "data" (the run defines it), VIEWER_DEFAULT, or a citation
    reading: str | None = None  # how to read the figure against this mark, one sentence
    number: str | None = None  # the mark's own value (``0.85``, ``80-90``), when it has one
    on: str | None = None  # the axis label or column the mark sits on


@dataclass
class FigureChoice:
    """One candidate figure and what the design did with it."""

    tag: str
    title: str
    form: str
    collection: str | None
    status: str  # "lead", "kept", "folded", "dropped"
    section: str | None = None
    reason: str = ""
    annotations: list[Annotation] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)
    decided_by: str = "rule"  # "rule", or "llm" / "jev" for a figure an agent proposed
    confidence: float | None = None


@dataclass
class TabDesign:
    question: str
    choices: list[FigureChoice] = field(default_factory=list)
    # The chart tiles the design removed, as deep copies (``section`` popped), in
    # their original order: valid definitions kept so the dashboard can show them
    # as thumbnails and the editor can add one back.
    set_aside: list[dict[str, Any]] = field(default_factory=list)

    @property
    def kept(self) -> list[FigureChoice]:
        return [c for c in self.choices if c.status in ("lead", "kept")]

    @property
    def dropped(self) -> list[FigureChoice]:
        return [c for c in self.choices if c.status == "dropped"]


# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------


def _kwargs(component: Mapping[str, Any]) -> dict[str, Any]:
    return dict(component.get("dict_kwargs") or {})


def _is_sample_axis(column: Any, profile: CollectionProfile | None) -> bool:
    """A column naming the unit of the run: the sample, or any id one row each holds.

    Where the unit is not a sample (an assembly, a library, a target), its id column
    still names one bar per entity, which is what a per-sample QC bar reads.
    """
    if not isinstance(column, str):
        return False
    if profile is not None and profile.sample_column == column:
        return True
    lowered = column.lower()
    if lowered in _SAMPLE_WORDS or lowered.endswith(("_sample", "_id", "_name")):
        return True
    if _norm_column(column) in _SAMPLE_COLUMN_NAMES:  # sampleId, SampleName
        return True
    if profile is not None and profile.n_rows:
        col = profile.columns.get(column)
        return bool(col and col.n_unique == profile.n_rows and col.dtype in _TEXT_DTYPES)
    return False


_TEXT_DTYPES = frozenset({"String", "Utf8", "Categorical", "Enum"})


def form_of(component: Mapping[str, Any], profile: CollectionProfile | None = None) -> str | None:
    """The question a chart tile answers, or None for a card, a table, a filter, a text."""
    ctype = component.get("component_type")
    if ctype == "advanced_viz":
        return _VIZ_FORMS.get(str(component.get("viz_kind") or ""), "detail")
    if ctype != "figure":
        return None
    if component.get("mode") == "code" and not (
        component.get(CATALOG_MARKS_KEY) and component.get("visu_type")
    ):
        # A catalog figure that was turned into code only to draw its marks keeps its
        # chart type, so it keeps the question it answers.
        return "detail"
    visu = str(component.get("visu_type") or "")
    kw = _kwargs(component)
    x = kw.get("x")
    if visu == "bar":
        return "qc_pass" if _is_sample_axis(x, profile) else "ranking"
    if visu in ("box", "violin", "strip"):
        if profile is not None and profile.group_column and x == profile.group_column:
            return "group_compare"
        return "distribution"
    if visu in ("histogram", "ecdf"):
        return "distribution"
    if visu == "scatter":
        return "relation"
    if visu in ("line", "area"):
        return "profile"
    if visu in ("pie", "sunburst", "treemap"):
        return "composition"
    if visu in ("heatmap", "density_heatmap", "imshow"):
        return "similarity"
    return "detail"


# ---------------------------------------------------------------------------
# Substance: can the data draw it at all
# ---------------------------------------------------------------------------

_ROLE_KEYS = ("x", "y", "color", "names", "values", "path")


def _bound_columns(component: Mapping[str, Any]) -> list[str]:
    if component.get("component_type") == "figure":
        kw = _kwargs(component)
        out: list[str] = []
        for key in _ROLE_KEYS:
            value = kw.get(key)
            if isinstance(value, str):
                out.append(value)
            elif isinstance(value, list):
                out += [v for v in value if isinstance(v, str)]
        return out
    config = component.get("config") or {}
    return [
        v for k, v in config.items() if isinstance(v, str) and k.endswith("_col") and v != "auto"
    ]


#: Advanced-viz kinds whose reading only exists across samples, with the config field naming
#: the sample id column. An oncoplot is a samples x genes matrix whose point is the
#: co-occurrence of mutations over samples: one sample leaves one column. A clustered
#: heatmap is included when its row labels are the samples (``index_column`` is the
#: collection's sample column): one row cannot be clustered or compared. Kinds that stay
#: readable with one sample (a rarefaction curve, a stacked bar, a coverage track) are not.
_ACROSS_SAMPLES: dict[str, str] = {
    "oncoplot": "sample_id_col",
    "complex_heatmap": "index_column",
}
_MIN_SAMPLES_ACROSS = 2


def _across_samples_problem(component: Mapping[str, Any], profile: CollectionProfile) -> str | None:
    """A kind that reads across samples, bound to a collection holding fewer than two."""
    kind = component.get("viz_kind")
    role = _ACROSS_SAMPLES.get(str(kind))
    if component.get("component_type") != "advanced_viz" or role is None:
        return None
    config = component.get("config") or {}
    column = config.get(role)
    if kind == "complex_heatmap":
        # Row labels that are not the samples (genes of a wide matrix) say nothing here.
        if not isinstance(column, str) or column != profile.sample_column:
            return None
    named = profile.columns.get(column) if isinstance(column, str) else None
    found = named or (profile.columns.get(profile.sample_column) if profile.sample_column else None)
    if found is None or found.n_unique is None or found.n_unique >= _MIN_SAMPLES_ACROSS:
        return None
    what = str(kind).replace("_", " ")
    return f"one sample: {'an' if what[:1] in 'aeiou' else 'a'} {what} reads across samples"


def substance_problem(
    component: Mapping[str, Any], profile: CollectionProfile | None
) -> str | None:
    """Why the collection cannot draw this tile, or None when it can (or we cannot tell)."""
    if profile is None or not profile.columns:
        return None
    if profile.n_rows == 0:
        return f"{profile.tag} has no rows"
    across = _across_samples_problem(component, profile)
    if across:
        return across
    for column in _bound_columns(component):
        col = profile.columns.get(column)
        if col is None:
            return f"binds {column}, which {profile.tag} does not have"
        if profile.n_rows is not None and col.n_null >= profile.n_rows:
            return f"{column} is empty in {profile.tag}"
    kw = _kwargs(component)
    y = kw.get("y") or kw.get("x")
    if isinstance(y, str) and y in profile.columns:
        n_unique = profile.columns[y].n_unique
        if n_unique is not None and n_unique <= 1 and form_of(component, profile) != "composition":
            return f"{y} holds a single value in {profile.tag}: the figure would be flat"
    return None


# ---------------------------------------------------------------------------
# Reference marks drawn in code (RULES 14, 17)
# ---------------------------------------------------------------------------

#: Plotly-express charts a reference line or band can be drawn on.
MARKABLE_VISU: frozenset[str] = frozenset(
    {
        "scatter",
        "line",
        "area",
        "bar",
        "box",
        "violin",
        "strip",
        "histogram",
        "ecdf",
        "density_heatmap",
    }
)
_NUMERIC_PREFIXES = ("Int", "UInt", "Float", "Decimal")


@dataclass(frozen=True)
class LineSpec:
    """One mark of a code figure.

    ``kind``: ``line`` (at ``at`` on ``axis``), ``band`` (``at`` to ``to``), ``median``
    (of ``column``, read from the rows when the figure runs) or ``diagonal`` (x = y over the
    range of the ``x`` and ``y`` columns).
    """

    kind: str
    axis: str | None = None
    at: float | None = None
    to: float | None = None
    label: str = ""
    column: str | None = None
    x: str | None = None
    y: str | None = None


def _as_mark(mark: Any) -> Any:
    """A catalog mark as an object: a ``CatalogMark``, or its ``model_dump()`` dict."""
    if not isinstance(mark, Mapping):
        return mark
    src = mark.get("source")
    src = src if isinstance(src, Mapping) else {"type": "data", "cite": str(src or "data")}
    return SimpleNamespace(
        kind=mark.get("kind"),
        value=str(mark.get("value") or ""),
        source=SimpleNamespace(
            type=src.get("type", "data"), cite=src.get("cite", ""), url=src.get("url")
        ),
        reading=mark.get("reading"),
        set=dict(mark.get("set") or {}),
        axis=mark.get("axis"),
        at=mark.get("at"),
        to=mark.get("to"),
    )


def short_label(text: str, limit: int = 36) -> str:
    """A mark's value, shortened to what fits beside a line on the plot."""
    head = re.split(r"\s+\(|[,;:]", str(text), maxsplit=1)[0].strip() or str(text).strip()
    if len(head) <= limit:
        return head
    cut = head[:limit].rsplit(" ", 1)[0].rstrip()
    return cut or head[:limit]


def line_statements(lines: Sequence[LineSpec]) -> list[str]:
    """Python statements drawing the marks on ``fig`` (a code figure with ``df`` bound)."""
    out: list[str] = []
    for i, ln in enumerate(lines):
        label = repr(ln.label)
        horizontal = ln.axis == "y"
        pos = "top left" if horizontal else "top right"
        style = "line_dash='dash', line_color='gray'"
        text = f"annotation_text={label}, annotation_position={pos!r}"
        if ln.kind == "median":
            name = f"med_{i}"
            out += [
                f"{name} = df[{ln.column!r}].median()",
                f"if {name} is not None:",
                f"    fig.add_{'h' if horizontal else 'v'}line({ln.axis}={name}, {style}, {text})",
            ]
        elif ln.kind == "line":
            out.append(
                f"fig.add_{'h' if horizontal else 'v'}line({ln.axis}={ln.at!r}, {style}, {text})"
            )
        elif ln.kind == "band":
            lo, hi = f"{ln.axis}0", f"{ln.axis}1"
            out.append(
                f"fig.add_{'h' if horizontal else 'v'}rect({lo}={ln.at!r}, {hi}={ln.to!r}, "
                f"fillcolor='gray', opacity=0.15, line_width=0, {text})"
            )
        elif ln.kind == "diagonal":
            out += [
                f"lo = df.select(pl.min_horizontal(pl.col({ln.x!r}).min(), pl.col({ln.y!r}).min())).item()",
                f"hi = df.select(pl.max_horizontal(pl.col({ln.x!r}).max(), pl.col({ln.y!r}).max())).item()",
                "fig.add_shape(type='line', x0=lo, y0=lo, x1=hi, y1=hi, "
                "line=dict(color='gray', dash='dash'))",
            ]
    return out


def figure_code(
    visu_type: str, dict_kwargs: Mapping[str, Any], lines: Sequence[LineSpec], header: str
) -> str:
    """A plotly-express chart as code, with its marks: what a UI-mode figure draws, plus them.

    Same conventions as :func:`_sorted_bar_code`: ``df`` is the polars frame, the group
    kwargs (colour by selection group) are spread in, and the margin leaves the tile's title
    band alone.
    """
    return "\n".join(
        [
            f"# {header}",
            f"kw = {dict(dict_kwargs)!r}",
            "kw.update(depictio_group_kwargs)",
            f"fig = px.{visu_type}(df.to_pandas(), **kw)",
            *line_statements(lines),
            "fig.update_layout(margin=dict(t=10))",
        ]
    )


def _mark_line(
    mark: Any, visu_type: str | None, dict_kwargs: Mapping[str, Any], code_mode: bool
) -> LineSpec | None:
    """The figure line a catalog mark asks for, or None when this figure cannot draw it."""
    label = short_label(mark.value)
    if mark.kind == "diagonal":
        x, y = dict_kwargs.get("x"), dict_kwargs.get("y")
        if code_mode or visu_type != "scatter" or not isinstance(x, str) or not isinstance(y, str):
            return None
        return LineSpec("diagonal", label=label, x=x, y=y)
    if mark.axis is None or mark.at is None:
        return None
    if mark.kind == "band":
        return None if mark.to is None else LineSpec("band", mark.axis, mark.at, mark.to, label)
    return LineSpec("line", mark.axis, mark.at, label=label)


def figure_mark_lines(
    marks: Sequence[Any], visu_type: str | None, dict_kwargs: Mapping[str, Any], code_mode: bool
) -> list[tuple[Any, LineSpec]]:
    """Each catalog mark a figure of this chart type can draw, with the line that draws it."""
    if not code_mode and visu_type not in MARKABLE_VISU:
        return []
    marks = [_as_mark(m) for m in marks]
    found = [(m, _mark_line(m, visu_type, dict_kwargs, code_mode)) for m in marks]
    return [(m, line) for m, line in found if line is not None]


def config_from_marks(viz_kind: str | None, marks: Sequence[Any]) -> dict[str, Any]:
    """The advanced-viz config fields a render's marks fill (``set``, or a scatter's diagonal)."""
    config: dict[str, Any] = {}
    for mark in marks:
        config.update(_mark_fields(viz_kind, _as_mark(mark)))
    return config


def _mark_fields(viz_kind: str | None, mark: Any) -> dict[str, Any]:
    if mark.set:
        return copy.deepcopy(dict(mark.set))
    if mark.kind == "diagonal" and viz_kind == "scatter_xy":
        return {"reference_line": "diagonal"}
    return {}


def _mark_source(mark: Any) -> str:
    source = mark.source
    if source.type == "data":
        return "data"
    if not source.url or source.url in source.cite:
        return str(source.cite)
    return f"{source.cite} ({source.url})"


def _number_text(value: Any) -> str | None:
    """A plain number as it reads in prose (``0.85``, ``2``); None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return f"{value:g}"


def _mark_number(mark: Any) -> str | None:
    """The numeric value a catalog mark carries: its ``at`` (to ``to``), else the first number of its ``set``."""
    at = _number_text(mark.at)
    if at is not None:
        to = _number_text(mark.to)
        return f"{at}-{to}" if to is not None and mark.kind == "band" else at
    for value in (mark.set or {}).values():
        found = _number_text(value)
        if found is not None:
            return found
    return None


def _mark_record(mark: Any, fields: Sequence[str] = ()) -> dict[str, Any]:
    return {
        "kind": mark.kind,
        "value": mark.value,
        "source": _mark_source(mark),
        "reading": mark.reading,
        "fields": list(fields),
        "axis": mark.axis,
        "number": _mark_number(mark),
    }


def apply_catalog_marks(component: dict[str, Any], marks: Sequence[Any]) -> None:
    """Draw a catalog render's marks on the component it became, in place (RULES 17).

    An advanced viz takes each mark's config fields. A figure draws them: a UI-mode figure
    becomes code (the same chart, plus the lines), a code figure gets the lines appended.
    The marks drawn are recorded under ``CATALOG_MARKS_KEY`` for :func:`describe`; a mark
    the component cannot draw is left out, so a description never explains a line that is
    not there.
    """
    if not marks:
        return
    marks = [_as_mark(m) for m in marks]
    ctype = component.get("component_type")
    recorded: list[dict[str, Any]] = []
    if ctype == "advanced_viz":
        config = component.setdefault("config", {})
        for mark in marks:
            fields = _mark_fields(component.get("viz_kind"), mark)
            if fields:
                config.update(fields)
                recorded.append(_mark_record(mark, list(fields)))
    elif ctype == "figure":
        code_mode = component.get("mode") == "code"
        kw = _kwargs(component)
        visu = component.get("visu_type")
        drawn = figure_mark_lines(marks, str(visu) if visu else None, kw, code_mode)
        if drawn:
            lines = [line for _, line in drawn]
            if code_mode:
                code = str(component.get("code_content") or "").rstrip()
                component["code_content"] = "\n".join([code, *line_statements(lines)])
            else:
                component["mode"] = "code"
                component["code_content"] = figure_code(
                    str(visu),
                    kw,
                    lines,
                    f"The catalog's {visu}, with its reference marks drawn; the description "
                    "gives each mark's value and source.",
                )
            recorded = [_mark_record(m) for m, _ in drawn]
    if recorded:
        component[CATALOG_MARKS_KEY] = recorded


def attach_reading(component: dict[str, Any], text: str | None, url: str | None) -> None:
    """Carry an output's reading guide and its documentation URL to :func:`describe`."""
    if text or url:
        component[READING_KEY] = {"text": text, "url": url}


def _realize_catalog_marks(component: dict[str, Any]) -> None:
    """Draw the marks a caller appended raw under ``CATALOG_MARKS_KEY``, in place.

    A raw entry is a ``CatalogMark.model_dump()`` (its ``source`` a dict); once drawn it
    becomes a recorded one (``source`` a string, ``fields`` set). Idempotent.
    """
    found = component.get(CATALOG_MARKS_KEY)
    if not isinstance(found, list):
        return
    raw = [m for m in found if isinstance(m, Mapping) and isinstance(m.get("source"), Mapping)]
    if not raw:
        return
    kept = [m for m in found if m not in raw]
    if kept:
        component[CATALOG_MARKS_KEY] = kept
    else:
        component.pop(CATALOG_MARKS_KEY, None)
    apply_catalog_marks(component, raw)
    if kept:
        component[CATALOG_MARKS_KEY] = [*kept, *(component.get(CATALOG_MARKS_KEY) or [])]


def _catalog_marks(component: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    found = component.get(CATALOG_MARKS_KEY)
    return [m for m in found if isinstance(m, Mapping)] if isinstance(found, list) else []


def _explained_fields(component: Mapping[str, Any]) -> set[str]:
    """The config fields a catalog mark fills (and describes), so no rule claims them."""
    return {str(f) for m in _catalog_marks(component) for f in m.get("fields") or []}


def _mark_on(component: Mapping[str, Any], mark: Mapping[str, Any]) -> str | None:
    """What a catalog mark sits on: its axis' column, else the config fields it filled."""
    axis = mark.get("axis")
    if axis in ("x", "y"):
        x, y = axes(component)
        column = x if axis == "x" else y
        return _label(column) if column else f"the {axis} axis"
    # An advanced visualisation's line sits on the column of the axis it crosses,
    # a cut-off (score_threshold...) on the column it cuts; config keys are never
    # named to the reader.
    config = component.get("config") or {}
    fields = list(mark.get("fields") or [])
    if "reference_line" in fields:
        column = {"vertical": config.get("x_col"), "horizontal": config.get("y_col")}.get(
            str(config.get("reference_line"))
        )
        return _label(column) if column else None
    for name in fields:
        if name.endswith("_threshold"):
            column = config.get(f"{name[: -len('_threshold')]}_col")
            if isinstance(column, str) and column:
                return _label(column)
    return None


def _catalog_annotations(component: Mapping[str, Any]) -> list[Annotation]:
    return [
        Annotation(
            str(m["kind"]),
            str(m["value"]),
            str(m["source"]),
            m.get("reading") or None,
            number=str(m["number"]) if m.get("number") else None,
            on=_mark_on(component, m),
        )
        for m in _catalog_marks(component)
        if m.get("kind") and m.get("value") and m.get("source")
    ]


def _is_numeric(profile: CollectionProfile | None, column: Any) -> bool:
    if profile is None or not profile.n_rows:
        return False
    col = profile.columns.get(str(column))
    return col is not None and col.dtype.startswith(_NUMERIC_PREFIXES)


def _value_axis(component: Mapping[str, Any]) -> tuple[str, str] | None:
    """Where a distribution chart reads its values: ``(axis, column)``, or None when unclear."""
    kw = _kwargs(component)
    x, y = kw.get("x"), kw.get("y")
    visu = component.get("visu_type")
    if visu in ("histogram", "ecdf"):
        if isinstance(x, str) and y is None:
            return "x", x
        if isinstance(y, str) and x is None:
            return "y", y
        return None
    if visu in ("box", "violin", "strip"):
        horizontal = kw.get("orientation") == "h"
        if isinstance(y, str) and not horizontal:
            return "y", y
        if isinstance(x, str) and (horizontal or y is None):
            return "x", x
    return None


# ---------------------------------------------------------------------------
# Annotations and descriptions
# ---------------------------------------------------------------------------


def _label(column: Any) -> str:
    return re.sub(r"[_\s]+", " ", str(column or "the value")).strip()


def _unit(column: Any) -> str:
    """The entity an id column names: ``assembly_id`` -> assembly."""
    text = re.sub(r"(_id|_name|_sample)$", "", str(column or "")).strip("_")
    return _label(text) or "sample"


def axes(component: Mapping[str, Any]) -> tuple[Any, Any]:
    """The x and y columns a chart tile binds, before any rewrite of it."""
    kw = _kwargs(component)
    config = component.get("config") or {}
    x = kw.get("x") or config.get("x_col")
    y = kw.get("y") or config.get("y_col") or config.get("value_col")
    if y is None and kw.get("x") is not None and component.get("visu_type") == "histogram":
        y, x = kw.get("x"), None
    return x, y


#: Legend title and the two sides of the dashed cohort median a bar is coloured by when the
#: run has no group column. The median is the run's own reference (RULES 17).
_SIDE_TITLE = "vs cohort median"
_SIDE_ABOVE = "above the cohort median"
_SIDE_BELOW = "at or below the cohort median"


def _sorted_bar_code(x: str, y: str, group: str | None) -> str:
    """A bar per entity, sorted, coloured by the group (else by its side of the median).

    The cohort median is dashed (RULES 17). Without a group at render time the colour
    carries the verdict: above the median, or at or below it. The two colours come from
    the active Plotly template, since ``px`` takes them from its colorway.
    """
    grp = repr(group) if group else "None"
    return "\n".join(
        [
            f"# One bar per {_unit(x)}, sorted by {_label(y)}; coloured by the group, or with no group",
            f"# by its side of the dashed cohort median ({_SIDE_TITLE}); the colours come from the",
            "# template colorway. The median is a reference the run defines (no published cut-off).",
            f"d = df.filter(pl.col({y!r}).is_not_null()).sort({y!r})",
            f"by = depictio_group_by[0] if depictio_group_by else {grp}",
            "if by is not None and by not in d.columns:",
            "    by = None",
            f"median = d[{y!r}].median() if not d.is_empty() else None",
            f"orders = {{{x!r}: d[{x!r}].to_list()}}",
            "if by is None and median is not None:",
            f"    by = {_SIDE_TITLE!r}",
            "    d = d.with_columns(",
            f"        pl.when(pl.col({y!r}) > median).then(pl.lit({_SIDE_ABOVE!r}))"
            f".otherwise(pl.lit({_SIDE_BELOW!r})).alias(by)",
            "    )",
            f"    orders[by] = [{_SIDE_ABOVE!r}, {_SIDE_BELOW!r}]",
            "colors = depictio_group_kwargs.get('color_discrete_map') or (depictio_category_colors.get(by) if by else None) or {}",
            f"fig = px.bar(d.to_pandas(), x={x!r}, y={y!r}, color=by, color_discrete_map=colors, "
            f"category_orders=orders, labels={{{x!r}: '', {y!r}: {_label(y).capitalize()!r}}}, text_auto='.3s')",
            "if median is not None:",
            "    fig.add_hline(y=median, line_dash='dash', line_color='gray', "
            "annotation_text='cohort median', annotation_position='top left')",
            "fig.update_layout(margin=dict(t=10))",
            "fig.update_xaxes(tickangle=-45, automargin=True)",
        ]
    )


def _one_bar_per_entity(
    kw: Mapping[str, Any], profile: CollectionProfile | None, group: str | None
) -> bool:
    """Whether a bar can become one sorted bar per entity without losing anything.

    Only when each x value is one row (several rows per sample are stacked parts,
    reads per contig say, not one verdict) and no colour other than the group
    splits the bars (``color: contig_class`` is what the figure shows).
    """
    if profile is None or profile.n_rows is None:
        return False
    x_profile = profile.columns.get(str(kw.get("x")))
    if x_profile is None or x_profile.n_unique != profile.n_rows:
        return False
    color = kw.get("color")
    return not color or color == group


def _same_measure(x: Any, y: Any) -> bool:
    """Two readings of one measure (``reads_before``/``reads_after``, ``caller_a_vaf``/...)."""
    if not isinstance(x, str) or not isinstance(y, str) or x == y:
        return False
    words = lambda s: set(re.split(r"[_\W]+", s.lower())) - {"", "a", "b", "x", "y", "1", "2"}  # noqa: E731
    shared = words(x) & words(y)
    return bool(shared) and len(shared) >= max(1, min(len(words(x)), len(words(y))) - 1)


#: Kinds whose adjusted-p cut-off (config field) the viewer draws at 0.05 by default: the
#: false discovery rate Benjamini and Hochberg define (RULES 17).
_FDR_FIELDS: dict[str, str] = {
    "ma": "significance_threshold",
    "da_barplot": "significance_threshold",
    "enrichment": "padj_threshold",
    "group_compare": "fdr_threshold",
}
#: The fold-change line a kind draws by default, with nobody's source: off unless sourced.
_UNSOURCED_EFFECT_FIELDS: dict[str, str] = {
    "ma": "fold_change_threshold",
    "group_compare": "log2fc_threshold",
}
_MIN_ROWS_FOR_CROSSHAIRS = 10


def _distribution_median(
    component: dict[str, Any], profile: CollectionProfile | None
) -> Annotation | None:
    """A UI box, violin or histogram becomes code with the median dashed on it."""
    found = _value_axis(component)
    if found is None or not _is_numeric(profile, found[1]):
        return None
    axis, column = found
    label = _label(column)
    component["mode"] = "code"
    component["code_content"] = figure_code(
        str(component.get("visu_type")),
        _kwargs(component),
        [LineSpec("median", axis, label="median", column=column)],
        f"The catalog's {component.get('visu_type')} of {label}, the median dashed: "
        "a reference the run defines (no published cut-off).",
    )
    return Annotation("line", f"the median of {label}", "data", on=label)


def _scatter_crosshairs(
    component: dict[str, Any], profile: CollectionProfile | None
) -> list[Annotation]:
    """A UI scatter of two different measures gets the median of each, dashed."""
    kw = _kwargs(component)
    x, y = kw.get("x"), kw.get("y")
    if (
        not isinstance(x, str)
        or not isinstance(y, str)
        or profile is None
        or (profile.n_rows or 0) < _MIN_ROWS_FOR_CROSSHAIRS
        or not _is_numeric(profile, x)
        or not _is_numeric(profile, y)
        or _same_measure(x, y)
    ):
        return []
    component["mode"] = "code"
    component["code_content"] = figure_code(
        "scatter",
        kw,
        [
            LineSpec("median", "x", label=f"median {_label(x)}", column=x),
            LineSpec("median", "y", label=f"median {_label(y)}", column=y),
        ],
        "The catalog's scatter, the median of each measure dashed: references the run "
        "defines (no published cut-off).",
    )
    return [
        Annotation("line", f"the median of {_label(x)}", "data", on=_label(x)),
        Annotation("line", f"the median of {_label(y)}", "data", on=_label(y)),
    ]


def _viz_annotations(
    component: dict[str, Any], profile: CollectionProfile | None
) -> list[Annotation]:
    """The rules' marks of an advanced viz, set in its config; a mark a catalog mark fills is its."""
    marks: list[Annotation] = []
    kind = component.get("viz_kind")
    config = component.setdefault("config", {})
    explained = _explained_fields(component)
    if kind == "scatter_xy":
        x_col, y_col = config.get("x_col"), config.get("y_col")
        if "reference_line" in explained:
            return marks
        if _same_measure(x_col, y_col):
            config["reference_line"] = "diagonal"
            marks.append(Annotation("diagonal", "x = y, where both readings agree", "data"))
        elif (
            config.get("reference_line", "none") == "none"
            and profile is not None
            and (profile.n_rows or 0) >= _MIN_ROWS_FOR_CROSSHAIRS
            and y_col in profile.columns
            and profile.columns[y_col].median is not None
        ):
            # The config holds one guide line, so one median: the other axis is left alone.
            config["reference_line"] = "horizontal"
            config["reference_value"] = profile.columns[y_col].median
            config["reference_label"] = f"median {_label(y_col)}"
            marks.append(Annotation("line", f"the median of {_label(y_col)}", "data"))
    elif kind == "volcano":
        config.setdefault("significance_threshold", 0.05)
        if "effect_threshold" not in explained:
            config["effect_threshold"] = 0.0
        if "significance_threshold" not in explained:
            marks.append(Annotation("threshold", "adjusted p 0.05", _BH_SOURCE))
    elif kind in ("manhattan", "genome_view"):
        # The catalog preview draws the data's 95th percentile as the cut-off: a reference
        # the run defines, which the description must say.
        if config.get("score_threshold") is not None and "score_threshold" not in explained:
            score = _label(config.get("score_col") or "the score")
            marks.append(Annotation("threshold", f"95th percentile of {score} in this run", "data"))
    elif kind == "cnv_profile":
        if not {"gain_threshold", "loss_threshold"} & explained:
            gain = config.get("gain_threshold", 0.3)
            loss = config.get("loss_threshold", -0.3)
            marks.append(
                Annotation(
                    "threshold",
                    f"gain above log2 {gain:g} and loss below log2 {loss:g}",
                    VIEWER_DEFAULT,
                )
            )
    elif kind in _FDR_FIELDS or (kind == "dot_plot" and config.get("view") == "enrichment"):
        key = _FDR_FIELDS.get(str(kind), "padj_threshold")
        effect = _UNSOURCED_EFFECT_FIELDS.get(str(kind))
        if effect and effect not in explained:
            config.setdefault(effect, 0.0)
        if key not in explained and config.get(key, 0.05) == 0.05:
            marks.append(Annotation("threshold", "adjusted p 0.05", _BH_SOURCE))
    return marks


def annotate(
    component: dict[str, Any], form: str, profile: CollectionProfile | None
) -> list[Annotation]:
    """Draw the reference marks the rules allow, in place; return what was drawn.

    Every mark is the run's own (a median, a quantile: ``"data"``), one with a citation, or
    a default the viewer draws that nobody published (``VIEWER_DEFAULT``), and says so.
    A mark a catalog render declared is not drawn again here: ``_marks_of`` lists it.
    """
    marks: list[Annotation] = []
    ctype = component.get("component_type")
    if ctype == "figure" and component.get("mode") != "code":
        kw = _kwargs(component)
        visu = component.get("visu_type")
        if form == "qc_pass" and visu == "bar":
            x, y = kw.get("x"), kw.get("y")
            group = profile.group_column if profile is not None else None
            if (
                isinstance(x, str)
                and isinstance(y, str)
                and _one_bar_per_entity(kw, profile, group)
            ):
                component.pop("visu_type", None)
                component.pop("dict_kwargs", None)
                component["mode"] = "code"
                component["code_content"] = _sorted_bar_code(x, y, group)
                component["selection_enabled"] = True
                component["selection_column"] = x
                marks.append(
                    Annotation("line", f"the cohort median of {_label(y)}", "data", on=_label(y))
                )
        elif form == "distribution" and visu in ("box", "violin", "strip", "histogram", "ecdf"):
            median = _distribution_median(component, profile)
            if median is not None:
                marks.append(median)
        elif form == "relation" and visu == "scatter":
            marks += _scatter_crosshairs(component, profile)
    elif ctype == "advanced_viz":
        marks += _viz_annotations(component, profile)
    return marks


def colour_column(component: Mapping[str, Any]) -> str | None:
    """The column a tile is coloured by: a figure's ``color``, an advanced viz's colour role."""
    if component.get("component_type") == "advanced_viz":
        config = component.get("config") or {}
        found = config.get("color_col") or config.get("category_col")
    else:
        found = (component.get("dict_kwargs") or {}).get("color")
    return found if isinstance(found, str) and found else None


def describe(
    component: Mapping[str, Any],
    form: str,
    marks: Sequence[Annotation],
    tools: Sequence[str],
    profile: CollectionProfile | None,
    xy: tuple[Any, Any] | None = None,
) -> str:
    """The chart description in the order of RULES 14.

    ``xy``: the tile's axes, read before :func:`annotate` rewrote it (a bar turned into
    code no longer names them).
    """
    x, y = xy if xy is not None else axes(component)
    title = str(component.get("title") or "this figure")
    question = _FORM_QUESTIONS.get(form, _FORM_QUESTIONS["detail"]).format(
        x=_label(x), y=_label(y), title=title.lower()
    )
    question = (
        question.replace("every sample", f"every {_unit(x)}")
        if _is_sample_axis(x, profile)
        else question
    )
    unit = _unit(x) if _is_sample_axis(x, profile) else "row of the table"
    coloured_by = colour_column(component)
    sorted_bar = _SIDE_TITLE in str(component.get("code_content") or "")
    if coloured_by:
        # The tile's own colour, as drawn: a revision that recoloured it is told, not the
        # collection's default group.
        colour = f", coloured by {_label(coloured_by)}."
    elif sorted_bar and profile is not None and profile.group_column:
        colour = f", coloured by {_label(profile.group_column)}."
    elif sorted_bar:
        # No group: the bar's colour is its side of the dashed median, which the run defines.
        colour = (
            f". With no group column, a bar is coloured by its side of the cohort median "
            f"({_SIDE_ABOVE} or {_SIDE_BELOW})."
        )
    else:
        colour = "."
    each = f"Each mark is one {unit}{colour}"
    if marks:
        # A list, one line per mark, under the label: the popover reads it as such.
        lines = "\n" + "\n".join(_mark_line_text(m) for m in marks)
    else:
        lines = " No line or cut-off is drawn, so the figure places each mark against the others, not against a verdict."
    cited = [m.source for m in marks if m.source not in _UNCITED]
    source = "; ".join(dict.fromkeys(cited)) if cited else (", ".join(tools) or "the run's files")
    reading = component.get(READING_KEY)
    reading = reading if isinstance(reading, Mapping) else {}
    url = str(reading.get("url") or "")
    # The doc page once, after the citations: a cited mark may already link it.
    already = url and (f"({url})" in source or source.endswith(url))
    # A URL ends the line bare: a trailing period would join the link.
    cite = f"{source}, {url}" if url and not already else (source if already else f"{source}.")
    return (
        f"{question} {each}\n\n"
        f"How to read: {_how_to_read(form, reading, marks)}\n\n"
        f"Lines and annotations:{lines}\n\n"
        f"Source: {cite}"
    )


_UNCITED = frozenset({"data", VIEWER_DEFAULT})

#: A number in a mark's text: a range (``2.0-2.1``), a percentage, an ordinal (``95th``). Not
#: one inside a word (``log2``, ``p53``) or a longer number.
_NUMBER_IN_TEXT = re.compile(
    r"(?<![\w.])\d+(?:\.\d+)?(?:\s?[-\u2013]\s?\d+(?:\.\d+)?)?(?:%|st|nd|rd|th)?(?![\w])"
)
_CITE_WITH_URL = re.compile(r"(?P<cite>.*?) \((?P<url>https?://[^\s()]+)\)")
_BARE_URL = re.compile(r"https?://[^\s()]+")


def _bold_numbers(text: str) -> str:
    return _NUMBER_IN_TEXT.sub(lambda m: f"**{m.group(0)}**", text)


def _source_markdown(source: str) -> str:
    """A mark's source as a line of markdown: ``cite (url)`` becomes ``[cite](url)``.

    A cite that is its own URL stays said once (``[url](url)``), as a bare one is.
    """
    if source == "data":
        return "this run's data"
    found = _CITE_WITH_URL.fullmatch(source)
    if found:
        return f"[{found['cite']}]({found['url']})"
    if _BARE_URL.fullmatch(source):
        return f"[{source}]({source})"
    return source


def _mark_line_text(mark: Annotation) -> str:
    """One mark as a list item: its value, where it sits, what it means, where it comes from.

    ``- **0.85** on completeness (threshold): adjusted p 0.85. Source: [cite](url)``. The bold
    value is the mark's own number; a mark without one has the numbers of its text bolded
    in place.
    """
    value = mark.value.strip()
    reading = (mark.reading or "").strip()
    if mark.number:
        head = f"**{mark.number}**"
        meaning = f"{value.rstrip('.')}. {reading}" if reading else value
    else:
        head = _bold_numbers(value)
        meaning = reading or (
            "the run defines it, not a published cut-off" if mark.source == "data" else ""
        )
    # Left out when the value already names it ("the median of coverage").
    on = f" on {mark.on}" if mark.on and mark.on.lower() not in value.lower() else ""
    text = f"- {head}{on} ({mark.kind})"
    if meaning:
        text += f": {meaning if meaning.endswith(('.', '!', '?')) else meaning + '.'}"
    else:
        text += "."
    return f"{text} Source: {_source_markdown(mark.source)}"


def _sentences(text: str) -> int:
    return len(re.findall(r"[.!?](?:\s|$)", text.strip() + " ")) or 1


def _how_to_read(form: str, reading: Mapping[str, Any], marks: Sequence[Annotation]) -> str:
    """The output's own reading guide when the catalog has one, else the form's sentence.

    The first mark's reading follows when the paragraph stays within three sentences.
    """
    text = str(reading.get("text") or "").strip()
    text = (text if text.endswith((".", "!", "?")) else text + ".") if text else ""
    text = text or _FORM_HOW_TO_READ.get(form, _FORM_HOW_TO_READ["detail"])
    extra = next((m.reading.strip() for m in marks if m.reading and m.reading.strip()), "")
    if extra and _sentences(text) + _sentences(extra) <= 3:
        text = f"{text} {extra}"
    return text


# ---------------------------------------------------------------------------
# The tab
# ---------------------------------------------------------------------------

Chooser = Callable[[str, list[dict[str, Any]]], int | None]
"""``(question, candidates) -> index``: a model that may override the rule's lead pick."""


def _score(choice_form: str, wanted: Sequence[str], component: Mapping[str, Any]) -> tuple:
    rank = wanted.index(choice_form) if choice_form in wanted else len(wanted)
    is_viz = component.get("component_type") == "advanced_viz"
    catalog = bool(component.get("use"))
    return (rank, not catalog, not is_viz)


#: Private key of a tile an agent proposed (``form``, ``interest``, ``annotations``,
#: ``decided_by``, ``confidence``, ``rank``). Set by the composer, read here, and removed
#: before the dashboard is written: it is not a field of any component.
DESIGNED_KEY = "_designed"


def _designed(component: Mapping[str, Any]) -> Mapping[str, Any]:
    found = component.get(DESIGNED_KEY)
    return found if isinstance(found, Mapping) else {}


def _form_of_tile(
    component: Mapping[str, Any], profiles: Mapping[str, CollectionProfile]
) -> str | None:
    """The form of a chart tile: the one an agent proposed it for, else the rules' reading."""
    proposed = _designed(component).get("form")
    if proposed in FORM_SECTIONS:
        return str(proposed)
    return form_of(component, profiles.get(str(component.get("data_collection_tag"))))


def _marks_of(
    component: dict[str, Any], form: str, profile: CollectionProfile | None
) -> list[Annotation]:
    """The marks a kept tile draws: its proposer's (each with its source), else the catalog's, then the rules'.

    An agent's annotations stand for the marks it put in the tile's config; the catalog's
    own marks (each with its source) and the rules' (median, diagonal, FDR line, each
    labelled for what it is) are added only when it named none, so a tile never carries a
    mark without a source (RULES 17).
    """
    named = [
        Annotation(str(a["kind"]), str(a["value"]), str(a["source"]))
        for a in _designed(component).get("annotations") or []
        if isinstance(a, Mapping) and a.get("kind") and a.get("value") and a.get("source")
    ]
    if named:
        return named
    _realize_catalog_marks(component)
    return [*_catalog_annotations(component), *annotate(component, form, profile)]


def _kept_choice(
    c: dict[str, Any],
    form: str,
    status: str,
    section: str,
    reason: str,
    marks: list[Annotation],
) -> FigureChoice:
    designed = _designed(c)
    confidence = designed.get("confidence")
    return FigureChoice(
        str(c.get("tag")),
        str(c.get("title") or ""),
        form,
        c.get("data_collection_tag"),
        status,
        section=section,
        reason=str(designed.get("interest") or "") or reason,
        annotations=marks,
        decided_by=str(designed.get("decided_by") or "rule"),
        confidence=float(confidence) if isinstance(confidence, (int, float)) else None,
    )


# ---------------------------------------------------------------------------
# One reading once
# ---------------------------------------------------------------------------

_SAMPLE_COLUMN_NAMES = frozenset({"sample", "samples", "sampleid", "sampleids", "samplename"})


def _norm_column(name: Any) -> str:
    """A column name compared across collections: lower case, no ``_`` or other punctuation,
    and ``sample`` / ``sample_id`` / ``sampleId`` one and the same."""
    text = re.sub(r"[^a-z0-9]+", "", str(name).lower())
    return "sample" if text in _SAMPLE_COLUMN_NAMES else text


def _norm_title(title: Any) -> str:
    """A title compared across collections: its words, lower case, sample spelled one way."""
    words = [
        "sample" if _norm_column(w) == "sample" else w
        for w in re.findall(
            r"[a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", str(title or "")).lower()
        )
    ]
    return " ".join(words)


def reading_keys(component: Mapping[str, Any], form: str) -> list[tuple[Any, ...]]:
    """What makes two tiles of a tab one reading: the same form and chart type on the same
    x and y columns (after :func:`_norm_column`), or the same title (after :func:`_norm_title`).

    Only a figure is compared by its columns: an advanced visualisation binds roles that
    ``x`` and ``y`` do not name (a heatmap's sample column alone says little), so it
    is compared by title only.
    """
    keys: list[tuple[Any, ...]] = []
    if component.get("component_type") == "figure":
        x, y = axes(component)
        if x is not None or y is not None:
            keys.append(
                (
                    "columns",
                    form,
                    component.get("visu_type"),
                    _norm_column(x) if x is not None else "",
                    _norm_column(y) if y is not None else "",
                )
            )
    title = _norm_title(component.get("title"))
    if title:
        keys.append(("title", title))
    return keys


_TITLE_STOPWORDS = frozenset(
    {"a", "an", "the", "of", "per", "by", "in", "on", "and", "for", "to", "sample"}
)
#: Shared title words two same-axis figures need to be one reading. The axes alone
#: say too little: gene and transcript counts per sample, or peak calls and peak
#: overlap, bind the same columns and read different things.
_SAME_READING_WORDS = 0.5


def _title_words(title: Any) -> frozenset[str]:
    """The content words of a title, plural ``s`` stripped."""
    return frozenset(
        w[:-1] if len(w) > 3 and w.endswith("s") else w
        for w in _norm_title(title).split()
        if w not in _TITLE_STOPWORDS
    )


def _same_reading(
    keys: set[tuple[Any, ...]], other: set[tuple[Any, ...]], title: Any, other_title: Any
) -> bool:
    """One reading: the same title, or the same axes with titles that share most words."""
    shared = keys & other
    if any(k[1] == "title" for k in shared):
        return True
    if not shared:
        return False
    a, b = _title_words(title), _title_words(other_title)
    return bool(a and b) and len(a & b) / len(a | b) >= _SAME_READING_WORDS


def _weight(
    component: Mapping[str, Any], profiles: Mapping[str, CollectionProfile]
) -> tuple[int, int]:
    """How much data a tile stands on: its collection's rows, then its columns."""
    profile = profiles.get(str(component.get("data_collection_tag")))
    if profile is None:
        return (0, 0)
    return (profile.n_rows or 0, len(profile.columns))


def _same_reading_dups(
    candidates: list[tuple[dict[str, Any], str]],
    profiles: Mapping[str, CollectionProfile],
    design: TabDesign,
) -> list[tuple[dict[str, Any], str]]:
    """Keep one tile of each reading a tab shows twice across collections; drop the others.

    The same reading from two collections of the same calls (variants per sample as a
    bar, once per caller output) fills a tab with repeats. The tile of the collection
    with more rows is kept, then the one with more columns, then the first. A catalog
    render and an agent's proposal never stand in for one another (the same rule as the
    exact-duplicate check in :func:`design_tab`).
    """
    kept: list[tuple[dict[str, Any], str]] = []
    keys_of: list[set[tuple[Any, ...]]] = []
    for item in candidates:
        c, form = item
        designed = bool(_designed(c))
        keys = {(designed, *k) for k in reading_keys(c, form)}
        dc = c.get("data_collection_tag")
        # Two tiles of one collection are the exact-duplicate and "already drawn" rules' business.
        twin = next(
            (
                i
                for i, other in enumerate(keys_of)
                if kept[i][0].get("data_collection_tag") != dc
                and _same_reading(keys, other, c.get("title"), kept[i][0].get("title"))
            ),
            None,
        )
        if twin is None:
            kept.append(item)
            keys_of.append(keys)
            continue
        incumbent = kept[twin]
        keys_of[twin] |= keys
        if _weight(c, profiles) > _weight(incumbent[0], profiles):
            winner, loser = item, incumbent
            kept[twin] = item
        else:
            winner, loser = incumbent, item
        more = _weight(winner[0], profiles) != _weight(loser[0], profiles)
        design.choices.append(
            FigureChoice(
                str(loser[0].get("tag")),
                str(loser[0].get("title") or ""),
                loser[1],
                loser[0].get("data_collection_tag"),
                "dropped",
                reason=(
                    f"the same reading as '{winner[0].get('title')}' "
                    f"({winner[0].get('data_collection_tag')}), "
                    + ("which has more rows or columns" if more else "listed first")
                ),
            )
        )
    return kept


def design_tab(
    components: list[dict[str, Any]],
    *,
    stage: str,
    question: str,
    profiles: Mapping[str, CollectionProfile],
    tools: Sequence[str] = (),
    chooser: Chooser | None = None,
    preferred: Sequence[str] = (),
    subject: str | None = None,
) -> TabDesign:
    """Pick, annotate, describe and place the chart tiles of one tab, in place.

    ``components``: the tab's component dicts. Chart tiles (figures, advanced viz)
    are re-sectioned by form: kept tiles go to at most ``MAX_OPEN_SECTIONS``
    open sections named after their form, a few more to a collapsed section,
    the rest are removed. Cards, tables, filters and texts are left as they are.
    Returns every choice, for the run's decisions and the components' fiches.

    ``preferred``: tags a figure designer ranked first, in its order; they sort before
    the rules' score, so the first of them leads the tab. A tile an agent proposed
    carries ``DESIGNED_KEY``: it keeps the form and the annotations its proposer gave.

    ``subject``: the form of a subject tab split off its stage (SUBJECT_TABS): it leads.
    """
    design = TabDesign(question=question)
    wanted = STAGE_FORMS.get(stage, STAGE_FORMS["other"])
    if subject is not None:
        wanted = (subject, *(f for f in wanted if f != subject))
    candidates: list[tuple[dict[str, Any], str]] = []
    seen_keys: set[tuple[Any, ...]] = set()
    broken: set[int] = set()  # tiles the data cannot draw: never set aside, nothing to add back
    for c in components:
        form = _form_of_tile(c, profiles)
        if form is None or c.get("viz_kind") == "record_card":
            continue
        profile = profiles.get(str(c.get("data_collection_tag")))
        problem = substance_problem(c, profile)
        if problem:
            broken.add(id(c))
            design.choices.append(
                FigureChoice(
                    str(c.get("tag")),
                    str(c.get("title") or ""),
                    form,
                    c.get("data_collection_tag"),
                    "dropped",
                    reason=problem,
                )
            )
            continue
        key = (
            c.get("component_type"),
            c.get("viz_kind") or c.get("visu_type") or c.get("mode"),
            c.get("data_collection_tag"),
            c.get("title"),
            bool(_designed(c)),  # a proposal never stands in for a catalog render, nor the reverse
        )
        if key in seen_keys:
            design.choices.append(
                FigureChoice(
                    str(c.get("tag")),
                    str(c.get("title") or ""),
                    form,
                    c.get("data_collection_tag"),
                    "dropped",
                    reason="the same chart of the same data as another tile",
                )
            )
            continue
        seen_keys.add(key)
        candidates.append((c, form))
    candidates = _same_reading_dups(candidates, profiles, design)
    ranked = {tag: i for i, tag in enumerate(dict.fromkeys(preferred))}
    candidates.sort(
        key=lambda cf: (
            # A subject tab answers its subject first, whoever ranked another figure first.
            subject is not None and cf[1] != subject,
            ranked.get(str(cf[0].get("tag")), len(ranked)),
            *_score(cf[1], wanted, cf[0]),
        )
    )

    if chooser is not None and candidates:
        picked = chooser(question, [c for c, _ in candidates])
        if picked is not None and 0 < picked < len(candidates):
            candidates.insert(0, candidates.pop(picked))

    by_form: dict[str, list[tuple[dict[str, Any], str]]] = {}
    for c, form in candidates:
        by_form.setdefault(form, []).append((c, form))
    # The lead form first, then the stage's other forms, then whatever is left.
    lead_form = candidates[0][1] if candidates else None
    order = list(dict.fromkeys(f for f in [lead_form, *wanted, *by_form] if f in by_form))

    sections_open: list[str] = []
    kept_ids: set[int] = set()
    folded: list[tuple[dict[str, Any], str]] = []
    first = True
    for form in order:
        members = by_form[form]
        if form == subject:
            # A subject tab's own section shows different collections first.
            firsts: set[Any] = set()
            lead_of = []
            for c, f in members:
                dc = c.get("data_collection_tag")
                lead_of.append(dc in firsts)
                firsts.add(dc)
            members = [m for _, m in sorted(zip(lead_of, members), key=lambda x: x[0])]
        room = MAX_TILES_PER_SECTION if len(sections_open) < MAX_OPEN_SECTIONS else 0
        shown = []
        for c, _ in members:
            if room and len(shown) < room:
                # A wide tile takes the row, so it closes its section; a subject
                # tab's own form is the exception: its wide views stack, one a row.
                wide = c.get("viz_kind") in WIDE_KINDS and form != subject
                if wide and shown:
                    folded.append((c, form))
                    continue
                shown.append(c)
                if wide:
                    room = len(shown)
            else:
                folded.append((c, form))
        if not shown:
            continue
        name = FORM_SECTIONS[form]
        sections_open.append(name)
        for c in shown:
            kept_ids.add(id(c))
            c["section"] = name
            profile = profiles.get(str(c.get("data_collection_tag")))
            xy = axes(c)
            marks = _marks_of(c, form, profile)
            c["description"] = describe(c, form, marks, tools, profile, xy)
            design.choices.append(
                _kept_choice(
                    c,
                    form,
                    "lead" if first else "kept",
                    name,
                    (
                        f"answers '{question}' as {name.lower()}"
                        if first
                        else f"the tab's {name.lower()}, a reading the lead does not give"
                    ),
                    marks,
                )
            )
            first = False

    folded_name = "More figures"
    # A collection an open section already draws gets no second figure below
    # (a bar of the rows a scatter shows): its table holds the rows. A genome
    # view is no repeat: the table cannot say where on the genome the rows fall.
    drawn = {c.get("data_collection_tag") for c in components if id(c) in kept_ids}
    repeats = [
        (c, form)
        for c, form in folded
        if c.get("data_collection_tag") in drawn and form != "genome"
    ]
    folded = [cf for cf in folded if cf not in repeats]
    for c, form in repeats:
        design.choices.append(
            FigureChoice(
                str(c.get("tag")),
                str(c.get("title") or ""),
                form,
                c.get("data_collection_tag"),
                "dropped",
                reason="an open section already draws this collection",
            )
        )
    keep_folded = folded[:MAX_FOLDED]
    for c, form in keep_folded:
        kept_ids.add(id(c))
        c["section"] = folded_name
        profile = profiles.get(str(c.get("data_collection_tag")))
        xy = axes(c)
        c["description"] = describe(c, form, _marks_of(c, form, profile), tools, profile, xy)
        design.choices.append(
            _kept_choice(
                c,
                form,
                "folded",
                folded_name,
                "another reading of a question an open section already answers",
                [],
            )
        )
    for c, form in folded[MAX_FOLDED:]:
        design.choices.append(
            FigureChoice(
                str(c.get("tag")),
                str(c.get("title") or ""),
                form,
                c.get("data_collection_tag"),
                "dropped",
                reason=f"the tab already shows {FORM_SECTIONS[form].lower()} with another tile",
            )
        )

    chart_tags = {
        str(c.get("tag"))
        for c in components
        if _form_of_tile(c, profiles) is not None and c.get("viz_kind") != "record_card"
    }
    for c in components:
        if str(c.get("tag")) in chart_tags and id(c) not in kept_ids and id(c) not in broken:
            aside = copy.deepcopy(c)
            aside.pop("section", None)
            design.set_aside.append(aside)
    components[:] = [
        c for c in components if str(c.get("tag")) not in chart_tags or id(c) in kept_ids
    ]
    titles = {c.tag: c.title for c in design.kept}
    for choice in design.kept:
        choice.alternatives = [
            f"{d.title} ({FORM_SECTIONS[d.form].lower()}): {d.reason}"
            for d in design.choices
            if d.form == choice.form and d.tag not in titles
        ]
    return design


def design_sections(design: TabDesign, hue: str) -> list[dict[str, Any]]:
    """The grid sections the design asks for: open ones by form, then the folded one."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for choice in design.choices:
        if choice.section is None or choice.section in seen:
            continue
        seen.add(choice.section)
        if choice.status == "folded":
            out.append(
                {
                    "name": choice.section,
                    "icon": "mdi:chart-box-multiple-outline",
                    "color": hue,
                    "collapsed": True,
                    "description": "Other readings of this tab's questions",
                }
            )
            continue
        out.append(
            {
                "name": choice.section,
                "icon": FORM_ICONS[choice.form],
                "color": hue,
                "description": _section_description(choice.form, design),
            }
        )
    # Folded last.
    out.sort(key=lambda s: bool(s.get("collapsed")))
    return out


def _section_description(form: str, design: TabDesign) -> str:
    n = sum(1 for c in design.kept if c.form == form)
    text = {
        "qc_pass": "Each sample against the cohort, the ones to check first",
        "distribution": "How the measures spread across the samples",
        "composition": "What each sample is made of",
        "similarity": "Which samples are alike",
        "differential": "What changes between the conditions",
        "concordance": "Where the tools agree and where they differ",
        "ranking": "The items that lead",
        "relation": "How two measures go together",
        "record": "One record at a time",
        "attrition": "What each step keeps",
        "group_compare": "The groups side by side",
        "genome": "Where the calls fall on the genome",
        "depth": "How deep the coverage runs",
        "profile": "Each sample's curve",
        "detail": f"{n} more view{'s' if n > 1 else ''} of the data",
    }[form]
    return text[:90]


def clone(components: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """A deep copy, for a caller that wants to compare before and after."""
    return copy.deepcopy(list(components))
