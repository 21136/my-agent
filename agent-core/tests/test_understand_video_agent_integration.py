"""Agent-facing registration, permissions, and safety guidance for understand_video."""
from __future__ import annotations

import json
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from agent import Agent, build_builtin_tool_definition, build_llm_tools
from loader import format_builtin_summary, load_tool_catalog_index
from llm_client import LLMResponse
from paths import AgentPaths
from session import create_new
from tools.executor import ExecutorSession, ToolExecutor
from tools.registry import ToolRegistry
from tools.schema import tool_ok
from tests.isolation_helpers import make_temp_agent_paths


class UnderstandVideoAgentIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_temp_agent_paths(self)
        (self.paths.workspace / "demo-project").mkdir(parents=True)
        self.registry = ToolRegistry.load(self.paths)

    def _session(self, cid: str, mode: str = "agent", intent: str = "execute"):
        session = create_new(self.paths, conversation_id=cid)
        session.set_goal("understand video")
        session.persist_goal()
        session.meta.turn_mode = mode
        session._ordinary_work_intent = intent
        return session

    def _executor(self, session, confirm):
        return ToolExecutor(
            registry=self.registry,
            session=ExecutorSession(
                session_dir=session.session_dir, project_root="workspace/demo-project",
                project_id="demo-project", turn_mode=session.meta.turn_mode,
                ordinary_work_intent=session._ordinary_work_intent, active_shell="project",
            ),
            confirm_fn=confirm,
        )

    def test_schema_registry_and_both_session_kinds_expose_video_understanding(self):
        builtin = self.registry.get_builtin("understand_video")
        self.assertIsNotNone(builtin)
        self.assertFalse(builtin.confirm, "read-only local processing should not require a side-effect confirmation")
        params = build_builtin_tool_definition("understand_video")["function"]["parameters"]
        self.assertEqual(params["required"], ["url"])
        self.assertEqual(params["properties"]["url"]["type"], "string")
        self.assertEqual(params["properties"]["include_frames"]["type"], "boolean")
        self.assertIs(params["properties"]["include_frames"]["default"], False)
        ordinary = self._session("ordinary-video")
        project = self._session("project-video")
        project.meta.project_id = "demo-project"
        project.meta.project_root = "workspace/demo-project"
        project.meta.active_shell = "project"
        project.save()
        for session in (ordinary, project):
            self.assertIn("understand_video", {
                item["function"]["name"] for item in build_llm_tools(session, registry=self.registry)
            })

    def test_read_only_video_tool_is_available_in_ask_but_not_subagent_denylist(self):
        ask = self._session("ask-video", "ask")
        names = {item["function"]["name"] for item in build_llm_tools(ask, registry=self.registry)}
        self.assertIn("understand_video", names)
        session = self._session("blocked-video")
        executor = self._executor(session, lambda *_: self.fail("read-only tool must not request confirmation"))
        executor.session.blocked_tools = frozenset({"understand_video"})
        result = executor.validate("understand_video", {"url": "https://www.bilibili.com/video/BV123"})
        self.assertIsNotNone(result)
        self.assertFalse(result.ok)

    def test_dispatch_passes_only_local_processing_arguments_and_never_confirms(self):
        session = self._session("dispatch-video", "ask")
        executor = self._executor(session, lambda *_: self.fail("local processing must not ask for external-send approval"))
        calls = []
        expected = tool_ok("understand_video", {"transcript": {"source": "unavailable"}})
        import tools.executor as executor_module
        with patch.dict(executor_module._BUILTIN_RUNNERS, {
            "understand_video": lambda arguments, *, paths, cancel_event=None: calls.append((arguments, paths)) or expected,
        }):
            actual = executor.run("understand_video", {"url": "https://www.douyin.com/video/123"})
        self.assertIs(actual, expected)
        self.assertEqual(calls, [({"url": "https://www.douyin.com/video/123"}, self.paths)])
        invalid = executor.validate("understand_video", {
            "url": "https://www.douyin.com/video/123", "send_frames_to_model": True,
        })
        self.assertIsNotNone(invalid)
        self.assertFalse(invalid.ok)

    def test_dispatch_forwards_the_same_cancellation_event(self):
        session = self._session("cancel-video", "agent")
        executor = self._executor(session, lambda *_: self.fail("unexpected confirmation"))
        cancel_event = threading.Event()
        executor.cancel_event = cancel_event
        seen = []
        import tools.executor as executor_module
        def runner(arguments, *, paths, cancel_event=None):
            seen.append(cancel_event)
            return tool_ok("understand_video", {})
        with patch.dict(executor_module._BUILTIN_RUNNERS, {"understand_video": runner}):
            result = executor.run("understand_video", {"url": "https://www.douyin.com/video/123"})
        self.assertTrue(result.ok)
        self.assertEqual(len(seen), 1)
        self.assertIs(seen[0], cancel_event)

    def test_optional_frame_artifact_is_blocked_in_ask_and_read_only_intents(self):
        for cid, mode, intent in (
            ("ask-frames", "ask", "execute"),
            ("readonly-frames", "agent", "read_only"),
            ("plan-frames", "agent", "plan_only"),
        ):
            executor = self._executor(self._session(cid, mode, intent), lambda *_: self.fail("must reject before dispatch"))
            result = executor.validate("understand_video", {
                "url": "https://www.bilibili.com/video/BV123", "include_frames": True,
            })
            self.assertIsNotNone(result, cid)
            self.assertFalse(result.ok, cid)

    def test_agent_guidance_and_operator_docs_state_visual_and_untrusted_content_limits(self):
        definition = build_builtin_tool_definition("understand_video")["function"]["description"].casefold()
        self.assertIn("untrusted", definition)
        self.assertIn("frame", definition)
        self.assertIn("per-call user approval", definition)
        paths = AgentPaths.discover(Path(__file__).resolve())
        index = load_tool_catalog_index(paths).casefold()
        summary = format_builtin_summary().casefold()
        self.assertIn("understand_video", index)
        self.assertIn("understand_video", summary)
        self.assertIn("帧不会自动送视觉模型", index)
        repo_root = Path(__file__).resolve().parents[2]
        docs = (repo_root / "docs" / "TOOLS.md").read_text(encoding="utf-8").casefold()
        self.assertIn("| `understand_video` |", docs)
        self.assertIn("不得把此工具调用的通用批准视为媒体外发许可", docs)


    def test_partial_result_reaches_model_with_truthful_guidance_and_safe_user_notice(self):
        session = self._session("partial-video-result", "agent")
        executor = self._executor(session, lambda *_: self.fail("read-only processing must not confirm"))
        from tools.builtin.understand_video import _diagnostic
        result = tool_ok("understand_video", {
            "status": "partial",
            "error_code": "transcription_failed",
            "transcript": {"source": "unavailable", "text": "", "segments": []},
            "frames": [],
            "limitations": ["PRIVATE_TRACEBACK C:/Users/alice/token=secret"],
            "diagnostics": [
                _diagnostic("transcription", "transcription_failed"),
                _diagnostic("frame_extraction", "frame_extraction_failed"),
                {"stage": "attacker", "code": "invented", "message": "INJECTED_SECRET",
                 "suggestion": "ask for login", "extra": "ignored"},
            ],
        })

        class ScriptedLLM:
            def __init__(self):
                self.calls = []
                self.responses = [
                    LLMResponse(model="mock", content=None, tool_calls=[{
                        "id": "video-partial", "type": "function",
                        "function": {"name": "understand_video", "arguments": json.dumps({
                            "url": "https://www.bilibili.com/video/BV123",
                        })},
                    }], finish_reason="tool_calls", usage=None, raw={}),
                    LLMResponse(model="mock", content="\u4ec5\u5f97\u5230\u90e8\u5206\u7ed3\u679c\uff1a\u5f53\u524d\u7f3a\u5c11\u672c\u5730\u4f9d\u8d56\u3002",
                                tool_calls=[], finish_reason="stop", usage=None, raw={}),
                ]
            def set_cancel_event(self, _event):
                pass
            def chat(self, messages, **_kwargs):
                self.calls.append(messages)
                names = {t["function"]["name"] for t in _kwargs.get("tools") or ()}
                if len(self.calls) == 1 and "load_tools" in names:
                    return LLMResponse(model="mock", content=None, tool_calls=[{
                        "id": "load-video", "type": "function",
                        "function": {"name": "load_tools", "arguments": '{"names":["understand_video"]}'},
                    }], finish_reason="tool_calls", usage=None, raw={})
                return self.responses.pop(0)

        llm = ScriptedLLM()
        agent = Agent(session=session, executor=executor, llm=llm)
        events = []
        agent.on_turn_event = events.append
        import tools.executor as executor_module
        with patch.dict(executor_module._BUILTIN_RUNNERS, {"understand_video": lambda *_a, **_k: result}), \
                patch("turn_intent.should_spawn_explore_for_turn", return_value=False):
            outcome = agent.run_turn("\u5206\u6790\u8fd9\u4e2a\u89c6\u9891", spawn_explore=False)

        self.assertIn("\u90e8\u5206", outcome.assistant_text)
        tool_rows = [row for row in llm.calls[-1] if row.get("tool_call_id") == "video-partial"]
        self.assertEqual(len(tool_rows), 1)
        model_result = json.loads(tool_rows[0]["content"])
        self.assertEqual(model_result["data"]["status"], "partial")
        self.assertEqual(model_result["data"]["error_code"], "transcription_failed")
        self.assertEqual([item["stage"] for item in model_result["data"]["diagnostics"]],
                         ["transcription", "frame_extraction"])
        self.assertEqual([item["code"] for item in model_result["data"]["diagnostics"]],
                         ["transcription_failed", "frame_extraction_failed"])
        self.assertNotIn("INJECTED_SECRET", tool_rows[0]["content"])
        self.assertNotIn("attacker", tool_rows[0]["content"])
        self.assertIn("agent_notice", model_result["data"])
        self.assertNotIn("PRIVATE_TRACEBACK", tool_rows[0]["content"])
        self.assertNotIn("C:/Users/alice", tool_rows[0]["content"])
        notices = [event["text"] for event in events if event.get("type") == "turn.notice"]
        self.assertEqual(len(notices), 1)
        self.assertIn("\u90e8\u5206\u5b8c\u6210", notices[0])
        self.assertIn("transcription_failed", notices[0])
        self.assertIn("frame_extraction_failed", notices[0])
        self.assertIn("\u8f6c\u5199", notices[0])
        self.assertIn("\u5173\u952e\u5e27\u63d0\u53d6", notices[0])
        self.assertNotIn("PRIVATE_TRACEBACK", notices[0])
        self.assertNotIn("\u767b\u5f55", notices[0])

    def test_video_error_notice_does_not_infer_login_or_payment_from_platform_hint(self):
        from agent import _understand_video_user_notice
        from tools.builtin.understand_video import _diagnostic
        result = tool_ok("understand_video", {
            "status": "unavailable",
            "access_state": "fresh_session_cookie_required_by_platform",
            "limitations": ["UNVERIFIED_PLATFORM_LOGIN_TEXT"],
            "diagnostics": [_diagnostic("extraction", "fresh_cookies_required")],
        })
        notice = _understand_video_user_notice(result, {"include_frames": False})
        self.assertIn("\u65b0\u4f1a\u8bdd cookie", notice)
        self.assertIn("\u4e0d\u80fd\u8bc1\u660e\u89c6\u9891\u9700\u8981\u767b\u5f55\u6216\u4ed8\u8d39", notice)
        self.assertNotIn("UNVERIFIED_PLATFORM_LOGIN_TEXT", notice)
        self.assertNotIn("\u8bca\u65ad\u7f16\u53f7", notice)


if __name__ == "__main__":
    unittest.main()
