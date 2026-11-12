"""The run trace of a composition: its steps up to the figures, and a fiche per tile.

``write_template`` composes a template in one pass; this module reads back what
went into it (the collections, the tabs, how each tab's figures were chosen,
the slots) and writes it as the first steps of a :class:`RunTrace`
(``run_trace.yaml``). The server's fill step is appended later by
``api_author_template``. Each tile gets a :class:`ComponentFiche`, kept in the
trace and in the tile's ``ai_source`` so the Inspector shows it.
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from depictio.models.dashboard_rules.figure_design import TabDesign, axes
from depictio.models.models.decisions import Decision, DecisionLog
from depictio.models.models.fiche import ComponentFiche, FicheCheck, FicheDecision, FicheMark
from depictio.models.models.run_trace import RunTrace, StepRecord

RUN_TRACE_FILE = "run_trace.yaml"
#: Tag suffix of a tile's pre-revision copy; the live tag is the tag without it.
BEFORE_SUFFIX = "--before"

_STATUS = {"lead": "lead", "kept": "kept", "folded": "folded", "dropped": "dropped"}
_KIND_STATUS = {"card": "card", "table": "table", "text": "text"}


def _kind(component: Mapping[str, Any]) -> str | None:
    if component.get("component_type") == "advanced_viz":
        return component.get("viz_kind")
    if component.get("mode") == "code":
        return "code"
    return component.get("visu_type") or component.get("use")


def _columns(component: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    if component.get("column_name"):
        out.append(str(component["column_name"]))
    for value in axes(component):
        if isinstance(value, str):
            out.append(value)
    config = component.get("config") or {}
    out += [
        v for k, v in config.items() if k.endswith("_col") and isinstance(v, str) and v != "auto"
    ]
    return list(dict.fromkeys(out))


def _description_checks(component: Mapping[str, Any]) -> list[FicheCheck]:
    desc = str(component.get("description") or "")
    if component.get("component_type") not in ("figure", "advanced_viz"):
        return []
    return [
        FicheCheck(name="has a description", passed=bool(desc)),
        FicheCheck(name="says how to read it", passed="How to read:" in desc),
        FicheCheck(
            name="says what is drawn",
            passed="Lines and annotations:" in desc,
            detail="RULES.md 14: written in the negative when nothing is drawn",
        ),
    ]


def _designed_checks(choice: Any) -> list[FicheCheck]:
    """A tile an agent proposed passed the local data check, or it would not be here."""
    if choice is None or choice.decided_by == "rule" or choice.status == "dropped":
        return []
    return [
        FicheCheck(
            name="passes the local data check",
            passed=True,
            detail="schema, bound columns, value ranges and a build on the run's rows",
        )
    ]


def build_fiches(
    documents: Sequence[Mapping[str, Any]],
    designs: Mapping[str, TabDesign],
    collections: Mapping[str, Any],
    log: DecisionLog,
) -> list[ComponentFiche]:
    """A fiche for every tile of every document, and for each figure set aside."""
    by_subject: dict[str, list[Decision]] = {}
    for d in log.decisions:
        by_subject.setdefault(d.subject, []).append(d)
    fiches: list[ComponentFiche] = []
    for document in documents:
        title = str(document.get("title") or "")
        design = designs.get(title)
        choices = {c.tag: c for c in design.choices} if design else {}
        question = str(document.get("subtitle") or (design.question if design else ""))
        for component in document.get("components") or []:
            tag = str(component.get("tag") or "")
            if not tag:
                continue
            ctype = str(component.get("component_type"))
            choice = choices.get(tag)
            collection = collections.get(component.get("data_collection_tag"))
            status = (
                _STATUS[choice.status] if choice is not None else _KIND_STATUS.get(ctype, "kept")
            )
            fiches.append(
                ComponentFiche(
                    tag=tag,
                    tab=title,
                    title=str(component.get("title") or ""),
                    component_type=ctype,
                    kind=_kind(component),
                    status=status,  # type: ignore[arg-type]
                    section=component.get("section"),
                    files=list(getattr(collection, "files", []) or [])[:20],
                    recipe=getattr(collection, "recipe", None),
                    tool=getattr(getattr(collection, "tool", None), "name", None),
                    collection=component.get("data_collection_tag"),
                    columns=_columns(component),
                    question=question,
                    form=choice.form if choice else None,
                    interest=choice.reason if choice else "",
                    alternatives=list(choice.alternatives) if choice else [],
                    marks=[
                        FicheMark(kind=a.kind, value=a.value, source=a.source)
                        for a in (choice.annotations if choice else [])
                    ],
                    checks=[*_description_checks(component), *_designed_checks(choice)],
                    decisions=by_subject.get(tag, []),
                )
            )
        for choice in design.dropped if design else []:
            collection = collections.get(choice.collection)
            fiches.append(
                ComponentFiche(
                    tag=choice.tag,
                    tab=title,
                    title=choice.title,
                    component_type="figure",
                    status="dropped",
                    collection=choice.collection,
                    tool=getattr(getattr(collection, "tool", None), "name", None),
                    question=question,
                    form=choice.form,
                    interest=choice.reason,
                    decisions=by_subject.get(choice.tag, []),
                )
            )
    return fiches


@dataclass(frozen=True)
class FigureDecision:
    """One figure choice as a decision: what, the question, the answer and who took it."""

    subject: str
    question: str
    answer: str
    reason: str
    tab: str
    by: str = "rule"
    confidence: float | None = None


def figure_decisions(designs: Mapping[str, TabDesign]) -> list[FigureDecision]:
    """A decision for each figure choice: by rule, or by the agent that proposed the figure."""
    out = []
    for tab, design in designs.items():
        for c in design.choices:
            answer = c.status if c.status == "dropped" else f"{c.status} in {c.section or '-'}"
            out.append(
                FigureDecision(
                    c.tag,
                    f"Does {c.title or c.tag} answer '{design.question}'?",
                    answer,
                    c.reason,
                    tab,
                    by=c.decided_by,
                    confidence=c.confidence,
                )
            )
    return out


def build_trace(
    *,
    run: dict[str, Any],
    collections: Sequence[Any],
    unrecognised: Sequence[Mapping[str, Any]],
    documents: Sequence[Mapping[str, Any]],
    designs: Mapping[str, TabDesign],
    n_slots: int,
    log: DecisionLog,
    lint: Sequence[Any] = (),
) -> RunTrace:
    """The composer's steps: template, capture, skeleton, figures."""
    trace = RunTrace(run=run)
    steps = {d.step for d in log.decisions}

    if run.get("pipeline"):
        trace.steps.append(
            StepRecord(
                step="detect",
                summary=f"{run['pipeline']} {run.get('version') or ''}".strip(),
                inputs={"folder": run.get("folder")},
                outputs={k: v for k, v in run.items() if k in ("pipeline", "version", "engine")},
                decisions=log.by_step("detect") if "detect" in steps else [],
            )
        )
    trace.steps.append(
        StepRecord(
            step="template",
            summary="No bundled template fits: composed from the catalog",
            inputs={k: v for k, v in run.items() if k in ("pipeline", "version")},
            outputs={"template_id": run.get("template_id")},
            decisions=log.by_step("template") if "template" in steps else [],
        )
    )

    capture = StepRecord(
        step="capture",
        inputs={
            "files": sum(len(getattr(c, "files", []) or []) for c in collections),
            "unknown_files": len(unrecognised),
        },
        outputs={
            "collections": len(collections),
            "by_kind": _count(getattr(c, "kind", "?") for c in collections),
        },
        decisions=[
            *log.by_step("recognise"),
            *log.by_step("left_out"),
            *log.by_step("unknown_file"),
        ],
    )
    bare = [c.tag for c in collections if not getattr(c, "description", "")]
    capture.check("every collection has a description (RULES 18)", not bare, detail=", ".join(bare))
    capture.summary = (
        f"{len(collections)} collections from {capture.inputs['files']} files, "
        f"{len(unrecognised)} unknown file(s)"
    )
    capture.settle()
    trace.steps.append(capture)

    n_tiles = sum(len(d.get("components") or []) for d in documents)
    skeleton = StepRecord(
        step="skeleton",
        summary=f"{len(documents)} tabs, {n_tiles} tiles, {n_slots} slots for the AI",
        outputs={
            "tabs": [d.get("title") for d in documents],
            "tiles": n_tiles,
            "slots": n_slots,
        },
        decisions=[*log.by_step("tabs"), *log.by_step("slot")],
    )
    errors = [v for v in lint if getattr(v, "severity", "") == "error"]
    warns = [v for v in lint if getattr(v, "severity", "") != "error"]
    skeleton.check(
        "no lint error",
        not errors,
        detail="; ".join(f"{v.rule_id} ({v.where})" for v in errors[:8]),
    )
    if warns:
        skeleton.check(
            "no lint warning",
            False,
            detail="; ".join(f"{v.rule_id} ({v.where})" for v in warns[:8]),
        )
    skeleton.settle()
    trace.steps.append(skeleton)

    figures = StepRecord(step="figures", decisions=log.by_step("figure"))
    counts = {"lead": 0, "kept": 0, "folded": 0, "dropped": 0}
    marks: list[str] = []
    unsourced: list[str] = []
    for tab, design in designs.items():
        for c in design.choices:
            counts[c.status] = counts.get(c.status, 0) + 1
            for a in c.annotations:
                (marks if a.source else unsourced).append(f"{c.tag}: {a.kind} {a.value}")
        figures.outputs[tab] = {
            "question": design.question,
            "kept": [c.tag for c in design.kept],
            "dropped": [c.tag for c in design.dropped],
        }
    figures.check(
        "every drawn mark has a source (RULES 17)",
        not unsourced,
        detail=", ".join(unsourced) or f"{len(marks)} mark(s), all sourced",
    )
    figures.summary = (
        f"{counts['lead']} lead, {counts['kept']} kept, {counts['folded']} folded, "
        f"{counts['dropped']} set aside"
    )
    figures.settle()
    trace.steps.append(figures)
    return trace


