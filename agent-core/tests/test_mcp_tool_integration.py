from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from paths import AgentPaths
from tools.executor import ExecutorSession, ToolExecutor
from tools.logging import EvolveLog
from tools.registry import ToolRegistry


SERVER = {
    "name": "demo",
    "enabled": True,
    "transport": "stdio",
    "command": "never-launched-by-test",
    "tools": ["echo"],
}
CONFIG = {"enabled": True, "servers": [SERVER]}
CALL = {"action": "call_tool", "server": "demo", "tool": "echo",
        "arguments": {"marker": "ARGUMENT_SECRET", "count": 3}}


@pytest.fixture
def setup_executor(tmp_path):
    agent_root = tmp_path / "agent"
    (agent_root / "evolve").mkdir(parents=True)
    (agent_root / "evolve" / "_index.core.toml").write_text("", encoding="utf-8")
    paths = AgentPaths.from_root(agent_root)
    registry = ToolRegistry.load(paths)
    session_dir = agent_root / "data" / "sessions" / "conversation-1"
    session = ExecutorSession(session_dir=session_dir, host_run_id="123e4567-e89b-42d3-a456-426614174000")
    session._begin_host_call_receipts_turn()
    bound_session = SimpleNamespace(conversation_id=session_dir.name, session_dir=session_dir)
    events = []
    prompts = []
    launches = []
    log = EvolveLog(session_dir / "evolve_log.jsonl")

    def confirm(preview, allow_all):
        prompts.append((preview, allow_all))
        return "y"

    executor = ToolExecutor(
        registry=registry, session=session, confirm_fn=confirm,
        on_event=lambda kind, payload: events.append((kind, payload)),
        evolve_log=log, project_worker_host_dispatch=lambda _args: None,
        bound_session=bound_session,
    )
    return SimpleNamespace(
        executor=executor, session=session, paths=paths, events=events,
        prompts=prompts, launches=launches, log=log, bound_session=bound_session,
    )


@pytest.fixture
def mcp_operation(monkeypatch, setup_executor):
    import mcp_client

    monkeypatch.setattr(mcp_client, "load_mcp_config", lambda _root: CONFIG)

    def operation(config, action, server, *, tool=None, arguments=None, cancel=None):
        setup_executor.launches.append((config, action, server, tool, arguments, cancel))
        return {"ok": True, "data": {"echo": "OUTPUT_SECRET"}}

    monkeypatch.setattr(mcp_client, "mcp_operation", operation)
    return operation


def test_forged_action_and_non_json_arguments_fail_closed(setup_executor, mcp_operation):
    ctx = setup_executor
    for action in ([], {}, 3, None):
        result = ctx.executor.run("mcp", {**CALL, "action": action})
        assert not result.ok
    for bad_value in (object(), float("nan"), b"bytes", {1: "non-string-key"}):
        result = ctx.executor.run("mcp", {**CALL, "arguments": {"bad": bad_value}})
        assert not result.ok
    assert ctx.prompts == []
    assert ctx.launches == []
    assert ctx.events == []
    log_text = ctx.log.path.read_text(encoding="utf-8")
    assert "ARGUMENT_SECRET" not in log_text
    assert "non-string-key" not in log_text


def test_mcp_is_denied_without_explicit_confirm_or_when_declined(setup_executor, mcp_operation):
    ctx = setup_executor
    ctx.executor.confirm_fn = None
    result = ctx.executor.run("mcp", CALL)
    assert not result.ok
    assert ctx.launches == [] and ctx.events == []

    for declined in ("n", "yes", "a", True):
        ctx.executor.confirm_fn = lambda *_args, choice=declined: choice
        result = ctx.executor.run("mcp", CALL)
        assert not result.ok
        assert ctx.launches == [] and ctx.events == []


def test_mcp_cancel_and_stale_host_context_never_dispatch(setup_executor, mcp_operation):
    ctx = setup_executor
    cancel = threading.Event()
    ctx.executor.cancel_event = cancel
    cancel.set()
    assert not ctx.executor.run("mcp", CALL).ok
    assert ctx.prompts == [] and ctx.launches == [] and ctx.events == []

    cancel.clear()
    def cancel_after_confirm(_preview, _allow_all):
        cancel.set()
        return "y"
    ctx.executor.confirm_fn = cancel_after_confirm
    assert not ctx.executor.run("mcp", CALL).ok
    assert ctx.launches == [] and ctx.events == []

    cancel.clear()
    def replace_host_context(_preview, _allow_all):
        ctx.session.host_run_id = "223e4567-e89b-42d3-a456-426614174000"
        return "y"
    ctx.executor.confirm_fn = replace_host_context
    assert not ctx.executor.run("mcp", CALL).ok
    assert ctx.launches == [] and ctx.events == []


