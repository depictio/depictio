"""Prose helpers shared by the lint: sentence counting without block markdown."""

from __future__ import annotations

import re

# A sentence ends at . ! ? followed by whitespace and a capital, digit, quote,
# bracket or markdown marker; abbreviations like "e.g." and decimals do not.
_SENTENCE_END_RE = re.compile(
    r"(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)(?<!\betc)[.!?]\s+(?=[A-Z0-9`*_(\[\"'])"
)
MAX_INTRO_SENTENCES = 3

EM_DASH = "—"


def count_sentences(text: str) -> int:
    body = " ".join(str(text).split())
    if not body:
        return 0
    return len(_SENTENCE_END_RE.findall(body)) + 1


_BLOCK_LINE_RE = re.compile(r"^\s*(?:#|[-*+]\s|\d+[.)]\s|\||-{3,}\s*$)")
_FENCE_RE = re.compile(r"^\s*:::")
_LINK_RE = re.compile(r"(!?)\[([^\]\n]*)\]\([^)\n]*\)")
_PLACEHOLDER_RE = re.compile(r"\{\{[^{}\n]+\}\}")


def prose_of(body: str) -> str:
    """The paragraphs of a text body, without its block markdown.

    A body is read by the reader as prose plus layout: a heading, a list of tab
    tiles, the rows of a findings list or a ``::: steps`` flow are not sentences,
    and the sentence rule would otherwise count every ``1. [Tab](tab:X)`` item.
    Link targets, icons and live-value placeholders are dropped too.
    """
    kept: list[str] = []
    fenced = False
    for line in str(body).splitlines():
        if _FENCE_RE.match(line):
            fenced = not fenced
            continue
        if fenced or _BLOCK_LINE_RE.match(line):
            continue
        kept.append(line)
    text = _LINK_RE.sub(lambda m: "" if m.group(1) else m.group(2), "\n".join(kept))
    return _PLACEHOLDER_RE.sub("x", text)


def max_sentences_per_paragraph(body: str) -> int:
    """Longest paragraph of ``body`` in sentences (prose only, per paragraph).

    A folded (``>``) body keeps its paragraphs on single lines with no blank line
    between them, so it is still counted whole, the stricter reading.
    """
    paragraphs = re.split(r"\n\s*\n", prose_of(body or ""))
    return max((count_sentences(p) for p in paragraphs), default=0)