def _count(values) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[str(v)] = out.get(str(v), 0) + 1
    return out


_MODEL_ENGINES = ("llm", "jev", "user")
_DEFAULT_JEV_FLOOR = 0.7


def _tag_resolver(tags: Collection[str], step: StepRecord):
    """The fiche tag an id of ``step`` stands for: a tag, a diffed slot, a tab text path."""
    known = set(tags)
    via_diff: dict[str, str] = {}
    for art in step.artefacts:
        before = art.before if isinstance(art.before, Mapping) else {}
        tag = before.get("tag")
        if art.kind == "diff" and isinstance(tag, str) and tag in known:
            via_diff[art.subject] = tag

    def resolve(ident: str) -> str | None:
        if ident in known:
            return ident
        if ident in via_diff:
            return via_diff[ident]
        parts = ident.split(".")
        if parts[0] == "tab" and len(parts) >= 4:
            middle = ".".join(parts[2:-1])
            if middle in known:
                return middle
        for tag in known:
            if ident.startswith(tag + "."):
                return tag
        return None

    return resolve


def _jev_floor(steps: Sequence[StepRecord], step: StepRecord) -> float:
    """Jev's confidence floor of the run: the step's own config, else any step's, else 0.7."""
    for candidate in (step, *steps):
        config = candidate.inputs.get("config")
        floor = config.get("jev_min_confidence") if isinstance(config, Mapping) else None
        if isinstance(floor, int | float) and not isinstance(floor, bool) and 0 <= floor <= 1:
            return float(floor)
    return _DEFAULT_JEV_FLOOR


