"""OUTPUT-FORMAT §3 delivery enforcement (English planning titles in ``content``).

Used at desktop write boundaries, ``build_llm_messages`` (model context), and
desktop history UI. Keep logic in sync with ``system-notice-copy.ts``.
"""

from __future__ import annotations

import re

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_ENGLISH_STATUS_TAIL = re.compile(
    r"(?:before proceeding|please wait|in progress)\b",
    re.IGNORECASE,
)
_ENGLISH_STATUS_LEAD = re.compile(
    r"^(?:"
    r"Requesting|Verifying|Checking|Validating|Confirming|Waiting|"
    r"Clarifying|Planning|Deciding|Investigating|Analyzing|Analysing|"
    r"Exploring|Reviewing|Considering|Preparing|Gathering|Reading|Searching|"
    r"Fetching|Assessing|Evaluating|Summarizing|Summarising|Drafting|"
    r"Composing|Reflecting|Thinking|Examining|Identifying|Determining|"
    r"Researching|Scanning|Parsing|Processing|Resolving|Selecting|"
    r"Comparing|Refining|Adjusting|Continuing|Starting|Beginning|"
    r"Looking|Working|Updating|Loading|Outlining|Mapping|Tracing|Tracking|Noting"
    r")\b",
    re.IGNORECASE,
)
_ENGLISH_STATUS_VERB = _ENGLISH_STATUS_LEAD
_BEFORE_PROCEED_PARTIAL = re.compile(r"\bbefore proceed", re.IGNORECASE)
_BOLD_GLUED_CJK = re.compile(r"^\*\*([^*\n]+)\*\*(?=[\u4e00-\u9fff])")
_BOLD_GLUED_JSON = re.compile(r"^\*\*([^*\n]+)\*\*(?=[\{\[])")
_BOLD_LINE = re.compile(r"^\*\*([^*\n]+)\*\*(?:[ \t]*\n+)?")
_INCOMPLETE_BOLD = re.compile(r"^\*\*([^*\n]+)$")
_LATIN_GLUED_CJK = re.compile(r"^([A-Za-z][^\n\u4e00-\u9fff]{8,200})(?=[\u4e00-\u9fff])")


def _latin_ratio(text: str) -> float:
    return len(_LATIN_RE.findall(text)) / max(len(text), 1)


def _has_cjk(text: str) -> bool:
    return _CJK_RE.search(text) is not None


def _peel_streaming_bold_markup(core: str) -> str:
    return re.sub(r"\*{0,2}$", "", re.sub(r"^\*{0,2}", "", core)).strip()


def is_english_status_fragment(text: str) -> bool:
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
    if _ENGLISH_STATUS_LEAD.search(core):
        return True
    # Cursor-style titles: ``**Debugging session wiring**`` without a fixed verb list.
    if (
        len(core) <= 200
        and re.search(r"\b[A-Za-z]+ing\b", core)
        and _latin_ratio(core) >= 0.75
        and not re.search(r"[.!?]\s+[a-z]", core)
    ):
        return True
    return False


def is_english_status_stream_buffer(text: str) -> bool:
    """English-only stream buffer that is a status fragment (including partial)."""
    trimmed = (text or "").strip()
    if not trimmed or _has_cjk(trimmed):
        return False
    if is_english_status_fragment(trimmed):
        return True
    peeled = _peel_streaming_bold_markup(trimmed)
    if not peeled:
        return bool(re.fullmatch(r"\*+", trimmed))
    if is_english_status_fragment(peeled):
        return True
    if _ENGLISH_STATUS_VERB.search(peeled):
        return True
    if _ENGLISH_STATUS_TAIL.search(peeled):
        return True
    if _BEFORE_PROCEED_PARTIAL.search(peeled):
        return True
    return False


def strip_companion_assistant_status_preamble(text: str) -> str:
    """Remove leading English status lines glued to Chinese assistant delivery text."""
    if not isinstance(text, str):
        return text
    whole = text.replace("\r\n", "\n")
    if not whole.strip():
        return text

    rest = whole
    any_changed = False
    while rest:
        step = False

        match = _BOLD_GLUED_CJK.match(rest)
        if match and is_english_status_fragment(match.group(1)):
            rest = rest[match.end() :]
            step = True

        if not step:
            match = _BOLD_GLUED_JSON.match(rest)
            if match and is_english_status_fragment(match.group(1)):
                rest = rest[match.end() :]
                step = True

        if not step:
            match = _BOLD_LINE.match(rest)
            if match and is_english_status_fragment(match.group(1)):
                remainder = rest[match.end() :].lstrip()
                if not remainder:
                    rest = ""
                    step = True
                elif _has_cjk(remainder) or _latin_ratio(remainder) <= 0.7:
                    rest = remainder
                    step = True

        if not step:
            match = _INCOMPLETE_BOLD.match(rest)
            if match and (
                is_english_status_fragment(match.group(1))
                or _ENGLISH_STATUS_VERB.search(match.group(1).strip())
                or _BEFORE_PROCEED_PARTIAL.search(match.group(1))
            ):
                rest = ""
                step = True

        if not step:
            match = _LATIN_GLUED_CJK.match(rest)
            if match and is_english_status_fragment(match.group(1)):
                rest = rest[match.end(1) :]
                step = True

        if not step and "\n" in rest:
            line, _, remainder = rest.partition("\n")
            if is_english_status_fragment(line) and remainder.strip() and _has_cjk(remainder):
                rest = remainder.lstrip()
                step = True

        if not step:
            break
        any_changed = True

    if any_changed:
        if not rest.strip():
            return ""
        if not _has_cjk(rest) and (
            is_english_status_stream_buffer(rest)
            or (rest.strip() and rest.lstrip()[0] in "{[")
        ):
            return ""
        return rest

    if not _has_cjk(whole):
        if is_english_status_stream_buffer(whole):
            return ""
        if _latin_ratio(whole) > 0.7:
            return text
    return text