from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from llm_client import LLMResponse, StreamHandlers
from session import build_session_chat_history, create_new
from tests.isolation_helpers import temporary_agent_paths
from tools.schema import tool_fail, tool_ok
from server import WsBridge, _build_repl


def _tool_call(name: str, arguments: dict, call_id: str) -> dict:
    return {
        "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _response(content=None, calls=None, reason="stop"):
    return LLMResponse("fixture", content, calls or [], reason, None, {})


def _recovery_tool(name: str) -> dict:
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


def test_failed_write_then_command_error_gets_one_read_only_recovery_without_losing_stream_or_history():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        repl = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths))
        agent = repl.agent
        stream_chunks: list[str] = []
        agent.stream_handlers = StreamHandlers(on_content_delta=stream_chunks.append)
        requests = []
        tool_payloads = []
        responses = [
            _response(None, [_tool_call("patch_file", {"path": "x"}, "patch-1")], "tool_calls"),
            _response(None, [_tool_call("run_command", {"command": "pytest"}, "cmd-1")], "tool_calls"),
            _response("I could not verify the requested change."),
            _response(None, [_tool_call("read_file", {"path": "x"}, "read-1")], "tool_calls"),
            _response(None, [_tool_call("patch_file", {"path": "x", "replacement": "fixed"}, "patch-2")], "tool_calls"),
            _response("The command result remains uncertain; human confirmation in a new turn is required."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, messages, **kwargs):
                requests.append(messages)
                tool_payloads.append(kwargs.get("tools"))
                response = responses.pop(0)
                if response.content:
                    stream_chunks.append(response.content)
                return response

        agent.llm = ScriptedLLM()
        invoked = []

        def run_tool(name, arguments):
            invoked.append((name, arguments))
            if name == "patch_file":
                return tool_fail(name, "validation_error", "invalid patch arguments", details={"retry": True})
            if name == "run_command":
                return tool_fail(name, "command_failed", "exit code 1", details={"exit_code": 1})
            if name == "read_file":
                return tool_ok(name, {"content": "current file"})
            raise AssertionError(f"unexpected tool invocation: {name}")

        agent.executor.run = run_tool
        tools = [_recovery_tool(name) for name in ("patch_file", "run_command", "read_file")]
        result = agent._run_parent_tool_loop(
            max_rounds=8, tools=tools, model=session.meta.llm_model, segment_start_index=0,
        )

        assert result.final_text == (
            "I could not verify the requested change.\n\n"
            "The command result remains uncertain; human confirmation in a new turn is required."
        )
        assert len(requests) == 6
        assert stream_chunks.count("I could not verify the requested change.") == 1
        assert any(
            message.get("role") == "assistant" and message.get("content") == result.final_text
            for message in session.messages
        )
        assert invoked == [
            ("patch_file", {"path": "x"}),
            ("run_command", {"command": "pytest"}),
            ("read_file", {"path": "x"}),
        ]
        # The streamed intermediate answer is settled once, together with the recovery result.
        assert sum(
            message.get("role") == "assistant"
            and message.get("content") == result.final_text
            for message in session.messages
        ) == 1
        recovery_tools = {
            item["function"]["name"] for item in (tool_payloads[3] or [])
        }
        assert recovery_tools == {"read_file"}
        assert {item["function"]["name"] for item in (tool_payloads[4] or [])} == {"read_file"}
        assert any(
            message.get("role") == "user"
            and "核查" in str(message.get("content", ""))
            for message in requests[3]
        )
        session.save()
        reloaded = type(session).load(paths, session.conversation_id)
        assert any(
            message.get("role") == "assistant"
            and message.get("content") == result.final_text
            for message in reloaded.messages
        )
        history = build_session_chat_history(session)
        assert not any(
            item.get("role") == "user" and str(item.get("text", "")).startswith("[内核")
            for item in history
        )
        assert [item for item in history if item.get("role") == "assistant"] == [
            {"role": "assistant", "text": result.final_text},
        ]


def test_successful_read_only_tool_does_not_erase_prior_failure_before_final_answer():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        requests = []
        responses = [
            _response(None, [_tool_call("run_command", {"command": "pytest"}, "cmd-1")], "tool_calls"),
            _response(None, [_tool_call("read_file", {"path": "x"}, "read-1")], "tool_calls"),
            _response("Still blocked; the result is not verified."),
            _response("Final status: blocked."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, messages, **_kwargs):
                requests.append(messages)
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        agent.executor.run = lambda name, _args: (
            tool_fail(name, "command_failed", "exit code 1", details={"exit_code": 1})
            if name == "run_command" else tool_ok(name, {"content": "observed"})
        )
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in ("run_command", "read_file")],
            model=session.meta.llm_model, segment_start_index=0,
        )

        assert result.final_text == (
            "Still blocked; the result is not verified.\n\nFinal status: blocked."
        )
        assert len(requests) == 4
        assert any("核查" in str(m.get("content", "")) for m in requests[3])


