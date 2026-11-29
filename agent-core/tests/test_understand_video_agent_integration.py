"""Agent-facing registration, permissions, and safety guidance for understand_video."""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from agent import build_builtin_tool_definition, build_llm_tools
from loader import format_builtin_summary, load_tool_catalog_index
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


if __name__ == "__main__":
    unittest.main()
