"""Strip model/host English status preambles from companion assistant bubbles.

Mirrors ``desktop/src/shells/unified/system-notice-copy.ts``; keep logic in sync.
"""

from __future__ import annotations

import re

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_ENGLISH_STATUS_TAIL = re.compile(
    r"(?:before proceeding|please wait|in progress)\b",
    re.IGNORECASE,
)
_ENGLISH_STATUS_VERB = re.compile(
    r"^(?:Requesting|Verifying|Checking|Validating|Confirming|Waiting)\b",
    re.IGNORECASE,
)
_BOLD_GLUED_CJK = re.compile(r"^\*\*([^*\n]+)\*\*(?=[\u4e00-\u9fff])")
_BOLD_LINE = re.compile(r"^\*\*([^*\n]+)\*\*(?:[ \t]*\n+)?")
_LATIN_GLUED_CJK = re.compile(r"^([A-Za-z][^\n\u4e00-\u9fff]{8,200})(?=[\u4e00-\u9fff])")


def _latin_ratio(text: str) -> float:
    return len(_LATIN_RE.findall(text)) / max(len(text), 1)


def _has_cjk(text: str) -> bool:
    return _CJK_RE.search(text) is not None


def _is_english_status_fragment(text: str) -> bool:
    core = (text or "").strip()
    if not core:
        return False
    core = re.sub(r"^\*\*|\*\*$", "", core).strip()
    if _has_cjk(core):
        return False
    if _latin_ratio(core) < 0.7:
        return False
    if _ENGLISH_STATUS_TAIL.search(core):
        return True
    if _ENGLISH_STATUS_VERB.search(core):
        return True
    return _latin_ratio(core) > 0.9 and len(core) < 200


def strip_companion_assistant_status_preamble(text: str) -> str:
    """Remove leading English status lines glued to Chinese assistant delivery text."""
    if not isinstance(text, str):
        return text
    whole = text.replace("\r\n", "\n")
    if not whole.strip():
        return text
    if not _has_cjk(whole) and _latin_ratio(whole) > 0.7:
        return text

    rest = whole
    any_changed = False
    while rest:
        step = False

        match = _BOLD_GLUED_CJK.match(rest)
        if match and _is_english_status_fragment(match.group(1)):
            rest = rest[match.end() :]
            step = True

        if not step:
            match = _BOLD_LINE.match(rest)
            if match and _is_english_status_fragment(match.group(1)):
                remainder = rest[match.end() :].lstrip()
                if remainder and (_has_cjk(remainder) or _latin_ratio(remainder) <= 0.7):
                    rest = remainder
                    step = True

        if not step:
            match = _LATIN_GLUED_CJK.match(rest)
            if match and _is_english_status_fragment(match.group(1)):
                rest = rest[match.end(1) :]
                step = True

        if not step and "\n" in rest:
            line, _, remainder = rest.partition("\n")
            if _is_english_status_fragment(line) and remainder.strip() and _has_cjk(remainder):
                rest = remainder.lstrip()
                step = True

        if not step:
            break
        any_changed = True

    return rest if any_changed else text