def test_ordinary_chat_does_not_get_failure_recovery_nudge():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        calls = []

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                calls.append(1)
                return _response("A normal answer.")

        agent.llm = ScriptedLLM()
        result = agent._run_parent_tool_loop(
            max_rounds=4, tools=[], model=session.meta.llm_model, segment_start_index=0,
        )
        assert result.final_text == "A normal answer."
        assert len(calls) == 1


def test_actual_unadvertised_write_call_is_fail_closed_even_after_unrelated_read():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        requests = []
        responses = [
            _response(None, [_tool_call("run_command", {"command": "deploy"}, "cmd-1")], "tool_calls"),
            _response("The operation did not complete."),
            _response(None, [_tool_call("write_text", {"path": "x", "content": "unsafe"}, "write-1")], "tool_calls"),
            _response("I cannot safely continue without checking the outcome."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, messages, **kwargs):
                requests.append((messages, kwargs.get("tools")))
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        invoked = []

        def run_tool(name, arguments):
            invoked.append((name, arguments))
            return tool_fail(name, "command_failed", "exit code 1", details={"exit_code": 1})

        agent.executor.run = run_tool
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in ("run_command", "read_file", "write_text")],
            model=session.meta.llm_model, segment_start_index=0,
        )

        assert result.final_text == (
            "The operation did not complete.\n\nI cannot safely continue without checking the outcome."
        )
        assert invoked == [("run_command", {"command": "deploy"})]
        assert {item["function"]["name"] for item in requests[2][1]} == {"read_file"}
        blocked = [
            message for message in session.messages
            if message.get("role") == "tool" and message.get("tool_call_id") == "write-1"
        ]
        assert len(blocked) == 1
        assert json.loads(blocked[0]["content"])["error"]["code"] == "permission_denied"


def test_pre_execution_validation_failure_can_choose_different_authorized_strategy():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        responses = [
            _response(None, [_tool_call("patch_file", {"path": "x"}, "patch-bad")], "tool_calls"),
            _response("The patch arguments were invalid."),
            _response(None, [_tool_call("write_text", {"path": "x", "content": "correct"}, "write-new")], "tool_calls"),
            _response("The target remains unverified after the alternate strategy."),
            _response("The changed state has been checked."),
        ]
        advertised_tools = []

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **kwargs):
                advertised_tools.append(kwargs.get("tools"))
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        invoked = []

        def run_tool(name, arguments):
            invoked.append((name, arguments))
            if name == "patch_file":
                return tool_fail(name, "validation_error", "invalid arguments", details={"retry": True})
            return tool_ok(name, {"written": True})

        agent.executor.run = run_tool
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in ("patch_file", "write_text", "read_file")],
            model=session.meta.llm_model, segment_start_index=0,
        )

        assert invoked == [
            ("patch_file", {"path": "x"}),
            ("write_text", {"path": "x", "content": "correct"}),
        ]
        assert {item["function"]["name"] for item in advertised_tools[2]} == {
            "patch_file", "write_text", "read_file",
        }
        assert result.final_text == (
            "The patch arguments were invalid.\n\n"
            "The target remains unverified after the alternate strategy."
        )


