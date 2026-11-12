"""Fill the slots of a template skeleton: the AI writes content, never layout.

The composer lays a template out by the authoring rules and lists the parts
whose content depends on the data as slots (``dashboard_rules/slots.py``),
each with a deterministic default. This module fills them:

- closed choices (which measure a key figure shows) go to Jev first
  (``decide.decide_choice``), then to the LLM when Jev is off or unsure;
- texts (intros, subtitles, the study and run cards, the findings) are written
  by the prose model, one call per tab, constrained to the placeholders and
  tab links the slot's component already declares;
- every answer is checked (placeholders resolve, links point at real tabs, no
  em dash, length); a slot that fails keeps its default.

Each slot leaves a `Decision` saying who settled it and how sure it was. The
result is a template like a bundled one: the CLI writes it to disk and
ingests it by the ordinary template path. Colours, positions, heights and
sections come from the skeleton only: a filled card keeps its layout and its
icon colour (`apply_slot`).
"""

from __future__ import annotations

import copy
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import yaml

from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.ai_endpoints import agent_trace, decide, llm_client
from depictio.models.dashboard_rules import lint_dashboard
from depictio.models.dashboard_rules.slots import (
    Slot,
    SlotSet,
    apply_slot,
    find_target,
    read_slot,
)
from depictio.models.models.decisions import DecisionLog
from depictio.models.models.run_trace import Artefact, StepRecord

logger = logging.getLogger(__name__)

_PLACEHOLDER = re.compile(r"\{\{\s*([^}]+?)\s*\}\}")
_TAB_LINK = re.compile(r"\]\(tab:([^)]+)\)")
_DASHES = ("—", "–")

Complete = Callable[[list[dict[str, Any]], str], llm_client.Completion]


class Costed(Protocol):
    """What ``_ask`` needs of its caller: a running cost to add the paid answers to."""

    cost_usd: float


@dataclass
class Authored:
    doc: dict[str, Any]
    log: DecisionLog
    filled: int = 0
    kept: int = 0
    cost_usd: float = 0.0
    lint_errors: list[str] = field(default_factory=list)
    #: The run trace's ``fill`` step: every agent call, the decisions, the
    #: skeleton's value against the AI's for each slot it changed, the lint.
    step: StepRecord = field(default_factory=lambda: StepRecord(step="fill"))


def _slot_tag(slot: Slot) -> str | None:
    """The component a slot belongs to: its tag, or the tag a card's default carries."""
    if slot.tag:
        return slot.tag
    if slot.kind == "card" and isinstance(slot.default, dict):
        return slot.default.get("tag") or None
    return None


def _link_calls(calls: list[Any], slots: list[Slot]) -> None:
    """Say on each call which components and which tabs' own fields it wrote.

    A call's ``filled`` lists slot ids; the Construction view reads components
    and tabs, so a component's page can list the calls that wrote it.
    """
    by_id = {s.id: s for s in slots}
    for call in calls:
        for slot_id in call.filled:
            slot = by_id.get(slot_id)
            if slot is None:
                continue
            tag = _slot_tag(slot)
            if tag is not None and tag not in call.components:
                call.components.append(tag)
            elif tag is None and slot.tab not in call.tabs:
                call.tabs.append(slot.tab)


def _fill_step(
    out: Authored,
    before: dict[str, Any],
    wanted: list[Slot],
    calls: list[Any],
    seconds: float,
    known: list[Slot] | None = None,
) -> StepRecord:
    _link_calls(calls, known if known is not None else wanted)
    step = StepRecord(
        step="fill",
        summary=f"{out.filled} of {len(wanted)} slots written by the AI"
        + (f", {out.kept} kept as composed" if out.kept else ""),
        duration_ms=int(seconds * 1000),
        inputs={
            "slots": len(wanted),
            "by_kind": _count_kinds(wanted),
            "config": agent_trace.run_config(llm_client.model_for("prose")),
        },
        outputs={"filled": out.filled, "kept": out.kept, "lint_errors": len(out.lint_errors)},
        decisions=list(out.log.decisions),
        calls=list(calls),
    )
    for slot in wanted:
        old, new = read_slot(before, slot), read_slot(out.doc, slot)
        if old != new:
            step.artefacts.append(Artefact(kind="diff", subject=slot.id, before=old, after=new))
    step.check("no lint error", not out.lint_errors, detail="; ".join(out.lint_errors[:5]))
    step.check(
        "every agent call answered",
        all(c.outcome != "failed" for c in calls),
        detail=", ".join(c.role for c in calls if c.outcome == "failed"),
    )
    step.settle()
    return step


