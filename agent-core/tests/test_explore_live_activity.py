from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import subagent
from llm_client import LLMResponse
from tools.schema import tool_ok


class _LLM:
    def __init__(self):
        self.calls = 0

    def chat(self, _messages, **_kwargs):
        self.calls += 1
        return LLMResponse(content="Summary", tool_calls=[], model="fake", usage={}, finish_reason="stop", raw={})


def test_explore_emits_model_activity_and_traces_request(monkeypatch):
    scopes = []

    @contextmanager
    def model_request_scope(name):
        scopes.append(("enter", name))
        try:
            yield
        finally:
            scopes.append(("exit", name))

    monkeypatch.setitem(__import__("sys").modules, "llm_request_trace", SimpleNamespace(model_request_scope=model_request_scope))
    events = []
    runner = subagent.SubagentRunner(paths=SimpleNamespace(), on_event=lambda kind, payload: events.append((kind, payload)), activity_call_id="parent-1")
    session = SimpleNamespace(meta=SimpleNamespace(), scaffold_tool_turn=False, conversation_id="test-session")

    with patch.object(subagent.ToolRegistry, "load", return_value=SimpleNamespace(get_evolved=lambda _name: None)), \
         patch.object(subagent.ToolExecutor, "create", return_value=SimpleNamespace(session=SimpleNamespace(blocked_tools=frozenset()), cancel_event=None)), \
         patch.object(subagent, "build_explore_tools", return_value=[]), \
         patch.object(subagent, "_explore_system_prompt", return_value="prompt"), \
         patch("llm_routing.resolve_model_id_for_role", return_value="fake"):
        result = runner.run_explore("inspect", session=session, llm=_LLM())

    assert result.summary == "Summary"
    assert scopes == [("enter", "explore"), ("exit", "explore")]
    assert events == [("tool.progress", {
        "call_id": "parent-1", "tool": "explore", "phase": "model", "round": 1,
        "text": "Explore model round 1",
    })]


def test_explore_prompt_prefers_parent_read_for_explicit_file_scope():
    prompt_path = Path(subagent.__file__).resolve().parents[1] / "evolve" / "subagents" / "explore.md"
    text = prompt_path.read_text(encoding="utf-8")
    assert "父代理应优先直接" in text
    assert "具体文件路径" in text
    parent_prompt = prompt_path.parents[2] / "agent-core" / "prompts" / "core.txt"
    core_text = parent_prompt.read_text(encoding="utf-8")
    assert "do not dispatch explore only to read a few already-known files" in core_text
    assert "honor it" in core_text


class _OneReadLLM:
    def __init__(self):
        self.calls = 0

    def chat(self, _messages, **_kwargs):
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(
                content="", tool_calls=[{
                    "id": "read-call-1", "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }], model="fake", usage={}, finish_reason="tool_calls", raw={},
            )
        return LLMResponse(content="Summary", tool_calls=[], model="fake", usage={}, finish_reason="stop", raw={})


def test_explore_tags_real_read_tool_events_with_phase_and_round(monkeypatch):
    from contextlib import nullcontext
    import sys

    monkeypatch.setitem(sys.modules, "llm_request_trace", SimpleNamespace(model_request_scope=lambda _role: nullcontext()))
    events = []
    runner = subagent.SubagentRunner(paths=SimpleNamespace(), on_event=lambda kind, payload: events.append((kind, payload)), activity_call_id="parent-2")
    session = SimpleNamespace(meta=SimpleNamespace(), scaffold_tool_turn=False, conversation_id="test-session")

    class _Executor:
        session = SimpleNamespace(blocked_tools=frozenset())
        cancel_event = None

        def run(self, name, _args):
            self.on_event("tool.start", {"tool": name, "call_id": "read-call-1"})
            self.on_event("tool.end", {"tool": name, "call_id": "read-call-1", "ok": True})
            return tool_ok(name, {"text": "contents"})

    with patch.object(subagent.ToolRegistry, "load", return_value=SimpleNamespace(get_evolved=lambda _name: None)), \
         patch.object(subagent.ToolExecutor, "create", return_value=_Executor()), \
         patch.object(subagent, "build_explore_tools", return_value=[{
             "type": "function", "function": {"name": "read_file"},
         }]), \
         patch.object(subagent, "_explore_system_prompt", return_value="prompt"), \
         patch("llm_routing.resolve_model_id_for_role", return_value="fake"):
        runner.run_explore("inspect", session=session, llm=_OneReadLLM(), max_rounds=2)

    assert events[0][0] == "tool.progress"
    assert events[0][1]["phase"] == "model"
    assert events[0][1]["round"] == 1
    read_events = [payload for _kind, payload in events if payload.get("phase") == "read_tool"]
    assert [payload["tool"] for payload in read_events] == ["explore", "read_file", "read_file"]
    assert [payload["call_id"] for payload in read_events] == ["parent-2", "read-call-1", "read-call-1"]
    assert all(payload["round"] == 1 for payload in read_events)


def test_builtin_explore_uses_small_default_and_cancels_its_own_transport(monkeypatch):
    import threading
    from unittest.mock import Mock

    import llm_client
    from llm_client import LLMCancelledError
    from session import create_new
    from tests.isolation_helpers import temporary_agent_paths

    with temporary_agent_paths() as paths:
        session = create_new(paths)
        executor = subagent.ToolExecutor.create(paths=paths, session_dir=session.session_dir, allowed_evolved=set())
        cancel = threading.Event()
        executor.cancel_event = cancel
        client = Mock()
        monkeypatch.setattr(llm_client, 'LLMClient', lambda **_: client)
        observed = []

        def run(_self, _task, **kwargs):
            observed.append(kwargs)
            cancel.set()
            executor.cancel_active_explore()
            raise LLMCancelledError('cancelled')

        monkeypatch.setattr(subagent.SubagentRunner, 'run_explore_with_continue', run)
        result = executor.run('explore', {'task': 'read designated source files'})
        assert result.ok is False
        assert observed[0]['max_rounds'] == min(6, subagent.subagent_explore_max())
        assert observed[0]['allow_continue'] is False
        assert observed[0]['cancel_event'] is cancel
        assert executor.session.explore_builtin_calls == 1
        executor.cancel_active_explore()  # transport reference cleared even on failure
        client.cancel_current_request.assert_called_once()