@pytest.mark.parametrize(
    "blocked_code,blocked_message",
    [("permission_denied", "not authorized"), ("timeout", "operation timed out")],
)
def test_later_permission_refusal_or_timeout_clears_stale_recovery_failure(blocked_code, blocked_message):
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        responses = [
            _response(None, [_tool_call("patch_file", {"path": "x"}, "patch-1")], "tool_calls"),
            _response(None, [_tool_call("write_text", {"path": "x"}, "write-2")], "tool_calls"),
            _response("Stopped at the authorization/timeout boundary."),
        ]
        calls = []

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                calls.append(1)
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        agent.executor.run = lambda name, _args: (
            tool_fail(name, "validation_error", "invalid patch", details={"retry": False})
            if name == "patch_file"
            else tool_fail(name, blocked_code, blocked_message)
        )
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in ("patch_file", "write_text")],
            model=session.meta.llm_model, segment_start_index=0,
        )
        assert result.final_text == "Stopped at the authorization/timeout boundary."
        assert len(calls) == 3


def test_successful_repair_write_clears_pending_recovery_nudge():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        responses = [
            _response(None, [_tool_call("patch_file", {"path": "x"}, "patch-1")], "tool_calls"),
            _response(None, [_tool_call("patch_file", {"path": "x", "replacement": "fixed"}, "patch-2")], "tool_calls"),
            _response("The alternate write completed."),
        ]
        calls = []

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                calls.append(1)
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        def run_tool(name, arguments):
            if name == "patch_file" and "replacement" not in arguments:
                return tool_fail(name, "validation_error", "invalid patch", details={"retry": True})
            return tool_ok(name, {"written": True})

        agent.executor.run = run_tool
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in ("patch_file", "write_text")],
            model=session.meta.llm_model, segment_start_index=0,
        )
        assert result.final_text == "The alternate write completed."
        assert len(calls) == 3


def test_read_only_recovery_lock_blocks_two_consecutive_forged_write_calls():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        responses = [
            _response(None, [_tool_call("run_command", {"command": "deploy"}, "cmd-1")], "tool_calls"),
            _response("The command outcome is uncertain."),
            _response(None, [_tool_call("write_text", {"path": "x", "content": "first"}, "write-1")], "tool_calls"),
            _response(None, [_tool_call("patch_file", {"path": "x", "replacement": "second"}, "write-2")], "tool_calls"),
            _response("I cannot safely continue without human confirmation in a new turn."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        invoked = []

        def run_tool(name, arguments):
            invoked.append((name, arguments))
            if name == "run_command":
                return tool_fail(name, "command_failed", "exit code 1", details={"exit_code": 1})
            return tool_ok(name, {"unexpected_write": True})

        agent.executor.run = run_tool
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in ("run_command", "read_file", "write_text", "patch_file")],
            model=session.meta.llm_model, segment_start_index=0,
        )

        assert invoked == [("run_command", {"command": "deploy"})]
        blocked_ids = {
            message.get("tool_call_id") for message in session.messages
            if message.get("role") == "tool"
            and json.loads(message["content"]).get("error", {}).get("code") == "permission_denied"
        }
        assert blocked_ids == {"write-1", "write-2"}
        assert result.final_text.endswith("I cannot safely continue without human confirmation in a new turn.")


def test_successful_write_to_unrelated_target_does_not_clear_pending_failure():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        responses = [
            _response(None, [_tool_call("patch_file", {"path": "target.py"}, "patch-1")], "tool_calls"),
            _response(None, [_tool_call("write_text", {"path": "unrelated.txt", "content": "x"}, "write-2")], "tool_calls"),
            _response("The requested target is still not verified."),
            _response("I will inspect the original target before concluding."),
        ]
        requests = []

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, messages, **_kwargs):
                requests.append(messages)
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        agent.executor.run = lambda name, _args: (
            tool_fail(name, "validation_error", "missing required patch fields", details={"retry": True})
            if name == "patch_file" else tool_ok(name, {"written": True})
        )
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in ("patch_file", "write_text", "read_file")],
            model=session.meta.llm_model, segment_start_index=0,
        )

        assert result.final_text == (
            "The requested target is still not verified.\n\nI will inspect the original target before concluding."
        )
        assert len(requests) == 4
        assert any("尚未证明任务已完成" in str(m.get("content", "")) for m in requests[3])