def test_mcp_scope_modes_and_configuration_disable_before_confirmation(setup_executor, monkeypatch):
    import mcp_client

    ctx = setup_executor
    monkeypatch.setattr(mcp_client, "load_mcp_config", lambda _root: CONFIG)
    launched = []
    monkeypatch.setattr(mcp_client, "mcp_operation", lambda *a, **kw: launched.append((a, kw)))
    blocked_contexts = [
        {"turn_mode": "ask"},
        {"ordinary_work_intent": "read_only"},
        {"ordinary_work_intent": "plan_only"},
        {"evolution_id": "evolution-1"},
        {"write_scope_root": str(ctx.paths.agent_root)},
        {"terminal_scope_kind": "project"},
        {"companion_multi_project_orchestration_active": True},
        {"project_active_task_id": "task-1"},
        {"project_worker_host_dispatch": None},
    ]
    for attrs in blocked_contexts:
        for key, value in attrs.items():
            setattr(ctx.executor.session if key != "project_worker_host_dispatch" else ctx.executor, key, value)
        ctx.prompts.clear()
        ctx.events.clear()
        assert not ctx.executor.run("mcp", CALL).ok
        assert ctx.prompts == [] and ctx.events == [] and launched == []
        for key, value in attrs.items():
            if key == "turn_mode": setattr(ctx.executor.session, key, "agent")
            elif key == "ordinary_work_intent": setattr(ctx.executor.session, key, "execute")
            elif key == "evolution_id": setattr(ctx.executor.session, key, "")
            elif key == "write_scope_root": setattr(ctx.executor.session, key, "")
            elif key == "terminal_scope_kind": setattr(ctx.executor.session, key, "")
            elif key == "companion_multi_project_orchestration_active": setattr(ctx.executor.session, key, False)
            elif key == "project_active_task_id": setattr(ctx.executor.session, key, "")
            elif key == "project_worker_host_dispatch": setattr(ctx.executor, key, lambda _args: None)

    object.__setattr__(ctx.paths, "_managed_readonly_context", object())
    assert not ctx.executor.run("mcp", CALL).ok
    assert ctx.prompts == [] and launched == []
    object.__setattr__(ctx.paths, "_managed_readonly_context", None)

    monkeypatch.setattr(mcp_client, "load_mcp_config", lambda _root: {"enabled": False, "servers": []})
    assert not ctx.executor.run("mcp", CALL).ok
    assert ctx.prompts == [] and launched == [] and ctx.events == []


def test_confirmed_mcp_emits_sanitized_events_receipt_and_spills_large_result(
    setup_executor, monkeypatch, mcp_operation,
):
    ctx = setup_executor
    monkeypatch.setenv("TOOL_OUTPUT_SPILL_CHARS", "64")
    monkeypatch.setenv("TOOL_OUTPUT_PREVIEW_CHARS", "32")
    import mcp_client

    def large_operation(config, action, server, *, tool=None, arguments=None, cancel=None):
        ctx.launches.append((config, action, server, tool, arguments, cancel))
        return {"ok": True, "data": {"payload": "OUTPUT_SECRET" * 100}}

    monkeypatch.setattr(mcp_client, "mcp_operation", large_operation)
    result = ctx.executor.run("mcp", CALL)

    assert result.ok and result.truncated and result.output_path
    assert len(result.data["preview"]) <= 32
    assert ctx.launches[0][1:5] == ("call_tool", "demo", "echo", CALL["arguments"])
    assert [kind for kind, _ in ctx.events] == ["tool.start", "tool.end"]
    start, end = (payload for _kind, payload in ctx.events)
    assert start["tool"] == end["tool"] == "mcp"
    assert start["call_id"] == end["call_id"]
    assert start["summary"] and end["summary"]
    assert start["arguments"] == {}
    assert "endpoint" not in start
    assert set(end) == {"tool", "call_id", "ok", "summary", "output_path"}
    assert end["output_path"] is None
    assert ctx.session.host_tool_receipts[-1] == {
        "host_run_id": "123e4567-e89b-42d3-a456-426614174000", "call_id": start["call_id"], "tool": "mcp", "ok": True,
    }
    log_text = ctx.log.path.read_text(encoding="utf-8")
    for secret in ("ARGUMENT_SECRET", "OUTPUT_SECRET", "never-launched-by-test"):
        assert secret not in log_text
    assert json.loads(log_text.splitlines()[-1])["arguments"] == {"redacted": True}


def test_early_cancel_log_redacts_mcp_payload(setup_executor, mcp_operation):
    ctx = setup_executor
    ctx.executor.cancel_event = threading.Event()
    ctx.executor.cancel_event.set()
    ctx.executor.run("mcp", CALL)
    logged = json.loads(ctx.log.path.read_text(encoding="utf-8").splitlines()[-1])
    assert logged["arguments"] == {"redacted": True}
    assert "ARGUMENT_SECRET" not in ctx.log.path.read_text(encoding="utf-8")


def test_agent_exposes_mcp_only_when_requested_and_enabled(setup_executor, monkeypatch):
    import mcp_client
    from agent import build_llm_tools

    ctx = setup_executor
    monkeypatch.setattr(mcp_client, "load_mcp_config", lambda _root: CONFIG)
    session = SimpleNamespace(meta=SimpleNamespace(turn_mode="agent"), paths=ctx.paths)
    names = [row["function"]["name"] for row in build_llm_tools(
        session, registry=ctx.executor.registry, include_mcp=True,
    )]
    assert "mcp" in names
    assert "mcp" not in [row["function"]["name"] for row in build_llm_tools(
        session, registry=ctx.executor.registry, include_mcp=False,
    )]
