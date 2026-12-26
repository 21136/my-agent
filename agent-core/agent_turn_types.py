"""Shared result and host request types for Agent turns."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(frozen=True)
class SelfEvolutionChatTurn:
    """Host-only per-request tools for the dedicated window."""

    model: str
    guidance: str
    tools: tuple[dict[str, Any], ...]
    invoke: Callable[[str, dict[str, Any]], dict[str, Any]]
    request_id: str | None = None
    prepare: Callable[[list[dict[str, Any]]], SelfEvolutionChatTurn] | None = None
    reply: str = ""
    completion_check: Callable[[], str] | None = None
    preview_test_evidence: dict[str, Any] | None = None
    completion_report: Callable[[], str] | None = None


@dataclass
class TurnResult:
    assistant_text: str
    tool_rounds: int
    finish_reason: str | None
    tool_loop_exceeded: bool = False
    subagent_used: bool = False
    subagent_tool_rounds: int = 0
    turn_intent: str | None = None
    execute_segments: int = 1
    total_tool_rounds: int = 0
    notices: list[str] = field(default_factory=list)
    qa_soft_reminder_injected: bool = False
    checker_used: bool = False
    checker_verdict: str | None = None
    checker_tool_rounds: int = 0
    work_card_reference_intent: Any | None = None
    work_card_result_reply_turn: Any | None = field(default=None, repr=False)


@dataclass
class ToolLoopSegmentResult:
    final_text: str
    tool_rounds: int
    finish_reason: str | None
    exceeded: bool = False
    had_progress: bool = False
    qa_soft_reminder_injected: bool = False
