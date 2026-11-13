"""What the text an AI writes for a figure or a card may contain.

A figure title, a figure description or a card title is read as a fixed label of
the dashboard. A number the model copied from the run's rows ("Variants in 42
samples") is wrong the day the data changes, and wrong for every other run the
template is reused on. So these texts carry no digits, but for the few that are
part of a name: an explicit cut ("Top 20"), a chromosome (chrX), an assembly
(GRCh38), a gene or a signature (TP53, SBS96), a metric (N50), a base-2 or base-10
log. Pure functions: the API checks a designer's answer with them, and the CLI
checks it again before writing it.
"""

from __future__ import annotations

import re

#: Longest card title, in characters: a card is a small tile, and its label wraps.
CARD_TITLE_MAX = 40

#: A symbol: capitals, then digits (TP53, BRCA1, SBS96, N50, T2T, Q30). Case-sensitive, so
#: "Sample12" is no name.
_SYMBOL = re.compile(r"\b[A-Z][A-Z]{0,4}\d+[A-Za-z0-9]*\b")

#: Other digits that are part of a name, not a number read off the data: removed before
#: the digit test, so "Top 20 genes" and "chrX coverage" pass and "12 samples" does not.
_NAMED_NUMBER = re.compile(
    r"""
      \b(?:top|bottom|first|last)\s+\d+\b            # an explicit cut: Top 20
    | \bchr(?:\d{1,2}|[XYM]|MT)\b                    # chromosomes: chr1, chrX
    | \b(?:GRCh|GRCm|hg|mm)\d{2}\b                   # assemblies: GRCh38, hg19, mm10
    | \blog(?:2|10)\b                                # log2 fold change, log10 p
    | \b(?:5|16|18|23|28)S\b                         # ribosomal RNA: 16S
    | \b[23]D\b                                      # 2D, 3D views
    | \b[35]['\u2019]                                # 5' UTR, 3' UTR
    """,
    re.IGNORECASE | re.VERBOSE,
)

#: Em, en and other dashes used as punctuation (house style: none in reader-facing text),
#: and the ASCII stand-ins for them.
_DASHES = re.compile(r"[\u2012\u2013\u2014\u2015\u2212]|(?<=\s)-{1,2}(?=\s)|--")


def number_problem(text: str, what: str = "text") -> str | None:
    """Why ``text`` carries a number from the data, or ``None``.

    ``what``: the text's role, for the message ("title", "description", "card title").
    """
    rest = _SYMBOL.sub(" ", _NAMED_NUMBER.sub(" ", str(text)))
    found = re.search(r"\d+(?:[.,]\d+)*", rest)
    if found is None:
        return None
    return (
        f"the {what} contains the number '{found.group(0)}': write it without numbers from "
        "the data (a 'Top N' cut, or a name such as chrX, TP53, GRCh38 or N50, is fine)"
    )


def dash_problem(text: str, what: str = "text") -> str | None:
    """Why ``text`` holds a dash used as punctuation, or ``None``."""
    if _DASHES.search(str(text)):
        return f"the {what} has a dash: separate the parts with a comma or a colon instead"
    return None


def text_problem(text: str, what: str = "text") -> str | None:
    """The first reason an AI-written title or description is refused, or ``None``.

    No digit but in a name (:data:`ALLOWED_NUMBER_TOKENS`), no dash.
    """
    return number_problem(text, what) or dash_problem(text, what)


def card_title_problem(text: object) -> str | None:
    """Why ``text`` cannot be a card title, or ``None``: 1 to 40 characters, no digit, no dash."""
    if not isinstance(text, str) or not " ".join(text.split()):
        return "a card title is a short text"
    clean = " ".join(text.split())
    if len(clean) > CARD_TITLE_MAX:
        return f"a card title is at most {CARD_TITLE_MAX} characters (this one has {len(clean)})"
    return text_problem(clean, "card title")