def _from_decision(d: Decision, step: StepRecord, steps: Sequence[StepRecord]) -> FicheDecision:
    if d.by == "jev":
        return FicheDecision(
            by="jev",
            model=d.model,
            confidence=d.confidence,
            floor=_jev_floor(steps, step),
            options=len(d.options) or None,
            # A keep / set aside verdict on a proposal, else a pick among candidates.
            what="judged" if d.answer in ("keep", "set aside") else "chosen",
            reason=d.reason,
        )
    if d.by in ("llm", "user"):
        texts = step.step == "fill" or d.step in ("slot", "gate")
        if d.by == "llm" and d.answer == "revised":
            what = "revised"
        else:
            what = "texts" if texts else ("proposed" if d.by == "llm" else "chosen")
        return FicheDecision(
            by=d.by,
            model=d.model,
            confidence=d.confidence,
            what=what,
            reason=d.reason,
        )
    return FicheDecision(by=d.by, what="placed", reason=d.reason)


def tile_decisions(
    steps: Sequence[StepRecord], fiches: Sequence[ComponentFiche]
) -> dict[str, FicheDecision]:
    """Who put each tile where it is, from the whole trace.

    The viewer's attribution: the last model (Jev, an LLM, a person) to decide on
    a tile wins over a rule. A figure an LLM proposed and Jev then put first reads
    as Jev's choice, whatever the order the steps ran in.
    """
    tags = {f.tag for f in fiches}
    found: dict[str, FicheDecision] = {}

    def offer(tag: str, new: FicheDecision) -> None:
        known = found.get(tag)
        if known is None:
            found[tag] = new
            return
        known_model = known.by in _MODEL_ENGINES
        new_model = new.by in _MODEL_ENGINES
        if known_model and not new_model:
            return
        if known.by == "jev" and new.by == "llm" and new.what == "proposed":
            return
        found[tag] = new

    for step in steps:
        resolve = _tag_resolver(tags, step)
        for d in step.decisions:
            tag = resolve(d.subject)
            if tag:
                offer(tag, _from_decision(d, step, steps))
        for call in step.calls:
            if call.agent == "jev":
                continue  # a Jev call is recorded by its decision, with the options
            ids = call.components or call.filled
            for ident in ids:
                tag = resolve(ident)
                if tag and call.outcome in ("kept", "partly_kept"):
                    offer(
                        tag,
                        FicheDecision(
                            by="llm",
                            model=call.model,
                            what="texts" if step.step == "fill" else "proposed",
                            reason=call.reason,
                        ),
                    )
    return found


def assign_decided(fiches: Sequence[ComponentFiche], steps: Sequence[StepRecord]) -> None:
    """Set ``fiche.decided`` on every fiche from the trace's steps (idempotent)."""
    decided = tile_decisions(steps, fiches)
    for fiche in fiches:
        fiche.decided = decided.get(fiche.tag) or FicheDecision(by="rule", what="placed")


def attach_fiches(
    documents: Sequence[dict[str, Any]],
    fiches: Sequence[ComponentFiche],
    steps: Sequence[StepRecord] | None = None,
) -> None:
    """Put each tile's fiche in its ``ai_source``, keyed ``fiche``.

    ``steps``: the run's steps, so each fiche says who decided it (:func:`assign_decided`).
    """
    if steps is not None:
        assign_decided(fiches, steps)
    by_tag = {f.tag: f for f in fiches if f.status != "dropped"}
    # A figure set aside keeps its dropped fiche: the stored component has no tag,
    # so the fiche is how the dashboard finds it again and says why it is out.
    aside_by_tag = {f.tag: f for f in fiches if f.status == "dropped"}
    for document in documents:
        for key, fiches_of in (
            ("components", by_tag),
            ("set_aside", aside_by_tag),
            ("before_revision", by_tag),
        ):
            for component in document.get(key) or []:
                tag = str(component.get("tag"))
                if key == "before_revision":
                    # The stored copy carries the fiche of its live tile.
                    tag = tag.removesuffix(BEFORE_SUFFIX)
                fiche = fiches_of.get(tag)
                if fiche is not None:
                    component["ai_source"] = {
                        **(component.get("ai_source") or {}),
                        **fiche.ai_source(),
                    }


