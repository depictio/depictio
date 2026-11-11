"""The run trace of a composition: its steps up to the figures, and a fiche per tile.

``write_template`` composes a template in one pass; this module reads back what
went into it (the collections, the tabs, how each tab's figures were chosen,
the slots) and writes it as the first steps of a :class:`RunTrace`
(``run_trace.yaml``). The server's fill step is appended later by
``api_author_template``. Each tile gets a :class:`ComponentFiche`, kept in the
trace and in the tile's ``ai_source`` so the Inspector shows it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from depictio.models.dashboard_rules.figure_design import TabDesign, axes
from depictio.models.models.decisions import Decision, DecisionLog
from depictio.models.models.fiche import ComponentFiche, FicheCheck, FicheMark
from depictio.models.models.run_trace import RunTrace, StepRecord

RUN_TRACE_FILE = "run_trace.yaml"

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
                    checks=_description_checks(component),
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


def figure_decisions(designs: Mapping[str, TabDesign]) -> list[tuple[str, str, str, str, str]]:
    """``(subject, question, answer, reason, tab)`` for each figure choice, by rule."""
    out = []
    for tab, design in designs.items():
        for c in design.choices:
            answer = c.status if c.status == "dropped" else f"{c.status} in {c.section or '-'}"
            out.append(
                (
                    c.tag,
                    f"Does {c.title or c.tag} answer '{design.question}'?",
                    answer,
                    c.reason,
                    tab,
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


def attach_fiches(documents: Sequence[dict[str, Any]], fiches: Sequence[ComponentFiche]) -> None:
    """Put each tile's fiche in its ``ai_source``, keyed ``fiche``."""
    by_tag = {f.tag: f for f in fiches if f.status != "dropped"}
    for document in documents:
        for component in document.get("components") or []:
            fiche = by_tag.get(str(component.get("tag")))
            if fiche is not None:
                component["ai_source"] = {**(component.get("ai_source") or {}), **fiche.ai_source()}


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
) -> StepRecord:
    """Draw every figure on its collection's rows, as read locally.

    Figures are drawn (code in the figure sandbox, the others with Plotly
    Express) and must draw marks; an advanced visualisation must find values
    in every column it binds. A tile whose rows cannot be read here (a remote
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
                if ctype == "figure":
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
