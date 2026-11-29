"""Root delivery path: prompt + content-channel gates (not UI-only)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from assistant_delivery import (
    AssistantDeliveryStreamGate,
    delivery_content_gate_enabled,
    normalize_assistant_delivery_content,
    sanitize_assistant_message_for_llm,
)
from companion_assistant_display import strip_companion_assistant_status_preamble
from context import build_llm_messages
from loader import build_system_prompt
from session import Session, SessionMeta, utc_now_iso
from tests.isolation_helpers import temporary_agent_paths

_CLARIFYING_SAMPLE = (
    "**Clarifying character originality and AI companions**可以，这样反而更稳，也更自由。"
)
_STACKED_SAMPLE = (
    "**Planning source dossier and research****Deciding approach and requesting permission**"
    "不用放弃，**先别写剧情，先把银狼设定考据清楚**。"
)
# session 20261118-ffdad491 (line 212 / 252 / 513 / 517 patterns)
_L212_TOOLCALL = (
    '**Confirming mcp list_tools access**{"action":"list_tools","server":"jianying"}'
)
_L252_MCP = (
    "**Identifying client protocol incompatibility**对，**大概率是我这边 MCP 客户端的兼容问题**"
)
_L513_REQUESTING = "**Requesting source verification before proceeding**你说得对。**银狼的核心设定还没核清。**"
_L295_TOOL_JSON = (
    '**Planning base_hash retrieval for patching**'
    '{"tool_name":"read_file","arguments":{"path":"agent-core/foo.py"}}'
)
_L295_STACKED_TOOLS = (
    "**Planning source dossier and research****Considering alternate patch paths**"
    '{"tool_name":"run_evolved","arguments":{}}'
)
_TOOL_CALL_STUB = [
    {
        "id": "call_live",
        "type": "function",
        "function": {"name": "grep", "arguments": "{}"},
    }
]


def _desktop_companion_session(paths) -> Session:
    return Session(
        conversation_id="companion-delivery",
        session_dir=paths.data / "sessions" / "companion-delivery",
        goal="companion chat",
        meta=SessionMeta(
            topics=[],
            llm_model="deepseek-v4-flash",
            updated_at=utc_now_iso(),
            phase="S4",
            active_shell="grow",
            project_root=None,
            harness="desktop",
        ),
        messages=[],
        paths=paths,
    )


class AssistantDeliverySourceTests(unittest.TestCase):
    def test_root_cause_is_model_content_not_reasoning_concatenation(self) -> None:
        """Document: llm_client routes reasoning to on_reasoning_delta; journals only content."""
        gate = AssistantDeliveryStreamGate()
        self.assertEqual(gate.push("**Clarifying character originality"), "")
        self.assertEqual(gate.push(" and AI companions**"), "")
        self.assertEqual(gate.push("可以"), "可以")

    def test_stream_gate_emits_only_delivery_body_for_live_samples(self) -> None:
        for sample, expected_start in (
            (_CLARIFYING_SAMPLE, "可以，"),
            (_STACKED_SAMPLE, "不用放弃"),
        ):
            gate = AssistantDeliveryStreamGate()
            emitted = ""
            for i in range(0, len(sample), 8):
                emitted += gate.push(sample[i : i + 8])
            self.assertTrue(emitted.startswith(expected_start), (sample, emitted))
            self.assertEqual(gate.finalized_text(), strip_companion_assistant_status_preamble(sample))

    def test_session_append_persists_normalized_assistant_content(self) -> None:
        with temporary_agent_paths() as paths:
            session = Session(
                conversation_id="delivery-gate",
                session_dir=paths.data / "sessions" / "delivery-gate",
                goal="chat",
                meta=SessionMeta(
                    topics=[],
                    llm_model="deepseek-v4-flash",
                    updated_at=utc_now_iso(),
                    phase="S4",
                    harness="desktop",
                ),
                messages=[],
                paths=paths,
            )
            session.session_dir.mkdir(parents=True, exist_ok=True)
            session.append_message({"role": "assistant", "content": _CLARIFYING_SAMPLE})
            stored = session.messages[-1]["content"]
            self.assertNotIn("Clarifying", stored)
            self.assertTrue(stored.startswith("可以，"))

    def test_companion_home_system_prompt_includes_delivery_discipline(self) -> None:
        with temporary_agent_paths() as paths:
            session = _desktop_companion_session(paths)
            loaded = build_system_prompt(session, paths=paths)
            self.assertIn("companion_delivery", loaded.dynamic_section_names)
            self.assertIn("Clarifying", loaded.dynamic_prompt)
            self.assertIn("reasoning_content", loaded.dynamic_prompt)
            from loader import load_core_text

            self.assertIn("Clarifying", load_core_text())

    def test_delivery_gate_disabled_for_terminal_harness(self) -> None:
        with temporary_agent_paths() as paths:
            session = Session(
                conversation_id="terminal-delivery",
                session_dir=paths.data / "sessions" / "terminal-delivery",
                goal="terminal",
                meta=SessionMeta(
                    topics=[],
                    llm_model="deepseek-v4-flash",
                    updated_at=utc_now_iso(),
                    phase="S4",
                    harness="terminal",
                ),
                messages=[],
                paths=paths,
            )
            self.assertFalse(delivery_content_gate_enabled(session))
        raw = _CLARIFYING_SAMPLE
        self.assertEqual(normalize_assistant_delivery_content(raw), strip_companion_assistant_status_preamble(raw))

    def test_llm_payload_strips_live_session_title_patterns(self) -> None:
        cases: list[tuple[str, str, list[dict] | None]] = [
            (_L212_TOOLCALL, "", _TOOL_CALL_STUB),
            (_L252_MCP, "对，", None),
            (_L513_REQUESTING, "你说得对。", None),
            (_CLARIFYING_SAMPLE, "可以，", None),
            (_L295_TOOL_JSON, "", _TOOL_CALL_STUB),
            (_L295_STACKED_TOOLS, "", _TOOL_CALL_STUB),
        ]
        for raw, expected_start, tool_calls in cases:
            sanitized = sanitize_assistant_message_for_llm(
                {"role": "assistant", "content": raw, "tool_calls": tool_calls or []},
            )
            body = sanitized.get("content", "")
            self.assertNotRegex(body, r"(?i)^(Confirming|Identifying|Planning|Requesting|Clarifying)\b")
            if expected_start:
                self.assertTrue(body.startswith(expected_start), (raw, body))
            else:
                self.assertEqual(body, "")
            if tool_calls:
                self.assertEqual(sanitized.get("tool_calls"), tool_calls)

    def test_build_llm_messages_sanitizes_without_mutating_session_disk(self) -> None:
        with temporary_agent_paths() as paths:
            session = Session(
                conversation_id="llm-sanitize",
                session_dir=paths.data / "sessions" / "llm-sanitize",
                goal="chat",
                meta=SessionMeta(
                    topics=[],
                    llm_model="deepseek-v4-flash",
                    updated_at=utc_now_iso(),
                    phase="S4",
                    harness="desktop",
                ),
                messages=[
                    {"role": "user", "content": "你好"},
                    {
                        "role": "assistant",
                        "content": _L513_REQUESTING,
                    },
                    {
                        "role": "assistant",
                        "content": _L212_TOOLCALL,
                        "tool_calls": _TOOL_CALL_STUB,
                    },
                ],
                paths=paths,
            )
            disk_before = [m.get("content") for m in session.messages if m.get("role") == "assistant"]
            llm_messages = build_llm_messages(session)
            for assistant in [m for m in llm_messages if m.get("role") == "assistant"]:
                text = assistant.get("content", "")
                self.assertNotIn("Requesting source verification", text or "")
                self.assertNotIn("Confirming mcp", text or "")
            disk_after = [m.get("content") for m in session.messages if m.get("role") == "assistant"]
            self.assertEqual(disk_before, disk_after)

    def test_llm_sanitize_preserves_genuine_english_reply(self) -> None:
        english = "Sure — here is a concise summary of the API design you asked for."
        sanitized = sanitize_assistant_message_for_llm({"role": "assistant", "content": english})
        self.assertEqual(sanitized["content"], english)

    def test_unknown_gerund_title_still_stripped_for_tool_row(self) -> None:
        raw = '**Retrieving workspace manifest for diffing**{"tool_name":"read_file","arguments":{}}'
        sanitized = sanitize_assistant_message_for_llm(
            {"role": "assistant", "content": raw, "tool_calls": _TOOL_CALL_STUB},
        )
        self.assertEqual(sanitized["content"], "")
        self.assertEqual(sanitized["tool_calls"], _TOOL_CALL_STUB)


if __name__ == "__main__":
    unittest.main()