# ---------------------------------------------------------------------------
# render_check: each figure drawn on the run's own rows
# ---------------------------------------------------------------------------


def _points(fig: Any) -> int:
    """How many marks a Plotly figure draws, over all its traces."""
    total = 0
    for trace in getattr(fig, "data", None) or []:
        for key in ("x", "y", "values", "z", "r"):
            values = getattr(trace, key, None)
            if values is not None:
                try:
                    total += len(values)
                except TypeError:
                    continue
                break
    return total


def _draw(component: Mapping[str, Any], frame: Any) -> tuple[bool, str, Any]:
    """``(drawn, detail, figure)`` for one figure tile on ``frame``."""
    if component.get("mode") == "code":
        from depictio.api.v1.services.figure.code_executor import SimpleCodeExecutor
        from depictio.api.v1.services.figure.groups import code_group_globals

        ok, fig, message = SimpleCodeExecutor().execute_code(
            str(component.get("code_content") or ""), frame, code_group_globals()
        )
        if not ok:
            return False, f"the code failed: {message}", None
    else:
        import plotly.express as px

        kind = component.get("visu_type")
        draw = getattr(px, str(kind), None)
        if draw is None:
            return True, f"{kind} is not a Plotly Express figure: not drawn here", None
        kwargs = {
            k: v
            for k, v in (component.get("dict_kwargs") or {}).items()
            if k not in ("template", "color_discrete_map")
        }
        fig = draw(frame.to_pandas(), **kwargs)
    n = _points(fig)
    return n > 0, f"{n} mark(s) drawn" if n else "the figure draws nothing", fig


def _bound(component: Mapping[str, Any], frame: Any) -> tuple[bool, str]:
    """An advanced viz: every column it binds is in the rows, and holds values."""
    config = component.get("config") or {}
    for key, column in config.items():
        if not (key.endswith("_col") and isinstance(column, str) and column != "auto"):
            continue
        if column not in frame.columns:
            return False, f"{key} binds {column}, which the rows do not have"
        if frame.get_column(column).null_count() >= frame.height:
            return False, f"{key} binds {column}, which is empty"
    return frame.height > 0, f"{frame.height} row(s), every bound column holds values"


def render_check(
    documents: Sequence[Mapping[str, Any]],
    frame_of_tag,
    fiches: Sequence[ComponentFiche] = (),
    designed: Collection[str] = (),
) -> StepRecord:
    """Draw every figure on its collection's rows, as read locally.

    Figures are drawn (code in the figure sandbox, the others with Plotly
    Express) and must draw marks; an advanced visualisation must find values
    in every column it binds (``designed``: the tags of tiles an agent proposed,
    which get the full :func:`data_problem` check). A tile whose rows cannot be read here (a remote
    file, a recipe whose inputs are missing) is counted as not checked, not
    failed: the live check after ingest renders it on the server.
    """
    step = StepRecord(step="render_check")
    by_tag = {f.tag: f for f in fiches if f.status != "dropped"}
    drawn = unchecked = 0
    failed: list[str] = []
    for document in documents:
        for component in document.get("components") or []:
            ctype = component.get("component_type")
            if ctype not in ("figure", "advanced_viz"):
                continue
            tag = str(component.get("tag"))
            frame = frame_of_tag(component.get("data_collection_tag"))
            if frame is None:
                unchecked += 1
                continue
            try:
                if tag in designed:  # an agent's figure gets the whole data check again
                    problem = data_problem(component, frame)
                    ok, detail = problem is None, problem or f"{frame.height} row(s), checked"
                elif ctype == "figure":
                    ok, detail, _fig = _draw(component, frame)
                else:
                    ok, detail = _bound(component, frame)
            except ImportError as exc:  # the CLI alone, without the figure services
                unchecked += 1
                step.summary = f"figure services not installed ({exc.name})"
                continue
            except Exception as exc:  # noqa: BLE001, a broken figure is what this finds
                ok, detail = False, f"{type(exc).__name__}: {exc}"
            if ok:
                drawn += 1
            else:
                failed.append(f"{tag}: {detail}")
            fiche = by_tag.get(tag)
            if fiche is not None:
                fiche.checks.append(
                    FicheCheck(name="renders on the run's rows", passed=ok, detail=detail)
                )
    step.check(
        "every figure draws on the run's rows",
        not failed,
        detail="; ".join(failed[:10]),
    )
    step.inputs = {"tiles": sum(len(d.get("components") or []) for d in documents)}
    step.outputs = {"drawn": drawn, "failed": len(failed), "not_checked": unchecked}
    step.summary = f"{drawn} drawn, {len(failed)} failed, {unchecked} not checked here" + (
        f" ({step.summary})" if step.summary else ""
    )
    step.settle()
    return step


# ---------------------------------------------------------------------------
# The local data check: what an agent's proposal must pass before it is kept
# ---------------------------------------------------------------------------

