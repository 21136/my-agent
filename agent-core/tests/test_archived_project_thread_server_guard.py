from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from paths import AgentPaths
from project_switch import archive_project_thread, record_project_session
from server import WsBridge, WsSessionHandler


def _setup(tmp_path: Path, *, archived: bool):
    paths = AgentPaths(tmp_path, tmp_path / "workspace", tmp_path / "data", tmp_path / "evolve")
    session_id = "project-thread-archived" if archived else "project-thread-active"
    session = SimpleNamespace(conversation_id=session_id, meta=SimpleNamespace(project_id="project-a"))
    if archived:
        archive_project_thread(paths, "project-a", session_id)
    events: list[dict] = []
    bridge = WsBridge(emit=events.append, paths=paths)
    handler = WsSessionHandler(paths)
    repl = SimpleNamespace(session=session)
    return handler, repl, bridge, events


@pytest.mark.parametrize("message", [
    {"type": "user.message", "text": "不应写入归档线"},
    {"type": "command", "name": "不应执行归档线命令"},
])
def test_archived_project_thread_rejects_ws_write_before_special_handling(tmp_path, monkeypatch, message):
    handler, repl, bridge, events = _setup(tmp_path, archived=True)
    dispatch = AsyncMock()

    def forbidden_special_handling(*_args, **_kwargs):
        raise AssertionError("归档线请求必须在 WS 特殊处理之前被拒绝")

    monkeypatch.setattr(handler, "_dispatch", dispatch)
    monkeypatch.setattr(handler, "_dispatch_inline", forbidden_special_handling)

    asyncio.run(handler._handle_incoming(message, repl, bridge))

    dispatch.assert_not_awaited()
    assert len(events) == 1
    assert events[0]["type"] == "error"
    assert "归档线只读" in events[0]["message"]
    assert "活线" in events[0]["message"]


def test_archived_project_thread_dispatch_entry_rejects_internal_bypass(tmp_path, monkeypatch):
    handler, repl, bridge, events = _setup(tmp_path, archived=True)
    run_line = AsyncMock(side_effect=AssertionError("归档线命令不得执行"))
    monkeypatch.setattr("server._run_line", run_line)

    asyncio.run(handler._dispatch({"type": "command", "name": "任意命令"}, repl, bridge))

    run_line.assert_not_awaited()
    assert len(events) == 1
    assert events[0]["type"] == "error"
    assert "归档线只读" in events[0]["message"]


@pytest.mark.parametrize("message_type", [
    "work-record.control",
    "project.doc.view.write",
    "work-card.create",
])
def test_archived_project_thread_rejects_protocol_writes(tmp_path, monkeypatch, message_type):
    handler, repl, bridge, events = _setup(tmp_path, archived=True)
    dispatch = AsyncMock(side_effect=AssertionError("归档线写协议不得执行"))
    monkeypatch.setattr(handler, "_dispatch", dispatch)

    asyncio.run(handler._handle_incoming({"type": message_type}, repl, bridge))

    dispatch.assert_not_awaited()
    assert len(events) == 1
    assert events[0]["type"] == "error"
    assert "归档线只读" in events[0]["message"]


def test_archived_project_thread_allows_read_only_protocol_routes(tmp_path, monkeypatch):
    handler, repl, bridge, _events = _setup(tmp_path, archived=True)
    dispatch = AsyncMock()
    monkeypatch.setattr(handler, "_dispatch", dispatch)

    asyncio.run(handler._handle_incoming({"type": "project.doc.view.read"}, repl, bridge))

    dispatch.assert_awaited_once()


def test_active_project_thread_still_reaches_dispatch(tmp_path, monkeypatch):
    handler, repl, bridge, _events = _setup(tmp_path, archived=False)
    dispatch = AsyncMock()
    monkeypatch.setattr(handler, "_dispatch", dispatch)

    asyncio.run(handler._handle_incoming({"type": "command", "name": "普通命令"}, repl, bridge))

    dispatch.assert_awaited_once()


def test_live_project_session_pointer_overrides_stale_archive_entry(tmp_path, monkeypatch):
    handler, repl, bridge, events = _setup(tmp_path, archived=True)
    record_project_session(bridge.paths, "project-a", repl.session.conversation_id)
    run_line = AsyncMock()
    monkeypatch.setattr("server._run_line", run_line)

    asyncio.run(handler._dispatch({"type": "command", "name": "普通命令"}, repl, bridge))

    run_line.assert_awaited_once()
    assert events == []
