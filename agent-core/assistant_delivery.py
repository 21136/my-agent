"""OUTPUT-FORMAT enforcement for assistant *content* (not UI-only).

Models sometimes echo Cursor-agent-style English planning titles in ``content`` even
though reasoning is routed separately. This module gates what is journaled, emitted,
and persisted for desktop harness sessions.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from companion_assistant_display import (
    is_english_status_fragment,
    is_english_status_stream_buffer,
    strip_companion_assistant_status_preamble,
    _has_cjk,
)

if TYPE_CHECKING:
    from session import Session


def delivery_content_gate_enabled(session: object | None) -> bool:
    """True when assistant content should follow desktop OUTPUT-FORMAT delivery rules."""
    if session is None:
        return False
    meta = getattr(session, "meta", None)
    if meta is None:
        return False
    return getattr(meta, "harness", "") == "desktop"


def holds_assistant_delivery_prefix(raw: str) -> bool:
    """Hold streaming emission while an English status/planning bold prefix is still growing."""
    if not raw or _has_cjk(raw):
        return False
    trimmed = raw.strip()
    if is_english_status_stream_buffer(trimmed):
        return True
    if trimmed.startswith("**"):
        bold = re.match(r"^\*\*([^*\n]+)\*\*", trimmed)
        if bold and is_english_status_fragment(bold.group(1)):
            return True
        if bold is None:
            return True
    return False


def normalize_assistant_delivery_content(text: str) -> str:
    """Apply OUTPUT-FORMAT delivery rules to model-authored assistant content."""
    if not isinstance(text, str) or not text:
        return text
    return strip_companion_assistant_status_preamble(text)


def format_companion_delivery_discipline_overlay(session: Session) -> str | None:
    """Extra per-turn discipline for main companion home (小魔王空间)."""
    from companion_home_chat import companion_home_unbound_desktop

    if not companion_home_unbound_desktop(session):
        return None
    lines = [
        "[小魔王空间 · 正文交付]",
        "assistant 的 content 是用户唯一交付气泡；reasoning_content 仅在过程块，禁止写入 content。",
        "禁止在正文开头输出英文加粗计划/状态标题（如 **Clarifying…**、**Planning…**、"
        "**Deciding…**、**Requesting… before proceeding**）；"
        "第一个可见字必须是给用户的答复（通常与用户语言一致）。",
    ]
    return "\n".join(lines)


class AssistantDeliveryStreamGate:
    """Incremental gate for stream journal + assistant.delta emission."""

    __slots__ = ("_clean_emitted_len", "_raw")

    def __init__(self) -> None:
        self._raw = ""
        self._clean_emitted_len = 0

    def push(self, chunk: str) -> str:
        if not isinstance(chunk, str) or not chunk:
            return ""
        self._raw += chunk
        cleaned = normalize_assistant_delivery_content(self._raw)
        if holds_assistant_delivery_prefix(self._raw):
            cleaned = ""
        delta = cleaned[self._clean_emitted_len :]
        self._clean_emitted_len = len(cleaned)
        return delta

    def finalized_text(self) -> str:
        return normalize_assistant_delivery_content(self._raw)


def _remainder_is_tool_protocol_glue(text: str) -> bool:
    """True when assistant content is only a JSON/tool snippet after title stripping."""
    stripped = (text or "").strip()
    if not stripped:
        return True
    if stripped[0] not in "{[":
        return False
    try:
        json.loads(stripped)
        return True
    except json.JSONDecodeError:
        return bool(re.match(r"^[\{\[]", stripped))


def sanitize_assistant_message_for_llm(message: dict[str, Any]) -> dict[str, Any]:
    """Strip English status/planning titles from assistant rows sent to the model."""
    if message.get("role") != "assistant":
        return message
    content = message.get("content")
    if not isinstance(content, str):
        return message
    tool_calls = message.get("tool_calls")
    has_tools = isinstance(tool_calls, list) and bool(tool_calls)
    cleaned = normalize_assistant_delivery_content(content)
    if has_tools:
        body = cleaned.strip()
        if not body or _remainder_is_tool_protocol_glue(body) or is_english_status_stream_buffer(body):
            cleaned = ""
    if cleaned == content:
        return message
    return {**message, "content": cleaned}


def sanitize_llm_messages_delivery_content(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [sanitize_assistant_message_for_llm(message) for message in messages]