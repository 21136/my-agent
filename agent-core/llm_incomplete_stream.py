"""Structured diagnostics for incomplete SSE streams (no payload logging)."""
from __future__ import annotations

import json
import re
import time
from typing import Any

_SECRETISH = re.compile(
    r"(?i)(bearer\s+|api[_-]?key|authorization|sk-[a-z0-9]{8,}|password\s*[:=])",
)
_MAX_CAUSE_LEN = 160
_MAX_RING = 8


def sanitize_cause_message(message: object) -> str:
    if type(message) is not str:
        return "-"
    text = " ".join(message.split())
    if not text:
        return "-"
    if _SECRETISH.search(text):
        return "(redacted)"
    if len(text) > _MAX_CAUSE_LEN:
        return text[:_MAX_CAUSE_LEN] + "…"
    return text


def cause_fields(exc: BaseException | None) -> tuple[str, str]:
    if exc is None:
        return "-", "-"
    return type(exc).__name__, sanitize_cause_message(str(exc))


class StreamIncompleteTracker:
    """Accumulates timing and wire-state while ``_consume_sse_stream`` runs."""

    def __init__(self, *, timeout_sec: float, http_status: int | None = None) -> None:
        self._started = time.monotonic()
        self.timeout_sec = timeout_sec
        self.http_status = http_status
        self.first_delta_at: float | None = None
        self.last_content_at: float | None = None
        self.last_reasoning_at: float | None = None
        self.wire_finish_reason: str | None = None
        self.terminal_finish_reason: str | None = None
        self.done_received = False
        self.tail_started = False
        self.reader_end = False
        self.event_ring: list[str] = []
        self.content_chars = 0
        self.reasoning_chars = 0
        self.tool_call_slots = 0
        self.tool_calls_partial = False

    def _ms_since(self, moment: float | None) -> int | None:
        if moment is None:
            return None
        return max(0, int((moment - self._started) * 1000))

    def _push_event(self, label: str) -> None:
        if label and (not self.event_ring or self.event_ring[-1] != label):
            self.event_ring.append(label)
            if len(self.event_ring) > _MAX_RING:
                self.event_ring.pop(0)

    def note_visible_output(self) -> None:
        if self.first_delta_at is None:
            self.first_delta_at = time.monotonic()

    def note_content_delta(self, size: int) -> None:
        self.note_visible_output()
        if size > 0:
            self.content_chars += size
            self.last_content_at = time.monotonic()
            self._push_event("content")

    def note_reasoning_delta(self, size: int) -> None:
        self.note_visible_output()
        if size > 0:
            self.reasoning_chars += size
            self.last_reasoning_at = time.monotonic()
            self._push_event("reasoning")

    def note_wire_finish_reason(self, reason: object) -> None:
        if isinstance(reason, str) and reason.strip():
            self.wire_finish_reason = reason.strip()
            self._push_event("finish_reason")

    def note_terminal_finish(self, reason: str) -> None:
        self.terminal_finish_reason = reason
        self.tail_started = True
        self._push_event("terminal")

    def note_done(self) -> None:
        self.done_received = True
        self._push_event("done")

    def note_reader_end(self) -> None:
        self.reader_end = True
        self._push_event("reader_end")

    def note_empty_choices(self) -> None:
        self._push_event("empty_choices")

    def note_usage(self) -> None:
        self._push_event("usage")

    def refresh_tool_state(self, tool_calls: dict[int, dict[str, Any]]) -> None:
        self.tool_call_slots = len(tool_calls)
        partial = False
        for call in tool_calls.values():
            function = call.get("function")
            if not isinstance(function, dict):
                continue
            arguments = function.get("arguments")
            if not isinstance(arguments, str) or not arguments.strip():
                partial = True
                continue
            try:
                parsed = json.loads(arguments)
                if not isinstance(parsed, dict):
                    partial = True
            except json.JSONDecodeError:
                partial = True
        self.tool_calls_partial = partial
        if self.tool_call_slots:
            self._push_event("tool_calls")

    def build(
        self,
        reason: str,
        *,
        cause: BaseException | None = None,
        reader_error: BaseException | None = None,
    ) -> dict[str, Any]:
        ended = time.monotonic()
        cause_type, cause_message = cause_fields(cause or reader_error)
        return {
            "incomplete_reason": reason,
            "cause_type": cause_type,
            "cause_message": cause_message,
            "wire_finish_reason": self.wire_finish_reason,
            "terminal_finish_reason": self.terminal_finish_reason,
            "done_received": self.done_received,
            "tail_started": self.tail_started,
            "reader_end": self.reader_end,
            "tool_call_slots": self.tool_call_slots,
            "tool_calls_partial": self.tool_calls_partial,
            "content_chars": self.content_chars,
            "reasoning_chars": self.reasoning_chars,
            "first_delta_ms": self._ms_since(self.first_delta_at),
            "last_content_delta_ms": self._ms_since(self.last_content_at),
            "last_reasoning_delta_ms": self._ms_since(self.last_reasoning_at),
            "duration_ms": max(0, int((ended - self._started) * 1000)),
            "timeout_sec": self.timeout_sec,
            "http_status": self.http_status,
            "sse_event_ring": ",".join(self.event_ring) if self.event_ring else "-",
        }


def incomplete_stream_error(
    reason: str,
    tracker: StreamIncompleteTracker,
    *,
    cause: BaseException | None = None,
    reader_error: BaseException | None = None,
) -> None:
    """Build ``LLMIncompleteStreamError`` without import cycle at module load."""
    from llm_client import LLMIncompleteStreamError

    diagnostics = tracker.build(reason, cause=cause, reader_error=reader_error)
    if cause is not None:
        raise LLMIncompleteStreamError(reason, diagnostics=diagnostics) from cause
    if reader_error is not None:
        raise LLMIncompleteStreamError(reason, diagnostics=diagnostics) from reader_error
    raise LLMIncompleteStreamError(reason, diagnostics=diagnostics)


def host_internal_diag(diagnostics: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(diagnostics, dict):
        return {}
    allowed = {
        "incomplete_reason", "cause_type", "cause_message",
        "wire_finish_reason", "terminal_finish_reason",
        "done_received", "tail_started", "reader_end",
        "tool_call_slots", "tool_calls_partial",
        "content_chars", "reasoning_chars",
        "first_delta_ms", "last_content_delta_ms", "last_reasoning_delta_ms",
        "duration_ms", "timeout_sec", "http_status", "sse_event_ring",
    }
    return {key: diagnostics[key] for key in allowed if key in diagnostics}