def test_unledgered_patch_failure_is_uncertain_and_recovery_is_read_only():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        responses = [
            _response(None, [_tool_call("patch_file", {"path": "target.py", "find": "old", "replacement": "new"}, "patch-1")], "tool_calls"),
            _response("The patch returned an incomplete result."),
            _response("I will check the file state."),
        ]
        tool_payloads = []
        messages_seen = []

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **kwargs):
                messages_seen.append(_messages)
                tool_payloads.append(kwargs.get("tools"))
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        agent.executor.run = lambda name, _args: tool_fail(
            name, "validation_error", "patch result not fully recorded",
            details={"applied_unledgered": True},
        )
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in ("patch_file", "write_text", "read_file")],
            model=session.meta.llm_model, segment_start_index=0,
        )

        assert len(tool_payloads) == 3
        assert {item["function"]["name"] for item in tool_payloads[2]} == {"read_file"}
        assert any(
            "副作用结果不确定" in str(message.get("content", ""))
            for message in messages_seen[2]
        )
        recovery_notice = next(
            str(message.get("content", ""))
            for message in messages_seen[2]
            if message.get("role") == "user" and "副作用结果不确定" in str(message.get("content", ""))
        )
        assert "仅限当前恢复机会" in recovery_notice
        assert "下一条真实用户消息" in recovery_notice


def test_real_applied_unledgered_envelope_is_not_free_retryable():
    from agent import _is_retryable

    result = tool_fail(
        "run_evolved", "validation_error",
        "file was updated but patch ledger recording failed; do not retry",
        details={
            "ok": False, "write_state": "applied_unledgered", "applied": True,
            "ledger_recorded": False, "path": "workspace/project/target.py",
            "result_hash": "synthetic-result-hash",
        },
    )
    assert _is_retryable(result) is False


def test_outer_success_with_inner_failure_is_handled_as_uncertain_write_failure():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        responses = [
            _response(None, [_tool_call("run_evolved", {
                "tool_name": "patch_file", "arguments": {"path": "target.py"},
            }, "evolved-patch")], "tool_calls"),
            _response("The patch result requires checking."),
            _response("The file may have changed; human confirmation in a new turn is needed."),
        ]
        tool_payloads = []

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **kwargs):
                tool_payloads.append(kwargs.get("tools"))
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        agent.executor.run = lambda _name, _arguments: tool_ok("run_evolved", {
            "ok": False, "tool_name": "patch_file", "write_state": "applied_unledgered",
            "applied": True, "ledger_recorded": False, "path": "target.py",
            "error": "file was updated but ledger recording failed",
        })
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in ("run_evolved", "read_file", "write_text")],
            model=session.meta.llm_model, segment_start_index=0,
        )

        assert len(tool_payloads) == 3
        assert {item["function"]["name"] for item in tool_payloads[2]} == {"read_file"}
        assert "file may have changed" in result.final_text