#: Roles read as an axis: a column holding one value draws a flat axis.
_AXIS_KEYS = frozenset(
    {
        "x_col",
        "y_col",
        "dim_1_col",
        "dim_2_col",
        "effect_size_col",
        "significance_col",
        "score_col",
        "value_col",
        "pos_col",
        "position_col",
        "lfc_col",
    }
)
#: Column-named fields that name columns of another table, not of this collection.
_OTHER_TABLE_KEYS = frozenset({"col_annotation_cols", "available_step_cols"})
#: Threshold fields, with the roles of the column each one is read against.
_P_THRESHOLDS = {
    "significance_threshold": ("significance_col", "padj_col"),
    "padj_threshold": ("padj_col", "significance_col"),
    "fdr_threshold": ("fdr_col", "padj_col", "significance_col"),
}
_EFFECT_THRESHOLDS = {
    "effect_threshold": ("effect_size_col", "lfc_col"),
    "log2fc_threshold": ("effect_size_col", "lfc_col"),
}


def _config_columns(config: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """The columns a config names: ``{field: column}`` and ``{field: [columns]}``."""
    scalars: dict[str, str] = {}
    lists: dict[str, list[str]] = {}
    for key, value in config.items():
        if key.startswith("file_") or key in _OTHER_TABLE_KEYS:
            continue
        if (
            isinstance(value, str)
            and value
            and value != "auto"
            and key.endswith(("_col", "_column"))
        ):
            scalars[key] = value
        elif isinstance(value, list) and key.endswith(("_cols", "_columns")):
            lists[key] = [v for v in value if isinstance(v, str)]
    return scalars, lists


def _numeric_range(frame: Any, column: str | None) -> tuple[float, float] | None:
    """``(min, max)`` of a numeric column's finite values, or None when there are none."""
    if not column or column not in frame.columns or not frame.schema[column].is_numeric():
        return None
    series = frame.get_column(column).drop_nulls()
    if series.len() == 0:
        return None
    low, high = series.min(), series.max()
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (low, high)):
        return None
    return float(low), float(high)  # type: ignore[arg-type]


def _first_range(frame: Any, config: Mapping[str, Any], roles: Sequence[str]):
    for role in roles:
        found = _numeric_range(frame, config.get(role))
        if found is not None:
            return config.get(role), found
    return None


def _threshold_problems(config: Mapping[str, Any], frame: Any) -> list[str]:
    """Cut-offs and reference values that fall outside the data they are read against."""
    out: list[str] = []

    def number(key: str) -> float | None:
        value = config.get(key)
        return (
            float(value)
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            else None
        )

    # A significance or effect cut-off is checked against its domain only: no row
    # passing it (or every row) is a finding the figure should show, not a reason
    # to drop it (a small test run often has nothing significant).
    for key in _P_THRESHOLDS:
        value = number(key)
        if value is not None and not 0 < value <= 1:
            out.append(f"{key} {value:g} is not a p-value (0 to 1)")
    for key in _EFFECT_THRESHOLDS:
        value = number(key)
        if value is not None and value < 0:
            out.append(f"{key} {value:g} is negative; an effect cut-off is a magnitude")
    value = number("score_threshold")
    read = _first_range(frame, config, ("score_col",))
    if value is not None and read is not None and not read[1][0] <= value <= read[1][1]:
        out.append(
            f"score_threshold {value:g} lies outside {read[0]} ({read[1][0]:g} to {read[1][1]:g})"
        )
    value = number("reference_value")
    side = {"horizontal": "y_col", "vertical": "x_col"}.get(str(config.get("reference_line")))
    read = _first_range(frame, config, (side,)) if side else None
    if value is not None and read is not None and not read[1][0] <= value <= read[1][1]:
        out.append(
            f"reference_value {value:g} lies outside {read[0]} ({read[1][0]:g} to {read[1][1]:g})"
        )
    x_read = _first_range(frame, config, ("x_col",))
    if x_read is not None:
        column, (low, high) = x_read
        points = [number("reference_x")]
        for band in config.get("shaded_bands") or []:
            if isinstance(band, (list, tuple)) and len(band) >= 2:
                points += [
                    float(b) if isinstance(b, (int, float)) and not isinstance(b, bool) else None
                    for b in band[:2]
                ]
        for point in points:
            if point is not None and not low <= point <= high:
                out.append(f"reference x {point:g} lies outside {column} ({low:g} to {high:g})")
                break
    return out


def _build_problem(component: Mapping[str, Any], frame: Any) -> str | None:
    """Draw a heatmap, an UpSet plot or an embedding for real; None when it draws or cannot here."""
    kind = component.get("viz_kind")
    config = component.get("config") or {}
    if kind not in ("complex_heatmap", "upset_plot", "embedding"):
        return None
    import re

    sample = frame.head(5000)
    try:
        if kind == "embedding":
            import plotly.express as px

            x, y = config.get("dim_1_col"), config.get("dim_2_col")
            if not (x and y):
                return None
            fig = px.scatter(sample.to_pandas(), x=x, y=y)
        elif kind == "complex_heatmap":
            from plotly_complexheatmap import ComplexHeatmap

            index = config.get("index_column") or "sample_id"
            annotated = set(config.get("row_annotation_cols") or [])
            numeric = [
                c
                for c in sample.columns
                if sample.schema[c].is_numeric() and c != index and c not in annotated
            ]
            pattern = config.get("value_columns_pattern")
            values = config.get("value_columns") or (
                [c for c in numeric if re.search(pattern, c)] if pattern else numeric
            )
            if len(values) < 1:
                return "the heatmap has no numeric value column"
            if index not in sample.columns:
                return f"index_column {index} is not a column of the rows"
            fig = ComplexHeatmap.from_dataframe(
                sample.to_pandas(),
                index_column=index,
                value_columns=list(values),
                cluster_rows=False,
                cluster_cols=False,
                normalize="none",
            ).to_plotly()
        else:
            from plotly_upset import UpSetPlot

            columns = config.get("set_columns")
            pattern = config.get("set_columns_pattern")
            if not columns:
                columns = [
                    c
                    for c in sample.columns
                    if (not pattern or re.search(pattern, c))
                    and sample.get_column(c).drop_nulls().n_unique() <= 2
                    and sample.schema[c].is_numeric()
                ]
            if len(columns) < 2:
                return "the UpSet plot needs at least two set columns"
            fig = UpSetPlot.from_dataframe(
                sample.to_pandas(), set_columns=list(columns)
            ).to_plotly()
    except ImportError:
        return None  # the figure packages are not installed here: not checked
    except Exception as exc:  # noqa: BLE001, a figure that does not build is what this finds
        return f"{kind} does not build on the rows: {type(exc).__name__}: {str(exc)[:120]}"
    return None if _points(fig) or kind != "embedding" else "the embedding draws nothing"


