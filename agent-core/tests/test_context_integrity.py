from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any

from context import ContextConfig, compact_context, trim_tool_payloads_for_llm
from session import Session, SessionMeta, utc_now_iso
from tests.isolation_helpers import make_temp_agent_paths


class SummaryLLM:
    def __init__(self, content: str, finish_reason: str = "stop") -> None:
        self.content = content
        self.finish_reason = finish_reason

    def chat(self, *_args: Any, **_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(content=self.content, finish_reason=self.finish_reason)


def make_session(test_case: unittest.TestCase, name: str) -> Session:
    paths = make_temp_agent_paths(test_case)
    messages: list[dict[str, Any]] = []
    for index in range(11):
        messages.extend([
            {"role": "user", "content": f"question {index}"},
            {"role": "assistant", "content": f"answer {index}"},
        ])
    session = Session(
        conversation_id=name,
        session_dir=paths.data / "sessions" / name,
        goal="integrity fixture",
        meta=SessionMeta(topics=[], llm_model="deepseek-v4-flash", updated_at=utc_now_iso(), phase="S4"),
        messages=messages,
        paths=paths,
    )
    session.save()
    return session


class ContextIntegrityTests(unittest.TestCase):
    def assert_failed_compact(self, session: Session, llm: SummaryLLM, **kwargs: Any) -> None:
        before = session.meta.compact_before_index
        result = compact_context(session, llm, force=True, **kwargs)
        self.assertFalse(result.compacted)
        self.assertEqual(session.meta.compact_before_index, before)

    def test_empty_summary_does_not_write_digest_or_advance_index(self) -> None:
        session = make_session(self, "empty-summary")
        self.assert_failed_compact(session, SummaryLLM("  \n  "))
        self.assertFalse(session.digest_path.exists())

    def test_empty_summary_does_not_advance_even_when_prior_digest_exists(self) -> None:
        session = make_session(self, "empty-with-prior")
        session.digest_path.write_text("# 压缩 1（累计）\n\n## 目标\nexisting", encoding="utf-8")
        before = session.meta.compact_before_index
        result = compact_context(session, SummaryLLM(""), force=True)
        self.assertFalse(result.compacted)
        self.assertEqual(session.meta.compact_before_index, before)
        self.assertEqual(session.digest_path.read_text(encoding="utf-8").count("# 压缩"), 1)

    def test_incomplete_structured_digest_does_not_advance_index(self) -> None:
        session = make_session(self, "missing-sections")
        incomplete = "## 目标\n仍在处理\n\n## 已做\n修了第一项"
        self.assert_failed_compact(session, SummaryLLM(incomplete))
        self.assertFalse(session.digest_path.exists())

    def test_truncation_that_breaks_digest_structure_does_not_advance_index(self) -> None:
        session = make_session(self, "truncated-sections")
        complete = (
            "## 目标\n继续实现\n\n## 已做\n第一项\n\n## 未决\n第二项\n\n"
            "## 活跃项目\nworkspace/demo\n\n## 关键路径与命令\npython check.py\n\n"
            "## 用户约束\n不要覆盖用户改动"
        )
        self.assert_failed_compact(
            session,
            SummaryLLM(complete),
            config=ContextConfig(compact_ratio=0.85, keep_turns=8, digest_max_chars=72),
        )
        self.assertFalse(session.digest_path.exists())

    def test_length_finish_and_forged_digest_header_are_rejected(self) -> None:
        length_session = make_session(self, "length-finish")
        self.assert_failed_compact(length_session, SummaryLLM("## 目标\npartial", "length"))
        forged_session = make_session(self, "forged-header")
        forged = "# 压缩 888\n\n## 目标\nspoofed section"
        self.assert_failed_compact(forged_session, SummaryLLM(forged))

    def test_legacy_nonempty_summary_shape_remains_compatible(self) -> None:
        session = make_session(self, "legacy-summary")
        result = compact_context(session, SummaryLLM("## 目标\n旧格式摘要仍有内容"), force=True)
        self.assertTrue(result.compacted)
        self.assertGreater(session.meta.compact_before_index, 0)
        self.assertIn("旧格式摘要仍有内容", session.digest_path.read_text(encoding="utf-8"))

    def test_long_tool_payload_keeps_opening_error_lines_and_final_outcome(self) -> None:
        content = (
            "COMMAND: deploy demo\n" + "startup context\n" * 35
            + "ERROR: permission denied while writing workspace/demo/result.json\n"
            + "Traceback: synthetic failure detail\n" + "middle noise\n" * 35
            + "FINAL STATUS: deploy aborted; exit code 13\n"
        )
        trimmed, count = trim_tool_payloads_for_llm(
            [{"role": "tool", "tool_call_id": "call-1", "content": content}],
            max_chars=520,
        )
        self.assertEqual(count, 1)
        result = trimmed[0]["content"]
        self.assertLessEqual(len(result), 520)
        self.assertTrue(result.startswith("COMMAND: deploy demo"))
        self.assertIn("ERROR: permission denied", result)
        self.assertIn("FINAL STATUS: deploy aborted; exit code 13", result)
        self.assertIn("middle truncated", result)
        self.assertIn("middle noise", result)
        compact, _ = trim_tool_payloads_for_llm(
            [{"role": "tool", "content": "begin\n" + "noise\n" * 80 + "ERROR: permission denied at final write\n"}],
            max_chars=120,
        )
        self.assertIn("permission", compact[0]["content"].lower())


if __name__ == "__main__":
    unittest.main()