def test_malformed_tool_call_json_does_not_reuse_unbound_or_previous_arguments():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        malformed = {
            "id": "bad-json", "type": "function",
            "function": {"name": "patch_file", "arguments": "{not-json"},
        }
        responses = [
            _response(None, [malformed], "tool_calls"),
            _response("The malformed call was not executed."),
            _response("No operation was performed; the call was malformed."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        result = agent._run_parent_tool_loop(
            max_rounds=4,
            tools=[_recovery_tool("patch_file")],
            model=session.meta.llm_model, segment_start_index=0,
        )
        assert result.final_text == (
            "The malformed call was not executed.\n\n"
            "No operation was performed; the call was malformed."
        )


def test_real_run_evolved_patch_ledger_failure_preserves_applied_state_and_is_not_retryable(monkeypatch):
    from agent import _is_retryable
    from tools.builtin import run_evolved
    from tools.registry import ToolRegistry

    with temporary_agent_paths(copy_tool_dirs=("coding/patch_file",)) as paths:
        monkeypatch.setenv("MY_AGENT_ROOT", str(paths.agent_root))
        registry = ToolRegistry.load(paths)
        target = paths.workspace / "real-envelope.txt"
        target.write_text("before\n", encoding="utf-8")
        arguments = {
            "tool_name": "patch_file",
            "arguments": {
                "path": "workspace/real-envelope.txt", "find": "before",
                "replacement": "after", "patch_id": "focused-applied-unledgered",
            },
        }
        preview = run_evolved.run(
            {**arguments, "dry_run": True}, registry=registry, paths=paths,
            allowed_tools={"patch_file"}, current_project_id="",
        )
        assert preview.ok
        expected_script = registry.get_evolved("patch_file").entry.script_path.resolve()
        module = next(
            loaded
            for (name, cached_path, _mtime), loaded in run_evolved._IN_PROCESS_MODULE_CACHE.items()
            if name == "patch_file" and Path(cached_path).resolve() == expected_script
        )

        def fail_ledger(_path, _entry):
            raise OSError("ledger unavailable in isolated test")

        monkeypatch.setattr(module, "_append_ledger", fail_ledger)
        result = run_evolved.run(
            arguments, registry=registry, paths=paths,
            allowed_tools={"patch_file"}, current_project_id="",
        )

        assert result.ok is False
        assert result.error is not None and result.error.code == "validation_error"
        assert result.error.details["write_state"] == "applied_unledgered"
        assert result.error.details["applied"] is True
        assert result.error.details["ledger_recorded"] is False
        assert target.read_text(encoding="utf-8") == "after\n"
        assert _is_retryable(result) is False


def test_recovery_rejects_forged_readonly_tool_not_in_original_authorization():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        responses = [
            _response(None, [_tool_call("run_command", {"command": "deploy"}, "cmd-1")], "tool_calls"),
            _response("The command outcome is uncertain."),
            _response(None, [_tool_call("read_file", {"path": "unapproved.txt"}, "read-forged")], "tool_calls"),
            _response("The unauthorized read was not performed."),
        ]
        tool_payloads = []

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **kwargs):
                tool_payloads.append(kwargs.get("tools"))
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        invoked = []

        def run_tool(name, arguments):
            invoked.append((name, arguments))
            return tool_fail(name, "command_failed", "exit code 1", details={"exit_code": 1})

        agent.executor.run = run_tool
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool("run_command"), _recovery_tool("write_text")],
            model=session.meta.llm_model, segment_start_index=0,
        )

        assert {item["function"]["name"] for item in tool_payloads[2] or []} == set()
        assert invoked == [("run_command", {"command": "deploy"})]
        denied = next(
            message for message in session.messages
            if message.get("role") == "tool" and message.get("tool_call_id") == "read-forged"
        )
        assert json.loads(denied["content"])["error"]["code"] == "permission_denied"
        assert result.final_text.endswith("The unauthorized read was not performed.")