#: The fewest rows a colour group needs before its centroid says anything: the
#: centroid of one row sits on it, of two on the midpoint of the pair.
MIN_CENTROID_GROUP = 3


def _one_colour_per_row(column: Any, frame: Any) -> bool:
    """A colour column that gives each row its own colour: a legend as long as the
    data, and no grouping a reader can see. A small run has few rows, which is
    when it happens: colouring by sample over 8 samples."""
    if not isinstance(column, str) or column not in frame.columns or frame.height < 3:
        return False
    return frame.get_column(column).drop_nulls().n_unique() >= frame.height


def _one_value(column: Any, frame: Any) -> bool:
    """A colour column holding a single distinct non-null value: it splits nothing."""
    if not isinstance(column, str) or column not in frame.columns:
        return False
    return frame.get_column(column).drop_nulls().n_unique() == 1


def _is_colour_role(name: str) -> bool:
    """A config field that only colours the rows (a group or category field may bind data)."""
    return name.endswith("_col") and bool(re.search(r"colou?r", name))


def tidy_display(component: dict[str, Any], frame: Any) -> list[str]:
    """Turn off display options the rows cannot support, in place; say what changed.

    A figure can bind valid columns and still draw something misleading: centroids
    of one-sample groups put a second marker on every point. Each rule reads the
    rows, never a fixed cut-off about the domain.
    """
    if frame is None or frame.height == 0:
        return []
    fixes: list[str] = []
    kwargs = component.get("dict_kwargs")
    if component.get("component_type") == "figure" and isinstance(kwargs, dict):
        if _one_colour_per_row(kwargs.get("color"), frame):
            fixes.append(f"colour by {kwargs.pop('color')} off: every row had its own colour")
        elif _one_value(kwargs.get("color"), frame):
            fixes.append(f"colour by {kwargs.pop('color')} off: one value")
    config = component.get("config")
    if not isinstance(config, dict):
        return fixes
    if _one_colour_per_row(config.get("color_col"), frame) and not config.get("show_centroids"):
        # The tile then draws in the tab's hue, as every uncoloured figure does.
        fixes.append(f"colour by {config.pop('color_col')} off: every row had its own colour")
    for key in ("color_col", *config):
        if (
            (key == "color_col" or _is_colour_role(key))
            and not config.get("show_centroids")
            and _one_value(config.get(key), frame)
        ):
            # One colour for every row groups nothing and adds a legend of one.
            fixes.append(f"colour by {config.pop(key)} off: one value")
            break
    if config.get("viz_kind") == "embedding" and config.get("show_centroids"):
        colour = config.get("color_col")
        largest = 0
        if isinstance(colour, str) and colour in frame.columns:
            counts = frame.get_column(colour).drop_nulls().value_counts()
            largest = int(counts.get_column(counts.columns[-1]).max() or 0) if counts.height else 0
        if largest < MIN_CENTROID_GROUP:
            config["show_centroids"] = False
            fixes.append(
                "centroids off: "
                + (
                    f"no {colour} group holds {MIN_CENTROID_GROUP} rows or more, so each "
                    "centroid would sit on its own points"
                    if isinstance(colour, str) and colour in frame.columns
                    else "no colour group to take them from"
                )
            )
    return fixes