def _count_kinds(slots: list[Slot]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for slot in slots:
        counts[slot.kind] = counts.get(slot.kind, 0) + 1
    return counts


def _complete(
    messages: list[dict[str, Any]], model: str, user_api_key: str | None
) -> llm_client.Completion:
    # Reasoning models (GLM-5.3) spend a few thousand tokens thinking before the
    # JSON; a tight cap leaves the answer empty.
    return llm_client.completion_with_usage(
        messages, model=model, user_api_key=user_api_key, temperature=0, max_tokens=16000
    )


# Slots per text call: a tab's whole list in one answer is long enough for a
# reasoning model to run out of tokens before closing the JSON.
TEXT_BATCH = 6


def tab_titles(doc: dict[str, Any]) -> list[str]:
    main = doc.get("main_dashboard") or {}
    return [str(main.get("title") or "")] + [
        str(t.get("title")) for t in doc.get("tabs") or [] if isinstance(t, dict)
    ]


def _main_tab_name(doc: dict[str, Any]) -> str:
    main = doc.get("main_dashboard") or {}
    return str(main.get("main_tab_name") or main.get("title") or "")


def candidate_label(candidate: Any) -> str:
    """A card candidate as the short line a decision model reads."""
    if not isinstance(candidate, dict):
        return str(candidate)
    display = candidate.get("display") or {}
    title = candidate.get("title") or display.get("caption") or ""
    agg = candidate.get("aggregation") or ""
    col = candidate.get("column_name") or ""
    dc = candidate.get("data_collection_tag") or ""
    label = f"{agg} of {col} ({dc})" if col else str(title)
    return f"{title}: {label}" if title and col else label


def check_text(text: Any, slot: Slot, doc: dict[str, Any], tabs: set[str]) -> str | None:
    """Why ``text`` cannot fill ``slot``, or None when it can."""
    if not isinstance(text, str) or not text.strip():
        return "empty"
    if any(d in text for d in _DASHES):
        return "contains an em or en dash"
    if slot.max_chars and len(text) > slot.max_chars:
        return f"{len(text)} characters, at most {slot.max_chars}"
    target = find_target(doc, slot) or {}
    allowed = set((target.get("values") or {}).keys())
    for name in _PLACEHOLDER.findall(text):
        if name.startswith(("param:", "legend:")):
            continue
        if name not in allowed:
            return f"placeholder '{{{{{name}}}}}' is not one of its values ({', '.join(sorted(allowed)) or 'none'})"
    for tab in _TAB_LINK.findall(text):
        if tab not in tabs:
            return f"links to tab '{tab}', which does not exist"
    return None


def _values_of(doc: dict[str, Any], slot: Slot) -> dict[str, Any]:
    target = find_target(doc, slot) or {}
    return dict(target.get("values") or {})


def _state(slot: Slot) -> str:
    ctx = json.dumps(slot.context, default=str)[:4000]
    return f"Dashboard slot '{slot.id}' on tab '{slot.tab}': {slot.purpose}\nContext: {ctx}"


# ---------------------------------------------------------------------------
# Cards: Jev picks, the LLM explains
# ---------------------------------------------------------------------------


def _card_messages(
    slots: list[Slot], fixed: dict[str, int], tabs: list[str]
) -> list[dict[str, Any]]:
    lines = []
    for slot in slots:
        options = "\n".join(f"    {i}: {candidate_label(c)}" for i, c in enumerate(slot.candidates))
        pinned = f" (choice fixed to {fixed[slot.id]})" if slot.id in fixed else ""
        lines.append(
            f"- {slot.id} on tab '{slot.tab}': {slot.purpose}{pinned}\n  candidates:\n{options}\n"
            f"  context: {json.dumps(slot.context, default=str)[:1500]}"
        )
    system = (
        "You choose the key figures of a scientific dashboard and label them. For each slot, "
        "pick the candidate a reader most needs at a glance (a fixed choice must be kept; "
        "each key figure shows a different measure), "
        "then write a caption (at most 40 characters, what the small chart under the number "
        "shows, e.g. 'median, with its spread') and a description (one sentence, at most 140 "
        "characters, what the number is and why it matters). Plain English, no em dashes, "
        "no numbers from the data. Reply with JSON only: "
        '{"<slot id>": {"choice": <index>, "caption": "...", "description": "..."}}.'
    )
    user = f"Tabs: {', '.join(tabs)}\n\nSlots:\n" + "\n".join(lines)
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def candidate_description(candidate: Any) -> str:
    """What a card candidate shows, in a sentence a decision model can weigh."""
    if not isinstance(candidate, dict):
        return str(candidate)
    parts: list[str] = []
    where = " / ".join(
        str(v) for v in (candidate.get("tool"), candidate.get("data_collection_tag")) if v
    )
    if where:
        parts.append(f"from {where}")
    column = candidate.get("column_name")
    if column:
        parts.append(f"{candidate.get('aggregation') or 'value'} of {column}")
    text = candidate.get("description") or (candidate.get("display") or {}).get("caption")
    if text:
        parts.append(str(text))
    return "; ".join(parts)


def _column(candidate: Any) -> str:
    return str(candidate.get("column_name") or "") if isinstance(candidate, dict) else ""


def _ask(
    complete: Complete, messages: list[dict[str, Any]], model: str, out: Costed, what: str
) -> dict[str, Any]:
    """The JSON object a call answers; one retry when it is empty or unreadable.

    Reasoning models now and then spend the whole answer thinking; a second
    call usually answers. Nothing after that: the defaults stand.
    """
    for attempt in (1, 2):
        start = time.perf_counter()
        try:
            result = complete(messages, model)
        except Exception as e:  # noqa: BLE001, the defaults stand
            agent_trace.record(
                agent="llm",
                model=model,
                role=what,
                prompt=agent_trace.render_messages(messages),
                outcome="failed",
                reason=f"{type(e).__name__}: {e}",
                attempt=attempt,
                duration_ms=int((time.perf_counter() - start) * 1000),
            )
            logger.warning("author-template: call for %s failed (attempt %d): %s", what, attempt, e)
            continue
        out.cost_usd += result.usage.cost_usd or 0.0
        # A paid answer is traced with its tokens and cost, readable or not.
        try:
            parsed = llm_client.parse_json(result.content)
        except ValueError:
            parsed = None
        usable = isinstance(parsed, dict) and bool(parsed)
        agent_trace.record(
            agent="llm",
            model=model,
            role=what,
            prompt=agent_trace.render_messages(messages),
            response=result.content,
            outcome="kept" if usable else "failed",
            reason="" if usable else _unreadable(result),
            attempt=attempt,
            tokens_in=result.usage.prompt_tokens,
            tokens_out=result.usage.completion_tokens,
            cost_usd=result.usage.cost_usd,
            duration_ms=int((time.perf_counter() - start) * 1000),
            cached=bool(result.cached),
        )
        if usable and isinstance(parsed, dict):
            return parsed
        logger.warning(
            "author-template: no JSON for %s (attempt %d): %.200s", what, attempt, result.content
        )
    return {}


def _unreadable(result: llm_client.Completion) -> str:
    if result.content.strip():
        return "no JSON object in the answer"
    return f"no JSON object in the answer: empty after {result.usage.completion_tokens} tokens"


def _with_default_first(slot: Slot) -> Slot:
    """The skeleton's own pick is always an option, and the first one."""
    if not isinstance(slot.default, dict):
        return slot
    label = candidate_label(slot.default)
    rest = [c for c in slot.candidates if candidate_label(c) != label]
    return slot.model_copy(update={"candidates": [slot.default, *rest]})


def _unsure_reason(confidence: float) -> str:
    floor = settings.ai.jev_min_confidence
    return (
        f"the decision model was unsure ({confidence:.2f}, below the {floor:.2f} floor), "
        "so its answer was not used; the LLM chose"
    )


def fill_cards(
    doc: dict[str, Any],
    slots: list[Slot],
    log: DecisionLog,
    complete: Complete,
    out: Authored,
) -> dict[str, Any]:
    if not slots:
        return doc
    slots = [_with_default_first(s) for s in slots]
    fixed: dict[str, int] = {}
    unsure: dict[str, str] = {}  # slot id -> why Jev's answer was set aside
    taken: list[str] = []  # columns the key figures asked before this one show
    for slot in slots:
        # One question per key figure, without the measures an earlier one shows:
        # asked together, the same best measure wins every time.
        open_ix = [
            i for i, c in enumerate(slot.candidates) if not _column(c) or _column(c) not in taken
        ]
        decision = jev = None
        options: list[str] = []
        if len(open_ix) >= 2:
            options = [candidate_label(slot.candidates[i]) for i in open_ix]
            state = _state(slot)
            if taken:
                state += f"\nMeasures other key figures already show: {', '.join(taken)}."
            before = agent_trace.last()
            decision = decide.decide_choice(
                state,
                "Which measure should this key figure show a reader first?",
                options,
                keep_unsure=True,
                descriptions=[candidate_description(slot.candidates[i]) for i in open_ix],
            )
            jev = agent_trace.last()
            if jev is not None and jev is not before and jev.agent == "jev":
                jev.role = f"measure of {slot.id}"
            else:
                jev = None
        if decision is None or str(decision.value) not in options:
            taken.append(_column(slot.default))
            continue
        sure = decision.confidence >= settings.ai.jev_min_confidence
        picked = open_ix[options.index(str(decision.value))]
        if sure:
            fixed[slot.id] = picked
            taken.append(_column(slot.candidates[picked]))
            if jev is not None:
                jev.filled.append(slot.id)
        else:
            # Below the floor the answer is not used, so it is no decision: the
            # call keeps it (outcome "unsure") and the LLM's decision says why.
            taken.append(_column(slot.default))
            unsure[slot.id] = _unsure_reason(decision.confidence)
            continue
        log.add(
            "slot",
            slot.id,
            "Which measure does this key figure show?",
            decision.value,
            by="jev",
            model=str(settings.ai.jev_model),
            options=options,
            confidence=decision.confidence,
            probabilities=decision.probabilities,
            reason="closed choice settled by the decision model",
        )
    model = llm_client.model_for("prose")
    answers = _ask(
        complete, _card_messages(slots, fixed, tab_titles(doc)), model, out, "key figures"
    )
    call = agent_trace.last() if answers else None
    tabs = set(tab_titles(doc))
    shown: set[str] = set()  # columns a key figure already shows
    for slot in slots:
        answer = answers.get(slot.id) if isinstance(answers.get(slot.id), dict) else None
        choice = fixed.get(slot.id)
        if choice is None and answer is not None and isinstance(answer.get("choice"), int):
            choice = answer["choice"]
            if 0 <= choice < len(slot.candidates):
                log.add(
                    "slot",
                    slot.id,
                    "Which measure does this key figure show?",
                    candidate_label(slot.candidates[choice]),
                    by="llm",
                    model=model,
                    options=[candidate_label(c) for c in slot.candidates],
                    reason=unsure.get(slot.id, "the decision model was off"),
                )
        usable = choice is not None and 0 <= choice < len(slot.candidates)
        if not usable:
            choice, answer = 0, None
        column = _column(slot.candidates[choice])
        other = None
        if column and column in shown:
            # Two key figures on one measure: the skeleton's pick when it differs,
            # else the first candidate that does.
            other = next(
                (i for i, c in enumerate(slot.candidates) if _column(c) not in shown), None
            )
        if not usable and other is None:
            out.kept += 1
            shown.add(column)
            log.add(
                "slot",
                slot.id,
                "Which measure does this key figure show?",
                candidate_label(slot.default),
                by="default",
                reason="no usable answer; the skeleton's pick stays",
            )
            continue
        if other is not None:
            log.add(
                "gate",
                slot.id,
                "Does this key figure show a measure no other one shows?",
                "no",
                by="rule",
                reason=(
                    f"another key figure already shows {column}; "
                    + (
                        "the skeleton's pick stays"
                        if other == 0
                        else f"{_column(slot.candidates[other])} is shown instead"
                    )
                ),
            )
            choice, answer = other, None
        shown.add(_column(slot.candidates[choice]))
        card = dict(slot.candidates[choice]) if isinstance(slot.candidates[choice], dict) else {}
        display = dict(card.get("display") or {})
        written: list[str] = []  # the card's own text slots this answer fills
        for key, limit in (("caption", 40), ("description", 140)):
            text = (answer or {}).get(key)
            problem = check_text(text, Slot(**{**slot.model_dump(), "max_chars": limit}), doc, tabs)
            if problem is None:
                written.append(f"{slot.id}.{key}")
                if key == "caption":
                    display["caption"] = text
                else:
                    card["description"] = text
            # The card's own text slot, so the composer's default for it is replaced.
            log.add(
                "slot",
                f"{slot.id}.{key}",
                f"What does the key figure's {key} say?",
                _short(text if problem is None else display.get(key) or card.get(key)),
                by="llm" if problem is None else "default",
                model=model if problem is None else None,
                reason=(
                    "written with the figure it describes"
                    if problem is None
                    else f"the model's text was refused: {problem}"
                ),
            )
        card["display"] = display
        try:
            doc = apply_slot(doc, slot, card)
            out.filled += 1
            if call is not None:
                if slot.id not in fixed:
                    call.filled.append(slot.id)
                call.filled.extend(written)
        except KeyError as e:
            out.kept += 1
            log.add("gate", slot.id, "Does the card fit its slot?", "no", by="rule", reason=str(e))
    return doc


# ---------------------------------------------------------------------------
# Texts: one call per tab
# ---------------------------------------------------------------------------


def _text_messages(
    tab: str, slots: list[Slot], doc: dict[str, Any], tabs: list[str], prompt: str
) -> list[dict[str, Any]]:
    lines = []
    for slot in slots:
        values = _values_of(doc, slot)
        allowed = ", ".join(f"{{{{{k}}}}}" for k in values) or "none"
        limit = f", at most {slot.max_chars} characters" if slot.max_chars else ""
        lines.append(
            f"- {slot.id} ({slot.kind}{limit}): {slot.purpose}\n"
            f"  placeholders you may use: {allowed}\n"
            f"  current text (keep its markdown form, improve its content):\n"
            + "\n".join(f"    {ln}" for ln in str(slot.default or "").splitlines())
            + f"\n  context: {json.dumps(slot.context, default=str)[:2000]}"
        )
    system = (
        "You write the texts of one tab of a scientific dashboard that follows strict "
        "authoring rules. Keep each text's markdown structure (headings, lists, icon images, "
        "'::: steps' blocks, links). Use only the placeholders listed for that slot, never a "
        "number you computed or guessed: values come from placeholders. Link tabs only as "
        f"[Name](tab:Name) with Name one of: {', '.join(tabs)}. A subtitle is a question of at "
        "most 12 words. An intro has 4 to 6 short sentences in two paragraphs of at most 3 "
        "sentences each, split by a blank line (\\n\\n in the JSON string), no list. It says, "
        "in this order: the question the tab answers; the method, with the tool's link; what "
        "each open section shows, naming the sections from the context; how to read the tab "
        "and what to check first. Use only facts from the context: no number, cut-off or "
        "threshold it does not give. Plain English, short sentences, no em or en dashes, no "
        "marketing words. "
        'Reply with JSON only: {"<slot id>": "<text>"}.'
    )
    user = f"Tab: {tab}\n" + (f"Author's request: {prompt}\n" if prompt else "") + "\n".join(lines)
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def fill_texts(
    doc: dict[str, Any],
    slots: list[Slot],
    log: DecisionLog,
    complete: Complete,
    out: Authored,
    prompt: str = "",
) -> dict[str, Any]:
    by_tab: dict[str, list[Slot]] = {}
    for slot in slots:
        by_tab.setdefault(slot.tab, []).append(slot)
    titles = tab_titles(doc)
    link_names = [*titles, _main_tab_name(doc)]
    model = llm_client.model_for("prose")
    batches = [
        (tab, tab_slots[i : i + TEXT_BATCH])
        for tab, tab_slots in by_tab.items()
        for i in range(0, len(tab_slots), TEXT_BATCH)
    ]
    for tab, batch in batches:
        messages = _text_messages(tab, batch, doc, link_names, prompt)
        answers = _ask(complete, messages, model, out, f"texts of {tab}")
        call = agent_trace.last() if answers else None
        refused: list[str] = []
        for slot in batch:
            text = answers.get(slot.id)
            problem = check_text(text, slot, doc, set(link_names))
            if problem is not None and text:
                refused.append(f"{slot.id}: {problem}")
            if problem is None:
                if call is not None:
                    call.filled.append(slot.id)
                doc = apply_slot(doc, slot, text)
                out.filled += 1
                log.add(
                    "slot",
                    slot.id,
                    slot.purpose or f"What does {slot.field} say?",
                    _short(text),
                    by="llm",
                    model=model,
                    reason="written from the slot's context, placeholders and links checked",
                )
            else:
                out.kept += 1
                log.add(
                    "slot",
                    slot.id,
                    slot.purpose or f"What does {slot.field} say?",
                    _short(slot.default),
                    by="default",
                    reason=f"the model's text was refused: {problem}" if text else "no answer",
                )
        if call is not None and refused:
            call.outcome = "partly_kept" if call.filled else "rejected"
            call.reason = "; ".join(refused)
    return doc


def _revert_texts_that_break_rules(
    doc: dict[str, Any], texts: list[Slot], log: DecisionLog, out: Authored
) -> dict[str, Any]:
    """A written text that breaks an authoring rule goes back to the skeleton's."""
    written = {d.subject for d in log.decisions if d.step == "slot" and d.by == "llm"}
    for violation in lint_dashboard(doc):
        if violation.severity != "error":
            continue
        for slot in texts:
            if slot.id not in written or not slot.tag or slot.tag not in violation.where:
                continue
            doc = apply_slot(doc, slot, slot.default)
            written.discard(slot.id)
            out.filled -= 1
            out.kept += 1
            log.add(
                "gate",
                slot.id,
                f"Does the written text follow rule {violation.rule_id}?",
                "no",
                by="rule",
                reason=f"{violation.message}; the skeleton's text stays",
            )
    return doc


def _short(text: Any, n: int = 120) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= n else flat[: n - 1] + "…"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def author_template(
    dashboard_yaml: str,
    slots_yaml: str,
    *,
    only: list[str] | None = None,
    prompt: str = "",
    user_api_key: str | None = None,
    complete: Complete | None = None,
) -> Authored:
    """Fill the skeleton's slots; synchronous (call it from a thread)."""
    doc = yaml.safe_load(dashboard_yaml) or {}
    if not isinstance(doc, dict):
        raise ValueError("the dashboard YAML is not a mapping")
    slot_set = SlotSet.from_yaml(slots_yaml)
    wanted = [s for s in slot_set.slots if not only or s.id in only]
    log = DecisionLog()
    out = Authored(doc=doc, log=log)
    before = copy.deepcopy(doc)
    start = time.perf_counter()
    with agent_trace.recording() as calls:
        _author(doc, slot_set, wanted, out, prompt, user_api_key, complete)
    out.step = _fill_step(
        out, before, wanted, calls, time.perf_counter() - start, known=slot_set.slots
    )
    return out


def _author(
    doc: dict[str, Any],
    slot_set: SlotSet,
    wanted: list[Slot],
    out: Authored,
    prompt: str,
    user_api_key: str | None,
    complete: Complete | None,
) -> None:
    log = out.log
    call: Complete = complete or (lambda messages, model: _complete(messages, model, user_api_key))

    cards = [s for s in wanted if s.kind == "card"]
    # A key figure's caption and description slots ("<card id>.caption") are
    # written with its choice: a text pass would describe the card it replaced.
    owned = tuple(f"{s.id}." for s in slot_set.slots if s.kind == "card")
    texts = [
        s
        for s in wanted
        if s.kind in ("text", "short_text") and not (owned and s.id.startswith(owned))
    ]
    doc = fill_cards(doc, cards, log, call, out)
    doc = fill_texts(doc, texts, log, call, out, prompt)

    doc = _revert_texts_that_break_rules(doc, texts, log, out)
    for violation in lint_dashboard(doc):
        if violation.severity != "error":
            continue
        out.lint_errors.append(f"{violation.rule_id} ({violation.where}): {violation.message}")
        log.add(
            "lint",
            violation.where,
            f"Does it follow rule {violation.rule_id}?",
            "no",
            by="rule",
            reason=violation.message,
        )
    out.doc = doc
