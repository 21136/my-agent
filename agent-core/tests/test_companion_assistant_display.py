"""Companion assistant bubble display filters."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from companion_assistant_display import (
    is_english_status_stream_buffer,
    strip_companion_assistant_status_preamble,
)
from session import build_session_chat_history, create_new
from tests.isolation_helpers import temporary_agent_paths

_SILVER_WOLF_SAMPLE = (
    "**Requesting source verification before proceeding**你说得对。**银狼的核心设定还没核清，"
    "就不该急着写穿越剧情。**"
)
_CLARIFYING_SAMPLE = (
    "**Clarifying character originality and AI companions**可以，这样反而更稳，也更自由。"
)
_STACKED_PLANNING_SAMPLE = (
    "**Planning source dossier and research****Deciding approach and requesting permission**"
    "不用放弃，**先别写剧情，先把银狼设定考据清楚**。"
)


class CompanionAssistantDisplayTest(unittest.TestCase):
    def test_strips_bold_english_status_glued_to_chinese(self) -> None:
        stripped = strip_companion_assistant_status_preamble(_SILVER_WOLF_SAMPLE)
        self.assertNotIn("Requesting source verification", stripped)
        self.assertIn("你说得对", stripped)

    def test_strips_clarifying_planning_title_glued_to_chinese(self) -> None:
        stripped = strip_companion_assistant_status_preamble(_CLARIFYING_SAMPLE)
        self.assertNotIn("Clarifying", stripped)
        self.assertNotIn("AI companions", stripped)
        self.assertTrue(stripped.startswith("可以，这样反而更稳"))

    def test_strips_stacked_bold_planning_headings_before_chinese(self) -> None:
        stripped = strip_companion_assistant_status_preamble(_STACKED_PLANNING_SAMPLE)
        self.assertNotIn("Planning source dossier", stripped)
        self.assertNotIn("Deciding approach", stripped)
        self.assertTrue(stripped.startswith("不用放弃"))

    def test_hides_partial_clarifying_stream_buffer(self) -> None:
        partial = "**Clarifying character originality"
        self.assertTrue(is_english_status_stream_buffer(partial))
        self.assertEqual(strip_companion_assistant_status_preamble(partial), "")

    def test_keeps_english_only_title_when_entire_reply(self) -> None:
        title = "**Release notes for v2.0**"
        self.assertEqual(strip_companion_assistant_status_preamble(title), title)
        self.assertFalse(is_english_status_stream_buffer(title))

    def test_leaves_english_only_reply_unchanged(self) -> None:
        english = "Sure — here is a concise summary of the API design."
        self.assertEqual(strip_companion_assistant_status_preamble(english), english)

    def test_hides_english_only_status_stream_buffer(self) -> None:
        partial = "**Requesting source verification before proceeding**"
        self.assertTrue(is_english_status_stream_buffer(partial))
        self.assertEqual(strip_companion_assistant_status_preamble(partial), "")

    def test_keeps_non_status_english_glued_before_chinese(self) -> None:
        glued = "Here is a quick summary for context你说得对。"
        self.assertEqual(strip_companion_assistant_status_preamble(glued), glued)

    def test_session_history_hides_persisted_english_preamble(self) -> None:
        with temporary_agent_paths() as paths:
            session = create_new(paths, conversation_id="_status_preamble_")
            session.append_message({"role": "user", "content": "不行啊，这样的活连设定都还不清楚"})
            session.append_message({"role": "assistant", "content": _SILVER_WOLF_SAMPLE})
            history = build_session_chat_history(session)
            self.assertEqual(len(history), 2)
            assistant = history[-1]
            self.assertEqual(assistant["role"], "assistant")
            self.assertNotIn("Requesting source verification", assistant["text"])
            self.assertIn("你说得对", assistant["text"])


if __name__ == "__main__":
    unittest.main()