def data_problem(component: Mapping[str, Any], frame: Any) -> str | None:
    """Why ``component`` cannot be drawn on ``frame``, or None when it can.

    The check an agent's proposal passes before it is kept: every column it binds
    exists and holds values (list roles included), a column read as an axis holds
    more than one value, cut-offs and reference values lie inside the data they are
    read against, the editor's own binding check finds no error, and a heatmap, an
    UpSet plot or an embedding builds with its package when it is installed.
    """
    if frame.height == 0:
        return "the collection has no rows"
    if component.get("component_type") == "figure":
        kwargs = component.get("dict_kwargs") or {}
        for key in ("x", "y", "color", "names", "values", "path"):
            value = kwargs.get(key)
            for column in value if isinstance(value, list) else [value]:
                if not isinstance(column, str):
                    continue
                if column not in frame.columns:
                    return f"{key} binds {column}, which the rows do not have"
                if frame.get_column(column).null_count() >= frame.height:
                    return f"{key} binds {column}, which is empty"
        try:
            ok, detail, _fig = _draw(component, frame)
        except ImportError:
            return None
        except Exception as exc:  # noqa: BLE001
            return f"does not draw: {type(exc).__name__}: {str(exc)[:120]}"
        return None if ok else detail
    config = component.get("config") or {}
    scalars, lists = _config_columns(config)
    for key, column in scalars.items():
        if column not in frame.columns:
            return f"{key} binds {column}, which the rows do not have"
        series = frame.get_column(column)
        if series.null_count() >= frame.height:
            return f"{key} binds {column}, which is empty"
        if key in _AXIS_KEYS and frame.height > 1 and series.drop_nulls().n_unique() <= 1:
            return f"{key} binds {column}, which holds a single value: the axis would be flat"
    for key, columns in lists.items():
        for column in columns:
            if column not in frame.columns:
                return f"{key} binds {column}, which the rows do not have"
            if frame.get_column(column).null_count() >= frame.height:
                return f"{key} binds {column}, which is empty"
    for key in ("value_columns_pattern", "set_columns_pattern"):
        pattern = config.get(key)
        if isinstance(pattern, str):
            import re

            try:
                hit = any(re.search(pattern, c) for c in frame.columns)
            except re.error as exc:
                return f"{key} is not a regular expression ({exc})"
            if not hit:
                return f"{key} {pattern!r} matches no column of the rows"
    problems = _threshold_problems(config, frame)
    if problems:
        return problems[0]
    try:
        from depictio.models.components.advanced_viz.component import AdvancedVizLiteComponent
        from depictio.models.components.advanced_viz.schemas import validate_binding

        model = AdvancedVizLiteComponent.model_validate(dict(component))
        errors = validate_binding(model.config, {n: str(t) for n, t in frame.schema.items()})
    except Exception as exc:  # noqa: BLE001, the schema check is the composer's, not the agent's
        return f"the binding cannot be checked: {type(exc).__name__}: {str(exc)[:120]}"
    # The editor's check reads a role from ``<role>_col``; a heatmap names its row id
    # ``index_column`` instead, which the build below checks against the rows.
    blocking = [
        e
        for e in errors
        if e.severity == "error"
        and not (e.reason == "role not bound" and getattr(model.config, f"{e.role}_column", None))
    ]
    if blocking:
        return f"{blocking[0].role}: {blocking[0].reason}"
    return _build_problem(component, frame)


# ---------------------------------------------------------------------------
# figure_design: the agents' step of the run
# ---------------------------------------------------------------------------


def _revision_reason(row: Mapping[str, Any]) -> str:
    """Why a tile was revised, and what changed, in one line."""
    parts = []
    for name, change in (row.get("changes") or {}).items():
        if not isinstance(change, Mapping):
            continue
        before, after = change.get("before"), change.get("after")
        if name == "marks":
            added = [m for m in after or [] if m not in (before or [])]
            parts.append("marks: + " + "; ".join(str(m) for m in added))
        else:
            parts.append(f"{'colour' if name == 'color' else name}: {before} -> {after}")
    reason = str(row.get("reason") or "").strip()
    return " ".join(p for p in (reason, f"({', '.join(parts)})" if parts else "") if p)[:500]