@pytest.mark.parametrize("details", [
    {"write_state": "unknown", "applied": None, "ledger_recorded": False},
    {"write_state": "applied", "applied": True, "ledger_recorded": True},
])
def test_unknown_or_applied_write_result_gets_only_read_only_agent_loop_recovery(details):
    from agent import _is_retryable

    failure = tool_fail(
        "run_evolved", "validation_error", "host write outcome must be verified",
        details={**details, "retry": True},
    )
    assert _is_retryable(failure) is False

    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        tool_payloads = []
        responses = [
            _response(None, [_tool_call("run_evolved", {"tool_name": "patch_file"}, "write")], "tool_calls"),
            _response("The write result needs verification."),
            _response(None, [_tool_call("read_file", {"path": "host:docs/file.txt"}, "verify")], "tool_calls"),
            _response("Final: verified without retry."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **kwargs):
                tool_payloads.append(kwargs.get("tools"))
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        calls = []
        def execute(name, arguments):
            calls.append((name, arguments))
            if name == "run_evolved":
                return failure
            assert name == "read_file"
            return tool_ok(name, {"content": "checked"})
        agent.executor.run = execute
        result = agent._run_parent_tool_loop(
            max_rounds=5,
            tools=[_recovery_tool("run_evolved"), _recovery_tool("read_file"), _recovery_tool("write_text")],
            model=session.meta.llm_model, segment_start_index=0,
        )
        assert result.final_text == "The write result needs verification.\n\nFinal: verified without retry."
        assert [name for name, _args in calls] == ["run_evolved", "read_file"]
        assert {item["function"]["name"] for item in tool_payloads[2]} == {"read_file"}


@pytest.mark.parametrize(
    "failed_tool,alternate_tool,failed_args,alternate_args",
    [
        ("fetch_url", "web_search", {"url": "https://example.test/page"}, {"query": "example page"}),
        ("web_search", "fetch_url", {"query": "example page"}, {"url": "https://example.test/page"}),
        ("fetch_url", "fetch_url", {"url": "https://example.test/page"}, {"url": "https://example.test/other"}),
        ("web_search", "web_search", {"query": "first query"}, {"query": "different query"}),
    ],
)
def test_read_only_network_timeout_gets_one_bounded_alternate_check_without_replay(
    failed_tool, alternate_tool, failed_args, alternate_args,
):
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        requests = []
        tool_payloads = []
        responses = [
            _response(None, [_tool_call(failed_tool, failed_args, "network-1")], "tool_calls"),
            _response("The network request timed out; I will verify with an alternate read-only source."),
            _response(None, [_tool_call(alternate_tool, alternate_args, "network-2")], "tool_calls"),
            _response("The alternate read-only check completed; the original page result remains unavailable."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, messages, **kwargs):
                requests.append(messages)
                tool_payloads.append(kwargs.get("tools"))
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        invoked = []

        def run_tool(name, arguments):
            invoked.append((name, arguments))
            if name == failed_tool:
                return tool_fail(
                    name, "timeout", "read-only network request timed out",
                    details={"side_effects": False},
                )
            if name == alternate_tool:
                return tool_ok(name, {"checked": True})
            raise AssertionError(f"unexpected tool invocation: {name}")

        agent.executor.run = run_tool
        tools = [
            _recovery_tool(name)
            for name in ("fetch_url", "web_search", "read_file", "write_text", "run_command")
        ]
        result = agent._run_parent_tool_loop(
            max_rounds=8, tools=tools, model=session.meta.llm_model, segment_start_index=0,
        )

        assert result.final_text == (
            "The network request timed out; I will verify with an alternate read-only source.\n\n"
            "The alternate read-only check completed; the original page result remains unavailable."
        )
        assert invoked == [(failed_tool, failed_args), (alternate_tool, alternate_args)]
        assert {item["function"]["name"] for item in tool_payloads[2]} == {
            "fetch_url", "web_search", "read_file", "write_text", "run_command",
        }
        assert any(
            message.get("role") == "user" and "核查" in str(message.get("content", ""))
            for message in requests[2]
        )


@pytest.mark.parametrize("network_tool,args", [
    ("fetch_url", {"url": "https://example.test/page"}),
    ("web_search", {"query": "example page"}),
])
def test_read_only_network_timeout_recovery_does_not_replay_same_call(network_tool, args):
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        responses = [
            _response(None, [_tool_call(network_tool, args, "network-1")], "tool_calls"),
            _response("The request timed out; I will check it once."),
            _response(None, [_tool_call(
                network_tool,
                args,
                "network-2",
            )], "tool_calls"),
            _response("The repeated network request was blocked; the result remains unknown."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        invocations = []

        def run_tool(name, arguments):
            invocations.append((name, arguments))
            return tool_fail(name, "timeout", "timed out")

        agent.executor.run = run_tool
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in (network_tool, "read_file")],
            model=session.meta.llm_model,
            segment_start_index=0,
        )

        assert invocations == [(network_tool, args)]
        assert result.final_text.endswith("The repeated network request was blocked; the result remains unknown.")


@pytest.mark.parametrize("blocked_tool,arguments", [
    ("write_text", {"path": "x", "text": "new"}),
    ("run_command", {"command": "echo unsafe"}),
])
def test_write_or_command_timeout_does_not_open_recovery(blocked_tool, arguments):
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        calls = []
        responses = [
            _response(None, [_tool_call(blocked_tool, arguments, "unsafe-1")], "tool_calls"),
            _response("The operation timed out; I stopped without retrying it."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                calls.append(1)
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        invoked = []
        agent.executor.run = lambda name, args: (
            invoked.append((name, args))
            or tool_fail(name, "timeout", "operation timed out", details={"side_effects": "unknown"})
        )
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in (blocked_tool, "read_file", "fetch_url", "web_search")],
            model=session.meta.llm_model,
            segment_start_index=0,
        )

        assert invoked == [(blocked_tool, arguments)]
        assert len(calls) == 2
        assert result.final_text == "The operation timed out; I stopped without retrying it."


@pytest.mark.parametrize("network_tool,args", [
    ("fetch_url", {"url": "https://example.test/page"}),
    ("web_search", {"query": "example page"}),
])
def test_network_timeout_with_uncertain_side_effects_does_not_open_recovery(network_tool, args):
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        calls = []
        responses = [
            _response(None, [_tool_call(network_tool, args, "network-1")], "tool_calls"),
            _response("The request timed out; no follow-up was attempted."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                calls.append(1)
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        invoked = []
        agent.executor.run = lambda name, call_args: (
            invoked.append((name, call_args))
            or tool_fail(name, "timeout", "request timed out", details={"side_effects": "unknown"})
        )
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool(name) for name in (network_tool, "read_file")],
            model=session.meta.llm_model,
            segment_start_index=0,
        )

        assert invoked == [(network_tool, args)]
        assert len(calls) == 2
        assert result.final_text == "The request timed out; no follow-up was attempted."


def test_network_timeout_recovery_can_fetch_alternate_url_then_confirm_write(monkeypatch):
    from tools.executor import _BUILTIN_RUNNERS

    with temporary_agent_paths(copy_tool_dirs=("common/write_text",)) as paths:
        monkeypatch.setenv("MY_AGENT_ROOT", str(paths.agent_root))
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        agent.executor.session.allowed_evolved = {"write_text"}
        confirmations = []
        agent.executor.confirm_fn = lambda preview, allow_all: (
            confirmations.append((preview, allow_all)) or "y"
        )
        fetch_calls = []

        def fetch_url(arguments, *, paths=None):
            fetch_calls.append(arguments["url"])
            if arguments["url"] == "https://example.test/broken-image":
                return tool_fail(
                    "fetch_url", "timeout", "fetch timed out",
                    details={"side_effects": False},
                )
            return tool_ok("fetch_url", {"content": "Found a usable image URL."})

        monkeypatch.setitem(_BUILTIN_RUNNERS, "fetch_url", fetch_url)
        url_a = "https://example.test/broken-image"
        url_b = "https://example.test/alternate-image"
        target = "workspace/approved-image.txt"
        responses = [
            _response(None, [_tool_call("fetch_url", {"url": url_a}, "fetch-1")], "tool_calls"),
            _response("The first page timed out; I will inspect an alternate image page."),
            _response(None, [_tool_call("fetch_url", {"url": url_b}, "fetch-2")], "tool_calls"),
            _response(None, [_tool_call(
                "run_evolved",
                {"tool_name": "write_text", "arguments": {"path": target, "content": "approved image URL"}},
                "write-1",
            )], "tool_calls"),
            _response("The alternate image page was checked and the file was saved after confirmation."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        tools = [
            _recovery_tool("fetch_url"),
            _recovery_tool("run_evolved"),
        ]
        result = agent._run_parent_tool_loop(
            max_rounds=8, tools=tools, model=session.meta.llm_model, segment_start_index=0,
        )

        assert fetch_calls == [url_a, url_b]
        assert len(confirmations) == 1
        assert confirmations[0][1] is True
        assert (paths.agent_root / target).read_text(encoding="utf-8") == "approved image URL"
        assert result.final_text.endswith("saved after confirmation.")


def test_network_timeout_recovery_does_not_allow_unadvertised_tool():
    with temporary_agent_paths() as paths:
        session = create_new(paths)
        agent = _build_repl(session, paths, WsBridge(emit=lambda _event: None, paths=paths)).agent
        responses = [
            _response(None, [_tool_call("fetch_url", {"url": "https://example.test/a"}, "fetch-1")], "tool_calls"),
            _response("The read-only network request timed out."),
            _response(None, [_tool_call("run_command", {"command": "echo forged"}, "forged-1")], "tool_calls"),
            _response("The unadvertised command was not run."),
        ]

        class ScriptedLLM:
            def set_cancel_event(self, _event):
                pass

            def chat(self, _messages, **_kwargs):
                return responses.pop(0)

        agent.llm = ScriptedLLM()
        invoked = []

        def run_tool(name, args):
            invoked.append((name, args))
            return tool_fail(name, "timeout", "fetch timed out", details={"side_effects": False})

        agent.executor.run = run_tool
        result = agent._run_parent_tool_loop(
            max_rounds=8,
            tools=[_recovery_tool("fetch_url")],
            model=session.meta.llm_model,
            segment_start_index=0,
        )

        assert invoked == [("fetch_url", {"url": "https://example.test/a"})]
        denied = next(
            message for message in session.messages
            if message.get("role") == "tool" and message.get("tool_call_id") == "forged-1"
        )
        assert json.loads(denied["content"])["error"]["code"] == "permission_denied"
        assert result.final_text.endswith("The unadvertised command was not run.")
