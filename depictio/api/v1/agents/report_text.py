"""Plain-language clean-up of the text a reporter writes.

Agents see ids in their briefs (component indexes, collection ids, call and
finding ids) and sometimes echo them into prose, where a reader cannot use
them. ``humanise_ids`` replaces every id it knows with the name of what it
points at and removes the rest, so a report never prints one.
"""

from __future__ import annotations

import re

# Longest shapes first: a 32-hex call id must not be read as two 16-hex indexes.
# Each needs a digit, so a plain word made of a-f letters is left alone.
_HEX = r"(?=[0-9a-f]*\d)[0-9a-f]"
_ID_RE = re.compile(
    r"(?P<label>\b(?:call_id|finding_id|component_index|dc_id|index|id)\b\s*[:=#]?\s*)?"
    r"(?P<quote>[`'\"]?)"
    r"(?P<id>f_[0-9a-f]{10}(?:_\d+)?"
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    rf"|{_HEX}{{32}}|{_HEX}{{24}}|{_HEX}{{16}})"
    r"(?P=quote)(?![0-9a-zA-Z_-])",
    re.IGNORECASE,
)
_EMPTY_BRACKETS = re.compile(r"\s*[(\[]\s*(?:[,;]\s*)*[)\]]")


def humanise_ids(text: str, names: dict[str, str]) -> str:
    """``text`` with each known id replaced by its name and each unknown one removed.

    ``names`` maps an id (any case) to the name to write. Labels such as
    ``index`` or ``call_id`` before an id go with it.
    """
    lowered = {k.lower(): v for k, v in names.items() if v}

    def swap(match: re.Match[str]) -> str:
        name = lowered.get(match.group("id").lower())
        return name if name else ""

    out = _ID_RE.sub(swap, text)
    out = _EMPTY_BRACKETS.sub("", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"[ \t]+([,.;:!?])", r"\1", out)
    out = re.sub(r"([,;])\s*(?=[,;.])", "", out)
    return re.sub(r"[ \t]+$", "", out, flags=re.MULTILINE)