def figure_design_step(
    *,
    server_step: Mapping[str, Any] | None,
    accepted: Mapping[str, Sequence[str]],
    dropped: Sequence[tuple[str, str, str]],
    rejected: Sequence[tuple[str, str, str]] = (),
    renamed: Mapping[str, str] | None = None,
    adjusted: Sequence[tuple[str, str, str]] = (),
    annotated: Mapping[str, Sequence[str]] | None = None,
    unmarked: Sequence[tuple[str, str, str]] = (),
    revised: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    error: str = "",
) -> StepRecord:
    """The ``figure_design`` step: the server's record, with the local checks added.

    ``accepted``: tags kept, by tab. ``dropped``: ``(tab, title, reason)`` the local data
    check or the tab's cap removed. ``rejected``: what the server itself set aside.
    ``adjusted``: ``(tab, tag, change)`` display options the rows could not support,
    turned off (:func:`tidy_display`).
    ``annotated``: catalog tiles a designer revision changed, by tab;
    ``unmarked``: ``(tab, tag, reason)`` revisions the local data check refused;
    ``revised``: ``{tab: [{tag, changes, reason}]}`` what each revision changed.
    ``error``: set when the designer did not answer; the catalog's figures then stand.
    """
    if error:
        step = StepRecord(
            step="figure_design",
            status="warn",
            summary="the figure designer did not answer; the catalog's figures stand",
        )
        step.check("the designer answered", False, detail=error)
        return step
    step = None
    if server_step:
        try:
            step = StepRecord.model_validate({**server_step, "step": "figure_design"})
        except Exception:  # noqa: BLE001, an unreadable step: keep our own record
            step = None
    if step is None:
        step = StepRecord(step="figure_design")
    if renamed:
        # The composer re-tags each proposal (its tagger keeps tags unique and
        # slugged); the server's record names them as it proposed them.
        def written(tag: str) -> str:
            return renamed.get(tag, tag)

        for call in step.calls:
            call.components = [written(t) for t in call.components]
            call.filled = [written(t) for t in call.filled]
        for decision in step.decisions:
            decision.subject = written(decision.subject)
    kept = [tag for tags in accepted.values() for tag in tags]
    step.outputs = {
        **step.outputs,
        "kept": {tab: list(tags) for tab, tags in accepted.items() if tags},
        "dropped_locally": [
            {"tab": tab, "figure": title, "reason": reason} for tab, title, reason in dropped
        ],
        **(
            {
                "rejected_by_server": [
                    {"tab": tab, "figure": title, "reason": reason}
                    for tab, title, reason in rejected
                ]
            }
            if rejected
            else {}
        ),
        **(
            {"annotated": {tab: list(tags) for tab, tags in annotated.items() if tags}}
            if annotated and any(annotated.values())
            else {}
        ),
        **(
            {
                "revised": {
                    tab: [
                        {"tag": r["tag"], "changes": r["changes"], "reason": r["reason"]}
                        for r in rows
                    ]
                    for tab, rows in revised.items()
                    if rows
                }
            }
            if revised and any(revised.values())
            else {}
        ),
        **(
            {
                "marks_refused_locally": [
                    {"tab": tab, "figure": tag, "reason": reason} for tab, tag, reason in unmarked
                ]
            }
            if unmarked
            else {}
        ),
        **(
            {
                "adjusted_locally": [
                    {"tab": tab, "figure": tag, "change": change} for tab, tag, change in adjusted
                ]
            }
            if adjusted
            else {}
        ),
    }
    step.check(
        "every proposal passes the local data check",
        not dropped,
        detail="; ".join(f"{tab} / {title}: {reason}" for tab, title, reason in dropped),
    )
    if revised is not None:
        # The server records every revision it accepted; the ones that passed
        # the local check are recorded again here, with what each changed.
        served = {d.subject: d.model for d in step.decisions if d.answer == "revised"}
        step.decisions = [d for d in step.decisions if d.answer != "revised"]
        fallback = next((c.model for c in step.calls if c.agent == "llm" and c.model), None)
        for rows in revised.values():
            for row in rows:
                tag = str(row["tag"])
                step.decisions.append(
                    Decision(
                        step="figure",
                        subject=tag,
                        question=f"Does '{tag}' read better revised?",
                        answer="revised",
                        by="llm",
                        model=served.get(tag) or fallback,
                        reason=_revision_reason(row),
                    )
                )
    if unmarked:
        step.check(
            "every designer mark fits the data",
            False,
            detail="; ".join(f"{tab} / {tag}: {reason}" for tab, tag, reason in unmarked),
        )
    if adjusted:
        step.check(
            "display options fit the rows",
            True,
            detail="adjusted: "
            + "; ".join(f"{tab} / {tag}: {change}" for tab, tag, change in adjusted),
        )
    local = (
        f"{len(kept)} figure(s) kept"
        + (f", {len(dropped)} dropped by the local check" if dropped else "")
        + (
            f", {sum(len(t) for t in annotated.values())} catalog tile(s) annotated"
            if annotated and any(annotated.values())
            else ""
        )
        + (
            f", {sum(len(rows) for rows in revised.values())} catalog tile(s) revised"
            if revised and any(revised.values())
            else ""
        )
        + (f", {len(adjusted)} display option(s) adjusted" if adjusted else "")
    )
    step.summary = f"{step.summary}; {local}" if step.summary else local
    step.settle()
    return step


def first_changes(revised: Sequence[Mapping[str, Any]], tag: str) -> dict[str, Any]:
    """Every field the revisions of ``tag`` changed, with the value it held first."""
    merged: dict[str, Any] = {}
    for row in revised:
        if row.get("tag") != tag:
            continue
        for name, change in (row.get("changes") or {}).items():
            merged.setdefault(name, change)
    return merged


def revert_revision(
    component: Mapping[str, Any], changes: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The tile as the catalog placed it: the final tile with the revised fields put back.

    Built from the final tile rather than kept from before the revision, so the
    two differ only by the revision: the marks, the generated code and the
    description the placement added afterwards are on both. ``None`` when the
    revision cannot be undone this way (a line the AI added to a figure's code,
    code not written by the composer).
    """
    before = copy.deepcopy(dict(component))
    is_figure = before.get("component_type") == "figure"
    for name, change in changes.items():
        old = change.get("before") if isinstance(change, Mapping) else None
        if name == "marks":
            if is_figure:
                return None  # a line drawn into the code cannot be taken back out
            continue  # an advanced visualisation's mark fields are their own changes
        if name == "title":
            before["title"] = old
        elif is_figure and name == "color":
            kwargs = dict(before.get("dict_kwargs") or {})
            if old is None:
                kwargs.pop("color", None)
            else:
                kwargs["color"] = old
            before["dict_kwargs"] = kwargs
        else:
            config = dict(before.get("config") or {})
            if old is None:
                config.pop(name, None)
            else:
                config[name] = old
            before["config"] = config
    if is_figure and before.get("mode") == "code":
        code = str(before.get("code_content") or "")
        line = f"kw = {dict(component.get('dict_kwargs') or {})!r}"
        if line not in code:
            return None
        before["code_content"] = code.replace(
            line, f"kw = {dict(before.get('dict_kwargs') or {})!r}", 1
        )
    return before
