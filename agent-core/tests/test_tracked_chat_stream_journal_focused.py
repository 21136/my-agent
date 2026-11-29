"""Regression coverage for server._run_line tracked_chat stream_journal nonlocal closure."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_CORE = Path(__file__).resolve().parents[1]
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

from llm_client import HOST_INTERNAL_METADATA_KEY, LLMResponse, StreamHandlers
from server import TURN_LOCK, WsBridge, _build_repl, _patch_repl, _run_line, emit_error
from session import create_new
from tests.isolation_helpers import temporary_agent_paths
from tests.test_tool_failure_recovery_focused import _response, _tool_call
from tools.schema import tool_fail, tool_ok


def _tool_loop_responses():
    return [
        _response(None, [_tool_call("patch_file", {"path": "x"}, "patch-1")], "tool_calls"),
        _response(None, [_tool_call("run_command", {"command": "pytest"}, "cmd-1")], "tool_calls"),
        _response("I could not verify the requested change."),
        _response(None, [_tool_call("read_file", {"path": "x"}, "read-1")], "tool_calls"),
        _response(None, [_tool_call("patch_file", {"path": "x", "replacement": "fixed"}, "patch-2")], "tool_calls"),
        _response("The command result remains uncertain; human confirmation in a new turn is required."),
    ]


class _ScriptedStreamingLLM:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls = 0
        self._handlers: StreamHandlers | None = None

    def set_cancel_event(self, _event) -> None:
        pass

    def chat(self, messages, *, stream=None, **kwargs):
        del messages, kwargs
        self.calls += 1
        if stream is not None:
            self._handlers = stream
        response = self._responses.pop(0)
        if response.content and self._handlers and self._handlers.on_content_delta:
            self._handlers.on_content_delta(response.content)
        return response


def test_tracked_chat_first_request_with_nil_journal_does_not_raise() -> None:
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        events: list[dict] = []
        bridge = WsBridge(emit=events.append, paths=paths)
        repl = _build_repl(session, paths, bridge)
        llm = _ScriptedStreamingLLM([_response("第一份回答。")])
        repl.agent.llm = llm
        _patch_repl(repl, bridge)

        async def run() -> None:
            async with TURN_LOCK:
                await _run_line(repl, bridge, "你好", paths, lock_held=True)

        asyncio.run(run())
        assert llm.calls == 1
        assert not any(
            "UnboundLocalError" in str(event.get("message", ""))
            for event in events
            if event.get("type") == "error"
        )
        turn_ends = [event for event in events if event.get("type") == "turn.end"]
        assert len(turn_ends) == 1
        assert turn_ends[0].get("finish_reason") == "stop"


def test_tracked_chat_recovery_continuation_settles_without_persisting_partial() -> None:
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        events: list[dict] = []
        bridge = WsBridge(emit=events.append, paths=paths)
        repl = _build_repl(session, paths, bridge)
        llm = _ScriptedStreamingLLM(_tool_loop_responses())
        repl.agent.llm = llm
        _patch_repl(repl, bridge)

        def run_tool(name, arguments):
            if name == "patch_file":
                return tool_fail(name, "validation_error", "invalid patch arguments", details={"retry": True})
            if name == "run_command":
                return tool_fail(name, "command_failed", "exit code 1", details={"exit_code": 1})
            if name == "read_file":
                return tool_ok(name, {"content": "current file"})
            raise AssertionError(f"unexpected tool: {name}")

        repl.agent.executor.run = run_tool

        async def run() -> None:
            async with TURN_LOCK:
                await _run_line(
                    repl,
                    bridge,
                    "请修一下 x",
                    paths,
                    lock_held=True,
                )

        asyncio.run(run())

        partial = "I could not verify the requested change."
        incomplete_rows = [
            message
            for message in session.messages
            if message.get("role") == "assistant"
            and message.get("content") == partial
            and isinstance(message.get(HOST_INTERNAL_METADATA_KEY), dict)
            and message[HOST_INTERNAL_METADATA_KEY].get("stream_incomplete") is True
        ]
        assert incomplete_rows == [], (
            "recovery continuation must settle the journal instead of persisting a partial row"
        )
        assert llm.calls >= 4
        assert not any(
            "UnboundLocalError" in str(event.get("message", ""))
            for event in events
            if event.get("type") == "error"
        )


def test_emit_error_maps_unbound_local_to_chinese_companion_copy() -> None:
    events: list[dict] = []
    bridge = WsBridge(emit=events.append, paths=None)
    emit_error(
        bridge,
        "cannot access local variable 'stream_journal' where it is not associated with a value",
    )
    assert events == [
        {
            "type": "error",
            "message": "本轮请求未能正常启动，请重试；若仍失败请重新打开会话。",
        }
    ]