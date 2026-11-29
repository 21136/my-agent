"""Phase 27 M1 — tool.progress / services.state / turn.evidence (IT-91 / IT-93)."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

_AGENT_CORE = Path(__file__).resolve().parents[1]
_ROOT = _AGENT_CORE.parent
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from tests.isolation_helpers import temporary_agent_paths
from tools.executor import (
    ExecutorSession,
    ToolExecutor,
    maybe_spill_result,
    _result_logs_tail,
    _tool_event_summary,
    _tool_result_summary,
)
import tools.executor as executor_module
from tools.registry import ToolRegistry
from tools.schema import tool_fail, tool_ok, to_json


class TestExecObservabilityM1(unittest.TestCase):
    def test_understand_video_business_status_summary_is_structured_and_private(self) -> None:
        expected = {
            "failed": "视频理解失败",
            "unavailable": "视频内容暂不可用",
            "partial": "视频理解部分完成",
            "cancelled": "视频理解已取消",
            "rejected": "视频请求未获接受",
        }
        for status, summary in expected.items():
            with self.subTest(status=status):
                result = tool_ok("understand_video", {
                    "status": status,
                    "error_code": "video_unavailable",
                    "limitations": ["private url and untrusted remote text"],
                    "title": "private title",
                })
                self.assertEqual(_tool_result_summary(result), summary)
                self.assertNotIn("private", summary)
                self.assertNotIn("remote text", summary)

        # Business status handling is deliberately tool-specific.
        malformed = tool_ok("understand_video", {"status": ["partial"]})
        self.assertEqual(_tool_result_summary(malformed), "ok")

        other = tool_ok("some_other_tool", {"status": "failed"})
        self.assertEqual(_tool_result_summary(other), "ok")

    def test_understand_video_tool_end_classifies_business_failures_but_not_partial_or_cancelled(self) -> None:
        expected_ok = {
            "complete": True,
            "partial": True,
            "cancelled": True,
            "failed": False,
            "unavailable": False,
            "rejected": False,
        }
        with temporary_agent_paths() as paths:
            events: list[tuple[str, dict[str, Any]]] = []
            executor = ToolExecutor(
                registry=ToolRegistry.load(paths),
                session=ExecutorSession(),
                confirm_fn=lambda *_a, **_k: "y",
                on_event=lambda name, payload: events.append((name, payload)),
            )
            for status, expected in expected_ok.items():
                with self.subTest(status=status):
                    events.clear()
                    runner = lambda _args, *, paths, cancel_event=None, _status=status: tool_ok(
                        "understand_video",
                        {"status": _status, "limitations": ["sensitive untrusted diagnostic"]},
                    )
                    with patch.dict(executor_module._BUILTIN_RUNNERS, {"understand_video": runner}):
                        executor.run("understand_video", {"url": "https://example.test/video"})
                    end = next(payload for name, payload in events if name == "tool.end")
                    self.assertIs(end["ok"], expected)
                    self.assertEqual(end["summary"], {
                        "complete": "视频理解完成",
                        "partial": "视频理解部分完成",
                        "cancelled": "视频理解已取消",
                        "failed": "视频理解失败",
                        "unavailable": "视频内容暂不可用",
                        "rejected": "视频请求未获接受",
                    }[status])
                    self.assertNotIn("sensitive", end["summary"])

    def test_understand_video_execution_exception_is_sanitized_in_result_and_event(self) -> None:
        with temporary_agent_paths() as paths:
            events: list[tuple[str, dict[str, Any]]] = []
            executor = ToolExecutor(
                registry=ToolRegistry.load(paths),
                session=ExecutorSession(),
                confirm_fn=lambda *_a, **_k: "y",
                on_event=lambda name, payload: events.append((name, payload)),
            )
            def explode(_args: Any, *, paths: Any, cancel_event: Any = None) -> Any:
                raise RuntimeError(r"C:\Users\me\private.key token=secret-value")
            with patch.dict(executor_module._BUILTIN_RUNNERS, {"understand_video": explode}):
                result = executor.run("understand_video", {"url": "https://example.test/video"})
            self.assertFalse(result.ok)
            self.assertEqual(result.error.message if result.error else None, "视频理解工具执行失败；详细信息已隐藏")
            end = next(payload for name, payload in events if name == "tool.end")
            self.assertFalse(end["ok"])
            self.assertEqual(end["summary"], "视频理解工具执行失败；详细信息已隐藏")
            self.assertNotIn("private.key", to_json(result))
            self.assertNotIn("secret-value", to_json(result))

    def test_large_understand_video_spill_retains_only_allowlisted_status_diagnostics(self) -> None:
        with temporary_agent_paths() as paths:
            session_dir = paths.data / "sessions" / "video-spill-test"
            session_dir.mkdir(parents=True)
            from tools.builtin.understand_video import _diagnostic
            result = tool_ok("understand_video", {
                "status": "partial",
                "error_code": "metadata_unavailable",
                "access_state": "fresh_session_cookie_required_by_platform",
                "diagnostics": [_diagnostic("transcription", "transcription_failed"),
                                _diagnostic("frame_extraction", "frame_extraction_failed"),
                                {"stage": "evil", "code": "private", "message": "SECRET"}],
                "limitations": ["sensitive untrusted diagnostic"],
                "title": "private title",
                "transcript": {"text": "x" * 3000},
            })
            self.assertGreater(len(to_json(result)), 1200)
            with patch.dict("os.environ", {"TOOL_OUTPUT_SPILL_CHARS": "1200", "TOOL_OUTPUT_PREVIEW_CHARS": "100"}):
                spilled = maybe_spill_result(result, session_dir=session_dir, agent_paths=paths)
            self.assertTrue(spilled.ok)
            self.assertTrue(spilled.truncated)
            self.assertEqual(spilled.data.get("status"), "partial")
            self.assertEqual(spilled.data.get("error_code"), "metadata_unavailable")
            self.assertEqual(spilled.data.get("access_state"), "fresh_session_cookie_required_by_platform")
            diagnostics = spilled.data.get("diagnostics")
            self.assertEqual([(item["stage"], item["code"]) for item in diagnostics],
                             [("transcription", "transcription_failed"), ("frame_extraction", "frame_extraction_failed")])
            self.assertNotIn("SECRET", to_json(spilled))
            self.assertNotIn("limitations", spilled.data)
            self.assertNotIn("title", spilled.data)
            self.assertEqual(_tool_result_summary(spilled), "视频理解部分完成")

            untrusted = tool_ok("understand_video", {
                "status": "partial",
                "error_code": "private-token-value",
                "transcript": {"text": "y" * 3000},
            })
            with patch.dict("os.environ", {"TOOL_OUTPUT_SPILL_CHARS": "1200", "TOOL_OUTPUT_PREVIEW_CHARS": "100"}):
                untrusted_spill = maybe_spill_result(untrusted, session_dir=session_dir, agent_paths=paths)
            self.assertEqual(untrusted_spill.data.get("status"), "partial")
            self.assertNotIn("error_code", untrusted_spill.data)

    def test_run_command_tool_start_summary_includes_argv(self) -> None:
        cmd = ".venv\\Scripts\\python.exe -m pytest agent-core/tests/test_self_change.py -q --token secret123"
        summary = _tool_event_summary(
            "run_evolved",
            {
                "tool_name": "run_command",
                "arguments": {"command": cmd},
            },
            None,
        )
        self.assertIn("pytest", summary)
        self.assertIn("test_self_change", summary)
        self.assertNotIn("secret123", summary)
        self.assertIn("***", summary)
        self.assertNotEqual(summary.strip(), "run_command")

    def test_it91_logs_tail_on_failed_start_summary(self) -> None:
        """IT-91: run_service failure surfaces logs_tail in summary / helper."""
        fail = tool_fail(
            "run_evolved",
            "validation_error",
            "process exited before ready",
            details={
                "action": "start",
                "ready": False,
                "logs_tail": "boot...\nFATAL: secret too short\n",
            },
        )
        self.assertIn("secret too short", _tool_result_summary(fail))
        self.assertIn("FATAL", _result_logs_tail(fail) or "")

        warn = tool_ok(
            "run_evolved",
            {
                "tool_name": "run_service",
                "action": "start",
                "ready": False,
                "warning": "started but ready criteria not met within timeout",
                "logs_tail": "line-a\nline-b waiting\n",
            },
        )
        self.assertIn("ready criteria", _tool_result_summary(warn))
        self.assertIn("waiting", _result_logs_tail(warn) or "")

    def test_it91_executor_emits_progress_and_logs_tail(self) -> None:
        """IT-91: long tool emits tool.progress; failed start carries logs_tail on tool.end."""
        with temporary_agent_paths(copy_tool_dirs=("common/run_service",)) as paths:
            events: list[tuple[str, dict[str, Any]]] = []

            def on_event(etype: str, payload: dict[str, Any]) -> None:
                events.append((etype, payload))

            registry = ToolRegistry.load(paths)
            executor = ToolExecutor(
                registry=registry,
                session=ExecutorSession(allowed_evolved={"run_service"}),
                confirm_fn=lambda *_a, **_k: "y",
                on_event=on_event,
            )
            # Intentionally fail ready: command exits immediately.
            result = executor.run(
                "run_evolved",
                {
                    "tool_name": "run_service",
                    "arguments": {
                        "action": "start",
                        "name": "obs-fail",
                        "command": f"{sys.executable} -c \"print('boom'); raise SystemExit(1)\"",
                        "working_dir": ".",
                        "ready_regex": "NEVER_MATCH",
                        "ready_timeout_sec": 3,
                    },
                },
            )
            self.assertFalse(result.ok, result)

            types = [t for t, _ in events]
            self.assertIn("tool.start", types)
            self.assertIn("tool.end", types)
            self.assertIn("services.state", types)
            end = next(p for t, p in events if t == "tool.end")
            self.assertFalse(end.get("ok"))
            # logs_tail may be on end payload or folded into summary
            summary = str(end.get("summary") or "")
            has_tail = isinstance(end.get("logs_tail"), str) and end["logs_tail"].strip()
            self.assertTrue(has_tail or "boom" in summary or "exited" in summary.lower(), end)

    def test_it93_turn_evidence_emitted(self) -> None:
        """IT-93: begin_turn + tool end emit turn.evidence for sidebar."""
        with temporary_agent_paths(copy_tool_dirs=("common/run_service",)) as paths:
            events: list[tuple[str, dict[str, Any]]] = []

            def on_event(etype: str, payload: dict[str, Any]) -> None:
                events.append((etype, payload))

            ws = paths.workspace / "demo"
            ws.mkdir(parents=True)
            (ws / "TASKS.md").write_text(
                "# Tasks\n\n- [ ] T-001 写一个文件\n",
                encoding="utf-8",
            )

            registry = ToolRegistry.load(paths)
            session = ExecutorSession(
                allowed_evolved={"run_service"},
                active_shell="project",
                project_id="demo",
                project_root="workspace/demo",
            )
            executor = ToolExecutor(
                registry=registry,
                session=session,
                confirm_fn=lambda *_a, **_k: "y",
                on_event=on_event,
            )
            executor.begin_turn()
            # TASKS.md is no longer read: nothing is armed.

            ev0 = next(p for t, p in events if t == "turn.evidence")
            self.assertIsNone(ev0.get("armed_task_id"))
            self.assertEqual(ev0.get("items"), [])

            # Cheap read-only list — still records evidence + services.state
            out = executor.run(
                "run_evolved",
                {"tool_name": "run_service", "arguments": {"action": "list"}},
            )
            self.assertTrue(out.ok, out)

            evidence_events = [p for t, p in events if t == "turn.evidence"]
            self.assertGreaterEqual(len(evidence_events), 2)
            last = evidence_events[-1]
            tools = [i["tool"] for i in last.get("items") or []]
            self.assertIn("run_service", tools)
            self.assertTrue(all(i.get("ok") for i in last["items"]))

            # Frontend contract: sidebar renders turn evidence
            panel = (_ROOT / "desktop" / "src" / "shells" / "unified" / "project-panel.ts").read_text(
                encoding="utf-8"
            )
            self.assertIn("turnEvidence", panel)

    def test_turn_evidence_keeps_test_terminal_and_diff_facts(self) -> None:
        with temporary_agent_paths() as paths:
            registry = ToolRegistry.load(paths)
            session = ExecutorSession(allowed_evolved={"structured_test", "interactive_terminal", "git_snapshot"})
            executor = ToolExecutor(registry=registry, session=session, confirm_fn=lambda *_a, **_k: "y")

            test_result = tool_ok("run_evolved", {
                "tool_name": "structured_test",
                "status": "failed",
                "suite": "pytest",
                "duration_ms": 1234,
                "failed": [{"file": "tests/test_bad.py", "line": 9, "test": "test_bad", "message": "assertion failed"}],
                "stdout_tail": "not for the compact evidence summary",
            })
            executor._record_turn_evidence(
                "run_evolved",
                {"tool_name": "structured_test", "arguments": {"working_dir": "workspace/demo"}},
                test_result,
                call_id="call-test",
            )

            terminal_result = tool_ok("run_evolved", {
                "tool_name": "interactive_terminal",
                "action": "start",
                "session_id": "it-0123456789abcdef",
                "state": "running",
            })
            executor._record_turn_evidence(
                "run_evolved",
                {"tool_name": "interactive_terminal", "arguments": {"action": "start"}},
                terminal_result,
                call_id="call-terminal",
            )

            snapshot_result = tool_ok("run_evolved", {
                "tool_name": "git_snapshot",
                "diff_stat": "2 files changed, 4 insertions(+), 1 deletion(-)",
                "status_lines": [" M src/app.ts", "?? src/new.ts"],
            })
            executor._record_turn_evidence(
                "run_evolved",
                {"tool_name": "git_snapshot", "arguments": {}},
                snapshot_result,
                call_id="call-diff",
            )

            test_item, terminal_item, diff_item = session.turn_evidence
            self.assertEqual(test_item["call_id"], "call-test")
            self.assertEqual(test_item["test"]["status"], "failed")
            self.assertEqual(test_item["test"]["failed"][0]["line"], 9)
            self.assertNotIn("message", test_item["test"]["failed"][0])
            self.assertNotIn("stdout_tail", test_item)
            self.assertEqual(terminal_item["terminal_session_id"], "it-0123456789abcdef")
            self.assertIn("2 files changed", diff_item["diff_summary"])
            self.assertIn("工作树快照", diff_item["diff_summary"])
            # A git snapshot observes the workspace; it cannot attribute old dirty files to this run.
            self.assertNotIn("src/app.ts", diff_item["paths"])
            self.assertNotIn("src/new.ts", diff_item["paths"])

    def test_progress_heartbeat_fires(self) -> None:
        """tool.progress heartbeat while a slow tool runs (>5s)."""
        with temporary_agent_paths(copy_tool_dirs=("common/run_service",)) as paths:
            events: list[tuple[str, dict[str, Any]]] = []

            def on_event(etype: str, payload: dict[str, Any]) -> None:
                events.append((etype, payload))

            registry = ToolRegistry.load(paths)
            executor = ToolExecutor(
                registry=registry,
                session=ExecutorSession(allowed_evolved={"run_service"}),
                confirm_fn=lambda *_a, **_k: "y",
                on_event=on_event,
            )
            # wait on unknown service fails quickly — use sleep via python tool? 
            # Instead sleep in ready wait with a process that never prints marker.
            started = time.monotonic()
            result = executor.run(
                "run_evolved",
                {
                    "tool_name": "run_service",
                    "arguments": {
                        "action": "start",
                        "name": "obs-slow",
                        "command": f"{sys.executable} -c \"import time; time.sleep(12)\"",
                        "working_dir": ".",
                        "ready_regex": "NEVER",
                        "ready_timeout_sec": 8,
                    },
                },
            )
            elapsed = time.monotonic() - started
            self.assertGreaterEqual(elapsed, 5.0)
            # May ok=False (not ready) or ok with warning depending on process still alive
            _ = result
            progress = [p for t, p in events if t == "tool.progress"]
            self.assertGreaterEqual(len(progress), 1, events)
            self.assertIn("仍在执行", str(progress[0].get("text") or ""))
            # cleanup
            executor.run(
                "run_evolved",
                {
                    "tool_name": "run_service",
                    "arguments": {"action": "stop", "name": "obs-slow", "force": True},
                },
            )


if __name__ == "__main__":
    unittest.main()
